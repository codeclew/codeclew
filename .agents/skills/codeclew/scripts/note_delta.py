"""Select local Markdown edits from numbered source excerpts and apply one strict patch."""
import argparse
from collections import Counter, defaultdict
from difflib import SequenceMatcher, unified_diff
from itertools import zip_longest
import json
from pathlib import Path
import re
import runpy
import sys

HERE = Path(__file__).parent
PATCH = runpy.run_path(str(HERE / 'note_patch.py'))
REVIEW = runpy.run_path(str(HERE / 'note_dependency_review.py'))
require = PATCH['require']
BULLET = re.compile(r'^([ ]{0,3})[-+*][ \t]+')
REF = re.compile(r'\b(F[1-9]\d*):(\d+(?:-\d+)?(?:,\s*\d+(?:-\d+)?)*)\b')
WORD = re.compile(r'[A-Za-z_$][\w$]*')
CONTROL = re.compile(r'\b(?:if|unless|when|else|switch|case|catch|return|throw|raise|break|continue|exit)\b')
IGNORE = set('if else for while return throw raise break continue try catch finally new const var let val fun def '
             'true false null none this self public private static void string final class import function async await '
             'then and or not with from into over note alt opt loop end par actor participant'.split())


def references(text):
    for match in REF.finditer(text):
        for part in re.finditer(r'(\d+)(?:-(\d+))?', match[2]):
            start = match.start(2) + part.start()
            yield match[1], int(part[1]), int(part[2] or part[1]), start, start + len(part[0])


PROTECTED = re.compile(
    r'<!--.*?(?:-->|\Z)|(?<!\x60)(\x60+)(?!\x60).*?(?<!\x60)\1(?!\x60)'
    r'|\]\((?:\\.|[^()\\\n]|\([^()\n]*\))*\)|\]\[[^\n\]]*\]'
    r'|(?:[A-Za-z][\w+.-]*://|www\.|file:|mailto:)[^\s<>]+'
    r'|[^\s<>]+#F\d+:\d+|(?<!\w)(["\x27])(?:\\.|(?!\2)[^\\\r\n])*\2', re.S)


AMBIGUOUS_RANGE = re.compile(
    r'\bF[1-9]\d*:(?:\d+(?:-\d+)?,\s*)*\d+(?:\s*[\u2010-\u2015\u2212]\s*|\s+-\s*|-\s+)\d+')


def citation_text(text, *, source_section=False):
    """Preserve standalone citation tokens in source lists and mask other literals."""
    protected = []
    for match in PROTECTED.finditer(text):
        if source_section and match[1]:
            width = len(match[1])
            token = match[0][width:-width]
            left, right = text[:match.start()].rstrip(), text[match.end():].lstrip()
            if (REF.fullmatch(token) and (not left or left[-1] in '-*+,;:.' or left.endswith('\x60'))
                    and (not right or right[0] in ',;:.—–-\x60')):
                continue
        protected.append(match.span())
    return PATCH['P']['blank'](text, protected)


def words(text):
    return {word.casefold() for word in WORD.findall(REF.sub('', text))
            if len(word) >= 3 and word.casefold() not in IGNORE}


def labels(block):
    text = block['text']
    if block['kind'] == 'mermaid-message':
        return words(text.partition(':')[2])
    return words(text)


def segments(page):
    # Reuse the protected Markdown parser, including its fence and frontmatter
    # rules. Treat bullet items as numbered items during parsing only.
    lines = PATCH['lines_with_offsets'](page)
    normalized = []
    for _, line, _ in lines:
        heading = PATCH['P']['HEADING'].fullmatch(line)
        if heading and heading[2].strip().casefold() in PATCH['P']['SOURCE_HEADINGS']:
            line = heading[1] + ' References'
        normalized.append(BULLET.sub(r'\g<1>1. ', line))
    blocks, headings, issues = PATCH['parse_blocks']('\n'.join(normalized))
    sources = set()
    level = None
    heading_lines = {i + 1: (len(m[1]), m[2].strip().casefold())
                     for i, (_, line, _) in enumerate(lines)
                     if (m := PATCH['P']['HEADING'].fullmatch(line))}
    for n in range(1, len(lines) + 1):
        if n in heading_lines:
            depth, name = heading_lines[n]
            if level and depth <= level:
                level = None
            if name in PATCH['P']['SOURCE_HEADINGS']:
                level = depth
        if level:
            sources.add(n)
    result = []
    for block in blocks:
        first, last = block['startLine'], block['endLine']
        start = lines[first - 1][0]
        end = lines[last - 1][0] + len(lines[last - 1][1])
        kind = block['kind']
        if kind.startswith('clew-') or kind == 'mermaid-participant':
            continue
        if first in sources:
            if first != last or kind.startswith('mermaid-'):
                continue
            if not REF.search(citation_text(page[start:end], source_section=True)):
                continue
            kind = 'source-reference'
        elif BULLET.match(page[start:end]):
            kind = 'bullet-item'
        result.append(dict(block, start=start, end=end, text=page[start:end], kind=kind))
    return result, issues


def excerpts(record):
    if not record:
        return []
    return [dict(row, file=record.get('file', '')) for row in record.get('ranges', [record])]


def coordinates(rows):
    result = {}
    for row in rows:
        first = row['startLine']
        require(type(first) is int and first > 0, 'INVALID_SOURCE_LINE')
        for n, line in enumerate(row['text'].splitlines(), first):
            require(result.get(n, line) == line, 'CONFLICTING_SOURCE_LINES')
            result[n] = line
    return result


def kotlin_parameter_groups(syntax, start, end):
    """Split only explicit Kotlin type positions, never expression comparisons."""
    groups = []
    first = start
    depth = 0
    mode = 'name'
    previous = None
    for i in syntax.top(start, end):
        word = syntax.word(i)
        if mode == 'type' and word in {'in', 'out', '*'}:
            if not depth or previous not in {'<', ','}:
                return None
        if mode == 'type' and previous == '*' and word not in {',', '>'}:
            return None
        if word == ':' and mode == 'name':
            if previous is None or not WORD.fullmatch(previous):
                return None
            mode = 'type'
        elif word == '<':
            if mode != 'type' or not previous or not WORD.fullmatch(previous):
                return None
            depth += 1
        elif word == '>':
            if not depth or previous in {'<', ',', '.', 'in', 'out'}:
                return None
            depth -= 1
        elif word == ',':
            if depth:
                if previous in {'<', ',', '.', 'in', 'out'}:
                    return None
            else:
                if mode == 'name' or previous in {':', '=', ',', '.'}:
                    return None
                groups.append((first, i))
                first = i + 1
                mode = 'name'
        elif word == '=':
            if mode != 'type' or depth or previous == ':':
                return None
            # A default is an expression. Any following angles are ambiguous.
            mode = 'default'
        elif word in {'<=', '>=', ':'}:
            return None
        elif mode == 'type' and not WORD.fullmatch(word) and word not in {'?', '.', '*', '(', '->'}:
            return None
        previous = word
    if depth or previous in {':', '=', '.'} or (first < end and mode == 'name'):
        return None
    if first < end:
        groups.append((first, end))
    return groups


