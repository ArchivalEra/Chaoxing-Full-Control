"""Local CLI subcommands for chaoxing_mcp."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from .auth import (
    inspect_cookie_file,
    parse_cookie_text_with_warnings,
    qr_login,
    save_cookies,
)
from .client import ChaoxingClient
from .config import ROOT, Settings
from .errors import ChaoxingError
from .font_decoder import FontDecoder, build_font_table


def _render_client_config(client_name: str, settings: Settings) -> str:
    py_path = Path(os.path.abspath(sys.executable)).as_posix()
    cookie_path = settings.cookie_file.resolve().as_posix()
    download_path = settings.download_dir.resolve().as_posix()

    if client_name == "codex":
        return (
            f'codex mcp add chaoxing_mcp \\\n'
            f'  --env "CHAOXING_COOKIE_FILE={cookie_path}" \\\n'
            f'  --env "CHAOXING_DOWNLOAD_DIR={download_path}" \\\n'
            f'  -- "{py_path}" -m chaoxing_mcp.server\n\n'
            f"# 或写入 ~/.codex/config.toml:\n"
            f"[mcp_servers.chaoxing_mcp]\n"
            f'command = "{py_path}"\n'
            f'args = ["-m", "chaoxing_mcp.server"]\n'
            f"tool_timeout_sec = 600\n\n"
            f"[mcp_servers.chaoxing_mcp.env]\n"
            f'CHAOXING_COOKIE_FILE = "{cookie_path}"\n'
            f'CHAOXING_DOWNLOAD_DIR = "{download_path}"'
        )
    if client_name == "dsh":
        return (
            "- insert:\n"
            "    - id: mcp-chaoxing-mcp\n"
            '      name: "@deepseek-ai/dsh-mcp-client"\n'
            "      config:\n"
            "        serverName: chaoxing_mcp\n"
            "        transport: stdio\n"
            f"        command: {py_path}\n"
            '        args: ["-m", "chaoxing_mcp.server"]\n'
            "        env:\n"
            f"          CHAOXING_COOKIE_FILE: {cookie_path}\n"
            f"          CHAOXING_DOWNLOAD_DIR: {download_path}\n"
            "        toolCallTimeoutMs: 600000"
        )

    server_entry = {
        "command": py_path,
        "args": ["-m", "chaoxing_mcp.server"],
        "env": {
            "CHAOXING_COOKIE_FILE": cookie_path,
            "CHAOXING_DOWNLOAD_DIR": download_path,
        },
    }
    if client_name == "antigravity":
        server_entry["timeoutSeconds"] = 600
    return json.dumps(
        {"mcpServers": {"chaoxing_mcp": server_entry}}, ensure_ascii=False, indent=2
    )


async def _verify_online_courses(settings: Settings) -> list[dict]:
    client = ChaoxingClient(settings)
    try:
        return await client.list_courses()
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
            out=sys.stdout,
            open_window=not args.no_window,
            keep_qr=args.keep_qr,
        )
    except Exception as exc:
        print(f"登录失败: {exc}", file=sys.stderr)
        return 1

    print(f"已保存 {res['cookie_count']} 条超星 Cookie 至 {res['cookie_file']}")
    if not args.no_verify:
        try:
            courses = asyncio.run(
                _verify_online_courses(Settings(cookie_file=cookie_file))
            )
            print(f"在线校验成功：当前账号可访问 {len(courses)} 门课程。")
        except ChaoxingError as exc:
            print(f"警告：Cookie 已保存，但在线校验课程失败：{exc}", file=sys.stderr)
    return 0


def _cmd_auth_import(args: argparse.Namespace, settings: Settings) -> int:
    cookie_file = Path(args.cookie_file) if args.cookie_file else settings.cookie_file
    if args.source == "-":
        raw = sys.stdin.read()
    else:
        src = Path(args.source)
        if not src.is_file():
            print(f"找不到源文件: {src}", file=sys.stderr)
            return 1
        raw = src.read_text(encoding="utf-8-sig")

    try:
        cookies, warnings = parse_cookie_text_with_warnings(raw)
        save_cookies(cookies, cookie_file)
    except (ValueError, OSError) as exc:
        print(f"导入失败: {exc}", file=sys.stderr)
        return 1

    info = inspect_cookie_file(cookie_file)
    print(f"成功导入 {info['cookie_count']} 条超星 Cookie 至 {cookie_file}")
    if info["earliest_expiry"]:
        print(f"最早过期时间 (UTC): {info['earliest_expiry']}")
    if info["missing_recommended"]:
        print(f"提示：缺少推荐字段 {', '.join(info['missing_recommended'])}")
    for w in warnings:
        print(f"警告：{w}", file=sys.stderr)
    return 0


def _cmd_doctor(args: argparse.Namespace, settings: Settings) -> int:
    cookie_info = inspect_cookie_file(settings.cookie_file)
    decoder = FontDecoder(settings.font_table_file, settings.font_ref_file)
    font_ready = decoder.is_ready()

    dl_dir = settings.download_dir
    dl_writable = False
    try:
        if dl_dir.exists():
            dl_writable = dl_dir.is_dir()
        else:
            dl_writable = dl_dir.parent.exists()
    except OSError:
        dl_writable = False

    print("服务版本: chaoxing_mcp 0.5.0")
    print(f"项目目录: {ROOT}")
    print(
        f"Cookie 文件: {settings.cookie_file} "
        f"(存在={cookie_info['exists']}, 状态={cookie_info['status']})"
    )
    if cookie_info["exists"]:
        print(
            f"  有效条数: {cookie_info['cookie_count']}, 已过期: {cookie_info['expired_count']}, "
            f"最早过期: {cookie_info['earliest_expiry'] or '会话级/未知'}"
        )
        if cookie_info["missing_recommended"]:
            print(f"  缺少推荐字段: {', '.join(cookie_info['missing_recommended'])}")
    print(f"下载目录: {dl_dir} (可写/可创建={dl_writable})")
    print(
        f"字体解码器: {'就绪' if font_ready else '未配置'} "
        f"(table={settings.font_table_file or '无'}, ref_font={settings.font_ref_file or '无'})"
    )
    print(f"允许域名: {', '.join(settings.allowed_domains)}")

    if args.online:
        try:
            courses = asyncio.run(_verify_online_courses(settings))
            print(f"在线课程检查: 成功，可访问 {len(courses)} 门课程。")
        except Exception as exc:
            print(f"在线课程检查: 失败 ({exc})", file=sys.stderr)
            return 1
    return 0


def _cmd_init(args: argparse.Namespace, settings: Settings) -> int:
    print(_render_client_config(args.client, settings))
    return 0


def _cmd_font_build(args: argparse.Namespace, settings: Settings) -> int:
    font_path = Path(args.font_path)
    if not font_path.is_file():
        print(f"找不到字体文件: {font_path}", file=sys.stderr)
        return 1
    output = (
        Path(args.output)
        if args.output
        else (settings.cookie_file.parent / "font_table.json")
    )
    try:
        summary = build_font_table(font_path, output)
    except Exception as exc:
        print(f"生成字体映射表失败: {exc}", file=sys.stderr)
        return 1
    print(
        f"已生成字体解码表: {summary['output_path']} "
        f"(raw_md5={summary['raw_md5_entries']}, contour={summary['contour_entries']})"
    )
    return 0


def _emit(data: object, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(json.dumps(data, ensure_ascii=False, indent=2))


async def _run_async_call(settings: Settings, fn):
    client = ChaoxingClient(settings)
    try:
        return await fn(client)
    finally:
        await client.aclose()


async def _resolve_course_id(client: ChaoxingClient, course: str) -> tuple[str, str]:
    if course.isdecimal():
        return course, ""
    courses = await client.list_courses(include_ended=True)
    exact = [c for c in courses if c["name"] == course]
    matches = exact or [c for c in courses if course.casefold() in c["name"].casefold()]
    if not matches:
        raise ChaoxingError(f"未找到课程：{course}")
    if len(matches) > 1:
        names = ", ".join(f"{m['name']}({m['courseid']})" for m in matches)
        raise ChaoxingError(f"课程名匹配多门课程，请改用 course_id：{names}")
    return matches[0]["courseid"], matches[0]["clazzid"]


def _cmd_query(args: argparse.Namespace, settings: Settings) -> int:
    cmd = args.command
    if cmd == "diff":
        from .diff_cli import main as diff_main

        rest = list(args.diff_args or [])
        if args.json and "--json" not in rest:
            rest.append("--json")
        return diff_main(rest)

    async def _exec(client: ChaoxingClient):
        if cmd == "courses":
            items = await client.list_courses(
                keyword=args.keyword, include_ended=args.include_ended
            )
            return {"count": len(items), "courses": items}
        if cmd == "materials":
            cid, clid = await _resolve_course_id(client, args.course)
            if args.keyword:
                return await client.find_course_materials(cid, clid, keyword=args.keyword)
            return await client.list_course_materials(
                cid, clid, folder_id=args.folder_id, folder_enc=args.folder_enc
            )
        if cmd == "chapters":
            cid, clid = await _resolve_course_id(client, args.course)
            return await client.list_course_chapters(cid, clid)
        if cmd == "chapter-content":
            cid, clid = await _resolve_course_id(client, args.course)
            return await client.get_chapter_content(cid, args.chapter_id, clid)
        if cmd == "works":
            cid, clid = await _resolve_course_id(client, args.course)
            return await client.list_course_assignments(cid, clid, status=args.status)
        if cmd == "work-detail":
            cid, clid = await _resolve_course_id(client, args.course)
            return await client.get_assignment_detail(
                cid,
                args.work_id,
                clid,
                only_wrong=args.only_wrong,
                export_format=args.export,
            )
        if cmd == "all-works":
            return await client.list_all_homeworks(
                course_filter=args.course, status=args.status
            )
        if cmd == "activities":
            cid, clid = await _resolve_course_id(client, args.course)
            return await client.list_course_activities(
                cid, clid, active_type=args.type or None
            )
        if cmd == "activity-detail":
            cid, clid = await _resolve_course_id(client, args.course)
            return await client.get_activity_detail(cid, args.active_id, clid)
        if cmd == "exams":
            if args.done:
                return await client.list_all_exams_done()
            cid, clid = await _resolve_course_id(client, args.course)
            return await client.list_course_exams(cid, clid)
        if cmd == "notices":
            cid, clid = ("", "")
            if args.course:
                cid, clid = await _resolve_course_id(client, args.course)
            return await client.list_course_notices(
                cid, clid, keyword=args.keyword, limit=args.limit
            )
        if cmd == "deadlines":
            return await client.list_upcoming_deadlines(days=args.days)
        if cmd == "schedule":
            return await client.get_schedule(
                week=args.week, full=args.full, export_ics=args.ics
            )
        if cmd == "pan":
            return await client.list_pan_files(folder_id=args.folder_id)
        if cmd == "download":
            return await client.download(
                args.resource_id,
                filename=args.filename,
                subdir=args.subdir,
                preserve_structure=args.preserve_structure,
                on_conflict=args.on_conflict,
            )
        return None

    try:
        res = asyncio.run(_run_async_call(settings, _exec))
    except ChaoxingError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "code": exc.code}, ensure_ascii=False))
        else:
            print(f"错误: {exc}", file=sys.stderr)
        return 1
    _emit(res, args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chaoxing_mcp",
        description="Chaoxing-Full-Control 只读 MCP 服务与 CLI 工具（无子命令时默认启动 stdio MCP 服务）",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出查询结果")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("serve", help="启动 stdio MCP 服务")

    p_login = sub.add_parser("login", help="使用学习通 App 扫码登录并保存本地 Cookie")
    p_login.add_argument(
        "--cookie-file", help="Cookie 保存路径（默认读取 CHAOXING_COOKIE_FILE）"
    )
    p_login.add_argument(
        "--timeout", type=int, default=180, help="扫码等待超时秒数（默认 180）"
    )
    p_login.add_argument(
        "--qr-file", help="指定二维码图片写入路径（默认临时路径，结束后自动清理）"
    )
    p_login.add_argument(
        "--no-window",
        action="store_true",
        help="禁用自动弹窗展示二维码（适用于无图形界面的 SSH 终端）",
    )
    p_login.add_argument(
        "--keep-qr",
        action="store_true",
        help="登录后保留当前二维码图片（默认自动删除所有过期二维码）",
    )
    p_login.add_argument(
        "--no-verify", action="store_true", help="保存后跳过在线课程验证"
    )

    p_auth = sub.add_parser("auth", help="Cookie 管理工具")
    auth_sub = p_auth.add_subparsers(dest="auth_command", required=True)
    p_import = auth_sub.add_parser(
        "import", help="导入 JSON / cookies.txt / Cookie 请求头"
    )
    p_import.add_argument("source", help="Cookie 文件路径，或 '-' 从标准输入读取")
    p_import.add_argument("--cookie-file", help="目标保存路径")

    p_doc = sub.add_parser(
        "doctor", help="检查本地配置、Cookie 状态与字体解码就绪情况"
    )
    p_doc.add_argument(
        "--online", action="store_true", help="联网调用 list_courses 验证登录"
    )

    p_init = sub.add_parser("init", help="生成各 MCP 客户端的配置片段")
    p_init.add_argument(
        "--client",
        choices=("antigravity", "codex", "dsh", "claude", "generic"),
        default="generic",
        help="目标客户端类型",
    )

    p_font = sub.add_parser("font", help="字体反混淆解码表工具")
    font_sub = p_font.add_subparsers(dest="font_command", required=True)
    p_build = font_sub.add_parser(
        "build-table", help="从本地 TTF/TTC 参考字体生成离线解码表"
    )
    p_build.add_argument(
        "font_path", help="本地参考字体路径（如 思源黑体/NotoSansCJK/宋体 .ttf/.ttc）"
    )
    p_build.add_argument(
        "-o", "--output", help="输出 JSON 路径（默认 .chaoxing/font_table.json）"
    )

    p_courses = sub.add_parser("courses", help="列出在修/全部课程")
    p_courses.add_argument("--keyword", default="")
    p_courses.add_argument("--include-ended", action="store_true")

    p_mats = sub.add_parser("materials", help="查询或搜索课程资料区")
    p_mats.add_argument("--course", required=True)
    p_mats.add_argument("--keyword", default="")
    p_mats.add_argument("--folder-id", default="")
    p_mats.add_argument("--folder-enc", default="")

    p_ch = sub.add_parser("chapters", help="列出课程章节目录")
    p_ch.add_argument("--course", required=True)

    p_chc = sub.add_parser("chapter-content", help="读取指定章节卡片与附件")
    p_chc.add_argument("--course", required=True)
    p_chc.add_argument("--chapter-id", required=True)

    p_works = sub.add_parser("works", help="列出课程作业")
    p_works.add_argument("--course", required=True)
    p_works.add_argument("--status", default="all")

    p_wd = sub.add_parser("work-detail", help="读取作业题目与解析")
    p_wd.add_argument("--course", required=True)
    p_wd.add_argument("--work-id", required=True)
    p_wd.add_argument("--only-wrong", action="store_true")
    p_wd.add_argument("--export", default="inline", choices=("inline", "markdown", "json"))

    p_aw = sub.add_parser("all-works", help="单请求拉取全局作业总表")
    p_aw.add_argument("--course", default="")
    p_aw.add_argument("--status", default="")

    p_act = sub.add_parser("activities", help="列出课程 mobilelearn 活动")
    p_act.add_argument("--course", required=True)
    p_act.add_argument("--type", default="", help="例如 35(分组任务) 或 42(随堂练习)")

    p_ad = sub.add_parser("activity-detail", help="查看分组任务或随堂练习详情")
    p_ad.add_argument("--course", required=True)
    p_ad.add_argument("--active-id", required=True)

    p_ex = sub.add_parser("exams", help="列出课程考试或历史已完成考试")
    p_ex.add_argument("--course", default="")
    p_ex.add_argument("--done", action="store_true", help="查看全局已完成历史考试(status=3)")

    p_nt = sub.add_parser("notices", help="查询通知中心或课程通知")
    p_nt.add_argument("--course", default="")
    p_nt.add_argument("--keyword", default="")
    p_nt.add_argument("--limit", type=int, default=30)

    p_dl = sub.add_parser("deadlines", help="跨课程统计近期未交截止时间")
    p_dl.add_argument("--days", type=int, default=14)

    p_sch = sub.add_parser("schedule", help="查询课表或导出 .ics")
    p_sch.add_argument("--week", type=int, default=0)
    p_sch.add_argument("--full", action="store_true")
    p_sch.add_argument("--ics", action="store_true")

    p_pan = sub.add_parser("pan", help="浏览个人云盘目录")
    p_pan.add_argument("--folder-id", default="")

    p_down = sub.add_parser("download", help="下载已注册资源")
    p_down.add_argument("--resource-id", required=True)
    p_down.add_argument("--subdir", default="")
    p_down.add_argument("--filename", default="")
    p_down.add_argument("--preserve-structure", action="store_true")
    p_down.add_argument("--on-conflict", default="skip", choices=("error", "skip", "rename"))

    p_diff = sub.add_parser("diff", help="比对学习通作业与本地课程仓库")
    p_diff.add_argument("diff_args", nargs=argparse.REMAINDER)

    return parser


def run_cli(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = settings or Settings()

    if args.command in (None, "serve"):
        return 0
    if args.command == "login":
        return _cmd_login(args, cfg)
    if args.command == "auth" and args.auth_command == "import":
        return _cmd_auth_import(args, cfg)
    if args.command == "doctor":
        return _cmd_doctor(args, cfg)
    if args.command == "init":
        return _cmd_init(args, cfg)
    if args.command == "font" and args.font_command == "build-table":
        return _cmd_font_build(args, cfg)
    if args.command in (
        "courses",
        "materials",
        "chapters",
        "chapter-content",
        "works",
        "work-detail",
        "all-works",
        "activities",
        "activity-detail",
        "exams",
        "notices",
        "deadlines",
        "schedule",
        "pan",
        "download",
        "diff",
    ):
        return _cmd_query(args, cfg)
    parser.print_help()
    return 2
