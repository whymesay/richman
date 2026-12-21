from datetime import UTC, date, datetime, timedelta
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from backend.research_agent import Investigation, collect
from backend.research_agent_queue import providers_for
from backend.research_capex import SUBJECT, assemble, SYMBOLS
from backend.research_agent_models import Assessment, ClaudeReading
from backend.research_claude import ClaudeError, Packet, _validate_citations
from backend.research_profit import ISSUERS
from backend.research_public import PublicFact
from backend.research_radar import _report
from backend.research_radar_followup import cycle_check
from backend.research_radar_investment import investment
from backend.research_radar_api import _event
from backend.research_radar_balance import capture, capture_growth, read_checks
from backend.research_radar_signals import screen
from backend.research_radar_store import acquire, count
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import CONFIG, result

NOW = datetime(2026, 12, 19, 2, tzinfo=UTC)


def raw():
    issuers = {}
    for ticker, company in zip(SYMBOLS, ["微软", "英伟达", "美光"]):
        source = ISSUERS["XNAS:" + ticker]
        rows = []
        for year in (2026, 2025):
            end = date(year, 12, 1)
            for label, value in zip(("营业收入", "净利润", "经营现金流", "购置固定资产支出"),
                                    (160, 40, 32, 24) if year == 2026 else (100, 30, 34, 10)):
                if label == "购置固定资产支出" and ticker != "MSFT":
                    continue
                rows.append(PublicFact(label=label, value=value * 1e6, unit="USD", date=end,
                                       start=end-timedelta(days=90), filed=date(2026,12,17), source=source,
                                       basis=company + "公告 · 单季 · 未审计", url="https://example.com/local"))
        issuers[ticker] = rows
    return issuers


