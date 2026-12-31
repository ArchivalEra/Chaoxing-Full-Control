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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import json; from chaoxing_fc.parsers.chapters import parse_chapters; from chaoxing_fc.fetchers.courses import _channel_course_entries; ch = _channel_course_entries({'content':{'id':20,'cpi':999,'state':0,'roletype':3,'course':{'data':[{'id':10,'name':'数学','url':'https://mooc2-ans.chaoxing.com/visit/stucoursemiddle?courseid=10&clazzid=20&cpi=999&enc=sec'}]}}}); assert 'cpi=' not in json.dumps(ch) and 'enc=' not in json.dumps(ch), ch; cp = parse_chapters('<div class=\\\"units\\\"><div class=\\\"chapter_unit\\\"><h2 class=\\\"type_tit\\\">第一章</h2><div class=\\\"chapter_item\\\"><a href=\\\"/mycourse/studentstudy?chapterId=1&courseId=10&clazzid=20&cpi=999&enc=sec\\\">1.1</a></div></div></div>', 'https://mooc2-ans.chaoxing.com/mycourse/studentcourse'); assert 'cpi=' not in json.dumps(cp) and 'enc=' not in json.dumps(cp), cp\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import pathlib; sk = pathlib.Path('skills/chaoxing-full-control/SKILL.md').read_text(encoding='utf-8'); rm = pathlib.Path('README.md').read_text(encoding='utf-8'); rzh = pathlib.Path('README.zh.md').read_text(encoding='utf-8'); assert all(k in sk for k in ('preview', 'doctor --json', 'notices', 'exports/')), 'SKILL.md missing docs'; assert '.chaoxing/' in rm and '.chaoxing/' in rzh, 'README missing .chaoxing/'\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import pathlib; txt = pathlib.Path('src/chaoxing_fc/cli.py').read_text(encoding='utf-8'); assert '目标绝对目录' not in txt, 'download -o help still claims absolute-only'\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q12: 其余接口 URL 脱敏（`cpi=`/`enc=`）与 `SKILL.md` / `README` 文档同步

## 立案背景
三路审查发现：
1. `courses`（`_channel_course_entries`）、`chapters` 目录、`materials` 递归 `folders` 等输出仍保留含 `cpi=`/`enc=`/`openc=` 的原始 URL。
2. `skills/chaoxing-full-control/SKILL.md` 漏写了 `preview`、`doctor --json`、`notices`、`pan`、`topics`、`activities`、`stats`、`wrong-questions`、`inspect`，且未说明 `--md` 会落盘到 `exports/`；`README.md` / `README.zh.md` 漏写了优先级更高的 `./.chaoxing/`；`cli.py` 中 `download -o` 帮助文案误写「目标绝对目录」（实际 `.resolve()` 兼容相对路径）。

## 验收标准
- `courses` 列表输出中不再暴露含 `cpi=`/`enc=` 的原始 URL（同时保留内部 `cpi` 供需要时使用，或仅在对外 JSON 中剥离）；`chapters` 与 `materials` 递归 `folders` 中不再泄露带签名的 `enc=`/`cpi=`/`openc=` URL（单页模式需要翻下级目录时保留显式 `folder_enc` 字段供 `--folder-enc` 传参）。
- 同步更新 `skills/chaoxing-full-control/SKILL.md`、`README.md`、`README.zh.md` 及 `cli.py` 的 `download -o` 帮助文案。
- （注：本单暂不修改 `Q08` 已定案的 `download_disabled_reason`，如需移除需另行拍板。）
