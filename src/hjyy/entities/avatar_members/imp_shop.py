"""TW 63.1.1.79 NPC shop and ordinary bag recycling, both owner-only. server-only draft."""
import time

from hjyy.services import equipment, trades
from hjyy.services.movement import movement_delivery
from hjyy.services.shop import OK, SHOP, TOKENS, buy, sell, token_wallet
from hjyy.services.item_routing import apply_stacks
from hjyy.sync.schema import View
from .registry import Method


async def trade(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if (world.players.get(guid) is not player or player.session is not session
                or session.state != 'IN_GAME' or player.pending):
            return
        operation = trades.claim_locked(player, name)
        if operation is None:
            return
        # Preflight on a store copy under the same lock. Rejections create no receipt.
        props = player.actor.properties
        draft = props.snapshot(View.STORE)
        purchase = name == 'npcshop_buy'
        items = world.normal_items
        if purchase:
            draft['base']['school'] = player.actor.body.school
            err = buy(draft, items, *args, int(time.time()), body=player.actor.body)
        else:
            err = sell(draft, items, *args)
        if err == OK:
            def apply(state):
                for k in ('gold', 'silver'):
                    if k in draft['base']:
                        state['base'][k] = draft['base'][k]
                apply_stacks(state, draft)
                if purchase:
                    state[SHOP] = draft[SHOP]
                    row = items.data.get('npcshop_items', args[0])
                    token = row['currency_type']
                    if token in TOKENS:
                        wallet, field = token_wallet(state, token)
                        quoted, _ = token_wallet(draft, token)
                        wallet[field] = quoted[field]
                        if row['prop_equip_no'] in items.data.rows['equips']:
                            # Preserve transient fields of pre-existing instances.
                            bag = state[equipment.BAG]
                            for key in draft[equipment.BAG].keys() - bag.keys():
                                bag[key] = draft[equipment.BAG][key]
                return name.encode('ascii')

            receipt = await trades.settle_locked(world, player, operation, apply)
        async with movement_delivery(session):
            if err == OK:
                await world.flush_owner(player)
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
