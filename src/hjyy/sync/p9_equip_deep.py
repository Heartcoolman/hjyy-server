"""TW 63.1.1.79, server-only draft.

hexm/common/property_define/avatar/equips.py:40 (Equip) and :1182
(Equips). Only equip_teji_num_map is OWN_CLIENT without PERSISTENT. The client
defaults the counters to 0, passive_skill and mingzhui_slot to -1 and empty
maps to {}. Loading an old character must not materialize any of them.
"""
from .avatar import KEEP, PRIVATE
from .schema import Rule
from .b1_equip_combat import META

_FLAGS = PRIVATE | KEEP
_INT = Rule(int, _FLAGS)
_SKILL = dict(passive_skill=_INT, add_skill=Rule(dict, _FLAGS, keys=(str,), item=_INT))
EQUIP_ITEM_CHILDREN = {
    **{field: _INT for field in ('purify_level', 'purify_enhance_level', 'refine_enhance_level',
                                'refine_enhance_failed_cnt', 'mingzhui_slot')},
    **_SKILL,
    'own_skills': Rule(dict, _FLAGS, keys=(int,), item=Rule(dict, _FLAGS, children=_SKILL)),
}
EQUIPS_DATA_CHILDREN = {
    **META,
    'equip_teji_num_map': Rule(dict, PRIVATE, keys=(int,), item=Rule(int, PRIVATE)),
    'fumo_slots': Rule(dict, _FLAGS, keys=(int,), item=Rule(dict, _FLAGS, keys=(int,), item=_INT)),
}
ROOTS = {}
PERMISSIONS_GROUPS = {'equips_data': ('avatar/equips.Equips',)}


def iter_items(container):
    return ((key, item) for key, item in container.items()
            if key != 'capacity' and key not in EQUIPS_DATA_CHILDREN)


def project_teji(worn):
    """stuff_info_special_skill:207 reads the number of active copies of the skill."""
    counts = {}
    for _, item in iter_items(worn):
        skill = item.get('passive_skill', -1)
        if skill > 0 and item.get('durability', 0) > 0:
            counts[skill] = counts.get(skill, 0) + 1
    return counts


def restore(data):
    """All P9-A fields are optional. In particular avoid 'upgrading' a locked slot."""
    return data
