"""TW 63.1.1.79 江湖行商与押镖 (play_index 33). server-only draft.

Client evidence
- common/consts/xingshang_consts.py: ERR_* (ERR_OK=1), E_* events,
  SPECIAL_TOKEN_TYPE=12 (base.yinbing), NORMAL_TOKEN_TYPE=13 (base.baochao).
- xingshang_service: call arities; get_money(is_special) picks the token;
  xingshang_do_event reads d['event'/'errcode'/'data'].
- gui business_buy: inventory data is goods_count, buy_price, sell_price keyed
  by goods number. The special (行商) panel prices from xingshang_price_base
  ('{npc_id}_{goods}': buy_exp / sale_exp), the normal (跑商) one from
  paoshang_price_base. The buy reply reads goods_id, remain_count, get_count.
  The price sent is the one before 威逼.
- xingshang_service.get_bag_info: one slot holds task_stuffs[goods].wraplimit;
  slots are xingshang_advance_config.package_amount plus
  identity_craft_skill_data SKILL_DABAOFU(304).add_bag_max.
- yabiao_consts: ERR_* (ERR_OK=1), E_JIEBIAO=1 answers the escort request,
  E_ARRIVE_MILESTONE=2, E_XINGSHANG_FINISH=12, E_CHANGE_DEST=13.
- gui business_join_special: the panel shows guild_money_exchange_quota as the
  capital, asks for yabiao_mache_normal.need_goods, refuses a second escort.
- yabiao_service.get_next_xingshang_candidates: destinations are
  xingshang_npc_space keys, linked by reach_man_id; npc_id uses the same keys.
- play_index[33].open_level; xingshang_config.daily_max, money_most,
  special_paoshang_reward (all five tiers name the same row).

- yabiao_service.py:89–97,125–172 requires team + task 12011. Empty bags
  and money_most unlock only man 0, the commit NPC. biaoche_helper.py:14,88
  checks the cart within 6 of the destination. The overmap requests at
  :122–145 alone never prove that it got to the merchant.
- yabiao_manager:53–62 uses team.task_data.yabiao_team_data_key.mache_id,
  mache_space_no and mache_position. :272 and biaoche_helper:142 open the
  destination merchant directly. npcs.button_1_function is 29 on 9043 and
  27 on the numbered merchants. Only is_loaded placements are eligible.
- play_index[33].require_players, tasks[12011].creat_special_npc_no,
  yabiao_config.move_distance and xingshang_npc_space -> spaces.s*.npc.

SERVER_DRAFT_POLICY
- One leader owns the inventory and receipts. The cart follows accepted
  leader coordinates, with the original team in escort range. A re-formed
  team of the same characters can resume. No inter-map travel simulation,
  hijack combat, manual route interpolation or team reward split.
- Stock is one wraplimit per merchant/good/game day at base prices.
  The local cancel operation destroys trip goods/money and returns the
  reserved ticket. There is no verified dedicated cancel RPC.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import math

from hjyy.protocol.entity_id import IdCodec, new_id

from hjyy.sync.schema import View
from hjyy.protocol.prop_codec import decimal_int
from hjyy.services import day_play, item_routing, xingdang_growth as growth
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.cycled_tasks import _consume

ROOT = 'xingshang'
YABIAO = 'yabiao'

# xingshang_consts
OK = 1
ERR_NOT_ENOUGH_MONEY = 2
ERR_NOT_ENOUGH_BAG = 3
ERR_NOT_ENOUGH_COUNT = 4
ERR_PRICE_CHANGED = 5
ERR_INVALID_NPC = 8
ERR_INVALID_ARGS = 10
ERR_NOT_ENOUGH_COUNT_IN_BAG = 11
ERR_NOT_IN_YABIAO = 30
ERR_YINBING_MAXINUM = 31
E_NPC_INVENTORY, E_BUY_GOODS, E_SELL_GOODS = 1, 2, 3

# yabiao_consts
YABIAO_OK = 1
ERR_NOT_IN_TEAM, ERR_NOT_LEADER, ERR_NOT_ENOUGH_SIZE, ERR_MEMBER_NOT_FOLLOW = 2, 3, 4, 5
ERR_LEVEL_LOW = 6
ERR_MACHE_FAR, ERR_FINISH = 7, 8
ERR_CONSUME_FAIL = 9
ERR_QUOTA_EXCEED = 10
ERR_IS_DURING = 11
ERR_INVENTORY_NOT_EMPTY = 13
ERR_NOT_DURING = 14
E_TASK, E_ARRIVE_MILESTONE, E_XINGSHANG_FINISH, E_CHANGE_DEST = 1, 2, 12, 13

PLAY_INDEX = 33
DABAOFU = 304
RUNNING = 1
START_STOP = 0


def _next_boundary(tw, day):
    hours, minutes, seconds = tw.get('refresh_config', 1)['default_refresh_time']
    start = datetime.combine(day + timedelta(days=1), time(hours, minutes, seconds), day_play.TZ)
    return int(start.timestamp())


# The shared P7-B runner supplies server context only for this synchronous
# mutation. No session, actor, position or team is decoded from the request.
_PARTY = ContextVar('escort_party', default=None)
NPC_RADIUS = 6


@dataclass(frozen=True, slots=True)
class Party:
    code: int
    members: tuple = ()
    scene: int = 0
    position: tuple = ()
    codec: IdCodec = IdCodec()


@contextmanager
def party(snapshot):
    token = _PARTY.set(snapshot)
    try:
        yield
    finally:
        _PARTY.reset(token)


def stop(tw, man_id):
    row = tw.get('xingshang_npc_space', man_id)
    npc = tw.get(f"spaces.s{row['space_no']}.npc", row['npc_sid'])
    if not npc.get('is_loaded') or npc.get('npc_no') != row['npc_no']:
        raise day_play.Unsupported('merchant_placement_unverified')
    return row['space_no'], npc['position']


def party_snapshot(world, player):
    """Read live roster and accepted poses on the world loop before SQLite."""
    teams = getattr(world, 'teams', None)
    if not teams:
        return Party(ERR_NOT_IN_TEAM)
    pid = player.actor.entity.wire_id
    team = teams.by_member.get(pid)
    if not team:
        return Party(ERR_NOT_IN_TEAM)
    if team.leader != pid:
        return Party(ERR_NOT_LEADER)
    members = tuple(sorted(p for p in team.slots if p))
    play = world.tw.get('play_index', PLAY_INDEX)
    if len(set(members)) < play['require_players']:
        return Party(ERR_NOT_ENOUGH_SIZE)
    radius = world.tw.get('yabiao_config', 1)['move_distance']
    body = player.actor.body
    for key in members:
        peer = teams.active(key)
        if (peer is None or peer.actor.body.spaceno != body.spaceno or peer.space_id != player.space_id
                or not math.dist(peer.actor.body.position, body.position) <= radius):
            return Party(ERR_MEMBER_NOT_FOLLOW)
        if peer.actor.properties.snapshot_root('base', View.OWNER)['level'] < play['open_level']:
            return Party(ERR_LEVEL_LOW)
    return Party(YABIAO_OK, members, body.spaceno, tuple(body.position), world.app.codec)


def _at_npc(tw, dest):
    snapshot = _PARTY.get()
    if not snapshot or snapshot.code != YABIAO_OK:
        return False
    scene, position = stop(tw, dest)
    return snapshot.scene == scene and math.dist(snapshot.position, position) <= NPC_RADIUS


def _verify_receipt(data, tw):
    run = data[YABIAO]['run']
    cfg = tw.get('xingshang_advance_config', 1)
    trade = data.get(ROOT, {})
    goods = trade.get('goods', {})
    if (run.get('task_no') != cfg['link_paoshang_task'] or not run.get('task_id')
            or not {'origins', 'roster', 'balance', 'ticket_bind', 'milestone', 'arrived', 'dest'} <= run.keys()
            or run.get('ticket_bind') not in (0, 1) or not run.get('roster')
            or len(run.get('mache_id', b'')) not in (12, 16)
            or not {'goods', 'bought'} <= trade.keys()
            or run.get('cart_no') != tw.get('yabiao_mache_normal', 1)['huoche_npc_no']
            or run.get('dest_space') != stop(tw, run['dest'])[0]
            or run.get('balance') != data['base'].get('yinbing')
            or not 0 <= run['balance'] <= cfg['money_most']
            or run.get('delivered', -1) < 0 or run['milestone'] < 0
            or goods.keys() != run.get('origins', {}).keys()
            or goods.keys() != trade.get('last_price', {}).keys()
            or any(q <= 0 or trade['last_price'][no] != price_rows(
                tw, run['origins'][no]).get(no, {}).get('buy_exp') for no, q in goods.items())):
        raise day_play.Unsupported('incomplete_escort_receipt')
    return run


def _valid(data, tw):
    run = _verify_receipt(data, tw)
    snapshot = _PARTY.get()
    if not snapshot or snapshot.code != YABIAO_OK:
        return snapshot.code if snapshot else ERR_NOT_IN_TEAM
    return YABIAO_OK if tuple(run['roster']) == snapshot.members else ERR_MEMBER_NOT_FOLLOW


def project_task(data, owner):
    """Keep the independent task out of chapter history and STORE validation."""
    run = data[YABIAO]['run']
    if (run.get('state') == RUNNING and run.get('task_id')
            and run.get('cart_no') == 9012 and run.get('task_no') == 12011):
        key = run['task_id']
        owner.setdefault('tasks_data', {}).setdefault(key, dict(ID=key, No=run['task_no'], state=3))


def scene_candidates(world, viewer, scene):
    """Ordinary World.candidates branch. Merchants are public, carts team-only."""
    from .p10_scene_seats import _spawn
    from hjyy.sync.live import NPC

    if getattr(world, '_escort_generation', None) is not world.tw:
        world._escort_generation = world.tw
        world._escort_npcs = {}
    if scene not in world._escort_npcs:
        vendors = {}
        for dest, row in world.tw.rows['xingshang_npc_space'].items():
            if row['space_no'] != scene:
                continue
            sid, no = row['npc_sid'], row['npc_no']
            npc = world.tw.get('npcs', no)
            point = world.tw.get(f'spaces.s{scene}.npc', sid)
            if (not point.get('is_loaded') or point.get('npc_no') != no or not npc.get('is_battle_type')
                    or npc.get('button_1_function') != (29 if dest == START_STOP else 27)):
                continue
            actor = _spawn(world, 'BattleNpc', no, sid, point['position'], point['orientation'], NPC,
                           dict(No=no, serial_id=sid, chat={'avail_chat_options': {1: 1}}))
            vendors[actor.guid] = actor
        world._escort_npcs[scene] = vendors
    return world._escort_npcs[scene] | candidates(world, viewer, scene)


def candidates(world, viewer, scene):
    """Same cart incarnation for the team, rebuilt from the receipt after restart."""
    from .visibility import Actor, Stationary
    from hjyy.sync.engine import Properties
    from hjyy.sync.live import LIVE_VERSION, NPC
    entity = getattr(viewer.actor, 'entity', None)
    teams = getattr(world, 'teams', None)
    if entity is None or teams is None:
        return {}
    team = teams.by_member.get(entity.wire_id)
    if not team:
        return {}
    leader = world.teams.active(team.leader)
    if not leader or leader.space_id != viewer.space_id or leader.actor.body.spaceno != scene:
        return {}
    run = leader.actor.properties.snapshot_root(YABIAO, View.STORE).get('run', {})
    if (run.get('state') != RUNNING or not run.get('task_id') or not run.get('mache_id')
            or run.get('task_no') != world.tw.get('xingshang_advance_config', 1)['link_paoshang_task']
            or run.get('roster') != sorted(p for p in team.slots if p)):
        return {}
    task = world.tw.get('tasks', run['task_no'])
    no = task['creat_special_npc_no']
    if no != run.get('cart_no'):
        return {}
    carts = vars(world).setdefault('_escort_carts', {})
    key = leader.actor.guid
    if key not in carts or carts[key].entity.wire_id != run['mache_id']:
        entity = world.app.entity('BattleNpc', world.app.codec.parse(run['mache_id']))
        props = dict(No=no, serial_id=0, base={'GraphParameters': {}})
        body = Stationary(task['special_npc_location'], task['special_npc_yaw'])
        carts[key] = Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, props),
                           body, placement=0, template=no)
    actor = carts[key]
    if run.get('milestone') or run['dest'] != START_STOP:
        body = leader.actor.body
        actor.body = Stationary(tuple(body.position), body.yaw)
    return {actor.guid: actor}


def project_goods(data, snapshot=None):
    """xingshang_service:170,180. Team broadcasts cannot transfer goods."""
    if 'team' not in data:
        return
    state = data.get(ROOT, {})
    fields = data['team'].setdefault('task_data', {})
    run = data.get(YABIAO, {}).get('run', {})
    if (run.get('state') == RUNNING and run.get('dest_space') and run.get('mache_id')
            and 'dest' in run and 'mache_space_no' in run and 'mache_position' in run):
        if snapshot and snapshot.code == YABIAO_OK and (run.get('milestone') or run['dest'] != START_STOP):
            run.update(mache_space_no=snapshot.scene, mache_position=list(map(float, snapshot.position)))
        fields['yabiao_team_data_key'] = dict(dest_man_id=run['dest'], dest_space=run['dest_space'],
            mache_id=run['mache_id'], mache_space_no=run['mache_space_no'],
            mache_position=run['mache_position'].copy())
    else:
        fields.pop('yabiao_team_data_key', None)
    for source, key in (('goods', 'xingshang_count_data'), ('last_price', 'xingshang_price_data')):
        if state.get(source):
            fields[key] = dict(state[source])
        else:
            fields.pop(key, None)


def state_of(data, tw, now):
    state = data.setdefault(ROOT, {})
    state.setdefault('bought', {})
    state.setdefault('goods', {})
    day = day_play.game_day(tw, now)
    if day.toordinal() > state.get('period', 0):
        state['period'] = day.toordinal()
        state['bought'] = {}
    state['next_price_refresh_time'] = _next_boundary(tw, date.fromordinal(state['period']))
    return state


def escort_of(data, tw, now):
    state = data.setdefault(YABIAO, {})
    for name, value in (('task_count', 0), ('reward_count', 0), ('run', {})):
        state.setdefault(name, value)
    # A partial local escort receipt is not evidence of arrival or a
    # completed milestone. Do not overwrite it with an unearned new trip.
    if running(data) and not {'dest', 'arrived', 'milestone'} <= state['run'].keys():
        raise day_play.Unsupported('incomplete_escort_receipt')
    today = day_play.game_day(tw, now).toordinal()
    if today > state.get('day', 0):
        state['day'] = today
        state['task_count'] = 0
        state['reward_count'] = 0
    return state


def running(data):
    return data.get(YABIAO, {}).get('run', {}).get('state') == RUNNING


def price_rows(tw, npc_id):
    prefix = f'{npc_id}_'
    return {int(key[len(prefix):]): row for key, row in tw.rows['xingshang_price_base'].items()
            if key.startswith(prefix)}


def stack_limit(tw, goods_id):
    return tw.get('task_stuffs', goods_id).get('wraplimit', 999)


def slot_count(data, tw):
    level = data.get('identity', {}).get('craft_skill_level', {}).get(DABAOFU, 0)
    bonus = tw.get('identity_craft_skill_data', DABAOFU * 100 + level).get('add_bag_max', 0) if level else 0
    return tw.rows['xingshang_advance_config'][1]['package_amount'] + bonus


def used_slots(tw, goods):
    return sum(-(-count // stack_limit(tw, number)) for number, count in goods.items())


def _at_stop(data, tw, npc_id):
    run = data.get(YABIAO, {}).get('run', {})
    return (_valid(data, tw) == YABIAO_OK and run.get('dest') == npc_id
            and run.get('arrived') and _at_npc(tw, npc_id))


def inventory(data, tw, now, npc_id):
    rows = price_rows(tw, npc_id)
    if not rows:
        return ERR_INVALID_NPC, {}
    # The client can open a nearby merchant directly without crossing an
    # overmap_point. Confirm arrival from the same authoritative party pose.
    if running(data):
        run = data[YABIAO]['run']
        if not run.get('arrived') and run.get('dest') == npc_id and _at_npc(tw, npc_id):
            arrive(data, tw, now)
    state = state_of(data, tw, now)
    buy = {number: row['buy_exp'] for number, row in sorted(rows.items()) if 'buy_exp' in row}
    count = {number: max(0, stack_limit(tw, number) - state['bought'].get(f'{npc_id}_{number}', 0))
             for number in buy}
    sell = {number: row['sale_exp'] for number, row in sorted(rows.items())}
    return OK, {'goods_count': count, 'buy_price': buy, 'sell_price': sell}


def buy(data, tw, now, npc_id, goods_id, count, price, weibi):
    if weibi:
        raise day_play.Unsupported('weibi_rules_unknown')
    state = state_of(data, tw, now)
    if not running(data):
        return ERR_NOT_IN_YABIAO, {}
    if not _at_stop(data, tw, npc_id):
        return ERR_INVALID_NPC, {}
    if data['base']['yinbing'] >= tw.get('xingshang_advance_config', 1)['money_most']:
        return ERR_YINBING_MAXINUM, {}
    row = price_rows(tw, npc_id).get(goods_id)
    if row is None or 'buy_exp' not in row or count < 1:
        return ERR_INVALID_ARGS, {}
    if price != row['buy_exp']:
        return ERR_PRICE_CHANGED, {}
    key = f'{npc_id}_{goods_id}'
    left = stack_limit(tw, goods_id) - state['bought'].get(key, 0)
    if count > left:
        return ERR_NOT_ENOUGH_COUNT, {}
    goods = {**state['goods'], goods_id: state['goods'].get(goods_id, 0) + count}
    if used_slots(tw, goods) > slot_count(data, tw):
        return ERR_NOT_ENOUGH_BAG, {}
    cost = price * count
    if data['base'].get('yinbing', 0) < cost:
        return ERR_NOT_ENOUGH_MONEY, {}
    run = data[YABIAO]['run']
    if run['origins'].get(goods_id, npc_id) != npc_id:
        return ERR_INVALID_ARGS, {}
    run['origins'][goods_id] = npc_id
    data['base']['yinbing'] -= cost
    run['balance'] -= cost
    state['goods'] = goods
    state.setdefault('last_price', {})[goods_id] = price
    state['bought'] = {**state['bought'], key: state['bought'].get(key, 0) + count}
    return OK, {'goods_id': goods_id, 'remain_count': left - count, 'get_count': count}


def sell(data, tw, now, npc_id, sale, price, weibi):
    """`sale` is the client's {goods number: count}; it sends one at a time."""
    if weibi:
        raise day_play.Unsupported('weibi_rules_unknown')
    if len(sale) != 1:
        return ERR_INVALID_ARGS, {}
    goods_id, count = next(iter(sale.items()))
    # xingshang_service.py:403 sends goods_dict on both market paths.
    if type(goods_id) is str:
        goods_id = decimal_int(goods_id)
    if type(goods_id) is not int or type(count) is not int or count < 1:
        return ERR_INVALID_ARGS, {}
    state = state_of(data, tw, now)
    if not running(data):
        return ERR_NOT_IN_YABIAO, {}
    if not _at_stop(data, tw, npc_id):
        return ERR_INVALID_NPC, {}
    row = price_rows(tw, npc_id).get(goods_id)
    if row is None:
        return ERR_INVALID_ARGS, {}
    if price != row['sale_exp']:
        return ERR_PRICE_CHANGED, {}
    held = state['goods'].get(goods_id, 0)
    if held < count:
        return ERR_NOT_ENOUGH_COUNT_IN_BAG, {}
    run = data[YABIAO]['run']
    if run['origins'].get(goods_id) == npc_id:
        return ERR_INVALID_NPC, {}
    money = data['base'].get('yinbing', 0)
    cap = tw.rows['xingshang_advance_config'][1]['money_most']
    data['base']['yinbing'] = min(cap, money + price * count)
    run.update(balance=data['base']['yinbing'], delivered=run['delivered'] + count)
    goods = {**state['goods'], goods_id: held - count}
    if not goods[goods_id]:
        del goods[goods_id]
        del run['origins'][goods_id]
        state.get('last_price', {}).pop(goods_id, None)
    state['goods'] = goods
    return OK, {'goods_id': goods_id, 'get_count': count}


