"""63.1.1.79 server-only draft. Real frames on loopback, isolated SQLite."""
from dataclasses import replace
from unittest.mock import patch

from tests.integration import test_ew8b_portal51_deck_nav48 as deck
from tests.integration import test_route1_phone_20261230_replay as phone
from tests.integration.lv129_support import Loopback
from tests.unit.test_route1_2_android_tails import MAIN, PURE


class AndroidTails(Loopback):
    records = phone.PhoneReplay.records
    cast = phone.PhoneReplay.cast
    end = phone.PhoneReplay.end
    pause_ticks = phone.PhoneReplay.pause_ticks
    hero = phone.PhoneReplay.hero
    clock = phone.PhoneReplay.clock
    barrier = phone.PhoneReplay.barrier
    local = phone.PhoneReplay.local
    send = phone.PhoneReplay.send
    clean = phone.PhoneReplay.clean
    enter_room = phone.PhoneReplay.enter_room
    roll = phone.PhoneReplay.roll

    def at(self, n):
        self.tick = 1. + (self.log[n][0] - self.origin)

    async def pose(self, n):
        self.at(n)
        _, xyz, yaw = self.log[n]
        await self.send(xyz, self.p.actor.body.yaw if yaw is None else yaw, n)

    async def anchor(self, n):
        await self.clock()
        self.log, self.origin = MAIN, MAIN[n][0]
        await self.move_to(self.p, MAIN[n][1])
        await self.barrier()
        self.peer.transforms.clear()
        await self.pose(n)

    async def test_paid_roll_contact_then_clipped_return_without_correction(self):
        peer, p = await self.hero(17, 7849)
        room = await self.enter_room()
        mob, = room.monsters.values()
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        await self.anchor(8538)
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            self.at(8540)
            await self.cast(peer, p, 407, mob.entity.wire_id)
            for n in (8544, 8545, 8546, 8547, 8548, 8551):
                await self.pose(n)
            self.at(8552)
            await self.end(peer, p, 407)
            self.at(8555)
            await self.cast(peer, p, 401, mob.entity.wire_id)
            self.at(8558)
            await peer.call('jump_change_land_state', 0)
            self.at(8561)
            await self.end(peer, p, 401)
        await self.roll(8566, 8569)
        for n in (8574, 8575, 8578, 8579, 8580, 8581, 8582, 8583):
            await self.pose(n)
        self.at(8585)
        await peer.call('jump_change_land_state', 1)
        await self.pose(8586)
        await self.pose(8587)
        self.at(8589)
        await self.end(peer, p, 400)
        for n in (8591, 8592, 8593):
            await self.pose(n)
        self.clean(battle=True)
        self.assertFalse(peer.transforms)


class Ship(Loopback):
    clock = deck.Replay.clock
    at = deck.Replay.at
    pose = deck.Replay.pose
    barrier = deck.Replay.barrier
    records = deck.Replay.records
    pause_ticks = deck.Replay.pause_ticks
    gameplay_time = deck.Replay.gameplay_time
    cast = deck.Replay.cast
    checkpoint = deck.Replay.checkpoint
    stamp = deck.Replay.stamp
    clean = deck.Replay.clean
    local = deck.Replay.local
    lesson = deck.Replay.lesson
    jump = deck.Replay.jump
    ended = deck.Replay.ended

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def prepare(self, task, n):
        trace = {k: (t, v) for k, (t, v, _) in PURE.items()}
        self.yaw = PURE[n][2]
        await deck.Replay.prepare(self, 6, task, trace, n, yaw=self.yaw)

    async def test_server_transform_allows_one_floor_contact_then_rejects_lift(self):
        await self.prepare(50608, 2697)
        self.stamp(2710)
        await self.move_to(self.role, PURE[2710][1])
        await self.barrier()
        await deck.Replay.frames(self, 2711, 2723)
        self.clean()
        x, y, z = self.role.actor.body.position
        await self.pose((x, y + (y-PURE[2710][1][1]), z), self.yaw)
        self.assertEqual(self.role.actor.body.position, (x, y, z))
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        self.assertEqual(self.server.counters['position_corrections'], 1)

    async def test_map_local_pairs_do_not_move_the_player(self):
        await self.prepare(50606, 2160)
        for n in (2186, 2209):
            point = PURE[n][1]
            await self.local(n-4)
            await self.local(n-3, point)
            await self.local(n-2)
            await self.local(n-1, point)
            self.stamp(n)
            await self.pose(point, self.yaw)
            self.assertEqual(self.role.actor.body.position, PURE[2160][1])
            await deck.Replay.frames(self, n+3, n+4)
        self.clean()
        self.assertEqual(sum(r['event'] == 'local_stop_discarded' for r in self.records('protocol')), 2)

    async def test_third_deck_report_and_normal_fall(self):
        await self.prepare(15248, 2772)
        await self.lesson(91, 199, 200)
        await self.local(2782)
        jump = await self.jump(2783, self.tw.get('guider_task', 200)['special_list'][:3])
        await deck.Replay.frames(self, 2786, 2790)
        self.assertTrue(jump.passed)
        await self.lesson(133, 317, 317)
        await self.local(2800, jump.last)
        await self.local(2801)
        self.stamp(2802)
        await self.cast(self.peer, self.role, 6201)
        self.stamp(2809)
        await self.cast(self.peer, self.role, 6202, error=True)
        await self.ended(2813, 6201, unmatched=True)
        tail = PURE[2821][1]
        await self.local(2818, tail)
        t = self.role.travel
        before = self.role.actor.body.position, t.updated, t.remaining
        for n in (2819, 2820, 2821):
            self.stamp(n)
            if n == 2821:
                # The last copy arrives after the one-second combat
                # window. Tick the same expiry path as World._watch.
                async with self.role.lock:
                    combat = self.role.combat
                    combat._expire_cast(self.role, combat.cast.expiry)
                    self.assertIsNone(combat.cast)
            await self.pose(tail, self.yaw)
            self.assertEqual((self.role.actor.body.position, t.updated, t.remaining), before)
        self.assertEqual(sum(r['event'] == 'air_skill_tail_discarded'
                             for r in self.records('protocol')), 3)
        await deck.Replay.frames(self, 2824, 2830)
        self.clean(combat=True)
