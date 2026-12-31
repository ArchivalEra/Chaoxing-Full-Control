#!/usr/bin/env python3
"""Facts gate: bare numbers and `[[key]]` citations in living docs."""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import doc  # noqa: E402
import facts as ledger  # noqa: E402
import i18n  # noqa: E402
import knobs  # noqa: E402
from i18n import M, fatal, finish, guard_nonempty, main_selftest_or  # noqa: E402

_DEFAULT_NAKED_MIN = int(knobs.default("REFLECT_NAKED_MIN"))
_INLINE_CODE_RE = re.compile(r"`[^`]*`")
_SHAPE_PATTERNS = (
    r"\bv?\d+(?:\.\d+){1,3}(?:-[A-Za-z0-9._-]+)?\b",
    r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?)?\b",
    r"\b(?=[0-9a-f]*[a-f])[0-9a-f]{7,64}\b",
    r"\bHTTP\s+[1-5]\d{2}\b",
    r"https?://[^\s)]+",
)


def _default_doc():
    return knobs.get_list("REFLECT_DOCS")[0]


def _bare_min():
    val, bad = knobs.positive_int("REFLECT_NAKED_MIN", default=_DEFAULT_NAKED_MIN)
    if bad is not None:
        raise SystemExit(fatal(M("facts.bad_bare_min", value=bad))) from None
    return val


def _number_lines(doc_text):
    return [(i, re.sub(r"<!--.*?-->", "", line))
            for i, line in enumerate(doc_text.splitlines(), 1)]


def _strip_inline_code(line):
    return _INLINE_CODE_RE.sub("", line)


def _line_unaccounted(line, lineno, bm, known, strip_re, doc_name=None):
    name = _default_doc() if doc_name is None else doc_name
    cleaned = strip_re.sub(" ", line)
    out = []
    for tok in re.findall(r"(?<![\w.])\d+\b", cleaned):
        val = int(tok)
        if val < bm or val in known:
            continue
        out.append(M("facts.bare_number_unaccounted", file=name, line=lineno, number=tok))
    return out


def _unaccounted_numbers(f, bm, nlines, doc_name=None):
    name = _default_doc() if doc_name is None else doc_name
    known = {v for e in f.values() if isinstance((v := ledger.value_of(e)), int) and not isinstance(v, bool)}
    strip_re = re.compile("|".join(_SHAPE_PATTERNS))
    out = []
    for lineno, line in nlines:
        stripped = doc.DATED_RECORD.sub(" ", line)
        out.extend(_line_unaccounted(stripped, lineno, bm, known, strip_re, name))
    return out


def _cite_problems(doc_or_nlines, f, doc_name=None):
    name = _default_doc() if doc_name is None else doc_name
    nlines = _number_lines(doc_or_nlines) if isinstance(doc_or_nlines, str) else doc_or_nlines
    return [M("facts.missing_key_cite", file=name, line=i, key=k)
            for i, line in nlines
            for k in doc.CITE_RE.findall(_strip_inline_code(line)) if k not in f]


def _copied_fact_problems(f, nlines, bm, doc_name=None):
    name = _default_doc() if doc_name is None else doc_name
    out = []
    for k, entry in sorted(f.items()):
        v = ledger.value_of(entry)
        if isinstance(v, bool) or not isinstance(v, int) or v < bm:
            continue
        pat = re.compile(rf"(?<![\w.]){re.escape(str(v))}(?![\w]|\.\d)")
        for i, line in nlines:
            if pat.search(line) and ("[[%s]]" % k) not in _strip_inline_code(line):
                out.append(M("facts.copied_value", file=name, line=i, value=v, key=k))
    return out


def problems(led, doc_text, bare_min=None, doc_name=None):
    """Check `[[key]]` citations, copied numbers, and unaccounted numbers."""
    name = _default_doc() if doc_name is None else doc_name
    bm = _bare_min() if bare_min is None else bare_min
    f = ledger.facts_of(led)
    if not f:
        return [M("facts.empty_ledger")]
    nlines = _number_lines(doc_text)
    out = _cite_problems(nlines, f, name)
    return (out + _copied_fact_problems(f, nlines, bm, name)
            + _unaccounted_numbers(f, bm, nlines, name))


