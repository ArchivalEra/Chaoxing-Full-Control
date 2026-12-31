"""Single read-only CLI entrypoint for `chaoxing-fc`."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import logging
import os
import sys
from pathlib import Path

import httpx

from .auth import (
    inspect_cookie_file,
    parse_cookie_text_with_warnings,
    qr_login,
    save_cookies,
)
from .client import ChaoxingClient
from .config import ROOT, Settings
from .errors import (
    INVALID_INPUT,
    LOCAL_FS_ERROR,
    PARSE_FAILED,
    UPSTREAM_HTTP_FAIL,
    UPSTREAM_NETWORK_FAIL,
    ChaoxingAuthError,
    ChaoxingError,
)
from .font_decoder import FontDecoder, build_font_table
from .output import emit_error, emit_json, emit_text
from .session import RESOURCE_CACHE_FILENAME


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str):
        emit_error(ChaoxingError(f"参数错误: {message}", code=INVALID_INPUT))
        raise SystemExit(2)


async def _run_async(settings: Settings, fn):
    client = ChaoxingClient(settings)
    try:
        return await fn(client)
    finally:
        await client.aclose()


def _cmd_login(args: argparse.Namespace, settings: Settings) -> int:
    cookie_file = Path(args.cookie_file) if args.cookie_file else settings.cookie_file
    qr_file = Path(args.qr_file) if args.qr_file else None
    try:
        res = qr_login(
            cookie_file=cookie_file,
            timeout_sec=args.timeout,
            qr_output=qr_file,
            out=sys.stderr,
            open_window=not args.no_window,
            keep_qr=args.keep_qr,
        )
    except ChaoxingError as exc:
        return emit_error(exc)
    except Exception as exc:
        return emit_error(ChaoxingError(f"登录失败: {exc}"))
    print(f"已保存 {res['cookie_count']} 条超星 Cookie 至 {res['cookie_file']}", file=sys.stderr)
    if not args.no_verify:
        verify_cfg = dataclasses.replace(settings, cookie_file=cookie_file)
        try:
            courses = asyncio.run(_run_async(verify_cfg, lambda c: c.list_courses(include_ended=False)))
            print(f"在线校验成功：当前账号可访问 {len(courses)} 门在修课程。", file=sys.stderr)
        except ChaoxingError as exc:
            print(f"警告：Cookie 已保存，但在线校验课程失败：{exc}", file=sys.stderr)
            if isinstance(exc, ChaoxingAuthError):
                return emit_error(exc)
        except (httpx.HTTPStatusError, httpx.RequestError, OSError) as exc:
            print(f"警告：Cookie 已保存，但在线校验课程失败：{exc}", file=sys.stderr)
    return 0


def _cmd_auth_import(args: argparse.Namespace, settings: Settings) -> int:
    cookie_file = Path(args.cookie_file) if args.cookie_file else settings.cookie_file
    try:
        if args.source == "-":
            raw = sys.stdin.read()
        else:
            src = Path(args.source)
            if not src.is_file():
                return emit_error(ChaoxingError(f"找不到源文件: {src}", code=INVALID_INPUT))
            raw = src.read_text(encoding="utf-8-sig")
        cookies, warnings = parse_cookie_text_with_warnings(raw)
        save_cookies(cookies, cookie_file)
    except (ValueError, UnicodeDecodeError) as exc:
        return emit_error(ChaoxingError(f"导入失败: {exc}", code=INVALID_INPUT))
    except OSError as exc:
        return emit_error(ChaoxingError(f"导入读写失败: {exc}", code=LOCAL_FS_ERROR))
    info = inspect_cookie_file(cookie_file)
    emit_text(f"成功导入 {info['cookie_count']} 条超星 Cookie 至 {cookie_file.resolve()}")
    if info["earliest_expiry"]:
        emit_text(f"最早过期时间 (UTC): {info['earliest_expiry']}")
    for w in warnings:
        print(f"警告：{w}", file=sys.stderr)
    return 0


def _build_doctor_payload(settings: Settings) -> dict:
    from . import __version__

    cookie_path = settings.cookie_file.resolve()
    cache_path = (cookie_path.parent / RESOURCE_CACHE_FILENAME).resolve()
    cookie_info = inspect_cookie_file(cookie_path)
    font_ready = FontDecoder(settings.font_table_file, settings.font_ref_file).is_ready()
    dl_dir = settings.download_dir.resolve()
    dl_probe = dl_dir if dl_dir.exists() else dl_dir.parent
    dl_writable = (dl_dir.is_dir() if dl_dir.exists() else dl_dir.parent.is_dir()) and os.access(dl_probe, os.W_OK)
    return {
        "version": __version__,
        "python": str(Path(os.path.abspath(sys.executable))),
        "project_dir": str(ROOT),
        "cookie_file": str(cookie_path),
        "cookie_exists": bool(cookie_info["exists"]),
        "cookie_status": cookie_info["status"],
        "cookie_count": int(cookie_info.get("cookie_count", 0)),
        "expired_count": int(cookie_info.get("expired_count", 0)),
        "earliest_expiry": cookie_info.get("earliest_expiry") or None,
        "cookie_missing_recommended": list(cookie_info.get("missing_recommended") or []),
        "resources_cache": str(cache_path),
        "resources_cache_exists": cache_path.is_file(),
        "download_dir": str(dl_dir),
        "download_dir_writable": dl_writable,
        "max_file_bytes": int(settings.max_bytes),
        "request_delay_ms": int(settings.request_delay_ms),
        "font_decoder_ready": font_ready,
        "font_table": str(settings.font_table_file.resolve()) if settings.font_table_file else None,
        "font_ref_font": str(settings.font_ref_file.resolve()) if settings.font_ref_file else None,
        "allowed_domains": list(settings.allowed_domains),
    }


def _format_doctor_text(info: dict) -> str:
    lines = [
        f"服务版本: chaoxing-fc {info['version']}",
        f"Python: {info['python']}",
        f"项目目录: {info['project_dir']}",
        f"Cookie 文件: {info['cookie_file']} (存在={info['cookie_exists']}, 状态={info['cookie_status']})",
        f"资源缓存: {info['resources_cache']} (存在={info['resources_cache_exists']})",
        f"下载目录: {info['download_dir']} (可写/可创建={info['download_dir_writable']})",
        f"字体解码器: {'就绪' if info['font_decoder_ready'] else '未配置'} (table={info['font_table'] or '无'}, ref_font={info['font_ref_font'] or '无'})",
        f"允许域名: {', '.join(info['allowed_domains'])}",
    ]
    if info["cookie_exists"]:
        lines.insert(
            4,
            f"  有效条数: {info['cookie_count']}, 已过期: {info['expired_count']}, 最早过期: {info['earliest_expiry'] or '会话级/未知'}",
        )
    return "\n".join(lines)


def _exception_to_error(exc: Exception) -> ChaoxingError:
    if isinstance(exc, ChaoxingError):
        return exc
    if isinstance(exc, httpx.HTTPStatusError):
        return ChaoxingError(
            f"超星接口返回 HTTP {exc.response.status_code}。",
            code=UPSTREAM_HTTP_FAIL,
            retryable=exc.response.status_code in (502, 503, 504),
        )
    if isinstance(exc, httpx.RequestError):
        return ChaoxingError(f"网络请求失败：{exc}", code=UPSTREAM_NETWORK_FAIL, retryable=True)
    if isinstance(exc, OSError):
        return ChaoxingError(f"本地文件读写失败：{exc}", code=LOCAL_FS_ERROR)
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return ChaoxingError(f"响应解析异常：{exc}", code=PARSE_FAILED)
    return ChaoxingError(f"未预期错误：{exc}", code=PARSE_FAILED)


def _cmd_doctor(args: argparse.Namespace, settings: Settings) -> int:
    info = _build_doctor_payload(settings)
    if args.online:
        try:
            courses = asyncio.run(_run_async(settings, lambda c: c.list_courses(include_ended=False)))
            info["online"] = {"ok": True, "course_count": len(courses)}
        except Exception as exc:
            return emit_error(_exception_to_error(exc))
    if args.json:
        emit_json(info)
        return 0
    emit_text(_format_doctor_text(info))
    if "online" in info:
        emit_text(f"在线课程检查: 成功，可访问 {info['online']['course_count']} 门在修课程。")
    return 0


def _cmd_font_build(args: argparse.Namespace, settings: Settings) -> int:
    font_paths = [Path(p) for p in args.font_path]
    for fp in font_paths:
        if not fp.is_file():
            return emit_error(ChaoxingError(f"找不到字体文件: {fp}", code=INVALID_INPUT))
    output = Path(args.output) if args.output else (settings.cookie_file.parent / "font_table.json")
    try:
        summary = build_font_table(font_paths[0] if len(font_paths) == 1 else font_paths, output)
    except Exception as exc:
        return emit_error(ChaoxingError(f"生成字体映射表失败: {exc}"))
    emit_text(
        f"已生成字体解码表: {summary['output_path']} "
        f"(raw_md5={summary['raw_md5_entries']}, contour={summary['contour_entries']})"
    )
    return 0


async def _q_courses(c: ChaoxingClient, a: argparse.Namespace):
    items = await c.list_courses(keyword=a.keyword, include_ended=a.include_ended)
    return {"items": items}


def _validate_materials_flags(a: argparse.Namespace) -> bool:
    single_page = a.folder_id != "0" or a.page != 1 or a.max_depth == 0
    if single_page and a.query:
        raise ChaoxingError("单页/指定目录模式不支持 -q 关键词筛选；请使用默认根目录递归模式。", code=INVALID_INPUT)
    if a.folder_id != "0" and a.max_depth != 8 and a.max_depth > 0:
        raise ChaoxingError("--folder-id 与 --max-depth 不能混用（指定子目录为单页浏览）。", code=INVALID_INPUT)
    if not single_page and a.folder_enc:
        raise ChaoxingError("根目录递归模式不需要 --folder-enc；单页浏览请同时传 --folder-id 或 --max-depth 0。", code=INVALID_INPUT)
    return not single_page


async def _q_materials(c: ChaoxingClient, a: argparse.Namespace):
    if _validate_materials_flags(a):
        return await c.find_course_materials(
            a.course, class_id=a.class_id, keyword=a.query, max_depth=a.max_depth, max_pages=a.max_pages
        )
    return await c.list_course_materials(
        a.course, class_id=a.class_id, folder_id=a.folder_id, folder_enc=a.folder_enc, page=a.page
    )


def _validate_chapters_args(a: argparse.Namespace) -> None:
    if a.files and a.quizzes:
        raise ChaoxingError("--files 与 --quizzes 不能同时指定。", code=INVALID_INPUT)
    if a.chapter_id and len(a.chapter_id) > 1 and not (a.files or a.quizzes):
        raise ChaoxingError("指定多个 --chapter-id 时必须配合 --files 或 --quizzes。", code=INVALID_INPUT)
    has_paging = bool(a.offset or a.limit is not None)
    if not (a.files or a.quizzes):
        if a.query:
            raise ChaoxingError("-q / --query 仅在 --files 或 --quizzes 模式下有效。", code=INVALID_INPUT)
        if has_paging:
            raise ChaoxingError("--offset / --limit 仅在 --quizzes 模式下有效。", code=INVALID_INPUT)
    elif a.files and has_paging:
        raise ChaoxingError("--offset / --limit 仅在 --quizzes 模式下有效。", code=INVALID_INPUT)
    elif a.quizzes and a.chapter_id and len(a.chapter_id) == 1 and not a.query and has_paging:
        raise ChaoxingError(
            "单章节 --quizzes（未带 -q）不支持 --offset / --limit。", code=INVALID_INPUT
        )


async def _q_chapters(c: ChaoxingClient, a: argparse.Namespace):
    _validate_chapters_args(a)
    fmt = "markdown" if a.md else "inline"
    if a.files:
        return await c.find_course_chapter_files(
            a.course, class_id=a.class_id, keyword=a.query,
            chapter_ids=a.chapter_id or None, max_chapters=a.max_chapters,
        )
    if a.quizzes:
        if a.chapter_id and len(a.chapter_id) == 1 and not a.query:
            return await c.get_chapter_quizzes(
                a.course, a.chapter_id[0], class_id=a.class_id, only_wrong=a.only_wrong, export_format=fmt
            )
        return await c.get_course_quizzes(
            a.course, class_id=a.class_id, keyword=a.query, chapter_ids=a.chapter_id or None,
            max_chapters=a.max_chapters, only_wrong=a.only_wrong, export_format=fmt,
            offset=a.offset, limit=a.limit,
        )
    if a.chapter_id and len(a.chapter_id) == 1:
        return await c.get_chapter_content(a.course, a.chapter_id[0], class_id=a.class_id)
    return await c.list_course_chapters(a.course, class_id=a.class_id)


async def _q_works(c: ChaoxingClient, a: argparse.Namespace):
    if a.course:
        return await c.list_course_assignments(
            a.course, class_id=a.class_id, status=a.status or "all", keyword=a.query
        )
    if a.class_id:
        raise ChaoxingError("--class-id 仅在指定 <course> 时有效。", code=INVALID_INPUT)
    res = await c.list_all_homeworks(status=a.status)
    if a.query:
        kw = a.query.casefold()
        res["items"] = [
            it for it in res["items"]
            if kw in (it["title"] + " " + it["course_name"] + " " + it.get("course_raw", "")).casefold()
        ]
    return res


async def _q_work(c: ChaoxingClient, a: argparse.Namespace):
    return await c.get_assignment_detail(
        a.course, a.work_id, class_id=a.class_id, only_wrong=a.only_wrong,
        export_format="markdown" if a.md else "inline",
    )


async def _q_exams(c: ChaoxingClient, a: argparse.Namespace):
    if a.done:
        if a.course or a.class_id or a.status != "all":
            raise ChaoxingError("--done 仅用于查询全局已完成考试，不能与 <course> / --class-id / --status 混用。", code=INVALID_INPUT)
        return await c.list_all_exams_done()
    if not a.course:
        raise ChaoxingError("请指定 <course>，或使用 --done 查询历史已完成考试。", code=INVALID_INPUT)
    return await c.list_course_exams(a.course, class_id=a.class_id, status=a.status)


async def _q_exam(c: ChaoxingClient, a: argparse.Namespace):
    return await c.get_exam_detail(
        a.course, a.exam_id, class_id=a.class_id, only_wrong=a.only_wrong,
        export_format="markdown" if a.md else "inline",
    )


async def _q_deadlines(c: ChaoxingClient, a: argparse.Namespace):
    return await c.list_upcoming_deadlines(days=a.days, include_exams=not a.no_exams, max_courses=a.max_courses)


async def _q_notices(c: ChaoxingClient, a: argparse.Namespace):
    return await c.list_course_notices(a.course or "", class_id=a.class_id, keyword=a.query, limit=a.limit)


async def _q_activities(c: ChaoxingClient, a: argparse.Namespace):
    if a.active_id:
        if a.type:
            raise ChaoxingError("--active-id 与 --type 不能同时指定。", code=INVALID_INPUT)
        return await c.get_activity_detail(a.course, a.active_id, class_id=a.class_id)
    return await c.list_course_activities(a.course, class_id=a.class_id, active_type=a.type or None)


async def _q_stats(c: ChaoxingClient, a: argparse.Namespace):
    return await c.get_course_stats(a.course, class_id=a.class_id)


async def _q_wrong(c: ChaoxingClient, a: argparse.Namespace):
    return await c.get_course_wrong_questions(
        a.course, class_id=a.class_id, keyword=a.query, question_type=a.question_type
    )


async def _q_topics(c: ChaoxingClient, a: argparse.Namespace):
    if a.topic_uuid:
        if a.query or a.page != 1 or a.page_size != 20:
            raise ChaoxingError("--topic-uuid 查询回复时不能同时指定 -q / --page / --page-size。", code=INVALID_INPUT)
        return await c.get_topic_replies(a.course, a.topic_uuid, class_id=a.class_id)
    return await c.list_course_topics(
        a.course, class_id=a.class_id, keyword=a.query, page=a.page, page_size=a.page_size
    )


async def _q_schedule(c: ChaoxingClient, a: argparse.Namespace):
    return await c.get_schedule(week=a.week, full=a.full, export_ics=a.ics)


async def _q_pan(c: ChaoxingClient, a: argparse.Namespace):
    return await c.list_pan_files(folder_id=a.folder_id, page=a.page, size=a.size)


async def _q_inspect(c: ChaoxingClient, a: argparse.Namespace):
    return await c.inspect_page(a.url)


async def _q_preview(c: ChaoxingClient, a: argparse.Namespace):
    return await c.preview_object(a.object_id)


async def _q_download(c: ChaoxingClient, a: argparse.Namespace):
    raw_targets = [r.strip() for r in a.target if r.strip()]
    unique_ids = list(dict.fromkeys(raw_targets))
    if not unique_ids:
        raise ChaoxingError("至少需要一个有效的 resource_id 或 object:<id>。", code=INVALID_INPUT)
    if len(unique_ids) > 50:
        raise ChaoxingError("单次最多下载 50 个文件。", code=INVALID_INPUT)
    out_dir = Path(a.out) if a.out else None
    if len(raw_targets) == 1:
        return await c.download(
            unique_ids[0], filename=a.filename, subdir=a.subdir,
            preserve_structure=a.preserve_structure, on_conflict=a.on_conflict, out_dir=out_dir,
        )
    results = []
    for rid in unique_ids:
        try:
            data = await c.download(
                rid, filename="", subdir=a.subdir,
                preserve_structure=a.preserve_structure, on_conflict=a.on_conflict, out_dir=out_dir,
            )
            results.append({"resource_id": rid, "ok": True, "data": data})
        except ChaoxingAuthError:
            raise
        except Exception as exc:
            results.append({"resource_id": rid, **_exception_to_error(exc).to_error_dict()})
    return {"ok": all(r["ok"] for r in results), "results": results}


_QUERY_HANDLERS = {
    "courses": _q_courses,
    "materials": _q_materials,
    "chapters": _q_chapters,
    "works": _q_works,
    "work": _q_work,
    "exams": _q_exams,
    "exam": _q_exam,
    "deadlines": _q_deadlines,
    "notices": _q_notices,
    "activities": _q_activities,
    "stats": _q_stats,
    "wrong-questions": _q_wrong,
    "topics": _q_topics,
    "schedule": _q_schedule,
    "pan": _q_pan,
    "inspect": _q_inspect,
    "preview": _q_preview,
    "download": _q_download,
}


def _cmd_query(args: argparse.Namespace, settings: Settings) -> int:
    handler = _QUERY_HANDLERS[args.command]
    try:
        res = asyncio.run(_run_async(settings, lambda client: handler(client, args)))
    except Exception as exc:
        return emit_error(_exception_to_error(exc))
    if args.command == "schedule" and args.ics and isinstance(res, dict) and "ics" in res:
        emit_text(res["ics"])
        return 0
    emit_json(res)
    if args.command == "download" and isinstance(res, dict) and res.get("ok") is False:
        return 1
    return 0


def _add_ops_parsers(sub: argparse._SubParsersAction) -> None:
    p_login = sub.add_parser("login", help="学习通 App 扫码登录并保存本地 Cookie")
    p_login.add_argument("--cookie-file", help="Cookie 保存路径")
    p_login.add_argument("--timeout", type=int, default=180)
    p_login.add_argument("--qr-file")
    p_login.add_argument("--no-window", action="store_true")
    p_login.add_argument("--keep-qr", action="store_true")
    p_login.add_argument("--no-verify", action="store_true")

    p_auth = sub.add_parser("auth", help="Cookie 管理")
    auth_sub = p_auth.add_subparsers(dest="auth_command", required=True)
    p_import = auth_sub.add_parser("import", help="导入 JSON / cookies.txt / Cookie 请求头")
    p_import.add_argument("source", help="文件路径，或 '-' 从 stdin 读取")
    p_import.add_argument("--cookie-file")

    p_doc = sub.add_parser("doctor", help="检查本地配置路径、Cookie 与字体解码器状态")
    p_doc.add_argument("--online", action="store_true")
    p_doc.add_argument("--json", action="store_true", help="输出紧凑单行 JSON")

    p_font = sub.add_parser("font", help="font-cxsecret 离线解码表工具")
    font_sub = p_font.add_subparsers(dest="font_command", required=True)
    p_build = font_sub.add_parser("build-table", help="从本地 TTF/TTC 生成离线解码表")
    p_build.add_argument("font_path", nargs="+")
    p_build.add_argument("-o", "--output")


def _add_content_parsers(sub: argparse._SubParsersAction) -> None:
    p_courses = sub.add_parser("courses", help="列出在修课程（默认过滤已结课）")
    p_courses.add_argument("keyword", nargs="?", default="")
    p_courses.add_argument("--include-ended", action="store_true")

    p_mats = sub.add_parser("materials", help="查询课程资料（默认根目录递归展开）")
    p_mats.add_argument("course")
    p_mats.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_mats.add_argument("--folder-id", default="0")
    p_mats.add_argument("--folder-enc", default="")
    p_mats.add_argument("--page", type=int, default=1)
    p_mats.add_argument("--max-depth", type=int, default=8)
    p_mats.add_argument("--max-pages", type=int, default=100)
    p_mats.add_argument("-q", "--query", default="")

    p_ch = sub.add_parser("chapters", help="章节目录、内容、内嵌文件与测验")
    p_ch.add_argument("course")
    p_ch.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_ch.add_argument("--chapter-id", action="append", help="限定章节 ID（可重复）")
    p_ch.add_argument("--files", action="store_true")
    p_ch.add_argument("--quizzes", action="store_true")
    p_ch.add_argument("--only-wrong", action="store_true")
    p_ch.add_argument("-q", "--query", default="")
    p_ch.add_argument("--max-chapters", type=int, default=100)
    p_ch.add_argument("--md", action="store_true", help="测验导出为 Markdown")
    p_ch.add_argument("--offset", type=int, default=0)
    p_ch.add_argument("--limit", type=int, default=None)

    p_pan = sub.add_parser("pan", help="浏览个人云盘目录（默认每页 10 条）")
    p_pan.add_argument("folder_id", nargs="?", default="")
    p_pan.add_argument("--page", type=int, default=1)
    p_pan.add_argument("--size", type=int, default=10)

    p_ip = sub.add_parser("inspect", help="解析超星 HTTPS 页面附件与链接")
    p_ip.add_argument("url")

    p_pv = sub.add_parser("preview", help="只读查询对象在线预览元数据与阅读链接（剥离签名参数）")
    p_pv.add_argument("object_id", help="object_id 或 object:<id>")

    p_down = sub.add_parser("download", help="下载 resource_id 或 object:<id>（最多 50 个）")
    p_down.add_argument("target", nargs="+", help="resource_id 或 object:<id>")
    p_down.add_argument("-o", "--out", default="", help="目标目录（支持相对或绝对路径）")
    p_down.add_argument("--subdir", default="")
    p_down.add_argument("--filename", default="", help="仅单文件下载时生效")
    p_down.add_argument("--preserve-structure", action="store_true")
    p_down.add_argument("--on-conflict", default="skip", choices=("skip", "rename", "error"))


def _add_academic_parsers(sub: argparse._SubParsersAction) -> None:
    p_works = sub.add_parser("works", help="作业列表（无课程走 1 请求快查，带课程查全量）")
    p_works.add_argument("course", nargs="?", default="")
    p_works.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_works.add_argument("--status", default="")
    p_works.add_argument("-q", "--query", default="")

    p_work = sub.add_parser("work", help="查看作业题目与解析")
    p_work.add_argument("course")
    p_work.add_argument("work_id")
    p_work.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_work.add_argument("--only-wrong", action="store_true")
    p_work.add_argument("--md", action="store_true")

    p_ex = sub.add_parser("exams", help="课程考试列表或全局已完成考试")
    p_ex.add_argument("course", nargs="?", default="")
    p_ex.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_ex.add_argument("--done", action="store_true")
    p_ex.add_argument("--status", default="all")

    p_exd = sub.add_parser("exam", help="只读查阅已交/已阅考试试卷")
    p_exd.add_argument("course")
    p_exd.add_argument("exam_id")
    p_exd.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_exd.add_argument("--only-wrong", action="store_true")
    p_exd.add_argument("--md", action="store_true")

    p_dl = sub.add_parser("deadlines", help="跨课程统计近期未交截止时间")
    p_dl.add_argument("--days", type=int, default=14)
    p_dl.add_argument("--max-courses", type=int, default=30)
    p_dl.add_argument("--no-exams", action="store_true")

    p_nt = sub.add_parser("notices", help="查询全局或指定课程通知（自动翻页）")
    p_nt.add_argument("course", nargs="?", default="")
    p_nt.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_nt.add_argument("-q", "--query", default="")
    p_nt.add_argument("--limit", type=int, default=50)

    p_act = sub.add_parser("activities", help="课程 mobilelearn 活动与详情")
    p_act.add_argument("course")
    p_act.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_act.add_argument("--active-id", default="")
    p_act.add_argument("--type", default="")

    p_st = sub.add_parser("stats", help="课程学习记录与成绩统计")
    p_st.add_argument("course")
    p_st.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")

    p_wq = sub.add_parser("wrong-questions", help="课程错题集")
    p_wq.add_argument("course")
    p_wq.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_wq.add_argument("-q", "--query", default="")
    p_wq.add_argument("--question-type", type=int, default=-1)

    p_tp = sub.add_parser("topics", help="课程讨论区话题与回复")
    p_tp.add_argument("course")
    p_tp.add_argument("--class-id", default="", help="同名课程/多教学班消歧 clazz_id")
    p_tp.add_argument("--topic-uuid", default="")
    p_tp.add_argument("-q", "--query", default="")
    p_tp.add_argument("--page", type=int, default=1)
    p_tp.add_argument("--page-size", type=int, default=20)

    p_sch = sub.add_parser("schedule", help="查询课表（--ics 输出到 stdout）")
    p_sch.add_argument("--week", type=int, default=0)
    p_sch.add_argument("--full", action="store_true")
    p_sch.add_argument("--ics", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    from . import __version__

    parser = _JsonArgumentParser(
        prog="chaoxing-fc",
        description="Chaoxing-Full-Control 只读 CLI 工具（查询默认输出紧凑 JSON，错误仅写 stderr）",
    )
    parser.add_argument("-V", "--version", action="version", version=f"chaoxing-fc {__version__}")
    sub = parser.add_subparsers(dest="command")
    _add_ops_parsers(sub)
    _add_content_parsers(sub)
    _add_academic_parsers(sub)
    return parser


def run_cli(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        cfg = settings or Settings()
    except (ValueError, OSError) as exc:
        return emit_error(ChaoxingError(f"配置错误: {exc}", code=INVALID_INPUT))

    if args.command == "login":
        return _cmd_login(args, cfg)
    if args.command == "auth" and args.auth_command == "import":
        return _cmd_auth_import(args, cfg)
    if args.command == "doctor":
        return _cmd_doctor(args, cfg)
    if args.command == "font" and args.font_command == "build-table":
        return _cmd_font_build(args, cfg)
    if args.command in _QUERY_HANDLERS:
        return _cmd_query(args, cfg)
    parser.print_help(sys.stderr)
    return 2


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    try:
        raise SystemExit(run_cli(sys.argv[1:]))
    except KeyboardInterrupt:
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
