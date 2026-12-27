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
- One copy, three connected roles. The same-space restriction comes from
  ERR_NOT_SAME_SPACE. A scene change, logout, expiry or withdrawal refunds
  the issuer. Check issuer's one-way enemy list (friend_service:946-949)
  against p12_friend_enemies. No offline tracking or cross-server PvP.
- tasks[9801..].kill_battle_npc_list, kill_battle_npc_no_evil and
  spaces.sN.npc identify each private BattleNpc. The archive has no matching
  npcs_fight_template rows. Use the unscaled monster_attrs baseline referenced
  by attr_formula_data/formula_npc at battle_npc/base.level's default (1).
- assassination_service:111-146,318-337,379-394,586 reads task_no, target_id,
  kt, space_no, pos and space_id. assassination_publish:262,331 supplies
  task_lv, target_id and award. Order ownership and deadlines stay server-side.
- assassination_pvp.live_time/time_search/time_kill use (h,m,s). No fee,
  title, tombstone or bonus is inferred. Pay exactly the silver in escrow.
"""
import json
import time
from dataclasses import dataclass
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.sync.schema import View

from hjyy.protocol.prop_codec import decimal_int
from hjyy.services import b2_xingdang_jail as jobs, day_play, trade, xingdang_growth as growth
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
ERR_NOT_ENEMY = 19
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
    if not levels or any(lv is None or lv not in (SELF_PUBLISH, -1) and not 1 <= lv <= MAX_PVP_INDEX
                         for lv in levels):
        return ERR_TASK_LEVEL, {}
    found = []
    for lv in levels:
        if lv == -1:
            found.extend(_item(key, 0, r['task_lv'], award=r['price'], target_id=r['target'])
                         for key, r in sorted(board.items()))
        elif lv == SELF_PUBLISH:
            found += [_item(key, 0, row['task_lv'], target_id=row.get('target', ''))
                      for key, row in sorted(state['published'].items()) if not row.get('end_ts') or now < row['end_ts']]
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
        # Legacy paid listings remain visible, but cannot start a dead-end hunt.
        return ERR_STATE, {}
    if token and _held(data, token) < count:
        return ERR_SHENGSI_LIMIT, {}
    state['current_task'] = {'task_lv': lv, 'task_id': task_id, 'ID': task_id}
    state['pool'] = {task_id: {'No': number, 'task_lv': lv, 'state': STATE_DURING, 'ts': int(now)}}
    if 'tasks_data' in data:
        tid = jobs.add_job(data, tw, number, int(now))
        state['pool'][task_id]['ID'] = tid
        state['current_task'].update(task_no=number, ID=tid)
    state['has_pick_num'] += 1
    state['has_pick_time'] = int(now)
    return OK, {'task_lv': lv, 'task_id': task_id}


def _current(state, task_lv, task_id):
    task = state['current_task']
    return bool(task) and task.get('task_id') == task_id and task.get('task_lv') == _level(task_lv)


def finish(data, tw, task_lv, task_id, now, *, bound):
    state = state_of(data, tw, now)
    if not _current(state, task_lv, task_id):
        return ERR_NO_TASK, {}
    lv = state['current_task']['task_lv']
    if lv > MAX_PVE_INDEX:
        return ERR_STATE, {}
    record = state['pool'].get(task_id)
    if record is None or record.get('state') != STATE_DURING:
        return ERR_STATE, {}
    number = record['No']
    row = next((r for r in _pve_rows(tw, lv) if r['task_id'] == number), None)
    if row is None:
        raise day_play.Unsupported('bounty_row_missing')
    if not record.get('secure') or now >= record['ts'] + tw.get('tasks', number)['invalid_time_period']:
        return ERR_STATE, {}
    _, token, count = _rules(tw, lv)
    if token and count and not _consume(data, token, count):
        return ERR_SHENGSI_LIMIT, {}
    stuffs, unpaid = growth.reward(data, tw, row['award_no'], bound=bound)
    jobs.remove_job(data, record.get('ID'))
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
    record = state['pool'].get(task_id, {})
    number = record.get('No', 0)
    jobs.remove_job(data, record.get('ID'))
    state['current_task'] = {}
    state['pool'] = {}
    return OK, _item(task_id, number, lv)['task']


def bounty_range(tw, task_lv, repeat):
    """Allowed bounty for a player order. `repeat` is this week's 天 count so far."""
    row = tw.rows['assassination_pvp'][task_lv - PVP_OFFSET]
    if task_lv == PVP_OFFSET + 1 and repeat >= 2:
        table = tw.rows['assassination_level_tian_price']
        price = table[min(repeat - 1, max(table))]
        return price['price_min'], price['price_max'], row
    return row['least_award'], row['most_award'], row


