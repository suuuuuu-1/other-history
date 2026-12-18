import os
import re
from itertools import chain
from pathlib import Path

from .base import BaseAdapter, dialogue_result, set_previews, text_content, with_attachments
from scripts.core.io_utils import json_lines, json_window, normalize_cwd, parse_iso_timestamp
from scripts.core.models import (
    SessionCandidate, SessionMeta, SessionStats, SourceStatus, TokenUsage,
    ToolBatch, Turn, TurnMetric,
)


_PREVIEW = 128 * 1024
_SKIP = re.compile(rb'^\s*\{\s*"type"\s*:\s*"(?:api-request[^"]*|file-history-[^"]*|atis-latch)"')


def _keep(raw):
    return not _SKIP.match(raw)


def _message(row):
    msg = row.get('message')
    return msg if isinstance(msg, dict) else {}


def _dialogue(row):
    if row.get('isMeta') or row.get('isSidechain'):
        return ''
    content = _message(row).get('content') or row.get('message') or row.get('content') or row.get('text')
    if not isinstance(content, list):
        return text_content(content)
    text = text_content([x for x in content if isinstance(x, str)
                         or isinstance(x, dict) and x.get('type', 'text') == 'text'])
    files = []
    for item in content:
        if isinstance(item, dict) and item.get('type') == 'image':
            source = item.get('source') or {}
            mime = source.get('media_type') if isinstance(source, dict) else None
            files.append({'name': item.get('name'), 'mime': mime})
    return with_attachments(text, files)


def _tools(row):
    if row.get('type') == 'tool_use':
        yield ToolBatch(str(row.get('name') or 'tool'))
    content = _message(row).get('content')
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get('type') == 'tool_use':
                yield ToolBatch(str(item.get('name') or 'tool'))


def _usage(rows):
    usage = TokenUsage()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        usage.input_tokens += int(raw.get('inputTokens') or raw.get('input_tokens') or 0)
        usage.output_tokens += int(raw.get('outputTokens') or raw.get('output_tokens') or 0)
        usage.cache_read_tokens += int(raw.get('cacheReadInputTokens') or raw.get('cache_read_input_tokens') or 0)
        usage.cache_creation_tokens += int(raw.get('cacheCreationInputTokens') or raw.get('cache_creation_input_tokens') or 0)
    usage.total_tokens = sum((usage.input_tokens, usage.output_tokens,
                              usage.cache_read_tokens, usage.cache_creation_tokens))
    return usage


