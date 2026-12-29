"""TW 63.1.1.79 server-only draft. EW6.1 Android copy, engine-w61-android-20261230.

(main or pure protocol line, Unix timestamp, exact XYZ). No correction packets
are played as moves. The logs omit STOP arguments and field target IDs.
"""
import math
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import battle_effects, battle_fields, chapter, ground_motion, guides, mounts, movement
from hjyy.services import story_navigation as story
from hjyy.services.combat import Cast
from tests.unit import test_ew6p1_mobility_closing as prior, test_p12_combat_dungeon as harness
from tests.unit.test_magic_fields_p2a import _field_request


def setUpModule():
    harness.setUpModule()


# Each new checked start is an independent retry after the server correction.
BRIDGE = (
    (
        (3496, 1798572852.603938, (359.36956787109375, -118.61962890625, 166.9679718017578)),
        (3497, 1798572852.8444061, (359.3994140625, -118.25128936767578, 169.12770080566406)),
        (3500, 1798572853.045179, (359.4242858886719, -117.98033142089844, 170.92747497558594)),
        (3504, 1798572853.284887, (359.4541320800781, -117.6551742553711, 173.0872039794922)),
        (3507, 1798572853.4862459, (359.47900390625, -117.43510437011719, 174.88697814941406)),
        (3508, 1798572853.725441, (359.50885009765625, -117.22623443603516, 177.0467071533203)),
        (3511, 1798572853.962406, (359.5386962890625, -117.01736450195312, 179.20643615722656)),
        (3513, 1798572854.1645372, (359.5635681152344, -116.90377807617188, 181.00621032714844)),
        (3516, 1798572854.40288, (359.5934143066406, -116.8488540649414, 183.1659393310547)),
        (3517, 1798572854.604108, (359.6181640625, -116.80308532714844, 184.96571350097656)),
    ),
    (
        (3527, 1798572854.8870258, (359.3745422363281, -118.61962890625, 167.3279266357422)),
        (3528, 1798572855.087122, (359.3994140625, -118.25128936767578, 169.12770080566406)),
        (3531, 1798572855.289718, (359.4242858886719, -117.98033142089844, 170.92747497558594)),
        (3532, 1798572855.4903522, (359.44915771484375, -117.70936584472656, 172.7272491455078)),
        (3535, 1798572855.690961, (359.4740295410156, -117.46991729736328, 174.5270233154297)),
        (3536, 1798572855.892572, (359.4989013671875, -117.29586029052734, 176.32679748535156)),
        (3539, 1798572856.093162, (359.5237731933594, -117.1218032836914, 178.12657165527344)),
        (3541, 1798572856.330369, (359.5536193847656, -116.92208862304688, 180.2863006591797)),
        (3544, 1798572856.532212, (359.5784912109375, -116.8763198852539, 182.08607482910156)),
        (3545, 1798572856.7722628, (359.6082763671875, -116.82139587402344, 184.2458038330078)),
    ),
    (
        (3553, 1798572857.014561, (359.3745422363281, -118.61962890625, 167.3279266357422)),
        (3554, 1798572857.216882, (359.3994140625, -118.25128936767578, 169.12770080566406)),
        (3557, 1798572857.455067, (359.42926025390625, -117.92613983154297, 171.2874298095703)),
        (3558, 1798572857.6567192, (359.4541320800781, -117.6551742553711, 173.0872039794922)),
        (3561, 1798572857.8958778, (359.4839782714844, -117.4002914428711, 175.24693298339844)),
        (3562, 1798572858.098181, (359.50885009765625, -117.22623443603516, 177.0467071533203)),
        (3565, 1798572858.298164, (359.5337219238281, -117.05217742919922, 178.8464813232422)),
        (3566, 1798572858.502955, (359.55859375, -116.91293334960938, 180.64625549316406)),
        (3569, 1798572858.705667, (359.5834655761719, -116.8671646118164, 182.44602966308594)),
        (3570, 1798572858.943394, (359.61322021484375, -116.81224060058594, 184.6057586669922)),
    ),
    (
        (3582, 1798572859.1977768, (359.3745422363281, -118.61962890625, 167.3279266357422)),
        (3587, 1798572859.383015, (359.3994140625, -118.25128936767578, 169.12770080566406)),
        (3590, 1798572859.58591, (359.4242858886719, -117.98033142089844, 170.92747497558594)),
        (3594, 1798572859.8205912, (359.4541320800781, -117.6551742553711, 173.0872039794922)),
        (3603, 1798572860.0599449, (359.4839782714844, -117.4002914428711, 175.24693298339844)),
        (3615, 1798572860.269971, (359.50885009765625, -117.22623443603516, 177.0467071533203)),
        (3618, 1798572860.495478, (359.5386962890625, -117.01736450195312, 179.20643615722656)),
        (3619, 1798572860.7321699, (359.56854248046875, -116.89462280273438, 181.3661651611328)),
        (3622, 1798572860.969955, (359.598388671875, -116.83970642089844, 183.52589416503906)),
        (3627, 1798572861.207368, (359.6280517578125, -116.78478240966797, 185.6856231689453)),
    ),
    (
        (3635, 1798572861.449166, (359.3745422363281, -118.61962890625, 167.3279266357422)),
        (3636, 1798572861.6846411, (359.4043884277344, -118.19709777832031, 169.48765563964844)),
        (3639, 1798572861.922693, (359.4342346191406, -117.87194061279297, 171.6473846435547)),
        (3640, 1798572862.1576269, (359.4640808105469, -117.54679107666016, 173.80711364746094)),
        (3644, 1798572862.3581, (359.48895263671875, -117.365478515625, 175.6068878173828)),
        (3645, 1798572862.596208, (359.518798828125, -117.1566162109375, 177.76661682128906)),
        (3648, 1798572862.835053, (359.54864501953125, -116.94774627685547, 179.9263458251953)),
        (3649, 1798572863.073104, (359.5784912109375, -116.8763198852539, 182.08607482910156)),
        (3652, 1798572863.310559, (359.6082763671875, -116.82139587402344, 184.2458038330078)),
        (3653, 1798572863.5485818, (359.637939453125, -116.76808166503906, 186.40553283691406)),
    ),
    (
        (3661, 1798572863.786814, (359.3745422363281, -118.61962890625, 167.3279266357422)),
        (3662, 1798572864.026853, (359.4043884277344, -118.19709777832031, 169.48765563964844)),
        (3665, 1798572864.264212, (359.4342346191406, -117.87194061279297, 171.6473846435547)),
        (3667, 1798572864.49968, (359.4640808105469, -117.54679107666016, 173.80711364746094)),
        (3670, 1798572864.73618, (359.4939270019531, -117.3306655883789, 175.9668426513672)),
        (3671, 1798572864.9719832, (359.5237731933594, -117.1218032836914, 178.12657165527344)),
        (3678, 1798572865.211709, (359.5536193847656, -116.92208862304688, 180.2863006591797)),
        (3679, 1798572865.447917, (359.5834655761719, -116.8671646118164, 182.44602966308594)),
    ),
    (
        (3687, 1798572865.6858182, (359.3745422363281, -118.61962890625, 167.3279266357422)),
        (3688, 1798572865.924845, (359.4043884277344, -118.19709777832031, 169.48765563964844)),
        (3691, 1798572866.127216, (359.42926025390625, -117.92613983154297, 171.2874298095703)),
        (3692, 1798572866.360569, (359.4591064453125, -117.60098266601562, 173.44715881347656)),
        (3696, 1798572866.6046631, (359.48895263671875, -117.365478515625, 175.6068878173828)),
        (3697, 1798572866.83645, (359.518798828125, -117.1566162109375, 177.76661682128906)),
        (3700, 1798572867.074848, (359.54864501953125, -116.94774627685547, 179.9263458251953)),
        (3701, 1798572867.312168, (359.5784912109375, -116.8763198852539, 182.08607482910156)),
        (3704, 1798572867.551172, (359.6082763671875, -116.82139587402344, 184.2458038330078)),
        (3705, 1798572867.7886589, (359.637939453125, -116.76808166503906, 186.40553283691406)),
    ),
    (
        (3713, 1798572868.026252, (359.3745422363281, -118.61962890625, 167.3279266357422)),
        (3714, 1798572868.263447, (359.4043884277344, -118.19709777832031, 169.48765563964844)),
        (3717, 1798572868.502217, (359.4342346191406, -117.87194061279297, 171.6473846435547)),
        (3718, 1798572868.737754, (359.4640808105469, -117.54679107666016, 173.80711364746094)),
        (3721, 1798572868.939348, (359.48895263671875, -117.365478515625, 175.6068878173828)),
        (3722, 1798572869.1752949, (359.518798828125, -117.1566162109375, 177.76661682128906)),
        (3725, 1798572869.376807, (359.5436706542969, -116.98255920410156, 179.56639099121094)),
        (3726, 1798572869.613096, (359.5735168457031, -116.8854751586914, 181.7261199951172)),
        (3730, 1798572869.815337, (359.598388671875, -116.83970642089844, 183.52589416503906)),
        (3731, 1798572870.050254, (359.6280517578125, -116.78478240966797, 185.6856231689453)),
    ),
    (
        (3739, 1798572870.287934, (359.3745422363281, -118.61962890625, 167.3279266357422)),
        (3740, 1798572870.526109, (359.4043884277344, -118.19709777832031, 169.48765563964844)),
        (3743, 1798572870.7641752, (359.4342346191406, -117.87194061279297, 171.6473846435547)),
        (3744, 1798572870.9980092, (359.4640808105469, -117.54679107666016, 173.80711364746094)),
        (3747, 1798572871.238397, (359.4939270019531, -117.3306655883789, 175.9668426513672)),
        (3748, 1798572871.4755762, (359.5237731933594, -117.1218032836914, 178.12657165527344)),
        (3755, 1798572871.7137768, (359.5414733886719, -116.9980239868164, 179.4064178466797)),
        (3756, 1798572871.949993, (359.5581359863281, -116.91394805908203, 180.60630798339844)),
        (3759, 1798572872.187805, (359.57476806640625, -116.88343811035156, 181.8061981201172)),
        (3760, 1798572872.42415, (359.59124755859375, -116.85292053222656, 183.00608825683594)),
    ),
)

