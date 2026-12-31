#!/usr/bin/env python3
"""Zero-language message core (`M(code, **params)`), machine-line protocol (`ROWS`), and CLI runtime."""
from __future__ import annotations

import contextvars
import json
import os
import re
import sys
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple, NoReturn

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import knobs  # noqa: E402

BUILTIN_PACKS = "zreflect/lang"
CJK_LO, CJK_HI = 0x4E00, 0x9FFF
_MAX_VALUE = 40


class Row(NamedTuple):
    """Machine-line grammar and emit frame."""
    kind: str
    grammar: str
    frame: str


ROWS = (
    Row("off", r"^OFF:", "OFF: %s"),
    Row("fatal", r"^FATAL:", "FATAL: %s"),
    Row("skip", r"^SKIP:", "SKIP: %s"),
    Row("down", r"^DOWN: ", "DOWN: %s"),
    Row("pass", r"^PASS \| ", "PASS | %s"),
    Row("fail", r"^fail \| ", "fail | %s"),
    Row("machine_summary",
        r"^=== [0-9]+ PASS / [0-9]+ FAIL ===$", "=== %d PASS / %d FAIL ==="),
)
_KIND = {r.kind for r in ROWS}
_BY_KIND = {r.kind: r for r in ROWS}
_EMITTABLE = _KIND - {"machine_summary"}


def is_summary(line):
    """Return True if `line` is the exact `=== N PASS / M FAIL ===` summary."""
    return re.match(_BY_KIND["machine_summary"].grammar, line) is not None


def _kind_of(line):
    for r in ROWS:
        if re.match(r.grammar, line):
            return r.kind
    return None


def scan(text, keepends=False):
    """Return `((lineno, kind, line), ...)` for all machine lines in `text`."""
    out = []
    for i, part in enumerate((text or "").splitlines(keepends=True), 1):
        raw = part.rstrip("\r\n")
        kind = _kind_of(raw)
        if kind:
            out.append((i, kind, part if keepends else raw))
    return tuple(out)


def emit(kind, body=""):
    """Emit a single machine line of `kind`, flattening CR/LF in `body`."""
    if kind not in _EMITTABLE:
        raise KeyError("machine.emit_undeclared_kind(kind=%r)" % (kind,))
    flat = str(body).replace("\r", " ").replace("\n", " ")
    return _BY_KIND[kind].frame % (flat,)


def emit_summary(passed, failed):
    """Format the integer `=== N PASS / M FAIL ===` summary line."""
    if not isinstance(passed, int) or not isinstance(failed, int):
        raise TypeError("machine.emit_summary_needs_ints")
    return "=== %d PASS / %d FAIL ===" % (passed, failed)


def han(text):
    """Return True if `text` contains any CJK Unified Ideograph."""
    return any(CJK_LO <= ord(c) <= CJK_HI for c in (text or ""))


class MissingPack(Exception):
    """Raised when a requested language pack is missing, corrupt, or invalid."""

    def __init__(self, code, **params):
        table = params.pop("_table", None)
        self.code = code
        self.params = params
        super().__init__(_render(code, params, table))


class PacksUnreadable(RuntimeError):
    """Raised when `pack_dir()` cannot be read due to OS/permission errors."""


def _fmt_value(v):
    s = repr(v)
    if len(s) > _MAX_VALUE:
        s = s[:_MAX_VALUE - 1] + "..." + s[-1] if s[-1] in "\"'" else s[:_MAX_VALUE] + "..."
    return s


def _render(code, params, table):
    if table is not None and code in table:
        return table[code] % params
    if not params:
        return str(code)
    inner = ", ".join("%s=%s" % (k, _fmt_value(params[k])) for k in sorted(params))
    return "%s(%s)" % (code, inner)


class _FmtProbe(dict):
    def __missing__(self, key):
        return 1


def _validate(table, lang):
    if not isinstance(table, dict) or not table:
        raise MissingPack("i18n.pack_empty", lang=lang)
    probe = _FmtProbe()
    for code, value in table.items():
        if not isinstance(value, str):
            raise MissingPack("i18n.value_not_string", lang=lang, key=code)
        try:
            value % probe
        except (TypeError, ValueError, KeyError) as exc:
            raise MissingPack("i18n.value_not_string", lang=lang, key=code) from exc


