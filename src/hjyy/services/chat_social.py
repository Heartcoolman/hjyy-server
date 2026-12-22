"""Owner-only TW profile callbacks, contacts and private messages."""
from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.storage import chat as store
from .chat import Profile, wall_ms
from .chat_contract import (
    ADD_BLACKLIST, CHANGE_UNREAD, FRIEND_OK, GET_HISTORY, REMOVE_BLACKLIST, SET_HISTORY,
)


async def refresh(session):
    app = session.app
    fields = await app.world.chat.restore(app.db, session.char.id, app.codec)
    packet = pb.AoiProp(guid=session.entity.guid, props=assignments(fields))
    await session.conn.send(GATE_CLIENT['update_aoi_props'], packet.SerializeToString())


def _info(pid, base, peers, codec):
    return dict(id=codec.wire(pid), base=base, hostnum=base['server_hostnum'],
                online=int(pid in peers))


async def _profiles(session, peers, name, args):
    # imp_rpc_helper:72 consumes (callback_id, dict), CommonPopPlayerInfo:1046
    # looks up doc[pid]. Never project arbitrary fields requested by the caller.
    values, host, callback = args[:3]
    app = session.app
    if type(callback) is not int or not 0 <= callback < 2**63:
        return 'invalid_request'
    if name == 'query_player_info':
        values = [values]
    if not isinstance(values, list):
        return 'invalid_request'
    try:
        ids = {app.codec.parse(value) for value in values}
    except ValueError:
        return 'invalid_target'
    records = {}
    if type(host) is int and host in (0, app.config.server_id):
        rows = await app.db.chat(store.profiles, app.config.server_id, ids)
        for pid, base in rows.items():
            records[app.codec.wire(pid)] = _info(pid, base, peers, app.codec)
    await session.reply('rpc_helper_from_server', callback, records)


async def block(session, target, enabled):
    app = session.app
    status = await app.db.chat(store.contact, app.config.server_id, session.char.id, target, enabled)
    if status != FRIEND_OK:
        raise ValueError('contact_rejected')
    await refresh(session)


async def _contacts(session, peers, name, target, args):
    # FriendService.friend_do_event:860. The remove event uses pid, while
    # _handle_set_chat_history and _blacklist_cache use player data with id.
    app = session.app
    host = app.config.server_id
    if len(args) > 1 and (type(args[1]) is not int or args[1] != host):
        return 'invalid_target'
    event, block = {
        'friend_set_chat_history': (SET_HISTORY, None),
        'friend_add_blacklist': (ADD_BLACKLIST, True),
        'friend_remove_blacklist': (REMOVE_BLACKLIST, False),
    }[name]
    status = await app.db.chat(store.contact, host, session.char.id, target, block)
    if status is None:
        return 'unknown_target'
    if status == FRIEND_OK:
        await refresh(session)
    if event == REMOVE_BLACKLIST:
        data = dict(pid=app.codec.wire(target))
    else:
        rows = await app.db.chat(store.profiles, host, (target,))
        data = _info(target, rows[target], peers, app.codec)
    await session.reply('friend_do_event', dict(event=event, errcode=status, data=data))


async def control(session, peers, name, args):
    if name.startswith('query_'):
        return await _profiles(session, peers, name, args)
    app, pid = session.app, session.char.id
    try:
        target = app.codec.parse(args[0])
    except ValueError:
        return 'invalid_target'
    if target == pid:
        return 'invalid_target'
    if name.startswith('friend_'):
        return await _contacts(session, peers, name, target, args)
    value = args[1]
    if type(value) is not int or not 0 <= value < 2**63:
        return 'invalid_request'
    # ChatService.chat_do_event:1734 and chat_consts.unpack_chat_msg_dict:710
    # explicitly accept entries without __pack_chat_msg_dict__.
    if name == 'chat_get_personal_chat_history':
        rows = await app.db.chat(store.history, pid, target, value)
        event = GET_HISTORY
        data = dict(to_pid=app.codec.wire(target), page=value,
                    c=[app.world.chat.stored_fields(row, pid, app.codec) for row in rows])
    else:
        await app.db.chat(store.read, pid, target, value)
        await refresh(session)
        event, data = CHANGE_UNREAD, {}
    await session.reply('chat_do_event', dict(event=event, errcode=0, data=data))


async def offline_profile(app, peers, data):
    if not isinstance(data, dict) or 'to_pid' not in data:
        return None
    try:
        pid = app.codec.parse(data['to_pid'])
    except ValueError:
        return None
    if pid in peers:
        return None
    rows = await app.db.chat(store.profiles, app.config.server_id, (pid,))
    if pid in rows:
        base = rows[pid]
        return Profile(pid, base['nickname'], base['level'], base['school'], base['body_type'])


async def post(app, result, key):
    status = await app.db.chat(store.post, app.config.server_id, result.message, key,
                               wall_ms(), len(result.recipients) == 1)
    return status
