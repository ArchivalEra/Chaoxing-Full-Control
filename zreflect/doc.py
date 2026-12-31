#!/usr/bin/env python3
"""Principles registry (`RULES`) and question/boundary helpers."""
from __future__ import annotations

import ast
import json
import os
import re
import shlex
import sys
from typing import Any, NamedTuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import i18n  # noqa: E402
import knobs  # noqa: E402
import steps as steps_mod  # noqa: E402

VALID_STATUS = ("ready-for-agent", "ready-for-human", "resolved")
CLOSED_STATUS = ("resolved",)
DATED_RECORD = re.compile(r"[A-Za-z0-9._-]*-\d{8}|`[0-9a-f]{7,64}`")
CITE_RE = re.compile(r"\[\[([A-Za-z_]\w*)\]\]")


def section_is_living(heading, historical_secs=()):
    """Return True if a `## ` section is living state (only `historical_secs` exempt)."""
    m = re.match(r"^##\s+(\d+)", heading)
    if m:
        return m.group(1) not in {str(s) for s in historical_secs}
    return True


def living_lines(text, historical_secs=()):
    """Yield `(lineno, line, is_living)` tags across `text`."""
    out, keep = [], True
    for i, ln in enumerate(text.split("\n"), 1):
        if re.match(r"^##\s+", ln):
            keep = section_is_living(ln, historical_secs)
        elif re.match(r"^#\s+", ln):
            keep = True
        out.append((i, ln, keep))
    return out


JSON_HDR_OPEN = "```json\n"
JSON_HDR_OPEN_CRLF = "```json\r\n"
JSON_HDR_CLOSE = "\n```"


def _reject_dup_keys(pairs):
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key: {k}")
        out[k] = v
    return out


def _parse_json_question(text):
    prefix_len = len(JSON_HDR_OPEN_CRLF) if text.startswith(JSON_HDR_OPEN_CRLF) else len(JSON_HDR_OPEN)
    dec = json.JSONDecoder(object_pairs_hook=_reject_dup_keys)
    try:
        qmeta, end = dec.raw_decode(text, prefix_len)
    except ValueError as exc:
        return {}, "", f"invalid JSON header: {exc}"
    if not isinstance(qmeta, dict):
        return {}, "", "JSON header must be an object"
    tail = text[end:]
    close_len = len(JSON_HDR_CLOSE)
    if tail.startswith(JSON_HDR_CLOSE):
        rest = tail[close_len:]
    elif tail.startswith("\r\n```"):
        rest = tail[5:]
    else:
        return {}, "", "missing closing ``` fence after JSON header"
    if rest and not rest.startswith(("\n", "\r\n")):
        return {}, "", "unexpected characters after closing ``` fence"
    return qmeta, rest.strip(), None


def parse_question_record(text):
    """Parse byte-0 fenced JSON question header returning `(meta, body, err)`."""
    if not isinstance(text, str) or not text.startswith((JSON_HDR_OPEN, JSON_HDR_OPEN_CRLF)):
        return {}, "", "missing byte-0 ```json metadata header"
    return _parse_json_question(text)


def status_of(text):
    """Normalized `Status` word (lowercased) -- single yardstick for question status."""
    qmeta, _body, err = parse_question_record(text)
    if err:
        return ""
    raw_val = qmeta.get("status")
    raw = raw_val.strip().lower() if isinstance(raw_val, str) else ""
    return raw.split()[0] if raw else ""


def is_resolved(text):
    """Terminal-state check (`CLOSED_STATUS` single origin)."""
    return status_of(text) in CLOSED_STATUS


def question_sort_key(name):
    """Numeric-prefix sort key so `100-foo.md` sorts after `99-bar.md`."""
    base = os.path.basename(name)
    m = re.match(r"^(\d+)(.*)$", base)
    return (0, int(m.group(1)), m.group(2)) if m else (1, 0, base)


def collect_questions(d=None, root=None):
    """Read `{rel_path: content}` for all `*.md` files under the configured questions dir."""
    base_root = knobs.repo_root(root)
    if d:
        rel_dir = d.strip().rstrip("/")
        base = os.path.join(base_root, rel_dir)
    else:
        resolved = knobs.repo_path("REFLECT_QUESTIONS", base_root)
        if not resolved:
            return {}
        base = resolved
        rel_dir = knobs.get("REFLECT_QUESTIONS", base_root).strip().rstrip("/")
    files: dict[str, str] = {}
    if os.path.isdir(base):
        for f in sorted(os.listdir(base), key=question_sort_key):
            if f.endswith(".md"):
                with open(os.path.join(base, f), encoding="utf-8", errors="replace") as fh:
                    files["%s/%s" % (rel_dir, f)] = fh.read()
    return files


