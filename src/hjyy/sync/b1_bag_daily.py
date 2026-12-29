"""Private TW 63.1.1.79 properties. No gift addresses or answer keys in AOI.

avatar/__init__.py:468,600,784-786,1030,1118,1616 and their property
classes in avatar/{stuffs,timelimit_shop,keju,afk_player,offline_work}.
SERVER_DRAFT_POLICY: keep deadlines, configured question answers, counters
and claim keys in a separate server checkpoint, never in client dictionaries.
"""
from dataclasses import replace
import re

from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule, View

FAVOR = 'friend_favor'
LOCAL = 'b1_bag_daily'
LIMITED = 'timelimit_shop_data'
RETURN = 'afk_player'
WORK = 'offline_work'
REN = 'keju_renshi_data'
DI = 'keju_dishi_data'
TIAN = 'keju_tianshi_data'
OWN, HIDDEN = PRIVATE | KEEP, SERVER | KEEP
_INT, _HINT = Rule(int, OWN), Rule(int, HIDDEN)
_MAP = Rule(dict, OWN, keys=(int,), item=_INT)
_HMAP = Rule(dict, HIDDEN, keys=(int,), item=_HINT)
_TAGS = Rule(dict, HIDDEN, keys=(str,), item=_HINT)
_QUESTS = Rule(dict, OWN, keys=(str,), item=_INT)


def _ints(fields):
    return dict.fromkeys(fields.split(), _INT)


class _LimitedShop(Rule):
    def _visible(self, value, view):
        result = super()._visible(value, view)
        if view is View.OWNER:
            # container/item:38–40 reads the item's own ID. Without it,
            # timelimit_shop:27–40 falls back to the absent tlshop_no2items
            # before time_limit_shop_new:305–307 can fill the card list.
            for key, offer in result.items():
                if key not in self.children:
                    offer['ID'] = key
        return result


_OFFER = Rule(dict, OWN, children=_ints('No currency_type price original_price count count_limit'))
ROOTS = {
    # avatar/__init__:1039, friend_favor.py:29,74. SQL owns durability.
    FAVOR: Rule(dict, PRIVATE, children={
        'favors': Rule(dict, PRIVATE, keys=(bytes,), item=Rule(int, PRIVATE))}),
    LIMITED: _LimitedShop(dict, OWN, keys=(str,), string_key=re.compile(r'[1-9][0-9]*'),
                          item=_OFFER, children={
                              **_ints('ts_start ts_end'),
                              'item_sort_list': Rule(list, OWN, item=Rule(str, OWN)),
                              'reward_stages': Rule(list, OWN, item=_INT)}),
    RETURN: Rule(dict, OWN, children={
        **_ints('afk_days points afk_time each_day_time total_days'),
        'is_afk': Rule(bool, OWN), 'rewards': _MAP, 'day_reward': _MAP}),
    WORK: Rule(dict, OWN, children={
        'reward_back': _MAP, 'reward_to_be_received_map': _HMAP}),
    REN: Rule(dict, OWN, children={
        **_ints('right_count has_fetch_stuff'), 'quests': _QUESTS}),
    DI: Rule(dict, OWN, children={
        **_ints('start_ts cost_ts process process_start_ts process_allow_navi last_score'),
        'quests': _QUESTS, 'npc_quest_count': _MAP}),
    TIAN: Rule(dict, OWN, children=_ints('auth_ts score collect_cnt')),
    LOCAL: Rule(dict, HIDDEN, children={
        **dict.fromkeys(('day', 'week', 'last_login', 'resident_start', 'resident_until',
                         'resident_days', 'last_recommend', 'cheap', 'week_claim', 'coupon',
                         'pve_week', 'dishi_pause', 'last_compose', 'pursue_limit'), _HINT),
        **dict.fromkeys(('recycle', 'sent', 'received', 'asked', 'cooldown', 'visited',
                         'ren_answers', 'di_answers', 'chests', 'events'), _TAGS),
        **dict.fromkeys(('resident_tasks', 'resident_tokens', 'pve_claims', 'shop_last',
                         'recovered', 'coupons', 'request_times'), _HMAP),
        'badges': Rule(dict, HIDDEN, keys=(str,), item=Rule(str, HIDDEN)),
        'engraving': Rule(dict, HIDDEN, keys=(str,), item=Rule(str, HIDDEN)),
    }),
}
PERMISSIONS_GROUPS = {
    FAVOR: ('avatar/friend_favor.FriendFavorProp',),
    LIMITED: ('avatar/timelimit_shop.ShopProp',),
    RETURN: ('avatar/afk_player.AfkPlayer',),
    WORK: ('avatar/offline_work.OfflineWorkProp',),
    REN: ('avatar/keju.KejuRenshiData',), DI: ('avatar/keju.KejuDishiData',),
    TIAN: ('avatar/keju.KejuTianshiData',),
}


class _OwnerCatalog(Rule):
    # NormalStuffs.auto_recycle_stuffs is a named property. A server inventory
    # must contain only item instances and capacity, including during bag moves.
    def _visible(self, value, view):
        result = super()._visible(value, view)
        if view is View.OWNER and value.get('yabiao', {}).get('run'):
            from hjyy.services.xingshang_yabiao import project_task
            project_task(value, result)
        switches = value.get(LOCAL, {}).get('recycle')
        if view is View.OWNER and switches and 'normal_stuffs_data' in result:
            result['normal_stuffs_data']['auto_recycle_stuffs'] = switches.copy()
        return result


def extend(schema):
    children = {**schema.children, **ROOTS}
    # avatar/player_base:206,696–702. Missing balances default to zero.
    base = children['base']
    children['base'] = replace(base, children={**base.children, 'caipinjifen': _INT})
    if 'pvp_level' in children:
        pvp = children['pvp_level']
        children['pvp_level'] = replace(pvp, children={
            **pvp.children, **_ints('pve_score pve_level pve_last_refresh'),
            'pve_box': _MAP, 'pve_tasks': _MAP})
    return _OwnerCatalog(schema.kind, schema.flags, children=children)


def restore(data):
    """Missing roots only. Existing characters must never regain a claim on login."""
    data.setdefault(LOCAL, {})
    data.setdefault(FAVOR, {'favors': {}})
    data.setdefault(LIMITED, dict(ts_start=-1, ts_end=-1, item_sort_list=[], reward_stages=[]))
    data.setdefault(RETURN, dict(is_afk=False, afk_days=0, afk_time=0, total_days=0,
                                 each_day_time=0, points=0, rewards={}, day_reward={}))
    data.setdefault(WORK, dict(reward_back={}, reward_to_be_received_map={}))
    data.setdefault(REN, dict(quests={}, right_count=0, has_fetch_stuff=0))
    data.setdefault(DI, dict(quests={}, npc_quest_count={}, process=0, process_allow_navi=0,
                            start_ts=0, cost_ts=0, process_start_ts=0, last_score=0))
    data.setdefault(TIAN, dict(auth_ts=0, score=0, collect_cnt=0))
    return data
