import io
import json
from pathlib import Path

import httpx
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

from chaoxing_mcp import cli as cli_mod
from chaoxing_mcp.browser_transport import _encode_response_headers
from chaoxing_mcp.font_decoder import FontDecoder, _extract_contour_bboxes
from chaoxing_mcp.parsers.chapters import parse_chapters
from chaoxing_mcp.parsers.course_extras import (
    parse_course_stats,
    parse_topic_replies,
    parse_topics_json,
    parse_wrong_questions_html,
)


class _DummyResp:
    def __init__(self, items: list[tuple[str, str]]) -> None:
        self.headers = self
        self._items = items

    def multi_items(self) -> list[tuple[str, str]]:
        return self._items


def test_encode_response_headers_handles_utf8_filename():
    resp = _DummyResp(
        [
            ("Content-Type", "application/octet-stream"),
            ("Content-Length", "123"),
            ("Content-Disposition", 'attachment; filename="第1章讲义.pdf"'),
        ]
    )
    encoded = _encode_response_headers(resp)
    names = [k for k, _ in encoded]
    assert b"Content-Length" not in names
    disp = dict(encoded)[b"Content-Disposition"].decode("utf-8")
    assert "第1章讲义.pdf" in disp


def test_parse_chapters_accepts_empty_fanya_chapter_container():
    html = '<html><body><div class="fanyaChapter" id="fanyaChapter"><div class="chapter_head"></div></div></body></html>'
    parsed = parse_chapters(html, "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse")
    assert parsed["recognized"] is True
    assert parsed["chapters"] == []


