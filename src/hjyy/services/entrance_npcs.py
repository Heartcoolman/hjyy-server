"""Stationary entrance NPCs that client 前往 routes walk to (TW 63.1.1.79). server-only draft.

Client evidence:
- npcs[lesson teacher].button_1_function 300 with button_1_params (school,) opens the
  school lesson panel (master_task); spaces.s{school map}.npc holds one is_loaded
  point per teacher. The 前往 of a lesson walks to it (云梦: npcs[2034] at
  spaces.s8.npc[2]).
- npcs[406006/406007].button_1_function 6 with button_1_params (2040,)/(2050,) sends
  apply_enter_space for the dungeon; spaces.s5.npc[24/25] are 羡鱼港入口/万劫山庄入口.
- BattleNpc dialogs list only positive chat.avail_chat_options (npc_talk.py:1147).
- npcs.button_1_function 51 opens the divination choice (每日一卦 tellers);
  resident_icon_function 6 with values 4271..4274 opens 行当 selection in 百川客栈.

Server policy: only these reviewed rows are placed, visible to everyone in the
scene. No other timed, local or event actor is created.
"""
from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC

from .tables import TableError
from .visibility import Actor, Stationary

# (template button or icon field, its function, param field)
LESSON = ('button_1_function', 300, 'button_1_params')
DUNGEON = ('button_1_function', 6, 'button_1_params')
DIVINE = ('button_1_function', 51, 'button_1_params')
RECRUIT = ('resident_icon_function', 6, 'resident_icon_value')
# (scene, serial, npc, kind, expected param)
POINTS = (
    (10, 2, 402, LESSON, (2,)), (8, 2, 2034, LESSON, (3,)), (11, 19, 2166, LESSON, (1,)),
    (12, 47, 14005, LESSON, (5,)), (17, 23, 14120, LESSON, (4,)), (23, 24, 15204, LESSON, (6,)),
    (30, 113, 19193, LESSON, (7,)), (37, 7, 42074, LESSON, (8,)), (43, 5, 446064, LESSON, (9,)),
    (46, 33, 452002, LESSON, (10,)),
    (5, 24, 406006, DUNGEON, (2040,)), (5, 25, 406007, DUNGEON, (2050,)),
    # fuyuan_draw_param[1] tellers in its own order.
    (7, 198, 408031, DIVINE, None), (7, 126, 303210, DIVINE, None), (11, 189, 18008, DIVINE, None),
    (8, 226, 18009, DIVINE, None), (5, 753, 18010, DIVINE, None), (12, 165, 18011, DIVINE, None),
    (5, 754, 18024, DIVINE, None), (17, 133, 18025, DIVINE, None), (10, 216, 18026, DIVINE, None),
    (21, 30, 14372, DIVINE, None),
    # identity_new_choose.xhd_npc in 百川客栈.
    (230018, 26, 98023, RECRUIT, 4271), (230018, 27, 98024, RECRUIT, 4272),
    (230018, 28, 98025, RECRUIT, 4273), (230018, 29, 98026, RECRUIT, 4274),
)


def verify(scenes, scene, serial, number, kind, param):
    """The point pose, after checking the row and its template button or icon."""
    point = scenes.point(scene, serial)
    row = scenes.tw.get(f'spaces.s{scene}.npc', serial)
    npc = scenes.tw.get('npcs', number)
    field, function, param_field = kind
    if (point['npc'] != number or point['is_loaded'] != 1 or row.get('rebirth_type', 1) != 1
            or any(k in row for k in ('load_time', 'destroy_time', 'lifelong_time'))
            or npc.get(field) != function or npc.get(param_field) != param):
        raise TableError(f'spaces.s{scene}.npc', serial, reason='unverified_entrance_npc')
    return point, npc


def actors(app, scenes):
    """{scene: {guid: Actor}} for one table generation."""
    result = {}
    for scene, serial, number, kind, param in POINTS:
        point, npc = verify(scenes, scene, serial, number, kind, param)
        battle = npc.get('is_battle_type') == 1
        entity = app.entity('BattleNpc' if battle else 'Npc', new_id())
        data = {'No': number, 'serial_id': serial}
        if battle:
            data['chat'] = {'avail_chat_options': {1: 1}}
        else:
            data['base'] = {'GraphParameters': {}}
        actor = Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                      Stationary(point['position'], point['yaw']), serial, number)
        result.setdefault(scene, {})[actor.guid] = actor
    return result
