"""Bounded source-shape projection of outbound HTTP dispatches."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
import re
import runpy
from urllib.parse import quote, urlsplit, urlunsplit

SYNTAX = runpy.run_path(str(Path(__file__).with_name('clew_profile_syntax.py')))
IDENT = r'[A-Za-z_$][\w$]*'
MEMBER = re.compile(rf'{IDENT}(?:\.{IDENT})*\Z')
HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,80}\Z")
METHODS = frozenset('GET HEAD POST PUT PATCH DELETE OPTIONS TRACE CONNECT'.split())
BUILDER_METHODS = {
    'url', 'uri', 'method', 'header', 'setHeader', 'addHeader', 'headers', 'removeHeader',
    'tag', 'timeout', 'version', 'expectContinue', 'cacheControl',
}
JVM = {'.java', '.kt', '.kts'}
KOTLIN = {'.kt', '.kts'}
KOTLIN_CONTROL_WORDS = SYNTAX['CALL_EXCLUSIONS'] | {
    'catch', 'constructor', 'do', 'else', 'finally', 'fun', 'get', 'init', 'set', 'try',
}
KOTLIN_VALUE_BLOCKS = {'if', 'try', 'when'}
KOTLIN_VALUE_CONTINUATIONS = {'else', 'catch', 'finally'}
KOTLIN_FILTERS = {'takeIf', 'takeUnless'}
KOTLIN_BUILDER_SCOPES = {'also', 'apply'}
CLIENT_TYPES = {'OkHttpClient', 'HttpClient'}
STATIC_TYPES = {'Request': 'okhttp3.Request', 'HttpRequest': 'java.net.http.HttpRequest'}
SECRET = re.compile(r'(?i)secret|token|password|credential|api[-_. ]?key|signature|authorization|cookie')
PRIVATE_QUERY = re.compile(r'(?i)auth|passphrase|passcode|session|bearer|(?:^|[-_.])(?:key|sig|code|pin)(?:$|[-_.])')
QUERY_NAME = re.compile(r'[A-Za-z][\w.-]{0,63}\Z', re.ASCII)
QUERY_VALUE = re.compile(r'true|false|[0-9]{1,6}\Z', re.ASCII)
QUERY_CHOICES = {
    'direction': {'asc', 'desc', 'forward', 'backward'},
    'format': {'json', 'xml', 'csv', 'text', 'html'},
    'order': {'asc', 'desc'},
}
URL_REFERENCE_START = '\ue000'
URL_REFERENCE_END = '\ue001'
URL_REFERENCE = re.compile(URL_REFERENCE_START + r'([0-9]+)' + URL_REFERENCE_END)
OPAQUE = re.compile(r'[A-Za-z0-9_~%=+-]{28,}\Z')
MAX_CALL_DEPTH = 6
MAX_VALUE_DEPTH = 12
MAX_REQUESTS = 12
MAX_CALL_VISITS = 96


@dataclass(frozen=True, order=True)
class Site:
    file: str
    line: int
    end: int


@dataclass(frozen=True)
class Condition:
    expression: str
    holds: bool | None
    site: Site
    kind: str = 'predicate'


@dataclass(frozen=True)
class Value:
    kind: str = 'unknown'
    detail: str = ''
    sites: tuple = ()
    origins: tuple = ()
    query: tuple = ()


@dataclass(frozen=True)
class QueryParameter:
    name: str
    value: Value


@dataclass(frozen=True)
class Header:
    name: str
    value: Value
    sites: tuple
    conditions: tuple = ()


@dataclass(frozen=True)
class Request:
    method: Value
    destination: Value
    headers: tuple
    headers_partial: bool
    conditions: tuple
    dispatch: Site
    callers: tuple
    family: str
    setup: tuple
    possible_headers: tuple = ()


@dataclass(frozen=True)
class Context:
    source: object
    scope: tuple
    inputs: dict = field(default_factory=dict)
    conditions: tuple = ()
    callers: tuple = ()


@dataclass(frozen=True)
class Expr:
    context: Context
    start: int
    stop: int
    event: object

    @property
    def source(self):
        return self.context.source

    @property
    def site(self):
        return self.source.location(self.start, self.stop)

    def cut(self, start, stop):
        return replace(self, start=start, stop=stop)

    def raw(self):
        if self.stop <= self.start:
            return ''
        return self.source.text[self.source.tokens[self.start].start:self.source.tokens[self.stop - 1].end]


@dataclass(frozen=True)
class Step:
    name: str
    args: tuple | None
    site: Site
    start: int
    callback: int | None = None


@dataclass
class Builder:
    family: str
    identity: tuple
    method: Value
    destination: Value = Value()
    headers: list = field(default_factory=list)
    headers_partial: bool = False
    built: bool = False
    applied: set = field(default_factory=set)
    setup: tuple = ()
    possible_headers: list = field(default_factory=list)


class Source(SYNTAX['Source']):
    def __init__(self, path, text, first, *, inventory=False):
        super().__init__(path, text, first, outcomes=True)
        if inventory:
            self.stop_after_exit = False
        self.path = path
        self.language = SYNTAX['language'](path)
        self.imports = {qualified.split('.')[-1]: qualified for qualified in re.findall(
            r'^\s*import\s+([\w.]+)\s*;?[^\S\n]*$', text, re.M)}
        self.wildcard_imports = set(re.findall(r'^\s*import\s+([\w.]+)\.\*\s*;?[^\S\n]*$', text, re.M))
        self.type_names = set()
        self.reverse = {finish: start for start, finish in self.pairs.items()}
        self.walk(0, len(self.tokens))
        self.by_scope = defaultdict(list)
        self.bindings = defaultdict(list)
        self.calls_by_callable = defaultdict(list)
        self.callbacks = {}
        self.loops = defaultdict(list)
        self.writes = defaultdict(list)
        self.callables = []
        for event in sorted(self.events, key=lambda row: row.details['start']):
            self.by_scope[event.site.scope].append(event)
            if event.kind in ('assignment', 'parameter', 'binding', 'field', 'constructor-property', 'loop-binding'):
                self.bindings[event.site.scope, event.name].append(event)
            if event.kind == 'write' or (event.kind == 'assignment' and event.details['direct']
                                         and not event.details['declared']):
                self.writes[event.name].append(event)
            if event.kind == 'call':
                self.calls_by_callable[current_callable(event.site.scope)].append(event)
            elif event.kind == 'http-callback':
                self.callbacks[event.details['callback_scope']] = event
            elif event.kind == 'branch' and event.details['keyword'] in {'for', 'while'}:
                self.loops[current_callable(event.site.scope)].append(event.details['armBlocks'][0])
            elif event.kind == 'http-loop':
                self.loops[current_callable(event.site.scope)].append(event.details['loop_body'])
            elif event.kind == 'callable':
                self.callables.append(event)
            elif event.kind == 'type':
                self.type_names.add(event.name)
        for calls in self.calls_by_callable.values():
            calls.sort(key=lambda row: (row.details['stop'], -row.details['start']))

    def event(self, kind, a, b, scope, premises, name, **details):
        super().event(kind, a, b, scope, premises, name, stop=b, **details)

    def boundary(self, a, end):
        in_kotlin = self.language in KOTLIN
        control_value = in_kotlin and self.word(a) == 'return' and self.word(a + 1) in KOTLIN_VALUE_BLOCKS
        for i in self.top(a, end):
            word = self.word(i)
            if in_kotlin and word == '=' and self.word(i + 1) in KOTLIN_VALUE_BLOCKS:
                control_value = True
            if word == '{' and i in self.pairs:
                filtered_value = in_kotlin and self.word(i - 1) in KOTLIN_FILTERS
                builder_scope = in_kotlin and self.word(i - 1) in KOTLIN_BUILDER_SCOPES
                if control_value or filtered_value or builder_scope:
                    continue
            if word in {';', '{', '}'}:
                return i
            previous = self.word(i - 1)
            continues_value = control_value and (word in KOTLIN_VALUE_CONTINUATIONS
                                                  or previous in KOTLIN_VALUE_CONTINUATIONS)
            # A bare Kotlin question mark ends a nullable type unless it belongs to the as? operator.
            nullable_type = in_kotlin and previous == '?' and self.word(i - 2) != 'as'
            continues_previous = previous in SYNTAX['CONTINUING'] and not nullable_type
            if (i > a and self.tokens[i].line > self.tokens[i - 1].last and not continues_value
                    and word not in SYNTAX['CONTINUING'] and not continues_previous):
                return i
        return end

    def callback_label(self, brace):
        if self.language not in KOTLIN:
            if self.word(brace - 1) != '->' or self.language != '.java':
                return ''
            # A Java lambda is reachable from its enclosing invocation, if retained.
            parent = next((i for i in range(brace - 1, 0, -1) if self.word(i) == '('
                           and self.pairs.get(i, 0) > brace and self.tokens[i - 1].kind == 'word'), None)
            if parent is None or self.word(parent - 1) in KOTLIN_CONTROL_WORDS:
                return ''
            return self.invocation_label(parent - 1)
        previous = brace - 1
        if self.word(previous) == ')' and previous in self.reverse:
            previous = self.reverse[previous] - 1
        elif self.word(previous) == '(':
            previous -= 1
        return self.invocation_label(previous)

    def invocation_label(self, previous):
        if (previous < 0 or self.tokens[previous].kind != 'word'
                or self.word(previous) in KOTLIN_CONTROL_WORDS):
            return ''
        first = previous
        while first >= 2 and self.word(first - 1) in ('.', '?.') and self.tokens[first - 2].kind == 'word':
            first -= 2
        if self.word(first - 1) in {'@', '::', 'fun', 'class', 'object', 'interface', 'constructor'}:
            return ''
        return '.'.join(self.word(i) for i in range(first, previous + 1) if self.tokens[i].kind == 'word')

    def callback_body(self, brace, end):
        return super().callback_body(brace, end) or bool(
            self.word(brace) == '{' and brace in self.pairs and self.pairs[brace] < end and self.callback_label(brace))

    def callback(self, a, end, scope, premises, depth):
        b = min(end, self.pairs.get(a, end))
        sub = (*scope, ('callback', 'callback', self.tokens[a].start))
        arrow = next((i for i in self.top(a + 1, b) if self.word(i) in {'->', '=>'}), a)
        if label := self.callback_label(a):
            previous = a - 1
            if self.word(previous) == ')' and previous in self.reverse:
                previous = self.reverse[previous] - 1
            safe = self.language in KOTLIN and self.word(previous - 1) == '?.'
            parameter = 'it' if arrow == a else self.word(a + 1)
            self.event('http-callback', a, a + 1, scope, premises, label, callback_scope=sub, safe=safe,
                       callback_parameter=parameter)
        if self.language in KOTLIN:
            if arrow == a:
                self.event('binding', a, a + 1, sub, premises, 'it', callback_parameter=True)
            else:
                for start in (a + 1, *(i + 1 for i in self.top(a + 1, arrow) if self.word(i) == ',')):
                    if start < arrow and self.tokens[start].kind == 'word':
                        self.event('binding', start, start + 1, sub, premises, self.word(start), callback_parameter=True)
        self.walk(arrow + 1, b, sub, premises, depth + 1)

    def calls(self, a, b, scope, premises, depth, **options):
        if depth >= SYNTAX['MAX_NESTING']:
            return super().calls(a, b, scope, premises, depth, **options)
        first = len(self.events)
        super().calls(a, b, scope, premises, depth, **options)
        controls = tuple(self.embedded_controls(a, b)) if self.language in KOTLIN else ()
        lazy = tuple(self.lazy_operands(options.get('operand_start') or a, b))
        if not (controls or lazy):
            return
        original = self.events[first:]
        del self.events[first:]
        parsed = []
        for start, end in controls:
            if any(low <= start < high for low, high in parsed):
                continue
            guarded = (*premises, *(guard for low, high, guard in lazy if low <= start < high))
            if self.word(start) == 'try':
                stop = self.try_block(start, end, scope, guarded, depth + 1)
            else:
                stop, _ = self.branch(start, end, scope, guarded, depth + 1)
            if stop > start:
                parsed.append((start, stop))
        for event in original:
            start = event.details['start']
            if any(low <= start < high for low, high in parsed):
                continue
            guards = tuple(guard for low, high, guard in lazy if low <= start < high)
            self.events.append(replace(event, site=replace(event.site, premises=(*event.site.premises, *guards)))
                               if guards else event)
        if len(self.events) > SYNTAX['MAX_EVENTS']:
            self.limits.add('SOURCE_EVENT_LIMIT')

    def lazy_operands(self, a, b):
        stack = [(a, b)]
        while stack:
            start, end = stack.pop()
            top = tuple(self.top(start, end))
            separators = [i for i in top if self.word(i) in {',', ';'}]
            if separators:
                stack.extend(zip((start, *(i + 1 for i in separators)), (*separators, end)))
                continue
            operators = {self.word(i): i for i in top if self.word(i) in {'?', ':', '?:', '??', '||', '&&'}}
            test, alternate = operators.get('?'), operators.get(':')
            if (self.language == '.java' and test is not None
                    and alternate is not None and start < test < alternate < end):
                label, line = self.raw(start, test), self.tokens[test].line
                yield test + 1, alternate, (label, True, line)
                yield alternate + 1, end, (label, False, line)
                stack.extend(((start, test), (test + 1, alternate), (alternate + 1, end)))
                continue
            op = next((name for name in ('?:', '??', '||', '&&') if name in operators), None)
            if op and start < (index := operators[op]) < end - 1:
                label = self.raw(start, index)
                holds = op == '&&' if op in {'||', '&&'} else None
                if holds is None:
                    label += ' is null' if op == '?:' else ' is nullish'
                yield index + 1, end, (label, holds, self.tokens[index].line)
                stack.extend(((start, index), (index + 1, end)))
                continue
            for i in top:
                if self.word(i) in {'(', '['} and i in self.pairs and self.pairs[i] < end:
                    stack.append((i + 1, self.pairs[i]))

    def embedded_controls(self, a, b):
        stack = [(a, b)]
        while stack:
            start, end = stack.pop()
            for i in self.top(start, end):
                word = self.word(i)
                close = self.pairs.get(i)
                if word in {'(', '['} and close is not None and close < end:
                    stack.append((i + 1, close))
                if word in KOTLIN_VALUE_BLOCKS and self.word(i - 1) not in {'.', '?.', '@'}:
                    if self.word(i + 1) == '(' or self.word(i + 1) == '{':
                        finish = next((j for j in self.top(i + 1, end) if self.word(j) in {',', ';'}), end)
                        yield i, finish

    def declared(self, a, head, block, end, scope, premises, depth):
        kind, name, _ = head
        if kind == 'http-loop':
            body = self.body_block(block, end)
            self.event('http-loop', a, a + 1, scope, premises, 'do', loop_body=body)
            after, _ = self.body(block, end, scope, premises, depth)
            _, continuation = self.condition(after, end) if self.word(after) == 'while' else ('', after)
            return continuation
        if kind == 'type' and self.language in KOTLIN:
            name_pos = next((i + 1 for i in self.top(a, block)
                             if self.word(i) in SYNTAX['CLASS_WORDS']), block)
            params = next((i for i in self.top(name_pos + 1, block) if self.word(i) in {'(', ':'}), None)
            if params is not None and self.word(params) == '(' and params in self.pairs:
                sub = (*scope, ('type', name, self.tokens[a].line))
                self.parameters(params, sub, premises, primary=True)
        return super().declared(a, head, block, end, scope, premises, depth)

    def callable(self, a, b, scope):
        if self.language in JVM and self.word(a) == 'do' and self.word(b) == '{' and b in self.pairs:
            return 'http-loop', 'do', None
        return super().callable(a, b, scope)

    def branch(self, a, end, scope, premises, depth):
        opening = a + 1
        if self.language in JVM and self.word(a) == 'for' and self.word(opening) == '(' and opening in self.pairs:
            close = self.pairs[opening]
            separator = 'in' if self.language in KOTLIN else ':'
            split = next((i for i in self.top(opening + 1, close) if self.word(i) == separator), None)
            if split is not None:
                name = (opening + 1 if self.language in KOTLIN else split - 1)
                if self.tokens[name].kind == 'word':
                    self.event('loop-binding', name, name + 1, scope, premises, self.word(name),
                               lexical_block=self.body_block(close + 1, end))
        return super().branch(a, end, scope, premises, depth)

    def parameters(self, params, scope, premises, *, primary=False):
        first = len(self.events)
        super().parameters(params, scope, premises)
        for index in range(first, len(self.events)):
            event = self.events[index]
            start, stop = event.details['start'], event.details['stop']
            prefix = []
            for token in self.top(start, stop):
                if self.word(token) in {':', '='}:
                    break
                prefix.append(self.word(token))
            if primary and {'val', 'var'}.intersection(prefix):
                site = replace(event.site, scope=scope)
                property_name = event.name
                self.events.append(replace(event, kind='constructor-property', site=site, name=property_name))

    def statement(self, a, b, scope, premises, depth, implied_return=False):
        if a < b:
            for i in self.top(a, b):
                if self.word(i) not in {'++', '--'}:
                    continue
                if i > a and self.tokens[i - 1].kind == 'word' and self.word(i - 2) not in {'.', '?.'}:
                    self.event('write', i - 1, i + 1, scope, premises, self.word(i - 1))
                elif i + 1 < b and self.tokens[i + 1].kind == 'word' and self.word(i + 2) not in {'.', '?.'}:
                    self.event('write', i, i + 2, scope, premises, self.word(i + 1))
            if scope and scope[-1][0] == 'type' and self.language in JVM:
                words = [self.word(i) for i in self.top(a, b)]
                if all(word not in words for word in ('=', '(', 'class', 'fun')):
                    if self.language == '.java' and len(words) >= 2 and MEMBER.fullmatch(words[-1]):
                        type_name = words[-2]
                        if MEMBER.fullmatch(type_name) and type_name not in SYNTAX['DECLARATIONS']:
                            self.event('field', a, b, scope, premises, words[-1], annotation=type_name,
                                       final='final' in words and 'static' not in words)
                    elif ':' in words:
                        colon = words.index(':')
                        if colon >= 2 and words[colon - 2] in {'val', 'var'} and colon + 1 < len(words):
                            self.event('field', a, b, scope, premises, words[colon - 1], annotation=words[colon + 1])
            if self.language in KOTLIN:
                returned = a + 1 if self.word(a) == 'return' else a if implied_return else None
                if returned is not None and self.word(returned) in KOTLIN_VALUE_BLOCKS:
                    self.value_block(returned, b, scope, premises, depth)
                    return 'return'
                assignment = next((i for i in self.top(a, b)
                                   if self.word(i) == '=' and self.word(i + 1) in KOTLIN_VALUE_BLOCKS), None)
                if assignment is not None:
                    self.assignment(a, b, assignment, scope, premises)
                    return self.value_block(assignment + 1, b, scope, premises, depth)
        return super().statement(a, b, scope, premises, depth, implied_return)

    def value_block(self, first, end, scope, premises, depth):
        if self.word(first) == 'try':
            self.try_block(first, end, scope, premises, depth + 1)
            return None
        _, exit_kind = self.branch(first, end, scope, premises, depth + 1)
        return exit_kind if isinstance(exit_kind, str) else None

    def location(self, start, stop):
        return Site(self.path, self.tokens[start].line, self.tokens[max(start, stop - 1)].last)

    def expression(self, a, b):
        # The HTTP projection never needs arbitrary literal content from events.
        return []


def event_expr(context, event):
    return Expr(context, event.details['start'], event.details['stop'], event)


def event_site(context, event):
    return event_expr(context, event).site


def unique(items):
    return tuple(dict.fromkeys(items))


def safe_condition(expression):
    def redact(match):
        if match.lastgroup == 'string' or (match.lastgroup == 'number' and len(match[0]) > 6):
            return '<literal>'
        if match.lastgroup == 'comment':
            return ''
        return match[0]
    return SYNTAX['short'](SYNTAX['LEX'].sub(redact, expression), 160)


def local_conditions(expr):
    conditions = []
    for text, holds, line in expr.event.site.premises:
        if not text:
            continue
        site = Site(expr.source.path, line, line)
        if text.startswith('control reaches an iteration of `') and text.endswith('`'):
            conditions.append(Condition(safe_condition(text.removeprefix('control reaches an iteration of `')[:-1]),
                                        holds, site, 'iteration'))
        else:
            conditions.append(Condition(safe_condition(text), holds, site))
    return tuple(conditions)


def conditions(expr):
    return unique((*expr.context.conditions, *local_conditions(expr)))


def parts(expr, delimiter):
    start = expr.start
    for i in expr.source.top(start, expr.stop):
        if expr.source.word(i) == delimiter:
            yield expr.cut(start, i)
            start = i + 1
    if start < expr.stop:
        yield expr.cut(start, expr.stop)


def naked(expr):
    src = expr.source
    first, last = expr.start, expr.stop
    while first < last and src.word(first) in ('new', 'await'):
        first += 1
    while first < last and src.word(first) == '(' and src.pairs.get(first) == last - 1:
        first, last = first + 1, last - 1
    return expr.cut(first, last)


def chain(expr):
    expr = naked(expr)
    src, i, steps = expr.source, expr.start, []
    while i < expr.stop and src.tokens[i].kind == 'word':
        first, name, args, callback = i, src.word(i), None, None
        i += 1
        if src.word(i) == '(' and i in src.pairs and src.pairs[i] < expr.stop:
            close = src.pairs[i]
            args = tuple(parts(expr.cut(i + 1, close), ','))
            i = close + 1
        if (src.language in KOTLIN and name in KOTLIN_BUILDER_SCOPES and src.word(i) == '{'
                and i in src.pairs and src.pairs[i] < expr.stop):
            callback = i
            i = src.pairs[i] + 1
            args = args or ()
        steps.append(Step(name, args, src.location(first, i), first, callback))
        if i == expr.stop:
            return tuple(steps)
        if src.word(i) not in ('.', '?.'):
            break
        i += 1
    return ()


def call_expr(context, event):
    src = context.source
    start, stop = event.details['start'], event.details['stop']
    while src.word(start - 1) in ('.', '?.') and start >= 2:
        left = start - 2
        if left in src.reverse and src.word(left) == ')':
            left = src.reverse[left] - 1
        if left < 0 or src.tokens[left].kind != 'word':
            break
        start = left
    return Expr(context, start, stop, event)


def unquote(text):
    if len(text) >= 2 and text[0] in ('"', "'", '`') and text[0] == text[-1] and '\\' not in text:
        return text[1:-1]
    return None


def key_literal(expr):
    value = unquote(expr.raw().strip())
    return value if value and MEMBER.fullmatch(value.replace('-', '_')) and len(value) <= 100 else ''


def published_url(text, references, site):
    """Keep structural URL parts and publish only bounded, non-sensitive query constants."""
    def symbolic(match):
        return '{' + references[int(match[1])][0] + '}'

    def origin_only(value):
        return Value('literal', sites=value.sites) if value.kind == 'query_constant' else value

    # A symbolic base may be the only known part of the authority.
    try:
        split = urlsplit(text)
    except ValueError:
        return '', (), ()
    if split.scheme and split.scheme.lower() not in ('http', 'https'):
        return '', (), ()
    if not (split.netloc or split.path.startswith(('/', '{', URL_REFERENCE_START))):
        return '', (), ()
    authority = split.netloc.rsplit('@', 1)[-1]
    host = URL_REFERENCE.sub(symbolic, authority)
    if host and not re.fullmatch(r'[\w{}.:\[\]-]{1,200}', host):
        return '', (), ()
    segments, private = [], False
    for segment in split.path.split('/'):
        segment = URL_REFERENCE.sub(symbolic, segment)
        value = segment if (re.fullmatch(r'[\w.{}%~!$&()*+,;=:@-]{0,160}', segment)
                            and not private and not OPAQUE.fullmatch(segment)
                            and not re.search(r'(?i)(?:^|[;=])(?:token|secret|signature|password|api[-_]?key)[=;:]', segment)
                            and '%' not in segment and '@' not in segment) else '{redacted}'
        segments.append(value)
        private = bool(SECRET.fullmatch(segment))
    query, parameters = [], []
    for part in split.query.split('&'):
        key, equals, content = part.partition('=')
        if not QUERY_NAME.fullmatch(key) or OPAQUE.fullmatch(key):
            continue
        refs = unique(references[int(match[1])][1] for match in URL_REFERENCE.finditer(content))
        if SECRET.search(key) or PRIVATE_QUERY.search(key) or '{redacted}' in content:
            value = Value('redacted', sites=(site,))
        elif equals and (QUERY_VALUE.fullmatch(content) or content in QUERY_CHOICES.get(key.lower(), ())):
            value = Value('query_constant', content, (site,))
        elif len(refs) == 1 and URL_REFERENCE.fullmatch(content):
            value = refs[0]
        elif refs:
            value = Value('combined', sites=(site,), origins=unique(origin_only(ref) for ref in refs))
        else:
            value = Value('redacted' if equals and content else 'unknown', sites=(site,))
        parameters.append(QueryParameter(key, value))
        query.append(key + '=' + (value.detail if value.kind == 'query_constant' else '{value}'))
    origins = unique(origin_only(references[int(match[1])][1])
                     for match in URL_REFERENCE.finditer(authority + split.path))
    return urlunsplit((split.scheme, host, '/'.join(segments), '&'.join(query), '')), origins, tuple(parameters)


@dataclass(frozen=True)
class CallableIdentity:
    name: str
    owner: str = ''
    file: str = ''
    package: bool = False


def callable_identity(symbol):
    native = re.fullmatch(rf'source:(.+)/(class|package):([^/]*)/({IDENT})/[^/]+', symbol)
    if native:
        file, owner_kind, owner, name = native.groups()
        return CallableIdentity(name, owner, file, owner_kind == 'package')
    if symbol.startswith('callable:'):
        qualified = symbol.removeprefix('callable:').partition('#jvm:')[0]
        package, _, tail = qualified.rpartition('/')
        owner, owner_sep, name = tail.rpartition('.')
        prefix = '.'.join(part for part in (package.replace('/', '.'), owner) if part)
        return CallableIdentity(name, prefix, package=not bool(owner_sep))
    name = symbol.removeprefix('method:class:').partition('(')[0].rsplit('/', 1)[-1].strip()
    parts = re.split(r'[.#:]', name)
    return CallableIdentity(parts[-1], '.'.join(parts[:-1]))


def matches_identity(src, event, identity, anchors=()):
    if event.name != identity.name or identity.file and src.path != identity.file:
        return False
    if anchors and not any(path == src.path and first <= event.site.lines[0] <= last
                           for path, first, last in anchors):
        return False
    scopes = event.site.scope[:-1]
    if any(kind != 'type' for kind, _, _ in scopes):
        return False
    if not scopes or not identity.owner:
        return not scopes or not identity.package
    names = tuple(name for _, name, _ in scopes)
    owner = tuple(identity.owner.split('.'))
    return not identity.package and owner[-len(names):] == names


def current_callable(scope):
    return next((scope[:i + 1] for i in range(len(scope) - 1, -1, -1) if scope[i][0] == 'callable'), ())


def selected_callable(sources, identity, file, anchors):
    entries = [(src, event) for src in sources if not file or src.path == file for event in src.callables
               if matches_identity(src, event, identity, anchors)]
    return entries[0] if len(entries) == 1 else None


class Projection:
    def __init__(self, sources, diagnostics):
        self.sources = sources
        self.body_owners = {}
        self.callable_peers = defaultdict(list)
        self.type_sites = defaultdict(list)
        for src in sources:
            for event in src.events:
                if event.kind == 'type':
                    self.type_sites[src.path].append((src, event))
        self.requests = []
        self.diagnostics = diagnostics
        self.seen = set()
        self.visits = 0

    def remember_owner(self, source, event, owner):
        self.body_owners[source, event.site.scope] = owner
        self.callable_peers[source.path, owner, event.name].append((source, event))

    def binding(self, expr, name, *, declaration_only=False):
        src, scope = expr.source, expr.context.scope
        explicit_field = name.startswith(('this.', 'self.'))
        lexical = tuple(scope[:depth] for depth in range(len(scope), -1, -1))
        name = name.removeprefix('this.').removeprefix('self.')
        if not MEMBER.fullmatch(name) or '.' in name:
            return None, False
        for enclosing in lexical:
            owner = enclosing and enclosing[-1][0] == 'type'
            if explicit_field and not owner:
                continue
            ctx = Context(src, enclosing) if owner or not enclosing else replace(expr.context, scope=enclosing)
            rows = []
            for event in src.bindings[enclosing, name]:
                if event.kind == 'assignment' and not event.details['direct']:
                    continue
                if declaration_only and event.kind == 'assignment' and not event.details['declared']:
                    continue
                start = event.details['start']
                if not owner and start >= expr.start:
                    continue
                if owner and event.kind == 'assignment' and not event.details['declared']:
                    continue
                if owner and event.kind == 'parameter' and (
                        scope != enclosing or explicit_field or any(
                            row.kind == 'constructor-property' for row in src.bindings[enclosing, name])):
                    continue
                if event.kind == 'assignment' and event is expr.event:
                    continue
                block = event.details.get('lexical_block') or event.details['block']
                scoped = (event.details.get('declared') or event.kind in {'binding', 'loop-binding'}) and block
                if event.details.get('callback_parameter'):
                    scoped = False
                if not owner and scoped and not block[0] <= expr.start < block[1]:
                    continue
                premises = event.site.premises
                current = expr.event.site.premises
                if any((text, not holds, line) in current for text, holds, line in premises if holds is not None):
                    continue
                rows.append((ctx, event))
            if rows:
                chosen, event = rows[-1]
                if (not set(event.site.premises) <= set(expr.event.site.premises)
                        or owner and len(rows) != 1):
                    return None, True
                return (chosen, event), False
        return self.retained_property(expr, name)

    def loop_writes(self, expr, name, bound):
        context, event = bound
        if event.kind == 'loop-binding':
            return (event_site(context, event),)
        if not context.scope or context.scope[-1][0] not in {'callable', 'callback'} or not MEMBER.fullmatch(name):
            return ()
        source = expr.source
        loops = [(first, last) for first, last in source.loops[current_callable(expr.context.scope)]
                 if first <= expr.start < last]
        if not loops or not (declared := self.binding(expr, name, declaration_only=True)[0]):
            return ()
        # A declaration inside an iteration starts a new binding on that pass.
        loops = [(first, last) for first, last in loops if declared[1].details['start'] < first]
        writes = []
        for write in source.writes[name]:
            if not any(first <= write.details['start'] < last for first, last in loops):
                continue
            write_context = replace(expr.context, scope=write.site.scope)
            candidate, _ = self.binding(event_expr(write_context, write), name, declaration_only=True)
            if candidate and candidate[1] is declared[1]:
                writes.append(event_site(write_context, write))
        return unique((event_site(*declared), *writes)) if writes else ()

    def retained_property(self, expr, name):
        """Join a retained Kotlin class header to its uniquely identified method body."""
        method = current_callable(expr.context.scope)
        owner = self.body_owners.get((expr.source, method))
        if not owner or owner[1] or expr.source.language not in KOTLIN:
            return None, False
        qualified = tuple(owner[0].split('.'))
        declarations = []
        for source, event in self.type_sites[expr.source.path]:
            scope = event.site.scope
            names = tuple(part[1] for part in scope)
            if (source is expr.source or qualified[-len(names):] != names
                    or any(part[0] != 'type' for part in scope)):
                continue
            package = re.search(r'^\s*package\s+([\w.]+)', source.text, re.M)
            if package and qualified != (*package[1].split('.'), *names):
                continue
            if not package and len(scope) == 1 and event.site.column != 0:
                continue
            declarations.append((source, scope))
        if len(declarations) != 1:
            return None, bool(declarations)
        source, scope = declarations[0]
        fields = [row for row in source.bindings[scope, name] if row.kind == 'constructor-property']
        return ((Context(source, scope), fields[0]), False) if len(fields) == 1 else (None, bool(fields))

    def rhs(self, context, event):
        expr = event_expr(context, event)
        if event.kind == 'parameter':
            return context.inputs.get(event.name)
        if event.kind == 'assignment' and event.details['operator'] == '=':
            start = next((i + 1 for i in expr.source.top(expr.start, expr.stop) if expr.source.word(i) == '='), None)
            if start is not None and start < expr.stop:
                return expr.cut(start, expr.stop)
        return None

    def field_parameter(self, context, field):
        src, scope = context.source, context.scope
        if field.kind == 'constructor-property':
            return Value('constructor_parameter', field.name, (event_site(context, field),))
        if field.kind != 'field' or src.language != '.java' or not field.details.get('final'):
            return None
        constructors = [row for row in src.callables if row.site.scope[:-1] == scope and row.name == scope[-1][1]]
        provenance = []
        for constructor in constructors:
            local = Context(src, constructor.site.scope)
            assignments = [row for row in src.by_scope[local.scope] if row.kind == 'assignment'
                           and re.sub(r'\s+', '', row.details['target']) == f'this.{field.name}']
            if len(assignments) != 1 or assignments[0].site.premises or not (value := self.rhs(local, assignments[0])):
                return None
            bound, _ = self.binding(value, value.raw().strip())
            if not bound or bound[0].scope != local.scope or bound[1].kind != 'parameter':
                return None
            provenance.append((bound[1].name, event_site(*bound), value.site, event_site(local, assignments[0])))
        if provenance and len({row[0] for row in provenance}) == 1:
            return Value('constructor_parameter', provenance[0][0],
                         unique((event_site(context, field), *(site for _, *sites in provenance for site in sites))))
        return None

    @staticmethod
    def stable_field(context, event):
        if not context.scope or context.scope[-1][0] != 'type' or event.kind != 'assignment':
            return True
        modifiers = set(event.site.text.partition('=')[0].split())
        return ('val' in modifiers if context.source.language in KOTLIN else
                bool(modifiers.intersection({'final', 'readonly', 'const'})))

    def origin_name(self, expr, name, depth):
        bound, ambiguous = self.binding(expr, name)
        if ambiguous:
            declaration, uncertain_declaration = self.binding(expr, name, declaration_only=True)
            if (declaration and not uncertain_declaration and declaration[0].scope
                    and declaration[0].scope[-1][0] in {'callable', 'callback'}):
                context, event = declaration
                return Value('bound_runtime', event.name, unique((expr.site, event_site(context, event),
                                                                  *self.loop_writes(expr, name, declaration))))
            return Value(sites=(expr.site,))
        if bound:
            context, event = bound
            declared = event_site(context, event)
            if writes := self.loop_writes(expr, name, bound):
                return Value('bound_runtime', event.name, unique((expr.site, *writes)))
            if self.stable_field(context, event) and (value := self.rhs(context, event)):
                resolved = self.origin(value, depth + 1)
                if (context.scope and context.scope[-1][0] in {'callable', 'callback'}
                        and resolved.kind in {'unknown', 'runtime', 'bound_runtime', 'lookup', 'call'}):
                    return self.runtime_binding(expr, event, declared, value, resolved)
                return replace(resolved, sites=unique((*resolved.sites, declared)))
            if match := re.search(r'@(?:[\w.]+\.)?Value\(\"\$\{([\w.-]+)(?::[^}]*+)?\}\"\)', event.site.text):
                return Value('configuration', match[1], (declared,))
            if constructor := self.field_parameter(context, event):
                return replace(constructor, sites=unique((*constructor.sites, expr.site)))
            if event.details.get('callback_parameter') and (value := self.callback_value(context)):
                found = self.origin(value, depth + 1)
                return replace(found, sites=unique((*found.sites, declared)))
            if event.kind == 'parameter':
                return Value('constructor_parameter' if context.scope[-1][0] == 'type' else 'parameter',
                             event.name, (declared,))
        if name.startswith(('process.env.', 'import.meta.env.', 'os.environ.')):
            return Value('environment', name.rsplit('.', 1)[-1], (expr.site,))
        if '.' in name and self.configuration_receiver(expr, name.rsplit('.', 1)[0]):
            return Value('configuration', name, (expr.site,))
        return Value('runtime', name, (expr.site,))

    @staticmethod
    def runtime_binding(expr, event, declared, value, resolved):
        ancestry = (resolved,) if resolved.kind != 'unknown' and resolved.detail != event.name else ()
        return Value('bound_runtime', event.name, unique((expr.site, declared, value.site, *resolved.sites)), ancestry)

    def callback_value(self, context):
        src = context.source
        callback = src.callbacks.get(context.scope)
        if not callback or not callback.name.endswith('.let'):
            return None
        expr = event_expr(replace(context, scope=context.scope[:-1]), callback)
        role, receiver = self.callback_role(None, expr, 0, {})
        if role != 'let':
            return None
        stop = expr.start - 2
        start = stop - 2 * len(receiver.split('.')) + 1
        return expr.cut(start, stop)

    def origin(self, expr, depth=0):
        expr = naked(expr)
        if expr.start >= expr.stop or depth >= MAX_VALUE_DEPTH:
            return Value()
        raw = expr.raw().strip()
        if (literal := unquote(raw)) is not None:
            return Value('literal', sites=(expr.site,))
        choices = self.fallback(expr, depth)
        if choices is not None:
            return choices
        if normalized := self.asserted_operand(expr) or self.normalized_input(expr):
            value = self.origin(normalized, depth + 1)
            return replace(value, sites=unique((*value.sites, expr.site)))
        combined = tuple(parts(expr, '+'))
        if len(combined) > 1:
            return Value('combined', sites=(expr.site,), origins=unique(self.origin(part, depth + 1) for part in combined))
        steps = chain(expr)
        if not steps:
            if lookup := self.lookup_origin(expr):
                return lookup
            return Value(sites=(expr.site,))
        name = '.'.join(step.name for step in steps)
        if all(step.args is None for step in steps):
            return self.origin_name(expr, name, depth)
        final = steps[-1]
        argument = final.args[0] if final.args else None
        if name in {'System.getenv', 'os.getenv', 'os.environ.get', 'Deno.env.get'}:
            return Value('environment', key_literal(argument) if argument else '', (expr.site,))
        if name == 'System.getProperty' or (final.args is not None and '.' in name
                                           and self.configuration_receiver(expr, name.rsplit('.', 1)[0])):
            key = key_literal(argument) if argument else ''
            return Value('configuration', key or name, (expr.site,))
        if (final.name in {'getHeader', 'getFirst', 'header'} and argument and len(steps) >= 2
                and re.search(r'(?i)request|headers', steps[-2].name)
                and (header := unquote(argument.raw().strip())) and HEADER.fullmatch(header)):
            return Value('header_read', header, (expr.site,))
        if lookup := self.lookup_origin(expr, steps):
            return lookup
        if final.args is not None and all(step.args is None for step in steps[:-1]):
            return Value('call', name, (expr.site,))
        return Value(sites=(expr.site,))

    @staticmethod
    def asserted_operand(expr):
        src = expr.source
        if src.language not in KOTLIN:
            return None
        if src.language in KOTLIN and expr.stop > expr.start + 2 and src.word(expr.stop - 2) == src.word(expr.stop - 1) == '!':
            return expr.cut(expr.start, expr.stop - 2)
        for index in src.top(expr.start, expr.stop):
            if src.word(index) != 'as' or index == expr.start or src.word(index - 1) in {'.', '?.'}:
                continue
            start = index + 1 + (src.word(index + 1) == '?')
            asserted = expr.cut(start, expr.stop).raw()
            if re.fullmatch(rf'{IDENT}(?:\.{IDENT})*(?:<[\w., ?]+>)?\??', asserted):
                return expr.cut(expr.start, index)
        return None

    @staticmethod
    def lookup_origin(expr, steps=()):
        src = expr.source
        if (len(steps) > 1 and steps[-1].name in {'get', 'getOrNull', 'getAttribute', 'optString'}
                and len(steps[-1].args or ()) == 1 and all(step.args is None for step in steps[:-1])):
            receiver = '.'.join(step.name for step in steps)
            key = steps[-1].args[0]
            delimit = '("{}")', '(…)'
        else:
            opening = next((i for i in src.top(expr.start, expr.stop) if src.word(i) == '['
                            and src.pairs.get(i) == expr.stop - 1), None)
            if opening is None:
                return None
            receiver = expr.cut(expr.start, opening - (src.word(opening - 1) == '?.')).raw().replace('?.', '.')
            key = expr.cut(opening + 1, expr.stop - 1)
            delimit = '["{}"]', '[…]'
        if not MEMBER.fullmatch(receiver):
            return None
        label = key_literal(key)
        safe = label and not SECRET.search(label) and not PRIVATE_QUERY.search(label) and not OPAQUE.fullmatch(label)
        return Value('lookup', receiver + (delimit[0].format(label) if safe else delimit[1]),
                     unique((expr.site, key.site)) if key.start < key.stop else (expr.site,))

    def fallback(self, expr, depth):
        src = expr.source
        choice = next((i for i in src.top(expr.start, expr.stop)
                       if src.word(i) in ({'?:'} if src.language in KOTLIN else {'??'})), None)
        if choice is None or choice == expr.start or choice + 1 == expr.stop:
            return None
        original = self.origin(expr.cut(expr.start, choice), depth + 1)
        fallback = naked(expr.cut(choice + 1, expr.stop))
        bottom = self.bottom_value(fallback)
        if bottom is True:
            return replace(original, sites=unique((*original.sites, expr.site)))
        alternative = Value(sites=(fallback.site,)) if bottom is None else self.origin(fallback, depth + 1)
        return Value('alternatives', sites=(expr.site,), origins=unique((original, alternative)))

    def bottom_value(self, expr):
        src = expr.source
        if src.word(expr.start) in ('return', 'throw'):
            return True
        if src.language not in KOTLIN or not (steps := chain(expr)) or steps[-1].args is None:
            return False
        helper = self.helper(expr, steps)
        if helper:
            signature = next(row for row in helper.source.by_scope[helper.scope] if row.kind == 'callable')
            if re.search(r'\)\s*:\s*(?:kotlin\.)?Nothing\s*$', signature.site.text):
                return True
        names = tuple(step.name for step in steps)
        if steps[-1].name not in {'error', 'TODO'}:
            return False
        simple = steps[-1].name
        if names == ('kotlin', simple):
            known, open_binding = self.binding(expr, 'kotlin')
            return None if known or open_binding or src.imports.get('kotlin') else True
        if names == (simple,):
            known, open_binding = self.binding(expr, simple)
            owner = self.body_owners.get((src, current_callable(expr.context.scope)))
            peers = self.callable_peers.get((src.path, owner, simple), ())
            local_function = helper or peers or any(row.name == simple for row in src.callables)
            imported = src.imports.get(simple)
            foreign_import = imported != 'kotlin.' + simple if imported else src.wildcard_imports - {'kotlin'}
            if not (known or open_binding or local_function or foreign_import):
                return True
            return None
        return False

    @staticmethod
    def normalized_input(expr):
        src = expr.source
        positions = list(src.top(expr.start, expr.stop))
        for index in reversed(positions):
            if src.word(index) not in ('.', '?.'):
                continue
            name, opening = src.word(index + 1), index + 2
            trailing = src.pairs.get(opening) == expr.stop - 1
            if trailing and name in KOTLIN_FILTERS and src.language in KOTLIN and src.word(opening) == '{':
                return expr.cut(expr.start, index)
            if (trailing and name in {'trim', 'strip', 'toString'} and src.word(opening) == '('
                    and opening + 1 == expr.stop - 1):
                return expr.cut(expr.start, index)
            break
        return None

    def configuration_receiver(self, expr, name):
        last = name.split('.')[-1]
        if re.search(r'(?i)configs?$|configuration$|settings$|properties$|environment$', last):
            return True
        return bool(re.search(r'Config(?:uration)?$|Settings$|Properties$|Environment$', self.receiver_type(expr, name)))

    def destination(self, expr, depth=0):
        if depth >= MAX_VALUE_DEPTH or expr.start >= expr.stop:
            return Value()
        expr = naked(expr)
        references = []
        template, sites = self.url_parts(expr, depth, references)
        if template:
            published, origins, query = published_url(template, references, expr.site)
            if published and (published != '{runtime}' or not origins):
                return Value('destination', published, unique((expr.site, *sites,
                                                               *(s for origin in origins for s in origin.sites))),
                             origins, query)
        found = self.origin(expr, depth)
        return Value('unresolved_destination', sites=unique((expr.site, *found.sites)), origins=(found,))

    @staticmethod
    def url_reference(references, origin, name=''):
        name = name or origin.detail
        label = name if MEMBER.fullmatch(name) and not SECRET.search(name) else 'runtime'
        references.append((label, origin))
        return URL_REFERENCE_START + str(len(references) - 1) + URL_REFERENCE_END

    def url_parts(self, expr, depth, references):
        if depth >= MAX_VALUE_DEPTH or expr.start >= expr.stop:
            return '', ()
        expr = naked(expr)
        items = tuple(parts(expr, '+'))
        if len(items) > 1:
            parts_and_origins = [self.url_parts(item, depth + 1, references) for item in items]
            return ''.join(part for part, _ in parts_and_origins), unique(
                site for _, sites in parts_and_origins for site in sites)
        raw = expr.raw().strip()
        literal = unquote(raw)
        if QUERY_VALUE.fullmatch(raw):
            return self.url_reference(references, Value('query_constant', raw, (expr.site,))), (expr.site,)
        if literal is not None:
            if len(literal) > 600 or URL_REFERENCE_START in literal or URL_REFERENCE_END in literal:
                return self.url_reference(references, Value(sites=(expr.site,))), (expr.site,)
            dynamic = r'\$\{([^{}]*)\}|\$([A-Za-z_]\w*)' if expr.source.language in (JVM - {'.java'}) else r'\$\{([^{}]*)\}'
            def substitute(match):
                name = next((group for group in match.groups() if group is not None), '')
                if SECRET.search(name) or PRIVATE_QUERY.search(name):
                    return '{redacted}'
                origin = self.origin_name(expr, name, depth + 1) if MEMBER.fullmatch(name) else Value(sites=(expr.site,))
                return self.url_reference(references, origin, name)

            return re.sub(dynamic, substitute, literal), (expr.site,)
        steps = chain(expr)
        if steps:
            name = '.'.join(step.name for step in steps)
            last = steps[-1]
            if name in {'URI.create', 'URI', 'java.net.URI.create', 'java.net.URI', 'URL', 'java.net.URL',
                        'HttpUrl.parse', 'HttpUrl.get'} and last.args and len(last.args) == 1:
                return self.url_parts(last.args[0], depth + 1, references)
            if last.name in {'toHttpUrl', 'toUri', 'toString'} and last.args == () and len(steps) > 1:
                return self.url_parts(expr.cut(expr.start, expr.stop - 4), depth + 1, references)
            if last.name == 'build' and last.args == () and (
                    name.startswith('HttpUrl.Builder.') or name.startswith('okhttp3.HttpUrl.Builder.')):
                url = self.okhttp_url(expr, steps, depth, references)
                if url:
                    return url
            reference = all(step.args is None for step in steps)
            if reference and (SECRET.search(name) or PRIVATE_QUERY.search(name)):
                return '{redacted}', (expr.site,)
            if reference and (bound := self.binding(expr, name)[0]):
                context, event = bound
                if self.stable_field(context, event) and not self.loop_writes(expr, name, bound) and (
                        rhs := self.rhs(context, event)):
                    template, upstream = self.url_parts(rhs, depth + 1, references)
                    if (context.scope and context.scope[-1][0] in {'callable', 'callback'}
                            and (marker := URL_REFERENCE.fullmatch(template))):
                        value = references[int(marker[1])][1]
                        if value.kind in {'unknown', 'runtime', 'bound_runtime', 'lookup', 'call'}:
                            origin = self.runtime_binding(expr, event, event_site(context, event), rhs, value)
                            return self.url_reference(references, origin), (*upstream, event_site(context, event))
                    return template, (*upstream, event_site(context, event))
        origin = self.origin(expr, depth + 1)
        return self.url_reference(references, origin), (expr.site,)

    def okhttp_url(self, expr, steps, depth, references):
        source = expr.source
        if source.language not in JVM:
            return None
        short = steps[0].name == 'HttpUrl'
        if short and ('HttpUrl' in source.type_names or any(self.binding(expr, 'HttpUrl'))
                      or source.imports.get('HttpUrl', 'okhttp3.HttpUrl') != 'okhttp3.HttpUrl'):
            return None
        seed, *operations = steps[1 if short else 2:-1]
        if seed.args != ():
            return None
        scheme, host, port = '', '', ''
        path, query, sites = [], [], [seed.site]
        for operation in operations:
            if not operation.args:
                return None
            name, args = operation.name, operation.args
            values = [self.url_parts(arg, depth + 1, references) for arg in args]
            sites.extend(site for _, sources in values for site in sources)
            if len(values) == 1:
                part = values[0][0]
                if name == 'scheme' and part in {'http', 'https'}:
                    scheme = part
                elif name == 'host':
                    host = part
                elif name == 'port' and re.fullmatch(r'[0-9]{1,5}', args[0].raw()):
                    port = ':' + args[0].raw()
                elif name in {'addPathSegment', 'addPathSegments'}:
                    path.append(self.encode_url_part(part, '/' if name == 'addPathSegments' else ''))
                else:
                    return None
            elif len(values) == 2 and name in {'addQueryParameter', 'setQueryParameter', 'addEncodedQueryParameter'}:
                key, value = values[0][0], values[1][0]
                if name == 'setQueryParameter':
                    if not QUERY_NAME.fullmatch(key):
                        return None
                    query = [(previous, content) for previous, content in query if previous != key]
                query.append((quote(key, safe=''), self.encode_url_part(value)))
            else:
                return None
        if not scheme or not host:
            return None
        return (urlunsplit((scheme, host + port, '/' + '/'.join(path),
                            '&'.join(key + '=' + value for key, value in query), '')), unique(sites))

    @staticmethod
    def encode_url_part(value, safe=''):
        start, encoded = 0, []
        for marker in URL_REFERENCE.finditer(value):
            encoded.extend((quote(value[start:marker.start()], safe=safe), marker[0]))
            start = marker.end()
        return ''.join((*encoded, quote(value[start:], safe=safe)))

    def receiver_type(self, expr, name):
        bound, _ = self.binding(expr, name)
        if bound:
            context, event = bound
            annotation = event.details.get('annotation') or ''
            if annotation:
                return annotation.split('.')[-1].split('<')[0].rstrip('?')
            if event.kind == 'parameter':
                words = re.findall(IDENT, event.site.text)
                return words[-2] if len(words) >= 2 else ''
            before = re.split(r'(?<![=!<>])=(?!=)', event.site.text, maxsplit=1)[0]
            words = re.findall(IDENT, before)
            if ':' in before and words:
                return words[-1]
            rhs = self.rhs(context, event)
            if rhs and (steps := chain(rhs)):
                if steps[-1].args is not None and steps[-1].name in CLIENT_TYPES:
                    return steps[-1].name
                if steps[0].name == 'HttpClient' and steps[-1].name in ('newHttpClient', 'build'):
                    return 'HttpClient'
            if len(words) >= 2 and words[-2] not in SYNTAX['DECLARATIONS']:
                return words[-2]
        return ''

    def method(self, expr, depth=0):
        if depth >= MAX_VALUE_DEPTH:
            return Value(sites=(expr.site,))
        raw = expr.raw().strip()
        literal = unquote(raw)
        if literal in METHODS or re.fullmatch(r'HttpMethod\.(?:' + '|'.join(sorted(METHODS)) + r')', raw):
            return Value('method', literal or raw.rsplit('.', 1)[-1], (expr.site,))
        if bound := self.binding(expr, raw)[0]:
            context, event = bound
            if rhs := self.rhs(context, event):
                result = self.method(rhs, depth + 1)
                return replace(result, sites=unique((*result.sites, expr.site)))
        return Value(sites=(expr.site,))

    def header(self, builder, name_expr, value_expr, site, guard, *, replace_existing):
        raw = name_expr.raw().strip()
        name = unquote(raw)
        if not name or not HEADER.fullmatch(name):
            bound = self.binding(name_expr, name_expr.raw().strip())[0]
            for _ in range(MAX_VALUE_DEPTH):
                rhs = self.rhs(*bound) if bound else None
                if not rhs or (name := unquote(rhs.raw().strip())):
                    break
                bound = self.binding(rhs, rhs.raw().strip())[0]
        if not name or not HEADER.fullmatch(name):
            if replace_existing:
                builder.headers.clear()
            builder.headers_partial = True
            return
        if replace_existing:
            self.remove_header(builder, name, guard)
        builder.headers.append(Header(name, self.origin(value_expr), (site,), guard))

    @staticmethod
    def remove_header(builder, name, guard):
        previous = [header for header in builder.headers if header.name.lower() == name.lower()]
        if not previous:
            return
        builder.headers[:] = [header for header in builder.headers if header not in previous]
        prefix = []
        for condition in guard:
            if condition.holds is None:
                builder.possible_headers.extend(previous)
                builder.headers_partial = True
                break
            alternate = replace(condition, holds=not condition.holds)
            for header in previous:
                path = unique((*header.conditions, *prefix, alternate))
                if not any(item.holds is not None and replace(item, holds=not item.holds) in path for item in path):
                    builder.headers.append(replace(header, conditions=path))
            prefix.append(condition)

    def source_headers(self, builder, expr, guard, depth=0):
        if depth >= MAX_VALUE_DEPTH:
            builder.headers_partial = True
            return
        expr = naked(expr)
        if expr.source.word(expr.start) == '{' and expr.source.pairs.get(expr.start) == expr.stop - 1:
            for pair in parts(expr.cut(expr.start + 1, expr.stop - 1), ','):
                split = tuple(parts(pair, ':'))
                if len(split) == 2:
                    self.header(builder, *split, pair.site, guard, replace_existing=True)
                else:
                    builder.headers_partial = True
            return
        if (steps := chain(expr)) and steps[0].name == 'Headers':
            if len(steps) >= 3 and steps[1].name == 'Builder' and steps[-1].name == 'build':
                for step in steps[2:-1]:
                    if step.name in ('add', 'set') and step.args and len(step.args) == 2:
                        self.header(builder, *step.args, step.site, guard, replace_existing=step.name == 'set')
                    else:
                        builder.headers_partial = True
                return
        if bound := self.binding(expr, expr.raw().strip())[0]:
            if rhs := self.rhs(*bound):
                self.source_headers(builder, rhs, guard, depth + 1)
                return
        builder.headers_partial = True

    def step(self, builder, step, guard):
        name, args, site = step.name, step.args or (), step.site
        if name in ('url', 'uri') and args:
            builder.destination = self.destination(args[0]) if not guard else Value(sites=(site,))
        elif name.upper() in METHODS and (name.isupper() and builder.family == 'jdk'
                                         or name.islower() and builder.family == 'okhttp'):
            builder.method = Value('method', name.upper(), (site,)) if not guard else Value(sites=(site,))
        elif name == 'method' and args:
            builder.method = self.method(args[0]) if not guard else Value(sites=(site,))
        elif name in ('header', 'setHeader', 'addHeader') and len(args) == 2:
            replaces = name == 'setHeader' or (name == 'header' and builder.family == 'okhttp')
            self.header(builder, *args, site, guard, replace_existing=replaces)
        elif name == 'headers' and builder.family == 'jdk' and args and len(args) % 2 == 0:
            for i in range(0, len(args), 2):
                self.header(builder, args[i], args[i + 1], site, guard, replace_existing=False)
        elif name == 'headers':
            if guard and builder.headers:
                builder.headers_partial = True
            builder.headers.clear()
            if len(args) == 1:
                self.source_headers(builder, args[0], guard)
            else:
                builder.headers_partial = True
        elif name == 'removeHeader' and len(args) == 1:
            name = unquote(args[0].raw().strip())
            if name:
                self.remove_header(builder, name, guard)
            else:
                builder.headers.clear()
                builder.headers_partial = True
        elif name == 'build' and not guard:
            builder.built = True
            builder.setup = unique((*builder.setup, site))
        elif name not in {'tag', 'timeout', 'version', 'expectContinue', 'cacheControl'}:
            self.escaped(builder, site)

    @staticmethod
    def fluent_step(builder, step):
        return (step.args is not None and (step.name in BUILDER_METHODS
                or step.name.upper() in METHODS and (step.name.isupper() if builder.family == 'jdk'
                                                     else step.name.islower())))

    @staticmethod
    def escaped(builder, site):
        builder.headers.clear()
        builder.headers_partial = True
        builder.destination = builder.method = Value(sites=(site,))

    def possible_mutation(self, builder, step, guard):
        trial = replace(builder, headers=[], possible_headers=[])
        self.step(trial, step, guard)
        builder.possible_headers.extend(trial.headers)
        names = {header.name.lower() for header in trial.headers}
        name = step.name
        if name == 'removeHeader' and step.args and (removed := unquote(step.args[0].raw().strip())):
            names.add(removed.lower())
        replaces = name in {'removeHeader', 'setHeader'} or name == 'header' and builder.family == 'okhttp'
        if replaces or (name == 'headers' and builder.family != 'jdk'):
            prior = [header for header in builder.headers if header.name.lower() in names or not names
                     or name == 'headers']
            builder.possible_headers.extend(prior)
            builder.headers[:] = [header for header in builder.headers if header not in prior]
        builder.headers_partial = True
        builder.method, builder.destination = trial.method, trial.destination

    def builder(self, expr, depth=0, *, scan=True):
        if depth >= MAX_VALUE_DEPTH or not (steps := chain(expr)):
            return None
        factory = next((i for i, step in enumerate(steps) if step.args is not None), len(steps))
        prefix = '.'.join(step.name for step in steps[:factory + 1])
        if prefix in {'Request.Builder', 'okhttp3.Request.Builder', 'HttpRequest.newBuilder',
                      'java.net.http.HttpRequest.newBuilder'}:
            head = steps[0].name
            if head in STATIC_TYPES and (head in expr.source.type_names or any(self.binding(expr, head))
                                         or expr.source.imports.get(head, STATIC_TYPES[head]) != STATIC_TYPES[head]):
                return None
            seed = steps[factory]
            family = 'okhttp' if seed.name == 'Builder' else 'jdk'
            destination = self.destination(seed.args[0]) if family == 'jdk' and seed.args else Value()
            identity = (expr.source.path, expr.source.first, seed.start)
            builder = Builder(family, identity, Value('method', 'GET', (seed.site,)), destination, setup=(seed.site,))
            trailing = steps[factory + 1:]
        else:
            base = 'this.' + steps[1].name if len(steps) > 1 and steps[0].name == 'this' else steps[0].name
            offset = 2 if base.startswith('this.') else 1
            if any(step.args is not None for step in steps[:offset]) or factory == len(steps) - 1:
                if helper := self.helper(expr, steps):
                    exits = [event for event in helper.source.by_scope[helper.scope]
                             if event.kind == 'exit' and event.name == 'return']
                    if len(exits) == 1 and not exits[0].site.premises:
                        returned = event_expr(helper, exits[0])
                        start = returned.start if exits[0].details.get('implicit') else returned.start + 1
                        if builder := self.builder(returned.cut(start, returned.stop), depth + 1, scan=scan):
                            builder.setup = unique((*builder.setup, steps[-1].site))
                            return builder
                if any(step.args is not None for step in steps[:offset]):
                    return None
            bound, _ = self.binding(expr, base)
            rhs = self.rhs(*bound) if bound else None
            builder = self.builder(rhs, depth + 1, scan=scan) if rhs else None
            if not builder or builder.built:
                return builder if not steps[offset:] else None
            if scan:
                self.mutations(builder, expr, depth)
            trailing = steps[offset:]
        for step in trailing:
            if builder.built or step.args is None:
                return None
            if step.callback is not None:
                if step.args or not self.standard_scope(expr.source, step.name):
                    return None
                if scan:
                    after = expr.source.pairs[step.callback] + 1
                    self.mutations(builder, expr.cut(after, expr.stop), depth,
                                   fluent={step.callback: step.name})
            else:
                if step.name != 'build' and not self.fluent_step(builder, step):
                    return None
                self.step(builder, step, ())
            builder.applied.add((expr.source.path, expr.source.first, step.start))
        return builder

    def mutations(self, builder, expr, depth, *, fluent=None):
        context, source = expr.context, expr.source
        call_scope = current_callable(context.scope)
        for event in source.calls_by_callable[call_scope]:
            if event.details['stop'] > expr.start:
                break
            mutation_context = self.mutation_context(builder, context, event, depth, fluent or {})
            if mutation_context is None:
                continue
            mutation_context, callbacks, possible, callback_receiver = mutation_context
            current = expr.event.site.premises
            premises = event.site.premises
            if any((text, not holds, line) in current for text, holds, line in premises if holds is not None):
                continue
            statement = call_expr(mutation_context, event)
            steps = chain(statement)
            if not steps:
                continue
            step = steps[-1]
            key = source.path, source.first, step.start
            if key in builder.applied or (key[:2] == builder.identity[:2] and key[2] <= builder.identity[2]):
                continue
            if step.args and any(self.same_builder(builder, arg, depth) for arg in step.args):
                self.escaped(builder, step.site)
            offset = 2 if steps[0].name == 'this' else 1
            if step.name == 'build' or any(not self.fluent_step(builder, prior) for prior in steps[offset:-1]):
                continue
            receiver = '.'.join(item.name for item in steps[:offset])
            explicit = len(steps) > offset and steps[0].args is None and self.same_builder(
                builder, statement, depth, base=receiver)
            if not explicit and not self.uses_callback_receiver(statement, steps, callback_receiver):
                continue
            guard = unique(condition for condition in (*callbacks, *local_conditions(statement))
                           if condition not in local_conditions(expr))
            if possible:
                self.possible_mutation(builder, step, guard)
            else:
                self.step(builder, step, guard)
            builder.applied.add(key)

    @staticmethod
    def standard_scope(source, name):
        return (source.imports.get(name, 'kotlin.' + name) == 'kotlin.' + name
                and not (source.wildcard_imports - {'kotlin'})
                and not any(row.name == name for row in source.callables))

    def callback_role(self, builder, callback, depth, fluent):
        event, source = callback.event, callback.source
        receiver, dot, member = event.name.rpartition('.')
        if callback.start in fluent:
            return fluent[callback.start], receiver
        if source.language not in KOTLIN:
            return '', receiver
        if member == 'run' and receiver == 'kotlin' and not any(self.binding(callback, 'kotlin')):
            return 'run', receiver
        if not self.standard_scope(source, member):
            return '', receiver
        if not dot and member == 'run' and not callback.context.scope[:-1] and not any(self.binding(callback, member)):
            return 'run', receiver
        if dot and (member in KOTLIN_BUILDER_SCOPES and self.same_builder(builder, callback, depth, base=receiver)):
            return member, receiver
        if dot and member == 'let' and self.receiver_type(callback, receiver) in {
                'String', 'Boolean', 'Int', 'Long', 'Short', 'Byte', 'Double', 'Float', 'Char'}:
            return 'let', receiver
        return '', receiver

    def mutation_context(self, builder, context, event, depth, fluent):
        callbacks = []
        scope = event.site.scope
        possible = False
        callback_receiver = None
        if any(kind != 'callback' for kind, _, _ in scope[len(current_callable(scope)):]):
            return None
        for nesting in range(len(current_callable(scope)) + 1, len(scope) + 1):
            path = scope[:nesting]
            callback = context.source.callbacks.get(path)
            if callback is None:
                return None
            anchor = event_expr(replace(context, scope=path[:-1]), callback)
            role, receiver = self.callback_role(builder, anchor, depth, fluent)
            if nesting == len(scope) and role in KOTLIN_BUILDER_SCOPES:
                callback_receiver = role, callback.details['callback_parameter']
            if context.scope[:nesting] == path:
                continue
            callbacks.extend(local_conditions(anchor))
            if callback.details['safe'] and receiver:
                callbacks.append(Condition(receiver, True, anchor.site, 'non_null'))
            if not role:
                callbacks.append(Condition(callback.name, None, anchor.site, 'mutation_callback'))
                possible = True
        return replace(context, scope=scope), unique(callbacks), possible, callback_receiver

    def uses_callback_receiver(self, statement, steps, callback_receiver):
        if not callback_receiver:
            return False
        role, parameter = callback_receiver
        if role == 'also' and len(steps) >= 2 and steps[0].name == parameter and steps[0].args is None:
            bound, _ = self.binding(statement, parameter)
            return bool(bound and bound[0].scope == statement.context.scope
                        and bound[1].details.get('callback_parameter'))
        if role == 'apply' and tuple(step.name for step in steps[:-1]) in {(), ('this',)}:
            name = steps[-1].name
            return (name in {'header', 'setHeader', 'addHeader', 'headers', 'removeHeader', 'url', 'uri', 'method'}
                    and not any(self.binding(statement, name))
                    and not any(row.name == name for row in statement.source.callables))
        return False

    def same_builder(self, builder, expr, depth, *, base=None):
        bound = self.binding(expr, base or expr.raw().strip())[0]
        rhs = self.rhs(*bound) if bound else None
        candidate = self.builder(rhs, depth + 1, scan=False) if rhs else None
        return candidate and not candidate.built and candidate.identity == builder.identity

    def jvm(self, expr, steps):
        send = steps[-1]
        if send.name in {'execute', 'enqueue'}:
            preceding = steps[-2] if len(steps) >= 2 else None
            if len(steps) == 2 and steps[0].args is None:
                bound = self.binding(expr, steps[0].name)[0]
                if bound and (rhs := self.rhs(*bound)) and (candidate := chain(rhs)):
                    preceding = candidate[-1]
                    steps = (*candidate, send)
            if preceding and preceding.name == 'newCall' and preceding.args:
                request = self.builder(preceding.args[0])
                if request and request.family == 'okhttp' and request.built:
                    request.setup = unique((*request.setup, preceding.site))
                    return request
                if len(steps) >= 3 and self.receiver_type(expr, '.'.join(step.name for step in steps[:-2])) == 'OkHttpClient':
                    return Builder('okhttp', preceding.site, Value(), headers_partial=True)
        if send.name in {'send', 'sendAsync'} and send.args and len(steps) > 1:
            request = self.builder(send.args[0])
            if request and request.family == 'jdk' and request.built:
                return request
            if self.receiver_type(expr, '.'.join(step.name for step in steps[:-1])) == 'HttpClient':
                return Builder('jdk', send.site, Value(), headers_partial=True)
        return None

    def helper(self, expr, steps):
        final = steps[-1]
        if final.args is None or any(step.args is not None for step in steps[:-1]):
            return None
        caller = current_callable(expr.context.scope)
        if len(steps) == 1 or len(steps) == 2 and steps[0].name in ('this', 'self'):
            candidates = [(expr.source, event) for event in expr.source.callables
                          if event.name == final.name and event.site.scope[:-1] in (caller[:-1], caller)]
            if owner := self.body_owners.get((expr.source, caller)):
                peers = self.callable_peers[expr.source.path, owner, final.name]
                candidates.extend((src, event) for src, event in peers if src is not expr.source)
        else:
            type_name = self.receiver_type(expr, '.'.join(step.name for step in steps[:-1]))
            if not type_name:
                return None
            candidates = [(src, event) for src in self.sources for event in src.callables
                          if event.name == final.name and len(event.site.scope) == 2
                          and event.site.scope[0][1] == type_name]
        matches = []
        for src, event in candidates:
            guards = conditions(expr)
            parameters = [row for row in src.by_scope[event.site.scope] if row.kind == 'parameter']
            if len(parameters) == len(final.args) and not any(
                    len(tuple(parts(arg, '='))) > 1 for arg in final.args):
                matches.append(Context(src, event.site.scope, dict(zip((p.name for p in parameters), final.args)),
                                       guards, (*expr.context.callers, final.site)))
        return matches[0] if len(matches) == 1 else None

    def cutoff(self, reason, context, pending):
        if self.diagnostics is None:
            return
        for event in pending:
            if event.kind in ('call', 'http-callback'):
                self.diagnostics(reason, context.source, event, None)

    def walk(self, context, stack=()):
        key = context.source.path, context.scope
        events = context.source.by_scope[context.scope]
        reason = ('HTTP_RECURSION_BOUNDARY' if key in stack else
                  'HTTP_CALL_DEPTH_LIMIT' if len(stack) >= MAX_CALL_DEPTH else
                  'HTTP_CALL_VISIT_LIMIT' if self.visits >= MAX_CALL_VISITS else
                  'HTTP_REQUEST_LIMIT' if len(self.requests) >= MAX_REQUESTS else None)
        if reason:
            self.cutoff(reason, context, events)
            return
        self.visits += 1
        for index, event in enumerate(events):
            if event.kind == 'http-callback':
                callback = event_expr(context, event)
                when = Condition(event.name, None, callback.site, 'callback')
                child = replace(context, scope=event.details['callback_scope'],
                                conditions=(*conditions(callback), when),
                                callers=(*context.callers, callback.site))
                self.walk(child, (*stack, key))
                if len(self.requests) >= MAX_REQUESTS:
                    self.cutoff('HTTP_REQUEST_LIMIT', context, events[index + 1:])
                    return
            if event.kind != 'call':
                continue
            expr = call_expr(context, event)
            steps = chain(expr)
            if not steps or steps[-1].args is None:
                continue
            request = self.jvm(expr, steps)
            if request:
                site = steps[-1].site
                row = Request(request.method, request.destination, tuple(request.headers), request.headers_partial,
                              conditions(expr), site, context.callers, request.family, request.setup,
                              unique(request.possible_headers))
                identity = expr.source.path, event.details['start'], context.callers
                if identity not in self.seen:
                    self.requests.append(row)
                    self.seen.add(identity)
                    if self.diagnostics is not None:
                        self.diagnostics('HTTP_DISPATCH', context.source, event, row)
                if len(self.requests) >= MAX_REQUESTS:
                    self.cutoff('HTTP_REQUEST_LIMIT', context, events[index + 1:])
                    return
            elif helper := self.helper(expr, steps):
                self.walk(helper, (*stack, key))
                if len(self.requests) >= MAX_REQUESTS:
                    self.cutoff('HTTP_REQUEST_LIMIT', context, events[index + 1:])
                    return


def project(fragments, symbol, file, *, diagnostics):
    sources = []
    for path, first, raw in fragments:
        if SYNTAX['language'](path) in JVM:
            src = Source(path, raw, first)
            if not src.limits.intersection({'SOURCE_EVENT_LIMIT', 'SOURCE_NESTING_LIMIT'}):
                sources.append(src)
    identity = callable_identity(symbol)
    if entry := selected_callable(sources, identity, file, ()):
        src, signature = entry
        projection = Projection(sources, diagnostics)
        if (identity.owner or identity.package) and (src, signature.site.scope) not in projection.body_owners:
            projection.remember_owner(src, signature, (identity.owner, identity.package))
        projection.walk(Context(src, signature.site.scope))
        return projection.requests
    return []
