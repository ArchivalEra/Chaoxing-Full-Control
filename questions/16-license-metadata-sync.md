```json
{
  "status": "resolved",
  "settling": {
    "kind": "command",
    "steps": [
      {
        "argv": [
          "{python}",
          "reflect-local/check_license_version.py",
          "--selftest"
        ]
      },
      {
        "argv": [
          "{python}",
          "reflect-local/check_license_version.py"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import pathlib, sys; txt = pathlib.Path('THIRD-PARTY-NOTICES.md').read_text(encoding='utf-8'); sys.exit(0 if ('src/chaoxing_fc/' in txt and 'src/chaoxing_mcp/' not in txt) else 1)"
        ]
      }
    ]
  }
}
```

# Q16: 对齐许可元数据版本号并新增只读版本一致性检查夹具

## 立案背景
发版前检查发现两处元数据漂移：
1. `pyproject.toml` 已升至 `0.7.0` 且包目录已迁至 `src/chaoxing_fc/`，但 `licenses.json` 仍写着 `0.6.0` / `tag/v0.6.0`。
2. `THIRD-PARTY-NOTICES.md` 仍引用旧路径 `src/chaoxing_mcp/` 与旧名 `chaoxing_mcp`。

## 验收标准
- 对齐 `licenses.json`（顶层 `version`、`chaoxing_full_control` 组件 `version` 与对应 `source` tag）至 `0.7.0`。
- 对齐 `THIRD-PARTY-NOTICES.md` 的路径/包名引用至 `src/chaoxing_fc/` / `chaoxing_fc`。
- 在 `reflect-local/check_license_version.py` 新增**纯只读**检查夹具（仅检查、绝不改写文件）：
  - 对比 `pyproject.toml` `[project].version` 与 `licenses.json` 顶层 `version` 及自身组件 `components.chaoxing_full_control.version`；
  - 若 `source` 含 `/releases/tag/v...`，同步核对 tag 版本一致；
  - 支持 `--selftest`（验证不一致时返回非零退出码）；
  - 接入 `knobs.json` `REFLECT_GATES`。