def sites(row):
    """Keep declarations separate from invocations, including partial signatures."""
    op = REVIEW['OP']
    if not row['file'] and re.search(r'\bfun\s+[A-Za-z_$][\w$]*\s*\(', row['text']):
        row = dict(row, file='excerpt.kt')
    syntax = op['lexical_source'](row)
    if syntax.limits - {'SOURCE_LANGUAGE_UNAVAILABLE'}:
        return []
    declarations = {op['opener_for'](syntax, e) for e in syntax.events if e.kind == 'callable'}
    events = {e.details['opener']: e for e in syntax.events if e.kind == 'call'}
    result = []
    for start, end in syntax.pairs.items():
        if syntax.word(start) != '(' or start < 1:
            continue
        name = syntax.word(start - 1)
        if not WORD.fullmatch(name) or name.casefold() in IGNORE:
            continue
        declaration = start in declarations or syntax.word(start - 2) in {'def', 'fun', 'function'}
        groups = op['chunks'](syntax, start + 1, end)
        kotlin = syntax.word(start - 2) == 'fun' or REVIEW['S']['language'](row['file']) in op['KOTLIN']
        if declaration and kotlin and any(
                syntax.word(i) in {'<', '>', '<=', '>='} for i in syntax.top(start + 1, end)):
            groups = kotlin_parameter_groups(syntax, start + 1, end)
        args, details = None, {}
        if groups is not None:
            args = []
            for a, b in groups:
                part = tuple(syntax.word(i) for i in range(a, b))
                if declaration:
                    # In a partial signature the declaration prefix may be
                    # present even when the callable event needs a body.
                    head = part[:part.index(':')] if ':' in part else part
                    if '=' in head:
                        head = head[:head.index('=')]
                    if not head or not WORD.fullmatch(head[-1]) or 'vararg' in head or '*' in head:
                        args = None
                        break
                    args.append(head[-1])
                    details[head[-1]] = part
                else:
                    args.append(part)
        event = events.get(start)
        executable = event and not declaration and (event.details['wholeStatement'] or event.details['wholeOperand'])
        result.append(dict(name=name, role='declaration' if declaration else 'call', args=args, details=details,
                           block=event.details['block'] if executable else None,
                           receiver=event.details.get('receiver') if executable else None,
                           column=syntax.tokens[start].start - row['text'].rfind('\n', 0, syntax.tokens[start].start),
                           first=row['startLine'] + row['text'].count('\n', 0, syntax.tokens[start].start),
                           last=row['startLine'] + row['text'].count('\n', 0, syntax.tokens[end].start),
                           form=tuple(syntax.word(i) for i in range(start + 1, end))))
    return result


def collect_sites(rows):
    # Overlapping excerpts of the same source must not manufacture overloads.
    found = {}
    for row in rows:
        for site in sites(row):
            marker = (site['first'], site['column'], site['last'], site['name'], site['form'])
            found[marker] = site
    return list(found.values())


def declaration_variance(rows):
    """Written Kotlin class/interface modifiers, independent of use-site projections."""
    result = {}
    for row in rows:
        if row['file'] and REVIEW['S']['language'](row['file']) not in REVIEW['OP']['KOTLIN']:
            continue
        syntax = REVIEW['OP']['lexical_source'](dict(row, file=row['file'] or 'excerpt.kt'))
        if syntax.limits:
            continue
        for i, token in enumerate(syntax.tokens):
            kind, owner = token.text, syntax.word(i + 1)
            if kind not in {'class', 'interface'} or not WORD.fullmatch(owner) or syntax.word(i + 2) != '<':
                continue
            parameters, part, depth = [], [], 1
            for j in syntax.top(i + 3, len(syntax.tokens)):
                word = syntax.word(j)
                if word == '<':
                    depth += 1
                elif word == '>':
                    depth -= 1
                if depth == 0 or (word == ',' and depth == 1):
                    if not part:
                        break
                    variance = part[0] if part[0] in {'in', 'out'} else 'invariant'
                    name_index = int(variance != 'invariant')
                    if (len(part) <= name_index or not WORD.fullmatch(part[name_index])
                            or part[name_index] in {'in', 'out'}
                            or (len(part) > name_index + 1 and part[name_index + 1] != ':')):
                        break
                    parameters.append(dict(parameter=part[name_index], variance=variance))
                    part = []
                    if depth == 0:
                        line = row['startLine'] + row['text'].count('\n', 0, token.start)
                        result[line, kind, owner] = dict(line=line, kind=kind, owner=owner, parameters=parameters)
                        break
                else:
                    part.append(word)
    return list(result.values())


def insertion_boundary(old_sites, new_sites, old_line, first, after):
    """Only a stable adjacent executable call can anchor a new call statement."""
    inserted = [site for site in new_sites if site['role'] == 'call' and first <= site['first'] < after]
    if not inserted:
        return None
    right = [site for site in new_sites if site['role'] == 'call' and site['first'] == after]
    left = [site for site in old_sites if site['role'] == 'call' and site['first'] == old_line]
    if len(inserted) != 1 or len(right) != 1 or len(left) != 1:
        return ''
    added, current, previous = inserted[0], right[0], left[0]
    if (not added['block'] or added['block'] != current['block']
            or not previous['block'] or added['last'] != after - 1
            or any(previous[field] != current[field] for field in ('name', 'receiver', 'form'))):
        return ''
    return current['name']


def pair_excerpts(before, after):
    """Align unique unchanged excerpts around insertions or removals, keeping each interval separate."""
    if len(before) == len(after):
        yield from zip(before, after)
        return
    old = [tuple(row['text'].splitlines()) for row in before]
    new = [tuple(row['text'].splitlines()) for row in after]
    old_counts, new_counts = Counter(old), Counter(new)
    unique = {body for body in old_counts if old_counts[body] == new_counts[body] == 1}
    anchors = SequenceMatcher(lambda body: body not in unique, old, new, autojunk=False)
    first, second = 0, 0
    for i, j, count in anchors.get_matching_blocks():
        # SequenceMatcher can extend a match over repeated text. Only a
        # unique excerpt can establish a boundary for the surrounding gap.
        for offset in range(count):
            if old[i + offset] not in unique:
                continue
            left, right = i + offset, j + offset
            yield from zip_longest(before[first:left], after[second:right])
            yield before[left], after[right]
            first, second = left + 1, right + 1
    yield from zip_longest(before[first:], after[second:])


def compare(identity, left, right):
    before, after = excerpts(left), excerpts(right)
    old, new = coordinates(before), coordinates(after)
    moved = defaultdict(set)
    hunks, diffs, issues = [], [], []
    for a, b in pair_excerpts(before, after):
        x, y = (row['text'].splitlines() if row else [] for row in (a, b))
        i, j = (row['startLine'] if row else 1 for row in (a, b))
        if x != y:
            diffs.append(f"old {i if a else '-'}, current {j if b else '-'}\n" + REVIEW['body_diff'](a, b))
        if not a:
            # There is no old line to anchor this insert. Only the source
            # list can be updated without inventing a neighboring call.
            issues.append(f'UNPAIRED_ADDITION:{identity}:{j}')
            continue
        if not b:
            issues.append(f'UNPAIRED_REMOVAL:{identity}:{i}')
        formatting = False
        if a and b and a['file'] and a['file'] == b['file'] and x != y:
            one, two = (REVIEW['fingerprint'](row)[0] for row in (a, b))
            formatting = one is not None and one == two
        old_calls = sites(a) if a and x != y else []
        new_calls = sites(b) if b and x != y else []
        unchanged = {(site['name'], site['role'], site['form']) for site in new_calls}
        changed_calls = [site for site in old_calls
                         if (site['name'], site['role'], site['form']) not in unchanged]
        for op, u, v, s, t in SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
            if op == 'equal':
                for offset in range(v - u):
                    moved[i + u + offset].add(j + s + offset)
                continue
            if formatting or not any(line.strip() for line in x[u:v] + y[s:t]):
                continue
            changed = '\n'.join(x[u:v] + y[s:t])
            nearby = '\n'.join(x[max(0, u - 1):v + 1])
            # Insertions inside parentheses have no changed old line. The
            # matching pre-edit call still supplies the identity of the arrow.
            affected = {site['name'] for site in changed_calls
                        if site['first'] < i + u <= site['last'] or (u < v and i + u <= site['first'] < i + v)}
            if affected or re.search(r'\b(?:class|interface)\s+\w+\s*<', changed):
                # The call can share a physical line with an unchanged guard.
                # Compare token runs before inferring affected control flow.
                left_tokens, right_tokens = (WORD.findall('\n'.join(lines)) for lines in (x[u:v], y[s:t]))
                changed = ' '.join(word for tag, a1, a2, b1, b2 in
                                   SequenceMatcher(None, left_tokens, right_tokens, autojunk=False).get_opcodes()
                                   if tag != 'equal' for word in left_tokens[a1:a2] + right_tokens[b1:b2])
            boundary = insertion_boundary(old_calls, new_calls, i + u, j + s, j + t) if op == 'insert' else None
            hunks.append(dict(id=identity, first=i + u, last=i + v - 1, boundary=boundary,
                              insert=op == 'insert', words=words(changed),
                              calls=affected, near=words(nearby), control=bool(CONTROL.search(changed))))
    return dict(old=old, new=new, moved=moved, hunks=hunks, issues=issues, diff='\n'.join(diffs),
                before=collect_sites(before), after=collect_sites(after))


