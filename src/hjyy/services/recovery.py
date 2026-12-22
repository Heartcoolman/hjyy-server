"""TW ordinary bag food and medicine. All durable edits use the character lock."""
import time
from uuid import uuid4

from hjyy.sync.live import FieldError
from hjyy.sync.recovery import COOLDOWNS, DATA, TIMERS
from hjyy.sync.schema import View
from .combat_effect import combat_effect
from .movement import movement_delivery
from .stacks import BAD_COUNT, BAD_ID, BAD_ITEM, OK, USE
from .task_items import BAG, NORMAL_BAG

# common/consts/stuff_consts.py:136–139,286–317,866. The HP and MP
# cooldown errors are shared by food and medicine, the timers are separate.
FORBIDDEN, LOW_LEVEL, IN_BATTLE = 6, 109053, 109013
FULL = {'HP': 105102, 'MP': 105103}
COOLING = {'HP': 105105, 'MP': 105104}


def wall_ms():
    return time.time_ns() // 1_000_000


def _resource(kind):
    return 'HP' if kind in (13, 15) else 'MP'


def _supported(tw, row):
    kind = row.get('subtype')
    if (row.get('type') != 3 or row.get('use_func') != 13
            or row.get('f_use_location') != 1 or kind not in COOLDOWNS):
        return False
    if kind in (13, 14):
        return row['no'] in tw.get('stuff_mp_hp_food', kind - 12)['stuff_no_list']
    return True


def _duration(row):
    return row['recover_time'] if row['subtype'] in (13, 14) else row['med_recovery_time']


def _cooldown(row):
    # Foods have no medicine_cd. Do not overlap another serving while its
    # verified recovery window is active, or invent a longer lockout.
    return row.get('medicine_cd', _duration(row))


def _points(row, limit, *, initial):
    resource = _resource(row['subtype']).lower()
    if row['subtype'] in (13, 14):
        return 0 if initial else row[resource + '_recover_per_sec']
    prefix = resource + '_recover_' if initial else 'med_' + resource + '_recovery_per_sec_'
    if prefix + 'amount' in row:
        return int(row[prefix + 'amount'])
    # 315012 describes 40% immediately (0.4) and 3% each second (3.0).
    return int(limit * row[prefix + 'percent'] / (1 if initial else 100))


def _apply(attr, row, count, *, initial=False):
    resource = _resource(row['subtype'])
    limit = attr[resource + '_MAX']
    points = count * _points(row, limit, initial=initial)
    attr[resource] = min(limit, attr[resource] + points)


def consume(state, tw, key, count, now, *, in_battle):
    """Preflight on a detached copy. Food and medicine only permit one dose."""
    bag, attr = state[NORMAL_BAG], state['attr']
    if type(key) is not str or key not in bag or key == 'capacity' or key in state.get(BAG, {}):
        return BAD_ID
    entry = bag[key]
    if type(count) is not int or count != 1 or count > entry['wrap_count']:
        return BAD_COUNT
    row = tw.get('stuff_items', entry['No'])
    if not _supported(tw, row):
        return BAD_ITEM
    if not attr['HP'] or state['base'].get('dead_client_info'):
        return FORBIDDEN
    if state['base']['level'] < row['level_require']:
        return LOW_LEVEL
    kind = row['subtype']
    if in_battle and kind in (13, 14):
        return IN_BATTLE
    resource = _resource(kind)
    if kind in state[TIMERS]:
        return COOLING[resource]
    if attr[resource] >= attr[resource + '_MAX']:
        return FULL[resource]
    _apply(attr, row, 1, initial=True)
    state[TIMERS][kind] = dict(No=entry['No'], start_ms=now, ticks=0)
    state[DATA][COOLDOWNS[kind]] = _cooldown(row)
    entry['wrap_count'] -= 1
    if not entry['wrap_count']:
        del bag[key]
    return OK


def cancel_on_death(state, tw):
    """An interrupted course cannot heal after revival. Keep its remaining cooldown."""
    if state['attr']['HP'] == 0:
        for entry in state.get(TIMERS, {}).values():
            entry['ticks'] = _duration(tw.get('stuff_items', entry['No']))


