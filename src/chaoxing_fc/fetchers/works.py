"""Assignments, global works feed, exams, and upcoming deadlines fetchers."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from urllib.parse import quote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from ..errors import (
    INVALID_INPUT,
    PARSE_FAILED,
    UNSAFE_OPERATION,
    WORK_DELETED_OR_INVALID,
    WORK_NOT_FOUND,
    ChaoxingAuthError,
    ChaoxingError,
)
from ..exporter import export_quizzes_to_file, filter_wrong_quizzes
from ..font_decoder import FontDecoder
from ..parsers.assignments import (
    _classify_deadline_state,
    parse_assignments_list,
    parse_stu_work_list,
)
from ..parsers.exams import is_safe_exam_review_url, parse_exams_list
from ..parsers.materials import update_query
from ..parsers.parsing import CHINA_TZ, parse_page
from ..parsers.quizzes import parse_quiz_page
from ..session import ChaoxingSession
from .courses import (
    get_course_menu,
    get_courses_cached,
    list_courses,
    register_attachments,
    register_quiz_images,
    resolve_course,
    try_get_page,
)


async def _first_recognized_page(session: ChaoxingSession, candidates: list[str], parser) -> dict | None:
    for url in dict.fromkeys(candidates):
        fb = await try_get_page(session, url)
        if fb is None:
            continue
        cand = parser(*fb)
        if cand["recognized"]:
            return cand
    return None


def _export_or_inline_detail(
    session: ChaoxingSession,
    course: dict,
    base_name: str,
    id_key: str,
    item_id: str,
    title: str,
    status: str,
    parsed_quiz: dict,
    extra_meta: dict,
    only_wrong: bool,
    export_format: str,
) -> dict:
    quiz_obj = {
        id_key: item_id,
        "title": title,
        "status": status,
        "full_score": parsed_quiz["full_score"],
        "font_obfuscated": parsed_quiz["font_obfuscated"],
        "font_decoded": parsed_quiz["font_decoded"],
        "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
        "question_count": len(parsed_quiz["questions"]),
        "questions": parsed_quiz["questions"],
        "warnings": parsed_quiz["warnings"],
    }
    base_meta = {
        "course_id": course["course_id"],
        "clazz_id": course["clazz_id"],
        "course_name": course["name"],
        id_key: item_id,
        "title": title,
        "status": status,
        "full_score": parsed_quiz["full_score"],
        "only_wrong": only_wrong,
        "font_obfuscated": parsed_quiz["font_obfuscated"],
        "font_decoded": parsed_quiz["font_decoded"],
        "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
        "warnings": parsed_quiz["warnings"],
        **extra_meta,
    }
    questions = filter_wrong_quizzes([quiz_obj])[0]["questions"] if (only_wrong and filter_wrong_quizzes([quiz_obj])) else ([] if only_wrong else quiz_obj["questions"])
    if export_format in ("markdown", "json"):
        info = export_quizzes_to_file(
            session.settings.download_dir,
            course["name"],
            base_name,
            [{**quiz_obj, "question_count": len(questions), "questions": questions}],
            base_meta,
            export_format,
        )
        return {**base_meta, **info, "question_count": len(questions)}
    return {**base_meta, "question_count": len(questions), "questions": questions}


_VALID_ASSIGNMENT_STATUSES = (
    "all",
    "pending",
    "unsubmitted",
    "submitted",
    "graded",
    "expired",
    "redo",
)


def _match_assignment_status(items: list[dict], status: str) -> list[dict]:
    if status == "pending":
        return [i for i in items if i["status"] in ("unsubmitted", "redo")]
    if status != "all":
        return [i for i in items if i["status"] == status]
    return list(items)


def _filter_assignments(all_items: list[dict], status: str, keyword: str) -> list[dict]:
    filtered = _match_assignment_status(all_items, status)
    if keyword:
        kw = keyword.casefold()
        filtered = [i for i in filtered if kw in i["title"].casefold()]
    return [
        {k: v for k, v in it.items() if k != "detail_url"} | {"has_detail": bool(it["detail_url"])}
        for it in filtered
    ]


async def list_course_assignments(
    session: ChaoxingSession, course_ref: str, class_id: str = "", status: str = "all", keyword: str = ""
) -> dict:
    if status not in _VALID_ASSIGNMENT_STATUSES:
        raise ChaoxingError("无效的作业状态筛选参数。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    menu = await get_course_menu(session, course)
    candidates = [
        update_query(
            "https://mooc1.chaoxing.com/mooc2/work/list",
            courseId=course["course_id"], classId=course["clazz_id"],
            cpi=course["cpi"], ut="s", enc=menu["work_enc"] or menu["enc"], isdisplaytable="2",
        ),
        update_query(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/work/stu-work",
            courseid=course["course_id"], clazzid=course["clazz_id"], cpi=course["cpi"], ut="s",
        ),
    ]
    if menu["links"].get("work") and urlsplit(menu["links"]["work"]).query:
        candidates.insert(0, menu["links"]["work"])
    parsed = await _first_recognized_page(session, candidates, parse_assignments_list)
    if parsed is None:
        raise ChaoxingError("未识别课程作业列表（可能无权限或平台接口变化）。", code=PARSE_FAILED)
    for item in parsed["assignments"]:
        if item["detail_url"]:
            session.assignment_urls[(course["course_id"], course["clazz_id"], item["work_id"])] = item["detail_url"]
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"],
        "course_name": course["name"],
        "items": _filter_assignments(parsed["assignments"], status, keyword),
        "complete": True, "warnings": [],
    }


async def _fetch_mobile_assignment_html(session: ChaoxingSession, work_id: str) -> tuple[str, str] | None:
    sw_html, _ = await session.get_page("https://mooc1-api.chaoxing.com/work/stu-work?vx=0")
    sw = parse_stu_work_list(sw_html)
    match = next((it for it in sw["items"] if it["taskref_id"] == str(work_id)), None)
    if not match or not match["data_url"]:
        return None
    tw_html, _ = await session.get_page(match["data_url"])
    look_m = re.search(r"(/work/phone/selectWorkQuestionYiPiYue[^\"']+)", tw_html)
    if not look_m:
        return None
    review_url = "https://mooc1-api.chaoxing.com/mooc-ans" + look_m.group(1) + "&isReport=false"
    return await session.get_page(review_url)


async def _try_mobile_assignment_quiz(
    session: ChaoxingSession, font_decoder: FontDecoder, work_id: str
) -> tuple[str, str, dict] | None:
    try:
        mob = await _fetch_mobile_assignment_html(session, work_id)
    except (ChaoxingError, httpx.HTTPStatusError):
        return None
    if mob is None:
        return None
    mp = parse_quiz_page(*mob, font_decoder=font_decoder)
    return (mob[0], mob[1], mp) if (mp["questions"] or mp["recognized"]) else None


async def _load_assignment_with_fallbacks(
    session: ChaoxingSession, font_decoder: FontDecoder, detail_url: str, work_id: str
) -> tuple[str, str, dict]:
    text, final_url = await session.get_page(detail_url)
    if any(k in text for k in ("无效的作业", "已经被删除", "已被删除", "作业已关闭")):
        raise ChaoxingError(f"作业 work_id={work_id} 已删除或无效。", code=WORK_DELETED_OR_INVALID)
    parsed = parse_quiz_page(text, final_url, font_decoder=font_decoder)
    if not parsed["questions"]:
        view_m = re.search(r'(/mooc-ans/mooc2/work/view\?[^"\']+)', text)
        if view_m:
            try:
                vt, vu = await session.get_page("https://mooc1.chaoxing.com" + view_m.group(1))
                vp = parse_quiz_page(vt, vu, font_decoder=font_decoder)
                if vp["questions"]:
                    return vt, vu, vp
            except (ChaoxingError, httpx.HTTPStatusError):
                pass
    if not parsed["questions"]:
        mob_res = await _try_mobile_assignment_quiz(session, font_decoder, work_id)
        if mob_res is not None:
            return mob_res
    return text, final_url, parsed


async def get_assignment_detail(
    session: ChaoxingSession,
    font_decoder: FontDecoder,
    course_ref: str,
    work_id: str,
    class_id: str = "",
    only_wrong: bool = False,
    export_format: str = "inline",
) -> dict:
    wid = work_id.strip()
    if not wid or export_format not in ("inline", "markdown", "json"):
        raise ChaoxingError("work_id 或 export_format 参数无效。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    key = (course["course_id"], course["clazz_id"], wid)
    detail_url = session.assignment_urls.get(key)
    if not detail_url:
        await list_course_assignments(session, course["course_id"], course["clazz_id"])
        detail_url = session.assignment_urls.get(key)
    if not detail_url:
        raise ChaoxingError(f"未找到 work_id={wid} 的作业详情入口。", code=WORK_NOT_FOUND)
    text, final_url, parsed_quiz = await _load_assignment_with_fallbacks(session, font_decoder, detail_url, wid)
    attachments = register_attachments(
        session, parse_page(text, final_url)["files"], course["name"], f"assignment_{wid}"
    )
    image_resources = register_quiz_images(
        session, parsed_quiz["questions"], course["name"], f"assignment_{wid}"
    )
    if not parsed_quiz["recognized"] and not attachments:
        raise ChaoxingError(parsed_quiz.get("error") or "未识别作业详情页面结构。", code=PARSE_FAILED)
    return _export_or_inline_detail(
        session, course, f"assignment_{wid}", "work_id", wid,
        parsed_quiz["title"], parsed_quiz["status"], parsed_quiz,
        {"attachments": attachments, "image_resources": image_resources},
        only_wrong, export_format,
    )


async def list_course_exams(
    session: ChaoxingSession, course_ref: str, class_id: str = "", status: str = "all"
) -> dict:
    if status not in ("all", "pending", "not_started", "in_progress", "submitted", "graded", "expired"):
        raise ChaoxingError("无效的考试状态筛选参数。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    menu = await get_course_menu(session, course)
    candidates = [
        update_query(
            "https://mooc1.chaoxing.com/mooc2/exam/list",
            courseId=course["course_id"], classId=course["clazz_id"],
            cpi=course["cpi"], ut="s", enc=menu["exam_enc"] or menu["enc"],
        ),
        update_query(
            "https://mooc1.chaoxing.com/exam-ans/mooc2/exam/test",
            courseId=course["course_id"], classId=course["clazz_id"], cpi=course["cpi"], ut="s",
        ),
    ]
    if menu["links"].get("exam") and urlsplit(menu["links"]["exam"]).query:
        candidates.insert(0, menu["links"]["exam"])
    parsed = await _first_recognized_page(session, candidates, parse_exams_list)
    if parsed is None:
        raise ChaoxingError("未识别课程考试列表（可能无权限或平台接口变化）。", code=PARSE_FAILED)
    all_exams = [
        {
            **item,
            "course_id": item.get("course_id") or course["course_id"],
            "clazz_id": item.get("clazz_id") or course["clazz_id"],
        }
        for item in parsed["exams"]
    ]
    for item in all_exams:
        session.exam_records[(course["course_id"], course["clazz_id"], item["exam_id"])] = item
    if status == "pending":
        filtered = [i for i in all_exams if i["status"] in ("not_started", "in_progress")]
    elif status != "all":
        filtered = [i for i in all_exams if i["status"] == status]
    else:
        filtered = all_exams
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "items": [{k: v for k, v in item.items() if k != "detail_url"} for item in filtered],
    }


def _extract_exam_paper_url(html: str, base_url: str) -> str:
    """Extract a safe read-only paper review link from an /exam/test/look summary page."""
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.select("a[href]"):
        href = str(link.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "#")):
            continue
        if "reversionpapermark" in href.lower() or "查看试卷详情" in link.get_text(" ", strip=True):
            candidate = urljoin(base_url, href)
            if is_safe_exam_review_url(candidate):
                return candidate
    return ""


def _extract_look_score(html: str) -> str:
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    for label in ("最终成绩", "本次成绩"):
        m = re.search(rf"{label}\s*([0-9]+(?:\.[0-9]+)?)\s*分", text)
        if m:
            return m.group(1)
    return ""


def _exam_review_block_reason(exam: dict, eid: str) -> str:
    title = exam.get("title", eid)
    status = exam.get("status")
    detail_url = exam.get("detail_url", "")
    if status not in ("graded", "submitted"):
        return (
            f"考试「{title}」当前状态为 {status}，"
            "不可安全只读查阅试卷；为避免触发开考或计时，已拒绝访问。"
        )
    if not detail_url:
        return (
            f"考试「{title}」（状态：{status}）未解析到只读阅卷入口，"
            "为避免误触非阅卷链接，已拒绝访问。"
        )
    if not is_safe_exam_review_url(detail_url):
        return (
            f"考试「{title}」（状态：{status}）的入口未通过只读阅卷 URL 安全校验，"
            "为避免触发开考或计时，已拒绝访问。"
        )
    if not exam.get("can_view_paper"):
        return (
            f"考试「{title}」（状态：{status}）被标记为不可只读查阅试卷（can_view_paper=False），"
            "已拒绝访问。"
        )
    return ""


async def _follow_paper_mark_if_present(
    session: ChaoxingSession, font_decoder: FontDecoder, text: str, final_url: str, parsed: dict
) -> dict:
    paper_url = _extract_exam_paper_url(text, final_url)
    if paper_url:
        p_text, p_url = await session.get_page(paper_url)
        p_parsed = parse_quiz_page(p_text, p_url, font_decoder=font_decoder)
        if p_parsed["recognized"]:
            score = _extract_look_score(text)
            if score:
                p_parsed["look_score"] = score
            return p_parsed
    if "本试卷考后不允许查看" in text:
        parsed["error"] = "本试卷考后不允许查看，无法查阅试卷详情。"
    elif "只允许手机APP考试" in text:
        parsed["error"] = "本次考试教师已设置只允许手机APP查看/作答，无法通过当前入口查阅。"
    return parsed


async def _load_exam_with_transfer(
    session: ChaoxingSession, font_decoder: FontDecoder, course: dict, detail_url: str
) -> dict:
    text, final_url = await session.get_page(detail_url)
    parsed = parse_quiz_page(text, final_url, font_decoder=font_decoder)
    if parsed["recognized"] and "3004" not in text:
        return parsed
    parsed = await _follow_paper_mark_if_present(session, font_decoder, text, final_url, parsed)
    if parsed["recognized"] or parsed.get("error"):
        return parsed
    sp = urlsplit(detail_url)
    refer_path = sp.path + (f"?{sp.query}" if sp.query else "")
    transfer_url = (
        "https://mooc1-api.chaoxing.com/exam-ans/mycourse/transfer"
        f"?moocId={course['course_id']}&clazzid={course['clazz_id']}&ut=s&refer={quote(refer_path, safe='')}"
    )
    try:
        t_text, t_url = await session.get_page(transfer_url)
        t_parsed = parse_quiz_page(t_text, t_url, font_decoder=font_decoder)
        if t_parsed["recognized"]:
            return t_parsed
        t_parsed = await _follow_paper_mark_if_present(session, font_decoder, t_text, t_url, t_parsed)
        if t_parsed["recognized"] or t_parsed.get("error"):
            return t_parsed
    except (ChaoxingError, httpx.HTTPStatusError):
        pass
    return parsed


async def _lookup_exam_record(
    session: ChaoxingSession, course: dict, eid: str
) -> dict | None:
    key = (course["course_id"], course["clazz_id"], eid)
    exam = session.exam_records.get(key)
    if exam is not None:
        return exam
    await list_course_exams(session, course["course_id"], course["clazz_id"])
    exam = session.exam_records.get(key)
    if exam is not None:
        return exam
    try:
        await list_all_exams_done(session)
    except ChaoxingAuthError:
        raise
    except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError):
        return None
    return session.exam_records.get(key) or session.exam_records.get((course["course_id"], "", eid))


async def get_exam_detail(
    session: ChaoxingSession,
    font_decoder: FontDecoder,
    course_ref: str,
    exam_id: str,
    class_id: str = "",
    only_wrong: bool = False,
    export_format: str = "inline",
) -> dict:
    eid = exam_id.strip()
    if not eid or export_format not in ("inline", "markdown", "json"):
        raise ChaoxingError("exam_id 或 export_format 参数无效。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    exam = await _lookup_exam_record(session, course, eid)
    if exam is None:
        raise ChaoxingError(f"未找到 exam_id={eid} 的考试记录。", code=WORK_NOT_FOUND)
    block_reason = _exam_review_block_reason(exam, eid)
    if block_reason:
        raise ChaoxingError(block_reason, code=UNSAFE_OPERATION)
    parsed_quiz = await _load_exam_with_transfer(session, font_decoder, course, exam["detail_url"])
    if not parsed_quiz["recognized"]:
        raise ChaoxingError(parsed_quiz.get("error") or "未识别试卷复盘页面结构。", code=PARSE_FAILED)
    image_resources = register_quiz_images(
        session, parsed_quiz["questions"], course["name"], f"exam_{eid}"
    )
    score = exam.get("score") or parsed_quiz.get("look_score") or None
    return _export_or_inline_detail(
        session, course, f"exam_{eid}", "exam_id", eid,
        exam["title"] or parsed_quiz["title"], exam["status"], parsed_quiz,
        {"score": score, "image_resources": image_resources},
        only_wrong, export_format,
    )


async def list_all_homeworks(
    session: ChaoxingSession, course_filter: str = "", status: str = ""
) -> dict:
    """Fetch global `stu-work?vx=0` in 1 request, backfilling full course names."""
    st = "all" if status == "" else status
    if st not in _VALID_ASSIGNMENT_STATUSES:
        raise ChaoxingError("无效的作业状态筛选参数。", code=INVALID_INPUT)
    html, _ = await session.get_page("https://mooc1-api.chaoxing.com/work/stu-work?vx=0")
    parsed = parse_stu_work_list(html)
    if not parsed["recognized"]:
        raise ChaoxingError("未识别全局作业列表页面。", code=PARSE_FAILED)
    by_cid: dict[str, str] = {}
    try:
        by_cid = {c["course_id"]: c["name"] for c in await get_courses_cached(session)}
    except ChaoxingError:
        pass
    items = []
    for it in parsed["items"]:
        full_name = by_cid.get(it["course_id"]) or it["course_raw"]
        clean = {k: v for k, v in it.items() if k not in ("data_url", "enc_task", "name")}
        items.append({**clean, "course_name": full_name})
    if course_filter:
        cf = course_filter.casefold()
        items = [it for it in items if cf in (it["course_name"] + " " + it["course_raw"]).casefold()]
    items = _match_assignment_status(items, st)
    return {
        "items": items,
        "complete": False,
        "warnings": ["全局快查不含考试与未开始（unknown）作业；如需全量核对请跑 chaoxing-fc deadlines 或单课 works。"],
    }


async def list_all_exams_done(session: ChaoxingSession) -> dict:
    url = "https://mooc1-api.chaoxing.com/exam-ans/exam/test/examcode/examlist?status=3"
    html, final_url = await session.get_page(url)
    parsed = parse_exams_list(html, final_url)
    if not parsed["recognized"]:
        raise ChaoxingError("未识别已完成考试列表。", code=PARSE_FAILED)
    by_cid = {c["course_id"]: c["name"] for c in await get_courses_cached(session)}
    for ex in parsed["exams"]:
        if ex.get("course_id") and ex.get("exam_id"):
            session.exam_records[(ex["course_id"], ex.get("clazz_id", ""), ex["exam_id"])] = ex
    cleaned = [
        {k: v for k, v in ex.items() if k != "detail_url"}
        | {"course_name": by_cid.get(ex.get("course_id", ""), ""), "has_detail": bool(ex.get("detail_url"))}
        for ex in parsed["exams"]
    ]
    return {"items": cleaned}


def _collect_deadline_entries(
    raw_items: list[dict], kind: str, id_key: str, course: dict,
    now: datetime, cutoff: datetime, items: list[dict], undated: list[dict],
) -> None:
    for row in raw_items:
        deadline_state = row.get("deadline_state") or _classify_deadline_state(
            row["status"],
            row["deadline_iso"],
            row.get("deadline", "") or row.get("remaining", ""),
        )
        entry = {
            "kind": kind,
            "course_id": course["course_id"],
            "clazz_id": course["clazz_id"],
            "course_name": course["name"],
            "item_id": row[id_key],
            "title": row["title"],
            "status": row["status"],
            "deadline": row["deadline"],
            "remaining": row.get("remaining", ""),
            "deadline_iso": row["deadline_iso"],
            "deadline_state": deadline_state,
        }
        if row["deadline_iso"]:
            dt = datetime.fromisoformat(row["deadline_iso"])
            if dt <= cutoff:
                entry["hours_remaining"] = round((dt - now).total_seconds() / 3600, 1)
                items.append(entry)
        else:
            undated.append(entry)


async def _scan_course_deadlines(
    session: ChaoxingSession, course: dict, include_exams: bool,
    now: datetime, cutoff: datetime, items: list[dict], undated: list[dict], errors: list[dict],
) -> bool:
    try:
        asg_res = await list_course_assignments(session, course["course_id"], course["clazz_id"], status="pending")
        _collect_deadline_entries(asg_res["items"], "assignment", "work_id", course, now, cutoff, items, undated)
    except ChaoxingAuthError as e:
        errors.append({"course_id": course["course_id"], "course_name": course["name"], "error": str(e)})
        return True
    except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
        errors.append({"course_id": course["course_id"], "course_name": course["name"], "scope": "assignments", "error": str(e)})
    if not include_exams:
        return False
    await session.throttle()
    try:
        ex_res = await list_course_exams(session, course["course_id"], course["clazz_id"], status="pending")
        _collect_deadline_entries(ex_res["items"], "exam", "exam_id", course, now, cutoff, items, undated)
    except ChaoxingAuthError as e:
        errors.append({"course_id": course["course_id"], "course_name": course["name"], "error": str(e)})
        return True
    except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
        errors.append({"course_id": course["course_id"], "course_name": course["name"], "scope": "exams", "error": str(e)})
    return False


async def list_upcoming_deadlines(
    session: ChaoxingSession, days: int = 14, include_exams: bool = True, max_courses: int = 30
) -> dict:
    if not 1 <= days <= 365:
        raise ChaoxingError("days 必须在 1～365 之间。", code=INVALID_INPUT)
    active_courses = await list_courses(session, include_ended=False)
    target_courses = active_courses[:max_courses]
    items, undated, errors, warnings = [], [], [], []
    stopped_early, courses_scanned = False, 0
    now = datetime.now(CHINA_TZ)
    cutoff = now + timedelta(days=days)
    for idx, course in enumerate(target_courses):
        courses_scanned += 1
        if idx > 0:
            await session.throttle()
        if await _scan_course_deadlines(session, course, include_exams, now, cutoff, items, undated, errors):
            stopped_early = True
            break
    items.sort(key=lambda x: x["deadline_iso"])
    limit_hit = len(active_courses) > max_courses
    if limit_hit:
        warnings.append(f"达到课程扫描上限（{max_courses}），部分课程未扫描。")
    if not include_exams:
        warnings.append("已跳过考试检查（--no-exams）。")
    return {
        "days": days, "courses_scanned": courses_scanned,
        "items": items, "undated_items": undated,
        "complete": not (errors or limit_hit or stopped_early),
        "errors": errors, "warnings": warnings,
    }
