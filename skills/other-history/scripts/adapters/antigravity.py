import json
import os
import re
import sqlite3
from itertools import chain
from pathlib import Path

from .base import BaseAdapter, dialogue_result, set_previews, text_content
from scripts.core.io_utils import (
    json_lines, json_window, normalize_cwd, open_sqlite_readonly, parse_iso_timestamp,
)
from scripts.core.models import (
    SessionCandidate, SessionMeta, SessionStats, SourceStatus, TokenUsage,
    ToolBatch, Turn, TurnMetric,
)


_TRANSCRIPT = 'brain/*/.system_generated/logs/transcript.jsonl'
_REQUEST = re.compile(r'<USER_REQUEST>(.*?)</USER_REQUEST>', re.S)
_PREVIEW = 96 * 1024


def _workspace(raw):
    if isinstance(raw, str) and raw.lstrip().startswith(('[', '"')):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if isinstance(raw, list):
        raw = next((value for value in raw if isinstance(value, str) and value), None)
    return normalize_cwd(raw)


def _status(db):
    status = str(db.get('status') or '').upper().replace('CASCADE_RUN_STATUS_', '')
    if db.get('killed'):
        return 'aborted'
    if db.get('not_fully_idle') or status in ('RUNNING', 'ACTIVE'):
        return 'running'
    return status.lower() or 'unknown'


def _kind(row):
    return row.get('type') or row.get('event_type') or row.get('role')


def _dialogue(row):
    kind = _kind(row)
    if kind in ('USER_INPUT', 'user', 'human'):
        role = 'user'
    elif kind in ('PLANNER_RESPONSE', 'ASSISTANT', 'assistant', 'gemini'):
        role = 'assistant'
    else:
        return None, ''
    raw = text_content(row.get('content') or row.get('response') or row.get('text') or row.get('message'))
    if kind == 'USER_INPUT':
        request = _REQUEST.search(raw)
        if request:
            raw = request.group(1).strip()
    return role, raw


def _calls(row):
    calls = row.get('toolCalls') or row.get('tool_calls')
    if isinstance(calls, list):
        for call in calls:
            if isinstance(call, dict):
                yield call
    elif 'tool' in str(_kind(row)).lower():
        yield row


def _gemini_items(path):
    if path.suffix == '.jsonl':
        yield from json_lines(path)
        return
    try:
        with path.open(encoding='utf-8', errors='replace') as handle:
            obj = json.load(handle)
    except (OSError, ValueError):
        return
    items = obj.get('messages', obj.get('history')) if isinstance(obj, dict) else obj
    if isinstance(items, list):
        for i, item in enumerate(items, 1):
            if isinstance(item, dict):
                yield i, item


