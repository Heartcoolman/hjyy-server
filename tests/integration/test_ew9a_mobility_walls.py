"""Route 1.2 (20261231), TW 63.1.1.79. Loopback with disposable SQLite only."""
from dataclasses import replace
import math

from hjyy.protocol.entity_id import new_id
from hjyy.services import actions, airwalls, movement
from tests.integration import test_ew8b_portal51_deck_nav48 as deck
from tests.integration import test_route1_phone_20261230_replay as phone
from tests.integration.lv129_support import Loopback
from tests.unit.test_ew9a_mobility_walls import (DECK, DUMMY, DUMMY_YAW, END, HARBOR, HIGH,
                                               STAND, TAIL, TURN, crossing)


class Motion(Loopback):
    hero = phone.PhoneReplay.hero
    enter_room = phone.PhoneReplay.enter_room
    clock = phone.PhoneReplay.clock
    pause_ticks = phone.PhoneReplay.pause_ticks
    send = phone.PhoneReplay.send
    barrier = phone.PhoneReplay.barrier
    cast = phone.PhoneReplay.cast
    end = phone.PhoneReplay.end
    clean = phone.PhoneReplay.clean
    records = phone.PhoneReplay.records

    async def test_p10401_p10453_paid_roll_into_locked_skill(self):
        peer, player = await self.hero(17, 7849)
        room = await self.enter_room()
        mob, = room.monsters.values()
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        await self.clock()
        await self.move_to(player, DUMMY[0][1])
        self.tick = DUMMY[0][0]
        await self.send(DUMMY[0][1], -.7253084182739258)
        self.tick = 647.6205
        await self.cast(peer, player, 400)
        self.tick = 647.6206
        await peer.call(actions.ROLL_COST)
        await self.barrier()
        self.assertTrue(player.travel.roll.paid)
        for i, (when, point) in enumerate(DUMMY[1:], 1):
            if i == 2:
                self.tick = 647.6590
                await peer.call(actions.GROUND, 0)
                await self.barrier()
            if i == 5:
                self.tick = 647.8185
                await peer.call(actions.GROUND, 1)
                await self.barrier()
            self.tick = when
            await self.send(point, DUMMY_YAW)
        self.assertEqual(player.travel.roll.origin, DUMMY[1][1])
        self.assertAlmostEqual(player.travel.roll.heading, DUMMY_YAW, places=4)
        self.tick = 648.9575
        await self.end(peer, player, 400)
        self.tick = 648.9622
        await self.cast(peer, player, 420, mob.entity.wire_id)
        for when in (648.9636, 649.0003):
            self.tick = when
            await self.send(DUMMY[-1][1], DUMMY_YAW)
        self.assertEqual(player.travel.skill.used, 0.)
        self.clean(battle=True)

    async def test_p9294_p9310_standing_contact_then_new_charge(self):
        peer, player = self.peer, self.p = await self.new_peer(0, school=3)
        await self.arrive(peer, player, 17)
        await self.clock()
        await self.move_to(player, HIGH)
        self.tick = 487.6664
        yaw = .2517632842063904
        await self.send(HIGH, yaw)
        self.tick = 487.74957
        await peer.call(actions.JUMP, 305, list(HIGH), HIGH[1])
        await self.barrier()
        self.assertTrue(player.air.active)
        for self.tick, point in STAND:
            await self.send(point, yaw)
        self.tick = 488.188344
        await peer.call(actions.JUMP, 2081, list(STAND[-1][1]), HIGH[1])
        await self.barrier()
        self.assertFalse(player.air.active)
        self.assertEqual(player.actor.body.position, HIGH)
        jp = peer.props['jump']['JP']
        self.tick = 488.2682
        await peer.call(actions.JUMP, 305, list(HIGH), HIGH[1])
        await self.barrier()
        self.assertTrue(player.air.active)
        self.assertLess(peer.props['jump']['JP'], jp)
        self.assertFalse([r for r in self.records('protocol') if r['event'] == 'action_rejected'])
        self.clean()

    async def test_live_world_wall_overrides_clear_without_affecting_another_room(self):
        _, player = await self.hero(17, 7849)
        await self.clock()
        book = airwalls.ledger(self.world)
        key = player.actor.body.spaceno, player.space_id
        gate = airwalls.initial(key[0])[0]
        serial = gate['serial_id']
        a, b = crossing(gate)
        await self.move_to(player, a)
        self.tick = 1.
        await self.send(a)
        book.set_active(key, (gate,))
        self.assertTrue(movement.blocked_segment(player, a, b))
        book.remove((key[0], new_id()), (serial,))
        self.assertTrue(movement.blocked_segment(player, a, b))
        book.remove(key, (serial,))
        self.tick = 1.1
        await self.send(b)
        book.clear(key)
        self.assertEqual(movement._active_walls(player), airwalls.initial(key[0]))
        self.assertTrue(movement.blocked_segment(player, b, a))
        self.clean()


