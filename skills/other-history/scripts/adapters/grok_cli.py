"""读取 Grok Build 2.x unified 的单会话 SQLite，归入 cursor 来源。"""
import json
import re
import sqlite3
from pathlib import Path

from .base import dialogue_result, set_previews, with_attachments
from scripts.core.io_utils import normalize_cwd, open_sqlite_readonly, parse_iso_timestamp
from scripts.core.models import SessionMeta, SessionStats, TokenUsage, ToolBatch, Turn, TurnMetric


_QUERY = re.compile(r'^\s*<user_query>\n?(.*?)(?:\n)?</user_query>\s*$', re.S)


def _object(raw):
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _sidecar(path, name):
    try:
        with (path.parent / name).open(encoding='utf-8', errors='replace') as handle:
            return _object(handle.read())
    except OSError:
        return {}


def metadata(path, agent):
    info = _sidecar(path, 'meta.json')
    stat = path.stat()
    workspaces = info.get('workspacePaths')
    cwd = None
    if isinstance(workspaces, list):
        cwd = next((normalize_cwd(s) for s in workspaces if isinstance(s, str) and s), None)
    sid = info.get('sessionId')
    sid = sid if isinstance(sid, str) and sid else path.parent.name
    updated = info.get('updatedAtMs')
    mtime = updated / 1000 if isinstance(updated, (float, int)) else stat.st_mtime
    title = info.get('title')
    return SessionMeta(
        sid[:8], sid, agent, str(path), str(path), cwd, Path(cwd).name if cwd else '',
        title if isinstance(title, str) else None, mtime, stat.st_size,
    )


def _item(con, key):
    row = con.execute('SELECT value FROM ItemTable WHERE key=?', (key,)).fetchone()
    return _object(row[0]) if row else {}


def _blob(con, identifier):
    row = con.execute('SELECT value FROM cursorDiskKV WHERE key=?',
                      ('agentKv:blob:' + identifier,)).fetchone()
    return row[0] if row else None


def _refs(root):
    # 当前版本在根记录开头连续写入 protobuf 字段 1，每个值是 32 字节的二进制 ID。
    # 不能按换行切分、搜索整个二进制值或按 SQLite 插入顺序遍历历史快照。
    if not isinstance(root, bytes):
        return
    offset = 0
    while root[offset:offset + 2] == b'\x0a\x20' and offset + 34 <= len(root):
        yield root[offset + 2:offset + 34].hex()
        offset += 34


def _rows(path, warnings, preview=False):
    con = open_sqlite_readonly(path)
    if con is None:
        warnings.append('无法只读打开 Grok 会话。')
        return
    try:
        con.execute('BEGIN')
        manifest = _item(con, 'agentHost:sessionManifest')
        root_id = manifest.get('latestRootBlobIdHex') or _sidecar(path, 'meta.json').get('latestRootBlobIdHex')
        root = _blob(con, root_id) if isinstance(root_id, str) else None
        refs = list(_refs(root))
        if not refs:
            warnings.append('未找到可识别的 Grok 消息引用。')
        if preview and len(refs) > 12:
            refs = refs[:6] + refs[-6:]
        missing = 0
        for identifier in refs:
            obj = _object(_blob(con, identifier))
            if obj:
                yield obj
            else:
                missing += 1
        if missing:
            warnings.append(f'有 {missing} 条 Grok 消息缺失或格式无法识别。')
    except sqlite3.Error:
        warnings.append('无法读取 Grok 会话表。')
    finally:
        con.close()


def _blocks(content):
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    return [x for x in content if isinstance(x, dict)] if isinstance(content, list) else []


def _text(blocks):
    return '\n'.join(x['text'] for x in blocks
                     if x.get('type') == 'text' and isinstance(x.get('text'), str))


def _user(content):
    # Grok 将系统注入的工作区、规则和技能清单也标为 user。仅提取有用户标记的正文。
    blocks = _blocks(content)
    query = _QUERY.match(_text(blocks))
    if not query:
        return ''
    files = [x for x in blocks if x.get('type') in ('image', 'file')]
    return with_attachments(query.group(1), files)


def preview(meta):
    users = []
    for row in _rows(Path(meta.source_path), [], preview=True):
        if row.get('role') == 'user':
            text = _user(row.get('content'))
            if text:
                users.append(text)
    return set_previews(meta, users)


