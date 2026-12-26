"""TW 63.1.1.79 local scene requests. server-only draft.

The affected state machines and their C2S/S2C evidence are documented in
services.p10_scene_{actions,fall,rides,seats}. Existing weather and stand-up
entry points delegate to the same service and are deliberately not registered
again. SyncMonster.change_in_water:65 supplies all three arguments by name.
"""

from hjyy.services.p10_scene import request
from .registry import Method

ROUTES = {name: Method(request, arities, 'catalog') for name, arities in {
    'navigate_out_of_stuck': (0,),
    'rpc_check_change_move_speed': (1,),
    'weather_get_server_open': (0,),
    'combat_enter_shoot': (1,),
    'sync_anim': (1,),
    'combat_leave_shoot': (0,),
    'rpc_shoot_interrupt': (2,),
    'rpc_emotion_to': (3,),
    'emotion_begin': (1,),
    'emotion_end': (1,),
    'fall_report_distance': (2, 4),
    'fall_set_forbid_disabled': (1,),
    'fall_begin_recover': (1,),
    'fall_interrupt_recover': (0,),
    'fall_request_other_sit': (1,),
    'fall_confirm_sit_request': (1,),
    'fall_offer_help': (2,),
    'fall_interrupt_help': (0,),
    'fall_offer_money': (1,),
    'rpc_couple_ride_invite_other': (1,),
    'rpc_couple_ride_reply_invitation': (2,),
    'rpc_couple_ride_change_pos': (2,),
    'rpc_couple_ride_kick_follower': (1,),
    'rpc_couple_ride_leave_riding': (0,),
    'rpc_cancel_couple_ride': (0,),
    'rpc_couple_ride_try_stop_ride': (0,),
    'couple_ride_team_stop_from_client': (0,),
    'rpc_interactcom_sit_down': (3, 7),
    'rpc_interactcom_sit_down_by_no': (2,),
    'chat_send_ai_event': (3,),
    'rpc_interactcom_boat_seats_info': (1,),
    'rpc_interactcom_boat_try_attach': (2,),
    'rpc_interactcom_boat_confirm_attach': (4,),
    'rpc_interactcom_boat_detach_client': (2,),
    'rpc_interactcom_boat_exchange_pos': (2,),
    'rpc_interactcom_boat_exchange_pos_accept': (3,),
    'rpc_interactcom_boat_kick_all': (0,),
    'interactcom_boat_invite': (1,),
    'interactcom_boat_reply_invitation': (2,),
    'rpc_interactcom_all_stop_id': (0,),
    'rpc_interactcom_get_boat_state': (1,),
    'rpc_interactcom_occupy_seats_info': (1,),
    'rpc_interactcom_boat_occupy_seat': (2,),
    'rpc_interactcom_boat_release_seat': (0,),
}.items()}
ROUTES['rpc_monster_swim_change'] = Method(request, (0,), 'catalog', ('eid', 'st', 'position'))

# The single reviewed leading-underscore method needs the matching Registry
# allowlist during the main-branch integration. Never accept arbitrary names.
FEE_ROUTE = {'_interactcom_boat_get_entrance_fee': Method(request, (1,), 'catalog')}
ROUTES.update(FEE_ROUTE)