def request(data, tw, now, is_new):
    state = escort_of(data, tw, now)
    if data['base']['level'] < tw.get('play_index', PLAY_INDEX)['open_level']:
        return ERR_LEVEL_LOW, {}
    if running(data):
        return ERR_IS_DURING, {}
    if state['task_count'] >= tw.rows['xingshang_config'][1]['daily_max']:
        return ERR_QUOTA_EXCEED, {}
    trade = state_of(data, tw, now)
    if trade['goods']:
        return ERR_INVENTORY_NOT_EMPTY, {}
    snapshot = _PARTY.get()
    if not snapshot or snapshot.code != YABIAO_OK:
        return (snapshot.code if snapshot else ERR_NOT_IN_TEAM), {}
    if not _at_npc(tw, START_STOP):
        return ERR_MACHE_FAR, {}
    cfg = tw.get('xingshang_advance_config', 1)
    cart = tw.get('yabiao_mache_normal', 1)
    task = tw.get('tasks', cfg['link_paoshang_task'])
    if (task['creat_special_npc_no'] != cart['huoche_npc_no'] or task['gameplay_ask_finish'] != PLAY_INDEX
            or task['task_npc_world'] != stop(tw, START_STOP)[0] or data['base'].get('yinbing')):
        return ERR_FINISH, {}
    ticket_bind = max((item.get('bind', 0) for _, item in item_entries(data.get(NORMAL_BAG, {}))
                       if item['No'] == cart['need_goods']), default=0)
    if not _consume(data, cart['need_goods'], 1):
        return ERR_CONSUME_FAIL, {}
    data['base']['yinbing'] = cfg['guild_money_exchange_quota']
    state['task_count'] += 1
    state['run'] = dict(state=RUNNING, dest=START_STOP, arrived=True, milestone=0, roster=list(snapshot.members),
                        buying=False, start_ts=int(now), is_new=bool(is_new), task_id=new_id().hex(),
                        task_no=task['no'], cart_no=cart['huoche_npc_no'], dest_space=task['task_npc_world'],
                        mache_id=snapshot.codec.wire(new_id()), mache_space_no=task['task_npc_world'],
                        mache_position=list(map(float, task['special_npc_location'])),
                        balance=data['base']['yinbing'], delivered=0, origins={}, ticket_bind=ticket_bind)
    return YABIAO_OK, {}