class Ship(Loopback):
    harbor = deck.Replay.harbor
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
    prepare = deck.Replay.prepare
    frames = deck.Replay.frames

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    async def test_p14447_p14461_backstep_spends_the_clip_once(self):
        inst = await self.harbor()
        await self.pause_ticks(self.role)
        self.gameplay_time()
        async with self.role.lock:
            target = inst.flow._station(self.world, inst, 70)
            await self.world.transform_locked(self.role, HARBOR, 3.1122443675994873,
                                              source='integration')
            await self.world.flush_owner(self.role)
        self.at(887.195)
        await self.pose(HARBOR, 3.1122443675994873)
        self.at(1007.941)
        await self.cast(self.peer, self.role, 407, target.entity.wire_id)
        for stamp, point in ((1014.162, TURN), (1050.474, TURN),
                             (1608.421, (155.65863037109375, -220.2645263671875, 406.2397766113281)),
                             (1686.877, END), (1726.274, END)):
            self.at(stamp)
            await self.pose(point, 3.0392003059387207)
            self.assertEqual(self.role.actor.body.position, point)
        skill = self.role.travel.skill
        self.assertEqual(skill.origin, TURN)
        self.assertAlmostEqual(skill.used, skill.distance, places=4)
        self.clean(combat=True)

    async def test_p2782_regular_echo_does_not_publish_or_purchase_height(self):
        self.yaw = 1.5566941499710083
        trace = {
            2732: (505.126418, (-51.67339324951172, -4.406644821166992, 48.407859802246094)),
            2742: (507.29096, None), 2743: (507.291131, None),
            2746: (507.302572, (-51.15177917480469, -4.398830413818359, 48.418609619140625)),
            2747: (507.421551, (-49.89984893798828, -1.882805347442627, 48.45970153808594)),
            2748: (507.542114, (-48.17963790893555, .16119708120822906, 48.513397216796875)),
            2749: (507.660614, (-46.73813247680664, 1.316800832748413, 48.55836868286133)),
            2751: (507.785727, DECK), 2761: (509.068914, None), 2762: (509.069105, None),
            2763: (509.069265, None), 2770: (509.887398, None), 2774: (509.922134, None),
            2779: (509.926046, None), 2780: (509.928574, None), 2781: (509.961808, None),
            2782: (510.120346, TAIL),
            2785: (510.239769, (-45.355594635009766, 1.8450767993927002, 48.601497650146484)),
        }
        await self.prepare(6, 15248, trace, 2732, yaw=self.yaw)
        await self.lesson(91, 199, 200)
        await self.local(2742)
        jump = await self.jump(2743, self.tw.get('guider_task', 200)['special_list'][:3])
        await self.frames(2746, 2751)
        await self.lesson(133, 317, 317)
        await self.local(2761, jump.last)
        await self.local(2762)
        self.stamp(2763)
        await self.cast(self.peer, self.role, 6201)
        self.stamp(2770)
        await self.cast(self.peer, self.role, 6202, error=True)
        await self.ended(2774, 6201, unmatched=True)
        # Reconstruct the missing STOP and fast echoes from P2782.
        await self.local(2779, TAIL)
        travel = self.role.travel
        before = travel.updated, travel.remaining
        for line in (2780, 2781, 2782):
            self.stamp(line)
            if line == 2782:
                async with self.role.lock:
                    combat = self.role.combat
                    combat._expire_cast(self.role, combat.cast.expiry)
            await self.pose(TAIL, self.yaw)
            self.assertEqual(self.role.actor.body.position, DECK)
            self.assertEqual((travel.updated, travel.remaining), before)
        drops = [r for r in self.records('protocol') if r['event'] == 'air_skill_tail_discarded']
        self.assertEqual(len(drops), 3)
        self.assertEqual(drops[-1]['tail_reason'], 'expired')
        await self.frames(2785, 2785)
        self.clean(combat=True)

    async def test_p2169_p2180_only_discard_exact_stop_then_reject_remote_pose(self):
        self.yaw = -2.6541671752929688
        origin = (87.22000122070312, -7.833151340484619, 82.45999908447266)
        trace = {2147: (233.716833, origin)}
        await self.prepare(6, 50606, trace, 2147, yaw=self.yaw)
        # STOP and first echo aren't logged. Even an identical second input
        # must fail ordinary validation at these measured 484 and 303 m points.
        for line, stamps, point in (
            (2165, (251.667691, 251.668186, 251.69955, 251.699801, 251.730952, 251.749428),
             (455.42572021484375, -30.27680206298828, 396.224365234375)),
            (2176, (255.323299, 255.323567, 255.350623, 255.350917, 255.362225, 255.420246),
             (-215.4926300048828, -30.38297462463379, 83.1941146850586))):
            trace.update({line+i: (stamp, None) for i, stamp in enumerate(stamps)})
            for i in (0, 2):
                await self.local(line+i)
                await self.local(line+i+1, point)
            self.stamp(line+4)
            await self.pose(point, self.yaw)
            self.stamp(line+5)
            await self.pose(point, self.yaw)
            self.assertEqual(self.role.actor.body.position, origin)
            self.assertGreater(math.dist(origin, point), 300)
            self.at(self.exact+40)
            await self.pose(origin, self.yaw)
        records = self.records('protocol')
        self.assertEqual(sum(r['event'] == 'local_stop_discarded' for r in records), 2)
        failures = [r for r in records if r['event'] == 'rejected_move']
        self.assertEqual(len(failures), 2)
        for failure in failures:
            self.assertEqual(failure['reason'], 'distance_limit')
            self.assertEqual(failure['tail_source'], 'local')
            self.assertTrue(failure['tail_consumed'])
            self.assertEqual(failure['tail_error'], 0.)
