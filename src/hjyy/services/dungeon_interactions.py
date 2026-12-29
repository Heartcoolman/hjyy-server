"""Private dungeon InteractComEntity placements (TW 63.1.1.79).

interactcom_entity/__init__.py:55–60, interact_com_entity.py:65–82,92–95:
No is a components key ("number_state"). com_serial_id is a scene-local
placement, not the key of the shared template or a player-supplied event.
interact_handler:735–755,771,782–848,877–892 and interact_com_service:
751–777,797–835 read the transition, wait time, input and cancel by eid.
mining:246–252,440 and imp_interactcom:37–43 start and cancel collection.
interact_com_service:414–430 and imp_interactcom:16–33 cover carry actions.
imp_interactcom_farm:15–53 dispatches one (err, info) operation response.
Each command is scoped to the issuing avatar's current view. server-only draft.
"""
from dataclasses import dataclass
import math
import time

from hjyy.sync.p10_scene import INTERACT_ENTITY
from . import battle_effects, combat, day_play, kill_rewards, p10_scene as scene
from .chapter_rules import NPC_RADIUS
from .movement import movement_delivery
from .p10_scene import deliver, eid, root
from .p10_scene_seats import _spawn
from .visibility import Actor

_CHANGE = 'rpc_interactcom_change_state'
_COLLECT = 'rpc_interactcom_collect'
_USE = 'rpc_interactcom_farm_initiative_operation'
_USE_BACK = 'rpc_interactcom_initiative_operation_back'
_CANCEL = {'rpc_abandon_collect': _COLLECT, 'rpc_ic_abandon_change_ent': _CHANGE,
           'rpc_interactcom_farm_abandon_initiative_operation': _USE}
_PICK = 'rpc_interactcom_pick_up'
_PUT = 'rpc_interactcom_put_down'
_FINISH = 'rpc_interactcom_finish_collect_back'
_ACTIONS = {*_CANCEL, _PICK, _PUT, _USE, _COLLECT, _CHANGE, 'rpc_ahead_finish_collect',
            'rpc_ic_abandon_change_pick_up', 'rpc_interactcom_add_interact_finish_buff'}


def at_npc(world, player, row, function):
    """NpcManager.check_npc_in_range:405–421, npc_func:955–957,980–982."""
    if (not row or not player.view or player.air.active or player.combat.dead
            or world.tw.get('npcs', row['npc_no']).get('button_1_function') != function):
        return False
    for member in player.view.members.values():
        actor = member.actor
        if (actor.entity.kind in ('Npc', 'BattleNpc') and actor.template == row['npc_no']
                and actor.placement == row['serial_id']
                and math.dist(player.actor.body.position, actor.body.position) <= NPC_RADIUS):
            return True
    return False


@dataclass(slots=True)
class Point:
    actor: Actor
    key: str
    row: object
    expires: float
    consumed: bool = False


@dataclass(frozen=True, slots=True)
class Action:
    point: Point
    method: str
    epoch: int
    due: float
    hp: int
    next_key: str = ''
    way: int = 0


def _placements(world, inst, player):
    flow = inst.flow
    scene = player.actor.body.spaceno
    if scene == inst.spaceno:
        for serial in sorted(flow.interactive):
            yield flow.interact_points[serial]
    elif scene == flow.room_scene(player.session.entity.wire_id):
        for row in world.tw.rows.get(f'spaces.s{scene}.interactPointStuff', {}).values():
            if row.get('is_loaded'):
                yield row


def candidates(world, inst, player):
    """Share one actor across observers, keeping child-room serials separate."""
    flow = inst.flow
    if not flow or inst.destroyed:
        return ()
    scene = player.actor.body.spaceno
    result = []
    for row in _placements(world, inst, player):
        serial = row['serial_id']
        point = flow.point_actors.get((scene, serial))
        if point is None:
            key = f"{row['No']}_{row['state']}"
            if row.get('no_need_create') or key not in world.tw.rows['components']:
                continue
            actor = _spawn(world, 'InteractComEntity', row['No'], serial,
                           row['position'], row.get('orientation', 0.), INTERACT_ENTITY,
                           {'No': key, 'com_serial_id': serial})
            duration = row.get('life_time', world.tw.get('components', key).get('life_time', -1))
            expires = flow.last_now + duration if duration > 0 else math.inf
            point = flow.point_actors[scene, serial] = Point(actor, key, row, expires)
        if not point.consumed and all(other is not point for other in flow.point_holds.values()):
            result.append(point.actor)
    return tuple(result)