def publish(data, tw, order, now, task_id=None):
    """Only the live encounter coordinator can supply the server-generated id."""
    state = data.get(ROOT, {})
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
    repeat = state.get('publish_week_count') if state.get('publish_week') == week else 0
    if repeat is None:
        # Recover the repeat-price tier only from this week's durable
        # publication receipts, never from requests or the public page.
        orders = (row for row in state.get('published', {}).values() if row.get('task_lv') == PVP_OFFSET + 1)
        repeat = sum(
            day_play.week_of(day_play.game_day(tw, receipt['ts'])) == current_week
            for receipt in orders if receipt.get('ts'))
    low, high, row = bounty_range(tw, lv, repeat)
    if data['base']['level'] < row['level_req']:
        return ERR_LEVEL_LIMIT, {}
    if type(award) is not int or not low <= award <= high:
        return ERR_AWARD_LIMIT, {}
    if not task_id or row['money_type'] != trade.TYPE_SILVER:
        return ERR_STATE, {}
    state = state_of(data, tw, now)
    if any(o.get('target') == target for o in state['published'].values()):
        return ERR_HAS_TASK, {}
    trade.debit(data, row['money_type'], award, ERR_SILVER_LIMIT)
    state['published'][task_id] = dict(task_lv=lv, target=target, price=award, ts=now,
                                       money_type=row['money_type'], end_ts=now + _seconds(row['live_time']))
    state.update(publish_week=week, publish_week_count=repeat + int(lv == PVP_OFFSET + 1))
    return OK, dict(task_id=task_id, task_lv=lv, award=award)


def _seconds(hms):
    h, m, s = hms
    return int(h * 3600 + m * 60 + s)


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


def _root(player):
    return player.actor.properties.snapshot_root(ROOT, View.STORE)


def _clear(data):
    state = data[ROOT]
    state.update(current_task={}, pool={}, in_pvp_battle=0, target_data={})


def _refund(data, tid):
    record = data[ROOT]['published'].pop(tid)
    trade.credit(data, record['money_type'], record['price'])


def recover(data, tw, now):
    """Login after an interruption. Debit and refund each share the ledger revision."""
    state = data.get(ROOT)
    if not state:
        return
    state.update(in_pvp_battle=0, target_data={})
    for tid, record in list(state.get('published', {}).items()):
        config = tw.rows['assassination_pvp'].get(record.get('task_lv', 0) - PVP_OFFSET)
        # The pre-1B server also wrote these fields in the silver checkpoint.
        if (config and record.get('money_type') == config['money_type'] == trade.TYPE_SILVER
                and record.get('price', 0) > 0 and record.get('target') and record.get('ts')):
            _refund(data, tid)
    task = state.get('current_task', {})
    if task.get('task_lv', 0) > MAX_PVE_INDEX:
        _clear(data)
    elif task:
        record = state.get('pool', {}).get(task.get('task_id'), {})
        row = tw.rows['tasks'].get(record.get('No'), {})
        if not record.get('ID') or now >= record.get('ts', 0) + row.get('invalid_time_period', 0):
            jobs.remove_job(data, record.get('ID'))
            _clear(data)


