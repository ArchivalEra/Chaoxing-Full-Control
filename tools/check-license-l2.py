#!/usr/bin/env python3
"""License Distribution Contract l2 validator (L1-L8, fail-closed, zero waivers).

Zero third-party dependencies, zero network calls.
Requires `licenses.json` with `"schema": "l2.2"` (or backward-compatible `"l2.1"`):
  - `--base DIR` strictly requires `DIR/licenses.json` (forbids `rights.json`).
  - Closed root & component key whitelists (patch/diff provenance stays in git).
  - Immutable Corresponding Source URLs required for ORT `copyleft`/`copyleft-limited`
    licenses (`--profile rolling` requires 40- or 64-hex commit SHA URLs).
  - Non-public-domain components require `localLicense` (`font` also requires `copyright`).
  - L8 offline SPDX vocabulary + ORT ScanCode-backed `license-classifications.yml` +
    OSADL `matrixseq.json` compatibility matrix (ZERO waivers / ZERO resolutions):
      Any OSADL `Check dependency`, `No`, `Unknown`, forbidden ORT category
      (`non-commercial`/`commercial`/`free-restricted`/`proprietary-free`/`source-available`/
      `unknown`/`unstated-license`), `CC-BY-SA` in code/`-NC`/`-ND`, or `LicenseRef-*` fails `FATAL`.

Usage:
  python3 tools/check-license-l2.py <licenses.json> [--base DIR] [--profile default|rolling]
  python3 tools/check-license-l2.py --base DIR [--profile default|rolling]
  python3 tools/check-license-l2.py --selftest
"""
from __future__ import annotations

import functools
import json
import os
import re
import shutil
import sys
import tempfile
from urllib.parse import urlsplit

SCHEMA_ID = "l2.2"
VALID_SCHEMAS = ("l2.1", "l2.2")
DEFAULT_LICENSE_MANIFEST = "licenses.json"
LEGACY_RIGHTS_MANIFEST = "rights.json"
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(TOOLS_DIR, "data")
ORT_CLASSIFICATIONS_PATH = os.path.join(TOOLS_DIR, "ort", "license-classifications.yml")
ORT_FORBIDDEN_CATS = frozenset({
    "commercial", "non-commercial", "free-restricted", "proprietary-free",
    "source-available", "generic", "unknown", "unstated-license",
})
SPDX_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+-]*$")
LICENSE_REF = re.compile(r"LicenseRef-[A-Za-z0-9._-]{1,}$")
COPYLEFT_FAMILIES = ("AGPL", "GPL", "LGPL", "MPL")
SOURCE_REQUIRED_CATS = frozenset({"copyleft", "copyleft-limited"})
L2_ROOT_KEYS = frozenset({
    "schema", "name", "version", "copyright", "license",
    "licenseUrl", "localLicense", "source", "components",
})
L2_COMP_KEYS = frozenset({
    "name", "version", "copyright", "license", "licenseUrl", "localLicense", "source", "kind",
})
VALID_COMPONENT_KINDS = ("code", "data", "font", "media")
VALID_PROFILES = ("default", "rolling")
_FONT_LICENSES = frozenset({"OFL-1.1", "OFL-1.1-RFN", "OFL-1.1-no-RFN"})
_PUBLIC_DOMAIN_EXEMPT = frozenset({"CC0-1.0", "PDDL-1.0", "Unlicense", "0BSD"})
_MUTABLE_SOURCE_RE = re.compile(
    r"(?:/tree/(?:main|master|HEAD)(?:/|$)"
    r"|/blob/(?:main|master|HEAD)/"
    r"|/heads/(?:main|master|HEAD)(?:/|$)"
    r"|/archive/refs/heads/"
    r"|/archive/(?:main|master)\.)",
    re.IGNORECASE,
)
_IMMUTABLE_SOURCE_PATH_RE = re.compile(
    r"(?:/tree/[^/]+"
    r"|/releases/tag/[^/]+"
    r"|/releases/download/[^/]+/[^/]+"
    r"|/commits?/[^/]+"
    r"|/-/(?:tree|tags|commits?)/[^/]+"
    r"|/src/(?:tag|commit)/[^/]+"
    r"|/archive/refs/tags/[^/]+"
    r"|/tags?/[^/]+"
    r"|\.(?:tar\.gz|tgz|tar\.xz|tar\.zst|tar\.bz2|zip)$)",
    re.IGNORECASE,
)
_COMMIT_SHA_PATH_RE = re.compile(
    r"(?:/(?:tree|blob|commits?|src/commit)/(?:[0-9a-f]{40}|[0-9a-f]{64})(?:/|$)"
    r"|/archive/(?:[0-9a-f]{40}|[0-9a-f]{64})\.(?:tar\.gz|tgz|zip)$)",
    re.IGNORECASE,
)
_COMMIT_SHA_QUERY_RE = re.compile(
    r"(?:^|&)(?:rev|commit)=(?:[0-9a-f]{40}|[0-9a-f]{64})(?:&|$)",
    re.IGNORECASE,
)
_IMMUTABLE_QUERY_RE = re.compile(r"(?:^|&)(?:rev|tag|id|commit|version)=[^&]+", re.IGNORECASE)
_PERMISSIVE_DATA_LICS = frozenset({"CC-BY-4.0", "CC-BY-3.0", "ODC-By-1.0"})
_UNIVERSAL_DATA_LICS = frozenset({"CC0-1.0", "PDDL-1.0", "Unlicense"})
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
EXIT_OK, EXIT_RED, EXIT_FATAL = 0, 1, 2


def _parse_ort_classifications(path):
    """Parse `- id:` / `categories:` blocks from ORT `license-classifications.yml` without PyYAML."""
    cats_by_id = {}
    cur_id, in_cats = None, False
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.rstrip("\r\n")
            if line.startswith("- id: "):
                cur_id = line[6:].strip().strip('"').strip("'")
                cats_by_id[cur_id] = set()
                in_cats = False
            elif cur_id is not None and line.strip() == "categories:":
                in_cats = True
            elif in_cats and line.startswith("  - "):
                cats_by_id[cur_id].add(line.strip()[2:].strip().strip('"').strip("'"))
            elif line and not line.startswith(" "):
                in_cats = False
    return {k: frozenset(v) for k, v in cats_by_id.items()}


