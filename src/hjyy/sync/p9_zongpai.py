"""TW 63.1.1.79 owner fields for 宗派、转门派、兵器库. server-only draft.

hexm/common/property_define/avatar/{zongpai,bingqiku,skill_item,player_base}
and common_prop/zongpai declare the masks, scalar defaults and containers.
ZongPai.handle_school_change:79 and restore_decipher_and_shenru:55 use
school -> No -> skill_id, and skill_id -> No for the inactive branch.
bingqiku.bqk_is_point_unlock:189 indexes school -> jianpu -> ring -> point.
school_change_service:127 and equip_attr_service:69 read school_change_info.
SERVER_DRAFT_POLICY: switch_day is private bookkeeping for the TW reset.
The transient server_level comes from the realm, never a stored player value.
Do not seed empty school keys in bqk_data. The TW armory tests its length.
"""
from . import scletter
from .avatar import KEEP, PRIVATE, SERVER
from .schema import Flag, ItemBag, Rule

_OWN = PRIVATE | KEEP
_INT = Rule(int, _OWN)
_HIDDEN_INT = Rule(int, SERVER | KEEP)

# avatar/gameplay_opening.py:13 flag _flag_own, growup_service.py:28,74.
GAMEPLAY_CHILDREN = {
    'xiulian_record': Rule(dict, _OWN, children={'luokuan': _INT, 'yinzhang': _INT}),
}


def _map(item, **children):
    return Rule(dict, _OWN, keys=(int,), item=item, children=children)


_PACK = Rule(dict, _OWN, children={
    'zongpai_no_info': _map(_map(_INT)),
    'shenru_info': _map(_INT),
})
_ZONGPAI = Rule(dict, _OWN | Flag.SOUL_NEED, children={
    'ID': _INT, 'No': _INT, 'check_flag': _HIDDEN_INT,
    'last_school_zongpai': _map(_INT),
    'now_school_zongpai': _map(_INT),
    'last_zongpai_status': _map(_INT),
    'switch_zongpai_daily_times': _INT,
    'switch_day': _HIDDEN_INT,
    'skill_zongpai_pack_info': _map(_PACK),
})
_RING = Rule(dict, _OWN, children={
    'point_data': ItemBag(dict, _OWN, keys=(int,),
                          item=Rule(dict, _OWN, children={'unlocked': _INT})),
    'unlock_data': Rule(dict, _OWN, children={
        'pj_open': _INT, 'exp': _INT, 'unlocked': _INT,
        'self_canwu_exp': _HIDDEN_INT,
    }),
})
_JIANPU = ItemBag(dict, _OWN, keys=(int,), item=_RING, children={'unlocked': _INT})
_BAG = _map(_map(_JIANPU), pinjian_open_time=_INT, bqk_status=_INT,
            attrs=Rule(dict, SERVER, keys=(str,), item=Rule(int, SERVER)))

ROOTS = {'zongpai': _ZONGPAI, 'bqk_data': _BAG, scletter.ROOT: scletter.RULE}
PERMISSIONS_GROUPS = {
    'zongpai': ('avatar/zongpai.ZongPai',),
    'bqk_data': ('avatar/bingqiku.School2JIanpuBag',),
}
BASE_CHILDREN = {
    'server_level': Rule(int, PRIVATE),
    'school_change_info': Rule(dict, _OWN, children={
        'last_school': _INT, 'last_main_school': _INT,
        'last_change_school_time': _INT,
        'school_can_change': Rule(list, _OWN, item=_INT),
    }),
}
SKILL_CHILDREN = {
    'zongpai_no': _INT, 'is_zongpai_sr': _INT,
    'zongpai_xiulian': Rule(dict, _OWN, children={'step': _INT, 'state': _INT}),
}


def restore(data):
    """Fill absent containers only. Unlearned skills keep their TW defaults."""
    root = data.setdefault('zongpai', {})
    for field in ('ID', 'No', 'check_flag', 'switch_zongpai_daily_times'):
        root.setdefault(field, 0)
    for field in ('last_school_zongpai', 'now_school_zongpai',
                  'last_zongpai_status', 'skill_zongpai_pack_info'):
        root.setdefault(field, {})
    data.setdefault('bqk_data', {})
    if 'base' in data:
        data['base'].setdefault('school_change_info', {})
    return data