def pack_dir() -> str:
    """Resolve language-pack base dir (`REFLECT_I18N` or bundled `zreflect/lang`)."""
    return knobs.repo_path("REFLECT_I18N") or os.path.join(knobs.tool_repo(), BUILTIN_PACKS)


def _load_json_dict(filepath, code, **params):
    part, err = knobs.load_json_dict(filepath)
    if err is not None or part is None:
        raise MissingPack(code, error=err, **params)
    return part


def load_pack(lang):
    """Load merged `{code: template}` for `lang` from `<lang>.json` (or `<lang>/*.json`)."""
    base = pack_dir()
    table = {}
    shard_dir = os.path.join(base, lang)
    if os.path.isdir(shard_dir):
        for n in sorted(os.listdir(shard_dir)):
            if n.endswith(".json"):
                table.update(_load_json_dict(
                    os.path.join(shard_dir, n), "i18n.shard_unreadable",
                    lang=lang, path=os.path.join(shard_dir, n)))
    single = os.path.join(base, "%s.json" % lang)
    if os.path.exists(single):
        table.update(_load_json_dict(single, "i18n.single_unreadable", lang=lang, path=single))
    return table


def _looks_like_pack(path):
    data, err = knobs.load_json_dict(path)
    if err is not None or not data:
        return False
    dotted = sum(1 for k in data if isinstance(k, str) and "." in k)
    return dotted >= max(1, len(data) // 2)


def installed_langs() -> tuple[str, ...]:
    """Discover installed language pack codes under `pack_dir()` (sorted, deduplicated)."""
    base = pack_dir()
    out: set[str] = set()
    try:
        for n in sorted(os.listdir(base)):
            p = os.path.join(base, n)
            if os.path.isdir(p) and any(
                    x.endswith(".json") and _looks_like_pack(os.path.join(p, x))
                    for x in os.listdir(p)):
                out.add(n)
            elif n.endswith(".json") and _looks_like_pack(p):
                out.add(n[:-len(".json")])
    except OSError as e:
        raise PacksUnreadable(str(e)) from e
    return tuple(sorted(out))


def a_pack_lang():
    """Return first installed pack name for self-evidence, or `None`."""
    langs = installed_langs()
    return langs[0] if langs else None


class Catalog:
    """Loaded language pack (or null pack when `lang=None`)."""

    def __init__(self, lang: str | None, table: dict[str, str] | None):
        self.lang = lang
        self.table = table

    @classmethod
    def null(cls):
        return cls(None, None)

    @classmethod
    def load(cls, lang, tables=None):
        if lang is None:
            return cls.null()
        if tables is not None:
            table = tables.get(lang)
            if table is None:
                raise MissingPack("i18n.injected_lang_absent", lang=lang)
        else:
            table = load_pack(lang)
            if not table:
                base = pack_dir()
                raise MissingPack("i18n.pack_absent", lang=lang,
                                  single=os.path.join(base, "%s.json" % lang),
                                  directory=os.path.join(base, lang))
        _validate(table, lang)
        return cls(lang, dict(table))

    def render(self, code, params):
        return _render(code, params, self.table)

    def msg(self, code, **params):
        return Message(code, params, self)


class Message(str):
    """Rendered string carrying `.code` and `.params`."""

    code: str
    params: dict[str, Any]
    __slots__ = ("code", "params")

    def __new__(cls, code, params, catalog):
        return super().__new__(cls, catalog.render(code, params))

    def __init__(self, code, params, catalog):
        self.code = code
        self.params = params


NULL = object()
_PROCESS_CAT = Catalog.null()
_SCOPED_CAT: contextvars.ContextVar[Catalog | None] = contextvars.ContextVar("einfacht_catalog", default=None)


def current():
    """Return the active Catalog (thread/context-scoped `bind()` over process `activate()`)."""
    return _SCOPED_CAT.get() or _PROCESS_CAT


def _resolve_lang(lang):
    if lang is NULL:
        return None
    if lang is not None:
        return lang
    return (knobs.raw("REFLECT_LANG") or "").strip() or None


class _Bound:
    def __init__(self, catalog):
        self.catalog = catalog
        self.token = None

    def __enter__(self):
        self.token = _SCOPED_CAT.set(self.catalog)
        return self.catalog

    def __exit__(self, *exc):
        if self.token is not None:
            _SCOPED_CAT.reset(self.token)
            self.token = None
        return False


def bind(catalog):
    """Scoped context manager temporarily switching the active Catalog (isolated per thread)."""
    if isinstance(catalog, Catalog):
        return _Bound(catalog)
    return _Bound(Catalog.load(_resolve_lang(catalog)))


def activate(lang=None, tables=None):
    """Activate process-wide Catalog from `lang` (or `REFLECT_LANG`)."""
    global _PROCESS_CAT
    cat = Catalog.load(_resolve_lang(lang), tables)
    _PROCESS_CAT = cat
    return cat.lang


def M(code, **params):
    """Render `code` with `params` against the active Catalog."""
    return current().msg(code, **params)


def format_issue(issue: Any) -> Any:
    """Render a Rank-0 `KnobIssue` (carrying `.code` and dict `.params`) via the active Catalog."""
    if isinstance(issue, Message):
        return issue
    params = getattr(issue, "params", None)
    if hasattr(issue, "code") and isinstance(params, dict):
        return current().msg(issue.code, **params)
    return issue


def off(notice: Any) -> int:
    """Emit `OFF:` marker on stdout and return rc=0."""
    print(emit("off", notice))
    return 0


def fatal(msg: Any) -> int:
    """Emit `FATAL:` marker on stderr and return rc=2."""
    print(emit("fatal", msg), file=sys.stderr)
    return 2


def fatal_exit(msg: Any) -> NoReturn:
    """Abort with `FATAL:` SystemExit(2)."""
    raise SystemExit(fatal(msg))


def guard_nonempty(name: Any, seq: Iterable[Any], what: Any = None) -> int | None:
    """Empty input prints FATAL to stderr and returns rc=2; non-empty returns None."""
    if list(seq):
        return None
    label = what if what is not None else M("gate.default_input_label")
    return fatal(M("gate.require_nonempty", name=name, what=str(label)))


def finish(name: Any, problems: Iterable[Any], ok: Any) -> int:
    """Report problems to stderr (`rc=1`) or `ok` to stdout (`rc=0`)."""
    items = list(problems)
    if items:
        print(M("gate.problems_header", name=name, count=len(items)), file=sys.stderr)
        for p in items:
            print(f"  · {p}", file=sys.stderr)
        return 1
    print(ok)
    return 0


def load_spec(path: str) -> tuple[dict[str, Any] | None, Message | None]:
    """Load JSON spec object at `path`; return `(data, Message_or_None)`."""
    data, err = knobs.load_json_dict(path)
    if err is not None:
        return None, M("gate.spec_unreadable", path=path, error=err)
    return data, None


def _resolve_gate_spec_name(argv: list[str] | tuple[str, ...], knob_name: str) -> tuple[str, bool]:
    """Resolve `(spec_name, explicit)` with `--spec` > `knobs.raw` > `REGISTRY` default."""
    dflt = knobs.default(knob_name)
    spec_arg, arg_explicit = knobs.resolve_spec(argv, dflt)
    if arg_explicit:
        return spec_arg, True
    raw_val = knobs.raw(knob_name)
    if raw_val is not None:
        s = raw_val.strip()
        return (s, True) if s else ("", False)
    return dflt, False


def load_gate_spec(
    argv: list[str] | tuple[str, ...],
    knob_name: str,
    *,
    off_msg: Callable[[str], Any],
    missing_msg: Callable[[str], Any],
    broken_msg: Callable[[str, Message], Any] | None = None,
) -> tuple[dict[str, Any] | None, str, int | None]:
    """Shared spec-gate bootstrap: resolve `--spec` > knob > registry default."""
    spec_name, explicit = _resolve_gate_spec_name(argv, knob_name)
    if not spec_name:
        if explicit:
            return None, "", fatal(missing_msg(""))
        return None, "", off(off_msg(""))
    path = knobs.resolve_path(spec_name)
    if os.path.isdir(path):
        return None, spec_name, fatal(missing_msg(spec_name))
    if not os.path.isfile(path):
        rc = fatal(missing_msg(spec_name)) if explicit else off(off_msg(spec_name))
        return None, spec_name, rc
    spec, err = load_spec(path)
    if err is not None:
        msg = broken_msg(spec_name, err) if broken_msg is not None else err
        return None, spec_name, fatal(msg)
    return spec, spec_name, None


def run_spec_gate(
    argv: list[str] | tuple[str, ...],
    knob_name: str,
    *,
    off_msg: Callable[[str], Any],
    missing_msg: Callable[[str], Any],
    title: Any,
    judge: Callable[[dict[str, Any]], tuple[Iterable[Any], Iterable[Any]]],
    ok_msg: Callable[[dict[str, Any]], Any],
    check_shape: Callable[[dict[str, Any], str], int | None] | None = None,
) -> int:
    """Run a standard spec gate end-to-end (load -> shape -> judge -> emit skips -> finish)."""
    spec, spec_name, rc = load_gate_spec(
        argv, knob_name, off_msg=off_msg, missing_msg=missing_msg,
    )
    if rc is not None or spec is None:
        return 2 if rc is None else rc
    if check_shape is not None:
        shape_rc = check_shape(spec, spec_name)
        if shape_rc is not None:
            return shape_rc
    problems, skips = judge(spec)
    return finish(title, list(problems) + list(skips), ok_msg(spec))


def _run_selftest_case(label: Any, fn: Callable[[], Any]) -> int:
    try:
        passed, failure = bool(fn()), None
    except SystemExit as e:
        passed, failure = False, M("gate.case_unexpected_systemexit", label=label, error=e)
    except Exception as e:                           # noqa: BLE001
        passed, failure = False, M("gate.case_raised", label=label, error=e)
    if failure is not None:
        print(emit("fail", failure))
        return 1
    print(emit("pass" if passed else "fail", label))
    return 0 if passed else 1


def selftest(name: Any, cases: list[tuple[Any, Callable[[], Any]]] | tuple[tuple[Any, Callable[[], Any]], ...]) -> int:
    """Execute `(label, callable)` cases and print summary."""
    if not cases:
        fatal_exit(M("gate.selftest_empty_cases", name=name))
    bad = sum(_run_selftest_case(label, fn) for label, fn in cases)
    print(emit_summary(len(cases) - bad, bad))
    return 1 if bad else 0


def _force_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                continue


def activate_or_fatal() -> int:
    """Configure UTF-8 stdio, activate language pack, and validate `knobs.json` (rc=0 ok, rc=2 FATAL)."""
    _force_utf8_streams()
    try:
        activate()
    except Exception as e:                               # noqa: BLE001
        print(emit("fatal", M("gate.pack_assembly_failed", error=e)), file=sys.stderr)
        return 2
    cfg_probs = knobs.config_problems()
    if cfg_probs:
        for p in cfg_probs:
            print(emit("fatal", format_issue(p)), file=sys.stderr)
        return 2
    return 0


def main_selftest_or(
    args: list[str],
    name: Any,
    cases: Any,
    run: Callable[[list[str]], int],
) -> int:
    """Standard gate entrypoint: activate language pack, dispatch `--selftest` or `run(args)`."""
    rc = activate_or_fatal()
    if rc:
        return rc
    if "--selftest" in args:
        return selftest(name, cases() if callable(cases) else cases)
    return run([a for a in args if a != "--selftest"])


def _raises(fn):
    try:
        fn()
    except (MissingPack, KeyError, TypeError, AttributeError):
        return True
    return False


def _broken_pack_case():
    import tempfile  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "xx.json"), "w", encoding="utf-8") as fh:
            fh.write("{ not json")
        with open(os.path.join(d, "knobs.json"), "w", encoding="utf-8") as fh:
            json.dump({"REFLECT_I18N": d}, fh)
        prev_env = os.environ.get(knobs.ENV_ROOT)
        os.environ[knobs.ENV_ROOT] = d
        try:
            return _raises(lambda: load_pack("xx"))
        finally:
            if prev_env is None:
                os.environ.pop(knobs.ENV_ROOT, None)
            else:
                os.environ[knobs.ENV_ROOT] = prev_env


