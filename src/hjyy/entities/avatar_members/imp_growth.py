"""TW imp_skill_panel, skill_service and skill_upgrade_handler."""
from uuid import uuid4

from hjyy.services import growth
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method


async def upgrade(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        quick = name == 'skill_quick_enhance'
        draft = player.actor.properties.snapshot(View.OWNER)
        err = growth.enhance(draft, world.tw, args[0], quick=quick)
        data = {}
        if err == growth.OK:
            def apply(state):
                state['skills'] = draft['skills']
                if 'gold' in draft['base']:
                    state['base']['gold'] = draft['base']['gold']
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, apply)
            if not quick:
                data['ID'] = args[0]
        async with movement_delivery(session):
            if err == growth.OK:
                await world.flush_owner(player)
            event = 'quick_enhance_all' if quick else 'enhance'
            await session.reply('rpc_skill_manager', event, err, data)
        if err == growth.OK:
            await session.app.db.delivered(receipt)


ROUTES = {name: Method(upgrade, (1,), 'catalog')
          for name in ('skill_enhance', 'skill_quick_enhance')}
