import math
import time
from contextlib import nullcontext

from generated import common_pb2 as pb
from hjyy.services import actions, chat_gateway
from hjyy.services.movement import MoveError, movement_delivery
from hjyy.services.world import read_move
from hjyy.sync.snapshot import login_properties, owner_login_props

# This event is a local simulator convention only. The TW event ID is unverified.
LOCAL_TIME_EVENT = 900001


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
    await session.conn.send_batch(batch)
    state.sent(snapshot)
    session.transition('IN_GAME')
    if app.world:
        app.world.activate(player)


async def handle(session, name, args):
    if name in chat_gateway.CHAT_METHODS:
        await chat_gateway.handle(session, name, args)
        return
    if name in actions.NOTICES:
        await actions.notice(session, name, args)
        return
    if name == 'loading_completed':
        if not isinstance(args[0], dict):
            raise ValueError('Expected loading information')
        if session.app.world:
            player = session.app.world.players[session.entity.guid]
            async with player.lock:
                # A local load notification is only a chance to resend the
                # server pose. It never confirms the map or changes the timer.
                if (player.arrival_deadline and player.travel
                        and not player.travel.loading_hint_seen):
                    player.travel.loading_hint_seen = True
                    await correct(player, 'loaded_without_position', time.monotonic())
        return
    if name == 'space_force_enter_space':
        if session.app.world:
            player = session.app.world.players[session.entity.guid]
            async with player.lock:
                await session.app.world.visits.failed(player, 'client_load_failure')
        return
    if name == 'rpc_stop_run':
        if session.app.world:
            player = session.app.world.players[session.entity.guid]
            async with player.lock:
                if not player.pending:
                    player.actor.stop_run(time.monotonic())
        session.app.counters['run_stops'] += 1
        return
    stamp = args[0]
    if name == 'avatar_heart_bit':
        if type(stamp) is not int or stamp < 0:
            raise ValueError('Bad heartbeat')
        session.heartbeat('avatar')
    elif name == 'time_sync':
        if not isinstance(stamp, (float, int)) or not math.isfinite(stamp):
            raise ValueError('Bad time sync')
        session.app.counters['time_syncs'] += 1
        if session.is_simulator:
            await session.reply('client_sync', LOCAL_TIME_EVENT,
                                {'s': stamp, 't': time.time(), 'tz': -28800})
    else:
        raise ValueError('Missing avatar handler')


async def correct(player, reason, now):
    if not player.travel.should_correct(now):
        return
    session, char = player.session, player.actor.body
    async with movement_delivery(session):
        await session.reply('on_transform_updated', list(char.position), char.yaw)
    session.app.counters['position_corrections'] += 1
    session.log('protocol', event='position_correction', reason=reason,
                scene=char.spaceno, position=char.position, yaw=char.yaw)


async def move(session, msg):
    world, char, info = session.app.world, session.char, msg.pos
    player = world.players.get(session.entity.guid) if world else None
    async with player.lock if player else nullcontext():
        now = time.monotonic()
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
            xyz, yaw = read_move(session.entity, char, msg)
            if player and player.travel:
                if player.pending and not info.HasField('pos'):
                    raise MoveError('awaiting_position')
                if player.pending and not info.dir.HasField('yaw'):
                    raise MoveError('arrival_direction')
                player.air.check(player, xyz, now)
                player.travel.check(char.position, xyz, yaw, info.speed, now,
                                    arrival_yaw=char.yaw if player.pending else None)
        except MoveError as exc:
            session.app.counters['rejected_moves'] += 1
            session.log('protocol', event='rejected_move', reason=str(exc),
                        entity_match=msg.entityid == session.entity.wire_id,
                        has_guid=info.HasField('guid'), guid_match=info.guid == session.entity.guid,
                        eid_match=not info.HasField('eid') or info.eid == session.entity.wire_id,
                        components=[field.name for field, _ in info.ListFields()],
                        xz_size=len(info.posxz), xyz_size=len(info.posxyz))
            if (player and player.travel
                    and str(exc) not in ('wrong_session', 'wrong_entity', 'awaiting_position')):
                await correct(player, str(exc), now)
            return
        previous = char.position
        char.position, char.yaw = xyz, yaw
        if player:
            if player.pending:
                world.visits.landed(player)
                player.actor.stop_run(now, landing=True)
            actor = player.actor
            if info.HasField('speed'):
                actor.set_speed(info.speed, now)
            elif math.hypot(previous[0] - xyz[0], previous[2] - xyz[2]) > 0.001:
                # Android often omits speed. Preserve that distinction until a stop.
                actor.moved_without_speed(now)
            if info.pos.HasField('y') and player.air.observe(player, now):
                actions.settled(player)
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