def _runtime_helpers_case():
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    langs = installed_langs()
    if not (isinstance(langs, tuple) and list(langs) == sorted(set(langs))):
        return False
    err_buf, out_buf = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err_buf), contextlib.redirect_stdout(out_buf):
        empty_rc = guard_nonempty("x", [])
        fatal_rc = fatal("boom")
        off_rc = off("disabled")
        ok_rc = finish("t", [], "all-ok")
        bad_rc = finish("t", ["p1"], "all-ok")
    if not (empty_rc == 2 and guard_nonempty("x", [1]) is None
            and fatal_rc == 2 and "FATAL: boom" in err_buf.getvalue()
            and off_rc == 0 and "OFF: disabled" in out_buf.getvalue()
            and ok_rc == 0 and "all-ok" in out_buf.getvalue()
            and bad_rc == 1 and "p1" in err_buf.getvalue()):
        return False
    prev_env = os.environ.get(knobs.ENV_ROOT)
    prev_lang = os.environ.pop("REFLECT_LANG", None)
    try:
        with tempfile.TemporaryDirectory() as d:
            os.environ[knobs.ENV_ROOT] = d
            with contextlib.redirect_stderr(io.StringIO()):
                clean_rc = activate_or_fatal()
            with open(os.path.join(d, "knobs.json"), "w", encoding="utf-8") as fh:
                fh.write("{broken")
            bad_buf = io.StringIO()
            with contextlib.redirect_stderr(bad_buf):
                corrupt_rc = activate_or_fatal()
            spec_p = os.path.join(d, "s.json")
            with open(spec_p, "w", encoding="utf-8") as fh:
                fh.write('{"a": 1}\n')
            good_spec = load_spec(spec_p)
            bad_spec = load_spec(os.path.join(d, "knobs.json"))
    finally:
        if prev_env is None:
            os.environ.pop(knobs.ENV_ROOT, None)
        else:
            os.environ[knobs.ENV_ROOT] = prev_env
        if prev_lang is not None:
            os.environ["REFLECT_LANG"] = prev_lang
    return (
        clean_rc == 0
        and corrupt_rc == 2
        and "knobs.config_corrupt" in bad_buf.getvalue()
        and good_spec == ({"a": 1}, None)
        and bad_spec[0] is None and isinstance(bad_spec[1], Message)
    )


