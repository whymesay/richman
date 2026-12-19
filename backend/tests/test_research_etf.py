from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_claude import ClaudeError, Packet, _parse
from backend.research_etf import SUBJECT, URL, parse_etf, valid_etf
from backend.research_public import etf_report
from backend.research_public_packets import public_packet
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import HEADERS, ROOT, NOW, result


def data():
    def row(*values):
        return "<tr>" + "".join(f"<td>{cell}</td>" for cell in values) + "</tr>"

    html = ('<h5>S124.3.t Exchange-traded funds</h5>'
            '<p>Billions of dollars; quarterly figures are seasonally adjusted annual rates</p><table>'
            + row('Line', 'Description', 'Series', '2025', '2025:Q3', '2025:Q4', '2026:Q1', '2026:Q2', '2026:Q3'))
    for index, (label, series, value) in enumerate((
        ('Net acquisition of financial assets', 'FA564090005', 100),
        ('Debt securities', 'FA564022005', 30),
        ('Treasury securities', 'FA563061103', 10),
        ('Municipal securities', 'FA563062003', 2),
        ('Corporate and foreign bonds', 'FA563063003', 18),
        ('Corporate equities', 'FA563064100', 70),
        ('Money market funds', 'FA563034003', -3),
        ('Miscellaneous assets(1)', 'FA563093003', 3),
        ('Net share issues', 'FA564090005', 100),
    ), 1):
        html += row(f'Line {index}', label, series, '999.9', *(f'{value * i:.1f}' for i in range(1, 6)))
    return (html + '</table><div>Last Update: December 10, 2026</div>').encode()