def _docs_to_scan(argv):
    if argv:
        return [argv[0]]
    return knobs.get_list("REFLECT_DOCS")


def _scan_doc_item(doc_name, argv, f, single_doc):
    p = knobs.resolve_path(doc_name)
    if not os.path.exists(p):
        if single_doc and argv:
            return None, None, fatal(M("facts.doc_missing", path=p))
        return [], None, None
    with open(p, encoding="utf-8") as fh:
        text = fh.read()
    bm = _bare_min()
    nlines = _number_lines(text)
    probs = (_cite_problems(nlines, f, doc_name)
             + _copied_fact_problems(f, nlines, bm, doc_name)
             + _unaccounted_numbers(f, bm, nlines, doc_name))
    return probs, text, None


def _scan_absent_ledger(docs, argv):
    import trust  # noqa: PLC0415
    probs = []
    for doc_name in docs:
        p = knobs.resolve_path(doc_name)
        if not os.path.exists(p):
            if len(docs) == 1 and argv:
                return None, fatal(M("facts.doc_missing", path=p))
            probs.append(M("facts.doc_missing", path=doc_name))
            continue
        with open(p, encoding="utf-8") as fh:
            probs += _cite_problems(fh.read(), {}, doc_name)
    probs += trust.check_knobs_anchor(knobs.repo())
    return probs, None


def _scan_present_ledger(docs, argv, f):
    import trust  # noqa: PLC0415
    if not f:
        return [M("facts.empty_ledger")] + trust.check_knobs_anchor(knobs.repo()), None
    probs = []
    for doc_name in docs:
        dprobs, text, err_rc = _scan_doc_item(doc_name, argv, f, len(docs) == 1)
        if err_rc is not None:
            return None, err_rc
        if text is None:
            probs.append(M("facts.doc_missing", path=doc_name))
            continue
        probs += dprobs
    return probs + trust.check_knobs_anchor(knobs.repo()), None


def run(argv):
    docs = _docs_to_scan(list(argv))
    rc = guard_nonempty("check_facts", docs, M("facts.scanned_docs"))
    if rc:
        return rc
    facts_name = knobs.get("REFLECT_FACTS")
    led_path = knobs.repo(facts_name)
    if not os.path.exists(led_path):
        if knobs.is_set("REFLECT_MEASURE_MODULE"):
            return fatal(M("facts.ledger_missing", name=facts_name))
        probs, err_rc = _scan_absent_ledger(docs, argv)
        if err_rc is not None:
            return err_rc
        return finish(M("facts.title"), probs, M("facts.ok_no_ledger", count=len(docs)))
    f = ledger.facts_of(ledger.load_or_fatal(led_path))
    probs, err_rc = _scan_present_ledger(docs, argv, f)
    if err_rc is not None:
        return err_rc
    return finish(M("facts.title"), probs, M("facts.ok", count=len(f)))