def relocate(source, first, last):
    old, new, moved = (source[key] for key in ('old', 'new', 'moved'))
    if first > last or first not in old or last not in old:
        return None
    lines = [n for n in old if first <= n <= last]
    if len(lines) != last - first + 1 or any(len(moved[n]) != 1 for n in lines):
        return None
    start = next(iter(moved[first]))
    if any(moved[n] != {start + n - first} for n in lines):
        return None
    if old != new:
        # Repeated unchanged statements can be aligned to the wrong occurrence.
        candidates = [k for k in new if all(new.get(k + n - first) == old[n] for n in lines)]
        if candidates != [start]:
            return None
    return start, start + last - first


def compatible(declarations, calls):
    """A lexical review candidate only. Arity alone never proves dispatch."""
    before, after = (site['args'] for _, site in declarations)
    old_args, new_args = (site['args'] for _, site in calls)
    if any(value is None for value in (before, after, old_args, new_args)):
        return False
    if len(before) != len(old_args) or len(after) != len(new_args):
        return False
    if before == after or old_args == new_args or len(set(before)) != len(before) or len(set(after)) != len(after):
        return False
    # Require retained parameters to keep their corresponding actual values.
    # For fully replaced parameters, there is no positional witness.
    retained = set(before) & set(after)
    return bool(retained) and all(old_args[before.index(name)] == new_args[after.index(name)]
                                  for name in retained)


def arrow_operations(block):
    """Names in call position, excluding argument and field names."""
    label = REF.sub('', block['text'].partition(':')[2]).strip()
    names = re.findall(r'([A-Za-z_$][\w$]*)\s*\(', label)
    if not names and WORD.fullmatch(label):
        names = [label]
    return set(names)


def parameter_type(part):
    """Return written type tokens, excluding any default expression."""
    if ':' not in part:
        return ()
    start = part.index(':') + 1
    end = part.index('=', start) if '=' in part[start:] else len(part)
    return part[start:end]


def type_changes(declaration, before, after):
    """Record lexical evidence only, without inferring variance or assignability."""
    result = []
    for arg in before['args']:
        if arg not in after['details']:
            continue
        old_type = parameter_type(before['details'][arg])
        new_type = parameter_type(after['details'][arg])
        if old_type and new_type and old_type != new_type:
            result.append(dict(sourceId=declaration, operation=before['name'], parameter=arg,
                               oldType=list(old_type), newType=list(new_type),
                               oldRange=[before['first'], before['last']],
                               newRange=[after['first'], after['last']]))
    return result


def removable_groups(arrows, deleted, issues):
    """Grant a removed operation only when every occurrence describes the same arrow."""
    groups = defaultdict(list)
    for block in arrows:
        for name in arrow_operations(block) & deleted.keys():
            groups[name].append(block)
    allowed = set()
    for name, group in groups.items():
        # Ignore indentation and source coordinates, not endpoints, arrow
        # direction or arguments. A contrary citation blocks the whole group.
        forms = {' '.join(REF.sub('', block['text']).split()) for block in group}
        if len(forms) == 1 and all(not b['refs'] or deleted[name] in b['ids'] for b in group):
            allowed.add(name)
        else:
            issues.append(f'AMBIGUOUS_REMOVED_ARROWS:{name}')
    return allowed


def role_bindings(sources, blocks, issues):
    """Resolve unique role pairs and unique combinations of affected inputs."""
    index = defaultdict(list)
    for key, source in sources.items():
        for side in ('before', 'after'):
            for site in source[side]:
                index[site['name'], side, site['role']].append((key, site))
    arrows = [b for b in blocks if PATCH['MESSAGE'].fullmatch(b['text'])]
    names = {name for name, _, _ in index}
    named, inputs, blocked, deleted, signatures = {}, {}, set(), {}, {}
    parameter_changes = []
    for name in sorted(names):
        decls = [index[name, side, 'declaration'] for side in ('before', 'after')]
        calls = [index[name, side, 'call'] for side in ('before', 'after')]
        # Repeated invocations of a single operation can all disappear at
        # once. They are not overloads and still identify a removed action.
        callers = {key for key, _ in calls[0]}
        if not calls[1] and len(callers) == 1 and all(len(group) <= 1 for group in decls):
            deleted[name] = next(iter(callers))
        if any(len(group) > 1 for group in decls + calls):
            if name in deleted:
                continue
            blocked.add(name.casefold())
            issues.append(f'AMBIGUOUS_OPERATION:{name}')
            continue
        if not all(decls) or decls[0][0][0] != decls[1][0][0]:
            continue
        declaration, old = decls[0][0]
        new = decls[1][0][1]
        if all(calls) and calls[0][0][0] == calls[1][0][0]:
            caller = calls[0][0][0]
            if caller != declaration and compatible([g[0] for g in decls], [g[0] for g in calls]):
                named[name] = {caller, declaration}
        if old['args'] is None or new['args'] is None:
            continue
        parameter_changes.extend(type_changes(declaration, old, new))
        affected = [arg for arg in old['args'] if old['details'][arg] != new['details'].get(arg)]
        if len(set(affected)) < 2:
            continue
        signatures[name] = (declaration, tuple((arg, old['details'][arg], new['details'].get(arg))
                                               for arg in affected))
    for name, (declaration, change) in signatures.items():
        affected = [arg for arg, _, _ in change]
        # All matching declarations must agree on the complete parameter
        # change, even if the arrow cannot identify the caller or delegate.
        competitors = [other for (other, side, role), group in index.items()
                       if other != name and side == 'before' and role == 'declaration'
                       and any(site['args'] and set(affected) <= set(site['args']) for _, site in group)]
        if any(other not in signatures or signatures[other][1] != change for other in competitors):
            issues.append(f'AMBIGUOUS_INPUTS:{name}')
            continue
        matches = []
        for block in arrows:
            if block['refs'] and declaration not in block['ids']:
                continue
            label = REF.sub('', block['text'].partition(':')[2])
            tokens = WORD.findall(label)
            if arrow_operations(block) & names:
                continue
            if [word for word in tokens if word in affected] == affected:
                matches.append(block)
        if len(matches) == 1:
            inputs.setdefault(matches[0]['startLine'], []).append((declaration, name))
        elif matches:
            issues.append(f'AMBIGUOUS_INPUTS:{name}')
    return named, inputs, blocked, deleted, removable_groups(arrows, deleted, issues), parameter_changes


