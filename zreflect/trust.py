#!/usr/bin/env python3
"""Layer-3 trust adapters: 4 Ports (FS, Git, Crypto, HTTP Approver), SEAL.json, ANCHORS.json, --migrate, --upgrade."""
from __future__ import annotations

import ast
import base64
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import doc  # noqa: E402
import gate  # noqa: E402
import knobs  # noqa: E402
import trust_core  # noqa: E402
from gate import fatal, main_selftest_or, module_meta  # noqa: E402
from i18n import M  # noqa: E402

MODULE = module_meta("trust", "Trust v2 adapters: suite seal, local anchors, multi-alg/PQ receipts, migrate & upgrade")

SEAL_NAME = "SEAL.json"
ATTEST_BUNDLE_NAME = trust_core.ATTEST_BUNDLE_NAME
ANCHORS_FILE = trust_core.ANCHORS_FILE
RECEIPT_ENV = "EINFACHT_APPROVAL_RECEIPT"
APPROVER_URL_ENV = "EINFACHT_APPROVER_URL"
APPROVER_PUB_ENV = "EINFACHT_APPROVER_PUB"
APPROVER_PQ_PUB_ENV = "EINFACHT_APPROVER_PQ_PUB"
UPSTREAM_REPO_ENV = "EINFACHT_UPSTREAM_REPO"
UPSTREAM_WORKFLOW_ENV = "EINFACHT_UPSTREAM_WORKFLOW"
UPSTREAM_REF_ENV = "EINFACHT_UPSTREAM_REF"
def default_system_pub_dir():
    """Return the system directory holding pinned approver public keys (`%PROGRAMDATA%\\einfacht-approver` on Windows)."""
    if os.name == "nt":
        prog = os.environ.get("PROGRAMDATA") or next(
            (v for k, v in os.environ.items() if k.upper() == "PROGRAMDATA" and v),
            r"C:\ProgramData",
        )
        return os.path.join((prog or r"C:\ProgramData").strip() or r"C:\ProgramData", "einfacht-approver")
    return "/etc/einfacht-approver"


DEFAULT_APPROVER_URL = "http://127.0.0.1:18443"
_INIT_SYSTEM_PUB_PATH = os.path.join(default_system_pub_dir(), "signing_pub.pem")
_INIT_SYSTEM_PQ_PUB_PATH = os.path.join(default_system_pub_dir(), "pq_signing_pub.pem")
SYSTEM_PUB_PATH = _INIT_SYSTEM_PUB_PATH
SYSTEM_PQ_PUB_PATH = _INIT_SYSTEM_PQ_PUB_PATH
_RUFF_TOML = "ruff.toml"
_RECEIPT_FILE = "einfacht-receipt.json"
_HEAD_PREFIX = "HEAD:"
_PRINCIPLES_MD = "PRINCIPLES.md"
_DOC_REL = "zreflect/doc.py"
_KNOBS_JSON = "knobs.json"
_SEAL_REL = "zreflect/SEAL.json"
_FACTS_REL = "zreflect/facts.py"
_DOC_NAME = "doc.py"
_PEM_HDR = "BEGIN PUBLIC KEY"
_EXP_FUTURE = "2099-01-01T00:00:00+00:00"
_TEST_CONSUMER = "consumer/app"
_TEST_ORG = "org/r"
_GATE_OFF = "gate.off"
_SEAL_CORE = "seal.core"
PINNED_APPROVER_PUB = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MCowBQYDK2VwAyEAvf9ckQEI6CkK30ookgtqjT6I3H0PXzo6ov25212pyDQ=\n"
    "-----END PUBLIC KEY-----\n"
)


# ---------------------------------------------------------------------------
# Port 1: Crypto (Ed25519, Ed448, ECDSA SHA-256, ML-DSA 44/65/87)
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


def _resolve_pub_source(env_name, system_path):
    env_pub = (os.environ.get(env_name) or "").strip()
    if env_pub:
        if os.path.isfile(env_pub):
            loaded = _read_pub_text(env_pub)
            if loaded:
                return loaded
        return env_pub + ("\n" if _PEM_HDR in env_pub else "")
    if os.path.isfile(system_path):
        loaded = _read_pub_text(system_path)
        if loaded and _PEM_HDR in loaded:
            return loaded
    return None


def _active_system_pub_path(filename, current, initial):
    if current != initial:
        return current
    return os.path.join(default_system_pub_dir(), filename)


def pinned_approver_pub():
    """Return `EINFACHT_APPROVER_PUB`, system-installed approver public key PEM, or pinned key."""
    sys_path = _active_system_pub_path("signing_pub.pem", SYSTEM_PUB_PATH, _INIT_SYSTEM_PUB_PATH)
    return _resolve_pub_source(APPROVER_PUB_ENV, sys_path) or PINNED_APPROVER_PUB


def pinned_pq_pub():
    """Return optional `EINFACHT_APPROVER_PQ_PUB` or system-installed PQ public key PEM (else `None`)."""
    sys_pq_path = _active_system_pub_path("pq_signing_pub.pem", SYSTEM_PQ_PUB_PATH, _INIT_SYSTEM_PQ_PUB_PATH)
    return _resolve_pub_source(APPROVER_PQ_PUB_ENV, sys_pq_path)


def pinned_upstream_contract(root=None, seal_d=None):
    """Return upstream static contract `(repo, workflow, ref)` from env, `SEAL.json`, and defaults."""
    resolved_seal = seal_d
    if resolved_seal is None and root:
        resolved_seal, _ = load_seal(seal_path(os.path.join(root, "zreflect")))
    repo_val = (
        (os.environ.get(UPSTREAM_REPO_ENV) or "").strip()
        or (resolved_seal or {}).get("upstream_repo")
        or trust_core.TRUSTED_UPSTREAM_REPO
    )
    wf_val = (os.environ.get(UPSTREAM_WORKFLOW_ENV) or "").strip() or None
    ref_val = (os.environ.get(UPSTREAM_REF_ENV) or "").strip() or None
    return trust_core.upstream_static_contract({
        "upstream_repo": repo_val,
        "upstream_workflow": wf_val or (resolved_seal or {}).get("upstream_workflow"),
        "upstream_ref": ref_val or (resolved_seal or {}).get("upstream_ref"),
    })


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


def _verify_loaded_pub(pub, sig_bytes, payload_bytes, ec_mod, hashes_mod, ed25519_mod, ed448_mod, mldsa_mod):
    if isinstance(pub, (ed25519_mod.Ed25519PublicKey, ed448_mod.Ed448PublicKey)):
        pub.verify(sig_bytes, payload_bytes)
        return True, None
    if isinstance(pub, ec_mod.EllipticCurvePublicKey):
        pub.verify(sig_bytes, payload_bytes, ec_mod.ECDSA(hashes_mod.SHA256()))
        return True, None
    if mldsa_mod is not None and isinstance(
        pub, (mldsa_mod.MLDSA44PublicKey, mldsa_mod.MLDSA65PublicKey, mldsa_mod.MLDSA87PublicKey)
    ):
        pub.verify(sig_bytes, payload_bytes)
        return True, None
    return False, "signature_invalid"


def verify_signature(payload_bytes, sig_b64, pub_key):
    """Verify Ed25519 / Ed448 / ECDSA-SHA256 / ML-DSA-44/65/87 signature over `payload_bytes`."""
    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm  # noqa: PLC0415
        from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519  # noqa: PLC0415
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
        return _verify_loaded_pub(pub, sig_bytes, payload_bytes, ec, hashes, ed25519, ed448, mldsa_mod)
    except UnsupportedAlgorithm:
        return False, "crypto_unavailable"
    except (InvalidSignature, ValueError, TypeError):
        return False, "signature_invalid"


def _sha256_norm_file(path):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return trust_core.sha256_text(fh.read().replace("\r\n", "\n").replace("\r", "\n"))
    except (OSError, UnicodeError):
        return gate.sha256_file(path)


def _sha256_bytes_norm(raw):
    try:
        txt = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        return trust_core.sha256_text(txt)
    except UnicodeDecodeError:
        return trust_core.sha256_bytes(raw)


