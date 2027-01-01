"""TW 63.1.1.79 行当专属玩法 roots (Wave P7-B). server-only draft.

Not composed into the live catalog. The merger adds ROOTS, IDENTITY_FIELDS
(under the existing `identity` root), BASE_FIELDS (under `base`) and
ITEM_FIELDS (to normal_stuffs_data items) to sync/live.py and the permission
audits, then calls initialize() at login.

Client evidence, hexm/common/property_define/avatar:
- __init__.Properties declares assassination, xingshang, yabiao, antique,
  haoxia, xuanshang, xuanshang_fetch, elite_chef_shop, elite_chef_stuffs_data,
  identity_equips_data and identity_stuffs_data.
- identity.py, assassination.py, xingshang.py, yabiao.py, antique.py,
  haoxia.py and xuanshang.py give the property names and whether each one is
  sent to its owner or only stored.
- player_base.PlayerBase declares yueli and yinbing as owner properties;
  money_consts maps type 8 to yueli and token 12 to yinbing.
- assassination_service reads current_task.ID, .task_lv and .task_id.
- new_identity_consts.get_identity_attr sums identity_equips_data[*].LIFE_ATTR.
- xuanshang.py: XuanShangProp and FetchXuanShangProp hold one item per ID next
  to their counters; reward_service iterates those items.
- client util get_money_by_type maps TYPE_XIAYI_POINT to chivalrous.xiayi.
- elite_chef_shop_service and the sell panel read elite_chef_shop[sid].No/price.
- business_util reads identity.invest_fund, freeze_fund, stock_info[id].num and
  invest_order[id].{type, stock_id, sell_num}; the cancel panels add
  stock_value, pend_ts, trader_ts and trader_tax.
- stuffs.py NormalStuff declares antique_appraisal (step, score, value,
  excellent, cost).

Inference
- Value types of CustomMapType properties follow the client readers.
- stuff_config[27] (生活行当) and [28] (神厨菜品) size identity_stuffs_data and
  elite_chef_stuffs_data.
- identity.py sends the stock fields to the owner without storing them. With
  no separate market process to rebuild them from, the account is kept in the
  server receipt identity.stock_account and copied out at login.

Gaps
- sale.EliteChefShop inherits the stall item bag. Project Item.ID from sid.
  Only the fields this wave writes are declared for identity_equips_data.
- A dish keeps only the bag item fields while listed; its `_extra` is not in the
  integrated item schema.
- Fields named below as server receipts have no client counterpart.
"""
from copy import deepcopy
from dataclasses import replace
import re

from . import equipment
from .avatar import ITEM, KEEP, PRIVATE, SERVER
from .schema import ItemBag, Rule

_OWNER = PRIVATE | KEEP
_STORE = SERVER | KEEP
_INSTANCE = re.compile(r'[0-9a-f]{24}')


def _int(flags=_OWNER):
    return Rule(int, flags)


def _str(flags=_OWNER):
    return Rule(str, flags)


def _bool(flags=_OWNER):
    return Rule(bool, flags)


def _float(flags=_OWNER):
    return Rule(float, flags)


def _map(item, key=int, flags=_OWNER):
    return Rule(dict, flags, keys=(key,), item=item)


def _list(item, flags=_OWNER):
    return Rule(list, flags, item=item)


def _ints(*names, flags=_OWNER):
    return {name: _int(flags) for name in names}


def _record(flags=_OWNER, **children):
    return Rule(dict, flags, children=children)


def _bag():
    return Rule(dict, _OWNER, keys=(str,), string_key=_INSTANCE, children={'capacity': _int()},
                item=replace(ITEM, children={**ITEM.children, 'bind': _int(),
                                             'tools_durability': _int()}))