ROCK = (
    (2150, 1798572636.434653, (194.91476440429688, -226.88320922851562, 578.0104370117188)),
    (2161, 1798572644.176162, (194.95803833007812, -226.73492431640625, 578.0161743164062)),
    (2164, 1798572644.3428311, (195.0859832763672, -226.73150634765625, 578.0332641601562)),
    (2166, 1798572644.3823822, (195.0859832763672, -226.73150634765625, 578.0332641601562)),
    (2177, 1798572653.10325, (195.17665100097656, -226.7290496826172, 578.0453491210938)),
    (2182, 1798572653.301934, (196.10897827148438, -226.6846160888672, 578.1355590820312)),
)

ROOF = (
    (2840, 1798574843.162601, (121.12442016601562, -23.611501693725586, 154.8488006591797)),
    (2846, 1798574843.536099, (121.27079772949219, -23.1158447265625, 154.66036987304688)),
    (2847, 1798574843.639117, (121.3544921875, -20.597488403320312, 154.5526123046875)),
    (2848, 1798574843.760034, (121.44760131835938, -19.173418045043945, 154.4327392578125)),
    (2849, 1798574843.880013, (121.567626953125, -18.509721755981445, 154.2727508544922)),
    (2854, 1798574844.009668, (121.69804382324219, -17.312406539916992, 154.1021270751953)),
    (2855, 1798574844.239916, (121.8501205444336, -14.304062843322754, 153.90634155273438)),
    (2856, 1798574844.362849, (121.98471069335938, -12.317577362060547, 153.7357940673828)),
    (2857, 1798574844.488272, (122.11377716064453, -11.007243156433105, 153.57235717773438)),
    (2858, 1798574844.612274, (122.23904418945312, -10.425384521484375, 153.41383361816406)),
    (2859, 1798574844.732925, (122.36231994628906, -9.221319198608398, 153.255126953125)),
    (2869, 1798574844.97173, (122.48824310302734, -6.66862154006958, 153.09300231933594)),
    (2870, 1798574845.091861, (122.61727142333984, -4.774116039276123, 152.92689514160156)),
    (2871, 1798574845.214507, (122.7462387084961, -3.6149802207946777, 152.7581329345703)),
    (2872, 1798574845.334132, (122.87889862060547, -2.8423681259155273, 152.59007263183594)),
    (2873, 1798574845.4544058, (123.00459289550781, -2.4069085121154785, 152.43106079101562)),
    (2874, 1798574845.575972, (123.11736297607422, -2.48237943649292, 152.2931671142578)),
    (2875, 1798574845.699488, (123.22305297851562, -3.1223044395446777, 152.15792846679688)),
    (2876, 1798574845.824296, (123.3294448852539, -4.457533836364746, 152.0209503173828)),
    (2877, 1798574845.9451761, (123.43181610107422, -6.292530536651611, 151.8864288330078)),
    (2878, 1798574846.066738, (123.54163360595703, -8.659807205200195, 151.74180603027344)),
    (2879, 1798574846.188067, (123.65252685546875, -11.543783187866211, 151.59666442871094)),
    (2880, 1798574846.309792, (123.75159454345703, -14.527288436889648, 151.466552734375)),
    (2883, 1798574846.430021, (123.77999877929688, -15.5600004196167, 151.42999267578125)),
    (2884, 1798574846.4694679, (123.77999877929688, -15.5600004196167, 151.42999267578125)),
)

