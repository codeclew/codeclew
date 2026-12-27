"""Exercise the portable targeted update from outside the repository."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1] / 'skills/codeclew'
PAGE = ('# Flow\n\nCall send(item, owner) F1:1.\n\n~~~mermaid\nsequenceDiagram\n'
        '  A->>B: send(item, owner)\n  B-->>A: done; saved\n~~~\n')
EDITS = [{'id': 'p1', 'replacement': 'Call send(item, owner, token) F1:1.'},
         {'id': 'p2', 'replacement': '  A->>B: send(item, owner, token)'}]
FRAGMENT = ['--fragment', 'F1', 'flow.py', '1-2', 'flow.py', '1-2']


class TargetedUpdateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        scripts = self.root / 'installed/scripts'
        scripts.mkdir(parents=True)
        for file in (SKILL / 'scripts').glob('note_*.py'):
            shutil.copyfile(file, scripts / file.name)
        syntax = Path('prepared_facts/clew_profile_syntax.py')
        (scripts / syntax).parent.mkdir()
        shutil.copyfile(SKILL / 'scripts' / syntax, scripts / syntax)
        self.cli = scripts / 'note_delta.py'
        for side, args in [('old', 'item, owner'), ('new', 'item, owner, token')]:
            (self.root / side).mkdir()
            (self.root / side / 'flow.py').write_text(f'send({args})\nfinish()\nother()\n')
        (self.root / 'page.md').write_text(PAGE)

    def invoke(self, *args, error=None):
        result = subprocess.run([sys.executable, '-I', '-S', self.cli, *args], cwd=self.root,
                                capture_output=True, text=True)
        if error is not None:
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(error, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def prepare(self, *fragments, error=None):
        return self.invoke('prepare', '--page', 'page.md', '--before', 'old', '--after', 'new',
                           *(fragments or FRAGMENT), '--out', 'task.json', error=error)

    def apply(self, edits, *, digest=None, out='review', error=None):
        task = self.read_json('task.json')
        answer = dict(taskDigest=digest or task['taskDigest'], edits=edits)
        (self.root / 'edits.json').write_text(json.dumps(answer))
        return self.invoke('apply', '--task', 'task.json', '--edits', 'edits.json', '--out', out, error=error)

    def read_json(self, name):
        return json.loads((self.root / name).read_text())

    def test_isolated_update_and_display_copy(self):
        page = self.root / 'page.md'
        page.write_bytes(PAGE.replace('\n', '\r\n').encode())
        original = page.read_bytes()
        prepared = self.prepare()
        task = self.read_json('task.json')
        self.assertEqual(prepared['taskDigest'], task['taskDigest'])
        self.assertEqual(prepared['places'], 2)
        self.assertNotIn(str(self.root), json.dumps(task['author']))
        self.assertNotIn('other()', json.dumps(task['author']))
        report = self.apply(EDITS)
        self.assertEqual(report, self.read_json('review/review.json'))
        self.assertEqual((report['status'], report['patchStatus']), ('manual-review', 'complete'))
        self.assertEqual(report['consistency']['status'], 'clear')
        self.assertIn('UNVERIFIED_RANGE:F1:1-1', report['issues'])
        draft = original.replace(b'item, owner)', b'item, owner, token)')
        self.assertEqual((self.root / 'review/draft.md').read_bytes(), draft)
        self.assertEqual((self.root / 'review/display.md').read_bytes(), draft.replace(b'done;', b'done#59;'))
        self.assertIn('+Call send(item, owner, token)', (self.root / 'review/diff.patch').read_text())
        self.assertEqual(page.read_bytes(), original)
        self.apply(EDITS, error='review')
        self.assertEqual((self.root / 'review/draft.md').read_bytes(), draft)

    def test_stale_inputs_and_forged_task_leave_no_draft(self):
        self.prepare()
        for name in ('page.md', 'old/flow.py', 'new/flow.py'):
            path = self.root / name
            original = path.read_bytes()
            path.write_bytes(original + b'\n')
            self.apply(EDITS, error='STALE_OR_CHANGED_TASK')
            path.write_bytes(original)
        task = self.read_json('task.json')
        task['author']['places'][0]['text'] = 'another paragraph'
        (self.root / 'task.json').write_text(json.dumps(task))
        self.apply(EDITS, error='STALE_OR_CHANGED_TASK')
        self.assertFalse((self.root / 'review').exists())

    def test_wrong_digest_invalid_edits_and_conflicts(self):
        self.prepare()
        self.apply(EDITS, digest='sha256:' + '0' * 64, error='WRONG_TASK_DIGEST')
        self.apply(EDITS[:1], error='CONFLICT')
        self.apply(EDITS + EDITS, error='DUPLICATE_PLACE')
        self.apply([dict(id='p9', replacement='extra')], error='UNKNOWN_PLACE')
        self.apply([dict(id='p1', replacement='Call F1:3.')], error='INVALID_SOURCE_RANGE')
        self.apply([dict(id='p1', replacement='# Title')], error='PROTECTED_MARKDOWN_STRUCTURE')
        self.apply([dict(id='p2', replacement='  C->>B: send(item, owner, token)')], error='UNKNOWN_MERMAID_PARTICIPANT')
        for raw, error in [('{"edits":[]}', 'EXPECTED_BOUND_ANSWER'),
                           ('{"edits":[],"edits":[]}', 'DUPLICATE_JSON_KEY')]:
            (self.root / 'edits.json').write_text(raw)
            self.invoke('apply', '--task', 'task.json', '--edits', 'edits.json', '--out', 'review', error=error)
        self.assertFalse((self.root / 'review').exists())

    def test_empty_and_partial_are_explicit(self):
        (self.root / 'page.md').write_text('Use owner F1:1.\n\nKeep owner F1:1.\n')
        self.prepare()
        empty = self.apply([], out='empty')
        self.assertEqual(empty['patchStatus'], 'empty')
        self.assertFalse(empty['draftChanged'])
        self.assertEqual(empty['consistency']['status'], 'review')
        partial = self.apply([{'id': 'p1', 'replacement': 'Use owner and token F1:1.'}])
        self.assertEqual(partial['patchStatus'], 'partial')
        self.assertEqual(partial['remaining'], ['p2'])

    def test_multiple_intervals_and_shift_on_empty_answer(self):
        (self.root / 'page.md').write_text('Finish F1:2.\n')
        (self.root / 'new/flow.py').write_text('other()\nsend(item, owner)\nfinish()\n')
        self.prepare('--fragment', 'F1', 'flow.py', '1,2', 'flow.py', '2,3',
                     '--fragment', 'F2', 'flow.py', 'all', 'flow.py', 'all')
        report = self.apply([])
        self.assertEqual(report['patchStatus'], 'empty')
        self.assertTrue(report['draftChanged'])
        self.assertEqual((self.root / 'review/draft.md').read_text(), 'Finish F1:3.\n')

    def test_insert_and_remove_disjoint_middle_interval(self):
        old = 'open_box()\nhidden()\nfinish()\n'
        new = 'open_box()\nprivate_step()\nvalidate()\nhidden()\nfinish()\n'
        page = self.root / 'page.md'
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                original, revised = (new, old) if reverse else (old, new)
                (self.root / 'old/flow.py').write_text(original)
                (self.root / 'new/flow.py').write_text(revised)
                old_spec, new_spec = ('1,3,5', '1,3') if reverse else ('1,3', '1,3,5')
                page.write_text('Start F1:1.\n\nFinish F1:5.\n' if reverse else
                                'Start F1:1.\n\nFinish F1:3.\n')
                prepared = self.prepare('--fragment', 'F1', 'flow.py', old_spec, 'flow.py', new_spec)
                author = self.read_json('task.json')['author']
                self.assertEqual(author['places'], [])
                self.assertEqual(author['shifts'], [{'id': 'F1', 'old': [5 if reverse else 3] * 2,
                                                     'new': [3 if reverse else 5] * 2}])
                diff = author['changes'][0]['diff']
                self.assertIn('-validate()' if reverse else '+validate()', diff)
                self.assertNotIn('finish()', diff)
                self.assertNotIn('hidden()', json.dumps(author))
                self.assertNotIn('private_step()', json.dumps(author))
                issue = 'UNPAIRED_REMOVAL:F1:3' if reverse else 'UNPAIRED_ADDITION:F1:3'
                self.assertIn(issue, prepared['issues'])
                out = 'removed' if reverse else 'added'
                result = self.apply([], out=out)
                self.assertIn(issue, result['issues'])
                self.assertEqual((self.root / out / 'draft.md').read_text(),
                                 'Start F1:1.\n\nFinish F1:3.\n' if reverse else
                                 'Start F1:1.\n\nFinish F1:5.\n')
                (self.root / 'task.json').unlink()

    def test_relocate_only_plain_references(self):
        page = ('Use [the link](https://site.test/a#F1:2), [local](local.md#F1:2), '
                'code \x60F1:2\x60, <https://site.test/F1:2>, and <!-- F1:2 --> see F1:2.\n\n'
                '~~~mermaid\nsequenceDiagram\n  A->>B: send("F1:2")\n~~~\n')
        (self.root / 'page.md').write_text(page)
        (self.root / 'old/flow.py').write_text('handshake()\nsend()\n')
        (self.root / 'new/flow.py').write_text('# license\nhandshake()\nsend()\n')
        self.prepare('--fragment', 'F1', 'flow.py', 'all', 'flow.py', 'all')
        report = self.apply([])
        self.assertEqual(len(report['shifts']), 1)
        self.assertEqual((self.root / 'review/draft.md').read_text(), page.replace('see F1:2', 'see F1:3'))

    def test_ambiguous_ranges_are_not_partly_shifted(self):
        page = 'See F1:1–2 and F1:1 - 2 and F1:1-2.\n'
        (self.root / 'page.md').write_text(page)
        (self.root / 'new/flow.py').write_text('# license\nsend(item, owner)\nfinish()\nother()\n')
        self.prepare('--fragment', 'F1', 'flow.py', 'all', 'flow.py', 'all')
        report = self.apply([])
        self.assertIn('AMBIGUOUS_REFERENCE:1', report['issues'])
        self.assertEqual(len(report['shifts']), 1)
        self.assertEqual((self.root / 'review/draft.md').read_text(), page.replace('F1:1-2', 'F1:2-3'))

    def test_standalone_code_citations_in_source_sections(self):
        for side in ('old', 'new'):
            (self.root / side / 'other.py').write_text('one()\ntwo()\nthree()\n' +
                                                      ('save()\n' if side == 'old' else 'store()\n'))
        (self.root / 'old/flow.py').write_text('start()\nfinish()\n')
        (self.root / 'new/flow.py').write_text('# license\nstart()\nfinish()\n')
        for index, heading in enumerate(('Sources', '\u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a\u0438')):
            with self.subTest(heading=heading):
                page = ('Example \x60F1:1-2\x60.\n\n## ' + heading + '\n'
                        '- \x60F1:1-2\x60, \x60F2:4\x60 — description\n'
                        '- \x60show(F1:1-2)\x60, show(\x60F1:1-2\x60), [link](local.md#F1:1-2) '
                        '<!-- \x60F1:1-2\x60 -->\n')
                (self.root / 'page.md').write_text(page)
                self.prepare('--fragment', 'F1', 'flow.py', 'all', 'flow.py', 'all',
                             '--fragment', 'F2', 'other.py', '4', 'other.py', '4')
                author = self.read_json('task.json')['author']
                place, = author['places']
                self.assertEqual((place['kind'], place['sourceIds']), ('source-reference', ['F1', 'F2']))
                self.assertEqual(len(author['shifts']), 1)
                row = '- \x60F1:2-3\x60, \x60F2:4\x60 — updated'
                self.apply([dict(id='p1', replacement=row.replace('F2:4', 'F2:1'))], error='INVALID_SOURCE_RANGE')
                self.apply([dict(id='p1', replacement=row.replace('\x60F2:4\x60', '\x60show(F2:4)\x60'))],
                           error='SOURCE_IDENTITY_CHANGED')
                out = 'review' + str(index)
                self.apply([dict(id='p1', replacement=row)], out=out)
                self.assertEqual((self.root / out / 'draft.md').read_text(),
                                 page.replace('- \x60F1:1-2\x60, \x60F2:4\x60 — description', row))
                (self.root / 'task.json').unlink()

    def test_bad_fragments_and_unclosed_fence(self):
        for spec in ('0', '2-1', '4', '1-2,2', '2,1', '1,', '1-2,4'):
            self.prepare(*FRAGMENT[:3], spec, *FRAGMENT[4:], error='INVALID_INTERVAL')
        self.prepare(*FRAGMENT, *FRAGMENT, error='EXPECTED_CONSECUTIVE_FRAGMENT_IDS')
        self.prepare('--fragment', 'F1', '../page.md', '1', 'flow.py', '1', error='EXPECTED_RELATIVE_SOURCE_PATH')
        (self.root / 'old/link.py').symlink_to(self.root / 'page.md')
        self.prepare('--fragment', 'F1', 'link.py', '1', 'flow.py', '1', error='SOURCE_OUTSIDE_ROOT')
        (self.root / 'page.md').write_text('~~~mermaid\nsequenceDiagram\n')
        self.prepare(error='UNCLOSED_FENCE')
        (self.root / 'page.md').write_text('~~~mermaid\nsequenceDiagram\n  end\n~~~\n')
        self.prepare(error='UNBALANCED_MERMAID_BRANCH')
        self.assertFalse((self.root / 'task.json').exists())

    def test_incomplete_lexical_input_is_reported(self):
        (self.root / 'old/flow.py').write_text('send(\nitem\n')
        report = self.prepare()
        self.assertIn('PYTHON_FRAGMENT_PARSE_UNAVAILABLE:F1:before:1', report['issues'])


if __name__ == '__main__':
    unittest.main()
