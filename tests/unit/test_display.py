from tests.support.display import event, variable
import copy
import json
import struct
import tempfile
import unittest
from pathlib import Path

from parser.display import DEFAULT_PROFILE, DEFAULT_SEND_PROFILE, DisplayProfile, ProfileError, ReceiveDisplay






class DisplayTests(unittest.TestCase):
    def test_rathena_dialogue_layout_and_progress_observe_server_packet_meanings(self):
        path = Path(__file__).resolve().parents[2] / 'config' / 'rathena' / 'display.json'
        display = ReceiveDisplay(DisplayProfile.load(path))
        cases = (
            (0x02b4, struct.pack('<I', 12345), 'erasequest 12345;'),
            (0x0192, struct.pack('<HHH16s', 10, 20, 3, b'prontera'),
             '@map_cell map="prontera", x=10, y=20, type=3;'),
            (0x0ba2, struct.pack('<ii', 200, 400), '@setdialogsize 400, 200;'),
            (0x0ba3, struct.pack('<ii', 10, 20), '@setdialogpos 10, 20;'),
            (0x0bb5, struct.pack('<ii', 75, 25), '@setdialogpospercent 75, 25;'),
            (0x0ba1, b'\x02', '@setdialogalign 2;'),
            (0x02f0, struct.pack('<II', 0x123456, 8), '@progressbar seconds=8, color=0x123456;'),
            (0x09d1, struct.pack('<III', 42, 0x123456, 8),
             '@progressbar_npc remaining=8s, color=0x123456, aid=42;'),
            (0x08e2, struct.pack('<BBB16sHHH', 3, 2, 1, b'prontera', 0, 0, 40000),
             '@navigateto map="prontera", x=0, y=0, flag=2, hide=1, mob=40000, type=3;'),
        )
        for pid, body, expected in cases:
            with self.subTest(pid=pid):
                self.assertEqual(display.decode(event(pid, body)).text, expected)

    def test_script_command_observations_follow_the_loaded_profile_not_the_global_target(self):
        from reconstruction.emulator_profiles import using_target
        root = Path(__file__).resolve().parents[2] / 'config'
        packet = event(0xb8f, struct.pack('<I', 101638))
        for selected, other, command in (('rathena', 'auriga', 'item_reform(101638);'),
                                         ('auriga', 'rathena', 'openreform 101638;')):
            with self.subTest(selected=selected), using_target(other):
                display = ReceiveDisplay(DisplayProfile.load(root / selected / 'display.json'))
                self.assertIn(command, display.decode(packet).text)
    def test_book_and_refine_ui_notifications_display_observed_values(self):
        display = ReceiveDisplay(DisplayProfile.load())
        book = display.decode(event(0x294, struct.pack('<ii', 11000, 7)))
        self.assertEqual(book.status, 'decoded')
        self.assertEqual(book.fields, dict(item_id=11000, page=7))
        self.assertEqual(book.text, '@openbook item_id=11000, page=7;')
        self.assertEqual(display.decode(event(0xaa0)).text, '@openrefineui;')

    def test_dressroom_and_stylist_display_retains_wire_fields(self):
        display = ReceiveDisplay(DisplayProfile.load())
        for pid, body, fields in ((0xa02, struct.pack('<H', 1), dict(type=1)),
                                  (0xa38, b'\x01', dict(type=1)),
                                  (0xae2, struct.pack('<BI', 1, 123), dict(type=1, value=123))):
            with self.subTest(pid=pid):
                result = display.decode(event(pid, body))
                self.assertEqual(result.status, 'decoded')
                self.assertEqual(result.fields, fields)

    def test_digit_display_keeps_signed_wire_value(self):
        result = ReceiveDisplay(DisplayProfile.load()).decode(event(0x1b1, struct.pack('<Bi', 3, -123)))
        self.assertEqual(result.status, 'decoded')
        self.assertEqual(result.fields, dict(type=3, value=-123))
        self.assertEqual(result.text, 'showdigit -123,3;')

    def setUp(self):
        self.profile = DisplayProfile.load()
        self.display = ReceiveDisplay(self.profile)

    def test_japanese_dialogue_and_escaping(self):
        raw = struct.pack('<I', 42) + 'こんにちは「テスト」"\\\n'.encode('cp932') + b'\0'
        packet = variable(0xB4, raw)
        result = self.display.decode(packet)
        self.assertEqual(result.status, 'decoded')
        self.assertEqual(result.fields['actor_id'], 42)
        self.assertEqual(result.text, 'mes "こんにちは「テスト」\\"\\\\\\n";')
        self.assertEqual(packet.raw, variable(0xB4, raw).raw)

    def test_typed_dialogue_starts_after_type(self):
        result = self.display.decode(variable(0x972, struct.pack('<IB', 42, 7) + '本文'.encode('cp932') + b'\0'))
        self.assertEqual(result.text, 'mes "本文";\t//type:7')
        self.assertEqual(result.fields['kind'], 7)

    def test_nul_and_no_nul_strings(self):
        for text in (b'hello', b'hello\0ignored'):
            self.assertEqual(self.display.decode(variable(0x8E, text)).fields['text'], 'hello')

    def test_invalid_encoding_is_visible_and_next_packet_survives(self):
        result = self.display.decode(variable(0xB4, struct.pack('<I', 42) + b'\x81'))
        self.assertEqual(result.status, 'error')
        self.assertIn('@decode_error', result.text)
        self.assertEqual(self.display.decode(event(0xB5, struct.pack('<I', 42))).text, 'next;')

    def test_short_fields_fail_without_reading_or_updating_state(self):
        result = self.display.decode(event(0x91, b'broken'))
        self.assertEqual(result.status, 'error')
        self.assertEqual(self.display.states, {})

    def test_fixed_string_with_no_nul_keeps_last_character(self):
        result = self.display.decode(event(0x7FE, b'abcdefghijklmnopqrstuvwx'))
        self.assertEqual(result.text, 'musiceffect "abcdefghijklmnopqrstuvwx";')

    def test_connection_scoped_cutin_state(self):
        close = event(0xB6, struct.pack('<I', 42))
        self.assertEqual(self.display.decode(close).text, 'close;')
        self.display.decode(event(0x1B3, b'image'.ljust(64, b'\0') + b'\x01'))
        self.assertEqual(self.display.decode(close).text, 'close;')
        self.assertEqual(self.display.decode(event(0xB6, struct.pack('<I', 42), 'server-b')).text, 'close;')
        self.display.decode(event(0x1B3, bytes(64) + b'\xff'))
        self.assertEqual(self.display.decode(close).text, 'close;')
        self.display.reset()
        self.assertFalse(self.display.states)

    def test_map_context_and_little_endian_coordinates(self):
        self.display.decode(event(0x91, b'prontera.gat'.ljust(16, b'\0') + struct.pack('<HH', 150, 200)))
        self.assertEqual(self.display.decode(event(0x1D6, struct.pack('<H', 4))).text,
                         '@mapproperty map: prontera.gat, type: 4')
        result = self.display.decode(event(0xBA3, struct.pack('<II', 300, 400)))
        self.assertEqual(result.text, 'mespos 300,400;')

    def test_color_and_variant(self):
        default = struct.pack('<IHHHH', 0xff1122, 400, 12, 0, 0)
        result = self.display.decode(variable(0x1C3, default + b'hello\0'))
        self.assertEqual(result.text, 'announce "hello", 0x9, 0xff1122;')

    def test_64_bit_experience_and_numeric_transforms(self):
        # 0ACC combat/quest gains stay out of the observation log; getexp is NPC adoption only.
        result = self.display.decode(event(0xACC, struct.pack('<IQHH', 42, 2**40, 1, 0)))
        self.assertEqual(result.text, '')
        self.assertEqual(result.fields['experience'], 2**40)
        self.assertEqual(result.fields['kind'], 1)
        self.assertEqual(self.display.decode(event(0xA36, struct.pack('<IB', 42, 19))).fields['percent'], 95)
        self.assertEqual(self.display.decode(event(0xAB9, struct.pack('<H', 5))).text, 'itempreview 3;')

    def test_camerainfo_f32_fields_are_observation_only(self):
        # Auriga clif_camerainfo / PACKET 0x0A78: show@2, range@3, rotation@7, latitude@11 (15B).
        raw = struct.pack('<Bfff', 0, 12.34, 56.78, -9.0)
        result = self.display.decode(event(0xA78, raw))
        self.assertEqual(result.status, 'decoded')
        self.assertEqual(result.name, 'Camera info')
        self.assertEqual(result.fields['show'], 0)
        self.assertAlmostEqual(result.fields['range'], 12.34, places=5)
        self.assertAlmostEqual(result.fields['rotation'], 56.78, places=5)
        self.assertAlmostEqual(result.fields['latitude'], -9.0, places=5)
        self.assertTrue(result.text.startswith('@camerainfo show=0, range='))
        self.assertIn('rotation=', result.text)
        self.assertIn('latitude=', result.text)
        short = self.display.decode(event(0xA78, raw[:-1]))
        self.assertEqual(short.status, 'error')
        document = json.loads(DEFAULT_PROFILE.read_text(encoding='utf-8'))
        for packet in document['packets']:
            if '0A78' in packet['ids']:
                packet['fields']['range'] = {'offset': 3, 'type': 'f32', 'scale': 100}
                break
        else:
            self.fail('0A78 camerainfo rule missing')
        with self.assertRaises(ProfileError):
            DisplayProfile(document)

    def test_unknown_display_does_not_change_framing_or_send(self):
        result = self.display.decode(event(0xFFFF, b'anything'))
        self.assertEqual(result.status, 'unmapped')
        self.assertIn('0xFFFF', result.text)
        self.assertEqual(self.display.decode(event(0xB5, bytes(4), direction='SEND')).status, 'skipped')

    def test_external_edit_changes_output_without_python_change(self):
        document = json.loads(DEFAULT_PROFILE.read_text(encoding='utf-8'))
        document['packets'][0]['template'] = 'NPC {actor_id}: {text}'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'display.json'
            path.write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
            display = ReceiveDisplay(DisplayProfile.load(path))
            self.assertEqual(display.decode(variable(0xB4, struct.pack('<I', 42) + b'hello\0')).text,
                             'NPC 42: hello')

    def test_reject_bad_profiles_before_capture(self):
        original = json.loads(DEFAULT_PROFILE.read_text(encoding='utf-8'))
        for template in ('{missing}', '{text.__class__}', '{text[0]}', '{text!r}', '{text:10000000}', '{actor_id:{length}}', '{text:04X}'):
            document = copy.deepcopy(original)
            document['packets'][0]['template'] = template
            with self.subTest(template=template), self.assertRaises(ProfileError):
                DisplayProfile(document)
        for decoder in ('execute', {}):
            document = copy.deepcopy(original)
            document['packets'][0]['decoder'] = decoder
            with self.subTest(decoder=decoder), self.assertRaises(ProfileError):
                DisplayProfile(document)
        for field in ({'offset': -1, 'type': 'u32'}, {'offset': 4, 'type': 'pointer'},
                      {'offset': 4, 'type': 'string', 'encoding': 'missing-codec'},
                      {'offset': 4, 'type': 'string', 'encoding': 'hex_codec'}):
            document = copy.deepcopy(original)
            document['packets'][0]['fields']['text'] = field
            with self.subTest(field=field), self.assertRaises(ProfileError):
                DisplayProfile(document)

    def test_duplicate_display_ids_and_json_keys_rejected(self):
        document = json.loads(DEFAULT_PROFILE.read_text(encoding='utf-8'))
        document['packets'].append(copy.deepcopy(document['packets'][0]))
        with self.assertRaises(ProfileError):
            DisplayProfile(document)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'display.json'
            path.write_text('{"version":1,"version":1}', encoding='utf-8')
            with self.assertRaises(ProfileError):
                DisplayProfile.load(path)

    def test_send_profile_uses_separate_direction_and_decodes_action_and_chat(self):
        display = ReceiveDisplay(DisplayProfile.load(DEFAULT_SEND_PROFILE), direction='SEND')
        action = event(0x89, struct.pack('<IB', 42, 7), direction='SEND')
        self.assertEqual(display.decode(action).text, 'SEND actor_action target=42, type=7')
        self.assertEqual(display.decode(event(0x89, struct.pack('<IB', 42, 7))).status, 'skipped')
        text = 'こんにちは'.encode('cp932') + b'\0'
        packet = event(0x8C, struct.pack('<H', 4 + len(text)) + text, direction='SEND')
        self.assertEqual(display.decode(packet).text, 'SEND public_chat "こんにちは"')

    def test_rathena_display_covers_auriga_packet_ids_without_auriga_instance_commands(self):
        from tests.support.world import map_packet
        root = Path(__file__).resolve().parents[2]
        auriga = json.loads((root / 'config' / 'auriga' / 'display.json').read_text(encoding='utf-8'))
        rathena_path = root / 'config' / 'rathena' / 'display.json'
        document = json.loads(rathena_path.read_text(encoding='utf-8'))
        auriga_ids = {packet_id for packet in auriga['packets'] for packet_id in packet['ids']}
        rathena_ids = {packet_id for packet in document['packets'] for packet_id in packet['ids']}
        self.assertEqual(rathena_ids, auriga_ids)
        self.assertFalse(document.get('entity_metadata'))
        for key in ('instance_warp', 'instance_entry_warp', 'instance_map_reference'):
            self.assertNotIn(key, document)
        text = rathena_path.read_text(encoding='utf-8')
        self.assertNotIn('getmdmapname', text)
        self.assertNotIn('mdenter', text)
        display = ReceiveDisplay(DisplayProfile.load(rathena_path))
        self.assertEqual(display.decode(variable(0xB4, struct.pack('<I', 42) + 'hi'.encode('cp932') + b'\0')).text,
                         'mes "hi";')
        self.assertEqual(display.decode(map_packet('1@toy.gat')).text, 'warp "1@toy.gat", 100, 120;')
        self.assertEqual(display.decode(event(0x142, struct.pack('<I', 42))).text, 'input .@num;')
        self.assertEqual(display.decode(event(0x1D4, struct.pack('<I', 42))).text, 'input .@str$;')
        self.assertNotIn("'@", text)

    def test_rathena_generation_profiles_exist_with_matched_status_ids(self):
        root = Path(__file__).resolve().parents[2]
        for name in ('dialogue.json', 'entity_metadata.json', 'shops.json', 'mob_skills.json',
                     'mob_skill_configured.json', 'mob_spawns.json', 'mob_spawn_configured.json',
                     'event_timers.json', 'script_commands.json', 'status_ids.json',
                     'identity_protection.json'):
            path = root / 'config' / 'rathena' / name
            self.assertTrue(path.is_file(), name)
            json.loads(path.read_text(encoding='utf-8'))
        status = json.loads((root / 'config' / 'rathena' / 'status_ids.json').read_text(encoding='utf-8'))
        self.assertEqual(status['target'], 'rathena')
        self.assertEqual(status['source']['commit'], 'd4b8e7b8f16061cc2496d377ac8f777ce72a4f39')
        self.assertEqual(len(status['entries']), 888)
        self.assertEqual(set(status['ambiguous']), {'112', '149', '324', '438', '737', '1316'})
        self.assertEqual(status['entries']['12']['symbol'], 'SC_INCREASEAGI')
        self.assertEqual(status['entries']['12']['script_id'], 32)
        self.assertEqual(status['entries']['12']['argument_policy'], 'review')
        self.assertEqual(status['entries']['12']['adoption'], 'user_policy')
        self.assertEqual(status['entries']['50']['symbol'], 'SC_STRIPWEAPON')
        self.assertEqual(status['entries']['50']['script_id'], 68)
        self.assertEqual(status['entries']['50']['argument_policy'], 'review')
        self.assertIn('12', status['excluded_candidates'])
        self.assertIn('50', status['excluded_candidates'])
        self.assertEqual(status['entries']['621']['argument_policy'], 'val1_only')
        self.assertEqual(status['entries']['665']['argument_policy'], 'val1_only')
        dialogue = json.loads((root / 'config' / 'rathena' / 'dialogue.json').read_text(encoding='utf-8'))
        self.assertNotIn('getmdmapname', json.dumps(dialogue))
        self.assertIn('instance_mapname', dialogue['instance_map_reference'])
        self.assertEqual(dialogue['number'], 'input .@num;')
        self.assertEqual(dialogue['text'], 'input .@str$;')
        self.assertNotIn("'@", json.dumps(dialogue))

    def test_rathena_display_sc_end_converts_icon_ids_and_keeps_unresolved_as_comments(self):
        from pathlib import Path
        rathena_path = Path(__file__).resolve().parents[2] / 'config' / 'rathena' / 'display.json'
        display = ReceiveDisplay(DisplayProfile.load(rathena_path))
        # Adopted icons 12/50 must emit converted SC IDs, never raw icons.
        for icon, script_id, symbol in ((12, 32, 'SC_INCREASEAGI'), (50, 68, 'SC_STRIPWEAPON')):
            result = display.decode(event(0x196, struct.pack('<HIB', icon, 42, 0)))
            self.assertEqual(result.status, 'decoded')
            self.assertEqual(result.fields['effect_id'], icon)
            self.assertEqual(result.fields['status_script_id'], script_id)
            self.assertTrue(result.fields['status_mapped'])
            self.assertEqual(result.text, f'sc_end {script_id},42;\t// icon {icon} {symbol}')
            self.assertNotIn(f'sc_end {icon},', result.text)
        # Existing non-identity mapping (icon != script_id).
        status = json.loads((Path(__file__).resolve().parents[2] / 'config' / 'rathena' / 'status_ids.json').read_text(encoding='utf-8'))
        icon, row = next((int(key), value) for key, value in status['entries'].items()
                         if int(key) != value['script_id'] and int(key) not in (12, 50))
        result = display.decode(event(0x196, struct.pack('<HIB', icon, 7, 0)))
        self.assertEqual(result.text, f'sc_end {row["script_id"]},7;\t// icon {icon} {row["symbol"]}')
        self.assertNotIn(f'sc_end {icon},', result.text)
        # Remaining ambiguous / unknown icons must not become executable sc_end.
        for icon in (112, 149, 324, 438, 737, 1316, 65535):
            result = display.decode(event(0x196, struct.pack('<HIB', icon, 9, 0)))
            self.assertTrue(result.text.startswith('@status_end_unresolved'))
            self.assertNotIn('sc_end ', result.text)
            self.assertEqual(result.fields['effect_id'], icon)
            self.assertFalse(result.fields['status_mapped'])

    def test_actor_comment_uses_npc_name_and_coordinates_when_known(self):
        from tests.support.world import actor_packet, map_packet
        from parser.display import format_actor_comment
        self.assertEqual(format_actor_comment(42, name='案内人', x=150, y=200),
                         '案内人(42), 150, 200')
        self.assertEqual(format_actor_comment(42), 42)
        self.assertEqual(format_actor_comment('self', name='案内人', x=1, y=2), 'self')
        self.display.decode(map_packet())
        self.display.decode(actor_packet(name='案内人', x=150, y=200))
        emotion = self.display.decode(event(0xc0, struct.pack('<IB', 42, 3), connection='flow-a'))
        self.assertEqual(emotion.text, '@emotion 3;\t// 案内人(42), 150, 200')
        self.assertEqual(emotion.fields['actor_comment'], '案内人(42), 150, 200')
        self.assertEqual(emotion.fields['actor_id'], 42)
        unknown = self.display.decode(event(0xc0, struct.pack('<IB', 99, 1), connection='flow-a'))
        self.assertEqual(unknown.text, '@emotion 1;\t// 99')

    def test_showevent_logs_named_flag_changes_and_9999_without_spawn(self):
        from tests.support.world import actor_packet, map_packet
        self.display.decode(map_packet())
        self.display.decode(actor_packet(name='案内人', x=150, y=200))
        first = self.display.decode(event(
            0x446, struct.pack('<IHHHH', 42, 10, 20, 3, 4), connection='flow-a'))
        self.assertEqual(first.text, '@showevent 3, 4;\t// 案内人(42), 10, 20')
        entity = self.display.world.find_current(
            event(0x446, struct.pack('<IHHHH', 42, 10, 20, 3, 4), connection='flow-a'),
            0, 42, kind='NPC', active_only=False)
        self.assertEqual(entity.showevent_flag, 3)
        self.assertEqual(entity.showevent_kind, 4)
        # Unchanged flag/kind: suppress observation log.
        repeat = self.display.decode(event(
            0x446, struct.pack('<IHHHH', 42, 10, 20, 3, 4), connection='flow-a'))
        self.assertEqual(repeat.text, '')
        # Unknown actor without 9999: suppress (no name, not a label sentinel).
        bare = self.display.decode(event(
            0x446, struct.pack('<IHHHH', 77, 10, 20, 1, 2), connection='flow-a'))
        self.assertEqual(bare.text, '')
        # 9999 without spawn: observation-log label only.
        label = self.display.decode(event(
            0x446, struct.pack('<IHHHH', 88, 1, 2, 9999, 0), connection='flow-a'))
        self.assertIn('9999', label.text)
        self.assertIn('NPC判定', label.text)
        self.assertIn('88: 1, 2', label.text)
        self.assertIsNone(self.display.world.find_current(
            event(0x446, struct.pack('<IHHHH', 88, 1, 2, 9999, 0), connection='flow-a'),
            0, 88, kind='NPC', active_only=False))
        # Named NPC receiving 9999 still shows the name and sets the label bit.
        named_label = self.display.decode(event(
            0x446, struct.pack('<IHHHH', 42, 5, 6, 9999, 0), connection='flow-a'))
        self.assertEqual(named_label.text, '@showevent 9999, 0;\t// 案内人(42), 5, 6')
        self.assertTrue(entity.showevent_label)
        self.assertEqual(entity.showevent_flag, 9999)

    def test_send_crypto_keying_packets_display_without_claiming_decrypt(self):
        from parser.definitions import load_lengths
        lengths = load_lengths(Path(__file__).resolve().parents[2] / 'PacketLength.txt')
        self.assertEqual(lengths[0x2A3], 18)
        self.assertEqual(lengths[0x2BD], 10)
        lingo = self.display.decode(event(0x2A3, struct.pack('<IIII', 1, 2, 3, 4)))
        self.assertEqual(lingo.status, 'decoded')
        self.assertEqual(lingo.fields['alg_num'], 1)
        self.assertIn('@send_crypto_lingo_key', lingo.text)
        self.assertIn('decrypt unresolved', lingo.text)
        deform = self.display.decode(event(0x2BD, struct.pack('<II', 5, 6)))
        self.assertEqual(deform.status, 'decoded')
        self.assertEqual(deform.fields['seed'], 5)
        self.assertEqual(deform.fields['add'], 6)
        self.assertIn('@send_crypto_deform_key', deform.text)

