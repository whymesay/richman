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
from backend.research_mcp import price_replay
from backend.research_sources import MacroPoint, ResearchSources, SourceBatch, _series
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
QQQ = "XNAS:QQQ"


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
        provider = AlpacaUsEquityProvider("sample-key", "sample-secret", clock=lambda: self.now)

        def upstream(method, url, *, fields, **kwargs):
            bars = [{"t": f"{day.isoformat()}T05:00:00Z", "o": close, "c": close, "l": close, "h": close, "v": 100}
                    for day, close in sorted(self.prices.items()) if day <= self.now.date()]
            return Mock(status=200, json=lambda: {"bars": {"QQQ": bars}, "next_page_token": None})

        provider._http.request = upstream
        self.app = create_app(provider=provider, research_store=ResearchStore(self.database))
        self.app.state.research.now = lambda: self.now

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