def _ledger():
    """Server receipts: string-keyed maps of small mixed records."""
    return _map(_record(
        _STORE,
        **_ints('No', 'count', 'price', 'ts', 'day', 'cost', 'num', 'inst_no', 'fetch',
                'start_ts', 'end_ts', 'task_lv', 'state', 'money_type', 'spaceno', flags=_STORE),
        pid=_str(_STORE), target=_str(_STORE), msg=_str(_STORE), ID=_str(_STORE),
        position=_list(_float(_STORE), _STORE), secure=_bool(_STORE)), str, _STORE)


ASSASSINATION = _record(
    **_ints('has_pick_num', 'bee_skill_level', 'last_bee_time', 'is_forbid', 'forbid_ts'),
    has_pick_time=_int(_STORE),
    current_task=_record(task_lv=_int(), task_id=_str(), ID=_str()),
    target_data=_map(_str(), str), followed_data=_map(_str(), str),
    followed_data_extra=_map(_str(), str),
    # server receipts
    pool=_ledger(), published=_ledger(),
    pick_day=_int(_STORE), publish_day=_int(_STORE), publish_day_count=_int(_STORE),
    publish_week=_int(_STORE), publish_week_count=_int(_STORE),
    done_day=_map(_int(_STORE), str, _STORE))

XINGSHANG = _record(
    next_price_refresh_time=_int(),
    # server receipts: NPC stock bought this period and the 行商 goods held
    bought=_map(_int(_STORE), str, _STORE), period=_int(_STORE),
    goods=_map(_int(_STORE), int, _STORE), last_price=_map(_int(_STORE), int, _STORE))

YABIAO = _record(
    **_ints('refresh_time', 'task_count', 'reward_count', 'post_reward_count', 'last_stray_time',
            'rejoin_wait_ts', 'accelerate_npc_ts', 'jiebiao_count', 'bangpai_reward'),
    hubiao_fail=_bool(), jiebiao_battle_ready=_bool(PRIVATE),
    # server receipts of the running escort
    day=_int(_STORE),
    run=_record(_STORE, state=_int(_STORE), dest=_int(_STORE), arrived=_bool(_STORE),
                milestone=_int(_STORE), buying=_bool(_STORE), start_ts=_int(_STORE),
                is_new=_bool(_STORE), task_id=_str(_STORE),
                roster=_list(Rule(bytes, _STORE), _STORE), mache_id=Rule(bytes, _STORE),
                mache_space_no=_int(_STORE), mache_position=_list(_float(_STORE), _STORE),
                **_ints('task_no', 'cart_no', 'dest_space', 'balance', 'delivered', 'ticket_bind', flags=_STORE),
                origins=_map(_int(_STORE), int, _STORE)))

_DIG_TASK = _record(
    **_ints('No', 'count', 'spaceno', 'start_time', 'has_been_dig_count', 'self_count',
            'left_repair_time'),
    ID=_str(), msg=_str(), pid=_str(), position=_list(_float()), secure=_bool())

ANTIQUE = _record(
    dig_task=_DIG_TASK, target_antique=_str(),
    **_ints('today_total_bury_num', 'today_total_dig_num', flags=_STORE),
    special_dig_num=_map(_int(_STORE), str, _STORE),
    # server receipts
    buried=_ledger(), day=_int(_STORE), dunhuang_day=_int(_STORE),
    collected=_map(_int(_STORE), int, _STORE))

HAOXIA = _record(
    **_ints('haoxia_value_week', 'haoxia_value_total', 'start_ts', 'drunk_level', 'pause_ts',
            'punish_end_ts', 'last_win_ts', 'task_num_today', 'npc_hard_id', 'pvp_cnt_today'),
    punish_switch=_bool(), haoxia_killers=_map(_int(), str),
    # server receipts of the drinking and talisman games
    day=_int(_STORE), week=_int(_STORE),
    drink=_record(_STORE, **_ints('npc', 'difficulty', 'phase', 'my_hp', 'npc_hp', 'left', 'right',
                                  'npc_left', 'npc_right', 'ts', flags=_STORE)),
    symbol=_record(_STORE, **_ints('hard', 'quest', 'ts', flags=_STORE), url=_str(_STORE),
                   state=_int(_STORE)))

CHIVALROUS = _record(xiayi=_int())