def _complete(data, tw):
    run = data[YABIAO]['run']
    return (run['delivered'] > 0 and not data[ROOT]['goods']
            and run['balance'] == tw.get('xingshang_advance_config', 1)['money_most'])


def change_dest(data, tw, now, man_id):
    state = escort_of(data, tw, now)
    if not running(data):
        return ERR_NOT_DURING, {}
    code = _valid(data, tw)
    if code != YABIAO_OK:
        return code, {}
    run = state['run']
    if not run['arrived'] or not _at_npc(tw, run['dest']):
        return ERR_MACHE_FAR, {}
    reach = tw.get('xingshang_npc_space', run['dest']).get('reach_man_id', ())
    if man_id not in ((START_STOP,) if _complete(data, tw) else reach):
        return ERR_FINISH, {}
    run.update(dest=man_id, dest_space=stop(tw, man_id)[0], arrived=False)
    return YABIAO_OK, {'man_id': man_id}


def arrive(data, tw, now):
    state = escort_of(data, tw, now)
    if not running(data):
        return ERR_NOT_DURING, {}
    code = _valid(data, tw)
    if code != YABIAO_OK:
        return code, {}
    run = state['run']
    if run['arrived'] or not _at_npc(tw, run['dest']):
        return ERR_MACHE_FAR, {}
    run.update(arrived=True, milestone=run['milestone'] + 1)
    return YABIAO_OK, {'man_id': run['dest']}


