"""TW 63.1.1.79 ordinary 华山论剑 root. server-only draft.

hexm/common/property_define/avatar/lunjian.py LunjianProp: every one of the
35 fields is OWN_CLIENT|PERSISTENT (flag_mask 10) and the avatar root
`lunjian` is flag_mask 10 too. That class derives from other_avatar/lunjian.py,
which adds score_level (12) and is_in_lunjian (4108). lunjian_main.py:260,315
read the owner's own lunjian.score_level, so it is sent to the owner only;
nearby players still receive neither field. See GAPS in services/lunjian.py.

win_1..win_10 are {'total', 'win'} maps (lunjian_service.py:226 get_win_rate).
The other CustomMapType/CustomListType shapes are declared as int maps/lists.

avatar/arena.py ArenaProp declares season_score (200, flag 10). Rank
self_data_helper.py:180 reads arena.last_finish_time, absent from both
ArenaProp declarations. Keep that participation marker server-only.
"""
from copy import deepcopy

from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

ROOT = 'lunjian'
ARENA = 'arena'
_OWNER = PRIVATE | KEEP
_INT_MAP = Rule(dict, _OWNER, keys=(int,), item=Rule(int, _OWNER))

# (field, kind, default) in property_define order.
FIELDS = (
    ('score', int, 1000), ('max_score', int, 1000), ('last_max_score', int, 1000),
    ('last_score', int, 1000), ('is_in_map', int, 0), ('is_pause', bool, False),
    ('day_finish_num', int, 0), ('has_reward', int, 0), ('last_finish_time', int, 0),
    *((f'win_{n}', dict, {}) for n in range(1, 11)),
    ('match_time', int, 0), ('map_delay', int, 0), ('update_rank', bool, False),
    ('is_win', bool, False), ('reward_param', list, []), ('season_refresh_time', int, 0),
    ('season_month_num', int, 0), ('score_level_reward', dict, {}),
    ('current_level_map', int, 1), ('dec_score_tag', bool, False), ('delta_score', int, 0),
    ('is_score_level_up', bool, False), ('continuous_win', int, 0), ('continuous_lose', int, 0),
    ('lock', bool, False), ('fail_protect_times', int, 0),
)
# From the base class other_avatar/lunjian.py LunjianProp.
INHERITED = (('score_level', int, 1), ('is_in_lunjian', bool, False))
ARENA_FIELDS = ('arena_score', 'week_arena_score', 'lunjian_week_arena_score',
                'fair_lunjian_week_arena_score', 'buy_week_arena_score', 'arena_score_refresh_time')
_WIN = Rule(dict, _OWNER, children={key: Rule(int, _OWNER) for key in ('total', 'win')})


def _rule(kind):
    if kind is dict:
        return _INT_MAP
    if kind is list:
        return Rule(list, _OWNER, item=Rule(int, _OWNER))
    return Rule(kind, _OWNER)


LUNJIAN = Rule(dict, _OWNER, children={
    name: _WIN if name.startswith('win_') else _rule(kind)
    for name, kind, _ in (*FIELDS, *INHERITED)})
ARENA_RULE = Rule(dict, _OWNER, children={
    **{name: Rule(int, _OWNER) for name in ARENA_FIELDS},
    # avatar/arena.py:34-35, arena_top.py:255, arena_service.py:140.
    'battle_ids': Rule(dict, _OWNER, keys=(bytes,), item=Rule(str, _OWNER)),
    'battle_hostnums': Rule(dict, _OWNER, keys=(bytes,), item=Rule(int, _OWNER)),
    'season_score': Rule(int, _OWNER),
    'last_finish_time': Rule(int, SERVER | KEEP),
})
ROOTS = {ROOT: LUNJIAN, ARENA: ARENA_RULE}


def blank():
    return {name: deepcopy(default) for name, _, default in (*FIELDS, *INHERITED)}


def initialize(data, tw):
    """Add missing fields only. Use restore() for a fresh login.

    lunjian[*].init_score is the same 1000 as the property default; refuse
    to start against a table generation that says otherwise.
    """
    for key in (1, 1005, 1066):
        if tw.get('lunjian', key).get('init_score') != 1000:
            from hjyy.services.tables import TableError
            raise TableError('lunjian', key, field='init_score', reason='default_mismatch')
    root = data.setdefault(ROOT, blank())
    for name, value in blank().items():
        root.setdefault(name, value)
    arena = data.setdefault(ARENA, {})
    arena.setdefault('battle_ids', {})
    arena.setdefault('battle_hostnums', {})
    arena.setdefault('season_score', tw.get('arena', 1)['season_score'])
    arena.setdefault('last_finish_time', 0)
    for name in ARENA_FIELDS:
        arena.setdefault(name, 0)
    return data


def clear_stale_match(data):
    """The queue and arenas live in memory only. No old session may resume them."""
    root = data[ROOT]
    root['is_in_map'] = 0
    root['match_time'] = 0
    root['is_in_lunjian'] = False
    data[ARENA].update(battle_ids={}, battle_hostnums={})
    return data


def restore(data, tw):
    return clear_stale_match(initialize(data, tw))
