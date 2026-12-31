"""Notices, activities, schedule, stats, wrong-question book, topics, and personal cloud drive."""

from __future__ import annotations

import json
import re

import httpx
from bs4 import BeautifulSoup

from ..errors import ACTIVITY_NOT_FOUND, INVALID_INPUT, PARSE_FAILED, ChaoxingError
from ..font_decoder import FontDecoder
from ..parsers.activities import (
    parse_activities_json,
    parse_group_task_html,
    parse_inclass_quiz_json,
    parse_pan_files_json,
    parse_schedule_json,
    render_schedule_ics,
)
from ..parsers.course_extras import (
    parse_course_stats,
    parse_topic_replies,
    parse_topics_json,
    parse_wrong_questions_html,
)
from ..parsers.materials import update_query
from ..parsers.notices import parse_notices_html, parse_notices_json
from ..session import ChaoxingSession
from .courses import (
    get_course_menu,
    get_courses_cached,
    register_attachments,
    register_quiz_images,
    resolve_course,
    try_get_page,
)


def _enrich_notices(
    session: ChaoxingSession,
    notices: list[dict],
    course_name: str,
    by_cid: dict[str, str] | None = None,
) -> list[dict]:
    enriched: list[dict] = []
    cid_map = by_cid or {}
    for notice in notices:
        resolved_name = course_name or notice.get("course_name", "") or cid_map.get(notice.get("course_id", ""), "")
        atts = register_attachments(session, notice.get("attachments", []), resolved_name or "通知附件", "notices")
        enriched.append({**notice, "course_name": resolved_name, "attachments": atts})
    return enriched


