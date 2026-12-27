"""TW 63.1.1.79 property_define/avatar and other_avatar. server-only draft.

The root in avatar/__init__.py is owner-only, even when an inherited field
has ALL_CLIENTS. In particular, a room never reveals another player's bag.
battle_team is transient. Its membership and the per-player result ledger
are recovered from SQLite. Private battle HP is never saved into attr.
"""
from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Flag, Rule
from .teams import MEMBER

OWN = PRIVATE | KEEP
LOCAL = Flag.SERVER_ONLY | KEEP
OTHER = PUBLIC | KEEP
SOUL = Flag.SOUL_NEED


def _fields(names, kind=int, flags=OWN):
    return {key: Rule(kind, flags) for key in names.split()}


def _map(key=int, kind=int, flags=OWN):
    return Rule(dict, flags, keys=(key,), item=Rule(kind, flags))


def _list(kind, flags=OWN):
    return Rule(list, flags, item=Rule(kind, flags))


def _sides(flags):
    return {key: _list(bytes if key.endswith('pids') else int, flags)
            for key in ('battle_pids', 'battle_to_pids', 'battle_hostnums', 'battle_to_hostnums')}


# arena_service.py:212,612 and property_define/{other_avatar,avatar}/arena.py.
# Merge into sync.lunjian.ARENA_RULE without replacing its score counters.
ARENA_CHILDREN = {
    **_fields('is_in_battle is_in_prepare', bool, OTHER | SOUL),
    'arena_type': Rule(str, OWN | SOUL),
    'prepare_end_time': Rule(int, OWN | SOUL),
    'pos_idx': Rule(int, OTHER | SOUL),
    'team_pids': _list(bytes, OTHER),
    **_fields('battle_time round_end battle_round'),
}

FAIR = Rule(dict, OWN, children={
    **_fields('score is_in_map day_finish_num has_reward last_finish_time match_time '
              'battle_idx wei day_finish_num_1 has_reward_1 last_finish_time_1'),
    'is_in_fair_lunjian': Rule(bool, OTHER | SOUL),
    'map_pvp_type': Rule(str, OWN),
    'battle_tid': Rule(bytes, OWN),
    'teji': _map(),  # fair_lunjian_buff_manager.py:41 {teji_no: zero-based position}
    **_sides(OWN),
})


# BattleTeamBaseProp extends team.TeamProp. The client reads members and
# players_base, then base.{win_tag,map_level,...} (battle_team_base.py:21–67).
def _duel_team():
    return Rule(dict, PRIVATE, children={
        **_fields('team_id leader_id', bytes, PRIVATE),
        **_fields('capacity combo_win', int, PRIVATE),
        'members': _list(bytes, PRIVATE),
        'players_base': Rule(dict, PRIVATE, keys=(bytes,), item=Rule(dict, PRIVATE, children={
            **MEMBER.children,
            **_fields('win_battle_times battle_times', int, PRIVATE),
            'locked': Rule(bool, PRIVATE),
        })),
        'base': Rule(dict, PRIVATE, children={
            **_fields('map_level win_tag last_win_tag battle_team_score delta_score '
                      'max_map_level combo_win seq_num', int, PRIVATE),
            'battle_team_name': Rule(str, PRIVATE),
            'team_id': Rule(bytes, PRIVATE),
        }),
    })


def _field(new=False):
    flags = PRIVATE if new else OWN
    fields = {
        **_fields('is_in_map match_time season_score week_refresh_time reward_time '
                  'reward_day_limit attend_num leave_time'),
        **_fields('in_heal', bool, flags),
        **_fields('is_in_battle battlefield_id battlefield_idx', int, OTHER),
        **_fields('prepare_end_time kill_num kill_time', int, flags),
        'buffs': _map(flags=flags),
        'fire_scores': _map(bytes, flags=flags),
        'person_scores': _map(bytes, flags=flags),
        'person_nicknames': _map(bytes, str, flags),
        'person_schools': _map(bytes, flags=flags),
        'person_body_types': _map(bytes, flags=flags),
        'fire_state_new': _map(int, bytes, PRIVATE),
        'fire_collect_time_new': _map(flags=PRIVATE),
        'effective_buffs': _map(flags=PRIVATE),
        **_sides(flags),
    }
    if not new:
        fields.update(_fields('score week_score_limit has_boss fire_collect_time'))
        # battle_field_service.get_collect_state:786 compares '0'..'5' and player IDs.
        fields['fire_state'] = Rule(bytes, OWN)
    return Rule(dict, OWN, children=fields)


