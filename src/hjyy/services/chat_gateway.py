"""Chat routing within the current local World. No out-of-band connections."""
import asyncio
from hashlib import sha256
import sqlite3
import time
from uuid import uuid4

from hjyy.sync.schema import View
from hjyy.sync.store import Conflict
from . import chat_social, guild_chat
from .chat_contract import CHANNELS, MEMBER_CHANNELS, MEMBER_ERRORS, SEND_ERRORS, SEND_MESSAGE
from .chat import TariffRejected, debit_world_chat, roster, _text


CHAT_METHODS = {
    'chat_send_message': 1,
    'chat_get_personal_chat_history': 2,
    'chat_dec_personal_unread_num': 2,
}
LOCAL_CHAT_EVENT = 900003  # Python simulator only.
DELIVERY_TIMEOUT = 2.0


def _request_id(data):
    """Only simulator requests have a defined retry key. Never use the UI's ID."""
    if not isinstance(data, dict) or 'request_id' not in data:
        return None
    key = data['request_id']
    if type(key) is int and 0 <= key < 2**63:
        return key
    if type(key) is bytes and 0 < len(key) <= 64:
        key = key.decode('utf8')
    if (type(key) is str and 0 < len(key) <= 64 and key.isprintable()
            and key.strip() and len(key.encode('utf8')) <= 64):
        return key
    raise ValueError('invalid_request')


async def _local_reply(session, name, *args):
    if not session.is_simulator:
        return
    try:
        async with asyncio.timeout(DELIVERY_TIMEOUT):
            await session.reply(name, *args)
    except (OSError, EOFError):
        session.app.counters['chat_delivery_failed'] += 1


async def _feedback(session, status, **fields):
    if status != 'ok':
        session.log('protocol', event='chat_rejected', reason=status)
    await _local_reply(session, 'client_sync', LOCAL_CHAT_EVENT, dict(status=status, **fields))


async def _reject_send(session, status, request):
    await _feedback(session, status)
    if session.is_simulator or not session.app.world.chat.persistent or not isinstance(request, dict):
        return
    code = SEND_ERRORS.get(status)
    if status == 'no_membership':
        channel = _text(request.get('c', request.get('channel')))
        code = MEMBER_ERRORS.get(channel, code)
    if request.get('c', request.get('channel')) in (b'personal', 'personal'):
        if status == 'level_required':
            code = session.app.world.tw.get('friends', 1)['stranger_send_message_lv_limit_error_code']
        elif status == 'invalid_target':
            try:
                if session.app.codec.parse(request.get('to_pid')) == session.char.id:
                    code = 116118
            except ValueError:
                pass
    if code:
        await session.reply('chat_do_event', dict(event=SEND_MESSAGE, errcode=code, data={}))


async def _personal(session, peers, name, args):
    """Compatibility for a simulator world without persistent social data."""
    if not session.is_simulator:
        return
    codec, chat = session.app.codec, session.app.world.chat
    try:
        target = codec.parse(args[0])
    except ValueError:
        return await _feedback(session, 'invalid_target')
    if target == session.char.id:
        return await _feedback(session, 'invalid_target')
    value = args[1]
    history = name == 'chat_get_personal_chat_history'
    if type(value) is not int or not 0 <= value < 2**63:
        return await _feedback(session, 'invalid_page' if history else 'invalid_count')
    if history:
        data = chat.history_payload(peers, session.session_id, target, codec, page=value)
        await _local_reply(session, 'chat_do_event', dict(event=1, errcode=0, data=data))
    else:
        remaining = chat.read(peers, session.session_id, target, value)
        await _feedback(session, 'ok', to_pid=codec.wire(target), unread=remaining)


def _forces(db, host, pair=None):
    sql = """SELECT m.pid,g.gid_force FROM guild_members m JOIN guilds g ON g.gid=m.gid
             WHERE g.hostnum=? AND g.gid_force>0"""
    if pair:
        return dict(db.execute(sql + ' AND m.pid IN (?,?)', (host, *pair)))
    return dict(db.execute(sql, (host,)))