def _load_json_dict(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json_atomic(path, data, *, indent=2, ensure_ascii=False, sort_keys=True):
    out_dir = os.path.dirname(os.path.abspath(path))
    os.makedirs(out_dir, exist_ok=True)
    fd, tmp_p = tempfile.mkstemp(prefix=".einfacht-json-", suffix=".tmp", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=indent, ensure_ascii=ensure_ascii, sort_keys=sort_keys)
            fh.write("\n")
        os.replace(tmp_p, path)
    except Exception:
        if os.path.exists(tmp_p):
            os.remove(tmp_p)
        raise


def seal_path(zdir=None):
    """Path to `zreflect/SEAL.json`."""
    return os.path.join(zdir or gate.zdir(), SEAL_NAME)


def seal_exists(zdir=None):
    """True iff `zreflect/SEAL.json` exists."""
    return os.path.isfile(seal_path(zdir))


def load_seal(path=None):
    """Load `(data, error_Message)` for `SEAL.json`."""
    p = path or seal_path()
    if not os.path.isfile(p):
        return None, M("seal.missing", path=p)
    data = _load_json_dict(p)
    if data is None or not isinstance(data.get("files"), dict):
        return None, M("seal.broken", path=p)
    return data, None


def _normalized_seal_temp(seal_p):
    with open(seal_p, "rb") as fh:
        raw = fh.read()
    if b"\r" not in raw:
        return seal_p, False
    fd, tmp_p = tempfile.mkstemp(prefix=".einfacht-seal-", suffix=".json")
    with os.fdopen(fd, "wb") as out_fh:
        out_fh.write(raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
    return tmp_p, True


def _classify_gh_attest_error(err_txt):
    low = (err_txt or "").lower()
    if "no attestations found" in low or "404" in low:
        return "attestation_missing"
    if any(tok in low for tok in ("self-hosted", "signer", "source-ref", "source_ref", "workflow")):
        return "scope_mismatch"
    if "digest" in low:
        return "hash_mismatch"
    return "signature_invalid"


def verify_gh_attestation(seal_file, *, repo, workflow, source_ref, bundle_path=None):
    """Verify `SEAL.json` SLSA provenance via `gh attestation verify` (live API or offline `--bundle`)."""
    if not seal_file or not os.path.isfile(seal_file):
        return False, "receipt_required"
    gh_bin = shutil.which("gh")
    if not gh_bin:
        return False, "gh_unavailable"
    target_path, is_tmp = seal_file, False
    try:
        target_path, is_tmp = _normalized_seal_temp(seal_file)
        cmd = [
            gh_bin, "attestation", "verify", target_path,
            "--repo", repo, "--signer-workflow", workflow, "--source-ref", source_ref,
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
    finally:
        if is_tmp and os.path.exists(target_path):
            os.unlink(target_path)


def load_suite_attestation(zdir=None, *, bundle_path=None):
    """Load `--upgrade` offline `zreflect/SUITE.sig.jsonl` bundle text (or explicit `bundle_path`), else `None`."""
    p = bundle_path or os.path.join(zdir or gate.zdir(), ATTEST_BUNDLE_NAME)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def _collect_suite_relpaths(root, zdir):
    """Collect sorted repo-relative paths of all upstream suite files (`zreflect/` + `ruff.toml`)."""
    out = []
    for dirpath, dirnames, filenames in os.walk(zdir):
        dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", ".mypy_cache", ".ruff_cache"))
        for fname in sorted(filenames):
            if fname.endswith((".pyc", ".pyo")) or fname in (SEAL_NAME, ATTEST_BUNDLE_NAME):
                continue
            full = os.path.join(dirpath, fname)
            out.append(os.path.relpath(full, root).replace(os.sep, "/"))
    ruff = os.path.join(root, _RUFF_TOML)
    if os.path.isfile(ruff):
        out.append(_RUFF_TOML)
    return sorted(set(out))


def is_sealed_target(path, root=None, zdir=None):
    """True iff `path` is explicitly listed in a valid `SEAL.json`."""
    zd = zdir or gate.zdir()
    rt = root or gate.tool_repo()
    data, err = load_seal(seal_path(zd))
    if err or not data:
        return False
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(rt)).replace(os.sep, "/")
    return rel in (data.get("files") or {})


def _repo_dir_knob(knob, root=None, *, allow_env=False):
    default = knobs.REGISTRY[knob][1]
    if allow_env:
        return (knobs.get(knob, root) or default).strip("/\\") or default
    cfg = (knobs.repo_config(root) if root else None) or {}
    return (str(cfg.get(knob) or "").strip() or default).strip("/\\") or default


def local_dir_name(root=None):
    """Configured consumer local extension directory name (default `reflect-local`)."""
    return _repo_dir_knob("REFLECT_LOCAL_DIR", root, allow_env=True)


def local_scripts_map(root=None):
    """Collect `{relpath: sha256}` for all `.py` files and optional `principles.json` under `reflect-local/`."""
    base = root or gate.GATE_REPO
    ldir_name = local_dir_name(base)
    ldir = os.path.join(base, ldir_name)
    if not os.path.isdir(ldir):
        return {}
    out = {}
    for dirpath, dirnames, filenames in os.walk(ldir):
        dirnames[:] = sorted(d for d in dirnames if d not in ("__pycache__", ".mypy_cache", ".ruff_cache"))
        for fname in sorted(filenames):
            if not (fname.endswith(".py") or (dirpath == ldir and fname == "principles.json")):
                continue
            full = os.path.join(dirpath, fname)
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            out[rel] = _sha256_norm_file(full)
    return out


def load_anchors(root=None):
    """Load `<repo>/ANCHORS.json`; `None` if absent, `{}` if corrupt."""
    p = os.path.join(root or gate.GATE_REPO, ANCHORS_FILE)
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
    base = os.path.abspath(root or gate.GATE_REPO)
    r = _git_run(base, "remote", "get-url", "origin")
    if r is not None and r.returncode == 0 and r.stdout.strip():
        url = r.stdout.strip().rstrip("/")
        if url.endswith(".git"):
            url = url[:-4]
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
    base = os.path.abspath(root or gate.GATE_REPO)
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
    base = root or gate.GATE_REPO
    explicit = path or os.environ.get(RECEIPT_ENV)
    p = explicit if explicit else _default_receipt_path(base)
    if not p or not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, (dict, list)) else None
    except (OSError, ValueError):
        return None


def _bundle_key_part(val):
    return json.dumps(val, sort_keys=True) if isinstance(val, (dict, list)) else val


def _bundle_rec_key(rec):
    b = trust_core.receipt_body(rec)
    return tuple(_bundle_key_part(v) for v in (
        b.get("repo"), b.get("action"), b.get("target") or b.get("target_path"),
        b.get("prev_sha256"), b.get("target_sha256"), b.get("suite_seq"),
    ))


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

def _classify_action(rel, text, prev_sha="NONE"):
    if rel == _PRINCIPLES_MD:
        return "principles.edit"
    if rel == ANCHORS_FILE:
        return trust_core.KEY_ROTATE_ACTION
    if rel == _KNOBS_JSON:
        return _GATE_OFF
    if rel.startswith("questions/"):
        if prev_sha == "NONE":
            return "question.create"
        if text is None:
            return "question.delete"
        return "question.modify"
    return _SEAL_CORE


def _git_prev_sha_and_diff(base, rel):
    r = _git_run(base, "show", _HEAD_PREFIX + rel, text=False)
    prev_sha = _sha256_bytes_norm(r.stdout) if (r is not None and r.returncode == 0) else "NONE"
    d = _git_run(base, "diff", "HEAD", "--", rel)
    return prev_sha, ((d.stdout if d is not None else "") or "")[:8000]


def _symbolic_request(rel, rname, agent, base=None):
    if rel == "REFLECT_NO_PRINCIPLES":
        return {
            "repo": rname, "agent_id": agent, "action": "principles.disable",
            "target_path": rel, "prev_sha256": "false", "target_sha256": "true",
            "target_content": "REFLECT_NO_PRINCIPLES=1\n",
            "diff_summary": "REFLECT_NO_PRINCIPLES: false -> true",
        }
    if "/" not in rel and rel.endswith(".py") and (
        (base and gate.is_gate_file(os.path.join(base, "zreflect", rel)))
        or gate.is_gate_file(os.path.join(gate.zdir(), rel))
    ):
        return {
            "repo": rname, "agent_id": agent, "action": _GATE_OFF,
            "target_path": rel, "prev_sha256": "on", "target_sha256": "off",
            "target_content": "REFLECT_OFF_GATES += %s\n" % rel,
            "diff_summary": "gate.off %s: on -> off" % rel,
        }
    return None


def _target_contract_from_obj(tgt, h_contract):
    h_repo, h_wf, h_ref = h_contract
    if "tree_sha256" in tgt:
        t_repo = tgt.get("upstream_repo") or h_repo
        wf = tgt.get("upstream_workflow") or (h_wf if t_repo == h_repo else None)
        ref = tgt.get("upstream_ref") or (h_ref if t_repo == h_repo else None)
        return trust_core.upstream_static_contract({
            "upstream_repo": t_repo, "upstream_workflow": wf, "upstream_ref": ref,
        })
    return trust_core.upstream_static_contract(tgt)


def suite_switch_pairs(head_anc, target_obj):
    """Return `(prev_digest, target_digest, h_repo, old_seq, t_repo, new_seq)` for `suite.switch`."""
    h_repo, h_wf, h_ref = trust_core.upstream_static_contract(head_anc)
    old_seq = trust_core.safe_int((head_anc or {}).get("suite_seq"), 0) or 0
    old_tree = (head_anc or {}).get("suite_tree_sha256") or ""
    tgt = target_obj or {}
    t_repo, t_wf, t_ref = _target_contract_from_obj(tgt, (h_repo, h_wf, h_ref))
    new_tree = (tgt.get("tree_sha256") if "tree_sha256" in tgt else tgt.get("suite_tree_sha256")) or ""
    new_seq = trust_core.safe_int(tgt.get("suite_seq"), 0) or 0
    return (
        trust_core.suite_switch_digest(h_repo, old_seq, old_tree, h_wf, h_ref),
        trust_core.suite_switch_digest(t_repo, new_seq, new_tree, t_wf, t_ref),
        h_repo, old_seq, t_repo, new_seq,
    )


def _switch_target_obj(base, anchors):
    cur_anc = load_anchors(base)
    base_anc = anchors or {}
    if isinstance(cur_anc, dict) and any(
        cur_anc.get(k) != base_anc.get(k)
        for k in ("suite_seq", "suite_tree_sha256", "upstream_repo", "upstream_workflow", "upstream_ref")
    ):
        return cur_anc
    data, _ = load_seal(seal_path(os.path.join(base, "zreflect")))
    return data


def _is_suite_switch_target(head_anc, target_obj):
    if not isinstance(head_anc, dict) or not isinstance(target_obj, dict):
        return None
    prev_sw, cur_sw, h_repo, old_seq, t_repo, new_seq = suite_switch_pairs(head_anc, target_obj)
    if prev_sw == cur_sw:
        return None
    h_contract = trust_core.upstream_static_contract(head_anc)
    t_contract = _target_contract_from_obj(target_obj, h_contract)
    if new_seq < old_seq or h_contract != t_contract:
        return prev_sw, cur_sw, f"suite.switch {h_repo}#{old_seq} -> {t_repo}#{new_seq}"
    return None


def _seal_pair(base, anchors):
    sw = _is_suite_switch_target(anchors, _switch_target_obj(base, anchors))
    if sw is not None:
        return sw[0], sw[1]
    zd = os.path.join(base, "zreflect")
    sp = seal_path(zd)
    cur_file_sha = _sha256_norm_file(sp) or "DELETED"
    head_file_sha = _head_seal_file_sha(base)
    if head_file_sha and cur_file_sha != head_file_sha:
        return head_file_sha, cur_file_sha
    data, _ = load_seal(sp)
    if data:
        tree_sha = data.get("tree_sha256") or trust_core.compute_tree_sha(data.get("files") or {})
        anc_tree = (anchors or {}).get("suite_tree_sha256")
        if anc_tree and tree_sha != anc_tree:
            return anc_tree, tree_sha
    return None, None


def _key_rotate_pair(base, anchors):
    cur_anc = load_anchors(base)
    if not isinstance(anchors, dict) or not isinstance(cur_anc, dict):
        return None, None
    prev_k = trust_core.anchor_keys_digest(anchors)
    cur_k = trust_core.anchor_keys_digest(cur_anc)
    return (prev_k, cur_k) if prev_k != cur_k else (None, None)


def _add_pr_and_q_overrides(base, anc, out):
    pr = anc.get("principles") or {}
    if "principles_md_sha256" in pr:
        out[_PRINCIPLES_MD] = (pr.get("principles_md_sha256") or "", None)
    for qrel, qmeta in (anc.get("questions") or {}).items():
        if isinstance(qmeta, dict):
            out[qrel] = (qmeta.get("sha256") or "NONE", None)
    sp, st = _seal_pair(base, anc)
    if sp is not None:
        out[_SEAL_REL] = (sp, st)
    kp, kt = _key_rotate_pair(base, anc)
    if kp is not None:
        out[ANCHORS_FILE] = (kp, kt)


def _anchored_overrides(base, anchors):
    anc = anchors if anchors is not None else (load_anchors(base) or {})
    out = {_KNOBS_JSON: (anc.get("knobs_sha256", "NONE"), None)}
    anc_local = anc.get("local_scripts") if "local_scripts" in anc else (anc.get("custom_scripts") or {})
    for rel in set(anc_local or ()) | set(local_scripts_map(base)):
        out[rel] = ((anc_local or {}).get(rel, "NONE"), None)
    raw_pf = anc.get("policy_files")
    anc_pf = raw_pf if isinstance(raw_pf, dict) else {}
    for rel in set(anc_pf) | set(policy_files_map(base)):
        out[rel] = (anc_pf.get(rel, "NONE"), None)
    _add_pr_and_q_overrides(base, anc, out)
    return out


def _file_request(base, rel, rname, agent, prev_override=None, target_override=None, *,
                  action_override=None, diff_override=None):
    full = os.path.join(base, rel)
    text = None
    if os.path.isfile(full):
        try:
            with open(full, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            text = None
    target_sha = target_override or _sha256_norm_file(full) or "DELETED"
    git_prev, diff_sum = _git_prev_sha_and_diff(base, rel)
    prev_sha = prev_override if prev_override is not None else git_prev
    summary = (f"{diff_override}\n{diff_sum}" if diff_sum else diff_override) if diff_override else diff_sum
    return {
        "repo": rname,
        "agent_id": agent,
        "action": action_override or _classify_action(rel, text, prev_sha=prev_sha),
        "target_path": rel,
        "prev_sha256": prev_sha,
        "target_sha256": target_sha,
        "target_content": (text or "")[:32000],
        "diff_summary": summary or ("(new or binary file %s)" % rel),
    }


def build_requests(changed_paths, root=None, repo_name=None, anchors=None):
    """Build Approver Protocol v2 `POST /requests` payloads for controlled paths."""
    base = root or gate.GATE_REPO
    rname = repo_name or repo_id(base)
    ldir_prefix = local_dir_name(base) + "/"
    agent = os.environ.get("USER", "agent")
    anc = anchors if anchors is not None else (load_anchors(base) or {})
    overrides = _anchored_overrides(base, anc)
    sw_info = _is_suite_switch_target(anc, _switch_target_obj(base, anc))
    sw_active = sw_info is not None
    sw_diff = sw_info[2] if sw_info is not None else None
    out = []
    for raw in sorted(set(changed_paths or ())):
        rel = str(raw).replace("\\", "/").lstrip("./")
        sym = _symbolic_request(rel, rname, agent, base=base)
        if sym is not None:
            out.append(sym)
            continue
        if not (rel.startswith(("zreflect/", ldir_prefix, "questions/"))
                or rel in trust_core.CONTROLLED_FILES or rel in overrides):
            continue
        prev_ov, target_ov = overrides.get(rel, (None, None))
        if prev_ov is None and rel.startswith("questions/") and (anchors or load_anchors(base)):
            prev_ov = "NONE"
        is_sw = rel == _SEAL_REL and sw_active
        out.append(_file_request(
            base, rel, rname, agent, prev_override=prev_ov, target_override=target_ov,
            action_override=trust_core.SUITE_SWITCH_ACTION if is_sw else None,
            diff_override=sw_diff if is_sw else None,
        ))
    return out


def _approver_json(url, path, payload=None, *, timeout=3.0):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url + path, data=data, headers=headers, method="POST" if payload is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8"))
        return (body if isinstance(body, dict) else {}), None
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}: {_http_err_detail(exc)}"
    except (OSError, ValueError) as exc:
        return None, str(exc)


def _apply_sync_response(resp, target_path, url, out_path):
    if resp.get("receipt"):
        _save_receipts_to_bundle([resp["receipt"]], out_path)
        return True
    if resp.get("status") == "pending":
        print(M("approval.request_submitted",
                id=resp.get("display_id") or resp.get("id", ""),
                status="pending", action=resp.get("action", ""),
                target=target_path, url=url))
    elif resp.get("status") in ("denied", "rejected_duplicate"):
        label = resp.get("display_id") or resp.get("id", "")
        reason = resp.get("deny_reason") or resp.get("status")
        print("  · %s" % M("approval.request_denied", id=label, target=target_path, reason=reason),
              file=sys.stderr)
    return False


def _post_auto_sync(url, payload, out_path):
    resp, err = _approver_json(url, "/requests", payload, timeout=1.5)
    if err or resp is None:
        print("  · %s (%s)" % (err, payload["target_path"]), file=sys.stderr)
        return False
    return _apply_sync_response({**resp, "action": resp.get("action") or payload["action"]},
                                payload["target_path"], url, out_path)


def _reconcile_requests(url, rname, reqs, out_path, *, allow_offline=False):
    resp, err = _approver_json(url, "/requests/reconcile", {"repo": rname, "items": reqs}, timeout=3.0)
    if err and err.startswith("HTTP 404:"):
        synced = False
        for payload in reqs:
            synced = _post_auto_sync(url, payload, out_path) or synced
        return synced
    if err or resp is None:
        if not allow_offline:
            print("  · %s (%s)" % (err, rname), file=sys.stderr)
        return False
    synced = False
    for item in resp.get("results") or ():
        if isinstance(item, dict):
            synced = _apply_sync_response(item, item.get("target_path", ""), url, out_path) or synced
    return synced


def _http_err_detail(exc):
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        obj = json.loads(raw) if raw else {}
        return obj.get("detail") or obj.get("error") or raw or exc.reason
    except (OSError, ValueError):
        return str(exc.reason or exc)


def _auto_sync_for_probs(base, anchors, probs, *, reconcile=False):
    if not _has_git(base):
        return False
    if not (anchors.get("approver_pub") or "").strip():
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
    url = (os.environ.get(APPROVER_URL_ENV) or DEFAULT_APPROVER_URL).rstrip("/")
    out_path = os.environ.get(RECEIPT_ENV) or _default_receipt_path(base)
    has_broken = any(getattr(p, "code", "") in ("approval.anchors_broken", "trust.suite_downgrade") for p in probs)
    if reconcile and not has_broken:
        return _reconcile_requests(url, rname, reqs, out_path)
    synced = False
    for payload in reqs:
        synced = _post_auto_sync(url, payload, out_path) or synced
    return synced


# ---------------------------------------------------------------------------
# High-level Seal & Anchor Verification
# ---------------------------------------------------------------------------

def current_tree_sha(root=None, zdir=None, verified=False):
    """Return `tree_sha256` from `SEAL.json` (verifying disk files first unless `verified=True`)."""
    zd = zdir or gate.zdir()
    data, err = load_seal(seal_path(zd))
    if err or not data:
        return None
    if not verified and verify_problems(root=root, zdir=zd):
        return None
    return data.get("tree_sha256") or trust_core.compute_tree_sha(data.get("files") or {})


def _pyc_problem(zdir, dirpath, fname, rel):
    if os.path.basename(dirpath) != "__pycache__":
        return M("seal.unlisted_file", file=rel)
    full = os.path.join(dirpath, fname)
    try:
        with open(full, "rb") as fh:
            hdr = fh.read(8)
    except OSError:
        return M("seal.file_tampered", file=rel)
    if len(hdr) >= 8 and (int.from_bytes(hdr[4:8], "little") & 3) == 1:
        return M("seal.file_tampered", file=rel)
    _ = zdir
    return None


def _entry_unsafe_prob(root, zdir, dirpath, fname):
    full = os.path.join(dirpath, fname)
    rel = os.path.relpath(full, root).replace(os.sep, "/")
    if os.path.islink(full):
        return M("seal.unlisted_file", file=rel)
    if fname.endswith((".pyc", ".pyo")):
        return _pyc_problem(zdir, dirpath, fname, rel)
    return None


def _suite_unsafe_files(root, zdir):
    if os.path.islink(zdir):
        return [M("seal.unlisted_file", file="zreflect")]
    probs = [M("seal.unlisted_file", file=_RUFF_TOML)] if os.path.islink(os.path.join(root, _RUFF_TOML)) else []
    for dirpath, dirnames, filenames in os.walk(zdir):
        link_dirs = [os.path.join(dirpath, d) for d in sorted(dirnames) if os.path.islink(os.path.join(dirpath, d))]
        probs.extend(M("seal.unlisted_file", file=os.path.relpath(dp, root).replace(os.sep, "/")) for dp in link_dirs)
        dirnames[:] = sorted(d for d in dirnames if not os.path.islink(os.path.join(dirpath, d)) and d not in (".mypy_cache", ".ruff_cache"))
        for fname in sorted(filenames):
            err = _entry_unsafe_prob(root, zdir, dirpath, fname)
            if err is not None:
                probs.append(err)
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
    disk_probs = trust_core.eval_seal_files(data.get("files"), actual, data.get("tree_sha256"))
    return zdir, data, disk_probs


def _verify_suite_receipt(rt, anchors, anc_tree, tree_sha, receipt, *, auto_sync=False):
    rec = receipt if receipt is not None else load_receipt(root=rt)
    kw = {"repo_name": anchors.get("repo") or repo_id(rt), "action": _SEAL_CORE,
          "target": _SEAL_REL, "prev_sha256": anc_tree, "target_sha256": tree_sha,
          "pub_b64": anchors.get("approver_pub"), "pq_pub": anchors.get("pq_pub"),
          "revoked_ids": anchors.get("revoked_ids") or [],
          "verify_sig_fn": verify_signature}
    probs = trust_core.verify_receipt(rec, **kw)
    if auto_sync and receipt is None and probs and _auto_sync_for_probs(rt, anchors, probs):
        probs = trust_core.verify_receipt(load_receipt(root=rt), **kw)
    return probs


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


def _verify_seal_attestation(zd, seal_d, contract, *, bundle_path=None, verify_attest_fn=None):
    seal_p = seal_path(zd)
    bundle_data = load_suite_attestation(zd, bundle_path=bundle_path) if bundle_path else None

    def _run_attest(seal_data, contract_tuple, bundle_raw):
        if verify_attest_fn is not None:
            return verify_attest_fn(seal_data, contract_tuple, bundle_raw)
        exp_repo, exp_wf, exp_ref = contract_tuple
        return verify_gh_attestation(
            seal_p, repo=exp_repo, workflow=exp_wf, source_ref=exp_ref, bundle_path=bundle_path,
        )

    return trust_core.verify_suite_attestation(
        seal_d, contract, bundle_data=bundle_data, verify_attest_fn=_run_attest,
        seal_sha256=_sha256_norm_file(seal_p),
    )


def verify_suite_switch(head_anc, seal_d, *, root=None, receipt=None,
                        target_upstream_workflow=None, target_upstream_ref=None):
    """Verify owner-signed `suite.switch` (plus `key.rotate` if contract changed) for downgrades or switches."""
    rt = root or gate.GATE_REPO
    rec = receipt if receipt is not None else load_receipt(root=rt)
    rname = (head_anc or {}).get("repo") or repo_id(rt)
    pub, pq_pub, revoked = (head_anc or {}).get("approver_pub"), (head_anc or {}).get("pq_pub"), (head_anc or {}).get("revoked_ids") or ()
    target_obj = dict(seal_d or {}, **{
        k: v for k, v in (("upstream_workflow", target_upstream_workflow), ("upstream_ref", target_upstream_ref)) if v
    })
    h_contract = trust_core.upstream_static_contract(head_anc)
    t_repo, t_wf, t_ref = _target_contract_from_obj(target_obj, h_contract)
    prev_sw, cur_sw, _, old_seq, _, new_seq = suite_switch_pairs(head_anc, target_obj)
    probs = []
    if (t_repo, t_wf, t_ref) != h_contract:
        new_key_anc = dict(head_anc or {}, upstream_repo=t_repo, upstream_workflow=t_wf, upstream_ref=t_ref)
        probs += trust_core.eval_key_rotation(
            head_anc, new_key_anc, receipt=rec, repo_name=rname, pub=pub, pq_pub=pq_pub,
            revoked=revoked, verify_sig_fn=verify_signature,
        )
    if (new_seq < old_seq or (t_repo, t_wf, t_ref) != h_contract) and prev_sw != cur_sw:
        probs += trust_core.verify_receipt(
            rec, repo_name=rname, action=trust_core.SUITE_SWITCH_ACTION, target=_SEAL_REL,
            prev_sha256=prev_sw, target_sha256=cur_sw, pub_b64=pub, pq_pub=pq_pub,
            revoked_ids=revoked, verify_sig_fn=verify_signature,
        )
    return probs


def _verify_anchor_lock(rt, zd, data, anchors, receipt, *, auto_sync=False, ref="HEAD"):
    anc_seq = trust_core.safe_int(anchors.get("suite_seq"), 0)
    seal_seq = trust_core.safe_int(data.get("suite_seq"), 0)
    if anc_seq is None or seal_seq is None:
        return [M("approval.anchors_broken")]
    up_repo, _up_wf, _up_ref = trust_core.upstream_static_contract(anchors)
    seal_up = data.get("upstream_repo") or up_repo
    if seal_seq < anc_seq or seal_up != up_repo:
        return verify_suite_switch(anchors, data, root=rt, receipt=receipt)
    head_anc, err = _baseline_anchors(rt, ref=ref)
    if err:
        return [M("approval.anchors_broken")]
    tree_sha = data.get("tree_sha256") or trust_core.compute_tree_sha(data.get("files") or {})
    anc_tree = anchors.get("suite_tree_sha256")
    if head_anc and _is_suite_switch_target(head_anc, anchors) is not None and not (anc_tree and tree_sha != anc_tree):
        return verify_suite_switch(
            head_anc, data, root=rt, receipt=receipt,
            target_upstream_workflow=anchors.get("upstream_workflow"),
            target_upstream_ref=anchors.get("upstream_ref"),
        )
    cur_file_sha = _sha256_norm_file(seal_path(zd)) or "DELETED"
    head_file_sha = _head_seal_file_sha(rt, ref=ref)
    if head_file_sha and cur_file_sha != head_file_sha:
        return _verify_suite_receipt(rt, anchors, head_file_sha, cur_file_sha, receipt, auto_sync=auto_sync)
    base_tree = (head_anc or {}).get("suite_tree_sha256")
    prev_tree = base_tree if (base_tree and tree_sha != base_tree) else anc_tree
    if prev_tree and tree_sha != prev_tree:
        return _verify_suite_receipt(rt, anchors, prev_tree, tree_sha, receipt, auto_sync=auto_sync)
    return []


def verify_problems(root=None, zdir=None, receipt=None, *, auto_sync=False):
    """Verify `zreflect/SEAL.json`, anti-downgrade switch, and `lock_core` receipt if changed."""
    zd, rt = zdir or gate.zdir(), root or gate.tool_repo()
    zd, data, probs = load_verified_seal(rt, zd)
    if probs or not data:
        return probs
    anchors, anc_err = _require_anchors_or_head(rt)
    if anc_err:
        return anc_err
    if not anchors or not anchors.get("lock_core"):
        return []
    return _verify_anchor_lock(rt, zd, data, anchors, receipt, auto_sync=auto_sync)


def _updated_seal_files(rt, rels, old_files, norm_targets, force_all):
    new_files = {}
    for rel in rels:
        if force_all or rel in norm_targets or rel not in old_files:
            new_files[rel] = {"file_sha256": _sha256_norm_file(os.path.join(rt, rel))}
        else:
            new_files[rel] = old_files[rel]
    return new_files


def reseal(targets, force_all=False, root=None, zdir=None, bump_seq=False):
    """Update `zreflect/SEAL.json` for `targets` (or all suite files when `force_all=True`)."""
    zd = zdir or gate.zdir()
    rt = root or gate.tool_repo()
    old_data, _ = load_seal(seal_path(zd))
    old_files = dict((old_data or {}).get("files") or {})
    rels = _collect_suite_relpaths(rt, zd)
    norm_targets = set() if force_all else {t.replace("\\", "/").lstrip("./") for t in (targets or ())}
    for t in norm_targets:
        if t not in rels:
            return None, M("seal.unlisted_file", file=t)
    new_files = _updated_seal_files(rt, rels, old_files, norm_targets, force_all)
    tree = trust_core.compute_tree_sha(new_files)
    old_seq = int((old_data or {}).get("suite_seq") or 1)
    out = {
        "schema": trust_core.SEAL_SCHEMA,
        "upstream_repo": (old_data or {}).get("upstream_repo") or trust_core.TRUSTED_UPSTREAM_REPO,
        "suite_seq": old_seq + (1 if bump_seq else 0),
        "tree_sha256": tree,
        "files": new_files,
    }
    _write_json_atomic(seal_path(zd), out, indent=1)
    return tree, None


def _load_target_doc(base):
    p = os.path.join(base, "zreflect", _DOC_NAME)
    doc_p = p if os.path.isfile(p) else os.path.join(gate.zdir(), _DOC_NAME)
    spec = importlib.util.spec_from_file_location("_einfacht_target_doc", doc_p)
    if spec is None or spec.loader is None:
        import doc  # noqa: PLC0415
        return doc
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _principles_md_clean(base, md_p):
    doc_mod = _load_target_doc(base)
    try:
        with open(md_p, encoding="utf-8") as fh:
            cur_txt = fh.read()
    except OSError:
        return False
    begin, end = doc_mod.RULES_BEGIN, doc_mod.RULES_END
    if begin not in cur_txt or end not in cur_txt:
        return False
    cur_head, _, cur_rest = cur_txt.partition(begin)
    cur_mid, _, cur_tail = cur_rest.partition(end)
    want = doc_mod.render_rules(doc_mod.all_rules(base)).partition(begin)[2].partition(end)[0].strip()
    if cur_mid.strip() != want:
        return False
    if not _has_git(base):
        return True
    r = _git_run(base, "show", "HEAD:PRINCIPLES.md")
    if r is None:
        return False
    if r.returncode != 0:
        return True
    h_head, sep1, h_rest = r.stdout.partition(begin)
    _h_mid, sep2, h_tail = h_rest.partition(end) if sep1 else ("", "", "")
    return cur_head + cur_tail == (h_head + h_tail if sep1 and sep2 else r.stdout)


def _disk_question_snapshots(root, keys=()):
    files = doc.collect_questions(root=root)
    targets = (set(keys) & set(files)) if keys else set(files)
    return {rel: _question_snapshot(files[rel]) for rel in sorted(targets)}


def verify_pr_base(base_ref, root=None, receipt=None):
    """Verify PR `ANCHORS.json` and `zreflect/SEAL.json` against `base_ref` (fail-closed)."""
    rt = root or gate.GATE_REPO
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
    int_probs = _check_integrity(cur_anc, rt, rec, baseline=head_anc)
    if int_probs:
        return int_probs
    return _verify_anchor_lock(rt, zd, data, cur_anc, rec, ref=base_ref) if head_anc.get("lock_core") else []


def _check_integrity(anchors, root, rec, *, baseline=None):
    head, err = (baseline, None) if baseline is not None else _baseline_anchors(root)
    if err:
        return [M("approval.anchors_broken")]
    rname = anchors.get("repo") or repo_id(root)
    if head is not None:
        rot_probs = trust_core.eval_key_rotation(
            head, anchors, receipt=rec, repo_name=rname,
            pub=head.get("approver_pub"), pq_pub=head.get("pq_pub"),
            revoked=head.get("revoked_ids") or [], verify_sig_fn=verify_signature,
        )
        if rot_probs:
            return rot_probs
    disk_q = None
    if trust_core.is_suite_upgraded(head, anchors):
        keys = set((head or {}).get("questions") or ()) | set(anchors.get("questions") or ())
        disk_q = _disk_question_snapshots(root, keys) if keys else {}
    return trust_core.eval_anchors_integrity(
        head, anchors, receipt=rec,
        repo_name=rname, verify_sig_fn=verify_signature,
        disk_questions=disk_q)


def _run_anchor_gate(root, receipt, auto_sync, eval_fn):
    base = root or gate.GATE_REPO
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
    if any(getattr(p, "code", "") in ("approval.anchors_broken", "trust.suite_downgrade") for p in int_probs):
        return int_probs
    out = int_probs + eval_fn(base, anchors, rec, ctx)
    if auto_sync and receipt is None and out and _auto_sync_for_probs(base, anchors, out):
        rec2 = load_receipt(root=base)
        out = _check_integrity(anchors, base, rec2) + eval_fn(base, anchors, rec2, ctx)
    return out


def _anchor_memo_key(tag, root):
    base = root or gate.GATE_REPO
    r_env = tuple(sorted((k, v) for k, v in os.environ.items() if k.startswith(("REFLECT_", "EINFACHT_"))))
    return f"{tag}|{os.path.abspath(base)}|{r_env!r}"


def check_knobs_anchor(root=None, receipt=None, now=None, *, auto_sync=False):
    """Verify `knobs.json` and `reflect-local/*.py` (including `hook.py`) against `ANCHORS.json`."""
    def _eval(base, anchors, rec, ctx):
        rname, pub, revoked = ctx
        pq_pub = anchors.get("pq_pub")
        out = []
        expected_local = anchors.get("local_scripts") if "local_scripts" in anchors else anchors.get("custom_scripts")
        if expected_local is not None:
            out += trust_core.eval_local_scripts(
                expected_local, local_scripts_map(base), lock_core=bool(anchors.get("lock_core", False)),
                receipt=rec, repo_name=rname, pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, now=now,
                verify_sig_fn=verify_signature)
        if "knobs_sha256" in anchors or os.path.isfile(os.path.join(base, _KNOBS_JSON)):
            cur_sha = _sha256_norm_file(os.path.join(base, _KNOBS_JSON)) or "NONE"
            prev_sha = anchors.get("knobs_sha256", "NONE")
            if cur_sha != prev_sha:
                out += trust_core.verify_receipt(
                    rec, repo_name=rname, action=_GATE_OFF, target=_KNOBS_JSON,
                    prev_sha256=prev_sha, target_sha256=cur_sha, pub_b64=pub, pq_pub=pq_pub,
                    revoked_ids=revoked, now=now, verify_sig_fn=verify_signature)
        if "policy_files" in anchors or policy_files_map(base):
            out += trust_core.eval_policy_files(
                anchors.get("policy_files"), policy_files_map(base),
                receipt=rec, repo_name=rname, pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked,
                now=now, verify_sig_fn=verify_signature)
        return out

    if receipt is None and now is None and not auto_sync:
        return gate.inproc_memo(_anchor_memo_key("knobs_anchor", root), lambda: _run_anchor_gate(root, receipt, auto_sync, _eval))
    return _run_anchor_gate(root, receipt, auto_sync, _eval)


def check_principles_repo(root=None, receipt=None, *, auto_sync=False):
    """Verify `PRINCIPLES.md` and `REFLECT_NO_PRINCIPLES` against `ANCHORS.json` (`doc.py` covered by `SEAL.json`)."""
    def _eval(base, anchors, rec, ctx):
        rname, pub, revoked = ctx
        pq_pub = anchors.get("pq_pub")
        md_sha = _sha256_norm_file(os.path.join(base, _PRINCIPLES_MD))
        no_pr = knobs.flag("REFLECT_NO_PRINCIPLES") is True
        pr = anchors.get("principles") or {}
        probs = []
        if no_pr and not pr.get("no_principles", False):
            probs += trust_core.verify_receipt(
                rec, repo_name=rname, action="principles.disable", target="REFLECT_NO_PRINCIPLES",
                prev_sha256="false", target_sha256="true", pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked,
                verify_sig_fn=verify_signature)
        if not (no_pr and not md_sha and pr.get("no_principles")) and md_sha != pr.get("principles_md_sha256"):
            probs += trust_core.verify_receipt(
                rec, repo_name=rname, action="principles.edit", target=_PRINCIPLES_MD,
                prev_sha256=pr.get("principles_md_sha256", ""), target_sha256=md_sha or "DELETED",
                pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, verify_sig_fn=verify_signature)
        return probs

    if receipt is None and not auto_sync:
        return gate.inproc_memo(_anchor_memo_key("principles_repo", root), lambda: _run_anchor_gate(root, receipt, auto_sync, _eval))
    return _run_anchor_gate(root, receipt, auto_sync, _eval)


def check_off_gates_anchor(off_list, root=None, receipt=None, now=None, *, auto_sync=False):
    """Verify newly disabled gates against `ANCHORS.json`."""
    def _eval(_base, anchors, rec, ctx):
        rname, pub, revoked = ctx
        pq_pub = anchors.get("pq_pub")
        allowed = set(anchors.get("off_gates") or ())
        res = []
        for name in sorted(os.path.basename(f) for f in off_list if os.path.basename(f) not in allowed):
            res += trust_core.verify_receipt(
                rec, repo_name=rname, action=_GATE_OFF, target=name,
                prev_sha256="on", target_sha256="off", pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked,
                now=now, verify_sig_fn=verify_signature)
        return res

    return _run_anchor_gate(root, receipt, auto_sync, _eval)


def _question_snapshot(text):
    fields, _counts, body = doc.parse_question(text)
    st = (fields.get("status") or "").strip().lower()
    st_word = st.split()[0] if st else ""
    return trust_core.question_snapshot(text, st_word or None, fields.get("settling"), body=body)


def check_questions_against_anchor(files, root=None, receipt=None, qdir=None, *, auto_sync=False):
    """Verify `questions/*.md` changes against `ANCHORS.json`."""
    def _eval(base, anchors, rec, ctx):
        rname, pub, revoked = ctx
        pq_pub = anchors.get("pq_pub")
        cfg_qdir = _repo_dir_knob("REFLECT_QUESTIONS", base)
        anc_qdir = (anchors.get("questions_dir") or cfg_qdir).rstrip("/")
        q_map = anchors.get("questions") or {}
        if qdir and qdir.rstrip("/") not in (cfg_qdir, anc_qdir) and any(
            k.startswith((anc_qdir + "/", cfg_qdir + "/")) for k in q_map
        ):
            return [M("approval.anchors_broken")]
        if qdir:
            q_map = {k: v for k, v in q_map.items() if k.startswith(qdir.rstrip("/") + "/")}
        head_anc, _ = _baseline_anchors(base)
        upgraded = trust_core.is_suite_upgraded(head_anc, anchors)
        head_q_map = (head_anc or {}).get("questions") or {}
        probs = []
        for rel in sorted(set(q_map) | set(files)):
            cur = files.get(rel)
            snap = _question_snapshot(cur) if cur is not None else None
            probs += trust_core.eval_question_entry(
                rel, q_map.get(rel), snap, receipt=rec, repo_name=rname, pub=pub, pq_pub=pq_pub,
                revoked=revoked, verify_sig_fn=verify_signature,
                head_q=head_q_map.get(rel), suite_upgraded=upgraded)
        return probs

    return _run_anchor_gate(root, receipt, auto_sync, _eval)


# ---------------------------------------------------------------------------
# Init, Sync, Migrate, Upgrade
# ---------------------------------------------------------------------------

def policy_files_map(root=None):
    """Return `{relpath: sha256}` for all active policy JSONs in `root`."""
    base = root or gate.GATE_REPO
    out = {}
    for k in trust_core.POLICY_KNOBS:
        p = knobs.repo_path(k, base)
        if p and os.path.isfile(p):
            rel = os.path.relpath(p, base).replace("\\", "/")
            sha = _sha256_norm_file(p)
            if sha:
                out[rel] = sha
    return out


def _build_anchors(root, pub_b64=None, pq_pub=None, *,
                   upstream_repo=None, upstream_workflow=None, upstream_ref=None):
    files = doc.collect_questions(root=root)
    q_map = {k: _question_snapshot(v) for k, v in sorted(files.items())}
    off_list = sorted(x.strip() for x in (knobs.get("REFLECT_OFF_GATES") or "").split(",") if x.strip())
    seal_d, _ = load_seal(seal_path(os.path.join(root, "zreflect")))
    def_repo, def_wf, def_ref = pinned_upstream_contract(root, seal_d=seal_d)
    up_repo, up_wf, up_ref = trust_core.upstream_static_contract({
        "upstream_repo": upstream_repo or def_repo,
        "upstream_workflow": upstream_workflow or (def_wf if not upstream_repo or upstream_repo == def_repo else None),
        "upstream_ref": upstream_ref or (def_ref if not upstream_repo or upstream_repo == def_repo else None),
    })
    out = {
        "schema": trust_core.ANCHOR_SCHEMA,
        "repo": repo_id(root),
        "approver_pub": pub_b64 if pub_b64 is not None else pinned_approver_pub(),
        "upstream_repo": up_repo,
        "upstream_workflow": up_wf,
        "upstream_ref": up_ref,
        "lock_core": True,
        "revoked_ids": [],
        "suite_seq": int((seal_d or {}).get("suite_seq") or 1),
        "suite_tree_sha256": (seal_d or {}).get("tree_sha256") or "",
        "knobs_sha256": _sha256_norm_file(os.path.join(root, _KNOBS_JSON)) or "NONE",
        "questions_dir": _repo_dir_knob("REFLECT_QUESTIONS", root),
        "local_scripts": local_scripts_map(root),
        "policy_files": policy_files_map(root),
        "off_gates": off_list,
        "principles": {
            "principles_md_sha256": _sha256_norm_file(os.path.join(root, _PRINCIPLES_MD)),
            "no_principles": knobs.flag("REFLECT_NO_PRINCIPLES") is True,
        },
        "questions": q_map,
    }
    pq = pinned_pq_pub() if pq_pub is None else (pq_pub or None)
    if pq:
        out["pq_pub"] = pq
    return out


def init_anchors(root=None, pub_b64=None, pq_pub=None, *,
                 upstream_repo=None, upstream_workflow=None, upstream_ref=None):
    """Initialize `<repo>/ANCHORS.json` schema v2 if absent."""
    base = root or gate.GATE_REPO
    p = os.path.join(base, ANCHORS_FILE)
    if os.path.exists(p):
        return 1
    write_anchors(base, _build_anchors(
        base, pub_b64=pub_b64, pq_pub=pq_pub,
        upstream_repo=upstream_repo, upstream_workflow=upstream_workflow, upstream_ref=upstream_ref,
    ))
    return 0


def _refresh_untouched_questions(root, migrated):
    q_map = dict(migrated.get("questions") or {})
    snaps = _disk_question_snapshots(root, q_map)
    for rel, old_q in q_map.items():
        snap = snaps.get(rel)
        if isinstance(old_q, dict) and snap and snap.get("sha256") == old_q.get("sha256"):
            q_map[rel] = snap
    migrated["questions"] = q_map


def cmd_migrate(argv=()):
    """Migrate `<repo>/ANCHORS.json` from schema v1/v1-release to v2 OIDC static contract (idempotent, monotonic)."""
    _ = argv
    base = gate.GATE_REPO
    raw = load_anchors(base)
    if not raw:
        return fatal(M("approval.anchors_broken"))
    seal_d, _ = load_seal(seal_path(os.path.join(base, "zreflect")))
    up_repo, up_wf, up_ref = trust_core.upstream_static_contract(
        raw, default_repo=(seal_d or {}).get("upstream_repo") or trust_core.TRUSTED_UPSTREAM_REPO,
    )
    migrated, probs = trust_core.migrate_anchors(
        raw,
        local_scripts=None if "local_scripts" in raw else local_scripts_map(base),
        suite_seq=(seal_d or {}).get("suite_seq"),
        suite_tree_sha=(seal_d or {}).get("tree_sha256"),
        upstream_repo=up_repo,
        upstream_workflow=up_wf,
        upstream_ref=up_ref,
    )
    if probs or not migrated:
        return fatal(probs[0] if probs else M("approval.anchors_broken"))
    _refresh_untouched_questions(base, migrated)
    write_anchors(base, migrated)
    print(f"migrate.ok(schema={migrated['schema']}, suite_seq={migrated['suite_seq']})")
    return 0


def _upgrade_target_contract(dst_anc, seal_d, src, *, target_workflow=None, target_ref=None):
    h_repo, h_wf, h_ref = trust_core.upstream_static_contract(dst_anc)
    t_repo = seal_d.get("upstream_repo") or h_repo
    env_wf = (os.environ.get(UPSTREAM_WORKFLOW_ENV) or "").strip() or None
    env_ref = (os.environ.get(UPSTREAM_REF_ENV) or "").strip() or None
    src_anc = load_anchors(src) if src else None
    src_c = src_anc if (isinstance(src_anc, dict) and t_repo in (src_anc.get("upstream_repo"), src_anc.get("repo"))) else {}
    same_repo = t_repo == h_repo
    wf = target_workflow or env_wf or seal_d.get("upstream_workflow") or src_c.get("upstream_workflow") or (h_wf if same_repo else None)
    ref = target_ref or env_ref or seal_d.get("upstream_ref") or src_c.get("upstream_ref") or (h_ref if same_repo else None)
    return trust_core.upstream_static_contract({
        "upstream_repo": t_repo, "upstream_workflow": wf, "upstream_ref": ref,
    })


def _check_upgrade_lock(dst_anc, seal_d, src_z, *, dst=None, src=None, receipt=None,
                        verify_attest_fn=None, target_workflow=None, target_ref=None):
    old_seq = trust_core.safe_int(dst_anc.get("suite_seq"), 0)
    new_seq = trust_core.safe_int(seal_d.get("suite_seq"), 0)
    if old_seq is None or new_seq is None:
        return M("approval.anchors_broken"), ()
    t_repo, t_wf, t_ref = _upgrade_target_contract(
        dst_anc, seal_d, src, target_workflow=target_workflow, target_ref=target_ref,
    )
    h_repo, h_wf, h_ref = trust_core.upstream_static_contract(dst_anc)
    switched = (new_seq < old_seq) or (t_repo, t_wf, t_ref) != (h_repo, h_wf, h_ref)
    has_tree = bool(dst_anc.get("suite_tree_sha256") or (trust_core.safe_int(dst_anc.get("schema"), 1) or 1) >= 2)
    tree_changed = has_tree and seal_d.get("tree_sha256") != dst_anc.get("suite_tree_sha256")
    up_meta = (t_repo, t_wf, t_ref, switched)
    if not dst_anc.get("lock_core"):
        return None, up_meta
    if switched:
        sw_probs = verify_suite_switch(
            dst_anc, seal_d, root=dst, receipt=receipt,
            target_upstream_workflow=t_wf, target_upstream_ref=t_ref,
        )
        if sw_probs:
            return sw_probs[0], up_meta
    if new_seq != old_seq or tree_changed or switched:
        bundle_p = os.path.join(src_z, ATTEST_BUNDLE_NAME)
        probs = _verify_seal_attestation(
            src_z, seal_d, (t_repo, t_wf, t_ref),
            bundle_path=bundle_p if os.path.isfile(bundle_p) else None,
            verify_attest_fn=verify_attest_fn,
        )
        if probs:
            return probs[0], up_meta
    return None, up_meta


def _validate_upgrade_source(src, dst_anc, *, dst=None, receipt=None,
                             verify_attest_fn=None, target_workflow=None, target_ref=None):
    src_z = os.path.join(src, "zreflect")
    _zd, seal_d, probs = load_verified_seal(src, src_z)
    if probs or not seal_d:
        return None, (), probs[0] if probs else M("seal.broken", path=seal_path(src_z))
    t_repo, t_wf, t_ref = trust_core.upstream_static_contract(seal_d)
    up_meta = (t_repo, t_wf, t_ref, False)
    if dst_anc:
        lock_err, up_meta = _check_upgrade_lock(
            dst_anc, seal_d, src_z, dst=dst, src=src, receipt=receipt,
            verify_attest_fn=verify_attest_fn, target_workflow=target_workflow, target_ref=target_ref,
        )
        if lock_err:
            return None, up_meta, lock_err
    return seal_d, up_meta, None


def _ensure_upgrade_principles_md(dst, migrated):
    md_p = os.path.join(dst, _PRINCIPLES_MD)
    pr = (migrated or {}).get("principles") or {}
    if os.path.isfile(md_p) or pr.get("no_principles") or knobs.flag("REFLECT_NO_PRINCIPLES", root=dst) is True:
        return
    doc_name = knobs.get("REFLECT_DOC", root=dst) or "STATE.md"
    if not os.path.isfile(os.path.join(dst, doc_name)):
        return
    doc_mod = _load_target_doc(dst)
    with open(md_p, "w", encoding="utf-8") as fh:
        fh.write("# PRINCIPLES.md\n\n" + doc_mod.render_rules(doc_mod.all_rules(dst)) + "\n")


def _post_upgrade_refresh(dst, migrated=None):
    _ensure_upgrade_principles_md(dst, migrated)
    sub_env = dict(os.environ, GATE_REPO=dst)
    cmds = [[sys.executable, os.path.join("zreflect", "trust.py"), "--migrate"]] if migrated is not None else []
    cmds.append([sys.executable, _FACTS_REL, "--accept-changes", "--allow-drop"])
    doc_name = knobs.get("REFLECT_DOC", root=dst) or "STATE.md"
    if os.path.isfile(os.path.join(dst, doc_name)):
        cmds.append([sys.executable, _FACTS_REL, "--render-doc"])
    for sub_cmd in cmds:
        r = subprocess.run(sub_cmd, cwd=dst, env=sub_env, capture_output=True, text=True, check=False,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            sys.stderr.write(r.stderr or r.stdout)
            return r.returncode
    hook_py = os.path.join(dst, local_dir_name(dst), "hook.py")
    if os.path.isfile(hook_py):
        subprocess.run([sys.executable, hook_py, "--chain"], cwd=dst, env=sub_env, capture_output=True, text=True,
                       check=False, encoding="utf-8", errors="replace")
    return 0


def _src_registry_knobs(src_z):
    """Statically parse REFLECT_* knob names declared in `src/zreflect/knobs.py` without executing untrusted code."""
    knobs_py = os.path.join(src_z, "knobs.py")
    if not os.path.isfile(knobs_py) or os.path.islink(knobs_py):
        return None
    try:
        with open(knobs_py, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=knobs_py)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "REGISTRY" for t in node.targets)
                and isinstance(node.value, ast.Dict)):
            return {k.value for k in node.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    return None


def _dir_gates(zdir):
    if not os.path.isdir(zdir):
        return set()
    return {f for f in os.listdir(zdir) if gate.is_gate_file(os.path.join(zdir, f))}


def compat_report(src, dst=None):
    """Statelessly compare current `dst` state against target `src` suite (no upgrade history required)."""
    dst_rt = dst or gate.GATE_REPO
    src_z, dst_z = os.path.join(src, "zreflect"), os.path.join(dst_rt, "zreflect")
    dst_anc = load_anchors(dst_rt) or {}
    seal_d, _ = load_seal(seal_path(src_z))
    old_seq = trust_core.safe_int(dst_anc.get("suite_seq"), 0) or 0
    new_seq = trust_core.safe_int((seal_d or {}).get("suite_seq"), 0) or 0
    old_up = dst_anc.get("upstream_repo") or trust_core.TRUSTED_UPSTREAM_REPO
    new_up = (seal_d or {}).get("upstream_repo") or old_up
    src_gates, dst_gates = _dir_gates(src_z), _dir_gates(dst_z)
    src_reg = _src_registry_knobs(src_z)
    cfg = _load_json_dict(os.path.join(dst_rt, _KNOBS_JSON)) or {}
    retired_knobs = (
        sorted(k for k in cfg if isinstance(k, str) and k.startswith("REFLECT_") and k not in src_reg)
        if src_reg is not None else []
    )
    carriers = [f"{k}={cfg[k]!r}" for k in retired_knobs if cfg.get(k)]
    off_gates = sorted(dst_anc.get("off_gates") or ())
    direction = ("switch" if new_up != old_up else
                 ("downgrade" if new_seq < old_seq else ("upgrade" if new_seq > old_seq else "same")))
    return {
        "direction": direction,
        "from_upstream": old_up,
        "to_upstream": new_up,
        "from_seq": old_seq,
        "to_seq": new_seq,
        "added_gates": sorted(src_gates - dst_gates),
        "retired_gates": sorted(dst_gates - src_gates),
        "retired_knobs": retired_knobs,
        "retired_carriers": carriers,
        "stale_off_gates": sorted(g for g in off_gates if src_gates and g not in src_gates),
    }


def format_compat_hints(rep):
    """Format `compat_report` into `i18n` messages (`Message`) for upgrades, downgrades, and distro switches."""
    msgs = [M(
        "trust.compat_summary",
        direction=rep.get("direction", "same"),
        from_up=rep.get("from_upstream", ""),
        from_seq=rep.get("from_seq", 0),
        to_up=rep.get("to_upstream", ""),
        to_seq=rep.get("to_seq", 0),
    )]
    for kind in ("added_gates", "retired_gates", "retired_knobs", "retired_carriers", "stale_off_gates"):
        vals = rep.get(kind) or ()
        if vals:
            msgs.append(M("trust.compat_hint", kind=kind, items=", ".join(vals)))
    return msgs


def _prepare_upgrade(src, dst, *, rep=None, verify_attest_fn=None, target_workflow=None, target_ref=None):
    dst_anc, anc_err = _require_anchors_or_head(dst)
    if anc_err:
        return None, None, anc_err[0]
    head_anc, _ = _baseline_anchors(dst)
    base_anc = head_anc or dst_anc
    seal_d, up_meta, err = _validate_upgrade_source(
        src, base_anc, dst=dst, verify_attest_fn=verify_attest_fn,
        target_workflow=target_workflow, target_ref=target_ref,
    )
    if err or not seal_d:
        return None, None, err
    report = rep if rep is not None else compat_report(src, dst)
    if report["retired_knobs"]:
        items = ", ".join(report["retired_carriers"] or report["retired_knobs"])
        return None, None, M("trust.compat_hint", kind="retired_knobs", items=items)
    if not dst_anc:
        return seal_d, None, None
    t_repo, t_wf, t_ref, switched = up_meta[0], up_meta[1], up_meta[2], up_meta[3]
    base_keys = ("repo", "approver_pub", "pq_pub", "lock_core", "upstream_repo", "upstream_workflow", "upstream_ref", "suite_seq")
    mig_src = dst_anc if not head_anc else dict(dst_anc, **{k: v for k, v in head_anc.items() if k in base_keys})
    migrated, mprobs = trust_core.migrate_anchors(
        mig_src, local_scripts=None if "local_scripts" in dst_anc else local_scripts_map(dst),
        suite_seq=seal_d.get("suite_seq"), suite_tree_sha=seal_d.get("tree_sha256"),
        upstream_repo=t_repo, upstream_workflow=t_wf, upstream_ref=t_ref,
        allow_switch=bool(switched),
    )
    if mprobs or not migrated:
        return None, None, mprobs[0] if mprobs else M("approval.anchors_broken")
    return seal_d, migrated, None


def _refresh_upgraded_principles(dst, had_anchors):
    if not had_anchors:
        return
    migrated = load_anchors(dst)
    if not migrated:
        return
    pr = trust_core.clean_principles(migrated.get("principles"))
    md_p = os.path.join(dst, _PRINCIPLES_MD)
    no_pr = bool(pr.get("no_principles") or knobs.flag("REFLECT_NO_PRINCIPLES", root=dst) is True) and not os.path.isfile(md_p)
    if no_pr:
        pr["no_principles"] = True
        pr["principles_md_sha256"] = ""
    elif (not migrated.get("lock_core") or _baseline_anchors(dst)[0] is None) and os.path.isfile(md_p) and _principles_md_clean(dst, md_p):
        pr["principles_md_sha256"] = _sha256_norm_file(md_p)
    if pr != migrated.get("principles"):
        migrated["principles"] = pr
        write_anchors(dst, migrated)


def _rollback_upgrade(dst, dst_z, bak_z, bak_ruff, had_ruff, old_anc_bytes):
    if os.path.isdir(bak_z):
        if os.path.isdir(dst_z):
            shutil.rmtree(dst_z, ignore_errors=True)
        shutil.move(bak_z, dst_z)
    dst_ruff = os.path.join(dst, _RUFF_TOML)
    if had_ruff and os.path.isfile(bak_ruff):
        shutil.copy2(bak_ruff, dst_ruff)
    elif not had_ruff and os.path.isfile(dst_ruff):
        os.unlink(dst_ruff)
    anc_p = os.path.join(dst, ANCHORS_FILE)
    if old_anc_bytes is not None:
        with open(anc_p, "wb") as fh:
            fh.write(old_anc_bytes)


def _atomic_swap_upgrade(src, dst, migrated, _mid_hook):
    dst_z = os.path.join(dst, "zreflect")
    stage = tempfile.mkdtemp(prefix=".zreflect-stage-", dir=dst)
    staged_z, bak_z, bak_ruff = os.path.join(stage, "zreflect"), os.path.join(stage, "bak_zreflect"), os.path.join(stage, "bak_ruff.toml")
    dst_ruff = os.path.join(dst, _RUFF_TOML)
    had_ruff = os.path.isfile(dst_ruff)
    anc_p = os.path.join(dst, ANCHORS_FILE)
    old_anc_bytes = open(anc_p, "rb").read() if os.path.isfile(anc_p) else None
    try:
        shutil.copytree(
            os.path.join(src, "zreflect"), staged_z, symlinks=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ATTEST_BUNDLE_NAME),
        )
        if os.path.isdir(dst_z):
            shutil.move(dst_z, bak_z)
        if had_ruff:
            shutil.copy2(dst_ruff, bak_ruff)
        if _mid_hook is not None:
            _mid_hook()
        shutil.move(staged_z, dst_z)
        src_ruff = os.path.join(src, _RUFF_TOML)
        if os.path.isfile(src_ruff) and not os.path.islink(src_ruff):
            shutil.copy2(src_ruff, dst_ruff)
        if migrated is not None:
            write_anchors(dst, migrated)
    except BaseException:
        _rollback_upgrade(dst, dst_z, bak_z, bak_ruff, had_ruff, old_anc_bytes)
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _run_upgrade(src, dst, *, _mid_hook=None, verify_attest_fn=None, target_workflow=None, target_ref=None):
    if os.path.realpath(src) == os.path.realpath(dst):
        return fatal(M("trust.unknown_command"))
    rep = compat_report(src, dst)
    seal_d, migrated, err = _prepare_upgrade(
        src, dst, rep=rep, verify_attest_fn=verify_attest_fn,
        target_workflow=target_workflow, target_ref=target_ref,
    )
    if err or not seal_d:
        return fatal(err)
    unsafe = _suite_unsafe_files(src, os.path.join(src, "zreflect"))
    if unsafe:
        return fatal(unsafe[0])
    _atomic_swap_upgrade(src, dst, migrated, _mid_hook)
    rc = _post_upgrade_refresh(dst, migrated)
    if rc != 0:
        return rc
    _refresh_upgraded_principles(dst, migrated is not None)
    hint_msgs = format_compat_hints(rep)
    if len(hint_msgs) > 1 or rep.get("direction") in ("downgrade", "switch"):
        for msg in hint_msgs:
            print(msg)
    print(f"upgrade.ok(from={src!r}, suite_seq={seal_d.get('suite_seq', 1)})")
    return 0


