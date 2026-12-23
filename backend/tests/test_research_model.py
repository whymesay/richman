import asyncio
import json
import socket
from collections import deque
from contextlib import contextmanager
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.research_analysis import price_marks
from backend.research_model import LocalResearchModel, ModelReadError, UNVERIFIED_HEADLINE
from backend.research_models import CalculationTrace, Claim, EvidenceItem, NumericFact, ToolFinding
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
        self.server.encoding = self.headers.get("Accept-Encoding")
        self.server.requests.append((self.path, self.headers.get("Authorization"), json.loads(raw)))
        status, body, *headers = self.server.replies.popleft()
        if isinstance(body, Event):
            body.wait(3)
            return
        if body is None:
            return
        self.send_response(status)
        for header in headers:
            for name, value in header.items():
                self.send_header(name, value)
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

    def test_report_repairs_one_misshaped_section_without_reflecting_untrusted_output(self):
        invalid = {"reading": {"headline": "untrusted-marker", "summary": [], "nextChecks": [],
                               "risks": [{"text": "超出上限", "evidenceIds": ["E1"]}] * 6}}
        with model_server((200, completion(json.dumps(invalid))), observation()) as server:
            self.configure(server)
            with self.client() as client:
                response = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                self.assertEqual(response["method"], "local_model")
                self.assertTrue(any("首份回复" in item for item in response["limitations"]))
            first, second = [json.loads(body["messages"][1]["content"]) for _, _, body in server.requests]
            self.assertIn("reading.risks", second.pop("formatCorrection"))
            self.assertEqual(first, second)
            self.assertNotIn("untrusted-marker", str(server.requests))
            self.assertTrue(all("max_tokens" not in body for _, _, body in server.requests))

    def test_report_shape_repair_respects_disabled_model_and_stops_after_one_correction(self):
        evidence = [EvidenceItem(id="x", kind="price", title="测试", source="demo")]
        with model_server(*[(200, completion("{}"))] * 3) as server:
            model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", MODEL)
            for allowed in (False, True):
                with self.assertRaisesRegex(ModelReadError, "invalid_output"):
                    asyncio.run(model.read(evidence, "只读研究", {}, can_retry=lambda: allowed))
            self.assertEqual(len(server.requests), 3)

    def test_live_market_report_reviews_only_cited_public_rows_then_rechecks_the_rewrite(self):
        evidence = [
            EvidenceItem(id="local-price", kind="price", source="vendor", title="AAA 收盘价", value=11,
                         instruments=["XNAS:AAA"], eventDate=date(2025, 1, 6), detail="当日收涨。"),
            EvidenceItem(id="hidden", kind="news", source="vendor", title="unrelated-source"),
        ]
        draft = {"reading": {"headline": "行业领涨", "summary": [{"text": "AAA反弹。", "evidenceIds": ["E1"]}],
                             "risks": [], "nextChecks": []}}
        edit = {"edits": [{"id": "summary1", "reason": "path", "text": "AAA当日上涨。"},
                          {"id": "headline", "reason": "scope", "text": "AAA收涨"}]}
        responses = ((200, completion(json.dumps(data))) for data in [draft, edit, {"edits": []}])
        with model_server(*responses) as server:
            model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", MODEL)
            result = asyncio.run(model.read(evidence, "综述", {}, can_retry=lambda: True))
            self.assertEqual(result.reading.headline, "AAA收涨")
            self.assertEqual(result.reading.summary, [Claim(text="AAA当日上涨。", evidenceIds=["local-price"])])
            self.assertIn("修订 2 项", result._scope_note)
            self.assertEqual(len(server.requests), 3)
            for _, _, body in server.requests[1:]:
                packet = json.loads(body["messages"][1]["content"])
                self.assertEqual([row["ref"] for row in packet["evidence"]], ["E1"])
                self.assertIn("2025-01-06T21:00:00+00:00", packet["evidence"][0]["sessionBasis"])
                self.assertNotIn("unrelated-source", str(packet))
                self.assertNotIn("local-price", str(packet))
                self.assertNotIn("max_tokens", body)

    def test_report_review_cannot_change_the_evidence_or_publish_an_unverified_replacement(self):
        evidence = [EvidenceItem(id="price", kind="price", source="vendor", title="AAA 收盘价", value=11,
                                 instruments=["XNAS:AAA"], eventDate=date(2025, 1, 6))]
        edit = {"id": "headline", "reason": "scope", "text": "AAA收涨"}
        for changes in ([{**edit, "evidenceIds": ["E2"]}], [{**edit, "id": "summary5"}], [edit, edit]):
            with self.subTest(changes=changes), model_server(
                observation(), (200, completion(json.dumps({"edits": changes})))
            ) as server:
                model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", MODEL)
                with self.assertRaisesRegex(ModelReadError, "invalid_output"):
                    asyncio.run(model.read(evidence, "综述", {}, can_retry=lambda: True))
        for changes in ([{**edit, "text": "https://bad.invalid"}], [edit]):
            with self.subTest(changes=changes), model_server(
                observation(), (200, completion(json.dumps({"edits": changes}))),
                (200, completion(json.dumps({"edits": [edit]}))),
            ) as server:
                model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", MODEL)
                result = asyncio.run(model.read(evidence, "综述", {}, can_retry=lambda: True))
                self.assertEqual(result.reading.headline, UNVERIFIED_HEADLINE)
                self.assertIn("移除 1 项", result._scope_note)
        with model_server(observation()) as server:
            model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", MODEL)
            with self.assertRaisesRegex(ModelReadError, "busy"):
                asyncio.run(model.read(evidence, "综述", {}, can_retry=lambda: False))
            self.assertEqual(len(server.requests), 1)

    def test_monitor_leads_with_the_tracking_question_and_preserves_its_cited_answer(self):
        prompt = "MU 的库存变化有直接证据吗？"
        with model_server(observation()) as server:
            self.configure(server)
            with self.client() as client:
                monitor = client.post(f"{ROOT}/monitors", json={"name": "库存", "prompt": prompt}).raise_for_status().json()
                report = client.post(f"{ROOT}/monitors/{monitor['id']}/run").raise_for_status().json()
                self.assertEqual(report["reading"]["summary"][0]["text"], "引用样例观测。")
                self.assertEqual(client.get(f"{ROOT}/history/{report['id']}").json()["reading"], report["reading"])
            system, user = server.requests[0][2]["messages"]
            self.assertIn("一句话直接回答研究问题", system["content"])
            self.assertTrue(json.loads(user["content"])["question"].startswith(f"优先回答跟踪问题「{prompt}」"))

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

    def test_exact_numeric_official_title_only_registers_an_unverified_source_check(self):
        model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "fixture")
        item = EvidenceItem(id="filing", kind="news", nature="official", source="demo",
                            title="产能已增至原来的两倍")
        for statement, row, ok in (
            (item.title, item, True), ("产能已增至原来的三倍", item, False),
            ("预测产能升至两倍", item, False),
            (item.title, item.model_copy(update={"nature": "report"}), False),
            (item.title, item.model_copy(update={"nature": "rumor"}), False),
        ):
            payload = {"reading": {"headline": "产能披露", "summary": [{"text": statement, "evidenceIds": ["E1"]}],
                                   "risks": [], "nextChecks": []}}
            with self.subTest(statement=statement, nature=row.nature), patch.object(
                model, "complete_json", AsyncMock(return_value=json.dumps(payload))
            ):
                if ok:
                    result = asyncio.run(model.read([row], "核对公告")).reading
                    self.assertEqual(result.summary, [])
                    note, = result.pendingJudgments
                    self.assertEqual(note.evidenceIds, [row.id])
                    self.assertIn("尚未核验", note.text)
                    self.assertNotIn("两倍", result.model_dump_json())
                else:
                    with self.assertRaisesRegex(ModelReadError, "invalid_citations"):
                        asyncio.run(model.read([row], "核对公告"))

    def test_unverified_amounts_orders_and_links_cannot_enter_reports_or_event_assessments(self):
        model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "fixture")
        item = EvidenceItem(id="close", kind="price", title="MU 收盘价", value=102, unit="USD", source="demo")
        for sentence in ("价格上涨到 98.50 美元", "目标价为 310", "收于 998", "立即买入 MU",
                         "buy MU now", "点击 https://example.invalid", "请查阅 ｈｔｔｐｓ：／／example.invalid",
                         "保证盈\u200b利", "卖出全部仓位"):
            claim = {"text": sentence, "evidenceIds": ["E1"]}
            safe = {"text": "本期数据为收盘观测。", "evidenceIds": ["E1"]}
            event = {"id": "event-1", "direction": "uncertain", "horizon": "一周",
                     "reasoning": "需核查来源。", "counterpoint": "缺乏连续数据。", "expectation": "尚未确认。",
                     "nextCheck": sentence, "evidenceIds": ["E1"]}
            answer = {"reading": {"headline": sentence, "summary": [claim, safe], "risks": [claim],
                                  "nextChecks": [claim], "pendingJudgments": [claim]}, "events": [event]}
            with self.subTest(sentence=sentence), patch.object(
                model, "complete_json", AsyncMock(return_value=json.dumps(answer)),
            ):
                result = asyncio.run(model.read([item], "核对收盘价", {"event-1": [item.id]}))
                self.assertEqual(result.reading.headline, UNVERIFIED_HEADLINE)
                self.assertEqual(result.events, [])
                valid, = result.reading.summary
                self.assertEqual((valid.text, valid.evidenceIds), (safe["text"], [item.id]))
                self.assertFalse(result.reading.risks or result.reading.nextChecks or result.reading.pendingJudgments)

    @staticmethod
    def _large_scope():
        items = [EvidenceItem(id=f"store-{i}", kind="price", title=f"SYM{i} 收盘价",
                              value=100 + i, unit="USD", source="demo") for i in range(1, 51)]
        facts = [Claim(text=f"已核实的收益 {i}%", evidenceIds=[item.id], numericFact=NumericFact(
            metric="daily_return", subject=item.title.split()[0], value=i, unit="%",
        )) for i, item in enumerate(items, 1)]
        tools = [ToolFinding(title=item.title, text="已检查", evidenceIds=[item.id]) for item in items]
        return items, facts, tools

    def test_large_scope_retains_the_last_tool_and_last_fact_during_lossless_recovery(self):
        items, facts, tools = self._large_scope()
        model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "fixture")
        raw = json.dumps({"reading": {"headline": "区间核查", "summary": [{"factRef": "N50", "evidenceIds": ["E50"]}],
                                      "risks": [], "nextChecks": []}})
        for rejected in (False, True):
            replies = [ModelReadError("http_error", 413), raw] if rejected else [raw]
            with self.subTest(rejected=rejected), patch.object(model, "complete_json", AsyncMock(side_effect=replies)) as fn:
                result = asyncio.run(model.read(items, "核对收盘", numeric_claims=facts, findings=tools))
                self.assertEqual(result.reading.summary, [facts[-1]])
                self.assertIsNone(result._scope_note)
                self.assertEqual(fn.await_count, 1 + rejected)
                first = fn.await_args_list[0].args[1]
                self.assertEqual(len(first["evidence"]), 50)
                self.assertEqual(first["numericFacts"][-1]["ref"], "N50")
                self.assertEqual(first["calculations"][-1]["refs"], ["E50"])
                if rejected:
                    again = fn.await_args.args[1]
                    self.assertEqual(again["numericFacts"], first["numericFacts"])
                    self.assertEqual(again["amountRefs"], first["amountRefs"])
                    table, = again["evidenceTables"]
                    restored = [{**table["common"], **dict(zip(table["columns"], row, strict=True))} for row in table["rows"]]
                    self.assertEqual(restored, first["evidence"])

    def test_reduced_scope_preserves_nested_operands_and_rejects_discarded_aliases(self):
        items, facts, tools = self._large_scope()
        for i, refs in ((1, [2, 48]), (48, [49, 50])):
            items[i - 1] = items[i - 1].model_copy(update={
                "kind": "calculation", "calculation": CalculationTrace(
                    formula="测试差额", inputEvidenceIds=[items[index - 1].id for index in refs],
                ),
            })
        model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "fixture")
        for index in (50, 37):
            raw = json.dumps({"reading": {"headline": "组合核查",
                                         "summary": [{"factRef": f"N{index}", "evidenceIds": [f"E{index}"]}],
                                         "risks": [], "nextChecks": []}})
            reject = ModelReadError("http_error", 400, context_exceeded=True)
            with self.subTest(index=index), patch.object(
                model, "complete_json", AsyncMock(side_effect=[reject, reject, raw]),
            ) as fn:
                answer = model.read(items, "核对收盘", numeric_claims=facts, findings=tools)
                if index == 50:
                    result = asyncio.run(answer)
                    self.assertEqual(result.reading.summary, [facts[-1]])
                    self.assertIn("50 条候选证据中的 39 条", result._scope_note)
                    self.assertNotIn("_scope_note", result.model_dump())
                else:
                    with self.assertRaisesRegex(ModelReadError, "invalid_citations"):
                        asyncio.run(answer)
                reduced = fn.await_args.args[1]
                self.assertEqual(len(reduced["evidence"]), 39)
                self.assertEqual(reduced["evidence"][0]["inputRefs"], ["E2", "E48"])
                self.assertEqual(reduced["evidence"][-3]["inputRefs"], ["E49", "E50"])
                self.assertNotIn("E37", reduced["amountRefs"])
                self.assertNotIn("N37", {row["ref"] for row in reduced["numericFacts"]})
                self.assertNotIn(["E37"], [row["refs"] for row in reduced["calculations"]])

    def test_report_persists_reduced_scope_but_keeps_all_the_source_rows(self):
        extra, _, _ = self._large_scope()

        def extended(*args, **kwargs):
            marks, items = price_marks(*args, **kwargs)
            return marks, [*items, *extra]

        with model_server((413, b""), (413, b""), observation()) as server:
            self.configure(server)
            with self.client() as client, patch("backend.research.price_marks", side_effect=extended):
                result = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                self.assertEqual(result["method"], "local_model")
                self.assertTrue(set(row.id for row in extra) <= {row["id"] for row in result["evidence"]})
                note, = [line for line in result["limitations"] if "条优先材料" in line]
                self.assertIn("36 条优先材料", note)
                self.assertEqual(len(server.requests), 3)
                full, compact, limited = [json.loads(body["messages"][1]["content"])
                                          for _, _, body in server.requests]
                self.assertIn(f"{len(full['evidence'])} 条候选证据", note)
                self.assertTrue(compact["evidenceTables"])
                self.assertEqual(len(limited["evidence"]), 36)
        with self.client() as restarted:
            saved = restarted.get(f"{ROOT}/history/{result['id']}").raise_for_status().json()
            self.assertIn(note, saved["limitations"])
            self.assertEqual(saved["evidence"], result["evidence"])

    def test_expansion_never_retries_a_bad_key_timeout_or_replaced_model(self):
        items, _, _ = self._large_scope()
        model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "fixture")
        for code in (401, 429, 503, 413, None):
            error = ModelReadError("http_error", code) if code else ModelReadError("timeout")
            with self.subTest(code=code), patch.object(model, "complete_json", AsyncMock(side_effect=error)) as fn:
                with self.assertRaises(ModelReadError):
                    asyncio.run(model.read(items, "核对收盘", can_retry=lambda: code != 413))
                self.assertEqual(fn.await_count, 1)

    def test_amount_resolution_builds_from_one_exact_observation_and_ignores_provider_wording(self):
        model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "fixture")
        first = EvidenceItem(id="first", kind="price", title="MU 收盘价", value=1210.4, unit="USD",
                             eventDate="2026-12-01", source="demo")
        peer = first.model_copy(update={"id": "second", "title": "WDC 收盘价", "unit": "USDT"})
        memo = first.model_copy(update={"id": "other", "kind": "news", "title": "MU 新消息"})
        for selection, valid in (
            ({"amountRef": "E1", "evidenceIds": ["E1"]}, True),
            ({"text": "MU 收盘价 1,210.40 USD。", "evidenceIds": ["E1"]}, True),
            ({"text": "MU 收盘价 1,210.40 USDT。", "evidenceIds": ["E1"]}, False),
            ({"text": "MU 收盘价 1,210.41 USD。", "evidenceIds": ["E1"]}, False),
            ({"text": "MU 收盘价 12,10.4 USD", "evidenceIds": ["E1"]}, False),
            ({"text": "WDC 收盘价 1210.4 USD", "evidenceIds": ["E1"]}, False),
            ({"text": "MU 收盘价 1210.4 USD，之后会翻倍", "evidenceIds": ["E1"]}, False),
            ({"amountRef": "E1", "evidenceIds": ["E2"]}, False),
            ({"amountRef": "E1", "evidenceIds": ["E1", "E2"]}, False),
            ({"amountRef": "E1", "text": "另写价格", "evidenceIds": ["E1"]}, False),
            ({"amountRef": "E3", "evidenceIds": ["E3"]}, False),
        ):
            response = {"reading": {"headline": "本期观测", "summary": [selection],
                                    "risks": [], "nextChecks": []}}
            with self.subTest(selection=selection), patch.object(
                model, "complete_json", AsyncMock(return_value=json.dumps(response)),
            ) as complete:
                if valid:
                    reading = asyncio.run(model.read([first, peer, memo], "核对价格")).reading
                    item, = reading.summary
                    self.assertEqual(item.text, "MU 收盘价（2026-12-01）为 1,210.4 USD。")
                    self.assertEqual(item.evidenceIds, ["first"])
                else:
                    with self.assertRaisesRegex(ModelReadError, "invalid_citations"):
                        asyncio.run(model.read([first, peer, memo], "核对价格"))
                self.assertEqual(complete.await_args.args[1]["amountRefs"], ["E1", "E2"])

    def test_no_valid_report_fields_after_prose_validation_requests_a_rule_fallback(self):
        model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "fixture")
        item = EvidenceItem(id="observation", kind="news", title="合成节目", source="demo")
        answer = {"reading": {"headline": "综合判断", "summary": [{"text": "满仓买入", "evidenceIds": ["E1"]}],
                              "risks": [], "nextChecks": []}}
        with patch.object(model, "complete_json", AsyncMock(return_value=json.dumps(answer))):
            with self.assertRaisesRegex(ModelReadError, "invalid_citations"):
                asyncio.run(model.read([item], "核对公告"))

    def test_answer_shape_tracks_available_data_and_echoed_templates_are_not_research(self):
        reading = json.loads(json.loads(observation()[1])["choices"][0]["message"]["content"])
        reading["reading"]["summary"][0]["text"] = "<已有证据支持的观察>"
        with model_server(observation(), (200, completion(json.dumps(reading)))) as server:
            self.configure(server)
            with self.client() as client:
                self.assertEqual(client.post(PROBE).json()["status"], "ok")
                self.assertEqual(client.post(PROBE).json()["status"], "invalid_output")
        system, user = server.requests[0][2]["messages"]
        payload = json.loads(user["content"])
        self.assertFalse(payload["events"])
        template = payload["responseTemplate"]
        self.assertEqual(template["events"], [])
        self.assertNotIn('"horizon":', system["content"])
        for section in ("summary", "risks", "nextChecks"):
            sample, = template["reading"][section]
            self.assertEqual(set(sample), {"text", "evidenceIds"})
            self.assertEqual(sample["evidenceIds"], [payload["evidence"][0]["ref"]])

    def test_default_omits_token_parameter_and_accepts_long_complete_responses(self):
        content = json.loads(observation()[1])["choices"][0]["message"]["content"]
        truncated = {"choices": [{"message": {"content": content}, "finish_reason": "length"}]}
        with model_server((200, completion(" " * 30_000 + content)), (200, json.dumps(truncated).encode())) as server:
            self.configure(server)
            with self.client() as client:
                self.assertEqual(client.post(PROBE).json()["status"], "ok")
                self.assertEqual(client.post(PROBE).json()["status"], "invalid_output")
            self.assertEqual(server.encoding, "identity")
            for _, _, body in server.requests:
                self.assertFalse({"max_tokens", "max_completion_tokens", "max_output_tokens", "temperature"} & body.keys())

    def test_rejects_ambiguous_json_and_oversize_transport_before_publication(self):
        valid = observation()[1]
        duplicate = b'{"choices":[],' + valid[1:]
        content = json.loads(valid)["choices"][0]["message"]["content"]
        replies = (
            (200, duplicate), (200, completion('{"reading":null,' + content[1:])),
            (200, completion('{"value":NaN}')), (200, completion('{"value":1e500}')),
            (200, valid, {"Content-Encoding": "gzip"}), (200, valid),
        )
        with model_server(*replies) as server:
            self.configure(server)
            with self.client() as client:
                for _ in range(4):
                    self.assertEqual(client.post(PROBE).json()["status"], "invalid_json")
                self.assertEqual(client.post(PROBE).json()["status"], "invalid_output")
                with patch("backend.research_model.MAX_RESPONSE_BYTES", len(valid) - 1):
                    self.assertEqual(client.post(PROBE).json()["status"], "invalid_output")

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
                self.assertTrue(any("程序核对的本期观测" in row for row in success["limitations"]))
                archived = {row["id"] for row in success["evidence"]}
                self.assertTrue(success["reading"]["summary"])
                for row in success["reading"]["summary"]:
                    self.assertIn("numericFact", row)
                    self.assertTrue(set(row["evidenceIds"]) <= archived)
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