def buying_state(data, tw, now, is_buying):
    state = escort_of(data, tw, now)
    if not running(data):
        return ERR_NOT_DURING, {}
    if not _at_stop(data, tw, state['run']['dest']):
        return ERR_MACHE_FAR, {}
    state['run']['buying'] = bool(is_buying)
    return YABIAO_OK, {}


def _clear(data):
    data['base']['yinbing'] = 0
    data[ROOT].update(goods={}, last_price={})
    data[YABIAO]['run'] = {}


def cancel(data, tw, now, *, bound):
    """Service hook for verified abandonment, including a disbanded party."""
    state = escort_of(data, tw, now)
    if not running(data):
        return ERR_NOT_DURING, {}
    bind = _verify_receipt(data, tw)['ticket_bind']
    if bind and not bound:
        raise day_play.Unsupported('bound_item_without_bind_field')
    item_routing.grant_stacks(data, tw, [(tw.get('yabiao_mache_normal', 1)['need_goods'], 1)], bind=bind)
    _clear(data)
    return YABIAO_OK, {}


def finish(data, tw, now, *, bound):
    state = escort_of(data, tw, now)
    if not running(data):
        return ERR_NOT_DURING, {}
    code = _valid(data, tw)
    if code != YABIAO_OK:
        return code, {}
    if data[ROOT]['goods']:
        return ERR_INVENTORY_NOT_EMPTY, {}
    if not _complete(data, tw) or not state['run']['milestone']:
        return ERR_FINISH, {}
    if state['run']['dest'] != START_STOP or not _at_npc(tw, START_STOP):
        return ERR_MACHE_FAR, {}
    money = data['base']['yinbing']
    stuffs, unpaid = growth.reward(
        data, tw, tw.rows['xingshang_config'][1]['special_paoshang_reward'][0], bound=bound, now=now)
    state['reward_count'] += 1
    if day_play.DAY_PLAY in data:
        day_play.credit(data, tw, PLAY_INDEX, now)
    _clear(data)
    return YABIAO_OK, {'yinbing': money, 'stuffs': stuffs, 'unpaid': unpaid}
