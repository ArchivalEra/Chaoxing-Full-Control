```json
{
  "status": "resolved",
  "settling": {
    "kind": "command",
    "steps": [
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import json, subprocess, sys; r = subprocess.run([sys.executable, '-m', 'chaoxing_fc', 'doctor', '--json'], capture_output=True, text=True); assert r.returncode == 0, r.stderr; d = json.loads(r.stdout); req = ('version', 'python', 'cookie_file', 'cookie_status', 'resources_cache', 'font_table', 'download_dir'); assert all(k in d for k in req), d; assert d['version'] and len(r.stdout.strip().splitlines()) == 1, r.stdout\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"from chaoxing_fc.parsers.assignments import parse_assignments_list, parse_stu_work_list; s1 = '<div class=\\\"bottomList\\\"><ul><li data=\\\"/work/do?workId=1\\\"><p class=\\\"title\\\">作业1</p><span class=\\\"status\\\">未交</span><div class=\\\"time notOver\\\">剩余135小时33分钟</div></li></ul></div>'; s2 = '<li data=\\\"/work/do?taskrefId=1&courseId=10&clazzId=20\\\"><p>作业1</p><span aria-label=\\\"作业状态未提交所属课程工程数学 A...剩余2天\\\"></span></li>'; a1 = parse_assignments_list(s1, 'https://mooc1.chaoxing.com/work/list')['assignments'][0]; a2 = parse_stu_work_list(s2)['items'][0]; assert a1['remaining'] == '剩余135小时33分钟' and a1['deadline'] == '', a1; assert a2['remaining'] == '剩余2天' and a2['deadline'] == '', a2; assert set(('title', 'status', 'raw_status', 'score', 'deadline', 'remaining', 'deadline_state')).issubset(a1.keys()) and set(('title', 'status', 'raw_status', 'score', 'deadline', 'remaining', 'deadline_state')).issubset(a2.keys()), (a1.keys(), a2.keys())\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import re; from datetime import date; from chaoxing_fc.parsers.materials import parse_materials; h1 = '<input type=\\\"hidden\\\" id=\\\"dataId\\\" value=\\\"0\\\"><input type=\\\"hidden\\\" id=\\\"totalPages\\\" value=\\\"1\\\"><tr id=\\\"101\\\" type=\\\"pdf\\\" dataname=\\\"a.pdf\\\" objectid=\\\"o1\\\" isdown=\\\"1\\\"><td></td><td></td><td></td><td>2MB</td><td class=\\\"dataBody_time_stu\\\">12-30  20:38</td></tr>'; h2 = h1.replace('12-30  20:38', '2026-12-20   10:30'); u1 = parse_materials(h1, 'https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist?courseid=1&clazzid=2&cpi=3')['files'][0]['updated_at']; u2 = parse_materials(h2, 'https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist?courseid=1&clazzid=2&cpi=3')['files'][0]['updated_at']; assert re.fullmatch(r'\\\\d{4}-12-30 20:38', u1), u1; assert u2 == '2026-12-20 10:30', u2\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q07: `doctor --json`、`works` 字段对称与 `materials` `updated_at` 补年份

## 立案背景
来自 `7f99d65a` 实机冒烟试用 `chaoxing-fc 0.7.0` 反馈的其余 3 项体验卡点。严格按 Einfacht「先立案、确认红灯、再查根因修复、绿灯后置 `resolved`」执行。

## 目标与验收标准
1. **`doctor --json`**：保留默认纯文本诊断输出；新增 `--json` 输出紧凑单行 JSON（含 `version`、`python`、`cookie_file`、`cookie_status`、`resources_cache`、`font_table`、`download_dir`、`font_decoder_ready`，若传 `--online` 则附带在线课程探测结果）。
2. **`works` 全局与单课字段对称**：
   - 两者统一包含 `title`、`status`、`raw_status`、`score`、`deadline`、`remaining`、`deadline_state`；
   - 把类似「剩余135小时33分钟」的倒计时语义归入 `remaining`（不再误塞进 `deadline`），`deadline` 仅存具体截止日期时间字符串（缺失为空串 `""`）；
   - 保留 `raw_status` 为上游原文（如单课 `"未交"` / 全局 `"未提交"`），归一化状态统一走 `status`。
3. **`materials` `updated_at` 补年份与格式归一化**：
   - `"2026-12-20   10:30"` / `"2026/12/20 10:30"` 统一为 `"2026-12-20 10:30"`；
   - 无年份 `"12-30  20:38"` 按中国时区当前日期推断年份并归一化为 `"YYYY-12-30 20:38"`（若 `(month, day)` 晚于今天超过 1 天则推断为上一年，避免跨年误判）。
