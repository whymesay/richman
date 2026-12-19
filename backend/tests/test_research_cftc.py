from datetime import UTC, date, datetime
import json
from unittest import TestCase

from backend.research_cftc import CONTRACTS, PositionPoint, adjacent_reports, position_windows
from backend.research_claude import ClaudeError, Packet, _parse
from backend.research_public import futures_positions, position_rate_facts
from backend.research_rates import TreasuryDay


TODAY = date(2026, 12, 15)


def samples(days=(14, 8, 1)):
    return [
        {"report_date_as_yyyy_mm_dd": f"2026-12-{day:02d}T00:00:00.000", "cftc_contract_market_code": code,
         "contract_market_name": name, "open_interest_all": "250", "asset_mgr_positions_long": str(100 + day),
         "asset_mgr_positions_short": "50", "lev_money_positions_long": "20", "lev_money_positions_short": "115"}
        for day in days for code, (name, _) in CONTRACTS.items()
    ]


def parse(rows, today=TODAY):
    return futures_positions(json.dumps(rows).encode(), today)


class PositionTest(TestCase):
    def test_retains_each_side_and_validates_the_net_and_interest(self):
        row = parse(samples()).positions[0].observations[-1]
        self.assertEqual((row.sides.managersLong, row.sides.managersShort), (114, 50))
        self.assertEqual((row.sides.leveragedLong, row.sides.leveragedShort), (20, 115))
        self.assertIsNone(PositionPoint.model_validate(row.model_dump(exclude={"sides"})).sides)
        for change in ({"managersLong": 115}, {"leveragedShort": -1}, {"managersLong": 240, "managersShort": 176}):
            raw = row.model_dump()
            raw["sides"].update(change)
            with self.assertRaises(ValueError):
                PositionPoint.model_validate(raw)

    def test_cadence_transition_and_missing_semiweekly_report(self):
        for left, right, adjacent in [(8, 14, True), (14, 16, True), (16, 21, True),
                                      (8, 16, False), (14, 21, False), (16, 23, False), (16, 18, False)]:
            self.assertEqual(adjacent_reports(date(2026, 12, left), date(2026, 12, right)), adjacent)
        current = futures_positions(json.dumps(samples([16, 14, 8])).encode(), date(2026, 12, 18))
        self.assertEqual(len(current.facts), 21)
        self.assertEqual(current.facts[3].value, 2)
        self.assertEqual(current.positions[0].breaks, [])
        missing = futures_positions(json.dumps(samples([21, 14, 8])).encode(), date(2026, 12, 23))
        self.assertEqual(len(missing.facts), 15)
        self.assertEqual(missing.positions[0].breaks, [date(2026, 12, 21)])

    def test_paired_facts_require_latest_continuous_windows_and_same_window_citations(self):
        days = [1, 8, 14, 16, 21]
        rows = samples(days)
        for row in rows:
            if row["report_date_as_yyyy_mm_dd"].startswith("2026-12-21"):
                row["open_interest_all"] = "500"
        positions = futures_positions(json.dumps(rows).encode(), date(2026, 12, 23)).positions
        rates = [TreasuryDay(sessionDate=date(2026, 12, day), twoYearPct=3, tenYearPct=4 + day / 100)
                 for day in days]
        latest = rates[-1].sessionDate
        paired = position_windows(positions, rates)
        self.assertEqual(len(paired), 4)
        self.assertEqual(paired[0].tenYearBp, 5)
        self.assertEqual(paired[0].managersChange, 5)
        self.assertAlmostEqual(paired[0].managersSharePp, (71 / 500 - 66 / 250) * 100)
        self.assertEqual(paired[0].leveragedChange, 0)
        self.assertEqual(paired[0].leveragedSharePp, 19)
        self.assertFalse(position_rate_facts(position_windows(positions, rates[:-1]), latest))
        self.assertFalse(position_rate_facts(position_windows(positions, rates + rates[:1]), latest))
        gaps = position_windows(positions, rates[:2] + rates[3:])
        self.assertIsNone(gaps[1].tenYearBp)
        self.assertEqual(len(position_rate_facts(gaps, latest)), 6)
        facts = position_rate_facts(paired, latest)
        self.assertEqual(len(facts), 18)
        packet = Packet(subject="美债收益率与期货净仓", focus="positionRates", facts=facts, demo=False)
        self.assertIsNone(packet.evidence_issue())
        self.assertNotIn("https", packet.prompt())
        self.assertTrue(packet.model_copy(update={"facts": facts[1:]}).evidence_issue())
        self.assertTrue(packet.model_copy(update={"facts": facts[:6] + facts[12:]}).evidence_issue())
        self.assertNotIn("2026-12-01", packet.prompt())
        claim = {"text": "观察区间内变化。", "refs": ["E1", "E3"]}
        payload = {"modelUsage": {"actual/model": {}}, "structured_output": {
            "observation": claim, "counterpoint": claim, "nextCheck": claim,
        }}
        now = datetime(2026, 12, 24, tzinfo=UTC)
        self.assertEqual(_parse(payload, packet, "example", now).reading.observation.refs, claim["refs"])
        for refs in (["E1"], ["E1", "E8"], ["E7", "E2"]):
            claim["refs"] = refs
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_citations"):
                _parse(payload, packet, "example", now)

    def test_date_order_signed_open_interest_share_and_changes(self):
        batch = parse(list(reversed(samples())))
        self.assertEqual(len(batch.facts), 21)
        self.assertEqual([p.date.day for p in batch.positions[0].observations], [1, 8, 14])
        self.assertEqual([f.value for f in batch.facts[:7]], [250, 64, 25.6, 6, -95, -38, 0])
        self.assertEqual(batch.facts[3].start, date(2026, 12, 8))
        prompt = Packet(subject="金融期货持仓", focus="positions", demo=False, facts=batch.facts).prompt()
        self.assertNotIn("2026-12-01", prompt)
        self.assertNotIn("https", prompt)
        self.assertNotIn("observations", prompt)

    def test_no_change_across_missing_report(self):
        data = parse(samples()[:3] + samples()[-3:])
        self.assertEqual(len(data.facts), 15)
        self.assertFalse(any(f.start for f in data.facts))

    def test_unmatched_contract_or_report_unsafe_counts_rejected(self):
        for key, value in (("open_interest_all", "0"), ("asset_mgr_positions_long", "251"),
                           ("lev_money_positions_long", "-9"), ("asset_mgr_positions_short", "2.5"),
                           ("report_date_as_yyyy_mm_dd", "2026-12-24"), ("contract_market_name", "MICRO BITCOIN"),
                           ("cftc_contract_market_code", "000000")):
            rows = samples()
            rows[0][key] = value
            with self.assertRaises(ValueError):
                parse(rows)
        for rows in [samples()[1:], samples() + samples()[:1], [], samples()[:3]]:
            with self.assertRaises(ValueError):
                parse(rows)
