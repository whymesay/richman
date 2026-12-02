from datetime import UTC, datetime, timedelta
from os import environ
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.cloud import cloud_evidence
from backend.demo import demo_brief
from backend.models import Overview


AIHOT_URL = "http://127.0.0.1:3000"
ITEMS_REQUEST = httpx.Request("GET", f"{AIHOT_URL}/api/v1/items")
CONFIG = {"RICHMAN_AIHOT_URL": f"{AIHOT_URL}/", "RICHMAN_AIHOT_QUERIES": '{"XNAS:AAPL":" Apple Inc "}'}
AAPL = "/api/v1/instruments/XNAS%3AAAPL"


class AIHotNewsTest(TestCase):
    def test_configured_instrument_reads_and_cites_aihot_news(self) -> None:
        published = (datetime.now(UTC) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        article = {
            "id": "apple-1", "title": "Apple 发布财报", "source": {"name": "样例信源"},
            "links": {"original": "https://example.com/apple", "aihot": f"{AIHOT_URL}/item/apple-1"},
            "publishedAt": published,
        }
        response = httpx.Response(200, request=ITEMS_REQUEST, json={"schemaVersion": 1, "items": [
            dict(article, id="demo-url", links={"original": "/api/v1/demo/news/aapl-outlook"}),
            dict(article, id="missing-date", publishedAt=None),
            article,
            dict(article, id="duplicate-url", publishedAt=(datetime.now(UTC) - timedelta(hours=2)).isoformat()),
        ]})
        with (
            patch.dict(environ, CONFIG),
            patch("backend.aihot.httpx.get", return_value=response) as fetch,
            TestClient(create_app(interpret=demo_brief)) as client,
        ):
            ibm = client.get("/api/v1/instruments/XNYS%3AIBM/overview").json()
            self.assertEqual(ibm["newsMeta"]["source"], "demo")
            fetch.assert_not_called()

            result = client.get(f"{AAPL}/overview")
            self.assertEqual(result.status_code, 200)
            overview = result.json()
            self.assertEqual(overview["marketMeta"]["source"], "demo")
            self.assertEqual(overview["news"], [{
                "id": "aihot:apple-1", "title": article["title"], "publisher": "样例信源",
                "url": article["links"]["original"], "publishedAt": published, "providerSentiment": None,
            }])
            self.assertEqual(overview["newsMeta"]["source"], "aihot")
            self.assertEqual(overview["newsMeta"]["status"], "fresh")
            self.assertEqual(overview["newsMeta"]["through"], published)
            self.assertEqual(fetch.call_args.kwargs["params"]["q"], "Apple Inc")

            citation, = (row for row in overview["evidence"] if row["kind"] == "news")
            self.assertEqual(citation["newsId"], "aihot:apple-1")
            brief = client.post(f"{AAPL}/brief", json={"snapshotId": overview["snapshotId"]})
            self.assertEqual(brief.status_code, 200)
            self.assertIn(citation["id"], {id_ for row in brief.json()["nextChecks"] for id_ in row["evidenceIds"]})
            cloud_rows, _, _ = cloud_evidence(Overview.model_validate(overview))
            self.assertIn("bar", {row["kind"] for row in cloud_rows})
            self.assertNotIn("news", {row["kind"] for row in cloud_rows})

    def test_empty_and_unavailable_aihot_keep_market_data(self) -> None:
        with (
            patch.dict(environ, CONFIG),
            patch("backend.aihot.httpx.get") as fetch,
            TestClient(create_app(interpret=demo_brief)) as client,
        ):
            for name, response, status in (
                ("empty", httpx.Response(200, request=ITEMS_REQUEST, json={"schemaVersion": 1, "items": []}), "empty"),
                ("invalid payload", httpx.Response(200, request=ITEMS_REQUEST, json={"items": {}}), "unavailable"),
                ("unavailable", httpx.Response(503, request=ITEMS_REQUEST), "unavailable"),
                ("timeout", httpx.ReadTimeout("timeout"), "unavailable"),
            ):
                with self.subTest(name=name):
                    fetch.side_effect = [response]
                    result = client.get(f"{AAPL}/overview")
                    self.assertEqual(result.status_code, 200)
                    overview = result.json()
                    self.assertTrue(overview["bars"])
                    self.assertEqual(overview["news"], [])
                    self.assertEqual(overview["newsMeta"]["source"], "aihot")
                    self.assertEqual(overview["newsMeta"]["status"], status)
                    self.assertIsNone(overview["newsMeta"]["through"])
                    self.assertEqual(overview["newsMeta"]["fetchedAt"] is None, status == "unavailable")