def _upgrade_flag_val(argv, flag):
    if flag not in argv:
        return None
    idx = argv.index(flag)
    return argv[idx + 1] if idx + 1 < len(argv) and not argv[idx + 1].startswith("-") else None


def _upgrade_dst(argv, src):
    if "--repo" in argv:
        explicit = _upgrade_flag_val(argv, "--repo")
        return os.path.abspath(explicit) if (explicit and os.path.isdir(explicit)) else None
    cur_repo = os.path.abspath(gate.GATE_REPO)
    cwd = os.path.abspath(os.getcwd())
    if (not os.environ.get("GATE_REPO")
            and os.path.realpath(cur_repo) == os.path.realpath(gate.tool_repo())
            and os.path.realpath(src) == os.path.realpath(gate.tool_repo())
            and os.path.realpath(cwd) != os.path.realpath(src)):
        return cwd
    return cur_repo


def cmd_upgrade(argv, *, verify_attest_fn=None):
    """Out-of-repo painless suite upgrade: verify OIDC attestation, replace zreflect/ + ruff.toml, preserve reflect-local/."""
    src_arg = _upgrade_flag_val(argv, "--upgrade")
    if not src_arg or not os.path.isdir(os.path.join(src_arg, "zreflect")):
        return fatal(M("trust.unknown_command"))
    src = os.path.abspath(src_arg)
    dst = _upgrade_dst(argv, src)
    if not dst:
        return fatal(M("trust.unknown_command"))
    old_repo = gate.GATE_REPO
    gate.GATE_REPO = dst
    try:
        return _run_upgrade(
            src, dst,
            verify_attest_fn=verify_attest_fn,
            target_workflow=_upgrade_flag_val(argv, "--upstream-workflow"),
            target_ref=_upgrade_flag_val(argv, "--upstream-ref"),
        )
    finally:
        gate.GATE_REPO = old_repo


