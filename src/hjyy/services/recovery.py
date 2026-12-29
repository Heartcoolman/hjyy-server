"""TW 63.1.1.79 food and medicine. Identity food is a server-only draft."""
from collections.abc import Mapping
import time
from uuid import uuid4

from hjyy.sync.live import FieldError
from hjyy.sync.recovery import COOLDOWNS, DATA, TIMERS
from hjyy.sync.schema import View
from . import battle_effects, combat, item_routing, item_settings
from .combat_effect import combat_effect
from .movement import movement_delivery
from .stacks import BAD_COUNT, BAD_ID, BAD_ITEM, OK, USE
from .tables import positive
from .task_items import BAG, NORMAL_BAG, item_entries

# common/consts/stuff_consts.py:136–139,286–317,866. The HP and MP
# cooldown errors are shared by food and medicine, the timers are separate.
FORBIDDEN, LOW_LEVEL, IN_BATTLE = 6, 109053, 109013
FULL = {'HP': 105102, 'MP': 105103}
COOLING = {'HP': 105105, 'MP': 105104}
REGEN_INTERVAL_MS = 2000
IDENTITY_BAG = 'identity_stuffs_data'


def wall_ms():
    return time.time_ns() // 1_000_000


def _root(props, name, view, default=None):
    checker = getattr(props, 'has_root', None)
    if checker is not None and not checker(name):
        return default
    try:
        value = props.snapshot_root(name, view)
    except KeyError:
        return default
    return default if value is None else value


def _resource(kind):
    return 'HP' if kind in (13, 15) else 'MP'


def _supported(tw, row):
    if not isinstance(row, Mapping):
        return False
    kind = row.get('subtype')
    if (row.get('type') != 3 or row.get('f_use_location') != 1
            or kind not in COOLDOWNS):
        return False
    if kind in (13, 14):
        if row.get('use_func') not in (None, 13):
            return False
        if row.get('no') not in tw.get('stuff_mp_hp_food', kind - 12)['stuff_no_list']:
            return False
        resource = 'hp' if kind == 13 else 'mp'
        return (positive(row.get('recover_time'))
                and positive(row.get(resource + '_recover_per_sec')))
    return row.get('use_func') == 13


def _is_buff_food(tw, row):
    if (not isinstance(row, Mapping) or row.get('type') != 3 or row.get('subtype') != 26
            or not positive(row.get('buff_no')) or f"{row['buff_no']}_1" not in tw.rows['buffs']):
        return False
    # 341905 shares 341026's buff_no but its button 38 is synthesis, not use (32).
    if item_routing.destination(tw, row['no']) == IDENTITY_BAG:
        button = tw.rows['stuff_button_config'].get(row.get('click_button_config'), {})
        return button.get('button1_function') == 13
    return True


def supports(tw, row):
    return _supported(tw, row) or _is_buff_food(tw, row)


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
    if state['base']['level'] < (row.get('level_require') or 1):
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


async def _settle_timers(world, player):
    props = player.actor.properties
    timers = _root(props, TIMERS, View.STORE, {})
    if not timers:
        return
    now, tw = wall_ms(), world.tw
    if not _due(timers, tw, now):
        return
    before = props.snapshot_root('attr', View.OWNER)

    def apply(state):
        advance(state, tw, now)
        return b'recovery'

    receipt = await _publish_locked(world, player, ('base', 'attr', TIMERS, DATA), apply)
    _effects(player.actor, before)
    await combat.finish(world, player, receipt)


async def _publish_locked(world, player, roots, edit):
    """The dose was debited with the original schedule. Publish only elapsed ticks."""
    if not combat.live_edit(world, player, roots, edit):
        with combat.measure_phase('commit_ms'):
            return await world.change_locked(player, uuid4().hex, edit)


def _regen_ms(player):
    combat = getattr(player, 'combat', None)
    return getattr(combat, '_regen_ms', None) if combat is not None else None


def _set_regen_ms(player, now):
    combat = getattr(player, 'combat', None)
    if combat is not None:
        try:
            combat._regen_ms = now
        except (AttributeError, TypeError):
            pass


