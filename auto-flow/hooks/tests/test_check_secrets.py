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

    def run_check(self, *extra_args):
        r = subprocess.run(
            [sys.executable, CHECK_SECRETS] + list(extra_args),
            cwd=self.fx.repo, env=self.fx.env,
            capture_output=True, text=True, timeout=30
        )
        return r.returncode, json.loads(r.stdout)

    def _write(self, relpath, content):
        full = os.path.join(self.fx.repo, relpath)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)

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
        kintone_hdr = '"X-Cybozu-' + 'API-Token": "' + "abcdefghijklmnopqrstuvwxyz1234567890" + '"'
        code = (
            "const headers = {" + kintone_hdr + "};\n"
            'Logger.log("debug");\n'
        )
        self._write("app.js", code)
        self.fx.sh("git add app.js")
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertTrue(data["has_critical"])
        self.assertTrue(data["has_warnings"])
        self.assertTrue(any(s["type"] == "Kintone API Header" for s in data["secrets"]))

    def test_clean_change_passes(self):
        self._write("clean.js", "function add(a, b) { return a + b; }\n")
        self.fx.sh("git add clean.js")
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertFalse(data["has_critical"])
        self.assertFalse(data["has_warnings"])

    def test_doc_and_test_files_suppress_generic_and_debug_but_detect_real_tokens(self):
        # ドキュメント・テストファイルでは Generic Secret とデバッグ文を抑止する
        self._write(
            "README.md",
            "# 設定手順\n"
            'api_key = "HardcodedLookingVal98765"\n'
            'console.log("example");\n'
            'Logger.log("gas sample");\n',
        )
        self._write(
            "docs/notes.txt",
            'secret = "AnotherHardcodedVal98765"\n'
            "pdb.set_trace()\n",
        )
        self._write(
            "tests/test_app.py",
            'API_SECRET = "HardcodedLookingVal98765"\n'
            "bread = 'ok'\n"
            "break" + "point()\n",
        )
        self._write(
            "src/app.spec.ts",
            'const token = "HardcodedLookingVal98765";\n'
            'console.log("test output");\n',
        )
        self.fx.sh("git add README.md docs/notes.txt tests/test_app.py src/app.spec.ts")
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertFalse(data["has_critical"], data)
        self.assertFalse(data["has_warnings"], data)

        # 同じドキュメント・テストファイルでも明確な実トークンは引き続き検出する
        aws_key = "AKIA" + "0123456789ABCDEF"
        gh_tok = "ghp_" + ("A1b2C3d4E5f6" * 3)
        self._write("README.md", "key: " + aws_key + "\n")
        self._write("tests/test_app.py", 'TOK = "' + gh_tok + '"\n')
        self.fx.sh("git add README.md tests/test_app.py")
        rc2, data2 = self.run_check()
        self.assertEqual(rc2, 0)
        self.assertTrue(data2["has_critical"], data2)
        found_types = {(s["type"], s.get("file")) for s in data2["secrets"]}
        self.assertIn(("AWS Access Key", "README.md"), found_types)
        self.assertIn(("GitHub Token", "tests/test_app.py"), found_types)

    def test_code_files_suppress_comments_placeholders_refs_types_and_python_print(self):
        py_code = (
            '# api_key = "HardcodedInComment98765"\n'
            "# pdb.set_" + "trace()\n"
            "import os\n"
            'env_secret = os.environ.get("APP_SECRET")\n'
            "api_key = env_secret\n"
            'sample_key = "your_api_key_here"\n'
            'dummy_secret = "dummy_secret_12345"\n'
            'placeholder_token = "<insert-token-here>"\n'
            'masked_password = "xxxxxxxxxxxx"\n'
            'repeated_token = "aaaaaaaaaaaa"\n'
            'tpl_secret = "${APP_SECRET_KEY}"\n'
            'token_url = "https://auth.internal/oauth/token"\n'
            "max_tokens = 4096\n"
            'db_tpl = "postgres://user:password@localhost:5432/app"\n'
            'db_tpl2 = "postgres://admin:<password>@localhost:5432/app"\n'
            'print("CLI normal output: console.log is text in py")\n'
        )
        ts_code = (
            '// const secret = "HardcodedInComment98765";\n'
            "/*\n"
            ' * api_key = "HardcodedInJsDoc98765"\n'
            ' * console.log("in comment");\n'
            " */\n"
            "export interface AuthOptions {\n"
            "  token: string;\n"
            "  api_key: SecretToken;\n"
            "  password?: string | undefined;\n"
            "}\n"
            "export function init(inputToken: string) {\n"
            "  const cfg = { token: inputToken };\n"
            "  return cfg;\n"
            "}\n"
        )
        yml_code = (
            "# password: HardcodedInYamlComment99\n"
            "api_key: $ENV_API_KEY\n"
            "secret: changeme_123456\n"
            "token_type: BearerAuthentication\n"
        )
        self._write("service.py", py_code)
        self._write("client.ts", ts_code)
        self._write("config.yml", yml_code)
        self.fx.sh("git add service.py client.ts config.yml")
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertFalse(data["has_critical"], data)
        self.assertFalse(data["has_warnings"], data)

    def test_code_files_detect_real_generic_secrets_db_uri_and_debuggers(self):
        real_val = "Pr0dS3cr3t" + "_Key987654"
        db_uri = "postgres://" + "dbadmin:" + "Pr0dDbP4ss99@" + "db.internal:5432/main"
        self._write(
            "service.py",
            'api_key = "' + real_val + '"\n'
            'DB_URL = "' + db_uri + '"\n'
            "break" + "point()\n",
        )
        self._write(
            "client.ts",
            'console.log("leftover debug");\n',
        )
        self._write(
            "settings.yaml",
            "api_secret: " + real_val + "\n",
        )
        self.fx.sh("git add service.py client.ts settings.yaml")
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertTrue(data["has_critical"], data)
        self.assertTrue(data["has_warnings"], data)

        sec_by_file = {(s["type"], s.get("file")) for s in data["secrets"]}
        self.assertIn(("Generic Secret", "service.py"), sec_by_file)
        self.assertIn(("DB Connection String", "service.py"), sec_by_file)
        self.assertIn(("Generic Secret", "settings.yaml"), sec_by_file)

        dbg_files = {d.get("file") for d in data["debug_statements"]}
        self.assertEqual(dbg_files, {"service.py", "client.ts"})

    def test_non_ascii_filepath_hunk_tracking(self):
        self._write(
            "仕様書/設計メモ.md",
            "# メモ\n"
            'api_key = "' + "Pr0dS3cr3t_Doc98765" + '"\n'
            'console.log("doc sample");\n',
        )
        self._write(
            "モジュール/処理.js",
            'console.warn("残存デバッグ");\n',
        )
        self.fx.sh("git add '仕様書/設計メモ.md' 'モジュール/処理.js'")
        rc, data = self.run_check()
        self.assertEqual(rc, 0)
        self.assertIn("仕様書/設計メモ.md", data["staged_files"])
        self.assertIn("モジュール/処理.js", data["staged_files"])
        self.assertFalse(data["has_critical"], data)
        self.assertTrue(data["has_warnings"], data)
        self.assertEqual([d.get("file") for d in data["debug_statements"]], ["モジュール/処理.js"])

    def test_base_option_and_invalid_base_rejected(self):
        base_sha = self.fx.rev("HEAD")
        stripe_key = "sk_live_" + ("9aBcDeFgHiJkLmNoPqRsTuVwXyZ1")
        self._write(
            "payment.js",
            'const k = "' + stripe_key + '";\n'
            'console.log("committed debug");\n',
        )
        self.fx.sh("git add payment.js && git commit -qm 'add payment'")

        # ステージは空なので引数なしでは no_changes
        rc0, d0 = self.run_check()
        self.assertEqual(rc0, 0)
        self.assertEqual(d0["status"], "no_changes")

        # --base <base_sha> でコミット済み範囲を検査して検出
        rc1, d1 = self.run_check("--base", base_sha)
        self.assertEqual(rc1, 0)
        self.assertEqual(d1["status"], "ok")
        self.assertEqual(d1["staged_files"], ["payment.js"])
        self.assertTrue(d1["has_critical"])
        self.assertTrue(d1["has_warnings"])
        self.assertTrue(any(s["type"] == "Stripe Live Key" and s.get("file") == "payment.js"
                            for s in d1["secrets"]))

        # --base HEAD では差分なし
        rc_head, d_head = self.run_check("--base", "HEAD")
        self.assertEqual(rc_head, 0)
        self.assertEqual(d_head["status"], "no_changes")

        # 不正な --base 指定（ハイフン始まり・空白・存在しないコミット）はエラー終了 (exit 1)
        for bad in ("--base=-bad", "--base=   ", "--base=nonexistent_ref_12345"):
            with self.subTest(bad=bad):
                rc_err, d_err = self.run_check(bad)
                self.assertEqual(rc_err, 1)
                self.assertEqual(d_err["status"], "error")


if __name__ == "__main__":
    unittest.main()
