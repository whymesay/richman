from datetime import UTC, date, datetime
from os import environ
from unittest import TestCase
from unittest.mock import patch
from xml.sax.saxutils import escape
import json

import httpx

from backend.research_sources import ResearchSources


NOW = datetime(2024, 3, 1, 2, tzinfo=UTC)
FRED_KEY = "private-fred-key"
SEC_AGENT = "Richman Research contact@example.com"


def observation(day, value, *, start="2024-02-15", end="9999-12-31"):
    return {"date": day, "value": value, "realtime_start": start, "realtime_end": end}


def rss_item(title, link, published="Thu, 29 Feb 2024 18:30:00 -0500"):
    return f"<item><title>{title}</title><link>{escape(link)}</link><pubDate>{published}</pubDate></item>"


class ResearchSourcesTest(TestCase):
    def setUp(self):
        self.requests = []
        self.upstream = self.unexpected_request
        self.real_client = httpx.Client
        client_patch = patch("backend.research_sources.httpx.Client", side_effect=self.mock_client)
        self.client = client_patch.start()
        self.addCleanup(client_patch.stop)

    def unexpected_request(self, request):
        self.fail(f"Unexpected HTTP request for {request.url.host}{request.url.path}")

    def mock_client(self, **options):
        def capture(request):
            self.requests.append(request)
            return self.upstream(request)

        return self.real_client(transport=httpx.MockTransport(capture), **options)

    def sources(self, **config):
        with patch.dict(environ, config, clear=True):
            return ResearchSources.from_env()

    def test_disabled_and_invalid_configuration_stay_offline(self):
        sources = self.sources()
        self.assertEqual(sources.collect(NOW).model_dump(), {
            "macro": [], "documents": [], "calendar": [], "statuses": [],
        })
        self.assertEqual(sources.macro_at("UNRATE", NOW.date()).observations, [])
        with self.assertRaisesRegex(ValueError, "Unsupported macro series"):
            sources.macro_at("UNSUPPORTED", NOW.date())

        sources = self.sources(
            FRED_API_KEY="invalid credential",
            RICHMAN_SEC_CIKS='{"XNAS:AAPL":320193}',
            RICHMAN_RESEARCH_RSS='{"credential":"feed-private-token"}',
        )
        statuses = sources.collect(NOW).statuses
        self.assertEqual({row.source for row in statuses}, {"fred:config", "sec:config", "rss:config"})
        self.assertTrue(all(row.status == "unavailable" and row.fetchedAt is None for row in statuses))
        self.assertNotIn("feed-private-token", repr(statuses))
        self.client.assert_not_called()

    def test_macro_at_filters_vintages_and_returns_ascending_finite_points(self):
        def upstream(request):
            self.assertEqual(request.url.host, "api.stlouisfed.org")
            self.assertEqual(request.url.path, "/fred/series/observations")
            self.assertEqual(dict(request.url.params), {
                "api_key": FRED_KEY, "file_type": "json", "series_id": "CPIAUCSL",
                "realtime_start": "2024-02-29", "realtime_end": "2024-02-29", "observation_end": "2024-02-29",
                "output_type": "1", "sort_order": "desc", "limit": "400",
            })
            return httpx.Response(200, json={"observations": [
                observation("2024-02-01", "299.1"),
                observation("2024-01-01", "298.2"),
                observation("2024-02-01", "301.2", start="2024-02-27"),
                observation("2024-02-01", "310", start="2024-03-01"),
                observation("2024-03-01", "312"),
                observation("2023-12-01", "300", end="2024-02-28"),
                observation("2023-11-01", "NaN"),
                observation("2023-10-01", "1e999"),
                observation("2023-09-01", "."),
                observation("2023-08-01", True),
                {"date": "2023-07-01", "value": "200"},
            ]})

        self.upstream = upstream
        cutoff = date(2024, 2, 29)
        series = self.sources(FRED_API_KEY=FRED_KEY).macro_at("CPIAUCSL", cutoff)
        self.assertEqual(str(series.url), "https://fred.stlouisfed.org/series/CPIAUCSL")
        self.assertEqual([(row.date, row.value, row.vintageDate) for row in series.observations], [
            (date(2024, 1, 1), 298.2, cutoff),
            (date(2024, 2, 1), 301.2, cutoff),
        ])
        self.assertNotIn(FRED_KEY, series.model_dump_json())
        self.assertEqual(len(self.requests), 1)

    def test_collect_keeps_calendar_and_available_series_when_other_fred_reads_fail(self):
        def upstream(request):
            query = request.url.params
            if request.url.path == "/fred/releases/dates":
                self.assertEqual(query["realtime_start"], "2024-02-29")
                self.assertEqual(query["realtime_end"], "2024-03-30")
                self.assertEqual(query["include_release_dates_with_no_data"], "true")
                return httpx.Response(200, json={"release_dates": [
                    {"release_id": 50, "release_name": "Employment Situation", "date": "2024-03-08"},
                    {"release_id": 10, "release_name": "Consumer Price Index", "date": "2024-02-29"},
                    {"release_id": 10, "release_name": "Consumer Price Index", "date": "2024-02-29"},
                    {"release_id": 11, "release_name": "Outside window", "date": "2024-02-28"},
                    {"release_id": 12, "release_name": "Outside window", "date": "2024-03-31"},
                    {"release_id": "invalid", "release_name": "Invalid ID", "date": "2024-03-01"},
                ]})
            for key in ("realtime_start", "realtime_end", "observation_end"):
                self.assertEqual(query[key], "2024-02-28")
            match query["series_id"]:
                case "UNRATE":
                    raise httpx.ReadTimeout(f"Timeout for {request.url}", request=request)
                case "DGS10":
                    return httpx.Response(429, text=FRED_KEY)
                case "DTWEXBGS":
                    return httpx.Response(200, json={"observations": []})
                case "CPIAUCSL":
                    return httpx.Response(200, json={"observations": [
                        observation("2024-02-01", "320", start="2024-02-29"),
                        observation("2024-01-01", "309"),
                    ]})
            self.unexpected_request(request)

        self.upstream = upstream
        batch = self.sources(FRED_API_KEY=FRED_KEY).collect(NOW)
        self.assertEqual([series.id for series in batch.macro], ["CPIAUCSL"])
        self.assertEqual([point.value for point in batch.macro[0].observations], [309.0])
        self.assertEqual([release.date for release in batch.calendar], [date(2024, 2, 29), date(2024, 3, 8)])
        self.assertEqual(str(batch.calendar[0].url), "https://fred.stlouisfed.org/release?rid=10")
        self.assertTrue(all(release.scheduledAt is None for release in batch.calendar))
        self.assertEqual({row.source: row.status for row in batch.statuses}, {
            "fred:CPIAUCSL": "fresh", "fred:UNRATE": "unavailable", "fred:DGS10": "unavailable",
            "fred:DTWEXBGS": "empty", "fred:release-dates": "fresh",
        })
        self.assertNotIn(FRED_KEY, batch.model_dump_json())
        self.assertEqual(len(self.requests), 5)

    def test_sec_uses_acceptance_time_and_shares_requests_for_cik_aliases(self):
        def upstream(request):
            self.assertEqual(request.url.host, "data.sec.gov")
            self.assertEqual(request.headers["User-Agent"], SEC_AGENT)
            if request.url.path == "/submissions/CIK0000723125.json":
                return httpx.Response(403, text=SEC_AGENT)
            self.assertEqual(request.url.path, "/submissions/CIK0000320193.json")
            rows = [
                ("10-Q", "0000320193-24-000001", "2024-02-29T17:01:02-05:00", "apple-10q.htm"),
                ("8-K", "0000320193-24-000002", "2024-03-01T00:40:30Z", "../../wrong.htm"),
                ("10-K", "0000320193-23-000003", "2023-11-01T22:00:00.000Z", "apple-10k.htm"),
                ("8-K", "0000320193-24-000004", "2024-03-01T03:00:00Z", "future.htm"),
                ("4", "0000320193-24-000005", "2024-02-29T10:00:00Z", "insider.xml"),
                ("8-K", "0000320193-24-000006", "2024-02-29T10:00:00", "unknown-time.htm"),
                ("8-K", "0000320193-24-000007", None, "filing-date-only.htm"),
                ("8-K", "../invalid", "2024-02-29T10:00:00Z", "path.htm"),
            ]
            columns = ("form", "accessionNumber", "acceptanceDateTime", "primaryDocument")
            recent = {column: list(values) for column, values in zip(columns, zip(*rows))}
            recent["filingDate"] = ["2024-02-27"] * len(rows)
            return httpx.Response(200, json={"name": "Apple Inc.", "filings": {"recent": recent}})

        self.upstream = upstream
        batch = self.sources(
            RICHMAN_SEC_USER_AGENT=SEC_AGENT,
            RICHMAN_SEC_CIKS='{"XNAS:AAPL":"0000320193","AAPL":320193,"XNAS:MU":723125}',
        ).collect(NOW)
        self.assertEqual(len(self.requests), 2)
        newest, quarter, annual = batch.documents
        self.assertEqual(newest.publishedAt, datetime(2024, 3, 1, 0, 40, 30, tzinfo=UTC))
        self.assertEqual(quarter.publishedAt, datetime(2024, 2, 29, 22, 1, 2, tzinfo=UTC))
        self.assertTrue(annual.title.endswith("10-K"))
        archive = "https://www.sec.gov/Archives/edgar/data/320193"
        self.assertEqual(str(quarter.url), f"{archive}/000032019324000001/apple-10q.htm")
        self.assertEqual(str(newest.url), f"{archive}/000032019324000002/0000320193-24-000002-index.html")
        for document in batch.documents:
            self.assertEqual(document.kind, "official")
            self.assertEqual(document.instruments, ["XNAS:AAPL", "AAPL"])
        self.assertEqual([(row.source, row.status, row.through) for row in batch.statuses], [
            ("sec:0000320193", "fresh", newest.publishedAt), ("sec:0000723125", "unavailable", None),
        ])
        self.assertNotIn(SEC_AGENT, batch.model_dump_json())

    def test_feeds_keep_original_links_and_valid_entries_after_parse_failures(self):
        def upstream(request):
            self.assertNotEqual(request.headers["User-Agent"], SEC_AGENT)
            match request.url.path:
                case "/issues":
                    return httpx.Response(200, content=(
                        '<?xml version="1.0" encoding="invented"?><rss><channel/></rss>'
                    ).encode())
                case "/announcements":
                    unsafe_links = [
                        "javascript:alert(1)", "https://press.example@bad.example/a", "https://0x7f000001/a",
                        "https://example.com/a?api_key=private-item-secret", "//example.com/a",
                    ]
                    entries = [rss_item("invalid", link) for link in unsafe_links]
                    entries.extend([
                        rss_item("Press release", "https://ir.example/release?partner=stream"),
                        rss_item(
                            "duplicate", "https://ir.example/release?partner=stream", "Thu, 29 Feb 2024 17:00:00 -0500",
                        ),
                        rss_item("future", "https://ir.example/future", "Fri, 01 Mar 2024 03:00:00 +0000"),
                    ])
                    return httpx.Response(200, text=f"<rss><channel>{''.join(entries)}</channel></rss>")
                case "/atom":
                    return httpx.Response(200, text="""
                        <feed xmlns="http://www.w3.org/2005/Atom">
                          <entry><title>Coverage</title><link rel="self" href="https://media.example/item.xml"/>
                            <link href="https://media.example/story"/>
                            <published>2024-03-01T01:00:00Z</published>
                          </entry>
                          <entry><title>No publication date</title><link href="https://media.example/another"/>
                            <updated>2024-03-01T01:00:00Z</updated></entry>
                        </feed>
                    """)
                case "/dtd":
                    return httpx.Response(200, content=(
                        '<!DOCTYPE rss [<!ENTITY item "unsafe">]><rss><channel>&item;</channel></rss>'
                    ).encode("utf-16"))
            self.unexpected_request(request)

        self.upstream = upstream
        batch = self.sources(RICHMAN_RESEARCH_RSS=json.dumps([
            {"url": "https://media.example/issues", "name": "Unreadable", "nature": "rumor"},
            {"url": "https://ir.example/announcements", "name": "Investor Relations", "nature": "official",
             "instruments": ["XNAS:MU"]},
            {"url": "https://media.example/atom", "name": "Media", "nature": "report"},
            {"url": "https://bad.example/dtd", "name": "Unreadable", "nature": "report"},
            {"url": "http://[::1]/local", "name": "Local", "nature": "report"},
        ])).collect(NOW)
        report, release = batch.documents
        self.assertEqual((report.title, report.kind, report.instruments), ("Coverage", "report", []))
        self.assertEqual((release.title, release.kind, release.instruments), ("Press release", "official", ["XNAS:MU"]))
        self.assertEqual(str(release.url), "https://ir.example/release?partner=stream")
        self.assertEqual({row.source: row.status for row in batch.statuses}, {
            "rss:1": "unavailable", "rss:2": "fresh", "rss:3": "fresh", "rss:4": "unavailable", "rss:5": "unavailable",
        })
        self.assertNotIn("private-item-secret", batch.model_dump_json())
        self.assertEqual(len(self.requests), 4)

    def test_request_and_body_limits_skip_redirects_and_continue(self):
        class LargeBody(httpx.SyncByteStream):
            count = 0
            closed = False

            def __iter__(self):
                for _ in range(10):
                    self.count += 1
                    yield b" " * (256 * 1024)

            def close(self):
                self.closed = True

        large = LargeBody()

        def upstream(request):
            self.assertEqual(request.headers["Accept-Encoding"], "identity")
            self.assertEqual(request.extensions["timeout"]["read"], 4.0)
            if request.url.host == "rss.example":
                self.assertIsNone(request.url.params.get("api_key"))
                if request.url.path == "/0":
                    return httpx.Response(200, stream=large)
                if request.url.path == "/1":
                    return httpx.Response(302, headers={"Location": "https://elsewhere.example/redirect"})
                if request.url.path == "/3":
                    entry = rss_item("New report", "https://report.example/story")
                    return httpx.Response(200, text=f"<rss><channel>{entry}</channel></rss>")
                return httpx.Response(200, text="<rss><channel/></rss>")
            self.assertIn(request.url.host, ("api.stlouisfed.org", "data.sec.gov"))
            return httpx.Response(503)

        self.upstream = upstream
        batch = self.sources(
            FRED_API_KEY=FRED_KEY,
            RICHMAN_SEC_USER_AGENT=SEC_AGENT,
            RICHMAN_SEC_CIKS=json.dumps({f"XNAS:TEST{i}": i + 1 for i in range(8)}),
            RICHMAN_RESEARCH_RSS=json.dumps([
                {"url": f"https://rss.example/{i}", "name": f"Feed {i}", "nature": "report"} for i in range(8)
            ]),
        ).collect(NOW)
        self.assertEqual(len(self.requests), 17)
        self.assertTrue(large.closed)
        self.assertEqual(large.count, 5)
        statuses = {row.source: row.status for row in batch.statuses}
        for source in ("sec:config", "rss:config", "rss:1", "rss:2"):
            self.assertEqual(statuses[source], "unavailable")
        self.assertEqual(statuses["rss:3"], "empty")
        self.assertEqual(statuses["rss:4"], "fresh")
        self.assertEqual([document.title for document in batch.documents], ["New report"])

    def test_sec_defaults_are_enabled_by_user_agent(self):
        self.upstream = lambda _: httpx.Response(200, json={
            "filings": {"recent": {"form": [], "accessionNumber": [], "acceptanceDateTime": []}},
        })
        batch = self.sources(RICHMAN_SEC_USER_AGENT=SEC_AGENT).collect(NOW)
        self.assertEqual([(row.source, row.status) for row in batch.statuses], [
            ("sec:0000320193", "empty"), ("sec:0000723125", "empty"),
        ])
        self.assertEqual(len(self.requests), 2)
