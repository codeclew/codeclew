"""Compose bounded storage effects and join their key to a later invocation."""

from collections import defaultdict
from dataclasses import dataclass, replace
import re


LANGUAGES = {'.java', '.kt', '.kts'}
MAX_STATEMENTS = 16
MAX_HELPER_DEPTH = 3
MAX_VISITS = 64
MAX_PATH_FACTS = 4
MAX_PROOFS = 8
FILE_APIS = {
    'java.nio.file.Files': {'readString': ('READ', 'TEXT', 'PATH'), 'writeString': ('WRITE', 'PATH', 'PATH')},
}
FILE_NAMES = frozenset(name for methods in FILE_APIS.values() for name in methods)
WORD = re.compile(r'[A-Za-z_][A-Za-z_0-9]*')
TEXT = re.compile(r'"[^"$\\\r\n]*"')
DECIMAL = re.compile(r'-?[0-9]+')
THROW_TYPES = {
    '.java': {'IllegalArgumentException', 'IllegalStateException'},
    '.kt': {'IllegalArgumentException', 'IllegalStateException'},
    '.kts': {'IllegalArgumentException', 'IllegalStateException'},
}


@dataclass
class Value:
    kind: str
    key: tuple = ()
    proof: tuple = ()


@dataclass(frozen=True)
class Record:
    kind: str
    key: tuple

    def matches(self, other, same_routine):
        if self.kind != other.kind:
            return False
        if self.key == other.key:
            return True
        # A later entry can use another parameter name. Within one routine two
        # names are distinct unless local binding resolved them to one argument.
        return not same_routine and self.key[0] == other.key[0] == 'PARAMETER'


@dataclass
class Access:
    kind: str
    record: Record
    returns: Value
    call: dict
    backend: dict
    proof: tuple
    helpers: tuple = ()


@dataclass
class Guard:
    condition: dict
    exit: dict
    kind: str


@dataclass
class Plan:
    steps: list
    result: Value | None
    complete: bool


def stable_parts(parts):
    unique = {}
    for part in parts:
        if part:
            site = part['site']
            unique.setdefault((part['file'], site['startLine'], site['column'], part['text']), part)
    return tuple(unique.values())


