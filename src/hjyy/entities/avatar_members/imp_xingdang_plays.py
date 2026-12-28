"""TW 63.1.1.79 行当专属玩法 and 聚义平冤 requests (Wave P7-B). server-only draft.

Rules, evidence and gaps: services/assassination.py, xingshang_yabiao.py and
xingdang_specials.py. Arities are the client call sites.
rpc_trader_stock_pull_info stays in imp_gifts.py; the merger replaces its body
with xingdang_specials.build_stock_pull_info.

Client evidence for the replies answered here
- gui business_buy passes _is_special as is_high_level: True is 行商.
- imp_xuanshang has rpc_reward_classfify_fetch_back(Dict); gui
  reward_main_new.classify_page_update iterates it as {play_no: count}.
- chef_cook_service.chef_cook_do_event reads new_identity_consts
  E_ELITE_CHEF_FREE_COOK.
- delivery_shop_main._on_search_back reads the recommendation data as a map.
"""
import time

from hjyy.services import assassination, day_play, xingdang_growth as growth
from hjyy.services import xingdang_specials as specials, xingshang_yabiao as trade
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


def _roots(*names):
    return tuple((name, None) for name in names)


def _identity(*fields):
    return tuple(('identity', field) for field in fields)


HUNT_NEED = _roots('assassination', 'base', 'normal_stuffs_data')
TRADE_NEED = _roots('xingshang', 'yabiao') + (
    ('base', 'yinbing'), ('identity', 'craft_skill_level'), ('normal_stuffs_data', None))
ESCORT_NEED = _roots('yabiao', 'xingshang') + (('base', 'yinbing'), ('normal_stuffs_data', None))
ANTIQUE_NEED = _roots('antique', 'base', 'normal_stuffs_data')
APPRAISE_NEED = (('normal_stuffs_data', 'item.antique_appraisal'), ('base', None)) + _identity(
    'grave_antique_collection')
COLLECTION_NEED = _identity('grave_antique_collection', 'grave_antique_col_reward') + _roots(
    'base', 'normal_stuffs_data')
CHEF_SHOP_NEED = _roots('elite_chef_shop', 'elite_chef_stuffs_data', 'base')
STOCK_NEED = _identity('invest_fund', 'freeze_fund', 'invest_order', 'order_records',
                       'stock_info', 'stock_has_inited', 'stock_account') + _roots('base')
TURTLE_NEED = _identity('trader_turtle', 'turtle_visible', 'turtle_change_name_ts') + _roots(
    'normal_stuffs_data')
HAOXIA_NEED = _roots('haoxia', 'base', 'normal_stuffs_data')
SYMBOL_NEED = (('haoxia', None), ('chivalrous', 'xiayi')) + _roots('base', 'normal_stuffs_data')
BOUNTY_NEED = _roots('xuanshang', 'normal_stuffs_data')

NUMBER = growth.integer()
COUNT = growth.integer(1, 1_000_000)
INSTANCE_ID = growth.string(64)


def PLAYER_ID(value):
    return type(value) in (str, bytes) and 0 < len(value) <= 64


def ANY(value):
    return True


def LEVEL(value):
    return type(value) is int or type(value) is str and len(value) <= 4


def LEVELS(value):
    if type(value) in (list, tuple):
        return len(value) <= 32 and all(map(LEVEL, value))
    return LEVEL(value)


def _gap_only(reason, *checks):
    """A real client request whose rules are not in the client: nothing is sent."""
    async def handler(session, name, args):
        if growth.parse(session, name, args, *checks) is not None:
            day_play.gap(session, name, reason)

    return handler


async def _send(session, name, need, operate, replies, *, ok=specials.OK, full=day_play.BAG_FULL):
    await growth.run(session, name, need=need, operate=operate, replies=replies, ok=ok, full=full)


# 红榜追击

async def _hunt(session, name, event, operate):
    def replies(code, payload, state):
        return [('assassination_do_event', {'event': event, 'errcode': code, 'data': payload})]

    await _send(session, name, HUNT_NEED, operate, replies, ok=assassination.OK)


