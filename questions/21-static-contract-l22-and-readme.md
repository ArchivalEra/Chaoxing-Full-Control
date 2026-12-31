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
          "import json, pathlib, sys; lic = json.loads(pathlib.Path('licenses.json').read_text(encoding='utf-8')); ck = pathlib.Path('tools/check-license-l2.py').read_text(encoding='utf-8'); ok = lic.get('schema') == 'l2.2' and 'SCHEMA_ID = \"l2.2\"' in ck and '64' in ck; sys.exit(0 if ok else 1)"
        ]
      },
      {
        "argv": [
          "{python}",
          "tools/check-license-l2.py",
          "--selftest"
        ]
      },
      {
        "argv": [
          "{python}",
          "tools/check-license-l2.py",
          "--base",
          "."
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import pathlib, sys; r1 = pathlib.Path('README.md').read_text(encoding='utf-8'); r2 = pathlib.Path('README.zh.md').read_text(encoding='utf-8'); ag = pathlib.Path('AGENTS.md').read_text(encoding='utf-8'); ok = all('l2.2' in t and 'l2.1' not in t for t in (r1, r2, ag)) and 'uvx chaoxing-fc' in r1 and 'uvx chaoxing-fc' in r2; sys.exit(0 if ok else 1)"
        ]
      }
    ]
  }
}
```

# Q21: 升级 Static-Contract 至 `l2.2`（支持 SHA-256）并修复 `README*.md` / `AGENTS.md`

## 立案背景
1. 本仓 Git 对象格式为 `sha256`，而 `tools/check-license-l2.py` 与 `licenses.json` 仍停留在旧版 `l2.1`（`--profile rolling` 仅认 40 位 SHA-1）；上游 `Static-Contract`（`2a722d1`）已发布 `l2.2` 支持 64 位 SHA-256 commit URL。
2. `README.md`、`README.zh.md`、`AGENTS.md` 仍写着 `l2.1`，且两份 README 缺少 `uvx chaoxing-fc` 安装/快速上手、`PYPI.md` 及新增 `reflect-local/` 闸门条目。

## 验收标准
- 同步上游 `Static-Contract` `2a722d1` 的 `tools/check-license-l2.py` 至本仓，并将 `licenses.json` `schema` 升至 `"l2.2"`。
- `tools/check-license-l2.py --selftest` 与 `--base .` 均零失败。
- 更新 `AGENTS.md`、`README.md`、`README.zh.md`：移除陈旧 `l2.1` 改为 `l2.2`，补上 `uvx chaoxing-fc` 快速上手与现行文件地图（双语同步、无裸数字）。
