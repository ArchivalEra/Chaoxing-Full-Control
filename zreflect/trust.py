#!/usr/bin/env python3
"""Layer-3 trust adapters: 4 Ports (FS, Git, Crypto, HTTP Approver), SEAL.json, and ANCHORS.json."""
from __future__ import annotations

import base64
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import doc  # noqa: E402
import knobs  # noqa: E402
import steps  # noqa: E402
import trust_core  # noqa: E402
from i18n import M, fatal, main_selftest_or  # noqa: E402

SEAL_NAME = "SEAL.json"
ANCHORS_FILE = trust_core.ANCHORS_FILE
RECEIPT_ENV = "EINFACHT_APPROVAL_RECEIPT"
APPROVER_URL_ENV = "EINFACHT_APPROVER_URL"
DEFAULT_APPROVER_URL = "http://127.0.0.1:18443"
AUTO_MIN_WAIT_SEC = 120
AUTO_POLL_INTERVAL_SEC = 2.0
_MAX_TARGET_CONTENT_BYTES = 262144
_MAX_DIFF_SUMMARY_CHARS = 16000
_RECEIPT_FILE = "einfacht-receipt.json"
_HEAD_PREFIX = "HEAD:"
_DOC_REL = "zreflect/doc.py"
_STEPS_JSON = steps.STEPS_FILE
_DOC_NAME = "doc.py"
_PEM_HDR = "BEGIN PUBLIC KEY"
_EXP_FUTURE = "2099-01-01T00:00:00+00:00"
_TEST_CONSUMER = "consumer/app"
_TEST_ORG = "org/r"
_FILE_EDIT = trust_core.FILE_EDIT_ACTION
_CONFIG_NAME = knobs.CONFIG_NAME
_SEAL_REL = trust_core._SEAL_TARGET


def default_system_pub_dir():
    """Return the system directory holding pinned approver public keys (`%PROGRAMDATA%\\einfacht-approver` on Windows)."""
    if os.name == "nt":
        prog = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        return os.path.join(prog.strip() or r"C:\ProgramData", "einfacht-approver")
    return "/etc/einfacht-approver"


def _flag_value(argv, flag):
    if flag not in argv:
        return None
    idx = argv.index(flag)
    return argv[idx + 1] if idx + 1 < len(argv) and not argv[idx + 1].startswith("-") else None


# ---------------------------------------------------------------------------
# Port 1: Crypto (Ed25519, ML-DSA-65)
# ---------------------------------------------------------------------------

def _read_pub_text(path):
    try:
        with open(path, encoding="ascii") as fh:
            txt = fh.read().strip()
        if _PEM_HDR in txt:
            return txt + "\n"
        return txt or None
    except (OSError, UnicodeError):
        return None


def load_system_pub(filename="signing_pub.pem"):
    """Load a PEM public key from `default_system_pub_dir()/filename`, else `None`."""
    sys_path = os.path.join(default_system_pub_dir(), filename)
    if not os.path.isfile(sys_path):
        return None
    loaded = _read_pub_text(sys_path)
    return loaded if (loaded and _PEM_HDR in loaded) else None


def _mldsa_mod():
    try:
        from cryptography.hazmat.primitives.asymmetric import mldsa  # noqa: PLC0415
        return mldsa
    except ImportError:
        return None


def _load_pub_key(pub_key, serialization, ed25519_mod, mldsa_mod):
    if _PEM_HDR in str(pub_key):
        pub = serialization.load_pem_public_key(str(pub_key).encode("ascii"))
        if mldsa_mod is None and type(pub).__name__.startswith("MLDSA"):
            return None, "crypto_unavailable"
        return pub, None
    return ed25519_mod.Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_key)), None


def verify_signature(payload_bytes, sig_b64, pub_key):
    """Verify Ed25519 / ML-DSA-65 signature over `payload_bytes`."""
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm  # noqa: PLC0415
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric import ed25519  # noqa: PLC0415
    except ImportError:
        return False, "crypto_unavailable"
    mldsa_mod = _mldsa_mod()
    try:
        pub, load_err = _load_pub_key(pub_key, serialization, ed25519, mldsa_mod)
    except UnsupportedAlgorithm:
        return False, "crypto_unavailable"
    except (ValueError, TypeError):
        return False, "signature_invalid"
    if load_err or pub is None:
        return False, load_err or "crypto_unavailable"
    try:
        sig_bytes = base64.b64decode(sig_b64)
        if isinstance(pub, ed25519.Ed25519PublicKey) or (
            mldsa_mod is not None and isinstance(pub, mldsa_mod.MLDSA65PublicKey)
        ):
            pub.verify(sig_bytes, payload_bytes)
            return True, None
        return False, "signature_invalid"
    except UnsupportedAlgorithm:
        return False, "crypto_unavailable"
    except (InvalidSignature, ValueError, TypeError):
        return False, "signature_invalid"


# ---------------------------------------------------------------------------
# Port 2: Filesystem & Seal I/O
# ---------------------------------------------------------------------------

def _sha256_bytes_norm(raw):
    try:
        txt = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        return trust_core.sha256_text(txt)
    except UnicodeDecodeError:
        return trust_core.sha256_bytes(raw)


def _sha256_norm_file(path):
    try:
        with open(path, "rb") as fh:
            return _sha256_bytes_norm(fh.read())
    except OSError:
        return None


def _load_json_dict(path):
    if not path or not os.path.isfile(path):
        return None
    data, err = knobs.load_json_dict(path)
    return None if err is not None else data


def _write_json_atomic(path, data, *, indent=2, ensure_ascii=False, sort_keys=True):
    out_dir = os.path.dirname(os.path.abspath(path))
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp_p = tempfile.mkstemp(prefix=".einfacht-json-", suffix=".tmp", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, indent=indent, ensure_ascii=ensure_ascii, sort_keys=sort_keys)
            fh.write("\n")
        os.replace(tmp_p, path)
    except Exception:
        if os.path.exists(tmp_p):
            os.remove(tmp_p)
        raise


def seal_path(zdir=None):
    """Path to `zreflect/SEAL.json`."""
    return os.path.join(zdir or knobs.zdir(), SEAL_NAME)


def seal_exists(zdir=None):
    """True iff `zreflect/SEAL.json` exists."""
    return os.path.isfile(seal_path(zdir))


def load_seal(path=None):
    """Load `(data, error_Message)` for `SEAL.json`."""
    p = path or seal_path()
    if not os.path.isfile(p):
        return None, M("seal.missing", path=p)
    data = _load_json_dict(p)
    if (data is None or not isinstance(data.get("files"), dict)
            or not isinstance(data.get("tree_sha256"), str) or not data["tree_sha256"]
            or set(data) != {"files", "tree_sha256"}):
        return None, M("seal.broken", path=p)
    return data, None


def _classify_gh_attest_error(err_txt):
    low = (err_txt or "").lower()
    if "no attestations found" in low or "404" in low:
        return "attestation_missing"
    if any(tok in low for tok in ("self-hosted", "signer", "source-ref", "source_ref", "workflow")):
        return "scope_mismatch"
    if "digest" in low:
        return "hash_mismatch"
    return "signature_invalid"


def verify_gh_attestation(seal_file, *, repo=trust_core.DEFAULT_UPSTREAM_REPO, workflow=None,
                          source_ref=trust_core.DEFAULT_UPSTREAM_REF, bundle_path=None):
    """Verify `SEAL.json` SLSA provenance via `gh attestation verify` (live API or offline `--bundle`)."""
    if not seal_file or not os.path.isfile(seal_file):
        return False, "receipt_required"
    gh_bin = shutil.which("gh")
    if not gh_bin:
        return False, "gh_unavailable"
    wf = workflow or f"{repo}/.github/workflows/attest-suite.yml"
    try:
        cmd = [
            gh_bin, "attestation", "verify", seal_file,
            "--repo", repo, "--signer-workflow", wf, "--source-ref", source_ref,
            "--deny-self-hosted-runners", "--format", "json",
        ]
        if bundle_path:
            cmd.extend(["--bundle", bundle_path])
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                            check=False, encoding="utf-8", errors="replace")
        if cp.returncode != 0:
            return False, _classify_gh_attest_error(cp.stderr or cp.stdout)
        return True, json.loads(cp.stdout) if (cp.stdout or "").strip() else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, "signature_invalid"


def _sha256_raw_file(path):
    try:
        with open(path, "rb") as fh:
            return trust_core.sha256_bytes(fh.read())
    except OSError:
        return None


def verify_attest_problems(target_dir=None, *, repo=trust_core.DEFAULT_UPSTREAM_REPO,
                           workflow=None, source_ref=trust_core.DEFAULT_UPSTREAM_REF,
                           bundle_path=None, verify_attest_fn=None):
    """Verify local files match `zreflect/SEAL.json` and its GitHub OIDC attestation."""
    base = os.path.abspath(target_dir or knobs.repo_root())
    zd, data, disk_probs = load_verified_seal(base, os.path.join(base, "zreflect"))
    if disk_probs or not data:
        return disk_probs
    seal_p = seal_path(zd)

    def _run_attest(_seal_d, contract):
        if verify_attest_fn is not None:
            return verify_attest_fn(_seal_d, contract)
        exp_repo, exp_wf, exp_ref = contract
        return verify_gh_attestation(
            seal_p, repo=exp_repo, workflow=exp_wf, source_ref=exp_ref, bundle_path=bundle_path,
        )

    return trust_core.verify_suite_attestation(
        data, repo=repo, workflow=workflow, ref=source_ref,
        verify_attest_fn=_run_attest, seal_sha256=_sha256_raw_file(seal_p),
    )


def _collect_suite_relpaths(root, zdir):
    """Collect sorted repo-relative paths of all suite files (`zreflect/**` only)."""
    out = []
    for dirpath, dirnames, filenames in os.walk(zdir):
        dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", ".mypy_cache", ".ruff_cache"))
        for fname in sorted(filenames):
            if fname.endswith((".pyc", ".pyo")) or fname == SEAL_NAME:
                continue
            out.append(os.path.relpath(os.path.join(dirpath, fname), root).replace(os.sep, "/"))
    return sorted(set(out))


def _anchor_key(path, base):
    abs_p, abs_b = os.path.abspath(path), os.path.abspath(base)
    try:
        rel = os.path.relpath(abs_p, abs_b)
    except ValueError:
        return path
    if rel == ".." or rel.startswith(".." + os.sep):
        return path
    return rel.replace(os.sep, "/")


def _active_steps_rel(base):
    sp = knobs.repo_path("REFLECT_STEPS", base)
    return _anchor_key(sp, base) if sp else _STEPS_JSON


def _iter_principles_steps(base):
    p_path = knobs.repo_path("REFLECT_PRINCIPLES", base)
    if not (p_path and os.path.isfile(p_path) and not os.path.islink(p_path)):
        return []
    try:
        with open(p_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    out: list[Any] = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("steps"), list):
            out.extend(item["steps"])
    return out


def _iter_all_local_steps(base):
    raw_steps: list[Any] = list(knobs.gate_list(base))
    raw_steps.extend(_iter_principles_steps(base))
    for q_text in doc.collect_questions(root=base).values():
        meta, _body, err = doc.parse_question_record(q_text)
        sv = meta.get("settling") if (not err and isinstance(meta, dict)) else None
        if isinstance(sv, dict) and isinstance(sv.get("steps"), list):
            raw_steps.extend(sv["steps"])
    return raw_steps


def _step_local_file(base, tok, ldir_prefix, skip_set):
    if not isinstance(tok, str):
        return None
    rel = tok.replace("\\", "/").lstrip("./")
    if not rel.startswith(ldir_prefix) or rel in skip_set or ".." in rel.split("/"):
        return None
    full = os.path.join(base, rel)
    return rel if (os.path.isfile(full) and not os.path.islink(full)) else None


