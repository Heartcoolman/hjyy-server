"""江湖匪患 and 世界首领 C2S handlers (TW 63.1.1.79). Server-only draft.

Client evidence: imp_bandit_boss / bandit_boss_service and imp_world_boss /
world_boss_service / new_map_boss_auction_service; every call is positional. The
piaomiaolu_* routes stay in imp_piaomiaolu.
"""
from hjyy.services import bandit_boss, world_boss
from .registry import Method


async def request(session, name, args):
    world = getattr(session.app, 'world', None)
    if world is None:
        return
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session or session.state != 'IN_GAME':
        return
    service = bandit_boss if name.startswith('bandit_boss_') else world_boss
    async with player.lock:
        if (world.players.get(session.entity.guid) is not player or player.session is not session
                or player.pending or session.state != 'IN_GAME'):
            return
        await service.request(world, player, name, args)


ROUTES = {
    name: Method(request, (arity,), 'catalog')
    for name, arity in (
        ('bandit_boss_get_current_state', 0), ('bandit_boss_get_boss_info', 0),
        ('bandit_boss_get_damage_info', 1), ('rpc_world_boss_fetch_boss_info', 0),
        ('rpc_world_boss_xbb_interact_with_npc', 0), ('world_boss_auction_bid', 4))
}
