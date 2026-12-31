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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; r = subprocess.run([exe, '-m', 'chaoxing_fc', '--nope'], capture_output=True, text=True); import json; ok = r.returncode == 2 and r.stdout == '' and json.loads(r.stderr).get('error_code') == 'INVALID_INPUT'; sys.exit(0 if ok else 1)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import json, os, stat, tempfile, pathlib, subprocess, sys; td = pathlib.Path(tempfile.mkdtemp()); ro = td / 'ro'; ro.mkdir(); os.chmod(ro, stat.S_IRUSR | stat.S_IXUSR); env = {**os.environ, 'CHAOXING_DOWNLOAD_DIR': str(ro)}; r = subprocess.run([sys.executable, '-m', 'chaoxing_fc', 'doctor', '--json'], capture_output=True, text=True, env=env); d = json.loads(r.stdout); os.chmod(ro, stat.S_IRWXU); assert all(k in d for k in ('cookie_missing_recommended', 'max_file_bytes', 'request_delay_ms', 'download_dir_writable')), d; assert (d['download_dir_writable'] is False) if os.geteuid() != 0 else True, d\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"from chaoxing_fc import errors; assert all(hasattr(errors, k) for k in ('UPSTREAM_HTTP_FAIL', 'UPSTREAM_NETWORK_FAIL', 'LOCAL_FS_ERROR', 'ACTIVITY_NOT_FOUND')); import pathlib; dt = pathlib.Path('src/chaoxing_fc/downloader.py').read_text(encoding='utf-8'); assert 'object:<id>' in dt or 'object:' in dt, dt\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import io, json, tempfile, pathlib; from unittest.mock import patch; from chaoxing_fc.cli import run_cli; from chaoxing_fc.config import Settings; from chaoxing_fc.errors import ChaoxingAuthError; td = pathlib.Path(tempfile.mkdtemp()); s = Settings(cookie_file=td / 'c.json', download_dir=td / 'dl'); calls = []\\nasync def fake_dl(self, rid, **kw):\\n    calls.append(rid)\\n    raise ChaoxingAuthError('expired')\\nwith patch('chaoxing_fc.client.ChaoxingClient.download', fake_dl), patch('sys.stderr', new_callable=io.StringIO) as err, patch('sys.stdout', new_callable=io.StringIO) as out:\\n    rc = run_cli(['download', 'r1', 'r2'], s)\\n    assert rc == 3 and len(calls) == 1 and out.getvalue() == '' and json.loads(err.getvalue())['ok'] is False, (rc, calls, out.getvalue(), err.getvalue())\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q10: 错误信封、异常兜底、批量下载鉴权止损与 `doctor` 补齐

## 立案背景
三路只读子代理交叉审查发现以下 P0 合同缺口：
1. `doctor --online`、`_cmd_query`、`_cmd_auth_import`（读文件/stdin 在 `try` 外）、`run_cli`（`Settings()` 非法 env）存在未捕获异常直接吐 Python traceback。
2. `_cmd_login` 吞掉 `ChaoxingAuthError` 压成退出码 `1`、在线校验丢弃调用方 `Settings` 且失败仍退出 `0`。
3. `argparse` 参数错误（退出码 `2`）仍输出纯文本而非 stderr 结构化 JSON。
4. `doctor --json` 漏了旧 `health_check` 的 `cookie_missing_recommended`、`max_file_bytes`、`request_delay_ms`，且 `download_dir_writable` 只判存在未调 `os.access(..., os.W_OK)`。
5. 批量 `download` 在 `ChaoxingAuthError` 时不中断、返回退出码 `1` 而非 `3`；且去重后只剩 1 个目标时会静默从批量信封切回单文件信封。
6. `_cmd_query` 与批量 `_q_download` 把 HTTP/网络错误全压成 `PARSE_FAILED`，`OSError` 变 `CHAOXING_ERROR` / 未声明的 `LOCAL_FS_ERROR`；`get_activity_detail` 找不到活动误报 `COURSE_NOT_FOUND`；`RESOURCE_EXPIRED` 提示漏写 `object:` 前缀。

## 约束与验收标准
- 不违背 `Q02`（不重新引入被禁的 `NETWORK_ERROR` / `HTTP_ERROR` / `IO_ERROR` 常量名），在 `errors.py` 统一声明 `UPSTREAM_HTTP_FAIL`、`UPSTREAM_NETWORK_FAIL`、`LOCAL_FS_ERROR`、`ACTIVITY_NOT_FOUND`。
- 全部 `ChaoxingError` / `httpx` / `OSError` / `ValueError` / 意外 `Exception` 及 `argparse` 参数错误均返回空 `stdout` + 单行 JSON `stderr` + 准确退出码（`1`/`2`/`3`）。
- 批量 `download` 遇 `ChaoxingAuthError` 立即止损并退出 `3`；`RESOURCE_EXPIRED` 提示写明 `object:<id>`。
- `doctor --json` 补齐 `cookie_missing_recommended`、`max_file_bytes`、`request_delay_ms` 与真实 `os.access` 可写检查。