def prepare(page, old, new):
    sources = {key: compare(key, old.get(key), new.get(key)) for key in sorted(old.keys() | new.keys())}
    owners = defaultdict(set)
    for key, source in sources.items():
        for side in ('old', 'new'):
            for line in source[side].values():
                for word in words(line):
                    owners[word].add(key)
    blocks, issues = segments(page)
    arrows = Counter(name for block in blocks if PATCH['MESSAGE'].fullmatch(block['text'])
                     for name in arrow_operations(block))
    changes = [dict(id=key, diff=row['diff']) for key, row in sources.items() if row['diff']]
    edits, shifts, places = [], [], {}
    for block in blocks:
        visible = citation_text(block['text'], source_section=block['kind'] == 'source-reference')
        ambiguous = list(AMBIGUOUS_RANGE.finditer(visible))
        if ambiguous:
            issues.append(f"AMBIGUOUS_REFERENCE:{block['startLine']}")
            visible = PATCH['P']['blank'](visible, [match.span() for match in ambiguous])
        block['refs'] = list(references(visible))
        block['words'] = labels(block)
        block['ids'] = {ref[0] for ref in block['refs']} & sources.keys()
        for key, first, last, a, b in block['refs']:
            if key not in sources:
                issues.append(f'UNKNOWN_SOURCE:{key}')
                continue
            target = relocate(sources[key], first, last)
            if not target:
                issues.append(f'UNVERIFIED_RANGE:{key}:{first}-{last}')
                continue
            if target != (first, last):
                replacement = str(target[0]) + (f'-{target[1]}' if '-' in block['text'][a:b] else '')
                edits.append((block['start'] + a, block['start'] + b, replacement))
                shifts.append(dict(id=key, old=[first, last], new=list(target)))
    page = PATCH['splice'](page, edits)
    named, inputs, blocked, deleted, removable, parameter_changes = role_bindings(sources, blocks, issues)
    type_owners = defaultdict(list)
    for item in parameter_changes:
        type_owners[item['sourceId'], item['operation']].append(item)

    def select(block, key, reason, insert=False):
        line = block['startLine']
        if insert:
            kind = 'mermaid-insert' if block['kind'].startswith('mermaid-') else 'prose-insert'
        else:
            kind = block['kind']
        item = places.setdefault((line, not insert), dict(kind=kind, startLine=line,
                                 endLine=line if insert else block['endLine'], sourceIds=set(), reasons=set()))
        item['sourceIds'].update(block['ids'] | {key})
        item['reasons'].add(f'{key}:{reason}')

    groups = {}
    stack = []
    for block in blocks:
        kind = block['kind']
        if kind == 'mermaid-branch' and PATCH['BRANCH'].match(block['text'])[1] in PATCH['OPEN_BRANCHES']:
            stack.append(block)
            groups[block['startLine']] = []
        for parent in stack:
            groups[parent['startLine']].append(block)
        if kind == 'mermaid-end' and stack:
            stack.pop()
    if stack:
        issues.append('UNBALANCED_MERMAID_BRANCH')

    for key, source in sources.items():
        issues.extend(source['issues'])
        if any(issue.startswith('UNPAIRED_ADDITION:') for issue in source['issues']):
            for block in blocks:
                if block['kind'] == 'source-reference' and key in block['ids']:
                    select(block, key, 'added-source-lines')
        stable = {n: words(line) for n, line in source['old'].items() if len(source['moved'][n]) == 1}
        stable_words = set().union(*stable.values())
        for hunk in source['hunks']:
            hits, neighbors = [], []
            boundary = hunk['boundary']
            if boundary is not None:
                # Declarations are not invocation sites. A same-named method
                # header cannot invalidate a unique, stable right-hand call.
                anchors = [b for b in blocks if PATCH['MESSAGE'].fullmatch(b['text'])
                           and boundary in arrow_operations(b)]
                callers = [(k, site) for k, row in sources.items() for site in row['before']
                           if site['role'] == 'call' and site['name'] == boundary]
                if (len(anchors) == len(callers) == 1 and callers[0][0] == key
                        and (not anchors[0]['refs'] or any(
                            source_id == key and first <= callers[0][1]['last'] and last >= callers[0][1]['first']
                            for source_id, first, last, _, _ in anchors[0]['refs']))):
                    select(anchors[0], key, 'before-unchanged-call', True)
                else:
                    issues.append(f'AMBIGUOUS_INSERTION:{key}:{hunk["first"]}')
            for block in blocks:
                kind = block['kind']
                if kind == 'mermaid-end' or (boundary is not None and kind.startswith('mermaid-')):
                    continue
                ranges = [(a, b) for k, a, b, _, _ in block['refs'] if k == key]
                direct = any(a <= hunk['last'] and b >= hunk['first'] for a, b in ranges)
                adjacent = any(a <= hunk['first'] <= b + 1 for a, b in ranges)
                # A name shared with another source cannot locate an uncited
                # condition. A citation for a different source takes precedence.
                local = {word for word in block['words'] if key in block['ids'] or owners[word] == {key}}
                lexical = bool(local & hunk['words']) and (not block['refs'] or key in block['ids'])
                arrow = kind == 'mermaid-message' and PATCH['MESSAGE'].fullmatch(block['text'])
                operations = arrow_operations(block) if arrow else set()
                removed = (arrow and (not block['refs'] or key in block['ids'])
                           and any(deleted.get(name) == key and name in removable
                                   for name in operations & hunk['calls']))
                call = (arrow and (not block['refs'] or key in block['ids'])
                        and any(owners[name.casefold()] == {key} and arrows[name] == 1
                                and name.casefold() not in blocked for name in operations & hunk['calls']))
                paired = (arrow and (not block['refs'] or key in block['ids'])
                          and any(key in named.get(name, ()) and arrows[name] == 1
                                  for name in operations & hunk['calls']))
                candidates = inputs.get(block['startLine'], [])
                entry = any(owner == key and name in hunk['calls'] for owner, name in candidates)
                type_evidence = [item for name in hunk['calls'] for item in type_owners[key, name]]
                bound_type = arrow and any(
                    (not operations or operations == {item['operation']})
                    and (not block['refs'] or any(item['oldRange'][0] <= a <= b <= item['oldRange'][1]
                                                  for a, b in ranges))
                    and ((item['operation'] in operations and arrows[item['operation']] == 1)
                         or (not operations and ranges and item['parameter'] in WORD.findall(
                             block['text'].partition(':')[2])))
                    for item in type_evidence)
                if arrow and type_evidence and not bound_type and not (entry or paired or removed):
                    direct = call = False
                if arrow and hunk['calls'] and not (call or paired or entry):
                    lexical = False
                if kind.startswith('mermaid-'):
                    # The receiver and a broad citation do not identify a message.
                    # Keep an independently matched stable call or guard intact.
                    matched = local & hunk['words']
                    specific = matched - stable_words
                    if not specific and block['words'] & stable_words:
                        if not any(a >= hunk['first'] and b <= hunk['last'] for a, b in ranges):
                            direct = lexical = False
                    if kind == 'mermaid-branch' and not hunk['control']:
                        lexical = False
                    if hunk['insert']:
                        adjacent = False
                if removed or paired or entry or bound_type or call or direct or (hunk['insert'] and adjacent) or (lexical and kind != 'source-reference'):
                    hits.append(block)
                    select(block, key, 'removed-call' if removed else 'compatible-call-and-declaration' if paired else
                           'consensus-signature-inputs' if entry and len(candidates) > 1 else
                           'signature-inputs' if entry else 'parameter-type' if bound_type else
                           'call-arguments' if call else
                           'range' if direct else 'adjacent' if adjacent else 'identifier')
                elif (kind != 'source-reference' and local & hunk['near']
                      and (not block['refs'] or key in block['ids'])):
                    neighbors.append(block)
                if kind == 'source-reference' and key in block['ids'] and hunk['insert']:
                    select(block, key, 'added-source-lines')
            for hit in hits:
                if hit['kind'] == 'mermaid-branch' and hunk['control']:
                    for member in groups.get(hit['startLine'], []):
                        if member in hits and member['kind'] == 'mermaid-message':
                            select(member, key, 'enclosing-condition')
                    group = groups.get(hit['startLine'], [])
                    if group:
                        places[(hit['startLine'], True)]['groupEndLine'] = group[-1]['endLine']
            if (hunk['insert'] and not hunk['calls']) or hunk['control']:
                for diagram in (False, True):
                    if diagram and boundary is not None:
                        continue
                    anchors = hits + neighbors if hunk['insert'] else hits
                    candidates = [b for b in anchors if b['kind'] != 'source-reference'
                                  and b['kind'].startswith('mermaid-') == diagram]
                    if candidates:
                        select(candidates[0], key, 'new-flow' if hunk['control'] else 'added-lines', True)
            if not hits and boundary is None:
                issues.append(f'UNMAPPED_CHANGE:{key}:{hunk["first"]}')
    lines = PATCH['lines_with_offsets'](page)
    result = []
    for n, (_, item) in enumerate(sorted(places.items()), 1):
        start = lines[item['startLine'] - 1][0]
        last = lines[item['endLine'] - 1]
        end = start if item['kind'].endswith('-insert') else last[0] + len(last[1])
        item.update(id=f'p{n}', sourceIds=sorted(item['sourceIds']), reasons=sorted(item['reasons']),
                    text=page[start:end], start=start, end=end)
        result.append(item)
    return dict(page=page, places=result, shifts=shifts, changes=changes, issues=sorted(set(issues)),
                consistency=consistency(sources, blocks, result, named, inputs, deleted, removable),
                parameterChanges=parameter_changes,
                declarationVariance=[dict(sourceId=key, before=before, after=after)
                                     for key in sources
                                     for before, after in [(declaration_variance(excerpts(old.get(key))),
                                                            declaration_variance(excerpts(new.get(key))))]
                                     if before or after],
                _sources={k: sorted(v['new']) for k, v in sources.items()})


