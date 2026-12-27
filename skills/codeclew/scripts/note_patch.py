"""Parse editable Markdown blocks and check bounded replacements."""
from pathlib import Path
import re
import runpy


HERE = Path(__file__).parent
P = runpy.run_path(str(HERE / 'note_projection.py'))
require, sha = P['require'], P['sha']
NUMBERED = re.compile(r'^( {0,3}[1-9][0-9]*[.)][ \t]+)')
FENCE = re.compile(r'^( {0,3})(`{3,}|~{3,})\s*([^\s`~]*)\s*$')
MESSAGE = re.compile(r'^\s*([\w.-]+?)\s*(?:-->>|->>|-->|->|--x|-x|--\)|-\))[+-]?\s*([\w.-]+)\s*:\s*\S.*$')
NOTE = re.compile(r'^\s*Note\s+(?:over\s+([\w.-]+)(?:\s*,\s*([\w.-]+))?|(?:right|left)\s+of\s+([\w.-]+))\s*:\s*\S.*$', re.I)
PARTICIPANT = re.compile(r'^\s*(?:participant|actor)\s+([\w.-]+)(?:\s+as\b.*)?\s*$')
BRANCH = re.compile(r'^\s*(alt|else|opt|loop|par|and|critical|option|break|rect)\s+\S.*$')
OPEN_BRANCHES = {'alt', 'opt', 'loop', 'par', 'critical', 'break', 'rect'}
MID_BRANCHES = {'else': 'alt', 'and': 'par', 'option': 'critical'}
SETEXT = re.compile(r'^ {0,3}(=+|-+)\s*$')


def raw_digest(text):
    return sha(text.encode('utf-8'))


def lines_with_offsets(page):
    result, offset = [], 0
    for line in page.splitlines(keepends=True):
        result.append((offset, line.rstrip('\r\n'), len(line)))
        offset += len(line)
    return result


def mermaid_participants(text):
    identities = set()
    for line in text.splitlines():
        if match := PARTICIPANT.fullmatch(line):
            identities.add(match[1])
        elif match := MESSAGE.fullmatch(line):
            identities.update(match.groups())
        elif match := NOTE.fullmatch(line):
            identities.update(group for group in match.groups() if group)
    return identities


def block(kind, start, end, page, **extra):
    text = page[start:end]
    return {'kind': kind, 'start': start, 'end': end, 'text': text, 'expectedDigest': raw_digest(text), **extra}


def parse_blocks(page):
    lines = lines_with_offsets(page)
    blocks, headings, issues = [], [], []
    source_level = None
    i = 0
    if lines and lines[0][1] == '---':
        i = next((n + 1 for n in range(1, len(lines)) if lines[n][1] in ('---', '...')), len(lines))
        if i == len(lines):
            issues.append('FRONTMATTER_OR_BODY_UNAVAILABLE')
    while i < len(lines):
        start, text, size = lines[i]
        if heading := P['HEADING'].fullmatch(text):
            level, name = len(heading[1]), heading[2].strip()
            if source_level is not None and level <= source_level:
                source_level = None
            if name.casefold() in P['SOURCE_HEADINGS']:
                source_level = level
            headings.append((start, level, name))
            i += 1
        elif (i + 1 < len(lines) and text.strip() and not text.startswith((' ', '\t'))
              and SETEXT.fullmatch(lines[i + 1][1])):
            level = 1 if lines[i + 1][1].lstrip().startswith('=') else 2
            if source_level is not None and level <= source_level:
                source_level = None
            if text.strip().casefold() in P['SOURCE_HEADINGS']:
                source_level = level
            headings.append((start, level, text.strip()))
            i += 2
        elif marker := FENCE.fullmatch(text):
            end = next((n for n in range(i + 1, len(lines)) if re.fullmatch(
                r' {0,3}' + re.escape(marker[2][0]) + '{' + str(len(marker[2])) + r',}\s*', lines[n][1])), None)
            if end is None:
                issues.append('UNCLOSED_FENCE')
                break
            if source_level is None and marker[3] == 'mermaid':
                first, last = start + size, lines[end][0]
                diagram = page[first:last]
                if diagram.lstrip().startswith('sequenceDiagram'):
                    participants = sorted(mermaid_participants(diagram))
                    for n in range(i + 1, end):
                        offset, line, _ = lines[n]
                        kind = ('mermaid-message' if MESSAGE.fullmatch(line) or NOTE.fullmatch(line)
                                else 'mermaid-branch' if BRANCH.fullmatch(line)
                                else 'mermaid-participant' if PARTICIPANT.fullmatch(line)
                                else 'mermaid-end' if line.strip() == 'end' else None)
                        if kind:
                            blocks.append(block(kind, offset, offset + len(line), page,
                                                diagramStart=first, diagramEnd=last, participants=participants))
            i = end + 1
        elif source_level is not None or not text.strip():
            i += 1
        elif NUMBERED.match(text):
            blocks.append(block('numbered-item', start, start + len(text), page))
            i += 1
        elif prose_line(text):
            end = i + 1
            while end < len(lines) and prose_line(lines[end][1]) and not NUMBERED.match(lines[end][1]):
                if end + 1 < len(lines) and SETEXT.fullmatch(lines[end + 1][1]):
                    break
                end += 1
            stop = lines[end - 1][0] + len(lines[end - 1][1])
            blocks.append(block('paragraph', start, stop, page))
            i = end
        else:
            i += 1
    for ordinal, item in enumerate(blocks, 1):
        item['blockId'] = f'b{ordinal}'
        item['startLine'] = page[:item['start']].count('\n') + 1
        item['endLine'] = page[:item['end']].count('\n') + 1
    return blocks, headings, issues


