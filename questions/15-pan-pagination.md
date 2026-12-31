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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"from chaoxing_fc.cli import build_parser; a = build_parser().parse_args(['pan']); assert a.page == 1 and a.size == 10, a; b = build_parser().parse_args(['pan', 'f1', '--page', '2', '--size', '25']); assert b.folder_id == 'f1' and b.page == 2 and b.size == 25, b\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import asyncio, json, pathlib, tempfile, httpx; from chaoxing_fc.client import ChaoxingClient; from chaoxing_fc.config import Settings; td = pathlib.Path(tempfile.mkdtemp()); cf = td / 'c.json'; cf.write_text(json.dumps([{'name':'s','value':'v','domain':'.chaoxing.com','path':'/'}])); seen = []; idx_html = '<script>const encstr = \\\"abcdef\\\"; const rootdir = \\\"0\\\"; const currentPuid = \\\"42\\\";</script>'; h = lambda r: httpx.Response(200, text=idx_html) if 'pcuserpan/index' in r.url.path else (seen.append(dict(r.url.params)), httpx.Response(200, json={'list': [{'id': str(i), 'name': f'f{i}', 'isfile': True} for i in range(10)], 'totalCount': 25}))[1]; res = asyncio.run(ChaoxingClient(Settings(cookie_file=cf, download_dir=td, request_delay_ms=0), httpx.MockTransport(h)).list_pan_files('folder1', page=2, size=10)); assert seen and seen[0].get('page') == '2' and seen[0].get('size') == '10', seen; assert res['page'] == 2 and res['size'] == 10 and res['total'] == 25 and res['has_more'] is True and len(res['items']) == 10, res\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q15: `pan` 分页参数（默认 `--page 1 --size 10` 省 token）

## 立案背景
`chaoxing-fc pan` 此前硬编码 `page="1", size="100"`，既不支持翻页，默认 100 条也偏浪费 token。

## 验收标准
- `chaoxing-fc pan [folder_id] [--page N] [--size M]`：默认 `page=1`、`size=10`（校验 `page >= 1`、`1 <= size <= 100`，越界返回 `INVALID_INPUT`）。
- 透传 `page`/`size` 至超星个人云盘接口；输出包含 `page`、`size`、`has_more`（以及可得的 `total`）。
