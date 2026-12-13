from datetime import UTC, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.research_sources import _series


class MacroCutoffTest(TestCase):
    def test_page_and_api_agree_before_and_after_chicago_midnight(self):
        with patch.dict("os.environ", {"RICHMAN_POLYMARKET_MODE": "demo"}, clear=True):
            app = create_app()
            engine = app.state.research
            with TestClient(app) as client, patch.object(type(engine.sources), "macro_at", return_value=_series("DGS2", [])):
                for month, midnight in ((7, 5), (12, 6)):
                    boundary = datetime(2026, month, 13, midnight, tzinfo=UTC)
                    for offset, limit in ((-1, 11), (0, 12)):
                        with self.subTest(month=month, offset=offset):
                            engine.now = lambda: boundary + timedelta(seconds=offset)
                            path = "/api/v1/research/macro"
                            latest = client.get(path).raise_for_status().json()["latestVintageDate"]
                            self.assertEqual(latest, f"2026-{month:02}-{limit}")
                            client.get(f"{path}/DGS2", params={"asOf": latest}).raise_for_status()
                            rejected = client.get(f"{path}/DGS2", params={"asOf": f"2026-{month:02}-{limit + 1}"})
                            self.assertEqual((rejected.status_code, rejected.json()["detail"]), (422, "vintage_date_not_complete"))