def _collect_step_local_refs(base, ldir_prefix, skip_set):
    """Collect non-`.py` regular files inside `REFLECT_LOCAL_DIR` referenced by `steps`."""
    found: set[str] = set()
    for st in _iter_all_local_steps(base):
        argv = st.get("argv") if isinstance(st, dict) else None
        if not isinstance(argv, list):
            continue
        for tok in argv:
            rel = _step_local_file(base, tok, ldir_prefix, skip_set)
            if rel:
                found.add(rel)
    return found


def local_scripts_map(root=None):
    """Collect `{relpath: sha256}` for `.py` files and `steps`-referenced local assets under `REFLECT_LOCAL_DIR`."""
    base = root or knobs.repo_root()
    ldir_name = knobs.dir_name("REFLECT_LOCAL_DIR", base)
    ldir = os.path.join(base, ldir_name)
    out: dict[str, str | None] = {}
    if os.path.isdir(ldir):
        for dirpath, dirnames, filenames in os.walk(ldir):
            dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", ".mypy_cache", ".ruff_cache"))
            for fname in sorted(filenames):
                if not fname.endswith(".py"):
                    continue
                full = os.path.join(dirpath, fname)
                out[os.path.relpath(full, base).replace(os.sep, "/")] = _sha256_norm_file(full)
    p_path = knobs.repo_path("REFLECT_PRINCIPLES", base)
    if p_path and os.path.isfile(p_path) and not os.path.islink(p_path):
        p_key = _anchor_key(p_path, base)
        if p_key not in out:
            out[p_key] = _sha256_norm_file(p_path)
    policy_keys = {
        _anchor_key(knobs.repo_path(k, base), base)
        for k in trust_core.POLICY_KNOBS
        if knobs.repo_path(k, base)
    }
    for rel in sorted(_collect_step_local_refs(base, ldir_name + "/", policy_keys | set(out))):
        out[rel] = _sha256_norm_file(os.path.join(base, rel))
    return out


def load_anchors(root=None):
    """Load `<repo>/ANCHORS.json`; `None` if absent, `{}` if corrupt."""
    p = os.path.join(root or knobs.repo_root(), ANCHORS_FILE)
    if not os.path.isfile(p):
        return None
    return _load_json_dict(p) or {}


def write_anchors(root, data):
    """Write `<repo>/ANCHORS.json` canonically."""
    _write_json_atomic(os.path.join(root, ANCHORS_FILE), data)


# ---------------------------------------------------------------------------
# Port 3: Git (repo_id, HEAD:ANCHORS.json, receipt bundle in .git)
# ---------------------------------------------------------------------------

_GIT_ENV_STRIP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                  "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_PREFIX")


def _clean_git_env():
    return {k: v for k, v in os.environ.items() if k not in _GIT_ENV_STRIP}


def _git_run(base, *args, text=True):
    try:
        cmd = ["git", "-C", base, *args]
        if text:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=5, env=_clean_git_env(),
                                  encoding="utf-8", errors="replace")
        return subprocess.run(cmd, capture_output=True, timeout=5, env=_clean_git_env())
    except (OSError, subprocess.TimeoutExpired):
        return None


def repo_id(root=None):
    """Canonical repo identifier: `owner/repo` from git remote `origin` when available, else dir basename."""
    base = os.path.abspath(root or knobs.repo_root())
    r = _git_run(base, "remote", "get-url", "origin")
    if r is not None and r.returncode == 0 and r.stdout.strip():
        url = r.stdout.strip().rstrip("/").removesuffix(".git")
        part = url.split(":", 1)[-1] if ("@" in url and "://" not in url) else url.rsplit("/", 2)
        if isinstance(part, list) and len(part) >= 2:
            return "/".join(part[-2:])
        if isinstance(part, str) and "/" in part:
            return "/".join(part.split("/")[-2:])
    return os.path.basename(base)


def _has_git(base):
    if os.path.exists(os.path.join(base, ".git")):
        return True
    r = _git_run(base, "rev-parse", "--git-dir")
    return bool(r is not None and r.returncode == 0)


def _default_receipt_path(root=None):
    base = os.path.abspath(root or knobs.repo_root())
    for flag in ("--git-common-dir", "--git-dir"):
        r = _git_run(base, "rev-parse", flag)
        if r is not None and r.returncode == 0 and r.stdout.strip():
            gdir = r.stdout.strip()
            if not os.path.isabs(gdir):
                gdir = os.path.join(base, gdir)
            return os.path.abspath(os.path.join(gdir, _RECEIPT_FILE))
    return os.path.join(base, ".git", _RECEIPT_FILE)


def load_receipt(path=None, root=None):
    """Load receipt or bundle from explicit `path` / `EINFACHT_APPROVAL_RECEIPT`, else `.git/einfacht-receipt.json`."""
    explicit = path or os.environ.get(RECEIPT_ENV)
    p = explicit if explicit else _default_receipt_path(root or knobs.repo_root())
    if not p or not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, (dict, list)) else None
    except (OSError, ValueError):
        return None


def _bundle_rec_key(rec):
    b = trust_core.receipt_body(rec)
    parts = (b.get("repo"), b.get("action"), b.get("target") or b.get("target_path"),
             b.get("prev_sha256"), b.get("target_sha256"))
    return tuple(json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v for v in parts)


def _read_bundle_items(out_path):
    if not os.path.isfile(out_path):
        return []
    with open(out_path, encoding="utf-8") as fh:
        old = json.load(fh)
    if isinstance(old, list):
        return [x for x in old if isinstance(x, dict)]
    if isinstance(old, dict) and isinstance(old.get("receipts"), list):
        return [x for x in old["receipts"] if isinstance(x, dict)]
    if isinstance(old, dict) and ({"sig", "payload"} & old.keys()):
        return [old]
    raise ValueError(f"invalid receipt bundle format: {out_path}")


def _save_receipts_to_bundle(receipts, out_path):
    by_key = {_bundle_rec_key(r): r for r in receipts if isinstance(r, dict)}
    for rec in _read_bundle_items(out_path):
        by_key.setdefault(_bundle_rec_key(rec), rec)
    _write_json_atomic(out_path, {"receipts": list(by_key.values())})


def _baseline_anchors(base, ref="HEAD"):
    if not _has_git(base):
        return None, None
    spec = f"{ref}:{ANCHORS_FILE}"
    cat = _git_run(base, "cat-file", "-e", spec)
    if cat is None:
        return {}, "broken"
    if cat.returncode != 0:
        return None, None
    show = _git_run(base, "show", spec)
    if show is None or show.returncode != 0:
        return {}, "broken"
    try:
        data = json.loads(show.stdout)
        return (data, None) if isinstance(data, dict) else ({}, "broken")
    except ValueError:
        return {}, "broken"


# ---------------------------------------------------------------------------
# Port 4: HTTP Approver Client (Approver Protocol v2)
# ---------------------------------------------------------------------------

def _git_prev_sha_and_diff(base, rel):
    r = _git_run(base, "show", _HEAD_PREFIX + rel, text=False)
    prev_sha = _sha256_bytes_norm(r.stdout) if (r is not None and r.returncode == 0) else "NONE"
    d = _git_run(base, "diff", "HEAD", "--", rel)
    return prev_sha, ((d.stdout if d is not None else "") or "")[:_MAX_DIFF_SUMMARY_CHARS]


def _seal_pair(base, anchors):
    sp = seal_path(os.path.join(base, "zreflect"))
    cur_file_sha = _sha256_norm_file(sp) or "DELETED"
    head_file_sha = _head_seal_file_sha(base)
    if head_file_sha and cur_file_sha != head_file_sha:
        return head_file_sha, cur_file_sha
    data, _ = load_seal(sp)
    if data:
        tree_sha = data.get("tree_sha256") or trust_core.compute_tree_sha(data.get("files") or {})
        cur_anc = load_anchors(base) or {}
        anc_tree = cur_anc.get("suite_tree_sha256") or (anchors or {}).get("suite_tree_sha256")
        if anc_tree and tree_sha != anc_tree:
            return anc_tree, tree_sha
    return None, None


def _anchored_overrides(base, anchors):
    anc = anchors if anchors is not None else (load_anchors(base) or {})
    out = {_CONFIG_NAME: (anc.get("knobs_sha256", "NONE"), None)}
    anc_local = anc.get("local_scripts") or {}
    for rel in set(anc_local) | set(local_scripts_map(base)):
        out[rel] = (anc_local.get(rel, "NONE"), None)
    raw_pf = anc.get("policy_files")
    anc_pf = raw_pf if isinstance(raw_pf, dict) else {}
    cur_pf = policy_files_map(base, preserve_from=anc_pf)
    for rel in set(anc_pf) | set(cur_pf):
        out[rel] = (anc_pf.get(rel, "NONE"), cur_pf.get(rel, "DELETED"))
    for qrel, qsha in (anc.get("questions") or {}).items():
        if isinstance(qsha, str) and qsha:
            out[qrel] = (qsha, None)
    sp, st = _seal_pair(base, anc)
    if sp is not None:
        out[_SEAL_REL] = (sp, st)
    cur_anc = load_anchors(base)
    if isinstance(anchors, dict) and isinstance(cur_anc, dict):
        pk, ck = trust_core.anchor_keys_digest(anchors), trust_core.anchor_keys_digest(cur_anc)
        if pk != ck:
            out[ANCHORS_FILE] = (pk, ck)
    return out


def _file_request(base, rel, rname, agent, prev_override=None, target_override=None):
    full = os.path.join(base, rel)
    text = None
    if os.path.isfile(full):
        try:
            with open(full, encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            text = None
    target_sha = target_override or _sha256_norm_file(full) or "DELETED"
    git_prev, diff_sum = _git_prev_sha_and_diff(base, rel)
    prev_sha = prev_override if prev_override is not None else git_prev
    action = trust_core.KEY_ROTATE_ACTION if rel == ANCHORS_FILE else _FILE_EDIT
    return {
        "repo": rname, "agent_id": agent, "action": action, "target_path": rel,
        "prev_sha256": prev_sha, "target_sha256": target_sha,
        "target_content": text if (text is not None and len(text.encode("utf-8")) <= _MAX_TARGET_CONTENT_BYTES) else "",
        "diff_summary": diff_sum or (f"(new or binary file {rel})"),
    }


def approver_config(root=None):
    """Return `(approver_url, receipt_bundle_path)` resolved from env or defaults."""
    base = root or knobs.repo_root()
    url = (os.environ.get(APPROVER_URL_ENV) or DEFAULT_APPROVER_URL).rstrip("/")
    return url, (os.environ.get(RECEIPT_ENV) or _default_receipt_path(base))


def build_requests(changed_paths, root=None, repo_name=None, anchors=None):
    """Build Approver Protocol v2 `POST /requests` payloads for controlled paths."""
    base = root or knobs.repo_root()
    rname = repo_name or repo_id(base)
    ldir_prefix = knobs.dir_name("REFLECT_LOCAL_DIR", base) + "/"
    qdir_prefix = knobs.dir_name("REFLECT_QUESTIONS", base) + "/"
    steps_rel = _active_steps_rel(base)
    agent = os.environ.get("USER", "agent")
    anc = anchors if anchors is not None else (load_anchors(base) or {})
    overrides = _anchored_overrides(base, anc)
    out = []
    for raw in sorted(set(changed_paths or ())):
        raw_norm = str(raw).replace("\\", "/")
        rel = raw_norm if os.path.isabs(raw_norm) else raw_norm.lstrip("./")
        if not (rel.startswith(("zreflect/", ldir_prefix, qdir_prefix))
                or rel in trust_core.CONTROLLED_FILES or rel == steps_rel or rel in overrides):
            continue
        prev_ov, target_ov = overrides.get(rel, (None, None))
        if prev_ov is None and rel.startswith(qdir_prefix) and anc:
            prev_ov = "NONE"
        out.append(_file_request(base, rel, rname, agent, prev_override=prev_ov, target_override=target_ov))
    return out


def _http_err_detail(exc):
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        obj = json.loads(raw) if raw else {}
        return obj.get("detail") or obj.get("error") or raw or exc.reason
    except (OSError, ValueError):
        return str(exc.reason or exc)


def _approver_json(url, path, payload=None, *, timeout=3.0):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url + path, data=data, headers=headers,
                                 method="POST" if payload is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8"))
        return (body if isinstance(body, dict) else {}), None
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}: {_http_err_detail(exc)}"
    except (OSError, ValueError) as exc:
        return None, str(exc)