@functools.lru_cache(maxsize=1)
def _load_license_data():
    with open(os.path.join(DATA_DIR, "spdx-licenses.json"), encoding="utf-8") as fh:
        spdx_doc = json.load(fh)
    with open(os.path.join(DATA_DIR, "spdx-exceptions.json"), encoding="utf-8") as fh:
        exc_doc = json.load(fh)
    with open(os.path.join(DATA_DIR, "matrixseq.json"), encoding="utf-8") as fh:
        mat_doc = json.load(fh)
    spdx_ids = frozenset(x["licenseId"] for x in spdx_doc["licenses"])
    exc_ids = frozenset(x["licenseExceptionId"] for x in exc_doc["exceptions"])
    matrix = {
        row["name"]: {c["name"]: c["compatibility"] for c in row["compatibilities"]}
        for row in mat_doc["licenses"]
    }
    ort_cats = _parse_ort_classifications(ORT_CLASSIFICATIONS_PATH)
    return spdx_ids, exc_ids, matrix, ort_cats


def _tokenize_spdx(expr):
    if not isinstance(expr, str) or not expr.strip():
        return None
    if expr != expr.strip() or any(bad in expr for bad in ("  ", "\t", "\n")):
        return None
    toks = re.findall(r"[()]|[^\s()]+", expr)
    return toks or None


def _valid_with(toks, i):
    if i < 1 or i + 1 >= len(toks):
        return False
    ops = ("(", ")", "AND", "OR", "WITH")
    if toks[i - 1] in ops or toks[i + 1] in ops:
        return False
    return not (i + 2 < len(toks) and toks[i + 2] == "WITH")


def _valid_spdx_operand(tok):
    if tok.lower() in ("and", "or", "with"):
        return False
    if tok.startswith("LicenseRef-"):
        return bool(LICENSE_REF.match(tok))
    if not SPDX_TOKEN.match(tok):
        return False
    return "-AND-" not in tok and "-OR-" not in tok and not tok.endswith(("-AND", "-OR"))


def _step_spdx(toks, i, depth, expect_operand):
    tok = toks[i]
    if tok == "(":
        return (depth + 1, True) if expect_operand else None
    if tok == ")":
        return (depth - 1, False) if not expect_operand and depth > 0 else None
    if tok in ("AND", "OR", "WITH"):
        if expect_operand or (tok == "WITH" and not _valid_with(toks, i)):
            return None
        return (depth, True)
    if not expect_operand or not _valid_spdx_operand(tok):
        return None
    return (depth, False)


def parse_spdx(expr):
    """Validate SPDX expression grammar; return token list or None."""
    toks = _tokenize_spdx(expr)
    if not toks:
        return None
    state = (0, True)
    for i in range(len(toks)):
        state = _step_spdx(toks, i, *state)
        if state is None:
            return None
    depth, expect_operand = state
    return toks if depth == 0 and not expect_operand else None


def _parse_ast_atom(toks, pos):
    if toks[pos] == "(":
        node, nxt = _parse_ast_expr(toks, pos + 1)
        return node, nxt + 1
    lic = toks[pos]
    if pos + 2 < len(toks) and toks[pos + 1] == "WITH":
        return ("ATOM", lic, toks[pos + 2]), pos + 3
    return ("ATOM", lic, None), pos + 1


def _parse_ast_expr(toks, pos=0):
    left, pos = _parse_ast_atom(toks, pos)
    while pos < len(toks) and toks[pos] in ("AND", "OR"):
        op = toks[pos]
        right, pos = _parse_ast_atom(toks, pos + 1)
        left = (op, left, right)
    return left, pos


def _check_spdx_vocab_toks(toks, label, ok):
    spdx_ids, exc_ids, _, ort_cats = _load_license_data()
    for i, tok in enumerate(toks):
        if tok in ("(", ")", "AND", "OR", "WITH"):
            continue
        if i > 0 and toks[i - 1] == "WITH":
            if tok not in exc_ids:
                ok(f"L8 FATAL {label} unknown SPDX exception", tok, False, "not in pinned spdx-exceptions")
                return False
            continue
        if tok not in spdx_ids:
            ok(f"L8 FATAL {label} unknown SPDX ID (zero waivers)", tok, False,
               "unknown SPDX identifier or LicenseRef-* forbidden under zero-waiver policy")
            return False
        cats = ort_cats.get(tok, frozenset())
        bad_cats = sorted(cats & ORT_FORBIDDEN_CATS)
        if bad_cats:
            ok(f"L8 FATAL {label} ORT forbidden category", f"{tok} ({', '.join(bad_cats)})", False,
               "classified as non-free/restricted/unknown in ORT license-classifications.yml")
            return False
    return True


def _compat_cc(root_id, comp_id, kind):
    if "-NC" in comp_id or "-ND" in comp_id:
        return False, f"FATAL {comp_id} (non-commercial/no-derivatives) forbidden"
    if comp_id.startswith("CC-BY-SA-"):
        if kind == "media" or root_id == comp_id:
            return True, ""
        return False, f"FATAL {comp_id} cannot combine into {root_id}"
    if comp_id in _PERMISSIVE_DATA_LICS:
        if kind in ("data", "media"):
            return True, ""
        return False, f"FATAL {comp_id} requires kind='data' or 'media' for non-code assets"
    return None, ""


def _atom_ort_cats(atom, ort_cats):
    lic, exc = atom[1], atom[2]
    if exc and f"{lic} WITH {exc}" in ort_cats:
        return ort_cats[f"{lic} WITH {exc}"]
    return ort_cats.get(lic, frozenset())


def _compat_font(comp_id, comp_cats):
    if comp_id in _FONT_LICENSES or "public-domain" in comp_cats or "permissive" in comp_cats:
        return True, ""
    return False, f"FATAL font asset license {comp_id} must be OFL-1.1* or permissive/public-domain"


