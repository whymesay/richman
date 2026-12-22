from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import sqlite3
from unittest import TestCase, skipUnless
from unittest.mock import patch
from xml.sax.saxutils import escape

import httpx

from backend.research_public import nvidia_report, snapshot_feed
from backend.research_radar import _report
from backend.research_radar_feeds import Headline, URLS, _refresh_document, parse_titles, read_document
from backend.research_radar_issuer import accept_quarter, embedded_quarter
from backend.research_radar_store import acquire, count
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import CONFIG, result
from backend.tests.test_research_nvidia import QUARTER, report

NOW = datetime(2026, 11, 17, 22, 30, tzinfo=UTC)
ARTICLE = Headline(title=QUARTER.title, url=QUARTER.url.rstrip("/"),
                   at=NOW.replace(hour=21, minute=20), updatedOnly=False)


def xml(body):
    text = body.decode().split("November 17, 2026 ", 1)[1]
    return f"""<rss><channel><item><title>{ARTICLE.title}</title>
    <link>{ARTICLE.url}</link><guid>{ARTICLE.url}</guid><contentType>releases</contentType>
    <pubDate>Tue, 17 Nov 2026 21:20:00 GMT</pubDate>
    <content>{escape(text)} UNTRUSTED_MARKETING</content></item></channel></rss>""".encode()