def _make_rect_font_bytes(codepoints: dict[int, list[tuple[int, int, int, int]]]) -> bytes:
    names = [".notdef"] + [f"g{cp:x}" for cp in codepoints]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap(dict(zip(codepoints, names[1:], strict=True)))
    glyphs = {".notdef": TTGlyphPen(None).glyph()}
    for cp, rects in codepoints.items():
        pen = TTGlyphPen(None)
        for x0, y0, x1, y1 in rects:
            pen.moveTo((x0, y0))
            pen.lineTo((x1, y0))
            pen.lineTo((x1, y1))
            pen.lineTo((x0, y1))
            pen.closePath()
        glyphs[f"g{cp:x}"] = pen.glyph()
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics(dict.fromkeys(names, (1000, 0)))
    fb.setupHorizontalHeader(ascent=850, descent=-150)
    fb.setupNameTable({"familyName": "TestFont", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    buf = io.BytesIO()
    fb.font.save(buf)
    return buf.getvalue()


def test_font_decoder_chamfer_rescues_contour_sort_flip(tmp_path: Path):
    ref_rects = [(552, -69, 961, 372), (552, 402, 952, 837)]
    obf_rects = [(551, 401, 949, 833), (552, -66, 958, 371)]
    ref_bytes = _make_rect_font_bytes({ord("能"): ref_rects})
    obf_bytes = _make_rect_font_bytes({0x5AE3: obf_rects})

    from fontTools.ttLib import TTFont

    with TTFont(io.BytesIO(ref_bytes)) as rf:
        ref_boxes = _extract_contour_bboxes(rf.getGlyphSet(), "g80fd", 1.0)
    tbl = {"version": 2, "raw_md5": {}, "contour_sha256": {}, "contour_bboxes": {"2": [["能", ref_boxes]]}}
    tbl_path = tmp_path / "font_table.json"
    tbl_path.write_text(json.dumps(tbl, ensure_ascii=False), encoding="utf-8")

    decoder = FontDecoder(table_path=tbl_path)
    cmap, obf_set = decoder.build_char_map(obf_bytes)
    assert cmap == {chr(0x5AE3): "能"}
    assert chr(0x5AE3) in obf_set


@pytest.mark.anyio
async def test_chapters_do_not_clobber_work_enc_and_skip_bare_menu_links(make_client):
    work_urls: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return httpx.Response(
                200,
                json={"channelList": [{"content": {"id": 20, "cpi": 30, "state": 0, "roletype": 3, "course": {"data": [{"id": 10, "name": "电机学"}]}}}]},
            )
        if "stucoursemiddle" in r.url.path:
            return httpx.Response(200, text='<input type="hidden" name="workEnc" value="wenc999"><input type="hidden" name="enc" value="old999">')
        if "studentcourse" in r.url.path:
            return httpx.Response(
                200,
                text='<a data-url="/mooc2/work/list"></a><div class="fanyaChapter" id="fanyaChapter"></div>',
            )
        if "/work/list" in r.url.path:
            work_urls.append(str(r.url))
            return httpx.Response(200, text='<div class="bottomList"><ul></ul></div>')
        return httpx.Response(404)

    client = make_client(handler)
    await client.list_course_assignments("10", "20")
    chaps = await client.list_course_chapters("10", "20")
    assert chaps["chapter_count"] == 0
    await client.list_course_assignments("10", "20")
    assert all("enc=wenc999" in u for u in work_urls)


def test_parsers_course_extras_normalize_outputs():
    stats = parse_course_stats(
        {
            "job": {"data": {"job": 3, "publishJobNum": 5, "jobPer": 60}},
            "work": {"data": {"finishCount": 2, "receivedNum": 4, "finishPer": 50.0}},
            "sign": {"attendanceCount": 8, "allCount": 10, "signPer": 80.0},
            "score": {"data": {"showScore": True, "stuScore": 88.5, "weightList": []}},
        }
    )
    assert stats["chapter_jobs"]["finished"] == 3
    assert stats["overall_score"]["score"] == 88.5

    empty_wq = parse_wrong_questions_html('<div id="noData">暂无错题</div>', "https://mooc2-ans.chaoxing.com/wrong")
    assert empty_wq["recognized"] is True and empty_wq["question_count"] == 0

    topics = parse_topics_json({"status": True, "circle": {"topic_Count": 1}, "datas": [{"uuid": "u1", "title": "问答", "content": "<p>正文</p>", "replyCount": 2}], "folder_list": []})
    assert topics["total_topic_count"] == 1 and topics["topics"][0]["content"] == "正文"

    replies = parse_topic_replies({"datas": [{"id": "r1", "createrName": "老师", "content": "<p>已解答</p>"}]})
    assert replies["reply_count"] == 1 and replies["replies"][0]["author"] == "老师"


_EXTRAS_ROUTES = (
    ("backclazzdata", lambda: httpx.Response(200, json={"channelList": [{"content": {"id": 20, "cpi": 30, "state": 0, "roletype": 3, "course": {"data": [{"id": 10, "name": "电路"}]}}}]})),
    ("stucoursemiddle", lambda: httpx.Response(200, text='<input type="hidden" name="enc" value="e1"><input type="hidden" name="bbsid" value="bbs1"><input type="hidden" name="userid" value="u9">')),
    ("study-data/index", lambda: httpx.Response(200, text='<input id="pEnc" value="pe1"><input id="enc-clazzId" value="20"><input id="enc-courseId" value="10"><input id="enc-cpi" value="30"><input id="enc-ut" value="s">')),
    ("/stat2/study-data/", lambda: httpx.Response(200, json={"data": {"job": 1}})),
    ("wrongque/data", lambda: httpx.Response(200, text='<div id="noData">暂无错题</div>')),
    ("topicList", lambda: httpx.Response(200, text="<html>ok</html>")),
    ("getTopicList", lambda: httpx.Response(200, json={"status": True, "datas": [{"uuid": "t1", "title": "提问"}], "folder_list": [], "circle": {"topic_Count": 1}})),
    ("replysList", lambda: httpx.Response(200, json={"datas": [{"id": "rp1", "createrName": "助教", "content": "看教材第3章"}]})),
)


def _extras_handler(r: httpx.Request) -> httpx.Response:
    for pat, builder in _EXTRAS_ROUTES:
        if pat in r.url.path:
            return builder()
    return httpx.Response(404)


@pytest.mark.anyio
async def test_client_stats_wrong_questions_and_topics(make_client):
    client = make_client(_extras_handler)
    assert (await client.get_course_stats("10", "20"))["chapter_jobs"]["finished"] == 1
    assert (await client.get_course_wrong_questions("10", "20"))["question_count"] == 0
    assert (await client.list_course_topics("10", "20"))["topics"][0]["uuid"] == "t1"
    assert (await client.get_topic_replies("10", "t1", "20"))["replies"][0]["reply_id"] == "rp1"


def test_cli_topics_subcommand(make_client, monkeypatch, capsys):
    client = make_client(_extras_handler)
    monkeypatch.setattr(cli_mod, "ChaoxingClient", lambda _s: client)
    rc = cli_mod.run_cli(["topics", "--course", "10"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["topic_count"] == 1
