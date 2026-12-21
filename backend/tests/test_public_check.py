import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import get_args
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from backend.credentials import CredentialStore
from backend.integrations import IntegrationEdit, Integrations
from backend.research_claude import ClaudeConfig, analyze
from backend.research_public import refresh_feed
from backend.research_public_check import _compare_snapshots, check, configured_claude_config
from backend.research_public_packets import TOPICS, Topic, public_packet
from backend.research_store import ResearchStore
from backend.tests.test_public_mcp import seed
from backend.tests.test_research_claude import result
from backend.tests.test_research_microsoft import CUTOFF, QUARTER, microsoft_report, report


NOW = datetime(2026, 12, 18, 14, tzinfo=UTC)


class CheckTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "public.sqlite3"
        self.config = ClaudeConfig("/test/claude", True, 100000, 500000, "local_gateway", "vendor/example",
                                   {"ANTHROPIC_AUTH_TOKEN": "fake-token"})

    def test_maintenance_config_reads_system_settings_without_feature_environment_overrides(self):
        settings_db = self.path.with_name("research.sqlite3")
        credentials = CredentialStore(settings_db)
        settings = Integrations(credentials, automatic=False)
        settings.save(IntegrationEdit(
            revision=settings.view([]).revision,
            changes={"claudeEnabled": "0", "claudeProfile": "direct", "claudeModel": "saved-model"},
        ), ())
        with patch.dict("os.environ", {
            "RICHMAN_RESEARCH_DB": str(settings_db),
            "RICHMAN_CLAUDE_ENABLED": "1",
            "RICHMAN_CLAUDE_PROFILE": "local_gateway",
            "RICHMAN_CLAUDE_MODEL": "env-model",
        }):
            config = configured_claude_config(settings_db)
        self.assertFalse(config.enabled)
        self.assertEqual(config.profile, "direct")
        self.assertEqual(config.model, "saved-model")

    def test_offline_check_only_reports_safe_summary_and_verifies_evidence_reuse(self):
        self.assertEqual(check(self.path, self.config, NOW), {"status": "missing_archive"})
        self.assertFalse(self.path.exists())
        seed(self.path)
        store = ResearchStore(self.path)
        _, packet = public_packet(store, "curve", NOW)
        with patch("backend.research_claude._invoke", return_value=result()):
            analyze(store, self.config, packet, NOW)
        store.close()
        before = self.path.read_bytes()
        with patch("backend.research_public.fetch_public", side_effect=AssertionError), \
                patch("backend.research_claude._invoke", side_effect=AssertionError):
            summary = check(self.path, self.config, NOW)
        self.assertEqual(set(get_args(Topic)), set(TOPICS))
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["reports"], {"verified": 1, "invalid": 0})
        self.assertEqual(summary["routing"], {"matched": 0, "different": 1, "unverified": 0, "direct": 0})
        self.assertEqual(summary["daily"]["calls"], 1)
        self.assertEqual(summary["daily"]["estimatedUsd"], .02416)
        self.assertTrue(summary["topics"]["curve"]["reusable"])
        self.assertFalse(summary["topics"]["policy"]["eligible"])
        data = json.dumps(summary)
        for value in ("fake-token", "example.org", "unrelated", "private", str(self.path), "/test/claude"):
            self.assertNotIn(value, data)
        self.assertEqual(before, self.path.read_bytes())
        with store.connect() as db:
            db.execute("UPDATE claude_research_call SET result='{}'")
        broken = check(self.path, self.config, NOW)
        self.assertEqual(broken["status"], "invalid_archive")
        self.assertFalse(broken["topics"]["curve"]["eligible"])

    def test_preflight_reconciles_successful_model_reservation_and_price(self):
        seed(self.path)
        store = ResearchStore(self.path)
        self.addCleanup(store.close)
        _, packet = public_packet(store, "curve", NOW)
        with patch("backend.research_claude._invoke", return_value=result()):
            analyze(store, self.config, packet, NOW)
        for reserved, actual in [(99999, 24160), (100000, 24161), (-1, 24160), (100000, None)]:
            with store.connect() as db:
                db.execute("UPDATE claude_research_call SET reserved_micros=?,actual_micros=?", (reserved, actual))
            self.assertEqual(check(self.path, self.config, NOW), {"status": "invalid_usage"})

    def test_legacy_routing_requires_matching_key_and_valid_model_and_token_fields(self):
        seed(self.path)
        store = ResearchStore(self.path)
        self.addCleanup(store.close)
        _, packet = public_packet(store, "curve", NOW)
        with patch("backend.research_claude._invoke", return_value=result(modelUsage={self.config.model: {}})):
            item = analyze(store, self.config, packet, NOW)
        def replace(**fields):
            with store.connect() as db:
                raw = {**item.model_dump(mode="json"), **fields}
                db.execute("UPDATE claude_research_call SET result=?", (json.dumps(raw),))
        replace()
        self.assertEqual(check(self.path, self.config, NOW)["routing"]["matched"], 1)
        other = ClaudeConfig(None, False, 100000, 500000)
        self.assertEqual(check(self.path, other, NOW)["routing"]["unverified"], 1)
        for change in [{"model": "haiku"}, {"model": "one, one"}, {"model": "bad model"},
                       {"inputTokens": True}, {"outputTokens": -2}, {"estimatedUsd": "0.02416"}]:
            replace(**change)
            self.assertEqual(check(self.path, self.config, NOW)["status"], "invalid_archive", change)

    def test_stdio_check_handles_partial_archive_without_reading_other_paths(self):
        seed(self.path)
        before = self.path.read_bytes()
        with patch.dict("os.environ", {"RICHMAN_RESEARCH_DB": "private", "RICHMAN_PUBLIC_RESEARCH_DB": "wrong"}):
            summary = check(self.path, self.config, NOW, verify_mcp=True)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["mcp"], {
            "status": "ok", "available": 1, "topics": len(TOPICS), "citations": 1, "bundles": 4,
        })
        self.assertEqual(before, self.path.read_bytes())
        self.assertNotIn("private", json.dumps(summary))

    def test_mcp_differences_fail_closed_and_never_echo_untrusted_replies(self):
        seed(self.path)
        store = ResearchStore(self.path)
        self.addCleanup(store.close)
        client = AsyncMock()
        client.call_tool.return_value = Mock(is_error=False, structured_content={"status": "private_reply"})
        comparison = asyncio.run(_compare_snapshots(client, {"curve": public_packet(store, "curve", NOW)}))
        self.assertEqual(comparison, {"status": "snapshot_mismatch", "topic": "curve"})
        with patch("backend.research_public_check._verify_server", side_effect=ValueError("private_error")):
            summary = check(self.path, self.config, NOW, verify_mcp=True)
        self.assertEqual(summary["status"], "invalid_mcp")
        self.assertEqual(summary["mcp"], {"status": "unavailable"})
        self.assertNotIn("private", json.dumps(summary))

    def test_cash_view_uses_same_issuer_archive_and_omits_gross_margin(self):
        store = ResearchStore(self.path)
        with patch("backend.research_public.fetch_public", return_value=microsoft_report(report(), QUARTER, CUTOFF)):
            refresh_feed(store, "microsoft_ir", NOW)
        _, quality = public_packet(store, "MSFT", NOW)
        _, cash = public_packet(store, "MSFT.cash", NOW)
        self.assertEqual(cash.focus, "cash")
        self.assertLess(len(cash.prompt().encode()), len(quality.prompt().encode()))
        self.assertNotIn("毛利润", cash.prompt())
        self.assertIn("经营现金流", cash.prompt())
        self.assertNotIn("https://", cash.prompt())
        self.assertTrue(all(f in quality.facts for f in cash.facts))
        status = check(self.path, self.config, NOW)
        self.assertTrue(status["topics"]["MSFT.cash"]["eligible"])
        self.assertEqual(status["quarters"]["MSFT"], {
            "incomePairs": 1, "cashPairs": 1, "continuousIncome": False, "continuousCash": False,
            "localImports": 0, "unknownOrigins": 0, "missing": ["2026-03-31", "2025-12-31", "2025-09-30"],
        })
