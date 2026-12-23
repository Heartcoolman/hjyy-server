"""Team dungeon entry, vote, roll and reward-count C2S handlers (TW 63.1.1.79).

Client evidence:
- `hexm/client/net/entities/avatar_members/imp_space.py` / `imp_instance.py` C2S sites,
  verified arities from `RpcCatalog` (all positional, zero keyword arguments):
  apply_enter_space(spaceno, spaceid, cntl_info), rpc_fuben_vote_result(vote_id, result),
  apply_exit_from_team_dungeon(), apply_back_to_fuben_space(space_id),
  rpc_roll_vote_result(vote_id, vote_type), instance_team_get_teammate_boss_reward_num().
"""
from .registry import Method


def _manager(session):
    world = getattr(session.app, 'world', None)
    return getattr(world, 'dungeons', None) if world is not None else None


async def handle(session, name, args):
    manager = _manager(session)
    if manager is None:
        return
    if name == 'apply_enter_space':
        spaceno, spaceid, cntl_info = args
        await manager.apply_enter(session, spaceno, spaceid, cntl_info)
    elif name == 'rpc_fuben_vote_result':
        vote_id, result = args
        await manager.fuben_vote(session, vote_id, result)
    elif name == 'apply_exit_from_team_dungeon':
        await manager.exit_player(session)
    elif name == 'apply_back_to_fuben_space':
        space_id, = args
        await manager.back_to_space(session, space_id)
    elif name == 'rpc_roll_vote_result':
        vote_id, vote_type = args
        await manager.roll_vote(session, vote_id, vote_type)
    elif name == 'instance_team_get_teammate_boss_reward_num':
        await manager.teammate_boss_reward_num(session)


ROUTES = {
    'apply_enter_space': Method(handle, (3,), 'catalog'),
    'rpc_fuben_vote_result': Method(handle, (2,), 'catalog'),
    'apply_exit_from_team_dungeon': Method(handle, (0,), 'catalog'),
    'apply_back_to_fuben_space': Method(handle, (1,), 'catalog'),
    'rpc_roll_vote_result': Method(handle, (2,), 'catalog'),
    'instance_team_get_teammate_boss_reward_num': Method(handle, (0,), 'catalog'),
}
