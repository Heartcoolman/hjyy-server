"""Owner-only TW profile callbacks, contacts and private messages."""
import json
import sqlite3
import time

from google.protobuf.message import DecodeError

from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.protocol.prop_codec import decode
from hjyy.storage import chat as store, friends
from hjyy.storage.models import appearance_fields
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from hjyy.sync.store import _unpack
from . import b3_collect_look as looks, outfits, p9_equip_deep, p11_team
from .chat import Profile, wall_ms
from .chat_contract import CHANGE_UNREAD, FRIEND_OK, GET_HISTORY, SET_HISTORY
from .client_hotfix import PROFILE_KEYS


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


def local_host(app, host):
    """MiscService:72,118–129 uses 0 for an unspecified local host."""
    return type(host) is int and host in (0, app.config.server_id)


def inspection_viewer(world, viewer, pid):
    """The profile and the separate worn-item callback share the same privacy gate."""
    source = world.teams.active(viewer)
    if source and not world.teams.blocked(viewer, pid):
        return source


def _offline_panel(db, tw, viewer, pid, summary):
    """Read only. A cold server need not have loaded the target's blacklist."""
    if friends._blockers(db, viewer, pid):
        return None
    row = db.execute("""SELECT a.creation_data, s.document FROM avatars a
                        LEFT JOIN sync_state s ON s.entity=a.id
                        WHERE a.id=? AND a.server_id=? AND a.remove_ts=0""",
                     (pid, summary['server_hostnum'])).fetchone()
    if not row:
        return None
    preview, _ = appearance_fields(decode(pb.PropItem.FromString(row[0])) if row[0] else {})
    saved = _unpack(json.loads(row[1])) if row[1] else {}
    # Face data is transient. Only the active creation record is authoritative.
    base = saved.setdefault('base', {})
    for key in ('level', 'school', 'body_type'):
        base.setdefault(key, summary[key])
    for key in ('face_info', 'face_info_version'):
        if key in preview:
            base[key] = preview[key]
    # Run the same wardrobe validation and expiry pass as login on this
    # detached checkpoint. No session, live state or file is modified.
    worn = {}
    if saved.get('equip_views'):
        try:
            p9_equip_deep.refresh_view(saved, tw)
            outfits.repair_unsafe_outfits(saved, tw)
            outfits.Outfits(tw).restore_live(saved, int(time.time()))
            worn = CATALOG.children['equip_views'].project(saved['equip_views'], View.OBSERVER)
        except (ValueError, KeyError, IndexError):
            pass  # Suppress unverified views from an older checkpoint.
    return base, preview, saved.get('attr', {}), worn


def _public_panel(tw, record, base, preview, attr, worn):
    """TW 63.1.1.79 server-only draft. Single-player display fields only.

    CommonPopPlayerInfo:788,1046,2402 passes the PID-keyed result straight
    to PeerNewMain:103–125. PeerPropertyBase:413–454 calls CharacterPropertyBase
    (character_property_info.py:1246–1288), which subtracts the previous
    level's total_need_exp. peer_equip_info:625–632 reads attr.XIUWEI.
    """
    public = record['base']
    for key in ('level', 'school', 'body_type', 'old_school', 'rebirth_level'):
        if key in base:
            public[key] = base[key]
    if 'exp' in base:
        public['exp'] = max(tw.level_start(public['level']), base['exp'])
    record['attr'] = {k: attr[k] for k in ('HP', 'HP_MAX', 'MP', 'MP_MAX', 'GP', 'GP_MAX', 'XIUWEI')
                      if k in attr}
    # peer_equip_info:547–608 -> local_entity_view_handler:61,101.
    # Only a validated active face may create the head and select the skeleton.
    record['appearance'] = {k: preview[k] for k in ('hair', 'face', 'cloth')
                            if type(preview.get(k)) is int and preview[k] > 0}
    if base.get('face_info'):
        try:
            face = looks.face_preview(base, public['body_type'])
        except (looks.Refused, ValueError):
            pass  # Opaque or malformed creation data must stay private.
        else:
            for key in ('face_info', 'face_info_version'):
                public[key] = face[key]
            record['appearance'].update(hair=face['hair'], face=face['face'])
    views = worn.get('dress_views', {})
    # equip_service.py:1397–1412 and view.py:1595–1631. Only the active
    # public transform and hair scheme, never the inventory or colour slots.
    record.update(equip_views=list(views), if_hide_weapon=worn.get('hide_weapon', False),
                  dyeing_info={no: item['dyeing_param']['meshes'] + item['dyeing_param']['transform']
                               for no, item in views.items() if 'dyeing_param' in item},
                  hair_dyeing={no: item['hair_cur_plan'] for no, item in views.items()
                               if 'hair_cur_plan' in item},
                  dress_pos={str(no): pos for no, pos in worn.get('dress_pos', {}).items() if no in views})
    # peer_equip_info:567,606 and attach_view:437–441 use only active offsets.
    if 'standing_version' in worn:
        record['standing_version'] = worn['standing_version']
    record['attach_offset'] = {no: item['attach_offset'] for no, item in views.items()
                               if 'attach_offset' in item}


