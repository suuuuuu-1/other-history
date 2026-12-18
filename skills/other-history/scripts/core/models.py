from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

class _DictMixin:
    def to_dict(self):
        d = asdict(self)
        for k,v in list(d.items()):
            if isinstance(v, Path): d[k] = str(v)
        return d

@dataclass
class SourceStatus(_DictMixin):
    agent: str
    path: str
    exists: bool
    session_count: int = 0
    env_var: Optional[str] = None
    notes: str = ""

@dataclass
class UserSample(_DictMixin):
    position_label: str
    timestamp: str = ""
    text: str = ""

@dataclass
class SessionMeta(_DictMixin):
    short_id: str
    session_id: str
    agent: str
    source_path: str
    locator: str = ""
    cwd: Optional[str] = None
    project_name: str = ""
    title: Optional[str] = None
    mtime: float = 0.0
    size_bytes: int = 0
    turn_count: Optional[int] = None
    is_subagent: bool = False
    is_active: bool = False
    first_user_msg: str = ""
    mid_user_samples: List[UserSample] = field(default_factory=list)
    last_user_msg: str = ""

@dataclass
class ToolBatch(_DictMixin):
    name: str
    count: int = 1
    sample_args: Optional[str] = None
    sample_output: Optional[str] = None
    status: Optional[str] = None

@dataclass
class Turn(_DictMixin):
    index: int
    role: str
    timestamp: str = ""
    ts_epoch: Optional[float] = None
    content: str = ""
    preceding_tools: List[ToolBatch] = field(default_factory=list)
    source_line: Optional[int] = None

@dataclass
class ReadResult(_DictMixin):
    meta: SessionMeta
    turns: List[Turn] = field(default_factory=list)
    trailing_tools: List[ToolBatch] = field(default_factory=list)
    total_turns: int = 0
    warnings: List[str] = field(default_factory=list)

@dataclass
class TokenUsage(_DictMixin):
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0

@dataclass
class TurnMetric(_DictMixin):
    index: int
    timestamp: str = ""
    duration_ms: Optional[float] = None
    ttft_ms: Optional[float] = None
    tool_count: int = 0
    usage: Optional[TokenUsage] = None
    started_at: Optional[float] = None
    completed_at: Optional[float] = None

@dataclass
class SessionStats(_DictMixin):
    meta: SessionMeta
    status: str = "unknown"
    seconds_since_last_event: Optional[float] = None
    model: Optional[str] = None
    context_window: Optional[int] = None
    total_usage: Optional[TokenUsage] = None
    recent_turns: List[TurnMetric] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    duration_ms: Optional[float] = None

@dataclass
class SessionCandidate(_DictMixin):
    agent: str
    path: str
    session_id: str
    locator: str = ""
    adapter: Any = None
    mtime: float = 0.0
    size_bytes: int = 0
    meta: Optional[SessionMeta] = None