def written_calls(block):
    """Read explicit call lists only. Keep quoted text and bare names opaque."""
    arrow = PATCH['MESSAGE'].fullmatch(block['text'])
    if not arrow and block['kind'] not in {'paragraph', 'numbered-item', 'bullet-item'}:
        return []
    text = block['text'].partition(':')[2] if arrow else block['text']
    text = re.sub(r'(?<!\x60)\x60([^\x60\n]+)\x60(?!\x60)', r'\1', REF.sub('', text))
    parsed = sites(dict(file='', text=text, startLine=block['startLine']))
    for site in parsed:
        site['participants'] = list(arrow.groups()) if arrow else None
        site['partial'] = '…' in site['form'] or ('.', '.', '.') in zip(
            site['form'], site['form'][1:], site['form'][2:])
        site['qualified'] = re.search(
            r'(?<![\w$])([A-Za-z_$][\w$]*)\s*\.\s*' + re.escape(site['name']) + r'\s*\(', text)
        site['qualified'] = site['qualified'][1] if site['qualified'] else None
    return parsed


def argument_list(site, signature=False):
    if site['args'] is None:
        return None
    if site['role'] == 'declaration':
        return list(site['args']) if signature else None
    return [''.join(arg) for arg in site['args']]


def evidence_match(block, site, evidence, current=False):
    """A citation must be local to this operation, never a whole-method guess."""
    if site['name'] != evidence['operation']:
        return False
    if site['qualified'] and site['qualified'] != evidence['receiver']:
        return False
    refs = list(references(citation_text(block['text'])))
    spans = [evidence['newRange']] if current and evidence['newRange'] else evidence['oldRanges']
    if refs and not all(source == evidence['sourceId'] and any(a <= first <= last <= b for a, b in spans)
                        for source, first, last, _, _ in refs):
        return False
    return True


def source_evidence(sources, deleted, removable):
    """Keep declarations and invocations separate, including repeated removals."""
    indexed = defaultdict(list)
    for key, source in sources.items():
        for side in ('before', 'after'):
            for site in source[side]:
                indexed[site['name'], site['role'], side].append((key, site))
    for name, role in sorted({(name, role) for name, role, _ in indexed}):
        old, new = (indexed[name, role, side] for side in ('before', 'after'))
        repeated = role == 'call' and name in removable and not new
        if not old or (len(old) != 1 and not repeated) or len(new) > 1 or (not new and role != 'call'):
            continue
        key, before = old[0]
        after = new[0][1] if new else None
        if new and (new[0][0] != key or before['receiver'] != after['receiver']):
            continue
        if not new and deleted.get(name) != key:
            continue
        signature = role == 'declaration'
        old_args = argument_list(before, signature)
        new_args = argument_list(after, signature) if after else None
        if old_args is None or (after and new_args is None) or old_args == new_args:
            continue
        kind = 'signature' if signature else 'call-arguments' if after else 'removed-call'
        yield dict(kind=kind, sourceId=key, operation=name, receiver=before['receiver'],
                   before=old_args, after=new_args, oldRange=[before['first'], before['last']],
                   newRange=[after['first'], after['last']] if after else None,
                   oldRanges=[[site['first'], site['last']] for _, site in old])


def consistency(sources, blocks, places, named, inputs, deleted, removable):
    """Build bounded lexical obligations from unique source roles and written lists."""
    addresses = {p['startLine']: p for p in places if not p['kind'].endswith('-insert')}
    written = [(block, site) for block in blocks for site in written_calls(block)]
    by_line = {block['startLine']: block for block in blocks}
    obligations = []
    facts = list(source_evidence(sources, deleted, removable))
    for evidence in facts:
        key, name = evidence['sourceId'], evidence['operation']
        old_args, new_args = evidence['before'], evidence['after']
        signature = evidence['kind'] == 'signature'
        related = [f for f in facts if f['operation'] == name and f['sourceId'] in named.get(name, ())]
        if signature and related:
            continue
        evidence = dict(evidence, witnesses=related or [evidence])
        locations = []
        for block, site in written:
            place = addresses.get(block['startLine'], {})
            valid = [f for f in evidence['witnesses'] if evidence_match(block, site, f)]
            if not valid:
                continue
            if site['role'] == 'declaration':
                valid = [f for f in valid if f['kind'] == 'signature']
            args = argument_list(site, True)
            exact = [f for f in valid if f['before'] == args]
            bound = (site['participants'] and any(reason.endswith((':compatible-call-and-declaration',
                      ':removed-call', ':call-arguments')) for reason in place.get('reasons', [])))
            if not exact and not (bound or list(references(citation_text(block['text'])))):
                continue
            if not exact and not site['partial'] and not (args and any(
                    len(args) == len(f['before']) and sum(a == b for a, b in zip(args, f['before'])) >= 1
                    or args == f['before'][:len(args)] for f in valid)):
                continue
            fact = (exact or valid)[0]
            ambiguous_value = not exact and fact['after'] is not None and len(fact['before']) == len(fact['after'])
            locations.append(dict(placeId=place.get('id'), line=block['startLine'], endLine=block['endLine'],
                                  participants=site['participants'], before=args, after=fact['after'],
                                  role=fact['kind'], partial=site['partial'] or args is None
                                  or len(args) != len(fact['before']) or ambiguous_value))
        for line, owners in inputs.items():
            if (key, name) not in owners or not signature or (key, name) != sorted(owners)[0]:
                continue
            block, place = by_line[line], addresses.get(line, {})
            if any(loc['line'] == line for loc in locations):
                continue
            participants = PATCH['MESSAGE'].fullmatch(block['text']).groups()
            label = WORD.findall(REF.sub('', block['text'].partition(':')[2]))
            before = [arg for arg in label if arg in old_args]
            after = [arg for arg in before if arg in new_args]
            if len(before) < 2 or before == after:
                continue
            evidence['witnesses'] = [f for f in facts if (f['sourceId'], f['operation']) in owners
                                     and f['kind'] == 'signature']
            locations.append(dict(placeId=place.get('id'), line=line, endLine=line, participants=list(participants),
                                  before=before, after=after, role='input', partial=False))
        if not locations:
            continue
        labels = ', '.join(loc['placeId'] or f"line {loc['line']}" for loc in locations)
        old_label = f"{name}({', '.join(old_args)})"
        target = f"{name}({', '.join(new_args)})" if new_args is not None else 'removed'
        evidence.update(id=f'c{len(obligations) + 1}', places=[loc['placeId'] for loc in locations if loc['placeId']],
                        locations=locations, hint=f"{key} {old_label} -> {target}. Check {labels}; preserve arrow direction.")
        obligations.append(evidence)
    return obligations


