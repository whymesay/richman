from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from decimal import Decimal
import json
from os import environ
from pathlib import Path
import re
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from polymarket import AsyncPublicClient
from polymarket.clients.async_public import AsyncTransport
from polymarket.models.clob.market_events import parse_market_event

from backend.app import create_app
from backend.credentials import ApiCredential, CredentialStore
from backend.polymarket import PredictionMarkets, get_prediction_markets
from backend.polymarket_source import PublicPolymarket
from backend.polymarket_translation import rules_chinese


ROOT = "/api/v1/prediction-markets"
LIVE_ROOT = "/api/v1/live/prediction-markets"
SKEWTAPE_SETTINGS = "/api/v1/research/settings/credentials/skewtape"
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
        self.catalog_params = []
        self.history_rows = []
        self.history_params = []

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
            else:
                self.catalog_params.append(dict(params))
                if params.get("order") != "volume24hr":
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
        if path == "/v2/prices-history":
            self.history_params.append(dict(params))
            if self.history_rows is None:
                return httpx.Response(503)
            return httpx.Response(200, json={"data": self.history_rows, "pagination": {"has_more": False, "next_cursor": None}})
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

    def test_activity_filters_and_sums_taker_cash_by_outcome(self):
        calls = []
        condition = FIXTURE["markets"]["station-a"]["conditionId"]

        class Trades(Upstream):
            def __call__(self, request):
                if request.url.path != "/v2/trades":
                    return super().__call__(request)
                calls.append(dict(request.url.params))
                trade = dict(proxy_wallet="0x" + "b" * 40, token_id="300", condition_id=condition, side="BUY",
                             size=4000, price=.5, timestamp=int(self.now.timestamp()) - 10, title="Station A",
                             outcome="Yes", outcome_index=0, transaction_hash="0x" + "a" * 64)
                rows = [trade, trade, {**trade, "size": 2200, "side": "SELL"},
                        {**trade, "token_id": "301", "outcome": "No", "outcome_index": 1},
                        {**trade, "size": 10}, {**trade, "condition_id": "0x" + "c" * 64},
                        {**trade, "timestamp": int(self.now.timestamp()) - 400, "size": 3000}]
                return httpx.Response(200, json={"data": rows, "pagination": {"has_more": True, "next_cursor": "next"}})

        client = self.client(Trades())
        path = ROOT + "/trades"
        params = {"conditionId": condition, "minutes": 5}
        response = client.get(path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(len(result["trades"]), 3)
        self.assertFalse(result["hasMore"])
        self.assertEqual([(flow["outcome"], flow["netBuy"]) for flow in result["flows"]], [("No", 2000), ("Yes", 900)])
        self.assertEqual(result["trades"][0]["wallet"], "0x" + "b" * 40)
        wider = client.get(path, params=params | {"minutes": 15}).raise_for_status().json()
        self.assertTrue(wider["hasMore"])
        self.assertEqual(len(wider["trades"]), 4)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["condition_id"], condition)
        self.assertEqual(calls[0]["taker_only"], "true")
        self.assertEqual(calls[0]["filter_type"], "CASH")
        for invalid in ({"minimum": -1}, {"minutes": 0}, {"conditionId": "bad"}):
            self.assertEqual(client.get(path, params=invalid).status_code, 422)

    def test_wallet_performance_keeps_partial_data_and_resumes_position_pages(self):
        calls = []
        wallet = "0x" + "c" * 40
        condition = FIXTURE["markets"]["station-a"]["conditionId"]

        class Positions(Upstream):
            def __call__(self, request):
                if request.url.path != "/v2/positions":
                    return httpx.Response(503)
                query = dict(request.url.params)
                calls.append(query)
                status = query["status"]
                row = dict(proxy_wallet=wallet, condition_id=condition, title="Station A", outcome="Yes",
                           token_id="123", current_size=10, avg_price=.4, entry_cost_usdc=4, entry_fees_usdc=0,
                           total_cost_usdc=4, current_price=.6, current_value=6, total_size=10, realized_pnl=3,
                           unrealized_pnl=2, total_pnl=5, percent_pnl=125, percent_realized_pnl=75,
                           status=status, redeemable=False, mergeable=False, negative_risk=False, archived=False,
                           verified=True, outcome_index=0, last_event_at=int(self.now.timestamp()))
                more = "cursor" not in query
                rows = [row, {**row, "token_id": "125", "status": "REDEEMABLE"}] if more else [
                    {**row, "token_id": "456", "realized_pnl": -7}]
                return httpx.Response(200, json={"data": rows, "pagination": {
                    "has_more": more, "next_cursor": "page2" if more else None}})

        client = self.client(Positions())
        base = ROOT + "/wallets/" + wallet
        profile = client.get(base + "/performance?period=1w").raise_for_status().json()
        self.assertIsNone(profile["history"])
        self.assertIsNone(profile["portfolioValue"])
        self.assertEqual(len(profile["holdings"]["positions"]), 1)
        self.assertEqual(profile["closed"]["positions"][0]["realized"], 3)
        result = client.get(base + "/positions", params={"asOf": profile["asOf"], "status": "CLOSED",
                            "period": "1w", "cursor": profile["closed"]["nextCursor"]}).raise_for_status().json()
        self.assertIsNone(result["nextCursor"])
        self.assertEqual(result["positions"][0]["realized"], -7)
        self.assertEqual(calls[-1]["start"], next(c["start"] for c in calls if c["status"] == "CLOSED"))
        self.assertEqual(client.get(ROOT + "/wallets/not-valid/performance").status_code, 422)

    def test_wallet_trades_pin_cursor_and_archive_distinct_fills_beyond_first_page(self):
        calls = []
        wallet = "0x" + "c" * 40
        condition = FIXTURE["markets"]["station-a"]["conditionId"]

        class Pages(Upstream):
            def __call__(self, request):
                if request.url.path == "/v2/leaderboard":
                    trader = dict(user_id=wallet, user_name="Top", rank=1, volume=8000, pnl=700, verified=True)
                    return httpx.Response(200, json={"data": [trader], "pagination": {"has_more": False, "next_cursor": None}})
                calls.append(dict(request.url.params))
                cursor = request.url.params.get("cursor")
                trade = dict(proxy_wallet=wallet, token_id="300", condition_id=condition, side="BUY", size=4000,
                             price=.5, timestamp=int(self.now.timestamp()) - 10, title="A", outcome="Yes", outcome_index=0)
                rows = [dict(trade, transaction_hash=f"0x{i:064x}") for i in range(500)]
                if cursor:
                    rows = [rows[0], dict(rows[0], side="SELL", size=3000, timestamp=int(self.now.timestamp()) - 500)]
                return httpx.Response(200, json={"data": rows, "pagination": {
                    "has_more": not cursor, "next_cursor": None if cursor else "two"}})

        upstream = Pages()
        client = self.client(upstream)
        q = {"wallet": wallet, "minutes": 1440}
        path = ROOT + "/trades"
        first = client.get(path, params=q).raise_for_status().json()
        self.assertEqual(len(first["trades"]), 500)
        upstream.now += timedelta(seconds=45)
        q["cursor"] = first["nextCursor"]
        for changed in (dict(minutes=60), dict(wallet="0x" + "a" * 40), dict(minimum=0)):
            self.assertEqual(client.get(path, params=q | changed).json()["detail"], "invalid_trade_cursor")
        more = client.get(path, params=q).raise_for_status().json()
        self.assertEqual(first["asOf"], more["asOf"])
        self.assertIsNone(more["nextCursor"])
        self.assertEqual(calls[-1]["cursor"], "two")
        self.assertEqual(calls[-1]["user"], wallet)
        client.get(path, params=q).raise_for_status()
        history = client.get(ROOT + "/flow-history", params={"wallet": wallet, "outcome": 0}).raise_for_status().json()
        self.assertEqual(sum(b["count"] for b in history["buckets"]), 501)
        self.assertEqual(history["buckets"][-1]["cumulative"], 998500)
        self.assertEqual(client.get(ROOT + "/flow-history?outcome=1").json()["buckets"], [])
        board = ROOT + "/wallets"
        self.assertEqual(client.put(board + "/bad", json={"name": "test"}).status_code, 422)
        client.put(board + "/" + wallet, json={"name": "自选"}).raise_for_status()
        result = client.get(board).raise_for_status().json()
        self.assertEqual(result["watches"][0]["count24h"], 501)
        self.assertEqual(result["leaders"][0]["wallet"], wallet)
        client.delete(board + "/" + wallet).raise_for_status()
        self.assertEqual(client.get(board).json()["watches"], [])

    def test_movers_requests_both_directions_and_excludes_missing_values(self):
        calls = []

        class Movers(Upstream):
            def __call__(self, request):
                params = request.url.params
                calls.append(dict(params))
                name = "station-b" if params["ascending"] == "true" else "station-a"
                rows = [{**self.rows[key], "acceptingOrders": True, "closed": False, "updatedAt": self.now.isoformat(),
                         "outcomePrices": [".65", ".35"], "oneDayPriceChange": change}
                        for key, change in [(name, -.30 if name == "station-b" else .22), ("station-a", None)]]
                return httpx.Response(200, json={"markets": rows})

        client = self.client(Movers())
        result = client.get(ROOT + "/movers?topic=finance").raise_for_status().json()
        self.assertEqual([row["preview"]["priceChange24h"] for row in result["markets"]], [-.30, .22])
        self.assertEqual({call["ascending"] for call in calls}, {"true", "false"})
        self.assertTrue(all(call["order"] == "oneDayPriceChange" and call["tag_id"] == "120" for call in calls))

    def test_chinese_directory_search_titles_and_selection_keep_raw_outcomes(self):
        queries = []
        requests = []

        class Selection(Upstream):
            def __call__(self, request):
                params = request.url.params
                if request.url.path == "/public-search":
                    queries.append(params["q"])
                    return httpx.Response(200, json={"events": [], "pagination": {"hasMore": False}})
                if request.url.path == "/markets/keyset":
                    requests.append(params.get_list("condition_ids"))
                    rows = []
                    for name in ("station-a", "station-b"):
                        item = self.rows[name]
                        zh = params.get("locale") == "zh"
                        rows.append({**item, "closed": False, "acceptingOrders": True,
                                     "question": "中文标题" if zh else "English question",
                                     "events": [{"slug": item["eventSlug"], "title": "中文事件" if zh else "Event"}],
                                     "outcomes": json.dumps(["是", "否"] if zh else item["outcomes"])})
                    return httpx.Response(200, json={"markets": rows})
                return super().__call__(request)

        upstream = Selection()
        client = self.client(upstream)
        for query in ("美联储降息", "比特币 2027", "Ethereum", "美联储1月降息", "俄乌停火"):
            client.get(ROOT, params={"search": query}).raise_for_status()
        self.assertEqual(queries, ["Fed rate cuts", "Bitcoin 2027", "Ethereum", "Fed January rate cuts",
                                   "Russia Ukraine ceasefire"])
        ids = [upstream.rows[name]["conditionId"] for name in ("station-b", "station-a")]
        body = {"conditionIds": ids + ids}
        titles = client.post(ROOT + "/titles-zh", json=body).raise_for_status().json()
        self.assertEqual(titles[0]["question"], "中文标题")
        self.assertEqual(titles[0]["eventTitle"], "中文事件")
        markets = client.post(ROOT + "/selection", json=body).raise_for_status().json()
        self.assertEqual([row["conditionId"] for row in markets], ids)
        self.assertEqual(markets[1]["outcomeLabels"], ["Yes", "No"])
        self.assertEqual(markets[1]["question"], "English question")
        self.assertEqual(requests, [ids, ids])
        for invalid in ([], ids * 26, ["invalid"]):
            self.assertEqual(client.post(ROOT + "/selection", json={"conditionIds": invalid}).status_code, 422)

    def test_candle_rule_preserves_timezone_direction_and_inclusive_limit(self):
        text = ('This market will immediately resolve to "Yes" if any Binance 1-minute candle for Bitcoin (BTC/USDT) '
                'on the date specified in the title, between 12:00 AM ET and 11:59 PM ET has a final "Low" price '
                'equal to or less than the price specified in the title. Otherwise, this market will resolve to "No."')
        translated = rules_chinese(text)
        self.assertIn("美东时间 00:00 至 23:59", translated)
        self.assertIn("BTC/USDT", translated)
        self.assertIn("最低价小于或等于", translated)
        self.assertIn("立即结算为 Yes", translated)
        self.assertIn("结算为 No。", translated)

    def test_rules_translation_preserves_original_links_and_labels(self):
        upstream = Upstream()
        upstream.list_names = ["station-a"]
        original = ('This market will resolve to "Yes" if Bitcoin reaches the target. '
                    'Otherwise, this market will resolve to "No". The resolution source for this market is Binance.\n'
                    'https://example.org/rules')
        upstream.market_overrides["station-a"] = {"description": original}
        upstream.price_input(FIXTURE["cases"]["P01"]["input"])
        client = self.client(upstream)
        path = ROOT + "/" + upstream.rows["station-a"]["conditionId"]
        with patch("backend.polymarket_translation.translate", return_value=["比特币达到目标价。"]):
            result = client.get(path + "/rules-zh").raise_for_status().json()
        self.assertEqual(result["original"], original)
        self.assertIn("市场结算为 Yes", result["translation"])
        self.assertIn("市场结算为 No", result["translation"])
        self.assertIn("结算依据为Binance", result["translation"])
        self.assertIn("https://example.org/rules", result["translation"])
        self.assertEqual(client.get(path).json()["rulesText"], original)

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

    def test_list_uses_official_topics_without_fetching_individual_books(self):
        upstream = Upstream()
        upstream.list_names = ["station-a", "station-b", "non-binary", "station-b"]
        upstream.market_overrides = {
            "station-a": {"outcomePrices": '["0.5","0.5"]', "updatedAt": FIXTURE["clock"]["t0"], "volume24hr": 0},
            "station-b": {"outcomePrices": [0.27, "0.73"], "updatedAt": FIXTURE["clock"]["t0"], "volume24hr": -1},
        }
        client = self.client(upstream)
        for topic, tag in (("finance", "120"), ("crypto", "21"), ("economy", "100328")):
            url = f"{ROOT}?topic={topic}"
            first, second = client.get(url).raise_for_status().json()
            self.assertEqual(first["preview"], {
                "liquidity": None, "priceChange24h": None, "outcomePrices": [0.5, 0.5],
                "updatedAt": FIXTURE["clock"]["t0"], "volume24h": 0,
            })
            self.assertEqual(second["outcomeLabels"], ["Under 50", "50 or above"])
            self.assertEqual(second["preview"]["outcomePrices"], [0.27, 0.73])
            self.assertIsNone(second["preview"]["volume24h"])
            self.assertEqual(client.get(url).json(), [first, second])
            self.assertEqual(upstream.catalog_params[-1], {
                "order": "volume24hr", "tag_id": tag, "limit": "50", "closed": "false", "ascending": "false",
            })
        self.assertEqual(client.get(f"{ROOT}?topic=random").status_code, 422)
        self.assertEqual(len(client.get(ROOT).json()), 2)
        self.assertEqual(upstream.calls, {"/markets/keyset": 4})
        upstream.now += timedelta(seconds=61)
        self.assertEqual(len(client.get(f"{ROOT}?topic=crypto").json()), 2)
        self.assertEqual(upstream.calls, {"/markets/keyset": 5})

    def test_directory_has_no_thirty_market_cap_and_reuses_time_boundary_on_next_page(self):
        class Catalog(Upstream):
            def __call__(self, request):
                self.catalog_params.append(dict(request.url.params))
                if request.url.params.get("after_cursor"):
                    return httpx.Response(200, json={"markets": [self.row(50)]})
                rows = [self.row(index) for index in range(49)]
                return httpx.Response(200, json={"markets": [*rows, rows[0]], "next_cursor": "key+/=%"})

            def row(self, index):
                return {
                    "conditionId": f"0x{index:064x}", "question": f"Market {index}", "outcomes": ["Yes", "No"],
                    "updatedAt": self.now.isoformat(), "closed": False, "acceptingOrders": True,
                    "outcomePrices": ["0.44", "0.56"], "volumeNum": 4000, "volume24hr": 500,
                    "liquidityNum": 250 if index else -1, "oneDayPriceChange": -0.17 if index else True,
                }

        upstream = Catalog()
        client = self.client(upstream)
        params = {"order": "falling", "topic": "tech"}
        response = client.get(ROOT, params=params).raise_for_status()
        rows = response.json()
        self.assertEqual(len(rows), 49)
        self.assertEqual(response.headers["X-Market-Provider"], "polymarket")
        self.assertIsNone(rows[0]["preview"]["liquidity"])
        self.assertIsNone(rows[0]["preview"]["priceChange24h"])
        self.assertEqual(rows[1]["preview"]["priceChange24h"], -0.17)
        self.assertEqual(rows[1]["preview"]["liquidity"], 250)
        self.assertEqual(rows[1]["totalVolume"], 4000)
        original = upstream.catalog_params[0]
        self.assertEqual(original["tag_id"], "1401")
        self.assertEqual((original["order"], original["ascending"]), ("oneDayPriceChange", "true"))
        self.assertIn("end_date_min", original)
        params["cursor"] = response.headers["X-Next-Cursor"]
        upstream.now += timedelta(seconds=20)
        last = client.get(ROOT, params=params).raise_for_status()
        self.assertNotIn("X-Next-Cursor", last.headers)
        self.assertEqual(last.json()[0]["question"], "Market 50")
        self.assertEqual(client.get(ROOT, params=params).json(), last.json())
        self.assertEqual(upstream.catalog_params, [original, original | {"after_cursor": "key+/=%"}])

    def test_directory_search_pages_preserve_parent_filter_by_tag_and_allow_closed_event_browsing(self):
        class Search(Upstream):
            def __call__(self, request):
                self.catalog_params.append((request.url.path, dict(request.url.params)))
                first = {**self.rows["station-a"], "slug": "target", "closed": False, "acceptingOrders": True}
                second = {**self.rows["station-b"], "slug": "closed", "closed": True}
                event = {"slug": "station", "title": "Station", "tags": [{"id": "2"}],
                         "markets": [first, second, first, {**self.rows["non-binary"], "closed": False}]}
                if request.url.path == "/events/slug/station":
                    return httpx.Response(200, json=event)
                if request.url.params["page"] == "2":
                    return httpx.Response(200, json={"pagination": {"hasMore": False}})
                return httpx.Response(200, json={
                    "events": [event | {"tags": [], "slug": "unrelated"}, event], "pagination": {"hasMore": True},
                })

        upstream = Search()
        client = self.client(upstream)
        params = {"search": "Station & nearby", "topic": "politics"}
        first = client.get(ROOT, params=params).raise_for_status()
        row, = first.json()
        self.assertEqual(row["eventTitle"], "Station")
        self.assertEqual(row["marketUrl"], "https://polymarket.com/event/station/target")
        self.assertEqual(upstream.catalog_params[0], ("/public-search", {
            "q": "Station & nearby", "events_tag": "politics", "events_status": "active", "page": "1", "limit_per_type": "5",
        }))
        last = client.get(ROOT, params=params | {"cursor": first.headers["X-Next-Cursor"]})
        self.assertEqual(last.json(), [])
        self.assertNotIn("X-Next-Cursor", last.headers)
        self.assertEqual(upstream.catalog_params[-1][1]["page"], "2")
        closed, = client.get(ROOT, params=params | {"closed": True}).json()
        self.assertEqual(upstream.catalog_params[-1][1]["events_status"], "closed")
        self.assertEqual(closed["tradingStatus"], "closed")
        self.assertIsNone(closed["preview"])
        self.assertEqual(client.get(f"{ROOT}?event=station&closed=true").json(), [closed])
        self.assertEqual(client.get(f"{ROOT}?event=station").json(), [row])
        self.assertEqual(client.get(f"{ROOT}?event=station&topic=crypto").status_code, 400)
        self.assertEqual(client.get(f"{ROOT}?event=../other").status_code, 422)
        self.assertEqual(client.get(f"{ROOT}?cursor=search:2").status_code, 400)
        self.assertEqual(client.get(f"{ROOT}?search=abc&cursor=gamma::a").status_code, 400)
        self.assertEqual(client.get(f"{ROOT}?cursor=gamma:invalid").json()["detail"], "invalid_market_cursor")
        self.assertEqual(len(upstream.catalog_params), 5)

    def test_directory_rejects_stalled_or_invalid_upstream_pagination(self):
        class Broken(Upstream):
            def __call__(self, request):
                if request.url.params.get("after_cursor") == "expired":
                    return httpx.Response(422)
                return httpx.Response(200, json={"markets": [], "next_cursor": "stuck"})

        client = self.client(Broken())
        self.assertEqual(client.get(f"{ROOT}?cursor=gamma::expired").status_code, 400)
        self.assertEqual(client.get(f"{ROOT}?cursor=gamma::stuck").status_code, 503)
        self.assertEqual(client.get(f"{ROOT}?search=missing").status_code, 503)

    def test_list_rejects_invalid_directory_prices_without_removing_the_market(self):
        upstream = Upstream()
        upstream.list_names = ["station-a"]
        client = self.client(upstream)
        valid = {"outcomePrices": [0.4, 0.6], "updatedAt": FIXTURE["clock"]["afterQuoteRetry"]}
        malformed = [{"outcomePrices": pair} for pair in (
            "[", None, ["NaN", "0.5"], [True, 0], [-0.1, 1.1], [0.45, 0.35], [0], [0, 0, 1],
        )]
        for overrides in [*malformed, {"updatedAt": None}, {"updatedAt": "broken"}, {"updatedAt": "2026-11-02T12:00:00Z"},
                          {"updatedAt": "2026-12-02T12:00:00Z"}, {"endDate": "2026-12-01T11:00:00Z"}, {"closed": True}]:
            with self.subTest(overrides=overrides):
                upstream.market_overrides["station-a"] = valid | overrides
                upstream.now += timedelta(seconds=61)
                row, = client.get(ROOT).raise_for_status().json()
                self.assertIsNone(row["preview"])
        upstream.market_overrides["station-a"] = valid
        upstream.fail_clob = True
        detail = self.detail(client, "station-a")
        self.assertNotIn("preview", detail)
        self.assertTrue(all(quote["price"] is None for quote in detail["outcomes"]))
        self.assertTrue(detail["rulesText"])

    def test_history_uses_only_matching_official_outcome_and_preserves_irregular_ticks(self):
        upstream = Upstream()
        client = self.client(upstream)
        station = FIXTURE["markets"]["station-b"]
        path = f"{ROOT}/{station['conditionId']}/history"
        stamp = int(upstream.now.timestamp())
        exact = {"timestamp": stamp - 11, "price": 0.62, "resolution_seconds": 0}
        upstream.history_rows = [
            exact, {"timestamp": stamp - 1800, "price": 0.49, "resolution_seconds": 1800},
            exact, {"timestamp": stamp - 7 * 86400 - 3600, "price": 0.38, "resolution_seconds": 1800},
        ]
        data = client.get(path, params={"outcome": 1}).raise_for_status().json()
        self.assertEqual(data["conditionId"], station["conditionId"])
        self.assertEqual(data["assetId"], station["positionIds"][1])
        self.assertEqual(data["label"], "50 or above")
        self.assertEqual(data["points"], [
            {"observedAt": "2026-12-01T11:30:00Z", "price": 0.49, "resolutionSeconds": 1800},
            {"observedAt": "2026-12-01T11:59:49Z", "price": 0.62, "resolutionSeconds": 0},
        ])
        self.assertEqual(client.get(path + "?outcome=1&interval=1w").json(), data)
        self.assertEqual(len(upstream.history_params), 1)
        self.assertEqual(upstream.history_params[0]["bucket_seconds"], "1800")
        self.assertEqual(upstream.history_params[0]["token_id"], station["positionIds"][1])
        upstream.history_rows = []
        self.assertEqual(client.get(path).json()["points"], [])
        self.assertEqual(upstream.history_params[-1]["token_id"], station["positionIds"][0])
        self.assertEqual(client.get(path + "?outcome=1&interval=1d").json()["points"], [])
        self.assertEqual(upstream.history_params[-1]["bucket_seconds"], "300")
        self.assertEqual(client.get(path + "?interval=2w").status_code, 422)
        self.assertEqual(client.get(path + "?outcome=2").status_code, 422)
        self.assertEqual(upstream.calls["/book"], 0)
        self.assertEqual(upstream.calls["/market-clarifications"], 0)
        self.assertEqual(upstream.calls["/v2/prices-history"], 3)

    def test_failed_or_invalid_history_never_substitutes_a_live_quote(self):
        upstream = Upstream()
        client = self.client(upstream)
        station = FIXTURE["markets"]["station-a"]
        path = f"{ROOT}/{station['conditionId']}/history"
        stamp = int(upstream.now.timestamp())
        tick = {"timestamp": stamp, "price": 0.6, "resolution_seconds": 0}
        for rows in (None, [tick | {"price": 1.1}], [tick | {"timestamp": stamp + 15}],
                     [tick | {"timestamp": stamp - 10 * 86400}], [tick, tick | {"price": 0.61}],
                     [tick | {"resolution_seconds": 123}]):
            with self.subTest(rows=rows):
                upstream.history_rows = rows
                failure = client.get(path)
                self.assertEqual((failure.status_code, failure.json()), (503, {"detail": "prediction_history_unavailable"}))
        upstream.price_input(FIXTURE["cases"]["P01"]["input"])
        self.assertIsNotNone(self.detail(client, "station-a")["outcomes"][0]["price"])
        self.assertEqual(client.get(f"{ROOT}/0x{'f'*64}/history").status_code, 404)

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

    def test_live_quotes_skip_old_or_duplicate_events_per_asset_and_feed(self):
        upstream = Upstream()
        client = self.client(upstream)
        market = FIXTURE["markets"]["station-a"]
        condition = market["conditionId"]
        yes, no = market["clobTokenIds"]

        def event(kind, seconds, **fields):
            payload = {"event_type": kind, "market": condition, **fields}
            if seconds is not None:
                payload["timestamp"] = str((int(upstream.now.timestamp()) + seconds) * 1000)
            return parse_market_event(payload)

        async def updates():
            top = event("best_bid_ask", 5, asset_id=yes, best_bid="0.60", best_ask="0.64")
            yield top
            yield top
            yield event("book", 2, asset_id=yes, bids=[{"price": "0.41", "size": "2"}],
                        asks=[{"price": "0.45", "size": "2"}])
            yield event("best_bid_ask", None, asset_id=yes, best_bid="0.40", best_ask="0.45")
            yield event("price_change", 3, price_changes=[
                {"asset_id": yes, "side": "BUY", "price": "0.40", "size": "1", "best_bid": "0.40"},
                {"asset_id": no, "side": "SELL", "price": "0.40", "size": "1", "best_bid": "0.36", "best_ask": "0.40"},
            ])
            trade = event("last_trade_price", 4, asset_id=yes, side="BUY", price="0.61")
            yield trade
            yield trade
            yield event("last_trade_price", 2, asset_id=yes, side="BUY", price="0.30")
            yield event("last_trade_price", None, asset_id=yes, side="BUY", price="0.31")
            yield event("best_bid_ask", 6, asset_id=yes, best_bid="0.50", best_ask="0.70")
            yield event("market_resolved", 7, id="1", assets_ids=[yes, no], winning_asset_id=yes)

        @asynccontextmanager
        async def subscription():
            yield updates()

        with patch.object(AsyncPublicClient, "subscribe", return_value=subscription()):
            with client.websocket_connect(f"{LIVE_ROOT}/{condition}") as socket:
                first = socket.receive_json()["outcomes"]
                self.assertEqual([row["price"] for row in first], [0.62])
                both = socket.receive_json()["outcomes"]
                self.assertEqual([row["price"] for row in both], [0.62, 0.38])
                self.assertEqual(both[0]["bookAt"], "2026-12-01T12:00:05Z")
                self.assertEqual(socket.receive_json()["outcomes"][0]["lastTradePrice"], 0.61)
                wide = socket.receive_json()["outcomes"][0]
                self.assertEqual((wide["method"], wide["price"], wide["tradeAt"]),
                                 ("last_trade", 0.61, "2026-12-01T12:00:04Z"))
                self.assertEqual(socket.receive_json()["type"], "resolved")

    def test_live_order_books_trades_and_resolution(self):
        upstream = Upstream()
        upstream.price_input(FIXTURE["cases"]["P01"]["input"])
        client = self.client(upstream)
        market = FIXTURE["markets"]["station-a"]
        condition = market["conditionId"]
        yes, no = market["clobTokenIds"]
        other_asset = "99999"
        snapshot = self.detail(client, "station-a")

        def event(kind, seconds=0, **fields):
            timestamp = str((int(upstream.now.timestamp()) + seconds) * 1000)
            return parse_market_event({"event_type": kind, "market": condition, "timestamp": timestamp, **fields})

        async def updates():
            yield event("book", asset_id=yes, bids=[{"price": "0.40", "size": "5"}],
                        asks=[{"price": "0.50", "size": "3"}], last_trade_price="0.09")
            yield event("book", asset_id=no, bids=[{"price": "0.45", "size": "3"}], asks=[], last_trade_price="0.09")
            yield event("price_change", 1, price_changes=[
                {"asset_id": yes, "side": "BUY", "price": "0.30", "size": "2", "best_bid": "0.30", "best_ask": "0.70"},
                {"asset_id": no, "side": "SELL", "price": "0.61", "size": "1", "best_bid": "0.52", "best_ask": "0.61"},
                {"asset_id": other_asset, "side": "SELL", "price": "0.10", "size": "4", "best_bid": "0.08", "best_ask": "0.10"},
            ])
            yield event("last_trade_price", 2, asset_id=yes, side="BUY", price="0.61")
            yield event("last_trade_price", 3, asset_id=no, side="SELL", price="0.57")
            yield event("best_bid_ask", 4, asset_id=no, best_bid="0.45", best_ask="0.60")
            yield event("best_bid_ask", 5, asset_id=yes, best_bid="0", best_ask="0.70")
            upstream.settlement = {"status": "settled", "payouts": ["1", "0"]}
            yield event("market_resolved", 6, id="1", assets_ids=[yes, no], winning_asset_id=yes)

        @asynccontextmanager
        async def subscription():
            yield updates()

        def quotes(socket):
            message = socket.receive_json()
            self.assertEqual(message["type"], "quotes")
            return {quote["assetId"]: quote for quote in message["outcomes"]}

        with patch.object(AsyncPublicClient, "subscribe", return_value=subscription()) as subscribe:
            with client.websocket_connect(f"{LIVE_ROOT}/{condition}", headers={"origin": "http://testserver"}) as socket:
                first = quotes(socket)[yes]
                self.assertEqual((first["bestBid"], first["bestAsk"], first["method"], first["price"]), (0.40, 0.50, "midpoint", 0.45))
                self.assertIsNone(first["lastTradePrice"])
                self.assertEqual((first["bidSize"], first["askSize"]), (5, 3))
                one_sided = quotes(socket)[no]
                self.assertEqual((one_sided["reason"], one_sided["bestAsk"], one_sided["price"]), ("one_sided", None, None))
                changed = quotes(socket)
                self.assertEqual(set(changed), {yes, no})
                self.assertIsNone(changed[yes]["bidSize"])
                self.assertEqual((changed[yes]["method"], changed[yes]["price"]), ("last_trade", 0.81))
                self.assertEqual((changed[no]["method"], changed[no]["price"]), ("midpoint", 0.565))
                yes_trade = quotes(socket)[yes]
                self.assertEqual((yes_trade["price"], yes_trade["lastTradePrice"], yes_trade["tradeAt"]),
                                 (0.61, 0.61, "2026-12-01T12:00:02Z"))
                no_trade = quotes(socket)[no]
                self.assertEqual((no_trade["price"], no_trade["lastTradePrice"]), (0.565, 0.57))
                wider = quotes(socket)[no]
                self.assertEqual((wider["bestBid"], wider["bestAsk"], wider["method"], wider["price"]), (0.45, 0.60, "last_trade", 0.57))
                empty_bid = quotes(socket)[yes]
                self.assertEqual((empty_bid["bestBid"], empty_bid["price"], empty_bid["reason"]), (None, None, "one_sided"))
                self.assertEqual(socket.receive_json(), {
                    "type": "resolved", "winningOutcome": "Yes", "resolvedAt": "2026-12-01T12:00:06Z",
                })
                with self.assertRaises(WebSocketDisconnect) as close:
                    socket.receive_json()
                self.assertEqual(close.exception.code, 1000)

            settled = self.detail(client, "station-a")
            self.assertEqual(settled["resolutionStatus"], "settled")
            self.assertEqual(settled["settlementResult"]["winningOutcome"], "Yes")
            self.assertEqual(settled["resolutionSourceUrls"], snapshot["resolutionSourceUrls"])
            with client.websocket_connect(f"{LIVE_ROOT}/{condition}") as socket:
                with self.assertRaises(WebSocketDisconnect) as close:
                    socket.receive_json()
                self.assertEqual(close.exception.code, 1008)
            subscribe.assert_awaited_once()
            spec, = subscribe.await_args.args
            self.assertEqual(tuple(spec.asset_ids), (yes, no))
            self.assertTrue(spec.custom_feature_enabled)
        self.assertEqual(upstream.calls["/last-trade-price"], 1)

    def test_offline_entry_points_and_openapi(self):
        with patch.dict(environ, {"RICHMAN_DATA_MODE": "demo", "RICHMAN_PREDICTION_VENDORS": ""}), TestClient(create_app()) as client:
            rows = client.get(ROOT).json()
            self.assertEqual([row["source"] for row in rows], ["demo", "demo"])
            details = [client.get(f"{ROOT}/{row['conditionId']}").json() for row in rows]
            self.assertAlmostEqual(details[0]["outcomes"][0]["price"], 0.47)
            self.assertEqual(details[0]["outcomes"][0]["bestBid"], 0.42)
            self.assertEqual(details[0]["outcomes"][0]["bestAsk"], 0.52)
            self.assertEqual(details[1]["settlementResult"]["winningOutcome"], "Yes")
            with client.websocket_connect(f"{LIVE_ROOT}/{rows[0]['conditionId']}") as socket:
                with self.assertRaises(WebSocketDisconnect) as close:
                    socket.receive_json()
                self.assertEqual(close.exception.code, 1008)
            self.assertTrue(all(row["marketUrl"] is None for row in details))
            self.assertEqual(client.get(f"{ROOT}/invalid").status_code, 422)
            static = Path(__file__).parents[1] / "openapi.json"
            self.assertEqual(client.get("/openapi.json").json(), json.loads(static.read_text(encoding="utf-8")))


