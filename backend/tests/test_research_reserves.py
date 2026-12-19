from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_claude import MAX_PACKET_BYTES, ClaudeError, Packet, _parse
from backend.research_public import reserve_csv
from backend.research_public_packets import public_packet
from backend.research_reserves import SUBJECT, URL, parse_weeks, valid_reserves
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import HEADERS, ROOT, result


NOW = datetime(2026, 12, 18, 15, tzinfo=UTC)
END = date(2026, 12, 16)


def data(periods=60):
    rows = ["observation_date,WALCL,WRBWFRBL,WDTGAL,WLRRAL,WLFN"]
    for i in reversed(range(periods)):
        rows.append(f"{END - timedelta(weeks=i)},{6749679 - i},2919473.0,{924399 - 5 * i},339458,2474903")
    return ("\n".join(rows) + "\n").encode()


class ReserveTest(TestCase):
    def test_matching_wednesdays_full_levels_and_exact_contributions(self):
        batch = reserve_csv(data(), NOW.date())
        self.assertEqual(len(batch.reserves), 53)
        self.assertEqual(batch.reserves[-1].asOf, END)
        self.assertEqual(len(batch.facts), 38)
        self.assertTrue(valid_reserves(batch.facts))
        self.assertTrue(valid_reserves(batch.facts[:27]))
        for start, horizon in [(10, 1), (21, 4), (32, 13)]:
            group = batch.facts[start:start + 6]
            a, reserves, tga, repo, notes, other = [f.value for f in group]
            self.assertEqual((a, tga, other), (horizon, 5 * horizon, -4 * horizon))
            self.assertEqual(reserves, a - tga - repo - notes - other)
            self.assertEqual({f.start for f in group}, {END - timedelta(weeks=horizon)})
        for i in range(len(batch.facts)):
            changed = list(batch.facts)
            changed[i] = changed[i].model_copy(update={"value": changed[i].value + 1})
            self.assertFalse(valid_reserves(changed))
        self.assertFalse(valid_reserves([batch.facts[0].model_copy(update={"filed": END}), *batch.facts[1:]]))

    def test_net_other_liabilities_can_be_negative(self):
        from backend.research_reserves import ReserveWeek
        # H.4.1, 2025-02-13, table 5.
        row = ReserveWeek(asOf=date(2025, 2, 12), assets=6813513, reserves=3255407, treasury=809154,
                          repos=452467, notes=2299284)
        self.assertEqual(row.remainder, -2799)

    def test_cannot_mix_weekly_averages_fill_missing_or_revert_to_older_week(self):
        raw = data()
        lines = raw.splitlines()
        for damaged in (raw.replace(b"WRBWFRBL", b"WRESBAL"), raw.replace(b"WDTGAL", b"WTREGEN"),
                        raw.replace(b"2026-12-16", b"2026-12-15"), raw.replace(b"2919473.0", b"2919473.5"),
                        raw.replace(b"2919473.0", b"9999999"), raw.replace(b"2919473.0", b"nan"),
                        raw + lines[-1], raw.replace(b"924399", b"."), data(4)):
            with self.assertRaises(ValueError):
                parse_weeks(damaged, NOW.date())
        interrupted = b"\n".join(lines[:-8] + lines[-7:])
        self.assertEqual(len(parse_weeks(interrupted, NOW.date())), 7)
        self.assertEqual(len(reserve_csv(interrupted, NOW.date()).facts), 27)
        self.assertEqual(parse_weeks(raw, END - timedelta(days=1))[-1].asOf, END - timedelta(weeks=1))

    def test_exact_window_citations_required(self):
        packet = Packet(subject=SUBJECT, focus="reserves", facts=reserve_csv(data(), NOW.date()).facts, demo=False)
        self.assertIsNone(packet.evidence_issue(NOW))
        self.assertLess(len(packet.prompt().encode()), MAX_PACKET_BYTES // 2)
        compact = json.loads(packet.prompt())
        reconstructed = []
        for group in compact["groups"]:
            columns = group.pop("columns")
            for row in group.pop("rows"):
                reconstructed.append({**group, **dict(zip(columns, row, strict=True))})
        expected = [{"ref": f"E{i}", **fact.model_dump(mode="json", exclude_none=True, exclude={"url"})}
                    for i, fact in enumerate(packet.facts, 1)]
        self.assertEqual(reconstructed, expected)
        for refs in [["E1", "E2"], ["E11", "E13"], ["E12", "E16"], ["E12", "E24"]]:
            payload = result()
            payload["structured_output"]["observation"]["refs"] = refs
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_citations"):
                _parse(payload, packet, "test", NOW)
        payload["structured_output"]["observation"]["refs"] = ["E12", "E13"]
        self.assertEqual(_parse(payload, packet, "test", NOW).model, "vendor/actual-model")

    def test_combined_request_charged_once_and_public_mcp_parity(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_AUTO": "0",
        }, clear=True))
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "reserve.sqlite3")
        app = create_app(provider=DemoUsEquityProvider(), research_store=store)
        app.state.research.now = lambda: NOW
        seen = []

        def capture(request):
            seen.append(str(request.url))
            return httpx.Response(200, stream=httpx.ByteStream(data()))

        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client, \
                patch("backend.research_public._client", lambda: httpx.Client(transport=httpx.MockTransport(capture))), \
                patch("backend.research_claude._invoke", side_effect=AssertionError):
            preview = client.get(ROOT + "/preview?focus=reserves").raise_for_status().json()
            self.assertTrue(preview["refreshable"])
            self.assertFalse(preview["eligible"])
            self.assertFalse(seen)
            for _ in range(2):
                view = client.post(ROOT + "/refresh", headers=HEADERS, json={"focus": "reserves"}).raise_for_status().json()
                self.assertTrue(view["eligible"])
                self.assertFalse(view["refreshable"])
                self.assertEqual(view["publicUsage"]["requestsToday"], 1)
                self.assertEqual(len(view["reserveHistory"]), 53)
                self.assertEqual(view["prompt"], public_packet(store, "reserves", NOW)[1].prompt())
                self.assertNotIn("https", view["prompt"])
            self.assertEqual(seen, [URL])
