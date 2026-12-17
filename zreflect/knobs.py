#!/usr/bin/env python3
"""Knob registry and resolution (`os.environ > knobs.json > REGISTRY`)."""
from __future__ import annotations

import json
import os
import sys


class _RawMsg:
    def __init__(self, code, **params):
        self.code = code
        self.params = params

    def __str__(self):
        if not self.params:
            return self.code
        flat = ", ".join(f"{k}={str(v).replace(chr(13), ' ').replace(chr(10), ' ')!r}"
                         for k, v in sorted(self.params.items()))
        return f"{self.code}({flat})"


def _msg_fn():
    mod = sys.modules.get("i18n") or sys.modules.get("zreflect.i18n")
    return getattr(mod, "M", _RawMsg) if mod is not None else _RawMsg


class _Semantic(str):
    """Lazily rendered one-line knob description resolved against the active language pack."""

    code: str
    __slots__ = ("code",)

    def __new__(cls, code):
        obj = str.__new__(cls, code)
        obj.code = code
        return obj

    def __str__(self):
        """PINNED: _Semantic lazily resolves registered knobs.sem.* literal."""
        fn = _msg_fn()
        return self.code if fn is _RawMsg else str(fn(self.code))


REGISTRY = {
    "REFLECT_FACTS": ("file", "FACTS.json", _Semantic("knobs.sem.reflect_facts")),
    "REFLECT_DOC": ("file", "STATE.md", _Semantic("knobs.sem.reflect_doc")),
    "REFLECT_DOCS": ("list", "STATE.md,AGENTS.md,README.md", _Semantic("knobs.sem.reflect_docs")),
    "REFLECT_HISTORY_SECS": ("value", "", _Semantic("knobs.sem.reflect_history_secs")),
    "REFLECT_RETIRED": ("value", "", _Semantic("knobs.sem.reflect_retired")),
    "REFLECT_NAKED_MIN": ("number", "100", _Semantic("knobs.sem.reflect_naked_min")),
    "REFLECT_STALE_DAYS": ("number", "", _Semantic("knobs.sem.reflect_stale_days")),
    "REFLECT_REPLAY": ("flag", "", _Semantic("knobs.sem.reflect_replay")),
    "REFLECT_REPLAY_TIMEOUT": ("number", "10", _Semantic("knobs.sem.reflect_replay_timeout")),
    "REFLECT_READMES": ("list", "README.md", _Semantic("knobs.sem.reflect_readmes")),
    "REFLECT_QUESTIONS": ("dir", "questions", _Semantic("knobs.sem.reflect_questions")),
    "REFLECT_HISTORY": ("path", "HISTORY.md", _Semantic("knobs.sem.reflect_history")),
    "REFLECT_HISTORY_MODE": ("value", "file", _Semantic("knobs.sem.reflect_history_mode")),
    "REFLECT_INVARIANTS": ("file", "", _Semantic("knobs.sem.reflect_invariants")),
    "REFLECT_DOCTOR": ("file", "doctor.json", _Semantic("knobs.sem.reflect_doctor")),
    "REFLECT_DOCTOR_TIMEOUT": ("number", "2", _Semantic("knobs.sem.reflect_doctor_timeout")),
    "REFLECT_WORLD": ("file", "world.json", _Semantic("knobs.sem.reflect_world")),
    "REFLECT_WORLD_LINE": ("value", "", _Semantic("knobs.sem.reflect_world_line")),
    "REFLECT_AB": ("file", "ab.json", _Semantic("knobs.sem.reflect_ab")),
    "REFLECT_PINS": ("file", "pins.json", _Semantic("knobs.sem.reflect_pins")),
    "REFLECT_LOCKS": ("file", "upstream-lock.json", _Semantic("knobs.sem.reflect_locks")),
    "REFLECT_LOCAL_DIR": ("dir", "reflect-local", _Semantic("knobs.sem.reflect_local_dir")),
    "REFLECT_MEASURE_MODULE": ("value", "", _Semantic("knobs.sem.reflect_measure_module")),
    "REFLECT_PHASES": ("value", "", _Semantic("knobs.sem.reflect_phases")),
    "REFLECT_COMMENTS": ("value", "mismatch", _Semantic("knobs.sem.reflect_comments")),
    "REFLECT_NO_PRINCIPLES": ("flag", "", _Semantic("knobs.sem.reflect_no_principles")),
    "REFLECT_LANG": ("value", "", _Semantic("knobs.sem.reflect_lang")),
    "REFLECT_LANGS": ("list", "", _Semantic("knobs.sem.reflect_langs")),
    "REFLECT_I18N": ("dir", "", _Semantic("knobs.sem.reflect_i18n")),
    "REFLECT_I18N_ROOT": ("dir", "", _Semantic("knobs.sem.reflect_i18n_root")),
    "REFLECT_SNAPSHOT_ROOT": ("dir", "", _Semantic("knobs.sem.reflect_snapshot_root")),
    "REFLECT_LAYERS_ROOT": ("dir", "", _Semantic("knobs.sem.reflect_layers_root")),
    "REFLECT_SECRETS": ("file", "secrets.json", _Semantic("knobs.sem.reflect_secrets")),
    "REFLECT_LINT_CONFIG": ("file", "ruff.toml", _Semantic("knobs.sem.reflect_lint_config")),
    "REFLECT_REQUIRED_GATES": ("list", "", _Semantic("knobs.sem.reflect_required_gates")),
    "REFLECT_OFF_GATES": ("list", "", _Semantic("knobs.sem.reflect_off_gates")),
}

