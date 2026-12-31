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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import asyncio, json, tempfile, pathlib, httpx; from chaoxing_fc.client import ChaoxingClient; from chaoxing_fc.config import Settings; td = pathlib.Path(tempfile.mkdtemp()); cf = td / 'c.json'; cf.write_text(json.dumps([{'name':'s','value':'v','domain':'.chaoxing.com','path':'/'}])); att = json.dumps([{'attachmentType':25,'att_web':{'examOrWorkId':59992366,'courseId':267139869,'url':'https://mooc1-api.chaoxing.com/examApi/intoexamorwork?taskrefId=59992366'}}]); h = lambda r: httpx.Response(200, json={'channelList':[{'content':{'id':20,'cpi':30,'state':0,'roletype':3,'course':{'data':[{'id':267139869,'name':'工程数学 A / B 2026-2027'}]}}}]}) if 'backclazzdata' in r.url.path else httpx.Response(200, json={'notices':{'lastGetId':'42','list':[{'uuid':'$CACG$abc-123','tag':'courseId267139869','title':'t','content':'a\\\\r\\\\nb\\\\rc','sendTime':'2026-12-29 10:06:18','attachment':att}]}}); res = asyncio.run((lambda c: (lambda coro: coro)(c.list_course_notices(limit=10)))(ChaoxingClient(Settings(cookie_file=cf, download_dir=td, request_delay_ms=0), httpx.MockTransport(h)))); n = res['items'][0]; assert n['notice_id']=='$CACG$abc-123' and n['course_id']=='267139869' and n['course_name']=='工程数学 A / B 2026-2027' and n['exam_or_work_id']=='59992366' and n['detail_url'].endswith('taskrefId=59992366') and n['content']=='a\\\\nb\\\\nc', n\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; v = subprocess.run([exe, '-c', 'import chaoxing_fc; print(chaoxing_fc.__version__)'], capture_output=True, text=True).stdout.strip(); r1 = subprocess.run([exe, '-m', 'chaoxing_fc', '--version'], capture_output=True, text=True); r2 = subprocess.run([exe, '-m', 'chaoxing_fc', '-V'], capture_output=True, text=True); ok = bool(v) and r1.returncode == 0 and r2.returncode == 0 and r1.stdout.strip() == f'chaoxing-fc {v}' and r2.stdout.strip() == f'chaoxing-fc {v}'; sys.exit(0 if ok else 1)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import asyncio, json, tempfile, pathlib, httpx; from chaoxing_fc.client import ChaoxingClient; from chaoxing_fc.config import Settings; td = pathlib.Path(tempfile.mkdtemp()); cf = td / 'c.json'; cf.write_text(json.dumps([{'name':'s','value':'v','domain':'.chaoxing.com','path':'/'}])); h = lambda r: httpx.Response(200, json={'channelList':[{'content':{'id':20,'cpi':30,'state':0,'roletype':3,'course':{'data':[{'id':10,'name':'工程数学 A / B 2026-2027'}]}}}]}) if 'backclazzdata' in r.url.path else httpx.Response(200, text='<li data=\\\"/work/do?taskrefId=501&courseId=10&clazzId=20&enc=sec\\\"><p>作业8</p><span aria-label=\\\"作业状态未提交所属课程工程数学 A...剩余2天\\\"></span></li>'); res = asyncio.run(ChaoxingClient(Settings(cookie_file=cf, download_dir=td, request_delay_ms=0), httpx.MockTransport(h)).list_all_homeworks()); it = res['items'][0]; assert res['complete'] is False and it['course_name']=='工程数学 A / B 2026-2027' and all(k not in it for k in ('data_url','enc_task','name')), it\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"from chaoxing_fc.parsers.materials import parse_materials; html = '<input type=\\\"hidden\\\" id=\\\"dataId\\\" value=\\\"0\\\"><input type=\\\"hidden\\\" id=\\\"totalPages\\\" value=\\\"1\\\"><tr id=\\\"101\\\" type=\\\"pdf\\\" dataname=\\\"a.pdf\\\" objectid=\\\"o1\\\" isdown=\\\"1\\\"><td></td><td></td><td></td><td>2MB</td><td class=\\\"dataBody_time_stu\\\">12-30  20:38</td></tr>'; f = parse_materials(html, 'https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist?courseid=1&clazzid=2&cpi=3')['files'][0]; assert f['updated_at'] and '  ' not in f['updated_at'] and f['updated_at'].endswith('12-30 20:38'), f\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q06: 实机试用（dogfood）暴露的 4 项回归缺陷补立案

> **补立案说明**：以下 4 项问题在 `7f99d65a` 实机冒烟试用 `chaoxing-fc 0.7.0` 后被直接修复，当时漏掉了 Einfacht「先立案（带可证伪 `settling`）再调查修复」的步骤。本单按补立案方式把 4 项回归判据逐条锁死在 `settling.steps` 中，后续任意提交破坏其中任一项都会被 `zreflect/check_questions.py` 拦停。

## 已修复并锁死防回归的 4 项
1. **全局通知结构与回填**：`notice.chaoxing.com/pc/notice/getNoticeList` 实际返回 `notices.list`（而非 `notices.result`）、稳定 ID 在 `uuid`/`idCode`、`attachment` 为包着 `att_web` 的 JSON 数组、`courseId` 可落在 `tag`（`courseId<digits>`）。修复后 `notice_id`、`course_id`、`course_name`（课程表回填）、`exam_or_work_id`、`detail_url` 均正确解析，`\r\n`/`\r` 归一化为 `\n`。
2. **`--version` / `-V` 支持**：新增 `-V` / `--version` 输出 `chaoxing-fc <__version__>` 并退出码 `0`。
3. **全局 `works` 敏感字段与重复键剥离**：`list_all_homeworks` 返回前剔除含 `enc_task`/`userId` 的 `data_url`、`enc_task` 与重复 `name` 键（保留 `course_name` 回填与 `title`）。
4. **`materials` `updated_at` 空白归一化**：折叠连续空白（如 `"12-30  20:38"` → `"12-30 20:38"`；后续由 Q07 进一步补全为 `YYYY-12-30 20:38`）。

## 经实机核验非 Bug 的 2 项记录
- `工程数学练习卷参考答案.pdf` 的 `downloadable: false` 系上游 HTML 原始属性 `isdown="0"`。
- `工程数学` `作业 7` 列表页 HTML 仅含「已完成 | 智能分析」无得分节点，`score: null` 属实。
