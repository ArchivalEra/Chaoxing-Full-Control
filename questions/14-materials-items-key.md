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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import asyncio, json, pathlib, tempfile, httpx; from chaoxing_fc.client import ChaoxingClient; from chaoxing_fc.config import Settings; td = pathlib.Path(tempfile.mkdtemp()); cf = td / 'c.json'; cf.write_text(json.dumps([{'name':'s','value':'v','domain':'.chaoxing.com','path':'/'}])); mat_html = '<input type=\\\"hidden\\\" id=\\\"dataId\\\" value=\\\"0\\\"><input type=\\\"hidden\\\" id=\\\"totalPages\\\" value=\\\"1\\\"><tr id=\\\"101\\\" type=\\\"pdf\\\" dataname=\\\"a.pdf\\\" objectid=\\\"o1\\\" isdown=\\\"1\\\"><td></td><td></td><td></td><td>1MB</td><td class=\\\"dataBody_time_stu\\\">12-30 20:38</td></tr>'; h = lambda r: httpx.Response(200, json={'channelList':[{'content':{'id':20,'cpi':30,'state':0,'roletype':3,'course':{'data':[{'id':10,'name':'数学'}]}}}]}) if 'backclazzdata' in r.url.path else (httpx.Response(200, text='<input type=\\\"hidden\\\" id=\\\"courseid\\\" value=\\\"10\\\">') if 'studentcourse' in r.url.path else httpx.Response(200, text=mat_html)); res = asyncio.run(ChaoxingClient(Settings(cookie_file=cf, download_dir=td, request_delay_ms=0), httpx.MockTransport(h)).list_course_materials('10', '20', folder_id='0', page=1)); assert 'items' in res and 'files' not in res and len(res['items']) == 1, res\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q14: `materials` 单页模式统一返回 `items`

## 立案背景
`chaoxing-fc materials` 在默认递归模式返回 `items`，但在单页模式（`--folder-id` / `--page` / `--max-depth 0`）仍返回旧键名 `files`，导致同一条命令出现两种顶层列表键名，违背 `Q03` 全仓统一 `items` 的约定。

## 验收标准
- `list_course_materials`（以及 `inspect_page` 命中资料页时）对外返回 `items` 而非 `files`。
- 同步更新相关单测与帮助文案（若有引用旧键名 `files`）。
