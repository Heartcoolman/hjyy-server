"""TW 63.1.1.79 dragon-diamond bag root. server-only draft.

Evidence (TW archive property schema, hexm/common/property_define/avatar/stuffs.py):
- Avatar root `dragon_diamond_stuffs_data` is OWN_CLIENT|PERSISTENT (flag 10)
  and points at stuffs.DragonDiamondStuffs.
- StuffsBagBase (bases bag.Bag) contributes `capacity` (flag 10).
- DragonDiamondStuffs contributes the five int counters/state fields plus
  is_send_email_new_prop, all OWN_CLIENT|PERSISTENT (flag 10): see FIELDS.
- DragonDiamondStuff (bases stuff_base.StuffBase) adds diamond_skill,
  refine_info, enhance_level, enhance_progress and own_skills (all flag 10).
  The unknown CustomMapType/CustomListType shapes are declared as int maps and
  int lists, matching the sync/lunjian.py precedent.

Client read site: character_property_info.py:872 `_dmg_lock_click` reads
`dragon_diamond_stuffs_data.is_send_email_new_prop`; imp_p8f_r3.py owns the
unlock RPC and persistence.

Integration (Merger, shared files are outside this branch):
- merge ROOTS into sync.live.CATALOG / validate_live's allowed-missing roots;
- call restore(data) from runtime.prepare alongside restore_r2(data);
- merge PERMISSIONS_GROUPS into sync.tw_permissions._GROUPS and call
  tw_permissions._members.cache_clear().
Until then imp_p8f_r3.py fails closed with `schema_not_integrated`.
"""
from copy import deepcopy
import re

from .avatar import ITEM, KEEP, PRIVATE
from .schema import Rule

ROOT = 'dragon_diamond_stuffs_data'
_OWNER = PRIVATE | KEEP  # flag 10, OWN_CLIENT|PERSISTENT
_INSTANCE = re.compile(r'[0-9a-f]{24}')

# property_define/avatar/stuffs.py StuffsBagBase + DragonDiamondStuffs.
_FIELDS = (
    ('capacity', int, 0),
    ('cumulate_forge_times', int, 0),
    ('forge_times_per_day', int, 0),
    ('forge_event_per_day', int, 0),
    ('forge_expire_ts', int, 0),
    ('forge_up_times', int, 0),
    ('forge_up_open', dict, {}),
    ('forge_up_email_score_history', dict, {}),
    ('forge_history', list, []),
    ('skill_collection', dict, {}),
    ('forge_baodi_times', dict, {}),
    ('decompose_baodi_times', int, 0),
    ('forge_send_extra_zlz', dict, {}),
    ('is_send_email_new_prop', int, 0),
)
_MAP = Rule(dict, _OWNER, keys=(int,), item=Rule(int, _OWNER))
_LIST = Rule(list, _OWNER, item=Rule(int, _OWNER))


def _rule(kind):
    if kind is dict:
        return _MAP
    if kind is list:
        return _LIST
    return Rule(kind, _OWNER)


# stuff_base.StuffBase fields plus stuffs.DragonDiamondStuff.
_ITEM = Rule(dict, _OWNER, children={
    **ITEM.children,
    'bind': Rule(int, _OWNER),
    'ts_sale_lock': Rule(int, _OWNER),
    'use_cd_ts': Rule(int, _OWNER),
    'original_id': Rule(str, _OWNER),
    'original_name': Rule(str, _OWNER),
    'diamond_skill': Rule(int, _OWNER),
    'refine_info': _LIST,
    'enhance_level': Rule(int, _OWNER),
    'enhance_progress': Rule(int, _OWNER),
    'own_skills': _MAP,
})

DRAGON_DIAMOND_STUFFS = Rule(dict, _OWNER, keys=(str,), string_key=_INSTANCE,
                             children={name: _rule(kind) for name, kind, _ in _FIELDS},
                             item=_ITEM)
ROOTS = {ROOT: DRAGON_DIAMOND_STUFFS}
PERMISSIONS_GROUPS = {
    ROOT: ('avatar/stuffs.DragonDiamondStuffs', 'avatar/stuffs.StuffsBagBase'),
}


def blank():
    return {name: deepcopy(default) for name, _, default in _FIELDS}


def restore(data):
    """Fill only missing root fields; keep existing counters and unlock flag."""
    root = data.get(ROOT)
    if type(root) is not dict:
        root = data[ROOT] = blank()
    for name, value in blank().items():
        root.setdefault(name, value)
    return data
