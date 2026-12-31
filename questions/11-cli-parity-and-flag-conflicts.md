```json
{
  "status": "resolved",
  "settling": {
    "kind": "command",
    "steps": [
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"from chaoxing_fc.cli import build_parser; p = build_parser(); assert p.parse_args(['materials', 'math', '--class-id', '123', '--max-pages', '200']).class_id == '123'; assert p.parse_args(['deadlines', '--max-courses', '50']).max_courses == 50; assert p.parse_args(['works', 'math', '--class-id', '456']).class_id == '456'; assert p.parse_args(['exams', 'math', '--class-id', '789']).class_id == '789'; assert p.parse_args(['chapters', 'math', '--class-id', '101']).class_id == '101'\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import asyncio, json, pathlib, tempfile, httpx; from chaoxing_fc.client import ChaoxingClient; from chaoxing_fc.config import Settings; td = pathlib.Path(tempfile.mkdtemp()); cf = td / 'c.json'; cf.write_text(json.dumps([{'name':'s','value':'v','domain':'.chaoxing.com','path':'/'}])); h = lambda r: httpx.Response(200, json={'channelList':[{'content':{'id':20,'cpi':30,'state':0,'roletype':3,'course':{'data':[{'id':10,'name':'数学'}]}}}]}) if 'backclazzdata' in r.url.path else httpx.Response(200, text='<li data=\\\"/work/do?taskrefId=1&courseId=10&clazzId=20\\\"><p>作业1</p><span aria-label=\\\"作业状态未提交所属课程数学剩余2天\\\"></span></li><li data=\\\"/work/do?taskrefId=2&courseId=10&clazzId=20\\\"><p>作业2</p><span aria-label=\\\"作业状态已完成所属课程数学\\\"></span></li>'); c = ChaoxingClient(Settings(cookie_file=cf, download_dir=td, request_delay_ms=0), httpx.MockTransport(h)); r_all = asyncio.run(c.list_all_homeworks(status='all')); r_p = asyncio.run(c.list_all_homeworks(status='pending')); assert len(r_all['items']) == 2 and len(r_p['items']) == 1 and r_p['items'][0]['work_id'] == '1', (r_all, r_p)\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"from datetime import datetime; from chaoxing_fc.fetchers.works import _collect_deadline_entries; from chaoxing_fc.parsers.parsing import CHINA_TZ; now = datetime(2026, 12, 31, 10, 0, tzinfo=CHINA_TZ); cutoff = datetime(2027, 1, 14, 10, 0, tzinfo=CHINA_TZ); items, undated = [], []; _collect_deadline_entries([{'exam_id':'e1','title':'期末','status':'unsubmitted','deadline':'2027-01-05 10:00','deadline_iso':'2027-01-05T10:00:00+08:00'}], 'exam', 'exam_id', {'course_id':'1','clazz_id':'2','name':'数学'}, now, cutoff, items, undated); assert items and items[0]['deadline_state'] == 'dated', items\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import io, json, tempfile, pathlib; from unittest.mock import patch; from chaoxing_fc.cli import run_cli; from chaoxing_fc.config import Settings; td = pathlib.Path(tempfile.mkdtemp()); s = Settings(cookie_file=td / 'c.json', download_dir=td / 'dl')\\nfor argv in (['exams','math','--done'], ['activities','math','--active-id','1','--type','2'], ['topics','math','--topic-uuid','abc','-q','k'], ['chapters','math','--files','--quizzes'], ['materials','math','--folder-id','99','-q','pdf']):\\n    with patch('sys.stderr', new_callable=io.StringIO) as err, patch('sys.stdout', new_callable=io.StringIO) as out:\\n        rc = run_cli(argv, s)\\n        assert rc == 2 and out.getvalue() == '' and json.loads(err.getvalue())['error_code'] == 'INVALID_INPUT', (argv, rc, out.getvalue(), err.getvalue())\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q11: CLI 参数完整度、全局 `works --status`、考试 `deadline_state` 与冲突拦截

## 立案背景
三路审查发现以下 P0 能力缺口与静默吞参数问题：
1. 全部课程命令缺失 `--class-id`，导致 `AMBIGUOUS_COURSE` 提示「指定 `clazz_id`」无法通过 CLI 执行。
2. `deadlines` 缺 `--max-courses`，`materials` 缺 `--max-pages`，且 `find_course_materials` 递归模式静默丢弃 `links`。
3. 全局 `works --status all` / `--status pending` 走原始子串匹配，静默返回 `items: []`。
4. `deadlines` 里考试条目因 `parse_exams_list` 未填 `deadline_state`，即使有 `deadline_iso` 也恒为 `"unknown"`。
5. `exams <course> --done`、`activities --active-id --type`、`topics --topic-uuid -q/--page/--page-size`、`chapters --files --quizzes`、`materials --folder-id <id> -q` 等组合静默丢参数。

## 验收标准
- 所有课程级 CLI 命令支持 `--class-id` 透传至 `resolve_course`。
- `deadlines` 支持 `--max-courses`（1–100）；`materials` 支持 `--max-pages`（1–500）且递归模式保留 `links`。
- 全局 `works --status` 正确支持 `all`/`pending` 及合法状态白名单。
- `deadlines` 考试条目正确计算 `deadline_state`（`"dated"`/`"expired"`/`"no_deadline"`/`"unknown"`）。
- 上述冲突/无效组合直接返回 exit `2` + stderr JSON `INVALID_INPUT`，不再静默吞参数。
