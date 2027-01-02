import math
import time
from contextlib import nullcontext

from generated import common_pb2 as pb
from hjyy.diagnostics import replay
from hjyy.services import actions, trades
from hjyy.services import p10_scene
from hjyy.services.movement import Motion, MoveError, movement_delivery
from hjyy.services.world import read_move
from hjyy.sync.snapshot import login_properties, owner_login_props


def initial_props(state, batch, char):
    x, y, z = char.position
    transform = pb.PositionInfo(guid=state.guid, pos=pb.Position(x=x, y=y, z=z),
                                dir=pb.Direction(yaw=char.yaw))
    return owner_login_props(state, batch, char, transform)


async def enter(session, char):
    app = session.app
    account = session.entity
    avatar = app.entity('PlayerAvatar', char.id)
    # Reserve before the first await so a second login cannot claim this role.
    session.transition('ENTERING_WORLD')
    session.char = char
    session.entity = avatar
    app.space.occupants[char.id] = char
    if app.world:
        try:
            player, snapshot, props = await app.world.prepare(session, char, avatar)
        except ValueError as exc:
            app.gaps.error(exc, session)
            raise
        state = player.actor.properties
    else:
        state = login_properties(char, avatar.guid, app.config.server_id)
        owner = state.join(session.session_id, 1, avatar.guid)
        snapshot = state.prepare(owner)
        props = initial_props(state, snapshot, char)
    batch = [account.destroy(), avatar.create(props), avatar.rpc('become_player'),
             avatar.rpc('on_teleport_in', char.spaceno, app.codec.wire(app.space.id),
                        list(char.position), char.yaw)]
    if app.config.auto_chapter:
        plans = replay.check_avatar(batch[1][1], owner_plans=snapshot.snapshot['jingmai_data'])
    await session.conn.send_batch(batch)
    state.sent(snapshot)
    session.transition('IN_GAME')
    if app.config.auto_chapter:
        session.log('protocol', event='avatar_snapshot', empty_plans=plans)
    if app.world:
        app.world.activate(player)
        if app.config.catalog_items:
            from .avatar_members import imp_p10_inventory, imp_p10_shenbing
            from .avatar_members import imp_p12_growth_trade, imp_p12_festival
            from .avatar_members import imp_b1_bag_daily, imp_b1_skills_wuxue
            from .avatar_members import imp_b3_collect_look, imp_b3_jianghu_story
            await trades.confirm_snapshot(session, state.entity_id, snapshot.revision)
            await imp_p10_inventory.confirm_snapshot(session, state.entity_id, snapshot.revision)
            await imp_p10_shenbing.confirm_snapshot(session, state.entity_id, snapshot.revision)
            await imp_p12_growth_trade.confirm_snapshot(session, state.entity_id, snapshot.revision)
            await imp_p12_festival.confirm_snapshot(session, state.entity_id, snapshot.revision)
            await imp_b1_skills_wuxue.confirm_snapshot(session, state.entity_id, snapshot.revision)
            await imp_b1_bag_daily.confirm_snapshot(session, state.entity_id, snapshot.revision)
            await imp_b3_collect_look.confirm_snapshot(session, state.entity_id, snapshot.revision)
            await imp_b3_jianghu_story.confirm_snapshot(session, state.entity_id, snapshot.revision)
            await app.world.festivals.on_relogin(player)
            # The role is now active; surviving instances can restore their
            # return panel and flow snapshot using this new session's lock.
            await app.world.dungeons.on_relogin(player)


async def apply_local_pose_locked(world, player, xyz, yaw, now, *, source,
                                  notify_self=False, reset_travel=True, await_confirmation=True):
    """Commit an authoritative same-scene pose under the owner's lock.

    SyncMainPlayer.on_sync_server_position and SyncRevive use different
    deliveries. Passengers already have a driver, so no implicit owner RPC.
    """
    from hjyy.services import qinggong

    if not player.lock.locked() or player.pending:
        raise MoveError('awaiting_arrival')
    actor, session = player.actor, player.session
    travel = getattr(player, 'travel', None)
    xyz = tuple(xyz)
    if travel:
        travel.limits.destination(xyz, yaw)
    before = actor.body.position
    sent_at = time.monotonic()
    if notify_self:
        async with movement_delivery(session, reversible=True):
            await session.reply('on_transform_updated', list(xyz), float(yaw))
        if world.players.get(actor.guid) is not player or session.state != 'IN_GAME':
            raise MoveError('expired_player')
    if travel and getattr(player, 'air', None):
        await qinggong.cancel_flight_locked(world, player, realtime=True, relocating=True, now=now)
        player.air.on_land = True
    actor.activity.finish(cancelled=True)
    actor.body.position, actor.body.yaw = xyz, float(yaw)
    actor.stop_run(now, landing=True)
    if travel:
        if reset_travel:
            travel.relocate(now, source=before, anchor=xyz,
                            await_confirmation=notify_self or await_confirmation,
                            sent_at=sent_at)
        else:
            travel.interrupt('cancelled')
        travel.tutorial_recovery = None
    if collection := getattr(player.view, 'collection', None):
        collection.observe(actor)
    if notify_self:
        session.log('protocol', event='local_relocation', scene=actor.body.spaceno,
                    position=xyz, yaw=yaw, source=source)