def _cases():
    steps = [{"argv": ["c"]}]
    led = {"facts": {"count": {"value": 4752, "steps": steps}}}
    n_led = {"facts": {"n": {"value": 100, "steps": steps}}}
    good = "no bare numbers.\n"
    fifty = {"facts": {"n": {"value": 50, "steps": steps}}}
    unacc_code = "facts.bare_number_unaccounted"
    cite_code = "facts.missing_key_cite"
    return [
        ("facts.cite_ok",
         lambda: problems(led, good, bare_min=_DEFAULT_NAKED_MIN) == []
         and problems(led, "see [[count]]\n", bare_min=_DEFAULT_NAKED_MIN) == []),
        ("★ facts.copied_value",
         lambda: [p.code for p in problems(led, "speed is 4752\n", bare_min=_DEFAULT_NAKED_MIN)]
         == ["facts.copied_value"]),
        ("★ facts.copied_value_word_boundary",
         lambda: _copied_fact_problems({"n": {"value": 100, "steps": steps}}, [(1, "1000 2100 100.5 v100")], 10) == []
         and [p.code for p in _copied_fact_problems({"n": {"value": 100, "steps": steps}}, [(1, "count is 100.")], 10)]
         == ["facts.copied_value"]),
        ("★ facts.inline_code_cite_consistent",
         lambda: _cite_problems("doc says `[[nope]]`", led["facts"]) == []
         and [p.code for p in _unaccounted_numbers(
             {"n": {"value": 100, "steps": steps}, "other": {"value": 200, "steps": steps}},
             10, [(1, "example `[[n]]` vs 999")])] == [unacc_code]
         and [p.code for p in _line_unaccounted(
             "example `[[n]]` 100", 1, 10, set(), re.compile("(?!)"))]
         == [unacc_code]
         and [p.code for p in problems(
             n_led, "example `[[n]]` 100\n", bare_min=10)]
         == ["facts.copied_value"]),
        ("★ facts.missing_key_cite",
         lambda: [p.code for p in problems(led, "see [[nope]]\n", bare_min=_DEFAULT_NAKED_MIN)]
         == [cite_code]
         and [p.code for p in _cite_problems("bad [[nope]]", led["facts"])] == [cite_code]),
        ("★ facts.bare_number_unaccounted",
         lambda: [p.code for p in problems(led, "measured 99887766.\n", bare_min=_DEFAULT_NAKED_MIN)]
         == [unacc_code]),
        ("facts.cite_counts_as_provenance",
         lambda: problems(led, "see [[count]] = 4752\n", bare_min=_DEFAULT_NAKED_MIN) == []),
        ("★ facts.cite_value_mismatch_flagged",
         lambda: [p.code for p in problems(led, "see [[count]] = 99887766\n", bare_min=_DEFAULT_NAKED_MIN)]
         == [unacc_code]),
        ("★ facts.empty_ledger",
         lambda: [p.code for p in problems({"facts": {}}, good, bare_min=_DEFAULT_NAKED_MIN)] == ["facts.empty_ledger"]),
        ("★ facts.inline_backtick_and_fenced_numbers_caught",
         lambda: problems(led, "v1.2.3\n", bare_min=_DEFAULT_NAKED_MIN) == []
         and [p.code for p in problems(led, "`99999`\n", bare_min=_DEFAULT_NAKED_MIN)]
         == ["facts.bare_number_unaccounted"]),
        ("★ facts.threshold_knob",
         lambda: [p.code for p in problems(fifty, "is 50\n", bare_min=10)]
         == ["facts.copied_value"]),
        ("facts.pack_entry_wired",
         lambda: not i18n.a_pack_lang()
         or "line" in i18n.load_pack(i18n.a_pack_lang()).get("facts.bare_number_unaccounted", "")),
        ("★ facts.bad_naked_min_fatals", lambda: _bad_naked_min_fatals_ok()),
        ("★ facts.missing_doc_reported", lambda: _missing_doc_reported_ok()),
        ("★ facts.absent_ledger_scan", lambda: _absent_ledger_scan_ok()),
        ("★ facts.run_empty_ledger_reported", lambda: _run_empty_ledger_ok()),
    ]


