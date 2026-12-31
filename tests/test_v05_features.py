from datetime import datetime, timedelta, timezone

import httpx
import pytest
from anyio import Path as AsyncPath

from chaoxing_fc.errors import UNSAFE_OPERATION, ChaoxingAuthError, ChaoxingError
from chaoxing_fc.parsers.assignments import parse_deadline_iso

CHINA_TZ = timezone(timedelta(hours=8))


def _graded_quiz_html() -> str:
    return """<html><head><title>已批阅</title></head><body>
    <div class="ceyan_name"><h3>测验</h3><p><span>满分: 100.0</span></p></div>
    <div class="TiMu" data="9001">
      <div class="Zy_TItle"><i>1</i><div class="qtContent"><span class="newZy_TItle">【单选题】</span><p>题1</p></div></div>
      <ul class="Zy_ulTop"><li><i>A、</i><a>对</a></li><li><i>B、</i><a>错</a></li></ul>
      <div class="newAnswerBx"><div class="myAnswer"><div class="answerCon">A</div></div><div class="answerScore"><span class="marking_dui"></span></div><div class="correctAnswer"><div class="answerCon">A</div></div></div>
    </div>
    <div class="TiMu" data="9002">
      <div class="Zy_TItle"><i>2</i><div class="qtContent"><span class="newZy_TItle">【多选题】</span><p>题2</p></div></div>
      <ul class="Zy_ulTop"><li><i>A、</i><a>甲</a></li><li><i>B、</i><a>乙</a></li></ul>
      <div class="newAnswerBx"><div class="myAnswer"><div class="answerCon">A</div></div><div class="answerScore"><span class="marking_cuo"></span></div><div class="correctAnswer"><div class="answerCon">AB</div></div></div>
    </div>
    </body></html>"""


def _multi_course_resp():
    return httpx.Response(
        200,
        json={
            "channelList": [
                {
                    "content": {
                        "id": 20,
                        "cpi": 30,
                        "state": 0,
                        "roletype": 3,
                        "course": {"data": [{"id": 10, "name": "操作系统"}]},
                    }
                },
                {
                    "content": {
                        "id": 21,
                        "cpi": 30,
                        "state": 1,
                        "roletype": 3,
                        "course": {"data": [{"id": 11, "name": "已结课程"}]},
                    }
                },
            ]
        },
    )


def _course_menu_html():
    return """
    <input type="hidden" name="workEnc" value="wenc123">
    <input type="hidden" name="examEnc" value="eenc456">
    <a data-url="/mooc2/work/list?courseId=10&amp;classId=20&amp;cpi=30&amp;enc=wenc123">作业</a>
    <a data-url="/mooc2/exam/list?courseId=10&amp;classId=20&amp;cpi=30&amp;enc=eenc456">考试</a>
    <a data-url="/mooc2-ans/course/notice?courseId=10&amp;classId=20&amp;cpi=30">通知</a>
    """