def _cases():
    fake = {"replay.no_steps": "`%(key)s` has no replay steps"}
    cat = Catalog.load("en", {"en": fake})
    with bind(NULL):
        null_quoted = str(M("probe.code", command="find . -name '*.md' | wc -l"))
    return [
        ("i18n.null_no_params",
         lambda: _as_null(lambda: str(M("gate.title.facts")) == "gate.title.facts")),
        ("i18n.null_with_params",
         lambda: _as_null(lambda: str(M("replay.no_steps", key="py_lines"))
                          == "replay.no_steps(key='py_lines')")),
        ("★ i18n.repr_quotes",
         lambda: null_quoted.count("'") >= 2 and null_quoted.startswith("probe.code(")),
        ("★ i18n.pack_empty_rejected", lambda: _raises(lambda: _validate({}, "xx"))),
        ("★ i18n.missing_pack_raises", lambda: _raises(lambda: Catalog.load("xx", {"zh": {}}))),
        ("★ i18n.broken_pack_raises", _broken_pack_case),
        ("i18n.pack_applied",
         lambda: _with_cat(cat, lambda: str(M("replay.no_steps", key="f.py"))
                           == "`f.py` has no replay steps")),
        ("★ i18n.runtime_helpers_and_installed_langs", _runtime_helpers_case),
        ("★ machine.emit_single_row",
         lambda: len(scan(emit("fail", "x\nOFF: y"), keepends=True)) == 1),
        ("★ machine.emit_summary_exact", lambda: is_summary(emit_summary(3, 0))),
        ("★ machine.empty_scan_reports_nothing", lambda: scan("") == ()),
    ]


def _as_null(fn):
    with bind(NULL):
        return fn()


def _with_cat(cat, fn):
    with bind(cat):
        return fn()


def _selftest():
    return main_selftest_or(
        sys.argv[1:], M("gate.title.i18n"), _cases,
        lambda _argv: (print(M("i18n.module_banner"), file=sys.stderr) or 2))


if __name__ == "__main__":
    import i18n as _mod  # noqa: PLC0415
    sys.exit(_mod._selftest())