def _compat_matrix_or_ort(root_id, comp_id, root_cats, comp_cats, matrix):
    row = matrix.get(root_id)
    verdict = row.get(comp_id) if row is not None else None
    if verdict in ("Same", "Yes"):
        return True, ""
    if row is not None and verdict is not None:
        return False, f"FATAL OSADL rejects {root_id} <- {comp_id} ({verdict}, waivers banned)"
    if "public-domain" in comp_cats:
        return True, ""
    if "permissive" in comp_cats and "public-domain" not in root_cats:
        return True, ""
    return False, f"FATAL OSADL+ORT rejects {root_id} <- {comp_id} (outside OSADL and not safe permissive/PD in ORT)"


def _compat_osadl_atom(root_atom, comp_atom, kind, matrix, ort_cats):
    root_id, comp_id = root_atom[1], comp_atom[1]
    comp_cats = _atom_ort_cats(comp_atom, ort_cats)
    root_cats = _atom_ort_cats(root_atom, ort_cats)
    if bad := sorted(comp_cats & ORT_FORBIDDEN_CATS):
        return False, f"FATAL ORT forbids {comp_id} ({', '.join(bad)})"
    if comp_id in _UNIVERSAL_DATA_LICS:
        return True, ""
    if kind == "font":
        return _compat_font(comp_id, comp_cats)
    if comp_id.startswith("CC-") and (cc_res := _compat_cc(root_id, comp_id, kind))[0] is not None:
        return cc_res
    return _compat_matrix_or_ort(root_id, comp_id, root_cats, comp_cats, matrix)


def _compat_ast(root_ast, comp_ast, kind, matrix, ort_cats):
    if comp_ast[0] == "AND":
        ok1, w1 = _compat_ast(root_ast, comp_ast[1], kind, matrix, ort_cats)
        return (ok1, w1) if not ok1 else _compat_ast(root_ast, comp_ast[2], kind, matrix, ort_cats)
    if comp_ast[0] == "OR":
        ok1, _ = _compat_ast(root_ast, comp_ast[1], kind, matrix, ort_cats)
        return (True, "") if ok1 else _compat_ast(root_ast, comp_ast[2], kind, matrix, ort_cats)
    if root_ast[0] == "AND":
        ok1, _ = _compat_ast(root_ast[1], comp_ast, kind, matrix, ort_cats)
        return (True, "") if ok1 else _compat_ast(root_ast[2], comp_ast, kind, matrix, ort_cats)
    if root_ast[0] == "OR":
        ok1, w1 = _compat_ast(root_ast[1], comp_ast, kind, matrix, ort_cats)
        return (ok1, w1) if not ok1 else _compat_ast(root_ast[2], comp_ast, kind, matrix, ort_cats)
    return _compat_osadl_atom(root_ast, comp_ast, kind, matrix, ort_cats)


def is_https_url(val):
    """Return True iff `val` is a non-empty `https://` URL with host and non-whitespace."""
    if not isinstance(val, str) or val != val.strip() or not val.startswith("https://"):
        return False
    if any(ch.isspace() for ch in val):
        return False
    parts = urlsplit(val)
    return parts.scheme == "https" and bool(parts.netloc)


def is_immutable_source_url(val, require_commit=False):
    """L3: return True iff `val` is an `https://` URL pinned to an immutable ref/commit."""
    if not is_https_url(val):
        return False
    parts = urlsplit(val)
    path = parts.path or ""
    if not path or path == "/" or _MUTABLE_SOURCE_RE.search(path):
        return False
    if require_commit:
        return bool(_COMMIT_SHA_PATH_RE.search(path) or _COMMIT_SHA_QUERY_RE.search(parts.query or ""))
    return bool(_IMMUTABLE_SOURCE_PATH_RE.search(path) or _IMMUTABLE_QUERY_RE.search(parts.query or ""))


def is_safe_relpath(val):
    """Return True iff `val` is a safe relative path within an artifact tree."""
    if not isinstance(val, str) or not val or val != val.strip():
        return False
    if val.startswith("/") or "\\" in val or "://" in val or "\x00" in val:
        return False
    parts = val.split("/")
    return all(part not in ("", ".", "..") for part in parts)


def _atom_requires_source(atom, kind, ort_cats):
    lic = atom[1]
    if kind == "font" and lic in _FONT_LICENSES:
        return False
    if kind in ("data", "media") and lic.startswith("CC-"):
        return False
    cats = _atom_ort_cats(atom, ort_cats)
    if cats & SOURCE_REQUIRED_CATS:
        return True
    up = lic.upper()
    return any(up == fam or up.startswith(fam + "-") for fam in COPYLEFT_FAMILIES)


def _ast_requires_source(node, kind, ort_cats, root_ast=None, matrix=None):
    op = node[0]
    if op == "ATOM":
        return _atom_requires_source(node, kind, ort_cats)
    if op == "AND":
        return (_ast_requires_source(node[1], kind, ort_cats, root_ast, matrix)
                or _ast_requires_source(node[2], kind, ort_cats, root_ast, matrix))
    # OR: only compatible branches count when root_ast is known; otherwise require all branches
    l_ok = root_ast is None or _compat_ast(root_ast, node[1], kind, matrix, ort_cats)[0]
    r_ok = root_ast is None or _compat_ast(root_ast, node[2], kind, matrix, ort_cats)[0]
    branches = [b for b, ok_b in ((node[1], l_ok), (node[2], r_ok)) if ok_b] or [node[1], node[2]]
    return all(_ast_requires_source(b, kind, ort_cats, root_ast, matrix) for b in branches)


def requires_source(tokens, kind="code", root_toks=None):
    """Return True iff SPDX AST requires corresponding source under ORT copyleft categories."""
    if not tokens:
        return False
    _, _, matrix, ort_cats = _load_license_data()
    ast_node, _ = _parse_ast_expr(tokens)
    root_ast = _parse_ast_expr(root_toks)[0] if root_toks else None
    return _ast_requires_source(ast_node, kind, ort_cats, root_ast, matrix)


