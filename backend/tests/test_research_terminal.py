import json
import sqlite3
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from statistics import correlation
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, call, patch

import httpx
from fastapi.testclient import TestClient

from backend.alpaca_stocks import AlpacaUsEquityProvider
from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.market import IntradayPrice, MarketData, overview_for
from backend.polymarket import PredictionMarkets, get_prediction_markets
from backend.polymarket_source import DEMO_OPEN, Book, DemoPolymarket
from backend.research import ResearchConflict
from backend.research_analysis import collect_news, key
from backend.research_model import LocalResearchModel, ModelReadError
from backend.research_models import EvidenceItem, FinancialEvent, MonitorDraft
from backend.models import DailyBar, SourceMeta
from backend.research_sources import (
    MacroPoint, ResearchSources, SourceBatch, SourceDocument, _FeedLocation, _fundamentals, _ics_releases, _series,
)
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
NOW = datetime(2026, 12, 2, 16, tzinfo=UTC)
EVENT_CONCLUSION = {
    "direction": "positive", "horizon": "一周", "reasoning": "减产可能支撑报价。",
    "counterpoint": "需求也可能放缓。", "expectation": "此前预期产能稳定。", "nextCheck": "核对下周报价。",
}


def timing_snapshot(instrument, source, through, closes, *, opens=None):
    opens = opens or {}
    bars = []
    for session, close in closes:
        opening = opens.get(session, close)
        bars.append(DailyBar(sessionDate=session, open=opening, high=max(opening, close), low=min(opening, close), close=close, volume=100))
    return overview_for(instrument, MarketData(
        bars=bars,
        news=[], market_meta=SourceMeta(source=source, fetchedAt=through + timedelta(minutes=20), through=through, status="fresh"),
        news_meta=SourceMeta(source="none", fetchedAt=None, through=None, status="empty"),
    ))


