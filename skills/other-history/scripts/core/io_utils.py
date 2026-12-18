import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def json_window(path, size, budget=256 * 1024, tail=False, keep=None):
    """在固定字节窗口仅读取完整的 JSONL 条目。"""
    start = max(0, size - budget) if tail else 0
    try:
        with open(path, 'rb') as handle:
            if start:
                handle.seek(start - 1)
                boundary = handle.read(1) == b'\n'
            else:
                boundary = True
            data = handle.read(budget)
    except OSError:
        return
    lines = data.split(b'\n')
    end = None if start + len(data) >= size else -1
    for raw in lines[0 if boundary else 1:end]:
        obj = _json_object(raw, keep)
        if obj is not None:
            yield obj


def binary_contains_head_tail(path, size_bytes, query_lower, head_mb=10, tail_mb=15):
    query = query_lower.encode('utf-8', 'ignore')
    try:
        with open(path, 'rb') as handle:
            handle.seek(max(0, size_bytes - tail_mb * 1024 * 1024))
            if query in handle.read(tail_mb * 1024 * 1024).lower():
                return True
            handle.seek(0)
            return query in handle.read(head_mb * 1024 * 1024).lower()
    except OSError:
        return False


def open_sqlite_readonly(db_path):
    path = Path(db_path)
    if not path.is_file():
        return None
    uri = path.absolute().as_uri() + '?mode=ro'
    # 有 WAL 和共享内存时优先读取活跃数据。仅有裸数据库时优先避免创建旁路文件。
    wal_ready = all(Path(str(path) + suffix).is_file() for suffix in ('-wal', '-shm'))
    modes = ('', '&immutable=1') if wal_ready else ('&immutable=1',)
    for mode in modes:
        try:
            con = sqlite3.connect(uri + mode, uri=True, timeout=2.0)
        except sqlite3.Error:
            continue
        try:
            con.execute('PRAGMA schema_version').fetchone()
            return con
        except sqlite3.Error:
            con.close()
    return None


def parse_iso_timestamp(raw):
    if raw is None:
        return None, ''
    try:
        if isinstance(raw, (int, float)):
            dt = datetime.fromtimestamp(raw, timezone.utc)
        else:
            dt = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp(), dt.astimezone().strftime('%m-%d %H:%M')
    except (ValueError, OverflowError, OSError):
        return None, str(raw)[:32]


def normalize_cwd(raw_cwd):
    if not isinstance(raw_cwd, str) or not raw_cwd:
        return None
    value = raw_cwd
    if value.startswith('file://'):
        value = value[7:]
        if re.match(r'^/[A-Za-z]:/', value):
            value = value[1:]
        elif value.startswith('localhost/'):
            value = value[len('localhost'):]
        elif not value.startswith('/') and not re.match(r'^[A-Za-z]:/', value):
            value = '//' + value
        data = re.sub(rb'%([0-9a-fA-F]{2})', lambda m: bytes([int(m.group(1), 16)]),
                      value.encode('utf-8', 'surrogatepass'))
        value = data.decode('utf-8', 'replace')
    value = value.replace('\\', '/')
    if re.fullmatch(r'[A-Za-z]:/', value):
        return value
    return value.rstrip('/') or '/'


def _json_object(raw, keep):
    if keep and not keep(raw):
        return None
    try:
        obj = json.loads(raw)
    except UnicodeDecodeError:
        try:
            obj = json.loads(raw.decode('utf-8', 'replace'))
        except ValueError:
            return None
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


def json_lines(path, keep=None):
    try:
        with open(path, 'rb') as handle:
            for index, raw in enumerate(handle, 1):
                obj = _json_object(raw, keep)
                if obj is not None:
                    yield index, obj
    except OSError:
        return
