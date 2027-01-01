"""TW skill_helper, imp_combat and main_player revival RPCs."""
from contextlib import AsyncExitStack
import time
from time import perf_counter

from hjyy.services import assassination, battle_fields, battle_hits
from hjyy.services.combat import finish, observe, participants, valid_party, visible, visible_dead_ally
from hjyy.services.revive import revive
from hjyy.services.tables import TableError
from .registry import Method


def _participants(world, player, name, args):
    """A multi-target heal or friendly buff locks all owners before rechecking."""
    cast = player.combat.cast
    if name != 'combat_hit' or cast is None:
        return (player,)
    data = args[1] if len(args) > 1 else None
    if type(data) is not list or len(data) != 6 or type(data[4]) is not list:
        return (player,)
    return hit_participants(world, player, data[4])


def hit_participants(world, player, targets):
    """Both hit envelopes resolve the same avatar and escrow owners before locking."""
    if player.combat.cast is None:
        return (player,)
    row = player.combat.cast.row
    owners = {player.actor.guid: player}
    requested = {entry[-1] for entry in targets
                 if type(entry) is list and entry and type(entry[-1]) is bytes}
    # Only avatars have character locks. Do not rebuild the full scene
    # candidate list once per monster just to discover its entity kind.
    for member in player.view.members.values():
        entity = member.actor.entity
        if entity.kind != 'Avatar' or entity.wire_id not in requested:
            continue
        target = visible(world, player, entity.wire_id)
        if target is None and row.get('target_type') == 3:
            target = visible_dead_ally(world, player, entity.wire_id)
        if target is None or target is player.actor:
            continue
        owner = world.players.get(target.guid)
        if owner is None:
            continue
        if row.get('type') == 6 or valid_party(player, target, row):
            owners[owner.actor.guid] = owner
            # Freeze every possible escrow participant before taking any
            # lock. The actual verdict still requires a valid, live order.
            order = assassination.active_order(world, player) or assassination.active_order(world, owner)
            if order and order.fighting and (order.target is player or order.target is owner):
                owners[order.issuer.actor.guid] = order.issuer
    return tuple(owners.values())


def _rejected_cue(session, state, name, args, reason):
    """Diagnose cue timing and optional targets without storing payloads or entity IDs."""
    if name not in ('combat_skill_begin', 'combat_hit', 'combat_magic_field', 'rpc_combat_skill_end',
                    'combat_skill_start_cd', 'combat_change_target'):
        return
    cast = state.cast
    details = dict(active=bool(cast), pending=bool(state.pending_cd))
    if cast:
        details['skill'] = cast.row['id']
    data = args[int(name == 'combat_hit')]
    if type(data) is list:
        details['arity'] = len(data)
        details['types'] = [type(v).__name__ for v in data[:15]]
        if name == 'combat_skill_begin' and len(data) == 13 and type(data[8]) is int:
            details['requested_skill'] = data[8]
        if name == 'rpc_combat_skill_end' and len(data) == 3 and cast:
            details.update(same_skill=data[0] in (cast.main, cast.row['id'], state.started_skill),
                           same_sequence=data[2] == cast.tid + 1)
        if name in ('combat_hit', 'combat_magic_field'):
            slot = 5 if name == 'combat_hit' else 8
            if len(data) > slot:
                details['empty_selection'] = not data[slot]
    else:
        details['types'] = [type(data).__name__]
    session.log('protocol', event='combat_cue_rejected', rpc_name=name, reason=reason, **details)


async def combat(session, name, args):
    received_at = getattr(session, 'frame_received_at', None)
    if received_at is None:
        received_at = time.monotonic()
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    started = perf_counter()
    async with AsyncExitStack() as locks:
        locked = await locks.enter_async_context(participants(_participants(world, player, name, args)))
        if (any(world.players.get(owner.actor.guid) is not owner
                or owner.session.state != 'IN_GAME' or owner.pending for owner in locked.values())
                or any(locked.get(p.actor.guid) is not p for p in _participants(world, player, name, args))):
            return
        locks.enter_context(observe(session, name, started))
        now, state = time.time(), player.combat
        reason = None
        try:
            if name == 'combat_skill_start_cd':
                reason = state.start_cd(args[0], now)
            elif name == 'rpc_combat_skill_end':
                reason = state.end(player, args[0], now, received_at=received_at)
            elif name == 'rpc_report_manual_combat':
                # Boolean RPC values use PropValue.ivalue on this wire.
                flag, = args
                if type(flag) is not int or flag not in (0, 1) or flag and state.dead:
                    reason = 'invalid_manual_mode'
                else:
                    receipt = await state.commit(world, player, realtime=True, manual=bool(flag))
                    await finish(world, player, receipt)
            elif name == 'combat_change_target':
                target, = args
                selected = visible(world, player, target, selection=True) if target and not state.dead else None
                if type(target) is not bytes or (target and selected is None):
                    reason = 'invalid_target'
                elif selected is not None and selected.entity.kind in ('Npc', 'BattleNpc'):
                    # SelectTargetService._show_select:313 also runs for dialogue.
                    # Only chat_with_npc_begin may actually open that dialogue.
                    session.log('protocol', event='npc_selected', template=selected.template,
                                scene=player.actor.body.spaceno)
                else:
                    receipt = await state.commit(world, player, realtime=True, target=target)
                    await finish(world, player, receipt)
            elif name == 'combat_magic_field':
                reason = battle_fields.create(world, player, args[0], now)
                if not reason:
                    await finish(world, player)
            elif name == 'combat_hit':
                reason = await battle_hits.report(world, player, args, now)
            elif name.startswith('revive_'):
                reason = await revive(world, player, name, now)
            else:
                reason = await state.begin(world, player, args[0], now, received_at=received_at)
            if not reason and name in ('combat_skill_start_cd', 'rpc_combat_skill_end'):
                receipt = await state.commit(world, player, realtime=True, now=now)
                await finish(world, player, receipt)
        except TableError as exc:
            reason = exc.reason
        if name == 'combat_skill_begin':
            if reason == 'cooldown':
                await session.reply('rpc_combat_skill_begin_report_in_cd', dict(skill_id=args[0][8], ts=now))
            elif reason:
                await session.reply('rpc_combat_skill_begin_error', {})
            else:
                if state.cast.row.get('mode') == 'drop' and state.cast.main != args[0][8]:
                    player.air.confirm_drop()
                session.log('protocol', event='skill_begin', skill=args[0][8], effects=sorted(state.effects))
        if reason:
            _rejected_cue(session, state, name, args, reason)
            session.app.gaps.record('combat', name, reason, session=session)


ROUTES = {
    'combat_skill_begin': Method(combat, (1,), 'catalog'),
    'combat_skill_start_cd': Method(combat, (0,), 'catalog', ('skill_id',)),
    'rpc_combat_skill_end': Method(combat, (1,), 'catalog'),
    'rpc_report_manual_combat': Method(combat, (1,), 'catalog'),
    'combat_change_target': Method(combat, (1,), 'catalog'),
    'combat_hit': Method(combat, (3,), 'catalog'),
    'combat_magic_field': Method(combat, (1,), 'catalog'),
    'revive_inplace': Method(combat, (0,), 'catalog'),
    'revive_nearest_place': Method(combat, (0,), 'catalog'),
}
