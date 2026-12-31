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
          "import pathlib, subprocess, sys, tarfile, tempfile; td = pathlib.Path(tempfile.mkdtemp()); r = subprocess.run(['uv', 'build', '--sdist', '--out-dir', str(td)], capture_output=True, text=True); assert r.returncode == 0, r.stderr; sdists = list(td.glob('*.tar.gz')); assert sdists, 'no sdist'; t = tarfile.open(sdists[0]); names = t.getnames(); bad = [n for n in names if '/downloads/' in n or '/.chaoxing/' in n or 'cookies.json' in n or 'font_table.json' in n or 'resources_cache.json' in n]; assert not bad, f'leaked in sdist: {bad[:5]}'; assert sdists[0].stat().st_size < 2 * 1024 * 1024, sdists[0].stat().st_size"
        ]
      }
    ]
  }
}
```

# Q19: `pyproject.toml` sdist 严格白名单（严禁打包 `downloads/` 或本地凭据）

## 立案背景
执行 `uv build` 验证 `chaoxing-fc` 改名时发现生成的 `chaoxing_fc-0.7.0.tar.gz` 高达 **20.5 MB**——hatchling 默认忽略了白名单式 `.gitignore`，把本地 `downloads/` 下的课件与导出作业 JSON 全打包进了 sdist（存在严重隐私/版权误传风险）。

## 验收标准
- 在 `pyproject.toml` 配置 `[tool.hatch.build.targets.sdist]` `only-include` 严格白名单（仅含 `src/chaoxing_fc`、`tests`、`LICENSE`、`THIRD-PARTY-NOTICES.md`、`README.md`、`README.zh.md`、`pyproject.toml`、`ruff.toml`）。
- 实跑 `uv build --sdist` 断言：不含 `downloads/`、`.chaoxing/`、`cookies.json`、`font_table.json`、`resources_cache.json`，且体积 `< 2 MB`。
