from dataclasses import dataclass, replace

from .security import redact_secrets


@dataclass
class SlicedView:
    turns: list
    trailing_tools: list
    total_turns: int
    warnings: list


def _clip(text, limit, index):
    if not limit or len(text) <= limit:
        return text
    marker = f'\n[... 省略部分内容，用 --index {index} --max-chars 0 查看全文 ...]\n'
    if len(marker) >= limit:
        return text[:limit]
    remaining = limit - len(marker)
    head = int(remaining * .6)
    tail = remaining - head
    return text[:head] + marker + text[-tail:]


def slice_turns(result, user_only=False, dialogue_only=False, grep=None, context=0,
                head=None, tail=None, offset=None, limit=None, index=None,
                range_spec=None, max_chars=800, redact=True):
    turns = list(result.turns)
    if user_only:
        turns = [t for t in turns if t.role == 'user']
    elif dialogue_only:
        turns = [t for t in turns if t.role in ('user', 'assistant')]
    if grep:
        query = grep.lower()
        ids = set()
        for i, turn in enumerate(turns):
            if query in turn.content.lower():
                ids.update(range(max(0, i - context), min(len(turns), i + context + 1)))
        turns = [t for i, t in enumerate(turns) if i in ids]
    if index is not None:
        turns = [t for t in turns if t.index == index]
    elif range_spec:
        start, end = range_spec
        turns = [t for t in turns if start <= t.index <= end]
    elif offset is not None:
        count = 20 if limit is None else limit
        turns = turns[offset:] if count == 0 else turns[offset:offset + count]
    elif head is not None:
        turns = turns[:head]
    else:
        count = tail if tail is not None else limit if limit is not None else 20
        turns = turns[-count:] if count else turns

    def visible_tools(tools):
        if user_only or dialogue_only:
            return []
        return [
            replace(tool, **{
                field: redact_secrets(value, redact)
                for field, value in vars(tool).items() if isinstance(value, str)
            })
            for tool in tools
        ]

    out = []
    for turn in turns:
        text = _clip(redact_secrets(turn.content, redact), max_chars, turn.index)
        out.append(replace(turn, content=text, preceding_tools=visible_tools(turn.preceding_tools)))
    at_end = turns and turns[-1].index == result.total_turns
    trailing = visible_tools(result.trailing_tools) if at_end else []
    return SlicedView(out, trailing, result.total_turns, result.warnings)
