#!/usr/bin/env python3
"""
auto-flow / git-push-automation 用: プッシュ前セキュリティチェックスクリプト
git diff --cached（または --base <sha> 指定時は <sha>...HEAD）の内容を解析し、
シークレット・除外ファイル・デバッグ文を検出してJSON出力する。
標準ライブラリのみ・Python 3.9 互換。
"""

import argparse
import json
import os
import re
import subprocess
import sys

sys.dont_write_bytecode = True

# シークレット検出パターン（git-push-automation/references/security_rules.md 準拠）
SECRET_PATTERNS = [
    {"name": "AWS Access Key",        "pattern": r"AKIA[0-9A-Z]{16}"},
    {"name": "GCP API Key",           "pattern": r"AIza[0-9A-Za-z\-_]{35}"},
    {"name": "GitHub Token",          "pattern": r"(gh[posr]_[0-9a-zA-Z]{36}|github_pat_[0-9a-zA-Z_]{22,})"},
    {"name": "Slack Token",           "pattern": r"xox[baprs]-[0-9A-Za-z\-]+"},
    {"name": "Stripe Live Key",       "pattern": r"[sp]k_live_[0-9a-zA-Z]{24,}"},
    {"name": "Kintone API Header",    "pattern": r'(?i)X-Cybozu-API-Token\s*["\']?\s*[:=]\s*["\'][A-Za-z0-9/+_=]{16,}["\']'},
    {"name": "DB Connection String",  "pattern": r"[a-z][a-z0-9+.\-]*://[^:/@\s'\"`]+:[^/@\s'\"`]+@"},
    {"name": "Generic Secret",        "pattern": r'(?i)(secret|api_key|apikey|password|passwd|token)\s*[:=]\s*["\']?[A-Za-z0-9/+_\-]{8,}["\']?'},
]

# 除外すべきファイルパターン（hooks/af_common.py の SENSITIVE_PATTERNS と同期）
EXCLUDED_FILE_PATTERNS = [
    r"\.env(\.(local|production|development|staging))?$",
    r"node_modules/",
    r"\.log$",
    r"\.DS_Store$",
    r"\.(pem|key|p12|pfx|ppk)$",
    r"(^|/)\.clasprc\.json$",
    r"credentials\.json$",
    r"service[-_]account\.json$",
    r"(^|/)\.auto-flow(/|$)",
    r"(^|/)\.handoff(/|$)",
    r"(^|/)\.env\.(?!example$|sample$|template$).+$",
    r"(^|/)id_(rsa|ed25519)$",
    r"\.keystore$",
    r"\.jks$",
]

DOC_EXTENSIONS = (".md", ".markdown", ".txt", ".rst")

JS_TS_GAS_EXTENSIONS = (
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".gs", ".gas", ".vue", ".svelte", ".html",
)

C_LIKE_COMMENT_EXTENSIONS = (
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".gs", ".gas", ".vue", ".svelte", ".css", ".scss", ".less",
    ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp",
    ".java", ".go", ".rs", ".swift", ".kt", ".kts", ".cs", ".php",
)

CODE_SOURCE_EXTENSIONS = (
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".gs", ".gas", ".vue", ".svelte", ".go", ".java", ".kt", ".kts",
    ".rb", ".rs", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp",
    ".cs", ".swift", ".php", ".scala", ".dart", ".lua",
)

NON_SECRET_KEY_SUFFIXES = (
    "_url", "_uri", "_path", "_file", "_dir", "_name", "_env", "_header",
    "_type", "_ttl", "_timeout", "_count", "_limit", "_length", "_len",
    "_regex", "_pattern", "_re",
)

NON_SECRET_EXACT_KEYS = frozenset({
    "max_tokens", "prompt_tokens", "completion_tokens", "total_tokens",
})