def _near(world, player, point):
    # dungeon_editor_com_fields:17–18 and InteractCom.set_owner_pos:742–751:
    # interact_distance shows a button; interact_real_distance starts work.
    cfg = world.tw.get('components', point.key)
    pos = point.actor.body.position
    precision = math.hypot(*pos) * 2**-23  # protobuf float32 position rounding
    return math.dist(player.actor.body.position, pos) <= cfg.get('interact_real_distance', -1) + precision


def _visible(flow, player, wire):
    if type(wire) is not bytes or not wire:
        return
    for (number, serial), point in flow.point_actors.items():
        actor = point.actor
        if (number != player.actor.body.spaceno or actor.entity.wire_id != wire or point.consumed
                or number == flow.scene and serial not in flow.interactive):
            continue
        member = player.view.members.get(actor.guid)
        if member and member.actor is actor and all(p is not point for p in flow.point_holds.values()):
            return point


def _transition(tw, point, target, extra):
    if (type(target) is not int or type(extra) is not dict
            or extra.keys() - {'way_id', 'stuff_id'} or type(extra.get('way_id')) is not int
            or type(extra.get('stuff_id', 0)) is not int or extra.get('stuff_id', 0) != 0):
        return
    row = tw.rows['com_change'].get(point.key, {})
    way = extra['way_id']
    cfg = tw.rows['com_initiative'].get(way)
    if not cfg or cfg.get('real_stuff_id') or cfg.get('use_item_list'):
        return
    steps = zip(row.get('change_state_id', ()), row.get('change_way_1', ()),
                row.get('change_wait_time_1', ()))
    for state, ways, waits in steps:
        key = f"{point.actor.template}_{state}"
        if state == target and way in ways and key in tw.rows['components']:
            return key, waits[ways.index(way)], way


def _reserve(flow, player, point, method, duration, next_key='', way=0):
    pid = eid(player)
    if pid in flow.point_actions or any(a.point is point for a in flow.point_actions.values()):
        return False
    due = max(time.monotonic(), flow.last_now) + duration
    flow.point_actions[pid] = Action(point, method, player.view.epoch, due,
                                     root(player, 'attr')['HP'], next_key, way)
    return True


async def _take(world, flow, player, point):
    pid = eid(player)
    if (not point or not _near(world, player, point)
            or not world.tw.get('components', point.key).get('take_away')
            or pid in flow.point_actions or root(player, 'interactcom').get('pick_up_id')
            or not scene.idle(player)):
        return await deliver(player, _PICK + '_back', 108148)
    flow.point_holds[pid] = point
    flow.entities_dirty = True
    fields = dict(pick_up_id=point.actor.entity.wire_id, pick_up_no=point.key)
    try:
        receipts = await scene.commit(world, [(player, {'interactcom': fields})])
    except BaseException:
        flow.point_holds.pop(pid, None)
        raise
    await scene.finish(world, receipts, player)
    await deliver(player, _PICK + '_back', 0)


async def _drop(world, flow, player):
    # state_idle:186,258 forbids walking with fb_take_move. Keep the
    # authored anchor rather than accepting arbitrary client coordinates.
    pid = eid(player)
    flow.point_holds.pop(pid, None)
    flow.point_actions.pop(pid, None)
    flow.entities_dirty = True
    fields = dict(pick_up_id=b'', pick_up_no='')
    receipts = await scene.commit(world, [(player, {'interactcom': fields})])
    await scene.finish(world, receipts, player)


