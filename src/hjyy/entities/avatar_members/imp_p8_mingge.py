"""命格 / 天分 / 脸谱 / 灵犀 C2S routes (TW 63.1.1.79). server-only draft.

Client evidence:
- data/rpc_names.json catalog: rpc_character_event and npc_token_do_event are
  the S2C replies. character_get_core_data is owned by imp_attr.py
  (services/attribute_panel.py, EVENT_GET_CORE_ATTR=17) and is intentionally
  not registered here.
- hexm/client/service/character/character_service.py:
  * character_add_ability_point(add_data) -> 1
  * character_reset_ability_point() -> 0
  * character_reset_value(attr_idx) -> 1
  * character_confirm_yushe(tid) -> 1
  * character_confirm_zidingyi(target_str, tid) -> 2
  * character_finish_new_progress() -> 0
  * character_unlock_talent(tid) -> 1 (character_talent GUI calls it)
  * character_equip_talent(pos, tid) -> 2 (tid -1 unequips)
  * character_talent_swap(pos1, pos2) -> 2
  * character_equip_face(pos, face_id) -> 2 (face_id -1 unequips)
  * character_show_faces() -> 0
- hexm/client/.../npc_lover_service.py: rpc_npc_token_apply_to_lingxi(npc_id)
  and rpc_npc_token_reply_lingxi_apply(data), both one positional argument.

SERVER_DRAFT_POLICY:
- Pending Lingxi requests are in-process inside services/p8_mingge.py. An
  optional world.lingxi_owners mapping (npc_id -> owner player guid or player)
  routes EVENT_RECEIVE_LINGXI_APPLY to the online owner session; without it
  the applicant owns the NPC (single-machine flow: event 7, then the same
  session replies and receives event 9).
- Character routes require services/p8_mingge.ready(player) (the live schema
  must expose the character root, i.e. after Merger wires p8_mingge.ROOTS into
  sync/live.py CATALOG). Before that they log p8_mingge_not_ready and leave the
  session untouched instead of crashing. Lingxi routes do not depend on the
  character root.
- Preview/mutate follow the repository concurrency pattern: player.lock,
  snapshot the persistent character root (plus base for diamond reset and
  normal_stuffs_data for reset_value), validate on the trial copy, reply
  without writing when unchanged or rejected, else world.change_locked,
  delivered(receipt), flush_owner and then the S2C reply inside
  movement_delivery.
"""
from collections.abc import Mapping
import copy
from uuid import uuid4

from hjyy.services import p8_mingge
from hjyy.services.movement import movement_delivery
from hjyy.sync.p8_mingge import ROOT
from hjyy.sync.schema import View
from .registry import Method

CHARACTER_S2C = 'rpc_character_event'
LINGXI_S2C = 'npc_token_do_event'

ADD_ABILITY_POINT = 'character_add_ability_point'
RESET_ABILITY_POINT = 'character_reset_ability_point'
RESET_VALUE = 'character_reset_value'
CONFIRM_YUSHE = 'character_confirm_yushe'
CONFIRM_ZIDINGYI = 'character_confirm_zidingyi'
FINISH_NEW_PROGRESS = 'character_finish_new_progress'
UNLOCK_TALENT = 'character_unlock_talent'
EQUIP_TALENT = 'character_equip_talent'
TALENT_SWAP = 'character_talent_swap'
EQUIP_FACE = 'character_equip_face'
SHOW_FACES = 'character_show_faces'
APPLY_TO_LINGXI = 'rpc_npc_token_apply_to_lingxi'
REPLY_LINGXI_APPLY = 'rpc_npc_token_reply_lingxi_apply'

_CHARACTER_ROUTES = {
    ADD_ABILITY_POINT: (1, p8_mingge.add_ability_point),
    RESET_ABILITY_POINT: (0, p8_mingge.reset_ability_point),
    RESET_VALUE: (1, p8_mingge.reset_value),
    CONFIRM_YUSHE: (1, p8_mingge.confirm_yushe),
    CONFIRM_ZIDINGYI: (2, p8_mingge.confirm_zidingyi),
    FINISH_NEW_PROGRESS: (0, p8_mingge.finish_new_progress),
    UNLOCK_TALENT: (1, p8_mingge.unlock_talent),
    EQUIP_TALENT: (2, p8_mingge.equip_talent),
    TALENT_SWAP: (2, p8_mingge.swap_talent),
    EQUIP_FACE: (2, p8_mingge.equip_face),
    SHOW_FACES: (0, p8_mingge.show_faces),
}

