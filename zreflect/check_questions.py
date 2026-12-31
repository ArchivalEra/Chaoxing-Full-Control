#!/usr/bin/env python3
"""Question ledger gate: **every question must carry a byte-0 ```` ```json ```` header and a valid settler.**

A question = `questions/NN-slug.md`, starting at byte 0 with a fenced JSON object:

    ```json
    {"status": "ready-for-agent", "settling": {"kind": "command", "steps": [{"argv": ["{python}", "zreflect/facts.py", "--check"]}]}}
    ```

Rules:

  - Duplicate keys, unclosed fences, or legacy markdown headers are rejected.
  - `settling.kind` must be `"command"` (with structured `steps` whose path-like
    arguments exist) or `"none"` (with a non-empty `first_deliverable`, forbidden
    when `status` is `"resolved"`).
  - Optional `continue` (or legacy `parallel`, never both) must be a strict JSON boolean.
  - After closing, set `status` to `"resolved"`; keep the file in place.
"""
import ast
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import doc  # noqa: E402
import knobs  # noqa: E402
import steps as steps_mod  # noqa: E402
from i18n import M, fatal, finish, main_selftest_or  # noqa: E402

PATHISH = (".py", ".sh", ".mjs", ".js", ".md", "/")


def _missing_argv_path(argv, chk):
    for tok in steps_mod.script_path_tokens(argv):
        if any(tok.endswith(x) or x in tok for x in PATHISH) and not chk(tok):
            return tok
    return None


def _json_status_problems(name, meta):
    raw_st = meta.get("status")
    if not isinstance(raw_st, str) or not raw_st.strip():
        return [M("questions.missing_status", name=name)], ""
    st = raw_st.strip().lower().split()[0]
    if st not in doc.VALID_STATUS:
        return [M("questions.bad_status", name=name, actual=st, expected=", ".join(doc.VALID_STATUS))], st
    return [], st


def _json_parallel_problems(name, meta):
    if "parallel" in meta:
        return [M("questions.bad_parallel", name=name, actual="parallel")]
    if "continue" in meta and not isinstance(meta.get("continue"), bool):
        return [M("questions.bad_parallel", name=name, actual=str(meta.get("continue")))]
    return []


_UNSET = object()


def _parse_all(files):
    return {name: doc.parse_question_record(text) for name, text in files.items()}


def _batch_steps_config():
    return steps_mod.load_config(root=knobs.repo_root(), steps_file=knobs.get("REFLECT_STEPS"))


def _status_of_meta(meta, err):
    if err:
        return ""
    raw_val = meta.get("status")
    raw = raw_val.strip().lower() if isinstance(raw_val, str) else ""
    return raw.split()[0] if raw else ""


def _json_settling_cmd_problems(name, sv, chk, steps_cfg=_UNSET):
    out: list = []
    steps = sv.get("steps")
    steps_file = knobs.get("REFLECT_STEPS")
    if steps_cfg is _UNSET:
        s_errs = steps_mod.step_shape_problems(
            steps, root=knobs.repo_root(), steps_file=steps_file,
        )
    else:
        fields, cfg_errs = steps_cfg
        s_errs = (
            cfg_errs if (cfg_errs or fields is None)
            else steps_mod.step_shape_problems(steps, config=fields, steps_file=steps_file)
        )
    if s_errs:
        out.append(M("criteria.exec_position_is_prose",
                     where=name, field="settling", value="; ".join(s_errs)[:60]))
        return out
    for step in steps:
        bad_tok = _missing_argv_path(step["argv"], chk)
        if bad_tok:
            out.append(M("questions.settler_missing", name=name, target=bad_tok))
            break
    return out


def _none_settling_problems(name, st, sv):
    if st == "resolved":
        return [M("questions.resolved_cannot_be_none", name=name)]
    fd = sv.get("first_deliverable")
    if isinstance(fd, str) and fd.strip():
        return []
    return [M("questions.none_without_first_deliverable", name=name)]