def _work_list_html():
    soon_dt = (datetime.now(CHINA_TZ) + timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
    far_dt = (datetime.now(CHINA_TZ) + timedelta(days=40)).strftime("%Y-%m-%d %H:%M")
    return f"""
    <div class="bottomList"><ul>
      <li onclick="goTask(this)" data="/mooc-ans/work/doHomeWorkNew?courseId=10&amp;workId=501">
        <p class="mark_name">实验一：进程调度</p>
        <span class="status">未交</span>
        <span class="time">截止时间：{soon_dt}</span>
      </li>
      <li onclick="goTask(this)" data="/mooc-ans/work/doHomeWorkNew?courseId=10&amp;workId=502">
        <p class="mark_name">实验二：内存管理</p>
        <span class="status">打回重做</span>
        <span class="time">剩余 3天2小时</span>
      </li>
      <li onclick="goTask(this)" data="/mooc-ans/work/selectWorkQuestionYiPiYue?courseId=10&amp;workId=503">
        <p class="mark_name">第一章课后作业</p>
        <span class="status">已批阅</span>
        <span class="score">95分</span>
        <span class="time">截止时间：{far_dt}</span>
      </li>
      <li onclick="goTask(this)" data="/mooc-ans/work/doHomeWorkNew?courseId=10&amp;workId=504">
        <p class="mark_name">无日期补充练习</p>
        <span class="status">未交</span>
      </li>
    </ul></div>
    """


def _exam_list_html():
    soon_dt = (datetime.now(CHINA_TZ) + timedelta(days=3)).strftime("%Y-%m-%d %H:%M")
    return f"""
    <div class="bottomList"><ul>
      <li>
        <p class="mark_name">期末考试（未开考）</p>
        <span class="status">待考试</span>
        <span class="time">截止：{soon_dt}</span>
        <a href="/exam-ans/exam/test/startExam?examId=801&amp;courseId=10">去考试</a>
      </li>
      <li>
        <p class="mark_name">期中测试（进行中）</p>
        <span class="status">进行中</span>
        <a href="/exam-ans/exam/test/reVersionTestStartNew?examId=802&amp;courseId=10">继续考试</a>
      </li>
      <li>
        <p class="mark_name">模拟测验（已批阅）</p>
        <span class="status">已批阅</span>
        <span class="score">88分</span>
        <a href="/exam-ans/mooc2/exam/look?examId=803&amp;courseId=10">查看试卷</a>
      </li>
    </ul></div>
    """


def test_parse_deadline_iso_variants():
    now = datetime(2026, 12, 15, 10, 0, tzinfo=CHINA_TZ)
    assert parse_deadline_iso("2026-12-20 23:59", now=now) == "2026-12-20T23:59:00+08:00"
    assert parse_deadline_iso("截止：2026/12/25 18:30:15", now=now) == "2026-12-25T18:30:15+08:00"
    assert parse_deadline_iso("剩余 2天3小时15分", now=now) == "2026-12-17T13:15:00+08:00"
    assert parse_deadline_iso("无时间文本", now=now) == ""


@pytest.mark.anyio
async def test_assignments_and_detail_with_export(make_client):
    def handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=_course_menu_html())
        if "/work/list" in r.url.path:
            assert r.url.params["enc"] == "wenc123"
            return httpx.Response(200, text=_work_list_html())
        if "selectWorkQuestionYiPiYue" in r.url.path:
            return httpx.Response(
                200,
                text=_graded_quiz_html() + '<a objectid="att503" filename="参考答案.pdf"></a>',
            )
        return httpx.Response(404)

    client = make_client(handler)
    all_asg = await client.list_course_assignments("10", "20")
    assert len(all_asg["items"]) == 4
    pending = await client.list_course_assignments("10", "20", status="pending")
    assert {a["work_id"] for a in pending["items"]} == {"501", "502", "504"}

    detail = await client.get_assignment_detail("10", "503", "20", only_wrong=True)
    assert detail["question_count"] == 1
    assert detail["questions"][0]["question_id"] == "9002"
    assert len(detail["attachments"]) == 1
    assert detail["attachments"][0]["resource_id"]

    exported = await client.get_assignment_detail(
        "10", "503", "20", export_format="markdown"
    )
    assert await AsyncPath(exported["export_path"]).is_file()
    assert "questions" not in exported


@pytest.mark.anyio
async def test_exams_hard_readonly_gate_and_safe_review(make_client):
    forbidden_hits: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        if "startExam" in r.url.path or "reVersionTestStartNew" in r.url.path:
            forbidden_hits.append(str(r.url))
            return httpx.Response(500)
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=_course_menu_html())
        if "/exam/list" in r.url.path:
            return httpx.Response(200, text=_exam_list_html())
        if "/exam/look" in r.url.path:
            return httpx.Response(200, text=_graded_quiz_html())
        return httpx.Response(404)

    client = make_client(handler)
    exams = await client.list_course_exams("10", "20")
    by_id = {e["exam_id"]: e for e in exams["items"]}
    assert by_id["801"]["can_view_paper"] is False
    assert by_id["802"]["can_view_paper"] is False
    assert by_id["803"]["can_view_paper"] is True

    for unsafe_id in ("801", "802"):
        with pytest.raises(ChaoxingError) as exc_info:
            await client.get_exam_detail("10", unsafe_id, "20")
        assert exc_info.value.code == UNSAFE_OPERATION
    assert forbidden_hits == []

    reviewed = await client.get_exam_detail("10", "803", "20", only_wrong=True)
    assert reviewed["question_count"] == 1
    assert reviewed["score"] == "88分"