async def _fetch_global_notices(session: ChaoxingSession, max_items: int = 50) -> dict:
    collected: list[dict] = []
    seen_ids: set[str] = set()
    last_value = ""
    recognized = False
    for _ in range(max(1, (max_items + 9) // 10 + 1)):
        payload = await session.post_readonly_json(
            "https://notice.chaoxing.com/pc/notice/getNoticeList",
            {"type": "0", "notice_type": "0", "lastValue": last_value, "sort": "1"},
            "https://notice.chaoxing.com/pc/notice/myNotice",
        )
        parsed = parse_notices_json(payload, "https://notice.chaoxing.com/pc/notice/myNotice")
        if not parsed["recognized"]:
            break
        recognized = True
        new_rows = [n for n in parsed["notices"] if n["notice_id"] not in seen_ids]
        for n in new_rows:
            seen_ids.add(n["notice_id"])
            collected.append(n)
        next_last = parsed.get("last_get_id") or ""
        if not new_rows or not next_last or next_last == last_value or len(collected) >= max_items:
            break
        last_value = next_last
        await session.throttle()
    return {"recognized": recognized, "notices": collected}


def _parse_notice_response(text: str, final_url: str) -> dict:
    stripped = text.lstrip()
    if not stripped.startswith("{"):
        return parse_notices_html(text, final_url)
    try:
        return parse_notices_json(json.loads(stripped), final_url)
    except ValueError:
        return {"recognized": False}


async def _fetch_course_scoped_notices(
    session: ChaoxingSession, course: dict, limit: int
) -> tuple[list[dict], str]:
    menu = await get_course_menu(session, course)
    candidates: list[str] = []
    if menu["links"].get("notice"):
        candidates.append(menu["links"]["notice"])
    candidates.append(
        update_query(
            "https://mooc2-ans.chaoxing.com/mooc2-ans/course/notice",
            courseId=course["course_id"], classId=course["clazz_id"], cpi=course["cpi"], ut="s",
        )
    )
    for url in dict.fromkeys(candidates):
        fb = await try_get_page(session, url)
        if fb is None:
            continue
        cand = _parse_notice_response(*fb)
        if cand["recognized"]:
            return _enrich_notices(session, cand["notices"], course["name"]), "course"
    global_parsed = await _fetch_global_notices(session, max_items=max(limit * 3, 50))
    if not global_parsed["recognized"]:
        raise ChaoxingError("未识别课程通知页面（可能无权限或平台接口变化）。", code=PARSE_FAILED)
    cname = course["name"].casefold()
    matched = [
        n for n in global_parsed["notices"]
        if cname in " ".join((n.get("title", ""), n.get("content", ""), n.get("course_name", ""))).casefold()
    ]
    return _enrich_notices(session, matched, course["name"]), "global_filtered"


async def list_course_notices(
    session: ChaoxingSession, course_ref: str = "", class_id: str = "", keyword: str = "", limit: int = 50
) -> dict:
    if not 1 <= limit <= 200:
        raise ChaoxingError("limit 必须在 1～200 之间。", code=INVALID_INPUT)
    warnings: list[str] = []
    if course_ref:
        course = await resolve_course(session, course_ref, class_id)
        notices, scope = await _fetch_course_scoped_notices(session, course, limit)
        meta = {"course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"]}
        if scope == "global_filtered":
            warnings.append("课程专属通知页不可用，结果按课程名从全局通知中筛选。")
    else:
        parsed = await _fetch_global_notices(session, max_items=limit)
        if not parsed["recognized"]:
            raise ChaoxingError("未识别全局通知接口数据。", code=PARSE_FAILED)
        by_cid: dict[str, str] = {}
        try:
            by_cid = {c["course_id"]: c["name"] for c in await get_courses_cached(session)}
        except ChaoxingError:
            pass
        notices, scope, meta = _enrich_notices(session, parsed["notices"], "", by_cid), "global", {}
    if keyword:
        kw = keyword.casefold()
        notices = [
            n for n in notices
            if kw in " ".join((n["title"], n["content"], n["author"], n.get("course_name", ""))).casefold()
        ]
    notices = notices[:limit]
    return {**meta, "scope": scope, "items": notices, "warnings": warnings}


def _cookie_fid(session: ChaoxingSession) -> str:
    for ck in session.http.cookies.jar:
        if ck.name in ("fid", "spaceFid") and ck.value:
            return ck.value
    return "0"


async def list_course_activities(
    session: ChaoxingSession, course_ref: str, class_id: str = "", active_type: str | None = None
) -> dict:
    course = await resolve_course(session, course_ref, class_id)
    await session.load_cookies()
    url = update_query(
        "https://mobilelearn.chaoxing.com/v2/apis/active/student/activelist",
        fid=_cookie_fid(session), courseId=course["course_id"],
        classId=course["clazz_id"], showNotStartedActive="0",
    )
    text, _ = await session.get_page(url)
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ChaoxingError("活动列表接口未返回 JSON。", code=PARSE_FAILED) from exc
    parsed = parse_activities_json(payload, active_type=active_type)
    if not parsed["recognized"]:
        raise ChaoxingError("未识别活动列表响应。", code=PARSE_FAILED)
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"],
        "course_name": course["name"], "items": parsed["activities"],
    }


async def _inclass_quiz_detail(
    session: ChaoxingSession, font_decoder: FontDecoder, course: dict, act: dict
) -> dict:
    _ = font_decoder
    q_url = update_query(
        "https://mobilelearn.chaoxing.com/v2/apis/quiz/quizDetail2",
        activeId=act["active_id"], DB_STRATEGY="PRIMARY_KEY", STRATEGY_PARA="activeId",
    )
    text, _ = await session.get_page(q_url)
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ChaoxingError("随堂练习接口未返回 JSON。", code=PARSE_FAILED) from exc
    parsed = parse_inclass_quiz_json(payload)
    if not parsed["recognized"]:
        raise ChaoxingError("未识别随堂练习题目数据。", code=PARSE_FAILED)
    image_resources = register_quiz_images(
        session, parsed["questions"], course["name"], f"activity_{act['active_id']}"
    )
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "active_id": act["active_id"], "type": act["type"], "type_name": act["type_name"],
        "name": act["name"] or parsed["title"], "status_name": act["status_name"],
        "questions": parsed["questions"], "image_resources": image_resources,
    }


