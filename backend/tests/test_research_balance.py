from datetime import UTC, date, datetime, timedelta
import json
from unittest import TestCase
from unittest.mock import patch

from backend.research_balance import _apple_rows, parse_balance
from backend.research_claude import ClaudeError, Packet, _parse
from backend.research_public import balance_facts, cached_feed, microsoft_report, refresh_feed
from backend.research_public_packets import public_packet
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import result
from backend.tests.test_research_microsoft import report, QUARTER, CUTOFF


NOW = datetime(2026, 8, 11, 12, tzinfo=UTC)
ROWS = [
    ("Cash and cash equivalents", 10, 12), ("Accounts receivable, net", 15, 20),
    ("Inventories", 25, 24), ("Total current assets", 75, 80), ("Total assets", 130, 160),
    ("Total current liabilities", 50, 100), ("Total liabilities", 95, 125),
    ("Total stockholders' equity", 35, 35), ("Total liabilities and stockholders' equity", 130, 160),
]


def table(rows=ROWS):
    def line(*cells):
        return "<tr>" + "".join(f"<td>{x}</td>" for x in cells) + "</tr>"
    return ("BALANCE SHEETS (In millions) (Unaudited)<table>" + line("June 30, 2026", "June 30, 2025")
            + "".join(line(*row) for row in rows) + "</table>").encode()


class BalanceTest(TestCase):
    def test_microsoft_historical_table_headers_inside_rows(self):
        document = table().replace(b"BALANCE SHEETS (In millions) (Unaudited)<table>",
                                   b"<table><tr><td>BALANCE SHEETS</td></tr>"
                                   b"<tr><td>(In millions) (Unaudited)</td></tr>")
        self.assertEqual(parse_balance(document, "microsoft_ir", QUARTER.end),
                         parse_balance(table(), "microsoft_ir", QUARTER.end))
        with self.assertRaises(ValueError):
            parse_balance(document.replace(b"millions", b"billions"), "microsoft_ir", QUARTER.end)

    def test_issuer_crossfoot_and_recompute_both_observations_before_spending(self):
        batch = microsoft_report(report() + table(), QUARTER, CUTOFF)
        latest, prior = batch.balance
        self.assertEqual((latest.asOf, prior.asOf), (QUARTER.end, date(2025, 6, 30)))
        facts = balance_facts(batch)
        self.assertEqual(len(facts), 24)
        self.assertEqual([f.value for f in facts[8:12]], [25000000, 1.5, 73.0769, 53.3333])
        self.assertEqual(facts[20].value, -20000000)
        packet = Packet(facts=facts, focus="balance", subject="XNAS:MSFT", demo=False)
        self.assertIsNone(packet.evidence_issue(NOW))
        self.assertNotIn("https:", packet.prompt())
        self.assertIsNotNone(packet.model_copy(update={"subject": "XNAS:MU"}).evidence_issue(NOW))
        for index in (3, 6, 8, 9, 10, 11, 19, 21):
            altered = list(facts)
            altered[index] = facts[index].model_copy(update={"value": facts[index].value + 1})
            self.assertIsNotNone(packet.model_copy(update={"facts": altered}).evidence_issue(NOW))
        for refs in (["E1"], ["E4", "E5"], ["E10", "E21"]):
            response = result()
            response["structured_output"]["observation"]["refs"] = refs
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_citations"):
                _parse(response, packet, "call", NOW)
        response["structured_output"]["observation"]["refs"] = ["E10", "E22"]
        self.assertEqual(_parse(response, packet, "call", NOW).reading.observation.refs, ["E10", "E22"])

    def test_bad_supplement_never_contaminates_cash_or_income(self):
        expected = microsoft_report(report(), QUARTER, CUTOFF)
        for body in [table() + table(), table(ROWS[:-1]), table(ROWS + [ROWS[1]]),
                     table().replace(b"millions", b"thousands"), table().replace(b"2025", b"2024"),
                     table().replace(b"June 30, 2026", b"June 29, 2026"), table().replace(b">35<", b">36<"),
                     table().replace(b">25<", b">120<"), table().replace(b">50<", b">0<"),
                     table().replace(b">20<", b">30</td><td>40<")]:
            with self.subTest(body=body[:60]):
                batch = microsoft_report(report() + body, QUARTER, CUTOFF)
                self.assertIsNone(batch.balance)
                self.assertEqual(batch.facts, expected.facts)
                self.assertEqual(balance_facts(batch), [])

    def test_apple_and_nvidia_headers_and_combined_cash(self):
        text = """Apple Inc.
CONDENSED CONSOLIDATED BALANCE SHEETS (Unaudited)
(In millions, except shares)
June 27, September 27,
2026 2025
Cash and cash equivalents $ 7,500 $ 8,400
Vendor non-trade receivables 18,000 2,400
Accounts receivable, net 1,000 1,250"""
        dates, rows = _apple_rows(text)
        self.assertEqual(dates, [date(2026, 6, 27), date(2025, 9, 27)])
        self.assertEqual(rows[-1], ["Accounts receivable, net", "1,000", "1,250"])
        _, tracked = _apple_rows(text + "\nTo t a l c u r r e n t a s s e t s 150,000 140,000")
        self.assertEqual(tracked[-1], ["Total current assets", "150,000", "140,000"])
        with self.assertRaises(ValueError):
            _apple_rows(text.replace("millions", "billions"))
        nvda = table().replace(b"BALANCE SHEETS (In millions) (Unaudited)", b"").replace(
            b"<tr><td>June 30, 2026</td><td>June 30, 2025</td></tr>",
            b"<tr><td>NVIDIA CORPORATION</td></tr><tr><td>CONDENSED CONSOLIDATED BALANCE SHEETS</td></tr>"
            b"<tr><td>(In millions)</td></tr><tr><td>(Unaudited)</td></tr>"
            b"<tr><td>January 25,</td><td>January 26,</td></tr><tr><td>2026</td><td>2025</td></tr>"
        ).replace(b"Total stockholders'", b"Shareholders'").replace(b"stockholders'", b"shareholders'").replace(
            b"Cash and cash equivalents", b"Cash, cash equivalents and marketable securities")
        balances = parse_balance(nvda, "nvidia_ir", date(2026, 1, 25))
        self.assertTrue(all(b.includesSecurities for b in balances))

    def test_mcp_and_prior_balance_use_distinct_versions_from_same_download(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        previous = microsoft_report(report() + table(), QUARTER, CUTOFF)
        current = microsoft_report(report() + table().replace(b">25<", b">27<"), QUARTER, CUTOFF)
        with patch("backend.research_public.fetch_public", side_effect=[previous, current]) as fetch:
            refresh_feed(store, "microsoft_ir", NOW)
            refresh_feed(store, "microsoft_ir", NOW + timedelta(days=1))
            batch = cached_feed(store, "microsoft_ir").batch
            self.assertIsNone(batch.previous)
            self.assertEqual(batch.previousBalance.facts, balance_facts(previous))
            status, packet = public_packet(store, "MSFT.balance", NOW + timedelta(days=1))
            self.assertEqual(status, "ok")
            self.assertEqual(packet.facts, balance_facts(current))
            self.assertEqual(len(json.loads(packet.prompt())["groups"]), 2)
            self.assertEqual(fetch.call_count, 2)
