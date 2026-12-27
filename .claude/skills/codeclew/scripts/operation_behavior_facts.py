"""Project source-backed validation and state around potentially failing steps."""

from bisect import bisect_left
from collections import Counter, defaultdict
from pathlib import Path
import re
import runpy


HERE = Path(__file__).resolve().parent
GAPS = runpy.run_path(str(HERE / 'operation_call_gaps.py'))
SOURCE, PROFILES, SYNTAX = (GAPS[name] for name in ('HTTP_SOURCE', 'PROFILES', 'SYNTAX'))
KOTLIN_GUARDS = runpy.run_path(str(HERE / 'prepared_facts/clew_prepared_kotlin_hard_exits.py'))
OBSERVABLE = runpy.run_path(str(HERE / 'operation_observable_state.py'))
CAUGHT = runpy.run_path(str(HERE / 'operation_caught_outcomes.py'))
PERSISTENT = runpy.run_path(str(HERE / 'operation_persistent_state.py'))
CITATIONS = runpy.run_path(str(HERE / 'operation_behavior_citations.py'))
SCHEMA = 'codeclew-operation-behavior-facts/1.0'
MAX_FACTS = 48
MAX_BYTES = 48 * 1024
MAX_COMPONENT_LINES = 6
KOTLIN = SOURCE['KOTLIN']
LANGUAGES = KOTLIN | {'.java'}
EXITS = {'return', 'throw', 'raise', 'break', 'continue'}
COMPARISONS = {'<', '<=', '>', '>=', '==', '===', '!=', '!==', 'is', 'in', 'instanceof'}
TYPED_SELECTOR = re.compile(r'(to|as|get)(?:U?Int(?:32|64)?|U?Long|Byte|Short|Double|Float|Number|Decimal|Boolean|String)(?:OrNull)?')
SCAN_STATEMENTS = 8
WORD = SYNTAX['WORD']
MEMBER = re.compile(rf'{WORD}(?:\s*\.\s*{WORD})*')
INDEX = re.compile(rf'({MEMBER.pattern})\s*\[\s*({WORD}|\d+|"[^"\\\n]*"|\'[^\'\\\n]*\')\s*\]')


class BehaviorSource(GAPS['InventorySource']):
    def __init__(self, path, text, first):
        self.dropped, self.unsurveyed = set(), set()
        SOURCE['Source'].__init__(self, path, text, first)


