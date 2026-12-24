"""TW 63.1.1.79 daily liveness (活跃度) and helpers shared by sign-in and school loops.

server-only draft: not run in the real TW client.

Client contract (direct evidence)
- client/service/day_play/day_play_service.py:204 add_gameplay_times(num), :218
  switch_gameplay(num, on_off), :230 receive_reward(level_id). imp_day_play.py
  replies (e_c, num), (e_c) and (e_c, level_id). :921 draws five boxes from
  day_play_reward (level_min 20..100, rewards 2009..2013): claimable when
  liveness >= level_min, claimed when rewards[level_id] == 0.
- common/property_define/avatar/day_play.py: add_play_times/add_liveness,
  refresh_day_play (:387), add_reward_by_level (:532), receive_reward_by_level
  (:556), history_liveness kept for seven days. The day starts at
  refresh_config[1].default_refresh_time = (5, 0, 0).
- Item numbers >= 10000000 are bound copies: common/misc.py:43 and
  property_define/avatar/stuffs.py:542 store No - 10000000 with bind = 1.

Inference
- play_index.active_point is the per-play liveness ceiling (the client sums it
  as the total) and daily_max the rewarded completions per day.
- Game days and weeks use Asia/Taipei, weeks start on Monday.

Gaps
- Server crediting of gameplay is not in the client; only credit() adds
  liveness, and only from server completion events.
- The title and body of the mail for unclaimed boxes are not in the archive.
  Their contents are kept in day_play.expired_rewards and are not delivered.
- No reader of play_switch was found in the client.
"""
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from random import SystemRandom
from uuid import uuid4
from zoneinfo import ZoneInfo

from hjyy.services.movement import movement_delivery
from hjyy.services.tables import TableError
from hjyy.services.task_items import NormalItems, item_entries
from hjyy.sync.daily import DAY_PLAY, NORMAL_BAG
from hjyy.sync.live import FieldError

TZ = ZoneInfo('Asia/Taipei')
OK, BAG_FULL = 0, 30  # errcode.ERR_OK, ERR_BAG_TOO_FULL
# errcode.ERR_DAYPLAY_*
NUM_INVALID, NOT_OPEN, LEVEL_NOT_REACH, LOCKED, OVER, NOT_REWARD = range(20001, 20007)
BIND_OFFSET = 10_000_000  # stuff_consts.Bind_Stuff_Type
RANDOM = SystemRandom()
_REWARD_COLUMNS = frozenset(('id', 'source_no', 'skip', 'is_random', 'fixed_stuff',
                             'random_stuff_list', 'extra_reward_list', 'reward_level_limit',
                             'sub_reward_list'))


class Unsupported(ValueError):
    """A reviewed gap: record it and keep the character unchanged."""


def game_day(tw, now):
    hours, minutes, seconds = tw.get('refresh_config', 1)['default_refresh_time']
    local = datetime.fromtimestamp(now, TZ)
    return (local - timedelta(hours=hours, minutes=minutes, seconds=seconds)).date()


def week_of(day):
    return tuple(day.isocalendar())[:2]


def split_bound(number, tw=None):
    """bind_items takes priority. Weekly 61601 and box 2013 also use the
    client offset encoding without corresponding bind_items entries.
    """
    binding = tw.rows['bind_items'].get(number) if tw is not None else None
    if binding:
        if binding['nontradable_stuff_id'] != number:
            raise Unsupported('invalid_bind_item')
        return binding['related_real_stuff_id'], 1
    return (number - BIND_OFFSET, 1) if number >= BIND_OFFSET else (number, 0)


def roll(tw, reward_id, level, rng=RANDOM, into=None, depth=0):
    """Item numbers (bound ones unchanged) and counts from one rewards row."""
    into = {} if into is None else into
    row = tw.get('rewards', reward_id)
    if set(row) - _REWARD_COLUMNS or depth > 3:
        raise TableError('rewards', reward_id, reason='unsupported_reward')

    def add(number, count):
        if number and count:
            into[number] = into.get(number, 0) + count

    for number, *amounts in row.get('fixed_stuff', ()):
        add(number, amounts[0] if len(amounts) == 1 else rng.randint(*amounts))
    for pool in row.get('random_stuff_list', ()):
        number, count, _ = rng.choices(pool, weights=[entry[2] for entry in pool])[0]
        add(number, count)
    extras, limits = row.get('extra_reward_list', ()), row.get('reward_level_limit', ())
    if extras:
        if len(extras) != len(limits):
            raise TableError('rewards', reward_id, reason='unsupported_reward')
        for (low, high), ids in zip(limits, extras):
            if low <= level <= high:
                for extra in ids:
                    roll(tw, extra, level, rng, into, depth + 1)
    for group in row.get('sub_reward_list', ()):
        chosen = rng.choices(group, weights=[entry[1] for entry in group])[0][0]
        if chosen:
            roll(tw, chosen, level, rng, into, depth + 1)
    return into


