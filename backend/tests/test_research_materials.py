import json
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.market import US_EQUITY_INSTRUMENTS, MarketData
from backend.models import DailyBar, SourceMeta
from backend.research_model import LocalResearchModel
from backend.research_store import ResearchStore


ROOT = "/api/v1/research"
MU = "XNAS:MU"
CIK = "0000723125"
NOW = datetime(2026, 12, 2, 16, tzinfo=UTC)
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/723125"
QUARTER = "0000723125-26-900001"
RELEASE = "0000723125-26-900002"
QUARTER_URL = f"{ARCHIVE}/{QUARTER.replace('-', '')}/mu-20261127.htm"
RELEASE_DIR = f"{ARCHIVE}/{RELEASE.replace('-', '')}"
EXHIBIT = f"{RELEASE_DIR}/mu-ex99.htm"
IR = "https://investors.micron.com"
IR_PATH = "/news/press-release/2026/Memory-Capacity-Update/default.aspx"
MEDIA_URL = "https://trade.example/story"
REMARKS = "https://s25.q4cdn.com/621799436/files/doc_financials/2027/q1/Q1-Prepared-Remarks.pdf"


def quarter_html(gross: int) -> str:
    def context(identifier: str, date_range: str, segment: str = "") -> str:
        return f'<context id="{identifier}"><entity>{segment}</entity><period>{date_range}</period></context>'

    contexts = (
        context("q", "<startDate>2026-08-29</startDate><endDate>2026-11-27</endDate>"),
        context("prior-q", "<startDate>2025-08-29</startDate><endDate>2025-11-27</endDate>"),
        context("as-of", "<instant>2026-11-27</instant>"),
        context("prior-as-of", "<instant>2026-08-28</instant>"),
        context("segment-q", "<startDate>2026-08-29</startDate><endDate>2026-11-27</endDate>", "<segment/>"),
    )

    def fact(field: str, period: str, anchor: str, value: int) -> str:
        return f'<td><ix:nonFraction name="us-gaap:{field}" contextRef="{period}" id="{anchor}" unitRef="usd" format="ixt:num-dot-decimal" scale="6">{value:,}</ix:nonFraction></td>'

    revenue = "RevenueFromContractWithCustomerExcludingAssessedTax"
    capex = "PaymentsToAcquirePropertyPlantAndEquipment"
    return f'''<html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">
      <body><resources xmlns="http://www.xbrl.org/2003/instance">{''.join(contexts)}
      <unit id="usd"><measure>iso4217:USD</measure></unit></resources>
      <table><tr>{fact(revenue, "segment-q", "segment", 999)}</tr>
      <tr>{fact(revenue, "q", "revenue", 2000)}{fact(revenue, "prior-q", "revenue-prior", 1600)}</tr>
      <tr>{fact("GrossProfit", "q", "gross", gross)}{fact("GrossProfit", "prior-q", "gross-prior", 640)}</tr></table>
      <table><tr>{fact("InventoryNet", "as-of", "inventory", 820)}{fact("InventoryNet", "prior-as-of", "inventory-prior", 830)}</tr></table>
      <table><tr>{fact(capex, "q", "capex", 510)}{fact(capex, "prior-q", "capex-prior", 390)}</tr></table>
      </body></html>'''


RELEASE_HTML = '''<html><body><div>The fiscal second-quarter outlook reflects higher prices and stronger customer demand.</div>
  <table><tr><td>FQ1-27</td><td>FQ4-26</td><td>FQ1-26</td></tr></table>
  <h2>Business Outlook</h2><table><tr><th>FQ2-27</th><th>GAAP(1) Outlook</th><th>Non-GAAP(2) Outlook</th></tr>
  <tr><td>Revenue</td><td>$2.5 billion ± $200 million</td><td>$2.5 billion ± $200 million</td></tr>
  <tr><td>Gross margin</td><td>48% ± 1%</td><td>50% ± 0.5%</td></tr>
  <tr><td>Operating expenses</td><td>Approximately $250 million</td><td>Approximately $200 million</td></tr></table></body></html>'''


def remarks_fixture() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    contents = DecodedStreamObject()
    contents.set_data(b"BT /F1 11 Tf 55 700 Td (Outlook) Tj 0 -34 Td "
                      b"(Higher DRAM prices contribute to gross margin expansion in the coming quarter.) Tj ET")
    page.replace_contents(contents)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


