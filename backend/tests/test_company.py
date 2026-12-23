import asyncio
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import company_agent as agent, company_feeds as feeds, company_forecast as forecast
from backend import research_claude as cli
from backend.app import create_app, _demo_provider
from backend.company_financials import Filing, parse_facts
from backend.company_records import Citation
from backend.company_study import CompanyAssessment, materials, validate
from backend.research_model import LocalResearchModel, ModelReadError
from backend.research_store import ResearchStore
from backend.tests.test_research_model import completion, model_server

NOW = datetime(2026, 5, 6, 8, tzinfo=UTC)
SYMBOL = "XNAS:AAPL"
ROOT = "/api/v1/research/companies"
COMPANY = ROOT + "/XNAS%3AAAPL"
LOCAL = {"X-Richman-Action": "research", "Origin": "http://127.0.0.1:5173"}
REASON = dict(kind="rationale", title="private reason", indicator="subscriptions", note="private cost",
              invalidation="decline", status="watch", due="2026-05-20")
AI = dict(view="support", nextDays=14, points=[
    dict(topic=name, text=name + " 中文判断", refs=["E1"])
    for name in ("business", "review", "thesis", "risk", "next")
])


def statement(end=date(2026, 3, 31), revenue=140):
    return Filing(period="quarter", source="yahoo", revenueBasis="total", end=end, revenue=revenue, operating=28,
                  filed=NOW.date(), filedKnown=False, observed=NOW, reference="public sales", url="https://example.org/")


