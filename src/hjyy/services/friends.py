"""TW FriendService. All events are private to the two local characters."""
import asyncio
import sqlite3
import time

from hjyy.storage import chat as conversations, friends as store
from . import chat_contract as c, chat_social
from .chat import roster
from .chat_gateway import DELIVERY_TIMEOUT


_EVENTS = {
    'rpc_get_recommend_friends': c.RECOMMEND,
    'friend_find_people': c.FIND,
    'friend_send_friend_request': c.REQUEST,
    'friend_add_friend': c.ADD,
    'friend_remove_friend_request': c.DISMISS,
    'friend_remove_friend': c.REMOVE,
    'friend_add_blacklist': c.ADD_BLACKLIST,
    'friend_remove_blacklist': c.REMOVE_BLACKLIST,
}


def _event(kind, data, status=c.FRIEND_OK):
    return dict(event=kind, errcode=status, data=data)


async def _deliver(world, peer, events, *, refresh=False):
    if peer is None or not (events or refresh):
        return
    player = world.players.get(peer.guid)
    if player is None:
        return
    try:
        async with asyncio.timeout(DELIVERY_TIMEOUT), player.lock:
            # A delayed application is for a persistent ID, never for a reused GUID.
            session = player.session
            if (world.players.get(peer.guid) is not player or session.state != 'IN_GAME'
                    or session.session_id != peer.session_id or session.char.id != peer.pid):
                return
            if refresh:
                await chat_social.refresh(session)
            for event in events:
                await session.reply('friend_do_event', event)
    except (OSError, EOFError, sqlite3.Error):
        world.app.counters['friend_delivery_failed'] += 1


async def _presence(world, peers, contacts, pid, kind):
    event = _event(kind, dict(id=world.app.codec.wire(pid)))
    await asyncio.gather(*(_deliver(world, peers[other], [event])
                           for other in contacts if other in peers))


async def online(world, player):
    """Only first world entry counts. Loading a second scene is not another login."""
    app, pid = world.app, player.session.char.id
    async with world.friends_lock:
        peers = roster(world, include_loading=True)
        owner = peers.get(pid)
        if not owner or owner.session_id != player.session.session_id or player.friends_ready:
            return
        try:
            rows = await app.db.chat(store.friends, app.config.server_id, pid)
            recent = await app.db.chat(conversations.recent_profiles, app.config.server_id, pid)
        except sqlite3.Error:
            app.counters['friend_storage_failed'] += 1
            return
        player.friends_ready = True
        events = []
        if rows:
            data = {app.codec.wire(k): chat_social.info(k, v, peers, app.codec)
                    for k, v in rows.items()}
            events.append(_event(c.INIT, data))
        events.extend(_event(c.SET_HISTORY, chat_social.info(k, v, peers, app.codec))
                      for k, v in recent.items())
        await asyncio.gather(_deliver(world, owner, events),
                             _presence(world, peers, rows, pid, c.LOGIN))


async def offline(world, player):
    """Called after removal from the world, while the character is still reserved."""
    pid = player.session.char.id
    async with world.friends_lock:
        try:
            contacts = await world.app.db.chat(store.logout, pid, int(time.time()))
        except sqlite3.Error:
            world.app.counters['friend_storage_failed'] += 1
            return
        await _presence(world, roster(world, include_loading=True), contacts, pid, c.LOGOUT)


async def _directory(app, pid, peers, event, value):
    sex = nickname = exact = None
    if event == c.RECOMMEND:
        if type(value) is not int or value not in (0, 1, 2):
            return _event(event, [], c.WRONG_PARAMS)
        sex = value
    else:
        try:
            nickname = value.decode('utf-8') if type(value) is bytes else value
        except UnicodeError:
            return _event(event, [], c.WRONG_PARAMS)
        if type(nickname) is not str or not nickname.strip():
            return _event(event, [], c.WRONG_PARAMS)
        try:
            exact = app.codec.parse(nickname)
        except ValueError:
            pass
    limits = app.world.tw.get('friends', 1)
    rows = await app.db.chat(store.directory, app.config.server_id, pid, set(peers),
                             int(time.time()), limits['forbid_days'], sex, nickname, exact)
    data = []
    for target, base in rows.items():
        info = chat_social.info(target, base, peers, app.codec)
        # Both panels use Mongo-style _id. The contacts list uses id.
        info['_id'] = info.pop('id')
        info['server_hostnum'] = info['hostnum']
        data.append(info)
    return _event(event, data)


