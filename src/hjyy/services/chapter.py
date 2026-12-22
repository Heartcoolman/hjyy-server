"""Local opening task setup and TW tracking. No reward or completion."""
from dataclasses import dataclass

from hjyy.protocol.entity_id import new_id
from hjyy.sync.live import FieldError, INSTANCE_ID
from .tables import TableError, positive


INIT = 2  # avatar/tasks.py, task_service.py:501–519. Not STATE_DONE.
DOING = 3
TASKS = 'tasks_data'
CURRENT = 'current_task_id'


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
        if (not scene or not start['trap'] or not positive(start.get('open_level'))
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
        if self.number in state['tasks_finish_map']:
            raise FieldError((TASKS,), 'already_finished')
        tasks = state[TASKS]
        if action == 'offer':
            if tasks:
                raise FieldError((TASKS,), 'already_offered')
            tid = new_id().hex()
            tasks[tid] = {'ID': tid, 'No': self.number, 'state': INIT}
            return
        hits = [(tid, item) for tid, item in instances(tasks) if item['No'] == self.number]
        if len(hits) != 1:
            raise FieldError((TASKS,), 'missing_offer')
        tid, item = hits[0]
        if action == 'accept' and item['state'] == INIT:
            item['state'] = DOING
        elif action == 'track' and item['state'] == DOING and CURRENT not in tasks:
            tasks[CURRENT] = tid
        else:
            raise FieldError((TASKS,), 'invalid_diagnostic_action')


def validate_offer(data, tw):
    """The experiment supports a single reviewed chapter start and its tracking pointer."""
    tasks = data[TASKS]
    if not tasks:
        return
    rows = list(instances(tasks))
    if len(rows) != 1 or tw is None:
        raise FieldError((TASKS,), 'unsupported_tasks')
    tid, item = rows[0]
    ref = tw.get('gameplay_opening_btn_rule', 'bag')
    chapter = tw.get('chapter_task_end_no', ref['need_task'])
    if (item.get('ID') != tid or item.get('state') not in (INIT, DOING)
            or CURRENT in tasks and (tasks[CURRENT] != tid or item.get('state') != DOING)
            or item.get('No') != chapter['task_start']
            or tw.get('tasks', item['No'])['no'] != item['No']):
        raise FieldError((TASKS,), 'invalid_offer')
