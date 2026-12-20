#!/usr/bin/env python3
"""auto-flow Git ガードの設置・確認・撤去・強制解除(abort)。

使い方: install_guards.py {install|check|uninstall|abort} [--repo PATH] [--mode auto|config|shim]
                          [--run-id RUN_ID]
結果は JSON 1行を stdout に出す。ok なら exit 0、それ以外は exit 1。
  config モード: git の設定ベースフック hook.auto-flow-guard-<event>.{command,event}
  shim モード  : hooks ディレクトリにシムを置く（既存フックは <event>.auto-flow-orig に退避して連鎖）
  abort        : running の state.json（--run-id 指定時は対象のみ、省略時は stale を含む全件）を
                 status="aborted" にアトミック更新してロックを解除する
"""
import argparse
import glob
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import af_common as C  # noqa: E402

GATE_SH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "af_gate.sh")


def git(cwd, *args, **kw):
    kw.setdefault("timeout", 30)
    return C.git(cwd, *args, **kw)


def name_of(event):
    return "%s-%s" % (C.HOOK_NAME_PREFIX, event)


def config_command(event):
    """設定ベースフックのコマンド。ガード一式が無ければ素通り(exit 0)。"""
    py, gate = shlex.quote(sys.executable), shlex.quote(GATE_SH)
    skip = '[ "$1" = prepared ] || exit 0; ' if event == "reference-transaction" else ""
    return 'f(){ %s[ -f %s ] || exit 0; exec /bin/sh %s %s %s "$@"; }; f' % (skip, gate, gate, py, event)


def shim_text(event):
    py, gate = shlex.quote(sys.executable), shlex.quote(GATE_SH)
    stdin_part = ': > "$tmp"' if event == "pre-commit" else 'cat > "$tmp"'
    early = ('[ "$1" = prepared ] || [ -x "$0.auto-flow-orig" ] || exit 0\n'
             if event == "reference-transaction" else "")
    return """#!/bin/sh
%s
%sorig="$0.auto-flow-orig"
tmp="$(mktemp "${TMPDIR:-/tmp}/afguard.XXXXXX")" || exit 1
trap 'rm -f "$tmp"' EXIT
%s
if [ -x "$orig" ]; then
  "$orig" "$@" < "$tmp" || exit $?
fi
[ -f %s ] || exit 0
/bin/sh %s %s %s "$@" < "$tmp"
exit $?
""" % (C.SHIM_MARKER, early, stdin_part, gate, gate, py, event)


def has_marker(path):
    try:
        with open(path, encoding="utf-8") as f:
            return C.SHIM_MARKER in f.read()
    except Exception:
        return False


