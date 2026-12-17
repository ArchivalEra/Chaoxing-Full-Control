#!/usr/bin/env python3
"""Consumer extension enforcing Static-Contract l2.1 license gate."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "zreflect"),
)

from gate import main_selftest_or, meta  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
L2_CHECKER = os.path.join(REPO, "tools", "check-license-l2.py")
LIC_MANIFEST = os.path.join(REPO, "licenses.json")


def _run_py(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, script, *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def run(_argv: list[str]) -> int:
    """Run Static-Contract l2.1 selftest and repo manifest check."""
    checks = (
        ("l2_selftest", ("--selftest",)),
        ("l2_base", ("--base", REPO)),
    )
    for label, args in checks:
        res = _run_py(L2_CHECKER, *args)
        if res.returncode != 0:
            sys.stdout.write(res.stdout)
            sys.stderr.write(res.stderr)
            print(f"FAIL ({label} rc={res.returncode})")
            return 1
    print("OK (Static-Contract l2.1 selftest + repo licenses.json)")
    return 0


def _cases():
    """Self-tests proving l2.1 validator rejects downgrade and missing copyleft source."""

    def rejects_legacy_schema() -> bool:
        with open(LIC_MANIFEST, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["schema"] = "l2"
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as tmp:
            json.dump(doc, tmp)
            tmp.flush()
            return _run_py(L2_CHECKER, tmp.name).returncode != 0

    def rejects_missing_copyleft_source() -> bool:
        with open(LIC_MANIFEST, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc.pop("source", None)
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as tmp:
            json.dump(doc, tmp)
            tmp.flush()
            return _run_py(L2_CHECKER, tmp.name).returncode != 0

    def current_manifest_passes() -> bool:
        return _run_py(L2_CHECKER, "--base", REPO).returncode == 0

    return [
        ("rejects_legacy_schema", rejects_legacy_schema),
        ("rejects_missing_copyleft_source", rejects_missing_copyleft_source),
        ("current_manifest_passes", current_manifest_passes),
    ]


GATE = meta(
    "license_l2",
    "Static-Contract l2.1 许可合同（L1-L8 + ORT 策略 + 本地副本校验）",
    runs_at="commit",
    scopes=[
        "licenses.json",
        "LICENSE",
        "THIRD-PARTY-NOTICES.md",
        "tools/*",
    ],
)

if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:], "license_l2", _cases, run))
