#!/usr/bin/env python3
"""Middle-layer gate: disallow pass-through and single-use wrapper layers in suite modules."""
from __future__ import annotations

import ast
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate  # noqa: E402
import knobs  # noqa: E402
from gate import fatal, finish, main_selftest_or, meta  # noqa: E402
from i18n import M  # noqa: E402

KNOB = "REFLECT_LAYERS_ROOT"
_EXCLUDED_PRIVATE_PREFIXES = ("__", "_selftest", "_cases")


def _single_call(fn):
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        body = body[1:]
    if len(body) != 1:
        return None
    stmt = body[0]
    if isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call):
        return stmt.value
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        return stmt.value
    return None


def _simple_call_target(fn_node):
    if isinstance(fn_node, ast.Name):
        return None, fn_node.id
    if isinstance(fn_node, ast.Attribute) and isinstance(fn_node.value, ast.Name):
        return fn_node.value.id, fn_node.attr
    return None


def _pos_args_match(args, call_args):
    pos_names = [a.arg for a in args.posonlyargs + args.args]
    star_name = args.vararg.arg if args.vararg else None
    got_pos = []
    got_star = False
    for a in call_args:
        if isinstance(a, ast.Starred) and star_name and not got_star and isinstance(a.value, ast.Name) and a.value.id == star_name:
            got_star = True
        elif isinstance(a, ast.Name) and not got_star:
            got_pos.append(a.id)
        else:
            return False
    return got_pos == pos_names and bool(star_name) == got_star


def _kw_args_match(args, call_kws):
    kw_names = [a.arg for a in args.kwonlyargs]
    kwstar = args.kwarg.arg if args.kwarg else None
    got_kw = {}
    got_kwstar = False
    for kw in call_kws:
        if kw.arg is None and kwstar and not got_kwstar and isinstance(kw.value, ast.Name) and kw.value.id == kwstar:
            got_kwstar = True
        elif kw.arg is not None and not got_kwstar and kw.arg not in got_kw and isinstance(kw.value, ast.Name):
            got_kw[kw.arg] = kw.value.id
        else:
            return False
    return len(got_kw) == len(kw_names) and all(got_kw.get(k) == k for k in kw_names) and bool(kwstar) == got_kwstar


def _is_verbatim_passthrough(fn, call):
    if _simple_call_target(call.func) is None:
        return False
    if fn.args.defaults or any(d is not None for d in fn.args.kw_defaults):
        return False
    return _pos_args_match(fn.args, call.args) and _kw_args_match(fn.args, call.keywords)


def _mod_imports(tree, suite_mods):
    mod_aliases: dict[str, str] = {}
    fn_imports: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                if top in suite_mods:
                    mod_aliases[a.asname or top] = top
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            top = node.module.split(".")[0]
            if top in suite_mods:
                for a in node.names:
                    fn_imports[a.asname or a.name] = (top, a.name)
    return mod_aliases, fn_imports


def _cross_refs(trees, suite_mods):
    refs: set[tuple[str, str]] = set()
    for mod_name, tree in trees.items():
        mod_aliases, fn_imports = _mod_imports(tree, suite_mods)
        for src_mod, orig in fn_imports.values():
            if src_mod != mod_name:
                refs.add((src_mod, orig))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                src = mod_aliases.get(node.value.id)
                if src and src != mod_name:
                    refs.add((src, node.attr))
    return refs


def _targets_suite_fn(mod_name, call, mod_defs, suite_mods, mod_aliases, fn_imports):
    tgt = _simple_call_target(call.func)
    if tgt is None:
        return False
    base, name = tgt
    if base is None:
        if name in mod_defs.get(mod_name, ()):
            return True
        if name in fn_imports:
            src_mod, orig = fn_imports[name]
            return orig in mod_defs.get(src_mod, ())
        return False
    src_mod = mod_aliases.get(base)
    return bool(src_mod and src_mod in suite_mods and name in mod_defs.get(src_mod, ()))


def _name_ref_counts(tree):
    counts: dict[str, int] = {}
    call_fn_ids = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    value_refs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            counts[node.id] = counts.get(node.id, 0) + 1
            if id(node) not in call_fn_ids:
                value_refs.add(node.id)
    return counts, value_refs


def _module_problems(mod_name, tree, mod_defs, suite_mods, cross_refs):
    out = []
    mod_aliases, fn_imports = _mod_imports(tree, suite_mods)
    counts, value_refs = _name_ref_counts(tree)
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.decorator_list:
            continue
        if node.name.startswith("__") or node.name == "_cases":
            continue
        call = _single_call(node)
        if call is None:
            continue
        if _is_verbatim_passthrough(node, call):
            out.append(M("layers.passthrough_wrapper", file=mod_name + ".py",
                         func=node.name, target=ast.unparse(call.func)))
            continue
        if (node.name.startswith("_") and not node.name.startswith(_EXCLUDED_PRIVATE_PREFIXES)
                and counts.get(node.name, 0) <= 1 and node.name not in value_refs
                and (mod_name, node.name) not in cross_refs
                and _targets_suite_fn(mod_name, call, mod_defs, suite_mods, mod_aliases, fn_imports)):
            out.append(M("layers.single_use_wrapper", file=mod_name + ".py",
                         func=node.name, target=ast.unparse(call.func)))
    return out


