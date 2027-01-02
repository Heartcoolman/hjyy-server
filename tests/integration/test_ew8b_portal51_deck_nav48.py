"""EW7 63.1.1.79. Disposable loopback replay, server-only draft."""
import ast
from dataclasses import replace
import math
from pathlib import Path
import asyncio
from types import SimpleNamespace
import time
from unittest.mock import patch

from hjyy.gateway import session as gateway_session
from hjyy.entities import player_avatar
from hjyy.services import (actions, battle_range, combat, ground_motion, mounts,
                           movement, qinggong, runtime)
from tests.integration import test_engine_e1_mobility as wave1
from tests.integration import test_engine_e2_combat as live
from tests.integration import test_ew2b_hotfix_mobility as ew2b
from tests.integration import test_wave1c_story as story
from tests.integration.lv129_support import Loopback


def _unit_traces():
    path = Path(__file__).resolve().parents[1] / 'unit' / 'test_ew8b_portal51_deck_nav48.py'
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == 'DECK':
                    return ast.literal_eval(node.value)
    raise KeyError('DECK')


DECK = _unit_traces()

COACH = {
    12399: (1798590871.681024, (288.778076171875, -115.22914123535156, 125.33672332763672)),
    12400: (1798590871.720685, (288.778076171875, -115.22914123535156, 125.33672332763672)),
    12401: (1798590872.9249861, 'start_local_move'),
    12402: (1798590872.9254348, 'stop_local_move'),
    12403: (1798590872.934473, (87.66584014892578, -105.6636962890625, 193.51950073242188)),
    12406: (1798590872.961555, 'stop_local_move'),
    14041: (1798591117.572156, (273.0987243652344, -109.27729797363281, 124.0440902709961)),
    14044: (1798591118.824311, 'start_local_move'),
    14045: (1798591118.824681, 'stop_local_move'),
    14046: (1798591118.834147, (87.66584014892578, -105.6636962890625, 193.51950073242188)),
}

