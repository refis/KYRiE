from copy import deepcopy
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from reconstruction.world import WorldStore
from reconstruction.dialogue import DialogueStore
from reconstruction.auriga import AurigaRenderer
from reconstruction.branches import build_merged, conversation_path
from reconstruction.quest_info import collect_quest_info_links, quest_flow_rows, render_quest_info
from reconstruction.quests import ADD_LENGTHS
from reconstruction.quest_reference import (
    load_quest_references, questinfo_comparison, questinfo_draft, questinfo_rules_draft,
)
from tests.support.world import map_packet, actor_packet
from tests.support.dialogue import packet
from tests.support.branches import NPC


def addition(quest_id=12345, timestamp=1.0):
    body = struct.pack('<IBIIH', quest_id, 1, 0, 999, 2) + bytes(ADD_LENGTHS[0xb0c] - 17)
    return packet(0xb0c, body, timestamp=timestamp, connection='flow-a', flow='')


def marker(actor=42, x=10, y=20, state=1, kind=2, timestamp=1.0):
    return packet(0x446, struct.pack('<IHHHH', actor, x, y, state, kind),
                  timestamp=timestamp, connection='flow-a', flow='')


def talk(pid, data=b'', direction='RECV', timestamp=1.0):
    return packet(pid, data, direction, timestamp=timestamp, connection='flow-a', flow='')