def white_expired(state, tw, now):
    task = state.get('current_task', {})
    record = state.get('pool', {}).get(task.get('task_id'), {})
    no = record.get('No')
    return (no in tw.rows['assassination_baibang_base']
            and now >= record['ts'] + tw.get('tasks', no)['invalid_time_period'])


def _objective(data, tw, scene, now):
    task = data.get('current_task', {})
    record = data.get('pool', {}).get(task.get('task_id'))
    if not record or record.get('secure') or task.get('task_lv', 0) > MAX_PVE_INDEX:
        return
    row = tw.rows['tasks'].get(record.get('No'), {})
    if now >= record['ts'] + row.get('invalid_time_period', 0):
        return
    targets = row.get('kill_battle_npc_list', ())
    if len(targets) == 1 and targets[0][0] == scene and targets == row.get('kill_battle_npc_no_evil'):
        return record, targets[0][1]


def candidates(world, viewer, scene):
    """A private, stable incarnation for the current task, never the public NPC."""
    from dataclasses import replace
    from hjyy.sync.avatar import PUBLIC
    from hjyy.sync.engine import Properties
    from hjyy.sync.live import LIVE_VERSION, NPC
    from hjyy.sync.schema import Rule
    from .visibility import Actor, Stationary
    if not viewer or viewer.actor.body.spaceno != scene or not viewer.actor.properties.has_root(ROOT):
        return {}
    cache = getattr(world, '_white_targets', {})
    world._white_targets = cache
    guid = viewer.actor.guid
    target = _objective(_root(viewer), world.tw, scene, trade.clock())
    if not target:
        cache.pop(guid, None)
        return {}
    record, no = target
    key = (record.get('ID'), record['ts'], no, scene)
    if cache.get(guid, (None,))[0] != key:
        tw = world.tw
        spot = next((r for r in tw.rows.get(f'spaces.s{scene}.npc', {}).values()
                     if r.get('npc_no') == no and r.get('is_loaded')), None)
        if not spot or not tw.get('npcs', no).get('is_battle_type'):
            return {}
        entity = world.app.entity('BattleNpc', new_id())
        hp = tw.get('monster_attrs', 1)['HP_MAX']
        schema = replace(NPC, children={**NPC.children, 'attr': Rule(dict, PUBLIC, children={
            'HP': Rule(int, PUBLIC), 'HP_MAX': Rule(float, PUBLIC)})})
        fields = dict(No=no, serial_id=spot['serial_id'], attr=dict(HP=hp, HP_MAX=float(hp)))
        actor = Actor(entity, Properties(entity.guid, schema, LIVE_VERSION, fields),
                      Stationary(spot['position'], spot['orientation']), spot['serial_id'], no)
        cache[guid] = key, actor
    actor = cache[guid][1]
    return {actor.guid: actor}


def is_target(world, player, actor):
    if actor.entity.kind != 'BattleNpc':
        return False
    return candidates(world, player, player.actor.body.spaceno).get(actor.guid) is actor


def record_defeat(data, tw, scene, actor, stamp, now):
    """Called inside the authoritative lethal strike checkpoint."""
    objective = _objective(data[ROOT], tw, scene, now)
    if not objective:
        raise trade.Refused(ERR_STATE)
    row, no = objective
    if no != actor.template or row.get('ID') != stamp:
        raise trade.Refused(ERR_STATE)
    row.update(secure=True, end_ts=int(now))
    data['tasks_data'][stamp]['kill_battle_npc_list'] = {no: 1}