def _is_public_domain_ast(node, ort_cats):
    op = node[0]
    if op == "ATOM":
        return node[1] in _PUBLIC_DOMAIN_EXEMPT or "public-domain" in _atom_ort_cats(node, ort_cats)
    if op == "AND":
        return _is_public_domain_ast(node[1], ort_cats) and _is_public_domain_ast(node[2], ort_cats)
    return _is_public_domain_ast(node[1], ort_cats) or _is_public_domain_ast(node[2], ort_cats)


def _requires_local_license(tokens, kind, ort_cats):
    if kind == "font":
        return True
    if not tokens:
        return False
    ast_node, _ = _parse_ast_expr(tokens)
    return not _is_public_domain_ast(ast_node, ort_cats)


def _is_trimmed_str(val, no_ws=False):
    if not isinstance(val, str) or not val.strip() or val != val.strip():
        return False
    return not (no_ws and any(ch.isspace() for ch in val))


def _verify_base_file(base_dir, relpath, label, ok):
    """L5: verify `relpath` exists inside `base_dir` as a non-empty non-symlink file."""
    base_real = os.path.realpath(base_dir)
    if not os.path.isdir(base_real):
        ok(f"L5 {label} base dir exists", str(base_dir), False, "artifact base directory missing")
        return None
    cur = base_real
    parts = relpath.split("/")
    for idx, seg in enumerate(parts):
        cur = os.path.join(cur, seg)
        if os.path.islink(cur):
            ok(f"L5 {label} no symlink", relpath, False, "symlink escape is forbidden")
            return None
        if idx < len(parts) - 1 and not os.path.isdir(cur):
            ok(f"L5 {label} parent dir exists", relpath, False, "missing file in artifact tree")
            return None
    target_real = os.path.realpath(cur)
    try:
        inside = os.path.commonpath((base_real, target_real)) == base_real
    except ValueError:
        inside = False
    if not inside:
        ok(f"L5 {label} inside base", relpath, False, "path escapes artifact root")
        return None
    is_file = os.path.isfile(target_real)
    ok(f"L5 {label} file exists", relpath, is_file, "co-distributed file missing from artifact tree")
    if is_file:
        size = os.path.getsize(target_real)
        ok(f"L5 {label} non-empty", f"{relpath} ({size} B)", size > 0,
           "co-distributed file must not be empty")
        return target_real if size > 0 else None
    return None


def _check_closed_keys(obj, allowed, prefix, rule, ok):
    extra = sorted(set(obj) - allowed)
    if extra:
        ok(f"{rule} closed {prefix} schema", ", ".join(extra[:4]), False,
           f"unknown key(s) forbidden in {prefix} (patch/diff details stay in source git/patches)")


def _check_root(doc, base_dir, ok):
    _check_closed_keys(doc, L2_ROOT_KEYS, "l2 root", "L1", ok)
    for key, no_ws in (("name", False), ("version", True)):
        val = doc.get(key)
        ok(f"L6 {key} valid", repr(val)[:40], _is_trimmed_str(val, no_ws=no_ws),
           f"l2 requires explicit non-empty {key}")
    if "copyright" in doc:
        cp = doc.get("copyright")
        ok("L6 copyright non-empty", repr(cp)[:40], _is_trimmed_str(cp), "copyright must be non-empty str")

    lid = doc.get("license")
    toks = parse_spdx(lid) if isinstance(lid, str) else None
    ok("L2 license is non-empty SPDX str", repr(lid)[:40], isinstance(lid, str) and toks is not None,
       "l2 license must be an SPDX string")
    if toks is not None:
        _check_spdx_vocab_toks(toks, "root.license", ok)
    lurl = doc.get("licenseUrl")
    ok("L2 licenseUrl is https://", repr(lurl)[:60], is_https_url(lurl), "l2 requires https:// licenseUrl")
    lfile = doc.get("localLicense")
    safe_file = is_safe_relpath(lfile)
    ok("L2 localLicense is safe relative path", repr(lfile)[:60], safe_file,
       "l2 requires explicit relative localLicense path")
    if base_dir is not None and safe_file:
        _verify_base_file(base_dir, lfile, "localLicense", ok)
    return toks, (lfile if safe_file else None)


def _check_source_value(src, copyleft, rule, prefix, ok, require_commit=False):
    if copyleft:
        msg = ("copyleft rolling source must pin a 40- or 64-hex commit SHA https:// URL"
               if require_commit else
               "copyleft source must pin an immutable https:// tag, commit, or archive")
        ok(f"{rule} {prefix} copyleft requires immutable https:// source", repr(src)[:60],
           is_immutable_source_url(src, require_commit=require_commit), msg)
        return
    if src is not None:
        ok(f"{rule} {prefix} source is non-branch https:// str", repr(src)[:60],
           is_https_url(src) and not _MUTABLE_SOURCE_RE.search(src),
           "source must be https:// without mutable branch ref")


