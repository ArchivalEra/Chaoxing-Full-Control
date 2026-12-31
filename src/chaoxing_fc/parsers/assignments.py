"""Read-only parsers for Chaoxing assignment lists and deadline strings."""

import hashlib
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from .parsing import CHINA_TZ

_ABS_DT_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?")
_REL_DT_RE = re.compile(
    r"(?:剩余|距离截止|截止还剩)[：:\s]*"
    r"(?:(\d+)\s*天)?\s*(?:(\d+)\s*小时)?\s*(?:(\d+)\s*分(?:钟)?)?"
)


def _classify_deadline_state(status: str, deadline_iso: str, deadline_raw: str) -> str:
    if status == "expired":
        return "expired"
    if deadline_iso:
        return "dated"
    if not deadline_raw:
        return (
            "no_deadline"
            if status in ("unsubmitted", "submitted", "graded", "redo", "not_started", "in_progress")
            else "unknown"
        )
    return "unknown"


def parse_deadline_iso(text: str, now: datetime | None = None) -> str:
    """Parse absolute or relative Chaoxing deadline strings into ISO-8601 format."""
    if not text:
        return ""
    tz = now.tzinfo if (now is not None and now.tzinfo is not None) else CHINA_TZ

    m_abs = _ABS_DT_RE.search(text)
    if m_abs:
        year, month, day, hour, minute, second = (
            int(m_abs.group(1)),
            int(m_abs.group(2)),
            int(m_abs.group(3)),
            int(m_abs.group(4)),
            int(m_abs.group(5)),
            int(m_abs.group(6) or 0),
        )
        try:
            dt = datetime(year, month, day, hour, minute, second, tzinfo=tz)
            return dt.isoformat(timespec="seconds")
        except ValueError:
            return ""

    m_rel = _REL_DT_RE.search(text)
    if m_rel and any(m_rel.groups()):
        days = int(m_rel.group(1) or 0)
        hours = int(m_rel.group(2) or 0)
        minutes = int(m_rel.group(3) or 0)
        base = now or datetime.now(tz)
        if base.tzinfo is None:
            base = base.replace(tzinfo=tz)
        target = base + timedelta(days=days, hours=hours, minutes=minutes)
        return target.isoformat(timespec="seconds")

    return ""


def _normalize_assignment_status(raw: str, has_score: bool = False) -> str:
    txt = raw.strip()
    if any(k in txt for k in ("打回", "重做", "退回")):
        return "redo"
    if any(k in txt for k in ("已批阅", "已完成", "查看")):
        return "graded"
    if any(k in txt for k in ("待批阅", "已提交", "已交")):
        return "submitted"
    if any(k in txt for k in ("已过期", "已截止", "过期")):
        return "expired"
    if any(k in txt for k in ("未交", "未提交", "待提交", "去提交", "做作业", "去完成")):
        return "unsubmitted"
    if has_score:
        return "graded"
    return "unknown"


def _extract_detail_url(node: Tag, base_url: str) -> str:
    raw = str(node.get("data") or node.get("data-url") or "").strip()
    if raw and ("/" in raw or raw.startswith("http")):
        return urljoin(base_url, raw)
    link = node.select_one("a[href]")
    if link:
        href = str(link.get("href") or "").strip()
        if href and not href.startswith(("javascript:", "#")):
            return urljoin(base_url, href)
    onclick = str(node.get("onclick") or "")
    m = re.search(r"""['"]((?:https?://|/)[^'"]+)['"]""", onclick)
    if m:
        return urljoin(base_url, m.group(1))
    return ""


def _extract_row_status(row: Tag) -> str:
    status_el = row.select_one(".status, .workStatus, .state, .fr.state, .pt5")
    if status_el and status_el.get_text(" ", strip=True):
        return status_el.get_text(" ", strip=True)
    keywords = ("未交", "未提交", "已交", "已提交", "批阅", "打回", "过期", "截止", "查看")
    for sp in row.select("span"):
        st = sp.get_text(" ", strip=True)
        if any(k in st for k in keywords):
            return st
    return ""


def _extract_row_score(row: Tag) -> str | None:
    score_el = row.select_one(".score, .fs, .mark_score")
    if score_el:
        txt = score_el.get_text(" ", strip=True)
        if txt and "分钟" not in txt and "剩余" not in txt:
            return txt
    m_sc = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*分(?!钟)", row.get_text(" ", strip=True))
    return m_sc.group(1) if m_sc else None


def _extract_row_deadline(row: Tag, now: datetime | None) -> str:
    for node in row.select(".time, .deadline, .fr, span, p"):
        t = node.get_text(" ", strip=True)
        if (any(k in t for k in ("剩余", "截止", "时间")) or _ABS_DT_RE.search(t)) and (
            parse_deadline_iso(t, now=now) or "剩余" in t or "截止" in t
        ):
            return t
    full_text = row.get_text(" ", strip=True)
    m_rel = _REL_DT_RE.search(full_text)
    if m_rel:
        return m_rel.group(0)
    m_abs = _ABS_DT_RE.search(full_text)
    return m_abs.group(0) if m_abs else ""


def _split_deadline_remaining(raw: str) -> tuple[str, str]:
    txt = raw.strip()
    if not txt:
        return "", ""
    m_rel = _REL_DT_RE.search(txt)
    if _ABS_DT_RE.search(txt):
        return txt, (m_rel.group(0).strip() if m_rel else "")
    if m_rel:
        return "", txt
    return txt, ""


