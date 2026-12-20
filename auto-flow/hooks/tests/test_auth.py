"""時刻解析(parse_iso)・stale running 自動失効・install_guards.py abort・バイトコード抑止の検証。"""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _util import INSTALL, RUN_ID, WORK, ConfigModeMixin, Fixture, ShimModeMixin  # noqa: E402

HOOKS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL_ROOT = os.path.dirname(HOOKS_DIR)
sys.path.insert(0, HOOKS_DIR)
import af_common as C  # noqa: E402

TAG = "[auto-flow guard]"
KEYS = {"ok", "action", "mode", "hooks_dir", "events", "chained", "probe", "git_version", "reason"}


def iso(delta=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta)).isoformat()


class TestParseIso(unittest.TestCase):
    def test_formats(self):
        base = C.parse_iso("2026-01-02T03:04:05+00:00")
        self.assertIsNotNone(base)
        for s in ("2026-01-02T03:04:05Z", "2026-01-02T03:04:05+0000",
                  "2026-01-02T12:04:05+09:00", "2026-01-02T12:04:05+0900"):
            with self.subTest(s=s):
                self.assertEqual(C.parse_iso(s), base)
        for n in range(1, 10):
            s = "2026-01-02T03:04:05." + "5" * n + "Z"
            with self.subTest(frac=n):
                v = C.parse_iso(s)
                self.assertIsNotNone(v)
                self.assertAlmostEqual(v - base, float("0." + "5" * n), places=5)
        self.assertAlmostEqual(C.parse_iso("2026-01-02T12:04:05.123+0900") - base, 0.123, places=5)
        naive = C.parse_iso("2026-01-02T03:04:05")
        self.assertEqual(naive, datetime(2026, 1, 2, 3, 4, 5).timestamp())
        for bad in ("garbage", "", "2026-13-99T00:00:00Z", None, 5, "2026-01-02T03:04:05+9"):
            with self.subTest(bad=bad):
                self.assertIsNone(C.parse_iso(bad))


