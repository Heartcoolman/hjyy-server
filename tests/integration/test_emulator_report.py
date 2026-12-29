import json
from pathlib import Path
import tempfile
import unittest

from scripts.emulator_report import CATALOG_VITALS, PEER_FIELDS, catalog_logs, catalog_summary, report, world_report


class EmulatorReport(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.logs = Path(temporary.name)
        for name in ('sessions.jsonl', 'protocol.jsonl', 'unknown_rpc.jsonl', 'errors.log'):
            (self.logs / name).touch()

    def write(self, filename, **data):
        with (self.logs / filename).open('a') as out:
            print(json.dumps({'session_id': 'a', **data}), file=out)

    def test_empty_or_unknown_session(self):
        with self.assertRaises(ValueError):
            report(self.logs)
        self.write('sessions.jsonl', state='WAIT_LOGIN', timestamp=0)
        with self.assertRaises(ValueError):
            report(self.logs, 'missing')

    def test_world_report_checks_sequences_and_uses_only_matching_rows(self):
        self.write('sessions.jsonl', state='IN_GAME', timestamp=3)
        self.write('unknown_rpc.jsonl', channel='entity', entity_type='PlayerAvatar',
                   rpc_index=5, occurrence_count=2, rpc_name='rpc_demo', arguments=['NOT_PUBLIC'])
        self.write('protocol.jsonl', event='unhandled_totals', state='CLOSED',
                   methods=[['entity', 'PlayerAvatar', 5, 3]])
        self.write('gaps.jsonl', category='table', subject='items.9', reason='missing')
        self.write('gaps.jsonl', category='rpc', subject='test', reason='unresolved')
        row = dict(epoch=1, observer=3, target=8, kind='Npc', template=15147, placement=3)
        self.write('world.jsonl.1', event='create', **row)
        self.write('world.jsonl', event='leave', session_id='b', **row)
        self.write('world.jsonl', event='create', **row)
        self.write('world.jsonl', event='remove', **row)
        self.write('world.jsonl', event='update', fields=['attr.HP'], **row)
        result = world_report(self.logs)
        self.assertNotIn('NOT_PUBLIC', json.dumps(result))
        self.assertEqual(result['unhandled'][0]['calls_at_least'], 3)
        self.assertEqual(result['unresolved_methods'], 0)
        self.assertEqual(len(result['non_rpc_gaps']), 1)
        self.assertEqual(result['world']['changed_fields'], {'attr.HP': 1})
        self.assertEqual(result['world']['sequence_issues'],
                         ['duplicate_create', 'update_without_create'])

    def test_rotated_records_stay_separate_from_later_failure(self):
        self.write('sessions.jsonl.1', state='IN_GAME', timestamp=40)
        self.write('sessions.jsonl', state='CLOSED', timestamp=125)
        self.write('sessions.jsonl', session_id='b', state='WAIT_VERSION', timestamp=130)
        self.write('errors.log', session_id='b', event='reject')
        self.write('protocol.jsonl.1', state='IN_GAME', event='receive',
                   timestamp=41, rpc_name='avatar_heart_bit')
        self.write('protocol.jsonl', state='IN_GAME', event='accepted_move', count=8)
        self.write('protocol.jsonl', state='IN_GAME', event='map_resources',
                   missing_count=1, current_map_missing=True)
        for count in (1, 2, 4):
            self.write('unknown_rpc.jsonl', channel='entity', entity_type='PlayerAvatar',
                       rpc_index=123, occurrence_count=count, arguments=['PRIVATE-TEST'])
        latest = report(self.logs)
        self.assertEqual(latest['session_id'], 'b')
        self.assertEqual(latest['server_errors'], 1)
        self.assertEqual(latest['heartbeat_seconds'], [])
        previous = report(self.logs, 'a')
        self.assertEqual(previous['states'], ['IN_GAME', 'CLOSED'])
        self.assertEqual(previous['server_errors'], 0)
        self.assertEqual(previous['heartbeat_seconds'], [1])
        self.assertEqual(previous['accepted_moves_at_least'], 8)
        self.assertTrue(previous['map_reports'][0]['current_map_missing'])
        self.assertEqual(previous['unhandled_methods'], 1)
        self.assertNotIn('PRIVATE-TEST', json.dumps(previous))

    def test_peer_view_distinguishes_missing_speed_stop_and_private_fields(self):
        self.write('sessions.jsonl', state='IN_GAME', timestamp=3)
        self.write('protocol.jsonl', event='receive', state='IN_GAME', timestamp=5,
                   rpc_name='rpc_stop_run')
        self.write('protocol.jsonl', event='movement_total', state='CLOSED',
                   accepted=5, entity=3, simulated=False)
        row = dict(epoch=1, observer=3, target=7, kind='Avatar')
        self.write('world.jsonl', event='create', **row, fields=[
            'base.nickname', 'base.level', 'base.body_type', 'base.school',
            'equip_views.hide_weapon'], alive_marker=True, motion=[1, 2, 3, 0, 0])
        for speed in (None, 0, 0):
            self.write('world.jsonl', event='position', **row, motion=[2, 2, 3, 1, speed])
        self.write('world.jsonl', event='update', **row, fields=['base.level'])
        self.write('world.jsonl', event='update', **row, fields=['attr.HP'])
        self.write('world.jsonl', event='remove', **row)
        self.write('world.jsonl', event='position', **row, motion=[4, 2, 3, 1, 0])
        self.write('gaps.jsonl', category='rpc', subject='test', reason='unknown')
        result = world_report(self.logs)
        self.assertEqual((result['accepted_moves'], result['run_stop_requests']), (5, 1))
        self.assertIs(result['simulated'], False)
        peer = result['world']['peers'][7]
        self.assertEqual(peer['field_issues'], ['unexpected_update'])
        self.assertEqual(peer['updates'], ['base.level'])
        self.assertEqual((peer['omitted_speeds'], peer['stop_frames'], peer['turns']), (1, 1, 1))
        self.assertEqual(result['world']['sequence_issues'], ['position_without_create'])

    def test_catalog_public_movement_excludes_private_stamina_and_legacy_sessions(self):
        (self.logs / 'gaps.jsonl').touch()
        self.write('sessions.jsonl', state='IN_GAME', timestamp=3)
        row = dict(epoch=1, observer=3, target=7, kind='Avatar')
        shared = ['base.nickname', 'base.level', 'base.body_type', 'base.school',
                  'equip_views.hide_weapon']
        mobility = ['attr.SPD_FAST', 'attr.SPD_SLOW', 'attr.SPD_RIDE_FAST',
                    'jump.InWater', 'jump.InDeepWater', 'mount.used_mount',
                    'mount.is_riding', 'mount.riding_mode', 'mount.is_flying',
                    'mounts_data.dress_mount', 'mounts_data.dress_mounts',
                    'mounts_data.has_mounts']
        slots = ['replace_effect.equip_no', 'replace_effect.fly_no', 'replace_effect.effects']
        self.write('world.jsonl', event='create', **row, catalog_vitals=True,
                   fields=shared + ['attr.HP', 'attr.HP_MAX', 'attr.QINGGONG_VALUE'] + mobility + slots)
        self.write('world.jsonl', event='update', **row, fields=mobility)
        self.write('world.jsonl', event='update', **row, fields=slots)
        for field in ('jump.JP', 'jump.JP_resume_ts', 'attr.FLY_SPD', 'mount.token',
                      'replace_effect.bag', 'replace_effect.freeze_bag'):
            self.write('world.jsonl', event='update', **row, fields=[field])
        self.write('world.jsonl', event='remove', **row)
        self.write('world.jsonl', event='create', **row, alive_marker=True, fields=shared)
        self.write('world.jsonl', event='update', **row, fields=['mount.riding_mode'])
        peer = world_report(self.logs)['world']['peers'][7]
        self.assertEqual(peer['updates'], sorted(mobility) + sorted(slots))
        self.assertEqual(peer['field_issues'], ['unexpected_update'] * 7)

    def test_latest_catalog_only_counts_snapshots_from_this_start(self):
        (self.logs / 'gaps.jsonl').touch()
        with self.assertRaises(ValueError):
            catalog_summary(self.logs, latest=True)
        self.write('server.log', event='started', timestamp=1)
        self.write('sessions.jsonl', state='IN_GAME', timestamp=2)
        self.write('errors.log', event='reject', timestamp=3)
        self.write('protocol.jsonl', state='IN_GAME', event='avatar_snapshot', empty_plans=10)
        self.write('server.log', event='started', timestamp=4)
        self.write('sessions.jsonl', state='IN_GAME', timestamp=5, session_id='b')
        self.write('protocol.jsonl', session_id='b', state='IN_GAME', event='avatar_snapshot', empty_plans=10)
        self.write('world.jsonl', event='create', session_id='b', epoch=1,
                   observer=3, target=7, kind='Avatar', catalog_vitals=True,
                   fields=sorted(PEER_FIELDS | CATALOG_VITALS), empty_plans=10)
        latest = catalog_summary(self.logs, latest=True)
        self.assertEqual([s['errors'] for s in latest['sessions']], [0])
        self.assertEqual(latest['empty_plan_snapshots'], {'peer': 1, 'owner': 1})
        self.assertEqual(catalog_summary(self.logs)['empty_plan_snapshots']['owner'], 2)

    def test_isolated_run_summary_distinguishes_private_effects_and_observer_sync(self):
        (self.logs / 'gaps.jsonl').touch()
        self.write('sessions.jsonl', state='IN_GAME', timestamp=2)
        self.write('protocol.jsonl', state='IN_GAME', timestamp=3, event='receive',
                   rpc_name='finish_task', arguments=['PRIVATE'])
        self.write('protocol.jsonl', state='IN_GAME', event='send',
                   rpc_name='team_member_update_position', positions={'PRIVATE': []})
        self.write('protocol.jsonl', state='IN_GAME', event='team_event',
                   code=1001, result=1, team_id='PRIVATE')
        self.write('protocol.jsonl', state='IN_GAME', event='team_event', code=1001, result='PRIVATE')
        for count in (1, 2, 0, 'PRIVATE'):
            self.write('protocol.jsonl', state='IN_GAME', event='buff_stack', buff=3168196, stacks=count)
        for skill in (101, True, 'PRIVATE'):
            self.write('protocol.jsonl', state='IN_GAME', event='skill_begin', skill=skill)
            self.write('protocol.jsonl', state='IN_GAME', event='damage_component_unavailable',
                       component='PRO_DMG', skill=skill)
        for reason in ('unmatched_hit', 'PRIVATE', None):
            self.write('protocol.jsonl', state='IN_GAME', event='combat_cue_rejected', reason=reason)
        row = dict(epoch=2, observer=3, target=4, kind='Avatar')
        from scripts.emulator_report import CATALOG_VITALS, PEER_FIELDS
        self.write('world.jsonl', **row, event='create', catalog_vitals=True,
                   fields=list(PEER_FIELDS | CATALOG_VITALS | {'combat.in_battle'}))
        self.write('world.jsonl', **row, event='update', fields=['buffs_data.control'],
                   replay=dict(batches=1, nested=1, replace=1))
        self.write('world.jsonl', **row, event='update', fields=['buffs_data.oc_buffs'])
        self.write('world.jsonl', **row, event='sync', sync_event=18)
        self.write('world.jsonl', **dict(row, target=3), event='sync', sync_event=41)
        result = catalog_summary(self.logs)
        self.assertEqual(result['received'], {'finish_task': 1})
        self.assertEqual(result['sent'], {'team_member_update_position': 1})
        self.assertEqual(result['team_results'], {1001: {1: 1}})
        self.assertEqual(result['buff_stacks'], {3168196: {1: 1, 2: 1, 0: 1}})
        self.assertEqual(result['skill_starts'], {101: 1})
        self.assertEqual(result['casts_without_element_damage'], {101: 1})
        self.assertEqual(result['rejected_combat_cues'], {'unmatched_hit': 1})
        self.assertEqual(result['replay']['peer']['nested'], 1)
        self.assertEqual(result['sync'], {'peer': {18: 1}, 'owner': {41: 1}})
        self.assertEqual(result['sessions'][0]['field_issues'], ['unexpected_update'])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_catalog_logs_reject_wrong_or_linked_sessions(self):
        name = 'catalog-fresh-abcdefgh'
        run = self.logs / name
        (run / 'logs').mkdir(parents=True)
        for bad in ('../' + name, 'catalog-server', name):
            with self.assertRaises(ValueError):
                catalog_logs(bad, self.logs.resolve())
        (run / '.lab-session').write_text(name)
        self.assertEqual(catalog_logs(name, self.logs.resolve()), run.resolve() / 'logs')
        (run / 'logs').rmdir()
        (run / 'logs').symlink_to(self.logs)
        with self.assertRaises(ValueError):
            catalog_logs(name, self.logs.resolve())
