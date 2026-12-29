"""EW6 63.1.1.79 server-only draft. Android copy, engine-w6-android-20261230.

Protocol line, receipt seconds after 1798560000, actual XYZ. No corrections
as input. STOP args, accepted JumpDes payloads and skill targets are not
logged. Exercise those contracts with the matching TW rows and observed poses.
"""
from collections import Counter
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.services import (airborne, battle_fields, chapter, coach, ground_motion, mounts, movement,
                           story_navigation, visibility, xianyu_roof as nav)
from hjyy.services.combat import Cast
from hjyy.services.tw_data import TwData
from tests.unit import test_autonav_qfly_engine, test_ew6d2_mobility_state_machine
from tests.unit.test_magic_fields_p2a import _field_request
from tests.unit.test_school_skills_p1a import _monster

STRAIGHT = (
    (3620, 3232.727026, (-982.2120361328125, -3.603245735168457, 360.13641357421875)),
    (3621, 3232.923953, (-982.1622924804688, -3.603245735168457, 358.4546203613281)),
    (3622, 3233.163168, (-982.0855102539062, -3.603548526763916, 355.86102294921875)),
    (3623, 3233.404044, (-982.0089721679688, -3.696643829345703, 353.27630615234375)),
    (3624, 3233.640355, (-981.9329833984375, -3.696643829345703, 350.7094421386719)),
    (3625, 3233.841415, (-981.868896484375, -3.696643829345703, 348.54364013671875)),
    (3626, 3234.0433, (-981.8045043945312, -3.696643829345703, 346.3689270019531)),
    (3627, 3234.243724, (-981.7406616210938, -3.696643829345703, 344.2120361328125)),
    (3628, 3234.443777, (-981.67626953125, -3.696643590927124, 342.0373229980469)),
    (3629, 3234.684395, (-981.5995483398438, -3.696643829345703, 339.4436950683594)),
    (3630, 3234.888038, (-981.5346069335938, -3.696643829345703, 337.25115966796875)),
    (3631, 3235.233505, (-981.4578247070312, -3.696643590927124, 334.6575622558594)),
    (3632, 3235.328535, (-981.3934936523438, -3.696643590927124, 332.48284912109375)),
)

STEPS = (
    (4141, 3334.917351, (-1182.44384765625, -3.8153300285339355, -195.5164031982422)),
    (4142, 3335.154612, (-1180.0341796875, -3.8153305053710938, -194.2503662109375)),
    (4145, 3335.393151, (-1177.62451171875, -3.1935362815856934, -192.98428344726562)),
    (4148, 3335.631661, (-1175.21484375, -2.2315897941589355, -191.71820068359375)),
    (4149, 3335.869809, (-1172.80517578125, -1.4786568880081177, -190.45211791992188)),
    (4154, 3336.108462, (-1170.3447265625, -1.4786567687988281, -189.3661346435547)),
    (4160, 3336.348377, (-1167.62890625, -1.4786567687988281, -189.1815643310547)),
)

DESCENT = (
    (9995, 3879.266782, (170.3690185546875, 27.943408966064453, -31.241539001464844)),
    (9996, 3879.336171, (170.3690185546875, 27.943408966064453, -31.241539001464844)),
    (9997, 3879.46854, (171.12060546875, 27.87101936340332, -31.16010284423828)),
    (10000, 3879.672438, (173.3753662109375, 27.830381393432617, -30.915794372558594)),
    (10001, 3879.872563, (175.630126953125, 26.542701721191406, -30.671485900878906)),
    (10004, 3880.074234, (177.8848876953125, 25.26734733581543, -30.427188873291016)),
    (10005, 3880.275277, (180.1396484375, 23.99199104309082, -30.18289566040039)),
    (10008, 3880.478858, (182.3944091796875, 22.716636657714844, -29.9386043548584)),
)

