"""TW imp_jingmai and jingmai_main owner-only meridian RPCs."""
from uuid import uuid4

from hjyy.services import jingmai
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


async def handle(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        # Progression recalculates on the draft. OWNER hides acupoints and
        # rewrites numeric secret-book refine IDs to presentation strings.
        # Only the validated meridian changes below are copied back.
        draft = player.actor.properties.snapshot(View.STORE)
        if name == 'rpc_jm_line_exp_by_stuff':
            err = jingmai.line_exp_by_stuff(
                draft, world.tw, args[0], args[1], args[2], args[3])
        elif name == 'rpc_jm_unlock':
            err = jingmai.unlock(draft, world.tw, args[0], args[1])
        elif name == 'rpc_jm_upgrade':
            err = jingmai.upgrade(draft, world.tw, args[0], args[1])
        elif name == 'rpc_jm_switch':
            err = jingmai.switch(draft, world.tw, args[0], args[1], args[2])
        else:
            err = jingmai.check_group_lock_status(draft, world.tw, args[0])
        receipt = None
        if err == jingmai.ERR_OK:
            def apply(state):
                state[jingmai.DATA] = draft[jingmai.DATA]
                if jingmai.BAG in draft:
                    old, new = state.get(jingmai.BAG), draft[jingmai.BAG]
                    if isinstance(old, dict) and isinstance(new, dict):
                        for key in old.keys() - new.keys():
                            del old[key]
                        for key, stack in new.items():
                            if key in old and isinstance(old[key], dict) and isinstance(stack, dict):
                                old[key].update(stack)
                            else:
                                old[key] = stack
                    else:
                        state[jingmai.BAG] = new
                if 'gold' in draft.get('base', {}):
                    state['base']['gold'] = draft['base']['gold']
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            if err == jingmai.ERR_OK:
                await world.flush_owner(player)
            if name == 'rpc_jm_line_exp_by_stuff':
                await session.reply(name, err, [args[0], args[1]])
            elif name in ('rpc_jm_unlock', 'rpc_jm_upgrade'):
                await session.reply(name, err, [args[0], args[1]])
            elif name == 'rpc_jm_switch':
                await session.reply(name, err, {
                    0: args[0], 1: args[1], 2: args[2],
                })
            else:
                await session.reply(name, err, [args[0]])
        if err == jingmai.ERR_OK:
            await session.app.db.delivered(receipt)


ROUTES = {
    'rpc_jm_line_exp_by_stuff': Method(handle, (4,), 'catalog'),
    'rpc_jm_unlock': Method(handle, (2,), 'catalog'),
    'rpc_jm_upgrade': Method(handle, (2,), 'catalog'),
    'rpc_jm_switch': Method(handle, (3,), 'catalog'),
    'rpc_jm_check_group_lock_status': Method(handle, (1,), 'catalog'),
}
