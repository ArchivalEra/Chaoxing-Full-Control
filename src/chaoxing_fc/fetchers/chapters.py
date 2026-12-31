"""Chapter directory, card content, embedded files, and quiz fetchers."""

from __future__ import annotations

import httpx

from ..errors import INVALID_INPUT, PARSE_FAILED, ChaoxingAuthError, ChaoxingError
from ..exporter import export_quizzes_to_file, filter_wrong_quizzes
from ..font_decoder import FontDecoder
from ..parsers.chapters import (
    parse_card_count,
    parse_chapter_cards,
    parse_chapters,
    parse_course_menu,
)
from ..parsers.materials import update_query
from ..parsers.parsing import object_url
from ..parsers.quizzes import parse_quiz_page
from ..session import ChaoxingSession
from .courses import http_err_msg, resolve_course, try_get_page


async def _list_chapters_for_course(session: ChaoxingSession, course: dict) -> dict:
    mooc2_url = update_query(
        "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse",
        courseid=course["course_id"], clazzid=course["clazz_id"], cpi=course["cpi"], ut="s",
    )
    parsed = None
    page = await try_get_page(session, mooc2_url)
    if page is not None:
        cand_menu = parse_course_menu(*page)
        cache_key = (course["course_id"], course["clazz_id"])
        if cache_key not in session.course_menu_cache and (cand_menu["work_enc"] or cand_menu["exam_enc"]):
            session.course_menu_cache[cache_key] = cand_menu
        cand = parse_chapters(*page)
        if cand["recognized"]:
            parsed = cand
    if parsed is None:
        text, final_url = await session.get_page(course["url"])
        parsed = parse_chapters(text, final_url)
        if not parsed["recognized"]:
            raise ChaoxingError(
                "未识别课程章节目录（可能无权限或平台结构变化），不能视为空课程。",
                code=PARSE_FAILED,
            )
    return {
        "course_id": course["course_id"],
        "clazz_id": course["clazz_id"],
        "course_name": course["name"],
        "items": parsed["chapters"],
        "warnings": parsed["warnings"],
    }


async def list_course_chapters(
    session: ChaoxingSession, course_ref: str, class_id: str = ""
) -> dict:
    course = await resolve_course(session, course_ref, class_id)
    return await _list_chapters_for_course(session, course)


async def _probe_card_count(
    session: ChaoxingSession, course: dict, chapter_id: str, max_cards: int, throttle: bool, warnings: list[str]
) -> tuple[int | None, bool]:
    ajax_url = update_query(
        "https://mooc1.chaoxing.com/mycourse/studentstudyAjax",
        courseId=course["course_id"], clazzid=course["clazz_id"],
        chapterId=chapter_id, cpi=course["cpi"], verificationcode="", mooc2="1",
    )
    if throttle:
        await session.throttle()
    try:
        ajax_text, _ = await session.get_page(ajax_url)
        card_count = parse_card_count(ajax_text)
    except ChaoxingAuthError:
        raise
    except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
        warnings.append(f"章节 {chapter_id} 卡片数接口不可用，已进入卡片探测模式（最多 {max_cards} 张）：{e}")
        return None, True
    if card_count is None:
        warnings.append(f"章节 {chapter_id} 未返回明确卡片数，已进入卡片探测模式（最多 {max_cards} 张）。")
        return None, True
    if card_count > max_cards:
        warnings.append(f"章节 {chapter_id} 共有 {card_count} 张卡片，仅检查前 {max_cards} 张。")
    return card_count, False


