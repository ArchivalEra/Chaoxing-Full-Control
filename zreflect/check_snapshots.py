#!/usr/bin/env python3
"""Module-level snapshot aliasing gate.

Guards against mutable global snapshots in ``zreflect/*.py``:
``from knobs import GATE_REPO`` freezes a value copy at import time, and
top-level derived assignments such as ``OUT = repo("L.json")`` freeze its
derived value. Import the module and read the attribute on demand instead.

Boundaries:
  - Static AST analysis flags risk shapes without proving runtime reassignment.
  - Assignments outside the scan surface (``REFLECT_SNAPSHOT_ROOT``, defaulting
    to ``knobs.zdir()``) are invisible.
"""
from __future__ import annotations

import ast
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import knobs  # noqa: E402
import steps as steps_mod  # noqa: E402
from i18n import M, fatal, finish, main_selftest_or  # noqa: E402

KNOB = "REFLECT_SNAPSHOT_ROOT"


def _module_level_assigns(tree):
    """Names assigned at module top level (`NAME = ...` / `NAME: T = ...`)."""
    return {name for node in tree.body
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            for name in _target_names(node)}


def _assign_targets(node):
    """All targets written by an assignment-like node (`Assign` / `AnnAssign` / `AugAssign`)."""
    if isinstance(node, ast.Assign):
        return node.targets
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        return [node.target]
    return []


def _attribute_mutations(tree):
    """Shape 1: `<src_mod>.<name> = ...`."""
    out = set()
    for node in ast.walk(tree):
        for t in _assign_targets(node):
            if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name):
                out.add((t.value.id, t.attr))
    return out


def _module_global_mutations(tree, module):
    """Shape 2: the module itself reassigns via `global NAME` (rewrite within the same module)."""
    globs = _globals_of(tree)
    out = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AugAssign)):
            continue
        for t in _assign_targets(node):
            if isinstance(t, ast.Name) and t.id in globs:
                out.add((module, t.id))
    return out


def _mutated_globals(trees):
    """Index the `(module, name)` pairs reassigned via `mod.X = ...` or `global X`."""
    out = set()
    for module, tree in trees.items():
        out |= _attribute_mutations(tree)
        out |= _module_global_mutations(tree, module)
    return out


