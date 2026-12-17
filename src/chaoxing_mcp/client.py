"""Async read-only Chaoxing client facade."""

import json
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlsplit, urlunsplit

import httpx

from .config import Settings
from .downloader import download_resource
from .errors import (
    AMBIGUOUS_COURSE,
    COURSE_NOT_FOUND,
    INVALID_INPUT,
    PARSE_FAILED,
    UNSAFE_OPERATION,
    ChaoxingAuthError,
    ChaoxingError,
)
from .exporter import export_quizzes_to_file, filter_wrong_quizzes
from .font_decoder import FontDecoder
from .parsers.activities import (
    parse_activities_json,
    parse_group_task_html,
    parse_inclass_quiz_json,
    parse_pan_files_json,
    parse_schedule_json,
    render_schedule_ics,
)
from .parsers.assignments import parse_assignments_list, parse_stu_work_list
from .parsers.chapters import (
    parse_card_count,
    parse_chapter_cards,
    parse_chapters,
    parse_course_menu,
)
from .parsers.course_extras import (
    parse_course_stats,
    parse_topic_replies,
    parse_topics_json,
    parse_wrong_questions_html,
)
from .parsers.exams import is_safe_exam_review_url, parse_exams_list
from .parsers.materials import is_materials_url, parse_materials, update_query
from .parsers.notices import parse_notices_html, parse_notices_json
from .parsers.parsing import object_url, parse_page
from .parsers.quizzes import parse_quiz_page
from .session import ChaoxingSession

ProgressCallback = Callable[[int, int, str], Awaitable[None]]

_CHINA_TZ = timezone(timedelta(hours=8))


def _http_err_msg(exc: Exception) -> str:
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
        params = {
            "courseid": str(c["id"]),
            "clazzid": str(content.get("id", "")),
            "cpi": str(content.get("cpi", "")),
            "vc": "1",
        }
        url = str(httpx.URL("https://mooc1.chaoxing.com/visit/stucoursemiddle", params=params))
        entries.append(
            {
                "name": c.get("name", ""),
                **params,
                "url": url,
                "teacher": str(c.get("teacherfactor") or ""),
                "schools": str(c.get("schools") or ""),
                "state": state,
                "role": role,
                "folder": folder,
            }
        )
    return entries


async def _report(
    progress: ProgressCallback | None, current: int, total: int, message: str
) -> None:
    if progress is not None:
        await progress(current, total, message)


