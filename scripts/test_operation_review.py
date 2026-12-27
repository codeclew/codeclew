"""Exercise the optional review against release page prompts and numbered excerpts."""

import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/codeclew/scripts'
PAGES = runpy.run_path(str(SCRIPTS / 'docs_run.py'))['P']
REVIEW = SCRIPTS / 'operation_review.py'
JAVA = """class Shelf {
    int check(String input) {
        if (Integer.parseInt(input) < 0) return 0;
        audit(input);
        return 1;
    }
    void other() { reset(); }
}"""
KOTLIN = """class Shelf {
    fun check(input: String) {
        require(input.toInt() > 5)
        kotlin.require(input.toInt() > 10)
        audit(input)
    }
}"""


def prompt(path, body, *, entry='Shelf.check', facts=()):
    service = 'inventory'
    source = {'service': service, 'revision': 'rev', 'file': path, 'text': body,
              'startLine': 1, 'endLine': len(body.splitlines()), 'authority': 'EXACT_SNAPSHOT_TEXT',
              'textDigest': 'sha256:' + hashlib.sha256(body.encode()).hexdigest()}
    requirement = {'id': 'entry', 'service': service, 'kind': 'ENTRY', 'page': 'check.md',
                   'entrySymbol': entry, 'file': path, 'entryKind': 'SCHEDULED_JOB',
                   'handlerId': 'handler', 'method': '', 'path': ''}
    job = {'services': [service], 'request': 'Describe the operation.', 'language': 'en'}
    inventory = {'services': {service: {}}, 'requirements': [requirement], 'snapshot': 'fixture'}
    index = {'sources': {'body': source}, 'facts': {'entry': {'facts': facts}} if facts else {},
             'coverage': {'coverage': 'SYNTAX'}, 'returns': [], 'deferred': [],
             'ready': {'entry': {'evidenceCandidates': ['body']}}}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        with patch.dict(PAGES['page_jobs'].__globals__, {'service_evidence': lambda *_: index}):
            plan = PAGES['page_jobs'](job, inventory, {'services': {service: {}}},
                                      root / 'page-prompts', 20, 'Review.')
        slot = next(row for row in plan['slots'] if row['kind'] == 'OPERATION')
        return (root / slot['prompt']).read_text()