DECK = (
    (3481, 1798575113.650538, (-51.64031219482422, -4.406644821166992, 48.4083251953125)),
    (3495, 1798575115.907507, (-51.11488342285156, -4.3971381187438965, 48.41926193237305)),
    (3497, 1798575116.030899, (-49.81724548339844, -1.7988247871398926, 48.46174240112305)),
    (3498, 1798575116.150622, (-48.1094856262207, 0.20120148360729218, 48.515018463134766)),
    (3499, 1798575116.272872, (-46.62099075317383, 1.371355652809143, 48.561458587646484)),
    (3500, 1798575116.3955379, (-45.2772102355957, 1.9589953422546387, 48.60337829589844)),
    (3529, 1798575118.2362041, (-44.42395782470703, 12.050561904907227, 48.86148452758789)),
    (3532, 1798575118.352248, (-45.2772102355957, 1.9589953422546387, 48.60337829589844)),
    (3533, 1798575118.4702961, (-45.2772102355957, 1.9119071960449219, 48.60337829589844)),
    (3534, 1798575118.59123, (-45.2772102355957, 1.71867036819458, 48.60337829589844)),
    (3536, 1798575118.710186, (-45.2772102355957, 1.3873412609100342, 48.60337829589844)),
    (3537, 1798575118.827595, (-45.2772102355957, 0.9194030165672302, 48.60337829589844)),
    (3538, 1798575118.948208, (-45.2772102355957, 0.2965157926082611, 48.60337829589844)),
    (3539, 1798575119.066165, (-45.2772102355957, -0.45503154397010803, 48.60337829589844)),
    (3540, 1798575119.184263, (-45.2772102355957, -1.3448764085769653, 48.60337829589844)),
    (3541, 1798575119.303424, (-45.2772102355957, -2.379619598388672, 48.60337829589844)),
    (3542, 1798575119.422358, (-45.2772102355957, -3.564267158508301, 48.60337829589844)),
    (3543, 1798575119.541095, (-45.2772102355957, -4.883815288543701, 48.60337829589844)),
    (3544, 1798575119.659431, (-45.2772102355957, -6.3323259353637695, 48.60337829589844)),
    (3545, 1798575119.776623, (-45.2772102355957, -7.917843341827393, 48.60337829589844)),
    (3546, 1798575119.895421, (-45.2772102355957, -9.6569185256958, 48.60337829589844)),
    (3549, 1798575120.01518, (-45.2772102355957, -11.41847038269043, 48.60337829589844)),
    (3550, 1798575120.05475, (-45.2772102355957, -11.41847038269043, 48.60337829589844)),
)