# avatar/chiji.ChijiProp:28, BagHandler.equip_item:48 and
# get_all_bag_items:258. IDs are scoped to this match and cannot be stored.
_GROUND_ITEM = Rule(dict, PRIVATE, children={
    'ID': Rule(str, PRIVATE), **_fields('No wc index bind durability durability_max', int, PRIVATE),
})
CHIJI = Rule(dict, OWN, children={
    **_fields('feiting_begin_time kill_num survial_time duquan_time live_num feiting_num '
              'attend_num route_id season_score season_score_level max_season_score_level '
              'battlefield_score rank reward_No season_refresh_time new_season_score '
              'new_season_score_time'),
    **_fields('first_season_level new_season_score_tag', bool),
    **_fields('camp_id bag_capacity', int, PRIVATE),
    **_fields('is_in_chiji fake_dead is_in_feiting', bool, OTHER),
    'state': Rule(str, OWN),
    'center_pos': Rule(list, OWN, item=_list(float)),
    'flag_pos': _list(float, OTHER),
    'quick_launch_bar': _map(flags=PRIVATE),
    'equip_stuffs_data': Rule(dict, PRIVATE, keys=(str,), item=_GROUND_ITEM),
    'backup_equip': _GROUND_ITEM,
    'chiji_stuffs_data': Rule(dict, PRIVATE, keys=(str,), item=Rule(
        dict, PRIVATE, children={'ID': Rule(str, PRIVATE),
                                  **_fields('No wc wrap_count index', int, PRIVATE)})),
})


def _npc_bag(flags):
    return Rule(dict, flags, keys=(str,), item=Rule(
        dict, flags, children={'ID': Rule(str, flags),
                               **_fields('No npc_type text_no state', int, flags)}))


ROOTS = {
    # avatar/__init__.py:847, other_avatar/faction.py:13. This camp has
    # local match lifetime only; it is never written back to a character.
    'faction': Rule(dict, PRIVATE, children={'camp': Rule(int, PRIVATE)}),
    'fair_lunjian': FAIR,
    'battle_team': Rule(dict, PRIVATE, children={
        'battle_team_1v1': _duel_team(), 'battle_team_3v3': _duel_team(),
    }),
    'school_pvp': Rule(dict, OWN, children={
        'day_time': Rule(int, OWN), 'select_schools': _list(int),
    }),
    'battlefield': _field(),
    'battlefield_new': _field(True),
    'battlefield_moba': Rule(dict, OWN, children={
        **_fields('is_in_map match_time season_score week_refresh_time attend_num '
                  'leave_time battlefield_reward_times_weekly total_kill_num season_kill_num'),
        **_sides(PRIVATE),
    }),
    'chiji': CHIJI,
    'match': Rule(dict, OWN, children={
        'match_dict': _map(flags=PRIVATE | SOUL),
        'battle_pids': _list(bytes, PRIVATE | SOUL),
        'battle_to_pids': _list(bytes, PRIVATE | SOUL),
        'match_idx': Rule(int, PUBLIC),
    }),
    'treasure_data': Rule(dict, OWN, children={
        **_fields('mine_count_day mine_count_leader ts_last_mine'),
        'is_active': Rule(bool, PRIVATE),
    }),
    'treasure_cave_data': Rule(dict, PRIVATE, children={'npcs': _npc_bag(PRIVATE)}),
    'p11_hunt': _npc_bag(LOCAL),
    # SERVER_DRAFT_POLICY: only local accounting is kept here. Never project it.
    'p11_pvp': Rule(dict, LOCAL, children={
        key: _map(str, int, LOCAL) for key in ('1v1', '3v3', 'chiji', 'battlefield_moba', 'bonus_1v1', 'bonus_3v3')
    }),
}

