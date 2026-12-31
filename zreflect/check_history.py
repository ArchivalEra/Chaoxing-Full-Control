#!/usr/bin/env python3
"""HISTORY: **the one place prose is allowed to live.**

History is deliberately outside the measured surface. This gate proves the
configured history path exists and stays off every scan surface:

  * not in `REFLECT_DOCS` (living-state docs),
  * not in `REFLECT_READMES` (README group),
  * not inside `REFLECT_QUESTIONS` (question ledger),
  * not the ledger itself (`REFLECT_FACTS`).
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import knobs  # noqa: E402
from i18n import M, finish, main_selftest_or, off  # noqa: E402


def location(root=None):
    """Absolute path of the history carrier (`REFLECT_HISTORY`)."""
    rel = knobs.get_optional("REFLECT_HISTORY", root)
    if not rel:
        return ""
    return knobs.resolve_path(rel, root)


def surfaces():
    """The scan surfaces the exemption must stay out of: `{knob: [paths]}`."""
    return {
        "REFLECT_DOCS": knobs.get_list("REFLECT_DOCS"),
        "REFLECT_READMES": knobs.get_list("REFLECT_READMES", empty_means_off=True),
        "REFLECT_QUESTIONS": [knobs.repo_path("REFLECT_QUESTIONS") or ""],
        "REFLECT_FACTS": [knobs.get("REFLECT_FACTS")],
    }


def _norm(path):
    return os.path.normcase(os.path.realpath(str(path)))


def _entry_overlaps(target, base_root, entry):
    if not str(entry or "").strip():
        return False
    base = _norm(entry if os.path.isabs(entry) else os.path.join(base_root, entry))
    return target == base or target.startswith(base + os.sep) or base.startswith(target + os.sep)


def is_exempt(path, known=None, root=None):
    """Whether `path` lies outside every scan surface (no equality or containment overlap)."""
    base_root = root or knobs.repo_root()
    target = _norm(path)
    src = known if known is not None else surfaces()
    return not any(_entry_overlaps(target, base_root, entry)
                   for entries in src.values() for entry in entries)


def problems(known=None, path=None):
    """Verify history carrier exists and stays off every scan surface."""
    known = surfaces() if known is None else known
    target = location() if path is None else path
    if not target:
        return []
    out = [] if os.path.exists(target) else [M("history.missing", path=target)]
    if not is_exempt(target, known):
        out.append(M("history.on_scan_surface", path=target))
    return out


def is_disabled():
    """Explicitly blanked (`REFLECT_HISTORY=`) => this repo keeps no history."""
    return knobs.raw("REFLECT_HISTORY") is not None and not knobs.is_set("REFLECT_HISTORY")


def run(argv=None):
    """Gate entry: report missing or scanned history."""
    _ = list(sys.argv[1:] if argv is None else argv)
    if is_disabled():
        return off(M("history.off"))
    probs = problems()
    label = os.path.basename(location().rstrip("/\\")) or location()
    return finish(M("history.title"), probs, M("history.ok", path=label))


def _empty_history_ok():
    import tempfile  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as td:
        with open(os.path.join(td, "knobs.json"), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_HISTORY": ""}\n')
        with patch.dict(os.environ, {knobs.ENV_ROOT: td}):
            return (location() == "" and location(td) == ""
                    and is_disabled() and problems() == [])


def _cases():
    surfaces_a = {"REFLECT_DOCS": ["STATE.md", "PRINCIPLES.md"],
                  "REFLECT_QUESTIONS": ["questions"]}
    repo_dir = "/repo"
    return [
        ("history.exempt_by_default",
         lambda: is_exempt(repo_dir + "/HISTORY.md", surfaces_a, root=repo_dir)),
        ("\u2605 history.declared_as_doc_is_not_exempt",
         lambda: not is_exempt(repo_dir + "/STATE.md", surfaces_a, root=repo_dir)),
        ("\u2605 history.inside_a_scanned_dir_is_not_exempt",
         lambda: not is_exempt(repo_dir + "/questions/HISTORY.md", surfaces_a,
                               root=repo_dir)),
        ("history.prefix_is_not_containment",
         lambda: is_exempt(repo_dir + "/questions-archive/HISTORY.md", surfaces_a,
                           root=repo_dir)),
        ("\u2605 history.folder_overlap_rejected",
         lambda: not is_exempt(repo_dir + "/HISTORY",
                               {"REFLECT_DOCS": [repo_dir + "/HISTORY/01.md"]},
                               root=repo_dir)
         and is_exempt(repo_dir + "/HISTORY",
                       {"REFLECT_DOCS": [repo_dir + "/HISTORY-x/01.md"]},
                       root=repo_dir)),
        ("\u2605 history.missing_is_reported",
         lambda: [p.code for p in problems({}, path="/nonexistent/HISTORY.md")]
         == ["history.missing"]),
        ("history.this_repo_is_exempt",
         lambda: is_disabled() or problems() == []),
        ("★ history.empty_explicit_is_off", _empty_history_ok),
    ]


if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:], "check_history", _cases, run))