@dataclass
class Order:
    tid: str
    level: int
    issuer: object
    target: object
    price: int
    scene: int
    space: bytes
    deadline: int
    hunter: object = None
    fighting: bool = False
    center: tuple = ()

    def inside(self, player):
        # assassination_fight.check_is_out_airwall:289 compares the squared
        # horizontal displacement to 1250 (corners of the 50-wide wall).
        x, _, z = player.actor.body.position
        return (x-self.center[0])**2 + (z-self.center[2])**2 <= 1250

    def parties(self):
        return [self.issuer, self.target] + ([self.hunter] if self.hunter else [])

    def valid(self, world, now):
        return (world.bounties.get(self.tid) is self and now < self.deadline
                and (not self.fighting or all(self.inside(p) and not world.p11_team.spar.protected(p)
                                              for p in (self.target, self.hunter)))
                and all(_available(world, p) and p.actor.body.spaceno == self.scene
                        and p.space_id == self.space for p in self.parties()))


def _available(world, player):
    from .visits import occupied
    return (jobs.live(world, player) and not player.combat.dead and not occupied(world, player)
            and not player.actor.properties.snapshot_root('jail', View.STORE).get('is_in_jail')
            and world.tw.get('scene_info', player.actor.body.spaceno).get('space_type') == 0)


def board(world, now):
    return {tid: dict(task_lv=o.level, price=o.price, target=o.target.actor.entity.wire_id)
            for tid, o in world.bounties.items() if not o.hunter and o.valid(world, now)}


def active_order(world, player):
    return next((o for o in getattr(world, 'bounties', {}).values() if o.hunter is player), None)


def fighting(world, player):
    return any(o.fighting and (o.hunter is player or o.target is player) and o.valid(world, trade.clock())
               for o in getattr(world, 'bounties', {}).values())


def permitted(world, player, actor, row):
    if not world or 0 not in (row.get('target_party') or (0,)) or row.get('type') == 6:
        return False
    return (is_target(world, player, actor) or
            actor.entity.kind == 'Avatar' and can_damage(world, player, world.players.get(actor.guid)))


def can_damage(world, player, target):
    return any(o.fighting and ((o.hunter is player and o.target is target)
                               or (o.hunter is target and o.target is player))
               and o.valid(world, trade.clock()) for o in getattr(world, 'bounties', {}).values())


def _mark_battle(state, peer, now, duration, center):
    state[ROOT].update(in_pvp_battle=1, target_data=dict(
        pid=peer, kt=now, time_kill=duration, center_pos=list(map(float, center))))


def _leave_battle(state):
    state[ROOT].update(in_pvp_battle=0, target_data={})


async def _cancel_locked(world, order):
    if world.bounties.get(order.tid) is not order:
        return
    changes = []
    if jobs.connected(world, order.issuer) and order.tid in _root(order.issuer).get('published', {}):
        changes.append((order.issuer, lambda data: _refund(data, order.tid)))
    if jobs.connected(world, order.hunter):
        changes.append((order.hunter, _clear))
    if order.fighting and jobs.connected(world, order.target):
        changes.append((order.target, _leave_battle))
    if changes:
        await jobs.group_change(world, changes)
    del world.bounties[order.tid]
    if order.fighting:
        for p in (order.hunter, order.target):
            if jobs.live(world, p):
                await trade.deliver(p.session, p, [], [('assassination_do_event', dict(
                    event=E_LEAVE_PVP, errcode=OK, data=dict(reason=1 if trade.clock() >= order.deadline else 2)))])


async def expire(world, now):
    """Run outside player locks. An absent publisher recovers the escrow at login."""
    from .p10_scene import finish_locked
    for guid in tuple(getattr(world, '_white_targets', {})):
        if guid not in world.players:
            world._white_targets.pop(guid, None)
    for order in tuple(getattr(world, 'bounties', {}).values()):
        if not order.valid(world, now):
            async with jobs.locked(order.parties()):
                if not order.valid(world, now):
                    await finish_locked(_cancel_locked(world, order), 'assassination-refund')