PERMISSIONS_GROUPS = {
    'arena': ('other_avatar/arena.ArenaProp', 'avatar/arena.ArenaProp'),
    'faction': ('other_avatar/faction.Faction', 'avatar/faction.Faction'),
    'battle_team': ('avatar/battle_team.BattleTeamProp',),
    'school_pvp': ('avatar/school_pvp.SchoolPVPProp',),
    'battlefield_moba': ('avatar/battlefield_moba.BattlefieldMobaProp',),
    'treasure_data': ('avatar/treasure_hunt.TreasureHuntProp',),
    'treasure_cave_data': ('avatar/treasure_cave.TreasureCaveProp',),
}
for _root, _class in (('fair_lunjian', 'FairLunjianProp'), ('battlefield', 'BattlefieldProp'),
                      ('battlefield_new', 'BattlefieldNewProp'), ('chiji', 'ChijiProp'),
                      ('match', 'MatchProp')):
    PERMISSIONS_GROUPS[_root] = (f'other_avatar/{_root}.{_class}', f'avatar/{_root}.{_class}')


def _blank(children):
    return {name: rule.kind() for name, rule in children.items()}


def clear_room(data, root):
    """Restore transient client fields on login, cancellation and departure."""
    fields = _blank(ROOTS[root].children)
    if root == 'battlefield_moba':
        data['faction'] = {'camp': 0}
    if root == 'fair_lunjian':
        fields.update(score=1000, battle_idx=1)
        data.setdefault('arena', {}).update(_blank(ARENA_CHILDREN))
    elif root == 'chiji':
        fields.update(state='wait', season_score=1000, season_score_level=1,
                      max_season_score_level=1, is_in_feiting=True, new_season_score=-1)
        data['match'] = dict(match_dict={}, battle_pids=[], battle_to_pids=[], match_idx=-1)
    else:
        fields['season_score'] = 1000
        if root == 'battlefield':
            fields['fire_state'] = b'0'
    saved = data.setdefault(root, {})
    keep = ('score', 'season_score', 'season_score_level', 'max_season_score_level',
            'day_finish_num', 'day_finish_num_1', 'has_reward', 'has_reward_1',
            'last_finish_time', 'last_finish_time_1', 'week_score_limit', 'week_refresh_time',
            'attend_num', 'reward_day_limit', 'reward_time', 'leave_time', 'rank', 'reward_No',
            'battlefield_score', 'battlefield_reward_times_weekly', 'total_kill_num',
            'season_kill_num', 'season_refresh_time', 'new_season_score',
            'new_season_score_time', 'first_season_level', 'new_season_score_tag')
    for key, value in fields.items():
        if key not in keep or key not in saved:
            saved[key] = value


def restore(data):
    from hjyy.services.p11_treasure_guild_war import restore_treasure
    restore_treasure(data)
    for root in ('fair_lunjian', 'battlefield', 'battlefield_new', 'battlefield_moba', 'chiji'):
        clear_room(data, root)
    schools = data.setdefault('school_pvp', {})
    schools.setdefault('select_schools', [])
    schools.setdefault('day_time', 0)
    ledger = data.setdefault('p11_pvp', {})
    for mode in ('1v1', '3v3', 'chiji', 'battlefield_moba', 'bonus_1v1', 'bonus_3v3'):
        ledger.setdefault(mode, {})
    data['battle_team'] = {key: _blank(rule.children)
                           for key, rule in ROOTS['battle_team'].children.items()}
    return data


# property_define/interactcom_entity/__init__.py, InteractComEntity.sys_d:34,
# BattleGroundsService.check_box_contain_item:968. Public to this room's AOI.
BOX = Rule(dict, PUBLIC, children={
    # Despite the schema's placeholder default 0, InteractComEntity.__init__:38
    # passes No to interactcom_consts.get_type_no_from_state_no:116 (split('_')).
    'No': Rule(str, PUBLIC),
    **_fields('Origin_No com_serial_id', int, PUBLIC),
    'chiji_stuffs': _map(flags=PUBLIC),
})


# common_play/__init__.Properties:13, WanFa.No:21. Only module 25 is
# bound to a local room. No general-purpose event relay.
COMMON_PLAY = Rule(dict, PUBLIC, children={
    'No': Rule(int, PUBLIC),
    'wanfa_data': Rule(dict, PUBLIC, children={'No': Rule(int, PUBLIC)}),
})
WARCRAFT = Rule(dict, PUBLIC, children={
    'No': Rule(str, PUBLIC),
    **_fields('Origin_No com_serial_id', int, PUBLIC),
})
