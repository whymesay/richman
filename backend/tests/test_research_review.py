from datetime import date, timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_claude import ClaudeConfig, Packet, _parse, analyze
from backend.research_microsoft import Quarter
from backend.research_nvidia import FREE, PRINCIPAL
from backend.research_public import RealYieldDay, PublicBatch, nvidia_report, refresh_feed, statement_facts, treasury_curve
from backend.research_rates import TreasuryDay
from backend.tests.test_research_public import curve
from backend.tests.test_research_nvidia import QUARTER, report as nvidia_html
from backend.research_review import compare, related_reports
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import CONFIG, FACT, NOW, PACKET, ROOT, result


class ReviewTest(TestCase):
    def test_nvidia_includes_principal_and_links_operands_in_order(self):
        facts = nvidia_report(nvidia_html(), QUARTER, NOW.date()).facts
        packet = Packet(subject="XNAS:NVDA", focus="quality", facts=facts, demo=False)
        response = result()
        response["structured_output"]["nextCheck"]["refs"] = [
            f"E{i}" for i, f in enumerate(facts, 1) if f.label in (FREE, "净利润")]
        saved = _parse(response, packet, "id", NOW)
        converted = compare(packet, saved, packet).cashBaseline
        self.assertEqual((converted.principal, converted.priorPrincipal), (2e6, 1e6))
        self.assertEqual([facts[int(k[1:])-1].value for k in converted.operandRefs], [50e6, 5e6, 2e6, 40e6, 4e6, 1e6])
        self.assertEqual(converted.cash, 43e6)
        next(f for f in facts if f.label == PRINCIPAL).value = 0
        self.assertIsNone(compare(packet, saved, packet).cashBaseline)

    def test_recover_next_quarter_after_two_new_reports_from_archive_only(self):
        self.enterContext(patch.dict(os.environ, {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_AUTO": "0",
        }, clear=True))
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "public.sqlite3")
        app = create_app(provider=DemoUsEquityProvider(), research_store=store)
        app.state.research.now = lambda: NOW
        self.enterContext(patch.object(ClaudeConfig, "from_env", return_value=CONFIG))
        batches = []
        for end in [date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30)]:
            facts = []
            for year in (end.year, end.year - 1):
                facts.extend(statement_facts(
                    {"营业收入": 100, "净利润": 20, "经营现金流": 40, "购置固定资产支出": end.month},
                    Quarter(end).start.replace(year=year), end.replace(year=year), end + timedelta(days=25),
                    "microsoft_ir", Quarter(end).url, "微软公告 · 单季 · 未审计"))
            batches.append(PublicBatch(facts=facts, fingerprint=end.isoformat()))
        with TestClient(app) as client:
            packet = Packet(subject="XNAS:MSFT", focus="quality", demo=False, facts=batches[0].facts)
            response = result()
            response["structured_output"]["nextCheck"]["refs"] = ["E2", "E6"]
            with patch("backend.research_claude._invoke", return_value=response):
                record = analyze(store, CONFIG, packet, NOW - timedelta(days=200))
            with patch("backend.research_public.fetch_public", side_effect=batches):
                for i in (200, 100, 5):
                    refresh_feed(store, "microsoft_ir", NOW - timedelta(days=i))
            with patch("backend.research_public.fetch_public", side_effect=AssertionError), \
                    patch("backend.research_claude._invoke", side_effect=AssertionError):
                def follow():
                    return client.get(ROOT + "/review", params={"recordId": record.id}).raise_for_status().json()[0]
                reading = follow()
                self.assertEqual(reading["checks"][0]["current"]["date"], "2026-09-30")
                self.assertEqual(reading["nextQuarter"]["quarter"], "2026-06-30")
                self.assertEqual(reading["nextQuarter"]["cash"], 34)
                self.assertEqual(reading["nextQuarter"]["refs"], [])
                self.assertEqual(reading["nextQuarter"]["origin"], "archived")
                with store.connect() as db:
                    db.execute("UPDATE public_research_feed SET state='refreshing' WHERE source_key LIKE '%:quarter:%'")
                self.assertIsNone(follow()["nextQuarter"])

    def test_related_paragraphs_require_every_exact_ref_and_keep_original_numbering(self):
        first = FACT.model_copy(update={"label": "营业收入", "source": "microsoft_ir"})
        second = first.model_copy(update={"label": "净利润"})
        old = Packet(focus="quality", subject="XNAS:MSFT", demo=False, facts=[first, second])
        reading = _parse(result(), old, "abc", NOW)
        reading.reading.counterpoint.refs = ["E2", "E1"]
        target = old.model_copy(update={"focus": "cash", "facts": [second, first]})
        saved = [(old, reading)]
        item, = related_reports(target, saved)
        self.assertEqual(item.model, "vendor/actual-model")
        self.assertEqual(len(item.claims), 3)
        self.assertEqual(item.claims[1].currentRefs, ["E1", "E2"])
        self.assertEqual(item.claims[1].original.refs, ["E2", "E1"])
        for update in ({"url": "https://example.org"}, {"basis": "另一个口径"}, {"value": first.value + .000001},
                       {"date": NOW.date()}, {"unit": "USD"}, {"filed": NOW.date()}):
            other = target.model_copy(update={"facts": [second.model_copy(update=update), first]})
            self.assertEqual([c.part for c in related_reports(other, saved)[0].claims], ["observation", "nextCheck"])
        for update in ({"subject": "XNAS:AAPL"}, {"focus": "quality"}, {"demo": True},
                       {"facts": [first, first, second]}, {"facts": [second]}):
            self.assertFalse(related_reports(target.model_copy(update=update), saved))

    def test_compares_unique_latest_values_even_when_previous_period_is_cited(self):
        last = FACT.model_copy(update={"date": date(2026, 12, 17), "value": 1})
        original = PACKET.model_copy(update={"facts": [FACT, last]})
        reading = _parse(result(), original, "abc", NOW)
        for change, update in [
            ("new_period", {"date": date(2026, 12, 18)}),
            ("revision", {"value": 2}),
            ("metadata", {"url": "https://home.treasury.gov/"}),
            ("unmatched", {"basis": "不可比"}),
            ("unmatched", {"start": date(2026, 12, 14)}),
            ("unchanged", {}),
        ]:
            current = PACKET.model_copy(update={"facts": [last.model_copy(update=update)]})
            review = compare(original, reading, current)
            self.assertEqual(review.checks[0].previousRef, "E2")
            self.assertEqual(review.checks[0].previous.value, 1)
            self.assertEqual(review.checks[0].change, change)
            self.assertEqual(review.checks[0].current is None, change == "unmatched")
        self.assertEqual(compare(original, reading, PACKET).checks[0].change, "unmatched")
        self.assertEqual(compare(original, reading, None).evidence, "unavailable")
        self.assertEqual(compare(original, reading, original.model_copy(update={"demo": True})).evidence, "unavailable")
        duplicate = original.model_copy(update={"facts": [FACT, last, last]})
        self.assertEqual(compare(original, reading, duplicate).checks[0].change, "unmatched")

    def test_isolates_next_five_observations_and_blocks_gaps_or_revised_anchor(self):
        def packet(day):
            data = treasury_curve(curve([(i, 4 + .01 * i, 4 + .02 * i) for i in range(1, day + 1)]), NOW.date())
            return PACKET.model_copy(update={"facts": data.facts}), data.rates

        initial, rates = packet(6)
        saved = _parse(result(), initial, "id", NOW)
        for day in (6, 7, 10, 11, 15):
            latest, rates = packet(day)
            window = compare(initial, saved, latest, rates=rates).nextCurve
            self.assertEqual(window.observations, min(day - 6, 5))
            self.assertEqual(window.status, "complete" if day >= 11 else "waiting")
            if day >= 11:
                self.assertEqual([f.value for f in window.changes], [5, 10, 5])
                self.assertEqual(window.changes[0].date, date(2026, 12, 11))
                self.assertEqual(window.changes[0].start, date(2026, 12, 6))
            else:
                self.assertFalse(window.changes)
        self.assertEqual(compare(initial, saved, latest, rates=rates[6:]).nextCurve.status, "missing")
        self.assertEqual(compare(initial, saved, latest, rates=rates[:6] + rates[-2:]).nextCurve.status, "missing")
        rates[5] = TreasuryDay(sessionDate=date(2026, 12, 6), tenYearPct=4.01, twoYearPct=4)
        self.assertEqual(compare(initial, saved, latest, rates=rates).nextCurve.status, "revised")

    def test_tips_context_never_uses_different_endpoints_or_changes_old_citations(self):
        values = [(i, 4 + .01 * i, 4 + .02 * i) for i in range(1, 12)]
        initial = PACKET.model_copy(update={"facts": treasury_curve(curve(values[:6]), NOW.date()).facts})
        latest = treasury_curve(curve(values), NOW.date())
        current = PACKET.model_copy(update={"facts": latest.facts})
        tips = [RealYieldDay(sessionDate=r.sessionDate, realPct=r.tenYearPct - 2) for r in latest.rates]
        saved = _parse(result(), initial, "id", NOW)
        original = initial.model_dump_json()

        def study(real):
            return compare(initial, saved, current, rates=latest.rates, tips=real).nextCurve

        both = study(tips)
        self.assertEqual(len(both.originalPairs), 6)
        self.assertEqual(len(both.followingPairs), 6)
        self.assertEqual(both.originalPairs[-1], both.followingPairs[0])
        self.assertTrue(all(x.compensationPct == 2 for x in both.originalPairs))
        self.assertIsNone(study(tips[:4] + tips[5:]).originalPairs)
        self.assertIsNone(study(tips[:-1]).followingPairs)
        self.assertIsNone(study(tips + tips[:1]).originalPairs)
        latest.rates[0].tenYearPct += .01
        changed = study(tips)
        self.assertIsNone(changed.originalPairs)
        self.assertEqual(changed.status, "complete")
        self.assertEqual(len(changed.followingPairs), 6)
        self.assertEqual(original, initial.model_dump_json())

    def test_cash_conversion_requires_two_consistent_reported_quarters_and_their_comparatives(self):
        def issuer(end, net=50, basis="单季"):
            facts = []
            for i in (0, 1):
                values = {"净利润": net if i == 0 else 40, "经营现金流": 80, "购置固定资产支出": 15}
                facts.extend(statement_facts(values, None, end.replace(year=end.year - i), None,
                                             "micron_ir", "https://example.org", basis))
            return Packet(subject="XNAS:MU", focus="quality", demo=False, facts=facts)

        previous = issuer(date(2026, 6, 1))
        next_one = issuer(date(2026, 9, 1))
        payload = result()
        payload["structured_output"]["nextCheck"]["refs"] = ["E1", "E4"]
        saved = _parse(payload, previous, "id", NOW)
        report = compare(previous, saved, next_one)
        self.assertEqual(report.cashBaseline.refs, ["E4", "E1", "E8", "E5"])
        self.assertEqual(report.cashBaseline.operandRefs, ["E2", "E3", "E6", "E7"])
        self.assertEqual(report.cashBaseline.operating, 80)
        self.assertEqual(report.cashBaseline.capex, 15)
        self.assertEqual(report.nextQuarter.cash, 65)
        self.assertEqual(report.nextQuarter.profit, 50)
        for invalid in (previous, issuer(date(2026, 12, 3)), issuer(date(2026, 9, 1), 0),
                        issuer(date(2026, 9, 1), basis="财年累计")):
            self.assertIsNone(compare(previous, saved, invalid).nextQuarter)
        next_one.facts[1].value += 1
        self.assertIsNone(compare(previous, saved, next_one).nextQuarter)

    def test_local_review_tracks_changes_without_reading_personal_data_or_spending(self):
        self.enterContext(patch.dict(os.environ, {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_AUTO": "0",
        }, clear=True))
        folder = Path(self.enterContext(TemporaryDirectory()))
        store = ResearchStore(folder / "public.sqlite3")
        personal = ResearchStore(folder / "personal.sqlite3")
        app = create_app(provider=DemoUsEquityProvider(), research_store=personal, public_research_store=store)
        app.state.research.now = lambda: NOW
        self.enterContext(patch.object(ClaudeConfig, "from_env", return_value=CONFIG))
        with TestClient(app) as client:
            self.assertEqual(client.get(ROOT + "/review").json(), [])
            prior = FACT.model_copy(update={"date": date(2026, 12, 15)})
            with patch("backend.research_claude._invoke", return_value=result()):
                earlier = analyze(store, CONFIG, Packet(focus="curve", subject="美国国债", facts=[prior], demo=False),
                                  NOW - timedelta(hours=2))
                saved = analyze(store, CONFIG, PACKET, NOW - timedelta(hours=1))
            changed = FACT.model_copy(update={"date": date(2026, 12, 17), "value": 20})
            with patch("backend.research_public.fetch_public", return_value=PublicBatch(facts=[changed], fingerprint="new")):
                refresh_feed(store, "treasury", NOW)
            with patch.object(personal, "connect", side_effect=AssertionError), \
                    patch("backend.research_public.fetch_public", side_effect=AssertionError), \
                    patch("backend.research_claude._invoke", side_effect=AssertionError):
                response = client.get(ROOT + "/review").raise_for_status()
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                row, = response.json()
                self.assertEqual((row["id"], row["model"]), (saved.id, saved.model))
                self.assertEqual(row["evidence"], "changed")
                self.assertEqual(row["checks"][0]["change"], "new_period")
                self.assertEqual(row["checks"][0]["current"]["value"], 20)
                self.assertNotIn("secret-token", response.text)
                pinned = client.get(ROOT + "/review", params={"recordId": earlier.id}).raise_for_status()
                original, = pinned.json()
                self.assertEqual(original["id"], earlier.id)
                self.assertEqual(original["checks"][0]["previous"]["date"], prior.date.isoformat())
                self.assertEqual(original["checks"][0]["current"]["value"], 20)
                missing = client.get(ROOT + "/review", params={"recordId": "missing"})
                self.assertEqual((missing.status_code, missing.json()["detail"]), (404, "claude_record_not_found"))
                with patch.dict(os.environ, {"RICHMAN_DATA_MODE": "demo"}):
                    self.assertEqual(client.get(ROOT + "/review").json(), [])
                    self.assertEqual(client.get(ROOT + "/review", params={"recordId": earlier.id}).status_code, 404)
                with store.connect() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM claude_research_call").fetchone()[0], 2)
                    db.execute("UPDATE claude_research_call SET result='{}' WHERE id=?", (saved.id,))
                self.assertEqual(client.get(ROOT + "/review").json(), [])
                self.assertEqual(client.get(ROOT + "/review", params={"recordId": saved.id}).status_code, 409)
