#!/usr/bin/env python3
"""Read-only gate verifying `licenses.json` matches `pyproject.toml` version.

Checks only; never modifies any repository file.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import tomllib
from pathlib import Path

_TAG_RE = re.compile(r"/releases/tag/v([^/?#]+)")


def _check_source_tag(label: str, source: object, expected: str) -> list[str]:
    if not isinstance(source, str):
        return []
    m = _TAG_RE.search(source)
    if m and m.group(1) != expected:
        return [f"{label}.source tag v{m.group(1)} != pyproject.toml {expected}"]
    return []


def check_versions(root: Path) -> list[str]:
    """Return mismatch descriptions between `pyproject.toml` and `licenses.json`."""
    py_path = root / "pyproject.toml"
    lic_path = root / "licenses.json"
    if not py_path.is_file() or not lic_path.is_file():
        return [f"missing file(s): {py_path.name} / {lic_path.name}"]

    py_data = tomllib.loads(py_path.read_text(encoding="utf-8"))
    lic_data = json.loads(lic_path.read_text(encoding="utf-8"))
    project = py_data.get("project") or {}
    expected = project.get("version")
    if not isinstance(expected, str) or not expected.strip():
        return ["pyproject.toml [project].version is missing or empty"]

    problems: list[str] = []
    top_ver = lic_data.get("version")
    if top_ver != expected:
        problems.append(f"licenses.json version {top_ver!r} != pyproject.toml {expected!r}")
    problems.extend(_check_source_tag("licenses.json", lic_data.get("source"), expected))

    comp_name = lic_data.get("name")
    comps = lic_data.get("components")
    if isinstance(comp_name, str) and isinstance(comps, dict) and isinstance(comps.get(comp_name), dict):
        own = comps[comp_name]
        if own.get("version") != expected:
            problems.append(
                f"licenses.json components.{comp_name}.version {own.get('version')!r} != pyproject.toml {expected!r}"
            )
        problems.extend(_check_source_tag(f"licenses.json components.{comp_name}", own.get("source"), expected))
    return problems


def _write_fixture(root: Path, py_ver: str, lic_ver: str, comp_ver: str, tag_ver: str) -> None:
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "demo"\nversion = "{py_ver}"\n',
        encoding="utf-8",
    )
    (root / "licenses.json").write_text(
        json.dumps(
            {
                "name": "demo",
                "version": lic_ver,
                "source": f"https://example.invalid/releases/tag/v{tag_ver}",
                "components": {
                    "demo": {
                        "version": comp_ver,
                        "source": f"https://example.invalid/releases/tag/v{tag_ver}",
                    },
                    "third_party": {"version": "0.1.0"},
                },
            }
        ),
        encoding="utf-8",
    )


def selftest() -> int:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _write_fixture(root, "0.7.0", "0.7.0", "0.7.0", "0.7.0")
        if check_versions(root):
            print("selftest FAIL: matching versions reported errors", file=sys.stderr)
            return 1
        _write_fixture(root, "0.7.0", "0.6.0", "0.7.0", "0.7.0")
        if not any("version" in p for p in check_versions(root)):
            print("selftest FAIL: top-level mismatch not caught", file=sys.stderr)
            return 1
        _write_fixture(root, "0.7.0", "0.7.0", "0.6.0", "0.7.0")
        if not any("components.demo.version" in p for p in check_versions(root)):
            print("selftest FAIL: component mismatch not caught", file=sys.stderr)
            return 1
        _write_fixture(root, "0.7.0", "0.7.0", "0.7.0", "0.6.0")
        if not any("source tag" in p for p in check_versions(root)):
            print("selftest FAIL: tag mismatch not caught", file=sys.stderr)
            return 1
    print("license-version selftest: OK (4/4)")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--selftest"]:
        return selftest()
    root = Path(argv[0]).resolve() if argv else Path(__file__).resolve().parent.parent
    try:
        problems = check_versions(root)
    except (OSError, ValueError) as exc:
        print(f"license-version FATAL: {exc}", file=sys.stderr)
        return 2
    if problems:
        for p in problems:
            print(f"license-version FAIL: {p}", file=sys.stderr)
        print("Fix: align licenses.json version/tag with pyproject.toml [project].version.", file=sys.stderr)
        return 1
    print("license-version: OK (licenses.json matches pyproject.toml)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