class PersistentState:
    def __init__(self, projections):
        self.routines = defaultdict(list)
        self.scopes = {}
        self.plans = {}
        self.owner_routines = defaultdict(list)
        self.has_backend = any(row.kind == 'call' and row.name in FILE_NAMES
                               for projection in projections if projection.src.language in LANGUAGES
                               for row in projection.src.events)
        if not self.has_backend:
            return
        for projection in projections:
            src = projection.src
            if src.language not in LANGUAGES:
                continue
            for row in src.callables:
                if any(kind != 'type' for kind, _, _ in row.site.scope[:-1]):
                    continue
                routine = Routine(projection, row)
                self.scopes[projection, row.site.scope] = routine
                self.routines[src, routine.owner, row.name].append(routine)
                self.owner_routines[src.path, routine.owner].append(routine)

    def plan(self, routine):
        if routine not in self.plans:
            self.plans[routine] = self.walk(routine, routine.arguments(), (), [MAX_VISITS])
        return self.plans[routine]

    def helper(self, routine, call, receiver, arguments):
        if receiver in ('', 'this') and routine.owner:
            candidates = self.routines[routine.src, routine.owner, call.name]
        else:
            return None
        if len(candidates) != 1:
            return None
        child = candidates[0]
        if len(arguments) != len(child.parameters) or any(
                not value or value.kind != child.parameter_kind(param)
                for param, value in zip(child.parameters, arguments)):
            return None
        if child.private and routine.complete_owner and call.name not in routine.names:
            return child
        return None

    def invocation(self, routine, call, env, stack, fuel):
        if call.details.get('safe') or call.details.get('constructor') or call.details.get('awaited') or 'callee' in call.details:
            return None
        _, callee, stop, args = routine.p.call_parts(call)
        start = call.details['start']
        receiver = ''.join(routine.p.ts(start, callee - 1)) if start < callee else ''
        values = [routine.value(*argument, env) for argument in args]
        if any(value is None for value in values):
            return None
        part = routine.part(start, stop)
        if not part:
            return None
        owner = 'java.nio.file.Files'
        backend_shape = FILE_APIS[owner].get(call.name)
        if backend_shape:
            binding = routine.standard_owner(receiver, owner)
            if binding is not None:
                kind, returned, key_type = backend_shape
                expected = 1 if kind == 'READ' else 2
                if len(values) != expected or values[0].kind != key_type or not values[0].key or (
                        kind == 'WRITE' and values[1].kind != 'TEXT'):
                    return None
                backend = {**part, 'authority': 'SOURCE_API_SHAPE',
                           'api': owner + '.' + call.name}
                access = Access(kind, Record('FILE_CONTENT', values[0].key), Value(returned), part, backend,
                                stable_parts((*values[0].proof, *binding)))
                return [access], access.returns
        if len(stack) >= MAX_HELPER_DEPTH or not (child := self.helper(routine, call, receiver, values)):
            return None
        plan = self.walk(child, dict(zip((param.name for param in child.parameters), values)), stack, fuel)
        if not plan.complete or not plan.steps or any(not isinstance(step, Access) for step in plan.steps):
            return None
        declaration = child.part(child.row.details['start'], child.row.details['stop'])
        if not declaration:
            return None
        effects = []
        for step in plan.steps:
            direct = (step.call['file'], step.call['site']) == (step.backend['file'], step.backend['site'])
            helpers = step.helpers if direct else (step.call, *step.helpers)
            effects.append(replace(step, call=part, proof=stable_parts((*step.proof, declaration)), helpers=helpers))
        return effects, plan.result

    def walk(self, routine, arguments, stack, fuel):
        steps, result = [], Value('VOID')
        if routine in stack or not routine.block or routine.unmodeled_cleanup:
            return Plan(steps, None, False)
        stack = (*stack, routine)
        current = routine.block[0]
        for row in routine.rows.get(routine.block, ()):
            if fuel[0] == 0 or len(steps) >= MAX_STATEMENTS:
                routine.p.scan_limits['PERSISTENT_TRACE_LIMIT'].add(routine.row.site.lines[0])
                break
            fuel[0] -= 1
            start, end = row.details['start'], row.details['stop']
            if any(routine.src.word(i) != ';' for i in range(current, start)):
                break
            if row.kind == 'branch':
                if len(stack) != 1 or not (guard := routine.guard(row, arguments)):
                    break
                steps.append(guard)
                current = row.details['nextStart']
                continue
            value_start = routine.operand(row)
            if value_start is None:
                break
            call = routine.calls.get((value_start, end))
            if call:
                invoked = self.invocation(routine, call, arguments, stack, fuel)
                if invoked is None:
                    break
                effects, value = invoked
                if len(steps) + len(effects) > MAX_STATEMENTS:
                    break
                steps.extend(effects)
            else:
                value = routine.value(value_start, end, arguments) if value_start < end else result
                if value is None:
                    break
            if row.kind == 'assignment':
                if row.name in arguments or value.kind == 'VOID':
                    break
                proof = routine.part(start, end)
                arguments[row.name] = replace(value, proof=stable_parts((*value.proof, proof)))
            elif row.kind == 'exit':
                return Plan(steps, value, True)
            current = end
        complete = all(routine.src.word(i) == ';' for i in range(current, routine.block[1]))
        return Plan(steps, result if complete else None, complete)

    def reader(self, routine, record):
        peers = self.owner_routines[routine.src.path, routine.owner]
        matches = []
        for candidate in (routine, *(peer for peer in peers if peer is not routine and not peer.private)):
            plan = self.plan(candidate)
            for step in plan.steps:
                if not isinstance(step, Access) or step.kind != 'READ':
                    break
                if step.record.matches(record, candidate is routine):
                    declaration = candidate.part(candidate.row.details['start'], candidate.row.details['stop'])
                    if declaration:
                        read = {'routine': candidate.row.name, 'sameRoutine': candidate is routine,
                                'key': describe_key(step.record.key), 'declaration': declaration, **access_part(step)}
                        if candidate is routine or step.record == record and record.key[0] == 'LITERAL':
                            return read
                        matches.append(read)
        return matches[0] if len(matches) == 1 else None

    def facts(self, projection, scope):
        if not self.has_backend or (routine := self.scopes.get((projection, scope))) is None:
            return
        steps = self.plan(routine).steps
        prior, paths = defaultdict(list), []
        for i, step in enumerate(steps):
            after = []
            for action in steps[i + 1:]:
                if isinstance(action, Access) and action.kind == 'WRITE':
                    after.append(action)
            guard = isinstance(step, Guard)
            records = dict.fromkeys(write.record for write in after) if guard else (step.record,)
            for record in records:
                skipped = [write for write in after if write.record == record]
                completed = prior[record][-2:]
                if not skipped and (guard or not completed):
                    continue
                if not (read := self.reader(routine, record)):
                    continue
                failure = ({**step.exit, 'failure': step.kind, 'condition': step.condition} if guard else
                           {**step.call, 'failure': 'STORAGE_EXCEPTION', 'effect': {
                               **access_part(step), 'stage': 'STORAGE_WRITE_ATTEMPTED' if step.kind == 'WRITE'
                               else 'STORAGE_READ_ATTEMPTED'}})
                prior_part = [{'stage': 'STORAGE_WRITE_RETURNED',
                               **access_part(write)} for write in completed]
                later_part = [{'stage': 'WRITE_NOT_REACHED',
                               **access_part(write)} for write in skipped[:2]]
                site = failure['site']
                paths.append((not guard, -bool(prior_part and later_part), site['startLine'], site['column'],
                              {'kind': 'PERSISTENT_RECORD_READ_BACK',
                               'storage': {'kind': record.kind, 'expression': record.key[1],
                                           'key': describe_key(record.key),
                                           'fields': ['CONTENT'], 'durability': 'UNKNOWN',
                                           'transaction': 'NO_FILE_TRANSACTION_PROVEN'},
                               'abort': failure, 'completedWrites': prior_part, 'skippedWrites': later_part,
                               **({'skippedWriteCount': len(skipped)} if len(skipped) > len(later_part) else {}),
                               **({'completedWriteCount': len(prior[record])}
                                  if len(prior[record]) > len(prior_part) else {}),
                               'readBack': {**read, 'preconditions': ['SAME_RESOLVED_FILE', 'NO_INTERVENING_WRITER'],
                                            'state': 'CURRENT_CONTENT_IF_READ_COMPLETES',
                                            'failedWrite': 'POSSIBLY_PARTIAL' if not guard and step.kind == 'WRITE'
                                            else 'NONE_ON_THIS_STEP'}}))
            if not guard and step.kind == 'WRITE':
                prior[step.record].append(step)
        if len(paths) > MAX_PATH_FACTS:
            routine.p.scan_limits['PERSISTENT_PATH_LIMIT'].add(routine.row.site.lines[0])
        for row in sorted(paths, key=lambda row: row[:-1])[:MAX_PATH_FACTS]:
            yield compact_proof(row[-1])


