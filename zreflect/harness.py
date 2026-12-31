#!/usr/bin/env python3
"""Thin runner over `knobs.json` `REFLECT_GATES` (`steps` syntax) and selftests."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import doc  # noqa: E402
import i18n  # noqa: E402
import knobs  # noqa: E402
import steps  # noqa: E402
from i18n import M, fatal, main_selftest_or  # noqa: E402

_MAX_GATE_BULLETS = 5
_MAX_GATE_LINES = 6
_LANG_INVARIANT_MODULES = frozenset({"trust.py", "facts.py"})


def _local_dir(repo: str) -> str:
    return os.path.join(repo, knobs.dir_name("REFLECT_LOCAL_DIR", repo))


def _exempt_modules(root=None) -> set[str]:
    raw_val = (knobs.raw("REFLECT_MEASURE_MODULE", root) or "").strip()
    if not raw_val:
        return set()
    stem = os.path.splitext(raw_val)[0]
    return {raw_val, f"{stem}.py", stem}


def _module_files(repo: str, *, lang_smoke: bool = False) -> tuple[list[str], list[str]]:
    zdir = os.path.join(repo, "zreflect")
    if not os.path.isdir(zdir):
        return [], []
    gate_rels = set(knobs.gate_scripts(repo))
    exempt = _exempt_modules(repo)
    ok_list: list[str] = []
    miss_list: list[str] = []
    for fn in sorted(os.listdir(zdir)):
        if not fn.endswith(".py") or fn == "__init__.py" or fn in exempt:
            continue
        rel = f"zreflect/{fn}"
        if rel in gate_rels:
            continue
        if lang_smoke and fn in _LANG_INVARIANT_MODULES:
            continue
        if doc.file_has_selftest(os.path.join(zdir, fn)):
            ok_list.append(rel)
        else:
            miss_list.append(rel)
    return ok_list, miss_list


def _plugin_files(repo: str) -> list[str]:
    ldir_name = knobs.dir_name("REFLECT_LOCAL_DIR", repo)
    ldir = os.path.join(repo, ldir_name)
    if not os.path.isdir(ldir):
        return []
    gate_rels = set(knobs.gate_scripts(repo))
    out: list[str] = []
    for fn in sorted(os.listdir(ldir)):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        rel = f"{ldir_name}/{fn}"
        if rel not in gate_rels and doc.file_has_selftest(os.path.join(ldir, fn)):
            out.append(rel)
    return out


def _gate_step_problems(base_root: str, entries: list[Any]) -> list[str]:
    out: list[str] = []
    if not entries:
        out.append(str(M("registry.empty_roster")))
        return out
    steps_file = knobs.get("REFLECT_STEPS", base_root)
    fields, cfg_errs = steps.load_config(base_root, steps_file=steps_file)
    if cfg_errs or fields is None:
        return list(cfg_errs)
    out.extend(steps.step_shape_problems(entries, root=base_root, config=fields, steps_file=steps_file))
    for st in entries:
        if not isinstance(st, dict):
            continue
        rel = knobs.step_script_path(st)
        if rel and not os.path.isfile(os.path.join(base_root, rel)):
            out.append(str(M("harness.missing_file", file=rel)))
    return out


def _validated_state(root=None) -> tuple[list[dict[str, Any]], list[str]]:
    import trust  # noqa: PLC0415
    base_root = knobs.repo_root(root)
    probs = [str(i18n.format_issue(p)) for p in knobs.config_problems(base_root)]
    raw_val = knobs._config_data(base_root).get(knobs.GATES_KNOB)
    entries = knobs.gate_list(base_root)
    if isinstance(raw_val, list):
        probs += _gate_step_problems(base_root, raw_val)
    elif not any(isinstance(p, str) and "REFLECT_GATES" in p for p in probs):
        probs += _gate_step_problems(base_root, entries)
    if trust.seal_exists() or os.path.isfile(os.path.join(knobs.zdir(), "trust.py")):
        probs += [str(p) for p in trust.verify_problems()]
    probs += [str(p) for p in trust.check_knobs_anchor(root=base_root)]
    return entries, probs


def _run_step_cmd_diag(
    step_dict: dict[str, Any], *, cwd: str, root=None, timeout_knob="REFLECT_HARNESS_TIMEOUT",
) -> tuple[int | None, str, str]:
    eff_root = root or cwd
    timeout = knobs.positive_number(timeout_knob, eff_root)[0]
    max_depth = knobs.positive_int("REFLECT_MAX_DEPTH", default=steps.MAX_DEPTH, root=eff_root)[0]
    steps_file = knobs.get("REFLECT_STEPS", eff_root)
    return steps.run_step_diag(
        step_dict, timeout=timeout, cwd=cwd, root=eff_root, steps_file=steps_file, max_depth=max_depth,
    )


def _run_step_cmd(
    step_dict: dict[str, Any], *, cwd: str, root=None, timeout_knob="REFLECT_HARNESS_TIMEOUT",
) -> tuple[int | None, str]:
    rc, out, diag = _run_step_cmd_diag(step_dict, cwd=cwd, root=root, timeout_knob=timeout_knob)
    if diag:
        sys.stderr.write(f"{diag}\n")
        sys.stderr.flush()
    return rc, out


def _format_gate_output(text: str) -> list[str]:
    lines = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
    shown = lines[:_MAX_GATE_LINES]
    out = ["      " + ln for ln in shown]
    if len(lines) > _MAX_GATE_LINES:
        out.append("      " + str(M("registry.more_items", count=len(lines) - _MAX_GATE_LINES)))
    return out


def _emit_phase_group(files: list[str], maker, fail_out: dict[str, str]) -> None:
    for f in files:
        print(maker(f))
        for ln in _format_gate_output(fail_out.get(f) or ""):
            print(ln)


def _off_policy_error(off_list: list[str], *, root=None):
    declared_off = {os.path.basename(s) for s in knobs.get_list("REFLECT_OFF_GATES", root)}
    undeclared_off = [f for f in off_list if os.path.basename(f) not in declared_off]
    if undeclared_off:
        return M("registry.pluggable_off_undeclared", files=", ".join(undeclared_off))
    return None


def _emit_run_result(phase: str, res: dict[str, Any], *, root=None) -> int:
    print(M("registry.phase_summary", phase=phase, ran=res["ran"], off=res["off"],
            failed=res["failed"], fatal=res.get("fatal", 0), error=res.get("error", 0)))
    fail_out = res.get("fail_out", {})
    _emit_phase_group(res["fail_list"], lambda f: M("registry.phase_failed", file=f), fail_out)
    _emit_phase_group(res.get("fatal_list", ()), lambda f: M("registry.phase_fatal", file=f), fail_out)
    _emit_phase_group(res.get("error_list", ()), lambda f: M("registry.phase_error", file=f), fail_out)
    if res["off_list"]:
        print(M("registry.phase_off_list", count=len(res["off_list"]),
                files=", ".join(res["off_list"])))
        off_err = _off_policy_error(res["off_list"], root=root)
        if off_err is not None:
            print(off_err)
            return 1
    if res["skipped"]:
        print(M("registry.phase_skip_list", count=len(res["skip_list"]),
                files=", ".join(res["skip_list"])))
        print(M("registry.phase_skipped_fail", count=res["skipped"],
                files=", ".join(res["skip_list"])))
        return 1
    if res["error"]:
        return 2
    if res["fatal"]:
        return 2
    return 1 if res["failed"] else 0


def _record_ok_gate(res: dict[str, Any], f: str, out: str) -> None:
    hits = i18n.scan(out or "")
    kinds = {k for _i, k, _ln in hits}
    if "skip" in kinds:
        res["skipped"] += 1
        res["skip_list"].append(f)
    elif "off" in kinds:
        res["off"] += 1
        res["off_list"].append(f)
    else:
        res["ran"] += 1


def _record_gate_result(res: dict[str, Any], f: str, rc: int | None, out: str) -> None:
    if rc == 0:
        _record_ok_gate(res, f, out)
        return
    if rc is None or rc < 0 or rc > 2:
        res["error"] += 1
        res["error_list"].append(f)
    elif rc == 2:
        res["fatal"] += 1
        res["fatal_list"].append(f)
    else:
        res["failed"] += 1
        res["fail_list"].append(f)
    text = out or ""
    prev = res["fail_out"].get(f)
    if prev and text:
        res["fail_out"][f] = f"{prev.rstrip()}\n{text}"
    elif prev is None or text:
        res["fail_out"][f] = text


def _label_of(item: Any) -> str:
    if isinstance(item, dict):
        if isinstance(item.get("file"), str):
            return item["file"]
        rel = knobs.step_script_path(item)
        if rel:
            return rel
        argv = item.get("argv")
        return " ".join(argv) if isinstance(argv, list) else str(item)
    return str(item)


def _step_of(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return item
    return {"argv": [sys.executable, _label_of(item)]}


def _continue_flag(item: Any, default_parallel: bool) -> bool:
    if isinstance(item, dict) and isinstance(item.get("continue"), bool):
        return bool(item.get("continue"))
    return default_parallel


def run_phase(entries: list[Any], runner=None, repo_root=None) -> dict[str, Any]:
    """Run entries in strict declaration order; `"continue": True` spawns asynchronously until the next barrier."""
    eff_root = knobs.repo_root(repo_root)
    res: dict[str, Any] = {
        "ran": 0, "off": 0, "skipped": 0, "failed": 0, "fatal": 0, "error": 0,
        "off_list": [], "skip_list": [], "fail_list": [], "fatal_list": [],
        "error_list": [], "fail_out": {},
    }

    def _exec(item) -> tuple[int | None, str, str]:
        if runner is not None:
            rc, out = runner(_label_of(item))
            return rc, out, ""
        return _run_step_cmd_diag(_step_of(item), cwd=eff_root, root=eff_root)

    outputs = steps.run_owners(entries, _exec, continue_of=lambda item: _continue_flag(item, False))
    for item, (rc, out, diag) in zip(entries, outputs, strict=True):
        if diag:
            sys.stderr.write(f"{diag}\n")
            sys.stderr.flush()
        _record_gate_result(res, _label_of(item), rc, out)
    return res


def _tail(text: str, n: int = 5) -> list[str]:
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return lines[-n:] if lines else []


def _run_selftest_target(repo: str, rel: str, *, check_advert: bool = False) -> tuple[bool, list[str]]:
    f = os.path.join(repo, rel)
    if not os.path.isfile(f):
        return False, [str(M("harness.missing_file", file=rel))]
    if check_advert and not doc.file_has_selftest(f):
        return False, [str(M("harness.no_selftest_entry", file=rel))]
    rc, out = _run_step_cmd(
        {"argv": [sys.executable, f, "--selftest"]},
        cwd=repo,
        root=repo,
        timeout_knob="REFLECT_HARNESS_TIMEOUT",
    )
    if rc != 0:
        return False, [str(M("harness.selftest_failed", file=rel))] + ["      " + ln for ln in _tail(out)]
    if not any(i18n.is_summary(ln) for ln in (out or "").splitlines()):
        return False, [str(M("harness.no_machine_summary", file=rel))]
    last = _tail(out, 1)
    summary = last[0].strip("= ") if last else ""
    return True, [str(M("harness.gate_ok", file=rel, summary=summary))]


def _format_results(empty_msg: object, results: list[tuple[bool, list[str]]]) -> tuple[bool, list[str]]:
    if not results:
        return False, [str(empty_msg)]
    lines: list[str] = []
    ok = True
    for passed, msg_lines in results:
        if not passed:
            ok = False
        lines.extend(msg_lines)
    return ok, lines


def _run_group(repo: str, targets: list[str], *,
               check_advert: bool = False, empty_msg: object) -> tuple[bool, list[str]]:
    results = steps.run_owners(
        targets,
        lambda rel: _run_selftest_target(repo, rel, check_advert=check_advert),
        continue_of=lambda _rel: False,
    )
    return _format_results(empty_msg, results)


def _gate_continue_map(repo: str) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for st in knobs.gate_list(repo):
        rel = knobs.step_script_path(st)
        if rel:
            val = st.get("continue") is True
            out[rel] = val if rel not in out else (out[rel] and val)
    return out


def run_gates(repo: str, listing: list[str] | None = None) -> tuple[bool, int, int, list[str]]:
    """Run selftests for scheduled gates in `REFLECT_GATES` (or explicit `listing`)."""
    targets = knobs.gate_scripts(repo) if listing is None else list(listing)
    cmap = _gate_continue_map(repo)
    results = steps.run_owners(
        targets,
        lambda rel: _run_selftest_target(repo, rel, check_advert=True),
        continue_of=lambda rel: cmap.get(rel, False),
    )
    n = len(results)
    bad = sum(0 if passed else 1 for passed, _ in results)
    if n == 0:
        return False, 0, 1, [str(M("harness.no_gates_found"))]
    lines = [ln for _p, msg_lines in results for ln in msg_lines]
    if bad:
        lines.append(str(M("harness.some_failed", count=n, bad=bad)))
    else:
        lines.append(str(M("harness.all_can_red", count=n)))
    return bad == 0, n, bad, lines


def run_plugins(repo: str) -> tuple[bool, list[str]]:
    plugins = _plugin_files(repo)
    if not plugins:
        return True, [str(M("harness.no_plugins"))]
    return _run_group(repo, plugins, empty_msg=M("harness.no_plugins"))


def run_modules(repo: str, *, lang_smoke: bool = False) -> tuple[bool, list[str]]:
    ok_list, miss_list = _module_files(repo, lang_smoke=lang_smoke)
    if miss_list:
        return False, [str(M("harness.no_selftest_entry", file=m)) for m in miss_list]
    return _run_group(repo, ok_list, empty_msg=M("harness.no_modules_found"))


def _section(heading: object, runner) -> int:
    print(heading)
    ok, lines = runner()
    for ln in lines:
        print(ln)
    return 0 if ok else 1


def _run_all_sections(repo: str, *, lang_smoke: bool = False) -> int:
    rc_g = _section(M("harness.heading"), lambda: run_gates(repo)[::3])
    rc_p = _section(M("harness.plugins_heading"), lambda: run_plugins(repo))
    rc_m = _section(M("harness.modules_heading"), lambda: run_modules(repo, lang_smoke=lang_smoke))
    return max(rc_g, rc_p, rc_m)


def _smoke_rc(rc: int | None) -> int:
    if rc == 0:
        return 0
    return 2 if rc is None or rc < 0 or rc >= 2 else 1


def run_lang_smoke_all(repo: str) -> int:
    """Run `--lang-smoke` for every installed language pack via `steps.run_owners`."""
    langs = i18n.installed_langs()
    if not langs:
        return fatal(M("knobs.pack_sync_empty", pack_dir=i18n.pack_dir()))
    script = os.path.join(repo, "zreflect", "harness.py")
    if not os.path.isfile(script):
        script = os.path.abspath(__file__)

    def _one_lang(lang: str) -> tuple[str, int | None, str]:
        code = (
            "import os, sys; "
            "os.environ['REFLECT_LANG']=sys.argv[1]; "
            f"os.environ[{knobs.ENV_ROOT!r}]=sys.argv[3]; "
            "sys.path.insert(0, os.path.dirname(sys.argv[2])); "
            "import harness, i18n; "
            "rc=i18n.activate_or_fatal(); "
            "sys.exit(rc) if rc else sys.exit(harness.main(['--lang-smoke']))"
        )
        rc, out = _run_step_cmd(
            {"argv": [sys.executable, "-c", code, lang, script, repo]},
            cwd=repo,
            root=repo,
            timeout_knob="REFLECT_HARNESS_TIMEOUT",
        )
        return lang, rc, out

    rc_max = 0
    for lang, rc, out in steps.run_owners(langs, _one_lang, default_parallel=True):
        if rc != 0:
            print(i18n.emit("fail", f"lang-smoke:{lang} (rc={rc})"))
            for ln in _tail(out, 8):
                print(f"      {ln}")
            rc_max = max(rc_max, _smoke_rc(rc))
        else:
            print(i18n.emit("pass", f"lang-smoke:{lang}"))
    return rc_max


def _main_run_all(*, root=None, runner=None) -> int:
    entries, probs = _validated_state(root)
    if probs:
        for p in probs:
            print(f"  · {p}", file=sys.stderr)
        return 1
    return _emit_run_result("gates", run_phase(entries, runner=runner, repo_root=root), root=root)


def _main_gates(root=None, *, as_json: bool = False) -> int:
    entries, probs = _validated_state(root)
    for x in probs:
        print(f"  · {x}", file=sys.stderr)
    if probs:
        return fatal(M("registry.roster_problems", count=len(probs)))
    if as_json:
        print(json.dumps(entries, indent=2, ensure_ascii=False))
        return 0
    for st in entries:
        rel = knobs.step_script_path(st) or " ".join(st.get("argv") or ())
        print(rel)
    return 0


def _main_selftest_mods(root=None) -> int:
    base = knobs.repo_root(root)
    ok, miss = _module_files(base)
    for m in miss:
        print(M("registry.selftest_no_entry_cli", file=m), file=sys.stderr)
    if miss or not ok:
        if not ok and not miss:
            print(M("harness.no_modules_found"), file=sys.stderr)
        return 1
    print("\n".join(ok))
    return 0


_KNOWN_FLAGS = frozenset({
    "--run-all", "--selftest-modules",
    "--gates", "--json", "--lang-smoke", "--lang-smoke-all", "--selftest",
})


def _unknown_flag(argv: list[str]) -> str | None:
    for tok in argv:
        if tok.startswith("-") and tok not in _KNOWN_FLAGS:
            return tok
    return None


def main(argv: list[str]) -> int:
    bad = _unknown_flag(argv)
    if bad is not None:
        return fatal(M("registry.unknown_flag", flag=bad))
    if "--json" in argv and "--gates" not in argv:
        return fatal(M("registry.unknown_flag", flag="--json"))
    repo = knobs.repo_root()
    simple = {
        "--run-all": lambda: _main_run_all(root=repo),
        "--gates": lambda: _main_gates(root=repo, as_json="--json" in argv),
        "--selftest-modules": lambda: _main_selftest_mods(root=repo),
        "--lang-smoke-all": lambda: run_lang_smoke_all(repo),
    }
    for flag, fn in simple.items():
        if flag in argv:
            return fn()
    return _run_all_sections(repo, lang_smoke="--lang-smoke" in argv)


def _fixture(files: dict[str, str], gates_cfg: list[dict[str, Any]] | None = None):
    d = tempfile.mkdtemp()
    zd = os.path.join(d, "zreflect")
    os.makedirs(zd)
    for rel, body in files.items():
        fp = os.path.join(d, rel)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write(body)
    if gates_cfg is not None:
        with open(os.path.join(d, "knobs.json"), "w", encoding="utf-8") as fh:
            json.dump({"REFLECT_GATES": gates_cfg}, fh)
    return d


def _t_good() -> bool:
    d = _fixture(
        {"zreflect/check_ok.py": 'import sys\nif "--selftest" in sys.argv:\n    print("=== 1 PASS / 0 FAIL ===")\n'},
        [{"argv": ["{python}", "zreflect/check_ok.py"], "continue": True}],
    )
    try:
        ok, n, bad, _ = run_gates(d)
        return ok and n == 1 and bad == 0
    finally:
        shutil.rmtree(d, True)


def _t_no_selftest() -> bool:
    d = _fixture(
        {"zreflect/check_bare.py": "print('hi')\n"},
        [{"argv": ["{python}", "zreflect/check_bare.py"]}],
    )
    try:
        ok, n, bad, lines = run_gates(d)
        want = str(M("harness.no_selftest_entry", file="zreflect/check_bare.py"))
        return (not ok) and n == 1 and bad == 1 and want in lines
    finally:
        shutil.rmtree(d, True)


def _t_cannot_go_red() -> bool:
    d = _fixture(
        {"zreflect/check_red.py": 'import sys\nif "--selftest" in sys.argv:\n    print("=== 0 PASS / 1 FAIL ===")\n    sys.exit(1)\n'},
        [{"argv": ["{python}", "zreflect/check_red.py"]}],
    )
    try:
        ok, n, bad, _ = run_gates(d)
        return (not ok) and n == 1 and bad == 1
    finally:
        shutil.rmtree(d, True)


def _t_no_summary() -> bool:
    d = _fixture(
        {"zreflect/check_ns.py": 'import sys\nif "--selftest" in sys.argv:\n    print("done")\n'},
        [{"argv": ["{python}", "zreflect/check_ns.py"]}],
    )
    try:
        ok, _n, bad, lines = run_gates(d)
        want = str(M("harness.no_machine_summary", file="zreflect/check_ns.py"))
        return (not ok) and bad == 1 and want in lines
    finally:
        shutil.rmtree(d, True)


def _t_missing_and_empty() -> bool:
    d1 = _fixture({}, [{"argv": ["{python}", "zreflect/check_gone.py"]}])
    d2 = _fixture({}, [])
    try:
        return (not run_gates(d1)[0]) and (not run_gates(d2)[0]) and run_plugins(d2)[0]
    finally:
        shutil.rmtree(d1, True)
        shutil.rmtree(d2, True)


def _t_off_and_skip_policy() -> bool:
    d = _fixture({}, [{"argv": ["{python}", "zreflect/check_a.py"]}])
    try:
        undecl = _off_policy_error(["zreflect/check_a.py"], root=d)
        ph = run_phase(["s.py"], runner=lambda _f: (0, "ok\nSKIP: hidden\n"))
        return undecl is not None and ph["skipped"] == 1 and ph["ran"] == 0
    finally:
        shutil.rmtree(d, True)


def _t_continue_map_and_validation() -> bool:
    d = _fixture(
        {},
        [
            {"argv": ["{python}", "zreflect/check_a.py"], "continue": True},
            {"argv": ["{python}", "zreflect/check_a.py"]},
            {"argv": ["{python}", "zreflect/check_b.py"], "continue": True},
        ],
    )
    d_bad = _fixture({}, [{"argv": "not-a-list"}])
    try:
        cmap = _gate_continue_map(d)
        _, probs = _validated_state(d_bad)
        return (
            cmap == {"zreflect/check_a.py": False, "zreflect/check_b.py": True}
            and _step_of({"argv": "not-a-list"}) == {"argv": "not-a-list"}
            and any("step 1" in p for p in probs)
        )
    finally:
        shutil.rmtree(d, True)
        shutil.rmtree(d_bad, True)


def _t_diag_order_and_fail_out() -> bool:
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    import time  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415

    def _fake_diag(step_dict: dict[str, Any], **_kw: Any) -> tuple[int | None, str, str]:
        label = step_dict["argv"][-1]
        if label == "first":
            time.sleep(0.05)
        return 1, f"out-{label}", f"diag-{label}"

    err_buf = io.StringIO()
    with patch.object(sys.modules[__name__], "_run_step_cmd_diag", side_effect=_fake_diag), \
            contextlib.redirect_stderr(err_buf):
        ph = run_phase([
            {"argv": ["x", "first"], "continue": True},
            {"argv": ["x", "second"], "continue": True},
            {"argv": ["x", "first"]},
        ])
    diag_lines = err_buf.getvalue().splitlines()
    return (
        diag_lines == ["diag-first", "diag-second", "diag-first"]
        and ph["failed"] == 3
        and ph["fail_out"].get("x first") == "out-first\nout-first"
        and _smoke_rc(3) == 2
        and _smoke_rc(-9) == 2
        and _smoke_rc(1) == 1
    )


def _t_lang_inv_skipped() -> bool:
    d = _fixture(
        {
            "zreflect/trust.py": 'import sys\nif "--selftest" in sys.argv: pass\n',
            "zreflect/doc.py": 'import sys\nif "--selftest" in sys.argv: pass\n',
        },
        [],
    )
    try:
        full, miss = _module_files(d, lang_smoke=False)
        smoke, _ = _module_files(d, lang_smoke=True)
        return not miss and "zreflect/trust.py" in full and "zreflect/trust.py" not in smoke and "zreflect/doc.py" in smoke
    finally:
        shutil.rmtree(d, True)


def _t_gates_json() -> bool:
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    from unittest.mock import patch  # noqa: PLC0415

    sample = [
        {"argv": ["{python}", "zreflect/check_a.py"], "continue": True},
        {"argv": ["{python}", "zreflect/check_b.py"]},
    ]
    out_ok, out_bad, err_buf = io.StringIO(), io.StringIO(), io.StringIO()
    with patch.object(sys.modules[__name__], "_validated_state", return_value=(sample, [])), \
            contextlib.redirect_stdout(out_ok), contextlib.redirect_stderr(err_buf):
        rc_ok = main(["--gates", "--json"])
        rc_bad = main(["--json"])
        rc_combo = main(["--run-all", "--json"])
    with patch.object(sys.modules[__name__], "_validated_state", return_value=([], ["bad"])), \
            contextlib.redirect_stdout(out_bad), contextlib.redirect_stderr(err_buf):
        rc_fail = main(["--gates", "--json"])
    return (
        rc_ok == 0
        and json.loads(out_ok.getvalue()) == sample
        and rc_bad == 2
        and rc_combo == 2
        and rc_fail == 2
        and out_bad.getvalue() == ""
    )


def _cases():
    return [
        ("harness.good_gate_is_green", _t_good),
        ("★ harness.gate_without_selftest_entry_is_red", _t_no_selftest),
        ("★ harness.gate_that_cannot_go_red_is_red", _t_cannot_go_red),
        ("★ harness.gate_without_summary_is_red", _t_no_summary),
        ("★ harness.missing_and_empty_is_red", _t_missing_and_empty),
        ("★ harness.off_policy_and_skip_rejected", _t_off_and_skip_policy),
        ("★ harness.continue_map_and_malformed_dict", _t_continue_map_and_validation),
        ("★ harness.diag_order_and_fail_out_collision", _t_diag_order_and_fail_out),
        ("★ harness.lang_invariant_skipped_in_smoke", _t_lang_inv_skipped),
        ("★ harness.gates_json_contract", _t_gates_json),
        ("★ harness.bad_flags_rejected",
         lambda: main(["--run"]) == 2 and main(["--run", "commit"]) == 2 and main(["--run-changed"]) == 2),
    ]


if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:], M("gate.title.harness"), _cases, main))
