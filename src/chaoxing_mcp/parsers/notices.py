"""Read-only parsers for Chaoxing course notices (HTML) and global notice JSON."""

import hashlib
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from .parsing import object_url, parse_page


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
        content = content_el.get_text("\n", strip=True) if content_el else ""
        if not title and not content:
            continue
        author_el = row.select_one(".author, .creater, .sender")
        author = author_el.get_text(" ", strip=True) if author_el else ""
        time_el = row.select_one(".time, .date, .publish-time")
        published_at = time_el.get_text(" ", strip=True) if time_el else ""

        detail_url = ""
        if title_el and title_el.has_attr("href"):
            href = str(title_el.get("href") or "").strip()
            if href and not href.startswith(("javascript:", "#")):
                detail_url = urljoin(url, href)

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


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    if "<" not in raw:
        return raw.strip()
    return BeautifulSoup(raw, "html.parser").get_text("\n", strip=True)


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


def parse_notices_json(data: dict, base_url: str) -> dict:
    """Parse JSON returned by notice.chaoxing.com/pc/notice/getNoticeList."""
    if not isinstance(data, dict):
        return {"recognized": False, "notices": [], "last_get_id": ""}
    raw_items, last_get_id = _extract_raw_notices(data)
    if raw_items is None:
        return {"recognized": False, "notices": [], "last_get_id": ""}

    notices = [
        {
            "notice_id": str(item.get("id") or item.get("noticeId") or idx),
            "title": str(item.get("title") or "").strip(),
            "content": _strip_html(str(item.get("content") or "")),
            "author": str(item.get("createrName") or item.get("author") or "").strip(),
            "published_at": str(
                item.get("completeTime") or item.get("createTime") or ""
            ).strip(),
            "course_name": str(item.get("courseName") or "").strip(),
            "detail_url": "",
            "attachments": _notice_attachments(
                item, str(item.get("content") or ""), base_url
            ),
        }
        for idx, item in enumerate(raw_items, 1)
        if isinstance(item, dict)
    ]
    return {"recognized": True, "notices": notices, "last_get_id": last_get_id}
