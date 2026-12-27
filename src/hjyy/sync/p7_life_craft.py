"""P7-C life skill, 市井百业 and 作坊 roots (TW 63.1.1.79). server-only draft.

Evidence: TW 63.1.1.79 avatar property schema (root and field flag masks) and
common/property_define/avatar/{interactcom_skill,life_attr,equips,stuffs,
identity_work}.py. Flag 10 is OWN_CLIENT|PERSISTENT, flag 8 is PERSISTENT only,
flag 1 is SERVER_ONLY and flag 20481 is SERVER_ONLY|SOUL_NEED|HOMEWORLD_NEED
(the engine humidity fields in life_attr.LifeAttrData).

Roots (TW flag mask):
- general_compose 10 (interactcom_skill.GerneralComposeProp)
- life_attr_data 10 (life_attr.LifeAttrData)
- life_equips_data 10 (equips.LifeEquips, bases bag.Bag)
- identity_work 10 (identity_work.IdentityWork)
- interactcom_skill 10 (interactcom_skill.InteractComProp)
- elite_chef_stuffs_data 10 (stuffs.EliteChefStuffs, bases NormalStuffs)
`anqi_data` (life weapon / umbrella state) is already declared by
sync/phone_cleanup.py in the live catalog and is not repeated here.

Only fields this branch writes are declared, so an undeclared key is rejected
rather than published. Fields that have no TW declaration are server-only
persistent bookkeeping (`HIDDEN`, flag 9) and never projected to the owner.

Integration (main controller): merge ROOTS into sync/live.CATALOG (or onto
daily.with_bound_items(CATALOG)) and call initialize() on login. Until then
every handler in imp_life_craft.py fails closed.
"""
from copy import deepcopy
import re

from .avatar import KEEP, PRIVATE, SERVER
from .schema import Flag, Rule
from . import equipment as _equipment

INSTANCE_ID = re.compile(r'[0-9a-f]{24}')

GENERAL_COMPOSE = 'general_compose'
LIFE_ATTR = 'life_attr_data'
LIFE_EQUIPS = 'life_equips_data'
IDENTITY_WORK = 'identity_work'
INTERACTCOM_SKILL = 'interactcom_skill'
ELITE_CHEF = 'elite_chef_stuffs_data'

OWN = PRIVATE | KEEP  # flag 10
HIDDEN = SERVER | KEEP  # flag 9: server bookkeeping, never projected to the owner
ENV = SERVER | Flag.SOUL_NEED | Flag.HOMEWORLD_NEED  # flag 20481, engine humidity
PERSISTENT_ONLY = KEEP  # flag 8
SERVER_ONLY = SERVER  # flag 1

# stuff_config has no life equips row. 30 matches equipment bag row 1 (initial_num).
# SERVER_DRAFT_POLICY: copied from stuff_config[1].initial_num.
LIFE_EQUIP_CAPACITY = 30
# stuff_config[18] (百业) initial_num.
ELITE_CHEF_CAPACITY = 100

# equips.Equip fields copied from equip_stuffs_data plus the suit slot number.
_LIFE_ITEM = Rule(dict, OWN, children={
    **_equipment._ITEM.children,
    'life_equip_suit_no': Rule(int, OWN),
})

# identity_work.IdentityWork.inlay[talent_id]: an elite bag item moved into the
# talent slot. get_talent_cur_inlay_stuff reads No, ID and extra.cost_stuff_up.
_INLAY = Rule(dict, OWN, children={
    'No': Rule(int, OWN),
    'ID': Rule(str, OWN),
    'index': Rule(int, OWN),
    'bind': Rule(int, OWN),
    'wrap_count': Rule(int, OWN),
    'cost_stuff_up': Rule(int, OWN),
    'stuff_add_ts': Rule(int, OWN),
    'extra': Rule(dict, OWN, keys=(str,), item=Rule(int, OWN)),
})

# stuffs.EliteChefStuff: get_talent_inlay_stuff_data reads No, ID, wrap_count,
# bind and cost_stuff_up from every bag item.
_ELITE_ITEM = Rule(dict, OWN, children={
    'No': Rule(int, OWN),
    'ID': Rule(str, OWN),
    'index': Rule(int, OWN),
    'bind': Rule(int, OWN),
    'wrap_count': Rule(int, OWN),
    'cost_stuff_up': Rule(int, OWN),
    'stuff_add_ts': Rule(int, OWN),
})

_SKILL_LIST = Rule(dict, OWN, keys=(int,), item=Rule(list, OWN, item=Rule(int, OWN)))

