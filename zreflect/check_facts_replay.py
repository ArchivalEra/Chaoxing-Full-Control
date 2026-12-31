#!/usr/bin/env python3
"""Replay gate: run ledger fact and principle steps/commands verbatim with deduplication."""
from __future__ import annotations

import os
import sys
import threading
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import doc  # noqa: E402
import facts as ledger_mod  # noqa: E402
import i18n  # noqa: E402
import knobs  # noqa: E402
import steps as steps_mod  # noqa: E402
from i18n import (  # noqa: E402
    Catalog,
    M,
    bind,
    fatal,
    finish,
    load_pack,
    main_selftest_or,
)


def quote(s, n=60):
    """Truncate and repr-quote command output for diagnostics."""
    return repr(s if len(s) <= n else s[:n] + "...")


def _is_fail_hit(kind, ln):
    return kind in ("fatal", "fail", "down") or (
        kind == "machine_summary" and int(ln.split()[4]) > 0
    )


def _first_hit(hits, predicate):
    for _i, kind, ln in hits:
        if predicate(kind, ln):
            return ln
    return None


def _judge_ok(k, entry, cmd, stdout, out, stats, rule_keys=()):
    if entry.get("kind") == "principle" and k in rule_keys:
        got = stdout.strip()
        if not got:
            out.append(M("replay.principle_said_nothing", key=k, command=cmd))
            return
        hits = i18n.scan(got)
        bad_line = _first_hit(hits, _is_fail_hit)
        if bad_line is not None:
            out.append(M("replay.command_failed", key=k, return_code=0,
                         command=cmd, detail=quote(bad_line[:200], 200)))
            return
        off_line = _first_hit(hits, lambda kind, _ln: kind in ("off", "skip"))
        if off_line is not None:
            out.append(M("replay.principle_is_off", key=k, command=cmd, detail=quote(off_line[:120], 120)))
            return
        stats["ok"] += 1
        return
    expected = str(ledger_mod.value_of(entry))
    if not expected.strip():
        out.append(M("replay.empty_value", key=k))
        return
    if stdout.strip() != expected:
        out.append(M("replay.mismatch", key=k, command=cmd,
                     actual=quote(stdout.strip()), expected=quote(expected)))
        return
    stats["ok"] += 1


def _run_steps_cached(steps, *, seconds, steps_file, dedup_cache):
    max_depth = knobs.positive_int("REFLECT_MAX_DEPTH", default=steps_mod.MAX_DEPTH)[0]
    return steps_mod.run_steps_diag(
        steps,
        timeout=seconds,
        cwd=knobs.repo(),
        root=knobs.repo(),
        tool_root=knobs.tool_repo(),
        steps_file=steps_file,
        dedup=dedup_cache,
        max_depth=max_depth,
    )


def _replay_steps(k, entry, steps, runner, seconds, out, stats, rule_keys=(), *, dedup_cache, diags):
    steps_file = knobs.get("REFLECT_STEPS")
    shape_errs = steps_mod.step_shape_problems(steps, root=knobs.repo(), steps_file=steps_file)
    display = doc.format_steps_display(steps) if not shape_errs else str(steps)[:60]
    if shape_errs:
        out.append(M("replay.command_failed", key=k, return_code=2,
                     command=display, detail=quote("; ".join(shape_errs)[:120])))
        return
    stats["attempts"] += 1
    if runner is not None:
        rc, stdout = runner(display)
    else:
        rc, stdout, step_diags = _run_steps_cached(
            steps, seconds=seconds, steps_file=steps_file, dedup_cache=dedup_cache,
        )
        diags.extend(step_diags)
    if rc is None:
        out.append(M("replay.timeout", key=k, seconds=seconds, command=display))
        return
    if rc != 0:
        out.append(M("replay.command_failed", key=k, return_code=rc,
                     command=display, detail=quote(stdout.strip()[-200:], 200)))
        return
    stats["ran"] += 1
    _judge_ok(k, entry, display, stdout, out, stats, rule_keys=rule_keys)


def _replay_one(k, entry, seconds, out, stats, rule_keys=(), *, raw_runner=None, dedup_cache, diags):
    if entry.get("replay") is False:
        out.append(M("replay.skip_is_gone", key=k))
        return
    if "steps" not in entry:
        out.append(M("replay.no_steps", key=k))
        return
    if not (entry.get("kind") == "principle" and k in rule_keys) and "value" not in entry:
        out.append(M("replay.command_failed", key=k, return_code=2,
                     command="entry", detail=quote("missing 'value'")))
        return
    _replay_steps(
        k, entry, entry.get("steps"), raw_runner, seconds, out, stats,
        rule_keys=rule_keys, dedup_cache=dedup_cache, diags=diags,
    )