def steps_shape_problems(steps, *, root=None):
    """Validate structured `steps` against `{argv, rc?, continue?}` plus optional `<repo>/<steps_file>` fields."""
    return steps_mod.step_shape_problems(
        steps, root=root, steps_file=knobs.get("REFLECT_STEPS", root),
    )


def _display_arg(arg):
    if "'" in arg and not any(ch in arg for ch in ('"', "$", "`", "\\")):
        return '"' + arg + '"'
    return shlex.quote(arg)


def format_steps_display(steps):
    """One-way human display string for structured `steps` (never parsed back to execute)."""
    parts = []
    for step in steps:
        shown = steps_mod.format_argv_display(step["argv"])
        txt = " ".join(_display_arg(a) for a in shown).replace("\r", " ").replace("\n", " ")
        parts.append(txt)
    return " && ".join(parts)


class Rule(NamedTuple):
    """One architectural principle: sentence (`text`) + structured `steps`."""
    id: str
    text: str
    steps: tuple[dict[str, Any], ...] = ()
    parallel: bool | None = None


def _one_question_exec_problems(fname, body, *, root=None):
    qmeta, _b, err = parse_question_record(body)
    if err:
        return [i18n.M("doc.corrupt_json", path=fname, error=err)]
    sv = qmeta.get("settling")
    if isinstance(sv, dict) and sv.get("kind") == "command":
        s_errs = steps_shape_problems(sv.get("steps"), root=root)
        if s_errs:
            return [i18n.M("criteria.exec_position_is_prose",
                           where=fname, field="settling", value="; ".join(s_errs)[:60])]
    return []


def _question_exec_problems(qdir, *, root=None):
    out: list[i18n.Message] = []
    if not qdir or not os.path.isdir(qdir):
        return out
    for f in sorted(os.listdir(qdir), key=question_sort_key):
        if not f.endswith(".md"):
            continue
        with open(os.path.join(qdir, f), encoding="utf-8", errors="replace") as fh:
            out += _one_question_exec_problems(f, fh.read(), root=root)
    return out


def all_exec_position_problems(root=None):
    """Collect prose-in-command errors across `questions/*.md`."""
    base = knobs.repo_root(root)
    return _question_exec_problems(knobs.repo_path("REFLECT_QUESTIONS", base), root=base)


_LAYER_RANK = {
    "knobs": 0, "steps": 0,
    "i18n": 1,
    "trust_core": 2,
    "doc": 3,
    "trust": 4, "next": 4,
    "facts": 5,
    "harness": 6,
}


def is_gate_candidate(filename: str) -> bool:
    """Return True when `filename` matches built-in gate naming (`check_*.py` or `doctor.py`)."""
    base = os.path.basename(filename)
    return (base.startswith("check_") and base.endswith(".py")) or base == "doctor.py"


def _top_decl_names(path: str) -> set[str]:
    try:
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=path)
    except (OSError, SyntaxError, ValueError):
        return set()
    out: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            out.update(t.id for t in stmt.targets if isinstance(t, ast.Name))
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            out.add(stmt.target.id)
    return out


def _expr_has_selftest_flag(expr: ast.expr) -> bool:
    if isinstance(expr, ast.Constant) and expr.value == "--selftest":
        return True
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return any(isinstance(elt, ast.Constant) and elt.value == "--selftest" for elt in expr.elts)
    return False


def _is_selftest_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in ("main_selftest_or", "_selftest")
    if isinstance(func, ast.Attribute):
        return func.attr in ("main_selftest_or", "_selftest")
    return False


def has_selftest_ast(tree: ast.Module | None) -> bool:
    """Return True when `tree` dispatches `--selftest` or calls `main_selftest_or`/`_selftest`."""
    if tree is None:
        return False
    for node in ast.walk(tree):
        if _is_selftest_call(node):
            return True
        if isinstance(node, ast.Compare) and (
            _expr_has_selftest_flag(node.left)
            or any(_expr_has_selftest_flag(comp) for comp in node.comparators)
        ):
            return True
    return False


def file_has_selftest(path: str) -> bool:
    """Return True when `path` parses as Python and exposes a `--selftest` dispatch."""
    try:
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=path)
    except (OSError, SyntaxError, ValueError):
        return False
    return has_selftest_ast(tree)

