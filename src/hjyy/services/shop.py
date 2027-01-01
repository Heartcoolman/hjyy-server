"""TW 63.1.1.79 NPC goods and earned tokens. server-only draft.

NpcshopService:167,254 and avatar/npcshop:42–81 use goods_no, price,
currency_type and limit_max. npcshop_consts.level_limit_headers names
school_limit, level_limit and mentorship_level_limit. money_consts and
the earning services keep counters on the respective player roots.
"""
from datetime import datetime

from hjyy.sync.live import FieldError
from . import day_play, economy_core as economy, level_cap, mall
from .chapter import DOING, instance_key
from .tables import positive, TableError
from .task_items import BAG, NORMAL_BAG
from .tw_data import generation_index

# common/consts/money_consts: TYPE_SILVER, TYPE_GOLD. No token substitution.
CURRENCIES = {2: 'silver', 3: 'gold'}
TOKENS = {5: ('arena', 'arena_score'), 6: ('battlefield', 'score'),
          20: ('school_play', 'gongxun'), 27: ('mentor', 'taolizhi'),
          8: ('base', 'yueli'), 25: ('base', 'token_hongfu'), 1157: ('base', 'festival_coins')}
SCHOOL, MENTOR_LEVEL = 112187, 120001  # errcode.ERR_NPCSHOP_{SCHOOL,MENTOR_LEVEL}
# Reject all unfamiliar cost, promotion, entitlement and combined-limit columns.
COLUMNS = frozenset(('goods_no', 'prop_equip_no', 'price', 'currency_type', 'npcshop_np',
                     'limit_time', 'limit_max', 'sort_id', 'skip', 'level_limit'))
SHOP = 'npcshop_data'
TW = economy.TZ
_day = economy.game_day  # Shared by equip_refine and b1_equip_combat.
# NpcshopItem.get_refresh_type:49–72. 3 defaults to daily, 9999 never.
_LIMIT_TIMES = {1: economy.DAY, 3: economy.DAY, 7: economy.WEEK, 30: economy.MONTH}
# common/errcode.py; common/consts/stuff_consts.py for the sell operation.
OK, INVALID, FORBIDDEN, FULL = 0, 3, 6, 30
LIMIT, LEVEL, LACK, CLOSED = 112055, 112188, 112056, 104252
BAD_COUNT, BAD_ID, CANNOT_SELL = 105077, 105096, 105107


def _expired(tw, period, stamp, now):
    unit = _LIMIT_TIMES.get(period, economy.PERMANENT)
    return economy.expired(tw, stamp, now, unit)


def _purchased(state, tw, row, now):
    entry = state.get(SHOP, {}).get(row['goods_no'])
    if not entry or _expired(tw, row.get('limit_time'), entry['ts_refresh'], now):
        return 0
    return entry['count']


def record_purchase(state, no, total, now):
    """A purchase during a rollback must not shorten the original window."""
    entries = state.setdefault(SHOP, {})
    stamp = max(int(now), entries.get(no, {}).get('ts_refresh', 0))
    entries[no] = dict(ID=no, count=total, ts_refresh=stamp)


def refresh_shop(state, tw, now):
    """Called on login. Keep server-only timestamps out of the owner projection."""
    entries = state.setdefault(SHOP, {})
    for no, entry in list(entries.items()):
        row = tw.get('npcshop_items', no)
        if (entry.get('ID') != no or not positive(entry.get('count'))
                or entry['count'] > row.get('limit_max', 0)
                or type(entry.get('ts_refresh')) is not int or entry['ts_refresh'] <= 0):
            raise FieldError((SHOP,), 'invalid_count')
        if _expired(tw, row.get('limit_time'), entry['ts_refresh'], now):
            del entries[no]


def shop_parents(npc):
    # npc_func.start_to_transacting:642–657. Function 13 opens a shop parent.
    for key, function in npc.items():
        if function == 13 and key.startswith('button_') and key.endswith('_function'):
            params = npc.get(key.removesuffix('function') + 'params', ())
            if len(params) == 1:
                yield params[0]


