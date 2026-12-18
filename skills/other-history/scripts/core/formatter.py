from .security import wrap_untrusted_transcript, redact_secrets, redact_object


def _clip(value):
    line = ' '.join(str(value or '').split())
    return line if len(line) <= 120 else line[:117] + '...'


def preview_meta(meta, redact=True):
    data = redact_object(meta.to_dict(), redact)
    for key in ('title', 'project_name', 'first_user_msg', 'last_user_msg'):
        if data[key] is not None:
            data[key] = _clip(data[key])
    for sample in data['mid_user_samples']:
        sample['text'] = _clip(sample['text'])
    return data


def _summary(tools):
    names = []
    for tool in tools:
        label = _clip(tool.name)
        if tool.count > 1:
            label += f" ×{tool.count}"
        if tool.status in ("error", "failed", "cancelled"):
            label += f" ({tool.status})"
        names.append(label)
    return ", ".join(names)


def format_meta(meta):
    title = _clip(redact_secrets(meta.title or meta.first_user_msg or '-'))
    project = _clip(redact_secrets(meta.project_name or '-'))
    return f"{_clip(meta.short_id)}  {meta.agent:<12} {project:<18} {title}"


def format_turns(view, agent, short_id, show_boundary=True):
    lines = []
    for turn in view.turns:
        if turn.preceding_tools:
            lines.append('[Tools: ' + _summary(turn.preceding_tools) + ']')
        lines.append(f"[{turn.index}] {turn.timestamp} {turn.role}\n{turn.content}")
    if view.trailing_tools:
        lines.append('[trailing tools] ' + _summary(view.trailing_tools))
    body = '\n\n'.join(lines)
    return wrap_untrusted_transcript(body, agent, short_id) if show_boundary else body


def format_stats(stats):
    lines = [format_meta(stats.meta)]
    fields = [f"status={_clip(stats.status)}", f"model={_clip(stats.model or '-')}"]
    if stats.meta.turn_count is not None:
        fields.append(f"turns={stats.meta.turn_count}")
    if stats.context_window is not None:
        fields.append(f"context_window={stats.context_window}")
    if stats.duration_ms is not None:
        fields.append(f"duration_ms={stats.duration_ms}")
    lines.append(' '.join(fields))
    if stats.total_usage:
        lines.append(' '.join(f'{k}={v}' for k, v in vars(stats.total_usage).items()))
    for turn in stats.recent_turns:
        fields = [f'[{turn.index}]', turn.timestamp]
        for key in ('duration_ms', 'ttft_ms'):
            if getattr(turn, key) is not None:
                fields.append(f'{key}={getattr(turn, key)}')
        if turn.usage:
            fields.append(f'tokens={turn.usage.total_tokens}')
        if turn.tool_count:
            fields.append(f'tools={turn.tool_count}')
        lines.append(' '.join(filter(None, fields)))
    lines.extend(stats.notes)
    return redact_secrets('\n'.join(lines))
