"""TW 63.1.1.79. Offline loopback replay of 2026-12-30 phone samples.

P numbers are protocol ledger lines. Times are relative server milliseconds.
Only poses, headings and timing are transcribed. Rejected packets lack yaw,
so use the last checked facing or the direction of travel. Old corrections
split independent attempts and are never replayed as player movement.
"""
import math
import time
from types import SimpleNamespace
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import actions, combat, movement, mounts, qinggong, runtime, story_navigation
from tests.integration import test_dungeon_coop as coop, test_engine_e2_combat as live
from tests.integration import test_wave6a_mounts_safety as safety
from tests.integration.lv129_support import Loopback
from tests.movement_clock import movement_clock
from tests.simulator.protocol import game_frame


# Both faces of the former rigidbody_box_14 interval. Each starts at
# the last checked pose before that attempt. Includes the downstream
# distance rejections caused by the first collision.
RIDES = (
    (6861, 6862, 6865, 6870, 6871, 6875, 6878, 6879),
    (6883, 6884, 6887, 6888, 6891, 6892, 6895, 6896),
    (6901, 6902, 6905, 6909),
    (6912, 6913),
    (7099, 7100, 7103, 7104, 7107, 7110, 7111),
    (7119, 7120, 7123, 7124, 7127, 7130, 7132),
    (7138, 7141, 7144, 7145, 7148, 7149, 7152, 7153),
    (7159, 7162, 7165, 7166, 7169, 7170, 7173, 7174),
    (7182, 7183, 7186, 7189, 7190, 7193, 7194),
    (7203, 7204, 7207, 7210, 7213, 7214, 7217, 7218),
    (7227, 7228, 7233, 7236, 7240),
    (7245, 7246),
)

