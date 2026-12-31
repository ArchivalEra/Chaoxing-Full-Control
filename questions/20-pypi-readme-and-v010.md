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
          "import pathlib, tomllib, sys; py = tomllib.load(open('pyproject.toml','rb'))['project']; init_txt = pathlib.Path('src/chaoxing_fc/__init__.py').read_text(encoding='utf-8'); ok = py['version'] == '0.1.0' and py['readme'] == 'PYPI.md' and pathlib.Path('PYPI.md').is_file() and '__version__ = \"0.1.0\"' in init_txt; sys.exit(0 if ok else 1)"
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
          "import pathlib, subprocess, sys, tarfile, tempfile; td = pathlib.Path(tempfile.mkdtemp()); r = subprocess.run(['uv', 'build', '--sdist', '--out-dir', str(td)], capture_output=True, text=True); assert r.returncode == 0, r.stderr; sd = list(td.glob('*.tar.gz'))[0]; names = tarfile.open(sd).getnames(); assert any(n.endswith('/PYPI.md') for n in names), names"
        ]
      }
    ]
  }
}
```

# Q20: 新增纯中文极简 `PYPI.md` 并将首次发版版本对齐至 `0.1.0`

## 立案背景
用户确定首次发版包名 `chaoxing-fc`、版本号 `0.1.0`，且 PyPI 详情页与 Release 说明采用纯中文极简指路文案（不扰动 GitHub 双语 `README.md` / `README.zh.md` 与 `check_readme_sync.py`）。

## 验收标准
- 新增 `PYPI.md`（纯中文极简文案 + 仓库链接 + 许可与免责声明）。
- `pyproject.toml` 设置 `version = "0.1.0"`、`readme = "PYPI.md"`，并将 `"PYPI.md"` 加入 `[tool.hatch.build.targets.sdist] only-include`。
- 同步 `src/chaoxing_fc/__init__.py`（`__version__ = "0.1.0"`）与 `licenses.json`（`version` 与 `source` tag → `0.1.0` / `v0.1.0`）。
- 同步 `.github/workflows/release.yml` Release 说明为同样极简中文指路风格（附 `uvx` 一行命令）。