def _json_settling_problems(name, meta, st, chk, runner=None, verify_resolved=False, steps_cfg=_UNSET):
    sv = meta.get("settling")
    if not isinstance(sv, dict) or not sv.get("kind"):
        return [M("questions.missing_settling", name=name)]
    kind = sv.get("kind")
    if kind == "none":
        return _none_settling_problems(name, st, sv)
    if kind != "command":
        return [M("questions.bad_header", name=name, error=f"unknown settling.kind: {kind!r}")]
    out = _json_settling_cmd_problems(name, sv, chk, steps_cfg=steps_cfg)
    if out or st != "resolved" or not (verify_resolved or runner is not None):
        return out
    steps = sv["steps"]
    display = doc.format_steps_display(steps)
    if runner is not None:
        rc, cmd_out = runner(display)
    else:
        eff_cfg_fields = None if (steps_cfg is _UNSET or steps_cfg[1]) else steps_cfg[0]
        rc, cmd_out = steps_mod.run_steps_serial(
            steps,
            timeout=knobs.positive_number("REFLECT_REPLAY_TIMEOUT")[0],
            cwd=knobs.repo_root(),
            root=knobs.repo_root(),
            config=eff_cfg_fields,
            tool_root=knobs.tool_repo(),
            steps_file=knobs.get("REFLECT_STEPS"),
            max_depth=knobs.positive_int("REFLECT_MAX_DEPTH", default=steps_mod.MAX_DEPTH)[0],
        )
    if rc != 0:
        out.append(_settler_failed(name, display, rc, cmd_out))
    return out


def _check_one_json_question(name, meta, err, chk, runner, verify, steps_cfg=_UNSET):
    if err:
        return [M("questions.bad_header", name=name, error=err)]
    st_probs, st = _json_status_problems(name, meta)
    out = st_probs + _json_parallel_problems(name, meta)
    return out + _json_settling_problems(
        name, meta, st, chk, runner=runner, verify_resolved=verify and not out, steps_cfg=steps_cfg,
    )


def _parallel_pref_of(meta, err):
    if err:
        return None
    if "continue" in meta and isinstance(meta.get("continue"), bool):
        return meta["continue"]
    return None


def _verify_set(verify_resolved, files):
    if isinstance(verify_resolved, (set, frozenset, list, tuple)):
        return set(verify_resolved)
    return set(files) if verify_resolved else set()


def _settler_failed(name, cmd, rc, out):
    lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
    detail = lines[-1][:120] if lines else ""
    return M("questions.resolved_settler_failed", name=name, rc=str(rc),
             cmd=cmd[:60], detail=detail)