class NewsroomTest(TestCase):
    def setUp(self):
        self.samples = os.getenv("RICHMAN_TEST_AIHOT_RSS")
        self.archive = os.getenv("RICHMAN_TEST_PUBLIC_ARCHIVE")
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.token = acquire(self.store, NOW)
        self.invoke = self.enterContext(patch("backend.research_claude._invoke", return_value=result()))

    def refresh(self, body):
        def serve(request):
            self.assertEqual(str(request.url), URLS["nvda"])
            return httpx.Response(200, content=body)
        self.assertEqual(_refresh_document(self.store, "nvda", NOW, self.token, None, 0, lambda: NOW,
                                           httpx.MockTransport(serve)), "ok")

    def test_same_response_updates_issuer_radar_and_model_once(self):
        strong = report().replace(b">90<", b">85<", 1)
        self.refresh(xml(strong))
        with self.store.connect() as db:
            expected = nvidia_report(strong, QUARTER, NOW.date())
            prior = snapshot_feed(db, "nvidia_ir", NOW)
            self.assertEqual(prior.batch.facts, expected.facts)
            self.assertFalse(accept_quarter(db, expected, NOW + timedelta(hours=2)))
            self.assertEqual(count(db, NOW, "data"), 1)
            self.assertNotIn("UNTRUSTED", prior.batch.model_dump_json())
        self.assertEqual(_report(self.store, self.token, NOW, CONFIG, lambda: NOW, aihot_enabled=True), "ready")
        self.assertIsNone(_report(self.store, self.token, NOW, CONFIG, lambda: NOW, aihot_enabled=True))
        self.invoke.assert_called_once()
        prompt = self.invoke.call_args.args[1]
        for excluded in ("UNTRUSTED", "https:", ARTICLE.title, "NASDAQ: NVDA"):
            self.assertNotIn(excluded, prompt)
        with self.store.connect() as db:
            self.assertEqual(count(db, NOW, "model"), 1)
            self.assertEqual(db.execute("SELECT family,model_state FROM radar_event").fetchall(), [("NVDA", "ready")])

    def test_mismatched_entries_and_same_quarter_cannot_replace_issuer_rows(self):
        real = xml(report())
        for body in (real.replace(b"21:20", b"22:20"), real.replace(b"releases", b"article"),
                     real.replace(b"<guid>", b"<guid>different"), real.replace(b"<item>", b"<item><guid>x</guid>"),
                     real.replace(b"<content>", b"<modDate>Fri, 20 Nov 2026 15:00:00 GMT</modDate><content>")):
            self.assertIsNone(embedded_quarter(body, [ARTICLE], NOW))
        self.assertIsNone(embedded_quarter(real, [ARTICLE], NOW - timedelta(days=1)))
        self.assertIsNone(embedded_quarter(real, [ARTICLE], NOW + timedelta(days=9)))
        self.assertIsNone(embedded_quarter(real, [ARTICLE.model_copy(update={"updatedOnly": True})], NOW))
        with self.store.connect() as db:
            db.execute("""INSERT INTO public_research_feed(source_key,state,attempted,next_attempt)
                          VALUES('nvidia_ir','refreshing',?,?)""", ((NOW-timedelta(seconds=4)).isoformat(), NOW.isoformat()))
            self.assertFalse(accept_quarter(db, embedded_quarter(real, [ARTICLE], NOW), NOW))

    def test_bad_cash_reconciliation_keeps_the_headline_only(self):
        self.refresh(xml(report().replace(b">43<", b">44<", 1)))
        with self.store.connect() as db:
            self.assertFalse(snapshot_feed(db, "nvidia_ir", NOW).batch)
            self.assertEqual(read_document(db, "nvda", NOW).headlines, [ARTICLE])
        self.assertIsNone(_report(self.store, self.token, NOW, CONFIG, lambda: NOW, aihot_enabled=True))
        self.invoke.assert_not_called()

    @skipUnless(os.getenv("RICHMAN_TEST_AIHOT_RSS") and os.getenv("RICHMAN_TEST_PUBLIC_ARCHIVE"),
                "optional official RSS and independent quarterly filing")
    def test_official_rss_matches_direct_filing_and_waits_for_cash_confirmation(self):
        body = (Path(self.samples) / "nvda.xml").read_bytes()
        headlines = parse_titles("nvda", body, NOW)
        self.assertIn(ARTICLE, headlines)
        release = embedded_quarter(body, headlines, NOW)
        connection = sqlite3.connect(Path(self.archive).as_uri() + "?mode=ro", uri=True)
        self.addCleanup(connection.close)
        independent = snapshot_feed(connection, "nvidia_ir", datetime(2026, 12, 19, tzinfo=UTC)).batch
        self.assertEqual(release.facts, independent.facts)
        self.assertEqual(release.balance, independent.balance)
        self.assertEqual(release.shares, independent.shares)
        self.refresh(body)
        self.assertIsNone(_report(self.store, self.token, NOW, CONFIG, lambda: NOW, aihot_enabled=True))
        self.invoke.assert_not_called()
        with self.store.connect() as db:
            # A separate supply-chain release can coexist with the quarterly
            # filing. The filing must not also produce a generic release alert.
            expected = [("NVDA", "local")]
            for item in headlines:
                if item.at == NOW.replace(minute=18) and "Supply Chain" in item.title:
                    self.assertNotEqual(item.url, ARTICLE.url)
                    expected.append(("nvda/batch/" + item.at.isoformat(), "local"))
            self.assertCountEqual(db.execute("SELECT family,model_state FROM radar_event").fetchall(), expected)
            from backend.research_agent import Investigation, snapshot
            from backend.research_agent_queue import candidate_topics
            from backend.research_public import FeedBatch
            from backend.tests.test_research_claude import PACKET
            db.execute("BEGIN")
            choices = candidate_topics(db, NOW)
            target = choices["NVDA.cash"]
            cash = snapshot(self.store, FeedBatch(self.store, db, NOW), "NVDA.cash", NOW)
            session = Investigation(self.store, self.token, lambda: NOW, PACKET,
                                    {"NVDA.cash": cash}, candidates=choices)
            selected = session.exchange("evidence", "NVDA.cash")
            matched = [r for r in session.rows if r.ref in selected["pursuable"]]
            self.assertEqual({r.fact.label for r in matched}, {"净利率", "营业收入", "净利润", "经营现金流"})
            self.assertTrue(all(r.fact in target.packet.facts for r in matched))
            self.assertNotIn(ARTICLE.title, session.prompt)
            self.assertIsNone(choices.get("MU.cash"))
            self.invoke.assert_not_called()