class Projection:
    def __init__(self, src, citations, scopes):
        self.src = src
        self.citations = citations
        self.lines = src.text.split('\n')
        self.byte_lines = [line.encode() for line in self.lines]
        self.routines = {row.site.scope: row for row in src.callables if row.site.scope in scopes}
        self.owner = dict(self.routines)
        self.callbacks = {src.tokens[row.details['start']].start: row for row in src.events if row.kind == 'http-callback'}
        self.blocks, self.operands, self.calls = defaultdict(list), {}, defaultdict(list)
        self.call_positions, self.call_rows, self.decisions = defaultdict(list), defaultdict(list), {}
        self.assignment_positions, self.assignment_rows = defaultdict(list), defaultdict(list)
        self.handlers, self.scan_limits = defaultdict(list), defaultdict(set)
        for row in sorted(src.events, key=lambda event: event.details['start']):
            scope, details = row.site.scope, row.details
            if scope not in self.owner:
                outer = SOURCE['current_callable'](scope)
                if outer not in self.routines or any(kind != 'callback' for kind, _, _ in scope[len(outer):]):
                    continue
                if any(offset not in self.callbacks for _, _, offset in scope[len(outer):]):
                    continue
                self.owner[scope] = self.routines[outer]
            block = scope, details['block']
            if row.kind == 'call':
                if 'statementStart' not in details:
                    continue
                self.calls[scope, details['statementStart']].append(row)
                self.call_positions[scope].append(details['start'])
                self.call_rows[scope].append(row)
                if details.get('wholeOperand'):
                    self.operands[scope, details['statementStart']] = row
                if not details['wholeStatement']:
                    continue
            if row.kind in ('assignment', 'binding', 'branch', 'selection', 'exit', 'try', 'call', 'opaque', 'http-loop'):
                self.blocks[block].append(row)
            if row.kind == 'assignment':
                self.assignment_positions[scope].append(details['start'])
                self.assignment_rows[scope].append(row)
            if row.kind == 'try':
                self.handlers[scope].append(row)
            if row.kind == 'branch':
                self.decisions[scope, row.name, row.site.lines[0]] = row
        for key, rows in self.blocks.items():
            ordered = []
            for row in rows:
                if (ordered and ordered[-1].kind == 'assignment'
                        and ordered[-1].details['start'] < row.details['start'] < ordered[-1].details['stop']):
                    continue
                ordered.append(row)
            self.blocks[key] = ordered

    def ts(self, start, stop):
        return tuple(self.src.word(i) for i in range(start, stop))

    def component(self, start, stop, **values):
        if start is None or start >= stop:
            return None
        site = self.src.sites(start, stop, (), ())
        first, last = site.lines
        if last - first >= MAX_COMPONENT_LINES or '…' in site.text:
            self.scan_limits['COMPONENT_TEXT_LIMIT'].add(start)
            return None
        end_column = self.src.tokens[stop - 1].end - self.src.offsets[last - self.src.first] + 1
        column = site.column + 1
        cites = self.byte_cites(first, last, len(self.lines[first - self.src.first][:column - 1].encode()),
                               len(self.lines[last - self.src.first][:end_column - 1].encode()))
        return {**values, 'text': site.text, 'site': {'startLine': first, 'endLine': last, 'column': column,
                                                    **({'endColumn': end_column, 'cites': cites} if cites else {})}}

    def byte_cites(self, first, last, start_byte, end_byte):
        lines = self.byte_lines[first - self.src.first:last - self.src.first + 1]
        return self.citations.cites(self.src.path, first, lines, start_byte, end_byte)

    def at(self, event, **values):
        return self.component(event.details['start'], event.details['stop'], **values)

    def receiver_start(self, end):
        """Find the retained root of a simple member, index, or invocation chain."""
        start = end
        for _ in range(24):
            previous = start - 1
            token = self.src.word(previous)
            if token == ']' and previous in self.src.reverse:
                start = self.src.reverse[previous]
                continue
            if token == ')' and previous in self.src.reverse:
                opening = self.src.reverse[previous]
                if opening == 0 or self.src.tokens[opening - 1].kind != 'word':
                    break
                previous = opening - 1
            elif previous < 0 or self.src.tokens[previous].kind != 'word':
                break
            start = previous
            if self.src.word(start - 1) not in ('.', '?.'):
                break
            start -= 1
        return start

    def call_parts(self, call):
        close = call.details['stop'] - 1
        opening = self.src.reverse[close]
        callee = start = opening - 1
        if self.src.word(callee - 1) in ('.', '?.'):
            start = self.receiver_start(callee - 1)
        separators = [i for i in self.src.top(opening + 1, close) if self.src.word(i) == ',']
        parts = list(zip((opening + 1, *(i + 1 for i in separators)), (*separators, close))) if opening + 1 < close else []
        return start, callee, close + 1, parts

    def chain_input(self, start, stop):
        """Keep the field or subscript before the first transformation call."""
        for i in self.src.top(start, stop):
            if self.src.word(i) == '(' and i >= start + 2 and self.src.word(i - 2) in ('.', '?.'):
                return start, i - 2
        return start, stop

    def null_guards(self, start, stop):
        guards = []
        for index in self.src.top(start, stop):
            if self.src.word(index) != '?.':
                continue
            if site := self.component(start, index, when='NON_NULL'):
                guards.append(site)
        return guards

    def visible_binding(self, scope, name, offset):
        # Prefer the nearest lexical declaration. The operation has no source
        # outside its retained routine on which to base a binding identity.
        rows = [row for row in self.src.bindings.get((scope, name), ()) if row.details['start'] < offset
                and (row.kind == 'parameter' or row.details.get('declared') or row.kind == 'binding')
                and (row.kind == 'parameter' or row.details['block'][0] <= offset < row.details['block'][1])]
        return rows[-1] if rows else None

    def conversion(self, call):
        if call.name == '(indirect)' or 'callee' in call.details:
            return None
        start, callee, end, args = self.call_parts(call)
        if start < callee and (self.src.tokens[start].kind != 'word' or self.src.word(start - 1) in ('.', '?.', '::')):
            return None
        receiver = ''.join(self.ts(start, callee - 1)) if start < callee else ''
        language, name = self.src.language, call.name
        known = None
        shape = 'CONVERSION_CALL'
        if language in KOTLIN and receiver and name in {
                'toInt', 'toIntOrNull', 'toLong', 'toLongOrNull', 'toDouble', 'toDoubleOrNull',
                'toFloat', 'toFloatOrNull', 'toBooleanStrict', 'toBooleanStrictOrNull', 'toUInt', 'toUIntOrNull'}:
            operand = self.chain_input(start, callee - 1)
            known = f'kotlin.text.{name}'
        elif language in KOTLIN | {'.java'} and args and (receiver.removeprefix('java.lang.'), name) in {
                ('Integer', 'parseInt'), ('Integer', 'parseUnsignedInt'), ('Long', 'parseLong'),
                ('Long', 'parseUnsignedLong'), ('Float', 'parseFloat'), ('Double', 'parseDouble'),
                ('Short', 'parseShort'), ('Byte', 'parseByte')}:
            operand, known = args[0], f'java.lang.{receiver.removeprefix("java.lang.")}.{name}'
        elif receiver and (selector := TYPED_SELECTOR.fullmatch(name)) and language in LANGUAGES:
            verb = selector[1]
            shape = 'TYPED_SELECTOR_CALL'
            operand = self.chain_input(start, callee - 1)
            if verb == 'get':
                if len(args) != 1 or not INDEX.fullmatch(f'input[{self.src.raw(*args[0])}]'):
                    return None
                shape = 'TYPED_ACCESSOR_CALL'
            elif args:
                return None
        else:
            return None
        root = self.src.word(start)
        if known and known.startswith('kotlin.text.') and any(
                row.name == name for row in self.src.callables):
            return None
        if known and known.startswith('java.lang.') and (
                self.visible_binding(call.site.scope, root, start) or root in self.src.type_names
                or any(row.name == root for row in self.src.callables)
                or root in self.src.imports and not known.startswith(self.src.imports[root] + '.')):
            return None
        options = {'shape': shape, 'authority': 'SOURCE_CALL_SHAPE'}
        if guards := self.null_guards(start, end):
            options['shortCircuit'] = guards
        invocation = self.component(start, end, **options)
        origin, default = self.input_parts(*operand)
        if shape == 'TYPED_ACCESSOR_CALL' and origin:
            if not (key := self.component(*args[0])):
                return None
            origin['key'] = key
            if operand[1] != callee - 1 and (actual_receiver := self.component(start, callee - 1)):
                origin['receiver'] = actual_receiver
        if not invocation or not origin:
            return None
        return start, end, origin, invocation, default

    def input_parts(self, start, end):
        # Record an explicit value alternative wherever the language gives this
        # operator a null/nullish meaning. Do not equate null with parse failure.
        operator = '?:' if self.src.language in KOTLIN else None
        split = next((i for i in self.src.top(start, end) if self.src.word(i) == operator), None)
        if split is not None:
            return self.component(start, split), self.component(split, end, when='NULL')
        return self.component(start, end), None

    def previous_conversion(self, rows, position, scope, part):
        if len(part) != 1 or not re.fullmatch(WORD, part[0]):
            return None
        name = part[0]
        for index in range(position - 1, max(-1, position - 9), -1):
            row = rows[index]
            # Each guard and write is scoped to its exact block. Do not carry a
            # value past an unmodeled call, conditional, or possible reassignment.
            if row.kind != 'assignment' or row.details['operator'] != '=' or not row.details['direct']:
                return None
            if row.name != name:
                if self.calls.get((scope, row.details['start'])):
                    return None
                continue
            if self.visible_binding(scope, name, row.details['stop']) is None:
                return None
            value = next((i + 1 for i in self.src.top(row.details['start'], row.details['stop'])
                          if self.src.word(i) == '='), None)
            stop = row.details['stop']
            while value is not None and self.src.word(value) == '(' and self.src.pairs.get(value) == stop - 1:
                value, stop = value + 1, stop - 1
            for call in self.calls.get((scope, row.details['start']), ()):
                found = self.conversion(call)
                if found is None:
                    continue
                start, end, origin, invocation, default = found
                if start != value:
                    continue
                binder = self.input_origin(origin, scope, rows[index - 1] if index else None)
                if end != stop:
                    _, fallback = self.input_parts(start, stop)
                    if not fallback or self.src.word(end) not in ('?:', '??'):
                        continue
                    fallback['appliesTo'] = 'CONVERTED_VALUE'
                    return origin, invocation, default, fallback, binder
                return origin, invocation, default, None, binder
            return None
        return None

    def input_origin(self, origin, scope, row):
        if not (row and row.kind == 'assignment' and row.details['operator'] == '=' and row.details['direct']
                and row.details['target'] == origin['text']):
            return None
        value = row.details['value']
        if re.fullmatch(WORD, value) or not (MEMBER.fullmatch(value) or INDEX.fullmatch(value)):
            return None
        return self.at(row)

    def predicate_operands(self, start, stop):
        while self.src.word(start) == '(' and self.src.pairs.get(start) == stop - 1:
            start, stop = start + 1, stop - 1
        top = list(self.src.top(start, stop))
        logical = [i for i in top if self.src.word(i) in ('&&', '||', 'and', 'or')]
        if logical:
            for low, high in zip((start, *(i + 1 for i in logical)), (*logical, stop)):
                yield from self.predicate_operands(low, high)
            return
        comparisons = [i for i in top if self.src.word(i) in COMPARISONS]
        if len(comparisons) == 1:
            pivot = comparisons[0]
            yield start, pivot
            yield pivot + 1, stop
        elif not comparisons:
            if self.src.word(start) in ('!', 'not'):
                start += 1
            if start + 1 == stop and self.src.tokens[start].kind == 'word':
                yield start, stop
            opening = next((i for i in self.src.top(start, stop) if self.src.word(i) == '('), None)
            if opening is not None and self.src.pairs.get(opening) == stop - 1 and self.src.word(opening - 1) in {
                    'isNaN', 'isFinite', 'isInteger', 'isNull', 'nonNull'}:
                yield (start, opening - 2) if opening == stop - 2 and self.src.word(opening - 2) == '.' else (opening + 1, stop - 1)

    def condition(self, row, rows, position):
        details, scope = row.details, row.site.scope
        start, stop = details['start'] + 1, details['stop']
        if self.src.word(stop - 1) == ':':
            stop -= 1
        consequence = []
        for holds, block in zip((True, False), details['armBlocks']):
            actions = self.blocks.get((scope, block), ())
            for index, action in enumerate(actions):
                if index == 4:
                    self.scan_limits['BRANCH_ACTION_LIMIT'].add(action.details['start'])
                    break
                if action.kind not in ('assignment', 'call', 'exit'):
                    break
                kind = action.name.upper() if action.kind == 'exit' and action.name in EXITS else action.kind.upper()
                if part := self.at(action, when=holds, kind=kind):
                    consequence.append(part)
                if action.kind == 'exit':
                    break
        calls = self.calls.get((scope, details['start'] + 1), ())
        yield from self.validation(scope, rows, position, start, stop, calls, consequence)

    def kotlin_guard(self, row, rows, position):
        if row.name not in ('require', 'check') or row.details['safe']:
            return
        scope = row.site.scope
        start, _, stop, args = self.call_parts(row)
        qualified = self.src.word(start) == 'kotlin'
        if (row.details['receiver'] not in ('', 'kotlin') or not 1 <= len(args) <= 2):
            return
        name = row.name
        root = 'kotlin' if qualified else name
        if (self.visible_binding(scope, root, start) or root in self.src.type_names
                or any(candidate.name == root for candidate in self.src.callables)
                or self.src.imports.get(root, f'kotlin.{root}') != f'kotlin.{root}'
                or re.search(r'(?m)^\s*import\s+[^\n]+\s+as\s+' + re.escape(root) + r'\b', self.src.text)):
            return
        verified = (qualified or self.src.imports.get(name) == f'kotlin.{name}') and len(args) == 1
        if self.src.word(stop) == '{':
            verified = False
        guard = self.component(start, stop, authority='SOURCE_CALL_SHAPE')
        if not guard:
            return
        consequence = [{**guard, 'when': False, 'kind': 'THROW', 'exception': KOTLIN_GUARDS['EXCEPTIONS'][name]}] if verified else []
        low, high = args[0]
        if self.ts(low, low + 2) == ('value', '='):
            low += 2
        yield from self.validation(scope, rows, position, low, high,
                                   self.calls.get((scope, row.details['statementStart']), ()), consequence, guard=guard)

    def validation(self, scope, rows, position, start, stop, calls, consequence, *, guard=None):
        predicate = self.component(start, stop)
        if not predicate:
            return
        for low, high in self.predicate_operands(start, stop):
            while low < high and self.src.word(low) == '(' and self.src.pairs.get(low) == high - 1:
                low, high = low + 1, high - 1
            result = self.previous_conversion(rows, position, scope, self.ts(low, high))
            if result is None:
                for call in calls:
                    if (found := self.conversion(call)) and found[:2] == (low, high):
                        binder = self.input_origin(found[2], scope, rows[position - 1] if position else None)
                        result = (*found[2:], None, binder)
                        break
            if result is None:
                continue
            origin, invocation, default, fallback, binder = result
            yield {'kind': 'VALIDATION_WITH_CONVERSION', 'input': origin, 'conversion': invocation,
                   'predicate': predicate, 'checkedOperand': self.src.raw(low, high),
                   **({'guard': guard} if guard else {}), **({'inputOrigin': binder} if binder else {}),
                   **({'inputFallback': default} if default else {}), **({'resultFallback': fallback} if fallback else {}),
                   'consequences': consequence,
                   'unknowns': [*(['CONVERSION_RUNTIME_BEHAVIOR'] if 'onInvalidInput' not in invocation else []),
                                *([] if consequence else ['GUARD_CONSEQUENCE' if guard else 'BRANCH_CONSEQUENCE'])]}

    def write(self, row):
        details, scope = row.details, row.site.scope
        start, stop = details['start'], details['stop']
        if row.kind == 'assignment' and details['operator'] == '=' and details['value']:
            left = next(i for i in self.src.top(start, stop) if self.src.word(i) == '=')
            if details['direct']:
                words = self.ts(start, left)
                if any(word in words for word in ('[', ']', '(', ')', ',', '{', '}')):
                    return None
                name = row.name
                binding = self.visible_binding(scope, name, start)
                if not details['declared'] and not binding:
                    members = [item for item in self.src.bindings.get((scope[:-1], name), ())
                               if item.kind == 'assignment' and item.details['declared'] or item.kind in ('field', 'constructor-property')]
                    if len(members) != 1 or not scope[:-1]:
                        return None
                    identity = ('MEMBER', 'this.' + name)
                else:
                    identity = ('BINDING', name, binding.details['start'] if binding else start)
            else:
                name = details['target']
                if self.src.raw(start, left) != name:
                    return None
                if key := INDEX.fullmatch(name):
                    receiver, index = key.groups()
                    identity = ('INDEXED_SLOT', re.sub(r'\s+', '', receiver), index)
                elif MEMBER.fullmatch(name):
                    identity = ('MEMBER', re.sub(r'\s+', '', name))
                else:
                    return None
            part = self.at(row, stage='ASSIGNMENT_IF_COMPLETED')
        else:
            return None
        return (identity, name, part) if part else None

    @staticmethod
    def rebinds_address(assigned, storage):
        if storage[0] == 'BINDING':
            return False
        receiver = storage[1] if storage[0] == 'INDEXED_SLOT' else storage[1].rpartition('.')[0]
        if storage[0] == 'INDEXED_SLOT' and storage[2] == assigned:
            return True
        return receiver == assigned or receiver.startswith(assigned + '.')

    def independent(self, row, storage):
        if row.kind != 'assignment' or not row.details['direct'] or row.details['operator'] != '=':
            return False
        assigned = self.write(row)
        if not assigned or assigned[0][0] != 'BINDING' or assigned[0] == storage:
            return False
        if self.rebinds_address(row.details['target'], storage):
            return False
        value = row.details['value']
        tokens, error = SYNTAX['lex'](value, 1, [0], False)
        return (not error and len(tokens) == 1 and (tokens[0].kind in ('number', 'string')
                and (tokens[0].kind != 'string' or not any(marker in value for marker in ('$', '`', '{')))
                or value in SYNTAX['LITERAL_WORDS']))

    def called_during(self, row):
        scope, details = row.site.scope, row.details
        if row.kind == 'call':
            return (row,)
        if row.kind != 'assignment':
            return ()
        start, stop = details['start'], details['stop']
        if direct := self.operands.get((scope, start)):
            return (direct,)
        value = next((i + 1 for i in self.src.top(start, stop) if self.src.word(i) == '='), stop)
        if value == stop or not (details['choices'] or any(
                self.src.word(i) in ('?.', '?:', '??') for i in self.src.top(value, stop))):
            return ()
        # A handler within the expression may recover and still supply a value.
        if any(self.src.word(i) in ('try', 'catch', 'except', 'finally') for i in range(value, stop)):
            return ()
        positions = self.call_positions[scope]
        low, high = bisect_left(positions, value), bisect_left(positions, stop)
        if high - low > 4:
            self.scan_limits['CONDITIONAL_OPERAND_LIMIT'].add(start)
        return tuple(self.call_rows[scope][low:min(high, low + 4)])

    def call_condition(self, call, step, start, stop):
        conditions = self.null_guards(start, stop)
        for predicate, holds, line in call.site.premises:
            if (predicate, holds, line) in step.site.premises:
                continue
            branch = self.decisions.get((call.site.scope, predicate, line))
            site = self.at(branch) if branch else self.at(step)
            if site:
                conditions.append({'text': predicate, 'when': holds if holds is not None else 'HOLDS', 'site': site['site']})
        return conditions

    def writes_storage_or_address(self, step, storage, *, exclude):
        scope, details = step.site.scope, step.details
        positions = self.assignment_positions[scope]
        low, high = bisect_left(positions, details['start']), bisect_left(positions, details['stop'])
        for assigned in self.assignment_rows[scope][low + int(exclude):high]:
            target = re.sub(r'\s+', '', assigned.details['target'])
            if self.rebinds_address(target, storage):
                return True
            if (write := self.write(assigned)) and write[0] == storage:
                return True
        return False

    def interrupted(self, earlier, step, call, later, crossed, *, partial=False):
        before, after = self.write(earlier), self.write(later)
        scope = step.site.scope
        if not before or not after or before[0] != after[0] or later.details.get('declared'):
            return
        if step is not later and (written := self.write(step)) and written[0] == before[0]:
            return
        if step.kind == 'assignment' and self.writes_storage_or_address(step, before[0], exclude=step is later):
            return
        if step.site.premises != later.site.premises or not set(step.site.premises) <= set(call.site.premises):
            return
        if call.name == '(indirect)' or 'callee' in call.details:
            return
        start, callee, stop, _ = self.call_parts(call)
        if start < callee and self.src.tokens[start].kind != 'word':
            return
        awaited = self.src.word(start - 1) == 'await'
        conditions = self.call_condition(call, step, start, stop)
        if call.details['safe'] and not conditions:
            return
        if not (operation := self.component(start - int(awaited), stop,
                                            failure='THROW_OR_AWAIT_REJECTION' if awaited else 'THROW_IF_PROPAGATED',
                                            **({'conditions': conditions} if conditions else {}))):
            return
        handlers = []
        for guarded in reversed(self.handlers[scope]):
            low, high = guarded.details['tryBody']
            if not low <= start < high:
                continue
            for handler, block in zip(guarded.details['handlers'], guarded.details['handlerBlocks']):
                kind, _, _, _, _ = handler
                if kind not in ('catch', 'except', 'finally'):
                    continue
                header_end = block[0] - 1 if self.src.word(block[0] - 1) == '{' else block[0]
                header = next((i for i in range(header_end - 1, high - 1, -1) if self.src.word(i) == kind), None)
                if site := self.component(header, header_end, kind=kind.upper()):
                    rows = self.blocks.get((scope, block), ())
                    if rows and (action := rows[0]).kind in ('assignment', 'call', 'exit') and (part := self.at(action)):
                        written = self.write(action)
                        site['firstAction'] = {**part, **({'writesSameSourceSlot': True, 'stage': written[2]['stage']}
                                                          if written and written[0] == before[0] else {})}
                    handlers.append(site)
                    if len(handlers) == 4:
                        break
            if len(handlers) == 4:
                break
        kind = before[0][0]
        crossed = tuple(crossed)
        lexical_value = (step.kind == 'assignment' and step is not later and step.details['direct']
                         and later.kind == 'assignment' and later.details['value'] == step.name
                         and all(row.name != step.name for row in crossed)
                         and self.visible_binding(scope, step.name, later.details['start']))
        value = self.at(step, binding=step.name) if lexical_value else None
        return {'kind': 'STATE_AROUND_FAILURE', 'storage': {'expression': before[1], 'kind': kind,
                                                            'identity': 'LEXICAL_BINDING' if kind == 'BINDING' else 'MATCHING_SOURCE_SLOT'},
                ('earlierCandidate' if partial else 'earlierWrite'): before[2], 'potentiallyFailingStep': operation,
                **({'coverage': 'PARTIAL'} if partial else {}),
                'normalReplacement': {**after[2], 'when': 'STEP_AND_INTERVENING_EVALUATION_COMPLETE'},
                **({'intervening': [part for row in crossed if (part := self.at(row))]} if crossed else {}),
                **({'replacementInput': value} if value else {}),
                'failurePath': {'skips': 'normalReplacement', 'when': 'FAILURE_INTERRUPTS_BEFORE_REPLACEMENT',
                                'handlers': handlers},
                'unknowns': ['FAILURE_OCCURRED', 'STATE_AFTER_INTERRUPTION', 'DURABLE_COMMIT',
                             *(['EARLIER_WRITE_PATH'] if partial else []),
                             *([] if handlers else ['HANDLER_OR_CLEANUP']),
                             *([] if kind == 'BINDING' else ['RECEIVER_KEY_IDENTITY_AT_RUNTIME'])]}

    def preceding_state(self, rows, position, *, start_of_protected_body=0):
        later = rows[position]
        after = self.write(later)
        if not after or later.details.get('declared'):
            return
        calls = self.called_during(later) if later.kind == 'assignment' else ()
        selected = (later, calls) if calls else None
        crossed = []
        partial = False
        cutoff = max(-1, position - SCAN_STATEMENTS - 1)
        for index in range(position - 1, cutoff, -1):
            row = rows[index]
            prior = self.write(row)
            if prior and prior[0] == after[0]:
                if selected:
                    step, calls = selected
                    for call in calls:
                        if fact := self.interrupted(row, step, call, later, reversed(crossed), partial=partial):
                            yield fact
                return
            if self.independent(row, after[0]):
                if not partial:
                    crossed.append(row)
                continue
            if index < start_of_protected_body:
                return
            if selected:
                # An opaque call may mutate or rebind reachable state. The
                # later interruption can still bypass the local replacement.
                if row.kind == 'call':
                    partial = True
                    continue
                return
            if calls := self.called_during(row):
                selected = (row, calls)
            else:
                return
        if selected and cutoff >= 0:
            self.scan_limits['STATE_ORDER_WINDOW_LIMIT'].add(later.details['start'])

    def local_state(self, scope, storage):
        if storage['kind'] == 'BINDING':
            return True
        root = re.match(WORD, storage['expression'])
        if not root:
            return False
        name = root[0]
        while scope:
            for row in self.src.bindings.get((scope, name), ()):
                if row.kind == 'binding' or row.kind == 'assignment' and row.details['direct'] and row.details['declared']:
                    return True
                if row.kind == 'parameter':
                    return False
            if scope[-1][0] != 'callback':
                break
            scope = scope[:-1]
        return False

    def callback_context(self, scope):
        rows = []
        # A declaration inside a callback owns its body independently of the
        # callback that declares it. Only descend into this callable's callbacks.
        routine = self.owner[scope]
        for kind, _, offset in scope[len(routine.site.scope):]:
            if kind != 'callback':
                continue
            event = self.callbacks[offset]
            if part := self.at(event, when='IF_CALLBACK_INVOKED', invocation=event.name):
                rows.append(part)
        return {'callbackContext': rows} if rows else {}

    def facts(self):
        for (scope, block), rows in self.blocks.items():
            routine = self.owner[scope]
            callback = self.callback_context(scope)
            for i, row in enumerate(rows):
                if row.kind == 'branch' and row.details['keyword'] in ('if', 'elif'):
                    for fact in self.condition(row, rows, i):
                        yield routine, {**fact, **callback}
                elif row.kind == 'call' and self.src.language in KOTLIN:
                    for fact in self.kotlin_guard(row, rows, i):
                        yield routine, {**fact, **callback}
                if row.kind == 'exit':
                    break
                for fact in self.preceding_state(rows, i):
                    if not self.local_state(scope, fact['storage']):
                        yield routine, {**fact, **callback}
                if i and row.kind == 'try':
                    prefix = rows[max(0, i - SCAN_STATEMENTS):i]
                    nested = self.blocks.get((scope, row.details['tryBody']), ())[:SCAN_STATEMENTS]
                    route = [*prefix, *nested]
                    for pos in range(len(prefix), len(route)):
                        for fact in self.preceding_state(route, pos, start_of_protected_body=len(prefix)):
                            if not self.local_state(scope, fact['storage']):
                                yield routine, {**fact, **callback}