def _calls_pool_ast(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            tree = ast.parse(fh.read())
    except (OSError, SyntaxError):
        return False
    stack: list[ast.AST] = [tree]
    while stack:
        node = stack.pop()
        if doc._is_test_or_main(node):
            continue
        if isinstance(node, ast.Call):
            fn = node.func
            if (getattr(fn, "id", "") or getattr(fn, "attr", "")) == "run_owners":
                return True
        stack.extend(ast.iter_child_nodes(node))
    return False


def _reentrant_targets():
    targets = {"check_questions", "harness"}
    base = knobs.repo_root()
    for rel in knobs.gate_scripts(base):
        full = os.path.join(base, rel)
        if os.path.isfile(full) and _calls_pool_ast(full):
            targets.add(os.path.splitext(os.path.basename(rel))[0])
            targets.add(rel)
    return frozenset(targets)


def _record_is_reentrant(meta, err, cfg=_UNSET, reentrant=_UNSET):
    if err:
        return True
    sv = meta.get("settling")
    if not isinstance(sv, dict) or sv.get("kind") != "command":
        return False
    steps = sv.get("steps")
    steps_file = knobs.get("REFLECT_STEPS")
    if cfg is _UNSET:
        fields, cfg_errs = _batch_steps_config()
        if cfg_errs:
            return True
    else:
        fields = cfg
    if (fields is None or not isinstance(steps, list)
            or steps_mod.step_shape_problems(steps, config=fields, steps_file=steps_file)):
        return True
    target_names = _reentrant_targets() if reentrant is _UNSET else reentrant
    all_argvs = [st["argv"] for st in steps]
    for st in steps:
        hook_argvs, _ = steps_mod.step_hook_argvs(st, config=fields, steps_file=steps_file)
        all_argvs.extend(hook_argvs)
    return any(steps_mod.is_reentrant_argv(argv, target_names) for argv in all_argvs)


def _question_is_reentrant(text, cfg=_UNSET):
    meta, _body, err = doc.parse_question_record(text)
    return _record_is_reentrant(meta, err, cfg=cfg)


def _problems_inner(files, chk, runner, targets, parsed=None, steps_cfg=_UNSET):
    ordered = sorted(files.items())
    records = _parse_all(files) if parsed is None else parsed
    eff_cfg = _batch_steps_config() if steps_cfg is _UNSET else steps_cfg
    cfg_fields = None if eff_cfg[1] else eff_cfg[0]
    reentrant = _reentrant_targets() if (targets and runner is None) else frozenset()
    base_par = False

    def _continue_of(item):
        name = item[0]
        if not targets or runner is not None or name not in targets:
            return False
        meta, _body, err = records[name]
        if _record_is_reentrant(meta, err, cfg=cfg_fields, reentrant=reentrant):
            return False
        pref = _parallel_pref_of(meta, err)
        return pref if isinstance(pref, bool) else base_par

    results = steps_mod.run_owners(
        ordered,
        lambda it: _check_one_json_question(
            it[0], records[it[0]][0], records[it[0]][2], chk, runner, it[0] in targets, steps_cfg=eff_cfg,
        ),
        continue_of=_continue_of,
    )
    return [p for chunk in results for p in chunk]


def problems(files, exists=None, runner=None, verify_resolved=False, parsed=None, steps_cfg=_UNSET):
    """Return the problem list (pure function: the selftest needs that)."""
    if not files:
        return [M("questions.empty")]
    chk = exists or (lambda p: os.path.exists(knobs.resolve_path(p)))
    targets = _verify_set(verify_resolved, files)
    return _problems_inner(files, chk, runner, targets, parsed=parsed, steps_cfg=steps_cfg)


def _resolved_targets_to_verify(files, depth=0, parsed=None, steps_cfg=_UNSET):
    records = _parse_all(files) if parsed is None else parsed
    targets = {k for k, (meta, _b, err) in records.items() if _status_of_meta(meta, err) == "resolved"}
    if depth <= 0:
        return targets
    eff_cfg = _batch_steps_config() if steps_cfg is _UNSET else steps_cfg
    cfg_fields = None if eff_cfg[1] else eff_cfg[0]
    reentrant = _reentrant_targets()
    return {
        k for k in targets
        if not _record_is_reentrant(records[k][0], records[k][2], cfg=cfg_fields, reentrant=reentrant)
    }


def _check_all_questions(files, qdir, depth, *, parsed=None):
    import trust  # noqa: PLC0415
    probs = trust.check_questions_against_anchor(files, qdir=qdir)
    records = _parse_all(files) if parsed is None else parsed
    steps_cfg = _batch_steps_config()
    if not probs:
        probs = problems(files, verify_resolved=set(), parsed=records, steps_cfg=steps_cfg)
    if probs:
        return probs
    targets = _resolved_targets_to_verify(files, depth=depth, parsed=records, steps_cfg=steps_cfg)
    return problems(files, verify_resolved=targets, parsed=records, steps_cfg=steps_cfg) if targets else []


def run(argv):
    max_depth = knobs.positive_int("REFLECT_MAX_DEPTH", default=steps_mod.MAX_DEPTH)[0]
    depth, too_deep = steps_mod.check_replay_depth(limit=max_depth)
    if too_deep:
        return fatal(M("replay.too_deep", depth=depth, limit=max_depth))
    qdir = argv[0] if argv else knobs.get("REFLECT_QUESTIONS")
    files = doc.collect_questions(argv[0] if argv else None)
    if not files:
        return fatal(M("questions.guard_empty", count=0))
    parsed = _parse_all(files)
    probs = _check_all_questions(files, qdir, depth, parsed=parsed)
    n_open = sum(1 for (meta, _b, err) in parsed.values() if _status_of_meta(meta, err) not in doc.CLOSED_STATUS)
    return finish(M("questions.title"), probs,
                  M("questions.ok", count=len(files), open=n_open))


def _q(status="ready-for-agent", settling=None, *, cont=None, parallel=None):
    import json  # noqa: PLC0415
    meta_obj: dict[str, object] = {
        "status": status,
        "settling": settling if settling is not None else {
            "kind": "command",
            "steps": [{"argv": ["python3", "zreflect/facts.py", "--selftest"]}],
        },
    }
    if cont is not None:
        meta_obj["continue"] = cont
    if parallel is not None:
        meta_obj["parallel"] = parallel
    return doc.JSON_HDR_OPEN + json.dumps(meta_obj, ensure_ascii=False) + "\n```\n\n# 01: sample\n"


def _cases():
    ok = {"questions/01.md": _q()}
    q3, q4, q5 = "questions/03.md", "questions/04.md", "questions/05.md"
    return [
        ("questions.ok",
         lambda: problems(ok, exists=lambda p: True) == []),
        ("questions.numeric_sort_beyond_two_digits",
         lambda: sorted(["100-z.md", "20-a.md", "09-b.md"], key=doc.question_sort_key)
         == ["09-b.md", "20-a.md", "100-z.md"]),
        ("questions.none_first_deliverable",
         lambda: problems({"questions/02.md": _q(
             settling={"kind": "none", "first_deliverable": "build it"})},
             exists=lambda p: False) == []),
        ("questions.resolved_also_compliant", lambda: problems(
            {q3: _q(status="resolved")}, exists=lambda p: True,
            runner=lambda _c: (0, "ok")) == []),
        ("★ questions.resolved_cannot_be_none", lambda: [p.code for p in problems(
            {"questions/10.md": _q(status="resolved", settling={"kind": "none", "first_deliverable": "x"})},
            exists=lambda p: False)] == ["questions.resolved_cannot_be_none"]),
        ("★ questions.resolved_settler_failed", lambda: [p.code for p in problems(
            {"questions/11.md": _q(status="resolved")}, exists=lambda p: True,
            runner=lambda _c: (1, "fail"))] == ["questions.resolved_settler_failed"]),
        ("★ questions.wontfix_and_needs_triage_rejected", lambda:
            [p.code for p in problems({"questions/09.md": _q(status="wontfix")}, exists=lambda p: True)] == ["questions.bad_status"]
            and [p.code for p in problems({"questions/12.md": _q(status="needs-triage")}, exists=lambda p: True)] == ["questions.bad_status"]),
        ("★ questions.depth_one_still_verifies_non_self", lambda: (
            q3 in _resolved_targets_to_verify({q3: _q(status="resolved")}, depth=1)
            and q4 not in _resolved_targets_to_verify(
                {q4: _q(status="resolved", settling={"kind": "command", "steps": [{"argv": ["python3", "zreflect/check_questions.py"]}]})},
                depth=1)
            and q5 not in _resolved_targets_to_verify(
                {q5: _q(status="resolved", settling={"kind": "command", "steps": [{"argv": ["python3", "zreflect/harness.py"]}]})},
                depth=1))),
        ("★ questions.closed_status_table", lambda:
            doc.is_resolved(_q(status="resolved")) is True
            and doc.is_resolved(_q(status="ready-for-human")) is False
            and doc.is_resolved(_q(status="ready-for-agent")) is False),
        ("★ questions.missing_settling",
         lambda: [p.code for p in problems(
             {q4: doc.JSON_HDR_OPEN + '{"status":"ready-for-agent"}\n```\n# 4\n'}, exists=lambda p: True)]
         == ["questions.missing_settling"]),
        ("★ questions.settler_missing",
         lambda: [p.code for p in problems(
             {"questions/08.md": _q(settling={"kind": "command", "steps": [{"argv": ["python3", "zreflect/nope.py"]}]})},
             exists=lambda p: False)]
         == ["questions.settler_missing"]),
        ("★ questions.legacy_markdown_rejected",
         lambda: [p.code for p in problems(
             {"questions/09.md": "# old\n**Status:** resolved\n**Settling:** python3 x.py\n"})]
         == ["questions.bad_header"]),
        ("★ questions.bad_status",
         lambda: [p.code for p in problems(
             {"questions/06.md": _q(status="whatever")}, exists=lambda p: True)]
         == ["questions.bad_status"]),
        ("★ questions.none_without_first_deliverable",
         lambda: [p.code for p in problems(
             {"questions/08.md": _q(settling={"kind": "none"})}, exists=lambda p: False)]
         == ["questions.none_without_first_deliverable"]),
        ("★ questions.missing_status",
         lambda: [p.code for p in problems(
             {"questions/07.md": doc.JSON_HDR_OPEN + '{"settling":{"kind":"command","steps":[{"argv":["python3","-V"]}]}}\n```\n# 7\n'},
             exists=lambda p: True)] == ["questions.missing_status"]),
        ("★ questions.empty",
         lambda: [p.code for p in problems({}, exists=lambda p: True)]
         == ["questions.empty"]),
        ("★ questions.bad_parallel_rejected",
         lambda: [p.code for p in problems(
             {"questions/13.md": _q(parallel="maybe")}, exists=lambda p: True)]
         == ["questions.bad_parallel"]
         and [p.code for p in problems(
             {"questions/14.md": _q(parallel=1)}, exists=lambda p: True)]
         == ["questions.bad_parallel"]
         and [p.code for p in problems(
             {"questions/15.md": _q(cont="yes")}, exists=lambda p: True)]
         == ["questions.bad_parallel"]
         and [p.code for p in problems(
             {"questions/16.md": _q(cont=True, parallel=False)}, exists=lambda p: True)]
         == ["questions.bad_parallel"]),
        ("questions.parallel_pref",
         lambda: _parallel_pref_of(doc.parse_question_record(_q(cont=True))[0], None) is True
         and _parallel_pref_of(doc.parse_question_record(_q(cont=False))[0], None) is False
         and _parallel_pref_of(doc.parse_question_record(_q())[0], None) is None),
        ("★ questions.anchor_checked_before_resolved_exec", _anchor_before_exec_case),
        ("★ questions.json_header_contract", _json_header_cases),
    ]


def _json_header_edge_cases():
    malformed = (doc.JSON_HDR_OPEN
                 + '{"status":"resolved","settling":{"kind":"command","steps":["not-a-dict"]}}\n```\n# bad\n')
    if not _question_is_reentrant(malformed):
        return False
    return [p.code for p in problems({"questions/08.md": malformed, "questions/09.md": malformed}, verify_resolved=True)] == [
        "criteria.exec_position_is_prose", "criteria.exec_position_is_prose",
    ]


def _json_header_cases():
    ok_j = (doc.JSON_HDR_OPEN
            + '{"status":"ready-for-agent","continue":true,"settling":{"kind":"command",'
            + '"steps":[{"argv":["{python}","zreflect/facts.py","--check"]}]}}\n```\n\n# 1: sample\n')
    ok_min = (doc.JSON_HDR_OPEN
              + '{"status":"ready-for-agent","settling":{"kind":"command",'
              + '"steps":[{"argv":["{python}","zreflect/facts.py","--check"]}]}}\n```\n\n# 1b: minimal\n')
    if problems({"questions/01.md": ok_j, "questions/01b.md": ok_min}, exists=lambda _p: True):
        return False
    none_open = (doc.JSON_HDR_OPEN
                 + '{"status":"ready-for-agent","settling":{"kind":"none","first_deliverable":"build it"}}\n```\n# 2\n')
    if problems({"questions/02.md": none_open}, exists=lambda _p: False):
        return False
    none_res = (doc.JSON_HDR_OPEN
                + '{"status":"resolved","settling":{"kind":"none","first_deliverable":"build it"}}\n```\n# 3\n')
    if [p.code for p in problems({"questions/03.md": none_res}, exists=lambda _p: False)] != ["questions.resolved_cannot_be_none"]:
        return False
    dup = doc.JSON_HDR_OPEN + '{"status":"ready-for-agent","status":"resolved"}\n```\n# 4\n'
    if [p.code for p in problems({"questions/04.md": dup}, exists=lambda _p: True)] != ["questions.bad_header"]:
        return False
    bad_miss = (doc.JSON_HDR_OPEN
                + '{"status":"ready-for-agent","settling":{"kind":"command",'
                + '"steps":[{"argv":["{python}","zreflect/missing.py"]}]}}\n```\n# 5\n')
    if [p.code for p in problems({"questions/05.md": bad_miss}, exists=lambda _p: False)] != ["questions.settler_missing"]:
        return False
    if not _json_header_edge_cases():
        return False
    res_ok = (doc.JSON_HDR_OPEN
              + '{"status":"resolved","settling":{"kind":"command",'
              + '"steps":[{"argv":["{python}","-c","raise SystemExit(0)"]}]}}\n```\n# 6\n')
    res_fail = res_ok.replace("SystemExit(0)", "SystemExit(3)")
    return (not problems({"questions/06.md": res_ok}, verify_resolved=True)
            and [p.code for p in problems({"questions/07.md": res_fail}, verify_resolved=True)]
            == ["questions.resolved_settler_failed"])


def _anchor_before_exec_case():
    import tempfile  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as rt:
        os.makedirs(os.path.join(rt, "questions"))
        os.makedirs(os.path.join(rt, "zreflect"))
        marker = os.path.join(rt, "ran.txt")
        with open(os.path.join(rt, "questions", "01.md"), "w", encoding="utf-8") as fh:
            fh.write(_q(status="resolved", settling={
                "kind": "command", "steps": [{"argv": ["python3", "-c", f"open({marker!r},'w').write('x')"]}],
            }))
        with open(os.path.join(rt, "ANCHORS.json"), "w", encoding="utf-8") as fh:
            fh.write('{"schema":2,"repo":"o/r","approver_pub":"PUB","revoked_ids":[],"knobs_sha256":"NONE","local_scripts":{},"questions":{}}\n')
        with patch.dict(os.environ, {knobs.ENV_ROOT: rt}):
            return run(["questions"]) == 1 and not os.path.exists(marker)


if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:], M("gate.title.questions"),
                              _cases, run))
