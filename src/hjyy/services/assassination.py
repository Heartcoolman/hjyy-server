"""TW 63.1.1.79 红榜追击 (play_index 22). server-only draft.

Client evidence
- common/consts/assassination_consts.py: ERR_* (ERR_OK=1), E_* events, task
  states, MAX_PVE_INDEX=19, MAX_PVP_INDEX=22, PAGE_RANGE=15.
- client/service/assassination/assassination_service.py: call arities,
  assassination_do_event reads d['event'/'errcode'/'data'], current_task is read
  as .task_lv, .task_id and .ID.
- gui assassin_main.fill_list_page: each row is {'task': {'No', 'ID',
  'task_lv', ...}} and No must exist in the tasks table.
- Tables: assassination (PvE level, token), assassination_baibang_base (task_id
  in tasks, award_no), assassination_pvp (bounty range, money_type 2),
  assassination_level_tian_price, assassination_bee_skill, assassination_init.

Inference
- PvP task_lv 20..22 map to assassination_pvp rows 1..3.
- all_number is the daily limit of accepted bounties (game day).
- The token in shengsi_type must be held to accept and is spent on completion.
- A bee upgrade from level L costs what row L lists; the last row lists none.
- Pages start at 1. Repeated 天 bounties are counted per week.

SERVER_DRAFT_POLICY
- One offline server: the PvE board is every baibang row of that level, once per
  day per character. A client finish request settles it without proof of the
  fight. assassination_service.py:172,334 reads pages and publishes a single
  order. The shared page is a projection of the publisher's durable receipts.
  There is no second write after network delivery.

Gaps
- Publish limits, bounty settlement and refunds, reputation, the PvP instance,
  target positions and the task-system objective are not in the client.
"""
import json

from hjyy.protocol.prop_codec import decimal_int
from hjyy.services import day_play, xingdang_growth as growth
from hjyy.services.cycled_tasks import _consume
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.store import _unpack

ROOT = 'assassination'
OK = 1
ERR_NO_TASK = 2
ERR_STATE = 3
ERR_SILVER_LIMIT = 6
ERR_GOLD_LIMIT = 7
ERR_LEVEL_LIMIT = 8
ERR_HAS_TASK = 9
ERR_TASK_NUM_LIMIT = 10
ERR_SHENGSI_LIMIT = 11
ERR_TASK_LEVEL = 12
ERR_TARGET_IS_NONE = 13
ERR_TARGET_WRONG = 15
ERR_AWARD_LIMIT = 20
ERR_TIME_CD = 21
ERR_YUELI_LIMIT = 22
ERR_BEE_MAX_LEVEL = 23
E_PICKUP_TASK, E_FINISH_TASK, E_RETURN_TASK, E_GET_TASKS, E_PUBLISH_TASK = 1, 2, 3, 4, 5
E_ENTER_PVP, E_GET_TARGET_STATE, E_LEAVE_PVP, E_RELEASE_BEE, E_UPGRADE_BEE = 6, 7, 9, 11, 12
STATE_INIT, STATE_DURING = 1, 2
MAX_PVE_INDEX, MAX_PVP_INDEX, PAGE_RANGE = 19, 22, 15
SELF_PUBLISH = -2
PVP_OFFSET = 19

def public_orders(db):
    """Read only the assassination root, never publish another player's save.

    sync.store._pack uses arrays of [key,value] for maps. The private
    published ledger and the silver debit already share one checkpoint.
    This also recovers pre-P11 orders whose original reply never reached
    the publisher. A different SQLite realm cannot contribute entries.
    """
    result = {}
    for (packed,) in db.execute("""
        SELECT json_extract(root.value, '$[1]')
          FROM sync_state AS s, json_each(s.document, '$.map') AS root
         WHERE instr(s.document, '"published"')>0
           AND json_extract(root.value, '$[0]')='assassination'
        """):
        for ident, record in _unpack(json.loads(packed)).get('published', {}).items():
            if (PVP_OFFSET < record.get('task_lv', 0) <= MAX_PVP_INDEX
                    and record.get('price', 0) > 0 and record.get('target')):
                result[ident] = {key: record[key] for key in ('task_lv', 'target', 'price')}
    return result


def state_of(data, tw, now):
    """The hunt root with today's counters. Legacy saves get empty fields."""
    state = data.setdefault(ROOT, {})
    for name, value in (('has_pick_num', 0), ('bee_skill_level', 1), ('last_bee_time', 0),
                        ('current_task', {}), ('pool', {}), ('published', {}), ('done_day', {})):
        state.setdefault(name, value)
    today = day_play.game_day(tw, now).toordinal()
    if state.get('pick_day') != today:
        state['pick_day'] = today
        state['has_pick_num'] = 0
        state['done_day'] = {}
    return state


def _level(value):
    if type(value) is int:
        return value
    # assassination_service.py:172,239. Preserve the signed self-publish
    # selector but reject repeated signs before looking up a page.
    if type(value) is str and len(value) <= 4 and not value.startswith('+'):
        return decimal_int(value, signed=True)
    return None


