"""TW 63.1.1.79, server-only draft. Airwall switches, JP cost and shared poses."""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.entities import player_avatar
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import airwalls, movement, p10_scene_rides, p12_pvp_guild_gaps as rooms
from hjyy.services import qinggong, revive
from hjyy.services.combat import Cast
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from tests.unit import test_jinling_air as jinling
from tests.unit.test_school_skills_p1a import _monster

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
HARBOR = (155.96041870117188, -220.2645263671875, 403.2734680175781)
TURN = (155.959228515625, -220.2645263671875, 403.31427001953125)
END = (155.1691131591797, -220.2645263671875, 411.0037841796875)
HIGH = (122.65567016601562, 39.00171661376953, 105.52757263183594)
STAND = (
    (487.784814, (122.65277862548828, 39.00171661376953, 105.51632690429688)),
    (487.865123, (122.64085388183594, 39.00171661376953, 105.46996307373047)),
    (487.904894, (122.64281463623047, 39.00171661376953, 105.47759246826172)),
    (487.944894, (122.64749908447266, 39.00171661376953, 105.49578857421875)),
    (488.064641, (122.65230560302734, 39.00313949584961, 105.53116607666016)),
    (488.104137, (122.65229034423828, 39.003150939941406, 105.53121185302734)),
)
DECK = (-45.355594635009766, 1.940429449081421, 48.601497650146484)
TAIL = (-44.50813293457031, 12.042743682861328, 48.85930252075195)


def crossing(wall):
    x, y, z = wall['barrier_position']
    yaw = wall.get('orientation', 0.)
    span = (wall.get('thickness') or .02)/2 + .1
    return tuple((x+i*math.sin(yaw), y+wall['height']/2, z+i*math.cos(yaw))
                 for i in (-span, span))

