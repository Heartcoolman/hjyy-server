"""TW 63.1.1.79 ordinary 华山论剑 root. server-only draft.

hexm/common/property_define/avatar/lunjian.py LunjianProp: every one of the
35 fields is OWN_CLIENT|PERSISTENT (flag_mask 10) and the avatar root
`lunjian` is flag_mask 10 too. other_avatar/lunjian.py adds score_level (12)
and is_in_lunjian (4108) for nearby players. These two extra fields
stay unexposed here. See GAPS in
services/lunjian.py. CustomMapType/CustomListType element shapes are never
written by this module and are declared conservatively as int maps/lists.
"""
from copy import deepcopy

from .avatar import KEEP, PRIVATE
from .schema import Rule

ROOT = 'lunjian'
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


def _rule(kind):
    if kind is dict:
        return _INT_MAP
    if kind is list:
        return Rule(list, _OWNER, item=Rule(int, _OWNER))
    return Rule(kind, _OWNER)


LUNJIAN = Rule(dict, _OWNER, children={name: _rule(kind) for name, kind, _ in FIELDS})
ROOTS = {ROOT: LUNJIAN}


def blank():
    return {name: deepcopy(default) for name, _, default in FIELDS}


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
    return data


def clear_stale_match(data):
    """The queue and arenas live in memory only. No old session may resume them."""
    root = data[ROOT]
    root['is_in_map'] = 0
    root['match_time'] = 0
    return data


def restore(data, tw):
    return clear_stale_match(initialize(data, tw))
