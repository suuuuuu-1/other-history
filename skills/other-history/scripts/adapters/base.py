import re
from abc import ABC, abstractmethod
from pathlib import Path

from scripts.core.io_utils import binary_contains_head_tail
from scripts.core.models import ReadResult, SessionStats, TurnMetric, UserSample


class BaseAdapter(ABC):
    name = 'base'
    env_var = ''

    @abstractmethod
    def probe_sources(self, extra_dirs=None):
        ...

    @abstractmethod
    def discover(self, extra_dirs=None):
        ...

    @abstractmethod
    def peek_meta(self, candidate):
        ...

    def contains_query(self, candidate, query_lower):
        try:
            path = Path(candidate.path)
            return binary_contains_head_tail(path, path.stat().st_size, query_lower.lower())
        except OSError:
            return False

    @abstractmethod
    def read_session(self, candidate, with_tools=False, dialogue_only=False):
        ...

    def read_stats(self, candidate, last_n=5):
        result = self.read_session(candidate, with_tools=True)
        metrics = [TurnMetric(t.index, t.timestamp, tool_count=len(t.preceding_tools))
                   for t in result.turns[-last_n:]]
        return SessionStats(result.meta, recent_turns=metrics)


def text_content(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        texts = (text_content(x.get('text') if isinstance(x, dict) else x) for x in value)
        return '\n'.join(text for text in texts if text)
    if isinstance(value, dict):
        return text_content(value.get('text') or value.get('content'))
    return '' if value is None else str(value)


def set_previews(meta, users):
    meta.first_user_msg = users[0] if users else ''
    meta.last_user_msg = users[-1] if users else ''
    meta.mid_user_samples = [
        UserSample(f'mid{i}', '', users[i * len(users) // 3])
        for i in (1, 2) if len(users) > i + 1
    ]
    return meta


def dialogue_result(meta, turns, pending):
    meta.turn_count = len(turns)
    set_previews(meta, [t.content for t in turns if t.role == 'user'])
    return ReadResult(meta, turns, pending, len(turns))


def with_attachments(text, files):
    """只展示附件元数据。不得打开转录中的路径或展开内嵌数据。"""
    labels = []
    for item in files:
        if not isinstance(item, dict):
            continue
        path = item.get("name") or item.get("path")
        name = "unnamed"
        if isinstance(path, str) and not path.lower().startswith("data:"):
            name = path.replace("\\", "/").rsplit("/", 1)[-1] or name
        mime = item.get("mime") or item.get("mimeType")
        if not isinstance(mime, str) or not re.fullmatch(r"[\w.+-]+/[\w.+-]+", mime):
            mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                    ".webp": "image/webp", ".gif": "image/gif"}.get(Path(name).suffix.lower())
        label = f"{name} ({mime})" if mime else name
        labels.append(label)
    if not labels:
        return text
    suffix = "[attachments: " + ", ".join(labels) + "]"
    return f"{text}\n{suffix}" if text else suffix