KINDS = ("file", "list", "dir", "path", "number", "flag", "value")
CONFIG_NAME = "knobs.json"
FLAG_TRUTHY = ("1", "true", "yes", "on")
FLAG_FALSY = ("0", "false", "no", "off")
HISTORY_FILE_MODES = ("file",)
HISTORY_FOLDER_MODES = ("fold", "folder")
HISTORY_MODES = HISTORY_FILE_MODES + HISTORY_FOLDER_MODES
_HISTORY_FOLDER_DEFAULT = "HISTORY"


def _tool_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def repo_root(root=None):
    """Return explicit `root`, live `gate.GATE_REPO`, `GATE_REPO` env, or tool repo root."""
    if root:
        return root
    g = sys.modules.get("gate") or sys.modules.get("zreflect.gate")
    if g is not None and getattr(g, "GATE_REPO", None):
        return g.GATE_REPO
    return os.environ.get("GATE_REPO") or _tool_root()


def knobs_table(rows=None):
    """Render the Markdown table of registered knobs."""
    rows = REGISTRY if rows is None else rows
    lines = ["| knob | kind | default | meaning |", "|---|---|---|---|"]
    for name in sorted(rows):
        kind, default, sem = rows[name]
        lines.append("| `%s` | %s | %s | %s |" % (name, kind, default or "--", sem))
    return "\n".join(lines)


def required_gates(root=None):
    """Gate names declared forbidden from going `OFF` via `REFLECT_REQUIRED_GATES`."""
    raw_val = raw("REFLECT_REQUIRED_GATES", root)
    if not raw_val or not raw_val.strip():
        return []
    return [s.strip() for s in raw_val.split(",") if s.strip()]


def off_gates(root=None):
    """Pluggable gate names explicitly declared `OFF` via `REFLECT_OFF_GATES`."""
    raw_val = raw("REFLECT_OFF_GATES", root)
    if not raw_val or not raw_val.strip():
        return []
    return [s.strip() for s in raw_val.split(",") if s.strip()]


def repo_config(root=None):
    """Read optional `<repo>/knobs.json`; absent/invalid yields `{}`."""
    path = os.path.join(repo_root(root), CONFIG_NAME)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: str(v).strip() for k, v in data.items()
            if isinstance(k, str) and isinstance(v, (str, int, float, bool))}


def raw(name, root=None):
    """Resolve raw knob string (`os.environ > repo_config > None`), distinguishing unset from empty."""
    if name in os.environ:
        return os.environ[name]
    return repo_config(root).get(name)


def get(name, root=None):
    """Read knob `name` (trimmed); empty/unset falls back to `REGISTRY[name][1]`."""
    val = (raw(name, root) or "").strip()
    return val or REGISTRY[name][1]


def flag(name, root=None):
    """Read a flag-kind knob as `True`, `False`, or `None` (unset/unrecognized)."""
    val = (raw(name, root) or "").strip().lower()
    if val in FLAG_TRUTHY:
        return True
    if val in FLAG_FALSY:
        return False
    return None


def docs_names(root=None):
    """Configured living document paths from `REFLECT_DOCS`."""
    return [s.strip() for s in get("REFLECT_DOCS", root).split(",") if s.strip()]


def readme_names(root=None):
    """Configured README group; unset uses registry default, explicit empty returns `[]`."""
    val = raw("REFLECT_READMES", root)
    if val is None or not val.strip():
        if val is not None:
            return []
        val = REGISTRY["REFLECT_READMES"][1]
    return [s.strip() for s in val.split(",") if s.strip()]


def served_langs(root=None):
    """Languages declared in `REFLECT_LANGS` (empty = all installed packs)."""
    return [s.strip() for s in (raw("REFLECT_LANGS", root) or "").split(",") if s.strip()]


def questions_dir(root=None):
    """Open-questions directory name (`REFLECT_QUESTIONS`)."""
    return get("REFLECT_QUESTIONS", root)


