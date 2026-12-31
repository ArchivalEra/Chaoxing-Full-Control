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
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"from chaoxing_fc.parsers.materials import parse_materials; h = '<input type=\\\"hidden\\\" id=\\\"dataId\\\" value=\\\"0\\\"><input type=\\\"hidden\\\" id=\\\"totalPages\\\" value=\\\"1\\\"><tr id=\\\"101\\\" type=\\\"pdf\\\" dataname=\\\"blocked.pdf\\\" objectid=\\\"o1\\\" isdown=\\\"0\\\"><td></td><td></td><td></td><td>2MB</td><td class=\\\"dataBody_time_stu\\\">12-30 20:38</td></tr><tr id=\\\"102\\\" type=\\\"pdf\\\" dataname=\\\"ok.pdf\\\" objectid=\\\"o2\\\" isdown=\\\"1\\\"><td></td><td></td><td></td><td>1MB</td><td class=\\\"dataBody_time_stu\\\">12-30 20:38</td></tr>'; fs = {f['data_id']: f for f in parse_materials(h, 'https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist?courseid=1&clazzid=2&cpi=3')['files']}; assert fs['101']['downloadable'] is False and fs['101'].get('download_disabled_reason') == 'upstream_disabled', fs['101']; assert fs['102']['downloadable'] is True and fs['102'].get('download_disabled_reason') is None, fs['102']\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      },
      {
        "argv": [
          "{python}",
          "-c",
          "import os, subprocess, sys; exe = '.venv/bin/python' if os.path.exists('.venv/bin/python') else sys.executable; code = \"import json; from chaoxing_fc.parsers.notices import parse_notices_json; raw = 'https://mooc1-api.chaoxing.com/examApi/intoexamorwork?courseId=10&clazzId=20&taskrefId=59992366&enc=secret123&enc_task=t456&userId=999'; data = {'notices': {'lastGetId': '1', 'list': [{'uuid': '$CACG$1', 'tag': 'courseId10', 'title': 't', 'content': 'c', 'attachment': json.dumps([{'att_web': {'examOrWorkId': 59992366, 'courseId': 10, 'url': raw, 'intoexamorwork': raw}}])}]}}; n = parse_notices_json(data, 'https://notice.chaoxing.com/pc/notice/myNotice')['notices'][0]; serialized = json.dumps(n, ensure_ascii=False); assert 'enc=' not in serialized and 'enc_task=' not in serialized and 'userId=' not in serialized and 'secret123' not in serialized, n; assert n['exam_or_work_id'] == '59992366', n; assert 'into_exam_or_work' not in n, n\"; sys.exit(subprocess.run([exe, '-c', code]).returncode)"
        ]
      }
    ]
  }
}
```

# Q08: `materials` 禁下原因说明与 `notices` 去 `enc=`/去冗余 URL

## 立案背景
用户复查后指出两处会直接影响下游脚本可靠性与公开仓库安全的问题：
1. `materials` 中如 `工程数学练习卷参考答案.pdf` 保留了 `object_id`，但 `downloadable: false` 且无 `resource_id`，脚本无法区分「上游禁止下载（`isdown="0"`）」还是「未缓存 `resource_id` / 缺少下载链接」。
2. `notices` 的 `detail_url` 与 `into_exam_or_work` 重复输出同一份带 `enc=`（及可能的敏感查询参数）的 URL，下游有误落盘到公开仓库的风险。

## 验收标准
1. **`materials` 禁下原因显式化**：
   - 不绕过上游限制，不伪造 `resource_id`；
   - `downloadable: false` 时明确输出 `download_disabled_reason`（`"upstream_disabled"` 或 `"missing_download_url"`）；
   - `downloadable: true` 时 `download_disabled_reason: null`。
2. **`notices` 去敏感参数与去重复字段**：
   - 对 `detail_url` 剥离带签名的敏感查询参数（`enc`、`enc_task`、`enc2`、`token`、`sign`、`userId`、`userid`、`uid`、`cpi` 等），保留可定位业务对象的标识参数（如 `courseId`、`clazzId`、`taskrefId`、`workId`、`examId`）；
   - 移除与 `detail_url` 重复的 `into_exam_or_work` 字段；
   - 保留 `exam_or_work_id`、`course_id`、`course_name`、`notice_id`。
