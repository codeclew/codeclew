#!/usr/bin/env python3
"""Review retained Kotlin or Java source for documentation questions."""

from argparse import ArgumentParser
import json
from pathlib import Path
import runpy
import sys


HERE = Path(__file__).resolve().parent
BEHAVIOR = runpy.run_path(str(HERE / 'operation_behavior_facts.py'))
GAPS = BEHAVIOR['GAPS']
PROFILES = BEHAVIOR['PROFILES']
CONTEXT = runpy.run_path(str(HERE / 'docs_run_fact_context.py'))
UNSUPPORTED = {'sourceFiles', 'loopReplayTables', 'evidenceContext', 'factProfileColumns'}


def read(path):
    if path == '-':
        raw = sys.stdin.buffer.read(PROFILES['MAX_READ_BYTES'] + 1)
    else:
        with Path(path).open('rb') as stream:
            raw = stream.read(PROFILES['MAX_READ_BYTES'] + 1)
    if len(raw) > PROFILES['MAX_READ_BYTES']:
        raise ValueError('Input exceeds the review byte limit')
    return raw.decode('utf-8').replace('\r\n', '\n')


def check_language(path):
    if not isinstance(path, str) or BEHAVIOR['SYNTAX']['language'](path) not in BEHAVIOR['LANGUAGES']:
        raise ValueError('Expected a Kotlin or Java path (.kt, .kts or .java)')


def numbered_source(text, path):
    check_language(path)
    rows = list(PROFILES['numbered'](text))
    if (not rows or len(rows) != len(text.splitlines())
            or any(right[0] <= left[0] for left, right in zip(rows, rows[1:]))
            or not any(code.strip() for _, code in rows)):
        raise ValueError('Expected strictly increasing numbered source lines')
    return {'numberedCode': {path: text}}


def operation_prompt(text):
    packet = json.loads(text.rsplit('\n\n', 1)[-1])
    if not isinstance(packet, dict):
        raise ValueError('Expected an OPERATION page prompt')
    if UNSUPPORTED.intersection(packet) or UNSUPPORTED.intersection(packet.get('semanticPathFacts') or {}):
        raise ValueError('Unsupported compact fields. Use a 0.16.0 OPERATION page prompt')
    if packet.get('type') != 'OPERATION' or packet.get('requirement', {}).get('kind') != 'ENTRY':
        raise ValueError('Expected an OPERATION page prompt with an ENTRY requirement')
    if 'factContext' in packet:
        packet = CONTEXT['expand_fact_context'](packet)
    if any('contextRefs' in row or 'conditionTail' in row
           for scope in packet.get('facts', {}).values()
           for group in ('facts', 'boundaries') for row in scope.get(group, ())):
        raise ValueError('Unresolved fact context')
    if {'numberedCode', 'callSiteEvidence', 'retainedLocalBodies'}.intersection(packet):
        raise ValueError('Expected only the evidence in a 0.16.0 OPERATION page prompt')
    if not isinstance(packet.get('service'), str) or not packet['service']:
        raise ValueError('Missing operation service')
    packet = GAPS['HTTP']['source_catalog'](packet)
    regions = packet.get('sourceRanges')
    if not isinstance(regions, dict) or not regions:
        raise ValueError('No local source ranges in the operation')
    local, skipped = {}, set()
    for ref, row in regions.items():
        path = row['file']
        if BEHAVIOR['SYNTAX']['language'](path) not in BEHAVIOR['LANGUAGES']:
            skipped.add(path)
            continue
        local[ref] = row
        first, last, source = row['startLine'], row['endLine'], row['text']
        if (not PROFILES['line_number'](first) or not PROFILES['line_number'](last)
                or not source or first + source[:-1].count('\n') != last):
            raise ValueError('Inconsistent retained source range')
    if not local:
        raise ValueError('No Kotlin or Java source ranges in the operation')
    return {**packet, 'sourceRanges': local, 'skippedFiles': sorted(skipped)}


def review(packet):
    behavior = BEHAVIOR['evaluate'](packet)
    calls = GAPS['evaluate'](packet)
    profiles = PROFILES['evaluate'](packet)
    questions = []
    for path, profile in profiles['factProfiles'].items():
        for row in profile['facts']:
            questions.append({'file': path, 'kind': row['type'], 'question': row['question'],
                              'lines': sorted({line for part in row['components'] for line in part['lines']})})
    return {'schema': 'codeclew-operation-review/1.0', 'runtimeProof': 'UNAVAILABLE',
            'sourceFacts': behavior, 'callGaps': calls, 'questions': questions,
            'questionScope': 'ALL_RETAINED_LOCAL_EXCERPTS', 'skippedFiles': packet.get('skippedFiles', []),
            'questionCoverage': profiles['coverage']}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('input', help='OPERATION page prompt or numbered source, or - for stdin')
    parser.add_argument('--source', help='Source path for numbered input only')
    args = parser.parse_args()
    try:
        text = read(args.input)
        packet = numbered_source(text, args.source) if args.source else operation_prompt(text)
        print(PROFILES['encode'](review(packet)))
    except (OSError, ValueError, UnicodeError, KeyError, TypeError, AttributeError, IndexError, RecursionError) as error:
        parser.exit(2, f'Cannot review input: {error}\n')


if __name__ == '__main__':
    main()