class ChaoxingClient:
    """Async read-only Chaoxing client for courses, files, quizzes, assignments, exams, and notices."""

    def __init__(self, settings: Settings, transport=None):
        self.session = ChaoxingSession(settings, transport=transport)
        self.font_decoder = FontDecoder(
            settings.font_table_file, settings.font_ref_file
        )

    @property
    def settings(self) -> Settings:
        return self.session.settings

    @property
    def resources(self) -> dict[str, dict]:
        return self.session.resources

    @property
    def http(self) -> httpx.AsyncClient:
        return self.session.http

    async def aclose(self) -> None:
        await self.session.aclose()

    def validate_url(self, url: str, download: bool = False) -> None:
        self.session.validate_url(url, download=download)

    async def load_cookies(self) -> None:
        await self.session.load_cookies()

    def register(self, item: dict, download: bool = True) -> dict:
        return self.session.register(item, download=download)

    async def get_page(
        self, url: str, extra_headers: dict[str, str] | None = None
    ) -> tuple[str, str]:
        return await self.session.get_page(url, extra_headers=extra_headers)

    async def list_courses(
        self, keyword: str = "", include_ended: bool = True
    ) -> list[dict]:
        text, _ = await self.get_page("https://mooc1-api.chaoxing.com/mycourse/backclazzdata")
        try:
            data = json.loads(text)
        except ValueError:
            raise ChaoxingError("课程接口未返回 JSON，请检查登录状态。", code=PARSE_FAILED) from None
        if not isinstance(data, dict) or not isinstance(data.get("channelList"), list):
            raise ChaoxingError("课程接口结构变化或登录失效，未获得 channelList。", code=PARSE_FAILED)
        courses = [item for ch in data["channelList"] for item in _channel_course_entries(ch)]
        self.session.courses_cache = (time.monotonic(), courses)
        result = courses if include_ended else [c for c in courses if c["state"] != "ended"]
        if keyword:
            kw = keyword.casefold()
            result = [
                c
                for c in result
                if kw in " ".join((c["name"], c["teacher"], c["folder"], c["courseid"], c["clazzid"])).casefold()
            ]
        return result

    async def _get_courses_cached(self) -> list[dict]:
        await self.load_cookies()
        if self.session.courses_cache is not None:
            ts, cached = self.session.courses_cache
            if time.monotonic() - ts < 120.0:
                return cached
        return await self.list_courses()

    async def _resolve_course(self, course_id: str, class_id: str = "") -> dict:
        if not course_id.isdecimal() or (class_id and not class_id.isdecimal()):
            raise ChaoxingError(
                "course_id 和 class_id 必须为课程列表返回的数字 ID。",
                code=INVALID_INPUT,
            )
        courses = [
            c
            for c in await self._get_courses_cached()
            if c["courseid"] == course_id and (not class_id or c["clazzid"] == class_id)
        ]
        if not courses:
            raise ChaoxingError(
                "未找到匹配的课程，请先调用 list_courses 确认 course_id 与 class_id。",
                code=COURSE_NOT_FOUND,
            )
        if len(courses) > 1:
            raise ChaoxingError(
                "存在多个同名课程或教学班，请先 list_courses 并指定正确的 class_id。",
                code=AMBIGUOUS_COURSE,
                details={
                    "candidates": [
                        {
                            "courseid": c["courseid"],
                            "clazzid": c["clazzid"],
                            "name": c["name"],
                            "teacher": c["teacher"],
                            "state": c["state"],
                        }
                        for c in courses
                    ]
                },
            )
        return courses[0]

    @staticmethod
    def _studentstudy_cards_url(url: str) -> str | None:
        parts = urlsplit(url)
        if not re.search(r"/mycourse/studentstudy(?:/|$)", parts.path, re.I):
            return None
        query = {k.lower(): v[0] for k, v in parse_qs(parts.query).items()}
        course_id = query.get("courseid", "")
        class_id = query.get("clazzid") or query.get("classid", "")
        chapter_id = query.get("knowledgeid") or query.get("chapterid", "")
        if not (course_id and class_id and chapter_id):
            return None
        params = {
            "clazzid": class_id,
            "courseid": course_id,
            "knowledgeid": chapter_id,
            "num": query.get("num", "0"),
            "ut": "s",
        }
        for key in ("cpi", "openc"):
            if query.get(key):
                params[key] = query[key]
        base = urlunsplit((parts.scheme, parts.netloc, "/knowledge/cards", "", ""))
        return update_query(base, **params)

    async def _fetch_with_cards_fallback(self, url: str) -> tuple[str, str, str]:
        try:
            text, final_url = await self.get_page(url)
            return text, final_url, ""
        except ChaoxingError as exc:
            cards_url = self._studentstudy_cards_url(url)
            if not cards_url:
                raise
            try:
                text, final_url = await self.get_page(cards_url)
            except (ChaoxingError, httpx.HTTPStatusError) as sub_exc:
                raise ChaoxingError(
                    "章节学习页及卡片接口均触发浏览器环境校验或无权限，请在浏览器打开该章节完成验证后更新 Cookie。",
                    code=exc.code,
                    retryable=True,
                ) from sub_exc
            return text, final_url, "章节学习页触发校验，已自动回退直连 /knowledge/cards 解析；"

    def _collect_safe_files_and_links(self, parsed: dict) -> tuple[list[dict], list[dict], int]:
        files, links, skipped = [], [], 0
        for item in parsed["files"]:
            try:
                files.append(self.register(item))
            except ChaoxingError:
                skipped += 1
        for item in parsed["links"]:
            try:
                self.validate_url(item["url"])
                links.append(item)
            except ChaoxingError:
                skipped += 1
        return files, links, skipped

    async def inspect_page(self, url: str) -> dict:
        text, final_url, fallback_note = await self._fetch_with_cards_fallback(url)
        if is_materials_url(final_url):
            materials = parse_materials(text, final_url)
            if materials.pop("recognized"):
                return self._register_materials(materials, final_url)
        parsed = parse_page(text, final_url)
        files, links, skipped = self._collect_safe_files_and_links(parsed)
        return {
            "url": final_url,
            "title": parsed["title"],
            "files": files,
            "links": links,
            "skipped_links": skipped,
            "note": (
                f"{fallback_note}仅解析当前页面。可继续 inspect_page 浏览 links 中的目录、分页和 iframe；不执行 JavaScript。"
            ),
        }

    def _register_materials(self, parsed: dict, url: str) -> dict:
        files = []
        for item in parsed["files"]:
            if item["downloadable"]:
                try:
                    item = self.register(item)
                except ChaoxingError as e:
                    item = {**item, "downloadable": False, "url": ""}
                    parsed["warnings"].append(str(e))
            files.append(item)
        links = list(parsed["links"])
        links.extend({"name": f["name"], "url": f["url"]} for f in parsed["folders"])
        if parsed["next_page_url"]:
            links.append({"name": "下一页", "url": parsed["next_page_url"]})
        safe_links = []
        for link in links:
            try:
                self.validate_url(link["url"])
                safe_links.append(link)
            except ChaoxingError:
                pass
        return {
            **parsed,
            "files": files,
            "links": safe_links,
            "url": url,
            "note": "课程资料列表，已解析文件夹导航和分页。folders 可继续浏览，files 的 resource_id 可下载；不执行页面脚本。",
        }

    async def _material_page(self, url: str) -> dict:
        text, final_url = await self.get_page(url)
        parsed = parse_materials(text, final_url)
        if not parsed.pop("recognized"):
            raise ChaoxingError(
                "未识别资料列表（可能仍在加载、无权限或平台结构变化），不能视为空目录。",
                code=PARSE_FAILED,
            )
        return self._register_materials(parsed, final_url)

    def _tag_resource_meta(
        self, files: list[dict], course_name: str, folder_path: str = ""
    ) -> None:
        for item in files:
            rid = item.get("resource_id")
            if rid and rid in self.resources:
                self.resources[rid]["course_name"] = course_name
                if folder_path:
                    self.resources[rid]["folder_path"] = folder_path

    async def _material_root(self, course_id: str, class_id: str) -> dict:
        course = await self._resolve_course(course_id, class_id)
        url = update_query(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist",
            courseid=course_id,
            clazzid=course["clazzid"],
            cpi=course["cpi"],
            ut="s",
            pages=1,
        )
        try:
            page = await self._material_page(url)
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (404, 405, 500, 502, 503):
                raise
            page = None
        except ChaoxingError as e:
            if not str(e).startswith("未识别资料列表"):
                raise
            page = None
        if page is None:
            home = await self.inspect_page(course["url"])
            entry = next(
                (
                    link["url"]
                    for link in home["links"]
                    if is_materials_url(link["url"])
                ),
                "",
            )
            if not entry:
                raise ChaoxingError("课程主页未发现资料入口。", code=PARSE_FAILED)
            page = await self._material_page(entry)
        self.session.material_base_cache[(course_id, course["clazzid"])] = {
            "url": page["url"],
            "course_id": course_id,
            "class_id": course["clazzid"],
            "course_name": course["name"],
        }
        self._tag_resource_meta(page["files"], course["name"])
        return {
            **page,
            "course_id": course_id,
            "class_id": course["clazzid"],
            "course_name": course["name"],
        }

    async def list_course_materials(
        self,
        course_id: str,
        class_id: str = "",
        folder_id: str = "0",
        folder_enc: str = "",
        page: int = 1,
    ) -> dict:
        if not folder_id.isdecimal() or not 1 <= page <= 10000:
            raise ChaoxingError(
                "folder_id 必须是数字，page 必须在 1～10000 之间。",
                code=INVALID_INPUT,
            )
        if folder_id == "0" and page == 1:
            return await self._material_root(course_id, class_id)

        course = await self._resolve_course(course_id, class_id)
        cached_base = self.session.material_base_cache.get(
            (course_id, course["clazzid"])
        )
        if cached_base is not None and (folder_id == "0" or folder_enc):
            base = cached_base
        else:
            root = await self._material_root(course_id, class_id)
            if folder_id != "0" and not folder_enc:
                folder = next(
                    (f for f in root["folders"] if f["folder_id"] == folder_id), None
                )
                if folder:
                    folder_enc = folder["folder_enc"]
                else:
                    raise ChaoxingError(
                        "子文件夹请提供父目录返回的 folder_id 和 folder_enc，或直接 inspect_page(folder.url)。",
                        code=INVALID_INPUT,
                    )
            base = root

        url = update_query(
            base["url"],
            dataId=folder_id,
            pages=page,
            **({"enc": folder_enc} if folder_enc else {}),
        )
        result = await self._material_page(url)
        self._tag_resource_meta(result["files"], base["course_name"])
        return {
            **result,
            **{k: base[k] for k in ("course_id", "class_id", "course_name")},
        }

    def _collect_material_files(
        self,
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
            file_key = item["data_id"]
            if file_key in seen_files:
                continue
            seen_files.add(file_key)
            if key_cf in (path + "/" + item["filename"]).casefold():
                self._tag_resource_meta([item], course_name, path)
                entry = {**item, "folder_path": path}
                if not include_urls:
                    entry.pop("url", None)
                files.append(entry)

    def _enqueue_material_results(
        self,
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
        self._collect_material_files(result["files"], path, keyword, include_urls, course_name, seen_files, files)
        depth_limited = False
        for folder in result["folders"]:
            if folder["folder_id"] in seen_folders:
                continue
            seen_folders.add(folder["folder_id"])
            child_path = path + "/" + folder["name"] if path else folder["name"]
            folders.append({**folder, "folder_path": child_path})
            if depth < max_depth:
                queue.append((folder["url"], child_path, depth + 1, None))
            else:
                depth_limited = True
        if result["has_more"]:
            queue.append((result["next_page_url"], path, depth, None))
        return depth_limited

    async def find_course_materials(
        self,
        course_id: str,
        class_id: str = "",
        keyword: str = "",
        max_depth: int = 8,
        max_pages: int = 100,
        include_urls: bool = False,
        progress: ProgressCallback | None = None,
    ) -> dict:
        if not 0 <= max_depth <= 20 or not 1 <= max_pages <= 500:
            raise ChaoxingError("max_depth 必须为 0～20，max_pages 必须为 1～500。", code=INVALID_INPUT)
        root = await self._material_root(course_id, class_id)
        queue: deque = deque([(root["url"], "", 0, root)])
        seen_pages, seen_folders, seen_files = set(), {"0"}, set()
        files, folders, errors, warnings = [], [], [], []
        pages_read, depth_limited = 0, False
        while queue and pages_read < max_pages:
            url, path, depth, cached = queue.popleft()
            pages_read += 1
            await _report(progress, pages_read, max_pages, f"正在扫描资料目录：{path or '根目录'}")
            try:
                result = cached if cached is not None else await self._material_page(url)
            except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
                errors.append({"folder_path": path, "error": _http_err_msg(e)})
                continue
            key = (result["folder_id"], result["page"])
            if key in seen_pages:
                errors.append({"folder_path": path, "error": "接口重复返回已读取页面，已停止重复遍历。"})
                continue
            seen_pages.add(key)
            warnings.extend(result["warnings"])
            if self._enqueue_material_results(
                result, path, depth, max_depth, keyword, include_urls,
                root["course_name"], seen_files, seen_folders, files, folders, queue,
            ):
                depth_limited = True
        return {
            "course_id": course_id,
            "class_id": root["class_id"],
            "course_name": root["course_name"],
            "files": files,
            "folders": folders,
            "keyword": keyword,
            "pages_read": pages_read,
            "matched_files": len(files),
            "complete": not (errors or queue or depth_limited),
            "page_limit_reached": bool(queue),
            "depth_limit_reached": depth_limited,
            "errors": errors,
            "warnings": warnings,
        }

    async def _try_get_page(self, url: str) -> tuple[str, str] | None:
        try:
            return await self.get_page(url)
        except httpx.HTTPStatusError as e:
            if e.response.status_code not in (404, 405, 500, 502, 503):
                raise
            return None
        except ChaoxingAuthError:
            raise
        except ChaoxingError:
            return None

    async def _get_course_menu(self, course: dict) -> dict:
        cache_key = (course["courseid"], course["clazzid"])
        cached = self.session.course_menu_cache.get(cache_key)
        if cached is not None and (cached.get("work_enc") or cached.get("exam_enc")):
            return cached

        mooc2_url = update_query(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse",
            courseid=course["courseid"], clazzid=course["clazzid"], cpi=course["cpi"], ut="s",
        )
        page = await self._try_get_page(mooc2_url)
        menu = parse_course_menu(*page) if page else {
            "hidden": {}, "work_enc": "", "exam_enc": "", "enc": "", "openc": "", "bbs_id": "", "links": {},
        }
        if not (menu["work_enc"] or menu["exam_enc"]):
            fallback_url = update_query(
                "https://mooc1-1.chaoxing.com/mooc-ans/visit/stucoursemiddle",
                courseid=course["courseid"], clazzid=course["clazzid"], vc="1",
                cpi=course["cpi"], ismooc2="1", v="2",
            )
            for url in dict.fromkeys([fallback_url, course["url"]]):
                fb = await self._try_get_page(url)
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
        self.session.course_menu_cache[cache_key] = menu
        return menu

    async def _list_chapters_for_course(self, course: dict) -> dict:
        mooc2_url = update_query(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse",
            courseid=course["courseid"], clazzid=course["clazzid"], cpi=course["cpi"], ut="s",
        )
        parsed = None
        page = await self._try_get_page(mooc2_url)
        if page is not None:
            cand_menu = parse_course_menu(*page)
            cache_key = (course["courseid"], course["clazzid"])
            if cache_key not in self.session.course_menu_cache and (
                cand_menu["work_enc"] or cand_menu["exam_enc"]
            ):
                self.session.course_menu_cache[cache_key] = cand_menu
            cand = parse_chapters(*page)
            if cand["recognized"]:
                parsed = cand
        if parsed is None:
            text, final_url = await self.get_page(course["url"])
            parsed = parse_chapters(text, final_url)
            if not parsed["recognized"]:
                raise ChaoxingError(
                    "未识别课程章节目录（可能无权限或平台结构变化），不能视为空课程。",
                    code=PARSE_FAILED,
                )
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "chapter_count": len(parsed["chapters"]),
            "chapters": parsed["chapters"],
            "warnings": parsed["warnings"],
        }

    async def list_course_chapters(self, course_id: str, class_id: str = "") -> dict:
        course = await self._resolve_course(course_id, class_id)
        return await self._list_chapters_for_course(course)

    async def _probe_card_count(
        self, course: dict, chapter_id: str, max_cards: int, throttle: bool, warnings: list[str]
    ) -> tuple[int | None, bool]:
        ajax_url = update_query(
            "https://mooc1.chaoxing.com/mycourse/studentstudyAjax",
            courseId=course["courseid"], clazzid=course["clazzid"],
            chapterId=chapter_id, cpi=course["cpi"], verificationcode="", mooc2="1",
        )
        if throttle:
            await self.session.throttle()
        try:
            ajax_text, _ = await self.get_page(ajax_url)
            card_count = parse_card_count(ajax_text)
        except ChaoxingAuthError:
            raise
        except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
            warnings.append(f"章节 {chapter_id} 卡片数接口不可用，已进入卡片探测模式（最多 {max_cards} 张）：{e}")
            return None, True
        if card_count is None:
            warnings.append(f"章节 {chapter_id} 未返回明确卡片数，已进入卡片探测模式（最多 {max_cards} 张）。")
            return None, True
        if card_count > max_cards:
            warnings.append(f"章节 {chapter_id} 共有 {card_count} 张卡片，仅检查前 {max_cards} 张。")
        return card_count, False

    async def _fetch_chapter_cards(
        self,
        course: dict,
        chapter_id: str,
        max_cards: int = 20,
        throttle: bool = False,
    ) -> dict:
        warnings: list[str] = []
        errors: list[dict] = []
        card_count, probing = await self._probe_card_count(
            course, chapter_id, max_cards, throttle, warnings
        )
        if not probing and card_count == 0:
            return {"cards_checked": 0, "cards": [], "errors": errors, "warnings": warnings}

        limit = max_cards if probing else min(card_count or 0, max_cards)
        cards: list[dict] = []
        cards_checked = 0
        for num in range(limit):
            if throttle or num > 0:
                await self.session.throttle()
            cards_url = update_query(
                "https://mooc1.chaoxing.com/knowledge/cards",
                clazzid=course["clazzid"], courseid=course["courseid"],
                knowledgeid=chapter_id, num=num, ut="s", cpi=course["cpi"], mooc2="1",
            )
            try:
                ctext, cfinal_url = await self.get_page(cards_url)
            except ChaoxingAuthError:
                raise
            except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
                errors.append({"chapter_id": chapter_id, "card_index": num, "error": _http_err_msg(e)})
                if probing:
                    break
                cards_checked += 1
                continue
            card_data = parse_chapter_cards(ctext, cfinal_url)
            if probing and num > 0 and not card_data["has_marg"] and not card_data["text_content"]:
                break
            cards_checked += 1
            cards.append({"card_index": num, **card_data})
        return {"cards_checked": cards_checked, "cards": cards, "errors": errors, "warnings": warnings}

    async def _fetch_chapter_quizzes(
        self,
        course: dict,
        chapter_id: str,
        max_cards: int = 20,
        throttle: bool = False,
    ) -> dict:
        cards_res = await self._fetch_chapter_cards(
            course, chapter_id, max_cards=max_cards, throttle=throttle
        )
        warnings = list(cards_res["warnings"])
        errors = list(cards_res["errors"])
        seen_works: set[tuple[str, str]] = set()
        quizzes: list[dict] = []

        for card in cards_res["cards"]:
            num = card["card_index"]
            for work in card["works"]:
                wkey = (work["work_id"], work["job_id"])
                if wkey in seen_works:
                    continue
                seen_works.add(wkey)
                if throttle:
                    await self.session.throttle()
                try:
                    wtext, wfinal_url = await self.get_page(work["url"])
                except ChaoxingAuthError:
                    raise
                except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
                    message = (
                        str(e)
                        if isinstance(e, ChaoxingError)
                        else (
                            f"HTTP {e.response.status_code}"
                            if isinstance(e, httpx.HTTPStatusError)
                            else "网络请求失败"
                        )
                    )
                    errors.append(
                        {
                            "chapter_id": chapter_id,
                            "card_index": num,
                            "work_id": work["work_id"],
                            "title": work["title"],
                            "error": message,
                        }
                    )
                    continue
                parsed_quiz = parse_quiz_page(
                    wtext, wfinal_url, font_decoder=self.font_decoder
                )
                if not parsed_quiz["recognized"]:
                    errors.append(
                        {
                            "chapter_id": chapter_id,
                            "card_index": num,
                            "work_id": work["work_id"],
                            "title": work["title"],
                            "error": parsed_quiz["error"]
                            or "未识别测验页面结构（可能无权限或平台接口变化）。",
                        }
                    )
                    continue
                quiz_title = work["title"] or parsed_quiz["title"]
                quizzes.append(
                    {
                        "work_id": work["work_id"],
                        "job_id": work["job_id"],
                        "title": quiz_title,
                        "card_index": num,
                        "status": parsed_quiz["status"],
                        "full_score": parsed_quiz["full_score"],
                        "font_obfuscated": parsed_quiz["font_obfuscated"],
                        "font_decoded": parsed_quiz["font_decoded"],
                        "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
                        "question_count": len(parsed_quiz["questions"]),
                        "questions": parsed_quiz["questions"],
                        "warnings": parsed_quiz["warnings"],
                    }
                )
                warnings.extend(parsed_quiz["warnings"])

        return {
            "cards_checked": cards_res["cards_checked"],
            "quizzes": quizzes,
            "errors": errors,
            "warnings": warnings,
        }

    def _register_card_attachments(
        self,
        card: dict,
        course_name: str,
        folder_path: str,
        seen_oids: set[str],
        warnings: list[str],
    ) -> list[dict]:
        items: list[dict] = []
        num = card["card_index"]
        for att in card["attachments"]:
            oid = att["object_id"]
            if oid in seen_oids:
                continue
            seen_oids.add(oid)
            filename = att["name"] or oid
            url = object_url(oid)
            try:
                reg = self.register(
                    {
                        "url": url,
                        "object_id": oid,
                        "filename": filename,
                        "course_name": course_name,
                        "folder_path": folder_path,
                    }
                )
                items.append(
                    {
                        "card_index": num,
                        "type": att["type"],
                        "filename": filename,
                        "object_id": oid,
                        "size": att.get("size", ""),
                        "file_type": att.get("file_type", ""),
                        "downloadable": True,
                        "resource_id": reg["resource_id"],
                        "folder_path": folder_path,
                    }
                )
            except ChaoxingError as e:
                warnings.append(str(e))
                items.append(
                    {
                        "card_index": num,
                        "type": att["type"],
                        "filename": filename,
                        "object_id": oid,
                        "size": att.get("size", ""),
                        "file_type": att.get("file_type", ""),
                        "downloadable": False,
                        "folder_path": folder_path,
                    }
                )
        return items

    async def get_chapter_content(
        self, course_id: str, chapter_id: str, class_id: str = ""
    ) -> dict:
        if not chapter_id.isdecimal():
            raise ChaoxingError(
                "chapter_id 必须为章节列表返回的数字 ID。", code=INVALID_INPUT
            )
        course = await self._resolve_course(course_id, class_id)
        cards_res = await self._fetch_chapter_cards(course, chapter_id)
        warnings = list(cards_res["warnings"])
        seen_oids: set[str] = set()
        attachments: list[dict] = []
        text_sections: list[dict] = []
        quiz_summaries: list[dict] = []
        seen_works: set[tuple[str, str]] = set()
        folder_path = f"chapter_{chapter_id}"

        for card in cards_res["cards"]:
            attachments.extend(
                self._register_card_attachments(
                    card, course["name"], folder_path, seen_oids, warnings
                )
            )
            card_images: list[dict] = []
            for img_url in card["images"]:
                try:
                    reg = self.register(
                        {
                            "url": img_url,
                            "filename": "",
                            "course_name": course["name"],
                            "folder_path": folder_path,
                        }
                    )
                    card_images.append(
                        {"url": img_url, "resource_id": reg["resource_id"]}
                    )
                except ChaoxingError:
                    card_images.append({"url": img_url})
            if card["text_content"] or card_images:
                text_sections.append(
                    {
                        "card_index": card["card_index"],
                        "text": card["text_content"],
                        "images": card_images,
                    }
                )
            for work in card["works"]:
                wkey = (work["work_id"], work["job_id"])
                if wkey in seen_works:
                    continue
                seen_works.add(wkey)
                quiz_summaries.append(
                    {
                        "work_id": work["work_id"],
                        "job_id": work["job_id"],
                        "title": work["title"],
                        "card_index": card["card_index"],
                    }
                )

        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "chapter_id": chapter_id,
            "cards_checked": cards_res["cards_checked"],
            "attachment_count": len(attachments),
            "attachments": attachments,
            "text_sections": text_sections,
            "quizzes": quiz_summaries,
            "complete": not cards_res["errors"],
            "errors": cards_res["errors"],
            "warnings": warnings,
        }

    def _validate_chapter_ids(self, chapter_ids: list[str] | None) -> list[str] | None:
        if chapter_ids is None:
            return None
        wanted = list(dict.fromkeys(str(cid).strip() for cid in chapter_ids))
        if not wanted or not all(cid.isdecimal() for cid in wanted):
            raise ChaoxingError("chapter_ids 必须是非空的数字章节 ID 列表。", code=INVALID_INPUT)
        return wanted

    def _select_chapters(
        self,
        all_chapters: list[dict],
        wanted_ids: list[str] | None,
        keyword: str,
    ) -> tuple[list[dict], list[str]]:
        if wanted_ids is not None:
            by_id = {ch["chapter_id"]: ch for ch in all_chapters}
            return [by_id[c] for c in wanted_ids if c in by_id], [c for c in wanted_ids if c not in by_id]
        kw = keyword.casefold()
        matched = [
            ch
            for ch in all_chapters
            if not kw or kw in " ".join((ch["unit_number"], ch["unit_title"], ch["number"], ch["title"])).casefold()
        ]
        return matched, []

    def _collect_chapter_files_from_cards(
        self, cards: list[dict], course_name: str, ch: dict, kw: str, warnings: list[str]
    ) -> list[dict]:
        unit_label = " ".join(p for p in (ch["unit_number"], ch["unit_title"]) if p).strip()
        chap_label = " ".join(p for p in (ch["number"], ch["title"]) if p).strip()
        folder_path = "/".join(p for p in (unit_label, chap_label) if p)
        seen_oids: set[str] = set()
        out: list[dict] = []
        for card in cards:
            for att in card["attachments"]:
                oid = att["object_id"]
                if oid in seen_oids:
                    continue
                seen_oids.add(oid)
                if kw and kw not in (folder_path + "/" + (att["name"] or oid)).casefold():
                    continue
                for item in self._register_card_attachments(
                    {"card_index": card["card_index"], "attachments": [att]},
                    course_name, folder_path, set(), warnings,
                ):
                    out.append({"chapter_id": ch["chapter_id"], "chapter_number": ch["number"], "chapter_title": ch["title"], **item})
        return out

    async def find_course_chapter_files(
        self,
        course_id: str,
        class_id: str = "",
        keyword: str = "",
        chapter_ids: list[str] | None = None,
        max_chapters: int = 100,
        progress: ProgressCallback | None = None,
    ) -> dict:
        if not 1 <= max_chapters <= 300:
            raise ChaoxingError("max_chapters 必须在 1～300 之间。", code=INVALID_INPUT)
        wanted_ids = self._validate_chapter_ids(chapter_ids)
        course = await self._resolve_course(course_id, class_id)
        catalog = await self._list_chapters_for_course(course)
        all_chapters = catalog["chapters"]
        matched_list, missing = self._select_chapters(all_chapters, wanted_ids, "")
        target = matched_list[:max_chapters]
        warnings = list(catalog["warnings"])
        if missing:
            warnings.append(f"以下 chapter_id 未在课程章节目录中找到：{', '.join(missing)}")

        files, errors, chapters_scanned, stopped_early = [], [], 0, False
        kw = keyword.casefold()
        for idx, ch in enumerate(target):
            chapters_scanned += 1
            await _report(progress, idx + 1, len(target), f"正在扫描章节附件 {ch['number']} {ch['title']}".strip())
            try:
                cards_res = await self._fetch_chapter_cards(course, ch["chapter_id"], throttle=(idx > 0 or len(target) > 1))
            except ChaoxingAuthError as e:
                stopped_early = True
                errors.append({"chapter_id": ch["chapter_id"], "chapter_title": ch["title"], "error": f"{e} 已停止扫描剩余章节以防触发更多风控；建议使用 keyword 或 chapter_ids 缩小范围，或稍后重试。"})
                break
            files.extend(self._collect_chapter_files_from_cards(cards_res["cards"], course["name"], ch, kw, warnings))
            errors.extend(cards_res["errors"])
            warnings.extend(cards_res["warnings"])

        chapter_limit_reached = len(matched_list) > max_chapters
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "keyword": keyword,
            "total_chapters": len(all_chapters),
            "chapters_scanned": chapters_scanned,
            "matched_files": len(files),
            "files": files,
            "complete": not (errors or chapter_limit_reached or stopped_early),
            "chapter_limit_reached": chapter_limit_reached,
            "stopped_early": stopped_early,
            "errors": errors,
            "warnings": warnings,
        }

    async def get_chapter_quizzes(
        self,
        course_id: str,
        chapter_id: str,
        class_id: str = "",
        only_wrong: bool = False,
    ) -> dict:
        if not chapter_id.isdecimal():
            raise ChaoxingError(
                "chapter_id 必须为章节列表返回的数字 ID。", code=INVALID_INPUT
            )
        course = await self._resolve_course(course_id, class_id)
        fetched = await self._fetch_chapter_quizzes(course, chapter_id)
        quizzes = (
            filter_wrong_quizzes(fetched["quizzes"])
            if only_wrong
            else fetched["quizzes"]
        )
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "chapter_id": chapter_id,
            "cards_checked": fetched["cards_checked"],
            "only_wrong": only_wrong,
            "quiz_count": len(quizzes),
            "question_count": sum(q["question_count"] for q in quizzes),
            "quizzes": quizzes,
            "complete": not fetched["errors"],
            "errors": fetched["errors"],
            "warnings": fetched["warnings"],
        }

    def _format_quizzes_response(
        self,
        course: dict,
        quizzes: list[dict],
        base_meta: dict,
        export_format: str,
        offset: int,
        limit: int | None,
    ) -> dict:
        if export_format in ("markdown", "json"):
            export_info = export_quizzes_to_file(
                self.settings.download_dir,
                course["name"],
                f"quizzes_{course['courseid']}",
                quizzes,
                {"title": "章节测验题库", **base_meta},
                export_format,
            )
            return {
                **base_meta,
                **export_info,
                "quiz_count": len(quizzes),
                "question_count": sum(q["question_count"] for q in quizzes),
                "quiz_summaries": [{k: v for k, v in q.items() if k != "questions"} for q in quizzes],
            }
        total_quizzes = len(quizzes)
        sliced = quizzes[offset : offset + limit] if limit is not None else quizzes[offset:]
        return {
            **base_meta,
            "total_quizzes": total_quizzes,
            "offset": offset,
            "limit": limit,
            "has_more": (offset + len(sliced)) < total_quizzes,
            "quiz_count": len(sliced),
            "question_count": sum(q["question_count"] for q in sliced),
            "quizzes": sliced,
        }

    async def get_course_quizzes(
        self,
        course_id: str,
        class_id: str = "",
        keyword: str = "",
        chapter_ids: list[str] | None = None,
        max_chapters: int = 100,
        only_wrong: bool = False,
        export_format: str = "inline",
        offset: int = 0,
        limit: int | None = None,
        progress: ProgressCallback | None = None,
    ) -> dict:
        if not 1 <= max_chapters <= 300 or export_format not in ("inline", "markdown", "json") or offset < 0 or (limit is not None and limit < 1):
            raise ChaoxingError("get_course_quizzes 参数范围或格式无效。", code=INVALID_INPUT)
        wanted_ids = self._validate_chapter_ids(chapter_ids)
        course = await self._resolve_course(course_id, class_id)
        catalog = await self._list_chapters_for_course(course)
        all_chapters = catalog["chapters"]
        matched, missing = self._select_chapters(all_chapters, wanted_ids, keyword)
        target = matched[:max_chapters]
        warnings = list(catalog["warnings"])
        if missing:
            warnings.append(f"以下 chapter_id 未在课程章节目录中找到：{', '.join(missing)}")

        quizzes, errors, chapters_scanned, stopped_early = [], [], 0, False
        for idx, ch in enumerate(target):
            chapters_scanned += 1
            await _report(progress, idx + 1, len(target), f"正在扫描章节 {ch['number']} {ch['title']}".strip())
            try:
                fetched = await self._fetch_chapter_quizzes(course, ch["chapter_id"], throttle=(idx > 0 or len(target) > 1))
            except ChaoxingAuthError as e:
                stopped_early = True
                errors.append({"chapter_id": ch["chapter_id"], "chapter_title": ch["title"], "error": f"{e} 已停止扫描剩余章节以防触发更多风控；建议使用 keyword 或 chapter_ids 缩小范围，或稍后重试。"})
                break
            for q in fetched["quizzes"]:
                quizzes.append({"chapter_id": ch["chapter_id"], "chapter_number": ch["number"], "chapter_title": ch["title"], "unit_number": ch["unit_number"], "unit_title": ch["unit_title"], **q})
            errors.extend(fetched["errors"])
            warnings.extend(fetched["warnings"])

        if only_wrong:
            quizzes = filter_wrong_quizzes(quizzes)
        chapter_limit_reached = len(matched) > max_chapters
        base_meta = {
            "course_id": course["courseid"], "class_id": course["clazzid"], "course_name": course["name"],
            "keyword": keyword, "only_wrong": only_wrong, "total_chapters": len(all_chapters),
            "matched_chapters": len(matched), "chapters_scanned": chapters_scanned,
            "complete": not (errors or chapter_limit_reached or stopped_early),
            "chapter_limit_reached": chapter_limit_reached, "stopped_early": stopped_early,
            "errors": errors, "warnings": warnings,
        }
        return self._format_quizzes_response(course, quizzes, base_meta, export_format, offset, limit)

    # --- v0.5 Read-only Assignments, Exams, Notices & Upcoming Deadlines ---

    async def _first_recognized_page(self, candidates: list[str], parser) -> dict | None:
        for url in dict.fromkeys(candidates):
            fb = await self._try_get_page(url)
            if fb is None:
                continue
            cand = parser(*fb)
            if cand["recognized"]:
                return cand
        return None

    async def list_course_assignments(
        self, course_id: str, class_id: str = "", status: str = "all"
    ) -> dict:
        if status not in ("all", "pending", "unsubmitted", "submitted", "graded", "expired", "redo"):
            raise ChaoxingError("无效的作业状态筛选参数。", code=INVALID_INPUT)
        course = await self._resolve_course(course_id, class_id)
        menu = await self._get_course_menu(course)
        candidates = [
            update_query(
                "https://mooc1.chaoxing.com/mooc2/work/list",
                courseId=course["courseid"], classId=course["clazzid"],
                cpi=course["cpi"], ut="s", enc=menu["work_enc"] or menu["enc"], isdisplaytable="2",
            ),
            update_query(
                "https://mooc2-ans.chaoxing.com/mooc2-ans/work/stu-work",
                courseid=course["courseid"], clazzid=course["clazzid"], cpi=course["cpi"], ut="s",
            ),
        ]
        if menu["links"].get("work") and urlsplit(menu["links"]["work"]).query:
            candidates.insert(0, menu["links"]["work"])
        parsed = await self._first_recognized_page(candidates, parse_assignments_list)
        if parsed is None:
            raise ChaoxingError("未识别课程作业列表（可能无权限或平台接口变化）。", code=PARSE_FAILED)

        all_items = parsed["assignments"]
        for item in all_items:
            if item["detail_url"]:
                self.session.assignment_urls[(course["courseid"], course["clazzid"], item["work_id"])] = item["detail_url"]

        if status == "pending":
            filtered = [i for i in all_items if i["status"] in ("unsubmitted", "redo")]
        elif status != "all":
            filtered = [i for i in all_items if i["status"] == status]
        else:
            filtered = all_items
        cleaned = [{k: v for k, v in it.items() if k != "detail_url"} | {"has_detail": bool(it["detail_url"])} for it in filtered]
        return {
            "course_id": course["courseid"], "class_id": course["clazzid"],
            "course_name": course["name"], "assignment_count": len(cleaned), "assignments": cleaned,
        }

    def _register_quiz_images(
        self, questions: list[dict], course_name: str, folder_path: str
    ) -> list[dict]:
        """Register question/option images for safe local download via `download_file`."""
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
                    reg = self.register(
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

    async def _fetch_mobile_assignment_html(
        self, work_id: str
    ) -> tuple[str, str] | None:
        """Follow `stu-work -> mtaskmsgspecial -> task-work -> selectWorkQuestionYiPiYue`."""
        sw_html, _ = await self.get_page(
            "https://mooc1-api.chaoxing.com/work/stu-work?vx=0"
        )
        sw = parse_stu_work_list(sw_html)
        match = next(
            (it for it in sw["items"] if it["taskref_id"] == str(work_id)), None
        )
        if not match or not match["data_url"]:
            return None
        tw_html, _ = await self.get_page(match["data_url"])
        look_m = re.search(
            r"(/work/phone/selectWorkQuestionYiPiYue[^\"']+)", tw_html
        )
        if not look_m:
            return None
        review_url = (
            "https://mooc1-api.chaoxing.com/mooc-ans"
            + look_m.group(1)
            + "&isReport=false"
        )
        return await self.get_page(review_url)

    async def _try_mobile_assignment_quiz(self, work_id: str) -> tuple[str, str, dict] | None:
        try:
            mob = await self._fetch_mobile_assignment_html(work_id)
        except (ChaoxingError, httpx.HTTPStatusError):
            return None
        if mob is None:
            return None
        mp = parse_quiz_page(*mob, font_decoder=self.font_decoder)
        return (mob[0], mob[1], mp) if (mp["questions"] or mp["recognized"]) else None

    async def _load_assignment_with_fallbacks(
        self, detail_url: str, work_id: str
    ) -> tuple[str, str, dict]:
        text, final_url = await self.get_page(detail_url)
        parsed = parse_quiz_page(text, final_url, font_decoder=self.font_decoder)
        if not parsed["questions"]:
            view_m = re.search(r'(/mooc-ans/mooc2/work/view\?[^"\']+)', text)
            if view_m:
                try:
                    vt, vu = await self.get_page("https://mooc1.chaoxing.com" + view_m.group(1))
                    vp = parse_quiz_page(vt, vu, font_decoder=self.font_decoder)
                    if vp["questions"]:
                        return vt, vu, vp
                except (ChaoxingError, httpx.HTTPStatusError):
                    pass
        if not parsed["questions"]:
            mob_res = await self._try_mobile_assignment_quiz(work_id)
            if mob_res is not None:
                return mob_res
        return text, final_url, parsed

    def _register_page_attachments(
        self, page_files: list[dict], course_name: str, folder_path: str
    ) -> list[dict]:
        attachments: list[dict] = []
        for f in page_files:
            try:
                reg = self.register({**f, "course_name": course_name, "folder_path": folder_path})
                attachments.append(
                    {
                        "filename": reg["filename"],
                        "object_id": reg.get("object_id", ""),
                        "resource_id": reg["resource_id"],
                        "downloadable": True,
                    }
                )
            except ChaoxingError:
                pass
        return attachments

    def _export_or_inline_detail(
        self,
        course: dict,
        base_name: str,
        quiz_obj: dict,
        base_meta: dict,
        only_wrong: bool,
        export_format: str,
    ) -> dict:
        if only_wrong:
            filtered = filter_wrong_quizzes([quiz_obj])
            questions = filtered[0]["questions"] if filtered else []
        else:
            questions = quiz_obj["questions"]
        if export_format in ("markdown", "json"):
            export_info = export_quizzes_to_file(
                self.settings.download_dir,
                course["name"],
                base_name,
                [{**quiz_obj, "question_count": len(questions), "questions": questions}],
                base_meta,
                export_format,
            )
            return {**base_meta, **export_info, "question_count": len(questions)}
        return {**base_meta, "question_count": len(questions), "questions": questions}

    async def get_assignment_detail(
        self,
        course_id: str,
        work_id: str,
        class_id: str = "",
        only_wrong: bool = False,
        export_format: str = "inline",
    ) -> dict:
        if not work_id.strip() or export_format not in ("inline", "markdown", "json"):
            raise ChaoxingError("work_id 或 export_format 参数无效。", code=INVALID_INPUT)
        course = await self._resolve_course(course_id, class_id)
        key = (course["courseid"], course["clazzid"], work_id.strip())
        detail_url = self.session.assignment_urls.get(key)
        if not detail_url:
            await self.list_course_assignments(course["courseid"], course["clazzid"])
            detail_url = self.session.assignment_urls.get(key)
        if not detail_url:
            raise ChaoxingError(f"未找到 work_id={work_id} 的作业详情入口。", code=COURSE_NOT_FOUND)

        text, final_url, parsed_quiz = await self._load_assignment_with_fallbacks(detail_url, work_id.strip())
        attachments = self._register_page_attachments(
            parse_page(text, final_url)["files"], course["name"], f"assignment_{work_id}"
        )
        image_resources = self._register_quiz_images(
            parsed_quiz["questions"], course["name"], f"assignment_{work_id}"
        )
        if not parsed_quiz["recognized"] and not attachments:
            raise ChaoxingError(parsed_quiz.get("error") or "未识别作业详情页面结构。", code=PARSE_FAILED)

        quiz_obj = {
            "work_id": work_id, "title": parsed_quiz["title"], "status": parsed_quiz["status"],
            "full_score": parsed_quiz["full_score"], "font_obfuscated": parsed_quiz["font_obfuscated"],
            "font_decoded": parsed_quiz["font_decoded"], "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
            "question_count": len(parsed_quiz["questions"]), "questions": parsed_quiz["questions"],
            "warnings": parsed_quiz["warnings"],
        }
        base_meta = {
            "course_id": course["courseid"], "class_id": course["clazzid"], "course_name": course["name"],
            "work_id": work_id, "title": parsed_quiz["title"], "status": parsed_quiz["status"],
            "full_score": parsed_quiz["full_score"], "only_wrong": only_wrong,
            "font_obfuscated": parsed_quiz["font_obfuscated"], "font_decoded": parsed_quiz["font_decoded"],
            "font_unmapped_chars": parsed_quiz["font_unmapped_chars"], "attachment_count": len(attachments),
            "attachments": attachments, "image_count": len(image_resources),
            "image_resources": image_resources, "warnings": parsed_quiz["warnings"],
        }
        return self._export_or_inline_detail(
            course, f"assignment_{work_id}", quiz_obj, base_meta, only_wrong, export_format
        )

    async def list_course_exams(
        self, course_id: str, class_id: str = "", status: str = "all"
    ) -> dict:
        if status not in ("all", "pending", "not_started", "in_progress", "submitted", "graded", "expired"):
            raise ChaoxingError("无效的考试状态筛选参数。", code=INVALID_INPUT)
        course = await self._resolve_course(course_id, class_id)
        menu = await self._get_course_menu(course)
        candidates = [
            update_query(
                "https://mooc1.chaoxing.com/mooc2/exam/list",
                courseId=course["courseid"], classId=course["clazzid"],
                cpi=course["cpi"], ut="s", enc=menu["exam_enc"] or menu["enc"],
            ),
            update_query(
                "https://mooc1.chaoxing.com/exam-ans/mooc2/exam/test",
                courseId=course["courseid"], classId=course["clazzid"], cpi=course["cpi"], ut="s",
            ),
        ]
        if menu["links"].get("exam") and urlsplit(menu["links"]["exam"]).query:
            candidates.insert(0, menu["links"]["exam"])
        parsed = await self._first_recognized_page(candidates, parse_exams_list)
        if parsed is None:
            raise ChaoxingError("未识别课程考试列表（可能无权限或平台接口变化）。", code=PARSE_FAILED)

        all_exams = parsed["exams"]
        for item in all_exams:
            self.session.exam_records[(course["courseid"], course["clazzid"], item["exam_id"])] = item
        if status == "pending":
            filtered = [i for i in all_exams if i["status"] in ("not_started", "in_progress")]
        elif status != "all":
            filtered = [i for i in all_exams if i["status"] == status]
        else:
            filtered = all_exams
        return {
            "course_id": course["courseid"], "class_id": course["clazzid"], "course_name": course["name"],
            "exam_count": len(filtered),
            "exams": [{k: v for k, v in item.items() if k != "detail_url"} for item in filtered],
        }

    async def _load_exam_with_transfer(self, course: dict, detail_url: str) -> dict:
        text, final_url = await self.get_page(detail_url)
        parsed = parse_quiz_page(text, final_url, font_decoder=self.font_decoder)
        if parsed["recognized"] and "3004" not in text:
            return parsed
        sp = urlsplit(detail_url)
        refer_path = sp.path + (f"?{sp.query}" if sp.query else "")
        transfer_url = (
            "https://mooc1-api.chaoxing.com/exam-ans/mycourse/transfer"
            f"?moocId={course['courseid']}&clazzid={course['clazzid']}&ut=s&refer={quote(refer_path, safe='')}"
        )
        try:
            t_text, t_url = await self.get_page(transfer_url)
            t_parsed = parse_quiz_page(t_text, t_url, font_decoder=self.font_decoder)
            if t_parsed["recognized"]:
                return t_parsed
        except (ChaoxingError, httpx.HTTPStatusError):
            pass
        return parsed

    async def get_exam_detail(
        self,
        course_id: str,
        exam_id: str,
        class_id: str = "",
        only_wrong: bool = False,
        export_format: str = "inline",
    ) -> dict:
        if not exam_id.strip() or export_format not in ("inline", "markdown", "json"):
            raise ChaoxingError("exam_id 或 export_format 参数无效。", code=INVALID_INPUT)
        course = await self._resolve_course(course_id, class_id)
        key = (course["courseid"], course["clazzid"], exam_id.strip())
        exam = self.session.exam_records.get(key)
        if exam is None:
            await self.list_course_exams(course["courseid"], course["clazzid"])
            exam = self.session.exam_records.get(key)
        if exam is None:
            raise ChaoxingError(f"未找到 exam_id={exam_id} 的考试记录。", code=COURSE_NOT_FOUND)
        if (
            not exam.get("can_view_paper")
            or exam.get("status") not in ("graded", "submitted")
            or not is_safe_exam_review_url(exam.get("detail_url", ""))
        ):
            raise ChaoxingError(
                f"考试「{exam.get('title', exam_id)}」当前状态为 {exam.get('status')}，"
                "不可安全只读查阅试卷；为避免触发开考或计时，已拒绝访问。",
                code=UNSAFE_OPERATION,
            )

        parsed_quiz = await self._load_exam_with_transfer(course, exam["detail_url"])
        if not parsed_quiz["recognized"]:
            raise ChaoxingError(parsed_quiz.get("error") or "未识别试卷复盘页面结构。", code=PARSE_FAILED)
        image_resources = self._register_quiz_images(
            parsed_quiz["questions"], course["name"], f"exam_{exam_id}"
        )
        title = exam["title"] or parsed_quiz["title"]
        quiz_obj = {
            "exam_id": exam_id, "title": title, "status": exam["status"],
            "full_score": parsed_quiz["full_score"], "font_obfuscated": parsed_quiz["font_obfuscated"],
            "font_decoded": parsed_quiz["font_decoded"], "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
            "question_count": len(parsed_quiz["questions"]), "questions": parsed_quiz["questions"],
            "warnings": parsed_quiz["warnings"],
        }
        base_meta = {
            "course_id": course["courseid"], "class_id": course["clazzid"], "course_name": course["name"],
            "exam_id": exam_id, "title": title, "status": exam["status"], "score": exam.get("score", ""),
            "full_score": parsed_quiz["full_score"], "only_wrong": only_wrong,
            "font_obfuscated": parsed_quiz["font_obfuscated"], "font_decoded": parsed_quiz["font_decoded"],
            "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
            "image_count": len(image_resources), "image_resources": image_resources,
            "warnings": parsed_quiz["warnings"],
        }
        return self._export_or_inline_detail(
            course, f"exam_{exam_id}", quiz_obj, base_meta, only_wrong, export_format
        )

    def _register_notice_attachments(
        self, notices: list[dict], course_name: str
    ) -> list[dict]:
        enriched: list[dict] = []
        for notice in notices:
            atts: list[dict] = []
            cname = course_name or notice.get("course_name", "") or "通知附件"
            for att in notice.get("attachments", []):
                try:
                    reg = self.register(
                        {
                            **att,
                            "course_name": cname,
                            "folder_path": "notices",
                        }
                    )
                    atts.append(
                        {
                            "filename": reg["filename"],
                            "object_id": reg.get("object_id", ""),
                            "resource_id": reg["resource_id"],
                            "downloadable": True,
                        }
                    )
                except ChaoxingError:
                    pass
            enriched.append({**notice, "attachments": atts})
        return enriched

    async def _fetch_global_notices(self) -> dict:
        payload = await self.session.post_readonly_json(
            "https://notice.chaoxing.com/pc/notice/getNoticeList",
            {"type": "0", "notice_type": "0", "lastValue": "", "sort": "1"},
            "https://notice.chaoxing.com/pc/notice/myNotice",
        )
        return parse_notices_json(payload, "https://notice.chaoxing.com/pc/notice/myNotice")

    @staticmethod
    def _parse_notice_response(text: str, final_url: str) -> dict:
        stripped = text.lstrip()
        if not stripped.startswith("{"):
            return parse_notices_html(text, final_url)
        try:
            return parse_notices_json(json.loads(stripped), final_url)
        except ValueError:
            return {"recognized": False}

    async def _fetch_course_scoped_notices(self, course: dict) -> tuple[list[dict], str]:
        menu = await self._get_course_menu(course)
        candidates: list[str] = []
        if menu["links"].get("notice"):
            candidates.append(menu["links"]["notice"])
        candidates.append(
            update_query(
                "https://mooc2-ans.chaoxing.com/mooc2-ans/course/notice",
                courseId=course["courseid"], classId=course["clazzid"], cpi=course["cpi"], ut="s",
            )
        )
        for url in dict.fromkeys(candidates):
            fb = await self._try_get_page(url)
            if fb is None:
                continue
            cand = self._parse_notice_response(*fb)
            if cand["recognized"]:
                return self._register_notice_attachments(cand["notices"], course["name"]), "course"
        global_parsed = await self._fetch_global_notices()
        if not global_parsed["recognized"]:
            raise ChaoxingError("未识别课程通知页面（可能无权限或平台接口变化）。", code=PARSE_FAILED)
        cname = course["name"].casefold()
        matched = [
            n
            for n in global_parsed["notices"]
            if cname in " ".join((n.get("title", ""), n.get("content", ""), n.get("course_name", ""))).casefold()
        ]
        return self._register_notice_attachments(matched, course["name"]), "course_fallback_global"

    async def list_course_notices(
        self,
        course_id: str = "",
        class_id: str = "",
        keyword: str = "",
        limit: int = 30,
    ) -> dict:
        if not 1 <= limit <= 100:
            raise ChaoxingError("limit 必须在 1～100 之间。", code=INVALID_INPUT)
        if course_id:
            course = await self._resolve_course(course_id, class_id)
            notices, scope = await self._fetch_course_scoped_notices(course)
            meta = {"course_id": course["courseid"], "class_id": course["clazzid"], "course_name": course["name"]}
        else:
            parsed = await self._fetch_global_notices()
            if not parsed["recognized"]:
                raise ChaoxingError("未识别全局通知接口数据。", code=PARSE_FAILED)
            notices, scope, meta = self._register_notice_attachments(parsed["notices"], ""), "global", {}

        if keyword:
            kw = keyword.casefold()
            notices = [
                n
                for n in notices
                if kw in " ".join((n["title"], n["content"], n["author"], n.get("course_name", ""))).casefold()
            ]
        notices = notices[:limit]
        return {**meta, "scope": scope, "notice_count": len(notices), "notices": notices}

    @staticmethod
    def _collect_deadline_entries(
        raw_items: list[dict],
        kind: str,
        id_key: str,
        course: dict,
        now: datetime,
        cutoff: datetime,
        items: list[dict],
        undated_items: list[dict],
    ) -> None:
        for row in raw_items:
            entry = {
                "kind": kind,
                "course_id": course["courseid"],
                "class_id": course["clazzid"],
                "course_name": course["name"],
                "item_id": row[id_key],
                "title": row["title"],
                "status": row["status"],
                "deadline": row["deadline"],
                "deadline_iso": row["deadline_iso"],
            }
            if row["deadline_iso"]:
                dt = datetime.fromisoformat(row["deadline_iso"])
                if dt <= cutoff:
                    entry["hours_remaining"] = round((dt - now).total_seconds() / 3600, 1)
                    items.append(entry)
            else:
                undated_items.append(entry)

    async def _scan_course_deadlines(
        self,
        course: dict,
        include_exams: bool,
        now: datetime,
        cutoff: datetime,
        items: list[dict],
        undated_items: list[dict],
        errors: list[dict],
    ) -> bool:
        try:
            asg_res = await self.list_course_assignments(course["courseid"], course["clazzid"], status="pending")
            self._collect_deadline_entries(asg_res["assignments"], "assignment", "work_id", course, now, cutoff, items, undated_items)
        except ChaoxingAuthError as e:
            errors.append({"course_id": course["courseid"], "course_name": course["name"], "error": str(e)})
            return True
        except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
            errors.append({"course_id": course["courseid"], "course_name": course["name"], "scope": "assignments", "error": str(e)})

        if not include_exams:
            return False
        await self.session.throttle()
        try:
            ex_res = await self.list_course_exams(course["courseid"], course["clazzid"], status="pending")
            self._collect_deadline_entries(ex_res["exams"], "exam", "exam_id", course, now, cutoff, items, undated_items)
        except ChaoxingAuthError as e:
            errors.append({"course_id": course["courseid"], "course_name": course["name"], "error": str(e)})
            return True
        except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
            errors.append({"course_id": course["courseid"], "course_name": course["name"], "scope": "exams", "error": str(e)})
        return False

    async def list_upcoming_deadlines(
        self,
        days: int = 14,
        include_exams: bool = True,
        max_courses: int = 30,
        course_ids: list[str] | None = None,
        progress: ProgressCallback | None = None,
    ) -> dict:
        if not 1 <= days <= 365 or not 1 <= max_courses <= 100:
            raise ChaoxingError("days 必须在 1～365 之间，max_courses 必须在 1～100 之间。", code=INVALID_INPUT)
        wanted: set[str] | None = None
        if course_ids is not None:
            wanted = {str(cid).strip() for cid in course_ids if str(cid).strip()}
            if not wanted or not all(cid.isdecimal() for cid in wanted):
                raise ChaoxingError("course_ids 必须是非空的数字课程 ID 列表。", code=INVALID_INPUT)

        active_courses = await self.list_courses(include_ended=False)
        if wanted is not None:
            active_courses = [c for c in active_courses if c["courseid"] in wanted]
        target_courses = active_courses[:max_courses]
        items, undated_items, errors = [], [], []
        stopped_early, courses_scanned = False, 0
        now = datetime.now(_CHINA_TZ)
        cutoff = now + timedelta(days=days)
        for idx, course in enumerate(target_courses):
            courses_scanned += 1
            await _report(progress, idx + 1, len(target_courses), f"正在检查课程待办：{course['name']}")
            if idx > 0:
                await self.session.throttle()
            if await self._scan_course_deadlines(course, include_exams, now, cutoff, items, undated_items, errors):
                stopped_early = True
                break

        items.sort(key=lambda x: x["deadline_iso"])
        course_limit_reached = len(active_courses) > max_courses
        return {
            "days": days, "courses_scanned": courses_scanned, "upcoming_count": len(items),
            "items": items, "undated_count": len(undated_items), "undated_items": undated_items,
            "complete": not (errors or course_limit_reached or stopped_early),
            "course_limit_reached": course_limit_reached, "stopped_early": stopped_early, "errors": errors,
        }

    async def resolve_object(self, object_id: str, filename: str = "") -> dict:
        if not re.fullmatch(r"[\w-]{1,128}", object_id):
            raise ChaoxingError("object_id 格式无效。", code=INVALID_INPUT)
        await self.load_cookies()
        return self.register(
            {
                "url": object_url(object_id),
                "object_id": object_id,
                "filename": filename or object_id,
            }
        )

    async def download(
        self,
        resource_id: str,
        filename: str = "",
        subdir: str = "",
        preserve_structure: bool = False,
        on_conflict: str = "error",
    ) -> dict:
        return await download_resource(
            self.session,
            resource_id,
            filename=filename,
            subdir=subdir,
            preserve_structure=preserve_structure,
            on_conflict=on_conflict,
        )

    # --- v0.6 Fast Global Homeworks, Done Exams, MobileLearn Activities, Schedule & Pan ---

    async def list_all_homeworks(
        self, course_filter: str = "", status: str = ""
    ) -> dict:
        """Fetch the global `stu-work?vx=0` homework feed in a single HTTP request."""
        html, _ = await self.get_page("https://mooc1-api.chaoxing.com/work/stu-work?vx=0")
        parsed = parse_stu_work_list(html)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别全局作业列表页面。", code=PARSE_FAILED)
        items = parsed["items"]
        if course_filter:
            cf = course_filter.casefold()
            items = [it for it in items if cf in it["course_raw"].casefold()]
        if status:
            st = status.casefold()
            items = [
                it
                for it in items
                if st in it["status"].casefold() or st in it["raw_status"].casefold()
            ]
        return {"total": len(items), "items": items}

    async def list_all_exams_done(self) -> dict:
        """Fetch completed historical exams (`examlist?status=3`)."""
        url = "https://mooc1-api.chaoxing.com/exam-ans/exam/test/examcode/examlist?status=3"
        html, final_url = await self.get_page(url)
        parsed = parse_exams_list(html, final_url)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别已完成考试列表。", code=PARSE_FAILED)
        by_cid = {c["courseid"]: c["name"] for c in await self._get_courses_cached()}
        for ex in parsed["exams"]:
            if ex.get("course_id") and ex.get("exam_id"):
                self.session.exam_records[(ex["course_id"], ex.get("class_id", ""), ex["exam_id"])] = ex
        cleaned = [
            {k: v for k, v in ex.items() if k != "detail_url"}
            | {
                "course_name": by_cid.get(ex.get("course_id", ""), ""),
                "has_detail": bool(ex.get("detail_url")),
            }
            for ex in parsed["exams"]
        ]
        return {"exam_count": len(cleaned), "exams": cleaned}

    def _cookie_fid(self) -> str:
        for ck in self.session.http.cookies.jar:
            if ck.name in ("fid", "spaceFid") and ck.value:
                return ck.value
        return "0"

    async def list_course_activities(
        self,
        course_id: str,
        class_id: str = "",
        active_type: str | None = None,
    ) -> dict:
        """List read-only mobilelearn activities (e.g. group tasks type=35, quizzes type=42)."""
        course = await self._resolve_course(course_id, class_id)
        await self.load_cookies()
        url = update_query(
            "https://mobilelearn.chaoxing.com/v2/apis/active/student/activelist",
            fid=self._cookie_fid(),
            courseId=course["courseid"],
            classId=course["clazzid"],
            showNotStartedActive="0",
        )
        text, _ = await self.get_page(url)
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise ChaoxingError("活动列表接口未返回 JSON。", code=PARSE_FAILED) from exc
        parsed = parse_activities_json(payload, active_type=active_type)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别活动列表响应。", code=PARSE_FAILED)
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "activity_count": len(parsed["activities"]),
            "activities": parsed["activities"],
        }

    async def _inclass_quiz_detail(self, course: dict, act: dict) -> dict:
        q_url = update_query(
            "https://mobilelearn.chaoxing.com/v2/apis/quiz/quizDetail2",
            activeId=act["active_id"], DB_STRATEGY="PRIMARY_KEY", STRATEGY_PARA="activeId",
        )
        text, _ = await self.get_page(q_url)
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise ChaoxingError("随堂练习接口未返回 JSON。", code=PARSE_FAILED) from exc
        parsed = parse_inclass_quiz_json(payload)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别随堂练习题目数据。", code=PARSE_FAILED)
        image_resources = self._register_quiz_images(
            parsed["questions"], course["name"], f"activity_{act['active_id']}"
        )
        return {
            "course_id": course["courseid"], "class_id": course["clazzid"], "course_name": course["name"],
            "active_id": act["active_id"], "type": act["type"], "type_name": act["type_name"],
            "name": act["name"] or parsed["title"], "status_name": act["status_name"],
            "question_count": parsed["question_count"], "questions": parsed["questions"],
            "image_count": len(image_resources), "image_resources": image_resources,
        }

    async def _group_task_detail(self, course: dict, act: dict) -> dict:
        fid = self._cookie_fid()
        info_url = update_query(
            "https://mobilelearn.chaoxing.com/v2/apis/taskStu/getActiveInfoForMe",
            fid=fid, courseId=course["courseid"], activeId=act["active_id"],
        )
        to_answer = 1 if act["status"] == 1 else 0
        try:
            info_txt, _ = await self.get_page(info_url)
            info_json = json.loads(info_txt)
            if info_json.get("result") == 1:
                to_answer = int((info_json.get("data") or {}).get("toAnswerPage") or to_answer)
        except (ChaoxingError, httpx.HTTPStatusError, ValueError):
            pass
        page_name = "taskDetailStuForAnswer_new" if to_answer == 1 else "taskDetailStuAndAnsDetail_new"
        detail_url = update_query(
            f"https://mobilelearn.chaoxing.com/page/renwuNew/stu/{page_name}",
            activeId=act["active_id"], courseId=course["courseid"],
            classId=course["clazzid"], fid=fid, timetable="0",
        )
        html, final_url = await self.get_page(detail_url)
        parsed = parse_group_task_html(html, final_url)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别分组任务详情页面。", code=PARSE_FAILED)
        return {
            "course_id": course["courseid"], "class_id": course["clazzid"], "course_name": course["name"],
            "active_id": act["active_id"], "type": act["type"], "type_name": act["type_name"],
            "name": act["name"] or parsed["title"], "status_name": act["status_name"],
            "group_name": parsed["group_name"], "score": parsed["score"],
            "description": parsed["description"], "images": parsed["images"], "attachments": parsed["attachments"],
        }

    async def get_activity_detail(
        self, course_id: str, active_id: str, class_id: str = ""
    ) -> dict:
        """Read-only inspection of a group task (type=35) or in-class quiz (type=42)."""
        if not str(active_id).strip().isdecimal():
            raise ChaoxingError("active_id 必须为数字 ID。", code=INVALID_INPUT)
        course = await self._resolve_course(course_id, class_id)
        acts_res = await self.list_course_activities(course["courseid"], course["clazzid"])
        act = next((a for a in acts_res["activities"] if a["active_id"] == str(active_id).strip()), None)
        if act is None:
            raise ChaoxingError(f"未找到 active_id={active_id} 的活动。", code=COURSE_NOT_FOUND)
        if act["type"] == "42":
            return await self._inclass_quiz_detail(course, act)
        if act["type"] == "35":
            return await self._group_task_detail(course, act)
        return {
            "course_id": course["courseid"], "class_id": course["clazzid"],
            "course_name": course["name"], **act,
            "note": "该活动类型当前仅返回元信息（不触发签到/作答等写入口）。",
        }

    async def _fetch_full_term_lessons(self, max_week: int) -> list[dict]:
        merged: dict[tuple, dict] = {}
        empty_streak = 0
        for w in range(1, min(max_week or 20, 25) + 1):
            await self.session.throttle()
            wp = await self.session.post_readonly_json(
                "https://kb.chaoxing.com/pc/curriculum/getMyLessons", {"week": str(w)}, "https://kb.chaoxing.com/",
            )
            w_les = parse_schedule_json(wp).get("lessons") or []
            if not w_les:
                empty_streak += 1
                if empty_streak >= 4 and merged:
                    break
                continue
            empty_streak = 0
            for les in w_les:
                sig = (les["lesson_id"], les["day_of_week"], les["begin_section"], les["length"], les["location"], les["teacher"])
                if sig not in merged:
                    merged[sig] = {**les, "_weeks": {w}}
                else:
                    merged[sig]["_weeks"].add(w)
        lessons = [{**entry, "weeks": ",".join(str(x) for x in sorted(entry.pop("_weeks")))} for entry in merged.values()]
        lessons.sort(key=lambda x: (x["day_of_week"], x["begin_section"], x["name"]))
        return lessons

    async def get_schedule(
        self, week: int = 0, full: bool = False, export_ics: bool = False
    ) -> dict:
        """Fetch read-only class schedule (`getMyLessons`), optionally full-term or `.ics`."""
        data = {"week": str(week)} if week > 0 else {}
        payload = await self.session.post_readonly_json(
            "https://kb.chaoxing.com/pc/curriculum/getMyLessons", data, "https://kb.chaoxing.com/",
        )
        parsed = parse_schedule_json(payload)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别课表接口返回。", code=PARSE_FAILED)
        curriculum = parsed["curriculum"]
        lessons = await self._fetch_full_term_lessons(int(curriculum.get("max_week") or 20)) if full else parsed["lessons"]
        result = {
            "week": week or curriculum.get("current_week"), "full_term": full,
            "curriculum": curriculum, "lesson_count": len(lessons), "lessons": lessons,
        }
        if export_ics:
            self.settings.download_dir.mkdir(parents=True, exist_ok=True)
            ics_path = self.settings.download_dir / "schedule.ics"
            ics_path.write_text(render_schedule_ics(lessons, curriculum), encoding="utf-8")
            result["ics_path"] = str(ics_path)
        return result

    async def get_course_stats(self, course_id: str, class_id: str = "") -> dict:
        """Read-only learning progress, assignments/quizzes/attendance stats, and overall score."""
        course = await self._resolve_course(course_id, class_id)
        menu = await self._get_course_menu(course)
        h = menu.get("hidden") or {}
        idx_url = update_query(
            "https://stat2-ans.chaoxing.com/study-data/index",
            courseid=course["courseid"], clazzid=course["clazzid"], cpi=course["cpi"], ut="s",
            t=h.get("t", ""), userId=h.get("userid", ""), enc2=h.get("enc2", ""), stuenc=h.get("enc", ""),
        )
        sd_html, sd_final = await self.get_page(idx_url)
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(sd_html, "html.parser")
        p_enc = str((soup.select_one("#pEnc") or {}).get("value", "")).strip()
        if not p_enc:
            raise ChaoxingError("未识别学习记录页面签名参数。", code=PARSE_FAILED)
        params = {
            "clazzid": str((soup.select_one("#enc-clazzId") or {}).get("value", course["clazzid"])),
            "courseid": str((soup.select_one("#enc-courseId") or {}).get("value", course["courseid"])),
            "cpi": str((soup.select_one("#enc-cpi") or {}).get("value", course["cpi"])),
            "ut": str((soup.select_one("#enc-ut") or {}).get("value", "s")),
            "pEnc": p_enc,
        }
        headers = {"Referer": sd_final, "X-Requested-With": "XMLHttpRequest"}
        endpoints: dict[str, dict] = {}
        for ep in ("job", "work", "test", "sign", "point", "score", "groupTask"):
            try:
                txt, _ = await self.get_page(
                    update_query(f"https://stat2-ans.chaoxing.com/stat2/study-data/{ep}", **params),
                    extra_headers=headers,
                )
                endpoints[ep] = json.loads(txt)
            except (ChaoxingError, httpx.HTTPStatusError, ValueError):
                endpoints[ep] = {}
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            **parse_course_stats(endpoints),
        }

    async def get_course_wrong_questions(
        self,
        course_id: str,
        class_id: str = "",
        keyword: str = "",
        question_type: int = -1,
    ) -> dict:
        """Read-only fetch of a course's dedicated wrong-question book (`/mooc2-ans/wrongque/data`)."""
        course = await self._resolve_course(course_id, class_id)
        menu = await self._get_course_menu(course)
        refer = update_query(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/wrongque/page",
            courseid=course["courseid"], clazzid=course["clazzid"], cpi=course["cpi"],
            ut="s", enc=menu.get("enc", ""),
        )
        html = await self.session.post_readonly_text(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/wrongque/data",
            {
                "clazzid": course["clazzid"],
                "courseid": course["courseid"],
                "cpi": course["cpi"],
                "keyWord": keyword,
                "topicArr": "",
                "type": str(question_type),
                "stuId": "0",
            },
            refer,
            extra_headers={"X-Requested-With": "XMLHttpRequest"},
        )
        parsed = parse_wrong_questions_html(html, refer, font_decoder=self.font_decoder)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别课程错题集返回页面。", code=PARSE_FAILED)
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "keyword": keyword,
            "question_type": question_type,
            **{k: v for k, v in parsed.items() if k != "recognized"},
        }

    async def _topic_list_context(self, course: dict) -> tuple[str, str]:
        menu = await self._get_course_menu(course)
        h = menu.get("hidden") or {}
        bbsid = menu.get("bbs_id") or h.get("bbsid", "")
        if not bbsid:
            raise ChaoxingError("该课程未返回讨论区 bbsid。", code=PARSE_FAILED)
        tl_url = update_query(
            "https://groupweb.chaoxing.com/course/topic/topicList",
            courseid=course["courseid"], clazzid=course["clazzid"], cpi=course["cpi"], ut="s",
            t=h.get("t", ""), userId=h.get("userid", ""), enc2=h.get("enc2", ""),
            stuenc=h.get("enc", ""), bbsid=bbsid, enc=h.get("enc", ""),
        )
        _, final_url = await self.get_page(tl_url)
        return bbsid, final_url

    async def list_course_topics(
        self,
        course_id: str,
        class_id: str = "",
        keyword: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        """Read-only list of forum discussion topics (`groupweb.chaoxing.com`)."""
        if page < 1 or not 1 <= page_size <= 50:
            raise ChaoxingError("page 必须 >= 1，page_size 必须在 1～50 之间。", code=INVALID_INPUT)
        course = await self._resolve_course(course_id, class_id)
        bbsid, refer = await self._topic_list_context(course)
        api_url = update_query(
            f"https://groupweb.chaoxing.com/course/topic/{bbsid}/getTopicList",
            folder_uuid="", page=page, pageSize=page_size, kw=keyword,
            courseId=course["courseid"], isSetTop="",
        )
        tags = f"classId0000001,classId{course['clazzid']},courseId{course['courseid']}"
        payload = await self.session.post_readonly_json(
            api_url, {"tags": tags}, refer, extra_headers={"X-Requested-With": "XMLHttpRequest"},
        )
        parsed = parse_topics_json(payload)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别课程讨论列表返回。", code=PARSE_FAILED)
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "bbs_id": bbsid,
            "page": page,
            "topic_count": len(parsed["topics"]),
            **{k: v for k, v in parsed.items() if k != "recognized"},
        }

    async def get_topic_replies(
        self,
        course_id: str,
        topic_uuid: str,
        class_id: str = "",
    ) -> dict:
        """Read-only list of replies for a specific forum topic UUID."""
        if not re.fullmatch(r"[\w-]{1,128}", topic_uuid.strip()):
            raise ChaoxingError("topic_uuid 格式无效。", code=INVALID_INPUT)
        course = await self._resolve_course(course_id, class_id)
        bbsid, refer = await self._topic_list_context(course)
        rep_url = update_query(
            f"https://groupweb.chaoxing.com/course/topic/v3/bbs/{bbsid}/{topic_uuid.strip()}/replysList",
            courseId=course["courseid"], classId=course["clazzid"],
        )
        raw, _ = await self.get_page(
            rep_url, extra_headers={"Referer": refer, "X-Requested-With": "XMLHttpRequest"}
        )
        try:
            data: dict | str = json.loads(raw)
        except ValueError:
            data = raw
        parsed = parse_topic_replies(data)
        return {
            "course_id": course["courseid"],
            "class_id": course["clazzid"],
            "course_name": course["name"],
            "topic_uuid": topic_uuid.strip(),
            **{k: v for k, v in parsed.items() if k != "recognized"},
        }

    async def list_pan_files(self, folder_id: str = "") -> dict:
        """List read-only files/folders in personal Chaoxing cloud drive (`pan-yz.cldisk.com`)."""
        index_html, _ = await self.get_page("https://pan-yz.cldisk.com/pcuserpan/index")
        enc_m = re.search(r'const\s+encstr\s*=\s*"([0-9a-f]+)"', index_html)
        root_m = re.search(r'const\s+rootdir\s*=\s*"(\d+)"', index_html)
        puid_m = re.search(r'const\s+currentPuid\s*=\s*"(\d+)"', index_html)
        if not (enc_m and root_m and puid_m):
            raise ChaoxingError("未能从个人云盘首页提取会话参数。", code=PARSE_FAILED)
        parent = folder_id.strip() or root_m.group(1)
        list_url = update_query(
            "https://pan-yz.cldisk.com/opt/listres",
            puid=puid_m.group(1),
            shareid="0",
            parentId=parent,
            page="1",
            size="100",
            enc=enc_m.group(1),
        )
        text, _ = await self.get_page(list_url)
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise ChaoxingError("个人云盘列表未返回 JSON。", code=PARSE_FAILED) from exc
        parsed = parse_pan_files_json(payload)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别个人云盘目录响应。", code=PARSE_FAILED)
        return {
            "folder_id": parent,
            "root_folder_id": root_m.group(1),
            "item_count": len(parsed["items"]),
            "items": parsed["items"],
        }