ROOTS = {
    # interactcom_skill.GerneralComposeProp.
    GENERAL_COMPOSE: Rule(dict, OWN, children={
        'ts_refresh_compose_times': Rule(int, OWN),
        'compose_times': Rule(int, OWN),
    }),
    # life_attr.LifeAttrData. temp_orig/temp_suffer/hum_suffer (20481) and the
    # *_is_lock flags (1) are engine humidity fields and not persisted.
    # `water_level` records the last life_attr_hum_modify_water_level request.
    LIFE_ATTR: Rule(dict, OWN, children={
        'temp_orig': Rule(int, ENV),
        'temp_extra': Rule(int, PERSISTENT_ONLY),
        'temp_suffer': Rule(int, ENV),
        'temp_is_lock': Rule(int, SERVER_ONLY),
        'hum_extra': Rule(int, PERSISTENT_ONLY),
        'hum_suffer': Rule(int, ENV),
        'hum_is_lock': Rule(int, SERVER_ONLY),
        'water_level': Rule(int, HIDDEN),
    }),
    # equips.LifeEquips (bases bag.Bag): life_equip_suit_open, life_equip_suits
    # (flag 1, skip), life_equip_destroy_record, fangan_open_by_user. The client
    # reads life_equip_destroy_record as {'{suit}_{part}': equip_no}.
    LIFE_EQUIPS: Rule(dict, OWN, keys=(str,), string_key=INSTANCE_ID, item=_LIFE_ITEM, children={
        'capacity': Rule(int, OWN),
        'life_equip_suit_open': Rule(int, OWN),
        'life_equip_destroy_record': Rule(dict, OWN, keys=(str,), item=Rule(int, OWN)),
        'fangan_open_by_user': Rule(dict, OWN, keys=(int,), item=Rule(int, OWN)),
    }),
    # identity_work.IdentityWork: talent, talent_skill, inlay, red_point maps.
    IDENTITY_WORK: Rule(dict, OWN, children={
        'talent': Rule(dict, OWN, keys=(int,), item=Rule(int, OWN)),
        'talent_skill': Rule(dict, OWN, keys=(int,), item=Rule(int, OWN)),
        'inlay': Rule(dict, OWN, keys=(int,), item=_INLAY),
        'red_point': Rule(dict, OWN, keys=(int,), item=Rule(int, OWN)),
    }),
    # interactcom_skill.InteractComProp.
    # collect_skill / compose_skill: {skill_id: [level, exp]} (get_skill_level).
    # freedom_compose_cost (flag 2) and compose_day_limit are never written.
    # `collect` and `occupy` are local drafts for the collection / occupy state.
    INTERACTCOM_SKILL: Rule(dict, OWN, children={
        'collect_skill': _SKILL_LIST,
        'compose_skill': _SKILL_LIST,
        'compose_formula_id_lst': Rule(list, OWN, item=Rule(int, OWN)),
        'compose_formula_red_dot_id_lst': Rule(list, OWN, item=Rule(int, OWN)),
        'fish_bait_no': Rule(int, OWN),
        'fish_bait_deadline_ts': Rule(int, OWN),
        'fish_buff_no': Rule(int, SERVER_ONLY),
        'has_reward_collect': Rule(bool, OWN),
        'collect': Rule(dict, HIDDEN, keys=(str,), item=Rule(int, HIDDEN)),
        # mining:248 / interact_com_service:1047 use the server wire ID.
        'collect_wire': Rule(bytes, HIDDEN),
        'collect_tool': Rule(str, HIDDEN),
        'harvest_until': Rule(dict, HIDDEN, keys=(str,), item=Rule(int, HIDDEN)),
        'harvest_count': Rule(dict, HIDDEN, keys=(str,), item=Rule(int, HIDDEN)),
        'craft_until': Rule(int, HIDDEN),
        'occupy': Rule(dict, HIDDEN, keys=(int,), item=Rule(int, HIDDEN)),
    }),
    # stuffs.EliteChefStuffs (bases NormalStuffs): bag keyed by INSTANCE_ID.
    ELITE_CHEF: Rule(dict, OWN, keys=(str,), string_key=INSTANCE_ID, item=_ELITE_ITEM,
                     children={
                         'capacity': Rule(int, OWN),
                         'initialized': Rule(int, OWN),
                         'has_sync_to_homeworld': Rule(bool, HIDDEN),
                         'migrate_from_normal_stuffs': Rule(bool, OWN),
                     }),
}

_DEFAULTS = {
    GENERAL_COMPOSE: {'ts_refresh_compose_times': 0, 'compose_times': 0},
    LIFE_ATTR: {'temp_orig': 0, 'temp_extra': 0, 'temp_suffer': 0, 'temp_is_lock': 0,
                'hum_extra': 0, 'hum_suffer': 0, 'hum_is_lock': 0, 'water_level': 0},
    LIFE_EQUIPS: {'capacity': LIFE_EQUIP_CAPACITY, 'life_equip_suit_open': 0,
                  'life_equip_destroy_record': {}, 'fangan_open_by_user': {}},
    IDENTITY_WORK: {'talent': {}, 'talent_skill': {}, 'inlay': {}, 'red_point': {}},
    INTERACTCOM_SKILL: {'collect_skill': {}, 'compose_skill': {}, 'compose_formula_id_lst': [],
                        'compose_formula_red_dot_id_lst': [], 'fish_bait_no': 0,
                        'fish_bait_deadline_ts': 0, 'fish_buff_no': 0,
                        'has_reward_collect': False, 'collect': {}, 'occupy': {}},
    ELITE_CHEF: {'capacity': ELITE_CHEF_CAPACITY, 'initialized': -1,
                 'has_sync_to_homeworld': False, 'migrate_from_normal_stuffs': False},
}


def defaults():
    """Fresh copies of every root's default fields."""
    return deepcopy(_DEFAULTS)


def default(root):
    return deepcopy(_DEFAULTS[root])


def ensure(data, root):
    """Return `data[root]` as a dict and fill only its missing fields."""
    current = data.get(root)
    if type(current) is not dict:
        current = data[root] = {}
    for name, value in _DEFAULTS[root].items():
        if name not in current:
            current[name] = deepcopy(value)
    return current


def initialize(data, tw=None, now=None):
    """Add missing roots and fields to a stored character without replacing values."""
    for root in ROOTS:
        ensure(data, root)
    base = data.get('base', {})
    if tw is not None and 'vitality' not in base and base.get('school') and base.get('level'):
        from hjyy.services.growth import school_keys
        key, _ = school_keys(tw, base)
        maximum = tw.rows['avatar_attrs'].get(key, {}).get('tili_max')
        if maximum:
            base['vitality'] = maximum


def prepare(data, tw, root):
    """Fill only the slice a handler is about to write (pre-merge safe)."""
    if root in ROOTS:
        ensure(data, root)