async def _peer_panel(session, target, record):
    world, viewer, pid = session.app.world, session.entity.wire_id, record['id']
    player = world.teams.active(pid)
    # CommonPopPlayerInfo:1249–1265,1532–1542 still needs identity for
    # unblock. Keep only the directory summary for either direction of a block.
    source = inspection_viewer(world, viewer, pid)
    if not source:
        return
    if not player:
        if record['online']:
            return  # Transitioning players are not offline snapshots.
        saved = await session.app.db.chat(_offline_panel, world.tw, session.char.id, target, record['base'])
        if not saved or not inspection_viewer(world, viewer, pid):
            return
        _public_panel(world.tw, record, *saved)
        return
    props = player.actor.properties
    _public_panel(world.tw, record, props.snapshot_root('base', View.OWNER),
                  player.session.char.appearance, props.snapshot_root('attr', View.OWNER),
                  props.snapshot_root('equip_views', View.OBSERVER))
    # ArenaService._qiecuo_invite_back:180–184 only needs space_no.
    # Team positions stay on the team channel, never on a profile lookup.
    if (source.actor.body.spaceno == player.actor.body.spaceno
            and getattr(source.view.members.get(player.actor.guid), 'actor', None) is player.actor
            and getattr(player.view.members.get(source.actor.guid), 'actor', None) is source.actor
            and p11_team.ordinary(world, player)):
        record['space'] = dict(space_no=player.actor.body.spaceno)


def valid_callback(value):
    return type(value) is int and 0 <= value < 2**63


async def reject_profile(session, name, callback, reason):
    # imp_rpc_helper:72 consumes (callback_id, dict). Never guess a missing
    # ID: that would complete an unrelated pending request on this client.
    if valid_callback(callback):
        await session.reply('rpc_helper_from_server', callback, {})
    else:
        reason = 'invalid_callback'
    session.app.gaps.record('local_query', name, reason, session=session)


async def _profiles(session, peers, name, args):
    # CommonPopPlayerInfo:1046 looks up doc[pid]. Never project arbitrary
    # fields requested by the caller, or return private fields in a batch.
    app = session.app
    callback = args[2] if len(args) >= 3 else None
    if len(args) != len(PROFILE_KEYS[name]) or not valid_callback(callback):
        return await reject_profile(session, name, callback, 'invalid_request')
    values, host = args[:2]
    if not local_host(app, host):
        return await reject_profile(session, name, callback, 'invalid_host')
    if name == 'query_player_info':
        values = [values]
    if (not isinstance(values, list) or not values
            or len(args) == 4 and not isinstance(args[3], list)):
        return await reject_profile(session, name, callback, 'invalid_request')
    if len(values) > friends.PROFILE_LIMIT:
        return await reject_profile(session, name, callback, 'batch_limit')
    try:
        ids = tuple(dict.fromkeys(app.codec.parse(value) for value in values))
    except ValueError:
        return await reject_profile(session, name, callback, 'invalid_target')
    records = {}
    try:
        rows = await app.db.chat(friends.profiles, app.config.server_id, ids)
        for pid, base in rows.items():
            record = info(pid, base, peers, app.codec)
            # peer_equip_info:587 has no default, even for an offline target.
            record['appearance'] = {}
            if name == 'query_player_info':
                await _peer_panel(session, pid, record)
            records[record['id']] = record
    except DecodeError:
        return await reject_profile(session, name, callback, 'profile_decode_error')
    except (sqlite3.Error, ValueError):
        return await reject_profile(session, name, callback, 'storage_unavailable')
    await session.reply('rpc_helper_from_server', callback, records)
    if len(records) < len(ids):
        app.gaps.record('local_query', name, 'unknown_target', session=session)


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
    if name in PROFILE_KEYS:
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
    rows = await app.db.chat(friends.profiles, app.config.server_id, (pid,))
    if pid in rows:
        base = rows[pid]
        return Profile(pid, base['nickname'], base['level'], base['school'], base['body_type'])


async def post(app, result, key):
    return await app.db.chat(store.post, app.config.server_id, result.message, key, wall_ms())
