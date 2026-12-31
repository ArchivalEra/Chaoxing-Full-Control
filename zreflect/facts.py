#!/usr/bin/env python3
"""Facts ledger, write guards, and CLI."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import doc  # noqa: E402
import knobs  # noqa: E402
import steps as steps_mod  # noqa: E402
from i18n import M, Message, fatal, fatal_exit, main_selftest_or  # noqa: E402

_PROTECTED = ("value", "steps", "kind")


class Unreadable(RuntimeError):
    """Ledger exists on disk but could not be read or parsed."""


def load(path):
    """Load JSON ledger at `path`; raise `Unreadable` on I/O or decode failure."""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as e:
        raise Unreadable(path, e) from e


def load_or_fatal(path):
    """Load ledger at `path` or abort with `FATAL:` rc=2."""
    try:
        return load(path)
    except Unreadable as e:
        cause = e.args[1] if len(e.args) > 1 else e
        fatal_exit(M("ledger.unreadable_gate", name=path, error=cause))


def facts_of(ledger):
    """Extract facts dict from a `{"facts": {...}}` ledger object."""
    if not isinstance(ledger, dict) or not isinstance(ledger.get("facts"), dict):
        raise TypeError("ledger must be {'facts': {...}}")
    return ledger["facts"]


def value_of(entry):
    """Extract `value` from a structured ledger fact dict."""
    if not isinstance(entry, dict) or "value" not in entry:
        raise TypeError("fact entry must be a dict containing 'value'")
    return entry["value"]


def short_value(v, n=24):
    """Format a scalar compactly (16 chars for 64-char hashes, `n` chars otherwise)."""
    s = v if isinstance(v, str) else str(v)
    if len(s) == 64:
        return s[:16] + "..."
    return s if len(s) <= n else s[:n] + "..."


def dropped_keys(old_facts, new_facts):
    """Sorted list of keys present in `old_facts` but missing from `new_facts`."""
    return sorted(set(old_facts or {}) - set(new_facts or {}))


def _field_val(entry, fld):
    if not isinstance(entry, dict):
        raise TypeError("fact entry must be a dict")
    return entry.get(fld)


def _first_diff(old_e, new_e):
    for fld in _PROTECTED:
        o, n = _field_val(old_e, fld), _field_val(new_e, fld)
        if o != n:
            return (o, n) if fld == "value" else (f"{fld}:{o}", f"{fld}:{n}")
    return None


def changed_keys(old_facts, new_facts):
    """List `(key, old, new)` for keys whose protected fields changed."""
    olds = old_facts or {}
    out = []
    for k, nv in sorted((new_facts or {}).items()):
        if k in olds:
            diff = _first_diff(olds[k], nv)
            if diff is not None:
                out.append((k, diff[0], diff[1]))
    return out


def _validate_fact_args(steps):
    if steps is None or doc.steps_shape_problems(steps):
        fatal_exit(M("ledger.shape_incomplete", name="steps"))


def fact(value, *, steps=None):
    """Build a ledger fact dict with `value` and structured `steps`."""
    _validate_fact_args(steps)
    return {"value": value, "steps": [dict(s) for s in steps]}


def _git_ignored_flag(path):
    import trust  # noqa: PLC0415
    r = trust._git_run(knobs.repo_root(), "check-ignore", "-q", path)
    if r is None:
        return None
    if r.returncode == 0:
        return True
    return False if r.returncode == 1 else None


def write_target_problems(path, ignored=None):
    """Check whether ledger write target `path` is gitignored (`(fatal_msg, warn_msg)`)."""
    ig = _git_ignored_flag(path) if ignored is None else ignored
    if ig is True:
        return M("guard.write_target_gitignored", path=path), None
    if ig is None:
        return None, M("guard.write_target_no_git")
    return None, None


def accepted_keys(argv):
    """Parse `--accept-changes[=k1,k2]` into `None` (all), `set`, or `False` (none)."""
    for a in argv or []:
        if a == "--accept-changes":
            return None
        if a.startswith("--accept-changes="):
            return {k.strip() for k in a.split("=", 1)[1].split(",") if k.strip()}
    return False


def _remaining_changed(changed, accepted):
    if accepted is None:
        return []
    if accepted is False:
        return list(changed)
    return [c for c in changed if c[0] not in accepted]


def decide(old_facts, new_facts, accepted=False, allow_drop=False):
    """Evaluate drop and change guards; return `('write'|'refuse', problems, notes)`."""
    notes: dict[str, list[Message]] = {"err": [], "out": []}
    dropped = dropped_keys(old_facts, new_facts)
    if dropped and not allow_drop:
        return "refuse", [M("guard.refuse_dropped", count=len(dropped), keys=", ".join(dropped)),
                          M("guard.refuse_dropped_advice")], notes
    if dropped:
        notes["err"].append(M("guard.note_allow_drop", count=len(dropped),
                              keys=", ".join(dropped)))
    changed = changed_keys(old_facts, new_facts)
    remaining = _remaining_changed(changed, accepted)
    if remaining:
        probs = [M("guard.refuse_changed", count=len(remaining))] + [
            M("guard.changed_row", key=k, before=short_value(o), after=short_value(n))
            for k, o, n in remaining]
        if accepted:
            probs.append(M("guard.accepted_boundary", accepted=len(changed) - len(remaining),
                           keys=", ".join(sorted(accepted))))
        return "refuse", probs + [M("guard.refuse_changed_advice")], notes
    if changed:
        notes["out"].append(M("guard.note_accept_changes", count=len(changed)))
        notes["out"] += [M("guard.changed_row", key=k, before=short_value(o),
                           after=short_value(n)) for k, o, n in changed]
    if not new_facts:
        return "refuse", [M("guard.empty_ledger")], notes
    return "write", [], notes


def _display_replay(entry):
    steps = entry.get("steps")
    if isinstance(steps, list) and not doc.steps_shape_problems(steps):
        return doc.format_steps_display(steps)
    return "?"


def _out():
    return knobs.repo(knobs.get("REFLECT_FACTS"))


def count_files(root, suffix):
    """Count files ending in `suffix` under `root` (skipping `.git`)."""
    n = 0
    for _dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        n += sum(1 for f in filenames if f.endswith(suffix))
    return n


def count_lines(root, suffix):
    """Total line count across files ending in `suffix` under `root`."""
    total = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for name in sorted(filenames):
            if not name.endswith(suffix):
                continue
            try:
                with open(os.path.join(dirpath, name),
                          encoding="utf-8", errors="replace") as fh:
                    total += sum(1 for _ in fh)
            except OSError:
                continue
    return total


def count_md_lines(root):
    """Total Markdown lines across `*.md` files under `root`."""
    return count_lines(root, ".md")


def _load_measure_module(mod_name, search_dirs):
    added: list[str] = []
    try:
        for d in search_dirs:
            p = os.path.join(d, mod_name + ".py")
            if os.path.isfile(p):
                if d not in sys.path:
                    sys.path.insert(0, d)
                    added.append(d)
                spec = importlib.util.spec_from_file_location(mod_name, p)
                if spec is None or spec.loader is None:
                    raise ImportError(f"cannot load {mod_name} from {p}")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
        return __import__(mod_name)
    finally:
        for d in added:
            if d in sys.path:
                sys.path.remove(d)


def _measure():
    if not knobs.is_set("REFLECT_MEASURE_MODULE"):
        return {}
    mod_name = (knobs.raw("REFLECT_MEASURE_MODULE") or "").strip()
    base = knobs.repo_root()
    local_dir = os.path.join(base, knobs.dir_name("REFLECT_LOCAL_DIR", base))
    rz = os.path.join(base, "zreflect")
    try:
        _m = _load_measure_module(mod_name, (local_dir, rz))
        fn = getattr(_m, "measure")   # noqa: B009
    except Exception as e:                            # noqa: BLE001
        fatal_exit(M("facts.measure_module_unusable", module=mod_name,
                     error=repr(e), hint=M("facts.measure_module_where")))
    return fn()


def _write_ledger_doc(out, facts):
    payload = {"facts": facts}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=1, ensure_ascii=False)
        fh.write("\n")


def _write_guarded(out, old, facts, argv, accept_all=False):
    accepted = None if accept_all else accepted_keys(argv)
    verdict, probs, notes = decide(old, facts, accepted=accepted, allow_drop="--allow-drop" in argv)
    for x in notes["err"]:
        print("WARN: %s" % x, file=sys.stderr)
    for x in notes["out"]:
        print(x)
    if verdict == "refuse":
        for x in probs:
            fatal(x)
        return 2
    fatal_w, warn_w = write_target_problems(out)
    if warn_w:
        print("WARN: %s" % warn_w, file=sys.stderr)
    if fatal_w:
        return fatal(fatal_w)
    _write_ledger_doc(out, facts)
    return 0


def _collect_facts():
    facts = _measure()
    if not isinstance(facts, dict):
        return None
    if not facts and knobs.is_set("REFLECT_MEASURE_MODULE"):
        return None
    return facts


def measure(argv):
    """Run measurement collector, check guards, and write ledger (no-op when no collector configured)."""
    if not knobs.is_set("REFLECT_MEASURE_MODULE"):
        return 0
    facts = _collect_facts()
    if facts is None or not facts:
        return fatal(M("guard.empty_ledger"))
    bad = sorted(k for k, v in facts.items()
                 if not (isinstance(v, dict) and "value" in v
                         and isinstance(v.get("steps"), list)
                         and not doc.steps_shape_problems(v["steps"])))
    if bad:
        return fatal(M("facts.measure_bad_shape", count=len(bad),
                       keys=", ".join(bad[:6]), hint=M("facts.measure_shape_hint")))
    out = _out()
    old = facts_of(load_or_fatal(out)) if os.path.exists(out) else {}
    if _write_guarded(out, old, facts, argv):
        return 2
    print(M("facts.measure_written", path=os.path.relpath(out, knobs.repo_root()), count=len(facts)))
    for k, v in sorted(facts.items()):
        print("  %-20s %s" % (k, v["value"]))
    return 0


def facts_with_principles(led, include_principles=True):
    """Return `(entries, rule_keys)` from ledger and active rules."""
    entries = facts_of(led)
    rules = doc.facts_of_rules()
    return ({**entries, **rules} if include_principles else entries), set(rules)


def get_value(led, key):
    """Return `(found?, value_or_error_message)` across ledger and active principles."""
    f, _ = facts_with_principles(led)
    if key not in f:
        return False, M("facts.unknown_key", key=key,
                        existing=", ".join(sorted(f)) or M("facts.none"))
    return True, value_of(f[key])


def _load_or_die():
    out = _out()
    if not os.path.exists(out):
        fatal_exit(M("facts.no_ledger_yet", name=os.path.basename(out),
                     path=os.path.relpath(out, knobs.repo_root())))
    return load_or_fatal(out)


def cmd_get(argv):
    if len(argv) < 2:
        return fatal(M("facts.get_needs_key"))
    ok, v = get_value(_load_or_die(), argv[1])
    if not ok:
        return fatal(v)
    print(v)
    return 0


def _default_gates_config():
    return [
        {"argv": ["{python}", "zreflect/check_facts.py"], "continue": True},
        {"argv": ["{python}", "zreflect/check_i18n.py"], "continue": True},
        {"argv": ["{python}", "zreflect/check_readme_sync.py"], "continue": True},
        {"argv": ["{python}", "zreflect/check_secrets.py"], "continue": True},
        {"argv": ["{python}", "zreflect/check_snapshots.py"], "continue": True},
        {"argv": ["{python}", "zreflect/check_stale.py"], "continue": True},
        {"argv": ["{python}", "zreflect/check_facts_replay.py"]},
        {"argv": ["{python}", "zreflect/check_questions.py"]},
        {"argv": ["{python}", "zreflect/check_history.py"], "continue": True},
        {"argv": ["{python}", "zreflect/doctor.py"]},
    ]


def _init_skeleton(root):
    default_readme = knobs.default("REFLECT_READMES").split(",")[0].strip()
    readme_name = (knobs.get_list("REFLECT_READMES", root, empty_means_off=True) or [default_readme])[0]
    default_doc = knobs.default("REFLECT_DOCS").split(",")[0].strip()
    doc_name = (knobs.get_list("REFLECT_DOCS", root) or [default_doc])[0]
    facts_name = knobs.get("REFLECT_FACTS", root)
    prin_path = knobs.repo_path("REFLECT_PRINCIPLES", root)
    try:
        prin_rel = os.path.relpath(prin_path, root).replace(os.sep, "/") if prin_path else knobs.default("REFLECT_PRINCIPLES")
    except ValueError:
        prin_rel = prin_path or knobs.default("REFLECT_PRINCIPLES")
    sk = {
        knobs.get("REFLECT_SECRETS", root): json.dumps({
            "paths": ["."],
            "ignore_paths": [],
            "allow": [],
        }, indent=2) + "\n",
        readme_name: ("# " + os.path.basename(root) + "\n\n"
                      "> Project documentation.\n"),
        doc_name: (f"# {doc_name}\n\nRouting only. Rules live in `zreflect/doc.py` / `{prin_rel}`; "
                   f"measured state lives in `{facts_name}`.\n\n```bash\n"
                   "python3 zreflect/harness.py --run-all\npython3 zreflect/harness.py\n```\n"),
        knobs.CONFIG_NAME: json.dumps({
            "REFLECT_GATES": _default_gates_config(),
            "REFLECT_OFF_GATES": "doctor.py",
        }, indent=2) + "\n",
    }
    history_name = knobs.get_optional("REFLECT_HISTORY", root)
    if history_name and not os.path.isdir(os.path.join(root, history_name)):
        sk[history_name] = ("# " + history_name + "\n\n"
                            "> Append-only provenance narrative (kept off every scan surface).\n\n"
                            "## Entries\n")
    return sk


def _create_missing(root, files):
    created: list[str] = []
    kept: list[str] = []
    for name, body in files.items():
        p = os.path.join(root, name)
        (kept if os.path.exists(p) else created).append(name)
        if not os.path.exists(p):
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(body)
    return created, kept


def _init_questions_dir(root):
    qdir = knobs.repo_path("REFLECT_QUESTIONS", root)
    if not qdir:
        return
    if not os.path.isdir(qdir):
        os.makedirs(qdir, exist_ok=True)
        print(str(M("facts.init_created", name=knobs.dir_name("REFLECT_QUESTIONS", root) + "/")))
    if [n for n in os.listdir(qdir) if n.endswith(".md")]:
        return
    with open(os.path.join(qdir, "01-example.md"), "w", encoding="utf-8") as fh:
        fh.write("```json\n"
                 "{\n"
                 '  "status": "resolved",\n'
                 '  "settling": {\n'
                 '    "kind": "command",\n'
                 '    "steps": [{"argv": ["python3", "-c", "raise SystemExit(0)"]}]\n'
                 "  }\n"
                 "}\n"
                 "```\n\n"
                 "# Example open question\n\n"
                 "Template open question (replace or add new `NN-slug.md` files as needed).\n")


def _init_anchors_if_configured(root, trust):
    if os.path.exists(os.path.join(root, trust.ANCHORS_FILE)):
        return
    if trust.load_system_pub("signing_pub.pem"):
        if trust.init_anchors(root) == 0:
            print(str(M("facts.init_created", name=trust.ANCHORS_FILE)))
        return
    sys_pub = os.path.join(trust.default_system_pub_dir(), "signing_pub.pem")
    print(str(M("facts.init_anchors_skipped", anchors=trust.ANCHORS_FILE, pub=sys_pub)))


def cmd_init(argv):
    _ = argv
    root = knobs.repo_root()
    created, kept = _create_missing(root, _init_skeleton(root))
    for name in created:
        print(str(M("facts.init_created", name=name)))
    for name in kept:
        print(str(M("facts.init_kept", name=name)))
    _init_questions_dir(root)
    import trust  # noqa: PLC0415
    _init_anchors_if_configured(root, trust)
    if created:
        print(str(M("facts.init_next")))
    return 0


def _accept_steps(key, raw_cmd):
    try:
        tokens = shlex.split(raw_cmd)
    except ValueError:
        return None, M("facts.accept_cmd_failed", key=key, rc="2", cmd=raw_cmd[:60])
    if not tokens:
        return None, M("facts.accept_usage")
    steps = [{"argv": tokens}]
    if doc.steps_shape_problems(steps):
        return None, M("facts.accept_cmd_failed", key=key, rc="2", cmd=raw_cmd[:60])
    return steps, None


def cmd_accept(argv):
    if len(argv) < 4 or not argv[1].strip() or not argv[3].strip():
        return fatal(M("facts.accept_usage"))
    if "\n" in argv[1] or "\n" in argv[2]:
        return fatal(M("facts.accept_bad_value", key=argv[1]))
    steps, step_err = _accept_steps(argv[1], argv[3])
    if step_err is not None:
        return fatal(step_err)
    base = knobs.repo_root()
    timeout = knobs.positive_number("REFLECT_REPLAY_TIMEOUT")[0]
    rc_cmd, actual = steps_mod.run_steps_serial(
        steps,
        timeout=timeout,
        cwd=base,
        root=base,
        tool_root=knobs.tool_repo(),
        steps_file=knobs.get("REFLECT_STEPS", base),
    )
    if rc_cmd is None or rc_cmd != 0:
        return fatal(M("facts.accept_cmd_failed", key=argv[1], rc=str(rc_cmd), cmd=argv[3][:60]))
    raw_val = argv[2]
    val = int(raw_val) if re.fullmatch(r"-?\d+", raw_val) else raw_val
    if actual.strip() != str(val):
        return fatal(M("facts.accept_value_mismatch", key=argv[1], expected=str(val), actual=actual.strip()[:60]))
    out = _out()
    led = load_or_fatal(out) if os.path.exists(out) else {"facts": {}}
    old = facts_of(led)
    new = dict(old)
    new[argv[1]] = fact(val, steps=steps)
    rc = _write_guarded(out, old, new, argv, accept_all=True)
    if rc == 0:
        print(M("facts.measure_written", path=os.path.relpath(out, base), count=len(new)))
    return rc


def _show_json(led_facts, rules, keys):
    facts_out: dict[str, object] = {}
    rules_out: dict[str, object] = {}
    rc = 0
    for k in keys:
        if k in rules:
            rules_out[k] = rules[k]
        elif k in led_facts:
            facts_out[k] = led_facts[k]
        else:
            existing = ", ".join(sorted({**led_facts, **rules}))
            print(M("facts.show_unknown_key", key=k, existing=existing), file=sys.stderr)
            rc = 1
    if rc == 0:
        print(json.dumps({"facts": facts_out, "rules": rules_out}, indent=2, ensure_ascii=False))
    return rc


def cmd_show(argv):
    as_json = "--json" in argv[1:]
    rest = [a for a in argv[1:] if a != "--json"]
    led_facts = facts_of(_load_or_die())
    rules = doc.facts_of_rules()
    f = {**led_facts, **rules}
    keys = [rest[0]] if rest else sorted(f)
    if as_json:
        return _show_json(led_facts, rules, keys)
    rc = 0
    for k in keys:
        if k not in f:
            print(M("facts.show_unknown_key", key=k, existing=", ".join(sorted(f))), file=sys.stderr)
            rc = 1
            continue
        e = f[k]
        print("%-20s %s" % (k, value_of(e)))
        print(M("facts.show.cmd", value=_display_replay(e)))
    return rc


def cmd_count(argv):
    rest = argv[1:]
    base = knobs.repo_root()
    if rest == ["-md"]:
        print(count_md_lines(base))
        return 0
    if len(rest) == 2 and rest[0] in ("-files", "-lines"):
        print((count_files if rest[0] == "-files" else count_lines)(base, rest[1]))
        return 0
    print(M("facts.count_usage"), file=sys.stderr)
    return 2


_COMMANDS = {
    "--get": cmd_get, "--init": cmd_init, "--accept": cmd_accept,
    "show": cmd_show, "--count": cmd_count,
}


def _is_measure_flags(argv):
    return all(a == "--allow-drop" or a == "--accept-changes" or a.startswith("--accept-changes=")
               for a in argv)


def main(argv):
    """Dispatch `facts.py` CLI arguments (`measure` when empty or modifier-only)."""
    if not argv or _is_measure_flags(argv):
        return measure(argv)
    if argv[0] in ("--help", "-h", "help"):
        print(M("facts.usage"), file=sys.stderr)
        return 0
    if argv[0] in _COMMANDS:
        return _COMMANDS[argv[0]](argv)
    return fatal(M("facts.unknown_command", command=argv[0]))


def _with_temp_repo(fn):
    import tempfile  # noqa: PLC0415
    saved_env = dict(os.environ)
    with tempfile.TemporaryDirectory() as d:
        os.environ[knobs.ENV_ROOT] = d
        try:
            return fn(d)
        finally:
            os.environ.clear()
            os.environ.update(saved_env)


def _write_mini_collector(d):
    rl = os.path.join(d, "reflect-local")
    os.makedirs(rl, exist_ok=True)
    with open(os.path.join(rl, "measure_mini.py"), "w", encoding="utf-8") as fh:
        fh.write('def measure():\n    return {"n": {"value": 1, "steps": [{"argv": ["{python}", "-c", "print(1)"]}]}}\n')


def _inproc_bootstrap_ok(d):
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    subprocess.run(["git", "init", "-q", d], check=True, capture_output=True)
    _write_mini_collector(d)
    open(os.path.join(d, knobs.CONFIG_NAME), "w", encoding="utf-8").write('{"REFLECT_MEASURE_MODULE": "measure_mini"}\n')
    return _inproc_bootstrap_checks(contextlib, io)


def _inproc_bootstrap_checks(contextlib, io):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        if cmd_init([]) != 0 or measure(["--accept-changes"]) != 0:
            return False
        if cmd_accept(["--accept", "manual_n", "250", "python3 -c 'print(250)'"]) != 0:
            return False
        if cmd_accept(["--accept", "bad_n", "42", "python3 -c 'print(99)'"]) != 2:
            return False
        if cmd_accept(["--accept", "bad_cmd", "42", ""]) != 2:
            return False
        return load_or_fatal(_out())["facts"]["manual_n"]["value"] == 250


def _quiet(fn):
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    with contextlib.redirect_stderr(io.StringIO()):
        return fn()


def _hook_tmpl_synced():
    return os.path.isfile(os.path.join(knobs.zdir(), "hook.py.tmpl"))


def _consumer_bootstrap_ok(d):
    import shutil  # noqa: PLC0415

    import trust  # noqa: PLC0415
    if not _hook_tmpl_synced():
        return False
    shutil.copytree(knobs.zdir(), os.path.join(d, "zreflect"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "SEAL.json"))
    _tree, err = trust.reseal([], force_all=True, root=d, zdir=os.path.join(d, "zreflect"))
    if err:
        return False
    saved_env = dict(os.environ)
    strip_exact = {steps_mod.STEP_ENV, steps_mod.REPLAY_DEPTH_ENV}
    clean_env = {
        k: v for k, v in saved_env.items()
        if k not in strip_exact and not k.startswith(("REFLECT_", "GIT_"))
    }
    clean_env[knobs.ENV_ROOT] = d
    try:
        os.environ.clear()
        os.environ.update(clean_env)
        for git_argv in (
            ["git", "init", "-q"],
            ["git", "config", "user.email", "dev@external.example"],
            ["git", "config", "user.name", "External Dev"],
        ):
            if subprocess.run(git_argv, cwd=d, env=clean_env, capture_output=True, text=True, check=False).returncode != 0:
                return False
        suite_steps = [
            {"argv": ["{python}", "zreflect/facts.py", "--init"]},
            {"argv": ["{python}", "zreflect/facts.py"]},
        ]
        rc, _out = steps_mod.run_steps_serial(
            suite_steps,
            timeout=knobs.positive_number("REFLECT_REPLAY_TIMEOUT", d)[0],
            cwd=d,
            root=d,
            tool_root=d,
            steps_file=knobs.get("REFLECT_STEPS", d),
        )
        if rc != 0:
            return False
        for git_argv in (
            ["git", "add", "-A"],
            ["git", "commit", "-m", "init"],
        ):
            if subprocess.run(git_argv, cwd=d, env=clean_env, capture_output=True, text=True, check=False).returncode != 0:
                return False
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
    return (os.path.isfile(os.path.join(d, "zreflect", "hook.py.tmpl"))
            and not os.path.exists(os.path.join(d, "zreflect", "hook.py"))
            and not os.path.exists(os.path.join(d, "reflect-local", "hook.py"))
            and not os.path.exists(os.path.join(d, "reflect-local", "authors.py"))
            and not os.path.exists(os.path.join(d, "reflect-local", knobs.default("REFLECT_PRINCIPLES"))))


def _accept_writes_steps_ok(d):
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    fp = os.path.join(d, "FACTS.json")
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        if cmd_accept(["--accept", "first", "10", "python3 -c 'print(10)'"]) != 0:
            return False
        if cmd_accept(["--accept", "badq", "1", "python3 -c 'unterminated"]) != 2:
            return False
    led1 = load_or_fatal(fp)
    if ("schema" in led1 or "generated" in led1 or "_why" in led1
            or "steps" not in led1["facts"]["first"] or "cmd" in led1["facts"]["first"]
            or "source" in led1["facts"]["first"] or "measured_at" in led1["facts"]["first"]
            or "first_seen" in led1["facts"]["first"]):
        return False
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        if cmd_accept(["--accept", "second", "20", "python3 -c 'print(20)'"]) != 0:
            return False
    led2 = load_or_fatal(fp)
    return ("schema" not in led2
            and "steps" in led2["facts"]["second"]
            and "cmd" not in led2["facts"]["second"]
            and "source" not in led2["facts"]["second"])


def _show_json_ok(d):
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    entry = {"value": 42, "steps": [{"argv": ["{python}", "-c", "print(42)"]}]}
    _write_ledger_doc(os.path.join(d, "FACTS.json"), {"n": entry})

    def _run_show(args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cmd_show(args)
        return rc, out.getvalue(), err.getvalue()

    rc_all, s_all, _ = _run_show(["show", "--json"])
    data = json.loads(s_all)
    rc_f, s_f, _ = _run_show(["show", "--json", "n"])
    rc_r, s_r, _ = _run_show(["show", "--json", "principle.only_measured"])
    rc_miss, s_miss, _ = _run_show(["show", "--json", "missing"])
    return (
        rc_all == 0
        and set(data) == {"facts", "rules"}
        and data["facts"] == {"n": entry}
        and "principle.only_measured" in data["rules"]
        and "value" in data["rules"]["principle.only_measured"]
        and "steps" in data["rules"]["principle.only_measured"]
        and rc_f == 0 and json.loads(s_f) == {"facts": {"n": entry}, "rules": {}}
        and rc_r == 0 and set(json.loads(s_r)["rules"]) == {"principle.only_measured"}
        and json.loads(s_r)["facts"] == {}
        and rc_miss == 1 and s_miss == ""
    )


def _custom_measure_roundtrip_ok(d):
    import contextlib  # noqa: PLC0415
    import io  # noqa: PLC0415
    ld = os.path.join(d, "reflect-local")
    os.makedirs(ld, exist_ok=True)
    open(os.path.join(ld, "measure_demo.py"), "w", encoding="utf-8").write(
        'def measure():\n'
        '    return {"answer": {"value": 42, "steps": [{"argv": ["{python}", "-c", "print(42)"]}]}}\n'
    )
    open(os.path.join(d, knobs.CONFIG_NAME), "w", encoding="utf-8").write('{"REFLECT_MEASURE_MODULE": "measure_demo"}\n')
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        if measure(["--allow-drop", "--accept-changes"]) != 0:
            return False
    led = load_or_fatal(os.path.join(d, "FACTS.json"))
    return get_value(led, "answer") == (True, 42)


def _raises(fn):
    try:
        fn()
    except SystemExit:
        return True
    return False


def _cases():
    a1 = {"value": 1, "steps": [{"argv": ["c"]}]}
    a2 = {"value": 2, "steps": [{"argv": ["c"]}]}
    b2 = {"value": 2, "steps": [{"argv": ["c"]}]}
    return [
        ("★ ledger.dropped_refused_unless_allowed",
         lambda: decide({"a": a1, "b": b2}, {"a": a1})[0] == "refuse"
         and decide({"a": a1, "b": b2}, {"a": a1}, allow_drop=True)[0] == "write"),
        ("★ ledger.changed_refused_unless_accepted",
         lambda: decide({"a": a1}, {"a": a2})[0] == "refuse"
         and decide({"a": a1}, {"a": a2}, accepted={"a"})[0] == "write"),
        ("★ ledger.empty_refused", lambda: decide({"a": a1}, {}, allow_drop=True)[0] == "refuse"),
        ("★ ledger.fact_requires_steps",
         lambda: _raises(lambda: fact(1))),
        ("★ ledger.gitignored_refused",
         lambda: write_target_problems("x.json", ignored=True)[0] is not None),
        ("★ facts.corrupt_load_is_fatal",
         lambda: _quiet(lambda: _with_temp_repo(lambda d: (
             open(os.path.join(d, "bad.json"), "w", encoding="utf-8").write("{bad"),
             _raises(lambda: load_or_fatal(os.path.join(d, "bad.json"))))[1]))),
        ("facts.get_lookup",
         lambda: get_value({"facts": {"n": {"value": 12, "steps": [{"argv": ["c"]}]}}}, "n") == (True, 12)
         and not get_value({"facts": {"n": a1}}, "zzz")[0]),
        ("★ facts.unknown_cmd_is_2_and_help_is_0",
         lambda: _quiet(lambda: main(["--help"]) == 0 and main(["--bogus-cmd-xyz"]) == 2)),
        ("★ facts.inproc_bootstrap",
         lambda: _with_temp_repo(_inproc_bootstrap_ok)),
        ("★ facts.consumer_bootstrap_clean_commit",
         lambda: _with_temp_repo(_consumer_bootstrap_ok)),
        ("★ facts.accept_writes_steps",
         lambda: _with_temp_repo(_accept_writes_steps_ok)),
        ("★ facts.custom_measure_collector_roundtrip",
         lambda: _with_temp_repo(_custom_measure_roundtrip_ok)),
        ("★ facts.show_json_contract",
         lambda: _with_temp_repo(_show_json_ok)),
    ]


if __name__ == "__main__":
    sys.exit(main_selftest_or(sys.argv[1:], M("gate.title.facts_cli"), _cases, main))
