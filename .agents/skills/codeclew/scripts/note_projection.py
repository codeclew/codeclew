"""Shared Markdown markers and strict input checks for numbered excerpts."""
import hashlib
import re

ANCHOR = re.compile(r'<!--\s*binding(?:-id)?\s*:\s*([\w.-]+)\s*-->|\[binding:([\w.-]+)\]')
HEADING = re.compile(r' {0,3}(#{1,6})\s+(.+?)\s*#*\s*$')
SOURCE_HEADINGS = {'sources', 'source references', 'source citations', '\u0438\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u0438'}


def sha(raw):
    return 'sha256:' + hashlib.sha256(raw).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def strict_object(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, 'DUPLICATE_JSON_KEY')
        value[key] = item
    return value


def blank(text, spans):
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + ' ' * (end - start) + text[end:]
    return text