class InvestmentTest(TestCase):
    def test_closed_fields_and_fully_recomputed_derivatives(self):
        raw_facts = raw()
        rows, facts = assemble(raw_facts)
        self.assertEqual(len(facts), 29)
        self.assertEqual(rows[0].spendGrowth, 140)
        packet = Packet(subject=SUBJECT, facts=facts, focus="capexCycle", demo=False, purpose="radar")
        self.assertIsNone(packet.evidence_issue(NOW))
        self.assertNotIn("example.com", packet.prompt())
        self.assertLess(len(packet.prompt().encode()), 5000)
        for i, name, value in [(8, "value", -10), (17, "source", "local"), (28, "basis", "notes"),
                               (3, "label", "note"), (9, "date", NOW.date()), (12, "unit", "private"),
                               (15, "value", 0), (1, "filed", NOW.date() + timedelta(days=1))]:
            changed = packet.model_copy(deep=True)
            setattr(changed.facts[i], name, value)
            self.assertIsNotNone(changed.evidence_issue(NOW))
        del raw_facts["NVDA"]
        self.assertEqual(assemble(raw_facts), ([], []))

    def test_requires_all_three_issuers_and_cash_evidence(self):
        _, facts = assemble(raw())
        p = Packet(subject=SUBJECT, focus="capexCycle", facts=facts, demo=False)
        claim = Assessment(text="需要核对供应商回款。", refs=["E9", "E18", "E27", "E10"])
        r = ClaudeReading(observation=claim, counterpoint=claim, nextCheck=claim)
        _validate_citations(r, p)
        for ref in claim.refs:
            wrong = r.model_copy(deep=True)
            wrong.observation.refs.remove(ref)
            with self.assertRaises(ClaudeError):
                _validate_citations(wrong, p)

    def test_follow_each_new_filing_once_even_after_event_expiry(self):
        def packet(name, facts):
            return Packet(focus="quality", subject="XNAS:" + name, facts=facts, demo=False)

        with patch.object(Packet, "evidence_issue", return_value=None):
            lead = investment({name: packet(name, facts) for name, facts in raw().items()}, NOW)
        later = NOW + timedelta(days=91)
        self.assertGreater(later, lead.expiresAt)
        rows = raw()
        for facts in rows.values():
            for f in facts:
                f.date += timedelta(days=91)
                f.start += timedelta(days=91)
                f.filed += timedelta(days=91)
        rows["MSFT"][2].value = 100e6
        rows["MU"][2].value = 50e6
        data = SimpleNamespace(historicalImport=False, historicalExtract=False)
        batch = SimpleNamespace(store=None, get=lambda *_: (None, SimpleNamespace(batch=data, fetchedAt=later)))
        with patch("backend.research_public_packets.public_packet",
                   side_effect=lambda _, name, *_args: ("ok", packet(name, rows[name]))):
            checks = list(cycle_check(lead, batch, later, set()))
            self.assertEqual([(r.kind, r.outcome) for r in checks],
                             [("cycleMSFT", "challenge"), ("cycleNVDA", "support"), ("cycleMU", "challenge")])
            self.assertEqual(checks[0].through.date(), rows["MSFT"][0].filed)
            finished = {(lead.key(), "cycleMSFT")}
            for f in rows["MU"]:
                f.date += timedelta(days=91)
            self.assertEqual([r.kind for r in cycle_check(lead, batch, later, finished)], ["cycleNVDA"])
            data.historicalImport = True
            self.assertFalse(list(cycle_check(lead, batch, later, set())))

    @skipUnless(os.getenv("RICHMAN_TEST_PUBLIC_ARCHIVE"), "optional issuer sample archive")
    def test_sample_three_announcements_and_one_automatic_review(self):
        with patch.dict(os.environ, {"RICHMAN_DATA_MODE": "live"}):
            sample = ResearchStore(Path(os.environ["RICHMAN_TEST_PUBLIC_ARCHIVE"]), read_only=True)
            self.addCleanup(sample.close)
            with sample.connect() as db:
                db.execute("BEGIN")
                leads, _, batch = screen(sample, db, NOW)
                lead = next(item for item in leads if item.topic == "capexCycle")
                audit = ResearchStore()
                self.addCleanup(audit.close)
                catalog = collect(sample, batch, lead.topic, NOW, lead=lead)
                session = Investigation(audit, acquire(audit, NOW), lambda: NOW, lead.packet, catalog)
                self.assertIn("conversionRule", session.prompt)
                self.assertEqual(session.exchange("evidence", "collectionStress"), {"status": "not_available"})
                result_rows = session.exchange("evidence", "MU.conversion")
                self.assertEqual(result_rows["watchable"], ["X1", "X3", "X4"])
                self.assertEqual([f["value"] for f in result_rows["facts"]], [1.6302, 23.2427, 69.4434, 17.2811])
                self.assertNotIn("url", str(result_rows))
                self.assertNotIn("4.7361", str(result_rows))
                self.assertEqual(providers_for("MU.conversion"), ("micron_ir",))
                self.assertEqual(session.exchange("web_fetch", "MU.conversion"),
                                 {"status": "limited", "facts": [], "watchable": []})
                self.assertFalse(session.fetch_used)
                sensitivity = session.exchange("sensitivity", "collectionStress")
                self.assertEqual(sensitivity["watchable"], [])
                self.assertEqual([f["value"] for f in sensitivity["facts"][-2:]], [1272260000, -235260000])
                answer = result(num_turns=4)
                answer["structured_output"].update(
                    comparison={"text": "情景试算下现金覆盖不足。", "refs": ["E27", "X1", "X9", "X10"]},
                    verdict="unresolved", trigger="decrease", watchRef="X1")
                session.finish(answer)
                answer["structured_output"]["comparison"]["refs"].remove("X9")
                with self.assertRaises(ClaudeError):
                    session.finish(answer)
                with audit.connect() as local:
                    event = SimpleNamespace(lead=lead, id=lead.key(), openedAt=NOW)
                    capture(local, batch, NOW, leads)
                    capture_growth(local, batch, NOW, leads)
                    rows = read_checks(local, event, NOW)
                    self.assertEqual({r.symbol: r.adjacent for r in rows}, {"NVDA": False, "MSFT": True, "MU": True})
                    self.assertEqual(next(r for r in rows if r.symbol == "MU").receivables, 44_175_000_000)
                    growth = {r.symbol: r.growth for r in rows}
                    self.assertIsNone(growth["NVDA"])
                    self.assertEqual(growth["MU"].spreadPp, 4.7361)
                    self.assertEqual(growth["MSFT"].spreadPp, -25.7598)
                    self.assertTrue(growth["MU"].imported)
                    self.assertEqual([r.conversion.marginGap for r in rows], [23.1591, 1.6302, -14.7043])
                    self.assertEqual(rows[1].conversion.previousGap, 23.2427)
                    self.assertEqual(rows[1].conversion.receivablesPct, 69.4434)
                    capture(local, batch, NOW + timedelta(minutes=1), leads)
                    capture_growth(local, batch, NOW + timedelta(minutes=1), leads)
                    self.assertEqual(read_checks(local, event, NOW), rows)
                    local.execute("UPDATE radar_balance SET payload=json_set(payload,'$.facts[2].value',0)")
                    with self.assertRaises(ValueError):
                        read_checks(local, event, NOW)
            self.assertEqual((lead.level, lead.direction), ("priority", "mixed"))
            self.assertEqual(lead.packet.facts[10].value, -7_030_000_000)
            store = ResearchStore()
            self.addCleanup(store.close)
            token = acquire(store, NOW)
            payload = result()
            payload["structured_output"]["observation"]["refs"] = ["E9", "E18", "E27", "E10"]
            batch = SimpleNamespace(feeds={}, store=store, get=lambda *_: (None, SimpleNamespace(batch=None)))
            with (patch("backend.research_radar.screen", return_value=([lead], {}, batch)),
                  patch("backend.research_claude._invoke", return_value=payload) as invoke):
                self.assertEqual(_report(store, token, NOW, CONFIG, lambda: NOW), "ready")
                self.assertIsNone(_report(store, token, NOW, CONFIG, lambda: NOW))
                invoke.assert_called_once()
                self.assertEqual(invoke.call_args.args[1], lead.packet.prompt())
            with store.connect() as db:
                self.assertEqual(count(db, NOW, "model"), 1)
                row = db.execute("""SELECT e.id,e.opened,e.updated,e.valid_until,e.closed,e.reason,e.seen,e.payload,e.model_state,
                                      c.id,c.started,c.packet,c.result,c.actual_micros FROM radar_event e
                                      JOIN claude_research_call c ON e.call_id=c.id""").fetchone()
                restored = _event(row)
                self.assertEqual([r.symbol for r in restored.cycle], list(SYMBOLS))
                self.assertEqual(restored.result.model, "vendor/actual-model")

    @skipUnless(os.getenv("RICHMAN_TEST_PUBLIC_ARCHIVE") and os.getenv("RICHMAN_TEST_MU_RELEASE"),
                "optional same-release sample")
    def test_supplement_only_uses_hash_matched_fields_from_the_active_announcement(self):
        from backend.research_agent import Continuation
        from backend.research_micron_timing import capture as archive, reparse, read, supplement
        from backend.research_public import FeedBatch
        from backend.research_radar import _merge

        sample = ResearchStore(Path(os.environ["RICHMAN_TEST_PUBLIC_ARCHIVE"]), read_only=True)
        audit = ResearchStore()
        self.addCleanup(sample.close)
        self.addCleanup(audit.close)
        later = NOW + timedelta(minutes=10)
        token = acquire(audit, later)
        with sample.connect() as source, audit.connect() as db:
            source.execute("BEGIN")
            leads, _, _ = screen(sample, source, NOW)
            lead = next(item for item in leads if item.topic == "capexCycle")
            _merge(db, [lead], {}, NOW)
            db.executemany("INSERT INTO public_research_feed VALUES(?,?,?,?,?,?)", source.execute(
                "SELECT * FROM public_research_feed WHERE source_key='micron_ir'"))
            db.execute("UPDATE public_research_feed SET data=json_remove(data,'$.micronPrior')")
            capture(db, FeedBatch(audit, db, NOW), NOW, [lead])
            self.assertTrue(reparse(db, Path(os.environ["RICHMAN_TEST_MU_RELEASE"]).read_bytes(), later))
            batch = FeedBatch(audit, db, later)
            archive(db, batch, later, [lead])
            self.assertIsNone(read(db, lead, NOW, NOW))
            timing = read(db, lead, NOW, later)
            self.assertEqual((timing.salesGrowthPct, timing.receivablesGrowthPct, timing.spreadPp),
                             (17.3044, 22.0405, 4.7361))
            self.assertEqual((timing.priorGapPp, timing.gapPp), (11.5658, 1.6302))
            self.assertIsNone(supplement(db, batch, lead, later, later))
            packet = supplement(db, batch, lead, NOW, later)
            self.assertEqual([f.value for f in packet.facts], [17.3044, 22.0405, 11.5658])
            catalog = {"muQuarter": packet, "MU.conversion": collect(audit, batch, lead.topic, later)["MU.conversion"]}
            session = Investigation(audit, token, lambda: later, lead.packet, catalog,
                                    prior=Continuation(report="1"*32, created=NOW, timing=True))
            self.assertEqual(session.exchange("evidence", "muQuarter")["watchable"], [])
            self.assertIn("X4", session.exchange("evidence", "MU.conversion")["watchable"])
            answer = result(num_turns=4)
            answer["structured_output"].update(
                comparison={"text": "应收增长快于营收，核查回款。", "refs": ["E28", "X1", "X2", "X3", "X4"]},
                verdict="challenges", trigger="increase", watchRef="X4")
            session.finish(answer)
            answer["structured_output"]["comparison"]["refs"].remove("X2")
            with self.assertRaises(ClaudeError):
                session.finish(answer)
            current = batch.get(audit, "micron_ir", later)[1].batch
            current.historicalImport = True
            self.assertIsNone(supplement(db, batch, lead, NOW, later))
            current.historicalImport = False
            db.execute("UPDATE radar_micron_timing SET payload=json_set(payload,'$.prior.end','2026-01-01')")
            self.assertIsNone(supplement(db, batch, lead, NOW, later))
