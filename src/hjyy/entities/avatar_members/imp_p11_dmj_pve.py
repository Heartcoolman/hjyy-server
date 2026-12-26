"""TW 63.1.1.79 imp_trial, imp_trial_single, imp_single_dmj_skill, imp_guild_trial
and imp_aggro. Server-only draft. Only client -> server methods belong here.

The three bandit queries already have owners in imp_world_pve. bandit_boss_do_event
and rpc_combat_get_boss_first_hit_info are server replies, not inbound requests.
"""
from hjyy.services import p11_guild_bandit_pve as pve
from .registry import Method


async def request(session, name, args):
    world = getattr(session.app, 'world', None)
    manager = getattr(world, 'p11_pve', None)
    if manager is None or session.state != 'IN_GAME':
        return
    if name != 'aggro_get_boss_first_hit_info':
        return await manager.request(session, name, args)
    player = world.players.get(session.entity.guid)
    if player and player.session is session:
        async with player.lock:
            if (world.players.get(session.entity.guid) is player and player.session is session
                    and not player.pending and session.state == 'IN_GAME'):
                await pve.request(world, player, name, args)


ROUTES = {name: Method(request, (arity,), 'catalog') for name, arity in {
    'rpc_start_choose_level_by_leader': 0, 'rpc_giveup_choose_level': 0,
    'rpc_trial_select_level': 1, 'rpc_trial_giveup': 0, 'rpc_dmj_set_resume_reward_num': 1,
    'rpc_get_cur_dmj_rank_index': 2, 'trial_single_change_duanwei': 1,
    'trial_single_decide_duanwei': 0, 'trial_single_query_me_rank': 0,
    'rpc_trial_single_enter_space': 1, 'rpc_trial_single_giveup': 0, 'rpc_dmj_single_level': 0,
    'rpc_dmj_single_set_resume_reward_num': 1, 'rpc_dmj_single_failed': 0,
    'rpc_dmj_single_update_state': 0, 'rpc_dmj_skill_level_up': 1, 'rpc_dmj_skill_reset': 0,
    **pve.GUILD_CALLS, 'aggro_get_boss_first_hit_info': 1,
}.items()}
