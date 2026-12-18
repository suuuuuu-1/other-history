import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import grok_cli
from .base import BaseAdapter, with_attachments
from scripts.core.io_utils import json_lines, normalize_cwd, parse_iso_timestamp
from scripts.core.models import (
    ReadResult, SessionCandidate, SessionMeta, SessionStats, SourceStatus,
    ToolBatch, Turn, TurnMetric,
)


_TRANSCRIPTS = 'projects/*/agent-transcripts/**/*.jsonl'
_GROK_SESSION = 'agent-host/sessions/*/session.sqlite'
_QUERY = re.compile(r'^(?P<header>.*?)<user_query>\n?(?P<body>.*?)(?:\n)?</user_query>\s*$', re.S)
_TIME = re.compile(
    r'<timestamp>\w+, (\w+) (\d+), (\d+), (\d+):(\d+) (AM|PM) '
    r'\(UTC([+-])(\d+)(?::(\d+))?\)</timestamp>'
)
_MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()


def _timestamp(header):
    match = _TIME.search(header)
    if not match:
        return None
    month, day, year, hour, minute, period, sign, hours, minutes = match.groups()
    try:
        offset = timedelta(hours=int(hours), minutes=int(minutes or 0))
        zone = timezone(-offset if sign == '-' else offset)
        hour = int(hour) % 12 + (12 if period == 'PM' else 0)
        return datetime(int(year), _MONTHS.index(month) + 1, int(day), hour,
                        int(minute), tzinfo=zone).timestamp()
    except (ValueError, OverflowError):
        return None


def _user_text(text):
    match = _QUERY.match(text)
    if not match:
        return text, None
    header, query = match.groups()
    if header.strip() and not header.lstrip().startswith(
        ('[Image]', '<image_files>', '<timestamp>', '<message_address>')
    ):
        return text, None
    files = []
    for block in re.findall(r'<image_files>(.*?)</image_files>', header, re.S):
        for path in re.findall(r'(?m)^[ \t]*\d+\.[ \t]+(.+)$', block):
            files.append({'path': path.strip()})
    return with_attachments(query, files), _timestamp(header)


def _records(path):
    for line, record in json_lines(path):
        if not isinstance(record, dict):
            continue
        if record.get('type') == 'turn_ended':
            yield line, 'end', record.get('status'), None
            continue
        message = record.get('message')
        if not isinstance(message, dict):
            message = {}
        role = record.get('role') or message.get('role')
        if role == 'tool':
            yield line, 'tool', record, None
            continue
        if role not in ('user', 'assistant'):
            continue
        content = record.get('content') or message.get('content')
        blocks = content if isinstance(content, list) else [content]
        raw_time = record.get('timestamp') or record.get('created_at') or record.get('time')
        texts = []
        for block in blocks:
            if isinstance(block, str):
                texts.append(block)
            elif isinstance(block, dict):
                kind = block.get('type', 'text')
                if kind == 'text' and isinstance(block.get('text'), str):
                    texts.append(block['text'])
                elif kind == 'tool_use' and role == 'assistant':
                    if texts:
                        yield line, role, '\n'.join(texts), raw_time
                        texts = []
                    yield line, 'tool', block, None
        if texts:
            text = '\n'.join(texts)
            if role == 'user':
                text, timestamp = _user_text(text)
                raw_time = raw_time or timestamp
            yield line, role, text, raw_time


def _project(path):
    return next((p.parent for p in path.parents if p.name == 'agent-transcripts'), path.parent)


def _workspace(project):
    try:
        with (project / 'repo.json').open(encoding='utf-8', errors='replace') as handle:
            repo = json.load(handle)
        if isinstance(repo, dict):
            return normalize_cwd(repo.get('path') or repo.get('rootPath'))
    except (ValueError, OSError):
        pass
    return None


def _tool_workspace(project, event):
    args = event.get('input')
    if not isinstance(args, dict):
        return None
    for key in ('cwd', 'working_directory', 'path', 'file_path', 'target_file'):
        value = args.get(key)
        if not isinstance(value, str):
            continue
        path = normalize_cwd(value)
        if not path or not re.match(r'^(?:/|[A-Za-z]:/)', path):
            continue
        while '/' in path:
            slug = path.lstrip('/').replace(':', '').replace('/', '-')
            if slug.casefold() == project.name.casefold():
                return path
            path = path.rsplit('/', 1)[0]
    return None


