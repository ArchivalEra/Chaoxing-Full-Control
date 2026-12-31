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
          "import pathlib, sys; p = pathlib.Path('.github/workflows/release.yml'); ok = p.is_file() and all(k in p.read_text(encoding='utf-8') for k in ('tags: [\"v*\"]', 'verify:', 'github-release:', 'pypi-publish:', 'git clone --no-checkout', 'trust.py --verify-seal', 'harness.py --run-all', 'check_license_version.py', 'attest-build-provenance', 'gh-action-pypi-publish', 'environment: pypi', 'THIRD-PARTY-NOTICES.md')); sys.exit(0 if ok else 1)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import pathlib, subprocess, sys, tempfile, zipfile; td = pathlib.Path(tempfile.mkdtemp()); r = subprocess.run(['uv', 'build', '--wheel', '--out-dir', str(td)], capture_output=True, text=True); assert r.returncode == 0, r.stderr; whls = list(td.glob('*.whl')); assert whls, 'no wheel'; names = zipfile.ZipFile(whls[0]).namelist(); assert any(n.endswith('dist-info/licenses/LICENSE') for n in names) and any(n.endswith('dist-info/licenses/THIRD-PARTY-NOTICES.md') for n in names), names"
        ]
      }
    ]
  }
}
```

# Q17: 对齐 `shirone-reader` 建立 SHA-256 兼容的 Release 工作流

## 立案背景
对齐隔壁独立仓 `shirone-reader/.github/workflows/release.yml` 的三段式发布流（`verify` → `github-release` → publish），并适配本仓的两处客观约束：
1. 本仓 Git 对象格式为 `sha256`，checkout 需沿用 `ci.yml` 的 `git clone --no-checkout` 兼容写法。
2. 实测当前 `uv build` 生成的 `.whl` 仅含 `LICENSE`，**漏打了 `THIRD-PARTY-NOTICES.md`**（违反 MIT 上游随包附带声明的要求）。

## 验收标准
- 新增 `.github/workflows/release.yml`（触发：`tags: ["v*"]`）：
  - `verify`：SHA-256 兼容 checkout、核对 tag 与 `pyproject.toml` `[project].version` 一致、安装 `cryptography` 并跑 `trust.py --verify-seal` + `harness.py --run-all` + `check_license_version.py` + `ruff` + `pytest`、`uv build --out-dir dist-pkg` 并断言 `.whl` 同时包含 `LICENSE` 与 `THIRD-PARTY-NOTICES.md`、上传产物。
  - `github-release`：OIDC 构建来源证明（`actions/attest-build-provenance`）、生成 `.sha256` 校验文件、幂等创建 GitHub Release 并附 `uvx`/`pipx`/直链安装说明。
  - `pypi-publish`：依赖 `verify` 与 `github-release`，配置 `environment: pypi`（人工放行闸门，对等 `shirone-reader` 的 `npm stage`）与 OIDC Trusted Publishing（`pypa/gh-action-pypi-publish@release/v1`，免长期 Token）。
- `pyproject.toml` 增加 `license-files = ["LICENSE", "THIRD-PARTY-NOTICES.md"]`，确保 wheel 内 `.dist-info/licenses/` 同时包含两者。
- `.gitignore` 白名单放行 `!/.github/workflows/release.yml` 与本单。
