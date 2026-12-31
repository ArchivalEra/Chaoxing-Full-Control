```json
{
  "status": "resolved",
  "settling": {
    "kind": "command",
    "steps": [
      {
        "argv": [
          "python3",
          "-c",
          "import os, sys; ok = os.path.isdir('src/chaoxing_fc') and not os.path.exists('src/chaoxing_mcp') and not os.path.exists('src/chaoxing_files') and os.path.isfile('src/chaoxing_fc/__main__.py') and all(os.path.isfile(f'src/chaoxing_fc/fetchers/{m}.py') for m in ('courses','chapters','works','extras')); sys.exit(0 if ok else 1)"
        ]
      },
      {
        "argv": [
          "python3",
          "-c",
          "import pathlib, sys; bad = [str(p) for p in pathlib.Path('src/chaoxing_fc').rglob('*.py') if any(k in p.read_text(encoding='utf-8') for k in ('ProgressCallback','NETWORK_ERROR','HTTP_ERROR','IO_ERROR','def parse_cookie_text('))]; sys.exit(1 if bad else 0)"
        ]
      }
    ]
  }
}
```

# Q02: 包清洗为 `src/chaoxing_fc/`、去死代码与简化扫码窗口

## 决策范围
- 重命名 `src/chaoxing_mcp/` → `src/chaoxing_fc/`，彻底删除 `src/chaoxing_files/` 兼容壳（及 `tests/test_files.py` 中的 `test_compat_shim_exports`）。
- 删除死代码与假抽象：
  - `ProgressCallback` / `_report()`（MCP 遗留，生产 0 调用方）
  - `errors.py` 中 3 个零引用常量（`NETWORK_ERROR`、`HTTP_ERROR`、`IO_ERROR`）
  - `auth.py` 死函数 `parse_cookie_text`
  - `parsers/__init__.py` 纯 re-export 桶文件
  - `client.py` 中 8 个 1:1 透传 shim（`settings`/`resources`/`http`/`aclose`/`validate_url`/`load_cookies`/`register`/`get_page`）
  - `pyproject.toml` 中与 `ruff.toml` 冲突的 `[tool.ruff]` 死配置
  - `tests/test_cli_parity.py` 末尾纯 `AsyncMock` 凑数接线测试（保留 `resources_cache` 真行为测试）
- **保持克制，不引入假抽象**：不建 `models.py` dataclasses、不包 `ReadOnlyFetcher` / `transport.py`、不建 `storage.py`、不建 `fetchers/search.py`、不建 `parsers/common.py`。
- **保持现有门禁**：`ruff.toml` 维持 `max-complexity = 8`；`tools/check-license-l2.py` 保持原样（任何减重交给上游 `static-contract`）。
- **结构合并与拆分**：
  - `client.py`（2,144 行）拆为 4 个深 fetcher：`fetchers/courses.py`、`fetchers/chapters.py`、`fetchers/works.py`、`fetchers/extras.py`。
  - 新增 3 行 `src/chaoxing_fc/__main__.py` 支持 `python -m chaoxing_fc`。
  - 将 `_CHINA_TZ`、`_strip_html` 收进 `parsers/parsing.py`；域名判定收进 `config.py`；4 处原子写抽为一个 `atomic_write` 工具函数；合并 `post_readonly_json`/`text` 前缀、5 处 `_register_*_attachments`、`_resolve_course` 及 `assignment`/`exam` 详情组装。
- **`auth.py` 扫码 UI 瘦身**：移除 ~200 行手写 PNG chunk/Paeth 解码器，改用标准库 `tkinter` 8.6 `PhotoImage(file=...)` 持久窗口（或 `xdg-open`/`open`/`startfile` 兜底）；无图形 SSH 终端直接打印临时 PNG 路径并提示扫码。