def repo_path(name, root=None):
    """Resolve knob `name` relative to `root` (or current audited repo); empty returns `None`."""
    rel = get(name, root)
    if not rel:
        return None
    base = repo_root(root)
    return rel if os.path.isabs(rel) else os.path.join(base, rel)


def questions_path(root=None):
    """Absolute path of the open-questions directory."""
    return repo_path("REFLECT_QUESTIONS", root)


def history_secs(root=None):
    """Append-only history section numbers from `REFLECT_HISTORY_SECS`."""
    return tuple(s.strip() for s in (raw("REFLECT_HISTORY_SECS", root) or "").split(",")
                 if s.strip())


def history_mode_with_status(root=None):
    """Return `(normalized_mode, bad_raw_value_or_None)` from `REFLECT_HISTORY_MODE`."""
    val = (raw("REFLECT_HISTORY_MODE", root) or "").strip()
    if not val:
        return "file", None
    low = val.lower()
    if low in HISTORY_FOLDER_MODES:
        return "folder", None
    if low in HISTORY_FILE_MODES:
        return "file", None
    return "file", val


def history_mode(root=None):
    """Resolved history carrier mode: `'file'` (default) or `'folder'`."""
    return history_mode_with_status(root)[0]


def history_target_name(root=None):
    """Relative history path (`REFLECT_HISTORY` or mode default; `''` if explicitly blanked)."""
    raw_val = raw("REFLECT_HISTORY", root)
    if raw_val is not None:
        return raw_val.strip()
    return _HISTORY_FOLDER_DEFAULT if history_mode(root) == "folder" else REGISTRY["REFLECT_HISTORY"][1]


def _check_path_target(base, k, val, kind, msg):
    target = os.path.join(base, val)
    if kind == "file" and not os.path.isfile(target):
        return [msg("knobs.config_missing_target", knob=k, target=val)]
    if kind == "dir" and not os.path.isdir(target):
        return [msg("knobs.config_missing_target", knob=k, target=val)]
    if kind == "path":
        want_dir = k == "REFLECT_HISTORY" and history_mode(base) == "folder"
        ok = os.path.isdir(target) if want_dir else os.path.isfile(target)
        if not ok:
            return [msg("knobs.config_missing_target", knob=k, target=val)]
    return []


def _config_kind_problem(base, k, val, msg):
    import math  # noqa: PLC0415
    kind = REGISTRY[k][0]
    if kind == "number":
        try:
            ok = math.isfinite(float(val))
        except ValueError:
            ok = False
        return [] if ok else [msg("knobs.config_invalid_value", knob=k)]
    if kind == "flag" and val.lower() not in FLAG_TRUTHY + FLAG_FALSY:
        return [msg("knobs.config_invalid_value", knob=k)]
    if k == "REFLECT_HISTORY_MODE" and val.lower() not in HISTORY_MODES:
        return [msg("knobs.config_invalid_value", knob=k)]
    return _check_path_target(base, k, val, kind, msg)


def _config_entry_problems(base, k, v, msg):
    if k not in REGISTRY:
        return [msg("knobs.phantom_token", token=k)]
    if not isinstance(v, str):
        return [msg("knobs.config_invalid_value", knob=k)]
    val = v.strip()
    if not val:
        return [] if k == "REFLECT_READMES" else [msg("knobs.config_invalid_value", knob=k)]
    return _config_kind_problem(base, k, val, msg)


def config_problems(root=None):
    """Validate `<repo>/knobs.json` structure, keys, and referenced file/dir targets."""
    msg = _msg_fn()
    base = repo_root(root)
    path = os.path.join(base, CONFIG_NAME)
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return [msg("knobs.config_corrupt", path=CONFIG_NAME, error=exc)]
    if not isinstance(data, dict):
        return [msg("knobs.config_corrupt", path=CONFIG_NAME, error="not a JSON object")]
    return [p for k, v in sorted(data.items())
            for p in _config_entry_problems(base, k, v, msg)]


def _docs_follow_case():
    import tempfile  # noqa: PLC0415
    registered = [s.strip() for s in REGISTRY["REFLECT_DOCS"][1].split(",") if s.strip()]
    prev = os.environ.pop("REFLECT_DOCS", None)
    try:
        with tempfile.TemporaryDirectory() as d:
            if docs_names(d) != registered:
                return False
            with open(os.path.join(d, CONFIG_NAME), "w", encoding="utf-8") as fh:
                fh.write('{"REFLECT_DOCS": "cfg.md"}\n')
            if docs_names(d) != ["cfg.md"]:
                return False
            os.environ["REFLECT_DOCS"] = "env.md"
            return docs_names(d) == ["env.md"]
    finally:
        os.environ.pop("REFLECT_DOCS", None)
        if prev is not None:
            os.environ["REFLECT_DOCS"] = prev