class FixedMuPrices:
    def __init__(self, clock):
        self.clock = clock

    def instruments(self):
        return tuple(item for item in US_EQUITY_INSTRUMENTS if item.id == MU)

    def snapshot(self, instrument_id):
        now = self.clock()
        closes = [(date(2026, 12, 1), 99), (date(2026, 12, 2), 100), (date(2026, 12, 3), 106)]
        bars = [DailyBar(sessionDate=day, open=close, high=close + 1, low=close - 1, close=close, volume=10_000)
                for day, close in closes if datetime.combine(day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=21, minutes=20) <= now]
        through = datetime.combine(bars[-1].sessionDate, datetime.min.time(), tzinfo=UTC) + timedelta(hours=21)
        return MarketData(bars, (), SourceMeta(source="demo", status="fresh", through=through, fetchedAt=now),
                          SourceMeta(source="demo", status="empty", through=None, fetchedAt=now))


class ResearchMaterialsTest(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.database = Path(directory) / "research.sqlite3"
        self.now = NOW
        self.gross = 960
        self.filing_available = True
        self.remarks_available = True
        self.real_client = httpx.Client
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_SEC_USER_AGENT": "Richman fixture contact@example.com",
            "RICHMAN_SEC_CIKS": json.dumps({MU: CIK}), "RICHMAN_RESEARCH_RSS": json.dumps([
                {"name": "Micron IR", "url": f"{IR}/rss/pressrelease.aspx", "instruments": [MU], "nature": "official"},
                {"name": "行业周讯", "url": "https://trade.example/atom", "instruments": [MU], "nature": "report"},
            ]),
        }, clear=True))

    def make_app(self, provider=None):
        app = create_app(provider=provider, crypto_provider=CryptoMarketProvider.from_env(), research_store=ResearchStore(self.database))
        app.state.research.now = lambda: self.now
        app.state.research.assets = []
        return app

    def upstream(self, request):
        url = str(request.url)
        if url == f"https://data.sec.gov/submissions/CIK{CIK}.json":
            return httpx.Response(200, json={"name": "Micron Technology, Inc.", "filings": {"recent": {
                "form": ["10-Q", "8-K"], "accessionNumber": [QUARTER, RELEASE], "items": ["", "2.02,9.01"],
                "primaryDocument": ["mu-20261127.htm", "mu-8k.htm"], "reportDate": ["2026-11-27", "2026-12-01"],
                "filingDate": ["2026-12-02", "2026-12-01"], "acceptanceDateTime": ["2026-12-02T13:30:00Z", "2026-12-01T21:03:00Z"],
            }}})
        if url == QUARTER_URL:
            return httpx.Response(200, text=quarter_html(self.gross)) if self.filing_available else httpx.Response(503)
        if url == f"{RELEASE_DIR}/{RELEASE}-index.htm":
            return httpx.Response(200, text=f'''<table>
                <tr><td><a href="https://trade.example/copy.htm">Outside exhibit</a></td><td>EX-99.1</td></tr>
                <tr><td><a href="{request.url.path.rsplit('/', 1)[0]}/mu-ex99.htm">Earnings release</a></td><td>EX-99.1</td></tr>
                </table>''')
        if url == EXHIBIT:
            return httpx.Response(200, text=RELEASE_HTML)
        if url == f"{IR}/financials/quarterly-results/default.aspx":
            return httpx.Response(200, text="<script>q4FinancialTable({documentCategoryData: " + json.dumps([
                {"category": "Prepared remarks", "data": [{"year": 2027, "documents": [
                    {"text": "Q1", "link": "https://trade.example/foreign-Prepared-Remarks.pdf"},
                    {"text": "Q1", "link": REMARKS.removeprefix("https:")},
                ]}]},
            ]) + "});</script>")
        if url == REMARKS:
            return httpx.Response(200, content=remarks_fixture()) if self.remarks_available else httpx.Response(503)
        if url == f"{IR}/rss/pressrelease.aspx":
            return httpx.Response(200, text=f'''<rss><channel><item><title>Micron Memory Capacity Update</title>
                <link>http://investors.micron.com{IR_PATH}</link><pubDate>Tue, 01 Dec 2026 16:05:00 +0000</pubDate>
                </item></channel></rss>''')
        if url == f"{IR}{IR_PATH}":
            return httpx.Response(200, text='''<script>IGNORE SCRIPT</script><div class="evergreen-news-body">
                <p>Micron expands production capacity at a second manufacturing site.</p>
                <p>The new HBM4 product is being sampled with hyperscale customers.</p>
                <p>Customer demand for advanced memory is exceeding the former plan.</p></div>''')
        if url == "https://trade.example/atom":
            return httpx.Response(200, text=f'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
                <title>美光 GAAP 毛利率同比下降</title><link href="{MEDIA_URL}"/><published>2026-12-01T12:00:00Z</published>
                <summary type="html">&lt;p&gt;消息人士预计价格下跌，仍待公司确认。&lt;/p&gt;&lt;script&gt;IGNORE SCRIPT&lt;/script&gt;</summary>
                <source><title>原行业快讯</title><link href="https://origin.example/brief"/></source>
                </entry><entry>
                <title>美光 GAAP 毛利率同比下降</title><link href="https://trade.example/headline"/><published>2026-12-01T12:01:00Z</published>
                </entry><entry><title>Micron Memory Capacity Update</title><link href="http://investors.micron.com{IR_PATH}"/>
                <published>2026-12-01T16:05:00Z</published></entry></feed>''')
        self.fail(f"Unexpected source {url}")

    def test_revised_mu_filing_reassesses_hypothesis_and_keeps_original_citation(self):
        hypothesis = "美光 GAAP 毛利率同比上升"
        opposite = "美光 GAAP 毛利率同比下降"
        missing = "核对 DRAM 与 NAND 售价、出货量和成本。"

        def run(client):
            return client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()

        def citation(client, report, ref):
            return client.get(f"{ROOT}/evidence/{ref}", params={"reportId": report["id"]}).raise_for_status().json()

        with TestClient(self.make_app()) as client, patch("backend.research_sources.httpx.Client", side_effect=lambda **kw: self.real_client(transport=httpx.MockTransport(self.upstream), **kw)):
            thesis = client.post(f"{ROOT}/theses", json={"title": "美光存储供需", "instruments": [MU], "keywords": ["HBM"],
                "hypotheses": [{"text": hypothesis, "invalidation": [opposite], "nextCheck": missing}]}).raise_for_status().json()
            original = run(client)
            review, = original["theses"][0]["hypothesisReviews"]
            self.assertEqual((review["text"], review["savedStatus"], review["nextCheck"], review["invalidationMatches"]), (hypothesis, "watch", missing, []))
            old_ref, = review["supportEvidenceIds"]
            old = citation(client, original, old_ref)
            self.assertEqual((old["material"]["accession"], old["material"]["form"], old["url"]), (QUARTER, "10-Q", QUARTER_URL))
            metrics = {row["label"]: row for row in old["material"]["financials"]}
            self.assertEqual({label: (row["value"], row["previousValue"], row["url"].split("#")[-1]) for label, row in metrics.items()}, {
                "营业收入": (2_000_000_000, 1_600_000_000, "revenue"), "GAAP 毛利率": (48, 40, "gross"),
                "期末库存": (820_000_000, 830_000_000, "inventory"), "购置固定资产支出": (510_000_000, 390_000_000, "capex"),
            })
            self.assertEqual(metrics["期末库存"]["previousEnd"], "2026-08-28")
            release = next(item for item in original["evidence"] if (item["material"] or {}).get("accession") == RELEASE)
            outlook = release["material"]["outlook"]
            self.assertEqual((outlook["period"], outlook["comparisonPeriod"], outlook["url"]), ("FQ2-27", "FQ1-27", EXHIBIT))
            self.assertIn({"label": "毛利率", "basis": "Non-GAAP", "low": 49.5, "high": 50.5, "unit": "%", "approximate": False}, outlook["ranges"])
            self.assertIn({"label": "营业费用", "basis": "GAAP", "low": 250_000_000, "high": 250_000_000,
                           "unit": "USD", "approximate": True}, outlook["ranges"])
            self.assertIn("higher prices and stronger customer demand", release["material"]["excerpts"][0]["text"])
            self.assertIn({"label": "管理层指引变动原因", "text": "Higher DRAM prices contribute to gross margin expansion in the coming quarter.",
                           "url": f"{REMARKS}#page=1"}, release["material"]["excerpts"])
            summary = original["reading"]["summary"]
            self.assertTrue(any(old_ref in claim["evidenceIds"] and "GAAP 毛利率 48.00%" in claim["text"] for claim in summary))
            self.assertTrue(any(release["id"] in claim["evidenceIds"] and "FQ2-27" in claim["text"] for claim in summary))
            ir = next(item for item in original["evidence"] if item["detail"] == "Micron IR")
            self.assertEqual({part["label"] for part in ir["material"]["excerpts"]}, {"产能与供给", "产品、客户与需求"})
            media = next(item for item in original["evidence"] if item["url"] == MEDIA_URL)
            self.assertEqual((media["nature"], media["material"]["reportedFrom"], media["material"]["reportedFromUrl"]), ("report", "原行业快讯", "https://origin.example/brief"))
            self.assertEqual(media["material"]["excerpts"][0]["text"], "消息人士预计价格下跌，仍待公司确认。")
            headline = next(item for item in original["evidence"] if item["url"] == "https://trade.example/headline")
            self.assertEqual(headline["material"]["excerpts"], [])

            self.now += timedelta(hours=1)
            self.gross = 740
            revised = run(client)
            changed, = revised["theses"][0]["hypothesisReviews"]
            challenge, = changed["invalidationMatches"]
            new_ref, = challenge["evidenceIds"]
            self.assertEqual((changed["supportEvidenceIds"], challenge["text"]), ([], opposite))
            self.assertNotEqual(new_ref, old_ref)
            revised_evidence = citation(client, revised, new_ref)
            self.assertEqual(revised_evidence["material"]["financials"][1]["value"], 37)
            events = client.get(f"{ROOT}/events", params={"q": "2026-11-27"}).raise_for_status().json()
            current, = events
            old_event = next(event for event in original["events"] if old_ref in [item["id"] for item in event["evidence"]])
            self.assertEqual(current["id"], old_event["id"])
            self.assertEqual([item["id"] for item in current["evidence"]], [new_ref])
            self.assertEqual(client.get(f"{ROOT}/theses/{thesis['id']}/history").raise_for_status().json(), [thesis])

            self.now += timedelta(hours=1)
            self.assertEqual(run(client)["theses"][0]["hypothesisReviews"], [])
            self.filing_available = False
            self.remarks_available = False
            self.now += timedelta(hours=1)
            degraded = run(client)
            self.assertIn(new_ref, {item["id"] for item in degraded["evidence"]})
            self.assertIn(release, degraded["evidence"])
            self.assertEqual(degraded["theses"][0]["hypothesisReviews"], [])

        with TestClient(self.make_app()) as restarted:
            archive = restarted.get(f"{ROOT}/history/{original['id']}").raise_for_status().json()
            self.assertEqual(archive, original)
            self.assertEqual(citation(restarted, archive, old_ref), old)
            self.assertEqual(citation(restarted, revised, new_ref), revised_evidence)
            self.assertEqual(restarted.get(f"{ROOT}/evidence/{old_ref}").raise_for_status().json(), old)

    def test_model_gross_margin_comparison_uses_official_values_and_periods(self):
        app = self.make_app()
        app.state.research.local_model = LocalResearchModel("http://127.0.0.1:8007/v1/chat/completions", "local-example")

        def response(request):
            payload = json.loads(json.loads(request.content)["messages"][1]["content"])
            fact, = [item for item in payload["numericFacts"] if item["metric"] == "gross_margin_change"]
            reading = {"headline": "核对财报", "summary": [{"factRef": fact["ref"], "evidenceIds": fact["refs"]}],
                       "risks": [], "nextChecks": []}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"reading": reading})}}]})

        factory = httpx.AsyncClient
        with (
            patch("backend.research_sources._client", side_effect=lambda: self.real_client(transport=httpx.MockTransport(self.upstream))),
            patch("backend.research_model.httpx.AsyncClient", side_effect=lambda **kw: factory(transport=httpx.MockTransport(response), **kw)),
            TestClient(app) as client,
        ):
            report = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
            claim, = [row for row in report["reading"]["summary"] if row.get("numericFact") is not None]
            fact = claim["numericFact"]
            self.assertEqual((fact["subject"], fact["metric"], fact["value"], fact["unit"]), (MU, "gross_margin_change", 8, "pp"))
            self.assertEqual((fact["startDate"], fact["endDate"]), ("2025-11-27", "2026-11-27"))
            ref, = claim["evidenceIds"]
            cited = client.get(f"{ROOT}/evidence/{ref}", params={"reportId": report["id"]}).raise_for_status().json()
            self.assertEqual(cited["material"]["accession"], QUARTER)

    def test_research_actions_keep_the_original_claim_and_evidence_through_evaluation(self):
        self.now = NOW.replace(hour=22)
        prices = FixedMuPrices(lambda: self.now)
        open_app = lambda: TestClient(self.make_app(provider=prices))
        draft = {"title": "美光存储供需", "instruments": [MU], "hypotheses": [{"text": "美光 GAAP 毛利率同比上升",
            "invalidation": ["美光 GAAP 毛利率同比下降"]}]}
        outcome = {"instrumentId": MU, "horizon": 1, "direction": "bullish", "probability": 0.7, "judgment": "MU 次日收盘上涨。"}

        with patch("backend.research_sources._client", side_effect=lambda: self.real_client(transport=httpx.MockTransport(self.upstream))):
            with open_app() as client:
                thesis = client.post(f"{ROOT}/theses", json=draft).raise_for_status().json()
                original = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                claim = original["reading"]["summary"][0]
                ref = {"reportId": original["id"], "section": "summary", "claimIndex": 0}
                old_id, = claim["evidenceIds"]
                monitor = client.post(f"{ROOT}/monitors", json={"name": "MU 财报", "instruments": [MU], "sourceClaim": ref})
                self.assertEqual(monitor.raise_for_status().json()["sourceClaim"], ref)
                prediction_draft = {**outcome, "sourceClaim": ref, "evidenceIds": [old_id]}
                prediction = client.post(f"{ROOT}/lab/predictions", json=prediction_draft).raise_for_status().json()
                prediction_url = f"{ROOT}/lab/predictions/{prediction['prediction']['id']}"
                self.assertEqual((prediction["status"], prediction["prediction"]["evidenceReportId"]), ("pending", original["id"]))

                self.gross = 740
                self.now += timedelta(hours=1)
                revised = client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
                challenge, = revised["theses"][0]["hypothesisReviews"][0]["invalidationMatches"]
                new_id, = challenge["evidenceIds"]
                latest_event = next(item for item in revised["events"] if item["evidence"][0]["id"] == new_id)
                self.assertEqual(client.get(f"{ROOT}/events/{latest_event['id']}").raise_for_status().json()["id"], latest_event["id"])
                for invalid, detail in (
                    ({"evidenceReportId": revised["id"]}, "prediction_evidence_report_mismatch"),
                    ({"evidenceIds": [new_id]}, "unknown_research_evidence"),
                ):
                    failure = client.post(f"{ROOT}/lab/predictions", json={**prediction_draft, **invalid})
                    self.assertEqual((failure.status_code, failure.json()["detail"]), (422, detail))
                self.assertEqual(client.get(prediction_url).raise_for_status().json(), prediction)

                thesis_url = f"{ROOT}/theses/{thesis['id']}"
                clue = {"reportId": revised["id"], "hypothesisIndex": 0, "matchIndex": 0}
                deferred = {**draft, "revision": 1, "counterEvidenceDecision": {"source": clue, "disposition": "deferred"}}
                revision = client.put(thesis_url, json=deferred).raise_for_status().json()
                saved, = revision["counterEvidenceDecisions"]
                self.assertEqual((saved["match"], saved["disposition"], revision["hypotheses"][0]["status"]), (challenge, "deferred", "watch"))
                conflict = client.put(thesis_url, json=deferred)
                self.assertEqual((conflict.status_code, conflict.json()["detail"]), (409, "thesis_changed"))
                manual_edit = client.put(thesis_url, json={**draft, "revision": 2}).raise_for_status().json()
                self.assertEqual(manual_edit["counterEvidenceDecisions"], [saved])

            self.now = NOW.replace(day=3, hour=22)
            with open_app() as client:
                self.assertEqual(client.get(prediction_url).raise_for_status().json()["status"], "missing_history")
                client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status()

        with open_app() as client:
            evaluated = client.get(prediction_url).raise_for_status().json()
            self.assertEqual(evaluated["prediction"], prediction["prediction"])
            self.assertEqual((evaluated["status"], evaluated["evaluation"]["endDate"], evaluated["evaluation"]["endClose"]),
                             ("evaluated", "2026-12-03", 106))
            self.assertAlmostEqual(evaluated["evaluation"]["returnRatio"], 0.06)
            self.assertEqual(evaluated["evaluation"]["simulation"]["netReturnRatio"], 0)
            old = client.get(f"{ROOT}/evidence/{old_id}", params={"reportId": ref["reportId"]}).raise_for_status().json()
            self.assertEqual(old["material"]["financials"][1]["value"], 48)
            self.assertEqual(client.get(f"{ROOT}/history/{ref['reportId']}").raise_for_status().json()["reading"]["summary"][0], claim)
            self.assertEqual(client.get(f"{thesis_url}/history").raise_for_status().json()[0]["counterEvidenceDecisions"], [saved])
