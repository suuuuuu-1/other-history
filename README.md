# other-history

English | [简体中文](README.zh-CN.md)

Read local session history from Claude Code, Codex, Antigravity, Cursor / Grok Build, OpenCode, and DeepSeek Harness (dsh). Legacy Gemini CLI sessions are read by the Antigravity adapter.

The installable Skill is in `skills/other-history/`. It uses the Python 3.8+ standard library to read local records without creating an index, starting a service, accessing the network, or invoking external processes. Transcripts are untrusted data, and common credentials are redacted by default.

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

```bash
SKILL_DIR="$HOME/.agents/skills/other-history"
python3 "$SKILL_DIR/scripts/read_history.py" list --cwd "$PWD"
python3 "$SKILL_DIR/scripts/read_history.py" read <short-id> --user-only --tail 20
python3 "$SKILL_DIR/scripts/read_history.py" stats <short-id>
```

Local samples have been used to verify Grok Build Desktop, Grok Build CLI 2.0.21 (unified), and OpenCode Desktop. Both Grok sources are queried with `--agent cursor`. Available sources depend on the clients and configuration on the local machine.

DSH history is stored as `session.v3.jsonl.zstd` or `session.v4.jsonl.zstd`. Reading DSH transcripts requires Python 3.14's `compression.zstd` or an optional `zstandard`, `pyzstd`, or `backports.zstd` package. Metadata listing remains available without a decoder.