async def _fetch_chapter_cards(
    session: ChaoxingSession, course: dict, chapter_id: str, max_cards: int = 20, throttle: bool = False
) -> dict:
    warnings: list[str] = []
    errors: list[dict] = []
    card_count, probing = await _probe_card_count(session, course, chapter_id, max_cards, throttle, warnings)
    if not probing and card_count == 0:
        return {"cards_checked": 0, "cards": [], "errors": errors, "warnings": warnings}
    limit = max_cards if probing else min(card_count or 0, max_cards)
    cards: list[dict] = []
    cards_checked = 0
    for num in range(limit):
        if throttle or num > 0:
            await session.throttle()
        cards_url = update_query(
            "https://mooc1.chaoxing.com/knowledge/cards",
            clazzid=course["clazz_id"], courseid=course["course_id"],
            knowledgeid=chapter_id, num=num, ut="s", cpi=course["cpi"], mooc2="1",
        )
        try:
            ctext, cfinal_url = await session.get_page(cards_url)
        except ChaoxingAuthError:
            raise
        except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
            errors.append({"chapter_id": chapter_id, "card_index": num, "error": http_err_msg(e)})
            if probing:
                break
            cards_checked += 1
            continue
        card_data = parse_chapter_cards(ctext, cfinal_url)
        if probing and num > 0 and not card_data["has_marg"] and not card_data["text_content"]:
            break
        cards_checked += 1
        cards.append({"card_index": num, **card_data})
    return {"cards_checked": cards_checked, "cards": cards, "errors": errors, "warnings": warnings}


def _register_card_attachments(
    session: ChaoxingSession,
    card: dict,
    course_name: str,
    folder_path: str,
    seen_oids: set[str],
    warnings: list[str],
) -> list[dict]:
    items: list[dict] = []
    num = card["card_index"]
    for att in card["attachments"]:
        oid = att["object_id"]
        if oid in seen_oids:
            continue
        seen_oids.add(oid)
        filename = att["name"] or oid
        try:
            reg = session.register(
                {
                    "url": object_url(oid),
                    "object_id": oid,
                    "filename": filename,
                    "course_name": course_name,
                    "folder_path": folder_path,
                }
            )
            items.append(
                {
                    "card_index": num, "type": att["type"], "filename": filename, "object_id": oid,
                    "size": att.get("size", ""), "file_type": att.get("file_type", ""),
                    "downloadable": True, "resource_id": reg["resource_id"], "folder_path": folder_path,
                }
            )
        except ChaoxingError as e:
            warnings.append(str(e))
            items.append(
                {
                    "card_index": num, "type": att["type"], "filename": filename, "object_id": oid,
                    "size": att.get("size", ""), "file_type": att.get("file_type", ""),
                    "downloadable": False, "folder_path": folder_path,
                }
            )
    return items


async def get_chapter_content(
    session: ChaoxingSession, course_ref: str, chapter_id: str, class_id: str = ""
) -> dict:
    if not chapter_id.isdecimal():
        raise ChaoxingError("chapter_id 必须为章节列表返回的数字 ID。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    cards_res = await _fetch_chapter_cards(session, course, chapter_id)
    warnings = list(cards_res["warnings"])
    seen_oids: set[str] = set()
    attachments, text_sections, quiz_summaries = [], [], []
    seen_works: set[tuple[str, str]] = set()
    folder_path = f"chapter_{chapter_id}"
    for card in cards_res["cards"]:
        attachments.extend(_register_card_attachments(session, card, course["name"], folder_path, seen_oids, warnings))
        card_images = []
        for img_url in card["images"]:
            try:
                reg = session.register({"url": img_url, "filename": "", "course_name": course["name"], "folder_path": folder_path})
                card_images.append({"url": img_url, "resource_id": reg["resource_id"]})
            except ChaoxingError:
                card_images.append({"url": img_url})
        if card["text_content"] or card_images:
            text_sections.append({"card_index": card["card_index"], "text": card["text_content"], "images": card_images})
        for work in card["works"]:
            wkey = (work["work_id"], work["job_id"])
            if wkey not in seen_works:
                seen_works.add(wkey)
                quiz_summaries.append({"work_id": work["work_id"], "job_id": work["job_id"], "title": work["title"], "card_index": card["card_index"]})
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "chapter_id": chapter_id, "cards_checked": cards_res["cards_checked"],
        "attachments": attachments, "text_sections": text_sections, "quizzes": quiz_summaries,
        "complete": not cards_res["errors"], "errors": cards_res["errors"], "warnings": warnings,
    }