_EXTRA_ROOTS = {
    RESET_ABILITY_POINT: ('base',),
    RESET_VALUE: ('normal_stuffs_data',),
    CONFIRM_YUSHE: ('base', 'tasks_data', 'adventure'),
    CONFIRM_ZIDINGYI: ('base', 'tasks_data', 'adventure'),
    FINISH_NEW_PROGRESS: ('base', 'tasks_data', 'adventure'),
}


def _player(world, session):
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session or session.state != 'IN_GAME':
        return None
    return player


def _locked_out(world, player, session, guid):
    return (world.players.get(guid) is not player or player.pending
            or session.state != 'IN_GAME')


async def character(session, name, args):
    """Persistent character RPCs; replies through rpc_character_event."""
    world = getattr(session.app, 'world', None)
    if world is None:
        return
    player = _player(world, session)
    if player is None:
        return
    arity, apply = _CHARACTER_ROUTES[name]
    values = [args[i] if i < len(args) else None for i in range(arity)]
    if name == CONFIRM_ZIDINGYI and type(values[0]) is bytes:
        try:
            values[0] = values[0].decode('utf8')
        except UnicodeError:
            values[0] = None
    async with player.lock:
        if _locked_out(world, player, session, session.entity.guid):
            return
        if not p8_mingge.ready(player):
            session.log('protocol', event='p8_mingge_not_ready', rpc=name)
            return
        props, tw = player.actor.properties, world.tw
        before = (props.snapshot_root(ROOT, View.STORE)
                  if props.has_root(ROOT) else None)
        trial = {ROOT: copy.deepcopy(before)} if before is not None else {}
        for extra in _EXTRA_ROOTS.get(name, ()):
            if props.has_root(extra):
                trial[extra] = props.snapshot_root(extra, View.STORE)
        preview = apply(trial, tw, *values)
        changed = trial.get(ROOT) != before
        if preview.get('error_code', 0) != 0 or not changed:
            async with movement_delivery(session):
                await session.reply(CHARACTER_S2C, preview)
            return
        payload = {}
        equipped = []

        def mutate(state):
            payload.update(apply(state, tw, *values))
            if name == EQUIP_FACE and values[1] != -1:
                from hjyy.services import p9_jianghu_adventure
                equipped.extend(p9_jianghu_adventure.record_equipped(state, tw, values[1]))
            return name.encode('ascii')

        receipt = await world.change_locked(
            player, f'p8mingge:{name}:{uuid4().hex}', mutate)
        await world.app.db.delivered(receipt)
        async with movement_delivery(session):
            await world.flush_owner(player)
            await session.reply(CHARACTER_S2C, dict(payload))
            for tid, number in equipped:
                from hjyy.services import chapter, chapter_rules
                await chapter._announce(player, tw, tid, number, chapter.MODIFY, (chapter_rules.GAMEPLAY,))


def _nickname(player, session):
    props = getattr(getattr(player, 'actor', None), 'properties', None)
    if props is not None:
        try:
            if props.has_root('base'):
                base = props.snapshot_root('base', View.OWNER)
                if isinstance(base, Mapping):
                    nick = base.get('nickname')
                    if isinstance(nick, str) and nick:
                        return nick
        except (KeyError, TypeError, ValueError):
            pass
    for holder in (session, getattr(session, 'account', None)):
        nick = getattr(holder, 'nickname', None) if holder is not None else None
        if isinstance(nick, str) and nick:
            return nick
    return ''


