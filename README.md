# Chaoxing-Full-Control

[![ci](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml/badge.svg)](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml)
[![ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![platform](https://img.shields.io/badge/platform-linux%20%7C%20windows-2A6DB2)
![python](https://img.shields.io/badge/python-3.11+-3776AB)
[![license](https://img.shields.io/badge/License-AGPL%20v3%2B-blue.svg)](LICENSE)

**Languages:** **English** (`README.md`) · [简体中文](README.zh.md)

Strictly read-only CLI client (`chaoxing-fc`) for **Chaoxing / Fanya / Xuexitong (超星 / 泛雅 / 学习通)** personal course archival and `font-cxsecret` accessibility decoding. Uses `curl-cffi` Chromium TLS/HTTP2 impersonation without launching headless browsers, hardcoded AES credentials, or bundled proprietary font tables. Unaffiliated with Beijing Century Chaoxing Information Technology Co., Ltd.; grants no license over third-party courseware.

| Module | Function | Hard Boundary |
|---|---|---|
| `browser_transport.py` | `curl_cffi` Chromium impersonation, HTTP/2, jittered throttling | HTTPS + domain allowlist (`config.py`) |
| `session.py` | Cookie-isolated async requests across `mooc2`, `mooc-ans`, `mobilelearn`, `kb`, `groupweb`, `pan-yz.cldisk.com` | `is_readonly_post_allowed` (static whitelist + `groupweb` topic regex) + unsafe exam/mutation regexes |
| `font_decoder.py` · `downloader.py` | Local `fontTools` glyph decoding · atomic streaming downloads | User-supplied TTF/TTC; local state resolves `$CHAOXING_COOKIE_FILE` > `./.chaoxing/` > `~/.config/chaoxing-full-control/` |
| `zreflect/` · `tools/` | Einfacht gates + Static-Contract `l2.1` + `ruff` + `pytest` | Zero secrets in git (`secrets.json`); copyleft lock (`licenses.json`) |

## Usage & non-goals

For usage routing, single-auth setup, diagnostics (`chaoxing-fc doctor --json`), read-only object preview (`chaoxing-fc preview`), and guardrails, see [skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md).

Write operations—homework draft-saving or submission (`submit`/`save`), attendance sign-in (`checkin`), and video/task brushing—are excluded by design. For write workflows, see [Y-bota/cx-toolkit](https://github.com/Y-bota/cx-toolkit), [Han-maker-wp/xuexitong-cli-skill](https://github.com/Han-maker-wp/xuexitong-cli-skill), or [Coppelia39/chaoxing-sign-cli](https://github.com/Coppelia39/chaoxing-sign-cli).

## Repository map

- **Agent guardrails**: [skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md) · **Template**: [.env.example](.env.example)
- **Live facts & gates**: [FACTS.json](FACTS.json) · [knobs.json](knobs.json) · [HISTORY.md](HISTORY.md) · [AGENTS.md](AGENTS.md) · [secrets.json](secrets.json)
- **Licensing & provenance**: [licenses.json](licenses.json) · [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) · [tools/check-license-l2.py](tools/check-license-l2.py)

## License

[AGPL-3.0-or-later](LICENSE) (upstream MIT copyright and license notices preserved in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)).