def review(plan, page):
    """Report retained full lists separately from ambiguous or omitted descriptions."""
    count = len(plan['consistency'])
    coverage = dict(prose=0, mermaid=0)
    if not count:
        return dict(status='review', count=0, coverage=coverage, reason='no-comparable-actions', findings=[])
    blocks, issues = segments(page)
    require(not issues, 'UNSAFE_MARKDOWN')
    written = [(block, site) for block in blocks for site in written_calls(block)]
    findings = []
    for evidence in plan['consistency']:
        checked = set()
        confirmed = set()
        represented = set()
        witnesses = evidence['witnesses']
        candidates = [(block, site) for block, site in written if any(
            evidence_match(block, site, fact, current=True) for fact in witnesses)]

        def report(loc, block, reason, status='review'):
            findings.append(dict(id=evidence['id'], placeId=loc['placeId'], status=status, reason=reason,
                                 line=block['startLine'] if block else loc['line'],
                                 endLine=block['endLine'] if block else loc['endLine']))

        for loc in evidence['locations']:
            participants = loc['participants']
            side = 'mermaid' if participants else 'prose'
            represented.add(side)
            same = [(block, site) for block, site in candidates if site['participants'] == participants]
            if loc['role'] == 'removed-call' and participants and len(same) > 1:
                # The selector has already confirmed a homogeneous removed
                # group. Each retained copy has its own address.
                originals = [item for item in evidence['locations'] if item['participants'] == participants]
                if len(originals) == len(same) and all(
                        argument_list(site, True) == loc['before'] and not site['partial'] for _, site in same):
                    same = [same[originals.index(loc)]]
            if loc['role'] == 'input':
                same = []
                for block in blocks:
                    arrow = PATCH['MESSAGE'].fullmatch(block['text'])
                    if not arrow or list(arrow.groups()) != participants or arrow_operations(block):
                        continue
                    tokens = WORD.findall(REF.sub('', block['text'].partition(':')[2]))
                    args = [word for word in tokens if word in loc['before'] or word in loc['after']]
                    if args:
                        same.append((block, dict(args=args, partial='...' in block['text'] or '…' in block['text'])))
            if not same:
                reversed_arrows = [block for block, site in candidates
                                   if participants and site['participants'] == participants[::-1]]
                if len(reversed_arrows) == 1:
                    confirmed.add(side)
                    report(loc, reversed_arrows[0], 'reversed-participants', 'conflict')
                elif evidence['after'] is not None:
                    report(loc, None, 'representation-unconfirmed')
                else:
                    confirmed.add(side)
            elif len(same) != 1:
                report(loc, None, 'multiple-representations')
            else:
                block, site = same[0]
                checked.add(block['startLine'])
                args = site['args'] if loc['role'] == 'input' else argument_list(site, True)
                if site['partial'] or args is None:
                    report(loc, block, 'partial-arguments')
                elif args == loc['after']:
                    confirmed.add(side)
                    continue
                elif (args == loc['before'] and not loc['partial']) or (loc['role'] != 'input' and any(
                        args == fact['before'] and args != fact['after'] and evidence_match(block, site, fact, True)
                        for fact in witnesses)):
                    if historical(block):
                        report(loc, block, 'historical-mention')
                    else:
                        confirmed.add(side)
                        report(loc, block, 'removed-call-retained' if loc['after'] is None else
                               'stale-arguments', 'conflict')
                else:
                    report(loc, block, 'unconfirmed-arguments')
        # A newly written explicit call in prose can contradict a previously
        # established diagram action even if the old prose was silent.
        for block, site in written:
            if site['participants'] or block['startLine'] in checked:
                continue
            possible = [f for f in witnesses if site['name'] == f['operation']]
            if not possible:
                continue
            args = argument_list(site, True)
            matches = [f for f in possible if args == f['before'] and evidence_match(block, site, f, True)]
            current = [f for f in possible if args == f['after'] and evidence_match(block, site, f, True)]
            known_alias = any(args == loc['before'] for loc in evidence['locations'])
            if current and not site['partial'] and not historical(block):
                confirmed.add('prose')
            elif matches and not any(args == f['after'] for f in possible):
                represented.add('prose')
                loc = dict(placeId=None)
                if historical(block):
                    report(loc, block, 'historical-mention')
                else:
                    confirmed.add('prose')
                    report(loc, block, 'removed-call-retained' if matches[0]['after'] is None else
                           'stale-arguments', 'conflict')
            elif any(args == f['before'] for f in possible) or known_alias:
                represented.add('prose')
                report(dict(placeId=None), block, 'unconfirmed-owner')
        for side in coverage:
            if side in confirmed:
                coverage[side] += 1
            elif side not in represented:
                report(evidence['locations'][0], None, side + '-unconfirmed')
    status = 'conflict' if any(f['status'] == 'conflict' for f in findings) else 'review' if findings else 'clear'
    return dict(status=status, count=count, coverage=coverage, findings=findings)


def historical(block):
    """Past-tense context is a review signal, not a current assertion."""
    return bool(re.search(r'\b(?:formerly|previously|earlier|used to|no longer|rather than|instead of|'
                          r'old|before|\u0440\u0430\u043d\u044c\u0448\u0435|\u0440\u0430\u043d\u0435\u0435|\u043f\u0440\u0435\u0436\u0434\u0435|\u0431\u043e\u043b\u044c\u0448\u0435 \u043d\u0435)\b', block['text'], re.I))


def validate_text(item, replacement, sources, participants):
    kind = item['kind']
    if replacement == '':
        require(kind == 'mermaid-message' and PATCH['MESSAGE'].fullmatch(item['text']),
                'DELETE_REQUIRES_MERMAID_ARROW')
        return
    require(replacement and replacement.strip() and not replacement.startswith(('\n', '\r'))
            and not replacement.endswith(('\n', '\r')) and '\r' not in replacement
            and '\x00' not in replacement, 'INVALID_REPLACEMENT_TEXT')
    source_section = kind == 'source-reference'
    visible = citation_text(replacement, source_section=source_section)
    require(not AMBIGUOUS_RANGE.search(visible), 'INVALID_SOURCE_REFERENCE')
    checked = visible if source_section else replacement
    for key, first, last, _, _ in references(checked):
        require(key in item['sourceIds'], 'UNAUTHORIZED_SOURCE')
        require(first <= last and sum(first <= line <= last for line in sources[key]) == last - first + 1,
                'INVALID_SOURCE_RANGE')
    require(not re.search(r'\bF\d+\s*:', REF.sub('', checked)), 'INVALID_SOURCE_REFERENCE')
    if kind.startswith('mermaid-'):
        PATCH['check_mermaid'](item, replacement, participants)
        return
    lines = replacement.splitlines()
    require(not any(PATCH['SETEXT'].fullmatch(line) or re.match(r'^\s*#{1,6}(?:\s|$)', line)
                    for line in lines), 'PROTECTED_MARKDOWN_STRUCTURE')
    if kind in {'bullet-item', 'source-reference'}:
        prefix = BULLET.match(item['text']) or PATCH['NUMBERED'].match(item['text'])
        require(len(lines) == 1 and (not prefix or replacement.startswith(prefix[0])),
                'LIST_BOUNDARY_CHANGED')
        if kind == 'source-reference':
            original = citation_text(item['text'], source_section=True)
            require({r[0] for r in references(visible)} == {r[0] for r in references(original)},
                    'SOURCE_IDENTITY_CHANGED')
    else:
        require(not any(BULLET.match(line) for line in lines), 'PARAGRAPH_BOUNDARY_CHANGED')
        PATCH['check_prose'](item, replacement)
    require(PATCH['link_targets'](replacement) <= PATCH['link_targets'](item['text']), 'UNVERIFIED_NEW_LINK')
    require(not any(PATCH['FENCE'].fullmatch(line) or line.lstrip().startswith(('<', '>')) for line in lines),
            'PROTECTED_MARKDOWN_STRUCTURE')


