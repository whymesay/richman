from datetime import UTC, date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend.research_microsoft import Quarter, latest_quarter
from backend.research_claude import Packet, focus_facts
from backend.research_public import cached_feed, microsoft_report, public_usage, refresh_feed
from backend.research_store import ResearchStore


QUARTER = Quarter(date(2026, 6, 30))
CUTOFF = date(2026, 8, 10)


def table(name, entries):
    def row(cells):
        return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"
    return ("<table><caption>" + name + " (In millions) (Unaudited)</caption>"
            + row(["", "Three Months Ended June 30,", "Twelve Months Ended June 30,"])
            + row(["", "2026", "2025", "2026", "2025"])
            + "".join(row([key, value, "(10)" if key.startswith("Additions") else "$10", "800", "760"]) for key, value in entries) + "</table>")


def report(net="$25"):
    return ("REDMOND, Wash. — July 29, 2026 — Microsoft Corp. today announced the following results for the "
            "quarter ended June 30, 2026, as compared to the corresponding period of last fiscal year: "
            + table("INCOME STATEMENTS", [("Total revenue", "1,000"), ("Gross margin", "502"),
                                          ("Operating income", "50"), ("Net income", "$25")])
            + table("CASH FLOWS STATEMENTS", [("Net income", net), ("Net cash from operations", "60"),
                                              ("Additions to property and equipment", "(45)")])).encode()


