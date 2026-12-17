#!/usr/bin/env python3
"""Pure Layer-2 trust logic: canonical hashing, 4-law anchor migration, and offline receipt/seal evaluation."""
from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timezone

from gate import fatal, main_selftest_or, module_meta
from i18n import M

MODULE = module_meta("trust_core", "Pure trust algebra: receipt verification, seal checks, and 4-law anchor migration")

ANCHOR_SCHEMA = 2
SEAL_SCHEMA = 2
ANCHORS_FILE = "ANCHORS.json"
_KNOBS_JSON = "knobs.json"
_SEAL_TARGET = "zreflect/SEAL.json"
_GATE_OFF = "gate.off"
_SUITE_ATTEST = "suite.attest"
SEAL_CORE_ACTION = "seal.core"
KEY_ROTATE_ACTION = "key.rotate"
SUITE_SWITCH_ACTION = "suite.switch"
ACTIVE_RECEIPT_ACTIONS = frozenset({
    SEAL_CORE_ACTION,
    _GATE_OFF,
    KEY_ROTATE_ACTION,
    SUITE_SWITCH_ACTION,
    "principles.edit",
    "principles.disable",
    "question.create",
    "question.modify",
    "question.delete",
})
_NON_DELEGABLE_ACTIONS = (KEY_ROTATE_ACTION, SUITE_SWITCH_ACTION)
CONTROLLED_FILES = frozenset({"PRINCIPLES.md", _KNOBS_JSON, "ruff.toml"})
POLICY_KNOBS = (
    "REFLECT_SECRETS", "REFLECT_INVARIANTS",
    "REFLECT_LOCKS", "REFLECT_PINS", "REFLECT_AB", "REFLECT_WORLD", "REFLECT_DOCTOR",
)


def sha256_bytes(data):
    """Hex SHA-256 of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text):
    """Hex SHA-256 of UTF-8 text."""
    return sha256_bytes((text or "").encode("utf-8"))


def canonical_json(obj):
    """Deterministic UTF-8 JSON bytes for signing and hashing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def receipt_body(receipt):
    """Extract the signed payload dict from an envelope or flat receipt."""
    if not isinstance(receipt, dict):
        return {}
    return receipt["payload"] if isinstance(receipt.get("payload"), dict) else receipt


_SIG_FIELDS = frozenset({"sig", "pq_sig"})


def canonical_payload(receipt):
    """Return canonical bytes of the signed payload inside `receipt`."""
    if isinstance(receipt.get("payload"), dict):
        return canonical_json(receipt["payload"])
    return canonical_json({k: v for k, v in receipt.items() if k not in _SIG_FIELDS})


def compute_tree_sha(files_map):
    """Compute canonical `tree_sha256` from `{relpath: {'file_sha256': ...}}`."""
    return sha256_bytes(canonical_json(files_map or {}))


def safe_int(val, default=0):
    """Parse strict integer or return `None` when malformed."""
    if isinstance(val, (bool, float)):
        return None
    try:
        return int(default if val is None else val)
    except (TypeError, ValueError):
        return None


def parse_iso(ts):
    """Parse ISO-8601 string or numeric timestamp into UTC `datetime` (or `None`)."""
    if isinstance(ts, (int, float)):
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


_NOT_EXISTS = "".join(chr(c) for c in (0x4E0D, 0x5B58, 0x5728))
NONE_LIKE = (_NOT_EXISTS, "none", "None", "n/a", "N/A")
_NONE_RE = re.compile(r"(?i)^(?:%s)(?:\s|$|--|—)" % "|".join(re.escape(w) for w in NONE_LIKE))


def is_none_like(val):
    """True when `Settling:` value is empty or matches `NONE_LIKE` (`none` / `n/a` / `不存在`)."""
    s = (val or "").strip()
    return not s or bool(_NONE_RE.match(s))


def question_snapshot(text, status, settling, body):
    """Build deterministic snapshot dict for a question file."""
    return {
        "sha256": sha256_text(text),
        "status": (status or "").lower(),
        "settling": settling or "",
        "body_sha256": sha256_text(body),
    }


_TRIAGE_STATUSES = ("ready-for-human", "ready-for-agent")


def _question_transition_exempt(old_status, old_settling, old_body_sha,
                                new_status, new_settling, new_body_sha):
    if not old_body_sha or new_body_sha != old_body_sha:
        return False
    if (new_settling or "").strip() != (old_settling or "").strip():
        return False
    old_st, new_st = (old_status or "").lower(), (new_status or "").lower()
    if new_st == "resolved":
        return not is_none_like(old_settling) and not is_none_like(new_settling)
    return old_st in _TRIAGE_STATUSES and new_st in _TRIAGE_STATUSES and old_st != new_st


def is_legal_settlement(new_status, new_settling, new_body, prev_entry):
    """True iff question transitioned to `resolved` without altering body or settling."""
    if not isinstance(prev_entry, dict) or (new_status or "").lower() != "resolved":
        return False
    return _question_transition_exempt(
        prev_entry.get("status"), prev_entry.get("settling"), prev_entry.get("body_sha256"),
        new_status, new_settling, sha256_text(new_body))


def is_legal_status_triage(new_status, new_settling, new_body, prev_entry):
    """True iff an open question swaps `ready-for-human` <-> `ready-for-agent` with identical body and settling."""
    if not isinstance(prev_entry, dict) or (new_status or "").lower() not in _TRIAGE_STATUSES:
        return False
    return _question_transition_exempt(
        prev_entry.get("status"), prev_entry.get("settling"), prev_entry.get("body_sha256"),
        new_status, new_settling, sha256_text(new_body))


def _receipt_items(receipt):
    if isinstance(receipt, dict) and isinstance(receipt.get("receipts"), list):
        return True, receipt["receipts"]
    if isinstance(receipt, list):
        return True, receipt
    return False, []


def _candidate_tier(item, *, repo_name, action, target, prev_sha256, target_sha256):
    if not isinstance(item, dict):
        return None
    body = receipt_body(item)
    if (body.get("action") != action
            or (body.get("target") or body.get("target_path")) != target
            or body.get("target_sha256") != target_sha256):
        return None
    if repo_name is not None and body.get("repo") != repo_name:
        return 2
    if prev_sha256 is not None and body.get("prev_sha256") != prev_sha256:
        return 1
    return 0


TRUSTED_UPSTREAM_REPO = "ArchivalEra/Einfacht"
DEFAULT_UPSTREAM_WORKFLOW = f"{TRUSTED_UPSTREAM_REPO}/.github/workflows/attest-suite.yml"
DEFAULT_UPSTREAM_REF = "refs/heads/main"
ATTEST_BUNDLE_NAME = "SUITE.sig.jsonl"


def upstream_static_contract(anchors, *, default_repo=TRUSTED_UPSTREAM_REPO,
                             default_workflow=None, default_ref=DEFAULT_UPSTREAM_REF):
    """Return `(upstream_repo, upstream_workflow, upstream_ref)` for v2 OIDC static attestation."""
    if isinstance(anchors, (tuple, list)) and len(anchors) == 3:
        anc = {"upstream_repo": anchors[0], "upstream_workflow": anchors[1], "upstream_ref": anchors[2]}
    else:
        anc = anchors if isinstance(anchors, dict) else {}
    up_repo = str(anc.get("upstream_repo") or default_repo or TRUSTED_UPSTREAM_REPO)
    up_workflow = str(
        anc.get("upstream_workflow")
        or default_workflow
        or f"{up_repo}/.github/workflows/attest-suite.yml"
    )
    up_ref = str(anc.get("upstream_ref") or default_ref or DEFAULT_UPSTREAM_REF)
    return up_repo, up_workflow, up_ref


def is_revoked(body, revoked_ids):
    """Return revoked `id` or `delegation_id` matched in `revoked_ids`, else `None`."""
    rid = str(body.get("id") or body.get("receipt_id") or "")
    did = str(body.get("delegation_id") or "")
    rev_set = set(revoked_ids or ())
    if (rid and rid in rev_set) or (did and did in rev_set):
        return did or rid
    return None