_ENV_EXEMPT_FILES = frozenset({
    "knobs", "knobs.py",
    "trust", "trust.py",
    "trust_core", "trust_core.py",
})


def _imp_mod(name):
    parts = name.split(".")
    return parts[1] if parts[0] == "zreflect" and len(parts) > 1 else parts[0]


def _is_test_or_main(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return node.name.startswith(("_case", "_selftest")) or node.name.endswith(("_case", "_cases"))
    if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
        txt = ast.unparse(node.test)
        return "__name__" in txt and ("'__main__'" in txt or '"__main__"' in txt)
    return False


def _ast_imports(path, *, prod_only=False):
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    out: set[str] = set()
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        if prod_only and _is_test_or_main(node):
            continue
        if isinstance(node, ast.Import):
            out.update(_imp_mod(a.name) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module in (None, "zreflect"):
                out.update(_imp_mod(a.name) for a in node.names)
            else:
                out.add(_imp_mod(node.module))
        stack.extend(ast.iter_child_nodes(node))
    return out


def _record_env_import(node, os_names, environ_names, getenv_names):
    if isinstance(node, ast.Import):
        os_names.update(a.asname or a.name for a in node.names if a.name == "os")
    elif isinstance(node, ast.ImportFrom) and node.module == "os":
        for a in node.names:
            target = environ_names if a.name == "environ" else (getenv_names if a.name == "getenv" else None)
            if target is not None:
                target.add(a.asname or a.name)


def _collect_env_aliases(stmts):
    os_names: set[str] = set()
    environ_names: set[str] = set()
    getenv_names: set[str] = set()
    for stmt in stmts:
        for n in ast.walk(stmt):
            _record_env_import(n, os_names, environ_names, getenv_names)
    return os_names, environ_names, getenv_names


def _is_environ_expr(node, os_names, environ_names):
    return (
        (isinstance(node, ast.Name) and node.id in environ_names)
        or (
            isinstance(node, ast.Attribute)
            and node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id in os_names
        )
    )


def _fmt_env_key(key):
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return ast.unparse(key)


def _plain_env_keys(node, os_names, environ_names, getenv_names):
    if isinstance(node, ast.Call) and node.args:
        func = node.func
        is_getenv = (
            (isinstance(func, ast.Name) and func.id in getenv_names)
            or (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id in os_names
                and func.attr == "getenv"
            )
        )
        is_env_method = (
            isinstance(func, ast.Attribute)
            and func.attr in ("get", "pop", "setdefault")
            and _is_environ_expr(func.value, os_names, environ_names)
        )
        if is_getenv or is_env_method:
            return [_fmt_env_key(node.args[0])]
    elif (
        isinstance(node, ast.Subscript)
        and isinstance(node.ctx, ast.Load)
        and _is_environ_expr(node.value, os_names, environ_names)
    ):
        return [_fmt_env_key(node.slice)]
    elif isinstance(node, ast.Compare):
        hits: list[str] = []
        prev = node.left
        for op, comp in zip(node.ops, node.comparators, strict=False):
            if isinstance(op, (ast.In, ast.NotIn)) and _is_environ_expr(comp, os_names, environ_names):
                hits.append(_fmt_env_key(prev))
            prev = comp
        return hits
    return []


def direct_environ_hits(sources):
    """Report non-exempt production sources reading `os.environ` / `os.getenv` directly."""
    out: list[str] = []
    for rel, text in sources:
        if os.path.basename(rel) in _ENV_EXEMPT_FILES:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        stmts = [stmt for stmt in tree.body if not _is_test_or_main(stmt)]
        os_names, environ_names, getenv_names = _collect_env_aliases(stmts)
        for stmt in stmts:
            for n in ast.walk(stmt):
                out.extend(
                    f"{rel}:{getattr(n, 'lineno', 0)}:{k}"
                    for k in _plain_env_keys(n, os_names, environ_names, getenv_names)
                )
    return out


def _gate_stem_set(root=None) -> set[str]:
    return {os.path.splitext(os.path.basename(p))[0] for p in knobs.gate_scripts(root)}


def _is_imported_gate(mod_name: str, gate_stems: set[str]) -> bool:
    return mod_name in gate_stems or is_gate_candidate(f"{mod_name}.py")


def _module_boundary_problems(zdir: str, root=None) -> list[str]:
    out: list[str] = []
    kp = os.path.join(zdir, "knobs.py")
    if os.path.isfile(kp) and "ast" in _ast_imports(kp):
        out.append("knobs.py:ast")
    gate_stems = _gate_stem_set(root)
    for fn in sorted(os.listdir(zdir)):
        if not fn.endswith(".py"):
            continue
        stem = os.path.splitext(fn)[0]
        if stem in gate_stems:
            continue
        fp = os.path.join(zdir, fn)
        out.extend(
            f"{fn}:{m}"
            for m in sorted(_ast_imports(fp))
            if _is_imported_gate(m, gate_stems)
        )
    for m, rank in sorted(_LAYER_RANK.items(), key=lambda kv: (kv[1], kv[0])):
        mp = os.path.join(zdir, f"{m}.py")
        if not os.path.isfile(mp):
            continue
        out.extend(
            f"{m}->{dep}"
            for dep in sorted(_ast_imports(mp, prod_only=True))
            if dep in _LAYER_RANK and _LAYER_RANK[dep] >= rank
        )
    return out


def boundary_problems(kind, root=None):
    """Evaluate one module-boundary principle (`module_boundaries`, `hook_not_a_gate`, `gate_and_module_disjoint`, `no_direct_reflect_env`)."""
    base = knobs.repo_root(root)
    zdir = os.path.join(base, "zreflect")
    if kind == "module_boundaries":
        return _module_boundary_problems(zdir, root=base) if os.path.isdir(zdir) else []
    ldir = os.path.join(base, knobs.dir_name("REFLECT_LOCAL_DIR", base))
    if kind == "hook_not_a_gate":
        cands = [os.path.join(ldir, "hook.py")]
        hits = [os.path.relpath(p, base) for p in cands if os.path.isfile(p) and "GATE" in _top_decl_names(p)]
        gate_rels = set(knobs.gate_scripts(base))
        hits.extend(
            os.path.relpath(p, base).replace(os.sep, "/")
            for p in cands
            if os.path.relpath(p, base).replace(os.sep, "/") in gate_rels
        )
        return sorted(set(hits))
    if kind == "gate_and_module_disjoint":
        files = [os.path.join(d, f) for d in (zdir, ldir) if os.path.isdir(d)
                 for f in sorted(os.listdir(d)) if f.endswith(".py")]
        hits = [os.path.relpath(p, base) for p in files if {"GATE", "MODULE"} <= _top_decl_names(p)]
        hits.extend(
            rel for rel in knobs.gate_scripts(base)
            if rel.startswith("zreflect/")
            and os.path.splitext(os.path.basename(rel))[0] in _LAYER_RANK
        )
        return sorted(set(hits))
    if kind == "no_direct_reflect_env":
        sources: list[tuple[str, str]] = []
        for d in (zdir, ldir):
            if os.path.isdir(d):
                prefix = os.path.relpath(d, base).replace(os.sep, "/")
                sources.extend((f"{prefix}/{rel}", src) for rel, src in knobs.py_sources(d))
        return direct_environ_hits(sources)
    raise ValueError(f"unknown boundary kind: {kind!r}")


def check_only_measured(root=None):
    """Validate every fact entry in `REFLECT_FACTS` with `steps.step_shape_problems`."""
    base = knobs.repo_root(root)
    p = knobs.repo_path("REFLECT_FACTS", base)
    has_c = knobs.is_set("REFLECT_MEASURE_MODULE", base)
    if p and os.path.exists(p):
        data, err = knobs.load_json_dict(p)
        if err is not None or data is None or not isinstance(data.get("facts"), dict):
            return [f"facts_unreadable:{p}"]
        entries = data["facts"]
    elif has_c:
        return [f"missing_facts:{p}"]
    else:
        entries = {}
    steps_file = knobs.get("REFLECT_STEPS", base)
    bad = []
    for k, v in sorted(entries.items()):
        if not isinstance(v, dict) or steps_mod.step_shape_problems(
            v.get("steps"), root=base, steps_file=steps_file,
        ):
            bad.append(k)
    return bad


def check_falsifiable(root=None):
    """Return scheduled gate scripts lacking an AST-verified `--selftest` dispatch."""
    base = knobs.repo_root(root)
    return [
        rel for rel in knobs.gate_scripts(base)
        if not file_has_selftest(os.path.join(base, rel))
    ]


def check_host_agnostic(root=None):
    """Return suite files referencing host-specific directory names or env keys."""
    base = knobs.repo_root(root)
    markers = (".zcode/", "ZCODE_PROJECT_DIR", "hookSpecificOutput")
    skip = os.path.normpath(os.path.join("zreflect", "doc.py"))
    bad: list[str] = []
    for d in ("zreflect", knobs.dir_name("REFLECT_LOCAL_DIR", base)):
        full = os.path.join(base, d)
        if not os.path.isdir(full):
            continue
        for r, _dirs, fs in os.walk(full):
            for f in sorted(fs):
                if not f.endswith(".py"):
                    continue
                p = os.path.join(r, f)
                rel = os.path.normpath(os.path.relpath(p, base))
                if rel == skip:
                    continue
                with open(p, encoding="utf-8", errors="replace") as fh:
                    if any(k in fh.read() for k in markers):
                        bad.append(rel)
    return bad


def _rule_steps(rid):
    return ({"argv": ["{python}", "zreflect/doc.py", "--rule", rid]},)


RULES = (
    Rule("only_measured",
         "numbers/behavior trust measurement only; every fact must carry valid structured replay steps",
         _rule_steps("only_measured")),
    Rule("hard_needs_criterion",
         "a rule is hard only if it has a machine criterion; without one it does not enter the table at all",
         _rule_steps("hard_needs_criterion")),
    Rule("falsifiable",
         "claims must be falsifiable: every declared gate dispatches --selftest (executed by harness.py)",
         _rule_steps("falsifiable")),
    Rule("declared_not_globbed",
         "predicates are declarations, not filenames: the execution surface reads REFLECT_GATES in knobs.json via harness --gates",
         ({"argv": ["{python}", "zreflect/harness.py", "--gates"]},)),
    Rule("selfcert_harness",
         "every platform module must have a --selftest entry",
         ({"argv": ["{python}", "zreflect/harness.py", "--selftest-modules"]},)),
    Rule("host_agnostic",
         "the suite's source recognizes no host's directory names or config formats",
         _rule_steps("host_agnostic")),
    Rule("exec_position_is_a_command",
         "every execution position (Settling / evidence) must hold a runnable command",
         _rule_steps("exec_position_is_a_command")),
    Rule("module_boundaries",
         "declarative import boundary matrix: pure `knobs.py` (no `ast`), no non-gate importing a gate, and one-way `_LAYER_RANK` DAG",
         _rule_steps("module_boundaries")),
    Rule("hook_not_a_gate",
         "`hook.py` is a hook adapter, never scheduled in `REFLECT_GATES` or declaring `GATE`",
         _rule_steps("hook_not_a_gate")),
    Rule("gate_and_module_disjoint",
         "no file is both a scheduled gate in `REFLECT_GATES` and a core platform module (nor declares both `GATE` and `MODULE`)",
         _rule_steps("gate_and_module_disjoint")),
    Rule("no_direct_reflect_env",
         "production code outside `knobs.py`/`trust.py`/`trust_core.py` must not read `os.environ`/`os.getenv` directly",
         _rule_steps("no_direct_reflect_env")),
)

_BY_ID = {r.id: r for r in RULES}
_STYLE_IDS = frozenset({"style", "naming", "comment", "layout", "format"})
_RESERVED_RULE_IDS = frozenset(_BY_ID) | _STYLE_IDS


def _local_rules_rel(root=None):
    base = knobs.repo_root(root)
    p = knobs.repo_path("REFLECT_PRINCIPLES", base)
    if not p:
        return knobs.default("REFLECT_PRINCIPLES")
    try:
        rel = os.path.relpath(p, base).replace(os.sep, "/")
    except ValueError:
        return p.replace(os.sep, "/")
    return rel if not rel.startswith("..") else p.replace(os.sep, "/")


def _parse_rule_continue(item, rid):
    if "parallel" in item:
        return None, f"rule {rid!r} unknown field 'parallel' (use 'continue')"
    if "continue" in item:
        if not isinstance(item["continue"], bool):
            return None, f"rule {rid!r} continue must be boolean"
        return item["continue"], None
    return None, None


def _validate_local_entry(item, seen, *, root=None):
    if not isinstance(item, dict):
        return None, "entry must be an object"
    rid = str(item.get("id") or "").strip()
    text = str(item.get("text") or "").strip()
    if not rid or not text:
        return None, f"rule {rid or '?'!r} needs non-empty id, text, steps"
    if not re.fullmatch(r"[a-z][a-z0-9_]*", rid) or rid in _RESERVED_RULE_IDS or rid in seen:
        return None, f"invalid or duplicate rule id {rid!r}"
    cont, cont_err = _parse_rule_continue(item, rid)
    if cont_err is not None:
        return None, cont_err
    raw_steps = item.get("steps")
    if not isinstance(raw_steps, list):
        return None, f"rule {rid!r} steps invalid"
    rule_obj = Rule(rid, text, tuple(raw_steps), cont)
    return (None, f"rule {rid!r} steps invalid") if _cmd_shape_problems([rule_obj], root=root) else (rule_obj, None)


def parse_local_rules(data, rel=None, *, root=None):
    """Validate optional consumer `principles.json`; return `(tuple[Rule, ...], list[Message])`."""
    rel = _local_rules_rel(root) if rel is None else rel
    raw_list = data.get("rules") if isinstance(data, dict) else data
    if not isinstance(raw_list, list):
        return (), [i18n.M("doc.corrupt_json", path=rel, error="expected array or {rules: [...]}")]
    out: list[Rule] = []
    seen: set[str] = set()
    for item in raw_list:
        r, err = _validate_local_entry(item, seen, root=root)
        if err or r is None:
            return (), [i18n.M("doc.corrupt_json", path=rel, error=err or "invalid")]
        seen.add(r.id)
        out.append(r)
    return tuple(out), []


def _load_local_rules(root=None):
    base = knobs.repo_root(root)
    p = knobs.repo_path("REFLECT_PRINCIPLES", base)
    rel = _local_rules_rel(base)
    if not p or not os.path.exists(p):
        return (), []
    if not os.path.isfile(p):
        return (), [i18n.M("doc.corrupt_json", path=rel, error="not a file")]
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return (), [i18n.M("doc.corrupt_json", path=rel, error=str(exc))]
    return parse_local_rules(data, rel=rel, root=base)


def local_rules_problems(root=None):
    """Return validation problems for optional `<REFLECT_LOCAL_DIR>/<REFLECT_PRINCIPLES>`."""
    return _load_local_rules(root)[1]


def local_rules(root=None):
    """Return validated consumer local rules from `<REFLECT_LOCAL_DIR>/<REFLECT_PRINCIPLES>`."""
    return _load_local_rules(root)[0]


def all_rules(root=None):
    """Return upstream `RULES` plus validated consumer local rules."""
    return RULES + local_rules(root)


def rule(rid):
    """Fetch a `Rule` by id (raises `KeyError` if absent)."""
    return _BY_ID[rid]


def _rule_fact_entry(r):
    base: dict[str, Any] = {"value": r.text, "kind": "principle", "steps": [dict(s) for s in r.steps]}
    if r.parallel is not None:
        base["continue"] = r.parallel
    return base


def facts_of_rules(root=None):
    """Convert `all_rules()` (`RULES` + local rules) to `{principle.<id>: fact_dict}` for replay."""
    return {"principle." + r.id: _rule_fact_entry(r) for r in all_rules(root)}


def _single_cmd_shape_problem(r, *, root=None):
    errs = steps_shape_problems(r.steps, root=root)
    if errs:
        return (r.id, errs[0])
    return None


def _cmd_shape_problems(rows=None, *, root=None):
    rel = _local_rules_rel(root)
    out = [(rel, str(m)) for m in local_rules_problems(root)] if rows is None else []
    for r in (all_rules(root) if rows is None else rows):
        hit = _single_cmd_shape_problem(r, root=root)
        if hit is not None:
            out.append(hit)
    return out


def _emit_rule_check(label, bad, ok_msg):
    if bad:
        for item in bad:
            print(item)
        return 1
    print(ok_msg if label is None else f"{label}={len(bad)}")
    return 0


def _run_rule_cli(rid, root=None):
    counts: dict[str, tuple[str, Any]] = {
        "only_measured": ("facts_without_steps", check_only_measured),
        "hard_needs_criterion": ("shape_problems", lambda r: _cmd_shape_problems(root=r)),
        "falsifiable": ("gates_without_selftest", check_falsifiable),
        "host_agnostic": ("host_coupled", check_host_agnostic),
    }
    if rid in counts:
        label, fn = counts[rid]
        bad = fn(root)
        print(f"{label}={len(bad)}")
        return 1 if bad else 0
    if rid == "exec_position_is_a_command":
        return _emit_rule_check(None, all_exec_position_problems(root), "prose_positions=0")
    if rid in ("module_boundaries", "hook_not_a_gate", "gate_and_module_disjoint", "no_direct_reflect_env"):
        return _emit_rule_check(None, boundary_problems(rid, root=root), f"{rid}=ok")
    return i18n.fatal(f"unknown rule: {rid}")


def _parse_rule_arg(argv):
    for i, a in enumerate(argv):
        if a == "--rule":
            return (argv[i + 1] if i + 1 < len(argv) else ""), True
        if a.startswith("--rule="):
            return a[len("--rule="):], True
    return "", False


def _cli_main(argv):
    rid, has_rule = _parse_rule_arg(argv)
    if has_rule:
        return _run_rule_cli(rid) if rid else i18n.fatal("missing rule id for --rule")
    return 0


def _local_rule_flag_cases_ok():
    step = [{"argv": ["{python}", "-c", "pass"]}]
    cont_rows, cont_err = parse_local_rules([{"id": "local_cont", "text": "t", "continue": True, "steps": step}])
    if cont_err or len(cont_rows) != 1 or cont_rows[0].parallel is not True:
        return False
    if _rule_fact_entry(cont_rows[0]).get("continue") is not True:
        return False
    _, bad_cont = parse_local_rules([{"id": "bad_cont", "text": "t", "continue": "yes", "steps": step}])
    _, par_err = parse_local_rules([{"id": "old_par", "text": "t", "parallel": False, "steps": step}])
    return bool(bad_cont and par_err)


def _local_rules_ok():
    import tempfile  # noqa: PLC0415
    ok_rows, ok_err = parse_local_rules([{"id": "local_ok", "text": "t", "steps": [{"argv": ["{python}", "-c", "pass"]}]}])
    if ok_err or len(ok_rows) != 1 or ok_rows[0].id != "local_ok":
        return False
    _, dup_err = parse_local_rules([{"id": "only_measured", "text": "t", "steps": [{"argv": ["{python}", "-c", "pass"]}]}])
    _, style_err = parse_local_rules([{"id": "style", "text": "t", "steps": [{"argv": ["{python}", "-c", "pass"]}]}])
    _, bad_cmd = parse_local_rules([{"id": "local_bad", "text": "t", "steps": [{"argv": ["python3", "-V"], "env": {"A": "1"}}]}])
    _, bare_argv_err = parse_local_rules([{"id": "argv_bad", "text": "t", "argv": ["{python}", "-c", "pass"]}])
    _, leg_err = parse_local_rules([{"id": "legacy_bad", "text": "t", "cmd": "python3 reflect-local/a.py"}])
    if not (dup_err and style_err and bad_cmd and bare_argv_err and leg_err and _local_rule_flag_cases_ok()):
        return False
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "reflect-local"))
        with open(os.path.join(d, "reflect-local", knobs.default("REFLECT_PRINCIPLES")), "w", encoding="utf-8") as fh:
            fh.write(json.dumps([{"id": "disk_arr", "text": "t", "steps": [{"argv": ["{python}", "-c", "pass"]}]}]))
        disk_rows, disk_err = _load_local_rules(d)
        return not disk_err and len(disk_rows) == 1 and disk_rows[0].id == "disk_arr"


