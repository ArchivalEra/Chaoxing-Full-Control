# Chaoxing-Full-Control

[![ci](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml/badge.svg)](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml)
[![ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![platform](https://img.shields.io/badge/platform-linux%20%7C%20windows-2A6DB2)
![python](https://img.shields.io/badge/python-3.11+-3776AB)
[![license](https://img.shields.io/badge/License-AGPL%20v3%2B-blue.svg)](LICENSE)

**Languages:** **English** (`README.md`) · [简体中文](README.zh.md)

Strictly read-only CLI client (`chaoxing-fc`) for **Chaoxing / Fanya / Xuexitong (超星 / 泛雅 / 学习通)** personal course archival and `font-cxsecret` accessibility decoding. Uses `curl-cffi` Chromium TLS/HTTP2 impersonation without headless browsers, hardcoded AES credentials, or bundled proprietary font tables. Unaffiliated with Beijing Century Chaoxing Information Technology Co., Ltd.; grants no license over third-party courseware.

## Quick start

```bash
uvx chaoxing-fc --help
uvx chaoxing-fc login            # QR login (saves cookies.json locally)
uvx chaoxing-fc doctor --json    # Verify paths, cookies, font decoder
uvx chaoxing-fc courses          # Active courses (compact JSON on stdout)
```

Local state resolves in order: `$CHAOXING_COOKIE_FILE` > `./.chaoxing/` > `~/.config/chaoxing-full-control/`.

For the full command surface (`materials`, `chapters`, `works`, `exams`, `deadlines`, `notices`, `activities`, `stats`, `wrong-questions`, `topics`, `schedule`, `pan`, `inspect`, `preview`, `download`), exit codes, and agent guardrails, see [skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md).

## Boundaries & non-goals

- **Strictly read-only**: `is_readonly_post_allowed` static whitelist + `groupweb` topic regex + exam/mutation URL guards in `session.py`.
- **No write workflows**: draft-saving, homework submission, attendance sign-in, and video brushing are excluded by design. For write workflows, see [Y-bota/cx-toolkit](https://github.com/Y-bota/cx-toolkit), [Han-maker-wp/xuexitong-cli-skill](https://github.com/Han-maker-wp/xuexitong-cli-skill), or [Coppelia39/chaoxing-sign-cli](https://github.com/Coppelia39/chaoxing-sign-cli).
- **Zero leaked tokens or downloads**: `secrets.json` + `reflect-local/check_secrets_extra.py` block credentials and Chaoxing signed parameters from git; `pyproject.toml` `sdist` uses an explicit `only-include` whitelist.

## Repository map

- **CLI & guardrails**: `src/chaoxing_fc/` · [skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md) · [PYPI.md](PYPI.md) · [.env.example](.env.example)
- **Live facts & gates**: [FACTS.json](FACTS.json) · [knobs.json](knobs.json) · [HISTORY.md](HISTORY.md) · [AGENTS.md](AGENTS.md) · [secrets.json](secrets.json) · `reflect-local/`
- **Licensing & provenance**: [licenses.json](licenses.json) (Static-Contract `l2.2`) · [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) · [tools/check-license-l2.py](tools/check-license-l2.py)

## License

[AGPL-3.0-or-later](LICENSE) (upstream MIT copyright and license notices preserved in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)).
