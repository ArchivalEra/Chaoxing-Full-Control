---
name: chaoxing-full-control
description: >
  Failure-delta guardrails for Chaoxing-Full-Control (超星 / 泛雅 / 学习通 read-only
  MCP server, --json CLI, font-cxsecret decoder, and chaoxing-diff). Use when
  configuring credentials or font tables, debugging font-cxsecret / deadline
  filtering, or auditing read-only POST/exam boundaries.
---

# Chaoxing-Full-Control Guardrails

Run `chaoxing-fc --help` (or `chaoxing-diff --help`), inspect the MCP tool schema, or read `src/chaoxing_mcp/` directly for commands and parameters. Only non-obvious traps live below:

1. **Precedence & `font-cxsecret` trap** (`config.py`, `font_decoder.py`): `CHAOXING_COOKIE_FILE` / `CHAOXING_FONT_TABLE` > `./.chaoxing/` > `~/.config/chaoxing-full-control/`. `font build-table` must be fed a real local CJK font (e.g. `NotoSansCJK-Regular.ttc`); a missing or mismatched table leaves obfuscated glyphs unmapped (`font_unmapped_chars > 0`).
2. **Global `--json` flag placement** (`cli.py`): `--json` is a top-level parser option—pass `chaoxing-fc --json <subcommand> ...`, not after `<subcommand>`.
3. **Course status filtering** (`client.py`): `list_courses` / `list_upcoming_deadlines` filter out ended courses using live `backclazzdata` state unless `include_ended=True` (`--include-ended`) is passed.
4. **Hard read-only blocks** (`session.py`): `is_readonly_post_allowed` allows only `READONLY_POST_WHITELIST` (`getNoticeList`, `getMyLessons`, `wrongque/data`) and `_READONLY_TOPIC_POST_RE` (`groupweb` `getTopicList`/`getTopTopicList`); `_UNSAFE_EXAM_PATH_RE` and `_UNSAFE_MUTATION_RE` reject exam-entry and mutation paths. Never work around these—direct write requests to external tools.