def _pve_id(day, number):
    return f'npc{day}_{number}'


def _item(task_id, number, task_lv, status=STATE_INIT, **extra):
    task = dict(ID=task_id, No=number, task_lv=task_lv, state=status, **extra)
    return {'task': task, 'task_lv': task_lv}


def _pve_rows(tw, task_lv):
    return sorted((row for row in tw.rows['assassination_baibang_base'].values()
                   if row['task_level'] == task_lv), key=lambda row: row['task_id'])


def get_tasks(data, tw, task_lvs, star, page, now, board):
    state = state_of(data, tw, now)
    if type(task_lvs) not in (list, tuple):
        task_lvs = [task_lvs]
    levels = [_level(value) for value in task_lvs]
    if not levels or any(lv is None or lv != SELF_PUBLISH and not 1 <= lv <= MAX_PVP_INDEX
                         for lv in levels):
        return ERR_TASK_LEVEL, {}
    found = []
    for lv in levels:
        if lv == SELF_PUBLISH:
            found += [_item(key, 0, row['task_lv'], target_id=row.get('target', ''))
                      for key, row in sorted(state['published'].items())]
        elif lv <= MAX_PVE_INDEX:
            for row in _pve_rows(tw, lv):
                task_id = _pve_id(state['pick_day'], row['task_id'])
                if task_id not in state['done_day']:
                    found.append(_item(task_id, row['task_id'], lv))
        else:
            found += [_item(key, 0, lv, award=row['price'], target_id=row['target'])
                      for key, row in sorted(board.items()) if row['task_lv'] == lv]
    start = (max(page, 1) - 1) * PAGE_RANGE
    return OK, {'tasks': found[start:start + PAGE_RANGE]}


def _rules(tw, task_lv):
    """(level requirement, token number, token count) of one bounty level."""
    if task_lv <= MAX_PVE_INDEX:
        row = tw.rows['assassination'].get(task_lv)
    else:
        row = tw.rows['assassination_pvp'].get(task_lv - PVP_OFFSET)
    if row is None:
        return None
    return row['level_req'], row.get('shengsi_type'), row.get('shengsi_req', 0)


def _held(data, number):
    return sum(item['wrap_count'] for _, item in item_entries(data.get(NORMAL_BAG, {}))
               if item['No'] == number)


def pickup(data, tw, task_lv, task_id, now, board):
    state = state_of(data, tw, now)
    lv = _level(task_lv)
    rules = None if lv is None or lv < 1 else _rules(tw, lv)
    if rules is None:
        return ERR_TASK_LEVEL, {}
    level_req, token, count = rules
    if data['base']['level'] < level_req:
        return ERR_LEVEL_LIMIT, {}
    if state['current_task']:
        return ERR_HAS_TASK, {}
    if state['has_pick_num'] >= tw.rows['assassination_init'][1]['all_number']:
        return ERR_TASK_NUM_LIMIT, {}
    target = ''
    if lv <= MAX_PVE_INDEX:
        numbers = [row['task_id'] for row in _pve_rows(tw, lv)
                   if _pve_id(state['pick_day'], row['task_id']) == task_id]
        if not numbers or task_id in state['done_day']:
            return ERR_NO_TASK, {}
        number = numbers[0]
    else:
        row = board.get(task_id)
        if row is None or row['task_lv'] != lv:
            return ERR_NO_TASK, {}
        number, target = 0, row['target']
    if token and _held(data, token) < count:
        return ERR_SHENGSI_LIMIT, {}
    state['current_task'] = {'task_lv': lv, 'task_id': task_id, 'ID': task_id}
    state['pool'] = {task_id: {'No': number, 'task_lv': lv, 'state': STATE_DURING, 'ts': int(now)}}
    state['has_pick_num'] += 1
    state['has_pick_time'] = int(now)
    payload = {'task_lv': lv, 'task_id': task_id}
    if target:
        payload['target_id'] = target
    return OK, payload


def _current(state, task_lv, task_id):
    task = state['current_task']
    return bool(task) and task.get('task_id') == task_id and task.get('task_lv') == _level(task_lv)


def finish(data, tw, task_lv, task_id, now, *, bound):
    state = state_of(data, tw, now)
    if not _current(state, task_lv, task_id):
        return ERR_NO_TASK, {}
    lv = state['current_task']['task_lv']
    if lv > MAX_PVE_INDEX:
        raise day_play.Unsupported('bounty_kill_cannot_be_verified')
    record = state['pool'].get(task_id)
    if record is None or record.get('state') != STATE_DURING:
        return ERR_STATE, {}
    number = record['No']
    row = next((r for r in _pve_rows(tw, lv) if r['task_id'] == number), None)
    if row is None:
        raise day_play.Unsupported('bounty_row_missing')
    _, token, count = _rules(tw, lv)
    if token and count and not _consume(data, token, count):
        return ERR_SHENGSI_LIMIT, {}
    stuffs, unpaid = growth.reward(data, tw, row['award_no'], bound=bound)
    state['current_task'] = {}
    state['pool'] = {}
    state['done_day'] = {**state['done_day'], task_id: state['pick_day']}
    task = _item(task_id, number, lv, STATE_DURING, stuffs=stuffs)['task']
    return OK, {**task, 'unpaid': unpaid}


