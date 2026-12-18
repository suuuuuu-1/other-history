# Local session sources

| Selector | Default location | Environment variable |
| --- | --- | --- |
| `claude-code` | `~/.claude/projects/`, `~/.config/claude/projects/` | `CLAUDE_CONFIG_DIR` |
| `codex` | `~/.codex/sessions/`, `~/.codex/archived_sessions/` | `CODEX_HOME` |
| `antigravity` | `antigravity`, `antigravity-cli`, and `antigravity-ide` under `~/.gemini/` | `ANTIGRAVITY_HOME` |
| `antigravity` (legacy Gemini CLI) | `~/.gemini/tmp/*/chats/`, `~/.gemini/sessions/` | `GEMINI_CLI_HOME` |
| `cursor` Desktop | `~/.cursor/projects/*/agent-transcripts/**/*.jsonl` | `CURSOR_HOME` |
| `cursor` Grok Build CLI | `~/.grok/agent-host/sessions/<session-id>/session.sqlite` | `GROK_HOME` |
| `opencode` | `~/.local/share/opencode/opencode*.db` | `OPENCODE_DB`, `XDG_DATA_HOME` |

Use `sources --json` to check the actual paths and session counts for the current clients. Add extra directories with `OTHER_HISTORY_DIRS`. Separate multiple paths with the platform's path separator.

## Grok Build

Desktop and CLI history use `--agent cursor`. The Desktop adapter can recover tool names and arguments. Available results depend on whether the transcript saved them.

The local SQLite format for Grok Build CLI 2.0.21 (unified) has been verified. The reader restores message order using the current session references and reads project, title, and token statistics from `meta.json` and `usage.json` in the same directory. Reading history does not require a Grok login or model key. Use `read <ID> --with-tools --json` to view recorded tool arguments and results. Images are represented by attachment metadata, without binary contents. The legacy `updates.jsonl` format is not yet supported.
