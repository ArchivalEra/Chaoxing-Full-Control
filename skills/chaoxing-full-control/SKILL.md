---
name: chaoxing-full-control
description: >
  Routing and failure-delta guardrails for using Chaoxing-Full-Control (超星 /
  泛雅 / 学习通). Invoke when querying courses, homeworks, deadlines, exams,
  materials, chapters, pan files, schedules, downloading attachments, diffing a
  local course repo, or troubleshooting auth and font-cxsecret decoding.
---

# Chaoxing-Full-Control Routing & Guardrails

Use `chaoxing_mcp` MCP tools first when mounted (clean JSON, no subprocess overhead). Use CLI (`chaoxing-fc` / `chaoxing-diff`) only for capabilities without an MCP tool, or when MCP is unavailable. Run `--help` or inspect MCP tool schemas for flags/parameters; only non-obvious routing and traps live below.

## 1. Single Auth & Stop Gate

- **One session for everything**: `chaoxing-fc login` (QR scan) writes one `cookies.json` (`$CHAOXING_COOKIE_FILE` > `./.chaoxing/` > `~/.config/chaoxing-full-control/`). Once valid, MCP, `chaoxing-fc`, `chaoxing-diff`, `schedule`, and `pan` SSO all reuse it automatically—never ask for passwords or re-authenticate per course/feature.
- **Stop gate on invalid auth**: If `health_check` (or `chaoxing-fc doctor`) reports `cookie_status != "ok"`, **stop** and ask the user to run `chaoxing-fc login`. Never work around auth with curl, browser automation, or credential prompts.

## 2. Task Routing (Fastest / Complete Path)

- **Global homework / unsubmitted check**: Call `list_all_homeworks` (`chaoxing-fc all-works`) first—1 HTTP request (<1s) across all courses, returning `taskref_id` (= `work_id`), `course_id`, `clazz_id`, and `deadline_iso`.
  - **Trap**: `list_all_homeworks` omits exams and `未开始` (`status="unknown"`) assignments. Use `list_upcoming_deadlines` (slow: ~5 requests/course) only when exams are needed, or `list_course_assignments` / `list_course_exams` for one course.
- **Course files & downloads**: Call `find_course_materials` / `list_course_materials` first (1–2 requests, covers 资料区 PPT/PDF). Only call `find_course_chapter_files` / `get_chapter_content` when searching for embedded chapter videos, images, or chapter-only attachments (scans every chapter, ~10s+). Both yield `resource_id` for `download_file` / `download_files`.
- **CLI-only paths** (no MCP tool):
  - Auth & setup: `chaoxing-fc login`, `auth`, `doctor`, `init`, `font build-table`
  - Course-repo sync check: `chaoxing-diff` (compares live Chaoxing homeworks against local `课程总览/*/作业/` and open issues)

## 3. Non-Obvious Traps & Hard Boundaries

- **CLI output**: Query subcommands (`courses`, `all-works`, `deadlines`, etc.) always emit JSON; `chaoxing-diff` / `chaoxing-fc diff` defaults to human text and takes `--json` after `diff`.
- **`font-cxsecret` obfuscation**: `font build-table` requires a real local CJK font (e.g. `NotoSansCJK-Regular.ttc`); missing/mismatched tables leave obfuscated text unmapped (`font_unmapped_chars > 0`).
- **Ended courses**: `list_courses` and `list_upcoming_deadlines` filter out ended courses via live `backclazzdata` state unless `include_ended=True` (`--include-ended`) is set.
- **Strict read-only**: Never submit assignments, sign in attendance, open unstarted exams, or bypass `session.py` (`READONLY_POST_WHITELIST`, `_UNSAFE_EXAM_PATH_RE`, `_UNSAFE_MUTATION_RE`). Direct write requests back to the user.
