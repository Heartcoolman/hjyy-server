"""TW 63.1.1.79 liveness RPCs. server-only draft.

Evidence: rpc.tsv C2S rows rpc_dayplay_add_gameplay_times(num),
rpc_dayplay_receive_reward(level_id), rpc_dayplay_switch_gameplay(num, on_off);
imp_day_play.py reads (e_c, num), (e_c, level_id) and (e_c).
"""
import time

from hjyy.entities.avatar_members.registry import Method
from hjyy.services import day_play
from hjyy.sync.daily import DAY_PLAY, supports_bound_items


async def _call(session, name, operate, reply):
    async with day_play.owner(session, DAY_PLAY, name) as player:
        if player is None:
            return
        tw, now = session.app.world.tw, time.time()
        bound = supports_bound_items(player.actor.properties.schema)
        await day_play.transact(session, player, name,
                                lambda data: day_play.refresh(data, tw, now),
                                lambda data: operate(data, tw, bound),
                                lambda code, data: [(name + '_back', *reply(code))])


def _numbers(session, name, args, count):
    if len(args) == count and all(type(value) is int and 0 <= value < 2**31 for value in args):
        return True
    day_play.gap(session, name, 'invalid_argument')
    return False


async def add_gameplay_times(session, name, args):
    # The client cannot award itself liveness; credit() takes server events only.
    if _numbers(session, name, args, 1):
        num, = args
        await _call(session, name, lambda data, tw, bound: day_play.add_gameplay_times(tw, num),
                    lambda code: (code, num))


async def receive_reward(session, name, args):
    if _numbers(session, name, args, 1):
        level_id, = args
        await _call(session, name,
                    lambda data, tw, bound: day_play.receive_reward(data, tw, level_id, bound=bound),
                    lambda code: (code, level_id))


async def switch_gameplay(session, name, args):
    if len(args) != 2 or type(args[1]) not in (bool, int) or args[1] not in (0, 1):
        day_play.gap(session, name, 'invalid_argument')
        return
    if _numbers(session, name, args[:1], 1):
        play_no, on_off = args
        await _call(session, name,
                    lambda data, tw, bound: day_play.switch_gameplay(data, tw, play_no, on_off),
                    lambda code: (code,))


ROUTES = {
    'rpc_dayplay_add_gameplay_times': Method(add_gameplay_times, (1,), 'catalog'),
    'rpc_dayplay_receive_reward': Method(receive_reward, (1,), 'catalog'),
    'rpc_dayplay_switch_gameplay': Method(switch_gameplay, (2,), 'catalog'),
}
