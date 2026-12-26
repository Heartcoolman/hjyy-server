"""TW 63.1.1.79, server-only draft. Only owner roots are added.

common/property_define/{other_avatar,avatar}/pvp_state.py:12,13, safe_area.py:13,
qiecuo.py:20,21. Owner containers have mask 4106 or 10 even though individual
members also exist in other_avatar. avatar/dummy_stat.py:14,26 and
avatar/damage_stat.py:467 are distinct from the server-only TeamStat counters.
The latter travel as deltas via damage_stat_service._update_player_simple_data:851.
"""
from dataclasses import replace

from .avatar import KEEP, PRIVATE
from .schema import Flag, Rule

_OWNER = PRIVATE | KEEP
_SOUL = _OWNER | Flag.SOUL_NEED
PVP = dict(state=1, attack_mode=0, team_protection=True, guild_protection=True,
           alliance_protection=True, fightback_monster=False, fightback_player=False,
           team_fightback_monster=True, team_fightback_player=False)
SAFE = dict(in_safe_area=False, in_safe_area_peripheral=False, peripheral_related_safe_area=-1,
            leave_time=0, leave_type=0)
TRAINING = ('pv_type time_limit sum_damage sum_heal cnt_hit cnt_block cnt_cri ts_start ts_end '
            'inst_ts_start inst_skill_id inst_damage inst_heal').split()

PERMISSIONS_GROUPS = {
    'pvp_state': ('other_avatar/pvp_state.PVPStateProp', 'avatar/pvp_state.PVPStateProp'),
    'safe_area': ('other_avatar/safe_area.SafeAreaProp',),
    'qiecuo': ('other_avatar/qiecuo.QiecuoProp', 'avatar/qiecuo.QiecuoProp'),
    'dummy_stat_data': ('avatar/dummy_stat.StatHistoryProp',),
}


def _ints(names):
    return {field: Rule(int, PRIVATE) for field in names}


# avatar/__init__.py:798. TeamTaskData is a key -> player -> number bag.
# damage_stat_service:219..284 reads the owner from this bag and peers from deltas.
METRICS = ('damage', 'heal', 'taken_damage', 'taken_heal')
TEAM_STAT_FIELDS = (*METRICS, *('stat_' + k + '_ac' for k in METRICS),
                    *('stat_cumu_' + k for k in METRICS), 'stat_ts', 'stat_cumu_time',
                    'stat_ts_ac', 'stat_cumu_time_ac', 'stat_hide_self')
ROOTS = {
    'team_nostub_data': Rule(dict, PRIVATE | Flag.SOUL_NEED, children={
        k: Rule(dict, PRIVATE, keys=(bytes,), item=Rule(int, PRIVATE)) for k in TEAM_STAT_FIELDS}),
    'pvp_state': Rule(dict, _SOUL, children={k: Rule(type(v), _OWNER) for k, v in PVP.items()}),
    'safe_area': Rule(dict, _SOUL, children={
        k: Rule(type(v), PRIVATE if k != 'leave_time' else _OWNER) for k, v in SAFE.items()}),
    'qiecuo': Rule(dict, _OWNER, children={
        'is_in_qiecuo': Rule(bool, PRIVATE | Flag.SOUL_NEED),
        'battle_ids': Rule(dict, PRIVATE, keys=(bytes,), item=Rule(int, PRIVATE)),
        'cd_dict': Rule(dict, _SOUL, keys=(bytes,), item=Rule(int, _OWNER)),
    }),
    'dummy_stat_data': Rule(dict, _OWNER, children={
        **_ints(TRAINING),
        'skill_data': Rule(dict, PRIVATE, keys=(int,), item=Rule(
            dict, PRIVATE, children=_ints(('ID', 'count', 'sum_damage', 'sum_heal')))),
    }),
}

# team_follow_handler:36, team_handler:530,572 and team_service:423,430.
TEAM_MEMBER_CHILDREN = {'follow': Rule(int, PRIVATE)}
TEAM_REQUEST_CHILDREN = {
    'team_info': Rule(dict, PRIVATE, children={
        'leader_id': Rule(bytes, PRIVATE), 'tid': Rule(bytes, PRIVATE),
        'members': Rule(list, PRIVATE, item=Rule(dict, PRIVATE, children={
            'pid': Rule(bytes, PRIVATE), 'hostnum': Rule(int, PRIVATE)})),
    }),
}
TEAM_BASE_CHILDREN = {
    'limit_school': Rule(list, PRIVATE, item=Rule(int, PRIVATE)),
    'target_addition_info': Rule(dict, PRIVATE, children={
        'xiuwei_limit': Rule(dict, PRIVATE, keys=(int,), item=Rule(int, PRIVATE))}),
}
# avatar/damage_stat.py:108..174,208,296..372. c_* fields are server-only
# deltas within damage_stat_do_event. Owner properties only carry h_* totals.
_HISTORY = _ints(('h_val', 'h_max', 'h_cri', 'h_times'))
_PERSON = {**_HISTORY, 'No': Rule(int, PRIVATE), 'nickname': Rule(str, PRIVATE)}
DAMAGE_CHILDREN = {
    **_ints(('forbid_sync', 'hide_self', 'clear_self_stat_ts')),
    'initiate_skill_data': Rule(dict, PRIVATE, keys=(str, bytes), item=Rule(dict, PRIVATE, children={
        **_HISTORY, **_ints(('skill_id', 'type', 'is_buff')),
        'targets': Rule(dict, PRIVATE, keys=(bytes,), item=Rule(dict, PRIVATE, children=_PERSON)),
    })),
    'bear_data': Rule(dict, PRIVATE, keys=(str, bytes), item=Rule(dict, PRIVATE, children={
        **_PERSON, **_ints(('type', 'fromer_type')),
        'detail_data': Rule(dict, PRIVATE, keys=(str, bytes), item=Rule(dict, PRIVATE, children={
            **_HISTORY, **_ints(('No', 'type'))})),
    })),
}


def extend(schema):
    """Composable with P11-A trial task_data and other modules' team fields."""
    def added(rule, fields):
        return replace(rule, children={**rule.children, **fields})

    team = schema.children['team']
    base, members, requests = (team.children[k] for k in ('base', 'players_base', 'apply_data'))
    return added(schema, {
        **ROOTS,
        'team': added(team, {
            'base': added(base, TEAM_BASE_CHILDREN),
            'players_base': replace(members, item=added(members.item, TEAM_MEMBER_CHILDREN)),
            'apply_data': replace(requests, item=added(requests.item, TEAM_REQUEST_CHILDREN)),
        }),
        'damage_stat_data': added(schema.children['damage_stat_data'], DAMAGE_CHILDREN),
    })


def training():
    return dict(dict.fromkeys(TRAINING, 0), ts_end=1, skill_data={})


def restore(data):
    """Team membership, target health and training attempts never survive logout."""
    state = data.setdefault('pvp_state', {})
    for k, default in PVP.items():
        state.setdefault(k, default)
    data['safe_area'] = dict(SAFE, leave_time=data.get('safe_area', {}).get('leave_time', 0))
    qiecuo = data.setdefault('qiecuo', {})
    qiecuo.setdefault('cd_dict', {})
    qiecuo.update(is_in_qiecuo=False, battle_ids={})
    data['dummy_stat_data'] = training()
    data['team_nostub_data'] = {k: {} for k in TEAM_STAT_FIELDS}
    stats = data.setdefault('damage_stat_data', {})
    for field, rule in DAMAGE_CHILDREN.items():
        stats.setdefault(field, rule.kind())
    return data