def validate_branches(diagram):
    """Validate each arm after all edits, including nested branches and early exits."""
    stack = []
    for line in diagram.splitlines():
        if PATCH['MESSAGE'].fullmatch(line) or PATCH['NOTE'].fullmatch(line):
            if stack:
                stack[-1][1] = True
            continue
        word = line.strip().split(maxsplit=1)
        if not word:
            continue
        word = word[0]
        if word in PATCH['OPEN_BRANCHES']:
            stack.append([word, False])
        elif word in PATCH['MID_BRANCHES'] or line.strip() == 'end':
            require(stack, 'UNBALANCED_MERMAID_BRANCH')
            require(stack[-1][1], 'EMPTY_MERMAID_BRANCH')
            if word == 'end':
                stack.pop()
                if stack:
                    stack[-1][1] = True
            else:
                require(stack[-1][0] == PATCH['MID_BRANCHES'][word], 'UNBALANCED_MERMAID_BRANCH')
                stack[-1][1] = False
    require(not stack, 'UNBALANCED_MERMAID_BRANCH')


def parse_answer(answer):
    require(isinstance(answer, str), 'EXPECTED_JSON_STRING')
    data = json.loads(answer, object_pairs_hook=PATCH['P']['strict_object'])
    require(isinstance(data, dict) and set(data) == {'edits'} and isinstance(data['edits'], list),
            'INVALID_PATCH')
    for edit in data['edits']:
        require(isinstance(edit, dict) and set(edit) == {'id', 'replacement'}
                and isinstance(edit['id'], str) and isinstance(edit['replacement'], str), 'INVALID_EDIT')
    return data


def apply(plan, answer):
    """Apply only the supplied addresses, atomically, against the prepared page."""
    data = parse_answer(answer)
    page = plan['page']
    places = {item['id']: item for item in plan['places']}
    original_blocks, old_headings, issues = PATCH['parse_blocks'](page)
    require(not issues, 'UNSAFE_MARKDOWN')
    diagrams = {b['startLine']: b for b in original_blocks if b['kind'].startswith('mermaid-')}
    edits, seen, changed_diagrams = [], set(), set()
    newline = '\r\n' if '\r\n' in page else '\n'
    for edit in data['edits']:
        key = edit['id']
        require(key in places, 'UNKNOWN_PLACE')
        require(key not in seen, 'DUPLICATE_PLACE')
        seen.add(key)
        item = places[key]
        start, end = item['start'], item['end']
        require(page[start:end] == item['text'], 'STALE_PLACE')
        text = edit['replacement']
        diagram = diagrams.get(item['startLine'])
        validate_text(item, text, plan['_sources'], set(diagram['participants']) if diagram else set())
        if item['kind'].startswith('mermaid-'):
            require(diagram, 'STALE_MERMAID_PLACE')
            changed_diagrams.add((diagram['diagramStart'], diagram['diagramEnd']))
        if text == '':
            ending = re.match(r'\r?\n', page[end:])
            require(ending, 'MISSING_MERMAID_LINE_END')
            end += len(ending[0])
        text = text.replace('\n', newline)
        if item['kind'].endswith('-insert'):
            text += newline if item['kind'] == 'mermaid-insert' else newline * 2
        edits.append((start, end, text))
    result = PATCH['splice'](page, edits)
    _, headings, issues = PATCH['parse_blocks'](result)
    require(not issues and [h[1:] for h in headings] == [h[1:] for h in old_headings],
            'PROTECTED_MARKDOWN_STRUCTURE')
    for start, end in sorted(changed_diagrams):
        # Rebase the original diagram boundaries through the same atomic splice.
        before = sum(len(text) - (b - a) for a, b, text in edits if a < start)
        inside = sum(len(text) - (b - a) for a, b, text in edits if start <= a < end)
        validate_branches(result[start + before:end + before + inside])
    return result


def split_supplied_ranges(item, text, sources, normalizations):
    """Split only originally allowed citations with known endpoints, outside link targets."""
    edits = []
    visible = citation_text(text, source_section=item['kind'] == 'source-reference')
    for source, first, last, start, end in references(visible):
        if source not in item['sourceIds']:
            continue
        supplied = [line for line in sources[source] if first <= line <= last]
        if not supplied or supplied[0] != first or supplied[-1] != last or len(supplied) == last - first + 1:
            continue
        ranges = []
        for line in supplied:
            if ranges and ranges[-1][1] == line - 1:
                ranges[-1][1] = line
            else:
                ranges.append([line, line])
        replacement = ', '.join(str(a) if a == b else f'{a}-{b}' for a, b in ranges)
        edits.append((start, end, replacement))
        normalizations.append(dict(id=item['id'], kind='split-supplied-range', sourceId=source,
                                   original=[first, last], ranges=ranges))
    return PATCH['splice'](text, edits)


def replay(plan, answer):
    """Opt in to bounded normalizations, then apply the entire strict patch."""
    result, _ = replay_edits(plan, answer)
    return result


def replay_edits(plan, answer):
    data = parse_answer(answer)
    page = plan['page']
    places = {item['id']: dict(item) for item in plan['places']}
    segments_by_line = {block['startLine']: block for block in segments(page)[0]}
    selected_lines = {line for item in places.values()
                      for line in range(item['startLine'], item['endLine'] + 1)}
    paragraphs = {item['start']: item for item in places.values() if item['kind'] == 'paragraph'}
    normalizations = []
    for edit in data['edits']:
        key = edit['id']
        require(key in places, 'UNKNOWN_PLACE')
        item = places[key]
        text = edit['replacement']
        if item['kind'] == 'source-reference' and text.count('\n') == 1:
            first, suffix = text.split('\n')
            line = item['endLine'] + 1
            following = segments_by_line.get(line)
            if (following and following['kind'] == 'source-reference' and line not in selected_lines
                    and following['text'] == suffix):
                edit['replacement'] = text = first
                normalizations.append(dict(id=key, kind='protected-source-suffix', line=line,
                                           removed=suffix))
        edit['replacement'] = text = split_supplied_ranges(item, text, plan['_sources'], normalizations)
        visible = citation_text(text, source_section=item['kind'] == 'source-reference')
        ids = {ref[0] for ref in references(visible)}
        extra = ids - set(item['sourceIds'])
        if item['kind'] == 'prose-insert' and extra:
            right = paragraphs.get(item['start'])
            previous = max((p for p in paragraphs.values() if p['end'] <= item['start']),
                           key=lambda p: p['end'], default=None)
            require(right and previous and not page[previous['end']:item['start']].strip()
                    and all(PATCH['prose_line'](line) for line in text.splitlines())
                    and ids.intersection(item['sourceIds']) and extra <= set(previous['sourceIds']),
                    'UNAUTHORIZED_SOURCE')
            item['sourceIds'] = sorted(set(item['sourceIds']) | extra)
            normalizations.append(dict(id=key, kind='preceding-paragraph-sources', previous=previous['id'],
                                       following=right['id'], sourceIds=sorted(extra)))
    normalized = dict(plan, places=list(places.values()))
    result = apply(normalized, json.dumps(data, ensure_ascii=False))
    return dict(page=result, normalizations=normalizations, review=review(plan, result)), data['edits']


