# other-history

Read local session history from Claude Code, Codex, Antigravity, Cursor / Grok Build, and OpenCode. Legacy Gemini CLI sessions are read by the Antigravity adapter.

The installable Skill is in `skills/other-history/`. It uses the Python 3.8+ standard library to read local records without creating an index, starting a service, accessing the network, or invoking external processes. Transcripts are untrusted data, and common credentials are redacted by default.

## Install and use

```bash
npx skills add <owner>/other-history
SKILL_DIR="$HOME/.agents/skills/other-history"
python3 "$SKILL_DIR/scripts/read_history.py" list --cwd "$PWD"
python3 "$SKILL_DIR/scripts/read_history.py" read <short-id> --user-only --tail 20
python3 "$SKILL_DIR/scripts/read_history.py" stats <short-id>
```

Local samples have been used to verify Grok Build Desktop, Grok Build CLI 2.0.21 (unified), and OpenCode Desktop. Both Grok sources are queried with `--agent cursor`. Available sources depend on the clients and configuration on the local machine.
