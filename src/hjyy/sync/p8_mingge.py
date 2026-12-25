"""Owner property root for 命格 (character), TW 63.1.1.79. server-only draft.

TW declaration evidence (``hexm/common/property_define/``):
- ``avatar/character.py`` ``CharacterProp`` (default of the ``character`` root,
  flag_mask 10 = OWN_CLIENT|PERSISTENT) declares every field below with these
  exact masks:
  * character_values: dict, 20490 = OWN_CLIENT|PERSISTENT|SOUL_NEED|HOMEWORLD_NEED.
  * character_values_has_get, ability_points, used_ability_points, init_flags,
    noun_ratio, adjective_ratio, random_info, targets, target_zidingyi,
    target_finish_map, target_zidingyi_bg, character_tag_list, talent,
    unlock_talent, talent_effect_passive_id, talent_collect_effect_id,
    SHOP_DISCOUNT_PERCENT, SHOP_DISCOUNT, PRESTIGE_RISE_PERCENT,
    character_meet_invite_times, character_meet_invite_player,
    character_meet_read_priority, character_meet_edit_priority,
    character_meet_has_meet, character_meet_avatar,
    character_meet_avatar_hostnum, character_meet_avatar_today,
    character_meet_main_avatar, character_meet_level,
    character_meet_has_add_tag, cp_effect_allowed, catkins_daily_times:
    OWN_CLIENT|PERSISTENT (10).
  * faces: FacesBag, 4106 = OWN_CLIENT|PERSISTENT|SOUL_NEED; its
    ``avatar/character.Face`` item declares ID (default -1) and
    passive_skill_id (default ''), both OWN_CLIENT|PERSISTENT (10).
  * merit_point, new_progress_state, character_tili_recover_time,
    character_values_by_buff: PERSISTENT only (8).
  * character_meet_candidates: OWN_CLIENT only (2), transient (never stored).
- ``other_avatar/character.py`` ``CharacterProp`` adds three public,
  persistent fields (ALL_CLIENTS|PERSISTENT = 12): character_tag_use
  (default -1), equip_faces (EquipFaces map), show_faces (default False).

CustomMapType/CustomListType key shapes are not emitted by property_schema.
The local conventions come from the TW client readers:
- attribute/talent/face maps are int-keyed (character_values uses character_attr
  IDs, talent uses slot -> talent_id, unlock_talent uses talent_id -> 1,
  faces uses face_id -> Face, equip_faces uses slot 1..6 -> face_id).
- target_finish_map / target_zidingyi_bg accept int or str keys: custom target
  IDs are the target text itself; target_zidingyi_bg maps str -> yushe tid.
- targets holds yushe IDs (ints); the custom text lives in target_zidingyi.
- remaining private custom maps use int|str keys -> int values.

SERVER_DRAFT_POLICY: fields not written by services/p8_mingge.py are kept as
empty/default maps so Merger and gameplay systems can populate them later; no
starting values are invented. Merged live schemas must add ``ROOTS`` (see
``services/p8_mingge.py`` for the services and ``entities/avatar_members/
imp_p8_mingge.py`` for the C2S routes).

``PERMISSIONS_GROUPS`` lists the two TW classes that make up the merged
``character`` group. Merger only needs to register it in
``tw_permissions._GROUPS``::

    _GROUPS.update(p8_mingge.PERMISSIONS_GROUPS)
"""
from copy import deepcopy

from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Flag, Rule

ROOT = 'character'

PERMISSIONS_GROUPS = {
    'character': (
        'avatar/character.CharacterProp',
        'other_avatar/character.CharacterProp',
    ),
}

_OWN = PRIVATE | KEEP
_SOUL_ATTR = _OWN | Flag.SOUL_NEED | Flag.HOMEWORLD_NEED
_SOUL_FACE = _OWN | Flag.SOUL_NEED
_PERSIST = KEEP
_PRIVATE = PRIVATE
_PUBLIC = PUBLIC | KEEP

_FACE = Rule(dict, _OWN, children={
    'ID': Rule(int, _OWN),
    'passive_skill_id': Rule(str, _OWN),
})