async def _begin(world, flow, player, name, args):
    pid = eid(player)
    point = _visible(flow, player, args[0])
    if name == _PICK:
        return await _take(world, flow, player, point)
    if name == _USE:
        wire, way, stuff = args
        carried = flow.point_holds.get(pid)
        if carried and carried.actor.entity.wire_id == wire:
            point = carried
        method = world.tw.rows['com_initiative'].get(way) if type(way) is int else None
        cfg = world.tw.get('components', point.key) if point else {}
        allowed = (method and way in cfg.get('operation_index', ()) and type(stuff) is int
                   and stuff == 0 and not method.get('item_list') and method.get('wait_time')
                   and (not method.get('pick') or point is carried) and _near(world, player, point))
        ok = allowed and _reserve(flow, player, point, name, method['wait_time'], way=way)
        return await deliver(player, _USE_BACK, 0 if ok else 123093,
                             {'way_id': way} if method else {})
    if not point or not _near(world, player, point) or pid in flow.point_holds:
        return await deliver(player, name + '_back', 108146)
    if name == _CHANGE:
        record = _transition(world.tw, point, args[1], args[2])
        if not record or flow.point_event(world, point.actor.placement) is None:
            return await deliver(player, name + '_back', 123093)
        key, duration, way = record
        ok = _reserve(flow, player, point, name, duration, key, way)
        return await deliver(player, name + '_back', 0 if ok else 123094)
    cfg = world.tw.get('components', point.key)
    action = world.tw.rows['collection_stuffs'].get(cfg.get('collect_stuff_no'), {})
    # InteractComUI.try_to_collect:4795 and MiningCheck:252 encode no tool as "-1".
    if (not cfg.get('collect') or not action.get('duration') or not cfg.get('reward_no')
            or cfg.get('collect_max_times') != 1 or args[1] != b'-1'):
        return await deliver(player, _COLLECT + '_back', 109306)
    ok = _reserve(flow, player, point, name, action['duration'])
    await deliver(player, _COLLECT + '_back', 0 if ok else 109304)


async def request(session, name, args):
    """Intercept only commands inside an active private dungeon instance."""
    if name not in _ACTIONS:
        return False
    world = session.app.world
    manager = getattr(world, 'dungeons', None)
    if not manager:
        return False
    player = world.players.get(session.entity.guid)
    if not player or player.session is not session:
        return False
    inst = manager.instance_for_player(player)
    if not inst or not inst.flow:
        return False
    async with player.lock:
        if (not scene.active(world, player) or manager.instance_for_player(player) is not inst
                or player.combat.dead or player.air.active or inst.wipe_in_progress):
            return True
        flow, pid = inst.flow, eid(player)
        action = flow.point_actions.get(pid)
        if name in _CANCEL:
            if (action and action.method == _CANCEL[name]
                    and (action.method == _COLLECT or args[0] == action.point.actor.entity.wire_id)):
                flow.point_actions.pop(pid)
        elif name in (_PUT, 'rpc_ic_abandon_change_pick_up'):
            held = flow.point_holds.get(pid)
            if name == _PUT:
                if (not held or not scene.close_to(args[0], player.actor.body.position,
                        world.tw.get('components', held.key)['interact_distance'])
                        or not _near(world, player, held) or any(args[2:])):
                    await deliver(player, _PUT + '_back', 108147)
                else:
                    await _drop(world, flow, player)
                    await deliver(player, _PUT + '_back', 0)
            elif action and action.point is held:
                flow.point_actions.pop(pid)
        elif name == 'rpc_ahead_finish_collect':
            # No accelerated collection is configured for these chests.
            await deliver(player, _FINISH, 109306)
        elif name == 'rpc_interactcom_add_interact_finish_buff':
            # state_com_interact:341 is a notification, never an arbitrary grant.
            if action and action.method == _USE and action.way == args[0]:
                await tick_locked(world, inst, player, time.monotonic())
        else:
            await _begin(world, flow, player, name, args)
    return True


def holding(world, player, wire):
    inst = world.dungeons.instance_for_player(player) if getattr(world, 'dungeons', None) else None
    held = inst.flow.point_holds.get(eid(player)) if inst and inst.flow else None
    return bool(held and held.actor.entity.wire_id == wire)


