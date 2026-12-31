```json
{
  "status": "resolved",
  "settling": {
    "kind": "command",
    "steps": [
      {
        "argv": [
          "python3",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; r = subprocess.run([exe, '-m', 'chaoxing_fc', '--help'], capture_output=True, text=True); banned = ('serve', 'init', 'resolve-object', 'all-works', 'chapter-content', 'chapter-files', 'chapter-quizzes', 'course-quizzes', 'work-detail', 'exam-detail', 'activity-detail', 'topic-replies', 'inspect-page', 'search'); out = r.stdout; ok = r.returncode == 0 and all(f'  {b} ' not in out for b in banned) and all(k in out for k in ('works', 'materials', 'chapters', 'notices', 'download', 'doctor')); sys.exit(0 if ok else 1)"
        ]
      }
    ]
  }
}
```

# Q03: 单 CLI 命令面收敛、紧凑 JSON 与退出码契约

## 命令面（收敛为直观动词，零仪式税）
- 运维：`login`、`auth import`、`doctor [--online]`（打印全部生效绝对路径：`cookie_file`、`resources_cache.json`、`font_table.json`、`download_dir`、Python 解释器）、`font build-table`
- 课程与日程：`courses [kw] [--include-ended]`、`stats <course>`、`schedule [--week N|--full|--ics]`（`--ics` 直出 stdout，不再偷写 `download_dir/schedule.ics`）、`pan [folder_id]`
- 资料与章节：
  - `materials <course> [--folder-id 0] [--max-depth 8] [-q kw]`（默认 `folder_id=0` + 默认递归 + 防环去重）
  - `chapters <course> [--chapter-id ...] [--files|--quizzes] [--only-wrong] [-q kw] [--md]`
- 作业/考试/通知/活动：
  - `works [course] [--status ...] [-q kw]`（不传 `<course>` 走 1 请求快查并带 `complete: false` + `warnings`；传 `<course>` 查单课全量含未开始）
  - `work <course> <work_id> [--only-wrong] [--md]`
  - `exams [course|--done] [--status ...]`、`exam <course> <exam_id> [--only-wrong] [--md]`
  - `deadlines [--days 14] [--no-exams]`
  - `notices [course] [-q kw] [--limit 50]`（真翻页破 10 条上限，明确 `scope`）
  - `activities <course> [--active-id ...] [--type ...]`
  - `wrong-questions <course> [--keyword ...] [--question-type ...]`
  - `topics <course> [--topic-uuid ...] [--page ...] [--page-size ...]`
- 下载与调试：
  - `download <id_or_object_id...> [--subdir ...|-o <dir>] [--filename ...] [--preserve-structure] [--on-conflict skip|rename|error]`（折叠 `resolve-object`，保留 `resources_cache.json`）
  - `inspect <url>`

## 明确不做的仪式税
- 不加 `search` 跨桶命令、不加 `--fields`、不加 `--pretty`、不加可重复 OR `-q`、不加 `download --dry-run`、不加 `notices --course-only`/`--global`、不加 `deadlines --exams-only`/`--max-courses`/`--course-ids`。
- 不搞三套 `<course>` 写法：统一**单一位置参数 `<course>`**（同时支持数字 ID 和课名模糊匹配）。

## 输出与错误契约
- `stdout` 默认**紧凑单行 JSON**（拍平顶层，不套 `ok`/`command`/`data`/`counts` 四层壳）；全仓统一 `course_id`、`clazz_id`、`course_name`、`items` 命名，零别名。
- 可能静默不全的命令固定带 `complete: bool` 和 `warnings: list[str]`。
- 错误**仅写 `stderr`** 结构化 JSON（复用 `ChaoxingError.to_error_dict()`，`stdout` 保持空），统一捕获 `httpx` 错误、`OSError` 与 `BrokenPipeError`。
- 退出码：`0` 成功 / `1` 一般错误或批量部分失败 / `2` 参数错误 / `3` 鉴权失效止损（需 `login`）。