_SALE = replace(ITEM, children={**ITEM.children, 'bind': _int(), 'price': _int(), 'ts': _int(),
                                'sid': _str()})
ELITE_CHEF_SHOP = ItemBag(dict, _OWNER, keys=(str,), item=_SALE)

_EQUIP = equipment.roots(_INSTANCE)[equipment.BAG].item
# Equipment instance fields survive the move out of equip_stuffs_data and back.
_LIFE_ITEM = replace(_EQUIP, children={**_EQUIP.children, 'ID': _str(),
                                       'LIFE_ATTR': _map(_float(), str)})
IDENTITY_EQUIPS = Rule(dict, _OWNER, keys=(str,), string_key=_INSTANCE, item=_LIFE_ITEM)


def _entries(children, item):
    """A client map of 24-hex instance ids carrying a few named counters."""
    return Rule(dict, _OWNER, keys=(str,), string_key=_INSTANCE, children=children, item=item)


_BOUNTY = _record(**_ints('No', 'num', 'cost', 'inst_no', 'start_ts', 'end_ts', 'fetch'), ID=_str(),
                  # server receipt of the tokens taken, for the refund
                  paid_low=_int(_STORE), paid_high=_int(_STORE))
XUANSHANG = _entries({
    **dict.fromkeys(('num_map', 'instance_num_map', 'finish_num_map'), _map(_int(_STORE), int, _STORE)),
    'check_banggong_buchang': _int(_STORE),
}, _BOUNTY)

_FETCH_ITEM = _record(
    **_ints('No', 'num', 'cost', 'inst_no', 'start_ts', 'is_finish'),
    **_ints('process', 'avatar_level', 'hostnum', flags=_STORE),
    ID=_str(), pid=_str(_STORE), inst_boss_nos=_list(_int(_STORE), _STORE))
_PROGRESS = _record(**_ints('is_finish', 'process', 'avatar_level', 'hostnum'), pid=_str(),
                    inst_boss_nos=_list(_int()))
XUANSHANG_FETCH = _entries({'doing_list': _list(_PROGRESS), 'fetch_num': _int(),
                            'refresh_ts': _int(_STORE)}, _FETCH_ITEM)

ROOTS = {
    'assassination': ASSASSINATION,
    'xingshang': XINGSHANG,
    'yabiao': YABIAO,
    'antique': ANTIQUE,
    'haoxia': HAOXIA,
    'xuanshang': XUANSHANG,
    'xuanshang_fetch': XUANSHANG_FETCH,
    'chivalrous': CHIVALROUS,
    'elite_chef_shop': ELITE_CHEF_SHOP,
    'elite_chef_stuffs_data': _bag(),
    'identity_stuffs_data': _bag(),
    'identity_equips_data': IDENTITY_EQUIPS,
}

_TURTLE = _record(
    **_ints('consume_gg_food', 'progress', 'level', 'last_check_progress_ts', 'today_feed'),
    name=_str(), unlock_mesh=_map(_int()), select_mesh=_map(_int()))

def _stock_fields(flags):
    """The 大亨 account, once as shown to the owner and once as stored."""
    order = _record(flags, **_ints('stock_id', 'stock_value', 'sell_num', 'pend_ts', 'trader_ts',
                                   'trader_tax', flags=flags),
                    order_id=_str(flags), type=_str(flags))
    return {
        **_ints('stock_has_inited', 'invest_fund', 'freeze_fund', flags=flags),
        'invest_order': _map(order, str, flags),
        'order_records': _list(order, flags),
        # {stock_id: {'num'}} shares held by this character
        'stock_info': _map(_record(flags, num=_int(flags)), int, flags),
    }


def show_stock_account(identity):
    """Copy the stored account into the unstored fields the client reads."""
    for name, value in identity.get('stock_account', {}).items():
        identity[name] = deepcopy(value)

