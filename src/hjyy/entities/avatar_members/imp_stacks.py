"""TW bag cleanup and explicitly selected stack consolidation."""
from uuid import uuid4

from hjyy.services import consumables, recovery, stacks
from hjyy.services.chapter import instance_key
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.schema import View
from .registry import Method


async def arrange(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        if name == 'rpc_use_stuff_multi':
            key = instance_key(args[0])
            props = player.actor.properties
            bag = props.snapshot_root(NORMAL_BAG, View.OWNER)
            item = bag.get(key) if isinstance(bag, dict) and type(key) is str else None
            if (not item and getattr(world, 'festivals', None)
                    and await world.festivals.retry_empty_box_locked(player, key, args[1])):
                return
            row = (world.tw.rows['stuff_items'].get(item.get('No'))
                   if isinstance(item, dict) else None)
            if row is not None and recovery.supports(world.tw, row):
                await recovery.use_locked(world, player, key, args[1], multi=True)
            elif row is not None and (row.get('item_box') or row.get('related_box_num')):
                await consumables.use_box_locked(world, player, key, args[1])
            else:
                # Preserve the existing recovery replies for unknown or other items.
                await recovery.use_locked(world, player, key, args[1], multi=True)
            return
        clear = name == 'rpc_clear_up_stuff'
        operation = stacks.compact if clear else stacks.organize
        items = world.normal_items
        props = player.actor.properties
        draft = props.snapshot(View.STORE)
        err = operation(draft, items, args[0])
        receipt = None
        if err == stacks.OK and draft != props.snapshot(View.STORE):
            def save(state):
                if operation(state, items, args[0]) != stacks.OK:
                    raise ValueError('Inconsistent item metadata')
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            # BagMain:1105 always releases its UI lock on action 6.
            extra = {'stuff_type': args[0]} if clear and not err else {}
            await session.reply('rpc_stuff_operation_back', stacks.CLEAR if clear else stacks.WRAP,
                                err, extra)
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {name: Method(arrange, (1,), 'catalog')
          for name in ('rpc_clear_up_stuff', 'rpc_force_wrap_stuffs')}
ROUTES['rpc_use_stuff_multi'] = Method(arrange, (2,), 'catalog')