def give_up(data, tw, task_lv, task_id, now):
    state = state_of(data, tw, now)
    if not _current(state, task_lv, task_id):
        return ERR_NO_TASK, {}
    lv = state['current_task']['task_lv']
    number = state['pool'].get(task_id, {}).get('No', 0)
    state['current_task'] = {}
    state['pool'] = {}
    return OK, _item(task_id, number, lv)['task']


def bounty_range(tw, task_lv, repeat):
    """Allowed bounty for a player order. `repeat` is this week's 天 count so far."""
    row = tw.rows['assassination_pvp'][task_lv - PVP_OFFSET]
    if task_lv == PVP_OFFSET + 1 and repeat >= 1:
        table = tw.rows['assassination_level_tian_price']
        price = table[min(repeat, max(table))]
        return price['price_min'], price['price_max'], row
    return row['least_award'], row['most_award'], row


def publish(data, tw, order, now, task_id):
    state = state_of(data, tw, now)
    lv = _level(order.get('task_lv'))
    if lv is None or lv - PVP_OFFSET not in tw.rows['assassination_pvp']:
        return ERR_TASK_LEVEL, {}
    target, award = order.get('target_id'), order.get('award')
    if type(target) is not str or not target or len(target) > 64:
        return ERR_TARGET_IS_NONE, {}
    nickname = data['base'].get('nickname')
    if nickname and order.get('target_nickname') == nickname:
        return ERR_TARGET_WRONG, {}
    current_week = day_play.week_of(day_play.game_day(tw, now))
    week = current_week[0] * 100 + current_week[1]
    if state.get('publish_week') != week:
        state['publish_week'], state['publish_week_count'] = week, 0
    if 'publish_week_count' not in state:
        # Recover the repeat-price tier only from this week's durable
        # publication receipts, never from requests or the public page.
        orders = (row for row in state['published'].values() if row.get('task_lv') == PVP_OFFSET + 1)
        state['publish_week_count'] = sum(
            day_play.week_of(day_play.game_day(tw, receipt['ts'])) == current_week
            for receipt in orders if receipt.get('ts'))
    low, high, row = bounty_range(tw, lv, state['publish_week_count'])
    if data['base']['level'] < row['level_req']:
        return ERR_LEVEL_LIMIT, {}
    if type(award) is not int or not low <= award <= high:
        return ERR_AWARD_LIMIT, {}
    if not growth.pay(data, row['money_type'], award):
        return ERR_SILVER_LIMIT, {}
    record = {'task_lv': lv, 'target': target, 'price': award, 'ts': int(now),
              'money_type': row['money_type']}
    state['published'] = {**state['published'], task_id: record}
    if lv == PVP_OFFSET + 1:
        state['publish_week_count'] += 1
    return OK, {'task_lv': lv, 'task_id': task_id, 'target_id': target, 'award': award}


def target_state(data, tw, now):
    state = state_of(data, tw, now)
    if state['current_task'].get('task_lv', 0) <= MAX_PVE_INDEX:
        return ERR_NO_TASK, {}
    raise day_play.Unsupported('target_position_unavailable')


def release_bee(data, tw, now):
    state = state_of(data, tw, now)
    if not state['current_task']:
        return ERR_NO_TASK, {}
    row = tw.get('assassination_bee_skill', state['bee_skill_level'])
    if now - state['last_bee_time'] < row['cd']:
        return ERR_TIME_CD, {}
    state['last_bee_time'] = int(now)
    return OK, {'life_time': row['life_time'], 'last_bee_time': int(now)}


def upgrade_bee(data, tw, now):
    state = state_of(data, tw, now)
    level = state['bee_skill_level']
    rows = tw.rows['assassination_bee_skill']
    if level + 1 not in rows:
        return ERR_BEE_MAX_LEVEL, {}
    if not growth.pay(data, 3, rows[level].get('gold_quest', 0)):
        return ERR_GOLD_LIMIT, {}
    if not growth.pay_yueli(data, rows[level].get('yueli_quest', 0)):
        return ERR_YUELI_LIMIT, {}
    state['bee_skill_level'] = level + 1
    return OK, {'bee_skill_level': level + 1}


def enter_pvp(data, tw, now):
    state = state_of(data, tw, now)
    if state['current_task'].get('task_lv', 0) <= MAX_PVE_INDEX:
        return ERR_NO_TASK, {}
    raise day_play.Unsupported('pvp_instance_unavailable')
