"""Read-only parsers for Chaoxing quiz/work/exam question pages."""

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from ..font_decoder import FontDecoder

ANSWER_TYPE_NAMES = {
    "0": "单选题",
    "1": "多选题",
    "2": "填空题",
    "3": "判断题",
    "4": "简答题",
    "5": "名词解释",
    "6": "论述题",
    "7": "计算题",
    "8": "其他",
    "9": "分录题",
    "10": "资料题",
    "11": "连线题",
    "14": "完形填空",
    "15": "阅读理解",
}


def _clean_text(node: Tag | None) -> str:
    """Extract readable text while keeping paragraph breaks tidy."""
    if node is None:
        return ""
    raw = node.get_text("\n", strip=True)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw.splitlines()]
    return "\n".join(line for line in lines if line)


def _strip_brackets(text: str) -> str:
    text = text.strip()
    if text.startswith("【") and text.endswith("】"):
        return text[1:-1].strip()
    if text.startswith("(") and text.endswith(")"):
        return text[1:-1].strip()
    if text.startswith("（") and text.endswith("）"):
        return text[1:-1].strip()
    return text


def _extract_images(nodes: list[Tag], base_url: str) -> list[str]:
    images: list[str] = []
    seen: set[str] = set()
    for node in nodes:
        for img in node.select("img[src]"):
            src = str(img.get("src") or "").strip()
            if not src or src.startswith("data:"):
                continue
            url = urljoin(base_url, src)
            if url not in seen:
                seen.add(url)
                images.append(url)
    return images


def _detect_font_obfuscation(soup: BeautifulSoup) -> bool:
    for style in soup.select("style"):
        css = style.get_text()
        if "@font-face" in css and (
            "font-cxsecret" in css or "ttf;base64" in css or "woff;base64" in css
        ):
            return True
    return False


def _detect_quiz_status(url: str, soup: BeautifulSoup) -> str:
    path = urlsplit(url).path.lower()
    if "yipiyue" in path:
        return "graded"
    if "dohomework" in path:
        return "unsubmitted"
    if "selectworkquestion" in path:
        return "submitted"
    if soup.select_one(".newAnswerBx, .Py_answer, .mark_answer"):
        return "graded"
    if soup.select_one(
        'form#form1 input[type="radio"], form#form1 input[type="checkbox"], #submitTest'
    ):
        return "unsubmitted"
    return "unknown"


def _extract_answer_text(container: Tag | None) -> str:
    if container is None:
        return ""
    parts = [_clean_text(c) for c in container.select(".answerCon")]
    parts = [p for p in parts if p]
    if parts:
        return "\n".join(parts)
    text = _clean_text(container)
    text = re.sub(r"^(?:我的答案|正确答案|参考答案|答案解析)[：:]\s*", "", text).strip()
    if text:
        return text
    if container.select_one(".ri, .icon-dui, .marking_dui"):
        return "对"
    if container.select_one(".wr, .icon-cuo, .marking_cuo"):
        return "错"
    return ""


def _timu_qid(tm: Tag) -> str:
    qid = str(tm.get("data") or "").strip()
    if qid:
        return qid
    m_id = re.match(r"question(\d+)", str(tm.get("id") or ""))
    return m_id.group(1) if m_id else ""


def _extract_bracket_qtype(tm: Tag, stem: str, qtype: str) -> tuple[str, str]:
    if not qtype and stem:
        m_type = re.match(r"^(?:【([^】]+)】|（([^）]+)）|\(([^)]+)\))\s*", stem)
        if m_type:
            qtype = next(g for g in m_type.groups() if g).strip()
            stem = stem[m_type.end() :].strip()
    if not qtype:
        ans_type_inp = tm.select_one('input[name^="answertype"]')
        if ans_type_inp:
            qtype = ANSWER_TYPE_NAMES.get(str(ans_type_inp.get("value", "")), "")
    return qtype, stem