IDENTITY_FIELDS = {
    **_ints('life_cultivate_level', 'craft_cultivate_level', 'life_cultivate_last_node',
            'life_cultivate_next_node', 'last_clear_time', 'last_clear_cultivate_time',
            'reset_count', 'wanfa_time_remain', 'rest_attr_point', 'identity_new_version_two',
            'grave_level_progress', 'haoxia_level_progress', 'rob_daily_times', 'grave_antique_col_reward',
            'turtle_visible', 'touch_daily_rwd', 'be_touched_rwd', 'turtle_change_name_ts',
            'last_stock_tip_ts'),
    'attr_cultivate_level': _map(_int(), str),
    'attr_cultivate_exp': _map(_int(), str),
    'craft_skill_level': _map(_int()),
    'skill_cd': _map(_int()),
    'new_skill_cultivate': _map(_int()),
    'new_attr_cultivate': _map(_int(), str),
    'business_fee_value': _map(_int()),
    'skill_fee_value': _map(_int()),
    'finish_task': _list(_int()),
    'grave_antique_collection': _map(_int()),
    'trader_turtle': _TURTLE,
    'touch_daily_owners': _map(_int(), str),
    'be_touched_avatars': _map(_int(), str),
    # OWN_CLIENT only in TW, so not stored; initialize() refills them
    **_stock_fields(PRIVATE),
    # server receipt
    'stock_account': _record(_STORE, **_stock_fields(_STORE)),
}

ITEM_FIELDS = {
    # avatar/gadget_stuffs.get_tools_durability:54, stuffs.can_wrap_with:255.
    'tools_durability': _int(),
    'antique_appraisal': _record(**_ints('step', 'value', 'excellent', 'cost'),
                                 score=_map(_int())),
}


# PlayerBase.new_hangdang_token = Property(..., 0, _flag_own), token 54.
BASE_FIELDS = _ints('yueli', 'yinbing', 'vitality', 'new_hangdang_token')


def defaults():
    """Fresh empty values. Zero-valued scalars are absent until a play writes them."""
    return {
        'assassination': {'has_pick_num': 0, 'bee_skill_level': 1, 'last_bee_time': 0,
                          'current_task': {}, 'target_data': {}, 'followed_data': {},
                          'followed_data_extra': {}, 'is_forbid': 0, 'forbid_ts': 0},
        'xingshang': {'next_price_refresh_time': 0},
        'yabiao': {'refresh_time': 0, 'task_count': 0, 'reward_count': 0, 'post_reward_count': 0,
                   'hubiao_fail': False, 'accelerate_npc_ts': 0},
        'antique': {'dig_task': {'No': -1, 'ID': ''}, 'target_antique': '',
                    'today_total_bury_num': 0, 'today_total_dig_num': 0, 'special_dig_num': {}},
        'haoxia': {'haoxia_value_week': 0, 'haoxia_value_total': 0, 'start_ts': 0,
                   'drunk_level': 0, 'task_num_today': 0, 'npc_hard_id': 0, 'pvp_cnt_today': 0,
                   'punish_switch': False},
        'xuanshang': {'num_map': {}, 'instance_num_map': {}},
        'xuanshang_fetch': {'doing_list': [], 'fetch_num': 0},
        'chivalrous': {'xiayi': 0},
        'elite_chef_shop': {},
        'elite_chef_stuffs_data': {},
        'identity_stuffs_data': {},
        'identity_equips_data': {},
    }


def initialize(data, tw=None):
    """Fill absent roots and fields; never replace stored values.

    Also refills the stock fields, which are not stored, from their receipt.
    """
    for root, fields in defaults().items():
        state = data.setdefault(root, {})
        for name, value in fields.items():
            state.setdefault(name, value)
    if 'base' in data:
        for name in ('yueli', 'yinbing'):
            data['base'].setdefault(name, 0)
    if 'identity' in data:
        show_stock_account(data['identity'])
    if tw is not None:
        for root, tab in (('identity_stuffs_data', 27), ('elite_chef_stuffs_data', 28)):
            data[root].setdefault('capacity', tw.rows['stuff_config'][tab]['initial_num'])