async def _regen(world, player):
    now = wall_ms()
    state = getattr(player, 'combat', None)
    if state is None:
        return
    if getattr(state, 'dead', False) or getattr(state, 'in_battle', False):
        _set_regen_ms(player, now)
        return
    node = getattr(getattr(player, 'view', None), 'collection', None)
    if node is not None and getattr(node, 'deadline', None) is not None:
        # An active gather streams its own completion delta; keep natural
        # recovery out of that ordered reply window.
        _set_regen_ms(player, now)
        return
    props = player.actor.properties
    attr = _root(props, 'attr', View.OWNER, {})
    base = _root(props, 'base', View.OWNER, {})
    if attr.get('HP', 0) <= 0 or base.get('dead_client_info'):
        _set_regen_ms(player, now)
        return
    hp_max, hp = attr.get('HP_MAX', 0), attr.get('HP', 0)
    mp_max, mp = attr.get('MP_MAX', 0), attr.get('MP', 0)
    hp_gain = min(max(1, hp_max // 20), hp_max - hp) if hp_max > 0 and hp < hp_max else 0
    mp_gain = min(max(1, mp_max // 20), mp_max - mp) if mp_max > 0 and mp < mp_max else 0
    if not hp_gain and not mp_gain:
        _set_regen_ms(player, now)
        return
    last = _regen_ms(player)
    if last is None:
        _set_regen_ms(player, now)
        return
    if now - last < REGEN_INTERVAL_MS:
        return

    def apply(state):
        target = state['attr']
        if hp_gain:
            target['HP'] = min(hp_max, target['HP'] + hp_gain)
        if mp_gain:
            target['MP'] = min(mp_max, target['MP'] + mp_gain)
        return b'regen'

    receipt = await _publish_locked(world, player, ('attr',), apply)
    _set_regen_ms(player, now)
    if hp_gain:
        combat_effect(player.actor, 'hp', hp_gain)
    if mp_gain:
        combat_effect(player.actor, 'mp', mp_gain)
    await combat.finish(world, player, receipt)


async def _auto_use_one(world, player, prefix, resource, subtype, in_battle):
    props = player.actor.properties
    prefs = _root(props, item_settings.DATA, View.OWNER, None)
    if not isinstance(prefs, Mapping) or prefs.get(f'{prefix}_auto') is not True:
        return False
    state = props.snapshot(View.STORE)
    if NORMAL_BAG not in state or 'attr' not in state or 'base' not in state:
        return False
    base, attr = state['base'], state['attr']
    if (getattr(player.combat, 'dead', False) or not attr.get('HP')
            or base.get('dead_client_info')):
        return False
    if subtype in state.get(TIMERS, {}):
        return False
    maximum = attr.get(resource + '_MAX', 0)
    current = attr.get(resource, 0)
    if type(maximum) is not int or maximum <= 0 or current >= maximum:
        return False
    ratio = prefs.get(f'{prefix}_rat', 0.5)
    if type(ratio) not in (int, float) or not 0 < ratio <= 1:
        return False
    if current / maximum >= ratio:
        return False
    bag = state.get(NORMAL_BAG)
    if not isinstance(bag, dict):
        return False
    owned = {}
    for key, entry in item_entries(bag):
        if isinstance(entry, Mapping):
            owned.setdefault(entry.get('No'), []).append((entry.get('index', 0), key))
    for slot in range(1, item_settings.SLOTS + 1):
        no = prefs.get(f'{prefix}_{slot}', -1)
        if type(no) is not int or no <= 0:
            continue
        row = world.tw.rows['stuff_items'].get(no)
        if row is None or row.get('subtype') != subtype:
            continue
        if base['level'] < (row.get('level_require') or 1) or not _supported(world.tw, row):
            continue
        candidates = sorted(owned.get(no, ()))
        if not candidates:
            continue
        key = candidates[0][1]
        draft = props.snapshot(View.STORE)
        draft[DATA] = _root(props, DATA, View.OWNER,
                            dict.fromkeys(COOLDOWNS.values(), 0))
        draft.setdefault(TIMERS, {})
        before = props.snapshot_root('attr', View.OWNER)
        if consume(draft, world.tw, key, 1, wall_ms(), in_battle=in_battle) != OK:
            continue

        def apply(state, draft=draft, key=key):
            for name in (DATA, TIMERS):
                state[name] = draft[name]
            for name in ('HP', 'MP'):
                state['attr'][name] = draft['attr'][name]
            if key in draft[NORMAL_BAG]:
                state[NORMAL_BAG][key]['wrap_count'] = draft[NORMAL_BAG][key]['wrap_count']
            else:
                del state[NORMAL_BAG][key]
            return b'auto_recovery'

        receipt = await world.change_locked(player, uuid4().hex, apply)
        _effects(player.actor, before)
        await world.flush_owner(player)
        await world.app.db.delivered(receipt)
        return True
    return False


async def _auto_use(world, player):
    props = player.actor.properties
    prefs = _root(props, item_settings.DATA, View.OWNER, None)
    if not isinstance(prefs, Mapping):
        return
    combat = getattr(player, 'combat', None)
    if combat is None or getattr(combat, 'dead', False):
        return
    in_battle = bool(getattr(combat, 'in_battle', False))
    groups = ((('drug_blood', 'HP', 15), ('drug_magic', 'MP', 16)) if in_battle
              else (('food_blood', 'HP', 13), ('food_magic', 'MP', 14)))
    for prefix, resource, subtype in groups:
        await _auto_use_one(world, player, prefix, resource, subtype, in_battle)


async def tick(world, player):
    await _settle_timers(world, player)
    await _regen(world, player)
    await _auto_use(world, player)


async def _use_buff_food_locked(world, player, key, count, item, row, root):
    props, session = player.actor.properties, player.session
    item_no = item.get('No')
    draft = props.snapshot(View.STORE)
    bag = draft.get(root)
    entry = bag.get(key) if isinstance(bag, dict) and type(key) is str else None
    if (not isinstance(entry, Mapping) or key == 'capacity' or key in draft.get(BAG, {})
            or entry.get('No') != item_no):
        err = BAD_ID
    elif (getattr(player.combat, 'dead', False) or not draft['attr'].get('HP')
          or draft['base'].get('dead_client_info')):
        err = FORBIDDEN
    elif draft['base']['level'] < (row.get('level_require') or 1):
        err = LOW_LEVEL
    elif type(count) is not int or count != 1 or count > entry.get('wrap_count', 0):
        err = BAD_COUNT
    else:
        err = OK
    if err != OK:
        async with movement_delivery(session):
            await session.reply('rpc_stuff_operation_back', USE, err, {'No': item_no})
        return True
    updated = dict(player.combat.effects)
    body = getattr(player.actor, 'body', None)
    scene = getattr(body, 'spaceno', 0)
    battle_effects.apply(updated, world.tw, row['buff_no'], time.time(), scene,
                         duration=row.get('buff_time'),
                         battle=bool(getattr(player.combat, 'in_battle', False)))

    def deduct(state):
        stack = state[root].get(key)
        if (not isinstance(stack, Mapping) or stack.get('No') != item_no
                or stack.get('wrap_count', 0) < 1):
            raise FieldError((root,), 'invalid_item')
        if stack['wrap_count'] == 1:
            del state[root][key]
        else:
            stack['wrap_count'] -= 1
        return b'use_buff_food'

    receipt = await player.combat.commit(world, player, effects=updated, edit=deduct)
    async with movement_delivery(session):
        await world.flush_owner(player)
        await session.reply('rpc_stuff_operation_back', USE, OK, {'No': item_no})
    await world.app.db.delivered(receipt)
    return True


async def use_locked(world, player, key, count, *, multi=False):
    """Return False when another verified single-item handler should receive this item."""
    props, session = player.actor.properties, player.session
    root = NORMAL_BAG
    owner_bag = props.snapshot_root(NORMAL_BAG, View.OWNER)
    item = owner_bag.get(key) if type(key) is str else None
    if item is None and type(key) is str and not multi:
        # stuff_consts.get_bag_name_by_type:785–860, stuff_item_no_to_type
        # [341026].stuff_type=341. Keep old ordinary stacks usable too.
        root = IDENTITY_BAG
        item = _root(props, root, View.OWNER, {}).get(key)
    row = (world.tw.rows['stuff_items'].get(item.get('No'))
           if isinstance(item, Mapping) else None)
    buff_food = _is_buff_food(world.tw, row) if row is not None else False
    if root != NORMAL_BAG and (not buff_food or item_routing.destination(world.tw, item['No']) != root):
        return False
    if not multi and not buff_food and (row is None or not _supported(world.tw, row)):
        return False
    await _settle_timers(world, player)
    if buff_food:
        return await _use_buff_food_locked(world, player, key, count, item, row, root)
    draft = props.snapshot(View.STORE)
    draft[DATA] = _root(props, DATA, View.OWNER, dict.fromkeys(COOLDOWNS.values(), 0))
    draft.setdefault(TIMERS, {})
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