def describe_key(key):
    return {'kind': key[0], 'expression': key[1]}


def access_part(step):
    witnesses = stable_parts(step.proof)
    return {'kind': step.kind, 'site': step.call['site'], 'text': step.call['text'], 'file': step.call['file'],
            'backend': step.backend, 'proof': witnesses[:MAX_PROOFS], 'callPath': step.helpers,
            'proofComplete': len(witnesses) <= MAX_PROOFS}


def compact_proof(fact):
    witnesses, indices = [], {}
    actions = [fact['readBack'], *fact['completedWrites'], *fact['skippedWrites']]
    if effect := fact['abort'].get('effect'):
        actions.append(effect)
    for action in actions:
        refs = []
        for proof in action['proof']:
            key = proof['file'], proof['site']['startLine'], proof['site']['column'], proof['text']
            if key not in indices:
                indices[key] = len(witnesses)
                witnesses.append(proof)
            refs.append(indices[key])
        action['proof'] = refs
    return {**fact, 'proofWitnesses': witnesses}


class Routine:
    def __init__(self, projection, row):
        self.p, self.src, self.row = projection, projection.src, row
        scope = row.site.scope
        self.owner = scope[:-1]
        rows = self.src.by_scope[scope]
        self.parameters = tuple(event for event in rows if event.kind == 'parameter')
        self.rows = defaultdict(list)
        self.calls = {}
        self.names = {event.name for event in rows if event.kind in ('parameter', 'assignment', 'binding', 'loop-binding')}
        self.members = {event.name for event in self.src.by_scope[self.owner]
                        if event.kind in ('assignment', 'binding', 'field', 'constructor-property')}
        self.unmodeled_cleanup = any(event.kind == 'try' for event in rows)
        self.complete_owner = any(
            event.kind == 'type' and (stop := event.details['stop']) in self.src.pairs
            and self.src.word(stop) == '{' and stop < row.details['start'] < self.src.pairs[stop]
            for event in self.src.by_scope[self.owner])
        start, stop = row.details['start'], row.details['stop']
        opening = next((token for token in self.src.top(start, stop)
                        if self.src.word(token) == '(' and self.src.word(token - 1) == row.name), start)
        modifiers = projection.ts(start, opening)
        self.private = 'private' in modifiers
        self.block = None
        if self.src.word(stop) == '{' and stop in self.src.pairs:
            self.block = stop + 1, self.src.pairs[stop]
        elif self.src.language in {'.kt', '.kts'} and self.src.word(stop) == '=':
            if len(exits := [event for event in rows if event.kind == 'exit' and event.details['implicit']
                             and event.details['start'] == stop + 1]) == 1:
                self.block = stop + 1, exits[0].details['stop']
        for event in rows:
            start, end = event.details['start'], event.details['stop']
            if event.kind == 'call':
                if 'callee' in event.details:
                    continue
                self.calls[start, end] = event
                if not event.details.get('wholeStatement'):
                    continue
            if event.kind in {'assignment', 'binding', 'branch', 'selection', 'exit', 'try', 'call', 'opaque', 'http-loop'}:
                block = event.details['block']
                if self.block and start == self.block[0] and event.kind == 'exit' and event.details['implicit']:
                    block = self.block
                self.rows[block].append(event)

    def part(self, start, stop, **values):
        part = self.p.component(start, stop, file=self.src.path, **values)
        return part if part and part['site'].get('cites') else None

    def shadowed(self, name):
        return name in self.names or name in self.members or name in self.src.type_names

    def import_part(self, qualified):
        matches = [event for event in self.src.by_scope[()] if event.kind == 'opaque' and event.name == 'import'
                   and ''.join(self.p.ts(event.details['start'] + 1, event.details['stop'])) == qualified]
        if len(matches) == 1:
            return self.part(matches[0].details['start'], matches[0].details['stop'])
        return None

    def standard_owner(self, receiver, qualified):
        short = qualified.rsplit('.', 1)[-1]
        if not self.complete_owner or self.shadowed(receiver.split('.')[0]):
            return None
        if receiver == qualified:
            return ()
        if receiver == short and self.src.imports.get(short) == qualified and (part := self.import_part(qualified)):
            return (part,)
        return None

    def parameter_kind(self, param):
        start, end = param.details['start'], param.details['stop']
        if param.details['default']:
            return None
        words = self.p.ts(start, end)
        if self.src.language in {'.kt', '.kts'}:
            if len(words) < 3 or words[:2] != (param.name, ':'):
                return None
            annotation = ''.join(words[2:])
        else:
            if len(words) < 2 or words[-1] != param.name:
                return None
            annotation = ''.join(words[1:-1] if words[0] == 'final' else words[:-1])
        if annotation in {'java.nio.file.Path', 'Path'}:
            if annotation == 'java.nio.file.Path' or (not self.shadowed('Path') and self.src.imports.get(
                    'Path', 'java.nio.file.Path') == 'java.nio.file.Path' and not self.src.wildcard_imports):
                return 'PATH'
        if annotation in {'String', 'java.lang.String', 'kotlin.String'}:
            if annotation != 'String' or not self.shadowed('String') and (
                    self.src.imports.get('String', 'java.lang.String') in {'java.lang.String', 'kotlin.String'}
                    and not self.src.wildcard_imports):
                return 'TEXT'
        if ((self.src.language == '.java' and annotation == 'boolean')
                or (self.src.language in {'.kt', '.kts'} and annotation in ('Boolean', 'kotlin.Boolean')
                    and not self.shadowed('Boolean') and self.src.imports.get('Boolean', 'kotlin.Boolean') == 'kotlin.Boolean')):
            return 'BOOLEAN'
        if annotation in {'int', 'long', 'Int', 'Long'} and not self.shadowed(annotation):
            return 'NUMBER'
        return None

    def arguments(self):
        bindings = {}
        for param in self.parameters:
            if kind := self.parameter_kind(param):
                witness = self.part(param.details['start'], param.details['stop'])
                if not witness:
                    continue
                path_import = self.import_part('java.nio.file.Path') if kind == 'PATH' else None
                bindings[param.name] = Value(kind, ('PARAMETER', param.name), stable_parts((witness, path_import)))
        return bindings

    def value(self, start, stop, env):
        words = self.p.ts(start, stop)
        if len(words) > 2 and self.src.pairs.get(start) == stop - 1 and words[0] == '(':
            return self.value(start + 1, stop - 1, env)
        if len(words) == 1 and WORD.fullmatch(words[0]):
            if words[0] in ('true', 'false'):
                return Value('BOOLEAN')
            return env.get(words[0])
        if len(words) == 1 and TEXT.fullmatch(words[0]):
            return Value('TEXT', ('LITERAL', words[0]))
        if 1 <= len(words) <= 2 and DECIMAL.fullmatch(''.join(words)):
            return Value('NUMBER')
        return None

    def operand(self, row):
        start, stop = row.details['start'], row.details['stop']
        if row.kind == 'assignment' and row.details['direct'] and row.details['declared'] and row.details['operator'] == '=':
            return next(i + 1 for i in self.src.top(start, stop) if self.src.word(i) == '=')
        if row.kind == 'call':
            return start
        if row.kind == 'exit' and row.name == 'return' and not row.details['label']:
            return start + int(not row.details['implicit'])
        return None

    def guard(self, row, env):
        details = row.details
        body, alternate = details['armBlocks']
        if details['keyword'] != 'if' or alternate or details['arms'][1]:
            return None
        if len(exits := self.rows[body]) != 1 or exits[0].kind != 'exit':
            return None
        terminal = exits[0]
        if (terminal.details['start'] != body[0] or terminal.details['label']
                or terminal.name not in ('return', 'throw')
                or any(self.src.word(i) != ';' for i in range(terminal.details['stop'], body[1]))):
            return None
        start, stop = details['start'] + 1, details['stop']
        if self.src.pairs.get(start) == stop - 1:
            start, stop = start + 1, stop - 1
        if not self.boolean(start, stop, env):
            return None
        low, high = terminal.details['start'] + 1, terminal.details['stop']
        if terminal.name == 'return':
            if low < high and self.value(low, high, env) is None:
                return None
        elif not self.safe_throw(low, high, env):
            return None
        condition = self.part(start, stop, predicate=row.name)
        end = self.part(low - 1, high)
        if condition and end:
            return Guard(condition, end, terminal.name.upper())
        return None

    def boolean(self, start, stop, env):
        if self.src.word(start) == '!':
            start += 1
        if (value := self.value(start, stop, env)) and value.kind == 'BOOLEAN':
            return True
        comparison = [i for i in self.src.top(start, stop) if self.src.word(i) in ('==', '!=')]
        if len(comparison) != 1:
            return False
        split = comparison[0]
        left, right = self.value(start, split, env), self.value(split + 1, stop, env)
        return bool(left and right and left.kind == right.kind and left.kind in {'TEXT', 'BOOLEAN', 'NUMBER'})

    def safe_throw(self, start, stop, env):
        java = self.src.language == '.java'
        if (self.src.word(start) == 'new') != java or not self.complete_owner:
            return False
        start += java
        opening = next((i for i in self.src.top(start, stop) if self.src.word(i) == '('), stop)
        if self.src.pairs.get(opening) != stop - 1:
            return False
        type_name = ''.join(self.p.ts(start, opening))
        short = type_name.rsplit('.', 1)[-1]
        qualified = ('java.lang.' if java else 'kotlin.') + short
        if short not in THROW_TYPES.get(self.src.language, ()) or self.shadowed(self.src.word(start)):
            return False
        if type_name != qualified and (
                type_name != short or self.src.imports.get(short) != qualified
                or any(event.name == short for event in self.src.callables)):
            return False
        return opening + 1 == stop - 1 or bool(
            (message := self.value(opening + 1, stop - 1, env)) and message.kind == 'TEXT')
