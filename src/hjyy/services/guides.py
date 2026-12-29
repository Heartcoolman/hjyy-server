"""TW 63.1.1.79 mobile guides, verified offline. Server-only draft.

* avatar/guide.py:19–61, common/container/{item,bag}.py and
  engine/common/IdManager.py:18–22: GuideTask.No is the section number. The
  Bag key and ID are the same Base64 ObjectId. Bag.add charges wrap_size=1.
  The start helper takes kwargs. Server clock and current level for its
  begin fields are inferred. finish_time follows DateTimeManager.now.
* guider_manager.py:139,194,201,304,541 checks the inclusive period_range,
  level bounds, previous section, task state, school and world. The local
  camera setting can hide 72 on one client; it is not a server completion.
  UI widgets and local events are client-only. They never grant task credit.
* Guider.pre_exec_task:727 reports start at the first step, then step(True).
  Guider.end_task:774 reports finish at end_mark BEFORE step(False).
  GuiderService:43–73 reads only completed sections on reconnect. Step
  cursors are per session, outside the saved bag. No implicit skip or grant.
* The client keeps its Guider manager, and force tasks (exec_task_by_tid)
  skip guide_start, across a reconnect. A begin for a later step is accepted
  only after that section reported its first step in this epoch, or when an
  unfinished saved record is resumed mid-section; skipped steps must already
  have reported a begin here. This never marks a section finished or grants
  a task.
* guider_manager.py:737–740 sends section starts only for the first step.
  R6 sections 165–168 alternate without re-sending starts. The first step
  still requires the matching start. Later steps have independent cursors.
  After changing worlds, previously begun steps can bridge a forward gap,
  but only a new begin in this world can authorize an end or completion.
* imp_guide.py:11 receives guide_finish_back(Int). Local ordering sends
  this after the owner update. Confirm it on the Android client.
"""
from dataclasses import dataclass, field

from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.sync.guides import FIELDS, GUIDES
from hjyy.sync.live import FieldError
from . import chapter, chapter_rules

# common/container/bag.py:20. Tasks in this Bag never stack.
CAPACITY = 1000
_IDS = IdCodec('base64')
# GuiderManager.TASK_STATE_TO_STATE and avatar/tasks.py Task.STATE_*.
_TASK_STATES = {2: 2, 3: 3, 4: 4, 5: 4, 8: 4}
START, STEP, FINISH = 'guide_start', 'guide_process_step', 'guide_finish'
FINISH_ALL = 'rpc_guide_finish_all_guide'
CAMERA, JOYSTICK = 72, 1


class GuideError(ValueError):
    """A bounded rejection label. Never echo a supplied argument or instance key."""


@dataclass(slots=True)
class Progress:
    epoch: int = 0
    expected: dict[int, int] = field(default_factory=dict)
    active: tuple[int, int] | None = None
    begun: dict[int, set[int]] = field(default_factory=dict)
    resumed: set[int] = field(default_factory=set)
    prior: dict[int, frozenset[int]] = field(default_factory=dict)

    def for_epoch(self, epoch):
        if self.epoch != epoch:
            prior = self.prior.copy()
            for no, steps in self.begun.items():
                prior[no] = prior.get(no, frozenset()).union(steps)
            return Progress(epoch, prior=prior)
        return Progress(epoch, self.expected.copy(), self.active,
                        {no: set(steps) for no, steps in self.begun.items()},
                        self.resumed.copy(), self.prior.copy())


def empty_bag():
    return dict(capacity=CAPACITY, count=0)


def _records(bag):
    return (v for key, v in bag.items() if key not in FIELDS)


def _section(tw, no):
    if type(no) is not int:
        raise GuideError('invalid_section')
    section = tw.rows['guider_section'].get(no)
    if not section or section.get('id') != no or len(section.get('period_range', ())) != 2:
        raise GuideError('invalid_section')
    first, last = section['period_range']
    tasks = tw.rows['guider_task']
    # GuiderSection:139 indexes by range. The period column is not always
    # equal to section.id. Some unavailable sections have no exported steps.
    if (first > last or not all(tasks.get(step, {}).get('id') == step
                                for step in range(first, last + 1))
            or not any(tasks[step].get('end_mark') for step in range(first, last + 1))):
        raise GuideError('missing_steps')
    return section


