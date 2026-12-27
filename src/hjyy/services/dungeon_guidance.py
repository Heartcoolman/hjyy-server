"""Build client bot orders from the current private encounter, TW 63.1.1.79.

bot_inst_service:86–100 reads the quest arrow. That marker may lie outside
every remaining trap. state_navigate:37–102 exposes start_navigate, a UI
button action (not a trap press), and an NPC action by placement id.
state_kill_monster:28–38,86–113 and state_yesu_kill_monster:27–38,84–101
pass wire IDs and template numbers to imp_ai.ai_start_combat_local:29–42.
"""
from dataclasses import dataclass
import math

from . import world_traps
from .dungeon_interactions import at_npc


@dataclass(frozen=True, slots=True)
class Order:
    state: str
    method: str
    args: dict
    position: tuple
    key: tuple


def _navigate(pos, radius=0., state='navigate'):
    pos = tuple(map(float, pos))
    return Order(state, 'start_navigate', dict(pos=list(pos), radius=float(radius), cid=0),
                 pos, (state, 'start_navigate', pos, radius))


def _npc(world, player, scene, row, *, exit_room=False):
    if not row:
        return
    state = 'yesu_huihe' if exit_room else 'navigate'
    pos, serial = row['position'], row['serial_id']
    # npc_manager:21,342–349. get_npc_by_no in try_interact_npc requires
    # a local entity. Do not race the view's initial creation packet.
    radius = world.tw.get('npcs', row['npc_no']).get('interaction_distance', 2)
    if (player and math.dist(player.actor.body.position, pos) <= radius
            and at_npc(world, player, row, 201 if exit_room else 200)):
        return Order(state, 'try_interact_npc', dict(npc_sid=serial, spaceno=scene, cid=0),
                     pos, (state, 'try_interact_npc', scene, serial))
    return _navigate(pos, radius, state)


def _fight(inst, player, serials, origin, *, child=False, approach_only=False):
    actors = []
    for serial in sorted(serials):
        actor = inst.by_serial.get(serial)
        if (actor and serial not in inst.flow.killed and not actor.body.retired
                and actor.body.died is None and actor.body.attrs['HP'] > 0
                and actor.body.point.template.get('is_able_choosed') != 0):
            actors.append(actor)
    if not actors:
        return
    target = min(actors, key=lambda a: math.dist(origin, a.body.position))
    if approach_only:
        # Until the entry event fires, do not call in another group beyond
        # the next fight, even when both waves have already been streamed.
        actors = [target]
    visible = player.view.members if player else {}
    group = [a for a in actors if a.guid in visible and visible[a.guid].actor is a]
    if not any(a is target for a in group):
        # A distant release will enter view on the way. Never give local
        # combat an ID which has not yet been created on this connection.
        return _navigate(target.body.point.location.position)
    state = 'yesu_kill_monsters' if child else 'kill_monsters'
    ids = [a.entity.wire_id for a in group]
    pos = tuple(map(float, target.body.position))
    args = dict(ID=ids, No=sorted({a.template for a in group}), last_navi_point=list(pos), cid=0)
    return Order(state, 'start_kill_monsters', args, pos, (state, tuple(ids)))


def _trap(flow, inst, player, serial, nav, origin):
    row = flow.traps[serial]
    pos = row['position']
    if player and world_traps.inside(row, origin):
        if row.get('type') == world_traps.TRIGGER:
            scope = (flow.scene, inst.space_id)
            prompts = world_traps.memory_for(player.session).prompts
            token = next((k for k, value in prompts.items() if value == (scope, serial)), None)
            if token:
                # The client starts its own progress UI and submits the real
                # token at the end. A navigation order cannot finish a trap.
                return Order('navigate', 'try_trigger_trap', dict(cid=0), pos,
                             ('try_trigger_trap', token))
        return
    # Preserve a real fly destination. At the edge of the navigation radius
    # the character may still be outside the trigger (R6, 00:49:16). Finish
    # with the client's zero-radius default, aimed at the actual trap.
    if nav and world_traps.inside(row, nav) and math.dist(origin, nav) > 2:
        return _navigate(nav, 2.)
    return _navigate(pos)


