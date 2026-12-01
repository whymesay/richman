from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
import json
from os import environ
from pathlib import Path
import re
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from polymarket import AsyncPublicClient
from polymarket.clients.async_public import AsyncTransport

from backend.app import create_app
from backend.polymarket import PredictionMarkets, get_prediction_markets
from backend.polymarket_source import PublicPolymarket


ROOT = "/api/v1/prediction-markets"
FIXTURE = json.loads(Path(__file__).with_name("polymarket_cases.json").read_text(encoding="utf-8"))
MARKET_KEYS = tuple(FIXTURE["markets"])


class Upstream:
    def __init__(self):
        self.now = datetime.fromisoformat(FIXTURE["clock"]["t0"])
        self.rows = FIXTURE["markets"]
        self.market_overrides = {}
        self.books = []
        self.trades = {}
        self.settlement = None
        self.fail_clob = False
        self.calls = Counter()

    def advance(self, name):
        self.now = datetime.fromisoformat(FIXTURE["clock"][name])

    def price_input(self, case):
        self.books = case["books"]
        self.trades = case["lastTrades"]

    def __call__(self, request):
        path = request.url.path
        params = request.url.params
        self.calls[path] += 1
        if path == "/markets/keyset":
            condition_id = params.get("condition_ids")
            if condition_id:
                if params.get("closed") != "any":
                    return httpx.Response(422)
            elif params.get("order") != "liquidityNum":
                return httpx.Response(422)
            rows = []
            for name in self.list_names:
                row = self.rows[name]
                if condition_id is not None and row["conditionId"] != condition_id:
                    continue
                overrides = self.market_overrides.get(name, {})
                rows.append({
                    **row,
                    "id": str(MARKET_KEYS.index(name) + 1),
                    "slug": row.get("marketSlug"),
                    "events": [{"slug": row.get("eventSlug"), "title": "样例观测站"}],
                    "outcomes": json.dumps(row["outcomes"]),
                    "closed": False,
                    "acceptingOrders": True,
                    **({"version": "v2", "positionIds": json.dumps(row["positionIds"])} if "positionIds" in row else {}),
                    **({"version": "v1", "clobTokenIds": json.dumps(row["clobTokenIds"])} if "clobTokenIds" in row else {}),
                    **overrides,
                })
            return httpx.Response(200, json={"markets": rows})
        if path == "/market-clarifications":
            market_id = params["market_id"]
            row = self.rows[MARKET_KEYS[int(market_id) - 1]]
            notes = [
                {"id": index, "marketId": market_id, "state": "success", "showInFrontend": True, "content": content}
                for index, content in enumerate(row.get("clarifications", []), 1)
            ]
            notes.append({"id": 100, "marketId": market_id, "state": "queued", "content": "未发布"})
            return httpx.Response(200, json=notes)
        if path == "/v2/resolutions":
            condition_id = params["condition_id"]
            if self.settlement is None:
                return httpx.Response(200, json={"data": []})
            source = self.settlement
            row = {
                "condition_id": condition_id, "extended_review": False, "was_disputed": False,
                "new_version_q": False, "last_update_timestamp": self.now.isoformat(),
                "status": {"pending": "posed", "settled": "resolved"}.get(source["status"], source["status"]),
            }
            if "payouts" in source:
                row["payouts"] = [int(Decimal(value) * 1_000_000) for value in source["payouts"]]
            if "price" in source:
                row["price"] = source["price"]
            if "oracle" in source:
                row["reporter"] = {"Chainlink": "CHAINLINK", "UMA": "UMA_OO"}[source["oracle"]]
            return httpx.Response(200, json={"data": [row]})
        if self.fail_clob:
            raise httpx.ReadTimeout("fixture timeout", request=request)
        asset = params["token_id"]
        self.calls[path, asset] += 1
        if path == "/last-trade-price":
            return httpx.Response(200, json=self.trades.get(asset, {"price": "0.5", "side": ""}))
        if path == "/book":
            row = next(row for row in self.rows.values() if asset in row.get("clobTokenIds", row.get("positionIds", [])))
            book = next(book for book in self.books if book["assetId"] == asset)
            return httpx.Response(200, json={
                "market": row["conditionId"], "asset_id": book["assetId"],
                "bids": [{"price": book["bid"], "size": "1"}] if book["bid"] is not None else [],
                "asks": [{"price": book["ask"], "size": "1"}] if book["ask"] is not None else [],
                "min_order_size": "1", "tick_size": "0.01", "neg_risk": False, "hash": "fixture",
            })
        raise AssertionError(f"Unexpected upstream path {path}")

    list_names = MARKET_KEYS


