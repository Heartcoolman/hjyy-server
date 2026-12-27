"""TW story_collect toy box. Owner-only replies and committed bag updates."""
from uuid import uuid4

from hjyy.services import b3_scene_interact, toy_collect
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
        draft = player.actor.properties.snapshot(View.STORE)
        if name == 'tianji_collect_toy':
            err = toy_collect.collect(draft, world.tw, args[0])
            receipt = None
            if err == toy_collect.ERR_OK:
                def apply(state):
                    state[toy_collect.TOYS] = draft[toy_collect.TOYS]
                    state[toy_collect.STORY] = draft[toy_collect.STORY]
                    # Keep transient per-instance metadata on existing stacks.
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
                if receipt:
                    await world.flush_owner(player)
                await session.reply('tianji_toy_do_event', {
                    'event': toy_collect.E_COLLECT_TOY, 'errcode': err})
            if receipt:
                await session.app.db.delivered(receipt)
            return
        changed = toy_collect.clear_notify(draft, world.tw, args[0])
        receipt = None
        if changed:
            def apply(state):
                state[toy_collect.STORY] = draft[toy_collect.STORY]
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            await session.reply('rpc_toy_collect_notify_back')
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {
    'rpc_interactcom_use_toy_stuff': Method(b3_scene_interact.request, (2,), 'catalog'),
    'rpc_use_toy_stuff': Method(b3_scene_interact.request, (1,), 'catalog'),
    'tianji_collect_toy': Method(request, (1,), 'catalog'),
    'clear_toy_collect_notify': Method(request, (1,), 'catalog'),
}
