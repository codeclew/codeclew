"""Build v2 author questions from a normal or retained operation evidence packet."""

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
from itertools import chain
import json
from pathlib import Path
import re
import runpy


HERE = Path(__file__).resolve().parent
SYNTAX = runpy.run_path(str(HERE / 'prepared_facts/clew_profile_syntax.py'))
PROFILE_SOURCES = runpy.run_path(str(HERE / 'operation_profile_sources.py'))
MAX_READ_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 64 * 1024
MAX_FILE_BYTES = 512 * 1024
MAX_SOURCE_BYTES = 4 * 1024 * 1024
MAX_SOURCES = 128
MAX_FACTS = 192
MAX_PROFILE_BYTES = 384 * 1024
MAX_PREPARED_ROWS = 8192
MAX_EVIDENCE_LINES = 24
NUMBERED = re.compile(r'^\s*(\d{1,9})(?:[ \t]*\||[ \t:]|$)(.*)$')
PREPARED_PROPOSITION_KEYS = ('facts', 'branchTrigger', 'deterministicFailureState')
WRITE_KINDS = {
    'sql-write', 'write-request', 'write-attempt', 'attempt-write', 'storage-write', 'transaction-write',
}
WRITE_VERBS = {
    'add', 'append', 'clear', 'commit', 'delete', 'executeUpdate', 'flush', 'insert', 'persist', 'put',
    'push', 'remove', 'replace', 'save', 'set', 'update', 'upsert', 'write',
}
EFFECTS = {
    'RETURN': 'call', 'ENTRY_RETURN': 'call', 'CALLBACK_RETURN': 'call', 'ENTRY_THROW': 'skip',
    'THROW': 'skip', 'CALL_FAILURE': 'skip', 'AWAIT_FAILURE': 'skip', 'CALL': 'call',
    'ASSIGN': 'assign', 'PRESERVE': 'preserve', 'SKIP': 'skip', 'READ_ONLY': 'read_only',
    'ATTEMPT_WRITE': 'attempt_write',
}
PRIORITY = {
    'outcome': 0,
    'conditional-state': 0, 'exception-path': 0, 'early-continuation': 0, 'write-attempt': 0,
    'prepared-outcome': 0, 'assignment': 1, 'data-transformation': 1, 'scope-exit': 1,
    'condition': 2, 'prepared-evidence': 2, 'invocation': 3, 'declaration': 4, 'source-boundary': 5,
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def short(value, limit=300):
    return SYNTAX['short'](value, limit) if isinstance(value, str) else ''


def field(record, *names):
    return next((value for name in names if (value := short(record.get(name)))), '')


def cite_list(record):
    for key in ('cites', 'sources', 'sourceRefs', 'citations'):
        values = record.get(key)
        if isinstance(values, str):
            yield values
        elif isinstance(values, (dict, list, tuple)):
            yield from (value for value in values if isinstance(value, str))
    if (value := record.get('cite')) and isinstance(value, str):
        yield value


def line_number(value):
    return type(value) is int and 0 < value < 10**9


def for_lines(first, last):
    if not line_number(first) or not line_number(last) or first > last:
        return ()
    if last - first < MAX_EVIDENCE_LINES:
        return tuple(range(first, last + 1))
    return (*range(first, first + MAX_EVIDENCE_LINES - 1), last)


def lines(*values):
    return sorted({value for value in chain.from_iterable(values) if line_number(value)})[:MAX_EVIDENCE_LINES]


def span(site):
    return for_lines(*site.lines)


def anchors(path, cite, all_citations, low=None, high=None):
    rows = all_citations.get(cite, ())
    result = []
    for file, start, end in rows:
        if file != path:
            continue
        if line_number(low):
            start = max(start, low)
        if line_number(high):
            end = min(end, high)
        result.extend(for_lines(start, end))
    return lines(result)


def numbered(text):
    for row in text.split('\n'):
        if (match := NUMBERED.fullmatch(row.removesuffix('\r'))) and line_number(int(match[1])):
            yield int(match[1]), match[2]


def exact_lines(raw, first):
    # A final newline terminates the last physical source line.
    for index, row in enumerate(raw.split('\n'), first):
        yield index, row.removesuffix('\r')


def collect_sources(packet, citation_spans, *, retained_ranges=None):
    variants = defaultdict(lambda: defaultdict(set))
    citations = defaultdict(list)
    limits = Counter()
    region_lookup = {}
    loaded = 0

    def add(path, content):
        nonlocal loaded
        if not isinstance(path, str) or not path:
            return
        if path not in variants and len(variants) >= MAX_SOURCES:
            limits['SOURCE_FILE_LIMIT'] += 1
            return
        for line, text in content:
            size = len(text.encode()) + 1
            if size > MAX_LINE_BYTES:
                limits['SOURCE_LINE_LIMIT'] += 1
                continue
            if text in variants.get(path, {}).get(line, ()):
                continue
            if loaded + size > MAX_SOURCE_BYTES:
                limits['SOURCE_BYTE_LIMIT'] += 1
                break
            variants[path][line].add(text)
            loaded += size

    supplied = packet.get('numberedCode', {})
    if isinstance(supplied, dict):
        for path, text in sorted(supplied.items()):
            if isinstance(text, str):
                add(path, numbered(text))
                if text.strip() and path not in variants:
                    limits['NUMBERED_CODE_UNAVAILABLE'] += 1
    ranges = packet.get('sourceRanges', {})
    if isinstance(ranges, dict):
        owners = defaultdict(set)
        for row in ranges.values():
            if isinstance(row, dict) and isinstance(row.get('file'), str):
                owners[row['file']].add(field(row, 'service') or 'unknown service')
        for ref, row in sorted(ranges.items()):
            if not isinstance(row, dict):
                continue
            first, last = row.get('startLine'), row.get('endLine')
            path, raw = row.get('file'), row.get('text')
            if isinstance(path, str) and line_number(first) and line_number(last) and first <= last:
                if len(owners[path]) > 1:
                    path = (field(row, 'service') or 'unknown service') + ':' + path
                region_lookup[ref] = (path, first, last)
                if isinstance(raw, str):
                    lines = dict((i, text) for i, text in exact_lines(raw, first) if i <= last)
                    add(path, lines.items())
                    if retained_ranges is not None and path in variants:
                        retained_ranges[path].append((ref, row, lines))
    declared = packet.get('citations', {})
    if isinstance(declared, dict):
        for ref, row in sorted(declared.items()):
            if isinstance(row, (tuple, list)) and len(row) == 3:
                row = dict(zip(('file', 'startLine', 'endLine'), row))
            if not isinstance(row, dict):
                continue
            refs = row.get('regions') or [row.get('region')]
            if ref in citation_spans:
                for key, start, end in citation_spans[ref]:
                    if key in region_lookup:
                        path, low, high = region_lookup[key]
                        citations[ref].append((path, max(start, low), min(end, high)))
            else:
                citations[ref].extend(region_lookup[key] for key in refs if isinstance(key, str) and key in region_lookup)
            source = row.get('source') if isinstance(row.get('source'), dict) else row
            path = field(source, 'file', 'sourcePath', 'path')
            start, end = source.get('startLine'), source.get('endLine', source.get('startLine'))
            if path and line_number(start) and line_number(end) and start <= end:
                citations[ref].append((path, start, end))
    return variants, citations, limits


def fragments(variants):
    """Deduplicate overlapping occurrences and keep conflicting text unjoined."""
    ordered, limits = [], Counter()
    pending, first, last = [], None, None
    size = 0
    for line, candidates in sorted(variants.items()):
        if len(candidates) != 1 or (pending and line != last + 1):
            if pending:
                ordered.append((first, '\n'.join(pending)))
                pending = []
            if len(candidates) != 1:
                limits['AMBIGUOUS_SOURCE_LINE'] += 1
                continue
            limits['SOURCE_GAP'] += 1
        text = next(iter(candidates))
        size += len(text.encode()) + 1
        if size > MAX_FILE_BYTES:
            limits['SOURCE_FILE_BYTE_LIMIT'] += 1
            break
        if not pending:
            first = line
        pending.append(text)
        last = line
    if pending:
        ordered.append((first, '\n'.join(pending)))
    return ordered, limits


def outcome(condition, effect, result, evidence):
    return {'condition': condition, 'effect': effect, 'result': result, 'evidenceLines': list(evidence)}


def subject(name, owner, outcomes, *, storage=None):
    return {'name': name, 'kind': 'operation' if storage is None else 'value',
            'storage': storage, 'owner': owner, 'outcomes': list(outcomes)}


def code(text):
    return '`' + text.replace('`', '') + '`'


def location(site):
    return site.lines[0], site.column


def evaluation_labels(rows):
    repeated = Counter((row.site.text, row.site.lines[0]) for row in rows)
    return {id(row): (f'{row.site.text} at column {row.site.column + 1}'
                      if repeated[row.site.text, row.site.lines[0]] > 1 else row.site.text) for row in rows}


def invocation_failure(row, label):
    if row.kind == 'exit':
        return f'executing {code(label)} raises an exception'
    if row.details['awaited']:
        return f'awaiting {code(label)} throws or rejects'
    return f'the invocation of {code(label)} throws after its operands are evaluated'


def can_raise(row):
    return (row.kind == 'call' and not row.details['safe']) or (row.kind == 'exit' and row.name in ('throw', 'raise'))


def completes_before_failure(row, label):
    kind = 'The assignment at'
    if row.kind == 'call':
        kind = 'The await of' if row.details['awaited'] else 'The invocation of'
    return f'{kind} {code(label)} completes before the matching failure'


def site_owner(site, path):
    return '.'.join(name for _, name, _ in site.scope) or f'{path} (retained excerpt)'


def premise_text(premises):
    return ' and '.join(item[0] if item[1] is None else f'{code(item[0])} is {str(item[1]).lower()}'
                        for item in premises) or 'Control reaches this source site'


def literal_text(literals):
    return ', '.join(map(code, literals))


def parts(**values):
    return [{'component': name, 'lines': list(proof)} for name, proof in values.items() if proof]


class Profile:
    def __init__(self, path):
        self.path = path
        self.facts = {}
        self.positions = {}

    def add(self, kind, topic, fact, question, components, subjects, *, discriminator=None):
        if not components or not subjects or any(
                not value['evidenceLines'] for item in subjects for value in item['outcomes']):
            return
        anchor = min(line for value in components for line in value['lines'])
        identity = [self.path, kind, topic, discriminator,
                    [(item['name'], item['owner'], item['storage'], item['outcomes']) for item in subjects]]
        identity = int(hashlib.sha256(encode(identity).encode()).hexdigest()[:13], 16) or 1
        self.facts.setdefault(identity, {'id': identity, 'type': kind, 'topic': topic, 'fact': fact, 'question': question,
                                         'components': components, 'subjects': subjects})
        self.positions[identity] = PRIORITY[kind], anchor, identity

    def data(self):
        chosen = sorted(self.facts.values(), key=lambda row: self.positions[row['id']])[:MAX_FACTS]
        return {'formatVersion': 2, 'source': self.path, 'facts': chosen}


class SourceProfiles:
    def __init__(self, profile, events, *, file_scope=False):
        self.profile = profile
        self.file_storage = 'file-scope binding' if file_scope else 'declared binding in the retained excerpt'
        self.events = sorted(events, key=lambda event: location(event.site))
        self.local = defaultdict(list)
        self.fields = defaultdict(list)
        for event in self.events:
            scope, details = event.site.scope, event.details
            key = scope, event.name
            binding = event.kind in ('binding', 'parameter') or (
                event.kind == 'assignment' and details['direct']
                and details['declared'])
            if binding:
                if any(part[0] in ('callback', 'callable') for part in scope):
                    if not event.site.premises:
                        self.local[key].append(event)
                elif event.kind != 'parameter':
                    self.fields[key].append(event)

    def prior_write(self, event):
        candidates = self.local.get((event.site.scope, event.name), ())
        position = bisect_left(candidates, location(event.site), key=lambda row: location(row.site))
        return candidates[position - 1] if position else None

    def value_storage(self, event):
        site, name, details = event.site, event.name, event.details
        path = self.profile.path
        owner = site_owner(site, path)
        target = details['target']
        scopes = site.scope
        if not details['direct']:
            if target.startswith(('this.', 'self.')):
                target = target.split('.', 1)[1]
                storage = target + ' on the current instance'
                owner = '.'.join(name for kind, name, _ in scopes if kind == 'type') or owner
                return storage, owner
            receiver = target.rsplit('.', 1)[0] if '.' in target and '[' not in target else target.split('[', 1)[0]
            for end in range(len(scopes), -1, -1):
                members = self.fields.get((scopes[:end], receiver), ())
                if len(members) == 1 and not self.local.get((scopes, receiver)):
                    return target, site_owner(members[0].site, path)
            return target, f'{receiver} (receiver in {owner})'
        prior = self.prior_write(event)
        if prior and prior.kind == 'parameter' and not details['declared']:
            return 'parameter binding', owner
        if details['declared'] or prior:
            enclosing = [kind for kind, _, _ in scopes]
            storage = 'local binding' if {'callback', 'callable'} & set(enclosing) else (
                'declared member' if 'type' in enclosing else self.file_storage)
            return storage, owner
        for end in range(len(scopes), -1, -1):
            members = self.fields.get((scopes[:end], name), ())
            if len(members) == 1:
                declaration = members[0]
                return ('declared member' if end else self.file_storage), site_owner(declaration.site, path)
        return 'binding with unresolved declaration', owner

    def assignment(self, event):
        site, name, details = event.site, event.name, event.details
        if not details['value']:
            return
        storage, owner = self.value_storage(event)
        target, value, operator = (details[key] for key in ('target', 'value', 'operator'))
        condition = premise_text(site.premises)
        literals = literal_text(details['literals'])
        kind = 'assignment' if len(details['literals']) == 1 and value in details['literals'] else 'data-transformation'
        initialized = details['declared'] and operator == '='
        verb = 'initializes' if initialized else 'assigns to' if operator == '=' else f'updates with {code(operator)}'
        result = f'{code(target)} receives {code(value)} if evaluation and assignment complete'
        if operator != '=':
            result = f'{code(target)} is updated using {code(operator)} with {code(value)} if evaluation completes'
        if not details['direct']:
            result += '. Receiver semantics and durability require separate evidence'
        fact = f'In {code(owner)}, the source {verb} {code(target)} using {code(value)}.'
        purpose = f' What role does {literals} play in the value?' if literals else ''
        question = (f'What value does {code(target)} {"receive" if operator == "=" else "derive from its previous value"} '
                    f'from {code(value)}, who owns {code(storage)}, and when is that value assigned?{purpose}')
        outcomes = [outcome(condition, 'assign', result, span(site))]
        if (choices := details['choices']) and all(choices) and operator == '=':
            test, yes, no = choices
            question = (f'When does {code(target)} receive {code(yes)} versus {code(no)}, and what role does '
                        f'{code(test)} play before the assignment to {code(storage)}?')
            outcomes = [outcome(f'{condition} and {code(test)} is {str(holds).lower()}', 'assign',
                                f'{code(target)} receives {code(value)} if evaluation completes', span(site))
                        for holds, value in ((True, yes), (False, no))]
            kind = 'conditional-state'
        self.profile.add(kind, name, fact, question, parts(
            assignment=span(site), condition=lines((item[2] for item in site.premises))),
            [subject(name, owner, outcomes, storage=storage)], discriminator=location(site))

    def invocation(self, event):
        site, name, details = event.site, event.name, event.details
        owner = site_owner(site, self.profile.path)
        receiver = details['receiver']
        called_by = f'{receiver} (receiver in {owner})' if receiver else f'{owner} (call site)'
        condition = premise_text(site.premises)
        args = code(details['args']) if details['args'] else 'no explicit arguments'
        if details['safe'] and receiver:
            condition += f' and {code(receiver)} is non-null'
        action = 'awaits' if details['awaited'] else 'constructs with' if details['constructor'] else 'invokes'
        question = f'Under what conditions does {code(owner)} reach {code(site.text)}, and what continuation is evidenced?'
        result = f'Source {action} {code(site.text)} with {args}. Callee execution is open'
        if name in WRITE_VERBS:
            question = (f'What does {code(site.text)} attempt on {code(receiver or name)}, and what evidence '
                        'separates reaching that call, normal return, and a durable write?')
            result += '. A write-shaped call alone leaves completion and durability open'
        if details['literals']:
            question += f' What does {literal_text(details["literals"])} supply to the call?'
        self.profile.add('invocation', name, result + '.', question, parts(
            invocation=span(site), condition=lines((item[2] for item in site.premises))),
            [subject(name, called_by, [outcome(condition, 'call', result, span(site))])],
            discriminator=location(site))

    def exit(self, event):
        site, name, details = event.site, event.name, event.details
        owner = site_owner(site, self.profile.path)
        destination = f'the {code(details["label"])} labeled continuation' if details['label'] else code(owner)
        expression = details['expression']
        action = code(name + (' ' + expression if expression else ''))
        question = (f'Under which source conditions does {destination} reach {action}, '
                    'and which local continuation does that select?')
        if details['literals']:
            question += f' What does {literal_text(details["literals"])} contribute to this result?'
        condition = premise_text(site.premises)
        outcomes = [outcome(condition, 'call', action, span(site))]
        if (choices := details.get('choices')) and all(choices):
            test, yes, no = choices
            outcomes = [outcome(f'{condition} and `{test}` is {str(holds).lower()}', 'call',
                                f'Returns {code(value)} if evaluation completes', span(site))
                        for holds, value in ((True, yes), (False, no))]
        self.profile.add('scope-exit', name, f'The source selects {action} in {destination}.', question,
                                    parts(outcome=span(site), condition=lines((item[2] for item in site.premises))),
                                    [subject(name, owner, outcomes)], discriminator=location(site))

    def branch(self, event):
        site, name, details = event.site, event.name, event.details
        owner = site_owner(site, self.profile.path)
        decision = site.lines[0]
        arms = [tuple(row for row in arm if row.site.scope == site.scope) for arm in details['arms']]
        common = set(site.premises)
        branch_name = details['keyword']
        enclosing = lines(item[2] for item in site.premises) if details.get('in_context_suite') else ()
        premises = [premise_text((*site.premises, (name, value, decision))) for value in (True, False)]
        if branch_name not in {'if', 'elif', 'unless'}:
            premises = [f'{code(branch_name)} selects a body for {code(name)}', 'Control takes another route']
        results, actions = [], []
        for i, arm in enumerate(arms):
            route = common | {details['guards'][i]}
            exit_site = next((row for row in arm if row.kind == 'exit' and row.name == details['exits'][i]
                              and set(row.site.premises) == route), None)
            binding_or_call = next((row for row in arm if row.kind in ('assignment', 'call', 'branch')
                                    and set(row.site.premises) == route), None)
            selected = exit_site or binding_or_call
            actions.append(selected)
            if selected:
                effect = {'assignment': 'assign', 'call': 'call', 'exit': 'call'}.get(selected.kind, 'read_only')
                results.append(outcome(premises[i], effect, f'Source reaches {code(selected.site.text)}',
                                       lines(enclosing, (decision,), span(selected.site))))
            elif i == 1 and (continuation := details['continuation']) and not arm and not details['alternateLine']:
                text = 'Skips the selected body'
                if continuation.text:
                    text += f' and continues with {code(continuation.text)}'
                results.append(outcome(premises[i], 'skip', text, lines(enclosing, (decision,), span(continuation))))
        if not results:
            results = [outcome(premises[0], 'read_only', f'Evaluates {code(name)}', span(site))]
        is_early = any(details['exits']) and bool(results)
        kind = 'early-continuation' if is_early else 'condition'
        literals = literal_text(details['literals'])
        question = f'What changes in {code(owner)} when {code(name)} selects each source arm?'
        if is_early:
            following = details['continuation']
            question += ' Which outcome exits early'
            question += f' before {code(following.text)}?' if following and following.text else '?'
        if literals:
            question += f' How does {literals} determine the boundary between the outcomes?'
        subjects = [subject(branch_name, owner, results)]
        if (following := details['continuation']) and following.text and bool(details['exits'][0]) != bool(details['exits'][1]):
            skipping = 0 if details['exits'][0] else 1
            if len(results) == 2:
                proof = lines(results[skipping]['evidenceLines'], span(following))
                subjects.append(subject(following.text, owner, [
                    outcome(premises[skipping], 'skip', f'The early exit bypasses {code(following.text)} in this scope', proof),
                    outcome(premises[1 - skipping], 'read_only',
                            f'{code(following.text)} remains the lexical continuation if intervening work completes normally',
                            lines(enclosing, span(site), span(following)))]))
        self.profile.add(kind, name, f'{code(name)} selects control flow in {code(owner)}.', question, parts(
            condition=span(site), selected=results[0]['evidenceLines'],
            other=results[1]['evidenceLines'] if len(results) > 1 else ()),
            subjects, discriminator=location(site))
        if branch_name in {'if', 'elif'}:
            self.branch_assignments(event, arms, premises)

    def branch_assignments(self, event, arms, premises):
        site = event.site
        detail = event.details
        local = [defaultdict(list), defaultdict(list)]
        for i, arm in enumerate(arms):
            branch_premise = (event.name, i == 0, site.lines[0])
            for write in arm:
                if (write.kind == 'assignment' and not write.details['declared']
                        and write.site.premises[-1:] == (branch_premise,)):
                    local[i][write.details['target']].append(write)
        for target in sorted(local[0].keys() | local[1].keys()):
            choice = next(group[target][0] for group in local if target in group)
            storage, owner = self.value_storage(choice)
            identifier = choice.name
            results = []
            for i, (arm, group) in enumerate(zip(arms, local)):
                for write in group[target]:
                    results.append(outcome(premises[i], 'assign',
                                           f'{code(write.details["operator"])} applies {code(write.details["value"])} to '
                                           f'{code(target)} when assignment completes',
                                           lines(span(site), span(write.site))))
                if group[target] or not choice.details['direct'] or storage not in ('local binding', 'parameter binding'):
                    continue
                # A nested, conditional write or an explicit exit in the arm
                # would make an unconditional preservation claim too strong.
                if any(row.kind in ('exit', 'branch', 'try')
                       or (row.kind == 'assignment' and row.details['target'] == target) for row in arm):
                    continue
                prior = self.prior_write(choice)
                anchor = detail['alternateLine'] if i else (arms[0][0].site.lines[0] if arms[0] else None)
                continuation = detail['continuation']
                anchor = anchor or (continuation.lines[0] if continuation else None)
                if prior and anchor:
                    results.append(outcome(premises[i], 'preserve', f'This arm keeps the prior local {code(target)} binding '
                                           'through the end of the decision', lines(span(site), span(prior.site), (anchor,))))
            if len(results) < 2:
                continue
            evidence = [subject(identifier, owner, results, storage=storage)]
            self.profile.add('conditional-state', identifier, f'{code(event.name)} selects the evidenced assignments '
                             f'or retention of {code(target)} in {code(owner)}.',
                             f'For each outcome of {code(event.name)}, does {code(target)} take a new value or retain '
                             'its previous binding, who owns it, and which lines establish each outcome?',
                             parts(condition=span(site), state=lines(*(row['evidenceLines'] for row in results))),
                             evidence, discriminator=location(site))

    def selection(self, event):
        site, name, details = event.site, event.name, event.details
        owner = site_owner(site, self.profile.path)
        results = []
        for label, line, events in details['cases'][:10]:
            chosen = next((row for row in events if row.kind in ('assignment', 'call', 'exit', 'case-value')), None)
            if chosen:
                effect = {'assignment': 'assign', 'call': 'call', 'exit': 'call'}.get(chosen.kind, 'read_only')
                results.append(outcome(f'{code(name)} selects {code(label)}', effect,
                                       f'The case contains {code(chosen.site.text)}',
                                       lines((line,), span(chosen.site))))
        if results:
            selected = ', '.join(code(label) for label, _, _ in details['cases'][:10])
            self.profile.add('condition', name, f'{code(details["keyword"])} selects source cases in {code(owner)}.',
                             f'What does {code(name)} select for the evidenced cases {selected}, and where is each '
                             'case value or continuation shown?',
                             parts(condition=span(site), cases=lines(*(row['evidenceLines'] for row in results))),
                             [subject(details['keyword'], owner, results)], discriminator=location(site))

    def handler_action_proof(self, action, arm):
        premises = set(action.site.premises)
        proof = [span(action.site), (item[2] for item in action.site.premises)]
        for branch in arm:
            if branch.kind != 'branch':
                continue
            for index, guard in enumerate(branch.details['guards']):
                if guard not in premises:
                    continue
                proof.append(span(branch.site))
                other = 1 - index
                if branch.details['exits'][other]:
                    proof.extend(span(row.site) for row in branch.details['arms'][other] if row.kind == 'exit'
                                 and row.site.scope == action.site.scope and location(row.site) < location(action.site))
        return lines(*proof)

    def exception(self, event):
        site, details = event.site, event.details
        owner = site_owner(site, self.profile.path)
        attempted = [row for row in details['attempted'] if row.kind in ('call', 'assignment', 'exit')]
        ordered = tuple(chain.from_iterable(details['evaluation']))
        phase = {id(row): (group, index) for group, rows in enumerate(details['evaluation'])
                 for index, row in enumerate(rows)}
        openers = {row.details['opener'] for row in ordered if row.kind == 'call'}
        retained = {id(row) for row in ordered}
        attempted = [*ordered, *(row for row in attempted if id(row) not in retained
                                 and not (row.kind == 'call' and row.details['opener'] in openers))][:4]
        labels = evaluation_labels(attempted)
        handler = next((entry for entry in details['handlers'] if entry[0] in ('catch', 'except')), None)
        effects = []
        actions = []
        for row in attempted:
            action = code(labels[id(row)])
            actions.append(action)
            if row.kind == 'assignment':
                storage, row_owner = self.value_storage(row)
                effect = 'assign'
            else:
                receiver = row.details.get('receiver')
                storage, row_owner, effect = None, f'{receiver} (receiver in {owner})' if receiver else owner, 'call'
            position = phase.get(id(row))
            result = (f'Source reaches {action} if its preceding evaluation completes' if position else
                      f'The try body contains {action}. Its reachability and completion depend on evaluation')
            outcomes = [outcome(premise_text(row.site.premises) + ' in the try body', effect if position else 'read_only',
                                result, lines(span(site), span(row.site)))]
            if position and handler:
                group, at = position
                for failure in attempted:
                    prior = phase.get(id(failure))
                    if not (prior and prior[0] == group and can_raise(failure)
                            and failure.site.premises == row.site.premises):
                        continue
                    condition = (f'{invocation_failure(failure, labels[id(failure)])} and '
                                 f'a matching exception transfers control to {handler[0]}')
                    proof = lines(span(failure.site), span(row.site), (handler[2],))
                    if prior[1] < at:
                        skipped = (f'The assignment at {action} does not take place' if row.kind == 'assignment' else
                                   f'The transfer at {action} does not take place' if row.kind == 'exit' else
                                   f'The invocation of {action} is not reached')
                        outcomes.append(outcome(condition, 'skip', skipped, proof))
                    elif prior[1] > at:
                        completed = completes_before_failure(row, labels[id(row)])
                        outcomes.append(outcome(condition, effect, completed, proof))
                    else:
                        outcomes.append(outcome(condition, effect, f'This route reaches {action}, which fails', proof))
            effects.append(subject(row.name, row_owner, outcomes, storage=storage))
        result = []
        for kind, condition, line, arm, exit_kind in details['handlers']:
            entry = (*site.premises, (condition, None, line))
            result.append(outcome(premise_text(entry), 'call', f'Source enters {kind}', lines(item[2] for item in entry)))
            action = next((row for row in arm if row.kind == 'exit'), None) if exit_kind else None
            action = action or next((row for row in arm if row.kind in ('assignment', 'call')), None)
            if action:
                # The action's premises can omit a split with several continuing routes.
                text = (f'The {kind} body contains {code(action.site.text)}. '
                        'Reaching it depends on preceding control flow')
                result.append(outcome(premise_text(action.site.premises), 'read_only', text,
                                      self.handler_action_proof(action, arm)))
        if details['continuation']:
            result.append(outcome('The try statement completes normally', 'call',
                                  'Control reaches the following source continuation',
                                  lines(span(site), (details['continuation'],))))
        if not result:
            return
        start = ', '.join(actions)
        self.profile.add('exception-path', 'try', f'{code(owner)} declares normal and exception-related continuations '
                         + (f'around {start}.' if start else 'at this try statement.'),
                         f'Which {code(owner)} outcomes leave the try normally, enter a matching handler, or run cleanup? '
                         + (f'For {start}, distinguish reaching the action from its completion and cite the continuation.'
                            if start else 'Cite the source for each handler and continuation.'),
                         parts(attempt=lines(span(site), *(span(row.site) for row in attempted[:4])),
                               continuation=lines(*(item['evidenceLines'] for item in result))),
                         [subject('try', owner, result), *effects], discriminator=location(site))

    def binding(self, event):
        site, name, details = event.site, event.name, event.details
        owner = site_owner(site, self.profile.path)
        parameter = event.kind == 'parameter'
        storage = 'parameter binding' if parameter else (
            'declared member' if site.scope and site.scope[-1][0] == 'type' else 'declared binding')
        description = f'{code(owner)} declares {code(name)}'
        question = f'Where is {code(name)} declared, and how is it used in {code(owner)}?'
        rows = [outcome('At the source declaration', 'read_only', description, span(site))]
        if parameter and (default := details['default']):
            question = f'When a caller omits {code(name)}, what default value does {code(owner)} select from {code(default)}?'
            rows = [outcome(f'A caller omits {code(name)} where defaults apply', 'assign',
                            f'The declaration supplies {code(default)}', span(site)),
                    outcome(f'A caller supplies {code(name)}', 'assign',
                            f'The binding uses the supplied argument', span(site))]
            description += f' with default {code(default)}'
        self.profile.add('declaration', name, description + '.', question, parts(declaration=span(site)),
                         [subject(name, owner, rows, storage=storage)], discriminator=location(site))

    def type_declaration(self, event):
        site, name, details = event.site, event.name, event.details
        owner = site_owner(site, self.profile.path)
        description = f'The source declares the {details["declaration"]} {code(name)}'
        if definition := details['definition']:
            description += f' as {code(definition)}'
        question = f'Where does {code(owner)} declare the type {code(name)}, and what type does that declaration describe?'
        self.profile.add('declaration', name, description + '.', question, parts(declaration=span(site)),
                         [subject(name, owner, [outcome('At the type declaration', 'read_only', description, span(site))])],
                         discriminator=location(site))

    def declaration(self, event):
        site, name, details = event.site, event.name, event.details
        owner = site_owner(site, self.profile.path)
        params = details['parameters']
        if event.kind == 'callable':
            description = f'{code(owner)} takes {code(params) if params else "no explicit parameters"}'
            question = f'Which parameters does {code(owner)} declare, and what role do they play in its own source scope?'
        else:
            description = f'The source declares {code(owner)}'
            question = f'Which members or behavior are evidenced inside the declared {code(owner)} scope?'
        self.profile.add('declaration', name, description + '.', question, parts(declaration=span(site)),
                         [subject(name, owner, [outcome('At the source declaration', 'read_only', description, span(site))])],
                         discriminator=location(site))

    def add(self):
        handlers = {'assignment': self.assignment, 'call': self.invocation, 'exit': self.exit,
                    'branch': self.branch, 'selection': self.selection, 'try': self.exception, 'callable': self.declaration,
                    'type': self.declaration, 'type-only': self.type_declaration,
                    'parameter': self.binding, 'binding': self.binding}
        for event in self.events:
            if handler := handlers.get(event.kind):
                handler(event)


@dataclass(frozen=True)
class OutcomeSite:
    action: str
    result: str
    proof: tuple
    role: str
    effect: str = 'call'
    name: str = ''
    storage: str = None
    owner: str = ''
    condition: str = ''
    stage: str = ''


def outcome_key(value):
    return tuple(match[0] for match in SYNTAX['LEX'].finditer(value.replace('`', '').removesuffix(' is true')))


def path_condition(*values):
    clauses = (value.strip().rstrip('.') for value in values)
    return ' and '.join(dict.fromkeys(filter(None, clauses)))


class OutcomeQuestions:
    """Keep the conditions, effects and continuation of one evidenced route together."""

    def __init__(self, profile):
        self.profile = profile
        self.routes = []

    def add(self, condition, owner, proof, sites, *, origin=None, prepared=False):
        sites = tuple(dict.fromkeys(row for row in sites if row and row.action and row.proof))
        if condition and proof and sites:
            self.routes.append((condition, owner, proof, sites, origin, prepared))

    @staticmethod
    def same_site(left, right):
        return outcome_key(left.action) == outcome_key(right.action) and bool(set(left.proof).intersection(right.proof))

    @staticmethod
    def same_facet(left, right):
        return (OutcomeQuestions.same_site(left, right)
                and (left.condition == right.condition or not (left.condition and right.condition))
                and ('input' not in (left.role, right.role) or left.role == right.role)
                and ('failure' not in (left.role, right.role) or left.role == right.role)
                and (left.stage == right.stage or not (left.stage and right.stage)))

    @staticmethod
    def facet_detail(site):
        return bool(site.condition), bool(site.storage), site.role == 'continuation', bool(site.stage)

    def merge(self):
        groups = defaultdict(list)
        for route in sorted(self.routes, key=lambda route: (not route[5], -len(route[3]))):
            condition, owner, proof, sites, origin, prepared = route
            bucket = groups[outcome_key(condition), owner]
            matches = []
            for index, (_, _, others, previous, prior_origin, was_prepared) in enumerate(bucket):
                if origin is not None and prior_origin is not None and origin != prior_origin:
                    continue
                if not (prepared or was_prepared) or not set(proof).intersection(others):
                    continue
                aligned = [(left, right) for left in sites for right in previous
                           if left.role != 'input' and right.role != 'input' and self.same_site(left, right)]
                if aligned and all((left.effect == 'skip') == (right.effect == 'skip') for left, right in aligned):
                    matches.append(index)
            if len(matches) != 1:
                bucket.append(route)
                continue
            index = matches[0]
            condition, owner, retained_proof, previous, prior_origin, was_prepared = bucket[index]
            merged = list(previous)
            for site in sites:
                match = next((i for i, existing in enumerate(merged) if self.same_facet(site, existing)), None)
                if match is None:
                    merged.append(site)
                elif self.facet_detail(site) > self.facet_detail(merged[match]):
                    merged[match] = site
            bucket[index] = (condition, owner, tuple(lines(retained_proof, proof)), tuple(merged),
                             prior_origin or origin, was_prepared or prepared)
        return chain.from_iterable(groups.values())

    def project(self):
        for condition, owner, proof, sites, origin, _ in self.merge():
            grouped = defaultdict(list)
            grounded = []
            for site in sites:
                grouped[site.role].extend(site.proof)
                grounded.append(subject(site.name or site.action, site.owner or owner,
                                        [outcome(path_condition(condition, site.condition) if site.condition else condition,
                                                 site.effect, site.result, site.proof)],
                                        storage=site.storage))
            prompts = []
            for role, lead in (
                    ('input', 'earlier evaluation at'), ('selected', 'reaching'), ('failure', 'failure at'),
                    ('state', 'the value of'), ('continuation', 'the continuation at'), ('skipped', 'bypassing')):
                named = list(dict.fromkeys(
                    (f'{code(row.name)} after {code(row.action)}' if role == 'state' and row.effect == 'assign'
                     else code(row.action))
                    for row in sites if row.role == role))
                if named:
                    prompts.append(lead + ' ' + ', '.join(named))
            subject_text = ', '.join(prompts[:-1]) + ', and ' + prompts[-1] if len(prompts) > 2 else ' and '.join(prompts)
            question = f'In {code(owner)}, when {condition}, what do the cited lines establish about {subject_text}?'
            fact = '. '.join(dict.fromkeys(row.result.rstrip('.') for row in sites)) + '.'
            self.profile.add('outcome', condition, fact, question,
                             parts(condition=proof, **{key: lines(value) for key, value in grouped.items()}),
                             grounded, discriminator=origin)


def fact_records(value, context=None, depth=0):
    """Keep nested semantic result records with inherited provenance, if explicit."""
    context = context or {}
    if depth > 16:
        return
    if isinstance(value, list):
        for row in value:
            yield from fact_records(row, context, depth + 1)
    if not isinstance(value, dict):
        return
    has_evidence = bool(list(cite_list(value))) or any(
        name in value for name in ('file', 'sourcePath', 'startLine', 'evidenceLines', 'site', 'lines'))
    merged = dict(context)
    if has_evidence:
        merged.update({key: value[key] for key in (
            'cites', 'sources', 'sourceRefs', 'citations', 'cite', 'file', 'sourcePath', 'startLine',
            'endLine', 'evidenceLines', 'site', 'lines') if key in value})
    for key in ('authority', 'status', 'owner', 'scope', 'condition'):
        if isinstance(value.get(key), str):
            merged[key] = value[key]
    if any(value.get(key) is not None for key in ('text', 'action', 'result', 'label', 'condition', 'actions')):
        yield {**merged, **value}
    for key, row in value.items():
        if key not in ('cites', 'sources', 'sourceRefs', 'citations', 'lines', 'evidenceLines', 'site', 'contextRefs'):
            yield from fact_records(row, merged, depth + 1)


def concrete_proof(record, sources, citations):
    found = defaultdict(list)
    specific = record.get('lines') if isinstance(record.get('lines'), dict) else {}
    for ref in list(dict.fromkeys(cite_list(record)))[:48]:
        for path, start, end in citations.get(ref, ()):
            if ref not in specific:
                found[path].extend(for_lines(start, end))
            elif isinstance(specific[ref], (list, tuple)):
                for token in specific[ref]:
                    match = re.fullmatch(r'(\d+)(?:-(\d+))?', str(token))
                    if match:
                        found[path].extend(for_lines(max(start, int(match[1])), min(end, int(match[2] or match[1]))))
    site = record.get('site')
    if isinstance(site, dict):
        first, last = site.get('startLine'), site.get('endLine', site.get('startLine'))
        for ref in [site.get('source'), *cite_list(site)]:
            if isinstance(ref, str) and line_number(first) and line_number(last):
                for path, *_ in citations.get(ref, ()):
                    found[path].extend(anchors(path, ref, citations, first, last))
    raw = record.get('evidenceLines')
    own = field(record, 'file', 'sourcePath')
    if own:
        found[own].extend(for_lines(record.get('startLine'), record.get('endLine', record.get('startLine'))))
        if isinstance(raw, (tuple, list)):
            found[own].extend(value for value in raw if line_number(value))
    elif isinstance(raw, (tuple, list)) and len(found) == 1:
        only = next(iter(found))
        found[only].extend(value for value in raw if line_number(value))
    relevant = {path: lines(value for value in value_list if len(sources.get(path, {}).get(value, ())) == 1)
                for path, value_list in found.items()}
    return {path: value for path, value in relevant.items() if value}


def prepared_records(packet):
    compact = packet.get('preparedFacts')
    if not isinstance(compact, dict) or not isinstance(compact.get('dictionary'), dict):
        yield from fact_records(compact)
    else:
        dictionary = compact['dictionary']
        for record in fact_records(compact.get('propositions')):
            yield {key: dictionary.get(str(value), value) if key in (
                       'text', 'condition', 'authority', 'scope', 'uncertainty') and isinstance(value, (str, int)) else value
                   for key, value in record.items()}
    # Path packets carry semantics in their member roles, which a recursive
    # proposition walk would lose. PreparedOutcomes projects those packets.
    for key in PREPARED_PROPOSITION_KEYS:
        yield from fact_records(packet.get(key))


def project_prepared(packet, profiles, sources, citations, limits):
    for index, record in enumerate(prepared_records(packet)):
        if index >= MAX_PREPARED_ROWS:
            limits['PREPARED_FACT_LIMIT'] += 1
            break
        proof = concrete_proof(record, sources, citations)
        if not proof:
            if record.get('state') and record.get('storage'):
                limits['UNBOUND_FAILURE_STATE'] += 1
            continue
        shape = field(record, 'kind', 'type', 'state')
        action = field(record, 'action', 'text', 'result', 'label')
        if not action and isinstance(record.get('actions'), list):
            action = short(', '.join(item for item in record['actions'] if isinstance(item, str)))
        if not action:
            continue
        condition = field(record, 'condition').rstrip('.') or 'the source conditions attached to this prepared record hold'
        quality = field(record, 'status', 'authority')
        uncertainty = field(record, 'uncertainty', 'reason', 'missingWitness')
        effect = EFFECTS.get(shape, 'attempt_write' if shape.lower().replace('_', '-') in WRITE_KINDS else 'read_only')
        category = ('write-attempt' if effect == 'attempt_write' else
                    'prepared-outcome' if effect != 'read_only' else 'prepared-evidence')
        if uncertainty:
            action += f' Evidence limit — {uncertainty}'
        if quality:
            action += f' [{quality}]'
        for path, evidence in proof.items():
            owner = field(record, 'owner', 'scope') or f'{path} (prepared source evidence)'
            topic = field(record, 'name', 'label', 'target') or shape or 'prepared source'
            statement = action.rstrip('.')
            if effect == 'attempt_write':
                question = (f'Under {condition}, which cited lines establish that {code(owner)} reaches the '
                            f'{topic} attempt, and what does the source establish about its completion?')
            else:
                question = f'What does {code(owner)} establish about {topic} when {condition}?'
            if len(proof) > 1:
                statement += '. This file supplies part of the prepared evidence'
            storage = field(record, 'storage')
            subject_name = field(record, 'name') or topic
            profiles[path].add(category, topic, statement + '.', question, parts(preparedEvidence=evidence),
                               [subject(subject_name, owner, [outcome(condition, effect, statement, evidence)],
                                        storage=storage or None)])


def records(value, *, limit=12):
    if isinstance(value, dict):
        return (value,)
    if isinstance(value, list):
        return tuple(row for row in value[:limit] if isinstance(row, dict))
    return ()


class PreparedOutcomes:
    TRANSFERS = {'LOCAL', 'CALLABLE_RETURN', 'CALLER_RETURN', 'CALLBACK_RETURN', 'THROW', 'INDEPENDENT',
                 'ENTRY_RETURN', 'ENTRY_THROW', 'ENTRY_COMPLETION'}

    def __init__(self, questions, sources, citations):
        self.questions, self.sources, self.citations = questions, sources, citations

    def proof(self, record):
        refs = tuple(dict.fromkeys(cite_list(record)))
        # A visible line in one alias cannot stand in for a missing alias.
        if len(refs) > 48:
            return {}
        proof = concrete_proof(record, self.sources, self.citations)
        if not proof:
            return {}
        for ref in refs:
            expected = record.get('lines')
            by_alias = {'cites': [ref], **({'lines': expected} if isinstance(expected, dict) else {})}
            local = concrete_proof(by_alias, self.sources, self.citations)
            proof = {path: evidence for path, evidence in proof.items() if path in local}
        return proof

    def evidence_site(self, record, role, proof):
        action = field(record, 'action').strip('`')
        stage, kind = field(record, 'stage'), field(record, 'kind')
        owner = field(record, 'owner')
        if not action or '…' in action:
            return None

        def facet(result, role, effect='call', name='', storage=None):
            condition = field(record, 'condition') if role != 'failure' else ''
            if condition:
                result += f' under the cited site condition ({condition.rstrip(".")})'
            return OutcomeSite(action, result, proof, role, effect, name, storage, owner, condition, stage)

        if role == 'skipped' or stage == 'SITE_SKIPPED':
            conditional = ' if it would otherwise be reached' if record.get('conditional') else ''
            site = record.get('site') or {}
            where = f' at line {proof[0]}' if len(proof) == 1 and site.get('startLine') == proof[0] else ''
            return facet(f'This route bypasses {code(action)}{where}{conditional}', 'skipped', 'skip')
        if role == 'failure':
            return facet(f'The cited route describes failure at {code(action)}', 'failure')
        if role == 'fallback':
            target = re.match(rf'({SYNTAX["WORD"]})\s*=(?!=)', action)
            value, operand = field(record, 'value'), field(record, 'operand')
            if not (target and value and operand and record.get('availability') == 'REACHES_OUTCOME_OPERAND'):
                return None
            result = f'The cited {operand} uses {code(value)} from the handler assignment {code(action)}'
            return facet(result, 'state', 'assign', target[1], 'local binding')
        if role != 'before' and (role == 'continuation' or kind in self.TRANSFERS or stage == 'RETURN_SITE'):
            boundary = ' within the callback' if kind == 'CALLBACK_RETURN' else ''
            relation = (f'The independent continuation can separately reach {code(action)}' if kind == 'INDEPENDENT'
                        else f'The cited route selects {code(action)}{boundary}')
            return facet(relation, 'continuation')
        before = ' before the decision' if role == 'before' else ''
        role = 'input' if before else 'selected'
        if stage == 'WRITE_REACHED':
            return facet(f'The cited route reaches the write site {code(action)}{before}', role, 'attempt_write')
        lead = {'SOURCE_EVALUATION_COMPLETED': 'includes normal evaluation of', 'AWAIT_RESUMED': 'resumes from awaiting',
                'ATTEMPTED': 'attempts', 'SITE_REACHED': 'reaches the source site'}.get(stage, 'can reach the source site')
        return facet(f'The cited route {lead} {code(action)}{before}', role)

    def add(self, decision, owner, condition, sites, *, required=1, premises=()):
        if not condition or '…' in condition:
            return
        proof = self.proof(decision)
        for premise in premises:
            added = self.proof(premise)
            proof = {path: lines(evidence, added[path]) for path, evidence in proof.items() if path in added}
        if not proof:
            return
        resolved = [(row, role, self.proof(row)) for row, role in sites]
        for path, evidence in proof.items():
            facets = [self.evidence_site(row, role, tuple(bound[path])) if path in bound else None
                      for row, role, bound in resolved]
            if len(facets) < required or not all(facets[:required]):
                continue
            continuing = {(outcome_key(row.action), row.proof, row.owner) for row in facets
                          if row and row.role == 'continuation'}
            facets = [row for row in facets if row and not (
                row.role == 'selected' and row.stage in ('', 'SITE_REACHED') and not row.condition
                and (outcome_key(row.action), row.proof, row.owner) in continuing)]
            self.questions[path].add(condition, owner or f'{path} (prepared source evidence)', tuple(evidence), facets,
                                     prepared=True)


    def branch(self, row):
        owner, test = field(row, 'scope'), field(row, 'condition')
        if not test:
            return
        condition = path_condition(field(row, 'premise'), test)
        transfer = row.get('continuation')
        sites = [(item, key) for key in ('before', 'selected') for item in records(row.get(key), limit=4)]
        if isinstance(transfer, dict) and field(transfer, 'kind') in self.TRANSFERS:
            sites.append((transfer, 'continuation'))
        sites.extend((item, 'skipped') for item in records(row.get('skipped'), limit=4))
        self.add(row, owner, condition, sites, required=0)

    def operation(self, row):
        decision, target = row.get('decision'), row.get('outcome')
        if not isinstance(decision, dict) or not isinstance(target, dict):
            return
        owner, test = field(decision, 'scope'), field(decision, 'condition')
        if test and row.get('relation') != 'FAILURE_PREVENTS_OUTCOME' and target.get('stage') != 'SITE_SKIPPED':
            condition = path_condition(field(decision, 'premise'), test, field(target, 'condition'))
            sites = [({**target, 'condition': ''}, 'selected'),
                     *((item, 'selected') for item in records(row.get('continuationSites'), limit=2))]
            continuations = records(row.get('entryContinuations'), limit=2)
            if len(continuations) == 1:
                sites.append((continuations[0], 'continuation'))
            self.add(decision, owner, condition, sites)
        for alternative in records(row.get('alternatives'), limit=4):
            condition = path_condition(field(alternative, 'premise'), field(alternative, 'condition'))
            self.add(alternative, owner, condition, [({**alternative, 'condition': ''}, 'continuation')])
        for failure in (*records(row.get('preventions')), *records(row.get('callbackRoutes'))):
            availability = field(failure, 'availability')
            if availability not in ('SKIPPED_ON_FAILURE', 'REACHABLE_AFTER_HANDLER', 'SEPARATE_COMPLETION') and not (
                    not availability and field(failure, 'kind') in ('ENTRY_THROW', 'CALL_FAILURE', 'AWAIT_FAILURE')):
                continue
            condition = path_condition(field(failure, 'premise'), field(failure, 'triggerCondition', 'condition'))
            if not condition:
                continue
            # The target's stage and condition describe the primary route.
            # The callback relation supplies what can happen on this route.
            successor = {**target, 'stage': '', 'condition': ''}
            if availability == 'SEPARATE_COMPLETION':
                successor.update(kind='INDEPENDENT')
                role = 'continuation'
            elif availability == 'REACHABLE_AFTER_HANDLER':
                successor.update(condition='the cited handler completes its continuation normally')
                role = 'selected'
            else:
                role = 'skipped'
            self.add(failure, owner, condition, [(failure, 'failure'), (successor, role)], required=2)

    def partial_condition_path(self, row, owner, condition, sites):
        """Cite the listed roles without treating them as one evidenced route."""
        if not condition or '…' in condition:
            return
        limit = 'Compatibility with earlier path conditions still needs verification.'
        labels = [(action, role, f'{code(action)} for possible bypass' if role == 'skipped' else code(action))
                  for text, role in dict.fromkeys(sites) if (action := short(text)) and '…' not in action]
        result = f'The partial record lists the local condition {code(condition)}'
        if labels:
            result += ' and names ' + ', '.join(label for _, _, label in labels)
        result += '. ' + limit
        for path, evidence in self.proof(row).items():
            scope = owner or f'{path} (prepared source evidence)'
            question = (f'In {code(scope)}, what does the partial record list, and what is needed to verify '
                        'that the local conditions can hold on a single path?')
            subjects = [
                subject(action, scope, [outcome(condition, 'skip' if role == 'skipped' else 'read_only',
                                                f'The partial record lists {label}. {limit}', evidence)])
                for action, role, label in labels]
            self.questions[path].profile.add('source-boundary', condition, result, question, parts(condition=evidence),
                                             subjects or [subject('local conditions', scope, [
                                                 outcome(condition, 'read_only', result, evidence)])])

    def condition_path(self, row, owner):
        condition = field(row, 'condition')
        owner = field(row, 'scope') or owner
        actions, skips = row.get('actions'), row.get('skip')
        if not isinstance(actions, list):
            return
        sites = []
        for action in actions[:4]:
            if not isinstance(action, str):
                continue
            role = 'skipped' if isinstance(skips, list) and action in skips else (
                'continuation' if re.match(r'`?(return|throw|raise)\b', action) else 'selected')
            sites.append((action, role))
        if row.get('partial') is True:
            self.partial_condition_path(row, owner, condition, sites)
        else:
            self.add(row, owner, condition, [({**row, 'action': action}, role) for action, role in sites],
                     required=len(sites))

    def effect_paths(self, row, owner):
        labels = {
            'AWAIT_FULFILLED': 'the await of {action} fulfills',
            'AWAIT_FAILED': 'awaiting {action} throws or rejects',
            'CATCH_COMPLETED': 'the cited handler completes normally',
        }
        for variant in records(row.get('alternatives'), limit=4):
            premises = records(variant.get('premises'), limit=8)
            if not isinstance(variant.get('premises'), list) or len(premises) != len(variant['premises']):
                continue
            conditions = []
            for premise in premises:
                kind = field(premise, 'kind')
                action = field(premise, 'action').strip('`')
                if kind in labels and (action or kind == 'CATCH_COMPLETED'):
                    conditions.append(labels[kind].format(action=code(action)))
                elif kind == 'BRANCH' and action and type(premise.get('holds')) is bool:
                    conditions.append(f'{code(action)} is {str(premise["holds"]).lower()}')
                else:
                    break
            else:
                qualified = {'AWAIT_FULFILLED', 'CATCH_COMPLETED'} & {premise.get('kind') for premise in premises}
                if qualified:
                    fallbacks = [(fallback, 'fallback') for fallback in records(variant.get('fallbacks'), limit=2)]
                    self.add(row, field(row, 'scope', 'owner') or owner, path_condition(*conditions),
                             [(row, 'continuation'), *fallbacks], premises=premises)

    def project(self, packet):
        branches = records(packet.get('branchContexts'))
        operations = (*records(packet.get('operationOutcome')), *records(packet.get('operationOutcomes')))
        for row in branches:
            self.branch(row)
        for row in operations:
            self.operation(row)
        requirement = packet.get('requirement')
        owner = field(requirement, 'entrySymbol') if isinstance(requirement, dict) else ''
        for row in records(packet.get('sourceEffects'), limit=4):
            self.effect_paths(row, owner)
        for row in records(packet.get('conditionPaths')):
            if row.get('partial') is True or not (branches or operations):
                self.condition_path(row, owner)


def evaluate(catalog):
    retained_ranges = defaultdict(list)
    sources, citations, limits = collect_sources(catalog, {}, retained_ranges=retained_ranges)
    profiles = {path: Profile(path) for path in sorted(sources)}
    questions = {path: OutcomeQuestions(profile) for path, profile in profiles.items()}
    per_source = {}
    for path, profile in profiles.items():
        if ranges := retained_ranges.get(path):
            chunks, omissions = PROFILE_SOURCES['profile_fragments'](
                sources[path], ranges, fragments, MAX_FILE_BYTES)
        else:
            numbered_chunks, omissions = fragments(sources[path])
            chunks = [(first, raw, first == 1) for first, raw in numbered_chunks]
        for first, raw, file_scope in chunks:
            events, issues = SYNTAX['parse'](path, raw, first)
            SourceProfiles(profile, events, file_scope=file_scope).add()
            omissions.update(issues)
        if omissions:
            per_source[path] = dict(sorted(omissions.items()))
    PreparedOutcomes(questions, sources, citations).project(catalog)
    for question_set in questions.values():
        question_set.project()
    project_prepared(catalog, profiles, sources, citations, limits)
    for path, profile in profiles.items():
        if not profile.facts:
            available = next((line for line, text in sorted(sources[path].items())
                              if len(text) == 1 and next(iter(text)).strip()), None)
            if available:
                reason = 'This source excerpt has no supported behavioral projection.'
                profile.add('source-boundary', 'retained source', reason,
                            'What behavior can the retained line establish, and where is additional source evidence needed?',
                            parts(source=(available,)), [subject('retained source', path,
                                                                 [outcome('At the retained excerpt', 'read_only', reason,
                                                                          (available,))])])
        if len(profile.facts) > MAX_FACTS:
            per_source.setdefault(path, {})['SOURCE_FACT_LIMIT'] = len(profile.facts) - MAX_FACTS
    candidates = {path: profile.data() for path, profile in profiles.items() if profile.facts}
    selected = bounded(candidates, MAX_PROFILE_BYTES)
    for path, row in candidates.items():
        omitted = len(row['facts']) - len(selected.get(path, {}).get('facts', ()))
        if omitted:
            per_source.setdefault(path, {})['OPERATION_PROFILE_BYTE_LIMIT'] = omitted
    return {'formatVersion': 2, 'factProfiles': selected,
            'coverage': {'authority': 'RETAINED_SOURCE_AND_PREPARED_EVIDENCE',
                         'runtimeProof': 'UNAVAILABLE', 'limits': dict(sorted(limits.items())), 'sources': per_source}}


def bounded(profiles, byte_budget):
    """Keep the original author packet within its budget, sampling each source."""
    selected = {}
    positions = {path: iter(row['facts']) for path, row in profiles.items()}
    used = 0
    while positions and used < byte_budget:
        for path, iterator in list(positions.items()):
            item = next(iterator, None)
            if item is None:
                del positions[path]
                continue
            if path in selected:
                size = len(encode(item).encode()) + 1
            else:
                size = len(encode({path: {**profiles[path], 'facts': [item]}}).encode()) + 1
            if used + size > byte_budget:
                del positions[path]
                continue
            selected.setdefault(path, {**profiles[path], 'facts': []})['facts'].append(item)
            used += size
    return selected