def leave(flow, pid):
    """No held item or timed action survives a change of view."""
    flow.point_actions.pop(pid, None)
    flow.point_holds.pop(pid, None)
    flow.point_pulses.pop(pid, None)


async def _collect(world, inst, player, point):
    """One server roll per chest. Enforce the same group ledger as monster drops."""
    manager = world.dungeons
    cfg = world.tw.get('components', point.key)
    reward_id, = cfg['reward_no']
    group, limit = kill_rewards.daily_group(world.tw, reward_id)
    key = kill_rewards.COUNTERS + group
    day = day_play.game_day(world.tw, int(time.time())).toordinal()
    tag = f'chest_{player.actor.body.spaceno}_{point.actor.placement}'
    reward = manager._reward_payload(reward_id, player.actor.body.level)
    letters = []

    def grant(state):
        manager._ensure_roots(state)
        used = kill_rewards._used(state, key, day)
        if used >= limit:
            return b'limited'
        counts = state[kill_rewards.ROOT]['num_map']
        counts[key], counts[-key] = used + 1, day
        result = manager._award_items(state, reward)
        if result == b'dungeon_mail':
            letters.append(manager._prepare_letter(inst, player.session.char.id, tag, reward))
        return result

    receipt = await manager._mutate_locked(
        player, f'dungeon:{inst.space_id.hex()}:{tag}', grant, letters=letters)
    if receipt.result == b'limited':
        return await deliver(player, _FINISH, 108311)
    point.consumed = True
    inst.flow.entities_dirty = True
    await manager._flush_reward_locked(player)
    await deliver(player, _FINISH, 0)


async def _complete_locked(world, inst, player, action, now):
    flow = inst.flow
    point = action.point
    if action.method == _COLLECT:
        await _collect(world, inst, player, point)
    elif action.method == _CHANGE and flow.complete_point(world, point.actor.placement, now):
        with point.actor.properties.edit() as state:
            state['No'] = action.next_key
        point.key = action.next_key
        flow.entities_dirty = True
        async with movement_delivery(player.session):
            await world.flush_owner(player)
    elif action.method == _USE:
        # The toy's candidate colours and sizes are listed in
        # com_initiative.interact_end_buff, but selection is server-only.
        # Do not accept a client-selected buff or make up a distribution.
        if flow.point_holds.get(eid(player)) is point:
            point.consumed = True
            await _drop(world, flow, player)


async def _areas(world, flow, player, now):
    """dungeon_editor_com_fields[8–13] defines entry/exit, player=1 and area buffs."""
    from .battle_hits import _invincible

    pid, actor, state = eid(player), player.actor, player.combat
    number, stamp = actor.body.spaceno, time.time()
    active = {}
    for (scene_no, serial), point in flow.point_actors.items():
        if (scene_no != number or point.consumed or state.dead
                or number == flow.scene and serial not in flow.interactive):
            continue
        cfg = world.tw.get('components', point.key)
        if (cfg.get('area') and 1 in cfg.get('person', ())
                and not state.effects.keys() & set(cfg.get('no_stuff_buff', ()))
                and math.dist(actor.body.position, point.actor.body.position) <= cfg['area']):
            for no in cfg.get('buff', ()):
                active.setdefault(no, point)
    previous = flow.point_pulses.get(pid, {})
    if not active and not previous:
        return
    await state.restore_life(world, player, stamp)
    effects = state.effects.copy()
    pulses = {}
    for no, (point, _) in previous.items():
        if (no not in active and no in effects and effects[no].source_guid == point.actor.guid
                and not world.tw.get('components', point.key).get('not_clean')):
            effects.pop(no)
    damage = 0
    for no, point in active.items():
        source, due = previous.get(no, (None, now))
        if no not in effects or source and source is not point and effects[no].source_guid == source.actor.guid:
            battle_effects.apply(effects, world.tw, no, stamp, number, source_guid=point.actor.guid)
        if no not in effects or effects[no].source_guid != point.actor.guid:
            continue
        row = effects[no].row
        if timer := row.get('timer_add_HP'):
            # buffs[30047_1] is the only periodic hazard in the formal set.
            # Do not multiply a pulse by wall time spent loading or offline.
            seconds, delta = timer
            if source is not point:
                due = now + seconds
            elif now >= due:
                due = now + seconds
                if delta < 0 and not _invincible(effects):
                    damage -= int(delta)
                    hazard = point
        pulses[no] = point, due
    if damage:
        await _hazard(world, player, effects, hazard, damage, stamp)
    elif effects != state.effects:
        receipt = await state.commit(world, player, effects=effects, realtime=True, now=stamp)
        await combat.finish(world, player, receipt)
    if state.dead:
        if pid in flow.point_holds:
            flow.entities_dirty = True
        leave(flow, pid)
    else:
        flow.point_pulses[pid] = pulses


