"""M0 allowlist, separate from the larger diagnostic RPC index."""

from dataclasses import dataclass

from .rpc_index import lookup


@dataclass(frozen=True, slots=True)
class Route:
    states: tuple[str, ...]
    arity: tuple[int, ...]


_ACCOUNT_STATES = ('WAIT_VERSION', 'WAIT_LOGIN', 'CHARACTER_SELECT')
_STATE_OWNER = {**dict.fromkeys(_ACCOUNT_STATES, 'Account'), 'IN_GAME': 'PlayerAvatar'}
_TRAVEL = frozenset(('rpc_jump_state_change', 'jump_change_land_state',
                     'rpc_server_jump_cost_by_roll'))
_LOCAL_HISTORY = frozenset(('chat_get_personal_chat_history', 'chat_dec_personal_unread_num'))
_INBOUND = {
    'check_version': Route(('WAIT_VERSION',), (3,)),
    'sdk_login': Route(('WAIT_LOGIN',), (3,)),
    'get_chat_face_and_nickname': Route(('CHARACTER_SELECT',), (0,)),
    'insert_chat_face_info': Route(('CHARACTER_SELECT',), (2,)),
    'remove_chat_face_info': Route(('CHARACTER_SELECT',), (0,)),
    'remove_chat_nickname': Route(('CHARACTER_SELECT',), (0,)),
    'create_player': Route(('CHARACTER_SELECT',), (1,)),
    'player_login': Route(('CHARACTER_SELECT',), (1, 2)),
    'account_heart_bit': Route(_ACCOUNT_STATES, (0,)),
    'avatar_heart_bit': Route(('IN_GAME',), (1,)),
    'rpc_stop_run': Route(('IN_GAME',), (0,)),
    'space_force_enter_space': Route(('IN_GAME',), (0,)),
    'loading_completed': Route(('IN_GAME',), (1,)),
    'rpc_jump_state_change': Route(('IN_GAME',), (3,)),
    'jump_change_land_state': Route(('IN_GAME',), (1,)),
    'rpc_server_jump_cost_by_roll': Route(('IN_GAME',), (0,)),
    'chat_send_message': Route(('IN_GAME',), (1,)),
    'chat_get_personal_chat_history': Route(('IN_GAME',), (2,)),
    'chat_dec_personal_unread_num': Route(('IN_GAME',), (2,)),
    'time_sync': Route(('IN_GAME',), (1,)),
    'space_sync_not_download': Route(('CHARACTER_SELECT', 'IN_GAME'), (1,)),
}


def resolve(entity: str, state: str, index: int) -> str | None:
    name = lookup(index)
    if name not in _INBOUND:
        return None
    route = _INBOUND[name]
    if state not in route.states or entity != _STATE_OWNER[state]:
        raise ValueError(f'{name} not allowed for {entity} in {state}')
    return name


def enabled(name, *, world, travel, simulator):
    """Known signatures without an active handler must still appear in the gap report."""
    if name in _TRAVEL:
        return world and travel
    if name in _LOCAL_HISTORY:
        return world and simulator
    if name == 'chat_send_message':
        return world
    return True


def validate_arity(method_name: str, args: list | tuple) -> None:
    if method_name not in _INBOUND or len(args) not in _INBOUND[method_name].arity:
        raise ValueError(f'unexpected positional argument count for {method_name}')
