"""Synthetic display checks for Mermaid sequence captions."""
from pathlib import Path
import runpy
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'skills/codeclew/scripts/note_sequence_display.py'
prepare_display = runpy.run_path(str(SCRIPT))['prepare_display']
FENCE = chr(96) * 3


class SequenceDisplayTest(unittest.TestCase):
    def test_branch_arguments_preserve_commands_and_entities(self):
        branches = ('alt', 'else', 'opt', 'loop', 'break', 'critical', 'option', 'par', 'and', 'rect')
        for branch in branches:
            page = ('~~~mermaid\nsequenceDiagram\n  ' + branch + ' step: first; second #59; unchanged\n'
                    '    A->>B: proceed\n  end\n~~~\n')
            expected = page.replace('first; second', 'first#59; second')
            result = prepare_display(page)
            self.assertEqual(result['page'], expected, branch)
            self.assertEqual(len(result['changes']), 1)
            self.assertEqual(prepare_display(expected), dict(page=expected, changes=[]))
        for tail in ('end', 'A->>B: retry', 'Note over A: done', 'activate B', 'else other'):
            page = '~~~mermaid\nsequenceDiagram\n  loop first; second; ' + tail + '\n~~~\n'
            self.assertEqual(prepare_display(page), dict(page=page, changes=[]), tail)

    def test_caption_only_and_idempotent(self):
        page = ('# Title; keep\n\n' + FENCE + 'mermaid\nsequenceDiagram\n'
                '  participant A as Alpha; Beta\n  A->>B: first; second; third\n'
                '  Note over A,B: Already #59; #quot; &amp; &#59; &#x3B; raw; more\n'
                '  Note right of B: One; two\n  %% note; untouched\n' + FENCE + '\n')
        expected = page.replace('first; second; third', 'first#59; second#59; third')
        expected = expected.replace('raw; more', 'raw#59; more').replace('One; two', 'One#59; two')
        result = prepare_display(page)
        self.assertEqual(result['page'], expected)
        self.assertEqual([item['line'] for item in result['changes']], [6, 6, 7, 8])
        for item in result['changes']:
            self.assertEqual(page.splitlines()[item['line'] - 1][item['column'] - 1], ';')
            self.assertEqual((item['before'], item['after']), (';', '#59;'))
        self.assertEqual(prepare_display(expected), dict(page=expected, changes=[]))

    def test_multi_statement_lines_are_opaque(self):
        tails = ('A->>B: another; message', 'Note right of B: next; part', 'participant C',
                 'activate A', 'deactivate B', 'alt ready', 'else busy', 'end', '%% comment',
                 'autonumber', 'rect rgb(1,2,3)', 'create actor C', 'destroy B')
        for tail in tails:
            page = '~~~mermaid\nsequenceDiagram\n  A->>B: one; two; ' + tail + '\n~~~\n'
            self.assertEqual(prepare_display(page), dict(page=page, changes=[]), tail)
        page = '~~~mermaid\nsequenceDiagram\n  Note left of A: done;  \n~~~\n'
        self.assertEqual(prepare_display(page), dict(page=page, changes=[]))

    def test_other_fences_and_non_caption_lines_keep_all_bytes(self):
        page = ('---\r\ntitle: comment; keep\r\n---\r\nbody; text\r\n\r\n'
                '~~~text\r\nsequenceDiagram\r\nA->>B: other; text\r\n~~~\r\n'
                '~~~mermaid\r\nflowchart LR\r\nA->>B: other; text\r\n~~~\r\n'
                '~~~mermaid\r\nsequenceDiagramX\r\nA->>B: other; text\r\n~~~\r\n'
                '~~~mermaid\r\nsequenceDiagram\r\n  opt before; later\r\n'
                '    A-->>B: α; β\r\n  end\r\n~~~\r\n')
        result = prepare_display(page)
        expected = page.replace('α; β', 'α#59; β').replace('before; later', 'before#59; later')
        self.assertEqual(result['page'], expected)
        self.assertEqual(len(result['changes']), 2)
        self.assertEqual(prepare_display(result['page'])['changes'], [])


if __name__ == '__main__':
    unittest.main()
