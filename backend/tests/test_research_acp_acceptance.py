"""Opt-in end-to-end acceptance for a real Claude ACP executable."""

import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import TestCase, skipUnless


@skipUnless(os.getenv("RICHMAN_TEST_REAL_ACP") == "1", "设置 RICHMAN_TEST_REAL_ACP=1 才运行真实 ACP 验收")
class RealACPAcceptanceTest(TestCase):
    def test_real_claude_acp_drives_auditable_task(self):
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run(
            [sys.executable, "scripts/acceptance_acp.py", "--timeout", "180"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            timeout=240,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        summary = json.loads(result.stdout)
        self.assertIn(summary["status"], {"completed", "needs_review"})
        self.assertGreater(summary["steps"], 0)
        self.assertGreater(summary["evidence"], 0)
