from datetime import UTC, datetime, timedelta
from io import BytesIO
import json
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient
from urllib3 import HTTPResponse

from backend.aihot_feeds import parse_titles
from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.market_vendors import NewsVendors
from backend.models import News
from backend.news_archive import NewsArchive, Paused, detail, identity, search
from backend.news_content import ArticleHTML, Content, Story, check_news_host, download
from backend.research_model import LocalResearchModel
from backend.research_models import EvidenceItem
from backend.research_sources import _Feed, _feed_documents, _sec_documents
from backend.research_store import ResearchStore


NOW = datetime(2026, 12, 21, 14, tzinfo=UTC)
URL = "https://news.example/report"
BODY = "The memory maker has disclosed a long-term contract for Zephyr. 新增产能集中在苏州。"
ROOT = "/api/v1/research"
SETTINGS = ROOT + "/settings/integrations"
BASE = ROOT + "/news"


def story(body="", url=URL, source="yfinance", asset="XNAS:MU"):
    return Story(url, "Capacity update", "Daily", source, NOW, (asset,), Content(body))


class ArchiveTest(TestCase):
    def setUp(self):
        self.now = NOW
        db = Path(self.enterContext(TemporaryDirectory())) / "private.sqlite"
        self.store = ResearchStore(db)
        self.addCleanup(self.store.close)
        self.settings = SimpleNamespace(values={"newsArchiveEnabled": "1"})
        self.archive = NewsArchive(self.store, self.settings, lambda: self.now, offline=False)
        self.id = identity(URL)

    def test_first_reads_progress_ahead_of_old_rechecks_without_starving_revisions(self):
        def read(url, reserve, agent):
            reserve()
            return Content(BODY)

        old = [URL + suffix for suffix in ("-old-a", "-old-b")]
        self.archive.save([story(url=url) for url in old])
        with patch("backend.news_archive.download", side_effect=read):
            self.archive.step()
            self.archive.step()
        self.now += timedelta(days=1, minutes=2)
        archive = NewsArchive(self.store, self.settings, lambda: self.now, offline=False)
        new = [URL + f"-new-{index}" for index in range(5)]
        archive.save([story(url=url) for url in new])
        with patch("backend.news_archive.download", side_effect=read) as fetch:
            for _ in range(7):
                archive.step()
            self.assertEqual([call.args[0] for call in fetch.call_args_list],
                             [*new[:4], old[0], new[-1], old[1]])
        self.assertEqual(search(archive).requests, 7)

    def test_manual_jobs_are_fifo_and_survive_restart_without_bypassing_limits(self):
        archive = self.archive
        self.settings.values.update(newsDailyLimit="1")
        urls = [URL + suffix for suffix in ("", "-second", "-third")]
        archive.save([story(url=url) for url in urls])
        self.now += timedelta(minutes=5)
        for url in [urls[2], urls[1], urls[2]]:
            self.assertTrue(archive.retry(identity(url)))
            self.assertTrue(detail(archive, identity(url)).prioritized)
        archive = NewsArchive(self.store, self.settings, lambda: self.now, offline=False)

        def get(url, reserve, agent):
            reserve()
            return Content(BODY)

        with patch("backend.news_archive.download", side_effect=get) as fetch:
            archive.step()
            archive.step()
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [urls[2]])
            self.assertFalse(detail(archive, identity(urls[2])).prioritized)
            self.assertTrue(detail(archive, identity(urls[1])).prioritized)
            self.now += timedelta(days=1)
            archive.step()
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [urls[2], urls[1]])
        self.assertEqual(detail(archive, self.id).state, "pending")

    def test_archive_counts_are_independent_of_results_and_recheck_state(self):
        self.archive.save([story(BODY), story(url=URL + "-absent")])
        self.assertTrue(self.archive.retry(self.id))
        with patch("backend.news_archive.download", side_effect=ValueError("virtual_dns")):
            self.archive.step()
        page = search(self.archive, q="no matching results")
        self.assertEqual(page.items, [])
        self.assertEqual(page.requests, 0)
        self.assertEqual(page.stats.counts, {"pending": 1, "fetching": 0, "retry": 0, "failed": 1, "ready": 0})
        self.assertEqual((page.stats.withBody, page.stats.versions, page.stats.virtualDns), (1, 2, 1))
        item = detail(self.archive, self.id)
        self.assertFalse(item.prioritized)
        self.assertEqual((item.issue, item.body), ("virtual_dns", BODY))
        self.assertTrue(self.archive.retry(self.id))
        self.archive.save([story(BODY + " Additional material.")])
        self.assertFalse(detail(self.archive, self.id).prioritized)
        self.assertEqual(search(self.archive, state="pending").stats.versions, 3)

    def test_links_match_publication_and_title_when_the_source_reuses_a_url(self):
        self.archive.save([story(BODY)])
        first = News(id="first", title="Capacity update", publisher="Daily", url=URL + "?utm_campaign=alert", publishedAt=NOW)
        later = first.model_copy(update={"id": "later", "publishedAt": NOW + timedelta(seconds=1)})
        renamed = first.model_copy(update={"id": "renamed", "title": "Another update"})
        sample = News(id="demo", title="Demo", publisher="Example", url="/api/v1/demo/news/example", publishedAt=NOW)
        links = self.archive.links([first, later, renamed, sample])
        self.assertEqual(list(links), ["first"])
        self.assertTrue(links["first"].hasBody)
        self.assertEqual(links["first"].id, self.id)
        self.assertEqual(links["first"].version, "1")
        self.archive.clock = lambda: later.publishedAt
        self.archive.save([Story(URL, first.title, first.publisher, "yfinance", later.publishedAt, ("XNAS:MU",), Content())])
        links = self.archive.links([first, later])
        self.assertEqual(links["first"].version, "1")
        self.assertEqual(links["later"].version, "2")
        self.assertFalse(links["later"].hasBody)

    def test_immutable_versions_dedup_filtering_and_point_in_time(self):
        archive = self.archive
        archive.save([story(BODY, URL + "/?utm_source=tracking#top"), story(BODY),
                      story("", URL + "?gclid=1", "finnhub", "XNAS:AAPL")])
        item = detail(archive, self.id)
        self.assertEqual(item.instruments, ["XNAS:AAPL", "XNAS:MU"])
        self.assertEqual(len(item.versions), 1)
        self.now += timedelta(hours=1)
        archive.save([story("Revised content for factory B"), story()])
        self.assertEqual(detail(archive, self.id).versions, ["2", "1"])
        self.assertEqual(detail(archive, self.id, "1").body, BODY)
        self.assertIsNone(detail(archive, self.id, "3"))
        for term in ("ZePhyR", "产能集中", "苏州", "州"):
            page = search(archive, term, instrument="xnas:mu", source="daily", topic="存储", start=NOW.date())
            self.assertEqual(len(page.items), 1)
            self.assertFalse(page.items[0].current)
        self.assertEqual(search(archive, '" OR *').items, [])
        self.assertEqual(search(archive, end=NOW.date()-timedelta(days=1)).items, [])
        self.assertEqual(search(archive, instrument="XNAS:NVDA").items, [])
        self.assertEqual(search(archive).items[0].version, "2")
        self.assertEqual(archive.workspace("Zephyr", [], NOW)[0].material.excerpts[0].text, BODY)
        self.assertFalse(archive.workspace("Zephyr", [], self.now))
        self.assertFalse(archive.workspace("Zephyr", [], NOW - timedelta(seconds=1)))
        evidence = EvidenceItem(id="news1", kind="news", title="Capacity", source="news", url=URL, publishedAt=NOW)
        first, = archive.enrich([evidence], NOW)
        revised, = archive.enrich([evidence], self.now)
        self.assertNotEqual(first.id, revised.id)
        self.assertEqual(first.material.excerpts[0].text, BODY)
        self.assertIsNone(evidence.material)

    def test_all_accepted_official_entries_before_radar_limit_and_custom_rss(self):
        self.settings.values.update(aihotEnabled="1", RICHMAN_RADAR_ENABLED="1")
        xml = '<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>' + "".join(
            f"""<item><title>Update {i}</title><link>https://www.eia.gov/{i}</link>
            <pubDate>Mon, 21 Dec 2026 12:00:00 GMT</pubDate><author>Editor</author>
            <content:encoded><![CDATA[<p>{BODY*20}</p><script>bad</script>]]></content:encoded>
            <description>Short</description></item>""" for i in range(31)) + "</channel></rss>"
        with self.archive.collecting():
            self.assertEqual(len(parse_titles("eia", xml.encode(), NOW)), 25)
            feed = _Feed(url="https://daily.example/rss", name="Daily", nature="report", instruments=["XNAS:MU"])
            _feed_documents(xml.replace("www.eia.gov", "daily.example").encode(), feed, "rss:daily", NOW)
            _feed_documents(b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom</title>
              <link href="https://daily.example/atom"/><published>2026-12-20T10:00:00Z</published>
              <content type="html">&lt;p&gt;Body of the atom entry&lt;/p&gt;</content></entry></feed>""",
                            feed, "rss:daily", NOW)
        self.assertTrue(search(self.archive).hasMore)
        self.assertEqual(len(search(self.archive, source="aihot", offset=20).items), 11)
        for host in ("www.eia.gov", "daily.example"):
            item = detail(self.archive, identity("https://" + host + "/30"))
            self.assertEqual((item.author, item.summary, item.body), ("Editor", "Short", BODY*20))
        self.assertEqual(search(self.archive, "atom entry").items[0].origin, "feed")
        self.assertEqual(search(self.archive).requests, 0)

    def test_official_inline_release_is_not_a_media_attachment_or_a_summary(self):
        self.settings.values.update(aihotEnabled="1", RICHMAN_RADAR_ENABLED="1")
        url = "https://nvidianews.nvidia.com/news/quarter"
        xml = f"""<rss xmlns:media="http://search.yahoo.com/mrss/"><channel>
            <item><title>Results</title><link>{url}</link>
            <pubDate>Mon, 21 Dec 2026 12:00:00 GMT</pubDate>
            <media:content url="https://media.example/image" type="image/jpeg">image</media:content>
            <description>Brief</description>{{}}</item></channel></rss>"""
        with self.archive.collecting():
            for external in ('', '<content src="https://example.org/other">wrong</content>',
                             '<content type="application/pdf">wrong</content>'):
                parse_titles("nvda", xml.format(external).encode(), NOW)
        first = detail(self.archive, identity(url))
        self.assertEqual((first.body, first.summary, first.origin), ("", "Brief", "metadata"))
        article = """<content>&lt;![CDATA[&lt;p&gt;Quarterly results&lt;/p&gt;&lt;script&gt;untrusted&lt;/script&gt;
            &lt;table&gt;&lt;tr&gt;&lt;td&gt;Revenue&lt;/td&gt;&lt;td&gt;2026&lt;/td&gt;&lt;td&gt;314&lt;/td&gt;
            &lt;/tr&gt;&lt;/table&gt;]]&gt;</content>"""
        with self.archive.collecting():
            for _ in range(2):
                parse_titles("nvda", xml.format(article).encode(), NOW)
        latest = detail(self.archive, first.id)
        self.assertEqual((latest.origin, latest.state, latest.summary), ("feed", "ready", "Brief"))
        self.assertEqual(latest.body, "Quarterly results\nRevenue 2026 314")
        self.assertEqual(latest.versions, [latest.version, first.version])
        self.assertEqual(detail(self.archive, first.id, first.version).body, "")
        result = search(self.archive, "Revenue 2026", source="aihot")
        self.assertEqual((result.items[0].version, result.requests), (latest.version, 0))

    @skipUnless(environ.get("RICHMAN_TEST_AIHOT_RSS"), "optional official release feed")
    def test_official_release_feed_carries_searchable_bodies(self):
        self.settings.values.update(aihotEnabled="1", RICHMAN_RADAR_ENABLED="1")
        xml = (Path(environ["RICHMAN_TEST_AIHOT_RSS"]) / "nvda.xml").read_bytes()
        with self.archive.collecting():
            headlines = parse_titles("nvda", xml, NOW)
        page = search(self.archive, source="aihot")
        self.assertGreater(page.stats.withBody, 0)
        self.assertEqual(page.requests, 0)
        release = next(item for item in page.items if item.origin == "feed")
        self.assertIn(release.url, [item.url for item in headlines])
        text = detail(self.archive, release.id).body
        self.assertGreater(len(text), 100)
        self.assertNotIn("<![CDATA[", text)
        self.assertNotIn("<script", text)
        self.assertTrue(search(self.archive, text[:20], source="aihot").items)

    def test_seed_existing_evidence_captures_today_without_rewriting_history(self):
        original = EvidenceItem(id="prior", kind="news", title="Yesterday", url=URL,
                                publishedAt=NOW-timedelta(days=2), source="finnhub", instruments=["XNAS:MU"])
        self.store.save_evidence([original])
        with patch("backend.news_archive.download", return_value=Content(BODY)):
            self.archive.step()
        record = detail(self.archive, self.id)
        self.assertEqual((record.capturedAt, record.publishedAt), (NOW, original.publishedAt))
        self.assertFalse(self.archive.workspace("Zephyr", [], NOW-timedelta(days=1)))
        self.assertEqual(self.store.evidence(["prior"])[0], original)

    def test_vendor_collectors_keep_native_summaries_and_authors(self):
        from backend.market import EquityCatalog
        from backend.massive_stocks import MassiveUsEquityProvider
        from backend.quote_vendors import AlphaVantage, Finnhub, yahoo_news

        instrument = EquityCatalog()["XNAS:AAPL"]
        yahoo = {"news": [{"uuid": "y", "title": "One", "publisher": "Press", "relatedTickers": ["AAPL"],
                           "providerPublishTime": int(NOW.timestamp()), "link": URL+"/y", "summary": "Yahoo"}]}
        alpha = [{"url": URL+"/a", "time_published": "20261221T140000", "source": "Press", "title": "Two",
                  "summary": "Alpha", "authors": ["A", "B"]}]
        finn = [{"url": URL+"/f", "datetime": int(NOW.timestamp()), "id": 15, "headline": "Three",
                 "source": "Press", "summary": "Finnhub"}]
        massive = MassiveUsEquityProvider("fixture", self.store.path.with_name("stock.db"))
        sample = SimpleNamespace(tickers=["AAPL"], publisher=SimpleNamespace(name="Press"), id="m", title="Four",
                                 article_url=URL+"/m", insights=[], published_utc=NOW, description="Massive", author="R")
        with (self.archive.collecting(), patch("backend.quote_vendors.YfData") as data,
              patch.object(AlphaVantage, "_query", return_value=alpha), patch.object(Finnhub, "_query", return_value=finn),
              patch.object(massive._sdk, "list_ticker_news", return_value=[sample])):
            data.return_value.get_raw_json.return_value = yahoo
            list(yahoo_news(instrument, NOW))
            list(AlphaVantage("sample").news(instrument, NOW))
            list(Finnhub("sample").news(instrument, NOW))
            massive._load_news(instrument.id, NOW)
        rows = search(self.archive, instrument=instrument.id).items
        self.assertEqual({row.summary for row in rows}, {"Yahoo", "Alpha", "Finnhub", "Massive"})
        self.assertEqual({row.author for row in rows}, {"A, B", "", "R"})
        self.assertTrue(all(row.state == "pending" for row in rows))

    def test_newer_headline_never_uses_stale_body(self):
        self.archive.save([story(BODY)])
        self.now += timedelta(days=1)
        self.archive.save([Story(URL, "New status", "Daily", "rss:1", self.now)])
        self.assertEqual(detail(self.archive, self.id).state, "pending")
        with self.store.connect() as db:
            self.assertIsNone(self.archive.excerpt(db, URL, self.now))
            self.assertEqual(self.archive.excerpt(db, URL, NOW).text, BODY)

    def test_sec_and_summary_only_are_queued(self):
        entry = {"form": ["10-Q"], "accessionNumber": ["0000723125-26-900001"],
                 "acceptanceDateTime": ["2026-12-20T11:00Z"], "primaryDocument": ["report.htm"]}
        with self.archive.collecting():
            _sec_documents(json.dumps({"filings": {"recent": entry}}).encode(), "0000723125", ["XNAS:MU"], NOW)
            feed = _Feed(url="https://daily.example/rss", name="Daily", nature="report")
            _feed_documents(f"""<rss><channel><item><title>A</title><link>{URL}</link>
                <pubDate>Mon, 21 Dec 2026 12:00:00 GMT</pubDate><description>Summary</description>
                </item></channel></rss>""".encode(), feed, "rss:daily", NOW)
        self.assertEqual(len(search(self.archive, state="pending").items), 2)
        self.assertEqual(detail(self.archive, self.id).summary, "Summary")
        self.assertFalse(detail(self.archive, self.id).body)

    def test_retry_budget_restart_recheck_and_pause(self):
        self.settings.values.update(newsDailyLimit="1")
        archive = self.archive
        archive.save([story(), story()])
        def fail(url, reserve, agent):
            reserve()
            raise TimeoutError
        def success(url, reserve, agent):
            reserve()
            return Content(BODY)
        with patch("backend.news_archive.download", side_effect=fail) as fetch:
            archive.step()
            archive.step()
            self.assertEqual(fetch.call_count, 1)
        self.assertEqual(detail(archive, self.id).state, "retry")
        self.now += timedelta(minutes=6)
        archive = NewsArchive(ResearchStore(archive.store.path), self.settings, lambda: self.now, offline=False)
        self.addCleanup(archive.store.close)
        with patch("backend.news_archive.download", side_effect=success) as fetch:
            archive.step()
            fetch.assert_not_called()
            self.now += timedelta(days=1)
            self.settings.values.update(newsArchiveEnabled="0")
            archive.step()
            with self.assertRaises(Paused):
                archive.retry(self.id)
            fetch.assert_not_called()
            self.settings.values.update(newsArchiveEnabled="1")
            archive.step()
            self.assertEqual(detail(archive, self.id).body, BODY)
            self.now += timedelta(days=1)
            archive.step()
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(len(detail(archive, self.id).versions), 2)
        self.settings.values.update(newsArchiveEnabled="0")
        self.assertEqual(detail(archive, self.id).body, BODY)

    def test_retry_exhaustion_manual_recovery_and_stale_lease(self):
        self.archive.save([story()])
        with patch("backend.news_archive.download", side_effect=ValueError("http_503")) as get:
            for delay in (5, 30, 180, 180):
                self.archive.step()
                self.now += timedelta(minutes=delay)
            self.archive.step()
            self.assertEqual(get.call_count, 4)
        self.assertEqual(detail(self.archive, self.id).state, "failed")
        self.assertTrue(self.archive.retry(self.id))
        def concurrent(url, reserve, agent):
            reserve()
            with self.assertRaises(Paused):
                self.archive.retry(self.id)
            self.archive.save([story("New feed version")])
            return Content("Outdated response")
        with patch("backend.news_archive.download", side_effect=concurrent):
            self.archive.step()
        self.assertEqual(detail(self.archive, self.id).body, "New feed version")

    def test_aihot_disabled_prevents_queued_requests(self):
        self.settings.values.update(aihotEnabled="1", RICHMAN_RADAR_ENABLED="1")
        self.archive.save([story(source="aihot:eia")])
        self.settings.values.update(aihotEnabled="0")
        with patch("backend.news_archive.download") as fetch:
            self.archive.step()
            fetch.assert_not_called()
        with self.assertRaises(Paused):
            self.archive.retry(self.id)


class DownloadTest(TestCase):
    @patch("backend.news_content._verge_socket", return_value=None)
    def test_reserved_proxy_answers_are_diagnosed_without_opening_a_connection(self, resolver):
        for addresses, reason in ((["198.18.0.15"], "virtual_dns"), (["198.19.255.2"], "virtual_dns"),
                                  (["198.18.0.15", "10.1.2.3"], "blocked_host"),
                                  (["93.184.216.34", "::1"], "blocked_host")):
            replies = [(0, 0, 0, "", (ip, 443)) for ip in addresses]
            reserve = Mock()
            with self.subTest(addresses=addresses), patch("backend.news_content.socket.getaddrinfo", return_value=replies), \
                    patch("backend.news_content.urllib3.HTTPSConnectionPool") as pool:
                with self.assertRaisesRegex(ValueError, reason):
                    download(URL, reserve)
                reserve.assert_not_called()
                pool.assert_not_called()
        self.assertEqual(resolver.call_count, 2)  # No fallback on mixed/private answers.

    @patch("backend.news_content.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("198.18.0.7", 443))])
    @patch("backend.news_content._verge_socket", return_value="/test/verge.sock")
    def test_verge_dns_revalidates_and_pins_each_redirect(self, _socket, _lookup):
        def query(request):
            self.assertEqual(str(request.url), "http://localhost/dns/query?name=news.example&type=A")
            return httpx.Response(200, json={"Status": 0, "Answer": [
                {"type": 5, "data": "cdn.example."}, {"type": 1, "data": next(answers)}]})

        answers = iter(["93.184.216.34", "93.184.216.35", "127.0.0.1"])
        reserve = Mock()
        with patch("backend.news_content.httpx.HTTPTransport", side_effect=lambda **kw: httpx.MockTransport(query)) as transport, \
                patch("backend.news_content.urllib3.HTTPSConnectionPool") as factory:
            self.assertEqual(check_news_host("news.example"), "public")
            factory.assert_not_called()
            transport.assert_called_once_with(uds="/test/verge.sock")
            get = factory.return_value.__enter__.return_value.urlopen
            get.return_value = HTTPResponse(body=BytesIO(), preload_content=False, status=302,
                                            headers={"Location": "/next"})
            with self.assertRaisesRegex(ValueError, "blocked_host"):
                download(URL, reserve)
            self.assertEqual(factory.call_args.args, ("93.184.216.35",))
            self.assertEqual(factory.call_args.kwargs["server_hostname"], "news.example")
            self.assertEqual(get.call_args.kwargs["headers"]["Host"], "news.example")
            reserve.assert_called_once_with()

    @patch("backend.news_content.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("198.18.0.7", 443))])
    @patch("backend.news_content._verge_socket", return_value="/test/verge.sock")
    def test_verge_unavailable_malformed_and_nonpublic_answers_fail_closed(self, _socket, _lookup):
        public = {"type": 1, "data": "93.184.216.34"}
        for answer, issue in [
            ([], "virtual_dns"), ([{"type": 1, "data": "198.18.1.1"}], "virtual_dns"),
            ([public, {"type": 1, "data": "invalid"}], "virtual_dns"),
            ([public, {"type": 1, "data": "10.0.0.1"}], "blocked_host"),
        ]:
            with self.subTest(answer=answer), patch("backend.news_content.httpx.Client") as client:
                reply = client.return_value.__enter__.return_value.get.return_value
                reply.raise_for_status.return_value.json.return_value = {"Status": 0, "Answer": answer}
                self.assertEqual(check_news_host("news.example"), issue)
        with patch("backend.news_content.httpx.Client", side_effect=httpx.ReadTimeout("timeout")):
            self.assertEqual(check_news_host("news.example"), "virtual_dns")
        _socket.side_effect = FileNotFoundError()
        self.assertEqual(check_news_host("news.example"), "virtual_dns")

    def test_pin_redirect_revalidation_and_extraction(self):
        def response(status, html="", **headers):
            return HTTPResponse(body=BytesIO(html.encode()), status=status, preload_content=False,
                                headers={"Content-Type": "text/html", **headers})
        reserve = Mock()
        with patch("backend.news_content.urllib3.HTTPSConnectionPool") as factory, patch(
            "backend.news_content.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 443))]):
            get = factory.return_value.__enter__.return_value.urlopen
            get.side_effect = [response(302, Location="/redirect"), response(200, f"""
                <meta name="author" content="Writer"><nav>ignore this</nav><article>
                <p>{BODY}</p><script>ignore this too</script></article>""")]
            self.assertEqual(download(URL, reserve), Content(BODY, "", "Writer"))
            self.assertEqual(reserve.call_count, 2)
            self.assertEqual(factory.call_args.args, ("93.184.216.34",))
            self.assertEqual(factory.call_args.kwargs["assert_hostname"], "news.example")
            get.side_effect = [response(302, Location="https://127.0.0.1/")]
            with self.assertRaises(ValueError):
                download(URL, reserve)
            self.assertEqual(reserve.call_count, 3)
        with patch("backend.news_content.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("10.0.0.1", 443))]):
            with self.assertRaisesRegex(ValueError, "blocked_host"):
                download(URL, reserve)
        self.assertEqual(reserve.call_count, 3)

    def test_jsonld_and_no_article(self):
        markup = json.dumps({"@graph": [{"articleBody": BODY}]})
        self.assertEqual(ArticleHTML(f'<script type="application/ld+json">{markup}</script>').content().body, BODY)
        with self.assertRaisesRegex(ValueError, "no_body"):
            ArticleHTML("<nav><p>" + BODY + "</p></nav>").content()


class NewsApiTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(environ, {"RICHMAN_DATA_MODE": "live", "RICHMAN_NEWS_ARCHIVE_ENABLED": "1",
                                               "newsArchiveEnabled": "1"}, clear=True))
        self.db = Path(self.enterContext(TemporaryDirectory())) / "test.db"
        self.download = self.enterContext(patch("backend.news_archive.download", side_effect=AssertionError))

    def app(self):
        news = News(id="one", title="One", publisher="Daily", publishedAt=NOW, url=URL)
        vendor = NewsVendors(("yfinance",), {"yfinance": lambda *_: [news]}, None)
        app = create_app(provider=DemoUsEquityProvider(), research_store=ResearchStore(self.db), news_vendors=vendor)
        app.state.research.now = lambda: NOW
        return app

    def save(self, client, **changes):
        revision = client.get(SETTINGS).raise_for_status().json()["revision"]
        return client.put(SETTINGS, json={"revision": revision, "changes": changes})

    def test_failed_address_review_is_dns_only_deduplicated_and_bound_to_current_permitted_articles(self):
        app = self.app()
        archive = app.state.research.news_archive
        endpoint = BASE + "/check-addresses"

        def lookup(host, port, **kwargs):
            if host == "down.example":
                raise OSError("No answer")
            addresses = {"news.example": ["93.184.216.34"], "mapped.example": ["198.19.0.1"],
                         "mixed.example": ["93.184.216.34", "::1"]}[host]
            return [(0, 0, 0, "", (address, port)) for address in addresses]

        with patch.object(archive, "run"), patch("backend.research_radar.run_radar"), TestClient(app) as client:
            self.save(client, newsArchiveEnabled="1", radarEnabled="1", aihotEnabled="1").raise_for_status()
            hosts = ["news", "mapped", "news", "mixed", "down", "old", "paused", "stored", "format", "busy"]
            urls = [f"https://{name}.example/article/{i}" for i, name in enumerate(hosts)]
            archive.save([story(BODY if name == "stored" else "", url, "aihot:feed" if name == "paused" else "rss")
                          for name, url in zip(hosts, urls)])
            self.save(client, aihotEnabled="0").raise_for_status()
            ids = [identity(url) for url in urls]
            with archive.store.connect() as db:
                db.execute("UPDATE news_article SET state='failed',due=NULL,issue='blocked_host'")
                db.execute("UPDATE news_article SET issue='virtual_dns' WHERE id=?", (ids[1],))
                db.execute("UPDATE news_article SET issue='format' WHERE id=?", (ids[8],))
                db.execute("UPDATE news_article SET lease='busy' WHERE id=?", (ids[9],))
            before = client.get(BASE).raise_for_status().json()
            versions = {item["id"]: item["version"] for item in before["items"]}
            items = [{"id": article, "version": versions[article]} for article in ids]
            items[5]["version"] = "999"
            batch = {"items": items}
            with patch("backend.news_content.socket.getaddrinfo", side_effect=lookup) as resolve, \
                    patch("backend.news_content._verge_socket", return_value=None):
                for invalid in ([], items * 3, [{**items[0], "url": URL}], [{"id": URL, "version": "1"}]):
                    self.assertEqual(client.post(endpoint, json={"items": invalid}).status_code, 422)
                with archive._checking:
                    self.assertEqual(client.post(endpoint, json=batch).status_code, 409)
                resolve.assert_not_called()
                review = client.post(endpoint, json=batch).raise_for_status().json()
                self.assertEqual([c.args[0] for c in resolve.call_args_list],
                                 ["news.example", "mapped.example", "mixed.example", "down.example"])
                expected = ["public", "virtual_dns", "public", "blocked_host", "unavailable", *(["skipped"] * 5)]
                self.assertEqual(review["items"], [{**item, "result": result} for item, result in zip(items, expected)])
                self.assertEqual(before, client.get(BASE).raise_for_status().json())
                resolve.reset_mock()
                self.save(client, newsArchiveEnabled="0").raise_for_status()
                refused = client.post(endpoint, json=batch)
                self.assertEqual((refused.status_code, refused.json()), (409, {"detail": "news_address_check_unavailable"}))
                resolve.assert_not_called()
            self.download.assert_not_called()

    def test_batch_retry_is_bounded_versioned_idempotent_and_ordered(self):
        app = self.app()
        archive = app.state.research.news_archive
        endpoint = BASE + "/retry"
        with patch.object(archive, "run"), patch("backend.research_radar.run_radar"), TestClient(app) as client:
            self.save(client, newsArchiveEnabled="1", radarEnabled="1", aihotEnabled="1").raise_for_status()
            urls = [URL + suffix for suffix in ("", "-next", "-paused", "-ready", "-busy", "-new")]
            archive.save([story(BODY if i == 3 else "", url, "aihot:azure" if i == 2 else "yfinance")
                          for i, url in enumerate(urls)])
            self.save(client, aihotEnabled="0").raise_for_status()
            ids = [identity(url) for url in urls]
            with archive.store.connect() as db:
                db.execute("UPDATE news_article SET state='failed',due=NULL,attempts=4,issue='virtual_dns'")
                db.execute("UPDATE news_article SET state='fetching',lease='active' WHERE id=?", (ids[4],))
            page = client.get(BASE).raise_for_status().json()
            self.assertFalse(page["aihotEnabled"])
            versions = {row["id"]: row["version"] for row in page["items"]}
            targets = [{"id": key, "version": versions[key]} for key in ids]
            targets[5]["version"] = "999"
            batch = {"items": [targets[1], *targets, {"id": "f"*64, "version": "1"}]}
            for items in ([], [targets[0]] * 21, [{"id": URL, "version": "1"}],
                          [{**targets[0], "url": URL}], [{**targets[0], "version": "-1"}]):
                self.assertEqual(client.post(endpoint, json={"items": items}).status_code, 422)
            self.assertEqual(client.post(endpoint, json=batch).raise_for_status().json(), {"queued": 2, "skipped": 6})
            self.assertEqual(client.post(endpoint, json=batch).raise_for_status().json(), {"queued": 0, "skipped": 8})
            with archive.store.connect() as db:
                self.assertEqual([row[0] for row in db.execute("SELECT article FROM news_manual ORDER BY seq")],
                                 [ids[1], ids[0]])
            self.assertEqual(detail(archive, ids[3]).body, BODY)
            self.assertEqual(detail(archive, ids[4]).state, "fetching")
            self.assertEqual(detail(archive, ids[5]).state, "failed")
            self.assertEqual(client.get(BASE).json()["requests"], 0)
            self.save(client, newsArchiveEnabled="0").raise_for_status()
            unavailable = client.post(endpoint, json=batch)
            self.assertEqual((unavailable.status_code, unavailable.json()), (409, {"detail": "news_retry_unavailable"}))
            self.download.assert_not_called()

    def test_overview_reader_links_do_not_change_the_brief_or_require_live_collection(self):
        app = self.app()
        with TestClient(app) as client, patch("backend.market_vendors.datetime") as clock:
            clock.now.return_value = NOW
            path = "/api/v1/instruments/XNAS%3AAAPL/overview"
            no_archive = client.get(path).raise_for_status().json()
            self.assertEqual(no_archive["archivedNews"], {})
            self.save(client, newsArchiveEnabled="1").raise_for_status()
            pending = client.get(path).raise_for_status().json()
            key = pending["news"][0]["id"]
            self.assertEqual(pending["archivedNews"][key], {"id": identity(URL), "version": "1", "hasBody": False})
            app.state.research.news_archive.save([Story(URL, "One", "Daily", "yfinance", NOW, ("XNAS:AAPL",), Content(BODY))])
            self.save(client, newsArchiveEnabled="0").raise_for_status()
            ready = client.get(path).raise_for_status().json()
            self.assertEqual(ready["archivedNews"][key], {"id": identity(URL), "version": "2", "hasBody": True})
            for item in (pending, ready):
                self.assertEqual(no_archive["snapshotId"], item["snapshotId"])
                self.assertEqual(no_archive["evidence"], item["evidence"])
            self.assertNotIn(BODY, json.dumps(ready, ensure_ascii=False))
            self.download.assert_not_called()

    def test_ui_only_switch_market_capture_api_and_restart(self):
        with TestClient(self.app()) as client:
            self.assertFalse(client.get(BASE).json()["enabled"])
            for field, value in (("newsDailyLimit", "0"), ("newsIntervalSeconds", "2"), ("newsArchiveEnabled", "true")):
                self.assertEqual(self.save(client, **{field: value}).status_code, 422)
            self.save(client, newsArchiveEnabled="1", newsDailyLimit="55").raise_for_status()
            with patch("backend.market_vendors.datetime") as clock:
                clock.now.return_value = NOW
                client.get("/api/v1/instruments/XNAS%3AAAPL/overview").raise_for_status()
            page = client.get(BASE, params={"instrument": "XNAS:AAPL"}).raise_for_status().json()
            self.assertEqual(page["dailyLimit"], 55)
            item, = page["items"]
            path = BASE + "/" + item["id"]
            self.assertEqual(client.get(path + "?version=17").status_code, 404)
            self.assertEqual(client.post(path + "/retry").status_code, 204)
            self.assertEqual(client.get(BASE + "?start=2026-01-02&end=2026-01-01").status_code, 422)
            self.save(client, newsArchiveEnabled="0").raise_for_status()
        with TestClient(self.app()) as client:
            self.assertEqual(client.get(path).json()["title"], "One")
            self.assertFalse(client.get(BASE).json()["enabled"])
            self.assertEqual(client.post(path + "/retry").status_code, 409)
            self.download.assert_not_called()

    def test_workspace_model_receives_only_versioned_text_and_preserves_answer(self):
        app = self.app()
        with TestClient(app) as client:
            self.save(client, newsArchiveEnabled="1").raise_for_status()
            engine = app.state.research
            engine.news_archive.save([story("x"*3000 + BODY)])
            engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "example")
            answer = {"reading": {"headline": "核对供给", "summary": [{"text": "已披露合同", "evidenceIds": ["E1"]}],
                                  "risks": [], "nextChecks": []}}
            with patch.object(engine.local_model, "complete_json", return_value=json.dumps(answer)) as call:
                result = client.post(ROOT + "/workspace", json={"question": "Zephyr 的新闻正文是什么？"}).raise_for_status().json()
            self.assertEqual(result["method"], "local_model")
            model_item = call.call_args.args[1]["evidence"][0]
            self.assertIn(BODY, model_item["material"]["excerpts"][0]["text"])
            engine.news_archive.save([story("Contradiction")])
            ref = result["reading"]["summary"][0]["evidenceIds"][0]
            old = client.get(ROOT + "/evidence/" + ref).raise_for_status().json()
            self.assertIn(BODY, old["material"]["excerpts"][0]["text"])

    def test_report_uses_archived_text_and_drops_headline_only_model_input(self):
        from backend.research_sources import SourceBatch, SourceDocument

        app = self.app()
        with TestClient(app) as client:
            self.save(client, newsArchiveEnabled="1").raise_for_status()
            engine = app.state.research
            engine.assets = []
            engine.news_archive.save([story(BODY)])
            engine.sources = Mock()
            engine.sources.collect.return_value = SourceBatch(documents=[
                SourceDocument(id="a", title="Capacity update", url=URL, publisher="Daily", publishedAt=NOW,
                               kind="report", source="yfinance", instruments=["XNAS:MU"]),
                SourceDocument(id="b", title="Just a headline", url=URL+"/empty", publisher="Other", publishedAt=NOW,
                               kind="report", source="finnhub"),
            ])
            engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "example")
            with patch.object(engine.local_model, "complete_json", return_value="{}") as call:
                report = client.post(ROOT + "/run", json={"period": "close"}).raise_for_status().json()
            items = [r for r in call.call_args.args[1]["evidence"] if r["kind"] == "news" and r["source"] != "demo"]
            self.assertEqual(len(items), 1)
            part = items[0]["material"]["excerpts"][0]
            self.assertEqual(part["text"], BODY)
            link = part["archive"]
            engine.news_archive.save([story("Changed")])
            old = client.get(f"{BASE}/{link['id']}?version={link['version']}").raise_for_status().json()
            self.assertEqual(old["body"], BODY)
            saved = client.get(f"{ROOT}/history/{report['id']}").raise_for_status().json()
            self.assertEqual(saved["evidence"], report["evidence"])
