import math
import time
from contextlib import nullcontext

from generated import common_pb2 as pb
from hjyy.diagnostics import replay
from hjyy.services import actions, chapter, story_navigation, trades, xianyu_roof
from hjyy.services import p10_scene, p11_battlefield as pvp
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
                            await_confirmation=notify_self or await_confirmation)
        else:
            travel.interrupt('cancelled')
    if collection := getattr(player.view, 'collection', None):
        collection.observe(actor)
    if notify_self:
        session.log('protocol', event='local_relocation', scene=actor.body.spaceno,
                    position=xyz, yaw=yaw, source=source)


async def correct(player, reason, now, *, xyz=None, force=False):
    """SyncMainPlayer.on_sync_server_position:21 ignores updates during local movement."""
    travel = player.travel
    if not force and travel.record_rejection(player, reason, xyz, now) != 'correct':
        return False
    session, char = player.session, player.actor.body
    async with movement_delivery(session):
        await session.reply('on_transform_updated', list(char.position), char.yaw)
    travel.mark_correction_sent(now)
    session.app.counters['position_corrections'] += 1
    session.log('protocol', event='position_correction', reason=reason,
                scene=char.spaceno, position=char.position, yaw=char.yaw)
    return True


async def flush_pending_correction(player, now) -> bool:
    """Under the player lock, STOP and the watchdog consume the same pending reason."""
    if player.travel and (reason := player.travel.take_pending_correction(player, now)):
        return await correct(player, reason, now, force=True)
    return False


def _log_late_packet(player, kind):
    travel = player.travel
    fields = travel.tail_diagnostic(travel.received_at) if travel.received_at is not None else {}
    if kind == 'movie_tail':
        fields.update(repeated=travel.movie_stop is None, match=travel.tail_match,
                      generation=travel.sequence)
    player.session.log('protocol', event=kind + '_discarded',
                       scene=player.actor.body.spaceno, **fields)