def _entry_flag_error(k, entry) -> i18n.Message | None:
    if "parallel" in entry:
        return M("replay.command_failed", key=k, return_code=2,
                 command="parallel", detail=quote("use continue"))
    if "continue" in entry and not isinstance(entry.get("continue"), bool):
        return M("replay.command_failed", key=k, return_code=2,
                 command="continue", detail=quote(repr(entry.get("continue"))[:60]))
    return None


def _run_entry_replay(k, entry, run, seconds, rule_keys, runner_is_mock, dedup_cache):
    probs: list[i18n.Message] = []
    diags: list[str] = []
    st = {"ok": 0, "attempts": 0, "ran": 0}
    if not isinstance(entry, dict):
        probs.append(M("replay.command_failed", key=k, return_code=2,
                       command="entry", detail=quote(repr(entry)[:60])))
        return probs, st, diags
    flag_err = _entry_flag_error(k, entry)
    if flag_err is not None:
        probs.append(flag_err)
        return probs, st, diags
    _replay_one(k, entry, seconds, probs, st, rule_keys=rule_keys,
                raw_runner=(run if runner_is_mock else None),
                dedup_cache=dedup_cache, diags=diags)
    return probs, st, diags


def _entry_continue_of(item) -> bool:
    entry = item[1]
    if isinstance(entry, dict) and isinstance(entry.get("continue"), bool):
        return bool(entry["continue"])
    return False


def _dedup_runner(fn):
    flight = steps_mod.SingleFlight()

    def _run(cmd: str) -> tuple[int | None, str]:
        def _call() -> tuple[int | None, str, list[str]]:
            f_rc, f_out = fn(cmd)
            return f_rc, f_out, []

        rc, out, _d = flight.run(cmd, _call)
        return rc, out

    return _run


def _replay_body(f, rule_keys, run, *, runner_is_mock=False):
    stats: dict[str, Any] = {
        "ok": 0, "attempts": 0, "ran": 0, "problems": [],
    }
    out: list[i18n.Message] = []
    all_diags: list[str] = []
    seconds = knobs.positive_number("REFLECT_REPLAY_TIMEOUT")[0]
    dedup_cache = steps_mod.SingleFlight()
    items = [(k, f[k]) for k in sorted(f)]
    results = steps_mod.run_owners(
        items,
        lambda it: _run_entry_replay(
            it[0], it[1], run, seconds, rule_keys, runner_is_mock, dedup_cache,
        ),
        continue_of=_entry_continue_of,
    )
    for probs, st, diags in results:
        all_diags.extend(diags)
        out.extend(probs)
        stats["ok"] += st["ok"]
        stats["attempts"] += st["attempts"]
        stats["ran"] += st["ran"]
    if all_diags:
        sys.stderr.write("".join(f"{d}\n" for d in all_diags))
        sys.stderr.flush()
    if stats["attempts"] and stats["ran"] == 0:
        out.append(M("replay.none_ran", attempts=stats["attempts"]))
    stats["problems"] = out
    return stats


def replay_all(ledger, runner=None, *, include_principles=False):
    """Replay ledger entries and optionally active rules via unified owner pool."""
    f, rule_keys = ledger_mod.facts_with_principles(ledger, include_principles=include_principles)
    if runner is None:
        max_depth = knobs.positive_int("REFLECT_MAX_DEPTH", default=steps_mod.MAX_DEPTH)[0]
        depth, too_deep = steps_mod.check_replay_depth(limit=max_depth)
        if too_deep:
            return {"problems": [M("replay.too_deep", depth=depth, limit=max_depth)],
                    "ok": 0, "attempts": 0, "ran": 0}
    if not f:
        return {"problems": [M("replay.empty_ledger")],
                "ok": 0, "attempts": 0, "ran": 0}
    if runner is None:
        return _replay_body(f, rule_keys, None)
    return _replay_body(f, rule_keys, _dedup_runner(runner), runner_is_mock=True)


def run(argv):
    _ = argv
    _seconds, bad_timeout = knobs.positive_number("REFLECT_REPLAY_TIMEOUT")
    if bad_timeout is not None:
        return fatal(M("replay.bad_timeout", value=bad_timeout))
    name = knobs.get("REFLECT_FACTS")
    p = knobs.repo(name)
    has_collector = knobs.is_set("REFLECT_MEASURE_MODULE")
    if not os.path.exists(p):
        if has_collector:
            return fatal(M("replay.ledger_missing", name=name))
        led: dict[str, object] = {"facts": {}}
    else:
        led = ledger_mod.load_or_fatal(p)
    import trust  # noqa: PLC0415
    pre_probs = doc.local_rules_problems(knobs.repo()) + trust.check_knobs_anchor(knobs.repo())
    if pre_probs:
        return finish(M("replay.title"), pre_probs, M("replay.ok", count=0))
    r = replay_all(led, include_principles=True)
    return finish(M("replay.title"), r["problems"], M("replay.ok", count=r["ok"]))


