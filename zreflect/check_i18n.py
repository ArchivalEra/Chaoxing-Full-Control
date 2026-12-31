#!/usr/bin/env python3
"""Zero-language coverage gate (`M(code)` + optional language pack sync/coverage)."""
from __future__ import annotations

import ast
import os
import re
import sys
from typing import TypeGuard

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import i18n  # noqa: E402
import knobs  # noqa: E402
from i18n import CJK_LO, M, fatal, finish, han, main_selftest_or  # noqa: E402

DEFAULT_ROOTS = (knobs.default("REFLECT_I18N_ROOT"),)
KNOB = "REFLECT_I18N_ROOT"
PINNED_MARK = "PINNED:"


_EXEMPT_CALLS = ("Rule", "compile",
                 "startswith", "endswith", "match", "search", "fullmatch", "find")
_SEM_RE = re.compile(r'"(knobs\.sem\.[a-z0-9_.]+)"')
_SELFTEST_CODE_PREFIXES = ("probe.",)
_PH = re.compile(r"%\(([A-Za-z_][A-Za-z0-9_]*)\)"
                 r"(?:[#0\-+ ]*)(?:\d+)?(?:\.\d+)?[hlL]?([diouxXeEfFgGcrsa])")
_PLACEHOLDER_RE = re.compile(r"%\((\w+)\)")
_BRACE_RE = re.compile(r"\{[a-z_][a-z0-9_]*\}")


def _declares_pinned(doc):
    return any(ln.lstrip().lstrip("#").lstrip().startswith(PINNED_MARK)
               for ln in (doc or "").splitlines())


def _pinned_by_comment(src, node):
    lines = src.splitlines()
    idx = node.lineno - 2
    return idx >= 0 and lines[idx].lstrip().startswith("#") and _declares_pinned(lines[idx])


def _is_msg_call(node: ast.AST) -> TypeGuard[ast.Call]:
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    return ((isinstance(f, ast.Name) and f.id == "M")
            or (isinstance(f, ast.Attribute) and f.attr == "M"))


def _docstring_nodes(tree):
    nodes: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if not node.body:
            continue
        stmt = node.body[0]
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            nodes.add(id(stmt.value))
    return nodes


def _msg_consts(tree):
    return {id(n) for node in ast.walk(tree) if _is_msg_call(node)
            for n in ast.walk(node) if isinstance(n, ast.Constant)}


def _branch_constants(node):
    return {id(n) for n in ast.walk(node) if isinstance(n, ast.Constant)}


def _exempt_call_args(tree):
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = getattr(node.func, "id", "") or getattr(node.func, "attr", "")
            if fn in _EXEMPT_CALLS:
                for arg in list(node.args) + [kw.value for kw in node.keywords]:
                    out |= _branch_constants(arg)
    return out


def _pinned_constants(tree, src):
    out = set()
    for node in ast.walk(tree):
        fn_pinned = (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and _declares_pinned(ast.get_docstring(node, clean=False)))
        assign_pinned = isinstance(node, ast.Assign) and _pinned_by_comment(src, node)
        if fn_pinned or assign_pinned:
            out |= _branch_constants(node)
    return out


def _exempt_ids(tree, name, src):
    out = _exempt_call_args(tree) | _pinned_constants(tree, src)
    if name == "i18n.py":
        out |= _branch_constants(tree)
    return out


def _bare_text_problems(name, tree, src, doc_nodes=None, fixture_lines=None):
    if not han(src) and not any(e in src for e in ("\\u", "\\U", "\\N")):
        return []
    out = []
    if doc_nodes is None:
        doc_nodes = _docstring_nodes(tree)
    msg_consts = _msg_consts(tree)
    exempt = _exempt_ids(tree, name, src)
    if fixture_lines is None:
        fixture_lines = _fixture_scope_lines(tree)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        v = node.value
        if not han(v) or id(node) in doc_nodes or id(node) in msg_consts or id(node) in exempt:
            continue
        if (node.lineno in fixture_lines
                and re.match(r"^\s*(?:★\s*)?[a-z_][a-z0-9_]*(?:\.[a-z0-9_.]+)+", v)):
            continue
        out.append(M("i18n_cover.bare_text", file=name, lineno=node.lineno, text=v[:40]))
    return out


def _non_literal_code_problems(name, tree, fixture_lines=None, pinned_lines=None):
    fl = _fixture_scope_lines(tree) if fixture_lines is None else fixture_lines
    pl = _pinned_lines(tree) if pinned_lines is None else pinned_lines
    exempt = fl | pl
    out = []
    for node in ast.walk(tree):
        if not _is_msg_call(node) or not node.args or node.lineno in exempt:
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            continue
        out.append(M("i18n_cover.code_not_literal", file=name,
                     lineno=node.lineno, kind=type(first).__name__))
    return out