class Notebook(TestCase):
    def setUp(self):
        self.env = self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.store = ResearchStore(self.directory / "personal.sqlite3")
        self.public = ResearchStore(self.directory / "public.sqlite3")
        self.now = NOW

    def start(self, live=False):
        if live:
            self.env["RICHMAN_DATA_MODE"] = "live"
        app = create_app(provider=_demo_provider(), research_store=self.store, public_research_store=self.public)
        self.engine = app.state.research
        self.engine.now = lambda: self.now
        self.client = self.enterContext(TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8000"))
        if live:
            self.engine.integrations.values["RICHMAN_COMPANY_AGENT"] = "1"
            with self.store.connect() as db:
                db.execute("INSERT INTO research_watchlist VALUES(?)", (SYMBOL,))

    def page(self):
        response = self.client.get(ROOT, params={"instrument": SYMBOL})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def write(self, data, rev=0, status=201, **extra):
        response = self.client.post(COMPANY + "/records", json={"data": data, "revision": rev, **extra})
        self.assertEqual(response.status_code, status, response.text[:180])
        return response.json()

    def test_versioned_review_scope_and_schedule(self):
        self.start()
        first = self.write(REASON)
        self.assertEqual(self.write(REASON, status=409)["detail"], "company_changed")
        review = dict(kind="review", conclusion="review", challenge="challenge", nextCheck="next", due="2026-06-01")
        self.write(review, 1, 409, context="wrong")
        snapshot = self.write(review, 1, context=self.page()["context"])
        self.write(REASON | {"note": "new note"}, 2, id=first["id"])
        path = COMPANY + "/records/" + first["id"]
        self.assertEqual([r["revision"] for r in self.client.get(path).json()], [3, 1])
        self.assertEqual(self.client.get(path.replace("AAPL", "MSFT")).status_code, 404)
        page = self.page()
        self.assertEqual(page["records"][1]["evidence"], snapshot["evidence"])
        self.assertIn("private cost", str(page["evidence"]))
        self.assertNotIn("new note", str(snapshot))
        self.assertNotIn("private cost", str(page["agent"]))
        self.assertTrue(self.client.post(path + "/archive?revision=3").json()["archived"])
        self.assertEqual(self.client.get(ROOT + "/schedule").json()[0]["due"], "2026-06-01")
        self.assertFalse(self.client.post(path + "/archive?revision=4").json()["archived"])
        self.assertEqual(self.client.get(ROOT + "/schedule").json()[0]["due"], "2026-05-20")

    def test_input_guards_demo_is_offline_and_read_only_get(self):
        self.start()
        for url in ("https://name:pass@example.org", "javascript:alert('bad')"):
            self.write(REASON | {"url": url}, status=422)
        self.write(dict(kind="event", title="e", day="2026-05-07", category="strategy",
                        impact="test", direction="positive"), status=422)
        profile = dict(kind="profile", industry="one", business="two", advantage="three", risk="four")
        self.write(profile)
        self.write(profile, 1, 409)
        self.assertFalse(asyncio.run(agent.tick(self.engine)))
        self.assertEqual(self.client.post(COMPANY + "/sync", headers=LOCAL).status_code, 403)
        self.assertEqual(self.client.get(ROOT, params={"instrument": SYMBOL, "peer": SYMBOL}).status_code, 422)
        self.assertEqual(self.client.get(ROOT, params={"instrument": "XNAS:QQQ"}).status_code, 404)
        self.assertEqual(self.page()["agent"]["studies"][0]["method"], "demo")
        self.assertEqual(self.page()["revision"], 1)

    def test_automation_pause_pin_and_revision_guards(self):
        self.start(True)
        path = ROOT + "/automation"
        edit = dict(paused=True, dailyCalls=2, revision=0)
        self.assertEqual(self.client.put(path, json=edit).status_code, 403)
        self.assertEqual(self.client.put(path, json=edit, headers=LOCAL | {"Origin": "https://example.org"}).status_code, 403)
        self.assertEqual(self.client.put(path, json=edit, headers=LOCAL).status_code, 204)
        self.assertEqual(self.client.put(path, json=edit, headers=LOCAL).status_code, 409)
        self.assertFalse(asyncio.run(agent.tick(self.engine)))
        self.assertEqual(self.client.put(COMPANY + "/follow", json={"pinned": True}, headers=LOCAL).status_code, 204)
        self.assertTrue(self.page()["agent"]["pinned"])
        self.assertTrue(self.page()["agent"]["settings"]["paused"])
        self.assertEqual(self.client.put(path, json=edit | {"dailyCalls": 50}, headers=LOCAL).status_code, 422)

    def prepare(self):
        self.start(True)
        self.enterContext(patch.object(feeds, "refresh", return_value=[]))
        self.write(REASON)
        feeds._save(self.store, SYMBOL, NOW, [statement(), statement(date(2025, 3, 31), 100)])

    def tick(self, hours=0):
        self.now += timedelta(hours=hours)
        self.assertTrue(asyncio.run(agent.tick(self.engine)))
        return self.page()["agent"]

    def test_autonomous_loopback_dedup_dates_memory_and_citations(self):
        self.prepare()
        reply = 200, completion(json.dumps(AI))
        with model_server(reply, reply) as server:
            self.engine.local_model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", "test")
            first = self.tick()["studies"][0]
            self.assertEqual(first["method"], "local_model")
            self.assertEqual(first["assessment"]["view"], "unknown")
            self.assertEqual(first["reviewOn"], "2026-05-20")
            self.assertNotIn("private", str(server.requests))
            self.assertNotIn("example.org", str(server.requests))
            self.assertFalse(asyncio.run(agent.tick(self.engine)))
            self.assertEqual(self.tick(12)["state"], "unchanged")
            latest = self.tick(24*14)["studies"][0]
            self.assertEqual(latest["previousId"], first["id"])
            self.assertIn("历史推断", str(server.requests[1]))
            self.assertEqual(len(server.requests), 2)
            self.assertEqual(self.client.get(COMPANY + "/study/" + first["id"]).json(), first)
            self.assertEqual(self.client.get(COMPANY.replace("AAPL", "MSFT") + "/study/" + first["id"]).status_code, 404)
            self.assertEqual(self.page()["revision"], 1)

    def test_invalid_model_answer_falls_back_and_respects_daily_limit(self):
        self.prepare()
        invalid = AI | {"points": [dict(p, refs=["E404"]) for p in AI["points"]]}
        agent.configure(self.engine, agent.Settings(paused=False, dailyCalls=1, revision=0))
        with model_server((200, completion(json.dumps(invalid)))) as server:
            self.engine.local_model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/", "test")
            result = self.tick()
            self.assertEqual(result["issue"], "invalid_output")
            self.assertEqual(result["studies"][0]["method"], "rules")
            result = self.tick(12)
            self.assertEqual(result["issue"], "daily_limit")
            self.assertEqual(len(result["studies"]), 1)
            self.assertEqual(len(server.requests), 1)

    def test_every_finding_requires_current_evidence(self):
        evidence = [Citation(id="E1", title="本期事实", detail="收入 100 百万美元",
                             date=NOW.date(), source="公开报表", url=None),
                    Citation(id="E2", title="历史假设，非事实", detail="原假设",
                             date=NOW.date() - timedelta(days=30), source="历史推断", url=None)]
        answer = CompanyAssessment.model_validate({
            "view": "unknown", "nextDays": 30,
            "points": [dict(topic=topic, text="基于材料的判断", refs=["E1"])
                       for topic in ("business", "thesis", "review", "risk")]
                       + [dict(topic="next", text="仅依据历史假设", refs=["E2"])],
        })
        with self.assertRaisesRegex(ValueError, "invalid_citations"):
            validate(answer, evidence)

    def test_default_unlimited_company_calls_and_gateway_metering(self):
        self.prepare()
        self.assertIsNone(self.page()["agent"]["settings"]["dailyCalls"])
        for revision, limit in enumerate([4, None]):
            agent.configure(self.engine, agent.Settings(paused=False, dailyCalls=limit, revision=revision))
            self.assertEqual(self.page()["agent"]["settings"]["dailyCalls"], limit)
        config = cli.ClaudeConfig("fixture", True, None, None, profile="local_gateway", provider_env={"a": "b"})
        raw = {"total_cost_usd": .42, "structured_output": AI, "modelUsage": {"fixture": {}}}
        with (patch.object(cli.ClaudeConfig, "from_settings", return_value=config),
              patch.object(cli, "gateway_reachable", return_value=True),
              patch.object(cli, "_invoke", return_value=raw) as invoke):
            self.assertEqual(self.tick()["studies"][0]["method"], "claude")
            self.assertIsNone(invoke.call_args.args[0].per_call)
        with self.public.connect() as db:
            self.assertEqual(cli.budget(db, config, NOW).estimatedTodayUsd, .42)

    def test_claude_gateway_caps_charge_and_no_private_export(self):
        self.prepare()
        config = cli.ClaudeConfig("fixture", True, 900000, 400000, profile="local_gateway", provider_env={"a": "b"})
        raw = {"total_cost_usd": .02, "structured_output": AI, "modelUsage": {"fixture": {}}}
        with (patch.object(cli.ClaudeConfig, "from_settings", return_value=config),
              patch.object(cli, "gateway_reachable", return_value=True),
              patch.object(cli, "_invoke", return_value=raw) as invoke):
            state = self.tick()
            self.assertEqual(state["studies"][0]["method"], "claude", state["issue"])
            self.assertNotIn("private", invoke.call_args.args[1])
            self.assertEqual(invoke.call_args.args[0].per_call, 400000)
            self.assertEqual(self.tick(12)["state"], "unchanged")
            invoke.assert_called_once()
        with self.public.connect() as db:
            item = db.execute("SELECT state, packet, reserved_micros, actual_micros FROM claude_research_call").fetchone()
            self.assertEqual(tuple(item), ("company_ok", None, 400000, 20000))
            self.assertEqual(cli.budget(db, config, NOW).successesToday, 1)
            self.assertEqual(db.execute("SELECT count(*) FROM company_study").fetchone()[0], 0)

    def test_live_worker_discovers_watchlist_without_opening_ui(self):
        self.env.update(RICHMAN_DATA_MODE="live")
        with self.store.connect() as db:
            db.execute("INSERT INTO research_watchlist VALUES (?)", ("XNAS:AMD",))
        app = create_app(provider=_demo_provider(), research_store=self.store, public_research_store=self.public)
        app.state.research.integrations.values["RICHMAN_COMPANY_AGENT"] = "1"
        app.state.research.now = lambda: NOW
        with (patch.object(feeds, "_financials", return_value=[statement()]) as fetch,
              patch.object(feeds, "_news", return_value=[]),
              patch.object(feeds, "_overview", return_value=[])):
            with TestClient(app):
                pass  # graceful shutdown joins the active worker
        fetch.assert_called_once_with("AMD", NOW)
        with self.store.connect() as db:
            self.assertEqual(len(agent.studies(db, "XNAS:AMD")), 1)
            self.assertEqual(len(agent.studies(db, SYMBOL)), 0)
        with self.public.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM radar_debit WHERE kind='data'").fetchone()[0], 3)

    def test_selected_peer_is_fetched_once_without_recursive_research(self):
        self.prepare()
        result = AI | {"points": AI["points"] + [dict(topic="competition", ticker="AMD", text="可对照业务", refs=["E1"])]}
        reply = 200, completion(json.dumps(result))
        with (model_server(reply, reply) as server,
              patch.object(feeds, "_financials", return_value=[statement(revenue=88)]) as fetch):
            self.engine.local_model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/", "test")
            first = self.tick()
            self.assertEqual(first["studies"][0]["assessment"]["points"][-1]["ticker"], "AMD")
            self.assertEqual(self.page()["peer"]["symbol"], "AMD")
            self.assertEqual(self.page()["peerFilings"][0]["revenue"], 88)
            self.tick(12)
            self.assertIn("候选同行 AMD", str(server.requests[-1]))
            fetch.assert_called_once_with("AMD", NOW)
            self.assertFalse(asyncio.run(agent.tick(self.engine)))

    def test_shared_service_wait_does_not_reserve_a_company_call_and_resumes_after_the_deadline(self):
        self.prepare()
        with model_server((200, completion(json.dumps(AI)))) as server:
            model = self.engine.local_model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/", "test")
            self.store.record_model_failure(model, self.now, ModelReadError("http_error", 429, 125))
            first = self.tick()
            self.assertEqual(first["issue"], "model_cooldown")
            self.assertEqual(first["studies"][0]["method"], "rules")
            self.assertFalse(server.requests)
            with self.store.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM company_attempt").fetchone()[0], 0)
            self.now += timedelta(seconds=126)
            self.assertEqual(self.tick()["studies"][0]["method"], "local_model")
            self.assertEqual(len(server.requests), 1)

    def test_same_day_failures_are_not_retried_and_model_never_replaces_private_reason(self):
        self.prepare()
        with model_server((500, b"upstream error")) as server:
            self.engine.local_model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/", "test")
            self.assertEqual(self.tick()["issue"], "http_error")
            self.assertEqual(self.tick(12)["issue"], "attempted")
            self.assertEqual(self.page()["records"][0]["data"]["note"], "private cost")
            self.assertEqual(len(server.requests), 1)

    def test_zero_model_budget_and_global_pause(self):
        self.prepare()
        agent.configure(self.engine, agent.Settings(paused=False, dailyCalls=0, revision=0))
        with model_server() as server:
            self.engine.local_model = LocalResearchModel(f"http://127.0.0.1:{server.server_port}/", "test")
            state = self.tick()
            self.assertEqual((state["used"], state["issue"]), (0, None))
            self.assertEqual(state["studies"][0]["method"], "rules")
            self.assertFalse(server.requests)
        self.now += timedelta(days=2)
        with patch.object(agent, "policy") as policy:
            policy.return_value.paused = True
            self.assertFalse(asyncio.run(agent.tick(self.engine)))

    def test_archive_budget_limits_reduce_gateway_cap_and_errors_are_charged(self):
        self.prepare()
        config = cli.ClaudeConfig("fixture", True, None, 50000, profile="local_gateway", provider_env={"a": "b"})
        with (patch.object(cli.ClaudeConfig, "from_settings", return_value=config),
              patch.object(cli, "gateway_reachable", return_value=True),
              patch.object(cli, "_invoke", side_effect=cli.ClaudeError("claude_timeout")) as invoke):
            self.assertEqual(self.tick()["issue"], "claude_timeout")
            self.assertEqual(invoke.call_args.args[0].per_call, 50000)
            feeds._save(self.store, SYMBOL, NOW, [Citation(id="profile", title="Industry", detail="Business",
                                                         date=NOW.date(), source="Yahoo Finance", url=None)])
            self.assertEqual(self.tick(12)["issue"], "claude_limit")
            invoke.assert_called_once()
        with self.public.connect() as db:
            self.assertEqual(cli.budget(db, config, NOW).reservedUsd, .05)

    def test_positive_eps_invalidated_on_new_loss_or_missing_statistic(self):
        self.start(True)
        profile = Citation(id="profile", title="Industry", detail="Business", date=NOW.date(), source="Yahoo Finance", url=None)
        eps = profile.model_copy(update={"id": "eps", "detail": "2"})
        feeds._save(self.store, SYMBOL, NOW, [eps, profile])
        feeds._save(self.store, SYMBOL, NOW, [profile], replace_quote=True)
        self.assertEqual(feeds.cached(self.store, SYMBOL), [profile])

    def test_lease_and_empty_materials(self):
        self.start(True)
        with patch.object(feeds, "refresh", return_value=[]):
            self.assertEqual(self.tick()["issue"], "no_evidence")
        later = NOW + timedelta(hours=4)
        pending = agent._claim(self.engine, later)
        self.assertEqual(pending[0], SYMBOL)
        self.assertIsNone(agent._claim(self.engine, later))
        recovered = agent._claim(self.engine, later+timedelta(minutes=11))
        self.assertNotEqual(recovered, pending)

    def test_freeze_first_pre_period_forecast_ignore_revisions_and_bad_basis(self):
        self.start(True)
        target = forecast.Forecast(period="2026-03-31", dated="2026-02-01", low=100, high=100, source="yahoo", url=None)
        forecast.capture(self.store, SYMBOL, [target, target.model_copy(update={"low": 140, "high": 140})])
        rows = [statement(), statement(revenue=90).model_copy(update={"filed": date(2026, 5, 7)})]
        result = forecast.comparisons(self.store, (False, SYMBOL), rows, NOW.date())[0]
        self.assertEqual(result.differencePct, 40)
        self.assertEqual(forecast.compare(target, [statement().model_copy(update={"revenueBasis": "operating"})]).outcome, "pending")
        self.assertEqual(forecast.compare(target, [statement(date(2026, 3, 10))]).outcome, "pending")


class FinancialInputs(TestCase):
    def test_sec_filters_ytd_currency_accession_conflicts_and_future(self):
        row = dict(start="2026-01-01", end="2026-03-31", filed="2026-05-01", accn="0000123456-26-000012",
                   form="10-Q", val=100000000)
        base = {"Revenues": {"units": {"USD": [row, row | {"start": "2025-10-01"}, row | {"filed": "2026-06-01"}]}},
                "GrossProfit": {"units": {"USD": [row | {"val": 3}, row | {"val": 4}]}},
                "NetIncomeLoss": {"units": {"EUR": [row]}}}
        data = json.dumps({"cik": 123456, "facts": {"us-gaap": base}}).encode()
        result = parse_facts(data, "0000123456", NOW.date(), NOW)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].revenue, 100)
        self.assertIsNone(result[0].gross)
        self.assertIsNone(result[0].net)
        with self.assertRaises(ValueError):
            parse_facts(data, "0000123457", NOW.date(), NOW)

    def test_yahoo_uses_only_single_period_usd(self):
        field = dict(periodType="3M", currencyCode="USD", asOfDate="2026-03-31", reportedValue={"raw": 120000000})
        record = {"meta": {"symbol": ["AAPL"]}, "quarterlyTotalRevenue": [field],
                  "quarterlyOperatingCashFlow": [field | {"periodType": "6M"}],
                  "quarterlyGrossProfit": [field | {"currencyCode": "EUR"}]}
        raw = {"timeseries": {"result": [record]}}
        self.assertEqual(feeds.yahoo_statements(raw, "MSFT", NOW), [])
        row, = feeds.yahoo_statements(raw, "AAPL", NOW)
        self.assertEqual(row.revenue, 120)
        self.assertIsNone(row.gross)
        self.assertIsNone(row.cash)

    def test_issuer_guidance_must_match_next_quarter(self):
        body = b"<p>NVIDIA's outlook for the first quarter of fiscal 2027 is as follows:</p><p>Revenue is expected to be $50.0 billion, plus or minus 2%.</p>"
        self.assertEqual(forecast.issuer_range(body, "", "nvidia_ir", date(2026, 1, 31)), (49000, 51000))
        self.assertIsNone(forecast.issuer_range(body, "", "nvidia_ir", date(2026, 4, 30)))

    def test_price_change_alone_does_not_reopen_review_or_allow_false_promise(self):
        def prepare(price):
            items = [Citation(id=key, title=title, detail=str(value), source="Yahoo Finance", date=NOW.date(), url=None)
                     for key, title, value in (("quote", "最近常规交易时段报价（美元）", price), ("eps", "EPS", 5))]
            return materials([statement()], items, [], [], [], NOW.date())
        facts, digest, _, scenario = prepare(100)
        self.assertEqual(digest, prepare(105)[1])
        self.assertEqual(scenario.cases[1].multiple, 20)
        with self.assertRaises(ValueError):
            validate(CompanyAssessment.model_validate(AI | {"points": AI["points"] + [dict(topic="promise", text="fake", refs=["E1"])]}), facts)

    def test_rejects_trading_instructions_untraceable_amounts_and_non_news(self):
        facts = materials([statement()], [], [], [], [], NOW.date())[0]
        for topic, text in (("review", "收入达到 5000 亿美元"), ("risk", "立即买入"), ("event", "新合同")):
            point = dict(topic=topic, refs=["E1"], text=text)
            with self.assertRaises(ValueError):
                validate(CompanyAssessment.model_validate(AI | {"points": AI["points"] + [point]}), facts)

    def test_estimates_reject_hindsight_and_non_usd(self):
        entry = dict(period="0q", endDate="2026-06-30", revenueEstimate={"revenueCurrency": "USD", "avg": {"raw": 10e6}})
        raw = {"earningsTrend": {"trend": [entry, entry | {"endDate": "2026-05-08"},
                                          entry | {"revenueEstimate": {"revenueCurrency": "CNY", "avg": 1e9}}]}}
        item, = forecast.estimates(raw, "https://example.org", NOW.date())
        self.assertEqual(item.low, 10)

    def test_price_only_headlines_do_not_trigger_model_work(self):
        note = Citation(id="news-1", title="AAPL shares are rallying", detail="Example", source="Test", date=NOW.date(), url=None)
        self.assertFalse(feeds.relevant(note))
        self.assertTrue(feeds.relevant(note.model_copy(update={"title": "AAPL announces new supply chain contract"})))
