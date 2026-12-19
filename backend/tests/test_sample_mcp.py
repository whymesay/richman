"""Exercise the same disposable stdio server used by the Claude Code launcher."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from mcp import ClientSession, StdioServerParameters, stdio_client


class SampleMcpTest(IsolatedAsyncioTestCase):
    async def test_launcher_ignores_inherited_live_archive_and_exposes_only_read_only_tools(self):
        root = Path(__file__).resolve().parents[2]
        config = json.loads((root / "scripts/claude-sample.json").read_text())["mcpServers"]["richman"]
        self.assertEqual((config["type"], config["command"]), ("stdio", ".venv/bin/python"))
        with TemporaryDirectory() as tmp:
            private = Path(tmp) / "production.sqlite3"
            params = StdioServerParameters(command=sys.executable, args=config["args"], cwd=root, env={
                "RICHMAN_DATA_MODE": "live", "RICHMAN_RESEARCH_DB": str(private), "RICHMAN_MCP_LOCAL_DATA": "0",
            })
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                available = (await client.list_tools()).tools
                self.assertTrue(all(t.annotations.read_only_hint and not t.annotations.destructive_hint for t in available))
                risk = await client.call_tool("portfolio_risk", {"sessions": 20})
                self.assertFalse(risk.is_error)
                review = risk.structured_content
                self.assertEqual(len(review["groups"]), 2)
                self.assertTrue(all(group["demo"] for group in review["groups"]))
                self.assertEqual(review["flows"][0]["netInvested"], -13)
                signals = await client.call_tool("market_signals", {"instrument_id": "XNAS:QQQ"})
                self.assertFalse(signals.is_error)
                row, = signals.structured_content["rows"]
                self.assertEqual(row["source"], "demo")
                self.assertIsNotNone(row["cmf20"])
                calendar = await client.call_tool("earnings_analysis", {"instrument_id": "XNAS:AAPL"})
                self.assertFalse(calendar.is_error)
                self.assertTrue(calendar.structured_content["demo"])
            self.assertFalse(private.exists())
