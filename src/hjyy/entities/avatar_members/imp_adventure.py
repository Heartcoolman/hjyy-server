"""Taiwan 63.1.1.79 adventure_service.py:128 and mining.py:271,437."""
from hjyy.services import adventure, dungeon_interactions, task_collection
from hjyy.services import p11_battlefield as pvp, p11_treasure_guild_war as wars
from . import imp_p9_jianghu
from .registry import Method


async def request(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    if name == 'adventure_confirm_trig' and args[0] != adventure.IDX:
        return await imp_p9_jianghu.handle(session, name, args)
    if name == 'rpc_abandon_collect' and (await dungeon_interactions.request(session, name, args)
            or await pvp.intercept(session, name, args)
            or await wars.collect_force(session, name, args) or await wars.abandon_collection(world, player)):
        return
    if name == 'rpc_abandon_collect':
        from . import imp_life_craft
        if await imp_life_craft.abandon(session):
            return
    if not world.adventure_npc:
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