def _cases_scope(tree):
    fns = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_cases"]
    if not fns:
        return []
    fn = fns[0]
    called = {n.func.id for n in ast.walk(fn)
              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    helpers = [n for n in tree.body
               if isinstance(n, ast.FunctionDef) and n.name in called
               and not _declares_pinned(ast.get_docstring(n, clean=False))]
    return [fn] + helpers


def _fixture_scope_lines(tree):
    spans: set[int] = set()
    for body in _cases_scope(tree):
        for node in ast.walk(body):
            lo = getattr(node, "lineno", None)
            if lo:
                spans.update(range(lo, (getattr(node, "end_lineno", lo) or lo) + 1))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and isinstance(node.value, (ast.BinOp, ast.Call))
                and any(isinstance(t, ast.Name) and t.id.isupper() for t in node.targets)):
            spans.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return spans


def _pinned_lines(tree):
    spans: set[int] = set()
    for node in ast.walk(tree):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and _declares_pinned(ast.get_docstring(node, clean=False))):
            spans.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return spans


def _extract_codes(tree, src):
    codes = {
        node.args[0].value for node in ast.walk(tree)
        if _is_msg_call(node) and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }
    codes |= set(_SEM_RE.findall(src))
    return {c for c in codes if not any(c.startswith(p) for p in _SELFTEST_CODE_PREFIXES)}


def _audit_paths(paths):
    if not paths:
        return [M("i18n_cover.empty_scan")], set(), set()
    out, codes, refs = [], set(), set()
    for name, src in paths:
        try:
            tree = ast.parse(src)
        except SyntaxError as e:
            out.append(M("i18n_cover.parse_error", file=name, error=e))
            continue
        doc_nodes = _docstring_nodes(tree)
        fix_lines = _fixture_scope_lines(tree)
        pin_lines = _pinned_lines(tree)
        out += _bare_text_problems(name, tree, src, doc_nodes=doc_nodes, fixture_lines=fix_lines)
        out += _non_literal_code_problems(name, tree, fixture_lines=fix_lines, pinned_lines=pin_lines)
        codes |= _extract_codes(tree, src)
        refs |= _string_literals(tree, doc_nodes)
    return out, codes, refs


def problems(paths):
    """Audit `[(name, src)]` for bare natural language, non-literal `M()`, and non-ASCII prose."""
    return _audit_paths(paths)[0]


def _string_literals(tree, doc_nodes):
    return {
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and id(node) not in doc_nodes
    }


def _default_source_paths():
    base = knobs.zdir()
    return list(knobs.py_sources(base))


def used_codes(paths=None):
    """Collect literal `M(...)` and `knobs.sem.*` codes emitted by suite sources."""
    return _audit_paths(_default_source_paths() if paths is None else paths)[1]


def used_literals(paths=None):
    """Collect all non-docstring string literals referenced in suite sources."""
    return _audit_paths(_default_source_paths() if paths is None else paths)[2]


def _load_tables(langs, load):
    tables = {}
    for lang in langs:
        try:
            tables[lang] = load(lang)
        except Exception as e:                           # noqa: BLE001
            return {}, [M("knobs.pack_unreadable", lang=lang, error=e)]
    return tables, None


def _load_served_tables(loader=None, discovery=None):
    load = loader if loader is not None else i18n.load_pack
    try:
        langs = list((discovery or i18n.installed_langs)())
    except i18n.PacksUnreadable as e:
        return None, [M("knobs.pack_unreadable", lang="*", error=e)]
    served = () if discovery is not None else knobs.get_list("REFLECT_LANGS")
    if served:
        missing_srv = sorted(l for l in served if l not in langs)
        if missing_srv:
            return None, [M("knobs.pack_missing_served", lang=lang) for lang in missing_srv]
        langs = [l for l in langs if l in served]
    if not langs:
        return {}, None
    return _load_tables(sorted(langs), load)


def pack_coverage_problems(codes=None, loader=None, discovery=None, *, tables=None):
    """Ensure every code used by core source exists in every served/installed pack."""
    codes = used_codes() if codes is None else set(codes)
    if tables is None:
        tables, load_err = _load_served_tables(loader, discovery)
        if load_err is not None:
            return load_err
    if not codes or not tables:
        return []
    out = []
    for lang, table in tables.items():
        missing = sorted(codes - set(table))
        if missing:
            out.append(M("knobs.pack_missing_code", lang=lang,
                         count=len(missing), codes=", ".join(missing[:8])))
    return out


def pack_orphan_problems(refs=None, loader=None, discovery=None, *, tables=None):
    """Ensure every key in every served/installed pack is referenced by a source literal."""
    refs = used_literals() if refs is None else set(refs)
    if tables is None:
        tables, load_err = _load_served_tables(loader, discovery)
        if load_err is not None:
            return load_err
    if not tables:
        return []
    out = []
    for lang, table in tables.items():
        orphans = sorted(set(table) - refs)
        if orphans:
            out.append(M("knobs.pack_orphan_keys", lang=lang,
                         count=len(orphans), keys=", ".join(orphans[:8])))
    return out