async def _group_task_detail(session: ChaoxingSession, course: dict, act: dict) -> dict:
    fid = _cookie_fid(session)
    info_url = update_query(
        "https://mobilelearn.chaoxing.com/v2/apis/taskStu/getActiveInfoForMe",
        fid=fid, courseId=course["course_id"], activeId=act["active_id"],
    )
    to_answer = 1 if act["status"] == 1 else 0
    try:
        info_txt, _ = await session.get_page(info_url)
        info_json = json.loads(info_txt)
        if info_json.get("result") == 1:
            to_answer = int((info_json.get("data") or {}).get("toAnswerPage") or to_answer)
    except (ChaoxingError, httpx.HTTPStatusError, ValueError):
        pass
    page_name = "taskDetailStuForAnswer_new" if to_answer == 1 else "taskDetailStuAndAnsDetail_new"
    detail_url = update_query(
        f"https://mobilelearn.chaoxing.com/page/renwuNew/stu/{page_name}",
        activeId=act["active_id"], courseId=course["course_id"],
        classId=course["clazz_id"], fid=fid, timetable="0",
    )
    html, final_url = await session.get_page(detail_url)
    parsed = parse_group_task_html(html, final_url)
    if not parsed["recognized"]:
        raise ChaoxingError("未识别分组任务详情页面。", code=PARSE_FAILED)
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "active_id": act["active_id"], "type": act["type"], "type_name": act["type_name"],
        "name": act["name"] or parsed["title"], "status_name": act["status_name"],
        "group_name": parsed["group_name"], "score": parsed["score"],
        "description": parsed["description"], "images": parsed["images"], "attachments": parsed["attachments"],
    }


async def get_activity_detail(
    session: ChaoxingSession, font_decoder: FontDecoder, course_ref: str, active_id: str, class_id: str = ""
) -> dict:
    aid = str(active_id).strip()
    if not aid.isdecimal():
        raise ChaoxingError("active_id 必须为数字 ID。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    acts_res = await list_course_activities(session, course["course_id"], course["clazz_id"])
    act = next((a for a in acts_res["items"] if a["active_id"] == aid), None)
    if act is None:
        raise ChaoxingError(f"未找到 active_id={aid} 的活动。", code=ACTIVITY_NOT_FOUND)
    if act["type"] == "42":
        return await _inclass_quiz_detail(session, font_decoder, course, act)
    if act["type"] == "35":
        return await _group_task_detail(session, course, act)
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"],
        "course_name": course["name"], **act,
        "note": "该活动类型当前仅返回元信息（不触发签到/作答等写入口）。",
    }