def location(part):
    site = part['site']
    return site['startLine'], site['column']


def combine_early_exits(proved, persistent_facts, direct, exits):
    covered = {(routine.site.scope, location(fact['abort']), location(fact['normalReplacement']))
               for routine, fact in proved if fact['abort']['failure'] in {'RETURN', 'EXPLICIT_THROW'}
               and fact.get('normalReplacement')}
    covered.update((routine.site.scope, location(fact['abort']), location(write))
                   for routine, fact in persistent_facts if fact['abort'].get('condition')
                   and all(action['proofComplete'] for action in (fact['readBack'], *fact['completedWrites'],
                                                                  *fact['skippedWrites']))
                   for write in fact['skippedWrites'] if write['file'] == fact['abort']['file'])
    validations = {(routine.site.scope, location(exit_part)): fact
                   for routine, fact in direct if fact['kind'] == 'VALIDATION_WITH_CONVERSION'
                   for exit_part in fact['consequences'] if exit_part['kind'] in {'RETURN', 'THROW', 'RAISE'}}
    for routine, fact in exits:
        if fact['kind'] != 'EARLY_EXIT_SKIPS_EFFECT':
            yield routine, fact
            continue
        key = routine.site.scope, location(fact['exit'])
        if (*key, location(fact['skippedEffect'])) in covered:
            continue
        validation = validations.get(key)
        if validation is not None and 'earlyExit' not in validation:
            validation['earlyExit'] = {field: value for field, value in fact.items() if field != 'kind'}
        else:
            yield routine, fact