async def _hazard(world, player, effects, point, damage, stamp):
    """Use the authored object identity for non-monster damage and no kill credit."""
    from .revive import commit_damage
    from .tw_contracts import sync_event

    actor, state, number = player.actor, player.combat, player.actor.body.spaceno
    pools = state.shields.copy(), state.gp_shields.copy(), state.spent_gp.copy()
    remaining, _ = battle_effects.absorb_damage(
        effects, pools[0], damage, world.tw, stamp, number, battle=state.in_battle)
    hp = max(0, int(root(player, 'attr')['HP'] - remaining))
    if not hp:
        hp = state.protect_lethal(world.tw, effects, stamp, number)

    def hurt(data):
        data['attr']['HP'] = hp
        if not hp:
            if data.get('interactcom', {}).get('pick_up_id'):
                data['interactcom'].update(pick_up_id=b'', pick_up_no='')
            # DeadPage._init_ui:278–297 uses killer as a display name.
            # The stored non-monster branch projects player_name to that field.
            data['base']['dead_client_info'] = dict(
                is_monster=0, killer_id=point.actor.entity.wire_id,
                player_name=world.tw.get('components', point.key)['state_name'],
                hostnum=world.app.config.server_id)
            state.resolve_killer(world.tw, data['base'])

    if hp:
        # An environmental pulse alone must not start a combat/exit checkpoint cycle.
        receipt = await state.commit(world, player, effects=effects, edit=hurt, now=stamp,
                                     realtime=True, roots=('attr',), pools=pools)
    else:
        receipt = await commit_damage(world, player, stamp, effects, hurt, fatal=True, pools=pools)
        actor.sync(sync_event('Die'), combat.avatar_death())
    await combat.finish(world, player, receipt)


async def tick_locked(world, inst, player, now):
    flow, pid = inst.flow, eid(player)
    if not flow.point_actors or player.pending or world.dungeons.instance_for_player(player) is not inst:
        return
    for point in flow.point_actors.values():
        if not point.consumed and now >= point.expires:
            point.consumed = True
            flow.entities_dirty = True
    held = flow.point_holds.get(pid)
    if held and (held.consumed or player.combat.dead or not _near(world, player, held)):
        await _drop(world, flow, player)
    action = flow.point_actions.get(pid)
    if action:
        point = action.point
        wire = point.actor.entity.wire_id
        valid = (not point.consumed and player.view.epoch == action.epoch
                 and not player.combat.dead and not player.air.active
                 and (held is point or _visible(flow, player, wire) is point)
                 and _near(world, player, point))
        if valid and action.way:
            method = world.tw.get('com_initiative', action.way)
            if method.get('behit_interrupt') and root(player, 'attr')['HP'] < action.hp:
                valid = False
        if not valid:
            flow.point_actions.pop(pid)
            if action.method == _COLLECT:
                await deliver(player, _FINISH, 109306)
        elif now >= action.due:
            # Keep the reservation across any SQLite/network await.
            try:
                await _complete_locked(world, inst, player, action, now)
            finally:
                flow.point_actions.pop(pid, None)
    await _areas(world, flow, player, now)
