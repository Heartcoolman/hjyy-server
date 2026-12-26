"""TW 63.1.1.79 school task loop RPCs. server-only draft.

Evidence: rpc.tsv C2S cycled_task_refresh() and
start_to_play_cycled_task(cycled_task_no, random_index); imp_cycled_task.py
reads (ret, errcode) from both _back replies.

Integration: a started ring needs a task instance with id str(cycled_task_no).
The main controller sets app.cycled_task_bridge(state, tid, task_no), which
creates it on the same transaction copy. Without it a ring is not started.
"""
import time

from hjyy.entities.avatar_members.registry import Method
from hjyy.services import cycled_tasks, day_play
from hjyy.sync.daily import CYCLED


async def _call(session, name, reply, operate):
    async with day_play.owner(session, CYCLED, name) as player:
        if player is None:
            return
        tw, now = session.app.world.tw, time.time()

        def prepare(data):
            day_play.refresh(data, tw, now)
            cycled_tasks.refresh_day(data, tw, now)

        await day_play.transact(session, player, name, prepare,
                                lambda data: operate(data, tw, now),
                                lambda code, data: [(reply, code == cycled_tasks.OK, code)])


async def refresh(session, name, args):
    await _call(session, name, 'cycled_task_refresh_back', cycled_tasks.refresh)


async def start(session, name, args):
    if len(args) != 2 or not all(type(value) is int for value in args):
        day_play.gap(session, name, 'invalid_argument')
        return
    bridge = getattr(session.app, 'cycled_task_bridge', None)
    if bridge is None:
        day_play.gap(session, name, 'task_instance_not_integrated')
        return
    cycled_no, sequence_no = args
    if cycled_no == cycled_tasks.GUILD_LOOP:
        from hjyy.services import guild_tasks
        return await guild_tasks.start(session, name, sequence_no, bridge)

    def operate(data, tw, now):
        code, task_no = cycled_tasks.start(data, tw, cycled_no, sequence_no, now)
        if code == cycled_tasks.OK:
            bridge(data, str(cycled_no), task_no)
        return code

    await _call(session, name, 'start_to_play_back', operate)


ROUTES = {
    'cycled_task_refresh': Method(refresh, (0,), 'catalog'),
    'start_to_play_cycled_task': Method(start, (2,), 'catalog'),
}