def _validate_chapter_ids(chapter_ids: list[str] | None) -> list[str] | None:
    if chapter_ids is None:
        return None
    wanted = list(dict.fromkeys(str(cid).strip() for cid in chapter_ids))
    if not wanted or not all(cid.isdecimal() for cid in wanted):
        raise ChaoxingError("chapter_ids 必须是非空的数字章节 ID 列表。", code=INVALID_INPUT)
    return wanted


def _chapter_label(ch: dict) -> str:
    return " ".join((ch["unit_number"], ch["unit_title"], ch["number"], ch["title"]))


def _quiz_matches_keyword(ch: dict, q: dict, kw: str) -> bool:
    if not kw:
        return True
    if kw in (_chapter_label(ch) + " " + q.get("title", "")).casefold():
        return True
    return any(kw in str(qn.get("stem", "")).casefold() for qn in q.get("questions", []))


def _select_chapters(
    all_chapters: list[dict], wanted_ids: list[str] | None, keyword: str
) -> tuple[list[dict], list[str]]:
    if wanted_ids is not None:
        by_id = {ch["chapter_id"]: ch for ch in all_chapters}
        return [by_id[c] for c in wanted_ids if c in by_id], [c for c in wanted_ids if c not in by_id]
    kw = keyword.casefold()
    matched = [ch for ch in all_chapters if not kw or kw in _chapter_label(ch).casefold()]
    return matched, []


def _collect_chapter_files(
    session: ChaoxingSession, cards: list[dict], course_name: str, ch: dict, kw: str, warnings: list[str]
) -> list[dict]:
    unit_label = " ".join(p for p in (ch["unit_number"], ch["unit_title"]) if p).strip()
    chap_label = " ".join(p for p in (ch["number"], ch["title"]) if p).strip()
    folder_path = "/".join(p for p in (unit_label, chap_label) if p)
    seen_oids: set[str] = set()
    out: list[dict] = []
    for card in cards:
        for att in card["attachments"]:
            oid = att["object_id"]
            if oid in seen_oids:
                continue
            seen_oids.add(oid)
            if kw and kw not in (folder_path + "/" + (att["name"] or oid)).casefold():
                continue
            for item in _register_card_attachments(
                session, {"card_index": card["card_index"], "attachments": [att]},
                course_name, folder_path, set(), warnings,
            ):
                out.append({"chapter_id": ch["chapter_id"], "chapter_number": ch["number"], "chapter_title": ch["title"], **item})
    return out


async def find_course_chapter_files(
    session: ChaoxingSession,
    course_ref: str,
    class_id: str = "",
    keyword: str = "",
    chapter_ids: list[str] | None = None,
    max_chapters: int = 100,
) -> dict:
    if not 1 <= max_chapters <= 300:
        raise ChaoxingError("max_chapters 必须在 1～300 之间。", code=INVALID_INPUT)
    wanted_ids = _validate_chapter_ids(chapter_ids)
    course = await resolve_course(session, course_ref, class_id)
    catalog = await _list_chapters_for_course(session, course)
    all_chapters = catalog["items"]
    matched_list, missing = _select_chapters(all_chapters, wanted_ids, "")
    target = matched_list[:max_chapters]
    warnings = list(catalog["warnings"])
    if missing:
        warnings.append(f"以下 chapter_id 未在课程章节目录中找到：{', '.join(missing)}")
    files, errors, chapters_scanned, stopped_early = [], [], 0, False
    kw = keyword.casefold()
    for idx, ch in enumerate(target):
        chapters_scanned += 1
        try:
            cards_res = await _fetch_chapter_cards(session, course, ch["chapter_id"], throttle=(idx > 0 or len(target) > 1))
        except ChaoxingAuthError as e:
            stopped_early = True
            errors.append({"chapter_id": ch["chapter_id"], "chapter_title": ch["title"], "error": f"{e} 已停止扫描剩余章节。"})
            break
        files.extend(_collect_chapter_files(session, cards_res["cards"], course["name"], ch, kw, warnings))
        errors.extend(cards_res["errors"])
        warnings.extend(cards_res["warnings"])
    limit_hit = len(matched_list) > max_chapters
    if limit_hit:
        warnings.append(f"达到章节扫描上限（{max_chapters}），剩余章节未扫描。")
    return {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "keyword": keyword, "chapters_scanned": chapters_scanned, "items": files,
        "complete": not (errors or limit_hit or stopped_early),
        "errors": errors, "warnings": warnings,
    }


