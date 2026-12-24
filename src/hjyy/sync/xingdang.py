"""行当 (new identity) and daily divination roots. server-only draft.

Evidence: TW 63.1.1.79 avatar property schema. identity and fuyuan_data are
flag 10 (OWN_CLIENT|PERSISTENT); the fields are declared by
other_avatar/identity.IdentityProp, avatar/identity.IdentityProp and
avatar/fuyuan.FuyuanProp (ts_refresh is SERVER_ONLY). Only written fields are
declared. identity.new_identity is ALL_CLIENTS in the archive; this draft keeps it
owner-only, so other players do not see it yet.
"""
import time

from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

IDENTITY = 'identity'
FUYUAN = 'fuyuan_data'
SYNC = PRIVATE | KEEP
HIDDEN = SERVER | KEEP

_INT = Rule(int, SYNC)

ROOTS = {
    IDENTITY: Rule(dict, SYNC, children={
        'new_identity': _INT,
        'history_new_identity': Rule(list, SYNC, item=_INT),
        'version_two_switch_times': _INT,
        'new_identity_change_cd': _INT,
        'new_identity_jingli': _INT,
        'jingli_last_check_ts': _INT,
        # identity_advanced_main reads new_identity_attr["{identity}_{level}"];
        # the client default 0 has no row, so a joined 行当 starts at level 1.
        'new_identity_level': _INT,
        'grave_robber_level': _INT,
        'trader_level': _INT,
        'haoxia_level': _INT,
    }),
    FUYUAN: Rule(dict, SYNC, children={
        'npcs': Rule(dict, SYNC, keys=(int,), item=_INT),
        'divine_count': _INT,
        'last_divine': _INT,
        'today_divine': _INT,
        'ts_refresh': Rule(int, HIDDEN),
    }),
}

_EMPTY = {
    IDENTITY: dict(new_identity=0, history_new_identity=[], version_two_switch_times=0,
                   new_identity_change_cd=0, new_identity_jingli=0, jingli_last_check_ts=0,
                   new_identity_level=0, grave_robber_level=0, trader_level=0, haoxia_level=0),
    FUYUAN: dict(npcs={}, divine_count=0, last_divine=-1, today_divine=-1, ts_refresh=0),
}


def initialize(data, tw, now=None):
    """Add missing roots and fields, then apply the day and week boundaries."""
    from hjyy.services import fuyuan, new_identity
    for root, defaults in _EMPTY.items():
        current = data.setdefault(root, {})
        for key, value in defaults.items():
            current.setdefault(key, type(value)() if type(value) in (dict, list) else value)
    now = time.time() if now is None else now
    new_identity.expire(data[IDENTITY], now)
    new_identity.ensure_level(data[IDENTITY])
    fuyuan.refresh(data, tw, now)
