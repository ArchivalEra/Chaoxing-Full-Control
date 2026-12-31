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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; env = {**os.environ, 'PYTHONIOENCODING': 'ascii'}; r = subprocess.run([exe, '-m', 'chaoxing_fc', '--help'], capture_output=True, text=True, encoding='utf-8', env=env); sys.exit(0 if (r.returncode == 0 and 'materials' in r.stdout and 'works' in r.stdout) else 1)"
        ]
      }
    ]
  }
}
```

# Q23: 修复 Windows `cp1252`/非 UTF-8 控制台打印中文 `--help` 崩溃

## 立案背景
GitHub Actions `CI` 在 `windows-latest`（Python 3.11）上唯一失败用例为 `test_python_module_help_and_stderr_json_auth_exit`：管道默认编码为 `cp1252`，`argparse.print_help()` 输出中文帮助文本直接抛 `UnicodeEncodeError`。

## 验收标准
- `src/chaoxing_fc/cli.py` `main()` 启动时对 `sys.stdout` / `sys.stderr` 安全执行 `reconfigure(encoding="utf-8", errors="replace")`。
- `tests/test_cli_parity.py` 中 `subprocess.run(..., text=True)` 显式指定 `encoding="utf-8"`。
- 在 `PYTHONIOENCODING=ascii` 模拟非 UTF-8 环境下执行 `python -m chaoxing_fc --help` 正常退出 `0` 且完整输出帮助文本。