def encode(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n'


def read_file(path):
    require(path.is_file(), f'EXPECTED_FILE:{path}')
    raw = path.read_bytes()
    text = raw.decode('utf-8')
    require('\x00' not in text, f'INVALID_TEXT:{path}')
    return text, PATCH['sha'](raw)


def read_json(path):
    return json.loads(read_file(path)[0], object_pairs_hook=PATCH['P']['strict_object'])


def intervals(spec, count):
    if spec == 'all':
        spec = f'1-{count}'
    result = []
    for part in spec.split(','):
        match = re.fullmatch(r'([1-9][0-9]*)(?:-([1-9][0-9]*))?', part)
        require(match, f'INVALID_INTERVAL:{part}')
        first, last = int(match[1]), int(match[2] or match[1])
        require(0 < first <= last <= count and (not result or result[-1][1] < first),
                f'INVALID_INTERVAL:{part}')
        result.append((first, last))
    return result


def read_fragment(root, name, spec):
    relative = Path(name)
    require(not relative.is_absolute() and '..' not in relative.parts, 'EXPECTED_RELATIVE_SOURCE_PATH')
    path = (root / relative).resolve(strict=True)
    require(path.is_relative_to(root), 'SOURCE_OUTSIDE_ROOT')
    text, digest = read_file(path)
    lines = text.splitlines()
    ranges = [dict(startLine=first, text='\n'.join(lines[first - 1:last]) + '\n')
              for first, last in intervals(spec, len(lines))]
    return dict(file=name, ranges=ranges), digest


def build_task(request):
    """Rebuild from the current files, binding even bytes outside the selected lines."""
    require(isinstance(request, dict) and set(request) == {'page', 'before', 'after', 'fragments'},
            'INVALID_INPUTS')
    roots = {}
    for key in ('page', 'before', 'after'):
        require(isinstance(request[key], str) and Path(request[key]).is_absolute(), 'INVALID_INPUT_PATH')
        roots[key] = Path(request[key]).resolve(strict=True)
        require(str(roots[key]) == request[key], 'INPUT_PATH_CHANGED')
    require(roots['before'].is_dir() and roots['after'].is_dir(), 'EXPECTED_SOURCE_DIRECTORIES')
    page, page_digest = read_file(roots['page'])
    require(page.strip() and not re.search(r'\r(?!\n)', page), 'INVALID_MARKDOWN')
    require(not ('\r\n' in page and re.search(r'(?<!\r)\n', page)), 'MIXED_PAGE_LINE_ENDINGS')
    fragments = request['fragments']
    require(isinstance(fragments, list) and fragments, 'EXPECTED_FRAGMENTS')
    sources = dict(before={}, after={})
    digests, excerpts_for_author, issues = {}, {}, []
    for index, row in enumerate(fragments, 1):
        require(isinstance(row, list) and len(row) == 5 and all(isinstance(s, str) for s in row),
                'INVALID_FRAGMENT')
        key, old_file, old_spec, new_file, new_spec = row
        require(key == f'F{index}', 'EXPECTED_CONSECUTIVE_FRAGMENT_IDS')
        digests[key], excerpts_for_author[key] = {}, {}
        for side, name, spec in (('before', old_file, old_spec), ('after', new_file, new_spec)):
            record, digest = read_fragment(roots[side], name, spec)
            sources[side][key] = record
            digests[key][side] = digest
            excerpts_for_author[key][side] = record['ranges']
            for excerpt in excerpts(record):
                syntax = REVIEW['OP']['lexical_source'](excerpt)
                issues.extend(f"{reason}:{key}:{side}:{excerpt['startLine']}" for reason in syntax.limits)
    plan = prepare(page, sources['before'], sources['after'])
    blocks, _, parse_issues = PATCH['parse_blocks'](page)
    require(not parse_issues, ', '.join(parse_issues))
    diagrams = {(block['diagramStart'], block['diagramEnd']) for block in blocks
                if block['kind'].startswith('mermaid-')}
    for start, end in sorted(diagrams):
        validate_branches(page[start:end])
    plan['issues'] = sorted(set(plan['issues'] + issues))
    author = {key: value for key, value in plan.items() if key not in ('page', '_sources')}
    author['fragments'] = excerpts_for_author
    inputs = dict(request=request, pageDigest=page_digest, sourceDigests=digests)
    task = dict(inputs=inputs, author=author)
    task['taskDigest'] = PATCH['sha'](encode(task).encode('utf-8'))
    return task, page, plan


def write_new(path, text):
    data = text.encode('utf-8')
    stream = path.open('xb')
    try:
        with stream:
            stream.write(data)
    except OSError:
        path.unlink()
        raise


def diff_page(original, draft):
    lines = unified_diff(original.splitlines(keepends=True), draft.splitlines(keepends=True),
                         fromfile='original.md', tofile='draft.md')
    return ''.join(line if line.endswith('\n') else line + '\n\\ No newline at end of file\n'
                   for line in lines)


def write_review(out, files):
    out.mkdir()
    written = []
    try:
        for name, text in files.items():
            path = out / name
            write_new(path, text)
            written.append(path)
    except OSError:
        for path in written:
            path.unlink()
        out.rmdir()
        raise


def apply_task(task_path, answer_path, out):
    saved = read_json(task_path)
    require(isinstance(saved, dict) and isinstance(saved.get('inputs'), dict), 'INVALID_TASK')
    task, original, plan = build_task(saved['inputs'].get('request'))
    require(encode(saved) == encode(task), 'STALE_OR_CHANGED_TASK')
    answer = read_json(answer_path)
    require(isinstance(answer, dict) and set(answer) == {'taskDigest', 'edits'}, 'EXPECTED_BOUND_ANSWER')
    require(answer['taskDigest'] == task['taskDigest'], 'WRONG_TASK_DIGEST')
    result, edits = replay_edits(plan, encode(dict(edits=answer['edits'])))
    consistency = result['review']
    require(consistency['status'] != 'conflict', 'CONFLICT: ' + encode(consistency))
    draft = result['page']
    places = {place['id']: place['text'] for place in plan['places']}
    edited = {row['id'] for row in edits if row['replacement'] != places[row['id']]}
    remaining = [place['id'] for place in plan['places'] if place['id'] not in edited]
    status = 'empty' if not edited else 'partial' if remaining else 'complete'
    display = runpy.run_path(str(HERE / 'note_sequence_display.py'))['prepare_display'](draft)
    report = dict(taskDigest=task['taskDigest'], status='manual-review', patchStatus=status,
                  edited=sorted(edited), remaining=remaining, issues=plan['issues'],
                  shifts=plan['shifts'], consistency=consistency, normalizations=result['normalizations'],
                  displayChanges=display['changes'], draftChanged=draft != original)
    write_review(out, {'draft.md': draft, 'display.md': display['page'],
                       'diff.patch': diff_page(original, draft), 'review.json': encode(report)})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    prep = commands.add_parser('prepare', allow_abbrev=False)
    for name in ('page', 'before', 'after'):
        prep.add_argument('--' + name, type=Path, required=True)
    prep.add_argument('--fragment', nargs=5, action='append', required=True,
                      metavar=('ID', 'OLD_FILE', 'OLD_LINES', 'NEW_FILE', 'NEW_LINES'))
    patch = commands.add_parser('apply', allow_abbrev=False)
    patch.add_argument('--task', type=Path, required=True)
    patch.add_argument('--edits', type=Path, required=True)
    for command in (prep, patch):
        command.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            request = dict(page=str(args.page.resolve(strict=True)), before=str(args.before.resolve(strict=True)),
                           after=str(args.after.resolve(strict=True)), fragments=args.fragment)
            task, _, _ = build_task(request)
            write_new(args.out, encode(task))
            output = dict(taskDigest=task['taskDigest'], places=len(task['author']['places']),
                          issues=task['author']['issues'])
        else:
            output = apply_task(args.task, args.edits, args.out)
        print(encode(output), end='')
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(2, f'error: {error}\n')


if __name__ == '__main__':
    main()