def _post_auto_sync(url, payload, out_path):
    resp, err = _approver_json(url, "/requests", payload, timeout=1.5)
    if err or resp is None:
        print(f"  · {err} ({payload['target_path']})", file=sys.stderr)
        return False
    if resp.get("receipt"):
        _save_receipts_to_bundle([resp["receipt"]], out_path)
        return True
    action = resp.get("action") or payload["action"]
    label = resp.get("display_id") or resp.get("id", "")
    if resp.get("status") == "pending":
        print(M("approval.request_submitted", id=label, status="pending",
                action=action, target=payload["target_path"], url=url))
    elif resp.get("status") in ("denied", "rejected_duplicate"):
        print("  · %s" % M("approval.request_denied", id=label, target=payload["target_path"],
                           reason=resp.get("deny_reason") or resp.get("status")), file=sys.stderr)
    return False


def _auto_sync_for_probs(base, anchors, probs):
    if not _has_git(base) or not (anchors.get("approver_pub") or "").strip():
        return False
    sync_codes = ("approval.receipt_required", "approval.scope_mismatch",
                  "approval.expired", "approval.hash_mismatch")
    targets = [p.params["target"] for p in probs
               if getattr(p, "code", "") in sync_codes and p.params.get("target")]
    if not targets:
        return False
    head_anc, _ = _baseline_anchors(base)
    rname = anchors.get("repo") or repo_id(base)
    reqs = build_requests(targets, root=base, repo_name=rname, anchors=head_anc or anchors)
    url, out_path = approver_config(base)
    synced = False
    for payload in reqs:
        synced = _post_auto_sync(url, payload, out_path) or synced
    return synced


# ---------------------------------------------------------------------------
# High-level Seal & Anchor Verification
# ---------------------------------------------------------------------------

def current_tree_sha(root=None, zdir=None, verified=False):
    """Return `tree_sha256` from `SEAL.json` (verifying disk files first unless `verified=True`)."""
    zd = zdir or knobs.zdir()
    data, err = load_seal(seal_path(zd))
    if err or not data:
        return None
    if not verified and verify_problems(root=root, zdir=zd):
        return None
    return data.get("tree_sha256") or trust_core.compute_tree_sha(data.get("files") or {})


def _suite_unsafe_files(root, zdir):
    if os.path.islink(zdir):
        return [M("seal.unlisted_file", file="zreflect")]
    probs = []
    for dirpath, dirnames, filenames in os.walk(zdir):
        for d in sorted(dirnames):
            dp = os.path.join(dirpath, d)
            if os.path.islink(dp):
                probs.append(M("seal.unlisted_file", file=os.path.relpath(dp, root).replace(os.sep, "/")))
        dirnames[:] = sorted(d for d in dirnames
                             if not os.path.islink(os.path.join(dirpath, d)) and d not in (".mypy_cache", ".ruff_cache"))
        for fname in sorted(filenames):
            full = os.path.join(dirpath, fname)
            if os.path.islink(full) or (fname.endswith((".pyc", ".pyo")) and os.path.basename(dirpath) != "__pycache__"):
                probs.append(M("seal.unlisted_file", file=os.path.relpath(full, root).replace(os.sep, "/")))
    return probs


def load_verified_seal(base, zd=None):
    """Load `zreflect/SEAL.json`, check file hashes and unsafe entries on disk, and return `(zdir, data, probs)`."""
    zdir = zd or os.path.join(base, "zreflect")
    sp = seal_path(zdir)
    data, err = load_seal(sp)
    if err or not data:
        return zdir, None, [err or M("seal.broken", path=sp)]
    unsafe = _suite_unsafe_files(base, zdir)
    if unsafe:
        return zdir, data, unsafe
    actual = {rel: _sha256_norm_file(os.path.join(base, rel)) for rel in _collect_suite_relpaths(base, zdir)}
    return zdir, data, trust_core.eval_seal_files(data.get("files"), actual, data.get("tree_sha256"))


def _verify_suite_receipt(rt, anchors, anc_tree, tree_sha, receipt):
    rec = receipt if receipt is not None else load_receipt(root=rt)
    return trust_core.verify_receipt(
        rec, repo_name=anchors.get("repo") or repo_id(rt), action=_FILE_EDIT,
        target=_SEAL_REL, prev_sha256=anc_tree, target_sha256=tree_sha,
        pub_b64=anchors.get("approver_pub"), pq_pub=anchors.get("pq_pub"),
        revoked_ids=anchors.get("revoked_ids") or [], verify_sig_fn=verify_signature,
    )


def _head_seal_file_sha(rt, ref="HEAD"):
    if not _has_git(rt):
        return None
    r = _git_run(rt, "show", f"{ref}:{_SEAL_REL}", text=False)
    return _sha256_bytes_norm(r.stdout) if (r is not None and r.returncode == 0) else None


def _require_anchors_or_head(base):
    anchors = load_anchors(base)
    if anchors is None:
        head, err = _baseline_anchors(base)
        if err or head is not None:
            return None, [M("approval.anchors_broken")]
        return None, []
    if not anchors:
        return None, [M("approval.anchors_broken")]
    return anchors, []


def _verify_seal_tree_or_file(rt, zd, data, anchors, head_anc, receipt, *, ref="HEAD"):
    tree_sha = data.get("tree_sha256") or trust_core.compute_tree_sha(data.get("files") or {})
    cur_file_sha = _sha256_norm_file(seal_path(zd)) or "DELETED"
    head_file_sha = _head_seal_file_sha(rt, ref=ref)
    if head_file_sha and cur_file_sha != head_file_sha:
        return _verify_suite_receipt(rt, anchors, head_file_sha, cur_file_sha, receipt)
    anc_tree = anchors.get("suite_tree_sha256")
    base_tree = (head_anc or {}).get("suite_tree_sha256")
    prev_tree = base_tree if (base_tree and tree_sha != base_tree) else anc_tree
    if prev_tree and tree_sha != prev_tree:
        return _verify_suite_receipt(rt, anchors, prev_tree, tree_sha, receipt)
    return []


def verify_problems(root=None, zdir=None, receipt=None):
    """Verify `zreflect/SEAL.json` integrity and require `file.edit` receipt if changed."""
    zd, rt = zdir or knobs.zdir(), root or knobs.tool_repo()
    zd, data, probs = load_verified_seal(rt, zd)
    if probs or not data:
        return probs
    anchors, anc_err = _require_anchors_or_head(rt)
    if anc_err or not anchors:
        return anc_err
    head_anc, err = _baseline_anchors(rt)
    if err:
        return [M("approval.anchors_broken")]
    return _verify_seal_tree_or_file(rt, zd, data, anchors, head_anc, receipt)


def reseal(targets, force_all=False, root=None, zdir=None):
    """Update `zreflect/SEAL.json` for `targets` (or all suite files when `force_all=True`)."""
    zd, rt = zdir or knobs.zdir(), root or knobs.tool_repo()
    old_data, _ = load_seal(seal_path(zd))
    old_files = dict((old_data or {}).get("files") or {})
    rels = _collect_suite_relpaths(rt, zd)
    norm_targets = set() if force_all else {t.replace("\\", "/").lstrip("./") for t in (targets or ())}
    for t in norm_targets:
        if t not in rels:
            return None, M("seal.unlisted_file", file=t)
    new_files = {
        rel: (_sha256_norm_file(os.path.join(rt, rel))
              if (force_all or rel in norm_targets or rel not in old_files) else old_files[rel])
        for rel in rels
    }
    tree = trust_core.compute_tree_sha(new_files)
    _write_json_atomic(seal_path(zd), {"files": new_files, "tree_sha256": tree}, indent=1)
    return tree, None


def verify_pr_base(base_ref, root=None, receipt=None):
    """Verify PR `ANCHORS.json` and `zreflect/SEAL.json` against `base_ref` (fail-closed)."""
    rt = root or knobs.repo_root()
    zd, data, disk_probs = load_verified_seal(rt, os.path.join(rt, "zreflect"))
    if disk_probs or not data:
        return disk_probs
    safe_ref = isinstance(base_ref, str) and bool(base_ref.strip()) and not base_ref.startswith("-")
    chk = _git_run(rt, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}") if (safe_ref and _has_git(rt)) else None
    if chk is None or chk.returncode != 0:
        return [M("approval.anchors_broken")]
    head_anc, err = _baseline_anchors(rt, ref=base_ref)
    if err:
        return [M("approval.anchors_broken")]
    if head_anc is None:
        return []
    cur_anc = load_anchors(rt)
    if not cur_anc:
        return [M("approval.anchors_broken")]
    rec = receipt if receipt is not None else load_receipt(root=rt)
    int_probs = trust_core.eval_anchors_diff(
        head_anc, cur_anc, repo_name=cur_anc.get("repo") or repo_id(rt),
        receipt=rec, verify_sig_fn=verify_signature,
    )
    if int_probs:
        return int_probs
    return _verify_seal_tree_or_file(rt, zd, data, cur_anc, head_anc, rec, ref=base_ref)


def _check_integrity(anchors, root, rec, *, baseline=None):
    head, err = (baseline, None) if baseline is not None else _baseline_anchors(root)
    if err:
        return [M("approval.anchors_broken")]
    return trust_core.eval_anchors_diff(
        head, anchors, receipt=rec, repo_name=anchors.get("repo") or repo_id(root),
        verify_sig_fn=verify_signature,
    )


def _run_anchor_gate(root, receipt, eval_fn):
    base = root or knobs.repo_root()
    anchors, anc_err = _require_anchors_or_head(base)
    if anc_err or anchors is None:
        return anc_err
    ctx = (
        anchors.get("repo") or repo_id(base),
        anchors.get("approver_pub"),
        anchors.get("revoked_ids") or [],
    )
    rec = receipt if receipt is not None else load_receipt(root=base)
    int_probs = _check_integrity(anchors, base, rec)
    if any(getattr(p, "code", "") == "approval.anchors_broken" for p in int_probs):
        return int_probs
    return int_probs + eval_fn(base, anchors, rec, ctx)


def check_knobs_anchor(root=None, receipt=None, now=None):
    """Verify `knobs.json`, policy files (incl. optional `steps.json`), and `reflect-local/*.py` against `ANCHORS.json`."""
    def _eval(base, anchors, rec, ctx):
        rname, pub, revoked = ctx
        pq_pub = anchors.get("pq_pub")
        kw = {"receipt": rec, "repo_name": rname, "pub_b64": pub, "pq_pub": pq_pub,
              "revoked_ids": revoked, "now": now, "verify_sig_fn": verify_signature}
        out = []
        if anchors.get("local_scripts") is not None:
            out += trust_core.eval_hash_map(anchors.get("local_scripts"), local_scripts_map(base), **kw)
        if "knobs_sha256" in anchors or os.path.isfile(os.path.join(base, _CONFIG_NAME)):
            cur_sha = _sha256_norm_file(os.path.join(base, _CONFIG_NAME)) or "NONE"
            prev_sha = anchors.get("knobs_sha256", "NONE")
            if cur_sha != prev_sha:
                out += trust_core.verify_receipt(
                    action=_FILE_EDIT, target=_CONFIG_NAME,
                    prev_sha256=prev_sha, target_sha256=cur_sha, **kw)
        pf_exp = anchors.get("policy_files")
        pf_act = policy_files_map(base, preserve_from=pf_exp)
        if "policy_files" in anchors or pf_act:
            out += trust_core.eval_hash_map(pf_exp, pf_act, **kw)
        return out

    return _run_anchor_gate(root, receipt, _eval)


