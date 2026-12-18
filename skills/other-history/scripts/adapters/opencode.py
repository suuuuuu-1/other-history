import json
import os
import sqlite3
from pathlib import Path

from .base import BaseAdapter, dialogue_result, text_content, with_attachments
from scripts.core.models import (
    SessionCandidate, SessionMeta, SessionStats, SourceStatus,
    TokenUsage, ToolBatch, Turn, TurnMetric,
)
from scripts.core.io_utils import (
    json_lines, normalize_cwd, open_sqlite_readonly, parse_iso_timestamp,
)


class OpenCodeAdapter(BaseAdapter):
    name = 'opencode'
    env_var = 'OPENCODE_DB'

    def roots(self, extra_dirs=None):
        roots = []
        if os.getenv('OPENCODE_DB'):
            roots.append(Path(os.environ['OPENCODE_DB']))
        else:
            data = Path(os.getenv('XDG_DATA_HOME', Path.home() / '.local/share')) / 'opencode'
            roots.extend(data.glob('opencode*.db'))
            roots.append(data / 'storage/session')
        roots += [p for a, p in (extra_dirs or []) if a in (None, self.name)]
        return list(dict.fromkeys(roots))

    def probe_sources(self, extra_dirs=None):
        sources = []
        for path in self.roots(extra_dirs):
            count = self._count_source_sessions(path) if path.exists() else 0
            sources.append(SourceStatus(self.name, str(path), path.exists(), count, self.env_var))
        return sources

    def _count_source_sessions(self, path):
        if path.is_dir():
            try:
                return sum(1 for item in path.rglob('*.json'))
            except OSError:
                return 0
        if path.suffix != '.db':
            return 0
        con = self._open(path)
        if not con:
            return 0
        try:
            table = 'session_v2' if 'session_v2' in self._tables(con) else 'session'
            return int(con.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0])
        except sqlite3.Error:
            return 0
        finally:
            con.close()

    @staticmethod
    def _tables(con):
        try:
            return {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        except sqlite3.Error:
            return set()

    @classmethod
    def _new_schema(cls, con):
        return {'session_v2', 'session_message', 'session_part'} <= cls._tables(con)

    @staticmethod
    def _json(raw):
        if isinstance(raw, dict):
            return raw
        try:
            value = json.loads(raw) if raw else {}
            return value if isinstance(value, dict) else {}
        except (TypeError, ValueError):
            return {}

    @staticmethod
    def _message_text(data):
        # 桌面端另存显示文本和附件，发送给模型的 text 还含自动拼接的本地路径。
        meta = OpenCodeAdapter._json(data.get('metadata'))
        display = meta.get('displayText')
        text = display if isinstance(display, str) else text_content(data.get('text') or data.get('content'))
        files = meta.get('attachments') or data.get('files') or []
        return with_attachments(text, files if isinstance(files, list) else [])

    def contains_query(self, candidate, query_lower):
        if not candidate.locator.startswith('sqlite://'):
            return super().contains_query(candidate, query_lower)
        # 整个数据库共用一个文件。按会话匹配可见消息，兼容仍在 WAL 内的记录。
        return any(query_lower in turn.content.lower()
                   for turn in self.read_session(candidate).turns)

    @staticmethod
    def _epoch(raw, milliseconds=False):
        if isinstance(raw, (int, float)):
            return float(raw) / 1000.0 if milliseconds else float(raw)
        return raw

    def _open(self, path):
        return open_sqlite_readonly(path)

    def discover(self, extra_dirs=None):
        out = []
        for p in self.roots(extra_dirs):
            if p.is_file() and p.suffix == '.db':
                con = self._open(p)
                if not con:
                    continue
                try:
                    new = self._new_schema(con)
                    query = ('SELECT id, directory, title, time_updated FROM session_v2'
                             if new else 'SELECT id, directory, title, time_updated FROM session')
                    for sid, directory, title, tm in con.execute(query):
                        updated = self._epoch(tm, new) or 0
                        out.append(SessionCandidate(
                            self.name, str(p), sid, f'sqlite://{p}#{sid}',
                            mtime=updated, size_bytes=p.stat().st_size, adapter=self,
                        ))
                except (sqlite3.Error, OSError):
                    pass
                finally:
                    con.close()
            elif p.is_dir():
                for j in p.rglob('*.json'):
                    try:
                        st = j.stat()
                    except OSError:
                        continue
                    out.append(SessionCandidate(self.name, str(j), j.stem, str(j),
                                                mtime=st.st_mtime, size_bytes=st.st_size, adapter=self))
        return out

    def peek_meta(self, c):
        if c.meta:
            return c.meta
        m = Path(c.path)
        cwd = title = parent_id = None
        is_active = False
        updated = c.mtime or (m.stat().st_mtime if m.exists() else 0)
        con = self._open(m) if c.locator.startswith('sqlite://') else None
        if con:
            try:
                new = self._new_schema(con)
                if new:
                    row = con.execute(
                        'SELECT directory,title,parent_id,time_updated,time_idle,idle_outcome '
                        'FROM session_v2 WHERE id=?', (c.session_id,)
                    ).fetchone()
                    if row:
                        cwd, title, parent_id, tm, time_idle, idle_outcome = row
                        updated = self._epoch(tm, True) or updated
                        is_active = not time_idle and not idle_outcome
                else:
                    row = con.execute(
                        'SELECT directory,title,time_updated FROM session WHERE id=?', (c.session_id,)
                    ).fetchone()
                    if row:
                        cwd, title, tm = row
                        updated = self._epoch(tm) or updated
            except sqlite3.Error:
                pass
            finally:
                con.close()
        cwd = normalize_cwd(cwd)
        project = Path(cwd).name if cwd else m.parent.name
        meta = SessionMeta(
            c.session_id[:8], c.session_id, self.name, str(m), c.locator,
            cwd, project, title, updated,
            m.stat().st_size if m.exists() else c.size_bytes,
            None, bool(parent_id), is_active, '', [], ''
        )
        c.meta = meta
        return meta

    @staticmethod
    def _tool_batch(raw):
        data = OpenCodeAdapter._json(raw)
        state = data.get('state') if isinstance(data.get('state'), dict) else {}
        name = data.get('name') or data.get('tool') or 'tool'
        args = state.get('input')
        output = state.get('content') or state.get('output') or data.get('content')
        error = state.get('error')
        if error:
            output = error.get('message') if isinstance(error, dict) else error
        if isinstance(output, list):
            output = [item for item in output if isinstance(item, str)
                      or isinstance(item, dict) and item.get('type', 'text') == 'text']
        status = state.get('status')
        return ToolBatch(
            str(name), 1,
            json.dumps(args, ensure_ascii=False) if args is not None else None,
            text_content(output) or None, status if isinstance(status, str) else None,
        )

    def _read_new(self, con, c, with_tools=False):
        turns, pending = [], []
        try:
            messages = con.execute(
                'SELECT id,type,time_created,data FROM session_message '
                'WHERE session_id=? ORDER BY seq, time_created', (c.session_id,)
            ).fetchall()
            for mid, kind, tm, raw in messages:
                data = self._json(raw)
                role = 'user' if kind == 'user' else 'assistant' if kind == 'assistant' else None
                if role == 'user':
                    txt = self._message_text(data)
                    local_tools = []
                elif role == 'assistant':
                    local_tools = []
                    text_parts = []
                    for ptype, pdata in con.execute(
                        'SELECT type,data FROM session_part WHERE session_id=? AND message_id=? ORDER BY ordinal',
                        (c.session_id, mid)
                    ):
                        part = self._json(pdata)
                        if ptype == 'text' or part.get('type') == 'text':
                            txt_part = text_content(part.get('text') or part.get('content'))
                            if txt_part:
                                text_parts.append(txt_part)
                        elif with_tools and (ptype == 'tool' or part.get('type') == 'tool'):
                            local_tools.append(self._tool_batch(part))
                    txt = '\n'.join(text_parts) or text_content(data.get('text') or data.get('content'))
                else:
                    continue
                if txt:
                    attached = (pending + local_tools) if with_tools else []
                    pending = []
                    ep, ts = parse_iso_timestamp(self._epoch(tm, True))
                    turns.append(Turn(len(turns) + 1, role, ts, ep, txt, attached, None))
                elif with_tools:
                    pending += local_tools
            return turns, pending if with_tools else []
        except sqlite3.Error:
            return turns, pending if with_tools else []

    def read_session(self, candidate, with_tools=False, dialogue_only=False):
        meta = self.peek_meta(candidate)
        turns, tools = [], []
        if candidate.locator.startswith('sqlite://'):
            con = self._open(Path(candidate.path))
            if con:
                try:
                    if self._new_schema(con):
                        turns, tools = self._read_new(con, candidate, with_tools and not dialogue_only)
                    else:
                        rows = con.execute(
                            'SELECT id,data,time_created FROM message WHERE session_id=? ORDER BY time_created',
                            (candidate.session_id,)
                        ).fetchall()
                        for mid, data, tm in rows:
                            o = self._json(data)
                            role = o.get('role')
                            txt = text_content(o.get('content') or o.get('text'))
                            if role in ('user', 'assistant') and txt:
                                ep, ts = parse_iso_timestamp(self._epoch(tm, True))
                                turns.append(Turn(len(turns) + 1, role, ts, ep, txt, [], None))
                except sqlite3.Error:
                    pass
                finally:
                    con.close()
        else:
            for line, o in json_lines(candidate.path):
                role = o.get('role')
                txt = text_content(o.get('content') or o.get('text'))
                if role in ('user', 'assistant') and txt:
                    ep, ts = parse_iso_timestamp(o.get('timestamp') or o.get('created_at') or o.get('time'))
                    turns.append(Turn(len(turns) + 1, role, ts, ep, txt, [], line))
        return dialogue_result(meta, turns, tools)

    def read_stats(self, candidate, last_n=5):
        result = self.read_session(candidate, with_tools=True)
        model = None
        status = 'unknown'
        usage = None
        con = self._open(Path(candidate.path)) if candidate.locator.startswith('sqlite://') else None
        if con:
            try:
                if self._new_schema(con):
                    row = con.execute(
                        'SELECT idle_outcome,model,tokens_input,tokens_output,tokens_reasoning,'
                        'tokens_cache_read,tokens_cache_write FROM session_v2 WHERE id=?',
                        (candidate.session_id,)
                    ).fetchone()
                    if row:
                        idle, raw_model, ti, to, tr, tcr, tcw = row
                        status = idle or ('active' if result.meta.is_active else 'unknown')
                        md = self._json(raw_model)
                        model = '/'.join(str(x) for x in (md.get('providerID'), md.get('id')) if x) or raw_model
                        total = sum(int(x or 0) for x in (ti, to, tr, tcr, tcw))
                        usage = TokenUsage(int(ti or 0), int(tcr or 0), int(tcw or 0), int(to or 0), total)
            except sqlite3.Error:
                pass
            finally:
                con.close()
        metrics = [TurnMetric(t.index, t.timestamp, tool_count=len(t.preceding_tools)) for t in result.turns[-last_n:]]
        return SessionStats(result.meta, status=status, model=model, total_usage=usage, recent_turns=metrics)
