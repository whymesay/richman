from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from unittest import TestCase

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider, demo_brief
from backend.market import MarketData
from backend.models import Instrument, News


AAPL = "/api/v1/instruments/XNAS:AAPL"
IBM = "/api/v1/instruments/XNYS:IBM"


@dataclass
class SingleInstrumentProvider:
    instrument: Instrument
    data: MarketData

    def instruments(self) -> list[Instrument]:
        return [self.instrument]

    def snapshot(self, instrument_id: str) -> MarketData:
        if instrument_id != self.instrument.id:
            raise KeyError(instrument_id)
        return self.data


class ResearchApiTest(TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.demo = DemoUsEquityProvider()
        cls.instrument = cls.demo.instruments()[0]
        cls.data = cls.demo.snapshot(cls.instrument.id)

    def test_demo_round_trip_resolves_all_citations(self) -> None:
        with TestClient(create_app(interpret=demo_brief)) as client:
            instruments = client.get("/api/v1/instruments").json()
            self.assertEqual(len({instrument["id"] for instrument in instruments}), 10)
            self.assertIn("XNYS:IBM", [instrument["id"] for instrument in instruments])
            response = client.get(f"{AAPL}/overview")
            self.assertEqual(response.status_code, 200)
            overview = response.json()
            self.assertEqual(overview["instrument"]["currency"], "USD")
            self.assertEqual(overview["marketMeta"]["source"], "demo")
            bars = overview["bars"]
            dates = [bar["sessionDate"] for bar in bars]
            self.assertEqual(len(dates), 252)
            self.assertEqual(dates, sorted(set(dates)))
            self.assertEqual(dates[-2:], ["2026-11-27", "2026-11-30"])
            self.assertEqual(dates, [row["sessionDate"] for row in overview["indicators"]])
            self.assertIsNotNone(overview["indicators"][0]["sma50"])
            last = overview["indicators"][-1]
            closes = [bar["close"] for bar in bars]
            self.assertAlmostEqual(last["dayChangePct"], 100 * (closes[-1] / closes[-2] - 1), places=6)
            self.assertAlmostEqual(last["sma20"], sum(closes[-20:]) / 20, places=6)
            self.assertAlmostEqual(last["sma50"], sum(closes[-50:]) / 50, places=6)

            response = client.post(f"{AAPL}/brief", json={"snapshotId": overview["snapshotId"]})
            self.assertEqual(response.status_code, 200)
            brief = response.json()
            self.assertEqual(brief["snapshotId"], overview["snapshotId"])
            evidence = {entry["id"]: entry for entry in overview["evidence"]}
            news_by_id = {item["id"]: item for item in overview["news"]}
            row_by_date = {row["sessionDate"]: row for row in overview["indicators"]}
            kinds = set()
            for section in ("observations", "risks", "nextChecks"):
                self.assertTrue(brief[section])
                for item in brief[section]:
                    self.assertTrue(item["evidenceIds"])
                    for citation in item["evidenceIds"]:
                        target = evidence[citation]
                        kinds.add(target["kind"])
                        if target["kind"] == "news":
                            article = news_by_id[target["newsId"]]
                            original = client.get(article["url"])
                            self.assertEqual(original.status_code, 200)
                            self.assertIn(article["title"], original.text)
                        if target["kind"] == "bar":
                            self.assertIn(target["sessionDate"], dates)
                        if target["kind"] == "indicator":
                            self.assertIsNotNone(row_by_date[target["sessionDate"]][target["metric"]])
            self.assertEqual(kinds, {"bar", "indicator", "news"})

    def test_news_window_and_duplicates_are_applied_before_the_limit(self) -> None:
        fetched_at = self.data.news_meta.fetchedAt
        assert isinstance(fetched_at, datetime)
        stories = [
            News(
                id=f"story-{index}", title=f"Story {index}", publisher="Example",
                url=f"https://example.com/story-{index}", publishedAt=fetched_at - timedelta(hours=index),
            )
            for index in range(22)
        ]
        repeated = [
            stories[0].model_copy(update={"id": "duplicate-url", "publishedAt": fetched_at - timedelta(minutes=1)}),
            stories[1].model_copy(update={"url": stories[-1].url, "publishedAt": fetched_at - timedelta(hours=1, minutes=1)}),
        ]
        outside_window = [
            stories[0].model_copy(update={"id": "old", "publishedAt": fetched_at - timedelta(days=8)}),
            stories[1].model_copy(update={"id": "future", "publishedAt": fetched_at + timedelta(seconds=1)}),
        ]
        source = SingleInstrumentProvider(self.instrument, replace(self.data, news=outside_window + repeated + stories[:3]))
        with TestClient(create_app(source, interpret=demo_brief)) as client:
            overview = client.get(f"{AAPL}/overview").json()
            self.assertEqual([article["id"] for article in overview["news"]], ["story-0", "story-1", "story-2"])
            self.assertEqual(overview["newsMeta"]["through"], overview["news"][0]["publishedAt"])
            source.data = replace(self.data, news=stories)
            overview = client.get(f"{AAPL}/overview").json()
            self.assertEqual([article["id"] for article in overview["news"]], [story.id for story in stories[:20]])

    def test_short_history_and_unavailable_news_keep_brief_usable(self) -> None:
        news_meta = self.data.news_meta.model_copy(update={"status": "unavailable"})
        source = SingleInstrumentProvider(self.instrument, replace(self.data, bars=self.data.bars[-2:], news_meta=news_meta))
        with TestClient(create_app(source, interpret=demo_brief)) as client:
            overview = client.get(f"{AAPL}/overview").json()
            self.assertIsNone(overview["indicators"][0]["dayChangePct"])
            self.assertIsNone(overview["indicators"][-1]["sma20"])
            self.assertIsNone(overview["indicators"][-1]["sma50"])
            self.assertEqual(overview["news"], [])
            self.assertEqual(overview["newsMeta"]["status"], "unavailable")
            self.assertIsNone(overview["newsMeta"]["through"])
            response = client.post(f"{AAPL}/brief", json={"snapshotId": overview["snapshotId"]})
            self.assertEqual(response.status_code, 200)
            self.assertIn("近七天没有可引用的新闻。", response.json()["limitations"])

    def test_changed_snapshot_is_rejected_before_interpretation(self) -> None:
        source = SingleInstrumentProvider(self.instrument, self.data)
        with TestClient(create_app(source, interpret=demo_brief)) as client:
            before = client.get(f"{AAPL}/overview").json()
            source.data = replace(self.data, news=self.data.news[1:])
            after = client.get(f"{AAPL}/overview").json()
            self.assertNotEqual(before["snapshotId"], after["snapshotId"])
            rejected = client.post(f"{AAPL}/brief", json={"snapshotId": before["snapshotId"]})
            self.assertEqual(rejected.status_code, 409)
            self.assertEqual(rejected.json(), {"detail": "snapshot_changed"})
            self.assertEqual(client.post(f"{AAPL}/brief", json={"snapshotId": after["snapshotId"]}).status_code, 200)

    def test_invalid_model_citations_do_not_escape_the_brief_endpoint(self) -> None:
        with TestClient(create_app(interpret=demo_brief)) as client:
            other = client.get(f"{IBM}/overview").json()["evidence"][0]["id"]

        for citations, detail in (([other], "invalid_evidence"), ([], "invalid_brief")):
            with self.subTest(detail=detail):
                def invalid_brief(_overview):
                    return {
                        "observations": [{"text": "观察", "evidenceIds": citations}],
                        "risks": [], "nextChecks": [], "limitations": [],
                    }

                with TestClient(create_app(interpret=invalid_brief)) as client:
                    overview = client.get(f"{AAPL}/overview").json()
                    response = client.post(f"{AAPL}/brief", json={"snapshotId": overview["snapshotId"]})
                    self.assertEqual(response.status_code, 502)
                    self.assertEqual(response.json(), {"detail": detail})

    def test_unavailable_interpreter_does_not_block_market_data(self) -> None:
        def timed_out(_overview):
            raise TimeoutError

        with TestClient(create_app(interpret=timed_out)) as client:
            overview = client.get(f"{AAPL}/overview").json()
            response = client.post(f"{AAPL}/brief", json={"snapshotId": overview["snapshotId"]})
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {"detail": "brief_unavailable"})
            self.assertEqual(client.get(f"{AAPL}/overview").json(), overview)
