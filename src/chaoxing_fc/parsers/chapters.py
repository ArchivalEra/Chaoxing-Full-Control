"""Read-only parsers for Chaoxing course chapters, menus, and study cards."""

import json
import re
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from .materials import is_materials_url, update_query
from .quizzes import (  # noqa: F401 - re-exported for compatibility
    ANSWER_TYPE_NAMES,
    _clean_text,
    _detect_font_obfuscation,
    _detect_quiz_status,
    _extract_answer_text,
    _extract_images,
    _parse_mooc2_question,
    _parse_timu_question,
    _strip_brackets,
    parse_quiz_page,
)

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


def _studentstudy_url(
    course_id: str,
    class_id: str,
    chapter_id: str,
) -> str:
    params = {"chapterId": chapter_id, "courseId": course_id, "clazzid": class_id}
    return update_query(
        "https://mooc1.chaoxing.com/mooc-ans/mycourse/studentstudy", **params
    )


def _extract_hidden_inputs(soup: BeautifulSoup) -> dict[str, str]:
    hidden: dict[str, str] = {}
    for inp in soup.select('input[type="hidden"]'):
        val = str(inp.get("value") or "").strip()
        if not val:
            continue
        for attr in ("id", "name"):
            key = str(inp.get(attr) or "").strip().lower()
            if key and key not in hidden:
                hidden[key] = val
    return hidden


def _classify_menu_link(links: dict[str, str], target: str, text: str) -> None:
    path = urlsplit(target).path.lower()
    if "materials" not in links and is_materials_url(target):
        links["materials"] = target
    elif "work" not in links and ("/work/" in path or "作业" in text):
        links["work"] = target
    elif "exam" not in links and ("/exam/" in path or "考试" in text):
        links["exam"] = target
    elif "notice" not in links and (
        "/notice" in path or "通知" in text or "公告" in text
    ):
        links["notice"] = target
    elif "discuss" not in links and ("/topiclist" in path or "讨论" in text):
        links["discuss"] = target
    elif "wrongque" not in links and ("/wrongque/" in path or "错题" in text):
        links["wrongque"] = target
    elif "study_data" not in links and ("/study-data/" in path or "学习记录" in text):
        links["study_data"] = target


def parse_course_menu(html: str, url: str) -> dict:
    """Extract course sidebar menu URLs and hidden enc tokens without running JS."""
    soup = BeautifulSoup(html, "html.parser")
    hidden = _extract_hidden_inputs(soup)
    links: dict[str, str] = {}
    for a in soup.select("a[data-url], a[href]"):
        raw = str(a.get("data-url") or a.get("href") or "").strip()
        if not raw or raw.startswith(("javascript:", "#")):
            continue
        _classify_menu_link(links, urljoin(url, raw), a.get_text(" ", strip=True))
    return {
        "hidden": hidden,
        "work_enc": hidden.get("workenc", ""),
        "exam_enc": hidden.get("examenc", ""),
        "enc": hidden.get("enc", ""),
        "openc": hidden.get("openc", ""),
        "bbs_id": hidden.get("bbsid", ""),
        "links": links,
    }


def _v2_unit_header(unit: Tag) -> tuple[str, str]:
    unit_num_el = unit.select_one(".catalog_title.chapter_Thats_bnt .catalog_num")
    unit_title_el = unit.select_one(
        ".catalog_title.chapter_Thats_bnt .catalog_name a span, "
        ".catalog_title.chapter_Thats_bnt .catalog_name a"
    )
    unit_number = unit_num_el.get_text(" ", strip=True) if unit_num_el else ""
    if not unit_title_el:
        return unit_number, ""
    raw = str(unit_title_el.get("title") or unit_title_el.get_text(" ", strip=True))
    return unit_number, raw.strip()


def _v2_item_status(item: Tag) -> str:
    tip_el = item.select_one(".bntHoverTips")
    if tip_el and tip_el.get_text(" ", strip=True):
        return tip_el.get_text(" ", strip=True)
    pending_el = item.select_one(".catalog_points_yi, .orangeNew")
    if not pending_el:
        return ""
    cnt = pending_el.get_text(" ", strip=True)
    return f"未完成任务点({cnt})" if cnt else "未完成"


def _v2_item_title(item: Tag, number: str) -> str:
    title = str(item.get("title") or "").strip()
    if title:
        return title
    name_el = item.select_one(".clicktitle")
    if not name_el:
        return ""
    full = name_el.get_text(" ", strip=True)
    if number and full.startswith(number):
        return full[len(number) :].strip()
    return full