def prose_line(text):
    if not text.strip() or text.startswith(('    ', '\t', '>', '|')):
        return False
    if (P['HEADING'].fullmatch(text) or FENCE.fullmatch(text) or NUMBERED.match(text)
            or re.match(r'^\s*(?:[-*+]\s|[-*_]{3,}\s*$|\|)', text)):
        return False
    # Explicit source anchors may annotate a paragraph. Other HTML/table
    # constructs are outside the supported editable block grammar.
    masked = P['blank'](text, [match.span() for match in P['ANCHOR'].finditer(text)])
    return not masked.lstrip().startswith('<') and '|' not in masked


def anchor_ids(text):
    return [match.group(1) or match.group(2) for match in P['ANCHOR'].finditer(text)]


def link_targets(text):
    targets = set(re.findall(r'\]\(([^\s)]+)\)', text))
    targets.update(value.rstrip('.,;') for value in re.findall(r'https?://[^\s<>"\]\)]+', text))
    targets.update(re.findall(r'"(?:target|catalogRef)"\s*:\s*"([^"\\]+)"', text))
    targets.update(re.findall(r'\[[^\]\n]+\]\[[^\]\n]*\]', text))
    return targets


def check_prose(item, replacement):
    lines = replacement.splitlines()
    require(lines and all(not P['HEADING'].fullmatch(line) and not FENCE.fullmatch(line)
                          and line.strip() not in {'---', '...'} for line in lines), 'PROTECTED_MARKDOWN_STRUCTURE')
    if item['kind'] == 'numbered-item':
        prefix = NUMBERED.match(item['text'])[1]
        require(len(lines) == 1 and replacement.startswith(prefix), 'NUMBERED_ITEM_BOUNDARY_CHANGED')
    else:
        require(not any(NUMBERED.match(line) for line in lines), 'PARAGRAPH_BOUNDARY_CHANGED')
    require(anchor_ids(replacement) == anchor_ids(item['text']), 'BLOCK_BINDING_ANCHOR_CHANGED')
    def html(text):
        masked = P['blank'](text, [match.span() for match in P['ANCHOR'].finditer(text)]
                            + [match.span() for match in re.finditer(r'`+[^`]*`+', text)])
        return set(re.findall(r'</?[A-Za-z][^>]*>|<!--[^>]*-->', masked))
    require(html(replacement) <= html(item['text']), 'NEW_HTML_STRUCTURE')


def mermaid_addition(lines, participants):
    stack = []
    for line in lines:
        if not line.strip():
            continue
        if match := MESSAGE.fullmatch(line):
            require(set(match.groups()) <= participants, 'UNKNOWN_MERMAID_PARTICIPANT')
        elif match := NOTE.fullmatch(line):
            require({value for value in match.groups() if value} <= participants, 'UNKNOWN_MERMAID_PARTICIPANT')
        elif match := BRANCH.fullmatch(line):
            word = match[1]
            if word in OPEN_BRANCHES:
                stack.append(word)
            else:
                require(stack and stack[-1] == MID_BRANCHES[word], 'UNBALANCED_MERMAID_BRANCH')
        elif line.strip() == 'end':
            require(bool(stack), 'UNBALANCED_MERMAID_BRANCH')
            stack.pop()
        else:
            raise ValueError('UNSUPPORTED_MERMAID_REPLACEMENT')
    require(not stack, 'UNBALANCED_MERMAID_BRANCH')


def check_mermaid(item, replacement, participants):
    lines = replacement.splitlines()
    require(bool(lines), 'EMPTY_MERMAID_REPLACEMENT')
    kind = item['kind']
    if kind == 'mermaid-participant':
        # Participant additions were checked together before message validation.
        require(lines[0] == item['text'], 'MERMAID_PARTICIPANT_CHANGED')
    elif kind == 'mermaid-end':
        require(lines[0] == item['text'], 'MERMAID_END_CHANGED')
        mermaid_addition(lines[1:], participants)
    elif kind == 'mermaid-branch':
        match = BRANCH.fullmatch(lines[0])
        require(len(lines) == 1 and match and match[1] == BRANCH.fullmatch(item['text'])[1],
                'MERMAID_BRANCH_KIND_CHANGED')
    else:
        mermaid_addition(lines, participants)


def splice(text, edits):
    previous = len(text)
    for start, end, replacement in sorted(edits, reverse=True):
        require(0 <= start <= end <= previous, 'OVERLAPPING_PATCH_SPANS')
        text = text[:start] + replacement + text[end:]
        previous = start
    return text
