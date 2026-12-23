import json
import os
import socket
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

import httpx2
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.credentials import ApiCredential, CredentialStore
from backend.crypto import CryptoMarketProvider
from backend.demo import DemoUsEquityProvider
from backend.models import News


INSTRUMENT = "XNAS:AAPL"
ROUTE = f"/api/v1/instruments/{INSTRUMENT}"
PROVIDER_URL = "https://api.openai.com/v1/responses"
FAKE_KEY = "sk-qa-loopback-only"
MODEL = "qa-synthetic-model"
SECTIONS = ("observations", "risks", "nextChecks")


@dataclass(frozen=True)
class Request:
    path: str
    authorization: str | None
    body: dict
    raw: str


class ResponsesServer(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), ResponsesHandler)
        self.requests = []
        self.replies = deque()

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.server_port}/v1"


class ResponsesHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
        request = Request(self.path, self.headers.get("Authorization"), json.loads(raw), raw)
        self.server.requests.append(request)
        if not self.server.replies:
            self.send_error(500, "测试端点收到了未预期的请求")
            return
        content = self.server.replies.popleft()(request.body)
        payload = json.dumps({
            "id": "resp_qa",
            "object": "response",
            "created_at": 1796126400,
            "status": "completed",
            "model": MODEL,
            "output": [{
                "id": "msg_qa",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": json.dumps(content, ensure_ascii=False), "annotations": []}],
            }],
        }, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, _format, *_args):
        pass