ROOTS = {
    ROOT: Rule(dict, _OWN, children={
        # avatar/character.CharacterProp
        'character_values': Rule(dict, _SOUL_ATTR, keys=(int,), item=Rule(int, _SOUL_ATTR)),
        'character_values_has_get': Rule(list, _OWN, item=Rule(int, _OWN)),
        'merit_point': Rule(dict, _PERSIST, keys=(int, str), item=Rule(int, _PERSIST)),
        'ability_points': Rule(int, _OWN),
        'used_ability_points': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
        'init_flags': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'noun_ratio': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'adjective_ratio': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'random_info': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'targets': Rule(list, _OWN, item=Rule(int, _OWN)),
        'target_zidingyi': Rule(str, _OWN),
        'target_finish_map': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'target_zidingyi_bg': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'character_tag_list': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'new_progress_state': Rule(int, _PERSIST),
        'talent': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
        'unlock_talent': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
        'talent_effect_passive_id': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'talent_collect_effect_id': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'faces': Rule(dict, _SOUL_FACE, keys=(int,), item=_FACE),
        'character_tili_recover_time': Rule(int, _PERSIST),
        'SHOP_DISCOUNT_PERCENT': Rule(int, _OWN),
        'SHOP_DISCOUNT': Rule(int, _OWN),
        'PRESTIGE_RISE_PERCENT': Rule(int, _OWN),
        'character_meet_invite_times': Rule(int, _OWN),
        'character_meet_invite_player': Rule(dict, _OWN, keys=(int, str), item=Rule(int, _OWN)),
        'character_meet_read_priority': Rule(int, _OWN),
        'character_meet_edit_priority': Rule(int, _OWN),
        'character_meet_has_meet': Rule(bool, _OWN),
        'character_meet_avatar': Rule(str, _OWN),
        'character_meet_avatar_hostnum': Rule(int, _OWN),
        'character_meet_avatar_today': Rule(str, _OWN),
        'character_meet_main_avatar': Rule(int, _OWN),
        'character_meet_level': Rule(int, _OWN),
        'character_meet_has_add_tag': Rule(bool, _OWN),
        'cp_effect_allowed': Rule(int, _OWN),
        'catkins_daily_times': Rule(int, _OWN),
        'character_meet_candidates': Rule(dict, _PRIVATE, keys=(int, str),
                                          item=Rule(int, _PRIVATE)),
        'character_values_by_buff': Rule(dict, _PERSIST, keys=(int, str),
                                         item=Rule(int, _PERSIST)),
        # other_avatar/character.CharacterProp
        'character_tag_use': Rule(int, _PUBLIC),
        'equip_faces': Rule(dict, _PUBLIC, keys=(int,), item=Rule(int, _PUBLIC)),
        'show_faces': Rule(bool, _PUBLIC),
    }),
}


def defaults():
    """Fresh default mapping for the whole character root (TW defaults)."""
    return {
        'character_values': {},
        'character_values_has_get': [],
        'merit_point': {},
        'ability_points': 0,
        'used_ability_points': {},
        'init_flags': {},
        'noun_ratio': {},
        'adjective_ratio': {},
        'random_info': {},
        'targets': [],
        'target_zidingyi': '',
        'target_finish_map': {},
        'target_zidingyi_bg': {},
        'character_tag_list': {},
        'new_progress_state': 0,
        'talent': {},
        'unlock_talent': {},
        'talent_effect_passive_id': {},
        'talent_collect_effect_id': {},
        'faces': {},
        'character_tili_recover_time': 0,
        'SHOP_DISCOUNT_PERCENT': 0,
        'SHOP_DISCOUNT': 0,
        'PRESTIGE_RISE_PERCENT': 0,
        'character_meet_invite_times': 0,
        'character_meet_invite_player': {},
        'character_meet_read_priority': 1,
        'character_meet_edit_priority': 1,
        'character_meet_has_meet': False,
        'character_meet_avatar': '',
        'character_meet_avatar_hostnum': 0,
        'character_meet_avatar_today': '',
        'character_meet_main_avatar': 0,
        'character_meet_level': 2,
        'character_meet_has_add_tag': False,
        'cp_effect_allowed': 0,
        'catkins_daily_times': 0,
        'character_meet_candidates': {},
        'character_values_by_buff': {},
        'character_tag_use': -1,
        'equip_faces': {},
        'show_faces': False,
    }


def restore(data, tw=None):
    """Add missing root fields in place without overwriting stored values.

    ``tw`` is accepted for symmetry with the other P8 modules; no character
    field needs table-derived initialization (the 29 attribute IDs stay lazy
    in character_values until allocated). Idempotent.
    """
    root = data.get(ROOT)
    if not isinstance(root, dict):
        root = data[ROOT] = {}
    for name, value in defaults().items():
        if name not in root:
            root[name] = deepcopy(value) if type(value) in (dict, list) else value
    faces = root.get('faces')
    if isinstance(faces, dict):
        for face in faces.values():
            if isinstance(face, dict):
                face.setdefault('ID', -1)
                face.setdefault('passive_skill_id', '')
    return root


initialize = restore
