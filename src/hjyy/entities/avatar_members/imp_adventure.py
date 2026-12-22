"""Taiwan 63.1.1.79 adventure_service.py:128 and mining.py:271,437."""
from hjyy.services import adventure, task_collection
from .registry import Method


async def request(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session or not world.adventure_npc:
        return
    async with player.lock:
        if session.state != 'IN_GAME' or world.players.get(guid) is not player or player.pending:
            return
        if name == 'adventure_confirm_trig':
            reason = await adventure.confirm_locked(world, player, *args)
        elif name == 'collect_in_task':
            reason = await task_collection.begin_locked(world, player, *args)
        else:
            reason = await task_collection.abandon_locked(world, player, *args)
        if reason:
            session.app.gaps.record('adventure', name, reason, session=session)


ROUTES = {
    'adventure_confirm_trig': Method(request, (1, 2), 'catalog'),
    'collect_in_task': Method(request, (1,), 'catalog'),
    'rpc_abandon_collect': Method(request, (0, 1), 'catalog'),
}