class VendorUpstream:
    def __init__(self):
        self.official = Upstream()
        self.official.price_input(FIXTURE["cases"]["P01"]["input"])
        self.gamma_status = self.skew_status = self.fills_status = self.resolution_status = 200
        self.calls = []
        self.skew_key = "test-skewtape"
        self.skew_requests = []
        official = FIXTURE["markets"]["station-a"]
        self.condition = official["conditionId"]
        self.assets = official["clobTokenIds"]
        self.stamp = "2020-01-01T00:00:00Z"
        self.market = {
            "venue": "polymarket", "market_id": self.condition, "question": "Skewtape market question",
            "rules_text": "Skewtape rules https://example.com/rules", "status": "open", "last_trade_at": self.stamp,
            "outcomes": [{"label": label, "token_id": asset} for label, asset in zip(("1", "2"), self.assets)],
        }
        self.markets = [self.market]
        self.resolutions = []
        self.fills = []

    def __call__(self, request):
        path = request.url.path
        self.calls.append((path, dict(request.url.params)))
        if request.url.host != "api.skewtape.com":
            if path == "/markets/keyset" and self.gamma_status != 200:
                return httpx.Response(self.gamma_status)
            if path == "/v2/resolutions" and self.resolution_status != 200:
                return httpx.Response(self.resolution_status)
            return self.official(request)
        key = request.headers.get("X-API-Key")
        self.skew_requests.append((path, key))
        if key != self.skew_key or request.url.params.get("venue") != "polymarket":
            return httpx.Response(401)
        if path == "/v1/markets":
            status, rows = self.skew_status, self.markets
        elif path == "/v1/resolutions":
            status, rows = 200, self.resolutions
        elif path == "/v1/fills":
            status, rows = self.fills_status, self.fills
        else:
            raise AssertionError(f"Unexpected upstream path {path}")
        return httpx.Response(status, json={"data": rows, "next_cursor": None})


