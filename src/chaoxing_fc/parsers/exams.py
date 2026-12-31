"""Read-only parsers for Chaoxing exam lists with strict non-trigger review gates."""

import hashlib
import re
from datetime import datetime
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from .assignments import _classify_deadline_state, parse_deadline_iso

_UNSAFE_EXAM_URL_RE = re.compile(
    r"(?:startExam|enterExam|reVersionTestStartNew|testPaperNew|doExam|takeExam|gotoExam)",
    re.I,
)
_VIEW_EXAM_URL_RE = re.compile(
    r"(?:look|view|check|mark|score|review|yipiyue|result|examnotes)",
    re.I,
)
_EXAM_STATUS_KEYWORDS = (
    "已批阅",
    "查看试卷",
    "已交卷",
    "已提交",
    "待批阅",
    "进行中",
    "继续考试",
    "未开始",
    "待考试",
    "去考试",
    "已过期",
    "已截止",
    "缺考",
    "已结束",
    "已完成",
)
_STATUS_RULES = (
    (("已批阅", "查看试卷", "已完成", "查看详情"), "graded"),
    (("已交卷", "已提交", "待批阅"), "submitted"),
    (("进行中", "正在考试", "继续考试"), "in_progress"),
    (("已过期", "已截止", "缺考", "已结束"), "expired"),
    (("未开始", "待考试", "未交", "未提交", "未完成", "去考试", "参加考试", "开始考试"), "not_started"),
)


_VIEW_EXAM_ANSWER_RE = re.compile(
    r"""viewExamAnswer\s*\(\s*['"]?(\d+)['"]?\s*,\s*['"]?(\d+)['"]?\s*\)""",
)


def is_safe_exam_review_url(url: str) -> bool:
    """Return True iff the exam URL points strictly to a read-only review/result page."""
    if not url or _UNSAFE_EXAM_URL_RE.search(url) or _UNSAFE_EXAM_URL_RE.search(unquote(url)):
        return False
    parts = urlsplit(url)
    query = {k.lower(): v[0] for k, v in parse_qs(parts.query).items()}
    if parts.path.lower().endswith("/transfer") and query.get("refer"):
        refer_parts = urlsplit(unquote(query["refer"]))
        refer_q = {k.lower(): v[0] for k, v in parse_qs(refer_parts.query).items()}
        return bool(_VIEW_EXAM_URL_RE.search(refer_parts.path)) or any(
            refer_q.get(k) == "1" for k in ("view", "look", "isview")
        )
    return bool(_VIEW_EXAM_URL_RE.search(parts.path)) or any(
        query.get(k) == "1" for k in ("view", "look", "isview")
    )


def _normalize_exam_status(raw: str, has_score: bool = False) -> str:
    txt = raw.strip()
    for tokens, mapped in _STATUS_RULES:
        if any(k in txt for k in tokens):
            return mapped
    return "graded" if has_score else "unknown"


def _is_ignored_exam_link(link: Tag, href: str) -> bool:
    classes = {str(c).lower() for c in (link.get("class") or ())}
    if "insightbtn" in classes or "智能分析" in link.get_text(" ", strip=True):
        return True
    return "study-knowledge/ans" in href.lower()


def _extract_view_exam_answer(node: Tag) -> tuple[str, str] | None:
    for el in (node, *node.select("[onclick]")):
        onclick = str(el.get("onclick") or "")
        m = _VIEW_EXAM_ANSWER_RE.search(onclick)
        if m:
            return m.group(1), m.group(2)
    return None


def _extract_exam_url(node: Tag, base_url: str) -> str:
    raw = str(node.get("data") or node.get("data-url") or "").strip()
    if raw and ("/" in raw or raw.startswith("http")):
        return urljoin(base_url, raw)
    for link in node.select("a[href]"):
        href = str(link.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "#")):
            continue
        if _is_ignored_exam_link(link, href):
            continue
        return urljoin(base_url, href)
    for el in (node, *node.select("[onclick]")):
        onclick = str(el.get("onclick") or "")
        m = re.search(r"""['"]((?:https?://|/)[^'"]+)['"]""", onclick)
        if m:
            return urljoin(base_url, m.group(1))
    return ""


