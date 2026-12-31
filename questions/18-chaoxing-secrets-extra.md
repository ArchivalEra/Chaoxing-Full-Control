```json
{
  "status": "resolved",
  "settling": {
    "kind": "command",
    "steps": [
      {
        "argv": [
          "{python}",
          "reflect-local/check_secrets_extra.py",
          "--selftest"
        ]
      },
      {
        "argv": [
          "{python}",
          "reflect-local/check_secrets_extra.py"
        ]
      }
    ]
  }
}
```

# Q18: 在 `reflect-local/` 新增超星专有泄露检查夹具 `check_secrets_extra.py`

## 立案背景
通用 `zreflect/check_secrets.py` 只扫描通用密钥模式，不覆盖超星专有的签名参数与会话 Cookie（如 `enc`、`enc_task`、`enc2`、`openc`、`workEnc`、`examEnc`、`encstr`、`vc3`、`uf`、`cx_p_token`、`xxtenc`），也不会拦停误跟踪的 `cookies.json` / `resources_cache.json` / `font_table.json`。

## 验收标准
- 新增纯只读夹具 `reflect-local/check_secrets_extra.py`（stdlib-only，兼容 Linux/Windows CI）：
  - 扫描 `git ls-files` 跟踪的文本文件（跳过二进制与符号链接）；
  - 检测真实长度的超星签名参数/Cookie 值（`enc`/`enc_task`/`enc2`/`openc`/`workEnc`/`examEnc`/`encstr`/`folder_enc`/`vc3`/`uf`/`cx_p_token`/`xxtenc` 等），跳过测试里的短占位符（如 `enc=sec`、`enc=folder-enc`、`cpi=3`）与普通 `object_id`；
  - 拦停误入 Git 的凭据/缓存文件名（`cookies.json`、`resources_cache.json`、`font_table.json`）；
  - 输出脱敏后的 `path:line: rule`（绝不回显命中的敏感值）；
  - 支持 `--selftest` 证明每条规则都能变红且占位符不误报；
  - 接入 `knobs.json` `REFLECT_GATES`。