def _without_bind(bag):
    return {key: ({k: v for k, v in value.items() if k != 'bind'}
                  if key not in ('capacity', 'count') else value)
            for key, value in bag.items()}


def grant(data, tw, items, *, bound):
    """All or nothing: add {item number: count}. Bound and free stacks never merge.

    `bound` says whether the player schema can keep the bind flag. Without it a
    bound item is refused rather than handed out as tradable.
    """
    wanted = {}
    for number, count in items.items():
        real, bind = split_bound(number, tw)
        if type(count) is not int or count <= 0:
            raise Unsupported('invalid_grant_count')
        if bind and not bound:
            raise Unsupported('bound_item_without_bind_field')
        wanted[real, bind] = wanted.get((real, bind), 0) + count
    catalog = NormalItems.load(tw)
    original = data.get(NORMAL_BAG, {})
    capacity = original.get('capacity', catalog.slots)
    bag = {key: dict(value) for key, value in item_entries(original)}
    used = {item['index'] for item in bag.values()}
    for (number, bind), amount in sorted(wanted.items()):
        size, cap = catalog.limits(number)
        held = [item for item in bag.values() if item['No'] == number]
        if cap is not None and sum(item['wrap_count'] for item in held) + amount > cap:
            raise FieldError((NORMAL_BAG,), 'over_limit')
        for stack in sorted(held, key=lambda item: item['index']):
            if stack.get('bind', 0) == bind:
                extra = max(0, min(size - stack['wrap_count'], amount))
                stack['wrap_count'] += extra
                amount -= extra
        for index in range(1, capacity + 1):
            if not amount:
                break
            if index not in used:
                count = min(amount, size)
                item = dict(No=number, wrap_count=count, index=index)
                if bind:
                    item['bind'] = 1
                bag[uuid4().hex[:24]] = item
                used.add(index)
                amount -= count
        if amount:
            raise FieldError((NORMAL_BAG,), 'bag_full')
    if 'capacity' in original:
        bag['capacity'] = original['capacity']
    catalog.validate({NORMAL_BAG: _without_bind(bag)})
    data[NORMAL_BAG] = bag


def _resets(tw, play_no, weekday):
    row = tw.rows['play_index'].get(play_no)
    days = row.get('refresh_day_time') if row else None
    return not days or weekday in days


def refresh(data, tw, now):
    """Mirror refresh_day_play once the game day changes. True when it ran."""
    state = data[DAY_PLAY]
    last, today = state['refresh_time'], game_day(tw, now)
    last_day = game_day(tw, last) if last else None
    if last_day is not None and last_day >= today:
        return False
    total = sum(state['play_liveness'].values())
    state['refresh_time'] = int(now)
    new_week = last_day is None or week_of(last_day) != week_of(today)
    weekday = today.isoweekday()
    for play_no in state['play_times']:
        if new_week:
            state['play_times_weekly'][play_no] = 0
        if _resets(tw, play_no, weekday):
            state['play_times'][play_no] = 0
    for play_no in state['play_liveness']:
        if _resets(tw, play_no, weekday):
            state['play_liveness'][play_no] = 0
    for level_id, unclaimed in state['rewards'].items():
        if unclaimed:
            for number, count in state['reward_details'].get(level_id, {}).get('stuffs', {}).items():
                state['expired_rewards'][number] = state['expired_rewards'].get(number, 0) + count
    state['rewards'] = {}
    state['reward_details'] = {}
    if last_day is not None:
        history = {ts: value for ts, value in state['history_liveness'].items()
                   if (last_day - game_day(tw, ts)).days < 7}
        history[last] = total
        state['history_liveness'] = history
    return True


def liveness(data):
    return sum(data[DAY_PLAY]['play_liveness'].values())


