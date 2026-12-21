import json
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend.research_cpi_sources import (
    CURRENT, ICS, INDEX, SCHEDULE, _ics_plans, discover, fetch_release, parse_release, verify_vintage,
)
from backend.research_sources import CalendarSubscription, ResearchSources


ARCHIVE = "https://www.bls.gov/news.release/archives/cpi_"
NOVEMBER = ARCHIVE + "12102026.htm"


def report(
    month="November 2026", embargo="8:30 a.m. (ET) Thursday, December 10, 2026",
    number="USDL-26-1764", headline="-0.1 3.7", core="0.2 2.9", previous=(), note="",
):
    """Minimal Table A layout, retaining source column labels, dashes and signed numbers."""
    label = datetime.strptime(month, "%B %Y").strftime("%b.<br>%Y")
    headers = "".join(f"<th>{cell}</th>" for cell in (*previous, label))
    def row(name, values):
        return f"<tr><th>{name}</th>" + "".join(f"<td>{x}</td>" for x in values.split()) + "</tr>"
    return f"""
        <pre>Transmission of material in this release is embargoed until
        {embargo}   {number}
        CONSUMER PRICE INDEX - {month.upper()}
        {note}</pre>
        <table><caption>Table A. Percent changes in CPI for All Urban Consumers (CPI-U): U.S. city average</caption>
        <tr><th></th><th>Seasonally adjusted changes from preceding month</th>
        <th>Un-<br>adjusted<br>12-mos.<br>ended<br>{label}</th></tr>
        <tr>{headers}</tr>
        {row("All items", headline)}
        {row("All items less food and energy", core)}</table>
    """.encode()


def calendar(*events):
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + "".join(
        f"BEGIN:VEVENT\r\nUID:bls-test\r\nSUMMARY:{title}\r\nDTSTART{start}\r\n"
        f"LAST-MODIFIED:20261202T130000Z\r\nSEQUENCE:{i}\r\nSTATUS:{status}\r\nEND:VEVENT\r\n"
        for i, (title, start, status) in enumerate(events)
    ) + "END:VCALENDAR\r\n").encode()


class CpiSourcesTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live"}, clear=True))
        self.sources = ResearchSources.from_settings(config={})

    def transport(self, callback):
        self.enterContext(patch("backend.research_sources._client", side_effect=lambda: httpx.Client(
            transport=httpx.MockTransport(callback), headers={"Accept-Encoding": "identity"},
        )))

    def test_bls_official_header_current_and_table_a(self):
        body = report()
        self.transport(lambda request: httpx.Response(200, content=body))
        for url in (NOVEMBER, CURRENT):
            event = fetch_release(self.sources, url)
            self.assertEqual(event.id, "US:CPI:2026-11")
            self.assertEqual(event.release_number, "USDL-26-1764")
            self.assertEqual(event.released_at, datetime(2026, 12, 10, 13, 30, tzinfo=UTC))
            self.assertEqual(event.source_url, url)
            self.assertEqual(event.content_hash, sha256(body).hexdigest())
            self.assertEqual({v.metric: v.value_pp for v in event.values}, {
                "headline_mom": Decimal("-0.1"), "headline_yoy": Decimal("3.7"),
                "core_mom": Decimal("0.2"), "core_yoy": Decimal("2.9"),
            })
            self.assertTrue(all(v.value_kind == "initial" and v.known_at == event.released_at for v in event.values))

    def test_later_table_a_column_is_revision_evidence_not_initial(self):
        original = parse_release(report(
            "August 2025", "8:30 a.m. (ET) Thursday, September 11, 2025", "USDL-25-1356", "0.4 2.9", "0.3 3.1",
        ), ARCHIVE + "09112025.htm")
        later = parse_release(report(
            "January 2026", "8:30 a.m. (ET) Friday, February 13, 2026", "USDL-26-0186",
            "0.2 0.3 0.3 - - 0.3 0.2 2.4", "0.3 0.3 0.2 - - 0.2 0.3 2.5",
            ("Jul. 2025", "Aug. 2025", "Sep. 2025", "Oct. 2025", "Nov. 2025", "Dec. 2025"),
        ), ARCHIVE + "02132026.htm")
        new = next(v for v in later.values if v.reference_month == "2025-08" and v.metric == "headline_mom")
        self.assertEqual((original.values[0].value_pp, original.values[0].value_kind), (Decimal("0.4"), "initial"))
        self.assertEqual((new.value_pp, new.value_kind, new.known_at, new.source_url),
                         (Decimal("0.3"), "revised", later.released_at, later.source_url))
        self.assertEqual(new.known_at.date(), date(2026, 2, 13))
        self.assertFalse(any(v.reference_month == "2025-10" for v in later.values))

    def test_dst_date_only_shutdown_and_delayed_release(self):
        for month, day, hour in (("December 2023", "January 11, 2024", 13), ("February 2024", "March 12, 2024", 12),
                                 ("September 2025", "October 24, 2025", 12)):
            event = parse_release(report(month, "8:30 a.m. (ET) " + day), CURRENT)
            self.assertEqual(event.released_at.hour, hour)
            self.assertEqual(event.reference_month, datetime.strptime(month, "%B %Y").strftime("%Y-%m"))
        event = parse_release(report(embargo="Thursday, December 10, 2026"), CURRENT)
        self.assertEqual((event.time_precision, event.released_at), ("date", None))
        self.assertIsNone(event.values[0].known_at)
        shutdown = parse_release(report(
            "November 2025", "8:30 a.m. (ET) Thursday, December 18, 2025", "USDL-25-1584", "- 2.7", "- 2.6",
            note="2 months from September 2025 to November 2025",
        ), ARCHIVE + "12182025.htm")
        self.assertEqual([v.value_pp for v in shutdown.values], [None, Decimal("2.7"), None, Decimal("2.6")])
        self.assertEqual(shutdown.values[0].missing_reason, "non_comparable_two_month_change")
        october = parse_release(report(
            "October 2026", "8:30 a.m. (ET) Tuesday, November 10, 2026", "USDL-26-1685", "0.4 -", "0.3 -",
        ), ARCHIVE + "11102026.htm")
        self.assertEqual([v.value_pp for v in october.values], [Decimal("0.4"), None, Decimal("0.3"), None])

    def test_a_filename_is_not_publication_evidence(self):
        for body in (b"", b"error", report(headline="NaN 3.7"), report(core="-0.1"),
                     report().replace(b"USDL-26-1764", b"USDL-leak"), report().replace(b"Nov.", b"Sep."),
                     report().replace(b"CONSUMER PRICE INDEX", b"REAL EARNINGS")):
            with self.subTest(body=body[:60]), self.assertRaises(ValueError):
                parse_release(body, NOVEMBER)
        with self.assertRaises(ValueError):
            parse_release(report(), ARCHIVE + "12112026.htm")
        event = parse_release(report(note="This release was corrected on December 12."), CURRENT)
        self.assertTrue(all(v.value_kind != "initial" and v.known_at is None for v in event.values))

    def test_ics_preserves_floating_dates_and_cancellations_excludes_regional(self):
        title = "Consumer Price Index for December 2026"
        data = calendar(
            (title, ";VALUE=DATE:20270112", "CONFIRMED"), (title, ":20270113T083000", "CANCELLED"),
            (title, ";TZID=America/New_York:20270114T083000", "CONFIRMED"),
            ("Seattle Consumer Price Index for December 2026", ":20270111T133000Z", "CONFIRMED"),
            ("Real Earnings for December 2026", ":20270111T133000Z", "CONFIRMED"),
            ("Producer Price Index for December 2026", ":20270111T133000Z", "CONFIRMED"),
        )
        events = _ics_plans(data, date(2027, 1, 1), date(2027, 1, 31))
        self.assertEqual([e.id for e in events], ["US:CPI:2026-12"] * 3)
        self.assertEqual([e.status for e in events], ["scheduled", "cancelled", "scheduled"])
        self.assertEqual([e.time_precision for e in events], ["date", "date", "instant"])
        self.assertEqual([e.scheduled_at for e in events], [None, None, datetime(2027, 1, 14, 13, 30, tzinfo=UTC)])
        self.assertEqual(json.loads(events[1].evidence)["SEQUENCE"], "1")
        self.assertEqual(json.loads(events[1].evidence)["UID"], "bls-test")
        self.assertIn("LAST-MODIFIED", events[1].evidence)

    def test_paged_fred_candidates_no_credential_leaks_and_automatic_future_range(self):
        requests = []
        def upstream(request):
            requests.append(request)
            if request.url.host == "api.stlouisfed.org":
                self.assertEqual(request.url.path, "/fred/release/dates")
                params = request.url.params
                self.assertEqual((params["api_key"], params["release_id"]), ("new-key", "10"))
                day = ("2026-12-10", "2027-01-13")[int(params["offset"])]
                return httpx.Response(200, json={"count": 2, "release_dates": [{"date": day, "release_id": 10}]})
            self.assertNotIn("new-key", str(request.url))
            return httpx.Response(200, content={
                INDEX: b'<a href="/news.release/archives/cpi_12102026.pdf">PDF</a>'
                       b'<a href="https://evil.example/news.release/archives/cpi_12112026.htm">No</a>'
                       b'<li>October 2025 Consumer Price Index &ndash; Not published</li>',
                SCHEDULE: b"<table><tr><td>December 2026</td><td>Jan. 13, 2027</td><td>08:30 AM</td></tr></table>",
                ICS: calendar(("Consumer Price Index for December 2026", ":20270113T133000Z", "CONFIRMED")),
            }[str(request.url)])
        self.transport(upstream)
        result = discover(ResearchSources.from_settings(config={}, fred_key="new-key"), date(2025, 10, 1), date(2027, 1, 31))
        self.assertEqual(len(requests), 5)
        self.assertEqual(result.urls, [ARCHIVE + "01132027.htm", NOVEMBER, CURRENT])
        self.assertEqual([row.status for row in result.plans], ["scheduled", "scheduled", "not_published"])
        self.assertEqual(result.plans[0].scheduled_at, datetime(2027, 1, 13, 13, 30, tzinfo=UTC))
        self.assertTrue(all(row.released_at is None for row in result.plans))
        self.assertNotIn("new-key", repr(result))
        self.assertEqual(result.errors, [])

    def test_public_calendar_and_partial_failures_remain_candidates(self):
        def upstream(request):
            if request.url.host == "fred.stlouisfed.org":
                return httpx.Response(200, json={"events": [{"start": "2026-12-10"}, {"start": "2026-13-10"}]})
            return httpx.Response(503)
        self.transport(upstream)
        result = discover(self.sources, date(2026, 11, 1), date(2026, 12, 31))
        self.assertEqual(result.urls, [NOVEMBER, CURRENT])
        self.assertEqual(result.plans, [])
        self.assertEqual(len(result.errors), 3)
        with self.assertRaisesRegex(ValueError, "bls_release_unavailable"):
            fetch_release(self.sources, CURRENT)
        with self.assertRaisesRegex(ValueError, "invalid_bls_url"):
            fetch_release(self.sources, "https://example.com/cpi.htm")

    def test_subscriptions_only_suggest_dates_without_changing_official_plans(self):
        feeds = [CalendarSubscription(name="BLS", url=ICS),
                 CalendarSubscription(name="User calendar", url="https://calendar.example/events.ics")]
        before = [feed.model_dump_json() for feed in feeds]
        requests = []

        def upstream(request):
            url = str(request.url)
            requests.append(url)
            title = "Consumer Price Index for December 2026"
            if url == ICS:
                return httpx.Response(200, content=calendar((title, ":20270113T133000Z", "CONFIRMED")))
            if request.url.host == "calendar.example":
                return httpx.Response(200, content=calendar(
                    (title, ":20270113T133000Z", "CANCELLED"), (title, ":20270114T133000Z", "CONFIRMED"),
                ))
            return httpx.Response(503)

        self.transport(upstream)
        result = discover(ResearchSources.from_settings(config={}, calendars=lambda: feeds), date(2027, 1, 1), date(2027, 1, 31))
        self.assertEqual(result.urls, [ARCHIVE + "01142027.htm", ARCHIVE + "01132027.htm", CURRENT])
        self.assertEqual([event.status for event in result.plans], ["scheduled"])
        self.assertEqual([feed.model_dump_json() for feed in feeds], before)
        self.assertEqual(requests.count(ICS), 1)

    def test_bls_transport_failure_and_response_bounds(self):
        def upstream(request):
            return self.response

        self.transport(upstream)
        for self.response in (httpx.Response(429), httpx.Response(503), httpx.Response(200, text="malformed"),
                              httpx.Response(200, headers={"Content-Length": "99999999"}, content=report())):
            with self.assertRaisesRegex(ValueError, "bls_release_unavailable"):
                fetch_release(self.sources, CURRENT)
        self.response = httpx.Response(200, content=report())
        self.assertEqual(fetch_release(self.sources, CURRENT).reference_month, "2026-11")

    def test_same_vintage_sa_and_nsa_levels_no_latest_fallback(self):
        requested = set()
        def upstream(request):
            params = request.url.params
            self.assertEqual(params["vintage_date"], "2026-12-10")
            series = params["id"]
            requested.add(series)
            suffix = "20261209" if series == "CPILFENS" else "20261210"
            base = "2025-11-01,301\n" if series == "CPIAUCNS" else ""
            if series == "CPIAUCSL":
                base = "2026-10-01,302\n"
            return httpx.Response(200, text=f"observation_date,{series}_{suffix}\n{base}2026-11-01,303\n")
        self.transport(upstream)
        result = {v.metric: v for v in verify_vintage(self.sources, parse_release(report(), CURRENT))}
        self.assertEqual(requested, {"CPIAUCSL", "CPIAUCNS", "CPILFESL", "CPILFENS"})
        self.assertEqual(result["headline_mom"].value_pp, 100 * (Decimal(303) / 302 - 1))
        self.assertEqual(result["headline_yoy"].value_pp, 100 * (Decimal(303) / 301 - 1))
        self.assertIsNone(result["core_mom"].value_pp)
        self.assertNotIn("core_yoy", result)
        self.assertTrue(all(v.value_kind == "vintage_derived" and v.known_at is None for v in result.values()))

    def test_fred_filters_wrong_vintage_and_limits_size_or_error(self):
        def upstream(request):
            params = request.url.params
            self.assertEqual((params["realtime_start"], params["realtime_end"], params["output_type"]),
                             ("2026-12-10", "2026-12-10", "1"))
            if params["series_id"] == "CPILFESL":
                return httpx.Response(429)
            if params["series_id"] == "CPILFENS":
                raise httpx.ReadTimeout("ignored")
            if params["series_id"] == "CPIAUCNS":
                return httpx.Response(200, content=b"x" * 1_048_577)
            return httpx.Response(200, json={"observations": [
                {"date": d, "value": value, "realtime_start": start, "realtime_end": "2026-12-31"}
                for d, value, start in (("2026-10-01", "302", "2026-12-10"), ("2026-11-01", "303", "2026-12-10"),
                                        ("2026-10-01", "300", "2026-12-11"))
            ]})
        self.transport(upstream)
        values = verify_vintage(ResearchSources.from_settings(config={}, fred_key="new-key"), parse_release(report(), CURRENT))
        self.assertEqual(len(values), 1)
        self.assertEqual(values[0].value_pp, 100 * (Decimal(303) / 302 - 1))
        self.assertNotIn("new-key", repr(values))
