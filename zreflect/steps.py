#!/usr/bin/env python3
"""Stateless rank-0 step runner driven by optional flat `steps.json`.

Contract (stdlib-only, zero suite imports, zero module-global mutable state,
no temp files, no hidden run cache):
  - Missing `<repo>/steps.json` => only `{argv, rc?, continue?}` allowed on steps.
  - `<repo>/steps.json` shape: `{"fields": {"<name>": [{"argv": [...], "rc"?: 0}, ...]}}`.
    Reserved names `{"argv", "rc", "continue"}` and nested custom fields (including
    `"continue"` inside guard primitives) are rejected; non-regular files, symlinks,
    parent traversal, and duplicate JSON keys fail closed.
  - Attached fields trigger by key presence in `steps.json["fields"]` declaration order.
    Each guard receives the full validated step JSON (with `"rc"` defaulted to `0`) in
    `EINFACHT_STEP`, and the kernel never interprets custom field values.
    If ALL attached fields match (`rc == 0`), `execute` is skipped and `(0, "")` returns.
    On the FIRST failing field, remaining fields short-circuit, `<name>=timeout`,
    `<name>=error`, or `<name>!=0` is emitted as diag, and `execute` runs with
    `EINFACHT_STEP` removed.
  - Optional `"continue"` on top-level steps is a strict JSON boolean (default `False`).
    Consecutive `"continue": true` steps overlap in caller-local daemon threads until the
    next barrier step or sequence end, drained in strict declaration order.
  - `REPLAY_DEPTH_ENV` is enforced inside `_run_step_validated` before spawning children.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import Any, TypeVar

STEPS_FILE = "steps.json"
STEP_ENV = "EINFACHT_STEP"
REPLAY_DEPTH_ENV = "EINFACHT_REPLAY_DEPTH"
DEFAULT_TIMEOUT = 10.0
MAX_DEPTH = 4

_PY_TOKENS = frozenset({"python", "python3", "{python}"})
_GUARD_PRIMITIVE_FIELDS = frozenset({"argv", "rc"})
_RESERVED_FIELDS = frozenset({"argv", "rc", "continue"})
_FIELD_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

_T = TypeVar("_T")
_R = TypeVar("_R")
_StepRes = tuple[int | None, str, str]
_PendingSlot = tuple[threading.Thread, list[_StepRes], list[BaseException]]


class SingleFlight:
    """Caller-owned thread-safe single-flight cache (zero module-global state)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._done: dict[str, tuple[int | None, str]] = {}
        self._inflight: dict[str, threading.Event] = {}

    def run(
        self,
        key: str,
        fn: Callable[[], tuple[int | None, str, list[str]]],
    ) -> tuple[int | None, str, list[str]]:
        """Run `fn()` once per `key`; concurrent callers wait and receive `(rc, out, [])`."""
        while True:
            with self._lock:
                if key in self._done:
                    rc, out = self._done[key]
                    return rc, out, []
                ev = self._inflight.get(key)
                if ev is None:
                    ev = threading.Event()
                    self._inflight[key] = ev
                    break
            ev.wait()
        res: tuple[int | None, str] | None = None
        try:
            rc, out, diags = fn()
            res = (rc, out)
            return rc, out, diags
        finally:
            with self._lock:
                if res is not None:
                    self._done[key] = res
                self._inflight.pop(key, None)
                ev.set()


# ── Pure validation ────────────────────────────────────────────────────────────


def _reject_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate_key:{k}")
        out[k] = v
    return out


def _argv_ok(argv: object) -> bool:
    return isinstance(argv, list) and bool(argv) and all(isinstance(a, str) and a for a in argv)


def _rc_ok(rc: object) -> bool:
    return isinstance(rc, int) and not isinstance(rc, bool) and 0 <= rc <= 255


def _primitive_problems(prim: object, label: str, allowed: frozenset[str] | set[str]) -> list[str]:
    if not isinstance(prim, dict):
        return [f"{label}: not_object"]
    out: list[str] = []
    if not _argv_ok(prim.get("argv")):
        out.append(f"{label}: invalid_argv")
    if "rc" in prim and not _rc_ok(prim["rc"]):
        out.append(f"{label}: invalid_rc")
    if "continue" in allowed and "continue" in prim and not isinstance(prim["continue"], bool):
        out.append(f"{label}: invalid_continue")
    for k in sorted(prim):
        if k not in allowed:
            out.append(f"{label}: unknown_field:{k}")
    return out


def _validate_field_spec(name: str, spec: object, steps_file: str) -> list[str]:
    if not isinstance(name, str) or not _FIELD_NAME_RE.match(name) or name in _RESERVED_FIELDS:
        return [f"{steps_file}: invalid_field_name:{name!r}"]
    if not isinstance(spec, list) or not spec:
        return [f"{steps_file}: field {name}: expected non-empty list"]
    out: list[str] = []
    for idx, prim in enumerate(spec, 1):
        out.extend(_primitive_problems(prim, f"{steps_file}: field {name}[{idx}]", _GUARD_PRIMITIVE_FIELDS))
    return out


def _validate_config_dict(data: object, steps_file: str = STEPS_FILE) -> list[str]:
    if not isinstance(data, dict):
        return [f"{steps_file}: root_not_object"]
    extra = sorted(k for k in data if k != "fields")
    if extra:
        return [f"{steps_file}: unknown_top_key:{extra[0]}"]
    fields = data.get("fields", {}) if "fields" in data else {}
    if not isinstance(fields, dict):
        return [f"{steps_file}: fields_not_object"]
    out: list[str] = []
    for name, spec in fields.items():
        out.extend(_validate_field_spec(name, spec, steps_file))
    return out