def _advances(flow, event):
    """Ignore a portal or ambient dialogue that cannot advance a stage."""
    from .dungeon_flow import (DETECT_GAMEPLAY, INTER_PUT, MONSTER_GAMEPLAY,
                               OPEN_GAMEPLAY, OVER, TRAP_CHECK, WAIT_KILL)
    pending, seen = [event], set()
    while pending:
        number = pending.pop()
        if number in seen or number in flow.fired:
            continue
        seen.add(number)
        row = flow.events.get(number, {})
        if (row.get('No') in (INTER_PUT, WAIT_KILL, TRAP_CHECK, MONSTER_GAMEPLAY,
                               OPEN_GAMEPLAY, DETECT_GAMEPLAY, OVER)
                or row.get('is_quest_updated') or row.get('trap_no_created')
                or row.get('monster_id_released')):
            return True
        pending.extend(row.get('next_event', ()))
    return False


def order(world, inst, player=None):
    """One current objective. None means wait for the next authoritative event."""
    flow = inst.flow
    if not flow or flow.ended or flow.ready_for_clear():
        return
    pid = player.session.entity.wire_id if player else None
    origin = player.actor.body.position if player else inst.entrance
    scene = player.actor.body.spaceno if player else inst.spaceno
    if scene != inst.spaceno:
        if scene != flow.room_scene(pid):
            return
        room = flow.room_for(pid)
        if room in flow.room_exits:
            return _npc(world, player, scene, flow.room_exits[room][0], exit_room=True)
        return _fight(inst, player, flow.room_targets[room], origin, child=True)
    if flow.gameplay_checks:
        if not flow.room_for(pid):
            return _npc(world, player, scene, flow.room_chooser())
        return

    # Prioritize the exact armed kill set, not a future stage's preloaded
    # monster or a surviving optional mob from a completed partial count.
    checks = (*flow.armed.values(), *flow.monster_checks.values())
    watched = {s for row in checks for s in row.get('monsters_id_detected', ())}
    if watched:
        return _fight(inst, player, watched, origin)

    quest = flow.quests.get(flow.quest, {})
    nav = flow.navipoints.get(quest.get('corresponding_quest_navipoint'), {}).get('position')
    waiting = {s for row in flow.trap_checks.values() for s in row.get('check_trap_id', ())}
    for point in sorted(flow.interactive - flow.used_points):
        row = flow.interact_points[point]
        if flow.point_event(world, point) is not None:
            # InteractComEntity has a separate client button, not the simple
            # trap UI. The server may guide to it but cannot click it.
            return _navigate(row['position'])

    active = {s for s in flow._active_trap_serials()
              if s not in flow.deleted_traps and flow.traps[s].get('type') in (None, 0, 1)
              and (s in waiting or flow.traps[s].get('trigger_event') not in flow.fired)}
    required = active & (waiting | set(quest.get('trap_id', ())))
    if not required:
        # Some waves arm their WAIT_KILL only after a particular monster
        # enters combat. Use its published entity, not its event number.
        starts = {s for s in flow.released if (event := flow.monsters.get(s, {}).get(
            'jinzhan_chufa_event')) and event not in flow.fired}
        attack = _fight(inst, player, starts, nav or origin, approach_only=True)
        if attack:
            return attack
        # Waiting for an authored successor is intentional. Do not route
        # backwards during a channel, a cutscene or the next wave's delay.
        if (flow.triggered_traps or flow.killed) and any(
                _advances(flow, n) for _, _, n in flow.scheduled):
            return
        active = {s for s in active if _advances(flow, flow.traps[s].get('trigger_event'))}
        # Several optional callbacks can stay active indefinitely. Prefer
        # a newly unlocked set to buttons left behind by a previous quest.
        for number in reversed(flow.fired_order):
            required = active.intersection(flow.events[number].get('trap_no_created', ()))
            if required:
                break
    if required or active:
        serial = min(required or active,
                     key=lambda s: (math.dist(origin, flow.traps[s]['position']), s))
        return _trap(flow, inst, player, serial, nav, origin)
    if nav and not set(quest.get('trap_id', ())).intersection(flow.triggered_traps):
        return _navigate(nav, 2.)
