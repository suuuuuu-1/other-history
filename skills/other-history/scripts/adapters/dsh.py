"""Read-only adapter for DeepSeek Harness (dsh) session logs."""

import importlib
import io
import json
import os
import re
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from .base import BaseAdapter, dialogue_result, set_previews, text_content, with_attachments
from scripts.core.io_utils import normalize_cwd, parse_iso_timestamp
from scripts.core.models import (
    SessionCandidate, SessionMeta, SessionStats, SourceStatus, TokenUsage,
    ToolBatch, Turn, TurnMetric,
)

_SESSION_FILE = re.compile(r"^session\.v(\d+)\.jsonl\.zstd$")
_PREVIEW_EVENTS = 512
_SAMPLE_LIMIT = 600


class DshCompressionUnavailable(OSError):
    def __init__(self):
        super().__init__(
            "dsh history requires a Zstandard decoder. Install Python 3.14+ "
            "or an optional package such as zstandard, pyzstd, or backports.zstd."
        )


def _dict(value):
    return value if isinstance(value, dict) else {}


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _short(value, limit=_SAMPLE_LIMIT):
    text = text_content(value)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _event_time(event):
    value = _number(event.get("time"))
    if value is not None and value > 100000000000:
        value /= 1000
    return parse_iso_timestamp(value)


def _content_text(container):
    container = _dict(container)
    content = container.get("content")
    if not isinstance(content, list):
        return text_content(content)
    texts, files = [], []
    for item in content:
        if not isinstance(item, dict):
            if isinstance(item, str):
                texts.append(item)
            continue
        kind = item.get("type")
        if kind == "text":
            texts.append(text_content(item.get("text")))
        elif kind == "image":
            attachment = item.get("attachment")
            file_info = dict(attachment if isinstance(attachment, dict) else item)
            if file_info.get("mediaType") and not file_info.get("mime"):
                file_info["mime"] = file_info["mediaType"]
            files.append(file_info)
    return with_attachments("\n".join(x for x in texts if x), files)


def _dialogue(event):
    kind = event.get("type")
    data = _dict(event.get("data"))
    if kind == "user/message":
        return "user", _content_text(data)
    if kind == "assistant/message":
        return "assistant", _content_text(data.get("message"))
    return None, ""


def _usage(value):
    value = _dict(value)
    if not value:
        return None

    def count(*names):
        for name in names:
            number = _number(value.get(name))
            if number is not None:
                return int(number)
        return 0

    input_tokens = count("inputTokens", "input_tokens")
    cache_read = count("cacheReadTokens", "cache_read_tokens")
    cache_write = count("cacheWriteTokens", "cache_creation_tokens", "cache_write_tokens")
    output_tokens = count("outputTokens", "output_tokens")
    total = count("totalTokens", "total_tokens")
    if not total:
        total = input_tokens + cache_read + cache_write + output_tokens
    return TokenUsage(input_tokens, cache_read, cache_write, output_tokens, total)


def _add_usage(total, value):
    if not value:
        return
    for field in vars(total):
        setattr(total, field, getattr(total, field) + getattr(value, field))


def _row_value(cache, name):
    rows = _dict(_dict(cache).get("record")).get("rows")
    row = _dict(rows).get(name)
    return row.get("val") if isinstance(row, dict) and "val" in row else row


def _find_key(value, key):
    if isinstance(value, dict):
        if key in value:
            return value[key]
        for child in value.values():
            found = _find_key(child, key)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_key(child, key)
            if found is not None:
                return found
    return None