def _verify_envelope_meta(rec, *, repo_name, action, target, pub_b64, revoked_ids, now, check_expiry=True):
    if not isinstance(rec, dict) or not pub_b64:
        return None, [M("approval.receipt_required", action=action, target=target)]
    body = receipt_body(rec)
    rev_hit = is_revoked(body, revoked_ids)
    if rev_hit is not None:
        return None, [M("approval.revoked", id=rev_hit, target=target)]
    rid = str(body.get("id") or body.get("receipt_id") or "")
    if check_expiry:
        exp = parse_iso(body.get("expires_at"))
        if exp is None or exp <= (now or datetime.now(timezone.utc)):
            return None, [M("approval.expired", id=rid, target=target)]
    if body.get("repo") != repo_name or body.get("action") != action or (body.get("target") or body.get("target_path")) != target:
        return None, [M("approval.scope_mismatch", action=action, target=target)]
    if action in _NON_DELEGABLE_ACTIONS and body.get("delegation_id"):
        return None, [M("approval.scope_mismatch", action=action, target=target)]
    return body, []


def _verify_one_sig(payload_bytes, sig_b64, pub_key, *, target, verify_sig_fn):
    if verify_sig_fn is None:
        return [M("approval.crypto_unavailable", target=target)]
    ok, err = verify_sig_fn(payload_bytes, str(sig_b64 or ""), pub_key)
    if ok:
        return []
    if err == "crypto_unavailable":
        return [M("approval.crypto_unavailable", target=target)]
    return [M("approval.signature_invalid", target=target)]


def _verify_single_receipt(rec, *, repo_name, action, target, prev_sha256, target_sha256,
                           pub_b64, pq_pub=None, revoked_ids=(), now=None, verify_sig_fn=None):
    body, probs = _verify_envelope_meta(
        rec, repo_name=repo_name, action=action, target=target,
        pub_b64=pub_b64, revoked_ids=revoked_ids, now=now)
    if probs or body is None:
        return probs
    if body.get("prev_sha256") != prev_sha256 or body.get("target_sha256") != target_sha256:
        return [M("approval.hash_mismatch", target=target)]
    payload = canonical_payload(rec)
    sig_probs = _verify_one_sig(payload, rec.get("sig"), pub_b64, target=target, verify_sig_fn=verify_sig_fn)
    if sig_probs or not pq_pub:
        return sig_probs
    return _verify_one_sig(payload, rec.get("pq_sig"), pq_pub, target=target, verify_sig_fn=verify_sig_fn)


def verify_receipt(receipt, *, repo_name, action, target, prev_sha256, target_sha256,
                   pub_b64, pq_pub=None, revoked_ids=(), now=None, verify_sig_fn=None):
    """Verify an approval receipt purely via `verify_sig_fn(payload, sig_b64, pub_b64)` (plus optional `pq_pub`)."""
    is_bundle, items = _receipt_items(receipt)
    if not is_bundle:
        return _verify_single_receipt(
            receipt, repo_name=repo_name, action=action, target=target,
            prev_sha256=prev_sha256, target_sha256=target_sha256,
            pub_b64=pub_b64, pq_pub=pq_pub, revoked_ids=revoked_ids, now=now, verify_sig_fn=verify_sig_fn,
        )
    tiered = sorted(
        ((t, item) for item in items
         if (t := _candidate_tier(
             item, repo_name=repo_name, action=action, target=target,
             prev_sha256=prev_sha256, target_sha256=target_sha256,
         )) is not None),
        key=lambda pair: pair[0],
    )
    first_err = None
    for _tier, item in tiered:
        probs = _verify_single_receipt(
            item, repo_name=repo_name, action=action, target=target,
            prev_sha256=prev_sha256, target_sha256=target_sha256,
            pub_b64=pub_b64, pq_pub=pq_pub, revoked_ids=revoked_ids, now=now, verify_sig_fn=verify_sig_fn,
        )
        if not probs:
            return []
        first_err = first_err or probs
    return first_err or [M("approval.receipt_required", action=action, target=target)]


def _workflow_matches(got_val, exp_workflow, exp_ref):
    norm_exp = (exp_workflow or "").removeprefix("https://").removeprefix("http://").removeprefix("github.com/").lstrip("/")
    norm_got = (got_val or "").removeprefix("https://").removeprefix("http://").removeprefix("github.com/").lstrip("/")
    wf_part, _, ref_part = norm_got.partition("@")
    if wf_part != norm_exp:
        return False
    return (not ref_part) or (ref_part == exp_ref)


def _attest_cert_probs(cert, exp_repo, exp_wf, exp_ref, target):
    if not isinstance(cert, dict) or not cert:
        return []
    runner = cert.get("RunnerEnvironment")
    if runner and str(runner).lower() != "github-hosted":
        return [M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target)]
    src_repo = cert.get("SourceRepository")
    if src_repo and src_repo != exp_repo:
        return [M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target)]
    src_ref = cert.get("SourceRepositoryRef")
    if src_ref and src_ref != exp_ref:
        return [M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target)]
    signer_uri = cert.get("BuildSignerURI") or cert.get("SubjectAlternativeName") or ""
    if signer_uri and not _workflow_matches(str(signer_uri), exp_wf, exp_ref):
        return [M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target)]
    return []


def _attest_stmt_probs(stmt, seal_sha256, target):
    if not isinstance(stmt, dict) or not stmt:
        return []
    ptype = stmt.get("predicateType")
    if ptype and not str(ptype).startswith("https://slsa.dev/provenance/"):
        return [M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target)]
    subjects = stmt.get("subject")
    if not isinstance(subjects, list) or not subjects:
        return [M("approval.hash_mismatch", target=target)]
    if seal_sha256:
        digests = {((s.get("digest") or {}).get("sha256") if isinstance(s, dict) else None) for s in subjects}
        if seal_sha256 not in digests:
            return [M("approval.hash_mismatch", target=target)]
    return []


def _parse_json_lines(text):
    items = []
    for ln in text.splitlines():
        if ln.strip():
            try:
                items.append(json.loads(ln))
            except ValueError:
                return []
    return [x for x in items if isinstance(x, dict)]


