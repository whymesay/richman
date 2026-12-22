from datetime import UTC, datetime, timedelta
from os import environ
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.aihot_feeds import FEEDS, Headline, parse_titles
from backend.app import create_app
from backend.cloud import cloud_evidence
from backend.demo import DemoUsEquityProvider, demo_brief
from backend.market_vendors import NewsVendors
from backend.models import Overview
from backend.research_radar import _iteration, tick
from backend.research_radar_feeds import Digest, _store
from backend.research_radar_store import count
from backend.research_store import ResearchStore
from integrations.aihot import check_updates


NOW = datetime(2026, 12, 18, 18, tzinfo=UTC)
HOUR = timedelta(hours=1)
AAPL = "/api/v1/instruments/XNAS%3AAAPL"
SETTINGS = "/api/v1/research/settings/integrations"


def rss(link, title="Apple expands capacity", day=17):
    return f"""<item><title>{title}</title><link>{link}</link>
        <pubDate>{day} Dec 2026 12:00:00 -0500</pubDate></item>"""


def feed(items):
    return f"<rss><channel>{items}</channel></rss>".encode()


class FeedTest(TestCase):
    def test_rss_is_local_and_normalizes_html_dates_relative_links_and_duplicates(self):
        body = feed(rss("/news?id=8&amp;utm_source=rss#top", "&lt;b&gt;Apple&lt;/b&gt;  &amp;  AI")
                    + rss("https://www.eia.gov/news?id=8", day=16)
                    + rss("https://www.eia.gov.invalid/test") + rss("/future", day=19))
        with patch.dict(environ, {"PATH": ""}, clear=True), patch("subprocess.run") as run:
            item, = parse_titles("eia", body, NOW)
            run.assert_not_called()
        self.assertEqual(item, Headline(title="Apple & AI", url="https://www.eia.gov/news?id=8",
                                        at=NOW-timedelta(hours=25), updatedOnly=False))

    def test_atom_bases_alternate_link_and_xhtml(self):
        body = b"""<feed xmlns="http://www.w3.org/2005/Atom" xml:base="/services/">
          <entry xml:base="incidents/"><link rel="self" href="private"/>
          <link rel="alternate" xml:base="area/" href="42"/>
          <title type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">One <b>cloud</b> outage</div></title>
          <updated>2026-12-18T19:00:00+01:00</updated></entry></feed>"""
        row, = parse_titles("azure", body, NOW)
        self.assertEqual(row.url, "https://azure.status.microsoft/services/incidents/area/42")
        self.assertEqual(row.title, "One cloud outage")
        self.assertTrue(row.updatedOnly)
        self.assertEqual(row.at, NOW)

    def test_atom_fallback_preserves_literal_titles_and_distinguishes_revisions(self):
        body = b"""<feed>
          <entry><title type="text">A &lt;b&gt;literal&lt;/b&gt;</title><link rel="related" href="/first"/>
            <published>2026-12-18T14:00Z</published><updated>2026-12-18T17:00Z</updated></entry>
          <entry><title type="html">A&lt;b&gt;new&lt;/b&gt;report</title><link href="/second"/>
            <published>invalid</published><updated>2026-12-18T15:00Z</updated></entry>
          <entry><title>Missing link</title><updated>2026-12-18T16:00Z</updated></entry>
        </feed>"""
        revision, original = parse_titles("fed", body, NOW)
        self.assertEqual(original.url, "https://www.federalreserve.gov/first")
        self.assertEqual(original.title, "A <b>literal</b>")
        self.assertEqual(original.at, NOW - 4 * HOUR)
        self.assertFalse(original.updatedOnly)
        self.assertEqual(revision.title, "A new report")
        self.assertTrue(revision.updatedOnly)

    def test_rdf_and_guid_fallback_preserve_original_publication(self):
        rdf = b"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
          xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns="http://purl.org/rss/1.0/">
          <item><title>Fed</title><link>/releases/1</link><dc:date>2026-12-18T17:00Z</dc:date></item></rdf:RDF>"""
        row, = parse_titles("fed", rdf, NOW)
        self.assertEqual(row.at, NOW-HOUR)
        self.assertFalse(row.updatedOnly)
        body = feed('<item><title><![CDATA[Report <b>today</b>]]></title>'
                    '<guid>https://nvidianews.nvidia.com/news/1</guid><published>2026-12-18T17:00Z</published></item>')
        self.assertEqual(parse_titles("nvda", body, NOW)[0].title, "Report today")

    def test_rejects_unsafe_empty_or_malformed_items(self):
        self.assertEqual(parse_titles("fed", feed(""), NOW), [])
        for body in (b"<rss>", b"<html/>", b"x"*1_500_001, b"<!DOCTYPE rss><rss/>",
                     feed(rss("javascript:alert(1)")), feed(rss("//evil.test/x")),
                     feed(rss("/x").replace(" -0500", "")), feed(rss("/x", day=19)),
                     feed("<item><title>bad</title></item>")):
            with self.subTest(length=len(body)), self.assertRaises(ValueError):
                parse_titles("fed", body, NOW)
        with self.assertRaises(ValueError):
            parse_titles("unregistered", feed(""), NOW)

    def test_feed_limits(self):
        body = feed("".join(rss(f"/news/{i}", "x"*500) for i in range(100)) + rss("/late", day=18))
        rows = parse_titles("eia", body, NOW)
        self.assertEqual(len(rows), 25)
        self.assertTrue(all(len(item.title) == 420 and not item.url.endswith("late") for item in rows))

    def test_update_check_only_uses_head_and_reports_changed_paths(self):
        with patch.object(check_updates, "urlopen") as get, patch("builtins.print") as output:
            get.return_value.__enter__.return_value.headers.get.side_effect = ["a", "b"] + ["c"] * (2 * (len(check_updates.FILES) - 1))
            check_updates.main()
            self.assertEqual(get.call_count, 2 * len(check_updates.FILES))
            self.assertTrue(all(call.args[0].method == "HEAD" for call in get.call_args_list))
            self.assertIn(check_updates.FILES[0], output.call_args_list[0].args)
            self.assertNotIn(check_updates.FILES[1], output.call_args_list[0].args)


class AIHotNewsTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(environ, {"RICHMAN_DATA_MODE": "live"}, clear=True))
        self.store = ResearchStore()
        self.addCleanup(self.store.close)

    def client(self):
        app = create_app(provider=DemoUsEquityProvider(), interpret=demo_brief, public_research_store=self.store,
                         news_vendors=NewsVendors(("aihot",), {}, None))
        app.state.research.now = lambda: NOW
        self.enterContext(patch("backend.research_radar.run_radar"))
        client = self.enterContext(TestClient(app))
        self.save(client, {"aihotEnabled": "1", "radarEnabled": "1", "aihotQueries": '{"XNAS:AAPL":" Apple "}'})
        return client

    def save(self, client, changes):
        revision = client.get(SETTINGS).raise_for_status().json()["revision"]
        client.put(SETTINGS, json={"revision": revision, "changes": changes}).raise_for_status()

    def test_news_uses_only_public_archive_and_live_settings(self):
        client = self.client()
        title, = parse_titles("eia", feed(rss("/news")), NOW)
        with self.store.connect() as db:
            _store(db, "eia", NOW, "ok", HOUR, Digest(headlines=[
                title, title, title.model_copy(update={"at": NOW - timedelta(days=8), "url": title.url+"-old"}),
                title.model_copy(update={"updatedOnly": True, "url": title.url+"-revision"}),
                title.model_copy(update={"url": "https://evil.test/news"}),
            ]))
        with patch("httpx.get", side_effect=AssertionError("unexpected download")):
            overview = client.get(f"{AAPL}/overview").raise_for_status().json()
            article, = overview["news"]
            self.assertEqual(article["url"], title.url)
            self.assertEqual(article["publisher"], FEEDS["eia"]["name"])
            self.assertEqual(overview["newsMeta"]["status"], "fresh")
            self.assertEqual(overview["newsMeta"]["through"], article["publishedAt"])
            self.assertTrue(article["id"].startswith("aihot:"))
            citation, = (e for e in overview["evidence"] if e["kind"] == "news")
            self.assertEqual(citation["newsId"], article["id"])
            brief = client.post(f"{AAPL}/brief", json={"snapshotId": overview["snapshotId"]}).raise_for_status().json()
            self.assertIn(citation["id"], {ref for row in brief["nextChecks"] for ref in row["evidenceIds"]})
            cloud, _, _ = cloud_evidence(Overview.model_validate(overview))
            self.assertNotIn("news", {row["kind"] for row in cloud})
            self.save(client, {"aihotQueries": '{"XNAS:AAPL":"no match"}'})
            self.assertEqual(client.get(f"{AAPL}/overview").json()["newsMeta"]["status"], "empty")
            self.save(client, {"aihotQueries": '{"XNAS:AAPL":"APPLE"}'})
            self.assertEqual(client.get(f"{AAPL}/overview").json()["snapshotId"], overview["snapshotId"])
            self.save(client, {"aihotEnabled": "0"})
            self.assertEqual(client.get(f"{AAPL}/overview").json()["news"], [])

    def test_empty_or_corrupt_cache_preserves_market_data(self):
        client = self.client()
        for document, status in [(None, "unavailable"), ("bad", "unavailable"), ("{}", "empty")]:
            with self.store.connect() as db:
                _store(db, "fed", NOW, "ok", HOUR, Digest())
                db.execute("UPDATE radar_source SET document=? WHERE source='fed'", (document,))
            result = client.get(f"{AAPL}/overview").raise_for_status().json()
            self.assertTrue(result["bars"])
            self.assertEqual(result["news"], [])
            self.assertEqual(result["newsMeta"]["status"], status)

    def test_worker_and_preview_skip_disabled_feeds_and_charge_only_enabled_downloads(self):
        client = self.client()
        engine = client.app.state.research
        requests = []

        def serve(request):
            requests.append(str(request.url))
            return httpx.Response(200, content=feed(rss("/news")))

        with patch("backend.research_radar_feeds.NAMES", {"eia": "EIA"}), patch("backend.research_radar.tick") as worker:
            self.save(client, {"aihotEnabled": "0"})
            _iteration(self.store, engine.now, engine.integrations.values)
            self.assertFalse(worker.call_args.kwargs["aihot_enabled"])
            self.assertIsNone(client.get("/api/v1/research/radar").json()["activity"]["nextSource"])
            tick(self.store, engine.now, transport=httpx.MockTransport(serve))
            self.assertEqual(requests, [])
            self.save(client, {"aihotEnabled": "1"})
            _iteration(self.store, engine.now, engine.integrations.values)
            self.assertTrue(worker.call_args.kwargs["aihot_enabled"])
            tick(self.store, lambda: NOW+HOUR, aihot_enabled=True, transport=httpx.MockTransport(serve))
        self.assertEqual(requests, [FEEDS["eia"]["url"]])
        with self.store.connect() as db:
            self.assertEqual(count(db, NOW, "data"), 1)