def validate(state, tw):
    if 'guides' not in state:
        return
    bag = state['guides']
    try:
        GUIDES.validate(bag)
    except ValueError:
        raise FieldError(('guides',), 'invalid_bag') from None
    if (bag.get('capacity') != CAPACITY or bag.get('count') != len(bag) - len(FIELDS)
            or not 0 <= bag['count'] <= CAPACITY):
        raise FieldError(('guides',), 'invalid_count')
    seen = set()
    for key, item in bag.items():
        if key in FIELDS:
            continue
        if (item.keys() != GUIDES.item.children.keys() or item['ID'] != key
                or item['No'] in seen or item['begin_time'] <= 0
                or not 1 <= item['begin_role_level'] <= 255
                or (item['finish_time'] < item['begin_time'] if item['is_finished']
                    else item['finish_time'] != 0)):
            raise FieldError(('guides',), 'invalid_guide')
        try:
            _section(tw, item['No'])
        except GuideError as exc:
            raise FieldError(('guides', 'No'), str(exc)) from None
        seen.add(item['No'])


def _local_camera_path(state, tw, scene, section):
    # GuiderService:59–71 accepts an account-local camera preference without
    # storing section 72. Limit that path to the verified opening encounter.
    if (scene != chapter_rules.SHIP or section['id'] != JOYSTICK
            or section.get('pre_finished_guide') != CAMERA or section['period_range'] != (1, 1)
            or any(v['No'] == CAMERA for v in _records(state.get('guides', {})))):
        return False
    tasks = state.get(chapter.TASKS, {})
    tid = tasks.get(chapter.CURRENT)
    item = tasks.get(tid)
    entry = tw.rows['xinshou_info'].get(state['base']['school'], {})
    return (entry.get('task_start') == chapter.START and isinstance(item, dict)
            and item.get('ID') == tid and item.get('No') == chapter.START
            and item.get('state') == chapter.DOING and chapter.START not in state[chapter.FINISHED])


def _eligible(state, tw, scene, section, task, dead, local_camera):
    level = state['base']['level']
    if not section.get('level_lowerbound', 0) <= level <= section.get('level_upperbound', 999):
        raise GuideError('level')
    # Offline accounts do not attest a distribution channel.
    if section.get('if_official'):
        raise GuideError('channel')
    previous = section.get('pre_finished_guide')
    if previous:
        # Guider.create_section_list omits sections above their upper bound.
        # is_section_finished then allows progression without awarding them.
        prerequisite = _section(tw, previous)
        if not local_camera and level <= prerequisite.get('level_upperbound', 999) and not any(
                v['No'] == previous and v['is_finished'] for v in _records(state.get('guides', {}))):
            raise GuideError('prerequisite')
    if task.get('school') and state['base']['school'] not in task['school']:
        raise GuideError('school')
    if dead and not task.get('trigger_interface'):
        raise GuideError('dead')
    if task.get('world_no') and scene not in task['world_no']:
        raise GuideError('scene')
    if task.get('activate_mode') == 7 and state.get('jump', {}).get('InWater'):
        raise GuideError('in_water')
    no = task.get('related_task_id')
    if no:
        required = task.get('related_task_state')
        item = next((v for v in state['tasks_data'].values()
                     if isinstance(v, dict) and v.get('No') == no), None)
        if item:
            if item['state'] not in _TASK_STATES or _TASK_STATES[item['state']] != required:
                raise GuideError('task_state')
        else:
            finished = no in state['tasks_finish_map']
            if required == 3 or required == 4 and not finished or required == 2 and finished:
                raise GuideError('task_state')


def _begin(state, no, now):
    bag = state.setdefault('guides', empty_bag())
    key = _IDS.text(new_id())
    if key in bag or bag['count'] >= bag['capacity']:
        raise GuideError('cannot_insert')
    bag[key] = dict(ID=key, No=no, is_finished=False, begin_time=float(now),
                    begin_role_level=state['base']['level'], finish_time=0.0)
    bag['count'] += 1


def _live_active(progress, bag):
    """Ignore a cursor whose record is gone or already finished."""
    active = progress.active
    if active is None:
        return None
    item = next((v for v in _records(bag) if v['No'] == active[0]), None)
    return active if item is not None and not item['is_finished'] else None


