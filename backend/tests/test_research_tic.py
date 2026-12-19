from datetime import date
from unittest import TestCase

from backend.research_public import international_flows
from backend.research_claude import Packet
from backend.research_tic import CATEGORIES


TODAY = date(2026, 12, 18)


def table(months, *, unit="Millions of dollars", total=-20):
    header = ["country", "country_code", "date"] + [
        f"for_lt_{code}_{field}" for code in CATEGORIES for field in ("pos", "net", "valchg")
    ]
    lines = [
        "Table 1: U.S. Long-Term Securities Held by Foreign Residents",
        "A positive number for net U.S. sales to foreigners denotes an increase in a foreign position",
        unit, "\t".join(header),
    ]
    for month in months:
        fields = ["Grand Total", "99996", month, "100", str(total), "-33",
                  "25", "40", "2", "25", "-10", "0", "25", "-30", "10", "25", "-20", "-45"]
        lines.append("\t".join(fields))
    return "\r\n".join(lines).encode()


class TicTest(TestCase):
    def test_selected_regions_are_not_added_to_grand_total_or_to_prompt(self):
        base = table(["2026-10", "2026-09"])
        latest = base.splitlines()[-2]
        regional = latest.replace(b"Grand Total\t99996", b"Japan\t42609")
        official = latest.replace(b"Grand Total\t99996", b"Of Which: Foreign Official\t99990")
        wrong = latest.replace(b"Grand Total\t99996", b"Other\t41408")
        suppressed = latest.replace(b"Grand Total\t99996", b"Singapore\t46019").replace(b"-45", b"n.a.")
        body = b"\r\n".join([base, regional, wrong, suppressed, official])
        batch = international_flows(body, TODAY)
        self.assertEqual([row.code for row in batch.flows[0].segments], ["99990", "42609"])
        self.assertEqual(batch.flows[1].segments, [])
        self.assertEqual(batch.facts, international_flows(base, TODAY).facts)
        prompt = Packet(focus="flows", subject="美国跨境证券资金", facts=batch.facts, demo=False).prompt()
        self.assertNotIn("日本", prompt)
        self.assertNotIn("官方机构", prompt)
        with self.assertRaises(ValueError):
            international_flows(body + b"\r\n" + regional, TODAY)

    def test_flow_is_not_stock_or_valuation(self):
        body = table(["2026-08", "2026-10", "2026-09", "2026-12"])
        result = international_flows(body, TODAY)
        self.assertEqual([m.month.month for m in result.flows], [10, 9, 8])
        self.assertEqual([f.value for f in result.facts[-4:]], [-20, 25, -45, -60])
        self.assertEqual(result.facts[-1].start, date(2026, 8, 1))
        self.assertEqual(result.facts[-1].unit, "百万美元")

    def test_month_gaps_and_historical_break_never_bridged(self):
        for months in [["2026-08", "2026-10", "2026-07"], ["2023-02", "2023-01", "2022-12"]]:
            result = international_flows(table(months), TODAY)
            self.assertEqual(len(result.flows), 1)
            self.assertEqual(len(result.facts), 15)

    def test_no_substitution_when_units_missing_or_sums_do_not_reconcile(self):
        months = ["2026-10"]
        for body in (table(months, unit="Dollars"), table(months, total=2000), table(months * 2),
                     table(months).replace(b"99996", b"99990"), table(months).replace(b"for_lt_eqty_net", b"bad"),
                     table(months).replace(b"-45", b"n.a.")):
            with self.assertRaises(ValueError):
                international_flows(body, TODAY)
