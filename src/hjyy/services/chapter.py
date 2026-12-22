"""The two reviewed TW opening traps, their private events and settlement."""
from dataclasses import dataclass
import math
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.schema import View
from .movement import movement_delivery
from .tables import TableError, positive, position


INIT = 2  # avatar/tasks.py, task_service.py:501–519. Not STATE_DONE.
DOING = 3
TASKS = 'tasks_data'
CURRENT = 'current_task_id'
FINISHED = 'tasks_finish_map'
ENTERED = 'finish_enter_trap'
# xinshou_info[*].task_start, chapter_task_end_no and the reciprocal post_task/pre_task.
START, NEXT = 15229, 15251
# common/consts/task_const: CLIENT_TASK_EVENT_* and E_OK / E_TASK_*.
CAN_TAKE, INSERT, MODIFY, DELETE = 7970001, 7970002, 7970003, 7970005
OK, STATE_ERROR, TRAP_REQUIRED = 0, 5, 24


def instances(tasks):
    return ((key, row) for key, row in tasks.items() if key != CURRENT)


def instance_key(value):
    """Decode only the identifier shape used by the lab's own stored instances."""
    if type(value) is bytes and len(value) == 24 and value.isascii():
        key = value.decode('ascii')
        if INSTANCE_ID.fullmatch(key):
            return key
    return None


def tracking_change(tasks, pair):
    """Check TaskService.set_doing_task_id's one list argument, on an owner snapshot."""
    if type(pair) is not list or len(pair) != 2:
        return 'invalid_pair', None
    old, new = pair
    previous = '' if old == b'' else instance_key(old)
    target = instance_key(new)
    if target is None:
        return 'invalid_id', None
    item = tasks.get(target)
    if not item or item.get('ID') != target:
        return 'no_owner_task', None
    if item.get('state') != DOING:
        return 'not_doing', None
    current = tasks.get(CURRENT, '')
    if current == target and type(old) is bytes and len(old) == 1:
        # Observed only on reselect. The single byte never authorizes a write.
        return 'unchanged', target
    if previous is None:
        return 'invalid_id', None
    if previous != current and not (current == target and previous == ''):
        return 'different_previous', None
    if current == target:
        return 'unchanged', target
    return 'track', target


@dataclass(frozen=True, slots=True)
class Offer:
    number: int
    scene: int
    level: int

    @classmethod
    def from_button(cls, opening, button):
        if button not in ('dress', 'bag'):
            raise ValueError('Only the two reviewed opening buttons are supported')
        start = opening.start(button)
        number = start['task']
        scene = start['scene']
        if (number != START or not scene or not start['trap'] or not positive(start.get('open_level'))
                or start.get('pre_task') or start.get('school_no')
                or start['gaps'].get('start_not_root')
                or start.get('parallel_universes') != scene['space_no']
                or scene['space_no'] != start['guide']['trap_space_no']):
            raise TableError('tasks', number, reason='unsupported_chapter_start')
        return cls(number, scene['space_no'], start['open_level'])

    def apply(self, state, scene, action='offer'):
        """Run one explicit local action, without fabricating a client RPC."""
        if scene != self.scene or state['base']['level'] < self.level:
            raise FieldError((TASKS,), 'opening_conditions')
        tasks = state[TASKS]
        if action == 'offer':
            if self.number in state[FINISHED]:
                raise FieldError((TASKS,), 'already_finished')
            if tasks:
                raise FieldError((TASKS,), 'already_offered')
            _offer(tasks, self.number)
            return self.number
        hits = list(instances(tasks))
        if len(hits) != 1:
            raise FieldError((TASKS,), 'missing_offer')
        tid, item = hits[0]
        if action == 'accept' and item['state'] == INIT:
            item['state'] = DOING
        elif action == 'track' and item['state'] == DOING and CURRENT not in tasks:
            tasks[CURRENT] = tid
        else:
            raise FieldError((TASKS,), 'invalid_diagnostic_action')
        return item['No']


def _offer(tasks, number):
    tid = new_id().hex()
    tasks[tid] = {'ID': tid, 'No': number, 'state': INIT}


def _stage(tw, number):
    """Reject unrelated chapters, other objectives and unreviewed payouts."""
    row = tw.get('tasks', number)
    if (number not in (START, NEXT) or row['no'] != number
            or row.get('pre_task', ()) != (() if number == START else (START,))
            or number == START and row.get('post_task') != (NEXT,)
            or row.get('trap_type') != 2 or row.get('trap_necessary') != 1
            or row.get('trap_state') != 1 or not positive(row.get('target_trap'))
            or not positive(row.get('trap_space_no')) or not positive(row.get('open_level'))
            or row['trap_space_no'] != row.get('parallel_universes')
            or row.get('fetch_npc_no') or row.get('finish_npc_no')
            or (number == START and 'gold' in row)
            or (number == NEXT and not positive(row.get('gold')))
            or any(k in row for k in ('exp', 'bottom_exp', 'reward_table_no', 'finish_reward_no',
                                      'reward_stuffs_no', 'reward_task_stuffs_no'))):
        raise TableError('tasks', number, reason='unsupported_stage')
    return row


