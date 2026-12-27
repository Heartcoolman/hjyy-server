"""TW 63.1.1.79 currency exchange RPC handler. server-only draft."""
from hjyy.services import day_play, money_exchange, trade
from .registry import Method


async def handle_exchange(session, name, args):
    async with day_play.owner(session, 'base', name) as player:
        if player is None:
            return
        seen = []

        def operate(state):
            return money_exchange.exchange(state, session.app.world.tw, *args, gaps=seen)

        receipts, err, data = await trade.settle_wallet_locked(player, name, args, operate)
        await trade.deliver(session, player, receipts, [('rpc_money_exchange_back', err, data)])
        for reason in seen:
            session.app.gaps.record('money_exchange', name, reason, session=session)


ROUTES = {
    'rpc_money_exchange': Method(handle_exchange, (3,), 'catalog'),
}
