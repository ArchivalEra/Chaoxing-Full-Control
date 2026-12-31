"""Read-only parsers for mobilelearn activities, schedule, and personal cloud drive."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .parsing import CHINA_TZ, strip_html

_CHINA_TZ = CHINA_TZ

ACTIVE_TYPES: dict[str, str] = {
    "2": "签到",
    "4": "抢答",
    "5": "主题讨论",
    "11": "选人",
    "14": "问卷",
    "17": "直播",
    "23": "评分",
    "35": "分组任务",
    "42": "随堂练习",
    "43": "投票",
    "44": "资源任务",
    "45": "通知",
    "46": "学生反馈",
    "48": "章节",
    "50": "主题讨论",
    "51": "同步课堂",
    "56": "在线课堂",
    "57": "教案",
    "58": "教案",
    "59": "抽签",
    "60": "教案",
    "61": "Word任务",
    "62": "PDF任务",
    "63": "外部网页",
    "64": "作业",
    "68": "交互测验",
    "74": "签退",
    "79": "Excel任务",
    "80": "抽签",
    "82": "分组讨论",
    "83": "截图提问",
}

ACTIVE_STATUS_NAMES: dict[int, str] = {
    0: "未开始",
    1: "进行中",
    2: "已结束",
}

QUIZ_TYPE_NAMES: dict[int, str] = {
    0: "单选题",
    1: "多选题",
    2: "填空题",
    3: "判断题",
    4: "简答题",
}


def _strip_html(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<img[^>]*>", "", text)
    return re.sub(r"\s+", " ", strip_html(cleaned)).strip()


def _extract_imgs(html_fragment: str, base_url: str) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', html_fragment or "", re.I):
        src = m.group(1).strip()
        if not src or src.startswith("data:"):
            continue
        full = urljoin(base_url, src)
        if full not in seen:
            seen.add(full)
            urls.append(full)
    return urls


def parse_activities_json(
    payload: dict, active_type: str | None = None
) -> dict:
    """Parse `mobilelearn/v2/apis/active/student/activelist` JSON response."""
    if not isinstance(payload, dict) or payload.get("result") != 1:
        return {"recognized": False, "activities": []}

    raw_list = (payload.get("data") or {}).get("activeList") or []
    items: list[dict] = []
    for act in raw_list:
        atype = str(act.get("activeType") or act.get("type") or "").strip()
        if active_type is not None and atype != str(active_type).strip():
            continue
        status_raw = act.get("status")
        try:
            status_int = int(status_raw)
        except (TypeError, ValueError):
            status_int = -1
        items.append(
            {
                "active_id": str(act.get("id") or ""),
                "type": atype,
                "type_name": ACTIVE_TYPES.get(atype, f"活动({atype})"),
                "name": str(act.get("nameOne") or "").strip(),
                "subtitle": str(act.get("nameTwo") or "").strip(),
                "time_hint": str(act.get("nameFour") or "").strip(),
                "status": status_int,
                "status_name": ACTIVE_STATUS_NAMES.get(status_int, "未知"),
                "start_time": str(act.get("startTime") or ""),
                "end_time": str(act.get("endTime") or ""),
                "group_id": str(act.get("groupId") or ""),
                "user_status": act.get("userStatus"),
                "is_look": act.get("isLook"),
            }
        )
    return {"recognized": True, "activities": items}


def _group_task_title(soup: BeautifulSoup) -> str:
    for sel in (".task-title", ".details-title", ".title", "h2", "h3"):
        el = soup.select_one(sel)
        if el:
            txt = el.get_text(" ", strip=True)
            if txt and txt not in ("任务详情", "任务"):
                return txt
    return ""


def _group_task_desc(soup: BeautifulSoup, lines: list[str]) -> list[str]:
    desc_parts = [
        p.get_text(" ", strip=True)
        for p in soup.select(".task-content p, .details-content p, .con p, .taskDesc p")
        if p.get_text(" ", strip=True)
    ]
    if desc_parts:
        return desc_parts
    skip = {"返回", "|", "任务", "任务详情", "展开全部", "提交", "确定", "取消", "删除"}
    return [ln for ln in lines if ln not in skip][:40]


def _group_task_attachments(soup: BeautifulSoup, url: str) -> list[dict]:
    exts = (".pdf", ".doc", ".ppt", ".xls", ".zip", "ananas", "cldisk")
    attachments: list[dict] = []
    for a in soup.select("a[href]"):
        href = str(a.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "#")):
            continue
        if any(ext in href.lower() for ext in exts):
            txt = a.get_text(" ", strip=True)
            attachments.append(
                {"filename": txt or href.rsplit("/", 1)[-1], "url": urljoin(url, href)}
            )
    return attachments


def parse_group_task_html(html: str, url: str) -> dict:
    """Parse read-only group task detail page (`taskDetailStu*`)."""
    soup = BeautifulSoup(html, "html.parser")
    if not (
        "分组任务" in (soup.title.get_text() if soup.title else "")
        or soup.select_one(".task-detail, .detailsHead, .group-info, #taskContent")
        or "taskDetailStu" in url
    ):
        return {"recognized": False}

    body_text = soup.get_text("\n", strip=True)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in body_text.splitlines() if ln.strip()]
    group_name = next(
        (ln for ln in lines if re.match(r"^(?:第\s*\d+\s*组|小组\s*\d+)", ln)), ""
    )
    m_score = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*分", body_text)
    score = m_score.group(1) if (m_score and "个人最终得分" in body_text) else ""
    return {
        "recognized": True,
        "title": _group_task_title(soup),
        "group_name": group_name,
        "score": score,
        "description": "\n".join(_group_task_desc(soup, lines)),
        "images": _extract_imgs(html, url),
        "attachments": _group_task_attachments(soup, url),
    }


def parse_inclass_quiz_json(payload: dict, base_url: str = "https://mobilelearn.chaoxing.com") -> dict:
    """Parse `mobilelearn/v2/apis/quiz/quizDetail2` JSON response."""
    if not isinstance(payload, dict) or payload.get("result") != 1:
        return {"recognized": False, "questions": []}

    data = payload.get("data") or {}
    qlist = data.get("questionlist") or []
    questions: list[dict] = []
    for idx, q in enumerate(qlist, 1):
        try:
            raw_opts = json.loads(q.get("options") or "[]")
        except (ValueError, TypeError):
            raw_opts = []
        options: list[dict] = []
        opt_images: list[str] = []
        for opt in raw_opts:
            content = str(opt.get("content") or "")
            options.append(
                {
                    "label": str(opt.get("name") or "").strip(),
                    "text": _strip_html(content),
                }
            )
            opt_images.extend(_extract_imgs(content, base_url))

        stem_html = str(q.get("content") or "")
        analysis_html = str(q.get("answerAnalysis") or "")
        images = list(
            dict.fromkeys(
                _extract_imgs(stem_html, base_url)
                + opt_images
                + _extract_imgs(analysis_html, base_url)
            )
        )
        qtype_code = q.get("type")
        questions.append(
            {
                "index": str(idx),
                "question_id": str(q.get("id") or ""),
                "type": QUIZ_TYPE_NAMES.get(qtype_code, f"题型{qtype_code}"),
                "stem": _strip_html(stem_html),
                "options": options,
                "images": images,
                "my_answer": _strip_html(str(q.get("studentAnswer") or "")),
                "correct_answer": _strip_html(str(q.get("rightAnswer") or "")),
                "score": str(q.get("score") or ""),
                "analysis": _strip_html(analysis_html),
            }
        )

    return {
        "recognized": True,
        "title": str(data.get("name") or data.get("title") or "").strip(),
        "question_count": len(questions),
        "questions": questions,
    }


def parse_schedule_json(payload: dict) -> dict:
    """Parse `kb.chaoxing.com/pc/curriculum/getMyLessons` JSON response."""
    if not isinstance(payload, dict) or payload.get("result") != 1:
        return {"recognized": False, "lessons": [], "curriculum": {}}

    data = payload.get("data") or {}
    curriculum = data.get("curriculum") or {}
    time_slots = curriculum.get("lessonTimeConfigArray") or []
    raw_lessons = data.get("lessonArray") or data.get("lessons") or []

    lessons: list[dict] = []
    for item in raw_lessons:
        begin = int(item.get("beginNumber") or 1)
        length = int(item.get("length") or 1)
        start_time = ""
        end_time = ""
        if 1 <= begin <= len(time_slots):
            start_time = str(time_slots[begin - 1]).split("-")[0].strip()
        end_idx = begin + length - 1
        if 1 <= end_idx <= len(time_slots):
            parts = str(time_slots[end_idx - 1]).split("-")
            end_time = parts[-1].strip() if parts else ""

        lessons.append(
            {
                "lesson_id": str(item.get("lessonId") or ""),
                "course_id": str(item.get("courseId") or ""),
                "class_id": str(item.get("classId") or ""),
                "name": str(item.get("name") or "").strip(),
                "teacher": str(item.get("teacherName") or "").strip(),
                "location": str(item.get("location") or "").strip(),
                "day_of_week": int(item.get("dayOfWeek") or 0),
                "begin_section": begin,
                "length": length,
                "start_time": start_time,
                "end_time": end_time,
                "weeks": str(item.get("weeks") or ""),
                "date": str(item.get("wholeDay") or item.get("day") or ""),
            }
        )

    lessons.sort(key=lambda x: (x["day_of_week"], x["begin_section"], x["name"]))
    return {
        "recognized": True,
        "curriculum": {
            "current_week": curriculum.get("currentWeek"),
            "real_current_week": curriculum.get("realCurrentWeek"),
            "max_week": curriculum.get("maxWeek"),
            "first_week_date_ms": curriculum.get("firstWeekDateReal"),
            "school_year": curriculum.get("schoolYear"),
            "semester": curriculum.get("semester"),
            "time_slots": time_slots,
        },
        "lessons": lessons,
    }


def _expand_weeks(weeks_str: str) -> list[int]:
    out: set[int] = set()
    for part in str(weeks_str or "").split(","):
        p = part.strip()
        if not p:
            continue
        if "-" in p:
            a, b = p.split("-", 1)
            if a.strip().isdigit() and b.strip().isdigit():
                out.update(range(int(a.strip()), int(b.strip()) + 1))
        elif p.isdigit():
            out.add(int(p))
    return sorted(out)


def render_schedule_ics(lessons: list[dict], curriculum: dict) -> str:
    """Render parsed schedule lessons into an RFC 5545 `.ics` calendar string."""
    first_ms = curriculum.get("first_week_date_ms")
    if first_ms:
        base_monday = datetime.fromtimestamp(int(first_ms) / 1000.0, tz=_CHINA_TZ).date()
        base_monday = base_monday - timedelta(days=base_monday.weekday())
    else:
        today = datetime.now(_CHINA_TZ).date()
        cur_w = int(curriculum.get("real_current_week") or curriculum.get("current_week") or 1)
        base_monday = today - timedelta(days=today.weekday() + (cur_w - 1) * 7)

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Chaoxing-Full-Control//Schedule//ZH",
        "CALSCALE:GREGORIAN",
        "X-WR-TIMEZONE:Asia/Shanghai",
    ]
    for les in lessons:
        dow = int(les.get("day_of_week") or 0)
        if not 1 <= dow <= 7:
            continue
        st = les.get("start_time") or "08:00"
        et = les.get("end_time") or "09:40"
        sh, sm = (int(x) for x in st.split(":")[:2])
        eh, em = (int(x) for x in et.split(":")[:2])

        weeks = _expand_weeks(les.get("weeks", ""))
        if not weeks and les.get("date") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", les["date"]):
            d = datetime.strptime(les["date"], "%Y-%m-%d").date()
            dt_s = datetime(d.year, d.month, d.day, sh, sm, tzinfo=_CHINA_TZ)
            dt_e = datetime(d.year, d.month, d.day, eh, em, tzinfo=_CHINA_TZ)
            occurrences = [(dt_s, dt_e)]
        else:
            occurrences = []
            for w in weeks:
                d = base_monday + timedelta(days=(w - 1) * 7 + (dow - 1))
                dt_s = datetime(d.year, d.month, d.day, sh, sm, tzinfo=_CHINA_TZ)
                dt_e = datetime(d.year, d.month, d.day, eh, em, tzinfo=_CHINA_TZ)
                occurrences.append((dt_s, dt_e))

        for dt_s, dt_e in occurrences:
            uid = f"{les.get('lesson_id', 'les')}-{dt_s:%Y%m%dT%H%M}@chaoxing-fc"
            lines.extend(
                [
                    "BEGIN:VEVENT",
                    f"UID:{uid}",
                    f"DTSTART;TZID=Asia/Shanghai:{dt_s:%Y%m%dT%H%M%S}",
                    f"DTEND;TZID=Asia/Shanghai:{dt_e:%Y%m%dT%H%M%S}",
                    f"SUMMARY:{les.get('name', '课程')}",
                    f"LOCATION:{les.get('location', '')}",
                    f"DESCRIPTION:教师: {les.get('teacher', '')}",
                    "END:VEVENT",
                ]
            )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def parse_pan_files_json(payload: dict) -> dict:
    """Parse `pan-yz.cldisk.com/opt/listres` JSON response."""
    if not isinstance(payload, dict) or "list" not in payload:
        return {"recognized": False, "items": [], "total": None}

    items: list[dict] = []
    for entry in payload.get("list") or []:
        is_file = bool(entry.get("isfile"))
        items.append(
            {
                "id": str(entry.get("id") or ""),
                "kind": "file" if is_file else "folder",
                "name": str(entry.get("name") or ""),
                "size": int(entry.get("filesize") or 0),
                "suffix": str(entry.get("suffix") or ""),
                "filetype": str(entry.get("filetype") or ""),
                "encrypted_id": str(entry.get("encryptedId") or ""),
                "modify_date": entry.get("modifyDate"),
            }
        )
    raw_total = payload.get("totalCount")
    if raw_total is None:
        raw_total = payload.get("total")
    try:
        total = int(raw_total) if raw_total is not None and not isinstance(raw_total, bool) else None
    except (TypeError, ValueError):
        total = None
    return {"recognized": True, "items": items, "total": total}