async def move(session, msg):
    frame_time = getattr(session, 'frame_received_at', None)
    received_at = time.monotonic() if frame_time is None else frame_time
    world, char, info = session.app.world, session.char, msg.pos
    player = world.players.get(session.entity.guid) if world else None
    async with player.lock if player else nullcontext():
        now = time.monotonic()
        xyz = None
        prior_receipt = None
        flight = xianyu_roof.navigation(player) if player else None
        on_land = player.air.on_land if player else None
        try:
            if (session.state != 'IN_GAME' or char is None
                    or session.app.space.occupants.get(char.id) is not char
                    or world and (not player or player.session is not session
                                  or world.players.get(session.entity.guid) is not player
                                  or player.actor.body.id != char.id
                                  or player.actor.body is not char and not player.travel)):
                raise MoveError('wrong_session')
            if player:
                char = player.actor.body
                if frame_time is not None and frame_time < getattr(player, 'transfer_started', 0.0):
                    _log_late_packet(player, 'previous_scene')
                    return
                if player.pending and await world.visits.expire_locked(player):
                    return
                if player.travel:
                    prior_receipt = player.travel.received_at
                    player.travel.received_at = received_at
            xyz, yaw = read_move(session.entity, char, msg)
            if player and player.travel and player.air.mode(player, received_at) is Motion.CUTSCENE:
                # Q5759–6172: the animation moves the local model. It cannot
                # spend or earn travel credit, trigger a trap or move the actor.
                player.travel.limits.destination(xyz, yaw)
                return
            if player and not player.pending and (
                    player.combat.forbid_move or session.app.config.catalog_items and (
                        p10_scene.anchored(player) or pvp.forbid_move(world, player))):
                if player.travel:
                    player.travel.interrupt('combat_control')
                # Compare the same float32 representation the client received.
                wire = player.actor.transform().pos
                if xyz not in (char.position, (wire.x, wire.y, wire.z)) or info.speed:
                    raise MoveError('combat_control')
                return
            if player and player.travel:
                travel = player.travel
                if late := travel.discard_late_packet(player, info, xyz, received_at):
                    if late == 'relocation':
                        await travel.remind_relocation(player, now)
                    _log_late_packet(player, late)
                    return
                if flight and flight.motion:
                    if player.air.scripted is not flight:
                        raise MoveError('invalid_navigation_route', stage='expired_or_blocked')
                    if not info.HasField('pos'):
                        # Facing-only packets cannot publish or progress a private flight.
                        return
                    if not info.pos.HasField('y'):
                        raise MoveError('invalid_navigation_route', stage='missing_height')
                if player.pending and not info.HasField('pos'):
                    raise MoveError('awaiting_position')
                if player.pending and not info.dir.HasField('yaw'):
                    raise MoveError('arrival_direction')
                if (player.air.scripted and info.pos.HasField('y')
                        and player.air.scripted.sample(player, xyz, yaw, info.speed, received_at)):
                    return
                vertical_return = player.air.check(player, xyz, received_at)
                if (player.roof and info.pos.HasField('y')
                        and story_navigation.sample_locked(world, player, xyz, yaw, info.speed, received_at)):
                    return
                if player.roof and player.roof.anchor is not None and xyz != char.position:
                    player.roof = None
                xyz = player.travel.check(char.position, xyz, yaw, info.speed, now,
                                          arrival_yaw=char.yaw if player.pending else None,
                                          speed_limit=player.air.speed_limit,
                                          vertical_return=vertical_return, player=player,
                                          has_position=info.HasField('pos'), received_at=received_at)
                if player.air.qfly_landing and info.pos.HasField('y'):
                    xyz = player.air.qfly_landing.settle(player, xyz, received_at)
        except MoveError as exc:
            # Unidentified, speedless STOP samples may only be ignored
            # after failing the ordinary budget. Never consume a valid pose.
            if (str(exc) == 'distance_limit' and player and player.travel and player.travel.movie_stop
                    and player.travel.discard_movie_tail(player, info, received_at)):
                _log_late_packet(player, 'movie_tail')
                return
            detail = dict(exc.detail)
            if player and player.travel and xyz is not None:
                travel = player.travel
                mode = player.air.mode(player, received_at).name.lower()
                if travel.relocation:
                    mode = 'relocation'
                elif travel.roll or travel.skill:
                    mode = 'roll' if travel.roll else 'skill'
                elif exc.detail.get('riding'):
                    mode = 'riding'
                jump = p10_scene.root(player, 'jump')
                skill = travel.skill
                detail.update(travel.tail_diagnostic(received_at, xyz))
                if action := travel.roll or skill:
                    detail.update(action_start=action.origin, action_phase=action.phase(received_at),
                                  action_used=round(action.used, 6), action_cap=round(action.distance, 6),
                                  action_heading=action.heading, action_approach=action.approach)
                detail.update(mode=mode, origin=char.position, generation=travel.sequence,
                              water=bool(jump.get('InWater')), deep_water=bool(jump.get('InDeepWater')),
                              phase=player.air.phase if player.air.active else (
                                  'return' if skill and skill.outbound else mode),
                              received_ms=(round((received_at-prior_receipt)*1000, 3)
                                           if prior_receipt is not None else None),
                              accepted_ms=round((received_at-travel.updated)*1000, 3),
                              horizontal_used=round(travel.horizontal_used, 4),
                              vertical_used=round(travel.vertical_used, 4),
                              endpoint_error=skill.deviation(xyz) if skill else None,
                              queue_reason=travel.queue_reason,
                              horizontal=round(math.dist(char.position[::2], xyz[::2]), 6),
                              vertical=round(xyz[1] - char.position[1], 4),
                              elapsed_ms=round((now - travel.updated) * 1000),
                              remaining=round(travel.remaining, 4))
                detail.setdefault('horizontal_available', None)
                detail.setdefault('vertical_available', None)
                detail.setdefault('support_y', None)
                if player.air.active:
                    detail['height'] = round(xyz[1], 4)
                if str(exc) == 'distance_limit' and session.app.config.auto_chapter and now >= travel.correct_after:
                    detail.update(chapter.transit_diagnostic(player, xyz, now))
            if player:
                detail.update(position=xyz, on_land=on_land, jump_state=player.air.jump_state)
                detail.setdefault('stage', 'navigation' if flight else 'movement')
                if flight:
                    detail.update(nav=flight.nav, candidates=[r.edge.nav for r in flight.candidates],
                                  choice=(flight.path.edge.choice or 0) if flight.path else None,
                                  announced=flight.announced)
            if player and str(exc) not in ('wrong_session', 'wrong_entity'):
                player.roof = None
                if player.air.scripted:
                    player.air.scripted.cancel(player)
            session.app.counters['rejected_moves'] += 1
            session.log('protocol', event='rejected_move', reason=str(exc), **detail,
                        entity_match=msg.entityid == session.entity.wire_id,
                        has_guid=info.HasField('guid'), guid_match=info.guid == session.entity.guid,
                        eid_match=not info.HasField('eid') or info.eid == session.entity.wire_id,
                        components=[field.name for field, _ in info.ListFields()],
                        xz_size=len(info.posxz), xyz_size=len(info.posxyz))
            if (player and player.travel
                    and str(exc) not in ('wrong_session', 'wrong_entity', 'awaiting_position')):
                if (str(exc) == 'distance_limit' and player.roof_retry
                        and await story_navigation.recover_roof_locked(world, player, xyz, received_at)):
                    return
                await correct(player, str(exc), now, xyz=xyz)
            return
        previous = char.position
        char.position, char.yaw = xyz, yaw
        if player:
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