def validate_offer(data, tw):
    """Only a prefix of the reviewed sequence may be complete; no stale pointers."""
    tasks, done = data[TASKS], data[FINISHED]
    if not tasks and not done:
        return
    if (tw is None or set(done) not in (set(), {START}, {START, NEXT})
            or not all(flag is True for flag in done.values())):
        raise FieldError((FINISHED,), 'invalid_history')
    if not tasks:
        if NEXT not in done:
            raise FieldError((FINISHED,), 'missing_successor')
        return
    rows = list(instances(tasks))
    if len(rows) != 1:
        raise FieldError((TASKS,), 'unsupported_tasks')
    tid, item = rows[0]
    number = item.get('No')
    if (item.get('ID') != tid or item.get('state') not in (INIT, DOING)
            or CURRENT in tasks and (tasks[CURRENT] != tid or item['state'] != DOING)
            or ENTERED in item and (not item[ENTERED] or item['state'] != DOING)
            or number != (NEXT if START in done else START) or number in done):
        raise FieldError((TASKS,), 'invalid_offer')
    row = _stage(tw, number)
    if data['base']['level'] < row['open_level']:
        raise FieldError((TASKS,), 'opening_conditions')


def _inside(tw, row, xyz):
    # state_navigate._get_trap_pos and entity/trap/trap.__init__: XZ radius,
    # Y height. Boundary inclusion is a local interpretation, pending Android.
    name = f"spaces.s{row['trap_space_no']}.trap"
    serial = row['target_trap']
    trap = tw.get(name, serial)
    radius, height = trap.get('radius'), trap.get('height')
    if (trap.get('serial_id') != serial or not position(trap.get('position'))
            or not all(type(v) in (int, float) and math.isfinite(v) and v > 0
                       for v in (radius, height))):
        raise TableError(name, serial, reason='invalid_trap')
    x, y, z = trap['position']
    return abs(xyz[1] - y) <= height and math.hypot(xyz[0] - x, xyz[2] - z) <= radius


async def notify_locked(world, player, receipt, tid, number, event, *, client=False):
    """Each client handler reads tasks_data directly. Flush it before the event."""
    session, scene = player.session, player.actor.body.spaceno
    data = {'task_no': number}  # avatar_members/imp_tasks.py:324–392
    async with movement_delivery(session):
        await player.view.flush(world.candidates(scene, simulator=session.is_simulator),
                                world.tables.get('scenes', scene))
        # TaskManager._do_event checks the precise modified key. trap_type=2
        # selects slide_task_dialogs[No], type=3, slide=1 for both steps.
        await session.reply('task_event_from_server', tid, data, event,
                            [ENTERED] if event == MODIFY else [])
        if event == INSERT:
            if client:
                await session.reply('fetch_task_back', True, OK)
            # task_checker.CUTSCENE_TYPE_PRE_TASK=2; 15226 is not a finish gate.
            if 2 in world.tw.get('tasks', number).get('animation_type', ()):
                await session.reply('task_play_fetch_animation', data)
        elif event == DELETE:
            await session.reply('finish_task_back', True, OK, data, tid)
            tasks = player.actor.properties.snapshot_root(TASKS, View.OWNER)
            for follow_id, item in instances(tasks):
                await session.reply('task_event_from_server', follow_id, {'task_no': item['No']},
                                    CAN_TAKE, [])
    session.log('protocol', event='chapter_change', template=number, action=event,
                revision=receipt.revision, client_request=client)
    await world.app.db.delivered(receipt)


async def check_trap_locked(world, player):
    """After ground movement validation only. Entry never grants the reward."""
    tasks = player.actor.properties.snapshot_root(TASKS, View.OWNER)
    for tid, item in instances(tasks):
        if item['state'] != DOING or item.get(ENTERED):
            return
        row = world.tw.get('tasks', item['No'])
        body = player.actor.body
        if body.spaceno != row['trap_space_no'] or not _inside(world.tw, row, body.position):
            return

        def enter(state):
            state[TASKS][tid][ENTERED] = True
            return b'entered'

        receipt = await world.change_locked(player, uuid4().hex, enter)
        await notify_locked(world, player, receipt, tid, item['No'], MODIFY)


async def request_locked(world, player, name, value):
    """TaskService.fetch_task and _finish_task both supply one owned instance ID."""
    if name not in ('fetch_task', 'finish_task'):
        raise ValueError('Unsupported task request')
    tid = instance_key(value)
    item = player.actor.properties.snapshot_root(TASKS, View.OWNER).get(tid)
    if not item:
        return 'no_owner_task'
    number = item['No']
    row = _stage(world.tw, number)
    if player.actor.body.spaceno != row['trap_space_no']:
        return 'wrong_scene'
    fetching = name == 'fetch_task'
    if item['state'] != (INIT if fetching else DOING) or not fetching and not item.get(ENTERED):
        async with movement_delivery(player.session):
            if fetching:
                await player.session.reply('fetch_task_back', False, STATE_ERROR)
            else:
                code = TRAP_REQUIRED if item['state'] == DOING else STATE_ERROR
                await player.session.reply('finish_task_back', False, code, {'task_no': number}, tid)
        return 'task_conditions'

    def change(state):
        tasks = state[TASKS]
        if fetching:
            tasks[tid]['state'] = DOING
            return b'accepted'
        # TaskService.get_task_state checks completion by No, not instance.
        # tasks[15229] has no reward. Only its successor has a gold field.
        state[FINISHED][number] = True
        del tasks[tid]
        tasks.pop(CURRENT, None)
        if 'gold' in row:
            base = state['base']
            base['gold'] = base.get('gold', 0) + row['gold']
        if number == START:
            _offer(tasks, row['post_task'][0])
        return b'finished'

    receipt = await world.change_locked(player, uuid4().hex, change)
    await notify_locked(world, player, receipt, tid, number, INSERT if fetching else DELETE,
                        client=True)