SHORE = (
    (17333, 4790.373841, (195.6376495361328, -227.505615234375, 578.1696166992188)),
    (17339, 4790.879486, (195.63401794433594, -226.78402709960938, 578.189453125)),
    (17342, 4790.889981, (195.63401794433594, -226.78402709960938, 578.189453125)),
    (17343, 4790.930095, (195.62127685546875, -226.73536682128906, 578.1272583007812)),
    (17346, 4791.169568, (195.612060546875, -226.70018005371094, 578.082275390625)),
    (17355, 4791.407976, (195.59664916992188, -227.5929412841797, 578.5880737304688)),
    (17356, 4791.446908, (195.59664916992188, -227.5929412841797, 578.5880737304688)),
    (17361, 4799.604143, (195.57940673828125, -227.2242889404297, 578.5039672851562)),
    (17369, 4799.801321, (195.28538513183594, -226.11837768554688, 576.9596557617188)),
    (17373, 4800.002721, (195.0172576904297, -225.0098876953125, 575.25)),
    (17378, 4800.202572, (195.01144409179688, -225.03038024902344, 575.2781982421875)),
    (17380, 4800.404176, (195.01657104492188, -225.06346130371094, 575.3177490234375)),
    (17385, 4800.642767, (195.0055389404297, -225.04925537109375, 575.302490234375)),
    (17388, 4800.884385, (195.01234436035156, -225.1399383544922, 575.3972778320312)),
    (17393, 4801.124777, (194.98648071289062, -225.0351104736328, 575.2877807617188)),
    (17396, 4801.32769, (194.99365234375, -225.10885620117188, 575.3680419921875)),
    (17401, 4801.528198, (194.9678955078125, -225.0154571533203, 575.2657470703125)),
    (17403, 4801.730071, (194.97653198242188, -225.0858612060547, 575.3455810546875)),
    (17412, 4801.968503, (195.22227478027344, -225.9637451171875, 576.615234375)),
    (17414, 4802.009512, (195.22227478027344, -225.9637451171875, 576.615234375)),
    (17428, 4802.692023, (195.20628356933594, -225.92457580566406, 576.5280151367188)),
    (17429, 4802.929265, (195.30648803710938, -224.36346435546875, 574.4663696289062)),
    (17436, 4803.130032, (195.0764923095703, -225.02247619628906, 575.256103515625)),
    (17437, 4803.331334, (195.5337371826172, -223.5970916748047, 573.1320190429688)),
    (17445, 4803.536545, (195.08677673339844, -225.0310821533203, 575.2662963867188)),
    (17446, 4803.73512, (195.60546875, -223.60498046875, 573.1658325195312)),
    (17451, 4803.935962, (195.1457977294922, -224.80958557128906, 574.8250122070312)),
    (17460, 4804.174199, (195.88381958007812, -223.3531494140625, 572.3624267578125)),
    (17465, 4804.377693, (195.16773986816406, -224.79412841796875, 574.80859375)),
    (17468, 4804.582207, (195.73724365234375, -223.6243896484375, 573.141357421875)),
    (17472, 4804.786648, (195.23495483398438, -224.2701416015625, 574.361572265625)),
    (17477, 4804.987214, (195.4655303955078, -223.7011260986328, 573.6290893554688)),
    (17482, 4805.187093, (195.20628356933594, -225.92457580566406, 576.5280151367188)),
    (17483, 4805.226487, (195.20628356933594, -225.92457580566406, 576.5280151367188)),
)

FALL = (
    (20692, 5101.537033, (310.4561767578125, -204.7284698486328, 568.5575561523438)),
    (20700, 5101.697728, (310.41986083984375, -204.74417114257812, 568.557373046875)),
    (20701, 5101.896522, (309.6327209472656, -205.0717010498047, 568.5620727539062)),
    (20706, 5102.098188, (308.6357116699219, -205.8013916015625, 568.6117553710938)),
    (20711, 5102.335801, (307.9275207519531, -207.19383239746094, 568.670654296875)),
)

DECK = (
    (3240, 6884.392212, (-52.253013610839844, -4.406644821166992, 48.39968490600586)),
    (3241, 6884.51362, (-51.64590835571289, -4.406644821166992, 48.40824508666992)),
    (3256, 6893.281055, (-51.12315368652344, -4.398830413818359, 48.41900634765625)),
    (3257, 6893.401961, (-49.84656524658203, -1.8389792442321777, 48.46083450317383)),
    (3258, 6893.521984, (-48.13751983642578, 0.17453224956989288, 48.51415252685547)),
    (3259, 6893.642422, (-46.666534423828125, 1.3440783023834229, 48.56004333496094)),
    (3262, 6893.761942, (-45.3521728515625, 1.9330029487609863, 48.60104751586914)),
)