def _log_late_packet(player, kind):
    player.session.log('protocol', event=kind + '_discarded',
                       scene=player.actor.body.spaceno)


async def move(session, msg):
    frame_time = getattr(session, 'frame_received_at', None)
    received_at = time.monotonic() if frame_time is None else frame_time
    world, char, info = session.app.world, session.char, msg.pos
    player = world.players.get(session.entity.guid) if world else None
    async with player.lock if player else nullcontext():
        now = time.monotonic()
        try:
            if (session.state != 'IN_GAME' or char is None
                    or session.app.space.occupants.get(char.id) is not char
                    or world and (not player or player.session is not session
                                  or world.players.get(session.entity.guid) is not player
                                  or player.actor.body.id != char.id)):
                raise MoveError('wrong_session')
            if player:
                char = player.actor.body
                if (frame_time is not None and getattr(player, 'transfer_started', 0.0)
                        and frame_time < player.transfer_started):
                    _log_late_packet(player, 'previous_scene')
                    return
                if player.pending and await world.visits.expire_locked(player):
                    return
                if player.travel:
                    player.travel.received_at = received_at
            xyz, yaw = read_move(session.entity, char, msg)
            if player and player.travel:
                travel = player.travel
                if player.air.mode(player, received_at) is Motion.CUTSCENE:
                    # Cutscene poses are local animation samples: keep them finite,
                    # never move the actor or trigger scene traps with them.
                    travel.limits.destination(xyz, yaw)
                    return
                if (player.pending and not player.retained_transfer and info.HasField('pos')
                        and travel.transfer_source is not None):
                    source_xyz = travel.transfer_source
                    dist_source = math.dist(xyz, source_xyz)
                    dist_anchor = math.dist(xyz, char.position)
                    burst = getattr(travel.limits, 'burst', 10.) or 10.
                    radius = max(2.0, min(burst, math.dist(source_xyz, char.position) / 4))
                    if dist_source <= radius and dist_source < dist_anchor and dist_anchor > 1.0:
                        _log_late_packet(player, 'previous_scene')
                        return
                if not player.pending:
                    if (travel.relocation_sent_at and frame_time is not None
                            and frame_time < travel.relocation_sent_at):
                        _log_late_packet(player, 'relocation')
                        return
                    if info.HasField('pos') and travel.stale_relocation(player, xyz, now):
                        _log_late_packet(player, 'relocation')
                        return
                if player.pending and not info.HasField('pos'):
                    return
                xyz = travel.check(char.position, xyz, yaw, info.speed, now, player=player)
            else:
                # Non-world sessions still enforce finite world bounds below via read_move.
                if any(not math.isfinite(n) for n in (*xyz, yaw)) or abs(yaw) > math.tau:
                    raise MoveError('invalid_destination')
        except MoveError as exc:
            session.app.counters['rejected_moves'] += 1
            session.log('protocol', event='rejected_move', reason=str(exc),
                        entity_match=msg.entityid == session.entity.wire_id)
            return
        previous = char.position
        char.position, char.yaw = xyz, yaw
        if player:
            if (player.travel is not None and player.travel.tutorial_recovery is not None
                    and player.air.on_land and not player.air.active and not player.air.nav_airborne):
                rec = player.travel.tutorial_recovery
                target = rec[1] if isinstance(rec, tuple) and len(rec) >= 2 else None
                if isinstance(target, (tuple, list)) and len(target) == 3 \
                        and math.dist(xyz, target) > 1.0:
                    player.travel.tutorial_recovery = None
            if session.app.config.catalog_items:
                p10_scene.observe(world, player, now)
            arriving = player.pending
            if arriving and not await world.visits.confirm_arrival_locked(player, now):
                return
            actor = player.actor
            if player.view.collection:
                player.view.collection.observe(actor)
            if info.HasField('speed'):
                actor.set_speed(info.speed, now)
            elif math.hypot(previous[0] - xyz[0], previous[2] - xyz[2]) > 0.001:
                # Android often omits speed. Preserve that distinction until a stop.
                actor.moved_without_speed(now)
            if info.pos.HasField('y') and player.air.observe(player, received_at):
                actions.settled(player)
            if session.app.config.catalog_items and info.HasField('pos'):
                await world.visits.position_triggers_locked(player, now, arriving=arriving)
    if msg.pos.HasField('stamp'):
        session.last_move_stamp = msg.pos.stamp
    session.app.counters['moves'] += 1
    session.move_count += 1
    if player and player.travel:
        session.log('protocol', event='checked_position', scene=char.spaceno, count=session.move_count,
                    position=char.position, yaw=char.yaw,
                    speed=info.speed if info.HasField('speed') else None)
    if session.move_count & (session.move_count - 1) == 0:
        session.log('protocol', event='accepted_move', count=session.move_count,
                    has_guid=msg.pos.HasField('guid'), has_position=msg.pos.HasField('pos'),
                    has_direction=msg.pos.HasField('dir'),
                    speed=msg.pos.speed if msg.pos.HasField('speed') else None)