def _check_notice_copyright(notice_real, cp, label, ok):
    try:
        with open(notice_real, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError as exc:
        ok(f"L7 {label} notice readable", str(exc), False)
        return
    ok(f"L7 {label} copyright in notice", cp[:40], cp in text,
       "localLicense notice text must contain declared copyright")


def _check_comp_meta(item, prefix, ok):
    if "version" in item:
        ver = item.get("version")
        ok(f"L7 {prefix}.version valid", repr(ver)[:40], _is_trimmed_str(ver, no_ws=True),
           "component version must be trimmed str without whitespace")
    if "copyright" not in item:
        return None
    cp = item.get("copyright")
    valid = _is_trimmed_str(cp)
    ok(f"L7 {prefix}.copyright non-empty", repr(cp)[:40], valid, "component copyright must be non-empty str")
    return cp if valid else None


def _check_comp_compat(root_toks, comp_toks, item, slug, ok):
    prefix = f"components.{slug}"
    kind = item.get("kind", "code")
    ok(f"L4 {prefix}.kind valid", repr(kind), kind in VALID_COMPONENT_KINDS,
       "component kind must be 'code', 'data', 'font', or 'media'")
    if root_toks is None or comp_toks is None or kind not in VALID_COMPONENT_KINDS:
        return
    if not _check_spdx_vocab_toks(comp_toks, f"{prefix}.license", ok):
        return
    _, _, matrix, ort_cats = _load_license_data()
    root_ast, _ = _parse_ast_expr(root_toks)
    comp_ast, _ = _parse_ast_expr(comp_toks)
    compat, why = _compat_ast(root_ast, comp_ast, kind, matrix, ort_cats)
    ok(f"L8 {prefix} compatible with root", f"{' '.join(comp_toks)} ({kind})", compat, why)


def _check_comp_local_license(item, comp_toks, cp, ctx, prefix, ok):
    base_dir, root_lfile, _root_toks, _require_commit = ctx
    kind = item.get("kind", "code")
    if kind == "font" and cp is None:
        ok(f"L4 {prefix}.copyright required for font", repr(item.get("copyright")), False,
           "font components must declare non-empty copyright")
    _, _, _, ort_cats = _load_license_data()
    need_local = _requires_local_license(comp_toks, kind, ort_cats)
    if "localLicense" not in item:
        if need_local:
            ok(f"L4 {prefix}.localLicense required", repr(item.get("license"))[:40], False,
               "non-public-domain components must declare localLicense")
        return
    lpath = item.get("localLicense")
    safe_l = is_safe_relpath(lpath)
    ok(f"L4 {prefix}.localLicense safe relative path", repr(lpath)[:60], safe_l)
    if base_dir is not None and safe_l:
        n_real = _verify_base_file(base_dir, lpath, f"{prefix}.localLicense", ok)
        if n_real is not None and cp is not None and lpath != root_lfile:
            _check_notice_copyright(n_real, cp, prefix, ok)


def _check_one_component(slug, item, ctx, ok):
    _base_dir, _root_lfile, root_toks, require_commit = ctx
    prefix = f"components.{slug}"
    if not isinstance(item, dict):
        ok(f"L4 {prefix} is object", type(item).__name__, False)
        return
    _check_closed_keys(item, L2_COMP_KEYS, prefix, "L4", ok)
    ok(f"L4 {prefix}.name valid", repr(item.get("name"))[:40], _is_trimmed_str(item.get("name")),
       "l2 component requires explicit non-empty name")
    lic = item.get("license")
    comp_toks = parse_spdx(lic) if isinstance(lic, str) else None
    ok(f"L4 {prefix}.license valid SPDX", repr(lic)[:40], isinstance(lic, str) and comp_toks is not None,
       "l2 component license must be an SPDX string")
    if "licenseUrl" in item:
        ok(f"L4 {prefix}.licenseUrl is https://", repr(item.get("licenseUrl"))[:60],
           is_https_url(item.get("licenseUrl")))
    kind = item.get("kind", "code")
    need_src = requires_source(comp_toks, kind=kind, root_toks=root_toks)
    _check_source_value(item.get("source"), need_src, "L3", prefix, ok, require_commit=require_commit)
    _check_comp_compat(root_toks, comp_toks, item, slug, ok)
    cp = _check_comp_meta(item, prefix, ok)
    _check_comp_local_license(item, comp_toks, cp, ctx, prefix, ok)


def _check_components(doc, ctx, ok):
    comps = doc.get("components")
    if comps is None:
        return
    if not isinstance(comps, dict):
        ok("L4 components is object map", type(comps).__name__, False,
           "l2 components must be a JSON object keyed by slug")
        return
    for slug, item in comps.items():
        if not _is_trimmed_str(slug, no_ws=True):
            ok("L4 component slug valid", repr(slug)[:40], False,
               "component key must be non-empty trimmed slug")
            continue
        _check_one_component(slug, item, ctx, ok)


def iter_local_license_files(doc):
    """Return explicit local license/notice paths declared in an `l2.2`/`l2.1` manifest."""
    if not isinstance(doc, dict) or doc.get("schema") not in VALID_SCHEMAS:
        return set()
    files = {lf} if isinstance((lf := doc.get("localLicense")), str) else set()
    comps = doc.get("components")
    if isinstance(comps, dict):
        files.update(
            val for item in comps.values()
            if isinstance(item, dict) and isinstance((val := item.get("localLicense")), str)
        )
    return files


def check(doc, base_dir=None, profile="default"):
    """Validate `doc` strictly against `l2` invariants L1-L8 (zero waivers); return `(results, problems)`."""
    results = []
    problems = []

    def ok(label, detail, cond, why=None):
        results.append((label, detail, bool(cond)))
        if not cond:
            problems.append(f"{label}: {detail}" + (f" -- {why}" if why else ""))

    if profile not in VALID_PROFILES:
        ok("L1 profile valid", repr(profile), False, f"profile must be one of {VALID_PROFILES}")
        return results, problems
    if not isinstance(doc, dict):
        ok("L1 root is object", type(doc).__name__, False, "licenses.json root must be a JSON object")
        return results, problems

    require_commit = profile == "rolling"
    schema = doc.get("schema")
    ok(f"L1 schema in {VALID_SCHEMAS!r}", repr(schema), schema in VALID_SCHEMAS,
       f"schema must be {SCHEMA_ID!r} or 'l2.1' (legacy l2/l1.1/l1.0 rejected without silent downgrade)")
    toks, root_lfile = _check_root(doc, base_dir, ok)
    _check_source_value(doc.get("source"), requires_source(toks), "L3", "root", ok,
                        require_commit=require_commit)
    _check_components(doc, (base_dir, root_lfile, toks, require_commit), ok)
    return results, problems


def _good_polymath_l2():
    """Five-green + one conditional GPL-3.0 fixture; `clean=True` uses pure-green LGPL-3.0/MIT."""
    tag_root = "https://github.com/example-org/polymath-studio/tree/v2.4.0"
    return {
        "schema": "l2.2",
        "name": "polymath-studio",
        "version": "2.4.0",
        "license": "AGPL-3.0-or-later",
        "licenseUrl": "https://spdx.org/licenses/AGPL-3.0-or-later.html",
        "localLicense": "LICENSE",
        "source": tag_root,
        "components": {
            "agpl-workbench": {
                "name": "AGPL Workbench",
                "version": "1.8.2+polymath.3",
                "license": "AGPL-3.0-or-later",
                "licenseUrl": "https://spdx.org/licenses/AGPL-3.0-or-later.html",
                "localLicense": "THIRD_PARTY_LICENSES.txt",
                "copyright": "Copyright (C) 2021-2026 Upstream Workbench Authors; Modified 2026",
                "source": f"{tag_root}/third_party/agpl-workbench",
            },
            "fast-linalg": {
                "name": "Fast-LinAlg",
                "version": "3.4.1+polymath.2",
                "license": "MPL-2.0",
                "licenseUrl": "https://spdx.org/licenses/MPL-2.0.html",
                "localLicense": "THIRD_PARTY_LICENSES.txt",
                "copyright": "Copyright (c) 2019-2025 Fast-LinAlg Project; Modified 2026",
                "source": f"{tag_root}/third_party/fast-linalg",
            },
            "arrow-codec": {
                "name": "Arrow Codec",
                "version": "15.0.0+polymath.1",
                "license": "Apache-2.0",
                "licenseUrl": "https://spdx.org/licenses/Apache-2.0.html",
                "localLicense": "THIRD_PARTY_LICENSES.txt",
                "copyright": "Copyright 2016-2025 The Apache Software Foundation",
                "source": f"{tag_root}/third_party/arrow-codec",
            },
            "tiny-json": {
                "name": "tiny-json",
                "version": "0.9.4+polymath.1",
                "license": "MIT",
                "licenseUrl": "https://spdx.org/licenses/MIT.html",
                "localLicense": "THIRD_PARTY_LICENSES.txt",
                "copyright": "Copyright (c) 2020-2024 Tiny-JSON Maintainers",
                "source": f"{tag_root}/third_party/tiny-json",
            },
            "formula-assets": {
                "name": "Formula Icons & Physical Constants Dataset",
                "version": "2025.11+polymath.1",
                "kind": "data",
                "license": "CC-BY-4.0",
                "licenseUrl": "https://creativecommons.org/licenses/by/4.0/",
                "localLicense": "THIRD_PARTY_LICENSES.txt",
                "copyright": "Copyright (c) 2022-2025 Open Science Assets Collective (CC-BY-4.0)",
                "source": f"{tag_root}/third_party/formula-assets",
            },
        },
    }


def _selftest_l8_no_waiver(t):
    for mut, label in (
        (lambda d: d["components"]["tiny-json"].update(license="MIT-Custom-Typo"),
         "L8 FATAL unknown SPDX license ID"),
        (lambda d: d["components"]["tiny-json"].update(license="LicenseRef-Custom"),
         "L8 FATAL LicenseRef-* custom ID banned"),
        (lambda d: d["components"]["formula-assets"].update(license="CC-BY-SA-4.0"),
         "L8 FATAL CC-BY-SA-4.0 incompatible with AGPL-3.0-or-later"),
        (lambda d: d["components"]["formula-assets"].update(license="CC-BY-NC-4.0"),
         "L8 FATAL CC-BY-NC-4.0 incompatible with OSS"),
        (lambda d: d["components"]["formula-assets"].pop("kind"),
         "L8 FATAL CC-BY-4.0 without kind='data'"),
        (lambda d: d["components"]["tiny-json"].update(
            license="GPL-3.0-or-later", source="https://github.com/example-org/x/tree/v1"),
         "L8 FATAL OSADL Check dependency (AGPL <- GPL-3.0) banned without waivers"),
        (lambda d: d["components"]["tiny-json"].update(
            license="GPL-2.0-only", source="https://github.com/example-org/x/tree/v1"),
         "L8 FATAL GPL-2.0-only incompatible into AGPL-3.0-or-later"),
        (lambda d: d["components"]["fast-linalg"].update(license="MPL-2.0-no-copyleft-exception"),
         "L8 FATAL MPL-2.0 Exhibit B incompatible into AGPL-3.0-or-later"),
        (lambda d: d["components"]["tiny-json"].update(license="OFL-1.1"),
         "L8 FATAL OFL-1.1 copyleft-limited outside OSADL rejected cleanly"),
    ):
        d = _good_polymath_l2()
        mut(d)
        _, probs = check(d)
        t(f"reject ({label}) -> L8 FATAL", any("L8" in p and "FATAL" in p for p in probs))

    # ORT license-classifications.yml allows permissive / public-domain outside OSADL's 120 rows
    pd_doc = _good_polymath_l2()
    pd_doc["components"]["public-tbl"] = {
        "name": "Unicode Tables", "version": "15.0.0", "license": "Unicode-3.0",
        "localLicense": "THIRD_PARTY_LICENSES.txt",
        "copyright": "Copyright (c) Unicode",
    }
    _, p_ort_ok = check(pd_doc)
    t("L8 ORT permissive classification (Unicode-3.0 outside OSADL 120) -> pass", not p_ort_ok)

    # Web/rolling assets: font (OFL-1.1), media (CC-BY-SA-4.0), and PD exemption
    web_doc = _good_polymath_l2()
    web_doc["components"]["inter-font"] = {
        "name": "Inter Font", "version": "4.0", "kind": "font", "license": "OFL-1.1",
        "localLicense": "THIRD_PARTY_LICENSES.txt", "copyright": "Copyright 2020 The Inter Project Authors",
    }
    web_doc["components"]["hero-img"] = {
        "name": "Hero Diagram", "kind": "media", "license": "CC-BY-SA-4.0",
        "localLicense": "THIRD_PARTY_LICENSES.txt", "copyright": "Copyright 2026 Static Assets",
    }
    web_doc["components"]["cc0-tbl"] = {"name": "CC0 Constants", "kind": "data", "license": "CC0-1.0"}
    web_doc["components"]["zero-bsd"] = {"name": "0BSD Helper", "license": "0BSD"}
    web_doc["components"]["dual-mit-gpl"] = {
        "name": "Dual Licensed Lib", "license": "MIT OR GPL-2.0-only",
        "localLicense": "THIRD_PARTY_LICENSES.txt",
    }
    _, p_web_ok = check(web_doc)
    t("L4+L8 font OFL-1.1 + media CC-BY-SA + PD/0BSD no-localLicense + OR branch -> pass", not p_web_ok)


def _selftest_profiles_and_rules(t):
    for bad_mut, label, want in (
        (lambda d: d["components"].update(
            f={"name": "Inter", "kind": "font", "license": "OFL-1.1", "localLicense": "THIRD_PARTY_LICENSES.txt"}),
         "font missing copyright", "L4"),
        (lambda d: d["components"]["tiny-json"].pop("localLicense"),
         "MIT component omitting localLicense", "L4"),
        (lambda d: d["components"].update(
            epl={"name": "EPL Dep", "license": "EPL-2.0", "localLicense": "THIRD_PARTY_LICENSES.txt"}),
         "EPL-2.0 missing copyleft source", "L3"),
        (lambda d: d["components"].update(
            cddl={"name": "CDDL Dep", "license": "CDDL-1.0", "localLicense": "THIRD_PARTY_LICENSES.txt"}),
         "CDDL-1.0 missing copyleft source", "L3"),
        (lambda d: d["components"].update(
            eupl={"name": "EUPL Dep", "license": "EUPL-1.2", "localLicense": "THIRD_PARTY_LICENSES.txt"}),
         "EUPL-1.2 missing copyleft source", "L3"),
    ):
        d = _good_polymath_l2()
        bad_mut(d)
        _, probs = check(d)
        t(f"reject ({label}) -> {want}", any(want in p for p in probs))

    tag_doc = _good_polymath_l2()
    _, p_roll_tag = check(tag_doc, profile="rolling")
    t("rolling profile rejects movable git tag source -> L3", any("L3" in p for p in p_roll_tag))

    sha_root = "https://github.com/example-org/polymath-studio/commit/" + ("a" * 40)
    sha_doc = {
        "schema": "l2.2", "name": "web-app", "version": "2026.12.06+aaaaaaa",
        "license": "AGPL-3.0-or-later", "licenseUrl": "https://spdx.org/licenses/AGPL-3.0-or-later.html",
        "localLicense": "LICENSE", "source": sha_root,
        "components": {
            "inter": {
                "name": "Inter", "kind": "font", "license": "OFL-1.1",
                "localLicense": "licenses/THIRD_PARTY.txt", "copyright": "Copyright Inter Authors",
            },
        },
    }
    _, p_roll_ok = check(sha_doc, profile="rolling")
    t("rolling profile accepts 40-hex commit SHA source + font subpath -> pass", not p_roll_ok)

    sha256_doc = dict(sha_doc, source="https://github.com/example-org/polymath-studio/commit/" + ("b" * 64))
    _, p_roll_sha256_ok = check(sha256_doc, profile="rolling")
    t("rolling profile accepts 64-hex commit SHA (SHA-256) source -> pass", not p_roll_sha256_ok)

    sha256_q_doc = dict(sha_doc, source="https://git.example.org/polymath-studio?rev=" + ("b" * 64))
    _, p_roll_sha256_q_ok = check(sha256_q_doc, profile="rolling")
    t("rolling profile accepts 64-hex commit SHA query source -> pass", not p_roll_sha256_q_ok)

    sha_bad_doc = dict(sha_doc, source="https://github.com/example-org/polymath-studio/commit/" + ("c" * 48))
    _, p_roll_bad_len = check(sha_bad_doc, profile="rolling")
    t("rolling profile rejects non-40/64-hex commit SHA source -> L3", any("L3" in p for p in p_roll_bad_len))


def _selftest_l2_core(t):
    _, p_ok = check(_good_polymath_l2())
    t("valid strict l2.2 5-green-license polymath licenses.json (L1-L8) -> pass", not p_ok)
    compat_doc = _good_polymath_l2()
    compat_doc["schema"] = "l2.1"
    _, p_compat = check(compat_doc)
    t("backward-compatible l2.1 schema accepted under l2.2 validator -> pass", not p_compat)

    for mut, label, want in (
        (lambda d: d.pop("schema"), "missing schema", "L1"),
        (lambda d: d.update(schema="l2"), "old l2 rejected (no silent downgrade)", "L1"),
        (lambda d: d.update(schema="l1.1"), "old l1.1 rejected (no silent downgrade)", "L1"),
        (lambda d: d.update(schema="l1.0"), "old l1.0 rejected (no silent downgrade)", "L1"),
        (lambda d: d.pop("name"), "missing name", "L6"),
        (lambda d: d.update(name="  "), "blank name", "L6"),
        (lambda d: d.pop("version"), "missing version", "L6"),
        (lambda d: d.update(version="2.4 0"), "whitespace in version", "L6"),
        (lambda d: d.update(copyright=""), "empty copyright", "L6"),
        (lambda d: d.pop("localLicense"), "omitted localLicense", "L2"),
        (lambda d: d.pop("licenseUrl"), "missing licenseUrl", "L2"),
        (lambda d: d.update(license={"id": "MIT", "url": "https://x.y/m", "file": "LICENSE"}),
         "nested license obj", "L2"),
        (lambda d: d.pop("source"), "AGPL missing source", "L3"),
        (lambda d: d.update(source="https://github.com/example-org/polymath-studio"),
         "copyleft unpinned bare repo URL", "L3"),
        (lambda d: d.update(source="https://github.com/example-org/polymath-studio/tree/main"),
         "copyleft mutable branch /tree/main", "L3"),
        (lambda d: d.update(patches=["a.patch"]), "closed schema rejects root patches key", "L1"),
        (lambda d: d.update(third_party=[]), "closed schema rejects third_party", "L1"),
        (lambda d: d["components"].update(x=[]), "non-object component", "L4"),
        (lambda d: d["components"]["formula-assets"].update(kind="binary"), "invalid kind", "L4"),
        (lambda d: d["components"]["fast-linalg"].pop("source"), "MPL missing pinned source", "L3"),
        (lambda d: d["components"]["tiny-json"].update(modifications="patched"), "reject modifications key", "L4"),
        (lambda d: d["components"]["tiny-json"].pop("name"), "component missing name", "L4"),
        (lambda d: d["components"]["tiny-json"].update(notice="THIRD_PARTY_LICENSES.txt"), "reject notice key", "L4"),
        (lambda d: d["components"]["tiny-json"].update(version="0.9 4"), "bad components.version", "L7"),
        (lambda d: d["components"]["tiny-json"].update(copyright=""), "empty components.copyright", "L7"),
    ):
        d = _good_polymath_l2()
        mut(d)
        _, probs = check(d)
        t(f"reject ({label}) -> {want}", any(want in p for p in probs))


def _selftest_disk(t):
    tmp = tempfile.mkdtemp(prefix="l2-disk-")
    try:
        with open(os.path.join(tmp, "LICENSE"), "w", encoding="utf-8") as fh:
            fh.write("GNU AFFERO GENERAL PUBLIC LICENSE\nCopyright (C) 2007 FSF\n")
        poly = _good_polymath_l2()
        with open(os.path.join(tmp, "THIRD_PARTY_LICENSES.txt"), "w", encoding="utf-8") as fh:
            for item in poly["components"].values():
                fh.write(item["copyright"] + "\n")
        _, p_disk_ok = check(poly, base_dir=tmp)
        t("L5+L7 valid disk THIRD_PARTY_LICENSES.txt matching -> pass", not p_disk_ok)

        bad_cp = _good_polymath_l2()
        bad_cp["components"]["arrow-codec"]["copyright"] = "Copyright (c) Wrong Entity"
        _, p_disk_bad = check(bad_cp, base_dir=tmp)
        t("L7 mismatched copyright in notice -> fail", any("L7" in p for p in p_disk_bad))

        miss = _good_polymath_l2()
        miss["localLicense"] = "MISSING_LICENSE"
        _, p_miss = check(miss, base_dir=tmp)
        t("L5 missing localLicense under --base -> fail", any("L5" in p for p in p_miss))

        with open(os.path.join(tmp, "rights.json"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        _, p_err = _resolve_manifest_path(None, tmp)
        t("--base DIR rejects missing licenses.json and presence of rights.json", bool(p_err))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def selftest():
    """Three-tier self-proof: valid / L1-L8 zero-waiver + ORT / empty input."""
    passed = 0
    failed = 0

    def t(label, cond):
        nonlocal passed, failed
        if cond:
            print(f"PASS | {label}")
            passed += 1
        else:
            print(f"fail | {label}")
            failed += 1

    for expr in ("MIT", "Apache-2.0 WITH LLVM-exception", "GPL-3.0-or-later AND LicenseRef-custom"):
        t(f"SPDX accept syntax: {expr}", parse_spdx(expr) is not None)
    for expr in ("", "MIT OR", "GPL-3.0-OR-later", "A WITH B WITH C", "LicenseRef-"):
        t(f"SPDX reject syntax: {expr!r}", parse_spdx(expr) is None)

    _selftest_l2_core(t)
    _selftest_l8_no_waiver(t)
    _selftest_profiles_and_rules(t)
    _selftest_disk(t)

    _, p_list = check([])
    t("empty/non-object root [] -> L1", any("L1" in p for p in p_list))
    _, p_empty = check({})
    t("empty object {} -> L1+L2", any("L1" in p for p in p_empty) and any("L2" in p for p in p_empty))

    print(f"\n=== {passed} PASS / {failed} FAIL ===")
    return EXIT_OK if failed == 0 else EXIT_RED


def _resolve_manifest_path(manifest_path, base_dir):
    if base_dir is not None and os.path.isfile(os.path.join(base_dir, LEGACY_RIGHTS_MANIFEST)):
        return None, "forbidden rights.json found in directory; use licenses.json"
    if manifest_path is not None:
        return manifest_path, None
    if base_dir is None:
        return None, "missing manifest path"
    cand = os.path.join(base_dir, DEFAULT_LICENSE_MANIFEST)
    if not os.path.isfile(cand):
        return None, f"missing {DEFAULT_LICENSE_MANIFEST} in {base_dir}"
    return cand, None


def _parse_cli_args(argv):
    base_dir, profile, pos, i = None, "default", [], 0
    while i < len(argv):
        if argv[i] in ("--base", "--profile") and i + 1 < len(argv):
            if argv[i] == "--base":
                base_dir = argv[i + 1]
            else:
                profile = argv[i + 1]
            i += 2
        elif argv[i] in ("--base", "--profile"):
            return None, None, None
        else:
            pos.append(argv[i])
            i += 1
    if len(pos) > 1 or (not pos and base_dir is None):
        return None, None, None
    return (pos[0] if pos else None), base_dir, profile


def _load_json_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), None
    except (OSError, ValueError) as exc:
        return None, str(exc)


def _print_report(results, problems):
    for label, detail, ok_ in results:
        print(f"{'PASS' if ok_ else 'fail'} | {label}" + (f" :: {detail}" if detail else ""))
    if problems:
        print("\nProblems:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
    n_ok = sum(1 for _, _, ok_ in results if ok_)
    print(f"\n=== {n_ok} PASS / {len(results) - n_ok} FAIL ===")


def main(argv):
    if not argv:
        print(__doc__)
        return EXIT_FATAL
    if "--selftest" in argv:
        return selftest()
    raw_path, base_dir, profile = _parse_cli_args(argv)
    if raw_path is None and base_dir is None:
        print("FATAL: provide <licenses.json> or --base DIR [--profile default|rolling]", file=sys.stderr)
        return EXIT_FATAL
    manifest_path, path_err = _resolve_manifest_path(raw_path, base_dir)
    if path_err:
        print(f"FATAL: {path_err}", file=sys.stderr)
        return EXIT_FATAL
    doc, err = _load_json_file(manifest_path)
    if err is not None:
        print(f"FATAL: cannot read {manifest_path}: {err}", file=sys.stderr)
        return EXIT_FATAL
    results, problems = check(doc, base_dir=base_dir, profile=profile)
    _print_report(results, problems)
    return EXIT_OK if not problems else EXIT_RED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
