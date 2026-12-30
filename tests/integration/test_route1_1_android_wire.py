"""Dual Android server-only draft. Real loopback frames and disposable SQLite."""
from unittest.mock import patch

from tests.integration import test_route1_phone_20261230_replay as phone
from tests.integration.lv129_support import Loopback
from tests.unit.test_route1_1_android_fixes import MAIN


class Wire(Loopback):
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

    async def anchor(self, n):
        await self.clock()
        self.origin = MAIN[n][0]
        await self.move_to(self.p, MAIN[n][1])
        await self.barrier()
        self.peer.transforms.clear()
        await self.pose(n)

    def at(self, n):
        self.tick = 1. + (MAIN[n][0] - self.origin)

    async def pose(self, n):
        self.at(n)
        _, xyz, yaw = MAIN[n]
        await self.send(xyz, self.p.actor.body.yaw if yaw is None else yaw, n)

    async def test_paid_roll_every_pose_no_correction_then_bounded_retry(self):
        peer, p = await self.hero(7, 6861)
        await self.anchor(6514)
        await self.local()
        with patch.object(self.server.db, 'commit_properties', side_effect=AssertionError('hot write')):
            await self.roll(6516, 6520)
            for n in range(6525, 6531):
                await self.pose(n)
            self.assertAlmostEqual(p.travel.roll.used, 10., places=4)
            await self.end(peer, p, 400)
        self.clean(battle=True)
        # Force non-convergence with a genuine but now stale 10 m pose.
        stale = MAIN[6514][1]
        await peer.raw.send(peer.raw.movement(*stale, speed=0))
        await self.barrier()
        self.assertFalse(peer.transforms)
        await self.local(stale)
        first = self.tick
        for dt, count in ((.004, 1), (.99, 1), (1.01, 2), (1.99, 2), (2.02, 3)):
            self.tick = first + dt
            await peer.raw.send(peer.raw.movement(*stale, speed=0))
            await self.barrier()
            self.assertEqual(peer.transforms, [(p.actor.body.position, p.actor.body.yaw)] * count)
        await self.send(*MAIN[6530][1:])
        self.assertIsNone(p.travel._recovery)

    async def test_dummy_roll_slide_and_exact_returning_dash(self):
        peer, p = await self.hero(17, 7849)
        room = await self.enter_room()
        mob, = room.monsters.values()
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        await self.anchor(8697)
        await self.roll(8743, 8747)
        for n in range(8752, 8757):
            await self.pose(n)
        await self.end(peer, p, 400)
        self.at(8777)
        await self.cast(peer, p, 420, mob.entity.wire_id)
        for n in (8784, 8785, 8788, 8789):
            await self.pose(n)
        self.assertLess(p.travel.skill.deviation(p.actor.body.position), 1e-5)
        self.clean(battle=True)
