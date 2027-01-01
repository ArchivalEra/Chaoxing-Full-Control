# Chaoxing-Full-Control · 超星泛雅学习通只读 CLI

[![ci](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml/badge.svg)](https://github.com/ArchivalEra/Chaoxing-Full-Control/actions/workflows/ci.yml)
[![ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![platform](https://img.shields.io/badge/platform-linux%20%7C%20windows-2A6DB2)
![python](https://img.shields.io/badge/python-3.11+-3776AB)
[![license](https://img.shields.io/badge/License-AGPL%20v3%2B-blue.svg)](LICENSE)

面向**超星 / 泛雅 / 学习通（Chaoxing / Fanya / Xuexitong）**的严格只读个人课程归档与 `font-cxsecret` 无障碍字形解码 CLI 客户端（`chaoxing-fc`）。底层通过 `curl-cffi` 拟态 Chromium TLS/HTTP2 指纹，不启动无头浏览器、不内置 AES 登录密码常量，也不内置专有混淆字形表。与北京世纪超星信息技术发展有限责任公司无隶属或授权关系，不授予第三方课程内容的再分发权。

## 快速开始

```bash
pip install chaoxing-fc          # 或 uv tool install chaoxing-fc（也可直接 uvx chaoxing-fc 免安装运行）
uvx chaoxing-fc --help
uvx chaoxing-fc login            # 扫码登录（Cookie 仅存本地）
uvx chaoxing-fc doctor --json    # 检查路径、Cookie 与字体解码器
uvx chaoxing-fc courses          # 在修课程（stdout 紧凑 JSON）
```

本地状态解析顺序：`$CHAOXING_COOKIE_FILE` > `./.chaoxing/` > `~/.config/chaoxing-full-control/`。

完整命令面（`materials`、`chapters`、`works`、`exams`、`deadlines`、`notices`、`activities`、`stats`、`wrong-questions`、`topics`、`schedule`、`pan`、`inspect`、`preview`、`download`）、退出码与 Agent 避坑指路请直接查看 [skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md)。

## 边界与非目标

- **严格只读**：`session.py` 中 `is_readonly_post_allowed` 静态白名单 + `groupweb` 话题正则 + 考试/写操作 URL 拦截。
- **不实现写操作**：暂存、交卷、签到、刷课均不在本项目范围；需要写端能力请移步 [Y-bota/cx-toolkit](https://github.com/Y-bota/cx-toolkit)、[Han-maker-wp/xuexitong-cli-skill](https://github.com/Han-maker-wp/xuexitong-cli-skill) 或 [Coppelia39/chaoxing-sign-cli](https://github.com/Coppelia39/chaoxing-sign-cli)。
- **零凭据与零泄料**：`secrets.json` + `reflect-local/check_secrets_extra.py` 拦停通用密钥与超星签名参数；`pyproject.toml` 的 `sdist` 采用严格 `only-include` 白名单。

## 致谢与上游来源

本项目站在前人优秀的开源工作之上，向以下项目及作者致敬（完整版权与 MIT 许可原文保留于 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)）：

- **[Zerius486/chaoxing_mcp](https://github.com/Zerius486/chaoxing_mcp)**（MIT）：本项目最核心的基石，提供了异步 HTTP 客户端、只读域名/URL/考试安全闸门、`fontTools` 离线 `font-cxsecret` 字形解码器、扫码登录与 Cookie 导入、HTML 解析器以及基础测试套件。
- **[DanMo661/xuexitong-cli](https://github.com/DanMo661/xuexitong-cli)**（MIT）：提供了课表（`getMyLessons`）、`.ics` 日历导出与个人云盘（`pan-yz.cldisk.com`）只读接口结构适配。
- **[Y-bota/cx-toolkit](https://github.com/Y-bota/cx-toolkit)** 与 **[MicroYume/superstar-checker](https://github.com/MicroYume/superstar-checker)**（MIT）：提供了新版 `mooc2` DOM 解析规则、已完成考试列表（`status=3`）与 `mobilelearn` 只读活动查询模式。
- 另有部分公开只读 HTTP 接口字段参考自社区文档并由本仓独立净室实现，详见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。

## 仓库文件地图

- **源码与指南**：`src/chaoxing_fc/` · [skills/chaoxing-full-control/SKILL.md](skills/chaoxing-full-control/SKILL.md) · [PYPI.md](PYPI.md) · [.env.example](.env.example)
- **状态与门禁**：[FACTS.json](FACTS.json) · [knobs.json](knobs.json) · [HISTORY.md](HISTORY.md) · [AGENTS.md](AGENTS.md) · [secrets.json](secrets.json) · `reflect-local/`
- **许可与声明**：[licenses.json](licenses.json)（Static-Contract `l2.2`）· [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) · [tools/check-license-l2.py](tools/check-license-l2.py)

## 许可证

[AGPL-3.0-or-later](LICENSE)（复用的上游 MIT 版权与许可原文保留于 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)）。
