"""Source binding, clock order and isolation of the optional live replay CLI."""

import asyncio
from contextlib import redirect_stdout
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from backend.market import US_EQUITY_INSTRUMENTS
from backend.research_agent_probe import save_sample
from backend.research_analysis import macro_evidence, price_marks
from backend.research_model import ModelReadError
from backend.research_models import Signal, ThesisReview
from backend.research_sources import MacroPoint, _series
from backend.research_store import ResearchStore
from backend.tests.test_research_agent_news import NewsReader
from backend.tests.test_research_terminal import timing_snapshot
from scripts.check_research_archive import audit_assigned, check_sources, linked_inputs, mark_issue, source_rows
from scripts.replay_research_archive import ReplayDeferred, import_report, replay, run_report, select_reports


NOW = datetime(2025, 11, 28, 18, 21, tzinfo=UTC)


class ArchiveReplayTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live"}, clear=True))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        path = self.root / "source.sqlite3"
        original = ResearchStore(path)
        stock = next(item for item in US_EQUITY_INSTRUMENTS if item.id == "XNAS:MU")
        snapshot = timing_snapshot(stock, "alpaca", NOW.replace(minute=0),
                                   [(date(2025, 11, 26), 100), (NOW.date(), 106)])
        snapshots = {stock.id: snapshot}
        marks, evidence = price_marks(snapshots, "close", NOW)
        self.first = save_sample(SimpleNamespace(store=original), NOW, marks, evidence, snapshots=snapshots)
        self.second = save_sample(SimpleNamespace(store=original), NOW + timedelta(minutes=1),
                                  marks, evidence, snapshots=snapshots)
        original.close()
        self.source = ResearchStore(path, read_only=True)
        self.addCleanup(self.source.close)

    def test_walk_forward_excludes_future_reports_and_does_not_duplicate_unchanged_inputs(self):
        reports = select_reports(self.source, [self.first, self.second])
        destination = self.root / "replay"
        log = StringIO()
        model = NewsReader()
        with redirect_stdout(log):
            results = asyncio.run(replay(self.source, reports, destination, model, 1))
        self.assertEqual([row["sourceReportId"] for row in results], [self.first, self.second])
        self.assertEqual([row["topics"] for row in results], [1, 0])
        self.assertEqual(results[0]["counts"]["published"], 1)
        self.assertIn("report_model", results[0]["issues"])  # a synthetic rule-based summary
        self.assertEqual(self.source.agent_tasks(), [])
        self.assertNotIn("XNAS:MU", log.getvalue())
        self.assertNotIn(self.second, str(model.requests))
        self.assertEqual(destination.stat().st_mode & 0o077, 0)
        self.assertEqual((destination / "queue.sqlite3").stat().st_mode & 0o077, 0)
        self.assertEqual(audit_assigned(self.source), [])
        archive = ResearchStore(destination / "queue.sqlite3", read_only=True)
        self.addCleanup(archive.close)
        self.assertNotIn("review", audit_assigned(archive)[0])
        with patch("backend.research_agent_quality.archive_warnings", return_value={"price_window": "标题（E1）"}):
            reviewed, = audit_assigned(archive, details=True)
        self.assertEqual(reviewed["reportId"], results[0]["reportId"])
        self.assertEqual(reviewed["issues"]["price_window"], 1)
        self.assertEqual(reviewed["review"], [{"taskId": archive.agent_tasks()[0].id,
                                               "warnings": {"price_window": "标题（E1）"}}])
        with self.assertRaises(FileExistsError):
            asyncio.run(replay(self.source, reports, destination, model, 1))

    def test_long_rate_limit_preserves_partial_audit_and_does_not_import_future_reports(self):
        class Throttled(NewsReader):
            async def complete_json(self, system, payload):
                self.requests.append(payload)
                raise ModelReadError("http_error", 429, 338372)

        model = Throttled()
        reports = select_reports(self.source, [self.first, self.second])
        target = self.root / "rate-limited"
        started = datetime.now(UTC)
        with redirect_stdout(StringIO()):
            result, = asyncio.run(asyncio.wait_for(replay(self.source, reports, target, model, 1), 8))
        self.assertEqual(len(model.requests), 1)
        self.assertEqual(result["issues"]["replay_incomplete"], 1)
        hold = result["interruption"]
        self.assertEqual((hold["reason"], hold["phase"]), ("rate_limit", "analysis"))
        self.assertEqual((hold["queued"], hold["running"], hold["remainingReports"]), (1, 0, 1))
        # The simulated report date is in 2025. The operator needs the
        # real service deadline in UTC, including time already waited.
        retry_at = datetime.fromisoformat(hold["retryAtUtc"])
        self.assertGreaterEqual(retry_at, started + timedelta(seconds=338371))
        self.assertLessEqual(retry_at, datetime.now(UTC) + timedelta(seconds=338373))
        self.assertEqual(self.source.agent_tasks(), [])
        copy = ResearchStore(target / "queue.sqlite3", read_only=True)
        self.addCleanup(copy.close)
        self.assertEqual(copy.latest().id, result["reportId"])
        self.assertEqual(copy.latest().createdAt, reports[0].createdAt)

    def test_source_limit_is_observed_before_creating_an_output_or_contacting_the_model(self):
        model = NewsReader()
        reports = select_reports(self.source, [self.first])
        target = self.root / "held"
        writer = ResearchStore(self.root / "source.sqlite3")
        try:
            writer.record_model_failure(model, datetime.now(UTC), ModelReadError("http_error", 429, 600))
        finally:
            writer.close()
        with self.assertRaisesRegex(ReplayDeferred, "等待服务恢复"):
            asyncio.run(replay(self.source, reports, target, model, 1))
        self.assertFalse(target.exists())
        self.assertFalse(model.requests)

    def test_deadline_drains_workers_and_preserves_an_explicit_incomplete_status(self):
        store = ResearchStore(self.root / "deadline.sqlite3")
        self.addCleanup(store.close)
        report = import_report(self.source, store, self.source.report(self.first), None)
        state = asyncio.run(run_report(store, report, NewsReader(), 1, timeout=0))
        self.assertEqual(state["reason"], "replay_timeout")
        self.assertEqual(state["running"], 0)
        self.assertEqual(store.latest().id, report.id)

    def test_unknown_future_demo_and_out_of_order_inputs_stop_before_the_model_call(self):
        for identifiers in ([], ["unknown"], [self.first, self.first], [self.second, self.first]):
            with self.subTest(identifiers=identifiers), self.assertRaises(ValueError):
                select_reports(self.source, identifiers)
        item = self.source.report(self.first)
        for change in ({"source": "demo"}, {"observedAt": NOW + timedelta(minutes=1)},
                       {"publishedAt": NOW + timedelta(seconds=1)}):
            row = item.evidence[0].model_copy(update=change)
            report = item.model_copy(update={"evidence": [row]})
            with patch.object(self.source, "report", return_value=report), self.assertRaisesRegex(
                ValueError, "ineligible_input"
            ):
                select_reports(self.source, [self.first])
        with self.assertRaisesRegex(ValueError, "separate_archive"):
            import_report(self.source, self.source, item, None)

    def test_level_and_move_checked_against_the_report_snapshot(self):
        report = self.source.report(self.first)
        rows = {row.id: row for row in report.evidence}
        prices, macros = source_rows(self.source, self.first)
        mark, = report.marks
        self.assertIsNone(mark_issue(mark, rows, prices, macros, "close"))
        self.assertEqual(mark_issue(mark.model_copy(update={"move": 1.1}), rows, prices, macros, "close"),
                         "mark_change")
        self.assertEqual(mark_issue(mark.model_copy(update={"value": 999}), rows, prices, macros, "close"),
                         "mark_evidence")
        altered = {**prices, (mark.id, mark.date): (mark.source, 101, 100)}
        self.assertEqual(mark_issue(mark, rows, altered, macros, "close"), "report_price")

    def test_task_evidence_must_match_the_exact_report_and_replayed_article(self):
        report = self.source.report(self.first)
        price = report.evidence[0]
        article = price.model_copy(update={"kind": "news", "id": "article", "title": "Original"})
        origin = SimpleNamespace(reportId=report.id, reportAsOf=report.createdAt,
                                 asOf=report.createdAt + timedelta(seconds=1), evidenceIds=[article.id])
        task = SimpleNamespace(origin=origin, createdAt=origin.asOf, evidence=[price, article],
                               steps=[SimpleNamespace(tool="compare_report", evidenceIds=[price.id])])
        self.assertEqual(linked_inputs(task, report, [article]), 2)
        self.assertIsNone(linked_inputs(task, report, [article.model_copy(update={"title": "Other"})]))
        task.evidence = [price.model_copy(update={"source": "other"}), article]
        self.assertIsNone(linked_inputs(task, report, [article]))
        task.evidence = [price, article]
        task.createdAt = report.createdAt
        self.assertIsNone(linked_inputs(task, report, [article]))

    def test_replay_does_not_copy_personal_focus_and_thesis_text(self):
        report = self.source.report(self.first)
        report.focus = ["personal-focus"]
        report.theses = [ThesisReview(thesisId="t", title="personal-title", revision=1, eventIds=[],
                                      evidenceIds=[], conclusion="personal-conclusion", nextCheck=None)]
        report.signals.append(Signal(id="personal", kind="thesis", title="personal-title",
                                     detail="personal-detail", instruments=[], evidenceIds=[]))
        target = ResearchStore(self.root / "private.sqlite3")
        self.addCleanup(target.close)
        prepared = import_report(self.source, target, report, None)
        self.assertNotIn("personal-", target.report(prepared.id).model_dump_json())
        self.assertEqual(report.theses[0].title, "personal-title")

    def test_macro_reading_at_same_value_but_other_vintage_does_not_pass(self):
        point = MacroPoint(date=date(2025, 11, 25), value=4.1, vintageDate=date(2025, 11, 26))
        series = _series("DGS2", [point])
        item = macro_evidence(series, point, NOW, "fred:DGS2")
        observations = {(series.id, point.date): (item.source, item.value, item.id, item.detail)}
        self.assertEqual(check_sources(SimpleNamespace(evidence=[item]), {}, observations), 1)
        revised = point.model_copy(update={"vintageDate": date(2025, 11, 27)})
        row = macro_evidence(series, revised, NOW, "fred:DGS2")
        with self.assertRaisesRegex(ValueError, "macro_input"):
            check_sources(SimpleNamespace(evidence=[row]), {}, observations)