def check_questions_against_anchor(files, root=None, receipt=None, qdir=None):
    """Verify `questions/*.md` changes against `ANCHORS.json`."""
    def _eval(base, anchors, rec, ctx):
        rname, pub, revoked = ctx
        pq_pub = anchors.get("pq_pub")
        cfg_qdir = knobs.dir_name("REFLECT_QUESTIONS", base)
        q_map = anchors.get("questions") or {}
        if qdir and qdir.rstrip("/") != cfg_qdir and any(k.startswith(cfg_qdir + "/") for k in q_map):
            return [M("approval.anchors_broken")]
        if qdir:
            q_map = {k: v for k, v in q_map.items() if k.startswith(qdir.rstrip("/") + "/")}
        probs = []
        for rel in sorted(set(q_map) | set(files)):
            cur = files.get(rel)
            probs += trust_core.eval_question_entry(
                rel, q_map.get(rel), trust_core.sha256_text(cur) if cur is not None else None,
                receipt=rec, repo_name=rname, pub=pub, pq_pub=pq_pub,
                revoked=revoked, verify_sig_fn=verify_signature)
        return probs

    return _run_anchor_gate(root, receipt, _eval)


# ---------------------------------------------------------------------------
# Init & Sync
# ---------------------------------------------------------------------------

def _add_preserved_policy_files(base, preserve_from, out):
    if not isinstance(preserve_from, dict):
        return
    for rel in sorted(preserve_from):
        if (rel in out or not isinstance(rel, str) or not rel
                or os.path.isabs(rel) or rel.startswith("/") or ".." in rel.split("/")):
            continue
        p = os.path.join(base, rel)
        sha = _sha256_norm_file(p) if os.path.isfile(p) else None
        if sha:
            out[rel] = sha


def policy_files_map(root=None, *, preserve_from=None):
    """Return `{relpath: sha256}` for active policy JSONs (incl. `REFLECT_STEPS`) plus any retired anchored files still on disk."""
    base = root or knobs.repo_root()
    out = {}
    for k in trust_core.POLICY_KNOBS:
        p = knobs.repo_path(k, base)
        sha = _sha256_norm_file(p) if (p and os.path.isfile(p)) else None
        if p and sha:
            out[os.path.relpath(p, base).replace("\\", "/")] = sha
    sp = knobs.repo_path("REFLECT_STEPS", base) or os.path.join(base, _STEPS_JSON)
    sha = _sha256_norm_file(sp) if (os.path.isfile(sp) and not os.path.islink(sp)) else None
    if sha:
        out[_anchor_key(sp, base)] = sha
    _add_preserved_policy_files(base, preserve_from, out)
    return out


def _build_anchors(root, pub_b64=None, pq_pub=None):
    files = doc.collect_questions(root=root)
    seal_d, _ = load_seal(seal_path(os.path.join(root, "zreflect")))
    pub = pub_b64 if pub_b64 is not None else load_system_pub("signing_pub.pem")
    if not (isinstance(pub, str) and pub.strip()):
        sys_pub = os.path.join(default_system_pub_dir(), "signing_pub.pem")
        raise RuntimeError(f"missing approver public key: install signing_pub.pem at {sys_pub} or pass --pub <path>")
    head_anc, head_err = _baseline_anchors(root)
    preserve_pf = (head_anc if (head_anc is not None and not head_err) else (load_anchors(root) or {})).get("policy_files")
    out = {
        "schema": trust_core.ANCHOR_SCHEMA,
        "repo": repo_id(root),
        "approver_pub": pub,
        "revoked_ids": [],
        "suite_tree_sha256": (seal_d or {}).get("tree_sha256") or "",
        "knobs_sha256": _sha256_norm_file(os.path.join(root, _CONFIG_NAME)) or "NONE",
        "local_scripts": local_scripts_map(root),
        "policy_files": policy_files_map(root, preserve_from=preserve_pf),
        "questions": {k: trust_core.sha256_text(v) for k, v in sorted(files.items())},
    }
    pq = load_system_pub("pq_signing_pub.pem") if pq_pub is None else (pq_pub or None)
    if pq:
        out["pq_pub"] = pq
    return out


def init_anchors(root=None, pub_b64=None, pq_pub=None):
    """Initialize `<repo>/ANCHORS.json` schema v2 if absent."""
    base = root or knobs.repo_root()
    if os.path.exists(os.path.join(base, ANCHORS_FILE)):
        return 1
    write_anchors(base, _build_anchors(base, pub_b64=pub_b64, pq_pub=pq_pub))
    return 0


def gc_receipts(root=None, *, now=None):
    """Prune expired, wrong-repo, inactive-action, revoked, and duplicate receipts from the local bundle."""
    if os.environ.get(RECEIPT_ENV):
        return 0
    base = root or knobs.repo_root()
    out_path = _default_receipt_path(base)
    items = _read_bundle_items(out_path) if os.path.isfile(out_path) else []
    if not items:
        return 0
    cur_now = now or trust_core.datetime.now(trust_core.timezone.utc)
    anc, (head_anc, _) = load_anchors(base), _baseline_anchors(base)
    rname = (anc or {}).get("repo") or (head_anc or {}).get("repo") or repo_id(base)
    revoked_ids = set((anc or {}).get("revoked_ids") or ()) | set((head_anc or {}).get("revoked_ids") or ())
    best: dict[tuple, tuple] = {}
    for idx, rec in enumerate(items):
        b = trust_core.receipt_body(rec)
        exp = trust_core.parse_iso(b.get("expires_at"))
        if (exp is None or exp <= cur_now or b.get("repo") != rname
                or b.get("action") not in trust_core.ACTIVE_RECEIPT_ACTIONS
                or trust_core.is_revoked(b, revoked_ids) is not None):
            continue
        key = _bundle_rec_key(rec)
        cur = best.get(key)
        if cur is None or (exp, -idx) > (cur[0], -cur[1]):
            best[key] = (exp, idx, rec)
    kept = [rec for _exp, _idx, rec in sorted(best.values(), key=lambda e: e[1])]
    removed = len(items) - len(kept)
    if removed > 0:
        _write_json_atomic(out_path, {"receipts": kept})
    return removed


def _build_synced_anchors(root, anchors, head):
    synced = _build_anchors(root, pub_b64=anchors.get("approver_pub"), pq_pub=anchors.get("pq_pub") or "")
    synced["repo"] = anchors.get("repo") or synced["repo"]
    synced["revoked_ids"] = sorted(
        set(anchors.get("revoked_ids") or ()) | set((head or {}).get("revoked_ids") or ())
    )
    return synced


def _try_converge_split_baseline(root, anchors):
    head_anc, err = _baseline_anchors(root)
    if err or head_anc is None or anchors == head_anc:
        return None, None
    rec = load_receipt(root=root)
    int_probs = _check_integrity(anchors, root, rec)
    if int_probs:
        return None, int_probs
    synced = _build_synced_anchors(root, anchors, head_anc)
    zd, data, disk_probs = load_verified_seal(root, os.path.join(root, "zreflect"))
    if disk_probs or not data:
        return None, disk_probs
    conv_probs = _verify_seal_tree_or_file(root, zd, data, head_anc, head_anc, rec) + _check_integrity(synced, root, rec, baseline=head_anc)
    return (None, conv_probs) if conv_probs else (synced, None)


def _sync_settled(root, *, fetcher=None):
    try:
        count, rname, out_path = pull_receipts(root, fetcher=fetcher)
    except (OSError, ValueError) as exc:
        return fatal(str(exc))
    print(M("approval.pulled", count=count, repo=rname, path=out_path))
    gc_receipts(root)
    anchors = load_anchors(root)
    if not anchors:
        return 2
    head, _err = _baseline_anchors(root)
    probs = _all_anchor_probs(root)
    if probs:
        synced, conv_probs = _try_converge_split_baseline(root, anchors)
        if synced is None:
            for p in (conv_probs or probs):
                print(p, file=sys.stderr)
            return 2
    else:
        synced = _build_synced_anchors(root, anchors, head)
    write_anchors(root, synced)
    print(M("approval.anchors_synced", count=len(synced.get("questions") or {})))
    return 0


# ---------------------------------------------------------------------------
# Selftest Helpers
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _with_gate_repo(dst):
    old_repo = os.environ.get(knobs.ENV_ROOT)
    os.environ[knobs.ENV_ROOT] = dst
    try:
        yield
    finally:
        if old_repo is None:
            os.environ.pop(knobs.ENV_ROOT, None)
        else:
            os.environ[knobs.ENV_ROOT] = old_repo


def _mk_ed25519():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,  # noqa: PLC0415
        )
    except ImportError:
        return None, None
    priv = Ed25519PrivateKey.generate()
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    return priv, pub_pem


def _sign_rec(priv, rec):
    return {**rec, "sig": base64.b64encode(priv.sign(trust_core.canonical_json(rec))).decode("ascii")}


def _mk_anc(repo, pub, **kw):
    out: dict[str, Any] = {
        "schema": 2, "repo": repo, "approver_pub": pub, "revoked_ids": [],
        "knobs_sha256": "NONE", "local_scripts": {}, "questions": {},
    }
    out.update(kw)
    return out


def _crypto_unavailable_ok():
    if os.environ.get("CI"):
        return False
    print("SKIP: cryptography unavailable", file=sys.stderr)
    return True


def _mk_git_repo(path, *, branch=None, files=None, commit=None):
    genv = _clean_git_env()
    subprocess.run(["git", "init", "-q"] + (["-b", branch] if branch else []) + [path], check=True, env=genv)
    subprocess.run(["git", "-C", path, "config", "user.email", "t@e.com"], check=True, env=genv)
    subprocess.run(["git", "-C", path, "config", "user.name", "t"], check=True, env=genv)
    for rel, content in (files or {}).items():
        full = os.path.join(path, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if isinstance(content, (bytes, bytearray)):
            with open(full, "wb") as bfh:
                bfh.write(content)
        else:
            with open(full, "w", encoding="utf-8") as tfh:
                tfh.write(content)
    if commit is not None:
        _git_commit(path, commit, env=genv)
    return genv


def _git_commit(path, msg, paths=("-A",), *, env=None):
    genv = env if env is not None else _clean_git_env()
    subprocess.run(["git", "-C", path, "add", *paths], check=True, env=genv)
    subprocess.run(["git", "-C", path, "commit", "-qm", msg], check=True, env=genv)


# ---------------------------------------------------------------------------
# Selftests
# ---------------------------------------------------------------------------

def _selftest_local_scripts_anchor():
    pub_b64 = base64.b64encode(b"0" * 32).decode("ascii")
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "reflect-local"))
        hook_p = os.path.join(d, "reflect-local", "hook.py")
        meas_p = os.path.join(d, "reflect-local", "measure_app.py")
        with open(hook_p, "w", encoding="utf-8") as fh:
            fh.write("# custom consumer hook\n")
        with open(meas_p, "w", encoding="utf-8") as fh:
            fh.write("def measure():\n    return {}\n")
        anc = _mk_anc(_TEST_CONSUMER, pub_b64, suite_tree_sha256="0" * 64, local_scripts=local_scripts_map(d))
        write_anchors(d, anc)
        with open(hook_p, "w", encoding="utf-8") as fh:
            fh.write("# disarmed\n")
        return [p.code for p in check_knobs_anchor(root=d, receipt={"receipts": []})] == ["approval.receipt_required"]


