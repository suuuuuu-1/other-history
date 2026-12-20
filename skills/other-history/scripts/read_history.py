#!/usr/bin/env python3
import argparse
import json
import os
import sys
from pathlib import Path

if __package__ in (None, ''):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.adapters import ADAPTERS
from scripts.adapters.dsh import DshCompressionUnavailable
from scripts.core.discovery import (
    AmbiguousSessionError, SessionNotFoundError, cwd_matches,
    discover_all_sessions, parse_extra_dirs, resolve_session,
)
from scripts.core.formatter import format_meta, format_stats, format_turns, preview_meta
from scripts.core.security import redact_object, redact_secrets
from scripts.core.slicer import slice_turns


def _nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('请输入非负整数')
    return number


def _range(value):
    try:
        start, end = map(int, value.split('-', 1))
        if 1 <= start <= end:
            return start, end
    except ValueError:
        pass
    raise argparse.ArgumentTypeError('请使用起止序号，例如 1-5')


def parser():
    cli = argparse.ArgumentParser(prog='read_history.py')
    sub = cli.add_subparsers(dest='cmd', required=True)
    for name in ('sources', 'list', 'overview', 'stats', 'read'):
        cmd = sub.add_parser(name)
        cmd.add_argument('--json', action='store_true')
        if name != 'sources':
            cmd.add_argument('--agent', action='append', choices=ADAPTERS)
        if name in ('list', 'overview', 'sources'):
            cmd.add_argument('--exclude-agent', action='append', default=[], choices=ADAPTERS)
        if name in ('list', 'overview'):
            cmd.add_argument('--cwd')
            cmd.add_argument('--limit', type=_nonnegative, default=20)
            cmd.add_argument('--include-subagents', action='store_true')
        if name == 'list':
            cmd.add_argument('--query')
            cmd.add_argument('--all', action='store_true')
        if name in ('stats', 'read'):
            cmd.add_argument('session')
        if name == 'stats':
            cmd.add_argument('--last', type=_nonnegative, default=5)
        if name == 'read':
            for flag in ('user-only', 'dialogue-only', 'with-tools', 'no-redact'):
                cmd.add_argument('--' + flag, action='store_true')
            for flag in ('head', 'tail', 'offset', 'limit', 'index', 'max-chars'):
                cmd.add_argument('--' + flag, type=_nonnegative)
            cmd.add_argument('--grep')
            cmd.add_argument('-C', '--context', type=_nonnegative, default=0)
            cmd.add_argument('--range', dest='range_spec', type=_range)
    return cli


def _print_json(data):
    print(json.dumps(data, ensure_ascii=False))


def _sources(args):
    rows = [source.to_dict() for name, adapter in ADAPTERS.items()
            if name not in args.exclude_agent
            for source in adapter.probe_sources(parse_extra_dirs())]
    if args.json:
        _print_json(redact_object(rows))
    else:
        for row in rows:
            state = 'yes' if row['exists'] else 'no'
            print(f"{row['agent']:<12} {redact_secrets(row['path'])} {state} ({row['session_count']})")
    return 0 if rows else 1


def _overview(candidates, args):
    counts = {}
    for candidate in candidates:
        row = counts.setdefault(candidate.agent, {
            'agent': candidate.agent, 'sessions': 0, 'latest_mtime': 0.0, 'active': 0,
        })
        row['sessions'] += 1
        row['latest_mtime'] = max(row['latest_mtime'], candidate.mtime)
        row['active'] += int(candidate.meta.is_active)
    rows = list(counts.values())[:args.limit or None]
    if args.json:
        _print_json(rows)
    else:
        for row in rows:
            print(f"{row['agent']:<12} sessions={row['sessions']:<4} "
                  f"active={row['active']} latest={row['latest_mtime']:.0f}")
    return 0 if rows else 1


def _matches(candidate, query):
    meta = candidate.meta
    texts = (meta.title, meta.first_user_msg, meta.last_user_msg)
    return (any(query in text.lower() for text in texts if text)
            or candidate.adapter.contains_query(candidate, query))


def _list(args):
    candidates = discover_all_sessions(args.agent, args.exclude_agent, args.include_subagents)
    if args.cwd:
        candidates = [c for c in candidates if cwd_matches(c.meta.cwd, args.cwd)]
    elif args.cmd == 'list' and not args.all:
        cwd = os.getcwd()
        local = [c for c in candidates if cwd_matches(c.meta.cwd, cwd)]
        if local:
            candidates = local
    if args.cmd == 'overview':
        return _overview(candidates, args)
    if args.query:
        query = args.query.lower()
        matches, dsh_decoder_unavailable = [], False
        for candidate in candidates:
            try:
                if _matches(candidate, query):
                    matches.append(candidate)
            except DshCompressionUnavailable:
                if candidate.agent != 'dsh':
                    raise
                dsh_decoder_unavailable = True
        if dsh_decoder_unavailable:
            message = ('dsh body search needs a Zstandard decoder; those sessions were skipped '
                       'while searching other agents')
            if args.agent and set(args.agent) == {'dsh'}:
                print(f'error: {message}', file=sys.stderr)
                return 2
            print(f'warning: {message}', file=sys.stderr)
        candidates = matches
    candidates = candidates[:args.limit or None]
    if args.json:
        _print_json([preview_meta(c.meta) for c in candidates])
    else:
        for candidate in candidates:
            print(format_meta(candidate.meta))
    return 0 if candidates else 1


def _read(candidate, args):
    with_tools = args.with_tools and not (args.user_only or args.dialogue_only)
    result = candidate.adapter.read_session(candidate, with_tools, args.dialogue_only)
    max_chars = args.max_chars
    if max_chars is None:
        max_chars = 0 if args.index is not None else 800
    view = slice_turns(
        result, user_only=args.user_only, dialogue_only=args.dialogue_only, grep=args.grep,
        context=args.context, head=args.head, tail=args.tail, offset=args.offset, limit=args.limit,
        index=args.index, range_spec=args.range_spec, max_chars=max_chars, redact=not args.no_redact,
    )
    if args.json:
        _print_json({
            'meta': preview_meta(result.meta, not args.no_redact),
            'turns': [turn.to_dict() for turn in view.turns],
            'trailing_tools': [tool.to_dict() for tool in view.trailing_tools],
            'total_turns': view.total_turns, 'warnings': view.warnings, 'untrusted_transcript': True,
        })
    else:
        print(format_turns(view, candidate.agent, candidate.meta.short_id))
    return 0 if view.turns or view.trailing_tools else 1


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    args = parser().parse_args(argv)
    try:
        if args.cmd == 'sources':
            return _sources(args)
        if args.cmd in ('list', 'overview'):
            return _list(args)
        candidate = resolve_session(args.session, args.agent)
        if args.cmd == 'read':
            return _read(candidate, args)
        stats = candidate.adapter.read_stats(candidate, args.last)
        if not args.last:
            stats.recent_turns = []
        if args.json:
            data = stats.to_dict()
            data['meta'] = preview_meta(stats.meta)
            _print_json(redact_object(data))
        else:
            print(format_stats(stats))
        return 0
    except AmbiguousSessionError as exc:
        print('会话 ID 匹配多个来源，请指定更长的 ID 或路径', file=sys.stderr)
        for candidate in exc.candidates:
            print(redact_secrets(f'  {candidate.meta.short_id} {candidate.agent} {candidate.path}'),
                  file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0
    except (SessionNotFoundError, OSError, ValueError) as exc:
        print(redact_secrets(f'error: {exc}'), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
