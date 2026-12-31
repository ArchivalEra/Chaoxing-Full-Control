# AGENTS.md

`Chaoxing-Full-Control` 的工程门禁、真相源与工作流约定。

## 真相源与文档

- **原则与机器判据**：`zreflect/doc.py` `RULES`（及可选 `reflect-local/principles.json`），每次提交由 `zreflect/check_facts_replay.py` 真跑复验。
- **活状态与计数**：[`FACTS.json`](FACTS.json)（查看跑 `python3 zreflect/facts.py show`，引用写 `[[键名]]`）。
- **闸门编排**：`knobs.json` `REFLECT_GATES`（查看跑 `python3 zreflect/harness.py --gates`）。
- **许可契约**：[`licenses.json`](licenses.json)（Static-Contract `l2.1`，`AGPL-3.0-or-later` + MIT 组件声明见 [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md)）。
- **历史踩坑归档**：[`HISTORY.md`](HISTORY.md)。

## 门禁入口

```bash
.venv/bin/pytest -q
.venv/bin/ruff check --config ruff.toml .
python3 tools/check-license-l2.py --selftest && python3 tools/check-license-l2.py --base .
python3 zreflect/harness.py --run-all
```

## 项目不可逾越边界

1. **严格只读**：禁止实现写操作（暂存、交卷、签到、刷课、修改作答）；只读 POST 仅限 `session.py` `READONLY_POST_WHITELIST` 精确路径。
2. **Cookie 与字体隔离**：禁止将账号密码、Cookie、专有 `font-cxsecret` 字体表或下载课件提交进仓库；用户凭据与字体表默认存放在 `.chaoxing/` 或 `~/.config/chaoxing-full-control/`。
3. **发版版本号由用户拍板**：每次准备发版（含预发布与正式版）前必须先询问用户并由用户决定版本号；预演走预发布版本号（如 `rc1`，不走 TestPyPI），正式发版通过 `release.yml` 的 `environment: pypi` 人工放行。
