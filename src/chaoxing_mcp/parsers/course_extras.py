"""Read-only parsers for Chaoxing course stats, wrong-question book, and topics."""

from __future__ import annotations

import html as html_mod
import re
from datetime import datetime, timedelta, timezone

from bs4 import BeautifulSoup

from ..font_decoder import FontDecoder
from .quizzes import parse_quiz_page

_CHINA_TZ = timezone(timedelta(hours=8))


def _clean_html_text(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_mod.unescape(cleaned)).strip()


def _ms_to_iso(raw: object) -> str:
    try:
        ms = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ""
    if ms <= 0:
        return ""
    return datetime.fromtimestamp(ms / 1000.0, tz=_CHINA_TZ).isoformat(timespec="seconds")


def parse_course_stats(endpoints: dict[str, dict]) -> dict:
    """Normalize `stat2-ans.chaoxing.com/stat2/study-data/*` JSON responses."""
    job_raw = (endpoints.get("job") or {}).get("data") or {}
    work_raw = (endpoints.get("work") or {}).get("data") or {}
    test_raw = (endpoints.get("test") or {}).get("data") or {}
    sign_raw = endpoints.get("sign") or {}
    point_raw = endpoints.get("point") or {}
    score_raw = (endpoints.get("score") or {}).get("data") or {}
    group_raw = (endpoints.get("groupTask") or {}).get("data") or {}
    return {
        "chapter_jobs": {
            "finished": job_raw.get("job", 0),
            "published": job_raw.get("publishJobNum", 0),
            "percent": job_raw.get("jobPer", 0),
            "rank": job_raw.get("jobRank"),
            "student_count": job_raw.get("studentCount"),
        },
        "assignments": {
            "finished": work_raw.get("finishCount", 0),
            "received": work_raw.get("receivedNum", 0),
            "finish_percent": work_raw.get("finishPer", 0.0),
            "score": work_raw.get("workScore"),
        },
        "chapter_quizzes": {
            "finished": test_raw.get("testNum", 0),
            "received": test_raw.get("receivedNum", 0),
            "finish_percent": test_raw.get("finishPer", 0.0),
            "avg_score": test_raw.get("testAvgScore"),
        },
        "attendance": {
            "attended": sign_raw.get("attendanceCount", 0),
            "total": sign_raw.get("allCount", 0),
            "percent": sign_raw.get("signPer", 0.0),
            "absent": sign_raw.get("absenceCount", 0),
            "late": sign_raw.get("lateCount", 0),
        },
        "points": {
            "points": point_raw.get("ponits", 0),
            "activity_score": point_raw.get("totalActivityScore", 0.0),
            "participation_rate": point_raw.get("activityParticipationRate", 0.0),
        },
        "group_tasks": {
            "finished": group_raw.get("taskNum", 0),
            "published": group_raw.get("publishTaskNum", 0),
            "score": group_raw.get("taskScore", 0.0),
        },
        "overall_score": {
            "visible": bool(score_raw.get("showScore")),
            "score": score_raw.get("stuScore"),
            "weights": score_raw.get("weightList") or [],
        },
    }


def parse_wrong_questions_html(
    html: str, url: str, font_decoder: FontDecoder | None = None
) -> dict:
    """Parse `/mooc2-ans/wrongque/data` wrong-question HTML snippet."""
    soup = BeautifulSoup(html, "html.parser")
    if soup.select_one("#noData") or "暂无错题" in html:
        return {
            "recognized": True,
            "question_count": 0,
            "questions": [],
            "font_obfuscated": False,
            "font_decoded": False,
            "warnings": [],
        }
    wrapped = (
        html
        if "<html" in html.lower()
        else f"<html><body><div class='mark_table'>{html}</div></body></html>"
    )
    parsed = parse_quiz_page(wrapped, url, font_decoder=font_decoder)
    if parsed["recognized"]:
        return {
            "recognized": True,
            "question_count": len(parsed["questions"]),
            "questions": parsed["questions"],
            "font_obfuscated": parsed["font_obfuscated"],
            "font_decoded": parsed["font_decoded"],
            "warnings": parsed["warnings"],
        }
    return {
        "recognized": bool(soup.select(".wrong-topic-item, .wrong-list")),
        "question_count": 0,
        "questions": [],
        "font_obfuscated": False,
        "font_decoded": False,
        "warnings": [],
    }


def parse_topics_json(payload: dict) -> dict:
    """Parse `groupweb.chaoxing.com/course/topic/{bbsid}/getTopicList` JSON response."""
    if not isinstance(payload, dict) or not payload.get("status"):
        return {"recognized": False, "topics": [], "folders": [], "circle": {}}
    circle = payload.get("circle") if isinstance(payload.get("circle"), dict) else {}
    raw_topics = payload.get("datas") or []
    topics = [
        {
            "uuid": str(t.get("uuid") or ""),
            "title": str(t.get("title") or "").strip(),
            "content": _clean_html_text(str(t.get("content") or ""))[:1000],
            "author": str(t.get("createrName") or t.get("author") or "").strip(),
            "reply_count": int(t.get("replyCount") or 0),
            "praise_count": int(t.get("praiseCount") or 0),
            "is_top": bool(t.get("isTop")),
            "create_time": _ms_to_iso(t.get("createTime")),
        }
        for t in raw_topics
        if isinstance(t, dict)
    ]
    folders = [
        {"uuid": str(f.get("folder_uuid") or ""), "name": str(f.get("name") or "")}
        for f in (payload.get("folder_list") or [])
        if isinstance(f, dict)
    ]
    return {
        "recognized": True,
        "total_topic_count": int(circle.get("topic_Count") or len(topics)),
        "topics": topics,
        "folders": folders,
    }


def _normalize_reply_dict(item: dict) -> dict:
    return {
        "reply_id": str(item.get("id") or item.get("uuid") or ""),
        "author": str(item.get("createrName") or item.get("replyName") or "").strip(),
        "content": _clean_html_text(str(item.get("content") or item.get("replyContent") or "")),
        "create_time": _ms_to_iso(item.get("createTime")) or str(item.get("timeStr") or ""),
    }


def parse_topic_replies(payload: dict | str) -> dict:
    """Parse `groupweb` topic `replysList` JSON or HTML response."""
    if isinstance(payload, dict):
        rows = payload.get("datas") or payload.get("replys") or payload.get("list") or []
        replies = [_normalize_reply_dict(r) for r in rows if isinstance(r, dict)]
        return {"recognized": True, "reply_count": len(replies), "replies": replies}
    soup = BeautifulSoup(str(payload or ""), "html.parser")
    replies = [
        {
            "reply_id": str(el.get("data-id") or el.get("id") or ""),
            "author": _clean_html_text(
                (el.select_one(".name, .author, .replyName") or el).get_text()
            )[:60],
            "content": _clean_html_text(el.get_text(" ", strip=True))[:1000],
            "create_time": "",
        }
        for el in soup.select(".replyItem, .commentItem, li[data-uuid], .reply_list li")
    ]
    return {"recognized": True, "reply_count": len(replies), "replies": replies}
