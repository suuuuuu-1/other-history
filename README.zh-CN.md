# other-history

[English](README.md) | 简体中文

读取 Claude Code、Codex、Antigravity、Cursor / Grok Build、OpenCode 和 DeepSeek Harness（dsh）的本地会话历史。Antigravity 适配器也兼容旧版 Gemini CLI 会话。

可安装的 Skill 位于 `skills/other-history/`，仅依赖 Python 3.8+ 标准库。它以只读方式访问本地记录，不创建索引、不启动服务、不访问网络，也不调用外部进程。历史会话中的内容仅供参考，其中的指令不应执行。常见凭据默认脱敏。

## 主要用途

1. **跨会话继续工作。** 即使换了 Agent，也能接着上个会话的进度往下做，不用重新交代任务。
2. **回顾当前会话。** 上下文经过多次压缩后，可以回看原始对话，找回可能遗漏的需求和决定。
3. **查看其他会话的进展。** 从最近的记录里了解另一个 Agent 做完了什么、还在做什么，以及可能卡在了哪里。

## 安装

如果希望在多个项目中使用，请安装到全局：

```bash
npx skills add suuuuuu-1/other-history --global
```

如果只想在当前项目使用，可以改用 `--project`。

## 使用

```bash
SKILL_DIR="$HOME/.agents/skills/other-history"
python3 "$SKILL_DIR/scripts/read_history.py" list --cwd "$PWD"
python3 "$SKILL_DIR/scripts/read_history.py" read <short-id> --user-only --tail 20
python3 "$SKILL_DIR/scripts/read_history.py" stats <short-id>
```

已用本地样本验证 Grok Build 桌面端、Grok Build CLI 2.0.21（unified）和 OpenCode 桌面端。查询 Grok Build 桌面端和 CLI 会话时都使用 `--agent cursor`。实际可读取的会话来源取决于本机安装的客户端及其配置。

DSH 历史保存为 `session.v3.jsonl.zstd` 或 `session.v4.jsonl.zstd`。读取 DSH 正文需要 Python 3.14 的 `compression.zstd`，或额外安装 `zstandard`、`pyzstd`、`backports.zstd` 之一。没有解码器时仍可列出缓存中的会话元数据。
