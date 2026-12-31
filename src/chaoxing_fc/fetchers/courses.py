"""Courses, course menu, materials, page inspection, and object registration fetchers."""

from __future__ import annotations

import json
import re
import time
from collections import deque
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from ..errors import (
    AMBIGUOUS_COURSE,
    COURSE_NOT_FOUND,
    INVALID_INPUT,
    PARSE_FAILED,
    ChaoxingAuthError,
    ChaoxingError,
)
from ..parsers.chapters import parse_course_menu
from ..parsers.materials import is_materials_url, parse_materials, update_query
from ..parsers.parsing import object_url, parse_page
from ..session import ChaoxingSession

_SENSITIVE_QUERY_KEYS = frozenset(
    {"enc", "enc_task", "enc2", "openc", "token", "sign", "userid", "uid", "cpi"}
)


def _strip_sensitive_query(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    if not parts.query:
        return raw
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _SENSITIVE_QUERY_KEYS
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))


def http_err_msg(exc: Exception) -> str:
    if isinstance(exc, ChaoxingError):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return "网络请求失败"


def _channel_course_entries(channel: object) -> list[dict]:
    if not isinstance(channel, dict):
        return []
    content = channel.get("content", {})
    if not isinstance(content, dict):
        return []
    block = content.get("course", {})
    course_data = block.get("data", []) if isinstance(block, dict) else []
    if not isinstance(course_data, list):
        return []
    raw_state = content.get("state")
    state = "ended" if raw_state == 1 else ("active" if raw_state == 0 else "")
    raw_role = content.get("roletype")
    role = "teacher" if raw_role == 1 else ("student" if raw_role == 3 else "")
    folder = str(channel.get("cataName") or "")
    entries: list[dict] = []
    for c in course_data:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        cid = str(c["id"])
        clz = str(content.get("id", ""))
        cpi = str(content.get("cpi", ""))
        url = _strip_sensitive_query(
            str(
                httpx.URL(
                    "https://mooc1.chaoxing.com/visit/stucoursemiddle",
                    params={"courseid": cid, "clazzid": clz, "cpi": cpi, "vc": "1"},
                )
            )
        )
        entries.append(
            {
                "name": c.get("name", ""),
                "course_id": cid,
                "clazz_id": clz,
                "cpi": cpi,
                "vc": "1",
                "url": url,
                "teacher": str(c.get("teacherfactor") or ""),
                "schools": str(c.get("schools") or ""),
                "state": state,
                "role": role,
                "folder": folder,
            }
        )
    return entries


async def try_get_page(session: ChaoxingSession, url: str) -> tuple[str, str] | None:
    try:
        return await session.get_page(url)
    except httpx.HTTPStatusError as e:
        if e.response.status_code not in (404, 405, 500, 502, 503):
            raise
        return None
    except ChaoxingAuthError:
        raise
    except ChaoxingError:
        return None


async def list_courses(
    session: ChaoxingSession, keyword: str = "", include_ended: bool = True
) -> list[dict]:
    text, _ = await session.get_page("https://mooc1-api.chaoxing.com/mycourse/backclazzdata")
    try:
        data = json.loads(text)
    except ValueError:
        raise ChaoxingError("课程接口未返回 JSON，请检查登录状态。", code=PARSE_FAILED) from None
    if not isinstance(data, dict) or not isinstance(data.get("channelList"), list):
        raise ChaoxingError("课程接口结构变化或登录失效，未获得 channelList。", code=PARSE_FAILED)
    courses = [item for ch in data["channelList"] for item in _channel_course_entries(ch)]
    session.courses_cache = (time.monotonic(), courses)
    result = courses if include_ended else [c for c in courses if c["state"] != "ended"]
    if keyword:
        kw = keyword.casefold()
        result = [
            c
            for c in result
            if kw in " ".join((c["name"], c["teacher"], c["folder"], c["course_id"], c["clazz_id"])).casefold()
        ]
    return result


async def get_courses_cached(session: ChaoxingSession) -> list[dict]:
    await session.load_cookies()
    if session.courses_cache is not None:
        ts, cached = session.courses_cache
        if time.monotonic() - ts < 120.0:
            return cached
    return await list_courses(session)


def _match_course_candidates(all_courses: list[dict], course_ref: str, class_id: str) -> list[dict]:
    if course_ref.isdecimal():
        return [
            c for c in all_courses
            if c["course_id"] == course_ref and (not class_id or c["clazz_id"] == class_id)
        ]
    exact = [c for c in all_courses if c["name"] == course_ref]
    pool = exact or [c for c in all_courses if course_ref.casefold() in c["name"].casefold()]
    return [c for c in pool if not class_id or c["clazz_id"] == class_id]