def _json_header_strict_ok():
    good = JSON_HDR_OPEN + '{"status":"ready-for-agent","settling":{"kind":"command","steps":[{"argv":["{python}","-V"]}]}}\n```\n\n# 1: sample\n'
    qmeta, body, err = parse_question_record(good)
    if err or body != "# 1: sample" or qmeta["settling"]["kind"] != "command":
        return False
    dup = JSON_HDR_OPEN + '{"status":"ready-for-agent","status":"resolved"}\n```\n# dup\n'
    if parse_question_record(dup)[2] is None:
        return False
    unclosed = JSON_HDR_OPEN + '{"status":"resolved"}\n# missing fence\n'
    if parse_question_record(unclosed)[2] is None:
        return False
    crlf = '```json\r\n{"status":"resolved","settling":{"kind":"command","steps":[{"argv":["{python}","-V"]}]}}\r\n```\r\n# crlf\r\n'
    cmeta, cbody, cerr = parse_question_record(crlf)
    if cerr or cmeta["status"] != "resolved" or cbody != "# crlf":
        return False
    legacy = "# 2: old\n\n**Status:** resolved\n\n**Settling:** python3 x.py -- rc=0 => ok; rc=1 => bad\n"
    return parse_question_record(legacy)[2] is not None


def _boundary_principles_ok():
    import tempfile  # noqa: PLC0415
    kinds = (
        "module_boundaries",
        "hook_not_a_gate",
        "gate_and_module_disjoint",
        "no_direct_reflect_env",
    )
    if any(boundary_problems(k) for k in kinds):
        return False
    with tempfile.TemporaryDirectory() as rt:
        zd = os.path.join(rt, "zreflect")
        ld = os.path.join(rt, "reflect-local")
        os.makedirs(zd)
        os.makedirs(ld)
        for fn, src in {
            "knobs.py": "from zreflect import ast\n",
            "doctor.py": "import check_facts\n",
            "trust.py": "import zreflect.facts\n",
            "doc.py": "import harness\n",
            "both.py": "GATE: dict = {}\nMODULE = 1\n",
            "harness.py": 'import os\nX = os.environ.get("REFLECT_FACTS")\n',
        }.items():
            open(os.path.join(zd, fn), "w", encoding="utf-8").write(src)
        open(os.path.join(ld, "hook.py"), "w", encoding="utf-8").write("GATE: int = 1\n")
        agg = boundary_problems("module_boundaries", root=rt)
        env_hits = boundary_problems("no_direct_reflect_env", root=rt)
        direct_pair = direct_environ_hits([
            ("zreflect/bad.py", 'import os\ndef read():\n    return os.environ["REFLECT_FACTS"] or os.getenv("FOO")\n'),
            ("zreflect/aliases.py",
             ('from os import environ as E, getenv as G\nimport os as _os\n'
              'A = E.pop("P", None)\nB = _os.environ.setdefault("S", "1")\nC = "M" in E\nD = G("GV")\n')),
            ("zreflect/trust.py", 'import os\nX = os.environ.get("BAR")\n'),
            ("zreflect/copy_ok.py", 'import os\nE = dict(os.environ)\nos.environ["K"] = "V"\n'),
        ])
        prod_called_by_cases = direct_environ_hits([
            ("zreflect/prod.py",
             'import os\ndef run():\n    return os.environ.get("REFLECT_FACTS")\ndef _cases():\n    return [("t", lambda: run() is None)]\n'),
        ])
        return (all(boundary_problems(k, root=rt) for k in kinds)
                and "doctor.py:check_facts" in agg
                and "knobs.py:ast" in agg
                and any("harness.py:2:REFLECT_FACTS" in h for h in env_hits)
                and direct_pair == [
                    "zreflect/bad.py:3:REFLECT_FACTS",
                    "zreflect/bad.py:3:FOO",
                    "zreflect/aliases.py:3:P",
                    "zreflect/aliases.py:4:S",
                    "zreflect/aliases.py:5:M",
                    "zreflect/aliases.py:6:GV",
                ]
                and prod_called_by_cases == ["zreflect/prod.py:3:REFLECT_FACTS"])


