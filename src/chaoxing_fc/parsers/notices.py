"""Read-only parsers for Chaoxing course notices (HTML) and global notice JSON."""

import hashlib
import json
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from .parsing import object_url, parse_page, strip_html

_SENSITIVE_QUERY_KEYS = frozenset(
    {"enc", "enc_task", "enc2", "openc", "token", "sign", "userid", "uid", "cpi"}
)


def _sanitize_notice_url(raw_link: str, base_url: str) -> str:
    if not raw_link or raw_link.startswith(("javascript:", "#")):
        return ""
    joined = urljoin(base_url, raw_link)
    parts = urlsplit(joined)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in _SENSITIVE_QUERY_KEYS]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept, doseq=True), ""))


def parse_notices_html(html: str, url: str) -> dict:
    """Parse course notice listing HTML into structured notice entries."""
    soup = BeautifulSoup(html, "html.parser")
    rows: list[Tag] = soup.select(
        ".noticeList li, .notice_list li, .notice-item, ul.ulDiv > li, .list-box tr"
    )
    rows = [r for r in rows if not r.select("th")]

    notices: list[dict] = []
    for idx, row in enumerate(rows, 1):
        title_el = row.select_one(".notice-title, .title, h3, a[title], a")
        title = (
            str(title_el.get("title") or title_el.get_text(" ", strip=True))
            if title_el
            else ""
        ).strip()
        content_el = row.select_one(".content, .detail, .notice-content, p")
        content = strip_html(str(content_el)) if content_el else ""
        if not title and not content:
            continue
        author_el = row.select_one(".author, .creater, .sender")
        author = author_el.get_text(" ", strip=True) if author_el else ""
        time_el = row.select_one(".time, .date, .publish-time")
        published_at = time_el.get_text(" ", strip=True) if time_el else ""

        detail_url = _sanitize_notice_url(str(title_el.get("href") or "").strip(), url) if (title_el and title_el.has_attr("href")) else ""

        nid = str(row.get("data-id") or row.get("id") or "").strip()
        if not nid:
            nid = hashlib.sha256(f"{idx}:{title}:{published_at}".encode()).hexdigest()[:12]

        parsed_files = parse_page(str(row), url)["files"]
        notices.append(
            {
                "notice_id": nid,
                "title": title,
                "content": content,
                "author": author,
                "published_at": published_at,
                "course_name": "",
                "detail_url": detail_url,
                "attachments": parsed_files,
            }
        )

    recognized = bool(
        notices
        or soup.select_one(".noticeList, .notice_list, .list-box, ul.ulDiv")
        or any(k in html for k in ("暂无通知", "暂无公告", "没有通知"))
    )
    return {
        "recognized": recognized,
        "notices": notices,
        "last_get_id": "",
    }


def _extract_raw_notices(data: dict) -> tuple[list | None, str]:
    block = data.get("notices")
    if isinstance(block, dict):
        last_id = str(block.get("lastGetId") or "")
        if isinstance(block.get("result"), list):
            return block["result"], last_id
        if isinstance(block.get("list"), list):
            return block["list"], last_id
    if isinstance(data.get("list"), list):
        return data["list"], ""
    if isinstance(data.get("data"), list):
        return data["data"], ""
    return None, ""


def _notice_attachments(item: dict, raw_content: str, base_url: str) -> list[dict]:
    attachments: list[dict] = []
    if raw_content and "<" in raw_content:
        attachments.extend(parse_page(raw_content, base_url)["files"])
    for att in item.get("attachments") or item.get("attList") or []:
        if not isinstance(att, dict):
            continue
        oid = str(att.get("objectId") or att.get("objectid") or "").strip()
        att_url = str(att.get("url") or "").strip() or (object_url(oid) if oid else "")
        if not att_url:
            continue
        name = str(att.get("name") or att.get("title") or oid).strip()
        attachments.append(
            {"filename": name or oid, "url": urljoin(base_url, att_url), "object_id": oid}
        )
    return attachments


def _parse_notice_attachment_obj(raw_att: object) -> dict:
    if isinstance(raw_att, str):
        stripped = raw_att.strip()
        if stripped.startswith(("{", "[")):
            try:
                raw_att = json.loads(stripped)
            except ValueError:
                return {}
    if isinstance(raw_att, list):
        raw_att = next((x for x in raw_att if isinstance(x, dict)), {})
    if not isinstance(raw_att, dict):
        return {}
    web = raw_att.get("att_web")
    return web if isinstance(web, dict) else raw_att


def _extract_notice_target(item: dict, base_url: str) -> dict[str, str]:
    att = _parse_notice_attachment_obj(item.get("attachment"))
    target_id = str(
        att.get("examOrWorkId") or att.get("workId") or att.get("examId") or item.get("examOrWorkId") or ""
    ).strip()
    raw_link = str(
        att.get("intoexamorwork") or att.get("url") or item.get("intoexamorwork") or item.get("detailUrl") or item.get("url") or ""
    ).strip()
    course_id = str(att.get("courseId") or "").strip()
    if not course_id:
        m = re.search(r"courseId(\d+)", str(item.get("tag") or ""))
        course_id = m.group(1) if m else ""
    return {
        "detail_url": _sanitize_notice_url(raw_link, base_url),
        "exam_or_work_id": target_id,
        "course_id": course_id,
    }


def parse_notices_json(data: dict, base_url: str) -> dict:
    """Parse JSON returned by notice.chaoxing.com/pc/notice/getNoticeList."""
    if not isinstance(data, dict):
        return {"recognized": False, "notices": [], "last_get_id": ""}
    raw_items, last_get_id = _extract_raw_notices(data)
    if raw_items is None:
        return {"recognized": False, "notices": [], "last_get_id": ""}

    notices: list[dict] = []
    for idx, item in enumerate(raw_items, 1):
        if not isinstance(item, dict):
            continue
        target = _extract_notice_target(item, base_url)
        nid = str(item.get("uuid") or item.get("idCode") or item.get("id") or item.get("noticeId") or idx)
        notices.append(
            {
                "notice_id": nid,
                "title": strip_html(str(item.get("title") or "")),
                "content": strip_html(str(item.get("content") or "")),
                "author": str(item.get("createrName") or item.get("author") or "").strip(),
                "published_at": str(
                    item.get("completeTime") or item.get("sendTime") or item.get("createTime") or ""
                ).strip(),
                "course_id": target["course_id"],
                "course_name": str(item.get("courseName") or "").strip(),
                "detail_url": target["detail_url"],
                "exam_or_work_id": target["exam_or_work_id"],
                "attachments": _notice_attachments(
                    item, str(item.get("content") or ""), base_url
                ),
            }
        )
    return {"recognized": True, "notices": notices, "last_get_id": last_get_id}
