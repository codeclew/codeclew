"""Conservative source-shape evidence for retained, possibly partial excerpts."""

from bisect import bisect_right
from dataclasses import dataclass
from io import StringIO
from pathlib import PurePosixPath
import re
import tokenize


WORD = r'(?:[^\W\d]|[_$])[\w$]*'
LEX = re.compile(
    r'''(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)|'''
    r'''(?P<string>"""[\s\S]*?"""|''' + "'''[\\s\\S]*?'''|" +
    r'''"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|'''
    r'(?P<number>0[xX][0-9a-fA-F_]+|0[bB][01_]+|[0-9][0-9_]*(?:\.[0-9][0-9_]*)?(?:[eE][+-]?[0-9_]+)?[fFdDuUlL]*)|'
    rf'(?P<word>{WORD})|(?P<symbol>===|!==|=>|->|\?\.|\?:|::|\?\?=?|'
    r'==|!=|<=|>=|&&|\|\||\+\+|--|\+=|-=|\*=|/=|%=|\*\*|//|[^\s])'
)
PAIRS = {'(': ')', '[': ']', '{': '}'}
BRANCHES = {'if', 'elif', 'for', 'while', 'switch', 'when', 'match', 'unless', 'unless?'}
CONDITIONALS = {'if', 'elif', 'unless'}
EXIT_WORDS = {'return', 'throw', 'raise', 'continue', 'break', 'yield'}
CLASS_WORDS = {'class', 'object', 'struct', 'interface', 'record', 'enum', 'trait', 'namespace', 'module', 'impl'}
DECLARATIONS = {'var', 'val', 'let', 'const', 'final', 'mut', 'static', 'public', 'private', 'protected', 'internal'}
CALL_EXCLUSIONS = BRANCHES | EXIT_WORDS | CLASS_WORDS | {'catch', 'except', 'synchronized', 'with', 'super', 'this'}
CONTINUING = {'.', '?.', ',', '=', '=>', '->', '+', '-', '*', '/', '&&', '||', '?:', '??', '?', '::', '<', '>'}
ASSIGNMENTS = {'=', '+=', '-=', '*=', '/=', '%=', '??='}
LITERAL_WORDS = {'null', 'true', 'false', 'None', 'True', 'False', 'nil', 'undefined'}
JAVA_MODIFIERS = {'public', 'protected', 'private', 'abstract', 'static', 'final', 'synchronized',
                  'native', 'strictfp', 'default'}
JAVA_PRIMITIVES = {'boolean', 'byte', 'char', 'double', 'float', 'int', 'long', 'short'}
JAVA_NON_NAMES = JAVA_MODIFIERS | JAVA_PRIMITIVES | {
    'assert', 'break', 'case', 'catch', 'class', 'const', 'continue', 'do', 'else', 'enum', 'extends', 'false',
    'finally', 'for', 'goto', 'if', 'implements', 'import', 'instanceof', 'interface', 'new', 'null',
    'package', 'return', 'super', 'switch', 'this', 'throw', 'throws', 'transient', 'true', 'try', 'void',
    'volatile', 'while', '_',
}
PYTHON = {'.py', '.pyi'}
TYPESCRIPT = {'.ts', '.tsx', '.mts', '.cts'}
TYPESCRIPT_TYPE_INFIX = {'.', '|', '&', 'extends', '?', ':', '=>'}
TYPESCRIPT_TYPE_CONTINUING = TYPESCRIPT_TYPE_INFIX | {'keyof', 'typeof', 'readonly', 'infer',
                                                   'unique', 'new', 'is', 'asserts'}
JAVASCRIPT = TYPESCRIPT | {'.js', '.jsx', '.mjs', '.cjs'}
ORDERED_CALL_OPERANDS = PYTHON | {
    '.java', '.kt', '.kts', '.cs',
} | JAVASCRIPT
SUPPORTED = PYTHON | {
    '.kt', '.kts', '.java', '.cs', '.ts', '.tsx', '.js', '.jsx', '.mjs', '.mts',
    '.cjs', '.cts', '.rs', '.go', '.swift', '.scala', '.php', '.c', '.cpp', '.h',
}
MAX_NESTING = 48
MAX_EVENTS = 12000


@dataclass(frozen=True)
class Token:
    text: str
    kind: str
    start: int
    end: int
    line: int
    last: int


@dataclass(frozen=True)
class Site:
    text: str
    lines: tuple
    scope: tuple
    premises: tuple
    column: int


@dataclass(frozen=True)
class Event:
    kind: str
    site: Site
    name: str
    details: dict


@dataclass(frozen=True)
class Fallthrough:
    guards: tuple
    exits: frozenset


def definite_exit(result):
    return result if isinstance(result, str) else None


def exit_types(result):
    if isinstance(result, Fallthrough):
        return result.exits
    return frozenset((result,)) if definite_exit(result) else frozenset()


def merge_exits(exits):
    return next(iter(exits)) if len(exits) == 1 else 'abrupt'


def lex(source, first, line_offsets, python, *, python_fstrings=False):
    if python:
        try:
            tokens = python_lex(source, first, line_offsets, keep_fstrings=python_fstrings)
        except (IndentationError, SyntaxError, tokenize.TokenError):
            return [], 'PYTHON_FRAGMENT_PARSE_UNAVAILABLE'
        return tokens, None
    def line(offset):
        return first + bisect_right(line_offsets, offset) - 1
    return [Token(match[0], match.lastgroup, match.start(), match.end(),
                  line(match.start()), line(match.end() - 1))
            for match in LEX.finditer(source) if match.lastgroup != 'comment'], None