def _extract_list_context(soup: BeautifulSoup, base_url: str) -> dict[str, str]:
    query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(base_url).query).items()}

    def _val(selector: str, *keys: str) -> str:
        el = soup.select_one(selector)
        if el and el.get("value"):
            return str(el.get("value")).strip()
        for k in keys:
            if query.get(k):
                return query[k]
        return ""

    return {
        "course_id": _val("#courseId", "courseid", "moocid"),
        "clazz_id": _val("#classId", "classid", "clazzid"),
        "cpi": _val("#cpi", "cpi"),
    }


def _extract_insight_meta(row: Tag) -> dict[str, str]:
    for link in row.select("a[href]"):
        href = str(link.get("href") or "").strip()
        if _is_ignored_exam_link(link, href):
            q = {k.lower(): v[0] for k, v in parse_qs(urlsplit(href).query).items()}
            return {
                "relation_id": q.get("relationid", ""),
                "clazz_id": q.get("clazzid", ""),
                "cpi": q.get("cpi", ""),
            }
    return {"relation_id": "", "clazz_id": "", "cpi": ""}


def _build_view_exam_url(
    base_url: str, ctx: dict[str, str], exam_id: str, answer_id: str
) -> str:
    if not (ctx.get("course_id") and ctx.get("clazz_id") and exam_id and answer_id):
        return ""
    sp = urlsplit(base_url)
    origin = (
        f"{sp.scheme}://{sp.netloc}" if sp.scheme and sp.netloc else "https://mooc1.chaoxing.com"
    )
    params = [
        ("courseId", ctx["course_id"]),
        ("classId", ctx["clazz_id"]),
        ("examId", exam_id),
        ("examAnswerId", answer_id),
    ]
    if ctx.get("cpi"):
        params.append(("cpi", ctx["cpi"]))
    return f"{origin}/exam-ans/exam/test/look?{urlencode(params)}"


def _row_fields(row: Tag) -> tuple[str, str, str, str] | None:
    if row.name == "tr" and "dataTr" in (row.get("class") or []):
        tds = row.select("td")
        if len(tds) < 6:
            return None
        exam_state = tds[5].get_text(" ", strip=True)
        answer_state = tds[6].get_text(" ", strip=True) if len(tds) > 6 else ""
        return (
            tds[1].get_text(" ", strip=True),
            tds[2].get_text(" ", strip=True),
            answer_state or exam_state,
            tds[7].get_text(" ", strip=True) if len(tds) > 7 else "",
        )
    title_el = row.select_one(
        ".mark_name, .overHidden2, p.title, .title, h3, a[title], p"
    )
    title = (
        str(title_el.get("title") or title_el.get_text(" ", strip=True))
        if title_el
        else ""
    ).strip()
    return (title, "", "", "") if title else None


def _row_raw_status(row: Tag, preset: str) -> str:
    if preset:
        return preset
    status_el = row.select_one(".status, .examStatus, .state")
    if status_el and status_el.get_text(" ", strip=True):
        return status_el.get_text(" ", strip=True)
    for sp in row.select("span, a"):
        st = sp.get_text(" ", strip=True)
        if any(k in st for k in _EXAM_STATUS_KEYWORDS):
            return st
    return ""


def _row_score(row: Tag, preset: str) -> str:
    if preset:
        return preset
    score_el = row.select_one(".score, .fs, .mark_score")
    if score_el and score_el.get_text(" ", strip=True):
        return score_el.get_text(" ", strip=True)
    m_sc = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*分", row.get_text(" ", strip=True))
    return m_sc.group(1) if m_sc else ""


def _row_times(row: Tag, preset_start: str) -> tuple[str, str]:
    start_time, deadline = preset_start, ""
    for node in row.select(".time, .deadline, span, p"):
        t = node.get_text(" ", strip=True)
        if t in _EXAM_STATUS_KEYWORDS:
            continue
        if "开始" in t and not start_time:
            start_time = t
        if any(k in t for k in ("截止", "结束", "剩余")) and not deadline:
            deadline = t
    return start_time, deadline or start_time


