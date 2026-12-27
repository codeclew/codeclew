"""Inventory calls and analysis cutoffs in a frozen documentation operation."""

from collections import defaultdict, deque
import hashlib
from pathlib import Path
import re
import runpy


HERE = Path(__file__).resolve().parent
HTTP = runpy.run_path(str(HERE / 'operation_http_contracts.py'))
PROFILES, HTTP_SOURCE = HTTP['PROFILES'], HTTP['HTTP']
SYNTAX = HTTP_SOURCE['SYNTAX']
SCHEMA = 'codeclew-operation-call-gaps/1.0'
MAX_SITES = 128
MAX_SITE_BYTES = 80 * 1024
MAX_WINDOWS = 32
MAX_WINDOW_BYTES = 640
MAX_CUTOFF_POSITIONS = 16
MAX_FRAGMENTS = 256
STATUSES = ('EXPLAINED', 'UNSUPPORTED_OR_AMBIGUOUS', 'KNOWN_CUTOFF')
SCAN_LIMITS = {'SOURCE_LINE_LIMIT': 'source_lines', 'SOURCE_FILE_LIMIT': 'source_inputs',
               'SOURCE_BYTE_LIMIT': 'source_inputs', 'SOURCE_FILE_BYTE_LIMIT': 'source_files'}

def digest(value):
    return 'sha256:' + hashlib.sha256(PROFILES['encode'](value).encode()).hexdigest()


def site_id(service, key):
    return 'call-' + digest((service, key))[7:31]


def position(src, event):
    start, stop = event.details['start'], event.details['stop']
    if event.kind == 'http-callback':
        previous = start - 1
        if src.language == '.java':
            parent = next(i for i in range(start - 1, 0, -1) if src.word(i) == '('
                          and src.pairs.get(i, 0) > start and src.tokens[i - 1].kind == 'word')
            previous = parent - 1
        elif src.word(previous) == ')' and previous in src.reverse:
            previous = src.reverse[previous] - 1
        elif src.word(previous) == '(':
            previous -= 1
        name, callee, end = event.name.rsplit('.', 1)[-1], src.tokens[previous], src.tokens[src.pairs[start]]
    else:
        name, end = event.name, src.tokens[stop - 1]
        if 'callee' in event.details:
            callee = src.tokens[event.details['callee']]
        else:
            callee = src.tokens[src.reverse[stop - 1] - 1]
    column = callee.start - src.offsets[callee.line - src.first] + 1
    end_column = end.end - src.offsets[end.last - src.first] + 1
    return (src.path, callee.line, column, name), (end.last, end_column)


class InventorySource(HTTP_SOURCE['Source']):
    """Use retained syntax even when the behavioral walker would stop at an exit."""

    def __init__(self, path, text, first):
        self.dropped = set()
        self.unsurveyed = set()
        super().__init__(path, text, first, inventory=True)

    def event(self, kind, a, b, scope, premises, name, **details):
        if kind == 'http-callback' and a not in self.pairs:
            # Partial retained syntax has no callback end to cite.
            return
        count = len(self.events)
        super().event(kind, a, b, scope, premises, name, **details)
        if len(self.events) == count and kind in ('call', 'http-callback'):
            event = SYNTAX['Event'](kind, None, name, {'start': a, 'stop': b, **details})
            self.dropped.add(position(self, event)[0])

    def walk_block(self, a, end, scope, premises, depth):
        if a < end and depth >= SYNTAX['MAX_NESTING']:
            self.unsurveyed.add((self.tokens[a].line, self.tokens[end - 1].last))
        return super().walk_block(a, end, scope, premises, depth)

    def branch(self, a, end, scope, premises, depth):
        _, header = self.condition(a, end)
        self.calls(a + 1, header, scope, premises, depth, embedded=True)
        return super().branch(a, end, scope, premises, depth)

    def calls(self, a, b, scope, premises, depth, **options):
        super().calls(a, b, scope, premises, depth, **options)
        # Indirect callee forms are observations with no selected receiver or target.
        for i in range(a + 1, b):
            if self.word(i) != '(' or (close := self.pairs.get(i, b)) >= b:
                continue
            previous = self.word(i - 1)
            if previous == '?.' and i >= a + 2 and self.tokens[i - 2].kind == 'word':
                name, callee = self.word(i - 2), i - 2
            elif previous in (')', ']') and (left := self.reverse.get(i - 1, 0)) > a:
                name, callee = '(indirect)', left
            else:
                continue
            self.event('call', callee, close + 1, scope, premises, name, callee=callee, wholeStatement=False)

    def statement(self, a, b, scope, premises, depth, implied_return=False):
        if a < b and depth >= SYNTAX['MAX_NESTING']:
            self.limits.add('SOURCE_NESTING_LIMIT')
            self.unsurveyed.add((self.tokens[a].line, self.tokens[b - 1].last))
            return None
        # Bodyless declaration signatures are not executable calls.
        head = self.callable(a, b, scope)
        if head and head[0] == 'callable' and (
                self.word(a) == 'fun' or
                (not implied_return and scope and scope[-1][0] == 'type'
                 and self.language in ('.java', '.kt', '.kts'))):
            return None
        return super().statement(a, b, scope, premises, depth, implied_return)