async def resolve_course(
    session: ChaoxingSession, course_ref: str, class_id: str = ""
) -> dict:
    ref = str(course_ref).strip()
    if not ref or (class_id and not class_id.isdecimal()):
        raise ChaoxingError("课程参数无效，请提供课程名或数字 course_id。", code=INVALID_INPUT)
    courses = _match_course_candidates(await get_courses_cached(session), ref, class_id)
    if not courses:
        raise ChaoxingError(
            "未找到匹配的课程，请先运行 chaoxing-fc courses 确认课程名或 course_id。",
            code=COURSE_NOT_FOUND,
        )
    if len(courses) > 1:
        raise ChaoxingError(
            "存在多个同名课程或教学班，请指定数字 course_id 与 clazz_id。",
            code=AMBIGUOUS_COURSE,
            details={
                "candidates": [
                    {
                        "course_id": c["course_id"],
                        "clazz_id": c["clazz_id"],
                        "name": c["name"],
                        "teacher": c["teacher"],
                        "state": c["state"],
                    }
                    for c in courses
                ]
            },
        )
    return courses[0]


def register_attachments(
    session: ChaoxingSession,
    raw_files: list[dict],
    course_name: str,
    folder_path: str,
    warnings: list[str] | None = None,
) -> list[dict]:
    """Register a list of attachment dicts with session resource cache."""
    out: list[dict] = []
    for f in raw_files:
        try:
            reg = session.register({**f, "course_name": course_name, "folder_path": folder_path})
            out.append(
                {
                    "filename": reg["filename"],
                    "object_id": reg.get("object_id", ""),
                    "resource_id": reg["resource_id"],
                    "downloadable": True,
                }
            )
        except ChaoxingError as exc:
            if warnings is not None:
                warnings.append(str(exc))
    return out


def register_quiz_images(
    session: ChaoxingSession,
    questions: list[dict],
    course_name: str,
    folder_path: str,
) -> list[dict]:
    """Register question/option images for safe local download."""
    resources: list[dict] = []
    seen_urls: set[str] = set()
    for q in questions:
        for idx, img_url in enumerate(q.get("images") or [], 1):
            if not img_url or img_url in seen_urls:
                continue
            seen_urls.add(img_url)
            tail = urlsplit(img_url).path.rsplit("/", 1)[-1] or f"img_{idx}.png"
            if "." not in tail:
                tail = f"{tail}.png"
            fname = f"q{q.get('index', '0')}_{idx}_{tail}"
            try:
                reg = session.register(
                    {
                        "url": img_url,
                        "filename": fname,
                        "course_name": course_name,
                        "folder_path": folder_path,
                    },
                    download=True,
                )
                resources.append(
                    {
                        "question_index": q.get("index", ""),
                        "url": img_url,
                        "filename": reg["filename"],
                        "resource_id": reg["resource_id"],
                    }
                )
            except ChaoxingError:
                pass
    return resources


def _studentstudy_cards_url(url: str) -> str | None:
    parts = urlsplit(url)
    if not re.search(r"/mycourse/studentstudy(?:/|$)", parts.path, re.I):
        return None
    query = {k.lower(): v[0] for k, v in parse_qs(parts.query).items()}
    cid = query.get("courseid", "")
    clz = query.get("clazzid") or query.get("classid", "")
    kid = query.get("knowledgeid") or query.get("chapterid", "")
    if not (cid and clz and kid):
        return None
    params = {
        "clazzid": clz,
        "courseid": cid,
        "knowledgeid": kid,
        "num": query.get("num", "0"),
        "ut": "s",
    }
    for key in ("cpi", "openc"):
        if query.get(key):
            params[key] = query[key]
    base = urlunsplit((parts.scheme, parts.netloc, "/knowledge/cards", "", ""))
    return update_query(base, **params)


async def _fetch_with_cards_fallback(session: ChaoxingSession, url: str) -> tuple[str, str, str]:
    try:
        text, final_url = await session.get_page(url)
        return text, final_url, ""
    except ChaoxingError as exc:
        cards_url = _studentstudy_cards_url(url)
        if not cards_url:
            raise
        try:
            text, final_url = await session.get_page(cards_url)
        except (ChaoxingError, httpx.HTTPStatusError) as sub_exc:
            raise ChaoxingError(
                "章节学习页及卡片接口均触发浏览器环境校验或无权限，请在浏览器打开该章节完成验证后更新 Cookie。",
                code=exc.code,
                retryable=True,
            ) from sub_exc
        return text, final_url, "章节学习页触发校验，已自动回退直连 /knowledge/cards 解析；"


