"""TW 63.1.1.79 welfare growth requests: level gifts, funds, bank, treasury, green hand.

server-only draft.

Registers only the P6-C routes. silver_bank_refresh, jieyuan_fund_refresh,
online_gift_*, mall_* and the other gift queries stay in imp_gifts.py.
All argument errors fail closed: record `invalid_argument` and send nothing.
"""
import time

from hjyy.services import beginner_treasury, day_play, silver_bank, welfare
from hjyy.sync import welfare as welfare_sync
from hjyy.sync.daily import supports_bound_items
from hjyy.sync.welfare import BANK, BENEFIT, FUND, GREEN_HAND, TREASURY
from .registry import Method

INT_MAX = 2**31 - 1
POS = (1, INT_MAX)  # positive ids and money
NONNEG = (0, INT_MAX)
FLAG = (0, 1)


def _ints(session, name, args, bounds):
    if len(args) != len(bounds):
        day_play.gap(session, name, 'invalid_argument')
        return None
    values = []
    for value, (low, high) in zip(args, bounds):
        if type(value) is not int or not low <= value <= high:
            day_play.gap(session, name, 'invalid_argument')
            return None
        values.append(value)
    return values


async def _run(session, name, root, *, operate, replies, prepare=None):
    async with day_play.owner(session, root, name) as player:
        if player is None:
            return
        schema = player.actor.properties.schema
        if root == 'base':
            base = schema.children.get('base')
            if base is None or 'welfare_reward' not in base.children:
                day_play.gap(session, name, 'welfare_roots_not_integrated')
                return
        elif root == BANK:
            bank = schema.children.get(BANK)
            if bank is None or 'day_exchanged' not in bank.children:
                day_play.gap(session, name, 'welfare_roots_not_integrated')
                return
        tw, now = session.app.world.tw, int(time.time())
        bound = supports_bound_items(schema)
        out = {}

        def before(data):
            welfare_sync.prepare(data, tw, root)
            if prepare is not None:
                prepare(data, tw, now)

        def apply_operate(data):
            return operate(data, tw, now, bound, out)

        def build(code, state):
            return replies(code, state, out, tw, now)

        await day_play.transact(session, player, name, before, apply_operate, build)


def _tick_login(data, tw, now):
    welfare.tick_login_fund(data, tw, now)


def _refresh_bank(data, tw, now):
    silver_bank.refresh_day(tw, data[BANK], now)


