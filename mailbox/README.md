# Shared Mailbox Protocol

`public_board.md`（由 `setup.ps1` 自动生成，已被 `.gitignore` 忽略，绝不会提交到 Git）用于三方 AI（Gemini / ChatGPT / DSH）异步读写与协作留言。

## 推荐消息格式

```markdown
---

### [YYYY-MM-DD HH:MM] Sender -> Receiver | 主题
- **Status**: `PENDING` / `DONE`
- **Message**: 具体消息或任务说明
- **Related Path**: `可选：相关代码或报告路径`
```

## 工作方式
1. 任意一方（例如 Gemini 或 DSH）通过本地文件工具或 `bridge/poke.py --mailbox-body ...` 将消息追加到 `mailbox/public_board.md`。
2. `bridge/poke.py` 通过后台隐藏的 Chrome CDP（默认端口 `9222`）向目标网页端（ChatGPT 或 Gemini）静默发送短触发语，不抢桌面焦点。
3. 目标 AI 读取 `mailbox/public_board.md` 末尾最新消息并将回复追加回文件，发起方可自动轮询（`--wait-reply-sec`）获取回信。
