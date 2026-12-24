"""TW 63.1.1.79 guild root. server-only draft.

Client contract (hexm/common/property_define/avatar/guild.py): the avatar root
``guild`` has mask 10 (OWN_CLIENT|PERSISTENT). Membership fields mirror the
tables in ``hjyy.storage.guild``; the database is authoritative.

* gid / leader_id are 12-byte wire ids, INVALID_GUILD_ID is ''.
* gid_title defaults to -1 and guild_attr_add is read with ``.get(name, 0)``.
* guild_skill_level is keyed by the int skill id of guild_skill_data.
* guild_attr_add is keyed by attr_name_consts.prop_name_en strings. Old skills
  store a fraction, new skills an absolute integer sum
  (guild_property_handler / guild_skill_learning2).
* guild_sit.sit is [position, seated]. The client tests ``sit[1]``. In the real
  client it is ALL_CLIENTS transient (other_avatar/guild.py); it stays owner
  only here because tw_permissions.py is outside this branch.

``base`` currencies (player_base.py, OWN_CLIENT|PERSISTENT, default 0) are
listed in BASE_FIELDS for main control to merge into the live ``base`` rule.
black_coin is money_consts MONEY2ATTR_NAME[TYPE_BLACK_COIN].

guild_sit_rewards is {rewards id: times paid today}; guild_practice_handler
reads int(key) and multiplies each rewards row by the count. update_time is
PERSISTENT only; avatar/guild.py update_richang_property clears the counts when
its game day changes. TASK_FIELDS: avatar/tasks.Task.has_talk_with_other_npc.
"""
from .avatar import KEEP, PRIVATE
from .schema import Rule

ROOT = 'guild'
NO_NAME = '---'

_OWNER = PRIVATE | KEEP

# guild_skill_data.attribute_num -> prop_name_en, skill ids 1..13 and 14..20.
OLD_ATTRS = ('HP_MAX', 'MP_MAX', 'P_DEF', 'M_DEF', 'HIT', 'HIT_RE', 'CRI', 'CRI_RE',
             'PRO_DEF_A', 'PRO_DEF_B', 'PRO_DEF_C', 'PRO_DEF_D', 'PRO_DEF_E')
NEW_ATTRS = ('ATK_MIN_P_M', 'ATK_MAX_P_M', 'PRO_ATK_A', 'PRO_ATK_B', 'PRO_ATK_C',
             'PRO_ATK_D', 'PRO_ATK_E')

BASE_FIELDS = {name: Rule(int, _OWNER) for name in (
    'guild_dkp', 'guild_building_score', 'freeze_guild_dkp', 'black_coin')}
TASK_FIELDS = {'has_talk_with_other_npc': Rule(bool, _OWNER)}


def _int():
    return Rule(int, _OWNER)


def _id():
    return Rule(bytes, _OWNER)


GUILD = Rule(dict, _OWNER, children={
    'gid': _id(),
    'name': Rule(str, _OWNER),
    'seq': _int(),
    'hostnum': _int(),
    'gid_force': _int(),
    'gid_title': _int(),
    'gid_mem_list': Rule(list, _OWNER, item=_id()),
    'leader_id': _id(),
    'req_info': Rule(dict, _OWNER, keys=(bytes,), item=_int()),
    'guild_join_time': _int(),
    'guild_quit_time': _int(),
    'enable_invite': Rule(bool, _OWNER),
    'guild_skill_level': Rule(dict, _OWNER, keys=(int,), item=_int()),
    'guild_skill_init_skills_time': _int(),
    'guild_attr_add': Rule(dict, _OWNER, children={
        **{name: Rule(float, _OWNER) for name in OLD_ATTRS},
        **{name: Rule(int, _OWNER) for name in NEW_ATTRS}}),
    'guild_sit': Rule(dict, PRIVATE, children={
        'sit': Rule(list, PRIVATE, item=Rule(int, PRIVATE))}),
    'guild_sit_rewards': Rule(dict, _OWNER, keys=(str,), item=_int()),
    'update_time': Rule(int, KEEP),
})

ROOTS = {ROOT: GUILD}


def blank():
    return {'gid': b'', 'name': NO_NAME, 'seq': 0, 'hostnum': 0, 'gid_force': 0,
            'gid_title': -1, 'gid_mem_list': [], 'leader_id': b'', 'req_info': {},
            'guild_join_time': 0, 'guild_quit_time': 0, 'enable_invite': True,
            'guild_skill_level': {}, 'guild_skill_init_skills_time': 0,
            'guild_attr_add': {}, 'guild_sit': {'sit': []}, 'guild_sit_rewards': {},
            'update_time': 0}


def initialize(data, tw):
    """Fill missing fields only. Saved membership and skills are kept."""
    root = data.setdefault(ROOT, {})
    for key, value in blank().items():
        root.setdefault(key, value)