@pytest.mark.anyio
async def test_notices_course_and_global(make_client):
    def handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=_course_menu_html())
        if "/course/notice" in r.url.path:
            return httpx.Response(
                200,
                text="""<ul class="noticeList">
                <li data-id="n1"><h3 class="notice-title">调课通知</h3>
                <p class="content">本周五改期</p><span class="author">张老师</span>
                <span class="time">2026-12-14</span>
                <a objectid="noticeobj1" filename="新课表.pdf">新课表.pdf</a></li></ul>""",
            )
        if "getNoticeList" in r.url.path:
            assert r.method == "POST"
            return httpx.Response(
                200,
                json={
                    "notices": {
                        "lastGetId": "99",
                        "result": [
                            {
                                "id": 701,
                                "title": "期末考务安排",
                                "content": "<p>请携带学生证</p>",
                                "createrName": "教务处",
                                "completeTime": "2026-12-15 09:00",
                                "courseName": "操作系统",
                                "attachments": [{"objectId": "gobj1", "name": "考场表.xlsx"}],
                            }
                        ],
                    }
                },
            )
        return httpx.Response(404)

    client = make_client(handler)
    c_notices = await client.list_course_notices("10", "20")
    assert c_notices["scope"] == "course"
    assert len(c_notices["items"]) == 1
    assert c_notices["items"][0]["attachments"][0]["resource_id"]

    g_notices = await client.list_course_notices(keyword="考务")
    assert g_notices["scope"] == "global"
    assert len(g_notices["items"]) == 1
    assert g_notices["items"][0]["content"] == "请携带学生证"
    assert g_notices["items"][0]["attachments"][0]["resource_id"]


def _deadlines_routes(fail_menu: bool = False) -> tuple[tuple[str, httpx.Response], ...]:
    menu_resp = httpx.Response(403) if fail_menu else httpx.Response(200, text=_course_menu_html())
    return (
        ("backclazzdata", _multi_course_resp()),
        ("studentcourse", menu_resp),
        ("/work/list", httpx.Response(200, text=_work_list_html())),
        ("/exam/list", httpx.Response(200, text=_exam_list_html())),
    )


def _route_request(r: httpx.Request, routes: tuple[tuple[str, httpx.Response], ...]) -> httpx.Response:
    for pat, resp in routes:
        if pat in r.url.path:
            return resp
    return httpx.Response(404)


@pytest.mark.anyio
async def test_upcoming_deadlines_aggregation_and_auth_fail_fast(make_client):
    routes = _deadlines_routes()
    client = make_client(lambda r: _route_request(r, routes))

    res = await client.list_upcoming_deadlines(days=14)
    assert res["courses_scanned"] == 1  # Ended course (11) was excluded automatically
    assert res["complete"] is True
    assert [i["item_id"] for i in res["items"]] == ["501", "801", "502"]
    assert len(res["undated_items"]) == 2  # work 504 + exam 802 (in_progress, no deadline)

    fail_routes = _deadlines_routes(fail_menu=True)
    stopped = await make_client(lambda r: _route_request(r, fail_routes)).list_upcoming_deadlines(days=7)
    assert stopped["complete"] is False and len(stopped["errors"]) == 1
    assert isinstance(ChaoxingAuthError("x"), ChaoxingError)