class EtfTest(TestCase):
    def test_debt_ex_treasuries_sign_and_size_with_complete_balanced_rows(self):
        from backend.research_etf import debt_mix
        rows = etf_report(data(), NOW.date()).facts
        self.assertFalse(debt_mix(rows).reversal)

        def mix(shift):
            changed = rows.copy()
            changed[2] = rows[2].model_copy(update={"value": 50 + shift})
            changed[4] = rows[4].model_copy(update={"value": 90 - shift})
            return debt_mix(changed)

        self.assertFalse(mix(20.1).reversal)
        self.assertFalse(mix(23.9).reversal)
        result = mix(24)
        self.assertTrue(result.reversal)
        self.assertEqual((result.debtChange, result.treasuryChange, result.exTreasuryChange), (30, 34, -4))
        self.assertEqual(result.municipalChange + result.corporateForeignChange, -4)
        self.assertIsNone(debt_mix(rows[:-1]))
        rows[2] = rows[2].model_copy(update={"value": 74})
        self.assertIsNone(debt_mix(rows))

    def test_agent_checks_original_annual_rate_columns_only(self):
        from backend.research_agent_web import options
        p = Packet(focus="etf", subject=SUBJECT, demo=False, purpose="radar", facts=etf_report(data(), NOW.date()).facts)
        doc, = options(p, {}, NOW)
        self.assertEqual((doc.url, doc.topic), (URL, "etfOfficial"))
        self.assertIn("2026:Q3 and 2026:Q2", doc.question)
        self.assertEqual(options(p, {}, NOW + timedelta(days=8)), [])
        p.facts[4].url = "https://not-the-fed.invalid"
        self.assertEqual(options(p, {}, NOW), [])

    def test_native_trace_reopens_only_for_the_original_public_etf_packet(self):
        from backend.research_agent_models import AgentTrace
        packet = Packet(focus="etf", subject=SUBJECT, demo=False, purpose="radar",
                        facts=etf_report(data(), NOW.date()).facts)
        for status in ("consulted", "limited", "unavailable"):
            trace = AgentTrace(steps=[dict(tool="WebFetch", topic="etfOfficial", outcome=status, refs=[]),
                                      dict(tool="evidence", topic="curve", outcome="snapshot", refs=["X1"])],
                               evidence=[dict(ref="X1", topic="curve", fact=packet.facts[0])],
                               comparison=dict(text="需核对披露窗口。", refs=["E1", "X1"]),
                               verdict="unresolved", watchRef="X1", trigger="change",
                               previousId=None, priorDate=None, turns=4)
            saved = AgentTrace.model_validate_json(trace.model_dump_json())
            saved.validate_comparison(packet)
            for patch_ in ({"focus": "flows"}, {"demo": True}, {"purpose": None}):
                with self.assertRaises(ValueError):
                    saved.validate_comparison(packet.model_copy(update=patch_))

    def test_official_series_and_seasonally_adjusted_annual_rates(self):
        batch = etf_report(data(), NOW.date())
        self.assertEqual([r.issued for r in batch.etf], [100, 200, 300, 400, 500])
        self.assertEqual(batch.etf[-1].moneyFunds, -15)
        self.assertEqual([f.value for f in batch.facts[::8]], [500, 400, 100])
        self.assertEqual(batch.facts[0].start, date(2026, 7, 1))
        self.assertEqual(batch.facts[0].filed, date(2026, 12, 10))
        self.assertTrue(valid_etf(batch.facts))
        for patch_ in ({"date": date(2026, 7, 31)}, {"value": 9999}, {"unit": "百万美元"},
                       {"basis": "notes"}, {"url": "https://other.invalid/"}):
            self.assertFalse(valid_etf([batch.facts[0].model_copy(update=patch_), *batch.facts[1:]]))

    def test_reject_wrong_frequency_reordered_or_missing_columns_and_totals(self):
        for old, new in ((b'500.0', b'510.0'), (b'350.0', b'349.7'), (b'90.0', b'89.2'),
                         (b'FA563061103', b'FA563064100'), (b'annual rates', b'actual totals'),
                         (b'2026:Q1', b'2026:Q2'), (b'Line 5', b'Line 8'), (b'2026:Q3', b'2026:Q4')):
            with self.subTest(old=old), self.assertRaises(ValueError):
                parse_etf(data().replace(old, new, 1), NOW.date())
        with self.assertRaises(ValueError):
            parse_etf(data(), date(2026, 12, 9))
        parse_etf(data().replace(b'350.0', b'350.1'), NOW.date())

    def test_citation_requires_both_recent_totals_and_a_matched_component(self):
        packet = Packet(focus='etf', subject=SUBJECT, demo=False, facts=etf_report(data(), NOW.date()).facts)
        payload = result()
        for refs in (["E1", "E9"], ["E1", "E2", "E9", "E11"], ["E1", "E2", "E17", "E18"]):
            payload["structured_output"]["observation"]["refs"] = refs
            with self.assertRaises(ClaudeError):
                _parse(payload, packet, "test", NOW)
        payload["structured_output"]["observation"]["refs"] = ["E1", "E2", "E9", "E10"]
        self.assertEqual(_parse(payload, packet, "test", NOW).model, "vendor/actual-model")

    def test_one_request_for_seven_days_and_same_public_mcp_prompt(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_AUTO": "0",
        }, clear=True))
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "etf.sqlite3")
        app = create_app(provider=DemoUsEquityProvider(), research_store=store)
        app.state.research.now = lambda: NOW
        seen = []

        def capture(request):
            seen.append(str(request.url))
            return httpx.Response(200, stream=httpx.ByteStream(data()))

        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client, \
                patch("backend.research_public._client", lambda: httpx.Client(transport=httpx.MockTransport(capture))), \
                patch("backend.research_claude._invoke", side_effect=AssertionError):
            self.assertFalse(client.get(ROOT + "/preview?focus=etf").json()["eligible"])
            for _ in range(2):
                view = client.post(ROOT + "/refresh", headers=HEADERS, json={"focus": "etf"}).raise_for_status().json()
                self.assertTrue(view["eligible"])
                self.assertFalse(view["refreshable"])
                self.assertEqual(view["publicUsage"]["requestsToday"], 1)
                self.assertEqual(len(view["etfHistory"]), 5)
                self.assertEqual(view["prompt"], public_packet(store, "etf", NOW)[1].prompt())
                self.assertNotIn("https", view["prompt"])
            app.state.research.now = lambda: NOW + timedelta(days=6)
            self.assertFalse(client.get(ROOT + "/preview?focus=etf").json()["refreshable"])
            app.state.research.now = lambda: NOW + timedelta(days=7)
            self.assertTrue(client.get(ROOT + "/preview?focus=etf").json()["refreshable"])
            self.assertEqual(seen, [URL])