FLIGHTS = (
    (1002, 847, 2.24715519, (3215.935978, 3215.938358, 3221.54182), (
        (3495, 3215.535834, (-1129.343505859375, -1.424985647201538, -200.62808227539062)),
        (3497, 3215.755327, (-1128.1734619140625, -1.5535849332809448, -201.56703186035156)),
        (3503, 3215.97462, (-1126.84912109375, -1.5535846948623657, -202.92431640625)),
        (3504, 3216.213183, (-1127.3724365234375, 5.658352375030518, -204.43751525878906)),
        (3508, 3216.427267, (-1127.9122314453125, 13.078742980957031, -205.9983367919922)),
        (3509, 3216.617402, (-1128.3203125, 16.980915069580078, -207.1783447265625)),
        (3516, 3216.855676, (-1128.8458251953125, 20.62571907043457, -208.69778442382812)),
        (3517, 3217.055937, (-1129.5902099609375, 29.86149787902832, -210.8505096435547)),
        (3520, 3217.259093, (-1130.2777099609375, 38.75104904174805, -212.83840942382812)),
        (3521, 3217.498545, (-1130.855712890625, 46.19697189331055, -214.50967407226562)),
        (3525, 3217.740363, (-1131.8973388671875, 57.72462844848633, -217.52154541015625)),
        (3526, 3217.973466, (-1132.6038818359375, 63.591148376464844, -219.56463623046875)),
        (3529, 3218.172453, (-1133.071533203125, 66.835205078125, -220.91696166992188)),
        (3530, 3218.377056, (-1133.9742431640625, 78.93833923339844, -223.52728271484375)),
        (3533, 3218.580456, (-1134.3690185546875, 84.04290771484375, -224.6688995361328)),
        (3534, 3218.819964, (-1134.798583984375, 88.85212707519531, -225.9107666015625)),
        (3537, 3219.056146, (-1135.201171875, 92.83782196044922, -227.07489013671875)),
        (3538, 3219.257677, (-1135.5693359375, 96.02484893798828, -228.1396484375)),
        (3541, 3219.458871, (-1136.0277099609375, 99.56871032714844, -229.4652557373047)),
        (3542, 3219.695875, (-1136.599365234375, 102.5128402709961, -231.11807250976562)),
        (3545, 3219.934004, (-1137.1571044921875, 104.1948471069336, -232.730712890625)),
        (3546, 3220.135548, (-1137.6624755859375, 104.8372573852539, -234.19212341308594)),
        (3549, 3220.337253, (-1138.1959228515625, 106.47760772705078, -235.73472595214844)),
        (3550, 3220.537921, (-1138.27587890625, 107.20989990234375, -235.96588134765625)),
        (3553, 3220.577206, (-1138.27587890625, 107.20991516113281, -235.96588134765625)),
    )),
    (1003, 630, 2.63199687, (3374.730851, 3374.737042, 3380.288174), (
        (4682, 3374.369116, (-1141.5965576171875, -1.5867596864700317, -194.68630981445312)),
        (4683, 3374.604339, (-1140.674560546875, -1.5867595672607422, -196.33621215820312)),
        (4686, 3374.84493, (-1140.535888671875, 2.874987840652466, -198.8827667236328)),
        (4689, 3375.050494, (-1141.234619140625, 14.455078125, -202.61334228515625)),
        (4690, 3375.287604, (-1141.8812255859375, 21.51312255859375, -206.06539916992188)),
        (4693, 3375.52587, (-1142.7510986328125, 35.267154693603516, -210.70989990234375)),
        (4694, 3375.72918, (-1143.404541015625, 45.70896530151367, -214.19886779785156)),
        (4697, 3375.933893, (-1143.95556640625, 52.67352294921875, -217.14097595214844)),
        (4698, 3376.171025, (-1144.605712890625, 60.357444763183594, -220.61236572265625)),
        (4701, 3376.37286, (-1145.2098388671875, 71.66889953613281, -223.83816528320312)),
        (4702, 3376.573715, (-1145.8115234375, 81.0469970703125, -227.0505828857422)),
        (4705, 3376.810986, (-1146.5257568359375, 90.40181732177734, -230.86441040039062)),
        (4706, 3377.051589, (-1147.0982666015625, 97.4044189453125, -233.92112731933594)),
        (4709, 3377.289428, (-1147.5487060546875, 102.3689193725586, -236.3263397216797)),
        (4710, 3377.527248, (-1147.9984130859375, 106.11497497558594, -238.7275390625)),
        (4713, 3377.767061, (-1148.4862060546875, 107.856689453125, -241.33201599121094)),
        (4714, 3378.005134, (-1148.919677734375, 107.73761749267578, -243.64669799804688)),
        (4717, 3378.206562, (-1149.0079345703125, 107.69319915771484, -244.11798095703125)),
        (4718, 3378.24547, (-1149.0079345703125, 107.69319915771484, -244.11798095703125)),
    )),
    (1002, 847, 2.249256134, (4399.985014, 4400.019845, 4405.562511), (
        (14137, 4399.660867, (-1128.639892578125, -1.5535849332809448, -201.18191528320312)),
        (14139, 4399.905515, (-1127.23876953125, -1.5535846948623657, -202.31161499023438)),
        (14144, 4400.136508, (-1126.9793701171875, 0.32360631227493286, -203.2890167236328)),
        (14149, 4400.375535, (-1127.734130859375, 11.010190963745117, -205.47190856933594)),
        (14150, 4400.578794, (-1128.139404296875, 15.399179458618164, -206.64437866210938)),
        (14154, 4400.812702, (-1128.669189453125, 19.516611099243164, -208.17684936523438)),
        (14159, 4401.013696, (-1129.2935791015625, 25.893653869628906, -209.98297119140625)),
        (14162, 4401.21499, (-1130.01416015625, 35.349098205566406, -212.0673065185547)),
        (14163, 4401.452874, (-1130.6051025390625, 43.11334228515625, -213.77670288085938)),
        (14166, 4401.689689, (-1131.483154296875, 53.488590240478516, -216.31663513183594)),
        (14167, 4401.890395, (-1132.29833984375, 61.33323669433594, -218.67483520507812)),
        (14170, 4402.091906, (-1132.796875, 64.72405242919922, -220.11676025390625)),
        (14171, 4402.328113, (-1133.66455078125, 74.4122085571289, -222.62673950195312)),
        (14174, 4402.529056, (-1134.1923828125, 81.81674194335938, -224.15377807617188)),
        (14175, 4402.731388, (-1134.5638427734375, 86.31547546386719, -225.22825622558594)),
        (14178, 4402.970685, (-1134.986083984375, 90.77108001708984, -226.44947814941406)),
        (14179, 4403.205098, (-1135.3885498046875, 94.47441101074219, -227.61376953125)),
        (14182, 4403.444495, (-1135.8876953125, 98.56159973144531, -229.05755615234375)),
        (14183, 4403.682936, (-1136.47216796875, 101.98175811767578, -230.74838256835938)),
        (14186, 4403.919544, (-1137.02587890625, 103.87211608886719, -232.34988403320312)),
        (14188, 4404.121989, (-1137.5157470703125, 104.66983032226562, -233.76719665527344)),
        (14191, 4404.359288, (-1138.143798828125, 106.01808166503906, -235.58370971679688)),
        (14192, 4404.596136, (-1138.27587890625, 107.20989990234375, -235.9658966064453)),
        (14195, 4404.635954, (-1138.27587890625, 107.20989227294922, -235.9658966064453)),
    )),
    (1003, 50, -3.104028702, (4946.308599, 4946.308966, 4947.832304), (
        (19095, 4944.13863, (320.92840576171875, -217.75668334960938, 593.0964965820312)),
        (19096, 4944.178778, (320.92840576171875, -217.75668334960938, 593.0964965820312)),
        (19116, 4946.346801, (320.8430480957031, -217.7587890625, 592.8385009765625)),
        (19117, 4946.546036, (320.2098083496094, -214.42364501953125, 590.8983154296875)),
        (19120, 4946.747152, (319.2242431640625, -210.57972717285156, 587.9179077148438)),
        (19127, 4946.985225, (318.2285461425781, -207.970947265625, 584.906982421875)),
        (19135, 4947.226952, (317.1478271484375, -206.81939697265625, 581.664306640625)),
        (19137, 4947.467598, (316.3854675292969, -207.95448303222656, 579.3590087890625)),
        (19145, 4947.669384, (316.34271240234375, -207.86219787597656, 579.2296752929688)),
        (19146, 4947.70866, (316.34271240234375, -207.86219787597656, 579.2296752929688)),
    )),
    (1003, 50, -2.822220802, (4956.430296, 4956.430467, 4957.922432), (
        (19168, 4948.310005, (320.8261413574219, -217.75668334960938, 592.787353515625)),
        (19169, 4948.349272, (320.8261413574219, -217.75668334960938, 592.787353515625)),
        (19344, 4956.468195, (320.7408752441406, -217.7587890625, 592.5296630859375)),
        (19350, 4956.669039, (320.1235656738281, -214.42364501953125, 590.6381225585938)),
        (19353, 4956.867914, (319.15997314453125, -210.57972717285156, 587.7241821289062)),
        (19354, 4957.190856, (318.33660888671875, -208.3134002685547, 585.2344360351562)),
        (19364, 4957.270716, (317.4729919433594, -206.8136444091797, 582.622802734375)),
        (19366, 4957.472673, (316.5824890136719, -207.9265594482422, 579.9547729492188)),
        (19370, 4957.676643, (316.36102294921875, -207.90260314941406, 579.2850341796875)),
        (19371, 4957.878132, (316.34271240234375, -207.86219787597656, 579.2296752929688)),
    )),
)

