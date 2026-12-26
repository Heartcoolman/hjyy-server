"""TW 63.1.1.79 avatar rank root, used by the xiuwei boards. server-only draft.

tw_property_schema_full.json: avatar root `rank` (flag_mask 10, OWN_CLIENT|PERSISTENT)
is hexm/common/property_define/avatar/rank.py class Rank:
  forbid_rank      int, default 0         flag_mask 8  PERSISTENT
  rank_name_times  CustomMapType          flag_mask 8  PERSISTENT
  rank_name_score  CustomMapType          flag_mask 8  PERSISTENT
  rank_tmp         CustomListType         flag_mask 10 OWN_CLIENT|PERSISTENT
  cross_hostnums   CustomMapType          flag_mask 2  OWN_CLIENT
other_avatar declares no rank root, so observers never receive any of it. The
three PERSISTENT-only fields are server-side checkpoint data and never go to a
client. The entry shapes of the two maps are not in the archive, so only the
declared empty default is accepted until a reviewed writer exists.

Gaps kept exactly: rank_tmp (item type unknown) and cross_hostnums (cross-server
hostnum groups; every xiuwei board has hostnum_type 0) are not declared.
"""
from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

ROOT = 'rank'
_STORED = SERVER | KEEP

RANK = Rule(dict, PRIVATE | KEEP, children={
    'forbid_rank': Rule(int, _STORED),
    'rank_name_times': Rule(dict, _STORED),
    'rank_name_score': Rule(dict, _STORED),
})

ROOTS = {ROOT: RANK}


def blank():
    """Rank.__init__ defaults from the property declaration."""
    return {'forbid_rank': 0, 'rank_name_times': {}, 'rank_name_score': {}}


def initialize(data, tw):
    """Fill missing defaults only. Never replace a committed value."""
    root = data.setdefault(ROOT, {})
    for key, value in blank().items():
        root.setdefault(key, value)
    return data
