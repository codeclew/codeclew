"""Compare excerpt fingerprints and show local source differences."""
import difflib
from io import StringIO
from pathlib import Path
import re
import runpy
import tokenize

OP = runpy.run_path(str(Path(__file__).with_name('note_operation_dependencies.py')))
S = OP['S']

LINE_SENSITIVE = S['PYTHON'] | S['JAVASCRIPT'] | {'.kt', '.kts', '.go', '.swift', '.scala'}
JOINT = set('<>+-*/%=!&|^~?:.#@$\\')
DIRECTIVE = re.compile(r'(?:^\s*(?:#\s*(?:type:|coding[:=]|noqa\b|pyright:)|//\s*(?:go:|noinspection|@|#)|/\*[*!])|^\s*///|^\s*//!)')


def python_fingerprint(text):
    result, comments = [], []
    try:
        for token in tokenize.generate_tokens(StringIO(text).readline):
            kind = tokenize.tok_name[token.type]
            if kind == 'COMMENT':
                comments.append(token.string)
                if DIRECTIVE.search(token.string):
                    result.append((kind, token.string))
            elif kind == 'ERRORTOKEN' and not token.string.isspace():
                return None, comments
            elif kind in {'NL', 'ENDMARKER', 'ENCODING'} or kind == 'ERRORTOKEN':
                continue
            elif kind in {'NEWLINE', 'DEDENT'}:
                result.append((kind, ''))
            else:
                # INDENT and every literal/f-string token retain their spelling.
                result.append((kind, token.string))
    except (IndentationError, SyntaxError, tokenize.TokenError):
        return None, comments
    return result, comments


def fingerprint(record):
    dialect = S['language'](record['file'])
    text = record['text']
    if dialect in S['PYTHON']:
        return python_fingerprint(text)
    if dialect not in S['SUPPORTED']:
        return None, []
    # Unicode escapes in Java are interpreted before lexical analysis. Native
    # preprocessors and unsupported raw-string shapes also need a real review.
    if (dialect == '.java' and re.search(r'\\u+[0-9a-fA-F]{4}', text)
            or dialect in {'.cs', '.c', '.cpp', '.h'} and re.search(r'^\s*#', text, re.M)
            or dialect == '.rs' and re.search(r'\br#+"', text)):
        return None, []
    syntax = OP['lexical_source'](record)
    if syntax.limits:
        return None, []
    result, comments, previous = [], [], None
    for token in S['LEX'].finditer(text):
        kind, value = token.lastgroup, token[0]
        if kind == 'comment':
            comments.append(value)
            if DIRECTIVE.search(value):
                result.append((kind, value))
            continue
        if previous is not None:
            gap = text[previous.end():token.start()]
            if dialect in LINE_SENSITIVE and '\n' in gap:
                result.append(('lineBoundary', ''))
            if ((previous.lastgroup == kind == 'symbol' and previous[0][-1] in JOINT and value[0] in JOINT)
                    or kind == 'string' and previous.lastgroup == 'word'
                    or kind == 'string' and previous.lastgroup == 'symbol' and previous[0][-1] in JOINT):
                # Some compound operators and literal prefixes are not single
                # tokens in the shared lexical reader; preserve adjacency.
                result.append(('joint', 'separated' if gap else 'adjacent'))
        result.append((kind, value))
        previous = token
    return result, comments


def body_diff(old, new):
    return '\n'.join(difflib.unified_diff(old['text'].splitlines() if old else [],
                                          new['text'].splitlines() if new else [],
                                          fromfile='old', tofile='current', n=2, lineterm=''))
