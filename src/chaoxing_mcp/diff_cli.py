"""Pure-HTTP CLI entrypoint for `chaoxing-diff` and `hw-diff`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .client import ChaoxingClient
from .config import Settings
from .errors import ChaoxingError
from .repo_diff import (
    MatchResult,
    RepoHomework,
    detect_repo,
    diff_homeworks,
    parse_chaoxing_item,
    scan_repo_homeworks,
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chaoxing-diff",
        description="纯 HTTP 拉取学习通作业清单并与本地 课程总览/*/作业/ 自动比对（零浏览器依赖）。",
    )
    parser.add_argument("--repo", default=None, help="课程仓库根目录（默认自动定位）")
    parser.add_argument("--from-json", default=None, help="直接读取本地学习通列表 JSON")
    parser.add_argument("--dump-list", default=None, help="把本次拉到的原始学习通清单 JSON 另存到此路径")
    parser.add_argument("-c", "--course", default=None, help="只看指定课程（如 电子技术 / 电机学）")
    parser.add_argument("--unsubmitted", action="store_true", help="只筛选状态为「未提交」的条目")
    parser.add_argument("--missing-only", action="store_true", help="只显示未建页（MISSING）与挂 issue（PENDING_ISSUE）")
    parser.add_argument("--show-repo-only", action="store_true", help="也列出仓内有但本次列表未覆盖的作业页")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    return parser


def _to_json_payload(
    results: list[MatchResult], repo_only: list[RepoHomework], repo: Path
) -> dict:
    counts = {
        "total_chaoxing": len(results),
        "missing": sum(1 for r in results if r.state == "MISSING"),
        "pending_issue": sum(1 for r in results if r.state == "PENDING_ISSUE"),
        "covered": sum(1 for r in results if r.state == "COVERED"),
        "repo_only": len(repo_only),
    }
    return {
        "repo": str(repo),
        "counts": counts,
        "items": [
            {
                "state": r.state,
                "course": r.item.course,
                "course_raw": r.item.course_raw,
                "name": r.item.name,
                "status": r.item.status,
                "remaining": r.item.remaining,
                "taskrefId": r.item.taskref_id,
                "match_score": r.score,
                "match_reason": r.reason,
                "repo_path": r.matched.rel_path if r.matched else None,
                "issues": list(r.matched.issues) if r.matched else [],
                "in_walkthrough": r.matched.in_walkthrough if r.matched else False,
            }
            for r in results
        ],
        "repo_only": [
            {
                "course": h.course,
                "repo_path": h.rel_path,
                "name": h.name,
                "date": h.date,
                "issues": list(h.issues),
                "in_walkthrough": h.in_walkthrough,
            }
            for h in repo_only
        ],
    }


def _print_missing(missing: list[MatchResult]) -> None:
    if not missing:
        return
    print("\n=== [MISSING] 学习通有、仓内未建页 ===")
    for r in missing:
        rem = f" | {r.item.remaining}" if r.item.remaining else ""
        tid = f" (taskrefId={r.item.taskref_id})" if r.item.taskref_id else ""
        print(f"  - [{r.item.course}] {r.item.name} [{r.item.status or '?'}]{rem}{tid}")


def _print_pending(pending: list[MatchResult]) -> None:
    if not pending:
        return
    print("\n=== [PENDING_ISSUE] 已建页但仍挂 ## 完成边界 issue ===")
    for r in pending:
        assert r.matched is not None
        iss = ", ".join(f"#{n}" for n in r.matched.issues)
        wt = "" if r.matched.in_walkthrough else " [未进Walkthrough]"
        print(f"  - [{r.item.course}] {r.item.name} -> {r.matched.rel_path} (issue {iss}{wt}; {r.reason})")


def _print_human(
    results: list[MatchResult], repo_only: list[RepoHomework], args: argparse.Namespace
) -> None:
    missing = [r for r in results if r.state == "MISSING"]
    pending = [r for r in results if r.state == "PENDING_ISSUE"]
    covered = [r for r in results if r.state == "COVERED"]
    print(
        f"学习通清单 {len(results)} 条：未建页 {len(missing)} | 有未结 issue {len(pending)} | 已收口 {len(covered)} | 仅仓内历史 {len(repo_only)}"
    )
    _print_missing(missing)
    _print_pending(pending)
    if not args.missing_only and covered:
        print("\n=== [COVERED] 已收口 ===")
        for r in covered:
            assert r.matched is not None
            wt = "" if r.matched.in_walkthrough else " [未进Walkthrough]"
            print(f"  - [{r.item.course}] {r.item.name} -> {r.matched.rel_path}{wt} ({r.reason})")
    if args.show_repo_only and repo_only:
        print("\n=== [REPO_ONLY] 仅仓内存在（本次 stu-work 未列出） ===")
        for h in repo_only:
            iss = f" (issue {','.join(f'#{n}' for n in h.issues)})" if h.issues else ""
            print(f"  - [{h.course}] {h.rel_path}{iss}")


async def _fetch_raw_list() -> list[dict]:
    client = ChaoxingClient(Settings())
    try:
        res = await client.list_all_homeworks()
        return res["items"]
    finally:
        await client.aclose()


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    repo = detect_repo(args.repo)
    repo_hws = scan_repo_homeworks(repo)

    if args.from_json:
        raw_list = json.loads(Path(args.from_json).read_text(encoding="utf-8"))
    else:
        try:
            raw_list = asyncio.run(_fetch_raw_list())
        except ChaoxingError as exc:
            print(f"错误: {exc}", file=sys.stderr)
            return 2

    if args.dump_list:
        dump_p = Path(args.dump_list)
        dump_p.parent.mkdir(parents=True, exist_ok=True)
        dump_p.write_text(
            json.dumps(raw_list, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    items = [parse_chaoxing_item(row) for row in raw_list]
    if args.course:
        items = [
            it for it in items if args.course in it.course or args.course in it.course_raw
        ]
        repo_hws = [hw for hw in repo_hws if args.course in hw.course]
    if args.unsubmitted:
        items = [it for it in items if "未提交" in it.status]

    results, repo_only = diff_homeworks(items, repo_hws)
    try:
        if args.json:
            print(
                json.dumps(
                    _to_json_payload(results, repo_only, repo),
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            _print_human(results, repo_only, args)
    except BrokenPipeError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
