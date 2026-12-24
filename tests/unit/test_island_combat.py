"""Canghai's owner-only encounters and actual skill calculations, without a listener."""
from collections import Counter
from dataclasses import replace
from itertools import count
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from generated import common_pb2 as pb
from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.services import battle_hits, chapter, chapter_rules, equipment, growth, story_monsters
from hjyy.services.catalog_world import catalog_world
from hjyy.services.combat import visible
from hjyy.services.runtime import Player
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.services.visibility import Actor, Visibility
from hjyy.storage.models import Character
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION, defaults
from hjyy.sync.schema import View


class IslandCombat(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.tables = catalog_world(SceneCatalog(cls.tw), 74, auto_chapter=True)
        ship = chapter_rules.route(cls.tw, 6)
        ship = ship[:ship.index(15250) + 1]
        island = [15405]
        while True:
            previous, = cls.tw.get('tasks', island[-1])['pre_task']
            if previous == ship[-1]:
                break
            island.append(previous)
        cls.chain = ship + tuple(reversed(island))

    def setUp(self):
        guids = count(1)
        app = SimpleNamespace(entity=lambda kind, raw: Entity(kind, raw, next(guids)),
                              config=SimpleNamespace(catalog_items=True, auto_chapter=True),
                              counters=Counter())
        self.world = SimpleNamespace(app=app, tw=self.tw, monsters={}, players={}, change_locked=self.change,
                                     flush_owner=self.flush, candidates=self.candidates)
        app.world = self.world

    async def change(self, player, operation, edit):
        self.assertTrue(player.lock.locked())
        with player.actor.properties.edit() as state:
            edit(state)

    def candidates(self, scene, *, simulator=False):
        return {mob.guid: mob for (place, _), mob in self.world.monsters.items() if place == scene}

    async def flush(self, player):
        scene = player.actor.body.spaceno
        await player.view.flush(self.candidates(scene), self.tables.get('scenes', scene))

    def owner(self, number=15405):
        row = self.tw.get('tasks', number)
        scene = row['special_monsters_world']
        pos = (self.tw.get('tasks', 15403)['target_position'] if number == 15405
               else row['special_monsters_pos'][0][0])
        preceding = self.chain[:self.chain.index(number)]
        exp = sum(self.tw.get('tasks', n).get('exp', 0) for n in preceding)
        char = Character(new_id(), '听涛', self.tw.level_for_exp(exp), 6,
                         self.tw.get('school_show', 6)['bodytype'][0], {}, scene, pos,
                         self.tw.get('scene_info', scene)['orientation'], 1)
        entity = self.world.app.entity('Avatar', char.id)
        data = defaults(char, entity.guid, 1001)
        data['base']['exp'] = exp
        equipment.initialize(data, self.tw)
        growth.initialize(data, self.tw)
        data[chapter.FINISHED] = dict.fromkeys(preceding, True)
        tid = chapter._start(data[chapter.TASKS], number)
        props = Properties(entity.guid, CATALOG, LIVE_VERSION, data)
        actor = Actor(entity, props, char)
        session = SimpleNamespace(session_id=str(entity.guid), entity=entity, app=self.world.app,
                                  is_simulator=False, reply=AsyncMock(), log=Mock(), conn=AsyncMock())
        audience = props.join(session.session_id, 1, entity.guid)
        props.sent(props.prepare(audience))
        player = Player(session, Visibility(session, 1, actor, audience))
        self.world.players[entity.guid] = player
        player.combat.enter_scene(self.tw, scene)
        story_monsters.reconcile(self.world, player)
        return player, tid

    async def start(self, player, mob, no, tid, now):
        params = [player.actor.body.yaw, list(player.actor.body.position), b'', 0, mob.entity.wire_id,
                  b'', 0, 1, no, tid, [], b'', []]
        async with player.lock:
            return await player.combat.begin(self.world, player, params, now)

    async def hit(self, player, mob, cue, now):
        cast = player.combat.cast
        target = mob.entity.wire_id
        args = [cast.tid + 1, [cast.row['id'], cue, list(player.actor.body.position),
                               player.actor.body.yaw, [[target]], target], {}]
        async with player.lock:
            return await battle_hits.report(self.world, player, args, now)

    async def test_duel_placement_scene_and_private_instance(self):
        player, tid = self.owner()
        peer, peer_tid = self.owner()
        mob, = player.view.private_monsters.values()
        row = self.tw.get('tasks', 15405)
        self.assertEqual(len(self.chain[:self.chain.index(15400)]), 26)
        self.assertEqual(self.tables.get('chapter_exits', 6)['scene'], 23)
        self.assertEqual((mob.template, mob.body.point.scene), (24050, 23))
        self.assertEqual((mob.body.attrs['level'], mob.body.attrs['HP_MAX']), (1, 12))
        self.assertEqual(mob.pose, (*row['special_monsters_pos'][0][0], row['special_monsters_yaw'][0][0]))
        self.assertEqual(mob.body.position, self.tw.get('spaces.s23.npc', 116)['position'])
        self.assertEqual(mob.properties.snapshot(View.OBSERVER)['task_data'], {'task_id': tid})
        self.assertIsNot(peer.view.private_monsters[peer_tid, 24050], mob)
        self.assertFalse(self.world.monsters)
        await self.flush(player)
        peer.view.members[mob.guid] = player.view.members[mob.guid]
        self.assertIs(visible(self.world, player, mob.entity.wire_id), mob)
        self.assertIsNone(visible(self.world, peer, mob.entity.wire_id))
        self.assertFalse(story_monsters.can_credit(peer, mob, time.time()))
        self.assertTrue(story_monsters.can_credit(player, mob, time.time()))
        player.actor.body.spaceno = 74
        self.assertFalse(story_monsters.can_credit(player, mob, time.time()))
        story_monsters.reconcile(self.world, player)
        self.assertFalse(player.view.private_monsters)
        self.assertTrue(peer.view.private_monsters)

    async def test_wrong_school_unaccepted_mismatched_or_finished_task(self):
        for case in ('school', 'state', 'id', 'predecessor', 'finished', 'other_task', 'killed'):
            with self.subTest(case=case):
                player, tid = self.owner()
                with player.actor.properties.edit() as data:
                    task = data[chapter.TASKS][tid]
                    if case == 'school':
                        data['base']['school'] = player.actor.body.school = 3
                    elif case == 'state':
                        task['state'] = chapter.INIT
                    elif case == 'id':
                        task['ID'] = new_id().hex()
                    elif case == 'predecessor':
                        del data[chapter.FINISHED][15404]
                    elif case == 'finished':
                        data[chapter.FINISHED][15405] = True
                    elif case == 'other_task':
                        task['No'] = 15413
                    else:
                        task[chapter_rules.KILLS] = {24050: 1}
                story_monsters.reconcile(self.world, player)
                self.assertFalse(player.view.private_monsters)

    async def test_expiry_and_reload_use_only_unfinished_quota(self):
        player, tid = self.owner()
        mob = player.view.private_monsters[tid, 24050]
        await self.flush(player)
        with patch('hjyy.services.combat.time.time', return_value=mob.body.expires):
            self.assertIsNone(visible(self.world, player, mob.entity.wire_id))
        self.assertFalse(story_monsters.can_credit(player, mob, mob.body.expires))
        story_monsters.tick(self.world, player, mob.body.expires)
        story_monsters.reconcile(self.world, player)
        self.assertFalse(player.view.private_monsters)
        await player.view.depart(2)
        story_monsters.tick(self.world, player, time.time())
        self.assertIsNot(player.view.private_monsters[tid, 24050], mob)
        self.assertFalse(story_monsters.can_credit(player, mob, time.time()))
        with player.actor.properties.edit() as data:
            data[chapter.TASKS][tid][chapter_rules.KILLS] = {24050: 1}
        await player.view.depart(3)
        story_monsters.tick(self.world, player, time.time())
        self.assertFalse(player.view.private_monsters)

    async def test_basic_attack_on_duel_passes_only_real_task_and_credited_kills(self):
        for changed in (True, False):
            player, tid = self.owner()
            mob = player.view.private_monsters[tid, 24050]
            await self.flush(player)
            now = time.time()
            self.assertEqual(player.actor.body.level, 3)
            self.assertIsNone(await self.start(player, mob, 601, 1, now))
            # The chapter worker owns the inventory transaction and quota rules.
            # Exercise the real attack, binding and callback boundary separately.
            with (patch.object(chapter, 'on_kill', return_value=changed) as count_kill,
                  patch.object(chapter, 'notify_kills_locked') as notify,
                  patch('hjyy.services.formula.random.random', return_value=.5)):
                self.assertIsNone(await self.hit(player, mob, b'601_1_60101', now))
                self.assertEqual(await self.hit(player, mob, 60101, now), 'invalid_hit_point')
            self.assertEqual(mob.body.attrs['HP'], 0)
            self.assertEqual(mob.body.died, now)
            count_kill.assert_called_once()
            args, kwargs = count_kill.call_args
            self.assertEqual(args[1:], (self.tw, 24050))
            self.assertEqual(kwargs, {'task_id': tid, 'scene': 23})
            if changed:
                notify.assert_awaited_once_with(self.world, player, [24050])
            else:
                notify.assert_not_awaited()
            public = list(player.actor.stream.since(0, own=False))
            self.assertNotIn(sync_event('BehitPacked'), [e.number for e in public])
            self.assertEqual(next(e.data for e in public if e.number == sync_event('Skill'))[4], b'')
            self.assertFalse(story_monsters.can_credit(player, mob, now))

    async def test_public_copy_of_24050_does_not_supply_the_private_task_id(self):
        player, tid = self.owner()
        original = player.view.private_monsters[tid, 24050]
        point = replace(original.body.point, task_id=None)
        other = self.world.monsters[point.key] = point.create(self.world.app)
        await self.flush(player)
        now = time.time()
        self.assertIsNone(await self.start(player, other, 601, 1, now))
        with (patch.object(chapter, 'on_kill', return_value=False) as count_kill,
              patch.object(chapter, 'notify_kills_locked') as notify,
              patch('hjyy.services.formula.random.random', return_value=.5)):
            self.assertIsNone(await self.hit(player, other, 60101, now))
        self.assertEqual(count_kill.call_args.kwargs, {'task_id': None, 'scene': 23})
        notify.assert_not_awaited()
        self.assertEqual(other.body.attrs['HP'], 0)
        self.assertIsNone(original.body.died)

    async def test_failed_commit_does_not_notify_or_consume_the_monster(self):
        player, tid = self.owner()
        mob = player.view.private_monsters[tid, 24050]
        await self.flush(player)
        now = time.time()
        self.assertIsNone(await self.start(player, mob, 601, 1, now))

        async def rollback(player, operation, edit):
            with player.actor.properties.edit() as state:
                edit(state)
                raise RuntimeError('rollback')

        with (patch.object(chapter, 'on_kill', return_value=True) as count_kill,
              patch.object(chapter, 'notify_kills_locked') as notify,
              patch.object(self.world, 'change_locked', rollback),
              patch('hjyy.services.formula.random.random', return_value=.5)):
            with self.assertRaisesRegex(RuntimeError, 'rollback'):
                await self.hit(player, mob, 60101, now)
        count_kill.assert_called_once()
        notify.assert_not_awaited()
        self.assertEqual(mob.body.attrs['HP'], mob.body.attrs['HP_MAX'])
        self.assertIsNone(mob.body.died)
        self.assertFalse(mob.body.resolving)
        self.assertIs(visible(self.world, player, mob.entity.wire_id), mob)

    async def test_monster_hp_bar_uses_float_denominator_on_android(self):
        owner, tid = self.owner(50607)
        boss = owner.view.private_monsters[tid, 81022]
        await self.flush(owner)
        frames = owner.session.conn.send_batch.await_args.args[0]
        created = (pb.AreaCreateEntityMsg.FromString(payload) for method, payload in frames
                   if method == GATE_CLIENT['area_create_entity'])
        entity = next(msg for msg in created if msg.id == boss.entity.wire_id)
        attr = next(p for p in entity.props.props if p.name.svalue == b'attr')
        fields = {p.name.svalue: p.value for p in attr.dict.item}
        self.assertTrue(fields[b'HP_MAX'].HasField('dvalue'))
        self.assertEqual(fields[b'HP_MAX'].dvalue, 600000.0)
        self.assertEqual(fields[b'HP'].ivalue, 600000)
        self.assertIs(type(boss.body.attrs['HP_MAX']), int)
        boss.body.attrs['HP'] = 599958
        boss.body.publish(boss)
        values = boss.properties.snapshot(View.OBSERVER)['attr']
        self.assertIs(type(values['HP_MAX']), float)
        self.assertEqual(int(values['HP'] / values['HP_MAX'] * 1000) / 10, 99.9)

    async def test_banquet_ally_is_private_and_expires_with_the_encounter(self):
        owner, tid = self.owner(50607)
        boss = owner.view.private_monsters[tid, 81022]
        await self.flush(owner)
        allies = [m.actor for m in owner.view.members.values() if m.actor.entity.kind == 'BattleNpc']
        self.assertEqual([a.template for a in allies], [96005])
        ally, = allies
        task = self.tw.get('tasks', 50607)
        self.assertEqual(ally.body.position, task['battle_npcs_pos'][0])
        self.assertEqual(ally.body.yaw, task['battle_npcs_yaw'][0])
        self.assertEqual(ally.properties.snapshot(View.OBSERVER), {'No': 96005, 'serial_id': 0})
        self.assertIsNone(visible(self.world, owner, ally.entity.wire_id))
        peer, _ = self.owner(15248)
        peer.actor.body.position = ally.body.position
        await self.flush(peer)
        self.assertNotIn(ally.guid, peer.view.members)
        story_monsters.reconcile(self.world, owner)
        await self.flush(owner)
        self.assertIs(owner.view.members[ally.guid].actor, ally)
        story_monsters.tick(self.world, owner, boss.body.expires)
        story_monsters.reconcile(self.world, owner)
        await self.flush(owner)
        self.assertNotIn(ally.guid, owner.view.members)
        self.assertFalse(owner.view.private_monsters)

    async def test_deck_watchers_are_visible_through_their_sight_range(self):
        player, tid = self.owner(15238)
        # Phone position 284. All four within sight, only two in the local AOI.
        player.actor.body.position = (387.8319396972656, 62.682987213134766, 388.541015625)
        await self.flush(player)
        self.assertEqual({m.actor.template for m in player.view.members.values()},
                         {81013, 81014, 81015, 81016})
        mob = player.view.private_monsters[tid, 81013]
        x, y, z = mob.body.position
        player.actor.body.position = (x + mob.body.point.template['sight_range'] + 1, y, z)
        await self.flush(player)
        self.assertNotIn(mob.guid, player.view.members)

    async def test_deck_billboard_private_owner_on_creation_only(self):
        player, tid = self.owner(15238)
        mob = player.view.private_monsters[tid, 81013]
        public = replace(mob.body.point, task_id=None).create(self.world.app)
        self.assertNotIn('VPlayer', public.properties.snapshot(View.OBSERVER)['base'])
        await self.flush(player)
        frames = player.session.conn.send_batch.await_args.args[0]
        created = [pb.AreaCreateEntityMsg.FromString(payload) for method, payload in frames
                   if method == GATE_CLIENT['area_create_entity']]
        self.assertIn(mob.entity.wire_id, {m.id for m in created})
        for entity in created:
            base, = (p for p in entity.props.props if p.name.svalue == b'base')
            fields = {p.name.svalue: p.value.svalue for p in base.dict.item}
            self.assertEqual(fields.get(b'VPlayer'), player.actor.entity.wire_id)

    async def test_reverse_aggro_is_per_viewer_and_tracks_membership(self):
        player, tid = self.owner(15238)
        peer, _ = self.owner(15238)
        mob = player.view.private_monsters[tid, 81013]
        await self.flush(player)
        conn = player.session.conn
        conn.reset_mock()

        def check(frames, op):
            packets = [pb.AoiProp.FromString(raw) for method, raw in frames
                       if method == GATE_CLIENT['update_aoi_props']]
            entries = [(msg.guid, p.name.svalue, p.oper, p.value.ivalue)
                       for msg in packets for p in msg.props
                       if [k.svalue for k in p.path] == [b'reverse_aggro_table']]
            expected = [(player.actor.guid, mob.entity.wire_id, op, int(op == 6))] if op else []
            self.assertEqual(entries, expected)

        mob.body.hate[peer.actor.guid] = 1
        mob.body.target = peer.actor.entity.wire_id
        mob.body.publish(mob)
        await self.flush(player)
        check(conn.send_batch.await_args.args[0], None)
        # Membership still counts at zero hate, even with another primary target.
        mob.body.hate[player.actor.guid] = 0
        await self.flush(player)
        check(conn.send_batch.await_args.args[0], 6)
        conn.reset_mock()
        mob.body.hate[player.actor.guid] += 1
        await self.flush(player)
        conn.send_batch.assert_not_awaited()
        del mob.body.hate[player.actor.guid]
        await self.flush(player)
        check(conn.send_batch.await_args.args[0], 4)
        mob.body.hate[player.actor.guid] = 0
        await self.flush(player)
        check(conn.send_batch.await_args.args[0], 6)
        await player.view.depart(2)
        check([call.args for call in conn.send.await_args_list], 4)
        self.assertFalse(player.actor.properties.has_root('reverse_aggro_table'))

    async def test_main_skill_and_combo_hit_all_five_ship_encounters(self):
        for number in (15238, 15256, 15244, 50607, 15248):
            with self.subTest(number=number):
                player, tid = self.owner(number)
                monster_no = self.tw.get('tasks', number)['kill_special_monsters_no'][0]
                mob = player.view.private_monsters[tid, monster_no]
                await self.flush(player)
                now = time.time()
                self.assertEqual(await self.start(player, mob, 602, 1, now), 'unavailable_skill')
                for seq, (no, cue) in enumerate(((601, 60101), (602, b'602_1_60201'), (603, 60301)), 1):
                    self.assertIsNone(await self.start(player, mob, no, seq, now))
                    cast = player.combat.cast
                    self.assertEqual((cast.main, cast.growth['sid']), (601, '601_1'))
                    self.assertEqual(await self.hit(player, mob, 10101, now), 'invalid_hit_point')
                    hp = mob.body.attrs['HP']
                    with patch('hjyy.services.formula.random.random', return_value=.5):
                        self.assertIsNone(await self.hit(player, mob, cue, now))
                    self.assertLess(mob.body.attrs['HP'], hp)
                    self.assertGreater(mob.body.attrs['HP'], 0)
                    self.assertEqual(await self.hit(player, mob, cue, now), 'invalid_hit_point')
                    end = [no, cast.row.get('combo', 0), seq + 1]
                    self.assertIsNone(player.combat.end(player, end, now))
                self.assertFalse(player.combat.combo)
                self.assertIn(601, player.combat.deadlines)

    async def test_banquet_trial_leaves_last_hit_to_owner(self):
        from scripts.banquet_trial import Banquet
        owner, tid = self.owner(50607)
        boss = owner.view.private_monsters[tid, 81022]
        ally = boss.body.story_ally
        await self.flush(owner)
        now = time.time()
        owner.view.scene_loaded = True
        boss.body.target = owner.actor.entity.wire_id

        def step(offset):
            story_monsters.tick(self.world, owner, now + offset)

        step(0)
        step(1)
        self.assertEqual(ally.stream.cursor, 0)
        self.assertEqual(boss.body.attrs['HP'], 600000)
        self.world.banquet_trial = Banquet(100000)
        boss.body.target = b''
        step(2)
        self.assertEqual(ally.stream.cursor, 0)
        boss.body.target = owner.actor.entity.wire_id
        for i in range(30, 600):
            step(i / 10)
            if i % 10 == 0:
                await self.flush(owner)
        self.assertEqual(boss.body.attrs['HP'], 1)
        self.assertIsNone(boss.body.died)
        self.assertTrue(story_monsters.can_credit(owner, boss, now + 60))
        cast = [e.data for e in ally.stream.events if e.number == sync_event('ServerSkill')]
        self.assertEqual([d[1] for d in cast[:5]], list(range(203004, 203009)))
        self.assertTrue(all(d[3] == [boss.entity.wire_id] for d in cast))
        self.assertEqual(len(cast), sum(e.number == 9 for e in ally.stream.events))
        self.assertEqual(owner.actor.properties.snapshot(View.OWNER)[chapter.TASKS][tid]['state'], chapter.DOING)
        other, key = self.owner(15248)
        await self.flush(other)
        story_monsters.tick(self.world, other, now + 60)
        self.assertIsNone(other.view.private_monsters[key, 81023].body.story_ally)