def _parse_units_v2(
    units: list[Tag], course_id: str, class_id: str
) -> list[dict]:
    chapters: list[dict] = []
    seen_ids: set[str] = set()
    for unit in units:
        unit_number, unit_title = _v2_unit_header(unit)
        for item in unit.select('.catalog_level .chapter_item[id^="cur"]'):
            raw_id = str(item.get("id", ""))[3:]
            if not raw_id.isdecimal() or raw_id in seen_ids:
                continue
            seen_ids.add(raw_id)
            num_el = item.select_one(".catalog_sbar")
            number = num_el.get_text(" ", strip=True) if num_el else ""
            chapters.append(
                {
                    "chapter_id": raw_id,
                    "number": number,
                    "title": _v2_item_title(item, number),
                    "unit_number": unit_number,
                    "unit_title": unit_title,
                    "status": _v2_item_status(item),
                    "url": _studentstudy_url(course_id, class_id, raw_id),
                }
            )
    return chapters


def _v1_unit_header(unit: Tag) -> tuple[str, str]:
    h2 = unit.select_one("h2.levelfirst")
    if not h2:
        return "", ""
    unum_el = h2.select_one(".chapterNumber")
    unit_number = unum_el.get_text(" ", strip=True) if unum_el else ""
    a_el = h2.select_one("a")
    if not a_el:
        return unit_number, ""
    unit_title = str(a_el.get("title") or "").strip()
    if unit_title:
        return unit_number, unit_title
    full = a_el.get_text(" ", strip=True)
    if unit_number and full.startswith(unit_number):
        return unit_number, full[len(unit_number) :].strip()
    return unit_number, full


def _v1_link_status(link: Tag) -> str:
    icon_el = link.select_one(".icon em")
    if not icon_el:
        return ""
    classes = set(icon_el.get("class") or [])
    if "openlock" in classes:
        return "已完成"
    if "orange" in classes:
        cnt = icon_el.get_text(" ", strip=True)
        return f"未完成任务点({cnt})" if cnt else "未完成"
    if "lock" in classes:
        return "未解锁"
    return ""


def _parse_units_v1(units: list[Tag], url: str) -> list[dict]:
    chapters: list[dict] = []
    seen_ids: set[str] = set()
    for unit in units:
        unit_number, unit_title = _v1_unit_header(unit)
        for link in unit.select('a[href*="studentstudy"]'):
            href = urljoin(url, str(link.get("href") or ""))
            lq = {k.lower(): v[0] for k, v in parse_qs(urlsplit(href).query).items()}
            cid = lq.get("chapterid") or lq.get("knowledgeid", "")
            if not cid.isdecimal() or cid in seen_ids:
                continue
            seen_ids.add(cid)
            num_el = link.select_one(".chapterNumber")
            title_el = link.select_one(".articlename")
            title = (
                str(title_el.get("title") or title_el.get_text(" ", strip=True))
                if title_el
                else str(link.get("title") or link.get_text(" ", strip=True))
            ).strip()
            chapters.append(
                {
                    "chapter_id": cid,
                    "number": num_el.get_text(" ", strip=True) if num_el else "",
                    "title": title,
                    "unit_number": unit_number,
                    "unit_title": unit_title,
                    "status": _v1_link_status(link),
                    "url": _strip_sensitive_query(href),
                }
            )
    return chapters


def parse_chapters(html: str, url: str) -> dict:
    """Parse course chapter catalog from either mooc2-ans or legacy mooc-ans pages."""
    soup = BeautifulSoup(html, "html.parser")
    query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    units_v2 = soup.select(".chapter_unit")
    if units_v2:
        chapters = _parse_units_v2(
            units_v2,
            query.get("courseid", ""),
            query.get("clazzid") or query.get("classid", ""),
        )
        return {"recognized": True, "chapters": chapters, "warnings": []}

    units_v1 = soup.select(".units")
    if units_v1:
        return {
            "recognized": True,
            "chapters": _parse_units_v1(units_v1, url),
            "warnings": [],
        }

    if soup.select_one("#fanyaChapter, .fanyaChapterWhite") or any(
        k in html for k in ("暂无章节", "没有章节")
    ):
        return {"recognized": True, "chapters": [], "warnings": []}

    return {"recognized": False, "chapters": [], "warnings": []}


def parse_card_count(html: str) -> int | None:
    """Parse the number of study cards in a chapter from studentstudyAjax HTML."""
    soup = BeautifulSoup(html, "html.parser")
    card_input = soup.select_one("#cardcount, input[name='cardcount']")
    if card_input is not None:
        raw = str(card_input.get("value", "")).strip()
        if raw.isdecimal():
            return int(raw)
    tabs = soup.select('[onclick*="changeDisplayContent"]')
    if tabs:
        return len(tabs)
    if soup.select_one("#chapterId, #chapterIdid"):
        return 0
    return None


