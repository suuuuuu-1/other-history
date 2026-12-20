import hashlib
import os
import re
from pathlib import Path

from scripts.adapters import ADAPTERS
from scripts.adapters.codex import native_id
from .io_utils import normalize_cwd
from .models import SessionCandidate


class SessionNotFoundError(Exception):
    pass


class AmbiguousSessionError(Exception):
    def __init__(self, candidates):
        self.candidates = candidates
        super().__init__('ambiguous session')


def parse_extra_dirs():
    roots = []
    for item in os.getenv('OTHER_HISTORY_DIRS', '').split(os.pathsep):
        if item:
            agent, sep, path = item.partition('=')
            roots.append((agent, Path(path).expanduser()) if sep else (None, Path(item).expanduser()))
    return roots


def assign_unique_short_ids(metas):
    # 排序后只需比较左右相邻 ID，就能找到最长的公共前缀。
    ordered = sorted(metas, key=lambda m: m.session_id)
    ids = [m.session_id for m in ordered]
    for index, meta in enumerate(ordered):
        sid = meta.session_id
        peers = ids[max(0, index - 1):index] + ids[index + 1:index + 2]
        if not sid or sid in peers:
            tag = hashlib.sha1(f'{meta.agent}:{meta.locator}'.encode('utf-8')).hexdigest()[:10]
            meta.short_id = f'{sid}-{tag}' if sid else tag
            continue
        length = min(8, len(sid))
        while length < len(sid) and any(peer.startswith(sid[:length]) for peer in peers):
            length += 1
        meta.short_id = sid[:length]


def cwd_matches(session_cwd, target_cwd):
    a = normalize_cwd(session_cwd)
    b = normalize_cwd(target_cwd)
    if not a or not b:
        return False
    # macOS 中 /tmp 与 /var 是 /private 下的别名。
    if len(a) > 1 and len(b) > 1 and a[1] == b[1] == ':':
        aa, bb = a.casefold(), b.casefold()
    else:
        if os.path.exists(a) and os.path.exists(b):
            a, b = (normalize_cwd(os.path.realpath(p)) for p in (a, b))
        aa, bb = normalize_cwd(os.path.normcase(a)), normalize_cwd(os.path.normcase(b))
    return aa == bb or aa.startswith(bb.rstrip('/') + '/') or bb.startswith(aa.rstrip('/') + '/')


def _candidates(agents, exclude_agents=None):
    seen = set()
    for name in dict.fromkeys(agents or ADAPTERS):
        if name in (exclude_agents or ()) or name not in ADAPTERS:
            continue
        try:
            candidates = ADAPTERS[name].discover(parse_extra_dirs())
        except OSError:
            continue
        for candidate in candidates:
            key = candidate.agent, os.path.realpath(candidate.path), candidate.session_id
            if key not in seen:
                seen.add(key)
                yield candidate


def _metadata(candidates):
    out = []
    for candidate in candidates:
        try:
            candidate.meta = candidate.adapter.peek_meta(candidate)
        except (ValueError, OSError):
            continue
        out.append(candidate)
    assign_unique_short_ids([candidate.meta for candidate in out])
    return sorted(out, key=lambda item: item.mtime, reverse=True)


def discover_all_sessions(agents=None, exclude_agents=None, include_subagents=False):
    candidates = _metadata(_candidates(agents, exclude_agents))
    if include_subagents:
        return candidates
    return [c for c in candidates if not c.meta.is_subagent]


def _direct_candidate(path, name, sid=None, locator=None):
    stat = path.stat()
    candidate = SessionCandidate(
        name, str(path), sid or path.stem, locator or str(path), adapter=ADAPTERS[name],
        mtime=stat.st_mtime, size_bytes=stat.st_size,
    )
    candidate.meta = candidate.adapter.peek_meta(candidate)
    return candidate


def resolve_session(spec, agents=None):
    if spec.startswith('sqlite://'):
        db, sep, sid = spec[len('sqlite://'):].rpartition('#')
        if sep and sid and (not agents or 'opencode' in agents):
            path = Path(db).expanduser()
            if path.is_file():
                return _direct_candidate(path, 'opencode', sid, spec)
        raise SessionNotFoundError(spec)
    path = Path(spec).expanduser()
    parts = {part.lower() for part in path.parts}
    if path.is_file():
        if agents and len(agents) == 1:
            name = agents[0]
        elif path.name.startswith('rollout-') or '.codex' in parts:
            name = 'codex'
        elif path.name == 'transcript.jsonl' and 'brain' in parts or '.gemini' in parts:
            name = 'antigravity'
        elif 'agent-transcripts' in parts or '.cursor' in parts:
            name = 'cursor'
        elif path.name == 'session.sqlite' and {'agent-host', 'sessions'} <= parts:
            name = 'cursor'
        elif '.claude' in parts or 'projects' in parts and path.suffix == '.jsonl':
            name = 'claude-code'
        elif 'opencode' in parts:
            name = 'opencode'
        elif re.fullmatch(r'session\.v\d+\.jsonl\.zstd', path.name):
            name = 'dsh'
        else:
            name = None
        if name in ADAPTERS and path.suffix != '.db' and (not agents or name in agents):
            sid = native_id(path) if name == 'codex' else None
            if name == 'antigravity' and path.name == 'transcript.jsonl' and len(path.parents) > 2:
                sid = path.parents[2].name
            if name == 'dsh' and path.parent.name.startswith('session-'):
                sid = path.parent.name[8:]
            return _direct_candidate(path, name, sid)
        raise SessionNotFoundError(spec)
    # Claude 的 sessionId 可能与文件名不同，其余适配器能在预览前缩小范围。
    candidates = _metadata(
        c for c in _candidates(agents)
        if c.agent == 'claude-code' or c.session_id.startswith(spec[:8])
        or spec.startswith(c.session_id + '-')
    )
    exact = [c for c in candidates
             if spec in (c.locator, c.meta.short_id, c.meta.session_id)]
    hits = exact or [c for c in candidates if c.meta.session_id.startswith(spec)]
    if len(hits) > 1:
        raise AmbiguousSessionError(hits)
    if not hits:
        raise SessionNotFoundError(spec)
    return hits[0]
