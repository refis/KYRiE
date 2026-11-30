from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from reconstruction.event_timer_export import (build_timer_candidate, DEFAULT_PROFILE, load_timer_candidate,
                                                render_timer_text)
from tests.support.event_trials import repeated_report


class EventTimerExportTests(unittest.TestCase):
    def test_script_indent_matches_dialogue_export_and_round_trips(self):
        from reconstruction.event_timer_export import validate_timer_candidate
        report = repeated_report('effect')
        tabbed = build_timer_candidate(report, 0, [100, 1100], confirmed=True, indent='\t')
        spaced = build_timer_candidate(report, 0, [100, 1100], confirmed=True, indent='    ')
        self.assertEqual(tabbed['script_indent'], '\t')
        self.assertIn('\tmisceffect ', tabbed['auriga'])
        self.assertIn('    misceffect ', spaced['auriga'])
        self.assertNotIn('\tmisceffect ', spaced['auriga'])
        self.assertEqual(validate_timer_candidate(deepcopy(tabbed), report, 0), tabbed)

    def test_text_keeps_full_evidence_commented_and_only_regenerated_code_active(self):
        report = repeated_report('effect')
        report['source_sessions'] = {0: 'capture\ninitnpctimer;\n.jsonl', 10: 'other.jsonl'}
        before = deepcopy(report)
        document = build_timer_candidate(report, 0, [100, 1100], confirmed=True)
        text = render_timer_text(document, report, 0)
        evidence, code = text.split('\n', 1)
        self.assertTrue(evidence.startswith('// '))
        self.assertEqual(json.loads(evidence[3:]), json.loads(json.dumps(document)))
        self.assertEqual(code, document['auriga'])
        self.assertNotIn('\ninitnpctimer;', text)
        self.assertIn('OnTimer1100:', code)
        self.assertFalse(document['automatic_start_generated'])
        with self.assertRaises(ValueError):
            render_timer_text(dict(document, auriga='initnpctimer;'), report, 0)
        self.assertEqual(report, before)

    def test_saved_manual_timer_requires_same_report_trial_flags_and_generated_code(self):
        report = repeated_report('effect')
        original = deepcopy(report)
        document = build_timer_candidate(report, 0, [100, 1100], confirmed=True)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'timer.json'
            path.write_text(json.dumps(document), encoding='utf-8')
            self.assertEqual(load_timer_candidate(path, report, 0), document)
            for key, value in (('trial_index', 1), ('automatic_start_generated', True),
                               ('adoption_confirmed', False), ('cause_confirmed', True),
                               ('auriga', 'initnpctimer;'), ('source_report', {}),
                               ('manual_times_ms', [False, 1100]), ('extra', 1)):
                with self.subTest(key=key):
                    path.write_text(json.dumps(dict(document, **{key: value})), encoding='utf-8')
                    with self.assertRaises(ValueError):
                        load_timer_candidate(path, report, 0)
            for raw in ('{"manual_times_ms":[],"manual_times_ms":[]}', '{"time":NaN}'):
                path.write_text(raw, encoding='utf-8')
                with self.assertRaises(ValueError):
                    load_timer_candidate(path, report, 0)
        self.assertEqual(report, original)

    def test_manual_times_form_labels_without_inferred_start_or_overwriting_observations(self):
        report = repeated_report(); before = deepcopy(report)
        result = build_timer_candidate(report, 0, [100, 1100], confirmed=True)
        self.assertIn('OnTimer100:', result['auriga'])
        self.assertIn('OnTimer1100:', result['auriga'])
        self.assertIn('emotion 7;', result['auriga'])
        self.assertIn('emotion 9;', result['auriga'])
        self.assertNotIn('initnpctimer', result['auriga'])
        self.assertNotIn('OnInit:', result['auriga'])
        self.assertFalse(result['server_timer_confirmed'])
        self.assertFalse(result['automatic_start_generated'])
        self.assertEqual(result['source_report']['trials'][0]['events'][1]['offset_ms'], 1000)
        same = build_timer_candidate(report, 0, [100, 100], confirmed=True)['auriga']
        self.assertEqual(same.count('OnTimer100:'), 1)
        self.assertLess(same.index('emotion 7;'), same.index('emotion 9;'))
        self.assertEqual(same.count('end;'), 2)
        mixed = build_timer_candidate(repeated_report('effect'), 0, [100, 1100], confirmed=True)
        self.assertIn('misceffect 9;', mixed['auriga'])
        result['source_report']['trials'][0]['events'][0]['observation']['fields']['value'] = 99
        self.assertEqual(report, before)

    def test_confirmation_quality_manual_time_scope_and_template_invariants_are_required(self):
        report = repeated_report()
        with self.assertRaises(ValueError):
            build_timer_candidate(report, 0, [100, 1100])
        for times in ([], [0, 100], [True, 100], [100, 99], [1, 2147483648], ['100', 200]):
            with self.subTest(times=times), self.assertRaises(ValueError):
                build_timer_candidate(report, 0, times, confirmed=True)
        for index in (-1, True, 99):
            with self.subTest(index=index), self.assertRaises(ValueError):
                build_timer_candidate(report, index, [100, 1100], confirmed=True)
        changed = deepcopy(report); changed['trials'][0]['quality_flags'] = ['overlapping_windows']
        with self.assertRaises(ValueError):
            build_timer_candidate(changed, 0, [100, 1100], confirmed=True)
        for key, value in (('kind', 'sound'), ('actor_id', 99), ('target_observed', False), ('packet_index', None)):
            with self.subTest(key=key):
                changed = deepcopy(report); changed['trials'][0]['events'][1]['observation'][key] = value
                with self.assertRaises(ValueError):
                    build_timer_candidate(changed, 0, [100, 1100], confirmed=True)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'profile.json'
            for key, value in (('label', 'OnTimer0:'), ('header', 'initnpctimer;'),
                               ('emotion', 'emotion 0;'), ('effect', '{value.__class__}'), ('label_end', 'goto Loop;')):
                with self.subTest(key=key):
                    templates = json.loads(DEFAULT_PROFILE.read_text(encoding='utf-8')); templates[key] = value
                    path.write_text(json.dumps(templates), encoding='utf-8')
                    with self.assertRaises(ValueError):
                        build_timer_candidate(report, 0, [100, 1100], confirmed=True, profile=path)

    def test_comparison_only_modes_and_owner_scoped_rows_cannot_be_adopted(self):
        report=repeated_report();before=deepcopy(report)
        for mode in ('dialogue_start','map_arrival','unknown',None):
            changed=deepcopy(report);changed['anchor_type']=mode
            with self.subTest(mode=mode),self.assertRaises(ValueError):
                build_timer_candidate(changed,0,[100,1100],confirmed=True)
        changed=deepcopy(report);changed['include_dialogue_actions']=True
        with self.assertRaises(ValueError):build_timer_candidate(changed,0,[100,1100],confirmed=True)
        for where in ('anchor','event'):
            for marker,value in (('comparison_scope','dialogue_owner'),('anchor_type','dialogue_start')):
                changed=deepcopy(report)
                row=changed['trials'][0]['anchor'] if where=='anchor' else changed['trials'][0]['events'][1]['observation']
                row[marker]=value
                with self.subTest(where=where,marker=marker),self.assertRaises(ValueError):
                    build_timer_candidate(changed,0,[100,1100],confirmed=True)
        self.assertEqual(report,before)

    def test_recipient_context_and_unassigned_announcement_require_explicit_scope(self):
        from reconstruction.event_timer_export import validate_timer_trial
        report=repeated_report();before=deepcopy(report)
        changes=[{'actor_id':99},{'entity_kind':'MOB'},{'target_observed':False},
                 {'capture_session':8},{'flow_id':'other'}]
        changes += [{'context':value} for value in ('external_candidate','input_wait','close_wait','during_dialogue','outside_visibility','review_only')]
        for fields in changes:
            changed=deepcopy(report);changed['trials'][0]['events'][1]['observation'].update(fields)
            with self.subTest(fields=fields),self.assertRaises(ValueError):validate_timer_trial(changed,0)
        for kind in ('music','sound','progress_action','status_action',
                     'script_command','dialogue_size'):
            changed=deepcopy(report);changed['trials'][0]['events'][1]['observation']['kind']=kind
            with self.subTest(kind=kind),self.assertRaises(ValueError):validate_timer_trial(changed,0)
        announcement=deepcopy(report);event=announcement['trials'][0]['events'][1]
        event['association_basis']='selected_timer_window_same_flow'
        event['observation'].update(kind='announcement',actor_id=None,target_observed=False,
            entity_kind='unresolved',npc={},fields={'text':'notice','broadcast_prefix':None})
        self.assertIn('announce "notice",0;',build_timer_candidate(announcement,0,[100,1100],confirmed=True)['auriga'])
        cutin=deepcopy(report);cutin_event=cutin['trials'][0]['events'][1]
        cutin_event['association_basis']='selected_timer_window_same_flow'
        cutin_event['observation'].update(kind='cutin',actor_id=None,target_observed=False,
            entity_kind='unresolved',npc={},fields={'image':'kafra.bmp','position':2})
        cutin_code=build_timer_candidate(cutin,0,[100,1100],confirmed=True)['auriga']
        self.assertTrue(any(line.lstrip().startswith('//') and 'cutin観測' in line
                            and '"kafra.bmp"' in line and 'position=2' in line
                            for line in cutin_code.splitlines()))
        self.assertFalse(any(line.strip().startswith('cutin ') for line in cutin_code.splitlines()))
        unassigned_progress=deepcopy(report);progress_event=unassigned_progress['trials'][0]['events'][1]
        progress_event['association_basis']='selected_timer_window_same_flow'
        progress_event['observation'].update(
            kind='progressbar',actor_id=None,target_observed=False,entity_kind='unresolved',npc={},
            fields={'seconds':5,'color':0x112233})
        progress_code=build_timer_candidate(unassigned_progress,0,[100,1100],confirmed=True)['auriga']
        self.assertTrue(any(line.lstrip().startswith('//') and 'progressbar観測' in line
                            and 'seconds=5' in line and '0x112233' in line
                            for line in progress_code.splitlines()))
        self.assertFalse(any(line.strip().startswith(('progressbar ', 'sleep '))
                             for line in progress_code.splitlines()))
        mapcell=deepcopy(report);mapcell_event=mapcell['trials'][0]['events'][1]
        mapcell_event['association_basis']='selected_timer_window_same_flow'
        mapcell_event['observation'].update(
            kind='mapcell',actor_id=None,target_observed=False,entity_kind='unresolved',npc={},
            fields={'map_name':'test.gat','x':10,'y':20,'cell_type':3},
            map_context={'map_name':'test.gat','map_generation':1})
        mapcell_code=build_timer_candidate(mapcell,0,[100,1100],confirmed=True)['auriga']
        self.assertTrue(any(line.lstrip().startswith('//') and 'mapcell観測' in line
                            and 'x=10' in line and 'cell_type=3' in line
                            for line in mapcell_code.splitlines()))
        self.assertFalse(any(line.strip().startswith('setcell ') for line in mapcell_code.splitlines()))
        for key,value in (('context','input_wait'),('context','close_wait'),('flow_id','other'),('capture_session',9),
                          ('map_context',{'map_name':'other.gat','map_generation':1}),
                          ('map_context',{'map_name':'test.gat','map_generation':2})):
            changed=deepcopy(announcement);changed['trials'][0]['events'][1]['observation'][key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):validate_timer_trial(changed,0)
            changed_cutin=deepcopy(cutin);changed_cutin['trials'][0]['events'][1]['observation'][key]=value
            with self.subTest(cutin_key=key,value=value),self.assertRaises(ValueError):validate_timer_trial(changed_cutin,0)
            changed_progress=deepcopy(unassigned_progress)
            changed_progress['trials'][0]['events'][1]['observation'][key]=value
            with self.subTest(progress_key=key,value=value),self.assertRaises(ValueError):
                validate_timer_trial(changed_progress,0)
        bad_map=deepcopy(mapcell)
        bad_map['trials'][0]['events'][1]['observation']['fields']=dict(
            map_name='other.gat',x=10,y=20,cell_type=3)
        with self.assertRaises(ValueError):validate_timer_trial(bad_map,0)
        changed=deepcopy(announcement);changed['trials'][0]['events'][1].pop('association_basis')
        with self.assertRaises(ValueError):validate_timer_trial(changed,0)
        changed_cutin=deepcopy(cutin);changed_cutin['trials'][0]['events'][1].pop('association_basis')
        with self.assertRaises(ValueError):validate_timer_trial(changed_cutin,0)
        changed_progress=deepcopy(unassigned_progress)
        changed_progress['trials'][0]['events'][1].pop('association_basis')
        with self.assertRaises(ValueError):validate_timer_trial(changed_progress,0)
        self.assertEqual(report,before)

    def test_self_unittalk_manual_export_preserves_text_and_rejects_unsafe_profile_or_target(self):
        report=repeated_report('unittalk')
        message='NPC";\nend;\\日本語'
        for trial in report['trials']:
            trial['events'][1]['observation']['fields']={'text':message}
        before=deepcopy(report)
        result=build_timer_candidate(report,0,[100,1100],confirmed=True)
        self.assertIn('unittalk '+json.dumps(message,ensure_ascii=False)+';',result['auriga'])
        self.assertNotIn('getnpcid',result['auriga'])
        self.assertEqual(result['source_report'],report)
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'candidate.json';target.write_text(json.dumps(result),encoding='utf-8')
            self.assertEqual(load_timer_candidate(target,report,0),result)
            profile=Path(folder)/'profile.json'
            templates=json.loads(DEFAULT_PROFILE.read_text(encoding='utf-8'))
            templates.pop('unittalk');profile.write_text(json.dumps(templates),encoding='utf-8')
            self.assertEqual(build_timer_candidate(report,0,[100,1100],confirmed=True,profile=profile),result)
            for template in ('unittalk "changed";','unittalk {text};\nend;','unittalk getnpcid(0,"Other"),{text};'):
                templates['unittalk']=template;profile.write_text(json.dumps(templates),encoding='utf-8')
                with self.subTest(template=template),self.assertRaises(ValueError):
                    build_timer_candidate(report,0,[100,1100],confirmed=True,profile=profile)
        for fields in ({'text':None},{'text':'x'*65536},{'text':'hello','target':'Other'}):
            changed=deepcopy(report);changed['trials'][0]['events'][1]['observation']['fields']=fields
            with self.subTest(fields_type=type(fields.get('text'))),self.assertRaises(ValueError):
                build_timer_candidate(changed,0,[100,1100],confirmed=True)
        for change in ({'actor_id':99},{'context':'external_candidate'},{'entity_kind':'MOB'},{'target_observed':False}):
            changed=deepcopy(report);changed['trials'][0]['events'][1]['observation'].update(change)
            with self.subTest(change=change),self.assertRaises(ValueError):
                build_timer_candidate(changed,0,[100,1100],confirmed=True)
        self.assertEqual(report,before)

    def test_unassigned_02f0_progressbar_enters_window_as_comment_only(self):
        from reconstruction.event_trials import compare_event_trials
        from tests.support.event_trials import observation
        rows = [
            observation(0),
            observation(1, kind='progressbar', actor_id=None, target_observed=False,
                        entity_kind='unresolved', npc={}, packet_id=0x2f0,
                        fields={'seconds': 4, 'color': 0xabcdef}),
            observation(10),
            observation(11, kind='progressbar', actor_id=None, target_observed=False,
                        entity_kind='unresolved', npc={}, packet_id=0x2f0,
                        fields={'seconds': 4, 'color': 0xabcdef}),
        ]
        report = compare_event_trials(rows, [0, 2], window_ms=2000)
        self.assertEqual([len(trial['events']) for trial in report['trials']], [2, 2])
        self.assertEqual(report['trials'][0]['events'][1]['association_basis'],
                         'selected_timer_window_same_flow')
        code = build_timer_candidate(report, 0, [100, 1100], confirmed=True)['auriga']
        self.assertTrue(any(line.lstrip().startswith('//') and 'seconds=4' in line and '0xABCDEF' in line
                            for line in code.splitlines()))
        self.assertFalse(any(line.strip().startswith(('progressbar ', 'sleep '))
                             for line in code.splitlines()))

    def test_overhead_and_comment_timer_kinds_are_manually_adoptable(self):
        from pathlib import Path
        import tempfile
        report = repeated_report('overhead')
        for trial in report['trials']:
            trial['events'][1]['observation']['fields'] = {'text': '頭上"}'}
        code = build_timer_candidate(report, 0, [100, 1100], confirmed=True)['auriga']
        self.assertIn('showmessage ' + json.dumps('頭上"}', ensure_ascii=False) + ';', code)
        sample = repeated_report('effect_value')
        for trial in sample['trials']:
            trial['events'][1]['observation']['fields'] = {'effect_id': 7, 'value': 9}
        text = build_timer_candidate(sample, 0, [100, 1100], confirmed=True)['auriga']
        self.assertIn('effect=7, value=9', text)
        self.assertTrue(any(line.lstrip().startswith('//') and 'effect=7, value=9' in line
                            for line in text.splitlines()))
        progress = repeated_report('progressbar')
        for trial in progress['trials']:
            trial['events'][1]['observation']['fields'] = {'seconds': 3, 'color': 0x123456}
        progress_code = build_timer_candidate(progress, 0, [100, 1100], confirmed=True)['auriga']
        self.assertTrue(any(line.lstrip().startswith('//') and 'seconds=3' in line and '0x123456' in line
                            for line in progress_code.splitlines()))
        self.assertFalse(any(line.strip().startswith('progressbar ') for line in progress_code.splitlines()))
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'event_timers.json'
            templates = json.loads(Path('config/auriga/event_timers.json').read_text(encoding='utf-8'))
            templates['progressbar'] = 'progressbar {seconds},0x{color_hex};'
            profile.write_text(json.dumps(templates), encoding='utf-8')
            with self.assertRaises(ValueError):
                build_timer_candidate(progress, 0, [100, 1100], confirmed=True, profile=profile)
            templates = json.loads(Path('config/auriga/event_timers.json').read_text(encoding='utf-8'))
            templates['cutin'] = 'cutin {image},{position};'
            profile.write_text(json.dumps(templates), encoding='utf-8')
            cutin = deepcopy(report)
            cutin['trials'][0]['events'][1].update(
                association_basis='selected_timer_window_same_flow')
            cutin['trials'][0]['events'][1]['observation'].update(
                kind='cutin', actor_id=None, target_observed=False, entity_kind='unresolved',
                npc={}, fields={'image':'a.bmp', 'position':1})
            with self.assertRaises(ValueError):
                build_timer_candidate(cutin, 0, [100, 1100], confirmed=True, profile=profile)
            templates = json.loads(Path('config/auriga/event_timers.json').read_text(encoding='utf-8'))
            templates['mapcell'] = 'setcell {map_name},{x},{y},{cell_type};'
            profile.write_text(json.dumps(templates), encoding='utf-8')
            mapcell = deepcopy(report)
            mapcell['trials'][0]['events'][1].update(
                association_basis='selected_timer_window_same_flow')
            mapcell['trials'][0]['events'][1]['observation'].update(
                kind='mapcell', actor_id=None, target_observed=False, entity_kind='unresolved',
                npc={}, fields={'map_name':'test.gat','x':1,'y':2,'cell_type':3},
                map_context={'map_name':'test.gat','map_generation':1})
            with self.assertRaises(ValueError):
                build_timer_candidate(mapcell, 0, [100, 1100], confirmed=True, profile=profile)

    def test_npc_display_action_timer_emits_setnpcdisplay_for_identity_npc(self):
        report = repeated_report('npc_display_action')
        fields = dict(target=dict(name='NPC', map_name='test.gat'),
                      display=dict(class_id=139), outside=False)
        for trial in report['trials']:
            trial['events'][1]['observation']['fields'] = deepcopy(fields)
        code = build_timer_candidate(report, 0, [100, 1100], confirmed=True)['auriga']
        self.assertIn('setnpcdisplay "NPC",139;', code)
        self.assertFalse(any(line.lstrip().startswith('//') and 'setnpcdisplay' in line
                             for line in code.splitlines()))
        targeted = deepcopy(report)
        targeted['trials'][0]['events'][1]['observation']['fields'] = dict(
            target=dict(name='Other', map_name='test.gat'), display=dict(class_id=139), outside=False)
        with self.assertRaises(ValueError):
            build_timer_candidate(targeted, 0, [100, 1100], confirmed=True)
        invalid = deepcopy(report)
        invalid['trials'][0]['events'][1]['observation']['fields'] = dict(
            target=dict(name='NPC', map_name='test.gat'), display=dict(class_id=70000), outside=False)
        with self.assertRaises(ValueError):
            build_timer_candidate(invalid, 0, [100, 1100], confirmed=True)

    def test_event_marker_timer_emits_showevent_with_coordinate_comment(self):
        from pathlib import Path
        import tempfile
        report = repeated_report('event_marker')
        fields = {'x': 1, 'y': 2, 'state': 3, 'kind': 4}
        for trial in report['trials']:
            trial['events'][1]['observation']['fields'] = deepcopy(fields)
        code = build_timer_candidate(report, 0, [100, 1100], confirmed=True)['auriga']
        self.assertIn('showevent 3, 4; // 1, 2', code)
        self.assertFalse(any(line.lstrip().startswith('//') and 'showevent' in line
                             for line in code.splitlines()))
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'event_timers.json'
            templates = json.loads(Path('config/auriga/event_timers.json').read_text(encoding='utf-8'))
            for bad in ('showevent 9, 4; // 1, 2', 'showevent 3, 4;',
                        'showevent 3, 4; // 9, 2'):
                templates['event_marker'] = bad
                profile.write_text(json.dumps(templates), encoding='utf-8')
                with self.subTest(template=bad), self.assertRaises(ValueError):
                    build_timer_candidate(report, 0, [100, 1100], confirmed=True, profile=profile)
        # rAthena profile may keep showevent commented until confirmed.
        rathena = Path('config/rathena/event_timers.json')
        commented = build_timer_candidate(report, 0, [100, 1100], confirmed=True, profile=rathena)['auriga']
        self.assertTrue(any(line.lstrip().startswith('//') and 'showevent 3, 4' in line
                            for line in commented.splitlines()))

    def test_classchange_timer_emits_setnpcdisplay_for_identity_npc(self):
        from pathlib import Path
        import tempfile
        report = repeated_report('classchange')
        for trial in report['trials']:
            trial['events'][1]['observation']['fields'] = {'class_id': 1002, 'kind': 1}
        code = build_timer_candidate(report, 0, [100, 1100], confirmed=True)['auriga']
        self.assertIn('setnpcdisplay "NPC",1002;', code)
        self.assertFalse(any(line.lstrip().startswith('//') and 'setnpcdisplay' in line
                             for line in code.splitlines()))
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'event_timers.json'
            templates = json.loads(Path('config/auriga/event_timers.json').read_text(encoding='utf-8'))
            for bad in ('setnpcdisplay "Other",1002;', 'setnpcdisplay "NPC",999;',
                        '// setnpcdisplay {target},{class_id};'):
                templates['classchange'] = bad
                profile.write_text(json.dumps(templates), encoding='utf-8')
                with self.subTest(template=bad), self.assertRaises(ValueError):
                    build_timer_candidate(report, 0, [100, 1100], confirmed=True, profile=profile)
        oversized = deepcopy(report)
        oversized['trials'][0]['events'][1]['observation']['fields'] = {'class_id': 70000, 'kind': 1}
        with self.assertRaises(ValueError):
            build_timer_candidate(oversized, 0, [100, 1100], confirmed=True)
        report['npc_identity']['map_name'] = '1@toy.gat'
        for trial in report['trials']:
            trial['anchor']['npc']['map_name'] = '1@toy.gat'
            for event in trial['events']:
                event['observation']['npc']['map_name'] = '1@toy.gat'
        rathena = build_timer_candidate(report, 0, [100, 1100], confirmed=True,
                                        profile=Path('config/rathena/event_timers.json'))['auriga']
        self.assertIn('setnpcdisplay(instance_npcname("NPC"),1002);', rathena)

    def test_visibility_action_timer_allows_cloak_anywhere_and_hide_on_instance_only(self):
        from pathlib import Path
        import tempfile
        cloak = repeated_report('visibility_action')
        for trial in cloak['trials']:
            trial['events'][1]['observation']['fields'] = dict(
                commands=['cloakonnpc'], target=None, options=4, previous_options=0)
        cloak_code = build_timer_candidate(cloak, 0, [100, 1100], confirmed=True)['auriga']
        self.assertIn('cloakonnpc;', cloak_code)
        self.assertNotIn('hideonnpc;', cloak_code)

        instance = repeated_report('visibility_action')
        for trial in instance['trials']:
            trial['anchor']['npc'] = dict(trial['anchor']['npc'], map_name='1@toy.gat')
            for event in trial['events']:
                event['observation']['npc'] = dict(event['observation']['npc'], map_name='1@toy.gat')
            trial['events'][1]['observation']['fields'] = dict(
                commands=['hideonnpc', 'cloakoffnpc'], target=None, options=2, previous_options=4)
        instance['npc_identity'] = dict(instance['npc_identity'], map_name='1@toy.gat')
        code = build_timer_candidate(instance, 0, [100, 1100], confirmed=True)['auriga']
        self.assertIn('hideonnpc;', code)
        self.assertIn('cloakoffnpc;', code)
        self.assertFalse(any(line.lstrip().startswith('//') and 'hideonnpc' in line
                             for line in code.splitlines()))

        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'event_timers.json'
            templates = json.loads(Path('config/auriga/event_timers.json').read_text(encoding='utf-8'))
            for bad in ('hideonnpc "Other";', '// {command};', 'emotion 1;'):
                templates['visibility_action'] = bad
                profile.write_text(json.dumps(templates), encoding='utf-8')
                with self.subTest(template=bad), self.assertRaises(ValueError):
                    build_timer_candidate(instance, 0, [100, 1100], confirmed=True, profile=profile)

        non_instance_hide = repeated_report('visibility_action')
        for trial in non_instance_hide['trials']:
            trial['events'][1]['observation']['fields'] = dict(
                commands=['hideonnpc'], target=None, options=2, previous_options=0)
        with self.assertRaises(ValueError):
            build_timer_candidate(non_instance_hide, 0, [100, 1100], confirmed=True)

        targeted = deepcopy(instance)
        targeted['trials'][0]['events'][1]['observation']['fields'] = dict(
            commands=['cloakonnpc'], target=dict(name='Other', map_name='1@toy.gat'),
            options=4, previous_options=0)
        with self.assertRaises(ValueError):
            build_timer_candidate(targeted, 0, [100, 1100], confirmed=True)
        invalid = deepcopy(cloak)
        invalid['trials'][0]['events'][1]['observation']['fields'] = dict(
            commands=['viewpoint'], target=None, options=0, previous_options=None)
        with self.assertRaises(ValueError):
            build_timer_candidate(invalid, 0, [100, 1100], confirmed=True)

    def test_viewpoint_timer_emits_supported_command_and_comments_out_of_range(self):
        from pathlib import Path
        import tempfile
        report = repeated_report('viewpoint')
        fields = dict(kind=1, x=100, y=200, marker_id=7, color=0xff123456)
        for trial in report['trials']:
            trial['events'][1]['observation']['fields'] = deepcopy(fields)
        code = build_timer_candidate(report, 0, [100, 1100], confirmed=True)['auriga']
        self.assertIn('viewpoint 1,100,200,7,0x123456;', code)
        self.assertFalse(any(line.lstrip().startswith('//') and 'viewpoint' in line
                             for line in code.splitlines()))
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'event_timers.json'
            templates = json.loads(Path('config/auriga/event_timers.json').read_text(encoding='utf-8'))
            for bad in ('viewpoint 9,100,200,7,0x123456;', '// viewpoint {kind},{x},{y},{marker_id},{color};',
                        'viewpoint {kind},{x},{y},{marker_id},{color};\nend;'):
                templates['viewpoint'] = bad
                profile.write_text(json.dumps(templates), encoding='utf-8')
                with self.subTest(template=bad), self.assertRaises(ValueError):
                    build_timer_candidate(report, 0, [100, 1100], confirmed=True, profile=profile)
            templates = json.loads(Path('config/auriga/event_timers.json').read_text(encoding='utf-8'))
            templates['viewpoint_observation'] = 'viewpoint {kind},{x},{y},{marker_id},{color};'
            profile.write_text(json.dumps(templates), encoding='utf-8')
            unsupported_profile = deepcopy(report)
            unsupported_profile['trials'][0]['events'][1]['observation']['fields'] = dict(
                kind=3, x=100, y=200, marker_id=7, color=0xff123456)
            with self.assertRaises(ValueError):
                build_timer_candidate(unsupported_profile, 0, [100, 1100], confirmed=True, profile=profile)
        unsupported = deepcopy(report)
        unsupported['trials'][0]['events'][1]['observation']['fields'] = dict(
            kind=3, x=100, y=200, marker_id=7, color=0xff123456)
        unsupported_code = build_timer_candidate(unsupported, 0, [100, 1100], confirmed=True)['auriga']
        self.assertTrue(any(line.lstrip().startswith('//') and '未対応値を含むviewpoint観測' in line
                            and 'type=3' in line
                            for line in unsupported_code.splitlines()))
        self.assertFalse(any(line.strip().startswith('viewpoint ') for line in unsupported_code.splitlines()))
        oversized = deepcopy(report)
        oversized['trials'][0]['events'][1]['observation']['fields'] = dict(
            kind=1, x=2000, y=200, marker_id=7, color=0xff123456)
        oversized_code = build_timer_candidate(oversized, 0, [100, 1100], confirmed=True)['auriga']
        self.assertTrue(any(line.lstrip().startswith('//') and 'x=2000' in line
                            for line in oversized_code.splitlines()))
        self.assertFalse(any(line.strip().startswith('viewpoint ') for line in oversized_code.splitlines()))

    def test_unittalk_audit_is_preliminary_bounded_and_keeps_source_reasons(self):
        from tools.audit_event_trial_review import review_unittalk
        from tests.support.event_trials import observation
        rows=[observation(1,kind='unittalk',fields={'text':'hello'}),
              observation(2,kind='unittalk',fields={'text':'wait'},context='close_wait'),
              observation(3,kind='unittalk',fields={'text':'mob'},entity_kind='MOB'),
              observation(4,kind='unittalk',fields={'text':'unknown'},entity_kind='unresolved',target_observed=False,npc={}),
              observation(5)]
        original=deepcopy(rows)
        result=review_unittalk(rows,max_details=2)
        self.assertEqual(result['count'],4)
        self.assertEqual(result['preliminary_anchor_candidates'],1)
        self.assertEqual(result['exclusion_reason_counts']['context_close_wait'],1)
        self.assertEqual(result['exclusion_reason_counts']['not_npc'],2)
        self.assertEqual(result['omitted_details'],2)
        self.assertEqual(result['details'][0]['packet_index'],100)
        self.assertTrue(result['preliminary_only'])
        self.assertFalse(result['manual_adoption_performed'])
        self.assertEqual(rows,original)
        for limit in (0,True,1001):
            with self.assertRaises(ValueError):review_unittalk(rows,limit)