def _globals_of(tree):
    """All names covered by `global <name>` declarations in this module."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            out.update(node.names)
    return out


def _functions_reading(src_tree, name):
    """Top-level function names in `src_mod` that directly load `name`."""
    return {
        node.name
        for node in src_tree.body
        if isinstance(node, ast.FunctionDef)
        and any(isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)
                for n in ast.walk(node))
    }


def _direct_calls(node):
    """Function/attribute names called directly inside `node` (skipping lazy lambda bodies)."""
    out: set[str] = set()
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, ast.Call):
            if isinstance(n.func, ast.Name):
                out.add(n.func.id)
            elif isinstance(n.func, ast.Attribute):
                out.add(n.func.attr)
        stack.extend(ast.iter_child_nodes(n))
    return out


def _is_valued_assign(node):
    return isinstance(node, ast.Assign) or (
        isinstance(node, ast.AnnAssign) and node.value is not None
    )


def _module_level_assign_nodes(tree):
    """All valued assignment nodes at module top level (including class attributes)."""
    nodes = []
    for node in tree.body:
        if _is_valued_assign(node):
            nodes.append(node)
        elif isinstance(node, ast.ClassDef):
            nodes.extend(n for n in node.body if _is_valued_assign(n))
    return nodes


def _target_names(node):
    """Target names of an assignment node (`Assign` / `AnnAssign` / `AugAssign`)."""
    return [t.id for t in _assign_targets(node) if isinstance(t, ast.Name)]


def _module_level_derivations(tree, src_mod, name, readers=()):
    """Names assigned at module top level whose value mentions `src_mod.name` or
    directly calls a reader function/attribute.
    """
    marker = "%s.%s" % (src_mod, name)
    reader_set = set(readers)
    hits = []
    for node in _module_level_assign_nodes(tree):
        text = ast.unparse(node.value)
        hit = marker in text or (bool(reader_set) and bool(_direct_calls(node.value) & reader_set))
        if hit:
            hits += _target_names(node)
    return hits


def _loaded_names(tree):
    """Set of all names read (`Load`) in this module, cached once for O(1) lookup."""
    return {n.id for n in ast.walk(tree)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


def _index(sources):
    """Precompute ASTs, assignments, mutations, loaded names, and direct reader sets."""
    trees = {}
    rels = {}
    for mod, src in sources.items():
        if isinstance(src, tuple):
            rel, src = src
        else:
            rel = mod + ".py"
        rels[mod] = rel
        try:
            trees[mod] = ast.parse(src)
        except SyntaxError:
            continue
    assigned = {mod: _module_level_assigns(tree) for mod, tree in trees.items()}
    mutated = _mutated_globals(trees)
    mutable = {(m, n) for m, names in assigned.items() for n in names
               if (m, n) in mutated}
    return {
        "trees": trees,
        "rels": rels,
        "assigned": assigned,
        "mutable": mutable,
        "loaded": {mod: _loaded_names(tree) for mod, tree in trees.items()},
        "readers": {(m, n): _functions_reading(trees[m], n)
                    for (m, n) in mutable},
    }


def _derived_hits(ix, mod, tree, src_mod, names):
    """In one consumer module: names where a mutable global from `src_mod` is baked into a derived constant."""
    loaded = ix["loaded"][mod]
    hits = []
    for name in sorted(names):
        if (src_mod, name) not in ix["mutable"]:
            continue
        readers = ix["readers"].get((src_mod, name), set())
        for derived in _module_level_derivations(tree, src_mod, name, readers):
            if derived in loaded:
                hits.append(M("snapshot.derived_copy",
                              file=ix["rels"][mod], derived=derived,
                              source=src_mod, imported=name))
    return hits


def _derived_copy_problems(ix):
    """2. **Derived snapshots**: the module top level stores "an expression containing a mutable global" as a constant (freezes just like an import)."""
    out: list[str] = []
    for mod, tree in sorted(ix["trees"].items()):
        for src_mod, names in sorted(ix["assigned"].items()):
            out += _derived_hits(ix, mod, tree, src_mod, names)
    return out


def _import_source_module(node):
    if not node.module:
        return None
    if node.level > 0:
        return node.module.split(".")[-1]
    return node.module.removeprefix("zreflect.")


def _mutable_copy_problems(ix):
    """1. **Value snapshots**: `from <local module> import ALL_CAPS` where that global is reassigned elsewhere => the copy stays frozen at import time."""
    out: list[str] = []
    for mod, tree in sorted(ix["trees"].items()):
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            src_mod = _import_source_module(node)
            for name in _frozen_imports(ix, mod, node, src_mod):
                out.append(M("snapshot.mutable_copy",
                             file=ix["rels"][mod], imported=name,
                             source=src_mod))
    return out


def _frozen_imports(ix, mod, node, src_mod=None):
    """Which names in this `from <src> import ...` are **value snapshots** (the copy freezes)."""
    src_mod = _import_source_module(node) if src_mod is None else src_mod
    if src_mod not in ix["trees"] or src_mod not in ix["assigned"]:
        return []
    loaded = ix["loaded"][mod]
    out: list[str] = []
    for alias in node.names:
        if alias.name == "*":
            out.extend(n for n in sorted(ix["assigned"][src_mod])
                       if (src_mod, n) in ix["mutable"])
            continue
        name = alias.name
        if name not in ix["assigned"][src_mod] or (src_mod, name) not in ix["mutable"]:
            continue
        if (alias.asname or name) not in loaded:
            continue
        out.append(name)
    return out


def problems(paths=None, sources=None):
    """Pure function: return the problem list (empty = no snapshot risk).

    `sources` accepts injected `{module name: source}` (for self-proof, zero
    file I/O).

    Orchestration only: the index is built once (`_index`), and each of the
    two detection passes reads it (`_mutable_copy_problems` /
    `_derived_copy_problems`). Previously both passes were jammed into one
    function with indexing interleaved -- to change one you had to read the
    other.
    """
    if sources is None:
        if paths is None:
            return [M("snapshot.empty_scan")]
        sources = {}
        for name, src in paths:
            mod = name[:-3] if name.endswith(".py") else name
            sources[mod] = (name, src)
    if not sources:
        return [M("snapshot.empty_scan")]
    ix = _index(sources)
    return _derived_copy_problems(ix) + _mutable_copy_problems(ix)


def run(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    root = knobs.zdir() if not knobs.is_set(KNOB) else knobs.repo_path(KNOB)
    if not root or not os.path.isdir(root):
        return fatal(M("snapshot.scan_empty_dir", root=root or ""))
    paths = knobs.py_sources(root)
    if not paths:
        return fatal(M("snapshot.scan_empty_dir", root=root))
    probs = problems(paths)
    return finish(M("snapshot.title"), probs,
                  M("snapshot.ok", files=len(paths)))


CHECK_AS_SOURCE = 'SHARED = "/x"\n'
CHECK_AS_VICTIM = ('import check_zzz\ncheck_zzz.SHARED = "/y"\n'
                   'from check_zzz import SHARED\ndef f():\n    return SHARED\n')

GATE_WITH_REPO = """
GATE_REPO = "/repo"
def repo(*parts):
    return os.path.join(GATE_REPO, *parts)