def _selftest_reseal_approval():
    with tempfile.TemporaryDirectory() as rt:
        zd = os.path.join(rt, "zreflect")
        os.makedirs(zd)
        open(os.path.join(zd, "a.py"), "w", encoding="utf-8").write("x = 1\n")
        tree, err = reseal(["zreflect/a.py"], force_all=True, root=rt, zdir=zd)
        if err or not tree:
            return False
        unlisted_p = os.path.join(zd, "new_unsealed.py")
        open(unlisted_p, "w", encoding="utf-8").write("y = 2\n")
        if [p.code for p in verify_problems(root=rt, zdir=zd, receipt={"receipts": []})] != ["seal.unlisted_file"]:
            return False
        os.remove(unlisted_p)
        write_anchors(rt, _mk_anc(_TEST_ORG, "PUB", suite_tree_sha256="0" * 64))
        return [p.code for p in verify_problems(root=rt, zdir=zd, receipt={"receipts": []})] == ["approval.receipt_required"]


def _selftest_crlf_and_verify():
    with tempfile.TemporaryDirectory() as rt:
        os.makedirs(os.path.join(rt, ".git"))
        lf_p, crlf_p = os.path.join(rt, "lf.json"), os.path.join(rt, "crlf.json")
        open(lf_p, "wb").write(b'{\n  "k": "v"\n}\n')
        open(crlf_p, "wb").write(b'{\r\n  "k": "v"\r\n}\r\n')
        h_lf, h_crlf = _sha256_norm_file(lf_p), _sha256_norm_file(crlf_p)
        if not h_lf or h_lf != h_crlf or _sha256_bytes_norm(b'{\n  "k": "v"\n}\n') != h_crlf:
            return False
        seen: dict[str, bool] = {}
        orig = globals()["_post_auto_sync"]
        globals()["_post_auto_sync"] = lambda _u, p, _o: seen.setdefault(p["target_path"], True)
        try:
            probs = [M("approval.receipt_required", action=_FILE_EDIT, target=_CONFIG_NAME)]
            if (not _auto_sync_for_probs(rt, {"approver_pub": "x"}, probs)
                    or seen.get(_CONFIG_NAME) is not True or len(seen) != 1):
                return False
        finally:
            globals()["_post_auto_sync"] = orig
    ok, err = verify_signature(b"msg", "AA==", base64.b64encode(b"0" * 32).decode("ascii"))
    return (not ok) and err in ("signature_invalid", "crypto_unavailable")