CAMP = (
    (1121, 1798574539.0238411, (379.1100158691406, 64.33393096923828, 403.4625244140625),
     (453.4749450683594, -30.27680206298828, 396.224365234375)),
    (1245, 1798574552.995138, (376.8405456542969, 65.17764282226562, 407.98065185546875),
     (-215.4926300048828, -30.27680206298828, 83.1941146850586)),
    (1323, 1798574560.733827, (375.8880920410156, 65.44766998291016, 409.6066589355469),
     (-215.4926300048828, -30.27680206298828, 84.16890716552734)),
)

GUIDE = {
    2841: 1798574843.528238,
    2842: 1798574843.531094,
    2845: 1798574843.5353348,
    2853: 1798574844.004797,
    2863: 1798574844.779735,
    2865: 1798574844.958129,
    2885: 1798574846.957542,
    3487: 1798575115.892079,
    3491: 1798575115.8967738,
    3492: 1798575115.8969622,
    3494: 1798575115.897207,
    3506: 1798575117.386322,
    3510: 1798575117.3911328,
    3511: 1798575117.39132,
    3512: 1798575117.391503,
    3513: 1798575117.3978372,
    3528: 1798575118.234186,
    3548: 1798575120.014719,
}


class Replay(unittest.IsolatedAsyncioTestCase):
    setUp = prior.Android.setUp
    move = prior.Android.move

    @classmethod
    def setUpClass(cls):
        cls.tw = harness.TW

    def ride(self, scene, number, point):
        self.home.spaceno, self.home.position = scene, point
        self.p.state['mount'].update(is_riding=True, riding_mode=1, used_mount=str(number))
        self.p.state['mounts_data'].update(dress_mount=number, has_mounts={number: -1},
                                           dress_mounts={1: number})
        self.p.travel.mount_changed(self.p, True)

    def test_nine_runs_79_rejections_44_corrections(self):
        engine = movement._resources()
        self.assertEqual(sum(len(run)-1 for run in BRIDGE), 79)
        corrections = 0
        for run, credit in zip(BRIDGE, (2.1912, 4.14) + (4.5,)*7, strict=True):
            self.setUp()
            _, start, origin = run[0]
            # The log gives the 4.5 m bucket. Use the archive's 9 m/s horse.
            self.home.school, self.home.body_type = 3, 0
            self.ride(8, 1, origin)
            self.assertEqual(mounts.motion_limit(self.p, start, origin), 9.)
            self.move(start, origin)
            self.p.travel.remaining = credit
            baseline = movement.Travel.start(self.p.travel.limits, start)
            for line, stamp, point in run[1:]:
                corrections += baseline.should_correct(stamp)
                if line == 3755:
                    self.p.state['mount']['is_riding'] = False
                    self.p.travel.mount_changed(self.p, False)
                if not ground_motion._disabled():
                    self.assertTrue(engine.prepare(8, self.home.position, point))
                    if line == run[1][0]:
                        path = engine.query(8, origin, point, steps=True)
                        self.assertTrue(path.path)
                        self.assertEqual({s.face.body.name for _, _, s in path.path}, {'yunmeng_qiao_2'})
                        self.assertAlmostEqual(path.height, point[1], delta=.0001)
                with self.subTest(line=line):
                    self.move(stamp, point)
                    self.assertEqual(self.home.position, point)
                    self.assertEqual(self.p.travel.correct_after, 0.)
        self.assertEqual(corrections, 44)

    def test_bridge_still_rejects_speed_and_lower_floor_switch(self):
        _, start, origin = BRIDGE[0][0]
        self.ride(8, 1, origin)
        self.move(start, origin)
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            self.move(*BRIDGE[0][3][1:])
        if not ground_motion._disabled():
            engine = movement._resources()
            dest = BRIDGE[0][1][2]
            self.assertTrue(engine.prepare(8, origin, dest))
            lower = origin[0], -118.93313, origin[2]
            self.assertTrue(engine.query(8, lower, lower).path)
            self.home.position = lower
            with self.assertRaisesRegex(movement.MoveError, 'ground_mount_lift'):
                self.move(start+1, dest)

    def test_rock_requires_a_continuous_rim_and_one_mount_change(self):
        engine = movement._resources()
        _, start, origin = ROCK[0]
        self.home.spaceno, self.home.position = 5, origin
        self.move(start, origin)
        pill = self.tw.get('stuff_items', 326003)  # P370, still active at P2153
        battle_effects.apply(self.p.combat.effects, self.tw, pill['buff_no'], 1798572273.3521228,
                             5, duration=pill['buff_time'])
        self.ride(5, 3, origin)
        self.assertAlmostEqual(mounts.motion_limit(self.p, start, origin), 11.34)
        _, when, point = ROCK[1]
        if ground_motion._disabled():
            with self.assertRaisesRegex(movement.MoveError, 'ground_mount_lift'):
                self.move(when, point)
            return
        self.assertTrue(engine.prepare(5, origin, point))
        self.assertFalse(engine.query(5, origin, origin).path)
        self.assertFalse(engine.query(5, origin, point, radius=.3).path)
        for line, stamp, xyz in ROCK[1:]:
            with self.subTest(line=line):
                if line in (2161, 2177):
                    x, y, z = old = self.home.position
                    for fake in ((x, y+.05, z), (xyz[0], xyz[1]+.2, xyz[2])):
                        with self.assertRaisesRegex(movement.MoveError, 'ground_mount_lift'):
                            self.move(stamp, fake)
                    rim = engine.query(5, old, xyz, radius=.3, mounting=line == 2161)
                    self.assertEqual(rim.path[0][2].face.body.name, 'shitou_fengbianshi_112')
                    self.assertAlmostEqual(rim.height, xyz[1], delta=.012)
                self.move(stamp, xyz)
                self.assertEqual(self.home.position, xyz)
                self.assertIsNone(self.p.travel.mount_origin)
        self.assertEqual(self.p.travel.correct_after, 0.)

    def lesson(self, number, frame):
        p = self.p
        p.roof = p.roof_retry = None
        self.home.school, self.home.body_type, self.home.spaceno = 6, 2, 74
        self.world.app.config = SimpleNamespace(auto_chapter=True, catalog_items=False)
        p.state[chapter.TASKS] = {chapter.CURRENT: b'q', b'q': dict(No=number, state=chapter.DOING)}
        p.state[chapter.FINISHED] = dict.fromkeys(self.tw.get('tasks', number)['pre_task'], True)
        p.state['guides'] = {}
        self.home.position = frame[2]
        self.move(*frame[1:])

    async def local(self, line, point=None):
        args = [list(point), 1] if point else [self.world.app.codec.wire(self.p.space_id)]
        with patch.object(story, 'time', SimpleNamespace(monotonic=lambda: GUIDE[line])):
            await story.local_move(self.p.session, story.STOP if point else story.START, args)

    def arm(self, line, dest):
        jump = self.p.air.scripted
        data = dict(graph=self.tw.get('model', 1008)['navigation_fly_graph'].encode(),
                    flag=0, anim_name=b'qfly', dest=list(dest))
        self.assertIsNotNone(jump)
        self.assertIsNone(jump.arm(self.p, data | dict(flag=jump.guide.choice), now=GUIDE[line]))
        self.assertIsNone(jump.arm(self.p, data | dict(dest=list(self.home.position)), now=GUIDE[line]))
        self.assertIsNotNone(jump.arm(self.p, data, now=GUIDE[line]))
        return jump

    def frame(self, flight, stamp, point):
        self.assertEqual(self.p.air.mode(self.p, stamp), movement.Motion.NAVIGATION)
        self.assertFalse(flight.sample(self.p, point, self.home.yaw, 0., stamp))
        self.move(stamp, point)

    async def test_active_multi_jump_2843_and_final_descent(self):
        self.lesson(50605, ROOF[0])
        p = self.p
        progress = p.guide_progress = guides.Progress(epoch=p.view.epoch, active=(11, 13))
        await self.local(2841)
        self.assertIsNone(p.air.scripted)
        progress.active = (11, 14)
        await self.local(2841)
        flight = self.arm(2842, ROOF[-1][2])
        self.assertEqual(flight.guide.choice, 3)
        p.air.contact(p, False, GUIDE[2845])
        for line, stamp, point in ROOF[1:]:
            if stamp >= GUIDE[2865]:
                progress.active = None
            elif stamp >= GUIDE[2863]:
                progress.active = (11, 16)
            elif stamp >= GUIDE[2853]:
                progress.active = (11, 15)
            self.frame(flight, stamp, point)
        self.assertTrue(flight.passed)
        self.assertTrue(flight.motion.near_end(self.home.position))
        await self.local(2885, self.home.position)
        self.assertIsNone(p.air.scripted)
        self.assertIsNone(p.travel.guide_stop)
        self.world.transform_locked.assert_not_called()

    async def test_deck_interrupt_and_single_discard_then_fall(self):
        self.lesson(15248, DECK[0])
        p = self.p
        p.state['guides'][b'g'] = dict(No=91, is_finished=True)
        await self.local(3491)
        jump = self.arm(3492, self.tw.get('guider_task', 200)['special_list'][:3])
        p.air.contact(p, False, GUIDE[3494])
        for _, stamp, point in DECK[1:6]:
            self.frame(jump, stamp, point)
        p.state['guides'][b'j'] = dict(No=133, is_finished=True)
        # P3510 lacks a payload. Use the last key within one observed
        # pause interval, ahead of P3500 but still on the same animation.
        stop = next(pt for t, pt in jump.motion.keys if t >= jump.motion.phase + .08)
        self.assertGreater(math.dist(stop, self.home.position), movement.ARRIVAL_RADIUS)
        self.assertFalse(jump.motion.interrupted_at(jump.path.dest))
        await self.local(3510, stop)
        self.assertIsNotNone(p.travel.guide_stop)
        await self.local(3511)
        p.combat.cast = Cast(self.tw.get('skill', '6201_1'), None, 6201, 1, p.view.epoch,
                             b'', GUIDE[3513]+3.)
        p.travel.begin_skill(self.tw, p, GUIDE[3513], received_at=GUIDE[3512])
        _, stamp, tail = DECK[6]
        await self.local(3528, tail)
        before = self.home.position, p.travel.updated, p.travel.remaining
        self.assertTrue(p.travel.discard_air_skill_tail(p, tail, stamp))
        self.assertFalse(p.travel.discard_air_skill_tail(p, tail, stamp))
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            self.move(stamp, tail)
        self.assertEqual(before, (self.home.position, p.travel.updated, p.travel.remaining))
        for line, stamp, xyz in DECK[7:]:
            if line == 3549:
                p.air.contact(p, True, GUIDE[3548])
            self.move(stamp, xyz)
        self.assertEqual(self.home.position, DECK[-1][2])
        self.assertTrue(p.air.on_land)
        self.world.transform_locked.assert_not_called()

    def test_camp_local_map_coordinates_are_not_respawn_points(self):
        for line, stamp, origin, invalid in CAMP:
            with self.subTest(line=line):
                self.home.spaceno, self.home.position = 74, origin
                with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
                    self.move(stamp, invalid)
                self.assertEqual(self.home.position, origin)

    def test_409002_6267_requires_a_resolved_target(self):
        # P6235 last checked pose. P6268 logs empty_selection, no target
        # identity or death. Neither a cursor nor a caster can be center=2.
        self.home.spaceno = 2040
        self.home.position = (295.4800109863281, -216.04071044921875, 581.0602416992188)
        row = self.tw.get('skill', '409_1')
        expiry = 1798573441.988981 + row['common_cd'] + self.tw.get('operation_config', 1)['skill_save_time']
        self.p.combat.cast = cast = Cast(row, None, 409, 1, self.p.view.epoch, b'', expiry)
        request = _field_request(409002, b'', 409)
        request[12] = list(self.home.position)
        self.assertEqual(battle_fields.create(self.world, self.p, request, 1798573442.9544268),
                         'invalid_magic_target')
        self.assertFalse(cast.points)
        self.assertFalse(self.p.combat.fields)


