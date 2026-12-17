# Chaoxing-Full-Control · 超星泛雅学习通只读 MCP / CLI

[![ci](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml/badge.svg)](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml)
[![ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![platform](https://img.shields.io/badge/platform-linux%20%7C%20windows-2A6DB2)
![python](https://img.shields.io/badge/python-3.11+-3776AB)
[![license](https://img.shields.io/badge/License-AGPL%20v3%2B-blue.svg)](LICENSE)

**语言：** [English](README.md) · **简体中文**（`README.zh.md`）

面向**超星 / 泛雅 / 学习通（Chaoxing / Fanya / Xuexitong）**的严格只读个人课程归档与 `font-cxsecret` 无障碍字形解码 MCP 服务及 `--json` CLI 客户端。底层通过 `curl-cffi` 拟态 Chrome 154 TLS/HTTP2 指纹，并提供无浏览器纯 HTTP 的 `chaoxing-diff` 作业比对，不内置 AES 登录密码常量，也不内置专有混淆字形表。与北京世纪超星信息技术发展有限责任公司无隶属或授权关系，不授予第三方课程内容的再分发权。

| 模块 | 职责 | 硬约束边界 |
|---|---|---|
| `browser_transport.py` | `curl_cffi` `impersonate="chrome154"`、HTTP/2、±25% 节流抖动 | 仅限 HTTPS 443 端口 + 域名白名单（`config.py`） |
| `session.py` | 覆盖 `mooc2`、`mooc-ans`、`mobilelearn`、`kb`、`groupweb`、`pan-yz.cldisk.com` 的 Cookie 隔离异步请求 | `is_readonly_post_allowed`（3 个静态 URL + `groupweb` 话题正则）+ `_UNSAFE_EXAM_PATH_RE` / `_UNSAFE_MUTATION_RE` |
| `font_decoder.py` · `repo_diff.py` | 本地 `fontTools` 字形解码 · 纯 HTTP `chaoxing-diff` / `hw-diff` | 仅读取用户本地字体与 `~/.config/chaoxing-full-control/` |
| `zreflect/` · `tools/` | Einfacht 门禁 + Static-Contract `l2.1` + `ruff` + `pytest` | 仓库零凭据（`secrets.json`）；传染性许可契约（`licenses.json`） |

## 使用入口与非目标

使用 Python >= 3.11 执行 `uv sync --extra dev` 后，直接查看 `.venv/bin/chaoxing-fc --help`、`.venv/bin/chaoxing-diff --help` 或 29 个只读 MCP 工具 Schema（源码 `src/chaoxing_mcp/` 复杂度上限 `C901 <= 8`）。Agent 易踩坑约束见 [skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md)。

本项目不实现作业暂存或提交、课堂签到、自动刷课。需要写端能力请移步 [Y-bota/cx-toolkit](https://github.com/Y-bota/cx-toolkit)、[Han-maker-wp/xuexitong-cli-skill](https://github.com/Han-maker-wp/xuexitong-cli-skill) 或 [Coppelia39/chaoxing-sign-cli](https://github.com/Coppelia39/chaoxing-sign-cli)。

## 仓库文件地图

- **Agent 避坑卡**：[skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md) · **配置模板**：[.env.example](.env.example) · [mcp-config.example.json](mcp-config.example.json)
- **状态与门禁**：[STATE.md](STATE.md) · [PRINCIPLES.md](PRINCIPLES.md) · [HISTORY.md](HISTORY.md) · [AGENTS.md](AGENTS.md) · [secrets.json](secrets.json)
- **许可与声明**：[licenses.json](licenses.json) · [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) · [tools/check-license-l2.py](tools/check-license-l2.py)

## 许可证

[AGPL-3.0-or-later](LICENSE)（复用的上游 MIT 版权与许可原文保留于 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)）。
