"""TW 63.1.1.79 currency exchange RPC handler. server-only draft."""
from uuid import uuid4

from hjyy.services import money_exchange
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


async def handle_exchange(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        to_type, from_type, from_num = args
        seen = []
        draft = player.actor.properties.snapshot(View.STORE)
        err, data = money_exchange.exchange(draft, world.tw, to_type, from_type, from_num, gaps=seen)
        receipt = None
        if err == money_exchange.OK:
            def save(state):
                code, _ = money_exchange.exchange(state, world.tw, to_type, from_type, from_num)
                if code != money_exchange.OK:
                    raise ValueError('Inconsistent money exchange state')
                return b'money_exchange'

            receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            if receipt is not None:
                await world.flush_owner(player)
            await session.reply('rpc_money_exchange_back', err, data)
        if receipt is not None:
            await session.app.db.delivered(receipt)
        for reason in seen:
            session.app.gaps.record('money_exchange', name, reason, session=session)


ROUTES = {
    'rpc_money_exchange': Method(handle_exchange, (3,), 'catalog'),
}