def credit(data, tw, play_no, now, rng=RANDOM):
    """One completion reported by a server gameplay event. Never call from an RPC.

    Returns False for ineligible characters and stale events.
    """
    row = tw.get('play_index', play_no)
    level = data['base']['level']
    if level < max(row.get('open_level', 1), row.get('require_level', 1)):
        return False
    if level > row.get('max_in_level', level) or (
            row.get('school') and data['base']['school'] not in row['school']):
        return False
    state = data[DAY_PLAY]
    if state['refresh_time'] and game_day(tw, now) < game_day(tw, state['refresh_time']):
        return False
    refresh(data, tw, now)
    times = state['play_times'].get(play_no, 0)
    current = state['play_liveness'].get(play_no, 0)
    daily_max = row.get('daily_max', 0)
    weekly_max = row.get('weekly_max', 0)
    weekly = state['play_times_weekly'].get(play_no, 0)
    gain = 0
    if (not daily_max or times < daily_max) and (not weekly_max or weekly < weekly_max):
        gain = max(0, min(row.get('active_reward', 0), row.get('active_point', 0) - current))
    for key in ('play_times', 'play_times_weekly', 'total_play_times'):
        state[key][play_no] = state[key].get(play_no, 0) + 1
    state['play_liveness'][play_no] = current + gain
    total = liveness(data)
    for level_id, box in sorted(tw.rows['day_play_reward'].items()):
        if total >= box['level_min'] and level_id not in state['rewards']:
            stuffs = {}
            for reward_id in box['props_id']:
                roll(tw, reward_id, level, rng, stuffs)
            state['rewards'][level_id] = 1
            state['reward_details'][level_id] = dict(stuffs=stuffs, tokens={})
    return True


def receive_reward(data, tw, level_id, *, bound):
    """Claim one reached box. The caller has already run refresh()."""
    if level_id not in tw.rows['day_play_reward']:
        return NUM_INVALID
    state = data[DAY_PLAY]
    if not state['rewards'].get(level_id):
        return NOT_REWARD
    stuffs = state['reward_details'].get(level_id, {}).get('stuffs')
    if not stuffs:
        raise Unsupported('reward_detail_missing')
    try:
        grant(data, tw, stuffs, bound=bound)
    except FieldError:
        return BAG_FULL
    state['rewards'][level_id] = 0
    state['reward_details'][level_id] = {}
    return OK


def switch_gameplay(data, tw, play_no, on_off):
    if play_no not in tw.rows['play_index']:
        return NUM_INVALID
    data[DAY_PLAY]['play_switch'][play_no] = int(bool(on_off))
    return OK


def add_gameplay_times(tw, play_no):
    """The client may ask; only server completion events count (credit())."""
    return LOCKED if play_no in tw.rows['play_index'] else NUM_INVALID


@asynccontextmanager
async def owner(session, root, name):
    """Yield the locked in-game player, or None. Fails closed until `root` is integrated."""
    world = session.app.world
    entity = session.entity
    guid = entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        yield None
        return
    async with player.lock:
        if (world.players.get(guid) is not player or player.session is not session
                or session.entity is not entity or player.actor.guid != guid
                or session.state != 'IN_GAME' or player.pending):
            yield None
        elif root not in player.actor.properties.schema.children:
            gap(session, name, 'daily_roots_not_integrated')
            yield None
        else:
            yield player


def gap(session, name, reason):
    session.app.gaps.record('daily', name, reason, session=session)


async def transact(session, player, name, prepare, operate, replies):
    """Commit prepare(state), plus operate(state) only when it returns OK.

    The caller holds player.lock. `replies(code, state)` lists the RPCs to send.
    A reviewed gap keeps prepare's changes, sends nothing and records the reason.
    """
    world = session.app.world
    result = []

    def apply(state):
        prepare(state)
        trial = deepcopy(state)
        try:
            code = operate(trial)
        except (Unsupported, TableError) as exc:
            result[:] = [None, str(exc)]
            return name.encode('ascii')
        if code == OK:
            state.update(trial)
        result[:] = [code, list(replies(code, state))]
        return name.encode('ascii')

    receipt = await world.change_locked(player, uuid4().hex, apply)
    code, output = result
    if (world.players.get(player.actor.guid) is not player or player.session is not session
            or session.state != 'IN_GAME' or session.entity.guid != player.actor.guid):
        return code
    async with movement_delivery(session):
        await world.flush_owner(player)
        if code is not None:
            for reply in output:
                await session.reply(*reply)
    if code is None:
        gap(session, name, output)
    await session.app.db.delivered(receipt)
    return code
