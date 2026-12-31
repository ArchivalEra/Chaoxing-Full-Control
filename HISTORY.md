# HISTORY.md

已定案历史与踩坑记录（非默认状态扫描面）。

- **2026-12-17**：从只读基线 `Zerius486/chaoxing_mcp` 独立分叉创建 `Chaoxing-Full-Control`（`AGPL-3.0-or-later`），接入 Chrome 154 `curl-cffi` TLS/HTTP2 拟态、`mooc2` 新版作业与手机端已批改兜底、`mobilelearn` 活动、全局作业/已完成考试表、课表与 `.ics`、个人云盘、CLI `--json`、纯 HTTP `chaoxing-diff`，以及 Einfacht + Static-Contract L2.1 门禁。
- **2026-12-31**：退役 MCP 服务（移除 `mcp` 依赖、`server.py`、`serve`/`init` 子命令、`mcp-config.example.json`、`test_protocol.py` 及 `chaoxing_mcp` 入口），将 `chaoxing-diff` / `hw-diff` 收敛至 `chaoxing-fc diff`；台账键 `mcp_tools` 退役并替换为 `cli_subcommands`（保留 `src/chaoxing_mcp` 包名与 `src/chaoxing_files` 兼容垫片以最小化 import 变更）。
- **2026-12-31（v0.7.0 大清洗）**：重装最新 Einfacht（`bbcf055`）；将包彻底迁为 `src/chaoxing_fc/` 并删除 `src/chaoxing_files/`、`repo_diff.py`、`diff_cli.py` 与 `diff` 子命令（移交课程站自行维护）；`client.py` 拆为 4 个深 fetcher（`courses`/`chapters`/`works`/`extras`），移除 `ProgressCallback`、8 个透传 shim、手写 PNG 解码器与死代码；单 CLI 收敛至 21 个直观子命令，默认紧凑单行 JSON + `stderr` 结构化错误 + `0/1/2/3` 退出码；修复 `popClose.png` 误采、`score` 误匹配「分钟」、`WORK_NOT_FOUND`/`WORK_DELETED_OR_INVALID`、`course_name` 回填、`notices` 翻页与目标字段、`materials` `size_bytes`/`updated_at` 及 `schedule --ics` 偷写盘副作用；清理 `README*.md` 裸数字 `154`/`443` 并更新 `SKILL.md`。