PLACEHOLDER_WORDS = (
    "example", "dummy", "placeholder", "sample", "test", "changeme",
    "your_", "your-", "replace", "todo", "fixme", "mock", "fake",
    "redact", "masked", "none", "null", "undefined", "default",
    "secret_here", "token_here", "key_here", "password_here",
)

TYPE_KEYWORDS = frozenset({
    "string", "boolean", "number", "integer", "optional",
    "any", "unknown", "never", "object", "symbol", "bigint",
    "bytes", "float", "double", "char", "void", "true", "false",
})

DB_TEMPLATE_PASSWORDS = frozenset({
    "password", "passwd", "pass", "pwd", "secret", "changeme",
    "example", "dummy", "placeholder", "sample", "test",
    "your_password", "your-password", "db_password",
})

_GENERIC_KEY_RE = re.compile(
    r"""(?i)(?:^|[^A-Za-z0-9_])(["']?)([A-Za-z0-9_]*(?:secret|api_key|apikey|password|passwd|token)[A-Za-z0-9_]*)\1\s*([:=])\s*"""
)

UNIVERSAL_DEBUG_PATTERNS = [
    r"\bpdb\.set_trace\b",
    r"\bbreakpoint\s*\(",
    r"\bbyebug\b",
    r"\bbinding\.pry\b",
]

JS_TS_GAS_DEBUG_PATTERNS = [
    r"\bconsole\.(log|warn)\b",
    r"\bLogger\.log\b",
    r"\bdebugger\b",
]


def _validate_base(base):
    if not isinstance(base, str) or not base.strip() or base.strip().startswith("-"):
        return None
    return base.strip()


def get_staged_diff(cwd=None, base=None):
    """ステージされた差分（または base...HEAD の差分）を取得"""
    if base is None:
        cmd = [
            "git", "-c", "core.quotepath=false",
            "diff", "--cached", "--unified=0",
            "--src-prefix=a/", "--dst-prefix=b/",
        ]
    else:
        b = _validate_base(base)
        if b is None:
            return None, "不正な --base 指定です"
        cmd = [
            "git", "-c", "core.quotepath=false",
            "diff", "--unified=0",
            "--src-prefix=a/", "--dst-prefix=b/",
            "%s...HEAD" % b,
        ]
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        return None, result.stderr
    return result.stdout, None


def get_staged_files(cwd=None, base=None):
    """ステージされたファイル一覧（または base...HEAD の変更ファイル一覧）を取得"""
    if base is None:
        cmd = ["git", "-c", "core.quotepath=false", "diff", "--cached", "--name-only"]
    else:
        b = _validate_base(base)
        if b is None:
            return [], "不正な --base 指定です"
        cmd = ["git", "-c", "core.quotepath=false", "diff", "--name-only", "%s...HEAD" % b]
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        return [], result.stderr
    return [f for f in result.stdout.strip().splitlines() if f], None


def iter_added_lines(diff_text):
    """diff テキストを走査し、追加行ごとに (line_num, current_file, raw_line, added_content) を yield する。"""
    current_file = None
    for line_num, line in enumerate(diff_text.splitlines(), 1):
        if line.startswith("diff --git "):
            current_file = None
            continue
        if line == "+++ /dev/null" or line.startswith("+++ /dev/null\t"):
            current_file = "/dev/null"
            continue
        if line.startswith("+++ b/"):
            current_file = line[6:].rstrip("\r")
            continue
        if line.startswith("+") and not line.startswith("+++"):
            if current_file != "/dev/null":
                yield (line_num, current_file, line, line[1:])


def _norm_path(filepath):
    if filepath is None:
        return None
    p = filepath.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def _ext_of(filepath):
    p = _norm_path(filepath)
    if not p:
        return ""
    return os.path.splitext(p)[1].lower()


def is_doc_file(filepath):
    if filepath is None:
        return False
    return _ext_of(filepath) in DOC_EXTENSIONS