class ClaudeCodeAdapter(BaseAdapter):
    name = 'claude-code'
    env_var = 'CLAUDE_CONFIG_DIR'

    def roots(self, extra_dirs=None):
        if os.getenv(self.env_var):
            roots = [Path(os.environ[self.env_var]) / 'projects']
        else:
            roots = [Path.home() / '.claude/projects', Path.home() / '.config/claude/projects']
        roots.extend(p for a, p in extra_dirs or [] if a in (None, self.name))
        return list(dict.fromkeys(roots))

    @staticmethod
    def _paths(root):
        return (p for p in root.rglob('*.jsonl') if 'subagents' not in p.parts)

    def probe_sources(self, extra_dirs=None):
        return [SourceStatus(self.name, str(p), p.exists(),
                             sum(1 for _ in self._paths(p)), self.env_var)
                for p in self.roots(extra_dirs)]

    def discover(self, extra_dirs=None):
        out = []
        for root in self.roots(extra_dirs):
            for path in self._paths(root):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                out.append(SessionCandidate(
                    self.name, str(path), path.stem, str(path), adapter=self,
                    mtime=stat.st_mtime, size_bytes=stat.st_size,
                ))
        return out

    def peek_meta(self, candidate):
        if candidate.meta:
            return candidate.meta
        path = Path(candidate.path)
        stat = path.stat()
        size = stat.st_size
        records = json_window(path, size, _PREVIEW, keep=_keep)
        if size > _PREVIEW:
            records = chain(records, json_window(path, size, min(_PREVIEW, size - _PREVIEW),
                                                 tail=True, keep=_keep))
        users = []
        cwd = title = sid = None
        for row in records:
            cwd = cwd or normalize_cwd(row.get('cwd'))
            sid = sid or row.get('sessionId')
            if row.get('type') == 'ai-title':
                title = row.get('aiTitle') or row.get('title')
            if row.get('type') == 'user':
                text = _dialogue(row)
                if text.strip():
                    users.append(text)
        sid = sid if isinstance(sid, str) and sid else candidate.session_id
        candidate.session_id = sid
        candidate.meta = set_previews(SessionMeta(
            sid[:8], sid, self.name, str(path), str(path), cwd,
            Path(cwd).name if cwd else path.parent.name, title, stat.st_mtime, size,
            is_subagent='subagents' in path.parts,
        ), users)
        return candidate.meta

    def read_session(self, candidate, with_tools=False, dialogue_only=False):
        meta = self.peek_meta(candidate)
        turns, pending = [], []
        for line, row in json_lines(candidate.path, keep=_keep):
            role = row.get('type')
            if row.get('isSidechain') or row.get('isMeta'):
                continue
            if role in ('user', 'assistant'):
                text = _dialogue(row)
                if text.strip():
                    ep, stamp = parse_iso_timestamp(row.get('timestamp'))
                    turns.append(Turn(len(turns) + 1, role, stamp, ep, text, pending, line))
                    pending = []
            if with_tools and not dialogue_only:
                pending.extend(_tools(row))
        return dialogue_result(meta, turns, pending)

    def read_stats(self, candidate, last_n=5):
        meta = self.peek_meta(candidate)
        # 同一个响应可以拆成多条 assistant 记录。以 message.id 合并用量。
        for budget in (2 * 1024 * 1024, 8 * 1024 * 1024):
            rows = json_window(candidate.path, meta.size_bytes, budget, tail=True, keep=_keep)
            responses = {}
            model = snapshot = duration = None
            status = 'unknown'
            for row in rows:
                if row.get('isSidechain') or row.get('isMeta'):
                    continue
                kind = row.get('type')
                if kind == 'cost-state':
                    values = row.get('modelUsage')
                    if isinstance(values, dict) and values:
                        snapshot = _usage(values.values())
                    duration = row.get('totalDuration')
                elif kind == 'assistant':
                    msg = _message(row)
                    if msg.get('model') == '<synthetic>':
                        continue
                    model = msg.get('model') or model
                    key = msg.get('id') or row.get('uuid') or len(responses)
                    metric = responses.setdefault(key, TurnMetric(len(responses) + 1))
                    metric.timestamp = parse_iso_timestamp(row.get('timestamp'))[1]
                    metric.tool_count += sum(1 for _ in _tools(row))
                    if msg.get('usage'):
                        metric.usage = _usage([msg['usage']])
                    stop = msg.get('stop_reason')
                    status = 'completed' if stop in ('end_turn', 'stop_sequence') else 'unknown'
                    if stop == 'max_tokens':
                        status = 'truncated'
                elif kind == 'user' and _dialogue(row).strip():
                    status = 'unknown'
                elif kind == 'system' and row.get('subtype') == 'turn_duration' and responses:
                    responses[next(reversed(responses))].duration_ms = row.get('durationMs')
            if meta.size_bytes <= budget or model and len(responses) >= last_n:
                break
        notes = []
        if meta.size_bytes > budget:
            notes.append('近期响应来自文件尾部窗口。')
        if snapshot is not None:
            notes.append('累计用量与时长取自客户端最近的 cost-state 快照。')
        elif meta.size_bytes <= budget:
            usages = [m.usage for m in responses.values() if m.usage]
            if usages:
                snapshot = TokenUsage(**{key: sum(getattr(u, key) for u in usages)
                                         for key in vars(usages[0])})
        return SessionStats(meta, status, model=model, total_usage=snapshot,
                            recent_turns=list(responses.values())[-last_n:] if last_n else [],
                            notes=notes, duration_ms=duration)