def evaluate(catalog):
    cutoffs, unavailable = [], []
    variants, _, _, sources = GAPS['source_candidates'](catalog, cutoffs, unavailable, source_type=BehaviorSource)
    exact_citations = CITATIONS['CitationIndex'](catalog)
    mode, selected = GAPS['syntax_scope'](catalog, sources, unavailable)
    paths = sorted(variants)
    candidates, limits = {}, Counter()
    routines = set()
    projections = []
    for src in sources:
        limits.update(src.limits)
        scopes = selected.get(src, ()) if mode != 'RETAINED_EXCERPTS' else {row.site.scope for row in src.callables}
        if 'SOURCE_EVENT_LIMIT' in src.limits or 'SOURCE_NESTING_LIMIT' in src.limits:
            continue
        projections.append(Projection(src, exact_citations, scopes))
    observable_states = {projection: OBSERVABLE['ObservableState'](
        projection, WORD, MEMBER, INDEX) for projection in projections}
    for observable in observable_states.values():
        observable.index_accesses()
    persistent = PERSISTENT['PersistentState'](projections)
    for projection in projections:
        src = projection.src
        routines.update((src.path, row.site.lines[0], row.name) for row in projection.routines.values())
        direct = list(projection.facts())
        observable = observable_states[projection]
        returned = CAUGHT['CaughtOutcomes'](projection, observable, WORD, INDEX)
        caught_outcomes = [(routine, fact) for scope, routine in projection.routines.items()
                           for fact in returned.facts(scope)]
        proved = [(routine, fact) for scope, routine in projection.routines.items() for fact in observable.facts(scope)]
        persistent_facts = [(routine, fact) for scope, routine in projection.routines.items()
                            for fact in persistent.facts(projection, scope)]
        exits = ((routine, fact) for scope, routine in projection.routines.items()
                 for fact in observable.early_exits(scope))
        exits = list(combine_early_exits(proved, persistent_facts, direct, exits))
        displayed = {(routine.site.scope, fact['storage']['expression'], fact['abort']['site']['startLine'],
                      fact['abort']['site']['column']) for routine, fact in proved}
        direct = [*persistent_facts, *caught_outcomes, *proved, *exits, *((routine, fact) for routine, fact in direct
                            if fact['kind'] != 'STATE_AROUND_FAILURE' or (
                                routine.site.scope, fact['storage']['expression'],
                                fact['potentiallyFailingStep']['site']['startLine'],
                                fact['potentiallyFailingStep']['site']['column']) not in displayed)]
        for routine, fact in direct:
            subject = (fact.get('predicate') or fact.get('potentiallyFailingStep') or fact.get('call') or fact['abort'])['site']
            persistent_key = ()
            if fact['kind'] == 'PERSISTENT_RECORD_READ_BACK':
                origin = (fact['completedWrites'] or fact['skippedWrites'] or [fact['abort']])[0]['site']
                effect = fact['abort'].get('effect', {})
                witnesses = [*effect.get('callPath', ()), effect.get('backend', fact['abort'])]
                persistent_key = (fact['storage']['expression'], *((step['file'], step['site']['startLine'],
                                 step['site']['column']) for step in witnesses))
            elif fact['kind'] == 'CAUGHT_FAILURE_RETURN_VALUES':
                origin = fact['returned']['site']
                persistent_key = (location(fact['handler']), *(tuple((row['expression'], row['value']) for row in fact[field])
                                                               for field in ('caughtValues', 'normalValues')))
            else:
                origin = (fact.get('conversion') or fact.get('earlierWrite') or fact.get('skippedEffect')
                          or fact.get('excludedEffect') or fact.get('exit') or fact['earlierCandidate'])['site']
            owner = {'name': '.'.join(name for kind, name, _ in routine.site.scope if kind != 'callback'), 'file': src.path,
                     'startLine': routine.site.lines[0]}
            key = (src.path, routine.site.lines[0], subject['startLine'], subject['column'], fact['kind'],
                   origin['startLine'], origin['column'], *persistent_key)
            candidates.setdefault(key, {'id': 'behavior-' + GAPS['digest'](key)[7:27], 'routine': owner, **fact})
        limits.update({reason: len(sites) for reason, sites in projection.scan_limits.items()})
    selected_facts = []
    used = 0
    for key in sorted(candidates):
        row = candidates[key]
        size = len(PROFILES['encode'](row).encode()) + 1
        if len(selected_facts) < MAX_FACTS and used + size <= MAX_BYTES:
            selected_facts.append(row)
            used += size
    if not routines:
        unavailable.append({'reason': 'BEHAVIOR_CALLABLE_SCOPE_UNAVAILABLE'})
    if omitted := len(candidates) - len(selected_facts):
        limits['OUTPUT_FACT_LIMIT'] += omitted
    if len(routines) > MAX_FACTS:
        limits['OUTPUT_ROUTINE_LIMIT'] += len(routines) - MAX_FACTS
    return {'schema': SCHEMA, 'scope': {'mode': mode, 'files': paths,
                                        'routineCount': len(routines),
                                        'status': ('FACTS_FOUND' if candidates else 'NO_PROVEN_FACTS')
                                        if routines else 'SCOPE_UNAVAILABLE',
                                        'coverage': 'PARTIAL' if cutoffs or limits or unavailable else 'SCANNED_RETAINED_ROUTINES',
                                        'routines': [{'file': file, 'startLine': line, 'name': name}
                                                     for file, line, name in sorted(routines)[:MAX_FACTS]]},
            'facts': selected_facts, 'limits': dict(sorted(limits.items())),
            'cutoffs': cutoffs, 'insufficientEvidence': unavailable}