async def submit(world, issuer, request, target_wire):
    target = next((p for p in world.players.values() if p.actor.entity.wire_id == target_wire), None)
    if target is None or target is issuer:
        return ERR_TARGET_WRONG, {}
    async with jobs.locked([issuer, target]):
        if (not _available(world, issuer) or not _available(world, target)
                or issuer.actor.body.spaceno != target.actor.body.spaceno or issuer.space_id != target.space_id
                or not world.app.config.share_avatars):
            return ERR_STATE, {}
        if any(o.target is target for o in world.bounties.values()):
            return ERR_HAS_TASK, {}
        def enemy(db):
            return db.execute('SELECT 1 FROM p12_friend_enemies WHERE pid=? AND peer=? AND hostnum=?',
                              (trade.owner_of(issuer), trade.owner_of(target), world.app.config.server_id)).fetchone()

        if not await world.app.db.chat(enemy):
            return ERR_NOT_ENEMY, {}
        tid, now = new_id().hex(), trade.clock()
        values = {}

        def debit(data):
            code, result = publish(data, world.tw, dict(request, target_id=trade.owner_of(target).hex()),
                                   now, task_id=tid)
            if code != OK:
                raise trade.Refused(code)
            values.update(result)
            values['deadline'] = data[ROOT]['published'][tid]['end_ts']

        await jobs.group_change(world, [(issuer, debit)])
        world.bounties[tid] = Order(tid, values['task_lv'], issuer, target, values['award'],
                                     target.actor.body.spaceno, target.space_id, values.pop('deadline'))
        return OK, dict(values, target_id=target_wire)


async def request(world, player, event, *, tid=None, level=None, target=None):
    order = world.bounties.get(tid) if tid else active_order(world, player)
    if not order:
        return ERR_NO_TASK, {}
    hunter = order.hunter
    async with jobs.locked([player, *order.parties()]):
        if order.hunter is not hunter:
            return ERR_HAS_TASK, {}
        now = trade.clock()
        if not order.valid(world, now):
            await _cancel_locked(world, order)
            return ERR_STATE, {}
        wire = order.target.actor.entity.wire_id
        reply = dict(task_id=order.tid, task_lv=order.level, target_id=wire)
        if tid and _level(level) != order.level:
            return ERR_TASK_LEVEL, {}
        if event == E_RETURN_TASK:
            if player is not order.issuer and player is not order.hunter:
                return ERR_NO_TASK, {}
            await _cancel_locked(world, order)
            return OK, reply
        cfg = world.tw.get('assassination_pvp', order.level - PVP_OFFSET)
        if event == E_PICKUP_TASK:
            if (order.hunter or player is order.target or player is order.issuer or not _available(world, player)
                    or player.actor.body.spaceno != order.scene or player.space_id != order.space
                    or any(o.fighting and player is o.target for o in world.bounties.values())):
                return ERR_STATE, {}
            deadline = min(order.deadline, now + _seconds(cfg['time_search']))

            def accept(data):
                state = state_of(data, world.tw, now)
                if state['current_task']:
                    raise trade.Refused(ERR_HAS_TASK)
                if state['has_pick_num'] >= world.tw.get('assassination_init', 1)['all_number']:
                    raise trade.Refused(ERR_TASK_NUM_LIMIT)
                if data['base']['level'] < cfg['level_req']:
                    raise trade.Refused(ERR_LEVEL_LIMIT)
                if _held(data, cfg['shengsi_type']) < cfg['shengsi_req']:
                    raise trade.Refused(ERR_SHENGSI_LIMIT)
                state.update(has_pick_num=state['has_pick_num'] + 1, has_pick_time=now,
                             current_task=dict(reply, ID=tid),
                             pool={tid: dict(task_lv=order.level, ts=now, state=STATE_DURING,
                                             target=trade.owner_of(order.target).hex(), end_ts=deadline)})

            def reserve(data):
                data[ROOT]['published'][tid].update(pid=trade.owner_of(player).hex(), end_ts=deadline)

            await jobs.group_change(world, [(player, accept), (order.issuer, reserve)])
            order.hunter, order.deadline = player, deadline
            return OK, reply
        if order.hunter is not player:
            return ERR_NO_TASK, {}
        if event == E_GET_TARGET_STATE:
            return OK, dict(reply, space_no=order.scene, space_id=world.app.codec.wire(order.space),
                            pos=list(order.target.actor.body.position))
        if event != E_ENTER_PVP or target != wire:
            return ERR_TARGET_WRONG, {}
        member = player.view.members.get(order.target.actor.guid)
        if (order.fighting or not member or member.actor is not order.target.actor
                or any(p.combat.in_battle or _root(p).get('in_pvp_battle')
                       for p in (player, order.target))
                or any(world.p11_team.spar.protected(p) for p in (player, order.target))
                or active_order(world, order.target)):
            return ERR_STATE, {}
        deadline = min(order.deadline, now + _seconds(cfg['time_kill']))

        order.center = tuple(order.target.actor.body.position)
        if not order.inside(player) or _root(order.target).get('current_task'):
            return ERR_STATE, {}
        hunter = player.actor.entity.wire_id

        def enter(data):
            _mark_battle(data, wire, now, deadline - now, order.center)
            data[ROOT]['current_task'].update(kt=now, time_kill=deadline-now)
            data[ROOT]['pool'][order.tid]['end_ts'] = deadline

        def defend(data):
            _mark_battle(data, hunter, now, deadline - now, order.center)

        await jobs.group_change(world, [(player, enter), (order.target, defend)])
        order.fighting, order.deadline = True, deadline
        # imp_assassination:19 and chaqi_service:384 use pid/pvp_state.
        await trade.deliver(order.target.session, order.target, [], [
            ('rpc_assassination_pvp_state_change', dict(pid=hunter, pvp_state=1)),
            ('assassination_do_event', dict(event=E_ENTER_PVP, errcode=OK, data=reply))])
        return OK, reply


