from os import environ, name
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app_from_env


SETTINGS = "/api/v1/research/settings"
CREDENTIALS = f"{SETTINGS}/credentials"


class CredentialsTest(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.env = self.enterContext(patch.dict(environ, {
            "RICHMAN_RESEARCH_AUTO": "0",
            "RICHMAN_RESEARCH_DB": str(self.folder / "research.sqlite3"),
            "RICHMAN_MASSIVE_CACHE": str(self.folder / "massive.sqlite3"),
            "RICHMAN_POLYMARKET_MODE": "demo",
        }, clear=True))

    def client(self):
        return TestClient(create_app_from_env())

    def test_settings_persist_credentials_and_only_return_provider_ids(self):
        providers = ("alpha_vantage", "alpaca", "finnhub", "fred", "gdelt_cloud", "local_model", "massive", "openai", "skewtape")
        with self.client() as client:
            self.assertEqual(client.get(SETTINGS).json()["credentials"], [])
            for provider in providers:
                payload = {"key": f"private-fixture-{provider}"}
                if provider == "alpaca":
                    payload["secret"] = "private-fixture-alpaca-secret"
                response = client.put(f"{CREDENTIALS}/{provider}", json=payload)
                self.assertEqual((response.status_code, response.content), (204, b""))
        with self.client() as restarted:
            settings = restarted.get(SETTINGS).raise_for_status()
            self.assertCountEqual(settings.json()["credentials"], providers)
            self.assertNotIn("private-fixture-", settings.text)
            for provider in providers:
                response = restarted.delete(f"{CREDENTIALS}/{provider}")
                self.assertEqual((response.status_code, response.content), (204, b""))
        with self.client() as restarted:
            self.assertEqual(restarted.get(SETTINGS).json()["credentials"], [])
        if name == "posix":
            self.assertEqual(S_IMODE((self.folder / "research.sqlite3.credentials").stat().st_mode), 0o600)

    def test_invalid_provider_and_payload_errors_do_not_echo_keys(self):
        with self.client() as client:
            for provider, payload in (
                ("unknown", {"key": "private-fixture"}),
                ("openai", {"key": {"invalid": "private-fixture"}}),
                ("openai", {"key": "private-fixture", "extra": "private-fixture"}),
                ("openai", {"key": "private\nfixture"}),
                ("alpaca", {"key": "private-fixture"}),
            ):
                with self.subTest(provider=provider, fields=list(payload)):
                    response = client.put(f"{CREDENTIALS}/{provider}", json=payload)
                    self.assertEqual((response.status_code, response.json()), (422, {"detail": "invalid_credentials"}))
            self.assertEqual(client.get(SETTINGS).json()["credentials"], [])

    def test_legacy_environment_keys_do_not_configure_providers(self):
        self.env.update({key: "old-test-key" for key in (
            "APCA_API_KEY_ID", "APCA_API_SECRET_KEY", "MASSIVE_API_KEY", "ALPHA_VANTAGE_API_KEY",
            "FRED_API_KEY", "GDELT_CLOUD_API_KEY", "SKEWTAPE_API_KEY", "OPENAI_API_KEY", "RICHMAN_LOCAL_MODEL_API_KEY",
        )})
        self.env.update(RICHMAN_EQUITY_VENDORS="alpaca,alpha_vantage,massive", RICHMAN_MACRO_VENDORS="fred,gdelt_cloud",
                        RICHMAN_PREDICTION_VENDORS="skewtape")
        with self.client() as client:
            settings = client.get(SETTINGS).raise_for_status().json()
            self.assertEqual(settings["credentials"], [])
            self.assertEqual(settings["configured"], [])

    def test_fred_requests_use_the_saved_replacement_and_stop_after_clear(self):
        requests = []

        def fetch(request):
            requests.append(request.url.params["api_key"])
            return httpx.Response(200, json={"observations": [
                {"date": "2024-01-01", "value": "4.2", "realtime_start": "2024-02-01", "realtime_end": "9999-12-31"},
            ]})

        source_client = httpx.Client
        with (
            self.client() as client,
            self.assertLogs("httpx", level="INFO") as logs,
            patch("backend.research_sources.httpx.Client", side_effect=lambda **options: source_client(
                transport=httpx.MockTransport(fetch), **options,
            )),
        ):
            key_path = f"{CREDENTIALS}/fred"
            series_path = "/api/v1/research/macro/UNRATE?asOf=2024-02-29"
            for key in ("fred-first-fixture", "fred-replacement-fixture"):
                client.put(key_path, json={"key": key}).raise_for_status()
                observations = client.get(series_path).raise_for_status().json()["observations"]
                self.assertEqual([item["value"] for item in observations], [4.2])
            client.delete(key_path).raise_for_status()
            self.assertEqual(client.get(series_path).raise_for_status().json()["observations"], [])
        self.assertEqual(requests, ["fred-first-fixture", "fred-replacement-fixture"])
        log_output = "\n".join(logs.output)
        self.assertIn("stlouisfed.org/fred/series/observations", log_output)
        self.assertNotIn("api_key=", log_output)
