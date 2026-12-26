"""TW 63.1.1.79, server-only draft. See M3_WAVE_P12_P13_SPEC.

Avatar Properties:603/1012/1021/1060/1186/1189/1330. CommonShopItem:18–21
and festival_shop.ShopItem.dynamic_limit. Shop UI reads [sale.id].count.
festival_service:1436–1445, festival_entrance_base:714, festival_rebate_service:
47/53 and festival_activity_shop_service:360 read the private projections.
SERVER_DRAFT_POLICY: numeric keys of activity_open_info form an isolated test
extension declared in the patch template. Never persist or transmit GM state,
limits, account identifiers, ledger keys or private rewards in this map.
"""
from dataclasses import replace

from .avatar import KEEP, PRIVATE, PUBLIC, SERVER
from .schema import Rule

_OWN = PRIVATE | KEEP
_INT = Rule(int, _OWN)
_COUNTS = Rule(dict, _OWN, keys=(int,), item=_INT)
_FLAGS = Rule(dict, _OWN, keys=(int,), item=Rule(bool, _OWN))
_LIST = Rule(list, _OWN, item=_INT)
_SIGN = Rule(dict, _OWN, keys=(int,), item=Rule(dict, _OWN, children={
    'signin_day': _INT, 'reward': _LIST}))
# festival_cloth_lottery_service:143–145 and cloth_lottery_config.fenqu_reward.
_LOTTERY = {f'part_lot_{pool}': Rule(dict, _OWN, children={'count': _INT})
            for pool in (1, 2, 4, 5, 7)}
# festival_sale_service:278–282 reads data_index and unlock_fashion.
_INFO = {'festival_signin': _SIGN, **_LOTTERY,
         'fuyue_box_fashion': Rule(dict, _OWN, children={
             'data_index': _INT, 'unlock_fashion': _FLAGS})}
_PUBLIC_TIME = Rule(int, PUBLIC)
_WINDOW = Rule(dict, PUBLIC, children={
    'start_ts': _PUBLIC_TIME, 'end_ts': _PUBLIC_TIME, 'exchange_until': _PUBLIC_TIME,
    'phase': Rule(str, PUBLIC),
    'active_modes': Rule(list, PUBLIC, item=_PUBLIC_TIME),
    'shops': Rule(list, PUBLIC, item=_PUBLIC_TIME),
})
# SERVER_DRAFT_POLICY: only our own loop IDs can be removed on stop or
# transfer. This ownership marker never reaches either client.
_HIDDEN = SERVER | KEEP
ROOTS = {
    'p12_festival_rings': Rule(dict, _HIDDEN, keys=(str,), item=Rule(int, _HIDDEN)),
    'activity_open_info': Rule(dict, PUBLIC, keys=(int,), item=_WINDOW),
    'festival_shop_data': Rule(dict, _OWN, keys=(int,), item=Rule(dict, _OWN, children={
        k: _INT for k in ('ID', 'count', 'accum_used_cnt', 'accum_refresh_ts', 'dynamic_limit')})),
    # Avatar:1015, ExchangeActivity:25–32, festival_exchange:112–115.
    'exchange_activity': Rule(dict, _OWN, children={
        'last_exchange_time': _INT, 'exchange_times': _INT}),
    'festival_rebate_data': Rule(dict, _OWN, children={'today_total': _INT, 'ts_refresh_day': _INT}),
    'festival_activity': Rule(dict, _OWN, children={
        'everyday_accept_times': _COUNTS, 'everyday_finish_times': _COUNTS}),
    'festival_commit': Rule(dict, _OWN, children={
        k: _INT for k in ('seed_orig', 'commit_ts', 'commit_count', 'choose_type')}),
    'new_year': Rule(dict, _OWN, children={
        'login_reward': _FLAGS, 'login_reward_cnt': _COUNTS, 'new_year_rebate': _FLAGS,
        'choose_rebate': Rule(dict, _OWN, keys=(int,), item=_LIST)}),
    'token_exchange': Rule(dict, _OWN, keys=(int,), item=Rule(dict, _OWN, children={
        'data_index': _INT, 'reward_get_dict': _FLAGS})),
}
PERMISSIONS_GROUPS = {
    'activity_open_info': ('other_avatar/activity_info.ActivityOpenInfo',
                           'avatar/activity_info.ActivityOpenInfo'),
    'festival_shop_data': ('avatar/common_shop_item.CommonShop', 'avatar/festival_shop.ShopBag'),
    'festival_activity': ('avatar/festival_activity.FestivalActivityProp',),
    'exchange_activity': ('avatar/exchange_activity.ExchangeActivity',),
    'festival_rebate_data': ('avatar/festival_rebate.FestivalRebateProp',),
    'festival_commit': ('avatar/festival_commit.FestivalCommit',),
    'new_year': ('avatar/new_year.NewYearProp',),
    'token_exchange': ('avatar/token_exchange.TokenExchangeProp',),
}


def extend(schema):
    if 'activity_open_info' in schema.children:
        return schema
    # money_consts:38/224, PlayerBase:139. Only created on a confirmed grant.
    base = schema.children['base']
    new_base = replace(base, children={**base.children, 'token_hongfu': _INT})
    info = schema.children['activity_info']
    new_info = replace(info, children={**info.children, **_INFO})
    return replace(schema, children={**schema.children, **ROOTS, 'activity_info': new_info, 'base': new_base})


def restore(data):
    # Optional roots. No GM window means no new defaults in a legacy save.
    if 'activity_open_info' in data:
        data['activity_open_info'] = {}


def blank():
    return {
        'p12_festival_rings': {}, 'activity_open_info': {}, 'festival_shop_data': {},
        'exchange_activity': {'last_exchange_time': 0, 'exchange_times': 0},
        'festival_rebate_data': {'today_total': 0, 'ts_refresh_day': 0},
        'festival_activity': {'everyday_accept_times': {}, 'everyday_finish_times': {}},
        'festival_commit': {'seed_orig': 0, 'commit_ts': 0, 'commit_count': 0, 'choose_type': 0},
        'new_year': {'login_reward': {}, 'login_reward_cnt': {}, 'new_year_rebate': {},
                     'choose_rebate': {}},
        'token_exchange': {}, 'festival_signin': {},
    }


def install(data, view):
    """Update only this subsystem. Never replace another activity_info member."""
    if not view['activity_open_info'] and not any(k in data for k in ROOTS):
        return
    tasks = data.get('tasks_data', {})
    cycles = data.get('cycled_tasks_data', {})
    selected = view['p12_festival_rings']
    for tid, no in data.get('p12_festival_rings', {}).items():
        if selected.get(tid) != no and cycles.get(tid, {}).get('ring_task_no') == no:
            cycles.pop(tid)
            if tasks.get(tid, {}).get('No') == no:
                tasks.pop(tid)
                if tasks.get('current_task_id') == tid:
                    tasks.pop('current_task_id')
    for tid, entry in view.get('rings', {}).items():
        if tid not in tasks and tid not in cycles:
            cycles[tid] = entry
            tasks[tid] = dict(ID=tid, No=entry['ring_task_no'], state=view['doing'],
                              cycle_number=entry['total_cnt'] + 1, **view['progress'][tid])
    for key in ROOTS:
        data[key] = view[key]
    info = data.setdefault('activity_info', {})
    for key in _INFO:
        if key in view:
            info[key] = view[key]
        else:
            info.pop(key, None)
