from datetime import UTC, date, datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters, stdio_client

from backend.research_public import PublicBatch, PublicFact, refresh_feed
from backend.research_public_mcp import public_snapshot
from backend.research_public_packets import public_packet
from backend.research_store import ResearchStore


def seed(path: Path, **updates):
    store = ResearchStore(path)
    fact = PublicFact(label="美债期限利差", source="treasury", basis="10 年减 2 年", date=date(2025, 1, 3),
                      value=21, unit="bp", url="https://example.org/confidential-link").model_copy(update=updates)
    batch = PublicBatch(facts=[fact], fingerprint="private-digest")
    with patch("backend.research_public.fetch_public", return_value=batch):
        refresh_feed(store, "treasury", datetime(2025, 1, 4, 12, tzinfo=UTC))
    with store.connect() as db:
        db.execute("CREATE TABLE personal_notes(note TEXT)")
        db.execute("INSERT INTO personal_notes VALUES('unrelated private text')")
    store.close()


class PublicServerTest(IsolatedAsyncioTestCase):
    async def test_launch_manifest_only_exposes_public_projection(self):
        root = Path(__file__).resolve().parents[2]
        config = json.loads((root / "scripts/claude-public.json").read_text())["mcpServers"]["richman-public"]
        self.assertEqual((config["type"], config["command"]), ("stdio", ".venv/bin/python"))
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "public.sqlite3"
            seed(path)
            before = path.read_bytes()
            params = StdioServerParameters(command=sys.executable, args=config["args"], cwd=root, env={
                **config["env"], "RICHMAN_PUBLIC_RESEARCH_DB": str(path), "RICHMAN_RESEARCH_DB": str(path.with_suffix(".other")),
            })
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                tool, = (await client.list_tools()).tools
                self.assertEqual(tool.name, "public_snapshot")
                self.assertTrue(tool.annotations.read_only_hint)
                self.assertFalse(tool.annotations.open_world_hint)
                result = await client.call_tool("public_snapshot", {"topic": "curve"})
                self.assertFalse(result.is_error)
                data = result.structured_content
                self.assertEqual(data["status"], "archived")
                self.assertEqual(data["evidence"]["facts"][0]["value"], 21)
                self.assertNotIn("private", str(data))
                self.assertNotIn("http", str(data))
                self.assertNotIn(str(path), str(data))
                key = data["version"]
                batch = await client.call_tool("public_snapshot", {"topic": "macro", "view": "index"})
                self.assertFalse(batch.is_error)
                manifest = batch.structured_content
                self.assertEqual(manifest["versions"]["curve"], key)
                self.assertEqual(manifest["count"], 1)
                self.assertEqual(manifest["issues"]["inflation"], "empty")
                self.assertNotIn("private", str(manifest))
                self.assertNotIn("facts", str(manifest))
                check = await client.call_tool("public_snapshot", {
                    "topic": "macro", "view": "check", "version": manifest["version"]})
                self.assertEqual(check.structured_content["status"], "unchanged")
                self.assertNotIn("versions", check.structured_content)
                invalid = await client.call_tool("public_snapshot", {"topic": "all"})
                self.assertEqual(invalid.structured_content, {"status": "invalid_request"})
                extra = {"topic": "curve", "version": key}
                unchanged = await client.call_tool("public_snapshot", {**extra, "view": "check"})
                self.assertEqual(unchanged.structured_content["status"], "unchanged")
                self.assertNotIn("evidence", unchanged.structured_content)
                index = await client.call_tool("public_snapshot", {**extra, "view": "index"})
                self.assertEqual(index.structured_content["intervals"][0]["labels"], {"E1": "美债期限利差"})
                selected = await client.call_tool("public_snapshot", {**extra, "view": "select", "refs": ["E1"]})
                self.assertEqual(selected.structured_content["facts"], data["evidence"]["facts"])
                self.assertNotIn("private", str(selected.structured_content))
                rejected = await client.call_tool("public_snapshot", {**extra, "view": "select", "refs": ["E1", "E2"]})
                self.assertEqual(rejected.structured_content, {"status": "invalid_refs"})
                for bad in (["ledger"], ["E0"], [], ["E1"] * 17):
                    invalid = await client.call_tool("public_snapshot", {**extra, "view": "select", "refs": bad})
                    self.assertTrue(invalid.is_error)
                missing = await client.call_tool("public_snapshot", {"topic": "MU"})
                self.assertEqual(missing.structured_content, {"status": "empty"})
                invalid = await client.call_tool("public_snapshot", {"topic": "portfolio"})
                self.assertTrue(invalid.is_error)
            self.assertEqual(before, path.read_bytes())

    async def test_version_tracks_only_public_fields_and_refuses_changed_ordinals(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "public.sqlite3"
            seed(path)
            store = ResearchStore(path)
            with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live", "RICHMAN_MCP_LOCAL_DATA": "1",
                                          "RICHMAN_PUBLIC_RESEARCH_DB": str(path)}, clear=True):
                version = public_snapshot("curve", "check")["version"]
                bundle = public_snapshot("macro", "check")["version"]
                self.assertEqual(public_snapshot("capital", "check", bundle)["status"], "changed")
                self.assertEqual(public_snapshot("macro", "select", bundle, ["E1"])["status"], "invalid_request")
                self.assertEqual(public_snapshot("curve", "select", refs=["E1"])["status"], "invalid_refs")
                self.assertEqual(public_snapshot("curve", "select", version, ["E1", "E1"])["status"], "invalid_refs")
                with store.connect() as db:
                    db.execute("""UPDATE public_research_feed SET data=json_set(data, '$.facts[0].url', 'private')""")
                self.assertEqual(public_snapshot("curve", "check", version)["status"], "unchanged")
                self.assertEqual(public_snapshot("macro", "check", bundle)["status"], "unchanged")
                with store.connect() as db:
                    db.execute("""UPDATE public_research_feed SET data=json_set(data, '$.facts[0].value', 22)""")
                changed = public_snapshot("curve", "select", version, ["E1"])
                self.assertEqual(changed["status"], "changed")
                self.assertEqual(public_snapshot("macro", "check", bundle)["status"], "changed")
                self.assertNotEqual(changed["version"], version)
                self.assertNotIn("facts", changed)
                self.assertNotIn("evidence", changed)
                self.assertNotIn("private", str(changed))

                def racing(*args):
                    original = public_packet(*args)
                    with store.connect() as db:
                        db.execute("INSERT INTO personal_notes VALUES ('private')")
                    return original

                with patch("backend.research_public_mcp.public_packet", side_effect=racing) as read:
                    self.assertEqual(public_snapshot("curve"), {"status": "refreshing"})
                    self.assertEqual(read.call_count, 2)
                    self.assertEqual(public_snapshot("macro", "check", bundle), {"status": "refreshing"})
            store.close()

    async def test_wrong_permissions_paths_and_cache_injection_fail_closed(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "private.sqlite3"
            seed(path)
            with patch.dict("os.environ", {"RICHMAN_RESEARCH_DB": str(path),
                                         "RICHMAN_PUBLIC_RESEARCH_DB": str(path.with_suffix(".missing"))}, clear=True):
                self.assertEqual(public_snapshot("curve"), {"status": "restricted"})
                with patch.dict("os.environ", {"RICHMAN_MCP_LOCAL_DATA": "1"}):
                    self.assertEqual(public_snapshot("curve"), {"status": "restricted"})
                    with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live"}):
                        self.assertEqual(public_snapshot("curve"), {"status": "empty"})
                        self.assertFalse(path.with_suffix(".missing").exists())
            for field in ("label", "unit", "basis", "source"):
                corrupted = Path(tmp) / (field + ".sqlite3")
                seed(corrupted, **{field: "unapproved text"})
                with patch.dict("os.environ", {"RICHMAN_MCP_LOCAL_DATA": "1", "RICHMAN_DATA_MODE": "live",
                                              "RICHMAN_PUBLIC_RESEARCH_DB": str(corrupted)}, clear=True):
                    self.assertEqual(public_snapshot("curve"), {"status": "ineligible"})