def _selftest_principles_loaded_once():
    from unittest.mock import patch  # noqa: PLC0415

    import trust  # noqa: PLC0415
    name = "principle.only_measured"
    rules = {name: {"value": "rule", "steps": [{"argv": ["python3", "-c", "print('ok')"]}], "kind": "principle"}}
    with (patch.object(doc, "facts_of_rules", return_value=rules) as load,
          patch.object(doc, "local_rules_problems", return_value=[]),
          patch.object(trust, "check_knobs_anchor", return_value=[]),
          patch.object(os.path, "exists", return_value=True),
          patch.object(ledger_mod, "load_or_fatal", return_value={"facts": {}}),
          patch.object(steps_mod, "run_steps_diag", return_value=(0, "measured", [])) as run_diag):
        return run([]) == 0 and load.call_count == 1 and run_diag.call_count == 1


def _selftest_both_flags_and_single_flight():
    led = {"facts": {"a": {"value": 1, "continue": True, "parallel": False, "steps": [{"argv": ["x"]}]}}}
    if [p.code for p in replay_all(led, runner=lambda _c: (0, "1"))["problems"]] != ["replay.command_failed"]:
        return False
    calls: list[str] = []
    started = threading.Event()
    release = threading.Event()
    lock = threading.Lock()

    def slow_fn(cmd: str) -> tuple[int | None, str]:
        with lock:
            calls.append(cmd)
        started.set()
        release.wait(timeout=5)
        return (0, "1")

    conc_led = {"facts": {
        "a": {"value": 1, "continue": True, "steps": [{"argv": ["same"]}]},
        "b": {"value": 1, "continue": True, "steps": [{"argv": ["same"]}]},
        "c": {"value": 1, "steps": [{"argv": ["same"]}]},
    }}
    result: list[dict[str, Any]] = []
    th = threading.Thread(target=lambda: result.append(replay_all(conc_led, runner=slow_fn)))
    th.start()
    started.wait(timeout=5)
    release.set()
    th.join(timeout=5)
    return bool(result) and result[0]["ok"] == 3 and not result[0]["problems"] and calls == ["same"]


def _selftest_diag_buffered_in_order():
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415

    second_entered = threading.Event()

    def fake_diag(steps, **_kw):
        tok = steps[0]["argv"][0]
        if tok == "first":
            second_entered.wait(timeout=2)
            return (0, "1", ["d1!=0"])
        second_entered.set()
        return (0, "1", ["d2!=0"])

    led = {"facts": {
        "a": {"value": 1, "continue": True, "steps": [{"argv": ["first"]}]},
        "b": {"value": 1, "continue": True, "steps": [{"argv": ["second"]}]},
    }}
    err_buf = io.StringIO()
    with patch.object(steps_mod, "run_steps_diag", fake_diag), contextlib.redirect_stderr(err_buf):
        res = replay_all(led)
    return res["ok"] == 2 and not res["problems"] and err_buf.getvalue() == "d1!=0\nd2!=0\n"


def _selftest_ledger_extracted_once():
    from unittest.mock import patch  # noqa: PLC0415

    import facts  # noqa: PLC0415
    ledger = {"facts": {"n": {"value": 12, "steps": [{"argv": ["c"]}]}}}
    calls: list[str] = []
    real_facts = facts.facts_of

    def count_facts(*a, **k):
        calls.append("facts")
        return real_facts(*a, **k)

    with (patch.object(facts, "facts_of", count_facts),
          patch.object(doc, "facts_of_rules", return_value={})):
        stats = replay_all(ledger, runner=lambda _c: (0, "12"), include_principles=True)
    if stats["problems"] or calls != ["facts"]:
        return False
    calls.clear()
    with patch.object(facts, "facts_of", count_facts):
        stats = replay_all(ledger, runner=lambda _c: (0, "12"))
    return not stats["problems"] and calls == ["facts"]