def _collect_safe_files_and_links(session: ChaoxingSession, parsed: dict) -> tuple[list[dict], list[dict], int]:
    files, links, skipped = [], [], 0
    for item in parsed["files"]:
        try:
            files.append(session.register(item))
        except ChaoxingError:
            skipped += 1
    for item in parsed["links"]:
        try:
            session.validate_url(item["url"])
            links.append(item)
        except ChaoxingError:
            skipped += 1
    return files, links, skipped


def _register_materials(session: ChaoxingSession, parsed: dict, url: str) -> dict:
    files = []
    for item in parsed["files"]:
        if item["downloadable"]:
            try:
                item = session.register(item)
            except ChaoxingError as e:
                item = {**item, "downloadable": False, "download_disabled_reason": "registration_failed", "url": ""}
                parsed["warnings"].append(str(e))
        files.append(item)
    links = list(parsed["links"])
    links.extend({"name": f["name"], "url": f["url"]} for f in parsed["folders"])
    if parsed["next_page_url"]:
        links.append({"name": "下一页", "url": parsed["next_page_url"]})
    safe_links = []
    for link in links:
        try:
            session.validate_url(link["url"])
            safe_links.append(link)
        except ChaoxingError:
            pass
    out = {k: v for k, v in parsed.items() if k != "files"}
    return {
        **out,
        "items": files,
        "links": safe_links,
        "url": url,
    }


async def inspect_page(session: ChaoxingSession, url: str) -> dict:
    text, final_url, fallback_note = await _fetch_with_cards_fallback(session, url)
    if is_materials_url(final_url):
        materials = parse_materials(text, final_url)
        if materials.pop("recognized"):
            return _register_materials(session, materials, final_url)
    parsed = parse_page(text, final_url)
    files, links, skipped = _collect_safe_files_and_links(session, parsed)
    return {
        "url": final_url,
        "title": parsed["title"],
        "files": files,
        "links": links,
        "skipped_links": skipped,
        "note": f"{fallback_note}仅解析当前页面；不执行 JavaScript。",
    }


async def _material_page(session: ChaoxingSession, url: str) -> dict:
    text, final_url = await session.get_page(url)
    parsed = parse_materials(text, final_url)
    if not parsed.pop("recognized"):
        raise ChaoxingError(
            "未识别资料列表（可能仍在加载、无权限或平台结构变化），不能视为空目录。",
            code=PARSE_FAILED,
        )
    return _register_materials(session, parsed, final_url)


def _tag_resource_meta(
    session: ChaoxingSession, files: list[dict], course_name: str, folder_path: str = ""
) -> None:
    for item in files:
        rid = item.get("resource_id")
        if rid and rid in session.resources:
            session.resources[rid]["course_name"] = course_name
            if folder_path:
                session.resources[rid]["folder_path"] = folder_path


async def _material_root(session: ChaoxingSession, course: dict) -> dict:
    cid, clz = course["course_id"], course["clazz_id"]
    url = update_query(
        "https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist",
        courseid=cid, clazzid=clz, cpi=course["cpi"], ut="s", pages=1,
    )
    page = None
    try:
        page = await _material_page(session, url)
    except httpx.HTTPStatusError as e:
        if e.response.status_code not in (404, 405, 500, 502, 503):
            raise
    except ChaoxingError as e:
        if not str(e).startswith("未识别资料列表"):
            raise
    if page is None:
        home = await inspect_page(session, course["url"])
        entry = next((lk["url"] for lk in home["links"] if is_materials_url(lk["url"])), "")
        if not entry:
            raise ChaoxingError("课程主页未发现资料入口。", code=PARSE_FAILED)
        page = await _material_page(session, entry)
    session.material_base_cache[(cid, clz)] = {
        "url": page["url"], "course_id": cid, "clazz_id": clz, "course_name": course["name"],
    }
    _tag_resource_meta(session, page["items"], course["name"])
    return {**page, "course_id": cid, "clazz_id": clz, "course_name": course["name"]}


