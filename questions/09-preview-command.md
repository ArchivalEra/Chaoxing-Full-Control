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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; r = subprocess.run([exe, '-m', 'chaoxing_fc', 'preview', '--help'], capture_output=True, text=True); sys.exit(0 if (r.returncode == 0 and 'object_id' in r.stdout) else 1)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import asyncio, json, pathlib, tempfile, httpx; from chaoxing_fc.client import ChaoxingClient; from chaoxing_fc.config import Settings; td = pathlib.Path(tempfile.mkdtemp()); cf = td / 'c.json'; cf.write_text(json.dumps([{'name':'s','value':'v','domain':'.chaoxing.com','path':'/'}])); seen = []; h = lambda r: (seen.append(r.headers.get('referer','')), httpx.Response(200, json={'objectid':'oid123','filename':'ans.pdf','status':'success','pagenum':8,'length':1024,'http':'https://cs.cldisk.com/read/oid123?enc=sec&tok=1','thumb':'https://s3.cldisk.com/sv/thumb/?sign=abc','download':'https://d0.cldisk.com/download/oid123?fn=x&enc=s','pdf':'https://s3.cldisk.com/sv/a.pdf?tok=z','key':'secret_key','crc':'secret_crc'}))[1]; res = asyncio.run(ChaoxingClient(Settings(cookie_file=cf, download_dir=td, request_delay_ms=0), httpx.MockTransport(h)).preview_object('object:oid123')); assert seen and 'ananas/modules/pdf' in seen[0], seen; assert res['object_id'] == 'oid123' and res['filename'] == 'ans.pdf' and res['page_count'] == 8 and res['size_bytes'] == 1024 and res['status'] == 'success', res; assert res['viewer_url'] == 'https://cs.cldisk.com/read/oid123' and res['thumb_url'] == 'https://s3.cldisk.com/sv/thumb/', res; assert all(k not in res for k in ('download','pdf','key','crc')), res; s = json.dumps(res, ensure_ascii=False); assert all(bad not in s for bad in ('enc=', 'sign=', 'tok=', 'download', 'd0.cldisk.com', 'secret_key', 'secret_crc')), s\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q09: 新增只读 `preview <object_id>` 预览命令（剥离签名参数）

## 立案背景
对于老师设置了 `isdown="0"` 的资料（如《工程数学练习卷参考答案.pdf》），课程资料页不给下载链接，但学生仍可在官方预览器（`ueditorupload/read` → `/ananas/modules/pdf/index.html` → `/ananas/status/<object_id>`）正常在线浏览。`chaoxing-fc` 此前只有 `download` 和 `inspect`，缺少对应的只读 `preview` 能力。

## 验收标准
1. **新增 `chaoxing-fc preview <object_id>`**（兼容 `object:<id>` 前缀）。
2. 带官方预览器 `Referer` 只读请求 `/ananas/status/<object_id>`，返回紧凑单行 JSON：
   - `object_id`、`filename`、`status`、`page_count`、`size_bytes`、`preview_url`（`ueditorupload/read?objectId=<id>`）、`viewer_url`、`thumb_url`。
3. **剥离所有查询/签名参数**：`viewer_url` 与 `thumb_url` 剥掉 query 字符串（无 `enc=`/`sign=`/`tok=` 等），且不返回 `download`、`pdf`、`key`、`crc` 等非预览字段。
4. **同步更新**：`FACTS.json` 的 `cli_subcommands` 从 `21` 更新至 `22`，并补充单元测试。
