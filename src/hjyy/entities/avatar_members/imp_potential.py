"""Owner-only TW potential allocation RPCs and committed property updates."""
from uuid import uuid4

from hjyy.services import potential
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from .registry import Method

_EVENTS = {
    'allocate_potential': potential.E_ALLOCATE_POTENTIAL,
    'exp_to_potential': potential.E_EXP_TO_POTENTIAL,
    'open_potential_plan': potential.E_OPEN_POTENTIAL_PLAN,
    'use_potential_plan': potential.E_USE_POTENTIAL_PLAN,
    'wash_potenttial_plan': potential.E_WASH_POTENTIAL_PLAN,
}
_BASE_FIELDS = (
    'diamond', 'free_diamond', 'total_potential_point', 'potential_point',
    'potential_plan', 'open_potential_plan', 'used_potential_plan',
    'last_potential_plan', 'wash_time', 'exp_potential', 'gold', 'exp',
)


async def handle(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        draft = player.actor.properties.snapshot(View.OWNER)
        if name == 'allocate_potential':
            err = potential.allocate(draft, world.tw, args[0], args[1])
        elif name == 'exp_to_potential':
            err = potential.exchange_exp(draft, world.tw, args[0])
        elif name == 'open_potential_plan':
            err = potential.open_plan(draft, world.tw, args[0])
        elif name == 'use_potential_plan':
            err = potential.use_plan(draft, world.tw, args[0])
        else:
            err = potential.wash_plan(draft, world.tw, args[0])
        event = _EVENTS[name]
        receipt = None
        if err == potential.ERR_OK:
            def apply(state):
                for field in _BASE_FIELDS:
                    if field in draft['base']:
                        state['base'][field] = draft['base'][field]
                if name == 'wash_potenttial_plan' and NORMAL_BAG in state and NORMAL_BAG in draft:
                    # Preserve server metadata on retained stacks; delete only exhausted ones.
                    old, new = state[NORMAL_BAG], draft[NORMAL_BAG]
                    for key in old.keys() - new.keys():
                        del old[key]
                    for key, stack in item_entries(new):
                        if key in old:
                            old[key]['wrap_count'] = stack['wrap_count']
                        else:
                            old[key] = stack
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            if err == potential.ERR_OK:
                await world.flush_owner(player)
            await session.reply('rpc_potential_do_event',
                                {'event': event, 'errcode': err, 'data': {}})
        if err == potential.ERR_OK:
            await session.app.db.delivered(receipt)


ROUTES = {
    'allocate_potential': Method(handle, (2,), 'catalog'),
    'exp_to_potential': Method(handle, (1,), 'catalog'),
    'open_potential_plan': Method(handle, (1,), 'catalog'),
    'use_potential_plan': Method(handle, (1,), 'catalog'),
    'wash_potenttial_plan': Method(handle, (1,), 'catalog'),
}
