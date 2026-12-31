#!/usr/bin/env python3
"""Optional user-owned pre-commit hook template (copy to `<REFLECT_LOCAL_DIR>/hook.py`).

Wire it however you prefer (plain `.git/hooks/pre-commit`, husky, lefthook, or
pre-commit). Replacing `zreflect/` never overwrites `<REFLECT_LOCAL_DIR>/hook.py`.
This file is simply the process root: wrap `harness.py --run-all` in plain Python
`with`/`try`/`finally` to own your per-commit lifecycle (e.g. `LOCAL_RUN_DIR`).
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

_RUN_DIR_ENV = "LOCAL_RUN_DIR"
_SYNC_TRIO = frozenset({"README.md", "README.zh.md", "skills/chaoxing-full-control/SKILL.md"})


def _find_repo_root(start: str) -> str:
    cur = start
    while cur and os.path.dirname(cur) != cur:
        if os.path.isdir(os.path.join(cur, "zreflect")):
            return cur
        if os.path.exists(os.path.join(cur, ".git")):
            break
        cur = os.path.dirname(cur)
    return os.path.dirname(start)


def _git(repo: str, *args: str) -> tuple[int, str]:
    cp = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    return cp.returncode, (cp.stdout or "") + (cp.stderr or "")


def _check_staged_hygiene(repo: str) -> bool:
    """Reject unstaged FACTS.json edits and partially staged files."""
    sys.path.insert(0, os.path.join(repo, "zreflect"))
    import knobs  # noqa: PLC0415
    facts_rel = knobs.get("REFLECT_FACTS", root=repo)
    rc, st_out = _git(repo, "status", "--porcelain", "--", facts_rel)
    if rc == 0 and any(len(ln) >= 2 and (ln[1] != " " or ln.startswith("??")) for ln in st_out.splitlines()):
        print(f"hook: unstaged changes in {facts_rel}", file=sys.stderr)
        return False
    rc1, s_out = _git(repo, "diff", "--cached", "--name-only", "-z")
    rc2, u_out = _git(repo, "diff", "--name-only", "-z")
    if rc1 != 0 or rc2 != 0:
        print("hook: git diff failed while checking staged paths", file=sys.stderr)
        return False
    partial = sorted({p for p in s_out.split("\0") if p} & {p for p in u_out.split("\0") if p})
    if partial:
        print(f"hook: partially staged files: {', '.join(partial)}", file=sys.stderr)
        return False
    return True


def _check_staged_readmes(repo: str) -> bool:
    """Verify staged commits editing any configured README keep all READMEs in sync."""
    sys.path.insert(0, os.path.join(repo, "zreflect"))
    import knobs  # noqa: PLC0415
    readmes = set(knobs.get_list("REFLECT_READMES", repo, empty_means_off=True))
    if not readmes:
        return True
    rc, diff_out = _git(repo, "diff", "--cached", "--name-only")
    staged = [ln.strip() for ln in diff_out.splitlines() if ln.strip()]
    if rc != 0 or not (readmes & set(staged)):
        return True
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as fh:
        fh.write("\n".join(staged) + "\n")
        tmp_path = fh.name
    try:
        cp = subprocess.run(
            [sys.executable, os.path.join(repo, "zreflect", "check_readme_sync.py"), "--changed", tmp_path],
            cwd=repo, check=False,
        )
        return cp.returncode == 0
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def readme_skill_sync_problems(staged: list[str] | set[str]) -> list[str]:
    """Require README.md, README.zh.md, and SKILL.md to be staged together when any is edited."""
    staged_set = set(staged)
    touched = _SYNC_TRIO & staged_set
    if not touched:
        return []
    missing = sorted(_SYNC_TRIO - staged_set)
    if not missing:
        return []
    return [
        (
            f"hook: edited {', '.join(sorted(touched))} without staging: {', '.join(missing)}\n"
            f"Fix: update and stage all three together: git add {' '.join(sorted(_SYNC_TRIO))}"
        )
    ]


def _check_staged_readme_skill_sync(repo: str) -> bool:
    rc, diff_out = _git(repo, "diff", "--cached", "--name-only")
    if rc != 0:
        print("hook: git diff failed while checking README/SKILL sync", file=sys.stderr)
        return False
    staged = [ln.strip() for ln in diff_out.splitlines() if ln.strip()]
    probs = readme_skill_sync_problems(staged)
    for p in probs:
        print(p, file=sys.stderr)
    return not probs


def _selftest() -> int:
    cases = [
        (["src/a.py"], False),
        (["README.md"], True),
        (["README.md", "README.zh.md"], True),
        (["skills/chaoxing-full-control/SKILL.md"], True),
        (["README.md", "README.zh.md", "skills/chaoxing-full-control/SKILL.md"], False),
    ]
    for staged, expect_fail in cases:
        has_prob = bool(readme_skill_sync_problems(staged))
        if has_prob != expect_fail:
            print(f"hook selftest FAIL: staged={staged} expect_fail={expect_fail}", file=sys.stderr)
            return 1
    print("hook readme/skill sync selftest: OK (5/5)")
    return 0


def run_commit(repo: str) -> int:
    """Owner-controlled commit lifecycle with an auto-cleaned per-run dir."""
    if not _check_staged_hygiene(repo) or not _check_staged_readme_skill_sync(repo) or not _check_staged_readmes(repo):
        return 1
    with tempfile.TemporaryDirectory(prefix="einfacht-run-", ignore_cleanup_errors=True) as run_dir:
        run_env = dict(os.environ)
        run_env[_RUN_DIR_ENV] = run_dir
        cp = subprocess.run(
            [sys.executable, "-u", os.path.join(repo, "zreflect", "harness.py"), "--run-all"],
            cwd=repo, env=run_env, check=False,
        )
        return 0 if cp.returncode == 0 else 1


def main(argv: list[str]) -> int:
    if argv == ["--selftest"]:
        return _selftest()
    repo = os.path.abspath(argv[0]) if argv else _find_repo_root(os.path.dirname(os.path.abspath(__file__)))
    return run_commit(repo)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
