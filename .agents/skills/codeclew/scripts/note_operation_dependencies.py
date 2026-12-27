"""Read lexical call and declaration boundaries in a supplied source excerpt."""
from pathlib import Path
import runpy

S = runpy.run_path(str(Path(__file__).with_name('prepared_facts') / 'clew_profile_syntax.py'))
Source = S['Source']
KOTLIN = {'.kt', '.kts'}



def lexical_source(record):
    syntax = Source(record['file'], record['text'], record['startLine'], outcomes=True, python_fstrings=True)
    if S['language'](record['file']) not in S['SUPPORTED']:
        syntax.limits.add('SOURCE_LANGUAGE_UNAVAILABLE')
        return syntax
    if not syntax.python:
        # The shared lexer handles ordinary strings and comments. Refuse shapes
        # where unsupported literal/comment boundaries could create fake calls.
        for token in S['LEX'].finditer(record['text']):
            if (token.lastgroup == 'comment' and token[0].startswith('/*') and '/*' in token[0][2:]
                    or token.lastgroup == 'symbol' and token[0] in {'"', "'", '`'}):
                syntax.limits.add('UNVERIFIED_LITERAL_OR_COMMENT_EXTENT')
        if syntax.word(0) and any(syntax.word(i) == '/' and syntax.word(i + 1) == '*'
                                  for i in range(len(syntax.tokens) - 1)):
            syntax.limits.add('UNVERIFIED_LITERAL_OR_COMMENT_EXTENT')
        if S['language'](record['file']) in S['JAVASCRIPT'] and any(
                syntax.word(i) == '/' and syntax.word(i - 1) in {'=', '(', '[', ',', ':', 'return', '=>'}
                for i in range(len(syntax.tokens))):
            syntax.limits.add('UNVERIFIED_REGEX_LITERAL')
    if not syntax.limits:
        syntax.walk(0, len(syntax.tokens))
    return syntax


def chunks(syntax, a, b):
    """Comma groups at one token depth, retaining exact token coordinates."""
    groups = []
    first = a
    top = list(syntax.top(a, b))
    words = {syntax.word(i) for i in top}
    if {'<', ','} <= words:
        return None  # an angle list or comparison can change apparent arity
    for i in top:
        if syntax.word(i) == ',':
            groups.append((first, i))
            first = i + 1
    if first < b:
        groups.append((first, b))
    return groups


def opener_for(syntax, event):
    start = event.details['start']
    # The shared callable reader provides the Java declaration token directly.
    if syntax.java:
        found = syntax.java_callable(start, len(syntax.tokens), event.site.scope[:-1])
        return found[0][2] if found else None
    for i in syntax.top(start, len(syntax.tokens)):
        if syntax.word(i) in {'{', ';', '='}:
            break
        if syntax.word(i) == '(' and syntax.word(i - 1) == event.name and i in syntax.pairs:
            return i
    return None
