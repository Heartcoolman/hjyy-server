"""Owner-only TW task requests and tracking."""
from uuid import uuid4

from hjyy.services import chapter, tasks as late_story
from hjyy.services.chapter_rules import MONSTER_SHOW, REQUESTS, has_monster_camera
from hjyy.services.movement import movement_delivery
from hjyy.services.task_receiver import HAND_IN
from hjyy.services.chapter import CURRENT, DOING, TASKS, instance_key, request_locked, tracking_change
from hjyy.sync.schema import View
from .registry import Method

CAMERA_END = 'rpc_task_finish_show_monster'
TALK = 'talk_with_other_npc'
ACTIVITY_MOTION = 'rpc_task_activity_do_motion'
DUNGEON_PANEL = b'dungeon'  # mini_task_util.get_real_task_id:119


def _activity_motion(player, payload):
    """expression_action.py:1461 / couple_action_service.py:315.

    festival_sale_service.check_tasks_time() returns True even outside the
    historical event. All 129 weal_exposure_task.date ranges ended by
    2022-02-04 05:00. The predicates (14/18) belong to task_activity_2021,
    never tasks.player_type. No direct response or reward outside the event.
    """
    if type(payload) is not dict or len(payload) != 2:
        return 'invalid_motion'
    motion = payload.get(b'motion_id', payload.get('motion_id'))
    couple = payload.get(b'if_couple', payload.get('if_couple'))
    if (type(motion) is not int or motion <= 0 or type(couple) not in (int, bool)
            or couple not in (0, 1)):
        return 'invalid_motion'
    player.session.log('protocol', event='task_activity_closed', couple=bool(couple))


async def _camera_end(world, player, tasks, value):
    # monster_camera.py:175-178 sends task_d.ID on exit. The helper checks
    # every doing task, not just the tracked one (monster_camera_helper.py:53-73).
    tid = instance_key(value)
    item = tasks.get(tid)
    if not item or item.get('ID') != tid or item.get('state') != DOING:
        return 'no_owner_task'
    row = world.tw.get('tasks', item['No'])
    if not has_monster_camera(row) or row['special_monsters_world'] != player.actor.body.spaceno:
        return 'invalid_monster_camera'
    if item.get(MONSTER_SHOW):
        return
    view = player.view
    if not any(key[0] == tid and view.members.get(mob.guid) and view.members[mob.guid].actor is mob
               and any(mob.template in wave for wave in row['special_monsters_no'])
               for key, mob in view.private_monsters.items()):
        return 'no_visible_task_monster'

    def save(state):
        state[TASKS][tid][MONSTER_SHOW] = True
        return b'monster_camera'

    receipt = await world.change_locked(player, uuid4().hex, save)
    # The client already set the flag locally. No task-completion RPC is declared.
    async with movement_delivery(player.session):
        await world.flush_owner(player)
    await world.app.db.delivered(receipt)
    player.session.log('protocol', event='monster_camera_end', template=item['No'])


def _shape(value, tasks):
    """Bounded types/relationships only. No strings, instance IDs or argument values."""
    if type(value) is bytes:
        if not value:
            return 'empty_bytes'
        if value == DUNGEON_PANEL:
            return 'dungeon_panel'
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
        if (world.players.get(guid) is not player or player.session is not session
                or session.state != 'IN_GAME'):
            return
        if player.pending:
            session.app.gaps.record('task', name, 'transition', session=session)
            return
        props = player.actor.properties
        if name == ACTIVITY_MOTION:
            reason = _activity_motion(player, args[0])
            if reason:
                session.app.gaps.record('task', name, reason, session=session)
            return
        if (name in ('fetch_task', 'finish_task', HAND_IN, TALK, 'try_transfer_to_task_inst',
                     'abandon_task') or name in REQUESTS or name in late_story.EXTRA_REQUESTS):
            owned = props.snapshot_root(TASKS, View.OWNER)
            tid = instance_key(args[0], owned)
            item = owned.get(tid)
            row = world.tw.rows['tasks'].get(item['No']) if item else None
            managed = bool(row and late_story.managed(world.tw, item['No']))
            if name in late_story.EXTRA_REQUESTS:
                reason = await late_story.submit_objective_locked(world, player, name, tid, item)
            elif name == 'abandon_task' and item and item.get(late_story.TOKEN):
                # SERVER_DRAFT_POLICY: do not erase a paid objective on reset.
                async with movement_delivery(session):
                    await session.reply('abandon_task_back', False, chapter.CANNOT_ABANDON,
                                        {'task_no': item['No']}, False)
                return
            elif managed and name == 'finish_task_debate' and not late_story.valid_debate(
                    world.tw, item['No'], *args[1:]):
                reason = 'debate_branch'
            elif (managed or row and any(late_story.extra_requirements(row))) and (
                    code := late_story.request_error(late_story.objective_state(props, row),
                                                     world.tw, item['No'], finish=name == 'finish_task')):
                reason = await chapter._failure(session, name, tid, item['No'], code)
            else:
                reason = await request_locked(world, player, name, *args)
            if reason:
                session.app.gaps.record('task', name, reason, session=session)
            return
        tasks = props.snapshot_root(TASKS, View.OWNER)
        if name == CAMERA_END:
            reason = await _camera_end(world, player, tasks, args[0])
            if reason:
                session.app.gaps.record('task', name, reason, session=session)
            return
        pair = args[0]
        if type(pair) is list and len(pair) == 2:
            session.log('protocol', event='task_selection_shape',
                        slots=[_shape(value, tasks) for value in pair])
            # mini_task_util.get_real_task_id:119 and mini_task_item:102
            # pass a panel token, not a persistent task instance. Navigation
            # is a separate bot_leader_start sent by click_handler/dungeon.py.
            if pair[1] == DUNGEON_PANEL and pair[0] == tasks.get(CURRENT, '').encode():
                inst = world.dungeons.panel_for_player(player)
                if inst is not None:
                    session.log('protocol', event='task_selection', result='dungeon',
                                scene=inst.spaceno, quest=inst.flow.quest, revision=props.revision)
                    return
        result, key = tracking_change(tasks, pair)
        if key is None:
            session.app.gaps.record('task', name, result, session=session)
            return
        if result == 'track':
            number = tasks[key]['No']
            if late_story.managed(world.tw, number):
                state = late_story.objective_state(props, world.tw.get('tasks', number))
                if late_story.request_error(state, world.tw, number):
                    session.app.gaps.record('task', name, 'task_conditions', session=session)
                    return
            # The same character lock spans the previous-id check and commit.
            def select(state):
                state[TASKS][CURRENT] = key
                return b'track'

            receipt = await world.change_locked(player, uuid4().hex, select)
            # TaskService.set_doing_task_id observes current_task_id, not a reply RPC.
            async with movement_delivery(session):
                await world.flush_owner(player)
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
          for name in ('rpc_change_current_task', CAMERA_END, 'fetch_task', 'finish_task', *REQUESTS,
                       'try_transfer_to_task_inst', 'abandon_task', TALK, *late_story.EXTRA_REQUESTS,
                       ACTIVITY_MOTION)}
ROUTES[HAND_IN] = Method(task, (2,), 'catalog')