class Mobility(unittest.IsolatedAsyncioTestCase):
    jump = jinling.JinlingAir.jump

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        jinling.JinlingAir.setUp(self)
        self.t = self.p.travel
        self.p.space_id = new_id()
        self.p.session.app.codec = IdCodec('base64')
        self.world.app.codec = self.p.session.app.codec

    def move(self, when, pos, yaw=None, *, speed=0.):
        body = self.p.actor.body
        yaw = body.yaw if yaw is None else yaw
        body.position = self.t.check(body.position, pos, yaw, speed, when, player=self.p)
        body.yaw = yaw
        self.p.air.observe(self.p, when)
        return True

    def pose(self, when, point, yaw):
        return self.move(when, point, yaw)

    def anchor(self, scene, when, point, yaw):
        self.home.spaceno, self.home.position, self.home.yaw = scene, point, yaw
        self.move(when, point)

    def cast(self, no, tid, when, *, target=None, yaw=0.):
        row = self.tw.get('skill', f'{no}_1')
        wire = target.entity.wire_id if target else b''
        cast = Cast(row, None, no, tid, self.p.view.epoch, wire, when + 5., yaw=yaw)
        self.p.combat.cast = cast
        self.t.begin_skill(self.tw, self.p, when, target=target)
        return cast

    def end(self, when):
        cast = self.p.combat.cast
        self.p.combat.last_ended = cast.epoch, cast.main, cast.row['id'], cast.tid
        self.t.end_skill(cast, when)
        self.p.combat.cast = None

    def lock(self, placement):
        scene = self.home.spaceno
        row = self.tw.get(f'spaces.s{scene}.monster', placement)
        target = _monster(self.tw, no=row['monster_no'], pos=row['position'], scene=scene)
        self.p.combat.target = target.entity.wire_id
        return self.world.add_monster(target)

    def test_all_eight_gates_are_scoped_by_world_scene_and_raw_instance(self):
        book = airwalls.ledger(self.world)
        other = airwalls.ledger(SimpleNamespace())
        a, b = self.p.space_id, new_id()
        for scene, gates in ((1005, (5, 6, 7, 8)), (4007, (1, 5)), (4001, (1, 5))):
            key = scene, a
            self.assertTrue(book.is_default(scene, key))
            defaults = airwalls.initial(scene)
            self.assertTrue(defaults)
            for n in gates:
                wall = airwalls.scene(scene)[n]
                self.assertTrue(airwalls.blocked_segment(self.world, scene, a, *crossing(wall)))
                book.remove(key, [n])
                self.assertFalse(airwalls.blocked_segment(self.world, scene, a, *crossing(wall)))
            self.assertEqual(book.resolve(scene, key),
                             tuple(w for w in defaults if w['serial_id'] not in gates))
            self.assertEqual(other.resolve(scene, key), defaults)
            self.assertEqual(book.resolve(scene, (scene, b)), defaults)
            book.set_active(key, ())
            self.assertFalse(airwalls.blocked_segment(self.world, scene, a, *crossing(defaults[0])))
            book.set_active(key, defaults)
            self.assertFalse(book.is_default(scene, key))
            book.clear(key)
            self.assertTrue(book.is_default(scene, key))

    async def test_jump_debits_jp_and_zero_jp_rejects_jump_without_pullback(self):
        self.anchor(17, 487.6664, HIGH, .2517632842063904)
        p = self.p
        root = lambda: p.actor.properties.snapshot_root('jump', __import__('hjyy.sync.schema', fromlist=['View']).View.OWNER)
        jp0 = root()['JP']
        await self.jump(487.74957, 305)
        self.assertTrue(p.air.active)
        self.assertEqual(p.air.jump_state, 305)
        self.assertLess(root()['JP'], jp0)
        x, y, z = HIGH
        self.move(487.8, (x, y + 1., z))
        self.assertEqual(self.home.position, (x, y + 1., z))

        # Zero stamina rejects a costed jump without forcing a position change.
        self.home.position = (x, y + 1., z)
        with patch.object(qinggong, 'current_jp', return_value=0.0):
            await self.jump(487.9, 401)
        self.assertEqual(p.air.jump_state, 305)
        self.assertEqual(self.home.position, (x, y + 1., z))

    def test_local_move_and_positions_are_not_gated_by_skill_budget(self):
        self.anchor(811, *DUMMY[0], -.7253084182739258)
        self.local_pair(True)
        self.cast(400, 1, 647.6205)
        for when, point in DUMMY[1:]:
            self.pose(when, point, DUMMY_YAW)
            self.assertEqual(self.home.position, point)
        self.local_pair(False)
        self.assertFalse(self.t.local_moving)
        self.end(650.)
        self.assertIsNone(self.t._skill)

    def local_pair(self, start):
        wire = self.world.app.codec.wire(self.p.space_id)
        args = [wire] if start else [list(self.home.position), 1]
        self.t.local_move(self.p, start, args, self.home.position[0])

    async def test_shared_pose_cancels_flight_refreshes_view_and_preserves_revive_protocol(self):
        self.anchor(17, 487.6664, HIGH, .2517632842063904)
        await self.jump(487.74957, 305)
        self.move(*STAND[0])
        p, world = self.p, self.world
        p.view.collection = Mock()
        p.actor.stop_run = Mock()
        p.actor.activity.finish = Mock()
        async with p.lock:
            await player_avatar.apply_local_pose_locked(world, p, HIGH, self.home.yaw, 488.,
                                                        source='landing', notify_self=True)
            self.assertFalse(p.air.active or p.air.jump_state)
            self.assertIs(p.actor.body, self.home)
            p.session.reply.assert_any_await('on_transform_updated', list(HIGH), self.home.yaw)
            p.actor.activity.finish.assert_called_with(cancelled=True)
            for source, (_, point) in zip(('couple_ride', 'ferry'), STAND):
                driver = SimpleNamespace(position=point, yaw=self.home.yaw)
                await p10_scene_rides.follow(world, p, driver, source=source)
                self.assertEqual(p.actor.body.position, point)
                self.assertEqual(self.t.remaining, self.t.limits.burst)
            p.session.reply.reset_mock()
            with patch.object(type(p.combat), 'commit', new=AsyncMock()), patch.object(revive, 'finish'):
                await revive._restore(world, p, 489., 'revive_nearest_place', HIGH,
                                      .2517632842063904, 3., 100, 100)
            self.assertEqual(p.synced[-1], (sync_event('Revive'), dict(pos=list(HIGH), yaw=self.home.yaw)))
            p.session.reply.assert_not_awaited()
            self.assertEqual(p.view.collection.observe.call_count, 4)
            self.assertEqual(p.actor.stop_run.call_count, 4)

    async def test_spectator_tracks_teammate_yaw_even_on_stationary_turn(self):
        self.anchor(811, *DUMMY[0], -.7253084182739258)
        p = self.p
        mate = SimpleNamespace(position=DUMMY[1][1], yaw=DUMMY_YAW)
        other = SimpleNamespace(hp=1, camp=1, player=SimpleNamespace(actor=SimpleNamespace(body=mate)))
        member = SimpleNamespace(hp=0, died=True, camp=1, player=p)
        raw = new_id()
        room = SimpleNamespace(members={raw: other})
        with patch.object(rooms.pvp, '_present', return_value=True):
            async with p.lock:
                reply = await rooms._watch(self.world, room, member, raw, False)
                self.assertEqual(reply, ('on_transform_updated', list(mate.position), mate.yaw))
                self.assertEqual((self.home.position, self.home.yaw), (mate.position, mate.yaw))
                mate.yaw = -.7253084182739258
                await rooms._watch_pose(self.world, member, other)
                self.assertEqual(self.home.yaw, mate.yaw)
                self.assertEqual(self.home.position, mate.position)
