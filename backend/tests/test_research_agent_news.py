"""A captured body can wake an eligible topic without refreshing any market data."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend import research_autonomy as auto
from backend.market import US_EQUITY_INSTRUMENTS
from backend.news_archive import NewsArchive
from backend.news_content import Content, Story
from backend.research_analysis import price_marks
from backend.research_agent_news import direct_story, news_sessions, session_issue
from backend.research_materials import MaterialExcerpt, ResearchMaterial
from backend.research_models import AgentOrigin, Claim, EvidenceItem, Reading, ResearchReport
from backend.research_orchestrator import ResearchTaskExecutor
from backend.research_sources import SourceBatch
from backend.research_store import ResearchStore
from backend.research_tools import ResearchToolRegistry
from backend.tests.test_research_autonomy import Analyst, call, final
from backend.tests.test_research_terminal import timing_snapshot


NOW = datetime(2025, 11, 28, 18, 21, tzinfo=UTC)
ASSET = "XNAS:MU"
URL = "https://news.example/topic"
BODY = "The manufacturer published an update on pending customer orders."


class NewsReader(Analyst):
    async def complete_json(self, system, payload):
        self.requests.append(payload)
        if not payload["toolResults"]:
            return json.dumps(call("price_window", sessions=1))
        refs = [payload["triggerRefs"][0], *payload["toolResults"][0]["evidenceRefs"][:1]]
        return json.dumps(final(refs, verdict="inconclusive" if "previous" in payload else "initial", watch="news",
                                review=bool(payload.get("draft"))))


class ArchivedAgentNewsTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.now = NOW
        self.path = Path(self.enterContext(TemporaryDirectory())) / "research.db"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.settings = SimpleNamespace(values={"newsArchiveEnabled": "1"})
        self.news = NewsArchive(self.store, self.settings, lambda: self.now, offline=False)
        self.model = NewsReader()
        self.engine = SimpleNamespace(store=self.store, news_archive=self.news, local_model=self.model, automatic=True)
        stock = next(row for row in US_EQUITY_INSTRUMENTS if row.id == ASSET)
        self.snapshot = timing_snapshot(stock, "alpaca", NOW.replace(minute=0),
                                        [(date(2025, 11, 26), 100), (NOW.date(), 106)])
        self.report = self.publish()
        baseline, = self.scan()
        self.execute(baseline)

    def publish(self, news=None):
        snapshots = {ASSET: self.snapshot}
        marks, evidence = price_marks(snapshots, "close", self.now)
        run = self.store.claim("close", self.now, None, None)
        report = ResearchReport(
            id=run.id, period="close", createdAt=self.now, previousId=None, taskId=None, method="rules", model=None,
            statusLabel="测试", focus=[], marks=marks, changes=[], evidence=evidence + (news or []),
            sources=[], events=[], signals=[], relationships=[], analogues=[], theses=[], calendar=[], limitations=[],
            reading=Reading(headline="测试", summary=[], risks=[], nextChecks=[]),
        )
        self.store.finish(run, self.now, report=report, batch=SourceBatch(), snapshots=snapshots)
        return report

    def scan(self):
        return auto.scan(self.engine, self.now, 4, demo=False)

    def execute(self, task, status="completed"):
        executor = ResearchTaskExecutor(self.model, ResearchToolRegistry(), self.engine, demo=False, clock=lambda: self.now)
        result = asyncio.run(executor.run(task.question, origin=task.origin, task_id=task.id, created_at=task.createdAt))
        self.assertEqual(result.status, status, result.limitations)
        self.store.save_agent_task(result)
        return result

    def story(self, body=BODY, *, url=URL, asset=ASSET, nature="report", published=None, source="vendor"):
        self.now += timedelta(minutes=1)
        self.news.save([Story(url, "Capacity update", "Issuer", source, published or NOW, (asset,), Content(body), nature)])

    def test_new_article_cannot_refresh_the_expiry_of_the_market_report(self):
        self.story()
        task, = self.scan()
        self.assertGreater(task.origin.asOf, task.origin.reportAsOf)
        self.now = NOW + timedelta(hours=48, seconds=1)
        self.assertFalse(self.scan())
        self.assertEqual(self.store.agent_task(task.id).retryBlocked, "expired")
        self.assertEqual(auto.status(self.engine, self.now).active, 0)

    def test_new_body_drives_one_follow_up_then_a_revision_without_mutating_history(self):
        self.story("")
        self.assertFalse(self.scan())
        with patch("backend.news_archive.download", return_value=Content(BODY)):
            self.news.step()
        with ThreadPoolExecutor(3) as pool:
            task, = [entry for jobs in pool.map(lambda _: self.scan(), range(3)) for entry in jobs]
        self.assertEqual(task.origin.reportId, self.report.id)
        self.assertEqual(task.origin.reportAsOf, NOW)
        self.assertEqual(task.origin.asOf, self.now)
        self.assertEqual(task.origin.trigger, "follow_up")
        self.assertEqual(len(task.origin.articleVersions), 1)
        self.assertEqual(len(self.store.history(10)), 1)
        self.story(BODY + " Revised.")
        self.assertFalse(self.scan())
        done = self.execute(task)
        self.assertEqual(self.model.requests[-1]["reportAsOf"], NOW.isoformat())
        self.assertEqual(len(done.origin.focusEvidenceIds), 1)
        original = next(item for item in done.evidence if item.id in done.origin.focusEvidenceIds)
        self.assertEqual(original.material.excerpts[0].text, BODY)
        self.assertEqual(original.material.excerpts[0].archive, task.origin.articleVersions[0])
        self.assertNotIn("news.example", json.dumps(self.model.requests))
        follow, = self.scan()
        self.assertNotEqual(follow.origin.articleVersions, task.origin.articleVersions)
        second = self.execute(follow)
        self.assertEqual(second.origin.previousTaskId, task.id)
        self.assertTrue(any(row.material and "Revised." in row.material.excerpts[0].text for row in second.evidence))
        self.assertIn(original, self.store.agent_task(task.id).evidence)
        self.assertFalse(self.scan())
        source = EvidenceItem(id="story", kind="news", url=URL, title="更新", source="vendor", publishedAt=NOW,
                              instruments=[ASSET], nature="report")
        self.now += timedelta(minutes=1)
        self.publish(self.news.enrich([source], self.now))
        self.assertFalse(self.scan(), "a regular report containing this exact version cannot trigger it again")

    def test_out_of_scope_stale_metadata_and_rumors_never_trigger_work(self):
        for index, kwargs in enumerate((
                {"nature": "rumor"}, {"asset": "XNAS:AAPL"}, {"body": ""}, {"published": NOW - timedelta(days=3)},
                {"published": NOW + timedelta(hours=2)}, {"source": "demo"}, {"body": "Capacity update"})):
            self.story(url=f"{URL}-{index}", **kwargs)
            self.assertFalse(self.scan())
        self.assertEqual(len(self.store.agent_tasks()), 1)
        self.assertEqual(self.model.requests[-1]["topic"], ASSET)

    def test_syndicated_tags_need_a_direct_subject_before_the_archive_limit(self):
        self.story("Micron updated memory orders. The order book remains under review.", source="yfinance",
                   published=NOW + timedelta(seconds=1))
        for index in range(6):
            self.story("Retirement account choices. " * 30 + "The fund also holds MU and QQQ.",
                       url=f"{URL}-{index}", source="yfinance")
        task, = self.scan()
        self.assertEqual(len(task.origin.articleVersions), 1)
        self.assertEqual(task.priority, 55)
        result = self.execute(task)
        self.assertTrue(any(row.material and "Micron" in row.material.excerpts[0].text for row in result.evidence))
        # A body for a different topic must not put the last version back in the planner.
        self.story("Unrelated update", url=URL + "-x", asset="XNAS:AAPL")
        self.assertFalse(self.scan())
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM research_agent_pending").fetchone()[0], 0)
        self.assertFalse(self.scan())

    def test_earlier_premarket_futures_are_not_todays_etf_quote(self):
        origin = AgentOrigin(reportId=self.report.id, asOf=NOW, topic=ASSET, instruments=[ASSET],
                             trigger="disclosure", reason="样例", evidenceIds=["close", "article"])
        close = EvidenceItem(id="close", title="MU 收盘价", kind="price", instruments=[ASSET], source="vendor",
                             value=106, eventDate=NOW.date())
        news = EvidenceItem(id="article", title="MU futures rise", kind="news", instruments=[ASSET],
                            source="yfinance", publishedAt=NOW.replace(hour=1), observedAt=NOW)
        sessions = news_sessions(origin, [close, news])
        self.assertEqual(sessions["article"], {
            "publishedET": "2025-11-27", "closeDate": "2025-11-28", "mentionsFutures": True,
        })

        def issue(text):
            claim = Claim(text=text, evidenceIds=["close", "article"])
            return session_issue(Reading(headline="MU 收盘", summary=[claim], risks=[], nextChecks=[]), sessions)

        self.assertIn("日期", issue("新闻提到盘前上涨，最新收盘回落。"))
        self.assertIn("期货", issue("11月27日报道显示MU盘前上涨，最新收盘回落。"))
        self.assertIsNone(issue("11月27日的报道提到期货盘前上涨，不能代表最新收盘走势。"))
        self.assertIsNone(issue("2025-11-27 报道涉及盘前期货，不构成最新的交易报价。"))
        self.assertIsNone(issue("近5期上涨，成交量低于前期均量。"))
        self.assertFalse(news_sessions(origin, [news]))
        self.assertFalse(news_sessions(origin.model_copy(update={"topic": "CRYPTO:BTC-USD"}), [close, news]))

    def test_a_same_day_article_may_follow_an_early_close_and_crypto_uses_utc(self):
        # The Friday after Thanksgiving ended at 13:00 Eastern that year.
        for topic, cutoff in ((ASSET, NOW.replace(minute=0)),
                              ("CRYPTO:BTC-USD", (NOW + timedelta(days=1)).replace(hour=0, minute=0))):
            origin = AgentOrigin(reportId=self.report.id, asOf=cutoff, topic=topic, instruments=[topic],
                                 trigger="disclosure", reason="样例", evidenceIds=["close", "article"])
            close = EvidenceItem(id="close", title="收盘价", kind="price", instruments=[topic], source="vendor",
                                 value=106, eventDate=NOW.date())
            news = EvidenceItem(id="article", title="新闻", kind="news", instruments=[topic],
                                source="yfinance", publishedAt=cutoff, observedAt=cutoff)
            earlier = news.model_copy(update={"publishedAt": cutoff - timedelta(seconds=1)})
            self.assertFalse(news_sessions(origin, [close, earlier]))
            sessions = news_sessions(origin, [close, news])
            self.assertTrue(sessions["article"]["noSubsequentClose"])
            self.assertEqual(sessions["article"]["lastCloseUTC"], cutoff.isoformat())

            def issue(text):
                claim = Claim(text=text, evidenceIds=["close", "article"])
                return session_issue(Reading(headline="行情", summary=[claim], risks=[], nextChecks=[]), sessions)

            self.assertIn("收盘数据", issue("报道发布后收涨。"))
            self.assertIn("收盘数据", issue("单日上涨已消化该消息。"))
            self.assertIsNone(issue("尚无报道发布后的收盘数据。"))
            self.assertIsNone(issue("报道回顾了此前的单日上涨，无法验证消息发布后的收盘表现。"))
            self.assertIsNone(issue("等待消息发布后的下一次收盘。"))

    def test_premarket_etf_table_can_coexist_with_a_futures_headline(self):
        topic = "ARCX:SPY"
        origin = AgentOrigin(reportId=self.report.id, asOf=NOW, topic=topic, instruments=[topic],
                             trigger="disclosure", reason="样例", evidenceIds=["close", "news"])
        close = EvidenceItem(id="close", title="SPY 收盘价", kind="price", instruments=[topic], source="vendor",
                             value=100, eventDate=NOW.date())
        table = ("Index\nETF Proxy\nWednesday\nPremarket\nNasdaq\nInvesco QQQ Trust\nUp 1%\nSlightly lower\n"
                 "S&P 500\nETF Trust (NYSEARCA:SPY)\nDown 1%\nUp about half a percent")

        def sessions(body):
            material = ResearchMaterial(excerpts=[MaterialExcerpt(label="test", text=body)])
            news = EvidenceItem(id="news", title="SPY futures decline", kind="news", instruments=[topic],
                                source="vendor", publishedAt=NOW.replace(hour=13), material=material)
            return news_sessions(origin, [close, news])

        def issue(message, body=table):
            claim = Claim(text=message, evidenceIds=["news"])
            return session_issue(Reading(headline="报价", summary=[claim], risks=[], nextChecks=[]), sessions(body))

        self.assertEqual(sessions(table)["news"]["reportedPremarketETF"], "上涨")
        self.assertIsNone(issue("报道显示SPY盘前上涨。"))
        self.assertIn("盘前列", issue("报道显示SPY盘前走低。"))
        self.assertIsNone(issue("报道提及期货盘前下跌。"))
        for invalid in (table.replace("SPY", "SPYG"), table.replace("Premarket", "After hours"),
                        table.rsplit("\n", 1)[0], table.replace("ETF Trust", "Futures"),
                        table + "\n" + table.replace("Up about half a percent", "Slightly lower")):
            self.assertNotIn("reportedPremarketETF", sessions(invalid)["news"])
            self.assertIn("期货", issue("报道显示SPY盘前上涨。", invalid))

    def test_incidental_news_cannot_trigger_from_a_regular_report_or_an_archive_update(self):
        self.story("This account holds a diversified basket. " * 30 + "Prices supplied by MU.",
                   source="yfinance")
        self.assertFalse(self.scan())
        item = EvidenceItem(id="story", kind="news", url=URL, title="Retirement account options", source="yfinance",
                            publishedAt=NOW, instruments=[ASSET], nature="report")
        news = self.news.enrich([item], self.now)
        self.assertTrue(news[0].material.has_original_detail)
        self.assertFalse(direct_story(ASSET, news[0]))
        self.publish(news)
        self.assertFalse(self.scan())
        self.assertTrue(direct_story(ASSET, news[0].model_copy(update={"nature": "official"})))
        self.assertTrue(direct_story(ASSET, news[0].model_copy(update={"title": "美光发布季度公告"})))
        self.assertFalse(direct_story(ASSET, news[0].model_copy(update={"title": "MUSIC releases QQQM"})))
        self.assertFalse(direct_story("XNAS:QQQ", news[0].model_copy(update={"title": "QQQM flows"})))
        self.assertFalse(direct_story("ARCX:SPY", news[0].model_copy(update={"title": "A new spy novel"})))
        self.assertTrue(direct_story("CRYPTO:BTC-USD", news[0].model_copy(update={"title": "Bitcoin miner"})))

    def test_official_release_survives_a_burst_and_replaying_the_same_coverage_is_not_new(self):
        self.story("Official release.", source="issuer", nature="official")
        for n in range(6):
            self.story(f"Micron commentary {n}.", url=f"{URL}-{n}", source="yfinance", published=self.now)
        job, = self.scan()
        self.assertEqual(len(job.origin.articleVersions), 4)
        done = self.execute(job)
        self.assertEqual(sum(item.nature == "official" for item in done.evidence), 1)
        report = next(item for item in done.evidence if item.nature == "report")
        self.now += timedelta(minutes=12)
        self.publish([EvidenceItem(id="next", kind="news", source="issuer", title="公告", instruments=[ASSET],
                                   publishedAt=self.now, observedAt=self.now, nature="official",
                                   material=next(item.material for item in done.evidence if item.nature == "official"))])
        # Introduce a different trigger so the old story is no longer in the latest origin.
        self.story("Fresh issuer announcement.", url=URL+"-new", source="issuer", nature="official")
        fresh, = self.scan()
        self.execute(fresh)
        self.now += timedelta(minutes=1)
        self.publish([report])
        self.assertFalse(self.scan())

    def test_frequent_syndicated_news_is_batched_but_an_issuer_update_still_wakes_the_topic(self):
        self.story("Micron updated production guidance.", source="yfinance", published=NOW + timedelta(seconds=1))
        first, = self.scan()
        self.execute(first)
        self.story("Micron capacity analysis.", source="yfinance", url=URL+"-2", published=self.now)
        self.assertFalse(self.scan())
        self.assertEqual(auto.status(self.engine, self.now).pending, 1)
        self.story("Quarterly update.", url=URL+"-3", source="issuer", published=self.now, nature="official")
        immediate, = self.scan()
        self.assertEqual(len(immediate.origin.focusEvidenceIds), 2)
        self.execute(immediate)
        self.story("Micron new update.", source="yfinance", url=URL+"-4", published=self.now)
        self.assertFalse(self.scan())
        self.now += auto.NEWS_BATCH
        late, = self.scan()
        self.assertEqual(len(late.origin.focusEvidenceIds), 1)

    def test_delayed_bodies_coalesce_durably_and_a_new_release_bypasses_the_wait(self):
        self.story("Micron published an earlier capacity forecast.", source="yfinance")
        self.assertFalse(self.scan())
        self.now = NOW + auto.BACKFILL_BATCH - timedelta(seconds=2)
        self.news.save([Story(URL + "-2", "Micron memory", "Publisher", "yfinance", NOW, (ASSET,),
                              Content("Updated industry estimates."))])
        self.assertFalse(self.scan())
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT priority FROM research_agent_pending").fetchall(),
                             [(auto.BACKFILL_PRIORITY,)])
        self.now += timedelta(seconds=2)
        # No new version is needed to release the pending batch.
        job, = self.scan()
        self.assertEqual(job.priority, auto.BACKFILL_PRIORITY)
        self.assertIn("补录", job.origin.reason)
        self.assertEqual(len(job.origin.articleVersions), 2)
        self.execute(job)
        self.story("Micron disclosed updated orders.", source="yfinance", url=URL + "-3")
        self.assertFalse(self.scan())
        self.now += timedelta(seconds=1)
        self.news.save([Story(URL + "-4", "New guidance", "Issuer", "issuer", self.now, (ASSET,),
                              Content("The issuer released guidance."), "official")])
        fresh, = self.scan()
        self.assertEqual(fresh.priority, 55)
        self.assertEqual(len(fresh.origin.focusEvidenceIds), 2)
        self.execute(fresh)
        self.assertFalse(self.scan())

    def test_pause_and_archive_opt_out_are_respected_before_execution(self):
        state = auto.status(self.engine, self.now)
        auto.configure(self.engine, state.policy.model_copy(update={"paused": True}))
        self.story()
        self.assertFalse(self.scan())
        state = auto.status(self.engine, self.now)
        auto.configure(self.engine, state.policy.model_copy(update={"paused": False}))
        task, = self.scan()
        self.settings.values["newsArchiveEnabled"] = "0"
        calls = len(self.model.requests)
        self.execute(task, "needs_review")
        self.assertEqual(len(self.model.requests), calls)

    def test_missing_or_overwritten_version_stops_before_model_call(self):
        self.story()
        task, = self.scan()
        with self.store.connect() as db:
            db.execute("UPDATE news_version SET body='unexpected replacement'")
        calls = len(self.model.requests)
        self.execute(task, "needs_review")
        self.assertEqual(len(self.model.requests), calls)

    def test_turning_off_the_archive_during_investigation_stops_before_the_next_prompt(self):
        self.story()
        task, = self.scan()
        original = self.model.complete_json
        calls = len(self.model.requests)

        async def disable(system, payload):
            self.settings.values["newsArchiveEnabled"] = "0"
            return await original(system, payload)

        with patch.object(self.model, "complete_json", disable):
            done = self.execute(task, "needs_review")
        self.assertEqual(len(self.model.requests), calls + 1)
        self.assertIn("正文归档已关闭", done.limitations[-1])

    def test_backlog_attaches_new_body_only_to_the_latest_eligible_report(self):
        for _ in range(auto.REPORT_BATCH + 1):
            self.now += timedelta(seconds=1)
            latest = self.publish()
        self.story()
        self.assertIsNone(self.scan())
        task, = self.scan()
        self.assertEqual(task.origin.reportId, latest.id)
        self.assertEqual(task.origin.reportAsOf, latest.createdAt)
        self.assertEqual(len(task.origin.articleVersions), 1)
        self.execute(task)
