from datetime import UTC, date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend.research_claude import ClaudeError, Packet, _parse
from backend.research_public import PublicBatch, RealYieldDay, fetch_public, real_curve, refresh_feed, tips_url
from backend.research_public_packets import public_packet
from backend.research_rates import TreasuryDay
from backend.research_real_rates import SUBJECT, real_rate_study, validate_real_rates
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import result


NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
DATES = [date(2026, 11, 1) + timedelta(days=i) for i in range(30)]
RATES = [TreasuryDay(sessionDate=day, twoYearPct=3, tenYearPct=4 + i * .02) for i, day in enumerate(DATES)]
TIPS = [RealYieldDay(sessionDate=day, realPct=1.5 - i * .01) for i, day in enumerate(DATES)]


def xml(rows):
    text = '<feed xmlns="urn:atom"><title>DailyTreasuryRealYieldCurveRateData</title>'
    for day, value in rows:
        text += f"""<entry><content><properties xmlns="urn:data">
            <NEW_DATE>2026-12-{day:02d}T00:00:00</NEW_DATE><TC_10YEAR>{value}</TC_10YEAR>
            <TC_5YEAR>3.01</TC_5YEAR></properties></content></entry>"""
    return (text + '</feed>').encode()


class RealRatesTest(TestCase):
    def test_yearly_xml_rejects_wrong_curve_conflicts_and_does_not_look_ahead(self):
        raw = xml([(18, 2.6), (17, ""), (16, -.03), (15, 0)])
        with patch("backend.research_public._client", return_value=httpx.Client(transport=httpx.MockTransport(
                lambda req: httpx.Response(200, content=raw)))):
            batch = fetch_public("tips", NOW)
        self.assertEqual([row.realPct for row in batch.tips], [0, -.03])
        self.assertEqual(batch.facts[0].url, tips_url(2026))
        self.assertEqual(batch.facts[0].date, date(2026, 12, 16))
        for body in [raw.replace(b"RealYield", b"Yield"), b"<!DOCTYPE test>" + raw, xml([(1, 0), (1, 1)]),
                     raw.replace(b"</TC_10YEAR>", b"</TC_10YEAR><TC_10YEAR>4</TC_10YEAR>"), xml([(5, "NaN")])]:
            with self.assertRaises(ValueError):
                real_curve(body, NOW.date())

    def test_nominal_decomposition_rebuilds_both_intervals_and_enforces_citation_alignment(self):
        pairs, facts = real_rate_study(RATES, TIPS)
        self.assertEqual(len(pairs), 30)
        self.assertTrue(validate_real_rates(facts))
        self.assertEqual([f.value for f in facts[6:9]], [10, -5, 15])
        self.assertEqual([f.value for f in facts[12:]], [40, -20, 60])
        self.assertEqual((facts[6].start, facts[12].start), (DATES[-6], DATES[-21]))
        packet = Packet(focus="realRates", subject=SUBJECT, facts=facts, demo=False)
        self.assertIsNone(packet.evidence_issue(NOW))
        for index in range(len(facts)):
            changed = list(facts)
            changed[index] = facts[index].model_copy(update={"value": facts[index].value + .01})
            self.assertFalse(validate_real_rates(changed))
        for refs in (["E1", "E2", "E3"], ["E7", "E8", "E15"], ["E8", "E9"]):
            payload = result()
            payload["structured_output"]["observation"]["refs"] = refs
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_citations"):
                _parse(payload, packet, "call", NOW)
        payload["structured_output"]["observation"]["refs"] = ["E13", "E14", "E15"]
        self.assertEqual(len(_parse(payload, packet, "call", NOW).reading.observation.refs), 3)

    def test_gaps_never_silently_shorten_the_window(self):
        pairs, facts = real_rate_study(RATES, TIPS[:-1])
        self.assertEqual(len(pairs), 29)
        self.assertEqual(facts, [])
        self.assertEqual(real_rate_study(RATES[:-1], TIPS)[1], [])
        self.assertEqual(real_rate_study(RATES, [*TIPS, TIPS[-1]]), ([], []))
        pairs, facts = real_rate_study(RATES, TIPS[:-4] + TIPS[-3:])
        self.assertFalse(pairs[-3].connected)
        self.assertEqual(len(facts), 3)
        self.assertFalse(validate_real_rates(facts))
        _, facts = real_rate_study(RATES, TIPS[:-12] + TIPS[-10:])
        self.assertEqual(len(facts), 9)
        self.assertTrue(validate_real_rates(facts))

    def test_public_packet_reuses_both_feeds_and_blocks_inflight_secondary(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        with patch("backend.research_public.fetch_public", side_effect=[
            PublicBatch(facts=[], fingerprint="a", tips=TIPS), PublicBatch(facts=[], fingerprint="b", rates=RATES),
        ]) as fetch:
            refresh_feed(store, "tips", NOW)
            self.assertEqual(public_packet(store, "realRates", NOW), ("empty", None))
            refresh_feed(store, "treasury", NOW)
            status, packet = public_packet(store, "realRates", NOW)
            self.assertEqual(status, "ok")
            self.assertEqual(len(packet.facts), 15)
            self.assertNotIn("https", packet.prompt())
            from backend.research_real_rates import daily_projection
            from backend.research_agent_series import history
            rates = PublicBatch(facts=[], fingerprint="b", rates=RATES)
            tips = PublicBatch(facts=[], fingerprint="a", tips=TIPS)
            extended = daily_projection(packet, rates, tips)
            self.assertEqual([p.date for p in history(extended.facts[1], extended.facts)], DATES[:-11:-1])
            for index, count in [(4, 5), (7, 20)]:
                anchor = extended.facts[index]
                changes = history(anchor, extended.facts)
                self.assertEqual([point.date for point in changes], DATES[:-11:-1])
                for i, point in enumerate(changes):
                    self.assertEqual(point.start, DATES[-i-count-1])
                    self.assertAlmostEqual(point.value, (TIPS[-i-1].realPct - TIPS[-i-count-1].realPct) * 100)
            self.assertEqual(len(packet.facts), 15)
            rates.historicalImport = True
            self.assertIsNone(daily_projection(packet, rates, tips))
            with store.connect() as db:
                db.execute("UPDATE public_research_feed SET state='refreshing' WHERE source_key='treasury'")
            self.assertEqual(public_packet(store, "realRates", NOW), ("ineligible", None))
            self.assertEqual(fetch.call_count, 2)
