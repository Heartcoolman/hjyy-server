"""TW 63.1.1.79. Positional and named signatures per M3_WAVE_P12_P13_SPEC.

sync_server_skill:568–577 always uses d. magic_field:1035,1110–1117,1158–1160
uses a,d or data. component/core:239 and both bot state_pause callbacks are
positional, including the zero-argument timer callbacks. server-only draft.
"""
from hjyy.services import p12_combat_dungeon_gaps as service
from .registry import Method


async def request(session, name, args):
    if session.state == 'IN_GAME':
        return await service.request(session, name, args)


ROUTES = {
    **{name: Method(request, (0,), 'catalog', keys) for name, keys in {
        'combat_avatar_hit': ('d',), 'combat_monster_hit': ('d',), 'mf_hit': ('a', 'd'),
        'mf_effect': ('data',), 'mf_finish': ('data',),
    }.items()},
    **{name: Method(request, (arity,), 'catalog') for name, arity in {
        'aggro_get_exact_boss_first_hit_info': 1,
        'mf_addition_create_hitpoint_or_buff': 1, 'mf_collide': 4,
        'mf_hit_none': 2, 'mf_trigger_hit_by_skill': 1,
        'auction_fuben_give_up': 1,
        'bot_fellow_enter_in_pause': 0, 'bot_fellow_leave_from_pause': 0,
        'bot_leader_enter_in_pause': 0, 'bot_leader_leave_from_pause': 0,
        'instance_rescue_confirm': 1, 'instance_rescue_rescuer_confirm': 1,
        'instance_rescue_success': 2, 'instance_team_get_teammate_boss_reward_assist_num': 0,
        'rpc_instance_finish_ui': 1, 'rpc_instance_notify_enter_confirm': 1,
        'rpc_instance_set_team_daixin_pids': 2, 'rpc_team_set_invite_friend_only': 1,
        'team_notify_position_clear': 0, 'team_notify_position_set': 1,
        'team_notify_position_unset': 1, 'team_attend_to': 1,
        'team_reply_attend': 2, 'team_request_attend': 1,
    }.items()},
}
