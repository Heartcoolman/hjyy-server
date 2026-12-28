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
    peer_equip_info.py:547–608 builds the showroom from the worn views,
    appearance.{hair,face,cloth} and base.face_info/version. In
    local_entity_view_handler.py:61,101 the version selects the skeleton
    and only a nonempty face_info creates a head. Never send saved plans.
    """
    from . import b3_collect_look as looks, p11_team

    pid = record['id']
    source, player = world.teams.active(viewer), world.teams.active(pid)
    if not source or not player or world.teams.blocked(viewer, pid):
        return
    # ArenaService._qiecuo_invite_back:180–184 checks online and space.space_no.
    # A lookup by id alone grants no access to a player's location.
    if (source.actor.body.spaceno == player.actor.body.spaceno
            and getattr(source.view.members.get(player.actor.guid), 'actor', None) is player.actor
            and getattr(player.view.members.get(source.actor.guid), 'actor', None) is source.actor
            and p11_team.ordinary(world, player)):
        record['space'] = dict(space_no=player.actor.body.spaceno)
    team = world.teams.by_member.get(viewer)
    if not team or world.teams.by_member.get(pid) is not team:
        return
    props = player.actor.properties
    base = props.snapshot_root('base', View.OWNER)
    # PeerPropertyBase:413–454 delegates to character_property_info.py:1246–1288.
    # The client subtracts player_exp_level[level-1].total_need_exp itself.
    level = base['level']
    record['base'].update(level=level, exp=max(world.tw.level_start(level), base['exp']))
    for key in ('school', 'body_type', 'old_school', 'rebirth_level'):
        if key in base:
            record['base'][key] = base[key]
    preview = player.session.char.appearance
    record['appearance'] = {k: preview[k] for k in ('hair', 'face', 'cloth')
                            if type(preview.get(k)) is int and preview[k] > 0}
    if base.get('face_info'):
        try:
            face = looks.face_preview(base, record['base']['body_type'])
        except (looks.Refused, ValueError):
            pass  # Opaque or malformed creation data must stay private.
        else:
            for key in ('face_info', 'face_info_version'):
                record['base'][key] = face[key]
            record['appearance'].update(hair=face['hair'], face=face['face'])
    worn = props.snapshot_root('equip_views', View.OBSERVER)
    views = worn.get('dress_views', {})
    # equip_service.py:1397–1412 and view.py:1595–1631. Only the active
    # public transform and hair scheme, never the inventory or colour slots.
    record.update(equip_views=list(views), if_hide_weapon=worn.get('hide_weapon', False),
                  dyeing_info={no: item['dyeing_param']['meshes'] + item['dyeing_param']['transform']
                               for no, item in views.items() if 'dyeing_param' in item},
                  hair_dyeing={no: item['hair_cur_plan'] for no, item in views.items()
                               if 'hair_cur_plan' in item},
                  dress_pos={str(no): pos for no, pos in worn.get('dress_pos', {}).items() if no in views})
    attr = props.snapshot_root('attr', View.OWNER)
    record['attr'] = {key: attr[key] for key in ('HP', 'HP_MAX', 'MP', 'MP_MAX', 'GP', 'GP_MAX')}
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
            # peer_equip_info:587 has no default, even for an offline target.
            record['appearance'] = {}
            if name == 'query_player_info':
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
