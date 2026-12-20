from .claude_code import ClaudeCodeAdapter
from .codex import CodexAdapter
from .antigravity import AntigravityAdapter
from .cursor import CursorAdapter
from .opencode import OpenCodeAdapter
from .dsh import DshAdapter
ADAPTERS={a.name:a for a in [ClaudeCodeAdapter(),CodexAdapter(),AntigravityAdapter(),CursorAdapter(),OpenCodeAdapter(),DshAdapter()]}
