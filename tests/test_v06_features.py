"""Synthetic unit tests for v0.6 Chaoxing-Full-Control capabilities."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx

from chaoxing_mcp.cli import run_cli
from chaoxing_mcp.client import ChaoxingClient
from chaoxing_mcp.config import Settings
from chaoxing_mcp.parsers.activities import (
    parse_activities_json,
    parse_group_task_html,
    parse_inclass_quiz_json,
    parse_pan_files_json,
    parse_schedule_json,
    render_schedule_ics,
)
from chaoxing_mcp.parsers.assignments import parse_stu_work_list
from chaoxing_mcp.parsers.exams import parse_exams_list
from chaoxing_mcp.parsers.quizzes import parse_quiz_page
from chaoxing_mcp.repo_diff import (
    diff_homeworks,
    parse_chaoxing_item,
    scan_repo_homeworks,
)


def test_parse_dowork_questionli_with_outer_fanyamarking_wrapper():
    html = """
    <html><head><title>作业作答</title></head><body>
    <div class="fanyaMarking TiMu" id="fanyaMarking">
      <div class="padBom20 detailsHead">
        <h2 class="mark_title">测试作业</h2>
        <div class="infoHead"><span>题量: 1</span><span>满分: 100</span></div>
      </div>
      <div class="mark_table padTop20 ans-cc">
        <div class="questionLi singleQuesId" data="1001" id="question1001">
          <h3 class="mark_name">1. <span class="colorShallow">(多选题, 15分)</span>
            <p>同步发电机并联条件（ ）。</p>
          </h3>
          <div class="stem_answer qtDetail">
            <div class="clearfix answerBg">
              <span class="num_option_dx fl" data="D">A</span>
              <div class="fl answer_p"><p>相序相同</p></div>
            </div>
            <div class="clearfix answerBg">
              <span class="num_option_dx fl" data="B">B</span>
              <div class="fl answer_p"><p>频率相等<img src="https://p.ananas.chaoxing.com/star3/origin/demo.png"/></p></div>
            </div>
          </div>
        </div>
      </div>
    </div></body></html>
    """
    res = parse_quiz_page(html, "https://mooc1.chaoxing.com/mooc-ans/mooc2/work/dowork")
    assert res["recognized"] is True
    assert len(res["questions"]) == 1
    q = res["questions"][0]
    assert q["type"] == "多选题"
    assert "同步发电机并联条件" in q["stem"]
    assert q["options"] == [
        {"label": "A", "text": "相序相同"},
        {"label": "B", "text": "频率相等"},
    ]
    assert q["images"] == ["https://p.ananas.chaoxing.com/star3/origin/demo.png"]


def test_parse_mobile_select_work_question_yipiyue():
    html = """
    <div class="singleQuesId" data="2001">
      <div class="stemDiv">
        1.<span class="stemGray">(单选题，12.5 分)</span>
        <div class="qtContent"><p>异步电机调速方法有哪些？</p></div>
      </div>
      <div class="optionDiv">
        <div class="optionCon">
          <span class="wrIcon"></span>
          <div class="qtDetail">A.<p>选项甲</p></div>
        </div>
        <div class="optionCon">
          <span class="wrIcon"><img src="//mooc1-api.chaoxing.com/mooc-ans/images/work/phone/right_v1.png"/></span>
          <div class="qtDetail">B.<p>选项乙</p></div>
        </div>
      </div>
      <div class="answerDiv">
        <div class="answerPtit">
          <span>我的答案：<span class="greenColor stuAnswerContent">B</span></span>
          <span>得<span class="font40">12.5</span>分</span>
        </div>
      </div>
    </div>
    """
    res = parse_quiz_page(
        html,
        "https://mooc1-api.chaoxing.com/mooc-ans/work/phone/selectWorkQuestionYiPiYue",
    )
    assert res["recognized"] is True
    assert len(res["questions"]) == 1
    q = res["questions"][0]
    assert q["type"] == "单选题"
    assert q["my_answer"] == "B"
    assert q["correct_answer"] == "B"
    assert q["score"] == "12.5"
    assert len(q["options"]) == 2


def test_parse_stu_work_and_repo_diff(tmp_path: Path):
    sw_html = """
    <ul>
      <li data="https://mooc1-api.chaoxing.com/mooc-ans/android/mtaskmsgspecial?taskrefId=999001&courseId=101&clazzId=202&enc_task=abc">
        <div aria-label="作业名称4.1 同步电机（客观题）作业状态未提交所属课程电机学剩余剩余27小时">
          <p>4.1 同步电机（客观题）</p>
        </div>
      </li>
      <li data="https://mooc1-api.chaoxing.com/mooc-ans/android/mtaskmsgspecial?taskrefId=999002&courseId=101&clazzId=202&enc_task=def">
        <div aria-label="作业名称3.2 异步起动（客观题）作业状态已完成所属课程电机学">
          <p>3.2 异步起动（客观题）</p>
        </div>
      </li>
    </ul>
    """
    parsed = parse_stu_work_list(sw_html)
    assert parsed["recognized"] is True
    assert len(parsed["items"]) == 2
    assert parsed["items"][0]["taskref_id"] == "999001"
    assert parsed["items"][0]["status"] == "unsubmitted"

    repo = tmp_path / "repo"
    hw_dir = repo / "课程总览" / "电机学" / "作业"
    hw_dir.mkdir(parents=True)
    (hw_dir / "3.2异步起动.md").write_text(
        "---\nname: 3.2 异步起动（客观题）\ndate: 2026-12-03\n---\n# 3.2 异步起动\ntaskrefId: 999002\n",
        encoding="utf-8",
    )
    repo_hws = scan_repo_homeworks(repo)
    items = [parse_chaoxing_item(it) for it in parsed["items"]]
    results, repo_only = diff_homeworks(items, repo_hws)
    assert not repo_only
    states = {r.item.taskref_id: r.state for r in results}
    assert states["999001"] == "MISSING"
    assert states["999002"] == "COVERED"


def test_parse_activities_schedule_ics_and_pan():
    acts = parse_activities_json(
        {
            "result": 1,
            "data": {
                "activeList": [
                    {"id": 1001, "type": 35, "nameOne": "实验分组任务", "status": 1},
                    {"id": 1002, "type": 42, "nameOne": "随堂测验", "status": 2},
                ]
            },
        }
    )
    assert len(acts["activities"]) == 2
    assert acts["activities"][0]["type_name"] == "分组任务"

    gt = parse_group_task_html(
        "<html><head><title>学生收到分组任务</title></head><body>第4组\n<div class='task-content'><p>提交PDF报告</p></div></body></html>",
        "https://mobilelearn.chaoxing.com/page/renwuNew/stu/taskDetailStuForAnswer_new",
    )
    assert gt["recognized"] is True
    assert gt["group_name"] == "第4组"
    assert "提交PDF报告" in gt["description"]

    qz = parse_inclass_quiz_json(
        {
            "result": 1,
            "data": {
                "name": "课堂测验1",
                "questionlist": [
                    {
                        "id": 55,
                        "type": 0,
                        "content": "<p>题干</p>",
                        "options": '[{"name":"A","content":"<p>对</p>"}]',
                        "studentAnswer": "A",
                        "rightAnswer": "A",
                        "score": "5",
                    }
                ],
            },
        }
    )
    assert qz["question_count"] == 1
    assert qz["questions"][0]["options"][0]["text"] == "对"

    sch = parse_schedule_json(
        {
            "result": 1,
            "data": {
                "curriculum": {
                    "currentWeek": 14,
                    "firstWeekDateReal": 1789315200000,
                    "lessonTimeConfigArray": ["8:00-8:50", "9:00-9:50"],
                },
                "lessonArray": [
                    {
                        "lessonId": "L1",
                        "name": "电机学",
                        "teacherName": "彭老师",
                        "location": "博学楼",
                        "dayOfWeek": 4,
                        "beginNumber": 1,
                        "length": 2,
                        "weeks": "14",
                    }
                ],
            },
        }
    )
    assert sch["lesson_count"] if "lesson_count" in sch else len(sch["lessons"]) == 1
    ics = render_schedule_ics(sch["lessons"], sch["curriculum"])
    assert "BEGIN:VCALENDAR" in ics and "SUMMARY:电机学" in ics

    pan = parse_pan_files_json(
        {"list": [{"id": "1", "isfile": True, "name": "笔记.pdf", "filesize": 1024}]}
    )
    assert pan["items"][0]["kind"] == "file"


def test_parse_examlist_status3_and_client_fallbacks(tmp_path: Path):
    ex = parse_exams_list(
        '<table><tr class="dataTr"><td>1</td><td>期中测试</td><td>2026-11-13 10:00</td><td>80</td><td>-</td><td>已批阅</td><td>查看</td><td>88</td><td>在线</td></tr></table>',
        "https://mooc1-api.chaoxing.com/exam-ans/exam/test/examcode/examlist?status=3",
    )
    assert ex["recognized"] is True
    assert ex["exams"][0]["title"] == "期中测试"
    assert ex["exams"][0]["score"] == "88"

    cookie_file = tmp_path / "cookies.json"
    cookie_file.write_text(
        '[{"name":"_uid","value":"123","domain":".chaoxing.com"}]',
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "backclazzdata" in u:
            return httpx.Response(
                200,
                json={
                    "channelList": [
                        {
                            "content": {
                                "id": 200,
                                "cpi": 300,
                                "course": {
                                    "data": [{"id": 100, "name": "电机学", "teacherfactor": "彭"}]
                                },
                            }
                        }
                    ]
                },
            )
        if "getNoticeList" in u:
            return httpx.Response(
                200,
                json={
                    "result": 1,
                    "notices": {"list": [{"title": "电机学实验通知", "content": "12.25机房", "createrName": "浦"}]},
                },
            )
        return httpx.Response(404)

    async def run():
        client = ChaoxingClient(
            Settings(cookie_file=cookie_file, request_delay_ms=0),
            transport=httpx.MockTransport(handler),
        )
        try:
            res = await client.list_course_notices("100", "200")
            assert res["scope"] == "course_fallback_global"
            assert res["notice_count"] == 1
        finally:
            await client.aclose()

    asyncio.run(run())


def test_cli_doctor_offline(tmp_path: Path, capsys):
    rc = run_cli(
        ["doctor"],
        settings=Settings(cookie_file=tmp_path / "missing.json", download_dir=tmp_path / "dl"),
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "chaoxing_mcp" in out
