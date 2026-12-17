# Chaoxing-Full-Control

[![ci](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml/badge.svg)](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml)
[![ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![platform](https://img.shields.io/badge/platform-linux%20%7C%20windows-2A6DB2)
![python](https://img.shields.io/badge/python-3.11+-3776AB)
[![license](https://img.shields.io/badge/License-AGPL%20v3%2B-blue.svg)](LICENSE)

**Languages:** **English** (`README.md`) · [简体中文](README.zh.md)

Strictly read-only MCP server and `--json` CLI client for **Chaoxing / Fanya / Xuexitong (超星 / 泛雅 / 学习通)** personal course archival and `font-cxsecret` accessibility decoding. Uses `curl-cffi` Chrome 154 TLS/HTTP2 impersonation and pure-HTTP `chaoxing-diff` homework synchronization without launching headless browsers, hardcoded AES credentials, or bundled proprietary font tables. Unaffiliated with Beijing Century Chaoxing Information Technology Co., Ltd.; grants no license over third-party courseware.

| Module | Function | Hard Boundary |
|---|---|---|
| `browser_transport.py` | `curl_cffi` `impersonate="chrome154"`, HTTP/2, ±25% jitter | HTTPS port 443 + domain allowlist (`config.py`) |
| `session.py` | Cookie-isolated async requests across `mooc2`, `mooc-ans`, `mobilelearn`, `kb`, `groupweb`, `pan-yz.cldisk.com` | `is_readonly_post_allowed` (3 static URLs + `groupweb` topic regex) + `_UNSAFE_EXAM_PATH_RE` / `_UNSAFE_MUTATION_RE` |
| `font_decoder.py` · `repo_diff.py` | Local `fontTools` glyph decoding · pure-HTTP `chaoxing-diff` / `hw-diff` | User-supplied TTF/TTC & `~/.config/chaoxing-full-control/` only |
| `zreflect/` · `tools/` | Einfacht gates + Static-Contract `l2.1` + `ruff` + `pytest` | Zero secrets in git (`secrets.json`); copyleft lock (`licenses.json`) |

## Usage & non-goals

Run `uv sync --extra dev` (Python >= 3.11), then inspect `.venv/bin/chaoxing-fc --help`, `.venv/bin/chaoxing-diff --help`, or the 29 read-only MCP tool schemas directly (`src/chaoxing_mcp/`, complexity capped at `C901 <= 8`). Agent-specific pitfalls live in [skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md).

Write operations—homework draft-saving or submission (`submit`/`save`), attendance sign-in (`checkin`), and video/task brushing—are excluded by design. For write workflows, see [Y-bota/cx-toolkit](https://github.com/Y-bota/cx-toolkit), [Han-maker-wp/xuexitong-cli-skill](https://github.com/Han-maker-wp/xuexitong-cli-skill), or [Coppelia39/chaoxing-sign-cli](https://github.com/Coppelia39/chaoxing-sign-cli).

## Repository map

- **Agent guardrails**: [skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md) · **Templates**: [.env.example](.env.example) · [mcp-config.example.json](mcp-config.example.json)
- **Live docs & gates**: [STATE.md](STATE.md) · [PRINCIPLES.md](PRINCIPLES.md) · [HISTORY.md](HISTORY.md) · [AGENTS.md](AGENTS.md) · [secrets.json](secrets.json)
- **Licensing & provenance**: [licenses.json](licenses.json) · [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) · [tools/check-license-l2.py](tools/check-license-l2.py)

## License

[AGPL-3.0-or-later](LICENSE) (upstream MIT copyright and license notices preserved in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)).