def _config_problems_case():
    import tempfile  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, CONFIG_NAME)
        open(p, "w", encoding="utf-8").write("{broken")
        if [x.code for x in config_problems(d)] != ["knobs.config_corrupt"]:
            return False
        ghost = "REFLECT_" + "GHOST"
        open(p, "w", encoding="utf-8").write('{"%s": "1", "REFLECT_FACTS": "missing.json"}\n' % ghost)
        return [x.code for x in config_problems(d)] == [
            "knobs.config_missing_target", "knobs.phantom_token"]


def _flag_case():
    name = "REFLECT_" + "FLAG_PROBE"
    prev = os.environ.get(name)
    try:
        for v, want in (("TRUE", True), ("false", False), ("", None)):
            os.environ[name] = v
            if flag(name) is not want:
                return False
        os.environ.pop(name, None)
        return flag(name) is None
    finally:
        if prev is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = prev


def _semantic_case():
    from i18n import NULL, Catalog, bind  # noqa: PLC0415
    sem = [(k, w) for k, _d, w in REGISTRY.values() if isinstance(w, _Semantic)]
    if not sem:
        return False
    with bind(NULL):
        if not all(str(w) == w.code for _k, w in sem):
            return False
    fake = {w.code: "SENTENCE %s" % w.code for _k, w in sem}
    with bind(Catalog.load("xx", {"xx": fake})):
        return all(str(w).startswith("SENTENCE ") for _k, w in sem)


def _restore_env(saved):
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _get_helpers_case():
    import tempfile  # noqa: PLC0415
    watched = (
        "REFLECT_FACTS", "REFLECT_QUESTIONS", "REFLECT_INVARIANTS",
        "REFLECT_HISTORY", "REFLECT_HISTORY_MODE",
    )
    saved = {k: os.environ.pop(k, None) for k in watched}
    try:
        with tempfile.TemporaryDirectory() as d:
            cfg_p = os.path.join(d, CONFIG_NAME)
            defaults_ok = (
                get("REFLECT_FACTS", d) == REGISTRY["REFLECT_FACTS"][1]
                and questions_dir(d) == REGISTRY["REFLECT_QUESTIONS"][1]
                and repo_path("REFLECT_FACTS", d) == os.path.join(d, REGISTRY["REFLECT_FACTS"][1])
                and repo_path("REFLECT_INVARIANTS", d) is None
                and history_mode(d) == "file"
                and history_target_name(d) == REGISTRY["REFLECT_HISTORY"][1]
            )
            open(cfg_p, "w", encoding="utf-8").write('{"REFLECT_HISTORY_MODE": "fold"}\n')
            fold_ok = history_mode(d) == "folder" and history_target_name(d) == _HISTORY_FOLDER_DEFAULT
            open(cfg_p, "w", encoding="utf-8").write(
                '{"REFLECT_HISTORY_MODE": "folder", "REFLECT_HISTORY": "notes/history"}\n')
            custom_fold_ok = history_mode(d) == "folder" and history_target_name(d) == "notes/history"
    finally:
        _restore_env(saved)
    return (
        defaults_ok and fold_ok and custom_fold_ok
        and isinstance(repo_config(), dict)
        and config_problems() == []
        and isinstance(history_secs(), tuple)
        and "\n" not in str(_RawMsg("c", err="a\nb"))
        and len(knobs_table().splitlines()) > 10
    )


def _cases():
    return [
        ("knobs.registry_entry_shape",
         lambda: all(k in KINDS and isinstance(d, str) and w.strip()
                     for k, d, w in REGISTRY.values()) and len(REGISTRY) >= 20),
        ("★ knobs.semantic_code_and_pack", lambda: _semantic_case()),
        ("★ knobs.flag_three_states", lambda: _flag_case()),
        ("★ knobs.docs_names_follow_registry", lambda: _docs_follow_case()),
        ("★ knobs.config_problems_detected", lambda: _config_problems_case()),
        ("knobs.get_and_helpers", _get_helpers_case),
    ]


MODULE = {
    "name": "Knob registry",
    "desc": "single roster of REFLECT_* and os.environ > knobs.json > REGISTRY resolution",
    "selftest": True,
}

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from gate import main_selftest_or  # noqa: PLC0415
    from i18n import M  # noqa: PLC0415

    def _run(argv):
        if "--list" in argv:
            print(knobs_table())
            return 0
        if argv and argv[0] in ("--help", "-h"):
            print(M("knobs.usage"), file=sys.stderr)
            return 0
        print(M("knobs.module_only"), file=sys.stderr)
        print(M("knobs.usage"), file=sys.stderr)
        return 2

    sys.exit(main_selftest_or(sys.argv[1:], M("gate.title.knobs"), _cases, _run))
