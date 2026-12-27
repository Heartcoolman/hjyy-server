"""TW chamber events. Replies and counters belong to the caller only. server-only draft."""
import time
from uuid import uuid4

from hjyy.services import chamber, level_cap, trades
from hjyy.services.movement import movement_delivery
from hjyy.services.item_routing import apply_stacks
from hjyy.sync.schema import View
from .registry import Method


async def request(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if (world.players.get(guid) is not player or player.session is not session
                or session.state != 'IN_GAME' or player.pending):
            return
        event = name.removeprefix('chamber_')
        trade = name in trades.OPERATIONS
        if trade:
            operation = trades.claim_locked(player, name)
            if operation is None:
                return
        props = player.actor.properties
        draft = props.snapshot(View.STORE)
        before = draft.get(chamber.BOOK)
        config, now = session.app.config, int(time.time())
        if getattr(config, 'server_open_ts', None) is not None or getattr(config, 'level_cap', None):
            level = level_cap.realm_cap(world.tw, config, now)
        else:
            level = props.snapshot_root('base', View.OWNER).get('server_level', 1)
        err, data = chamber.handle(draft, world.normal_items, event, args, now, server_level=level)
        receipt = None
        if not err and (trade or before != draft.get(chamber.BOOK)):
            def apply(state):
                state[chamber.BOOK] = draft[chamber.BOOK]
                if trade:
                    state['base']['gold'] = draft['base']['gold']
                    apply_stacks(state, draft)
                return name.encode('ascii')

            if trade:
                receipt = await trades.settle_locked(world, player, operation, apply)
            else:
                receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            await session.reply('chamber_event', event, err, data)
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {f'chamber_{event}': Method(request, (arity,), 'catalog') for event, arity in (
    ('find_by_no', 1), ('find_by_type', 1), ('buy', 3), ('sell', 3), ('batch_buy', 1),
)}