class PredictionVendorTest(TestCase):
    def client(self, upstream, *, skewtape_key="test-skewtape", **settings):
        transport = httpx.MockTransport(upstream)
        credentials = CredentialStore()
        if skewtape_key:
            credentials.set("skewtape", ApiCredential(skewtape_key))
        self.enterContext(patch.dict(environ, settings, clear=True))
        self.enterContext(patch.object(httpx.AsyncHTTPTransport, "handle_async_request", new=transport.handle_async_request))
        return self.enterContext(TestClient(create_app(credentials=credentials)))

    def test_continuation_and_filtered_queries_never_switch_providers(self):
        upstream = VendorUpstream()
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="polymarket,skewtape")
        upstream.gamma_status = 503
        self.assertEqual(client.get(f"{ROOT}?cursor=gamma::next").status_code, 503)
        self.assertEqual(client.get(f"{ROOT}?topic=politics").status_code, 503)
        self.assertEqual(client.get(f"{ROOT}?closed=true").status_code, 503)
        self.assertEqual(upstream.skew_requests, [])
        page = client.get(f"{ROOT}?cursor=skewtape:page2").raise_for_status()
        self.assertEqual(page.headers["X-Market-Provider"], "skewtape")
        self.assertEqual(upstream.calls[-1][1]["cursor"], "page2")
        self.assertEqual(client.get(f"{ROOT}?cursor=skewtape:page2&topic=finance").status_code, 400)

    def test_official_success_short_circuits_backup_through_lifespan(self):
        upstream = VendorUpstream()
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS=" POLYMARKET , skewtape, polymarket ")
        self.assertEqual(client.get(ROOT).json()[0]["conditionId"], upstream.condition)
        detail = client.get(f"{ROOT}/{upstream.condition}").json()
        self.assertEqual(detail["outcomeLabels"], ["Yes", "No"])
        self.assertEqual([row["price"] for row in detail["outcomes"]], [0.47, 0.52])
        self.assertFalse(any(path.startswith("/v1/") for path, _ in upstream.calls))

    def test_official_error_then_skewtape_filters_exact_identity_and_exposes_settled_state(self):
        upstream = VendorUpstream()
        upstream.gamma_status = 502
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="polymarket,skewtape")
        listed = client.get(ROOT)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual([(row["conditionId"], row["source"]) for row in listed.json()], [(upstream.condition, "polymarket")])
        self.assertEqual([path for path, _ in upstream.calls], ["/markets/keyset", "/v1/markets"])

        other_id = FIXTURE["markets"]["station-b"]["conditionId"]
        upstream.markets = [
            {**upstream.market, "venue": "kalshi", "question": "Wrong venue"},
            {**upstream.market, "market_id": other_id, "question": "Wrong condition"},
            upstream.market,
        ]
        resolved = {"venue": "polymarket", "market_id": upstream.condition, "event_type": "resolved",
                    "is_current": True, "outcome": "1", "resolved_at": upstream.stamp}
        upstream.resolutions = [{**resolved, "event_type": "disputed", "is_current": False}, resolved]
        response = client.get(f"{ROOT}/{upstream.condition}")
        self.assertEqual(response.status_code, 200)
        detail = response.json()
        self.assertEqual(detail["question"], upstream.market["question"])
        self.assertEqual(detail["conditionId"], upstream.condition)
        self.assertEqual(detail["rulesText"], upstream.market["rules_text"])
        self.assertEqual(detail["resolutionSourceUrls"], ["https://example.com/rules"])
        self.assertEqual(detail["outcomeLabels"], ["1", "2"])
        self.assertEqual(detail["tradingStatus"], "closed")
        self.assertEqual(detail["resolutionStatus"], "settled")
        self.assertEqual(detail["settlementResult"], {"payouts": None, "winningOutcome": "1", "resolvedAt": upstream.stamp})
        self.assertEqual(upstream.calls[2:], [
            ("/markets/keyset", {"closed": "any", "condition_ids": upstream.condition}),
            ("/v1/markets", {"venue": "polymarket", "market_id": upstream.condition}),
            ("/v1/resolutions", {"venue": "polymarket", "market_id": upstream.condition, "order": "desc"}),
        ])

    def test_closed_market_recovers_settlement_from_the_same_condition_and_token(self):
        upstream = VendorUpstream()
        upstream.resolution_status = 503
        upstream.official.market_overrides["station-a"] = {"closed": True, "acceptingOrders": False}
        upstream.market["outcomes"].reverse()
        upstream.resolutions = [{"venue": "polymarket", "market_id": upstream.condition, "event_type": "resolved",
                                 "is_current": True, "outcome": "2", "resolved_at": upstream.stamp}]
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="polymarket,skewtape")
        detail = client.get(f"{ROOT}/{upstream.condition}").raise_for_status().json()
        self.assertEqual(detail["outcomeLabels"], ["Yes", "No"])
        self.assertEqual(detail["resolutionStatus"], "settled")
        self.assertEqual(detail["settlementResult"], {"payouts": None, "winningOutcome": "No", "resolvedAt": upstream.stamp})

    def test_research_quote_ignores_indicative_vendor_and_unrequested_outcome(self):
        upstream = VendorUpstream()
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="skewtape,polymarket")
        markets = client.app.state.prediction_markets
        result = client.portal.call(markets.probability_detail, upstream.condition, "Yes")
        self.assertEqual(result.outcomes[0].method, "midpoint")
        self.assertCountEqual([(path, args.get("token_id")) for path, args in upstream.calls], [
            ("/markets/keyset", None), ("/v2/resolutions", None), ("/book", upstream.assets[0]),
        ])

    def test_skewtape_keeps_each_outcomes_actual_last_trade_time(self):
        upstream = VendorUpstream()
        earlier = (datetime.fromisoformat(upstream.stamp) - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        upstream.fills = [{"venue": "polymarket", "market_id": upstream.condition, "token_id": token,
                           "ts": stamp, "price": price}
                          for token, stamp, price in zip(upstream.assets, (upstream.stamp, earlier), (0.45, 0.54))]
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="skewtape")
        detail = client.get(f"{ROOT}/{upstream.condition}").raise_for_status().json()
        self.assertEqual([(row["price"], row["tradeAt"]) for row in detail["outcomes"]], [(0.45, upstream.stamp), (0.54, earlier)])

    def test_skewtape_first_empty_then_official(self):
        upstream = VendorUpstream()
        upstream.markets = []
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="skewtape,polymarket")
        self.assertEqual(client.get(ROOT).json()[0]["conditionId"], upstream.condition)
        detail = client.get(f"{ROOT}/{upstream.condition}").json()
        self.assertEqual(detail["outcomeLabels"], ["Yes", "No"])
        self.assertEqual([path for path, _ in upstream.calls[:4]], [
            "/v1/markets", "/markets/keyset", "/v1/markets", "/markets/keyset",
        ])

    def test_official_partial_merges_only_missing_quote_for_same_token(self):
        upstream = VendorUpstream()
        upstream.official.books = [{**book, "ask": None} if book["assetId"] == upstream.assets[1] else book
                                   for book in upstream.official.books]
        fill = {"venue": "polymarket", "market_id": upstream.condition, "token_id": upstream.assets[1],
                "ts": upstream.stamp, "price": 0.53}
        upstream.fills = [
            fill,
            {**fill, "market_id": FIXTURE["markets"]["station-b"]["conditionId"], "price": 0.91},
            {**fill, "token_id": upstream.assets[0], "price": 0.75},
            {**fill, "token_id": "99999", "price": 0.99},
            {**fill, "ts": "2020-01-01T00:01:00Z", "price": 0.84},
        ]
        upstream.market["outcomes"].reverse()
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="polymarket,skewtape")
        detail = client.get(f"{ROOT}/{upstream.condition}").json()
        self.assertEqual(detail["rulesText"], FIXTURE["markets"]["station-a"]["description"])
        first, second = detail["outcomes"]
        self.assertEqual((first["label"], first["method"], first["price"]), ("Yes", "midpoint", 0.47))
        self.assertEqual((second["label"], second["method"], second["price"], second["asOf"], second["tradeAt"]),
                         ("No", "last_trade", 0.53, upstream.stamp, upstream.stamp))

    def test_unavailable_fills_preserve_valid_primary_detail(self):
        upstream = VendorUpstream()
        upstream.official.fail_clob = True
        upstream.fills_status = 403
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="polymarket,skewtape")
        response = client.get(f"{ROOT}/{upstream.condition}")
        self.assertEqual(response.status_code, 200)
        detail = response.json()
        self.assertEqual(detail["rulesText"], FIXTURE["markets"]["station-a"]["description"])
        self.assertEqual([(quote["price"], quote["reason"]) for quote in detail["outcomes"]],
                         [(None, "upstream_unavailable"), (None, "upstream_unavailable")])
        self.assertIn("/v1/fills", [path for path, _ in upstream.calls])

    def test_skewtape_only_disputed_keeps_market_when_fills_are_plan_blocked(self):
        upstream = VendorUpstream()
        upstream.fills_status = 403
        disputed = {"venue": "polymarket", "market_id": upstream.condition, "event_type": "disputed", "is_current": True}
        upstream.resolutions = [disputed, {**disputed, "event_type": "resolved", "is_current": False}]
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="skewtape")
        detail = client.get(f"{ROOT}/{upstream.condition}").json()
        self.assertEqual(detail["resolutionStatus"], "disputed")
        self.assertEqual(detail["rulesText"], upstream.market["rules_text"])
        self.assertIsNone(detail["settlementResult"])
        self.assertIsNone(detail["clarifications"])
        self.assertEqual([quote["price"] for quote in detail["outcomes"]], [None, None])
        self.assertEqual([path for path, _ in upstream.calls], ["/v1/markets", "/v1/resolutions", "/v1/fills"])

    def test_both_vendors_down_return_existing_503(self):
        upstream = VendorUpstream()
        upstream.gamma_status, upstream.skew_status = 502, 503
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="polymarket,skewtape")
        for url in (ROOT, f"{ROOT}/{upstream.condition}"):
            response = client.get(url)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {"detail": "prediction_markets_unavailable"})

    def test_official_error_and_empty_backup_do_not_report_a_definitive_miss(self):
        upstream = VendorUpstream()
        upstream.gamma_status = 503
        upstream.markets = []
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="polymarket,skewtape")
        response = client.get(f"{ROOT}/{upstream.condition}")
        self.assertEqual(response.status_code, 503)

    def test_missing_key_skips_skewtape_and_missing_detail_returns_existing_404(self):
        upstream = VendorUpstream()
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="skewtape,polymarket", skewtape_key="")
        response = client.get(f"{ROOT}/0x{'f' * 64}")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "prediction_market_not_found"})
        self.assertEqual([path for path, _ in upstream.calls], ["/markets/keyset"])

    def test_skewtape_key_changes_after_start_invalidate_vendor_caches(self):
        upstream = VendorUpstream()
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="skewtape,polymarket", skewtape_key="")
        detail_url = f"{ROOT}/{upstream.condition}"
        official_question = FIXTURE["markets"]["station-a"]["question"]
        self.assertEqual(client.get(ROOT).raise_for_status().json()[0]["question"], official_question)
        self.assertEqual(upstream.skew_requests, [])

        for key, question, status, prices in (
            ("first-key", "First question", "pending", (0.41, 0.59)),
            ("rotated-key", "Second question", "disputed", (0.42, 0.58)),
            ("rotated-key", "Re-added key question", "pending", (0.43, 0.57)),
        ):
            if key == upstream.skew_key:
                self.assertEqual(client.delete(SKEWTAPE_SETTINGS).status_code, 204)
            upstream.skew_key = key
            upstream.market["question"] = question
            upstream.resolutions = [{"venue": "polymarket", "market_id": upstream.condition,
                                     "is_current": True, "event_type": status}]
            upstream.fills = [{"venue": "polymarket", "market_id": upstream.condition, "token_id": asset,
                               "ts": upstream.stamp, "price": price} for asset, price in zip(upstream.assets, prices)]
            upstream.skew_requests.clear()
            self.assertEqual(client.put(SKEWTAPE_SETTINGS, json={"key": key}).status_code, 204)
            self.assertEqual(client.get(ROOT).raise_for_status().json()[0]["question"], question)
            detail = client.get(detail_url).raise_for_status().json()
            self.assertEqual((detail["question"], detail["resolutionStatus"]), (question, status))
            self.assertEqual([outcome["price"] for outcome in detail["outcomes"]], list(prices))
            self.assertEqual(upstream.skew_requests, [(path, key) for path in (
                "/v1/markets", "/v1/markets", "/v1/resolutions", "/v1/fills",
            )])

        upstream.skew_requests.clear()
        self.assertEqual(client.delete(SKEWTAPE_SETTINGS).status_code, 204)
        self.assertEqual(client.get(ROOT).raise_for_status().json()[0]["question"], official_question)
        self.assertEqual(client.get(detail_url).raise_for_status().json()["question"], official_question)
        self.assertEqual(upstream.skew_requests, [])

    def test_explicit_official_source_ignores_skewtape_key(self):
        upstream = VendorUpstream()
        client = self.client(upstream, RICHMAN_PREDICTION_VENDORS="polymarket")
        self.assertEqual(client.get(ROOT).json()[0]["conditionId"], upstream.condition)
        self.assertEqual([path for path, _ in upstream.calls], ["/markets/keyset"])

    def test_live_profile_uses_official_markets_by_default(self):
        upstream = VendorUpstream()
        client = self.client(upstream, RICHMAN_DATA_MODE="live")
        listed = client.get(ROOT).raise_for_status().json()
        self.assertEqual(listed[0]["conditionId"], upstream.condition)
        self.assertTrue(all(row["source"] == "polymarket" for row in listed))

    def test_retired_mode_cannot_activate_official_markets_in_demo(self):
        upstream = VendorUpstream()
        client = self.client(upstream, RICHMAN_POLYMARKET_MODE="live")
        self.assertEqual([row["source"] for row in client.get(ROOT).json()], ["demo", "demo"])
        self.assertEqual(upstream.calls, [])