class PredictionMarketTest(TestCase):
    def client(self, upstream):
        transport = httpx.MockTransport(upstream)
        gamma = httpx.AsyncClient(base_url="https://gamma-api.polymarket.com", transport=transport)
        clients = [gamma]

        def sdk_transport(*, base_url, **kwargs):
            connection = httpx.AsyncClient(base_url=base_url, transport=transport)
            clients.append(connection)
            return AsyncTransport(base_url=base_url, client=connection, **kwargs)

        with patch("polymarket.clients.async_public.AsyncTransport", side_effect=sdk_transport):
            sdk = AsyncPublicClient()
        service = PredictionMarkets(PublicPolymarket(gamma, sdk), now=lambda: upstream.now, elapsed=lambda: upstream.now.timestamp())
        app = create_app()
        app.dependency_overrides[get_prediction_markets] = lambda: service
        client = self.enterContext(TestClient(app))
        for connection in clients:
            self.addCleanup(client.portal.call, connection.aclose)
        return client

    def detail(self, client, name):
        condition_id = FIXTURE["markets"][name]["conditionId"]
        response = client.get(f"{ROOT}/{condition_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def observe(self, case_id, case):
        upstream = Upstream()
        client = self.client(upstream)
        given = case["input"]
        name = case.get("market")
        if case_id == "L01":
            upstream.list_names = given["list"]
            upstream.price_input(FIXTURE["cases"]["P02"]["input"])
            response = client.get(ROOT)
            self.assertEqual(response.status_code, 200)
            selected = self.detail(client, given["select"])
            unsupported = FIXTURE["markets"]["non-binary"]["conditionId"]
            self.assertEqual(client.get(f"{ROOT}/{unsupported}").status_code, 404)
            return {
                "conditionIds": sorted(row["conditionId"] for row in response.json()),
                "selectedConditionId": selected["conditionId"], "selectedQuestion": selected["question"],
                "selectedOutcomes": [outcome["label"] for outcome in selected["outcomes"]],
            }
        if case_id.startswith("P"):
            upstream.price_input(FIXTURE["cases"][given["primeFrom"]]["input"] if "primeFrom" in given else given)
            if case_id == "P05":
                fresh = self.detail(client, name)
                self.assertTrue(all(quote["price"] is not None for quote in fresh["outcomes"]))
                upstream.advance(given["at"])
                upstream.fail_clob = True
                warm = self.detail(client, name)
                cold = self.detail(self.client(upstream), name)
                upstream.fail_clob = False
                upstream.advance(given["recoverAt"])
                recovered = self.detail(client, name)
                return {
                    "warm": self.quote_state(warm),
                    "cold": self.quote_state(cold),
                    "recovered": self.quote_state(recovered),
                }
            quotes = self.detail(client, name)["outcomes"]
            asset_ids = FIXTURE["markets"][name].get("positionIds") or FIXTURE["markets"][name]["clobTokenIds"]
            self.assertEqual([quote["assetId"] for quote in quotes], asset_ids)
            self.assertEqual(upstream.calls["/last-trade-price"], 0 if case_id == "P01" else 1)
            return {"outcomes": [
                {**quote, "probabilityPercent": self.percent(quote), "tradeTimeShown": quote["tradeAt"] is not None}
                for quote in quotes
            ]}
        if case_id.startswith("R"):
            upstream.market_overrides[name] = given.get("marketOverrides", {})
            upstream.price_input(FIXTURE["cases"]["P01" if name == "station-a" else "P02"]["input"])
            row = self.detail(client, name)
            # The rule text carries an explicit UTC deadline for this market.
            deadline = re.search(r"(\d{4}-\d{2}-\d{2})[^\n]*?（(\d{2}:\d{2}) UTC）", row["rulesText"])
            return {
                **row,
                "ruleDeadlineUtc": f"{deadline[1]}T{deadline[2]}:00Z" if deadline else None,
                "noDirectSourceLinkShown": bool(row["resolutionSourceName"] and not row["resolutionSourceUrls"]),
            }
        if "resolutionSteps" in given:
            upstream.market_overrides[name] = {"closed": True}
            upstream.advance(given["startsAt"])
            steps = []
            for state in given["resolutionSteps"]:
                upstream.settlement = {"status": state}
                steps.append(self.resolution_state(self.detail(client, name)))
                upstream.advance(given["refreshAt"])
            return {"steps": steps}
        upstream.price_input(FIXTURE["cases"][given["historicalQuoteFrom"]]["input"])
        self.assertTrue(any(quote["price"] is not None for quote in self.detail(client, name)["outcomes"]))
        upstream.market_overrides[name] = {"closed": True}
        upstream.settlement = given["resolution"]
        upstream.advance("afterResolutionTtl")
        return self.resolution_state(self.detail(client, name))

    @staticmethod
    def percent(quote):
        fraction = quote["impliedProbability"]
        return round(100 * fraction, 6) if fraction is not None else None

    def quote_state(self, detail):
        outcomes = detail["outcomes"]
        return {
            "rulesAvailable": bool(detail["rulesText"]),
            "freshQuoteShown": any(quote["price"] is not None for quote in outcomes),
            "quoteUnavailableShown": all(quote["reason"] == "upstream_unavailable" for quote in outcomes),
            "probabilityPercents": [self.percent(quote) for quote in outcomes],
            "asOf": outcomes[0]["asOf"],
        }

    @staticmethod
    def resolution_state(detail):
        result = detail["settlementResult"]
        winner = result["winningOutcome"] if result else None
        return {
            "tradingStatus": detail["tradingStatus"], "resolutionStatus": detail["resolutionStatus"],
            "settlementResultShown": result is not None,
            "liveProbabilityLabelShown": any(quote["price"] is not None for quote in detail["outcomes"]),
            "payouts": result["payouts"] if result else None, "winningOutcome": winner,
            "singleWinnerShown": winner is not None,
            "resultUnavailableShown": detail["resolutionStatus"] == "settled" and result is None,
        }

    def assert_expected(self, actual, expected):
        if isinstance(expected, dict):
            for key, value in expected.items():
                self.assertIn(key, actual)
                self.assert_expected(actual[key], value)
        elif isinstance(expected, list):
            self.assertEqual(len(actual), len(expected))
            for actual_row, expected_row in zip(actual, expected):
                self.assert_expected(actual_row, expected_row)
        else:
            self.assertEqual(actual, expected)

    def test_supplied_cases_through_http(self):
        observations = {}
        for case_id, case in FIXTURE["cases"].items():
            with self.subTest(case=case_id):
                observations[case_id] = self.observe(case_id, case)
                self.assert_expected(observations[case_id], case["expected"])
        if output := environ.get("RICHMAN_POLYMARKET_OBSERVATIONS"):
            Path(output).write_text(json.dumps(observations, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def test_concurrent_detail_merges_quotes(self):
        upstream = Upstream()
        upstream.price_input(FIXTURE["cases"]["P01"]["input"])
        client = self.client(upstream)
        barrier = Barrier(2)

        def load():
            barrier.wait(timeout=3)
            return self.detail(client, "station-a")

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(load)
            second = executor.submit(load)
            self.assertEqual(first.result(), second.result())
        self.assertEqual(upstream.calls["/book"], 2)
        self.assertEqual(upstream.calls["/markets/keyset"], 1)
        self.assertEqual(upstream.calls["/v2/resolutions"], 1)

    def test_offline_entry_points_and_openapi(self):
        with patch.dict(environ, {"RICHMAN_POLYMARKET_MODE": "demo"}), TestClient(create_app()) as client:
            rows = client.get(ROOT).json()
            self.assertEqual([row["source"] for row in rows], ["demo", "demo"])
            details = [client.get(f"{ROOT}/{row['conditionId']}").json() for row in rows]
            self.assertAlmostEqual(details[0]["outcomes"][0]["price"], 0.47)
            self.assertEqual(details[1]["settlementResult"]["winningOutcome"], "Yes")
            self.assertTrue(all(row["marketUrl"] is None for row in details))
            self.assertEqual(client.get(f"{ROOT}/invalid").status_code, 422)
            static = Path(__file__).parents[1] / "openapi.json"
            self.assertEqual(client.get("/openapi.json").json(), json.loads(static.read_text(encoding="utf-8")))