def bounds(report, code, count, unit, *, unknown=True, positions=()):
    report.append({'reason': code, 'observedOmitted': count, 'unit': unit,
                   'additionalOmissionsUnknown': unknown, **({'positions': positions} if positions else {})})


def position_record(service, key):
    file, line, column, name = key
    return {'siteId': site_id(service, key), 'file': file, 'line': line, 'column': column, 'callee': name}


def source_candidates(catalog, cutoffs, unavailable, *, source_type=InventorySource):
    variants, citations, issues = PROFILES['collect_sources'](catalog, {})
    for code, count in sorted(issues.items()):
        if code in SCAN_LIMITS:
            bounds(cutoffs, code, count, SCAN_LIMITS[code])
        else:
            unavailable.append({'reason': code, 'count': count})
    if not variants:
        unavailable.append({'reason': 'RETAINED_SOURCE_UNAVAILABLE'})
    fragments, included, omitted = defaultdict(list), 0, 0
    scanned = []
    for path, lines in sorted(variants.items()):
        chunks, issues = PROFILES['fragments'](lines)
        for code, count in sorted(issues.items()):
            if code in SCAN_LIMITS:
                bounds(cutoffs, code, count, SCAN_LIMITS[code])
            else:
                unavailable.append({'reason': code, 'count': count, 'file': path})
        if SYNTAX['language'](path) not in SYNTAX['SUPPORTED']:
            unavailable.append({'reason': 'SOURCE_LANGUAGE_UNAVAILABLE', 'file': path})
        for first, text in chunks:
            if included >= MAX_FRAGMENTS:
                omitted += 1
                continue
            fragments[path].append((first, text.split('\n')))
            included += 1
            if SYNTAX['language'](path) not in SYNTAX['SUPPORTED']:
                continue
            try:
                scanned.append(source_type(path, text, first))
            except (IndexError, RecursionError, ValueError):
                unavailable.append({'reason': 'SOURCE_SYNTAX_UNAVAILABLE', 'file': path, 'startLine': first})
    if omitted:
        bounds(cutoffs, 'SOURCE_FRAGMENT_LIMIT', omitted, 'source_fragments')
    return variants, citations, fragments, scanned


def syntax_scope(catalog, sources, unavailable):
    symbol, file = HTTP['operation_entry'](catalog)
    selected = defaultdict(set)
    if 'numberedCode' in catalog:
        return 'RETAINED_EXCERPTS', selected
    entry = HTTP_SOURCE['selected_callable'](sources, HTTP_SOURCE['callable_identity'](symbol), file, ()) if symbol else None
    if entry:
        src, event = entry
        # A name match cannot establish a JVM descriptor. Only the empty
        # parameter list can be checked directly against the declaration.
        if '(' in symbol and (not symbol.partition('(')[2].startswith(')') or event.details['parameters'].strip()):
            unavailable.append({'reason': 'ENTRY_SIGNATURE_UNVERIFIED', 'file': src.path})
            return 'ENTRY_UNBOUND', selected
        selected[src].add(event.site.scope)
        return 'LEXICAL_ENTRY_CANDIDATE', selected
    unavailable.append({'reason': 'OPERATION_ENTRY_SYNTAX_UNAVAILABLE', **({'file': file} if file else {})})
    return 'ENTRY_UNBOUND', selected


def source_window(key, end, fragments):
    path, line, column, _ = key
    for first, lines in fragments.get(path, ()):
        if not first <= line < first + len(lines):
            continue
        begin, stop = max(first, line - 1), min(first + len(lines), end + 2, line + 3)
        text = '\n'.join(lines[begin - first:stop - first])
        if len(text.encode()) <= MAX_WINDOW_BYTES:
            return {'startLine': begin, 'endLine': stop - 1, 'text': text, 'clipped': end >= stop}
        content = lines[line - first]
        start = max(0, column - 81)
        excerpt = content[start:column + 80]
        return {'startLine': line, 'endLine': line, 'startColumn': start + 1,
                'text': excerpt.encode()[:MAX_WINDOW_BYTES].decode(errors='ignore'), 'clipped': True}
    return None