class OperationReviewTest(unittest.TestCase):
    def run_review(self, text, *args, valid=True):
        result = subprocess.run([sys.executable, '-I', '-S', str(REVIEW), '-', *args],
                                input=text, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0 if valid else 2, result.stderr)
        if valid:
            return json.loads(result.stdout)
        self.assertFalse(result.stdout)
        self.assertNotIn('Traceback', result.stderr)
        return result.stderr

    def test_java_early_exit_and_lexical_scope(self):
        text = prompt('Shelf.java', JAVA)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'page-prompts' / 'operation.txt'
            path.parent.mkdir()
            path.write_text(text)
            result = subprocess.run([sys.executable, '-I', '-S', str(REVIEW), str(path)],
                                    text=True, capture_output=True, check=True)
        report = json.loads(result.stdout)
        self.assertEqual(report['runtimeProof'], 'UNAVAILABLE')
        self.assertEqual(report['sourceFacts']['scope']['mode'], 'LEXICAL_ENTRY_CANDIDATE')
        fact, = report['sourceFacts']['facts']
        self.assertEqual(fact['predicate']['text'], '(Integer.parseInt(input) < 0)')
        self.assertEqual(fact['consequences'][0]['text'], 'return 0')
        self.assertEqual(fact['earlyExit']['skippedEffect']['text'], 'audit(input)')
        self.assertIn('CONVERSION_RUNTIME_BEHAVIOR', fact['unknowns'])
        aliases = json.loads(text.rsplit('\n\n', 1)[-1])['citations']
        self.assertEqual(fact['predicate']['site']['cites'], list(aliases))
        calls = report['callGaps']
        self.assertEqual({row['callee'] for row in calls['sites']}, {'parseInt', 'audit'})
        self.assertTrue(all(row['reason'] == 'NO_BEHAVIORAL_EXPLANATION' for row in calls['sites']))
        self.assertIn({'reason': 'COMPILER_CALL_EVIDENCE_UNAVAILABLE'}, calls['insufficientEvidence'])
        self.assertEqual(report['questionScope'], 'ALL_RETAINED_LOCAL_EXCERPTS')
        self.assertTrue(any('reset()' in row['question'] for row in report['questions']))

    def test_kotlin_guard_and_compact_fact_context(self):
        condition = 'the local validation predicate is evaluated before the audit call'
        facts = [{'kind': 'validation_predicate', 'sources': ['body'], 'text': f'Clause {i}',
                  'condition': condition, 'authority': 'RETAINED_SOURCE', 'status': 'SOURCE_QUALIFIED_CANDIDATE'}
                 for i in range(10)]
        text = prompt('Shelf.kt', KOTLIN, facts=facts)
        self.assertIn('factContext', text)
        report = self.run_review(text)
        plain, qualified = report['sourceFacts']['facts']
        self.assertFalse(plain['consequences'])
        self.assertIn('GUARD_CONSEQUENCE', plain['unknowns'])
        self.assertEqual(qualified['consequences'][0]['exception'], 'IllegalArgumentException')
        self.assertEqual(qualified['conversion']['authority'], 'SOURCE_CALL_SHAPE')
        self.assertTrue(any(condition in row['question'] for row in report['questions']))
        self.assertTrue(all('does `Shelf.check` invokes' not in row['question'] for row in report['questions']))

    def test_message_callback_leaves_exception_open(self):
        for suffix in (' { throw UnsupportedOperationException() }', ', { "invalid" })'):
            call = 'kotlin.require(input.toInt() > 0' + (')' if suffix.startswith(' ') else '') + suffix
            body = 'class Shelf { fun check(input: String) { ' + call + ' } }'
            with self.subTest(call=call):
                fact, = self.run_review(prompt('Shelf.kt', body))['sourceFacts']['facts']
                self.assertEqual(fact['consequences'], [])
                self.assertIn('GUARD_CONSEQUENCE', fact['unknowns'])

    def test_signature_is_not_inferred_from_the_name(self):
        for entry in ('method:class:test.Shelf#check()I', 'callable:test/Shelf.check#jvm:()V',
                      'Shelf.check(String)', 'Shelf.unknown'):
            with self.subTest(entry=entry):
                report = self.run_review(prompt('Shelf.java', JAVA, entry=entry))
                self.assertEqual(report['sourceFacts']['scope']['mode'], 'ENTRY_UNBOUND')
                self.assertFalse(report['sourceFacts']['facts'])
                self.assertFalse(report['callGaps']['sites'])
                self.assertTrue(report['questions'])

    def test_numbered_source_and_branch_limit(self):
        body = JAVA.replace('return 0;', '{ a(); b(); c(); d(); return 0; }')
        text = '\n'.join(f'{i} | {line}' for i, line in enumerate(body.splitlines(), 40))
        report = self.run_review(text, '--source', 'Shelf.java')
        facts = report['sourceFacts']
        self.assertEqual(facts['scope']['mode'], 'RETAINED_EXCERPTS')
        self.assertEqual(facts['scope']['coverage'], 'PARTIAL')
        self.assertEqual(facts['limits']['BRANCH_ACTION_LIMIT'], 1)
        site = facts['facts'][0]['predicate']['site']
        self.assertEqual(site['startLine'], 42)
        self.assertNotIn('cites', site)

    def test_mixed_sources_and_known_omissions(self):
        packet = json.loads(prompt('Shelf.java', JAVA).rsplit('\n\n', 1)[-1])
        packet['sourceRanges']['config'] = {'file': 'config.yaml', 'startLine': 1, 'endLine': 1,
                                             'service': 'inventory', 'text': 'mode: active'}
        packet['sourceRanges']['peer'] = {**packet['sourceRanges']['V1'], 'service': 'peer', 'file': 'Peer.java'}
        packet['omittedOptionalRanges'] = 1
        report = self.run_review(json.dumps(packet))
        self.assertEqual(report['skippedFiles'], ['config.yaml'])
        self.assertEqual(report['sourceFacts']['scope']['files'], ['Shelf.java'])
        self.assertEqual(report['callGaps']['cutoffs'][0]['reason'], 'omittedOptionalRanges')

    def test_caught_return_and_observable_state(self):
        body = """class Shelf {
    int check(String input) {
        int n = 7;
        try {
            save(input);
        } catch (Exception e) {
            n = 0;
        }
        return n;
    }
}"""
        fact, = self.run_review(prompt('Shelf.java', body))['sourceFacts']['facts']
        self.assertEqual(fact['kind'], 'CAUGHT_FAILURE_RETURN_VALUES')
        self.assertEqual(fact['caughtValues'][0]['value'], '0')
        self.assertEqual(fact['normalValues'][0]['value'], '7')

        body = """class Shelf {
    int count = 0;
    void check(int n) {
        count = n;
        if (n < 0) return;
        count = 0;
    }
    int read() {
        return count;
    }
}"""
        fact, = self.run_review(prompt('Shelf.java', body))['sourceFacts']['facts']
        self.assertEqual(fact['kind'], 'OBSERVABLE_STATE_AFTER_ABORT')
        self.assertIn('FINAL_VALUE', fact['unknowns'])
        self.assertTrue(fact['nextRead']['sameReceiverRequired'])

    def test_file_read_back_keeps_durability_unknown(self):
        body = """import java.nio.file.Files;
import java.nio.file.Path;
class Shelf {
    void check(Path path, boolean ready) throws Exception {
        Files.writeString(path, "old");
        if (!ready) return;
        Files.writeString(path, "new");
    }
    String read(Path path) throws Exception {
        return Files.readString(path);
    }
}"""
        facts = self.run_review(prompt('Shelf.java', body))['sourceFacts']['facts']
        fact, = (row for row in facts if row['abort']['failure'] == 'RETURN')
        self.assertEqual(fact['kind'], 'PERSISTENT_RECORD_READ_BACK')
        self.assertEqual(fact['storage']['durability'], 'UNKNOWN')
        self.assertEqual(fact['readBack']['preconditions'], ['SAME_RESOLVED_FILE', 'NO_INTERVENING_WRITER'])
        self.assertEqual(fact['skippedWrites'][0]['stage'], 'WRITE_NOT_REACHED')

    def test_http_request_shape_is_not_execution(self):
        body = """class Shelf {
    void check() {
        HttpRequest req = HttpRequest.newBuilder(URI.create("https://example.test/")).GET().build();
        client.send(req, BodyHandlers.ofString());
    }
}"""
        report = self.run_review(prompt('Shelf.java', body))
        send, = (row for row in report['callGaps']['sites'] if row['callee'] == 'send')
        self.assertEqual(send['reason'], 'SUPPORTED_HTTP_CONTRACT')
        self.assertEqual(send['provenance'], ['SYNTAX'])
        self.assertEqual(report['runtimeProof'], 'UNAVAILABLE')

    def test_rejects_foreign_formats_and_malformed_inputs(self):
        packet = json.loads(prompt('Shelf.kt', KOTLIN).rsplit('\n\n', 1)[-1])
        for extra in ({'type': 'GUIDE'}, {'sourceFiles': {}}, {'factProfileColumns': []},
                      {'evidenceContext': {}}, {'semanticPathFacts': {'loopReplayTables': {}}},
                      {'factContext': {}, 'facts': {'entry': {'facts': [{'contextRefs': ['P1']}]}}},
                      {'callSiteEvidence': {'sites': []}}, {'numberedCode': {'Shelf.kt': '1 fun check() {}'}}):
            with self.subTest(extra=extra):
                self.run_review(json.dumps({**packet, **extra}), valid=False)
        for text, path in (('1 fun check() {}', 'Shelf.py'), ('fun check() {}', 'Shelf.kt'),
                           ('2 fun check() {\n1 }', 'Shelf.kt'), ('1 fun check() {\n1 }', 'Shelf.kt'),
                           ('1 fun check() {\nplain text', 'Shelf.kt')):
            self.run_review(text, '--source', path, valid=False)


if __name__ == '__main__':
    unittest.main()
