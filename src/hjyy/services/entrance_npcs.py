"""Stationary entrance NPCs that client 前往 routes walk to (TW 63.1.1.79). server-only draft.

Client evidence:
- npcs[lesson teacher].button_1_function 300 with button_1_params (school,) opens the
  school lesson panel (master_task); spaces.s{school map}.npc holds one is_loaded
  point per teacher. The 前往 of a lesson walks to it (云梦: npcs[2034] at
  spaces.s8.npc[2]).
- npcs[406006/406007].button_1_function 6 with button_1_params (2040,)/(2050,) sends
  apply_enter_space for the dungeon; spaces.s5.npc[24/25] are 羡鱼港入口/万劫山庄入口.
- BattleNpc dialogs list only positive chat.avail_chat_options (npc_talk.py:1147).

Server policy: only these reviewed rows are placed, visible to everyone in the
scene. No other timed, local or event actor is created.
"""
from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC

from .tables import TableError
from .visibility import Actor, Stationary

LESSON, DUNGEON = 300, 6
# (scene, serial, npc, button function, button param)
POINTS = (
    (10, 2, 402, LESSON, 2), (8, 2, 2034, LESSON, 3), (11, 19, 2166, LESSON, 1),
    (12, 47, 14005, LESSON, 5), (17, 23, 14120, LESSON, 4), (23, 24, 15204, LESSON, 6),
    (30, 113, 19193, LESSON, 7), (37, 7, 42074, LESSON, 8), (43, 5, 446064, LESSON, 9),
    (46, 33, 452002, LESSON, 10),
    (5, 24, 406006, DUNGEON, 2040), (5, 25, 406007, DUNGEON, 2050),
)


def verify(scenes, scene, serial, number, function, param):
    """The point pose, after checking the row and its template button."""
    point = scenes.point(scene, serial)
    row = scenes.tw.get(f'spaces.s{scene}.npc', serial)
    npc = scenes.tw.get('npcs', number)
    if (point['npc'] != number or point['is_loaded'] != 1 or row.get('rebirth_type', 1) != 1
            or any(k in row for k in ('load_time', 'destroy_time', 'lifelong_time'))
            or npc.get('button_1_function') != function or npc.get('button_1_params') != (param,)):
        raise TableError(f'spaces.s{scene}.npc', serial, reason='unverified_entrance_npc')
    return point, npc


def actors(app, scenes):
    """{scene: {guid: Actor}} for one table generation."""
    result = {}
    for scene, serial, number, function, param in POINTS:
        point, npc = verify(scenes, scene, serial, number, function, param)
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
