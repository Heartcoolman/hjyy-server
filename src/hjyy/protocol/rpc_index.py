"""Name lookup for diagnostics. Only rpc_router selects executable methods."""

import hashlib
from collections.abc import Iterable

# Names in ENGINE_LOGIN_ENTITY_SPEC §3.3, plus additional signatures in §5.2.
_NAMES = (
    'check_version', 'sdk_login', 'create_player', 'player_login', 'account_heart_bit',
    'remove_player', 'recover_player_in_place', 'move_players_to_history',
    'recover_role_from_history', 'recover_player_try_new_nickname',
    'become_player', 'rpc_hotfix', 'show_player', 'login_fail', 'heart_bit_callback',
    'get_chat_face_and_nickname', 'get_chat_face_and_nickname_back',
    'face_info_fetch_avatar_data', 'face_info_fetch_avatar_data_back',
    'insert_chat_face_info', 'insert_chat_face_info_back',
    'remove_chat_face_info', 'remove_chat_face_info_back',
    'remove_chat_nickname', 'remove_chat_nickname_back',
    'space_sync_not_download', 'space_force_enter_space', 'rpc_sa_logger_fps',
    'need_queue_up', 'show_server_error_code', 'logout_by_other', 'on_relay_to_avatar',
    'update_reconnectkey', 'on_teleport_in', 'on_teleport_out', 'on_transform_updated',
    'client_sync', 'client_sync_with_errcode', 'call_client_just_for_sync_property',
    'avatar_heart_bit', 'time_sync', 'call_other_clients', 'rpc_stop_run',
    'on_relay_to', 'on_be_relayed', 'call_client_force_sync_delay_attr',
    'space_data_update_when_relay', 'loading_completed',
    'rpc_jump_state_change', 'jump_change_land_state', 'rpc_server_jump_cost_by_roll',
    'chat_send_message', 'chat_get_personal_chat_history', 'chat_dec_personal_unread_num',
    'chat_rpc_receive_chat_message', 'chat_do_event',
)


def calculate_rpc_index(name: str, salt: str = '0') -> int:
    digest = hashlib.md5((name + salt).encode('utf-8'), usedforsecurity=False).digest()
    return int.from_bytes(digest[-4:], 'big') & 0x7FFFFFFF


def build_index(names: Iterable[str]) -> dict[int, str]:
    by_index = {}
    for name in names:
        index = calculate_rpc_index(name)
        if index in by_index:
            raise ValueError(f'duplicate RPC index {index}: {by_index[index]}, {name}')
        by_index[index] = name
    return by_index


_BY_INDEX = build_index(_NAMES)


def lookup(index: int) -> str | None:
    return _BY_INDEX.get(index)