def pack_sync_problems(loader=None, discovery=None, *, tables=None):
    """Verify installed language packs agree on key sets, percent formatting, and placeholders."""
    if tables is None:
        tables, err = _load_served_tables(loader, discovery)
        if err is not None:
            return err
    if not tables:
        return []
    if not any(tables.values()):
        return [M("knobs.pack_sync_empty", pack_dir=i18n.pack_dir())]
    base_lang = knobs.get("REFLECT_BASE_LANG")
    ref_lang = sorted(tables)[0]
    ref = tables[ref_lang]
    out = []
    for lang in sorted(tables):
        out += [M("knobs.pack_empty_value", lang=lang, key=c)
                for c, v in sorted(tables[lang].items())
                if isinstance(v, str) and not v.strip()]
        out += [M("knobs.pack_brace_template", lang=lang, key=c, text=v[:60])
                for c, v in sorted(tables[lang].items())
                if isinstance(v, str) and _BRACE_RE.search(v)]
        if lang != ref_lang:
            out += _diff_packs(lang, ref_lang, ref, tables[lang])
        if lang != base_lang and base_lang in tables and tables[lang] == tables[base_lang]:
            out.append(M("knobs.pack_untranslated", lang=lang))
    return out


def _diff_packs(lang, ref_lang, ref, other):
    out = []
    only_ref, only_other = sorted(set(ref) - set(other)), sorted(set(other) - set(ref))
    if only_ref:
        out.append(M("knobs.pack_missing_keys", lang=lang, reference=ref_lang,
                     keys=", ".join(only_ref[:8]), count=len(only_ref)))
    if only_other:
        out.append(M("knobs.pack_extra_keys", lang=lang, reference=ref_lang,
                     keys=", ".join(only_other[:8])))
    for code in sorted(set(ref) & set(other)):
        a = sorted(_PLACEHOLDER_RE.findall(ref[code]))
        b = sorted(_PLACEHOLDER_RE.findall(other[code]))
        if a != b:
            out.append(M("knobs.pack_placeholder_mismatch", lang=lang, key=code,
                         reference_lang=ref_lang, expected_params=", ".join(a) or "-",
                         actual_params=", ".join(b) or "-"))
    return out


def run(argv=None):
    _ = argv
    configured = knobs.is_set(KNOB)
    if configured:
        root_name = knobs.get(KNOB)
        paths = knobs.py_sources(knobs.repo_path(KNOB))
        if not paths:
            return fatal(M("i18n_cover.scan_empty_dir", root=root_name))
    else:
        roots = list(DEFAULT_ROOTS)
        paths = _default_source_paths()
        if not paths:
            return fatal(M("i18n_cover.scan_empty_dir", root=", ".join(roots)))
    probs, codes, refs = _audit_paths(paths)
    if not configured:
        tables, load_err = _load_served_tables()
        if load_err is not None:
            probs += load_err
        else:
            probs += pack_sync_problems(tables=tables)
            probs += pack_coverage_problems(codes, tables=tables)
            probs += pack_orphan_problems(refs, tables=tables)
    return finish(M("i18n_cover.title"), probs, M("i18n_cover.ok", files=len(paths)))


def _params_for(template):
    return {m.group(1): (3 if m.group(2) in "dixXfFeEgG" else "v")
            for m in _PH.finditer(template)}


def _null_output_has_no_cjk():
    try:
        table = i18n.load_pack(knobs.get("REFLECT_BASE_LANG"))
    except Exception:                                    # noqa: BLE001
        return False
    if not table:
        return False
    with i18n.bind(i18n.NULL):
        return all(not han(str(M(c, **_params_for(table[c])))) for c in sorted(table))


def _packs_match_their_language():
    checked = 0
    for lang in sorted(i18n.installed_langs()):
        if lang == "zh":
            continue
        try:
            table = i18n.load_pack(lang)
        except Exception:                                # noqa: BLE001
            continue
        if not table:
            continue
        with i18n.bind(i18n.Catalog.load(lang, {lang: table})):
            if any(han(str(M(c, **_params_for(table[c])))) for c in sorted(table)):
                return False
        checked += 1
    return checked >= 1


def _real_packs_in_sync_ok():
    if not i18n.installed_langs():
        return True
    import tempfile  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "knobs.json"), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_LANGS": ""}\n')
        with patch.dict(os.environ, {knobs.ENV_ROOT: d}):
            return (pack_sync_problems() == []
                    and pack_coverage_problems() == []
                    and pack_orphan_problems() == [])