class HttpDiagnostics:
    def __init__(self):
        self.dispatched = defaultdict(set)
        self.cutoffs = defaultdict(set)
        self.callbacks = defaultdict(set)

    def __call__(self, reason, src, event, request):
        key, _ = position(src, event)
        if request is not None:
            partial = (request.method.kind != 'method' or request.destination.kind != 'destination'
                       or not request.destination.detail or re.fullmatch(r'\{[^{}]+\}', request.destination.detail)
                       or request.headers_partial)
            self.dispatched[key].add('PARTIAL_HTTP_CONTRACT' if partial else 'SUPPORTED_HTTP_CONTRACT')
        elif event.kind == 'http-callback':
            self.callbacks[reason].add(key)
        else:
            self.cutoffs[reason].add(key)


def upstream(catalog, cutoffs, unavailable):
    for field, unit in (('omittedOptionalRanges', 'source_ranges'), ('omittedPreparedFacts', 'prepared_facts')):
        if type(count := catalog.get(field)) is int and count > 0:
            bounds(cutoffs, field, count, unit, unknown=False)
    for counts in (catalog.get('preparationOmissions') or {}).values():
        if not isinstance(counts, dict):
            continue
        for field, unit in (('facts', 'prepared_facts'), ('declarations', 'reached_declarations')):
            if type(count := counts.get(field)) is int and count > 0:
                bounds(cutoffs, 'PREPARATION_' + field.upper() + '_LIMIT', count, unit, unknown=False)
        if type(count := counts.get('unbound')) is int and count > 0:
            unavailable.append({'reason': 'UNBOUND_PREPARED_FACTS', 'count': count})
    limits = set()
    for row in (catalog.get('facts') or {}).values():
        if isinstance(row, dict):
            limits.update(row.get('factLimits', ()))
    for code in sorted(limits):
        if code.endswith(('_LIMIT', '_DEADLINE')):
            if not (code == 'REACHED_DECLARATION_LIMIT' and any(
                    row['unit'] == 'reached_declarations' for row in cutoffs)):
                bounds(cutoffs, code, None, 'items')
        else:
            unavailable.append({'reason': code})


def balanced(rows):
    by_priority = defaultdict(lambda: defaultdict(deque))
    for row in rows:
        rank, _, site, *_ = row
        by_priority[rank][site['region']].append(row)
    for rank in sorted(by_priority):
        queue = deque(values for _, values in sorted(by_priority[rank].items()))
        while queue:
            group = queue.popleft()
            yield group.popleft()
            if group:
                queue.append(group)