def problems(paths=None, sources=None):
    """Audit suite Python sources for pass-through or single-use middle-layer functions."""
    if sources is None:
        if not paths:
            return [M("layers.empty_scan")]
        sources = {(name[:-3] if name.endswith(".py") else name): src for name, src in paths}
    if not sources:
        return [M("layers.empty_scan")]
    trees: dict[str, ast.Module] = {}
    out = []
    for mod_name in sorted(sources):
        try:
            trees[mod_name] = ast.parse(sources[mod_name])
        except SyntaxError as exc:
            out.append(M("layers.parse_error", file=mod_name + ".py", error=exc))
    suite_mods = set(trees)
    mod_defs = {m: {n.name for n in t.body if isinstance(n, ast.FunctionDef)} for m, t in trees.items()}
    cross = _cross_refs(trees, suite_mods)
    for mod_name in sorted(trees):
        out += _module_problems(mod_name, trees[mod_name], mod_defs, suite_mods, cross)
    return out


def run(argv=None):
    _ = argv
    configured = (knobs.raw(KNOB) or "").strip()
    root = gate.zdir() if not configured else os.path.join(gate.GATE_REPO, configured)
    if not os.path.isdir(root):
        return fatal(M("layers.scan_empty_dir", root=root))
    paths = gate.py_sources(root)
    if not paths:
        return fatal(M("layers.scan_empty_dir", root=root))
    return finish(M("gate.title.layers"), problems(paths), M("layers.ok", files=len(paths)))


def _default_root_case():
    import shutil  # noqa: PLC0415
    import subprocess  # noqa: PLC0415
    import tempfile  # noqa: PLC0415

    d = tempfile.mkdtemp()
    env = {k: v for k, v in os.environ.items() if k != KNOB}
    try:
        p = subprocess.run([sys.executable, os.path.abspath(__file__)],
                           cwd=d, env=env, capture_output=True, text=True,
                           timeout=120, encoding="utf-8", errors="replace")
        return p.returncode == 0
    finally:
        shutil.rmtree(d, True)


def _cases():
    pt_code = "layers.passthrough_wrapper"
    su_code = "layers.single_use_wrapper"
    return [
        ("layers.direct_call_and_alias_ok",
         lambda: problems(sources={
             "core": "class Cls:\n    def __init__(self, x, flag=False):\n        self.x = (x, flag)\ndef target(*a, y=1):\n    return len(a) + y\n",
             "app": ("import core\nfrom core import Cls\nalias = core.target\n"
                     "def calc(x):\n    y = x * 2\n    return core.target(y)\n"
                     "def reorder(x, *a):\n    return core.target(*a, x)\n"
                     "def _mk(x):\n    return Cls(x, flag=False)\n"
                     "def _cb(x):\n    return core.target(x, y=2)\n"
                     "def use_cb(xs):\n    return list(map(_cb, xs))\n"),
         }) == []),
        ("★ layers.passthrough_def_rejected",
         lambda: [p.code for p in problems(sources={
             "core": "def g(x, y):\n    return x + y\ndef h():\n    return 1\n",
             "app": "import core\ndef f(x, y):\n    return core.g(x, y)\ndef z():\n    return core.h()\n",
         })] == [pt_code, pt_code]),
        ("★ layers.passthrough_star_and_effect_rejected",
         lambda: [p.code for p in problems(sources={
             "app": "def real(*a, **kw):\n    return len(a) + len(kw)\ndef wrap(*a, **kw):\n    return real(*a, **kw)\ndef eff(x):\n    real(x)\n",
         })] == [pt_code, pt_code]),
        ("★ layers.single_use_private_wrapper_rejected",
         lambda: [p.code for p in problems(sources={
             "core": "def target(x, flag=False):\n    return x if flag else 0\n",
             "app": "import core\ndef _mid(x):\n    return core.target(x, flag=True)\ndef run(v):\n    return _mid(v + 1)\n",
         })] == [su_code]),
        ("★ layers.empty_scan_rejected",
         lambda: [p.code for p in problems(sources={})] == ["layers.empty_scan"]),
        ("★ layers.default_root_is_cwd_free", lambda: _default_root_case()),
    ]


GATE = meta("Middle-layer gate",
            "suite callers invoke target functions directly without pass-through or single-use wrapper middle layers",
            knobs=("REFLECT_LAYERS_ROOT",), scopes=("*.py",))

if __name__ == "__main__":
    raise SystemExit(main_selftest_or(sys.argv[1:], M("gate.title.layers"), _cases, run))