def _at_task_vendor(tw, row, body):
    """NpcshopService.buy:254 sends goods_no, count without a task identifier.

    task_stuffs selects the bag. Prove the sale through the current scene's
    NPC button and both shop indices, independent of any active procurement.
    """
    from . import story_engine

    vendor = row['npcshop_np']
    parent = tw.rows['npcshop_sub_types'].get(vendor, {}).get('npcshop_type')
    goods = row['goods_no']
    if (body is None or not positive(parent)
            or goods not in tw.rows['npcshop_type_items'].get(vendor, {}).get('items_no', ())
            or goods not in tw.rows['npcshop_stuffs'].get(row['prop_equip_no'], {}).get('items_no', ())):
        return False
    scene = body.spaceno

    def vendors():
        groups = {}
        for point in tw.rows.get(f'spaces.s{scene}.npc', {}).values():
            npc_no = point.get('npc_no')
            for group in shop_parents(tw.rows['npcs'].get(npc_no, {})):
                groups.setdefault(group, set()).add(npc_no)
        return groups

    shops = generation_index(tw, 'shop.vendors', scene, vendors)
    return any(story_engine.near_npc(tw, body, scene, npc) for npc in shops.get(parent, ()))


def _buy_guide_face(state, bag, row, count, body, now):
    """TW NpcshopService:254, tasks.seller_stuff_no → shop 59. Server-only draft.

    The five single-use offers take the previous quest's token as currency.
    goto_btn_config[183] leads to Xiao Hong, npcs[18001].button_1_params=(47,).
    """
    from . import chapter, p9_jianghu_adventure as adventure, story_engine, task_materials
    from .item_routing import consume_material

    tw, no, item = bag.data, row['goods_no'], row['prop_equip_no']
    if (body is None or count != 1 or row.get('price') != 1 or row.get('limit_max') != 1
            or row.get('limit_time') != 9999 or not row.keys() <= COLUMNS | {'choose_type'}
            or tw.rows['npcshop_open_time'].get(row['npcshop_np']) != {'npcshop_no': row['npcshop_np']}):
        return FORBIDDEN
    if no in state.get(SHOP, {}):
        return LIMIT
    for tid, owned in chapter.instances(state.get(chapter.TASKS, {})):
        task = tw.get('tasks', owned['No'])
        offer = task_materials.permanent_offer(tw, task, item)
        if (not offer or offer[0] != no or owned.get('ID') != tid or owned.get('state') != DOING
                or task['no'] in state[chapter.FINISHED]):
            continue
        if offer[1] in state.get('character', {}).get('faces', {}):
            return LIMIT
        if adventure.goal_task(tw, owned['No']):
            if not adventure.active_goal(state, tw, owned['No']):
                continue
            vendor = tw.get('goto_btn_config', task['go_to_button'])
        elif task['no'] in adventure.direct_exchanges(tw):
            vendor = {'npc_id': task['seller_id'], 'space_id': task['seller_space_id']}
        else:
            continue
        npc = tw.get('npcs', vendor['npc_id'])
        parent = tw.get('npcshop_sub_types', row['npcshop_np'])['npcshop_type']
        prior, = task['pre_task']
        if (not state[chapter.FINISHED].get(prior) or state['base']['level'] < task['open_level']
                or tw.get('npcshop_stuffs', item)['items_no'] != (no,)
                or not task.get('seller_id') and tw.get('tasks', prior).get(
                    'reward_stuffs_no') != (row['currency_type'],)
                or npc.get('button_1_function') != 48 or npc.get('button_1_params') != (parent,)
                or not story_engine.near_npc(tw, body, vendor['space_id'], vendor['npc_id'])):
            return FORBIDDEN
        # The token may occupy the last slot. Never publish a partial exchange.
        draft = {NORMAL_BAG: {k: v.copy() if isinstance(v, dict) else v
                              for k, v in state[NORMAL_BAG].items()}}
        if not consume_material(draft, tw, row['currency_type'], row['price']):
            return LACK
        try:
            bag.grant(draft, item, count)
        except FieldError as exc:
            if exc.reason in ('bag_full', 'over_limit'):
                return FULL
            raise
        state[NORMAL_BAG] = draft[NORMAL_BAG]
        record_purchase(state, no, count, now)
        owned.update(task_materials.progress(state, tw, tid))
        return OK
    return FORBIDDEN