class MicrosoftTest(TestCase):
    def test_recompute_cached_ratios_and_free_cash_before_model_call(self):
        batch = microsoft_report(report(), QUARTER, CUTOFF)
        for focus in ("quality", "cash"):
            packet = Packet(focus=focus, subject="XNAS:MSFT", facts=focus_facts(focus, batch.facts), demo=False)
            self.assertIsNone(packet.evidence_issue())
            for index, fact in enumerate(packet.facts):
                if fact.unit != "%" and not fact.label.startswith("自由现金流"):
                    continue
                for update in ({"value": fact.value + 0.0001}, {"url": "https://www.microsoft.com/other"},
                               {"filed": CUTOFF}):
                    changed = packet.model_copy(deep=True)
                    changed.facts[index] = fact.model_copy(update=update)
                    self.assertIn("复算", changed.evidence_issue())

    def test_conditional_request_only_on_matched_issuer_url(self):
        now = datetime(2026, 8, 10, 14, tzinfo=UTC)
        store = ResearchStore()
        self.addCleanup(store.close)
        requests = []
        headers = {"ETag": 'W/"rev-1"', "Last-Modified": "Wed, 29 Jul 2026 12:00:00 GMT"}

        def serve(request):
            requests.append(request)
            if len(requests) == 1:
                return httpx.Response(200, headers=headers, stream=httpx.ByteStream(report()))
            if str(request.url) != QUARTER.url:
                return httpx.Response(404)
            return httpx.Response(304)

        def client():
            return httpx.Client(transport=httpx.MockTransport(serve))

        with patch("backend.research_public._client", client):
            refresh_feed(store, "microsoft_ir", now)
            initial = cached_feed(store, "microsoft_ir")
            for day, attempts in ((now + timedelta(days=1), 1), (now.replace(month=10), 2)):
                refresh_feed(store, "microsoft_ir", day)
                current = cached_feed(store, "microsoft_ir")
                self.assertEqual((current.state, current.batch, current.fetchedAt), ("ok", initial.batch, now))
                self.assertEqual(current.checkedAt, day)
                usage = public_usage(store, "microsoft_ir", day)
                self.assertEqual((usage.requestsToday, usage.bodyBytesToday), (attempts, 0))
                self.assertEqual(requests[-1].headers["If-None-Match"], headers["ETag"])
                self.assertEqual(requests[-1].headers["If-Modified-Since"], headers["Last-Modified"])
        self.assertEqual(len(requests), 4)
        for request in (requests[0], requests[2]):
            self.assertNotIn("If-None-Match", request.headers)
            self.assertNotIn("If-Modified-Since", request.headers)

    def test_calendar_versus_fiscal_year_rollover(self):
        self.assertEqual(latest_quarter(CUTOFF), QUARTER)
        self.assertIn("fy-2026-q4", QUARTER.url)
        self.assertIn("fy-2027-q1", latest_quarter(date(2026, 10, 1)).url)
        self.assertIn("fy-2027-q2", latest_quarter(date(2027, 1, 1)).url)
        self.assertIn("fy-2027-q3", latest_quarter(date(2027, 5, 3)).url)

    def test_304_cannot_validate_an_unconditional_or_conflicting_response(self):
        now = datetime(2026, 8, 10, 14, tzinfo=UTC)
        store = ResearchStore()
        self.addCleanup(store.close)
        requests = []

        def serve(request):
            requests.append(request)
            if len(requests) == 1:
                return httpx.Response(200, headers={"ETag": '"first"'}, content=report())
            return httpx.Response(304, headers={"ETag": '"another"'})

        with patch("backend.research_public._client", lambda: httpx.Client(transport=httpx.MockTransport(serve))):
            refresh_feed(store, "microsoft_ir", now)
            refresh_feed(store, "microsoft_ir", now + timedelta(days=1))
            self.assertEqual(requests[1].headers["If-None-Match"], '"first"')
            previous = cached_feed(store, "microsoft_ir")
            self.assertEqual(previous.state, "unavailable")
            self.assertEqual(previous.fetchedAt, now)
            self.assertIsNone(previous.checkedAt)
            previous.batch.validator.etag = '"malformed"\r\nBad: header'
            previous.batch.validator.modified = "invalid"
            with store.connect() as db:
                db.execute("UPDATE public_research_feed SET data=?", (previous.batch.model_dump_json(),))
            requests_before = len(requests)
            refresh_feed(store, "microsoft_ir", now + timedelta(days=2))
            self.assertGreater(len(requests), requests_before)
            for request in requests[requests_before:]:
                self.assertNotIn("If-None-Match", request.headers)
                self.assertNotIn("If-Modified-Since", request.headers)
            self.assertEqual(cached_feed(store, "microsoft_ir").state, "unavailable")

    def test_units_signs_and_ignores_annual_column(self):
        facts = microsoft_report(report(), QUARTER, CUTOFF).facts
        current = {f.label: f.value for f in facts if f.date == QUARTER.end}
        self.assertEqual(current["营业收入"], 1000000000)
        self.assertEqual(current["购置固定资产支出"], 45000000)
        self.assertEqual(current["毛利率"], 50.2)
        self.assertEqual(current["自由现金流（经营现金流减购置固定资产支出）"], 15000000)
        self.assertEqual({f.start for f in facts}, {date(2026, 4, 1), date(2025, 4, 1)})
        self.assertTrue(all(f.url == QUARTER.url for f in facts))

    def test_archive_spacer_columns_and_units_inside_table(self):
        spaced = report().replace(b"</td><td>", b"</td><td>&nbsp;</td><td>")
        # The description column has no spacer to its right.
        spaced = b"<tr>".join(row.replace(b"<td>&nbsp;</td>", b"", 1) for row in spaced.split(b"<tr>"))
        inside = spaced.replace(b"<caption>", b"<tr><td>").replace(
            b" (In millions)", b"</td></tr><tr><td>(In millions)").replace(b"</caption>", b"</td></tr>")
        corporate = inside.replace(b"<table>", b"<table><tr><td>MICROSOFT CORPORATION</td><td></td></tr>", 1)
        for body in (spaced, inside, corporate):
            self.assertEqual(microsoft_report(body, QUARTER, CUTOFF).facts, microsoft_report(report(), QUARTER, CUTOFF).facts)
            for invalid in (body.replace(b"(In millions)", b"(In billions)"),
                            body.replace(b"$10</td><td>&nbsp;", b"&nbsp;</td><td>$10", 1),
                            body.replace(b"2025", b"2021", 1)):
                with self.assertRaises(ValueError):
                    microsoft_report(invalid, QUARTER, CUTOFF)

    def test_rejects_income_mismatch_bad_units_wrong_period_and_unpublished(self):
        for body in (report("$777"), report().replace(b"In millions", b"In thousands"),
                     report().replace(b"(45)", b"45"), report().replace(b"2025", b"2023"),
                     report().replace(b"Three Months", b"Six Months"), report().replace(b"1,000", b"1,0")):
            with self.assertRaises(ValueError):
                microsoft_report(body, QUARTER, CUTOFF)
        with self.assertRaises(ValueError):
            microsoft_report(report(), QUARTER, date(2026, 7, 28))
