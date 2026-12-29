"""Owner-only TW friend bookmarks. Events and errors match friend_consts.py."""
import asyncio
import sqlite3

from hjyy.storage import friend_groups as store
from . import chat_social
from .chat import roster
from .chat_gateway import DELIVERY_TIMEOUT

ERR_OK = store.ERR_OK
ERR_NOT_HAS_FRIEND = store.ERR_NOT_HAS_FRIEND
ERR_HAS_GROUP = store.ERR_HAS_GROUP
ERR_NOT_HAS_GROUP = store.ERR_NOT_HAS_GROUP
ERR_GROUP_LIMIT = store.ERR_GROUP_LIMIT
ERR_HAS_IN_GROUP = store.ERR_HAS_IN_GROUP
ERR_WRONG_PARAMS = store.ERR_WRONG_PARAMS
ERR_GROUP_NICKNAME_LIMIT = store.ERR_GROUP_NICKNAME_LIMIT

_EVENTS = {
    'friend_add_group': 13,
    'friend_remove_group': 14,
    'friend_enter_group': 15,
    'friend_exit_group': 16,
    'friend_change_group_name': 29,
    'friend_change_groups_pos': 30,
    'friend_edit_group': 34,
}


async def _deliver(world, owner, event, status, data, *, refresh=False):
    player = world.players.get(owner.guid)
    if player is None:
        return
    try:
        async with asyncio.timeout(DELIVERY_TIMEOUT), player.lock:
            session = player.session
            if (world.players.get(owner.guid) is not player or session.state != 'IN_GAME'
                    or session.session_id != owner.session_id or session.char.id != owner.pid):
                return
            if refresh:
                await chat_social.refresh(session)
            await session.reply('friend_do_event', dict(event=event, errcode=status, data=data))
    except (OSError, EOFError, sqlite3.Error):
        world.app.counters['friend_delivery_failed'] += 1


async def _apply(app, world, pid, name, args):
    db, codec = app.db, app.codec
    if name == 'friend_add_group':
        limit = world.tw.get('friends', 1)['group_limit']
        return await db.chat(store.add, pid, args[0], limit)
    if name == 'friend_remove_group':
        return await db.chat(store.remove, pid, args[0])
    if name == 'friend_change_group_name':
        return await db.chat(store.change_name, pid, args[0], args[1])
    if name == 'friend_change_groups_pos':
        return await db.chat(store.change_pos, pid, args[0])
    if name == 'friend_enter_group':
        return await db.chat(store.enter, pid, args[0], args[1], codec)
    if name == 'friend_exit_group':
        return await db.chat(store.exit, pid, args[0], args[1], codec)
    return await db.chat(store.edit, pid, args[0], args[1], args[2], codec)


async def handle(session, name, args):
    app, world = session.app, session.app.world
    event = _EVENTS[name]
    # Mutations and their property refresh are serialized with friend changes.
    async with world.friends_lock:
        peers = roster(world, include_loading=True)
        owner = peers.get(session.char.id)
        if owner is None or owner.session_id != session.session_id:
            return
        try:
            status, data = await _apply(app, world, owner.pid, name, args)
        except sqlite3.Error:
            app.counters['friend_storage_failed'] += 1
            session.log('protocol', event='friend_group_rejected', reason='storage_unavailable')
            return
        # Never expose a bookmark update before SQLite commits and props refresh.
        # TW friend_popup_create_group:208 sends edit_group, but
        # FriendService.friend_do_event:860 never dispatches E_EDIT_GROUP.
        # The popup listens for ENTER/EXIT (228/237) and refreshes the
        # friend list on close (353–355). Send one callback after the props.
        if name == 'friend_edit_group' and not session.is_simulator:
            event = _EVENTS['friend_enter_group' if args[1] else 'friend_exit_group']
        await _deliver(world, owner, event, status, data, refresh=status == ERR_OK)