DASH = (
    (21301, 5147.129648, (290.1184997558594, -216.0406951904297, 585.0882568359375)),
    (21311, 5147.173915, (290.1184997558594, -216.0406951904297, 585.0882568359375)),
    (21318, 5147.881153, (302.4529113769531, -216.02696228027344, 576.0233764648438)),
    (21321, 5147.921544, (302.4529113769531, -216.02719116210938, 576.0233764648438)),
    (21339, 5150.008774, (290.1184997558594, -216.0406951904297, 585.0882568359375)),
)

BACK_A = (
    (21676, 5178.946897, (270.5856018066406, -219.3430633544922, 570.718994140625)),
    (21687, 5179.197496, (269.869873046875, -219.3720703125, 570.6738891601562)),
    (21688, 5179.197767, (269.707763671875, -219.3720703125, 570.66357421875)),
    (21689, 5179.198021, (269.6405029296875, -219.3720703125, 570.6593627929688)),
    (21690, 5179.198246, (269.6405029296875, -219.3720703125, 570.6593627929688)),
    (21693, 5179.58537, (269.8482666015625, -219.3720703125, 570.6724853515625)),
    (21695, 5179.662868, (276.3722839355469, -217.70973205566406, 571.0858764648438)),
    (21698, 5179.742137, (277.35504150390625, -217.177001953125, 571.1481323242188)),
    (21699, 5179.782777, (277.35504150390625, -217.177001953125, 571.1481323242188)),
    (21705, 5180.51361, (277.35498046875, -217.21826171875, 571.1480712890625)),
    (21709, 5180.548178, (277.35498046875, -217.21826171875, 571.1480712890625)),
    (21710, 5180.62028, (276.923828125, -217.45199584960938, 571.12060546875)),
    (21711, 5180.822499, (274.7682189941406, -218.66441345214844, 570.9839477539062)),
    (21714, 5181.063002, (272.1814880371094, -219.37245178222656, 570.820068359375)),
    (21715, 5181.300631, (269.5947570800781, -219.3720703125, 570.6561279296875)),
)

