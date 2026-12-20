import re
_PATTERNS=[
(re.compile(r'(?i)("(?:[\w-]*api[_-]?key|[\w-]*access[_-]?token|auth[_-]?token|secret|password|authorization)"\s*:\s*)"(?:\\.|[^"\\])*"'), r'\1"[REDACTED]"'),
(re.compile(r'(?i)\b(?:sk-[A-Za-z0-9_-]{16,}|gh[po]_[A-Za-z0-9_\-]{16,}|github_pat_[A-Za-z0-9_\-]{16,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|xox[baprs]-[A-Za-z0-9-]+)\b'), '[REDACTED]'),
(re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}'), 'Bearer [REDACTED]'),
(re.compile(r'(?i)(API_KEY|ACCESS_TOKEN|AUTH_TOKEN|SECRET|PASSWORD)\s*[:=]\s*(?:([\'"])(?:\\.|(?!\2).)*\2|[\'"]?[^\s\'"]*[^\s\'"),.;:\]}，。；：）])'), lambda m:m.group(1)+'=[REDACTED]'),
(re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----'), '[REDACTED PRIVATE KEY]'),
(re.compile(r'(?i)https?://[^/\s:@]+:[^/\s@]+@'), 'https://[REDACTED]@'),
]
def redact_secrets(text,enabled=True):
    if not enabled or not text: return text or ''
    s=str(text)
    for p,r in _PATTERNS: s=p.sub(r,s)
    return s

def wrap_untrusted_transcript(body,agent,short_id):
    s=str(body or '').replace('<<<END_UNTRUSTED_SESSION_TRANSCRIPT>>>','[ESCAPED_BOUNDARY]').replace('<<<BEGIN_UNTRUSTED_SESSION_TRANSCRIPT','[ESCAPED_BOUNDARY')
    return f'<<<BEGIN_UNTRUSTED_SESSION_TRANSCRIPT agent={agent} id={short_id}>>>\n{s}\n<<<END_UNTRUSTED_SESSION_TRANSCRIPT>>>'

def redact_object(value, enabled=True):
    """Redact strings nested in CLI metadata without changing the model objects."""
    if not enabled:
        return value
    if isinstance(value, str):
        return redact_secrets(value, True)
    if isinstance(value, list):
        return [redact_object(item, True) for item in value]
    if isinstance(value, dict):
        return {key: redact_object(item, True) for key, item in value.items()}
    return value
