"""TW NPC shop and ordinary bag recycling, both owner-only."""
import time
from uuid import uuid4

from hjyy.services.movement import movement_delivery
from hjyy.services.shop import OK, SHOP, buy, sell
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.schema import View
from .registry import Method


async def trade(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        # Preflight on a store copy under the same lock. Rejections create no receipt.
        props = player.actor.properties
        draft = props.snapshot(View.STORE)
        purchase = name == 'npcshop_buy'
        items = world.normal_items
        err = buy(draft, items, *args, int(time.time())) if purchase else sell(draft, items, *args)
        if err == OK:
            def apply(state):
                for k in ('gold', 'silver'):
                    if k in draft['base']:
                        state['base'][k] = draft['base'][k]
                old, new = state[NORMAL_BAG], draft[NORMAL_BAG]
                for key in old.keys() - new.keys():
                    del old[key]
                for key, item in new.items():
                    if key not in old:
                        old[key] = item
                    elif key != 'capacity':
                        old[key]['wrap_count'] = item['wrap_count']
                if purchase:
                    state[SHOP] = draft[SHOP]
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            if err == OK:
                scene = player.actor.body.spaceno
                await player.view.flush(world.candidates(scene, simulator=session.is_simulator),
                                        world.tables.get('scenes', scene))
            if purchase:
                # imp_npcshop:10 -> NpcshopService.rpc_buy:419 injects err.
                # common_quick_buy._on_rpc_buy:55 reads errcode directly.
                await session.reply('rpc_npcshop', 'buy', err, dict(errcode=err))
            else:
                # imp_stuffs:14, stuff_consts.ACTION_SELL_STUFF, StuffService:219.
                await session.reply('rpc_stuff_operation_back', 5, err, {})
        if err == OK:
            await session.app.db.delivered(receipt)


ROUTES = {name: Method(trade, (2,), 'catalog') for name in ('npcshop_buy', 'rpc_sell_stuff')}
