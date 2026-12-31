```json
{
  "status": "resolved",
  "settling": {
    "kind": "command",
    "steps": [
      {
        "argv": [
          "{python}",
          "reflect-local/hook.py",
          "--selftest"
        ]
      }
    ]
  }
}
```

# Q22: 在 `reflect-local/hook.py` 强制同提交同步 `README.md`、`README.zh.md` 与 `SKILL.md`

## 立案背景
为避免双语 `README*.md` 与 `skills/chaoxing-full-control/SKILL.md` 再次各自漂移，需要在提交钩子 `reflect-local/hook.py` 内强制三者同进同出。

## 验收标准
- 在 `reflect-local/hook.py` 新增纯函数 `readme_skill_sync_problems(staged)` 并在 `run_commit`（pre-commit）中执行：
  - 若本次 staged 文件未触及 `README.md`、`README.zh.md`、`skills/chaoxing-full-control/SKILL.md` 中任一文件 → 放行；
  - 若触及其中任意 1～2 个而未同时 stage 其余文件 → 打印缺失清单与修法提示并返回非零拦截提交；
  - 三者同时 staged → 放行。
- 提供 `python3 reflect-local/hook.py --selftest` 覆盖全部 4 种场景（全未改 / 只改 README / 只改 SKILL / 三者齐改）。
- 顺手补齐 `skills/chaoxing-full-control/SKILL.md` 中 `pan` 的 `--page` / `--size` 说明（`Q15` 遗漏）。