def is_test_file(filepath):
    p = _norm_path(filepath)
    if not p:
        return False
    pl = p.lower()
    if re.search(r"(^|/)(tests?|__tests__)(/|$)", pl):
        return True
    base = os.path.basename(pl)
    return bool(
        re.match(r"^test_[^/]+\.[^/]+$", base)
        or re.match(r"^.+_test\.[^/]+$", base)
        or re.match(r"^.+\.(test|spec)\.[^/]+$", base)
    )


def is_js_ts_gas_file(filepath):
    if filepath is None:
        return True
    return _ext_of(filepath) in JS_TS_GAS_EXTENSIONS


def _is_star_comment(stripped):
    return stripped == "*" or (stripped.startswith("*") and len(stripped) > 1 and stripped[1].isspace())


def is_comment_line(added_content, filepath):
    if is_doc_file(filepath):
        return False
    s = added_content.lstrip()
    if not s:
        return False
    ext = _ext_of(filepath)
    if ext in (".html", ".xml"):
        return s.startswith(("<!--", "//", "/*", "*/"))
    if ext in (".sql", ".lua"):
        return s.startswith(("--", "/*", "*/"))
    if ext in C_LIKE_COMMENT_EXTENSIONS:
        return s.startswith(("//", "/*", "*/", "#!")) or _is_star_comment(s)
    return s.startswith(("#", "//", "/*", "*/", "<!--")) or _is_star_comment(s)


def _is_template_db_uri(matched_uri):
    """DB Connection String のうち明白なテンプレート・プレースホルダー表記のみ除外する。"""
    if "://" not in matched_uri:
        return False
    auth = matched_uri.split("://", 1)[1].rstrip("@")
    user, _, pw = auth.partition(":")
    for part in (user, pw):
        if re.search(r"\$\{[^}]*\}|\{\{[^}]*\}\}|%\([^)]+\)|<[^<>]+>", part):
            return True
        if part.startswith("$"):
            return True
        low_p = part.lower()
        if "xxx" in low_p or "***" in part or "..." in part:
            return True
    if pw.lower() in DB_TEMPLATE_PASSWORDS:
        return True
    return False


def _is_non_secret_key(key_low):
    if key_low in NON_SECRET_EXACT_KEYS:
        return True
    return key_low.endswith(NON_SECRET_KEY_SUFFIXES)


def _is_placeholder_or_low_entropy(val):
    low = val.lower()
    if any(w in low for w in PLACEHOLDER_WORDS):
        return True
    if re.search(r"<[^<>]+>", val):
        return True
    if "xxx" in low or "***" in val or "..." in val:
        return True
    if len(set(val)) <= 2:
        return True
    return False


def _is_secret_quoted_value(val):
    if len(val) < 8:
        return False
    if not re.match(r"^[\x21-\x7e]{8,}$", val):
        return False
    if "://" in val:
        return False
    if re.search(r"\$\{[^}]*\}|\{\{[^}]*\}\}|%\([^)]+\)", val):
        return False
    if re.match(r"^\$[A-Za-z_][A-Za-z0-9_]*$", val):
        return False
    if _is_placeholder_or_low_entropy(val):
        return False
    return True


