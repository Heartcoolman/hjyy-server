"""TW ordinary 论剑 requests (LunjianService, LunjianResultUI). server-only draft.

Client call sites (TW 63.1.1.79):
- lunjian_service.py:51 match, :54 remove_match, :57 lunjian_add_wei_bucket,
  :60 get_reward, :215 _on_confirm_lunjian_add_map, :219 lunjian_add_hangup_time(t).
- lunjian_result.py:169 (also arena_result_new.py:78, dungeon_leave_back.py:729)
  lunjian_result_world_entities(pids, entities).
The server notifications lunjian_do_event and rpc_lunjian_ask_to_* are sent,
never routed. rpc_lunjian_can_enter_prepare_space belongs to the post season.
"""
from hjyy.services import lunjian_battle, lunjian_match
from .registry import Method


def _player(session):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session:
        return world, None
    return world, player


def _ready(world, player, session):
    return (world.players.get(session.entity.guid) is player and player.session is session
            and session.state == 'IN_GAME' and not player.pending)


async def _match(world, player, session, args):
    await lunjian_match.match_locked(world, player)


async def _remove(world, player, session, args):
    await lunjian_match.remove_locked(world, player)


async def _wei(world, player, session, args):
    if not lunjian_match.widen_locked(world, player, 'wei'):
        session.app.gaps.record('lunjian', 'lunjian_add_wei_bucket', 'not_asked', session=session)


async def _map(world, player, session, args):
    if not lunjian_match.widen_locked(world, player, 'map'):
        session.app.gaps.record('lunjian', 'lunjian_add_map_bucket', 'not_asked', session=session)


async def _reward(world, player, session, args):
    await lunjian_match.reward_locked(world, player)


async def _leave(world, player, session, args):
    # LunjianResultUI._on_click_leave:297 → ArenaService:126.
    lunjian_battle.request_leave(world, player)


async def _hangup(world, player, session, args):
    seconds, = args
    if type(seconds) is not int or seconds < 0:
        session.app.gaps.record('lunjian', 'lunjian_add_hangup_time', 'invalid_request',
                                session=session)
        return
    # rules.GAPS['hangup_penalty']: a_times/b_times/down_rate are not applied.
    session.log('protocol', event='lunjian_hangup', seconds=seconds)
    session.app.gaps.record('lunjian', 'lunjian_add_hangup_time', 'penalty_unverified',
                            session=session)


async def _entities(world, player, session, args):
    # A client display report. It is never a winner, a loser or a settlement.
    session.app.gaps.record('lunjian', 'lunjian_result_world_entities', 'display_only',
                            session=session)


_REQUESTS = {
    'lunjian_match': (0, _match),
    'lunjian_remove_match': (0, _remove),
    'lunjian_add_wei_bucket': (0, _wei),
    'lunjian_add_map_bucket': (0, _map),
    'lunjian_reward': (0, _reward),
    'arena_leave_battle_space': (0, _leave),
    'lunjian_add_hangup_time': (1, _hangup),
    'lunjian_result_world_entities': (2, _entities),
}


# ArenaService.prepare:132, get_prepare:138, get_battle_prepare_state:161.
_PREPARE = ('arena_prepare', 'arena_get_prepare', 'arena_get_battle_prepare_state')


async def arena_request(session, name, args):
    world, player = _player(session)
    if player is None or session.state != 'IN_GAME':
        return
    if name == 'after_loading_completed_for_test':
        # worldm.py:1392 reports space.entities.keys() for diagnostics only.
        # Never trust this list as proof of arrival, membership or readiness.
        if len(args) != 1 or type(args[0]) is not list:
            session.app.gaps.record('lunjian', name, 'invalid_request', session=session)
        return
    if not args:
        await lunjian_battle.prepare_request(world, player, name)


async def request(session, name, args):
    world, player = _player(session)
    if player is None:
        return
    arity, operation = _REQUESTS[name]
    if len(args) != arity:
        session.app.gaps.record('lunjian', name, 'invalid_request', session=session)
        return
    async with player.lock:
        if not _ready(world, player, session):
            return
        await operation(world, player, session, args)


ROUTES = {name: Method(request, (arity,), 'catalog') for name, (arity, _) in _REQUESTS.items()}
ROUTES.update({name: Method(arena_request, (0,), 'catalog') for name in _PREPARE})
ROUTES['after_loading_completed_for_test'] = Method(arena_request, (1,), 'catalog')