def _parse_assignment_row(row: Tag, idx: int, base_url: str, now: datetime | None) -> dict | None:
    title_el = row.select_one(
        ".mark_name, .overHidden2, p.title, .title, h3, a[title], .titTxt a, p"
    )
    title = (
        str(title_el.get("title") or title_el.get_text(" ", strip=True))
        if title_el
        else ""
    ).strip()
    if not title:
        return None
    detail_url = _extract_detail_url(row, base_url)
    query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(detail_url).query).items()}
    work_id = (
        str(row.get("data-workid") or row.get("workid") or "").strip()
        or query.get("workid", "")
        or query.get("id", "")
        or hashlib.sha256((detail_url or f"{idx}:{title}").encode("utf-8")).hexdigest()[:12]
    )
    raw_status = _extract_row_status(row)
    raw_score = _extract_row_score(row)
    status = _normalize_assignment_status(raw_status, has_score=bool(raw_score))
    score = raw_score if status in ("graded", "submitted", "redo") else None
    deadline_raw = _extract_row_deadline(row, now)
    deadline, remaining = _split_deadline_remaining(deadline_raw)
    deadline_iso = parse_deadline_iso(deadline_raw, now=now)
    return {
        "work_id": work_id,
        "title": title,
        "status": status,
        "raw_status": raw_status,
        "score": score,
        "deadline": deadline,
        "remaining": remaining,
        "deadline_iso": deadline_iso,
        "deadline_state": _classify_deadline_state(status, deadline_iso, deadline_raw),
        "detail_url": detail_url,
    }


def parse_assignments_list(
    html: str, url: str, now: datetime | None = None
) -> dict:
    """Parse mooc2 or legacy Chaoxing assignment listing HTML."""
    soup = BeautifulSoup(html, "html.parser")
    rows: list[Tag] = soup.select(
        'li[onclick*="goTask"], .bottomList ul > li, .workList li, .work-list li, ul.ulDiv > li'
    )
    if not rows:
        rows = [tr for tr in soup.select("table tbody tr, table tr") if not tr.select("th")]

    items: list[dict] = []
    seen_ids: set[str] = set()
    for idx, row in enumerate(rows, 1):
        item = _parse_assignment_row(row, idx, url, now)
        if item and item["work_id"] not in seen_ids:
            seen_ids.add(item["work_id"])
            items.append(item)

    recognized = bool(
        items
        or soup.select_one(
            ".bottomList, .workList, .work-list, ul.ulDiv, input[name='workEnc'], #workEnc"
        )
        or any(k in html for k in ("暂无作业", "没有作业"))
    )
    return {"recognized": recognized, "assignments": items}


def parse_stu_work_list(
    html: str,
    base_url: str = "https://mooc1-api.chaoxing.com/work/stu-work?vx=0",
    now: datetime | None = None,
) -> dict:
    """Parse global `mooc1-api.chaoxing.com/work/stu-work?vx=0` HTML listing."""
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.select("li[data]")
    items: list[dict] = []
    seen: set[str] = set()
    for li in rows:
        data_url = urljoin(base_url, str(li.get("data") or "").strip())
        if not data_url:
            continue
        query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(data_url).query).items()}
        taskref_id = query.get("taskrefid", "")
        course_id = query.get("courseid", "")
        clazz_id = query.get("clazzid", "")
        enc_task = query.get("enc_task", "")
        dedup = f"{course_id}:{clazz_id}:{taskref_id or data_url}"
        if dedup in seen:
            continue
        seen.add(dedup)

        lbl_el = li.select_one("[aria-label]")
        lbl = str(lbl_el.get("aria-label") or "") if lbl_el else ""
        p_el = li.select_one("p")
        name = p_el.get_text(" ", strip=True) if p_el else ""
        raw_text = li.get_text(" ", strip=True)
        if not name and raw_text:
            name = raw_text.split()[0]

        st_m = re.search(r"作业状态(.+?)所属课程", lbl)
        raw_status = st_m.group(1).strip() if st_m else ""
        if not raw_status:
            for cand in ("未提交", "待批阅", "已完成", "已过期", "已退回"):
                if cand in raw_text:
                    raw_status = cand
                    break

        crs_m = re.search(r"所属课程(.+?)(?:剩余|$)", lbl)
        course_raw = crs_m.group(1).strip() if crs_m else ""

        rem_m = re.search(r"剩余(?:时间)?(?:剩余)?(.+)$", lbl)
        rem_val = rem_m.group(1).strip() if rem_m else ""
        remaining = f"剩余{rem_val}" if rem_val else ""
        deadline_iso = parse_deadline_iso(remaining, now=now) if remaining else ""

        status = _normalize_assignment_status(raw_status)
        items.append(
            {
                "work_id": taskref_id,
                "title": name,
                "name": name,
                "status": status,
                "raw_status": raw_status,
                "score": None,
                "course_raw": course_raw,
                "course_name": course_raw,
                "deadline": "",
                "remaining": remaining,
                "deadline_iso": deadline_iso,
                "deadline_state": _classify_deadline_state(status, deadline_iso, remaining),
                "taskref_id": taskref_id,
                "course_id": course_id,
                "clazz_id": clazz_id,
                "enc_task": enc_task,
                "data_url": data_url,
            }
        )

    recognized = bool(items or "作业列表" in html or "stu-work" in base_url)
    return {"recognized": recognized, "items": items}

