#!/usr/bin/env python3
"""Stale-assertion gate: sha provenance and retired-name checks in living state.

Sha assertions in living state must have provenance, and retired names must not
come back as current state.

Migrated and generalized from Octave-Full-Wasm's `.githooks/check-handoff.py`
(there it was four project rules, L1-L4; what survives here is the **mechanism**,
fed by each repo's own ledger and retired list):

  **R1 provenance of sha assertions**
  In living-state text, a hex string near the words sha / hash / commit /
  digest / checksum / fingerprint (or their Chinese equivalents) must either
  match a 64-char sha fact in the ledger (full string or prefix) or cite a
  ledger fact (`[[key]]`). Delivery-package records and
  backticked commit shas matching `DATED_RECORD` are stripped before scanning;
  prose history markers do NOT exempt an unsourced sha token (only declared
  `REFLECT_HISTORY_SECS` sections fall outside living state).

  **R2 retired names**
  A retired component name appearing in living state as a **standalone word**
  is an assertion of "still using it". Configure the list with `REFLECT_RETIRED`
  (comma-separated); unset = this rule is **declared off**.

  History sections are declared with `REFLECT_HISTORY_SECS` (e.g. `5,9,10`)
  -- sections whose numbers do not match still count as living state.

Usage:
  python3 zreflect/check_stale.py            # nonzero on violations (pre-commit)
  python3 zreflect/check_stale.py --selftest
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import knobs  # noqa: E402
from doc import CITE_RE, DATED_RECORD, living_lines  # noqa: E402
from facts import facts_of, load_or_fatal, value_of  # noqa: E402
from i18n import M, fatal, finish, guard_nonempty, main_selftest_or  # noqa: E402

SHA_NEAR = re.compile(r"sha|hash|commit|digest|checksum|fingerprint|校验|指纹", re.I)
SHA_TOKEN = re.compile(r"(?<![0-9A-Fa-f`])([0-9A-Fa-f]{8,64})(?![0-9A-Fa-f`])")


def _sha_facts(f):
    """sha-class fact values in the ledger (a 64-char string IS a sha; strings
    of other lengths are not guessed at)."""
    out = set()
    for entry in (f or {}).values():
        v = value_of(entry)
        if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v or ""):
            out.add(v)
    return out


def _sha_assertion_problems(f, docs, hist):
    """R1: hex strings near sha / hash words in living state need verifiable provenance."""
    out = []
    shas = _sha_facts(f)
    for name, body in sorted(docs.items()):
        for lineno, line, is_living in living_lines(body, hist):
            out += _sha_line_problems(name, lineno, line, is_living, shas, f)
    return out


def _sha_line_problems(name, lineno, line, is_living, shas, f=None):
    """Per-line sha provenance verdict (per-token, no whole-line exemption)."""
    if not is_living or not SHA_NEAR.search(line):
        return []
    cleaned = DATED_RECORD.sub(" ", line)
    toks = SHA_TOKEN.findall(cleaned)
    if not toks:
        return []
    if not shas:
        return [M("stale.sha_no_facts", name=name, lineno=lineno)]
    cited = {str(value_of(f[k])).lower() for k in CITE_RE.findall(line)
             if f and k in f and isinstance(value_of(f[k]), str)}
    return [M("stale.sha_unsourced", name=name, lineno=lineno, actual=tok[:16])
            for tok in toks
            if tok.lower() not in cited
            and not any(tok.lower() == s or s.startswith(tok.lower()) or tok.lower().startswith(s[:len(tok)])
                        for s in shas)]


def _retired_name_problems(docs, hist, retired):
    """R2 retired names: a standalone-word occurrence in living state =>
    report.

    List unconfigured = rule off (run() says so explicitly; nothing printed
    here -- pure functions stay quiet).
    """
    out = []
    for name, body in sorted(docs.items()):
        for lineno, line, is_living in living_lines(body, hist):
            if not is_living:
                continue
            cleaned = DATED_RECORD.sub(" ", line)
            for w in retired:
                if re.search(r"(?<![0-9A-Za-z_-])%s(?![0-9A-Za-z_.-])" % re.escape(w),
                             cleaned, re.I):
                    out.append(M("stale.retired_name", name=name, lineno=lineno,
                                 entry=w))
    return out


_UNSET = object()


def problems(ledger, docs, retired=_UNSET, hist_secs=None):
    """Return the problem list (pure function: the selftest depends on that).
    `ledger` = the loaded ledger; `docs` = {file name: body}.

    Empty ledger => `stale.ledger_empty`; empty `docs` => `stale.no_docs`
    (empty is not a pass). Otherwise `_problem_layers` resolves the knobs
    and returns reports in R1 -> R2 order.
    """
    f = facts_of(ledger)
    if not f:
        return [M("stale.ledger_empty")]
    if not docs:
        return [M("stale.no_docs")]
    return _problem_layers(f, docs, hist_secs, retired)


def _problem_layers(f, docs, hist_secs, retired):
    """The two criterion layers in report order: R1 sha provenance, R2 retired
    names. One layer = one function, concatenated.

    `hist_secs=None` => `tuple(knobs.get_list("REFLECT_HISTORY_SECS"))`; `retired=()` => off (`_UNSET` => `REFLECT_RETIRED`).
    """
    hist = tuple(knobs.get_list("REFLECT_HISTORY_SECS")) if hist_secs is None else hist_secs
    retired_names = (
        knobs.get_list("REFLECT_RETIRED", empty_means_off=True)
        if retired is _UNSET else retired
    )
    return (_sha_assertion_problems(f, docs, hist)
            + _retired_name_problems(docs, hist, retired_names))


def _load_docs(names):
    """Read living-state docs. Ones that **cannot be read** do not enter
    `docs` (`guard_nonempty` rules on emptiness)."""
    docs = {}
    for name in names:
        p = knobs.repo(name)
        if os.path.exists(p):
            with open(p, encoding="utf-8", errors="replace") as fh:
                docs[name] = fh.read()
    return docs


def run(argv):
    docs = _load_docs(knobs.get_list("REFLECT_DOCS"))
    rc = guard_nonempty("check_stale", docs, M("stale.scanned_docs"))
    if rc:
        return rc
    facts_name = knobs.get("REFLECT_FACTS")
    facts_path = knobs.repo(facts_name)
    has_collector = knobs.is_set("REFLECT_MEASURE_MODULE")
    retired = knobs.get_list("REFLECT_RETIRED", empty_means_off=True)
    if not os.path.exists(facts_path):
        if has_collector:
            return fatal(M("stale.ledger_missing", name=facts_name))
        probs = _retired_name_problems(docs, tuple(knobs.get_list("REFLECT_HISTORY_SECS")), retired)
    else:
        probs = problems(load_or_fatal(facts_path), docs, retired=retired)
    if not probs and not retired:
        print(M("stale.retired_rule_off"), file=sys.stderr)
    return finish(M("stale.title"), probs,
                  M("stale.ok", count=len(docs),
                    declared=M("stale.retired_none") if not retired
                    else M("stale.retired_count", count=len(retired))))


def _cases_fixture():
    """Fixture (the setup section of the original `_cases`, moved verbatim)."""
    led_sha = {"facts": {"site_sha": {"value": "a" * 64, "steps": [{"argv": ["sha256sum", "x"]}]}}}
    led_plain = {"facts": {"n": {"value": 7, "steps": [{"argv": ["echo", "7"]}]}}}
    bare = "deployed sha256 deadbeefdeadbeef00cafe00\n"
    return {'led_sha': led_sha, 'led_plain': led_plain, 'bare': bare}


def _cases_sha(fx):
    """See `_cases()`: 9 cases in this group."""
    led_sha, led_plain, bare = fx["led_sha"], fx["led_plain"], fx["bare"]
    return [
    ("stale.sourced_history_sha",
     lambda: problems(led_plain, {"A.md": "old sha `abc1234` (retracted)\n"},
                      retired=())
     == []),
    ("★ stale.dated_record_does_not_exempt_other_sha",
     lambda: [p.code for p in problems(
         led_sha, {"A.md": "deployed sha DEADBEEF00 -20260101\n"},
         retired=())] == ["stale.sha_unsourced"]),
    # (2) Reverse criterion (issue #25): a historical marker is **no longer**
    # a get-out-of-jail card
    ("★ stale.sha_no_facts·history_mark",
     lambda: [p.code for p in problems(
         led_plain, {"A.md": "deployed sha256 history is 8287589ebdb53b4c\n"},
         retired=())]
     == ["stale.sha_no_facts"]),
    ("stale.cite_anchor",
     lambda: problems(led_sha, {"A.md": "old sha256 [[site_sha]] retracted\n"},
                      retired=()) == []),
    ("stale.no_sha_assertion",
     lambda: problems(led_plain, {"A.md": "a fine day\n"},
                      retired=()) == []),
    ("stale.declared_history_section",
     lambda: problems(led_plain, {"A.md": "## 5 history\n" + bare}, hist_secs=("5",),
                      retired=())
     == []),
    # (2) What must be reported gets reported
    ("★ stale.sha_unsourced",
     lambda: [p.code for p in problems(led_sha, {"A.md": bare},
                                       retired=())]
     == ["stale.sha_unsourced"]),
    ("★ stale.sha_no_facts",
     lambda: [p.code for p in problems(led_plain, {"A.md": bare},
                                       retired=())]
     == ["stale.sha_no_facts"]),
    ("★ stale.sha_no_facts·undeclared_section",
     lambda: [p.code for p in problems(
         led_plain, {"A.md": "## 5 history\n" + bare}, hist_secs=(""),
         retired=())
     ] == ["stale.sha_no_facts"]),
    ("★ stale.sha_near_keywords",
     lambda: [p.code for p in problems(
         led_plain, {"A.md": "fingerprint deadbeefdeadbeef00cafe00\n"},
         retired=())] == ["stale.sha_no_facts"]
     and [p.code for p in problems(
         led_plain, {"A.md": chr(0x6821) + chr(0x9A8C) + " deadbeefdeadbeef00cafe00\n"},
         retired=())] == ["stale.sha_no_facts"]
     and [p.code for p in problems(
         led_plain, {"A.md": chr(0x6307) + chr(0x7EB9) + " deadbeefdeadbeef00cafe00\n"},
         retired=())] == ["stale.sha_no_facts"]),
    ]


def _cases_retired(fx):
    """See `_cases()`: 4 cases in this group."""
    led_plain = fx["led_plain"]
    return [
    ("stale.retired_unconfigured",
     lambda: problems(led_plain, {"A.md": "still using the old component\n"},
                      retired=()) == []),
    ("stale.retired_reference",
     lambda: problems(led_plain, {"A.md": "see NOTES-osmesa.md and the osmesa-branch\n"},
                      retired=("osmesa",)) == []),
    ("★ stale.retired_name",
     lambda: [p.code for p in problems(
         led_plain, {"A.md": "backend still uses osmesa\n"},
         retired=("osmesa",))]
     == ["stale.retired_name"]),
    ("★ stale.retired_name·unnumbered_section",
     lambda: [p.code for p in problems(
         led_plain, {"A.md": "## FAQ\nstill using osmesa\n"},
         retired=("osmesa",))]
     == ["stale.retired_name"]),
    ]


def _cases_empty(fx):
    """See `_cases()`: 3 cases in this group."""
    led_sha, led_plain = fx["led_sha"], fx["led_plain"]
    return [
    # (1) Normal case: no report
    ("stale.ok",
     lambda: problems(led_sha,
                      {"A.md": "deployed sha256 %s... (truncated)\n" % ("a" * 16)},
                      hist_secs=(), retired=()) == []),
    # (3) Empty input must be reported
    ("★ stale.ledger_empty",
     lambda: [p.code for p in problems({"facts": {}}, {"A.md": "x\n"},
                                       hist_secs=(), retired=())]
     == ["stale.ledger_empty"]),
    ("★ stale.no_docs",
     lambda: [p.code for p in problems(led_plain, {},
                                       hist_secs=(), retired=())] == ["stale.no_docs"]),
    ]


def _cases():
    """Assemble the 3 fixture groups. **Assembly only** -- the criteria live in
    the per-group functions."""
    fx = _cases_fixture()
    return (
    _cases_sha(fx)
    + _cases_retired(fx)
    + _cases_empty(fx)
    )


if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:], M("gate.title.stale"), _cases, run))