def token_wallet(state, token):
    """money_consts 8/25. rewards[83208].gamescore credits festival_coins[1157]
    in grant_persona_reward. Never initialize an absent wallet on a refusal.
    """
    root, field = TOKENS[token]
    if field == 'festival_coins':
        return state[root].get(field, {}), token
    return state.get(root, {}), field


def _buy_token(state, bag, row, count, now, body):
    from . import equipment

    tw, base = bag.data, state['base']
    no, vendor = row['goods_no'], row['npcshop_np']
    # Shops 65–67 are indexed but have no calendar. NpcshopService:167
    # uses {} for absent calendars. Never relax this for a cash shop.
    group = tw.rows['npcshop_type_items'].get(vendor, {})
    columns = COLUMNS | {'school_limit', 'mentorship_level_limit'}
    if row['currency_type'] == 1157 and row.get('is_auto_sell') == 1 and row.get('onsell_time'):
        # npcshop_items 280–282 include 135 dated listings.
        if now < datetime(*row['onsell_time'], tzinfo=TW).timestamp():
            return CLOSED
        columns |= {'is_auto_sell', 'onsell_time'}
    if (not row.keys() <= columns
            or no not in group.get('items_no', ()) or not positive(row.get('price'))
            or row.get('limit_time') not in (1, 3, 7, 9999) or not positive(row.get('limit_max'))):
        return FORBIDDEN
    opening = tw.rows['npcshop_open_time'].get(vendor)
    if opening is not None and opening != {'npcshop_no': vendor}:
        return CLOSED
    school = body.school if body else base.get('school')
    if 'school_limit' in row and school not in row['school_limit']:
        return SCHOOL
    if min(base['level'], level_cap.HARD_CAP) < row.get('level_limit', 0):
        return LEVEL
    if state.get('mentor', {}).get('mentor_level', 0) < row.get('mentorship_level_limit', 0):
        return MENTOR_LEVEL
    bought = _purchased(state, tw, row, now)
    if bought + count > row['limit_max']:
        return LIMIT
    template = row['prop_equip_no']
    real, _ = day_play.split_bound(template, tw)
    code = mall.check_purchase(state, tw, real, count, now)
    if code:
        return LEVEL if code == mall.LACK_LEVEL else code
    wallet, field = token_wallet(state, row['currency_type'])
    cost = row['price'] * count
    if wallet.get(field, 0) < cost:
        return LACK
    try:
        if template in tw.rows['equips']:
            # Roll once. A failed multi-grant must leave even the draft intact.
            trial = state.copy()
            equipment.initialize(trial, tw)
            trial[equipment.BAG] = trial[equipment.BAG].copy()
            for _ in range(count):
                equipment.grant(trial, tw, template)
            state[equipment.BAG] = trial[equipment.BAG]
            state.setdefault(equipment.WORN, trial[equipment.WORN])
        else:
            # NormalItems resolves both bind_items and the 10,000,000 offset,
            # then dispatches typed stacks (including identity item 341118).
            bag.grant(state, template, count)
    except FieldError as exc:
        return FULL if exc.reason in ('bag_full', 'over_limit') else FORBIDDEN
    except TableError:
        return FORBIDDEN
    wallet[field] -= cost
    record_purchase(state, no, bought + count, now)
    return OK


