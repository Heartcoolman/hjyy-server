"""Ordinary wardrobe plans and the independent public weapon switch."""
import time
from uuid import uuid4

from hjyy.services import dyeing
from hjyy.services.outfits import OutfitError
from .registry import Method


async def handle(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        weapon = name == 'rpc_equip_view_hide_weapon'
        now = int(time.time())
        reply = None

        def apply(state):
            nonlocal reply
            world.outfits.restore_live(state, now)
            if weapon:
                if type(args[0]) not in (int, bool) or args[0] not in (0, 1):
                    raise OutfitError('invalid_switch')
                state['equip_views']['hide_weapon'] = bool(args[0])
                reply = ('rpc_equip_view_hide_weapon_back', 0)
            else:
                reply = ('equips_do_event', dyeing.apply(world.tw, state, name, args))
            return b'appearance'

        try:
            receipt = await world.change_locked(player, uuid4().hex, apply)
        except OutfitError as exc:
            session.app.gaps.record('outfit', name, exc.reason, session=session)
            return
        await world.flush_owner(player)
        await session.reply(*reply)
        await session.app.db.delivered(receipt)


ROUTES = {
    'rpc_equip_view_hide_weapon': Method(handle, (1,), 'catalog'),
    'rpc_unlock_dyeing_plan': Method(handle, (2,), 'catalog'),
    'rpc_use_dyeing_plan': Method(handle, (2,), 'catalog'),
    'rpc_equip_view_dyeing': Method(handle, (3,), 'catalog'),
}