class ResearchTerminalTest(TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.database = Path(self.directory) / "research.sqlite3"

    def make_app(self):
        app = create_app(crypto_provider=CryptoMarketProvider.from_env(), research_store=ResearchStore(self.database))
        app.state.research.now = lambda: NOW
        return app

    def test_calendar_settings_persist_and_drive_the_next_research(self):
        path = f"{ROOT}/settings/calendars"
        url = "https://example.com/bea.ics"
        subscription = {"name": "BEA", "url": url, "instruments": []}
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_RESEARCH_CALENDARS": '[{"name":"Legacy","url":"https://example.com/legacy.ics"}]',
        }))
        with TestClient(self.make_app()) as client:
            revision = client.get(f"{ROOT}/settings").json()["calendarSubscriptionsRevision"]
            self.assertEqual(client.put(path, json={"revision": revision, "subscriptions": [subscription]}).status_code, 204)
            stale = client.put(path, json={"revision": revision, "subscriptions": [{**subscription, "name": "Other"}]})
            self.assertEqual((stale.status_code, stale.json()), (409, {"detail": "calendar_subscriptions_changed"}))
            revision = client.get(f"{ROOT}/settings").json()["calendarSubscriptionsRevision"]
            duplicate = client.put(path, json={"revision": revision, "subscriptions": [subscription] * 2})
            self.assertEqual((duplicate.status_code, duplicate.json()), (409, {"detail": "calendar_subscription_duplicate"}))
            invalid = {**subscription, "url": "http://127.0.0.1/calendar.ics"}
            self.assertEqual(client.put(path, json={"revision": revision, "subscriptions": [invalid]}).status_code, 422)

        def upstream(request):
            self.assertEqual(str(request.url), url)
            return httpx.Response(200, content=(
                b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:bea-gdp\r\n"
                b"DTSTART:20261203T133000Z\r\nSUMMARY:GDP release\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
            ))

        transport = httpx.MockTransport(upstream)
        with patch("backend.research_sources._client", side_effect=lambda: httpx.Client(transport=transport)):
            with TestClient(self.make_app()) as client:
                settings = client.get(f"{ROOT}/settings").json()
                self.assertEqual(settings["calendarSubscriptions"], [subscription])
                self.assertEqual(client.post(f"{ROOT}/run", json={"period": "intraday"}).status_code, 201)
                calendar = client.get(f"{ROOT}/macro").json()["calendar"]
                self.assertEqual([(item["title"], item["scheduledAt"]) for item in calendar], [("GDP release", "2026-12-03T13:30:00Z")])
                self.assertEqual(settings["calendarSubscriptionsRevision"], revision)
                self.assertEqual(client.put(path, json={"revision": revision, "subscriptions": []}).status_code, 204)
                client.app.state.research.now = lambda: NOW + timedelta(minutes=1)
                self.assertEqual(client.get(f"{ROOT}/settings").json()["calendarSubscriptions"], [])
                self.assertEqual(client.post(f"{ROOT}/run", json={"period": "intraday"}).status_code, 201)
                self.assertEqual(client.get(f"{ROOT}/macro").json()["calendar"], [])

    def make_prediction_gap_app(self):
        app = self.make_app()
        engine = app.state.research
        self.prediction_now = NOW.replace(hour=13)
        self.prediction_source = "offline-gap-fixture"
        self.prediction_baseline = 100
        asset = "XNAS:MU"
        previous, target = NOW.date() - timedelta(days=1), NOW.date()
        engine.now = lambda: self.prediction_now
        engine.assets = [asset]
        overview = engine.overview

        def prices(instrument_id):
            if instrument_id != asset:
                return overview(instrument_id)
            matured = self.prediction_now >= NOW.replace(hour=21, minute=20)
            closes = [(previous, self.prediction_baseline)]
            if matured:
                closes.append((target, 108))
            through = NOW.replace(day=closes[-1][0].day, hour=21)
            return timing_snapshot(engine.instruments[asset], self.prediction_source, through, closes, opens={target: 120})

        engine.overview = prices
        return app

    @contextmanager
    def event_client(self, clock, documents, assess):
        app = self.make_app()
        engine = app.state.research
        engine.now = clock
        engine.assets = []
        engine.sources = Mock(collect=lambda _: SourceBatch(documents=documents))
        engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")

        def respond(request):
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            events = assess(payload["events"])
            if events is None:
                return httpx.Response(503)
            evidence = payload["evidence"][0]
            answer = {"reading": {"headline": "产能观察", "summary": [{"text": evidence["title"], "evidenceIds": [evidence["ref"]]}],
                                  "risks": [], "nextChecks": []}, "events": events}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

        transport = httpx.MockTransport(respond)
        factory = httpx.AsyncClient
        with patch("backend.research_model.httpx.AsyncClient", side_effect=lambda **kw: factory(transport=transport, **kw)), TestClient(app) as client:
            yield client

    def copy_legacy_event_database(self):
        fixture = Path(__file__).with_name("research_before_event_analysis.sql")
        with closing(sqlite3.connect(":memory:")) as legacy, closing(sqlite3.connect(self.database)) as upgraded:
            legacy.executescript(fixture.read_text(encoding="utf-8"))
            legacy.backup(upgraded)
        report = ResearchStore(self.database, read_only=True).latest().model_dump(mode="json")
        old, = report["evidence"]
        official = SourceDocument(id="official", title=old["title"], publisher="乙官方修订稿", url=old["url"],
                                  publishedAt=old["publishedAt"], kind="official", source="rss:qa-ir", instruments=old["instruments"])
        return report, official

    def seed_archive_search(self, client, legacy):
        old_evidence, = legacy["evidence"]
        old_event, = legacy["events"]
        instrument = "XNAS:MU"
        thesis = client.post(f"{ROOT}/theses", json={
            "title": "检索样例主题", "instruments": [instrument], "hypotheses": [{"text": "存储报价上涨"}],
        }).raise_for_status().json()
        task = client.post(f"{ROOT}/monitors", json={
            "name": "检索样例任务", "instruments": [instrument], "thesisId": thesis["id"],
        }).raise_for_status().json()
        day = NOW.date() + timedelta(days=1)
        end = datetime.combine(day, datetime.max.time(), UTC)
        next_day = datetime.combine(day + timedelta(days=1), datetime.min.time(), UTC)
        title = "美光 Straße %"
        with client.app.state.research.store.connect() as db:
            for index in range(375):
                asset = "XNAS:QQQ" if index == 110 else instrument
                thesis_id = "different-thesis" if index == 111 else thesis["id"]
                task_id = None if index == 112 else task["id"]
                nature = "rumor" if index == 113 else "official"
                event_title = f"{title if index != 114 else '美光 Straße _'} {index:03d}"
                at = (end - timedelta(seconds=index // 2) if index < 115 else next_day + timedelta(seconds=index - 115))
                timestamp = at.isoformat(timespec="microseconds")
                event_id, report_id = f"event-{index:03d}", f"report-{index:03d}"
                evidence = {**old_evidence, "instruments": [asset], "title": event_title, "nature": nature,
                            "publishedAt": timestamp, "observedAt": timestamp}
                event = {**old_event, "id": event_id, "title": event_title, "evidence": [evidence], "nature": nature,
                         "publishedAt": timestamp, "lastSeenAt": timestamp, "firstSeenAt": timestamp,
                         "instruments": [asset], "thesisIds": [thesis_id]}
                if index == 0:
                    first_event = event
                review = {"thesisId": thesis_id, "title": thesis["title"], "revision": 1, "eventIds": [event_id],
                          "evidenceIds": [evidence["id"]], "conclusion": "继续跟踪", "nextCheck": None}
                report = {**legacy, "id": report_id, "createdAt": timestamp, "taskId": task_id, "theses": [review],
                          "evidence": [evidence], "events": [event, first_event] if index == 1 else [event],
                          "reading": {**legacy["reading"], "headline": f"检索样例报告 {index:03d}"}}
                run = {"id": report_id, "period": report["period"], "taskId": task_id, "status": "completed", "startedAt": timestamp}
                db.execute("INSERT INTO research_run VALUES (?, ?, ?, 'completed', ?)", (report_id, task_id, timestamp, json.dumps(run)))
                db.execute("INSERT INTO research_report VALUES (?, ?, ?, ?, '{}')", (report_id, report["period"], timestamp, json.dumps(report)))
                db.execute("INSERT INTO financial_event VALUES (?, ?, ?)", (event_id, timestamp, json.dumps(event)))
            db.execute("UPDATE research_evidence SET data = ? WHERE id = ?",
                       (json.dumps({**old_evidence, "detail": "后续观测版本"}), old_evidence["id"]))
        return {"start": day.isoformat(), "end": day.isoformat(), "instrument": instrument, "thesis": thesis["id"], "task": task["id"]}

    def test_archive_search_pages_past_old_limits_and_keeps_legacy_citations(self):
        legacy, _ = self.copy_legacy_event_database()
        with TestClient(self.make_app()) as client:
            filters = self.seed_archive_search(client, legacy)
            cases = [
                ("history", {}, [f"report-{n:03d}" for n in (*range(110), 113, 114)], 60),
                ("events", {"q": "  美光 STRASSE %  ", "nature": "official"}, [f"event-{n:03d}" for n in range(110)], 100),
            ]
            for path, extra, expected, default_limit in cases:
                with self.subTest(path=path):
                    url = f"{ROOT}/{path}"
                    default_page = client.get(url).raise_for_status().json()
                    self.assertEqual(len(default_page), default_limit)
                    self.assertEqual(default_page[0]["id"], expected[0].replace("000", "374"))
                    limit = 39
                    params = {**filters, **extra, "limit": limit}
                    page = client.get(url, params=params).raise_for_status()
                    for offset in range(0, len(expected), limit):
                        self.assertEqual([row["id"] for row in page.json()], expected[offset:offset + limit])
                        self.assertEqual("Previous-Cursor" in page.headers, offset > 0)
                        cursor = page.headers.get("Next-Cursor")
                        self.assertEqual(cursor is not None, offset + limit < len(expected))
                        if cursor is not None:
                            page = client.get(url, params={**params, "cursor": cursor}).raise_for_status()
                    for offset in (limit, 0):
                        page = client.get(url, params={**params, "cursor": page.headers["Previous-Cursor"]}).raise_for_status()
                        self.assertEqual([row["id"] for row in page.json()], expected[offset:offset + limit])
                    self.assertNotIn("Previous-Cursor", page.headers)
                    for invalid, detail in [({"cursor": "older/invalid/report-001"}, "invalid_archive_cursor"),
                                            ({"start": "2026-12-04", "end": filters["end"]}, "invalid_archive_date_range")]:
                        rejected = client.get(url, params=invalid)
                        self.assertEqual((rejected.status_code, rejected.json()), (422, {"detail": detail}))
        with TestClient(self.make_app()) as restarted:
            day = NOW.date().isoformat()
            params = {"start": day, "end": day, "instrument": "XNAS:MU"}
            reports = restarted.get(f"{ROOT}/history", params=params).raise_for_status().json()
            self.assertEqual([report["id"] for report in reports], [legacy["id"]])
            events = restarted.get(f"{ROOT}/events", params={**params, "q": "产能展望"}).raise_for_status().json()
            self.assertEqual([event["id"] for event in events], [legacy["events"][0]["id"]])
            report = restarted.get(f"{ROOT}/history/{legacy['id']}").raise_for_status().json()
            self.assertEqual(report, legacy)
            evidence_id, = report["reading"]["summary"][0]["evidenceIds"]
            url = f"{ROOT}/evidence/{evidence_id}"
            self.assertEqual(restarted.get(url).raise_for_status().json()["detail"], "后续观测版本")
            archived = restarted.get(url, params={"reportId": report["id"]}).raise_for_status().json()
            self.assertEqual(archived, legacy["evidence"][0])

    def test_reports_theses_and_citations_survive_restart(self):
        with TestClient(self.make_app()) as client:
            self.assertIsNone(client.get(f"{ROOT}/overview").json())
            first = client.post(f"{ROOT}/run", json={"period": "premarket"})
            self.assertEqual(first.status_code, 201)
            report = first.json()
            legacy_report = {**report, "events": [
                {key: value for key, value in event.items() if key not in {"analysis", "analysisPending"}}
                for event in report["events"]
            ]}
            with client.app.state.research.store.connect() as db:
                db.execute("UPDATE research_report SET data = ? WHERE id = ?", (json.dumps(legacy_report), report["id"]))
            candidates = client.get(f"{ROOT}/events", params={"instrument": "XNAS:MU"}).json()
            self.assertTrue(candidates)
            source = candidates[0]["evidence"][0]
            draft = {"title": "存储芯片周期", "instruments": ["XNAS:MU"], "keywords": ["供给"],
                     "hypotheses": [{"text": "供给增速落后于需求", "nextCheck": "核对季度库存"}],
                     "evidence": [{"evidenceId": source["id"], "stance": "oppose"}]}
            created = client.post(f"{ROOT}/theses", json=draft)
            self.assertEqual(created.status_code, 201)
            thesis = created.json()
            thesis_url = f"{ROOT}/theses/{thesis['id']}"
            revision = {**draft, "revision": 1, "updateNote": "初步复核", "status": "challenged"}
            self.assertEqual(client.put(thesis_url, json=revision).status_code, 200)
            self.assertEqual(client.put(thesis_url, json=revision).status_code, 409)
            self.assertEqual(client.post(f"{ROOT}/theses", json={**draft, "evidence": [{"evidenceId": "missing", "stance": "support"}]}).status_code, 422)
            client.app.state.research.now = lambda: NOW + timedelta(hours=1)
            next_report = client.post(f"{ROOT}/run", json={"period": "close"}).json()
            self.assertEqual(next_report["previousId"], report["id"])
            self.assertEqual(next_report["theses"][0]["revision"], 2)
            for entry in next_report["reading"]["summary"]:
                for ref in entry["evidenceIds"]:
                    self.assertEqual(client.get(f"{ROOT}/evidence/{ref}").status_code, 200)
        with TestClient(self.make_app()) as restarted:
            self.assertEqual(restarted.get(f"{ROOT}/history/{report['id']}").json(), report)
            self.assertEqual([row["revision"] for row in restarted.get(f"{thesis_url}/history").json()], [2, 1])
            self.assertEqual(restarted.get(f"{ROOT}/overview", params={"period": "close"}).json()["id"], next_report["id"])
            response = restarted.post(f"{ROOT}/workspace", json={"question": "近 30 天 BTC 与纳斯达克的相关性变化"})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(any("BTC-USD" in row["title"] for row in response.json()["tools"]))
            with restarted.app.state.research.store.connect() as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_workspace_archives_an_answer_before_the_first_report(self):
        with TestClient(self.make_app()) as client:
            answer = client.post(f"{ROOT}/workspace", json={"question": "QQQ 收盘价"}).raise_for_status().json()
            self.assertIsNone(answer["reportId"])
            self.assertEqual((answer["plan"]["kind"], answer["plan"]["instruments"]), ("evidence_review", ["XNAS:QQQ"]))
            with client.app.state.research.store.connect() as db:
                db.execute("UPDATE workspace_answer SET data = json_remove(data, '$.plan') WHERE id = ?", (answer["id"],))
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
        with TestClient(self.make_app()) as restarted:
            archived = restarted.get(f"{ROOT}/workspace/{answer['id']}").raise_for_status().json()
            self.assertEqual(archived, {**answer, "plan": None})
            missing = restarted.get(f"{ROOT}/workspace/{'0' * 32}")
            self.assertEqual((missing.status_code, missing.json()), (404, {"detail": "workspace_answer_not_found"}))

    def test_workspace_archives_tool_citations_beyond_the_model_evidence_window(self):
        app = self.make_app()
        evidence = [EvidenceItem(id=key("counterpoint", number), kind="news", title=f"样例反证 {number}", source="demo")
                    for number in range(24)]
        app.state.research.store.save_evidence(evidence)
        with TestClient(app) as client:
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            for start in range(0, len(evidence), 8):
                client.post(f"{ROOT}/theses", json={
                    "title": f"跟踪主题 {start}", "hypotheses": [{"text": "需求保持稳定"}],
                    "evidence": [{"evidenceId": item.id, "stance": "oppose"} for item in evidence[start:start + 8]],
                }).raise_for_status()
            answer = client.post(f"{ROOT}/workspace", json={"question": "有哪些反证？"}).raise_for_status().json()
            archived = client.get(f"{ROOT}/workspace/{answer['id']}").raise_for_status().json()
            cited = {ref for finding in archived["tools"] for ref in finding["evidenceIds"]}
            self.assertEqual(cited, {item.id for item in evidence})
            self.assertEqual({item["id"]: item for item in archived["evidence"] if item["id"] in cited},
                             {item.id: item.model_dump(mode="json") for item in evidence})

    def test_workspace_sec_citations_open_calculation_operands_and_original_filings_after_restart(self):
        cases = json.loads(Path(__file__).with_name("sec_workbench_cases.json").read_text(encoding="utf-8"))
        filing_root = "https://www.sec.gov/Archives/edgar/data/723125"
        concept_path = "/api/xbrl/companyconcept/CIK0000723125/us-gaap/"
        app = self.make_app()
        engine = app.state.research
        engine.assets = ["XNAS:MU"]

        def sec_response(request):
            self.assertEqual(request.url.host, "data.sec.gov")
            self.assertTrue(request.url.path.startswith(concept_path))
            field = request.url.path.removeprefix(concept_path).removesuffix(".json")
            return httpx.Response(200, json=cases.get(field, {"units": {}}))

        def model_response(request):
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            findings = {item["title"]: item for item in payload["calculations"]}
            by_ref = {item["ref"]: item for item in payload["evidence"]}
            margin_ref, = findings["XNAS:MU · 净利率"]["refs"]
            income_ref, = findings["XNAS:MU · 净利润"]["refs"]
            income_input, revenue_input = by_ref[margin_ref]["inputRefs"]
            self.assertEqual(income_input, income_ref)
            self.assertEqual((by_ref[margin_ref]["value"], by_ref[income_ref]["value"], by_ref[revenue_input]["value"]),
                             (25, 150_000_000, 600_000_000))
            self.assertEqual(findings["XNAS:MU · 净利润"]["url"], by_ref[income_ref]["url"])
            self.assertTrue(by_ref[income_ref]["url"].startswith(filing_root + "/"))
            self.assertEqual(by_ref[income_ref]["filing"]["filed"], "2026-11-06")
            margin = next(row for row in payload["numericFacts"] if row["metric"] == "net_margin")
            reading = {"headline": "财报核对", "summary": [
                {"text": "净利润 150,000,000 USD。", "evidenceIds": [income_ref]},
                {"factRef": margin["ref"], "evidenceIds": [margin_ref]},
            ], "risks": [], "nextChecks": []}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"reading": reading})}}]})

        question = {"question": "MU 的财报净利润和净利率是多少？"}
        with TestClient(app) as client:
            self.assertEqual(client.post(f"{ROOT}/run", json={"period": "close"}).status_code, 201)
            engine.sources = ResearchSources.from_settings(config={
                "RICHMAN_SEC_USER_AGENT": "Richman test contact@example.com",
                "RICHMAN_SEC_CIKS": '{"XNAS:MU":"723125"}',
            })
            engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")
            factory = httpx.AsyncClient
            with (
                patch("backend.research_sources._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(sec_response))),
                patch("backend.research_model.httpx.AsyncClient",
                      side_effect=lambda **kwargs: factory(transport=httpx.MockTransport(model_response), **kwargs)),
            ):
                response = client.post(f"{ROOT}/workspace", json=question)
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["method"], "local_model")
                income_claim, margin_claim = result["reading"]["summary"]
                self.assertEqual(margin_claim["numericFact"], {
                    "subject": "XNAS:MU", "metric": "net_margin", "value": 25, "unit": "%",
                    "startDate": "2026-07-01", "endDate": "2026-09-30", "startAt": None, "endAt": None,
                })
                income_ref, = income_claim["evidenceIds"]
                margin_ref, = margin_claim["evidenceIds"]
                by_id = {item["id"]: item for item in result["evidence"]}
                engine.now = lambda: NOW + timedelta(hours=1)
                repeated = client.post(f"{ROOT}/workspace", json=question).json()
                self.assertNotEqual(repeated["id"], result["id"])
                self.assertEqual({item["id"]: item for item in repeated["evidence"] if item["kind"] in {"fundamental", "calculation"}},
                                 {ref: item for ref, item in by_id.items() if item["kind"] in {"fundamental", "calculation"}})

                engine.local_model = None
                engine.now = lambda: NOW + timedelta(days=1)
                amended = client.post(f"{ROOT}/workspace", json=question).json()
                revised_margin, = amended["reading"]["summary"][0]["evidenceIds"]
                self.assertNotEqual(revised_margin, margin_ref)
                revised, = [item for item in amended["evidence"] if item["id"] == revised_margin]
                self.assertEqual((revised["kind"], revised["value"]), ("calculation", 30))

        with TestClient(self.make_app()) as restarted:
            with patch.object(restarted.app.state.research, "query", side_effect=AssertionError("Archive reads must not rerun research")):
                for answer in (result, amended):
                    archived = restarted.get(f"{ROOT}/workspace/{answer['id']}").raise_for_status().json()
                    self.assertEqual(archived, answer)
            response = restarted.get(f"{ROOT}/evidence/{margin_ref}")
            self.assertEqual(response.status_code, 200, response.text)
            margin = response.json()
            self.assertEqual(margin, by_id[margin_ref])
            self.assertEqual((margin["kind"], margin["value"], margin["unit"]), ("calculation", 25, "%"))
            trace = margin["calculation"]
            self.assertEqual(trace["formula"], "净利润 ÷ 营业收入 × 100")
            numerator, denominator = trace["inputEvidenceIds"]
            self.assertEqual(numerator, income_ref)
            self.assertEqual(restarted.get(f"{ROOT}/evidence/{revised_margin}").json(), revised)

            for ref, value, accession, field in (
                (numerator, 150_000_000, "0000723125-26-000013", "NetIncomeLoss"),
                (denominator, 600_000_000, "0000723125-26-000014", "RevenueFromContractWithCustomerExcludingAssessedTax"),
            ):
                with self.subTest(field=field):
                    response = restarted.get(f"{ROOT}/evidence/{ref}")
                    self.assertEqual(response.status_code, 200, response.text)
                    item = response.json()
                    self.assertEqual(item, by_id[ref])
                    self.assertEqual((item["kind"], item["value"], item["unit"], item["instruments"]),
                                     ("fundamental", value, "USD", ["XNAS:MU"]))
                    self.assertEqual(item["url"], f"{filing_root}/{accession.replace('-', '')}/{accession}-index.htm")
                    self.assertEqual(item["filing"], {
                        "field": field, "start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-06",
                        "cik": "0000723125", "accession": accession, "form": "10-Q",
                        "conceptUrl": f"https://data.sec.gov{concept_path}{field}.json",
                    })

    def test_workspace_uses_the_requested_disclosure_cutoff_in_the_answer_and_model(self):
        cases = json.loads(Path(__file__).with_name("sec_workbench_cases.json").read_text(encoding="utf-8"))
        app = self.make_app()
        engine = app.state.research
        engine.assets = ["XNAS:MU"]
        requests = []

        def sec_response(request):
            return httpx.Response(200, json=cases.get(request.url.path.split("/")[-1].removesuffix(".json"), {"units": {}}))

        def model_response(request):
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            requests.append(payload)
            margin, = payload["numericFacts"]
            summary = [{"text": text, "evidenceIds": margin["refs"]} for text in (
                "Yes 盘口中点上升了 99 pp。", "Yes 盘口中点上升了 99 个百分点。", "Yes 盘口中点有 99ＰＰ的涨幅。",
            )]
            summary.append({"factRef": margin["ref"], "evidenceIds": margin["refs"]})
            reading = {"headline": "财报核对", "summary": summary, "risks": [], "nextChecks": []}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"reading": reading})}}]})

        with TestClient(app) as client:
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            engine.sources = ResearchSources.from_settings(config={
                "RICHMAN_SEC_USER_AGENT": "Richman test contact@example.com",
                "RICHMAN_SEC_CIKS": '{"XNAS:MU":"723125"}',
            })
            engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")
            factory = httpx.AsyncClient
            with (
                patch("backend.research_sources._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(sec_response))),
                patch("backend.research_model.httpx.AsyncClient",
                      side_effect=lambda **kwargs: factory(transport=httpx.MockTransport(model_response), **kwargs)),
            ):
                empty = client.post(f"{ROOT}/workspace", json={
                    "question": "截至 2023-12-31，美光最新财报的净利率是多少？",
                }).raise_for_status().json()
                self.assertEqual((empty["reportId"], empty["evidence"]), (None, []))
                self.assertIn("截至 2023-12-31 缺少可用披露", empty["tools"][0]["text"])
                self.assertEqual(empty["reading"]["summary"], [])
                self.assertEqual(requests, [])

                engine.now = lambda: NOW + timedelta(days=1)
                queries = [
                    (f"截至 {cutoff}，美光会计期末 2026-09-30 的净利率是多少？", cutoff, "2026-09-30", value)
                    for cutoff, value in (("2026-11-05", None), ("2026-11-06", 25), ("2026-12-01", 25), ("2026-12-02", 30))
                ]
                queries.extend((question, "2026-12-02", None, 30) for question in (
                    "截至 2026-12-02，美光修订后的财报净利率是多少？",
                    "截至 2026-12-02，美光财报发布后的净利率是多少？",
                ))
                for question, cutoff, period_end, expected in queries:
                    with self.subTest(question=question):
                        with patch.object(ResearchSources, "fundamentals_at", autospec=True,
                                          side_effect=ResearchSources.fundamentals_at) as filings_at:
                            result = client.post(f"{ROOT}/workspace", json={"question": question}).raise_for_status().json()
                        plan = result["plan"]
                        self.assertEqual((plan["kind"], plan["metric"], plan["asOf"], plan["periodEnd"], plan["horizon"]),
                                         ("evidence_review", "net_margin", cutoff, period_end, None))
                        filings_at.assert_called_once_with(engine.sources, "XNAS:MU", date.fromisoformat(cutoff), period_start=None,
                                                          period_end=date.fromisoformat(period_end) if period_end else None)
                        items = {item["id"]: item for item in result["evidence"]}
                        if expected is None:
                            self.assertEqual(items, {})
                            self.assertEqual(requests, [])
                            continue
                        finding, = result["tools"]
                        self.assertEqual((finding["title"], finding["earningsWindows"]), ("XNAS:MU · 净利率", []))
                        ref, = finding["evidenceIds"]
                        self.assertEqual(result["method"], "local_model")
                        claim, = result["reading"]["summary"]
                        self.assertEqual(claim["evidenceIds"], [ref])
                        self.assertEqual((claim["numericFact"]["metric"], claim["numericFact"]["value"]), ("net_margin", expected))
                        calculation = items[ref]
                        self.assertEqual(calculation["value"], expected)
                        filings = [items[operand]["filing"] for operand in calculation["calculation"]["inputEvidenceIds"]]
                        self.assertEqual([filing["end"] for filing in filings], ["2026-09-30"] * 2)
                        self.assertEqual(filings[0]["filed"], "2026-12-02" if expected == 30 else "2026-11-06")
                        self.assertEqual(filings[0]["form"], "10-Q/A" if expected == 30 else "10-Q")
                        self.assertEqual(requests[-1]["plan"]["asOf"], cutoff)
                        self.assertTrue(all(item["filing"]["filed"] <= cutoff for item in requests[-1]["evidence"] if "filing" in item))
                        self.assertEqual(client.get(f"{ROOT}/workspace/{result['id']}").raise_for_status().json(), result)
                engine.local_model = None
                period_answer = client.post(f"{ROOT}/workspace", json={
                    "question": "截至 2026年12月2日，美光会计期间 2026-01-01 至 2026-09-30 的收入是多少？",
                }).raise_for_status().json()
                self.assertEqual((period_answer["plan"]["asOf"], period_answer["plan"]["periodStart"], period_answer["plan"]["periodEnd"]),
                                 ("2026-12-02", "2026-01-01", "2026-09-30"))
                revenue, = period_answer["evidence"]
                self.assertEqual((revenue["value"], revenue["filing"]["start"], revenue["filing"]["end"]),
                                 (1_800_000_000, "2026-01-01", "2026-09-30"))
                for wording in ("截至 2026-02-30", "截至 2026-12-03"):
                    rejected = client.post(f"{ROOT}/workspace", json={"question": f"{wording}，美光净利率？"})
                    self.assertEqual((rejected.status_code, rejected.json()), (422, {"detail": "invalid_workspace_date_range"}))

    def test_workspace_historical_evidence_uses_the_archived_version(self):
        app = self.make_app()
        engine = app.state.research
        engine.assets = ["XNAS:MU"]
        with TestClient(app) as client:
            older = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
            price = next(item for item in older["evidence"] if item["kind"] == "price")
            engine.now = lambda: NOW + timedelta(days=1)
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            with engine.store.connect() as db:
                db.execute("UPDATE research_evidence SET data = json_set(data, '$.detail', '后续版本') WHERE id = ?", (price["id"],))
            answer = client.post(f"{ROOT}/workspace", json={"question": "截至 2026-12-02，MU 收盘价？"}).raise_for_status().json()
            self.assertEqual(answer["reportId"], older["id"])
            cited = next(item for item in answer["evidence"] if item["id"] == price["id"])
            self.assertEqual(cited, price)
            self.assertTrue(all((item["observedAt"] or "") < "2026-12-03T05:00:00Z" for item in answer["evidence"]))

    def test_workspace_disambiguates_explicit_crypto_pairs_from_bare_aliases(self):
        with TestClient(self.make_app()) as client:
            for pair, expected in (
                ("QQQ 和 BTC/USDT", ["XNAS:QQQ", "CRYPTO:BTC-USDT"]),
                ("BTC 和 btc_usdt", ["CRYPTO:BTC-USD", "CRYPTO:BTC-USDT"]),
                ("CRYPTO:ETH-USDT 和 BTCUSD", ["CRYPTO:BTC-USD", "CRYPTO:ETH-USDT"]),
                ("ETH/USD 和 BTC / USDT", ["CRYPTO:ETH-USD", "CRYPTO:BTC-USDT"]),
                ("QQQ 和 BTC/USDC", ["XNAS:QQQ"]),
            ):
                with self.subTest(pair=pair):
                    answer = client.post(f"{ROOT}/workspace", json={
                        "question": f"{pair} 最近 30 天的日收益相关性如何？",
                    }).raise_for_status().json()
                    self.assertEqual(answer["plan"]["instruments"], expected)
                    self.assertEqual(answer["plan"]["unsupportedReason"] is None, len(expected) == 2)

    def test_workspace_correlates_only_the_requested_pair_and_persists_the_calculation(self):
        app = self.make_app()
        engine = app.state.research
        left, right = assets = ['XNAS:MU', 'CRYPTO:BTC-USD']
        session_days = (10, 11, 12, 13, 16, 17, 18, 19, 20, 23, 24, 25, 27, 30)
        stock_closes = dict(zip((date(2026, 11, day) for day in session_days),
                                [100] * 9 + [107, 104, 113, 114, 110], strict=True))
        crypto_closes = {date(2026, 11, day): 1000 + day * 17 % 61 + day / 3 for day in range(10, 31)}
        through = datetime(2026, 12, 1, tzinfo=UTC)
        snapshots = {asset: timing_snapshot(engine.instruments[asset], 'fixture', through, closes.items())
                     for asset, closes in zip(assets, (stock_closes, crypto_closes), strict=True)}
        engine.assets = assets
        engine.overview = snapshots.__getitem__
        engine.sources = Mock(collect=lambda _: SourceBatch())
        expected = [
            {'sessionDate': day.isoformat(), 'leftReturn': (stock_closes[day] - stock_closes[prior]) / stock_closes[prior],
             'rightReturn': (crypto_closes[day] - crypto_closes[day - timedelta(days=1)]) / crypto_closes[day - timedelta(days=1)]}
            for prior, day in pairwise(stock_closes)
        ]
        workspace = f'{ROOT}/workspace'
        short_question = {'question': 'MU 和 BTC 最近 3 天的相关性如何？'}
        with TestClient(app) as client:
            report = client.post(f'{ROOT}/run', json={'period': 'close'}).raise_for_status().json()
            answer = client.post(workspace, json={'question': 'MU 和 BTC 最近 10 天的相关性变化？'}).raise_for_status().json()
            self.assertEqual(answer['reportId'], report['id'])
            plan = answer['plan']
            self.assertEqual((plan['kind'], plan['instruments'], plan['metric'], plan['windowDays'], plan['comparePrevious']),
                             ('correlation', assets, 'pearson_daily_returns', 10, True))
            finding, = answer['tools']
            self.assertEqual((finding['title'], finding['tool']), (f'{left} / {right}', 'correlation'))
            current, previous = answer['evidence']
            self.assertEqual(finding['evidenceIds'], [current['id'], previous['id']])
            self.assertEqual([claim['evidenceIds'] for claim in answer['reading']['summary']], [[current['id']], [previous['id']]])
            for cited, start, end in ((current, '2026-11-21', '2026-11-30'), (previous, '2026-11-11', '2026-11-20')):
                with self.subTest(window=start):
                    window = cited['calculation']['window']
                    rows = [row for row in expected if start <= row['sessionDate'] <= end]
                    self.assertEqual(cited['instruments'], assets)
                    self.assertEqual((window['startDate'], window['endDate']), (start, end))
                    self.assertEqual(window['sources'], dict.fromkeys(assets, 'fixture'))
                    self.assertEqual(window['pairedReturns'], rows)
                    self.assertEqual((window['sampleCount'], window['firstSampleDate'], window['lastSampleDate']),
                                     (len(rows), rows[0]['sessionDate'], rows[-1]['sessionDate']))
                    for fragment in ('美股', 'UTC', 'sessionDate'):
                        self.assertIn(fragment, window['alignment'])
            rows = current['calculation']['window']['pairedReturns']
            self.assertEqual(finding['sampleCount'], len(rows))
            self.assertEqual(current['value'], correlation([row['leftReturn'] for row in rows], [row['rightReturn'] for row in rows]))
            self.assertIsNone(previous['value'])

            short = client.post(workspace, json=short_question).raise_for_status().json()
            short_citation, = short['evidence']
            self.assertIsNone(short_citation['value'])
            self.assertEqual(short_citation['calculation']['window']['pairedReturns'], expected[-1:])

            legacy = deepcopy(short)
            legacy['id'] = '0' * 32
            legacy_citation, = legacy['evidence']
            legacy_window = legacy_citation['calculation']['window']
            old_ref = key('daily_return_correlation', *assets, legacy_window['startDate'], legacy_window['endDate'],
                          *(snapshots[asset].snapshotId for asset in assets))
            self.assertNotEqual(old_ref, short_citation['id'])
            del legacy_window['pairedReturns']
            legacy_citation['id'] = old_ref
            legacy['tools'][0]['evidenceIds'] = [old_ref]
            legacy['reading']['summary'][0]['evidenceIds'] = [old_ref]
            with engine.store.connect() as db:
                db.execute('INSERT INTO research_evidence VALUES (?, ?)', (old_ref, json.dumps(legacy_citation)))
                db.execute('INSERT INTO workspace_answer VALUES (?, ?)', (legacy['id'], json.dumps(legacy)))
            repeated = client.post(workspace, json=short_question).raise_for_status().json()
            self.assertEqual(repeated['evidence'], [short_citation])

            empty = client.post(workspace, json={
                'question': '截至 2026-12-01，MU 和 BTC 最近 30 天的相关性变化？',
            }).raise_for_status().json()
            self.assertIsNone(empty['reportId'])
            self.assertTrue(empty['plan']['comparePrevious'])
            empty_windows = [item['calculation']['window'] for item in empty['evidence']]
            self.assertEqual([(window['endDate'], window['sampleCount'], window['pairedReturns']) for window in empty_windows],
                             [('2026-12-01', 0, []), ('2026-11-01', 0, [])])

        legacy_window['pairedReturns'] = None
        with TestClient(self.make_app()) as restarted:
            for saved in (answer, short, empty, legacy):
                self.assertEqual(restarted.get(f'{workspace}/{saved["id"]}').raise_for_status().json(), saved)
                for item in saved['evidence']:
                    self.assertEqual(restarted.get(f'{ROOT}/evidence/{item["id"]}').raise_for_status().json(), item)
            price = next(item for item in report['evidence'] if item['kind'] == 'price' and item['instruments'] == [left])
            response = restarted.get(f'{ROOT}/evidence/{price["id"]}', params={'reportId': answer['reportId']})
            self.assertEqual(response.raise_for_status().json(), price)

    def test_workspace_declines_month_windows_and_runs_explicit_day_windows(self):
        app = self.make_app()
        store = app.state.research.store
        with TestClient(app) as client:
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            with patch.object(store, "snapshot", wraps=store.snapshot) as load_snapshot:
                for question in ("MU 和 BTC 最近两个月的日收益相关性如何？", "MU 和 BTC 最近 2 个月的日收益相关性如何？",
                                 "MU 和 BTC 最近半个月的日收益相关性如何？"):
                    with self.subTest(question=question):
                        load_snapshot.reset_mock()
                        answer = client.post(f"{ROOT}/workspace", json={"question": question}).raise_for_status().json()
                        archived = client.get(f"{ROOT}/workspace/{answer['id']}").raise_for_status().json()
                        self.assertEqual(archived, answer)
                        plan = archived["plan"]
                        self.assertEqual((plan["kind"], plan["instruments"], plan["windowDays"]),
                                         ("correlation", ["XNAS:MU", "CRYPTO:BTC-USD"], None))
                        self.assertIn("尚未支持", plan["unsupportedReason"])
                        self.assertIn("月", plan["unsupportedReason"])
                        self.assertEqual((archived["tools"], archived["evidence"]), ([], []))
                        load_snapshot.assert_not_called()

                load_snapshot.reset_mock()
                answer = client.post(f"{ROOT}/workspace", json={
                    "question": "MU 和 BTC 最近 60 天的日收益相关性如何？",
                }).raise_for_status().json()
                archived = client.get(f"{ROOT}/workspace/{answer['id']}").raise_for_status().json()
                self.assertEqual(archived, answer)
                plan = archived["plan"]
                self.assertEqual((plan["kind"], plan["windowDays"], plan["unsupportedReason"]), ("correlation", 60, None))
                self.assertEqual(load_snapshot.call_args_list, [call("XNAS:MU", before=None), call("CRYPTO:BTC-USD", before=None)])
                finding, = archived["tools"]
                self.assertEqual((finding["tool"], finding["sampleCount"]), ("correlation", 41))
                cited, = archived["evidence"]
                self.assertEqual(finding["evidenceIds"], [cited["id"]])
                window = cited["calculation"]["window"]
                self.assertEqual((window["startDate"], window["endDate"], window["sampleCount"]), ("2026-10-02", "2026-11-30", 41))
                self.assertAlmostEqual(cited["value"], -0.02, places=2)

    def test_workspace_explains_an_unsupported_trigger_without_running_a_replay(self):
        app = self.make_app()
        with TestClient(app) as client:
            client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
            with patch.object(app.state.research.store, "price_replay", side_effect=AssertionError("wrong trigger executed")):
                for question in ("MU 跌破 50 日均线后 5 个交易日的表现", "回测 MU 跌破 50 日均线后 5 个交易日的历史表现"):
                    with self.subTest(question=question):
                        answer = client.post(f"{ROOT}/workspace", json={"question": question}).raise_for_status().json()
                        plan = answer["plan"]
                        self.assertEqual((plan["instruments"], plan["trigger"], plan["horizon"], plan["lookback"]),
                                         (["XNAS:MU"], "跌破 50 日均线", 5, None))
                        self.assertIn("尚未支持", plan["unsupportedReason"])
                        self.assertEqual(answer["tools"], [])
                        self.assertEqual(client.get(f"{ROOT}/workspace/{answer['id']}").raise_for_status().json(), answer)

    def test_report_reviews_hypotheses_with_citations_and_preserves_thesis_revisions(self):
        instant = NOW
        condition = "官方公告确认产能翻倍"
        paraphrase = "公司正式披露：产能已增至原来的两倍"
        feeds = {
            "official": [("release", paraphrase), ("exact", f"{condition}。"), ("demand", "客户订单保持增长。"),
                         ("denial", "公司否认产能已经增至原来的两倍"), ("question", f"{paraphrase}？"),
                         ("planned", "公司计划将产能增至原来的两倍"), ("other-metric", "公司正式披露：营收已增至原来的两倍"),
                         ("other-magnitude", "公司正式披露：产能已增至原来的三倍"),
                         ("unrelated-denial", "供应商否认下季新增产线"), ("unrelated-question", "下季新增产线？")],
            "rumor": [("inventory", "库存开始回落"), ("rumored-capacity", "公司宣布产能增加一倍")],
        }
        rss = [{"url": f"https://news.example/{nature}", "name": nature, "nature": nature, "instruments": ["XNAS:QQQ"]}
               for nature in feeds]

        def upstream(request):
            entries = "".join(
                f"<item><title>{title}</title><link>https://news.example/articles/{slug}</link>"
                "<pubDate>Wed, 02 Dec 2026 16:30:00 GMT</pubDate></item>"
                for slug, title in feeds[request.url.path.lstrip("/")]
            )
            return httpx.Response(200, text=f"<rss><channel>{entries}</channel></rss>")

        transport = httpx.MockTransport(upstream)
        self.enterContext(patch("backend.research_sources._client", side_effect=lambda: httpx.Client(transport=transport)))
        with patch.dict("os.environ", {"RICHMAN_RESEARCH_RSS": json.dumps(rss)}):
            app = self.make_app()
        app.state.research.now = lambda: instant
        draft = {
            "title": "QQQ 供需", "instruments": ["XNAS:QQQ"], "status": "supported",
            "hypotheses": [
                {"text": "供给继续收紧", "status": "supported", "invalidation": [condition], "nextCheck": "核对产能何时投产"},
                {"text": "客户订单保持增长"},
                {"text": "库存开始回落", "invalidation": ["下季新增产线"]},
            ],
        }
        with TestClient(app) as client:
            created = client.post(f"{ROOT}/theses", json=draft)
            self.assertEqual(created.status_code, 201)
            thesis = created.json()
            thesis_url = f"{ROOT}/theses/{thesis['id']}"
            baseline = client.post(f"{ROOT}/run", json={"period": "premarket"}).json()
            with app.state.research.store.connect() as db:
                db.execute("UPDATE research_report SET data = json_remove(data, '$.theses[0].hypothesisReviews') WHERE id = ?",
                           (baseline["id"],))

            instant += timedelta(hours=1)
            response = client.post(f"{ROOT}/run", json={"period": "intraday"})
            self.assertEqual(response.status_code, 201)
            report = response.json()
            self.assertEqual(report["previousId"], baseline["id"])
            review, = report["theses"]
            self.assertEqual((review["thesisId"], review["revision"]), (thesis["id"], 1))
            self.assertIn("重新评估主题判断", review["conclusion"])
            evidence = {item["title"]: item for item in report["evidence"] if item["source"].startswith("rss:")}
            self.assertEqual(set(evidence), {title for entries in feeds.values() for _, title in entries})
            challenge, support = review["hypothesisReviews"]
            match, = challenge["invalidationMatches"]
            self.assertEqual(match["text"], condition)
            self.assertCountEqual(match["evidenceIds"], [evidence[paraphrase]["id"], evidence[f"{condition}。"]["id"]])
            self.assertEqual(challenge, {
                "hypothesisIndex": 0, "text": "供给继续收紧", "savedStatus": "supported", "supportEvidenceIds": [],
                "invalidationMatches": [match], "nextCheck": "核对产能何时投产",
            })
            self.assertEqual(support["hypothesisIndex"], 1)
            self.assertEqual(support["supportEvidenceIds"], [evidence["客户订单保持增长。"]["id"]])
            self.assertEqual(support["invalidationMatches"], [])
            self.assertEqual(support["nextCheck"], "核对原文与跟踪指标，验证该假设。")
            cited = client.get(f"{ROOT}/evidence/{evidence[paraphrase]['id']}").json()
            self.assertEqual((cited["title"], cited["url"], cited["nature"]),
                             (paraphrase, "https://news.example/articles/release", "official"))
            self.assertEqual(client.get(f"{ROOT}/theses").json(), [thesis])

            instant += timedelta(hours=1)
            repeated = client.post(f"{ROOT}/run", json={"period": "close"}).json()
            self.assertEqual(repeated["theses"][0]["hypothesisReviews"], [])
            updated = client.put(thesis_url, json={**draft, "revision": 1, "status": "challenged",
                                                  "hypotheses": list(reversed(draft["hypotheses"]))})
            self.assertEqual(updated.status_code, 200)
        with TestClient(self.make_app()) as restarted:
            self.assertEqual(restarted.get(f"{ROOT}/history/{baseline['id']}").json(), baseline)
            self.assertEqual(restarted.get(f"{ROOT}/history/{report['id']}").json(), report)
            self.assertEqual(restarted.get(f"{thesis_url}/history").json(), [updated.json(), thesis])

    def test_default_rules_match_issuer_prefixed_facts_with_or_without_source_mapping(self):
        condition = "官方公告确认产能翻倍"
        paraphrase = "正式披露：产能已增至原来的两倍"
        exact_fact = "试产已经完成"
        matching = {
            "mapped-generic": (condition, ["XNAS:MU"]),
            "mapped-name": (f"美光{paraphrase}", ["XNAS:MU"]),
            "mapped-symbol": (f"MU：{condition}", ["XNAS:MU"]),
            "unmapped-name": (f"美光{paraphrase}", []),
            "unmapped-symbol": (f"ＭＵ {paraphrase}", []),
            "unmapped-name-exact": (f"美光科技（MU）：{condition}。", []),
            "mapped-name-exact": (f"Micron Technology (MU)：{condition}", ["XNAS:MU"]),
            "mapped-symbol-paraphrase": (f"XNAS:MU {paraphrase}", ["XNAS:MU"]),
            "unmapped-symbol-exact": (f"MU：{condition}。", []),
        }
        controls = {
            "unmapped-generic": (condition, []),
            "other-mapped": (f"美光：{condition}", ["XNAS:WDC"]),
            "other-name": (f"西部数据{paraphrase}", []),
            "other-symbol": (f"WDC {paraphrase}", []),
            "other-issuer": (f"WDC：{condition}", ["XNAS:MU"]),
            "denial": ("美光否认产能已增至原来的两倍", []),
            "negative-fact": ("MU 正式披露：产能没有翻倍", []),
            "question": (f"MU {paraphrase}？", []),
            "rumor": (f"美光正式披露：{condition}", ["XNAS:MU"]),
            "other-metric": ("MU 正式披露：营收已增至原来的两倍", []),
            "third-party": ("美光正式披露：供应商产能已增至原来的两倍", []),
        }
        documents = [
            SourceDocument(id=slug, title=title, publisher="样本", url=f"https://news.example/{slug}", publishedAt=NOW,
                           kind="rumor" if slug == "rumor" else "official", source=f"rss:{slug}", instruments=assets)
            for slug, (title, assets) in {**matching, **controls, "exact-fact": (f"美光（MU）：{exact_fact}。", [])}.items()
        ]
        app = self.make_app()
        app.state.research.sources = Mock(collect=lambda now: SourceBatch(documents=documents))
        with TestClient(app) as client:
            response = client.post(f"{ROOT}/theses", json={
                "title": "美光供给", "instruments": ["XNAS:MU"], "status": "supported",
                "hypotheses": [{"text": "供给继续收紧", "status": "supported", "invalidation": [condition, exact_fact]}],
            })
            self.assertEqual(response.status_code, 201)
            response = client.post(f"{ROOT}/run", json={"period": "close"})
            self.assertEqual(response.status_code, 201)
            report = response.json()
            self.assertEqual(report["method"], "rules")
            evidence = {item["source"]: item["id"] for item in report["evidence"] if item["source"].startswith("rss:")}
            self.assertEqual(set(evidence), {item.source for item in documents})
            review, = report["theses"]
            hypothesis, = review["hypothesisReviews"]
            self.assertNotIn(evidence["rss:other-issuer"], review["evidenceIds"])
            self.assertEqual((hypothesis["text"], hypothesis["savedStatus"]), ("供给继续收紧", "supported"))
            self.assertEqual({claim["text"]: set(claim["evidenceIds"]) for claim in hypothesis["invalidationMatches"]}, {
                condition: {evidence[f"rss:{slug}"] for slug in matching},
                exact_fact: {evidence["rss:exact-fact"]},
            })

    def test_report_matches_disclosure_variants_by_issuer_and_magnitude(self):
        condition = "官方公告确认产能翻倍"
        issuers = {
            "XNAS:MU": ("美光", "MU", "美光科技"),
            "XNAS:WDC": ("西部数据", "WDC", "Western Digital"),
        }
        cases = [
            (asset, f"{prefix}{fact}", doubles)
            for asset, (name, ticker, full_name) in issuers.items()
            for prefix in (f"{name}确认:", f"{ticker} 确认:", f"{full_name}(Nasdaq: {ticker})正式披露:",
                           f"{ticker} 正式确认，")
            for fact, doubles in (("产能已增至原来的两倍", True), ("生产能力已经增长一倍", True),
                                  ("产能已增至原来的1.5倍", False), ("产能已增至原来的三倍", False))
        ]
        documents = [
            SourceDocument(id=f"release-{index}", title=title, publisher="样本",
                           url=f"https://news.example/release-{index}", publishedAt=NOW,
                           kind="official", source="rss:official", instruments=[])
            for index, (_, title, _) in enumerate(cases)
        ]
        app = self.make_app()
        app.state.research.sources = Mock(collect=lambda now: SourceBatch(documents=documents))
        with TestClient(app) as client:
            thesis_ids = {}
            for asset, (name, _, _) in issuers.items():
                created = client.post(f"{ROOT}/theses", json={
                    "title": f"{name}供给", "instruments": [asset], "status": "supported",
                    "hypotheses": [{"text": "供给继续收紧", "status": "supported", "invalidation": [condition]}],
                })
                self.assertEqual(created.status_code, 201)
                thesis_ids[asset] = created.json()["id"]
            response = client.post(f"{ROOT}/run", json={"period": "close"})
            self.assertEqual(response.status_code, 201)
            report = response.json()
        self.assertEqual(report["method"], "rules")
        reviews = {review["thesisId"]: review for review in report["theses"]}
        citations = {}
        for asset, thesis_id in thesis_ids.items():
            hypothesis, = reviews[thesis_id]["hypothesisReviews"]
            match, = hypothesis["invalidationMatches"]
            self.assertEqual((hypothesis["savedStatus"], match["text"]), ("supported", condition))
            citations[asset] = set(match["evidenceIds"])
        evidence = {item["title"]: item["id"] for item in report["evidence"] if item["source"] == "rss:official"}
        for asset, title, doubles in cases:
            with self.subTest(asset=asset, title=title):
                self.assertEqual({scope for scope, ids in citations.items() if evidence[title] in ids},
                                 {asset} if doubles else set())

    def test_report_keeps_same_title_releases_in_separate_three_day_windows(self):
        title = "美光确认：产能已增至原来的两倍"
        condition = "官方公告确认产能翻倍"
        times = [NOW.replace(day=day, hour=22) for day in (7, 9, 11)]
        releases = [
            SourceDocument(id=f"mu-{at.day}", title=title, publisher="美光", url=f"https://news.example/mu-{at.day}",
                           publishedAt=at - timedelta(hours=2), kind="official", source="rss:official", instruments=[])
            for at in times
        ]
        instant = times[0]

        def app_with_feed():
            app = self.make_app()
            app.state.research.now = lambda: instant
            app.state.research.sources = Mock(collect=lambda now: SourceBatch(documents=[
                release for release in releases if release.publishedAt <= now
            ]))
            return app

        reports = []
        with TestClient(app_with_feed()) as client:
            created = client.post(f"{ROOT}/theses", json={
                "title": "美光供给", "instruments": ["XNAS:MU"], "status": "supported",
                "hypotheses": [{"text": "供给继续收紧", "status": "supported", "invalidation": [condition]}],
            })
            self.assertEqual(created.status_code, 201)
            for instant, release in zip(times, releases):
                with self.subTest(day=instant.day):
                    response = client.post(f"{ROOT}/run", json={"period": "close"})
                    self.assertEqual(response.status_code, 201)
                    report = response.json()
                    reports.append(report)
                    item, = [row for row in report["evidence"] if row["url"] == str(release.url)]
                    review, = report["theses"][0]["hypothesisReviews"]
                    self.assertEqual(review["savedStatus"], "supported")
                    self.assertEqual(review["invalidationMatches"], [{"text": condition, "evidenceIds": [item["id"]]}])

        first, middle, late = [[event for event in report["events"] if event["title"] == title] for report in reports]
        first_group, = first
        middle_group, = middle
        new_group, original_group = late
        self.assertEqual(original_group["id"], middle_group["id"])
        self.assertEqual(original_group["id"], first_group["id"])
        self.assertNotEqual(new_group["id"], original_group["id"])
        self.assertEqual({item["url"] for item in original_group["evidence"]}, {str(release.url) for release in releases[:2]})
        self.assertEqual([item["url"] for item in new_group["evidence"]], [str(releases[2].url)])

        instant += timedelta(days=1)
        with TestClient(app_with_feed()) as client:
            response = client.post(f"{ROOT}/run", json={"period": "close"})
            self.assertEqual(response.status_code, 201)
            repeated = response.json()
            self.assertEqual(repeated["theses"][0]["hypothesisReviews"], [])
            self.assertEqual(repeated["theses"][0]["evidenceIds"], [])
            groups = [event for event in repeated["events"] if event["title"] == title]
            self.assertEqual([event["id"] for event in groups], [new_group["id"], original_group["id"]])
            events = client.get(f"{ROOT}/events", params={"q": title}).json()
            self.assertEqual({event["id"] for event in events}, {new_group["id"], original_group["id"]})
            archived = {item["url"]: item for item in repeated["evidence"] if item["source"] == "rss:official"}
            for original, observed, release in zip(reports, times, releases):
                item = archived[str(release.url)]
                self.assertEqual(datetime.fromisoformat(item["observedAt"]), observed)
                self.assertEqual(client.get(f"{ROOT}/evidence/{item['id']}").json(), item)
                self.assertEqual(client.get(f"{ROOT}/history/{original['id']}").json(), original)
            self.assertEqual(client.get(f"{ROOT}/theses").json(), [created.json()])

    def test_official_version_of_original_link_does_not_move_event_window(self):
        title = "美光确认：产能已增至原来的两倍"
        first_at = NOW.replace(day=7, hour=22)
        boundary = first_at + timedelta(days=3)
        later = boundary + timedelta(seconds=1)
        original = "https://news.example/original"
        new_link = "https://news.example/new"
        releases = [SourceDocument(id=source, title=title, publisher="样本", url=url, publishedAt=at,
                                   kind=nature, source=f"rss:{source}", instruments=[])
                    for source, url, at, nature in (("report", original, first_at, "report"),
                                                    ("official", original, boundary, "official"),
                                                    ("new", new_link, later, "official"))]

        def collect(at):
            app = self.make_app()
            app.state.research.now = lambda: at
            app.state.research.sources = Mock(collect=lambda now: SourceBatch(documents=[
                release for release in releases if release.publishedAt <= now
            ]))
            with TestClient(app) as client:
                response = client.post(f"{ROOT}/run", json={"period": "close"})
                self.assertEqual(response.status_code, 201)
                return [event for event in response.json()["events"] if event["title"] == title]

        before, = collect(first_at)
        deduplicated, = collect(boundary)
        self.assertEqual(deduplicated["id"], before["id"])
        self.assertEqual([(item["url"], item["nature"]) for item in deduplicated["evidence"]], [(original, "official")])
        newer, older = collect(later)
        self.assertEqual((older["id"], older["evidence"]), (before["id"], deduplicated["evidence"]))
        self.assertNotEqual(newer["id"], before["id"])
        self.assertEqual([item["url"] for item in newer["evidence"]], [new_link])

    def test_recollecting_only_oldest_evidence_preserves_legacy_event_ownership(self):
        title = "公司正式披露：产能已增至原来的两倍"
        releases = [
            SourceDocument(id=f"rolling-{day}", title=title, publisher="美光", url=f"https://news.example/rolling-{day}",
                           publishedAt=NOW.replace(day=day, hour=20), kind="official", source="rss:mu", instruments=["XNAS:MU"])
            for day in (7, 9, 11)
        ]
        observations = [release.publishedAt + timedelta(hours=2) for release in releases]
        evidence = [collect_news({}, SourceBatch(documents=[release]), observed)[0]
                    for release, observed in zip(releases, observations)]
        first = evidence[0]
        legacy_id = key("event", "公司正式披露产能已增至原来的两倍", releases[0].publishedAt.date(), False)
        legacy_event = FinancialEvent(
            id=legacy_id, title=title, firstSeenAt=observations[0], lastSeenAt=observations[-1],
            publishedAt=releases[-1].publishedAt, nature="official", evidence=evidence, instruments=["XNAS:MU"],
            **EVENT_CONCLUSION,
        )
        with ResearchStore(self.database).connect() as db:
            db.execute("DROP TABLE financial_event_analysis")
            db.execute("INSERT INTO financial_event VALUES (?, ?, ?)",
                       (legacy_id, legacy_event.publishedAt.isoformat(timespec="microseconds"),
                        legacy_event.model_dump_json(exclude={"analysis", "analysisPending"})))
            db.executemany("INSERT INTO research_evidence VALUES (?, ?)", [(item.id, item.model_dump_json()) for item in evidence])
        self.assertEqual(ResearchStore(self.database, read_only=True).events(), [legacy_event])

        for day in (12, 13):
            with self.subTest(day=day):
                app = self.make_app()
                app.state.research.now = lambda: NOW.replace(day=day, hour=22)
                app.state.research.sources = Mock(collect=lambda now: SourceBatch(documents=releases[:1]))
                with TestClient(app) as client:
                    response = client.post(f"{ROOT}/run", json={"period": "close"})
                    self.assertEqual(response.status_code, 201, response.text)
                    group, = [event for event in response.json()["events"] if event["title"] == title]
                    self.assertEqual(group["id"], legacy_id)
                    self.assertEqual(group["firstSeenAt"], legacy_event.model_dump(mode="json")["firstSeenAt"])
                    self.assertEqual({field: group[field] for field in EVENT_CONCLUSION}, EVENT_CONCLUSION)
                    self.assertIsNone(group["analysis"])
                    self.assertEqual(group["evidence"], [item.model_dump(mode="json") for item in evidence])
                    all_events = client.get(f"{ROOT}/events", params={"instrument": "XNAS:MU"}).json()
                    owners = [event["id"] for event in all_events if any(item["id"] == first.id for item in event["evidence"])]
                    self.assertEqual(owners, [legacy_id])
                    self.assertEqual(client.get(f"{ROOT}/evidence/{first.id}").json(), first.model_dump(mode="json"))

    def test_recollected_event_keeps_analysis_after_it_leaves_the_model_window(self):
        documents = [SourceDocument(id="original", title="美光调整产能计划", publisher="美光", url="https://news.example/mu",
                                    publishedAt=NOW, kind="official", source="rss:mu", instruments=["XNAS:MU"])]
        item, = collect_news({}, SourceBatch(documents=documents), NOW)
        event_id = key("event", item.id)
        documents.extend(SourceDocument(id=f"news-{offset}", title=title, publisher="样本", url=f"https://news.example/{offset}",
                                        publishedAt=NOW + timedelta(minutes=offset), kind="official", source="rss:latest", instruments=[])
                         for offset, title in enumerate(("甲公司发布财报", "政策会议结束", "乙公司更新指引", "交易所公布安排"), 90))
        instant = NOW
        windows = []

        def assess(window):
            windows.append(window)
            return [{**EVENT_CONCLUSION, "id": event_id, "evidenceIds": window[event_id]}] if event_id in window else []

        reports = []
        with self.event_client(lambda: instant, documents, assess) as client:
            for instant in (NOW, NOW + timedelta(hours=1), NOW + timedelta(hours=2)):
                response = client.post(f"{ROOT}/run", json={"period": "close"})
                self.assertEqual(response.status_code, 201, response.text)
                reports.append(response.json())

        first, repeated, later = reports
        self.assertEqual(set(windows[0]), {event_id})
        self.assertEqual(windows[1], {})
        self.assertEqual(len(windows[2]), 4)
        self.assertNotIn(event_id, windows[2])
        self.assertEqual(later["events"][4]["id"], event_id)
        original = first["events"][0]
        analysis = original["analysis"]
        self.assertEqual((analysis["revision"], analysis["reportId"], analysis["evidenceIds"]), (1, first["id"], [item.id]))
        self.assertEqual((analysis["analyzedAt"], analysis["model"]), (first["createdAt"], "local-example"))
        self.assertEqual([report["method"] for report in reports], ["local_model"] * 3)
        for report, event in ((repeated, repeated["events"][0]), (later, later["events"][4])):
            self.assertEqual({field: event[field] for field in EVENT_CONCLUSION}, EVENT_CONCLUSION)
            self.assertEqual(event["analysis"], analysis)
            self.assertFalse(event["analysisPending"])
            self.assertEqual(event["firstSeenAt"], original["firstSeenAt"])
            self.assertEqual(event["lastSeenAt"], report["createdAt"])
        with TestClient(self.make_app()) as restarted:
            current, = restarted.get(f"{ROOT}/events", params={"q": documents[0].title}).json()
            self.assertEqual(current, later["events"][4])
            self.assertEqual(restarted.get(f"{ROOT}/history/{first['id']}").json(), first)

    def test_event_analysis_keeps_last_success_until_changed_evidence_is_analyzed(self):
        title = "美光披露产能变动"
        documents = [SourceDocument(id="initial", title=title, publisher="样本", url="https://news.example/mu",
                                    publishedAt=NOW, kind="report", source="rss:report", instruments=["XNAS:MU"])]
        instant = NOW

        def assess(window):
            if instant == NOW + timedelta(hours=1):
                return None
            (event_id, refs), = window.items()
            changed = {"direction": "negative", "reasoning": "官方更新显示产能回升。"} if instant > NOW else {}
            return [{**EVENT_CONCLUSION, **changed, "id": event_id, "evidenceIds": refs}]

        with self.event_client(lambda: instant, documents, assess) as client:
            response = client.post(f"{ROOT}/run", json={"period": "close"})
            self.assertEqual(response.status_code, 201, response.text)
            first = response.json()
            original, = first["events"]
            prior_analysis = original["analysis"]
            prior_ref, = prior_analysis["evidenceIds"]

            instant += timedelta(hours=1)
            documents[0] = documents[0].model_copy(update={"id": "official", "publishedAt": instant, "kind": "official", "source": "rss:official"})
            response = client.post(f"{ROOT}/run", json={"period": "close"})
            self.assertEqual(response.status_code, 201, response.text)
            pending_report = response.json()
            pending, = pending_report["events"]
            updated_item, = pending["evidence"]
            self.assertEqual((pending_report["method"], pending["id"], pending["direction"]), ("rules", original["id"], "positive"))
            self.assertTrue(pending["analysisPending"])
            self.assertNotEqual(updated_item["id"], prior_ref)
            self.assertEqual(pending["analysis"], prior_analysis)
            self.assertIn(original["evidence"][0], pending_report["evidence"])
            self.assertEqual(client.get(f"{ROOT}/events", params={"q": title}).json(), [pending])
            self.assertEqual(client.get(f"{ROOT}/evidence/{prior_ref}").json(), original["evidence"][0])

            instant += timedelta(hours=1)
            response = client.post(f"{ROOT}/run", json={"period": "close"})
            self.assertEqual(response.status_code, 201, response.text)
            refreshed_report = response.json()
            refreshed, = refreshed_report["events"]
            self.assertEqual(refreshed["direction"], "negative")
            self.assertFalse(refreshed["analysisPending"])
            self.assertEqual(refreshed["analysis"], {
                **prior_analysis, "revision": 2, "evidenceVersion": refreshed["analysis"]["evidenceVersion"],
                "analyzedAt": refreshed_report["createdAt"], "reportId": refreshed_report["id"],
                "evidenceIds": [updated_item["id"]], "changedFields": ["direction", "reasoning", "evidenceIds"],
            })
            self.assertNotEqual(refreshed["analysis"]["evidenceVersion"], prior_analysis["evidenceVersion"])
            self.assertEqual(client.get(f"{ROOT}/history/{first['id']}").json(), first)
            self.assertEqual(client.get(f"{ROOT}/history/{pending_report['id']}").json(), pending_report)
            with client.app.state.research.store.connect() as db:
                revisions = db.execute("SELECT revision FROM financial_event_analysis WHERE event_id = ? ORDER BY revision",
                                       (original["id"],)).fetchall()
                self.assertEqual(revisions, [(1,), (2,)])

    def test_report_citations_resolve_each_version_of_the_same_legacy_evidence_id(self):
        legacy, official = self.copy_legacy_event_database()
        prior_ref, = legacy["reading"]["summary"][0]["evidenceIds"]

        def recover(window):
            (event_id, refs), = window.items()
            return [{**EVENT_CONCLUSION, "id": event_id, "evidenceIds": refs}]

        upgraded = []
        for hours, respond in ((1, lambda _: None), (2, recover)):
            instant = NOW + timedelta(hours=hours)
            with self.event_client(lambda: instant, [official], respond) as client:
                response = client.post(f"{ROOT}/run", json={"period": "close"})
                self.assertEqual(response.status_code, 201, response.text)
                upgraded.append(response.json())

        failed, restored = upgraded
        self.assertEqual((failed["method"], restored["method"]), ("rules", "local_model"))
        self.assertEqual(restored["events"][0]["analysis"]["evidenceIds"], [prior_ref])
        evidence_url = f"{ROOT}/evidence/{prior_ref}"
        with TestClient(self.make_app()) as restarted:
            for report, source, publisher in ((legacy, "rss:qa-media", "甲资料室旧稿"),
                                              (failed, "rss:qa-ir", "乙官方修订稿"),
                                              (restored, "rss:qa-ir", "乙官方修订稿")):
                with self.subTest(report_id=report["id"]):
                    archive = restarted.get(f"{ROOT}/history/{report['id']}").json()
                    item, = [item for item in archive["evidence"] if item["id"] == prior_ref]
                    self.assertEqual((item["source"], item["detail"]), (source, publisher))
                    citation = restarted.get(evidence_url, params={"reportId": archive["id"]})
                    self.assertEqual(citation.status_code, 200)
                    self.assertEqual(citation.json(), item)
            self.assertEqual(restarted.get(evidence_url).json(), legacy["evidence"][0])
            self.assertEqual(restarted.get(evidence_url, params={"reportId": "missing"}).status_code, 404)

    def test_changed_legacy_event_is_pending_until_first_model_success_even_after_restart(self):
        legacy, official = self.copy_legacy_event_database()
        original, = legacy["events"]
        official = official.model_copy(update={"publishedAt": NOW + timedelta(hours=1)})
        instant = NOW + timedelta(hours=1)
        events_url = f"{ROOT}/events"

        def assess(window):
            if instant < NOW + timedelta(hours=3):
                return None
            (event_id, refs), = window.items()
            return [{**EVENT_CONCLUSION, "direction": "negative", "id": event_id, "evidenceIds": refs}]

        pending_report = None
        for hours in (1, 2, 3):
            instant = NOW + timedelta(hours=hours)
            with self.event_client(lambda: instant, [official], assess) as client:
                if pending_report is not None:
                    self.assertEqual(client.get(events_url).json(), pending_report["events"])
                response = client.post(f"{ROOT}/run", json={"period": "close"})
                self.assertEqual(response.status_code, 201, response.text)
                report = response.json()
                event, = report["events"]
                self.assertEqual((event["id"], event["firstSeenAt"]), (original["id"], original["firstSeenAt"]))
                self.assertNotEqual(event["evidence"][0]["id"], original["evidence"][0]["id"])
                if hours < 3:
                    self.assertEqual(report["method"], "rules")
                    self.assertEqual({field: event[field] for field in EVENT_CONCLUSION}, EVENT_CONCLUSION)
                    self.assertIsNone(event["analysis"])
                    self.assertTrue(event["analysisPending"])
                    pending_report = report
                else:
                    self.assertEqual(report["method"], "local_model")
                    self.assertEqual((event["direction"], event["analysis"]["revision"]), ("negative", 1))
                    self.assertFalse(event["analysisPending"])

        with TestClient(self.make_app()) as restarted:
            self.assertEqual(restarted.get(events_url).json(), report["events"])
            self.assertEqual(restarted.get(f"{ROOT}/history/{legacy['id']}").json(), legacy)
            self.assertEqual(restarted.get(f"{ROOT}/history/{pending_report['id']}").json(), pending_report)

    def test_thesis_review_ignores_other_instrument_in_same_archived_event(self):
        first_at = NOW.replace(day=7)
        second_at = first_at + timedelta(days=1)
        outside_at = first_at + timedelta(days=4)
        title = "公司正式披露：产能已增至原来的两倍"
        condition = "官方公告确认产能翻倍"
        releases = [
            SourceDocument(id=source, title=title, publisher=asset, url=f"https://news.example/{source}",
                           publishedAt=at, kind="official", source=f"rss:{source}", instruments=[asset])
            for source, asset, at in (("mu", "XNAS:MU", first_at), ("wdc", "XNAS:WDC", second_at),
                                      ("wdc-new", "XNAS:WDC", outside_at))
        ]

        def app_at(at):
            app = self.make_app()
            app.state.research.now = lambda: at
            app.state.research.sources = Mock(collect=lambda now: SourceBatch(documents=[
                article for article in releases if article.publishedAt <= now
            ]))
            return app

        app = app_at(first_at)
        legacy_id = key("event", "公司正式披露产能已增至原来的两倍", first_at.date(), False)
        initial_evidence = collect_news({}, SourceBatch(documents=releases[:1]), first_at)
        legacy_event = FinancialEvent(
            id=legacy_id, title=title, firstSeenAt=first_at, lastSeenAt=first_at, publishedAt=first_at,
            nature="official", evidence=initial_evidence, instruments=["XNAS:MU"], horizon="待核对", reasoning="",
            counterpoint="", expectation="", nextCheck="",
        )
        with app.state.research.store.connect() as db:
            db.execute("INSERT INTO financial_event VALUES (?, ?, ?)",
                       (legacy_id, first_at.isoformat(timespec="microseconds"), legacy_event.model_dump_json()))
        with TestClient(app) as client:
            created = client.post(f"{ROOT}/theses", json={
                "title": "美光供给", "instruments": ["XNAS:MU"], "keywords": ["产能"], "status": "supported",
                "hypotheses": [{"text": "供给继续收紧", "status": "supported", "invalidation": [condition]}],
            })
            self.assertEqual(created.status_code, 201)
            first = client.post(f"{ROOT}/run", json={"period": "close"})
            self.assertEqual(first.status_code, 201)
            first_report = first.json()
            first_event, = [event for event in first_report["events"] if event["title"] == title]
            self.assertEqual(first_event["id"], legacy_id)
            mu, = first_event["evidence"]
            challenge, = first_report["theses"][0]["hypothesisReviews"]
            self.assertEqual(challenge["invalidationMatches"], [{"text": condition, "evidenceIds": [mu["id"]]}])

        requests = []

        def respond(request):
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            requests.append(payload)
            evidence = payload["evidence"][0]
            reading = {"reading": {"headline": "市场观察", "summary": [{"text": evidence["title"], "evidenceIds": [evidence["ref"]]}],
                                   "risks": [], "nextChecks": []}}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reading)}}]})

        restarted = app_at(second_at)
        restarted.state.research.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")
        transport = httpx.MockTransport(respond)
        factory = httpx.AsyncClient
        with patch("backend.research_model.httpx.AsyncClient", side_effect=lambda **kwargs: factory(transport=transport, **kwargs)):
            with TestClient(restarted) as client:
                second = client.post(f"{ROOT}/run", json={"period": "close"})
                self.assertEqual(second.status_code, 201)
                report = second.json()
                self.assertEqual(report["method"], "local_model")
                event, = [event for event in report["events"] if event["title"] == title]
                self.assertEqual(event["id"], first_event["id"])
                self.assertEqual({item["source"]: item["instruments"] for item in event["evidence"]},
                                 {"rss:mu": ["XNAS:MU"], "rss:wdc": ["XNAS:WDC"]})
                review, = report["theses"]
                self.assertEqual(review["hypothesisReviews"], [])
                self.assertEqual(review["evidenceIds"], [])
                self.assertFalse(any(signal["kind"] == "thesis" for signal in report["signals"]))
                self.assertEqual(client.get(f"{ROOT}/theses").json(), [created.json()])
        payload, = requests
        self.assertTrue(any(item["source"] == "rss:wdc" for item in payload["evidence"]))
        self.assertNotIn("hypothesisStatements", payload)

        with restarted.state.research.store.connect() as db:
            db.execute("UPDATE financial_event SET data = json_remove(data, '$.firstPublishedAt') WHERE id = ?",
                       (legacy_id,))

        with TestClient(app_at(outside_at)) as client:
            response = client.post(f"{ROOT}/run", json={"period": "close"})
            self.assertEqual(response.status_code, 201)
            current = response.json()
            older, newer = sorted((group for group in current["events"] if group["title"] == title),
                                  key=lambda group: group["publishedAt"])
            self.assertEqual(older["id"], legacy_id)
            self.assertEqual(older["evidence"], event["evidence"])
            self.assertNotEqual(newer["id"], legacy_id)
            release, = newer["evidence"]
            self.assertEqual((release["url"], release["instruments"]), (str(releases[2].url), ["XNAS:WDC"]))
            self.assertEqual(datetime.fromisoformat(release["observedAt"]), outside_at)
            review, = current["theses"]
            self.assertEqual(review["hypothesisReviews"], [])
            self.assertEqual(review["evidenceIds"], [])
            self.assertEqual(client.get(f"{ROOT}/evidence/{mu['id']}").json(), mu)
            self.assertEqual(client.get(f"{ROOT}/history/{first_report['id']}").json(), first_report)
            self.assertEqual(client.get(f"{ROOT}/history/{report['id']}").json(), report)
            self.assertEqual(client.get(f"{ROOT}/theses").json(), [created.json()])

    def test_report_reuses_local_model_for_other_paraphrases_with_scoped_citations(self):
        app = self.make_app()
        engine = app.state.research
        engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")
        condition = "库存降到十天以内"
        title = "美光披露现有库存可覆盖九日出货"
        documents = [
            SourceDocument(id=slug, title=headline, publisher="样本", url=f"https://news.example/{slug}", publishedAt=NOW,
                           kind=nature, source=f"rss:{slug}", instruments=[asset] if asset else [])
            for slug, headline, nature, asset in (
                ("release", title, "official", None),
                ("denial", "美光否认库存可覆盖九日出货", "official", "XNAS:MU"),
                ("question", "美光库存可覆盖九日出货？", "official", "XNAS:MU"),
                ("rumor", "据悉库存只够九日出货", "rumor", "XNAS:MU"),
                ("different-company", title, "official", "XNAS:WDC"),
                ("sector", "存储板块库存可覆盖九日出货", "official", None),
            )
        ]
        engine.sources = Mock(collect=lambda now: SourceBatch(documents=documents))
        requests = []

        def respond(request):
            messages = json.loads(request.content)["messages"]
            payload = json.loads(messages[1]["content"])
            requests.append(payload)
            aliases = {row["source"]: row["ref"] for row in payload["evidence"]}
            check_id, check = next((key, row) for key, row in payload["hypothesisStatements"].items() if row["text"] == condition)
            self.assertEqual(check["refs"], [aliases["rss:release"]])
            result = {"reading": {"headline": "库存观察", "summary": [], "risks": [], "nextChecks": []},
                      "hypothesisMatches": {check_id: [aliases["rss:release"]]}}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

        transport = httpx.MockTransport(respond)
        factory = httpx.AsyncClient
        with patch("backend.research_model.httpx.AsyncClient", side_effect=lambda **kwargs: factory(transport=transport, **kwargs)):
            with TestClient(app) as client:
                created = client.post(f"{ROOT}/theses", json={
                    "title": "美光库存", "instruments": ["XNAS:MU"], "status": "supported",
                    "hypotheses": [{"text": "库存依然充足", "status": "supported", "invalidation": [condition]}],
                })
                self.assertEqual(created.status_code, 201)
                response = client.post(f"{ROOT}/run", json={"period": "close"})
                self.assertEqual(response.status_code, 201)
                report = response.json()
                self.assertEqual(report["method"], "local_model")
                review, = report["theses"]
                hypothesis, = review["hypothesisReviews"]
                citation = next(item for item in report["evidence"] if item["source"] == "rss:release")
                self.assertEqual(hypothesis["invalidationMatches"], [{"text": condition, "evidenceIds": [citation["id"]]}])
                signal = next(item for item in report["signals"] if item["kind"] == "thesis")
                self.assertIn("重新评估主题判断", signal["detail"])
                self.assertEqual(signal["evidenceIds"][0], citation["id"])
                self.assertEqual(client.get(f"{ROOT}/theses").json(), [created.json()])
        self.assertEqual(len(requests), 1)

    def test_import_preview_matches_saved_rows_and_never_mutates_the_ledger(self):
        with TestClient(self.make_app()) as client:
            path = f"{ROOT}/portfolio"
            original = {"instrumentId": "XNAS:MU", "quantity": 2, "entryPrice": 80, "sector": "科技", "leverage": 2}
            client.put(path + "/positions", json=original).raise_for_status()
            client.put(path + "/positions", json={"instrumentId": "XNYS:IBM", "quantity": 1}).raise_for_status()
            before = client.get(path).raise_for_status()
            self.assertEqual(before.headers["cache-control"], "no-store")
            request = {"csv": "\ufeffinstrumentId,quantity,entryPrice\nXNAS:MU,5,\nCRYPTO:BTC-USDT,0.1,60000\nXNYS:IBM,1,"}
            preview = client.post(path + "/import/preview", json=request).raise_for_status()
            self.assertEqual(preview.headers["cache-control"], "no-store")
            revision, rows = preview.json()["revision"], preview.json()["rows"]
            self.assertEqual(revision, before.json()["revision"])
            self.assertEqual([row["action"] for row in rows], ["update", "add", "unchanged"])
            self.assertEqual(rows[0]["before"], {**original, "thesisId": None})
            self.assertEqual(rows[0]["after"], {**original, "quantity": 5, "entryPrice": None, "thesisId": None})
            self.assertIsNone(rows[1]["before"])
            self.assertEqual(rows[1]["currency"], "USDT")
            after = client.get(path).json()
            for field in ("revision", "positions", "operations"):
                self.assertEqual(before.json()[field], after[field])
            actual = client.post(path + f"/import?revision={revision}", json=request).raise_for_status().json()
            self.assertEqual(actual, [row["after"] for row in rows])
            self.assertEqual(client.get(path).json()["revision"], revision + 2)

    def test_import_preview_checks_invalid_rows_and_rejects_stale_confirmation(self):
        with TestClient(self.make_app()) as client:
            path = f"{ROOT}/portfolio"
            bad = {"csv": "instrumentId,quantity\nXNAS:MU,1\nXNAS:MU,2"}
            for endpoint in ("/import/preview", "/import"):
                invalid = client.post(path + endpoint, json=bad)
                self.assertEqual((invalid.status_code, invalid.json()["detail"]), (422, "portfolio_csv_row:3"))
            body = {"csv": "instrumentId,quantity\nXNAS:MU,8\nXNAS:QQQ,3"}
            revision = client.post(path + "/import/preview", json=body).raise_for_status().json()["revision"]
            client.put(path + "/positions", json={"instrumentId": "XNAS:MU", "quantity": 1}).raise_for_status()
            stale = client.post(path + f"/import?revision={revision}", json=body)
            self.assertEqual((stale.status_code, stale.json()["detail"]), (409, "portfolio_changed"))
            portfolio = client.get(path).json()
            self.assertEqual(portfolio["revision"], 1)
            self.assertEqual([(row["instrumentId"], row["quantity"]) for row in portfolio["positions"]], [("XNAS:MU", 1)])

    def test_portfolio_csv_recovers_escaped_sector_names_without_changing_the_position(self):
        with TestClient(self.make_app()) as client:
            position = {"instrumentId": "XNAS:MU", "quantity": 1.25, "sector": '=行业, "科技"'}
            client.put(f"{ROOT}/portfolio/positions", json=position).raise_for_status()
            body = ("\ufeffinstrumentId,quantity,entryPrice,sector,leverage,thesisId\r\n"
                    "XNAS:MU,1.25,,\"'=行业, \"\"科技\"\"\",1,\r\n"
                    "ARCX:SPY,2,,\"''基金\",1,\r\n")
            preview = client.post(f"{ROOT}/portfolio/import/preview", json={"csv": body}).raise_for_status().json()
            self.assertEqual(preview["rows"][0]["action"], "unchanged")
            self.assertEqual(preview["rows"][0]["after"]["sector"], position["sector"])
            self.assertEqual(preview["rows"][1]["after"]["sector"], "'基金")
            self.assertEqual(len(client.get(f"{ROOT}/portfolio").json()["positions"]), 1)

    def test_invalid_csv_is_atomic_and_samples_have_separate_portfolio(self):
        with TestClient(self.make_app()) as client:
            bad = {"csv": "instrumentId,quantity\nXNAS:AAPL,2\nXNAS:INVALID,3"}
            self.assertEqual(client.post(f"{ROOT}/portfolio/import", json=bad).status_code, 422)
            self.assertEqual(client.get(f"{ROOT}/portfolio").json()["positions"], [])
            good = {"csv": "instrumentId,quantity,sector,leverage\nXNAS:MU,2,科技,2\nCRYPTO:BTC-USDT,0.1,加密货币,1"}
            self.assertEqual(client.post(f"{ROOT}/portfolio/import", json=good).status_code, 200)
            self.assertEqual(client.post(f"{ROOT}/run", json={}).status_code, 201)
            report = client.get(f"{ROOT}/portfolio").json()["analysis"]
            self.assertEqual(report["byCurrency"], {})
            self.assertEqual(report["demoPositionCount"], 2)
            self.assertEqual(set(report["demoByCurrency"]), {"USD", "USDT"})
            self.assertIn("ratesUp", report["demoByCurrency"]["USD"]["scenarioImpacts"])
            self.assertEqual(client.delete(f"{ROOT}/portfolio/positions/XNAS:MU").status_code, 204)
            self.assertEqual(client.delete(f"{ROOT}/portfolio/positions/XNAS:MU").status_code, 404)

    def test_csv_updates_quantity_and_only_resets_explicitly_blank_fields(self):
        with TestClient(self.make_app()) as client:
            thesis = client.post(f"{ROOT}/theses", json={
                "title": "存储研究", "hypotheses": [{"text": "核对增长"}],
            }).raise_for_status().json()
            original = {"instrumentId": "XNAS:MU", "quantity": 2, "entryPrice": 80,
                        "sector": "科技", "leverage": 3, "thesisId": thesis["id"]}
            client.put(f"{ROOT}/portfolio/positions", json=original).raise_for_status()
            path = f"{ROOT}/portfolio/import"
            updated = client.post(path, json={"csv": "instrumentId,quantity\nXNAS:MU,5\nXNYS:IBM,1"}).raise_for_status().json()
            self.assertEqual(updated, [{**original, "quantity": 5}, {"instrumentId": "XNYS:IBM", "quantity": 1,
                             "entryPrice": None, "sector": "未分类", "leverage": 1, "thesisId": None}])
            bad = client.post(path, json={"csv": "instrumentId,quantity\nXNAS:MU,6\nXNYS:IBM,invalid"})
            self.assertEqual(bad.status_code, 422)
            self.assertEqual(client.get(f"{ROOT}/portfolio").json()["positions"], updated)

            cleared = client.post(path, json={
                "csv": "instrumentId,quantity,entryPrice,thesisId,sector,leverage\nXNAS:MU,7, , , , ",
            }).raise_for_status().json()
            self.assertEqual(cleared, [{**updated[1], "instrumentId": "XNAS:MU", "quantity": 7}])
            self.assertEqual(client.get(f"{ROOT}/portfolio").json()["positions"], [cleared[0], updated[1]])

    def test_forecast_freezes_baseline_and_price_replay_is_available(self):
        with TestClient(self.make_app()) as client:
            result = client.post(f"{ROOT}/lab/predictions", json={"instrumentId": "XNAS:MU", "horizon": 5,
                                                                      "direction": "bullish", "probability": 0.65})
            self.assertEqual(result.status_code, 201)
            self.assertEqual(result.json()["prediction"]["baselineDate"], "2026-11-30")
            self.assertEqual(result.json()["prediction"]["predictionType"], "direction")
            self.assertEqual(result.json()["status"], "pending")
            self.assertIsNone(result.json()["evaluation"])
            lab = client.get(f"{ROOT}/lab").json()
            self.assertEqual(lab["statistics"]["sampleCount"], 0)
            self.assertEqual(lab["demoStatistics"]["sampleCount"], 1)
            backtest = client.get(f"{ROOT}/lab/backtest", params={"instrument": "XNAS:MU", "lookback": 2}).json()
            self.assertGreater(backtest["sampleCount"], 0)
            self.assertTrue(all(row["signalDate"] < row["entryDate"] < row["endDate"] for row in backtest["samples"]))

    def test_premarket_prediction_scores_target_and_post_publication_execution_separately(self):
        with TestClient(self.make_prediction_gap_app()) as client:
            draft = {"instrumentId": "XNAS:MU", "horizon": 1, "direction": "bullish", "probability": 0.75, "feeBpsPerSide": 25}
            self.assertEqual(client.post(f"{ROOT}/lab/predictions", json={**draft, "feeBpsPerSide": -1}).status_code, 422)
            record = client.post(f"{ROOT}/lab/predictions", json=draft).raise_for_status().json()
            short = client.post(f"{ROOT}/lab/predictions", json={**draft, "direction": "bearish"}).raise_for_status().json()
            prediction = record["prediction"]
            path = f"{ROOT}/lab/predictions/{prediction['id']}"
            self.assertEqual((prediction["baselineDate"], prediction["baselineClose"], prediction["feeBpsPerSide"]),
                             ("2026-12-01", 100, 25))
            self.assertEqual(prediction["window"], {
                "firstDate": "2026-12-02", "firstOpenAt": "2026-12-02T14:30:00Z",
                "endDate": "2026-12-02", "endAt": "2026-12-02T21:00:00Z",
            })
            self.prediction_now = NOW.replace(hour=21, minute=19, second=59)
            self.assertEqual(client.get(path).json()["status"], "pending")
            self.prediction_now += timedelta(seconds=1)
            self.assertEqual(client.get(path).json()["status"], "missing_history")

            source = self.prediction_source
            for next_source, baseline, status in (
                ("other-source", 100, "source_changed"), (source, 99, "baseline_revised"), (source, 100, "evaluated"),
            ):
                self.prediction_now += timedelta(minutes=1)
                self.prediction_source, self.prediction_baseline = next_source, baseline
                client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()
                result = client.get(path).raise_for_status().json()
                self.assertEqual(result["status"], status)
                self.assertEqual(result["prediction"], prediction)
                if status != "evaluated":
                    self.assertIsNone(result["evaluation"])

            outcome = result["evaluation"]
            self.assertTrue(outcome["hit"])
            self.assertEqual((outcome["entryClose"], outcome["endClose"], outcome["returnRatio"], outcome["brierScore"]),
                             (100, 108, 0.08, 0.0625))
            simulation = outcome["simulation"]
            self.assertEqual((simulation["entryPrice"], simulation["grossReturnRatio"]), (120, -0.10))
            self.assertAlmostEqual(simulation["feeRatio"], 0.00475)
            self.assertAlmostEqual(simulation["netReturnRatio"], -0.10475)
            short_id = short["prediction"]["id"]
            short_outcome = client.get(f"{ROOT}/lab/predictions/{short_id}").json()["evaluation"]
            self.assertFalse(short_outcome["hit"])
            self.assertAlmostEqual(short_outcome["simulation"]["netReturnRatio"], 0.09525)

        with TestClient(self.make_app()) as restarted:
            self.assertEqual(restarted.get(path).raise_for_status().json(), result)

    def test_refresh_status_tracks_latest_report_in_scope_and_ignores_failed_runs(self):
        app = self.make_app()
        store = app.state.research.store
        with TestClient(app) as client:
            empty = {"reportId": None, "runningPeriod": None, "freshnessCheckedAt": "2026-12-02T16:00:00Z", "markStatuses": {}}
            self.assertEqual(client.get(f"{ROOT}/status").json(), empty)
            self.assertEqual(client.get(f"{ROOT}/status?period=unknown").status_code, 422)

            ids = {}
            for period in ("close", "intraday", "close"):
                response = client.post(f"{ROOT}/run", json={"period": period})
                self.assertEqual(response.status_code, 201, response.text)
                ids[period] = response.json()["id"]
                self.assertEqual(client.get(f"{ROOT}/status").json(), {**empty, "reportId": ids[period]})

            failed = store.claim("close", NOW, None, None)
            store.finish(failed, NOW + timedelta(minutes=1), status="failed", reason="research_failed")
            runs = client.get(f"{ROOT}/runs").json()
            self.assertEqual((runs[0]["id"], runs[0]["status"]), (failed.id, "failed"))
            self.assertEqual(runs[1]["id"], ids["close"])
            self.assertEqual(client.get(f"{ROOT}/status").json(), {**empty, "reportId": ids["close"]})
            for period, report_id in ids.items():
                self.assertEqual(client.get(f"{ROOT}/status", params={"period": period}).json(), {**empty, "reportId": report_id})
                self.assertEqual(client.get(f"{ROOT}/overview", params={"period": period}).json()["id"], report_id)
            self.assertEqual(client.get(f"{ROOT}/status?period=weekly").json(), empty)

    def test_status_includes_the_single_active_period_across_views_and_ignores_abandoned_runs(self):
        app = self.make_app()
        engine = app.state.research
        with TestClient(app) as client:
            report = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
            engine.store.claim("intraday", NOW, None, None)
            for period, expected in (("close", report["id"]), ("weekly", None), ("intraday", None)):
                status = client.get(f"{ROOT}/status?period={period}").raise_for_status().json()
                self.assertEqual((status["reportId"], status["runningPeriod"]), (expected, "intraday"))
            engine.now = lambda: NOW + timedelta(minutes=20)
            self.assertIsNone(client.get(f"{ROOT}/status").json()["runningPeriod"])
            self.assertEqual(engine.store.runs()[0].status, "running")
            self.assertEqual(client.post(f"{ROOT}/run", json={"period": "weekly"}).status_code, 201)
            self.assertIsNone(client.get(f"{ROOT}/status").json()["runningPeriod"])

    def test_lightweight_status_updates_a_live_book_without_mutating_history(self):
        instant = NOW

        class Source(DemoPolymarket):
            name = "polymarket"

            async def markets(self, condition_id=None):
                row, = await super().markets(condition_id)
                return [{**row, "endDate": "2026-12-05T21:00:00Z"}]

            async def book(self, condition_id, asset_id):
                return Book(Decimal("0.45"), Decimal("0.55"), instant, Decimal(10), Decimal(10))

        app = self.make_app()
        engine = app.state.research
        engine.now = lambda: instant
        engine.condition = DEMO_OPEN
        markets = PredictionMarkets(Source(), now=engine.now, elapsed=lambda: instant.timestamp())
        app.dependency_overrides[get_prediction_markets] = lambda: markets

        with TestClient(app) as client:
            report = client.post(f"{ROOT}/run", json={"period": "intraday"}).raise_for_status().json()
            quote, = (mark for mark in report["marks"] if mark["category"] == "probability")
            self.assertEqual((quote["status"], quote["currentStatus"]), ("fresh", None))
            for instant, status in ((NOW, "fresh"), (NOW + timedelta(minutes=2), "fresh"),
                                    (NOW + timedelta(minutes=2, microseconds=1), "stale")):
                with self.subTest(instant=instant):
                    lightweight = client.get(f"{ROOT}/status", params={"period": "intraday"}).raise_for_status().json()
                    self.assertEqual(lightweight["reportId"], report["id"])
                    self.assertEqual(lightweight["markStatuses"], {quote["id"]: status})
                    self.assertEqual(datetime.fromisoformat(lightweight["freshnessCheckedAt"]), instant)
                    now = client.get(f"{ROOT}/overview").raise_for_status().json()
                    self.assertIn({**quote, "currentStatus": status}, now["marks"])
                    self.assertEqual(client.get(f"{ROOT}/history/{report['id']}").raise_for_status().json(), report)

    def test_overview_portfolio_and_history_show_same_close_across_holiday_and_next_open(self):
        qqq = "XNAS:QQQ"
        close_at = datetime(2026, 11, 25, 21, tzinfo=UTC)
        holiday = datetime(2026, 11, 26, 16, tzinfo=UTC)
        opens = datetime(2026, 11, 27, 14, 30, tzinfo=UTC)
        quote_at = opens + timedelta(minutes=14)
        instant = holiday
        app = self.make_app()
        engine = app.state.research
        engine.now = lambda: instant
        engine.assets = [qqq]
        snapshot = timing_snapshot(engine.instruments[qqq], "alpaca", close_at,
                                   [(date(2026, 11, 24), 100), (close_at.date(), 102)])
        engine.overview = lambda _: snapshot
        engine.intraday = lambda _: IntradayPrice(quote_at, 95.88)

        with TestClient(app) as client:
            self.assertEqual(client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": qqq, "quantity": 2}).status_code, 200)
            response = client.post(f"{ROOT}/run", json={"period": "intraday"})
            self.assertEqual(response.status_code, 201, response.text)
            archived = response.json()
            history_url = f"{ROOT}/history/{archived['id']}"
            daily = next(mark for mark in archived["marks"] if mark["id"] == qqq)
            self.assertEqual((daily["asOf"], daily["status"], daily["currentStatus"]), ("2026-11-25T21:00:00Z", "fresh", None))
            self.assertNotIn(f"{qqq}:intraday", {mark["id"] for mark in archived["marks"]})
            self.assertEqual(archived["createdAt"], "2026-11-26T16:00:00Z")

            for instant, status in ((holiday, "fresh"), (opens - timedelta(seconds=1), "fresh"), (opens, "stale")):
                with self.subTest(instant=instant):
                    home = client.get(f"{ROOT}/overview").json()
                    held = client.get(f"{ROOT}/portfolio").json()
                    mark = next(mark for mark in home["marks"] if mark["id"] == qqq)
                    position, = held["analysis"]["positions"]
                    self.assertEqual((home["id"], home["createdAt"]), (archived["id"], archived["createdAt"]))
                    self.assertEqual(datetime.fromisoformat(home["freshnessCheckedAt"]), instant)
                    self.assertEqual(home["freshnessCheckedAt"], held["freshnessCheckedAt"])
                    self.assertEqual(mark, {**daily, "currentStatus": status})
                    self.assertEqual((position["priceAt"], position["priceDate"], position["close"], position["status"]),
                                     (mark["asOf"], mark["date"], mark["value"], status))
                    self.assertTrue(position["verifiedClose"])
                    self.assertEqual(held["analysis"]["byCurrency"]["USD"]["stalePositionCount"], int(status == "stale"))
                    self.assertEqual(client.get(history_url).json(), archived)

            instant = opens + timedelta(minutes=30)
            response = client.post(f"{ROOT}/run", json={"period": "intraday"})
            self.assertEqual(response.status_code, 201, response.text)
            opening = response.json()
            opening_url = f"{ROOT}/history/{opening['id']}"
            minute = next(mark for mark in opening["marks"] if mark["id"] == f"{qqq}:intraday")
            self.assertEqual((minute["date"], minute["asOf"], minute["quality"]), ("2026-11-27", "2026-11-27T14:44:00Z", "delayed"))
            self.assertEqual(opening["reading"]["headline"], "QQQ 盘中下跌 6.00%")
            self.assertEqual(opening["reading"]["summary"][0]["evidenceIds"], [minute["evidenceId"]])
            self.assertEqual(engine.store.snapshots(opening["id"])[qqq], engine.store.snapshots(archived["id"])[qqq])
            for instant, status in ((instant, "fresh"), (instant + timedelta(minutes=5), "stale")):
                with self.subTest(instant=instant):
                    home = client.get(f"{ROOT}/overview").json()
                    displayed = next(mark for mark in home["marks"] if mark["id"] == f"{qqq}:intraday")
                    self.assertEqual(displayed, {**minute, "currentStatus": status})
                    self.assertEqual(client.get(opening_url).json(), opening)
            self.assertEqual(client.get(history_url).json(), archived)

    def test_model_publishes_only_evidence_backed_percentages_and_separates_judgments(self):
        app = self.make_app()
        engine = app.state.research
        asset = "XNAS:QQQ"
        engine.assets = [asset]
        engine.overview = lambda _: timing_snapshot(engine.instruments[asset], "alpaca", datetime(2026, 12, 1, 21, tzinfo=UTC),
                                                     [(date(2026, 11, 30), 100), (date(2026, 12, 1), 106)])
        engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")
        app.dependency_overrides[get_prediction_markets] = lambda: PredictionMarkets(SimpleNamespace(name="polymarket"))
        wrong = "美光毛利率提高十个百分点。"
        judgment = "因市场风险偏好改善，QQQ 可能继续走强。"
        valid = "QQQ 有一笔完整收盘证据。"

        def respond(request):
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            price, = payload["evidence"]
            refs = [price["ref"]]
            if "items" in payload:
                self.assertNotIn(wrong, json.dumps(payload["items"], ensure_ascii=False))
                self.assertTrue(all(item["refs"] == refs for item in payload["items"]))
                self.assertFalse(next(item for item in payload["items"] if item["id"] == "summary2")["editable"])
                return httpx.Response(200, json={"choices": [{"message": {"content": '{"edits":[]}'}}]})
            facts = payload.get("numericFacts", [])
            selected = {"text": "QQQ 单日收益 6%。", "evidenceIds": refs, "factRef": facts[0]["ref"]} if facts else None
            summary = [{"text": text, "evidenceIds": refs} for text in (wrong, valid, judgment)]
            if selected:
                summary.append(selected)
            answer = {"reading": {"headline": wrong, "summary": summary, "risks": [], "nextChecks": []}}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

        factory = httpx.AsyncClient
        with (patch("backend.research_model.httpx.AsyncClient",
                    side_effect=lambda **kw: factory(transport=httpx.MockTransport(respond), **kw)), TestClient(app) as client):
            report = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
            self.assertNotIn(wrong, json.dumps(report["reading"], ensure_ascii=False))
            self.assertEqual(report["method"], "local_model")
            self.assertEqual([row["text"] for row in report["reading"]["pendingJudgments"]], [judgment])
            plain, numeric = report["reading"]["summary"]
            self.assertEqual(plain["text"], valid)
            fact = numeric["numericFact"]
            self.assertEqual((fact["subject"], fact["metric"], fact["unit"], fact["endDate"]),
                             (asset, "daily_return", "%", "2026-12-01"))
            self.assertAlmostEqual(fact["value"], 6)
            self.assertEqual(numeric["evidenceIds"], [report["marks"][0]["evidenceId"]])
            self.assertEqual(client.get(f"{ROOT}/history/{report['id']}").raise_for_status().json(), report)

    def test_model_overview_anchors_intraday_state_to_the_delayed_quote(self):
        app = self.make_app()
        engine = app.state.research
        engine.assets = ["XNAS:QQQ", "CRYPTO:BTC-USD"]
        prior_closes = [(date(2026, 11, 30), 100), (date(2026, 12, 1), 102)]
        snapshots = {asset: timing_snapshot(engine.instruments[asset], source, through, prior_closes)
                     for asset, source, through in (
                         ("XNAS:QQQ", "alpaca", datetime(2026, 12, 1, 21, tzinfo=UTC)),
                         ("CRYPTO:BTC-USD", "coinbase", datetime(2026, 12, 2, tzinfo=UTC)),
                     )}
        engine.overview = snapshots.__getitem__
        engine.intraday = lambda _: IntradayPrice(NOW - timedelta(minutes=16), 95.88)
        engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")

        def respond(request):
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            if "items" in payload:
                self.assertEqual([row["title"] for row in payload["evidence"]], ["QQQ 盘中（延迟）"])
                return httpx.Response(200, json={"choices": [{"message": {"content": '{"edits":[]}'}}]})
            self.assertIn("前收盘基准", payload["question"])
            minute = next(item for item in payload["evidence"] if item["title"] == "QQQ 盘中（延迟）")
            self.assertIn("2026-12-02 15:44 UTC", minute["detail"])
            answer = {"reading": {"headline": "科技股与比特币同向上涨", "summary": [
                {"text": "QQQ 盘中回落。", "evidenceIds": [minute["ref"]]},
            ], "risks": [], "nextChecks": []}}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

        factory = httpx.AsyncClient
        transport = httpx.MockTransport(respond)
        with (patch("backend.research_model.httpx.AsyncClient", side_effect=lambda **kwargs: factory(transport=transport, **kwargs)),
              TestClient(app) as client):
            response = client.post(f"{ROOT}/run", json={"period": "intraday"})
            self.assertEqual(response.status_code, 201, response.text)
            report = response.json()
            self.assertEqual(report["method"], "local_model")
            self.assertEqual((report["statusLabel"], report["dailyStatusLabel"]), ("QQQ 盘中下跌", "风险偏好回升待确认"))
            self.assertEqual(report["reading"]["headline"], "QQQ 盘中下跌 6.00%")
            minute = next(mark for mark in report["marks"] if mark["id"] == "XNAS:QQQ:intraday")
            self.assertEqual(report["reading"]["summary"][0]["evidenceIds"], [minute["evidenceId"]])

    def test_early_close_archive_checks_quote_freshness_when_the_model_returns(self):
        qqq = "XNAS:QQQ"
        quote_at = datetime(2025, 11, 28, 18, tzinfo=UTC)
        cutoff = quote_at + timedelta(minutes=20)
        before = cutoff - timedelta(seconds=1)
        close_at = datetime(2025, 11, 26, 21, tzinfo=UTC)
        instant = before
        app = self.make_app()
        engine = app.state.research
        engine.now = lambda: instant
        engine.assets = [qqq]
        snapshot = timing_snapshot(engine.instruments[qqq], "alpaca", close_at,
                                   [(date(2025, 11, 25), 123), (close_at.date(), 125)])
        engine.overview = lambda _: snapshot
        engine.intraday = lambda _: IntradayPrice(quote_at, 117.5)
        engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")

        def respond(request):
            nonlocal instant
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            minute = next(item for item in payload["evidence"] if item["title"] == "QQQ 盘中（延迟）")
            if "items" in payload:
                self.assertTrue(all(item["refs"] == [minute["ref"]] for item in payload["items"]))
                instant = returned_at
                return httpx.Response(200, json={"choices": [{"message": {"content": '{"edits":[]}'}}]})
            answer = {"reading": {"headline": "QQQ 盘中下跌", "summary": [
                {"text": "18:00 UTC 的 QQQ 延迟分钟线较前收盘下跌。", "evidenceIds": [minute["ref"]]},
            ], "risks": [], "nextChecks": []}}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

        factory = httpx.AsyncClient
        transport = httpx.MockTransport(respond)
        reports = []
        with (patch("backend.research_model.httpx.AsyncClient", side_effect=lambda **kwargs: factory(transport=transport, **kwargs)),
              TestClient(app) as client):
            for returned_at, status, headline in ((before, "fresh", "QQQ 盘中下跌 6.00%"),
                                                  (cutoff, "stale", "等待可比较的市场证据")):
                instant = before
                response = client.post(f"{ROOT}/run", json={"period": "intraday"})
                self.assertEqual(response.status_code, 201, response.text)
                report = response.json()
                reports.append(report)
                self.assertEqual(report["method"], "local_model")
                self.assertEqual(datetime.fromisoformat(report["createdAt"]), returned_at)
                self.assertEqual(report["reading"]["headline"], headline)
                marks = {mark["id"]: mark for mark in report["marks"]}
                daily, minute = marks[qqq], marks[f"{qqq}:intraday"]
                self.assertEqual((daily["asOf"], daily["status"]), ("2025-11-26T21:00:00Z", status))
                self.assertEqual((minute["asOf"], minute["status"], minute["currentStatus"]),
                                 ("2025-11-28T18:00:00Z", status, None))
                self.assertEqual(report["reading"]["summary"][0]["evidenceIds"], [minute["evidenceId"]])
                home = client.get(f"{ROOT}/overview").json()
                self.assertEqual(home["freshnessCheckedAt"], report["createdAt"])
                self.assertIn({**minute, "currentStatus": status}, home["marks"])

            quote_evidence = []
            for report in reports:
                history = client.get(f"{ROOT}/history/{report['id']}").json()
                self.assertEqual(history, report)
                ref, = history["reading"]["summary"][0]["evidenceIds"]
                citation = client.get(f"{ROOT}/evidence/{ref}", params={"reportId": history["id"]})
                self.assertEqual(citation.status_code, 200, citation.text)
                evidence = citation.json()
                self.assertEqual(evidence["observedAt"], "2025-11-28T18:00:00Z")
                quote_evidence.append(evidence)
            before_evidence, expired_evidence = quote_evidence
            self.assertEqual(before_evidence, expired_evidence)

    def test_delayed_intraday_prices_and_prediction_evaluation_use_separate_bars(self):
        instant = NOW
        provider = AlpacaUsEquityProvider("sample-key", "sample-secret", clock=lambda: instant)
        calls = []

        def upstream(method, url, *, fields, **kwargs):
            calls.append(fields.copy())
            if fields["timeframe"] == "1Min":
                bars = [{"t": "2026-12-02T15:43:00Z", "c": 104}, {"t": "2026-12-02T15:44:00Z", "c": 200}]
            else:
                bars = [{"t": f"2026-12-{day:02}T05:00:00Z", "o": close, "c": close,
                         "l": close, "h": close, "v": 100}
                        for day, close in ((1, 100), (2, 106), (3, 110), (4, 112), (7, 115)) if day <= instant.day]
            return Mock(status=200, json=lambda: {"bars": {"QQQ": bars}, "next_page_token": None})

        provider._http.request = upstream
        with patch.dict("os.environ", {"RICHMAN_RESEARCH_INSTRUMENTS": "XNAS:QQQ"}):
            app = create_app(provider=provider, research_store=ResearchStore(self.database))
        app.state.research.now = lambda: instant
        series = "CPIAUCSL"

        def collect(now):
            observation = MacroPoint(date=date(2026, 11, 1), value=320 if now.day < 3 else 321,
                                     vintageDate=now.date() - timedelta(days=1))
            return SourceBatch(macro=[_series(series, [observation])],
                               statuses=[SourceMeta(source=f"fred:{series}", status="fresh", fetchedAt=now, through=None)])

        app.state.research.sources = Mock(collect=collect)
        with TestClient(app) as client:
            prediction = client.post(f"{ROOT}/lab/predictions", json={"instrumentId": "XNAS:QQQ", "horizon": 1,
                                                                      "direction": "bullish", "probability": 0.6})
            self.assertEqual(prediction.status_code, 201)
            intraday = client.post(f"{ROOT}/run", json={"period": "intraday"}).json()
            marks = {item["id"]: item for item in intraday["marks"]}
            mark = marks["XNAS:QQQ:intraday"]
            self.assertEqual((marks["XNAS:QQQ"]["value"], mark["value"], mark["asOf"]), (100, 104, "2026-12-02T15:44:00Z"))
            self.assertEqual(calls[-1]["end"], "2026-12-02T15:44:00+00:00")
            self.assertTrue(any(mark["evidenceId"] in signal["evidenceIds"] for signal in intraday["signals"]))
            self.assertEqual(client.get(f"{ROOT}/lab").json()["predictions"][0]["status"], "pending")

            instant = datetime(2026, 12, 3, 22, tzinfo=UTC)
            close = client.post(f"{ROOT}/run", json={"period": "close"}).json()
            self.assertNotIn("XNAS:QQQ:intraday", {item["id"] for item in close["marks"]})
            evaluated = client.get(f"{ROOT}/lab").json()["predictions"][0]
            self.assertEqual(evaluated["status"], "evaluated")
            self.assertEqual((evaluated["evaluation"]["entryClose"], evaluated["evaluation"]["endClose"]), (100, 110))
            self.assertEqual(evaluated["prediction"]["window"]["firstOpenAt"], "2026-12-03T14:30:00Z")
            self.assertEqual(evaluated["evaluation"]["simulation"]["entryPrice"], 110)
            macro_query = {"instrument": "XNAS:QQQ", "series": series, "horizon": 1}
            self.assertEqual(client.get(f"{ROOT}/lab/macro-study", params=macro_query).json()["sampleCount"], 0)

            instant = datetime(2026, 12, 7, 22, tzinfo=UTC)
            self.assertEqual(client.post(f"{ROOT}/run", json={"period": "close"}).status_code, 201)
            replay = client.get(f"{ROOT}/lab/macro-study", params=macro_query).json()
            self.assertEqual(replay["sampleCount"], 1)
            sample = replay["samples"][0]
            self.assertEqual((sample["availableAt"], sample["entryDate"], sample["endDate"]),
                             ("2026-12-03T22:00:00Z", "2026-12-04", "2026-12-07"))
            self.assertEqual(client.get(f"{ROOT}/evidence/{sample['evidenceId']}").json()["value"], 321)

    def test_probability_signal_uses_confirmed_condition_mapping(self):
        btc, football, candidate = (f"0x{index:064x}" for index in range(3, 6))
        cutoff = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
        expires = "2026-12-31T23:59:00Z"
        before_cutoff = cutoff - timedelta(seconds=1)
        price_rules = (
            "Resolves Yes if Coinbase BTC-USD closes above 100,000 USD at 23:59 UTC on December 31, 2026.\n"
            + "Use the published spot index at the end of the observation window. " * 7
            + "Resolves No if the index is unavailable throughout the window."
        )
        football_rules = "Resolves Yes if the home team wins the final in regulation."
        btc_assets = ["CRYPTO:BTC-USD"]
        confirmed = {"instruments": btc_assets, "topic": "加密货币", "reason": "以 Coinbase BTC-USD 的收盘价结算",
                     "status": "confirmed"}
        associations = {btc: confirmed, candidate: {**confirmed, "status": "candidate"}}
        older_at = before_cutoff - timedelta(minutes=1)
        instant = older_at

        class Source(DemoPolymarket):
            midpoint = Decimal("0.40")

            async def markets(self, condition_id=None):
                template, = await super().markets(DEMO_OPEN)
                question = ("Will the home team win the Bitcoin (BTC) Price Cup football final?" if condition_id == football
                            else "Will Bitcoin (BTC) price close above $100,000 on December 31?")
                return [{**template, "conditionId": condition_id, "question": question, "endDate": expires,
                         "description": football_rules if condition_id == football else price_rules}]

            async def book(self, condition_id, asset_id):
                half_spread = Decimal("0.02")
                return Book(self.midpoint - half_spread, self.midpoint + half_spread)

        def respond(request):
            nonlocal instant
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            quote = next(item for item in payload["evidence"]
                         if item["kind"] == "probability" and item["observedDate"] == str(collected_at))
            fact = next(item for item in payload["numericFacts"] if item["metric"] == "probability_change")
            answer = {"reading": {"headline": "盘口观察", "summary": [
                {"text": "盘口中点上升。", "evidenceIds": [quote["ref"]]},
                {"factRef": fact["ref"], "evidenceIds": [quote["ref"]]},
                {"factRef": fact["ref"], "evidenceIds": fact["refs"], "text": "隐含概率上涨 99 个百分点。"},
            ], "risks": [], "nextChecks": []}}
            instant = generated_at
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

        cases = (
            (btc, before_cutoff, before_cutoff, btc_assets, btc_assets),
            (btc, before_cutoff, cutoff, [], btc_assets),
            (btc, before_cutoff, cutoff + timedelta(seconds=1), [], btc_assets),
            (btc, cutoff, cutoff, [], []),
            (football, before_cutoff, before_cutoff, [], []),
            (candidate, before_cutoff, before_cutoff, [], []),
        )
        factory = httpx.AsyncClient
        transport = httpx.MockTransport(respond)
        boundary_quotes = []
        for index, (condition, collected_at, generated_at, assets, quote_assets) in enumerate(cases):
            with self.subTest(condition=condition, collected_at=collected_at, generated_at=generated_at):
                self.database = Path(self.directory) / f"probability-{index}.sqlite3"
                with patch.dict("os.environ", {"RICHMAN_RESEARCH_POLYMARKET_ASSOCIATIONS": json.dumps(associations)}):
                    app = self.make_app()
                engine = app.state.research
                instant = older_at
                engine.now = lambda: instant
                engine.condition = condition
                source = Source()
                markets = PredictionMarkets(source, now=engine.now, elapsed=lambda: instant.timestamp())
                app.dependency_overrides[get_prediction_markets] = lambda: markets

                with TestClient(app) as client:
                    before = client.post(f"{ROOT}/run", json={"period": "intraday"})
                    self.assertEqual(before.status_code, 201, before.text)
                    older_mark = next(mark for mark in before.json()["marks"] if mark["category"] == "probability")
                    instant = collected_at
                    source.midpoint = Decimal("0.55")
                    engine.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")
                    with patch("backend.research_model.httpx.AsyncClient", side_effect=lambda **kw: factory(transport=transport, **kw)):
                        response = client.post(f"{ROOT}/run", json={"period": "intraday"})
                    self.assertEqual(response.status_code, 201, response.text)
                    report = response.json()
                    self.assertEqual(report["method"], "local_model")
                    self.assertEqual(datetime.fromisoformat(report["createdAt"]), generated_at)
                    self.assertTrue({"XNAS:QQQ", "XNAS:SOXX", "CRYPTO:BTC-USD", "CRYPTO:ETH-USD"}
                                    <= {mark["id"] for mark in report["marks"] if mark["status"] == "fresh"})
                    signal, = (item for item in report["signals"] if item["kind"] == "probability")
                    self.assertEqual(signal["instruments"], assets)
                    self.assertEqual("关联标的：CRYPTO:BTC-USD" in signal["detail"], bool(assets))
                    change, = (change for change in report["changes"] if change["id"] == f"{condition}:Yes")
                    self.assertAlmostEqual(change["delta"], 15)
                    self.assertEqual(signal["evidenceIds"], [change["evidenceId"], older_mark["evidenceId"]])
                    plain, numeric = report["reading"]["summary"]
                    self.assertEqual(plain["evidenceIds"], [change["evidenceId"]])
                    self.assertEqual(numeric["evidenceIds"], signal["evidenceIds"])
                    fact = numeric["numericFact"]
                    self.assertEqual((fact["subject"], fact["metric"], fact["unit"]), (change["id"], "probability_change", "pp"))
                    self.assertAlmostEqual(fact["value"], 15)
                    self.assertEqual((datetime.fromisoformat(fact["startAt"]), datetime.fromisoformat(fact["endAt"])),
                                     (older_at, collected_at))
                    self.assertNotIn("99", numeric["text"].split(" · ")[-1])
                    archive = client.get(f"{ROOT}/history/{report['id']}").json()
                    self.assertIn(signal, archive["signals"])
                    expected = {"conditionId": condition, "marketEndUtc": expires,
                                "rulesText": football_rules if condition == football else price_rules,
                                "association": associations.get(condition)}
                    quotes = []
                    for ref, observed_at, instruments in zip(
                        signal["evidenceIds"], (collected_at, older_at), (quote_assets, btc_assets if condition == btc else []),
                        strict=True,
                    ):
                        citation = client.get(f"{ROOT}/evidence/{ref}", params={"reportId": archive["id"]})
                        self.assertEqual(citation.status_code, 200, citation.text)
                        quote = citation.json()
                        self.assertEqual(datetime.fromisoformat(quote["observedAt"]), observed_at)
                        self.assertEqual(quote["instruments"], instruments)
                        self.assertEqual(quote["polymarket"], expected)
                        quotes.append(quote)
                    if condition == btc and collected_at == before_cutoff:
                        boundary_quotes.append(quotes)

        before_quotes, at_quotes, after_quotes = boundary_quotes
        self.assertEqual(before_quotes, at_quotes)
        self.assertEqual(before_quotes, after_quotes)

    def test_market_session_preview_is_read_only_and_matches_created_task(self):
        app = self.make_app()
        app.state.research.now = lambda: datetime.fromisoformat("2026-11-27T16:34:50Z")
        path = f"{ROOT}/monitors"
        with TestClient(app) as client:
            plan = client.post(path + "/plan", json={"prompt": "美股盘中每 30 分钟跟踪 MU"}).raise_for_status().json()
            self.assertEqual((plan["trigger"], plan["period"], plan["intervalMinutes"]), ("intraday", "intraday", 30))
            preview = client.get(path + "/schedule?trigger=intraday&intervalMinutes=30").raise_for_status().json()
            self.assertEqual(preview["upcoming"], [
                "2026-11-27T17:00:00Z", "2026-11-27T17:30:00Z", "2026-11-30T14:30:00Z",
            ])
            self.assertEqual(client.get(path).json(), [])
            self.assertEqual(client.get(f"{ROOT}/runs").json(), [])
            invalid = client.get(path + "/schedule?trigger=intraday&intervalMinutes=391")
            self.assertEqual((invalid.status_code, invalid.json()), (422, {"detail": "intraday_interval_too_long"}))
            self.assertEqual(client.post(path, json={**plan, "intervalMinutes": 391}).status_code, 422)
            created = client.post(path, json=plan).raise_for_status().json()
            self.assertEqual(created["nextRunAt"], preview["upcoming"][0])
            again = client.get(path + "/schedule?trigger=close").raise_for_status().json()
            self.assertEqual(again["upcoming"][0], "2026-11-27T18:20:00Z")
            self.assertEqual(len(client.get(path).json()), 1)

    def test_natural_language_create_and_persist_schedule(self):
        with TestClient(self.make_app()) as client:
            plan = client.post(f"{ROOT}/monitors/plan", json={"prompt": "每 2 小时跟踪 MU 的库存并提醒"}).json()
            self.assertEqual((plan["trigger"], plan["intervalMinutes"], plan["notify"]), ("interval", 120, True))
            created = client.post(f"{ROOT}/monitors", json=plan)
            self.assertEqual(created.status_code, 201)
            monitor = created.json()
            self.assertEqual(datetime.fromisoformat(monitor["nextRunAt"]), NOW + timedelta(hours=2))
            self.assertEqual(client.post(f"{ROOT}/monitors/{monitor['id']}/run").status_code, 201)
            self.assertEqual(client.get(f"{ROOT}/runs").json()[0]["taskId"], monitor["id"])
        with TestClient(self.make_app()) as restarted:
            self.assertEqual(restarted.get(f"{ROOT}/monitors").json()[0]["id"], monitor["id"])


class ResearchTriggerTest(IsolatedAsyncioTestCase):
    async def test_probability_monitor_compares_two_persisted_observations(self):
        class Source(DemoPolymarket):
            midpoint = 0

            async def markets(self, condition_id=None):
                row, = await super().markets(condition_id)
                return [{**row, "endDate": "2026-12-05T21:00:00Z"}]

            async def book(self, condition_id, asset_id):
                initial = await super().book(condition_id, asset_id)
                return Book(initial.bid + self.midpoint, initial.ask + self.midpoint)

        with TemporaryDirectory() as directory, patch.dict("os.environ", {}, clear=True):
            store = ResearchStore(Path(directory) / "test.db")
            app = create_app(research_store=store)
            engine = app.state.research
            instant = NOW
            engine.now = lambda: instant
            source = Source()
            source.midpoint = Decimal("0")
            markets = PredictionMarkets(source, now=engine.now, elapsed=lambda: instant.timestamp())
            monitor = store.save_monitor(MonitorDraft(name="观察市场", trigger="probability", conditionId=DEMO_OPEN, thresholdPp=8), instant)
            running = store.claim("intraday", instant, None, None)
            with self.assertRaises(ResearchConflict):
                store.claim("intraday", instant, None, None)
            store.finish(running, instant, status="skipped")
            self.assertIsNone(await engine.run("intraday", markets, monitor, scheduled=True))
            self.assertEqual(store.runs()[0].status, "skipped")
            first = store.monitor(monitor.id)
            instant = first.nextRunAt
            source.midpoint = Decimal("0.15")
            report = await engine.run("intraday", markets, first, scheduled=True)
            self.assertIsNotNone(report)
            signal = next(item for item in report.signals if item.kind == "probability")
            self.assertEqual(signal.instruments, [])
            self.assertAlmostEqual(next(mark.delta for mark in report.changes if mark.id.endswith(":Yes")), 15)
            self.assertEqual(len(store.evidence(signal.evidenceIds)), 2)

    async def test_local_model_rejects_unknown_model_citations(self):
        source = EvidenceItem(id="price", kind="price", title="样例数据", source="demo", value=100)
        unrelated = EvidenceItem(id="unrelated", kind="news", title="无关公告", source="rss:1", nature="official")
        tool = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")
        seen = []

        def respond(request):
            data = json.loads(request.content)
            seen.append(data)
            payload = {"reading": {"headline": "观察", "summary": [{"text": "样例观测", "evidenceIds": [ref]}],
                                   "risks": [], "nextChecks": []}, "events": []}
            if match:
                payload["hypothesisMatches"] = {"H1": [match]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

        ref = "E1"
        match = None
        transport = httpx.MockTransport(respond)
        factory = httpx.AsyncClient
        with patch("backend.research_model.httpx.AsyncClient", side_effect=lambda **kwargs: factory(transport=transport, **kwargs)):
            entry = await tool.read([source], "研究市场")
            self.assertEqual(entry.reading.summary[0].evidenceIds, ["price"])
            ref = "E404"
            with self.assertRaisesRegex(ModelReadError, "^invalid_citations$"):
                await tool.read([source], "研究市场")
            ref, match = "E1", "E2"
            with self.assertRaisesRegex(ModelReadError, "^invalid_citations$"):
                await tool.read([source, unrelated], "研究市场", hypothesis_statements={"H1": ("相关陈述", [source.id])})
        self.assertTrue(all("tools" not in body and "max_tokens" not in body for body in seen))


class CalendarAndFilingTest(TestCase):
    def test_calendar_preserves_precise_and_date_only_entries(self):
        feed = _FeedLocation.model_validate({"name": "IR", "url": "https://example.com/calendar.ics", "instruments": ["XNAS:MU"]})
        body = b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:1\r\nDTSTART:20261203T210000Z\r\nSUMMARY:Earnings call\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nUID:2\r\nDTSTART;VALUE=DATE:20261204\r\nSUMMARY:Reports\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        known, date_only = _ics_releases(body, feed, "calendar:1", NOW)
        self.assertEqual(known.scheduledAt, datetime(2026, 12, 3, 21, tzinfo=UTC))
        self.assertIsNone(date_only.scheduledAt)
        self.assertEqual(known.instruments, ["XNAS:MU"])

    def test_sec_facts_use_only_filings_available_as_of_cutoff(self):
        original = {"start": "2026-07-01", "end": "2026-09-30", "filed": "2026-11-01", "form": "10-Q",
                    "accn": "0001193125-26-000227", "val": 15}
        amended = {**original, "filed": "2026-11-25", "form": "10-Q/A", "val": 25}
        response = json.dumps({"units": {"USD": [original, amended]}}).encode()
        past = _fundamentals(response, "NetIncomeLoss", "0000723125", date(2026, 11, 8))
        later = _fundamentals(response, "NetIncomeLoss", "0000723125", date(2026, 11, 30))
        self.assertEqual(past[0].value, 15)
        self.assertEqual(later[0].value, 25)
        self.assertIn("sec.gov/Archives/", str(past[0].url))
