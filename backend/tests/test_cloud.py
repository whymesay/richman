import json
from dataclasses import replace
from os import environ
from unittest import TestCase
from unittest.mock import patch

import httpx2
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.credentials import ApiCredential, CredentialStore
from backend.demo import DemoUsEquityProvider
from backend.models import News


INSTRUMENT_ID = "XNAS:AAPL"
PATH = f"/api/v1/instruments/{INSTRUMENT_ID}"


def completed_response(content: list[dict]) -> httpx2.Response:
    return httpx2.Response(200, json={
        "id": "resp_test", "object": "response", "created_at": 1, "status": "completed",
        "output": [{
            "id": "msg_test", "type": "message", "role": "assistant", "status": "completed", "content": content,
        }],
    })


class OpenAIBriefTest(TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(environ, {
            "OPENAI_MODEL": "gpt-4.1-mini-2025-04-14",
            "OPENAI_BASE_URL": "https://unapproved.invalid/v1",
        }))
        self.credentials = CredentialStore()
        self.credentials.set("openai", ApiCredential("sk-test-transport-only"))
        self.requests: list[httpx2.Request] = []
        self.respond = self.valid_response
        self.enterContext(patch(
            "backend.cloud.DefaultHttpx2Client",
            side_effect=lambda **kwargs: httpx2.Client(transport=httpx2.MockTransport(self.capture), **kwargs),
        ))

    def capture(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.respond(json.loads(request.content))

    def valid_response(self, payload: dict, reference: str | None = None) -> httpx2.Response:
        citations = [row["id"] for row in json.loads(payload["input"])["evidence"]]
        observations = [{"text": "样例事实", "evidenceIds": [ref]} for ref in citations]
        checks = [{"text": "核查原始证据", "evidenceIds": [reference if reference is not None else citations[-1]]}]
        return completed_response([{
            "type": "output_text", "annotations": [],
            "text": json.dumps({"observations": observations, "risks": [], "nextChecks": checks, "limitations": []}),
        }])

    def test_no_key_keeps_the_local_brief_without_outbound_requests(self) -> None:
        with TestClient(create_app(credentials=CredentialStore())) as client:
            snapshot = client.get(f"{PATH}/overview").json()["snapshotId"]
            response = client.post(f"{PATH}/brief", json={"snapshotId": snapshot})
        self.assertEqual(response.status_code, 200)
        self.assertIn("解读由本地样例规则生成。", response.json()["limitations"])
        self.assertEqual(self.requests, [])

    def test_responses_request_uses_synthetic_fields_and_returns_local_citations(self) -> None:
        with TestClient(create_app(credentials=self.credentials)) as client:
            overview = client.get(f"{PATH}/overview").json()
            conflict = client.post(f"{PATH}/brief", json={"snapshotId": "0" * 64})
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual(self.requests, [])
            response = client.post(f"{PATH}/brief", json={"snapshotId": overview["snapshotId"]})
        self.assertEqual(response.status_code, 200)

        request, = self.requests
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
        self.assertEqual(request.headers["Authorization"], "Bearer sk-test-transport-only")
        payload = json.loads(request.content)
        self.assertEqual(payload["model"], "gpt-4.1-mini-2025-04-14")
        self.assertIs(payload["store"], False)
        self.assertEqual(payload["tools"], [])
        self.assertNotIn("previous_response_id", payload)
        output_format = payload["text"]["format"]
        self.assertEqual(output_format["type"], "json_schema")
        self.assertIs(output_format["strict"], True)
        self.assertEqual(set(output_format["schema"]["required"]), {"observations", "risks", "nextChecks", "limitations"})

        evidence = json.loads(payload["input"])["evidence"]
        fields = {
            "bar": {"id", "kind", "sessionDate", "close"},
            "indicator": {"id", "kind", "sessionDate", "metric", "value"},
            "news": {"id", "kind", "publishedAt", "title"},
        }
        self.assertCountEqual(
            [row["metric"] for row in evidence if row["kind"] == "indicator"],
            ["dayChangePct", "sma20", "sma50", "volumeAvg20", "relativeVolume20", "rsi14", "atr14"],
        )
        for row in evidence:
            self.assertEqual(set(row), fields[row["kind"]])
        self.assertEqual(evidence[0]["sessionDate"], overview["bars"][-1]["sessionDate"])
        self.assertEqual(evidence[0]["close"], overview["bars"][-1]["close"])
        self.assertEqual(evidence[-1]["title"], overview["news"][-1]["title"])
        local_index = {row["id"]: row for row in overview["evidence"]}
        self.assertTrue(local_index.keys().isdisjoint(row["id"] for row in evidence))
        brief = response.json()
        targets = [local_index[item["evidenceIds"][0]] for item in brief["observations"]]
        self.assertEqual([target["kind"] for target in targets], [row["kind"] for row in evidence])
        self.assertEqual(targets[-1]["newsId"], overview["news"][-1]["id"])
        self.assertIn("云端解读基于自造样例。", brief["limitations"])

    def test_mixed_snapshot_only_sends_approved_evidence(self) -> None:
        data = DemoUsEquityProvider().snapshot(INSTRUMENT_ID)
        allowed = data.news[0]
        blocked = News(
            id="blocked-external", title="Unsupplied external headline", publisher=allowed.publisher,
            url="https://example.invalid/external", publishedAt=allowed.publishedAt,
        )
        mixed = replace(data, market_meta=data.market_meta.model_copy(update={"source": "unapproved-prices"}),
                        news=[allowed, blocked])
        with (
            patch.object(DemoUsEquityProvider, "snapshot", return_value=mixed),
            TestClient(create_app(credentials=self.credentials)) as client,
        ):
            overview = client.get(f"{PATH}/overview").json()
            self.assertEqual(len(overview["news"]), 2)
            body = {"snapshotId": overview["snapshotId"]}
            response = client.post(f"{PATH}/brief", json=body)
            self.assertEqual(response.status_code, 200)
            wire_row, = json.loads(json.loads(self.requests[0].content)["input"])["evidence"]
            self.assertEqual(wire_row["title"], allowed.title)
            self.assertEqual(set(wire_row), {"id", "kind", "publishedAt", "title"})
            limitations = response.json()["limitations"]
            self.assertTrue(any("unapproved-prices" in item for item in limitations))
            self.assertTrue(any("新闻来源" in item for item in limitations))

            blocked_id = next(row["id"] for row in overview["evidence"] if row.get("newsId") == blocked.id)
            for reference in (blocked_id, wire_row["id"], "invented"):
                with self.subTest(reference=reference):
                    self.respond = lambda payload: self.valid_response(payload, reference=reference)
                    rejected = client.post(f"{PATH}/brief", json=body)
                    self.assertEqual(rejected.status_code, 502)
                    self.assertEqual(rejected.json(), {"detail": "invalid_evidence"})

    def test_unapproved_sources_do_not_trigger_cloud_requests(self) -> None:
        data = DemoUsEquityProvider().snapshot(INSTRUMENT_ID)
        local_only = replace(
            data, market_meta=data.market_meta.model_copy(update={"source": "local-prices"}),
            news_meta=data.news_meta.model_copy(update={"source": "local-news"}),
        )
        with (
            patch.object(DemoUsEquityProvider, "snapshot", return_value=local_only),
            TestClient(create_app(credentials=self.credentials)) as client,
        ):
            overview = client.get(f"{PATH}/overview").json()
            response = client.post(f"{PATH}/brief", json={"snapshotId": overview["snapshotId"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["observations"], [])
        self.assertIn("当前快照没有获准用于云解读的证据。", response.json()["limitations"])
        self.assertEqual(self.requests, [])

    def test_cloud_failure_keeps_overview_available(self) -> None:
        with TestClient(create_app(credentials=self.credentials)) as client:
            overview = client.get(f"{PATH}/overview").json()
            body = {"snapshotId": overview["snapshotId"]}
            self.respond = lambda _: httpx2.Response(429, json={"error": {"message": "provider diagnostic"}})
            unavailable = client.post(f"{PATH}/brief", json=body)
            self.assertEqual(unavailable.status_code, 503)
            self.assertEqual(unavailable.json(), {"detail": "brief_unavailable"})
            self.assertEqual(len(self.requests), 1)

            self.respond = lambda _: completed_response([{"type": "refusal", "refusal": "provider diagnostic"}])
            malformed = client.post(f"{PATH}/brief", json=body)
            self.assertEqual(malformed.status_code, 502)
            self.assertEqual(malformed.json(), {"detail": "invalid_brief"})
            self.assertEqual(client.get(f"{PATH}/overview").json(), overview)