def _timu_stem_and_type(tm: Tag, title_box: Tag | None, seq: int) -> tuple[str, str, str, Tag | None]:
    idx_el = title_box.select_one("i") if title_box else None
    index = (idx_el.get_text(strip=True).rstrip(".、") if idx_el else "") or str(seq)
    content_el = title_box.select_one(".qtContent, .fontLabel, div") if title_box else None
    qtype, stem = "", ""
    if content_el is not None:
        type_el = content_el.select_one(".newZy_TItle, .colorShallow")
        if type_el is not None:
            qtype = _strip_brackets(type_el.get_text(" ", strip=True))
        clone = BeautifulSoup(str(content_el), "html.parser")
        for tag in clone.select(".newZy_TItle, .colorShallow"):
            tag.decompose()
        stem = _clean_text(clone)
    elif title_box is not None:
        stem = _clean_text(title_box)
    qtype, stem = _extract_bracket_qtype(tm, stem, qtype)
    return index, qtype, stem, content_el


def _timu_options(tm: Tag) -> tuple[list[dict], list[Tag]]:
    opt_nodes = tm.select("ul.Zy_ulTop > li") or tm.select("ul.Zy_ulBottom > li")
    options: list[dict] = []
    for li in opt_nodes:
        i_or_lbl = li.select_one("i") or li.select_one("label")
        label = i_or_lbl.get_text(" ", strip=True).strip("、.：:()（） ") if i_or_lbl else ""
        a_el = li.select_one("a")
        if a_el is not None:
            text = _clean_text(a_el)
        else:
            clone_li = BeautifulSoup(str(li), "html.parser")
            for sub in clone_li.select("i, input"):
                sub.decompose()
            text = _clean_text(clone_li)
            if label and text.startswith(label):
                text = text[len(label) :].lstrip("、.：: \t")
        if label or text:
            options.append({"label": label, "text": text})
    return options, opt_nodes


def _result_from_marks(box: Tag, selectors: tuple[tuple[str, str], ...]) -> str:
    for sel, val in selectors:
        if box.select_one(sel):
            return val
    return ""


def _timu_grading(tm: Tag) -> dict[str, str]:
    ans_box = tm.select_one(".newAnswerBx")
    if ans_box is not None:
        score_el = ans_box.select_one(".scoreNum")
        ana_el = ans_box.select_one(".analysis, .answerAnalysis, .Py_tk")
        return {
            "my_answer": _extract_answer_text(ans_box.select_one(".myAnswer")),
            "correct_answer": _extract_answer_text(ans_box.select_one(".correctAnswer")),
            "result": _result_from_marks(
                ans_box,
                ((".marking_dui", "correct"), (".marking_cuo", "wrong"), (".marking_bandui", "partial")),
            ),
            "score": score_el.get_text(strip=True) if score_el else "",
            "analysis": _extract_answer_text(ana_el) if ana_el else "",
        }
    py_box = tm.select_one(".Py_answer")
    if py_box is None:
        return {"my_answer": "", "correct_answer": "", "result": "", "score": "", "analysis": ""}
    py_text = _clean_text(py_box)
    m_my = re.search(
        r"我的答案[：:]\s*(.*?)(?=\s*(?:正确答案[：:]|参考答案[：:]|答案解析[：:]|得分[：:])|\Z)",
        py_text, re.S,
    )
    m_cor = re.search(
        r"(?:正确|参考)答案[：:]\s*(.*?)(?=\s*(?:我的答案[：:]|答案解析[：:]|得分[：:])|\Z)",
        py_text, re.S,
    )
    ana_el = py_box.select_one(".Py_tk, .analysis")
    return {
        "my_answer": m_my.group(1).strip() if m_my else "",
        "correct_answer": m_cor.group(1).strip() if m_cor else "",
        "result": _result_from_marks(
            py_box,
            ((".dui, .marking_dui", "correct"), (".cuo, .marking_cuo", "wrong"), (".bandui, .marking_bandui", "partial")),
        ),
        "score": "",
        "analysis": _extract_answer_text(ana_el) if ana_el else "",
    }


def _parse_timu_question(tm: Tag, seq: int, base_url: str) -> dict:
    """Parse a `.TiMu` question block (graded or unsubmitted)."""
    title_box = tm.select_one(".Zy_TItle")
    index, qtype, stem, content_el = _timu_stem_and_type(tm, title_box, seq)
    options, opt_nodes = _timu_options(tm)
    img_scopes = [n for n in (content_el, *opt_nodes) if n is not None]
    return {
        "index": index,
        "question_id": _timu_qid(tm),
        "type": qtype,
        "stem": stem,
        "options": options,
        "images": _extract_images(img_scopes, base_url),
        **_timu_grading(tm),
    }


