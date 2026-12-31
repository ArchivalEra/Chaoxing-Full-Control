import asyncio
import json
import os
import stat
import subprocess
import sys
import time

import httpx
import pytest

from chaoxing_fc.cli import build_parser, run_cli
from chaoxing_fc.config import Settings
from chaoxing_fc.errors import (
    RESOURCE_EXPIRED,
    UNSAFE_OPERATION,
    WORK_DELETED_OR_INVALID,
    WORK_NOT_FOUND,
    ChaoxingError,
)
from chaoxing_fc.parsers.assignments import parse_assignments_list
from chaoxing_fc.parsers.materials import parse_materials, parse_size_bytes
from chaoxing_fc.parsers.notices import parse_notices_json
from chaoxing_fc.parsers.parsing import parse_page
from chaoxing_fc.session import RESOURCE_CACHE_FILENAME, ChaoxingSession


def _write_cookie(path, uid: str = "1001") -> None:
    future = int(time.time()) + 3600
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            [{"name": "_uid", "value": uid, "domain": ".chaoxing.com", "expires": future}]
        ),
        encoding="utf-8",
    )


def test_resource_cache_persists_across_sessions_and_isolates_uid(tmp_path):
    async def _run():
        cookie_file = tmp_path / "cookies.json"
        _write_cookie(cookie_file, uid="1001")
        settings = Settings(cookie_file=cookie_file, download_dir=tmp_path / "dl")

        s1 = ChaoxingSession(settings, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
        await s1.load_cookies()
        rec = s1.register({"url": "https://d0.cldisk.com/download/abc.pdf", "filename": "abc.pdf"})
        rid = rec["resource_id"]
        await s1.aclose()

        cache_path = tmp_path / RESOURCE_CACHE_FILENAME
        assert cache_path.is_file()
        if os.name != "nt":
            assert stat.S_IMODE(cache_path.stat().st_mode) == 0o600

        s2 = ChaoxingSession(settings, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
        await s2.load_cookies()
        loaded = s2.get_resource(rid)
        assert loaded is not None and loaded["filename"] == "abc.pdf"
        await s2.aclose()

        _write_cookie(cookie_file, uid="2002")
        s3 = ChaoxingSession(settings, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
        await s3.load_cookies()
        assert s3.get_resource(rid) is None
        await s3.aclose()

    asyncio.run(_run())


def test_resource_cache_skips_expired_and_revalidates_url(tmp_path):
    async def _run():
        cookie_file = tmp_path / "cookies.json"
        _write_cookie(cookie_file, uid="1001")
        settings = Settings(cookie_file=cookie_file, download_dir=tmp_path / "dl")
        cache_path = tmp_path / RESOURCE_CACHE_FILENAME
        cache_path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "uid": "1001",
                    "entries": {
                        "expired": {
                            "ts": time.time() - 8 * 86400,
                            "download": True,
                            "item": {"url": "https://d0.cldisk.com/old.pdf"},
                        },
                        "tampered": {
                            "ts": time.time(),
                            "download": True,
                            "item": {"url": "https://mooc1.chaoxing.com/exam/test/reVersionTestStartNew"},
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        s = ChaoxingSession(settings, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
        await s.load_cookies()
        assert s.get_resource("expired") is None
        with pytest.raises(ChaoxingError) as exc_info:
            s.get_resource("tampered")
        assert exc_info.value.code == UNSAFE_OPERATION
        await s.aclose()

    asyncio.run(_run())


def test_filters_ui_chrome_popclose_and_fixes_score_regex():
    parsed = parse_page(
        '<img src="https://mooc1.chaoxing.com/mooc2/images/popClose.png" alt="close">'
        '<a objectid="real123" filename="实验指导.pdf">实验指导.pdf</a>',
        "https://mooc1.chaoxing.com/work/view",
    )
    assert [f["filename"] for f in parsed["files"]] == ["实验指导.pdf"]

    html = """<div class="bottomList"><ul>
      <li data="/work/do?workId=1">
        <p class="title">作业一</p>
        <span class="status">未提交</span>
        <span class="time">剩余575小时54分钟</span>
      </li>
      <li data="/work/do?workId=2">
        <p class="title">作业二</p>
        <span class="status">已批阅</span>
        <span class="score">92分</span>
      </li>
      <li data="/work/do?workId=3">
        <p class="title">作业三</p>
        <span class="status">未提交</span>
      </li>
    </ul></div>"""
    res = parse_assignments_list(html, "https://mooc1.chaoxing.com/mooc2/work/list")
    by_id = {a["work_id"]: a for a in res["assignments"]}
    assert by_id["1"]["score"] is None
    assert by_id["1"]["deadline_state"] == "dated"
    assert by_id["2"]["score"] == "92分"
    assert by_id["3"]["deadline_state"] == "no_deadline"


def test_notices_preserve_target_and_normalize_crlf():
    data = {
        "notices": {
            "lastGetId": "42",
            "list": [
                {
                    "uuid": "$CACG$abc-123",
                    "tag": "courseId267139869",
                    "title": "实验提醒\r\n更新",
                    "content": "第一行\r\n第二行\r第三行",
                    "sendTime": "2026-12-29 10:06:18",
                    "attachment": json.dumps(
                        [
                            {
                                "attachmentType": 25,
                                "att_web": {
                                    "examOrWorkId": 59992366,
                                    "courseId": 267139869,
                                    "url": "https://mooc1-api.chaoxing.com/examApi/intoexamorwork?taskrefId=59992366",
                                },
                            }
                        ]
                    ),
                }
            ],
        }
    }
    parsed = parse_notices_json(data, "https://notice.chaoxing.com/pc/notice/myNotice")
    n = parsed["notices"][0]
    assert n["notice_id"] == "$CACG$abc-123"
    assert n["course_id"] == "267139869"
    assert n["content"] == "第一行\n第二行\n第三行"
    assert n["exam_or_work_id"] == "59992366"
    assert n["detail_url"] == "https://mooc1-api.chaoxing.com/examApi/intoexamorwork?taskrefId=59992366"


def test_materials_size_bytes_and_updated_at():
    assert parse_size_bytes("2.5MB") == int(2.5 * 1024 * 1024)
    assert parse_size_bytes("15KB") == 15 * 1024
    assert parse_size_bytes("") is None
    html = """<input type="hidden" id="dataId" value="0"><input type="hidden" id="totalPages" value="1">
    <tr id="101" type="pdf" dataname="讲义.pdf" objectid="obj1" isdown="1">
      <td></td><td></td><td></td><td>2MB</td><td class="dataBody_time_stu">2026-12-20   10:30</td>
    </tr>"""
    res = parse_materials(html, "https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist?courseid=1&clazzid=2&cpi=3")
    f = res["files"][0]
    assert f["size_bytes"] == 2 * 1024 * 1024
    assert f["updated_at"] == "2026-12-20 10:30"


def test_assignment_error_codes_and_global_course_backfill(make_client):
    def handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return httpx.Response(
                200,
                json={"channelList": [{"content": {"id": 20, "cpi": 30, "state": 0, "roletype": 3, "course": {"data": [{"id": 10, "name": "工程数学 A（概率统计）"}]}}}]},
            )
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text='<input type="hidden" name="workEnc" value="w1">')
        if "stu-work" in r.url.path:
            return httpx.Response(
                200,
                text='<li data="/work/do?taskrefId=501&courseId=10&clazzId=20"><p>作业8</p><span aria-label="作业状态未提交所属课程工程数学 A...剩余2天"></span></li>',
            )
        if "/work/list" in r.url.path:
            return httpx.Response(
                200,
                text='<div class="bottomList"><ul><li data="/work/view?workId=999"><p class="title">已删作业</p><span class="status">未提交</span></li></ul></div>',
            )
        if "/work/view" in r.url.path:
            return httpx.Response(200, text="<html>无效的作业或已经被删除</html>")
        return httpx.Response(404)

    client = make_client(handler)

    async def _run():
        gl = await client.list_all_homeworks()
        assert gl["complete"] is False and gl["warnings"]
        assert gl["items"][0]["course_name"] == "工程数学 A（概率统计）"
        assert gl["items"][0]["score"] is None
        assert "data_url" not in gl["items"][0]
        assert "enc_task" not in gl["items"][0]
        assert "name" not in gl["items"][0]

        with pytest.raises(ChaoxingError) as e_nf:
            await client.get_assignment_detail("10", "404404", "20")
        assert e_nf.value.code == WORK_NOT_FOUND

        with pytest.raises(ChaoxingError) as e_del:
            await client.get_assignment_detail("10", "999", "20")
        assert e_del.value.code == WORK_DELETED_OR_INVALID

    asyncio.run(_run())


def test_python_module_help_and_stderr_json_auth_exit(tmp_path, capsys):
    r = subprocess.run([sys.executable, "-m", "chaoxing_fc", "--help"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0
    assert "materials" in r.stdout and "works" in r.stdout

    settings = Settings(cookie_file=tmp_path / "missing_cookies.json", download_dir=tmp_path / "dl")
    rc = run_cli(["courses"], settings)
    assert rc == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)
    assert err["ok"] is False and err["error_code"] == "COOKIE_MISSING"

    # parser checks
    args = build_parser().parse_args(["materials", "电机学"])
    assert args.folder_id == "0" and args.max_depth == 8
    dl_args = build_parser().parse_args(["download", "r1", "object:abc", "-o", "/tmp/out"])
    assert dl_args.target == ["r1", "object:abc"] and dl_args.out == "/tmp/out"
    assert RESOURCE_EXPIRED == "RESOURCE_EXPIRED"


def test_doctor_json_works_symmetry_and_material_year_inference(tmp_path, capsys):
    from datetime import datetime

    from chaoxing_fc.parsers.assignments import parse_stu_work_list
    from chaoxing_fc.parsers.materials import normalize_updated_at
    from chaoxing_fc.parsers.parsing import CHINA_TZ

    settings = Settings(cookie_file=tmp_path / "missing_cookies.json", download_dir=tmp_path / "dl")
    assert run_cli(["doctor", "--json"], settings) == 0
    raw = capsys.readouterr().out.strip()
    assert len(raw.splitlines()) == 1
    doc_payload = json.loads(raw)
    assert doc_payload["cookie_status"] == "missing"
    assert doc_payload["version"]

    single = parse_assignments_list(
        '<div class="bottomList"><ul>'
        '<li data="/work/do?workId=1"><p class="title">相对作业</p><span class="status">未交</span><div class="time">剩余135小时33分钟</div></li>'
        '<li data="/work/do?workId=2"><p class="title">绝对作业</p><span class="status">未交</span><div class="time">2026-12-31 23:59</div></li>'
        "</ul></div>",
        "https://mooc1.chaoxing.com/work/list",
    )["assignments"]
    by_id = {a["work_id"]: a for a in single}
    assert by_id["1"]["deadline"] == "" and by_id["1"]["remaining"] == "剩余135小时33分钟"
    assert by_id["2"]["deadline"] == "2026-12-31 23:59" and by_id["2"]["remaining"] == ""

    glob = parse_stu_work_list(
        '<li data="/work/do?taskrefId=1&courseId=10&clazzId=20"><p>相对作业</p><span aria-label="作业状态未提交所属课程工程数学 A...剩余2天"></span></li>'
    )["items"][0]
    assert glob["deadline"] == "" and glob["remaining"] == "剩余2天"

    assert normalize_updated_at("12-30  20:38", now=datetime(2027, 1, 5, 10, 0, tzinfo=CHINA_TZ)) == "2026-12-30 20:38"
    assert normalize_updated_at("01-03 08:15", now=datetime(2027, 1, 5, 10, 0, tzinfo=CHINA_TZ)) == "2027-01-03 08:15"
    assert normalize_updated_at("2026/12/20   9:30") == "2026-12-20 09:30"


def test_materials_disabled_reason_and_notices_sanitized_url():
    html = (
        '<input type="hidden" id="dataId" value="0"><input type="hidden" id="totalPages" value="1">'
        '<tr id="101" type="pdf" dataname="blocked.pdf" objectid="o1" isdown="0">'
        '<td></td><td></td><td></td><td>3MB</td><td class="dataBody_time_stu">12-30  20:38</td></tr>'
        '<tr id="102" type="pdf" dataname="ok.pdf" objectid="o2" isdown="1">'
        '<td></td><td></td><td></td><td>1MB</td><td class="dataBody_time_stu">12-30  20:38</td></tr>'
    )
    files = {
        f["data_id"]: f
        for f in parse_materials(
            html, "https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist?courseid=1&clazzid=2&cpi=3"
        )["files"]
    }
    assert files["101"]["downloadable"] is False
    assert files["101"]["download_disabled_reason"] == "upstream_disabled"
    assert files["102"]["downloadable"] is True
    assert files["102"]["download_disabled_reason"] is None

    raw = "https://mooc1-api.chaoxing.com/examApi/intoexamorwork?taskrefId=59992366&courseId=10&enc=secret&enc_task=tok&userId=99"
    parsed = parse_notices_json(
        {
            "notices": {
                "lastGetId": "1",
                "list": [
                    {
                        "uuid": "$CACG$1",
                        "tag": "courseId10",
                        "title": "提醒",
                        "content": "正文",
                        "attachment": json.dumps([{"att_web": {"examOrWorkId": 59992366, "courseId": 10, "url": raw, "intoexamorwork": raw}}]),
                    }
                ],
            }
        },
        "https://notice.chaoxing.com/pc/notice/myNotice",
    )
    n = parsed["notices"][0]
    assert "into_exam_or_work" not in n
    assert "enc=" not in n["detail_url"]
    assert "enc_task=" not in n["detail_url"]
    assert "userId=" not in n["detail_url"]
    assert "taskrefId=59992366" in n["detail_url"]
    assert "courseId=10" in n["detail_url"]


def test_preview_object_strips_query_and_drops_download_fields(make_client):
    seen_referers: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen_referers.append(r.headers.get("referer", ""))
        return httpx.Response(
            200,
            json={
                "objectid": "oid123",
                "filename": "期末练习卷参考答案.pdf",
                "status": "success",
                "pagenum": 8,
                "length": 2688390,
                "http": "https://cs.cldisk.com/read/oid123?enc=sec&tok=1",
                "thumb": "https://s3.cldisk.com/sv/thumb/?sign=abc",
                "download": "https://d0.cldisk.com/download/oid123?enc=s",
                "pdf": "https://s3.cldisk.com/sv/a.pdf?tok=z",
                "key": "secret_key",
                "crc": "secret_crc",
            },
        )

    client = make_client(handler)
    res = asyncio.run(client.preview_object("object:oid123"))
    assert seen_referers and "ananas/modules/pdf" in seen_referers[0]
    assert res["object_id"] == "oid123"
    assert res["page_count"] == 8 and res["size_bytes"] == 2688390
    assert res["viewer_url"] == "https://cs.cldisk.com/read/oid123"
    assert res["thumb_url"] == "https://s3.cldisk.com/sv/thumb/"
    assert all(k not in res for k in ("download", "pdf", "key", "crc"))
    blob = json.dumps(res, ensure_ascii=False)
    assert all(bad not in blob for bad in ("enc=", "sign=", "tok=", "download", "d0.cldisk.com", "secret_key", "secret_crc"))


def test_q10_q11_q12_contracts(tmp_path, capsys):
    from datetime import datetime
    from unittest.mock import patch

    from chaoxing_fc import errors
    from chaoxing_fc.fetchers.courses import _channel_course_entries
    from chaoxing_fc.fetchers.works import _collect_deadline_entries
    from chaoxing_fc.parsers.chapters import parse_chapters
    from chaoxing_fc.parsers.parsing import CHINA_TZ

    # Q10: distinct error codes (no Q02-banned names) & argparse JSON error
    assert all(hasattr(errors, k) for k in ("UPSTREAM_HTTP_FAIL", "UPSTREAM_NETWORK_FAIL", "LOCAL_FS_ERROR", "ACTIVITY_NOT_FOUND"))
    with pytest.raises(SystemExit) as exc_info:
        run_cli(["--nope"])
    cap = capsys.readouterr()
    assert exc_info.value.code == 2 and cap.out == "" and json.loads(cap.err)["error_code"] == "INVALID_INPUT"

    # Q10: doctor --json extra fields & real writability
    settings = Settings(cookie_file=tmp_path / "missing.json", download_dir=tmp_path / "dl")
    assert run_cli(["doctor", "--json"], settings) == 0
    doc = json.loads(capsys.readouterr().out)
    assert all(k in doc for k in ("cookie_missing_recommended", "max_file_bytes", "request_delay_ms", "download_dir_writable"))
    assert doc["earliest_expiry"] is None

    # Q10: batch download auth stop-gate returns exit 3 and stops on first error
    calls: list[str] = []

    async def fake_dl(self, rid, **kw):
        calls.append(rid)
        raise errors.ChaoxingAuthError("expired")

    with patch("chaoxing_fc.client.ChaoxingClient.download", fake_dl):
        rc = run_cli(["download", "r1", "r2"], settings)
    cap = capsys.readouterr()
    assert rc == 3 and calls == ["r1"] and cap.out == "" and json.loads(cap.err)["ok"] is False

    # Q10: duplicate target keeps batch envelope when raw_targets > 1
    async def ok_dl(self, rid, **kw):
        return {"path": f"/tmp/{rid}", "bytes": 1, "sha256": "aa", "resource_id": rid}

    with patch("chaoxing_fc.client.ChaoxingClient.download", ok_dl):
        rc = run_cli(["download", "r1", "r1"], settings)
    batch = json.loads(capsys.readouterr().out)
    assert rc == 0 and batch["ok"] is True and len(batch["results"]) == 1

    # Q11: conflicting flags rejected with exit 2
    for bad_argv in (
        ["exams", "math", "--done"],
        ["activities", "math", "--active-id", "1", "--type", "2"],
        ["topics", "math", "--topic-uuid", "abc", "-q", "k"],
        ["chapters", "math", "--files", "--quizzes"],
        ["materials", "math", "--folder-id", "99", "-q", "pdf"],
        ["works", "--class-id", "123"],
    ):
        assert run_cli(bad_argv, settings) == 2
        cap = capsys.readouterr()
        assert cap.out == "" and json.loads(cap.err)["error_code"] == "INVALID_INPUT"

    # Q11: exam deadline_state in deadlines
    now = datetime(2026, 12, 31, 10, 0, tzinfo=CHINA_TZ)
    cutoff = datetime(2027, 1, 14, 10, 0, tzinfo=CHINA_TZ)
    items, undated = [], []
    _collect_deadline_entries(
        [{"exam_id": "e1", "title": "期末", "status": "unsubmitted", "deadline": "2027-01-05 10:00", "deadline_iso": "2027-01-05T10:00:00+08:00"}],
        "exam", "exam_id", {"course_id": "1", "clazz_id": "2", "name": "数学"}, now, cutoff, items, undated,
    )
    assert items and items[0]["deadline_state"] == "dated"

    # Q12: courses and chapters URLs strip cpi=/enc=
    ch = _channel_course_entries(
        {"content": {"id": 20, "cpi": 999, "state": 0, "roletype": 3, "course": {"data": [{"id": 10, "name": "数学", "url": "https://mooc2-ans.chaoxing.com/visit/stucoursemiddle?courseid=10&clazzid=20&cpi=999&enc=sec"}]}}}
    )
    assert "cpi=" not in json.dumps(ch) and "enc=" not in json.dumps(ch)
    cp = parse_chapters(
        '<div class="units"><div class="chapter_unit"><h2 class="type_tit">第一章</h2><div class="chapter_item"><a href="/mycourse/studentstudy?chapterId=1&courseId=10&clazzid=20&cpi=999&enc=sec">1.1</a></div></div></div>',
        "https://mooc2-ans.chaoxing.com/mycourse/studentcourse",
    )
    assert "cpi=" not in json.dumps(cp) and "enc=" not in json.dumps(cp)
