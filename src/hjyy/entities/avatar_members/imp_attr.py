"""AttrService:88 and CharacterService:140 each send a list of keys for self."""
from hjyy.services.attribute_panel import ATTR_REQUEST, CORE_REQUEST, AttributePanel
from hjyy.services.movement import movement_delivery
from .registry import Method


async def read_attributes(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        panel = player.view.attribute_panel or AttributePanel(config=getattr(session.app, 'config', None))
        async with movement_delivery(session):
            await world.flush_owner(player)
            reply = panel.query(player.actor.properties, world.tw, name, args[0])
            if reply is None:
                session.app.gaps.record('attribute_panel', name, 'invalid_keys', session=session)
                return
            await session.reply(*reply)
            player.view.attribute_panel = panel


ROUTES = {name: Method(read_attributes, (1,), 'catalog') for name in (ATTR_REQUEST, CORE_REQUEST)}
