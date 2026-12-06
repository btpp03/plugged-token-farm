# plugged-token-farm

每天自动刷 plugged.host 面板 token（续 panel access 用）。

## 原理
1. 从住宅订阅拉 vless 节点 → 生成 sing-box 配置 → 起本地 socks 出口
2. `POST /api/client/account/tokens/earn` 拿赞助链接
3. SeleniumBase UC + 住宅 SOCKS 出去过 Turnstile / 倒计时 → 拿 claim URL
4. 浏览器 CDP 注入 panel cookie 打开 claim URL 完成兑换
5. 领每日 streak

## Secrets（Settings → Secrets and variables → Actions）
| 名称 | 说明 |
|---|---|
| `PLUGGED_COOKIE` | `calagopus_session` 的值（浏览器 F12 → Cookie） |
| `PLUGGED_SUB_URL` | 住宅订阅地址（v2rayN UA 可拉） |
| `TG_BOT_TOKEN` | 可选，跑完发 Telegram 简报 |
| `TG_CHAT_ID` | 可选，收简报的 chat id |

## 触发
- 每天 04:10 UTC（12:10 北京）自动跑
- 或 Actions → 本 workflow → Run workflow 手动

## 备注
- 免费档住宅节点有限速，跑量大可能失败；每日 cuty 2 + adfocus 4 + streak ≈ 6 token，续期需 5/30天，够用
- cookie 失效时 job 会 FATAL 退出，需更新 secret