CAMP = {
    2649: (1798589350.406771, ((337.96844482421875, 75.91891479492188, 417.02703857421875), -0.5244480967521667)),
    2652: (1798589350.488071, ('start_local_move', None)),
    2654: (1798589350.491626, ('cast', 607)),
    2658: (1798589350.492754, ('combat_skill_start_cd', None)),
    2664: (1798589350.5325608, ((337.66802978515625, 76.05982971191406, 417.5463562011719), -2.2146177291870117)),
    2665: (1798589350.568331, ((337.66802978515625, 76.05982971191406, 417.5463562011719), -2.2146177291870117)),
    2670: (1798589350.970316, ((337.66802978515625, 76.05982971191406, 417.5463562011719), -2.01108455657959)),
    2671: (1798589351.0099452, ((337.66802978515625, 76.05982971191406, 417.5463562011719), -2.01108455657959)),
    2703: (1798589352.658871, ('rpc_combat_skill_end', None)),
    2706: (1798589352.6601942, ('cast', 601)),
    2714: (1798589353.065769, ('cast', 602)),
    2724: (1798589353.70498, ('cast', 603)),
    2726: (1798589353.7055302, ('combat_skill_start_cd', None)),
    2749: (1798589354.9886432, ('cast', 601)),
    2751: (1798589354.991034, ((337.66802978515625, 76.05982971191406, 417.5463562011719), -1.9656351804733276)),
    2752: (1798589355.027769, ((337.66802978515625, 76.05982971191406, 417.5463562011719), -1.9656351804733276)),
    2760: (1798589355.385536, ('cast', 602)),
    2762: (1798589355.386179, ((337.66802978515625, 76.05982971191406, 417.5463562011719), 0.0607822984457016)),
    2763: (1798589355.423627, ((337.66802978515625, 76.05982971191406, 417.5463562011719), 0.0607822984457016)),
    2775: (1798589356.025586, ('cast', 603)),
    2777: (1798589356.0256739, ('combat_skill_start_cd', None)),
    2791: (1798589356.943018, ('cast', 601)),
    2797: (1798589357.345005, ('cast', 602)),
    2810: (1798589357.985847, ('cast', 603)),
    2812: (1798589357.986064, ('combat_skill_start_cd', None)),
    2832: (1798589359.6658401, ('cast', 601)),
    2842: (1798589360.063854, ('cast', 602)),
    2859: (1798589360.667549, ('cast', 603)),
    2861: (1798589360.6681752, ('combat_skill_start_cd', None)),
    2863: (1798589360.668926, ((337.66802978515625, 76.05982971191406, 417.5463562011719), 1.823095679283142)),
    2864: (1798589360.706178, ((337.66802978515625, 76.05982971191406, 417.5463562011719), 1.823095679283142)),
    2873: (1798589361.351186, ('cast', 601)),
    2875: (1798589361.35224, ((337.66802978515625, 76.05982971191406, 417.5463562011719), 1.5971627235412598)),
    2876: (1798589361.38966, ((337.66802978515625, 76.05982971191406, 417.5463562011719), 1.5971627235412598)),
    2885: (1798589361.750422, ('cast', 602)),
    2895: (1798589362.388941, ('cast', 603)),
    2897: (1798589362.389413, ('combat_skill_start_cd', None)),
    2923: (1798589364.2283351, ('cast', 601)),
    2933: (1798589364.627583, ('cast', 602)),
    2945: (1798589365.269216, ('cast', 603)),
    2947: (1798589365.2694132, ('combat_skill_start_cd', None)),
    2957: (1798589366.189141, ('cast', 601)),
    2967: (1798589366.588543, ('cast', 602)),
    2978: (1798589367.191437, ('cast', 603)),
    2980: (1798589367.191631, ('combat_skill_start_cd', None)),
    2982: (1798589367.1924212, ((337.66802978515625, 76.05982971191406, 417.5463562011719), 2.6029164791107178)),
    2983: (1798589367.230241, ((337.66802978515625, 76.05982971191406, 417.5463562011719), 2.6029164791107178)),
    3006: (1798589368.910369, ('cast', 601)),
    3015: (1798589369.3086169, ('cast', 602)),
    3025: (1798589369.951676, ('cast', 603)),
    3027: (1798589369.951891, ('combat_skill_start_cd', None)),
    3040: (1798589370.8362932, ('cast', 601)),
    3051: (1798589371.239267, ('cast', 602)),
    3061: (1798589371.881811, ('cast', 603)),
    3063: (1798589371.88199, ('combat_skill_start_cd', None)),
    3077: (1798589372.92412, ('cast', 601)),
    3089: (1798589373.327866, ('cast', 602)),
    3099: (1798589373.967595, ('cast', 603)),
    3101: (1798589373.967749, ('combat_skill_start_cd', None)),
    3119: (1798589374.924288, ('cast', 601)),
    3128: (1798589375.324656, ('cast', 602)),
    3138: (1798589375.9658098, ('cast', 603)),
    3140: (1798589375.965962, ('combat_skill_start_cd', None)),
    3159: (1798589377.032382, ('chapter', 15256)),
    3167: (1798589377.6007612, ('rpc_combat_skill_end', None)),
    3170: (1798589377.603561, ('cast', 607)),
    3172: (1798589377.6040761, ('combat_skill_start_cd', None)),
    3180: (1798589377.719489, ('land', 0)),
    3194: (1798589378.08086, ('land', 1)),
    3198: (1798589378.163967, ('land', 0)),
    3202: (1798589378.4468281, ('land', 1)),
    3204: (1798589379.808065, ('rpc_combat_skill_end', None)),
    3207: (1798589379.809509, ('cast', 601)),
    3212: (1798589380.2090921, ('cast', 602)),
    3218: (1798589380.851555, ('cast', 603)),
    3220: (1798589380.851949, ('combat_skill_start_cd', None)),
    3224: (1798589383.200192, ('rpc_combat_skill_end', None)),
    3226: (1798589383.200819, ('stop_local_move', None)),
    3228: (1798589383.207005, ((341.369873046875, 74.1313705444336, 411.3520812988281), None)),
    3231: (1798589383.240586, ((341.369873046875, 74.1313705444336, 411.3520812988281), None)),
    3232: (1798589383.320292, ((341.21649169921875, 74.21650695800781, 411.6098937988281), None)),
    3233: (1798589383.444538, ((340.7563781738281, 74.6122817993164, 412.3834533691406), None)),
    3234: (1798589383.567761, ((340.2962341308594, 74.86624145507812, 413.1568603515625), None)),
    3237: (1798589383.688895, ((339.8360595703125, 75.04710388183594, 413.9302062988281), None)),
    3238: (1798589383.80879, ((339.37591552734375, 75.27393341064453, 414.7036437988281), -0.536553144454956)),
    3239: (1798589383.92742, ((338.9158630371094, 75.47575378417969, 415.4770812988281), -0.5365347862243652)),
    3240: (1798589384.048052, ((338.455810546875, 75.68988800048828, 416.2505187988281), -0.536514163017273)),
    3241: (1798589384.166789, ((337.9957580566406, 75.91631317138672, 417.0240783691406), -0.5365071892738342)),
    3242: (1798589384.287387, ((337.45745849609375, 76.1194839477539, 417.7296447753906), -0.9339067935943604)),
    3243: (1798589384.408418, ((336.7339172363281, 76.30143737792969, 418.2648620605469), -0.9339067339897156)),
    3244: (1798589384.530354, ((336.0103759765625, 76.54035949707031, 418.8000793457031), -0.933906614780426)),
    3245: (1798589384.6493871, ((335.2868347167969, 76.73921203613281, 419.3352966308594), -0.9339065551757812)),
    3246: (1798589384.772614, ((334.56329345703125, 76.90596771240234, 419.8705139160156), -0.9339065551757812)),
    3247: (1798589384.89426, ((333.8397521972656, 77.07141876220703, 420.4057312011719), -0.9339065551757812)),
    3248: (1798589385.0145931, ((333.1162109375, 77.22625732421875, 420.9409484863281), -0.9339064359664917)),
    3249: (1798589385.1369789, ((332.3926696777344, 77.38467407226562, 421.4761657714844), -0.9339063763618469)),
    3250: (1798589385.25925, ((331.66912841796875, 77.55091094970703, 422.0113830566406), -0.9339061379432678)),
    3251: (1798589385.3786051, ((330.9455871582031, 77.70913696289062, 422.5466003417969), -0.9339060187339783)),
    3252: (1798589385.50115, ((330.2220458984375, 77.90222930908203, 423.0818176269531), -0.9339058995246887)),
    3253: (1798589385.6209521, ((329.4985046386719, 78.1202392578125, 423.6170349121094), -0.9339057207107544)),
    3254: (1798589385.7412648, ((328.77496337890625, 78.34188842773438, 424.1522521972656), -0.9339054226875305)),
    3255: (1798589385.861918, ((328.0514221191406, 78.5999755859375, 424.6874694824219), -0.9339050054550171)),
    3256: (1798589385.979857, ((327.327880859375, 78.83112335205078, 425.2226867675781), -0.9339044094085693)),
    3257: (1798589386.1029818, ((326.6043395996094, 79.06179809570312, 425.7579040527344), -0.9339033961296082)),
    3258: (1798589386.223846, ((325.88079833984375, 79.2975845336914, 426.2931213378906), -0.9339015483856201)),
    3261: (1798589386.3441, ((325.1572570800781, 79.51026916503906, 426.8283386230469), -0.9338968396186829)),
    3262: (1798589386.4640589, ((324.2759704589844, 79.7415542602539, 427.01116943359375), -1.3663557767868042)),
    3263: (1798589386.585888, ((323.3946838378906, 79.96656036376953, 427.1940002441406), -1.3663668632507324)),
    3264: (1798589386.7061398, ((322.51336669921875, 80.23231506347656, 427.3768310546875), -1.3663733005523682)),
    3265: (1798589386.8260329, ((321.6321105957031, 80.4812240600586, 427.5595397949219), -1.3663734197616577)),
    3266: (1798589386.9453828, ((320.7508239746094, 80.60259246826172, 427.7421875), -1.3663736581802368)),
    3267: (1798589387.066188, ((319.8695068359375, 80.8395004272461, 427.9249572753906), -1.366373896598816)),
    3268: (1798589387.187398, ((318.9882507324219, 81.03282928466797, 428.10760498046875), -1.3663742542266846)),
    3269: (1798589387.304993, ((318.1069641113281, 81.2822265625, 428.2903137207031), -1.3663748502731323)),
    3270: (1798589387.424789, ((317.2256774902344, 81.524169921875, 428.4730224609375), -1.3663756847381592)),
    3272: (1798589387.546394, ((316.3443908691406, 81.75208282470703, 428.6557312011719), -1.3663772344589233)),
    3273: (1798589387.665362, ((315.4631042480469, 81.95243072509766, 428.83843994140625), -1.3663806915283203)),
    3274: (1798589387.7860532, ((314.5736389160156, 82.13461303710938, 428.8391418457031), -1.704972505569458)),
    3275: (1798589387.904747, ((313.6817321777344, 82.26557922363281, 428.71875), -1.704972505569458)),
    3276: (1798589388.0247638, ((312.7898254394531, 82.4384536743164, 428.5984191894531), -1.7049726247787476)),
    3277: (1798589388.146127, ((311.8979187011719, 82.4554672241211, 428.47796630859375), -1.704972743988037)),
    3281: (1798589388.264265, ((311.0060119628906, 82.51245880126953, 428.3575744628906), -1.7049728631973267)),
    3282: (1798589388.386335, ((310.1141052246094, 82.57538604736328, 428.2371826171875), -1.7049731016159058)),
    3283: (1798589388.505951, ((309.2221984863281, 82.6296157836914, 428.1167907714844), -1.7049732208251953)),
    3284: (1798589388.6258051, ((308.3302917480469, 82.66796112060547, 427.99639892578125), -1.7049733400344849)),
    3285: (1798589388.745097, ((307.4383850097656, 82.71052551269531, 427.8760070800781), -1.7049734592437744)),
    3286: (1798589388.8636851, ((306.5464782714844, 82.75447845458984, 427.755615234375), -1.7049736976623535)),
    3287: (1798589388.985816, ((305.6545715332031, 82.78366088867188, 427.6352233886719), -1.704973816871643)),
    3288: (1798589389.10676, ((304.7626647949219, 82.83096313476562, 427.51483154296875), -1.7049740552902222)),
    3289: (1798589389.227202, ((303.8707580566406, 82.88299560546875, 427.3944396972656), -1.7049742937088013)),
    3290: (1798589389.3461409, ((302.9788513183594, 82.93891143798828, 427.2740478515625), -1.7049744129180908)),
    3297: (1798589389.468231, ((302.0869445800781, 82.99302673339844, 427.1536560058594), -1.70497465133667)),
    3306: (1798589389.580789, ((301.1950378417969, 83.05391693115234, 427.03326416015625), -1.7049750089645386)),
    3310: (1798589389.7026281, ((300.3031311035156, 83.0958480834961, 426.9128723144531), -1.7049752473831177)),
    3311: (1798589389.822319, ((299.4112243652344, 83.1394271850586, 426.79248046875), -1.7049754858016968)),
    3312: (1798589389.942065, ((298.5193176269531, 83.15518951416016, 426.6720886230469), -1.7049758434295654)),
    3313: (1798589390.061056, ((297.6274108886719, 83.17359161376953, 426.55169677734375), -1.704976201057434)),
    3314: (1798589390.182362, ((296.7355041503906, 83.18753814697266, 426.4313049316406), -1.7049765586853027)),
    3315: (1798589390.302132, ((295.8435974121094, 83.205322265625, 426.3109130859375), -1.7049769163131714)),
    3316: (1798589390.422575, ((294.9516906738281, 83.2437744140625, 426.1905212402344), -1.7049773931503296)),
    3317: (1798589390.5436459, ((294.0597839355469, 83.30469512939453, 426.07012939453125), -1.7049778699874878)),
    3319: (1798589390.663848, ((293.1678771972656, 83.36338806152344, 425.9497375488281), -1.704978346824646)),
    3322: (1798589390.783336, ((292.2759704589844, 83.41481018066406, 425.829345703125), -1.7049789428710938)),
    3325: (1798589390.9019861, ((291.3840637207031, 83.46622467041016, 425.7089538574219), -1.704979658126831)),
    3326: (1798589391.020979, ((290.4921569824219, 83.4886474609375, 425.58856201171875), -1.7049803733825684)),
    3327: (1798589391.1415539, ((289.6002502441406, 83.50186920166016, 425.4681701660156), -1.7049812078475952)),
    3328: (1798589391.2621188, ((288.7083435058594, 83.52318572998047, 425.3477783203125), -1.7049822807312012)),
    3329: (1798589391.384186, ((287.8164367675781, 83.53730010986328, 425.2273864746094), -1.7049833536148071)),
    3330: (1798589391.503755, ((286.9245300292969, 83.56520080566406, 425.10699462890625), -1.7049847841262817)),
    3331: (1798589391.6239932, ((286.0326232910156, 83.60938262939453, 424.9866027832031), -1.704986333847046)),
    3332: (1798589391.743832, ((285.1407165527344, 83.64779663085938, 424.8662109375), -1.7049883604049683)),
    3333: (1798589391.863101, ((284.2488098144531, 83.6846923828125, 424.7458190917969), -1.7049907445907593)),
    3334: (1798589391.982419, ((283.3569030761719, 83.71145629882812, 424.62542724609375), -1.704993724822998)),
    3335: (1798589392.103394, ((282.4649963378906, 83.71705627441406, 424.5050354003906), -1.7049977779388428)),
    3336: (1798589392.223712, ((281.5730895996094, 83.71758270263672, 424.3846435546875), -1.705003261566162)),
    3337: (1798589392.347342, ((280.6811828613281, 83.72003173828125, 424.2642517089844), -1.7050111293792725)),
    3338: (1798589392.4669929, ((279.7892761230469, 83.72247314453125, 424.14385986328125), -1.7050234079360962)),
    3339: (1798589392.58688, ((278.8973693847656, 83.7114028930664, 424.0234680175781), -1.7050458192825317)),
    3340: (1798589392.707459, ((278.0054626464844, 83.68681335449219, 423.903076171875), -1.705098271369934)),
    3341: (1798589392.8265522, ((277.1089782714844, 83.666259765625, 423.8244323730469), -1.6584211587905884)),
    3342: (1798589392.947546, ((276.2124938964844, 83.62274932861328, 423.7457580566406), -1.6584315299987793)),
    3343: (1798589393.066989, ((275.3160095214844, 83.59567260742188, 423.6669921875), -1.6584314107894897)),
    3344: (1798589393.18818, ((274.4195251464844, 83.57421875, 423.5882263183594), -1.6584312915802002)),
    3345: (1798589393.308293, ((273.5230407714844, 83.5616455078125, 423.50946044921875), -1.6584311723709106)),
    3346: (1798589393.429635, ((272.6265563964844, 83.60140991210938, 423.4306945800781), -1.658431053161621)),
    3347: (1798589393.546891, ((271.7300720214844, 83.64214324951172, 423.3519287109375), -1.6584306955337524)),
    3348: (1798589393.667094, ((270.8335876464844, 83.65750885009766, 423.2731628417969), -1.6584302186965942)),
    3349: (1798589393.786678, ((269.9371032714844, 83.67733001708984, 423.19439697265625), -1.6584291458129883)),
    3350: (1798589393.9060311, ((269.0406188964844, 83.68183898925781, 423.1156311035156), -1.658424973487854)),
    3359: (1798589394.012912, ((268.278076171875, 83.68582153320312, 422.987060546875), -1.7879999876022339)),
    3362: (1798589394.1451352, ((268.1764221191406, 83.68616485595703, 422.9646301269531), -1.7879999876022339)),
    3363: (1798589394.188803, ((268.1764221191406, 83.68616485595703, 422.9646301269531), -1.7879999876022339)),
    3375: (1798589406.354256, ('chapter', 15257)),
}

