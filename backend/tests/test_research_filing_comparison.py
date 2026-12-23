"""Synthetic SEC transport, statement comparisons and publication through the real planner."""

import asyncio
from datetime import date, timedelta
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend.research_agent_quality import evidence_rows
from backend.research_analysis import collect_news, material_claims
from backend.research_autonomy import scan
from backend.research_filing_comparison import (
    available_statement, cites_filing, filing_comparison, filing_contrast, filing_focus_refs,
)
from backend.research_investigation import usable
from backend.research_materials import filing_financials
from backend.research_models import AgentOrigin, Reading, ResearchReport
from backend.research_orchestrator import ResearchTaskExecutor
from backend.research_sources import ResearchSources
from backend.research_store import ResearchStore
from backend.research_tools import ResearchToolRegistry
from backend.tests.test_research_autonomy import Analyst, call, final
from backend.tests.test_research_materials import NOW, quarter_html


CIK = "0000320193"
ASSET = "XNAS:AAPL"


def statement(cik=CIK, gross=960):
    return quarter_html(gross).replace("<entity>", f"<entity><identifier>{cik}</identifier>")


class FilingComparisonTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.source = ResearchSources.from_settings(config={
            "RICHMAN_SEC_USER_AGENT": "Richman test contact@example.com",
            "RICHMAN_SEC_CIKS": json.dumps({ASSET: CIK}),
        })
        self.enterContext(patch("backend.research_sources._client",
                                side_effect=lambda: httpx.Client(transport=httpx.MockTransport(self.response))))
        self.document_calls = []
        self.accession = "0000320193-26-900001"
        self.html = statement()
        self.status = 200

    def response(self, request):
        self.assertEqual(request.headers["User-Agent"], "Richman test contact@example.com")
        if request.url.host == "data.sec.gov":
            self.assertEqual(request.url.path, f"/submissions/CIK{CIK}.json")
            return httpx.Response(200, json={"name": "Fixture", "filings": {"recent": {
                "form": ["10-Q"], "accessionNumber": [self.accession],
                "primaryDocument": ["test.htm"], "reportDate": ["2026-11-27"],
                "filingDate": ["2026-12-02"], "acceptanceDateTime": ["2026-12-02T13:30:00Z"],
            }}})
        self.assertEqual(request.url.host, "www.sec.gov")
        self.assertEqual(request.url.path, f"/Archives/edgar/data/320193/{self.accession.replace('-', '')}/test.htm")
        self.document_calls.append(str(request.url))
        return httpx.Response(self.status, text=self.html)

    def article(self, now=NOW):
        batch = self.source.collect(now, statements=True)
        item, = collect_news({}, batch, now)
        return item

    def test_recent_statement_is_cached_by_filing_not_by_company_and_original_versions_survive(self):
        self.assertFalse(self.source.collect(NOW).documents[0].material.financials)
        self.assertFalse(self.document_calls)
        article = self.article()
        self.assertTrue(available_statement(article, NOW))
        self.assertIn("AAPL", material_claims([article], None)[0].text)
        article.material.financials[0].value = 1
        self.assertEqual(self.article().material.financials[0].value, 2_000_000_000)
        self.assertEqual(len(self.document_calls), 1)
        self.html = statement(gross=980)
        self.accession = "0000320193-26-900002"
        changed = self.article()
        self.assertEqual(len(self.document_calls), 2)
        self.assertNotEqual(article.id, changed.id)
        self.assertEqual(article.material.financials[1].value, 48)
        self.assertEqual(changed.material.financials[1].value, 49)
        self.assertFalse(self.article(NOW + timedelta(days=8)).material.financials)
        self.assertEqual(len(self.document_calls), 2)

    def test_wrong_company_and_failed_fetch_do_not_backfill_from_another_version(self):
        self.html = statement(cik="0000723125")
        self.assertFalse(self.article().material.financials)
        self.html = statement()
        self.assertFalse(self.article(NOW + timedelta(minutes=9)).material.financials)
        self.assertTrue(self.article(NOW + timedelta(minutes=10)).material.financials)
        self.status = 503
        self.assertFalse(self.article(NOW + timedelta(hours=7)).material.financials)
        self.assertEqual(len(self.document_calls), 3)

    def test_conflicting_consolidated_values_and_dependent_ratios_are_dropped(self):
        body = statement()
        start = body.index('<tr><td><ix:nonFraction name="us-gaap:Revenue')
        rows = body[start:body.index("</table>", start)]
        self.html = body.replace("</table>", rows.replace('>2,000<', '>2,500<') + "</table>", 1)
        labels = {entry.label for entry in self.article().material.financials}
        self.assertEqual(labels, {"期末库存", "购置固定资产支出"})

    def test_operating_income_net_income_and_cash_use_their_actual_signs_and_dates(self):
        additional = ""
        for field in ("OperatingIncomeLoss", "NetIncomeLoss", "NetCashProvidedByUsedInOperatingActivities"):
            additional += (f'<tr><td><ix:nonFraction name="us-gaap:{field}" unitRef="usd" sign="-" contextRef="q">'
                           '100</ix:nonFraction></td></tr>')
        markup = statement().replace("</table>", additional + "</table>", 1)
        rows = filing_financials(markup.encode(), "https://example.org", date(2026, 11, 27),
                                 annual=False, expected_cik=CIK)
        metrics = {row.label: row.value for row in rows}
        self.assertEqual([metrics[name] for name in ("净利润", "营业利润", "经营活动现金流量净额")], [-100] * 3)

    def test_fiscal_dates_restatements_and_units_are_checked_before_model_input(self):
        item = self.article()
        self.assertFalse(usable(item, NOW - timedelta(days=1)))
        item.material.filed = NOW.date() + timedelta(days=1)
        self.assertFalse(usable(item, NOW))
        item.material.filed = NOW.date()
        revenue, gross, inventory, capex = item.material.financials
        revenue.previousStart = date(2025, 1, 1)
        gross.previousEnd = date(2026, 12, 31)
        inventory.previousStart = date(2026, 4, 1)
        capex.unit = "EUR"
        self.assertEqual(filing_comparison([item]).error, "no_comparable_filing")
        public, = evidence_rows([item], {item.id: "E1"})
        self.assertEqual(len(public["financials"]), 3)
        self.assertTrue(all("previousValue" not in row for row in public["financials"]))
        self.assertNotIn("https://", json.dumps(public))
        item.material.accession = "0000320193-26-900003"
        self.assertFalse(usable(item, NOW))

    def test_higher_priority_price_signal_cannot_hide_a_new_comparable_disclosure(self):
        first = self.article()
        second = first.model_copy(update={"id": "other"}, deep=True)
        second.material.accession = "0000320193-26-900003"
        origin = AgentOrigin(
            reportId="period", asOf=NOW, trigger="signal", reason="价格变化", topic=ASSET, instruments=[ASSET],
            evidenceIds=["price", first.id, second.id], focusEvidenceIds=["price"],
        )
        # The trigger is the price, and a valid new filing is also in the disclosure set.
        pairs = filing_focus_refs(origin, [first, second])
        self.assertEqual(list(pairs), [first.id])
        delta = pairs[first.id][0]

        def linked(*refs):
            reading = Reading.model_validate(final(["price", *refs])["reading"])
            return cites_filing(pairs, reading)

        self.assertTrue(linked(first.id, delta))
        self.assertFalse(linked(second.id, delta))
        self.assertFalse(linked(first.id))
        self.assertFalse(linked(delta))
        origin.newEvidenceIds = ["price"]
        self.assertFalse(filing_focus_refs(origin, [first]))

    def test_divergence_compares_the_same_issuer_period_and_units_only(self):
        article = self.article()
        sales = next(item for item in article.material.financials if item.label == "营业收入")
        profit = sales.model_copy(update={"label": "营业利润", "value": 100, "previousValue": 200})
        article.material.financials.append(profit)

        def contrast():
            output = filing_comparison([article])
            return filing_contrast(article, {row.id: row for row in output.evidence})

        check = contrast()
        self.assertEqual(check.kind, "filing")
        self.assertIn("营业收入同比增加，营业利润同比减少", check.detail)
        self.assertEqual(len(set(check.evidenceIds)), 2)
        self.assertIsNone(filing_contrast(article, {}))
        for key, value in {"start": sales.start + timedelta(days=1), "unit": "%", "previousValue": 70,
                           "value": 200, "previousEnd": sales.previousEnd - timedelta(days=1)}.items():
            with self.subTest(key=key):
                article.material.financials[-1] = profit.model_copy(update={key: value})
                self.assertIsNone(contrast())

    def test_filing_driven_research_verifies_differences_and_links_both_inputs_from_the_archive(self):
        class Reader(Analyst):
            async def complete_json(self, system, payload):
                self.requests.append(payload)
                if not payload["toolResults"]:
                    return json.dumps(call("filing_comparison"))
                result = final(["E1", "E2", "E3"])
                result["reading"]["headline"] = "财报同表对照"
                result["reading"]["summary"][0]["text"] = "营业收入和毛利率均高于同表对照期。"
                result["reading"]["risks"][0]["text"] = ("同一财报的两列不能独立确认各项变化的原因。"
                                                         if payload.get("draft") else
                                                         "比较列可能经历重述，不能断言是当时首发值。")
                result["reading"]["nextChecks"][0]["text"] = "核对下次同期间报表是否延续这一方向。"
                return json.dumps(result)

        store = ResearchStore()
        self.addCleanup(store.close)
        reader = Reader()
        engine = SimpleNamespace(store=store, local_model=reader, automatic=True)
        batch = self.source.collect(NOW, statements=True)
        run = store.claim("close", NOW, None, None)
        report = ResearchReport(
            id=run.id, period="close", createdAt=NOW, previousId=None, taskId=None, method="rules", model=None,
            statusLabel="测试", focus=[], marks=[], changes=[], evidence=collect_news({}, batch, NOW),
            sources=[], events=[], signals=[], relationships=[], analogues=[], theses=[], calendar=[], limitations=[],
            reading=Reading(headline="测试", summary=[], risks=[], nextChecks=[]),
        )
        store.finish(run, NOW, report=report, batch=batch)
        job, = scan(engine, NOW, 2, demo=False)
        self.assertEqual(job.origin.trigger, "disclosure")
        executor = ResearchTaskExecutor(reader, ResearchToolRegistry(), engine, demo=False, clock=lambda: NOW)
        done = asyncio.run(executor.run(job.question, origin=job.origin, task_id=job.id, created_at=NOW))
        self.assertEqual(done.status, "completed", done.limitations)
        class SkipComparison(Reader):
            async def complete_json(self, system, payload):
                if not payload["toolResults"]:
                    return json.dumps(call("filing_comparison"))
                # The filing itself and a single raw revenue column do not verify a change.
                return json.dumps(final(["E1", "E6"]))

        skip = ResearchTaskExecutor(SkipComparison(), ResearchToolRegistry(), engine, demo=False, clock=lambda: NOW)
        rejected = asyncio.run(skip.run(job.question, origin=job.origin, task_id=job.id, created_at=NOW))
        self.assertEqual(rejected.status, "needs_review")
        self.assertIn("filingChangeRefs", rejected.reviews[-1].detail)
        self.assertIsNone(rejected.reading)
        self.assertEqual(len(self.document_calls), 1)
        self.assertEqual(len(reader.requests), 3)
        self.assertEqual(reader.requests[0]["filingChangeRefs"], {"E1": []})
        self.assertEqual(reader.requests[-1]["filingChangeRefs"], {"E1": ["E2", "E3", "E4", "E5"]})
        self.assertNotIn("https://", json.dumps(reader.requests))
        self.assertEqual(done.reviews[-1].outcome, "verified")
        store.save_agent_task(done)
        saved = store.agent_task(job.id)
        metrics = [row for row in saved.evidence if row.calculation]
        self.assertEqual([(row.value, row.unit) for row in metrics], [
            (400_000_000, "USD"), (8, "个百分点"), (-10_000_000, "USD"), (120_000_000, "USD"),
        ])
        values = {row.id: row for row in saved.evidence}
        for row in metrics:
            current, prior = [values[ref] for ref in row.calculation.inputEvidenceIds]
            self.assertEqual(current.value - prior.value, row.value)
            self.assertGreater(current.eventDate, prior.eventDate)
            self.assertEqual(current.publishedAt, prior.publishedAt)
            self.assertTrue(current.url.startswith(self.document_calls[0]))
        for problem in ("swapped_inputs", "changed_total"):
            altered = saved.model_copy(deep=True)
            if problem == "swapped_inputs":
                ids = altered.steps[0].evidenceIds
                ids[-2], ids[-1] = ids[-1], ids[-2]
            else:
                altered.steps[0].output["comparisons"] += 1
            store.save_agent_task(altered)
            self.assertEqual(store.agent_task(job.id).retryBlocked, "invalid_archive", problem)
        # A matching arithmetic difference is insufficient if the original
        # statement and the two extracted values no longer agree.
        current.value += 1
        prior.value += 1
        store.save_agent_task(saved)
        self.assertEqual(store.agent_task(job.id).retryBlocked, "invalid_archive")