def _cases():
    led = {"facts": {"n": {"value": 12, "steps": [{"argv": ["c"]}]}}}
    two = {"facts": {"a": {"value": 1, "steps": [{"argv": ["x"]}]}, "b": {"value": 2, "steps": [{"argv": ["y"]}]}}}
    seen = []
    dup_led = {"facts": {"a": {"value": 1, "steps": [{"argv": ["same"]}]}, "b": {"value": 1, "steps": [{"argv": ["same"]}]}}}

    def trace_run(c):
        seen.append(c)
        return (0, "1")

    pack_lang = i18n.a_pack_lang()
    real_pack = load_pack(pack_lang) if pack_lang else {}

    def hint_has(runner, *anchors):
        if not pack_lang:
            return True
        with bind(Catalog.load(pack_lang, {pack_lang: real_pack})):
            return any(all(a in str(p) for a in anchors)
                       for p in replay_all(led, runner=runner)["problems"])

    none_ran = "replay.none_ran"
    return [
        ("replay.principle_snapshot_loaded_once", _selftest_principles_loaded_once),
        ("★ replay.ledger_extracted_once", _selftest_ledger_extracted_once),
        ("replay.ok_trailing_newline",
         lambda: replay_all(led, runner=lambda c: (0, "12\n"))["problems"] == []),
        ("replay.deduplicates_identical_cmds",
         lambda: replay_all(dup_led, runner=trace_run)["problems"] == [] and len(seen) == 1),
        ("★ replay.both_flags_and_single_flight", _selftest_both_flags_and_single_flight),
        ("★ replay.diag_buffered_in_order", _selftest_diag_buffered_in_order),
        ("★ replay.mismatch_repair_hint",
         lambda: [p.code for p in replay_all(led, runner=lambda c: (0, "13"))["problems"]]
         == ["replay.mismatch"] and hint_has(lambda c: (0, "13"), "accept-changes", "facts.py")),
        ("★ replay.command_failed",
         lambda: [p.code for p in replay_all(led, runner=lambda c: (1, ""))["problems"]]
         == ["replay.command_failed", none_ran]),
        ("★ replay.timeout_cold_start_hint",
         lambda: [p.code for p in replay_all(led, runner=lambda c: (None, ""))["problems"]]
         == ["replay.timeout", none_ran]
         and hint_has(lambda c: (None, ""), "REFLECT_REPLAY_TIMEOUT")),
        ("★ replay.no_steps",
         lambda: [p.code for p in replay_all({"facts": {"n": {"value": 1}}}, lambda c: (0, "1"))["problems"]]
         == ["replay.no_steps"]),
        ("★ replay.missing_value_rejected",
         lambda: [p.code for p in replay_all(
             {"facts": {"n": {"steps": [{"argv": ["c"]}]}}},
             runner=lambda _c: (0, "1"))["problems"]] == ["replay.command_failed"]),
        ("★ replay.empty_ledger",
         lambda: [p.code for p in replay_all({"facts": {}}, lambda c: (0, ""))["problems"]]
         == ["replay.empty_ledger"]),
        ("★ replay.none_ran",
         lambda: [p.code for p in replay_all(two, runner=lambda c: (1, ""))["problems"]][-1]
         == none_ran),
        ("★ replay.skip_is_gone",
         lambda: [p.code for p in replay_all({"facts": {"a": {"value": 1, "steps": [{"argv": ["x"]}], "replay": False}}},
                                             lambda c: (0, "1"))["problems"]] == ["replay.skip_is_gone"]),
        ("★ replay.bad_timeout_fatals", lambda: _bad_timeout_fatals_ok()),
        ("★ replay.principle_skip_rejected", lambda: (
            [p.code for p in replay_all(
                {"facts": {"principle.only_measured": {"value": "ok", "steps": [{"argv": ["c"]}], "kind": "principle"}}},
                runner=lambda _c: (0, "SKIP: nope\n"))["problems"]] == ["replay.principle_is_off"])),
        ("★ replay.principle_failure_rows_rejected", lambda: _principle_failure_rows_rejected_ok()),
        ("★ replay.steps_contract", lambda: (
            replay_all(
                {"facts": {"lit": {"value": "a|b", "steps": [{"argv": ["python3", "-c", "import sys; print(sys.argv[1])", "a|b"]}]}}},
                runner=lambda _c: (0, "a|b"))["ok"] == 1
            and [p.code for p in replay_all(
                {"facts": {"lit": {"value": "ok", "steps": [{"argv": ["python3", "-c", "print('ok')"]}]}}},
                runner=lambda _c: (0, "bad"))["problems"]] == ["replay.mismatch"])),
    ]


def _principle_failure_rows_rejected_ok():
    led = {"facts": {"principle.only_measured": {"value": "ok", "steps": [{"argv": ["c"]}], "kind": "principle"}}}
    for bad in ("FATAL: boom\n", "fail | broken\n", "DOWN: svc\n", "=== 2 PASS / 1 FAIL ===\n"):
        res = replay_all(led, runner=lambda _c, out=bad: (0, out))
        if res["ok"] != 0 or [p.code for p in res["problems"]] != ["replay.command_failed"]:
            return False
    ok_res = replay_all(led, runner=lambda _c: (0, "=== 2 PASS / 0 FAIL ===\n"))
    return ok_res["ok"] == 1 and ok_res["problems"] == []


def _bad_timeout_fatals_ok():
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "knobs.json"), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_REPLAY_TIMEOUT": "abc"}\n')
        with patch.dict(os.environ, {knobs.ENV_ROOT: d}), contextlib.redirect_stderr(io.StringIO()):
            return run([]) == 2


if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:], M("gate.title.facts_replay"), _cases, run))