def test_parse_mooc2_exam_list_view_exam_answer_and_insight_ignored():
    from chaoxing_fc.parsers.exams import is_safe_exam_review_url, parse_exams_list

    html = """
    <input type="hidden" id="courseId" value="265281626">
    <input type="hidden" id="classId" value="153630514">
    <input type="hidden" id="cpi" value="999">
    <div class="bottomList"><ul>
      <li>
        <div onclick="viewExamAnswer('11506129','171633045')" role="option" tabindex="0">
          <div class="right-content">
            <p class="overHidden2 fl">小测验</p>
            <p class="status fl">已完成</p>
            <a class="listSubmit fl insightBtn" href="https://stat2-ans.chaoxing.com/study-knowledge/ans?courseid=&amp;cpi=999&amp;clazzid=153630514&amp;ut=s&amp;relationId=11506129&amp;type=4" target="_blank">智能分析</a>
          </div>
        </div>
      </li>
      <li>
        <div onclick="viewExamAnswer('10876771','170770167')" role="option" tabindex="0">
          <div class="right-content">
            <p class="overHidden2 fl">形势与政策试卷</p>
            <p class="status fl">已完成</p>
            <div class="span_tip" title="只允许手机APP考试"><span>只允许手机APP考试</span></div>
          </div>
        </div>
      </li>
    </ul></div>
    """
    parsed = parse_exams_list(html, "https://mooc1.chaoxing.com/exam-ans/mooc2/exam/list?courseId=265281626&classId=153630514&ut=s")
    assert parsed["recognized"] is True
    by_id = {e["exam_id"]: e for e in parsed["exams"]}
    assert set(by_id) == {"11506129", "10876771"}
    for eid, aid in (("11506129", "171633045"), ("10876771", "170770167")):
        ex = by_id[eid]
        assert ex["status"] == "graded"
        assert ex["raw_status"] == "已完成"
        assert "stat2-ans.chaoxing.com" not in ex["detail_url"]
        assert "/exam-ans/exam/test/look?" in ex["detail_url"]
        assert f"examId={eid}" in ex["detail_url"]
        assert f"examAnswerId={aid}" in ex["detail_url"]
        assert ex["can_view_paper"] is True

    assert is_safe_exam_review_url("https://stat2-ans.chaoxing.com/study-knowledge/ans?relationId=11506129") is False
    assert is_safe_exam_review_url("https://mooc1.chaoxing.com/exam-ans/mycourse/transfer?refer=%2Fexam-ans%2Fexam%2Ftest%2FstartExam%3FexamId%3D1") is False
    assert is_safe_exam_review_url("https://mooc1.chaoxing.com/exam-ans/mycourse/transfer?refer=%2Fexam-ans%2Fexam%2Ftest%2FreVersionPaperMarkContentNew%3Fid%3D1") is True
    assert is_safe_exam_review_url("https://mooc1.chaoxing.com/exam-ans/mycourse/transfer?refer=%2Fexam-ans%2Fexam%2Ftest%2Fother%3Fqbankbackurl%3Dexamnotes") is False


def test_parse_examlist_done_tr_status_columns_and_safety():
    from chaoxing_fc.parsers.exams import parse_exams_list

    def _tr(idx: int, title: str, exam_st: str, ans_st: str, score: str, eid: str) -> str:
        refer = (
            "%2Fexam-ans%2Fexam%2Ftest%2Fexamcode%2Fexamnotes"
            f"%3FcourseId%3D265281626%26classId%3D153630514%26examId%3D{eid}"
        )
        return f"""
        <tr class="dataTr">
          <td>{idx}</td>
          <td>{title}</td>
          <td>2026-12-09 18:00 至 2026-12-16 18:00</td>
          <td>120</td>
          <td></td>
          <td>{exam_st}</td>
          <td>{ans_st}</td>
          <td>{score}</td>
          <td>未设置终端</td>
          <td><a href="javascript:void(0);" onclick="go('/exam-ans/mycourse/transfer?moocId=265281626&amp;clazzid=153630514&amp;ut=s&amp;refer={refer}', '0')">查看</a></td>
        </tr>
        """

    html = (
        "<table id='examListForm'>"
        + _tr(1, "小测验", "已结束", "已完成", "67.0", "11506129")
        + _tr(2, "未交考试", "已结束", "未交", "---", "11506130")
        + _tr(3, "缺考考试", "已结束", "缺考", "---", "11506131")
        + _tr(4, "未完成考试", "已结束", "未完成", "---", "11506132")
        + "</table>"
    )
    parsed = parse_exams_list(html, "https://mooc1-api.chaoxing.com/exam-ans/exam/test/examcode/examlist?status=3")
    by_id = {e["exam_id"]: e for e in parsed["exams"]}
    assert by_id["11506129"]["status"] == "graded"
    assert by_id["11506129"]["raw_status"] == "已完成"
    assert by_id["11506129"]["score"] == "67.0"
    assert by_id["11506129"]["can_view_paper"] is True

    assert by_id["11506130"]["status"] == "not_started"
    assert by_id["11506130"]["can_view_paper"] is False
    assert by_id["11506131"]["status"] == "expired"
    assert by_id["11506131"]["can_view_paper"] is False
    assert by_id["11506132"]["status"] == "not_started"
    assert by_id["11506132"]["can_view_paper"] is False