def _only_measured_validates_shape_ok():
    import tempfile  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as rt:
        with open(os.path.join(rt, "FACTS.json"), "w", encoding="utf-8") as fh:
            json.dump({"facts": {
                "good": {"value": 1, "steps": [{"argv": ["python3", "-V"]}]},
                "bad_field": {"value": 2, "steps": [{"argv": ["python3", "-V"], "bogus": 1}]},
                "empty_steps": {"value": 3, "steps": []},
            }}, fh)
        return check_only_measured(rt) == ["bad_field", "empty_steps"]


def _cases():
    return [
        ("doc.rules_well_formed", lambda: _cmd_shape_problems(RULES) == []),
        ("doc.local_rules_validation", _local_rules_ok),
        ("doc.ids_unique_and_valid",
         lambda: len({r.id for r in RULES}) == len(RULES)
         and all(re.fullmatch(r"[a-z][a-z0-9_]*", r.id) and r.text.strip() for r in RULES)),
        ("doc.lookup_works", lambda: rule("only_measured").id == "only_measured"),
        ("★ doc.empty_steps_is_rejected",
         lambda: _cmd_shape_problems([Rule("x", "t", ())]) == [("x", "steps_empty")]
         and steps_shape_problems([{"argv": ["uv", "run", "pytest"]}]) == []),
        ("★ doc.only_measured_validates_step_shape", _only_measured_validates_shape_ok),
        ("★ doc.json_header_strict_and_dup_keys", _json_header_strict_ok),
        ("★ living.sections_and_appendix",
         lambda: section_is_living("## 5 old", ("5",)) is False
         and section_is_living("## 6 new", ("5",)) is True
         and section_is_living("## " + chr(0x9644)) is True),
        ("★ doc.question_parser_json_only",
         lambda: status_of(JSON_HDR_OPEN + '{"status":"Resolved now"}\n```\n# q\n') == "resolved"
         and is_resolved(JSON_HDR_OPEN + '{"status":"resolved"}\n```\n# q\n')
         and not is_resolved("# legacy\n**Status:** resolved\n")),
        ("★ doc.boundary_principles_falsifiable", _boundary_principles_ok),
    ]


if __name__ == "__main__":
    sys.exit(i18n.main_selftest_or(sys.argv[1:], "doc", _cases, _cli_main))
