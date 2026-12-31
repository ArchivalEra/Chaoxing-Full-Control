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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; r = subprocess.run([exe, '-m', 'pytest', '-q', 'tests/'], capture_output=True, text=True); sys.exit(r.returncode)"
        ]
      },
      {
        "argv": [
          "python3",
          "-c",
          "import pathlib, sys; p = pathlib.Path('src/chaoxing_fc/downloader.py'); sys.exit(1 if (not p.exists() or 'list_course_materials' in p.read_text(encoding='utf-8')) else 0)"
        ]
      }
    ]
  }
}
```

# Q04: 修复 5 个消费线程实锤的解析与错误码 Bug

## 必修清单（均须补单测验证）
1. **过滤 UI 装饰图**：`parse_page` / `work-detail` / `exam-detail` 过滤 `popClose.png` 等超星弹窗/主题图标，避免误报为 `downloadable: true` 附件。
2. **`score` 串位与 `deadline_state`**：修复 `parsers/assignments.py` 把剩余分钟数或题量写入 `score` 的问题（`score` 仅存真实得分或 `null`）；新增显式 `deadline_state`（`"dated" | "expired" | "no_deadline" | "unknown"`）。
3. **作业错误码拆分**：查不存在或已撤回的作业时抛 `WORK_NOT_FOUND` / `WORK_DELETED_OR_INVALID`（不再误报 `COURSE_NOT_FOUND`）。
4. **`course_name` 回填**：`works`（全局）用完整课程表回填 `course_name`，不再依赖平台截断的 `course_raw`（如 `工程数学 A...`）。
5. **`notices` 字段与翻页**：保留 `exam_or_work_id`、`into_exam_or_work`、`detail_url` 与 `course_name`，正文 `\r\n`/`\r` 统一转 `\n`，实现真实翻页突破 10 条上限，明确标注 `scope`（而非含糊的 `course_fallback_global`）。
6. **`materials` 元数据与去重**：尽可能输出 `size_bytes`（`int | null`）、`updated_at`（ISO 或 `null`）与 `folder_path`；去重重复链接与无大小垃圾条目。
7. **`works` 分页核查**：确认单课作业列表不因分页静默截断。
8. **清理旧工具名文案**：更新 `downloader.py` 等报错提示中残留的旧 MCP 工具名（如 `list_course_materials`）。