def _scope(world, player, channel, forces):
    """Server-owned group key. Resolve again at delivery to prevent stale sends."""
    from . import p8_jieyi, p11_battlefield as battlefield
    if not player or player.pending:
        return None
    pid, wire = player.session.char.id, player.actor.entity.wire_id
    if channel == 'team':
        team = world.teams.by_member.get(wire)
        return team.tid if team and wire in team.profiles else None
    if channel == 'school':
        school = player.actor.body.school
        return school if school in world.tw.rows['school_show'] else None
    if channel == 'jieyi':
        return p8_jieyi._state(world).by_member.get(pid)
    if channel == 'force':
        return forces.get(pid)
    if channel == 'zongmen':
        # ChatManager:301 checks zongmen.has_zongmen. ChatService:1074
        # stamps server_id on this local channel. There is no party id.
        props = player.actor.properties
        if (props.has_root('zongmen') and props.snapshot_root('zongmen', View.OWNER).get('has_zongmen')
                and player.actor.body.level >= world.tw.get('chat_channel_params', 37)['lv_limit']):
            return world.app.config.server_id
    if channel == 'battle_team':
        room = battlefield.battle_for(world, player)
        if room and room.key in battlefield.FIELDS and battlefield._present(world, room, room.members[pid]):
            return room.raw, room.members[pid].camp
    if channel in ('student', 'master'):
        props = player.actor.properties
        if not props.has_root('mentor'):
            return None
        root = props.snapshot_root('mentor', View.OWNER)
        if channel == 'student':
            return wire if 0 in root.get('my_students', {}).values() else None
        master = root.get('my_master')
        teacher = world.teams.active(master) if master else None
        if teacher:
            roster_ = teacher.actor.properties.snapshot_root('mentor', View.OWNER)
            if roster_.get('my_students', {}).get(wire) == 0:
                return master
    return None


def _channel_for(world, player, channel, scope, forces):
    # The teacher reads student, each disciple reads master. Do not expose
    # separate lineages if an avatar has both a teacher and disciples.
    if channel in ('master', 'student'):
        channel = 'student' if player.actor.entity.wire_id == scope else 'master'
    if scope and _scope(world, player, channel, forces) == scope:
        return channel


async def _deliver(world, result, recipient, guild_id=None, scope=None):
    player = world.players.get(recipient.guid)
    if player is None or player.session.session_id != recipient.session_id:
        return
    try:
        async with asyncio.timeout(DELIVERY_TIMEOUT), player.lock:
            if world.players.get(recipient.guid) is not player:
                return
            if result.message.channel == guild_chat.CHANNEL:
                sender = result.message.sender.pid
                if not guild_id:
                    return
                allowed = await guild_chat.audience(world, sender, roster(world), guild_id)
                if sender not in allowed or recipient.pid not in allowed:
                    return
            channel = result.message.channel
            if channel in MEMBER_CHANNELS:
                forces = (await world.app.db.chat(_forces, world.app.config.server_id,
                                                  (recipient.pid, result.message.sender.pid))
                          if channel == 'force' else {})
                source = next((p for p in result.recipients if p.pid == result.message.sender.pid), None)
                author = world.players.get(source.guid) if source else None
                if (not author or author.session.session_id != source.session_id
                        or _scope(world, author, channel, forces) != scope):
                    return
                channel = _channel_for(world, player, channel, scope, forces)
                if not channel:
                    return
            data = world.chat.payload(roster(world), result, recipient, world.app.codec)
            if data is not None:
                if channel == 'zongmen':
                    data['server_id'] = world.app.config.server_id
                if channel != result.message.channel:
                    data.update(c=channel, channel=channel)
                if world.chat.persistent and result.message.channel == 'personal':
                    await chat_social.refresh(player.session)
                await player.session.reply('chat_rpc_receive_chat_message', data)
                player.session.log('protocol', event='chat_delivered', channel=result.message.channel)
    except (OSError, EOFError, sqlite3.Error):
        # Timeout, closed socket or backpressure affects only this recipient.
        # A timed-out write may already be queued, so never replay it here.
        world.app.counters['chat_delivery_failed'] += 1