def _resolve_lingxi_owner(world, player, npc_id):
    guid = player.session.entity.guid
    mapping = getattr(world, 'lingxi_owners', None)
    if not isinstance(mapping, Mapping) or not mapping:
        return guid, player
    ref = mapping.get(npc_id)
    if ref is None and type(npc_id) is int:
        ref = mapping.get(str(npc_id))
    if ref is None:
        return guid, player
    if type(ref) is int:
        if ref == guid:
            return guid, player
        return ref, world.players.get(ref)
    owner_guid = getattr(getattr(getattr(ref, 'session', None), 'entity', None),
                         'guid', None)
    if type(owner_guid) is not int:
        owner_guid = getattr(ref, 'guid', None)
    if type(owner_guid) is not int:
        return guid, player
    if ref is player:
        return owner_guid, player
    if getattr(getattr(ref, 'session', None), 'state', None) == 'IN_GAME':
        return owner_guid, ref
    return owner_guid, None


async def lingxi_apply(session, name, args):
    """rpc_npc_token_apply_to_lingxi(npc_id): reply event 7, notify owner 8."""
    world = getattr(session.app, 'world', None)
    if world is None:
        return
    player = _player(world, session)
    if player is None:
        return
    npc_id = args[0] if args else None
    async with player.lock:
        if _locked_out(world, player, session, session.entity.guid):
            return
        applicant_guid = session.entity.guid
        nick = _nickname(player, session)
        owner_guid, owner_player = _resolve_lingxi_owner(world, player, npc_id)
        result = p8_mingge.lingxi_apply(
            world.tw, npc_id, applicant_guid, nick, owner_guid)
        async with movement_delivery(session):
            await session.reply(LINGXI_S2C, dict(result['payload']))
        owner_payload = result.get('owner_payload')
        if (result.get('errcode') == p8_mingge.LINGXI_OK
                and owner_payload is not None and owner_player is not None
                and owner_player is not player):
            owner_session = getattr(owner_player, 'session', None)
            if (owner_session is not None
                    and getattr(owner_session, 'state', None) == 'IN_GAME'):
                async with movement_delivery(owner_session):
                    await owner_session.reply(LINGXI_S2C, dict(owner_payload))


async def lingxi_reply(session, name, args):
    """rpc_npc_token_reply_lingxi_apply(data): event 9 to applicant, ack 7."""
    world = getattr(session.app, 'world', None)
    if world is None:
        return
    player = _player(world, session)
    if player is None:
        return
    data = args[0] if args else None
    async with player.lock:
        if _locked_out(world, player, session, session.entity.guid):
            return
        replier_guid = session.entity.guid
        nick = _nickname(player, session)
        result = p8_mingge.lingxi_reply(world.tw, data, replier_guid, nick)
        if result.get('errcode') != p8_mingge.LINGXI_OK:
            async with movement_delivery(session):
                await session.reply(LINGXI_S2C, dict(result['payload']))
            return
        applicant_guid = result.get('applicant_guid')
        target_session = None
        if applicant_guid == replier_guid:
            target_session = session
        else:
            target = world.players.get(applicant_guid)
            candidate = getattr(target, 'session', None) if target is not None else None
            if candidate is not None and getattr(candidate, 'state', None) == 'IN_GAME':
                target_session = candidate
        sent_self = False
        if target_session is session:
            async with movement_delivery(session):
                await session.reply(LINGXI_S2C, dict(result['payload']))
            sent_self = True
        elif target_session is not None:
            async with movement_delivery(target_session):
                await target_session.reply(LINGXI_S2C, dict(result['payload']))
        ack = result.get('ack')
        if ack is not None and not sent_self:
            async with movement_delivery(session):
                await session.reply(LINGXI_S2C, dict(ack))
        elif target_session is None and ack is None:
            async with movement_delivery(session):
                await session.reply(LINGXI_S2C, dict(result['payload']))


ROUTES = {
    name: Method(character, (arity,), 'catalog')
    for name, (arity, _) in _CHARACTER_ROUTES.items()
}
ROUTES[APPLY_TO_LINGXI] = Method(lingxi_apply, (1,), 'catalog')
ROUTES[REPLY_LINGXI_APPLY] = Method(lingxi_reply, (1,), 'catalog')