async def list_course_materials(
    session: ChaoxingSession,
    course_ref: str,
    class_id: str = "",
    folder_id: str = "0",
    folder_enc: str = "",
    page: int = 1,
) -> dict:
    if not folder_id.isdecimal() or not 1 <= page <= 10000:
        raise ChaoxingError("folder_id 必须是数字，page 必须在 1～10000 之间。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    if folder_id == "0" and page == 1:
        return await _material_root(session, course)
    cid, clz = course["course_id"], course["clazz_id"]
    cached_base = session.material_base_cache.get((cid, clz))
    if cached_base is not None and (folder_id == "0" or folder_enc):
        base = cached_base
    else:
        root = await _material_root(session, course)
        if folder_id != "0" and not folder_enc:
            folder = next((f for f in root["folders"] if f["folder_id"] == folder_id), None)
            if not folder:
                raise ChaoxingError(
                    "子文件夹请提供父目录返回的 folder_id 和 folder_enc。",
                    code=INVALID_INPUT,
                )
            folder_enc = folder["folder_enc"]
        base = root
    url = update_query(
        base["url"], dataId=folder_id, pages=page,
        **({"enc": folder_enc} if folder_enc else {}),
    )
    result = await _material_page(session, url)
    _tag_resource_meta(session, result["items"], base["course_name"])
    return {**result, **{k: base[k] for k in ("course_id", "clazz_id", "course_name")}}


def _collect_material_files(
    session: ChaoxingSession,
    raw_files: list[dict],
    path: str,
    keyword: str,
    include_urls: bool,
    course_name: str,
    seen_files: set[str],
    files: list[dict],
) -> None:
    key_cf = keyword.casefold()
    for item in raw_files:
        file_key = item.get("object_id") or item["data_id"]
        if file_key in seen_files:
            continue
        seen_files.add(file_key)
        if key_cf in (path + "/" + item["filename"]).casefold():
            _tag_resource_meta(session, [item], course_name, path)
            entry = {**item, "folder_path": path}
            if not include_urls:
                entry.pop("url", None)
            files.append(entry)


def _collect_material_links(
    result: dict,
    path: str,
    keyword: str,
    seen_links: set[tuple[str, str]],
    links: list[dict],
) -> None:
    skip_urls = {f["url"] for f in result["folders"]}
    if result.get("next_page_url"):
        skip_urls.add(result["next_page_url"])
    key_cf = keyword.casefold()
    for link in result.get("links", []):
        raw_url = str(link.get("url") or "")
        if not raw_url or raw_url in skip_urls:
            continue
        clean_url = _strip_sensitive_query(raw_url)
        dedupe_key = (path, clean_url)
        if dedupe_key in seen_links:
            continue
        seen_links.add(dedupe_key)
        name = str(link.get("name") or "")
        if key_cf in (path + "/" + name).casefold():
            links.append({**link, "url": clean_url, "folder_path": path})


def _enqueue_material_results(
    session: ChaoxingSession,
    result: dict,
    path: str,
    depth: int,
    max_depth: int,
    keyword: str,
    include_urls: bool,
    course_name: str,
    seen_files: set[str],
    seen_folders: set[str],
    files: list[dict],
    folders: list[dict],
    queue: deque,
) -> bool:
    _collect_material_files(session, result["items"], path, keyword, include_urls, course_name, seen_files, files)
    depth_limited = False
    for folder in result["folders"]:
        if folder["folder_id"] in seen_folders:
            continue
        seen_folders.add(folder["folder_id"])
        child_path = path + "/" + folder["name"] if path else folder["name"]
        emitted_folder = dict(folder)
        emitted_folder.pop("folder_enc", None)
        emitted_folder["url"] = _strip_sensitive_query(str(folder.get("url") or ""))
        emitted_folder["folder_path"] = child_path
        folders.append(emitted_folder)
        if depth < max_depth:
            queue.append((folder["url"], child_path, depth + 1, None))
        else:
            depth_limited = True
    if result["has_more"]:
        queue.append((result["next_page_url"], path, depth, None))
    return depth_limited


async def find_course_materials(
    session: ChaoxingSession,
    course_ref: str,
    class_id: str = "",
    keyword: str = "",
    max_depth: int = 8,
    max_pages: int = 100,
    include_urls: bool = False,
) -> dict:
    if not 0 <= max_depth <= 20 or not 1 <= max_pages <= 500:
        raise ChaoxingError("max_depth 必须为 0～20，max_pages 必须为 1～500。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    root = await _material_root(session, course)
    queue: deque = deque([(root["url"], "", 0, root)])
    seen_pages, seen_folders, seen_files, seen_links = set(), {"0"}, set(), set()
    files, folders, links, errors, warnings = [], [], [], [], []
    pages_read, depth_limited = 0, False
    while queue and pages_read < max_pages:
        url, path, depth, cached = queue.popleft()
        pages_read += 1
        try:
            result = cached if cached is not None else await _material_page(session, url)
        except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
            errors.append({"folder_path": path, "error": http_err_msg(e)})
            continue
        key = (result["folder_id"], result["page"])
        if key in seen_pages:
            errors.append({"folder_path": path, "error": "接口重复返回已读取页面，已停止重复遍历。"})
            continue
        seen_pages.add(key)
        warnings.extend(result["warnings"])
        _collect_material_links(result, path, keyword, seen_links, links)
        if _enqueue_material_results(
            session, result, path, depth, max_depth, keyword, include_urls,
            root["course_name"], seen_files, seen_folders, files, folders, queue,
        ):
            depth_limited = True
    if queue:
        warnings.append(f"达到页数上限（{max_pages}），部分目录未扫描。")
    if depth_limited:
        warnings.append(f"达到目录深度上限（{max_depth}），更深子目录未展开。")
    return {
        "course_id": root["course_id"],
        "clazz_id": root["clazz_id"],
        "course_name": root["course_name"],
        "items": files,
        "folders": folders,
        "links": links,
        "keyword": keyword,
        "pages_read": pages_read,
        "complete": not (errors or queue or depth_limited),
        "errors": errors,
        "warnings": warnings,
    }


async def get_course_menu(session: ChaoxingSession, course: dict) -> dict:
    cache_key = (course["course_id"], course["clazz_id"])
    cached = session.course_menu_cache.get(cache_key)
    if cached is not None and (cached.get("work_enc") or cached.get("exam_enc")):
        return cached
    mooc2_url = update_query(
        "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse",
        courseid=course["course_id"], clazzid=course["clazz_id"], cpi=course["cpi"], ut="s",
    )
    page = await try_get_page(session, mooc2_url)
    menu = parse_course_menu(*page) if page else {
        "hidden": {}, "work_enc": "", "exam_enc": "", "enc": "", "openc": "", "bbs_id": "", "links": {},
    }
    if not (menu["work_enc"] or menu["exam_enc"]):
        fallback_url = update_query(
            "https://mooc1-1.chaoxing.com/mooc-ans/visit/stucoursemiddle",
            courseid=course["course_id"], clazzid=course["clazz_id"], vc="1",
            cpi=course["cpi"], ismooc2="1", v="2",
        )
        for url in dict.fromkeys([fallback_url, course["url"]]):
            fb = await try_get_page(session, url)
            if fb is None:
                continue
            cand = parse_course_menu(*fb)
            if cand["work_enc"] or cand["exam_enc"] or cand["bbs_id"] or cand["links"]:
                menu = {
                    **menu, **cand,
                    "hidden": {**menu.get("hidden", {}), **cand.get("hidden", {})},
                    "links": {**menu.get("links", {}), **cand.get("links", {})},
                }
                break
    session.course_menu_cache[cache_key] = menu
    return menu


async def resolve_object(session: ChaoxingSession, object_id: str, filename: str = "") -> dict:
    if not re.fullmatch(r"[\w-]{1,128}", object_id):
        raise ChaoxingError("object_id 格式无效。", code=INVALID_INPUT)
    await session.load_cookies()
    return session.register(
        {"url": object_url(object_id), "object_id": object_id, "filename": filename or object_id}
    )


def _strip_url_query(raw: object) -> str:
    url = str(raw or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _as_optional_int(val: object) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, str) and val.isdigit():
        return int(val)
    return None


async def preview_object(session: ChaoxingSession, object_id: str) -> dict:
    """Read-only official viewer metadata for a Chaoxing object (strips query/signature params)."""
    oid = object_id.strip().removeprefix("object:")
    if not re.fullmatch(r"[\w-]{1,128}", oid):
        raise ChaoxingError("object_id 格式无效。", code=INVALID_INPUT)
    text, _ = await session.get_page(
        f"https://mooc1.chaoxing.com/ananas/status/{oid}",
        extra_headers={"Referer": "https://mooc1.chaoxing.com/ananas/modules/pdf/index.html"},
    )
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ChaoxingError("预览状态接口未返回 JSON。", code=PARSE_FAILED) from exc
    if not isinstance(data, dict):
        raise ChaoxingError("预览状态接口返回格式异常。", code=PARSE_FAILED)
    return {
        "object_id": str(data.get("objectid") or oid),
        "filename": str(data.get("filename") or ""),
        "status": str(data.get("status") or ""),
        "page_count": _as_optional_int(data.get("pagenum")),
        "size_bytes": _as_optional_int(data.get("length")),
        "preview_url": object_url(oid),
        "viewer_url": _strip_url_query(data.get("http")),
        "thumb_url": _strip_url_query(data.get("thumb")),
    }