def _result(tool, item):
    text = _text(_blocks(item.get('result')))
    blocks = _blocks(item.get('experimental_content'))
    images = [x for x in blocks if x.get('type') == 'image']
    text = text or _text(blocks)
    if text.lstrip().lower().startswith('data:'):
        text = ''
    tool.sample_output = with_attachments(text, images) or None
    if item.get('isError') or text.lstrip().lower().startswith('error:'):
        tool.status = 'error'


def read(meta, with_tools):
    turns, pending, calls, warnings = [], [], {}, []
    for row in _rows(Path(meta.source_path), warnings):
        role, content = row.get('role'), row.get('content')
        if role == 'user':
            text = _user(content)
            if text:
                turns.append(Turn(len(turns) + 1, role, content=text, preceding_tools=pending))
                pending, calls = [], {}
            continue
        if role not in ('assistant', 'tool'):
            continue
        blocks = _blocks(content)
        if role == 'assistant':
            text = _text(blocks)
            if text.strip():
                turns.append(Turn(len(turns) + 1, role, content=text, preceding_tools=pending))
                pending = []
        if not with_tools:
            continue
        for block in blocks:
            key = block.get('toolCallId')
            if role == 'assistant' and block.get('type') == 'tool-call':
                args = block.get('args')
                tool = ToolBatch(str(block.get('toolName') or 'tool'),
                                 sample_args=json.dumps(args, ensure_ascii=False)
                                 if args is not None else None)
                pending.append(tool)
                if isinstance(key, str):
                    calls[key] = tool
            elif role == 'tool' and block.get('type') == 'tool-result':
                tool = calls.pop(key, None) if isinstance(key, str) else None
                if tool:
                    _result(tool, block)
    result = dialogue_result(meta, turns, pending)
    result.warnings = warnings
    return result


def _usage(raw):
    if not isinstance(raw, dict) or not any(k in raw for k in ('inputTokens', 'outputTokens', 'totalTokens')):
        return None

    def number(key):
        value = raw.get(key)
        return value if isinstance(value, int) and value >= 0 else 0

    inp, out = number('inputTokens'), number('outputTokens')
    # usage.json 的 inputTokens 已包含缓存命中，不重复计入总量。
    return TokenUsage(inp, number('cachedReadTokens'), number('cacheCreationTokens'),
                      out, number('totalTokens') or inp + out)


def stats(meta, last_n):
    path = Path(meta.source_path)
    usage = _sidecar(path, 'usage.json')
    session = usage.get('session')
    session = session if isinstance(session, dict) else {}
    model_info = {}
    con = open_sqlite_readonly(path)
    if con is not None:
        try:
            model_info = _item(con, 'agentHost:turnModel')
        except sqlite3.Error:
            pass
        finally:
            con.close()
    model = session.get('primaryModelId') or model_info.get('modelId')
    params = _blocks(model_info.get('parameters'))
    context = next((int(p['value']) for p in params if p.get('id') == 'context'
                    and re.fullmatch(r'[0-9]{1,12}', str(p.get('value')))), None)
    result = read(meta, True)
    tool_counts = []
    for turn in result.turns:
        if tool_counts:
            tool_counts[-1] += len(turn.preceding_tools)
        if turn.role == 'user':
            tool_counts.append(0)
    if tool_counts:
        tool_counts[-1] += len(result.trailing_tools)
    metrics = []
    for i, row in enumerate(_blocks(usage.get('turns')), 1):
        ep, stamp = parse_iso_timestamp(row.get('endedAt'))
        index = row.get('turnNumber') if isinstance(row.get('turnNumber'), int) else i
        count = tool_counts[index - 1] if 1 <= index <= len(tool_counts) else 0
        metrics.append(TurnMetric(index, stamp, tool_count=count, usage=_usage(row), completed_at=ep))
    ended = (metrics and metrics[-1].completed_at and len(metrics) == len(tool_counts)
             and result.turns and result.turns[-1].role == 'assistant' and not result.trailing_tools)
    return SessionStats(meta, 'completed' if ended else 'unknown', model=model,
                        context_window=context, total_usage=_usage(session),
                        recent_turns=metrics[-last_n:] if last_n else [], notes=result.warnings)
