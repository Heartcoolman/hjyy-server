"""Local TW group chat, notifications and preferences. server-only draft.

* chat_group_service.py:38,56,113,121,148–284,366,427,525,545,557.
  chat_consts: TAG_DEFAULT=ROLE_DEFAULT=0, GROUP_NAME_LEN=6. Group IDs
  start with CHAT_GROUP_PREFIX (is_chat_group_id:86). Member extras are
  alias-only here. chat_consts:710 accepts unpacked messages. The group
  pane uses group_chat_handler:107,157 and the personal history call,
  listview_ui_handler_for_group_chat:91. Latest chat is read separately
  by leaf_blog_item:1479. No anonymous/holiday content is created.
* chat_service.py:179,331,417,2433 reads chat.chat_voice_switch and sends
  a channel->bool map, often a *partial* change. chat_consts.tag_to_str:603.
* friend_service.py:381–387,860 consumes top_id_to_data and events 39/40.
  imp_special_follow.py:11 takes (Int,Int,List,Dict). special_follow_service
  :66,76,84,115–265 and special_follow_consts supply the individual keys
  and events. text_msg 1060111 sets the initiator's minimum level to 60.
* SERVER_DRAFT_POLICY: local ordinary groups only, reject duplicate owned
  names to prevent duplicate charges. Before joining or after leaving,
  history is private. Only an existing friend may be pinned. Bound the
  length of free-form remarks/aliases and reject control characters.
"""
import asyncio
import sqlite3
import time
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.storage import p11_contacts as store
from . import chat, chat_contract, chat_social, trade


GROUP_PREFIX = b'group_chat_'
GROUP_EVENTS = {
    'group_chat_create_group': 13, 'group_chat_leave_group': 15,
    'group_chat_transfer_group': 16, 'group_chat_invite_someone': 17,
    'group_chat_confirm_invite': 19, 'group_chat_sync_last_read_seq': 22,
    'group_chat_kick_someone': 23, 'group_chat_set_name': 25,
    'group_chat_set_member_extra': 28, 'chat_group_dismiss': 29,
    'group_chat_get_latest_history': 35, 'group_chat_get_group_info': 36,
}
FOLLOW_EVENTS = {'rpc_special_follow_' + k: v for k, v in (
    ('follow_someone', 1), ('cancel_follow', 3), ('set_remark', 4),
    ('forbid_follow_me', 5), ('set_public_status', 8), ('cancel_forbid_follow_me', 11))}
PINS = {'rpc_friend_set_top_id': 39, 'rpc_friend_remove_top_id': 40}
VOICE = 'rpc_chat_voice_switch'
QUIET = 'rpc_special_follow_set_do_not_disturb'
# The list index plus one is the channel ID, never a client-supplied path.
_CHANNELS = (
    'xitong team world space guild school force alliance patch jieyi master student zhaomu all '
    'cc_broadcast tavern estate_paimai community house battle_team znq_room group share_wechat_zone '
    'share_wechat share_weibo share_yixin_zone open_friend_list masq band orchestra werewolf_room '
    'common_play mahjong_danmu hostnum_world seek_jade znq_battle_field zongmen multi_rob_team '
    'shangzong yeren zhenying ges_202201_clue_chat identity_league roleplay rp_activity league_match '
    'zhenhuan_rp season').split()


def _text(value, length, *, empty=False):
    value = chat._text(value)
    if value is None or (not empty and not value.strip()) or (value and not value.isprintable()):
        raise store.Denied(116403)
    if len(value) > length:
        raise store.Denied(116402)
    return value.strip()


def _flag(value):
    if type(value) not in (bool, int) or value not in (0, 1):
        raise store.Denied(3)
    return bool(value)


def _preferences(tw, name, value):
    if name == QUIET:
        return {'do_not_disturb': _flag(value)}
    if not isinstance(value, dict) or not 0 < len(value) <= len(_CHANNELS):
        raise store.Denied(3)
    fields = {}
    for raw, setting in value.items():
        key = chat._text(raw)
        if (key not in _CHANNELS or key in fields
                or _CHANNELS.index(key) + 1 not in tw.rows['chat_channel_params']):
            raise store.Denied(3)
        fields[key] = _flag(setting)
    return fields


def _peer(app, key, host=None):
    if host is not None and (type(host) is not int or host != app.config.server_id):
        raise store.Denied(1060092)
    try:
        return app.codec.parse(key)
    except (ValueError, TypeError):
        raise store.Denied(3) from None