def _resolve_exam_id(
    row: Tag,
    query: dict[str, str],
    refer_q: dict[str, str],
    va_id: str,
    rel_id: str,
    fallback_key: str,
) -> str:
    return (
        str(row.get("data-examid") or row.get("data-id") or "").strip()
        or va_id
        or query.get("examid")
        or refer_q.get("examid")
        or query.get("testpaperid")
        or query.get("id")
        or rel_id
        or hashlib.sha256(fallback_key.encode("utf-8")).hexdigest()[:12]
    )


def _parse_exam_row(
    row: Tag,
    idx: int,
    base_url: str,
    now: datetime | None,
    list_ctx: dict[str, str] | None = None,
) -> dict | None:
    fields = _row_fields(row)
    if fields is None or not fields[0]:
        return None
    title, preset_start, preset_status, preset_score = fields
    detail_url = _extract_exam_url(row, base_url)
    va = _extract_view_exam_answer(row)
    insight = _extract_insight_meta(row)
    ctx = dict(list_ctx or {})
    if not ctx.get("clazz_id") and insight["clazz_id"]:
        ctx["clazz_id"] = insight["clazz_id"]
    if not ctx.get("cpi") and insight["cpi"]:
        ctx["cpi"] = insight["cpi"]
    if not detail_url and va:
        detail_url = _build_view_exam_url(base_url, ctx, va[0], va[1])
    query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(detail_url).query).items()}
    refer_q: dict[str, str] = {}
    if query.get("refer"):
        refer_q = {k.lower(): v[0] for k, v in parse_qs(urlsplit(query["refer"]).query).items()}
    exam_id = _resolve_exam_id(
        row, query, refer_q, va[0] if va else "", insight["relation_id"], detail_url or f"{idx}:{title}"
    )
    raw_status = _row_raw_status(row, preset_status)
    score = _row_score(row, preset_score)
    start_time, deadline = _row_times(row, preset_start)
    status = _normalize_exam_status(raw_status, has_score=bool(re.search(r"\d", score)))
    deadline_iso = parse_deadline_iso(deadline, now=now)
    can_view_paper = status in ("graded", "submitted") and is_safe_exam_review_url(detail_url)
    return {
        "exam_id": exam_id,
        "course_id": query.get("moocid") or refer_q.get("courseid") or query.get("courseid") or ctx.get("course_id") or "",
        "clazz_id": query.get("clazzid") or refer_q.get("classid") or query.get("classid") or ctx.get("clazz_id") or "",
        "title": title,
        "status": status,
        "raw_status": raw_status,
        "score": score or None,
        "start_time": start_time,
        "deadline": deadline,
        "deadline_iso": deadline_iso,
        "deadline_state": _classify_deadline_state(status, deadline_iso, deadline),
        "detail_url": detail_url,
        "can_view_paper": can_view_paper,
    }


def parse_exams_list(
    html: str, url: str, now: datetime | None = None
) -> dict:
    """Parse mooc2 or legacy Chaoxing exam listing HTML."""
    soup = BeautifulSoup(html, "html.parser")
    list_ctx = _extract_list_context(soup, url)
    rows: list[Tag] = soup.select(
        ".bottomList ul > li, .examList li, ul.ulDiv > li, li[onclick]"
    )
    if not rows:
        rows = [tr for tr in soup.select("table tbody tr, table tr") if not tr.select("th")]

    items: list[dict] = []
    seen_ids: set[str] = set()
    for idx, row in enumerate(rows, 1):
        item = _parse_exam_row(row, idx, url, now, list_ctx=list_ctx)
        if item and item["exam_id"] not in seen_ids:
            seen_ids.add(item["exam_id"])
            items.append(item)

    recognized = bool(
        items
        or soup.select_one(
            ".bottomList, .examList, ul.ulDiv, input[name='examEnc'], #examEnc, #examListForm"
        )
        or any(k in html for k in ("暂无考试", "没有考试"))
    )
    return {"recognized": recognized, "exams": items}
