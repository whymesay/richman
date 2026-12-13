import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient

from backend.alpaca_stocks import AlpacaUsEquityProvider
from backend.app import create_app
from backend.models import SourceMeta
from backend.research_materials import EarningsOutlook, MaterialExcerpt, ResearchMaterial
from backend.research_mcp import price_replay
from backend.research_sources import MacroPoint, ResearchSources, SourceBatch, SourceDocument, _series
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
QQQ = "XNAS:QQQ"
MU = "XNAS:MU"
NVDA = "XNAS:NVDA"
EARNINGS_QUESTION = "MU 最近四次财报发布后三个交易日的表现"
PRICE_QUESTION = "MU 连续三个交易日同向变动后，接下来三个交易日的价格表现"


class ResearchReplayTest(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.database = Path(directory) / "research.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_INSTRUMENTS": QQQ,
            "RICHMAN_RESEARCH_DB": str(self.database),
        }, clear=True))
        self.now = datetime(2026, 12, 2, 16, tzinfo=UTC)
        self.prices = {date(2026, 12, day): close for day, close in (
            (1, 100), (2, 110), (3, 120), (4, 130), (7, 140), (8, 150),
        )}
        self.app = self.make_app(QQQ)

    def make_app(self, *instruments):
        provider = AlpacaUsEquityProvider("sample-key", "sample-secret", clock=lambda: self.now)

        def upstream(method, url, *, fields, **kwargs):
            if self.prices is None:
                return Mock(status=503)
            bars = [{"t": f"{day.isoformat()}T05:00:00Z", "o": close, "c": close, "l": close, "h": close, "v": 100}
                    for day, close in sorted(self.prices.items()) if day <= self.now.date()]
            return Mock(status=200, json=lambda: {"bars": {fields["symbols"]: bars}, "next_page_token": None})

        provider._http.request = upstream
        with patch.dict("os.environ", {"RICHMAN_RESEARCH_INSTRUMENTS": ",".join(instruments)}):
            app = create_app(provider=provider, research_store=ResearchStore(self.database))
        app.state.research.now = lambda: self.now
        return app

    def earnings_app(self):
        self.now = datetime(2026, 12, 8, 22, tzinfo=UTC)
        self.prices = {date.fromisoformat(day): close for day, close in (
            ("2025-12-17", 100), ("2025-12-18", 105), ("2025-12-19", 110), ("2025-12-22", 130),
            ("2026-03-26", 100), ("2026-03-27", 102), ("2026-03-30", 110), ("2026-03-31", 120),
            ("2026-06-17", 100), ("2026-06-18", 102), ("2026-06-23", 105),
            ("2026-09-24", 100), ("2026-09-25", 96), ("2026-09-28", 94), ("2026-09-29", 90),
            ("2026-11-25", 100), ("2026-11-27", 102), ("2026-11-30", 105), ("2026-12-01", 110),
            ("2026-12-02", 112), ("2026-12-03", 115), ("2026-12-04", 118), ("2026-12-07", 121), ("2026-12-08", 125),
        )}

        def disclosure(name, published, title, *, form=None, kind="official", instruments=None):
            return SourceDocument(id=name, title=title, publisher="Micron fixture", url=f"https://disclosures.example/{name}",
                                  publishedAt=datetime.fromisoformat(published), kind=kind,
                                  source="sec:0000723125" if form else "rss:micron-fixture",
                                  instruments=[MU] if instruments is None else instruments,
                                  material=ResearchMaterial(form=form) if form else None)

        documents = [
            disclosure("november-ir", "2026-11-25T21:05:00Z", "Micron Reports Results for the First Quarter of Fiscal 2027", instruments=[]),
            disclosure("november-8k", "2026-11-27T14:00:00Z", "Micron 2026-11-25 8-K 业绩公告", form="8-K"),
            disclosure("september-ir", "2026-09-24T20:05:00Z", "Micron Reports Results for the Fourth Quarter of Fiscal 2026"),
            disclosure("june-ir", "2026-06-17T20:05:00Z", "Micron Reports Results for the Third Quarter of Fiscal 2026"),
            disclosure("march-8k", "2026-03-26T20:05:00Z", "Micron 2026-03-26 8-K 业绩公告", form="8-K"),
            disclosure("older-ir", "2025-12-17T21:05:00Z", "Micron Reports Results for the First Quarter of Fiscal 2026"),
            disclosure("amendment", "2026-12-03T21:05:00Z", "Micron 2026-12-03 8-K/A 业绩公告", form="8-K/A"),
            disclosure("scheduled-call", "2026-12-04T21:05:00Z", "Micron to Report Financial Results for the First Quarter"),
            disclosure("media", "2026-12-02T21:05:00Z", "Micron Reports Results for the First Quarter", kind="report"),
        ]
        app = self.make_app(MU)
        app.state.research.sources = Mock(collect=lambda _: SourceBatch(documents=documents),
                                          fundamentals_at=Mock(side_effect=AssertionError("issued SEC lookup during replay")))
        return app

    def earnings_range_app(self):
        self.now = datetime(2025, 12, 1, 23, 30, tzinfo=UTC)
        self.prices = {date.fromisoformat(f"2025-{day}"): close for day, close in (
            ("01-03", 50), ("01-06", 51), ("01-07", 53), ("01-08", 55),
            ("04-17", 80), ("04-21", 84), ("04-22", 87), ("04-23", 90),
            ("07-03", 160), ("07-07", 156), ("07-08", 151), ("07-09", 144),
            ("07-10", 145), ("07-11", 144), ("07-14", 146), ("07-15", 148), ("07-16", 150),
            ("09-04", 50), ("09-05", 53), ("09-08", 55), ("09-09", 56),
            ("10-01", 200), ("10-02", 201), ("10-03", 204), ("10-07", 208),
            ("11-05", 100), ("11-06", 106), ("11-07", 113), ("11-10", 120),
        )}

        def disclosure(name, published, title, *, form=None, report_day=None, comparison=None, instrument=MU):
            url = f"https://disclosures.example/{name}"
            outlook = EarningsOutlook(period="FQ4-25", comparisonPeriod=comparison, url=url, ranges=[]) if comparison else None
            material = ResearchMaterial(form=form, reportDate=report_day, outlook=outlook) if form else None
            return SourceDocument(id=name, title=title, publisher="Issuer fixture", url=url,
                                  publishedAt=datetime.fromisoformat(published), kind="official",
                                  source="sec:0000723125" if form else "rss:issuer-fixture",
                                  instruments=[instrument], material=material)

        documents = [
            disclosure("jan", "2025-01-06T13:15:00Z", "Micron Reports Results for the First Quarter of Fiscal 2025"),
            disclosure("apr", "2025-04-17T20:45:00Z", "Micron Reports Results for the Second Quarter of Fiscal 2025"),
            disclosure("jul-first", "2025-07-07T12:15:00Z", "Micron Reports Results for the Third Quarter of Fiscal 2025"),
            disclosure("jul-same-day", "2025-07-07T20:45:00Z", "Micron 2025-07-07 8-K 业绩公告", form="8-K", report_day="2025-07-07"),
            disclosure("jul-later", "2025-07-11T20:45:00Z", "Micron 2025-07-11 8-K 业绩公告", form="8-K", report_day="2025-07-11"),
            disclosure("jul-amended", "2025-07-14T20:45:00Z", "Micron 2025-07-14 8-K/A 业绩公告", form="8-K/A", report_day="2025-07-14"),
            disclosure("jul-tagged", "2025-07-29T20:45:00Z", "Micron 2025-07-29 8-K 业绩公告",
                       form="8-K", report_day="2025-07-29", comparison="FQ3-25"),
            disclosure("sep-nvda", "2025-09-04T20:05:00Z", "NVIDIA Announces Financial Results for Second Quarter Fiscal 2026", instrument=NVDA),
            disclosure("oct", "2025-10-02T00:30:00Z", "Micron Reports Results for the Fourth Quarter of Fiscal 2025"),
            disclosure("nov", "2025-11-06T13:00:00Z", "Micron Reports Results for the First Quarter of Fiscal 2026"),
        ]
        app = self.make_app(MU, NVDA)
        app.state.research.sources = Mock(collect=lambda _: SourceBatch(documents=documents),
                                          fundamentals_at=Mock(side_effect=AssertionError("issued SEC lookup during replay")))
        return app

    def collect(self, client, day, hour=22):
        self.now = datetime(2026, 12, day, hour, tzinfo=UTC)
        response = client.post(f"{ROOT}/run", json={"period": "close"})
        self.assertEqual(response.status_code, 201, response.text)

    def test_price_revision_does_not_erase_first_archived_signal(self):
        del self.prices[date(2026, 12, 8)]
        params = {"instrument": QQQ, "lookback": 2, "horizon": 1}
        with TestClient(self.app) as client:
            self.collect(client, 7)
            first = client.get(f"{ROOT}/lab/backtest", params=params).json()
            sample, = first["samples"]
            self.assertEqual((sample["signalDate"], sample["entryDate"], sample["endDate"], sample["direction"]),
                             ("2026-12-03", "2026-12-04", "2026-12-07", "bullish"))
            self.assertTrue(sample["retrospective"])
            self.assertIn("1 个回溯样本", first["limitations"][0])
            self.prices[date(2026, 12, 2)] = 170
            self.prices[date(2026, 12, 4)] = 150
            self.prices[date(2026, 12, 7)] = 180
            self.collect(client, 8)
            revised = client.get(f"{ROOT}/lab/backtest", params=params).json()
            updated, = revised["samples"]
            self.assertEqual((updated["signalDate"], updated["direction"], updated["retrospective"]),
                             (sample["signalDate"], sample["direction"], True))
            self.assertEqual((updated["entryClose"], updated["endClose"]), (150, 180))
            self.assertAlmostEqual(updated["returnRatio"], 0.2)
            self.assertIn("收益使用当前可用的日线", revised["limitations"][1])

    def test_failed_cold_collection_keeps_last_valid_prices_for_valuation_and_replay(self):
        params = {"instrument": QQQ, "lookback": 2, "horizon": 1}
        with TestClient(self.app) as client:
            self.collect(client, 7)
            client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": QQQ, "quantity": 2}).raise_for_status()
            original = client.get(f"{ROOT}/lab/backtest", params=params).raise_for_status().json()
            self.assertTrue(original["samples"])

        prices = self.prices
        self.prices = None
        with TestClient(self.make_app(QQQ)) as client:
            self.collect(client, 8)
            report = client.get(f"{ROOT}/overview").raise_for_status().json()
            self.assertTrue(any(source["source"] == "alpaca" and source["status"] == "unavailable" for source in report["sources"]))
            portfolio = client.get(f"{ROOT}/portfolio").raise_for_status().json()
            position, = portfolio["analysis"]["positions"]
            self.assertEqual((position["status"], position["priceDate"], position["marketValue"]), ("stale", "2026-12-07", 280))
            replay = client.get(f"{ROOT}/lab/backtest", params=params).raise_for_status().json()
            self.assertEqual(replay["samples"], original["samples"])
            self.assertIn("日线截至 2026-12-07", replay["limitations"][0])

            self.prices = prices
            self.collect(client, 9)
            portfolio = client.get(f"{ROOT}/portfolio").raise_for_status().json()
            self.assertEqual(portfolio["analysis"]["positions"][0]["priceDate"], "2026-12-08")
            workspace = client.post(f"{ROOT}/workspace", json={
                "question": "截至 2026-12-08，QQQ 连续两天同向后，接下来一个交易日的价格表现",
            }).raise_for_status().json()
            finding, = workspace["tools"]
            self.assertEqual(finding["sampleCount"], original["sampleCount"])
            self.assertIn("日线截至 2026-12-07", finding["text"])

    def test_price_replay_applies_both_fees_and_compares_the_same_long_windows(self):
        self.prices.update({date(2026, 12, day): close for day, close in ((4, 110), (7, 100), (8, 80))})
        path = f"{ROOT}/lab/backtest"
        params = {"instrument": QQQ, "lookback": 1, "horizon": 1}
        with TestClient(self.app) as client:
            self.collect(client, 4)
            self.collect(client, 8)

            replay = client.get(path, params={**params, "feeBpsPerSide": 100}).raise_for_status().json()
            self.assertEqual((replay["feeBpsPerSide"], replay["lastSessionDate"]), (100, "2026-12-08"))
            bearish = replay["samples"][-1]
            self.assertEqual((bearish["direction"], bearish["retrospective"], bearish["hit"]), ("bearish", False, True))
            self.assertAlmostEqual(bearish["feeRatio"], 0.018)
            self.assertAlmostEqual(replay["pointInTime"]["meanDirectionalReturnRatio"], 0.2)
            self.assertAlmostEqual(replay["pointInTime"]["meanNetDirectionalReturnRatio"], 0.182)
            self.assertAlmostEqual(replay["pointInTime"]["meanNetLongReturnRatio"], -0.218)
            self.assertAlmostEqual(replay["pointInTime"]["meanExcessReturnRatio"], 0.4)
            self.assertEqual(replay["retrospective"]["sampleCount"], 2)
            self.assertEqual(replay["retrospective"]["meanExcessReturnRatio"], 0)

            default = client.get(path, params=params).raise_for_status().json()
            self.assertEqual(default["feeBpsPerSide"], 0)
            self.assertEqual(default["meanNetDirectionalReturnRatio"], default["meanDirectionalReturnRatio"])
            self.assertEqual(client.get(path, params={**params, "feeBpsPerSide": -1}).status_code, 422)

    def test_price_replay_uses_archive_before_entry_in_api_workspace_and_mcp(self):
        self.prices[date(2026, 11, 30)] = 90
        with TestClient(self.app) as client:
            self.collect(client, 3)
            self.prices[date(2026, 12, 2)] = 170
            self.collect(client, 7)
            params = {"instrument": QQQ, "lookback": 3, "horizon": 1}
            replay = client.get(f"{ROOT}/lab/backtest", params=params).json()
            sample, = replay["samples"]
            self.assertEqual((sample["signalDate"], sample["direction"], sample["entryClose"], sample["endClose"]),
                             ("2026-12-03", "bullish", 130, 140))
            self.assertFalse(sample["retrospective"])
            self.assertNotIn("回溯样本", replay["limitations"][0])
            workspace = client.post(f"{ROOT}/workspace", json={"question": "QQQ 回测 1 个交易日"}).json()
            self.assertIn("1 个样本", workspace["tools"][0]["text"])
            self.assertEqual(price_replay(QQQ, 1), {"status": "empty"})
            with patch.dict("os.environ", {"RICHMAN_MCP_LOCAL_DATA": "1"}):
                self.assertEqual(price_replay(QQQ, 1)["sampleCount"], 1)

    def test_workspace_earnings_and_price_use_distinct_archived_samples(self):
        with TestClient(self.earnings_app()) as client:
            self.collect(client, 8)
            earnings = client.post(f"{ROOT}/workspace", json={"question": EARNINGS_QUESTION}).raise_for_status().json()
            price = client.post(f"{ROOT}/workspace", json={"question": PRICE_QUESTION}).raise_for_status().json()
            older = client.post(f"{ROOT}/workspace", json={"question": "美光最近六次财报发布后3个交易日的历史表现"}).raise_for_status().json()

        restarted = self.make_app(MU)
        restarted.state.research.sources = Mock(collect=Mock(side_effect=AssertionError("collected when reading an answer")))
        with TestClient(restarted) as client:
            for answer in (earnings, price):
                archived = client.get(f"{ROOT}/workspace/{answer['id']}").raise_for_status().json()
                self.assertEqual(archived, answer)

        plan, (study,) = earnings["plan"], earnings["tools"]
        self.assertEqual((plan["kind"], plan["instruments"], plan["eventCount"], plan["horizon"]),
                         ("earnings_event_study", [MU], 4, 3))
        self.assertEqual((study["tool"], study["sampleCount"]), ("earnings_event_study", 3))
        self.assertIn("6.67%", study["text"])
        evidence = {item["id"]: item for item in earnings["evidence"]}
        citations = [evidence[ref] for ref in study["evidenceIds"]]
        self.assertEqual([item["url"] for item in citations], [f"https://disclosures.example/{name}" for name in (
            "november-ir", "september-ir", "june-ir", "march-8k",
        )])
        self.assertEqual(citations[0]["publishedAt"], "2026-11-25T21:05:00Z")
        self.assertEqual(citations[0]["observedAt"], "2026-12-08T22:00:00Z")
        november, september, june, march = study["earningsWindows"]
        self.assertEqual([row["evidenceId"] for row in study["earningsWindows"]], study["evidenceIds"])
        self.assertEqual(november["sessionDates"], ["2026-11-25", "2026-11-27", "2026-11-30", "2026-12-01"])
        self.assertEqual((november["baselineClose"], november["endClose"], november["returnRatio"]), (100, 110, 0.10))
        self.assertEqual((september["returnRatio"], march["returnRatio"]), (-0.10, 0.20))
        self.assertEqual(june["sessionDates"], ["2026-06-17", "2026-06-18", "2026-06-22", "2026-06-23"])
        self.assertEqual((june["baselineClose"], june["endClose"], june["returnRatio"], june["missingSessions"]),
                         (100, 105, None, ["2026-06-22"]))
        self.assertEqual((older["plan"]["eventCount"], len(older["tools"][0]["earningsWindows"]), older["tools"][0]["sampleCount"]),
                         (6, 5, 4))

        plan, (replay,) = price["plan"], price["tools"]
        self.assertEqual((plan["kind"], plan["instruments"], plan["lookback"], plan["horizon"]), ("price_replay", [MU], 3, 3))
        self.assertEqual((replay["tool"], replay["sampleCount"], replay["earningsWindows"]), ("price_replay", 2, []))
        self.assertIn("命中率 100.00%", replay["text"])

    def test_workspace_groups_fiscal_quarters_before_filtering_and_limiting(self):
        cases = (
            ("MU 最近十二次财报发布后三个交易日的表现", (None, None),
             ["nov", "oct", "jul-first", "apr", "jan"], [0.20, None, -0.10, 0.125, 0.10], "8.12%"),
            ("MU 最近十二次在 2025-04-01 至 2025-10-31 披露的财报，发布后三个交易日的表现", ("2025-04-01", "2025-10-31"),
             ["oct", "jul-first", "apr"], [None, -0.10, 0.125], "1.25%"),
            ("MU 最近两次在 2025-07-08 至 2025-10-01 披露的财报，发布后三个交易日的表现", ("2025-07-08", "2025-10-01"),
             ["oct"], [None], "暂无样本"),
            ("MU 最近两次在 2025-04-17 至 2025-10-01 披露的财报，发布后三个交易日的表现", ("2025-04-17", "2025-10-01"),
             ["oct", "jul-first"], [None, -0.10], "-10.00%"),
            ("MU 在 2025-04-17 至 2025-04-17 披露的财报，发布后三个交易日的表现", ("2025-04-17", "2025-04-17"),
             ["apr"], [0.125], "12.50%"),
            ("NVDA 在 2025 年 6–8 月披露的财报，发布后三个交易日的表现", ("2025-06-01", "2025-08-31"),
             [], [], "暂无样本"),
            ("NVDA 在 2025-09 至 2025-09 披露的财报，发布后三个交易日的表现", ("2025-09-01", "2025-09-30"),
             ["sep-nvda"], [0.12], "12.00%"),
        )
        answers = []
        with TestClient(self.earnings_range_app()) as client:
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            for question, _, _, _, _ in cases:
                answers.append(client.post(f"{ROOT}/workspace", json={"question": question}).raise_for_status().json())
            for dates in ("2025-02-30 至 2025-10-31", "2025-10-31 至 2025-04-01"):
                response = client.post(f"{ROOT}/workspace", json={"question": f"MU 在 {dates} 披露的财报，发布后三个交易日的表现"})
                self.assertEqual((response.status_code, response.json()), (422, {"detail": "invalid_workspace_date_range"}))

        with TestClient(self.make_app(MU, NVDA)) as client:
            for answer, (question, dates, originals, returns, mean) in zip(answers, cases, strict=True):
                with self.subTest(question=question):
                    archived = client.get(f"{ROOT}/workspace/{answer['id']}").raise_for_status().json()
                    self.assertEqual(archived, answer)
                    plan, (study,) = archived["plan"], archived["tools"]
                    self.assertEqual((plan["startDate"], plan["endDate"]), dates)
                    self.assertEqual(study["tool"], "earnings_event_study")
                    windows = study["earningsWindows"]
                    self.assertEqual((len(windows), study["sampleCount"]), (len(originals), sum(value is not None for value in returns)))
                    self.assertEqual([window["returnRatio"] for window in windows], returns)
                    self.assertIn(f"平均收益 {mean}。", study["text"])
                    self.assertEqual([row["evidenceId"] for row in windows], study["evidenceIds"])
                    self.assertEqual([item["url"] for item in archived["evidence"]],
                                     [f"https://disclosures.example/{name}" for name in originals])
                    by_name = dict(zip(originals, windows, strict=True))
                    if "oct" in by_name:
                        self.assertEqual(by_name["oct"]["missingSessions"], ["2025-10-06"])
                    if "jul-first" in by_name:
                        self.assertEqual(by_name["jul-first"]["sessionDates"], ["2025-07-03", "2025-07-07", "2025-07-08", "2025-07-09"])
                    if "apr" in by_name:
                        self.assertEqual(by_name["apr"]["sessionDates"], ["2025-04-17", "2025-04-21", "2025-04-22", "2025-04-23"])

    def test_news_replay_matches_inferred_and_explicit_rss_instruments(self):
        inferred = "QQQ portfolio outlook"
        mapped = "Index allocation update"
        feeds = [
            {"name": "inferred", "url": "https://research.example/inferred", "nature": "report"},
            {"name": "mapped", "url": "https://research.example/mapped", "nature": "report", "instruments": [QQQ]},
        ]
        with patch.dict("os.environ", {"RICHMAN_RESEARCH_RSS": json.dumps(feeds)}):
            self.app.state.research.sources = ResearchSources.from_env()

        def rss(request):
            title = inferred if request.url.path == "/inferred" else mapped
            return httpx.Response(200, text=f"""
                <rss><channel><item><title>{title}</title><link>https://research.example/article{request.url.path}</link>
                <pubDate>Wed, 02 Dec 2026 14:00:00 GMT</pubDate></item></channel></rss>
            """)

        with patch("backend.research_sources._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(rss))):
            with TestClient(self.app) as client:
                self.collect(client, 2, 16)
                self.collect(client, 4)
                events = client.get(f"{ROOT}/events", params={"instrument": QQQ}).json()
                self.assertEqual({event["title"] for event in events}, {inferred, mapped})
                for title in (inferred, mapped):
                    with self.subTest(title=title):
                        params = {"instrument": QQQ, "q": title, "horizon": 1}
                        replay = client.get(f"{ROOT}/lab/event-study", params=params).json()
                        sample, = replay["samples"]
                        self.assertEqual((sample["title"], sample["availableAt"], sample["entryDate"], sample["endDate"]),
                                         (title, "2026-12-02T16:00:00Z", "2026-12-03", "2026-12-04"))

    def test_news_topic_replay_uses_first_matching_version_even_after_revision(self):
        first = SourceDocument(id="update", title="MU 运营更新", publisher="Issuer fixture",
                               url="https://disclosures.example/update", publishedAt=self.now.replace(hour=14),
                               kind="official", source="rss:fixture", instruments=[MU])
        follow_up = SourceDocument.model_validate({
            **first.model_dump(), "id": "follow-up", "url": "https://disclosures.example/follow-up",
            "publishedAt": first.publishedAt + timedelta(days=1),
            "material": ResearchMaterial(excerpts=[MaterialExcerpt(label="业务", text="HBM demand increased.")]),
        })
        revision = follow_up.model_copy(update={"material": ResearchMaterial(excerpts=[
            MaterialExcerpt(label="业务", text="Service demand increased.", url="https://disclosures.example/follow-up"),
        ])})
        documents = {2: [first], 3: [follow_up], 8: [revision]}
        app = self.make_app(MU)
        app.state.research.sources = Mock(collect=lambda now: SourceBatch(documents=documents.get(now.day, [])))
        path = f"{ROOT}/lab/event-study"
        params = {"instrument": MU, "q": "存储", "horizon": 1}
        with TestClient(app) as client:
            self.collect(client, 2, 16)
            self.assertEqual(client.get(path, params=params).raise_for_status().json()["candidateCount"], 0)
            self.collect(client, 3, 16)
            self.collect(client, 7)
            replay = client.get(path, params=params).raise_for_status().json()
            sample, = replay["samples"]
            self.assertEqual((sample["availableAt"], sample["entryDate"], sample["endDate"]),
                             ("2026-12-03T16:00:00Z", "2026-12-04", "2026-12-07"))
            evidence = client.get(f"{ROOT}/evidence/{sample['evidenceId']}").raise_for_status().json()
            self.assertEqual(evidence["url"], str(follow_up.url))
            self.assertEqual(client.get(path, params={**params, "end": "2026-12-02"}).json()["candidateCount"], 0)

            self.collect(client, 8)
            event, = client.get(f"{ROOT}/events").raise_for_status().json()
            self.assertNotIn("存储", event["topics"])
            self.assertEqual(client.get(path, params=params).raise_for_status().json()["samples"], [sample])

    def test_news_replay_keeps_the_calendar_window_when_entry_bars_are_missing(self):
        self.now = datetime(2024, 1, 8, 13, tzinfo=UTC)
        self.prices = {date(2024, 1, day): close for day, close in ((5, 100), (11, 120), (12, 132))}
        disclosure = SourceDocument(id="supply", title="MU 产能公告", publisher="Micron fixture",
                                    url="https://disclosures.example/supply", publishedAt=self.now,
                                    kind="official", source="rss:micron-fixture", instruments=[MU])
        app = self.make_app(MU)
        app.state.research.sources = Mock(collect=lambda now: SourceBatch(documents=[disclosure] if now.day == 8 else []))
        with TestClient(app) as client:
            client.post(f"{ROOT}/run", json={"period": "intraday"}).raise_for_status()
            self.now = datetime(2024, 1, 12, 22, tzinfo=UTC)
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            params = {"instrument": MU, "q": "产能", "horizon": 1}
            result = client.get(f"{ROOT}/lab/event-study", params=params).raise_for_status().json()
            self.assertEqual((result["sampleCount"], result["meanReturnRatio"]), (0, None))
            self.assertEqual(result["candidateCount"], 1)
            excluded, = result["exclusions"]
            self.assertEqual((excluded["entryDate"], excluded["endDate"], excluded["reason"], excluded["missingSessions"]),
                             ("2024-01-08", "2024-01-09", "missing_sessions", ["2024-01-08", "2024-01-09"]))
            self.assertEqual(client.get(f"{ROOT}/evidence/{excluded['evidenceId']}").raise_for_status().json()["title"], disclosure.title)

            self.prices.update({date(2024, 1, 8): 105, date(2024, 1, 9): 126})
            self.now += timedelta(days=1)
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            complete = client.get(f"{ROOT}/lab/event-study", params=params).raise_for_status().json()
            sample, = complete["samples"]
            self.assertEqual((sample["entryDate"], sample["endDate"], complete["exclusions"]), ("2024-01-08", "2024-01-09", []))
            self.assertAlmostEqual(complete["meanReturnRatio"], 0.2)

    def test_news_replay_and_portfolio_filter_before_unrelated_archive_rows(self):
        app = self.make_app(MU)
        disclosure = SourceDocument(id="supply", title="MU 产能公告", publisher="Micron fixture",
                                    url="https://disclosures.example/supply", publishedAt=self.now.replace(hour=14),
                                    kind="official", source="rss:micron-fixture", instruments=[MU])
        app.state.research.sources = Mock(collect=lambda now: SourceBatch(documents=[disclosure] if now.day == 2 else []))
        with TestClient(app) as client:
            self.collect(client, 2, 16)
            self.collect(client, 4)
            client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": MU, "quantity": 1}).raise_for_status()

            def result():
                day = "2026-12-02"
                events = client.get(f"{ROOT}/events", params={"instrument": MU, "q": "产能", "start": day, "end": day})
                portfolio = client.get(f"{ROOT}/portfolio").raise_for_status().json()
                replay = client.get(f"{ROOT}/lab/event-study", params={"instrument": MU, "q": "产能", "horizon": 1})
                return events.raise_for_status().json(), portfolio["events"], replay.raise_for_status().json()

            before = result()
            event, = before[0]
            self.assertEqual(before[1], [event])
            self.assertEqual(before[2]["sampleCount"], 1)
            self.assertAlmostEqual(before[2]["meanReturnRatio"], 1 / 12)

            newer = "2026-12-04T14:00:00.000000+00:00"
            with app.state.research.store.connect() as db:
                for index in range(251):
                    identity = f"aapl-{index:03d}"
                    title = f"AAPL 产能新闻 {index}"
                    item = {**event["evidence"][0], "id": f"news-{identity}", "title": title, "instruments": ["XNAS:AAPL"],
                            "publishedAt": newer, "observedAt": newer}
                    noise = {**event, "id": identity, "title": title, "instruments": ["XNAS:AAPL"],
                             "publishedAt": newer, "evidence": [item]}
                    db.execute("INSERT INTO financial_event VALUES (?, ?, ?)", (identity, newer, json.dumps(noise)))
            self.assertEqual(result(), before)

            # A grouped event can mention MU while the matched evidence explicitly belongs to AAPL.
            with app.state.research.store.connect() as db:
                item = {**item, "id": "other-issuer", "title": "MU 产能同行对照"}
                other = {**noise, "id": "mixed-issuers", "instruments": [MU, "XNAS:AAPL"], "evidence": [item]}
                db.execute("INSERT INTO financial_event VALUES (?, ?, ?)", (other["id"], newer, json.dumps(other)))
            replay = client.get(f"{ROOT}/lab/event-study", params={"instrument": MU, "q": "产能", "horizon": 1}).raise_for_status().json()
            self.assertEqual(replay, before[2])
            params = {"instrument": MU, "q": "产能", "horizon": 1, "start": "2026-12-03", "end": "2026-12-04"}
            date_filtered = client.get(f"{ROOT}/lab/event-study", params=params).raise_for_status().json()
            self.assertEqual((date_filtered["candidateCount"], date_filtered["samples"]), (0, []))
            invalid = client.get(f"{ROOT}/lab/event-study", params={**params, "start": "2026-12-05"})
            self.assertEqual((invalid.status_code, invalid.json()), (422, {"detail": "invalid_archive_date_range"}))

    def test_macro_replay_recovers_revisions_to_older_observations(self):
        series = "CPIAUCSL"

        def collect(now):
            vintage = now.date() - timedelta(days=1)
            points = [MacroPoint(date=date(2026, month, 1), value=value, vintageDate=vintage) for month, value in (
                (10, 315 if now.day < 3 else 316), (11, 320 if now.day < 4 else 321),
            )]
            return SourceBatch(macro=[_series(series, points)], statuses=[
                SourceMeta(source=f"fred:{series}", status="fresh", fetchedAt=now, through=None),
            ])

        self.app.state.research.sources = Mock(collect=collect)
        params = {"instrument": QQQ, "series": series, "horizon": 1}
        with TestClient(self.app) as client:
            self.collect(client, 2)
            self.collect(client, 3)
            self.collect(client, 4)
            self.assertEqual(client.get(f"{ROOT}/lab/macro-study", params=params).json()["sampleCount"], 0)
            self.collect(client, 8)
            result = client.get(f"{ROOT}/lab/macro-study", params=params).json()
            samples = result["samples"]
            self.assertEqual([(row["availableAt"], row["entryDate"], row["endDate"]) for row in samples], [
                ("2026-12-04T22:00:00Z", "2026-12-07", "2026-12-08"),
                ("2026-12-03T22:00:00Z", "2026-12-04", "2026-12-07"),
            ])
            evidence = [client.get(f"{ROOT}/evidence/{row['evidenceId']}").json() for row in samples]
            self.assertEqual([(row["eventDate"], row["value"]) for row in evidence], [("2026-11-01", 321), ("2026-10-01", 316)])

        # 模拟升级前只有完整来源批次的研究库。
        with self.app.state.research.store.connect() as db:
            db.execute("DROP TABLE macro_vintage")
            db.execute("DELETE FROM research_evidence WHERE id = ?", (samples[1]["evidenceId"],))
            db.execute("PRAGMA user_version = 0")
        self.app.state.research.store = ResearchStore(self.database)
        with TestClient(self.app) as client:
            self.assertEqual(client.get(f"{ROOT}/lab/macro-study", params=params).json()["samples"], samples)
            self.assertEqual(client.get(f"{ROOT}/evidence/{samples[1]['evidenceId']}").json(), evidence[1])
