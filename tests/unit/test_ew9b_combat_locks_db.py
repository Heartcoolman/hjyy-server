"""TW 63.1.1.79. Real table generations, temporary characters and isolated SQLite."""
import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.services import airwalls, assassination, battle_fields, battle_hits, combat, day_play
from hjyy.services import dungeon_flow, kill_rewards, p11_battlefield as pvp, p11_fair_lunjian as fair
from hjyy.services.tw_data import TwData
from hjyy.storage import database
from hjyy.sync.schema import View
from tests.unit import test_magic_fields_p2a as fields, test_p11b_pvp_guild as arena
from tests.unit import test_p11a_dmj_pve as bosses, test_p12_combat_dungeon as rooms


def setUpModule():
    rooms.setUpModule()


class Catalog(unittest.TestCase):
    def test_prepared_generation_first_field_does_not_load_or_reindex(self):
        tw = TwData.load()
        battle_hits.prepare(tw)
        self.assertEqual(len(tw.rows._loaded['magic_fields']), 1984)
        indices = ('battle.field_specializations', 'battle.field_changes', 'battle.field_owners')
        for key in indices:
            self.assertIn(None, tw._derived[key])
        world = fields._World(tw)
        caster, = world.add(fields._character(tw))
        caster.combat.cast = fields._cast(tw, 323)
        data = fields._field_request(323001, b'', 323)
        with patch('hjyy.services.tw_export._cached', side_effect=AssertionError('lazy load')):
            self.assertIsNone(battle_fields.create(world, caster, data, 1000.))

    def test_only_party_members_receive_team_skills_and_fields(self):
        tw = rooms.TW
        world = fields._World(tw)
        caster, ally = world.add(fields._character(tw), fields._character(tw, guid=2))
        world.teams = SimpleNamespace(by_member={})
        for same in (False, True):
            if same:
                world.teams.by_member = dict.fromkeys((caster.actor.entity.wire_id,
                                                      ally.actor.entity.wire_id), object())
            for number in (517, 731, 6201, 6205):
                row = tw.get('skill', f'{number}_1')
                self.assertIn(3, row['target_party'])
                self.assertEqual(combat.valid_party(caster, ally.actor, row), same)
            for number in (806001, 811001):
                row = tw.get('magic_fields', f'{number}_1')
                field = battle_fields.Field(fields._cast(tw, number // 1000), row,
                                            caster.actor.body.position, 1000., ())
                self.assertEqual(combat.valid_party(caster, ally.actor, row), same)
                self.assertEqual(battle_fields._friendly_targets(
                    world, caster, field, include_self=False, include_others=True), [ally] if same else [])

    def test_daily_group_and_hunt_refuse_rollback_then_reopen_on_next_day(self):
        tw = rooms.TW
        stamp = rooms.team_fixture.base.at()
        day = day_play.game_day(tw, stamp).toordinal()
        number, limit = kill_rewards.daily_group(tw, 83167)
        self.assertEqual(limit, 1)
        key = kill_rewards.COUNTERS + number
        state = {kill_rewards.ROOT: {'num_map': {key: limit, -key: day}}, 'base': dict(level=129)}
        ledger = {}
        self.assertTrue(pvp._limited(tw, ledger, 83167, day))
        hunt = assassination.state_of(state, tw, stamp)
        hunt['has_pick_num'] = tw.get('assassination_init', 1)['all_number']
        for delta in (0, -1, 0):
            self.assertGreaterEqual(kill_rewards._used(state, key, day + delta), limit)
            self.assertFalse(pvp._limited(tw, ledger, 83171, day + delta))
            code, _ = assassination.pickup(state, tw, 1, '', stamp + delta * 86400, {})
            self.assertEqual(code, assassination.ERR_TASK_NUM_LIMIT)
            self.assertEqual(hunt['pick_day'], day)
        self.assertEqual(kill_rewards._used(state, key, day + 1), 0)
        self.assertTrue(pvp._limited(tw, ledger, 83167, day + 1))
        self.assertEqual(assassination.state_of(state, tw, stamp + 86400)['has_pick_num'], 0)


class CombatRooms(rooms.Case):
    cast_field = rooms.Magic.cast_field

    async def test_hit_and_miss_push_new_team_projection_without_sqlite(self):
        p, ally, mob, zone, uid = await self.cast_field(3, 320, 320001)
        owner, peer = rooms.pid(p), rooms.pid(ally)
        group = self.book.by_member[owner]
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
        with (patch.object(self.db, 'commit_properties', wraps=self.db.commit_properties) as write,
              patch.object(self.db, 'delivered', wraps=self.db.delivered) as delivered):
            for i, args in enumerate((('mf_hit', b'hit_0', data), ('mf_hit_none', uid, []))):
                self.world.now = zone.start + zone.timers[i] + .001
                if i:
                    mob.body.position = rooms.TW.get('scene_info', 2040)['entrance']
                    self.manager.follows.pop(peer)
                else:
                    self.manager.follows[peer] = group.tid, owner
                self.book.send(owner, refresh=True)
                self.assertTrue(await self.rpc(p, *args))
                team = p.actor.properties.snapshot_root('team', View.OWNER)
                self.assertEqual(bool(team['players_base'][peer].get('follow')), not i)
                write.assert_not_awaited()
                delivered.assert_not_awaited()

    async def test_post_delivery_is_inside_automatic_wait_measurement(self):
        p, _, mob, zone, uid = await self.cast_field(3, 320, 320001)
        self.world.now = zone.start + zone.timers[0] + .001
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
        box = [0.]
        deliver = self.manager.deliver

        @contextmanager
        def measure():
            yield box

        async def after(player):
            await deliver(player)
            self.assertTrue(combat.observing())
            box[0] += .012

        with (patch.object(database, 'measure_wait', measure, create=True),
              patch.object(self.manager, 'deliver', after),
              patch.object(p.session, 'log') as log):
            self.assertTrue(await self.rpc(p, 'mf_hit', b'hit_0', data))
        timing, = (c.kwargs for c in log.call_args_list if c.kwargs.get('event') == 'combat_timing')
        self.assertGreaterEqual(timing['commit_ms'], 12.)

    async def test_dungeon_switches_use_the_instance_geometry_and_clear_on_destroy(self):
        players = await self.roster()
        ledger = Mock()
        with patch.object(airwalls, 'ledger', return_value=ledger, create=True):
            inst = self.instance(players, 2085)
            scope = inst.spaceno, inst.space_id
            flow = inst.flow
            self.assertEqual(ledger.set_active.call_args.args[0], scope)
            put = next(r for r in flow.events.values() if r['No'] == dungeon_flow.MODEL_PUT)
            remove = next(r for r in flow.events.values() if r.get('model_removed') == put['model_put'])
            for event in (put, remove):
                ledger.set_active.reset_mock()
                flow._complete(self.world, inst, event['serial_id'], event, self.world.now)
                ledger.set_active.assert_called_once()
                key, active = ledger.set_active.call_args.args
                self.assertEqual(key, scope)
                for serial in put['model_put']:
                    self.assertEqual(flow.dynamic_airwalls[serial] in active, event is put)
            await self.rooms._destroy_instance(inst)
            ledger.clear.assert_called_once_with(scope)

    async def test_active_linked_wait_reengages_survivor_in_both_difficulties(self):
        players = await self.roster()
        p = players[0]
        for scene in (2040, 2041):
            inst = self.instance(players, scene)
            flow = inst.flow
            event = next(r for r in flow.events.values() if r['No'] == dungeon_flow.WAIT_KILL
                         and len(r.get('monsters_id_detected', ())) > 1
                         and flow.monsters[r['monsters_id_detected'][0]].get('link_id')
                         in r['monsters_id_detected'])
            fallen, alive, *_ = event['monsters_id_detected']
            flow.armed = {event['serial_id']: event}
            mob = flow._station(self.world, inst, alive)
            p.view.members[mob.guid] = SimpleNamespace(actor=mob)
            p.actor.body.position = mob.body.position
            flow.notice_linked_wave(inst, p, self.world.now)
            self.assertFalse(mob.body.hate)
            flow.killed.add(fallen)
            flow.notice_linked_wave(inst, p, self.world.now)
            self.assertIn(p.actor.guid, mob.body.hate)

    async def test_destroy_offline_drop_is_claimed_once_with_its_counter(self):
        players = await self.roster()
        inst = self.instance(players, 2040)
        p = players[1]
        owner, wire = p.session.char.id, rooms.pid(p)
        self.book.offline(p)
        del self.world.players[p.actor.guid]
        number = inst.boss_numbers[0]
        reward = self.rooms._reward_payload(inst.boss_rewards_ind[0], p.actor.body.level)
        self.assertTrue(reward['stuffs'])
        tag = f'drop_{number}'
        await self.rooms._pay_member(inst, wire, number, reward, tag, 0)
        self.assertIn((wire, tag), inst.pending_personal)
        await self.rooms._destroy_instance(inst)
        self.assertTrue(inst.destroyed)
        self.assertEqual(len(await self.db.chat(kill_rewards._pending, owner)), 1)
        p = await self.login(p.session.char, guid=p.actor.guid)
        p.session.conn.send = AsyncMock()
        async with p.lock:
            before = self.read(p, 'drop_ascrip_data')
            with (patch('hjyy.services.piaomiaolu.post_mail', side_effect=OSError('mail rollback')),
                  self.assertRaises(OSError)):
                await kill_rewards.recover_locked(self.world, p)
            self.assertEqual(self.read(p, 'drop_ascrip_data'), before)
            self.assertEqual(len(await self.db.chat(kill_rewards._pending, owner)), 1)
            await kill_rewards.recover_locked(self.world, p)
            await kill_rewards.recover_locked(self.world, p)
        self.assertEqual(await self.db.chat(kill_rewards._pending, owner), [])
        self.assertEqual(len(await self.rows('SELECT eid FROM character_emails')), 1)
        counter = self.rooms._counter_key(inst, number)
        self.assertEqual(self.read(p, 'drop_ascrip_data')['num_map'][counter], 1)

    async def test_rollback_refuses_the_real_reward_in_preview_and_shared_claim(self):
        p = await self.make(1)
        counter = kill_rewards.COUNTERS + kill_rewards.daily_group(rooms.TW, 83167)[0]
        today = day_play.game_day(rooms.TW, self.world.now).toordinal()
        await self.edit(p, lambda s: s[kill_rewards.ROOT]['num_map'].update(
            {counter: 1, -counter: today}))
        mob = fields._monster(rooms.TW)
        mob.body.drops = {}
        for delta in (0, -86400, 0):
            with patch.object(kill_rewards.time, 'time', return_value=self.world.now + delta):
                plan = kill_rewards._plan(self.world, p, [(mob, (83167,))], mob.entity.wire_id.hex())
                self.assertTrue(plan.limited)
                self.assertFalse(plan.awards)
                state = self.store(p)
                award, = kill_rewards._candidates(self.world, p, mob, (83167,), p.actor.body.level)
                with self.assertRaises(kill_rewards.FieldError):
                    plan._grant(state, award)
                self.assertEqual(state, self.store(p))

    async def test_lost_sqlite_reply_recovers_original_receipt_and_chained_kill(self):
        p = await self.make(1)
        world = self.world
        world.kill_writes, world.reward_tasks = {}, set()
        commit = self.db.commit_properties
        error = OSError('response lost after commit')
        char = p.session.char.id
        start = p.actor.properties.revision
        calls = []

        async def interrupted(state, *args, **kwargs):
            # Emulate loss between the worker commit and publication to the
            # detached draft. The original draft still has its old revision.
            await commit(state.fork(), *args, **kwargs)
            raise error

        def increase(data):
            calls.append(True)
            data['base']['gold'] = data['base'].get('gold', 0) + rooms.TW.get('rewards', 83167)['gold'][0]
            return b'combat'

        with patch.object(self.db, 'commit_properties', interrupted):
            async with p.lock:
                for serial in range(2):
                    kill_rewards.enqueue(world, p, f'kill:{char.hex()}:{serial}', increase, None)
            self.assertEqual(await kill_rewards.drain(world), [error])
        await kill_rewards.await_login_ready(world, char)
        self.assertEqual(len(calls), 2)
        self.assertEqual(p.actor.properties.confirmed_revision, start + 2)
        self.assertFalse(world.kill_writes)
        loaded = await self.relogin(p)
        self.assertEqual(self.read(loaded, 'base')['gold'], self.read(p, 'base')['gold'])

    async def test_failed_checkpoint_does_not_strand_peers_or_next_login(self):
        first, second = await self.roster()
        world = self.world
        world.kill_writes, world.reward_tasks = {}, set()
        original = self.db.commit_properties
        failed = first.session.char.id
        attempts = []

        async def interrupted(state, key, *args, **kwargs):
            if state.entity_id == failed:
                attempts.append(key)
                if len(attempts) <= 3:
                    raise OSError('unavailable')
            return await original(state, key, *args, **kwargs)

        def apply(state):
            state['base']['gold'] = state['base'].get('gold', 0) + rooms.TW.get('rewards', 83167)['gold'][0]
            return b'combat'

        with patch.object(self.db, 'commit_properties', interrupted):
            for p in (first, second):
                async with p.lock:
                    kill_rewards.enqueue(world, p, 'kill:' + p.session.char.id.hex(), apply, None)
            errors = await asyncio.wait_for(kill_rewards.drain(world), 3)
            self.assertEqual(len(errors), 1)
            self.assertEqual(list(world.kill_writes), [failed])
            self.assertEqual(len(attempts), 3)
            with self.assertRaises(OSError):
                await kill_rewards.flush_checkpoints(world, first)
            first.session.state = 'CLOSED'
            del world.players[first.actor.guid]
            self.assertEqual(await kill_rewards.flush_checkpoints(world, first), errors)
            self.assertTrue(first.session.checkpoint_invalid)
            await asyncio.gather(*(kill_rewards.await_login_ready(world, failed) for _ in range(2)))
            self.assertEqual(len(attempts), 4)
        self.assertFalse(world.kill_writes)
        for p in (first, second):
            self.book.offline(p)
            world.players.pop(p.actor.guid, None)
            loaded = await self.login(p.session.char, guid=p.actor.guid)
            self.assertEqual(self.read(loaded, 'base')['gold'], self.read(p, 'base')['gold'])


class PublicBoss(bosses.Case):
    hit = bosses.Public.hit

    async def test_periodic_snapshot_does_not_block_the_next_damage_delta(self):
        p = await self.character()
        self.world.now = bosses.at(2, 19, 35)
        await self.manager.start()
        public = self.manager.public
        actor, = public.actors.values()
        started, release = asyncio.Event(), asyncio.Event()
        chat = self.db.chat

        async def slow(*args):
            started.set()
            await release.wait()
            return await chat(*args)

        with patch.object(public, '_snapshot', wraps=public._snapshot) as snapshot:
            await self.hit(p, actor, 1)
            snapshot.assert_not_called()
            self.world.now = public.hp_checkpoint
            with patch.object(self.db, 'chat', slow):
                save = asyncio.create_task(public.refresh())
                try:
                    await asyncio.wait_for(started.wait(), 2)
                    await asyncio.wait_for(self.hit(p, actor, 1), 2)
                    snapshot.assert_called_once()
                    self.assertIsNotNone(public.hp_checkpoint)
                finally:
                    release.set()
                    await save
            self.assertEqual(public.manager.hp, public.manager.hp_max - 2)
        await self.manager.shutdown()


class Battlefield(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(arena.LocalPvP.setUpClass.__func__)
    setUp = arena.LocalPvP.setUp
    player = arena.LocalPvP.player
    rpc = arena.LocalPvP.rpc
    tick = arena.LocalPvP.tick
    queue_call = arena.LocalPvP.queue_call
    start = arena.LocalPvP.start
    member = arena.LocalPvP.member
    see = arena.LocalPvP.see

    async def test_friendly_siege_cart_never_occupies_enemy_slot(self):
        room = await self.start(pvp.MOBA)
        source, target = self.member(self.a), self.member(self.b)
        cart = room.engines[source.camp]
        self.see(self.a, cart)
        self.b.actor.body.position = cart.body.position
        self.see(self.a, self.b.actor)
        for p in (self.a, self.b):
            p.actor.body.body_type = self.tw.get('school_show', p.actor.body.school)['bodytype'][0]
        cast = combat.Cast(self.tw.get('skill', '1201_1'), self.tw.get('skill_dmg', '1201_1'),
                           1201, 1, self.a.view.epoch, cart.entity.wire_id, self.now + 1)
        field = battle_fields.Field(cast, self.tw.get('magic_fields', '20006_1'),
                                    cart.body.position, self.now, ())
        hp = cart.body.attrs['HP']
        with patch.object(battle_fields, 'target_limit', return_value=1):
            self.assertTrue(pvp.resolve_field(self.world, self.a, field, self.now))
        self.assertLess(target.hp, target.maximum)
        self.assertEqual(field.last_targets, {self.b.actor.entity.wire_id})
        self.assertEqual(cart.body.attrs['HP'], hp)

    async def barriers(self, key):
        ledger = Mock()
        with patch.object(airwalls, 'ledger', return_value=ledger, create=True):
            room = await self.start(key)
            scope = room.scene, room.raw
            cfg = (self.tw.get('pvp_battle', fair.PROFILES[key]) if key in fair.MODES
                   else self.tw.get(key + '_space', 1))
            ledger.remove.assert_called_once_with(scope, list(cfg['barrier']))
            await pvp._close_room(self.world, room)
            ledger.clear.assert_called_once_with(scope)

    async def test_fair_walls(self):
        await self.barriers(fair.SINGLE)

    async def test_old_walls(self):
        await self.barriers(pvp.OLD)

    async def test_new_walls(self):
        await self.barriers(pvp.NEW)
