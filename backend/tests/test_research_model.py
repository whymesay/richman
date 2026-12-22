import json
import socket
from collections import deque
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.research_model import LocalResearchModel
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
PROBE = f"{ROOT}/settings/model-test"
CREDENTIALS = f"{ROOT}/settings/credentials"
MODEL = "fixture-chat"
MODEL_URL = "RICHMAN_LOCAL_MODEL_URL"
MODEL_HOSTS = "RICHMAN_LOCAL_MODEL_TRUSTED_HOSTS"
MODEL_TIMEOUT = "RICHMAN_LOCAL_MODEL_TIMEOUT_SECONDS"
MODEL_TOKENS = "RICHMAN_LOCAL_MODEL_MAX_TOKENS"


def completion(content):
    return json.dumps({"choices": [{"message": {"content": content}}]}).encode()


def observation(ref="E1", *, section="summary"):
    reading = {"headline": "替身模型行情核对", "summary": [], "risks": [], "nextChecks": []}
    if ref:
        reading[section] = [{"text": "引用样例观测。", "evidenceIds": [ref]}]
    return 200, completion(json.dumps({"reading": reading}))


class ModelHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.requests.append((self.path, self.headers.get("Authorization"), json.loads(raw)))
        status, body = self.server.replies.popleft()
        if isinstance(body, Event):
            body.wait(3)
            return
        if body is None:
            return
        self.send_response(status)
        if status == 307:
            self.send_header("Location", "/unexpected-redirect")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        pass