def apply(state, tw, scene, progress, name, args, now, *, dead=False, auto_chapter=False):
    """Apply to detached session and character copies. Return whether the Bag changed."""
    if name not in (START, STEP, FINISH) or len(args) != (3 if name == STEP else 1):
        raise GuideError('invalid_request')
    no = args[0]
    section = _section(tw, no)
    first, last = section['period_range']
    steps = tw.rows['guider_task']
    bag = state.get('guides', {})
    item = next((v for v in _records(bag) if v['No'] == no), None)
    if item and item['is_finished']:
        # Includes the expected final step(False) after guide_finish.
        return False
    active = _live_active(progress, bag)
    local_camera = auto_chapter and _local_camera_path(state, tw, scene, section)
    if name == START:
        _eligible(state, tw, scene, section, steps[first], dead, local_camera)
        if local_camera and item is None:
            # There is no camera preference in this protocol. Defer the new
            # record until the matching joystick step arrives in this epoch.
            if active:
                raise GuideError('step_busy')
            if progress.active is not None:
                progress.active = None
            progress.expected[no] = first
            return False
        if item is None:
            _begin(state, no, now)
        elif no not in progress.expected:
            # An unfinished record from an earlier session: the client's
            # persisted Guider keeps its own step cursor.
            progress.resumed.add(no)
        # on_guider_end(err) clears the client's task without sending
        # completion. Switching back to an unfinished section works too.
        if active is None or active[0] != no:
            progress.active = None
        progress.expected.setdefault(no, first)
        return item is None
    implicit = None
    if no not in progress.expected or (item is None and not (name == STEP and local_camera)):
        if (name == STEP and item is not None and not item['is_finished']
                and type(args[1]) is int and type(args[2]) is int and args[2] == 1
                and first < args[1] <= last):
            # Mid-section resume after a reconnect: only a begin of a later
            # step, never a finish or a first step.
            implicit = args[1]
        elif (name == STEP and item is None and no not in progress.expected
                and not local_camera and type(args[1]) is int and type(args[2]) is int
                and args[2] in (0, 1) and first < args[1] <= last):
            # A delayed or skipped mid-section report can arrive before any
            # record exists (for example during a scene switch). Ignore it
            # idempotently: no record is created and nothing is finished.
            return False
        else:
            raise GuideError('not_started')
    expected = progress.expected.get(no, implicit)
    if name == STEP:
        _, step, start = args
        if (type(step) is not int or not first <= step <= last
                or type(start) is not int or start not in (0, 1)):
            raise GuideError('invalid_step')
        begun = progress.begun.get(no)
        if step < expected:
            if no in progress.resumed and begun and step in begun and start:
                # Late duplicate for a step that was already begun here.
                return item is None
            if (not start and not steps[step].get('end_mark')
                    and (no in progress.resumed or begun and step in begun)):
                # Late end replay for a step already passed in this epoch.
                return item is None
            raise GuideError('invalid_step')
        skip = step > expected
        if skip and not (no in progress.resumed and not begun):
            # R6 166:1077 was begun in Jinling. In Jiangnan the client
            # replayed 1076, then resumed at 1078. Never infer a missing begin.
            seen = progress.prior.get(no, frozenset()).union(begun or ())
            if not all(s in seen for s in range(expected, step)):
                raise GuideError('invalid_step')
        if start:
            _eligible(state, tw, scene, section, steps[step], dead, local_camera)
            if step == first and active not in (None, (no, step)):
                raise GuideError('step_busy')
            if item is None:
                _begin(state, no, now)
            if implicit is not None:
                progress.resumed.add(no)
            if skip or implicit is not None:
                progress.expected[no] = step
            progress.active = (no, step)
            progress.begun.setdefault(no, set()).add(step)
        else:
            if (skip or not begun or step not in begun or steps[step].get('end_mark')
                    or step == first and active != (no, step)):
                raise GuideError('invalid_step_end')
            if active == (no, step):
                progress.active = None
            progress.expected[no] += 1
        return item is None
    if (name != FINISH or expected not in progress.begun.get(no, ())
            or expected == first and active != (no, expected)
            or not steps[expected].get('end_mark')):
        raise GuideError('premature_finish')
    if no == JOYSTICK and not any(v['No'] == CAMERA for v in _records(bag)):
        _eligible(state, tw, scene, section, steps[expected], dead, local_camera)
    item.update(is_finished=True, finish_time=max(item['begin_time'], float(now)))
    if active == (no, expected):
        progress.active = None
    del progress.expected[no]
    progress.begun.pop(no, None)
    progress.prior.pop(no, None)
    progress.resumed.discard(no)
    return True


def finish_all(state, tw, progress, now):
    """Mark all structurally valid guider_section rows finished (guider_choose.py:49)."""
    bag = state.setdefault('guides', empty_bag())
    by_no = {v['No']: v for v in _records(bag)}
    changed = False
    stamp = float(now)
    for no in sorted(tw.rows['guider_section']):
        try:
            _section(tw, no)
        except GuideError:
            continue
        item = by_no.get(no)
        if item is not None:
            if not item['is_finished']:
                item.update(is_finished=True, finish_time=max(item['begin_time'], stamp))
                changed = True
            continue
        if bag['count'] >= bag['capacity']:
            break
        _begin(state, no, stamp)
        newest = next(v for v in _records(bag) if v['No'] == no)
        newest.update(is_finished=True, finish_time=stamp)
        by_no[no] = newest
        changed = True
    progress.expected.clear()
    progress.active = None
    progress.begun.clear()
    progress.prior.clear()
    progress.resumed.clear()
    return changed