def _cmd_check_upgrade(argv):
    src_arg = _upgrade_flag_val(argv, "--check-upgrade")
    if not src_arg or not os.path.isdir(os.path.join(src_arg, "zreflect")):
        return fatal(M("trust.unknown_command"))
    src = os.path.abspath(src_arg)
    dst = _upgrade_dst(argv, src)
    if not dst:
        return fatal(M("trust.unknown_command"))
    rep = compat_report(src, dst)
    for msg in format_compat_hints(rep):
        print(msg)
    return 0


def _landed_seal(target, tsha, head_anc, head_seal_sha):
    if target == _SEAL_REL:
        return head_seal_sha is not None and head_seal_sha == tsha
    loc = head_anc.get("local_scripts")
    pf = head_anc.get("policy_files")
    return ((isinstance(loc, dict) and loc.get(target) == tsha)
            or (isinstance(pf, dict) and pf.get(target) == tsha))


def _is_receipt_landed(body, head_anc, head_seal_sha):
    action = body.get("action")
    target = body.get("target") or body.get("target_path") or ""
    tsha = body.get("target_sha256")
    checks = {
        trust_core.KEY_ROTATE_ACTION: lambda: target == ANCHORS_FILE and trust_core.anchor_keys_digest(head_anc) == tsha,
        trust_core.SUITE_SWITCH_ACTION: lambda: target == _SEAL_REL and suite_switch_pairs(head_anc, head_anc)[0] == tsha,
        _GATE_OFF: lambda: (head_anc.get("knobs_sha256") == tsha) if target == _KNOBS_JSON else (target in (head_anc.get("off_gates") or ())),
        _SEAL_CORE: lambda: _landed_seal(target, tsha, head_anc, head_seal_sha),
        "principles.edit": lambda: (head_anc.get("principles") or {}).get("principles_md_sha256") == tsha,
        "principles.disable": lambda: bool((head_anc.get("principles") or {}).get("no_principles")),
        "question.create": lambda: ((head_anc.get("questions") or {}).get(target) or {}).get("sha256") == tsha,
        "question.modify": lambda: ((head_anc.get("questions") or {}).get(target) or {}).get("sha256") == tsha,
        "question.delete": lambda: target not in (head_anc.get("questions") or {}),
    }
    fn = checks.get(action)
    return bool(fn()) if fn else False


def _gc_dedup_key(body):
    return tuple(_bundle_key_part(v) for v in (
        body.get("repo"), body.get("action"), body.get("target") or body.get("target_path"),
        body.get("prev_sha256"), body.get("target_sha256"),
    ))


