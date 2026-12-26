"""TW title requests (TagService, imp_title.py).

Android verified: equip, unequip and title_add_equip_buff (docs/wave_android.md).
Other paths remain server-only draft."""
import time
from uuid import uuid4

from hjyy.services import title
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method

# RPC -> (title_consts event, argument types, operation)
_REQUESTS = {
    'title_add_title': (title.ADD_TITLE, (str,), None),
    'title_equip_title': (title.EQUIP, (int, str), title.equip_title),
    'title_unequip_title': (title.UNEQUIP, (int,), title.unequip_title),
    'title_add_equip_buff': (title.ADD_BUFF, (str,), title.set_equip_buff),
    'title_remove_equip_buff': (title.REMOVE_BUFF, (), title.remove_equip_buff),
    'title_set_play_info': (title.SET_PLAY, (int, int), title.set_play_info),
    'title_create_custom_title': (title.CREATE_CUSTOM, (str,), title.create_custom_title),
    'title_change_custom_title_name': (title.RENAME_CUSTOM, (str, str), title.rename_custom_title),
}


def _decode(kinds, args):
    """Wire strings arrive as UTF-8 bytes. Return None for any other shape."""
    if len(args) != len(kinds):
        return None
    values = []
    for kind, value in zip(kinds, args):
        if kind is str and type(value) is bytes:
            try:
                value = value.decode('utf-8')
            except UnicodeDecodeError:
                return None
        elif kind is not int or type(value) is not int:
            return None
        values.append(value)
    return values


async def _event(session, event, errcode, data):
    await session.reply('title_do_event', dict(event=event, errcode=errcode, data=data))


async def request(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        event, kinds, operation = _REQUESTS[name]
        values = _decode(kinds, args)
        if values is None:
            session.app.gaps.record('title', name, 'invalid_request', session=session)
            return
        if operation is None:
            # No unlock condition can be verified from the locked tables, so a
            # client-chosen id is never granted. Items and grant_title do that.
            session.app.gaps.record('title', name, 'unverifiable_unlock', session=session)
            async with movement_delivery(session):
                await _event(session, event, title.NOT_GOT, {})
            return
        draft = player.actor.properties.snapshot(View.STORE)
        errcode, data = operation(draft, world.tw, *values, int(time.time()))
        if errcode is None:
            session.app.gaps.record('title', name, 'invalid_request', session=session)
            return
        if errcode != title.OK:
            async with movement_delivery(session):
                await _event(session, event, errcode, data)
            return

        def apply(state):
            state[title.ROOT] = draft[title.ROOT]
            return b'title'

        receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            # Nearby players receive the public fields from their own watch tick.
            await world.flush_owner(player)
            await _event(session, event, errcode, data)
        await session.app.db.delivered(receipt)


ROUTES = {name: Method(request, (len(kinds),), 'catalog')
          for name, (_, kinds, _) in _REQUESTS.items()}
