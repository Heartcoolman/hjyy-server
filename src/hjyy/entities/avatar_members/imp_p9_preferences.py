"""TW 63.1.1.79 appearance and progression requests. server-only draft.

face_service.py:542,548 and imp_face_info.py:11 consume _id, face_data
and optional doodle_face. FaceOtherPlayer.on_data_updated:48 applies the
same binary payload as face_util.py:292,312. No player profile is needed.
player_setting_service.py:33, imp_player_setting.py:52 and
character_property_exp_detail.py:55 display round(factor * 100) and
server_level. SERVER_DRAFT_POLICY: grant_exp_capped currently credits the
nominal amount (1.0), without an unverified catch-up multiplier.
growup_service.py:24,28,41,68,74 stores the two decimal indices in a map.
"""
from uuid import uuid4

from hjyy.services import level_cap
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


def _preference(tw, key, number):
    if type(number) is not int or number <= 0:
        return None
    if key in ('luokuan', b'luokuan'):
        return 'luokuan' if number in tw.rows['grow_data_luokuan'] else None
    if key not in ('yinzhang', b'yinzhang') or number >= 100**3:
        return None
    # Direct TW bin_table HD/bin_table/index33#50 (11 int keys). Row 1
    # is the default. Every other row excludes 1. The UI allows at most
    # three distinct entries, packed left-to-right in radix 100.
    stamps, seen = tw.rows['grow_data_yinzhang'], set()
    while number:
        number, idx = divmod(number, 100)
        if idx not in stamps or idx in seen:
            return None
        seen.add(idx)
    if any(seen.intersection(stamps[idx].get('exclusion', ())) for idx in seen):
        return None
    return 'yinzhang'


def _visible_face(world, viewer, wire):
    """SERVER_DRAFT_POLICY: only a currently visible avatar may be queried."""
    if type(wire) is not bytes:
        return None
    for guid, member in viewer.view.members.items():
        actor = member.actor
        if actor.entity.wire_id != wire or actor.entity.kind != 'Avatar':
            continue
        other = world.players.get(guid)
        if (other is None or other.actor is not actor or other is viewer or other.pending
                or other.session.state != 'IN_GAME'
                or actor.body.spaceno != viewer.actor.body.spaceno):
            return None
        face = other.session.char.appearance.get('face_info')
        if not isinstance(face, bytes) or not face:
            return None
        v2 = len(face) >= 2 and face[0] == 255 and face[1] != 1
        parts = (face[2:] if v2 else face).split(b'\0', 7)
        if len(parts) < (7 if v2 else 5) or not all(p.isdigit() for p in parts[2:5]):
            return None
        return {'_id': wire, 'face_data': face}
    return None


async def request(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if (session.state != 'IN_GAME' or world.players.get(guid) is not player
                or player.session is not session or player.pending):
            return
        if name == 'face_info_load_other':
            result = _visible_face(world, player, args[0])
            if result:
                async with movement_delivery(session):
                    await session.reply('rpc_face_info_other', result)
            return
        if name == 'player_setting_get_server_info':
            ceiling = level_cap.realm_cap(world.tw, session.app.config)
            async with movement_delivery(session):
                await session.reply('rpc_player_setting_get_server_info',
                                    {'server_level': ceiling, 'factor': 1.0})
            return
        kind, number = args
        key = _preference(world.tw, kind, number)
        if key is None:
            session.app.gaps.record('growup', name, 'invalid_choice', session=session)
            return
        root = 'gameplay_opening'
        props = player.actor.properties
        if props.has_root(root):
            current = props.snapshot_root(root, View.OWNER).get('xiulian_record', {})
            if current.get(key) == number:
                return

        def save(state):
            opening = state.setdefault(root, {'has_open': {}})
            opening.setdefault('xiulian_record', {})[key] = number
            return b'xiulian_record'

        receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            await world.flush_owner(player)
        await session.app.db.delivered(receipt)


ROUTES = {name: Method(request, (n,), 'catalog') for name, n in (
    ('face_info_load_other', 1), ('player_setting_get_server_info', 0),
    ('rpc_gameplay_xiulian_record', 2))}
