"""TW 63.1.1.79 movement and couple_action_service:68,331,344. server-only draft."""
from hjyy.services import actions, b3_scene_interact, qinggong
from .registry import Method

ROUTES = {
    'action_state_invite_player_to_action': Method(b3_scene_interact.request, (2,), 'catalog'),
    'action_state_reply_agree': Method(b3_scene_interact.request, (2,), 'catalog'),
    'action_state_reply_disagree': Method(b3_scene_interact.request, (2,), 'catalog'),
    qinggong.WATER: Method(actions.notice, (2,), 'catalog'),
    'rpc_xinshou_drop_die': Method(qinggong.tutorial_drop, (0,), 'catalog'),
    actions.JUMP: Method(actions.notice, (3,), 'travel'),
    actions.GROUND: Method(actions.notice, (1,), 'travel'),
    actions.ROLL_COST: Method(actions.notice, (0,), 'travel'),
}