class AntigravityAdapter(BaseAdapter):
    name = 'antigravity'
    env_var = 'ANTIGRAVITY_HOME'

    def roots(self, extra_dirs=None):
        if os.getenv(self.env_var):
            roots = [Path(os.environ[self.env_var])]
        else:
            roots = [Path.home() / '.gemini' / name
                     for name in ('antigravity', 'antigravity-cli', 'antigravity-ide')]
        roots.extend(p for a, p in extra_dirs or [] if a in (None, self.name))
        return list(dict.fromkeys(roots))

    def gemini_roots(self, extra_dirs=None):
        home = Path(os.getenv('GEMINI_CLI_HOME', Path.home())) / '.gemini'
        roots = [home / 'tmp', home / 'sessions']
        roots.extend(p for a, p in extra_dirs or [] if a in (None, self.name))
        return list(dict.fromkeys(roots))

    @staticmethod
    def _gemini_files(root):
        pattern = '**/*.json*' if root.name == 'sessions' else '**/chats/*.json*'
        return (p for p in root.glob(pattern) if p.suffix in ('.json', '.jsonl'))

    def probe_sources(self, extra_dirs=None):
        sources = [SourceStatus(self.name, str(p), p.exists(),
                                sum(1 for _ in p.glob(_TRANSCRIPT)), self.env_var)
                   for p in self.roots(extra_dirs)]
        sources.extend(SourceStatus(self.name, str(p), p.exists(),
                                    sum(1 for _ in self._gemini_files(p)),
                                    'GEMINI_CLI_HOME', '兼容 Gemini CLI 历史')
                       for p in self.gemini_roots(extra_dirs))
        return sources

    def discover(self, extra_dirs=None):
        seen = {}
        agy = ((p, p.parents[2].name) for root in self.roots(extra_dirs)
               for p in root.glob(_TRANSCRIPT))
        legacy = ((p, p.stem) for root in self.gemini_roots(extra_dirs)
                  for p in self._gemini_files(root))
        for path, sid in chain(agy, legacy):
            try:
                stat = path.stat()
            except OSError:
                continue
            candidate = SessionCandidate(self.name, str(path), sid, str(path), adapter=self,
                                         mtime=stat.st_mtime, size_bytes=stat.st_size)
            old = seen.get(sid)
            if old is None or (candidate.mtime, candidate.size_bytes) > (old.mtime, old.size_bytes):
                seen[sid] = candidate
        return list(seen.values())

    @staticmethod
    def _is_gemini_cli(candidate):
        return Path(candidate.path).name != 'transcript.jsonl'

    def _gemini_cwd(self, project_id):
        for root in self.gemini_roots():
            try:
                with (root.parent / 'projects.json').open(encoding='utf-8') as handle:
                    data = json.load(handle)
                if isinstance(data, dict):
                    for cwd, pid in data.items():
                        if pid == project_id:
                            return normalize_cwd(cwd)
            except (OSError, ValueError):
                continue
        return None

    def _db_meta(self, candidate):
        path = Path(candidate.path)
        roots = [path.parents[4]] if len(path.parents) > 4 and path.parents[3].name == 'brain' else []
        for root in dict.fromkeys(roots + self.roots()):
            con = open_sqlite_readonly(root / 'conversation_summaries.db')
            if con is None:
                continue
            try:
                con.row_factory = sqlite3.Row
                row = con.execute(
                    'SELECT * FROM conversation_summaries WHERE conversation_id=? LIMIT 1',
                    (candidate.session_id,),
                ).fetchone()
                if row:
                    return dict(row)
            except sqlite3.Error:
                continue
            finally:
                con.close()
        return {}

    def peek_meta(self, candidate):
        if candidate.meta:
            return candidate.meta
        path = Path(candidate.path)
        stat = path.stat()
        size = stat.st_size
        legacy = self._is_gemini_cli(candidate)
        db = {} if legacy else self._db_meta(candidate)
        project_id = path.parent.parent.name if path.parent.name == 'chats' else path.parent.name
        cwd = self._gemini_cwd(project_id) if legacy else (
            _workspace(db.get('workspace_uris')) or _workspace(db.get('workspace_uri'))
        )
        title = db.get('title')
        users = []
        if path.suffix == '.json':
            rows = (row for _, row in _gemini_items(path))
        else:
            rows = json_window(path, size, _PREVIEW)
            if size > _PREVIEW:
                rows = chain(rows, json_window(path, size, min(_PREVIEW, size - _PREVIEW), tail=True))
        for row in rows:
            role, txt = _dialogue(row)
            if role == 'user' and txt:
                users.append(txt)
            if role == 'assistant' and not title:
                title = row.get('title')
            if not cwd:
                cwd = _workspace(row.get('workspace_uris') or row.get('cwd'))
        sid = candidate.session_id
        candidate.meta = set_previews(SessionMeta(
            sid[:8], sid, self.name, str(path), str(path), cwd,
            Path(cwd).name if cwd else project_id if legacy else sid, title,
            stat.st_mtime, size, is_subagent=bool(db.get('parent_conversation_id')
                                                or db.get('nesting_depth')),
            is_active=_status(db) == 'running',
        ), users)
        return candidate.meta

    def read_session(self, candidate, with_tools=False, dialogue_only=False):
        meta = self.peek_meta(candidate)
        turns, pending = [], []
        for line, row in _gemini_items(Path(candidate.path)):
            role, txt = _dialogue(row)
            if with_tools and not dialogue_only:
                for call in _calls(row):
                    name = call.get('name') or call.get('toolName') or 'tool'
                    args = call.get('args', call.get('arguments'))
                    pending.append(ToolBatch(str(name), sample_args=json.dumps(args, ensure_ascii=False)
                                             if args is not None else None))
            if role and txt.strip():
                ep, stamp = parse_iso_timestamp(row.get('created_at') or row.get('timestamp'))
                turns.append(Turn(len(turns) + 1, role, stamp, ep, txt, pending, line))
                pending = []
        return dialogue_result(meta, turns, pending)

    def read_stats(self, candidate, last_n=5):
        meta = self.peek_meta(candidate)
        path = Path(candidate.path)
        db = {} if self._is_gemini_cli(candidate) else self._db_meta(candidate)
        size = meta.size_bytes
        budget = 2 * 1024 * 1024
        windowed = path.suffix == '.jsonl' and size > budget
        rows = (json_window(path, size, budget, tail=True) if windowed
                else (row for _, row in _gemini_items(path)))
        metrics = []
        usage = TokenUsage()
        model = None
        for row in rows:
            if _kind(row) not in ('PLANNER_RESPONSE', 'ASSISTANT', 'assistant', 'gemini'):
                continue
            model = row.get('model') or model
            raw = row.get('usage') or row
            metric = TurnMetric(len(metrics) + 1, parse_iso_timestamp(
                row.get('created_at') or row.get('timestamp'))[1],
                tool_count=sum(1 for _ in _calls(row)))
            if isinstance(raw, dict):
                inp = int(raw.get('input_tokens') or raw.get('inputTokens') or 0)
                out = int(raw.get('output_tokens') or raw.get('outputTokens') or 0)
                cache = int(raw.get('cache_read_tokens') or raw.get('cacheReadTokens') or 0)
                if inp or out or cache:
                    metric.usage = TokenUsage(inp, cache, 0, out, inp + out)
                    usage.input_tokens += inp
                    usage.output_tokens += out
                    usage.cache_read_tokens += cache
                    usage.total_tokens += inp + out
            metrics.append(metric)
        notes = ['仅分析了文件尾部，未推算全会话用量。'] if windowed else []
        return SessionStats(meta, _status(db), model=model,
                            total_usage=usage if usage.total_tokens and not windowed else None,
                            recent_turns=metrics[-last_n:] if last_n else [], notes=notes)
