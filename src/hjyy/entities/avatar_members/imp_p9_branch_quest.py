"""TW anecdote_task_panel.py:63/71/78 and imp_tasks.py:404/409. server-only draft."""
from uuid import uuid4

from hjyy.services import chapter, level_cap, p9_branch_quest as quest
from hjyy.services.movement import movement_delivery
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from .registry import Method


async def _handle(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    fetch = name == 'task_fetch_yiwen'
    failure = quest.FETCH_FAILED if fetch else quest.REWARD_FAILED
    async with player.lock:
        if (world.players.get(guid) is not player or player.session is not session
                or session.state != 'IN_GAME' or player.pending):
            return
        props = player.actor.properties
        roots = ['base', chapter.TASKS, chapter.FINISHED]
        if not fetch:
            roots.append('normal_stuffs_data')
        preview = {key: props.snapshot_root(key, View.OWNER) for key in roots}
        cap = level_cap.realm_cap(world.tw, getattr(world.app, 'config', None))

        def run(state):
            return (quest.fetch(state, world.tw, *args) if fetch
                    else quest.claim(state, world, *args))

        try:
            alive = props.snapshot_root('attr', View.OWNER)['HP'] > 0
            sealed = cap is not None and cap < world.tw.get('gameplay_opening_rule', 106)['level']
            code = run(preview) if alive and not sealed else failure
        except FieldError as exc:
            if exc.reason not in ('over_limit', 'bag_full'):
                raise
            code = failure
        if code:
            async with movement_delivery(session):
                await session.reply(name + '_back', code)
            return
        started = []

        def change(state):
            if run(state) != chapter.OK:
                raise FieldError((chapter.TASKS,), 'yiwen_conflict')
            if fetch:
                tasks = state[chapter.TASKS]
                tid = tasks[chapter.CURRENT]
                started.append((tid, tasks[tid]['No']))
            return name.encode('ascii')

        receipt = await world.change_locked(player, name + '.' + uuid4().hex, change)
        if started:
            await chapter.notify_locked(world, player, receipt, *started[0], chapter.INSERT)
        else:
            async with movement_delivery(session):
                await world.flush_owner(player)
            await world.app.db.delivered(receipt)
            reward_no = world.tw.get('branch_task_data', args[0])['reward_id']
            if world.tw.get('rewards', reward_no).get('token_type'):
                session.app.gaps.record('task', name, 'reward_token_unavailable', session=session)
        async with movement_delivery(session):
            await session.reply(name + '_back', chapter.OK)


ROUTES = {
    'task_fetch_yiwen': Method(_handle, (1, 2), 'catalog'),
    'task_get_yiwen_finish_reward': Method(_handle, (1,), 'catalog'),
}