async def _fetch_full_term_lessons(session: ChaoxingSession, max_week: int) -> list[dict]:
    merged: dict[tuple, dict] = {}
    empty_streak = 0
    for w in range(1, min(max_week or 20, 25) + 1):
        await session.throttle()
        wp = await session.post_readonly_json(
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
    lessons = []
    for entry in merged.values():
        weeks = sorted(entry.pop("_weeks"))
        lessons.append({**entry, "weeks": ",".join(str(x) for x in weeks)})
    lessons.sort(key=lambda x: (x["day_of_week"], x["begin_section"], x["name"]))
    return lessons


async def get_schedule(
    session: ChaoxingSession, week: int = 0, full: bool = False, export_ics: bool = False
) -> dict:
    """Fetch read-only schedule; when export_ics=True return ICS text with zero disk side effects."""
    data = {"week": str(week)} if week > 0 else {}
    payload = await session.post_readonly_json(
        "https://kb.chaoxing.com/pc/curriculum/getMyLessons", data, "https://kb.chaoxing.com/",
    )
    parsed = parse_schedule_json(payload)
    if not parsed["recognized"]:
        raise ChaoxingError("未识别课表接口返回。", code=PARSE_FAILED)
    curriculum = parsed["curriculum"]
    lessons = await _fetch_full_term_lessons(session, int(curriculum.get("max_week") or 20)) if full else parsed["lessons"]
    result: dict = {
        "week": week or curriculum.get("current_week"),
        "full_term": full,
        "curriculum": curriculum,
        "items": lessons,
    }
    if export_ics:
        result["ics"] = render_schedule_ics(lessons, curriculum)
    return result


async def get_course_stats(session: ChaoxingSession, course_ref: str, class_id: str = "") -> dict:
    course = await resolve_course(session, course_ref, class_id)
    menu = await get_course_menu(session, course)
    h = menu.get("hidden") or {}
    idx_url = update_query(
        "https://stat2-ans.chaoxing.com/study-data/index",
        courseid=course["course_id"], clazzid=course["clazz_id"], cpi=course["cpi"], ut="s",
        t=h.get("t", ""), userId=h.get("userid", ""), enc2=h.get("enc2", ""), stuenc=h.get("enc", ""),
    )
    sd_html, sd_final = await session.get_page(idx_url)
    soup = BeautifulSoup(sd_html, "html.parser")
    p_enc = str((soup.select_one("#pEnc") or {}).get("value", "")).strip()
    if not p_enc:
        raise ChaoxingError("未识别学习记录页面签名参数。", code=PARSE_FAILED)
    params = {
        "clazzid": str((soup.select_one("#enc-clazzId") or {}).get("value", course["clazz_id"])),
        "courseid": str((soup.select_one("#enc-courseId") or {}).get("value", course["course_id"])),
        "cpi": str((soup.select_one("#enc-cpi") or {}).get("value", course["cpi"])),
        "ut": str((soup.select_one("#enc-ut") or {}).get("value", "s")),
        "pEnc": p_enc,
    }
    headers = {"Referer": sd_final, "X-Requested-With": "XMLHttpRequest"}
    endpoints: dict[str, dict] = {}
    for ep in ("job", "work", "test", "sign", "point", "score", "groupTask"):
        try:
            txt, _ = await session.get_page(
                update_query(f"https://stat2-ans.chaoxing.com/stat2/study-data/{ep}", **params),
                extra_headers=headers,
            )
            endpoints[ep] = json.loads(txt)
        except (ChaoxingError, httpx.HTTPStatusError, ValueError):
            endpoints[ep] = {}
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"],
        "course_name": course["name"], **parse_course_stats(endpoints),
    }


async def get_course_wrong_questions(
    session: ChaoxingSession,
    font_decoder: FontDecoder,
    course_ref: str,
    class_id: str = "",
    keyword: str = "",
    question_type: int = -1,
) -> dict:
    course = await resolve_course(session, course_ref, class_id)
    menu = await get_course_menu(session, course)
    refer = update_query(
        "https://mooc2-ans.chaoxing.com/mooc2-ans/wrongque/page",
        courseid=course["course_id"], clazzid=course["clazz_id"], cpi=course["cpi"],
        ut="s", enc=menu.get("enc", ""),
    )
    html = await session.post_readonly_text(
        "https://mooc2-ans.chaoxing.com/mooc2-ans/wrongque/data",
        {
            "clazzid": course["clazz_id"], "courseid": course["course_id"], "cpi": course["cpi"],
            "keyWord": keyword, "topicArr": "", "type": str(question_type), "stuId": "0",
        },
        refer, extra_headers={"X-Requested-With": "XMLHttpRequest"},
    )
    parsed = parse_wrong_questions_html(html, refer, font_decoder=font_decoder)
    if not parsed["recognized"]:
        raise ChaoxingError("未识别课程错题集返回页面。", code=PARSE_FAILED)
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "keyword": keyword, "question_type": question_type,
        **{k: v for k, v in parsed.items() if k != "recognized"},
    }


async def _topic_list_context(session: ChaoxingSession, course: dict) -> tuple[str, str]:
    menu = await get_course_menu(session, course)
    h = menu.get("hidden") or {}
    bbsid = menu.get("bbs_id") or h.get("bbsid", "")
    if not bbsid:
        raise ChaoxingError("该课程未返回讨论区 bbsid。", code=PARSE_FAILED)
    tl_url = update_query(
        "https://groupweb.chaoxing.com/course/topic/topicList",
        courseid=course["course_id"], clazzid=course["clazz_id"], cpi=course["cpi"], ut="s",
        t=h.get("t", ""), userId=h.get("userid", ""), enc2=h.get("enc2", ""),
        stuenc=h.get("enc", ""), bbsid=bbsid, enc=h.get("enc", ""),
    )
    _, final_url = await session.get_page(tl_url)
    return bbsid, final_url