def _validate_timeout(timeout: object) -> tuple[float | None, str | None]:
    if timeout is None:
        return DEFAULT_TIMEOUT, None
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        return None, f"invalid_timeout:{timeout!r}"
    val = float(timeout)
    if not math.isfinite(val) or val <= 0:
        return None, f"invalid_timeout:{timeout!r}"
    return val, None


def _is_reparse(st: os.stat_result) -> bool:
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def _safe_rel_parts(steps_file: str) -> tuple[list[str] | None, str | None]:
    if not isinstance(steps_file, str) or not steps_file or "\x00" in steps_file:
        return None, f"{steps_file!r}: invalid_steps_path"
    if os.path.isabs(steps_file) or steps_file.startswith(("/", "\\")):
        return None, f"{steps_file}: unsafe_steps_path"
    parts = [p for p in steps_file.replace("\\", "/").split("/") if p and p != "."]
    if not parts or any(p == ".." or ":" in p for p in parts):
        return None, f"{steps_file}: unsafe_steps_path"
    return parts, None


def _lstat_entry(path: str, steps_file: str) -> tuple[os.stat_result | None, str | None]:
    try:
        return os.lstat(path), None
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"{steps_file}: unreadable:{exc}"


def _read_fd_utf8(fd: int, steps_file: str) -> tuple[str | None, str | None]:
    taken = False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, f"{steps_file}: non_regular_file"
        fh = os.fdopen(fd, "r", encoding="utf-8")
        taken = True
        with fh:
            return fh.read(), None
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"{steps_file}: unreadable:{exc}"
    finally:
        if not taken:
            with contextlib.suppress(OSError):
                os.close(fd)


def _read_regular_fd(leaf: str, steps_file: str, *, dir_fd: int | None = None) -> tuple[str | None, str | None]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(leaf, flags, dir_fd=dir_fd) if dir_fd is not None else os.open(leaf, flags)
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"{steps_file}: unreadable:{exc}"
    return _read_fd_utf8(fd, steps_file)


def _open_posix_dirfd(base: str, parts: list[str], steps_file: str) -> tuple[str | None, str | None]:
    o_dir = getattr(os, "O_DIRECTORY", 0)
    dir_flags = os.O_RDONLY | o_dir | getattr(os, "O_NOFOLLOW", 0)
    try:
        dfd = os.open(base, os.O_RDONLY | o_dir)
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"{steps_file}: unreadable:{exc}"
    try:
        for seg in parts[:-1]:
            try:
                nxt = os.open(seg, dir_flags, dir_fd=dfd)
            except FileNotFoundError:
                return None, None
            except OSError as exc:
                return None, f"{steps_file}: unsafe_parent_dir:{exc}"
            os.close(dfd)
            dfd = nxt
        return _read_regular_fd(parts[-1], steps_file, dir_fd=dfd)
    finally:
        with contextlib.suppress(OSError):
            os.close(dfd)


def _open_regular_utf8(base: str, steps_file: str) -> tuple[str | None, str | None]:
    """Open relative `steps_file` inside `base`, rejecting symlinks, traversal, FIFOs, and non-regular files."""
    parts, p_err = _safe_rel_parts(steps_file)
    if p_err or parts is None:
        return None, p_err
    if os.name == "posix" and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd:
        return _open_posix_dirfd(base, parts, steps_file)
    cur = base
    for seg in parts[:-1]:
        nxt = os.path.join(cur, seg)
        st, err = _lstat_entry(nxt, steps_file)
        if err or st is None:
            return None, err
        if stat.S_ISLNK(st.st_mode) or _is_reparse(st) or not stat.S_ISDIR(st.st_mode):
            return None, f"{steps_file}: unsafe_parent_dir"
        cur = nxt
    leaf = os.path.join(cur, parts[-1])
    st, err = _lstat_entry(leaf, steps_file)
    if err or st is None:
        return None, err
    if stat.S_ISLNK(st.st_mode) or _is_reparse(st) or not stat.S_ISREG(st.st_mode):
        return None, f"{steps_file}: non_regular_file"
    return _read_regular_fd(leaf, steps_file)


def load_config(
    root: str | os.PathLike[str] | None = None,
    *,
    steps_file: str = STEPS_FILE,
) -> tuple[dict[str, list[dict[str, Any]]] | None, list[str]]:
    """Load and validate optional flat `steps.json` under `root`. Missing file => `({}, [])`."""
    base = os.fspath(root) if root is not None else os.getcwd()
    raw, open_err = _open_regular_utf8(base, steps_file)
    if open_err:
        return None, [open_err]
    if raw is None:
        return {}, []
    try:
        data = json.loads(raw, object_pairs_hook=_reject_dup_keys)
    except (ValueError, TypeError) as exc:
        return None, [f"{steps_file}: invalid_json:{exc}"]
    errs = _validate_config_dict(data, steps_file=steps_file)
    if errs:
        return None, errs
    return dict(data.get("fields", {})), []


def _resolve_fields(
    root: str | os.PathLike[str] | None,
    config: dict[str, Any] | None,
    steps_file: str,
) -> tuple[dict[str, list[dict[str, Any]]] | None, list[str]]:
    if config is None:
        return load_config(root, steps_file=steps_file)
    if not isinstance(config, dict):
        return None, [f"{steps_file}: fields_not_object"]
    errs = _validate_config_dict({"fields": config}, steps_file=steps_file)
    return (None, errs) if errs else (dict(config), [])