def _selftest_no_http_on_verify():
    with tempfile.TemporaryDirectory() as rt:
        _mk_git_repo(rt, files={"zreflect/a.py": "x = 1\n"})
        reseal(["zreflect/a.py"], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        write_anchors(rt, _mk_anc(_TEST_ORG, "PUB", suite_tree_sha256="0" * 64))
        if (not verify_problems(root=rt, zdir=os.path.join(rt, "zreflect"), receipt={"receipts": []})
                or check_knobs_anchor(root=rt, receipt={"receipts": []})
                or not check_questions_against_anchor({"questions/01.md": "x"}, root=rt, receipt={"receipts": []})):
            return False
        open(os.path.join(rt, _CONFIG_NAME), "w", encoding="utf-8").write("{}\n")
        cnt, rname, out_p = pull_receipts(
            root=rt, fetcher=lambda _u, _r: [{"payload": {"repo": "r/x", "action": _FILE_EDIT, "target_path": "x", "expires_at": 1}, "sig": "s"}],
        )
        if cnt != 1 or not rname or not os.path.isfile(out_p):
            return False
        if _sync_settled(rt, fetcher=lambda _u, _r: (_ for _ in ()).throw(OSError("offline"))) != 2:
            return False
        write_anchors(rt, _mk_anc("r/x", "PUB", knobs_sha256=_sha256_norm_file(os.path.join(rt, _CONFIG_NAME))))
        with _with_gate_repo(rt):
            if _sync_settled(rt, fetcher=lambda _u, _r: []) != 0:
                return False
        return not (load_receipt(path=out_p) or {}).get("receipts")


def _selftest_worktree_and_baseline():
    with tempfile.TemporaryDirectory() as rt:
        genv = _mk_git_repo(rt, files={_CONFIG_NAME: '{"REFLECT_OFF_GATES": "doctor.py"}\n'}, commit="init")
        wt = os.path.join(rt, ".wt-tmp")
        subprocess.run(["git", "-C", rt, "worktree", "add", "--detach", "-q", wt, "HEAD"], check=True, env=genv)
        try:
            if os.path.realpath(_default_receipt_path(wt)) != os.path.realpath(_default_receipt_path(rt)):
                return False
        finally:
            subprocess.run(["git", "-C", rt, "worktree", "remove", "--force", wt], check=False, env=genv)
        reqs = build_requests([_CONFIG_NAME], root=rt, repo_name=_TEST_ORG,
                              anchors=_mk_anc(_TEST_ORG, "PUB", suite_tree_sha256="0" * 64, knobs_sha256="anchored_prev_sha"))
        return len(reqs) == 1 and reqs[0]["prev_sha256"] == "anchored_prev_sha"


def _selftest_cli_flows():
    with tempfile.TemporaryDirectory() as rt:
        sub = os.path.join(rt, "subrepo")
        os.makedirs(os.path.join(sub, "pkg", "inner"))
        genv = _mk_git_repo(sub)
        if os.path.realpath(_default_receipt_path(os.path.join(sub, "pkg", "inner"))) != os.path.realpath(os.path.join(sub, ".git", _RECEIPT_FILE)):
            return False
        if build_requests(["doctor.py"], root=sub, repo_name="r/x") != []:
            return False
        open(os.path.join(sub, _CONFIG_NAME), "w", encoding="utf-8").write('{"REFLECT_LOCAL_DIR": "cfg-local"}\n')
        saved = os.environ.pop("REFLECT_LOCAL_DIR", None)
        try:
            default_ldir = knobs.dir_name("REFLECT_LOCAL_DIR", None)
            if knobs.dir_name("REFLECT_LOCAL_DIR", sub) != "cfg-local":
                return False
            os.environ["REFLECT_LOCAL_DIR"] = "env-local"
            if knobs.dir_name("REFLECT_LOCAL_DIR", sub) != "cfg-local" or knobs.dir_name("REFLECT_LOCAL_DIR", None) != default_ldir:
                return False
        finally:
            os.environ.pop("REFLECT_LOCAL_DIR", None)
            if saved is not None:
                os.environ["REFLECT_LOCAL_DIR"] = saved
        r1 = {"payload": {"repo": "r/x", "action": _FILE_EDIT, "target_path": "x", "prev_sha256": "p1", "target_sha256": "t2", "id": "rec-new"}, "sig": "s2"}
        r2 = {"payload": {"repo": "r/x", "action": _FILE_EDIT, "target_path": "x", "prev_sha256": "p0", "target_sha256": "t1", "id": "rec-old"}, "sig": "s1"}
        pull_receipts(root=sub, fetcher=lambda _u, _r: [r1, r2])
        loaded = load_receipt(path=os.path.join(sub, ".git", _RECEIPT_FILE))
        if not (isinstance(loaded, dict) and len(loaded.get("receipts") or []) == 2):
            return False
        write_anchors(sub, {"schema": 2, "repo": "r/x"})
        _git_commit(sub, "anc", (ANCHORS_FILE,), env=genv)
        subprocess.run(["git", "-C", sub, "rm", "-q", ANCHORS_FILE], check=True, env=genv)
        if ([p.code for p in check_knobs_anchor(root=sub, receipt={"receipts": []})] != ["approval.anchors_broken"]
                or not _require_anchors_or_head(sub)[1]):
            return False
        open(os.path.join(sub, ANCHORS_FILE), "w", encoding="utf-8").write("{")
        return bool(_require_anchors_or_head(sub)[1])


def _selftest_security_edges():
    with tempfile.TemporaryDirectory() as rt:
        list_b = os.path.join(rt, "list.json")
        pay = {"id": "rec-sec", "repo": "r/x", "action": _FILE_EDIT, "target_path": "a", "prev_sha256": "p0", "target_sha256": "t1"}
        _write_json_atomic(list_b, [{"payload": pay, "sig": "s1"}])
        _save_receipts_to_bundle([{"payload": {**pay, "target_path": "b", "prev_sha256": "p1", "target_sha256": "t2"}, "sig": "s2"}], list_b)
        if len((load_receipt(path=list_b) or {}).get("receipts") or ()) != 2:
            return False
        bad_b = os.path.join(rt, "bad.json")
        open(bad_b, "w", encoding="utf-8").write("{")
        try:
            _save_receipts_to_bundle([{"payload": pay, "sig": "s2"}], bad_b)
            return False
        except ValueError:
            pass
    probs = trust_core.eval_question_entry(
        "questions/01.md", 123, trust_core.sha256_text("# Q\n"),
        receipt={"receipts": []}, repo_name="r/x", pub="PUB", revoked=(), verify_sig_fn=verify_signature)
    return [p.code for p in probs] == ["approval.anchors_broken"]


def _check_pq_anchor_matrix(repo_rt, priv, pq_priv, mldsa_mod):
    k_sha = _sha256_norm_file(os.path.join(repo_rt, _CONFIG_NAME))
    pay = {"id": "rec-pq-1", "repo": _TEST_ORG, "action": _FILE_EDIT, "target_path": _CONFIG_NAME,
           "prev_sha256": "NONE", "target_sha256": k_sha, "expires_at": _EXP_FUTURE}
    raw = trust_core.canonical_json(pay)
    sig_b64 = base64.b64encode(priv.sign(raw)).decode("ascii")
    pq_b64 = base64.b64encode(pq_priv.sign(raw)).decode("ascii")
    bad_pq = base64.b64encode(mldsa_mod.MLDSA65PrivateKey.generate().sign(raw)).decode("ascii")
    hyb = {**pay, "sig": sig_b64, "pq_sig": pq_b64}
    if (check_knobs_anchor(root=repo_rt, receipt=hyb) != []
            or [p.code for p in check_knobs_anchor(root=repo_rt, receipt={**pay, "sig": sig_b64})] != ["approval.signature_invalid"]
            or [p.code for p in check_knobs_anchor(root=repo_rt, receipt={**pay, "sig": sig_b64, "pq_sig": bad_pq})] != ["approval.signature_invalid"]):
        return False
    orig_mldsa = globals()["_mldsa_mod"]
    globals()["_mldsa_mod"] = lambda: None
    try:
        return [p.code for p in check_knobs_anchor(root=repo_rt, receipt=hyb)] == ["approval.crypto_unavailable"]
    finally:
        globals()["_mldsa_mod"] = orig_mldsa


def _selftest_multi_alg_and_pq():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric import ed25519, rsa  # noqa: PLC0415
    except ImportError:
        return _crypto_unavailable_ok()
    mldsa_mod = _mldsa_mod()
    if mldsa_mod is None:
        return _crypto_unavailable_ok()
    for priv in (ed25519.Ed25519PrivateKey.generate(), mldsa_mod.MLDSA65PrivateKey.generate()):
        pub_pem = priv.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
        sig_b64 = base64.b64encode(priv.sign(b"probe")).decode("ascii")
        if verify_signature(b"probe", sig_b64, pub_pem) != (True, None) or verify_signature(b"tampered", sig_b64, pub_pem)[0]:
            return False
    rsa_pub = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    if verify_signature(b"probe", base64.b64encode(b"x").decode("ascii"), rsa_pub) != (False, "signature_invalid"):
        return False
    with tempfile.TemporaryDirectory() as rt:
        kdir = os.path.join(rt, "keys")
        if _cmd_keygen(["--keygen", kdir, "--pq"]) != 0:
            return False
        priv = serialization.load_pem_private_key(open(os.path.join(kdir, "signing_key.pem"), "rb").read(), password=None)
        pq_priv = serialization.load_pem_private_key(open(os.path.join(kdir, "pq_signing_key.pem"), "rb").read(), password=None)
        pub_pem = open(os.path.join(kdir, "signing_pub.pem"), encoding="utf-8").read()
        pq_pub_pem = open(os.path.join(kdir, "pq_signing_pub.pem"), encoding="utf-8").read()
        repo_rt = os.path.join(rt, "repo")
        os.makedirs(repo_rt)
        open(os.path.join(repo_rt, _CONFIG_NAME), "w", encoding="utf-8").write("{}\n")
        write_anchors(repo_rt, _mk_anc(_TEST_ORG, pub_pem, pq_pub=pq_pub_pem))
        return _check_pq_anchor_matrix(repo_rt, priv, pq_priv, mldsa_mod)


def _selftest_signed_key_rotation():
    old_priv, old_pub = _mk_ed25519()
    new_priv, new_pub = _mk_ed25519()
    if old_priv is None or new_priv is None:
        return _crypto_unavailable_ok()
    with tempfile.TemporaryDirectory() as rt:
        genv = _mk_git_repo(rt, files={_DOC_REL: "RULES = ()\n"})
        reseal([_DOC_REL], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        old_anc = _mk_anc(_TEST_ORG, old_pub)
        write_anchors(rt, old_anc)
        _git_commit(rt, "init", (ANCHORS_FILE, _SEAL_REL, _DOC_REL), env=genv)
        write_anchors(rt, dict(old_anc, approver_pub=new_pub))
        probs = check_knobs_anchor(root=rt, receipt={"receipts": []})
        reqs = build_requests([ANCHORS_FILE], root=rt, repo_name=_TEST_ORG, anchors=old_anc)
        if [p.code for p in probs] != ["approval.receipt_required"] or len(reqs) != 1 or reqs[0]["action"] != trust_core.KEY_ROTATE_ACTION:
            return False
        pay = {"id": "rec-rot-1", "repo": _TEST_ORG, "action": trust_core.KEY_ROTATE_ACTION,
               "target_path": ANCHORS_FILE, "prev_sha256": reqs[0]["prev_sha256"],
               "target_sha256": reqs[0]["target_sha256"], "expires_at": _EXP_FUTURE}
        if [p.code for p in check_knobs_anchor(root=rt, receipt=_sign_rec(new_priv, pay))] != ["approval.signature_invalid"]:
            return False
        valid_rec = _sign_rec(old_priv, pay)
        if check_knobs_anchor(root=rt, receipt=valid_rec) != []:
            return False
        with _with_gate_repo(rt):
            if _sync_settled(rt, fetcher=lambda _u, _r: [valid_rec]) != 0:
                return False
        return (load_anchors(rt) or {}).get("approver_pub") == new_pub


def _check_pr_base_anchor_transitions(rt, base_anc, t2, genv):
    write_anchors(rt, dict(base_anc, suite_tree_sha256=""))
    _git_commit(rt, "clear-tree", (ANCHORS_FILE,), env=genv)
    if [p.code for p in verify_pr_base("HEAD~2", root=rt, receipt={"receipts": []})] != ["approval.anchors_broken"]:
        return False
    old_anc = dict(base_anc, suite_seq=61, upstream_repo="ArchivalEra/Einfacht",
                   upstream_workflow="ArchivalEra/Einfacht/.github/workflows/attest-suite.yml",
                   upstream_ref="refs/heads/main", suite_tree_sha256=t2)
    write_anchors(rt, old_anc)
    _git_commit(rt, "old-schema", (ANCHORS_FILE,), env=genv)
    write_anchors(rt, dict(base_anc, suite_tree_sha256=t2))
    if verify_pr_base("HEAD", root=rt, receipt={"receipts": []}) != []:
        return False
    write_anchors(rt, dict(base_anc, approver_pub=""))
    _git_commit(rt, "weaken-pub", (ANCHORS_FILE,), env=genv)
    return [p.code for p in verify_pr_base("HEAD~4", root=rt, receipt={"receipts": []})] == ["approval.anchors_broken"]


def _selftest_pr_base_verification():
    priv, pub_pem = _mk_ed25519()
    if priv is None:
        return _crypto_unavailable_ok()
    with tempfile.TemporaryDirectory() as rt:
        zd = os.path.join(rt, "zreflect")
        genv = _mk_git_repo(rt, branch="main", files={_DOC_REL: "RULES = ()\n"})
        tree, err = reseal([_DOC_REL], force_all=True, root=rt, zdir=zd)
        if err or not tree:
            return False
        base_anc = _mk_anc(_TEST_ORG, pub_pem, suite_tree_sha256=tree)
        write_anchors(rt, base_anc)
        _git_commit(rt, "base", (ANCHORS_FILE, _SEAL_REL, _DOC_REL), env=genv)
        if verify_pr_base("main", root=rt, receipt={"receipts": []}) != []:
            return False
        old_seal_sha = _sha256_norm_file(seal_path(zd))
        open(os.path.join(zd, _DOC_NAME), "w", encoding="utf-8").write("RULES = ('v2',)\n")
        t2, err2 = reseal([_DOC_REL], force_all=True, root=rt, zdir=zd)
        if err2 or not t2:
            return False
        write_anchors(rt, dict(base_anc, suite_tree_sha256=t2))
        _git_commit(rt, "seal-update", (ANCHORS_FILE, _SEAL_REL, _DOC_REL), env=genv)
        if [p.code for p in verify_pr_base("HEAD~1", root=rt, receipt={"receipts": []})] != ["approval.receipt_required"]:
            return False
        new_seal_sha = _sha256_norm_file(seal_path(zd))
        rec = _sign_rec(priv, {
            "id": "rec-seal-1", "repo": _TEST_ORG, "action": _FILE_EDIT,
            "target_path": _SEAL_REL, "prev_sha256": old_seal_sha,
            "target_sha256": new_seal_sha, "expires_at": _EXP_FUTURE,
        })
        return verify_pr_base("HEAD~1", root=rt, receipt=rec) == [] and _check_pr_base_anchor_transitions(rt, base_anc, t2, genv)


def _selftest_receipt_gc():
    from unittest.mock import patch  # noqa: PLC0415
    with tempfile.TemporaryDirectory() as rt:
        genv = _mk_git_repo(rt, branch="main")
        write_anchors(rt, _mk_anc(_TEST_ORG, "PUB", revoked_ids=["rev1"], knobs_sha256="k0"))
        _git_commit(rt, "base", (ANCHORS_FILE,), env=genv)
        base_r = {"repo": _TEST_ORG, "action": _FILE_EDIT, "target_path": "questions/1.md", "prev_sha256": "p0", "target_sha256": "t1"}
        items = [
            {**base_r, "id": "ret", "action": "suite." + "release", "expires_at": _EXP_FUTURE},
            {**base_r, "id": "wr", "repo": "other/r", "expires_at": _EXP_FUTURE},
            {**base_r, "id": "rev1", "expires_at": _EXP_FUTURE},
            {**base_r, "id": "exp", "expires_at": "2000-01-01T00:00:00+00:00"},
            {**base_r, "id": "dup-old", "expires_at": "2090-01-01T00:00:00+00:00"},
            {**base_r, "id": "dup-new", "expires_at": "2098-01-01T00:00:00+00:00"},
        ]
        bp = _default_receipt_path(rt)
        _write_json_atomic(bp, {"receipts": items})
        with patch.dict(os.environ, {RECEIPT_ENV: bp}):
            if gc_receipts(rt) != 0 or len(_read_bundle_items(bp)) != 6:
                return False
        gc_receipts(rt)
        return [r.get("id") for r in _read_bundle_items(bp)] == ["dup-new"]


def _selftest_split_baseline_convergence():
    priv, pub = _mk_ed25519()
    if priv is None:
        return _crypto_unavailable_ok()
    with tempfile.TemporaryDirectory() as rt:
        q_rel = "questions/01.md"
        qv = [f"```json\n{json.dumps({'status': 'ready-for-agent', 'settling': {'kind': 'command', 'steps': [{'argv': ['python3', '-c', '0']}]}})}\n```\n# t{i}\n" for i in (1, 2, 3, 4)]
        genv = _mk_git_repo(rt, branch="main", files={_DOC_REL: "RULES = ()\n", q_rel: qv[0]})
        q_abs = os.path.join(rt, q_rel)
        reseal([_DOC_REL], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        with _with_gate_repo(rt):
            head_anc = _build_anchors(rt, pub_b64=pub)
            head_anc["repo"] = _TEST_ORG
            write_anchors(rt, head_anc)
            _git_commit(rt, "init", (ANCHORS_FILE, _SEAL_REL, _DOC_REL, q_rel), env=genv)
            s1, s2, s3 = (trust_core.sha256_text(x) for x in qv[:3])
            r12 = _sign_rec(priv, {"id": "r-12", "repo": _TEST_ORG, "action": _FILE_EDIT, "target_path": q_rel, "prev_sha256": s1, "target_sha256": s2, "expires_at": _EXP_FUTURE})
            r13 = _sign_rec(priv, {"id": "r-13", "repo": _TEST_ORG, "action": _FILE_EDIT, "target_path": q_rel, "prev_sha256": s1, "target_sha256": s3, "expires_at": _EXP_FUTURE})
            open(q_abs, "w", encoding="utf-8").write(qv[1])
            if _sync_settled(rt, fetcher=lambda _u, _r: [r12]) != 0:
                return False
            open(q_abs, "w", encoding="utf-8").write(qv[2])
            pull_receipts(rt, fetcher=lambda _u, _r: [r12, r13])
            if [p.code for p in _all_anchor_probs(rt)] != ["approval.hash_mismatch"] or _sync_settled(rt, fetcher=lambda _u, _r: [r12, r13]) != 0:
                return False
            if (load_anchors(rt) or {})["questions"][q_rel] != s3 or _all_anchor_probs(rt) != []:
                return False
            open(q_abs, "w", encoding="utf-8").write(qv[3])
            if _sync_settled(rt, fetcher=lambda _u, _r: [r12, r13]) != 2:
                return False
            open(q_abs, "w", encoding="utf-8").write(qv[2])
            write_anchors(rt, dict(load_anchors(rt) or {}, questions={q_rel: "tampered"}))
            return _sync_settled(rt, fetcher=lambda _u, _r: [r13]) == 2


def _selftest_windows_system_pub_paths():
    from unittest.mock import patch  # noqa: PLC0415
    with patch.object(os, "name", "posix"):
        if default_system_pub_dir() != "/etc/einfacht-approver":
            return False
    with tempfile.TemporaryDirectory() as td, patch.object(os, "name", "nt"), patch.dict(os.environ, {"PROGRAMDATA": td}):
        sys_dir = default_system_pub_dir()
        os.makedirs(sys_dir, exist_ok=True)
        pub_pem = "-----BEGIN PUBLIC KEY-----\nWINPUB\n-----END PUBLIC KEY-----\n"
        open(os.path.join(sys_dir, "signing_pub.pem"), "w", encoding="utf-8").write(pub_pem)
        return sys_dir.startswith(td) and load_system_pub("signing_pub.pem") == pub_pem


def _selftest_submit_reconcile():
    with tempfile.TemporaryDirectory() as rt:
        genv = _mk_git_repo(rt, files={"zreflect/a.py": "x = 1\n"})
        tree, _ = reseal(["zreflect/a.py"], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        write_anchors(rt, _mk_anc(_TEST_ORG, "PUB", suite_tree_sha256=tree))
        _git_commit(rt, "init", (ANCHORS_FILE, _SEAL_REL, "zreflect/a.py"), env=genv)
        calls: list[tuple[str, dict | None]] = []
        orig_json = globals()["_approver_json"]
        def _rec_post(_u, p, pl=None, **_kw):
            calls.append((p, pl))
            return {"id": "req-1", "status": "pending", "action": (pl or {}).get("action", "")}, None
        with _with_gate_repo(rt):
            try:
                globals()["_approver_json"] = _rec_post
                if _cmd_submit([]) != 0 or calls:
                    return False
                write_anchors(rt, {"schema": 2, "repo": "other/repo", "approver_pub": "PUB"})
                if _cmd_submit([]) == 0 or calls:
                    return False
                write_anchors(rt, _mk_anc(_TEST_ORG, "PUB", suite_tree_sha256="0" * 64))
                return _cmd_submit([]) == 1 and [c[0] for c in calls] == ["/requests"]
            finally:
                globals()["_approver_json"] = orig_json


def _selftest_auto_mode():
    priv, pub_pem = _mk_ed25519()
    if priv is None:
        return _crypto_unavailable_ok()
    with tempfile.TemporaryDirectory() as rt:
        genv = _mk_git_repo(rt, files={"zreflect/a.py": "x = 1\n"})
        tree, _ = reseal(["zreflect/a.py"], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        write_anchors(rt, _mk_anc(_TEST_ORG, pub_pem, suite_tree_sha256=tree))
        _git_commit(rt, "pub", (ANCHORS_FILE, _SEAL_REL, "zreflect/a.py"), env=genv)
        open(os.path.join(rt, _CONFIG_NAME), "w", encoding="utf-8").write('{"REFLECT_READMES": "README.md"}\n')
        ksha = _sha256_norm_file(os.path.join(rt, _CONFIG_NAME))
        rec_ok = _sign_rec(priv, {"id": "r-auto-1", "repo": _TEST_ORG, "action": _FILE_EDIT, "target_path": _CONFIG_NAME, "prev_sha256": "NONE", "target_sha256": ksha, "expires_at": _EXP_FUTURE})
        poll_n = {"n": 0}
        orig_json, orig_sleep = globals()["_approver_json"], time.sleep
        def _mock_flow(_u, path, payload=None, **_kw):
            if path == "/requests":
                return {"id": "req-1", "status": "pending", "action": (payload or {}).get("action", "")}, None
            poll_n["n"] += 1
            return {"repo": _TEST_ORG, "receipts": [] if poll_n["n"] < 2 else [rec_ok], "pending_count": 1 if poll_n["n"] < 2 else 0}, None
        with _with_gate_repo(rt):
            try:
                time.sleep = lambda _s: None
                globals()["_approver_json"] = lambda _u, _p, _pl=None, **_kw: ({"repo": _TEST_ORG, "receipts": []}, None)
                if _main_cli(["--auto"]) != 2:
                    return False
                globals()["_approver_json"] = _mock_flow
                if _main_cli(["--auto", "180"]) != 0 or poll_n["n"] != 3 or (load_anchors(rt) or {}).get("knobs_sha256") != ksha:
                    return False
                if _main_cli(["--auto", "30"]) != 2 or _main_cli(["--auto=abc"]) != 2 or _main_cli(["--auto", "--submit"]) != 2:
                    return False
                globals()["_approver_json"] = lambda _u, _p, _pl=None, **_kw: ({"repo": _TEST_ORG, "receipts": [], "pending_count": 1}, None)
                ticks = iter([0.0, 0.0, 121.0])
                return _wait_pending_clear(DEFAULT_APPROVER_URL, _TEST_ORG, 120, mono_fn=lambda: next(ticks, 121.0)) == 1
            finally:
                globals()["_approver_json"], time.sleep = orig_json, orig_sleep


def _selftest_file_request_content_bounds():
    with tempfile.TemporaryDirectory() as rt:
        os.makedirs(os.path.join(rt, "zreflect"))
        for rel, raw, expected_len in (
            ("zreflect/ok.py", b"a" * 16, 16),
            ("zreflect/over.py", b"c" * (_MAX_TARGET_CONTENT_BYTES + 1), 0),
            ("zreflect/bad.bin", b"\xff\xfe\x80\n", 0),
        ):
            open(os.path.join(rt, rel), "wb").write(raw)
            if len(_file_request(rt, rel, _TEST_ORG, "agent", prev_override="NONE")["target_content"].encode("utf-8")) != expected_len:
                return False
        gone = _file_request(rt, "questions/gone.md", _TEST_ORG, "agent", prev_override="p0")
        return gone["target_sha256"] == "DELETED" and gone["target_content"] == ""


def _selftest_retired_policy_file_no_deadlock():
    with tempfile.TemporaryDirectory() as rt:
        genv = _mk_git_repo(rt, files={"invariants.json": '{"rules": []}\n', _CONFIG_NAME: "{}\n"})
        zd = os.path.join(rt, "zreflect")
        os.makedirs(zd)
        shutil_copy_doc(zd)
        reseal([_DOC_REL], force_all=True, root=rt, zdir=zd)
        inv_p = os.path.join(rt, "invariants.json")
        inv_sha = _sha256_norm_file(inv_p)
        write_anchors(rt, _mk_anc(_TEST_CONSUMER, "PUB", suite_tree_sha256="0" * 64,
                                  knobs_sha256=_sha256_norm_file(os.path.join(rt, _CONFIG_NAME)),
                                  policy_files={"invariants.json": inv_sha}))
        _git_commit(rt, "init", env=genv)
        if (check_knobs_anchor(root=rt, receipt={"receipts": []}) != []
                or _build_anchors(rt, pub_b64="PUB", pq_pub="").get("policy_files") != {"invariants.json": inv_sha}):
            return False
        open(inv_p, "w", encoding="utf-8").write('{"rules": ["x"]}\n')
        mod_reqs = build_requests(["invariants.json"], root=rt, repo_name=_TEST_CONSUMER)
        if len(check_knobs_anchor(root=rt, receipt={"receipts": []})) != 1 or len(mod_reqs) != 1 or mod_reqs[0]["prev_sha256"] != inv_sha:
            return False
        os.unlink(inv_p)
        del_reqs = build_requests(["invariants.json"], root=rt, repo_name=_TEST_CONSUMER)
        return len(check_knobs_anchor(root=rt, receipt={"receipts": []})) == 1 and len(del_reqs) == 1 and del_reqs[0]["target_sha256"] == "DELETED"


def shutil_copy_doc(zd):
    import shutil  # noqa: PLC0415
    shutil.copy2(os.path.join(knobs.zdir(), _DOC_NAME), os.path.join(zd, _DOC_NAME))


def _selftest_verify_attest_cli():
    from unittest.mock import patch  # noqa: PLC0415
    seen: list[list[str]] = []
    with tempfile.TemporaryDirectory() as rt:
        zd = os.path.join(rt, "zreflect")
        os.makedirs(zd)
        open(os.path.join(zd, _DOC_NAME), "w", encoding="utf-8").write("RULES = ()\n")
        reseal([_DOC_REL], force_all=True, root=rt, zdir=zd)
        seal_p = seal_path(zd)
        # Convert SEAL.json to CRLF to verify raw-byte subject digest is used (not LF-normalized).
        raw_crlf = open(seal_p, "rb").read().replace(b"\n", b"\r\n")
        open(seal_p, "wb").write(raw_crlf)
        sha = trust_core.sha256_bytes(raw_crlf)
        entry = trust_core._fake_gh_entry(digest=sha)
        fake_res = subprocess.CompletedProcess([], 0, stdout=json.dumps([entry]), stderr="")

        def _rec_run(cmd, **_kw):
            seen.append(cmd)
            return fake_res

        bundle_p = os.path.join(rt, "b.jsonl")
        with patch.object(shutil, "which", return_value="/usr/bin/gh"), patch.object(subprocess, "run", side_effect=_rec_run):
            ok_probs = verify_attest_problems(rt, bundle_path=bundle_p)
        with patch.object(shutil, "which", return_value=None):
            no_gh = verify_attest_problems(rt)
        if ok_probs or len(seen) != 1 or [p.code for p in no_gh] != ["approval.crypto_unavailable"]:
            return False
        cmd = seen[0]
        cli_ok = (cmd[1:3] == ["attestation", "verify"] and "--deny-self-hosted-runners" in cmd
                  and "--signer-workflow" in cmd and "--source-ref" in cmd and bundle_p in cmd)
        bad_probs = verify_attest_problems(rt, verify_attest_fn=lambda *_a: (False, "attestation_missing"))
        bad_args = all(
            _main_cli(a) == 2
            for a in (
                ["--verify-attest", ""],
                ["--verify-attest", rt, "--repo"],
                ["--verify-attest", rt, "--bundle", ""],
                ["--verify-seal", "--verify-attest", rt],
            )
        )
        return cli_ok and [p.code for p in bad_probs] == ["approval.receipt_required"] and bad_args


def _cases():
    return [
        ("★ trust.local_scripts_anchor", _selftest_local_scripts_anchor),
        ("★ trust.reseal_requires_approval", _selftest_reseal_approval),
        ("★ trust.verify_attest_oidc", _selftest_verify_attest_cli),
        ("★ trust.crlf_norm_and_auto_sync", _selftest_crlf_and_verify),
        ("★ trust.verify_no_http_and_sync", _selftest_no_http_on_verify),
        ("★ trust.worktree_and_anchor_baseline", _selftest_worktree_and_baseline),
        ("★ trust.cli_subdir_doctor_and_pull_bundle", _selftest_cli_flows),
        ("★ trust.security_edges_and_bundle_safety", _selftest_security_edges),
        ("★ trust.multi_alg_and_pq_hybrid", _selftest_multi_alg_and_pq),
        ("★ trust.signed_key_rotation", _selftest_signed_key_rotation),
        ("★ trust.pr_base_verification", _selftest_pr_base_verification),
        ("★ trust.receipt_auto_gc_and_pr_baseline", _selftest_receipt_gc),
        ("★ trust.split_baseline_convergence", _selftest_split_baseline_convergence),
        ("★ trust.windows_system_pub_paths", _selftest_windows_system_pub_paths),
        ("★ trust.submit_reconcile_and_fallback", _selftest_submit_reconcile),
        ("★ trust.auto_wait_and_sync", _selftest_auto_mode),
        ("★ trust.retired_policy_file_no_deadlock", _selftest_retired_policy_file_no_deadlock),
        ("trust.file_request_content_bounds", _selftest_file_request_content_bounds),
    ]


# ---------------------------------------------------------------------------
# CLI Dispatch
# ---------------------------------------------------------------------------

def _fail_probs(probs):
    for p in probs:
        print("  · %s" % p, file=sys.stderr)
    return 1


def _cmd_verify_seal(_argv):
    probs = verify_problems()
    if probs:
        return _fail_probs(probs)
    print(current_tree_sha(verified=True) or "")
    return 0


def _cmd_verify_pr_base(argv):
    ref = _flag_value(argv, "--verify-pr-base")
    if not ref:
        return fatal(M("trust.unknown_command"))
    probs = verify_pr_base(ref)
    return _fail_probs(probs) if probs else 0


def _strict_opt_value(argv, flag):
    if flag not in argv:
        return None, False
    val = _flag_value(argv, flag)
    if not val:
        return None, True
    return val, False


def _cmd_verify_attest(argv):
    idx = argv.index("--verify-attest")
    if idx + 1 < len(argv) and argv[idx + 1] == "":
        return fatal(M("trust.unknown_command"))
    target_dir = _flag_value(argv, "--verify-attest") or knobs.repo_root()
    vals: dict[str, str | None] = {}
    for flag in ("--repo", "--workflow", "--ref", "--bundle"):
        val, bad = _strict_opt_value(argv, flag)
        if bad:
            return fatal(M("trust.unknown_command"))
        vals[flag] = val
    repo = vals["--repo"] or trust_core.DEFAULT_UPSTREAM_REPO
    source_ref = vals["--ref"] or trust_core.DEFAULT_UPSTREAM_REF
    probs = verify_attest_problems(
        target_dir, repo=repo, workflow=vals["--workflow"],
        source_ref=source_ref, bundle_path=vals["--bundle"],
    )
    if probs:
        return _fail_probs(probs)
    print(f"attest.ok(repo={repo}, ref={source_ref})")
    return 0


def _all_anchor_probs(root):
    return (
        verify_problems(root=root, zdir=os.path.join(root, "zreflect"))
        + check_knobs_anchor(root=root)
        + check_questions_against_anchor(doc.collect_questions(root=root), root=root)
    )


def _fetch_repo_receipts(url, rname):
    data, err = _approver_json(url, f"/receipts?{urllib.parse.urlencode({'repo': rname})}")
    if err or data is None:
        raise OSError(err or "approver error")
    return [x for x in (data.get("receipts") or ()) if isinstance(x, dict)]


def pull_receipts(root=None, *, fetcher=None):
    """Read-only GET `/receipts?repo=...` from approver into local bundle (never POSTs)."""
    base = root or knobs.repo_root()
    rname = (load_anchors(base) or {}).get("repo") or repo_id(base)
    url, out_path = approver_config(base)
    recs = (fetcher or _fetch_repo_receipts)(url, rname)
    _save_receipts_to_bundle(recs, out_path)
    return len(recs), rname, out_path


def _parse_auto_wait(argv):
    if len(argv) == 1 and argv[0] == "--auto":
        return AUTO_MIN_WAIT_SEC, None
    if len(argv) == 1 and argv[0].startswith("--auto="):
        raw = argv[0].split("=", 1)[1]
    elif len(argv) == 2 and argv[0] == "--auto" and (not argv[1].startswith("-") or argv[1][1:].isdigit()):
        raw = argv[1]
    else:
        return None, M("trust.unknown_command")
    if not raw or not (raw.isascii() and raw.isdigit()) or int(raw) < AUTO_MIN_WAIT_SEC:
        return None, M("approval.auto_bad_timeout", value=raw, min_sec=AUTO_MIN_WAIT_SEC)
    return int(raw), None


def _wait_pending_clear(url, rname, wait_sec, *, mono_fn=time.monotonic):
    deadline, announced = mono_fn() + wait_sec, False
    path = f"/receipts?{urllib.parse.urlencode({'repo': rname})}"
    while True:
        data, err = _approver_json(url, path)
        if err or data is None:
            return fatal(str(err or M("approval.auto_unsupported", url=url)))
        pending_cnt = data.get("pending_count")
        if isinstance(pending_cnt, bool) or not isinstance(pending_cnt, int):
            return fatal(M("approval.auto_unsupported", url=url))
        if pending_cnt <= 0:
            return 0
        if not announced:
            print(M("approval.auto_waiting", count=pending_cnt, seconds=wait_sec, url=url))
            announced = True
        rem = deadline - mono_fn()
        if rem <= 0:
            print("  · %s" % M("approval.auto_timeout", count=pending_cnt, seconds=wait_sec), file=sys.stderr)
            return 1
        time.sleep(min(AUTO_POLL_INTERVAL_SEC, rem))


def _cmd_auto(argv):
    wait_sec, arg_err = _parse_auto_wait(argv)
    if arg_err is not None:
        return fatal(arg_err)
    base, submit_rc = knobs.repo_root(), _cmd_submit([])
    anchors = load_anchors(base)
    if not _has_git(base) or not ((anchors or {}).get("approver_pub") or "").strip():
        return submit_rc
    url, _out_path = approver_config(base)
    wait_rc = _wait_pending_clear(url, anchors.get("repo") or repo_id(base), wait_sec)
    return wait_rc if wait_rc != 0 else _sync_settled(base)


def _cmd_submit(_argv):
    base = knobs.repo_root()
    _zd, data, disk_probs = load_verified_seal(base)
    if disk_probs or not data:
        return _fail_probs(disk_probs)
    probs = _all_anchor_probs(base)
    if not probs:
        print(M("approval.no_controlled_changes"))
        return 0
    _auto_sync_for_probs(base, load_anchors(base) or {}, probs)
    rem = _all_anchor_probs(base)
    if rem:
        return _fail_probs(rem)
    print(M("approval.submit_clean"))
    return 0


def _write_private_pem(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(path, 0o600)


def generate_pq_keypair(out_dir=None):
    """Generate an ML-DSA-65 approver keypair (`pq_signing_key.pem`, `pq_signing_pub.pem`)."""
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
    mldsa_mod = _mldsa_mod()
    if mldsa_mod is None:
        raise RuntimeError(str(M("approval.crypto_unavailable", target="pq_signing_key.pem")))
    target_dir = os.path.abspath(out_dir or os.path.join(os.path.expanduser("~"), ".config", "einfacht-approver"))
    os.makedirs(target_dir, mode=0o700, exist_ok=True)
    priv = mldsa_mod.MLDSA65PrivateKey.generate()
    pq_priv_p, pq_pub_p = os.path.join(target_dir, "pq_signing_key.pem"), os.path.join(target_dir, "pq_signing_pub.pem")
    pub_pem = priv.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    _write_private_pem(pq_priv_p, priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    open(pq_pub_p, "wb").write(pub_pem)
    return pq_priv_p, pq_pub_p, pub_pem.decode("ascii")


def generate_keypair(out_dir=None, *, pq=False):
    """Generate an Ed25519 approver keypair (and optional ML-DSA-65 keypair when `pq=True`)."""
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
    if pq and _mldsa_mod() is None:
        raise RuntimeError(str(M("approval.crypto_unavailable", target="pq_signing_key.pem")))
    target_dir = os.path.abspath(out_dir or os.path.join(os.path.expanduser("~"), ".config", "einfacht-approver"))
    os.makedirs(target_dir, mode=0o700, exist_ok=True)
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    priv_p, pub_p = os.path.join(target_dir, "signing_key.pem"), os.path.join(target_dir, "signing_pub.pem")
    pub_b64 = base64.b64encode(pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode("ascii")
    _write_private_pem(priv_p, priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    open(pub_p, "wb").write(pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    if pq:
        generate_pq_keypair(target_dir)
    return priv_p, pub_p, pub_b64


def _cmd_keygen(argv):
    pq = "--pq" in argv
    out_dir = _flag_value([a for a in argv if a != "--pq"], "--keygen")
    try:
        priv_p, pub_p, pub_b64 = generate_keypair(out_dir, pq=pq)
    except Exception as exc:  # noqa: BLE001
        return fatal(str(exc))
    print(f"trust.keygen_ok(priv={priv_p!r}, pub={pub_p!r}, pub_b64={pub_b64!r})")
    sys_dir = default_system_pub_dir()
    if pq:
        kdir = os.path.dirname(priv_p)
        print(f"trust.keygen_pq_ok(pq_priv={os.path.join(kdir, 'pq_signing_key.pem')!r}, pq_pub={os.path.join(kdir, 'pq_signing_pub.pem')!r})")
        print(f"  pq) install {os.path.join(sys_dir, 'pq_signing_pub.pem')} (or pass --pq-pub {os.path.join(kdir, 'pq_signing_pub.pem')} to trust.py --init)")
    print(f"  1) approver signing key: {priv_p} (keep 0600 / SYSTEM+Administrators ACL, out-of-band)")
    print(f"  2) install pubkey at {os.path.join(sys_dir, 'signing_pub.pem')} (or pass --pub {pub_p} to trust.py --init)")
    print("  3) in consumer repo: python3 zreflect/trust.py --init")
    return 0


def _read_cli_pub_arg(argv, flag):
    if flag not in argv:
        return None, None
    path = _flag_value(argv, flag)
    if not path:
        return None, f"{flag} requires a PEM file path"
    val = _read_pub_text(path)
    if not val or _PEM_HDR not in val:
        return None, f"{flag}: invalid or unreadable PEM public key {path!r}"
    return val, None


def _cmd_init(argv):
    pub, err = _read_cli_pub_arg(argv, "--pub")
    if err:
        return fatal(err)
    pq_pub, err = _read_cli_pub_arg(argv, "--pq-pub")
    if err:
        return fatal(err)
    try:
        rc = init_anchors(pub_b64=pub, pq_pub=pq_pub)
    except RuntimeError as exc:
        return fatal(str(exc))
    if rc == 0:
        print(M("approval.anchors_created", path=ANCHORS_FILE))
        return 0
    print(M("approval.anchors_exist", path=ANCHORS_FILE), file=sys.stderr)
    return 1


def _cmd_reseal(argv):
    spec = next((a.split("=", 1)[1] for a in argv if a.startswith("--reseal=")), "")
    force = "--force" in argv
    targets: tuple[str, ...] = ()
    if spec == "ALL":
        if seal_exists() and not force:
            return fatal(M("seal.reseal_all_needs_force"))
        force_all = True
    else:
        targets = tuple(s.strip() for s in spec.split(",") if s.strip())
        if not targets:
            return fatal(M("trust.unknown_command"))
        force_all = False
    tree, err = reseal(targets, force_all=force_all)
    if err:
        return fatal(str(err))
    print(tree or "")
    return 0


_TRUST_FLAGS = frozenset({
    "--verify-seal", "--verify-attest", "--verify-pr-base", "--repo", "--workflow", "--ref", "--bundle",
    "--init", "--pub", "--pq-pub", "--keygen", "--pq",
    "--sync", "--submit", "--auto", "--force", "--selftest",
})


_PRIMARY_FLAGS = frozenset({
    "--verify-seal", "--verify-attest", "--verify-pr-base", "--init", "--keygen", "--sync", "--submit",
})


def _bad_cli_combo(argv):
    primaries = [a for a in argv if a in _PRIMARY_FLAGS]
    if any(a.startswith("--reseal=") for a in argv):
        primaries.append("--reseal=")
    return (
        len(primaries) > 1
        or (("--pub" in argv or "--pq-pub" in argv) and "--init" not in argv)
        or (any(f in argv for f in ("--repo", "--workflow", "--ref", "--bundle")) and "--verify-attest" not in argv)
    )


def _main_cli(argv):
    if any(a == "--auto" or a.startswith("--auto=") for a in argv):
        return _cmd_auto(argv)
    for a in argv:
        if a.startswith("-") and not a.startswith("--reseal=") and a not in _TRUST_FLAGS:
            return fatal(M("registry.unknown_flag", flag=a))
    if any(a.startswith("--reseal=") for a in argv):
        return _cmd_reseal(argv)
    if _bad_cli_combo(argv):
        return fatal(M("trust.unknown_command"))
    table: dict[str, Any] = {
        "--verify-seal": _cmd_verify_seal,
        "--verify-attest": _cmd_verify_attest,
        "--verify-pr-base": _cmd_verify_pr_base,
        "--init": _cmd_init,
        "--keygen": _cmd_keygen,
        "--sync": lambda _a: _sync_settled(knobs.repo_root()),
        "--submit": _cmd_submit,
    }
    for flag, fn in table.items():
        if flag in argv:
            return fn(argv)
    return fatal(M("trust.unknown_command"))


if __name__ == "__main__":
    raise SystemExit(main_selftest_or(sys.argv[1:], M("seal.title"), _cases, _main_cli))
