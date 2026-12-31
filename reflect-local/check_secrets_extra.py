#!/usr/bin/env python3
"""Read-only gate for Chaoxing-specific signed tokens, session cookies, and local files.

Checks only; never prints matched secret values and never modifies repository files.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

_FORBIDDEN_FILENAMES = frozenset({"cookies.json", "resources_cache.json", "font_table.json"})

_PLACEHOLDER_WORDS = (
    "example",
    "placeholder",
    "dummy",
    "mock",
    "fake",
    "sample",
    "redacted",
    "your_",
    "xxx",
    "todo",
)

# Value patterns require length >= 24 so short test fixtures like `enc=sec` / `cpi=3` pass cleanly.
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "chaoxing-signed-query",
        re.compile(
            r"[?&](?:enc|enc_task|enc2|openc|workEnc|examEnc|folder_enc|encstr)"
            r"=([A-Za-z0-9_%-]{24,})",
            re.I,
        ),
    ),
    (
        "chaoxing-cookie-kv",
        re.compile(
            r"(?:^|[;\s\"'])(?:vc3|uf|cx_p_token|xxtenc)"
            r"""(?:["']?\s*[:=]\s*["']?)([A-Za-z0-9._+/=-]{24,})""",
            re.I,
        ),
    ),
    (
        "chaoxing-enc-assign",
        re.compile(
            r"""(?:["']?(?:workEnc|examEnc|folder_enc|encstr|enc_task|enc2|openc)["']?\s*[:=]\s*["']?)"""
            r"([0-9a-fA-F]{24,})",
            re.I,
        ),
    ),
)


def _is_placeholder(value: str) -> bool:
    low = value.casefold()
    if any(w in low for w in _PLACEHOLDER_WORDS):
        return True
    # Reject single repeated characters (e.g. "0000..." or "aaaa...").
    return len(set(low)) <= 2


def scan_text(rel_path: str, text: str) -> list[str]:
    """Return redacted findings (`path:line: rule`) for one text file."""
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for rule, pat in _PATTERNS:
            for match in pat.finditer(line):
                val = match.group(1)
                if _is_placeholder(val):
                    continue
                findings.append(f"{rel_path}:{lineno}: {rule} (redacted)")
                break
    return findings


def _git_tracked_files(root: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        check=True,
    )
    return [p.decode("utf-8", errors="surrogateescape") for p in proc.stdout.split(b"\0") if p]


def scan_repo(root: Path) -> tuple[list[str], int]:
    """Scan tracked files under `root`; returns `(findings, scanned_count)`."""
    findings: list[str] = []
    scanned = 0
    for rel in _git_tracked_files(root):
        path = root / rel
        if path.name in _FORBIDDEN_FILENAMES:
            findings.append(f"{rel}:0: forbidden-credential-file")
            continue
        if path.is_symlink() or not path.is_file():
            continue
        raw = path.read_bytes()
        if b"\0" in raw:
            continue
        scanned += 1
        findings.extend(scan_text(rel, raw.decode("utf-8", errors="replace")))
    return findings, scanned


def selftest() -> int:
    hex_tok = "".join(f"{i:02x}" for i in range(16))  # 32-char non-repeating synthetic hex
    b64_tok = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456"  # 33-char synthetic cookie value

    bad_cases = [
        ("url.txt", f"https://example.invalid/work?courseId=1&enc={hex_tok}", "chaoxing-signed-query"),
        ("url2.txt", f"https://example.invalid/do?enc_task={hex_tok}", "chaoxing-signed-query"),
        ("cookie.txt", f"vc3={b64_tok}; _uid=123", "chaoxing-cookie-kv"),
        ("json.txt", f'{{"encstr": "{hex_tok}"}}', "chaoxing-enc-assign"),
    ]
    for rel, content, expected_rule in bad_cases:
        res = scan_text(rel, content)
        if not any(expected_rule in f for f in res) or any(hex_tok in f or b64_tok in f for f in res):
            print(f"selftest FAIL: {rel} -> {res}", file=sys.stderr)
            return 1

    good_cases = [
        ("ok1.py", "https://example.invalid/work?courseId=1&enc=sec&cpi=30"),
        ("ok2.py", "https://example.invalid/work?enc=folder-enc&page=1"),
        ("ok3.md", "object_id: ef3935e849a7bc0201aafdebc9ac3e0d"),
        ("ok4.txt", f"vc3={'a' * 32}"),
        ("ok5.txt", f"https://example.invalid/work?enc=placeholder_{hex_tok}"),
    ]
    for rel, content in good_cases:
        res = scan_text(rel, content)
        if res:
            print(f"selftest FAIL (false positive): {rel} -> {res}", file=sys.stderr)
            return 1

    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        (repo / "cookies.json").write_text("[]", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "cookies.json"], check=True)
        res, _ = scan_repo(repo)
        if not any("forbidden-credential-file" in f for f in res):
            print(f"selftest FAIL: forbidden filename not caught -> {res}", file=sys.stderr)
            return 1

    print("check_secrets_extra selftest: OK (9/9)")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--selftest"]:
        return selftest()
    root = Path(argv[0]).resolve() if argv else Path(__file__).resolve().parent.parent
    try:
        findings, scanned = scan_repo(root)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"check_secrets_extra FATAL: {exc}", file=sys.stderr)
        return 2
    if findings:
        for item in findings:
            print(f"check_secrets_extra FAIL: {item}", file=sys.stderr)
        print("Fix: remove real Chaoxing tokens/cookies or forbidden local files from git.", file=sys.stderr)
        return 1
    print(f"check_secrets_extra: OK (scanned={scanned})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
