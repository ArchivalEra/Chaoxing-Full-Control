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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import asyncio, json, pathlib, tempfile, httpx; from chaoxing_fc.client import ChaoxingClient; from chaoxing_fc.config import Settings; td = pathlib.Path(tempfile.mkdtemp()); cf = td / 'c.json'; cf.write_text(json.dumps([{'name':'s','value':'v','domain':'.chaoxing.com','path':'/'}])); h = lambda r: httpx.Response(200, json={'channelList':[{'content':{'id':20,'cpi':30,'state':0,'roletype':3,'course':{'data':[{'id':10,'name':'电机学'}]}}}]}) if 'backclazzdata' in r.url.path else (httpx.Response(200, text='<input type=\\\"hidden\\\" name=\\\"examEnc\\\" value=\\\"e1\\\">') if 'studentcourse' in r.url.path else httpx.Response(200, text='<div class=\\\"bottomList\\\"><ul><li data=\\\"/exam/view?examId=77\\\"><p class=\\\"title\\\">期中考试</p><span class=\\\"status\\\">未开始</span></li></ul></div>')); res = asyncio.run(ChaoxingClient(Settings(cookie_file=cf, download_dir=td, request_delay_ms=0), httpx.MockTransport(h)).list_course_exams('10', '20')); it = res['items'][0]; assert it['course_id'] == '10' and it['clazz_id'] == '20' and 'class_id' not in it and it['score'] is None, it\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q13: `exams` 条目字段对齐（`course_id`、`clazz_id`、`score`）

## 立案背景
实机复测 `chaoxing-fc exams "电机学"` 发现 `items[0]` 存在 3 处与其他命令不一致的细节：
1. `course_id` 为 `""`（而顶层已有 `"249967970"`）；
2. 班级键名为 `class_id`（全仓其他命令统一为 `clazz_id`）；
3. 无得分时 `score` 为 `""`（`works` / `exam` 详情统一为 `null`）。

## 验收标准
- `list_course_exams` 与 `list_all_exams_done` 输出的每条 `items`：
  - `course_id` 不为空（单课场景用课程 `course_id` 回填）；
  - 统一使用 `clazz_id`（移除 `class_id`）；
  - 无得分时 `score` 为 `null`（`None`）。