async def resolve_hit(world, player, targets, cast, point, now):
    from .p10_scene import finish_locked
    return await finish_locked(_resolve_hit(world, player, targets, cast, point, now), 'assassination-hit')


async def _resolve_hit(world, player, targets, cast, point, now):
    """After battle_hits.report validated cue, party, AOI, shape and reach."""
    from . import battle_hits as hits
    if len(targets) != 1 or not cast.growth or not point.get('damage_pct'):
        return 'invalid_hunt_target'
    actor = targets[0]
    source = player.actor
    config = hits.battle_config(world)
    white = is_target(world, player, actor)
    attack_effects = hits.buffs.active(player.combat.effects, now, source.body.spaceno, battle=True)
    attacker = hits.buffs.adjust(hits._combat_attrs(source, world.tw, pvp=not white, config=config),
                                 attack_effects, player_tw=world.tw)
    if white:
        stamp = world._white_targets[source.guid][0][0]
        hp = actor.properties.snapshot_root('attr', View.OBSERVER)['HP']
        victim = dict(world.tw.get('monster_attrs', 1), level=1, HP=hp)
        hit = hits.calculate(world.tw, 'player', attacker, victim, cast.row, cast.growth, point,
                             config=config)
        hp = max(0, hp - hit.amount)
        receipt = None
        if not hp:
            def defeat(data):
                record_defeat(data, world.tw, source.body.spaceno, actor, stamp, trade.clock())
            receipt = await player.combat.commit(world, player, target=b'', edit=defeat,
                                                  operation='white:' + actor.entity.wire_id.hex())
        with actor.properties.edit() as fields:
            fields['attr']['HP'] = hp
        hits._packed(source, hits._attack(source, point, cast.yaw), [hits._behit(actor, hit, cast.row)],
                     observers=False)
        await hits.finish(world, player, receipt)
        return
    peer = world.players.get(actor.guid)
    if not peer or not peer.lock.locked() or not can_damage(world, player, peer):
        return 'invalid_hunt_target'
    state = peer.combat
    effects = hits.buffs.active(state.effects, now, actor.body.spaceno, battle=True)
    if hits._invincible(effects):
        return
    order = active_order(world, player) or active_order(world, peer)
    defender = hits._combat_attrs(actor, world.tw, pvp=True, config=config)
    hit = hits.calculate(world.tw, 'player', attacker,
                         hits.buffs.adjust(defender, effects, player_tw=world.tw),
                         cast.row, cast.growth, point, pvp=True, config=config)
    damage = min(hit.amount, defender['HP'])
    if damage <= 0:
        return
    fatal = damage == defender['HP']
    issuer = order.issuer
    if fatal and issuer.lock.locked():
        return 'hunt_settlement_busy'
    # Both combatants are locked by imp_combat. Never block on a third lock.
    if fatal:
        await issuer.lock.acquire()
    try:
        operation = 'bounty:' + order.tid if fatal else uuid4().hex
        base = source.properties.snapshot_root('base', View.OWNER)
        won = order.hunter is player

        def hurt(data):
            data['attr']['HP'] -= damage
            if fatal:
                data['base']['dead_client_info'] = dict(is_monster=0, killer_id=source.entity.wire_id,
                    player_name=base['nickname'], killer_name=base['nickname'], hostnum=base['server_hostnum'])
                (_leave_battle if won else _clear)(data)

        def pay(data):
            if won:
                cfg = world.tw.get('assassination_pvp', order.level - PVP_OFFSET)
                if not _consume(data, cfg['shengsi_type'], cfg['shengsi_req']):
                    raise trade.Refused(ERR_SHENGSI_LIMIT)
                trade.credit(data, cfg['money_type'], order.price)
                _clear(data)
            else:
                _leave_battle(data)

        def settle(data):
            record = data[ROOT]['published'].get(order.tid, {})
            if (record.get('price') != order.price or record.get('pid') != trade.owner_of(order.hunter).hex()
                    or record.get('target') != trade.owner_of(order.target).hex()):
                raise trade.Refused(ERR_STATE)
            if won:
                del data[ROOT]['published'][order.tid]
            else:
                _refund(data, order.tid)

        if fatal:
            others = jobs.Companions(world, operation, [(player, pay), (issuer, settle)])
        if fatal:
            effects = hits.buffs.active(effects, now, actor.body.spaceno, battle=False, death=True)
        suit = hits.hurt_suits(world.tw, peer, effects, defender, defender['HP'] - damage, hit, now)
        if fatal:
            from . import combat, qinggong
            await qinggong.cancel_flight_locked(world, peer)
            await combat.dismount(world, peer)
        if not order.valid(world, trade.clock()):
            return 'hunt_expired'
        receipt = await state.commit(world, peer, effects=effects, battle=not fatal, target=b'' if fatal else None,
                                     manual=False if fatal else None, edit=hurt, operation=operation,
                                     extra_commit=others.save if fatal else None)
        hits.publish_suits(world, peer, suit, now)
        if fatal:
            others.publish()
            del world.bounties[order.tid]
            state.dead = True
            state.fields.clear()
            state.stop(peer, now)
            actor.activity.finish(cancelled=True)
            actor.stop_run(time.monotonic(), landing=True)
    except trade.Refused:
        return 'hunt_settlement_refused'
    finally:
        if fatal:
            issuer.lock.release()
    attack, packet = hits._attack(source, point, cast.yaw), hits._behit(actor, hit, cast.row)
    hits._packed(source, attack, [packet])
    if fatal:
        actor.sync(hits.sync_event('Die'), hits.avatar_death([attack, packet]))
        for other in others.receipts:
            await world.app.db.delivered(other)
    await hits.finish(world, peer, receipt)
    await hits.finish(world, player)
    if fatal and won:
        await player.session.reply('assassination_do_event', dict(
            event=E_FINISH_TASK, errcode=OK, data=dict(task_id=order.tid, task_lv=order.level,
                                           target_id=actor.entity.wire_id, award=order.price)))
