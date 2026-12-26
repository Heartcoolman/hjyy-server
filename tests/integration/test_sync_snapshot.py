from dataclasses import replace
from pathlib import Path
import unittest

from generated import common_pb2 as pb
from hjyy.config import Config
from hjyy.services.character import build_character
from hjyy.sync.avatar import AVATAR, SCHEMA_VERSION, initial_state
from hjyy.sync.engine import Properties
from hjyy.sync.snapshot import creation_props, login_properties, owner_login_props
from tests.simulator.protocol import read_area_fields


def simulator_decodes(message):
    parsed = pb.AoiProp.FromString(message.SerializeToString())
    return read_area_fields(parsed.props)


class CreationSnapshots(unittest.TestCase):
    def test_two_observers_one_target(self):
        target = 2**64 - 1
        props = Properties(target, AVATAR, SCHEMA_VERSION, initial_state())
        with props.edit() as state:
            state['normal_stuffs_data'][8] = {'wrap_count': 3, 'ts_got': 8}
            state['equip_views']['hide_weapon'] = True
            state['jump']['JP'] = 123
        for observer in [target, 20, 30]:
            who = props.join(str(observer), 1, observer)
            batch = props.prepare(who)
            msg = creation_props(props, batch, position=pb.PositionInfo(guid=target))
            props.sent(batch)
            self.assertEqual(msg.guid, target)
            self.assertEqual(msg.pos.guid, target)
            data = simulator_decodes(msg)
            self.assertEqual(data['equip_views']['hide_weapon'], 1)
            if observer == target:
                self.assertEqual(data['normal_stuffs_data'], {8: {'wrap_count': 3}})
                self.assertEqual(data['jump']['JP'], 123)
            else:
                self.assertEqual(set(data), {'equip_views'})

    def test_snapshot_cannot_encode_delta_or_wrong_position(self):
        p = Properties(2, AVATAR, SCHEMA_VERSION, initial_state())
        observer = p.join('peer', 1, 3)
        snapshot = p.prepare(observer)
        with self.assertRaises(ValueError):
            creation_props(p, snapshot, position=pb.PositionInfo(guid=3))
        p.sent(snapshot)
        with p.edit() as state:
            state['equip_views']['hide_weapon'] = True
        update = p.prepare(observer)
        with self.assertRaisesRegex(ValueError, 'Incremental'):
            creation_props(p, update)
        p.leave(observer)
        with self.assertRaises(ValueError):
            creation_props(p, snapshot)

    def test_bootstrap_identity_and_appearance_are_isolated(self):
        char, _ = build_character(dict(nickname='甲', school=1, face_info_version=2, hair=17),
                                  Config.for_test(Path('.')))
        state = login_properties(char, 1, 1001)
        other = state.prepare(state.join('b', 1, 2))
        self.assertEqual(simulator_decodes(creation_props(state, other)), {})
        with self.assertRaises(ValueError):
            owner_login_props(state, other, char, None)
        me = state.prepare(state.join('a', 1, 1))
        with self.assertRaises(ValueError):
            owner_login_props(state, me, replace(char, id=b'other'), None)
        values = simulator_decodes(owner_login_props(state, me, char, pb.PositionInfo(guid=1)))
        self.assertEqual(set(values), {'base', 'hostnum', 'attr', 'appearance',
                                       'tasks_data', 'tasks_finish_map'})
        self.assertEqual(values['tasks_data'], {})
        self.assertEqual(values['tasks_finish_map'], {})
        self.assertEqual(values['base']['GraphParameters'], {})
        self.assertEqual(values['attr'], {'HP': 100, 'HP_MAX': 100})
        self.assertEqual(values['base']['nickname'], '甲'.encode())
        self.assertEqual(values['appearance']['hair'], 17)
        self.assertNotIn('gold', values['base'])

    def test_only_owner_gets_binary_v2_face_and_no_unverified_tasks(self):
        for version, face in [(2, b'\x03\xff'), (1, {'id': 7}), (2, b''), (3, b'other')]:
            with self.subTest(version=version, face_type=type(face)):
                char, _ = build_character(dict(nickname='甲', school=1, face_info_version=version,
                                               face_info=face), Config.for_test(Path('.')))
                state = login_properties(char, 1, 1001)
                with self.assertRaises(ValueError):
                    state.schema.validate({'tasks_finish_map': {1: 1}})
                peer = state.prepare(state.join('b', 1, 2))
                self.assertEqual(simulator_decodes(creation_props(state, peer)), {})
                me = state.prepare(state.join('a', 1, 1))
                fields = simulator_decodes(owner_login_props(state, me, char, None))
                if version == 2 and face:
                    self.assertEqual(fields['base']['face_info'], face)
                else:
                    self.assertNotIn('face_info', fields['base'])
                self.assertEqual(fields['appearance']['face_info'], face)
                self.assertEqual(fields['tasks_finish_map'], {})

    def test_different_internal_keys_cannot_collapse_on_the_wire(self):
        state = initial_state()
        state['normal_stuffs_data'] = {b'1': {'No': 1}, '1': {'No': 2}}
        p = Properties(1, AVATAR, SCHEMA_VERSION, state)
        me = p.prepare(p.join('own', 1, 1))
        with self.assertRaisesRegex(ValueError, 'duplicate property key'):
            creation_props(p, me)
