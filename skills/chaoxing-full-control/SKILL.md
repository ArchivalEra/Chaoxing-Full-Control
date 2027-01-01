---
name: chaoxing-full-control
description: >
  Routing and failure-delta guardrails for using Chaoxing-Full-Control (超星 /
  泛雅 / 学习通) via `chaoxing-fc`. Invoke when querying courses, works,
  deadlines, exams, materials, chapters, notices, pan files, topics,
  activities, stats, wrong-questions, schedules, inspecting or previewing
  objects, downloading attachments, or troubleshooting auth and font-cxsecret
  decoding.
---

# Chaoxing-Full-Control Routing & Guardrails

`chaoxing-fc` is the single read-only CLI entry point (`chaoxing-fc --help` / `<cmd> --help` is the source of truth for flags; install with `pip install chaoxing-fc` or `uv tool install chaoxing-fc`, or run directly via `uvx chaoxing-fc`). Every query emits **compact single-line JSON** to `stdout` with canonical keys (`course_id`, `clazz_id`, `course_name`, `items`). Errors go **only to `stderr`** as structured JSON (`stdout` stays empty) with exit codes: `0` ok, `1` domain/partial failure, `2` bad input / conflicting flags, `3` auth stop-gate.

## 1. Single Auth & Stop Gate

- **One session for everything**: `chaoxing-fc login` (QR scan) writes one `cookies.json` (`$CHAOXING_COOKIE_FILE` > `./.chaoxing/` > `~/.config/chaoxing-full-control/`). Every subcommand reuses it automatically—never ask for passwords or re-authenticate per course.
- **Diagnostics & stop gate on exit code `3`**: Run `chaoxing-fc doctor --json` for machine-readable local status (add `--online` to verify the session). If `cookie_status != "ok"` or any command exits `3`, **stop** and ask the user to run `chaoxing-fc login`. Never work around auth with curl, browser automation, or credential prompts.

## 2. Task Routing (Fastest Path)

- **Courses & disambiguation**: Every course-scoped command accepts `<course>` (numeric `course_id` or course name) and `--class-id <clazz_id>` to resolve `AMBIGUOUS_COURSE`. `courses` filters out ended courses by default unless `--include-ended` is passed.
- **Global homework / deadlines**: Run `chaoxing-fc works` (no `<course>`)—1 HTTP request (<1s) with `course_name` backfilled (`--status all|pending|...` supported).
  - **Trap**: `works` (no `<course>`) omits exams and `未开始` (`status="unknown"`) assignments (`complete: false`, noted in `warnings`). Use `chaoxing-fc deadlines [--days N] [--no-exams] [--max-courses N]` when exams or unstarted items are needed, or `chaoxing-fc works <course> [--class-id ID]` for one course.
- **Course files, preview & downloads**:
  - `chaoxing-fc materials <course> [--max-depth N] [--max-pages N] [-q KW]` traverses recursively by default (keeps `links`, strips `folder_enc` and sensitive URL query params); single-page `--folder-id <id> --folder-enc <enc>` keeps `folder_enc` for manual paging.
  - `chaoxing-fc chapters <course> --files` scans embedded chapter videos/images/attachments (~10s+). Passing ignored flags (`-q` without `--files`/`--quizzes`, or `--offset`/`--limit` outside multi-chapter `--quizzes`) exits with code `2` (`INVALID_INPUT`).
  - `chaoxing-fc preview <object_id|object:<id>>` fetches read-only viewer metadata/URLs (query signatures stripped).
  - `chaoxing-fc inspect <url>` parses attachments/links from an allowed Chaoxing HTTPS page; `chaoxing-fc pan [folder_id] [--page N] [--size M]` browses personal cloud drive (default `page=1`, `size=10`).
  - `chaoxing-fc download <id_or_object:id...> [-o <dir>]` downloads files; `resources_cache.json` persists `resource_id` beside `cookies.json`.
- **Notices, discussions, activities & progress**:
  - `chaoxing-fc notices [course] [-q KW] [--limit N]` (global or single course, auto-paged).
  - `chaoxing-fc topics <course> [--topic-uuid UUID | -q KW --page N --page-size N]`
  - `chaoxing-fc activities <course> [--active-id ID | --type TYPE]`
  - `chaoxing-fc stats <course>` · `chaoxing-fc wrong-questions <course> [-q KW] [--question-type N]`
  - `chaoxing-fc schedule --ics` writes ICS directly to `stdout` (no disk side effect).
- **Large quiz/work/exam payloads (`--md`)**: Pass `--md` on `work`, `exam`, or `chapters --quizzes` to write Markdown under `<download_dir>/<course>/exports/` while still printing JSON metadata (including `export_path`, `export_bytes`, `export_sha256`) to `stdout`; pipe compact JSON through `jq` to filter.

## 3. Hard Boundaries

- **Strict read-only**: Never submit assignments, sign in attendance, open unstarted exams, or bypass `session.py` (`READONLY_POST_WHITELIST`, `_UNSAFE_EXAM_PATH_RE`, `_UNSAFE_MUTATION_RE`). Direct write requests back to the user.
- **`font-cxsecret` obfuscation**: `chaoxing-fc font build-table` requires a real local CJK font (e.g. `NotoSansCJK-Regular.ttc`); missing/mismatched tables leave obfuscated text unmapped (`font_unmapped_chars > 0`).
- **No private repo diff inside this package**: Homework-to-repo diffing belongs in downstream course repositories consuming `chaoxing-fc works` JSON directly.
