"""Instance interactive trap C2S (TW 63.1.1.79).

hexm/client/gui/controller/dungeon/simple_interact_ui.py:91 sends
rpc_instance_press_interactive_trap(trap_id), one positional argument (catalog
idx 1107425692). trap_id is the one received in rpc_trigger_interactive_trap.
"""
from hjyy.services import world_traps
from hjyy.services.movement import movement_delivery
from .registry import Method


async def press(session, name, args):
    world = getattr(session.app, 'world', None)
    if world is None:
        return
    player = world.players.get(session.entity.guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if (world.players.get(session.entity.guid) is not player
                or player.session is not session):
            return
        async with movement_delivery(session):
            await world_traps.press_interactive(world, player, args[0])


ROUTES = {'rpc_instance_press_interactive_trap': Method(press, (1,), 'catalog')}
