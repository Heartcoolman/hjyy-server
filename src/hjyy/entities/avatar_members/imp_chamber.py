"""TW chamber events. Replies and counters belong to the caller only."""
import time
from uuid import uuid4

from hjyy.services import chamber, diamonds, trades
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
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
        draft = player.actor.properties.snapshot(View.STORE)
        before = draft.get(chamber.BOOK)
        err, data = chamber.handle(draft, world.normal_items, event, args, int(time.time()))
        receipt = None
        if not err and (trade or before != draft.get(chamber.BOOK)):
            def apply(state):
                state[chamber.BOOK] = draft[chamber.BOOK]
                if trade:
                    state['base']['gold'] = draft['base']['gold']
                    # Keep transient per-instance metadata on existing stacks.
                    for root in (NORMAL_BAG, diamonds.BAG):
                        old, new = state[root], draft[root]
                        for key in old.keys() - new.keys():
                            del old[key]
                        for key, stack in item_entries(new):
                            if key in old:
                                old[key]['wrap_count'] = stack['wrap_count']
                            else:
                                old[key] = stack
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
