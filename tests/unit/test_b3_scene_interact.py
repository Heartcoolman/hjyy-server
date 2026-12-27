"""TW 63.1.1.79 isolated scene checks. server-only draft."""
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_b3_scene_interact
from hjyy.entities.avatar_members.registry import Registry
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.services import b3_scene_interact as svc, battle_effects, item_routing, p10_scene as scene
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync import b3_scene_interact as fields, tw_permissions
from hjyy.sync.live import CATALOG, FieldError, default_instance_data
from hjyy.sync.schema import View
from tests.unit import test_p10_scene as p10


def total(state, number):
    return sum(item['wrap_count'] for _, item in item_entries(state[NORMAL_BAG])
               if item.get('No') == number)


class SceneTests(unittest.IsolatedAsyncioTestCase):
    # Reuse the in-memory checkpoint driver, movement and mutual AOI fixtures
    # without inheriting or rediscovering the P10 test cases.
    setUp = p10.SceneTests.setUp
    entity = p10.SceneTests.entity
    delivered = p10.SceneTests.delivered
    change = p10.SceneTests.change
    flush = p10.SceneTests.flush
    transform = p10.SceneTests.transform
    candidates = p10.SceneTests.candidates
    watch = p10.SceneTests.watch
    fixture = p10.SceneTests.fixture
    last = p10.SceneTests.last
    relog = p10.SceneTests.relog
    disconnect = p10.SceneTests.disconnect

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.schema = fields.extend(CATALOG)
        cls.catalog = RpcCatalog.load(EXPORT)
        cls.registry = Registry(catalog=cls.catalog).current
        cls.items = NormalItems.load(cls.tw)

    def avatar(self, **kwargs):
        p = p10.SceneTests.avatar(self, **kwargs)
        p.b3_scene_runtime = {}
        p.actor.body.body_type = scene.root(p, 'base')['body_type']
        initial = p.actor.properties.snapshot(View.OWNER)
        fields.restore(initial)
        self.items.initialize(initial)
        initial.setdefault('instance_data', default_instance_data())
        cap = self.tw.get('jump_resume', p.actor.body.school)['QP_total']
        self.fixture(p, **{key: initial[key] for key in (*fields.ROOTS, NORMAL_BAG, 'instance_data')
                           if key in initial},
                     attr=dict(QINGGONG_VALUE=cap),
                     jump=dict(JP=float(cap), JP_resume_speed=0.0, JP_resume_accelerated_speed=0.0,
                               JP_resume_ts=float(time.time())))
        return p

    async def rpc(self, p, name, *args, **kwargs):
        method = self.registry.by_name[name]
        args, kwargs = decode_args(encode_args(args, kwargs))
        args.extend(kwargs[k] for k in method.match_keywords(len(args), kwargs))
        await method.handler(p.session, name, args)

    def grant(self, p, *stacks):
        state = p.actor.properties.snapshot(View.STORE)
        item_routing.grant_stacks(state, self.tw, stacks, bind=1)
        self.fixture(p, **{NORMAL_BAG: state[NORMAL_BAG]})
        return next(k for k, entry in item_entries(state[NORMAL_BAG]) if entry['No'] == stacks[0][0])

    async def tick(self, p):
        async with p.lock:
            await svc.tick_locked(self.world, p, time.monotonic())

    async def test_battle_ally_can_release_the_actual_pressure_point_after_channel(self):
        helper, target = self.avatar(number=2081), self.avatar(number=2081)
        helper.combat.in_battle = target.combat.in_battle = True
        inst = object()
        self.world.dungeons = SimpleNamespace(instance_for_player=lambda p: inst)
        no = self.tw.get('hit_points', '300508_1_30050801')['buffs'][0]['no']
        cfg = self.tw.get('buff_interact', self.tw.get('buffs', f'{no}_1')['Interact_id'])
        start = time.time()
        battle_effects.apply(target.combat.effects, self.tw, no, start, 2081)
        wire = scene.eid(target)
        with patch.object(svc.time, 'time', return_value=start + cfg['Interact_duration'] - .01):
            await self.rpc(helper, 'buff_interact_with', wire, no)
        self.assertIn(no, target.combat.effects)
        with patch.object(svc.time, 'time', return_value=start + cfg['Interact_duration']):
            x, y, z = target.actor.body.position
            helper.actor.body.position = (x + cfg['Interact_radius'] + .1, y, z)
            await self.rpc(helper, 'buff_interact_with', wire, no)
            self.assertIn(no, target.combat.effects)
            helper.actor.body.position = (x, y, z)
            helper.space_id = b'other-instance'
            await self.rpc(helper, 'buff_interact_with', wire, no)
            self.assertIn(no, target.combat.effects)
            helper.space_id = target.space_id
            await self.rpc(target, 'buff_interact_with', wire, no)
            self.assertIn(no, target.combat.effects)
            await self.rpc(helper, 'buff_interact_with', wire, no)
        self.assertNotIn(no, target.combat.effects)
        self.assertTrue(helper.combat.in_battle and target.combat.in_battle)

    def test_routes_and_permissions(self):
        routes = imp_b3_scene_interact.ROUTES
        self.assertEqual(len(routes), 72)
        for n, method in routes.items():
            self.assertEqual(method.signatures, set(self.catalog.get(n).sampled_arities), n)
            self.assertEqual(method.requires, 'catalog')
            self.assertIs(self.registry.by_name[n].handler, svc.request)
        with patch.dict(tw_permissions._GROUPS, fields.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(self.schema)
        state = {}
        fields.restore(state)
        stored = self.schema.project(state, View.STORE)
        peer = self.schema.project(state, View.OBSERVER)
        self.assertEqual(set(stored), {'tame_horse', 'hook'})
        self.assertEqual(peer, {})
        state.update(attach_action=dict(node_name='hold_idle'), mount_interact={})
        self.assertEqual(set(self.schema.project(state, View.OBSERVER)),
                         {'mount_interact', 'attach_action'})
        self.assertEqual(self.schema.project(state, View.STORE), stored)

    async def test_training_relogin_deadline_atomic_grant_and_duplicate(self):
        p = self.avatar()
        key = self.grant(p, (355001, 1), (301200, 1))
        await self.rpc(p, 'tame_horse_tame', key)
        self.assertEqual(self.replies[-1][2:], (0, key))
        job = scene.root(p, 'tame_horse')[key]
        self.assertEqual((job['No'], job['status']), (3, 1))
        self.assertNotIn('tame_horse', p.actor.properties.snapshot(View.OBSERVER))
        self.assertEqual(total(p.actor.properties.snapshot(View.STORE), 301200), 0)
        before = p.actor.properties.revision
        await self.rpc(p, 'tame_horse_tame', key)
        self.assertEqual(p.actor.properties.revision, before)
        p = self.relog(p)
        self.assertEqual(scene.root(p, 'tame_horse')[key], job)
        with patch.object(svc.time, 'time', return_value=job['deadline_ts']):
            await self.tick(p)
            await self.tick(p)
        state = p.actor.properties.snapshot(View.STORE)
        self.assertEqual(total(state, 206001), 1)
        self.assertEqual(total(state, 355001), 0)
        self.assertFalse(state['tame_horse'])

    async def test_feed_boundary_and_no_trained_reward_from_status_packet(self):
        p = self.avatar()
        key = self.grant(p, (355002, 1), (301201, 1))
        before = p.actor.properties.snapshot(View.STORE)
        await self.rpc(p, 'tame_horse_tame', key)
        self.assertEqual(self.replies[-1][2], 108725)
        await self.rpc(p, 'interactcom_tame_success_and_notify')
        self.assertEqual(self.replies[-1][2], 108723)
        self.assertEqual(before, p.actor.properties.snapshot(View.STORE))
        self.assertEqual(total(before, 301201), 1)

    async def test_wild_horse_visible_authority_throttle_and_single_award(self):
        p, other = self.avatar(number=10), self.avatar(number=10)
        animal = next(iter(svc.candidates(self.world, p, 10).values()))
        wire = self.watch(p, animal)
        self.watch(other, animal)
        await self.rpc(p, 'rpc_interactcom_try_catch', wire)
        self.assertEqual(self.replies[-1][2], 0)
        await self.rpc(other, 'rpc_interactcom_try_catch', wire)
        self.assertNotEqual(self.replies[-1][2], 0)
        await self.rpc(p, 'interactcom_tame_success_and_notify')
        self.assertEqual(self.replies[-1][2], 108723)
        await self.rpc(p, 'rpc_interactcom_try_tame', 1)
        await self.rpc(p, 'rpc_interactcom_try_tame', 1)
        self.assertEqual(self.replies[-1][2:], (108722, 1))
        while 'catch' in p.b3_scene_runtime:
            remaining = svc._RIGHT - p.b3_scene_runtime['catch']['count']
            p.b3_scene_runtime['catch']['next'] -= svc._INTERVAL
            await self.rpc(p, 'rpc_interactcom_try_tame', 2)
            self.assertLess(svc._RIGHT - p.b3_scene_runtime.get('catch', {}).get('count', svc._RIGHT),
                            remaining)
        self.assertNotIn(animal.guid, svc.candidates(self.world, p, 10))
        await self.rpc(p, 'interactcom_tame_success_and_notify')
        self.assertEqual(total(p.actor.properties.snapshot(View.STORE), 355002), 1)

    async def test_saddle_ownership_and_teardown(self):
        p = self.avatar(ride=1)
        await self.rpc(p, 'rpc_mount_equip_saddle', 1, 1)
        self.assertEqual(self.replies[-1][2], 111070)
        self.fixture(p, mounts_data=dict(has_saddles={1: -1}))
        await self.rpc(p, 'rpc_mount_equip_saddle', 1, 1)
        self.assertEqual(self.replies[-1][2], 0)
        self.assertEqual(scene.root(p, 'mounts_data')['dressed_mount_saddles'], {1: 1})
        await self.rpc(p, 'rpc_mount_unequip_saddle', 1, 1)
        self.assertFalse(scene.root(p, 'mounts_data')['dressed_mount_saddles'])

    async def test_dance_bear_pendant_flight_and_visibility(self):
        p = self.avatar(ride=83)
        await self.rpc(p, 'rpc_mount_start_dancing', 83, b'')
        self.assertEqual(self.last(p, 'equips_do_event')['event'], 24)
        self.assertIn(83, p.actor.properties.snapshot(View.OBSERVER)['mounts_data']['action_states'])
        self.assertNotIn('action_states', p.actor.properties.snapshot(View.STORE)['mounts_data'])
        await self.rpc(p, 'rpc_mount_end_dancing', 83)
        self.assertFalse(scene.root(p, 'mounts_data')['action_states'])
        await self.rpc(p, 'rpc_ride_fly_up')
        self.assertFalse(scene.root(p, 'mount')['is_flying'])
        p = self.avatar(ride=88)
        await self.rpc(p, 'rpc_mount_start_lie_down', 88, b'')
        await self.rpc(p, 'rpc_mount_end_lie_down', 88)
        self.assertEqual(self.last(p, 'equips_do_event')['event'], 32)
        await self.rpc(p, 'rpc_mount_pendant_change', 88, 'add', 1, 715)
        self.assertNotIn('mount_pendant', scene.root(p, 'mount'))
        self.fixture(p, mounts_data=dict(has_mounts={88: -1, 89: -1}))
        await self.rpc(p, 'rpc_mount_pendant_change', 88, 'add', 1, 715)
        self.assertEqual(scene.root(p, 'mount')['mount_pendant'], {88: {1: 715}})
        await self.rpc(p, 'rpc_mount_pendant_change', 88, 'remove', 1)
        self.assertFalse(scene.root(p, 'mount')['mount_pendant'])
        p = self.avatar(ride=91)
        await self.rpc(p, 'rpc_ride_fly_up')
        self.assertTrue(scene.root(p, 'mount')['is_flying'])
        svc.validate_mount(p.actor.properties.snapshot(View.OWNER), self.tw)
        await self.rpc(p, 'rpc_ride_fly_down')
        self.assertFalse(scene.root(p, 'mount')['is_flying'])
        broken = p.actor.properties.snapshot(View.OWNER)
        broken['mount'].update(is_riding=False, is_flying=True)
        with self.assertRaises(FieldError):
            svc.validate_mount(broken, self.tw)

    async def test_guests_require_two_current_sessions_and_matching_offer(self):
        owner, guest = self.avatar(ride=91), self.avatar()
        await self.rpc(guest, 'mount_interact_add', 91, scene.eid(owner), {})
        self.assertFalse(scene.root(guest, 'mount_interact'))
        await self.rpc(owner, 'mount_interact_owner_invite', 91, scene.eid(guest), {})
        await self.rpc(guest, 'mount_interact_add', 91, scene.eid(owner), {})
        self.assertEqual(scene.root(guest, 'mount_interact')[91]['owner'], scene.eid(owner))
        self.disconnect(owner)
        await self.tick(guest)
        self.assertFalse(scene.root(guest, 'mount_interact'))

    async def test_grapple_cost_and_recharge(self):
        p = self.avatar()
        self.grant(p, (385005, 5))
        await self.rpc(p, 'rpc_hook_enhance')
        self.assertEqual(scene.root(p, 'hook')['_level'], 1)
        await self.rpc(p, 'rpc_hook_begin_throw')
        self.assertEqual(self.replies[-1][2:4], (1, 0))
        self.assertEqual(scene.root(p, 'hook')['point'], 2)
        await self.rpc(p, 'rpc_hook_begin_fly')
        self.assertTrue(p.b3_scene_runtime['hook_air'])
        hook = scene.root(p, 'hook')
        now = hook['start_ts']
        for _ in range(2):
            svc.charge_hook(hook, self.tw, False, now)
        with self.assertRaises(scene.Refused):
            svc.charge_hook(hook, self.tw, False, now)
        svc.charge_hook(hook, self.tw, True, now)
        svc.charge_hook(hook, self.tw, False, now + int(self.tw.get('hook_enhance', 1)['outbattle_cd']))

    async def test_move_only_to_verified_same_scene_anchor(self):
        p = self.avatar(number=7)
        p.travel = SimpleNamespace()
        await self.rpc(p, 'teleport_in_same_space', 4)
        self.assertFalse(self.movements)
        anchor = self.tw.get('teleport_info', 4)['teleport_position']
        p.actor.body.position = anchor
        with patch.object(svc.visits, 'occupied', return_value=False):
            await self.rpc(p, 'teleport_in_same_space', 3)
            self.assertFalse(self.movements)
            await self.rpc(p, 'teleport_in_same_space', 4)
            self.assertEqual(self.movements, [(anchor, 'teleport_in_same_space')])
        self.assertTrue(svc.protected(self.tw, 7, self.tw.get('safe_area', 19)['center']))
        self.assertTrue(svc.protected(self.tw, 7, anchor))
        x, _, z = self.tw.get('safe_area', 26)['center']
        self.assertTrue(svc.protected(self.tw, 10, (x, anchor[1], z)))

    async def test_held_object_refund_is_not_repeatable_or_transferable(self):
        p, other = self.avatar(), self.avatar()
        key = self.grant(p, (903001, 1))
        await self.rpc(p, 'rpc_interactcom_use_stuff', key, p.actor.body.position)
        self.assertFalse(svc.candidates(self.world, p, 5))
        p.actor.body.position = self.tw.get('spaces.s5.interactPointStuff', 1)['position']
        await self.rpc(p, 'rpc_interactcom_use_stuff', key, p.actor.body.position)
        actor, = svc.candidates(self.world, p, 5).values()
        wire = self.watch(p, actor)
        self.watch(other, actor)
        await self.rpc(other, 'direct_destroy_interactcom_entity', wire)
        self.assertIn(actor.guid, svc.candidates(self.world, p, 5))
        await self.rpc(p, 'rpc_interactcom_pick_up', wire)
        self.assertFalse(svc.candidates(self.world, p, 5))
        await self.rpc(p, 'rpc_interactcom_pick_up_to_stuff')
        await self.rpc(p, 'rpc_interactcom_pick_up_to_stuff')
        self.assertEqual(total(p.actor.properties.snapshot(View.STORE), 903001), 1)
        self.assertFalse(scene.root(p, 'interactcom')['pick_up_id'])
        await self.rpc(p, 'rpc_interactcom_creat_by_cue', scene.eid(p), actor.template)
        self.assertFalse(svc.candidates(self.world, p, 5))

    async def test_attach_action_is_mutual_and_node_is_whitelisted(self):
        p, peer = self.avatar(), self.avatar()
        await self.rpc(p, 'rpc_attach_action_start', scene.eid(peer), 4)
        self.assertFalse(scene.root(p, 'attach_action'))
        await self.rpc(peer, 'rpc_attach_action_start', scene.eid(p), 4)
        self.assertEqual(scene.root(p, 'attach_action')['node_name'], 'start_hold')
        await self.rpc(p, 'attach_action_set_node', 'hold_idle')
        await self.rpc(p, 'attach_action_set_node', 'noop')
        self.assertEqual(scene.root(p, 'attach_action')['node_name'], 'hold_idle')
        await self.rpc(p, 'action_state_end_action')
        self.assertEqual(scene.root(peer, 'attach_action')['action_id'], 0)

    async def test_navigation_returns_only_current_visible_players(self):
        p, peer = self.avatar(), self.avatar()
        await self.rpc(p, 'navigate_get_pos_speed', id=scene.eid(peer), callback_id=1)
        self.assertEqual(self.last(p, 'rpc_helper_from_server')['pos'], list(peer.actor.body.position))
        peer.view.epoch += 1
        peer.space_id = scene.eid(peer)
        await self.rpc(p, 'navigate_get_pos', id=scene.eid(peer), callback=2)
        self.assertEqual(self.last(p, 'rpc_helper_from_server'), {})

    async def test_swim_and_private_transport_switch(self):
        p = self.avatar()
        await self.rpc(p, 'rpc_set_space_data_zhuli_transport_switch', 0)
        self.assertFalse(scene.root(p, 'instance_data')['zhuli_transport_switch'])
        self.assertNotIn('instance_data', p.actor.properties.snapshot(View.OBSERVER))
        cfg = self.tw.get('swim_config', 1)
        self.assertEqual(svc.swim_speed(self.tw, p, {'InDeepWater': 1}, 0), -cfg['swim_idle_cost'])
        p.actor.set_speed(self.tw.get('move_speed', 1)['swim'], time.monotonic())
        self.assertEqual(svc.swim_speed(self.tw, p, {'InDeepWater': 1}, 0), -cfg['swim_cost'])
        self.assertEqual(svc.swim_speed(self.tw, p, {'InDeepWater': 0}, 0), 0)

    async def test_boat_driver_needs_pass_and_cannot_shift_beyond_accepted_position(self):
        p, peer = self.avatar(), self.avatar()
        boat = next(a for a in scene.candidates(self.world, 5).values() if a.template == 15504)
        wire = self.watch(p, boat)
        self.watch(peer, boat)
        await self.rpc(p, 'rpc_player_board_boat')
        self.assertEqual(self.last(p, 'interactcom_boat_do_event')['errcode'], 122045)
        self.fixture(p, interactcom={'boat_use_ts': {15504: int(time.time()) +
                                                    self.tw.get('boats', 15504)['pay_effect_time']}})
        await self.rpc(p, 'rpc_player_board_boat')
        self.assertEqual(self.last(p, 'interactcom_boat_do_event')['errcode'], 0)
        before = boat.body
        await self.rpc(peer, 'boat_pos_shift', wire, peer.actor.body.position, peer.actor.body.yaw)
        self.assertIs(boat.body, before)
        await self.rpc(p, 'boat_pos_shift', wire, self.tw.get('scene_info', 7)['entrance'], 0.0)
        self.assertIs(boat.body, before)
        await self.rpc(p, 'boat_pos_shift', wire, p.actor.body.position, p.actor.body.yaw)
        self.assertIsNot(boat.body, before)
        self.assertEqual(boat.body.position, p.actor.body.position)
        await self.rpc(p, 'rpc_interactcom_boat_accelerate')
        self.assertIn('boat_full_speed_end_time', scene.root(p, 'interactcom'))

    async def test_exception_rolls_back_feed_and_reward(self):
        p = self.avatar()
        key = self.grant(p, (355001, 1), (301200, 1))
        before = p.actor.properties.snapshot(View.STORE)
        self.fail = True
        with self.assertRaisesRegex(RuntimeError, 'injected'):
            await self.rpc(p, 'tame_horse_tame', key)
        self.assertEqual(before, p.actor.properties.snapshot(View.STORE))
        self.fail = False
        await self.rpc(p, 'tame_horse_tame', key)
        pending = p.actor.properties.snapshot(View.STORE)
        self.fail = True
        with patch.object(svc.time, 'time', return_value=pending['tame_horse'][key]['deadline_ts']):
            with self.assertRaisesRegex(RuntimeError, 'injected'):
                await self.tick(p)
            self.assertEqual(pending, p.actor.properties.snapshot(View.STORE))
            self.fail = False
            await self.tick(p)
            self.assertEqual(total(p.actor.properties.snapshot(View.STORE), 206001), 1)

    async def test_no_raw_stack_after_training_started(self):
        p = self.avatar()
        key = self.grant(p, (355001, 1), (301200, 1))
        await self.rpc(p, 'tame_horse_tame', key)
        deadline = scene.root(p, 'tame_horse')[key]['deadline_ts']
        async with p.lock:
            await svc._transaction(self.world, p, lambda state:
                                   b'moved' if item_routing.consume_material(state, self.tw, 355001, 1)
                                   else b'failed')
        with patch.object(svc.time, 'time', return_value=deadline):
            await self.tick(p)
            await self.tick(p)
        self.assertFalse(scene.root(p, 'tame_horse'))
        self.assertFalse(total(p.actor.properties.snapshot(View.STORE), 206001))

    async def test_epoch_end_drops_owned_entities(self):
        p = self.avatar(number=5)
        p.actor.body.position = self.tw.get('spaces.s5.interactPointStuff', 1)['position']
        key = self.grant(p, (369042, 1))
        await self.rpc(p, 'rpc_interactcom_use_stuff', key, p.actor.body.position)
        actor, = svc.candidates(self.world, p, 5).values()
        wire = self.watch(p, actor)
        before = actor.body.position
        await self.rpc(p, 'sync_other_entity_position',
                       {'entity_id': wire, 'pos': self.tw.get('scene_info', 7)['entrance'], 'yaw': 0.0})
        self.assertEqual(actor.body.position, before)
        p.view.epoch += 1
        self.assertFalse(svc.candidates(self.world, p, 5))
        await self.rpc(p, 'rpc_interactcom_pick_up', wire)
        self.assertNotIn('pick_up_id', scene.root(p, 'interactcom'))
