"""Settlement identity for the serial Gate reader. See docs/tw_chamber.md."""

OPERATIONS = frozenset(('npcshop_buy', 'rpc_sell_stuff', 'chamber_buy',
                        'chamber_sell', 'chamber_batch_buy'))
_RESULTS = frozenset(name.encode('ascii') for name in OPERATIONS)


def claim_locked(player, name):
    """Claim one decoded request, including rejections, before checking inventory."""
    session = player.session
    if not player.lock.locked() or name not in OPERATIONS or session.frame_number <= 0:
        raise RuntimeError('Trade outside a locked request')
    if session.frame_number <= session.last_trade_frame:
        session.log('protocol', event='trade_repeat', rpc_name=name)
        return None
    session.last_trade_frame = session.frame_number
    return f'trade.{session.session_id}.{session.frame_number}'


async def settle_locked(world, player, operation, apply):
    """Commit once. Only the isolated lab terminal can arm a one-shot delivery test."""
    session = player.session
    receipt = await world.change_locked(player, operation, apply)
    mode, session.trade_probe = session.trade_probe, None
    if mode == 'repeat':
        repeated = await world.change_locked(player, operation, apply)
        if repeated != receipt or player.actor.properties.revision != receipt.revision:
            raise RuntimeError('Repeated trade changed the committed result')
        session.log('protocol', event='trade_repeat_confirmed', revision=receipt.revision)
    elif mode == 'lost':
        session.log('protocol', event='trade_reply_interrupted', revision=receipt.revision)
        raise ConnectionError('Local settlement test')
    return receipt


async def confirm_snapshot(session, entity_id, revision):
    """A fresh owner snapshot supersedes replies lost on an earlier connection."""
    db = session.app.db
    recovered = 0
    for receipt in await db.pending(entity_id):
        if (receipt.operation.startswith('trade.') and receipt.result in _RESULTS
                and receipt.revision <= revision):
            await db.delivered(receipt)
            recovered += 1
    if recovered:
        session.log('protocol', event='trade_recovered', count=recovered, revision=revision)
