"""Owner-only TW profile callbacks, contacts and private messages."""
from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.storage import chat as store
from hjyy.sync.schema import View
from .chat import Profile, wall_ms
from .chat_contract import CHANGE_UNREAD, FRIEND_OK, GET_HISTORY, SET_HISTORY


async def refresh(session, *, include_contacts=False):
    app = session.app
    online = frozenset(p.session.char.id for p in app.world.players.values()
                       if p.session.char and p.session.state == 'IN_GAME' and not p.pending)
    fields = await app.world.chat.restore(app.db, session.char.id, app.codec,
                                          online=online, clear=include_contacts)
    player = app.world.players.get(session.entity.guid)
    if player is None or player.session is not session:
        return
    props = player.actor.properties
    if props.has_root('chat'):
        fields['chat'].update(props.snapshot_root('chat', View.OWNER))
    packet = pb.AoiProp(guid=session.entity.guid, props=assignments(fields))
    await session.conn.send(GATE_CLIENT['update_aoi_props'], packet.SerializeToString())


def info(pid, base, peers, codec):
    return dict(id=codec.wire(pid), base=base, hostnum=base['server_hostnum'],
                online=int(pid in peers), chat=dict(custom_show={}))


def _peer_panel(world, viewer, record):
    """TW 63.1.1.79 server-only draft. Local profile callback only.

    team_main.py:922 → float_menu.py:139,190 → peer_new_main.py:103.
    peer_equip_info.py:547 iterates equip_views and calls .get on appearance
    without a default. That map must exist even for an offline target. The
    owner's appearance.makeup_plan, face_info and wardrobe are private.
    """
    record['appearance'] = {}
    pid = record['id']
    team = world.teams.by_member.get(viewer)
    if (not team or world.teams.by_member.get(pid) is not team
            or world.teams.blocked(viewer, pid)):
        return
    player = world.teams.active(pid)
    if player is None:
        return
    props = player.actor.properties
    worn = props.snapshot_root('equip_views', View.OBSERVER)
    views = list(worn.get('dress_views', {}))
    record.update(equip_views=views, if_hide_weapon=worn.get('hide_weapon', False),
                  dress_pos={str(no): pos for no, pos in worn.get('dress_pos', {}).items() if no in views})
    # PeerPropertyBase:418, PeerEuipinfo:625. Only current teammates
    # already receive XIUWEI in team.players_base. Never forward owner attr.
    public = props.snapshot_root('attr', View.OBSERVER)
    record['attr'] = {key: public[key] for key in ('HP', 'HP_MAX') if key in public}
    record['attr']['XIUWEI'] = team.profiles[pid]['XIUWEI']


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
            record = info(pid, base, peers, app.codec)
            _peer_panel(app.world, session.entity.wire_id, record)
            records[record['id']] = record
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