async def _fetch_chapter_quizzes(
    session: ChaoxingSession,
    font_decoder: FontDecoder,
    course: dict,
    chapter_id: str,
    max_cards: int = 20,
    throttle: bool = False,
) -> dict:
    cards_res = await _fetch_chapter_cards(session, course, chapter_id, max_cards=max_cards, throttle=throttle)
    warnings, errors = list(cards_res["warnings"]), list(cards_res["errors"])
    seen_works: set[tuple[str, str]] = set()
    quizzes: list[dict] = []
    for card in cards_res["cards"]:
        for work in card["works"]:
            wkey = (work["work_id"], work["job_id"])
            if wkey in seen_works:
                continue
            seen_works.add(wkey)
            if throttle:
                await session.throttle()
            try:
                wtext, wfinal_url = await session.get_page(work["url"])
            except ChaoxingAuthError:
                raise
            except (ChaoxingError, httpx.RequestError, httpx.HTTPStatusError) as e:
                errors.append({"chapter_id": chapter_id, "card_index": card["card_index"], "work_id": work["work_id"], "title": work["title"], "error": http_err_msg(e)})
                continue
            parsed_quiz = parse_quiz_page(wtext, wfinal_url, font_decoder=font_decoder)
            if not parsed_quiz["recognized"]:
                errors.append({"chapter_id": chapter_id, "card_index": card["card_index"], "work_id": work["work_id"], "title": work["title"], "error": parsed_quiz["error"] or "未识别测验页面结构。"})
                continue
            quizzes.append(
                {
                    "work_id": work["work_id"], "job_id": work["job_id"],
                    "title": work["title"] or parsed_quiz["title"], "card_index": card["card_index"],
                    "status": parsed_quiz["status"], "full_score": parsed_quiz["full_score"],
                    "font_obfuscated": parsed_quiz["font_obfuscated"], "font_decoded": parsed_quiz["font_decoded"],
                    "font_unmapped_chars": parsed_quiz["font_unmapped_chars"],
                    "question_count": len(parsed_quiz["questions"]), "questions": parsed_quiz["questions"],
                    "warnings": parsed_quiz["warnings"],
                }
            )
            warnings.extend(parsed_quiz["warnings"])
    return {"cards_checked": cards_res["cards_checked"], "quizzes": quizzes, "errors": errors, "warnings": warnings}


async def get_chapter_quizzes(
    session: ChaoxingSession,
    font_decoder: FontDecoder,
    course_ref: str,
    chapter_id: str,
    class_id: str = "",
    only_wrong: bool = False,
    export_format: str = "inline",
) -> dict:
    if not chapter_id.isdecimal():
        raise ChaoxingError("chapter_id 必须为章节列表返回的数字 ID。", code=INVALID_INPUT)
    course = await resolve_course(session, course_ref, class_id)
    fetched = await _fetch_chapter_quizzes(session, font_decoder, course, chapter_id)
    quizzes = filter_wrong_quizzes(fetched["quizzes"]) if only_wrong else fetched["quizzes"]
    base_meta = {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "chapter_id": chapter_id, "only_wrong": only_wrong,
        "complete": not fetched["errors"], "errors": fetched["errors"], "warnings": fetched["warnings"],
    }
    if export_format in ("markdown", "json"):
        info = export_quizzes_to_file(
            session.settings.download_dir, course["name"], f"chapter_{chapter_id}_quizzes",
            quizzes, {"title": f"章节 {chapter_id} 测验", **base_meta}, export_format,
        )
        return {**base_meta, **info, "quiz_count": len(quizzes)}
    return {**base_meta, "items": quizzes}