class CursorAdapter(BaseAdapter):
    name = 'cursor'
    env_var = 'CURSOR_HOME'
    grok_env_var = 'GROK_HOME'

    def roots(self, extra_dirs=None):
        roots = [Path(os.getenv(self.env_var, Path.home() / '.cursor'))]
        roots.extend(p for a, p in extra_dirs or [] if a in (None, self.name))
        return list(dict.fromkeys(roots))

    def grok_roots(self, extra_dirs=None):
        root = Path(os.getenv(self.grok_env_var, Path.home() / '.grok'))
        roots = [root]
        roots.extend(p for a, p in extra_dirs or [] if a in (None, self.name)
                     and p not in roots)
        return roots

    @staticmethod
    def _grok_paths(root):
        return root.glob(_GROK_SESSION)

    def probe_sources(self, extra_dirs=None):
        rows = [
            SourceStatus(self.name, str(root), root.exists(),
                         sum(1 for _ in root.glob(_TRANSCRIPTS)), self.env_var)
            for root in self.roots(extra_dirs)
        ]
        rows.extend(
            SourceStatus(self.name, str(root), root.exists(),
                         sum(1 for _ in self._grok_paths(root)), self.grok_env_var,
                         'Grok Build CLI 会话')
            for root in self.grok_roots(extra_dirs)
        )
        return rows

    def discover(self, extra_dirs=None):
        out = []
        for root in self.roots(extra_dirs):
            for path in root.glob(_TRANSCRIPTS):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                out.append(SessionCandidate(
                    self.name, str(path), path.stem, str(path), adapter=self,
                    mtime=stat.st_mtime, size_bytes=stat.st_size,
                ))
        for root in self.grok_roots(extra_dirs):
            for path in self._grok_paths(root):
                try:
                    meta = grok_cli.metadata(path, self.name)
                except OSError:
                    continue
                out.append(SessionCandidate(
                    self.name, str(path), meta.session_id, str(path), adapter=self,
                    mtime=meta.mtime, size_bytes=meta.size_bytes,
                ))
        return out

    @staticmethod
    def _is_grok(candidate):
        return Path(candidate.path).name == 'session.sqlite'

    def contains_query(self, candidate, query_lower):
        if self._is_grok(candidate):
            return any(query_lower in t.content.lower() for t in self.read_session(candidate).turns)
        return super().contains_query(candidate, query_lower)

    def peek_meta(self, candidate):
        if candidate.meta:
            return candidate.meta
        path = Path(candidate.path)
        if self._is_grok(candidate):
            candidate.meta = grok_cli.preview(grok_cli.metadata(path, self.name))
            candidate.session_id = candidate.meta.session_id
            return candidate.meta
        project = _project(path)
        cwd = _workspace(project)
        first = last = ''
        count = 0
        for _, kind, value, _ in _records(path):
            if kind == 'tool' and not cwd:
                cwd = _tool_workspace(project, value)
            elif kind in ('user', 'assistant') and value.strip():
                count += 1
                if kind == 'user':
                    first = first or value
                    last = value
        stat = path.stat()
        candidate.meta = SessionMeta(
            candidate.session_id[:8], candidate.session_id, self.name, str(path),
            locator=str(path), cwd=cwd, project_name=Path(cwd).name if cwd else project.name,
            mtime=stat.st_mtime, size_bytes=stat.st_size, turn_count=count,
            first_user_msg=first, last_user_msg=last,
        )
        return candidate.meta

    def read_session(self, candidate, with_tools=False, dialogue_only=False):
        if self._is_grok(candidate):
            return grok_cli.read(self.peek_meta(candidate), with_tools and not dialogue_only)
        return self._read_cursor(candidate, with_tools and not dialogue_only)[0]

    def _read_cursor(self, candidate, with_tools):
        meta = self.peek_meta(candidate)
        turns, pending = [], []
        status = 'unknown'
        for line, kind, value, raw_time in _records(candidate.path):
            if kind == 'end':
                status = value if isinstance(value, str) else 'unknown'
                continue
            status = 'unknown'
            if kind == 'tool':
                if with_tools:
                    name = value.get('name') or value.get('toolName') or value.get('tool') or 'tool'
                    args = value.get('input')
                    pending.append(ToolBatch(
                        str(name), sample_args=json.dumps(args, ensure_ascii=False)
                        if args is not None else None,
                    ))
            elif value.strip():
                ep, ts = parse_iso_timestamp(raw_time)
                turns.append(Turn(len(turns) + 1, kind, ts, ep, value, pending, line))
                pending = []
        return ReadResult(meta, turns, pending, len(turns)), status

    def read_stats(self, candidate, last_n=5):
        if self._is_grok(candidate):
            return grok_cli.stats(self.peek_meta(candidate), last_n)
        result, status = self._read_cursor(candidate, True)
        metrics = [TurnMetric(t.index, t.timestamp, tool_count=len(t.preceding_tools))
                   for t in result.turns[-last_n:]]
        return SessionStats(result.meta, status=status, recent_turns=metrics)