class Receipts(harness.Case):
    cast_field = harness.Magic.cast_field

    async def test_follow_owner_hit_9046_9500_cannot_substitute_target(self):
        # The log has no candidate IDs. Reconstruct a foreign ID from the
        # party and compare with the authoritative pulse for the same pose.
        p, peer, mob, zone, uid = await self.cast_field(4, 421, 421001)
        self.assertEqual(zone.row['movement'], 3)
        for i, delay in enumerate(zone.timers[:7], 1):
            if i == 3:
                p.actor.body.position = (156.01101684570312, -220.2652130126953, 401.7945861816406)
            if i == 7:
                p.actor.body.position = (155.99635314941406, -220.2645263671875, 409.5314025878906)
            mob.body.position = p.actor.body.position
            self.world.now = zone.start + delay + .001
            async with p.lock:
                await battle_fields.tick(self.world, p, self.world.now)
            key = b'hit_%d' % (i-1)
            data = [uid, 421001, list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
            if i in (3, 7):
                offset = (1798573770.835802-1798573769.1727622 if i == 3 else
                          1798573811.852248-1798573807.9332721)
                self.world.now = zone.start + offset
                self.assertEqual(zone.center, p.actor.body.position)
                hp = mob.body.attrs['HP']
                self.assertFalse(await self.rpc(p, 'mf_hit', key, data[:4]+[[[harness.pid(peer)]], {}]))
                self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, [mob.entity.wire_id]))
                self.assertIn(i, zone.receipts)
                self.assertEqual(mob.body.attrs['HP'], hp)
            self.assertTrue(await self.rpc(p, 'mf_hit', key, data))
            self.assertFalse(zone.receipts)

    async def test_420001_6620_6629_6632_cannot_claim_an_unobserved_candidate(self):
        p, peer, mob, zone, uid = await self.cast_field(4, 420, 420001)
        self.assertEqual(zone.row['center'], 2)
        # P6602. A stationary field does not follow the caster.
        p.actor.body.position = (177.47999572753906, -221.77830505371094, 562.949462890625)
        data = [uid, 420001, list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
        for i, delay in enumerate(zone.timers):
            self.world.now = zone.start + delay + .001
            if i == 3:
                mob.body.position = p.actor.body.position
            async with p.lock:
                await battle_fields.tick(self.world, p, self.world.now)
            if i == 2:
                self.world.now = zone.start + (1798573469.321124-1798573467.4709902)
                self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, [mob.entity.wire_id]))
            if i < 3:
                self.assertTrue(await self.rpc(p, 'mf_hit', b'hit_%d' % i, data))
            else:
                self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, [harness.pid(peer)]))
                self.assertTrue(await self.rpc(p, 'mf_hit_none', uid, []))
            self.assertFalse(zone.receipts)

    async def harbor_explosion(self, *, both):
        # P5976, P5990, P5992–93, P5999. Both logged placements belong to
        # the same monster template. Bind distinct live instance wire IDs.
        p, peer = await self.roster(school=4)
        inst = self.instance((p, peer), 2040)
        a, b = (inst.flow._station(self.world, inst, i) for i in (4, 5))
        self.assertEqual((a.template, b.template), (19100, 19100))
        p.view.members[b.guid] = SimpleNamespace(actor=b)
        cast = await self.begin(p, a, 409)
        p.actor.body.position = (297.2098388671875, -216.0092315673828, 581.9912109375)
        start = 1798573423.190175
        self.world.now += start - 1798573422.224222
        data = _field_request(409002, cast.target, 409)
        data[12] = list(p.actor.body.position)
        self.assertIsNone(battle_fields.create(self.world, p, data, self.world.now))
        zone, = p.combat.fields
        uid, = self.manager.fields.by_owner[harness.pid(p)]
        self.assertEqual(zone.center, a.body.position)
        a.body.attrs['HP'] = 1
        if both:
            b.body.attrs['HP'] = 1
        self.world.now = zone.start + (1798573423.287534-start)
        with patch('hjyy.services.formula.random') as rng:
            rng.random.return_value = .5
            async with p.lock:
                await battle_fields.tick(self.world, p, self.world.now)
        self.assertEqual(a.body.died, self.world.now)
        self.assertEqual(b.body.died == self.world.now, both)
        self.world.now = zone.start + (1798573423.349463-start)
        ids = [a.entity.wire_id, b.entity.wire_id]
        self.assertEqual(zone.receipts, {1: (409002, frozenset(ids))})
        return p, zone, uid, ids

    async def test_harbor_5999_miss_requires_all_victims_of_this_pulse(self):
        p, zone, uid, ids = await self.harbor_explosion(both=True)
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, []))
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, [*ids, uid]))
        self.assertTrue(await self.rpc(p, 'mf_hit_none', uid, ids))
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, ids))
        self.assertFalse(zone.receipts)
        self.assertFalse(zone.miss_candidates)

    async def test_partial_kill_never_matches_a_miss(self):
        p, zone, uid, ids = await self.harbor_explosion(both=False)
        self.assertFalse(zone.miss_candidates)
        for invalid in ([], ids[:1], ids):
            self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, invalid))
        data = [uid, 409002, list(zone.center), zone.yaw, [[eid] for eid in ids], {}]
        self.assertTrue(await self.rpc(p, 'mf_hit', b'hit_0', data))
        self.assertFalse(zone.receipts)
