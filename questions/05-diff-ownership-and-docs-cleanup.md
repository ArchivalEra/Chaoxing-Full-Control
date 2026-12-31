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
          "import os, sys; ok = not os.path.exists('src/chaoxing_fc/repo_diff.py') and not os.path.exists('src/chaoxing_fc/diff_cli.py') and not os.path.exists('src/chaoxing_fc/diff.py'); sys.exit(0 if ok else 1)"
        ]
      }
    ]
  }
}
```

# Q05: 移除 `diff` 移交课程站、文档收口与带外审批

## 已拍板决定
- `repo_diff.py`、`diff_cli.py` 与 `diff` 子命令彻底移出 `Chaoxing-Full-Control`，交回课程站线程 [isui.ren-tool 三项是否需要](t3-thread://v2/250d927d-761f-44db-a029-1426d6d5e501/7f99d65a-ac1f-4eba-bed5-aa546ec6f739) 自行维护，本仓不为下游私仓脚本留任何定制逻辑或专用接口。

## 收口清单
- 删除 `repo_diff.py`、`diff_cli.py` 及 `diff` 子命令（不再出现在 `chaoxing-fc --help` 中）。
- 删掉 `README.md` / `README.zh.md` 中触发 `check_facts.py` 的裸数字 `154` 与 `443`，同步为纯 `chaoxing-fc` 通用只读 CLI 文档。
- 修正 `skills/chaoxing-full-control/SKILL.md`（移除 `diff`/`open issues` 与失实的 `deadlines --include-ended`），对齐最终命令面。
- 删除占位模板 `questions/01-example.md`，更新 `FACTS.json`、`secrets.json`、`.gitignore` 白名单并重同步 `.venv`。
- 最终由 owner 跑带外 Ed25519 审批（`python3 zreflect/trust.py --auto`）重锚 `ANCHORS.json`、`zreflect/SEAL.json`、`knobs.json` 与 `questions/*.md`。