def _mooc2_qid(node: Tag) -> str:
    qid = str(node.get("data") or node.get("data-id") or "").strip()
    if qid:
        return qid
    m_id = re.search(r"(\d+)$", str(node.get("id") or ""))
    return m_id.group(1) if m_id else ""


def _mooc2_header(node: Tag, seq: int) -> tuple[str, str, str, Tag | None]:
    header = node.select_one("h3.mark_name, .mark_name")
    if header is None:
        return str(seq), "", "", None
    raw_head = _clean_text(header)
    m_idx = re.match(r"^(\d+)[.、\s]+", raw_head)
    index = m_idx.group(1) if m_idx else str(seq)
    type_el = header.select_one(".colorShallow")
    qtype = ""
    if type_el is not None:
        raw_type = type_el.get_text(" ", strip=True)
        m_qt = re.search(r"([^(（,，\s]+题)", raw_type)
        qtype = m_qt.group(1) if m_qt else _strip_brackets(raw_type)
    stem_node = node.select_one(".mark_item")
    if stem_node is not None and header.select_one(".mark_item") is None and len(raw_head) < 30:
        return index, qtype, _clean_text(stem_node), header
    clone = BeautifulSoup(str(header), "html.parser")
    for tag in clone.select(".colorShallow"):
        tag.decompose()
    stem = re.sub(r"^\d+[.、\s]+", "", _clean_text(clone)).strip()
    return index, qtype, stem, header


def _mooc2_options(node: Tag) -> tuple[list[dict], list[Tag]]:
    opt_nodes = node.select("ul.mark_letter > li, ul.qtDetail > li")
    options: list[dict] = []
    for li in opt_nodes:
        txt = _clean_text(li)
        m_opt = re.match(r"^([A-Za-z])[.、:：\s]+(.*)$", txt, re.S)
        if m_opt:
            options.append({"label": m_opt.group(1), "text": m_opt.group(2).strip()})
        elif txt:
            options.append({"label": "", "text": txt})
    if options:
        return options, opt_nodes
    bg_nodes = node.select(".stem_answer .answerBg, .answerBg")
    for bg in bg_nodes:
        num_el = bg.select_one('span[class*="num_option"]')
        label = num_el.get_text(" ", strip=True) if num_el else ""
        text_el = bg.select_one(".answer_p")
        text = _clean_text(text_el) if text_el is not None else _clean_text(bg)
        if text_el is None and label and text.startswith(label):
            text = text[len(label) :].lstrip("、.：: \t")
        if label or text:
            options.append({"label": label, "text": text})
    return options, bg_nodes


def _span_answer_val(span: Tag, prefix_re: str) -> str:
    target = span
    if span.select_one(".mark_score, .totalScore"):
        clone = BeautifulSoup(str(span), "html.parser")
        for nested in clone.select(".mark_score, .totalScore"):
            nested.decompose()
        target = clone
    val = re.sub(prefix_re, "", _clean_text(target)).strip()
    if val:
        return val
    if span.select_one(".ri, .icon-dui, .marking_dui"):
        return "对"
    if span.select_one(".wr, .icon-cuo, .marking_cuo"):
        return "错"
    return ""


def _parse_float(raw: str) -> float | None:
    m = re.search(r"[0-9]+(?:\.[0-9]+)?", raw or "")
    return float(m.group(0)) if m else None


def _mooc2_max_score(node: Tag) -> float | None:
    header = node.select_one("h3.mark_name .colorShallow, .mark_name .colorShallow")
    if header is None:
        return None
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*分", header.get_text(" ", strip=True))
    return float(m.group(1)) if m else None


def _mooc2_result_from_score(score_text: str, max_score: float | None) -> str:
    val = _parse_float(score_text)
    if val is None or max_score is None or max_score <= 0:
        return ""
    if val <= 0:
        return "wrong"
    if val < max_score:
        return "partial"
    return "correct"


def _mooc2_extract_score(ans_box: Tag) -> str:
    score_el = ans_box.select_one(".mark_score .totalScore i, .mark_score em, .scoreNum")
    if score_el:
        return score_el.get_text(strip=True)
    total_el = ans_box.select_one(".mark_score .totalScore")
    if total_el:
        m = re.search(r"[0-9]+(?:\.[0-9]+)?", total_el.get_text(" ", strip=True))
        return m.group(0) if m else ""
    return ""