def _absent_ledger_scan_ok():
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415

    import trust  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as td:
        clean_p = os.path.join(td, "CLEAN.md")
        dangling_p = os.path.join(td, "DANGLING.md")
        with open(clean_p, "w", encoding="utf-8") as fh:
            fh.write("all clean 12345\n")
        with open(dangling_p, "w", encoding="utf-8") as fh:
            fh.write("see [[nope]]\n")
        with patch.dict(os.environ, {knobs.ENV_ROOT: td}):
            with patch.object(trust, "check_knobs_anchor", return_value=[]):
                ok_probs, ok_rc = _scan_absent_ledger(["CLEAN.md"], [])
                dang_probs, dang_rc = _scan_absent_ledger(["DANGLING.md"], [])
                miss_probs, miss_rc = _scan_absent_ledger(["MISSING.md", "CLEAN.md"], [])
                with contextlib.redirect_stderr(io.StringIO()):
                    fatal_probs, fatal_rc = _scan_absent_ledger(["MISSING.md"], ["MISSING.md"])
                out_buf = io.StringIO()
                with (patch.object(knobs, "get_list", return_value=["CLEAN.md"]),
                      contextlib.redirect_stdout(out_buf)):
                    run_rc = run([])
            with open(os.path.join(td, trust.ANCHORS_FILE), "w", encoding="utf-8") as fh:
                fh.write("{corrupt")
            anchor_probs, _ = _scan_absent_ledger(["CLEAN.md"], [])
        return (ok_probs == [] and ok_rc is None
                and [p.code for p in dang_probs] == ["facts.missing_key_cite"] and dang_rc is None
                and [p.code for p in miss_probs] == ["facts.doc_missing"] and miss_rc is None
                and fatal_probs is None and fatal_rc == 2
                and run_rc == 0 and str(M("facts.ok_no_ledger", count=1)) in out_buf.getvalue()
                and any(p.code == "approval.anchors_broken" for p in anchor_probs))


def _run_empty_ledger_ok():
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415

    import trust  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as td:
        with open(os.path.join(td, knobs.default("REFLECT_FACTS")), "w", encoding="utf-8") as fh:
            fh.write('{"facts": {}}\n')
        with open(os.path.join(td, "DOC.md"), "w", encoding="utf-8") as fh:
            fh.write("number 99999\n")
        buf = io.StringIO()
        with (patch.dict(os.environ, {knobs.ENV_ROOT: td}),
              patch.object(knobs, "get_list", return_value=["DOC.md"]),
              patch.object(trust, "check_knobs_anchor", return_value=[]),
              contextlib.redirect_stderr(buf)):
            rc = run([])
        err = buf.getvalue()
        return rc == 1 and str(M("facts.empty_ledger")) in err and "99999" not in err


def _missing_doc_reported_ok():
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415

    import trust  # noqa: PLC0415
    led = {"facts": {"n": {"value": 1, "steps": [{"argv": ["c"]}]}}}
    with tempfile.TemporaryDirectory() as td:
        with open(os.path.join(td, knobs.default("REFLECT_FACTS")), "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        with open(os.path.join(td, "EXISTS.md"), "w", encoding="utf-8") as fh:
            fh.write("clean doc\n")
        seen = []
        real_scan = _scan_doc_item

        def fake_scan(doc_name, argv, f, single_doc):
            seen.append(doc_name)
            return real_scan(doc_name, argv, f, single_doc)

        buf = io.StringIO()
        with (patch.dict(os.environ, {knobs.ENV_ROOT: td}),
              patch.object(knobs, "get_list", return_value=["MISSING.md", "EXISTS.md"]),
              patch.object(ledger, "load_or_fatal", return_value=led),
              patch.object(trust, "check_knobs_anchor", return_value=[]),
              patch.dict(sys.modules[__name__].__dict__, {"_scan_doc_item": fake_scan}),
              contextlib.redirect_stderr(buf)):
            rc = run([])
        return rc == 1 and seen == ["MISSING.md", "EXISTS.md"] and "MISSING.md" in buf.getvalue()


def _bad_naked_min_fatals_ok():
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {knobs.ENV_ROOT: d}):
        for bad in ("abc", "0", "-1", "100.0", "1e2", "1_000"):
            with open(os.path.join(d, "knobs.json"), "w", encoding="utf-8") as fh:
                fh.write(f'{{"REFLECT_NAKED_MIN": "{bad}"}}\n')
            with contextlib.redirect_stderr(io.StringIO()):
                try:
                    _bare_min()
                    return False
                except SystemExit as exc:
                    if exc.code != 2:
                        return False
        with open(os.path.join(d, "knobs.json"), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_NAKED_MIN": "42"}\n')
        return _bare_min() == 42


if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:], M("gate.title.facts"), _cases, run))