@pytest.mark.anyio
async def test_get_exam_detail_done_fallback_and_look_interstitial(make_client):
    refer_done = "%2Fexam-ans%2Fexam%2Ftest%2Fexamcode%2Fexamnotes%3FcourseId%3D10%26classId%3D20%26examId%3D999"
    done_html = f"""
    <table id="examListForm"><tr class="dataTr">
      <td>1</td><td>历史考试</td><td>2026-12-01 10:00 至 2026-12-02 10:00</td><td>60</td><td></td>
      <td>已结束</td><td>已完成</td><td>80.5</td><td>未设置终端</td>
      <td><a href="javascript:void(0);" onclick="go('/exam-ans/mycourse/transfer?moocId=10&amp;clazzid=20&amp;ut=s&amp;refer={refer_done}', '0')">查看</a></td>
    </tr></table>
    """
    look_summary = (
        "<html><body><h2>本次成绩 80.5 分</h2>"
        '<a href="/exam-ans/mycourse/transfer?moocId=10&amp;clazzid=20&amp;ut=s&amp;'
        'refer=%2Fexam-ans%2Fexam%2Ftest%2FreVersionPaperMarkContentNew%3FcourseId%3D10%26classId%3D20%26id%3D555">'
        "查看试卷详情</a></body></html>"
    )
    route_map = {
        "/exam/list": '<div class="bottomList"><ul></ul></div>',
        "examlist": done_html,
    }

    def handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "studentcourse" in r.url.path:
            return httpx.Response(200, text=_course_menu_html())
        for pat, body in route_map.items():
            if pat in r.url.path:
                return httpx.Response(200, text=body)
        if "/mycourse/transfer" in r.url.path:
            body = _graded_quiz_html() if "reVersionPaperMarkContentNew" in r.url.params.get("refer", "") else look_summary
            return httpx.Response(200, text=body)
        return httpx.Response(404)

    client = make_client(handler)
    detail = await client.get_exam_detail("10", "999", "20")
    assert detail["exam_id"] == "999"
    assert detail["score"] == "80.5"
    assert detail["question_count"] == 2


@pytest.mark.anyio
async def test_get_exam_detail_disallow_and_distinct_block_errors(make_client):
    from chaoxing_fc.errors import PARSE_FAILED

    def disallow_handler(r: httpx.Request) -> httpx.Response:
        if "backclazzdata" in r.url.path:
            return _multi_course_resp()
        if "/mycourse/transfer" in r.url.path:
            return httpx.Response(200, text="<html><body><p>本试卷考后不允许查看</p></body></html>")
        return httpx.Response(404)

    c_dis = make_client(disallow_handler)
    await c_dis.list_courses()
    c_dis.session.exam_records[("10", "20", "1001")] = {
        "exam_id": "1001", "title": "封卷考试", "status": "graded", "can_view_paper": True,
        "detail_url": "https://mooc1-api.chaoxing.com/exam-ans/mycourse/transfer?moocId=10&clazzid=20&refer=%2Fexam-ans%2Fexam%2Ftest%2Flook%3FexamId%3D1001",
    }
    with pytest.raises(ChaoxingError) as exc_dis:
        await c_dis.get_exam_detail("10", "1001", "20")
    assert exc_dis.value.code == PARSE_FAILED
    assert "本试卷考后不允许查看" in str(exc_dis.value)

    c_err = make_client(lambda r: _multi_course_resp() if "backclazzdata" in r.url.path else httpx.Response(404))
    await c_err.list_courses()
    cases = [
        ("2001", {"status": "not_started", "can_view_paper": False, "detail_url": ""}, "当前状态为 not_started"),
        ("2002", {"status": "graded", "can_view_paper": False, "detail_url": ""}, "未解析到只读阅卷入口"),
        ("2003", {"status": "graded", "can_view_paper": False, "detail_url": "https://stat2-ans.chaoxing.com/study-knowledge/ans?relationId=1"}, "未通过只读阅卷 URL 安全校验"),
        ("2004", {"status": "graded", "can_view_paper": False, "detail_url": "https://mooc1.chaoxing.com/exam-ans/exam/test/look?examId=2004"}, "can_view_paper=False"),
    ]
    for eid, rec, expected in cases:
        c_err.session.exam_records[("10", "20", eid)] = {"exam_id": eid, "title": f"测试{eid}", **rec}
        with pytest.raises(ChaoxingError) as exc:
            await c_err.get_exam_detail("10", eid, "20")
        assert exc.value.code == UNSAFE_OPERATION
        assert expected in str(exc.value)
