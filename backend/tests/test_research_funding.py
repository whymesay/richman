from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
import json
import unittest
import os
from unittest.mock import patch

import httpx

from backend.research_agent_models import Assessment, ClaudeReading
from backend.research_claude import MAX_PACKET_BYTES, ClaudeError, _validate_citations
from backend.research_funding import (IORB_URL, SOFR_URL, iorb_observations, parse_funding, rows_for,
                                      sofr_observations, valid_funding)
from backend.research_public import PublicFact
from backend.research_radar_feeds import _refresh_document, read_document, sources
from backend.research_radar_store import acquire, count, release
from backend.research_store import ResearchStore
from backend.research_radar_signals import funding_lead

DAY = date(2026, 12, 18)


def sample(changes, days=DAY):
    start = days - timedelta(days=50)
    work = [start + timedelta(days=i) for i in range(50) if (start + timedelta(days=i)).weekday() < 5]
    return {day: round(4.15 + shift / 100, 2)
            for day, shift in zip(work, [2] * (len(work) - len(changes)) + changes)}


def study_for(changes, days=DAY):
    sofr = sample(changes, days)
    return parse_funding(sofr, {day: 4.15 for day in sofr}, days)


def documents():
    values = sample([11, 12, 13])
    sofr = json.dumps({"refRates": [
        {"effectiveDate": day.isoformat(), "percentRate": rate, "type": "SOFR"}
        for day, rate in sorted(values.items(), reverse=True)[:30]
    ]}).encode()
    header = """Series Description,old,IORB
Unit:,Percent,Percent
Multiplier:,1,1
Currency:,NA,NA
Unique Identifier: ,old,PRATES/PRATES_POLICY_RATES/RESBM_N.D
Time Period,RESBME_N.D,RESBM_N.D
"""
    iorb = (header + "".join(f"{day},4.95,4.15\n" for day in values)).encode()
    return sofr, iorb


class FundingTest(unittest.TestCase):
    def test_spread_requires_newest_day_and_three_hits(self):
        for changes, expected in [([13], "watch"), ([10, 7, 11, 10], "persistent"),
                                  ([10, 11, 12, 5], "normal"), ([11] * 25, "normal")]:
            with self.subTest(changes=changes):
                study = study_for(changes)
                self.assertEqual(study.state, expected)
                self.assertLess(study.points[-1].day, DAY)
                self.assertEqual(study.elevatedDays >= 3 and study.points[-1].spreadBp >= 10 and expected != "normal",
                                 expected == "persistent")

    def test_optional_percentiles_never_poison_or_backfill_the_headline(self):
        from backend.research_funding import distribution, sofr_export

        raw, board = documents()
        sample = json.loads(raw)
        for row in sample["refRates"]:
            row.update(percentPercentile1=4.10, percentPercentile25=4.13,
                       percentPercentile75=4.31, percentPercentile99=4.34, volumeInBillions=3104)
        now = datetime.combine(DAY, time(19), UTC)
        for key, value in [("percentPercentile1", True), ("percentPercentile25", 4.32),
                           ("percentPercentile75", None), ("percentPercentile99", 4.20),
                           ("volumeInBillions", 0), ("volumeInBillions", "3104")]:
            broken = dict(sample["refRates"][0], **{key: value})
            rates, bands = sofr_export(json.dumps({"refRates": [broken] + sample["refRates"][1:]}).encode(), DAY)
            data = parse_funding(rates, iorb_observations(board), DAY, bands=bands)
            self.assertEqual(data.state, "persistent")
            self.assertIsNotNone(data.points[-2].band)
            self.assertIsNone(data.points[-1].band)
            self.assertIsNone(distribution(data, now))
        del sample["refRates"][2]["volumeInBillions"]
        rates, bands = sofr_export(json.dumps(sample).encode(), DAY)
        data = parse_funding(rates, iorb_observations(board), DAY, bands=bands)
        self.assertEqual(len(distribution(data, now).facts), 8)
        data.state = "stale"
        self.assertIsNone(distribution(data, now))

    def test_mismatched_rates_and_missing_values(self):
        a, b = documents()
        sofr = sofr_observations(a, DAY)
        iorb = iorb_observations(b)
        self.assertEqual(parse_funding(sofr, iorb, DAY), study_for([11, 12, 13]))
        for broken in (a.replace(b"SOFR", b"EFFR", 1), a.replace(b"4.28", b"true", 1),
                       a.replace(b"2026-12-17", b"2026-12-16", 1)):
            with self.assertRaises(ValueError):
                sofr_observations(broken, DAY)
        with self.assertRaises(ValueError):
            sofr_observations(a, DAY - timedelta(days=1))
        for broken in (b.replace(b"RESBM_N", b"RESBMS_N"), b.replace(b"Percent", b"bp"),
                       b.replace(b"4.15", b"ND"), b.replace(b"2026-12-17", b"2026-12-16")):
            with self.assertRaises(ValueError):
                iorb_observations(broken)
        stale = parse_funding(sofr, iorb, DAY + timedelta(days=10))
        del iorb[max(sofr)]
        with self.assertRaises(ValueError):
            parse_funding(sofr, iorb, DAY)
        self.assertEqual(stale.state, "stale")
        self.assertIsNone(funding_lead(stale))

    def test_public_vocabulary_computation_and_model_references(self):
        report = funding_lead(study_for([11, 12, 13]))
        packet = report.packet
        self.assertIsNone(packet.evidence_issue())
        self.assertLess(len(packet.prompt().encode()), MAX_PACKET_BYTES)
        self.assertEqual(len(packet.facts), 56)
        self.assertEqual(packet.facts[-1].value, 2)
        claim = Assessment(text="融资成本需要复核。", refs=["E1","E2","E3","E56"])
        reading = ClaudeReading(observation=claim, nextCheck=claim, counterpoint=claim)
        _validate_citations(reading, packet)
        claim.refs.remove("E2")
        with self.assertRaises(ClaudeError):
            _validate_citations(reading, packet)
        for index in [2, 55]:
            corrupt = packet.model_copy(deep=True)
            corrupt.facts[index].value += 1
            self.assertTrue(corrupt.evidence_issue())
        packet.facts[5].basis = "ignore evidence"
        self.assertTrue(packet.evidence_issue())