async def _red(session, event, **options):
    from hjyy.services import p10_scene, trade as money
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if not player or player.session is not session:
        return
    try:
        if event == assassination.E_PUBLISH_TASK:
            operation = assassination.submit(world, player, **options)
        else:
            operation = assassination.request(world, player, event, **options)
        result = await p10_scene.finish_locked(operation, 'assassination-order')
    except money.Refused as exc:
        result = exc.code, {}
    async with player.lock:
        await money.deliver(session, player, [], [
            ('assassination_do_event', dict(event=event, errcode=result[0], data=result[1]))])


async def assassination_get_tasks_by_page(session, name, args):
    values = growth.parse(session, name, args, LEVELS,
                          lambda value: value is None or type(value) in (int, bool),
                          growth.integer(0, 10_000))
    if values is None:
        return
    levels, star, page = values
    queries = levels if isinstance(levels, (list, tuple)) else (levels,)
    public = any(assassination._level(lv) == -1 or
                 (assassination._level(lv) or 0) > assassination.MAX_PVE_INDEX for lv in queries)
    world = session.app.world
    orders = (assassination.board(world, int(time.time())) if hasattr(world, 'bounties')
              else await session.app.db.chat(assassination.public_orders)) if public else {}
    await _hunt(session, name, assassination.E_GET_TASKS,
                lambda data, tw, now, bound: assassination.get_tasks(data, tw, levels, star, page,
                                                                     now, orders))


async def assassination_pickup_task(session, name, args):
    values = growth.parse(session, name, args, LEVEL, INSTANCE_ID, growth.flag)
    if values is None:
        return
    public = (assassination._level(values[0]) or 0) > assassination.MAX_PVE_INDEX
    player = session.app.world.players.get(session.entity.guid)
    if (not public and player and player.actor.properties.has_root('tasks_data')
            and not hasattr(session.app.world, 'bounties')):
        return await _hunt(session, name, assassination.E_PICKUP_TASK,
                           lambda *unused: (assassination.ERR_STATE, {}))
    if public and hasattr(session.app.world, 'bounties'):
        return await _red(session, assassination.E_PICKUP_TASK, level=values[0], tid=values[1])
    orders = await session.app.db.chat(assassination.public_orders) if public else {}
    await _hunt(session, name, assassination.E_PICKUP_TASK,
                lambda data, tw, now, bound: assassination.pickup(data, tw, values[0], values[1],
                                                                  now, orders))


async def assassination_finish_task(session, name, args):
    values = growth.parse(session, name, args, LEVEL, INSTANCE_ID)
    if values is None:
        return
    await _hunt(session, name, assassination.E_FINISH_TASK,
                lambda data, tw, now, bound: assassination.finish(data, tw, *values, now,
                                                                  bound=bound))


async def assassination_return_task(session, name, args):
    values = growth.parse(session, name, args, LEVEL, INSTANCE_ID)
    if values is None:
        return
    if (assassination._level(values[0]) or 0) > assassination.MAX_PVE_INDEX and hasattr(
            session.app.world, 'bounties'):
        return await _red(session, assassination.E_RETURN_TASK, level=values[0], tid=values[1])
    await _hunt(session, name, assassination.E_RETURN_TASK,
                lambda data, tw, now, bound: assassination.give_up(data, tw, *values, now))


async def assassination_publish_task(session, name, args):
    values = growth.parse(session, name, args, growth.mapping(16))
    if values is None:
        return
    order = values[0]
    if hasattr(session.app.world, 'bounties'):
        return await _red(session, assassination.E_PUBLISH_TASK, request=order,
                          target_wire=args[0].get('target_id'))
    if type(order.get('target_id')) is bytes:
        order = dict(order, target_id=order['target_id'].hex())
    # No checkpoint or operation receipt for a disabled purchase, even on retry.
    async with day_play.owner(session, assassination.ROOT, name) as player:
        if player is None:
            return
        data = {root: player.actor.properties.snapshot_root(root, View.STORE)
                for root in ('base', assassination.ROOT)}
        code, payload = assassination.publish(data, session.app.world.tw, order, int(time.time()))
        async with movement_delivery(session):
            await session.reply('assassination_do_event',
                                dict(event=assassination.E_PUBLISH_TASK, errcode=code, data=payload))