def set_repo(p):
    global GATE_REPO
    GATE_REPO = p
"""


def _fixtures():
    """Fixture source dict for the self-proof.

    Built inside a function, never as module-level constants: the gate scans
    module-level assignments, so hoisting these would make the gate report its
    own fixtures as derived snapshots.
    """
    return {
        "good": "GATE_REPO = \"/repo\"\nCONST = [1]\n",
        "good_user": "from gate import CONST\ndef f():\n    return CONST\n",
        "bad_gate": ("GATE_REPO = \"/repo\"\ndef set_repo(p):\n"
                     "    global GATE_REPO\n    GATE_REPO = p\n"),
        "bad_user": "from gate import GATE_REPO\ndef f():\n    return GATE_REPO\n",
        "ok_style": "import gate\ndef f():\n    return gate.GATE_REPO\n",
    }


def _cases_value_copy(fx):
    """Value copies: constants/attribute reads pass; mutable global imports fail."""
    mut_code = "snapshot.mutable_copy"
    return [
        ("snapshot.constant_copy_is_fine",
         lambda: problems(sources={"gate": fx["good"],
                                   "check_x": fx["good_user"]}) == []),
        ("snapshot.attribute_style_is_fine",
         lambda: problems(sources={"gate": fx["bad_gate"],
                                   "check_x": fx["ok_style"]}) == []),
        ("\u2605 snapshot.mutable_copy",
         lambda: [p.code for p in problems(
             sources={"gate": fx["bad_gate"], "check_x": fx["bad_user"]})
         ] == [mut_code]),
        ("snapshot.dead_import_not_reported",
         lambda: problems(sources={
             "gate": fx["bad_gate"],
             "check_x": "from gate import GATE_REPO\n"}) == []),
        ("\u2605 snapshot.source_from_any_module",
         lambda: [p.code for p in problems(sources={
             "check_zzz": CHECK_AS_SOURCE, "victim": CHECK_AS_VICTIM})
         ] == [mut_code]),
        ("\u2605 snapshot.star_and_relative_imports",
         lambda: [p.code for p in problems(sources={
             "gate": fx["bad_gate"],
             "u_star": "from gate import *\n",
             "u_rel": "from .gate import GATE_REPO\nprint(GATE_REPO)\n",
         })] == [mut_code, mut_code]),
    ]


def _cases_derived():
    """Derived snapshots: top-level calls reading mutable globals."""
    deriv_code = "snapshot.derived_copy"
    return [
        ("\u2605 snapshot.derived_copy",
         lambda: [p.code for p in problems(sources={
             "gate": GATE_WITH_REPO,
             "facts": "OUT = repo('L.json')\nprint(OUT)\n"})
         ] == [deriv_code]),
        ("\u2605 snapshot.derived_copy_annotated",
         lambda: [p.code for p in problems(sources={
             "gate": GATE_WITH_REPO,
             "facts": "OUT: str = repo('L.json')\nprint(OUT)\n"})
         ] == [deriv_code]),
    ]


def _default_root_case():
    """Default scan anchors at tool repo regardless of cwd."""
    import tempfile  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        rc, _out = steps_mod.run_step(
            {"argv": [sys.executable, os.path.abspath(__file__)]},
            cwd=d,
            root=d,
            timeout=knobs.positive_number("REFLECT_REPLAY_TIMEOUT")[0],
        )
        return rc == 0


def _cases():
    """Value copies, derived snapshots, empty input, and cwd independence."""
    return (_cases_value_copy(_fixtures()) + _cases_derived()
            + [("\u2605 snapshot.empty_scan",
                lambda: problems(sources={}) != []),
               ("★ snapshot.default_root_is_cwd_free",
                lambda: _default_root_case())])


if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:],
                              M("gate.title.snapshot"), _cases(), run))