# P -> relative milliseconds, float32 XYZ.
P = {
    6861: (0.0, (-849.5504760742188, -2.087740898132324, -80.46064758300781)),
    6862: (231.364, (-849.5350952148438, -2.0877411365509033, -83.09580993652344)),
    6865: (585.406, (-849.52392578125, -2.0877413749694824, -85.73097229003906)),
    6870: (716.963, (-849.5169677734375, -2.0877416133880615, -88.36613464355469)),
    6871: (938.892, (-849.510009765625, -2.0877416133880615, -91.00129699707031)),
    6875: (1211.499, (-849.5030517578125, -2.0877418518066406, -93.63645935058594)),
    6878: (1406.39, (-849.49609375, -2.0877418518066406, -96.27162170410156)),
    6879: (1660.579, (-849.4712524414062, -2.0877420902252197, -98.90666198730469)),
    6883: (1928.213, (-849.5504760742188, -2.087740898132324, -80.46064758300781)),
    6884: (2127.708, (-849.5285034179688, -2.0877413749694824, -83.09571838378906)),
    6887: (2371.407, (-849.5065307617188, -2.0877413749694824, -85.73078918457031)),
    6888: (2601.517, (-849.4845581054688, -2.0877416133880615, -88.36585998535156)),
    6891: (2842.303, (-849.4625854492188, -2.0877416133880615, -91.00093078613281)),
    6892: (3079.864, (-849.4406127929688, -2.0877418518066406, -93.63600158691406)),
    6895: (3311.909, (-849.4186401367188, -2.0877418518066406, -96.27107238769531)),
    6896: (3546.604, (-849.3966674804688, -2.0877420902252197, -98.90614318847656)),
    6900: (3786.396, (-849.5504760742188, -2.0524075031280518, -80.46064758300781)),
    6901: (4034.75, (-849.5431518554688, -2.087740898132324, -81.33900451660156)),
    6902: (4264.088, (-849.5211791992188, -2.0877413749694824, -83.97407531738281)),
    6905: (4503.444, (-849.4992065429688, -2.0877413749694824, -86.60914611816406)),
    6909: (4747.156, (-849.4114379882812, -2.0877413749694824, -89.21802520751953)),
    6912: (5000.024, (-849.5328369140625, -2.087740898132324, -82.2014389038086)),
    6913: (5203.385, (-849.449951171875, -2.0877411365509033, -84.82506561279297)),
    7099: (18275.123, (-850.3822631835938, -4.945878982543945, -126.40257263183594)),
    7100: (18520.542, (-850.1211547851562, -4.960657119750977, -123.78036499023438)),
    7103: (18733.631, (-849.8600463867188, -4.931103706359863, -121.15815734863281)),
    7104: (18980.928, (-849.5989379882812, -3.4746031761169434, -118.53594970703125)),
    7107: (19238.816, (-849.3842163085938, -2.6691408157348633, -115.91152954101562)),
    7110: (19445.896, (-849.3999633789062, -2.6691408157348633, -113.27635955810547)),
    7111: (19690.052, (-849.4157104492188, -2.6691408157348633, -110.64119720458984)),
    7119: (20001.193, (-850.3683471679688, -4.979425430297852, -125.96359252929688)),
    7120: (20258.231, (-850.2848510742188, -4.960657119750977, -123.3297119140625)),
    7123: (20483.017, (-850.2013549804688, -4.805121421813965, -120.69583129882812)),
    7124: (20710.938, (-850.1178588867188, -3.2749977111816406, -118.06195068359375)),
    7127: (20974.732, (-850.0343627929688, -2.6691408157348633, -115.42807006835938)),
    7130: (21179.671, (-849.9508666992188, -2.6691408157348633, -112.794189453125)),
    7132: (21431.273, (-849.8671264648438, -2.6691408157348633, -110.16030883789062)),
    7138: (21676.215, (-850.3683471679688, -4.8612165451049805, -125.96359252929688)),
    7141: (21903.907, (-850.3265991210938, -4.960657119750977, -124.64665222167969)),
    7144: (22131.296, (-850.2431030273438, -4.9216461181640625, -122.01277160644531)),
    7145: (22396.816, (-850.1596069335938, -4.036336898803711, -119.37889099121094)),
    7148: (22615.548, (-850.0761108398438, -2.558472156524658, -116.74501037597656)),
    7149: (22849.272, (-849.9926147460938, -2.6691408157348633, -114.11112976074219)),
    7152: (23089.051, (-849.9090576171875, -2.6691408157348633, -111.47724914550781)),
    7153: (23325.587, (-849.8251342773438, -2.669140577316284, -108.84336853027344)),
    7159: (23554.678, (-850.3683471679688, -4.859372615814209, -125.96359252929688)),
    7162: (23801.312, (-850.3265991210938, -4.960657119750977, -124.64665222167969)),
    7165: (24039.098, (-850.2431030273438, -4.9216461181640625, -122.01277160644531)),
    7166: (24269.436, (-850.1596069335938, -4.036336898803711, -119.37889099121094)),
    7169: (24507.394, (-850.0761108398438, -2.558472156524658, -116.74501037597656)),
    7170: (24760.727, (-849.9926147460938, -2.6691408157348633, -114.11112976074219)),
    7173: (24988.109, (-849.9090576171875, -2.6691408157348633, -111.47724914550781)),
    7174: (25231.627, (-849.8251342773438, -2.669140577316284, -108.84336853027344)),
    7182: (25461.011, (-850.3683471679688, -4.924160957336426, -125.96359252929688)),
    7183: (25683.745, (-850.3126831054688, -4.960657119750977, -124.20767211914062)),
    7186: (25934.472, (-850.2291870117188, -4.91236686706543, -121.57378387451172)),
    7189: (26160.017, (-850.1456909179688, -3.85906720161438, -118.93991088867188)),
    7190: (26399.661, (-850.0621948242188, -2.6691408157348633, -116.3060302734375)),
    7193: (26646.217, (-849.9786987304688, -2.6691408157348633, -113.67214965820312)),
    7194: (26902.379, (-849.8950805664062, -2.6691408157348633, -111.03826904296875)),
    7203: (27167.99, (-850.3683471679688, -4.979425430297852, -125.96359252929688)),
    7204: (27192.758, (-850.3544311523438, -4.968310356140137, -125.52461242675781)),
    7207: (27445.386, (-850.2709350585938, -4.960657119750977, -122.89073181152344)),
    7210: (27724.859, (-850.1874389648438, -4.597928524017334, -120.25685119628906)),
    7213: (27936.64, (-850.1039428710938, -2.9130115509033203, -117.62297058105469)),
    7214: (28154.702, (-850.0204467773438, -2.6691408157348633, -114.98908996582031)),
    7217: (28385.952, (-849.9369506835938, -2.6691408157348633, -112.35520935058594)),
    7218: (28648.78, (-849.8531494140625, -2.669140577316284, -109.72132873535156)),
    7227: (28887.344, (-850.3683471679688, -4.979425430297852, -125.96359252929688)),
    7228: (28923.937, (-850.3544311523438, -4.968310356140137, -125.52461242675781)),
    7233: (29189.621, (-850.2709350585938, -4.960657119750977, -122.89073181152344)),
    7236: (29414.522, (-850.1874389648438, -4.597928524017334, -120.25685119628906)),
    7240: (29660.15, (-850.1853637695312, -2.8852620124816895, -117.81652069091797)),
    7245: (29871.592, (-850.354248046875, -4.96071195602417, -123.36711883544922)),
    7246: (30122.512, (-850.4503173828125, -4.659016132354736, -120.7627182006836)),
    7292: (30933.776, (-850.4873657226562, -4.986072063446045, -122.08710479736328)),
    7310: (31577.92, None),  # start_local_move
    7311: (31579.113, None),  # combat_skill_begin
    7314: (31598.422, None),  # rpc_server_jump_cost_by_roll
    7320: (31608.607, (-850.5390625, -4.931103706359863, -121.3496322631836)),
    7321: (31653.788, (-850.70849609375, -3.1524696350097656, -118.15483856201172)),
    7322: (31732.154, (-850.9334106445312, -2.669140577316284, -113.91262817382812)),
    7325: (31828.79, (-850.970947265625, -2.669140577316284, -113.20421600341797)),
    7326: (31858.494, (-850.970947265625, -2.669140577316284, -113.20421600341797)),
    7327: (32051.614, None),  # rpc_combat_skill_end
    7332: (32082.03, (-850.9707641601562, -2.669140577316284, -113.1468276977539)),
    7513: (36177.572, (-845.5305786132812, -3.5029380321502686, -72.05067443847656)),
    7529: (36740.111, None),  # start_local_move
    7530: (36740.657, None),  # combat_skill_begin
    7533: (36756.597, None),  # rpc_server_jump_cost_by_roll
    7539: (36761.82, (-844.2709350585938, -3.784853219985962, -62.13032531738281)),
    7544: (36901.261, (-843.1151123046875, -3.784852981567383, -53.0692024230957)),
    7697: (68521.003, (-68.07857513427734, -10.785003662109375, 280.69000244140625)),
    7700: (68770.737, (-65.80683135986328, -10.597858428955078, 279.4171447753906)),
    7707: (69024.461, (-66.5961685180664, -10.444478034973145, 279.80682373046875)),
    7714: (69232.647, (-66.4413833618164, -10.429007530212402, 280.1315002441406)),
    7721: (69459.881, (-63.85512161254883, -10.432470321655273, 279.8141784667969)),
    7849: (88957.435, (132.4867401123047, 33.93117141723633, 64.21308135986328)),
    7867: (90607.774, (132.46731567382812, 33.931175231933594, 64.13285827636719)),
    7870: (90843.334, (131.1896209716797, 33.931175231933594, 62.78404998779297)),
    8059: (101857.085, (125.50752258300781, 33.93116760253906, 64.03300476074219)),
    8060: (101936.52, None),  # combat_skill_begin
    8066: (101967.531, (126.40560913085938, 33.93117141723633, 63.992671966552734)),
    8069: (102074.616, (126.70494842529297, 33.93117141723633, 63.97922897338867)),
    8070: (102132.115, (126.77119445800781, 33.93117141723633, 63.976253509521484)),
    8073: (102163.36, (126.77119445800781, 33.93117141723633, 63.976253509521484)),
    8076: (102648.557, (124.83012390136719, 33.93117141723633, 64.06343078613281)),
    8077: (102648.625, None),  # rpc_combat_skill_end
    8079: (102648.89, None),  # combat_skill_begin
    8082: (102803.708, None),  # rpc_combat_skill_end
    8086: (102805.753, None),  # combat_skill_begin
    8089: (102814.669, None),  # rpc_server_jump_cost_by_roll
    8095: (102821.618, (119.33975982666016, 33.93117141723633, 64.46218872070312)),
    8098: (102874.332, (118.61505126953125, 33.93116760253906, 66.5533218383789)),
    8099: (102945.036, (117.79539489746094, 33.93115997314453, 69.9986801147461)),
    8100: (103023.208, (117.79489135742188, 33.931156158447266, 70.62913513183594)),
    8103: (103085.128, (117.79489135742188, 33.931156158447266, 70.62913513183594)),
    8108: (103267.68, None),  # rpc_combat_skill_end
    8129: (106881.203, None),  # combat_skill_begin
    8142: (107587.19, (130.9600067138672, 33.93119812011719, 63.78810119628906)),
    8143: (107615.297, (130.9600067138672, 33.931175231933594, 63.78810119628906)),
    8144: (108056.883, None),  # rpc_combat_skill_end
    8430: (125357.246, (129.13450622558594, 33.93117141723633, 65.91648864746094)),
    8449: (126440.489, (129.034912109375, 33.93117141723633, 65.9559555053711)),
    8452: (126655.929, (128.34469604492188, 33.93117141723633, 66.31568145751953)),
    9050: (156790.616, (132.00726318359375, 33.931175231933594, 66.68531036376953)),
    9060: (157049.524, None),  # combat_skill_begin
    9063: (157054.193, None),  # rpc_server_jump_cost_by_roll
    9069: (157058.59, (134.05667114257812, 33.931175231933594, 71.94487762451172)),
    9100: (161099.498, None),  # combat_skill_begin
    9103: (161116.23, None),  # rpc_server_jump_cost_by_roll
    9109: (161125.315, (135.77711486816406, 34.21867370605469, 73.1551513671875)),
    9149: (162500.426, None),  # combat_skill_begin
    9152: (162520.005, None),  # rpc_server_jump_cost_by_roll
    9158: (162529.574, (129.27618408203125, 33.93117141723633, 74.841064453125)),
    9216: (166591.988, None),  # combat_skill_begin
    9219: (166607.872, None),  # rpc_server_jump_cost_by_roll
    9225: (166616.732, (126.36619567871094, 33.93116760253906, 69.13450622558594)),
    9375: (172758.653, (125.8134994506836, 33.93117141723633, 66.96372985839844)),
    9397: (174529.787, None),  # combat_skill_begin
    9400: (174549.624, None),  # rpc_server_jump_cost_by_roll
    9406: (174559.281, (121.3405532836914, 33.9311637878418, 69.8057861328125)),
}


