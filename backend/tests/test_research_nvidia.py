from datetime import UTC, date, datetime
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend.research_claude import Packet, focus_facts
from backend.research_nvidia import FREE, PRINCIPAL, PURCHASES, latest_nvidia_quarter
from backend.research_public import fetch_public, nvidia_report


TODAY = date(2026, 12, 18)
QUARTER = latest_nvidia_quarter(TODAY)


def report():
    def table(title, values, bridge=False):
        months = ["October 25,", "October 26,"] * 2
        years = [2026, 2025] * 2
        if bridge:
            months.insert(1, "July 26,")
            years.insert(1, 2026)
        data = [
            ["NVIDIA CORPORATION"], [title],
            ["(In millions)" if "CASH FLOWS" in title else "(In millions, except per share data)"],
            ["(Unaudited)"], ["Three Months Ended", "Nine Months Ended"], months, years,
        ]
        for label, nums in values.items():
            cells = [label]
            for n in [nums[0]] + ([99] if bridge else []) + [nums[1], 600, 400]:
                if n < 0:
                    cells.extend([str(n), ")"])
                    cells[-2] = "(" + str(-n)
                else:
                    cells.extend(["$", n])
            data.append(cells)
        return "<table>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in data) + "</table>"

    purchase = "Purchases related to property and equipment and intangible assets"
    principal = "Principal payments on property and equipment and intangible assets"
    operating = "Net cash provided by operating activities"
    profits = {"Gross profit": (70, 60), "Operating income": (60, 50), "Net income": (55, 45)}
    income = table("CONDENSED CONSOLIDATED STATEMENTS OF INCOME", {"Revenue": (100, 90), **profits})
    cash = table("CONDENSED CONSOLIDATED STATEMENTS OF CASH FLOWS", {
        "Net income": (55, 45), operating: (50, 40), purchase: (-5, -4), principal: (-2, -1),
    })
    bridge = table("RECONCILIATION OF GAAP TO NON-GAAP FINANCIAL MEASURES", {
        **{"GAAP " + k.lower(): value for k, value in profits.items()},
        "GAAP " + operating.lower(): (50, 40), purchase: (-5, -4), principal: (-2, -1), "Free cash flow": (43, 35),
    }, bridge=True)
    return (QUARTER.title + " November 17, 2026 NVIDIA (NASDAQ: NVDA) today reported revenue for the "
            "third quarter ended October 25, 2026, of USD. " + income + cash + bridge).encode()


class NvidiaTest(TestCase):
    def test_quarters_are_aligned_despite_intervening_quarter_and_ytd_columns(self):
        facts = nvidia_report(report(), QUARTER, TODAY).facts
        self.assertEqual(len(facts), 22)
        self.assertEqual([f.value for f in facts if f.label == FREE], [43000000, 35000000])
        self.assertEqual([f.value for f in facts if f.label == PURCHASES], [5000000, 4000000])
        self.assertEqual([f.value for f in facts if f.label == PRINCIPAL], [2000000, 1000000])
        self.assertEqual({f.date for f in facts}, {date(2026, 10, 25), date(2025, 10, 26)})
        self.assertTrue(all(f.start is None and f.filed == date(2026, 11, 17) for f in facts))
        self.assertFalse(any(f.label == "购置固定资产支出" for f in facts))
        for focus in ("quality", "cash"):
            packet = Packet(subject="XNAS:NVDA", focus=focus, demo=False, facts=focus_facts(focus, facts))
            self.assertIsNone(packet.evidence_issue())
            self.assertNotIn("https:", packet.prompt())
            self.assertTrue(packet.model_copy(update={"subject": "XNAS:MU"}).evidence_issue())
            modified = [f.model_copy(update={"value": 0}) if f.label == FREE else f for f in packet.facts]
            self.assertIn("无法核对", packet.model_copy(update={"facts": modified}).evidence_issue())

    def test_rejects_bad_periods_amounts_units_reconciliation_or_future_document(self):
        for before, after in [(b"October 26,", b"October 25,"), (b"July 26,", b"May 26,"),
                              (b"Nine Months Ended", b"Six Months Ended"), (b"(In millions)", b"(In thousands)"),
                              (b">43<", b">44<"), (b">55<", b">56<"), (b">(2<", b">(1<"),
                              (b"November 17, 2026", b"December 20, 2026")]:
            with self.subTest(before=before), self.assertRaises(ValueError):
                nvidia_report(report().replace(before, after, 1), QUARTER, TODAY)

    def test_january_year_end_url_and_previous_release_fallback(self):
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(404) if len(calls) == 1 else httpx.Response(200, content=report())

        with patch("backend.research_public._client", return_value=httpx.Client(transport=httpx.MockTransport(handler))):
            batch = fetch_public("nvidia_ir", datetime(2027, 2, 5, tzinfo=UTC))
        self.assertIsNotNone(batch)
        self.assertTrue(calls[0].endswith("/nvidia-announces-financial-results-for-fourth-quarter-and-fiscal-2027/"))
        self.assertEqual(calls[1:], [QUARTER.url])