def is_generic_secret_line(added_content, filepath):
    """Generic Secret の精緻化判定。ドキュメント・テスト・コメント・プレースホルダー・変数参照・型定義を除外する。"""
    if is_doc_file(filepath) or is_test_file(filepath) or is_comment_line(added_content, filepath):
        return False
    ext = _ext_of(filepath)
    for m in _GENERIC_KEY_RE.finditer(added_content):
        key_low = m.group(2).lower()
        if _is_non_secret_key(key_low):
            continue
        rhs = added_content[m.end():].strip()
        if not rhs:
            continue
        if rhs.startswith(('"""', "'''")):
            continue
        if rhs[0] in ('"', "'"):
            q = rhs[0]
            q_pat = r'^"((?:\\.|[^"\\])*)"(.*)$' if q == '"' else r"^'((?:\\.|[^'\\])*)'(.*)$"
            qm = re.match(q_pat, rhs)
            if not qm:
                continue
            val, tail = qm.group(1), qm.group(2).strip()
            if tail.startswith((".", "(")):
                continue
            if _is_secret_quoted_value(val):
                return True
        else:
            if ext in CODE_SOURCE_EXTENSIONS:
                continue
            clean = re.split(r"\s+#|\s+//", rhs, maxsplit=1)[0].strip()
            if not clean or clean.startswith("$"):
                continue
            if any(c in clean for c in "()[]{}.| \t"):
                continue
            if clean.lower() in TYPE_KEYWORDS:
                continue
            if re.match(r"^[A-Z][a-z]{2,}(?:[A-Z][a-z]{2,})*$", clean):
                continue
            if _is_placeholder_or_low_entropy(clean):
                continue
            if re.match(r"^[A-Za-z0-9/+_\-]{8,}$", clean):
                return True
    return False


def check_secrets(diff_text):
    """差分テキストからシークレットを検出"""
    findings = []
    for line_num, current_file, line, added_content in iter_added_lines(diff_text):
        for pat in SECRET_PATTERNS:
            name = pat["name"]
            if name == "Generic Secret":
                matched = is_generic_secret_line(added_content, current_file)
            elif name == "DB Connection String":
                matched = any(
                    not _is_template_db_uri(m.group(0))
                    for m in re.finditer(pat["pattern"], added_content)
                )
            else:
                matched = bool(re.search(pat["pattern"], added_content))
            if matched:
                item = {
                    "type": name,
                    "line": line_num,
                    "content": line[:120],
                }
                if current_file is not None:
                    item["file"] = current_file
                findings.append(item)
    return findings


def check_excluded_files(staged_files):
    """除外すべきファイルが含まれていないか確認"""
    findings = []
    for f in staged_files:
        norm = f.replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        for pat in EXCLUDED_FILE_PATTERNS:
            if re.search(pat, norm):
                findings.append({"file": f, "reason": pat})
                break
    return findings


def check_debug_statements(diff_text):
    """デバッグ文の残留チェック（Kintone / GAS / 明示的デバッガ対応）"""
    findings = []
    for line_num, current_file, line, added_content in iter_added_lines(diff_text):
        if is_doc_file(current_file) or is_test_file(current_file) or is_comment_line(added_content, current_file):
            continue
        patterns = list(UNIVERSAL_DEBUG_PATTERNS)
        if is_js_ts_gas_file(current_file):
            patterns = list(JS_TS_GAS_DEBUG_PATTERNS) + patterns
        for pat in patterns:
            if re.search(pat, added_content):
                item = {"line": line_num, "content": line[:120]}
                if current_file is not None:
                    item["file"] = current_file
                findings.append(item)
                break
    return findings


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=None, help="基準コミット(<base>...HEAD)との差分を検査する")
    args = ap.parse_args(argv)

    staged_files, err = get_staged_files(base=args.base)
    if err:
        print(json.dumps({"status": "error", "message": err}, ensure_ascii=False))
        sys.exit(1)

    diff, err = get_staged_diff(base=args.base)
    if err:
        print(json.dumps({"status": "error", "message": err}, ensure_ascii=False))
        sys.exit(1)

    if not staged_files and not diff:
        print(json.dumps({"status": "no_changes", "message": "ステージされた変更がありません"}, ensure_ascii=False))
        sys.exit(0)

    result = {
        "status": "ok",
        "staged_files": staged_files,
        "secrets": check_secrets(diff or ""),
        "excluded_files": check_excluded_files(staged_files),
        "debug_statements": check_debug_statements(diff or ""),
    }

    has_critical = bool(result["secrets"] or result["excluded_files"])
    result["has_critical"] = has_critical
    result["has_warnings"] = bool(result["debug_statements"])

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