BACK_B = (
    (23197, 5283.193501, (144.1006317138672, -223.5672149658203, 496.4091796875)),
    (23238, 5285.042105, (144.25021362304688, -223.567626953125, 496.04010009765625)),
    (23239, 5285.080963, (144.25021362304688, -223.567626953125, 496.04010009765625)),
    (23244, 5285.601795, (144.19808959960938, -223.5672149658203, 496.1687316894531)),
    (23246, 5285.642135, (142.98255920410156, -223.5103759765625, 499.1678466796875)),
    (23247, 5285.722252, (141.34669494628906, -222.400390625, 503.2040710449219)),
    (23250, 5285.761312, (141.34669494628906, -222.400390625, 503.2040710449219)),
    (23260, 5286.558975, (141.3466796875, -222.43287658691406, 503.20404052734375)),
    (23264, 5286.59404, (141.3466796875, -222.43287658691406, 503.20404052734375)),
    (23265, 5286.65682, (141.2611541748047, -222.63519287109375, 502.7805480957031)),
)

PURE = {
    3251: 6893.271211,
    3252: 6893.271366,
    3254: 6893.271447,
    3272: 6899.802898,
    3273: 6899.802951,
    3275: 6899.808622,
    3290: 6900.657219,
    3291: 6900.659673,
}
TAIL = (-44.51456069946289, 12.060887336730957, 48.859222412109375)
TIMES = {21305: 5147.168594, 21680: 5179.193229, 23234: 5285.040968}
YAWS = {21301: 2.204580068588257, 21676: -1.634077787399292, 23197: 2.756531238555908}


