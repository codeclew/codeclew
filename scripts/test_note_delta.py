"""Synthetic tests for bounded source-driven Markdown edits."""
import json
from pathlib import Path
import runpy
import unittest

M = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'skills/codeclew/scripts/note_delta.py'))
prepare, apply = M['prepare'], M['apply']
FENCE = chr(96) * 3


def source(text, start=10):
    return {'F1': {'startLine': start, 'text': text}}


def answer(*pairs):
    return json.dumps({'edits': [{'id': key, 'replacement': text} for key, text in pairs]})


class NoteDeltaTest(unittest.TestCase):
    def test_consistency_unchanged_arity_and_partial_values(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: save(owner, id)\n' + FENCE + '\n')
        before = source('fun save(owner: User, id: Int) { }\nsave(owner, oldId)')
        after = source('fun save(owner: User, id: Int) { }\nsave(owner, newId)')
        plan = prepare(page, before, after)
        self.assertEqual(M['review'](plan, page)['status'], 'review')
        self.assertEqual(M['review'](plan, page.replace('owner, id', 'owner, oldId'))['status'], 'conflict')
        result = M['review'](plan, page.replace('owner, id', 'owner, newId'))
        self.assertEqual(result['coverage'], dict(prose=0, mermaid=1))
        self.assertEqual(result['status'], 'review')

    def test_consistency_unverified_prose_and_new_qualified_call(self):
        page = ('The save call takes two arguments, an owner and an amount.\n\n' + FENCE
                + 'mermaid\nsequenceDiagram\n  A->>B: save(oldA, oldB)\n' + FENCE + '\n')
        plan = prepare(page, source('repo.save(oldA, oldB)\nfinish()'),
                       source('repo.save(oldA, oldB, token)\nfinish()'))
        updated = page.replace('save(oldA, oldB)', 'save(oldA, oldB, token)')
        result = M['review'](plan, updated)
        self.assertEqual(result['coverage'], dict(prose=0, mermaid=1))
        self.assertEqual(result['status'], 'review')
        new_page = 'Then call repo.save(oldA, oldB) F1:10-11.\n\n' + updated
        result = M['review'](plan, new_page)
        self.assertEqual(result['status'], 'review')
        self.assertEqual([(f['line'], f['reason']) for f in result['findings']], [(1, 'unconfirmed-owner')])

    def test_consistency_uses_paired_roles_and_written_alias(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: dispatch(owner, 42)\n' + FENCE + '\n')
        before = {**source('dispatch(owner, count)'), 'F2': {'startLine': 40, 'text': 'fun dispatch(owner: User, count: Int) { }'}}
        after = {**source('dispatch(owner)'), 'F2': {'startLine': 40, 'text': 'fun dispatch(owner: User) { }'}}
        plan = prepare(page, before, after)
        evidence, = plan['consistency']
        self.assertEqual({f['kind'] for f in evidence['witnesses']}, {'call-arguments', 'signature'})
        self.assertEqual(M['review'](plan, page)['status'], 'conflict')
        self.assertEqual(M['review'](plan, page.replace('owner, 42', 'owner'))['status'], 'review')
        new_page = page.replace('owner, 42', 'owner')
        self.assertEqual(M['review'](plan, 'Call dispatch(owner, 42).\n\n' + new_page)['status'], 'review')
        for prose in ('Call dispatch(owner, count).', 'Input dispatch(owner, count) F2:40.'):
            self.assertEqual(M['review'](plan, prose + '\n\n' + new_page)['status'], 'conflict')
        for prose in ('Previously dispatch(owner, count).', '\u0420\u0430\u043d\u044c\u0448\u0435 dispatch(owner, count).'):
            self.assertEqual(M['review'](plan, prose + '\n\n' + new_page)['status'], 'review')
        for prose in ('Call dispatch(owner, count) F1:10-14.', 'Call other.dispatch(owner, count).'):
            result = M['review'](plan, prose + '\n\n' + new_page)
            self.assertEqual(result['status'], 'review')
            self.assertEqual(result['findings'][0]['reason'], 'unconfirmed-owner')

    def test_consistency_removal_group_and_consensus_input(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: input owner, title, size\n' + FENCE + '\n')
        before = {**source('fun publish(owner: User, title: String, size: Int) { }'),
                  'F2': {'startLine': 40, 'text': 'fun dispatch(owner: User, title: String, size: Int) { }'}}
        after = {**source('fun publish(owner: User) { }'),
                 'F2': {'startLine': 40, 'text': 'fun dispatch(owner: User) { }'}}
        plan = prepare(page, before, after)
        evidence, = plan['consistency']
        self.assertEqual({f['sourceId'] for f in evidence['witnesses']}, {'F1', 'F2'})
        self.assertEqual(M['review'](plan, page)['status'], 'conflict')
        updated = page.replace(', title, size', '')
        self.assertEqual(M['review'](plan, updated)['status'], 'review')
        self.assertEqual(M['review'](plan, 'Call dispatch(owner, title, size).\n\n' + updated)['status'], 'conflict')
        page = (FENCE + 'mermaid\nsequenceDiagram\n  alt ready\n    A->>B: reset(owner)\n'
                '    B-->>A: finish()\n  else busy\n    A->>B: reset(owner)\n'
                '    B-->>A: retry()\n  end\n' + FENCE + '\n')
        plan = prepare(page, source('if ready:\n  reset(owner)\n  finish()\nelse:\n  reset(owner)\n  retry()'),
                       source('if ready:\n  finish()\nelse:\n  retry()'))
        evidence, = plan['consistency']
        self.assertEqual(evidence['places'], ['p1', 'p2'])
        self.assertEqual(M['review'](plan, page)['status'], 'conflict')
        self.assertEqual(M['replay'](plan, answer(('p1', ''), ('p2', '')))['review']['status'], 'review')

    def test_consistency_tracks_both_representations_and_replay(self):
        page = ('# Flow\n\nCall send(item, owner) F1:10.\n\n' + FENCE + 'mermaid\nsequenceDiagram\n'
                '  A->>B: send(item, owner)\n' + FENCE + '\n')
        for before, after in [('send(item, owner)', 'send(item, owner, token)'),
                              ('send(item, owner)', 'send(item)')]:
            plan = prepare(page, source(before), source(after))
            evidence, = plan['consistency']
            self.assertEqual((evidence['sourceId'], evidence['places']), ('F1', ['p1', 'p2']))
            self.assertIn(after, evidence['hint'])
            result = M['replay'](json.loads(json.dumps(plan)), answer(('p2', '  A->>B: ' + after)))
            self.assertEqual(result['page'], page.replace('A->>B: ' + before, 'A->>B: ' + after))
            self.assertEqual(result['review']['status'], 'conflict')
            stale, = result['review']['findings']
            self.assertEqual((stale['placeId'], stale['line'], stale['reason']), ('p1', 3, 'stale-arguments'))
            complete = M['replay'](plan, answer(('p1', 'Call ' + after + ' F1:10.'), ('p2', '  A->>B: ' + after)))
            self.assertEqual(complete['review'], dict(status='clear', count=1, findings=[],
                                                      coverage=dict(prose=1, mermaid=1)))

    def test_consistency_distinguishes_partial_and_reversed(self):
        page = ('Call send(item, owner) F1:10.\n\n' + FENCE + 'mermaid\nsequenceDiagram\n'
                '  A->>B: send(item, owner)\n' + FENCE + '\n')
        plan = prepare(page, source('send(item, owner)'), source('send(item, owner, token)'))
        for abbreviated in ('send(item, ...)', 'send(item, …)', 'send(item)'):
            result = M['review'](plan, page.replace('send(item, owner)', abbreviated))
            self.assertEqual(result['status'], 'review')
        swapped = page.replace('send(item, owner)', 'send(item, owner, token)').replace('A->>B', 'B->>A')
        result = M['review'](plan, swapped)
        self.assertEqual(result['status'], 'conflict')
        self.assertEqual(result['findings'][0]['reason'], 'reversed-participants')

    def test_consistency_signature_and_removal(self):
        page = ('Input publish(data, token) F1:10.\n\n' + FENCE + 'mermaid\nsequenceDiagram\n'
                '  A->>B: publish(data, token)\n  B-->>A: done()\n' + FENCE + '\n')
        plan = prepare(page, source('fun publish(data: Request, token: String) { done() }'),
                       source('fun publish(data: Request) { done() }'))
        self.assertEqual([e['kind'] for e in plan['consistency']], ['signature'])
        self.assertEqual(M['review'](plan, page)['status'], 'conflict')
        self.assertEqual(M['review'](plan, page.replace('publish(data, token)', 'publish(data)'))['status'], 'clear')
        removed = prepare(page, source('publish(data, token)\ndone()'), source('done()'))
        self.assertEqual([e['kind'] for e in removed['consistency']], ['removed-call'])
        result = M['replay'](removed, answer(('p1', 'Finish F1:10.'), ('p2', '')))
        self.assertEqual(result['review']['status'], 'clear')
        self.assertEqual(M['review'](removed, page)['findings'][0]['reason'], 'removed-call-retained')

    def test_consistency_ignores_bare_names_broad_refs_and_unrelated_calls(self):
        before, after = source('send(item, owner)\nfinish(owner)'), source('send(item, owner, token)\nfinish(owner)')
        for line in ('send', 'send(item, owner) F1:10-11', 'send(item, owner) F2:10',
                     'send(item) F1:10-11', 'finish(owner) F1:11', 'other.send(item, owner)'):
            plan = prepare('Call ' + line + '.\n', before, after)
            self.assertFalse(plan['consistency'], line)
        unchanged = prepare('Call send(item, owner).\n', before, before)
        self.assertFalse(unchanged['consistency'])
        self.assertEqual(M['review'](unchanged, unchanged['page']),
                         dict(status='review', count=0, reason='no-comparable-actions', findings=[],
                              coverage=dict(prose=0, mermaid=0)))

    def replay_plan(self, separator='\n\n', following='- F3:60'):
        page = ('# Flow\n\nPrepare F1:10.' + separator + 'Finish F2:20.\n\n## Sources\n- F1:10\n'
                + following + '\n')
        before = {**source('prepare()'), 'F2': {'startLine': 20, 'text': 'finish()'},
                  'F3': {'startLine': 60, 'text': 'keep()'}}
        after = {**before, 'F1': {'ranges': [{'startLine': 10, 'text': 'inspect()'},
                                            {'startLine': 22, 'text': 'store()'}]},
                 'F2': {'startLine': 20, 'text': 'if blocked: return\nfinish()'}}
        return prepare(page, before, after)

    def test_replay_is_atomic_and_does_not_extend_original_plan(self):
        plan = self.replay_plan()
        original = json.dumps(plan, sort_keys=True)
        patch = answer(('p1', 'Inspect F1:10.'), ('p2', 'Stop after inspection F1:10 and F2:20.'),
                       ('p3', 'Finish F2:21.'), ('p4', '- F1:10, 22\n- F3:60'))
        with self.assertRaisesRegex(ValueError, 'UNAUTHORIZED_SOURCE'):
            apply(plan, patch)
        result = M['replay'](plan, patch)
        self.assertEqual(result['page'], ('# Flow\n\nInspect F1:10.\n\nStop after inspection F1:10 and F2:20.'
                                          '\n\nFinish F2:21.\n\n## Sources\n- F1:10, 22\n- F3:60\n'))
        self.assertEqual(result['normalizations'], [
            dict(id='p2', kind='preceding-paragraph-sources', previous='p1', following='p3', sourceIds=['F1']),
            dict(id='p4', kind='protected-source-suffix', line=9, removed='- F3:60')])
        self.assertEqual(json.dumps(plan, sort_keys=True), original)
        with self.assertRaisesRegex(ValueError, 'INVALID_SOURCE_RANGE'):
            M['replay'](plan, answer(('p2', 'Stop F1:10 and F2:20.'), ('p4', '- F1:10-23\n- F3:60')))
        self.assertEqual(json.dumps(plan, sort_keys=True), original)

    def test_replay_splits_original_ranges_only(self):
        plan = self.replay_plan()
        plan['_sources']['F1'] = [10, 11, 12, 16, 20, 21, 22]
        text = 'Inspect F1:10-22, 21-22 and (F1:12-16).'
        patch = answer(('p1', text))
        with self.assertRaisesRegex(ValueError, 'INVALID_SOURCE_RANGE'):
            apply(plan, patch)
        result = M['replay'](plan, patch)
        self.assertIn('Inspect F1:10-12, 16, 20-22, 21-22 and (F1:12, 16).', result['page'])
        self.assertEqual(result['normalizations'], [
            dict(id='p1', kind='split-supplied-range', sourceId='F1', original=[10, 22],
                 ranges=[[10, 12], [16, 16], [20, 22]]),
            dict(id='p1', kind='split-supplied-range', sourceId='F1', original=[12, 16],
                 ranges=[[12, 12], [16, 16]])])
        for invalid in ('F1:9-22', 'F1:10-23', 'F1:22-10', '[data](https://example.test/F1:10-22)',
                        'https://example.test/F1:10-22', '[data](local/path#F1:10-22)'):
            with self.assertRaisesRegex(ValueError, 'INVALID_SOURCE_RANGE'):
                M['replay'](plan, answer(('p1', invalid)))
        with self.assertRaisesRegex(ValueError, 'INVALID_SOURCE_RANGE'):
            M['replay'](plan, answer(('p2', 'Combine F1:10-22 and F2:20.')))

    def test_replay_rejects_foreign_or_changed_lines_and_editable_suffix(self):
        plan = self.replay_plan()
        for suffix in ('- F3:60 ', '- F3:61', '- F2:21', '- F3:60\n- F3:60', '# Sources', '- F3:60\n'):
            with self.assertRaises(ValueError):
                M['replay'](plan, answer(('p4', '- F1:10\n' + suffix)))
        editable = self.replay_plan(following='- F2:20')
        with self.assertRaises(ValueError):
            M['replay'](editable, answer(('p4', '- F1:10\n- F2:21')))
        for invalid in ('{"edits":[],"edits":[]}', '{"edits":[{"id":"p1","id":"p3","replacement":"ok"}]}',
                        answer(('p2', 'F1:10 F2:20'), ('p2', 'F1:10 F2:20'))):
            with self.assertRaises(ValueError):
                M['replay'](plan, invalid)

    def test_replay_rejects_unproven_neighborhood_and_interval_gaps(self):
        plan = self.replay_plan()
        for text in ('Only F1:10', 'Unknown F5:1 and F2:20', 'Foreign F3:60 and F2:20',
                     'Across gap F1:10-22 and F2:20', 'Outside F1:10 and F2:23',
                     'Two blocks F1:10\n\nF2:20', 'F1:10\n# Heading F2:20'):
            with self.assertRaises(ValueError):
                M['replay'](plan, answer(('p2', text)))
        for separator in ('\n\n## Next\n\n', '\n\nUnselected.\n\n', '\n\n- Fixed.\n\n'):
            split = self.replay_plan(separator)
            with self.assertRaisesRegex(ValueError, 'UNAUTHORIZED_SOURCE'):
                M['replay'](split, answer(('p2', 'F1:10 and F2:20')))
        with self.assertRaisesRegex(ValueError, 'INVALID_SOURCE_RANGE'):
            apply(plan, answer(('p1', 'Crosses a gap F1:10-22.')))
        for fn in (apply, M['replay']):
            with self.assertRaisesRegex(ValueError, 'UNAUTHORIZED_SOURCE'):
                fn(plan, answer(('p3', 'Finish F1:10 and F2:21.')))

    def test_insert_before_stable_call_not_later_response(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: submit(data)\n'
                '  B-->>A: Response\n' + FENCE + '\n')
        before = 'fun submit(data: Request): Response {\n  sender.submit(data)\n  return Response(data)\n}'
        after = before.replace('  sender.submit(data)', '  val response = prepareResponse(data)\n  sender.submit(data)')
        plan = prepare(page, source(before), source(after))
        self.assertEqual([(p['kind'], p['startLine'], p['reasons']) for p in plan['places']],
                         [('mermaid-insert', 3, ['F1:before-unchanged-call'])])
        self.assertEqual(apply(plan, answer(('p1', '  A->>B: prepareResponse(data)'))),
                         page.replace('  A->>B: submit(data)', '  A->>B: prepareResponse(data)\n  A->>B: submit(data)'))
        for ambiguous in (page.replace('  A->>B: submit(data)\n', ''),
                          page.replace('  B-->>A: Response', '  B->>C: submit(data)\n  B-->>A: Response')):
            result = prepare(ambiguous, source(before), source(after))
            self.assertFalse(any(p['kind'].startswith('mermaid-') for p in result['places']))
            self.assertIn('AMBIGUOUS_INSERTION:F1:11', result['issues'])

    def test_insertion_citation_must_locate_invocation_not_header(self):
        page = FENCE + 'mermaid\nsequenceDiagram\n  A->>B: submit(data) F1:10\n' + FENCE + '\n'
        before = source('fun submit(data: String) {\n  sender.submit(data)\n}')
        after = source('fun submit(data: String) {\n  check(data)\n  sender.submit(data)\n}')
        rejected = prepare(page, before, after)
        self.assertIn('AMBIGUOUS_INSERTION:F1:11', rejected['issues'])
        self.assertFalse(rejected['places'])
        allowed = prepare(page.replace('F1:10', 'F1:11'), before, after)
        self.assertEqual([(p['kind'], p['startLine']) for p in allowed['places']], [('mermaid-insert', 3)])
        self.assertIn('F1:12', allowed['page'])

    def test_type_change_does_not_authorize_another_operation_in_a_broad_range(self):
        page = FENCE + 'mermaid\nsequenceDiagram\n  A->>B: inspect(data) F1:10-13\n' + FENCE + '\n'
        original = 'fun publish(data: MutableList<out Node>) { }\nfun run(data: Int) {\n  inspect(data)\n}'
        before, after = source(original), source(original.replace('out Node', '*'))
        for label in ('inspect(data) F1:10-13', 'inspect(data) F1:10', 'input data F1:10-13'):
            plan = prepare(page.replace('inspect(data) F1:10-13', label), before, after)
            self.assertFalse(plan['places'], label)
            self.assertEqual(plan['parameterChanges'][0]['operation'], 'publish')
        for label in ('publish(data)', 'publish(data) F1:10', 'input data F1:10'):
            plan = prepare(page.replace('inspect(data) F1:10-13', label), before, after)
            self.assertEqual([(p['startLine'], p['reasons']) for p in plan['places']], [(3, ['F1:parameter-type'])])

    def test_insert_does_not_cross_scope_or_guess_between_calls(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: submit(data)\n'
                '  B-->>A: Response\n' + FENCE + '\n')
        before = 'fun submit(data: Request): Response {\n  sender.submit(data)\n  return Response(data)\n}'
        for inserted in ('  if (ready) {\n    prepareResponse(data)\n  }\n',
                         '  check(data)\n  prepareResponse(data)\n'):
            after = before.replace('  sender.submit(data)', inserted + '  sender.submit(data)')
            plan = prepare(page, source(before), source(after))
            self.assertFalse(any(p['kind'].startswith('mermaid-') for p in plan['places']))
            self.assertIn('AMBIGUOUS_INSERTION:F1:11', plan['issues'])

    def test_declaration_variance_distinct_from_use_site(self):
        before = ('// interface Phantom<out X>\nval text = "class Ghost<in T>"\n'
                  'class Producer<out A, B : Box<out R>> { fun publish(data: List<in A>) { } }\n'
                  'interface Consumer<\n in X,\n Y\n> {}')
        after = before.replace('out A', 'in A').replace('in X', 'out X')
        plan = prepare('', source(before), source(after))
        self.assertFalse(plan['parameterChanges'])
        self.assertEqual(len(plan['declarationVariance']), 1)
        variance = plan['declarationVariance'][0]
        self.assertEqual(variance['sourceId'], 'F1')
        for side, expected in (('before', ['out', 'in']), ('after', ['in', 'out'])):
            items = variance[side]
            self.assertEqual([(item['kind'], item['owner']) for item in items],
                             [('class', 'Producer'), ('interface', 'Consumer')])
            self.assertEqual([[p['parameter'] for p in item['parameters']] for item in items], [['A', 'B'], ['X', 'Y']])
            self.assertEqual([[p['variance'] for p in item['parameters']] for item in items],
                             [[expected[0], 'invariant'], [expected[1], 'invariant']])

    def test_use_site_variance_change_needs_an_owner(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: input data\n'
                '  B->>C: inspect(data) F2:40\n' + FENCE + '\n')
        other = {'F2': {'file': 'fragment.kt', 'startLine': 40, 'text': 'fun inspect(data: Any) { }'}}
        for old_type, new_type in [('List<out Node>', 'List<in Node>'),
                                   ('List<*>', 'List<Node>'),
                                   ('Map<in Key,\n out List<Pair<*, Value>>>', 'Map<in Key,\n out List<Pair<*, *>>>')]:
            before = {**source(f'fun publish(data: {old_type}) {{ }}'), **other}
            after = {**source(f'fun publish(data: {new_type}) {{ }}'), **other}
            plan = prepare(page, before, after)
            self.assertFalse(plan['places'])
            self.assertEqual(len(plan['parameterChanges']), 1)
            change = plan['parameterChanges'][0]
            self.assertEqual((change['sourceId'], change['operation'], change['parameter']), ('F1', 'publish', 'data'))
            self.assertEqual(''.join(change['oldType']), ''.join(old_type.split()))
            self.assertEqual(''.join(change['newType']), ''.join(new_type.split()))
            for label in ('input data F1:10', 'publish(data)'):
                linked = prepare(page.replace('input data', label), before, after)
                self.assertEqual([(p['startLine'], p['reasons']) for p in linked['places']],
                                 [(3, ['F1:parameter-type'])])
            self.assertFalse(prepare(page.replace('input data', 'input data F2:40'), before, after)['places'])

    def test_declaration_site_variance_is_not_a_parameter_change(self):
        page = FENCE + 'mermaid\nsequenceDiagram\n  A->>B: publish(data)\n' + FENCE + '\n'
        for kind in ('class', 'interface'):
            old = f'{kind} Carrier<out T> {{ fun publish(data: T) {{ }} }}'
            plan = prepare(page, source(old), source(old.replace('out T', 'in T')))
            self.assertFalse(plan['parameterChanges'])
            self.assertFalse(plan['places'])
            self.assertTrue(plan['changes'])

    def test_invalid_variance_projections_fail_closed(self):
        for projection in ('out *', 'in *', 'out', 'in out T', '* T'):
            row = {'file': 'fragment.kt', 'startLine': 20, 'text': f'fun publish(data: List<{projection}>) {{ }}'}
            site = next(site for site in M['sites'](row) if site['role'] == 'declaration')
            self.assertIsNone(site['args'], projection)

    def test_generic_parameter_boundaries_and_signature_changes(self):
        types = ('data: Map<Key, Value>, pairs: List<Pair<A, B>>',
                 'data: Map<\n Key,\n Value\n>,\n pairs: List<\n Pair<A, B>\n>?',
                 'data: Map<Key, Value> = emptyMap(), pairs: List<Pair<A, B>> = listOf()')
        for parameters in types:
            row = {'file': 'fragment.kt', 'startLine': 20, 'text': f'fun publish({parameters}) {{ }}'}
            site = next(site for site in M['sites'](row) if site['role'] == 'declaration')
            self.assertEqual(site['args'], ['data', 'pairs'])
            self.assertIn(',', site['details']['data'])
            self.assertEqual(site['details']['pairs'].count('>'), 2)
        page = FENCE + 'mermaid\nsequenceDiagram\n  A->>B: input data, pairs\n' + FENCE + '\n'
        before = source('fun publish(data: Map<Key, Value>, pairs: List<Pair<A, B>>) { }')
        plan = prepare(page, before, source('fun publish() { }'))
        self.assertEqual([(p['startLine'], p['reasons']) for p in plan['places']], [(3, ['F1:signature-inputs'])])

    def test_generic_ambiguity_fails_closed(self):
        for text in ('fun publish(data: Map<Key, Value, count: Int) { }',
                     'fun publish(data: Map<Key, Value>>, count: Int) { }',
                     'fun publish(data: Map<Key, Value>, count: Int = a < b, extra: Int) { }',
                     'publish(a < b, c > d)'):
            row = {'file': 'fragment.kt', 'startLine': 20, 'text': text}
            found = [site for site in M['sites'](row) if site['name'] == 'publish']
            self.assertTrue(not found or found[0]['args'] is None, text)

    def test_removed_homogeneous_branch_arrows(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  alt ready\n    A->>B: reset(owner)\n'
                '    B-->>A: finish()\n  else busy\n      A->>B: reset(owner)\n'
                '    B-->>A: retry()\n  end\n' + FENCE + '\n')
        before = source('if ready:\n  reset(owner)\n  finish()\nelse:\n  reset(owner)\n  retry()')
        after = source('if ready:\n  finish()\nelse:\n  retry()')
        plan = prepare(page, before, after)
        self.assertEqual([(p['startLine'], p['reasons']) for p in plan['places']],
                         [(4, ['F1:removed-call']), (7, ['F1:removed-call'])])
        self.assertEqual(apply(plan, answer(('p1', ''), ('p2', ''))),
                         ''.join(line for line in page.splitlines(keepends=True) if 'reset(' not in line))
        for variant in ('A->>C: reset(owner)', 'A->>B: reset(other)', 'B-->>A: reset(owner)'):
            mixed = page.replace('      A->>B: reset(owner)', '      ' + variant)
            rejected = prepare(mixed, before, after)
            self.assertIn('AMBIGUOUS_REMOVED_ARROWS:reset', rejected['issues'])
            self.assertFalse(any(p['kind'] == 'mermaid-message' for p in rejected['places']))
        partial = prepare(page, before, source('if ready:\n  finish()\nelse:\n  reset(owner)\n  retry()'))
        self.assertFalse(any(p['kind'] == 'mermaid-message' for p in partial['places']))

    def test_signature_consensus_and_disagreement(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: request owner, title, size\n'
                '  B->>C: dispatch(owner, title, size)\n' + FENCE + '\n')
        before = {**source('fun publish(owner: User, title: String, size: Int) { dispatch(owner, title, size) }'),
                  'F2': {'startLine': 40, 'text': 'fun dispatch(owner: User, title: String, size: Int) { }'}}
        after = {**source('fun publish(owner: User) { dispatch(owner) }'),
                 'F2': {'startLine': 40, 'text': 'fun dispatch(owner: User) { }'}}
        plan = prepare(page, before, after)
        entry = next(p for p in plan['places'] if p['startLine'] == 3)
        self.assertEqual(entry['sourceIds'], ['F1', 'F2'])
        self.assertEqual(entry['reasons'], ['F1:consensus-signature-inputs', 'F2:consensus-signature-inputs'])
        for variant in (before['F2']['text'], 'fun dispatch(owner: User, size: Int) { }',
                        'fun dispatch(owner: User, title: Long) { }'):
            mismatch = {**after, 'F2': {'startLine': 40, 'text': variant}}
            rejected = prepare(page, before, mismatch)
            self.assertIn('AMBIGUOUS_INPUTS:publish', rejected['issues'])
            self.assertFalse(any(p['startLine'] == 3 for p in rejected['places']))

    def test_removed_repeated_call_and_unrelated_parameter(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: reset(owner)\n'
                '  B-->>A: restore(reset)\n' + FENCE + '\n')
        before = source('reset(owner)\nreset(other)\nrestore(reset)')
        plan = prepare(page, before, source('restore(reset)'))
        self.assertEqual([(p['startLine'], p['reasons']) for p in plan['places']], [(3, ['F1:removed-call'])])
        self.assertEqual(apply(plan, answer(('p1', ''))), page.replace('  A->>B: reset(owner)\n', ''))
        partial = prepare(page, before, source('reset(other)\nrestore(reset)'))
        self.assertFalse(any(p['kind'] == 'mermaid-message' for p in partial['places']))

    def test_type_and_arity_change_on_input(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: request owner, limit, title\n'
                '  B-->>A: limit(owner)\n  B-->>A: save(title)\n' + FENCE + '\n')
        other = {'F2': {'startLine': 99, 'text': 'limit(owner)\nsave(title)\nval title = packet.title'}}
        before = {**source('fun publish(owner: User, limit: Int, title: String) { carry(owner) }'), **other}
        after = {**source('fun publish(owner: User, limit: Long) { carry(owner) }'), **other}
        plan = prepare(page, before, after)
        self.assertEqual([(p['startLine'], p['reasons']) for p in plan['places']], [(3, ['F1:signature-inputs'])])
        self.assertFalse(prepare(page.replace('limit, title', 'title'), before, after)['places'])
        self.assertFalse(prepare(page.replace('limit, title', 'limit'), before, after)['places'])

    def test_compatible_lexical_pair_and_negative_cases(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  opt ready\n    A->>B: dispatch(owner, title)\n'
                '    B-->>A: finish(owner)\n  end\n' + FENCE + '\n')
        def fragment(text, start):
            return dict(text=text, startLine=start, file='fragment.kt')
        before = {'F1': fragment('if (ready) { service.dispatch(owner, title) }\nfinish(owner)', 10),
                  'F2': fragment('fun dispatch(owner: User, title: String) { carry(owner) }', 50)}
        after = {'F1': fragment('if (ready) { service.dispatch(owner, title, size) }\nfinish(owner)', 10),
                 'F2': fragment('fun dispatch(owner: User, title: String, size: Int) { carry(owner) }', 50)}
        plan = prepare(page, before, after)
        messages = [p for p in plan['places'] if p['kind'] == 'mermaid-message']
        self.assertEqual([(p['startLine'], p['sourceIds']) for p in messages], [(4, ['F1', 'F2'])])
        self.assertTrue(all('compatible-call-and-declaration' in reason for reason in messages[0]['reasons']))
        self.assertFalse(any(p['kind'] == 'mermaid-branch' for p in plan['places']))
        for variant in ('service.dispatch(title, owner, size)', 'service.dispatch(owner, size)'):
            mismatch = {**after, 'F1': fragment('if (ready) { ' + variant + ' }\nfinish(owner)', 10)}
            self.assertFalse(any(p['kind'] == 'mermaid-message' for p in prepare(page, before, mismatch)['places']))
        overload = {'F3': fragment('fun dispatch(owner: User) { carry(owner) }', 80)}
        ambiguous = prepare(page, {**before, **overload}, {**after, **overload})
        self.assertIn('AMBIGUOUS_OPERATION:dispatch', ambiguous['issues'])
        self.assertFalse(any(p['kind'] == 'mermaid-message' for p in ambiguous['places']))

    def test_signature_input_combination_amid_local_and_field_uses(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  A->>B: request owner, title, size\n'
                '  B-->>A: cache owner\n  B-->>A: keep title\n' + FENCE + '\n')
        other = {'F2': {'startLine': 99, 'text': 'val title = packet.title\nval size = packet.size'}}
        before = {**source('fun publish(owner: User, title: String, size: Int) { carry(owner) }'), **other}
        after = {**source('fun publish(owner: User) { carry(owner) }'), **other}
        plan = prepare(page, before, after)
        self.assertEqual([(p['startLine'], p['reasons']) for p in plan['places']], [(3, ['F1:signature-inputs'])])
        for different in ('size, title', 'title', 'size', 'title, size, title'):
            unmatched = page.replace('title, size', different)
            self.assertFalse(prepare(unmatched, before, after)['places'])
        repeated = page.replace('cache owner', 'cache title, size')
        self.assertFalse(prepare(repeated, before, after)['places'])
        other_decl = {'F3': {'startLine': 140, 'text': 'fun upload(title: String, size: Int) { }'}}
        competing = prepare(page, {**before, **other_decl}, {**after, **other_decl})
        self.assertIn('AMBIGUOUS_INPUTS:publish', competing['issues'])
        self.assertFalse(competing['places'])

    def test_multiline_call_and_signature_changes(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  opt ready\n    A->>B: publish(owner, title)\n'
                '    B-->>A: finish(owner)\n  end\n' + FENCE + '\n')
        for prefix in ('publisher.', 'def '):
            before = 'if ready:\n  ' + prefix + 'publish(\n    owner,\n    title,\n  )\n  finish(owner)'
            for arguments in ('owner,\n    extra,\n    title,', 'title,\n    owner,', 'title,'):
                after = before.replace('owner,\n    title,', arguments)
                plan = prepare(page, source(before), source(after))
                self.assertEqual([(p['kind'], p['startLine']) for p in plan['places']], [('mermaid-message', 4)])

    def test_removed_argument_shared_across_sources(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  opt ready\n    A->>B: publish(owner, shared)\n'
                '    B-->>A: finish(shared)\n  end\n' + FENCE + '\n')
        def records(value):
            return {**source('if ready:\n  publish(\n    owner,\n' + value + '  )'),
                    'F2': {'startLine': 20, 'text': 'finish(\n' + value + ')'}}
        plan = prepare(page, records('    shared,\n'), records(''))
        self.assertEqual([(p['startLine'], p['sourceIds']) for p in plan['places']], [(4, ['F1']), (5, ['F2'])])
        self.assertEqual(apply(plan, answer(('p1', '    A->>B: publish(owner)'), ('p2', '    B-->>A: finish()'))),
                         page.replace('owner, shared', 'owner').replace('finish(shared)', 'finish()'))

    def test_arrow_removal_and_note_replacement(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  alt ready\n    A->>B: send()\n'
                '    B-->>A: finish()\n  else busy\n    A->>B: retry()\n  end\n' + FENCE + '\n')
        before = 'if ready:\n  send()\n  finish()\nelse:\n  retry()'
        for ending in ('\n', '\r\n'):
            old_page = page.replace('\n', ending)
            plan = prepare(old_page, source(before), source(before.replace('  send()\n', '')))
            arrow = next(p for p in plan['places'] if p['kind'] == 'mermaid-message')
            self.assertEqual(apply(plan, answer((arrow['id'], ''))),
                             old_page.replace('    A->>B: send()' + ending, ''))
            note = '    Note over A: Sending is skipped'
            self.assertEqual(apply(plan, answer((arrow['id'], note))),
                             old_page.replace(arrow['text'], note))
            with self.assertRaisesRegex(ValueError, 'UNKNOWN_MERMAID_PARTICIPANT'):
                apply(plan, answer((arrow['id'], 'Note over C: skipped')))

    def test_branch_arms_and_nested_early_exit(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  alt ready\n    opt active\n'
                '      A->>B: send()\n    end\n  else busy\n    Note over A: blocked\n  end\n' + FENCE + '\n')
        before = 'if ready:\n  if active:\n    send()\nelse:\n  blocked()'
        plan = prepare(page, source(before), source(before.replace('send()', 'return').replace('blocked()', 'exit()')))
        arrow, note = [p for p in plan['places'] if p['kind'] == 'mermaid-message']
        with self.assertRaisesRegex(ValueError, 'EMPTY_MERMAID_BRANCH'):
            apply(plan, answer((arrow['id'], '')))
        with self.assertRaisesRegex(ValueError, 'DELETE_REQUIRES_MERMAID_ARROW'):
            apply(plan, answer((note['id'], '')))
        with self.assertRaisesRegex(ValueError, 'UNBALANCED_MERMAID_BRANCH'):
            apply(plan, answer((arrow['id'], 'opt retry\nA->>B: retry()')))
        self.assertIn('Note right of B: Return', apply(plan, answer((arrow['id'], 'Note right of B: Return'))))

    def test_shared_identifier_does_not_authorize_another_function(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  alt ready\n    A->>B: send()\n  end\n'
                '  opt ready F2:20\n    A->>B: finish()\n  end\n' + FENCE + '\n')
        original = {**source('if ready:\n  send()'), 'F2': {'startLine': 20, 'text': 'if ready:\n  finish()'}}
        plan = prepare(page, original, {**original, **source('if approved:\n  send()')})
        self.assertFalse(any(p['kind'].startswith('mermaid-') for p in plan['places']))
        linked = prepare(page.replace('alt ready', 'alt ready F1:10'), original,
                         {**original, **source('if approved:\n  send()')})
        self.assertEqual([p['startLine'] for p in linked['places'] if p['kind'] == 'mermaid-branch'], [3])

    def test_adjacent_change_protects_guard_and_other_call(self):
        page = ('# Flow\n\n- Save F1:11\n\n' + FENCE + 'mermaid\nsequenceDiagram\n'
                '  opt ready F1:10-12\n    A->>Store: save(owner, amount)\n'
                '    A->>Store: finish(owner)\n  end\n' + FENCE + '\n')
        before = 'if ready:\n  store.save(owner, amount)\n  store.finish(owner)'
        plan = prepare(page, source(before), source(before.replace('amount', 'price')))
        diagram = [p for p in plan['places'] if p['kind'].startswith('mermaid-')]
        self.assertEqual([p['startLine'] for p in diagram], [8])
        self.assertEqual(apply(plan, answer((diagram[0]['id'], '    A->>Store: save(owner, price)'))),
                         page.replace('amount', 'price'))

    def test_shifts_and_disjoint_ranges(self):
        page = '# Flow\r\n\r\n- Stable F1:10, 22-23\r\n\r\n## Sources\r\n- F1:10, 22-23\r\n'
        def ranges(start):
            return {'F1': {'ranges': [{'startLine': start, 'text': 'one()'},
                                    {'startLine': start + 12, 'text': 'two()\nthree()'}]}}
        plan = prepare(page, ranges(10), ranges(15))
        self.assertEqual(apply(plan, answer()), page.replace('10, 22-23', '15, 27-28'))
        self.assertEqual(plan['places'], [])

    def test_insertion_and_rejections(self):
        page = '# Flow\n\nCheck ready F1:10.\n\nFinish F1:11.\n'
        before = 'ready()\nfinish()'
        plan = prepare(page, source(before), source('ready()\nif blocked: return\nfinish()'))
        insert = next(p for p in plan['places'] if p['kind'] == 'prose-insert')
        self.assertIn('Stop F1:11.\n\n', apply(plan, answer((insert['id'], 'Stop F1:11.'))))
        for bad in [answer(('p999', 'bad')), answer((insert['id'], '# New title')),
                    answer((insert['id'], 'F2:10')), answer((insert['id'], 'F1:90')),
                    answer((insert['id'], 'one'), (insert['id'], 'two')),
                    '{"edits":[],"edits":[]}', '{"edits":[],"page":"overwrite"}']:
            with self.assertRaises(ValueError):
                apply(plan, bad)

    def test_condition_group_and_unchanged_member(self):
        page = (FENCE + 'mermaid\nsequenceDiagram\n  alt ready\n    A->>B: send()\n'
                '  else busy\n    A->>B: retry()\n  end\n' + FENCE + '\n')
        before = 'if ready:\n  send()\nelse:\n  retry()'
        plan = prepare(page, source(before), source(before.replace('ready', 'approved')))
        branch = next(p for p in plan['places'] if p['kind'] == 'mermaid-branch')
        self.assertEqual(branch['groupEndLine'], 7)
        self.assertFalse(any(p['kind'] == 'mermaid-message' for p in plan['places']))
        self.assertEqual(apply(plan, answer((branch['id'], '  alt approved'))),
                         page.replace('ready', 'approved'))
        with self.assertRaisesRegex(ValueError, 'MERMAID_BRANCH_KIND_CHANGED'):
            apply(plan, answer((branch['id'], '  opt approved')))
        with self.assertRaisesRegex(ValueError, 'DELETE_REQUIRES_MERMAID_ARROW'):
            apply(plan, answer((branch['id'], '')))


if __name__ == '__main__':
    unittest.main()