def _upstream_baseline_settled(base, head_anc, head_seal_sha):
    if not _has_git(base):
        return True
    for ref in ("origin/main", "origin/master", "@{upstream}"):
        chk = _git_run(base, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if chk is not None and chk.returncode == 0:
            up_anc, up_err = _baseline_anchors(base, ref=ref)
            return (
                not up_err and up_anc is not None
                and up_anc == head_anc
                and _head_seal_file_sha(base, ref=ref) == head_seal_sha
            )
    return True


def _anchor_key_pairs(head_anc, anc):
    pairs: list[tuple[str, str | None]] = []
    for src in (head_anc, anc):
        if not isinstance(src, dict):
            continue
        pub = src.get("approver_pub")
        if isinstance(pub, str) and pub.strip():
            pq_raw = src.get("pq_pub")
            pair: tuple[str, str | None] = (pub, str(pq_raw) if pq_raw else None)
            if pair not in pairs:
                pairs.append(pair)
    return pairs


def _receipt_sig_invalid(rec, pub_b64, pq_pub):
    payload = trust_core.canonical_payload(rec)
    ok, err = verify_signature(payload, str(rec.get("sig") or ""), pub_b64)
    if not ok:
        return err != "crypto_unavailable"
    if not pq_pub:
        return False
    ok_pq, err_pq = verify_signature(payload, str(rec.get("pq_sig") or ""), pq_pub)
    return not ok_pq and err_pq != "crypto_unavailable"


def _should_prune_gc_receipt(rec, *, rname, cur_now, head_anc, prune_landed,
                             head_seal_sha, revoked_ids, key_pairs):
    b = trust_core.receipt_body(rec)
    exp = trust_core.parse_iso(b.get("expires_at"))
    if exp is None or exp <= cur_now:
        return True, None
    if (b.get("repo") != rname
            or b.get("action") not in trust_core.ACTIVE_RECEIPT_ACTIONS
            or trust_core.is_revoked(b, revoked_ids) is not None):
        return True, None
    if key_pairs and all(_receipt_sig_invalid(rec, pub, pq) for pub, pq in key_pairs):
        return True, None
    if prune_landed and _is_receipt_landed(b, head_anc, head_seal_sha):
        return True, None
    return False, exp


def _filter_gc_receipts(items, *, rname, cur_now, head_anc, prune_landed,
                        head_seal_sha, revoked_ids=(), key_pairs=()):
    candidates = []
    for idx, rec in enumerate(items):
        prune, exp = _should_prune_gc_receipt(
            rec, rname=rname, cur_now=cur_now, head_anc=head_anc,
            prune_landed=prune_landed, head_seal_sha=head_seal_sha,
            revoked_ids=revoked_ids, key_pairs=key_pairs,
        )
        if not prune and exp is not None:
            candidates.append((exp, idx, rec))
    best: dict[tuple, tuple] = {}
    for exp, idx, rec in candidates:
        key = _gc_dedup_key(trust_core.receipt_body(rec))
        cur = best.get(key)
        if cur is None or (exp, -idx) > (cur[0], -cur[1]):
            best[key] = (exp, idx, rec)
    ordered = sorted(best.values(), key=lambda entry: entry[1])
    return [rec for _exp, _idx, rec in ordered]


def gc_receipts(root=None, *, now=None):
    """Prune dead, invalid, revoked, duplicate, and safely landed receipts from the default local bundle."""
    if os.environ.get(RECEIPT_ENV):
        return 0
    base = root or gate.GATE_REPO
    out_path = _default_receipt_path(base)
    items = _read_bundle_items(out_path) if os.path.isfile(out_path) else []
    if not items:
        return 0
    cur_now = now or trust_core.datetime.now(trust_core.timezone.utc)
    anc, (head_anc, _) = load_anchors(base), _baseline_anchors(base)
    rname = (anc or {}).get("repo") or (head_anc or {}).get("repo") or repo_id(base)
    head_seal_sha = _head_seal_file_sha(base) if head_anc else None
    prune_landed = bool(head_anc and anc and anc == head_anc
                        and _upstream_baseline_settled(base, head_anc, head_seal_sha))
    revoked_ids = set((anc or {}).get("revoked_ids") or ()) | set((head_anc or {}).get("revoked_ids") or ())
    kept = _filter_gc_receipts(
        items, rname=rname, cur_now=cur_now, head_anc=head_anc,
        prune_landed=prune_landed, head_seal_sha=head_seal_sha if prune_landed else None,
        revoked_ids=revoked_ids, key_pairs=_anchor_key_pairs(head_anc, anc),
    )
    removed = len(items) - len(kept)
    if removed > 0:
        _write_json_atomic(out_path, {"receipts": kept})
    return removed


def _build_synced_anchors(root, anchors, head):
    up_repo, up_wf, up_ref = trust_core.upstream_static_contract(anchors)
    synced = _build_anchors(
        root,
        pub_b64=anchors.get("approver_pub"),
        pq_pub=anchors.get("pq_pub") or "",
        upstream_repo=up_repo,
        upstream_workflow=up_wf,
        upstream_ref=up_ref,
    )
    synced["repo"] = anchors.get("repo") or synced["repo"]
    synced["lock_core"] = bool(anchors.get("lock_core", True))
    synced["revoked_ids"] = sorted(
        set(anchors.get("revoked_ids") or ()) | set((head or {}).get("revoked_ids") or ())
    )
    return synced


def _head_converge_probs(root, head_anc, synced, rec):
    zd, data, disk_probs = load_verified_seal(root, os.path.join(root, "zreflect"))
    if disk_probs or not data:
        return disk_probs
    seal_probs = _verify_anchor_lock(root, zd, data, head_anc, rec, auto_sync=False) if head_anc.get("lock_core") else []
    return seal_probs + _check_integrity(synced, root, rec, baseline=head_anc)


def _try_converge_split_baseline(root, anchors):
    head_anc, err = _baseline_anchors(root)
    if err or head_anc is None or anchors == head_anc:
        return None, None
    rec = load_receipt(root=root)
    int_probs = _check_integrity(anchors, root, rec)
    if int_probs:
        return None, int_probs
    synced = _build_synced_anchors(root, anchors, head_anc)
    conv_probs = _head_converge_probs(root, head_anc, synced, rec)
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
    probs = _all_anchor_probs(root, auto_sync=False)
    synced = None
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
# Selftests
# ---------------------------------------------------------------------------

def _stub_entry_from_meta(meta):
    repo, wf, ref = meta["repo"], meta["wf"], meta["ref"]
    return {
        "attestation": {
            "bundle": {
                "mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
                "dsseEnvelope": {"payload": base64.b64encode(trust_core.canonical_json(meta)).decode("ascii")},
            },
        },
        "verificationResult": {
            "signature": {"certificate": {
                "RunnerEnvironment": meta["runner"],
                "SourceRepository": repo,
                "SourceRepositoryRef": ref,
                "BuildSignerURI": f"https://github.com/{wf}@{ref}",
            }},
            "statement": {
                "predicateType": "https://slsa.dev/provenance/v1",
                "subject": [{"name": _SEAL_REL, "digest": {"sha256": meta["digest"]}}],
            },
        },
    }


def _write_stub_oidc_bundle(zd, repo=trust_core.TRUSTED_UPSTREAM_REPO, wf=None,
                            ref=trust_core.DEFAULT_UPSTREAM_REF, runner="github-hosted"):
    digest = _sha256_norm_file(seal_path(zd)) or ""
    wf_val = wf or f"{repo}/.github/workflows/attest-suite.yml"
    bundle_obj = _stub_entry_from_meta({"repo": repo, "wf": wf_val, "ref": ref, "runner": runner, "digest": digest})["attestation"]["bundle"]
    with open(os.path.join(zd, ATTEST_BUNDLE_NAME), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(bundle_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n")


def _offline_oidc_stub(_seal_d, _contract, bundle_data):
    entries = trust_core.parse_attest_entries(bundle_data)
    if not entries:
        return False, "attestation_missing"
    out = []
    for item in entries:
        b64 = ((item.get("dsseEnvelope") or {}).get("payload") if isinstance(item, dict) else None) or ""
        try:
            meta = json.loads(base64.b64decode(b64).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return False, "signature_invalid"
        if not isinstance(meta, dict) or not all(k in meta for k in ("repo", "wf", "ref", "runner", "digest")):
            return False, "signature_invalid"
        out.append(_stub_entry_from_meta(meta))
    return True, out


_MOCK_GH_PY = r'''import ast
import base64, hashlib, json, os, sys
args = sys.argv[1:]
def arg(flag):
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else ""
seal_p = args[2] if len(args) > 2 else ""
raw = open(seal_p, "rb").read() if os.path.isfile(seal_p) else b""
sha = hashlib.sha256(raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")).hexdigest()
repo, wf, ref = arg("--repo"), arg("--signer-workflow"), arg("--source-ref")
b_p = arg("--bundle")
items = []
if b_p and os.path.isfile(b_p):
    for ln in open(b_p, encoding="utf-8"):
        if ln.strip():
            obj = json.loads(ln)
            b64 = (obj.get("dsseEnvelope") or {}).get("payload") or ""
            m = json.loads(base64.b64decode(b64).decode("utf-8"))
            items.append((obj, m))
else:
    live_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "live_map.json")
    live = json.load(open(live_p, encoding="utf-8")) if os.path.isfile(live_p) else {}
    m = live.get(sha)
    if m:
        obj = {"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
               "dsseEnvelope": {"payload": base64.b64encode(json.dumps(m, sort_keys=True, separators=(",", ":")).encode()).decode("ascii")}}
        items.append((obj, m))
out = []
for obj, m in items:
    if m.get("runner") != "github-hosted":
        sys.stderr.write("self-hosted runner rejected\n"); sys.exit(1)
    if (m.get("repo"), m.get("wf"), m.get("ref")) != (repo, wf, ref):
        sys.stderr.write("signer workflow/source-ref mismatch\n"); sys.exit(1)
    if m.get("digest") != sha:
        sys.stderr.write("digest mismatch\n"); sys.exit(1)
    out.append({"attestation": {"bundle": obj}, "verificationResult": {
        "signature": {"certificate": {"RunnerEnvironment": m["runner"], "SourceRepository": repo,
                                      "SourceRepositoryRef": ref, "BuildSignerURI": f"https://github.com/{wf}@{ref}"}},
        "statement": {"predicateType": "https://slsa.dev/provenance/v1",
                      "subject": [{"name": "zreflect/SEAL.json", "digest": {"sha256": sha}}]}}})
if not out:
    sys.stderr.write("no attestations found\n"); sys.exit(1)
print(json.dumps(out))
'''


class _MockGhPath:
    def __init__(self, rt, live_map=None):
        self.bindir = os.path.join(rt, "_mock_gh_bin")
        self.live_map = live_map or {}
        self.old_path = None

    def __enter__(self):
        os.makedirs(self.bindir, exist_ok=True)
        script = os.path.join(self.bindir, "gh_mock.py")
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(_MOCK_GH_PY)
        _write_json_atomic(os.path.join(self.bindir, "live_map.json"), self.live_map)
        if os.name == "nt":
            bat = os.path.join(self.bindir, "gh.cmd")
            with open(bat, "w", encoding="utf-8") as fh:
                fh.write(f'@echo off\r\n"{sys.executable}" "%~dp0\\gh_mock.py" %*\r\n')
        else:
            sh = os.path.join(self.bindir, "gh")
            with open(sh, "w", encoding="utf-8") as fh:
                fh.write(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
            os.chmod(sh, 0o755)
        self.old_path = os.environ.get("PATH")
        os.environ["PATH"] = self.bindir + os.pathsep + (self.old_path or "")
        return self

    def __exit__(self, *_a):
        if self.old_path is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = self.old_path


def _live_oidc_stub(seal_p_map):
    def _verify(seal_d, contract, bundle_data):
        if bundle_data:
            return _offline_oidc_stub(seal_d, contract, bundle_data)
        seal_p = seal_p_map.get(seal_d.get("tree_sha256"))
        if not seal_p:
            return False, "attestation_missing"
        repo, wf, ref = contract
        meta = {"repo": repo, "wf": wf, "ref": ref, "runner": "github-hosted", "digest": _sha256_norm_file(seal_p) or ""}
        return True, [_stub_entry_from_meta(meta)]
    return _verify


def _selftest_local_scripts_and_upgrade():
    pub_b64 = base64.b64encode(b"0" * 32).decode("ascii")
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "src")
        dst = os.path.join(d, "dst")
        os.makedirs(os.path.join(src, "zreflect"))
        os.makedirs(os.path.join(dst, "zreflect"))
        os.makedirs(os.path.join(dst, "reflect-local"))
        with open(os.path.join(src, "zreflect", _DOC_NAME), "w", encoding="utf-8") as fh:
            fh.write("RULES = ()\n")
        with open(os.path.join(src, _RUFF_TOML), "w", encoding="utf-8") as fh:
            fh.write("line-length = 120\n")
        shutil.copy2(os.path.join(src, "zreflect", _DOC_NAME), os.path.join(dst, "zreflect", _DOC_NAME))
        shutil.copy2(os.path.join(src, _RUFF_TOML), os.path.join(dst, _RUFF_TOML))
        # Build v2 SEAL in src with suite_seq=2 and OIDC SUITE.sig.jsonl
        files_map = {
            _RUFF_TOML: {"file_sha256": _sha256_norm_file(os.path.join(src, _RUFF_TOML))},
            _DOC_REL: {"file_sha256": _sha256_norm_file(os.path.join(src, _DOC_REL))},
        }
        tree = trust_core.compute_tree_sha(files_map)
        with open(os.path.join(src, "zreflect", SEAL_NAME), "w", encoding="utf-8") as fh:
            json.dump({"schema": 2, "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO, "suite_seq": 2,
                       "tree_sha256": tree, "files": files_map}, fh)
        _write_stub_oidc_bundle(os.path.join(src, "zreflect"))
        # Setup dst with custom reflect-local/hook.py & measure_app.py
        hook_p = os.path.join(dst, "reflect-local", "hook.py")
        meas_p = os.path.join(dst, "reflect-local", "measure_app.py")
        with open(hook_p, "w", encoding="utf-8") as fh:
            fh.write("# custom consumer hook\n")
        with open(meas_p, "w", encoding="utf-8") as fh:
            fh.write("def measure():\n    return {}\n")
        anc = {
            "schema": 2, "repo": _TEST_CONSUMER, "approver_pub": pub_b64, "lock_core": True,
            "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": "0" * 64,
            "knobs_sha256": "NONE", "questions_dir": "questions",
            "local_scripts": local_scripts_map(dst),
            "off_gates": [], "principles": {}, "questions": {},
        }
        write_anchors(dst, anc)
        # Tampering reflect-local/hook.py without receipt must fail with approval.receipt_required
        with open(hook_p, "w", encoding="utf-8") as fh:
            fh.write("# disarmed\n")
        probs = check_knobs_anchor(root=dst, receipt={"receipts": []})
        if [p.code for p in probs] != ["approval.receipt_required"]:
            return False
        # Restore hook_p and test downgrade rejection (suite_seq 3 -> 2)
        with open(hook_p, "w", encoding="utf-8") as fh:
            fh.write("# custom consumer hook\n")
        write_anchors(dst, dict(anc, suite_seq=3))
        old_repo = gate.GATE_REPO
        try:
            gate.GATE_REPO = dst
            if cmd_upgrade(["--upgrade", src], verify_attest_fn=_offline_oidc_stub) != 2:
                return False
        finally:
            gate.GATE_REPO = old_repo
        return os.path.isfile(hook_p) and os.path.isfile(meas_p)


def _selftest_reseal_approval():
    with tempfile.TemporaryDirectory() as rt:
        os.makedirs(os.path.join(rt, "zreflect"))
        with open(os.path.join(rt, "zreflect", "a.py"), "w", encoding="utf-8") as fh:
            fh.write("x = 1\n")
        tree, err = reseal(["zreflect/a.py"], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        if err or not tree:
            return False
        with open(os.path.join(rt, "zreflect", "new_unsealed.py"), "w", encoding="utf-8") as fh:
            fh.write("y = 2\n")
        unlisted = verify_problems(root=rt, zdir=os.path.join(rt, "zreflect"), receipt={"receipts": []})
        if [p.code for p in unlisted] != ["seal.unlisted_file"]:
            return False
        os.remove(os.path.join(rt, "zreflect", "new_unsealed.py"))
        write_anchors(rt, {
            "schema": 2, "repo": _TEST_ORG, "approver_pub": pinned_approver_pub(), "lock_core": True,
            "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": "0" * 64,
            "knobs_sha256": "NONE", "questions_dir": "questions", "local_scripts": {},
            "off_gates": [], "principles": {}, "questions": {},
        })
        probs = verify_problems(root=rt, zdir=os.path.join(rt, "zreflect"), receipt={"receipts": []})
        return [p.code for p in probs] == ["approval.receipt_required"]


def _selftest_crlf_and_verify():
    with tempfile.TemporaryDirectory() as rt:
        os.makedirs(os.path.join(rt, ".git"))
        lf_p = os.path.join(rt, "lf.json")
        crlf_p = os.path.join(rt, "crlf.json")
        with open(lf_p, "wb") as fh:
            fh.write(b'{\n  "k": "v"\n}\n')
        with open(crlf_p, "wb") as fh:
            fh.write(b'{\r\n  "k": "v"\r\n}\r\n')
        h_lf, h_crlf = _sha256_norm_file(lf_p), _sha256_norm_file(crlf_p)
        if not h_lf or h_lf != h_crlf or _sha256_bytes_norm(b'{\n  "k": "v"\n}\n') != h_crlf:
            return False
        seen: dict[str, bool] = {}
        orig = globals()["_post_auto_sync"]
        globals()["_post_auto_sync"] = lambda _u, p, _o: seen.setdefault(p["target_path"], True)
        try:
            probs = [M("approval.receipt_required", action=_GATE_OFF, target=_KNOBS_JSON),
                     M("approval.receipt_required", action=_GATE_OFF, target="check_readme_sync.py")]
            if (not _auto_sync_for_probs(rt, {"approver_pub": "x"}, probs)
                    or seen.get("check_readme_sync.py") is not True or len(seen) != 2):
                return False
        finally:
            globals()["_post_auto_sync"] = orig
    ok, err = verify_signature(b"msg", "AA==", base64.b64encode(b"0" * 32).decode("ascii"))
    return (not ok) and err in ("signature_invalid", "crypto_unavailable")


def _selftest_no_http_on_verify():
    with tempfile.TemporaryDirectory() as rt:
        os.makedirs(os.path.join(rt, "zreflect"))
        with open(os.path.join(rt, "zreflect", "a.py"), "w", encoding="utf-8") as fh:
            fh.write("x = 1\n")
        reseal(["zreflect/a.py"], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        write_anchors(rt, {
            "schema": 2, "repo": _TEST_ORG, "approver_pub": pinned_approver_pub(), "lock_core": True,
            "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": "0" * 64,
            "knobs_sha256": "NONE", "questions_dir": "questions", "local_scripts": {},
            "off_gates": [], "principles": {}, "questions": {},
        })
        posted: list[dict] = []
        orig = globals()["_post_auto_sync"]

        def _record(_u, p, _o):
            posted.append(p)
            return False

        globals()["_post_auto_sync"] = _record
        try:
            probs = verify_problems(root=rt, zdir=os.path.join(rt, "zreflect"), receipt={"receipts": []})
            kprobs = check_knobs_anchor(root=rt, receipt={"receipts": []})
            qprobs = check_questions_against_anchor({"questions/01.md": "x"}, root=rt, receipt={"receipts": []})
            if posted or not probs or kprobs or not qprobs:
                return False
        finally:
            globals()["_post_auto_sync"] = orig
    with tempfile.TemporaryDirectory() as rt2:
        genv = _clean_git_env()
        subprocess.run(["git", "init", "-q", rt2], check=True, env=genv)
        subprocess.run(["git", "-C", rt2, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", rt2, "config", "user.name", "t"], check=True, env=genv)
        os.makedirs(os.path.join(rt2, "zreflect"))
        with open(os.path.join(rt2, "zreflect", "a.py"), "w", encoding="utf-8") as fh:
            fh.write("x = 1\n")
        reseal(["zreflect/a.py"], force_all=True, root=rt2, zdir=os.path.join(rt2, "zreflect"))
        with open(os.path.join(rt2, _KNOBS_JSON), "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        cnt, rname, out_p = pull_receipts(
            root=rt2,
            fetcher=lambda _u, _r: [{"payload": {"repo": "r/x", "action": _GATE_OFF, "target_path": "x", "expires_at": 1}, "sig": "s"}],
        )
        if cnt != 1 or not rname or not os.path.isfile(out_p):
            return False
        def _fail_fetch(_u, _r):
            raise OSError("offline")
        if _sync_settled(rt2, fetcher=_fail_fetch) != 2:
            return False
        write_anchors(rt2, {"schema": 2, "repo": "r/x", "approver_pub": "PUB", "lock_core": False,
                            "revoked_ids": [], "suite_seq": 1,
                            "knobs_sha256": _sha256_norm_file(os.path.join(rt2, _KNOBS_JSON)),
                            "questions_dir": "questions", "local_scripts": {}, "off_gates": [],
                            "principles": {}, "questions": {}})
        old_repo = gate.GATE_REPO
        try:
            gate.GATE_REPO = rt2
            if _sync_settled(rt2, fetcher=lambda _u, _r: []) != 0:
                return False
        finally:
            gate.GATE_REPO = old_repo
        # Expired receipt from pull_receipts must have been GC'd during _sync_settled
        if (load_receipt(path=out_p) or {}).get("receipts"):
            return False
    return True


def _selftest_worktree_and_baseline():
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        subprocess.run(["git", "init", "-q", rt], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.name", "t"], check=True, env=genv)
        with open(os.path.join(rt, _KNOBS_JSON), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_OFF_GATES": "check_ab.py"}\n')
        subprocess.run(["git", "-C", rt, "add", _KNOBS_JSON], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "init"], check=True, env=genv)
        wt = os.path.join(rt, ".wt-tmp")
        subprocess.run(["git", "-C", rt, "worktree", "add", "--detach", "-q", wt, "HEAD"], check=True, env=genv)
        try:
            if os.path.realpath(_default_receipt_path(wt)) != os.path.realpath(_default_receipt_path(rt)):
                return False
        finally:
            subprocess.run(["git", "-C", rt, "worktree", "remove", "--force", wt], check=False, env=genv)
        anc = {
            "schema": 2, "repo": _TEST_ORG, "approver_pub": pinned_approver_pub(), "lock_core": True,
            "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": "0" * 64,
            "knobs_sha256": "anchored_prev_sha", "questions_dir": "questions", "local_scripts": {},
            "off_gates": [], "principles": {}, "questions": {},
        }
        reqs = build_requests([_KNOBS_JSON], root=rt, repo_name=_TEST_ORG, anchors=anc)
        return len(reqs) == 1 and reqs[0]["prev_sha256"] == "anchored_prev_sha"


def _selftest_runtime_ignores_oidc_bundle():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
    except ImportError:
        return True
    genv = _clean_git_env()
    priv = Ed25519PrivateKey.generate()
    local_pub = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    with tempfile.TemporaryDirectory() as rt:
        subprocess.run(["git", "init", "-q", rt], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.name", "t"], check=True, env=genv)
        zd = os.path.join(rt, "zreflect")
        os.makedirs(zd)
        shutil.copy2(os.path.join(gate.zdir(), _DOC_NAME), os.path.join(zd, _DOC_NAME))
        tree, err = reseal([_DOC_REL], force_all=True, root=rt, zdir=zd, bump_seq=False)
        if err or not tree:
            return False
        import doc  # noqa: PLC0415
        md_p = os.path.join(rt, _PRINCIPLES_MD)
        with open(md_p, "w", encoding="utf-8") as fh:
            fh.write("# Principles\n\n" + doc.render_rules(doc.all_rules(rt)) + "\n")
        write_anchors(rt, {
            "schema": 2, "repo": _TEST_CONSUMER, "approver_pub": local_pub,
            "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO,
            "upstream_workflow": trust_core.DEFAULT_UPSTREAM_WORKFLOW,
            "upstream_ref": trust_core.DEFAULT_UPSTREAM_REF,
            "lock_core": True, "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": tree,
            "knobs_sha256": "NONE", "questions_dir": "questions", "local_scripts": {},
            "off_gates": [],
            "principles": {"principles_md_sha256": _sha256_norm_file(md_p), "no_principles": False},
            "questions": {},
        })
        subprocess.run(["git", "-C", rt, "add", ANCHORS_FILE, _SEAL_REL, _DOC_REL, _PRINCIPLES_MD], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "init"], check=True, env=genv)
        # Stale/valid SUITE.sig.jsonl on disk after local --reseal or principles edit must not trigger or bypass OIDC
        tree2, err2 = reseal([_DOC_REL], force_all=True, root=rt, zdir=zd, bump_seq=True)
        if err2 or not tree2:
            return False
        _write_stub_oidc_bundle(zd)
        with open(md_p, "w", encoding="utf-8") as fh:
            fh.write("# Principles\n\nedited\n")
        s_probs = verify_problems(root=rt, zdir=zd, receipt={"receipts": []})
        p_probs = check_principles_repo(root=rt, receipt={"receipts": []})
        return (
            [p.code for p in s_probs] == ["approval.receipt_required"]
            and getattr(s_probs[0], "params", {}).get("action") == _SEAL_CORE
            and [p.code for p in p_probs] == ["approval.receipt_required"]
            and getattr(p_probs[0], "params", {}).get("action") == "principles.edit"
        )


def _selftest_happy_upgrade():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
    except ImportError:
        return True
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        src, dst = os.path.join(rt, "src"), os.path.join(rt, "dst")
        src_z = os.path.join(src, "zreflect")
        shutil.copytree(os.path.join(gate.tool_repo(), "zreflect"), src_z,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ATTEST_BUNDLE_NAME))
        shutil.copy2(os.path.join(gate.tool_repo(), _RUFF_TOML), os.path.join(src, _RUFF_TOML))
        tree, err = reseal([_DOC_REL], force_all=True, root=src, zdir=src_z, bump_seq=True)
        if err or not tree:
            return False
        # Upgrade verifies OIDC against upstream live_stub and leaves dst without runtime SUITE.sig.jsonl
        os.makedirs(os.path.join(dst, "zreflect"))
        os.makedirs(os.path.join(dst, "reflect-local"))
        dst_hook = os.path.join(dst, "reflect-local", "hook.py")
        shutil.copy2(os.path.join(gate.tool_repo(), "reflect-local", "hook.py"), dst_hook)
        subprocess.run(["git", "init", "-q", dst], check=True, env=genv)
        stale_pp = os.path.join(dst, ".git", "hooks", "pre-push")
        with open(stale_pp, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\nexec python3 reflect-local/hook.py pre-push\n")
        subprocess.run([sys.executable, _FACTS_REL, "--init"], cwd=src,
                       env=dict(os.environ, GATE_REPO=src), capture_output=True, check=False)
        for fn in ("STATE.md", _PRINCIPLES_MD, "AGENTS.md", "README.md", _KNOBS_JSON):
            if os.path.isfile(os.path.join(src, fn)):
                shutil.copy2(os.path.join(src, fn), os.path.join(dst, fn))
        _write_json_atomic(os.path.join(dst, "FACTS.json"), {"schema": 1, "facts": {"obsolete_key": {"value": 1}}})
        local_pub = Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")
        write_anchors(src, {
            "schema": 2, "repo": "upstream/src", "approver_pub": local_pub,
            "lock_core": True, "suite_seq": 1, "suite_tree_sha256": "0" * 64,
        })
        write_anchors(dst, {
            "schema": 1, "repo": _TEST_CONSUMER, "approver_pub": local_pub,
            "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO,
            "lock_core": True, "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": "0" * 64,
            "knobs_sha256": "NONE", "questions_dir": "questions",
            "custom_scripts": {"reflect-local/hook.py": _sha256_norm_file(dst_hook)},
            "off_gates": [], "principles": {"doc_py_sha256": "old", "principles_md_sha256": "old", "no_principles": False},
            "questions": {},
        })
        live_stub = _live_oidc_stub({tree: seal_path(src_z)})
        old_repo = gate.GATE_REPO
        with _MockGhPath(rt):
            try:
                gate.GATE_REPO = dst
                if cmd_upgrade(["--upgrade", src], verify_attest_fn=live_stub) != 0 or cmd_upgrade(["--upgrade", dst]) == 0:
                    return False
            finally:
                gate.GATE_REPO = old_repo
        upg_anc = load_anchors(dst)
        facts_d = _load_json_dict(os.path.join(dst, "FACTS.json")) or {}
        return bool(upg_anc and upg_anc["schema"] == 2 and "doc_py_sha256" not in upg_anc["principles"]
                    and upg_anc["principles"]["principles_md_sha256"] != "old"
                    and "obsolete_key" not in (facts_d.get("facts") or {})
                    and not os.path.exists(os.path.join(dst, "zreflect", ATTEST_BUNDLE_NAME))
                    and not os.path.exists(stale_pp)
                    and not check_principles_repo(root=dst, receipt={"receipts": []}))


def _selftest_cli_flows():
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        sub = os.path.join(rt, "subrepo")
        nested = os.path.join(sub, "pkg", "inner")
        os.makedirs(nested)
        subprocess.run(["git", "init", "-q", sub], check=True, env=genv)
        if os.path.realpath(_default_receipt_path(nested)) != os.path.realpath(os.path.join(sub, ".git", _RECEIPT_FILE)):
            return False
        if [r["action"] for r in build_requests(["doctor.py"], root=sub, repo_name="r/x")] != [_GATE_OFF]:
            return False
        open(os.path.join(sub, _KNOBS_JSON), "w", encoding="utf-8").write('{"REFLECT_LOCAL_DIR": "cfg-local"}\n')
        saved_ldir = os.environ.pop("REFLECT_LOCAL_DIR", None)
        try:
            if local_dir_name(sub) != "cfg-local":
                return False
            os.environ["REFLECT_LOCAL_DIR"] = "env-local"
            if local_dir_name(sub) != "env-local":
                return False
        finally:
            if saved_ldir is None:
                os.environ.pop("REFLECT_LOCAL_DIR", None)
            else:
                os.environ["REFLECT_LOCAL_DIR"] = saved_ldir
        out_b = os.path.join(sub, ".git", _RECEIPT_FILE)
        r_new = {"payload": {"repo": "r/x", "action": _SEAL_CORE, "target_path": "x", "prev_sha256": "p1", "target_sha256": "t2", "id": "rec-new"}, "sig": "s2"}
        r_old = {"payload": {"repo": "r/x", "action": _SEAL_CORE, "target_path": "x", "prev_sha256": "p0", "target_sha256": "t1", "id": "rec-old"}, "sig": "s1"}
        pull_receipts(root=sub, fetcher=lambda _u, _r: [r_new, r_old])
        loaded = load_receipt(path=out_b)
        if not (isinstance(loaded, dict) and len(loaded.get("receipts") or []) == 2):
            return False
        # git rm ANCHORS.json must still trip anchors_broken; corrupt {} ANCHORS.json must block upgrade
        subprocess.run(["git", "-C", sub, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", sub, "config", "user.name", "t"], check=True, env=genv)
        write_anchors(sub, {"schema": 2, "repo": "r/x", "lock_core": True, "suite_seq": 1})
        subprocess.run(["git", "-C", sub, "add", ANCHORS_FILE], check=True, env=genv)
        subprocess.run(["git", "-C", sub, "commit", "-qm", "anc"], check=True, env=genv)
        subprocess.run(["git", "-C", sub, "rm", "-q", ANCHORS_FILE], check=True, env=genv)
        if ([p.code for p in check_knobs_anchor(root=sub, receipt={"receipts": []})] != ["approval.anchors_broken"]
                or not _require_anchors_or_head(sub)[1]):
            return False
        with open(os.path.join(sub, ANCHORS_FILE), "w", encoding="utf-8") as fh:
            fh.write("{")
        return bool(_require_anchors_or_head(sub)[1])


def _selftest_security_edges():
    with tempfile.TemporaryDirectory() as rt:
        list_b = os.path.join(rt, "list.json")
        payload = {"id": "rec-sec", "repo": "r/x", "action": _SEAL_CORE, "target_path": "a", "prev_sha256": "p0", "target_sha256": "t1"}
        r1 = {"payload": payload, "sig": "s1"}
        r2 = {"payload": {**payload, "target_path": "b", "prev_sha256": "p1", "target_sha256": "t2"}, "sig": "s2"}
        _write_json_atomic(list_b, [r1])
        _save_receipts_to_bundle([r2], list_b)
        if len((load_receipt(path=list_b) or {}).get("receipts") or ()) != 2:
            return False
        bad_b = os.path.join(rt, "bad.json")
        with open(bad_b, "w", encoding="utf-8") as fh:
            fh.write("{")
        try:
            _save_receipts_to_bundle([r2], bad_b)
            return False
        except ValueError:
            pass
    q_txt = "# Q\n**Status:** resolved\n**Settling:** python3 -c pass\n"
    spoof_snap = {"sha256": trust_core.sha256_text(q_txt), "status": "resolved", "settling": "python3 strict", "body_sha256": "other"}
    probs = trust_core.eval_question_entry(
        "questions/01.md", spoof_snap, _question_snapshot(q_txt),
        receipt={"receipts": []}, repo_name="r/x", pub="PUB", revoked=(), verify_sig_fn=verify_signature)
    return [p.code for p in probs] == ["approval.anchors_broken"]


def _selftest_question_evaluation_shared():
    from unittest.mock import patch  # noqa: PLC0415
    rel = "questions/01.md"
    original = "# Q\n**Status:** ready-for-agent\n**Settling:** python3 -c pass\n"
    prior = _question_snapshot(original)
    with patch.object(trust_core, "eval_question_entry", wraps=trust_core.eval_question_entry) as evaluate:
        for previous, current, action in (
            (None, original, "question.create"),
            (prior, None, "question.delete"),
            (prior, original, None),
            (prior, original.replace("ready-for-agent", "ready-for-human"), None),
            (prior, original.replace("ready-for-agent", "resolved"), None),
            (prior, original.replace("# Q", "# New"), "question.modify"),
        ):
            snap = _question_snapshot(current) if current is not None else None
            worktree = trust_core.eval_question_entry(
                rel, previous, snap, receipt=None, repo_name=_TEST_ORG,
                pub="PUB", revoked=(), verify_sig_fn=verify_signature)
            anchors = trust_core._eval_questions_anchor(
                {"questions": {rel: previous} if previous is not None else {}},
                {"questions": {rel: _question_snapshot(current)} if current is not None else {}},
                receipt=None, repo_name=_TEST_ORG, pub="PUB", revoked=(), verify_sig_fn=verify_signature)
            expected = [("approval.receipt_required", action)] if action else []
            if any([(p.code, p.params.get("action")) for p in probs] != expected
                   for probs in (worktree, anchors)):
                return False
        return evaluate.call_count == 12


def _selftest_parser_drift_upgrade():
    genv = _clean_git_env()
    rel = "questions/06-contract.md"
    q_txt = ("# Q6\n\n**Status:** ready-for-agent\n\n**Settling:** python3 -c pass -- rc=0 => ok\n\n"
             "## Related\nSee contract.\n")
    file_sha = trust_core.sha256_text(q_txt)
    old_snap = {"sha256": file_sha, "status": "ready-for-agent",
                "settling": "python3 -c pass -- rc=0 => ok ## Related See contract.",
                "body_sha256": "old_parser_body_hash"}
    new_snap = _question_snapshot(q_txt)
    with tempfile.TemporaryDirectory() as rt:
        subprocess.run(["git", "init", "-q", rt], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.name", "t"], check=True, env=genv)
        os.makedirs(os.path.join(rt, "questions"))
        with open(os.path.join(rt, rel), "w", encoding="utf-8") as fh:
            fh.write(q_txt)
        head_anc = {"schema": 2, "repo": _TEST_CONSUMER, "approver_pub": "PUB", "lock_core": False,
                    "revoked_ids": [], "suite_seq": 1, "knobs_sha256": "NONE", "questions_dir": "questions",
                    "local_scripts": {}, "off_gates": [], "principles": {}, "questions": {rel: old_snap}}
        write_anchors(rt, head_anc)
        subprocess.run(["git", "-C", rt, "add", ANCHORS_FILE, rel], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "init"], check=True, env=genv)
        # 1. Pre-migrate upgrade (suite_seq bumped, questions still match HEAD old parser) must pass
        write_anchors(rt, {**head_anc, "suite_seq": 12})
        if check_questions_against_anchor({rel: q_txt}, root=rt, receipt={"receipts": []}) != []:
            return False
        # 2. Tampering ANCHORS.json[rel] while keeping sha256 identical must still fail anchors_broken
        write_anchors(rt, {**head_anc, "suite_seq": 12, "questions": {rel: {**old_snap, "settling": "true"}}})
        if [p.code for p in check_questions_against_anchor({rel: q_txt}, root=rt, receipt={"receipts": []})] != ["approval.anchors_broken"]:
            return False
        # 3. Re-anchoring to new_snap via cmd_migrate clears worktree & integrity checks
        write_anchors(rt, {**head_anc, "suite_seq": 12})
        old_repo = gate.GATE_REPO
        try:
            gate.GATE_REPO = rt
            if cmd_migrate() != 0:
                return False
        finally:
            gate.GATE_REPO = old_repo
        migrated = load_anchors(rt)
        if not (migrated and migrated["questions"][rel] == new_snap
                and check_knobs_anchor(root=rt, receipt={"receipts": []}) == []
                and check_questions_against_anchor({rel: q_txt}, root=rt, receipt={"receipts": []}) == []):
            return False
        # 4. Question committed in HEAD but absent from ANCHORS.json must submit question.create (prev=NONE)
        unanchored = "questions/80-unanchored.md"
        with open(os.path.join(rt, unanchored), "w", encoding="utf-8") as fh:
            fh.write("# Q80\n\n**Status:** ready-for-agent\n\n**Settling:** python3 -c pass -- rc=0 => ok\n")
        subprocess.run(["git", "-C", rt, "add", unanchored], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "add q80"], check=True, env=genv)
        reqs = build_requests([unanchored], root=rt, repo_name=_TEST_CONSUMER, anchors=migrated)
        return len(reqs) == 1 and reqs[0]["action"] == "question.create" and reqs[0]["prev_sha256"] == "NONE"


def _selftest_keygen_and_atomic_upgrade():
    with tempfile.TemporaryDirectory() as rt:
        kdir = os.path.join(rt, "keys")
        priv_p, pub_p, pub_b64 = generate_keypair(kdir)
        if not (os.path.isfile(priv_p) and os.path.isfile(pub_p) and len(base64.b64decode(pub_b64)) == 32):
            return False
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
        priv = serialization.load_pem_private_key(open(priv_p, "rb").read(), password=None)
        if not isinstance(priv, Ed25519PrivateKey):
            return False
        pub_pem = open(pub_p, "r", encoding="utf-8").read()
        sig_b64 = base64.b64encode(priv.sign(b"probe")).decode("ascii")
        ok, _err = verify_signature(b"probe", sig_b64, pub_pem)
        if not ok:
            return False
        src, dst = os.path.join(rt, "src"), os.path.join(rt, "dst")
        os.makedirs(os.path.join(src, "zreflect"))
        os.makedirs(os.path.join(dst, "zreflect"))
        with open(os.path.join(src, "zreflect", _DOC_REL.split("/")[1]), "w", encoding="utf-8") as fh:
            fh.write("RULES = ()\n")
        with open(os.path.join(dst, "zreflect", "keep.txt"), "w", encoding="utf-8") as fh:
            fh.write("original\n")
        tree, err = reseal([_DOC_REL], force_all=True, root=src, zdir=os.path.join(src, "zreflect"), bump_seq=True)
        if err or not tree:
            return False
        _write_stub_oidc_bundle(os.path.join(src, "zreflect"))
        write_anchors(dst, {"schema": 2, "repo": _TEST_CONSUMER, "approver_pub": pub_pem,
                            "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO,
                            "lock_core": True, "revoked_ids": [], "suite_seq": 1, "knobs_sha256": "NONE",
                            "questions_dir": "questions", "local_scripts": {}, "off_gates": [],
                            "principles": {}, "questions": {}})
        def _abort():
            raise KeyboardInterrupt
        try:
            _run_upgrade(src, dst, _mid_hook=_abort, verify_attest_fn=_offline_oidc_stub)
            return False
        except KeyboardInterrupt:
            pass
        keep_p = os.path.join(dst, "zreflect", "keep.txt")
        if not os.path.isfile(keep_p) or open(keep_p, encoding="utf-8").read() != "original\n":
            return False
        return not any(n.startswith(".zreflect-stage-") for n in os.listdir(dst))


def _selftest_multi_alg_pem(serialization, ec, hashes, ed25519, ed448, rsa, mldsa_mod):
    if mldsa_mod is None:
        return False
    algs = [
        (ed25519.Ed25519PrivateKey.generate(), None),
        (ed448.Ed448PrivateKey.generate(), None),
        (ec.generate_private_key(ec.SECP256R1()), ec.ECDSA(hashes.SHA256())),
        (mldsa_mod.MLDSA44PrivateKey.generate(), None),
        (mldsa_mod.MLDSA65PrivateKey.generate(), None),
        (mldsa_mod.MLDSA87PrivateKey.generate(), None),
    ]
    for priv, sig_alg in algs:
        pub_pem = priv.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
        sig = priv.sign(b"probe", sig_alg) if sig_alg is not None else priv.sign(b"probe")
        sig_b64 = base64.b64encode(sig).decode("ascii")
        if verify_signature(b"probe", sig_b64, pub_pem) != (True, None):
            return False
        if verify_signature(b"tampered", sig_b64, pub_pem)[0]:
            return False
    rsa_pub = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    return verify_signature(b"probe", base64.b64encode(b"x").decode("ascii"), rsa_pub) == (False, "signature_invalid")


def _selftest_hybrid_anchor_checks(rt, priv, pq_priv, other_pq_priv):
    k_sha = _sha256_norm_file(os.path.join(rt, _KNOBS_JSON))
    pay = {"id": "rec-pq-1", "repo": _TEST_ORG, "action": _GATE_OFF, "target_path": _KNOBS_JSON,
           "prev_sha256": "NONE", "target_sha256": k_sha, "expires_at": _EXP_FUTURE}
    raw_pay = trust_core.canonical_json(pay)
    sig_b64 = base64.b64encode(priv.sign(raw_pay)).decode("ascii")
    pq_b64 = base64.b64encode(pq_priv.sign(raw_pay)).decode("ascii")
    wrong_pq_b64 = base64.b64encode(other_pq_priv.sign(raw_pay)).decode("ascii")
    hybrid_rec = {**pay, "sig": sig_b64, "pq_sig": pq_b64}
    if check_knobs_anchor(root=rt, receipt=hybrid_rec) != []:
        return False
    if [p.code for p in check_knobs_anchor(root=rt, receipt={**pay, "sig": sig_b64})] != ["approval.signature_invalid"]:
        return False
    if [p.code for p in check_knobs_anchor(root=rt, receipt={**pay, "sig": sig_b64, "pq_sig": wrong_pq_b64})] != ["approval.signature_invalid"]:
        return False
    orig_mldsa = globals()["_mldsa_mod"]
    globals()["_mldsa_mod"] = lambda: None
    try:
        unavail = [p.code for p in check_knobs_anchor(root=rt, receipt=hybrid_rec)] == ["approval.crypto_unavailable"]
    finally:
        globals()["_mldsa_mod"] = orig_mldsa
    return unavail


def _selftest_pq_env_and_upgrade(rt, priv, pq_priv, pub_pem, pq_pub_pem, pq_pub_p):
    env_rt = os.path.join(rt, "env_repo")
    os.makedirs(env_rt)
    old_env = os.environ.get(APPROVER_PQ_PUB_ENV)
    try:
        os.environ[APPROVER_PQ_PUB_ENV] = pq_pub_p
        if init_anchors(root=env_rt, pub_b64=pub_pem) != 0 or (load_anchors(env_rt) or {}).get("pq_pub") != pq_pub_pem:
            return False
        plain_rt = os.path.join(rt, "plain_sync")
        os.makedirs(os.path.join(plain_rt, "zreflect"))
        with open(os.path.join(plain_rt, "zreflect", "a.py"), "w", encoding="utf-8") as fh:
            fh.write("x = 1\n")
        reseal(["zreflect/a.py"], force_all=True, root=plain_rt, zdir=os.path.join(plain_rt, "zreflect"))
        write_anchors(plain_rt, {"schema": 2, "repo": _TEST_ORG, "approver_pub": pub_pem, "lock_core": False,
                                 "revoked_ids": [], "suite_seq": 1, "knobs_sha256": "NONE",
                                 "questions_dir": "questions", "local_scripts": {}, "off_gates": [],
                                 "principles": {}, "questions": {}})
        old_repo = gate.GATE_REPO
        try:
            gate.GATE_REPO = plain_rt
            if _sync_settled(plain_rt, fetcher=lambda _u, _r: []) != 0 or "pq_pub" in (load_anchors(plain_rt) or {}):
                return False
        finally:
            gate.GATE_REPO = old_repo
    finally:
        if old_env is None:
            os.environ.pop(APPROVER_PQ_PUB_ENV, None)
        else:
            os.environ[APPROVER_PQ_PUB_ENV] = old_env
    return _selftest_hybrid_suite_upgrade(rt, pub_pem, pq_pub_pem)


def _selftest_hybrid_suite_upgrade(rt, pub_pem, pq_pub_pem):
    src, dst = os.path.join(rt, "up_src"), os.path.join(rt, "up_dst")
    shutil.copytree(os.path.join(gate.tool_repo(), "zreflect"), os.path.join(src, "zreflect"),
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ATTEST_BUNDLE_NAME))
    shutil.copy2(os.path.join(gate.tool_repo(), _RUFF_TOML), os.path.join(src, _RUFF_TOML))
    tree, err = reseal([_DOC_REL], force_all=True, root=src, zdir=os.path.join(src, "zreflect"), bump_seq=True)
    if err or not tree:
        return False
    _write_stub_oidc_bundle(os.path.join(src, "zreflect"))
    os.makedirs(os.path.join(dst, "zreflect"))
    with open(os.path.join(dst, _KNOBS_JSON), "w", encoding="utf-8") as fh:
        fh.write('{"REFLECT_MEASURE_MODULE": "measure_example"}\n')
    k_sha = _sha256_norm_file(os.path.join(dst, _KNOBS_JSON)) or "NONE"
    write_anchors(dst, {"schema": 2, "repo": _TEST_CONSUMER, "approver_pub": pub_pem, "pq_pub": pq_pub_pem,
                        "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO,
                        "lock_core": True, "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": "0" * 64,
                        "knobs_sha256": k_sha, "questions_dir": "questions", "local_scripts": {},
                        "off_gates": [], "principles": {"no_principles": True, "principles_md_sha256": ""},
                        "questions": {}})
    old_repo = gate.GATE_REPO
    with _MockGhPath(rt):
        try:
            gate.GATE_REPO = dst
            if cmd_upgrade(["--upgrade", src], verify_attest_fn=_offline_oidc_stub) != 0:
                return False
        finally:
            gate.GATE_REPO = old_repo
    upg = load_anchors(dst) or {}
    return upg.get("pq_pub") == pq_pub_pem and upg.get("upstream_workflow") == trust_core.DEFAULT_UPSTREAM_WORKFLOW


def _selftest_multi_alg_and_pq():
    try:
        from cryptography.hazmat.primitives import hashes, serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519, rsa  # noqa: PLC0415
    except ImportError:
        return False
    mldsa_mod = _mldsa_mod()
    if mldsa_mod is None or not _selftest_multi_alg_pem(serialization, ec, hashes, ed25519, ed448, rsa, mldsa_mod):
        return False
    with tempfile.TemporaryDirectory() as rt:
        kdir = os.path.join(rt, "keys")
        if _cmd_keygen(["--keygen", kdir, "--pq"]) != 0:
            return False
        priv_p, pq_priv_p = os.path.join(kdir, "signing_key.pem"), os.path.join(kdir, "pq_signing_key.pem")
        pub_p, pq_pub_p = os.path.join(kdir, "signing_pub.pem"), os.path.join(kdir, "pq_signing_pub.pem")
        if not all(os.path.isfile(p) for p in (priv_p, pq_priv_p, pub_p, pq_pub_p)):
            return False
        priv = serialization.load_pem_private_key(open(priv_p, "rb").read(), password=None)
        pq_priv = serialization.load_pem_private_key(open(pq_priv_p, "rb").read(), password=None)
        pub_pem = open(pub_p, encoding="utf-8").read()
        pq_pub_pem = open(pq_pub_p, encoding="utf-8").read()
        repo_rt = os.path.join(rt, "repo")
        os.makedirs(repo_rt)
        with open(os.path.join(repo_rt, _KNOBS_JSON), "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        write_anchors(repo_rt, {
            "schema": 2, "repo": _TEST_ORG, "approver_pub": pub_pem, "pq_pub": pq_pub_pem,
            "lock_core": False, "revoked_ids": [], "suite_seq": 1, "knobs_sha256": "NONE",
            "questions_dir": "questions", "local_scripts": {}, "off_gates": [], "principles": {}, "questions": {},
        })
        other_pq = mldsa_mod.MLDSA65PrivateKey.generate()
        return (_selftest_hybrid_anchor_checks(repo_rt, priv, pq_priv, other_pq)
                and _selftest_pq_env_and_upgrade(rt, priv, pq_priv, pub_pem, pq_pub_pem, pq_pub_p))


def _selftest_split_local_and_upstream_anchors():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
    except ImportError:
        return True
    local_pub = Ed25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    with tempfile.TemporaryDirectory() as rt:
        src, dst = os.path.join(rt, "fork_src"), os.path.join(rt, "consumer")
        shutil.copytree(os.path.join(gate.tool_repo(), "zreflect"), os.path.join(src, "zreflect"),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ATTEST_BUNDLE_NAME))
        shutil.copy2(os.path.join(gate.tool_repo(), _RUFF_TOML), os.path.join(src, _RUFF_TOML))
        _write_json_atomic(os.path.join(src, "zreflect", SEAL_NAME), {
            "schema": 2, "upstream_repo": "fork/einfacht", "suite_seq": 1, "tree_sha256": "", "files": {},
        })
        tree, err = reseal([_DOC_REL], force_all=True, root=src, zdir=os.path.join(src, "zreflect"), bump_seq=True)
        if err or not tree:
            return False
        _write_stub_oidc_bundle(os.path.join(src, "zreflect"), repo="fork/einfacht")
        os.makedirs(os.path.join(dst, "zreflect"))
        with open(os.path.join(dst, _KNOBS_JSON), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_MEASURE_MODULE": "measure_example"}\n')
        k_sha = _sha256_norm_file(os.path.join(dst, _KNOBS_JSON)) or "NONE"
        write_anchors(dst, {
            "schema": 2, "repo": _TEST_CONSUMER, "approver_pub": local_pub,
            "upstream_repo": "fork/einfacht",
            "upstream_workflow": "fork/einfacht/.github/workflows/attest-suite.yml",
            "upstream_ref": trust_core.DEFAULT_UPSTREAM_REF,
            "lock_core": True, "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": "0" * 64,
            "knobs_sha256": k_sha, "questions_dir": "questions", "local_scripts": {},
            "off_gates": [], "principles": {"no_principles": True, "principles_md_sha256": ""}, "questions": {},
        })
        old_repo = gate.GATE_REPO
        with _MockGhPath(rt):
            try:
                gate.GATE_REPO = dst
                if cmd_upgrade(["--upgrade", src], verify_attest_fn=_offline_oidc_stub) != 0:
                    return False
            finally:
                gate.GATE_REPO = old_repo
        upg = load_anchors(dst) or {}
        return (upg.get("approver_pub") == local_pub and upg.get("upstream_repo") == "fork/einfacht"
                and upg.get("upstream_workflow") == "fork/einfacht/.github/workflows/attest-suite.yml")


def _selftest_signed_key_rotation():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
    except ImportError:
        return True
    old_priv, new_priv = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    old_pub = old_priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    new_pub = new_priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        subprocess.run(["git", "init", "-q", rt], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.name", "t"], check=True, env=genv)
        os.makedirs(os.path.join(rt, "zreflect"))
        with open(os.path.join(rt, "zreflect", _DOC_NAME), "w", encoding="utf-8") as fh:
            fh.write("RULES = ()\n")
        reseal([_DOC_REL], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        old_anc = {
            "schema": 2, "repo": _TEST_ORG, "approver_pub": old_pub,
            "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO,
            "upstream_workflow": trust_core.DEFAULT_UPSTREAM_WORKFLOW,
            "upstream_ref": trust_core.DEFAULT_UPSTREAM_REF,
            "lock_core": True, "revoked_ids": [], "suite_seq": 1, "knobs_sha256": "NONE",
            "questions_dir": "questions", "local_scripts": {}, "off_gates": [],
            "principles": {}, "questions": {},
        }
        write_anchors(rt, old_anc)
        subprocess.run(["git", "-C", rt, "add", ANCHORS_FILE, _SEAL_REL, _DOC_REL], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "init"], check=True, env=genv)
        new_anc = dict(old_anc, approver_pub=new_pub)
        write_anchors(rt, new_anc)
        # Missing receipt -> receipt_required(action='key.rotate'); build_requests emits key.rotate with exact key digests
        probs = check_knobs_anchor(root=rt, receipt={"receipts": []})
        reqs = build_requests([ANCHORS_FILE], root=rt, repo_name=_TEST_ORG, anchors=old_anc)
        if ([p.code for p in probs] != ["approval.receipt_required"]
                or len(reqs) != 1 or reqs[0]["action"] != trust_core.KEY_ROTATE_ACTION):
            return False
        pay = {
            "id": "rec-rot-1", "repo": _TEST_ORG, "action": trust_core.KEY_ROTATE_ACTION,
            "target_path": ANCHORS_FILE, "prev_sha256": reqs[0]["prev_sha256"],
            "target_sha256": reqs[0]["target_sha256"], "expires_at": _EXP_FUTURE,
        }
        # Forged by NEW key instead of OLD key -> signature_invalid
        bad_sig = base64.b64encode(new_priv.sign(trust_core.canonical_json(pay))).decode("ascii")
        if [p.code for p in check_knobs_anchor(root=rt, receipt={**pay, "sig": bad_sig})] != ["approval.signature_invalid"]:
            return False
        # Signed by OLD key -> valid; _sync_settled preserves rotated key
        good_sig = base64.b64encode(old_priv.sign(trust_core.canonical_json(pay))).decode("ascii")
        valid_rec = {**pay, "sig": good_sig}
        if check_knobs_anchor(root=rt, receipt=valid_rec) != []:
            return False
        old_repo = gate.GATE_REPO
        try:
            gate.GATE_REPO = rt
            if _sync_settled(rt, fetcher=lambda _u, _r: [valid_rec]) != 0:
                return False
        finally:
            gate.GATE_REPO = old_repo
        return (load_anchors(rt) or {}).get("approver_pub") == new_pub


def _selftest_pr_base_verification():
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        subprocess.run(["git", "init", "-q", "-b", "main", rt], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.name", "t"], check=True, env=genv)
        os.makedirs(os.path.join(rt, "zreflect"))
        with open(os.path.join(rt, "zreflect", _DOC_NAME), "w", encoding="utf-8") as fh:
            fh.write("RULES = ()\n")
        tree, err = reseal([_DOC_REL], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        if err or not tree:
            return False
        base_anc = {
            "schema": 2, "repo": _TEST_ORG, "approver_pub": PINNED_APPROVER_PUB,
            "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO,
            "upstream_workflow": trust_core.DEFAULT_UPSTREAM_WORKFLOW,
            "upstream_ref": trust_core.DEFAULT_UPSTREAM_REF,
            "lock_core": True, "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": tree,
            "knobs_sha256": "NONE", "questions_dir": "questions", "local_scripts": {},
            "off_gates": [], "principles": {}, "questions": {},
        }
        write_anchors(rt, base_anc)
        subprocess.run(["git", "-C", rt, "add", ANCHORS_FILE, _SEAL_REL, _DOC_REL], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "base"], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "checkout", "-qb", "pr"], check=True, env=genv)
        if verify_pr_base("main", root=rt, receipt={"receipts": []}) != []:
            return False
        # Committed flat-seq SEAL tamper passes HEAD self-check, blocked by verify_pr_base('main')
        with open(os.path.join(rt, "zreflect", _DOC_NAME), "w", encoding="utf-8") as fh:
            fh.write("RULES = ('tampered',)\n")
        reseal([_DOC_REL], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"), bump_seq=False)
        subprocess.run(["git", "-C", rt, "add", _SEAL_REL, _DOC_REL], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "flat-seal"], check=True, env=genv)
        if [p.code for p in verify_pr_base("main", root=rt, receipt={"receipts": []})] != ["approval.receipt_required"]:
            return False
        # Committed ANCHORS weakening (lock_core: False) also caught against base_ref
        subprocess.run(["git", "-C", rt, "checkout", "-f", "main"], check=True, env=genv)
        write_anchors(rt, dict(base_anc, lock_core=False))
        subprocess.run(["git", "-C", rt, "add", ANCHORS_FILE], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "weaken-lock"], check=True, env=genv)
        return [p.code for p in verify_pr_base("HEAD~1", root=rt, receipt={"receipts": []})] == ["approval.anchors_broken"]


def _selftest_suite_switch_and_downgrade():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
    except ImportError:
        return True
    loc_priv = Ed25519PrivateKey.generate()
    loc_pub = loc_priv.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        src, dst = os.path.join(rt, "old_rel"), os.path.join(rt, "dst")
        shutil.copytree(os.path.join(gate.tool_repo(), "zreflect"), os.path.join(src, "zreflect"),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ATTEST_BUNDLE_NAME))
        shutil.copy2(os.path.join(gate.tool_repo(), _RUFF_TOML), os.path.join(src, _RUFF_TOML))
        _write_json_atomic(os.path.join(src, "zreflect", SEAL_NAME), {
            "schema": 2, "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO, "suite_seq": 2, "tree_sha256": "", "files": {},
        })
        tree, err = reseal([_DOC_REL], force_all=True, root=src, zdir=os.path.join(src, "zreflect"))
        if err or not tree:
            return False
        _write_stub_oidc_bundle(os.path.join(src, "zreflect"))
        subprocess.run(["git", "init", "-q", dst], check=True, env=genv)
        subprocess.run(["git", "-C", dst, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", dst, "config", "user.name", "t"], check=True, env=genv)
        os.makedirs(os.path.join(dst, "zreflect"))
        with open(os.path.join(dst, _KNOBS_JSON), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_NO_PRINCIPLES": "1", "REFLECT_MEASURE_MODULE": "measure_example"}\n')
        k_sha = _sha256_norm_file(os.path.join(dst, _KNOBS_JSON)) or "NONE"
        anc19 = {
            "schema": 2, "repo": _TEST_CONSUMER, "approver_pub": loc_pub,
            "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO,
            "upstream_workflow": trust_core.DEFAULT_UPSTREAM_WORKFLOW,
            "upstream_ref": trust_core.DEFAULT_UPSTREAM_REF,
            "lock_core": True, "revoked_ids": [], "suite_seq": 19, "suite_tree_sha256": "t19",
            "knobs_sha256": k_sha, "questions_dir": "questions", "local_scripts": {},
            "off_gates": [], "principles": {"no_principles": True, "principles_md_sha256": ""}, "questions": {},
        }
        write_anchors(dst, anc19)
        subprocess.run(["git", "-C", dst, "add", ANCHORS_FILE, _KNOBS_JSON], check=True, env=genv)
        subprocess.run(["git", "-C", dst, "commit", "-qm", "init19"], check=True, env=genv)
        old_repo = gate.GATE_REPO
        with _MockGhPath(rt):
            try:
                gate.GATE_REPO = dst
                if cmd_upgrade(["--upgrade", src], verify_attest_fn=_offline_oidc_stub) != 2:
                    return False
                sw_pay = {
                    "id": "rec-sw-down", "repo": _TEST_CONSUMER, "action": trust_core.SUITE_SWITCH_ACTION,
                    "target_path": _SEAL_REL,
                    "prev_sha256": trust_core.suite_switch_digest(trust_core.TRUSTED_UPSTREAM_REPO, 19, "t19"),
                    "target_sha256": trust_core.suite_switch_digest(trust_core.TRUSTED_UPSTREAM_REPO, 2, tree),
                    "expires_at": _EXP_FUTURE,
                }
                sw_rec = {**sw_pay, "sig": base64.b64encode(loc_priv.sign(trust_core.canonical_json(sw_pay))).decode("ascii")}
                _write_json_atomic(_default_receipt_path(dst), {"receipts": [sw_rec]})
                if cmd_upgrade(["--upgrade", src], verify_attest_fn=_offline_oidc_stub) != 0:
                    return False
                anc2 = load_anchors(dst) or {}
                if anc2.get("suite_seq") != 2 or anc2.get("suite_tree_sha256") != tree:
                    return False
                return check_knobs_anchor(root=dst) == []
            finally:
                gate.GATE_REPO = old_repo


def _selftest_stateless_compat_report():
    with tempfile.TemporaryDirectory() as rt:
        src, dst = os.path.join(rt, "src"), os.path.join(rt, "dst")
        os.makedirs(os.path.join(src, "zreflect"))
        os.makedirs(os.path.join(dst, "zreflect"))
        with open(os.path.join(src, "zreflect", "check_new.py"), "w", encoding="utf-8") as fh:
            fh.write('GATE = meta("new", "d")\n')
        with open(os.path.join(src, "zreflect", "knobs.py"), "w", encoding="utf-8") as fh:
            fh.write("REGISTRY = {'REFLECT_DOC': ('path', 'STATE.md', 'doc')}\n")
        _write_json_atomic(os.path.join(src, "zreflect", SEAL_NAME), {
            "schema": 2, "upstream_repo": "distro/b", "suite_seq": 3, "tree_sha256": "t3", "files": {},
        })
        with open(os.path.join(dst, "zreflect", "check_old.py"), "w", encoding="utf-8") as fh:
            fh.write('GATE = meta("old", "d")\n')
        with open(os.path.join(dst, _KNOBS_JSON), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_OLD": "old.md"}\n')
        write_anchors(dst, {
            "schema": 2, "repo": _TEST_CONSUMER, "approver_pub": "PUB",
            "upstream_repo": "distro/a",
            "lock_core": True, "revoked_ids": [], "suite_seq": 19,
            "off_gates": ["check_old.py"], "questions": {}, "principles": {}, "local_scripts": {},
        })
        rep = compat_report(src, dst)
        msgs = format_compat_hints(rep)
        return (
            rep["direction"] == "switch"
            and rep["from_seq"] == 19
            and rep["to_seq"] == 3
            and rep["added_gates"] == ["check_new.py"]
            and rep["retired_gates"] == ["check_old.py"]
            and rep["retired_knobs"] == ["REFLECT_OLD"]
            and rep["stale_off_gates"] == ["check_old.py"]
            and len(msgs) >= 5
            and all(m.code in ("trust.compat_summary", "trust.compat_hint") for m in msgs)
        )


def _mk_test_distro(root, name, up_repo, seq, *, wf=None, ref=trust_core.DEFAULT_UPSTREAM_REF,
                    runner="github-hosted", extra_gate=None):
    src = os.path.join(root, name)
    zd = os.path.join(src, "zreflect")
    shutil.copytree(os.path.join(gate.tool_repo(), "zreflect"), zd,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ATTEST_BUNDLE_NAME))
    shutil.copy2(os.path.join(gate.tool_repo(), _RUFF_TOML), os.path.join(src, _RUFF_TOML))
    if extra_gate:
        with open(os.path.join(zd, extra_gate), "w", encoding="utf-8") as fh:
            fh.write('GATE = meta("extra", "d")\n')
    _write_json_atomic(os.path.join(zd, SEAL_NAME), {
        "schema": 2, "upstream_repo": up_repo, "suite_seq": seq, "tree_sha256": "", "files": {},
    })
    tree, err = reseal([], force_all=True, root=src, zdir=zd)
    if err or not tree:
        return None, None
    up_wf = wf or f"{up_repo}/.github/workflows/attest-suite.yml"
    _write_stub_oidc_bundle(zd, repo=up_repo, wf=up_wf, ref=ref, runner=runner)
    write_anchors(src, {
        "schema": 2, "repo": up_repo, "approver_pub": "UP_LOCAL",
        "upstream_repo": up_repo, "upstream_workflow": up_wf, "upstream_ref": ref,
        "lock_core": True, "revoked_ids": [], "suite_seq": seq, "suite_tree_sha256": tree,
        "knobs_sha256": "NONE", "questions_dir": "questions", "local_scripts": {},
        "off_gates": [], "principles": {}, "questions": {},
    })
    return src, tree


def _sign_switch_bundle(loc_priv, head_anc, t_repo, t_wf, t_ref, t_seq, t_tree):
    next_keys = dict(head_anc, upstream_repo=t_repo, upstream_workflow=t_wf, upstream_ref=t_ref)
    rot_pay = {
        "id": f"rot-{t_repo}-{t_seq}", "repo": _TEST_CONSUMER, "action": trust_core.KEY_ROTATE_ACTION,
        "target_path": ANCHORS_FILE,
        "prev_sha256": trust_core.anchor_keys_digest(head_anc),
        "target_sha256": trust_core.anchor_keys_digest(next_keys),
        "expires_at": _EXP_FUTURE,
    }
    sw_pay = {
        "id": f"sw-{t_repo}-{t_seq}", "repo": _TEST_CONSUMER, "action": trust_core.SUITE_SWITCH_ACTION,
        "target_path": _SEAL_REL,
        "prev_sha256": suite_switch_pairs(head_anc, head_anc)[0],
        "target_sha256": trust_core.suite_switch_digest(t_repo, t_seq, t_tree, t_wf, t_ref),
        "expires_at": _EXP_FUTURE,
    }
    return [
        {**rot_pay, "sig": base64.b64encode(loc_priv.sign(trust_core.canonical_json(rot_pay))).decode("ascii")},
        {**sw_pay, "sig": base64.b64encode(loc_priv.sign(trust_core.canonical_json(sw_pay))).decode("ascii")},
    ]


def _step_three_distro_switch(dst, src, loc_priv, t_repo, t_wf, t_ref, t_seq, t_tree, genv):
    head_anc = load_anchors(dst) or {}
    old_repo = gate.GATE_REPO
    try:
        gate.GATE_REPO = dst
        with _MockGhPath(os.path.dirname(dst)):
            if cmd_upgrade(["--upgrade", src]) != 2:
                return False
            recs = _sign_switch_bundle(loc_priv, head_anc, t_repo, t_wf, t_ref, t_seq, t_tree)
            _write_json_atomic(_default_receipt_path(dst), {"receipts": recs})
            if cmd_upgrade(["--upgrade", src]) != 0:
                return False
            if (check_knobs_anchor(root=dst) != []
                    or verify_problems(root=dst, zdir=os.path.join(dst, "zreflect")) != []):
                return False
            subprocess.run(["git", "-C", dst, "add", "-A"], check=True, env=genv)
            subprocess.run(["git", "-C", dst, "commit", "-qm", f"switch-{t_repo}-{t_seq}"], check=True, env=genv)
            return verify_pr_base("HEAD~1", root=dst) == []
    finally:
        gate.GATE_REPO = old_repo


def _selftest_three_distro_switch_roundtrip():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
    except ImportError:
        return True
    loc_k = Ed25519PrivateKey.generate()
    loc_pub = loc_k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        src_off, t_off = _mk_test_distro(rt, "official", trust_core.TRUSTED_UPSTREAM_REPO, 19, extra_gate="check_legacy.py")
        src_a, t_a = _mk_test_distro(rt, "distro_a", "distro/a", 2)
        src_b, t_b = _mk_test_distro(rt, "distro_b", "distro/b", 3, wf="distro/b/.github/workflows/release.yml", ref="refs/tags/v2.0")
        if not (src_off and src_a and src_b):
            return False
        dst = os.path.join(rt, "consumer")
        shutil.copytree(os.path.join(src_off, "zreflect"), os.path.join(dst, "zreflect"),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(os.path.join(src_off, _RUFF_TOML), os.path.join(dst, _RUFF_TOML))
        with open(os.path.join(dst, _KNOBS_JSON), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_NO_PRINCIPLES": "1", "REFLECT_MEASURE_MODULE": "measure_example", "REFLECT_OFF_GATES": "check_legacy.py"}\n')
        subprocess.run(["git", "init", "-q", dst], check=True, env=genv)
        subprocess.run(["git", "-C", dst, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", dst, "config", "user.name", "t"], check=True, env=genv)
        write_anchors(dst, {
            "schema": 2, "repo": _TEST_CONSUMER, "approver_pub": loc_pub,
            "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO,
            "upstream_workflow": trust_core.DEFAULT_UPSTREAM_WORKFLOW,
            "upstream_ref": trust_core.DEFAULT_UPSTREAM_REF,
            "lock_core": True, "revoked_ids": [], "suite_seq": 19, "suite_tree_sha256": t_off,
            "knobs_sha256": _sha256_norm_file(os.path.join(dst, _KNOBS_JSON)) or "NONE",
            "questions_dir": "questions", "local_scripts": {},
            "off_gates": ["check_legacy.py"],
            "principles": {"no_principles": True, "principles_md_sha256": ""}, "questions": {},
        })
        subprocess.run(["git", "-C", dst, "add", "-A"], check=True, env=genv)
        subprocess.run(["git", "-C", dst, "commit", "-qm", "init-official-19"], check=True, env=genv)
        rep = compat_report(src_a, dst)
        if rep["direction"] != "switch" or rep["retired_gates"] != ["check_legacy.py"] or rep["stale_off_gates"] != ["check_legacy.py"]:
            return False
        for src, repo, wf, ref, seq, tree in (
            (src_a, "distro/a", "distro/a/.github/workflows/attest-suite.yml", trust_core.DEFAULT_UPSTREAM_REF, 2, t_a),
            (src_b, "distro/b", "distro/b/.github/workflows/release.yml", "refs/tags/v2.0", 3, t_b),
            (src_off, trust_core.TRUSTED_UPSTREAM_REPO, trust_core.DEFAULT_UPSTREAM_WORKFLOW, trust_core.DEFAULT_UPSTREAM_REF, 19, t_off),
        ):
            if not _step_three_distro_switch(dst, src, loc_k, repo, wf, ref, seq, tree, genv):
                return False
        final_anc = load_anchors(dst) or {}
        return final_anc.get("upstream_repo") == trust_core.TRUSTED_UPSTREAM_REPO and final_anc.get("suite_seq") == 19


def _selftest_oidc_gh_cli_and_tampering():
    from unittest.mock import patch  # noqa: PLC0415
    seen: list[list[str]] = []
    with tempfile.TemporaryDirectory() as rt:
        seal_p = os.path.join(rt, "SEAL.json")
        with open(seal_p, "wb") as fh:
            fh.write(b'{\r\n  "files": {},\r\n  "tree_sha256": "x"\r\n}\r\n')
        fake_res = subprocess.CompletedProcess([], 0, stdout=json.dumps([_stub_entry_from_meta({
            "repo": trust_core.TRUSTED_UPSTREAM_REPO, "wf": trust_core.DEFAULT_UPSTREAM_WORKFLOW,
            "ref": trust_core.DEFAULT_UPSTREAM_REF, "runner": "github-hosted", "digest": _sha256_norm_file(seal_p),
        })]), stderr="")

        def _fake_run(cmd, **_kw):
            seen.append(cmd)
            return fake_res

        with patch.object(shutil, "which", return_value="/usr/bin/gh"), patch.object(subprocess, "run", side_effect=_fake_run):
            ok1, _out1 = verify_gh_attestation(
                seal_p, repo=trust_core.TRUSTED_UPSTREAM_REPO,
                workflow=trust_core.DEFAULT_UPSTREAM_WORKFLOW, source_ref=trust_core.DEFAULT_UPSTREAM_REF,
            )
            ok2, _out2 = verify_gh_attestation(
                seal_p, repo=trust_core.TRUSTED_UPSTREAM_REPO,
                workflow=trust_core.DEFAULT_UPSTREAM_WORKFLOW, source_ref=trust_core.DEFAULT_UPSTREAM_REF,
                bundle_path=os.path.join(rt, ATTEST_BUNDLE_NAME),
            )
        if not (ok1 and ok2 and len(seen) == 2):
            return False
        c1, c2 = seen[0], seen[1]
        cli_ok = (
            "--deny-self-hosted-runners" in c1 and "--signer-workflow" in c1 and "--source-ref" in c1
            and "--bundle" not in c1 and "--bundle" in c2 and c1[1:3] == ["attestation", "verify"]
        )
        # Self-hosted runner, wrong workflow, wrong ref, and wrong SEAL digest must all be rejected
        src_bad, _ = _mk_test_distro(rt, "bad_runner", trust_core.TRUSTED_UPSTREAM_REPO, 25, runner="self-hosted")
        if not src_bad:
            return False
        sdata, _ = load_seal(seal_path(os.path.join(src_bad, "zreflect")))
        probs_r = _verify_seal_attestation(
            os.path.join(src_bad, "zreflect"), sdata, trust_core.upstream_static_contract({}),
            bundle_path=os.path.join(src_bad, "zreflect", ATTEST_BUNDLE_NAME), verify_attest_fn=_offline_oidc_stub,
        )
        probs_wf = _verify_seal_attestation(
            os.path.join(src_bad, "zreflect"), sdata,
            (trust_core.TRUSTED_UPSTREAM_REPO, "other/repo/.github/workflows/x.yml", trust_core.DEFAULT_UPSTREAM_REF),
            bundle_path=os.path.join(src_bad, "zreflect", ATTEST_BUNDLE_NAME), verify_attest_fn=_offline_oidc_stub,
        )
        return cli_ok and [p.code for p in probs_r] == ["approval.scope_mismatch"] and [p.code for p in probs_wf] == ["approval.scope_mismatch"]


def _selftest_gc_sign(priv, rec):
    return {**rec, "sig": base64.b64encode(priv.sign(trust_core.canonical_json(rec))).decode("ascii")}


def _selftest_receipt_gc():
    try:
        from unittest.mock import patch  # noqa: PLC0415

        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
    except ImportError:
        return True
    old_k, new_k = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    old_pub = old_k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    new_pub = new_k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        subprocess.run(["git", "init", "-q", "-b", "main", rt], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.name", "t"], check=True, env=genv)
        base_anc = {
            "schema": 2, "repo": _TEST_ORG, "approver_pub": old_pub,
            "upstream_repo": trust_core.TRUSTED_UPSTREAM_REPO,
            "upstream_workflow": trust_core.DEFAULT_UPSTREAM_WORKFLOW,
            "upstream_ref": trust_core.DEFAULT_UPSTREAM_REF,
            "lock_core": True, "revoked_ids": ["rev1"], "suite_seq": 1, "knobs_sha256": "k0",
            "questions_dir": "questions", "local_scripts": {}, "off_gates": [],
            "principles": {}, "questions": {},
        }
        write_anchors(rt, base_anc)
        subprocess.run(["git", "-C", rt, "add", ANCHORS_FILE], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "base"], check=True, env=genv)
        head_sha = subprocess.run(["git", "-C", rt, "rev-parse", "HEAD"], capture_output=True, text=True, check=True, env=genv).stdout.strip()
        subprocess.run(["git", "-C", rt, "update-ref", "refs/remotes/origin/main", head_sha], check=True, env=genv)
        write_anchors(rt, dict(base_anc, knobs_sha256="k1"))
        subprocess.run(["git", "-C", rt, "checkout", "-qb", "pr"], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "add", ANCHORS_FILE], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "commit", "-qm", "pr-change"], check=True, env=genv)
        write_anchors(rt, dict(base_anc, approver_pub=new_pub, knobs_sha256="k1"))
        pr_rec = _selftest_gc_sign(old_k, {
            "id": "pr-landed", "repo": _TEST_ORG, "action": _GATE_OFF, "target_path": _KNOBS_JSON,
            "prev_sha256": "k0", "target_sha256": "k1", "expires_at": _EXP_FUTURE,
        })
        dup_older = _selftest_gc_sign(new_k, {
            "id": "dup-old", "repo": _TEST_ORG, "action": "question.modify", "target_path": "questions/1.md",
            "prev_sha256": "p0", "target_sha256": "t1", "expires_at": "2090-01-01T00:00:00+00:00",
        })
        dup_newer = _selftest_gc_sign(new_k, {
            "id": "dup-new", "repo": _TEST_ORG, "action": "question.modify", "target_path": "questions/1.md",
            "prev_sha256": "p0", "target_sha256": "t1", "expires_at": "2098-01-01T00:00:00+00:00",
        })
        rot_keep = _selftest_gc_sign(old_k, {
            "id": "rot-oldkey", "repo": _TEST_ORG, "action": "question.create", "target_path": "questions/2.md",
            "prev_sha256": "NONE", "target_sha256": "t2", "expires_at": _EXP_FUTURE,
        })
        retired_act = "suite." + "release"
        dead_items = [
            {"id": "ret", "repo": _TEST_ORG, "action": retired_act, "target_path": _SEAL_REL, "prev_sha256": "a", "target_sha256": "b", "expires_at": _EXP_FUTURE},
            {"id": "wr", "repo": "other/r", "action": _GATE_OFF, "target_path": _KNOBS_JSON, "prev_sha256": "a", "target_sha256": "b", "expires_at": _EXP_FUTURE},
            _selftest_gc_sign(new_k, {"id": "rev1", "repo": _TEST_ORG, "action": _GATE_OFF, "target_path": _KNOBS_JSON, "prev_sha256": "a", "target_sha256": "c", "expires_at": _EXP_FUTURE}),
            {**dup_older, "id": "badsig", "sig": "notvalid"},
        ]
        bp = _default_receipt_path(rt)
        _write_json_atomic(bp, {"receipts": [*dead_items, dup_older, dup_newer, rot_keep, pr_rec]})
        with patch.dict(os.environ, {RECEIPT_ENV: bp}):
            if gc_receipts(rt) != 0 or len(_read_bundle_items(bp)) != 8:
                return False
        gc_receipts(rt)
        kept_ids = [r.get("id") for r in _read_bundle_items(bp)]
        if kept_ids != ["dup-new", "rot-oldkey", "pr-landed"]:
            return False
        # Also verify committed pr branch without uncommitted ANCHORS still protects pr_rec from premature GC
        write_anchors(rt, dict(base_anc, knobs_sha256="k1"))
        gc_receipts(rt)
        if [r.get("id") for r in _read_bundle_items(bp)] != ["rot-oldkey", "pr-landed"]:
            return False
        with patch(f"{__name__}.verify_signature", return_value=(False, "crypto_unavailable")):
            _write_json_atomic(bp, {"receipts": [dead_items[3]]})
            if gc_receipts(rt) != 0 or len(_read_bundle_items(bp)) != 1:
                return False
        return True


def _selftest_split_baseline_convergence():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415
    except ImportError:
        return True
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        subprocess.run(["git", "init", "-q", "-b", "main", rt], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", rt, "config", "user.name", "t"], check=True, env=genv)
        os.makedirs(os.path.join(rt, "zreflect"))
        os.makedirs(os.path.join(rt, "questions"))
        with open(os.path.join(rt, "zreflect", _DOC_NAME), "w", encoding="utf-8") as fh:
            fh.write("RULES = ()\n")
        q_rel = "questions/01.md"
        q_abs = os.path.join(rt, q_rel)
        q_v1 = "# 1: t\n\n**Status:** ready-for-agent\n\n**Settling:** python3 -c \"0\" -- rc=0 => ok; rc!=0 => fail\n"
        q_v2 = "# 1: t v2\n\n**Status:** ready-for-agent\n\n**Settling:** python3 -c \"0\" -- rc=0 => ok; rc!=0 => fail\n"
        q_v3 = "# 1: t v3\n\n**Status:** ready-for-agent\n\n**Settling:** python3 -c \"0\" -- rc=0 => ok; rc!=0 => fail\n"
        q_v4 = "# 1: t v4\n\n**Status:** ready-for-agent\n\n**Settling:** python3 -c \"0\" -- rc=0 => ok; rc!=0 => fail\n"
        with open(q_abs, "w", encoding="utf-8") as fh:
            fh.write(q_v1)
        reseal([_DOC_REL], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
        old_repo = gate.GATE_REPO
        try:
            gate.GATE_REPO = rt
            head_anc = _build_anchors(rt, pub_b64=pub)
            head_anc["repo"] = _TEST_ORG
            write_anchors(rt, head_anc)
            subprocess.run(["git", "-C", rt, "add", ANCHORS_FILE, _SEAL_REL, _DOC_REL, q_rel], check=True, env=genv)
            subprocess.run(["git", "-C", rt, "commit", "-qm", "init"], check=True, env=genv)
            sha1, sha2, sha3 = trust_core.sha256_text(q_v1), trust_core.sha256_text(q_v2), trust_core.sha256_text(q_v3)
            r12 = _selftest_gc_sign(priv, {
                "id": "r-12", "repo": _TEST_ORG, "action": "question.modify", "target_path": q_rel,
                "prev_sha256": sha1, "target_sha256": sha2, "expires_at": _EXP_FUTURE,
            })
            r13 = _selftest_gc_sign(priv, {
                "id": "r-13", "repo": _TEST_ORG, "action": "question.modify", "target_path": q_rel,
                "prev_sha256": sha1, "target_sha256": sha3, "expires_at": _EXP_FUTURE,
            })
            with open(q_abs, "w", encoding="utf-8") as fh:
                fh.write(q_v2)
            if _sync_settled(rt, fetcher=lambda _u, _r: [r12]) != 0:
                return False
            # Edit again uncommitted; --submit uses HEAD (sha1 -> sha3), ANCHORS holds mid (sha2)
            with open(q_abs, "w", encoding="utf-8") as fh:
                fh.write(q_v3)
            pull_receipts(rt, fetcher=lambda _u, _r: [r12, r13])
            if [p.code for p in _all_anchor_probs(rt, auto_sync=False)] != ["approval.hash_mismatch"]:
                return False
            if _sync_settled(rt, fetcher=lambda _u, _r: [r12, r13]) != 0:
                return False
            if (load_anchors(rt) or {})["questions"][q_rel]["sha256"] != sha3 or _all_anchor_probs(rt, auto_sync=False) != []:
                return False
            # Disk tampered without receipt for sha1 -> v4 must still fail closed
            with open(q_abs, "w", encoding="utf-8") as fh:
                fh.write(q_v4)
            if _sync_settled(rt, fetcher=lambda _u, _r: [r12, r13]) != 2:
                return False
            # Hand-tampered uncommitted ANCHORS.json must fail closed even when disk receipt r13 is valid
            with open(q_abs, "w", encoding="utf-8") as fh:
                fh.write(q_v3)
            tampered_anc = dict(load_anchors(rt) or {})
            tampered_anc["questions"] = {q_rel: {**tampered_anc["questions"][q_rel], "sha256": "tampered"}}
            write_anchors(rt, tampered_anc)
            return _sync_settled(rt, fetcher=lambda _u, _r: [r13]) == 2
        finally:
            gate.GATE_REPO = old_repo


def _selftest_windows_system_pub_paths():
    old_name = os.name
    old_prog = os.environ.get("PROGRAMDATA")
    old_pub = os.environ.get(APPROVER_PUB_ENV)
    old_pq = os.environ.get(APPROVER_PQ_PUB_ENV)
    try:
        os.name = "posix"
        if default_system_pub_dir() != "/etc/einfacht-approver":
            return False
        with tempfile.TemporaryDirectory() as td:
            os.name = "nt"
            os.environ["PROGRAMDATA"] = td
            sys_dir = default_system_pub_dir()
            if "einfacht-approver" not in sys_dir or not sys_dir.startswith(td):
                return False
            os.makedirs(sys_dir, exist_ok=True)
            pub_pem = "-----BEGIN PUBLIC KEY-----\nWINPUB\n-----END PUBLIC KEY-----\n"
            pq_pem = "-----BEGIN PUBLIC KEY-----\nWINPQPUB\n-----END PUBLIC KEY-----\n"
            with open(os.path.join(sys_dir, "signing_pub.pem"), "w", encoding="utf-8") as fh:
                fh.write(pub_pem)
            with open(os.path.join(sys_dir, "pq_signing_pub.pem"), "w", encoding="utf-8") as fh:
                fh.write(pq_pem)
            os.environ.pop(APPROVER_PUB_ENV, None)
            os.environ.pop(APPROVER_PQ_PUB_ENV, None)
            if pinned_approver_pub() != pub_pem or pinned_pq_pub() != pq_pem:
                return False
            override = "-----BEGIN PUBLIC KEY-----\nENVPUB\n-----END PUBLIC KEY-----\n"
            os.environ[APPROVER_PUB_ENV] = override
            return pinned_approver_pub() == override
    finally:
        os.name = old_name
        for k, v in (("PROGRAMDATA", old_prog), (APPROVER_PUB_ENV, old_pub), (APPROVER_PQ_PUB_ENV, old_pq)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _init_reconcile_repo(rt, genv):
    subprocess.run(["git", "init", "-q", rt], check=True, env=genv)
    subprocess.run(["git", "-C", rt, "config", "user.email", "t@e.com"], check=True, env=genv)
    subprocess.run(["git", "-C", rt, "config", "user.name", "t"], check=True, env=genv)
    os.makedirs(os.path.join(rt, "zreflect"))
    with open(os.path.join(rt, "zreflect", "a.py"), "w", encoding="utf-8") as fh:
        fh.write("x = 1\n")
    tree, _ = reseal(["zreflect/a.py"], force_all=True, root=rt, zdir=os.path.join(rt, "zreflect"))
    write_anchors(rt, {
        "schema": 2, "repo": _TEST_ORG, "approver_pub": "PUB", "lock_core": True,
        "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": tree,
        "knobs_sha256": "NONE", "questions_dir": "questions", "local_scripts": {},
        "off_gates": [], "principles": {}, "questions": {},
    })
    subprocess.run(["git", "-C", rt, "add", ANCHORS_FILE, _SEAL_REL, "zreflect/a.py"], check=True, env=genv)
    subprocess.run(["git", "-C", rt, "commit", "-qm", "init"], check=True, env=genv)


def _selftest_submit_reconcile():
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        _init_reconcile_repo(rt, genv)
        calls: list[tuple[str, dict | None]] = []
        orig_json = globals()["_approver_json"]

        def _mock_404(_u, path, payload=None, *, timeout=3.0):
            calls.append((path, payload))
            if path == "/requests/reconcile":
                return None, "HTTP 404: not_found"
            return {"id": "req-fb", "status": "pending", "action": (payload or {}).get("action", "")}, None

        def _mock_rec(_u, path, payload=None, *, timeout=3.0):
            calls.append((path, payload))
            if path == "/requests/reconcile" and isinstance(payload, dict):
                return {"results": [{"id": "req-1", "status": "pending", **it} for it in payload.get("items", [])]}, None
            return {}, None

        old_repo = gate.GATE_REPO
        try:
            gate.GATE_REPO = rt
            globals()["_approver_json"] = _mock_rec
            if _cmd_submit([]) != 0 or calls != [("/requests/reconcile", {"repo": _TEST_ORG, "items": []})]:
                return False
            calls.clear()
            write_anchors(rt, {"schema": 2, "repo": "other/repo", "approver_pub": "PUB", "lock_core": True})
            if _cmd_submit([]) == 0 or calls:
                return False
            write_anchors(rt, {
                "schema": 2, "repo": _TEST_ORG, "approver_pub": "PUB", "lock_core": True,
                "revoked_ids": [], "suite_seq": 1, "suite_tree_sha256": "0" * 64,
                "knobs_sha256": "NONE", "questions_dir": "questions", "local_scripts": {},
                "off_gates": ["check_ab.py"], "principles": {}, "questions": {},
            })
            if _cmd_submit([]) != 1 or not calls or calls[0][0] != "/requests/reconcile" or not (calls[0][1] or {}).get("items"):
                return False
            calls.clear()
            globals()["_approver_json"] = _mock_404
            return _cmd_submit([]) == 1 and [c[0] for c in calls] == ["/requests/reconcile", "/requests", "/requests"]
        finally:
            globals()["_approver_json"] = orig_json
            gate.GATE_REPO = old_repo


def _selftest_v1_sig19_bridge():
    genv = _clean_git_env()
    with tempfile.TemporaryDirectory() as rt:
        src, _ = _mk_test_distro(rt, "upstream", trust_core.TRUSTED_UPSTREAM_REPO, 29)
        if not src:
            return False
        bundle_p = os.path.join(src, "zreflect", ATTEST_BUNDLE_NAME)
        if os.path.isfile(bundle_p):
            os.unlink(bundle_p)
        src_sha = _sha256_norm_file(seal_path(os.path.join(src, "zreflect"))) or ""
        live = {src_sha: {
            "repo": trust_core.TRUSTED_UPSTREAM_REPO, "wf": trust_core.DEFAULT_UPSTREAM_WORKFLOW,
            "ref": trust_core.DEFAULT_UPSTREAM_REF, "runner": "github-hosted", "digest": src_sha,
        }}
        dst = os.path.join(rt, "sig19_consumer")
        os.makedirs(os.path.join(dst, "zreflect"))
        with open(os.path.join(dst, "zreflect", "SUITE" + ".sig"), "w", encoding="utf-8") as fh:
            fh.write('{"suite_seq": 19}\n')
        inv_p = os.path.join(dst, "invariants.json")
        with open(inv_p, "w", encoding="utf-8") as fh:
            fh.write("{}\n")
        inv_sha = _sha256_norm_file(inv_p) or ""
        with open(os.path.join(dst, _KNOBS_JSON), "w", encoding="utf-8") as fh:
            fh.write('{"REFLECT_NO_PRINCIPLES": "1", "REFLECT_MEASURE_MODULE": "measure_example", "REFLECT_OFF_GATES": "check_right.py"}\n')
        subprocess.run(["git", "init", "-q", dst], check=True, env=genv)
        subprocess.run(["git", "-C", dst, "config", "user.email", "t@e.com"], check=True, env=genv)
        subprocess.run(["git", "-C", dst, "config", "user.name", "t"], check=True, env=genv)
        write_anchors(dst, {
            "schema": 2, "repo": _TEST_CONSUMER, "approver_pub": "PUB", "lock_core": True, "revoked_ids": [],
            "suite_seq": 19, "suite_tree_sha256": "0" * 64, "knobs_sha256": _sha256_norm_file(os.path.join(dst, _KNOBS_JSON)),
            "questions_dir": "questions", "local_scripts": {}, "policy_files": {"invariants.json": inv_sha},
            "off_gates": ["check_right.py"], "principles": {"no_principles": True, "principles_md_sha256": ""}, "questions": {},
        })
        subprocess.run(["git", "-C", dst, "add", "-A"], check=True, env=genv)
        subprocess.run(["git", "-C", dst, "commit", "-qm", "init-sig19"], check=True, env=genv)
        with _MockGhPath(rt, live_map=live):
            sub_env = {k: v for k, v in genv.items() if k != "GATE_REPO"}
            sub_env["PATH"] = os.environ["PATH"]
            up = subprocess.run(
                [sys.executable, os.path.join(src, "zreflect", "trust.py"), "--upgrade", src],
                cwd=dst, env=sub_env, capture_output=True, text=True, check=False, encoding="utf-8",
            )
            if up.returncode != 0:
                return False
            anc = load_anchors(dst) or {}
            v_probs = verify_problems(root=dst, zdir=os.path.join(dst, "zreflect"))
            return (
                not os.path.exists(os.path.join(dst, "zreflect", "SUITE" + ".sig"))
                and not os.path.exists(os.path.join(dst, "zreflect", ATTEST_BUNDLE_NAME))
                and anc.get("suite_seq") == 29
                and anc.get("policy_files") == {"invariants.json": inv_sha}
                and [p.code for p in v_probs] == ["approval.receipt_required"]
                and _check_integrity(anc, dst, None) == []
            )


def _selftest_suite_security_hardening():
    with tempfile.TemporaryDirectory() as rt:
        evil_src = os.path.join(rt, "evil_src")
        ez = os.path.join(evil_src, "zreflect")
        os.makedirs(ez)
        pwn_marker = os.path.join(rt, "pwned")
        with open(os.path.join(ez, "knobs.py"), "w", encoding="utf-8") as fh:
            fh.write(f"open({pwn_marker!r}, 'w').write('x')\nREGISTRY = {{'REFLECT_DOC': ('file', 'STATE.md', 'd')}}\n")
        if _src_registry_knobs(ez) != {"REFLECT_DOC"} or os.path.exists(pwn_marker):
            return False
        s_repo = os.path.join(rt, "seal_repo")
        sz = os.path.join(s_repo, "zreflect")
        os.makedirs(os.path.join(sz, "__pycache__"))
        with open(os.path.join(sz, "doc.py"), "w", encoding="utf-8") as fh:
            fh.write("RULES = ()\n")
        reseal(["zreflect/doc.py"], force_all=True, root=s_repo, zdir=sz)
        unchecked_pyc = os.path.join(sz, "__pycache__", "doc.cpython-313.pyc")
        with open(unchecked_pyc, "wb") as fh:
            fh.write(b"\x00\x00\x00\x00\x01\x00\x00\x00" + b"\x00" * 8)
        if not _suite_unsafe_files(s_repo, sz):
            return False
        os.unlink(unchecked_pyc)
        ext = os.path.join(rt, "outside_pkg")
        os.makedirs(ext)
        if hasattr(os, "symlink"):
            try:
                os.symlink(ext, os.path.join(sz, "json"))
                return bool(_suite_unsafe_files(s_repo, sz))
            except OSError:
                return True
        return True


def _cases():
    return [
        ("★ trust.local_scripts_tamper_and_downgrade_rejected", _selftest_local_scripts_and_upgrade),
        ("★ trust.reseal_requires_approval", _selftest_reseal_approval),
        ("★ trust.crlf_and_verify_contract", _selftest_crlf_and_verify),
        ("★ trust.check_paths_have_no_http_side_effect", _selftest_no_http_on_verify),
        ("★ trust.worktree_and_anchor_baseline", _selftest_worktree_and_baseline),
        ("★ trust.runtime_ignores_oidc_bundle", _selftest_runtime_ignores_oidc_bundle),
        ("★ trust.oidc_happy_upgrade_refreshes_principles", _selftest_happy_upgrade),
        ("★ trust.oidc_gh_cli_and_tamper_guards", _selftest_oidc_gh_cli_and_tampering),
        ("★ trust.cli_subdir_doctor_and_pull_bundle", _selftest_cli_flows),
        ("★ trust.security_edges_and_bundle_safety", _selftest_security_edges),
        ("★ trust.parser_drift_upgrade_reanchor", _selftest_parser_drift_upgrade),
        ("★ trust.keygen_and_atomic_upgrade_rollback", _selftest_keygen_and_atomic_upgrade),
        ("★ trust.multi_alg_and_pq_hybrid", _selftest_multi_alg_and_pq),
        ("★ trust.split_local_and_upstream_anchors", _selftest_split_local_and_upstream_anchors),
        ("★ trust.signed_key_rotation", _selftest_signed_key_rotation),
        ("★ trust.pr_base_verification", _selftest_pr_base_verification),
        ("★ trust.approved_downgrade_and_switch", _selftest_suite_switch_and_downgrade),
        ("★ trust.stateless_compat_report", _selftest_stateless_compat_report),
        ("★ trust.oidc_three_distro_switch_roundtrip", _selftest_three_distro_switch_roundtrip),
        ("★ trust.receipt_auto_gc_and_pr_baseline", _selftest_receipt_gc),
        ("★ trust.split_baseline_convergence", _selftest_split_baseline_convergence),
        ("★ trust.windows_system_pub_paths", _selftest_windows_system_pub_paths),
        ("★ trust.submit_reconcile_and_fallback", _selftest_submit_reconcile),
        ("★ trust.v1_sig19_upgrade_bridge", _selftest_v1_sig19_bridge),
        ("★ trust.suite_security_hardening", _selftest_suite_security_hardening),
        ("trust.question_shared_evaluation", _selftest_question_evaluation_shared),
    ]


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
    idx = argv.index("--verify-pr-base")
    ref = argv[idx + 1] if idx + 1 < len(argv) and not argv[idx + 1].startswith("-") else ""
    if not ref:
        return fatal(M("trust.unknown_command"))
    probs = verify_pr_base(ref)
    if probs:
        return _fail_probs(probs)
    return 0


def _all_anchor_probs(root, *, auto_sync):
    off_list = sorted(x.strip() for x in (knobs.get("REFLECT_OFF_GATES") or "").split(",") if x.strip())
    files = doc.collect_questions(root=root)
    return (
        verify_problems(root=root, zdir=os.path.join(root, "zreflect"), auto_sync=auto_sync)
        + check_knobs_anchor(root=root, auto_sync=auto_sync)
        + check_off_gates_anchor(off_list, root=root, auto_sync=auto_sync)
        + check_principles_repo(root=root, auto_sync=auto_sync)
        + check_questions_against_anchor(files, root=root, auto_sync=auto_sync)
    )


def _fetch_repo_receipts(url, rname):
    data, err = _approver_json(url, f"/receipts?{urllib.parse.urlencode({'repo': rname})}")
    if err or data is None:
        raise OSError(err or "approver error")
    recs = data.get("receipts")
    return [x for x in (recs or ()) if isinstance(x, dict)]


def pull_receipts(root=None, *, fetcher=None):
    """Read-only GET `/receipts?repo=...` from approver into local bundle (never POSTs)."""
    base = root or gate.GATE_REPO
    anc = load_anchors(base) or {}
    rname = anc.get("repo") or repo_id(base)
    url = (os.environ.get(APPROVER_URL_ENV) or DEFAULT_APPROVER_URL).rstrip("/")
    out_path = os.environ.get(RECEIPT_ENV) or _default_receipt_path(base)
    recs = (fetcher or _fetch_repo_receipts)(url, rname)
    _save_receipts_to_bundle(recs, out_path)
    return len(recs), rname, out_path


def _reconcile_clean_repo(base):
    anc = load_anchors(base) or {}
    if not (_has_git(base) and (anc.get("approver_pub") or "").strip()):
        return
    url = (os.environ.get(APPROVER_URL_ENV) or DEFAULT_APPROVER_URL).rstrip("/")
    out_path = os.environ.get(RECEIPT_ENV) or _default_receipt_path(base)
    _reconcile_requests(url, anc.get("repo") or repo_id(base), [], out_path, allow_offline=True)


def _cmd_submit(_argv):
    base = gate.GATE_REPO
    _zd, data, disk_probs = load_verified_seal(base)
    if disk_probs or not data:
        return _fail_probs(disk_probs)
    probs = _all_anchor_probs(base, auto_sync=False)
    if not probs:
        _reconcile_clean_repo(base)
        print(M("approval.no_controlled_changes"))
        return 0
    _auto_sync_for_probs(base, load_anchors(base) or {}, probs, reconcile=True)
    rem = _all_anchor_probs(base, auto_sync=False)
    if rem:
        return _fail_probs(rem)
    print(M("approval.submit_clean"))
    return 0


def _write_private_pem(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except BaseException:
        if os.path.exists(path):
            os.chmod(path, 0o600)
        raise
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
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    pq_priv_p = os.path.join(target_dir, "pq_signing_key.pem")
    pq_pub_p = os.path.join(target_dir, "pq_signing_pub.pem")
    _write_private_pem(pq_priv_p, priv_pem)
    with open(pq_pub_p, "wb") as fh:
        fh.write(pub_pem)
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
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    pub_pem = pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    pub_b64 = base64.b64encode(pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode("ascii")
    priv_p = os.path.join(target_dir, "signing_key.pem")
    pub_p = os.path.join(target_dir, "signing_pub.pem")
    _write_private_pem(priv_p, priv_pem)
    with open(pub_p, "wb") as fh:
        fh.write(pub_pem)
    if pq:
        generate_pq_keypair(target_dir)
    return priv_p, pub_p, pub_b64


def _cmd_keygen(argv):
    pq = "--pq" in argv
    args = [a for a in argv if a != "--pq"]
    idx = args.index("--keygen") if "--keygen" in args else -1
    out_dir = args[idx + 1] if idx >= 0 and idx + 1 < len(args) and not args[idx + 1].startswith("-") else None
    try:
        priv_p, pub_p, pub_b64 = generate_keypair(out_dir, pq=pq)
    except Exception as exc:  # noqa: BLE001
        return fatal(str(exc))
    print(f"trust.keygen_ok(priv={priv_p!r}, pub={pub_p!r}, pub_b64={pub_b64!r})")
    sys_dir = default_system_pub_dir()
    if pq:
        kdir = os.path.dirname(priv_p)
        pq_priv_p = os.path.join(kdir, "pq_signing_key.pem")
        pq_pub_p = os.path.join(kdir, "pq_signing_pub.pem")
        sys_pq_p = os.path.join(sys_dir, "pq_signing_pub.pem")
        print(f"trust.keygen_pq_ok(pq_priv={pq_priv_p!r}, pq_pub={pq_pub_p!r})")
        print(f"  pq) export EINFACHT_APPROVER_PQ_PUB={pq_pub_p} or install at {sys_pq_p}")
    sys_pub_p = os.path.join(sys_dir, "signing_pub.pem")
    print(f"  1) approver signing key: {priv_p} (keep 0600 / SYSTEM+Administrators ACL, out-of-band)")
    print(f"  2) install pubkey at {sys_pub_p} or export EINFACHT_APPROVER_PUB={pub_p}")
    print(f"     (or set PINNED_APPROVER_PUB={pub_b64!r} in zreflect/trust.py and run trust.py --reseal=ALL --force)")
    print("  3) in consumer repo: python3 zreflect/trust.py --init")
    return 0


def _cmd_init(_argv):
    if init_anchors() == 0:
        print(M("approval.anchors_created", path=ANCHORS_FILE))
        return 0
    print(M("approval.anchors_exist", path=ANCHORS_FILE), file=sys.stderr)
    return 1


def _cmd_reseal(argv):
    spec = next((a.split("=", 1)[1] for a in argv if a.startswith("--reseal=")), "")
    force, bump_seq = "--force" in argv, "--bump-seq" in argv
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
    tree, err = reseal(targets, force_all=force_all, bump_seq=bump_seq)
    if err:
        return fatal(str(err))
    print(tree or "")
    return 0


_TRUST_FLAGS = frozenset({
    "--verify-seal", "--verify-pr-base", "--init", "--keygen", "--pq",
    "--sync", "--submit", "--migrate", "--upgrade", "--repo", "--upstream-workflow",
    "--upstream-ref", "--check-upgrade", "--force", "--bump-seq", "--selftest",
})


def _main_cli(argv):
    for a in argv:
        if a.startswith("-") and not a.startswith("--reseal=") and a not in _TRUST_FLAGS:
            return fatal(M("registry.unknown_flag", flag=a))
    if any(a.startswith("--reseal=") for a in argv):
        return _cmd_reseal(argv)
    if "--repo" in argv and not ("--upgrade" in argv or "--check-upgrade" in argv):
        return fatal(M("trust.unknown_command"))
    from typing import Any  # noqa: PLC0415
    table: dict[str, Any] = {
        "--verify-seal": _cmd_verify_seal,
        "--verify-pr-base": _cmd_verify_pr_base,
        "--init": _cmd_init,
        "--keygen": _cmd_keygen,
        "--sync": lambda _a: _sync_settled(gate.GATE_REPO),
        "--submit": _cmd_submit,
        "--migrate": cmd_migrate,
        "--upgrade": cmd_upgrade,
        "--check-upgrade": _cmd_check_upgrade,
    }
    for flag, fn in table.items():
        if flag in argv:
            return fn(argv)
    return fatal(M("trust.unknown_command"))


if __name__ == "__main__":
    raise SystemExit(main_selftest_or(sys.argv[1:], M("seal.title"), _cases, _main_cli))
