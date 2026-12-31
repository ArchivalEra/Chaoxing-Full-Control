#!/usr/bin/env python3
"""Pure Layer-2 trust logic: canonical hashing and offline receipt/seal/anchor evaluation."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone

import steps
from i18n import M, fatal, main_selftest_or

ANCHOR_SCHEMA = 2
ANCHORS_FILE = "ANCHORS.json"
_KNOBS_JSON = "knobs.json"
_SEAL_TARGET = "zreflect/SEAL.json"
_SUITE_ATTEST = "suite.attest"
DEFAULT_UPSTREAM_REPO = "ArchivalEra/Einfacht"
DEFAULT_UPSTREAM_WORKFLOW = f"{DEFAULT_UPSTREAM_REPO}/.github/workflows/attest-suite.yml"
DEFAULT_UPSTREAM_REF = "refs/heads/main"
FILE_EDIT_ACTION = "file.edit"
KEY_ROTATE_ACTION = "key.rotate"
ACTIVE_RECEIPT_ACTIONS = frozenset({
    FILE_EDIT_ACTION,
    KEY_ROTATE_ACTION,
})
_NON_DELEGABLE_ACTIONS = (KEY_ROTATE_ACTION,)
CONTROLLED_FILES = frozenset({_KNOBS_JSON, steps.STEPS_FILE})
POLICY_KNOBS = ("REFLECT_SECRETS", "REFLECT_DOCTOR", "REFLECT_RUFF")
_SIG_FIELDS = frozenset({"sig", "pq_sig"})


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


def canonical_payload(receipt):
    """Return canonical bytes of the signed payload inside `receipt`."""
    if isinstance(receipt.get("payload"), dict):
        return canonical_json(receipt["payload"])
    return canonical_json({k: v for k, v in receipt.items() if k not in _SIG_FIELDS})


def compute_tree_sha(files_map):
    """Compute canonical `tree_sha256` from `{relpath: sha256}`."""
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


def _is_valid_revoked_ids(val):
    return val is None or (isinstance(val, list) and all(isinstance(x, str) for x in val))


def _is_valid_hash_map(val):
    return isinstance(val, dict) and all(isinstance(k, str) and k and isinstance(v, str) and v for k, v in val.items())


def is_revoked(body, revoked_ids):
    """Return revoked `id` or `delegation_id` matched in `revoked_ids`, else `None`."""
    rid = str(body.get("id") or body.get("receipt_id") or "")
    did = str(body.get("delegation_id") or "")
    if isinstance(revoked_ids, (str, bytes)) or not isinstance(revoked_ids, (list, tuple, set, frozenset)):
        return None
    rev_set = {x for x in revoked_ids if isinstance(x, str)}
    if (rid and rid in rev_set) or (did and did in rev_set):
        return did or rid
    return None


def _verify_envelope_meta(rec, *, repo_name, action, target, pub_b64, revoked_ids, now):
    if not isinstance(rec, dict) or not pub_b64:
        return None, [M("approval.receipt_required", action=action, target=target)]
    body = receipt_body(rec)
    rev_hit = is_revoked(body, revoked_ids)
    if rev_hit is not None:
        return None, [M("approval.revoked", id=rev_hit)]
    rid = str(body.get("id") or body.get("receipt_id") or "")
    exp = parse_iso(body.get("expires_at"))
    if exp is None or exp <= (now or datetime.now(timezone.utc)):
        return None, [M("approval.expired", id=rid)]
    if (body.get("repo") != repo_name
            or body.get("action") != action
            or (body.get("target") or body.get("target_path")) != target):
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
    norm_exp = (exp_workflow or "").removeprefix("https://").removeprefix("github.com/").lstrip("/")
    norm_got = (got_val or "").removeprefix("https://").removeprefix("github.com/").lstrip("/")
    wf_part, _, ref_part = norm_got.partition("@")
    return wf_part == norm_exp and ((not ref_part) or (ref_part == exp_ref))


def _repo_matches(got_val, exp_repo):
    if not isinstance(got_val, str) or not got_val.strip():
        return False
    raw = got_val.strip().rstrip("/")
    norm_exp = (exp_repo or "").strip().removeprefix("https://github.com/").rstrip("/")
    if not norm_exp:
        return False
    if raw.startswith("https://github.com/"):
        raw = raw.removeprefix("https://github.com/")
    elif "://" in raw:
        return False
    return raw == norm_exp


def _attest_cert_probs(cert, exp_repo, exp_wf, exp_ref, target):
    if not isinstance(cert, dict) or not cert:
        return [M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target)]
    runner = cert.get("runnerEnvironment")
    src_repo = (
        cert["sourceRepositoryURI"]
        if "sourceRepositoryURI" in cert
        else cert.get("githubWorkflowRepository")
    )
    src_ref = cert.get("sourceRepositoryRef")
    signer_uri = (
        cert["buildSignerURI"]
        if "buildSignerURI" in cert
        else cert.get("subjectAlternativeName")
    )
    if (not isinstance(runner, str) or runner.strip().lower() != "github-hosted"
            or not _repo_matches(src_repo, exp_repo)
            or not isinstance(src_ref, str) or not src_ref or src_ref != exp_ref
            or not isinstance(signer_uri, str) or not signer_uri.strip()
            or not _workflow_matches(signer_uri.strip(), exp_wf, exp_ref)):
        return [M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target)]
    return []


def _attest_stmt_probs(stmt, seal_sha256, target):
    if not isinstance(stmt, dict) or not stmt:
        return [M("approval.hash_mismatch", target=target)]
    ptype = stmt.get("predicateType")
    if not (isinstance(ptype, str) and ptype.startswith("https://slsa.dev/provenance/")):
        return [M("approval.scope_mismatch", action=_SUITE_ATTEST, target=target)]
    subjects = stmt.get("subject")
    if not isinstance(subjects, list) or not subjects or not isinstance(seal_sha256, str) or not seal_sha256:
        return [M("approval.hash_mismatch", target=target)]
    digests = {
        d.get("sha256")
        for s in subjects
        if isinstance(s, dict) and isinstance(d := s.get("digest"), dict)
    }
    return [] if seal_sha256 in digests else [M("approval.hash_mismatch", target=target)]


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
    """Normalize JSON array / JSONL text or list of entry dicts."""
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if not isinstance(raw, str) or not raw.strip():
        return []
    stripped = raw.strip()
    try:
        data = json.loads(stripped)
    except ValueError:
        return _parse_json_lines(stripped)
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return [data] if isinstance(data, dict) else []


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


def verify_suite_attestation(seal_data, *, repo=DEFAULT_UPSTREAM_REPO, workflow=None,
                             ref=DEFAULT_UPSTREAM_REF, verify_attest_fn=None, seal_sha256=None):
    """Verify GitHub OIDC SLSA provenance for `SEAL.json` (fail-closed)."""
    target = _SEAL_TARGET
    if not isinstance(seal_data, dict) or not isinstance(seal_data.get("files"), dict):
        return [M("approval.receipt_required", action=_SUITE_ATTEST, target=target)]
    if compute_tree_sha(seal_data["files"]) != seal_data.get("tree_sha256"):
        return [M("approval.hash_mismatch", target=target)]
    exp_repo = str(repo or DEFAULT_UPSTREAM_REPO)
    exp_wf = str(workflow or f"{exp_repo}/.github/workflows/attest-suite.yml")
    exp_ref = str(ref or DEFAULT_UPSTREAM_REF)
    if verify_attest_fn is None:
        return [M("approval.crypto_unavailable", target=target)]
    ok, verified_out = verify_attest_fn(seal_data, (exp_repo, exp_wf, exp_ref))
    if not ok:
        return _attest_error_probs(verified_out, target)
    first_probs = None
    for entry in parse_attest_entries(verified_out):
        vr = entry.get("verificationResult") if isinstance(entry.get("verificationResult"), dict) else entry
        cert = ((vr.get("signature") or {}).get("certificate") or {}) if isinstance(vr.get("signature"), dict) else {}
        probs = _attest_cert_probs(cert, exp_repo, exp_wf, exp_ref, target) or _attest_stmt_probs(
            vr.get("statement"), seal_sha256, target,
        )
        if not probs:
            return []
        first_probs = first_probs or probs
    return first_probs or [M("approval.signature_invalid", target=target)]


def eval_seal_files(expected_files, actual_hashes, expected_tree_sha=None):
    """Purely compare `SEAL.json` `files` map (`{rel: sha256}`) against disk hashes; return list of `Message`."""
    if (not isinstance(expected_files, dict) or not expected_files
            or not isinstance(expected_tree_sha, str) or not expected_tree_sha):
        return [M("seal.broken", path=_SEAL_TARGET)]
    probs = []
    for rel in sorted(expected_files):
        entry = expected_files[rel]
        if not (isinstance(entry, str) and entry):
            return [M("seal.broken", path=_SEAL_TARGET)]
        got = actual_hashes.get(rel)
        if got is None:
            probs.append(M("seal.file_missing", file=rel))
        elif got != entry:
            probs.append(M("seal.file_tampered", file=rel))
    probs.extend(M("seal.unlisted_file", file=rel) for rel in sorted(actual_hashes) if rel not in expected_files)
    if compute_tree_sha(expected_files) != expected_tree_sha:
        probs.append(M("seal.broken", path=_SEAL_TARGET))
    return probs


def eval_hash_map(expected_map, actual_map, *, receipt, repo_name, pub_b64,
                  pq_pub=None, revoked_ids=(), now=None, verify_sig_fn=None):
    """Verify a `{relpath: sha256}` anchor map strictly (rejects non-str/empty/dict values)."""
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
                receipt, repo_name=repo_name, action=FILE_EDIT_ACTION, target=rel,
                prev_sha256=prev_sha, target_sha256=cur_sha,
                pub_b64=pub_b64, pq_pub=pq_pub, revoked_ids=revoked_ids, now=now, verify_sig_fn=verify_sig_fn)
    return out


def eval_question_entry(rel, prev, cur, *, receipt, repo_name, pub, revoked, verify_sig_fn,
                        pq_pub=None, now=None):
    """Authorize a change between two flat question sha256 string anchors."""
    if (prev is not None and not (isinstance(prev, str) and prev)) or (
        cur is not None and not (isinstance(cur, str) and cur)
    ):
        return [M("approval.anchors_broken")]
    if prev == cur:
        return []
    return verify_receipt(
        receipt, repo_name=repo_name, action=FILE_EDIT_ACTION, target=rel,
        prev_sha256=prev or "NONE", target_sha256=cur or "DELETED",
        pub_b64=pub, pq_pub=pq_pub, revoked_ids=revoked, now=now, verify_sig_fn=verify_sig_fn)


def anchor_keys_digest(anc):
    """Canonical sha256 binding local signing keys (`approver_pub`, `pq_pub`)."""
    a = anc if isinstance(anc, dict) else {}
    return sha256_bytes(canonical_json({
        "approver_pub": a.get("approver_pub"),
        "pq_pub": a.get("pq_pub") or None,
    }))


def _anchors_header_probs(head_anchors, cur_anchors):
    if not isinstance(head_anchors, dict) or not isinstance(cur_anchors, dict):
        return [M("approval.anchors_broken")]
    h_schema, c_schema = head_anchors.get("schema", 1), cur_anchors.get("schema", 1)
    if (isinstance(h_schema, bool) or not isinstance(h_schema, int)
            or isinstance(c_schema, bool) or not isinstance(c_schema, int)
            or h_schema < 1 or c_schema < 1 or c_schema < h_schema):
        return [M("approval.anchors_broken")]
    h_rev, c_rev = head_anchors.get("revoked_ids"), cur_anchors.get("revoked_ids")
    if not _is_valid_revoked_ids(h_rev) or not _is_valid_revoked_ids(c_rev):
        return [M("approval.anchors_broken")]
    same_repo = (cur_anchors.get("repo") or "") == (head_anchors.get("repo") or "")
    ap = cur_anchors.get("approver_pub")
    has_pub = isinstance(ap, str) and bool(ap.strip())
    rev_ok = not (set(h_rev or ()) - set(c_rev or ()))
    h_tree, c_tree = head_anchors.get("suite_tree_sha256"), cur_anchors.get("suite_tree_sha256")
    tree_ok = not (isinstance(h_tree, str) and h_tree) or (isinstance(c_tree, str) and bool(c_tree))
    if not (same_repo and has_pub and rev_ok and tree_ok):
        return [M("approval.anchors_broken")]
    return []


def eval_key_rotation(head_anchors, cur_anchors, *, receipt, repo_name, pub, pq_pub, revoked,
                      verify_sig_fn, now=None):
    """Require an owner-signed `key.rotate` receipt when trust roots change."""
    prev_k, cur_k = anchor_keys_digest(head_anchors), anchor_keys_digest(cur_anchors)
    if prev_k == cur_k:
        return []
    return verify_receipt(
        receipt, repo_name=repo_name, action=KEY_ROTATE_ACTION, target=ANCHORS_FILE,
        prev_sha256=prev_k, target_sha256=cur_k, pub_b64=pub, pq_pub=pq_pub,
        revoked_ids=revoked, now=now, verify_sig_fn=verify_sig_fn,
    )


def eval_anchors_diff(head_anc, cur_anc, *, receipt, repo_name,
                      pub_b64=None, pq_pub=None, revoked_ids=(), now=None, verify_sig_fn=None):
    """Verify `cur_anc` was not weakened relative to `head_anc` (strict schema-2 diff)."""
    if head_anc is None:
        return []
    header_probs = _anchors_header_probs(head_anc, cur_anc)
    if header_probs:
        return header_probs
    pub = pub_b64 if pub_b64 is not None else head_anc.get("approver_pub")
    pq = pq_pub if pq_pub is not None else head_anc.get("pq_pub")
    revoked = revoked_ids or (head_anc.get("revoked_ids") or ())
    map_kw = {"receipt": receipt, "repo_name": repo_name, "pub_b64": pub, "pq_pub": pq,
              "revoked_ids": revoked, "now": now, "verify_sig_fn": verify_sig_fn}
    out = eval_key_rotation(
        head_anc, cur_anc, receipt=receipt, repo_name=repo_name, pub=pub, pq_pub=pq,
        revoked=revoked, now=now, verify_sig_fn=verify_sig_fn,
    )
    if cur_anc.get("knobs_sha256", "NONE") != head_anc.get("knobs_sha256", "NONE"):
        out += verify_receipt(
            action=FILE_EDIT_ACTION, target=_KNOBS_JSON,
            prev_sha256=head_anc.get("knobs_sha256", "NONE"),
            target_sha256=cur_anc.get("knobs_sha256", "NONE"), **map_kw)
    if "policy_files" in head_anc or "policy_files" in cur_anc:
        out += eval_hash_map(head_anc.get("policy_files"), cur_anc.get("policy_files"), **map_kw)
    if "local_scripts" in head_anc:
        out += eval_hash_map(head_anc.get("local_scripts"), cur_anc.get("local_scripts"), **map_kw)
    elif "local_scripts" in cur_anc and not _is_valid_hash_map(cur_anc.get("local_scripts")):
        out.append(M("approval.anchors_broken"))
    h_q, c_q = head_anc.get("questions", {}), cur_anc.get("questions", {})
    if not isinstance(h_q, dict) or not isinstance(c_q, dict):
        return out + [M("approval.anchors_broken")]
    return out + eval_hash_map(h_q, c_q, **map_kw)


# ---------------------------------------------------------------------------
# Selftests
# ---------------------------------------------------------------------------

_T_Q = "questions/01.md"
_T_ORG = "org/r"
_T_FILE = "zreflect/a.py"
_T_BROKEN = "approval.anchors_broken"


def _hybrid_dual_verify(seen_pubs):
    def _fn(_p, sig, pub):
        seen_pubs.append(pub)
        return (True, None) if ((pub == "PUB" and sig == "s1") or (pub == "PQ_PUB" and sig == "pqs1")) else (False, "signature_invalid")
    return _fn


def _selftest_seal_and_receipt():
    files = {_T_FILE: sha256_text("a")}
    tree = compute_tree_sha(files)
    if (eval_seal_files(files, {_T_FILE: sha256_text("a")}, tree) != []
            or [p.code for p in eval_seal_files(files, {_T_FILE: "bad"}, tree)] != ["seal.file_tampered"]
            or [p.code for p in eval_seal_files(files, {_T_FILE: sha256_text("a"), "zreflect/x.py": "1"}, tree)] != ["seal.unlisted_file"]
            or [p.code for p in eval_seal_files(files, {_T_FILE: sha256_text("a")}, "badtree")] != ["seal.broken"]
            or [p.code for p in eval_seal_files(files, {_T_FILE: sha256_text("a")}, None)] != ["seal.broken"]
            or [p.code for p in eval_seal_files(files, {_T_FILE: sha256_text("a")}, "")] != ["seal.broken"]):
        return False
    ok_sig = lambda _p, _s, _pub: (True, None)  # noqa: E731
    r_pay = {"id": "rec-1", "delegation_id": "del-1", "repo": _T_ORG, "action": FILE_EDIT_ACTION,
             "target_path": _KNOBS_JSON, "prev_sha256": "a", "target_sha256": "b",
             "expires_at": "2099-01-01T00:00:00+00:00"}
    r_args = {"repo_name": _T_ORG, "action": FILE_EDIT_ACTION, "target": _KNOBS_JSON,
              "prev_sha256": "a", "target_sha256": "b", "pub_b64": "PUB"}
    rot_pay = {"id": "rec-k-1", "delegation_id": "del-1", "repo": _T_ORG, "action": KEY_ROTATE_ACTION,
               "target_path": ANCHORS_FILE, "prev_sha256": "a", "target_sha256": "b",
               "expires_at": "2099-01-01T00:00:00+00:00"}
    return (
        [p.code for p in verify_receipt({"payload": r_pay, "sig": "ok"}, revoked_ids=["del-1"], verify_sig_fn=ok_sig, **r_args)] == ["approval.revoked"]
        and [p.code for p in verify_receipt({"payload": {**r_pay, "expires_at": "2000-01-01T00:00:00+00:00"}, "sig": "ok"}, verify_sig_fn=ok_sig, **r_args)] == ["approval.expired"]
        and [p.code for p in verify_receipt({"payload": rot_pay, "sig": "ok"}, repo_name=_T_ORG, action=KEY_ROTATE_ACTION,
                                            target=ANCHORS_FILE, prev_sha256="a", target_sha256="b",
                                            pub_b64="PUB", verify_sig_fn=ok_sig)] == ["approval.scope_mismatch"]
        and [p.code for p in verify_receipt({"payload": r_pay, "sig": "ok"}, verify_sig_fn=lambda *_: (False, "bad"), **r_args)] == ["approval.signature_invalid"]
    )


def _selftest_anchors_integrity():
    base = {"schema": 2, "repo": _T_ORG, "approver_pub": "PUB", "revoked_ids": ["r1"],
            "knobs_sha256": "k1", "local_scripts": {}, "questions": {_T_Q: "q1"}}
    rec: dict[str, list[dict[str, object]]] = {"receipts": []}
    req = "approval.receipt_required"
    leg_q = dict(base, questions={_T_Q: {"sha256": "q1", "status": "ready-for-agent"}})
    bad_diffs = (
        (base, dict(base, questions={_T_Q: "tampered"}), [req]),
        (leg_q, base, [_T_BROKEN]),
        (base, leg_q, [_T_BROKEN]),
        (base, dict(base, questions={_T_Q: 123}), [_T_BROKEN]),
        (base, dict(base, local_scripts={"reflect-local/hook.py": None}), [_T_BROKEN]),
        (base, dict(base, revoked_ids="r1"), [_T_BROKEN]),
        (base, dict(base, revoked_ids=["r1", {"x": 1}]), [_T_BROKEN]),
        (base, dict(base, schema=1), [_T_BROKEN]),
        (base, dict(base, schema=True), [_T_BROKEN]),
        (base, dict(base, schema="2"), [_T_BROKEN]),
        (base, dict(base, repo="other/repo"), [_T_BROKEN]),
        (base, dict(base, revoked_ids=[]), [_T_BROKEN]),
        (base, dict(base, approver_pub=""), [_T_BROKEN]),
    )
    if (eval_anchors_diff(base, dict(base), receipt=rec, repo_name=_T_ORG) != []
            or not all([p.code for p in eval_anchors_diff(h, c, receipt=rec, repo_name=c["repo"])] == exp for h, c, exp in bad_diffs)
            or is_revoked({"id": "a"}, "abc") is not None or is_revoked({"id": "r1"}, 123) is not None
            or [p.code for p in eval_hash_map({"a.py": {"sha": "x"}}, {}, receipt=rec, repo_name=_T_ORG, pub_b64="PUB")] != [_T_BROKEN]
            or [p.code for p in eval_hash_map({}, {"a.py": 123}, receipt=rec, repo_name=_T_ORG, pub_b64="PUB")] != [_T_BROKEN]
            or parse_iso(1e30) is not None or safe_int("bad", 0) is not None
            or safe_int(True, 0) is not None or safe_int(1.5, 0) is not None):
        return False
    pq_base, pq_tamper = dict(base, pq_pub="PQ_PUB"), dict(base, pq_pub="OTHER_PQ")
    rot_pay = {"id": "rec-rot", "repo": _T_ORG, "action": KEY_ROTATE_ACTION, "target_path": ANCHORS_FILE,
               "prev_sha256": anchor_keys_digest(pq_base), "target_sha256": anchor_keys_digest(pq_tamper),
               "expires_at": "2099-01-01T00:00:00+00:00"}
    dual_rot = _hybrid_dual_verify([])
    return (
        eval_anchors_diff(pq_base, pq_tamper, receipt={"payload": rot_pay, "sig": "s1", "pq_sig": "pqs1"},
                          repo_name=_T_ORG, verify_sig_fn=dual_rot) == []
        and [p.code for p in eval_anchors_diff(pq_base, pq_tamper, receipt={"payload": {**rot_pay, "delegation_id": "del-1"}, "sig": "s1", "pq_sig": "pqs1"},
                                               repo_name=_T_ORG, verify_sig_fn=dual_rot)] == ["approval.scope_mismatch"]
        and [p.code for p in eval_anchors_diff(pq_base, pq_tamper, receipt=rec, repo_name=_T_ORG)] == [req]
        and [p.code for p in eval_anchors_diff(pq_base, base, receipt=rec, repo_name=_T_ORG)] == [req]
    )


def _selftest_hybrid_pq():
    r_pay = {"id": "rec-pq", "repo": _T_ORG, "action": FILE_EDIT_ACTION, "target_path": _KNOBS_JSON,
             "prev_sha256": "a", "target_sha256": "b", "expires_at": "2099-01-01T00:00:00+00:00"}
    flat_single, flat_hybrid = {**r_pay, "sig": "s1"}, {**r_pay, "sig": "s1", "pq_sig": "pqs1"}
    if canonical_payload(flat_single) != canonical_payload(flat_hybrid):
        return False
    seen_pubs: list[str] = []
    r_kw = {"repo_name": _T_ORG, "action": FILE_EDIT_ACTION, "target": _KNOBS_JSON,
            "prev_sha256": "a", "target_sha256": "b", "pub_b64": "PUB", "verify_sig_fn": _hybrid_dual_verify(seen_pubs)}
    if verify_receipt(flat_hybrid, **r_kw) != [] or seen_pubs != ["PUB"]:
        return False
    seen_pubs.clear()
    if verify_receipt(flat_hybrid, pq_pub="PQ_PUB", **r_kw) != [] or seen_pubs != ["PUB", "PQ_PUB"]:
        return False
    no_pqc = lambda _p, _s, pub: (True, None) if pub == "PUB" else (False, "crypto_unavailable")  # noqa: E731
    return (
        [p.code for p in verify_receipt(flat_single, pq_pub="PQ_PUB", **r_kw)] == ["approval.signature_invalid"]
        and [p.code for p in verify_receipt({**r_pay, "sig": "s1", "pq_sig": "wrong"}, pq_pub="PQ_PUB", **r_kw)] == ["approval.signature_invalid"]
        and [p.code for p in verify_receipt({**r_pay, "sig": "bad", "pq_sig": "pqs1"}, pq_pub="PQ_PUB", **r_kw)] == ["approval.signature_invalid"]
        and [p.code for p in verify_receipt({"payload": {**r_pay, "pq_sig": "pqs1"}, "sig": "s1"}, pq_pub="PQ_PUB", **r_kw)] == ["approval.signature_invalid"]
        and [p.code for p in verify_receipt(flat_single, pq_pub="PQ_PUB", **{**r_kw, "verify_sig_fn": no_pqc})] == ["approval.crypto_unavailable"]
    )


def _selftest_bundle_candidate_selection():
    base = {"repo": _T_ORG, "action": FILE_EDIT_ACTION, "target_path": _T_Q,
            "prev_sha256": "p_cur", "target_sha256": "t1", "expires_at": "2099-01-01T00:00:00+00:00", "sig": "ok"}
    bad_items = [
        {**base, "id": "wrong-repo", "repo": "other/r"},
        {**base, "id": "stale-prev", "prev_sha256": "p_old", "sig": "bad"},
        {**base, "id": "revoked", "sig": "ok"},
        {**base, "id": "expired", "expires_at": "2000-01-01T00:00:00+00:00"},
        {**base, "id": "bad-sig", "sig": "wrong"},
    ]
    kw = {"repo_name": _T_ORG, "action": FILE_EDIT_ACTION, "target": _T_Q,
          "prev_sha256": "p_cur", "target_sha256": "t1", "pub_b64": "PUB",
          "revoked_ids": ("revoked",), "verify_sig_fn": lambda _p, sig, _pub: (sig == "ok", None)}
    return (
        [p.code for p in verify_receipt({**base, "id": "wrong-act", "action": "seal.core"}, **kw)] == ["approval.scope_mismatch"]
        and verify_receipt({"receipts": [*bad_items, {**base, "id": "good"}]}, **kw) == []
        and [p.code for p in verify_receipt({"receipts": bad_items}, **kw)] == ["approval.revoked"]
        and [p.code for p in verify_receipt({"receipts": [bad_items[1]]}, **kw)] == ["approval.hash_mismatch"]
        and [p.code for p in verify_receipt({"receipts": [{**base, "id": "other-target", "target_path": _KNOBS_JSON}]}, **kw)] == ["approval.receipt_required"]
    )


def _fake_gh_entry(*, repo=DEFAULT_UPSTREAM_REPO, wf=DEFAULT_UPSTREAM_WORKFLOW, ref=DEFAULT_UPSTREAM_REF,
                   runner="github-hosted", digest="sealsha", ptype="https://slsa.dev/provenance/v1"):
    return {
        "verificationResult": {
            "signature": {"certificate": {
                "runnerEnvironment": runner,
                "sourceRepositoryURI": f"https://github.com/{repo}",
                "githubWorkflowRepository": repo,
                "sourceRepositoryRef": ref,
                "buildSignerURI": f"https://github.com/{wf}@{ref}",
                "subjectAlternativeName": f"https://github.com/{wf}@{ref}",
            }},
            "statement": {
                "predicateType": ptype,
                "subject": [{"name": _SEAL_TARGET, "digest": {"sha256": digest}}],
            },
        },
    }


def _selftest_attest_fail_closed():
    files = {_T_FILE: sha256_text("a")}
    seal_d = {"files": files, "tree_sha256": compute_tree_sha(files)}
    good = lambda _s, _c: (True, [_fake_gh_entry(digest="sealsha")])  # noqa: E731
    no_ptype = _fake_gh_entry(digest="sealsha")
    no_ptype["verificationResult"]["statement"].pop("predicateType", None)
    bad_digest = _fake_gh_entry(digest="sealsha")
    bad_digest["verificationResult"]["statement"]["subject"][0]["digest"] = "not-a-dict"
    fb_repo = _fake_gh_entry(digest="sealsha")
    fb_repo["verificationResult"]["signature"]["certificate"].pop("sourceRepositoryURI", None)
    fb_repo["verificationResult"]["signature"]["certificate"].pop("buildSignerURI", None)
    empty_repo = _fake_gh_entry(digest="sealsha")
    empty_repo["verificationResult"]["signature"]["certificate"]["sourceRepositoryURI"] = ""
    http_repo = _fake_gh_entry(digest="sealsha")
    http_repo["verificationResult"]["signature"]["certificate"]["sourceRepositoryURI"] = f"http://github.com/{DEFAULT_UPSTREAM_REPO}"
    empty_signer = _fake_gh_entry(digest="sealsha")
    empty_signer["verificationResult"]["signature"]["certificate"]["buildSignerURI"] = ""
    checks: tuple = (
        (seal_d, good, "sealsha", []),
        (seal_d, lambda *_a: (True, [fb_repo]), "sealsha", []),
        (seal_d, None, None, ["approval.crypto_unavailable"]),
        (dict(seal_d, tree_sha256="bad"), good, "sealsha", ["approval.hash_mismatch"]),
        (seal_d, lambda *_a: (True, [_fake_gh_entry(digest="other")]), "sealsha", ["approval.hash_mismatch"]),
        (seal_d, lambda *_a: (True, [_fake_gh_entry(runner="self-hosted")]), "sealsha", ["approval.scope_mismatch"]),
        (seal_d, lambda *_a: (True, [_fake_gh_entry(repo="attacker/repo")]), "sealsha", ["approval.scope_mismatch"]),
        (seal_d, lambda *_a: (True, [empty_repo]), "sealsha", ["approval.scope_mismatch"]),
        (seal_d, lambda *_a: (True, [http_repo]), "sealsha", ["approval.scope_mismatch"]),
        (seal_d, lambda *_a: (True, [empty_signer]), "sealsha", ["approval.scope_mismatch"]),
        (seal_d, lambda *_a: (True, [_fake_gh_entry(wf="attacker/repo/.github/workflows/evil.yml")]), "sealsha", ["approval.scope_mismatch"]),
        (seal_d, lambda *_a: (True, [_fake_gh_entry(ref="refs/heads/feature")]), "sealsha", ["approval.scope_mismatch"]),
        (seal_d, lambda *_a: (True, [no_ptype]), "sealsha", ["approval.scope_mismatch"]),
        (seal_d, lambda *_a: (True, [bad_digest]), "sealsha", ["approval.hash_mismatch"]),
        (seal_d, lambda *_a: (False, "attestation_missing"), "sealsha", ["approval.receipt_required"]),
    )
    return (
        all([p.code for p in verify_suite_attestation(sd, verify_attest_fn=fn, seal_sha256=sha)] == exp
            for sd, fn, sha, exp in checks)
        and not _repo_matches(f"https://evil.com/{DEFAULT_UPSTREAM_REPO}", DEFAULT_UPSTREAM_REPO)
        and not _workflow_matches(f"http://github.com/{DEFAULT_UPSTREAM_WORKFLOW}@{DEFAULT_UPSTREAM_REF}",
                                  DEFAULT_UPSTREAM_WORKFLOW, DEFAULT_UPSTREAM_REF)
    )


def _cases():
    return [
        ("★ trust_core.seal_and_receipt", _selftest_seal_and_receipt),
        ("★ trust_core.attest_fail_closed", _selftest_attest_fail_closed),
        ("★ trust_core.bundle_candidate_selection", _selftest_bundle_candidate_selection),
        ("★ trust_core.anchors_head_integrity", _selftest_anchors_integrity),
        ("★ trust_core.hybrid_pq_dual_sig", _selftest_hybrid_pq),
    ]


if __name__ == "__main__":
    raise SystemExit(main_selftest_or(
        sys.argv[1:], M("seal.title"), _cases, lambda _a: fatal(M("trust.unknown_command"))))