class QuestInfoLinkTests(unittest.TestCase):
    def test_questinfo_numeric_comparison_requires_explicit_npc_scope(self):
        self.assertEqual(questinfo_comparison('BaseLevel', '>=', 99), 'BaseLevel >= 99')
        self.assertEqual(questinfo_comparison('QUEST_PROGRESS', '==', 2), 'QUEST_PROGRESS == 2')
        clause = questinfo_comparison("'phase", '>=', 3, 'NPC "A"')
        self.assertEqual(clause, 'getvariableofnpc(\'phase, "NPC \\"A\\"") >= 3')
        for variable, npc in (("'phase", ''), ('BaseLevel', 'NPC'), ('value; end', '')):
            with self.subTest(variable=variable, npc=npc), self.assertRaises(ValueError):
                questinfo_comparison(variable, '>=', 1, npc)

    def test_quest_reference_cp932_and_manual_draft(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'quests.lua'
            text = (
                'QuestInfoList = {\n\t[1] = {},\n\t[2] = {\n'
                '\t\tTitle = "試験",\n\t\tDescription = {\n'
                '\t\t\t"<NAVI>[案内]<INFO>test,11,22,0,1,0</INFO></NAVI>",\n'
                '\t\t\t"<ITEM>[素材]<INFO>1036</INFO></ITEM>を1個渡す"\n'
                '\t\t},\n\t},\n}\n'
            )
            path.write_bytes(text.encode('cp932'))
            references = load_quest_references(path)
        self.assertEqual(set(references), {2})
        self.assertEqual(references[2].title, '試験')
        self.assertEqual(references[2].navigation, (('案内', 'test', 11, 22),))
        self.assertEqual(references[2].item_ids, (1036,))
        self.assertEqual(questinfo_draft('QTYPE_QUEST', '', 'countitem(1036) >= 1'),
                         'questinfo QTYPE_QUEST, QMARK_NONE, "countitem(1036) >= 1";')
        with self.assertRaises(ValueError):
            questinfo_draft('QTYPE_QUEST; end;', '', '')

    def test_questinfo_draft_preserves_first_match_order_and_marks_shadowed_rules(self):
        fallback = ('QTYPE_NONE', '', '')
        conditional = ('QTYPE_QUEST', 'QMARK_YELLOW', 'countitem(1036) >= 1')
        code, shadowed = questinfo_rules_draft([fallback, conditional])
        self.assertEqual(code.splitlines(), [questinfo_draft(*fallback), questinfo_draft(*conditional)])
        self.assertEqual(shadowed, [2])
        code, shadowed = questinfo_rules_draft([conditional, fallback])
        self.assertEqual(code.splitlines(), [questinfo_draft(*conditional), questinfo_draft(*fallback)])
        self.assertEqual(shadowed, [])

    def test_questinfo_condition_allows_nested_functions_and_ignores_quoted_text(self):
        condition = 'BaseLevel >= 99 && getvariableofnpc(\'flags[0], "npc(foo);") && CHECKQUEST(12)'
        self.assertIn('getvariableofnpc', questinfo_draft('QTYPE_QUEST', '', condition))
        for condition, reason in (
            ('getitem(1036, 1)', 'getitem'),
            ('countitem(1036] > 0', '括弧'),
            ('getvariableofnpc(\'flag, "NPC)', '文字列'),
            ('BaseLevel >= 99; end', '文区切り'),
        ):
            with self.subTest(condition=condition), self.assertRaisesRegex(ValueError, f'ルール 1.*{reason}'):
                questinfo_rules_draft([('QTYPE_QUEST', '', condition)])

    def test_questinfo_condition_checks_argument_count_without_splitting_strings_or_nested_calls(self):
        condition = 'countitem(getvariableofnpc(getelementofarray(\'ids, 0, 1), "NPC, East")) >= 1'
        self.assertIn('NPC, East', questinfo_draft('QTYPE_QUEST', '', condition))
        for condition in ('checkquest()', 'countitem(1036, 2)', 'getvariableofnpc(\'flag, )',
                          'getelementofarray(\'ids)', 'getelementofarray(\'ids, , 1)'):
            with self.subTest(condition=condition), self.assertRaisesRegex(ValueError, 'ルール 1.*引数'):
                questinfo_rules_draft([('QTYPE_QUEST', '', condition)])

    def _talk_then(self, events, *, actor=42, name='レイジー#ep20_end01'):
        world = WorldStore()
        store = DialogueStore(world=world)
        sequence = [map_packet(), actor_packet(actor_id=actor, name=name),
                    talk(0x90, struct.pack('<IB', actor, 1), 'SEND'),
                    talk(0xb4, struct.pack('<I', actor) + b'hello\0')]
        sequence.extend(events)
        for event in sequence:
            world.apply(event)
            store.apply(event)
        item = store.sessions[0]
        if not item.npc.get('name'):
            item.npc = dict(NPC, name=name, actor_id=actor)
        return item

    def test_setquest_then_showevent_emits_onquestinfo_with_quest_comment(self):
        item = self._talk_then([
            addition(12345),
            marker(42, 368, 222, 0, 1),
            talk(0xb6, struct.pack('<I', 42)),
        ])
        self.assertEqual(len(item.quest_info_links), 1)
        link = item.quest_info_links[0]
        self.assertEqual(link['quest_id'], 12345)
        self.assertEqual(link['quest_kind'], 'quest_add')
        self.assertEqual((link['state'], link['kind'], link['x'], link['y']), (0, 1, 368, 222))
        self.assertEqual(link['target_name'], 'レイジー#ep20_end01')
        before = deepcopy(item)
        code = AurigaRenderer().render(item)
        self.assertIn('setquest 12345;', code)
        self.assertIn('OnQuestInfo:', code)
        self.assertIn('showevent 0, 1, "レイジー#ep20_end01";', code)
        self.assertIn('// 12345: 368, 222', code)
        self.assertLess(code.index('setquest 12345;'), code.index('OnQuestInfo:'))
        self.assertIn('end;', code.split('OnQuestInfo:', 1)[1])
        self.assertFalse(any(line.strip().startswith('// イベントアイコン') for line in code.splitlines()))
        body, _, quest = code.partition('OnQuestInfo:')
        self.assertNotIn('showevent', body)
        self.assertIn('showevent', quest)
        self.assertEqual(item, before)
        tokens = conversation_path('', item, strict=False)
        self.assertFalse(any(token['kind'] == 'event_marker' for token in tokens))

    def test_after_close_delquest_then_showevent_associates(self):
        world = WorldStore()
        store = DialogueStore(world=world)
        for event in (
                map_packet(), actor_packet(name='案内人'),
                talk(0x90, struct.pack('<IB', 42, 1), 'SEND'),
                talk(0xb4, struct.pack('<I', 42) + b'bye\0'),
                talk(0xb6, struct.pack('<I', 42)),
                talk(0x146, struct.pack('<I', 42), 'SEND', timestamp=2.0),
                talk(0x2b4, struct.pack('<I', 3593), timestamp=2.5),
                marker(42, 10, 20, 2, 3, timestamp=3.0)):
            world.apply(event)
            store.apply(event)
        item = store.sessions[0]
        if not item.npc.get('name'):
            item.npc = dict(NPC)
        self.assertEqual(len(item.quest_info_links), 1)
        self.assertEqual(item.quest_info_links[0]['quest_kind'], 'quest_delete')
        self.assertEqual(item.quest_info_links[0]['quest_id'], 3593)
        self.assertTrue(item.quest_info_links[0]['after_close_reply'])
        code = AurigaRenderer().render(item)
        self.assertIn('close2;', code)
        self.assertIn('delquest 3593;', code)
        self.assertIn('OnQuestInfo:', code)
        self.assertIn('showevent 2, 3, "案内人";', code)
        self.assertIn('// 3593: 10, 20', code)

    def test_unassociated_event_marker_stays_comment_only(self):
        item = self._talk_then([
            marker(42, 1, 2, 3, 4),
            talk(0xb6, struct.pack('<I', 42)),
        ])
        self.assertFalse(item.quest_info_links)
        code = AurigaRenderer().render(item)
        self.assertNotIn('OnQuestInfo:', code)
        self.assertFalse(any(line.strip().startswith('showevent') for line in code.splitlines()))
        self.assertTrue(any('イベントアイコン' in line for line in code.splitlines()))

    def test_external_marker_after_setquest_uses_target_name(self):
        item = self._talk_then([
            actor_packet(actor_id=43, name='看板#mark'),
            addition(12345),
            marker(43, 5, 6, 1, 0),
            talk(0xb6, struct.pack('<I', 42)),
        ], name='話者')
        self.assertEqual(len(item.quest_info_links), 1)
        self.assertEqual(item.quest_info_links[0]['target_name'], '看板#mark')
        self.assertEqual(len(item.external_presentations), 1)
        self.assertTrue(item.external_presentations[0].get('quest_info_linked'))
        code = AurigaRenderer().render(item)
        self.assertIn('showevent 1, 0, "看板#mark";', code)
        self.assertIn('// 12345: 5, 6', code)
        self.assertFalse(any('イベントアイコンの外部候補' in line for line in code.splitlines()))

    def test_collect_and_merge_keep_chronological_unique_links(self):
        first = self._talk_then([
            addition(12345), marker(42, 1, 1, 0, 1), talk(0xb6, struct.pack('<I', 42)),
        ])
        second = deepcopy(first)
        second.id = 2
        second.quest_info_links[0] = dict(
            second.quest_info_links[0], quest_id=999, quest_packet_index=100,
            marker_packet_index=101, quest_timestamp=10.0, marker_timestamp=11.0)
        rows = collect_quest_info_links(first, second, first)
        self.assertEqual([row['quest_id'] for row in rows], [12345, 999])
        group = build_merged([('one', first)])['groups'][0]
        code = AurigaRenderer().render_merged(group)
        self.assertIn('OnQuestInfo:', code)
        self.assertIn('showevent 0, 1, "レイジー#ep20_end01";', code)

    def test_rathena_quest_marker_output_preserves_evidence_without_legacy_label(self):
        item = self._talk_then([
            addition(12345), marker(42, 8, 9, 0, 1), talk(0x2b4, struct.pack('<I', 12345)),
            talk(0xb6, struct.pack('<I', 42)),
        ])
        code = AurigaRenderer(Path('config/rathena/dialogue.json')).render(item)
        self.assertIn('quest=12345, icon=0, color=1', code)
        self.assertIn('erasequest 12345;', code)
        self.assertNotIn('delquest 12345;', code)
        self.assertNotIn('OnQuestInfo:', code)
        self.assertFalse(any(line.strip().startswith(('showevent ', 'questinfo ')) for line in code.splitlines()))

    def test_render_quest_info_rejects_bad_label(self):
        with self.assertRaises(ValueError):
            render_quest_info(
                [dict(quest_id=1, state=0, kind=1, x=1, y=2, target_name='A')],
                dict(onquestinfo='OnInit:', showevent_quest='x', end='end;', indent='\t'))

    def test_quest_flow_rows_include_unlinked_then_linked_in_order(self):
        item = self._talk_then([
            addition(100),
            addition(200),
            marker(42, 1, 2, 0, 1),
            talk(0xb6, struct.pack('<I', 42)),
        ])
        # Latest unmatched quest (200) consumes the showevent; 100 stays unlinked.
        self.assertEqual(len(item.quest_info_links), 1)
        self.assertEqual(item.quest_info_links[0]['quest_id'], 200)
        rows = quest_flow_rows(item)
        self.assertEqual([row['quest_id'] for row in rows], [100, 200])
        self.assertFalse(rows[0]['linked'])
        self.assertTrue(rows[1]['linked'])
        self.assertEqual((rows[1]['state'], rows[1]['kind'], rows[1]['x'], rows[1]['y']), (0, 1, 1, 2))

    def test_quest_flow_includes_later_counters_only_for_selected_lifetime(self):
        item = self._talk_then([addition(100)])
        added = item.resource_observations[0]
        index = added['packet_index']

        def counter(offset, flow_id=added['flow_id']):
            return dict(added, kind='quest_count', packet_index=index + offset, flow_id=flow_id,
                        fields=dict(layout='0AFE', objective_kind='indexed_objective_id', entries=[
                            dict(quest_id=100, objective_id=55, objective_index=2,
                                 current_count=offset, required_count=10),
                            dict(quest_id=200, objective_id=66, objective_index=1,
                                 current_count=offset, required_count=20),
                        ]))

        item.resource_observations.append(counter(1))
        observations = [added, counter(1), counter(2, 'another-flow'), counter(3),
                        dict(added, packet_index=index + 4), counter(5)]
        rows = quest_flow_rows(item, quest_observations=observations)
        self.assertEqual([(row['quest_packet_index'], row['quest_id']) for row in rows],
                         [(index, 100), (index + 1, 100), (index + 1, 200), (index + 3, 100)])
        self.assertEqual((rows[-1]['objective_kind'], rows[-1]['objective_index'],
                          rows[-1]['current_count'], rows[-1]['required_count']),
                         ('indexed_objective_id', 2, 3, 10))


if __name__ == '__main__':
    unittest.main()