def _scan_json_object(html: str, start: int) -> dict | None:
    decoder = json.JSONDecoder()
    try:
        parsed, _ = decoder.raw_decode(html, start)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def extract_marg(html: str) -> dict | None:
    """Safely extract the JSON object assigned to `mArg = {...}` without running JS."""
    for match in re.finditer(r"\bmArg\s*=\s*\{", html):
        parsed = _scan_json_object(html, match.end() - 1)
        if parsed is not None:
            return parsed
    return None


def _parse_work_attachment(att: dict, prop: dict, ctx: dict[str, str]) -> dict | None:
    work_id = str(prop.get("workid") or "")
    if not work_id:
        return None
    job_id = str(att.get("jobid") or prop.get("jobid") or "")
    origin_job_id = str(prop.get("_jobid") or job_id)
    work_type = str(prop.get("worktype") or "")
    work_url = update_query(
        "https://mooc1.chaoxing.com/mooc-ans/api/work",
        api="1",
        workId=work_id,
        jobid=job_id,
        originJobId=origin_job_id,
        needRedirect="true",
        skipHeader="true",
        knowledgeid=ctx["knowledge_id"],
        ktoken=ctx["ktoken"],
        cpi=ctx["cpi"],
        ut="s",
        clazzId=ctx["class_id"],
        type="b" if work_type == "workB" else "",
        enc=str(att.get("enc") or ""),
        utenc="",
        mooc2="1",
        courseid=ctx["course_id"],
    )
    return {
        "work_id": work_id,
        "job_id": job_id,
        "title": str(prop.get("title") or "").strip(),
        "work_type": work_type,
        "url": work_url,
    }


def _parse_file_attachment(att: dict, prop: dict, att_type: str) -> dict | None:
    oid = str(prop.get("objectid") or att.get("objectId") or "")
    if not oid:
        return None
    return {
        "type": att_type,
        "name": str(prop.get("name") or prop.get("title") or "").strip(),
        "object_id": oid,
        "job_id": str(att.get("jobid") or prop.get("jobid") or ""),
        "size": str(prop.get("size") or ""),
        "file_type": str(prop.get("type") or att_type or "").lstrip("."),
    }


def _extract_card_rich_text(soup: BeautifulSoup, base_url: str) -> tuple[str, list[str]]:
    content_node = soup.select_one(".ans-cc")
    if content_node is None:
        return "", []
    clone = BeautifulSoup(str(content_node), "html.parser")
    for unwanted in clone.select("script, style, iframe"):
        unwanted.decompose()
    return _clean_text(clone)[:50_000], _extract_images([clone], base_url)


def parse_chapter_cards(html: str, base_url: str) -> dict:
    """Extract work/quiz entries, attachment metadata, and rich text from /knowledge/cards."""
    soup = BeautifulSoup(html, "html.parser")
    text_content, images = _extract_card_rich_text(soup, base_url)
    marg = extract_marg(html)
    if not marg:
        return {
            "has_marg": False,
            "defaults": {},
            "works": [],
            "attachments": [],
            "text_content": text_content,
            "images": images,
        }

    defaults = marg.get("defaults") if isinstance(marg.get("defaults"), dict) else {}
    query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(base_url).query).items()}
    ctx = {
        "course_id": str(defaults.get("courseid") or query.get("courseid") or ""),
        "class_id": str(defaults.get("clazzId") or query.get("clazzid") or ""),
        "knowledge_id": str(defaults.get("knowledgeid") or query.get("knowledgeid") or ""),
        "cpi": str(defaults.get("cpi") or query.get("cpi") or ""),
        "ktoken": str(defaults.get("ktoken") or ""),
    }
    raw_atts = marg.get("attachments")
    works: list[dict] = []
    attachments: list[dict] = []
    for att in raw_atts if isinstance(raw_atts, list) else []:
        if not isinstance(att, dict):
            continue
        prop = att.get("property") if isinstance(att.get("property"), dict) else {}
        att_type = str(att.get("type") or prop.get("module") or "")
        if att_type == "workid" or prop.get("module") == "work":
            wk = _parse_work_attachment(att, prop, ctx)
            if wk:
                works.append(wk)
        else:
            fa = _parse_file_attachment(att, prop, att_type)
            if fa:
                attachments.append(fa)

    return {
        "has_marg": True,
        "defaults": defaults,
        "works": works,
        "attachments": attachments,
        "text_content": text_content,
        "images": images,
    }
