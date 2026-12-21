from datetime import UTC, date, datetime, timedelta
from os import environ
from unittest import TestCase
from unittest.mock import patch
from xml.sax.saxutils import escape
import json

import httpx

from backend.research import _with_fallback
from backend.research_analysis import collect_news, event_groups, key, macro_marks
from backend.research_sources import ResearchSources, SourceBatch
from backend.research_store import ResearchStore, _archive_macro


NOW = datetime(2024, 3, 1, 2, tzinfo=UTC)
FRED_KEY = "private-fred-key"
SEC_AGENT = "Richman Research contact@example.com"
GDELT_KEY = "private-gdelt-key"
FACT_FIELDS = (
    "RevenueFromContractWithCustomerExcludingAssessedTax", "NetIncomeLoss",
    "InventoryNet", "PaymentsToAcquirePropertyPlantAndEquipment",
)


def observation(day, value, *, start="2024-02-15", end="9999-12-31"):
    return {"date": day, "value": value, "realtime_start": start, "realtime_end": end}


def gdelt(data, *, next_cursor=None, **identity):
    return httpx.Response(200, json={"success": True, "data": data, "pagination": {"next_cursor": next_cursor}, **identity})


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

    def sources(self, *, fred_key="", gdelt_key="", **config):
        with patch.dict(environ, config, clear=True):
            return ResearchSources.from_settings(config=config, fred_key=fred_key, gdelt_key=gdelt_key)

    def test_disabled_and_invalid_configuration_stay_offline(self):
        sources = self.sources()
        self.assertEqual(sources.collect(NOW).model_dump(), {
            "macro": [], "documents": [], "calendar": [], "statuses": [],
        })
        self.assertEqual(sources.macro_at("UNRATE", NOW.date()).observations, [])
        with self.assertRaisesRegex(ValueError, "Unsupported macro series"):
            sources.macro_at("UNSUPPORTED", NOW.date())

        sources = self.sources(
            fred_key="invalid credential",
            RICHMAN_SEC_CIKS='{"XNAS:AAPL":320193}',
            RICHMAN_RESEARCH_RSS='{"credential":"feed-private-token"}',
        )
        statuses = sources.collect(NOW).statuses
        self.assertEqual({row.source for row in statuses}, {"fred:config", "sec:config", "rss:config"})
        self.assertTrue(all(row.status == "unavailable" and row.fetchedAt is None for row in statuses))
        self.assertNotIn("feed-private-token", repr(statuses))
        self.client.assert_not_called()

    def test_reuse_only_successful_completed_vintages_and_preserve_original_metadata(self):
        def upstream(request):
            if request.url.path.endswith("/observations"):
                if request.url.params["series_id"] == "DGS2":
                    return httpx.Response(503)
                return httpx.Response(200, json={"observations": [observation("2024-02-12", 4.5)]})
            return httpx.Response(200, json={"release_dates": []})

        self.upstream = upstream
        sources = self.sources(fred_key=FRED_KEY)
        now = datetime(2024, 3, 2, 12, tzinfo=UTC)
        first = sources.collect(now)
        fetched = first.macro_status("UNRATE").fetchedAt
        first.macro_status("UNRATE").status = "stale"
        first.macro[0].observations[0].value = -1
        self.requests.clear()
        second = sources.collect(now + timedelta(hours=1))
        calls = [r.url.params["series_id"] for r in self.requests if r.url.path.endswith("/observations")]
        self.assertEqual(calls, ["DGS2"])
        self.assertEqual(second.macro_status("UNRATE").fetchedAt, fetched)
        self.assertEqual(second.macro_status("UNRATE").status, "fresh")
        self.assertEqual(second.macro[0].observations[0].value, 4.5)
        self.assertTrue(any(r.url.path.endswith("/dates") for r in self.requests))
        self.requests.clear()
        sources.macro_at("CPIAUCSL", date(2024, 3, 1))
        self.assertEqual(len(self.requests), 1)
        for cutoff in (now + timedelta(hours=6), now + timedelta(hours=17), now + timedelta(hours=18)):
            self.requests.clear()
            sources.collect(cutoff)
            self.assertEqual(sum(r.url.path.endswith("/observations") for r in self.requests), 6)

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
        series = self.sources(fred_key=FRED_KEY).macro_at("CPIAUCSL", cutoff)
        self.assertEqual(str(series.url), "https://fred.stlouisfed.org/series/CPIAUCSL")
        self.assertEqual([(row.date, row.value, row.vintageDate) for row in series.observations], [
            (date(2024, 1, 1), 298.2, cutoff),
            (date(2024, 2, 1), 301.2, cutoff),
        ])
        self.assertNotIn(FRED_KEY, series.model_dump_json())
        self.assertEqual(len(self.requests), 1)

    def test_live_macro_reads_public_alfred_vintages_without_a_key(self):
        def upstream(request):
            query = request.url.params
            if request.url.host == "fred.stlouisfed.org":
                self.assertEqual(request.url.path, "/releases/calendar")
                release_id = query["rid"]
                self.assertEqual(dict(query), {"rdc": "1", "rid": release_id, "vs": "2024-02-29", "ve": "2024-04-14"})
                day = {
                    "10": "2024-03-12", "50": "2024-03-08", "53": "2024-03-28",
                    "54": "2024-03-29", "180": "2024-03-07",
                }[release_id]
                return httpx.Response(200, json={"events": [{"start": day}, {"start": "2024-02-01"}]})
            self.assertEqual(request.url.host, "alfred.stlouisfed.org")
            self.assertEqual(request.url.path, "/graph/alfredgraph.csv")
            self.assertEqual(set(query), {"id", "vintage_date", "coed"})
            self.assertEqual(query["vintage_date"], query["coed"])
            vintage = "20240301" if query["id"] == "DTWEXBGS" else query["vintage_date"].replace("-", "")
            values = {"DGS2": "2024-02-27,4.60\n2024-02-28,4.63\n", "T10Y2Y": "2024-02-27,-0.43\n2024-02-28,-0.39\n"}
            return httpx.Response(200, text=(
                f"observation_date,{query['id']}_{vintage}\n"
                + values.get(query["id"], "2024-01-01,299.2\n2024-02-01,301.2\n2024-02-02,\n2024-02-03,NaN\n2024-03-01,999\n")
            ))

        self.upstream = upstream
        sources = self.sources(RICHMAN_DATA_MODE="live", RICHMAN_MACRO_VENDORS="fred")
        batch = sources.collect(NOW)
        self.assertEqual([series.id for series in batch.macro], ["CPIAUCSL", "UNRATE", "DGS10", "DGS2", "T10Y2Y"])
        self.assertEqual([(row.date, row.value, row.vintageDate) for row in batch.macro[0].observations], [
            (date(2024, 1, 1), 299.2, date(2024, 2, 28)),
            (date(2024, 2, 1), 301.2, date(2024, 2, 28)),
        ])
        self.assertEqual(batch.macro_status("DTWEXBGS").status, "unavailable")
        marks, evidence = macro_marks(batch, NOW)
        self.assertEqual([(mark.id, mark.value, mark.unit, mark.moveUnit) for mark in marks[-2:]], [
            ("DGS2", 4.63, "%", "pp"), ("T10Y2Y", -0.39, "个百分点", "pp"),
        ])
        self.assertAlmostEqual(marks[-1].move, 0.04)
        self.assertEqual(evidence[-1].url, "https://fred.stlouisfed.org/series/T10Y2Y")
        self.assertEqual([(row.title, row.date, row.scheduledAt) for row in batch.calendar], [
            ("Unemployment Insurance Weekly Claims Report", date(2024, 3, 7), None),
            ("Employment Situation", date(2024, 3, 8), None),
            ("Consumer Price Index", date(2024, 3, 12), None),
            ("Gross Domestic Product", date(2024, 3, 28), None),
            ("Personal Income and Outlays", date(2024, 3, 29), None),
        ])
        cutoff = date(2024, 1, 31)
        historical = sources.macro_at("CPIAUCSL", cutoff)
        self.assertEqual([(row.date, row.vintageDate) for row in historical.observations], [(date(2024, 1, 1), cutoff)])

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
            for param in ("realtime_start", "realtime_end", "observation_end"):
                self.assertEqual(query[param], "2024-02-28")
            match query["series_id"]:
                case "UNRATE":
                    raise httpx.ReadTimeout(f"Timeout for {request.url}", request=request)
                case "DGS10":
                    return httpx.Response(429, text=FRED_KEY)
                case "DTWEXBGS" | "DGS2" | "T10Y2Y":
                    return httpx.Response(200, json={"observations": []})
                case "CPIAUCSL":
                    return httpx.Response(200, json={"observations": [
                        observation("2024-02-01", "320", start="2024-02-29"),
                        observation("2024-01-01", "309"),
                    ]})
            self.unexpected_request(request)

        self.upstream = upstream
        batch = self.sources(fred_key=FRED_KEY).collect(NOW)
        self.assertEqual([series.id for series in batch.macro], ["CPIAUCSL"])
        self.assertEqual([point.value for point in batch.macro[0].observations], [309.0])
        self.assertEqual([release.date for release in batch.calendar], [date(2024, 2, 29), date(2024, 3, 8)])
        self.assertEqual(str(batch.calendar[0].url), "https://fred.stlouisfed.org/release?rid=10")
        self.assertTrue(all(release.scheduledAt is None for release in batch.calendar))
        self.assertEqual({row.source: row.status for row in batch.statuses}, {
            "fred:CPIAUCSL": "fresh", "fred:UNRATE": "unavailable", "fred:DGS10": "unavailable",
            "fred:DTWEXBGS": "empty", "fred:DGS2": "empty", "fred:T10Y2Y": "empty", "fred:release-dates": "fresh",
        })
        self.assertNotIn(FRED_KEY, batch.model_dump_json())
        self.assertEqual(len(self.requests), 7)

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
        article = next(item for item in collect_news({}, batch, NOW) if item.title == quarter.title)
        article_key = key("article", str(quarter.url), quarter.publishedAt, quarter.title, False)
        self.assertEqual(article.id, key(article_key, str(quarter.url), quarter.material.model_dump_json()))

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
            fred_key=FRED_KEY,
            RICHMAN_SEC_USER_AGENT=SEC_AGENT,
            RICHMAN_SEC_CIKS=json.dumps({f"XNAS:TEST{i}": i + 1 for i in range(8)}),
            RICHMAN_RESEARCH_RSS=json.dumps([
                {"url": f"https://rss.example/{i}", "name": f"Feed {i}", "nature": "report"} for i in range(8)
            ]),
        ).collect(NOW)
        self.assertEqual(len(self.requests), 19)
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

    def test_explicit_config_is_validated_and_missing_credentials_are_skipped(self):
        for variable in ("RICHMAN_MACRO_VENDORS", "RICHMAN_FILINGS_VENDORS"):
            with self.subTest(variable=variable), self.assertRaisesRegex(ValueError, f"^{variable} accepts "):
                self.sources(**{variable: f"gdelt_cloud,{GDELT_KEY}"})
        self.assertEqual(self.sources(gdelt_key=GDELT_KEY).collect(NOW).statuses, [])
        sources = self.sources(RICHMAN_MACRO_VENDORS="fred,gdelt_cloud", RICHMAN_FILINGS_VENDORS="sec_edgar,gdelt_cloud")
        batch = sources.collect(NOW)
        self.assertEqual({status.source for status in batch.statuses}, {
            "fred:config", "gdelt_cloud:macro:config", "sec:config", "gdelt_cloud:filings:config",
        })
        self.assertTrue(all(status.status == "unavailable" for status in batch.statuses))
        self.assertEqual(sources.fundamentals_at("XNAS:AAPL", NOW.date()), [])
        self.client.assert_not_called()

    def test_collect_uses_independent_vendor_orders_and_keeps_macroeconomic_calendar(self):
        def upstream(request):
            query = request.url.params
            if request.url.host == "api.stlouisfed.org":
                self.assertNotIn("Authorization", request.headers)
                if request.url.path == "/fred/releases/dates":
                    return httpx.Response(200, json={"release_dates": [
                        {"release_id": 50, "release_name": "Employment Situation", "date": "2024-03-08"},
                    ]})
                if query["series_id"] == "UNRATE":
                    raise httpx.ReadTimeout("upstream timeout", request=request)
                rows = [observation("2024-01-01", "301")] if query["series_id"] == "CPIAUCSL" else []
                return httpx.Response(200, json={"observations": rows})
            if request.url.host == "data.sec.gov":
                self.assertEqual(request.headers["User-Agent"], SEC_AGENT)
                self.assertNotIn("Authorization", request.headers)
                return httpx.Response(200, json={"name": "Apple", "filings": {"recent": {
                    "form": ["8-K"], "accessionNumber": ["0000320193-24-000001"],
                    "acceptanceDateTime": ["2024-02-29T22:00:00Z"], "primaryDocument": ["apple.htm"],
                }}})
            self.assertEqual(request.url.host, "gdeltcloud.com")
            self.assertEqual(request.headers["Authorization"], f"Bearer {GDELT_KEY}")
            self.assertNotIn(GDELT_KEY, str(request.url))
            if request.url.path == "/api/v2/filings":
                rows = [{"cik": 723125, "company_name": "Micron", "form_type": "10-Q", "file_date": "2024-02-27",
                         "accession_no": "0000723125-24-000001"}] if query["cik"] == "723125" else []
                return gdelt(rows)
            self.assertEqual(request.url.path, "/api/v2/macro/observations")
            self.assertEqual(query["as_of"], "2024-02-28")
            self.assertEqual(query["date_end"], "2024-02-28")
            if query["series_id"] == "DTWEXBGS":
                return httpx.Response(403, text=GDELT_KEY)
            if query["series_id"] == "UNRATE":
                return gdelt([{"date": "2024-01-01", "value": 4.1, "vintage": "2024-02-02"}], series_id="UNRATE")
            return gdelt([], series_id=query["series_id"])

        self.upstream = upstream
        batch = self.sources(
            RICHMAN_MACRO_VENDORS=" FRED , Gdelt_Cloud, fred ", RICHMAN_FILINGS_VENDORS="gdelt_cloud,sec_edgar",
            fred_key=FRED_KEY, RICHMAN_SEC_USER_AGENT=SEC_AGENT, gdelt_key=GDELT_KEY,
        ).collect(NOW)
        self.assertEqual([(request.url.host, request.url.params.get("series_id") or request.url.params.get("cik") or request.url.path)
                          for request in self.requests], [
            ("api.stlouisfed.org", "CPIAUCSL"), ("api.stlouisfed.org", "UNRATE"), ("gdeltcloud.com", "UNRATE"),
            ("api.stlouisfed.org", "DGS10"), ("gdeltcloud.com", "DGS10"),
            ("api.stlouisfed.org", "DTWEXBGS"), ("gdeltcloud.com", "DTWEXBGS"),
            ("api.stlouisfed.org", "DGS2"), ("gdeltcloud.com", "DGS2"),
            ("api.stlouisfed.org", "T10Y2Y"), ("gdeltcloud.com", "T10Y2Y"), ("api.stlouisfed.org", "/fred/releases/dates"),
            ("gdeltcloud.com", "320193"), ("data.sec.gov", "/submissions/CIK0000320193.json"), ("gdeltcloud.com", "723125"),
        ])
        marks, evidence = macro_marks(batch, NOW)
        self.assertEqual([(mark.id, mark.source, mark.status) for mark in marks], [
            ("CPIAUCSL", "fred:CPIAUCSL", "fresh"), ("UNRATE", "gdelt_cloud:macro:UNRATE", "fresh"),
        ])
        self.assertEqual([item.source for item in evidence], ["fred:CPIAUCSL", "gdelt_cloud:macro:UNRATE"])
        self.assertEqual([item.source for item in batch.calendar], ["fred:release-dates"])
        self.assertEqual([(item.id, item.source) for item in batch.documents], [
            ("sec:0000320193:0000320193-24-000001", "sec:0000320193"),
            ("sec:0000723125:0000723125-24-000001", "gdelt_cloud:filings:0000723125"),
        ])
        for credential in (FRED_KEY, SEC_AGENT, GDELT_KEY):
            self.assertNotIn(credential, batch.model_dump_json())

    def test_gdelt_macro_snapshot_validates_vintages_and_bounds_cursor_walk(self):
        def upstream(request):
            self.assertEqual((request.url.host, request.url.path), ("gdeltcloud.com", "/api/v2/macro/observations"))
            query = request.url.params
            self.assertEqual((query["series_id"], query["as_of"], query["date_end"], query["limit"]),
                             ("DGS10", "2024-02-29", "2024-02-29", "100"))
            cursor = int(query.get("cursor", "0"))
            rows = {
                0: [{"date": "2024-02-28", "value": 3.3, "vintage": "2024-02-28"},
                    {"date": "2024-02-28", "value": 9.9, "vintage": "2024-03-01"},
                    {"date": "2024-03-01", "value": 9.9, "vintage": "2024-02-29"}],
                1: [{"date": "2024-02-28", "value": 3.4, "vintage": "2024-02-29"},
                    {"date": "2024-02-27", "value": 3.1, "vintage": "2024-02-28"}],
                2: [{"date": "2024-02-26", "value": True, "vintage": "2024-02-28"},
                    {"date": "2024-02-25", "value": 3.2, "vintage": "latest"}],
                3: [{"date": "2024-02-24", "value": "NaN", "vintage": "2024-02-28"}],
            }
            return gdelt(rows[cursor], next_cursor=str(cursor + 1), series_id="DGS10")

        self.upstream = upstream
        series = self.sources(RICHMAN_MACRO_VENDORS="gdelt_cloud,fred", fred_key=FRED_KEY,
                              gdelt_key=GDELT_KEY).macro_at("DGS10", date(2024, 2, 29))
        self.assertEqual([request.url.params.get("cursor") for request in self.requests], [None, "1", "2", "3"])
        self.assertEqual([(row.date, row.value, row.vintageDate) for row in series.observations], [
            (date(2024, 2, 27), 3.1, date(2024, 2, 28)), (date(2024, 2, 28), 3.4, date(2024, 2, 29)),
        ])

    def test_incomplete_gdelt_macro_uses_complete_fred_and_keeps_the_fred_calendar(self):
        def upstream(request):
            if request.url.path == "/fred/releases/dates":
                return httpx.Response(200, json={"release_dates": []})
            series_id = request.url.params["series_id"]
            if request.url.host == "gdeltcloud.com":
                if request.url.params.get("cursor"):
                    return httpx.Response(503)
                return gdelt([{"date": "2024-01-01", "value": 4.1, "vintage": "2024-02-02"}],
                             next_cursor="page2", series_id=series_id)
            return httpx.Response(200, json={"observations": [observation("2024-01-01", "4.3")]})

        self.upstream = upstream
        credentials = {"fred_key": FRED_KEY, "gdelt_key": GDELT_KEY}
        batch = self.sources(RICHMAN_MACRO_VENDORS="gdelt_cloud,fred", **credentials).collect(NOW)
        self.assertEqual(batch.macro_status("UNRATE").source, "fred:UNRATE")
        self.assertEqual(batch.macro[1].observations[0].value, 4.3)
        self.requests.clear()
        batch = self.sources(RICHMAN_MACRO_VENDORS="gdelt_cloud", **credentials).collect(NOW)
        self.assertEqual(batch.macro_status("UNRATE").status, "stale")
        self.assertEqual([request.url.path for request in self.requests if request.url.host == "api.stlouisfed.org"],
                         ["/fred/releases/dates"])

    def test_macro_archives_retain_vendor_and_do_not_duplicate_live_series(self):
        winner = "gdelt"
        value = 4.1

        def upstream(request):
            if request.url.path == "/fred/releases/dates":
                return httpx.Response(200, json={"release_dates": []})
            series_id = request.url.params["series_id"]
            if series_id != "UNRATE":
                return httpx.Response(404)
            if request.url.host == "api.stlouisfed.org" and winner == "fred":
                return httpx.Response(200, json={"observations": [observation("2024-01-01", "4.3")]})
            if request.url.host == "gdeltcloud.com" and winner == "gdelt":
                return gdelt([{"date": "2024-01-01", "value": value, "vintage": "2024-02-02"}], series_id=series_id)
            return httpx.Response(503)

        self.upstream = upstream
        sources = self.sources(RICHMAN_MACRO_VENDORS="fred,gdelt_cloud", fred_key=FRED_KEY, gdelt_key=GDELT_KEY)
        store = ResearchStore()
        self.addCleanup(store.close)
        base = sources.collect(NOW)
        value = 4.2
        updated_at = NOW + timedelta(days=1)
        prior = SourceBatch.model_validate_json(sources.collect(updated_at).model_dump_json())
        with store.connect() as db:
            _archive_macro(db, base, NOW)
            _archive_macro(db, prior, updated_at)
        (_, evidence_id, observed), = store.macro_updates("UNRATE")
        archived, = store.evidence([evidence_id])
        self.assertEqual((observed, archived.source, archived.value), (updated_at, "gdelt_cloud:macro:UNRATE", 4.2))

        winner = "fred"
        later = updated_at + timedelta(days=1)
        fresh = _with_fallback(sources.collect(later), prior, later)
        self.assertEqual([item.id for item in fresh.macro], ["UNRATE"])
        self.assertEqual(fresh.macro_status("UNRATE").source, "fred:UNRATE")
        with store.connect() as db:
            _archive_macro(db, fresh, later)
            _archive_macro(db, prior, later + timedelta(days=1))
        self.assertEqual([(ref, when) for _, ref, when in store.macro_updates("UNRATE")], [(evidence_id, updated_at)])
        winner = None
        stale = _with_fallback(sources.collect(later), prior, later)
        marks, _ = macro_marks(stale, later)
        self.assertEqual([(item.source, item.status, item.value) for item in marks], [("gdelt_cloud:macro:UNRATE", "stale", 4.2)])

    def test_filing_index_falls_back_after_unusable_sec_result_and_respects_new_york_cutoff(self):
        accession = "0000320193-24-000001"
        filing = {"cik": 320193, "company_name": "Apple", "form_type": "8-K", "file_date": "2024-02-28",
                  "accession_no": accession, "primary_doc_url": f"https://wrong.example/filing.htm?key={GDELT_KEY}"}

        def upstream(request):
            if request.url.host == "data.sec.gov":
                return httpx.Response(200, json={"filings": {"recent": {
                    "form": ["8-K"], "accessionNumber": [accession], "acceptanceDateTime": ["2024-03-01T03:00:00Z"],
                }}})
            self.assertEqual(request.url.path, "/api/v2/filings")
            self.assertEqual(request.url.params["cik"], "320193")
            self.assertEqual(request.url.params["date_end"], "2024-02-28")
            self.assertEqual(set(request.url.params["form_type"].split(",")), {"10-K", "10-K/A", "10-Q", "10-Q/A", "8-K", "8-K/A"})
            return gdelt([filing, filing, {**filing, "cik": 723125, "accession_no": "0000723125-24-000002"},
                          {**filing, "file_date": "2024-02-29"},
                          {**filing, "accession_no": "2024-02-29"}])

        self.upstream = upstream
        config = {"RICHMAN_FILINGS_VENDORS": "sec_edgar,gdelt_cloud", "gdelt_key": GDELT_KEY,
                  "RICHMAN_SEC_CIKS": '{"XNAS:AAPL":320193,"AAPL":320193}'}
        batch = self.sources(RICHMAN_SEC_USER_AGENT=SEC_AGENT, **config).collect(NOW)
        self.assertEqual([request.url.host for request in self.requests], ["data.sec.gov", "gdeltcloud.com"])
        document, = batch.documents
        bound = datetime(2024, 2, 29, 5, tzinfo=UTC)
        self.assertEqual((document.id, document.publishedAt, document.instruments), (f"sec:0000320193:{accession}", bound, ["XNAS:AAPL", "AAPL"]))
        self.assertEqual(str(document.url), f"https://www.sec.gov/Archives/edgar/data/320193/000032019324000001/{accession}-index.html")
        evidence, = collect_news({}, batch, NOW)
        self.assertIsNone(evidence.publishedAt)
        self.assertEqual((evidence.eventDate, evidence.observedAt, evidence.source), (date(2024, 2, 28), NOW, "gdelt_cloud:filings:0000320193"))
        event, = event_groups([evidence], [], [], {}, NOW, archived={})
        self.assertEqual(event.publishedAt, bound)
        report_time = NOW + timedelta(days=4)
        official = evidence.model_copy(update={
            "id": "official", "title": "Apple Inc. 2024-02-28 8-K", "source": "sec:0000320193",
            "url": "https://www.sec.gov/Archives/edgar/data/320193/000032019324000001/primary.htm",
            "publishedAt": bound - timedelta(hours=7), "eventDate": None, "observedAt": report_time,
        })
        other = evidence.model_copy(update={
            "id": "second", "url": "https://www.sec.gov/Archives/edgar/data/320193/000032019324000002/other.htm",
            "eventDate": date(2024, 2, 29), "observedAt": report_time,
        })
        grouped = event_groups([other, official], [event], [], {}, report_time, archived={})
        original = next(item for item in grouped if item.id == event.id)
        self.assertEqual(len(grouped), 2)
        self.assertEqual((original.firstSeenAt, [item.id for item in original.evidence]), (NOW, ["official", evidence.id]))
        self.assertNotIn(GDELT_KEY, batch.model_dump_json())

        self.requests.clear()
        alternate = self.sources(**config).collect(NOW)
        self.assertEqual([request.url.host for request in self.requests], ["gdeltcloud.com"])
        self.assertEqual(alternate.documents, batch.documents)

    def test_facts_use_first_usable_provider_and_keep_filing_date_and_unknown_start(self):
        primary_works = True
        accession = "0000320193-24-000001"
        cutoff = date(2024, 2, 29)

        def upstream(request):
            if request.url.host == "data.sec.gov":
                if request.url.path.endswith("/NetIncomeLoss.json"):
                    if not primary_works:
                        return httpx.Response(503)
                    return httpx.Response(200, json={"units": {"USD": [{
                        "form": "10-Q", "accn": accession, "start": "2023-10-01", "end": "2023-12-31", "filed": "2024-02-15", "val": 501,
                    }]}})
                return httpx.Response(200, json={"units": {"USD": []}})
            self.assertEqual(request.url.path, "/api/v2/filings/320193/facts")
            query = request.url.params
            self.assertEqual(query["taxonomy"], "us-gaap")
            if query["concept"] != "NetIncomeLoss":
                return gdelt([], cik=320193)
            row = {"concept": "NetIncomeLoss", "taxonomy": "us-gaap", "unit": "USD", "form_type": "10-Q",
                   "filed_date": "2024-02-29", "period_end": "2023-12-31", "value": 501, "accession_no": accession}
            if "cursor" not in query:
                return gdelt([{**row, "filed_date": "2024-03-01"}, {**row, "period_end": "2024-03-01"}], cik=320193, next_cursor="page2")
            self.assertEqual(query["cursor"], "page2")
            return gdelt([row, {**row, "unit": "EUR"}, {**row, "period_end": "2023-09-30", "value": False}], cik=320193)

        self.upstream = upstream
        sources = self.sources(RICHMAN_FILINGS_VENDORS="sec_edgar,gdelt_cloud", gdelt_key=GDELT_KEY,
                               RICHMAN_SEC_USER_AGENT=SEC_AGENT)
        sec_fact, = sources.fundamentals_at("XNAS:AAPL", cutoff)
        paths = [f"/api/xbrl/companyconcept/CIK0000320193/us-gaap/{field}.json" for field in FACT_FIELDS]
        self.assertEqual([(request.url.host, request.url.path) for request in self.requests], [("data.sec.gov", path) for path in paths])
        self.assertEqual(sec_fact.start, date(2023, 10, 1))
        self.assertFalse(sec_fact.via_gdelt)
        self.requests.clear()
        primary_works = False
        fact, = sources.fundamentals_at("XNAS:AAPL", cutoff)
        self.assertEqual([(request.url.host, request.url.params.get("concept") or request.url.path) for request in self.requests], [
            *(("data.sec.gov", path) for path in paths),
            *(("gdeltcloud.com", field) for field in (FACT_FIELDS[0], "NetIncomeLoss", *FACT_FIELDS[1:])),
        ])
        self.assertEqual((fact.start, fact.end, fact.filed, fact.value), (None, date(2023, 12, 31), cutoff, 501))
        self.assertTrue(fact.via_gdelt)
        self.assertNotIn("via_gdelt", fact.model_dump())
        self.assertNotIn(GDELT_KEY, fact.model_dump_json())