def step_shape_problems(
    steps: object,
    *,
    root: str | os.PathLike[str] | None = None,
    config: dict[str, Any] | None = None,
    steps_file: str = STEPS_FILE,
) -> list[str]:
    """Validate a sequence of steps against `{argv, rc?, continue?}` plus declared `steps.json` fields."""
    fields, cfg_errs = _resolve_fields(root, config, steps_file)
    if cfg_errs or fields is None:
        return cfg_errs
    if not isinstance(steps, (list, tuple)) or not steps:
        return ["steps_empty"]
    allowed = _RESERVED_FIELDS | set(fields)
    out: list[str] = []
    for idx, step in enumerate(steps, 1):
        out.extend(_primitive_problems(step, f"step {idx}", allowed))
    return out


def step_hook_argvs(
    step: object,
    *,
    root: str | os.PathLike[str] | None = None,
    config: dict[str, Any] | None = None,
    steps_file: str = STEPS_FILE,
) -> tuple[list[list[str]], list[str]]:
    """Return guard `argv` lists attached to `step` in declaration order."""
    fields, cfg_errs = _resolve_fields(root, config, steps_file)
    if cfg_errs or fields is None:
        return [], cfg_errs
    if not isinstance(step, dict):
        return [], ["step 1: not_object"]
    out: list[list[str]] = []
    for name, spec in fields.items():
        if name in step:
            for item in spec:
                out.append(list(item["argv"]))
    return out, []


# ── Pure helpers ───────────────────────────────────────────────────────────────


def format_argv_display(argv: list[str] | tuple[str, ...]) -> list[str]:
    """Return display argv with `{python}` sentinel mapped to `python3`."""
    return ["python3" if i == 0 and a == "{python}" else a for i, a in enumerate(argv)]


def script_path_tokens(argv: list[str] | tuple[str, ...]) -> list[str]:
    """Return non-flag, non-URL argv tokens outside opaque python `-c`/`-m` tails."""
    if not argv:
        return []
    is_py = argv[0] in _PY_TOKENS
    out: list[str] = []
    for tok in argv[1:]:
        if is_py and not out and (
            tok in ("-c", "-m") or (len(tok) > 2 and tok.startswith(("-c", "-m")))
        ):
            break
        if tok.startswith("-") or "://" in tok:
            continue
        out.append(tok)
    return out


def is_reentrant_argv(
    argv: list[str] | tuple[str, ...],
    target_names: Iterable[str],
) -> bool:
    """Return True when an executable/script token outside `-c`/`-m` matches `target_names`."""
    if not argv:
        return False
    targets = {t.replace("\\", "/") for t in target_names}
    cands = script_path_tokens(argv)
    if argv[0] not in _PY_TOKENS:
        cands.insert(0, argv[0])
    for tok in cands:
        norm = tok.replace("\\", "/")
        base = os.path.basename(norm)
        stem = os.path.splitext(base)[0]
        if norm in targets or base in targets or stem in targets:
            return True
    return False


def _env_lookup(env: Mapping[str, str], key: str) -> str | None:
    if key in env:
        return env[key]
    if os.name == "nt":
        up = key.upper()
        for k, v in env.items():
            if k.upper() == up:
                return v
    return None


def _env_pop_ci(env: dict[str, str], key: str) -> None:
    env.pop(key, None)
    if os.name == "nt":
        up = key.upper()
        for k in [k for k in env if k.upper() == up]:
            env.pop(k, None)


def _raw_depth_invalid(raw: str | None) -> bool:
    return bool(raw is not None and raw != "" and (len(raw) > 100 or not raw.isascii() or not raw.isdigit()))


def trusted_replay_depth(env: Mapping[str, str] | None = None) -> int:
    """Parse `REPLAY_DEPTH_ENV` strictly; malformed or negative values fail closed at `MAX_DEPTH`."""
    src = os.environ if env is None else env
    raw = _env_lookup(src, REPLAY_DEPTH_ENV)
    if raw is None or raw == "":
        return 0
    if _raw_depth_invalid(raw):
        return MAX_DEPTH
    try:
        return int(raw)
    except ValueError:
        return MAX_DEPTH


def check_replay_depth(
    env: Mapping[str, str] | None = None,
    *,
    limit: int = MAX_DEPTH,
) -> tuple[int, bool]:
    """Return `(depth, exceeded)` for current replay nesting depth."""
    src = os.environ if env is None else env
    raw = _env_lookup(src, REPLAY_DEPTH_ENV)
    if _raw_depth_invalid(raw):
        return max(MAX_DEPTH, limit), True
    depth = trusted_replay_depth(src)
    return depth, depth >= limit


def _norm_dedup_step(step: object) -> object:
    if not isinstance(step, dict):
        return step
    norm = dict(step)
    if norm.get("continue") is False:
        norm.pop("continue", None)
    if norm.get("rc") == 0 and not isinstance(norm.get("rc"), bool):
        norm.pop("rc", None)
    return norm