async def _change(world, peers, owner, target, event, *, command=False):
    app, pid = world.app, owner.pid
    result = await app.db.chat(store.change, app.config.server_id, pid, target,
                               event, world.tw.get('friends', 1), int(time.time()))
    me, other = app.codec.wire(pid), app.codec.wire(target)
    if result.status != c.FRIEND_OK:
        if command:
            raise ValueError('contact_rejected')
        # The TW client unconditionally edits its list on events 10/11/26.
        # A stale, rejected update must not look like a successful edit.
        if event in (c.ADD_BLACKLIST, c.REMOVE_BLACKLIST, c.DISMISS) and result.status < 10000:
            await _deliver(world, owner, [], refresh=True)
        else:
            # Recommend:461 marks any pid as sent, even when the request failed.
            await _deliver(world, owner, [_event(event, {}, result.status)])
        return
    mine, theirs = [], []
    if event == c.REQUEST:
        mine.append(_event(c.REQUEST, dict(pid=other)))
        theirs.append(_event(c.REQUESTED, dict(pid=me, nickname=result.people[pid]['nickname'])))
    elif event == c.ADD:
        mine.append(_event(c.ADD, chat_social.info(target, result.people[target], peers, app.codec)))
        theirs.append(_event(c.ADDED, chat_social.info(pid, result.people[pid], peers, app.codec)))
    if pid in result.cleared:
        mine.append(_event(c.DISMISS, dict(pid=other)))
    if target in result.cleared:
        theirs.append(_event(c.DISMISS, dict(pid=me)))
    if result.removed:
        mine.append(_event(c.REMOVE, dict(id=other)))
        theirs.append(_event(c.REMOVED, dict(id=me)))
    if event == c.ADD_BLACKLIST and not command:
        mine.append(_event(event, chat_social.info(target, result.people[target], peers, app.codec)))
    if event == c.REMOVE_BLACKLIST and not command:
        mine.append(_event(event, dict(pid=other)))
    # Always publish refreshed owner properties before a UI callback reads them.
    await asyncio.gather(
        _deliver(world, owner, mine, refresh=pid in result.cleared
                 or event in (c.ADD_BLACKLIST, c.REMOVE_BLACKLIST)),
        _deliver(world, peers.get(target), theirs, refresh=target in result.cleared
                 or event == c.REQUEST))


async def block(session, target, enabled):
    """The console and the native dialog enforce the same bilateral transition."""
    world = session.app.world
    async with world.friends_lock:
        peers = roster(world, include_loading=True)
        owner = peers.get(session.char.id)
        if owner is None or owner.session_id != session.session_id:
            raise ValueError('not_online')
        await _change(world, peers, owner, target,
                      c.ADD_BLACKLIST if enabled else c.REMOVE_BLACKLIST, command=True)


async def handle(session, name, args):
    app, event = session.app, _EVENTS[name]
    world = app.world
    # Hold no player lock across delivery to somebody else. Serialized mutations
    # keep a simultaneous approval and block in their SQLite commit order.
    async with world.friends_lock:
        peers = roster(world, include_loading=True)
        owner = peers.get(session.char.id)
        if owner is None or owner.session_id != session.session_id:
            return
        try:
            if event in (c.RECOMMEND, c.FIND):
                answer = await _directory(app, owner.pid, peers, event, args[0])
                await _deliver(world, owner, [answer])
                return
            if len(args) > 1 and (type(args[1]) is not int or args[1] != app.config.server_id):
                await _deliver(world, owner, [_event(event, {}, c.CROSS_SERVER)])
                return
            try:
                target = app.codec.parse(args[0])
            except ValueError:
                await _deliver(world, owner, [_event(event, {}, c.SEND_ERRORS['invalid_target'])])
                return
            await _change(world, peers, owner, target, event)
        except sqlite3.Error:
            app.counters['friend_storage_failed'] += 1
            session.log('protocol', event='friend_rejected', reason='storage_unavailable')