class Android(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        test_autonav_qfly_engine.PublicFlight.setUp(self)
        self.p.session.app.codec = self.world.app.codec

    def ride(self, scene, origin):
        test_ew6d2_mobility_state_machine.Motion.ride(self)
        self.home.spaceno, self.home.position = scene, origin

    def move(self, when, point):
        h, p = self.home, self.p
        self.assertFalse(p.air.active)
        p.air.check(p, point, when)
        h.position = p.travel.check(h.position, point, h.yaw, 0., when, player=p)

    def test_ride_real_intervals_and_water_transition(self):
        for scene, frames in ((7, STRAIGHT), (7, STEPS), (17, DESCENT), (5, SHORE)):
            self.setUp()
            self.ride(scene, frames[0][2])
            p = self.p
            for n, when, point in frames:
                with self.subTest(line=n):
                    if not ground_motion._disabled():
                        movement._resources().prepare(scene, self.home.position, point)
                    if frames is SHORE:
                        p.state['jump']['InWater'] = int(n < 17345 or 17352 < n < 17367)
                        if n == 17339:
                            p.travel.mount_changed(p, True)
                    self.move(when, point)
                    self.assertEqual(p.travel.correct_after, 0.)

    def test_shore_without_ride_or_while_stationary_cannot_lift(self):
        self.ride(5, SHORE[0][2])
        x, y, z = self.home.position
        self.p.state['jump']['InWater'] = 1
        with self.assertRaises(movement.MoveError):
            self.move(1., SHORE[1][2])
        self.p.travel.mount_changed(self.p, True)
        for point in ((x, y+.1, z), (x+.02, y+1, z)):
            with self.assertRaises(movement.MoveError):
                self.move(1., point)

    def test_unavailable_geometry_cannot_accumulate_lift(self):
        self.ride(7, STRAIGHT[0][2])
        x, y, z = self.home.position
        with patch.object(movement._resources(), 'query', return_value=ground_motion.UNAVAILABLE):
            self.move(1., (x+.2, y+.05, z))
            self.move(1.1, (x+.4, y+.09, z))
            for point in ((x+.6, y+.14, z), (x+2., y+1.6, z)):
                with self.assertRaisesRegex(movement.MoveError, 'ground_mount_lift'):
                    self.move(1.3, point)

    def test_multi_step_cannot_cross_a_wall_or_enter_a_suspended_layer(self):
        g = ground_motion
        body = g.Body('', '', g.STATIC, (), (), True)
        def floor(x, y):
            return [g.Face(body, ((x,y,0), (x,y,1), (3,y,0))),
                    g.Face(body, ((x,y,1), (3,y,1), (3,y,0)))]
        p, q = (0,0,.5), (3,.6,.5)
        faces = floor(0,0) + floor(1,.3) + floor(2,.6)
        self.assertFalse(g.trace(faces, p, q, .7, .1, steps=True).path)
        faces.extend((g.Face(body, ((1,.3,0), (1,.3,1), (1,0,0))),
                      g.Face(body, ((2,.6,0), (2,.6,1), (2,.3,0)))))
        self.assertTrue(g.trace(faces, p, q, .7, .1, steps=True).path)
        wall = g.Face(body, ((1.5,-1,0), (1.5,4,0), (1.5,-1,1)))
        self.assertEqual(g.trace([*faces, wall], p, q, .7, .1, steps=True).status, 'blocked')

    def test_root_handoff_needs_same_stop_same_scope_and_original_deadline(self):
        for failure in ('duplicate_start', 'other_stop', 'late', 'wrong_scope', 'missing_stop'):
            with self.subTest(failure=failure):
                self.setUp()
                endpoint = test_ew6d2_mobility_state_machine.Motion.queued(self, None)
                p = self.p
                local = p.session.app.codec.wire(p.space_id)
                when = 4.1 if failure == 'late' else 4.003
                if failure == 'wrong_scope':
                    local = b''
                p.travel.local_move(p, True, (local,), when)
                if failure == 'duplicate_start':
                    p.travel.local_move(p, True, (local,), when)
                if failure != 'missing_stop':
                    point = self.home.position if failure == 'other_stop' else endpoint
                    p.travel.local_move(p, False, (list(point), 1), when+.001)
                with self.assertRaises(movement.MoveError):
                    self.move(when+.002, endpoint)

    def test_fall_after_confirmed_landing_still_debits_distance(self):
        air = self.p.air
        self.home.spaceno = 2040
        self.home.position = FALL[0][2]
        air._confirmed = True
        air._guard_until = 5101.536516 + airborne.RECOVERY_GRACE  # P20691
        self.move(*FALL[0][1:])
        air.contact(self.p, False, 5101.69244)
        for _, when, xyz in FALL[1:-1]:
            self.move(when, xyz)
        _, when, (x, y, z) = FALL[-1]
        for wrong in (y-1., self.home.position[1]+1.):
            with self.assertRaisesRegex(movement.MoveError, 'stale_airborne_position'):
                self.move(when, (x, wrong, z))
        self.move(when, (x, y, z))
        self.assertAlmostEqual(self.p.travel.remaining, 4-math.dist(FALL[-2][2], FALL[-1][2]))

    def test_mounted_capacity_cannot_change_rate_or_bank_idle_time(self):
        self.ride(7, STRAIGHT[0][2])
        rate = mounts.motion_limit(self.p, 1., self.home.position)
        self.assertAlmostEqual(rate, 10.8)
        x, y, z = self.home.position
        with self.assertRaises(movement.MoveError):
            self.move(100., (x, y, z-rate))
        with self.assertRaisesRegex(movement.MoveError, 'speed_range'):
            self.p.travel.check(self.home.position, self.home.position, 0., rate+.01, 100., player=self.p)
        with self.assertRaisesRegex(movement.MoveError, 'distance_limit'):
            for i in range(1, 50):
                self.move(100.+i*.2, (x, y, z-rate*.22*i))
        self.assertLessEqual(z-self.home.position[2], rate*(.5+(i-1)*.2))

    async def test_five_flights_from_last_checked_run_through_real_stop_time(self):
        for model, serial, yaw, (start, event, stop), frames in FLIGHTS:
            self.setUp()
            p, h = self.p, self.home
            if serial == 50:
                self.ride(2040, frames[0][2])
                flow = SimpleNamespace(ended=False, scene=2040, dynamic_airwalls={})
                inst = SimpleNamespace(flow=flow, members_in_space={p.actor.entity.wire_id})
                self.world.dungeons = SimpleNamespace(instance_for_player=lambda _: inst)
            if model == 1002:
                h.school, h.body_type = 3, 0
            h.position, h.yaw = frames[0][2], yaw
            self.move(*frames[1][1:])
            previous = p.travel.previous_ground
            if frames[1][0] == 3497:
                p.travel.previous_ground = None
                self.assertFalse(nav.routes(p, scripted=True, now=start))
                p.travel.previous_ground = previous
            await nav.local_locked(self.world, p, True, [self.world.app.codec.wire(p.space_id)], start)
            jump = p.air.scripted
            edge = next(e for e in nav.edges(self.tw, h.spaceno)
                        if e.nav == serial and e.dest[1] > h.position[1])
            data = dict(graph=self.tw.get('model', model)['navigation_fly_graph'].encode(),
                        flag=edge.choice, anim_name=b'qfly', dest=list(edge.dest))
            self.assertIsNotNone(jump.arm(p, data, now=event))
            self.assertEqual(p.air.mode(p, event), movement.Motion.NAVIGATION)
            for n, when, point in frames[2:]:
                with self.subTest(line=n):
                    self.assertTrue(jump.sample(p, point, yaw, 0., when))
                    self.assertEqual(h.position, frames[1][2])
            self.assertTrue(jump.can_stop(p, [list(edge.dest), True], stop))
            self.assertEqual(jump.nav, serial)

    def test_signed_backsteps_and_immediate_remount(self):
        for frames, start, remount in ((BACK_A, 21680, 21705), (BACK_B, 23234, 23260)):
            self.setUp()
            p, h = self.p, self.home
            h.spaceno, h.position = 2040, frames[0][2]
            h.yaw = YAWS[frames[0][0]]
            p.combat.cast = cast = Cast(self.tw.get('skill', '407_1'), None, 407, 1,
                                        p.view.epoch, b'', TIMES[start]+2., yaw=h.yaw)
            p.travel.begin_skill(self.tw, p, TIMES[start])
            for n, when, point in frames[1:]:
                if n == remount:
                    p.combat.last_ended = cast.epoch, cast.main, cast.row['id'], cast.tid
                    p.combat.cast = None
                    p.travel.end_skill(cast)
                    self.ride(2040, h.position)
                with self.subTest(line=n):
                    self.move(when, point)

    def test_dash_only_to_matching_placement_with_paid_target_lag(self):
        h, p = self.home, self.p
        h.spaceno, h.position, h.yaw = 2040, DASH[0][2], YAWS[21301]
        # Main world W4201. The monster has left its original placement.
        target = _monster(self.tw, no=19100, scene=2040, pos=(300.0916,-216.024,578.2476))
        target.placement = target.body.point.serial = 5
        origin = self.tw.get('spaces.s2040.monster', 5)['position']
        target.body.point.location = visibility.Stationary(origin, 0.)
        self.world.add_monster(target)
        p.combat.cast = Cast(self.tw.get('skill', '420_1'), None, 420, 1, p.view.epoch,
                             target.entity.wire_id, TIMES[21305]+5.)
        p.travel.begin_skill(self.tw, p, TIMES[21305], target=target)
        self.move(*DASH[1][1:])
        when, point = DASH[2][1:]
        self.assertAlmostEqual(p.travel.skill.deviation(point), 3.243878, delta=.0001)
        for bad in ((point[0]+.02, *point[1:]), (point[0], point[1]+1., point[2])):
            with self.assertRaises(movement.MoveError):
                self.move(when, bad)
        for _, when, point in DASH[2:]:
            self.move(when, point)
        self.assertIsNone(p.travel.skill)

    async def test_guide_uses_special_list_choice_and_discards_only_one_skill_stop(self):
        p, h = self.p, self.home
        p.roof = p.roof_retry = None
        h.school, h.body_type, h.spaceno = 6, 2, 74
        self.world.app.config = SimpleNamespace(auto_chapter=True, catalog_items=False)
        p.state[chapter.TASKS] = {chapter.CURRENT:b'q', b'q':dict(No=15248, state=chapter.DOING)}
        p.state['guides'] = {}
        h.position = DECK[0][2]
        self.move(*DECK[1][1:])

        async def local(n, point=None):
            args = [list(point), 1] if point else [self.world.app.codec.wire(p.space_id)]
            with patch.object(story_navigation, 'time', SimpleNamespace(monotonic=lambda: PURE[n])):
                await story_navigation.local_move(p.session, story_navigation.STOP if point
                                                  else story_navigation.START, args)

        await local(3251)
        self.assertIsNone(p.air.scripted)
        p.state['guides'][b'g'] = dict(No=91, is_finished=True)
        await local(3251)
        flight = p.air.scripted
        data = dict(graph=self.tw.get('model', 1008)['navigation_fly_graph'].encode(),
                    flag=0, anim_name=b'qfly',
                    dest=[-26.016599655151367, -7.477399826049805, 48.76969909667969])
        self.assertIsNone(flight.arm(p, data | dict(flag=4), now=PURE[3252]))
        self.assertIsNotNone(flight.arm(p, data, now=PURE[3252]))
        p.air.contact(p, False, PURE[3254])
        for _, when, point in DECK[2:]:
            self.assertEqual(p.air.mode(p, when), movement.Motion.NAVIGATION)
            self.assertFalse(flight.sample(p, point, h.yaw, 0., when))
            self.move(when, point)
        p.state['guides'][b'j'] = dict(No=133, is_finished=True)
        await local(3272, h.position)
        await local(3273)
        p.combat.cast = Cast(self.tw.get('skill', '6201_1'), None, 6201, 1, p.view.epoch,
                             b'', PURE[3275]+3.)
        p.travel.begin_skill(self.tw, p, PURE[3275])
        await local(3290, TAIL)
        self.assertTrue(p.travel.discard_air_skill_tail(p, TAIL, PURE[3291]))
        self.assertFalse(p.travel.discard_air_skill_tail(p, TAIL, PURE[3291]))
        self.assertEqual(h.position, DECK[-1][2])
        self.world.transform_locked.assert_not_called()
        with self.assertRaises(movement.MoveError):
            self.move(PURE[3291], TAIL)

    def test_field_cue_authority_and_rejected_harbor_requests(self):
        p, h = self.p, self.home
        for skill, number, target, reason in (
                (607, 605001, b'', None), (602, 605001, b'', 'unmatched_magic_field'),
                (409, 409002, b'', 'invalid_magic_target'), (423, 423001, b'', 'inactive_magic_cast')):
            row = self.tw.get('skill', f'{skill}_1')
            h.school = row['school']
            h.body_type = self.tw.get('school_show', h.school)['bodytype'][0]
            p.combat.cast = (None if skill == 423 else
                             Cast(row, None, skill, 1, p.view.epoch, target, 3.))
            data = _field_request(number, target, skill)
            self.assertEqual(battle_fields.create(self.world, p, data, 1.), reason)
            if reason is None:
                self.assertEqual(p.combat.fields[-1].row['use_skill_num'], 601)
                self.assertEqual(battle_fields.create(self.world, p, data, 1.), 'duplicate_magic_field')


    @unittest.skipUnless(os.getenv('HJYY_EW6_LOGS') and not ground_motion._disabled(),
                         'optional local EW6 ledger and TW terrain')
    def test_all_recorded_mounted_rejection_runs(self):
        """Replay every riding rejection in its session, preserving inter-frame times.

        A run begins at the logged accepted origin with ordinary initial credit.
        This tests the recorded geometry, not a claim about the unlogged buff
        state. The continuous rate, both qfly tracks and the skills have separate
        tests above. Never accept a correction-induced return as player motion.
        """
        ledger = Path(os.environ['HJYY_EW6_LOGS']) / 'main-protocol.jsonl'
        stats, routes, scenes, riders = Counter(), {}, {}, {}
        engine = movement._resources()
        self.enterContext(patch.object(engine, 'archive', ground_motion._archive()))
        with ledger.open() as stream:
            for line, raw in enumerate(stream, 1):
                row = json.loads(raw)
                sid, event = row['session_id'], row['event']
                if event in ('checked_position', 'local_relocation'):
                    scenes[sid] = row['scene']
                    routes.pop(sid, None)
                    continue
                if event == 'position_correction' and sid in routes:
                    routes[sid].corrected = True
                if (18632 <= line <= 26920 and event == 'rejected_move'
                        and scenes[sid] == 2040 and row.get('mode') == 'ground'
                        and row['reason'] == 'distance_limit'):
                    # The same input run continues after the dismount; never
                    # restart the budget at the old server correction here.
                    run = routes[sid]
                    self.p, self.home = run.player, run.player.actor.body
                    self.p.state['mount']['is_riding'] = False
                    self.move(row['timestamp'] - 1798560000., tuple(row['position']))
                    stats['dismounted'] += 1
                    continue
                if event != 'rejected_move' or row.get('mode') != 'riding':
                    continue
                scene = scenes[sid]
                harbor = 18632 <= line <= 26920 and scene == 2040
                stats['riding'] += row['reason'] != 'active_airwall'
                stats['harbor'] += harbor
                if 19117 <= line < 19147 or 19350 <= line < 19374:
                    # These samples belong to the two mounted qfly runs.
                    self.assertTrue(any(n == line and point == tuple(row['position'])
                                        for *_, frames in FLIGHTS for n, _, point in frames))
                    stats['flight'] += 1
                    continue
                origin, xyz = tuple(row['origin']), tuple(row['position'])
                when = row['timestamp'] - 1798560000.
                run = routes.get(sid)
                if not run or origin != run.origin:
                    if sid not in riders:
                        self.setUp()
                        riders[sid] = self.p
                    self.p = riders[sid]
                    self.home = self.p.actor.body
                    self.p.travel = movement.Travel.start(self.p.travel.limits, when-row['accepted_ms']/1000)
                    self.ride(scene, origin)
                    self.p.state['jump']['InWater'] = int(row['water'])
                    if row['water']:
                        self.p.travel.mount_changed(self.p, True)
                    run = routes[sid] = SimpleNamespace(origin=origin, player=self.p, corrected=False)
                    if line in (19150, 19375):
                        self.home.position = self.tw.get('spaces.s2040.navipoint', 50)['qinggong_coordinate']
                self.p, self.home = run.player, run.player.actor.body
                self.p.state['jump']['InWater'] = int(row['water'])
                t = self.p.travel
                if line == 14547:
                    # The recorded START/STOP pair now departs from a coach.
                    source = coach.departure(self.tw, scene, self.home.position)
                    self.assertIsNotNone(source)
                    self.assertIsNotNone(coach.same_map_landing(
                        self.tw, scene, self.home.position, xyz, origin_coach=source))
                    stats['coach'] += 1
                    continue
                if (run.corrected and math.dist(self.home.position, xyz) > 2*t.limits.burst
                        and math.dist(xyz, origin) < t.limits.burst):
                    with self.assertRaises(movement.MoveError):
                        self.move(when, xyz)
                    # Start the independent retry from the recorded correction.
                    self.home.position = origin
                    t.updated, t.remaining = when, t.limits.burst
                    stats['reset'] += 1
                    stats['harbor_reset'] += harbor
                    continue
                self.assertTrue(engine.prepare(scene, self.home.position, xyz), line)
                if (xyz[::2] == origin[::2] and xyz[1] > origin[1]
                        or line in (13427, 13430, 15076)):
                    with self.assertRaises(movement.MoveError, msg=line):
                        self.move(when, xyz)
                    stats['guards'] += 1
                    continue
                with self.subTest(line=line):
                    self.move(when, xyz)
                stats['paid'] += 1
                stats['harbor_paid'] += harbor
        self.assertEqual(stats, Counter(riding=2749, harbor=526, flight=14, coach=1, reset=50, dismounted=35,
                                        harbor_reset=22, guards=15, paid=2711, harbor_paid=490))
