import math
import random
import unittest

from hjyy.sync.avatar import AVATAR, SCHEMA_VERSION, initial_state
from hjyy.sync.delta import Change, Op, apply, changes
from hjyy.sync.engine import Properties
from hjyy.sync.schema import Flag, Rule, View


class Rules(unittest.TestCase):
    def test_old_catalog_backfills_only_missing_r2_fields_and_keeps_unlocks_private(self):
        from hjyy.sync.live import CATALOG, R2_ROOTS, restore_r2
        data = {}
        restore_r2(data)
        self.assertEqual(set(data), set(R2_ROOTS))
        self.assertEqual(data['book_reward_got'], {})
        data['emotion']['unlock_emotions'][748] = 1
        data['chat']['custom_show_expire_ts']['touxiang'] = {137: -1}
        data['book_stuffs_got'][830400] = 1
        stored = CATALOG.project(data, View.STORE)
        restore_r2(stored)
        self.assertEqual(stored, data)
        self.assertEqual(CATALOG.project(stored, View.OWNER), data)
        self.assertEqual(CATALOG.project(stored, View.OBSERVER), {})

    def test_no_elevation_and_independent_persistence(self):
        flags = Flag.ALL_CLIENTS | Flag.PERSISTENT
        root = Rule(dict, flags, children={
            'manual': Rule(int, Flag.MANUAL),
            'save': Rule(int, Flag.PERSISTENT),
            'secret': Rule(int, Flag.SERVER_ONLY | Flag.PERSISTENT),
            'future': Rule(int, Flag.HOMEWORLD_NEED),
            'owner': Rule(dict, Flag.OWN_CLIENT, children={
                'field': Rule(int, Flag.ALL_CLIENTS | Flag.SOUL_NEED)}),
            'list': Rule(list, Flag.ALL_CLIENTS, item=Rule(int, Flag.OWN_CLIENT)),
        })
        data = dict(manual=10, save=11, secret=12, future=13, owner={'field': 2}, list=[3])
        self.assertEqual(root.project(data, View.OWNER), {'owner': {'field': 2}, 'list': [3]})
        self.assertEqual(root.project(data, View.OBSERVER), {})
        self.assertEqual(root.project(data, View.STORE), {'save': 11, 'secret': 12})
        props = Properties(1, root, 1, data)
        props.snapshot_root('owner', View.OWNER).clear()
        self.assertEqual(props.snapshot_root('owner', View.OWNER), data['owner'])
        with self.assertRaises(KeyError):
            props.snapshot_root('owner', View.OBSERVER)
        with self.assertRaises(ValueError):
            root.project(data, 'owner')

    def test_unknown_and_conflicting_rules_block_publication(self):
        with self.assertRaises(ValueError):
            Rule(int, Flag.ALL_CLIENTS | Flag.SERVER_ONLY)
        with self.assertRaises(ValueError):
            Rule(int, Flag(65536))
        with self.assertRaises(ValueError):
            Rule(dict, Flag.ALL_CLIENTS, children={'bad': Rule(int, Flag.PERSISTENT)})
        with self.assertRaises(ValueError):
            Rule(dict, item=Rule(int))
        with self.assertRaises(ValueError):
            Rule(list)
        with self.assertRaises(TypeError):
            AVATAR.children['other'] = Rule(str)
        with self.assertRaises(ValueError):
            AVATAR.project({'unexpected': b'private'}, View.OBSERVER)

    def test_type_boundaries(self):
        for kind, bad_value in [(int, True), (int, 2**63), (int, -2**63 - 1),
                                (float, math.inf), (float, math.nan), (bool, 1),
                                (str, b'not text'), (bytes, 'not bytes'), (int, None)]:
            with self.subTest(kind=kind, value=bad_value), self.assertRaises(ValueError):
                Rule(kind).validate(bad_value)
        with self.assertRaises(ValueError):
            AVATAR.validate({'normal_stuffs_data': {True: {}}})
        rule = Rule(int)
        value = 1
        for _ in range(33):
            rule = Rule(list, item=rule)
            value = [value]
        with self.assertRaises(ValueError):
            rule.validate(value)

    def test_missing_null_delete_and_clear_are_distinct(self):
        old = {'a': 1, 'b': None, 'c': [3], 'd': {'x': 1}}
        new = {'a': None, 'd': {}, 'c': [], 'e': None}
        delta = tuple(changes(old, new))
        self.assertEqual(apply(old, delta), new)
        self.assertEqual({c.path: c.op for c in delta}, {
            ('a',): Op.SET, ('b',): Op.DELETE, ('c',): Op.CLEAR, ('d',): Op.CLEAR,
            ('e',): Op.SET})
        self.assertEqual(old['c'], [3])
        state = Rule(dict, Flag.ALL_CLIENTS, children={'a': Rule(int, Flag.ALL_CLIENTS,
                                                                  nullable=True)})
        self.assertEqual(state.project({'a': None}, View.OWNER), {'a': None})
        with self.assertRaises(ValueError):
            apply(old, (*delta, Change(Op.DELETE, ('no_parent', 'x'))))
        self.assertEqual(old['d'], {'x': 1})


