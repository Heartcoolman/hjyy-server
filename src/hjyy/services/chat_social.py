"""Owner-only TW profile callbacks, contacts and private messages."""
from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.storage import chat as store
from .chat import Profile, wall_ms
from .chat_contract import CHANGE_UNREAD, FRIEND_OK, GET_HISTORY, SET_HISTORY


async def refresh(session):
    app = session.app
    fields = await app.world.chat.restore(app.db, session.char.id, app.codec)
    packet = pb.AoiProp(guid=session.entity.guid, props=assignments(fields))
    await session.conn.send(GATE_CLIENT['update_aoi_props'], packet.SerializeToString())
    return fields['friends']['chat_history']


def info(pid, base, peers, codec):
    return dict(id=codec.wire(pid), base=base, hostnum=base['server_hostnum'],
                online=int(pid in peers), chat=dict(custom_show={}))


async def recent_message(session, message, peers, visible):
    """Seed the private recent list without the external profile service."""
    app = session.app
    other = message.target if session.char.id == message.sender.pid else message.sender
    if app.codec.wire(other.pid) not in visible:
        return
    base = dict(nickname=other.nickname, school=other.school, level=other.level,
                body_type=other.body_type, server_hostnum=app.config.server_id)
    await session.reply('friend_do_event', dict(event=SET_HISTORY, errcode=FRIEND_OK,
                        data=info(other.pid, base, peers, app.codec)))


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
            records[app.codec.wire(pid)] = info(pid, base, peers, app.codec)
    await session.reply('rpc_helper_from_server', callback, records)


async def _recent(session, peers, target, host):
    app = session.app
    if type(host) is not int or host != app.config.server_id:
        return 'invalid_target'
    base = await app.db.chat(store.remember, host, session.char.id, target)
    if not base:
        return 'unknown_target'
    await refresh(session)
    data = info(target, base, peers, app.codec)
    await session.reply('friend_do_event', dict(event=SET_HISTORY, errcode=FRIEND_OK, data=data))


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
    if name == 'friend_set_chat_history':
        return await _recent(session, peers, target, args[1])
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
    return await app.db.chat(store.post, app.config.server_id, result.message, key, wall_ms())
