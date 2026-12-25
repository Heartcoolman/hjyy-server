"""Owner property root for 世界首领 (TW 63.1.1.79). Server-only draft.

``hexm/common/property_define/avatar/world_boss.py`` WorldBossProp: the root and all
thirteen fields are OWN_CLIENT|PERSISTENT with these defaults. The client reads
boss_id (an entity id, default 0 there; empty bytes here), auction_allowed and
auction_deadline. sync/live.py and tw_permissions.py do not include this root yet;
until they do, services/world_boss.py writes nothing to it.
"""
from .avatar import KEEP, PRIVATE
from .schema import Rule

_OWN = PRIVATE | KEEP
ROOT = 'world_boss'
_COUNTERS = ('team_reward_num', 'gang_reward_num', 'jieri_rank_reward_num', 'jieri_reward_num',
             'jieri_nodead_reward_num', 'refresh_time', 'state', 'boss_pos',
             'auction_deadline', 'score', 'last_token_ts')
ROOTS = {
    ROOT: Rule(dict, _OWN, children={
        **{name: Rule(int, _OWN) for name in _COUNTERS},
        'boss_id': Rule(bytes, _OWN),
        'auction_allowed': Rule(bool, _OWN),
    }),
}


def defaults():
    return {**dict.fromkeys(_COUNTERS, 0), 'boss_id': b'', 'auction_allowed': False}


def initialize(data, tw):
    """Add missing client defaults in place. Never rewrites stored values."""
    root = data.setdefault(ROOT, {})
    for name, value in defaults().items():
        root.setdefault(name, value)