class Sync(unittest.TestCase):
    def setUp(self):
        self.props = Properties(100, AVATAR, SCHEMA_VERSION, initial_state())
        self.me = self.props.join('self', 1, 100)
        self.other = self.props.join('friend', 1, 200)
        self.clients = {}

    def flush(self, who):
        version, prior = self.clients.get(who, (None, None))
        batch = self.props.prepare(who)
        if batch:
            state = batch.replay(who, SCHEMA_VERSION, version, prior)
            self.clients[who] = (batch.revision, state)
            self.props.sent(batch)
        self.assertEqual(self.clients[who][1], self.props.snapshot(who.view))
        return batch

    def test_same_edit_three_views(self):
        self.flush(self.me)
        self.flush(self.other)
        with self.props.edit() as state:
            state['base'] = {'gold': 100, 'nickname': 'hidden'}
            state['aoi_data']['tag'] = 'secret'
            state['jump']['JP'] = 150
            state['equip_views']['hide_weapon'] = True
            state['normal_stuffs_data'][b'abc'] = {'No': 5, 'wrap_count': 3, 'ts_got': 555}
            state['skill_runtime']['skill2mf'][3] = {'ts': 3, 'ids': [7]}
            state['skill_runtime']['skill_rec'][3] = 45
        self.assertEqual([c.path for c in self.flush(self.other).delta],
                         [('equip_views', 'hide_weapon')])
        self.flush(self.me)
        owner = self.clients[self.me][1]
        self.assertTrue(owner['equip_views']['hide_weapon'])
        self.assertEqual(owner['jump']['JP'], 150)
        self.assertEqual(owner['skill_runtime'], {'skill2mf': {3: {'ts': 3, 'ids': [7]}}})
        self.assertEqual(owner['normal_stuffs_data'][b'abc'], {'No': 5, 'wrap_count': 3})
        saved = self.props.snapshot(View.STORE)
        self.assertEqual(saved, {k: owner[k] for k in ('jump', 'normal_stuffs_data', 'equip_views')})
        for target in (owner, saved, self.clients[self.other][1]):
            self.assertNotIn('base', target)
            self.assertNotIn('aoi_data', target)

    def test_edits_are_atomic_and_detached(self):
        self.flush(self.me)
        with self.assertRaises(ValueError):
            with self.props.edit() as state:
                state['jump']['JP'] = 300
                state['equip_views']['hide_weapon'] = 1
        self.assertIsNone(self.flush(self.me))
        with self.assertRaises(RuntimeError):
            with self.props.edit() as state:
                with self.props.edit():
                    pass
        self.assertEqual(self.props.revision, 0)
        with self.props.edit() as state:
            state['jump']['JP'] = 300
            state['jump']['JP'] = 17
        state['jump']['JP'] = 7
        snap = self.props.snapshot(View.OWNER)
        snap['jump'].clear()
        self.assertEqual(self.props.dirty_paths, (('jump', 'JP'),))
        self.assertEqual(self.flush(self.me).delta, (Change(Op.SET, ('jump', 'JP'), 17),))
        with self.props.edit() as state:
            state['jump']['JP'] = 5
            state['jump']['JP'] = 17
        self.assertEqual(self.props.revision, 1)
        self.assertFalse(self.props.dirty_paths)

    def test_list_replacement_and_parent_removal(self):
        with self.props.edit() as state:
            state['equip_views']['dress_views'][2] = {'index': 9, 'dyeing_color': [1, 2, 3]}
        self.flush(self.me)
        self.flush(self.other)
        self.assertEqual(self.props.snapshot(View.STORE)['equip_views']['dress_views'],
                         {2: {'index': 9}})
        with self.props.edit() as state:
            colors = state['equip_views']['dress_views'][2]['dyeing_color']
            del colors[1]
            colors.append(5)
        delta = self.flush(self.other).delta
        self.assertEqual(delta, (Change(Op.SET, ('equip_views', 'dress_views', 2, 'dyeing_color'),
                                        [1, 3, 5]),))
        with self.props.edit() as state:
            state['equip_views']['dress_views'][2]['index'] = 16
            del state['equip_views']['dress_views']
        self.assertEqual(self.flush(self.me).delta, (Change(Op.DELETE, ('equip_views', 'dress_views')),))
        self.flush(self.other)

    def test_late_join_reentry_and_epoch(self):
        with self.props.edit() as state:
            state['jump']['JP'] = 6
            state['equip_views']['standing_version'] = 99
        batch = self.props.prepare(self.other)
        self.assertNotIn('jump', batch.snapshot)
        self.props.leave(self.other)
        with self.assertRaises(ValueError):
            self.props.sent(batch)
        reentered = self.props.join('friend', 1, 200)
        self.assertNotEqual(reentered, self.other)
        self.assertEqual(self.flush(reentered).snapshot['equip_views']['standing_version'], 99)
        switched = self.props.join('friend', 2, 200)
        with self.assertRaises(ValueError):
            self.props.prepare(reentered)
        with self.assertRaises(ValueError):
            batch.replay(switched, SCHEMA_VERSION, None, None)
        self.assertIsNotNone(self.flush(switched).snapshot)

    def test_pending_edits_and_failed_write(self):
        batch = self.props.prepare(self.me)
        with self.assertRaises(RuntimeError):
            self.props.prepare(self.me)
        with self.props.edit() as state:
            state['jump']['JP'] = 6
        self.props.sent(batch)
        self.clients[self.me] = (batch.revision, batch.snapshot)
        update = self.flush(self.me)
        with self.assertRaises(ValueError):
            update.replay(self.me, SCHEMA_VERSION, update.revision, batch.snapshot)
        with self.assertRaises(ValueError):
            update.replay(self.me, SCHEMA_VERSION + 1, batch.revision, batch.snapshot)
        self.props.invalidate(self.me)
        first = self.props.prepare(self.me)
        self.props.invalidate(self.me)
        second = self.props.prepare(self.me)
        with self.assertRaises(ValueError):
            self.props.sent(first)
        second.snapshot['jump']['JP'] = 40
        with self.assertRaises(ValueError):
            self.props.check_pending(second)
        self.props.invalidate(self.me)
        self.assertEqual(self.flush(self.me).snapshot['jump']['JP'], 6)

    def test_no_observer_traffic_for_private_writes(self):
        self.flush(self.me)
        self.flush(self.other)
        with self.props.edit() as state:
            state['jump']['JP'] = 19
        self.assertIsNone(self.flush(self.other))
        self.assertEqual(self.flush(self.me).delta[0].value, 19)
        with self.props.edit() as state:
            state['equip_views']['hide_weapon'] = True
        self.assertEqual(self.flush(self.other).base_revision, 0)
        self.assertEqual(self.flush(self.me).base_revision, 1)

    def test_randomized_replay_with_skipped_ticks(self):
        rng = random.Random(20261221)
        self.flush(self.me)
        self.flush(self.other)
        for i in range(500):
            with self.props.edit() as state:
                bag = state['normal_stuffs_data']
                key = rng.choice([1, 2, '1', b'1', b'\xff'])
                if rng.randrange(3):
                    bag[key] = {'No': 4, 'wrap_count': rng.randrange(1, 100), 'ts_got': i}
                else:
                    bag.pop(key, None)
                state['equip_views']['hide_weapon'] = bool(rng.randrange(2))
                state['jump']['JP'] = i
                state['aoi_data']['tag'] = str(i)
            for who in (self.me, self.other):
                if rng.randrange(7) == 0:
                    self.props.invalidate(who)
                if rng.randrange(3):
                    self.flush(who)
        self.flush(self.me)
        self.flush(self.other)

    def test_observer_projection_cache_is_detached_between_sessions(self):
        second = self.props.join('third', 1, 300)
        first = self.props.prepare(self.other)
        first.snapshot['equip_views']['standing_version'] = 55
        copy = self.flush(second)
        self.assertEqual(copy.snapshot['equip_views']['standing_version'], 0)
        self.props.invalidate(self.other)
        self.flush(self.other)
        with self.props.edit() as draft:
            draft['jump']['JP'] = 111
        self.assertIsNone(self.flush(self.other))
        self.assertIsNone(self.flush(self.other))
        with self.props.edit() as draft:
            draft['equip_views']['standing_version'] = 99
        self.assertEqual(self.flush(self.other).base_revision, 0)
        self.assertEqual(self.flush(second).base_revision, 0)

    def test_delete_recreate_in_one_commit_and_list_middle_delete(self):
        with self.props.edit() as draft:
            draft['normal_stuffs_data'][7] = {'No': 1, 'wrap_count': 5, 'index': 7}
            draft['skill_runtime']['skill2mf'][5] = {'ids': [1, 2, 3]}
        self.flush(self.me)
        with self.props.edit() as draft:
            bag = draft['normal_stuffs_data']
            del bag[7]
            bag[7] = {'No': 2, 'wrap_count': 1}
            del draft['skill_runtime']['skill2mf'][5]['ids'][1]
        batch = self.flush(self.me)
        self.assertIn(Change(Op.DELETE, ('normal_stuffs_data', 7, 'index')), batch.delta)
        self.assertIn(Change(Op.SET, ('skill_runtime', 'skill2mf', 5, 'ids'), [1, 3]), batch.delta)