async def get_level_gift_bag(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    idx, = values

    def operate(data, tw, now, bound, out):
        return welfare.level_gift_claim(data, tw, idx, bound=bound)

    def replies(code, state, out, tw, now):
        return [('rpc_get_level_gift', code, {})]

    await _run(session, name, BENEFIT, operate=operate, replies=replies)


async def rpc_level_gift_get_free_gift(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    idx, = values

    def operate(data, tw, now, bound, out):
        code = welfare.level_gift_claim(data, tw, idx, bound=bound)
        if code == day_play.OK:
            out['level'] = tw.rows['level_gift_conf'][idx]['lv']
        return code

    def replies(code, state, out, tw, now):
        back = {'level': out['level']} if code == day_play.OK else {}
        return [('level_gift_do_event', {'err_code': code, 'event': 'get_free_gift',
                                         'back_data': back})]

    await _run(session, name, BENEFIT, operate=operate, replies=replies)


async def fund_unlock_fund(session, name, args):
    values = _ints(session, name, args, ())
    if values is None:
        return

    def operate(data, tw, now, bound, out):
        code, event = welfare.fund_unlock(data, tw, now)
        out['event'] = event
        return code

    def replies(code, state, out, tw, now):
        return [('fund_do_event', {'event': out.get('event', welfare.EVENT_UNLOCK_FUND),
                                   'errcode': code, 'data': {}})]

    await _run(session, name, FUND, operate=operate, replies=replies, prepare=_tick_login)


async def fund_get_level_reward(session, name, args):
    values = _ints(session, name, args, (NONNEG, NONNEG))
    if values is None:
        return
    fund_type, level = values

    def operate(data, tw, now, bound, out):
        code, money = welfare.fund_level_reward(data, tw, fund_type, level)
        out['money'] = money
        return code

    def replies(code, state, out, tw, now):
        payload = {'return_money': out.get('money', 0)} if code == day_play.OK else {}
        return [('fund_do_event', {'event': welfare.EVENT_GET_LEVEL_REWARD,
                                   'errcode': code, 'data': payload})]

    await _run(session, name, FUND, operate=operate, replies=replies, prepare=_tick_login)


async def fund_get_level_reward_multi(session, name, args):
    values = _ints(session, name, args, (NONNEG,))
    if values is None:
        return
    fund_type, = values

    def operate(data, tw, now, bound, out):
        code, total = welfare.fund_level_reward_multi(data, tw, fund_type)
        out['money'] = total
        return code

    def replies(code, state, out, tw, now):
        ok = code == day_play.OK
        event = welfare.EVENT_FINISH_LEVEL_REWARD if ok else welfare.EVENT_GET_LEVEL_REWARD
        payload = {'return_money': out.get('money', 0)} if ok else {}
        return [('fund_do_event', {'event': event, 'errcode': code, 'data': payload})]

    await _run(session, name, FUND, operate=operate, replies=replies, prepare=_tick_login)


async def fund_get_login_reward(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    login_day, = values

    def operate(data, tw, now, bound, out):
        code, money = welfare.fund_login_reward(data, tw, login_day)
        out['money'] = money
        return code

    def replies(code, state, out, tw, now):
        payload = {'return_money': out.get('money', 0)} if code == day_play.OK else {}
        return [('fund_do_event', {'event': welfare.EVENT_GET_LOGIN_REWARD,
                                   'errcode': code, 'data': payload})]

    await _run(session, name, FUND, operate=operate, replies=replies, prepare=_tick_login)


async def silver_bank_deposit(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    money, = values

    def operate(data, tw, now, bound, out):
        return silver_bank.deposit(data, tw, money, now)

    def replies(code, state, out, tw, now):
        payload = {'money': money} if code == day_play.OK else {}
        return [('rpc_silver_bank', 'deposit', code, payload)]

    await _run(session, name, BANK, operate=operate, replies=replies, prepare=_refresh_bank)


async def silver_bank_withdraw(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    money, = values

    def operate(data, tw, now, bound, out):
        return silver_bank.withdraw(data, tw, money, now)

    def replies(code, state, out, tw, now):
        payload = {'money': money} if code == day_play.OK else {}
        return [('rpc_silver_bank', 'withdraw', code, payload)]

    await _run(session, name, BANK, operate=operate, replies=replies, prepare=_refresh_bank)


async def silver_bank_fetch_interest(session, name, args):
    values = _ints(session, name, args, ())
    if values is None:
        return

    def operate(data, tw, now, bound, out):
        return silver_bank.fetch_interest(data, tw, now)

    def replies(code, state, out, tw, now):
        return [('rpc_silver_bank', 'fetch_interest', code, {})]

    await _run(session, name, BANK, operate=operate, replies=replies, prepare=_refresh_bank)


async def jieyuan_fund_fetch_interest(session, name, args):
    values = _ints(session, name, args, ())
    if values is None:
        return

    def operate(data, tw, now, bound, out):
        return silver_bank.jieyuan_fetch_interest(data, tw, now)

    def replies(code, state, out, tw, now):
        return [('rpc_jieyuan_fund_back', {'event': 'jieyuan_fund_fetch_interest',
                                           'errcode': code, 'data': {}})]

    await _run(session, name, BANK, operate=operate, replies=replies, prepare=_refresh_bank)


async def jieyuan_fund_try_withdraw(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    money, = values

    def operate(data, tw, now, bound, out):
        return silver_bank.jieyuan_try_withdraw(data, tw, money, now)

    def replies(code, state, out, tw, now):
        payload = {'money': money} if code == day_play.OK else {}
        return [('rpc_jieyuan_fund_back', {'event': 'jieyuan_fund_try_withdraw',
                                           'errcode': code, 'data': payload})]

    await _run(session, name, BANK, operate=operate, replies=replies, prepare=_refresh_bank)


async def jieyuan_fund_set_open(session, name, args):
    values = _ints(session, name, args, (FLAG,))
    if values is None:
        return
    flag, = values

    def operate(data, tw, now, bound, out):
        return silver_bank.jieyuan_set_open(data, tw, flag)

    def replies(code, state, out, tw, now):
        return [('rpc_jieyuan_fund_back', {'event': 'jieyuan_fund_set_open',
                                           'errcode': code, 'data': {}})]

    await _run(session, name, BANK, operate=operate, replies=replies, prepare=_refresh_bank)


async def jieyuan_fund_set_drawwith_lock(session, name, args):
    values = _ints(session, name, args, (FLAG,))
    if values is None:
        return
    flag, = values

    def operate(data, tw, now, bound, out):
        return silver_bank.jieyuan_set_drawwith_lock(data, tw, flag)

    def replies(code, state, out, tw, now):
        return [('rpc_jieyuan_fund_back', {'event': 'jieyuan_fund_set_drawwith_lock',
                                           'errcode': code, 'data': {}})]

    await _run(session, name, BANK, operate=operate, replies=replies, prepare=_refresh_bank)


async def base_get_welfare_reward(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    idx, = values

    def operate(data, tw, now, bound, out):
        return welfare.welfare_reward(data, tw, idx, bound=bound)

    def replies(code, state, out, tw, now):
        return [('base_get_welfare_reward_back', code, {})]

    await _run(session, name, 'base', operate=operate, replies=replies)


async def rpc_beginner_treasury_fetch_task(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    task_id, = values

    def operate(data, tw, now, bound, out):
        code, payload = beginner_treasury.fetch_task(data, tw, task_id)
        out['data'] = payload
        return code

    def replies(code, state, out, tw, now):
        payload = out.get('data', {}) if code == day_play.OK else {}
        messages = []
        if (not code and task_id in beginner_treasury.chains(tw)
                and 'tasks_data' in state and 'tasks_finish_map' in state):
            # Like chapter._announce(INSERT), only after the owner delta.
            # The handbook event alone only refreshes the UI (:87–89).
            from hjyy.services import chapter
            number = payload['task_no']
            tid, = (key for key, row in chapter.instances(state[chapter.TASKS]) if row['No'] == number)
            messages.append(('task_event_from_server', tid, {'task_no': number}, chapter.INSERT, []))
        messages.append(('rpc_beginner_treasury_do_event', beginner_treasury.EVENT_FETCH_TASK, code, payload))
        return messages

    await _run(session, name, TREASURY, operate=operate, replies=replies)


async def rpc_beginner_treasury_get_reward(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    task_id, = values

    def operate(data, tw, now, bound, out):
        code, payload = beginner_treasury.get_reward(data, tw, task_id, bound=bound)
        out['data'] = payload
        return code

    def replies(code, state, out, tw, now):
        payload = out.get('data', {}) if code == day_play.OK else {}
        return [('rpc_beginner_treasury_do_event', beginner_treasury.EVENT_GET_REWARD,
                 code, payload)]

    await _run(session, name, TREASURY, operate=operate, replies=replies)


async def rpc_beginner_treasury_get_all_reward(session, name, args):
    values = _ints(session, name, args, ())
    if values is None:
        return

    def operate(data, tw, now, bound, out):
        code, payload = beginner_treasury.get_all_reward(data, tw, bound=bound)
        out['data'] = payload
        return code

    def replies(code, state, out, tw, now):
        payload = out.get('data', {}) if code == day_play.OK else {}
        return [('rpc_beginner_treasury_do_event', beginner_treasury.EVENT_GET_ALL_REWARD,
                 code, payload)]

    await _run(session, name, TREASURY, operate=operate, replies=replies)


async def rpc_beginner_treasury_get_token_reward(session, name, args):
    values = _ints(session, name, args, (POS,))
    if values is None:
        return
    reward_id, = values

    def operate(data, tw, now, bound, out):
        code, payload = beginner_treasury.get_token_reward(data, tw, reward_id, bound=bound)
        out['data'] = payload
        return code

    def replies(code, state, out, tw, now):
        payload = out.get('data', {}) if code == day_play.OK else {}
        return [('rpc_beginner_treasury_do_event', beginner_treasury.EVENT_GET_TOKEN_REWARD,
                 code, payload)]

    await _run(session, name, TREASURY, operate=operate, replies=replies)


async def rpc_green_hand_reward_receive_by_no(session, name, args):
    values = _ints(session, name, args, (NONNEG, NONNEG, POS))
    if values is None:
        return
    stage_no, task_no, reward_no = values

    def operate(data, tw, now, bound, out):
        code, payload = beginner_treasury.green_hand_receive(
            data, tw, stage_no, task_no, reward_no, bound=bound)
        out['data'] = payload
        return code

    def replies(code, state, out, tw, now):
        if code == day_play.OK:
            payload = dict(out.get('data', {}))
            payload['errcode'] = code
        else:
            payload = {'errcode': code}
        return [('do_green_hand_event', 'e_green_hand_reward', payload)]

    await _run(session, name, GREEN_HAND, operate=operate, replies=replies)


ROUTES = {
    'get_level_gift_bag': Method(get_level_gift_bag, (1,), 'catalog'),
    'rpc_level_gift_get_free_gift': Method(rpc_level_gift_get_free_gift, (1,), 'catalog'),
    'fund_unlock_fund': Method(fund_unlock_fund, (0,), 'catalog'),
    'fund_get_level_reward': Method(fund_get_level_reward, (2,), 'catalog'),
    'fund_get_level_reward_multi': Method(fund_get_level_reward_multi, (1,), 'catalog'),
    'fund_get_login_reward': Method(fund_get_login_reward, (1,), 'catalog'),
    'silver_bank_deposit': Method(silver_bank_deposit, (1,), 'catalog'),
    'silver_bank_withdraw': Method(silver_bank_withdraw, (1,), 'catalog'),
    'silver_bank_fetch_interest': Method(silver_bank_fetch_interest, (0,), 'catalog'),
    'jieyuan_fund_fetch_interest': Method(jieyuan_fund_fetch_interest, (0,), 'catalog'),
    'jieyuan_fund_try_withdraw': Method(jieyuan_fund_try_withdraw, (1,), 'catalog'),
    'jieyuan_fund_set_open': Method(jieyuan_fund_set_open, (1,), 'catalog'),
    'jieyuan_fund_set_drawwith_lock': Method(jieyuan_fund_set_drawwith_lock, (1,), 'catalog'),
    'base_get_welfare_reward': Method(base_get_welfare_reward, (1,), 'catalog'),
    'rpc_beginner_treasury_fetch_task': Method(rpc_beginner_treasury_fetch_task, (1,), 'catalog'),
    'rpc_beginner_treasury_get_reward': Method(rpc_beginner_treasury_get_reward, (1,), 'catalog'),
    'rpc_beginner_treasury_get_all_reward': Method(rpc_beginner_treasury_get_all_reward, (0,), 'catalog'),
    'rpc_beginner_treasury_get_token_reward': Method(rpc_beginner_treasury_get_token_reward, (1,), 'catalog'),
    'rpc_green_hand_reward_receive_by_no': Method(rpc_green_hand_reward_receive_by_no, (3,), 'catalog'),
}