def _group_id(raw):
    if type(raw) is not bytes or not raw.startswith(GROUP_PREFIX) or len(raw) != len(GROUP_PREFIX) + 24:
        raise store.Denied(116410)
    return raw


def _online(world):
    return {p.session.char.id: p for p in world.players.values()
            if p.session.char and p.session.state == 'IN_GAME' and not p.pending}


async def _create(world, player, args, config, now):
    name, tag, role, extra, *invite = args
    if (type(tag) is not int or type(role) is not int or tag or role or extra != {}
            or invite not in ([], [0], [None], [{}])):
        raise store.Denied(116401)
    name = _text(name, 6)
    pid = player.session.char.id
    gid = GROUP_PREFIX + new_id().hex().encode('ascii')
    cost = await world.app.db.chat(store.group_cost, pid, name, config)

    def debit(state):
        trade.debit(state, *cost)
        return b'chat_group'

    def save(db, entity, saved):
        store.create(db, entity, gid, name, config, cost, now)

    try:
        receipt = await world.change_locked(player, uuid4().hex, debit, extra_commit=save)
    except trade.Refused:
        raise store.Denied(116405) from None
    await world.app.db.delivered(receipt)
    await world.flush_owner(player)
    result = store.Result({pid})
    result.group(pid, 13, gid)
    return result


def _body(world, sender, text, gid, stamp, seq):
    return dict(world.chat._body(sender, 'group', text, world.app.codec),
                group_id=gid, time=stamp, seq=seq)


async def _messages(world, player, name, args, now):
    app, pid = world.app, player.session.char.id
    if name == 'chat_send_message':
        data = args[0]
        gid = _group_id(data.get('group_id'))
        if (any(chat._text(data.get(k)) != 'group' for k in ('channel', 'c') if k in data)
                or 'to_pid' in data or data.get('msg_type', chat.NORMAL_MESSAGE) != chat.NORMAL_MESSAGE
                or pid in world.chat._muted):
            raise store.Denied(3)
        from .chat_gateway import _operation, _request_id
        try:
            key = _request_id(data) if player.session.is_simulator else None
        except ValueError:
            raise store.Denied(3) from None
        text = _text(data.get('msg'), world.chat.limits[0])
        gap = world.tw.get('chat_channel_params', 22)['channel_interval']
        post = await app.db.chat(store.atomic, store.post, pid, gid, text,
                                 _operation(key) if key is not None else None, now, gap)
        if post is None:
            return store.Result()
        seq, members = post
        char = player.session.char
        profile = chat.Profile(pid, char.nickname, char.level, char.school, char.body_type)
        data = _body(world, profile, text, gid, now, seq)
        result = store.Result(members)
        for peer in members:
            result.push(peer, 'chat_rpc_receive_chat_message', data)
        return result
    gid = _group_id(args[0])
    page = args[1] if len(args) > 1 else 0
    if type(page) is not int or not 0 <= page <= (2**63-1) // chat_contract.PAGE_SIZE:
        raise store.Denied(3)
    rows = await app.db.chat(store.history, pid, gid, page, chat_contract.PAGE_SIZE)
    fields = [_body(world, chat.Profile(sender, nick, lv, school, body), text, gid, ts, seq)
              for sender, text, ts, seq, nick, school, body, lv in rows]
    result = store.Result()
    if name == 'group_chat_get_latest_history':
        result.group(pid, 35, gid, chat_history=fields)
    else:
        result.push(pid, 'chat_do_event',
                    dict(event=chat_contract.GET_HISTORY, errcode=0,
                         data=dict(to_pid=gid, page=page, c=fields)))
    return result