def parse_attest_entries(raw):
    """Normalize JSON / JSONL `gh attestation verify` output into a list of entry dicts."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return []
        try:
            return parse_attest_entries(json.loads(stripped))
        except ValueError:
            return _parse_json_lines(stripped)
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict):
        items = raw.get("entries") if isinstance(raw.get("entries"), list) else raw.get("attestations")
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else [raw]
    return []


def _attest_error_probs(reason, target):
    msg_map = {
        "crypto_unavailable": M("approval.crypto_unavailable", target=target),
        "gh_unavailable": M("approval.crypto_unavailable", target=target),
        "receipt_required": M("approval.receipt_required", action=_SUITE_ATTEST, target=target),
        "attestation_missing": M("approval.receipt_required", action=_SUITE_ATTEST, target=target),
        "scope_mismatch": M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target),
        "hash_mismatch": M("approval.hash_mismatch", target=target),
    }
    return [msg_map.get(str(reason or ""), M("approval.signature_invalid", target=target))]


def _match_verified_entries(entries, exp_repo, exp_wf, exp_ref, seal_sha256, target):
    first_probs = None
    for entry in entries:
        vr = entry.get("verificationResult") if isinstance(entry.get("verificationResult"), dict) else entry
        cert = ((vr.get("signature") or {}).get("certificate") or {}) if isinstance(vr.get("signature"), dict) else {}
        probs = _attest_cert_probs(cert, exp_repo, exp_wf, exp_ref, target) or _attest_stmt_probs(vr.get("statement"), seal_sha256, target)
        if not probs:
            return []
        first_probs = first_probs or probs
    return first_probs or [M("approval.signature_invalid", target=target)]


def verify_suite_attestation(seal_data, contract, *, bundle_data=None, verify_attest_fn=None, seal_sha256=None):
    """Verify v2 OIDC SLSA provenance against `SEAL.json` and pinned `(repo, workflow, ref)` contract."""
    target = _SEAL_TARGET
    if not isinstance(seal_data, dict) or not isinstance(seal_data.get("files"), dict):
        return [M("approval.receipt_required", action=_SUITE_ATTEST, target=target)]
    if compute_tree_sha(seal_data["files"]) != seal_data.get("tree_sha256"):
        return [M("approval.hash_mismatch", target=target)]
    exp_repo, exp_wf, exp_ref = upstream_static_contract(contract)
    if seal_data.get("upstream_repo") and seal_data.get("upstream_repo") != exp_repo:
        return [M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target)]
    if verify_attest_fn is None:
        return [M("approval.crypto_unavailable", target=target)]
    ok, verified_out = verify_attest_fn(seal_data, (exp_repo, exp_wf, exp_ref), bundle_data)
    if not ok:
        return _attest_error_probs(verified_out, target)
    entries = parse_attest_entries(verified_out)
    return _match_verified_entries(entries, exp_repo, exp_wf, exp_ref, seal_sha256, target)


def suite_switch_digest(upstream_repo, suite_seq, tree_sha256,
                        upstream_workflow=None, upstream_ref=None):
    """Canonical sha256 binding `(upstream_repo, upstream_workflow, upstream_ref, suite_seq, tree_sha256)`."""
    up_repo, up_wf, up_ref = upstream_static_contract({
        "upstream_repo": upstream_repo,
        "upstream_workflow": upstream_workflow,
        "upstream_ref": upstream_ref,
    })
    seq = safe_int(suite_seq, 0)
    return sha256_bytes(canonical_json({
        "upstream_repo": up_repo,
        "upstream_workflow": up_wf,
        "upstream_ref": up_ref,
        "suite_seq": 0 if seq is None else seq,
        "tree_sha256": str(tree_sha256 or ""),
    }))


def _validate_migrate_header(raw, suite_seq, *, allow_switch=False):
    if not isinstance(raw, dict) or not isinstance(raw.get("repo"), str) or not raw.get("repo"):
        return None, [M("approval.anchors_broken")]
    old_schema = raw.get("schema", 1)
    if not isinstance(old_schema, int) or isinstance(old_schema, bool) or old_schema < 1 or old_schema > ANCHOR_SCHEMA:
        return None, [M("approval.anchors_broken")]
    old_seq = safe_int(raw.get("suite_seq"), 0)
    new_seq = safe_int(suite_seq, 0) if suite_seq is not None else old_seq
    if old_seq is None or new_seq is None:
        return None, [M("approval.anchors_broken")]
    if new_seq < old_seq and not allow_switch:
        return None, [M("trust.suite_downgrade", old_seq=old_seq, new_seq=new_seq)]
    return new_seq, []


def _merged_local_scripts(raw, local_scripts):
    merged: dict[str, str] = {}
    for key in ("custom_scripts", "local_scripts"):
        if isinstance(raw.get(key), dict):
            merged.update(raw[key])
    if isinstance(local_scripts, dict):
        merged.update(local_scripts)
    return {k: merged[k] for k in sorted(merged)}


def clean_principles(raw_pr):
    """Return `principles` dict without legacy `doc_py_sha256`."""
    return {k: v for k, v in (raw_pr or {}).items() if k != "doc_py_sha256"}


def _migrated_upstream_fields(raw, upstream_repo, upstream_workflow, upstream_ref, allow_switch):
    if allow_switch:
        up_repo = upstream_repo if upstream_repo is not None else raw.get("upstream_repo")
        switched_repo = upstream_repo is not None and upstream_repo != raw.get("upstream_repo")
        up_wf = upstream_workflow if upstream_workflow is not None else (
            f"{up_repo}/.github/workflows/attest-suite.yml" if switched_repo and up_repo else raw.get("upstream_workflow")
        )
        up_ref = upstream_ref if upstream_ref is not None else (
            DEFAULT_UPSTREAM_REF if switched_repo else raw.get("upstream_ref")
        )
        return up_repo, up_wf, up_ref
    up_repo = raw.get("upstream_repo") or upstream_repo
    same_or_new = (not raw.get("upstream_repo")) or (up_repo == upstream_repo)
    return (
        up_repo,
        raw.get("upstream_workflow") or (upstream_workflow if same_or_new else None),
        raw.get("upstream_ref") or (upstream_ref if same_or_new else None),
    )


def _is_valid_hash_map(val):
    return isinstance(val, dict) and all(isinstance(k, str) and k and isinstance(v, str) and v for k, v in val.items())


def migrate_anchors(raw, *, local_scripts=None, suite_seq=None, suite_tree_sha=None,
                    upstream_repo=None, upstream_workflow=None, upstream_ref=None,
                    allow_switch=False):
    """4-law migration algebra (schema 1 -> 2): total, scope-preserving, idempotent, monotonic unless `allow_switch`."""
    new_seq, probs = _validate_migrate_header(raw, suite_seq, allow_switch=allow_switch)
    if probs or new_seq is None:
        return None, probs
    pf = raw.get("policy_files")
    if "policy_files" in raw and pf is not None and not _is_valid_hash_map(pf):
        return None, [M("approval.anchors_broken")]
    out = {
        "schema": ANCHOR_SCHEMA,
        "repo": raw["repo"],
        "approver_pub": raw.get("approver_pub"),
        "lock_core": bool(raw.get("lock_core", True)),
        "revoked_ids": list(raw.get("revoked_ids") or []),
        "suite_seq": new_seq,
        "suite_tree_sha256": suite_tree_sha if suite_tree_sha is not None else raw.get("suite_tree_sha256", ""),
        "knobs_sha256": raw.get("knobs_sha256", "NONE"),
        "questions_dir": raw.get("questions_dir", "questions"),
        "local_scripts": _merged_local_scripts(raw, local_scripts),
        "off_gates": sorted(set(raw.get("off_gates") or ())),
        "principles": clean_principles(raw.get("principles")),
        "questions": {k: dict(v) for k, v in sorted((raw.get("questions") or {}).items())},
    }
    if isinstance(pf, dict):
        out["policy_files"] = {k: pf[k] for k in sorted(pf)}
    if raw.get("pq_pub"):
        out["pq_pub"] = raw["pq_pub"]
    up_repo, up_wf, up_ref = _migrated_upstream_fields(
        raw, upstream_repo, upstream_workflow, upstream_ref, allow_switch,
    )
    if up_repo:
        out["upstream_repo"] = up_repo
    if up_wf:
        out["upstream_workflow"] = up_wf
    if up_ref:
        out["upstream_ref"] = up_ref
    return out, []


def eval_seal_files(expected_files, actual_hashes, expected_tree_sha=None):
    """Purely compare `SEAL.json` `files` map against disk hashes; return list of `Message`."""
    if not isinstance(expected_files, dict) or not expected_files:
        return [M("seal.broken", path=_SEAL_TARGET)]
    probs = []
    for rel in sorted(expected_files):
        entry = expected_files[rel]
        exp_sha = entry.get("file_sha256") if isinstance(entry, dict) else None
        if not exp_sha:
            return [M("seal.broken", path=_SEAL_TARGET)]
        got = actual_hashes.get(rel)
        if got is None:
            probs.append(M("seal.file_missing", file=rel))
        elif got != exp_sha:
            probs.append(M("seal.file_tampered", file=rel))
    probs.extend(M("seal.unlisted_file", file=rel) for rel in sorted(actual_hashes) if rel not in expected_files)
    if expected_tree_sha and compute_tree_sha(expected_files) != expected_tree_sha:
        probs.append(M("seal.broken", path=_SEAL_TARGET))
    return probs


def eval_local_scripts(expected_map, actual_map, *, lock_core, receipt, repo_name,
                       pub_b64, pq_pub=None, revoked_ids=(), now=None, verify_sig_fn=None):
    """Verify `reflect-local/*.py` (including `hook.py`, `measure_*.py`, custom `check_*.py`)."""
    if not lock_core:
        return []
    exp = expected_map or {}
    act = actual_map or {}
    out = []
    for rel in sorted(set(exp) | set(act)):
        if exp.get(rel) != act.get(rel):
            out += verify_receipt(
                receipt, repo_name=repo_name, action="seal.core", target=rel,
                prev_sha256=exp.get(rel, "NONE"), target_sha256=act.get(rel, "DELETED"),
                pub_b64=pub_b64, pq_pub=pq_pub, revoked_ids=revoked_ids, now=now, verify_sig_fn=verify_sig_fn,
            )
    return out


def _local_map(anc):
    if "local_scripts" in anc:
        return anc.get("local_scripts") or {}
    if "custom_scripts" in anc:
        return anc.get("custom_scripts") or {}
    return None


def _eval_principles_anchor(head_anc, cur_anc, *, receipt, repo_name, pub, revoked, verify_sig_fn,
                            pq_pub=None):
    h_pr = head_anc.get("principles") or {}
    c_pr = cur_anc.get("principles") or {}
    if not h_pr:
        return []
    probs = []
    if c_pr.get("no_principles") and not h_pr.get("no_principles"):
        probs += verify_receipt(
            receipt, repo_name=repo_name, action="principles.disable", target="REFLECT_NO_PRINCIPLES",
            prev_sha256="false", target_sha256="true", pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked,
            verify_sig_fn=verify_sig_fn)
    if c_pr.get("no_principles") and not c_pr.get("principles_md_sha256"):
        return probs
    if c_pr.get("principles_md_sha256") != h_pr.get("principles_md_sha256"):
        probs += verify_receipt(
            receipt, repo_name=repo_name, action="principles.edit", target="PRINCIPLES.md",
            prev_sha256=h_pr.get("principles_md_sha256") or "",
            target_sha256=c_pr.get("principles_md_sha256") or "DELETED",
            pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, verify_sig_fn=verify_sig_fn)
    return probs


def is_suite_upgraded(head_anchors, cur_anchors):
    """True iff `cur_anchors` switched `suite_seq` or upstream contract relative to `head_anchors`."""
    if not isinstance(head_anchors, dict) or not isinstance(cur_anchors, dict):
        return False
    old_seq = safe_int(head_anchors.get("suite_seq"), 0)
    new_seq = safe_int(cur_anchors.get("suite_seq"), 0)
    if old_seq is None or new_seq is None:
        return False
    return new_seq != old_seq or upstream_static_contract(head_anchors) != upstream_static_contract(cur_anchors)


def _is_parser_reanchor_exempt(prev, cur, disk_snap, head_q, suite_upgraded):
    if not suite_upgraded or cur.get("sha256") != prev.get("sha256"):
        return False
    if disk_snap is not None:
        return isinstance(disk_snap, dict) and cur == disk_snap
    return isinstance(head_q, dict) and prev == head_q


def _eval_existing_question_entry(rel, prev, cur, *, receipt, repo_name, pub, revoked,
                                  verify_sig_fn, pq_pub=None, disk_snap=None, head_q=None, suite_upgraded=False):
    if cur.get("sha256") == prev.get("sha256"):
        if cur == prev or _is_parser_reanchor_exempt(prev, cur, disk_snap, head_q, suite_upgraded):
            return []
        return [M("approval.anchors_broken")]
    if _question_transition_exempt(prev.get("status"), prev.get("settling"), prev.get("body_sha256"),
                                   cur.get("status"), cur.get("settling"), cur.get("body_sha256")):
        return []
    return verify_receipt(
        receipt, repo_name=repo_name, action="question.modify", target=rel,
        prev_sha256=prev.get("sha256", ""), target_sha256=cur.get("sha256", ""),
        pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, verify_sig_fn=verify_sig_fn)


def eval_question_entry(rel, prev, cur, *, receipt, repo_name, pub, revoked, verify_sig_fn,
                        pq_pub=None, disk_snap=None, head_q=None, suite_upgraded=False):
    """Authorize a change between two question snapshots."""
    if (prev is not None and not isinstance(prev, dict)) or (cur is not None and not isinstance(cur, dict)):
        return [M("approval.anchors_broken")]
    if prev is not None and cur is None:
        return verify_receipt(
            receipt, repo_name=repo_name, action="question.delete", target=rel,
            prev_sha256=prev.get("sha256", ""), target_sha256="DELETED",
            pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, verify_sig_fn=verify_sig_fn)
    if prev is None and cur is not None:
        return verify_receipt(
            receipt, repo_name=repo_name, action="question.create", target=rel,
            prev_sha256="NONE", target_sha256=cur.get("sha256", ""),
            pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, verify_sig_fn=verify_sig_fn)
    if prev is not None and cur is not None:
        return _eval_existing_question_entry(
            rel, prev, cur, receipt=receipt, repo_name=repo_name,
            pub=pub, pq_pub=pq_pub, revoked=revoked, verify_sig_fn=verify_sig_fn,
            disk_snap=disk_snap, head_q=head_q, suite_upgraded=suite_upgraded)
    return []


def eval_policy_files(expected_map, actual_map, *, receipt, repo_name, pub_b64,
                      pq_pub=None, revoked_ids=(), now=None, verify_sig_fn=None):
    """Verify active policy JSONs (`secrets.json`, `invariants.json`, `right.json`, etc.) against `ANCHORS.json`."""
    exp = {} if expected_map is None else expected_map
    act = {} if actual_map is None else actual_map
    if not _is_valid_hash_map(exp) or not _is_valid_hash_map(act):
        return [M("approval.anchors_broken")]
    out = []
    for rel in sorted(set(exp) | set(act)):
        prev_sha = exp.get(rel, "NONE")
        cur_sha = act.get(rel, "DELETED")
        if prev_sha != cur_sha:
            out += verify_receipt(
                receipt, repo_name=repo_name, action="seal.core", target=rel,
                prev_sha256=prev_sha, target_sha256=cur_sha,
                pub_b64=pub_b64, pq_pub=pq_pub, revoked_ids=revoked_ids, now=now, verify_sig_fn=verify_sig_fn)
    return out


def _eval_questions_anchor(head_anc, cur_anc, *, receipt, repo_name, pub, revoked, verify_sig_fn,
                           pq_pub=None, disk_questions=None):
    h_q = head_anc.get("questions") or {}
    c_q = cur_anc.get("questions") or {}
    if not isinstance(h_q, dict) or not isinstance(c_q, dict):
        return [M("approval.anchors_broken")]
    suite_upgraded = is_suite_upgraded(head_anc, cur_anc)
    probs = []
    for rel in sorted(set(h_q) | set(c_q)):
        probs += eval_question_entry(
            rel, h_q.get(rel), c_q.get(rel), receipt=receipt, repo_name=repo_name,
            pub=pub, pq_pub=pq_pub, revoked=revoked, verify_sig_fn=verify_sig_fn,
            disk_snap=(disk_questions or {}).get(rel), suite_upgraded=suite_upgraded)
    return probs


def anchor_keys_digest(anc):
    """Canonical sha256 binding local keys (`approver_pub`, `pq_pub`) and upstream static contract `(repo, workflow, ref)`."""
    a = anc if isinstance(anc, dict) else {}
    up_repo, up_wf, up_ref = upstream_static_contract(a)
    return sha256_bytes(canonical_json({
        "approver_pub": a.get("approver_pub"),
        "pq_pub": a.get("pq_pub") or None,
        "upstream_repo": up_repo,
        "upstream_workflow": up_wf,
        "upstream_ref": up_ref,
    }))


def _anchors_header_probs(head_anchors, cur_anchors):
    if not isinstance(head_anchors, dict) or not isinstance(cur_anchors, dict):
        return [M("approval.anchors_broken")]
    same_repo = (cur_anchors.get("repo") or "") == (head_anchors.get("repo") or "")
    ap = cur_anchors.get("approver_pub")
    has_pub = isinstance(ap, str) and bool(ap.strip())
    lock_ok = not (head_anchors.get("lock_core") and not cur_anchors.get("lock_core"))
    rev_ok = not (set(head_anchors.get("revoked_ids") or ()) - set(cur_anchors.get("revoked_ids") or ()))
    qdir_changed = (cur_anchors.get("questions_dir") or "questions") != (head_anchors.get("questions_dir") or "questions")
    knobs_changed = cur_anchors.get("knobs_sha256", "NONE") != head_anchors.get("knobs_sha256", "NONE")
    qdir_ok = (not qdir_changed) or knobs_changed
    old_seq = safe_int(head_anchors.get("suite_seq"), 0)
    new_seq = safe_int(cur_anchors.get("suite_seq"), 0)
    if not (same_repo and has_pub and lock_ok and rev_ok and qdir_ok) or old_seq is None or new_seq is None:
        return [M("approval.anchors_broken")]
    return []


def _eval_suite_switch_anchor(head_anchors, cur_anchors, *, receipt, repo_name, pub, pq_pub, revoked,
                              verify_sig_fn):
    old_seq = safe_int(head_anchors.get("suite_seq"), 0)
    new_seq = safe_int(cur_anchors.get("suite_seq"), 0)
    if old_seq is None or new_seq is None:
        return [M("approval.anchors_broken")]
    h_repo, h_wf, h_ref = upstream_static_contract(head_anchors)
    c_repo, c_wf, c_ref = upstream_static_contract(cur_anchors)
    prev_sw = suite_switch_digest(h_repo, old_seq, head_anchors.get("suite_tree_sha256"), h_wf, h_ref)
    cur_sw = suite_switch_digest(c_repo, new_seq, cur_anchors.get("suite_tree_sha256"), c_wf, c_ref)
    contract_changed = (h_repo, h_wf, h_ref) != (c_repo, c_wf, c_ref)
    switched = (new_seq < old_seq) or contract_changed
    if not switched or prev_sw == cur_sw:
        return []
    return verify_receipt(
        receipt, repo_name=repo_name, action=SUITE_SWITCH_ACTION, target=_SEAL_TARGET,
        prev_sha256=prev_sw, target_sha256=cur_sw, pub_b64=pub, pq_pub=pq_pub,
        revoked_ids=revoked, verify_sig_fn=verify_sig_fn,
    )


def eval_key_rotation(head_anchors, cur_anchors, *, receipt, repo_name, pub, pq_pub, revoked,
                      verify_sig_fn):
    """Require an owner-signed `key.rotate` receipt when trust roots or upstream contract change."""
    prev_k = anchor_keys_digest(head_anchors)
    cur_k = anchor_keys_digest(cur_anchors)
    if prev_k == cur_k:
        return []
    return verify_receipt(
        receipt, repo_name=repo_name, action=KEY_ROTATE_ACTION, target=ANCHORS_FILE,
        prev_sha256=prev_k, target_sha256=cur_k, pub_b64=pub, pq_pub=pq_pub,
        revoked_ids=revoked, verify_sig_fn=verify_sig_fn,
    )


def eval_anchors_integrity(head_anchors, cur_anchors, *, receipt, repo_name, verify_sig_fn=None,
                           disk_questions=None):
    """Verify `ANCHORS.json` was not weakened relative to `HEAD:ANCHORS.json`."""
    if head_anchors is None:
        return []
    header_probs = _anchors_header_probs(head_anchors, cur_anchors)
    if header_probs:
        return header_probs
    pub = head_anchors.get("approver_pub")
    pq_pub = head_anchors.get("pq_pub")
    revoked = head_anchors.get("revoked_ids") or []
    out = eval_key_rotation(
        head_anchors, cur_anchors, receipt=receipt, repo_name=repo_name,
        pub=pub, pq_pub=pq_pub, revoked=revoked, verify_sig_fn=verify_sig_fn,
    )
    out += _eval_suite_switch_anchor(
        head_anchors, cur_anchors, receipt=receipt, repo_name=repo_name,
        pub=pub, pq_pub=pq_pub, revoked=revoked, verify_sig_fn=verify_sig_fn,
    )
    for g in sorted(set(cur_anchors.get("off_gates") or ()) - set(head_anchors.get("off_gates") or ())):
        out += verify_receipt(receipt, repo_name=repo_name, action=_GATE_OFF, target=g,
                              prev_sha256="on", target_sha256="off",
                              pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, verify_sig_fn=verify_sig_fn)
    if cur_anchors.get("knobs_sha256", "NONE") != head_anchors.get("knobs_sha256", "NONE"):
        out += verify_receipt(receipt, repo_name=repo_name, action=_GATE_OFF, target=_KNOBS_JSON,
                              prev_sha256=head_anchors.get("knobs_sha256", "NONE"),
                              target_sha256=cur_anchors.get("knobs_sha256", "NONE"),
                              pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, verify_sig_fn=verify_sig_fn)
    hl, cl = _local_map(head_anchors), _local_map(cur_anchors)
    if hl is not None:
        out += eval_local_scripts(hl, cl or {}, lock_core=True, receipt=receipt, repo_name=repo_name,
                                  pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, verify_sig_fn=verify_sig_fn)
    out += _eval_principles_anchor(head_anchors, cur_anchors, receipt=receipt, repo_name=repo_name,
                                   pub=pub, pq_pub=pq_pub, revoked=revoked, verify_sig_fn=verify_sig_fn)
    if "policy_files" in head_anchors or "policy_files" in cur_anchors:
        out += eval_policy_files(head_anchors.get("policy_files"), cur_anchors.get("policy_files"),
                                 receipt=receipt, repo_name=repo_name, pub_b64=pub, pq_pub=pq_pub,
                                 revoked_ids=revoked, verify_sig_fn=verify_sig_fn)
    out += _eval_questions_anchor(head_anchors, cur_anchors, receipt=receipt, repo_name=repo_name,
                                  pub=pub, pq_pub=pq_pub, revoked=revoked, verify_sig_fn=verify_sig_fn,
                                  disk_questions=disk_questions)
    return out


_T_Q = "questions/01.md"
_T_CMD = "python3 x"
_T_ORG = "org/r"
_T_FILE = "zreflect/a.py"
_T_BROKEN = "approval.anchors_broken"


def _selftest_migration():
    v1 = {
        "schema": 1,
        "repo": "org/repo",
        "approver_pub": "PUB",
        "lock_core": True,
        "revoked_ids": ["r1"],
        "knobs_sha256": "aaa",
        "questions_dir": "questions",
        "custom_scripts": {"reflect-local/measure_app.py": "bbb"},
        "off_gates": ["check_ab.py"],
        "policy_files": {"secrets.json": "sss"},
        "principles": {"doc_py_sha256": "ccc", "principles_md_sha256": "ddd", "no_principles": False},
        "questions": {_T_Q: {"sha256": "eee", "status": "resolved", "settling": _T_CMD, "body_sha256": "fff"}},
    }
    m1, p1 = migrate_anchors(v1, local_scripts={"reflect-local/hook.py": "hhh"}, suite_seq=2, suite_tree_sha="ttt")
    if (p1 or not m1 or m1["schema"] != 2 or m1["suite_seq"] != 2
            or "doc_py_sha256" in m1["principles"]
            or m1.get("policy_files") != {"secrets.json": "sss"}
            or set(m1["local_scripts"]) != {"reflect-local/measure_app.py", "reflect-local/hook.py"}):
        return False
    m2, p2 = migrate_anchors(m1)
    if p2 or m2 != m1:
        return False
    _, p_down = migrate_anchors(m1, suite_seq=1)
    if not p_down or p_down[0].code != "trust.suite_downgrade":
        return False
    m_sw, p_sw = migrate_anchors(
        dict(m1, upstream_workflow="old/wf.yml", upstream_ref="refs/heads/main"),
        suite_seq=1, suite_tree_sha="old_t",
        upstream_repo="fork/a", allow_switch=True,
    )
    if (p_sw or not m_sw or m_sw["suite_seq"] != 1 or m_sw.get("upstream_repo") != "fork/a"
            or m_sw.get("upstream_workflow") != "fork/a/.github/workflows/attest-suite.yml"
            or any(k.startswith("upstream_") and k.endswith("_pub") for k in m_sw)):
        return False
    bad_pf, p_pf = migrate_anchors({"schema": 2, "repo": _T_ORG, "approver_pub": "PUB", "policy_files": ["secrets.json"]})
    bad, p_bad = migrate_anchors({"schema": 1})
    return bad is None and bad_pf is None and bool(p_bad) and bool(p_pf) and p_bad[0].code == _T_BROKEN and p_pf[0].code == _T_BROKEN


def _selftest_receipt_checks(ok_sig):
    r_pay = {"id": "rec-1", "delegation_id": "del-1", "repo": _T_ORG, "action": _GATE_OFF,
             "target_path": _KNOBS_JSON, "prev_sha256": "a", "target_sha256": "b",
             "expires_at": "2099-01-01T00:00:00+00:00"}
    r_args = {"repo_name": _T_ORG, "action": _GATE_OFF, "target": _KNOBS_JSON,
              "prev_sha256": "a", "target_sha256": "b", "pub_b64": "PUB", "verify_sig_fn": ok_sig}
    if [p.code for p in verify_receipt({"payload": r_pay, "sig": "ok"}, revoked_ids=["del-1"], **r_args)] != ["approval.revoked"]:
        return False
    if [p.code for p in verify_receipt({"payload": {**r_pay, "expires_at": "2000-01-01T00:00:00+00:00"}, "sig": "ok"}, **r_args)] != ["approval.expired"]:
        return False
    sw_pay = {
        "id": "rec-sw-1", "delegation_id": "del-1", "repo": _T_ORG, "action": SUITE_SWITCH_ACTION,
        "target_path": _SEAL_TARGET,
        "prev_sha256": suite_switch_digest(TRUSTED_UPSTREAM_REPO, 19, "t19"),
        "target_sha256": suite_switch_digest("distro/a", 2, "t2"),
        "expires_at": "2099-01-01T00:00:00+00:00",
    }
    sw_ok = [p.code for p in verify_receipt(
        {"payload": sw_pay, "sig": "ok"}, repo_name=_T_ORG, action=SUITE_SWITCH_ACTION,
        target=_SEAL_TARGET, prev_sha256=sw_pay["prev_sha256"], target_sha256=sw_pay["target_sha256"],
        pub_b64="PUB", verify_sig_fn=ok_sig,
    )] == ["approval.scope_mismatch"]
    return sw_ok and (
        [p.code for p in verify_receipt({"payload": r_pay, "sig": "ok"}, verify_sig_fn=lambda *_: (False, "bad"),
                                        **{k: v for k, v in r_args.items() if k != "verify_sig_fn"})]
        == ["approval.signature_invalid"]
    )


def _fake_gh_entry(*, repo=TRUSTED_UPSTREAM_REPO, wf=DEFAULT_UPSTREAM_WORKFLOW, ref=DEFAULT_UPSTREAM_REF,
                   runner="github-hosted", digest="sealsha", ptype="https://slsa.dev/provenance/v1"):
    return {
        "attestation": {"dsseEnvelope": {"payload": "ok"}},
        "verificationResult": {
            "signature": {"certificate": {
                "RunnerEnvironment": runner,
                "SourceRepository": repo,
                "SourceRepositoryRef": ref,
                "BuildSignerURI": f"https://github.com/{wf}@{ref}",
            }},
            "statement": {
                "predicateType": ptype,
                "subject": [{"name": _SEAL_TARGET, "digest": {"sha256": digest}}],
            },
        },
    }


def _selftest_suite_attestation_checks(tree):
    seal_d = {"upstream_repo": TRUSTED_UPSTREAM_REPO, "suite_seq": 3, "tree_sha256": tree, "files": {_T_FILE: {"file_sha256": sha256_text("a")}}}
    contract = upstream_static_contract({})
    good = lambda _s, _c, _b: (True, [_fake_gh_entry(digest="sealsha")])  # noqa: E731
    if verify_suite_attestation(seal_d, contract, verify_attest_fn=good, seal_sha256="sealsha") != []:
        return False
    if [p.code for p in verify_suite_attestation(seal_d, contract, verify_attest_fn=None)] != ["approval.crypto_unavailable"]:
        return False
    if [p.code for p in verify_suite_attestation(dict(seal_d, tree_sha256="tampered"), contract, verify_attest_fn=good)] != ["approval.hash_mismatch"]:
        return False
    bad_digest = lambda _s, _c, _b: (True, [_fake_gh_entry(digest="other")])  # noqa: E731
    if [p.code for p in verify_suite_attestation(seal_d, contract, verify_attest_fn=bad_digest, seal_sha256="sealsha")] != ["approval.hash_mismatch"]:
        return False
    bad_runner = lambda _s, _c, _b: (True, [_fake_gh_entry(runner="self-hosted")])  # noqa: E731
    bad_wf = lambda _s, _c, _b: (True, [_fake_gh_entry(wf="attacker/repo/.github/workflows/evil.yml")])  # noqa: E731
    bad_ref = lambda _s, _c, _b: (True, [_fake_gh_entry(ref="refs/heads/feature")])  # noqa: E731
    return (
        [p.code for p in verify_suite_attestation(seal_d, contract, verify_attest_fn=bad_runner, seal_sha256="sealsha")] == ["approval.scope_mismatch"]
        and [p.code for p in verify_suite_attestation(seal_d, contract, verify_attest_fn=bad_wf, seal_sha256="sealsha")] == ["approval.scope_mismatch"]
        and [p.code for p in verify_suite_attestation(seal_d, contract, verify_attest_fn=bad_ref, seal_sha256="sealsha")] == ["approval.scope_mismatch"]
        and [p.code for p in verify_suite_attestation(seal_d, contract, verify_attest_fn=lambda *_a: (False, "attestation_missing"))] == ["approval.receipt_required"]
    )


def _selftest_seal_and_receipt():
    files = {_T_FILE: {"file_sha256": sha256_text("a")}}
    tree = compute_tree_sha(files)
    if eval_seal_files(files, {_T_FILE: sha256_text("a")}, tree) != []:
        return False
    if [p.code for p in eval_seal_files(files, {_T_FILE: "bad"}, tree)] != ["seal.file_tampered"]:
        return False
    if [p.code for p in eval_seal_files(files, {_T_FILE: sha256_text("a"), "zreflect/x.py": "1"}, tree)] != ["seal.unlisted_file"]:
        return False
    ok_sig = lambda _p, _s, _pub: (True, None)  # noqa: E731
    return _selftest_suite_attestation_checks(tree) and _selftest_receipt_checks(ok_sig)


def _selftest_qdir_change(base, rec, req_code):
    qdir_no_knobs = dict(base, questions_dir=".scratch/issues")
    qdir_with_knobs = dict(base, questions_dir=".scratch/issues", knobs_sha256="k2")
    qdir_rec = {"receipts": [{"repo": _T_ORG, "action": _GATE_OFF, "target_path": _KNOBS_JSON,
                              "prev_sha256": "k1", "target_sha256": "k2",
                              "expires_at": "2099-01-01T00:00:00Z", "sig": "ok"}]}
    return (
        [p.code for p in eval_anchors_integrity(base, qdir_no_knobs, receipt=rec, repo_name=_T_ORG)] == [_T_BROKEN]
        and [p.code for p in eval_anchors_integrity(base, qdir_with_knobs, receipt=rec, repo_name=_T_ORG)] == [req_code]
        and eval_anchors_integrity(base, qdir_with_knobs, receipt=qdir_rec, repo_name=_T_ORG,
                                   verify_sig_fn=lambda *_a: (True, None)) == []
    )


def _selftest_anchors_integrity():
    base = {
        "schema": 2, "repo": _T_ORG, "approver_pub": "PUB", "lock_core": True,
        "revoked_ids": ["r1"], "suite_seq": 1, "knobs_sha256": "k1", "questions_dir": "questions",
        "local_scripts": {}, "off_gates": [],
        "principles": {"doc_py_sha256": "d1", "principles_md_sha256": "p1", "no_principles": False},
        "questions": {_T_Q: {"sha256": "q1", "status": "ready-for-agent", "settling": _T_CMD, "body_sha256": "b1"}},
    }
    rec: dict[str, list[dict[str, object]]] = {"receipts": []}
    req_code = "approval.receipt_required"
    cleaned_pr = dict(base, principles={"principles_md_sha256": "p1", "no_principles": False})
    if eval_anchors_integrity(base, dict(base), receipt=rec, repo_name=_T_ORG) != [] or eval_anchors_integrity(base, cleaned_pr, receipt=rec, repo_name=_T_ORG) != []:
        return False
    co_pr = dict(base, principles={"doc_py_sha256": "d1", "principles_md_sha256": "tampered", "no_principles": False})
    if [p.code for p in eval_anchors_integrity(base, co_pr, receipt=rec, repo_name=_T_ORG)] != [req_code]:
        return False
    co_q = dict(base, questions={_T_Q: {"sha256": "tampered", "status": "resolved", "settling": _T_CMD, "body_sha256": "b2"}})
    if [p.code for p in eval_anchors_integrity(base, co_q, receipt=rec, repo_name=_T_ORG)] != [req_code]:
        return False
    legal_q = dict(base, questions={_T_Q: {"sha256": "q2", "status": "resolved", "settling": _T_CMD, "body_sha256": "b1"}})
    if eval_anchors_integrity(base, legal_q, receipt=rec, repo_name=_T_ORG) != []:
        return False
    if parse_iso(1e30) is not None or safe_int("bad", 0) is not None or safe_int(True, 0) is not None or safe_int(1.5, 0) is not None:
        return False
    if [p.code for p in eval_anchors_integrity(base, dict(base, repo="other/repo"), receipt=rec, repo_name="other/repo")] != [_T_BROKEN]:
        return False
    q_prev = {"sha256": "q1", "status": "ready-for-agent", "settling": _T_CMD, "body_sha256": "b1"}
    q_bad = {"sha256": "q1", "status": "resolved", "settling": "true", "body_sha256": "other"}
    q_good = {"sha256": "q1", "status": "ready-for-agent", "settling": _T_CMD, "body_sha256": "new_b1"}
    same_sha_tamper = dict(base, questions={_T_Q: q_bad})
    reanchored = dict(base, suite_seq=2, questions={_T_Q: q_good})
    if ([p.code for p in eval_anchors_integrity(base, same_sha_tamper, receipt=rec, repo_name=_T_ORG)] != [_T_BROKEN]
            or eval_anchors_integrity(base, reanchored, receipt=rec, repo_name=_T_ORG, disk_questions=reanchored["questions"]) != []
            or [p.code for p in eval_anchors_integrity(base, dict(same_sha_tamper, suite_seq=2), receipt=rec, repo_name=_T_ORG, disk_questions=reanchored["questions"])] != [_T_BROKEN]
            or _is_parser_reanchor_exempt(q_prev, q_bad, q_good, q_prev, True)):
        return False
    shrunk_rev = dict(base, revoked_ids=[])
    pq_base = dict(base, pq_pub="PQ_PUB")
    pq_tamper = dict(pq_base, pq_pub="OTHER_PQ")
    pq_drop = dict(base)
    up_base = dict(base, upstream_repo="fork/e", upstream_workflow="fork/e/.github/workflows/attest-suite.yml", upstream_ref=DEFAULT_UPSTREAM_REF)
    up_bad_wf = dict(up_base, upstream_workflow="fork/e/.github/workflows/evil.yml")
    up_bad_ref = dict(up_base, upstream_ref="refs/heads/tamper")
    up_bad_repo = dict(up_base, upstream_repo="other/e")
    rot_pay = {
        "id": "rec-rot", "repo": _T_ORG, "action": KEY_ROTATE_ACTION, "target_path": ANCHORS_FILE,
        "prev_sha256": anchor_keys_digest(pq_base), "target_sha256": anchor_keys_digest(pq_tamper),
        "expires_at": "2099-01-01T00:00:00+00:00",
    }
    dual_rot = _hybrid_dual_verify([])
    rot_ok = eval_anchors_integrity(
        pq_base, pq_tamper,
        receipt={"payload": rot_pay, "sig": "s1", "pq_sig": "pqs1"},
        repo_name=_T_ORG, verify_sig_fn=dual_rot,
    ) == []
    rot_deleg = [p.code for p in eval_anchors_integrity(
        pq_base, pq_tamper,
        receipt={"payload": {**rot_pay, "delegation_id": "del-1"}, "sig": "s1", "pq_sig": "pqs1"},
        repo_name=_T_ORG, verify_sig_fn=dual_rot,
    )] == ["approval.scope_mismatch"]
    sw_head = dict(base, suite_seq=19, suite_tree_sha256="t19", upstream_repo=TRUSTED_UPSTREAM_REPO)
    sw_cur = dict(sw_head, suite_seq=2, suite_tree_sha256="t2", upstream_repo="distro/a",
                  upstream_workflow="distro/a/.github/workflows/attest-suite.yml", upstream_ref="refs/tags/v2.0")
    sw_rec = [
        {"payload": {"id": "rec-rk", "repo": _T_ORG, "action": KEY_ROTATE_ACTION, "target_path": ANCHORS_FILE,
                     "prev_sha256": anchor_keys_digest(sw_head), "target_sha256": anchor_keys_digest(sw_cur),
                     "expires_at": "2099-01-01T00:00:00+00:00"}, "sig": "s1"},
        {"payload": {"id": "rec-sw", "repo": _T_ORG, "action": SUITE_SWITCH_ACTION, "target_path": _SEAL_TARGET,
                     "prev_sha256": suite_switch_digest(TRUSTED_UPSTREAM_REPO, 19, "t19"),
                     "target_sha256": suite_switch_digest("distro/a", 2, "t2", "distro/a/.github/workflows/attest-suite.yml", "refs/tags/v2.0"),
                     "expires_at": "2099-01-01T00:00:00+00:00"}, "sig": "s1"},
    ]
    sw_ok = eval_anchors_integrity(sw_head, sw_cur, receipt={"receipts": sw_rec}, repo_name=_T_ORG, verify_sig_fn=dual_rot) == []
    return (_selftest_qdir_change(base, rec, req_code)
            and rot_ok
            and rot_deleg
            and sw_ok
            and [p.code for p in eval_anchors_integrity(base, shrunk_rev, receipt=rec, repo_name=_T_ORG)] == [_T_BROKEN]
            and [p.code for p in eval_anchors_integrity(pq_base, pq_tamper, receipt=rec, repo_name=_T_ORG)] == [req_code]
            and [p.code for p in eval_anchors_integrity(pq_base, pq_drop, receipt=rec, repo_name=_T_ORG)] == [req_code]
            and [p.code for p in eval_anchors_integrity(up_base, up_bad_wf, receipt=rec, repo_name=_T_ORG)] == [req_code, req_code]
            and [p.code for p in eval_anchors_integrity(up_base, up_bad_ref, receipt=rec, repo_name=_T_ORG)] == [req_code, req_code]
            and [p.code for p in eval_anchors_integrity(up_base, up_bad_repo, receipt=rec, repo_name=_T_ORG)] == [req_code, req_code]
            and [p.code for p in eval_anchors_integrity(sw_head, dict(sw_head, suite_seq=2), receipt=rec, repo_name=_T_ORG)] == [req_code]
            and [p.code for p in eval_anchors_integrity(base, dict(base, approver_pub=""), receipt=rec, repo_name=_T_ORG)] == [_T_BROKEN])


def _hybrid_dual_verify(seen_pubs):
    def _fn(_p, sig, pub):
        seen_pubs.append(pub)
        if (pub == "PUB" and sig == "s1") or (pub == "PQ_PUB" and sig == "pqs1"):
            return True, None
        return False, "signature_invalid"
    return _fn


def _selftest_hybrid_pq():
    r_pay = {"id": "rec-pq", "repo": _T_ORG, "action": _GATE_OFF,
             "target_path": _KNOBS_JSON, "prev_sha256": "a", "target_sha256": "b",
             "expires_at": "2099-01-01T00:00:00+00:00"}
    flat_single = {**r_pay, "sig": "s1"}
    flat_hybrid = {**r_pay, "sig": "s1", "pq_sig": "pqs1"}
    if canonical_payload(flat_single) != canonical_payload(flat_hybrid):
        return False
    seen_pubs: list[str] = []
    dual_fn = _hybrid_dual_verify(seen_pubs)
    r_kw = {"repo_name": _T_ORG, "action": _GATE_OFF, "target": _KNOBS_JSON,
            "prev_sha256": "a", "target_sha256": "b", "pub_b64": "PUB", "verify_sig_fn": dual_fn}
    if verify_receipt(flat_hybrid, **r_kw) != [] or seen_pubs != ["PUB"]:
        return False
    seen_pubs.clear()
    if verify_receipt(flat_hybrid, pq_pub="PQ_PUB", **r_kw) != [] or seen_pubs != ["PUB", "PQ_PUB"]:
        return False
    miss_pq = [p.code for p in verify_receipt(flat_single, pq_pub="PQ_PUB", **r_kw)] == ["approval.signature_invalid"]
    bad_pq = [p.code for p in verify_receipt({**r_pay, "sig": "s1", "pq_sig": "wrong"}, pq_pub="PQ_PUB", **r_kw)] == ["approval.signature_invalid"]
    bad_sig = [p.code for p in verify_receipt({**r_pay, "sig": "bad", "pq_sig": "pqs1"}, pq_pub="PQ_PUB", **r_kw)] == ["approval.signature_invalid"]
    env_inj = [p.code for p in verify_receipt({"payload": {**r_pay, "pq_sig": "pqs1"}, "sig": "s1"}, pq_pub="PQ_PUB", **r_kw)] == ["approval.signature_invalid"]
    no_pqc = lambda _p, _s, pub: (True, None) if pub == "PUB" else (False, "crypto_unavailable")  # noqa: E731
    unavail = [p.code for p in verify_receipt(flat_single, pq_pub="PQ_PUB", **{**r_kw, "verify_sig_fn": no_pqc})] == ["approval.crypto_unavailable"]
    m_pq, p_pq = migrate_anchors({"schema": 1, "repo": _T_ORG, "approver_pub": "PUB", "pq_pub": "PQ_PUB"})
    return miss_pq and bad_pq and bad_sig and env_inj and unavail and (not p_pq) and bool(m_pq and m_pq.get("pq_pub") == "PQ_PUB")


def _selftest_static_contract():
    d_repo, d_wf, d_ref = upstream_static_contract({})
    if (d_repo, d_wf, d_ref) != (TRUSTED_UPSTREAM_REPO, DEFAULT_UPSTREAM_WORKFLOW, DEFAULT_UPSTREAM_REF):
        return False
    f_repo, f_wf, f_ref = upstream_static_contract({"upstream_repo": "distro/a"})
    if (f_repo, f_wf, f_ref) != ("distro/a", "distro/a/.github/workflows/attest-suite.yml", DEFAULT_UPSTREAM_REF):
        return False
    c_repo, c_wf, c_ref = upstream_static_contract({
        "upstream_repo": "distro/b",
        "upstream_workflow": "distro/b/.github/workflows/custom.yml",
        "upstream_ref": "refs/tags/v2.0.0",
    })
    return (c_repo, c_wf, c_ref) == ("distro/b", "distro/b/.github/workflows/custom.yml", "refs/tags/v2.0.0")


def _selftest_bundle_candidate_selection():
    base = {"repo": _T_ORG, "action": "question.modify", "target_path": _T_Q,
            "prev_sha256": "p_cur", "target_sha256": "t1", "expires_at": "2099-01-01T00:00:00+00:00", "sig": "ok"}
    bad_items = [
        {**base, "id": "wrong-repo", "repo": "other/r"},
        {**base, "id": "stale-prev", "prev_sha256": "p_old", "sig": "bad"},
        {**base, "id": "revoked", "sig": "ok"},
        {**base, "id": "expired", "expires_at": "2000-01-01T00:00:00+00:00"},
        {**base, "id": "bad-sig", "sig": "wrong"},
    ]
    good = {**base, "id": "good"}
    fn = lambda _p, sig, _pub: (sig == "ok", None)  # noqa: E731
    kw = {"repo_name": _T_ORG, "action": "question.modify", "target": _T_Q,
          "prev_sha256": "p_cur", "target_sha256": "t1", "pub_b64": "PUB",
          "revoked_ids": ("revoked",), "verify_sig_fn": fn}
    other = {**base, "id": "other-target", "target_path": _KNOBS_JSON, "action": _GATE_OFF}
    return (
        verify_receipt({"receipts": [*bad_items, good]}, **kw) == []
        and [p.code for p in verify_receipt({"receipts": bad_items}, **kw)] == ["approval.revoked"]
        and [p.code for p in verify_receipt({"receipts": [bad_items[1]]}, **kw)] == ["approval.hash_mismatch"]
        and [p.code for p in verify_receipt({"receipts": [other]}, **kw)] == ["approval.receipt_required"]
    )


def _cases():
    b_sha = sha256_text("Body")
    r_human, r_agent = "ready-for-human", "ready-for-agent"
    return [
        ("★ trust_core.migrate_4_laws", _selftest_migration),
        ("★ trust_core.static_contract_defaults", _selftest_static_contract),
        ("★ trust_core.seal_and_attestation", _selftest_seal_and_receipt),
        ("★ trust_core.bundle_candidate_selection", _selftest_bundle_candidate_selection),
        ("★ trust_core.anchors_head_integrity", _selftest_anchors_integrity),
        ("★ trust_core.hybrid_pq_dual_sig", _selftest_hybrid_pq),
        ("★ trust_core.legal_settlement",
         lambda: is_legal_settlement("resolved", _T_CMD, "Body",
                                     {"body_sha256": b_sha, "settling": _T_CMD})
         and not is_legal_settlement("resolved", "python3 y", "Body",
                                     {"body_sha256": b_sha, "settling": _T_CMD})
         and is_none_like("n/a -- wait")
         and is_none_like(_NOT_EXISTS + " -- wait")
         and not is_none_like("nonexistent.py")),
        ("★ trust_core.status_triage_guard",
         lambda: is_legal_status_triage(r_human, _T_CMD, "Body", {"status": r_agent, "body_sha256": b_sha, "settling": _T_CMD})
         and is_legal_status_triage(r_agent, _T_CMD, "Body", {"status": r_human, "body_sha256": b_sha, "settling": _T_CMD})
         and not is_legal_status_triage(r_human, _T_CMD, "Body", {"status": r_human, "body_sha256": b_sha, "settling": _T_CMD})
         and not is_legal_status_triage(r_agent, _T_CMD, "Body", {"status": "resolved", "body_sha256": b_sha, "settling": _T_CMD})
         and not is_legal_status_triage(r_human, _T_CMD, "Changed", {"status": r_agent, "body_sha256": b_sha, "settling": _T_CMD})),
    ]


if __name__ == "__main__":
    raise SystemExit(main_selftest_or(
        sys.argv[1:], M("seal.title"), _cases, lambda _a: fatal(M("trust.unknown_command"))))
