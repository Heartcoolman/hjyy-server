"""TW StuffService discard / throw / bulk recycle routes."""
from uuid import uuid4

from hjyy.services import bag_disposal
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from .registry import Method


async def dispose(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if (world.players.get(guid) is not player or player.session is not session
                or session.state != 'IN_GAME'
                or player.pending):
            return
        props = player.actor.properties
        draft = props.snapshot(View.STORE)
        results = []
        if name == 'rpc_throw_stuff':
            err = bag_disposal.throw_one(draft, world.tw, args[0])
            action = bag_disposal.THROW
        elif name == 'rpc_discard_stuff':
            err = bag_disposal.throw_one(draft, world.tw, args[0])
            action = bag_disposal.DISCARD
        elif name == 'rpc_throw_stuff_multi':
            err, results = bag_disposal.throw_multi(draft, world.tw, args[0])
            action = bag_disposal.THROW
        else:
            err, results = bag_disposal.sell_multi(draft, world.normal_items, args[0])
            action = bag_disposal.SELL
        receipt = None
        if err == bag_disposal.OK:
            def apply(state):
                if 'gold' in draft.get('base', {}):
                    state['base']['gold'] = draft['base']['gold']
                old, new = state[NORMAL_BAG], draft[NORMAL_BAG]
                for key in old.keys() - new.keys():
                    del old[key]
                for key, item in item_entries(new):
                    if key not in old:
                        old[key] = item
                    else:
                        old[key]['wrap_count'] = item['wrap_count']
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            if err == bag_disposal.OK:
                await world.flush_owner(player)
            if name in ('rpc_throw_stuff_multi', 'rpc_sell_stuff_multi'):
                if err == bag_disposal.OK:
                    for _ in results:
                        await session.reply('rpc_stuff_operation_back',
                                            action, bag_disposal.OK, {})
                else:
                    await session.reply('rpc_stuff_operation_back', action, err, {})
            else:
                await session.reply('rpc_stuff_operation_back', action, err, {})
        if receipt is not None:
            await session.app.db.delivered(receipt)


ROUTES = {
    'rpc_throw_stuff': Method(dispose, (1,), 'catalog'),
    'rpc_discard_stuff': Method(dispose, (1,), 'catalog'),
    'rpc_throw_stuff_multi': Method(dispose, (1,), 'catalog'),
    'rpc_sell_stuff_multi': Method(dispose, (1,), 'catalog'),
}