@contextmanager
def model_server(*replies):
    with ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as server:
        server.replies = deque(replies)
        server.requests = []
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class ResearchModelTest(TestCase):
    def setUp(self):
        self.env = self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.database = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"

    def client(self):
        return TestClient(create_app(research_store=ResearchStore(self.database)))

    def configure(self, server):
        self.env.update({MODEL_URL: f"http://127.0.0.1:{server.server_port}/v1", "RICHMAN_LOCAL_MODEL": MODEL})

    def test_trusted_docker_alias_probes_and_persists_the_actual_outcome_of_each_report(self):
        with model_server(observation(), observation(), observation("E404")) as server:
            self.configure(server)
            self.env.update({MODEL_URL: f"http://ollama:{server.server_port}/gateway/v1/", MODEL_HOSTS: "ollama",
                             MODEL_TOKENS: "512"})
            resolve = socket.getaddrinfo

            def resolve_docker_alias(host, *args, **kwargs):
                return resolve("127.0.0.1" if host in {"ollama", b"ollama"} else host, *args, **kwargs)

            with patch("socket.getaddrinfo", side_effect=resolve_docker_alias), self.client() as client:
                client.put(f"{CREDENTIALS}/local_model", json={"key": "model-fixture-key"}).raise_for_status()
                settings = client.get(f"{ROOT}/settings").raise_for_status().json()
                self.assertEqual(settings["localModel"], MODEL)
                self.assertEqual(client.post(PROBE).raise_for_status().json(), {"status": "ok", "model": MODEL, "httpStatus": None})
                self.assertIsNone(client.get(f"{ROOT}/overview").raise_for_status().json())

                success = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                self.assertEqual((success["method"], success["model"], success["modelDiagnostic"]["status"]), ("local_model", MODEL, "ok"))
                cited, = success["reading"]["summary"][0]["evidenceIds"]
                self.assertIn(cited, {item["id"] for item in success["evidence"]})
                self.assertEqual(success["reading"]["headline"], "替身模型行情核对")
                fallback = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                overview = client.get(f"{ROOT}/overview").raise_for_status().json()
                self.assertEqual((overview["id"], overview["method"], overview["model"]), (fallback["id"], "rules", None))
                self.assertEqual(overview["modelDiagnostic"], {"status": "invalid_citations", "model": MODEL, "httpStatus": None})
                self.assertNotEqual(overview["reading"]["headline"], success["reading"]["headline"])

            with self.client() as restarted:
                summaries = restarted.get(f"{ROOT}/history?limit=2").raise_for_status().json()
                self.assertEqual({entry["id"]: entry["modelDiagnostic"] for entry in summaries},
                                 {item["id"]: item["modelDiagnostic"] for item in (success, fallback)})
                self.assertNotIn("model-fixture-key", json.dumps(summaries))
                for report in (success, fallback):
                    archived = restarted.get(f"{ROOT}/history/{report['id']}").raise_for_status().json()
                    self.assertEqual(archived, report)

            self.assertEqual(len(server.requests), 3)
            for path, authorization, body in server.requests:
                self.assertEqual((path, authorization, body["model"], body["max_tokens"]),
                                 ("/gateway/v1/chat/completions", "Bearer model-fixture-key", MODEL, 512))
            sample, = json.loads(server.requests[0][2]["messages"][1]["content"])["evidence"]
            self.assertEqual((sample["ref"], sample["source"], sample["value"]), ("E1", "demo", 100))

    def test_probe_and_report_share_citation_validation(self):
        invalid = observation(None)
        valid = observation(section="risks")
        with model_server(invalid, invalid, valid, valid) as server:
            self.configure(server)
            with self.client() as client:
                settings_result = client.post(PROBE).raise_for_status().json()
                self.assertEqual(settings_result, {"status": "invalid_citations", "model": MODEL, "httpStatus": None})
                fallback = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                self.assertEqual((fallback["method"], fallback["model"], fallback["modelDiagnostic"]), ("rules", None, settings_result))
                self.assertNotEqual(fallback["reading"]["headline"], "替身模型行情核对")
                overview = client.get(f"{ROOT}/overview").raise_for_status().json()
                self.assertEqual((overview["id"], overview["method"], overview["modelDiagnostic"]),
                                 (fallback["id"], "rules", settings_result))

                settings_result = client.post(PROBE).raise_for_status().json()
                self.assertEqual(settings_result, {"status": "ok", "model": MODEL, "httpStatus": None})
                success = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                self.assertEqual((success["method"], success["model"], success["modelDiagnostic"]), ("local_model", MODEL, settings_result))
                self.assertEqual(success["reading"]["headline"], "替身模型行情核对")
                cited, = success["reading"]["risks"][0]["evidenceIds"]
                self.assertIn(cited, {item["id"] for item in success["evidence"]})

            self.env["RICHMAN_LOCAL_MODEL"] = "changed-model"
            with self.client() as restarted:
                for report in (fallback, success):
                    archive = restarted.get(f"{ROOT}/history/{report['id']}").raise_for_status().json()
                    self.assertEqual(archive, report)
            self.assertEqual(len(server.requests), 4)

    def test_openai_key_alone_keeps_rules_and_does_not_authenticate_research_requests(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected network request")), self.client() as client:
            client.put(f"{CREDENTIALS}/openai", json={"key": "sk-offline-cloud-only"}).raise_for_status()
            report = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
            self.assertEqual((report["method"], report["model"], report["modelDiagnostic"]["status"]), ("rules", None, "not_configured"))
            self.assertEqual(client.post(PROBE).raise_for_status().json()["status"], "not_configured")

        with model_server(observation()) as server:
            self.configure(server)
            with self.client() as client:
                report = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                self.assertEqual((report["method"], report["model"]), ("local_model", MODEL))
            request, = server.requests
            self.assertIsNone(request[1])

    def test_probe_uses_replacement_key_and_omits_authorization_after_clear(self):
        with model_server(observation(), observation(), observation()) as server:
            self.configure(server)
            with self.client() as client:
                path = f"{CREDENTIALS}/local_model"
                for value in ("first-key", "replacement-key"):
                    client.put(path, json={"key": value}).raise_for_status()
                    self.assertEqual(client.post(PROBE).raise_for_status().json()["status"], "ok")
                client.delete(path).raise_for_status()
                self.assertEqual(client.post(PROBE).raise_for_status().json()["status"], "ok")
        self.assertEqual([request[1] for request in server.requests], ["Bearer first-key", "Bearer replacement-key", None])

    def test_http_errors_json_shape_and_citation_failures_are_distinct(self):
        cases = [
            ((401, b"private upstream auth detail"), "http_error", 401), ((307, b""), "http_error", 307),
            ((200, b"{"), "invalid_json", None), ((200, completion("{")), "invalid_json", None),
            ((200, b'{"choices":[]}'), "invalid_output", None), ((200, completion("{}")), "invalid_output", None),
            (observation("E404"), "invalid_citations", None), (observation(None), "invalid_citations", None),
        ]
        with model_server(*(reply for reply, _, _ in cases)) as server:
            self.configure(server)
            with self.client() as client:
                for _, status, http_status in cases:
                    with self.subTest(status=status, http_status=http_status):
                        self.assertEqual(client.post(PROBE).raise_for_status().json(),
                                         {"status": status, "model": MODEL, "httpStatus": http_status})
            self.assertEqual([path for path, _, _ in server.requests], ["/v1/chat/completions"] * len(cases))

    def test_timeout_and_connection_failure_fall_back_to_rules(self):
        release = Event()
        with model_server((200, release), (200, release)) as server:
            self.configure(server)
            self.env[MODEL_TIMEOUT] = "0.5"
            try:
                with self.client() as client:
                    self.assertEqual(client.post(PROBE).raise_for_status().json()["status"], "timeout")
                    report = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                    self.assertEqual((report["method"], report["modelDiagnostic"]["status"]), ("rules", "timeout"))
                    entry, = client.get(f"{ROOT}/history?limit=1").raise_for_status().json()
                    self.assertEqual(entry["modelDiagnostic"], report["modelDiagnostic"])
            finally:
                release.set()
            self.assertEqual(len(server.requests), 2)
        with model_server((200, None), (200, None)) as server:
            self.configure(server)
            self.env.pop(MODEL_TIMEOUT)
            with self.client() as client:
                self.assertEqual(client.post(PROBE).raise_for_status().json()["status"], "connection_failed")
                report = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                self.assertEqual((report["method"], report["modelDiagnostic"]["status"]), ("rules", "connection_failed"))

    def test_trusted_lan_and_gateway_hosts_and_invalid_settings(self):
        self.env["RICHMAN_LOCAL_MODEL"] = MODEL
        for url, host in [("http://10.10.10.20:11434/v1", "10.10.10.20"), ("https://models.internal/llm/v1", "models.internal")]:
            with self.subTest(url=url), patch.dict("os.environ", {MODEL_URL: url, MODEL_HOSTS: f"other-{host}"}):
                self.assertEqual(LocalResearchModel.from_settings(config=self.env), (None, MODEL_URL))
                self.env[MODEL_HOSTS] = f"unused, {host.upper()}"
                config, error = LocalResearchModel.from_settings(config=self.env)
                self.assertIsNone(error)
                self.assertEqual(str(config.url), f"{url}/chat/completions")

        for field, url_or_value in [(MODEL_URL, "http://user:secret@localhost/v1"), (MODEL_URL, "http://localhost:70000/v1"),
                                    (MODEL_URL, "https://localhost/v1?token=secret"), (MODEL_TIMEOUT, "inf"),
                                    (MODEL_TIMEOUT, "0"), (MODEL_TOKENS, "1.5"), (MODEL_TOKENS, "0")]:
            with self.subTest(field=field), patch.dict("os.environ", {MODEL_URL: "http://localhost/v1", field: url_or_value}):
                self.assertEqual(LocalResearchModel.from_settings(config=self.env), (None, field))

        with patch.dict("os.environ", {MODEL_URL: "http://localhost/v1"}):
            self.assertEqual(LocalResearchModel.from_settings(config=self.env, api_key="bad\nkey"), (None, "invalid_credentials"))

        self.env[MODEL_URL] = "http://ollama:11434/v1"
        with self.client() as client:
            settings = client.get(f"{ROOT}/settings").raise_for_status().json()
            self.assertEqual((settings["localModel"], settings["modelConfigError"]), (None, MODEL_URL))
            self.assertEqual(client.post(PROBE).raise_for_status().json()["status"], "invalid_config")
            report = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
            self.assertEqual((report["method"], report["modelDiagnostic"]["status"]), ("rules", "invalid_config"))
