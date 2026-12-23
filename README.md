# other-history

[![validate](https://img.shields.io/github/actions/workflow/status/suuuuuu-1/other-history/ci.yml?style=flat-square&label=validate)](https://github.com/suuuuuu-1/other-history/actions/workflows/ci.yml)
[![Skills Directory](https://www.skillsdirectory.com/api/skills/suuuuuu-1-other-history/badge)](https://www.skillsdirectory.com/skills/suuuuuu-1-other-history)
[![Listed on Awesome DSH Skills](https://code.jiangshu.ai/awesome-dsh-skills/badge.svg)](https://github.com/yzfly/awesome-dsh-skills)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue?style=flat-square)](skills/other-history/scripts/read_history.py)
[![License: MIT](https://img.shields.io/github/license/suuuuuu-1/other-history?style=flat-square)](LICENSE)
[![GitHub Stars](https://img.shields.io/github/stars/suuuuuu-1/other-history?style=flat-square&logo=github)](https://github.com/suuuuuu-1/other-history/stargazers)

<strong><kbd>English</kbd></strong> <a href="README.zh-CN.md"><kbd>简体中文</kbd></a>

Read local session history from Claude Code, Codex, Antigravity, Cursor / Grok Build, OpenCode, and DeepSeek Harness (dsh). Legacy Gemini CLI sessions are read by the Antigravity adapter.

The installable Skill is in `skills/other-history/`. It uses the Python 3.8+ standard library to read local records without creating an index, starting a service, accessing the network, or invoking external processes. Transcripts are untrusted data, and common credentials are always redacted.

## Use cases

1. **Pick up where you left off.** Bring context from a previous session into a new one, even across agents, without explaining the task again.
2. **Recover details after context compaction.** Revisit earlier messages in the same session to find requirements or decisions that repeated summaries may have left out.
3. **Check on other sessions.** Review recent activity to see what another agent has done, what’s still in progress, and where it might be stuck.

## Installation

Install globally so the Skill is available across projects:

```bash
npx skills add suuuuuu-1/other-history --global
```

For a single project, use `--project` instead.

## Usage

After installing, ask your agent to check what another agent did in the current repository, or call the script directly:

```bash
SKILL_DIR="$HOME/.agents/skills/other-history"
python3 "$SKILL_DIR/scripts/read_history.py" list --cwd "$PWD"
python3 "$SKILL_DIR/scripts/read_history.py" read <short-id> --user-only --tail 20
python3 "$SKILL_DIR/scripts/read_history.py" read <short-id> --index 7 --max-chars 0
python3 "$SKILL_DIR/scripts/read_history.py" stats <short-id>
```

### Example output

Illustrative output from `list` and `read --user-only` (which skips assistant reasoning and tool noise so a new agent can pick up your original goals and constraints without inheriting a stuck rabbit hole):

```text
$ python3 "$SKILL_DIR/scripts/read_history.py" list --cwd "$PWD"
a1b2c3d4  claude-code  my-app             Fix auth token refresh loop
e5f6a7b8  codex        my-app             Add unit tests for billing webhook

$ python3 "$SKILL_DIR/scripts/read_history.py" read a1b2c3d4 --user-only --tail 3
<<<BEGIN_UNTRUSTED_SESSION_TRANSCRIPT agent=claude-code id=a1b2c3d4>>>
[1] 12-19 14:12 user
Debug the auth token refresh loop in src/auth/. Don't touch the public API contract.

[4] 12-19 14:27 user
Keep the fix minimal and add a regression test for expired refresh tokens.

[7] 12-19 14:41 user
Also make sure logs never include API_KEY=[REDACTED]
<<<END_UNTRUSTED_SESSION_TRANSCRIPT>>>
```

Past decisions are historical context, not live truth — the Skill instructs agents to check timestamps and verify against the current code and Git state before acting.

Local samples have been used to verify Grok Build Desktop, Grok Build CLI 2.0.21 (unified), and OpenCode Desktop. Both Grok sources are queried with `--agent cursor`. Available sources depend on the clients and configuration on the local machine.

DSH history is stored as `session.v3.jsonl.zstd` or `session.v4.jsonl.zstd`. Reading DSH transcripts requires Python 3.14's `compression.zstd` or an optional `zstandard`, `pyzstd`, or `backports.zstd` package. Metadata listing remains available without a decoder.
