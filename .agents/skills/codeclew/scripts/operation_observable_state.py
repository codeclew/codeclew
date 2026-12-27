"""Join retained assignments and abort paths to a later invocation's read."""

from bisect import bisect_left
from collections import defaultdict
from itertools import islice
import re


WINDOW = 12
EXCEPTION_HANDLERS = {'catch', 'except'}
CALLABLE_EXITS = frozenset({'return', 'raise', 'throw'})


def compact(text):
    return re.sub(r'\s+', '', text)


class ObservableState:
    def __init__(self, projection, word, member, index):
        self.p = projection
        self.src = projection.src
        self.word = word
        self.member = member
        self.index = index
        self.writes = defaultdict(list)
        self.params = defaultdict(list)
        self.routines = {row.site.scope: row for row in self.src.callables}
        self.declarations = defaultdict(list)
        self.controls = {}
        self.blocks = defaultdict(list)
        self.rows = defaultdict(list)
        for row in sorted(self.src.events, key=lambda event: event.details['start']):
            scope = row.site.scope
            if row.kind == 'parameter':
                self.params[scope].append(row.name)
            if row.kind == 'branch':
                for block in row.details['armBlocks']:
                    if block:
                        self.controls[scope, block] = row
            if row.kind == 'try':
                for block in (row.details['tryBody'], *row.details['handlerBlocks']):
                    self.controls[scope, block] = row
            if row.kind == 'http-loop':
                self.controls[scope, row.details['loop_body']] = row
            if row.kind in ('assignment', 'binding', 'field', 'constructor-property') and (
                    not scope or scope[-1][0] == 'type'):
                self.declarations[scope, row.name].append(row)
            if row.kind == 'call' and not row.details['wholeStatement']:
                continue
            if scope in self.routines and row.kind in {
                    'assignment', 'binding', 'branch', 'selection', 'exit', 'try', 'call', 'opaque', 'http-loop'}:
                self.rows[scope].append(row)
                self.blocks[scope, row.details['block']].append(row)
        self.block_starts = {key: [row.details['start'] for row in rows] for key, rows in self.blocks.items()}

    def index_accesses(self):
        for scope, rows in self.rows.items():
            for row in rows:
                if written := self.write(row):
                    self.writes[written[0]].append((row, written[1], written[2]))
        self.reads = defaultdict(list)
        for scope, routine in self.routines.items():
            for row in self.first_reads(scope):
                if read := self.read(row):
                    self.reads[read[0]].append((row, routine, read[1]))

    def local(self, scope, name):
        for row in self.src.bindings.get((scope, name), ()):
            if row.kind in ('parameter', 'binding', 'loop-binding') or row.kind == 'assignment' and row.details['declared']:
                if row.kind != 'assignment' or row.details['direct']:
                    return True
        return False

    def address(self, scope, expression):
        match = self.index.fullmatch(expression)
        name, key = match.groups() if match else (expression, '')
        if not self.member.fullmatch(name):
            return None
        name = compact(name)
        root, _, member = name.partition('.')
        owner = scope[:-1] if scope in self.routines else scope
        if any(kind != 'type' for kind, _, _ in owner):
            return None
        if member:
            if root != 'this' or not owner or '.' in member:
                return None
            kind, field = 'INSTANCE', member
        elif owner and not self.local(scope, root) and len(self.declarations[owner, root]) == 1:
            kind, field = 'INSTANCE', root
        elif len(self.declarations[(), root]) == 1 and not self.local(scope, root):
            kind, field, owner = 'MODULE', root, ()
        else:
            return None
        if key and re.fullmatch(self.word, key):
            if key not in self.params[scope] or any(
                    row.kind == 'assignment' and row.details['direct'] and row.name == key and
                    row.details['start'] > self.routines[scope].details['start']
                    for row in self.src.bindings[scope, key]):
                return None
            key = ('PARAMETER', key)
        elif key:
            if key[0] in ('"', "'"):
                key_type = 'CHAR' if key[0] == "'" else 'STRING'
                key = (key_type, key[1:-1])
            else:
                key = ('NUMBER', key)
        return kind, owner, field, key

    def write(self, row):
        if row.kind == 'assignment' and row.details['operator'] == '=' and row.details['value']:
            start, stop = row.details['start'], row.details['stop']
            equals = next(i for i in self.src.top(start, stop) if self.src.word(i) == '=')
            expression = row.details['target']
            if not row.details['direct'] and self.src.raw(start, equals) != expression:
                return None
            if row.details['direct'] and (row.details['declared'] or self.local(row.site.scope, expression)):
                return None
            value, part = row.details['value'], self.p.at(row, stage='ASSIGNMENT_IF_COMPLETED')
        else:
            return None
        address = self.address(row.site.scope, expression)
        return (address, expression, {**part, 'value': value}) if address and part else None

    def body_block(self, routine):
        start = routine.details['stop']
        if self.src.word(start) == '{':
            return self.src.body_block(start, len(self.src.tokens))
        return None

    def first_reads(self, scope):
        """Keep observable reads and checks at callable entry."""
        block = self.body_block(self.routines[scope])
        rows = self.blocks[scope, block] if block else self.rows[scope]
        for row in islice(rows, WINDOW):
            if row.kind == 'opaque' and row.name in {'global', 'nonlocal', 'pass'}:
                continue
            if row.kind == 'assignment' and row.details['direct'] and self.local(scope, row.name):
                if self.safe_value(row):
                    continue
            elif row.kind == 'branch' and row.details['keyword'] == 'if':
                yield row
                if not row.details['arms'][1] and self.terminal(scope, row.details['armBlocks'][0]):
                    continue
            elif row.kind == 'exit':
                yield row
            break

    def read(self, row):
        start, stop = row.details['start'], row.details['stop']
        candidates, guard = [], None
        potential_exit = None
        if row.kind == 'branch' and row.details['keyword'] == 'if':
            start += 1
            if self.src.word(stop - 1) == ':':
                stop -= 1
            if self.src.pairs.get(start) == stop - 1:
                start, stop = start + 1, stop - 1
            if self.src.word(start) in ('!', 'not'):
                start += 1
            candidates = [(start, stop), *self.p.predicate_operands(start, stop)]
            guard = row.name
            true_block, false_block = row.details['armBlocks']
            if not false_block and not row.details['arms'][1]:
                potential_exit = self.terminal(row.site.scope, true_block)
        elif row.kind == 'exit' and row.name == 'return':
            candidates = [(start + int(not row.details['implicit']), stop)]
        else:
            return None
        matches = {}
        for bounds in candidates:
            expression = self.src.raw(*bounds)
            if expression and (address := self.address(row.site.scope, expression)):
                matches.setdefault(address, expression)
        if len(matches) != 1:
            return None
        address, expression = next(iter(matches.items()))
        part = self.p.at(row, expression=expression, use='GUARD' if guard else 'RETURN')
        if part and guard:
            part['predicate'] = guard
            if potential_exit and (terminal := self.p.at(potential_exit, kind=potential_exit.name.upper())):
                part['guardExit'] = terminal
        return (address, part) if part else None

    def safe_value(self, row):
        value = row.details.get('value', '').strip()
        return bool(re.fullmatch(r'''(?:null|None|undefined|true|false|True|False|[+-]?\d+(?:\.\d+)?|"[^"\\\n]*"|'[^'\\\n]*')''', value)
                    and not {'$', '{', '`'}.intersection(value))

    def terminal(self, scope, block, allowed=CALLABLE_EXITS):
        rows = self.blocks.get((scope, block), ())
        # A direct terminating arm may contain independent scalar declarations.
        for row in islice(rows, WINDOW):
            if (row.kind == 'exit' and row.name in allowed and not row.details['label']
                    and (row.name not in {'break', 'continue'} or not row.details['expression'])):
                return row
            if row.kind != 'assignment' or not row.details['direct'] or not self.safe_value(row):
                break
        return None

    def parents(self, row):
        scope, block = row.site.scope, row.details['block']
        for _ in range(WINDOW):
            parent = self.controls.get((scope, block))
            if not parent:
                break
            yield parent, block
            block = parent.details['block']

    def dominates(self, earlier, later):
        return (earlier.details['stop'] <= later.details['start']
                and (earlier.details['block'] == later.details['block'] or any(
                    earlier.details['block'] == parent.details['block'] and earlier.details['stop'] <= parent.details['start']
                    for parent, _ in self.parents(later)))
                and set(earlier.site.premises) <= set(later.site.premises))

    def is_constructor(self, routine):
        scope = routine.site.scope
        if len(scope) < 2 or scope[-2][0] != 'type':
            return False
        return self.src.language == '.java' and routine.name == scope[-2][1]

    def earlier(self, scope, row, address):
        candidates = [candidate for candidate in self.writes[address] if candidate[0].site.scope == scope
                      and candidate[0] is not row and self.dominates(candidate[0], row)]
        if candidates:
            return candidates[-1][0], candidates[-1][2], 'EARLIER_IN_INVOCATION'
        kind, owner, field, key = address
        if not key and kind in {'INSTANCE', 'MODULE'} and len(declarations := self.declarations[owner, field]) == 1:
            declaration = declarations[0]
            if self.initializer(declaration, kind) and (part := self.p.at(declaration, value=declaration.details['value'])):
                return declaration, part, 'INITIALIZER'
        if kind == 'INSTANCE':
            constructors = [routine for candidate, routine in self.routines.items()
                            if candidate[:-1] == owner and candidate != scope and self.is_constructor(routine)]
            if len(constructors) == 1:
                constructor, = constructors
                block = self.body_block(constructor)
                for earlier, _, part in reversed(self.writes[address]):
                    if (earlier.site.scope == constructor.site.scope and earlier.details['block'] == block
                            and not earlier.site.premises):
                        return earlier, part, 'CONSTRUCTOR'
        return None

    def initializer(self, declaration, kind):
        if declaration.kind != 'assignment' or not self.safe_value(declaration):
            return False
        if kind == 'MODULE':
            return True
        if not declaration.details['direct'] or not declaration.details['declared']:
            return False
        start, stop = declaration.details['start'], declaration.details['stop']
        following = self.src.word(stop + int(self.src.word(stop) == ';'))
        modifiers = self.p.ts(start, stop)
        return following not in {'get', 'set'} and not {'static', 'const', '@', 'delegate'}.intersection(modifiers)

    def reader(self, scope, abort, address):
        candidates = []
        for row, routine, part in self.reads[address]:
            if row.site.scope == scope:
                if not self.dominates(row, abort):
                    continue
                if part.get('guardExit'):
                    truth = (row.name, False, row.site.lines[0])
                    if truth in abort.site.premises:
                        candidates.insert(0, (routine, {**part, 'gatesAbort': True}))
                        continue
                candidates.append((routine, part))
            else:
                candidates.append((routine, part))
        if not candidates:
            return None
        routine, part = candidates[0]
        return {**part, 'routine': routine.name, 'sameRoutine': routine.site.scope == scope,
                **({'keyCondition': 'SAME_KEY'} if address[-1] and address[-1][0] == 'PARAMETER' else {})}

    def outside_handler(self, operation, replacement):
        """A matching catch can resume before an assignment outside the try."""
        return any(parent.kind == 'try' and block == parent.details['tryBody'] and (
            not block[0] <= replacement.details['start'] < block[1])
            and any(kind in EXCEPTION_HANDLERS for kind, *_ in parent.details['handlers'])
                   for parent, block in self.parents(operation))

    def earlier_action(self, scope, replacement, address):
        rows = self.rows[scope]
        position = next(i for i, row in enumerate(rows) if row is replacement)
        for row in reversed(rows[max(0, position - WINDOW):position]):
            if not self.dominates(row, replacement):
                continue
            if self.write(row):
                break
            if row.kind == 'branch' and row.details['keyword'] == 'if' and not row.details['arms'][1]:
                if terminal := self.terminal(scope, row.details['armBlocks'][0]):
                    if ((row.name, False, row.site.lines[0]) in replacement.site.premises
                            and not self.outside_handler(terminal, replacement)):
                        if not ((read := self.read(row)) and read[0] == address and read[1].get('guardExit')):
                            yield terminal, row
                        continue
            if calls := self.p.called_during(row):
                if not self.outside_handler(row, replacement):
                    for call in calls:
                        yield call, row
                break
            if row.kind != 'assignment' or not self.safe_value(row) or self.rebinds(row, address):
                break

    @staticmethod
    def rebinds(row, address):
        name = row.details.get('target', '')
        _, _, field, key = address
        if address[0] == 'BOUND_STORE':
            receiver, _ = field
            field = receiver[2]
        return name in (field, 'this.' + field, 'self.' + field) or bool(key and key == ('PARAMETER', name))

    def handlers(self, operation, address):
        for parent, block in self.parents(operation):
            if parent.kind != 'try':
                continue
            if block != parent.details['tryBody'] and block not in parent.details['handlerBlocks']:
                continue
            for handler, body in zip(parent.details['handlers'], parent.details['handlerBlocks']):
                kind, _, line, _, _ = handler
                if kind == 'finally' and body == block:
                    continue
                if kind != 'finally' and (kind not in EXCEPTION_HANDLERS or block != parent.details['tryBody'] or operation.name == 'return'):
                    continue
                ends = body[0] - int(self.src.word(body[0] - 1) == '{')
                start = next((i for i in range(ends - 1, parent.details['tryBody'][1] - 1, -1)
                              if self.src.word(i) == kind and self.src.tokens[i].line == line), None)
                if start is None or not (header := self.p.component(start, ends, kind=kind.upper())):
                    continue
                actions = self.blocks.get((operation.site.scope, body), ())
                if not actions:
                    continue
                first = actions[0]
                if (written := self.write(first)) and written[0] == address:
                    header['action'] = {**written[2], 'kind': 'WRITE'}
                elif first.kind == 'opaque' and first.name in {'del', 'delete'} and self.address(
                        first.site.scope, self.src.raw(first.details['start'] + 1, first.details['stop'])) == address:
                    if part := self.p.at(first):
                        header['action'] = {**part, 'kind': 'DELETE'}
                elif first.kind == 'assignment' and self.safe_value(first) and (part := self.p.at(first)):
                    header['action'] = {**part, 'kind': 'ASSIGNMENT'}
                elif first.kind in ('call', 'exit') and (part := self.p.at(first)):
                    header['action'] = {**part, 'kind': first.name.upper() if first.kind == 'exit' else 'CALL'}
                else:
                    continue
                if header.get('action'):
                    yield header

    def operation(self, row, statement):
        if row.kind == 'exit':
            if result := self.p.at(row, failure='RETURN' if row.name == 'return' else 'EXPLICIT_THROW'):
                if statement.kind == 'branch':
                    result['condition'] = self.p.at(statement, predicate=statement.name)
                return result
            return None
        if row.name == '(indirect)' or 'callee' in row.details:
            return None
        start, _, stop, _ = self.p.call_parts(row)
        awaited = self.src.word(start - 1) == 'await'
        conditions = self.p.call_condition(row, statement, start, stop)
        if row.details['safe'] and not conditions:
            return None
        return self.p.component(start - int(awaited), stop,
                                failure='THROW_OR_AWAIT_REJECTION' if awaited else 'THROW_IF_INTERRUPTED',
                                **({'conditions': conditions} if conditions else {}))

    def exit_scope(self, routine, block):
        if self.body_block(routine) == block:
            return 'CALLABLE', CALLABLE_EXITS, None
        parent = self.controls.get((routine.site.scope, block))
        if not parent:
            return None
        if parent.kind == 'try' and block == parent.details['tryBody']:
            return 'TRY_BODY', CALLABLE_EXITS, parent
        if parent.kind == 'http-loop' or (parent.kind == 'branch'
                and parent.details['keyword'] in {'for', 'while'} and block == parent.details['armBlocks'][0]):
            return 'LOOP_BODY', CALLABLE_EXITS | {'break', 'continue'}, parent
        return None

    def first_effect(self, scope, rows, *, enter_try=True):
        for row in islice(rows, WINDOW):
            if row.kind == 'call':
                return self.p.at(row, kind='CALL_SITE') if not row.details['safe'] else None
            if enter_try and row.kind == 'try':
                body = self.blocks[scope, row.details['tryBody']]
                if (effect := self.first_effect(scope, body, enter_try=False)) and (header := self.p.at(row)):
                    return {**effect, 'enclosingTry': header}
                return None
            if row.kind != 'assignment':
                return None
            if self.write(row):
                return self.p.at(row, kind='ASSIGNMENT')
            if calls := self.p.called_during(row):
                for call in calls:
                    if (not self.p.conversion(call) and (part := self.operation(call, row))
                            and not part.get('conditions')):
                        return {key: value for key, value in part.items() if key != 'failure'} | {'kind': 'CALL_SITE'}
                return None
            if not self.safe_value(row) or not self.local(scope, row.name):
                return None
        return None

    def path_predicates(self, row):
        # A callable can be declared conditionally. Its declaration's path
        # does not constrain the branches taken during a later invocation.
        declaration = self.routines[row.site.scope]
        premises = row.site.premises[len(declaration.site.premises):]
        conditions = []
        for predicate, holds, line in dict.fromkeys(premises):
            if holds is None:
                # Structural context, such as loop entry, is not a Boolean test.
                continue
            branch = self.p.decisions.get((row.site.scope, predicate, line))
            if (not branch or branch.details['start'] >= row.details['start']
                    or not (test := self.p.at(branch, predicate=predicate, when=holds))):
                return None
            conditions.append(test)
        return conditions

    def early_exits(self, scope):
        routine = self.routines[scope]
        excluded_arms = set()
        for terminal in self.rows[scope]:
            if (terminal.kind != 'exit' or terminal.name not in CALLABLE_EXITS | {'break', 'continue'}
                    or terminal.details['implicit'] or terminal.details['label']
                    or terminal.name in {'break', 'continue'} and terminal.details['expression']):
                continue
            path = []
            block = terminal.details['block']
            for decision, arm in self.parents(terminal):
                if decision.kind != 'branch' or decision.details['keyword'] not in {'if', 'elif'}:
                    break
                holds = arm == decision.details['armBlocks'][0]
                path.append((decision, holds))
                block = decision.details['block']
            if not path or not (exit_part := self.p.at(terminal, kind=terminal.name.upper())):
                continue

            for decision, holds in path:
                # This exclusion occurs at arm selection, before any exit in that arm.
                opposite = decision.details['armBlocks'][int(holds)]
                key = decision.details['start'], holds
                if (opposite and key not in excluded_arms
                        and (effect := self.first_effect(scope, self.blocks[scope, opposite]))
                        and (test := self.p.at(decision, predicate=decision.name, when=holds))
                        and (conditions := self.path_predicates(decision)) is not None):
                    excluded_arms.add(key)
                    yield {'kind': 'OPPOSITE_ARM_EXCLUDES_EFFECT', 'predicate': test,
                           **({'enclosingPredicates': conditions} if conditions else {}),
                           'excludedEffect': effect, 'selectedExit': exit_part}

            if not (boundary := self.exit_scope(routine, block)) or not (guards := self.path_predicates(terminal)):
                continue
            locality, allowed, parent = boundary
            locality_site = self.p.at(parent) if parent else None
            if terminal.name not in allowed or parent and not locality_site:
                continue
            *conditions, predicate = guards
            proof = {'predicate': predicate, 'exit': exit_part,
                     **({'enclosingPredicates': conditions} if conditions else {}),
                     'locality': locality, **({'localitySite': locality_site} if locality_site else {})}
            for decision, _ in path:
                # Stay within the same protected body or iteration. A sibling arm
                # never provides the continuation blocked by this transfer.
                key = scope, decision.details['block']
                position = bisect_left(self.block_starts[key], decision.details['nextStart'])
                if effect := self.first_effect(scope, self.blocks[key][position:position + WINDOW]):
                    yield {'kind': 'EARLY_EXIT_SKIPS_EFFECT', 'skippedEffect': effect, **proof}
                    break
            if terminal.name == 'break':
                yield {'kind': 'BREAK_PREVENTS_NEXT_ITERATION', **proof}

    def fact(self, row, statement, address, expression, replacement=None):
        scope = row.site.scope
        if self.is_constructor(self.routines[scope]):
            # An interrupted constructor does not establish a callable instance.
            # The local sequence projector can still report distinct writes here.
            return None
        if not (prior := self.earlier(scope, statement, address)) or not (reader := self.reader(scope, statement, address)):
            return None
        earlier, installation, origin = prior
        if not (operation := self.operation(row, statement)):
            return None
        if earlier.site.scope == scope and any(self.rebinds(action, address) and action is not statement
                for action in self.rows[scope] if earlier.details['stop'] <= action.details['start'] < row.details['start']):
            return None
        handlers = list(islice(self.handlers(row, address), 4))
        if replacement is None and not operation['failure'] in {'RETURN', 'EXPLICIT_THROW'}:
            return None
        storage = {'kind': 'KEYED_' + address[0] if address[-1] else address[0], 'expression': expression}
        if address[0] == 'INSTANCE':
            reader['sameReceiverRequired'] = True
        return {'kind': 'OBSERVABLE_STATE_AFTER_ABORT', 'storage': storage,
                'unknowns': ['FINAL_VALUE', 'CONCURRENT_OR_ALIASED_MUTATIONS', 'DURABLE_COMMIT'],
                'earlierWrite': {**installation, 'origin': origin}, 'abort': operation,
                **({'normalReplacement': replacement} if replacement else {}),
                'failurePath': {'handlers': handlers}, 'nextRead': reader}

    def facts(self, scope):
        yielded = set()
        for row in self.rows[scope]:
            if not (write := self.write(row)):
                continue
            address, expression, replacement = write
            for call in self.p.called_during(row) if row.kind == 'assignment' else ():
                if fact := self.fact(call, row, address, expression, replacement):
                    yielded.add((call.details['start'], address))
                    yield fact
            for step, statement in self.earlier_action(scope, row, address):
                if (step.details['start'], address) not in yielded and (
                        fact := self.fact(step, statement, address, expression, replacement)):
                    yielded.add((step.details['start'], address))
                    yield fact
        for row in self.rows[scope]:
            if row.kind != 'branch' or row.details['keyword'] != 'if':
                continue
            if not (terminal := self.terminal(scope, row.details['armBlocks'][0])):
                continue
            for address in sorted(self.reads.keys() & self.writes.keys(), key=repr):
                if (terminal.details['start'], address) in yielded:
                    continue
                if any(write.site.scope == scope and write.details['start'] >= row.details['stop']
                       for write, _, _ in self.writes[address]):
                    continue
                if fact := self.fact(terminal, row, address, self.writes[address][0][1]):
                    if fact['earlierWrite']['origin'] == 'EARLIER_IN_INVOCATION':
                        yield fact