def advance(state, tw, now, *, login=False):
    """Settle only previously unapplied seconds. Cooldown changes start/end the UI timer."""
    if login:
        state.setdefault(TIMERS, {})
        state[DATA] = dict.fromkeys(COOLDOWNS.values(), 0)
    timers = state[TIMERS]
    for kind, entry in list(timers.items()):
        row = tw.get('stuff_items', entry.get('No'))
        if (not _supported(tw, row) or row['subtype'] != kind or not 0 <= entry.get('start_ms', -1) <= now
                or not 0 <= entry.get('ticks', -1) <= _duration(row)):
            raise FieldError((TIMERS,), 'invalid_recovery_schedule')
        elapsed = (now - entry['start_ms']) // 1000
        completed = min(elapsed, _duration(row))
        if not state['attr']['HP'] or state['base'].get('dead_client_info'):
            entry['ticks'] = _duration(row)
        elif completed > entry['ticks']:
            _apply(state['attr'], row, completed - entry['ticks'])
            entry['ticks'] = completed
        if elapsed >= _cooldown(row):
            del timers[kind]
            state[DATA][COOLDOWNS[kind]] = 0
        elif login:
            state[DATA][COOLDOWNS[kind]] = _cooldown(row) - elapsed


def _due(timers, tw, now):
    for entry in timers.values():
        elapsed = (now - entry['start_ms']) // 1000
        if elapsed >= entry['ticks']:
            row = tw.get('stuff_items', entry['No'])
            if entry['ticks'] < min(elapsed, _duration(row)) or elapsed >= _cooldown(row):
                return True
    return False


def _effects(actor, before):
    after = actor.properties.snapshot_root('attr', View.OWNER)
    for resource, code in (('HP', 'item_hp'), ('MP', 'mp')):
        combat_effect(actor, code, after[resource] - before[resource])


async def tick(world, player):
    props = player.actor.properties
    timers = props.snapshot_root(TIMERS, View.STORE)
    if not timers:
        return
    now, tw = wall_ms(), world.tw
    if not _due(timers, tw, now):
        return
    before = props.snapshot_root('attr', View.OWNER)

    def apply(state):
        advance(state, tw, now)
        return b'recovery'

    receipt = await world.change_locked(player, uuid4().hex, apply)
    _effects(player.actor, before)
    await world.flush_owner(player)
    await world.app.db.delivered(receipt)


async def use_locked(world, player, key, count, *, multi=False):
    """Return False when another verified single-item handler should receive this item."""
    props, session = player.actor.properties, player.session
    item = props.snapshot_root(NORMAL_BAG, View.OWNER).get(key)
    if not multi and (not item or not _supported(world.tw, world.tw.get('stuff_items', item['No']))):
        return False
    await tick(world, player)
    draft = props.snapshot(View.STORE)
    draft[DATA] = props.snapshot_root(DATA, View.OWNER)
    err = consume(draft, world.tw, key, count, wall_ms(),
                  in_battle=getattr(player.combat, 'in_battle', False))
    if err == OK:
        before = props.snapshot_root('attr', View.OWNER)

        def apply(state):
            for name in (DATA, TIMERS):
                state[name] = draft[name]
            for resource in ('HP', 'MP'):
                state['attr'][resource] = draft['attr'][resource]
            if key in draft[NORMAL_BAG]:
                state[NORMAL_BAG][key]['wrap_count'] = draft[NORMAL_BAG][key]['wrap_count']
            else:
                del state[NORMAL_BAG][key]
            return b'use_stuff'

        receipt = await world.change_locked(player, uuid4().hex, apply)
        _effects(player.actor, before)
    async with movement_delivery(session):
        if err == OK:
            await world.flush_owner(player)
        await session.reply('rpc_stuff_operation_back', USE, err, {'No': item['No']} if item else {})
    if err == OK:
        await world.app.db.delivered(receipt)
    return True
