"""TW 63.1.1.79 scene regression, server-only draft. In-memory saves only."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from itertools import count
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p10_scene as routes
from hjyy.entities.avatar_members.registry import Registry
from hjyy.entities.base import Entity
from hjyy.protocol.area_props import assignments
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import (battle_effects, mounts, p10_scene as scene,
                           p10_scene_actions as actions, p10_scene_seats as seats)
from hjyy.services.combat import Combat
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.services.visibility import Actor
from hjyy.sync import p10_scene as schema, tw_permissions
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from scripts import build_rpc_catalog as rpc_tool

T0 = 1780000000


def _schema():
    children = {**CATALOG.children, **schema.ROOTS}
    for name, extra in (('interactcom', schema.INTERACTCOM_CHILDREN),
                        ('mount', schema.MOUNT_CHILDREN),
                        ('mounts_data', schema.MOUNTS_DATA_CHILDREN)):
        children[name] = replace(children[name], children={**children[name].children, **extra})
    return replace(CATALOG, children=children)


class SceneTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.schema = _schema()
        cls.names = load_rpc_names(rpc_tool.INSTALLED)
        cls.catalog = RpcCatalog.load(rpc_tool.EXPORT)
        cls.registry = Registry(cls.names, catalog=cls.catalog).current

    def setUp(self):
        self.checkpoints = self.enterContext(Checkpoints(':memory:'))
        self.checkpoints.db.execute('CREATE TABLE avatars(id BLOB PRIMARY KEY, remove_ts INTEGER)')
        self.guids = count(1)
        self.commands = count(1)
        self.fail = False
        self.logs = []
        self.replies = []
        self.movements = []
        self.npcs = {}
        app = NS(entity=self.entity, db=NS(delivered=self.delivered))
        self.world = app.world = NS(tw=self.tw, players={}, app=app, change_locked=self.change,
                                   flush_owner=self.flush, transform_locked=self.transform,
                                   dungeons=None, candidates=self.candidates)

    def entity(self, kind, raw):
        return Entity(kind, raw, next(self.guids))

    async def change(self, p, operation, mutate, *, extra_commit=None):
        self.assertTrue(p.lock.locked())
        await asyncio.sleep(0)

        def save(db, entity, stored):
            if extra_commit:
                extra_commit(db, entity, stored)
            if self.fail:
                raise RuntimeError('injected transaction failure')
        state = p.actor.properties
        return self.checkpoints.execute(state.entity_id, state, operation, mutate, on_commit=save)

    async def flush(self, p):
        self.assertTrue(p.lock.locked())
        for role in (View.OWNER, View.OBSERVER):
            assignments(p.actor.properties.snapshot(role))

    async def delivered(self, receipt):
        self.checkpoints.delivered(receipt)

    async def transform(self, p, pos, yaw, *, source):
        self.assertTrue(p.lock.locked())
        self.movements.append((pos, source))
        p.actor.body.position = pos

    def candidates(self, number, **kwargs):
        result = dict(scene.candidates(self.world, number))
        result.update({p.actor.guid: p.actor for p in self.world.players.values()
                       if p.actor.body.spaceno == number})
        return result | self.npcs

    def avatar(self, *, school=4, level=109, number=5, ride=0, gold=99999, ident=None):
        base = dict(school=school, level=level, body_type=self.tw.get('school_show', school)['bodytype'][0],
                    gold=gold, nickname='scene')
        state = dict(base=base, attr={'HP': 1000, 'HP_MAX': 1000}, skills=Combat.skills(self.tw, base),
                     jump={'InWater': 0, 'InDeepWater': 0}, buffs_data=battle_effects.fields({}),
                     emotion={'unlock_emotions': {}}, equip_views={'dress_views': {}})
        if ride:
            state['mount'] = dict(is_riding=True, is_flying=False, used_mount=str(ride),
                                  riding_mode=mounts._modes(self.tw.get('ride_data', ride))[0])
            state['mounts_data'] = dict(dress_mount=ride, has_mounts={ride: -1}, dress_mounts={1: ride})
        mounts.initialize(state, self.tw, number, int(time.time()))
        schema.restore(state)
        if ident is None:
            ident = next(self.commands).to_bytes(12, 'big')
            self.checkpoints.db.execute('INSERT INTO avatars VALUES (?,0)', (ident,))
        entity = self.entity('Avatar', ident)
        props = self.checkpoints.load(ident, entity.guid, self.schema, LIVE_VERSION, state,
                                      post_restore=schema.restore)
        body = NS(position=self.tw.get('scene_info', number)['entrance'], yaw=0.0, spaceno=number,
                  school=school)
        actor = Actor(entity, props, body)
        p = NS(actor=actor, combat=Combat(), pending=False, lock=asyncio.Lock(), travel=None,
               view=NS(epoch=1, members={}, private_monsters={}), space_id=None,
               air=NS(active=False), story_movie=None)

        async def reply(*args):
            self.replies.append((entity.wire_id, *args))
            entity.rpc(*args)

        def log(kind, **info):
            self.logs.append(info)

        p.session = NS(app=self.world.app, entity=entity, state='IN_GAME', reply=reply, log=log,
                       is_simulator=False)
        for peer in self.world.players.values():
            peer.view.members[actor.guid] = NS(actor=actor)
            p.view.members[peer.actor.guid] = NS(actor=peer.actor)
        self.world.players[actor.guid] = p
        return p

    def relog(self, p):
        wire = scene.eid(p)
        number = p.actor.body.spaceno
        self.disconnect(p)
        return self.avatar(ident=wire, number=number)

    def disconnect(self, p):
        del self.world.players[p.actor.guid]
        scene.leave(self.world, p)
        p.session.state = 'OFFLINE'

    def fixture(self, p, **fields):
        def apply(state):
            for key, patch_data in fields.items():
                state.setdefault(key, {}).update(patch_data)
            return b'fixture'
        state = p.actor.properties
        receipt = self.checkpoints.execute(state.entity_id, state, str(next(self.commands)), apply)
        self.checkpoints.delivered(receipt)

    async def rpc(self, p, name, *args):
        if name in routes.ROUTES:
            method = self.registry.by_name[name]
        elif name in routes.FEE_ROUTE:
            method = routes.FEE_ROUTE[name]
        else:
            return await scene.request(p.session, name, args)
        self.assertIn((len(args) - len(method.keywords), len(method.keywords)), method.signatures)
        if name in scene._FLAGS:
            args, _ = decode_args(encode_args(args))
        await method.handler(p.session, name, args)

    def watch(self, p, actor):
        p.view.members[actor.guid] = NS(actor=actor)
        p.actor.body.position = tuple(actor.body.position)
        return actor.entity.wire_id

    def target(self, p, no):
        actors = scene.candidates(self.world, p.actor.body.spaceno)
        return next(a for a in actors.values() if a.template == no)

    async def tick(self, p):
        async with p.lock:
            await scene.tick_locked(self.world, p, time.monotonic())

    def last(self, player, name):
        return next(args[-1] for wire, rpc_name, *args in reversed(self.replies)
                    if wire == scene.eid(player) and rpc_name == name)

    def test_declarations_registry_kw_and_permissions(self):
        self.assertEqual(len(self.registry.by_name), len(self.registry.by_index))
        for name, method in {**routes.ROUTES, **routes.FEE_ROUTE}.items():
            index = calculate_rpc_index(name)
            self.assertEqual(self.names[index], name)
            self.assertEqual(method.signatures, set(self.catalog.get(index).sampled_arities))
            if name in routes.ROUTES:
                self.assertEqual(self.registry.by_index[index], name)
        kw = routes.ROUTES['rpc_monster_swim_change']
        self.assertEqual(kw.match_keywords(0, {'position': [], 'st': 0, 'eid': b''}),
                         ('eid', 'st', 'position'))
        for name in ('weather_do_event', 'fall_do_event', 'interactcom_boat_do_event',
                     'rpc_interactcom_stand_up_back', 'rpc_interactcom_sit_down_back',
                     'rpc_couple_ride_invite_back', 'rpc_couple_ride_reply_back',
                     'rpc_couple_ride_invite_reply', 'rpc_couple_ride_got_invitation',
                     'rpc_couple_ride_kick_back', 'rpc_couple_ride_kicked_notify',
                     'rpc_couple_ride_change_pos_back'):
            index = calculate_rpc_index(name)
            self.assertIn('S2C', self.catalog.get(index).directions)
            self.assertEqual(self.names[index], name)
        with patch.dict(tw_permissions._GROUPS, schema.PERMISSIONS_GROUPS):
            tw_permissions._members.cache_clear()
            try:
                for root in ('fall', 'weather', 'interactcom', 'mount', 'mounts_data'):
                    fields = tw_permissions._members(root)
                    for key, rule in self.schema.children[root].children.items():
                        tw_permissions._check(fields[key], rule, root, key)
            finally:
                tw_permissions._members.cache_clear()

    def test_legacy_defaults_remain_private_and_idempotent(self):
        data = dict(mount={'is_riding': False}, interactcom={'boat_use_ts': {15504: 987}})
        schema.restore(data)
        once = deepcopy(data)
        schema.restore(data)
        self.assertEqual(data, once)
        self.assertEqual(data['interactcom']['boat_use_ts'], {15504: 987})
        self.assertNotIn('weather', self.schema.project(data, View.STORE))
        self.assertNotIn('forbid_disabled', self.schema.project(data, View.OBSERVER)['fall'])
        self.assertNotIn('helper_num', self.schema.project(data, View.STORE)['fall'])

    async def test_entrance_is_the_only_destination(self):
        p = self.avatar()
        start = p.actor.body.position
        p.actor.body.position = (0, 0, 0)
        p.combat.in_battle = True
        await self.rpc(p, 'navigate_out_of_stuck')
        self.assertFalse(self.movements)
        p.combat.in_battle = False
        await self.rpc(p, 'navigate_out_of_stuck')
        await self.rpc(p, 'navigate_out_of_stuck')
        self.assertEqual(self.movements, [(start, 'out_of_stuck')])
        q = self.avatar(number=2042)
        await self.rpc(q, 'navigate_out_of_stuck')
        self.assertEqual(len(self.movements), 1)

    async def test_swim_authority_no_client_position(self):
        p = self.avatar()
        mob = Actor(self.entity('Monster', b'monster'), None, NS(position=p.actor.body.position,
                    yaw=.2, retired=False, resolving=False, died=None))
        self.npcs[mob.guid] = mob
        wire = mob.entity.wire_id
        pos = mob.body.position
        request = 'rpc_monster_swim_change'
        await self.rpc(p, request, wire, 2, pos)
        self.assertFalse(mob.stream.events)
        self.watch(p, mob)
        for bad in ([0, 0, 0], [float('nan'), 2, 3]):
            await self.rpc(p, request, wire, 2, bad)
        await self.rpc(p, request, wire, True, pos)
        self.assertFalse(mob.stream.events)
        for code in (0, 2, 2, 3, 1):
            await self.rpc(p, request, wire, code, (pos[0] + .1, *pos[1:]))
        self.assertEqual(len(mob.stream.events), 4)
        self.assertEqual(mob.stream.events[0].data['pos'], list(pos))
        self.assertFalse(any(scene.realm(self.world).swimming[mob.guid][1:3]))
        mob.body.died = 1
        await self.rpc(p, request, wire, 0, pos)
        self.assertEqual(len(mob.stream.events), 4)

    async def test_mounted_navigation_uses_table_rate_and_does_not_stack(self):
        p = self.avatar(ride=87)
        native = scene.root(p, 'attr')['SPD_RIDE_FAST']
        name = 'rpc_check_change_move_speed'
        await self.rpc(p, name, 2)
        self.assertEqual(p.actor.properties.revision, 0)
        await self.rpc(p, name, True)
        await self.rpc(p, name, True)
        self.assertEqual(p.actor.properties.revision, 1)
        self.assertAlmostEqual(scene.root(p, 'attr')['SPD_RIDE_FAST'], native * 1.04)
        await self.rpc(p, name, False)
        self.assertEqual(scene.root(p, 'attr')['SPD_RIDE_FAST'], native)

    async def test_weather_map_cache_and_cutscene_restrictions(self):
        p = self.avatar(number=21)
        with patch('time.time', return_value=T0):
            await self.rpc(p, 'weather_get_server_open')
            self.assertEqual(self.last(p, 'weather_do_event')['data']['server_open'], T0)
            await self.rpc(p, 'weather_get_all_spaces_data', 0)
            packet = self.last(p, 'weather_do_event')
            self.assertEqual(packet['event'], 1)
            weather = packet['data']['weather']
            self.assertIn(weather[21], (0, 82, 85))
            self.assertEqual(scene.root(p, 'weather')['current_weather'], weather[21])
            await self.rpc(p, 'change_space_weather', 82)
            self.assertEqual(self.logs[-1]['reason'], 'unverified_cutscene_weather')
        with patch('time.time', return_value=T0 + actions._WEATHER_SECONDS):
            await self.rpc(p, 'weather_get_all_spaces_data')
            self.assertNotEqual(self.last(p, 'weather_do_event')['data']['weather'][21], weather[21])
        q = self.avatar(number=2042)
        q.story_movie = object()
        await self.rpc(q, 'change_space_weather', 2)
        self.assertEqual(scene.root(q, 'weather')['current_weather'], 2)
        await self.rpc(q, 'change_space_weather', 9999)
        self.assertEqual(scene.root(q, 'weather')['current_weather'], 2)

    async def test_all_three_shoot_skills_validate_animations_and_interrupt_order(self):
        for skill, spec in self.tw.rows['shoot'].items():
            with self.subTest(skill=skill):
                p = self.avatar(school=self.tw.get('avatar_skill_base', skill)['school'])
                await self.rpc(p, 'combat_enter_shoot', skill)
                packet = {b'graph': spec['graph'].encode(), b'anim': spec['anim'].encode(),
                          b'_pos_': list(p.actor.body.position), b'variables': {b'G_YAW': 1.0}}
                await self.rpc(p, 'sync_anim', {**packet, b'graph': b'unknown'})
                await self.rpc(p, 'sync_anim', {**packet, b'_pos_': [0, 0, 0]})
                await self.rpc(p, 'sync_anim', {**packet, b'variables': {b'G_YAW': float('nan')}})
                self.assertFalse(p.actor.stream.events)
                await self.rpc(p, 'sync_anim', packet)
                await self.rpc(p, 'sync_anim', packet)
                event, = p.actor.stream.events
                self.assertEqual(event.number, sync_event('Anim'))
                self.assertFalse(event.owner)
                self.assertEqual(event.data['variables'], {'G_YAW': 0.0})
                await self.rpc(p, 'combat_leave_shoot')
                await self.rpc(p, 'rpc_shoot_interrupt', skill, spec['interrupt_skills'][0])
                self.assertIsNone(scene.local(self.world, p).last_shot)
                self.assertEqual(p.actor.stream.events[-1].number, sync_event('AnimEnd'))
                self.assertEqual(len(p.actor.stream.events), 2)
                await self.rpc(p, 'combat_leave_shoot')
                self.assertEqual(len(p.actor.stream.events), 2)

    async def test_shoot_bullet_does_not_leave_but_next_skill_does(self):
        p = self.avatar(school=4)
        row = self.tw.get('shoot', 4201)
        await self.rpc(p, 'combat_enter_shoot', 4201)
        data = scene.local(self.world, p)
        await self.rpc(p, 'rpc_shoot_interrupt', 4201, row['bullet_skill'])
        self.assertTrue(data.shoot)
        await self.rpc(p, 'combat_leave_shoot')
        await self.rpc(p, 'rpc_shoot_interrupt', 4201, row['next_skill'])
        self.assertIsNone(data.last_shot)
        self.assertFalse(p.combat.cast)
        await self.rpc(p, 'combat_enter_shoot', 4201)
        self.fixture(p, base=dict(school=2))
        await self.tick(p)
        self.assertIsNone(data.shoot)

    async def test_shoot_gate_wrong_school_skill_and_timeout(self):
        p = self.avatar(school=4, level=4)
        await self.rpc(p, 'combat_enter_shoot', 4201)
        self.assertIsNone(scene.local(self.world, p).shoot)
        self.fixture(p, base=dict(level=5))
        for no in (2201, 4202, True, -1, {}, 4101):
            await self.rpc(p, 'combat_enter_shoot', no)
            self.assertIsNone(scene.local(self.world, p).shoot)
        await self.rpc(p, 'combat_enter_shoot', 4201)
        state = scene.local(self.world, p)
        await self.rpc(p, 'rpc_shoot_interrupt', 4201, 2101)
        self.assertTrue(state.shoot)
        await self.rpc(p, 'rpc_shoot_interrupt', 4201, 0)
        self.assertFalse(state.shoot)
        await self.rpc(p, 'combat_enter_shoot', 4201)
        async with p.lock:
            await scene.tick_locked(self.world, p, state.shoot[1] + 1)
        self.assertFalse(state.shoot)

    async def test_emotion_aim_begin_end_and_wardrobe_gates(self):
        p, other = self.avatar(), self.avatar()
        target = scene.eid(other)
        await self.rpc(p, 'rpc_emotion_to', 10, target, {b'to_npc_no': 11})
        self.assertIsNone(scene.local(self.world, p).aimed)
        await self.rpc(p, 'rpc_emotion_to', 10, target, {})
        await self.rpc(p, 'emotion_begin', 10)
        await self.rpc(p, 'emotion_begin', 10)
        self.assertEqual(scene.local(self.world, p).emotion[1], other.actor.guid)
        await self.rpc(p, 'emotion_end', 12)
        self.assertEqual(len(p.actor.stream.events), 1)
        await self.rpc(p, 'emotion_end', 0)
        self.assertEqual(p.actor.stream.events[-1].number, sync_event('ExactEmotionEnd'))
        for number in (35, 49, 1, -1):
            await self.rpc(p, 'emotion_begin', number)
            self.assertIsNone(scene.local(self.world, p).emotion)
        self.fixture(p, emotion=dict(unlock_emotions={35: 1}))
        await self.rpc(p, 'emotion_begin', 35)
        self.assertEqual(scene.local(self.world, p).emotion[0], 35)
        self.fixture(p, equip_views=dict(dress_views={3063: {'index': 1}}))
        await self.rpc(p, 'emotion_begin', 49)
        self.assertEqual(scene.local(self.world, p).emotion[0], 49)
        self.fixture(p, equip_views=dict(dress_views={}))
        await self.tick(p)
        self.assertIsNone(scene.local(self.world, p).emotion)

    async def test_emotion_target_validates_current_npc(self):
        p = self.avatar()
        vendor = self.target(p, 324004)
        wire = self.watch(p, vendor)
        await self.rpc(p, 'rpc_emotion_to', 10, wire, {b'to_npc_no': 324003})
        self.assertIsNone(scene.local(self.world, p).aimed)
        await self.rpc(p, 'rpc_emotion_to', 10, wire, {b'to_npc_no': vendor.template})
        await self.rpc(p, 'emotion_begin', 10)
        self.assertEqual(scene.local(self.world, p).emotion[1], vendor.guid)
        del p.view.members[vendor.guid]
        await self.tick(p)
        self.assertIsNone(scene.local(self.world, p).emotion)

    async def injure(self, p):
        await self.rpc(p, 'fall_set_forbid_disabled', False)
        x, y, z = p.actor.body.position
        now = time.monotonic()
        p.actor.body.position = (x, y + 105, z)
        scene.observe(self.world, p, now)
        p.actor.body.position = (x, y, z)
        scene.observe(self.world, p, now + .3)
        await self.rpc(p, 'fall_report_distance', 105, False)
        self.assertTrue(scene.root(p, 'fall')['is_disabled'])
        self.assertIn(self.tw.get('fall_config', 2)['disable_buff'], p.combat.effects)

    def event(self, p):
        return self.last(p, 'fall_do_event')

    async def test_fall_rejects_unsampled_height_or_water_and_level_49(self):
        p = self.avatar(level=49)
        await self.rpc(p, 'fall_set_forbid_disabled', False)
        self.assertEqual(self.event(p)['errcode'], 122026)
        self.assertTrue(scene.root(p, 'fall')['forbid_disabled'])
        for args in ((1000, False, False, 2), (102, False), (False, True), (44, True)):
            await self.rpc(p, 'fall_report_distance', *args)
            self.assertEqual(self.event(p)['errcode'], 122013)
        self.assertEqual(p.actor.properties.revision, 0)
        self.fixture(p, base=dict(level=50))
        await self.rpc(p, 'fall_set_forbid_disabled', False)
        self.assertFalse(scene.root(p, 'fall')['forbid_disabled'])

    async def test_fall_report_consumed_once_water_safe_and_failure_retries(self):
        p = self.avatar()
        state = scene.local(self.world, p)
        state.dropped, state.drop_until = 40, time.monotonic() + 1
        await self.rpc(p, 'fall_report_distance', 1000, False, False, 2)
        self.assertEqual(self.event(p)['event'], 5)
        self.assertEqual(self.event(p)['errcode'], 1)
        hp = scene.root(p, 'attr')['HP']
        self.assertLess(hp, 1000)
        await self.rpc(p, 'fall_report_distance', 40, False)
        self.assertEqual(scene.root(p, 'attr')['HP'], hp)
        self.fixture(p, jump={'InWater': 1})
        state.dropped, state.drop_until = 110, time.monotonic() + 1
        await self.rpc(p, 'fall_report_distance', 110, True)
        self.assertEqual(scene.root(p, 'attr')['HP'], hp)
        self.assertFalse(scene.root(p, 'fall')['is_disabled'])
        self.fixture(p, jump={'InWater': 0})
        await self.rpc(p, 'fall_set_forbid_disabled', False)
        state.dropped, state.drop_until = 110, time.monotonic() + 1
        self.fail = True
        with self.assertRaisesRegex(RuntimeError, 'injected'):
            await self.rpc(p, 'fall_report_distance', 110, False)
        self.assertEqual(scene.root(p, 'attr')['HP'], hp)
        self.assertFalse(p.combat.effects)
        self.fail = False
        await self.rpc(p, 'fall_report_distance', 110, False)
        self.assertTrue(scene.root(p, 'fall')['is_disabled'])

    async def test_fall_start_accept_offer_help_interrupt_and_expire(self):
        patient, helper = self.avatar(), self.avatar()
        with patch('time.time', return_value=T0):
            await self.injure(patient)
            await self.rpc(helper, 'fall_request_other_sit', scene.eid(patient))
            self.assertEqual(self.event(patient)['data']['pid'], scene.eid(helper))
            await self.rpc(patient, 'fall_confirm_sit_request', scene.eid(helper))
            await self.rpc(patient, 'fall_begin_recover', [0, 1, 2])
            self.assertEqual(self.event(helper)['event'], 10)
            self.assertEqual(self.event(helper)['data']['avail_positions'], [0, 1, 2])
            x, y, z = patient.actor.body.position
            helper.actor.body.position = (x, y, z + 1.5)
            await self.rpc(helper, 'fall_offer_help', scene.eid(patient), 0)
            fall = scene.root(patient, 'fall')
            self.assertEqual(fall['recover_mates'], {0: scene.eid(helper), 1: b'', 2: b''})
            self.assertEqual(fall['helper_num'], 1)
            self.assertEqual(fall['help_speedup'], self.tw.get('fall_config', 2)['speedup'])
            self.assertEqual(scene.root(helper, 'fall')['help_target'], scene.eid(patient))
        with patch('time.time', return_value=T0 + 10):
            await self.rpc(helper, 'fall_interrupt_help')
            self.assertFalse(scene.root(helper, 'fall')['help_target'])
            self.assertFalse(scene.root(patient, 'fall')['helper_num'])
            await self.rpc(patient, 'fall_interrupt_recover')
            progress = scene.root(patient, 'fall')['remain_progress']
            self.assertGreater(progress, 0)
            self.assertLess(progress, self.tw.get('fall_config', 2)['clear_time'] - 10)
        with patch('time.time', return_value=T0 + 500):
            await self.tick(patient)
            self.assertEqual(scene.root(patient, 'fall')['remain_progress'], progress)
            await self.rpc(patient, 'fall_begin_recover', [0, 1, 2])
        with patch('time.time', return_value=T0 + 640):
            await self.tick(patient)
            self.assertFalse(scene.root(patient, 'fall')['is_disabled'])
            self.assertFalse(scene.root(patient, 'fall')['recover_mates'])
            self.assertNotIn(9303, patient.combat.effects)
            self.assertFalse(scene.root(self.relog(patient), 'fall')['is_disabled'])

    async def test_fall_reject_bad_positions_refusal_disconnect_and_relog(self):
        patient, helper = self.avatar(), self.avatar()
        await self.injure(patient)
        await self.rpc(helper, 'fall_request_other_sit', scene.eid(patient))
        await self.rpc(patient, 'fall_confirm_sit_request', False)
        self.assertEqual(self.event(helper)['data']['choice'], 0)
        patient = self.relog(patient)
        await self.tick(patient)
        self.assertIn(9303, patient.combat.effects)
        for slots in ([0, 1], [0, 1, 1], [False, 1, 2], [0, 1, 18], {}):
            await self.rpc(patient, 'fall_begin_recover', slots)
            self.assertEqual(self.event(patient)['errcode'], 122017)
        await self.rpc(patient, 'fall_begin_recover', [0, 1, 2])
        x, y, z = patient.actor.body.position
        helper.actor.body.position = (x + 5, y, z)
        await self.rpc(helper, 'fall_offer_help', scene.eid(patient), 0)
        self.assertEqual(self.event(helper)['errcode'], 122017)
        helper.actor.body.position = (x, y, z + 1.5)
        await self.rpc(helper, 'fall_offer_help', scene.eid(patient), 0)
        self.assertEqual(scene.root(patient, 'fall')['helper_num'], 1)
        self.disconnect(helper)
        await self.tick(patient)
        self.assertEqual(scene.root(patient, 'fall')['helper_num'], 0)
        self.assertEqual(scene.root(patient, 'fall')['recover_mates'][0], b'')

    async def test_fall_donation_atomic_daily_cost_reconnect(self):
        p, hurt = self.avatar(gold=2), self.avatar(gold=5)
        await self.injure(hurt)
        wire = scene.eid(hurt)
        self.fail = True
        with self.assertRaisesRegex(RuntimeError, 'injected'):
            await self.rpc(p, 'fall_offer_money', wire)
        self.assertEqual(scene.root(p, 'base')['gold'], 2)
        self.assertEqual(scene.root(hurt, 'base')['gold'], 5)
        self.fail = False
        with patch('time.time', return_value=T0):
            await asyncio.gather(self.rpc(p, 'fall_offer_money', wire), self.rpc(p, 'fall_offer_money', wire))
            self.assertEqual(self.event(p)['errcode'], 122008)
            p = self.relog(p)
            await self.rpc(p, 'fall_offer_money', wire)
            self.assertEqual(self.event(p)['errcode'], 122008)
            self.assertEqual(scene.root(p, 'base')['gold'], 1)
            self.assertEqual(scene.root(hurt, 'base')['gold'], 6)
        with patch('time.time', return_value=T0 + 86400):
            await self.rpc(p, 'fall_offer_money', wire)
            self.assertEqual(self.event(p)['errcode'], 1)
            self.assertEqual(scene.root(p, 'base')['gold'], 0)
            self.assertEqual(scene.root(hurt, 'base')['gold'], 7)
        with patch('time.time', return_value=T0 + 172800):
            await self.rpc(p, 'fall_offer_money', wire)
            self.assertEqual(self.event(p)['errcode'], 122021)
            self.assertFalse(self.checkpoints.pending(wire))

    async def join_ride(self, owner, passenger):
        await self.rpc(owner, 'rpc_couple_ride_invite_other', scene.eid(passenger))
        self.assertEqual(self.last(passenger, 'rpc_couple_ride_got_invitation'), scene.eid(owner))
        await self.rpc(passenger, 'rpc_couple_ride_reply_invitation', scene.eid(owner), 1)
        self.assertEqual(self.last(passenger, 'rpc_couple_ride_reply_back')['e_c'], 0)

    async def test_ride_consent_expiry_wrong_target_and_no_authority(self):
        p, q, other = self.avatar(ride=24), self.avatar(), self.avatar()
        await self.rpc(q, 'rpc_couple_ride_reply_invitation', scene.eid(p), 1)
        self.assertNotEqual(self.last(q, 'rpc_couple_ride_reply_back')['e_c'], 0)
        await self.rpc(p, 'rpc_couple_ride_invite_other', scene.eid(q))
        await self.rpc(q, 'rpc_couple_ride_reply_invitation', scene.eid(other), 1)
        self.assertFalse(scene.anchored(q))
        q.view.epoch += 1
        await self.rpc(q, 'rpc_couple_ride_reply_invitation', scene.eid(p), 1)
        self.assertFalse(scene.anchored(q))
        await self.rpc(p, 'rpc_couple_ride_invite_other', scene.eid(q))
        await self.rpc(q, 'rpc_couple_ride_reply_invitation', scene.eid(p), 0)
        self.assertFalse(scene.anchored(q))
        self.assertEqual(self.last(p, 'rpc_couple_ride_invite_reply')['reply'], 0)
        q.actor.body.spaceno = 21
        await self.rpc(p, 'rpc_couple_ride_invite_other', scene.eid(q))
        self.assertNotEqual(self.last(p, 'rpc_couple_ride_invite_back')['e_c'], 0)

    async def test_mounted_guest_dismounts_before_accepting(self):
        owner, rider = self.avatar(ride=24), self.avatar(ride=87)
        await self.rpc(owner, 'rpc_couple_ride_invite_other', scene.eid(rider))
        self.assertEqual(self.last(rider, 'rpc_couple_ride_got_invitation'), scene.eid(owner))
        await self.rpc(rider, 'rpc_couple_ride_reply_invitation', scene.eid(owner), 1)
        self.assertFalse(scene.anchored(rider))
        self.fixture(rider, mount=dict(is_riding=False, used_mount=''))
        await self.rpc(rider, 'rpc_couple_ride_reply_invitation', scene.eid(owner), 1)
        self.assertTrue(scene.anchored(rider))
        self.fixture(rider, mount=dict(is_riding=True, used_mount='87'))
        await self.tick(rider)
        await self.tick(owner)
        self.assertFalse(scene.anchored(rider))
        self.assertFalse(scene.engaged(owner))

    async def test_ride_two_first_time_participants_rollback_and_cleanup(self):
        owner, rider = self.avatar(ride=24), self.avatar()
        await self.rpc(owner, 'rpc_couple_ride_invite_other', scene.eid(rider))
        self.fail = True
        with self.assertRaisesRegex(RuntimeError, 'injected'):
            await self.rpc(rider, 'rpc_couple_ride_reply_invitation', scene.eid(owner), 1)
        for p in (owner, rider):
            self.assertEqual(p.actor.properties.revision, 0)
            self.assertFalse(scene.engaged(p))
        self.assertEqual(self.checkpoints.db.execute('SELECT count(*) FROM sync_state').fetchone(), (0,))
        self.fail = False
        await self.rpc(rider, 'rpc_couple_ride_reply_invitation', scene.eid(owner), 1)
        self.assertTrue(scene.anchored(rider))
        self.assertEqual(scene.root(owner, 'mount')['couple_riding_followers'], {scene.eid(rider): 0})
        self.assertNotIn('couple_riding_master', rider.actor.properties.snapshot(View.STORE)['mount'])
        self.assertEqual(scene.root(rider, 'mount')['couple_riding_mount'], self.tw.get('ride_data', 24)['model'])
        x, y, z = owner.actor.body.position
        owner.actor.body.position = (x + 1, y, z)
        await self.tick(rider)
        self.assertEqual(rider.actor.body.position, owner.actor.body.position)
        owner = self.relog(owner)
        await self.tick(rider)
        self.assertFalse(scene.anchored(rider))
        self.assertFalse(scene.engaged(owner))

    async def test_ride_slots_kick_and_cancel(self):
        owner, first, second, third = self.avatar(ride=24), self.avatar(), self.avatar(), self.avatar()
        await self.join_ride(owner, first)
        await self.join_ride(owner, second)
        await self.rpc(owner, 'rpc_couple_ride_invite_other', scene.eid(third))
        self.assertEqual(self.last(owner, 'rpc_couple_ride_invite_back')['e_c'], 111010)
        await self.rpc(owner, 'rpc_couple_ride_change_pos', scene.eid(first), 1)
        self.assertEqual(self.last(owner, 'rpc_couple_ride_change_pos_back')['e_c'], 111010)
        await self.rpc(owner, 'rpc_couple_ride_kick_follower', scene.eid(second))
        self.assertFalse(scene.anchored(second))
        self.assertEqual(self.last(second, 'rpc_couple_ride_kicked_notify')['mount_no'], 24)
        await self.rpc(owner, 'rpc_couple_ride_change_pos', scene.eid(first), 1)
        self.assertEqual(scene.root(first, 'mount')['couple_riding_seat_pos'], 1)
        self.assertEqual(scene.root(owner, 'mount')['couple_riding_followers'], {scene.eid(first): 1})
        await self.rpc(owner, 'rpc_cancel_couple_ride')
        self.assertFalse(scene.anchored(first))
        self.assertFalse(scene.engaged(owner))

    async def test_ride_saddle_expiry_and_voluntary_leave(self):
        owner, rider = self.avatar(ride=1), self.avatar()
        await self.rpc(owner, 'rpc_couple_ride_invite_other', scene.eid(rider))
        self.assertEqual(self.last(owner, 'rpc_couple_ride_invite_back')['e_c'], 111011)
        from hjyy.services.task_items import NormalItems, NORMAL_BAG, item_entries
        items = NormalItems.load(self.tw)
        owner.b3_scene_runtime = {}
        for source in (209012, 209002):
            before = owner.actor.properties.snapshot(View.STORE)
            items.initialize(before)
            items.grant(before, source, 1)
            self.fixture(owner, **{NORMAL_BAG: before[NORMAL_BAG]})
            key = next(k for k, v in item_entries(before[NORMAL_BAG]) if v['No'] == source)
            async with owner.lock:
                await mounts.unlock_mount_locked(self.world, owner, key)
            await self.registry.by_name['rpc_mount_equip_saddle'].handler(
                owner.session, 'rpc_mount_equip_saddle', [1, 1])
            end = scene.root(owner, 'mounts_data')['has_saddles'][1]
            if end != -1:
                async with owner.lock:
                    await mounts.expire_locked(self.world, owner, end)
                self.assertFalse(scene.root(owner, 'mounts_data')['dressed_mount_saddles'])
                await self.rpc(owner, 'rpc_couple_ride_invite_other', scene.eid(rider))
                self.assertEqual(self.last(owner, 'rpc_couple_ride_invite_back')['e_c'], 111011)
        await self.join_ride(owner, rider)
        await self.rpc(rider, 'rpc_couple_ride_leave_riding')
        self.assertFalse(scene.anchored(rider))
        self.assertFalse(scene.engaged(owner))


    async def test_virtual_chair_serial_is_not_a_component_or_remote_slot(self):
        a, b = self.avatar(), self.avatar()
        serial = 200001
        point = self.tw.get('spaces.s5.interactPointStuff', serial)
        pos = list(point['position'])
        self.assertTrue(point['no_need_create'])
        self.assertNotIn(serial, [actor.placement for actor in scene.candidates(self.world, 5).values()])
        name = 'rpc_interactcom_sit_down_by_no'
        await self.rpc(a, name, serial, pos)
        self.assertNotEqual(self.last(a, 'rpc_interactcom_sit_down_back'), 0)
        a.actor.body.position = b.actor.body.position = tuple(pos)
        await self.rpc(a, name, point['No'], pos)
        self.assertFalse(scene.anchored(a))
        await asyncio.gather(self.rpc(a, name, serial, pos), self.rpc(b, name, serial, pos))
        self.assertEqual({self.last(p, 'rpc_interactcom_sit_down_back') for p in (a, b)}, {0, 209933})
        winner, loser = (a, b) if scene.anchored(a) else (b, a)
        chair_info = scene.root(winner, 'interactcom')['chair_info']
        self.assertEqual(list(chair_info), [serial])
        self.assertTrue(chair_info[serial].endswith(',0)'))
        await self.tick(winner)
        self.assertTrue(scene.anchored(winner))
        await self.rpc(winner, 'rpc_interactcom_stand_up')
        self.assertFalse(scene.anchored(winner))
        self.assertEqual(self.last(winner, 'rpc_interactcom_stand_up_back'), 0)
        await self.rpc(loser, name, serial, pos)
        self.assertTrue(scene.anchored(loser))
        self.assertFalse(scene.anchored(self.relog(loser)))

    async def test_double_chair_both_wire_shapes_and_server_cleanup(self):
        a, b = self.avatar(number=47), self.avatar(number=47)
        actor = self.target(a, 22253)
        wire = self.watch(a, actor)
        self.watch(b, actor)
        method = 'rpc_interactcom_sit_down'
        pos = list(actor.body.position)
        await self.rpc(a, method, wire, pos + [-1], 1)
        await self.rpc(a, method, wire, pos + [0], 0, True, b'', b'', False)
        await self.rpc(a, method, wire, pos + [0], 0, False, b'', b'untrusted', False)
        self.assertFalse(scene.anchored(a))
        await self.rpc(a, method, wire, pos + [0], 0, False, b'', b'', False)
        await self.rpc(b, method, wire, pos + [1], 1)
        self.assertTrue(scene.anchored(a))
        self.assertTrue(scene.anchored(b))
        self.assertTrue(scene.root(b, 'interactcom')['chair_info'][wire].endswith(',1)'))
        a.combat.in_battle = True
        await self.tick(a)
        self.assertFalse(scene.anchored(a))
        self.assertTrue(scene.anchored(b))

    def boat_event(self, p):
        return self.last(p, 'interactcom_boat_do_event')

    async def pay(self, p, vendor_no=324004):
        vendor = self.target(p, vendor_no)
        wire = self.watch(p, vendor)
        await self.rpc(p, '_interactcom_boat_get_entrance_fee', vendor.template)
        quote = self.boat_event(p)
        self.assertEqual((quote['event'], quote['errcode']), (14, 0))
        number = quote['data']['fee_boat']
        price = self.tw.get('boats', number)['pay_price']
        before = scene.root(p, 'base')['gold']
        await self.rpc(p, 'chat_send_ai_event', wire, 13, scene.eid(p))
        self.assertEqual(self.boat_event(p)['data']['cur_pay_price'], price)
        self.assertEqual(scene.root(p, 'base')['gold'], before - price)
        return number

    async def test_boat_charge_only_after_matching_npc_dialogue_and_atomic_replay(self):
        p = self.avatar()
        vendor = self.target(p, 324004)
        wire = self.watch(p, vendor)
        name = '_interactcom_boat_get_entrance_fee'
        buy = 'chat_send_ai_event'
        await self.rpc(p, buy, wire, 13, scene.eid(p))
        await self.rpc(p, name, vendor.template)
        self.assertEqual(self.boat_event(p)['data']['fee_boat'], 15504)
        await self.rpc(p, buy, wire, 12, scene.eid(p))
        await self.rpc(p, buy, wire, 13, b'spoof')
        await self.rpc(p, buy, b'spoof', 13, scene.eid(p))
        self.assertEqual(scene.root(p, 'base')['gold'], 99999)
        self.fail = True
        with self.assertRaisesRegex(RuntimeError, 'injected'):
            await self.rpc(p, buy, wire, 13, scene.eid(p))
        self.assertEqual(scene.root(p, 'base')['gold'], 99999)
        self.assertNotIn('boat_use_ts', scene.root(p, 'interactcom'))
        self.fail = False
        await asyncio.gather(*(self.rpc(p, buy, wire, 13, scene.eid(p)) for _ in range(2)))
        expected = 99999 - self.tw.get('boats', 15504)['pay_price']
        self.assertEqual(scene.root(p, 'base')['gold'], expected)
        p = self.relog(p)
        self.watch(p, vendor)
        await self.rpc(p, name, vendor.template)
        await self.rpc(p, buy, wire, 13, scene.eid(p))
        self.assertEqual(scene.root(p, 'base')['gold'], expected)
        self.assertGreater(scene.root(p, 'interactcom')['boat_use_ts'][15504], int(time.time()))
        self.assertFalse(self.checkpoints.pending(scene.eid(p)))

    async def test_boat_pay_distance_balance_expiration_and_invalid_mode(self):
        p = self.avatar(gold=2)
        vendor = self.target(p, 324004)
        boat = self.target(p, 15504)
        wire = self.watch(p, boat)
        await self.rpc(p, 'rpc_interactcom_boat_try_attach', wire, 0)
        self.assertEqual(self.boat_event(p)['errcode'], 122045)
        npc = self.watch(p, vendor)
        fee = '_interactcom_boat_get_entrance_fee'
        await self.rpc(p, fee, vendor.template)
        await self.rpc(p, 'chat_send_ai_event', npc, 13, scene.eid(p))
        self.assertEqual(self.boat_event(p)['errcode'], 122044)
        self.assertEqual(scene.root(p, 'base')['gold'], 2)
        p.actor.body.position = (0, 0, 0)
        await self.rpc(p, fee, vendor.template)
        self.assertEqual(self.boat_event(p)['errcode'], 122030)
        self.fixture(p, interactcom={'boat_use_ts': {15504: int(time.time()) - 1}})
        self.watch(p, boat)
        await self.rpc(p, 'rpc_interactcom_boat_try_attach', wire, 0)
        self.assertEqual(self.boat_event(p)['errcode'], 122045)
        self.assertFalse(scene.anchored(p))

    async def sail(self, owner, guest):
        no = await self.pay(owner)
        boat = self.target(owner, no)
        wire = self.watch(owner, boat)
        self.watch(guest, boat)
        await self.rpc(owner, 'rpc_interactcom_boat_seats_info', wire)
        report = self.boat_event(owner)['data']
        self.assertEqual(report, dict(boat_id=wire, seats_info=[b''] * 4))
        await self.rpc(owner, 'rpc_interactcom_boat_try_attach', wire, 0)
        self.assertEqual(scene.root(owner, 'interactcom')['boat_info'], [no, wire])
        self.assertFalse(scene.anchored(owner))
        return wire

    async def test_boat_passenger_approval_seat_transfer_and_release(self):
        owner, guest = self.avatar(), self.avatar()
        wire = await self.sail(owner, guest)
        join = 'rpc_interactcom_boat_try_attach'
        await self.rpc(guest, join, wire, 0)
        self.assertEqual(self.boat_event(guest)['errcode'], 122041)
        await self.rpc(guest, join, wire, 3)
        self.assertEqual(self.boat_event(owner)['event'], 12)
        consent = 'rpc_interactcom_boat_confirm_attach'
        await self.rpc(owner, consent, wire, scene.eid(guest), 2, True)
        await self.rpc(owner, consent, wire, None, 3, True)
        await self.rpc(owner, consent, wire, scene.eid(guest), 3, 2)
        self.assertFalse(scene.anchored(guest))
        await self.rpc(owner, consent, wire, scene.eid(guest), 3, True)
        self.assertTrue(scene.anchored(guest))
        self.assertEqual(scene.root(guest, 'interactcom')['boat_pos_idx'], 3)
        await self.rpc(guest, 'rpc_interactcom_boat_exchange_pos', 2, b'')
        self.assertEqual(scene.root(guest, 'interactcom')['boat_pos_idx'], 2)
        pos = owner.actor.body.position
        owner.actor.body.position = (pos[0] + .5, pos[1], pos[2])
        await self.tick(owner)
        await self.tick(guest)
        self.assertEqual(guest.actor.body.position, owner.actor.body.position)
        await self.rpc(owner, 'rpc_interactcom_boat_detach_client', False, [0, 0, 0, 0])
        self.assertEqual(guest.actor.body.position, owner.actor.body.position)
        self.assertNotEqual(guest.actor.body.position, (0, 0, 0))
        self.assertFalse(scene.root(guest, 'interactcom')['boat_info'])
        self.assertFalse(scene.root(owner, 'interactcom')['boat_info'])

    async def test_boat_swap_consent_and_kick_authorization(self):
        owner, a, b = self.avatar(), self.avatar(), self.avatar()
        wire = await self.sail(owner, a)
        self.watch(b, self.target(owner, 15504))
        for p in (a, b):
            await self.rpc(owner, 'interactcom_boat_invite', scene.eid(p))
            self.assertEqual(self.boat_event(p)['event'], 21)
            await self.rpc(p, 'interactcom_boat_reply_invitation', scene.eid(owner), True)
            self.assertTrue(scene.anchored(p))
        await self.rpc(a, 'rpc_interactcom_boat_exchange_pos', 2, scene.eid(b))
        self.assertEqual(self.boat_event(b)['data']['from_id'], scene.eid(a))
        name = 'rpc_interactcom_boat_exchange_pos_accept'
        await self.rpc(b, name, 0, scene.eid(a), True)
        self.assertEqual(scene.root(b, 'interactcom')['boat_pos_idx'], 2)
        self.fail = True
        with self.assertRaisesRegex(RuntimeError, 'injected'):
            await self.rpc(b, name, 1, scene.eid(a), True)
        self.fail = False
        self.assertEqual([seats._aboard(p)[1] for p in (a, b)], [1, 2])
        await self.rpc(b, name, 1, scene.eid(a), True)
        self.assertEqual([seats._aboard(p)[1] for p in (a, b)], [2, 1])
        await self.rpc(b, 'rpc_interactcom_boat_kick_all')
        self.assertTrue(scene.anchored(a))
        await self.rpc(owner, 'rpc_interactcom_boat_kick_all')
        self.assertFalse(scene.anchored(a))
        self.assertFalse(scene.anchored(b))
        self.assertEqual(seats._aboard(owner), ([15504, wire], 0))

    async def test_boat_slot_count_all_tariffs(self):
        p = self.avatar()
        for no in (15503, 15504, 15505, 15506):
            actor = self.target(p, no)
            wire = self.watch(p, actor)
            await self.rpc(p, 'rpc_interactcom_boat_seats_info', wire)
            row = self.tw.get('boats', no)
            self.assertEqual(len(self.boat_event(p)['data']['seats_info']),
                             len(row['passenger_offset']) + len(row['boating_offset']))

    async def test_public_ferry_reservation_payment_expiry_and_relog(self):
        with patch('time.time', return_value=T0):
            p, other = self.avatar(number=34), self.avatar(number=34)
            ferry = self.target(p, 41328)
            wire = self.watch(p, ferry)
            self.watch(other, ferry)
            await self.rpc(p, 'rpc_interactcom_all_stop_id')
            self.assertEqual(self.boat_event(p)['data']['id_list'], [[6, 1]])
            await self.rpc(p, 'rpc_interactcom_get_boat_state', wire)
            self.assertEqual(self.boat_event(p)['data']['state'], 1)
            reserve = 'rpc_interactcom_boat_occupy_seat'
            await self.rpc(p, reserve, wire, 2)
            await self.rpc(other, reserve, wire, 2)
            self.assertEqual(self.boat_event(other)['errcode'], 125559)
            await self.rpc(other, reserve, wire, 1)
            await self.rpc(p, 'rpc_interactcom_occupy_seats_info', wire)
            layout = self.boat_event(p)['data']['occupy_seats_info']
            self.assertEqual(layout[1:3], [scene.eid(other), scene.eid(p)])
            await self.rpc(other, 'rpc_interactcom_boat_release_seat')
            await self.rpc(other, reserve, wire, 3)
            await self.rpc(p, 'rpc_interactcom_boat_try_attach', wire, 2)
            self.assertEqual(self.boat_event(p)['errcode'], 125557)
            self.assertEqual(scene.root(p, 'base')['gold'], 99999)
        with patch('time.time', return_value=T0 + 31):
            await self.tick(p)
            await self.tick(other)
            self.assertEqual(self.boat_event(p)['event'], 26)
            await self.rpc(p, 'rpc_interactcom_boat_try_attach', wire, 2)
            self.assertTrue(scene.anchored(p))
            self.assertEqual(len(seats._aboard(p)[0]), 4)
            await self.rpc(p, 'rpc_interactcom_boat_try_attach', wire, 2)
            self.assertEqual(scene.root(p, 'base')['gold'], 99999 - 666)
        with patch('time.time', return_value=T0 + 41):
            await self.tick(other)
            await self.tick(p)
            self.assertNotEqual(p.actor.body.position, other.actor.body.position)
            await self.rpc(other, 'rpc_interactcom_boat_try_attach', wire, 3)
            self.assertFalse(scene.anchored(other))
            self.assertEqual(scene.root(other, 'base')['gold'], 99999)
            self.assertFalse(scene.anchored(self.relog(p)))
