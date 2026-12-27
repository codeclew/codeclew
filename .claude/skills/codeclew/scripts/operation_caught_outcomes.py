"""Trace bounded local definitions to a return shared by a try body and its catch."""

from dataclasses import dataclass, field, replace
from itertools import islice
import json
import re


MAX_PATHS = 12
MAX_ROWS = 16
MAX_DEPTH = 3
MAX_BINDINGS = 6
MAX_OUTCOMES = 6
SCALAR = re.compile(r'''(?:null|None|undefined|true|false|True|False|[+-]?\d+(?:\.\d+)?|"[^"\\\n]*"|'[^'\\\n]*')''')
QUOTED_KEY = re.compile(r'''(?:"([^"\\\n]*)"|'([^'\\\n]*)')''')


def scalar(text):
    return bool(SCALAR.fullmatch(text) and not {'$', '{', '`'}.intersection(text))


@dataclass(frozen=True)
class Value:
    atom: str | None = None
    fields: dict | None = None
    sites: tuple = ()


@dataclass(frozen=True)
class Path:
    bindings: dict = field(default_factory=dict)
    guards: tuple = ()


class CaughtOutcomes:
    def __init__(self, projection, observable, word, index):
        self.p = projection
        self.structure = observable
        self.src = projection.src
        self.word = word
        self.index = index

    def local(self, scope, name):
        return self.structure.local(scope, name)

    def key(self, text):
        if match := QUOTED_KEY.fullmatch(text):
            return match[1] if match[1] is not None else match[2]
        if re.fullmatch(self.word, text):
            return text
        return None

    def field(self, expression):
        if (match := self.index.fullmatch(expression)) and match[2][0] in ('"', "'"):
            return match[1], self.key(match[2])
        if re.fullmatch(rf'{self.word}\s*\.\s*{self.word}', expression):
            return tuple(part.strip() for part in expression.split('.'))
        return None

    def pieces(self, start, stop):
        splits = [i for i in self.src.top(start, stop) if self.src.word(i) == ',']
        return [(low, high) for low, high in zip((start, *(i + 1 for i in splits)), (*splits, stop)) if low < high]

    def value(self, bindings, start, stop):
        text = self.src.raw(start, stop)
        if self.literal(text):
            return Value(atom=text)
        if text in bindings and (prior := bindings[text]).atom is not None:
            return prior
        if field := self.field(text):
            root, key = field
            if (value := bindings.get(root)) and value.fields is not None:
                return value.fields.get(key)
        if self.src.word(start) == '{' and self.src.pairs.get(start) == stop - 1:
            fields, keys = {}, set()
            for low, high in self.pieces(start + 1, stop - 1):
                colon = next((i for i in self.src.top(low, high) if self.src.word(i) == ':'), None)
                key = self.key(self.src.raw(low, colon)) if colon is not None else None
                spelling = self.src.raw(colon + 1, high) if colon is not None else ''
                if key is None or key in keys or key == '__proto__':
                    return None
                keys.add(key)
                if self.literal(spelling):
                    fields[key] = Value(atom=spelling)
            if len(keys) <= MAX_BINDINGS:
                return Value(fields=fields)
        return None

    def literal(self, text):
        return text in {'null', 'true', 'false'} or scalar(text)

    def with_site(self, value, site):
        if not value or not site:
            return None
        if value.fields is None:
            return replace(value, sites=(*value.sites[-2:], site))
        return Value(fields={key: self.with_site(item, site) for key, item in value.fields.items()}, sites=(site,))

    def invalidate(self, path, text):
        # An unknown call or assignment may change a mutable value it can reach.
        aggregate = [name for name, value in path.bindings.items() if value.fields is not None
                     and re.search(r'(?<![\w$])' + re.escape(name) + r'(?![\w$])', text)]
        if not aggregate:
            return path
        return replace(path, bindings={name: value for name, value in path.bindings.items() if name not in aggregate})

    def assign(self, path, row):
        scope, details = row.site.scope, row.details
        start, stop = details['start'], details['stop']
        operator = next((i for i in self.src.top(start, stop) if self.src.word(i) == details['operator']), None)
        target = details['target']
        if operator is None:
            return None
        value = self.value(path.bindings, operator + 1, stop) if details['operator'] == '=' else None
        binding = dict(path.bindings)
        site = self.p.at(row)
        if details['direct'] and self.local(scope, target):
            expression = self.src.raw(operator + 1, stop)
            if any(self.src.word(i) in {',', '(', ')', '['} for i in self.src.top(start, operator)):
                return None
            if value is None or value.fields is not None:
                binding = dict(self.invalidate(path, expression).bindings)
            if prior := self.with_site(value, site):
                binding[target] = prior
            else:
                binding.pop(target, None)
            return replace(path, bindings=binding)
        if field := self.field(target):
            root, key = field
            if (self.local(scope, root) and key != '__proto__'
                    and (aggregate := binding.get(root)) and aggregate.fields is not None):
                fields = dict(aggregate.fields)
                if value and value.atom is not None and (saved := self.with_site(value, site)):
                    fields[key] = saved
                else:
                    fields.pop(key, None)
                binding[root] = replace(aggregate, fields=fields)
                return replace(path, bindings=binding)
        return self.invalidate(path, self.src.raw(start, stop))

    def call_site(self, row):
        calls = self.p.called_during(row)
        if len(calls) == 1 and not calls[0].details.get('safe') and 'callee' not in calls[0].details:
            return self.structure.operation(calls[0], row)
        if row.kind not in {'assignment', 'opaque'}:
            return None
        start, stop = row.details['start'], row.details['stop']
        if row.kind == 'assignment':
            operator = next((i for i in self.src.top(start, stop) if self.src.word(i) == '='), None)
            if operator is None:
                return None
            start = operator + 1
        awaited = self.src.word(start) == 'await'
        operand = start + int(awaited)
        for call in self.p.calls.get((row.site.scope, row.details['start']), ()):
            if call.details['stop'] != stop or call.details.get('safe') or 'callee' in call.details:
                continue
            first, name, _, _ = self.p.call_parts(call)
            if first != operand or not self.selected_receiver(first, name - 1):
                continue
            if receiver := self.p.component(first, name - 1):
                stage = 'RECEIVER_LOOKUP_CALL_OR_REJECTION' if awaited else 'RECEIVER_LOOKUP_OR_CALL'
                return self.p.component(start, stop, failure=stage, receiver=receiver)
        return None

    def selected_receiver(self, start, stop):
        if not re.fullmatch(self.word, self.src.word(start)):
            return False
        indexed = False
        at = start + 1
        while at < stop:
            token = self.src.word(at)
            if token == '.' and at + 1 < stop and re.fullmatch(self.word, self.src.word(at + 1)):
                at += 2
            elif token == '[' and (end := self.src.pairs.get(at, stop)) < stop and (
                    self.literal(self.src.raw(at + 1, end)) or re.fullmatch(self.word, self.src.raw(at + 1, end))):
                indexed = True
                at = end + 1
            else:
                return False
        return indexed

    def walk(self, scope, rows, paths, failures=None, depth=0):
        if rows and (len(rows) > MAX_ROWS or depth >= MAX_DEPTH):
            self.p.scan_limits['CAUGHT_VALUE_PATH_LIMIT'].add(rows[0].details['start'])
            return []
        for row in rows:
            next_paths = []
            for path in paths:
                if row.kind == 'branch' and row.details['keyword'] == 'if':
                    # Reject unmodeled effects in a predicate and elif chains.
                    if any(call.details['start'] < row.details['stop'] for call in
                           self.p.calls.get((scope, row.details['start'] + 1), ())):
                        continue
                    for index, block in enumerate(row.details['armBlocks']):
                        if not block and row.details['arms'][index]:
                            continue
                        if guard := self.p.at(row, predicate=row.name, when=index == 0):
                            guarded = replace(path, guards=(*path.guards, guard))
                            next_paths.extend(self.walk(scope, self.p.blocks.get((scope, block), ()),
                                                        [guarded], failures, depth + 1))
                elif row.kind in ('assignment', 'call', 'opaque'):
                    operation = self.call_site(row)
                    if row.kind == 'opaque' and not operation:
                        if row.name in {'pass', 'global', 'nonlocal'}:
                            next_paths.append(path)
                        continue
                    text = row.details.get('value', '') if row.kind == 'assignment' else row.site.text
                    invokes = operation or row.kind == 'call' or self.p.calls.get((scope, row.details['start']))
                    before = self.invalidate(path, text) if invokes else path
                    if operation and failures is not None and len(failures) < MAX_PATHS:
                        failures.append((operation, before))
                    elif operation and failures is not None:
                        self.p.scan_limits['CAUGHT_VALUE_PATH_LIMIT'].add(row.details['start'])
                    if row.kind in {'call', 'opaque'}:
                        next_paths.append(before)
                    elif assigned := self.assign(before, row):
                        next_paths.append(assigned)
                elif row.kind == 'binding':
                    next_paths.append(path)
                # Other statements do not prove a path that reaches the shared return.
            if len(next_paths) > MAX_PATHS:
                self.p.scan_limits['CAUGHT_VALUE_PATH_LIMIT'].add(row.details['start'])
            paths = next_paths[:MAX_PATHS]
            if not paths:
                break
        return paths

    def returned_operands(self, returned):
        start = returned.details['start'] + 1
        stop = returned.details['stop']
        if self.src.word(start) == '(' and self.src.pairs.get(start) == stop - 1:
            start, stop = start + 1, stop - 1
        if self.src.word(start) == '{' and self.src.pairs.get(start) == stop - 1:
            for low, high in self.pieces(start + 1, stop - 1):
                colon = next((i for i in self.src.top(low, high) if self.src.word(i) == ':'), None)
                yield self.src.raw(colon + 1 if colon is not None else low, high)
        else:
            for call in self.src.calls_by_callable[returned.site.scope]:
                if call.details['stop'] != stop or 'callee' in call.details:
                    continue
                first, _, _, args = self.p.call_parts(call)
                if first != start + int(self.src.word(start) == 'new'):
                    continue
                for low, high in args:
                    equals = low + 1 if self.src.word(low + 1) == '=' else None
                    yield self.src.raw(equals + 1 if equals is not None else low, high)
                return
            for low, high in self.pieces(start, stop):
                yield self.src.raw(low, high)

    def result(self, path, returned):
        output = []
        for expression in self.returned_operands(returned):
            if current := path.bindings.get(expression):
                if current.atom is not None:
                    output.append({'expression': expression, 'value': current.atom, 'definitions': list(current.sites)})
                else:
                    output.extend({'expression': f'{expression}[{json.dumps(key)}]', 'value': item.atom,
                                   'definitions': list(item.sites)} for key, item in current.fields.items())
            elif (field := self.field(expression)) and (current := path.bindings.get(field[0])) and current.fields:
                if item := current.fields.get(field[1]):
                    output.append({'expression': expression, 'value': item.atom, 'definitions': list(item.sites)})
        return {part['expression']: part for part in output if part['definitions']}

    def handlers(self, scope, guarded):
        for handler, block in zip(guarded.details['handlers'], guarded.details['handlerBlocks']):
            kind, _, line, _, _ = handler
            end = block[0] - int(self.src.word(block[0] - 1) == '{')
            start = next((i for i in range(end - 1, guarded.details['tryBody'][1] - 1, -1)
                          if self.src.word(i) == kind and self.src.tokens[i].line == line), None)
            if start is not None and (part := self.p.component(start, end)):
                yield kind, part, self.p.blocks.get((scope, block), ())

    def pair(self, normals, caught, returned):
        catch_values = self.result(caught, returned)
        premises = {(guard['site']['startLine'], guard['site']['column']): guard['when'] for guard in caught.guards}
        for normal in normals:
            if any(premises.get((guard['site']['startLine'], guard['site']['column']), guard['when']) != guard['when']
                   for guard in normal.guards):
                continue
            normal_values = self.result(normal, returned)
            differences = [(catch_values[name], normal_values[name]) for name in catch_values.keys() & normal_values.keys()
                           if catch_values[name]['value'] != normal_values[name]['value']]
            if differences:
                yield normal, sorted(differences, key=lambda pair: pair[0]['expression'])[:MAX_BINDINGS]

    def facts(self, scope):
        routine = self.p.routines[scope]
        root = self.structure.body_block(routine)
        rows = self.p.blocks.get((scope, root), ())
        if any(event.site.scope[:len(scope)] == scope and len(event.site.scope) > len(scope) for event in self.src.events):
            return
        returns = [row for row in self.p.blocks.get((scope, root), ()) if row.kind == 'exit' and row.name == 'return']
        if len(returns) != 1:
            return
        returned, = returns
        return_site = self.p.at(returned)
        if not return_site:
            return
        emitted = 0
        for index, guarded in enumerate(islice(rows, MAX_ROWS)):
            if guarded.kind != 'try' or guarded.details['start'] >= returned.details['start']:
                continue
            handlers = list(self.handlers(scope, guarded))
            if len(handlers) != len(guarded.details['handlers']) or any(
                    kind == 'finally' and any(row.kind != 'opaque' or row.name != 'pass' for row in block)
                    for kind, _, block in handlers):
                continue
            prefix = self.walk(scope, rows[:index], [Path()])
            suffix = [row for row in rows[index + 1:] if row.details['start'] < returned.details['start']]
            failures = []
            normals = self.walk(scope, self.p.blocks.get((scope, guarded.details['tryBody']), ()), prefix, failures)
            for kind, _, block in handlers:
                if kind == 'else':
                    normals = self.walk(scope, block, normals)
            normals = self.walk(scope, suffix, normals)
            for kind, header, block in handlers:
                if kind not in {'except', 'catch'}:
                    continue
                for call, failed in failures:
                    catches = self.walk(scope, block, [failed])
                    for caught in self.walk(scope, suffix, catches):
                        for normal, differences in self.pair(normals, caught, returned):
                            conditional = {
                                'caught': list(caught.guards), 'normal': list(normal.guards),
                            }
                            yield {'kind': 'CAUGHT_FAILURE_RETURN_VALUES', 'call': call, 'handler': header,
                                   'returned': return_site, 'conditions': conditional,
                                   'caughtValues': [pair[0] for pair in differences],
                                   'normalValues': [pair[1] for pair in differences]}
                            emitted += 1
                            if emitted == MAX_OUTCOMES:
                                self.p.scan_limits['CAUGHT_VALUE_PATH_LIMIT'].add(guarded.details['start'])
                                return
