"""Owner-only TW equipment operations, committed before the client callback."""
from uuid import uuid4

from hjyy.services import equip_upgrade as upgrade
from hjyy.services.movement import movement_delivery
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.equipment import BAG, WORN
from hjyy.sync.schema import View
from .registry import Method


async def operate(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if session.state != 'IN_GAME' or world.players.get(guid) is not player or player.pending:
            return
        draft = player.actor.properties.snapshot(View.STORE)
        err = upgrade.enhance(draft, world.tw, *args, multi=name.endswith('_multi'))
        # EquipEnhance:441–456. No fortune bonus without an evidenced active benefit.
        extra = (0,)
        receipt = None
        if not err:
            def save(state):
                state[BAG], state[WORN] = draft[BAG], draft[WORN]
                if 'gold' in draft['base']:
                    state['base']['gold'] = draft['base']['gold']
                # Preserve transient metadata on partially consumed stacks.
                old, new = state[NORMAL_BAG], draft[NORMAL_BAG]
                for key in old.keys() - new.keys():
                    del old[key]
                for key, stack in item_entries(new):
                    old[key]['wrap_count'] = stack['wrap_count']
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            action = upgrade.FAILED if err else upgrade.SUCCEED
            await session.reply(name + '_back', action, err, *extra)
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {name: Method(operate, (3,), 'catalog')
          for name in ('rpc_enhance_equip', 'rpc_enhance_equip_multi')}
