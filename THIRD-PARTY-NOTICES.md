# Third-Party Notices

`Chaoxing-Full-Control` is distributed under the **GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)** (see [LICENSE](LICENSE)).

This project incorporates and adapts code/protocols from the following open-source projects, whose original MIT copyright and permission notices are preserved below.

---

## 1. Reused Code (MIT License)

### Zerius486/chaoxing_mcp

- **Repository:** https://github.com/Zerius486/chaoxing_mcp
- **License:** MIT License
- **Copyright:** Copyright (c) 2026 Zerius486 (Daoqingfeng Cai)
- **Usage:** Core async MCP/HTTP client (`src/chaoxing_mcp/`), read-only domain/URL/exam security gates, offline `fontTools` `font-cxsecret` decoder, QR login & cookie importer, parsers, and baseline test suite.

### DanMo661/xuexitong-cli

- **Repository:** https://github.com/DanMo661/xuexitong-cli
- **License:** MIT License
- **Copyright:** Copyright (c) 2026 Wu Jiale
- **Usage:** Schedule (`getMyLessons`), `.ics` calendar export formatting, and personal cloud-drive (`pan-yz.cldisk.com`) read-only endpoint structures adapted into `chaoxing_mcp`.

### Y-bota/cx-toolkit & MicroYume/superstar-checker

- **Repositories:** https://github.com/Y-bota/cx-toolkit · https://github.com/MicroYume/superstar-checker
- **License:** MIT License
- **Copyright:** Copyright (c) 2026 Y-bota · Copyright (c) 2026 MicroYume
- **Usage:** Newer `mooc2/work/dowork` DOM parsing rules (`.questionLi` / `.singleQuesId`), exam `status=3` list query pattern, and `mobilelearn` read-only activity query patterns.

> MIT License Text (applies to the original upstream portions above):
>
> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

---

## 2. Protocol References (Independent Clean-Room Implementation)

Read-only endpoint schemas and parameter names for `mobilelearn.chaoxing.com` (`activelist`, `quizDetail2`, `taskStu/getActiveInfoForMe`) and `exam-ans/mycourse/transfer` are public HTTP protocol facts documented across the community and implemented independently in this repository without copying external GPL source code.