class StaleRunningTests:
    MODE = None
    fx = None

    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture()
        r = cls.fx.install(cls.MODE)
        assert r["ok"] and r["mode"] == cls.MODE and r["probe"] == "denied", r

    @classmethod
    def tearDownClass(cls):
        cls.fx.close()

    def setUp(self):
        self.fx.env.pop("AUTO_FLOW_STALE_SECONDS", None)
        r = self.fx.install(self.MODE)
        self.assertTrue(r["ok"], r)
        self.fx.reset_main()

    def tearDown(self):
        self.fx.env.pop("AUTO_FLOW_STALE_SECONDS", None)

    def test_fresh_running_blocks_protect_and_uninstall(self):
        fx = self.fx
        fx.write_state("running", started_at=iso(0))
        self.assertIsNotNone(C.find_active_run(fx.repo))
        rc, _, err = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertNotEqual(rc, 0)
        self.assertEqual(fx.rev("main"), fx.m0)
        self.assertIn(TAG, err)
        self.assertIn("install_guards.py abort", err)
        rc_u, ru = fx.installer("uninstall", self.MODE)
        self.assertEqual(rc_u, 1)
        self.assertFalse(ru["ok"])

    def test_stale_started_at_expires_and_allows_merge_and_uninstall(self):
        fx = self.fx
        fx.write_state("running", started_at=iso(-90000))
        self.assertIsNone(C.find_active_run(fx.repo))
        rc, _, err = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertEqual(rc, 0, err)
        self.assertEqual(fx.rev("main"), fx.w0)
        rc_u, ru = fx.installer("uninstall", self.MODE)
        self.assertEqual(rc_u, 0, ru)
        self.assertTrue(ru["ok"])

    def test_timestamp_priority_updated_resumed_started(self):
        fx = self.fx
        # started_at が古くても updated_at が新鮮なら保護継続
        fx.write_state("running", started_at=iso(-90000), updated_at=iso(-60))
        self.assertIsNotNone(C.find_active_run(fx.repo))
        rc, _, _ = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertNotEqual(rc, 0)
        self.assertEqual(fx.rev("main"), fx.m0)

        # started_at が古くても resumed_at が新鮮なら保護継続
        fx.reset_main()
        fx.write_state("running", started_at=iso(-90000), resumed_at=iso(-60))
        self.assertIsNotNone(C.find_active_run(fx.repo))
        rc, _, _ = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertNotEqual(rc, 0)
        self.assertEqual(fx.rev("main"), fx.m0)

        # updated_at が24時間超前なら stale と判定される
        fx.reset_main()
        fx.write_state("running", started_at=iso(-100000), resumed_at=iso(-95000), updated_at=iso(-90000))
        self.assertIsNone(C.find_active_run(fx.repo))
        rc, _, err = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertEqual(rc, 0, err)
        self.assertEqual(fx.rev("main"), fx.w0)

    def test_mtime_fallback_when_no_timestamps(self):
        fx = self.fx
        state_path = os.path.join(fx.run_dir, "state.json")
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump({"run_id": RUN_ID, "status": "running", "base_branch": "main", "work_branch": WORK}, f)
        # 作成直後は mtime が新鮮なのでブロックされる
        self.assertIsNotNone(C.find_active_run(fx.repo))
        rc, _, _ = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertNotEqual(rc, 0)
        self.assertEqual(fx.rev("main"), fx.m0)

        # mtime を25時間前に変更すると stale 失効する
        fx.sh("git switch -q %s" % WORK)
        old_ts = time.time() - 90000
        os.utime(state_path, (old_ts, old_ts))
        self.assertIsNone(C.find_active_run(fx.repo))
        rc, _, err = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertEqual(rc, 0, err)
        self.assertEqual(fx.rev("main"), fx.w0)

    def test_env_override_stale_seconds(self):
        fx = self.fx
        fx.write_state("running", started_at=iso(-25))
        # 既定(86400s)ではブロックされる
        rc, _, _ = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertNotEqual(rc, 0)
        self.assertEqual(fx.rev("main"), fx.m0)

        # 異常値は既定値へフォールバックして引き続きブロック
        for bad in ("0", "-10", "not-a-number"):
            fx.sh("git switch -q %s" % WORK)
            fx.env["AUTO_FLOW_STALE_SECONDS"] = bad
            rc, _, _ = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
            self.assertNotEqual(rc, 0, bad)
            self.assertEqual(fx.rev("main"), fx.m0, bad)

        # AUTO_FLOW_STALE_SECONDS=10 で stale 失効
        fx.sh("git switch -q %s" % WORK)
        fx.env["AUTO_FLOW_STALE_SECONDS"] = "10"
        rc, _, err = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertEqual(rc, 0, err)
        self.assertEqual(fx.rev("main"), fx.w0)


class TestStaleRunningConfigMode(ConfigModeMixin, StaleRunningTests, unittest.TestCase):
    pass


class TestStaleRunningShimMode(ShimModeMixin, StaleRunningTests, unittest.TestCase):
    pass


