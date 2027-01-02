"""Route 1.2 (20261231), TW 63.1.1.79. Loopback with disposable SQLite only."""
import math

from hjyy.protocol.entity_id import new_id
from hjyy.services import actions, airwalls
from tests.integration import test_route1_phone_20261230_replay as phone
from tests.integration.lv129_support import Loopback

DUMMY = (
    (646.730414, (133.9053497314453, 33.931087493896484, 60.28927230834961)),
    (647.625152, (134.5826416015625, 34.18914031982422, 58.669368743896484)),
    (647.659600, (134.11550903320312, 34.172752380371094, 59.32941818237305)),
    (647.698400, (133.25656127929688, 34.14016342163086, 60.54310989379883)),
    (647.739400, (132.0894775390625, 34.08998489379883, 62.192176818847656)),
    (647.818900, (130.809814453125, 33.946311950683594, 64.00032043457031)),
    (647.859300, (130.809814453125, 33.93117141723633, 64.00032043457031)),
)
DUMMY_YAW = -.615889847278595
HIGH = (122.65567016601562, 39.00171661376953, 105.52757263183594)
STAND = (
    (487.784814, (122.65277862548828, 39.00171661376953, 105.51632690429688)),
    (487.865123, (122.64085388183594, 39.00171661376953, 105.46996307373047)),
    (487.904894, (122.64281463623047, 39.00171661376953, 105.47759246826172)),
    (487.944894, (122.64749908447266, 39.00171661376953, 105.49578857421875)),
    (488.064641, (122.65230560302734, 39.00313949584961, 105.53116607666016)),
    (488.104137, (122.65229034423828, 39.003150939941406, 105.53121185302734)),
)


def crossing(wall):
    x, y, z = wall['barrier_position']
    yaw = wall.get('orientation', 0.)
    span = (wall.get('thickness') or .02) / 2 + .1
    return tuple((x + i * math.sin(yaw), y + wall['height'] / 2, z + i * math.cos(yaw))
                 for i in (-span, span))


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

    async def test_p10401_p10453_paid_roll_into_skill_poses(self):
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
        jp = peer.props['jump']['JP']
        self.tick = 647.6206
        await peer.call(actions.ROLL_COST)
        await self.barrier()
        self.assertLess(peer.props['jump']['JP'], jp)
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
        self.assertEqual(player.actor.body.position, DUMMY[-1][1])
        self.tick = 648.9575
        await self.end(peer, player, 400)
        self.tick = 648.9622
        await self.cast(peer, player, 420, mob.entity.wire_id)
        for when in (648.9636, 649.0003):
            self.tick = when
            await self.send(DUMMY[-1][1], DUMMY_YAW)
        self.assertEqual(player.actor.body.position, DUMMY[-1][1])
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
        await peer.call(actions.JUMP, 2081, list(STAND[-1][1]), STAND[-1][1][1])
        await self.barrier()
        self.assertFalse(player.air.active)
        self.assertEqual(player.actor.body.position, STAND[-1][1])
        jp = peer.props['jump']['JP']
        self.tick = 488.2682
        await peer.call(actions.JUMP, 305, list(STAND[-1][1]), STAND[-1][1][1])
        await self.barrier()
        self.assertTrue(player.air.active)
        self.assertLess(peer.props['jump']['JP'], jp)
        self.assertFalse([r for r in self.records('protocol') if r['event'] == 'action_rejected'])
        self.clean()

    async def test_live_world_wall_overrides_clear_without_affecting_another_room(self):
        _, player = await self.hero(17, 7849)
        await self.clock()
        book = airwalls.ledger(self.world)
        scene, space_id = player.actor.body.spaceno, player.space_id
        key = scene, space_id
        other = (scene, new_id())
        gate = airwalls.initial(scene)[0]
        serial = gate['serial_id']
        a, b = crossing(gate)
        book.set_active(key, (gate,))
        book.set_active(other, (gate,))
        self.assertTrue(airwalls.blocked_segment(self.world, scene, space_id, a, b))
        self.assertTrue(airwalls.blocked_segment(self.world, *other, a, b))
        book.remove(other, (serial,))
        self.assertTrue(airwalls.blocked_segment(self.world, scene, space_id, a, b))
        self.assertFalse(airwalls.blocked_segment(self.world, *other, a, b))
        await self.move_to(player, a)
        self.tick = 1.
        await self.send(a)
        book.remove(key, (serial,))
        self.assertFalse(airwalls.blocked_segment(self.world, scene, space_id, a, b))
        self.tick = 1.1
        await self.send(b)
        book.clear(key)
        self.assertTrue(book.is_default(scene, key))
        self.assertEqual(book.resolve(scene, key), airwalls.initial(scene))
        self.assertTrue(airwalls.blocked_segment(self.world, scene, space_id, b, a))
        self.clean()
