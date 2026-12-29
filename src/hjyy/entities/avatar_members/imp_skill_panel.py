"""TW function_unlock_service, gameplay_opening_service and skill_panel_handler."""
from uuid import uuid4

from hjyy.services import skill_panel
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


async def panel(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        props = player.actor.properties
        value, = args
        if name == 'rpc_gameplay_open_one':
            state = {k: props.snapshot_root(k, View.OWNER) for k in (
                'base', 'skills', 'tasks_finish_map', 'gameplay_opening') if props.has_root(k)}
            if not skill_panel.can_acknowledge(world.tw, state, value):
                return

            def acknowledge(draft):
                # gameplay_opening_service:154-173 acknowledges exactly one
                # button. A previous xiulian_record need not contain has_open.
                opening = draft.setdefault('gameplay_opening', {})
                opening.setdefault('has_open', {})[value] = True
                return b'notice'

            receipt = await world.change_locked(player, uuid4().hex, acknowledge)
            async with movement_delivery(session):
                await world.flush_owner(player)
            await session.app.db.delivered(receipt)
            if value == skill_panel.PURIFY:
                await skill_panel.purify_hint_locked(world, player)
            return

        slots = props.snapshot_root('skills', View.OWNER)['slot']
        base = props.snapshot_root('base', View.OWNER)
        err = skill_panel.slot_error(world.tw, base, slots, value)
        receipt = None
        if not err and slots != value:
            def save(draft):
                draft['skills']['slot'] = list(value)
                return b'slot_confirm'

            receipt = await world.change_locked(player, uuid4().hex, save)
            slots = value
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            await session.reply('rpc_skill_manager', 'slot_confirm', err, {'__slot': slots})
        if receipt:
            await session.app.db.delivered(receipt)


ROUTES = {name: Method(panel, (1,), 'catalog')
          for name in ('skill_slot_confirm', 'rpc_gameplay_open_one')}
