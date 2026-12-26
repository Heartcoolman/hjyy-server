"""TW 63.1.1.79, server-only draft. Owner permissions from property_define/avatar.

battle_watching.BattleWatchingProp, meditate.MeditateProp, pvp_level.PVP_Level_Prop,
chat.Chat, school_play.SchoolPlayProp and school_pvp.SchoolPVPProp. The UI reads
donate_need_map[type][slot] as [level_idx, option_idx] (master_donate_js:222).
Only a public watch flag may reach a peer (other_avatar/player_base:28).
"""
from dataclasses import replace

from .avatar import KEEP, PRIVATE, PUBLIC, SERVER
from .schema import Flag, Rule

OWN = PRIVATE | KEEP
HIDDEN = KEEP | SERVER
INT = Rule(int, OWN)
MAP = Rule(dict, OWN, keys=(int,), item=INT)
LOCAL = 'b2_pvp_social'


def _ints(names, flags=OWN):
    return dict.fromkeys(names.split(), Rule(int, flags))


ROOTS = {
    LOCAL: Rule(dict, HIDDEN, children={
        **_ints('day week seat start pulse expiry spot since events report_count '
                'bail_begin last_self_chat last_event task_refresh', HIDDEN),
        'claims': Rule(dict, HIDDEN, keys=(str,), item=Rule(int, HIDDEN)),
        'refreshes': Rule(dict, HIDDEN, keys=(int,), item=Rule(int, HIDDEN)),
        'mentors': Rule(dict, HIDDEN, keys=(bytes,), item=Rule(str, HIDDEN)),
        'answers': Rule(dict, HIDDEN, keys=(str,), item=Rule(int, HIDDEN)),
    }),
    'battle_watching': Rule(dict, OWN, children={
        'watch_tid': Rule(bytes, OWN), 'arena_watch_space_id': Rule(bytes, OWN),
        'watch_battle_ids': Rule(dict, OWN, keys=(bytes,), item=Rule(bytes, OWN)),
        'watch_hostnums': Rule(dict, OWN, keys=(bytes,), item=INT)}),
    'meditate': Rule(dict, OWN, children={
        'record_ts': Rule(int, KEEP), 'cur_resorts': MAP, 'resorts_duration': MAP}),
}
PERMISSIONS_GROUPS = {
    'battle_watching': ('avatar/battle_watching.BattleWatchingProp',),
    'meditate': ('avatar/meditate.MeditateProp',),
}
FIELDS = {
    'base': {'in_battle_watching': Rule(int, PUBLIC | KEEP | Flag.SOUL_NEED)},
    'chat': {**_ints('is_chat_forbiden forbid_end_time forbid_count last_forbid_begin_time '
                     'chat_bail_silver chat_bail_repay_time chat_forbid_bail_ts'),
             'del_chat_record': Rule(dict, OWN, keys=(bytes,), item=INT)},
    'pvp_level': {
        **_ints('pvp_score pvp_level pvp_last_refresh battle_pass_level battle_pass_season '
                'battle_pass_vip battle_pass_score'),
        'pvp_tasks': Rule(dict, OWN, keys=(int,), item=Rule(dict, OWN, children=
            _ints('step finish refresh reward'))),
        'pvp_box': Rule(dict, OWN, children=_ints('box_id score')),
        'battle_pass_reward': MAP,
        'battle_pass_selected_reward': MAP,
    },
    'school_play': {
        'donate_level': MAP,
        'donate_need_map': Rule(dict, OWN, keys=(int,), item=Rule(
            list, OWN, item=Rule(list, OWN, item=INT))),
        'donate_hand_map': Rule(dict, OWN, keys=(int,), item=Rule(
            list, OWN, item=Rule(bool, OWN))),
        'small_game_times': MAP, 'code_time': INT,
    },
    'school_pvp': _ints('map_time battle_num is_in_map score win_num fail_num npc_no'),
}


def extend(schema):
    children = {**schema.children, **ROOTS}
    for name, fields in FIELDS.items():
        root = children[name]
        children[name] = replace(root, children={**root.children, **fields})
    return replace(schema, children=children)


def restore(data):
    data.setdefault(LOCAL, {})
    data.setdefault('battle_watching', {})
    data.setdefault('meditate', dict(cur_resorts={}, resorts_duration={}))
    return data
