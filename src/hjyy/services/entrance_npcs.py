"""Stationary entrance NPCs that client 前往 routes walk to (TW 63.1.1.79). server-only draft.

Client evidence:
- npcs[lesson teacher].button_1_function 300 with button_1_params (school,) opens the
  school lesson panel (master_task); spaces.s{school map}.npc holds one is_loaded
  point per teacher. The 前往 of a lesson walks to it (云梦: npcs[2034] at
  spaces.s8.npc[2]).
- npcs[406006/406007].button_1_function 6 with button_1_params (2040,)/(2050,) sends
  apply_enter_space for the dungeon; spaces.s5.npc[24/25] are 羡鱼港入口/万劫山庄入口.
- spaces.s21.npc[646] → 417001 has the same function for 2085/2086/2087.
  [904] → 417003 function 1121 invokes npc_func.open_single_dmj:924 (solo,
  DMJ_SINGLE_ENTRANCE). The coach arrival alone does not enter either instance.
- BattleNpc dialogs list only positive chat.avail_chat_options (npc_talk.py:1147).
- npcs.button_1_function 51 opens the divination choice (每日一卦 tellers);
  resident_icon_function 6 with values 4271..4274 opens 行当 selection in 百川客栈.
- spaces.s7.npc[300339] is 甄高傲. The expression result sends his AOI id.
- Jinling watchmen at 282..285 use button_1_function 14 and goto 3948..3951.
  SERVER_DRAFT_POLICY: use their archived initial poses until patrol timing
  can be verified. Only the current speaker can authorize a watch round.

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
    (21, 646, 417001, DUNGEON, (2085,)),
    (21, 904, 417003, ('button_1_function', 1121, 'button_1_params'), None),
    # fuyuan_draw_param[1] tellers in its own order.
    (7, 198, 408031, DIVINE, None), (7, 126, 303210, DIVINE, None), (11, 189, 18008, DIVINE, None),
    (8, 226, 18009, DIVINE, None), (5, 753, 18010, DIVINE, None), (12, 165, 18011, DIVINE, None),
    (5, 754, 18024, DIVINE, None), (17, 133, 18025, DIVINE, None), (10, 216, 18026, DIVINE, None),
    (21, 30, 14372, DIVINE, None),
    # identity_new_choose.xhd_npc in 百川客栈.
    (230018, 26, 98023, RECRUIT, 4271), (230018, 27, 98024, RECRUIT, 4272),
    (230018, 28, 98025, RECRUIT, 4273), (230018, 29, 98026, RECRUIT, 4274),
)

# tasks.finish_npc_no/task_npc_world + finish_task_dialogs.type=2. The
# task dialog is independent of any resident shop or school buttons.
# 87424/87426's 102034 and 31458/31459's 528971/528972 are create_local_npc
# only. 87009 (2166) and 31456 (408031) already appear in POINTS above.
TASK_POINTS = (
    (87423, 46, 32, 452001), (87427, 46, 73, 452038),
    (87013, 10, 24, 401), (87017, 8, 1, 2033), (87021, 17, 1, 14101),
    (87025, 12, 1, 14001), (87029, 23, 1, 15200), (87033, 30, 20, 19185),
    (87037, 37, 1, 42068), (87041, 43, 8, 446067),
    (50400, 7, 167, 501), (50405, 7, 1394, 15857),
)


def _task_points(tw):
    for task, scene, serial, number in TASK_POINTS:
        row = tw.get('tasks', task)
        if (row.get('finish_npc_no') != number or row.get('task_npc_world') != scene
                or number in row.get('create_local_npc', ())
                or tw.get('finish_task_dialogs', task).get('type') != 2):
            raise TableError('tasks', task, reason='unverified_entrance_npc')
        yield scene, serial, number, ('npc_id', number, 'event_npc_created'), None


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
    from . import p11_team_dummy, p11_guild_bandit_pve
    result = {}
    for scene, serial, number, kind, param in (*POINTS, *_task_points(scenes.tw),
                                              *p11_team_dummy.entrances(scenes.tw)):
        point, npc = verify(scenes, scene, serial, number, kind, param)
        battle = npc.get('is_battle_type') == 1
        entity = app.entity('BattleNpc' if battle else 'Npc', new_id())
        data = {'No': number, 'serial_id': serial}
        if battle:
            options = {1: 1} if npc.get('button_1_function') else {}
            data['chat'] = {'avail_chat_options': options}
        else:
            data['base'] = {'GraphParameters': {}}
        actor = Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                      Stationary(point['position'], point['yaw']), serial, number)
        result.setdefault(scene, {})[actor.guid] = actor
    if 'spaces.s11000.monster' in scenes.tw.rows:
        p11_guild_bandit_pve.add_entrances(app, scenes, result)
    if 'goto_btn_config' in scenes.tw.rows:
        for serial in range(282, 286):
            row = scenes.tw.get('spaces.s7.npc', serial)
            number = row['npc_no']
            npc = scenes.tw.get('npcs', number)
            if (row.get('is_loaded') != 1 or npc.get('is_battle_type') != 1
                    or npc.get('button_1_function') != 14):
                raise TableError('spaces.s7.npc', serial, reason='unverified_watchman')
            entity = app.entity('BattleNpc', new_id())
            data = dict(No=number, serial_id=serial, chat=dict(avail_chat_options={1: 1}))
            result.setdefault(7, {})[entity.guid] = Actor(
                entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                Stationary(row['position'], row['orientation']), serial, number)
    if 'world_common_trigger_info' in scenes.tw.rows:
        row = scenes.tw.get('spaces.s7.npc', 300339)
        if (row.get('is_loaded') != 1 or row.get('npc_no') != 102004
                or scenes.tw.get('npcs', 102004).get('is_battle_type')):
            raise TableError('spaces.s7.npc', 300339, reason='unverified_expression_critic')
        entity = app.entity('Npc', new_id())
        data = dict(No=row['npc_no'], serial_id=row['serial_id'], base=dict(GraphParameters={}))
        result.setdefault(7, {})[entity.guid] = Actor(
            entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
            Stationary(row['position'], row['orientation']), row['serial_id'], row['npc_no'])
    return result
