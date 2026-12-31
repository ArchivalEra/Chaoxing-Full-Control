"""Generic page attachment and link parser."""

import html as html_mod
import json
import re
from datetime import timedelta, timezone
from pathlib import PurePosixPath
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

CHINA_TZ = timezone(timedelta(hours=8))

FILE_EXTENSIONS = {
    "pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx", "csv", "txt", "md",
    "zip", "rar", "7z", "tar", "gz", "jpg", "jpeg", "png", "gif", "webp", "svg",
    "mp3", "wav", "m4a", "mp4", "webm", "mov", "epub", "exe", "apk", "py",
    "java", "c", "cpp", "ipynb",
}
_OID_RE = re.compile(r"[\w-]{1,128}")
_UI_CHROME_RE = re.compile(
    r"(?:^|/)(?:pop_?close|close(?:_btn)?|loading|spacer|blank|pixel|icon_?\w*|btn_?\w*)\.(?:png|gif|jpg|svg|webp)$"
    r"|/images/(?:common|icons?|pop)/"
    r"|/mooc2/images/",
    re.I,
)


def strip_html(raw: str) -> str:
    """Strip HTML tags, unescape entities, and normalize CRLF/CR newlines."""
    if not raw:
        return ""
    if "<" not in raw:
        return raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    text = BeautifulSoup(raw, "html.parser").get_text("\n", strip=True)
    return html_mod.unescape(text).replace("\r\n", "\n").replace("\r", "\n").strip()


def is_ui_chrome_asset(url: str, name: str = "") -> bool:
    """Return True for Chaoxing UI decoration icons (e.g. popClose.png) rather than real attachments."""
    path = urlsplit(url).path
    if _UI_CHROME_RE.search(path):
        return True
    base = PurePosixPath(path).name.lower()
    if base in ("popclose.png", "pop_close.png", "close.png", "loading.gif", "spacer.gif"):
        return True
    return name.strip().lower() in ("popclose.png", "pop_close.png")


def object_url(object_id: str) -> str:
    return (
        "https://mooc1.chaoxing.com/mooc-ans/ueditorupload/read?objectId=" + object_id
    )


def _tag_label(tag: Tag) -> str:
    return str(
        tag.get("filename")
        or tag.get("data-name")
        or tag.get("download")
        or tag.get("title")
        or tag.get_text(" ", strip=True)[:160]
        or tag.get("alt")
        or ""
    )


def _add_file(files: dict[str, dict], base_url: str, url: str, name: str = "", object_id: str = "") -> None:
    full = urljoin(base_url, url)
    if urlsplit(full).scheme not in ("http", "https"):
        return
    if not object_id and is_ui_chrome_asset(full, name):
        return
    key = object_id or full
    item = {
        "filename": name
        or unquote(PurePosixPath(urlsplit(full).path).name)
        or object_id,
        "url": full,
        "object_id": object_id,
    }
    if key not in files or (name and not files[key]["filename"]):
        files[key] = item


def _extract_json_data_object(tag: Tag, files: dict[str, dict], base_url: str, name: str) -> None:
    raw_data = tag.get("data")
    if not (raw_data and str(raw_data).lstrip().startswith("{")):
        return
    try:
        data = json.loads(str(raw_data))
        oid = data.get("objectid") or data.get("objectId")
        if oid and _OID_RE.fullmatch(str(oid)):
            _add_file(files, base_url, object_url(str(oid)), data.get("name", name), str(oid))
    except (ValueError, AttributeError):
        pass


def _scan_tag_urls(
    tag: Tag, base_url: str, name: str, files: dict[str, dict], links: dict[str, dict]
) -> None:
    for attr in ("href", "src", "data", "data-url"):
        raw = str(tag.get(attr) or "").strip()
        if not raw or raw.startswith(("javascript:", "data:", "#", "blob:", "{", "[")):
            continue
        url = urljoin(base_url, raw)
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https"):
            continue
        query = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
        oid = query.get("objectid", [""])[0]
        ext = PurePosixPath(parsed.path).suffix.lower().lstrip(".")
        if (
            oid
            or ext in FILE_EXTENSIONS
            or tag.name in ("video", "audio", "source", "img")
            or tag.has_attr("download")
        ):
            _add_file(files, base_url, url, name, oid)
        elif tag.name in ("a", "iframe", "frame"):
            links[url] = {"name": name or "页面", "url": url}


def parse_page(html: str, base_url: str) -> dict:
    """Extract links and files without executing remote JavaScript."""
    soup = BeautifulSoup(html, "html.parser")
    files: dict[str, dict] = {}
    links: dict[str, dict] = {}
    for tag in soup.find_all(True):
        name = _tag_label(tag)
        oid = tag.get("objectid") or tag.get("data-objectid") or tag.get("data-object-id")
        if oid and _OID_RE.fullmatch(str(oid)):
            _add_file(files, base_url, object_url(str(oid)), name, str(oid))
        _extract_json_data_object(tag, files, base_url, name)
        _scan_tag_urls(tag, base_url, name, files, links)
    return {
        "title": soup.title.get_text(strip=True) if soup.title else "",
        "files": list(files.values()),
        "links": list(links.values()),
    }