def python_lex(source, first, offsets, *, keep_fstrings=False):
    result = []
    kinds = {tokenize.NAME: 'word', tokenize.NUMBER: 'number', tokenize.STRING: 'string',
             tokenize.INDENT: 'indent', tokenize.DEDENT: 'dedent', tokenize.OP: 'symbol'}
    strings = []
    for token in tokenize.generate_tokens(StringIO(source).readline):
        name = tokenize.tok_name[token.type]
        if keep_fstrings and name == 'FSTRING_START':
            strings.append(token.start)
            continue
        if strings:
            if name == 'FSTRING_END':
                row, col = strings.pop()
                if not strings:
                    last, end_col = token.end
                    start, end = offsets[row - 1] + col, offsets[last - 1] + end_col
                    result.append(Token(source[start:end], 'string', start, end, first + row - 1, first + last - 1))
            continue
        if token.type not in kinds:
            continue
        row, col = token.start
        last, end_col = token.end
        start = offsets[min(row - 1, len(offsets) - 1)] + col
        end = offsets[min(last - 1, len(offsets) - 1)] + end_col
        word = {tokenize.INDENT: '{', tokenize.DEDENT: '}'}.get(token.type, token.string)
        result.append(Token(word, kinds[token.type], start, end, first + row - 1, first + last - 1))
    return result


def line_starts(text):
    return [0, *(match.end() for match in re.finditer('\n', text))]


def language(path):
    return PurePosixPath(path).suffix.lower()


def short(text, limit=200):
    value = ' '.join(line.strip() for line in text.splitlines()).strip()
    return value if len(value) <= limit else value[:limit - 1] + '…'