class PhoneReplay(Loopback):
    records = live.Realtime.records
    cast = live.Realtime.cast
    end = live.Realtime.end
    pause_ticks = live.Realtime.pause_ticks
    event = safety.MountSafety.event
    ride = safety.MountSafety.ride

    async def hero(self, scene, line, *, mounted=False):
        for name in ('sync_by_id', 'rpc_sync', 'rpc_client_jump_on_syn_info', 'rpc_dummy_stat_start'):
            coop.IDX_MAP[calculate_rpc_index(name)] = name
        peer, p = self.peer, self.p = await self.new_peer(0, school=4, level=89)
        await self.arrive(peer, p, scene, P[line][1])
        peer.take('on_teleport_in')
        await peer.call('rpc_run_set_mode', 1)
        await peer.wait_for(lambda: peer.props['move_data']['run_mode'] == 1)
        if mounted:
            # The ledger records a 5.49 m half-second bucket, not the mount
            # model. Select an available TW horse with that exact rate.
            no = next(n for n, row in self.tw.rows['ride_data'].items()
                      if row.get('speedup') == .22 and mounts.ride_available(self.tw, n))
            await self.edit(p, lambda s: s['mounts_data']['has_mounts'].update({no: -1}))
            await self.ride(peer, no)
            self.assertAlmostEqual(peer.props['move_data']['speed'], 10.98, places=4)
        return peer, p

    async def clock(self):
        await self.pause_ticks(self.p)
        self.tick = 0.
        mono, wall = time.monotonic() + 1., time.time()
        clock = SimpleNamespace(monotonic=lambda: mono + self.tick, time=lambda: wall + self.tick)
        self.enterContext(movement_clock(clock, combat, movement, runtime, qinggong, mounts, story_navigation))
        handler = self.routes.by_name['combat_skill_begin'].handler
        self.enterContext(patch.dict(handler.__globals__, time=clock))

    async def barrier(self):
        await self.peer.call('time_sync', self.tick)
        await self.peer.wait_rpc('client_sync', lambda a: a[0] == 900001 and a[1]['s'] == self.tick)

    def at(self, line):
        self.tick = self.start_time + (P[line][0] - self.start_ms) / 1000

    async def reset(self, line, yaw=0.):
        self.tick += 1.
        await self.move_to(self.p, P[line][1])
        await self.barrier()
        self.peer.transforms.clear()
        self.start_time, self.start_ms = self.tick + 1., P[line][0]
        await self.pose(line, yaw)

    async def pose(self, line, yaw=None):
        self.at(line)
        xyz = P[line][1]
        if yaw is None:
            x, _, z = self.p.actor.body.position
            yaw = math.atan2(xyz[0]-x, xyz[2]-z)
        await self.send(xyz, yaw, line)

    async def send(self, xyz, yaw=0., line=None):
        info = pb.PositionInfo(pos=pb.Position(x=xyz[0], y=xyz[1], z=xyz[2]),
                               dir=pb.Direction(yaw=yaw), stamp=int(self.tick*1000), sextra=b'')
        msg = pb.ForwardPosInfo(entityid=self.peer.raw.entity.id, pos=info)
        count = self.p.session.move_count
        await self.peer.raw.send(game_frame(7, msg))
        await self.barrier()
        self.assertEqual(self.p.session.move_count, count + 1, (line, self.records('protocol')[-5:]))
        self.assertLess(math.dist(self.p.actor.body.position, xyz), .0001, line)

    def clean(self, *, battle=False):
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        if battle:
            timings = [r for r in self.records('protocol') if r['event'] == 'combat_timing']
            self.assertTrue(timings)
            self.assertTrue(all(r['commit_ms'] == 0 for r in timings))

    async def test_jinling_mounted_both_directions_all_attempts(self):
        await self.hero(7, 6861, mounted=True)
        await self.clock()
        for run in RIDES:
            anchor = 7119 if run[0] in (7138, 7159, 7182, 7245) else run[0]
            await self.reset(anchor)
            for n in run:
                if n != anchor:
                    await self.pose(n)
            self.assertTrue(self.peer.props['mount']['is_riding'])
        self.clean()

    async def test_stationary_adjustments_rock_edge_and_vertical_guard(self):
        peer, p = await self.hero(7, 6861, mounted=True)
        await self.clock()
        for origin, samples in ((6861, (6900,)), (7119, (7138, 7159, 7182))):
            await self.reset(origin)
            for n in samples:
                await self.pose(n)
        await self.arrive(peer, p, 17, P[7697][1])
        await self.reset(7697)
        for n in (7700, 7707, 7714, 7721):
            await self.pose(n)
        self.clean()
        x, y, z = p.actor.body.position
        anchor = p.travel._ground_anchor
        bound = anchor[1] + movement.GROUND_CLEARANCE + movement.GROUND_GRADE * math.dist(anchor[::2], (x, z))
        for i in range(1, 60):
            self.tick += .1
            await peer.raw.send(peer.raw.movement(x, y + i*.05, z, speed=0))
            await self.barrier()
            if self.server.counters['rejected_moves']:
                break
        self.assertGreater(i, 2)
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        self.assertLessEqual(p.actor.body.position[1], bound)
        self.assertAlmostEqual(p.actor.body.position[1], y + (i-1)*.05, places=4)
        self.assertGreater(y + i*.05, bound)
        self.assertEqual(self.server.counters['position_corrections'], 1)

    async def roll(self, start, cost):
        self.at(start)
        await self.cast(self.peer, self.p, 400)
        self.at(cost)
        await self.peer.call(actions.ROLL_COST)
        await self.barrier()
        self.assertTrue(self.p.travel.roll.paid, (start, self.records('protocol')[-6:]))

    async def local(self, point=None):
        if point is None:
            await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        else:
            await self.keyword_call(self.peer, 'stop_local_move', pos=list(point), b=True)
        await self.barrier()

    async def test_coalesced_roll_first_reports_slope_and_tail(self):
        await self.hero(7, 7292)
        await self.clock()
        await self.reset(7292)
        self.at(7310)
        await self.local()
        await self.roll(7311, 7314)
        for n in (7320, 7321, 7322, 7325, 7326):
            await self.pose(n)
        self.assertGreater(P[7321][1][1] - P[7320][1][1], .5)
        self.at(7327)
        await self.end(self.peer, self.p, 400)
        await self.local(P[7332][1])
        await self.pose(7332)
        # P7539 is 10.000001 m from P7513 (float32). Replay it as
        # the first reported sample, excluding the prior correction loop.
        await self.reset(7513)
        self.at(7529)
        await self.local()
        await self.roll(7530, 7533)
        await self.pose(7539)
        self.assertAlmostEqual(self.p.travel.roll.used, 10., places=4)
        await self.end(self.peer, self.p, 400)
        await self.local(P[7539][1])
        self.clean(battle=True)

    async def test_unpaid_and_duplicate_cost_and_circular_motion(self):
        peer, p = await self.hero(7, 7513)
        await self.clock()
        await self.reset(7513)
        await self.cast(peer, p, 400)
        self.tick += .2
        await peer.raw.send(peer.raw.movement(*P[7539][1], speed=0))
        await self.barrier()
        self.assertEqual(self.server.counters['rejected_moves'], 1)
        self.assertEqual(p.actor.body.position, P[7513][1])
        await self.rpc(peer, actions.ROLL_COST, back='rpc_client_jump_on_syn_info')
        paid = self.snapshot(p)['jump']['JP']
        midpoint = tuple((a+b)/2 for a, b in zip(P[7513][1], P[7539][1]))
        yaw = .1262473315000534
        await self.send(midpoint, yaw)
        await peer.call(actions.ROLL_COST)
        await self.barrier()
        self.assertEqual(self.snapshot(p)['jump']['JP'], paid)
        self.assertEqual(self.server.gaps.counts['action', actions.ROLL_COST, 'unmatched_roll'], 1)
        for point in (P[7513][1], P[7544][1]):
            await peer.raw.send(peer.raw.movement(*point, speed=0))
            await self.barrier()
        self.assertEqual(self.server.counters['rejected_moves'], 3)
        self.assertAlmostEqual(p.travel.roll.used, 5., places=4)

    async def enter_room(self):
        peer, p = self.peer, self.p
        await peer.call('apply_enter_space', 811, b'', dict(call_from_client=True, not_has_map_change=True))
        await self.read_event(peer, 'on_teleport_in')
        self.assertTrue(p.pending and p.retained_transfer)
        await peer.call('loading_completed', {})
        await peer.wait_for(lambda: not p.pending)
        self.assertEqual(p.actor.body.spaceno, 811)
        room = self.world.p11_team.dummy.instance_for_player(p)
        return room

    async def test_retained_dummy_twice_then_changed_return_still_checks_arrival(self):
        peer, p = await self.hero(17, 7849)
        self.assertEqual(self.tw.get('scene_info', 811)['no_move_transfer'], 1)
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5
        for attempt, (door, first, second) in enumerate(((7849, 7867, 7870), (8430, 8449, 8452))):
            if attempt:
                await self.move_to(p, P[door][1])
            home = p.actor.body.position
            rejected, corrections = (self.server.counters[k] for k in ('rejected_moves', 'position_corrections'))
            room = await self.enter_room()
            self.assertEqual(p.actor.body.position, home)
            turn = math.remainder(p.actor.body.yaw + math.pi, math.tau)
            facing = pb.ForwardPosInfo(entityid=peer.raw.entity.id, pos=pb.PositionInfo(dir=pb.Direction(yaw=turn)))
            await peer.raw.send(game_frame(7, facing))
            await peer.wait_for(lambda: abs(p.actor.body.yaw-turn) < 1e-5)
            for n in (first, second):
                await peer.raw.send(peer.raw.movement(*P[n][1], yaw=turn, speed=0))
                await peer.wait_for(lambda: math.dist(p.actor.body.position, P[n][1]) < .001)
            self.assertEqual(await self.rpc(peer, 'rpc_dummy_stat_start', 60, 1,
                                            back='rpc_dummy_stat_start'), [0, 60])
            self.assertEqual(room.stat['time_limit'], 60)
            mob, = room.monsters.values()
            await peer.wait_for(lambda: mob.guid in peer.scene_objects)
            await self.cast(peer, p, 401, mob.entity.wire_id)
            await self.end(peer, p, 401)
            self.assertEqual(self.server.counters['rejected_moves'], rejected)
            self.assertEqual(self.server.counters['position_corrections'], corrections)
            await peer.call('apply_quit_space')
            await self.read_event(peer, 'on_teleport_in')
            self.assertEqual(p.actor.body.spaceno, 17)
            self.assertTrue(p.pending and not p.retained_transfer)
            await peer.raw.send(peer.raw.movement(*P[second][1], yaw=p.actor.body.yaw, speed=0))
            await peer.wait_for(lambda: self.server.counters['rejected_moves'] == rejected+1)
            self.assertTrue(p.pending)
            self.assertEqual(p.actor.body.position, home)
            await peer.confirm_arrival()
            self.assertFalse(p.pending)
        self.assertEqual([r['reason'] for r in self.records('protocol') if r['event'] == 'rejected_move'],
                         ['arrival_position', 'arrival_position'])

    async def test_dummy_first_roll_samples_and_combo_to_target(self):
        peer, p = await self.hero(17, 7849)
        room = await self.enter_room()
        mob, = room.monsters.values()
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        await self.clock()
        for anchor, begin, cost, first in ((9050, 9060, 9063, 9069), (9050, 9100, 9103, 9109),
                                            (9050, 9149, 9152, 9158), (9050, 9216, 9219, 9225),
                                            (9375, 9397, 9400, 9406)):
            await self.reset(anchor)
            await self.roll(begin, cost)
            await self.pose(first)
            self.assertGreater(p.travel.roll.used, 5.29)
            await self.end(peer, p, 400)
        # P8059–8144. Omit the intervening non-motion spell. Preserve
        # the original server times and the real dummy as the dash target.
        yaw = 1.6156821250915527
        await self.reset(8059, yaw)
        self.at(8060)
        await self.cast(peer, p, 407, mob.entity.wire_id)
        for n in (8066, 8069, 8070, 8073, 8076):
            await self.pose(n, yaw)
        self.at(8077)
        await self.end(peer, p, 407)
        self.at(8079)
        await self.cast(peer, p, 401)
        self.at(8082)
        await self.end(peer, p, 401)
        await self.roll(8086, 8089)
        for n in (8095, 8098, 8099, 8100, 8103):
            await self.pose(n)
        self.at(8108)
        await self.end(peer, p, 400)
        self.at(8129)
        await self.cast(peer, p, 420, mob.entity.wire_id)
        await self.pose(8142, 2.0500271320343018)
        await self.pose(8143, 2.0500271320343018)
        self.at(8144)
        await self.end(peer, p, 420)
        self.clean(battle=True)

    async def test_dismount_and_deferred_correction_recover_on_stop(self):
        peer, p = await self.hero(7, 6861, mounted=True)
        await self.clock()
        await self.reset(6861)
        db = self.server.db
        with (patch.object(db, 'commit_properties', wraps=db.commit_properties) as write,
              patch.object(db, 'delivered', wraps=db.delivered) as delivered):
            await self.cast(peer, p, 401)
            await peer.wait_for(lambda: not peer.props['mount']['is_riding'])
            await self.end(peer, p, 401)
            self.assertEqual((write.call_count, delivered.call_count), (0, 0))
        self.clean(battle=True)
        await self.local()
        self.assertTrue(p.travel.in_local_move(p.travel.received_at))
        for _ in range(2):
            await peer.raw.send(peer.raw.movement(*P[6879][1], speed=0))
            await self.barrier()
        self.assertEqual(self.server.counters['rejected_moves'], 2)
        self.assertFalse(peer.transforms)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.tick += .1
        await self.local(P[6879][1])
        await self.local(P[6879][1])
        self.assertEqual(peer.transforms, [(p.actor.body.position, p.actor.body.yaw)])
        self.assertEqual(self.server.counters['position_corrections'], 1)
        self.tick += .5
        await self.send(P[6862][1])
        self.assertEqual(self.server.counters['rejected_moves'], 2)
