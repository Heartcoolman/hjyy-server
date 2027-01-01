"""TW 63.1.1.79. Real table windows, room geometry, field callbacks and event encoding."""
import asyncio
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from hjyy.services import airwalls, assassination, battle_fields, combat, day_play
from hjyy.services import p11_battlefield as pvp, p11_fair_lunjian as fair
from hjyy.services import p12_combat_dungeon_gaps as gaps
from tests.unit import test_p11b_pvp_guild as arena


class Rooms(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(arena.LocalPvP.setUpClass.__func__)
    setUp = arena.LocalPvP.setUp
    player = arena.LocalPvP.player
    rpc = arena.LocalPvP.rpc
    tick = arena.LocalPvP.tick
    queue_call = arena.LocalPvP.queue_call
    start = arena.LocalPvP.start
    member = arena.LocalPvP.member
    see = arena.LocalPvP.see
    props = arena.LocalPvP.props
    disconnect = arena.LocalPvP.disconnect

    def test_schedule_override_is_debug_only_and_preserves_admission(self):
        for key in (fair.SINGLE, pvp.OLD, pvp.NEW):
            now = arena.opened(22, 4)
            for mode, enabled in (('debug', False), ('trial', True), ('pure', True)):
                self.world.app.config = NS(runtime_mode=mode, ignore_pvp_schedule=enabled)
                with self.assertRaises(fair.Reject) as rejected:
                    pvp._check(self.world, key, None, (self.a,), now)
                self.assertEqual(rejected.exception.code, fair.CLOSED)
            self.world.app.config = NS(runtime_mode='debug', ignore_pvp_schedule=True)
            self.assertIsNotNone(pvp._check(self.world, key, None, (self.a,), now))
            self.props(self.a)['base']['level'] = 1
            with self.assertRaises(fair.Reject) as rejected:
                pvp._check(self.world, key, None, (self.a,), now)
            self.assertEqual(rejected.exception.code, fair.LOW)
            self.props(self.a)['base']['level'] = 80

    def test_publish_does_not_reopen_old_week_or_lower_price(self):
        data = self.props(self.a)
        stamp = self.now
        state = assassination.state_of(data, self.tw, stamp)
        year, week = day_play.week_of(day_play.game_day(self.tw, stamp))
        state.update(publish_week=year * 100 + week, publish_week_count=3)
        level = assassination.PVP_OFFSET + 1
        cfg = self.tw.get('assassination_pvp', 1)
        request = dict(task_lv=level, award=cfg['least_award'], target_id=self.b.session.char.id.hex())
        data['base']['silver'] = self.tw.get('assassination_level_tian_price', 1)['price_max']
        for now, expected in ((stamp - 7 * 86400, assassination.ERR_STATE),
                              (stamp, assassination.ERR_AWARD_LIMIT)):
            result, _ = assassination.publish(data, self.tw, request, now, self.a.session.char.id.hex())
            self.assertEqual(result, expected)
            self.assertEqual((state['publish_week'], state['publish_week_count']), (year * 100 + week, 3))

    async def rejoin(self, room):
        old = self.b
        self.disconnect(old)
        peer = self.player(2, previous=old)
        entered, release = asyncio.Event(), asyncio.Event()
        sync, transfer = pvp._sync_locked, self.world.visits.story_transfer
        callbacks = []

        async def stall(*args, **kwargs):
            if kwargs.get('opening'):
                entered.set()
                await release.wait()
            await sync(*args, **kwargs)

        async def move(*args, **kwargs):
            await transfer(*args, **kwargs)
            peer.pending = True

        async def login():
            async with peer.lock:
                await pvp.recover_locked(self.world, peer)

        self.world.visits.defer_until_landed = lambda p, key, action: callbacks.append(action) or True
        with patch.object(pvp, '_sync_locked', stall), patch.object(self.world.visits, 'story_transfer', move):
            task = asyncio.create_task(login())
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertIsNone(room.members[peer.session.char.id].player)
                await asyncio.wait_for(self.tick(), 2)
                self.assertEqual(room.phase, pvp.FIGHT)
            finally:
                release.set()
                await asyncio.wait_for(task, 2)
        self.assertTrue(peer.pending)
        self.assertEqual(len(callbacks), 1)
        return peer, callbacks.pop()

    async def walls(self, key):
        room = await self.start(key)
        ground = self.b.actor.body.position
        self.b.air = NS(ground_pose=lambda p: NS(position=ground, spaceno=room.scene))
        self.b.actor.body.position = self.tw.get('scene_info', 5)['entrance']
        peer, landed = await self.rejoin(room)
        self.assertEqual(peer.actor.body.position, ground)
        async with peer.lock:
            peer.pending = False
            await landed()
            await landed()
        removed = {r['serial_id'] for r in airwalls.initial(room.scene)} - {
            r['serial_id'] for r in airwalls.ledger(self.world).resolve(room.scene, (room.scene, room.raw))}
        self.assertTrue(removed)
        event = 'arena_do_event' if key == fair.SINGLE else key + '_do_event'
        messages = [e for name, e in peer.session.sent if name == event and 'barrier' in e['data']]
        self.assertEqual(len(messages), 1)
        self.assertEqual(set(messages[0]['data']['barrier']), removed)

    async def test_fair_reconnect_keeps_fight_ground_and_walls(self):
        await self.walls(fair.SINGLE)

    async def test_battlefield_reconnect_keeps_fight_ground_and_walls(self):
        await self.walls(pvp.OLD)

    async def test_new_battlefield_reconnect_keeps_fight_ground_and_walls(self):
        await self.walls(pvp.NEW)

    async def test_wrong_epoch_cannot_replace_confirmed_position(self):
        await self.start(fair.SINGLE)
        member = self.member(self.b)
        saved = member.last_position
        self.b.view.epoch += 1
        self.b.actor.body.position = self.tw.get('scene_info', 5)['entrance']
        self.disconnect(self.b)
        self.assertEqual(member.last_position, saved)

    async def test_aircraft_expiry_waits_for_arrival_and_notifies_once(self):
        room = await self.start(pvp.CHIJI)
        peer, landed = await self.rejoin(room)
        member = room.members[peer.session.char.id]
        self.assertIsNone(member.player)
        limit = self.tw.get('battle_grounds_landing', 1)['max_time']
        await self.tick(limit)
        self.assertTrue(member.flying)
        self.assertFalse(pvp._can_act(self.world, room, member, self.now))
        self.assertNotEqual(peer.actor.body.position, pvp._aircraft(self.tw, room, limit))
        async with peer.lock:
            peer.pending = False
            await landed()
            await landed()
        self.assertFalse(member.flying)
        self.assertEqual(peer.actor.body.position, pvp._aircraft(self.tw, room, limit))
        await self.tick()
        drops = [e for name, e, *_ in peer.session.sent if name == 'chiji_do_event' and e['event'] == 1]
        self.assertEqual(len(drops), 1)
        self.assertEqual(drops[0]['data']['pos'], list(peer.actor.body.position))

    async def field(self):
        room = await self.start(pvp.MOBA)
        cart = room.engines[self.member(self.a).camp]
        self.see(self.a, cart)
        for peer in (self.a, self.b):
            peer.actor.body.body_type = self.tw.get('school_show', peer.actor.body.school)['bodytype'][0]
            peer.view.private_monsters = {}
        self.world.candidates = lambda scene, **kw: pvp.candidates_for(self.world, scene, self.a)
        cast = combat.Cast(self.tw.get('skill', '1201_1'), self.tw.get('skill_dmg', '1201_1'),
                           1201, 1, self.a.view.epoch, cart.entity.wire_id, self.now + 1)
        row = self.tw.get('magic_fields', '20006_1')
        zone = battle_fields.Field(cast, row, cart.body.position, self.now, battle_fields._build_timers(row))
        self.a.combat.fields.append(zone)
        fields = gaps.Fields(NS(world=self.world))
        actor = fields.bind(self.a, zone)
        uid = actor.entity.wire_id
        link = fields.by_owner[self.a.actor.entity.wire_id][uid]
        return cart, fields, link, uid

    async def test_unresolved_pulse_filters_friendly_cart_and_pushes_victim_immediately(self):
        cart, fields, link, uid = await self.field()
        self.b.actor.body.position = cart.body.position
        self.see(self.a, self.b.actor)
        zone = link.zone
        before = cart.body.attrs['HP']
        target = self.member(self.b)
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[self.b.actor.entity.wire_id]], {}]
        with (patch.object(battle_fields, 'target_limit', return_value=1) as cap,
              patch.object(combat, 'finish', new_callable=AsyncMock) as push):
            owners = battle_fields.pulse_participants(self.world, self.a, zone)
            self.assertEqual(owners, (self.b,))
            async with combat.participants([self.a, *owners]):
                reason = await fields._pulse(self.a, link, 'mf_hit', (b'hit_0', data), data, self.now)
            self.assertIsNone(reason)
            self.assertTrue(all(call.kwargs['pvp'] for call in cap.call_args_list))
            self.assertEqual([c.args[1].actor.guid for c in push.await_args_list],
                             [self.b.actor.guid, self.a.actor.guid])
        self.assertLess(target.hp, target.maximum)
        self.assertEqual(cart.body.attrs['HP'], before)

    async def test_friendly_only_pulse_accepts_empty_report(self):
        cart, fields, link, uid = await self.field()
        before = cart.body.attrs['HP']
        data = [uid, []]
        async with combat.participants([self.a]):
            self.assertIsNone(await fields._pulse(self.a, link, 'mf_hit_none', data, data, self.now))
        self.assertEqual(cart.body.attrs['HP'], before)
        self.assertFalse(link.zone.last_targets)

    async def test_friendly_cart_does_not_take_the_only_enemy_cart_slot(self):
        friendly, fields, link, uid = await self.field()
        room = pvp.battle_for(self.world, self.a)
        enemy = room.engines[self.member(self.b).camp]
        enemy.body.position = friendly.body.position
        self.see(self.a, enemy)
        zone = link.zone
        before = enemy.body.attrs['HP']
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[enemy.entity.wire_id]], {}]
        async with combat.participants([self.a]):
            with patch.object(battle_fields, 'target_limit', return_value=1):
                self.assertIsNone(await fields._pulse(self.a, link, 'mf_hit', (b'hit_0', data), data, self.now))
        self.assertEqual(zone.last_targets, {enemy.entity.wire_id})
        self.assertLess(enemy.body.attrs['HP'], before)

    async def test_timer_pushes_victim_after_caster_unlock_without_another_tick(self):
        cart, _, link, _ = await self.field()
        self.b.actor.body.position = cart.body.position
        self.see(self.a, self.b.actor)
        pushed = []

        async def track(world, peer):
            self.assertTrue(peer.lock.locked())
            if peer is self.b:
                self.assertFalse(self.a.lock.locked())
            pushed.append(peer.actor.guid)

        with patch.object(combat, 'finish', track):
            async with self.a.lock:
                await battle_fields.fire_due(self.world, self.a, link.zone, self.now)
                self.assertEqual(pushed, [self.a.actor.guid])
            await self.a.combat.tick_unlocked(self.a)
            await self.a.combat.tick_unlocked(self.a)
        self.assertEqual(pushed, [self.a.actor.guid, self.b.actor.guid])

    def test_battlefield_old_day_never_increments_today_or_pays(self):
        data = self.props(self.a)
        for key in (pvp.OLD, pvp.NEW):
            report = dict(key=key, result=1, after=data[key]['season_score'], finished=self.now)
            self.assertTrue(pvp._field_outcome(self.tw, data, report))
            count = data[key]['reward_day_limit']
            before = data[pvp.OLD]['score']
            self.assertEqual(pvp._field_outcome(self.tw, data, dict(report, finished=self.now - 86400)), ())
            self.assertEqual(data[pvp.OLD]['score'], before)
            self.assertEqual(data[key]['reward_day_limit'], count)
            self.assertEqual(data[key]['reward_time'], self.now)