def dedup_key(
    steps: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    cwd: str | os.PathLike[str] | None = None,
    root: str | os.PathLike[str] | None = None,
    config: dict[str, Any] | None = None,
    tool_root: str | None = None,
    steps_file: str = STEPS_FILE,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    max_depth: int | None = None,
) -> str:
    """Return canonical JSON key for step sequence deduplication."""
    eff_timeout, t_err = _validate_timeout(timeout)
    if t_err or eff_timeout is None:
        raise ValueError(t_err or "invalid_timeout")
    eff_max_depth = _resolve_max_depth(max_depth)
    cwd_s = os.path.abspath(os.fspath(cwd)) if cwd is not None else None
    root_s = os.path.abspath(os.fspath(root)) if root is not None else cwd_s
    env_snap = sorted(env.items()) if env is not None else None
    return json.dumps(
        {
            "steps": [_norm_dedup_step(s) for s in steps],
            "cwd": cwd_s,
            "root": root_s,
            "config": config,
            "tool_root": os.path.abspath(tool_root) if tool_root is not None else None,
            "steps_file": steps_file,
            "timeout": eff_timeout,
            "env": env_snap,
            "depth": trusted_replay_depth(env),
            "max_depth": eff_max_depth,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _resolve_argv(argv: list[str], *, tool_root: str | None = None) -> list[str]:
    if not argv or argv[0] not in _PY_TOKENS:
        return list(argv)
    out = [sys.executable]
    after_code = False
    for arg in argv[1:]:
        if after_code:
            out.append(arg)
            continue
        if arg in ("-c", "-m") or (len(arg) > 2 and arg.startswith(("-c", "-m"))):
            out.append(arg)
            after_code = True
            continue
        norm = arg.replace("\\", "/")
        if tool_root and norm.startswith("zreflect/") and not os.path.isabs(arg):
            out.append(os.path.join(tool_root, *norm.split("/")))
        else:
            out.append(arg)
    return out


def _child_env(step_json: str | None, base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    depth = trusted_replay_depth(env)
    _env_pop_ci(env, REPLAY_DEPTH_ENV)
    env[REPLAY_DEPTH_ENV] = str(depth + 1)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    _env_pop_ci(env, STEP_ENV)
    if step_json is not None:
        env[STEP_ENV] = step_json
    return env


# ── Subprocess execution ───────────────────────────────────────────────────────


def _kill_proc_tree(proc: subprocess.Popen[str]) -> None:
    if proc.returncode is not None:
        return
    if os.name == "nt":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
                check=False,
            )
        with contextlib.suppress(OSError):
            proc.kill()
        return
    killpg = getattr(os, "killpg", None)
    sigkill = getattr(signal, "SIGKILL", None)
    if killpg is not None and sigkill is not None:
        with contextlib.suppress(ProcessLookupError, OSError):
            killpg(proc.pid, sigkill)
    with contextlib.suppress(OSError):
        proc.kill()


def _close_pipes(proc: subprocess.Popen[str]) -> None:
    for stream in (proc.stdout, proc.stderr, proc.stdin):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()


def _popen_capture(
    cmd: list[str],
    timeout: float,
    cwd: str | None,
    env: dict[str, str],
) -> tuple[int | None, str, bool]:
    popen_kw: dict[str, Any] = {
        "shell": False,
        "cwd": cwd,
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kw["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **popen_kw)
    except (OSError, ValueError) as exc:
        return 127, f"FATAL: exec_failed:{exc}", True
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_proc_tree(proc)
        try:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.communicate(timeout=2)
        finally:
            _close_pipes(proc)
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=0)
        return None, "", False
    except BaseException:
        _kill_proc_tree(proc)
        _close_pipes(proc)
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            proc.wait(timeout=2)
        raise
    out = stdout or ""
    if stderr:
        out = f"{out}{stderr}" if (not out or out.endswith("\n")) else f"{out}\n{stderr}"
    return proc.returncode, out, False


def _run_primitive(
    prim: Mapping[str, Any],
    timeout: float,
    cwd: str | None,
    env: dict[str, str],
    tool_root: str | None,
) -> tuple[int | None, str, bool]:
    cmd = _resolve_argv(list(prim["argv"]), tool_root=tool_root)
    raw_rc, out, hard_err = _popen_capture(cmd, timeout, cwd, env)
    if hard_err or raw_rc is None:
        return raw_rc, out, hard_err
    want_rc = prim.get("rc", 0)
    if raw_rc != want_rc:
        return (raw_rc if raw_rc != 0 else 1), out, False
    return 0, out, False


def _run_guard_block(
    prims: list[dict[str, Any]],
    timeout: float,
    cwd: str | None,
    env: dict[str, str],
    tool_root: str | None,
) -> tuple[int | None, bool]:
    for prim in prims:
        rc, _out, hard_err = _run_primitive(prim, timeout, cwd, env, tool_root)
        if hard_err or rc is None or rc != 0:
            return rc, hard_err
    return 0, False


def _guards_all_pass(
    step: Mapping[str, Any],
    attached: list[tuple[str, list[dict[str, Any]]]],
    timeout: float,
    cwd: str | None,
    tool_root: str | None,
    base_env: Mapping[str, str] | None,
) -> tuple[bool, str, bool]:
    payload = dict(step)
    payload["rc"] = step.get("rc", 0)
    try:
        spec_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        return False, "step_not_serializable", True
    guard_env = _child_env(spec_json, base_env)
    for name, prims in attached:
        g_rc, hard_err = _run_guard_block(prims, timeout, cwd, guard_env, tool_root)
        if g_rc is None:
            return False, f"{name}=timeout", False
        if g_rc != 0:
            return False, (f"{name}=error" if hard_err else f"{name}!=0"), False
    return True, "", False


def _prepare_run(
    timeout: float | None,
    cwd: str | os.PathLike[str] | None,
    root: str | os.PathLike[str] | None,
    config: dict[str, Any] | None,
    steps_file: str,
) -> tuple[tuple[float, str | None, str, dict[str, list[dict[str, Any]]]] | None, str | None]:
    eff_timeout, t_err = _validate_timeout(timeout)
    if t_err or eff_timeout is None:
        return None, f"FATAL: {t_err}"
    try:
        cwd_s = os.fspath(cwd) if cwd is not None else None
        root_s = os.fspath(root) if root is not None else None
    except TypeError as exc:
        return None, f"FATAL: invalid_path:{exc}"
    cfg_root = root_s if root_s is not None else (cwd_s or os.getcwd())
    fields, cfg_errs = _resolve_fields(cfg_root, config, steps_file)
    if cfg_errs or fields is None:
        return None, f"FATAL: {'; '.join(cfg_errs)}"
    return (eff_timeout, cwd_s if cwd_s is not None else root_s, cfg_root, fields), None


def _resolve_max_depth(max_depth: int | None) -> int:
    if isinstance(max_depth, int) and not isinstance(max_depth, bool) and max_depth > 0:
        return max_depth
    return MAX_DEPTH


def _run_step_validated(
    step: object,
    eff_timeout: float,
    run_cwd: str | None,
    fields: dict[str, list[dict[str, Any]]],
    tool_root: str | None,
    steps_file: str,
    base_env: Mapping[str, str] | None = None,
    max_depth: int | None = None,
) -> _StepRes:
    limit = _resolve_max_depth(max_depth)
    depth, too_deep = check_replay_depth(base_env, limit=limit)
    if too_deep:
        return 2, f"FATAL: replay_depth_exceeded(depth={depth}, limit={limit})", ""
    shape_errs = step_shape_problems([step], config=fields, steps_file=steps_file)
    if shape_errs:
        return 2, f"FATAL: {'; '.join(shape_errs)}", ""
    assert isinstance(step, dict)
    attached = [(name, prims) for name, prims in fields.items() if name in step]
    diag = ""
    if attached:
        passed, diag, fatal_err = _guards_all_pass(step, attached, eff_timeout, run_cwd, tool_root, base_env)
        if fatal_err:
            return 2, f"FATAL: {diag}", ""
        if passed:
            return 0, "", ""
    exec_env = _child_env(None, base_env)
    rc, out, _hard_err = _run_primitive(step, eff_timeout, run_cwd, exec_env, tool_root)
    return rc, out, diag


def run_step_diag(
    step: object,
    *,
    timeout: float | None = None,
    cwd: str | os.PathLike[str] | None = None,
    root: str | os.PathLike[str] | None = None,
    config: dict[str, Any] | None = None,
    tool_root: str | None = None,
    steps_file: str = STEPS_FILE,
    env: Mapping[str, str] | None = None,
    max_depth: int | None = None,
) -> _StepRes:
    """Execute one step and return `(rc, out, guard_diag)` without writing to stderr."""
    prep, err = _prepare_run(timeout, cwd, root, config, steps_file)
    if err or prep is None:
        return 2, err or "FATAL: invalid_config", ""
    eff_timeout, run_cwd, _cfg_root, fields = prep
    return _run_step_validated(step, eff_timeout, run_cwd, fields, tool_root, steps_file, env, max_depth)


def run_step(
    step: object,
    *,
    timeout: float | None = None,
    cwd: str | os.PathLike[str] | None = None,
    root: str | os.PathLike[str] | None = None,
    config: dict[str, Any] | None = None,
    tool_root: str | None = None,
    steps_file: str = STEPS_FILE,
    env: Mapping[str, str] | None = None,
    max_depth: int | None = None,
) -> tuple[int | None, str]:
    """Execute one structured step; writes any guard diagnostic to stderr."""
    rc, out, diag = run_step_diag(
        step, timeout=timeout, cwd=cwd, root=root, config=config,
        tool_root=tool_root, steps_file=steps_file, env=env, max_depth=max_depth,
    )
    if diag:
        sys.stderr.write(f"{diag}\n")
        sys.stderr.flush()
    return rc, out


# ── Caller-local concurrency & sequences ───────────────────────────────────────


def _spawn_worker(fn: Callable[[], _R]) -> tuple[threading.Thread, list[_R], list[BaseException]]:
    slot: list[_R] = []
    err: list[BaseException] = []

    def _work() -> None:
        try:
            slot.append(fn())
        except BaseException as exc:
            err.append(exc)

    th = threading.Thread(target=_work, daemon=True)
    th.start()
    return th, slot, err


def _join_all(pending: Iterable[tuple[threading.Thread, Any, Any]]) -> None:
    for th, _slot, _err in pending:
        with contextlib.suppress(BaseException):
            th.join()


def _drain_owner_batch(
    pending: list[tuple[threading.Thread, list[_R], list[BaseException]]],
    out: list[_R],
) -> None:
    if not pending:
        return
    for th, _slot, _err in pending:
        th.join()
    batch = list(pending)
    pending.clear()
    for _th, slot, err in batch:
        if err:
            raise err[0]
        out.append(slot[0])


def run_owners(
    items: Iterable[_T],
    run_fn: Callable[[_T], _R],
    *,
    continue_of: Callable[[_T], bool] | None = None,
    default_parallel: bool | None = None,
) -> list[_R]:
    """Run items in declaration order; consecutive `continue=True` items overlap until a barrier."""
    seq = list(items)
    if not seq:
        return []
    base = bool(default_parallel) if isinstance(default_parallel, bool) else False
    out: list[_R] = []
    pending: list[tuple[threading.Thread, list[_R], list[BaseException]]] = []
    try:
        for item in seq:
            cont = bool(continue_of(item)) if continue_of is not None else base
            if cont:
                pending.append(_spawn_worker(lambda it=item: run_fn(it)))  # type: ignore[misc]
                continue
            _drain_owner_batch(pending, out)
            out.append(run_fn(item))
        _drain_owner_batch(pending, out)
    finally:
        _join_all(pending)
        pending.clear()
    return out


def _drain_step_batch(
    pending: list[_PendingSlot],
    outputs: list[str],
    diags: list[str],
) -> tuple[bool, int | None]:
    if not pending:
        return False, 0
    for th, _slot, _err in pending:
        th.join()
    batch = list(pending)
    pending.clear()
    for _th, slot, err in batch:
        if err:
            raise err[0]
        rc, out, diag = slot[0]
        if diag:
            diags.append(diag)
        if out.strip():
            outputs.append(out.rstrip("\n"))
        if rc is None or rc != 0:
            return True, rc
    return False, 0


def _exec_steps_diag(
    steps: list[Any] | tuple[Any, ...],
    eff_timeout: float,
    run_cwd: str | None,
    fields: dict[str, list[dict[str, Any]]],
    tool_root: str | None,
    steps_file: str,
    base_env: Mapping[str, str] | None,
    max_depth: int | None = None,
) -> tuple[int | None, str, list[str]]:
    outputs: list[str] = []
    diags: list[str] = []
    pending: list[_PendingSlot] = []
    try:
        for step in steps:
            if isinstance(step, dict) and step.get("continue") is True:
                pending.append(_spawn_worker(
                    lambda s=step: _run_step_validated(  # type: ignore[misc]
                        s, eff_timeout, run_cwd, fields, tool_root, steps_file, base_env, max_depth,
                    ),
                ))
                continue
            failed, rc = _drain_step_batch(pending, outputs, diags)
            if failed:
                return rc, "\n".join(outputs), diags
            rc, out, diag = _run_step_validated(
                step, eff_timeout, run_cwd, fields, tool_root, steps_file, base_env, max_depth,
            )
            if diag:
                diags.append(diag)
            if out.strip():
                outputs.append(out.rstrip("\n"))
            if rc is None or rc != 0:
                return rc, "\n".join(outputs), diags
        failed, rc = _drain_step_batch(pending, outputs, diags)
        if failed:
            return rc, "\n".join(outputs), diags
        return 0, "\n".join(outputs), diags
    finally:
        _join_all(pending)
        pending.clear()


def run_steps_diag(
    steps: object,
    *,
    timeout: float | None = None,
    cwd: str | os.PathLike[str] | None = None,
    root: str | os.PathLike[str] | None = None,
    config: dict[str, Any] | None = None,
    tool_root: str | None = None,
    steps_file: str = STEPS_FILE,
    dedup: SingleFlight | dict[str, tuple[int | None, str]] | None = None,
    env: Mapping[str, str] | None = None,
    max_depth: int | None = None,
) -> tuple[int | None, str, list[str]]:
    """Run a step sequence with barriers and optional caller-owned dedup; returns `(rc, out, diags)`."""
    prep, err = _prepare_run(timeout, cwd, root, config, steps_file)
    if err or prep is None:
        return 2, err or "FATAL: invalid_config", []
    eff_timeout, run_cwd, cfg_root, fields = prep
    shape_errs = step_shape_problems(steps, config=fields, steps_file=steps_file)
    if shape_errs:
        return 2, f"FATAL: {'; '.join(shape_errs)}", []
    assert isinstance(steps, (list, tuple))

    def _go() -> tuple[int | None, str, list[str]]:
        return _exec_steps_diag(steps, eff_timeout, run_cwd, fields, tool_root, steps_file, env, max_depth)

    if dedup is None:
        return _go()
    try:
        key = dedup_key(
            steps, cwd=run_cwd or cfg_root, root=cfg_root, config=fields,
            tool_root=tool_root, steps_file=steps_file, timeout=eff_timeout,
            env=env, max_depth=max_depth,
        )
    except (TypeError, ValueError):
        return 2, "FATAL: step_not_serializable", []
    if isinstance(dedup, SingleFlight):
        return dedup.run(key, _go)
    if key in dedup:
        rc, out = dedup[key]
        return rc, out, []
    rc, out, diags = _go()
    dedup[key] = (rc, out)
    return rc, out, diags


def run_steps_serial(
    steps: object,
    *,
    timeout: float | None = None,
    cwd: str | os.PathLike[str] | None = None,
    root: str | os.PathLike[str] | None = None,
    config: dict[str, Any] | None = None,
    tool_root: str | None = None,
    steps_file: str = STEPS_FILE,
    dedup: SingleFlight | dict[str, tuple[int | None, str]] | None = None,
    env: Mapping[str, str] | None = None,
    max_depth: int | None = None,
) -> tuple[int | None, str]:
    """Run a step sequence (with `continue` barriers); writes guard diagnostics to stderr."""
    rc, out, diags = run_steps_diag(
        steps, timeout=timeout, cwd=cwd, root=root, config=config,
        tool_root=tool_root, steps_file=steps_file, dedup=dedup, env=env,
        max_depth=max_depth,
    )
    if diags:
        sys.stderr.write("".join(f"{d}\n" for d in diags))
        sys.stderr.flush()
    return rc, out


# ── Deterministic cross-platform selftests ─────────────────────────────────────


def _write_json(path: str, obj: object) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def _case_no_global_mutable_state() -> bool:
    for name, val in globals().items():
        if name.startswith("__") or isinstance(val, type):
            continue
        if isinstance(val, (dict, list, set, bytearray)):
            return False
        if type(val).__name__ in ("lock", "RLock", "Semaphore", "BoundedSemaphore", "Event"):
            return False
    return True


def _check_config_rejections(d: str) -> bool:
    if not load_config(d, steps_file="../escape.json")[1]:
        return False
    if not load_config(d, steps_file=os.path.join(d, "steps.json"))[1]:
        return False
    if load_config(d)[0] != {}:
        return False
    _write_json(os.path.join(d, "steps.json"), {"fields": {"x": {"after": []}}})
    if not load_config(d)[1]:
        return False
    with open(os.path.join(d, "steps.json"), "w", encoding="utf-8") as fh:
        fh.write('{"fields": {"a": [{"argv": ["x"]}], "a": [{"argv": ["y"]}]}}')
    if not load_config(d)[1]:
        return False
    _write_json(os.path.join(d, "steps.json"), {"fields": {"g": [{"argv": ["x"], "continue": True}]}})
    return bool(load_config(d)[1])


def _case_validation_and_traversal() -> bool:
    import tempfile  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        bad_shapes = [
            [], [{"argv": []}], [{"argv": ["x"], "rc": True}],
            [{"argv": ["x"], "rc": 256}], [{"argv": ["x"], "continue": "true"}],
            [{"argv": ["x"], "bogus": True}],
        ]
        if any(not step_shape_problems(s, root=d) for s in bad_shapes):
            return False
        if not _check_config_rejections(d):
            return False
        link = os.path.join(d, "link.json")
        tgt = os.path.join(d, "real.json")
        _write_json(tgt, {"fields": {}})
        try:
            os.symlink(tgt, link)
        except OSError:
            return True
        return bool(load_config(d, steps_file="link.json")[1])


def _case_full_step_env_and_and_skip() -> bool:
    import tempfile  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        seen_p = os.path.join(d, "seen.json")
        exec_p = os.path.join(d, "exec.txt")
        guard = (
            "import json, os, sys; "
            f"open({seen_p!r}, 'w', encoding='utf-8').write(os.environ['EINFACHT_STEP']); "
            "spec = json.loads(os.environ['EINFACHT_STEP']); "
            "sys.exit(0 if spec.get('cache') is True else 1)"
        )
        _write_json(os.path.join(d, "steps.json"), {
            "fields": {"cache": [{"argv": ["{python}", "-c", guard]}]},
        })
        step_on = {"argv": ["{python}", "-c", f"open({exec_p!r},'w').write('ran')"], "cache": True}
        rc, out, diag = run_step_diag(step_on, root=d, timeout=15.0)
        if rc != 0 or out != "" or diag != "" or os.path.exists(exec_p):
            return False
        with open(seen_p, encoding="utf-8") as fh:
            seen_on = json.load(fh)
        if seen_on != {**step_on, "rc": 0}:
            return False
        step_off = {"argv": ["{python}", "-c", f"open({exec_p!r},'w').write('ran')"], "cache": False}
        rc2, _out2, diag2 = run_step_diag(step_off, root=d, timeout=15.0)
        with open(seen_p, encoding="utf-8") as fh:
            seen_off = json.load(fh)
        return (
            rc2 == 0 and diag2 == "cache!=0" and os.path.exists(exec_p)
            and seen_off.get("cache") is False
        )


def _case_replay_depth_enforced() -> bool:
    rc, out, _diag = run_step_diag(
        {"argv": ["{python}", "-c", "print('should-not-run')"]},
        env={REPLAY_DEPTH_ENV: str(MAX_DEPTH)},
    )
    bad_rc, _b_out, _b_diag = run_step_diag(
        {"argv": ["{python}", "-c", "print('should-not-run')"]},
        env={REPLAY_DEPTH_ENV: "not-a-number"},
    )
    return rc == 2 and "replay_depth_exceeded" in out and bad_rc == 2


def _case_stderr_preserved_and_resolve_c() -> bool:
    rc, out, _d = run_step_diag(
        {"argv": ["{python}", "-c", "import sys; sys.stderr.write('boom\\n')"], "rc": 1},
        timeout=15.0,
    )
    if rc != 1 or "boom" not in out:
        return False
    resolved = _resolve_argv(["{python}", "-cprint(1)", "zreflect/fake.py"], tool_root="/opt/tr")
    return resolved[-1] == "zreflect/fake.py"


def _case_dedup_env_and_non_serializable() -> bool:
    if not load_config(".", steps_file="sub/steps.json:stream")[1]:
        return False
    k_a = dedup_key([{"argv": ["x"]}], root="/a", env={"K": "1"})
    k_b = dedup_key([{"argv": ["x"]}], root="/a", env={"K": "2"})
    if k_a == k_b:
        return False
    rc_set, out_set, _d1 = run_steps_diag(
        [{"argv": ["{python}", "-c", "pass"], "bad": {1}}],
        config={"bad": [{"argv": ["{python}", "-c", "pass"]}]},
        dedup=SingleFlight(),
    )
    rc_nan, out_nan, _d2 = run_step_diag(
        {"argv": ["{python}", "-c", "pass"], "bad": float("nan")},
        config={"bad": [{"argv": ["{python}", "-c", "pass"]}]},
    )
    rc_d, _o_d, _d3 = run_steps_diag(
        [{"argv": ["{python}", "-c", "print('ok')"]}],
        env={REPLAY_DEPTH_ENV: "4"},
        dedup=SingleFlight(),
    )
    bad_d, too_deep = check_replay_depth({REPLAY_DEPTH_ENV: "abc"}, limit=10)
    return (
        rc_set == 2 and "step_not_serializable" in out_set
        and rc_nan == 2 and "step_not_serializable" in out_nan
        and rc_d == 2 and too_deep and bad_d >= 10
    )


def _case_single_flight_and_dedup_key() -> bool:
    k1 = dedup_key([{"argv": ["x"], "rc": 0, "continue": False}], root="/a", timeout=5)
    k2 = dedup_key([{"argv": ["x"]}], root="/a", timeout=5.0)
    if k1 != k2:
        return False
    try:
        dedup_key([{"argv": ["x"]}], timeout=float("nan"))
        return False
    except ValueError:
        pass
    sf = SingleFlight()
    bar = threading.Barrier(3, timeout=10)
    calls = 0
    lock = threading.Lock()

    def _work() -> tuple[int | None, str, list[str]]:
        nonlocal calls
        with lock:
            calls += 1
        return 7, "fail-out", ["d1"]

    results: list[tuple[int | None, str, list[str]]] = []
    r_lock = threading.Lock()

    def _caller() -> None:
        bar.wait()
        r = sf.run("k", _work)
        with r_lock:
            results.append(r)

    ts = [threading.Thread(target=_caller) for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=10)
    return calls == 1 and len(results) == 3 and all(rc == 7 and out == "fail-out" for rc, out, _ in results)


def _case_continue_overlap_and_barrier() -> bool:
    import tempfile  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        r1 = os.path.join(d, "r1")
        r2 = os.path.join(d, "r2")
        b_ok = os.path.join(d, "b_ok")
        wait_py = (
            "import os, sys, time; mine, other = sys.argv[1], sys.argv[2]; "
            "open(mine, 'w').write('1'); end = time.monotonic() + 15.0; "
            "exec('while not os.path.exists(other) and time.monotonic() < end: time.sleep(0.02)'); "
            "sys.exit(0 if os.path.exists(other) else 3)"
        )
        barrier_py = (
            "import os, sys; "
            f"ok = os.path.exists({r1!r}) and os.path.exists({r2!r}); "
            f"open({b_ok!r}, 'w').write('1' if ok else '0'); sys.exit(0 if ok else 4)"
        )
        rc, out, diags = run_steps_diag(
            [
                {"argv": ["{python}", "-c", wait_py, r1, r2], "continue": True},
                {"argv": ["{python}", "-c", wait_py, r2, r1], "continue": True},
                {"argv": ["{python}", "-c", barrier_py]},
            ],
            root=d, timeout=20.0,
        )
        if rc != 0 or diags != [] or not os.path.exists(b_ok):
            return False
        with open(b_ok, encoding="utf-8") as fh:
            return fh.read() == "1" and out == ""


def _case_continue_fail_short_circuits() -> bool:
    import tempfile  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as d:
        after_p = os.path.join(d, "after")
        rc, _out, _diags = run_steps_diag(
            [
                {"argv": ["{python}", "-c", "import sys; sys.exit(5)"], "continue": True},
                {"argv": ["{python}", "-c", "import sys; sys.exit(0)"], "continue": True},
                {"argv": ["{python}", "-c", f"open({after_p!r}, 'w').write('bad')"]},
            ],
            root=d, timeout=15.0,
        )
        return rc == 5 and not os.path.exists(after_p)


def _case_run_owners_order() -> bool:
    bar = threading.Barrier(2, timeout=10)
    log: list[str] = []
    lock = threading.Lock()

    def _fn(it: tuple[str, bool]) -> str:
        name, cont = it
        if cont:
            bar.wait()
        with lock:
            log.append(name)
        return name

    res = run_owners([("a", True), ("b", True), ("c", False)], _fn, continue_of=lambda x: x[1])
    return res == ["a", "b", "c"] and log[-1] == "c"


def _case_timeout_returns_none() -> bool:
    rc, _out, _diag = run_step_diag(
        {"argv": ["{python}", "-c", "import time; time.sleep(10)"]},
        timeout=0.3,
    )
    return rc is None


def _cases() -> list[tuple[str, Callable[[], bool]]]:
    return [
        ("steps.no_global_mutable_state", _case_no_global_mutable_state),
        ("steps.validation_and_traversal", _case_validation_and_traversal),
        ("steps.full_step_env_and_and_skip", _case_full_step_env_and_and_skip),
        ("steps.replay_depth_enforced", _case_replay_depth_enforced),
        ("steps.stderr_preserved_and_resolve_c", _case_stderr_preserved_and_resolve_c),
        ("steps.single_flight_and_dedup_key", _case_single_flight_and_dedup_key),
        ("steps.dedup_env_and_non_serializable", _case_dedup_env_and_non_serializable),
        ("steps.continue_overlap_and_barrier", _case_continue_overlap_and_barrier),
        ("steps.continue_fail_short_circuits", _case_continue_fail_short_circuits),
        ("steps.run_owners_order", _case_run_owners_order),
        ("steps.timeout_returns_none", _case_timeout_returns_none),
    ]


def _run_selftest() -> int:
    passed = failed = 0
    for name, fn in _cases():
        ok = bool(fn())
        print(f"{'PASS' if ok else 'FAIL'} | {name}")
        passed += int(ok)
        failed += int(not ok)
    print(f"=== {passed} PASS / {failed} FAIL ===")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(_run_selftest() if "--selftest" in sys.argv[1:] else 0)
