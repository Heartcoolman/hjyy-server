from generated import common_pb2 as pb
from hjyy.entities import account, player_avatar
from hjyy.protocol import rpc_router
from hjyy.protocol.methods import GAME_SERVICE, GATE_CLIENT, GATE_SERVICE, parse
from hjyy.protocol.prop_codec import LIST, decode_args, encode_args
from hjyy.protocol.rpc_index import lookup
from hjyy.transport.framing import PASSTHROUGH, unpack_inner


def _previous_account_heartbeat(msg):
    # Account.upload_heart_bit:247 has no arguments. Do not interpret arbitrary
    # properties or an alternative payload as an empty call to a retired entity.
    if (lookup(msg.method.index) != 'account_heart_bit'
            or (msg.method.HasField('md5') and msg.method.md5 != b'account_heart_bit')
            or msg.sbson or msg.param not in (pb.PropItem(), pb.PropItem(oper=LIST), encode_args(()))):
        return False
    # Proto2 exposes an unknown enum as the default client direction.
    known = pb.AreaMessage()
    known.CopyFrom(msg)
    known.DiscardUnknownFields()
    return known == msg


async def dispatch(session, method, payload):
    # Only the first frame after player_login can qualify, even if malformed.
    previous, session.previous_account = session.previous_account, None
    if method != PASSTHROUGH:
        if method in (0, 1, 2):
            raise ValueError('Repeated handshake')
        if (method == GATE_SERVICE['traceroute'] and session.state == 'IN_GAME'
                and session.app.config.catalog_items):
            # IGateClient[15] is an in-band timing echo, not a network probe.
            trace = parse(pb.TraceRoute, payload)
            if trace.HasField('sclient'):
                echo = pb.TraceRoute(sclient=trace.sclient)
                await session.conn.send(GATE_CLIENT['traceroute'], echo.SerializeToString())
                session.log('protocol', event='timing_echo')
            return
        session.unknown('gate', method, len(payload))
        return
    idx, body = unpack_inner(payload, session.app.config.max_frame)
    if idx == GAME_SERVICE['update_pos_info']:
        await player_avatar.move(session, parse(pb.ForwardPosInfo, body))
        return
    if idx != GAME_SERVICE['entity_method']:
        session.unknown('game', idx, len(body))
        return
    msg = parse(pb.AreaMessage, body)
    index = msg.method.index
    inbound = msg.type == pb.AreaMessage.MT_CLIENT_GAME
    if not inbound or not session.entity.matches(msg):
        if session.state == 'IN_GAME':
            matched = (previous is not None and previous.kind == 'Account'
                       and msg.id == previous.wire_id
                       and (not msg.HasField('guid') or msg.guid == previous.guid))
            if inbound and matched and _previous_account_heartbeat(msg):
                session.log('protocol', event='discard_previous_account_heartbeat',
                            rpc_index=index, previous_account_match=True)
                return
            session.log('protocol', event='reject_rpc_target' if inbound else 'reject_rpc_direction',
                        rpc_index=index, previous_account_match=matched)
        raise ValueError('Wrong RPC direction or target')
    # Match unknown_rpc diagnostics without recording the argument values,
    # client-supplied names, or anything from the account login exchange.
    if session.state == 'IN_GAME':
        session.rpc_shape.update(rpc_index=index, payload_size=len(body))
    members = session.app.avatar_members.current
    name = rpc_router.resolve(session.entity.kind, session.state, index, members=members)
    member = members.by_name.get(name)
    args, kwargs = decode_args(msg.param)
    if session.rpc_shape:
        session.rpc_shape.update(rpc_name=name or lookup(index),
                                 arguments=[type(arg).__name__ for arg in args[:32]],
                                 positional_count=len(args), keyword_count=len(kwargs),
                                 has_callback_id='callback_id' in kwargs)
    if not name or member and not member.enabled(world=session.app.world is not None,
                                                  travel=session.app.config.travel_checks,
                                                  simulator=session.is_simulator,
                                                  catalog=session.app.config.catalog_items):
        session.unknown('entity', index, len(body), name or lookup(index), args, kwargs)
        return
    # SkillService:486 and SelectTargetService:301,313 use avatar.rpc_helper
    # without a callback. NetCallHelper:12,15,33-38 still appends its
    # initial or reset marker. Never discard unrelated keyword arguments.
    if (name in ('combat_skill_start_cd', 'combat_change_target', 'weather_get_all_spaces_data')
            and type(kwargs.get('callback_id')) is int
            and kwargs['callback_id'] in (1, -1)):
        del kwargs['callback_id']
    if (not member and kwargs) or (msg.method.md5 and msg.method.md5 != name.encode()):
        raise ValueError('Unexpected RPC signature')
    try:
        rpc_router.validate_arity(name, args, members=members)
        keys = member.match_keywords(len(args), kwargs) if member else ()
    except ValueError:
        # Only enabled, correctly addressed reads with a known negative
        # reply may complete here. Never dispatch a malformed signature.
        from hjyy.entities.avatar_members import imp_local_queries
        from hjyy.services import chat_social
        if name in imp_local_queries.QUERY_FAILURES:
            return await imp_local_queries.reject_query(session, name)
        if name in chat_social.PROFILE_KEYS:
            return await chat_social.reject_profile(session, name, kwargs.get('callback_id'),
                                                    'invalid_request')
        raise
    session.log('protocol', event='receive', rpc_name=name, payload_size=len(body))
    if name == 'space_sync_not_download':
        # Missing resources can cancel a pending visit. Never start a download.
        missing, = args
        if not isinstance(missing, list) or any(type(n) is not int for n in missing):
            raise ValueError('Expected map number list')
        world = session.app.world
        player = world.players.get(session.entity.guid) if world else None
        current = player.actor.body.spaceno if player else session.app.space.number
        unavailable = missing
        if world and session.app.config.travel_checks:
            # Net.update_invalid_world sends map batch numbers, not scene IDs.
            # The original simulator fixtures only have a scene ID.
            batches = frozenset(missing)
            scenes = (world.tw.rows['scene_info'] if world.app.config.catalog_items
                      else world.tables.rows['scenes'])
            unavailable = frozenset(no for no, scene in scenes.items() if scene.get('map_no', no) in batches)
            session.missing_maps = unavailable
        session.log('protocol', event='map_resources', missing_count=len(missing),
                    current_map_missing=current in unavailable)
        if current in unavailable:
            session.app.gaps.record('resource', 'current_map', 'missing', session=session)
            if player and player.travel:
                async with player.lock:
                    if player.actor.body.spaceno == current:
                        await world.visits.failed(player, 'missing_resource')
        return
    if member:
        if keys:
            args.extend(kwargs[key] for key in keys)
        await member.handler(session, name, args)
    else:
        await account.handle(session, name, args)
