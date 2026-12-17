# Chaoxing-Full-Control · 超星学习通全功能只读 MCP / CLI

[![License: AGPL v3+](https://img.shields.io/badge/License-AGPL%20v3%2B-blue.svg)](LICENSE)

> **Personal Use, Accessibility & Educational Archival Client — Strictly Read-Only**  
> 本项目是基于个人合法登录凭据运行的**个人学习数据读取、字体可访问性辅助（`font-cxsecret` 本地字形映射）与课程资料/作业本地归档工具**，以 **AGPL-3.0-or-later** 发布。  
> 本项目与北京世纪超星信息技术发展有限责任公司（超星 / 学习通）无任何隶属、授权或商业合作关系；仅用于读取账号本人有权访问的课程内容，**不授予第三方课件/试题的再分发许可**，请遵守所在学校与平台的合法使用条款。

---

## 核心特性

1. **25 个只读 MCP 工具 + 3 个内置 Prompts**（`chaoxing_mcp` / `chaoxing-fc`）
   - **课程与资料**：课程筛选（`list_courses`）、目录树浏览与递归搜索（`list_course_materials` / `find_course_materials`）、章节目录与章节内嵌卡片（`list_course_chapters` / `get_chapter_content` / `find_course_chapter_files`）、通用页面嗅探（`inspect_page`）、对象解析与原子下载（`resolve_object` / `download_file` / `download_files`）。
   - **测验、作业与考试**：章节测验与全课程错题导出（`get_chapter_quizzes` / `get_course_quizzes`）、课程作业列表与详情（`list_course_assignments` / `get_assignment_detail`，覆盖 `mooc2/work/dowork` 新版 DOM 与 `mooc-ans` 手机端已批改兜底）、全局单请求作业总表（`list_all_homeworks`）、考试安排与安全已批阅复盘（`list_course_exams` / `list_all_exams_done` / `get_exam_detail`）、通知与近期 DDL 聚合（`list_course_notices` / `list_upcoming_deadlines`）。
   - **活动、课表与个人云盘**：课堂 `mobilelearn` 活动枚举（`list_course_activities`，含分组任务/随堂测/签到记录只读查看）、分组任务与随堂练习详情（`get_activity_detail`）、当前学期/指定周次课表与 `.ics` 日历导出（`get_schedule`）、个人云盘目录只读浏览（`list_pan_files`，`pan-yz.cldisk.com`）。
2. **Chromium TLS/HTTP2 传输层拟态（`curl-cffi`）**
   - `browser_transport.py` 通过 `curl_cffi` 的 `impersonate="chrome154"` 驱动所有超星 HTTPS 请求，保持真实 Chrome 154 的 JA3/TLS 指纹、ALPN HTTP/2 与 Header 大小写去重规范；带 ±25% 随机抖动节流，降低频繁切换终端工具与常规接口的异常特征。
3. **无浏览器纯 HTTP `chaoxing-diff` / `hw-diff`**
   - 独立 CLI 命令直接对比学习通作业清单与本地课程笔记仓库页面，支持输出 JSON 与 Markdown 待办摘要，无需额外启动 Playwright/Chromium 进程。
4. **CLI 原生 `--json` 管道化**
   - 全部查询类子命令（`courses`、`materials`、`chapters`、`chapter-content`、`works`、`work-detail`、`all-works`、`activities`、`activity-detail`、`exams`、`notices`、`deadlines`、`schedule`、`pan`、`download`、`diff`）支持 `--json` 输出，便于终端脚本与代理直接调用。
5. **严格只读与最小合规边界（DMCA §1201 防护设计）**
   - 零写操作、零内置账号密码加密常量、零内置专有混淆字体表：仅通过官方 App 扫码（`login`）或用户自导出 Cookie（`auth import`）鉴权，仅通过用户本地系统字体生成映射表（`font build-table`）。
   - 多重运行期安全门：`https` 强制校验、白名单域名与 Cookie 域隔离、只读 POST 接口精确白名单（`READONLY_POST_WHITELIST`）、写/交卷/开考/签到关键字黑名单拦截。

---

## 为什么不实现写入 / 暂存 / 签到 / 刷课功能？

本项目刻意将功能边界锁定在**严格只读**，主动**不实现**以下三类能力：

1. **作业暂存 / 自动作答与提交（`submit` / `save` / `draft`）**：避免自动化脚本误触发提交、覆盖草稿或被用于代写/批量作答等违反学术诚信的场景。
2. **课堂签到与考勤代签（`sign-in` / `checkin` / 位置伪造）**：避免替课、伪造定位/手势/二维码签到等违纪行为，并降低平台账号封禁风险。
3. **视频挂机与自动刷课 / 跳过任务点（`brush` / `video-log`）**：只读取公开学习进度与课程资料本身，不伪造学习时长或完成度心跳包。

将仓库定位为**只读个人学习资料整理与无障碍归档工具**，也有助于从技术边界上规避平台反自动化争议与不必要的法律（如 DMCA §1201）及账号风控成本。

如果你的真实工作流确实需要上述写端或自动化辅助能力，可以直接参考社区中已独立维护的相关开源项目（请在遵守所在学校规定前提下自行评估使用）：

- **作业暂存与移动端接口辅助**：[`Y-bota/cx-toolkit`](https://github.com/Y-bota/cx-toolkit)（MIT）
- **面向 Agent 的浏览器技能与读写辅助**：[`Han-maker-wp/xuexitong-cli-skill`](https://github.com/Han-maker-wp/xuexitong-cli-skill)
- **独立课堂签到 CLI 工具**：[`Coppelia39/chaoxing-sign-cli`](https://github.com/Coppelia39/chaoxing-sign-cli)

---

## 1. 安装

要求 **Python >= 3.11** 与 `uv`（或 `pip`）。

```bash
git clone https://github.com/ArchivalEra/Chaoxing-Full-Control.git
cd Chaoxing-Full-Control
uv sync --extra dev
```

安装本地全局 CLI 入口（或将 `.venv/bin/{chaoxing_mcp,chaoxing-fc,chaoxing-diff,hw-diff}` 软链到 `~/.local/bin/`）：

```bash
uv tool install --editable --force .
```

---

## 2. 登录与凭据隔离

默认同时支持项目目录 `.chaoxing/` 与系统级配置目录 `~/.config/chaoxing-full-control/`（推荐后者，避免凭据误落入工作区）：

```bash
# 方式一：App 扫码登录（不触碰账号密码，不弹窗加 --no-window）
.venv/bin/chaoxing-fc login

# 方式二：导入浏览器导出的 Cookie（JSON / Netscape / Cookie 头）
.venv/bin/chaoxing-fc auth import path/to/cookies.txt

# 可选：从本地开源字体构建 font-cxsecret 解码表
.venv/bin/chaoxing-fc font build-table /usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc
```

主要环境变量（参考 [`.env.example`](.env.example)）：

| 变量名 | 默认查找顺序 | 说明 |
| --- | --- | --- |
| `CHAOXING_COOKIE_FILE` | `./.chaoxing/cookies.json` → `~/.config/chaoxing-full-control/cookies.json` | 本地登录 Cookie（永不入库） |
| `CHAOXING_FONT_TABLE` | `./.chaoxing/font_table.json` → `~/.config/chaoxing-full-control/font_table.json` | 离线 `font-cxsecret` 字形指纹表 |
| `CHAOXING_FONT_FILE` | 空 | 可选实时比对参考 `.ttf` / `.ttc` 字体路径 |
| `CHAOXING_DOWNLOAD_DIR` | `./downloads` | 课件下载、题库导出与 `.ics` 输出目录 |
| `CHAOXING_MAX_FILE_MB` | `512` | 单文件下载大小上限 |
| `CHAOXING_REQUEST_DELAY_MS` | `250` | 请求基础节流间隔（±25% 随机抖动） |
| `CHAOXING_EXTRA_DOMAINS` | 空 | 逗号分隔的附加允许 CDN 域名 |

---

## 3. MCP 与 CLI 快速使用

### 接入 MCP 客户端

参考 [`mcp-config.example.json`](mcp-config.example.json)（也支持 `chaoxing-fc init --client antigravity`）：

```json
{
  "mcpServers": {
    "chaoxing_mcp": {
      "command": "/abs/path/to/Chaoxing-Full-Control/.venv/bin/python",
      "args": ["-m", "chaoxing_mcp.server"],
      "env": {
        "CHAOXING_COOKIE_FILE": "~/.config/chaoxing-full-control/cookies.json",
        "CHAOXING_FONT_TABLE": "~/.config/chaoxing-full-control/font_table.json",
        "CHAOXING_DOWNLOAD_DIR": "/abs/path/to/Chaoxing-Full-Control/downloads"
      }
    }
  }
}
```

> 仍向后兼容 `["-m", "chaoxing_files.server"]` 与 `chaoxing_mcp` 入口。

### 常用 CLI 命令示例

```bash
chaoxing-fc doctor --online
chaoxing-fc --json courses
chaoxing-fc --json all-works --status unfinished
chaoxing-fc --json works --course "电路"
chaoxing-fc --json work-detail --course "电路" --work-id "<work_id>"
chaoxing-fc --json activities --course "电机学实验"
chaoxing-fc --json schedule --ics ./downloads/schedule.ics
chaoxing-fc --json pan --dir-id -1
chaoxing-diff -c "电机学" --missing-only --repo /path/to/course-notes
```

### MCP 工具一览（共 25 个）

- **基础与课程导航**：`health_check` · `list_courses` · `list_course_chapters` · `get_chapter_content`
- **课件查找与下载**：`list_course_materials` · `find_course_materials` · `find_course_chapter_files` · `inspect_page` · `resolve_object` · `download_file` · `download_files`
- **测验、作业与考试**：`get_chapter_quizzes` · `get_course_quizzes` · `list_course_assignments` · `get_assignment_detail` · `list_all_homeworks` · `list_course_exams` · `list_all_exams_done` · `get_exam_detail`
- **活动、课表、云盘与通知**：`list_course_activities` · `get_activity_detail` · `get_schedule` · `list_pan_files` · `list_course_notices` · `list_upcoming_deadlines`
- **内置 Prompts（3 个）**：`review_course_quizzes` · `sync_course_materials` · `weekly_deadlines`

---

## 4. 工程门禁与许可合规

```bash
.venv/bin/pytest -q
.venv/bin/ruff check src/ tests/
python3 tools/check-license-l2.py --selftest && python3 tools/check-license-l2.py --base .
python3 zreflect/registry.py --run commit
```

## 许可证与第三方声明

- 本项目整体以 **[AGPL-3.0-or-later](LICENSE)** 发布（详见 [`licenses.json`](licenses.json)）。
- 复用的上游 MIT 代码版权与许可全文保留于 [`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md)。
