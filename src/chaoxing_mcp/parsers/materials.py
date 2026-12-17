"""Parse the two Chaoxing course-material listing formats without running JS."""

import re
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup


def update_query(url: str, **updates) -> str:
    parts = urlsplit(url)
    query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
    query.update({k: str(v) for k, v in updates.items()})
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def to_open_args(source: str) -> list[str]:
    """Read only literal arguments of toOpen; never evaluate expressions/code."""
    match = re.search(r"\btoOpen\s*\(", source)
    if not match:
        return []
    token = re.compile(
        r"""\s*(?:'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)"|(-?\d+))\s*([,)])"""
    )
    pos, args = match.end(), []
    for _ in range(10):
        value = token.match(source, pos)
        if not value:
            return []
        raw = next(x for x in value.groups()[:3] if x is not None)
        args.append(re.sub(r"\\(['\"\\])", r"\1", raw))
        pos = value.end()
        if value.group(4) == ")":
            break
    return args


def is_materials_url(url: str) -> bool:
    return bool(re.search(r"/coursedata(?:/|$)", urlsplit(url).path))


def _extract_material_context(soup: BeautifulSoup, url: str) -> tuple[dict[str, str], dict[str, str]]:
    hidden: dict[str, str] = {}
    for tag in soup.select('input[type="hidden"]'):
        for key in (tag.get("id"), tag.get("name")):
            if key:
                hidden[str(key).lower()] = str(tag.get("value", ""))
    query = {k.lower(): v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    return {**query, **hidden}, query


def _row_open_args(row) -> list[str]:
    for node in row.select("[onclick]"):
        args = to_open_args(str(node.get("onclick", "")))
        if len(args) >= 10:
            return args
    return []


def _parse_material_row(
    row,
    url: str,
    folder_base: str,
    folder_params: dict[str, str],
    context: dict[str, str],
) -> tuple[str, dict | None, str]:
    data_id = str(row.get("id", ""))
    if not data_id.isdecimal():
        return "warn", None, "发现没有有效 dataId 的资料项，未自动处理。"
    args = _row_open_args(row)
    title = row.select_one("a.rename_title[title], a[name][title]")
    name = str(
        row.get("dataname")
        or (title.get("title") if title else "")
        or (unquote(args[0]) if args else "")
        or data_id
    )
    kind = str(row.get("type", ""))
    enc = args[9] if len(args) >= 10 else ""
    if kind == "afolder":
        warn = f"文件夹 {name} 缺少导航签名，访问可能失败。" if not enc else ""
        folder_url = update_query(
            folder_base, **folder_params, dataId=data_id, dataName=name, enc=enc, pages=1
        )
        return "folder", {"name": name, "folder_id": data_id, "folder_enc": enc, "url": folder_url}, warn
    if kind in ("url", "book", "zt_chapter", "swift_course", "periodical"):
        target = row.get("url") or (args[5] if len(args) > 5 else "")
        return ("link", {"name": name, "url": urljoin(url, str(target))}, "") if target else ("skip", None, "")
    return "file", _build_material_file(row, url, data_id, name, kind, args, context), ""


def _build_material_file(
    row, url: str, data_id: str, name: str, kind: str, args: list[str], context: dict[str, str]
) -> dict:
    object_id = str(row.get("objectid") or (args[4] if len(args) >= 5 else ""))
    downloadable = str(row.get("isdown", "0")) == "1"
    download_link = row.select_one('a[href*="/coursedata/downloadData?"]')
    download_url = urljoin(url, str(download_link["href"])) if download_link else ""
    course_id = context.get("courseid", "")
    class_id = context.get("clazzid") or context.get("classid", "")
    cpi = context.get("cpi", "")
    if not download_url and downloadable and course_id and class_id and cpi:
        download_url = update_query(
            "https://mooc1.chaoxing.com/coursedata/downloadData",
            courseId=course_id, classId=class_id, cpi=cpi, dataId=data_id, ut="s",
        )
    downloadable = downloadable and bool(download_url)
    size = row.select_one(".dataBody_size_stu")
    cells = row.find_all("td", recursive=False)
    size_text = (
        size.get_text(strip=True)
        if size
        else (cells[3].get_text(strip=True) if len(cells) > 3 else "")
    )
    return {
        "filename": name,
        "data_id": data_id,
        "object_id": object_id,
        "file_type": kind,
        "size": size_text,
        "downloadable": downloadable,
        "url": download_url if downloadable else "",
    }


def _folder_base_and_params(url: str, context: dict[str, str]) -> tuple[str, dict[str, str]]:
    new = "/mooc2-ans/" in urlsplit(url).path
    base = urlunsplit(
        (*urlsplit(url)[:2], "/mooc2-ans/coursedata/stu-datalist" if new else "/mooc-ans/coursedata", "", "")
    )
    params = {
        "courseid" if new else "courseId": context.get("courseid", ""),
        "clazzid" if new else "classId": context.get("clazzid") or context.get("classid", ""),
        "cpi": context.get("cpi", ""),
        "ut": "s",
        "type": "1",
    }
    for key in ("openc", "t", "microtopicid"):
        if context.get(key):
            params["microTopicId" if key == "microtopicid" else key] = context[key]
    return base, params


def parse_materials(html: str, url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    context, query = _extract_material_context(soup, url)
    rows = soup.select("tr[type][id], ul.dataBody_td[type][id]")
    marker = soup.select_one("#dataId")
    loading = any("正在加载" in n.get_text() for n in soup.select(".NoResult"))
    recognized = bool(rows or (marker and soup.select_one("#totalPage, #totalPages, #pages"))) and not loading
    folder_base, folder_params = _folder_base_and_params(url, context)
    buckets: dict[str, list] = {"file": [], "folder": [], "link": [], "warn": []}
    for row in rows:
        kind, payload, warn = _parse_material_row(row, url, folder_base, folder_params, context)
        if warn:
            buckets["warn"].append(warn)
        if payload is not None:
            buckets[kind].append(payload)

    page_match = re.search(r"page\.showPage\(\s*(\d+)\s*,\s*(\d+)", html)
    page = int(context.get("currentpageno") or query.get("pages") or (page_match[1] if page_match else 1))
    total_pages = int(context.get("totalpages") or context.get("totalpage") or (page_match[2] if page_match else page))
    page_url = update_query(
        folder_base,
        **folder_params,
        dataId=context.get("dataid", "0"),
        enc=context.get("enc", ""),
        dataName=context.get("dataname", ""),
        pages=page + 1,
    )
    return {
        "recognized": recognized,
        "files": buckets["file"],
        "folders": buckets["folder"],
        "links": buckets["link"],
        "folder_id": context.get("dataid", "0"),
        "page": page,
        "total_pages": max(total_pages, 1),
        "has_more": page < total_pages,
        "next_page_url": page_url if page < total_pages else "",
        "warnings": buckets["warn"],
    }