@contextmanager
def capture_responses():
    with ResponsesServer() as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def observe_network(endpoint):
    """测试请求通过 ASGI 进入应用，真实 TCP 只允许连捕获端点。"""
    attempts = []
    denied = []
    resolve = socket.getaddrinfo
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex

    def check(address):
        host, port = address[:2]
        target = (host, int(port))
        attempts.append(target)
        if target != endpoint:
            denied.append(target)
            raise OSError(f"验收禁止连接 {host}:{port}")

    def checked_resolve(host, port, *args, **kwargs):
        check((host, port))
        return resolve(host, port, *args, **kwargs)

    def checked_connection(original):
        def call(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                check(address)
            return original(sock, address)
        return call

    with (
        patch.object(socket, "getaddrinfo", checked_resolve),
        patch.object(socket.socket, "connect", checked_connection(connect)),
        patch.object(socket.socket, "connect_ex", checked_connection(connect_ex)),
    ):
        yield attempts, denied


@contextmanager
def cloud_environment(server, api_key=None):
    credentials = CredentialStore()
    if api_key is not None:
        credentials.set("openai", ApiCredential(api_key))

    def route_to_capture(request):
        # 保留 SDK 和真实 HTTP 传输，只在本次测试重写目的地址。
        if str(request.url) != PROVIDER_URL or request.method != "POST":
            raise AssertionError("预期 SDK 只请求官方 Responses API")
        request.url = httpx2.URL(f"{server.base_url}/responses")
        request.headers["Host"] = request.url.netloc.decode("ascii")

    def client_for_capture(**kwargs):
        return httpx2.Client(trust_env=False, event_hooks={"request": [route_to_capture]}, **kwargs)

    with (
        patch.dict(os.environ, {"OPENAI_MODEL": MODEL}, clear=True),
        patch("backend.cloud.DefaultHttpx2Client", side_effect=client_for_capture),
    ):
        yield credentials


def evidence_rows(body):
    return json.loads(body["input"])["evidence"]


def model_brief(body, reference=None):
    ids = [item["id"] for item in evidence_rows(body)]
    return {
        "observations": [{"text": f"测试端点观察 {index}", "evidenceIds": [alias]}
                         for index, alias in enumerate(ids, start=1)],
        "risks": [{"text": "测试端点风险", "evidenceIds": [ids[0]]}],
        "nextChecks": [{"text": "测试端点核查", "evidenceIds": [ids[-1] if reference is None else reference]}],
        "limitations": [],
    }


def news_projection(article):
    return {"kind": "news", "publishedAt": datetime.fromisoformat(article["publishedAt"]).isoformat(),
            "title": article["title"]}


def demo_projection(overview):
    bar = overview["bars"][-1]
    values = overview["indicators"][-1]
    news = {article["id"]: article for article in overview["news"]}
    expected = []
    for evidence in overview["evidence"]:
        if evidence["kind"] == "bar" and evidence["sessionDate"] == bar["sessionDate"]:
            expected.append(({"kind": "bar", "sessionDate": bar["sessionDate"], "close": bar["close"]}, evidence["id"]))
        elif evidence["kind"] == "indicator":
            metric = evidence["metric"]
            expected.append(({"kind": "indicator", "sessionDate": values["sessionDate"],
                              "metric": metric, "value": values[metric]}, evidence["id"]))
        elif evidence["kind"] == "news":
            expected.append((news_projection(news[evidence["newsId"]]), evidence["id"]))
    return expected


class CloudAcceptanceTest(TestCase):
    def overview(self, client):
        response = client.get(f"{ROUTE}/overview")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def brief(self, client, overview):
        return client.post(f"{ROUTE}/brief", json={"snapshotId": overview["snapshotId"]})

    def assert_outbound(self, request, expected):
        self.assertEqual(request.path, "/v1/responses")
        self.assertEqual(request.authorization, f"Bearer {FAKE_KEY}")
        self.assertNotIn(FAKE_KEY, request.raw)
        self.assertEqual(request.body["model"], MODEL)
        self.assertIs(request.body["store"], False)
        self.assertEqual(request.body["tools"], [])
        self.assertNotIn("max_output_tokens", request.body)
        self.assertNotIn("previous_response_id", request.body)
        output_format = request.body["text"]["format"]
        self.assertEqual(output_format["type"], "json_schema")
        self.assertIs(output_format["strict"], True)
        self.assertEqual(set(output_format["schema"]["required"]), {*SECTIONS, "limitations"})
        self.assertEqual(set(json.loads(request.body["input"])), {"evidence"})
        rows = evidence_rows(request.body)
        aliases = [row["id"] for row in rows]
        self.assertEqual(len(set(aliases)), len(rows))
        approved = [{key: value for key, value in row.items() if key != "id"} for row in rows]
        self.assertCountEqual(approved, [row for row, _ in expected])
        targets = [next(local_id for row, local_id in expected if row == actual) for actual in approved]
        return aliases, targets

    def assert_resolved_brief(self, response, overview, targets):
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["snapshotId"], overview["snapshotId"])
        self.assertEqual([item["evidenceIds"] for item in result["observations"]], [[target] for target in targets])
        self.assertEqual([item["evidenceIds"] for item in result["risks"]], [[targets[0]]])
        self.assertEqual([item["evidenceIds"] for item in result["nextChecks"]], [[targets[-1]]])
        self.assertIn("云端解读基于自造样例。", result["limitations"])

    def test_no_key_has_zero_attempts(self):
        with capture_responses() as server:
            for api_key in (None, "  "):
                with self.subTest(api_key=api_key), cloud_environment(server, api_key) as credentials:
                    with (
                        observe_network(server.server_address) as (attempts, denied),
                        TestClient(create_app(credentials=credentials)) as client,
                    ):
                        overview = self.overview(client)
                        brief = self.brief(client, overview)
                        self.assertEqual(brief.status_code, 200, brief.text)
                        self.assertIn("解读由本地样例规则生成。", brief.json()["limitations"])
                        self.assertEqual(self.overview(client)["snapshotId"], overview["snapshotId"])
                    self.assertEqual(server.requests, [])
                    self.assertEqual(attempts, [])
                    self.assertEqual(denied, [])

    def test_key_requires_structured_output_and_resolves_citations(self):
        with capture_responses() as server, cloud_environment(server, FAKE_KEY) as credentials:
            with (
                observe_network(server.server_address) as (attempts, denied),
                TestClient(create_app(credentials=credentials)) as client,
            ):
                overview = self.overview(client)
                expected = demo_projection(overview)

                server.replies.append(model_brief)
                brief = self.brief(client, overview)
                self.assertEqual(len(server.requests), 1, brief.text)
                aliases, targets = self.assert_outbound(server.requests[0], expected)
                local_ids = {evidence["id"] for evidence in overview["evidence"]}
                self.assertTrue(local_ids.isdisjoint(aliases))
                self.assert_resolved_brief(brief, overview, targets)

                def malformed(body):
                    content = model_brief(body)
                    del content["limitations"]
                    return content

                server.replies.append(malformed)
                bad = self.brief(client, overview)
                self.assertEqual(bad.status_code, 502, bad.text)
                self.assertEqual(bad.json(), {"detail": "invalid_brief"})
                self.assertEqual(len(server.requests), 2)
            self.assertTrue(attempts)
            self.assertEqual(denied, [])

    def test_mixed_snapshot_sends_only_allowed_fields_and_ids(self):
        data = DemoUsEquityProvider().snapshot(INSTRUMENT)
        allowed = data.news[0]
        blocked = News(id="qa-local-only", title="QA-LOCAL-HEADLINE", publisher=allowed.publisher,
                       url="https://qa-only.example/QA-LOCAL-URL", publishedAt=allowed.publishedAt,
                       providerSentiment="negative")
        bar = data.bars[-1].model_copy(update={"close": 732418.56, "high": 732419.56, "volume": 987661234.0})
        mixed = replace(data, bars=[*data.bars[:-1], bar], news=[allowed, blocked],
                        market_meta=data.market_meta.model_copy(update={"source": "qa-local-market"}))

        with capture_responses() as server, cloud_environment(server, FAKE_KEY) as credentials:
            with (
                observe_network(server.server_address) as (attempts, denied),
                patch.object(DemoUsEquityProvider, "snapshot", return_value=mixed),
                TestClient(create_app(credentials=credentials)) as client,
            ):
                overview = self.overview(client)
                self.assertEqual(overview["bars"][-1]["close"], 732418.56)
                public_news = {article["id"]: article for article in overview["news"]}
                self.assertEqual(public_news[blocked.id]["title"], blocked.title)
                self.assertEqual(public_news[allowed.id]["providerSentiment"], "neutral")
                local_news_ids = {entry["newsId"]: entry["id"] for entry in overview["evidence"] if entry["kind"] == "news"}
                expected = [(news_projection(public_news[allowed.id]), local_news_ids[allowed.id])]

                server.replies.append(model_brief)
                brief = self.brief(client, overview)
                self.assertEqual(len(server.requests), 1, brief.text)
                first_aliases, targets = self.assert_outbound(server.requests[0], expected)
                self.assert_resolved_brief(brief, overview, targets)
                self.assertTrue(any("qa-local-market" in item for item in brief.json()["limitations"]))
                self.assertTrue(any("新闻来源" in item for item in brief.json()["limitations"]))

                for blocked_reference in (local_news_ids[blocked.id], first_aliases[0]):
                    with self.subTest(reference=blocked_reference):
                        server.replies.append(lambda body, ref=blocked_reference: model_brief(body, reference=ref))
                        rejected = self.brief(client, overview)
                        self.assertEqual(rejected.status_code, 502, rejected.text)
                        self.assertEqual(rejected.json(), {"detail": "invalid_evidence"})
                        aliases, _ = self.assert_outbound(server.requests[-1], expected)
                        self.assertNotIn(blocked_reference, aliases)

                self.assertEqual(len(server.requests), 3)
                for request in server.requests:
                    for marker in (blocked.title, "QA-LOCAL-URL", "732418.56", "987661234", "providerSentiment",
                                   "qa-local-market", allowed.url, local_news_ids[blocked.id], local_news_ids[allowed.id],
                                   overview["snapshotId"]):
                        self.assertNotIn(marker, request.raw)
            self.assertTrue(attempts)
            self.assertEqual(denied, [])

    def test_demo_crypto_indicators_resolve_to_the_displayed_snapshot(self):
        route = "/api/v1/instruments/CRYPTO:BTC-USD"
        with capture_responses() as server, cloud_environment(server, FAKE_KEY) as credentials:
            with (
                observe_network(server.server_address) as (attempts, denied),
                TestClient(create_app(credentials=credentials, crypto_provider=CryptoMarketProvider())) as client,
            ):
                overview = client.get(f"{route}/overview").raise_for_status().json()
                expected = demo_projection(overview)
                self.assertTrue({"relativeVolume20", "rsi14", "atr14"} <= {row.get("metric") for row, _ in expected})
                server.replies.append(model_brief)
                brief = client.post(f"{route}/brief", json={"snapshotId": overview["snapshotId"]})
                self.assertEqual(len(server.requests), 1, brief.text)
                aliases, targets = self.assert_outbound(server.requests[0], expected)
                self.assertTrue(set(aliases).isdisjoint(targets))
                self.assert_resolved_brief(brief, overview, targets)
            self.assertTrue(attempts)
            self.assertEqual(denied, [])