def buy(state, bag, no, count, now, *, body=None):
    # NpcshopService.buy:254, check_npc_shop_open:167; NpcshopItem.get_price:81,
    # get_refresh_type:49, can_buy:42 and NpcshopProp.get_or_create:239.
    if not positive(no) or not positive(count):
        return INVALID
    tw = bag.data
    row = tw.rows['npcshop_items'].get(no)
    if (row and row.get('goods_no') == no
            and tw.rows['stuff_items'].get(row.get('prop_equip_no'), {}).get('face_id')):
        return _buy_guide_face(state, bag, row, count, body, now)
    if row and row.get('goods_no') == no and row.get('currency_type') in TOKENS:
        return _buy_token(state, bag, row, count, now, body)
    task_good = row and row.get('prop_equip_no') in tw.rows.get('task_stuffs', {})
    columns = COLUMNS | {'school_limit'} if task_good else COLUMNS
    if (not row or row['goods_no'] != no or not row.keys() <= columns
            or row.get('currency_type') not in CURRENCIES or not positive(row.get('price'))
            or row.get('limit_time') not in (1, 9999) or not positive(row.get('limit_max'))):
        return FORBIDDEN
    shop = tw.rows['npcshop_open_time'].get(row['npcshop_np'])
    if not shop or shop['npcshop_no'] != row['npcshop_np']:
        return FORBIDDEN
    # Seasonal and monthly-pass shops require additional eligibility rules.
    if 'store_start_time' in shop or 'store_end_time' in shop:
        current = datetime.fromtimestamp(now, TW)
        if ('store_start_time' in shop and current < datetime(*shop['store_start_time'], tzinfo=TW)
                or 'store_end_time' in shop and current > datetime(*shop['store_end_time'], tzinfo=TW)):
            return CLOSED
        return FORBIDDEN
    template = row['prop_equip_no']
    if task_good and not _at_task_vendor(tw, row, body):
        return FORBIDDEN
    if task_good and 'school_limit' in row and body.school not in row['school_limit']:
        return SCHOOL
    item = tw.rows['task_stuffs' if task_good else 'stuff_items'].get(template)
    # common/container/item.py:47 defaults a missing wraplimit to one.
    # TaskItems requires an explicit limit. Keep its validation in sync.
    if not item or not positive(item.get('wraplimit', None if task_good else 1)) or 'cycle_max_num' in item:
        return FORBIDDEN
    base = state['base']
    if base['level'] < row.get('level_limit', 0):
        return LEVEL
    bought = _purchased(state, tw, row, now)
    if bought + count > row['limit_max']:
        return LIMIT
    if not task_good:
        real, _ = day_play.split_bound(template, tw)
        code = mall.check_purchase(state, tw, real, count, now)
        if code:
            return LEVEL if code == mall.LACK_LEVEL else code
    currency = CURRENCIES[row['currency_type']]
    cost = row['price'] * count
    if base.get(currency, 0) < cost:
        return LACK
    try:
        bag.grant(state, template, count)
    except FieldError as exc:
        if exc.reason in ('bag_full', 'over_limit'):
            return FULL
        raise
    except TableError:
        return FORBIDDEN
    base[currency] -= cost
    record_purchase(state, no, bought + count, now)
    return OK


def sell(state, bag, raw_id, count):
    # StuffService.sell_stuff:1394; bag_new/stuff_func._sell_stuff:398
    # multiplies sell_price by count. text_msg[121062] explicitly names copper.
    key = instance_key(raw_id)
    stack = state[NORMAL_BAG].get(key)
    if not stack or key in state.get(BAG, {}):
        return BAD_ID
    if not positive(count) or count > stack['wrap_count']:
        return BAD_COUNT
    price = bag.data.get('stuff_items', stack['No']).get('sell_price')
    if not positive(price):
        return CANNOT_SELL
    base = state['base']
    total = base.get('gold', 0) + price * count
    if total >= 2**63:
        return CANNOT_SELL
    if stack['wrap_count'] == count:
        del state[NORMAL_BAG][key]
    else:
        stack['wrap_count'] -= count
    base['gold'] = total
    return OK
