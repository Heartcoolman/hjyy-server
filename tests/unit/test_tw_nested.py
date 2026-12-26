"""Check typed writes against independent full snapshot decoding."""
from dataclasses import replace
import unittest

from generated import common_pb2 as pb
from hjyy.diagnostics import replay
from hjyy.protocol.area_props import assignments
from hjyy.protocol.entity_id import new_id
from hjyy.services.tables import TableError
from hjyy.services.visibility import changed_fields
from hjyy.sync.avatar import KEEP, PUBLIC, PRIVATE
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE, LIVE_VERSION, replacements
from hjyy.sync.nested import child_writes
from hjyy.sync.schema import Rule, View
from hjyy.sync.snapshot import owner_fields
from hjyy.sync.tw_permissions import empty_plans, verify_permissions
from tests.simulator.protocol import apply_area_updates, read_area_fields


class Projection(unittest.TestCase):
    def test_avatar_checks_wire_plans_and_rejects_extra_private_fields(self):
        def encode(fields):
            message = pb.AreaCreateEntityMsg()
            message.props.props.extend(assignments(fields))
            return message.SerializePartialToString()

        public = {'base': {'level': 1}}
        fields = dict(public, jingmai_data=empty_plans())
        private = dict(fields, friends={'chat_history': []})
        self.assertEqual(replay.check_avatar(encode(private)), 10)
        self.assertEqual(replay.check_avatar(encode(fields), public), 10)
        for bad in (private, public, dict(fields, jingmai_data={})):
            with self.assertRaises(ValueError):
                replay.check_avatar(encode(bad), public)
        with self.assertRaises(ValueError):
            replay.check_avatar(encode(public))

    def test_map_operations_and_lists_preserve_key_types(self):
        before = {'chat_history': [], 'blacklist': {}}
        target = new_id()
        values = [
            {'chat_history': [target], 'blacklist': {target: 1}},
            {'chat_history': [], 'blacklist': {}},
        ]
        wire = read_area_fields(assignments({'friends': before}))
        for after in values:
            ops = list(child_writes('friends', before, after))
            self.assertEqual(ops[0].oper, 9)
            apply_area_updates(wire, ops)
            self.assertEqual(wire, read_area_fields(assignments({'friends': after})))
            before = after
        self.assertEqual(ops[1].oper, 4)
        before, after = {1: {1: 'a', '1': 2}}, {1: {1: 'b', '1': 3}}
        ops = list(child_writes('mounts_data', before, after))
        self.assertEqual(ops[0].path[1].ivalue, 1)
        self.assertEqual(ops[0].name.ivalue, 1)
        self.assertEqual(ops[1].name.svalue, b'1')
        wire = read_area_fields(assignments({'mounts_data': before}))
        apply_area_updates(wire, ops)
        self.assertEqual(wire, read_area_fields(assignments({'mounts_data': after})))

    def test_coalesced_stack_change_is_a_leaf_on_one_subscription(self):
        bag = 'normal_stuffs_data'
        key = new_id().hex()
        state = Properties(1, LIVE, LIVE_VERSION, {
            bag: {'capacity': 40, key: dict(No=313001, wrap_count=3, index=1)}})
        owner, other = state.join('self', 1, 1), state.join('peer', 1, 2)
        for viewer in (owner, other):
            state.sent(state.prepare(viewer))
        wire = read_area_fields(assignments(owner_fields(state.snapshot(View.OWNER))))
        for count in (2, 1):
            with state.edit() as data:
                data[bag][key]['wrap_count'] = count
        batch = state.prepare(owner)
        packet = replacements(state, batch)
        item, = packet.props
        self.assertEqual([p.svalue for p in item.path], [bag.encode(), key.encode()])
        self.assertEqual((item.name.svalue, item.value.ivalue), (b'wc', 1))
        self.assertEqual(list(changed_fields(packet)), [bag + '.item.wc'])
        self.assertIsNone(state.prepare(other))
        apply_area_updates(wire, packet.props)
        self.assertEqual(wire, read_area_fields(assignments(owner_fields(state.snapshot(View.OWNER)))))
        state.sent(batch)
        with state.edit() as data:
            del data[bag][key]
        packet = replacements(state, state.prepare(owner))
        self.assertEqual([p.oper for p in packet.props], [4, 6])
        apply_area_updates(wire, packet.props)
        self.assertEqual(wire, {bag: {'capacity': 40, 'count': 0}})
        self.assertIsNone(state.prepare(other))

    def test_replay_detects_lost_and_mistyped_bytes_without_advancing_the_cursor(self):
        schema = Rule(dict, PUBLIC, children={
            'groups': Rule(dict, PUBLIC, keys=(int, str), item=Rule(
                list, PUBLIC, item=Rule(int, PUBLIC))),
        })
        state = Properties(1, schema, 1, {'groups': {1: [2], '1': [3]}})
        viewer = state.join('own', 1, 1)
        state.sent(state.prepare(viewer))
        with state.edit() as data:
            data['groups'] = {'1': [4], 2: [3, 4]}
        batch = state.prepare(viewer)
        packet = replacements(state, batch)
        counts = replay.check(state, batch, packet.SerializeToString())
        self.assertEqual(counts, dict(batches=1, nested=3, delete=1, insert=1, replace=1, list=2))
        packet.guid = 2
        with self.assertRaises(ValueError):
            replay.check(state, batch, packet.SerializeToString())
        packet.guid = 1
        del packet.props[-1]
        with self.assertRaises(ValueError):
            replay.check(state, batch, packet.SerializeToString())
        state.check_pending(batch)
        packet = replacements(state, batch)
        next(item for item in packet.props if item.oper == 9).oper = 8
        with self.assertRaises(ValueError):
            replay.check(state, batch, packet.SerializeToString())

    def test_owner_data_and_public_plan_placeholders_never_alias(self):
        own, public = empty_plans(), empty_plans()
        own[1]['points'][1001] = {}
        self.assertFalse(public[1]['points'])
        self.assertFalse(own[2]['points'])
        self.assertEqual(set(public), set(range(1, 11)))

    def test_permission_expansion_and_unknown_declarations_fail(self):
        verify_permissions(LIVE)
        def widen(root, name, flags):
            group = LIVE.children[root]
            child = replace(group, children={**group.children, name: Rule(int, flags)})
            return replace(LIVE, children={**LIVE.children, root: child})

        for name in ('exp', 'gold', 'silver'):
            with self.subTest(name=name), self.assertRaisesRegex(TableError, 'private_field'):
                verify_permissions(widen('base', name, PUBLIC | KEEP))
        with self.assertRaisesRegex(TableError, 'unknown_declaration'):
            verify_permissions(widen('base', 'unreviewed', PRIVATE))
        bag = replace(LIVE.children['normal_stuffs_data'], flags=PUBLIC | KEEP)
        with self.assertRaisesRegex(TableError, 'unknown_entity_root'):
            verify_permissions(replace(LIVE, children={**LIVE.children, 'normal_stuffs_data': bag}))