def _missing_served_all_reported_ok():
    import tempfile  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "knobs.json"), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_LANGS": ["en", "fr", "es"]}\n')
        with (patch.dict(os.environ, {knobs.ENV_ROOT: d}),
              patch.object(i18n, "installed_langs", return_value=("en",))):
            tables, errs = _load_served_tables()
        return (tables is None
                and errs is not None
                and [(e.code, e.params.get("lang")) for e in errs]
                == [("knobs.pack_missing_served", "es"), ("knobs.pack_missing_served", "fr")])


def _cases():
    s = "".join(chr(CJK_LO + i) for i in range(4))
    pinned_fn = 'def r(w):\n    """PINNED: %s pinned, exact."""\n    return "%s"\n' % (s * 3, s[:2])
    good = '"""doc %s"""\nfrom i18n import M\ndef f(x):\n    return M("replay.no_steps", key=x)\n' % s
    bare = 'def f(x):\n    return "%s"  # %s\n' % (s, s)
    fix_lbl = 'def _cases():\n    return [("ok.lbl%s", lambda: True)]\n' % s
    comp = 'from i18n import M\ndef f(x):\n    return M("a" if x else "b")\n'
    return [
        ("i18n_cover.good_fixture", lambda: problems([("good.py", good)]) == []),
        ("★ i18n_cover.bare_text",
         lambda: [x.code for x in problems([("bare.py", bare)])]
         == ["i18n_cover.bare_text"]),
        ("★ i18n_cover.parse_error",
         lambda: [x.code for x in problems([("bad.py", "def (")])]
         == ["i18n_cover.parse_error"]),
        ("i18n_cover.pinned_by_declaration", lambda: problems([("r.py", pinned_fn)]) == []),
        ("i18n_cover.fixture_label_cjk_is_allowed",
         lambda: problems([("t.py", fix_lbl)]) == []),
        ("★ i18n_cover.computed_code_is_rejected",
         lambda: [p.code for p in problems([("c.py", comp)])] == ["i18n_cover.code_not_literal"]),
        ("★ i18n_cover.null_pack_output_has_no_cjk", lambda: _null_output_has_no_cjk()),
        ("★ i18n_cover.packs_match_their_language", lambda: _packs_match_their_language()),
        ("★ i18n_cover.empty_scan", lambda: problems([]) != []),
        ("knobs.real_packs_in_sync", _real_packs_in_sync_ok),
        ("★ knobs.pack_missing_keys",
         lambda: [p.code for p in pack_sync_problems(
             discovery=lambda: ("zh", "en"),
             loader=lambda l: {"zh": {"a": "x"}, "en": {"a": "x", "b": "y"}}[l])]
         == ["knobs.pack_missing_keys"]),
        ("★ knobs.pack_placeholder_mismatch",
         lambda: [p.code for p in pack_sync_problems(
             discovery=lambda: ("zh", "en"),
             loader=lambda l: {"zh": {"a": "x %(k)s"}, "en": {"a": "x %(j)s"}}[l])]
         == ["knobs.pack_placeholder_mismatch"]),
        ("★ knobs.pack_missing_code",
         lambda: [p.code for p in pack_coverage_problems(
             codes={"a.b", "c.d"}, discovery=lambda: ("zh", "en"),
             loader=lambda l: ({"a.b": "x", "c.d": "y"} if l == "en" else {"a.b": "x"}))]
         == ["knobs.pack_missing_code"]),
        ("★ knobs.pack_empty_value",
         lambda: [p.code for p in pack_sync_problems(
             discovery=lambda: ("zh", "en"),
             loader=lambda l: {"zh": {"a": ""}, "en": {"a": "x"}}[l])]
         == ["knobs.pack_empty_value"]),
        ("★ i18n_cover.var_code_and_dotted_cjk_rejected",
         lambda: [p.code for p in _non_literal_code_problems("a.py", ast.parse("M(var)"))] == ["i18n_cover.code_not_literal"]
         and [p.code for p in _bare_text_problems(
             "a.py", ast.parse('X = "a.b %s"\n' % s), 'X = "a.b %s"\n' % s)] == ["i18n_cover.bare_text"]),
        ("★ knobs.pack_untranslated_rejected",
         lambda: [p.code for p in pack_sync_problems(
             discovery=lambda: ("de", "en"),
             loader=lambda _l: {"a": "english only"})] == ["knobs.pack_untranslated"]),
        ("★ knobs.pack_orphan_keys_rejected",
         lambda: [p.code for p in pack_orphan_problems(
             refs={"a.b"}, discovery=lambda: ("en",),
             loader=lambda _l: {"a.b": "used", "c.orphan": "unused"})]
         == ["knobs.pack_orphan_keys"]),
        ("★ knobs.pack_missing_served_all_reported", _missing_served_all_reported_ok),
    ]


if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:], M("gate.title.i18n_cover"), _cases, run))