def _read_cache(path):
    try:
        with path.open(encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _make_reader(raw):
    for name in ("compression.zstd", "zstandard", "pyzstd", "backports.zstd"):
        try:
            module = importlib.import_module(name)
        except (ImportError, ModuleNotFoundError):
            continue
        decompressor = getattr(module, "ZstdDecompressor", None)
        if decompressor is not None:
            instance = decompressor()
            stream_reader = getattr(instance, "stream_reader", None)
            if stream_reader is not None:
                try:
                    return stream_reader(raw, read_across_frames=True)
                except TypeError:
                    return stream_reader(raw)
        zstd_file = getattr(module, "ZstdFile", None)
        if zstd_file is not None:
            try:
                return zstd_file(raw, mode="rb")
            except TypeError:
                return zstd_file(raw)
        decompress = getattr(module, "decompress", None)
        if decompress is not None:
            return io.BytesIO(decompress(raw.read()))
    raise DshCompressionUnavailable()


def _zstd_module():
    for name in ("compression.zstd", "zstandard", "pyzstd", "backports.zstd"):
        try:
            module = importlib.import_module(name)
        except (ImportError, ModuleNotFoundError):
            continue
        if any(getattr(module, attr, None) is not None
               for attr in ("ZstdDecompressor", "ZstdFile", "decompress")):
            return name, module
    return None, None


def _decoder_available():
    name, _ = _zstd_module()
    return name


@contextmanager
def _decompressed(path):
    with open(path, "rb") as raw:
        reader = _make_reader(raw)
        try:
            yield reader
        finally:
            try:
                reader.close()
            except (AttributeError, OSError):
                pass


def _iter_valid_frames(path):
    _, module = _zstd_module()
    if module is None:
        return
    decompressor_cls = getattr(module, "ZstdDecompressor", None)
    if decompressor_cls is None:
        return
    try:
        data = Path(path).read_bytes()
    except OSError:
        return
    pos, total = 0, len(data)
    while pos + 4 <= total and data[pos:pos + 4] == b"\x28\xb5\x2f\xfd":
        instance = decompressor_cls()
        factory = getattr(instance, "decompressobj", None)
        if factory is None:
            return
        obj = factory()
        try:
            chunk = obj.decompress(data[pos:])
        except Exception as exc:
            if type(exc).__name__ == "ZstdError" or isinstance(exc, (OSError, EOFError)):
                return
            raise
        if chunk:
            yield chunk
        unused = getattr(obj, "unused_data", b"")
        if not unused:
            return
        next_pos = total - len(unused)
        if next_pos <= pos:
            return
        pos = next_pos


def _parse_event_lines(chunks, start_line=1, limit=None):
    buffer = b""
    line_number = start_line - 1
    for chunk in chunks:
        buffer += chunk
        while True:
            idx = buffer.find(b"\n")
            if idx < 0:
                break
            raw = buffer[:idx].rstrip(b"\x00\r\n")
            buffer = buffer[idx + 1:]
            line_number += 1
            if not raw:
                continue
            try:
                event = json.loads(raw.decode("utf-8", "replace"))
            except (ValueError, TypeError):
                continue
            if isinstance(event, dict):
                yield line_number, event
                if limit and line_number >= limit:
                    return
    raw = buffer.rstrip(b"\x00\r\n")
    if raw:
        line_number += 1
        try:
            event = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            return
        if isinstance(event, dict):
            yield line_number, event


def _events(path, limit=None):
    emitted = 0
    truncated = False
    try:
        with _decompressed(path) as reader:
            stream = reader if isinstance(reader, (io.BufferedIOBase, io.BytesIO)) else io.BufferedReader(reader)
            for line_number, raw in enumerate(stream, 1):
                emitted = line_number
                raw = raw.rstrip(b"\x00\r\n")
                if not raw:
                    continue
                try:
                    event = json.loads(raw.decode("utf-8", "replace"))
                except (ValueError, TypeError):
                    continue
                if isinstance(event, dict):
                    yield line_number, event
                    if limit and line_number >= limit:
                        return
    except DshCompressionUnavailable:
        raise
    except (OSError, EOFError):
        truncated = True
    except Exception as exc:
        if type(exc).__name__ == "ZstdError":
            truncated = True
        else:
            raise
    if truncated:
        for line_number, event in _parse_event_lines(_iter_valid_frames(path), limit=limit):
            if line_number > emitted:
                yield line_number, event


def _session_info(events):
    info, title, users, count, native_turn_count = {}, None, [], 0, 0
    current_turn = None
    for _, event in events:
        data = _dict(event.get("data"))
        if event.get("type") == "turn/start":
            current_turn = _number(data.get("turn"))
            if current_turn is not None:
                native_turn_count = max(native_turn_count, int(current_turn))
        event_turn = _number(data.get("turn")) or current_turn
        if event_turn is not None:
            native_turn_count = max(native_turn_count, int(event_turn))
        if event.get("type") == "session" and not info:
            info = event
        if event.get("type") == "session/title":
            title = _dict(event.get("data")).get("title") or title
        role, text = _dialogue(event)
        if text.strip():
            count += 1
            if role == "user":
                users.append(text)
    return info, title, users, count, native_turn_count


def _normalize_session_id(value):
    text = str(value or "")
    return text[8:] if text.startswith("session-") else text


def _session_id(path):
    return _normalize_session_id(path.parent.name)


def _project_name(cwd, path):
    if cwd:
        return Path(cwd).name or cwd
    return path.parent.parent.name.strip("-") or path.parent.name


class DshAdapter(BaseAdapter):
    name = "dsh"
    env_var = "DSH_HOME"

    def home(self):
        return Path(os.getenv(self.env_var, Path.home() / ".dsh")).expanduser()

    def roots(self, extra_dirs=None):
        roots = [self.home() / "sessions"]
        for agent, path in extra_dirs or []:
            if agent in (None, self.name):
                roots.append(path / "sessions" if (path / "sessions").is_dir() else path)
        return list(dict.fromkeys(roots))

    @staticmethod
    def _paths(root):
        selected = {}
        try:
            paths = root.glob("*/*/session.v*.jsonl.zstd")
        except OSError:
            return []
        for path in paths:
            match = _SESSION_FILE.match(path.name)
            if not match:
                continue
            key, version = str(path.parent.resolve()), int(match.group(1))
            if key not in selected or version > selected[key][0]:
                selected[key] = (version, path)
        return [item[1] for item in selected.values()]

    def probe_sources(self, extra_dirs=None):
        decoder = _decoder_available()
        notes = "" if decoder else (
            "Zstandard decoder unavailable. Metadata listing works, but read, stats, "
            "and query require Python 3.14+ or an optional zstandard package."
        )
        return [SourceStatus(self.name, str(root), root.exists(), len(self._paths(root)),
                             self.env_var, notes)
                for root in self.roots(extra_dirs)]

    def discover(self, extra_dirs=None):
        out = []
        for root in self.roots(extra_dirs):
            for path in self._paths(root):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                out.append(SessionCandidate(
                    self.name, str(path), _session_id(path), str(path), adapter=self,
                    mtime=stat.st_mtime, size_bytes=stat.st_size,
                ))
        return out

    def _cache(self, sid):
        return _read_cache(self.home() / "storages/session_projcache/sessions" /
                           ("session-" + sid + ".json"))

    def peek_meta(self, candidate):
        if candidate.meta:
            return candidate.meta
        path, stat = Path(candidate.path), Path(candidate.path).stat()
        sid, cache = candidate.session_id or _session_id(path), self._cache(candidate.session_id or _session_id(path))
        identity = _dict(_dict(cache).get("record")).get("identity")
        cwd = normalize_cwd(_dict(identity).get("cwd")) or normalize_cwd(_row_value(cache, "workingDirectory"))
        title, users, info = _row_value(cache, "title"), [], {}
        stats = _row_value(cache, "sessionStats")
        count = _dict(stats).get("turns") if isinstance(stats, dict) else None
        boundary = _row_value(cache, "turnBoundary")
        if not isinstance(count, int) and isinstance(boundary, dict):
            count = boundary.get("lastTurn")
        outline = _row_value(cache, "turnOutline")
        if not isinstance(count, int) and isinstance(outline, dict):
            turns = outline.get("turns")
            count = len(turns) if isinstance(turns, list) else None
        if not isinstance(count, int):
            count = None
        try:
            preview = list(_events(path, _PREVIEW_EVENTS))
            info, event_title, users, event_count, native_count = _session_info(preview)
            title = event_title or title
            if count is None and len(preview) < _PREVIEW_EVENTS:
                count = native_count or event_count
            header_id = _normalize_session_id(info.get("id")) if info.get("id") else ""
            sid, cwd = header_id or sid, normalize_cwd(info.get("cwd")) or cwd
        except DshCompressionUnavailable:
            pass
        delegation = info.get("delegationDepth")
        if delegation is None:
            delegation = _find_key(cache, "delegationDepth")
        is_subagent = (_number(delegation) or 0) > 0
        is_active = (path.parent / "session.lock").exists() and time.time() - stat.st_mtime < 300
        candidate.session_id = sid
        candidate.meta = set_previews(SessionMeta(
            sid[:8], sid, self.name, str(path), str(path), cwd, _project_name(cwd, path),
            title if isinstance(title, str) else None, stat.st_mtime, stat.st_size, count,
            is_subagent=is_subagent, is_active=is_active,
        ), users)
        return candidate.meta

    def contains_query(self, candidate, query_lower):
        return any(str(query_lower).lower() in json.dumps(event, ensure_ascii=False).lower()
                   for _, event in _events(candidate.path))

    def read_session(self, candidate, with_tools=False, dialogue_only=False):
        meta = self.peek_meta(candidate)
        with_tools = with_tools and not dialogue_only
        turns, pending_for_next, call_batches = [], [], {}
        for line, event in _events(candidate.path):
            kind, data = event.get("type"), _dict(event.get("data"))
            if with_tools and kind == "tool/call":
                call_id = data.get("callId")
                key = str(call_id) if call_id is not None else None
                batch = call_batches.get(key) if key else None
                if batch is None:
                    batch = ToolBatch(
                        str(data.get("name") or "tool"),
                        sample_args=_short(data.get("arguments")) if data.get("arguments") is not None else None,
                    )
                    if key:
                        call_batches[key] = batch
                if not any(item is batch for item in pending_for_next):
                    pending_for_next.append(batch)
                continue
            if with_tools and kind == "tool/result":
                message = _dict(data.get("message"))
                source = _dict(message.get("source"))
                call_id = (data.get("toolCallId") or message.get("toolCallId") or
                           source.get("callId") or source.get("toolCallId"))
                output, error = _short(_content_text(message)), bool(data.get("error") or message.get("isError"))
                key = str(call_id) if call_id is not None else None
                batch = call_batches.get(key) if key else None
                if batch is None:
                    batch = ToolBatch("tool", sample_output=output, status="error" if error else None)
                    if key:
                        call_batches[key] = batch
                    pending_for_next.append(batch)
                else:
                    batch.sample_output = output or batch.sample_output
                    if error:
                        batch.status = "error"
                continue
            role, text = _dialogue(event)
            if role and text.strip():
                epoch, stamp = _event_time(event)
                index = len(turns) + 1
                turns.append(Turn(index, role, stamp, epoch, text, list(pending_for_next), line))
                pending_for_next = []
        result = dialogue_result(meta, turns, pending_for_next)
        meta.turn_count = len(turns)
        result.total_turns = len(turns)
        return result

    def read_stats(self, candidate, last_n=5):
        meta, model, total, metrics, tool_counts = self.peek_meta(candidate), None, TokenUsage(), {}, Counter()
        status, last_epoch = "unknown", None
        active_turn, terminal_status = False, None
        for _, event in _events(candidate.path):
            kind, data = event.get("type"), _dict(event.get("data"))
            epoch, stamp = _event_time(event)
            last_epoch = epoch or last_epoch
            if kind == "model/selection":
                model = data.get("model") or model
            elif kind == "request/header":
                model = _dict(_dict(data.get("header")).get("config")).get("model") or model
            elif kind == "tool/call":
                turn = _number(data.get("turn"))
                if turn is not None:
                    tool_counts[int(turn)] += 1
                if terminal_status is not None:
                    terminal_status = None
                    active_turn = True
            elif kind in ("tool/result", "step/start"):
                if terminal_status is not None:
                    terminal_status = None
                    active_turn = True
            elif kind == "assistant/message":
                message, source = _dict(data.get("message")), _dict(_dict(data.get("message")).get("source"))
                model = source.get("model") or model
                turn = _number(data.get("turn"))
                if turn is None:
                    continue
                metric = metrics.setdefault(int(turn), TurnMetric(int(turn)))
                metric.timestamp = stamp or metric.timestamp
                usage = _usage(data.get("usage"))
                if usage:
                    if metric.usage is None:
                        metric.usage = usage
                    else:
                        _add_usage(metric.usage, usage)
                    _add_usage(total, usage)
                if terminal_status is not None:
                    terminal_status = None
                    active_turn = True
            elif kind == "turn/start":
                active_turn, terminal_status = True, None
            elif kind == "turn/end":
                reason = _dict(data.get("reason"))
                active_turn = False
                terminal_status = "error" if reason.get("kind") == "error" or reason.get("error") else "completed"
            elif kind == "user/message":
                if terminal_status is not None:
                    terminal_status = None
                    active_turn = True
        recent = []
        for turn in sorted(metrics):
            metric = metrics[turn]
            metric.tool_count = tool_counts.get(turn, 0)
            recent.append(metric)
        elapsed = max(0.0, time.time() - last_epoch) if last_epoch is not None else None
        if active_turn:
            status = "running"
        elif terminal_status is not None:
            status = terminal_status
        elif elapsed is not None and elapsed < 180:
            status = "running"
        notes = ["DSH history was read from a multi-frame Zstandard stream."] if meta.size_bytes > 4 * 1024 * 1024 else []
        return SessionStats(meta, status, seconds_since_last_event=elapsed, model=model,
                            total_usage=total if any(vars(total).values()) else None,
                            recent_turns=recent[-last_n:] if last_n else [], notes=notes)
