"""Account signatures and a per-request snapshot of the avatar registrations."""

from dataclasses import dataclass
from functools import cache

from hjyy.entities.avatar_members import ACCOUNT_CATALOG, ACCOUNT_ONLY
from .rpc_index import lookup


@dataclass(frozen=True, slots=True)
class Route:
    states: tuple[str, ...]
    arity: tuple[int, ...]


_ACCOUNT_STATES = ('WAIT_VERSION', 'WAIT_LOGIN', 'CHARACTER_SELECT')
_STATE_OWNER = {**dict.fromkeys(_ACCOUNT_STATES, 'Account'), 'IN_GAME': 'PlayerAvatar'}
_INBOUND = {
    'check_version': Route(('WAIT_VERSION',), (3,)),
    'sdk_login': Route(('WAIT_LOGIN',), (3,)),
    'get_chat_face_and_nickname': Route(('CHARACTER_SELECT',), (0,)),
    'face_info_fetch_avatar_data': Route(('CHARACTER_SELECT',), (1,)),
    'insert_chat_face_info': Route(('CHARACTER_SELECT',), (2,)),
    'remove_chat_face_info': Route(('CHARACTER_SELECT',), (0,)),
    'remove_chat_nickname': Route(('CHARACTER_SELECT',), (0,)),
    'create_player': Route(('CHARACTER_SELECT',), (1,)),
    'player_login': Route(('CHARACTER_SELECT',), (1, 2)),
    'account_heart_bit': Route(_ACCOUNT_STATES, (0,)),
    'space_sync_not_download': Route(('CHARACTER_SELECT', 'IN_GAME'), (1,)),
}


@cache
def _defaults():
    # Compatibility for standalone protocol checks. Servers always supply a snapshot.
    from hjyy.entities.avatar_members.registry import Registry
    return Registry().current


def resolve(entity: str, state: str, index: int, *, members=None) -> str | None:
    members = members or _defaults()
    name = members.by_index.get(index)
    if name is not None:
        if state == 'CHARACTER_SELECT' and entity == 'Account' and name in ACCOUNT_CATALOG:
            return name
        if state != 'IN_GAME' or entity != 'PlayerAvatar' or name in ACCOUNT_ONLY:
            raise ValueError(f'{name} not allowed for {entity} in {state}')
        return name
    name = lookup(index)
    if name not in _INBOUND:
        return None
    if state not in _INBOUND[name].states or entity != _STATE_OWNER[state]:
        raise ValueError(f'{name} not allowed for {entity} in {state}')
    return name


def validate_arity(method_name: str, args: list | tuple, *, members=None) -> None:
    route = _INBOUND.get(method_name)
    if route is not None:
        valid = len(args) in route.arity
    else:
        member = (members or _defaults()).by_name.get(method_name)
        valid = member and (len(args) in member.arity
                            or any(n == len(args) for n, _ in member.alternatives))
    if not valid:
        raise ValueError(f'unexpected positional argument count for {method_name}')