def _mooc2_grading(node: Tag) -> dict[str, str]:
    ans_box = node.select_one(".mark_answer, .py_answer")
    if ans_box is None:
        return {"my_answer": "", "correct_answer": "", "result": "", "score": "", "analysis": ""}
    my_answer, correct_answer = "", ""
    for span in ans_box.select(".mark_key > span, .colorDeep, .colorGreen"):
        t = _clean_text(span)
        if t.startswith("我的答案"):
            my_answer = _span_answer_val(span, r"^我的答案[：:]\s*")
        elif t.startswith(("正确答案", "参考答案")):
            correct_answer = _span_answer_val(span, r"^(?:正确|参考)答案[：:]\s*")
    score = _mooc2_extract_score(ans_box)
    result = _mooc2_result_from_score(score, _mooc2_max_score(node)) or _result_from_marks(
        ans_box,
        ((".marking_dui", "correct"), (".marking_cuo", "wrong"), (".marking_bandui", "partial")),
    )
    ana_el = ans_box.select_one(".analysis, .mark_analysis, .jiexi")
    return {
        "my_answer": my_answer,
        "correct_answer": correct_answer,
        "result": result,
        "score": score,
        "analysis": _extract_answer_text(ana_el) if ana_el else "",
    }


def _parse_mooc2_question(node: Tag, seq: int, base_url: str) -> dict:
    """Parse a newer mooc2 `.questionLi` block."""
    index, qtype, stem, header = _mooc2_header(node, seq)
    options, opt_nodes = _mooc2_options(node)
    img_scopes = [n for n in (header, node.select_one(".mark_item"), *opt_nodes) if n is not None]
    return {
        "index": index,
        "question_id": _mooc2_qid(node),
        "type": qtype,
        "stem": stem,
        "options": options,
        "images": _extract_images(img_scopes, base_url),
        **_mooc2_grading(node),
    }


def _mobile_stem(node: Tag, seq: int) -> tuple[str, str, str, Tag | None]:
    stem_div = node.select_one(".stemDiv")
    if stem_div is None:
        return str(seq), "", "", None
    qt_content = stem_div.select_one(".qtContent")
    m_idx = re.match(r"^(\d+)[.、\s]+", _clean_text(stem_div))
    index = m_idx.group(1) if m_idx else str(seq)
    type_el = stem_div.select_one(".stemGray")
    qtype = ""
    if type_el is not None:
        raw_type = type_el.get_text(" ", strip=True)
        m_qt = re.search(r"([^(（,，\s]+题)", raw_type)
        qtype = m_qt.group(1) if m_qt else _strip_brackets(raw_type)
    if qt_content is not None:
        return index, qtype, _clean_text(qt_content), qt_content
    clone = BeautifulSoup(str(stem_div), "html.parser")
    for tag in clone.select(".stemGray"):
        tag.decompose()
    stem = re.sub(r"^\d+[.、\s]+", "", _clean_text(clone)).strip()
    return index, qtype, stem, stem_div


def _mobile_options(node: Tag) -> tuple[list[dict], list[str], list[Tag]]:
    opt_nodes = node.select(".optionDiv .optionCon")
    options: list[dict] = []
    right_labels: list[str] = []
    for con in opt_nodes:
        txt = _clean_text(con.select_one(".qtDetail") or con)
        m_opt = re.match(r"^([A-Za-z])[.、:：\s]+(.*)$", txt, re.S)
        lbl, body = (m_opt.group(1), m_opt.group(2).strip()) if m_opt else ("", txt)
        if lbl or body:
            options.append({"label": lbl, "text": body})
        if con.select_one('.wrIcon img[src*="right_v1"], .rightIcon'):
            right_labels.append(lbl or body)
    return options, right_labels, opt_nodes


