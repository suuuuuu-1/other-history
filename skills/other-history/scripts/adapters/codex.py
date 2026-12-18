import hashlib
import os
import re
import time
from pathlib import Path

from .base import BaseAdapter, dialogue_result, set_previews, text_content, with_attachments
from scripts.core.io_utils import json_lines, normalize_cwd, parse_iso_timestamp, json_window
from scripts.core.models import (
    SessionCandidate, SessionMeta, SessionStats, SourceStatus, TokenUsage,
    ToolBatch, Turn, TurnMetric,
)

_UUID = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$", re.I)
_INJECTED = (
    '# AGENTS.md instructions', '<environment_context>', '<permissions instructions>',
    '<shell_command>', '<system-', 'You are Codex', '## Skills',
    '<multi_agent_role>', '<developer>', '<skill>\n<name>',
)
_HEADER = re.compile(
    rb'^\s*\{\s*(?:"timestamp"\s*:\s*"[^"]*"\s*,\s*)?(?:"ordinal"\s*:\s*\d+\s*,\s*)?'
    rb'"type"\s*:\s*"(\w+)"(?:\s*,\s*"payload"\s*:\s*\{\s*"type"\s*:\s*"(\w+)")?'
)
_CALLS = (b'function_call', b'custom_tool_call', b'tool_call')
_GUARDIAN = 'The following is the Codex agent history whose request'
_ENVELOPE = re.compile(
    r'^\s*<(external_codex_apps_[\w-]+|external_browser_tabs|'
    r'send_user_message_question_reply|in-app-browser-context)(?:\s[^>]*)?>'
    r'[\s\S]*?</\1>\s*'
)
_PREVIEW_BYTES = 256 * 1024
_STATS_BYTES = 2 * 1024 * 1024


def _dict(value):
    return value if isinstance(value, dict) else {}


def _keep_dialogue(raw, tools=False, preview=False):
    match = _HEADER.match(raw)
    if not match:
        return True
    kind, subtype = match.groups()
    if kind == b'session_meta':
        return preview
    return kind == b'response_item' and (
        subtype in (None, b'message') or tools and subtype in _CALLS
    )


def _keep_stats(raw):
    match = _HEADER.match(raw)
    if not match:
        return True
    kind, subtype = match.groups()
    if kind == b'event_msg':
        return subtype in (None, b'task_started', b'task_complete', b'turn_aborted',
                           b'token_count', b'token_usage_record')
    return kind in (b'turn_context', b'token_usage_record')


def _first_meta(rows):
    return next((_dict(row.get('payload')) for row in rows
                 if row.get('type') == 'session_meta'), {})


def _metadata_row(path):
    return _first_meta(json_window(path, path.stat().st_size, 1024 * 1024))


def native_id(path, metadata=None):
    match = _UUID.search(path.stem)
    if match:
        return match.group(1).lower()
    info = _metadata_row(path) if metadata is None else metadata
    sid = info.get('id') or info.get('session_id')
    if isinstance(sid, str) and sid:
        return sid
    return hashlib.sha1(str(path.resolve()).encode('utf-8')).hexdigest()[:12]


def _subagent(meta):
    source = meta.get('source')
    return (
        meta.get('thread_source') in ('subagent', 'guardian', 'guardian_review')
        or isinstance(source, dict) and ('subagent' in source or 'guardian' in source)
        or isinstance(source, str) and source in ('subagent', 'guardian')
    )


def _dialogue(row):
    if row.get('type') != 'response_item':
        return None, ''
    payload = _dict(row.get('payload'))
    role = payload.get('role')
    if role not in ('user', 'assistant'):
        return None, ''
    content = payload.get('content') or payload.get('text')
    text = text_content(content)
    if role == 'user':
        while True:
            stripped = _ENVELOPE.sub('', text, count=1)
            if stripped == text:
                break
            text = stripped
    if role == 'user' and isinstance(content, list):
        files = [item for item in content if isinstance(item, dict)
                 and item.get('type') in ('input_image', 'image')]
        if files:
            text = with_attachments(text, files)
    if role == 'user' and text.lstrip().startswith(_INJECTED):
        return None, ''
    return role, text if text.strip() else ''


