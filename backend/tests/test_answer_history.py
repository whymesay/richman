from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
PATH = f"{ROOT}/workspace"


class AnswerHistoryTest(TestCase):
    def test_search_pagination_favorites_and_reopen_original_evidence(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_POLYMARKET_MODE": "demo"}, clear=True))
        db = Path(self.enterContext(TemporaryDirectory())) / "archive.db"

        def open_app():
            app = create_app(research_store=ResearchStore(db))
            app.state.research.now = lambda: datetime(2026, 12, 2, 16, tzinfo=UTC)
            return TestClient(app)

        with open_app() as client:
            self.assertEqual(client.get(PATH).json(), {"items": [], "hasMore": False})
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            original = client.post(PATH, json={"question": "QQQ 收盘价专用检索词"}).raise_for_status().json()
            self.assertTrue(original["evidence"])
            latest = client.post(PATH, json={"question": "有哪些反证？"}).raise_for_status().json()
            page = client.get(PATH, params={"limit": 1}).raise_for_status().json()
            self.assertTrue(page["hasMore"])
            self.assertEqual(page["items"][0]["id"], latest["id"])
            self.assertNotIn("evidence", page["items"][0])
            self.assertEqual(client.get(PATH, params={"offset": 1}).json()["items"][0]["id"], original["id"])
            self.assertEqual(client.get(PATH, params={"q": "qqq 收盘价专用"}).json()["items"][0]["id"], original["id"])
            self.assertIn(original["id"], [row["id"] for row in client.get(
                PATH, params={"q": original["reading"]["headline"]}).json()["items"]])
            self.assertEqual(client.get(PATH, params={"q": "evidenceIds"}).json()["items"], [])
            self.assertEqual(client.get(PATH, params={"q": "%'_"}).json()["items"], [])
            url = f"{PATH}/{original['id']}"
            for _ in range(2):
                client.put(f"{url}/favorite", json={"favorite": True}).raise_for_status()
            self.assertEqual(client.put(f"{PATH}/bad/favorite", json={"favorite": True}).status_code, 404)
        with open_app() as client:
            client.post(f"{ROOT}/run", json={"period": "weekly"}).raise_for_status()
            favorites = client.get(f"{PATH}?favorites=true").json()["items"]
            self.assertEqual([(row["id"], row["favorite"]) for row in favorites], [(original["id"], True)])
            self.assertEqual(client.get(url).json(), original)
            client.put(f"{url}/favorite", json={"favorite": False}).raise_for_status()
            self.assertEqual(client.get(f"{PATH}?favorites=true").json()["items"], [])
            self.assertEqual(client.get(url).json(), original)