def _operation(key):
    # Never store chat text or an incoming request string in the receipt log.
    if key is None:
        return 'chat.world.once.' + uuid4().hex
    kind = 'int' if type(key) is int else 'text'
    return f'chat.world.{kind}.' + sha256(str(key).encode('utf8')).hexdigest()


async def handle(session, name, args):
    world = session.app.world
    if world is None or session.state != 'IN_GAME' or session.entity is None:
        return
    guid = session.entity.guid
    owner = world.players.get(guid)
    if owner is None or owner.session is not session:
        return
    if world.chat.persistent and name in chat_social.PROFILE_KEYS:
        callback = args[2] if len(args) >= 3 else None
        if not chat_social.valid_callback(callback):
            return await chat_social.reject_profile(session, name, callback, 'invalid_callback')
        # Batch summaries need only an immutable roster and public SQLite
        # columns. Do not serialize that worker wait with movement/combat.
        peers = roster(world)
        sender = peers.get(session.char.id) if session.char else None
        if not sender or sender.guid != guid or sender.session_id != session.session_id:
            return await chat_social.reject_profile(session, name, callback, 'not_online')
        if name != 'query_player_info':
            return await chat_social.control(session, peers, name, args)
        # A single profile can also inspect the active player's appearance.
        async with owner.lock:
            if (world.players.get(guid) is not owner or owner.session is not session
                    or session.state != 'IN_GAME'):
                return
            if owner.pending or owner.view.epoch != sender.epoch:
                return await chat_social.reject_profile(session, name, callback, 'not_online')
            return await chat_social.control(session, roster(world), name, args)
    if (name == 'chat_send_message' and world.chat.persistent
            and session.app.config.catalog_items):
        from . import b2_pvp_social
        if b2_pvp_social.muted(owner, int(time.time())):
            return await session.reply('rpc_notice_pop', 112074, [])
    if world.chat.persistent and args:
        from . import p11_contacts
        if p11_contacts.routed(name, args):
            return await p11_contacts.handle(session, name, args)
    request = args[0] if name == 'chat_send_message' and args else None
    channel = _text(request.get('c', request.get('channel'))) if isinstance(request, dict) else None
    if channel == 'jieyi' and world.chat.persistent:
        # The directory lock must precede any player lock.
        from . import p8_jieyi
        await p8_jieyi._load_directory(world)
    epoch = owner.view.epoch
    receipt = None
    async with owner.lock:
        if (world.players.get(guid) is not owner or owner.session is not session
                or session.state != 'IN_GAME' or owner.view.epoch != epoch):
            return
        peers = roster(world)
        char = session.char
        sender = peers.get(char.id) if char else None
        if not sender or sender.guid != guid or sender.session_id != session.session_id:
            return await _feedback(session, 'not_online')
        if world.chat.persistent and name != 'chat_send_message':
            try:
                status = await chat_social.control(session, peers, name, args)
            except sqlite3.Error:
                status = 'storage_unavailable'
            if status:
                return await _feedback(session, status)
            return
        if name not in CHAT_METHODS or len(args) != CHAT_METHODS[name]:
            return await _feedback(session, 'invalid_request')
        if name != 'chat_send_message':
            return await _personal(session, peers, name, args)
        try:
            key = _request_id(args[0]) if session.is_simulator else None
        except ValueError:
            return await _feedback(session, 'invalid_request')
        tariff = getattr(world, 'chat_tariff', None)
        offline = None
        if world.chat.persistent:
            try:
                offline = await chat_social.offline_profile(session.app, peers, args[0])
            except sqlite3.Error:
                return await _feedback(session, 'storage_unavailable')
        members = guild_id = scope = audience = cooldown = None
        if channel in MEMBER_CHANNELS and world.chat.persistent and session.app.config.catalog_items:
            row = world.tw.get('chat_channel_params', CHANNELS.index(channel) + 1)
            if sender.profile.level < row.get('lv_limit', 0):
                return await _reject_send(session, 'level_required', request)
            cooldown = next((cd for lv, cd in zip(row.get('lv_fenduan', ()), row.get('cd_fenduan', ()))
                             if sender.profile.level <= lv), row['channel_interval'])
            forces = (await world.app.db.chat(_forces, world.app.config.server_id)
                      if channel == 'force' else {})
            peers = roster(world)
            if peers.get(char.id) != sender:
                return
            scope = _scope(world, owner, channel, forces)
            audience = {pid for pid, peer in peers.items()
                        if _channel_for(world, world.players[peer.guid], channel, scope, forces)}
        if channel == 'guild' and session.app.config.catalog_items:
            members = {}
            gid = owner.actor.properties.snapshot_root('guild', View.OWNER)['gid']
            if gid:
                guild_id = world.app.codec.parse(gid)
                members = await guild_chat.audience(world, char.id, peers, guild_id)
            peers = roster(world)
            if peers.get(char.id) != sender:
                return
        result = world.chat.submit(peers, session.session_id, args[0], world.app.codec,
                                   request_id=key, defer_world=tariff is not None, offline=offline,
                                   guild_members=members, members=audience, cooldown=cooldown)
        if result.status != 'ok':
            return await _reject_send(session, result.status, args[0])
        if world.chat.persistent and result.message.channel == 'personal':
            retry = _operation(key) if key is not None else None
            try:
                status = await chat_social.post(session.app, result, retry)
            except sqlite3.Error:
                status = 'storage_unavailable'
            if status != 'ok':
                return await _reject_send(session, status, args[0])
            world.chat.accept(result.message, key)
        if tariff is not None and result.message.channel == 'world':
            # SQLite checks the character-scoped receipt BEFORE the balance.
            # An old receipt leaves the live revision unchanged, even after restart.
            state = owner.actor.properties
            before = state.revision
            def send_world(draft):
                paid = debit_world_chat(draft, tariff)
                if 'green_hand' in draft:
                    from .beginner_treasury import record_action
                    record_action(draft, world.tw, 'message_world_times')
                return paid
            try:
                receipt = await world.change_locked(owner, _operation(key), send_world)
            except TariffRejected as exc:
                return await _reject_send(session, str(exc), args[0])
            except (sqlite3.Error, Conflict, OSError):
                return await _feedback(session, 'storage_unavailable')
            if state.revision == before:
                return await _feedback(session, 'duplicate')
            world.chat.accept(result.message, key)
            session.log('protocol', event='world_chat_debited', revision=state.revision)
        if (result.message.channel == 'personal' and world.chat.persistent
                and session.app.config.catalog_items and owner.actor.properties.has_root('green_hand')):
            # The chat row has committed. A pending application, stranger or
            # repeated request cannot satisfy the Jianghu Road friend objective.
            from hjyy.storage.friends import are_friends
            from . import beginner_treasury as treasury
            progress = owner.actor.properties.snapshot_root('green_hand', View.OWNER)
            record = progress.get('task_stage', {}).get(2, {}).get('task', {}).get(14)
            if record and record['status'] == treasury.ACCEPTED:
                def count_friend(draft):
                    treasury.record_action(draft, world.tw, 'chat_num')
                    return b'friend-chat'
                try:
                    if await session.app.db.chat(are_friends, char.id, result.message.target.pid):
                        receipt = await world.change_locked(
                            owner, 'chat.personal.' + _operation(key), count_friend)
                except (sqlite3.Error, Conflict, OSError):
                    # The private message was already accepted, so delivery
                    # must not fail or repeat on a progress write error.
                    world.app.gaps.record('green_hand', name, 'friend_progress', session=session)
        session.log('protocol', event='chat_accepted', channel=result.message.channel,
                    recipients=len(result.recipients))
    # Release the sender lock before acquiring any recipient lock, including
    # the sender's own. Independent tasks keep a slow recipient out of the way.
    await asyncio.gather(*(_deliver(world, result, p, guild_id, scope) for p in result.recipients))
    if receipt is not None:
        # A failed completion marker must never cause a second broadcast or debit.
        try:
            await world.app.db.delivered(receipt)
        except (sqlite3.Error, OSError):
            world.app.counters['chat_receipt_pending'] += 1