class Source:
    def __init__(self, path, text, first, *, outcomes=False, python_fstrings=False):
        self.text = text
        self.first = first
        self.offsets = line_starts(text)
        dialect = language(path)
        self.python = dialect in PYTHON
        self.java = dialect == '.java'
        self.typescript = dialect in TYPESCRIPT
        self.ordered_operands = dialect in ORDERED_CALL_OPERANDS
        self.await_syntax = self.python or dialect in JAVASCRIPT
        self.outcomes = outcomes
        self.block = ()
        self.protected_statements = {}
        self.context_entries = set()
        self.tokens, error = lex(text, first, self.offsets, self.python, python_fstrings=python_fstrings)
        self.pairs, self.events = {}, []
        self.limits = {error} if error else set()
        self.stop_after_exit = outcomes
        stack = []
        for i, token in enumerate(self.tokens):
            if token.text in PAIRS:
                stack.append(i)
            elif token.text in PAIRS.values():
                if stack and PAIRS[self.tokens[stack[-1]].text] == token.text:
                    self.pairs[stack.pop()] = i
                else:
                    self.limits.add('PARTIAL_SOURCE_STRUCTURE')
        if stack:
            self.limits.add('PARTIAL_SOURCE_STRUCTURE')

    def word(self, i):
        return self.tokens[i].text if 0 <= i < len(self.tokens) else ''

    def raw(self, a, b):
        if a >= b:
            return ''
        return short(self.text[self.tokens[a].start:self.tokens[b - 1].end])

    def sites(self, a, b, scope, premises):
        start = self.tokens[a]
        end = self.tokens[max(a, b - 1)]
        line = min(start.line - self.first, len(self.offsets) - 1)
        return Site(self.raw(a, b), (start.line, end.last), scope, premises,
                    start.start - self.offsets[line])

    def event(self, kind, a, b, scope, premises, name, **details):
        if len(self.events) >= MAX_EVENTS:
            self.limits.add('SOURCE_EVENT_LIMIT')
        else:
            if self.outcomes:
                details.update(block=self.block, start=a)
            if self.context_entries and any(line in self.context_entries for _, _, line in premises):
                details['in_context_suite'] = True
            self.events.append(Event(kind, self.sites(a, b, scope, premises), name, details))

    def top(self, a, b):
        while a < b:
            yield a
            a = self.pairs.get(a, a) + 1

    def boundary(self, a, end):
        for i in self.top(a, end):
            word = self.word(i)
            if word in {';', '{', '}'}:
                return i
            if (i > a and self.tokens[i].line > self.tokens[i - 1].last
                    and word not in CONTINUING and self.word(i - 1) not in CONTINUING):
                # Python INDENT starts after the header's newline.
                return i
        return end

    def condition(self, a, end):
        i = a + 1
        if self.word(i) == '(' and i in self.pairs and not self.python:
            return self.raw(i + 1, self.pairs[i]), self.pairs[i] + 1
        b = self.boundary(i, end)
        colon = b - 1 if self.word(b - 1) == ':' else b
        return self.raw(i, colon), b

    def expression(self, a, b):
        literals = []
        for i in range(a, b):
            token = self.tokens[i]
            if token.kind in ('string', 'number') or token.text in LITERAL_WORDS:
                literal = token.text
                if token.kind == 'number' and self.word(i - 1) == '-' and (i < a + 2 or self.word(i - 2)
                        in {'=', '(', ',', ':', 'return', '<', '<=', '>', '>=', '==', '!='}):
                    literal = '-' + literal
                literal = short(literal, 100)
                if literal not in literals:
                    literals.append(literal)
        return literals[:8]

    def java_name(self, i):
        return 0 <= i < len(self.tokens) and self.tokens[i].kind == 'word' and self.word(i) not in JAVA_NON_NAMES

    def java_annotations(self, i):
        while self.word(i) == '@' and self.java_name(i + 1):
            i += 2
            while self.word(i) == '.' and self.java_name(i + 1):
                i += 2
            if self.word(i) == '(' and i in self.pairs:
                i = self.pairs[i] + 1
        return i

    def java_dimensions(self, i):
        while self.word(start := self.java_annotations(i)) == '[' and self.word(start + 1) == ']':
            i = start + 2
        return i

    def java_type(self, i, depth=0):
        if depth >= MAX_NESTING:
            return None
        start = self.java_annotations(i)
        if self.word(start) in JAVA_PRIMITIVES:
            return self.java_dimensions(start + 1)
        while self.java_name(start):
            end = start + 1
            if self.word(end) == '<':
                end = self.java_type_list(end, depth + 1)
                if end is None:
                    return None
            if self.word(end) != '.' or self.word(end + 1) in {'.', 'this'}:
                return self.java_dimensions(end)
            start = self.java_annotations(end + 1)
        return None

    def java_type_list(self, i, depth=0, *, formals=False):
        while True:
            start = self.java_annotations(i + 1)
            if (formals and self.java_name(start)) or (not formals and self.word(start) == '?'):
                i = start + 1
                if self.word(i) == 'extends' or not formals and self.word(i) == 'super':
                    i = self.java_type(i + 1, depth)
                    while formals and i is not None and self.word(i) == '&':
                        i = self.java_type(i + 1, depth)
            elif not formals:
                i = self.java_type(start, depth)
            else:
                return None
            if i is None or self.word(i) != ',':
                return i + 1 if i is not None and self.word(i) == '>' else None

    def java_parameters(self, params):
        """Read formal bindings, including types whose argument lists contain commas."""
        start, end = params + 1, self.pairs[params]
        result = []
        while start < end:
            kind = self.java_annotations(start)
            if self.word(kind) == 'final':
                kind += 1
            name = self.java_type(kind)
            if name is None:
                return None
            dots = self.java_annotations(name)
            if all(self.word(dots + offset) == '.' for offset in range(3)):
                name = dots + 3
            receiver = not result and (self.word(name) == 'this' or
                                       self.word(name + 1) == '.' and self.word(name + 2) == 'this')
            if not receiver and not self.java_name(name):
                return None
            split = self.java_dimensions(name + (3 if receiver and self.word(name) != 'this' else 1))
            result.append((start, name, split, receiver))
            if split == end:
                return result
            if split >= end - 1 or self.word(split) != ',':
                return None
            start = split + 1
        return result

    def java_callable(self, a, end, scope):
        i = a
        while self.word(i) in JAVA_MODIFIERS or self.word(i) == '@':
            after = self.java_annotations(i) if self.word(i) == '@' else i + 1
            if after == i:
                return None
            i = after
        if self.word(i) == '<':
            i = self.java_type_list(i, formals=True)
            if i is None:
                return None
        start = self.java_annotations(i)
        member = scope and scope[-1][0] == 'type'
        constructor = self.java_name(start) and self.word(start + 1) == '(' and (
            member and self.word(start) == scope[-1][1] or start > a and not scope)
        if constructor:
            name = start
        elif self.word(start) == 'void':
            name = start + 1
        else:
            name = self.java_type(start)
        if name is None or not self.java_name(name):
            return None
        params = name + 1
        if self.word(params) != '(' or params not in self.pairs or self.java_parameters(params) is None:
            return None
        body = self.java_dimensions(self.pairs[params] + 1)
        if self.word(body) == 'throws':
            while self.word(body) in {'throws', ','}:
                body = self.java_type(body + 1)
                if body is None:
                    return None
        if body < end and (self.word(body) == '{' or self.word(body) == ';' and member and not constructor):
            return ('callable', self.word(name), params), body
        return None

    def typescript_angle_list(self, a, end):
        depth = 0
        for i in self.top(a, end):
            word = self.word(i)
            if word == '<':
                depth += 1
            elif word in {'>', '>='}:
                depth -= 1
                if not depth:
                    return i
            elif word in {';', '}'} or word in PAIRS and i not in self.pairs:
                break
        return None

    def typescript_type_end(self, a, end):
        """Find the extent of the erased type without evaluating any of its tokens."""
        while a < end:
            word = self.word(a)
            if word in {';', '}'}:
                return a
            if word in PAIRS and a not in self.pairs:
                return end
            if word == '<':
                close = self.typescript_angle_list(a, end)
                a = close + 1 if close is not None else end
            else:
                a = self.pairs.get(a, a) + 1
            if a >= end or self.tokens[a].line <= self.tokens[a - 1].last:
                continue
            before, after = self.word(a - 1), self.word(a)
            needs_operand = before in TYPESCRIPT_TYPE_CONTINUING and self.word(a - 2) != '.'
            constructor = before == 'abstract' and after == 'new' and self.word(a + 1) in {'(', '<'}
            if not (needs_operand or constructor or after in TYPESCRIPT_TYPE_INFIX):
                return a
        return end

    def typescript_interface_body(self, a, end):
        if self.word(a) == '<':
            if (close := self.typescript_angle_list(a, end)) is None:
                return None
            a = close + 1
        if self.word(a) == 'extends':
            a += 1
            while a < end and self.tokens[a].kind == 'word':
                a += 1
                while self.word(a) == '.' and a + 1 < end and self.tokens[a + 1].kind == 'word':
                    a += 2
                if self.word(a) == '<':
                    if (close := self.typescript_angle_list(a, end)) is None:
                        return None
                    a = close + 1
                if self.word(a) != ',':
                    break
                a += 1
        return a if a < end and self.word(a) == '{' else None

    def typescript_type_import_equals(self, a, end):
        if self.word(a + 1) != 'type' or a + 2 >= end:
            return None
        name = a + 2
        if self.tokens[name].kind != 'word' or self.word(name + 1) != '=':
            return None
        start = name + 2
        return 'type-only import', self.word(name), start, self.typescript_type_end(start, end)

    def typescript_type_declaration(self, a, end):
        """Recognize contextual type declarations at a statement boundary."""
        if self.word(a) == 'import':
            return self.typescript_type_import_equals(a, end)
        keyword = a + (self.word(a) == 'export')
        default = self.word(keyword) == 'default' and keyword > a
        if default or self.word(keyword) == 'declare':
            keyword += 1
        name = keyword + 1
        word = self.word(keyword)
        if name >= end or word not in {'type', 'interface'}:
            return None
        if word == 'type' and (default or self.tokens[name].line != self.tokens[keyword].last):
            return None
        named = self.tokens[name].kind == 'word'
        if not named and (word != 'interface' or not default or self.word(name) != '{'):
            return None
        if word == 'interface':
            body = self.typescript_interface_body(name + named, end)
            if body is None:
                return None
            return 'interface', self.word(name) if named else 'default', body, self.pairs.get(body, end - 1) + 1
        after = name + 1
        if self.word(after) == '<':
            if (close := self.typescript_angle_list(after, end)) is None:
                return None
            if self.word(close) == '>=':
                return 'type alias', self.word(name), close + 1, self.typescript_type_end(close + 1, end)
            after = close + 1
        if self.word(after) != '=':
            return None
        start = after + 1
        return 'type alias', self.word(name), start, self.typescript_type_end(start, end)

    def callable(self, a, b, scope):
        if self.java and (found := self.java_callable(a, b + 1, scope)):
            return found[0]
        if self.python and self.word(a) not in {'def', 'class'} and not (
                self.word(a) == 'async' and self.word(a + 1) == 'def'):
            return None
        for i in self.top(a, b):
            word = self.word(i)
            if word in CLASS_WORDS and self.tokens[i + 1:i + 2]:
                name = self.word(i + 1)
                if self.tokens[i + 1].kind == 'word':
                    return 'type', name, None
            if self.java:
                continue
            if word != '(' or i not in self.pairs or i == a or self.tokens[i - 1].kind != 'word':
                continue
            prefix = [self.word(j) for j in self.top(a, i - 1)]
            if any(item in ASSIGNMENTS or item in ('.', '?.', 'new', 'return', 'await', '@') for item in prefix):
                break
            name = self.word(i - 1)
            if name in CALL_EXCLUSIONS:
                break
            # Explicit keywords, typed method declarations, and typed/class members.
            if (any(word in {'fun', 'fn', 'def', 'function', 'func'} for word in prefix) or
                    (prefix and prefix[-1] not in {'->', '=>'} and self.tokens[i - 2].kind == 'word') or
                    (not prefix and scope and scope[-1][0] == 'type')):
                return 'callable', name, i
        return None

    def declared(self, a, head, block, end, scope, premises, depth):
        kind, name, params = head
        sub = (*scope, (kind, name, self.tokens[a].line))
        signature = self.raw(params + 1, self.pairs[params]) if params is not None else ''
        self.event(kind, a, a + 1 if block == a else block, sub, premises, name, parameters=signature)
        if params is not None:
            self.parameters(params, sub, premises)
        if self.word(block) == ';':
            return block + 1
        if self.word(block) == '=':
            self.statement(block + 1, end, sub, premises, depth, implied_return=True)
            return end
        return self.body(block, end, sub, (), depth)[0]

    def parameters(self, params, scope, premises):
        if self.java:
            for start, name, stop, receiver in self.java_parameters(params):
                if not receiver:
                    self.event('parameter', start, stop, scope, premises, self.word(name),
                               annotation=self.raw(start, name), default='', literals=[])
            return
        end = self.pairs[params]
        start = params + 1
        for split in [*(i for i in self.top(start, end) if self.word(i) == ','), end]:
            items = list(self.top(start, split))
            default = next((i for i in items if self.word(i) == '='), split)
            colon = next((i for i in items if self.word(i) == ':'), default)
            choices = [i for i in items if i < min(default, colon) and self.tokens[i].kind == 'word'
                       and self.word(i) not in DECLARATIONS]
            if choices:
                name = self.word(choices[-1])
                self.event('parameter', start, split, scope, premises, name,
                           annotation=self.raw(colon + 1, default),
                           default=self.raw(default + 1, split), literals=self.expression(default + 1, split))
            start = split + 1

    def body_block(self, a, end):
        if self.word(a) == '{':
            return a + 1, min(end, self.pairs.get(a, end))
        if not self.python and self.word(a) == 'if':
            # The nested if consumes its own else before the enclosing arm resumes.
            return a, end
        b = self.boundary(a, end)
        return a, next((i for i in self.top(a, b) if self.word(i) == 'else'), b)

    def body(self, a, end, scope, premises, depth):
        start, stop = self.body_block(a, end)
        if self.word(a) != '{':
            parent, self.block = self.block, (start, stop)
            try:
                if not self.python and self.word(start) == 'if':
                    return self.branch(start, stop, scope, premises, depth + 1)
                return stop, self.statement(start, stop, scope, premises, depth)
            finally:
                self.block = parent
        return min(end, stop + 1), self.walk(start, stop, scope, premises, depth + 1)

    def branch(self, a, end, scope, premises, depth):
        if depth >= MAX_NESTING:
            self.limits.add('SOURCE_NESTING_LIMIT')
            return end, None
        keyword = self.word(a)
        title, header = self.condition(a, end)
        if not title:
            if keyword != 'when' or self.word(header) != '{':
                return a + 1, None
            title = 'when'
        true = (title, True, self.tokens[a].line)
        false = (title, False, self.tokens[a].line)
        if (self.outcomes or self.python) and keyword in {'for', 'while'}:
            true = (f'control reaches an iteration of `{title}`', None, self.tokens[a].line)
        line = self.tokens[a].line
        first = len(self.events)
        if keyword == 'when' and self.word(header) == '{' and header in self.pairs:
            after = self.pairs[header] + 1
            cases = self.cases(header, after - 1, title, scope, premises, depth)
            self.event('selection', a, header, scope, premises, title, keyword=keyword, cases=cases)
            return after, None
        after, selected = self.body(header, end, scope, (*premises, true), depth)
        chosen = tuple(self.events[first:])
        if self.word(after) == ';' and self.word(after + 1) in {'else', 'elif'}:
            after += 1
        skipped, alternative, alternate_line = None, (), None
        other_block = None
        if self.word(after) in {'else', 'elif'}:
            alternate_line = self.tokens[after].line
            first = len(self.events)
            if self.word(after) == 'elif' or self.word(after + 1) == 'if':
                after, skipped = self.branch(after if self.word(after) == 'elif' else after + 1, end,
                                             scope, (*premises, false), depth + 1)
            else:
                start = after + (2 if self.word(after + 1) == ':' else 1)
                other_block = self.body_block(start, end)
                after, skipped = self.body(start, end, scope, (*premises, false), depth)
            alternative = tuple(self.events[first:])
        continuation = after + (self.word(after) == ';')
        exits = definite_exit(selected), definite_exit(skipped)
        self.event('branch', a, header, scope, premises, title, keyword=keyword,
                   arms=(chosen, alternative), alternateLine=alternate_line,
                   guards=(true, false),
                   armBlocks=(self.body_block(header, end), other_block), nextStart=continuation,
                   continuation=(self.sites(continuation, self.boundary(continuation, end), scope, premises)
                                 if continuation < end and self.word(continuation) not in {'}', 'else', 'elif'} else None),
                   exits=exits, literals=self.expression(a + 1, header))
        if keyword not in CONDITIONALS:
            selected_exit, skipped_exit = exits
            return after, selected_exit if skipped_exit and (selected_exit == skipped_exit or self.outcomes) else None
        types = exit_types(selected) | exit_types(skipped)
        continuing = [(guard, arm) for guard, arm in ((true, selected), (false, skipped)) if not definite_exit(arm)]
        if not continuing:
            return after, merge_exits(types)
        if not types:
            return after, None
        # A guard is mandatory only when this is the sole arm with a lexical continuation.
        if len(continuing) == 1:
            guard, arm = continuing[0]
            guards = (guard, *arm.guards) if isinstance(arm, Fallthrough) else (guard,)
        else:
            guards = ()
        return after, Fallthrough(guards, types)

    def cases(self, a, b, controller, scope, premises, depth):
        result = []
        start = a + 1
        while start < b:
            bound = self.boundary(start, b)
            arrow = next((i for i in self.top(start, bound) if self.word(i) == '->'), None)
            if arrow is None:
                start = max(start + 1, bound)
                continue
            label = self.raw(start, arrow)
            line = self.tokens[start].line
            criterion = f'{controller} selects {label}'
            first = len(self.events)
            after, _ = self.body(arrow + 1, b, scope, (*premises, (criterion, None, line)), depth)
            if arrow + 1 < after and self.word(arrow + 1) != '{' and not any(
                    row.site.scope == scope for row in self.events[first:]):
                self.event('case-value', arrow + 1, after, scope, (*premises, (criterion, None, line)), label)
            result.append((label, line, tuple(row for row in self.events[first:] if row.site.scope == scope)))
            start = max(start + 1, after)
        return result

    def try_block(self, a, end, scope, premises, depth):
        header = self.boundary(a, end)
        try_body = self.body_block(header, end)
        first = len(self.events)
        statements = self.protected_statements[try_body] = []
        after, abrupt = self.body(header, end, scope, premises, depth)
        del self.protected_statements[try_body]
        attempted = tuple(e for e in self.events[first:] if e.site.scope == scope)
        handlers, handler_blocks = [], []
        while after < end and self.word(after) in {'catch', 'except', 'finally', 'else'}:
            kind = self.word(after)
            header = self.boundary(after, end)
            label = self.raw(after + 1, header).strip(': ')
            line = self.tokens[after].line
            if kind == 'finally':
                condition = 'control enters the finally block'
            elif kind == 'else':
                condition = 'the try body reaches its normal continuation'
            else:
                condition = f'a matching exception reaches {kind}' + (f' {label}' if label else '')
            first = len(self.events)
            start = after
            handler_blocks.append(self.body_block(header, end))
            after, exit_kind = self.body(header, end, scope, (*premises, (condition, None, line)), depth)
            handlers.append((kind, condition, line, tuple(e for e in self.events[first:] if e.site.scope == scope),
                             definite_exit(exit_kind)))
            if after <= start:
                break
        if not handlers:
            self.limits.add('PARTIAL_EXCEPTION_STRUCTURE')
        evaluation, complete = self.protected_evaluation(try_body, statements)
        self.event('try', a, a + 1, scope, premises, 'try', attempted=attempted,
                   evaluation=evaluation, evaluationComplete=complete,
                   handlers=handlers, normalExit=definite_exit(abrupt), tryBody=try_body,
                   handlerBlocks=handler_blocks, nextStart=after,
                   continuation=self.tokens[after].line if after < end and self.word(after) != '}' else None)
        return after

    def python_with(self, a, end, scope, premises, depth):
        b = self.boundary(a, end)
        colon = next((i for i in self.top(a, b) if self.word(i) == ':'), None)
        if colon is None:
            return max(a + 1, b)
        header = self.raw(a, colon)
        line = self.tokens[a].line
        self.context_entries.add(line)
        self.calls(a, colon, scope, premises, depth, embedded=True)
        if self.outcomes:
            self.event('opaque', a, colon, scope, premises, self.word(a))
        start = colon + 1
        if start >= end:
            return end
        inside = (*premises, (f'control enters the `{header}` suite', None, line))
        if self.tokens[start].kind == 'indent':
            return self.body(start, end, scope, inside, depth)[0]
        if self.tokens[start].line > self.tokens[colon].last:
            return start
        stop = next((i for i in self.top(start, end) if i > start
                     and self.tokens[i].line > self.tokens[i - 1].last), end)
        self.walk(start, stop, scope, inside, depth + 1)
        return stop

    def python_lambdas(self, a, b):
        """Find deferred expression ranges while leaving lambda defaults in the enclosing scope."""
        pending = [(a, b)]
        while pending:
            start, end = pending.pop()
            level = list(self.top(start, end))
            for index, token in enumerate(level):
                if token in self.pairs:
                    pending.append((token + 1, min(self.pairs[token], end)))
                if self.word(token) != 'lambda':
                    continue
                colon = next((i for i in level[index + 1:] if self.word(i) == ':'), None)
                if colon is not None:
                    stop = next((i for i in level[index + 1:] if i > colon and self.word(i) == ','), end)
                    site = self.sites(token, token + 1, (), ())
                    yield colon + 1, stop, site.lines[0], site.column + 1

    def calls(self, a, b, scope, premises, depth, *, operand_start=None, embedded=False):
        lambdas = tuple(self.python_lambdas(a, b)) if self.python and any(
            self.word(i) == 'lambda' for i in range(a, b)) else ()
        callback_bodies = {}
        if self.outcomes:
            for brace in range(a, b):
                if self.callback_body(brace, b):
                    callback_bodies[brace] = self.pairs[brace]
        callback_end = None
        for i in range(a + 1, b):
            if i in callback_bodies and callback_end is None:
                callback_end = callback_bodies[i]
            if callback_end is not None:
                if i < callback_end:
                    continue
                callback_end = None
            at = self.tokens[i - 1]
            if (self.word(i) != '(' or i not in self.pairs or self.pairs[i] >= b
                    or at.kind != 'word' or at.text in CALL_EXCLUSIONS or self.word(i - 2) == '@'):
                continue
            if self.python and self.word(i - 2) in {'class', 'def'}:
                continue
            start = i - 1
            while start >= a + 2 and self.word(start - 1) in {'.', '?.', '::'} and self.tokens[start - 2].kind == 'word':
                start -= 2
            receiver = self.raw(start, i - 2) if start < i - 1 else ''
            end = self.pairs[i] + 1
            call_scope, call_premises = scope, premises
            deferred = [(line, column) for first, last, line, column in lambdas if first <= start < end <= last]
            if deferred:
                call_scope = (*scope, *(('callback', f'lambda at column {column}', line) for line, column in deferred))
                call_premises = (*premises, *(('the lambda is invoked', None, line) for line, _ in deferred))
            self.event('call', start, end, call_scope, call_premises, at.text, receiver=receiver,
                       args=self.raw(i + 1, end - 1), literals=self.expression(i + 1, end - 1),
                       awaited=self.word(start - 1) == 'await', safe=self.word(i - 2) == '?.' or (
                           self.outcomes and '?.' in (self.word(part) for part in range(start, i - 1))),
                       constructor=self.word(start - 1) == 'new',
                       wholeStatement=(not embedded and end == b and
                                       (a == start or a + 1 == start and self.word(a) == 'await')),
                       wholeOperand=(operand_start is not None and end == b and
                                     (start == operand_start or start == operand_start + 1
                                      and self.word(operand_start) == 'await')),
                       statementStart=a, opener=i,
                       awaitedLine=self.tokens[start - 1].line if self.word(start - 1) == 'await' else None)
        callback_end = a
        for brace in range(a, b):
            if brace < callback_end:
                continue
            if self.callback_body(brace, b):
                self.callback(brace, self.pairs[brace] + 1, scope, premises, depth)
                if not self.outcomes:
                    break
                callback_end = self.pairs[brace] + 1

    def callback_body(self, brace, end):
        return (not self.python and self.word(brace) == '{' and brace in self.pairs and self.pairs[brace] < end
                and (self.word(brace - 1) in {'->', '=>', ')'}
                     or any(self.word(i) in {'->', '=>'} for i in self.top(brace + 1, self.pairs[brace]))))

    def callback(self, a, end, scope, premises, depth):
        b = min(end, self.pairs.get(a, end))
        line = self.tokens[a].line
        arrow = next((i for i in self.top(a + 1, b) if self.word(i) in {'->', '=>'}), a)
        sub = (*scope, ('callback', 'callback', line))
        self.walk(arrow + 1, b, sub, (*premises, ('the callback is invoked', None, line)), depth + 1)

    def expression_evaluation(self, a, b, calls, depth=0):
        """Return the invocation phases of a supported eager expression, in evaluation order."""
        if a == b:
            return []
        if depth >= MAX_NESTING:
            return None
        awaited = self.await_syntax and self.word(a) == 'await'
        if awaited and self.word(a + 1) == '(':
            return None
        start = a + awaited
        at = start + (self.word(start) == 'new' and self.word(start + 1) != '(')
        if at >= b:
            return None
        if self.word(at) == '(' and (close := self.pairs.get(at, b)) < b:
            phases = self.expression_evaluation(at + 1, close, calls, depth + 1)
            if phases is None:
                return None
            at = close + 1
        elif self.tokens[at].kind in ('word', 'number', 'string') and self.word(at) != 'lambda':
            phases = []
            at += 1
        else:
            return None
        while at < b:
            word = self.word(at)
            if word == '.' and at + 1 < b and self.tokens[at + 1].kind == 'word':
                at += 2
                continue
            close = self.pairs.get(at, b)
            invocation = calls.get(at)
            if close >= b or word != '[' and invocation is None:
                return None
            argument = at + 1
            for stop in (*(i for i in self.top(argument, close) if self.word(i) == ','), close):
                operands = self.expression_evaluation(argument, stop, calls, depth + 1)
                if operands is None:
                    return None
                phases.extend(operands)
                argument = stop + 1
            if invocation is not None:
                # The original call event may cover only a member suffix.
                site = self.sites(start, close + 1, invocation.site.scope, invocation.site.premises)
                details = {**invocation.details, 'awaited': awaited and close + 1 == b,
                           'awaitedLine': self.tokens[a].line if awaited and close + 1 == b else None}
                phases.append(Event('call', site, invocation.name, details))
            at = close + 1
        return phases

    def statement_evaluation(self, a, b, rows):
        calls = {row.details['opener']: row for row in rows if row.kind == 'call'}
        if not self.ordered_operands and len(calls) > 1:
            return None
        commit = next((row for row in rows if row.kind in ('assignment', 'exit')), None)
        if commit and commit.kind == 'assignment':
            pivot = commit.details['operatorIndex']
            if commit.details['operator'] == '??=':
                return None
            before = self.expression_evaluation(a, pivot, calls) if any(i < pivot for i in calls) else []
            value = pivot + 1
        else:
            before = []
            value = commit.details['valueStart'] if commit else a
        after = self.expression_evaluation(value, b, calls)
        if before is None or after is None or len(before) + len(after) != len(calls):
            return None
        if self.python and commit and commit.kind == 'assignment' and commit.details['operator'] == '=':
            # A simple Python assignment evaluates its RHS before the target address.
            before, after = after, before
        return (*before, *after, *((commit,) if commit else ()))

    def protected_evaluation(self, block, statements):
        """Link phases through consecutive supported statements in this protected block."""
        segments, pending = [], []
        end = block[0]
        complete = True
        for start, stop, phases in statements:
            if phases is None or any(self.word(i) != ';' for i in range(end, start)):
                complete = False
                if pending:
                    segments.append(tuple(pending))
                    pending.clear()
            end = stop
            if phases is not None:
                pending.extend(phases)
                if phases and phases[-1].kind == 'exit':
                    complete = False
                    break
        if pending:
            segments.append(tuple(pending))
        return tuple(segments), complete and all(self.word(i) == ';' for i in range(end, block[1]))

    def statement(self, a, b, scope, premises, depth, implied_return=False):
        protected = self.protected_statements.get(self.block)
        if protected is None:
            return self.statement_events(a, b, scope, premises, depth, implied_return)
        first = len(self.events)
        result = self.statement_events(a, b, scope, premises, depth, implied_return)
        rows = [row for row in self.events[first:] if row.site.scope == scope]
        protected.append((a, b, self.statement_evaluation(a, b, rows)))
        return result

    def statement_events(self, a, b, scope, premises, depth, implied_return=False):
        if a >= b or depth >= MAX_NESTING:
            return None
        word = self.word(a)
        if word in EXIT_WORDS or implied_return:
            kind = 'return' if implied_return else word
            value_start = a + (not implied_return)
            label = None
            if word == 'return' and self.word(a + 1) == '@':
                label, value_start = self.word(a + 2), a + 3
            self.event('exit', a, b, scope, premises, kind, expression=self.raw(value_start, b),
                       literals=self.expression(value_start, b), label=label, implicit=implied_return,
                       valueStart=value_start,
                       choices=self.value_choices(value_start, b) if self.python and kind == 'return' else ())
            self.calls(value_start, b, scope, premises, depth, embedded=True)
            return None if kind == 'yield' else kind
        assignment = next((i for i in self.top(a, b) if self.word(i) in ASSIGNMENTS), None)
        if assignment is not None and assignment > a:
            self.assignment(a, b, assignment, scope, premises)
        elif self.python and word in {'global', 'nonlocal'}:
            for i in range(a + 1, b):
                if self.tokens[i].kind == 'word':
                    self.event('nonlocal', a, b, scope, premises, self.word(i), binding=word)
        elif word in {'val', 'var', 'let'} and a + 1 < b and self.tokens[a + 1].kind == 'word':
            self.event('binding', a, b, scope, premises, self.word(a + 1), python=False)
        before_calls = len(self.events)
        self.calls(a, b, scope, premises, depth, operand_start=assignment + 1 if assignment is not None else None)
        if self.outcomes and assignment is None and not any(
                row.kind == 'call' and row.site.scope == scope and row.details['wholeStatement']
                for row in self.events[before_calls:]):
            self.event('opaque', a, b, scope, premises, word)
        return None

    def assignment(self, a, b, i, scope, premises):
        prefix = list(self.top(a, i))
        colon = next((j for j in prefix if self.word(j) == ':'), i)
        words = [j for j in prefix if j < colon and self.tokens[j].kind == 'word']
        if not words:
            return
        declared = any(self.word(j) in DECLARATIONS for j in prefix)
        direct = not any(self.word(j) in {'.', '?.', '['} for j in prefix)
        if direct:
            name = self.word(words[-1])
            target = name
            declared |= len(words) > 1
        else:
            start = prefix[-1]
            if self.word(start) == '[' and len(prefix) > 1:
                start = prefix[-2]
            while start >= a + 2 and self.word(start - 1) in {'.', '?.', '::'}:
                start -= 2
            target = self.raw(start, min(colon, i))
            name = self.word(start) if '[' in target else self.word(words[-1])
        if not target:
            return
        choices = self.value_choices(i + 1, b)
        following = b + (self.word(b) == ';')
        returned = None
        if (self.python and direct and self.word(i) == '=' and choices and self.block
                and following + 1 < self.block[1] and self.word(following) == 'return'
                and self.word(following + 1) == name and self.boundary(following, self.block[1]) == following + 2):
            anchor = self.sites(following, following + 2, scope, premises)
            returned = anchor.lines[0], anchor.column
        self.event('assignment', a, b, scope, premises, name, target=target, declared=declared,
                   direct=direct, operator=self.word(i), value=self.raw(i + 1, b), python=self.python,
                   choices=choices, returned=returned, literals=self.expression(i + 1, b), operatorIndex=i)

    def value_choices(self, a, b):
        if a >= b:
            return ()
        if self.pairs.get(a) == b - 1 and self.word(a) == '(':
            a, b = a + 1, b - 1
        top = list(self.top(a, b))
        forward = {self.word(i): i for i in reversed(top)}
        if self.python and 'lambda' in forward:
            return ()
        if self.word(a) == 'if' and 'else' in forward and self.word(a + 1) == '(' and a + 1 in self.pairs:
            end = self.pairs[a + 1]
            alt = forward['else']
            return self.raw(a + 2, end), self.raw(end + 1, alt), self.raw(alt + 1, b)
        if self.python and 'if' in forward and 'else' in forward and forward['if'] < forward['else']:
            test, alt = forward['if'], forward['else']
            return self.raw(test + 1, alt), self.raw(a, test), self.raw(alt + 1, b)
        if '?' in forward and ':' in forward and forward['?'] < forward[':']:
            test, alt = forward['?'], forward[':']
            return self.raw(a, test), self.raw(test + 1, alt), self.raw(alt + 1, b)
        for operator in ('?:', '??', 'or', '||'):
            if operator in forward:
                pivot = forward[operator]
                left, right = self.raw(a, pivot), self.raw(pivot + 1, b)
                criterion = 'is non-nullish' if operator == '??' else ('is non-null' if operator == '?:' else 'is truthy')
                if operator == '||':
                    # Boolean OR and value-selecting OR vary by language.
                    continue
                return f'{left} {criterion}', left, right
        return ()

    def walk(self, a, end, scope=(), premises=(), depth=0):
        parent, self.block = self.block, (a, end)
        try:
            return self.walk_block(a, end, scope, premises, depth)
        finally:
            self.block = parent

    def walk_block(self, a, end, scope, premises, depth):
        if depth >= MAX_NESTING:
            self.limits.add('SOURCE_NESTING_LIMIT')
            return None
        abrupt = None
        first_guard = len(premises)
        partial_exits = set()
        while a < end:
            word = self.word(a)
            if word in {';', '}', ':'}:
                a += 1
                continue
            if self.typescript and (declaration := self.typescript_type_declaration(a, end)):
                flavor, name, definition, stop = declaration
                self.event('type-only', a, stop, scope, premises, name, declaration=flavor,
                           definition=self.raw(definition, stop) if flavor != 'interface' else '')
                if (protected := self.protected_statements.get(self.block)) is not None:
                    protected.append((a, stop, ()))
                a = stop
                continue
            asynchronous = self.python and word == 'async'
            if self.python and (word == 'with' or asynchronous and self.word(a + 1) == 'with'):
                a = max(a + 1, self.python_with(a, end, scope, premises, depth))
                continue
            if word in BRANCHES or word == 'elif' or asynchronous and self.word(a + 1) == 'for':
                after, result = self.branch(a + asynchronous, end, scope, premises, depth)
                if not abrupt:
                    if isinstance(result, Fallthrough):
                        partial_exits.update(result.exits)
                        premises = (*premises, *result.guards)
                    elif definite_exit(result):
                        abrupt = merge_exits(partial_exits | {result})
                        if self.stop_after_exit:
                            return abrupt
                a = max(a + 1, after)
                continue
            if word == 'try':
                a = max(a + 1, self.try_block(a, end, scope, premises, depth))
                continue
            if self.java and (found := self.java_callable(a, end, scope)):
                a = self.declared(a, found[0], found[1], end, scope, premises, depth)
                continue
            b = self.boundary(a, end)
            head = self.callable(a, b, scope) if word not in EXIT_WORDS else None
            marker = next((i for i in self.top(a, b) if self.word(i) == '='), b)
            if head and (self.word(b) == '{' or (head[0] == 'callable' and marker < b)):
                a = self.declared(a, head, marker, b if marker < b else end, scope, premises, depth)
            elif word == '{':
                a = self.body(a, end, scope, premises, depth)[0]
            elif self.word(b) == '{':
                self.statement(a, b, scope, premises, depth)
                if not self.python:
                    self.callback(b, end, scope, premises, depth)
                a = min(end, self.pairs.get(b, end) + 1)
            else:
                result = self.statement(a, b, scope, premises, depth)
                if result and not abrupt:
                    abrupt = merge_exits(partial_exits | {result})
                    if self.stop_after_exit:
                        return abrupt
                a = max(a + 1, b)
        return abrupt or (Fallthrough(premises[first_guard:], frozenset(partial_exits)) if partial_exits else None)


def parse(path, text, first, *, outcomes=False):
    if language(path) not in SUPPORTED:
        return [], {'SOURCE_LANGUAGE_UNAVAILABLE'}
    source = Source(path, text, first, outcomes=outcomes)
    source.walk(0, len(source.tokens))
    return source.events, source.limits