class Replay(Loopback):
    pose = ew2b.Mobility.pose
    harbor = ew2b.Mobility.harbor
    barrier = wave1.Mobility.barrier
    records = live.Realtime.records
    pause_ticks = live.Realtime.pause_ticks
    cast = live.Realtime.cast
    checkpoint = story.Story.checkpoint

    async def start(self):
        self.config = replace(self.config, auto_chapter=True)
        return await super().start()

    def clock(self):
        wave1.Mobility.clock(self)
        base = self.now()
        self.now = lambda: base + self.exact / 1000
        self.at(0)
        clock = SimpleNamespace(monotonic=self.now, time=time.time)
        for mod in (gateway_session, actions, player_avatar):
            self.enterContext(patch.object(mod, 'time', clock))
        for rpc in ('rpc_start_cutscene', 'start_local_move'):
            self.enterContext(patch.dict(self.routes.by_name[rpc].handler.__globals__, time=clock))

    def at(self, ms):
        self.exact, self.ms = ms, int(ms)

    def gameplay_time(self):
        start = time.time() - self.ms / 1000
        clock = SimpleNamespace(monotonic=self.now, time=lambda: start + self.ms / 1000)
        for module in (runtime, movement, combat):
            if hasattr(module, 'time'):
                self.enterContext(patch.object(module, 'time', clock))
        fn = self.routes.by_name['combat_skill_begin'].handler
        self.enterContext(patch.dict(fn.__globals__, time=clock))

    def support_delta(self):
        try:
            return ground_motion.index()['controller']['SupportedDelta']
        except Exception:
            return 0.

    def stamp(self, n):
        self.at(1000 + 1000 * (self.trace[n][0]-self.base))

    def clean(self, *, combat=False):
        records = self.records('protocol')
        errors = [r for r in records if r['event'] in
                  ('rejected_move', 'position_correction', 'observer_sync_rejected')]
        self.assertFalse(errors, errors[:1])
        commits = [r['commit_ms'] for r in records if r['event'] == 'combat_timing']
        if combat:
            self.assertTrue(commits)
        self.assertEqual(commits, [0.]*len(commits))

    async def prepare(self, school, number, trace, first, scene=74, yaw=0.):
        peer, role = self.peer, self.role = await self.checkpoint(school, number, 1)
        if role.actor.body.spaceno != scene:
            await self.arrive(peer, role, scene)
        await self.pause_ticks(role)
        self.clock()
        self.gameplay_time()
        self.trace, self.base = trace, trace[first][0]
        self.stamp(first)
        await self.move_to(role, trace[first][1])
        await self.pose(trace[first][1], yaw)

    async def jump(self, n, dest, *, takeoff=True):
        self.stamp(n)
        model = movement._model(self.tw, self.role.actor.body)
        data = dict(graph=self.tw.get('model', model)['navigation_fly_graph'], flag=0,
                    anim_name='qfly', dest=list(dest))
        await self.keyword_call(self.peer, 'call_other_clients', rpc_name='client_sync',
                                args=[], kwargs=dict(event=20, data=[data]))
        if takeoff:
            await self.peer.call('jump_change_land_state', 0)
        await self.barrier()
        return self.role.air

    async def test_coach_uses_the_actual_parallel_universe_and_its_own_nodes(self):
        await self.prepare(3, 2340, COACH, 12399, 19286, -1.4595595598220825)
        self.assertEqual(self.role.actor.body.spaceno, 19286)
        self.stamp(12400)
        await self.pose(COACH[12400][1])
        await self.local(12401)
        self.assertTrue(self.role.travel.local_moving)
        point = COACH[12403][1]
        await self.local(12402, point)
        self.assertFalse(self.role.travel.local_moving)
        self.stamp(12403)
        await self.pose(point)
        self.assertLess(math.dist(self.role.actor.body.position, point), .0001)
        await self.local(12406, point)
        self.assertEqual(self.role.actor.body.position, point)
        self.clean()
        await self.move_to(self.role, COACH[14041][1])
        self.stamp(14041)
        await self.pose(COACH[14041][1])
        await self.local(14044)
        self.assertTrue(self.role.travel.local_moving)
        await self.local(14045, point)
        self.assertFalse(self.role.travel.local_moving)
        self.stamp(14046)
        await self.pose(point)
        self.assertLess(math.dist(self.role.actor.body.position, point), .0001)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.clean()

    async def local(self, n, point=None):
        self.stamp(n)
        if point is None:
            await self.keyword_call(self.peer, 'start_local_move', space_id=self.peer.raw.space_id)
        else:
            await self.keyword_call(self.peer, 'stop_local_move', pos=list(point), b=1)
        await self.barrier()

    async def lesson(self, section, first, last):
        await self.peer.call('guide_start', section)
        for step in range(first, last+1):
            await self.peer.call('guide_process_step', section, step, 1)
            if step == last:
                await self.peer.call('guide_finish', section)
            await self.peer.call('guide_process_step', section, step, 0)
        await self.barrier()

    async def frames(self, first, last):
        for n, (_, value) in self.trace.items():
            if first <= n <= last and isinstance(value, tuple):
                self.stamp(n)
                await self.pose(value, self.yaw)
                self.assertEqual(self.role.actor.body.position, value, (n, self.records('protocol')[-4:]))

    async def deck(self, school, start, launch, poses, lesson, stop, skill):
        self.yaw = 1.5570441484451294 if school == 1 else 1.5566941499710083
        await self.prepare(school, 15248, DECK, start, yaw=self.yaw)
        await self.lesson(91, 199, 200)
        await self.local(launch)
        self.assertTrue(self.role.travel.local_moving)
        for n in poses:
            await self.frames(n, n)
        await self.lesson(lesson[0], lesson[1], lesson[1])
        await self.local(stop, DECK[stop][1])
        self.assertFalse(self.role.travel.local_moving)
        await self.local(stop+1)
        self.stamp(stop+2)
        await self.cast(self.peer, self.role, skill)

    async def contact(self, n, on_land):
        self.stamp(n)
        await self.peer.call('jump_change_land_state', int(on_land))
        await self.barrier()

    async def ended(self, n, skill, *, unmatched=False):
        self.stamp(n)
        tid = self.role.combat.last_tid + (2 if unmatched else 1)
        await self.peer.call('rpc_combat_skill_end', [skill, 0, tid])
        await self.barrier()

    async def test_huashan_paused_combo_and_ground_pursuit(self):
        await self.deck(1, 18394, 18404, range(18408, 18415), (79, 182), 18424, 1201)
        await self.frames(18431, 18450)
        p = self.role
        for _ in range(50):
            if any(m.template == 81023 for m in p.view.private_monsters.values()):
                break
            await asyncio.sleep(.05)
        mob, = (m for m in p.view.private_monsters.values() if m.template == 81023)
        body = mob.body
        floor = body.position[1]
        ground_target = (-32.03236389160156, -11.418932914733887, 49.27692794799805)
        await self.pose(ground_target, self.yaw)
        self.assertLess(abs(p.actor.body.position[1] - floor), 1.)
        ground_motion.shared().prepare(74, body.position, DECK[18474][1])
        await self.frames(18451, 18460)
        async with p.lock:
            body.provoke(p.actor, {}, 1, self.now(), self.world)
            previous_y = body.position[1]
            for tick in range(1, 120):
                body.advance(self.world, p, mob, self.now()+tick/10)
                self.assertLess(abs(body.position[1] - previous_y), 1.)
                previous_y = body.position[1]
        self.stamp(18465)
        await self.lesson(84, 187, 187)
        self.stamp(18466)
        await self.cast(self.peer, p, 1202, error=True)
        await self.frames(18474, 18474)
        await self.ended(18475, 1202, unmatched=True)
        await self.local(18480, DECK[18474][1])
        await self.frames(18481, 18486)
        await self.local(18491)
        await self.contact(18496, True)
        await self.frames(18498, 18501)
        await self.local(18502, DECK[18501][1])
        async with p.lock:
            for tick in range(1, 80):
                body.advance(self.world, p, mob, self.now()+tick/10)
        await self.frames(18534, 18538)
        await self.contact(18541, False)
        await self.local(18543)
        await self.frames(18555, 18555)
        await self.contact(18569, True)
        await self.frames(18571, 18573)
        self.assertLess(math.dist(p.actor.body.position, DECK[18573][1]), .001)
        body.position = (-32.0452, -11.4189, 49.2741)
        self.check_huashan_distances(mob)
        source = (-32.03236389160156, -11.418932914733887, 49.27692794799805)
        await self.pose(source, self.yaw)
        await self.cast(self.peer, p, 101, mob.entity.wire_id)
        self.clean(combat=True)

    def check_huashan_distances(self, mob):
        # P18560–19711 joined by receipt time with W7706–7954. Group
        # identical XYZ/skill pairs. Recheck acquisition only, do not
        # bypass cooldown or invent the 75 omitted SkillBegin payloads.
        held = (-32.0452, -7.4654, 49.2741)
        cases = (
            (DECK[18555][1], (-34.629, 2.4584, 49.0018), {101: 1}),
            ((-31.43141746520996, -11.418972969055176, 49.40705108642578),
             (-32.2017, -6.4577, 49.2403), {101: 1}),
            ((-32.03236389160156, -11.418932914733887, 49.27692794799805), held,
             {101: 61, 136: 3, 133: 1, 115: 1, 130: 1}),
            ((-32.03289031982422, -11.418932914733887, 49.27745819091797), held, {101: 3}),
            ((-33.48008728027344, -11.367769241333008, 48.373374938964844), held, {101: 3}),
        )
        checked = 0
        for point, suspended, requests in cases:
            source = SimpleNamespace(body=SimpleNamespace(position=point))
            old = SimpleNamespace(entity=mob.entity, template=mob.template,
                                  body=SimpleNamespace(position=suspended))
            for skill, count in requests.items():
                row = self.tw.get('skill', f'{skill}_1')
                self.assertFalse(battle_range.can_begin(self.tw, source, old, row))
                self.assertTrue(battle_range.can_begin(self.tw, source, mob, row))
                checked += count
        self.assertEqual(checked, 75)

    async def test_camp_one_local_mode_through_turns_combo_and_15257(self):
        first, yaw = CAMP[2649][1]
        trace = dict(CAMP)
        trace[2649] = CAMP[2649][0], first
        await self.prepare(6, 15257, trace, 2649, yaw=yaw)
        await self.peer.call('rpc_run_set_mode', 1)
        await self.peer.wait_for(lambda: self.peer.props['move_data']['run_mode'] == 1)
        count = 0
        for n, (_, (event, value)) in CAMP.items():
            self.stamp(n)
            if n == 2649:
                continue
            if isinstance(event, tuple):
                yaw = value if value is not None else yaw
                await self.pose(event, yaw)
                self.assertEqual(self.role.actor.body.position, event, (n, self.role.travel.local_moving))
                count += n >= 3228
            elif event == 'cast':
                await self.cast(self.peer, self.role, value)
            elif event == 'combat_skill_start_cd':
                await self.keyword_call(self.peer, event, skill_id=[self.role.combat.cast.main])
                await self.barrier()
            elif event == 'land':
                await self.contact(n, value)
            elif event == 'rpc_combat_skill_end':
                await self.ended(n, self.role.combat.cast.row['id'])
            elif event == 'start_local_move':
                await self.local(n)
            elif event == 'stop_local_move':
                await self.local(n, CAMP[3228][1][0])
                self.assertFalse(self.role.travel.local_moving)
        self.assertEqual(count, 94)
        self.assertLess(math.dist(self.role.actor.body.position,
                                  self.tw.get('tasks', 15257)['target_position']), .5)
        self.clean(combat=True)
