"""scripts/check_secrets.py の単体テスト。"""
import json
import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _util import Fixture  # noqa: E402

SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CHECK_SECRETS = os.path.join(SKILL_ROOT, "scripts", "check_secrets.py")


class TestCheckSecrets(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()

    def tearDown(self):
        self.fx.close()

    def run_check(self):
        r = subprocess.run(
            [sys.executable, CHECK_SECRETS],
            cwd=self.fx.repo, env=self.fx.env,
            capture_output=True, text=True, timeout=30
        )
        return r.returncode, json.loads(r.stdout)

    def test_no_staged_changes(self):
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "no_changes")

    def test_detects_kintone_gas_and_handoff_exclusions(self):
        self.fx.sh("touch plugin.ppk .clasprc.json && mkdir -p .handoff && echo x > .handoff/plan.md")
        self.fx.sh("git add -f plugin.ppk .clasprc.json .handoff/plan.md")
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertTrue(data["has_critical"])
        flagged = {item["file"] for item in data["excluded_files"]}
        self.assertEqual(flagged, {"plugin.ppk", ".clasprc.json", ".handoff/plan.md"})

    def test_detects_secrets_and_gas_debug_logs(self):
        code = (
            'const headers = {"X-Cybozu-API-Token": "abcdefghijklmnopqrstuvwxyz1234567890"};\n'
            'Logger.log("debug");\n'
        )
        with open(os.path.join(self.fx.repo, "app.js"), "w") as f:
            f.write(code)
        self.fx.sh("git add app.js")
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertTrue(data["has_critical"])
        self.assertTrue(data["has_warnings"])
        self.assertTrue(any(s["type"] == "Kintone API Header" for s in data["secrets"]))

    def test_clean_change_passes(self):
        with open(os.path.join(self.fx.repo, "clean.js"), "w") as f:
            f.write("function add(a, b) { return a + b; }\n")
        self.fx.sh("git add clean.js")
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertFalse(data["has_critical"])
        self.assertFalse(data["has_warnings"])


if __name__ == "__main__":
    unittest.main()