def evaluate(catalog):
    cutoffs, unavailable = [], [{'reason': 'COMPILER_CALL_EVIDENCE_UNAVAILABLE'}]
    service = catalog.get('service', '')
    upstream(catalog, cutoffs, unavailable)
    variants, citations, fragments, scanned = source_candidates(catalog, cutoffs, unavailable)
    mode, selected = syntax_scope(catalog, scanned, unavailable)
    sites, dropped = {}, set()
    routines = set()
    for src in scanned:
        def in_scope(event):
            scope = HTTP_SOURCE['current_callable'](event.site.scope)
            return scope in selected[src] or mode == 'RETAINED_EXCERPTS'

        for code in sorted(src.limits):
            if code == 'SOURCE_NESTING_LIMIT':
                positions = [{'file': src.path, 'startLine': first, 'endLine': last}
                             for first, last in sorted(src.unsurveyed)[:MAX_CUTOFF_POSITIONS]]
                bounds(cutoffs, code, len(src.unsurveyed), 'source_regions', positions=positions)
            elif code != 'SOURCE_EVENT_LIMIT':
                unavailable.append({'reason': code, 'file': src.path, 'startLine': src.first})
        if 'SOURCE_EVENT_LIMIT' in src.limits:
            dropped.update(src.dropped)
            if not src.dropped:
                bounds(cutoffs, 'SOURCE_EVENT_LIMIT', None, 'call_sites')
        routines.update((src.path, event.site.lines[0], event.name)
                        for event in src.callables if in_scope(event))
        for event in src.events:
            if event.kind in ('call', 'http-callback') and in_scope(event):
                key, end = position(src, event)
                scope = HTTP_SOURCE['current_callable'](event.site.scope)
                region = (src.path, scope[-1][2] if scope else src.first)
                site = sites.setdefault(key, {'ends': set(), 'provenance': {'SYNTAX'}, 'region': region})
                site['ends'].add(end)
    diagnostics = HttpDiagnostics()
    HTTP['diagnose'](catalog, [(path, first, '\n'.join(lines)) for path, rows in fragments.items()
                               for first, lines in rows], diagnostics)
    explained = diagnostics.dispatched
    skipped = defaultdict(set)
    for reason in sorted(diagnostics.cutoffs.keys() | diagnostics.callbacks.keys()):
        pending = set(key for key in diagnostics.cutoffs[reason] if key in sites and key not in explained)
        callbacks = set(key for key in diagnostics.callbacks[reason] if key in sites and key not in explained)
        if pending or callbacks:
            bounds(cutoffs, reason, len(pending | callbacks), 'observed_call_sites',
                   positions=[position_record(service, key) for key in sorted(pending | callbacks)[:MAX_CUTOFF_POSITIONS]])
            for key in pending | callbacks:
                skipped[key].add(reason)
    dropped.difference_update(sites)
    if dropped:
        bounds(cutoffs, 'SOURCE_EVENT_LIMIT', len(dropped), 'observed_call_sites',
               positions=[position_record(service, key) for key in sorted(dropped)[:MAX_CUTOFF_POSITIONS]])

    counts = dict.fromkeys(STATUSES, 0)
    rows, report_bytes, windows, omitted_windows = [], 0, 0, 0
    ordered = []
    for key, site in sorted(sites.items()):
        statuses = explained.get(key, ())
        if statuses == {'SUPPORTED_HTTP_CONTRACT'}:
            status, reason = 'EXPLAINED', 'SUPPORTED_HTTP_CONTRACT'
        elif statuses:
            status, reason = 'UNSUPPORTED_OR_AMBIGUOUS', 'PARTIAL_HTTP_CONTRACT'
        elif key in skipped:
            status, reason = 'KNOWN_CUTOFF', sorted(skipped[key])[0]
        elif key[-1] == '(indirect)':
            status, reason = 'UNSUPPORTED_OR_AMBIGUOUS', 'INDIRECT_CALL_TARGET_UNRESOLVED'
        else:
            status, reason = 'UNSUPPORTED_OR_AMBIGUOUS', 'NO_BEHAVIORAL_EXPLANATION'
        counts[status] += 1
        rank = (status == 'EXPLAINED', reason == 'NO_BEHAVIORAL_EXPLANATION')
        ordered.append((rank, key, site, status, reason))
    omitted = []
    for _, key, site, status, reason in balanced(ordered):
        path, line, _, _ = key
        end_line = max(site['ends'])[0]
        references = sorted((high - low, ref) for ref, spans in citations.items()
                            for file, low, high in spans if file == path and low <= line <= high)
        row = {**position_record(service, key), 'endLine': end_line, 'status': status, 'reason': reason,
               'provenance': sorted(site['provenance']), 'citations': list(dict.fromkeys(ref for _, ref in references))[:3]}
        size = len(PROFILES['encode'](row).encode())
        if len(rows) >= MAX_SITES or report_bytes + size > MAX_SITE_BYTES:
            omitted.append(key)
            continue
        if status != 'EXPLAINED' and (window := source_window(key, end_line, fragments)):
            window_size = len(PROFILES['encode'](window).encode()) + 16
            if windows < MAX_WINDOWS and report_bytes + size + window_size <= MAX_SITE_BYTES:
                row['sourceWindow'] = window
                size += window_size
                windows += 1
            else:
                omitted_windows += 1
        rows.append(row)
        report_bytes += size
    if omitted:
        bounds(cutoffs, 'INVENTORY_OUTPUT_LIMIT', len(omitted), 'observed_call_sites', unknown=False,
               positions=[position_record(service, key) for key in omitted[:MAX_CUTOFF_POSITIONS]])
    if omitted_windows:
        bounds(cutoffs, 'SOURCE_WINDOW_OUTPUT_LIMIT', omitted_windows, 'source_windows', unknown=False)
    files = sorted(variants)
    scope = {'mode': mode, 'service': service or None, 'files': files, 'retainedLines': sum(len(variants[path]) for path in files),
             'scannedFragments': len(scanned),
             'routines': [{'file': file, 'line': line, 'name': name}
                          for file, line, name in sorted(routines)[:MAX_SITES]], 'routineCount': len(routines),
             'coverage': 'RETAINED_STATIC_EVIDENCE'}
    return {'schema': SCHEMA, 'scope': scope, 'counts': {'observedSites': len(sites), 'listedSites': len(rows),
                                                       'byStatus': counts, 'listedWindows': windows,
                                                       'observedSitesOmittedDuringScan': len(dropped)},
            'sites': rows, 'cutoffs': cutoffs, 'insufficientEvidence': unavailable}