async def assassination_get_target_state(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    if hasattr(session.app.world, 'bounties'):
        return await _red(session, assassination.E_GET_TARGET_STATE)
    await _hunt(session, name, assassination.E_GET_TARGET_STATE,
                lambda *unused: (assassination.ERR_NO_TASK, {}))


async def assassination_release_bee(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _hunt(session, name, assassination.E_RELEASE_BEE,
                lambda data, tw, now, bound: assassination.release_bee(data, tw, now))


async def assassination_upgrade_bee(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _hunt(session, name, assassination.E_UPGRADE_BEE,
                lambda data, tw, now, bound: assassination.upgrade_bee(data, tw, now))


async def assassination_enter_pvp(session, name, args):
    if growth.parse(session, name, args, PLAYER_ID) is None:
        return
    if hasattr(session.app.world, 'bounties'):
        return await _red(session, assassination.E_ENTER_PVP, target=args[0])
    await _hunt(session, name, assassination.E_ENTER_PVP,
                lambda *unused: (assassination.ERR_NO_TASK, {}))


async def assassination_target_out_pvp_circle(session, name, args):
    # The notification is a hint. Re-evaluate the actual positions.
    world = session.app.world
    if hasattr(world, 'bounties'):
        order = assassination.active_order(world, world.players.get(session.entity.guid))
        if order and order.fighting and not order.valid(world, time.time()):
            await assassination.expire(world, time.time())


# 行商

async def _trade(session, name, event, operate):
    def replies(code, payload, state):
        return [('xingshang_do_event', {'event': event, 'errcode': code, 'data': payload})]

    await _send(session, name, TRADE_NEED, operate, replies, ok=trade.OK)


def _special_market(session, name, is_high_level):
    if not is_high_level:
        day_play.gap(session, name, 'paoshang_price_base_not_loaded')
    return bool(is_high_level)


async def xingshang_get_npc_inventory(session, name, args):
    values = growth.parse(session, name, args, NUMBER, growth.flag)
    from . import imp_b2_xingdang_jail
    if values is not None and not values[1] and imp_b2_xingdang_jail.supports(session):
        return await imp_b2_xingdang_jail.handle(session, name, args)
    if values is None or not _special_market(session, name, values[1]):
        return
    await _trade(session, name, trade.E_NPC_INVENTORY,
                 lambda data, tw, now, bound: trade.inventory(data, tw, now, values[0]))


async def xingshang_buy_goods(session, name, args):
    values = growth.parse(session, name, args, NUMBER, NUMBER, COUNT, NUMBER, growth.flag,
                          growth.flag)
    from . import imp_b2_xingdang_jail
    if values is not None and not values[4] and imp_b2_xingdang_jail.supports(session):
        return await imp_b2_xingdang_jail.handle(session, name, args)
    if values is None or not _special_market(session, name, values[4]):
        return
    npc_id, goods_id, count, price, _, weibi = values
    await _trade(session, name, trade.E_BUY_GOODS,
                 lambda data, tw, now, bound: trade.buy(data, tw, now, npc_id, goods_id, count,
                                                        price, weibi))


async def xingshang_sell_goods(session, name, args):
    values = growth.parse(session, name, args, NUMBER, growth.mapping(16), NUMBER, growth.flag,
                          growth.flag)
    from . import imp_b2_xingdang_jail
    if values is not None and not values[3] and imp_b2_xingdang_jail.supports(session):
        return await imp_b2_xingdang_jail.handle(session, name, args)
    if values is None or not _special_market(session, name, values[3]):
        return
    npc_id, sale, price, _, weibi = values
    await _trade(session, name, trade.E_SELL_GOODS,
                 lambda data, tw, now, bound: trade.sell(data, tw, now, npc_id, sale, price,
                                                         weibi))


# 押镖. A request without its own E_* event only changes synced state.

async def _escort(session, name, event, operate):
    def replies(code, payload, state):
        if event is None:
            return []
        return [('yabiao_do_event', {'event': event, 'errcode': code, 'data': payload})]

    await _send(session, name, ESCORT_NEED, operate, replies, ok=trade.YABIAO_OK)


async def yabiao_request(session, name, args):
    checks = (growth.flag,) if args else ()
    values = growth.parse(session, name, args, *checks)
    if values is None:
        return
    await _escort(session, name, trade.E_TASK,
                  lambda data, tw, now, bound: trade.request(data, tw, now, bool(values and
                                                                                 values[0])))


async def yabiao_arrive_milestone(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _escort(session, name, trade.E_ARRIVE_MILESTONE,
                  lambda data, tw, now, bound: trade.arrive(data, tw, now))


async def yabiao_finish_xingshang(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _escort(session, name, trade.E_XINGSHANG_FINISH,
                  lambda data, tw, now, bound: trade.finish(data, tw, now, bound=bound))


async def yabiao_change_dest(session, name, args):
    values = growth.parse(session, name, args, NUMBER)
    if values is None:
        return
    await _escort(session, name, trade.E_CHANGE_DEST,
                  lambda data, tw, now, bound: trade.change_dest(data, tw, now, values[0]))


async def yabiao_refresh_count(session, name, args):
    if growth.parse(session, name, args) is None:
        return

    def operate(data, tw, now, bound):
        trade.escort_of(data, tw, now)
        return trade.YABIAO_OK, {}

    await _escort(session, name, None, operate)


async def yabiao_change_buying_state(session, name, args):
    values = growth.parse(session, name, args, growth.flag)
    if values is None:
        return
    await _escort(session, name, None,
                  lambda data, tw, now, bound: trade.buying_state(data, tw, now, values[0]))


# 摸金: antiques

async def _antique(session, name, event, operate):
    def replies(code, payload, state):
        return [('antique_rpc_event', code, {'event': event, 'is_self': True, 'data': payload})]

    await _send(session, name, ANTIQUE_NEED, operate, replies)


async def antique_bury(session, name, args):
    values = growth.parse(session, name, args, NUMBER, growth.integer(1, 999),
                          growth.string(200, empty=True), growth.flag)
    if values is None:
        return
    await _antique(session, name, specials.E_BURY,
                   lambda data, tw, now, bound: specials.bury(data, tw, now, *values))


async def antique_get_back(session, name, args):
    values = growth.parse(session, name, args, INSTANCE_ID)
    if values is None:
        return
    await _antique(session, name, specials.E_GET_BACK,
                   lambda data, tw, now, bound: specials.get_back(data, tw, now, values[0],
                                                                  bound=bound))


async def antique_try_to_get_back(session, name, args):
    values = growth.parse(session, name, args, INSTANCE_ID)
    if values is None:
        return
    await _antique(session, name, specials.E_TRY_TO_GET_BACK,
                   lambda data, tw, now, bound: specials.try_to_get_back(data, tw, now,
                                                                         values[0]))


async def antique_hand_antique_get_reward(session, name, args):
    values = growth.parse(session, name, args, growth.mapping(32))
    if values is None:
        return
    await _antique(session, name, specials.E_GET_REWARD,
                   lambda data, tw, now, bound: specials.hand_antiques(data, tw, values[0],
                                                                       bound=bound))


async def antique_dunhuang_get_daily_material(session, name, args):
    if growth.parse(session, name, args) is None:
        return

    def replies(code, payload, state):
        return [('rpc_antique_dunhuang_do_event',
                 {'event': 'e_antique_dunhuang_daily_material', 'e_c': code, 'data': payload})]

    await _send(session, name, ANTIQUE_NEED,
                lambda data, tw, now, bound: specials.daily_material(data, tw, now, bound=bound),
                replies)


async def _rob_tomb(session, name, event, need, operate):
    def replies(code, payload, state):
        return [('rpc_rob_tomb_do_event', {'event': event, 'code': code, 'data': payload})]

    await _send(session, name, need, operate, replies)


async def rpc_rob_antique_evaluate(session, name, args):
    # The second argument of the other call site changes nothing known here.
    checks = (INSTANCE_ID,) + ((growth.flag,) if len(args) == 2 else ())
    values = growth.parse(session, name, args, *checks)
    if values is None:
        return
    await _rob_tomb(session, name, specials.E_EVAL_ROB_ANTIQUE, APPRAISE_NEED,
                    lambda data, tw, now, bound: specials.appraise(data, tw, values[0]))


async def rpc_rob_antique_obtain_collection_reward(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _rob_tomb(session, name, specials.E_OBTAIN_COLLECTION_REWARD, COLLECTION_NEED,
                    lambda data, tw, now, bound: specials.collection_reward(data, tw,
                                                                            bound=bound))


# 神厨

async def rpc_elite_chef_cook(session, name, args):
    values = growth.parse(session, name, args, ANY)
    if values is None:
        return

    def replies(code, payload, state):
        # 5: new_identity_consts.E_ELITE_CHEF_FREE_COOK
        return [('rpc_elite_chef_cook_back', {'errcode': code, 'data': payload, 'event': 5})]

    await _send(session, name, _identity('new_identity') + CHEF_SHOP_NEED + _roots('normal_stuffs_data'),
                lambda data, tw, now, bound: specials.cook(data, tw, values[0], now=now), replies)


async def _chef_shop(session, name, event, operate):
    def replies(code, payload, state):
        return [('rpc_elite_chef_shop_do_event', {'event': event, 'e_c': code, 'data': payload})]

    await _send(session, name, CHEF_SHOP_NEED, operate, replies)


async def _browse(session, name, event, *args):
    # imp_elite_chef_shop:13 -> elite_chef_shop_service:68,110,152.
    async with day_play.owner(session, specials.SHOP, name) as buyer:
        if buyer is None:
            return
        code, data = specials.browse_shops(session.app.world, buyer, *args)
        async with movement_delivery(session):
            await session.reply('rpc_elite_chef_shop_do_event', dict(event=event, e_c=code, data=data))


async def rpc_elite_chef_shop_get_recommend(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _browse(session, name, specials.E_SHOP_RECOMMEND)


async def rpc_elite_chef_shop_find_by_no(session, name, args):
    values = growth.parse(session, name, args, NUMBER)
    if values is not None:
        await _browse(session, name, specials.E_SHOP_BY_NO, *values)


async def rpc_elite_chef_shop_buy(session, name, args):
    values = growth.parse(session, name, args, PLAYER_ID, INSTANCE_ID, NUMBER, NUMBER)
    if values is None:
        return
    if session.state != 'IN_GAME' or session.entity is None:
        return
    code, payload = await specials.shop_purchase(session, *values)
    if code == specials.ERR_NOT_ITEM:
        # delivery_shop_page:905–913 removes this stale quote by its sid.
        payload = {'sid': values[1]}
    async with movement_delivery(session):
        await session.reply('rpc_elite_chef_shop_do_event',
                            {'event': specials.E_SHOP_BUY, 'e_c': code, 'data': payload})


async def rpc_elite_chef_shop_sell(session, name, args):
    values = growth.parse(session, name, args, INSTANCE_ID, NUMBER, ANY)
    if values is None:
        return
    await _chef_shop(session, name, specials.E_SHOP_SELL,
                     lambda data, tw, now, bound: specials.shop_sell(data, tw, now, *values, market=True))


async def rpc_elite_chef_shop_unsell(session, name, args):
    values = growth.parse(session, name, args, INSTANCE_ID)
    if values is None:
        return
    await _chef_shop(session, name, specials.E_SHOP_UNSELL,
                     lambda data, tw, now, bound: specials.shop_unsell(data, tw, values[0]))


# 大亨: stocks. Due orders are settled first and reported before the answer.

async def _stock(session, name, event, operate):
    def replies(code, payload, state):
        settled = [('stock_trade_do_event', specials.E_ORDER_SETTLE, specials.OK, row)
                   for row in payload.pop('events', ())]
        code = payload.pop('error', code)
        if code == specials.ERR_STOCK_UNKNOWN:
            day_play.gap(session, name, 'incomplete_stock_account')
        return settled + [('stock_trade_do_event', event, code, payload)]

    await _send(session, name, STOCK_NEED, operate, replies)


async def rpc_trader_stock_pend_order(session, name, args):
    values = growth.parse(session, name, args, NUMBER, NUMBER)
    if values is None:
        return
    await _stock(session, name, specials.E_PEND_ORDER,
                 lambda data, tw, now, bound: specials.pend_buy(data, tw, now, *values))


async def rpc_trader_stock_discard_order(session, name, args):
    values = growth.parse(session, name, args, INSTANCE_ID)
    if values is None:
        return
    await _stock(session, name, specials.E_DISCARD_ORDER,
                 lambda data, tw, now, bound: specials.discard_order(data, tw, now, values[0]))


async def rpc_trader_stock_sell_out(session, name, args):
    values = growth.parse(session, name, args, NUMBER, NUMBER)
    if values is None:
        return
    await _stock(session, name, specials.E_SELL_STOCK,
                 lambda data, tw, now, bound: specials.pend_sell(data, tw, now, *values))


async def rpc_trader_stock_notify_tip(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _send(session, name, _identity('last_stock_tip_ts'),
                lambda data, tw, now, bound: specials.notify_tip(data, now),
                lambda code, payload, state: [])


# 大亨: 歸歸

async def _turtle(session, name, event, operate):
    def replies(code, payload, state):
        return [('trader_turtle_do_event', event, code, payload)]

    await _send(session, name, TURTLE_NEED, operate, replies)


async def rpc_trader_turtle_gain(session, name, args):
    values = growth.parse(session, name, args, growth.string(32))
    if values is None:
        return
    await _turtle(session, name, specials.E_GAIN_TURTLE,
                  lambda data, tw, now, bound: specials.turtle_gain(data, tw, now, values[0]))


async def rpc_trader_turtle_daily_feed(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _turtle(session, name, specials.E_FEED_TURTLE,
                  lambda data, tw, now, bound: specials.turtle_feed(data, tw, now))


async def rpc_trader_turtle_touch(session, name, args):
    values = growth.parse(session, name, args, PLAYER_ID)
    if values is None:
        return
    await _turtle(session, name, specials.E_TOUCH_TURTLE,
                  lambda data, tw, now, bound: specials.turtle_touch(data, values[0]))


async def rpc_trader_turtle_change_name(session, name, args):
    values = growth.parse(session, name, args, growth.string(32))
    if values is None:
        return
    await _turtle(session, name, specials.E_CHANGE_NAME,
                  lambda data, tw, now, bound: specials.turtle_change_name(data, now, values[0]))


async def rpc_trader_turtle_change_visible(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _turtle(session, name, specials.E_CHANGE_VISIBLE,
                  lambda data, tw, now, bound: specials.turtle_change_visible(data))


async def rpc_trader_turtle_unlock_mesh(session, name, args):
    values = growth.parse(session, name, args, NUMBER)
    if values is None:
        return
    await _turtle(session, name, specials.E_UNLOCK_MESH,
                  lambda data, tw, now, bound: specials.turtle_unlock_mesh(data, tw, values[0]))


async def rpc_trader_turtle_select_mesh(session, name, args):
    values = growth.parse(session, name, args, growth.mapping(8))
    if values is None:
        return
    await _turtle(session, name, specials.E_SELECT_MESH,
                  lambda data, tw, now, bound: specials.turtle_select_mesh(data, tw, values[0]))


# 豪侠: drinking and talismans

async def _haoxia(session, name, reply, failed, need, operate):
    def replies(code, payload, state):
        if code != specials.OK:
            return [(reply, failed, {'err': code})]
        return [(reply, event, data) for event, data in payload['events']]

    await _send(session, name, need, operate, replies)


async def _drink(session, name, operate):
    await _haoxia(session, name, 'haoxia_drink_event', specials.REQUEST_TASK, HAOXIA_NEED,
                  operate)


def _pid(session):
    return session.app.codec.wire(session.entity.guid)


async def rpc_request_drink_task(session, name, args):
    values = growth.parse(session, name, args, NUMBER)
    if values is None:
        return
    await _drink(session, name,
                 lambda data, tw, now, bound: specials.request_drink(data, tw, now, values[0],
                                                                     _pid(session)))


async def rpc_handle_drink_phase(session, name, args):
    values = growth.parse(session, name, args, growth.integer(0, 2), growth.integer(0, 2))
    if values is None:
        return
    await _drink(session, name,
                 lambda data, tw, now, bound: specials.drink_phase(data, tw, now, *values,
                                                                   _pid(session), bound=bound))


async def rpc_quit_drink_game(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _drink(session, name,
                 lambda data, tw, now, bound: specials.quit_drink(data, tw, now))


async def rpc_turn_haoxia_punish(session, name, args):
    values = growth.parse(session, name, args, growth.flag)
    if values is None:
        return
    await _drink(session, name,
                 lambda data, tw, now, bound: specials.turn_punish(data, values[0]))


async def _symbol(session, name, failed, operate):
    await _haoxia(session, name, 'haoxia_symbol_event', failed, SYMBOL_NEED, operate)


async def rpc_start_draw_symbol(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _symbol(session, name, specials.SYNC_QUESTION,
                  lambda data, tw, now, bound: specials.start_draw(data))


async def rpc_choose_huafu_hard(session, name, args):
    values = growth.parse(session, name, args, NUMBER)
    if values is None:
        return
    await _symbol(session, name, specials.START_DRAW,
                  lambda data, tw, now, bound: specials.choose_hard(data, tw, now, values[0]))


async def rpc_finish_draw_symbol(session, name, args):
    values = growth.parse(session, name, args, growth.string(512, empty=True), growth.flag)
    if values is None:
        return
    await _symbol(session, name, specials.SUBMIT_DRAW,
                  lambda data, tw, now, bound: specials.finish_draw(data, *values))


async def rpc_confirm_symbol(session, name, args):
    values = growth.parse(session, name, args, growth.flag)
    if values is None:
        return
    await _symbol(session, name, specials.HUAFU_CONFIRM,
                  lambda data, tw, now, bound: specials.confirm_symbol(data, tw, values[0],
                                                                       bound=bound))


async def rpc_break_draw_symbol(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _symbol(session, name, specials.BREAK_DRAW,
                  lambda data, tw, now, bound: specials.break_draw(data))


# 聚义平冤

async def rpc_xuanshang_fetch_data(session, name, args):
    checks = (growth.mapping(8),) + ((ANY,) if len(args) == 2 else ())
    values = growth.parse(session, name, args, *checks)
    if values is None:
        return
    await _send(session, name, BOUNTY_NEED,
                lambda data, tw, now, bound: specials.bounty_page(values[0]),
                lambda code, payload, state: [('rpc_xuanshang_fetch_data_back', payload)])


async def rpc_xuanshang_get_total_num_by_play_index(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    # {play_no: bounties posted by others}; there are none.
    await _send(session, name, BOUNTY_NEED, lambda data, tw, now, bound: (specials.OK, {}),
                lambda code, payload, state: [('rpc_reward_classfify_fetch_back', payload)])


async def rpc_xuanshang_publish(session, name, args):
    values = growth.parse(session, name, args, NUMBER, COUNT, COUNT, NUMBER)
    if values is None:
        return
    await _send(session, name, BOUNTY_NEED,
                lambda data, tw, now, bound: specials.publish_bounty(data, tw, now, *values),
                lambda code, payload, state: [('rpc_xuanshang_publish_back', code)])


async def rpc_xuanshang_fetch(session, name, args):
    values = growth.parse(session, name, args, INSTANCE_ID, NUMBER)
    if values is None:
        return
    await _send(session, name, BOUNTY_NEED,
                lambda data, tw, now, bound: specials.fetch_bounty(data, values[0]),
                lambda code, payload, state: [('rpc_xuanshang_fetch_back', code, values[0])])


async def rpc_xuanshang_cancel(session, name, args):
    values = growth.parse(session, name, args, INSTANCE_ID)
    if values is None:
        return
    await _send(session, name, BOUNTY_NEED,
                lambda data, tw, now, bound: specials.cancel_bounty(data, tw, values[0],
                                                                    bound=bound),
                lambda code, payload, state: [('rpc_xuanshang_cancel_back', code)],
                full=specials.ERR_XUANSHANG_STUFF_FULL)


def _method(handler, *arity):
    return Method(handler, arity, 'catalog')


ROUTES = {handler.__name__: _method(handler, *arity) for handler, arity in (
    (assassination_get_tasks_by_page, (3,)),
    (assassination_pickup_task, (3,)),
    (assassination_finish_task, (2,)),
    (assassination_return_task, (2,)),
    (assassination_publish_task, (1,)),
    (assassination_get_target_state, (0,)),
    (assassination_release_bee, (0,)),
    (assassination_upgrade_bee, (0,)),
    (assassination_enter_pvp, (1,)),
    (assassination_target_out_pvp_circle, (0,)),
    (xingshang_get_npc_inventory, (2,)),
    (xingshang_buy_goods, (6,)),
    (xingshang_sell_goods, (5,)),
    (yabiao_request, (0, 1)),
    (yabiao_arrive_milestone, (0,)),
    (yabiao_finish_xingshang, (0,)),
    (yabiao_change_dest, (1,)),
    (yabiao_refresh_count, (0,)),
    (yabiao_change_buying_state, (1,)),
    (antique_bury, (4,)),
    (antique_get_back, (1,)),
    (antique_try_to_get_back, (1,)),
    (antique_hand_antique_get_reward, (1,)),
    (antique_dunhuang_get_daily_material, (0,)),
    (rpc_rob_antique_evaluate, (1, 2)),
    (rpc_rob_antique_obtain_collection_reward, (0,)),
    (rpc_elite_chef_cook, (1,)),
    (rpc_elite_chef_shop_get_recommend, (0,)),
    (rpc_elite_chef_shop_find_by_no, (1,)),
    (rpc_elite_chef_shop_buy, (4,)),
    (rpc_elite_chef_shop_sell, (3,)),
    (rpc_elite_chef_shop_unsell, (1,)),
    (rpc_trader_stock_pend_order, (2,)),
    (rpc_trader_stock_discard_order, (1,)),
    (rpc_trader_stock_sell_out, (2,)),
    (rpc_trader_stock_notify_tip, (0,)),
    (rpc_trader_turtle_gain, (1,)),
    (rpc_trader_turtle_daily_feed, (0,)),
    (rpc_trader_turtle_touch, (1,)),
    (rpc_trader_turtle_change_name, (1,)),
    (rpc_trader_turtle_change_visible, (0,)),
    (rpc_trader_turtle_unlock_mesh, (1,)),
    (rpc_trader_turtle_select_mesh, (1,)),
    (rpc_request_drink_task, (1,)),
    (rpc_handle_drink_phase, (2,)),
    (rpc_quit_drink_game, (0,)),
    (rpc_turn_haoxia_punish, (1,)),
    (rpc_start_draw_symbol, (0,)),
    (rpc_choose_huafu_hard, (1,)),
    (rpc_finish_draw_symbol, (2,)),
    (rpc_confirm_symbol, (1,)),
    (rpc_break_draw_symbol, (0,)),
    (rpc_xuanshang_fetch_data, (1, 2)),
    (rpc_xuanshang_get_total_num_by_play_index, (0,)),
    (rpc_xuanshang_publish, (4,)),
    (rpc_xuanshang_fetch, (2,)),
    (rpc_xuanshang_cancel, (1,)),
)}

# Real requests whose rules are not in the client.
for _name, _arity, _reason in (
        ('xingshang_commit_huodan', 0, 'huodan_rules_unknown'),
        ('xingshang_drop_huodan', 0, 'huodan_rules_unknown'),
        ('xingshang_get_guild_money', 0, 'guild_money_rules_unknown'),
        ('xingshang_weibi_npc', 0, 'weibi_rules_unknown'),
        ('yabiao_accelerate_npc_request', 0, 'accelerate_vote_rules_unknown'),
        ('yabiao_accelerate_vote_ack', 1, 'accelerate_vote_rules_unknown'),
        ('antique_dig_over', 2, 'no_other_player_antiques'),
        ('antique_dig_over_return', 2, 'no_other_player_antiques'),
        ('antique_give_up_dig', 0, 'no_other_player_antiques')):
    ROUTES[_name] = _method(_gap_only(_reason, *(ANY,) * _arity), _arity)