class TestAbortCommand(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()

    def tearDown(self):
        self.fx.close()

    def _write_other_run(self, rid, obj=None, raw=None):
        d = os.path.join(self.fx.repo, ".auto-flow", rid)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "state.json")
        if raw is not None:
            with open(p, "w", encoding="utf-8") as f:
                f.write(raw)
        else:
            with open(p, "w", encoding="utf-8") as f:
                json.dump(obj, f)
        return p

    def test_run_id_cli_compat_on_install_and_check(self):
        fx = self.fx
        rc, r_inst = fx.installer("install", "config", extra=("--run-id", RUN_ID))
        self.assertEqual(rc, 0, r_inst)
        self.assertTrue(KEYS <= set(r_inst))
        self.assertTrue(r_inst["ok"])
        rc, r_chk = fx.installer("check", extra=("--run-id", RUN_ID))
        self.assertEqual(rc, 0, r_chk)
        self.assertTrue(KEYS <= set(r_chk))
        self.assertTrue(r_chk["ok"])

    def test_abort_all_unlocks_and_restores_fast_path(self):
        fx = self.fx
        copy_dir = os.path.join(fx.tmp, "skill-copy")
        shutil.copytree(SKILL_ROOT, copy_dir, ignore=shutil.ignore_patterns("tests", "__pycache__"))
        inst_copy = os.path.join(copy_dir, "hooks", "install_guards.py")
        gg_copy = os.path.join(copy_dir, "hooks", "git_guard.py")
        witness_log = os.path.join(fx.tmp, "witness.log")

        rc, r_inst = fx.installer("install", "config", script=inst_copy)
        self.assertEqual(rc, 0, r_inst)

        # fresh な running と stale な running を両方配置
        fx.write_state("running", started_at=iso(0))
        stale_id = "20250101-000000-stale"
        p_stale = self._write_other_run(stale_id, {
            "schema_version": 2, "run_id": stale_id, "status": "running",
            "base_branch": "main", "work_branch": WORK, "started_at": iso(-100000),
        })

        # abort 実行（--run-id 省略）で両方一括 aborted に更新
        rc, r_ab = fx.installer("abort", script=inst_copy)
        self.assertEqual(rc, 0, r_ab)
        self.assertTrue(KEYS <= set(r_ab))
        self.assertTrue(r_ab["ok"])
        self.assertEqual(sorted(r_ab["aborted"]), sorted([RUN_ID, stale_id]))

        for p in (os.path.join(fx.run_dir, "state.json"), p_stale):
            with open(p, encoding="utf-8") as f:
                st = json.load(f)
            self.assertEqual(st["status"], "aborted")
            self.assertEqual(st["stop_reason"], "manual_abort")
            self.assertIn("updated_at", st)

        # 2回目の abort は該当0件で冪等成功
        rc2, r_ab2 = fx.installer("abort", script=inst_copy)
        self.assertEqual(rc2, 0, r_ab2)
        self.assertEqual(r_ab2["aborted"], [])

        # 保護ブランチへの ff マージが可能になる
        rc_m, _, err = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertEqual(rc_m, 0, err)
        self.assertEqual(fx.rev("main"), fx.w0)

        # af_gate.sh の高速スキップ（Python 非起動）に復帰していることを witness で確認
        with open(gg_copy, "w", encoding="utf-8") as f:
            f.write("import sys\nopen(%r,'a').write(sys.argv[1]+'\\n')\n" % witness_log)
        rc_c, _, err = fx.sh("git commit -q --allow-empty -m after_abort && git branch after_abort_b")
        self.assertEqual(rc_c, 0, err)
        self.assertFalse(os.path.exists(witness_log))

        # uninstall も成功する
        rc_u, ru = fx.installer("uninstall", script=inst_copy)
        self.assertEqual(rc_u, 0, ru)
        self.assertTrue(ru["ok"])

    def test_abort_specific_run_id_keeps_other_running(self):
        fx = self.fx
        fx.install("config")
        fx.write_state("running", started_at=iso(0))
        other_id = "20260102-000000-other"
        p_other = self._write_other_run(other_id, {
            "schema_version": 2, "run_id": other_id, "status": "running",
            "base_branch": "main", "work_branch": WORK, "started_at": iso(0),
        })

        rc, r = fx.installer("abort", extra=("--run-id", RUN_ID))
        self.assertEqual(rc, 0, r)
        self.assertEqual(r["aborted"], [RUN_ID])

        with open(os.path.join(fx.run_dir, "state.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["status"], "aborted")
        with open(p_other, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["status"], "running")

        # もう一方の running が残っているため保護は継続
        rc_m, _, _ = fx.sh("git switch -q main && git merge --ff-only %s" % WORK)
        self.assertNotEqual(rc_m, 0)
        self.assertEqual(fx.rev("main"), fx.m0)

    def test_abort_invalid_or_missing_run_id_fails(self):
        fx = self.fx
        rc, r = fx.installer("abort", extra=("--run-id", "nonexistent-run"))
        self.assertEqual(rc, 1, r)
        self.assertFalse(r["ok"])
        self.assertEqual(r["aborted"], [])

        for bad in ("../escape", "..", ".", "a/b", "a\\b", ""):
            with self.subTest(bad=bad):
                rc, r = fx.installer("abort", extra=("--run-id", bad))
                self.assertEqual(rc, 1, r)
                self.assertFalse(r["ok"])
                self.assertEqual(r["aborted"], [])

    def test_abort_recovers_corrupt_running_state(self):
        fx = self.fx
        fx.install("config")
        fx.write_state(raw='{"status": "running", ')
        # 破損中は保護ブランチも作業ブランチコミットもブロックされる
        rc_c, _, _ = fx.sh("git commit -q --allow-empty -m blocked")
        self.assertNotEqual(rc_c, 0)

        rc, r = fx.installer("abort")
        self.assertEqual(rc, 0, r)
        self.assertEqual(r["aborted"], [RUN_ID])
        with open(os.path.join(fx.run_dir, "state.json"), encoding="utf-8") as f:
            st = json.load(f)
        self.assertEqual(st["status"], "aborted")
        self.assertEqual(st["stop_reason"], "manual_abort_corrupt_state")

        rc_c2, _, err = fx.sh("git commit -q --allow-empty -m unblocked")
        self.assertEqual(rc_c2, 0, err)


class TestBytecodeSuppression(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.copy = os.path.join(self.fx.tmp, "skill-clean")
        shutil.copytree(SKILL_ROOT, self.copy, ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"))
        self.env = dict(self.fx.env)
        self.env.pop("PYTHONDONTWRITEBYTECODE", None)

    def tearDown(self):
        self.fx.close()

    def _find_bytecode(self):
        found = []
        for root, dirs, files in os.walk(self.copy):
            if "__pycache__" in dirs:
                found.append(os.path.join(root, "__pycache__"))
            for fn in files:
                if fn.endswith((".pyc", ".pyo")):
                    found.append(os.path.join(root, fn))
        return found

    def test_no_pycache_generated_across_all_entrypoints(self):
        inst = os.path.join(self.copy, "hooks", "install_guards.py")
        chk = os.path.join(self.copy, "scripts", "check_secrets.py")

        # 1. install_guards.py install / check（-B なしで直接起動しても sys.dont_write_bytecode で抑止）
        for args in (["install", "--repo", self.fx.repo, "--mode", "auto"],
                     ["check", "--repo", self.fx.repo]):
            r = subprocess.run([sys.executable, inst] + args, env=self.env,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        # 2. running 中に Git フック (af_gate.sh -> git_guard.py) を発火させる
        self.fx.write_state("running")
        r_git = subprocess.run(
            ["bash", "-c", "echo x > nb.txt && git add nb.txt && git commit -qm ok && git update-ref refs/heads/main HEAD"],
            cwd=self.fx.repo, env=self.env, capture_output=True, text=True, timeout=60
        )
        self.assertNotEqual(r_git.returncode, 0)

        # 3. check_secrets.py を -B なしで直接起動
        r_cs = subprocess.run(
            [sys.executable, chk, "--base", self.fx.m0],
            cwd=self.fx.repo, env=self.env, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(r_cs.returncode, 0, r_cs.stdout + r_cs.stderr)

        # 4. abort & uninstall
        for args in (["abort", "--repo", self.fx.repo],
                     ["uninstall", "--repo", self.fx.repo]):
            r = subprocess.run([sys.executable, inst] + args, env=self.env,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        self.assertEqual(self._find_bytecode(), [])


if __name__ == "__main__":
    unittest.main()