def _number(value):
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return value if isinstance(value, (int, float)) else None


def _usage(value):
    if not isinstance(value, dict) or not value:
        return None
    def count(*keys):
        return next((int(n) for key in keys if (n := _number(value.get(key))) is not None), 0)
    return TokenUsage(
        input_tokens=count('input_tokens'),
        cache_read_tokens=count('cached_input_tokens', 'cache_read_input_tokens', 'cache_read_tokens'),
        cache_creation_tokens=count('cache_write_input_tokens', 'cache_creation_input_tokens'),
        output_tokens=count('output_tokens'),
        total_tokens=count('total_tokens') if 'total_tokens' in value else count('input_tokens') + count('output_tokens'),
    )


class CodexAdapter(BaseAdapter):
    name = 'codex'
    env_var = 'CODEX_HOME'

    def roots(self, extra_dirs=None):
        root = Path(os.getenv(self.env_var, Path.home() / '.codex'))
        roots = [root / 'sessions', root / 'archived_sessions']
        roots.extend(p for agent, p in extra_dirs or [] if agent in (None, self.name))
        return list(dict.fromkeys(roots))

    def probe_sources(self, extra_dirs=None):
        return [SourceStatus(self.name, str(p), p.exists(),
                             sum(1 for _ in p.rglob('rollout-*.jsonl')), self.env_var)
                for p in self.roots(extra_dirs)]

    def discover(self, extra_dirs=None):
        out = []
        for root in self.roots(extra_dirs):
            for path in root.rglob('rollout-*.jsonl'):
                try:
                    stat = path.stat()
                    out.append(SessionCandidate(
                        self.name, str(path), native_id(path), str(path),
                        adapter=self, mtime=stat.st_mtime, size_bytes=stat.st_size,
                    ))
                except OSError:
                    continue
        return out

    def peek_meta(self, candidate):
        if candidate.meta:
            return candidate.meta
        path = Path(candidate.path)
        stat = path.stat()
        size = stat.st_size
        head = list(json_window(path, size, _PREVIEW_BYTES,
                                keep=lambda raw: _keep_dialogue(raw, preview=True)))
        info = _first_meta(head) or _metadata_row(path)
        sid = native_id(path, info)
        cwd = normalize_cwd(info.get('cwd'))
        complete = size <= _PREVIEW_BYTES
        rows = head
        if not complete:
            rows.extend(json_window(path, size, min(_PREVIEW_BYTES, size - _PREVIEW_BYTES),
                                    tail=True, keep=_keep_dialogue))
        users = []
        count = 0
        for row in rows:
            role, txt = _dialogue(row)
            if txt:
                count += 1
                if role == 'user':
                    users.append(txt)
        candidate.session_id = sid
        guardian = bool(users and users[0].lstrip().startswith(_GUARDIAN))
        candidate.meta = set_previews(SessionMeta(
            sid[:8], sid, self.name, str(path), str(path), cwd,
            Path(cwd).name if cwd else path.parent.name, info.get('title'),
            stat.st_mtime, size, count if complete else None, _subagent(info) or guardian,
        ), users)
        return candidate.meta

    def read_session(self, candidate, with_tools=False, dialogue_only=False):
        meta = self.peek_meta(candidate)
        with_tools = with_tools and not dialogue_only
        turns, pending = [], []
        for line, row in json_lines(candidate.path, keep=lambda raw: _keep_dialogue(raw, with_tools)):
            role, text = _dialogue(row)
            if role and text:
                ep, stamp = parse_iso_timestamp(row.get('timestamp'))
                turns.append(Turn(len(turns) + 1, role, stamp, ep, text, pending, line))
                pending = []
            elif with_tools and row.get('type') == 'response_item':
                payload = _dict(row.get('payload'))
                if payload.get('type') in ('function_call', 'custom_tool_call', 'tool_call'):
                    pending.append(ToolBatch(str(payload.get('name') or payload['type'])))
        return dialogue_result(meta, turns, pending)

    def read_stats(self, candidate, last_n=5):
        meta = self.peek_meta(candidate)
        path = Path(candidate.path)
        notes = []
        # 先读尾部。有的对话最后一条响应很大，扩大窗口才能拿到对应的模型设置。
        for budget in (_STATS_BYTES, 8 * 1024 * 1024):
            model, context, total, status, event_time, metrics = self._tail_stats(
                json_window(path, meta.size_bytes, budget, tail=True, keep=_keep_stats)
            )
            if (model and len(metrics) >= last_n and total) or meta.size_bytes <= budget:
                break
        if meta.size_bytes > budget:
            notes.append('近期指标来自文件尾部窗口。')
        elapsed = max(0.0, time.time() - event_time) if event_time is not None else None
        if status == 'running' and (elapsed is None or elapsed >= 180):
            status = 'unknown'
        return SessionStats(
            meta, status, seconds_since_last_event=elapsed, model=model,
            context_window=context, total_usage=total,
            recent_turns=metrics[-last_n:] if last_n > 0 else [], notes=notes,
        )

    @staticmethod
    def _tail_stats(rows):
        model = context = total = event_time = None
        status = 'unknown'
        turns = {}
        last_usage = None
        starts = {}
        thread_usage = None
        for row in rows:
            kind = row.get('type')
            payload = _dict(row.get('payload'))
            if kind == 'turn_context':
                model = payload.get('model') or model
                context = _number(payload.get('model_context_window')) or context
                continue
            if kind == 'token_usage_record':
                model = payload.get('model') or model
                thread_usage = _usage(payload.get('thread_token_usage')) or thread_usage
                last_usage = _usage(payload.get('usage')) or last_usage
                continue
            if kind != 'event_msg':
                continue
            event = payload if payload.get('type') else _dict(payload.get('msg'))
            event_type = event.get('type')
            if event_type not in (
                'task_started', 'task_complete', 'turn_aborted', 'token_count', 'token_usage_record',
            ):
                continue
            ep, stamp = parse_iso_timestamp(row.get('timestamp'))
            ep = ep if ep is not None else _number(event.get('completed_at') or event.get('started_at'))
            if ep is not None:
                event_time = ep
                if not stamp:
                    _, stamp = parse_iso_timestamp(ep)
            model = event.get('model') or model
            if event_type in ('token_count', 'token_usage_record'):
                info = _dict(event.get('info')) or event
                # total_token_usage 是累计快照，保留最后一次，避免重复累加。
                total = _usage(info.get('total_token_usage')) or total
                last_usage = _usage(info.get('last_token_usage')) or last_usage
                context = _number(info.get('model_context_window')) or context
                continue
            key = event.get('turn_id') or ('legacy', len(turns))
            if event_type == 'task_started':
                starts[key] = _number(event.get('started_at'))
                context = _number(event.get('model_context_window')) or context
                status = 'running'
                last_usage = None
                continue
            status = 'completed' if event_type == 'task_complete' else 'aborted'
            duration = _number(event.get('duration_ms'))
            start = _number(event.get('started_at'))
            if start is None:
                start = starts.get(key)
            end = _number(event.get('completed_at'))
            if duration is None and start is not None and end is not None and end >= start:
                duration = (end - start) * 1000
            turns[key] = TurnMetric(
                turns[key].index if key in turns else len(turns) + 1,
                stamp, duration_ms=duration, ttft_ms=_number(event.get('time_to_first_token_ms')),
                usage=last_usage, started_at=start, completed_at=end,
            )
            last_usage = None
        metrics = list(turns.values())
        return model, context, total or thread_usage, status, event_time, metrics