async def _operate(world, player, name, args):
    app, pid, now = world.app, player.session.char.id, int(time.time())
    host = app.config.server_id

    async def update(fn, *values):
        return await app.db.chat(store.atomic, fn, pid, *values)

    if name in (VOICE, QUIET):
        return await update(store.settings, _preferences(world.tw, name, args[0]))
    if name in PINS:
        peer = _peer(app, *args)
        return await update(store.pin, peer, host, app.codec, PINS[name] == 39, now)
    if name in FOLLOW_EVENTS:
        event = FOLLOW_EVENTS[name]
        peer = _peer(app, args[0], None if event == 4 else args[1])
        value = (_flag(args[2]) if event in (1, 8)
                 else _text(args[1], 24, empty=True) if event == 4 else None)
        return await update(store.follow, peer, host, app.codec, event, value, now,
                            world.tw.get('special_follow', 1))
    if name in ('group_chat_get_latest_history', 'chat_send_message', 'chat_get_personal_chat_history'):
        return await _messages(world, player, name, args, now)
    config = world.tw.get('friends', 1)
    event = GROUP_EVENTS[name]
    if event == 13:
        return await _create(world, player, args, config, now)
    gid, value = _group_id(args[0]), None
    if event in (16, 17, 23):
        value = _peer(app, *args[1:])
    elif event == 19:
        value = _flag(args[1])
    elif event == 25:
        value = _text(args[1], 6)
    elif event == 28:
        if type(args[1]) is not dict or set(args[1]) != {'alias'}:
            raise store.Denied(3)
        value = _text(args[1]['alias'], 12, empty=True)
    return await update(store.group, gid, event, value, host, app.codec, config, now,
                        frozenset(_online(world)))


def _reject(session, name, args, refusal):
    pid, code = session.char.id, refusal.code
    out = store.Result()
    if name in GROUP_EVENTS:
        data = {}
        if name != 'group_chat_create_group' and type(args[0]) is bytes and len(args[0]) <= 64:
            data['group_id'] = args[0]
        out.push(pid, 'group_chat_do_event',
                 dict(event=GROUP_EVENTS[name], errcode=code, data=data))
    elif name in FOLLOW_EVENTS:
        out.push(pid, 'rpc_special_follow_operation_callback',
                 FOLLOW_EVENTS[name], code, refusal.params, {})
    elif name in PINS:
        out.push(pid, 'friend_do_event',
                 dict(event=PINS[name], errcode=code if code == 7 else chat_contract.WRONG_PARAMS, data={}))
    elif name == 'chat_send_message':
        out.push(pid, 'chat_do_event', dict(event=chat_contract.SEND_MESSAGE, errcode=code, data={}))
    else:
        session.app.gaps.record('contacts', name, 'invalid_or_inaccessible', session=session)
    return out


def _live(world, player, session):
    return (session.entity is not None and session.char is not None and player.session is session
            and session.state == 'IN_GAME' and not player.pending
            and world.players.get(session.entity.guid) is player)


async def _publish(world, player, pid, result):
    session = player.session
    try:
        async with asyncio.timeout(2), player.lock:
            if not _live(world, player, session) or session.char.id != pid:
                return
            if pid in result.refresh:
                await chat_social.refresh(session, include_contacts=True)
            for recipient, payload in result.callbacks:
                if pid == recipient:
                    await session.reply(*payload)
    except (OSError, TimeoutError, EOFError, sqlite3.Error) as exc:
        # A dropped notification never causes a duplicate charge on retry.
        world.app.gaps.error(exc, session)


async def handle(session, name, args):
    world = session.app.world
    if session.entity is None:
        return
    player = world.players.get(session.entity.guid)
    if player is None or not _live(world, player, session):
        return
    from . import b2_pvp_social
    if await b2_pvp_social.anonymous(session, name, args):
        return
    if name == 'rpc_jieyuan_enter_dead':
        # state_die.enter:30–34 unconditionally arms the timer on local death,
        # even for a solo player. There is no partner record in this release.
        # Do not turn a timer into a teleport, revival or relationship.
        reason = ('no_verified_jieyuan_pair' if getattr(getattr(player, 'combat', None), 'dead', False)
                  else 'not_dead')
        session.app.gaps.record('contacts', name, reason, session=session)
        return
    async with world.friends_lock:
        async with player.lock:
            if not _live(world, player, session):
                return
            try:
                out = await _operate(world, player, name, args)
            except store.Denied as refusal:
                out = _reject(session, name, args, refusal)
            except sqlite3.Error as exc:
                session.app.gaps.error(exc, session)
                return
        recipients = out.refresh | {pid for pid, _ in out.callbacks}
        await asyncio.gather(*(_publish(world, other, pid, out)
                               for pid, other in _online(world).items() if pid in recipients))


def routed(name, args):
    """The client's group pane shares two older C2S routes with private chat."""
    if name == 'chat_send_message' and isinstance(args[0], dict):
        return any(chat._text(args[0].get(k)) == 'group' for k in ('channel', 'c'))
    return (name == 'chat_get_personal_chat_history' and type(args[0]) is bytes
            and args[0].startswith(GROUP_PREFIX))