def _parse_mobile_question(node: Tag, seq: int, base_url: str) -> dict:
    """Parse a mobile `selectWorkQuestionYiPiYue` `.singleQuesId` block."""
    index, qtype, stem, scope_node = _mobile_stem(node, seq)
    options, right_labels, opt_nodes = _mobile_options(node)
    stu_el = node.select_one(".stuAnswerContent")
    cor_el = node.select_one(".correctAnswer, .rightAnswer")
    score_el = node.select_one(".answerPtit .font40, .font40")
    ana_el = node.select_one(".answerAnalysis, .analysis")
    my_answer = _clean_text(stu_el) if stu_el is not None else ""
    correct_answer = (
        _extract_answer_text(cor_el) if cor_el is not None else "".join(right_labels)
    )
    result = ""
    if (
        node.select_one('.answerPtit .greenColor, .wrIcon img[src*="right_v1"]')
        and my_answer
        and my_answer == correct_answer
    ):
        result = "correct"
    if node.select_one(".redColor"):
        result = "wrong"
    img_scopes = [n for n in (scope_node, *opt_nodes) if n is not None]
    return {
        "index": index,
        "question_id": str(node.get("data") or node.get("questionid") or "").strip(),
        "type": qtype,
        "stem": stem,
        "options": options,
        "images": _extract_images(img_scopes, base_url),
        "my_answer": my_answer,
        "correct_answer": correct_answer,
        "result": result,
        "score": score_el.get_text(strip=True) if score_el else "",
        "analysis": _extract_answer_text(ana_el) if ana_el else "",
    }


def _decode_quiz_fonts(soup: BeautifulSoup, font_decoder: FontDecoder | None, warnings: list[str]) -> tuple[bool, bool, int]:
    if font_decoder is not None:
        info = font_decoder.decode_soup(soup)
        obf, dec, unmapped = info["font_obfuscated"], info["font_decoded"], info["unmapped_chars"]
    else:
        obf = _detect_font_obfuscation(soup)
        dec, unmapped = False, (-1 if obf else 0)
    if obf and not dec:
        warnings.append(
            "该测验页面包含 @font-face 字体映射（font-cxsecret），部分文字未能离线解码；"
            "可通过 CHAOXING_FONT_TABLE / CHAOXING_FONT_FILE 或运行 chaoxing-fc font build-table 配置解码表。"
        )
    return obf, dec, unmapped


def _extract_quiz_questions(soup: BeautifulSoup, url: str) -> list[dict]:
    qlis = soup.select(".questionLi")
    if qlis:
        return [_parse_mooc2_question(node, seq, url) for seq, node in enumerate(qlis, 1)]
    mobile_blocks = [n for n in soup.select(".singleQuesId") if n.select_one(".stemDiv")]
    if mobile_blocks:
        return [_parse_mobile_question(node, seq, url) for seq, node in enumerate(mobile_blocks, 1)]
    timus = [t for t in soup.select(".TiMu") if "fanyaMarking" not in (t.get("class") or [])]
    return [_parse_timu_question(tm, seq, url) for seq, tm in enumerate(timus, 1)]


def parse_quiz_page(
    html: str, url: str, font_decoder: FontDecoder | None = None
) -> dict:
    """Parse questions, options, and grading details from a Chaoxing quiz/work/exam HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    warnings: list[str] = []
    err_node = soup.select_one(".main_right .font_top")
    if err_node is not None and not soup.select(".TiMu, .questionLi"):
        return {
            "recognized": False,
            "error": err_node.get_text(" ", strip=True),
            "title": "",
            "status": "error",
            "full_score": "",
            "font_obfuscated": False,
            "font_decoded": False,
            "font_unmapped_chars": 0,
            "questions": [],
            "warnings": warnings,
        }

    font_obfuscated, font_decoded, font_unmapped_chars = _decode_quiz_fonts(soup, font_decoder, warnings)
    title_el = soup.select_one(".ceyan_name h3, .mark_title, h2.mark_title")
    title = (
        title_el.get_text(" ", strip=True)
        if title_el
        else (soup.title.get_text(strip=True) if soup.title else "")
    )
    header_box = soup.select_one(".ceyan_name, .infoHead")
    m_score = re.search(r"满分[：:]\s*([0-9.]+)", header_box.get_text(" ", strip=True)) if header_box else None
    questions = _extract_quiz_questions(soup, url)
    recognized = bool(
        questions
        or soup.select_one(".ceyan_name, .mark_table, #submitTest, form#form1, .singleQuesId")
    )
    return {
        "recognized": recognized,
        "error": "",
        "title": title,
        "status": _detect_quiz_status(url, soup),
        "full_score": m_score.group(1) if m_score else "",
        "font_obfuscated": font_obfuscated,
        "font_decoded": font_decoded,
        "font_unmapped_chars": font_unmapped_chars,
        "questions": questions,
        "warnings": warnings,
    }