def _finalize_course_quizzes(
    session: ChaoxingSession,
    course: dict,
    quizzes: list[dict],
    base_meta: dict,
    only_wrong: bool,
    export_format: str,
    offset: int,
    limit: int | None,
) -> dict:
    if only_wrong:
        quizzes = filter_wrong_quizzes(quizzes)
    if export_format in ("markdown", "json"):
        info = export_quizzes_to_file(
            session.settings.download_dir, course["name"], f"quizzes_{course['course_id']}",
            quizzes, {"title": "章节测验题库", **base_meta}, export_format,
        )
        return {**base_meta, **info, "quiz_count": len(quizzes)}
    sliced = quizzes[offset : offset + limit] if limit is not None else quizzes[offset:]
    return {**base_meta, "total": len(quizzes), "offset": offset, "items": sliced}


async def get_course_quizzes(
    session: ChaoxingSession,
    font_decoder: FontDecoder,
    course_ref: str,
    class_id: str = "",
    keyword: str = "",
    chapter_ids: list[str] | None = None,
    max_chapters: int = 100,
    only_wrong: bool = False,
    export_format: str = "inline",
    offset: int = 0,
    limit: int | None = None,
) -> dict:
    if not 1 <= max_chapters <= 300 or export_format not in ("inline", "markdown", "json") or offset < 0 or (limit is not None and limit < 1):
        raise ChaoxingError("get_course_quizzes 参数范围或格式无效。", code=INVALID_INPUT)
    wanted_ids = _validate_chapter_ids(chapter_ids)
    course = await resolve_course(session, course_ref, class_id)
    catalog = await _list_chapters_for_course(session, course)
    matched, missing = _select_chapters(catalog["items"], wanted_ids, keyword)
    target = matched[:max_chapters]
    warnings = list(catalog["warnings"])
    if missing:
        warnings.append(f"以下 chapter_id 未在课程章节目录中找到：{', '.join(missing)}")
    quizzes, errors, chapters_scanned, stopped_early = [], [], 0, False
    quiz_kw = keyword.casefold() if wanted_ids is not None else ""
    for idx, ch in enumerate(target):
        chapters_scanned += 1
        try:
            fetched = await _fetch_chapter_quizzes(session, font_decoder, course, ch["chapter_id"], throttle=(idx > 0 or len(target) > 1))
        except ChaoxingAuthError as e:
            stopped_early = True
            errors.append({"chapter_id": ch["chapter_id"], "chapter_title": ch["title"], "error": f"{e} 已停止扫描剩余章节。"})
            break
        quizzes.extend(
            {"chapter_id": ch["chapter_id"], "chapter_number": ch["number"], "chapter_title": ch["title"], **q}
            for q in fetched["quizzes"]
            if _quiz_matches_keyword(ch, q, quiz_kw)
        )
        errors.extend(fetched["errors"])
        warnings.extend(fetched["warnings"])
    limit_hit = len(matched) > max_chapters
    if limit_hit:
        warnings.append(f"达到章节扫描上限（{max_chapters}），剩余章节未扫描。")
    base_meta = {
        "course_id": course["course_id"], "clazz_id": course["clazz_id"], "course_name": course["name"],
        "keyword": keyword, "only_wrong": only_wrong, "chapters_scanned": chapters_scanned,
        "complete": not (errors or limit_hit or stopped_early), "errors": errors, "warnings": warnings,
    }
    return _finalize_course_quizzes(session, course, quizzes, base_meta, only_wrong, export_format, offset, limit)
