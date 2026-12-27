"""Prepare a display copy of Mermaid sequence captions without rewriting the note."""
from pathlib import Path
import re
import runpy

PATCH = runpy.run_path(str(Path(__file__).with_name('note_patch.py')))
ENTITY = re.compile(r'(?:#|&(?:#)?)(?:[0-9]+|[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]+);')
COMMAND = re.compile(
    r'^\s*(?:%%|(?:sequenceDiagram|actor|participant|activate|deactivate|autonumber|'
    r'create|destroy|box|end|alt|else|opt|loop|par|and|critical|option|break|rect|'
    r'links?|properties|details|title|accTitle|accDescr)\b|'
    r'Note\s+(?:over|right\s+of|left\s+of)\b|[\w.-]+\s*(?:(?:<<)?--?>|--?x|--?\)))', re.I)


def prepare_display(page):
    """Escape literal caption separators, leaving ambiguous statement lines intact."""
    blocks, _, _ = PATCH['parse_blocks'](page)
    edits, changes = [], []
    for block in blocks:
        if block['kind'] not in {'mermaid-message', 'mermaid-branch'}:
            continue
        diagram = page[block['diagramStart']:block['diagramEnd']]
        if diagram.lstrip().splitlines()[0].strip() != 'sequenceDiagram':
            continue
        text = block['text']
        start = PATCH['BRANCH'].fullmatch(text).end(1) if block['kind'] == 'mermaid-branch' else text.index(':') + 1
        entities = {match.end() - 1 for match in ENTITY.finditer(text, start)}
        raw = [i for i in range(start, len(text)) if text[i] == ';' and i not in entities]
        if any(COMMAND.match(text[i + 1:]) for i in raw):
            continue
        for i in raw:
            if not text[i + 1:].strip():
                continue
            offset = block['start'] + i
            edits.append((offset, offset + 1, '#59;'))
            changes.append(dict(line=block['startLine'], column=i + 1, before=';', after='#59;'))
    return dict(page=PATCH['splice'](page, edits), changes=changes)