def config_supported():
    """使い捨てリポジトリで設定ベースフックが reference-transaction で発火するか確認する。"""
    try:
        with tempfile.TemporaryDirectory(prefix="af probe ") as d:
            marker = os.path.join(d, "marker")
            repo = os.path.join(d, "r")
            os.mkdir(repo)
            iso = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
            if git(repo, "init", "-q", env=iso)[0] != 0:
                return False
            cmd = "%s -B -c %s" % (shlex.quote(sys.executable), shlex.quote(
                "import sys;open(%r,'a').write(' '.join(sys.argv[1:])+chr(10))" % marker))
            git(repo, "config", "hook.af-probe.command", cmd)
            git(repo, "config", "hook.af-probe.event", "reference-transaction")
            git(repo, "-c", "user.name=p", "-c", "user.email=p@p", "-c", "commit.gpgsign=false",
                "commit", "--allow-empty", "-q", "-m", "p",
                env={"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
            with open(marker, encoding="utf-8") as f:
                return "prepared" in f.read()
    except Exception:
        return False


class Ctx:
    def __init__(self, repo):
        rc, out = git(repo, "rev-parse", "--show-toplevel")
        self.top = out.strip() if rc == 0 else None
        self.hooks_dir = None
        if self.top:
            rc, out = git(self.top, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
            if rc == 0:
                self.hooks_dir = out.strip()


def result(action, mode=None, ok=False, reason=None, ctx=None, events=None, chained=None,
           probe="skipped"):
    rc, out = git(".", "--version")
    return {"ok": ok, "action": action, "mode": mode,
            "hooks_dir": ctx.hooks_dir if ctx else None,
            "events": events or {}, "chained": chained or [], "probe": probe,
            "git_version": out.strip(), "reason": reason}


def detect_mode(ctx):
    rc, out = git(ctx.top, "config", "--local", "--get-regexp", r"^hook\.%s-" % C.HOOK_NAME_PREFIX)
    if rc == 0 and out.strip():
        return "config"
    if ctx.hooks_dir:
        for ev in C.EVENTS:
            if has_marker(os.path.join(ctx.hooks_dir, ev)):
                return "shim"
    return None


def probe(ctx):
    rc, out = git(ctx.top, "rev-parse", "-q", "--verify", "HEAD")
    sha = out.strip() if rc == 0 else None
    if not sha:
        rc, out = git(ctx.top, "hash-object", "-t", "tree", "-w", "--stdin", input="")
        sha = out.strip() if rc == 0 else None
    if not sha:
        return "skipped"
    env = dict(os.environ)
    for k in ("GIT_DIR", "GIT_WORK_TREE"):
        env.pop(k, None)
    try:
        r = subprocess.run(["git", "-C", ctx.top, "update-ref", C.PROBE_REF, sha],
                           capture_output=True, text=True, timeout=30, check=False, env=env)
    except Exception:
        return "skipped"
    if r.returncode != 0 and C.GUARD_TAG in r.stderr:
        return "denied"
    if r.returncode == 0:
        git(ctx.top, "update-ref", "-d", C.PROBE_REF)
    return "not_denied"


def do_check(ctx, action="check"):
    mode = detect_mode(ctx)
    events = {}
    for ev in C.EVENTS:
        st = "missing"
        if mode == "config":
            rc, out = git(ctx.top, "hook", "list", ev)
            if rc == 0 and name_of(ev) in out:
                st = "ok"
        elif mode == "shim":
            p = os.path.join(ctx.hooks_dir, ev)
            if has_marker(p) and os.access(p, os.X_OK):
                st = "ok"
        events[ev] = st
    pr = probe(ctx)
    ok = mode is not None and all(v == "ok" for v in events.values()) and pr == "denied"
    reason = None
    if not ok:
        reason = ("ガード未設置" if mode is None else
                  "設置不備: %s / probe=%s" % (
                      ",".join(e for e, v in events.items() if v != "ok") or "-", pr))
    return result(action, mode, ok, reason, ctx, events, probe=pr)


def install_config(ctx):
    events = {}
    for ev in C.EVENTS:
        n = "hook.%s" % name_of(ev)
        for key, val in (("command", config_command(ev)), ("event", ev)):
            rc, _ = git(ctx.top, "config", "--local", "--replace-all", "%s.%s" % (n, key), val)
            if rc != 0:
                return None, "git config の書き込みに失敗: %s.%s" % (n, key)
        git(ctx.top, "config", "--local", "--unset-all", n + ".enabled")
        events[ev] = "installed"
    return events, None


def install_shim(ctx):
    rc, out = git(ctx.top, "config", "--show-scope", "--get", "core.hooksPath")
    if rc == 0 and out.strip():
        scope = out.split()[0]
        if scope != "local":
            return None, None, "全リポジトリ共通の hooks ディレクトリには設置しない（core.hooksPath: %s スコープ）" % scope
        hd = os.path.realpath(ctx.hooks_dir)
        top = os.path.realpath(ctx.top)
        if hd.startswith(top + os.sep):
            rc, out = git(ctx.top, "ls-files", "--", hd)
            if rc == 0 and out.strip():
                return None, None, "core.hooksPath が Git 管理下のため設置しない"
    hd = ctx.hooks_dir
    os.makedirs(hd, exist_ok=True)
    events, chained = {}, []
    for ev in C.EVENTS:
        p = os.path.join(hd, ev)
        orig = p + ".auto-flow-orig"
        if os.path.exists(p) and not has_marker(p) and os.path.exists(orig):
            with open(p, "rb") as a, open(orig, "rb") as b:
                if a.read() != b.read():
                    return None, None, "%s.auto-flow-orig が既に存在し内容が異なるため中止" % ev
    for ev in C.EVENTS:
        p = os.path.join(hd, ev)
        orig = p + ".auto-flow-orig"
        st = "installed"
        if os.path.lexists(p):
            if has_marker(p):
                st = "ok"
            else:
                if os.path.exists(orig):
                    os.remove(p)
                else:
                    os.replace(p, orig)
                st = "chained"
                chained.append(ev)
        with open(p, "w", encoding="utf-8") as f:
            f.write(shim_text(ev))
        os.chmod(p, 0o755)
        events[ev] = st
    return events, chained, None


def _atomic_write(d, name, obj, mode=0o644):
    target = os.path.join(d, name)
    file_mode = mode
    if os.path.exists(target):
        try:
            file_mode = stat.S_IMODE(os.stat(target).st_mode)
        except Exception:
            file_mode = mode
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp, file_mode)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise


def do_install(ctx, mode):
    if mode == "auto":
        mode = "config" if config_supported() else "shim"
    if mode == "config":
        events, err = install_config(ctx)
        chained = []
    else:
        events, chained, err = install_shim(ctx)
    if err:
        return result("install", mode, False, err, ctx)
    r = do_check(ctx, "install")
    r["chained"] = chained
    for ev, st in events.items():
        if r["events"].get(ev) == "ok":
            r["events"][ev] = st
    return r


def do_uninstall(ctx, mode):
    try:
        run = C.find_active_run(ctx.top)
    except RuntimeError:
        run = True
    if run:
        return result("uninstall", None, False, "実行中(state.json running)は撤去できません", ctx)
    events = {}
    if mode in ("auto", "config"):
        for ev in C.EVENTS:
            git(ctx.top, "config", "--local", "--remove-section", "hook.%s" % name_of(ev))
            events[ev] = "removed"
    if mode in ("auto", "shim") and ctx.hooks_dir and os.path.isdir(ctx.hooks_dir):
        for ev in C.EVENTS:
            p = os.path.join(ctx.hooks_dir, ev)
            orig = p + ".auto-flow-orig"
            if has_marker(p):
                os.remove(p)
                events[ev] = "removed"
            if os.path.exists(orig) and not os.path.exists(p):
                os.replace(orig, p)
                events[ev] = "restored"
    return result("uninstall", None, True, None, ctx, events)


def _is_valid_run_id(run_id):
    return (isinstance(run_id, str)
            and run_id not in ("", ".", "..")
            and "/" not in run_id
            and "\\" not in run_id
            and os.path.basename(run_id) == run_id)


def _abort_state_file(path, rid, now_iso, require_running_raw=False):
    """対象 state.json を必要に応じて aborted に更新する。更新したら True。"""
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    d = os.path.dirname(path)
    try:
        state = json.loads(raw)
    except Exception:
        if require_running_raw and not re.search(r'"status"\s*:\s*"running"', raw):
            return False
        recovered = {
            "schema_version": 2,
            "run_id": rid,
            "status": "aborted",
            "stop_reason": "manual_abort_corrupt_state",
            "updated_at": now_iso,
        }
        _atomic_write(d, "state.json", recovered)
        return True
    if not isinstance(state, dict):
        if require_running_raw:
            return False
        recovered = {
            "schema_version": 2,
            "run_id": rid,
            "status": "aborted",
            "stop_reason": "manual_abort_corrupt_state",
            "updated_at": now_iso,
        }
        _atomic_write(d, "state.json", recovered)
        return True
    if state.get("status") != "running":
        return False
    state["status"] = "aborted"
    state["updated_at"] = now_iso
    state["stop_reason"] = "manual_abort"
    _atomic_write(d, "state.json", state)
    return True


def do_abort(ctx, run_id=None):
    cur_mode = detect_mode(ctx)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    aborted = []
    if run_id is not None:
        if not _is_valid_run_id(run_id):
            r = result("abort", cur_mode, False, "run_id が不正です", ctx)
            r["aborted"] = []
            return r
        targets = []
        for root in C.candidate_roots(ctx.top):
            p = os.path.join(root, ".auto-flow", run_id, "state.json")
            if os.path.isfile(p):
                targets.append(p)
        if not targets:
            r = result("abort", cur_mode, False, "指定された run_id が見つかりません: %s" % run_id, ctx)
            r["aborted"] = []
            return r
        for p in targets:
            if _abort_state_file(p, run_id, now_iso, require_running_raw=False):
                if run_id not in aborted:
                    aborted.append(run_id)
        r = result("abort", cur_mode, True, None, ctx)
        r["aborted"] = aborted
        return r

    for root in C.candidate_roots(ctx.top):
        for p in sorted(glob.glob(os.path.join(root, ".auto-flow", "*", "state.json"))):
            rid = os.path.basename(os.path.dirname(p))
            if _abort_state_file(p, rid, now_iso, require_running_raw=True):
                if rid not in aborted:
                    aborted.append(rid)
    r = result("abort", cur_mode, True, None, ctx)
    r["aborted"] = aborted
    return r


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("install", "check", "uninstall", "abort"))
    ap.add_argument("--repo", default=".")
    ap.add_argument("--mode", choices=("auto", "config", "shim"), default="auto")
    ap.add_argument("--run-id", default=None)
    a = ap.parse_args(argv)
    try:
        ctx = Ctx(a.repo)
        if not ctx.top:
            r = result(a.action, None, False, "Git リポジトリではありません")
            if a.action == "abort":
                r["aborted"] = []
        elif a.action == "install":
            r = do_install(ctx, a.mode)
        elif a.action == "check":
            r = do_check(ctx)
        elif a.action == "abort":
            r = do_abort(ctx, a.run_id)
        else:
            r = do_uninstall(ctx, a.mode)
    except Exception as e:
        r = result(a.action, None, False, "内部エラー: %s: %s" % (type(e).__name__, e))
        if a.action == "abort":
            r["aborted"] = []
    sys.stdout.write(json.dumps(r, ensure_ascii=False) + "\n")
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
