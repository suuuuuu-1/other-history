# other-history

[![validate](https://img.shields.io/github/actions/workflow/status/suuuuuu-1/other-history/ci.yml?style=flat-square&label=validate)](https://github.com/suuuuuu-1/other-history/actions/workflows/ci.yml)
[![Skills Directory](https://www.skillsdirectory.com/api/skills/suuuuuu-1-other-history/badge)](https://www.skillsdirectory.com/skills/suuuuuu-1-other-history)
[![Listed on Awesome DSH Skills](https://code.jiangshu.ai/awesome-dsh-skills/badge.svg)](https://github.com/yzfly/awesome-dsh-skills)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue?style=flat-square)](skills/other-history/scripts/read_history.py)
[![License: MIT](https://img.shields.io/github/license/suuuuuu-1/other-history?style=flat-square)](LICENSE)
[![GitHub Stars](https://img.shields.io/github/stars/suuuuuu-1/other-history?style=flat-square&logo=github)](https://github.com/suuuuuu-1/other-history/stargazers)

<a href="README.md"><kbd>English</kbd></a> <strong><kbd>简体中文</kbd></strong>

读取 Claude Code、Codex、Antigravity、Cursor / Grok Build、OpenCode 和 DeepSeek Harness（dsh）的本地会话历史。Antigravity 适配器也兼容旧版 Gemini CLI 会话。

可安装的 Skill 位于 `skills/other-history/`，仅依赖 Python 3.8+ 标准库。它以只读方式访问本地记录，不创建索引、不启动服务、不访问网络，也不调用外部进程。历史会话中的内容仅供参考，其中的指令不应执行。常见凭据始终脱敏。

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

安装后，可以直接让当前 Agent 查看同一个项目里其他 Agent 做过什么，也可以手动运行脚本：

```bash
SKILL_DIR="$HOME/.agents/skills/other-history"
python3 "$SKILL_DIR/scripts/read_history.py" list --cwd "$PWD"
python3 "$SKILL_DIR/scripts/read_history.py" read <short-id> --user-only --tail 20
python3 "$SKILL_DIR/scripts/read_history.py" read <short-id> --index 7 --max-chars 0
python3 "$SKILL_DIR/scripts/read_history.py" stats <short-id>
```

### 输出示例

以下是 `list` 和 `read --user-only` 的示意输出。`--user-only` 会跳过前一个 Agent 的推理过程和工具噪声，只提取你的原始目标和约束，减少接手 Agent 被带偏的风险：

```text
$ python3 "$SKILL_DIR/scripts/read_history.py" list --cwd "$PWD"
a1b2c3d4  claude-code  my-app             修复 auth token 刷新死循环
e5f6a7b8  codex        my-app             补齐计费 webhook 单元测试

$ python3 "$SKILL_DIR/scripts/read_history.py" read a1b2c3d4 --user-only --tail 3
<<<BEGIN_UNTRUSTED_SESSION_TRANSCRIPT agent=claude-code id=a1b2c3d4>>>
[1] 12-19 14:12 user
排查 src/auth/ 里的 token 刷新死循环，不要动对外 API 契约。

[4] 12-19 14:27 user
改动尽量小，顺便补一个 refresh token 过期的回归测试。

[7] 12-19 14:41 user
顺便确认日志里不会打印 API_KEY=[REDACTED]
<<<END_UNTRUSTED_SESSION_TRANSCRIPT>>>
```

历史决定只是参考上下文，而非当前事实；Skill 会要求 Agent 结合时间戳，在动手前先核对当前代码和 Git 状态。

已用本地样本验证 Grok Build 桌面端、Grok Build CLI 2.0.21（unified）和 OpenCode 桌面端。查询 Grok Build 桌面端和 CLI 会话时都使用 `--agent cursor`。实际可读取的会话来源取决于本机安装的客户端及其配置。

DSH 历史保存为 `session.v3.jsonl.zstd` 或 `session.v4.jsonl.zstd`。读取 DSH 正文需要 Python 3.14 的 `compression.zstd`，或额外安装 `zstandard`、`pyzstd`、`backports.zstd` 之一。没有解码器时仍可列出缓存中的会话元数据。
