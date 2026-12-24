"""Owner-only TW task requests and tracking."""
from uuid import uuid4

from hjyy.services.chapter_rules import REQUESTS
from hjyy.services.task_receiver import HAND_IN
from hjyy.services.chapter import CURRENT, TASKS, instance_key, request_locked, tracking_change
from hjyy.sync.schema import View
from .registry import Method


def _shape(value, tasks):
    """Bounded types/relationships only. No strings, instance IDs or argument values."""
    if type(value) is bytes:
        if not value:
            return 'empty_bytes'
        key = instance_key(value)
        if key in tasks:
            return 'current' if key == tasks.get(CURRENT) else 'owner'
        if len(value) == 1:
            return 'single_byte'
        return 'bytes_24' if len(value) == 24 else 'other_bytes'
    if type(value) is int:
        return 'int_zero' if value == 0 else 'int_other'
    return type(value).__name__


async def task(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    if name == 'try_transfer_to_task_inst' and world.piaomiaolu is not None:
        from hjyy.services.piaomiaolu import SCENE_TASKS
        tid = instance_key(args[0])
        item = player.actor.properties.snapshot_root(TASKS, View.OWNER).get(tid)
        if item:
            for scene, number in SCENE_TASKS.items():
                if item['No'] == number:
                    await world.piaomiaolu.enter_space(session, scene, expected_tid=tid)
                    return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME':
            return
        if player.pending:
            session.app.gaps.record('task', name, 'transition', session=session)
            return
        if (name in ('fetch_task', 'finish_task', HAND_IN, 'try_transfer_to_task_inst',
                     'abandon_task') or name in REQUESTS):
            reason = await request_locked(world, player, name, *args)
            if reason:
                session.app.gaps.record('task', name, reason, session=session)
            return
        props = player.actor.properties
        tasks = props.snapshot_root(TASKS, View.OWNER)
        result, key = tracking_change(tasks, args[0])
        if type(args[0]) is list and len(args[0]) == 2:
            session.log('protocol', event='task_selection_shape',
                        slots=[_shape(value, tasks) for value in args[0]])
        if key is None:
            session.app.gaps.record('task', name, result, session=session)
            return
        if result == 'track':
            # The same character lock spans the previous-id check and commit.
            def select(state):
                state[TASKS][CURRENT] = key
                return b'track'

            receipt = await world.change_locked(player, uuid4().hex, select)
            await session.app.db.delivered(receipt)
        session.log('protocol', event='task_selection', result=result,
                    template=tasks[key]['No'], revision=props.revision)


EXTRA_ARITY = {
    'finish_task_debate': (4,),
    'task_try_finish_follow_npc': (1,),
    'finish_task_pintu': (1,),
    'finish_task_gameplay': (2,),
    'finish_task_normal_question': (2,),
    'try_transfer_to_task_inst': (1,),
    'abandon_task': (1,),
}
ROUTES = {name: Method(task, EXTRA_ARITY.get(name, (1,)), 'catalog')
          for name in ('rpc_change_current_task', 'fetch_task', 'finish_task', *REQUESTS,
                       'try_transfer_to_task_inst', 'abandon_task')}
ROUTES[HAND_IN] = Method(task, (2,), 'catalog')