async def list_course_topics(
    session: ChaoxingSession, course_ref: str, class_id: str = "",
    keyword: str = "", page: int = 1, page_size: int = 20,
) -> dict:
    if page < 1 or not 1 <= page_size <= 50:
        raise ChaoxingError("page 必须 >= 1，page_size 必须在 1～50 之间。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    bbsid, refer = await _topic_list_context(session, course)
    api_url = update_query(
        f"https://groupweb.chaoxing.com/course/topic/{bbsid}/getTopicList",
        folder_uuid="", page=page, pageSize=page_size, kw=keyword,
        courseId=course["course_id"], isSetTop="",
    )
    tags = f"classId0000001,classId{course['clazz_id']},courseId{course['course_id']}"
    payload = await session.post_readonly_json(
        api_url, {"tags": tags}, refer, extra_headers={"X-Requested-With": "XMLHttpRequest"},
    )
    parsed = parse_topics_json(payload)
    if not parsed["recognized"]:
        raise ChaoxingError("未识别课程讨论列表返回。", code=PARSE_FAILED)
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "bbs_id": bbsid, "page": page, "items": parsed["topics"],
        **{k: v for k, v in parsed.items() if k not in ("recognized", "topics")},
    }


async def get_topic_replies(
    session: ChaoxingSession, course_ref: str, topic_uuid: str, class_id: str = ""
) -> dict:
    tid = topic_uuid.strip()
    if not re.fullmatch(r"[\w-]{1,128}", tid):
        raise ChaoxingError("topic_uuid 格式无效。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    bbsid, refer = await _topic_list_context(session, course)
    rep_url = update_query(
        f"https://groupweb.chaoxing.com/course/topic/v3/bbs/{bbsid}/{tid}/replysList",
        courseId=course["course_id"], classId=course["clazz_id"],
    )
    raw, _ = await session.get_page(rep_url, extra_headers={"Referer": refer, "X-Requested-With": "XMLHttpRequest"})
    try:
        data: dict | str = json.loads(raw)
    except ValueError:
        data = raw
    parsed = parse_topic_replies(data)
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "topic_uuid": tid, **{k: v for k, v in parsed.items() if k != "recognized"},
    }


async def list_pan_files(
    session: ChaoxingSession, folder_id: str = "", page: int = 1, size: int = 10
) -> dict:
    if page < 1 or not 1 <= size <= 100:
        raise ChaoxingError("page 必须 >= 1，size 必须为 1～100。", code=INVALID_INPUT)
    index_html, _ = await session.get_page("https://pan-yz.cldisk.com/pcuserpan/index")
    enc_m = re.search(r'const\s+encstr\s*=\s*"([0-9a-f]+)"', index_html)
    root_m = re.search(r'const\s+rootdir\s*=\s*"(\d+)"', index_html)
    puid_m = re.search(r'const\s+currentPuid\s*=\s*"(\d+)"', index_html)
    if not (enc_m and root_m and puid_m):
        raise ChaoxingError("未能从个人云盘首页提取会话参数。", code=PARSE_FAILED)
    parent = folder_id.strip() or root_m.group(1)
    list_url = update_query(
        "https://pan-yz.cldisk.com/opt/listres",
        puid=puid_m.group(1), shareid="0", parentId=parent, page=str(page), size=str(size), enc=enc_m.group(1),
    )
    text, _ = await session.get_page(list_url)
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ChaoxingError("个人云盘列表未返回 JSON。", code=PARSE_FAILED) from exc
    parsed = parse_pan_files_json(payload)
    if not parsed["recognized"]:
        raise ChaoxingError("未识别个人云盘目录响应。", code=PARSE_FAILED)
    total = parsed["total"]
    has_more = (page * size < total) if total is not None else (len(parsed["items"]) >= size)
    return {
        "folder_id": parent,
        "root_folder_id": root_m.group(1),
        "page": page,
        "size": size,
        "total": total,
        "has_more": has_more,
        "items": parsed["items"],
    }