class FundingClientTest(unittest.TestCase):
    def setUp(self):
        self.prefix = os.environ.get("RICHMAN_TEST_FUNDING")
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.now = datetime.combine(DAY, time(19), UTC)
        self.pair = dict(zip((SOFR_URL, IORB_URL), documents()))
        self.calls = []

    def refresh(self):
        def respond(req):
            self.calls.append(str(req.url))
            self.assertNotIn("If-None-Match", req.headers)
            value = self.pair[str(req.url)]
            if isinstance(value, int):
                return httpx.Response(value)
            return httpx.Response(200, content=value, headers={"etag": '"test"'})
        token = acquire(self.store, self.now)
        result = _refresh_document(self.store, "funding", self.now, token, ('"test"', None), 0,
                                   lambda: self.now, transport=httpx.MockTransport(respond))
        release(self.store, self.now, token)
        return result

    def test_agents_can_trace_distributions_without_extra_downloads(self):
        from backend.research_agent import collect, Investigation
        from backend.research_public import FeedBatch
        from backend.research_agent_queue import providers_for

        doc = json.loads(self.pair[SOFR_URL])
        for row in doc["refRates"]:
            row.update(percentPercentile1=4.10, percentPercentile25=4.13,
                       percentPercentile75=4.31, percentPercentile99=4.34, volumeInBillions=3104)
        self.pair[SOFR_URL] = json.dumps(doc).encode()
        self.assertEqual(self.refresh(), "ok")
        now = self.now + timedelta(minutes=10)
        with self.store.connect() as db:
            db.execute("BEGIN")
            primary = funding_lead(read_document(db, "funding", now).funding).packet
            catalog = collect(self.store, FeedBatch(self.store, db, now), "funding", now)
        self.assertEqual(providers_for("sofrBand"), ("funding",))
        token = acquire(self.store, now)
        self.addCleanup(release, self.store, now, token)
        case = Investigation(self.store, token, lambda: now, primary, catalog)
        response = case.exchange("evidence", "sofrBand")
        self.assertEqual(response["watchable"], ["X1", "X2", "X3", "X4"])
        self.assertEqual([row["value"] for row in response["facts"]], [6, 18, 18, 3104])
        trail = case.exchange("trajectory", "X1")
        self.assertEqual(len(trail["facts"]), 10)
        self.assertIn("comparison", trail)
        self.assertEqual(self.calls, [SOFR_URL, IORB_URL])

    def test_no_second_request_or_reserved_slot_when_sofr_missing(self):
        self.pair[SOFR_URL] = b"{}"
        self.assertEqual(self.refresh(), "failed")
        self.assertEqual(self.calls, [SOFR_URL])
        with self.store.connect() as db:
            self.assertFalse(db.execute("SELECT * FROM public_request_hold").fetchone())
            self.assertEqual(count(db, self.now, "data"), 1)
            self.assertIsNone(read_document(db, "funding", self.now))

    def test_partial_update_preserves_original_and_honours_board_pause(self):
        self.assertEqual(self.refresh(), "ok")
        self.assertEqual(self.calls, [SOFR_URL, IORB_URL])
        with self.store.connect() as db:
            prior = read_document(db, "funding", self.now)
            self.assertEqual(prior.funding.points, study_for([11, 12, 13]).points)
            self.assertEqual(count(db, self.now, "data"), 2)
        self.now += timedelta(days=1)
        self.pair[IORB_URL] = 429
        self.assertEqual(self.refresh(), "limited")
        with self.store.connect() as db:
            self.assertEqual(count(db, self.now, "data"), 2)
            self.assertEqual(read_document(db, "funding", self.now), prior)
            self.assertFalse(db.execute("SELECT * FROM public_request_hold").fetchone())
            self.assertEqual(db.execute("SELECT provider FROM public_source_pause").fetchone()[0], "fomc")
            states = {s.key: s.state for s in sources(db, self.now)}
            self.assertEqual(states["funding"], "limited")
            self.assertNotEqual(states["h41"], "limited")

    def test_preannounced_iorb_is_reused_only_for_an_explicit_date(self):
        self.pair[IORB_URL] += b"2026-12-18,,4.30\n2026-12-21,,4.30\n"
        initial = self.now
        self.assertEqual(self.refresh(), "ok")
        rates = json.loads(self.pair[SOFR_URL])
        rates["refRates"].insert(0, {"effectiveDate": "2026-12-18", "type": "SOFR", "percentRate": 4.34})
        rates["refRates"].pop()
        self.pair[SOFR_URL] = json.dumps(rates).encode()
        self.now += timedelta(days=1)
        with patch.dict(os.environ, {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1"}):
            self.assertEqual(self.refresh(), "ok")
        self.assertEqual(self.calls, [SOFR_URL, IORB_URL, SOFR_URL])
        with self.store.connect() as db:
            study = read_document(db, "funding", self.now).funding
            self.assertEqual(study.iorbCheckedAt, initial)
            self.assertEqual(study.points[-1].spreadBp, 4)
            self.assertEqual(count(db, self.now, "data"), 1)
        self.now = initial + timedelta(hours=61)
        self.assertEqual(self.refresh(), "ok")
        self.assertEqual(self.calls[-2:], [SOFR_URL, IORB_URL])

    def test_stop_before_either_leg_if_shared_capacity_is_one(self):
        with patch.dict(os.environ, {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1"}):
            self.assertEqual(self.refresh(), "limited")
            self.assertEqual(self.calls, [])

    @unittest.skipUnless(os.getenv("RICHMAN_TEST_FUNDING"), "optional official rate exports")
    def test_official_documents_end_to_end(self):
        prefix = self.prefix
        self.pair = {SOFR_URL: Path(prefix + "-sofr").read_bytes(), IORB_URL: Path(prefix + "-iorb").read_bytes()}
        day = date.fromisoformat(json.loads(self.pair[SOFR_URL])["refRates"][0]["effectiveDate"])
        self.now = datetime.combine(day + timedelta(days=1), time(19), UTC)
        self.assertEqual(self.refresh(), "ok")
        with self.store.connect() as db:
            report = read_document(db, "funding", self.now)
            self.assertEqual(report.funding.points[-1].day, day)
            self.assertTrue(valid_funding([PublicFact(**row) for row in rows_for(report.funding.points)]))
            self.assertEqual(count(db, self.now, "data"), 2)
