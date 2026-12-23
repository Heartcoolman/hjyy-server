"""TW StuffService.expand_capacity:1480 -> rpc_stuff_operation_back(action=7)."""
from uuid import uuid4

from hjyy.services import bag_expand
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method

ACTION_EXPAND_CAP = 7


async def expand(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if (world.players.get(guid) is not player or session.state != 'IN_GAME'
                or player.pending):
            return
        draft = player.actor.properties.snapshot(View.STORE)
        err = bag_expand.expand(draft, world.tw, args[0], args[1])
        receipt = None
        if err == bag_expand.OK:
            bag_root = bag_expand.TARGETS[args[0]][0]

            def apply(state):
                state[bag_root]['capacity'] = draft[bag_root]['capacity']
                state['base']['gold'] = draft['base']['gold']
                return b'expand_capacity'

            receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            # imp_stuffs:14, action=ACTION_EXPAND_CAP, StuffService.rpc_callback:219.
            await session.reply('rpc_stuff_operation_back', ACTION_EXPAND_CAP, err, {})
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {'rpc_expand_capacity': Method(expand, (2,), 'catalog')}
