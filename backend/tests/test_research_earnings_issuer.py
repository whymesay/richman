from datetime import date, datetime
from unittest import TestCase
from unittest.mock import patch
from xml.etree.ElementTree import Element, SubElement, tostring

import httpx

from backend.market import US_EQUITY_INSTRUMENTS
from backend.research_earnings_issuer import collect_issuer_earnings


class IssuerEarningsTest(TestCase):
    def test_micron_official_titles_and_reconciliation_status(self):
        now = datetime.fromisoformat("2026-12-07T01:00:00Z")
        start, end = date(2026, 12, 5), date(2026, 12, 31)
        micron = next(item for item in US_EQUITY_INSTRUMENTS if item.id == "XNAS:MU")
        apple = next(item for item in US_EQUITY_INSTRUMENTS if item.id == "XNAS:AAPL")
        base = "http://investors.micron.com/news/press-release/2026"
        release_path = "Micron-Technology-to-Report-Fiscal-First-Quarter-Results-on-December-17-2026/default.aspx"
        announcement = "Micron Technology to Report Fiscal First Quarter Results on December 17, 2026"
        published = "Thu, 19 Nov 2026 16:01:00 -0500"
        rss = Element("rss")
        channel = SubElement(rss, "channel")
        entries = (
            (announcement, f"{base}/{release_path}", published),
            (announcement, f"{base.replace('micron.com', 'micron.com.example')}/{release_path}", published),
            (announcement, f"{base.replace('/press-release', '/events')}/{release_path}", published),
            ("Micron Technology to Report Fiscal First Quarter Results", f"{base}/no-date/default.aspx", published),
            ("Micron Technology to Host Fiscal First Quarter Earnings Call on December 17, 2026", f"{base}/call/default.aspx", published),
            ("Micron Technology to Report Fiscal First Quarter Results on Friday, December 17, 2026", f"{base}/wrong-weekday/default.aspx", published),
            ("Micron Technology to Report Fiscal Third Quarter Results on December 32, 2026", f"{base}/invalid-date/default.aspx", published),
            ("Micron Technology Reports Fiscal First Quarter Results on December 17, 2026", f"{base}/actual/default.aspx", published),
            ("Micron Technology to Report Fiscal Second Quarter 2027 Results on December 18, 2026", f"{base}/fiscal-year/default.aspx",
             "Fri, 20 Nov 2026 15:00:00 -0500"),
            ("Micron Technology to Report Fiscal Second Quarter 2027 Results on December 16, 2026", f"{base}/superseded/default.aspx", published),
            ("Micron Technology to Report Fiscal Third Quarter Results on December 16, 2026", f"{base}/moved/default.aspx", published),
            ("Micron Technology to Report Fiscal Third Quarter Results on January 10, 2027", f"{base}/out-of-range/default.aspx",
             "Fri, 20 Nov 2026 15:00:00 -0500"),
            ("Micron Technology to Report Fiscal Fourth Quarter Results on December 31, 2026", f"{base}/future-source/default.aspx",
             "Tue, 29 Dec 2026 15:00:00 -0500"),
        )
        for title, url, when in entries:
            item = SubElement(channel, "item")
            SubElement(item, "title").text = title
            SubElement(item, "link").text = url
            SubElement(item, "pubDate").text = when

        def collect(response, instruments):
            def send(request):
                self.assertEqual(str(request.url), "https://investors.micron.com/rss/pressrelease.aspx")
                return response

            with patch("backend.research_earnings_issuer._client",
                       return_value=httpx.Client(transport=httpx.MockTransport(send))) as client:
                result = collect_issuer_earnings(instruments, start, end, now)
                self.assertEqual(client.call_count, int(micron in instruments))
                return result

        records, successful = collect(httpx.Response(200, content=tostring(rss)), [micron, apple])
        self.assertEqual(successful, {micron.id})
        self.assertEqual([(row.date, row.fiscalPeriod, row.fiscalYear) for row in records],
                         [(date(2026, 12, 17), "Q1", None), (date(2026, 12, 18), "Q2", 2027)])
        release = records[0]
        self.assertEqual((release.instrumentId, release.source, release.confirmed, release.scheduledTime),
                         (micron.id, "issuer", True, None))
        self.assertEqual(release.confirmationUrl, f"{base.replace('http:', 'https:')}/{release_path}")
        self.assertEqual(release.confirmationUrl, release.sourceUrl)
        self.assertEqual((release.estimatedEps, release.actualEps, release.estimatedRevenue, release.actualRevenue), (None,) * 4)
        self.assertEqual(collect(httpx.Response(200, content=b"<rss><channel/></rss>"), [micron]), ([], {micron.id}))
        self.assertEqual(collect(httpx.Response(503), [micron]), ([], set()))
        self.assertEqual(collect(httpx.Response(200, content=b"<html/>"), [micron]), ([], set()))
        self.assertEqual(collect(httpx.Response(500), [apple]), ([], set()))
