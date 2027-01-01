"""Owner-only TW chapter events, position checks and atomic settlement."""
from dataclasses import dataclass
import math
import time
from uuid import uuid4

from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.protocol.entity_id import new_id
from hjyy.sync.daily import supports_bound_items
from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.schema import View
from . import (adventure, beginner_treasury, chapter_rules as rules, island_story as island,
               story_engine, task_materials, task_receiver as side)
from . import cycled_tasks, guild_tasks, level_cap, p8_renwuzhi, tasks as late, zongmen_tasks
from .movement import MoveError, movement_delivery
from .tables import TableError, position, positive


INIT = 2  # avatar/tasks.py, task_service.py:501–519. Not STATE_DONE.
DOING = 3
FAILED = 7  # task_const.STATE_FAILED
TASKS = 'tasks_data'
CURRENT = 'current_task_id'
FINISHED = 'tasks_finish_map'
ENTERED = 'finish_enter_trap'
# xinshou_info[*].task_start, chapter_task_end_no and the reciprocal post_task/pre_task.
START, NEXT = 15229, 15251
GLIDER, GLIDER_SCENE = 15259, 15242
MOWEN_GUIDE = 50402  # task_target_str names 莫问, with no structured objective flag.
# common/consts/task_const: CLIENT_TASK_EVENT_* and E_OK / E_TASK_*.
CAN_TAKE, INSERT, MODIFY, DELETE = 7970001, 7970002, 7970003, 7970005
OK, STATE_ERROR, TRAP_REQUIRED = 0, 5, 24
CANNOT_ABANDON = 21  # task_const.E_TASK_CANNOT_ABANDON


def _independent_numbers(tw):
    return story_engine._cached(tw, 'chapter.independent', None, lambda: side.numbers(tw).union(adventure.CHAIN))


def __getattr__(name):
    if name == 'INDEPENDENT':
        return _independent_numbers(story_engine.locked_catalog())
    raise AttributeError(name)


def _island_chain(tw, school):
    return island.route(tw, school) if school == island.SCHOOL and school in tw.rows['xinshou_info'] else ()


def _prologue_chain(tw, school):
    if school in tw.rows['xinshou_info']:
        return rules.route(tw, school)
    # School 10 (关山) has no xinshou_info row in TW 63.1.1.79; 15250 has no school_no.
    return ()


def _legacy_segment(tw, number):
    """Strict prologue-74 chain rows and reviewed island rows 15400..15410."""
    if island.contains(tw, number):
        return True
    row = tw.rows.get('tasks', {}).get(number)
    return bool(row and row.get('task_type') == 1 and row.get('parallel_universes') == rules.SHIP)


def _missing(tw, row, item):
    """Unknown objective data must never make a task completable."""
    return tuple(rules.missing(tw, row, item))


def _independent(tw, number):
    from . import p9_guanshan, p9_jianghu_adventure as local, p9_zongpai
    return (number in _independent_numbers(tw) or number in beginner_treasury.guides(tw)
            or late.is_task(tw, number) or p9_zongpai.is_task(tw, number)
            or p9_guanshan.is_task(tw, number) or local.owns(tw, number))


def _material_targets(tw, row, level):
    if not task_materials.has_objective(row):
        return {}
    return task_materials.requirements(tw, row['no'], max(1, level or 1))


def _refresh_material_progress(state, tw, tid):
    item = state[TASKS].get(tid)
    if not item or _legacy_segment(tw, item.get('No')):
        return ()
    row = tw.get('tasks', item['No'])
    if not task_materials.has_objective(row):
        return ()
    before = {k: item.get(k) for k in rules.DERIVED_MAPS}
    try:
        item.update(task_materials.progress(state, tw, tid))
    except (TableError, FieldError):
        return ()
    return tuple(k for k in sorted(rules.DERIVED_MAPS) if before[k] != item.get(k))


@dataclass(slots=True)
class StoryMovie:
    number: int
    tid: str
    epoch: int
    client_id: bytes | None = None


def instances(tasks):
    return ((key, row) for key, row in tasks.items() if key not in late.METADATA)


def transit_diagnostic(player, xyz, now):
    """On a rate-limited correction, retain coordinates only for scene-74 routes."""
    body = player.actor.body
    if body.spaceno != rules.SHIP or player.pending:
        return {}
    tasks = player.actor.properties.snapshot_root(TASKS, View.OWNER)
    item = tasks.get(tasks.get(CURRENT), {})
    if item.get('No') not in (GLIDER, 50605, 50606, 50608) or item.get('state') != DOING:
        return {}
    return dict(story_task=item['No'], candidate=tuple(round(n, 4) for n in xyz),
                distance=round(math.dist(body.position, xyz), 4),
                elapsed_ms=round((now - player.travel.updated) * 1000),
                remaining=round(player.travel.remaining, 4))


def instance_key(value, owned=None):
    """Decode only the identifier shape used by the lab's own stored instances."""
    if type(value) is bytes and len(value) <= 3 and value.isdigit():
        key = value.decode('ascii')
        if str(int(key)) == key:
            if int(key) in (*cycled_tasks.SCHOOL_LOOPS.values(), cycled_tasks.GUILD_LOOP):
                return key
            # FestivalService:1120 and cycled_task_consts.get_id use the
            # loop number. Only a server-issued ring can extend this set.
            item = owned.get(key) if owned else None
            if item and item.get('ID') == key and positive(item.get('cycle_number')):
                return key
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
    previous = '' if old == b'' else instance_key(old, tasks)
    target = instance_key(new, tasks)
    if target is None:
        return 'invalid_id', None
    item = tasks.get(target)
    if not item or item.get('ID') != target:
        return 'no_owner_task', None
    if item.get('state') != DOING:
        return 'not_doing', None
    current = tasks.get(CURRENT, '')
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
    return tid


def _start(tasks, number):
    tid = _offer(tasks, number)
    tasks[tid]['state'] = DOING
    tasks[CURRENT] = tid
    return tid


def _stage(tw, number):
    """Reject unrelated chapters, other objectives and unreviewed payouts."""
    if island.contains(tw, number):
        return island.stage(tw, number)
    from . import p9_guanshan, p9_zongpai
    if (number in beginner_treasury.guides(tw) or story_engine.is_generic_main(tw, number) or late.is_task(tw, number)
            or p9_guanshan.is_task(tw, number) or p9_zongpai.is_task(tw, number)):
        return tw.get('tasks', number)
    row = tw.get('tasks', number)
    if number not in (START, NEXT):
        if row['no'] != number or row.get('parallel_universes') != rules.SHIP:
            raise TableError('tasks', number, reason='unsupported_stage')
        return row
    if (row['no'] != number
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


def start_cycle(state, tid, number):
    # master_task._fetch_task and avatar/tasks.Task: one instance per loop,
    # cycle_number tracks the current ring. Do not overwrite main tracking.
    entry = state['cycled_tasks_data'][tid]
    if tid in state[TASKS] or entry['ring_task_no'] != number:
        raise FieldError((TASKS,), 'cycle_conflict')
    state[TASKS][tid] = dict(ID=tid, No=number, state=DOING, cycle_number=entry['total_cnt'] + 1)
    if cycled_tasks.school_instance(tid, state[TASKS][tid]):
        state[TASKS].setdefault(CURRENT, tid)


def _piaomiaolu_view(data, tw):
    from . import piaomiaolu
    piaomiaolu.validate(data)
    return piaomiaolu.story_view(data)


def _story_families():
    """Ordered validators. Each receives only the preceding family's remainder."""
    from . import b2_xingdang_jail, b3_jianghu_story, p11_guild_bandit_pve
    from . import p9_guanshan, p9_jianghu_adventure, p9_zongpai
    return (
        b2_xingdang_jail.story_view,
        p8_renwuzhi.story_view,
        beginner_treasury.story_view,
        b3_jianghu_story.story_view,
        _piaomiaolu_view,
        p11_guild_bandit_pve.story_view,
        p9_jianghu_adventure.story_view,
        p9_guanshan.story_view,
        p9_zongpai.story_view,
        late.story_view,
    )


def _story_view(data, tw):
    for validate_and_remove in _story_families():
        data = validate_and_remove(data, tw)
    return _cycle_view(data, tw)


def _cycle_view(data, tw):
    tasks = data[TASKS]
    cycles = data.get('cycled_tasks_data', {})
    own = set()
    for tid, item in instances(tasks):
        number = item.get('No')
        if zongmen_tasks.is_stage_task(tw, number):
            zongmen_tasks.validate_instance(data, tw, tid)
            own.add(tid)
        elif tid in cycles:
            entry = cycles[tid]
            if (item.get('ID') != tid or str(entry['No']) != tid or entry['ring_task_no'] != number
                    or item.get('cycle_number') != entry['total_cnt'] + 1
                    or item.get('state') != DOING or tw.get('tasks', number).get('task_type') != 3):
                raise FieldError((TASKS,), 'cycle_conflict')
            own.add(tid)
        elif not INSTANCE_ID.fullmatch(tid) or 'cycle_number' in item or 'kaizong_finish_game_play' in item:
            raise FieldError((TASKS,), 'invalid_task_id')
    if any(e['ring_task_no'] and key not in own for key, e in cycles.items()):
        raise FieldError((TASKS,), 'cycle_missing')
    if not own:
        return data
    return {**data, TASKS: {key: row for key, row in tasks.items()
                            if key not in own and not (key == CURRENT and row in own)}}


def validate_offer(data, tw):
    """Legacy prefix rules for prologue-74 / 15400..15410; graph rules once on generic main."""
    if tw is not None and ('piaomiaolu' in data or 'branch_task_type' in tw.rows):
        if 'base' not in data and (data.get(TASKS) or data.get(FINISHED)):
            raise FieldError((FINISHED,), 'invalid_history')
        data = _story_view(data, tw)
    tasks, done = data[TASKS], data[FINISHED]
    adventure.validate(data, tw)
    if not tasks and not done:
        return
    if tw is None or not positive(data.get('base', {}).get('school')) or not all(
            flag is True for flag in done.values()):
        raise FieldError((FINISHED,), 'invalid_history')
    school = data['base']['school']
    origin = data['base'].get('creation_school', school)
    history = set(done) - _independent_numbers(tw)
    if CURRENT in tasks and (tasks[CURRENT] == CURRENT
                             or tasks.get(tasks[CURRENT], {}).get('state') != DOING):
        raise FieldError((TASKS,), 'invalid_tracking')

    generic_mode = rules.END in history
    prologue = _prologue_chain(tw, origin)
    chain = prologue + (_island_chain(tw, origin) if prologue and len(history) >= len(prologue) else ())

    if not generic_mode:
        # Byte-identical legacy prologue / early island checks.
        if history != set(chain[:len(history)]):
            raise FieldError((FINISHED,), 'invalid_history')
        seen = set()
        for tid, item in instances(tasks):
            number = item.get('No')
            if (item.get('ID') != tid or item.get('state') not in (INIT, DOING)
                    or number in done or number in seen):
                raise FieldError((TASKS,), 'invalid_offer')
            if number in side.numbers(tw):
                side.validate(data, tw, tid)
            elif number not in adventure.CHAIN:
                if len(history) >= len(chain) or number != chain[len(history)]:
                    raise FieldError((TASKS,), 'unexpected_task')
                row = _stage(tw, number)
                rules.validate(tw, item, row)
                if data['base']['level'] < row.get('open_level', 1):
                    raise FieldError((TASKS,), 'opening_conditions')
            seen.add(number)
        if (not seen - _independent_numbers(tw) and history and len(history) not in (len(prologue), len(chain))
                and history != {START, NEXT}):
            raise FieldError((FINISHED,), 'missing_successor')
        return

    # Generic data-driven main story (15250 completed).
    ship_tasks = {n for n, r in tw.rows['tasks'].items()
                  if r.get('task_type') == 1 and r.get('parallel_universes') == rules.SHIP}
    pool = prologue if origin in tw.rows['xinshou_info'] else tuple(sorted(
        n for n, r in tw.rows['tasks'].items()
        if n in ship_tasks and (not r.get('school_no') or origin in r['school_no'])))
    prologue_pool = set(pool)
    opening = _island_chain(tw, island.SCHOOL)
    canghai = history.intersection(opening)
    if canghai and (origin != island.SCHOOL or canghai != set(opening[:len(canghai)])):
        raise FieldError((FINISHED,), 'invalid_history')
    if not story_engine.justify_history(
            tw, school, history, historical_schools=data['base'].get(late.HISTORY_SCHOOLS)):
        raise FieldError((FINISHED,), 'invalid_history')
    main_nos = {n for n, r in tw.rows['tasks'].items()
                if r.get('task_type') == 1 and r.get('parallel_universes') != rules.SHIP}
    if history - main_nos - prologue_pool:
        raise FieldError((FINISHED,), 'invalid_history')
    seq = tuple(pool) + _island_chain(tw, origin)

    seen = set()
    for tid, item in instances(tasks):
        number = item.get('No')
        if (item.get('ID') != tid or item.get('state') not in (INIT, DOING)
                or number in done or number in seen):
            raise FieldError((TASKS,), 'invalid_offer')
        if number in side.numbers(tw):
            side.validate(data, tw, tid)
        elif number not in adventure.CHAIN:
            row = _stage(tw, number)
            rules.validate(tw, item, row)
            if row.get('school_no') and school not in row['school_no']:
                raise FieldError((TASKS,), 'wrong_school')
            if _legacy_segment(tw, number):
                if number not in seq or number in history:
                    raise FieldError((TASKS,), 'unexpected_task')
                if len(history) < len(seq) and number != seq[len(history)]:
                    raise FieldError((TASKS,), 'unexpected_task')
            else:
                open_level = row.get('open_level') or 1
                if data['base']['level'] < open_level:
                    raise FieldError((TASKS,), 'opening_conditions')
                cands = story_engine.next_candidates(
                    tw, school, history, level=max(open_level, data['base']['level']), level_cap=None)
                if number not in cands and not (row.get('pre_task') and set(row['pre_task']) & history):
                    raise FieldError((TASKS,), 'unexpected_task')
        seen.add(number)
    if canghai and len(canghai) < len(opening) and not (seen - _independent_numbers(tw)):
        raise FieldError((FINISHED,), 'missing_successor')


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


def _same_step(previous, current):
    # A weighted draw may repeat the very same template in the next ring.
    return (previous.get('No') == current.get('No')
            and previous.get('cycle_number') == current.get('cycle_number'))


def material_updates(props, delivery):
    """Owner callbacks after task and inventory writes. master_task:159–161
    only closes the picker. imp_tasks:73–105,378–391 needs INSERT to index
    a new ring, and MODIFY when mini_task_util:542 can see updated counts.
    """
    if delivery.audience.view is not View.OWNER or not any(
            change.path[0] == TASKS for change in delivery.delta):
        return
    before = props.previous_root(delivery, TASKS) or {}
    for tid, item in instances(props.snapshot_root(TASKS, View.OWNER)):
        if (not _same_step(before.get(tid, {}), item)
                and cycled_tasks.school_instance(tid, item)):
            yield tid, {'task_no': item['No']}, INSERT, []
            continue
        seller = bool({'seller_stuff_num', 'need_stuffs_num'} & item.keys()) and 'cycle_number' not in item
        fields = (('normal_stuffs_num', 'seller_stuff_num', 'need_stuffs_num')
                  if seller or 'cycle_number' in item and tid != str(cycled_tasks.GUILD_LOOP)
                  else ('normal_stuffs_num',))
        if (tid in before and before[tid].get('No') == item['No']
                and (seller or item['No'] in side.numbers(story_engine.locked_catalog()) or 'cycle_number' in item)
                and item['state'] == DOING and not item.get(side.HANDED)):
            keys = [key for key in fields if before[tid].get(key) != item.get(key)]
            if keys:
                yield tid, {'task_no': item['No']}, MODIFY, keys


def _replace_cycle(remaining, tid, item):
    """Rebuild the loop's item on INSERT. A field diff would leave the
    transient STATE_DONE and the previous task's cached sys_d in place.
    """
    for idx in reversed(range(len(remaining.props))):
        path = remaining.props[idx].path
        if len(path) >= 2 and path[0].svalue == TASKS.encode() and path[1].svalue == tid.encode():
            del remaining.props[idx]
    replacement, = assignments({tid: item})
    replacement.path.add(svalue=TASKS.encode())
    remaining.props.append(replacement)


def completed_updates(props, delivery, remaining):
    """Retire a visible task while the UI can still read the item and its type.

    imp_tasks._data_modify:73–77 returns if the ID no longer exists.
    TaskService:258–271 drops the old state cache given STATE_DONE (4).
    NewWorldTaskPanel:845–861,1510–1521 checks the list before removal.
    LocalNpcManager:166–176,312–328 checks tasks_finish_map during DELETE
    (TaskService.check_task_finished:1822–1836). Move that exact committed
    assignment before the callback. Leave task removal and rewards together.
    All frames belong to a single already committed, owner-only revision.
    """
    if delivery.audience.view is not View.OWNER or not any(
            c.path[0] == TASKS for c in delivery.delta):
        return
    before = props.previous_root(delivery, TASKS) or {}
    after = props.snapshot_root(TASKS, View.OWNER)
    for tid, item in instances(before):
        if _same_step(after.get(tid, {}), item):
            continue
        terminal = 4  # avatar/tasks.STATE_DONE
        message = pb.AoiProp(guid=props.guid)
        if cycled_tasks.school_instance(tid, item):
            # Repeatable tasks never enter tasks_finish_map. A replacement
            # shares the same ID. At the end of a ring total_cnt advances.
            if tid in after:
                _replace_cycle(remaining, tid, after[tid])
            else:
                cycles = props.snapshot_root(cycled_tasks.CYCLED, View.OWNER)
                if cycles.get(tid, {}).get('total_cnt', 0) < item['cycle_number']:
                    terminal = 8  # STATE_REMOVE on abandonment, no ring credit
        else:
            if tid in after or not props.snapshot_root(FINISHED, View.OWNER).get(item['No']):
                continue
            for index, change in enumerate(remaining.props):
                if (len(change.path) == 1 and change.path[0].svalue == FINISHED.encode()
                        and change.name.ivalue == item['No'] and change.value.ivalue == 1):
                    message.props.append(change)
                    del remaining.props[index]
                    break
        state, = assignments({'state': terminal})
        state.path.add(svalue=TASKS.encode())
        state.path.add(svalue=tid.encode())
        message.props.append(state)
        if tid == before.get(CURRENT) and tid != after.get(CURRENT):
            pair, = assignments({CURRENT: [tid, after.get(CURRENT, '')]})
            pair.path.add(svalue=TASKS.encode())
            message.props.append(pair)
        yield message, (tid, {'task_no': item['No']}, DELETE, [])


async def _announce(player, tw, tid, number, event, keys=(), *, client=False, replay=False):
    session = player.session
    data = {'task_no': number}
    if rules.GAMEPLAY in keys and rules.PLAY_TIMES not in keys:
        keys = (*keys, rules.PLAY_TIMES)
    if event != DELETE:  # DELETE accompanies the transient STATE_DONE above.
        await session.reply('task_event_from_server', tid, data, event, list(keys))
    if event == INSERT:
        if client:
            await session.reply('fetch_task_back', True, OK)
        if not replay and 2 in tw.get('tasks', number).get('animation_type', ()):
            await session.reply('task_play_fetch_animation', data)
            movie = {GLIDER: GLIDER_SCENE, rules.END: rules.END}.get(number)
            if movie and tw.get('tasks', number).get('animation_no') == (movie,):
                pending = StoryMovie(movie, tid, player.view.epoch)
                if hasattr(player.air, 'arm_pending_movie'):
                    player.air.arm_pending_movie(player, pending, time.monotonic())
                else:
                    player.story_movie = pending
    elif event == DELETE:
        await session.reply('finish_task_back', True, OK, data, tid)


async def notify_locked(world, player, receipt, tid, number, event, *, client=False, keys=()):
    """Flush the committed owner projection before callbacks look up the new task."""
    session = player.session
    if event in (INSERT, DELETE):
        from . import story_monsters
        story_monsters.reconcile(world, player)
    async with movement_delivery(session):
        await world.flush_owner(player)
        await _announce(player, world.tw, tid, number, event, keys, client=client)
        if event == DELETE:
            tasks = player.actor.properties.snapshot_root(TASKS, View.OWNER)
            for follow_id, item in instances(tasks):
                if (item['No'] in side.numbers(world.tw) or number in side.numbers(world.tw)
                        or _dedicated(world.tw, item)
                        or _story_group(world.tw, item['No']) != _story_group(world.tw, number)):
                    continue
                await _announce(player, world.tw, follow_id, item['No'],
                                INSERT if item['state'] == DOING else CAN_TAKE)
        elif event == MODIFY and rules.EVENT in keys:
            await session.reply('finish_task_event_back', True, OK, tid, {'task_no': number})
    session.log('protocol', event='chapter_change', template=number, action=event,
                revision=receipt.revision, client_request=client, changed=list(keys))
    await world.app.db.delivered(receipt)


def _story_group(tw, number):
    """Limit a completion notification to newly relevant task families."""
    from . import p9_guanshan, p9_jianghu_adventure, p9_zongpai
    if number in beginner_treasury.guides(tw):
        return ('treasury', beginner_treasury.guides(tw)[number])
    if number in adventure.CHAIN:
        return 'adventure'
    if p9_jianghu_adventure.owns(tw, number):
        return 'jianghu'
    if p9_guanshan.is_task(tw, number):
        return 'guanshan'
    if p9_zongpai.is_task(tw, number):
        return 'school'
    if late.is_task(tw, number):
        return tw.get('tasks', number).get('chapter_no', 'yiwen')
    return 'main'


def _dedicated(tw, item):
    from .piaomiaolu import TASK_NUMBERS
    from .p11_guild_bandit_pve import JINLING_TASK
    return ('cycle_number' in item or item['No'] in TASK_NUMBERS or item['No'] == JINLING_TASK
            or zongmen_tasks.is_stage_task(tw, item['No']))


def _main_done(tw, done):
    from . import p9_jianghu_guide
    # The independent world guide also uses task_type=1. Its post_task
    # edges must never become a main-story offer after a cold restart.
    separate = _independent_numbers(tw).union(p9_jianghu_guide.chain(tw))
    return {n for n in done if n not in separate and tw.rows['tasks'].get(n, {}).get('task_type') == 1}


def award_story(state, world, row):
    """TW 63.1.1.79 tasks.bottom_exp → task_bottom_exp[1].bottom_exp, server-only draft.

    Nine school endings lead to 6020. Apply the floor to cumulative XP after
    the ordinary grant, under the same realm seal and in the same transaction.
    """
    late.award(state, world, row)
    if row.get('task_type') == 1 and row.get('bottom_exp'):
        base = state['base']
        floor = world.tw.get('task_bottom_exp', row['bottom_exp'])['bottom_exp']
        if base['exp'] < floor:
            level_cap.grant_exp_capped(world.tw, base, floor - base['exp'],
                                       level_cap.realm_cap(world.tw, world.app.config))


async def _offer_chapters(world, player, base, tasks, done):
    """Offers are independent from main tracking and resume without rerolling."""
    props = player.actor.properties
    from . import fenxi
    state = {'base': base, TASKS: tasks, FINISHED: done}
    if props.has_root(fenxi.ROOT):
        state[fenxi.ROOT] = props.snapshot_root(fenxi.ROOT, View.STORE)
    starts = late.entries(state, world.tw)
    if state.get(fenxi.ROOT, {}).get('selected_npc') != fenxi.FENXI_LINE_PLAYER:
        starts.pop(fenxi.FENXI_CHAPTER, None)
    if not starts:
        return
    created = []

    def accept(data):
        created.extend(late.start_available(data, world.tw))
        return b'chapter_offers'

    receipt = await world.change_locked(player, 'chapter.offers.' + uuid4().hex, accept)
    if created:
        fresh = props.snapshot_root(TASKS, View.OWNER)
        async with movement_delivery(player.session):
            await world.flush_owner(player)
            for tid, number in created:
                event = CAN_TAKE if fresh[tid]['state'] == INIT else INSERT
                await _announce(player, world.tw, tid, number, event)
    await world.app.db.delivered(receipt)


async def begin_locked(world, player, *, initial_load=False):
    """First successful load and resume of in-progress main story. No reward here."""
    scene = player.actor.body.spaceno
    if (not world.app.config.auto_chapter or player.pending
            or world.players.get(player.actor.guid) is not player or player.session.state != 'IN_GAME'):
        return
    props = player.actor.properties
    tasks = props.snapshot_root(TASKS, View.OWNER)
    main = [(tid, item) for tid, item in instances(tasks) if not _independent(world.tw, item['No'])
            and not _dedicated(world.tw, item)]
    if props.snapshot_root('attr', View.OWNER)['HP'] <= 0:
        return
    base = props.snapshot_root('base', View.OWNER)
    history = props.snapshot_root(FINISHED, View.OWNER)
    done = _main_done(world.tw, history)
    if (rules.END in done and scene != rules.SHIP and 89 <= base['level'] <= 129
            and not base.get('rebirth_level')
            and level_cap.realm_cap(world.tw, world.app.config) >= 89):
        await _offer_chapters(world, player, base, tasks, history)

    prologue_done = (set(rules.route(world.tw, base['school']))
                     if base['school'] in world.tw.rows['xinshou_info'] else set())
    opening = _island_chain(world.tw, base['school'])
    island_history = bool(opening and rules.END in done and done <= prologue_done.union(opening))
    if rules.END in done and (not island_history or opening[-1] in done):
        # Passive generic resume continues generic main story once 15250 is done.
        if scene == rules.SHIP:
            return
        # 15410 ends the reviewed island segment. Keep the landing snapshot
        # empty, then follow post_task on the next accepted ground sample.
        if initial_load and scene == island.SCENE and island_history and not main:
            return
        cap = level_cap.realm_cap(world.tw, world.app.config)
        has_generic_done = any(story_engine.is_generic_main(world.tw, n) for n in done)
        if not has_generic_done and main and not any(i['No'] in opening[:1] for _, i in main):
            # Do not override an in-progress non-generic offer.
            return
        # Fresh ship-exit landing spot contract (test_prologue.school_arrival):
        # standing motionless on the exact fetch_space_position landing of a new
        # school entry keeps tasks_data empty until the player steps off it.
        # School 6's reviewed scene-23 arrival still starts 15400 via the legacy path below.
        if not has_generic_done and not (base['school'] == island.SCHOOL and scene == island.SCENE):
            cands = story_engine.next_candidates(
                world.tw, base['school'], done, level=base['level'], level_cap=cap)
            in_entry_scene = False
            for entry_no in cands:
                entry = world.tw.get('tasks', entry_no)
                fscene, fpos = entry.get('fetch_space_no'), entry.get('fetch_space_position')
                entry_scene = fscene or entry.get('parallel_universes') or entry.get('target_space')
                if entry_scene == scene:
                    in_entry_scene = True
                    if position(fpos) and math.dist(player.actor.body.position, fpos) <= 0.5:
                        return
            if not in_entry_scene:
                return
        if has_generic_done:
            return await _resume_generic_locked(
                world, player, base['school'], done, base['level'], cap, strict_track=True)
        return await _resume_generic_locked(
            world, player, base['school'], done, base['level'], cap, strict_track=False)
    if scene not in (rules.SHIP, island.SCENE):
        return
    if base['school'] not in world.tw.rows['xinshou_info']:
        return
    if main and main[0][1]['state'] == DOING and CURRENT in tasks:
        return
    if scene == island.SCENE:
        if not opening or rules.END not in done or opening[-1] in done:
            return
    elif rules.END in done:
        return
    chain = rules.route(world.tw, base['school'])
    if scene == island.SCENE:
        if not done.issuperset(chain):
            return
        chain += opening
    if len(done) >= len(chain):
        return
    number = chain[len(done)]
    if base['level'] < _stage(world.tw, number).get('open_level', 1):
        return

    def accept(state):
        if not main:
            _start(state[TASKS], number)
        else:
            tid = main[0][0]
            state[TASKS][tid]['state'] = DOING
            state[TASKS][CURRENT] = tid
        return b'chapter'

    receipt = await world.change_locked(player, uuid4().hex, accept)
    tid = props.snapshot_root(TASKS, View.OWNER)[CURRENT]
    await notify_locked(world, player, receipt, tid, number, INSERT)


async def _resume_generic_locked(world, player, school, done, level, cap, *, strict_track=False):
    """Promote a matching active task or start the frontier candidate. Returns its No."""
    tw = world.tw
    props = player.actor.properties
    tasks = props.snapshot_root(TASKS, View.OWNER)
    current = tasks.get(CURRENT)
    if strict_track and current and tasks.get(current, {}).get('state') == DOING:
        item = tasks[current]
        if story_engine.is_generic_main(tw, item.get('No')):
            return item['No']
    saved = props.snapshot_root(TASKS, View.STORE)
    cands = late.main_frontier(tw, done, school, min(level, cap or level), saved.get(late.CHOICES))
    if cands is None:
        cands = story_engine.next_candidates(tw, school, done, level=level, level_cap=cap,
                                             choices=saved.get(late.CHOICES))
    active = [(tid, i) for tid, i in instances(tasks)
              if i['No'] not in _independent_numbers(tw) and story_engine.is_generic_main(tw, i['No'])]
    pick_tid = None
    if strict_track and current and tasks.get(current, {}).get('state') == DOING:
        item = tasks[current]
        if item.get('No') not in _independent_numbers(tw) and not story_engine.is_generic_main(tw, item['No']):
            # An unrelated side/adventure chain is currently tracked; do not override it.
            return None
    for n in cands:
        hits = [(tid, i) for tid, i in active if i['No'] == n and i['state'] in (INIT, DOING)]
        if hits:
            pick_tid, pick_item = hits[0]
            number = n
            break
    else:
        if active and strict_track and any(i['state'] == DOING and not tw.get(
                'tasks', i['No']).get('instance_id') for _, i in active):
            return None
        if not cands:
            return None
        number = cands[0]
        pick_tid = None
        pick_item = None

    def accept(state):
        if pick_tid and pick_tid in state[TASKS]:
            state[TASKS][pick_tid]['state'] = DOING
            state[TASKS][CURRENT] = pick_tid
            tid_local = pick_tid
        else:
            tid_local = _start(state[TASKS], number)
        _refresh_material_progress(state, tw, tid_local)
        return b'chapter'

    receipt = await world.change_locked(player, 'chapter.resume.' + uuid4().hex, accept)
    tid = props.snapshot_root(TASKS, View.OWNER)[CURRENT]
    event = INSERT if pick_item is None or pick_item['state'] == INIT else MODIFY
    if event == INSERT:
        await notify_locked(world, player, receipt, tid, number, INSERT)
    else:
        async with movement_delivery(player.session):
            await world.flush_owner(player)
        await world.app.db.delivered(receipt)
    return number


async def advance_generic_locked(world, player):
    """Explicitly advance/resume the generic main story. Return the active task number or None."""
    if (not world.app.config.auto_chapter or player.pending
            or world.players.get(player.actor.guid) is not player or player.session.state != 'IN_GAME'
            or player.actor.properties.snapshot_root('attr', View.OWNER)['HP'] <= 0):
        return None
    props = player.actor.properties
    base = props.snapshot_root('base', View.OWNER)
    done = _main_done(world.tw, props.snapshot_root(FINISHED, View.OWNER))
    if rules.END not in done:
        return None
    cap = level_cap.realm_cap(world.tw, world.app.config)
    result = await _resume_generic_locked(world, player, base['school'], done, base['level'], cap)
    from . import story_monsters
    story_monsters.reconcile(world, player)
    return result


async def recover_locked(world, player):
    """The login snapshot already includes committed rewards and completed tasks."""
    session = player.session
    if session.chapter_recovered or player.pending:
        return
    props = player.actor.properties
    if not props.has_root('adventure') and any(
            item['state'] == DOING and world.tw.get('tasks', item['No']).get('need_collection_stuff_no')
            for _, item in instances(props.snapshot_root(TASKS, View.OWNER))):
        # Older saves can already be at a collection step without ever having
        # entered the adventure system. Enable the shared mining tick on login.
        def restore_timer(data):
            data.setdefault('adventure', {})
            return b'collection'
        receipt = await world.change_locked(player, uuid4().hex, restore_timer)
        await world.app.db.delivered(receipt)
    receipts = [r for r in await world.app.db.pending(props.entity_id)
                if r.operation.startswith('chapter.finish_task.') and r.result == b'finished'
                and r.revision <= props.revision]
    if receipts:
        if props.snapshot_root(TASKS, View.OWNER):
            await replay_locked(world, player)
        for receipt in receipts:
            await world.app.db.delivered(receipt)
        session.log('protocol', event='chapter_recovered', count=len(receipts), revision=props.revision)
    session.chapter_recovered = True
    if props.has_root('adventure'):
        from . import p9_jianghu_adventure
        await p9_jianghu_adventure.resume_selection(player, world.tw)
    # The stored body stays at home. Recover the tracked room before the
    # school landing or the completed-school hub can replace its destination.
    if (world.app.config.auto_chapter and player.actor.body.spaceno == world.visits.home
            and await enter_drama_locked(world, player, 'chapter_resume')):
        return
    # A guest map is not persisted. After the public handoff a return to
    # the original school instance can strand an active adventure there:
    # scene_info.space_type=10 does not permit public coach travel.
    if (world.app.config.auto_chapter and player.actor.body.spaceno == rules.SHIP
            and player.travel and not player.combat.dead and not player.story_movie
            and props.snapshot_root('attr', View.OWNER)['HP'] > 0):
        hub = story_engine.completed_school_hub(world.tw, props.snapshot_root(FINISHED, View.OWNER))
        if hub and await _teleport_locked(world, player, *hub, reason='chapter_resume'):
            return
    await world.visits.leave_ship(player)


async def movie_expired_locked(world, player, movie):
    # Only the ordinary exit may move a player, and only after a real hand-in.
    if (movie.epoch != player.view.epoch or player.pending or player.story_movie
            or player.actor.body.spaceno != rules.SHIP or not world.app.config.auto_chapter
            or player.session.state != 'IN_GAME' or world.players.get(player.actor.guid) is not player):
        return
    props = player.actor.properties
    if (movie.number == rules.END and movie.tid not in props.snapshot_root(TASKS, View.OWNER)
            and props.snapshot_root(FINISHED, View.OWNER).get(rules.END) is True):
        await world.visits.leave_ship(player)


async def settle_ready_locked(world, player):
    """TW task_checker:10–15 gates NPC turn-in on finish_npc_no.
    StateNavigate:844 can issue a manual fallback, but the shop and gameplay
    panels need not navigate again. Reuse the locked hand-in, including its
    ownership, location, graph, reward and transaction checks. Never synthesize
    a client objective. Only rescan after an edit or a restored checkpoint.
    """
    if (player.pending or player.air.active or player.story_movie or player.combat.dead
            or player.session.state != 'IN_GAME' or world.players.get(player.actor.guid) is not player):
        return
    props = player.actor.properties
    player.check_task_completion = False
    player.task_completion_epoch = player.view.epoch
    owned = props.snapshot_root(TASKS, View.OWNER)
    for tid, item in instances(owned):
        if (item.get('state') != DOING or item.get('ID') != tid
                or not (item.get(rules.PLAY_TIMES) or any(item.get('seller_stuff_num', {}).values()))):
            continue
        row = world.tw.get('tasks', item['No'])
        school = 'cycle_number' in item and tid in cycled_tasks.school_ids(world.tw)
        if (row.get('finish_npc_no') or row.get('receiver_id') or row.get('complete_qiyu_group')
                or row.get('change_school') or not school and _dedicated(world.tw, item)
                or row.get('parallel_universes', player.actor.body.spaceno) != player.actor.body.spaceno
                or _missing(world.tw, row, item)):
            continue
        if school and not cycle_ready(world.tw, item, row, player.actor.body):
            continue
        if row.get('seller_stuff_no'):
            snapshot = props.snapshot(View.OWNER)
            if school:
                snapshot[cycled_tasks.CYCLED] = props.snapshot_root(cycled_tasks.CYCLED, View.STORE)
            if task_materials.check(snapshot, world.tw, tid):
                continue
        await request_locked(world, player, 'finish_task', tid.encode('ascii'), automatic=True)
        if player.pending or player.check_task_completion:
            # Re-evaluate successors from the newly committed snapshot next tick.
            return


async def replay_locked(world, player):
    """Local retry after a lost task notification. No state edits or animation restart."""
    tasks = player.actor.properties.snapshot_root(TASKS, View.OWNER)
    if player.pending or not tasks:
        raise ValueError('No active task')
    async with movement_delivery(player.session):
        await world.flush_owner(player)
        for tid, item in instances(tasks):
            event = INSERT if item['state'] == DOING else CAN_TAKE
            await _announce(player, world.tw, tid, item['No'], event, replay=True)


def target(tw, player):
    tasks = player.actor.properties.snapshot_root(TASKS, View.OWNER)
    body = player.actor.body
    for tid, item in sorted(instances(tasks), key=lambda pair: pair[0] != tasks.get(CURRENT)):
        row = tw.get('tasks', item['No'])
        if row.get('need_collection_stuff_no'):
            from .task_collection import placement
            if pose := placement(tw, row, item, body.spaceno, body.position):
                return pose[1:]
        if item['No'] in adventure.CHAIN:
            if body.spaceno != adventure.SCENE:
                continue
            # The follow-up dialogue still belongs at the collection point.
            if item['No'] in adventure.COLLECTIONS:
                return row['collection_stuff_pos'], row['collection_stuff_yaw']
            point = tw.get('spaces.s5.npc', adventure.SERIAL)
            return point['position'], point['orientation']
        if item['No'] in side.numbers(tw) and body.spaceno == row['receiver_space_id']:
            if not item.get(rules.DESTINATION):
                return row['target_position'], body.yaw
            point = side.placement(tw, row)
            return point['position'], point['orientation']
        generic = story_engine.is_generic_main(tw, item['No']) and not island.contains(tw, item['No'])
        for field in _missing(tw, row, item):
            if field == rules.DIALOG and not row.get('finish_npc_no') and not generic:
                continue
            if field in (ENTERED, rules.EVENT, rules.DESTINATION, rules.DIALOG):
                try:
                    point, scene = rules.destination(tw, row, field)
                    if body.spaceno == scene and rules.in_range(tw, row, field, body.spaceno, point):
                        return point, row.get('target_position_yaw', body.yaw)
                except (TableError, KeyError, TypeError):
                    pass
            if not generic:
                continue
            if field == rules.DIALOG and row.get('finish_npc_no'):
                pts = story_engine.npc_points(tw, body.spaceno, row['finish_npc_no'])
                if pts:
                    return pts[0], body.yaw
            if field == rules.DEBATE and row.get('ques_npc_no'):
                pts = story_engine.npc_points(tw, body.spaceno, row['ques_npc_no'])
                if pts:
                    return pts[0], body.yaw
            if field == rules.FOLLOW and position(row.get('follow_npc_position')):
                if body.spaceno == row.get('follow_npc_scene'):
                    return row['follow_npc_position'], body.yaw
            if field in (rules.CUTSCENE, rules.LETTER, rules.PINTU, rules.GAMEPLAY, rules.NORMAL_Q,
                         rules.DEBATE, rules.FOLLOW, rules.DIALOG):
                return body.position, body.yaw
    raise ValueError('No task location in this scene')


def _grant_event_items(state, world, item, row):
    """npcs.get_item_no/get_item_num granted when the player finishes an event NPC objective."""
    from .task_items import NormalItems, TaskItems
    no = row.get('event_npc_no')
    npc = world.tw.rows.get('npcs', {}).get(no) if no else None
    if not npc or not npc.get('get_item_no'):
        return
    nums = npc.get('get_item_num') or tuple(1 for _ in npc['get_item_no'])
    if len(nums) != len(npc['get_item_no']):
        return
    tw = world.tw
    # npcs[502142..502144] consume the paper/brush purchased on the prior
    # school step and produce the painting. Apply both in the objective edit.
    if 'cycle_number' in item and npc.get('item_no'):
        costs = dict(zip(npc['item_no'], npc['item_num'], strict=True))
        if not task_materials.take(state, tw, {'need_stuffs_num': costs}, None):
            raise FieldError((TASKS,), 'event_materials')
    for ino, qty in zip(npc['get_item_no'], nums):
        if not positive(ino) or not positive(qty):
            continue
        if ino in tw.rows.get('stuff_items', {}) or ino in tw.rows.get('bind_items', {}):
            (getattr(world, 'normal_items', None) or NormalItems.load(tw)).grant(state, ino, qty)
        elif ino in tw.rows.get('task_stuffs', {}):
            (getattr(world, 'task_items', None) or TaskItems.load(tw)).grant(state, ino, qty)


async def play_finish_animation(player, tid, row):
    """TW 63.1.1.79 server-only draft. Resume one pending hand-in on its callback.

    imp_tasks:368 resolves task_no to the owned ID. TaskService:1318–1327
    calls finish_task_animation(tid) without another finish_task (Wave 9
    P15073–81). Main chapters have a separate second hand-in, e.g. 50606.
    A standalone animation objective never implies intent to hand in.
    """
    session = player.session
    if row.get('task_type') != 1:
        session.finish_after_animation = (tid, row['no'], player.view.epoch)
    await session.reply('task_play_finish_animation', {'task_no': row['no']})


def gameplay_targets(tw, tasks, event, scene, *, param=None):
    """Bind an authoritative gameplay event to pending, owned instances."""
    game = rules.PLAY_EVENTS[event]
    for tid, item in instances(tasks):
        if item.get('state') != DOING or item.get('ID') != tid:
            continue
        row = tw.get('tasks', item['No'])
        if (row.get('task_play_finish') == (game,)
                and row.get('task_play_finish_param') == (None if param is None else (param,))
                and row.get('parallel_universes', scene) == scene
                and item.get(rules.GAMEPLAY, 0) < rules.play_quota(row)):
            yield tid, row


async def _mark(world, player, tid, number, field, *, value=None):
    generic = (story_engine.is_generic_main(world.tw, number) and not _legacy_segment(world.tw, number)
               or tid in cycled_tasks.school_ids(world.tw))

    def change(state):
        entry = state[TASKS][tid]
        if field == rules.GAMEPLAY:
            row = world.tw.get('tasks', number)
            if not rules.advance_play(entry, row, value):
                raise FieldError((TASKS,), 'invalid_gameplay')
        elif value is not None:
            entry[field] = value
        elif field in rules._INT_FIELDS:
            entry[field] = 1
        else:
            entry[field] = True
        if generic:
            row = world.tw.get('tasks', number)
            if field == rules.EVENT:
                _grant_event_items(state, world, entry, row)
            return b'objective' + ('|' + ','.join(_refresh_material_progress(state, world.tw, tid))).encode()
        return b'objective'

    receipt = await world.change_locked(player, uuid4().hex, change)
    keys = (field,)
    if generic and isinstance(receipt.result, bytes) and b'|' in receipt.result:
        extra = receipt.result.split(b'|', 1)[1].decode().split(',')
        keys = tuple([field] + [k for k in extra if k and k != field])
    await notify_locked(world, player, receipt, tid, number, MODIFY, keys=keys,
                        client=field != ENTERED)
    pending = getattr(player.session, 'finish_after_animation', None)
    if field == rules.CUTSCENE and pending and pending == (tid, number, player.view.epoch):
        # Consume before rechecking ownership, materials, rewards and transfer
        # through the normal locked handler. A replay cannot settle twice.
        player.session.finish_after_animation = None
        return await request_locked(world, player, 'finish_task', tid.encode('ascii'))


async def check_trap_locked(world, player):
    """Only accepted ground movement can satisfy a trap. No reward on entry."""
    props = player.actor.properties
    if props.snapshot_root('attr', View.OWNER)['HP'] <= 0:
        return
    tasks = props.snapshot_root(TASKS, View.OWNER)
    for tid, item in instances(tasks):
        if item['state'] != DOING or item.get(ENTERED):
            continue
        if item['No'] in _independent_numbers(world.tw):
            continue
        row = world.tw.get('tasks', item['No'])
        body = player.actor.body
        if not row.get('target_trap') or body.spaceno != row.get('trap_space_no'):
            continue
        inside = False
        try:
            inside = _inside(world.tw, row, body.position)
        except TableError:
            inside = False
        if not inside and story_engine.is_generic_main(world.tw, item['No']) and not _legacy_segment(world.tw, item['No']):
            inside = story_engine.in_range_generic(world.tw, row, ENTERED, body.spaceno, body.position)
        if inside:
            await _mark(world, player, tid, item['No'], ENTERED)


async def _teleport_locked(world, player, space, xyz=None, yaw=None, *, reason='task_inst'):
    """Start a visit or relocate within the current scene. Only a position frame confirms arrival."""
    session, body = player.session, player.actor.body
    if (player.pending or session.state != 'IN_GAME' or world.players.get(player.actor.guid) is not player
            or space in session.missing_maps or not positive(space) or space not in world.tw.rows['scene_info']):
        return False
    # Team map numbers also carry ordinary story traps. A player must
    # actually belong to the team's instance before that restriction applies.
    if (world.visits.is_solo_or_duel(body.spaceno) or world.visits.is_solo_or_duel(space)
            or world.dungeons is not None and world.dungeons.instance_for_player(player) is not None):
        return False
    if space == body.spaceno:
        if position(xyz):
            use_yaw = body.yaw if yaw is None or abs(yaw) > math.tau else float(yaw)
            await world.transform_locked(player, tuple(map(float, xyz)), use_yaw, source='chapter')
        return False
    scene = world.visits.scene(space)
    target_xyz = tuple(map(float, xyz)) if position(xyz) else scene['spawn']
    target_yaw = float(yaw) if yaw is not None and abs(yaw) <= math.tau else scene['yaw']
    await world.visits.story_transfer(player, space, target_xyz, target_yaw, reason)
    return True


def on_kill(state, tw, monster_no, *, task_id, scene):
    """Credit the actual encounter, never a second copy of the same template."""
    if not positive(monster_no) or not positive(scene):
        return False
    changed = p8_renwuzhi.training_kill(state, tw, monster_no, task_id, scene)
    for tid, item in instances(state[TASKS]):
        if item['state'] != DOING or item.get('ID') != tid:
            continue
        row = tw.get('tasks', item['No'])
        if task_id is not None:
            if tid != task_id or row.get('special_monsters_world') != scene:
                continue
            if row.get('task_type') == 2 and late.is_task(tw, item['No']) and late.request_error(
                    state, tw, item['No']):
                # A role switch may precede the next private-view reconciliation.
                continue
            field = rules.KILLS
        else:
            if scene not in row.get('normal_monsters_world', ()):
                continue
            field = rules.NORMAL
        need = rules.quotas(row, field).get(monster_no, 0)
        have = item.get(field, {}).get(monster_no, 0)
        if have < need:
            item.setdefault(field, {})[monster_no] = have + 1
            changed = True
    return changed


async def notify_kills_locked(world, player, killed_numbers):
    tasks = player.actor.properties.snapshot_root(TASKS, View.OWNER)
    for tid, item in instances(tasks):
        fields = [k for k in (rules.KILLS, rules.NORMAL)
                  if set(killed_numbers).intersection(item.get(k, {}))]
        if fields:
            async with movement_delivery(player.session):
                await world.flush_owner(player)
                await _announce(player, world.tw, tid, item['No'], MODIFY, fields)
            player.session.log('protocol', event='chapter_change', template=item['No'],
                               action=MODIFY, changed=fields, client_request=False,
                               revision=player.actor.properties.revision)


async def _failure(session, name, tid, number, code):
    async with movement_delivery(session):
        if name == 'fetch_task':
            await session.reply('fetch_task_back', False, code)
        elif name == 'finish_task':
            await session.reply('finish_task_back', False, code, {'task_no': number}, tid)
        elif name == 'try_finish_task_event':
            await session.reply('finish_task_event_back', False, code, tid, {'task_no': number})
    return 'task_conditions'


async def _reward_failure(session, tid, number, exc):
    full = exc.reason in ('bag_full', 'over_limit')
    session.log('protocol', event='task_reward_rejected', template=number, reason=exc.reason)
    await _failure(session, 'finish_task', tid, number, task_materials.REWARD if full else STATE_ERROR)
    return 'reward_capacity' if full else 'reward_invalid'


async def offer_side_locked(world, player, number=side.NUMBER):
    row = side.stage(world.tw, number)
    props = player.actor.properties
    if (not world.app.config.auto_chapter or player.pending or player.actor.body.spaceno != row['receiver_space_id']
            or not world.task_receiver or props.snapshot_root('attr', View.OWNER)['HP'] <= 0
            or number in props.snapshot_root(FINISHED, View.OWNER)
            or any(t['No'] == number for _, t in instances(props.snapshot_root(TASKS, View.OWNER)))
            or props.snapshot_root('base', View.OWNER)['level'] < row['open_level']):
        raise ValueError('Unavailable quest')

    def accept(state):
        _start(state[TASKS], number)
        return b'side'

    receipt = await world.change_locked(player, uuid4().hex, accept)
    tid = props.snapshot_root(TASKS, View.OWNER)[CURRENT]
    await notify_locked(world, player, receipt, tid, number, INSERT)


async def _side_locked(world, player, name, tid, item, stuffs):
    tw, body = world.tw, player.actor.body
    number = item['No']
    row = side.stage(tw, number)
    if body.spaceno != row['receiver_space_id'] or not world.task_receiver:
        return 'wrong_scene'
    if name == 'finish_task_position':
        if (player.air.active or item.get(rules.DESTINATION)
                or not rules.in_range(tw, row, rules.DESTINATION, body.spaceno, body.position)):
            return 'wrong_destination'
        return await _mark(world, player, tid, number, rules.DESTINATION)
    if not side.nearby(world, player, row):
        return await _failure(player.session, name, tid, number, task_materials.NPC)
    snapshot = player.actor.properties.snapshot(View.STORE)
    if name == side.HAND_IN:
        def submit(state):
            return task_materials.hand_in(state, tw, tid, stuffs, scene=body.spaceno,
                                          npc_no=world.task_receiver.template)
        if submit(snapshot):
            return 'invalid_hand_in'

        def debit(state):
            if submit(state):
                raise FieldError((TASKS,), 'hand_in_conflict')
            return b'hand_in'

        receipt = await world.change_locked(player, 'chapter.hand.' + tid, debit)
        await notify_locked(world, player, receipt, tid, number, MODIFY, client=True,
                            keys=(side.HANDED, side.NORMAL, 'normal_stuffs_num'))
        return
    if name not in ('finish_npc_dialog', 'finish_task'):
        return 'unrelated_action'
    err = task_materials.check(snapshot, tw, tid)
    if err or not item.get(rules.DESTINATION):
        return await _failure(player.session, name, tid, number, err or rules.REQUIRED[rules.DESTINATION])
    if name == 'finish_npc_dialog':
        if item.get(rules.DIALOG):
            return 'already_spoken'
        return await _mark(world, player, tid, number, rules.DIALOG)
    if not item.get(rules.DIALOG):
        return await _failure(player.session, name, tid, number, rules.REQUIRED[rules.DIALOG])

    def finish(state):
        if task_materials.settle(state, tw, tid):
            raise FieldError((TASKS,), 'hand_in_conflict')
        rules.award(state, world, row)
        state[FINISHED][number] = True
        tasks = state[TASKS]
        del tasks[tid]
        if tasks.get(CURRENT) == tid:
            tasks.pop(CURRENT)
            for key, active in instances(tasks):
                if active['state'] == DOING:
                    tasks[CURRENT] = key
                    break
        return b'finished'

    try:
        receipt = await world.change_locked(player, 'chapter.finish_task.' + tid, finish)
    except rules.RewardError as exc:
        return await _reward_failure(player.session, tid, item['No'], exc)
    await notify_locked(world, player, receipt, tid, number, DELETE, client=True)


class SettlementInterrupted(ConnectionError):
    """Local, one-use disconnect at the boundaries of an actual chapter reward."""


def arm_interrupt(player, mode):
    session = player.session
    if mode == 'cancel':
        session.chapter_interrupt = None
        return dict(armed=False)
    tasks = player.actor.properties.snapshot_root(TASKS, View.OWNER)
    tid = tasks.get(CURRENT)
    item = tasks.get(tid)
    if (mode not in ('lost', 'rollback') or player.pending or session.state != 'IN_GAME'
            or not item or item['No'] in _independent_numbers(session.app.world.tw) or item['state'] != DOING
            or session.chapter_interrupt is not None):
        raise ValueError('Invalid chapter interruption')
    session.chapter_interrupt = (tid, mode)
    return dict(armed=True, task=item['No'], mode=mode)


def active_drama(world, player, *, tid=None, scene=None, resume=False):
    """TaskService:1684. Only a server-owned doing task can name a private room.

    Prefer the tracked task on login and coach navigation. Some fetch flows
    do not select it. In that case require a single eligible task.
    """
    props, tw = player.actor.properties, world.tw
    bag = props.snapshot_root(TASKS, View.OWNER)
    if tid is None and scene is None:
        tid = bag.get(CURRENT)
    choices = []
    for key, item in instances(bag):
        if (tid is not None and key != tid or item.get('state') != DOING or item.get('ID') != key):
            continue
        row = tw.rows['tasks'].get(item['No'])
        destination = story_engine.resume_destination if resume else story_engine.drama_destination
        dest = row and destination(tw, row)
        if not dest or scene is not None and scene != dest:
            continue
        base = props.snapshot_root('base', View.OWNER)
        done = props.snapshot_root(FINISHED, View.OWNER)
        if (done.get(item['No']) or base['level'] < row.get('open_level', 1)
                or row.get('school_no') and base['school'] not in row['school_no']
                or _dedicated(tw, item) or world.visits.is_dungeon(dest)):
            continue
        if not late.story_access(tw, props, row, key):
            continue
        route = story_engine.drama_entry(tw, row, done, resume=resume)
        if key == bag.get(CURRENT):
            return route
        if route:
            choices.append(route)
    return choices[0] if len(choices) == 1 else None


async def enter_drama_locked(world, player, reason, *, tid=None, scene=None, route=None, exiting=False):
    """Share the ordinary visit handshake and travel restrictions across all entry paths."""
    from . import coach, visits
    route = route or active_drama(world, player, tid=tid, scene=scene,
                                   resume=reason == 'chapter_resume')
    if not route:
        return False
    room = route.scene
    origin = player.actor.body.spaceno
    if (not coach.available(world, player) or not exiting and room in player.session.missing_maps
            or world.tw.get('scene_info', origin).get('is_persona')):
        return False
    if exiting:
        if origin != room:
            return False
        public = visits.public_scenes(world.scenes)
        for dest, point in story_engine.drama_exits(world.tw, route):
            if (dest in public and dest not in player.session.missing_maps
                    and not world.visits.is_dungeon(dest)):
                return await _teleport_locked(world, player, dest, point, reason=reason)
        return False
    if origin == room:
        return True  # A repeated navigation callback must not reset the pose or the view.
    if (origin != world.visits.home and origin not in story_engine.drama_rooms(world.tw)
            and world.tw.get('scene_info', origin).get('space_type') != coach.OPEN_WORLD):
        return False
    return await _teleport_locked(world, player, room, route.position, route.yaw, reason=reason)


async def _transfer_to_task_inst_locked(world, player, tid, row):
    """try_transfer_to_task_inst: move owner into the task's parallel instance scene."""
    tw = world.tw
    if story_engine.drama_destination(tw, row):
        if not await enter_drama_locked(world, player, 'task_inst', tid=tid):
            return 'invalid_story_destination'
        return None
    if row.get('task_type') == 2:
        if not late.active_extra(tw, player.actor.properties, row, tid):
            return 'unsupported_request'
    elif not story_engine.is_generic_main(tw, row['no']) or island.contains(tw, row['no']):
        return 'unsupported_request'
    space = (row.get('parallel_universes') or row.get('fetch_space_no')
             or row.get('task_npc_world') or row.get('target_space') or row.get('special_monsters_world'))
    if not positive(space):
        return 'invalid_story_destination'
    target = story_engine.transfer_target(tw, row, space)
    if not target or target[0] != space:
        return 'invalid_story_destination'
    _, xyz, yaw = target
    moved = await _teleport_locked(world, player, space, xyz, yaw, reason='task_inst')
    if not moved and player.actor.body.spaceno != space:
        return 'invalid_story_destination'
    # The first post-arrival world tick rebuilds the private view.
    player.session.log('protocol', event='task_inst_transfer', task=row['no'], scene=space, moved=moved)
    return None


async def _abandon_generic_locked(world, player, tid, number, item, row):
    """abandon_task: reset progress on the same instance when init_cancel == 1."""
    session = player.session
    if not story_engine.is_generic_main(world.tw, number) or island.contains(world.tw, number):
        return 'unsupported_request'
    if row.get('init_cancel') != 1 or item['state'] not in (DOING, FAILED) or item.get(late.TOKEN):
        await session.reply('abandon_task_back', False, CANNOT_ABANDON, {'task_no': number}, False)
        return 'cannot_abandon'

    def reset(state):
        late.clear_debate(state, world.tw, number)
        state[TASKS][tid] = {'ID': tid, 'No': number, 'state': DOING}
        state[TASKS][CURRENT] = tid
        _refresh_material_progress(state, world.tw, tid)
        return b'abandoned'

    receipt = await world.change_locked(player, 'chapter.abandon.' + tid + '.' + uuid4().hex, reset)
    from . import story_monsters
    story_monsters.reconcile(world, player)
    async with movement_delivery(session):
        await world.flush_owner(player)
        await session.reply('task_event_from_server', tid, {'task_no': number}, MODIFY, [])
        await session.reply('abandon_task_back', True, OK, {'task_no': number}, False)
    await world.app.db.delivered(receipt)
    await enter_drama_locked(world, player, 'task_restart', tid=tid)
    return None


async def _generic_hand_in_locked(world, player, name, tid, number, row, item, stuffs):
    tw, body = world.tw, player.actor.body
    if not row.get('receiver_id') or not _material_targets(tw, row, props_level(player)):
        return 'unsupported_request'
    snapshot = player.actor.properties.snapshot(View.OWNER)
    if tid in cycled_tasks.school_ids(tw):
        snapshot['cycled_tasks_data'] = player.actor.properties.snapshot_root('cycled_tasks_data', View.STORE)

    def try_submit(state):
        return task_materials.hand_in(state, tw, tid, stuffs, scene=body.spaceno, npc_no=row['receiver_id'])

    pre = try_submit(snapshot)
    if pre:
        return await _failure(player.session, name, tid, number, pre if isinstance(pre, int) else task_materials.BAD_ITEMS)

    def submit(state):
        if task_materials.hand_in(state, tw, tid, stuffs, scene=body.spaceno, npc_no=row['receiver_id']):
            raise FieldError((TASKS,), 'hand_in_conflict')
        _refresh_material_progress(state, tw, tid)
        return b'hand_in'

    receipt = await world.change_locked(player, 'chapter.hand.' + tid + '.' + uuid4().hex, submit)
    keys = [rules.HAND_IN]
    if row.get('normal_stuffs_no'):
        keys.append(rules.NORMAL_HAND)
    keys.extend(('normal_stuffs_num', 'need_stuffs_num'))
    await notify_locked(world, player, receipt, tid, number, MODIFY, client=True, keys=tuple(dict.fromkeys(keys)))
    return None


def props_level(player):
    return player.actor.properties.snapshot_root('base', View.OWNER)['level']


def _near_receiver(tw, row, body):
    if body.spaceno != row.get('receiver_space_id'):
        return False
    pts = story_engine.npc_points(tw, body.spaceno, row.get('receiver_id'))
    if pts:
        return any(math.dist(body.position, p) <= max(rules.NPC_RADIUS, story_engine._find_radius(tw))
                   for p in pts)
    return True


def valid_answer_percent(percent, row=None):
    # TW normal_answer_panel.py:284 and normal_answer_panel_new.py:405 both
    # submit float(_right) / _sum. TaskService:1607 forwards the ratio unchanged.
    if type(percent) not in (int, float) or not 0 <= percent <= 1:
        return False
    if not row:
        return True
    correct = row['ques_num'] * percent
    return (not row.get('ques_all_right') or percent == 1) and math.isclose(
        correct, round(correct), abs_tol=1e-6)


def _school_destination(tw, tid, row):
    # state_navigate:1434–1457 reads target_space and target_position
    # independently. Infer a missing map only for a local continuation when
    # the predecessor, loop NPC and authored scene name all agree.
    if row.get('target_position') and not row.get('target_space') and not row.get('parallel_universes'):
        scene = tw.get('loop_task', int(tid)).get('npc_space')
        previous = row.get('pre_task', ())
        if (scene and previous and row.get('scene_name')
                and tw.get('scene_info', scene).get('name') == row['scene_name']
                and all(tw.get('tasks', n).get('task_npc_world') == scene for n in previous)):
            return dict(row, target_space=scene)
    return row


async def _school_objective(world, player, name, tid, item, row, stuffs, extra):
    """TaskService uses the same objective RPCs with a short loop ID."""
    body, tw = player.actor.body, world.tw
    if player.air.active:
        return 'task_conditions'
    if name == guild_tasks.TALK:
        return await guild_tasks.objective(world, player, name, tid, item, stuffs)
    pending = _missing(tw, row, item)
    if name == side.HAND_IN:
        if (rules.HAND_IN not in pending
                or not story_engine.near_npc(tw, body, row['receiver_space_id'], row['receiver_id'])):
            return 'task_conditions'
        return await _generic_hand_in_locked(world, player, name, tid, row['no'], row, item, stuffs)
    key = rules.REQUESTS.get(name)
    if key not in pending:
        return 'unrelated_action'
    if key == rules.DEBATE:
        if (len(extra) != 2 or not isinstance(stuffs, (list, tuple)) or extra[1] != []
                or not story_engine.debate_choice(tw, row['ques_argue_no'], stuffs, extra[1])[0]
                or late._outcome(tw, row['no'], extra[0]) != ()):
            return 'debate_branch'
    if key == rules.GAMEPLAY and (type(stuffs) is not int or stuffs in rules.PLAY_EVENTS.values()
                                  or row.get('task_play_finish') != (stuffs,)):
        return 'task_conditions'
    if key == rules.NORMAL_Q and not valid_answer_percent(stuffs, row):
        return 'task_conditions'
    if key == rules.CUTSCENE and len(pending) != 1:
        return 'premature_animation'
    if key == rules.DESTINATION:
        row = _school_destination(tw, tid, row)
    if (key == rules.EVENT and row.get('need_event_no') != row.get('event_npc_no')
            or not rules.in_range(tw, row, key, body.spaceno, body.position)):
        return await _failure(player.session, name, tid, row['no'], rules.REQUIRED[key])
    try:
        await _mark(world, player, tid, row['no'], key,
                    value=stuffs if key == rules.GAMEPLAY else None)
    except FieldError as exc:
        if exc.reason not in ('event_materials', 'bag_full', 'over_limit'):
            raise
        code = task_materials.SPECIAL if exc.reason == 'event_materials' else task_materials.REWARD
        return await _failure(player.session, name, tid, row['no'], code)


async def _cycle_request(world, player, name, tid, item, stuffs=None, *extra):
    """TaskService:501 and master_task:135. Never finish an unverified objective."""
    session, body, tw = player.session, player.actor.body, world.tw
    now = time.time()
    props = player.actor.properties
    if props.snapshot_root('attr', View.OWNER)['HP'] <= 0 or world.visits.is_dungeon(body.spaceno):
        return 'state_error'
    number = item['No'] if item else None
    if not item and name != 'fetch_task':
        return 'no_owner_task'
    guild_ring = tid == str(cycled_tasks.GUILD_LOOP)
    if item and (tid in guild_tasks.FORCE_LOOPS or guild_ring and name == 'try_transfer_to_task_inst'):
        return await guild_tasks.force_action(world, player, name, tid, item, stuffs)
    if item and name != 'try_transfer_to_task_inst' and 'force_richang_task' in tw.rows:
        from . import b2_guild_force
        if b2_guild_force.is_force_cycle(tw, tid):
            return await b2_guild_force.cycle_action(world, player, name, tid, item, stuffs)
    if (item and props.has_root('p12_festival_rings')
            and props.snapshot_root('p12_festival_rings', View.STORE).get(tid) == number):
        from . import p12_festival_rules as festival
        if name != 'try_transfer_to_task_inst':
            action = {'finish_task': festival.FINISH, 'abandon_task': festival.ABANDON}.get(name, name)
            if action not in festival.RING_ACTIONS:
                return 'unsupported_festival_objective'
            args = (int(tid),) if action == festival.ABANDON else (int(tid), body)
            code = await world.festivals.perform_locked(player, action, args)
            if not code:
                return
            if action == festival.ABANDON:
                await session.reply('abandon_task_back', False, CANNOT_ABANDON, {'task_no': number}, False)
                return 'cannot_abandon'
            return await _failure(session, name, tid, number, STATE_ERROR)
    extra_commit = None
    if guild_ring and name in guild_tasks.OBJECTIVES:
        return await guild_tasks.objective(world, player, name, tid, item, stuffs)
    if item and tid in cycled_tasks.school_ids(tw) and name != 'abandon_task':
        running = {'base': props.snapshot_root('base', View.OWNER),
                   'cycled_tasks_data': props.snapshot_root('cycled_tasks_data', View.STORE)}
        entry = cycled_tasks._valid_entry(running, tw, tid, now)
        row = tw.get('tasks', number)
        if (not entry or entry['ring_task_no'] != number or item.get('ID') != tid
                or item.get('cycle_number') != entry['total_cnt'] + 1 or item.get('state') != DOING
                or row.get('task_type') != 3 or body.school not in row.get('school_no', ())
                or body.level < row['open_level']):
            return 'stale_cycle'
        if name in rules.REQUESTS or name in guild_tasks.OBJECTIVES:
            return await _school_objective(world, player, name, tid, item, row, stuffs, extra)
        if name == 'fetch_task':
            # An already published ring may race a manual fetch. No reroll.
            await session.reply('fetch_task_back', True, OK)
            return
    if item and name == 'try_transfer_to_task_inst':
        row = tw.get('tasks', number)
        if tid in cycled_tasks.school_ids(tw):
            row = _school_destination(tw, tid, row)
        dest = (row.get('find_space_no') if not item.get(guild_tasks.TALKED) else None)
        dest = (dest or row.get('seller_space_id') or row.get('task_npc_world')
                or row.get('event_npc_world') or row.get('target_space'))
        if (not dest or dest not in tw.rows['scene_info'] or world.visits.is_dungeon(dest)
                or dest == tw.get('guild_sit_config', 588)['map_id']
                or not player.travel or row.get('parallel_universes')):
            return 'unsupported_cycle_destination'
        if dest != body.spaceno:
            await _teleport_locked(world, player, dest, reason='cycle_task')
        return
    if name == 'fetch_task' and not item:
        def change(state):
            task = cycled_tasks.fetch_task(state, tw, tid, now)
            if not task:
                raise cycled_tasks.Unsupported('stale_cycle')
            start_cycle(state, tid, task)
            return b'cycle_fetch'
    elif name == 'abandon_task' and tw.get('loop_task', int(tid)).get('give_up'):
        def change(state):
            if not cycled_tasks.abandon_task(state, tid):
                raise cycled_tasks.Unsupported('stale_cycle')
            _remove_cycle(state, tid)
            cycled_tasks.refresh_day(state, tw, now)
            return b'cycle_abandon'
    elif name == 'finish_task':
        row = tw.get('tasks', number)
        ready = guild_tasks.ring_ready if guild_ring else cycle_ready
        if not ready(tw, item, row, body):
            if not guild_ring and _missing(tw, row, item) == (rules.CUTSCENE,):
                await session.reply('task_play_finish_animation', {'task_no': number})
                return
            return await _failure(session, name, tid, number, STATE_ERROR)
        follow = row.get('post_task', ())
        if follow and (len(follow) != 1 or not _cycle_follow(tw, row, follow[0])):
            return 'unsupported_cycle_successor'
        materials = not guild_ring and any(row.get(k) for k in (
            'normal_stuffs_no', 'need_stuffs_no', 'seller_stuff_no', 'need_collection_stuff_no'))
        if materials:
            snapshot = props.snapshot(View.OWNER)
            snapshot['cycled_tasks_data'] = props.snapshot_root('cycled_tasks_data', View.STORE)
            if code := task_materials.check(snapshot, tw, tid):
                return await _failure(session, name, tid, number, code)
        pay = None
        if guild_ring:
            try:
                reward = await guild_tasks.ring_reward(world, player, row)
                if reward is None:
                    await _failure(session, name, tid, number, STATE_ERROR)
                    return 'not_in_guild'
                pay, extra_commit = reward
                pay(props.snapshot(View.STORE))  # A full bag refuses before any write.
            except FieldError:
                await _failure(session, name, tid, number, task_materials.REWARD)
                return 'reward_capacity'
            except (cycled_tasks.Unsupported, TableError) as exc:
                return str(exc)

        def change(state):
            entry = state['cycled_tasks_data'][tid]
            if not cycled_tasks._valid_entry(state, tw, tid, now) or entry['ring_task_no'] != number:
                raise cycled_tasks.Unsupported('stale_cycle')
            if materials and task_materials.settle(state, tw, tid):
                raise cycled_tasks.Unsupported('cycle_materials_changed')
            if pay:
                pay(state)
            if follow:
                entry['ring_task_no'] = follow[0]
                del state[TASKS][tid]
                start_cycle(state, tid, follow[0])
                if guild_ring:
                    entry['chain_task'] = follow[0]
                    guild_tasks.prepare_ring(state, tw, tid, session.char.id)
                return b'cycle_next'
            closed = cycled_tasks.finish_task(state, tw, tid, number, now,
                                              bound=supports_bound_items(props.schema))
            if closed is None:
                raise cycled_tasks.Unsupported('stale_cycle')
            if guild_ring:
                entry['chain_task'] = 0
            elif not closed:
                # Like a post_task, replace in place so tracking survives. The
                # old DELETE and fresh INSERT bracket the owner replacement.
                successor = cycled_tasks.fetch_task(state, tw, tid, now)
                if successor is None:
                    raise cycled_tasks.Unsupported('stale_cycle')
                del state[TASKS][tid]
                start_cycle(state, tid, successor)
                return b'cycle_next'
            _remove_cycle(state, tid)
            return b'cycle_round' if closed else b'cycle_finish'
    else:
        return 'unsupported_cycle_request'
    try:
        receipt = await world.change_locked(player, uuid4().hex, change,
                                            extra_commit=extra_commit)
    except cycled_tasks.Unsupported as exc:
        return str(exc)
    except FieldError as exc:
        # The ring's extra items do not fit: keep the ring running.
        if name != 'finish_task' or exc.reason not in ('bag_full', 'over_limit'):
            raise
        await _failure(session, name, tid, number, 119)
        return 'reward_capacity'
    if tid in cycled_tasks.school_ids(tw):
        from . import story_monsters
        story_monsters.reconcile(world, player, replaced=tid)
    async with movement_delivery(session):
        await world.flush_owner(player)
        if name == 'abandon_task':
            await session.reply('abandon_task_back', True, OK, {'task_no': number}, False)
        elif name == 'fetch_task':
            await session.reply('fetch_task_back', True, OK)
        else:
            await session.reply('finish_task_back', True, OK, {'task_no': number}, tid)
            if receipt.result == b'cycle_round':
                await session.reply('cycled_task_round_finish', tid, number)
    await world.app.db.delivered(receipt)


def _remove_cycle(state, tid):
    tasks = state[TASKS]
    del tasks[tid]
    if tasks.get(CURRENT) == tid:
        del tasks[CURRENT]


def _cycle_follow(tw, row, number):
    child = tw.rows['tasks'].get(number, {})
    return (child.get('task_type') == 3 and row['no'] in child.get('pre_task', ())
            and child.get('school_no') == row.get('school_no'))


def cycle_ready(tw, item, row, body, *, confirmed=()):
    """Only real school NPC positions, event positions and server kill counters count."""
    if (row.get('task_type') != 3 or item.get('state') != DOING
            or body.school not in row.get('school_no', ()) or body.level < row['open_level']):
        return False
    if ((row.get('reward_table_no') and not cycled_tasks.is_school_supply(tw, row))
            or row.get('parallel_universes')
            or row.get('talk_npc_no') and not item.get(guild_tasks.TALKED)):
        return False
    objectives = set(rules.requirements(tw, row))
    if row.get('finish_npc_no'):
        if not story_engine.near_npc(tw, body, row.get('task_npc_world'), row['finish_npc_no']):
            return False
    elif row.get('seller_id'):
        if not story_engine.near_npc(tw, body, row['seller_space_id'], row['seller_id']):
            return False
    elif not objectives:
        return False
    return not set(rules.missing(tw, row, item)).difference(confirmed)


@dataclass(slots=True)
class ArrivalRequest:
    tid: str
    epoch: int
    deadline: float
    number: int
    finish: bool = False


async def resolve_arrival_locked(world, player, now, *, moved=False):
    """A guide junction can send both requests before its last walking sample."""
    wait = player.task_arrival
    if not wait:
        return
    body = player.actor.body
    row = world.tw.get('tasks', wait.number)
    if player.view.epoch != wait.epoch or player.pending or body.spaceno != row.get('target_space'):
        player.task_arrival = None
        return
    if now >= wait.deadline:
        player.task_arrival = None
        if wait.finish:
            await _failure(player.session, 'finish_task', wait.tid, wait.number, rules.REQUIRED[rules.DESTINATION])
        return
    if not moved or player.air.active:
        return
    if not rules.in_range(world.tw, row, rules.DESTINATION, body.spaceno, body.position):
        return
    player.task_arrival = None
    value = wait.tid.encode('ascii')
    reason = await request_locked(world, player, 'finish_task_position', value)
    if not reason and wait.finish:
        await request_locked(world, player, 'finish_task', value)


async def _finish_mowen_guide(world, player):
    props = player.actor.properties
    if not beginner_treasury.mowen_complete(world.tw, props.snapshot_root(p8_renwuzhi.TASK_ROOT, View.OWNER)):
        return
    for tid, item in instances(props.snapshot_root(TASKS, View.OWNER)):
        if item['No'] == MOWEN_GUIDE:
            return await request_locked(world, player, 'finish_task', tid.encode('ascii'))


async def request_locked(world, player, name, value, stuffs=None, *extra, automatic=False):
    """Validate ownership, current map, active objective and location before any write."""
    if player.pending:
        return 'transition'
    session, body, tw = player.session, player.actor.body, world.tw
    props = player.actor.properties
    owned = props.snapshot_root(TASKS, View.OWNER)
    tid = instance_key(value, owned)
    item = owned.get(tid) if tid else None
    if name == 'finish_task_gameplay' and item:
        games = tw.get('tasks', item['No']).get('task_play_finish', ())
        if any(game in rules.PLAY_EVENTS.values() for game in games):
            return await _failure(session, name, tid, item['No'], rules.REQUIRED[rules.GAMEPLAY])
    if tid and len(tid) <= 3 and props.has_root('cycled_tasks_data'):
        return await _cycle_request(world, player, name, tid, item, stuffs, *extra)
    if not item:
        return 'no_owner_task'
    number = item['No']
    # Only the validated adventure_finish transaction can retire a qiyu guide.
    if name == 'finish_task' and tw.rows['tasks'].get(number, {}).get('complete_qiyu_group'):
        return await _failure(session, name, tid, number, STATE_ERROR)
    if _dedicated(tw, item):
        return 'dedicated_task_only'
    from . import p9_guanshan, p9_jianghu_adventure as local, p9_zongpai
    if p8_renwuzhi.owns(tw, number):
        result = await p8_renwuzhi.request_locked(world, player, name, tid, item, stuffs, *extra)
        # 50402 has no client objective flag. Recheck the persisted ending
        # after persona settlement, never a client-reported choice or id.
        if name == 'finish_task' and number in tw.get('renwuzhi_task_story', 1)['unlock_task']:
            await _finish_mowen_guide(world, player)
        return result
    if local.owns(tw, number):
        return await local.request_locked(world, player, name, tid, item, stuffs, *extra, automatic=automatic)
    if number == MOWEN_GUIDE and name == 'finish_task' and not beginner_treasury.mowen_complete(
            tw, props.snapshot_root(p8_renwuzhi.TASK_ROOT, View.OWNER)):
        return await _failure(session, name, tid, number, STATE_ERROR)
    if name in late.EXTRA_REQUESTS:
        return await late.submit_objective_locked(world, player, name, tid, item)
    fetching = name == 'fetch_task'

    if name == 'try_transfer_to_task_inst':
        if item['state'] != DOING or props.snapshot_root('attr', View.OWNER)['HP'] <= 0:
            return 'state_error'
        return await _transfer_to_task_inst_locked(world, player, tid, tw.get('tasks', number))
    if name == 'abandon_task':
        return await _abandon_generic_locked(world, player, tid, number, item, tw.get('tasks', number))

    if item['state'] != (INIT if fetching else DOING) or props.snapshot_root('attr', View.OWNER)['HP'] <= 0:
        return await _failure(session, name, tid, number, STATE_ERROR)
    if number in side.numbers(tw):
        return await _side_locked(world, player, name, tid, item, stuffs)
    if number in adventure.CHAIN:
        return await adventure.request_locked(world, player, name, tid, item)
    row = _stage(tw, number)
    managed = late.managed(tw, number)
    guanshan = p9_guanshan.is_task(tw, number)
    school_task = p9_zongpai.is_task(tw, number)
    if name == 'finish_task' and (school_task or guanshan) and row.get('change_school'):
        # Only the school transaction can complete this action and debit its cost.
        return await _failure(session, name, tid, number, STATE_ERROR)
    if managed or any(late.extra_requirements(row)):
        if failure := late.request_error(late.objective_state(props, row), tw, number,
                                         finish=name == 'finish_task'):
            return await _failure(session, name, tid, number, failure)
    legacy_ship = row.get('parallel_universes') == rules.SHIP
    legacy_island = island.contains(tw, number)
    strict_legacy = legacy_ship or legacy_island
    base = props.snapshot_root('base', View.OWNER)
    school = base['school']
    if strict_legacy and body.spaceno != row['parallel_universes']:
        return 'wrong_scene'
    if legacy_island and (not world.app.config.auto_chapter or school != island.SCHOOL):
        return 'wrong_school'
    if not strict_legacy and row.get('school_no') and school not in row['school_no']:
        return 'wrong_school'
    pending = _missing(tw, row, item)
    level = base['level']
    if (managed or guanshan or school_task) and (
            level > 129 or base.get('rebirth_level', 0)
            or row.get('open_level', 1) > level_cap.realm_cap(tw, world.app.config)):
        return await _failure(session, name, tid, number, task_materials.LEVEL)
    try:
        mat_targets = {} if strict_legacy else _material_targets(tw, row, level)
    except TableError as exc:
        session.log('protocol', event='unsupported_task_materials', template=number,
                    table=exc.table, field=exc.field, reason=exc.reason)
        return await _failure(session, name, tid, number, task_materials.MISMATCH)

    if name in rules.REQUESTS:
        key = rules.REQUESTS[name]
        if key not in pending:
            # TW npc_talk:822 → TaskService:1154 reports the local dialogue
            # immediately before finish_task (Wave 9 P15072–73). 31457 has
            # no finish_npc_no. This notice grants no objective or reward.
            if (key == rules.DIALOG and number in beginner_treasury.guides(tw)
                    and pending == (rules.CUTSCENE,) and item.get(rules.DESTINATION)
                    and not row.get('finish_npc_no')
                    and tw.rows['finish_task_dialogs'].get(number, {}).get('type') == 2):
                return None
            code = 15 if (item.get(key) or (key == rules.NORMAL_Q and item.get(key, -1) >= 0)) else STATE_ERROR
            return await _failure(session, name, tid, number, code)
        if legacy_island and key != pending[0]:
            return await _failure(session, name, tid, number, rules.REQUIRED[pending[0]])

        if key == rules.DEBATE:
            task_nos = stuffs if isinstance(stuffs, (list, tuple)) else []
            after_nos = extra[1] if len(extra) > 1 else []
            if not isinstance(stuffs, (list, tuple)):
                return await _failure(session, name, tid, number, rules.REQUIRED[rules.DEBATE])
            ok, chosen = story_engine.debate_choice(
                tw, row.get('ques_argue_no'), list(task_nos),
                list(after_nos) if isinstance(after_nos, (list, tuple)) else [])
            # TaskService.finish_task_debate:1568 sends both the branch
            # and DebatePanel's original slot map. Keep branch-only saves
            # compatible, but never score a contradictory or partial trail.
            scored = late.scored_question(tw, row)
            if scored and (len(extra) != 2 or type(extra[0]) is not dict or after_nos != []
                           or extra[0] and late._outcome(tw, number, extra[0]) != tuple(chosen)):
                ok = False
            if not ok or managed and (len(extra) != 2 or not late.valid_debate(
                    tw, number, task_nos, extra[0], after_nos)):
                await _failure(session, name, tid, number, rules.REQUIRED[rules.DEBATE])
                return 'debate_branch'
            if not strict_legacy and player.air.active:
                return 'task_conditions'
            if not strict_legacy and not rules.in_range(tw, row, key, body.spaceno, body.position):
                return await _failure(session, name, tid, number, rules.REQUIRED[rules.DEBATE])

            def mark_debate(state):
                if managed or scored and extra[0]:
                    late.record_debate(state, tw, number, extra[0])
                entry = state[TASKS][tid]
                entry[rules.DEBATE] = True
                entry[rules.AFTER_TASKS] = list(chosen)
                return b'debate'

            receipt = await world.change_locked(player, 'chapter.debate.' + tid + '.' + uuid4().hex, mark_debate)
            await notify_locked(world, player, receipt, tid, number, MODIFY, keys=(rules.DEBATE,),
                                client=True)
            return None

        if strict_legacy:
            # Task 15402 opens a letter and then a monologue, both without an NPC.
            reading = (legacy_island and row.get('letter_no')
                       and not row.get('finish_npc_no') and key in (rules.LETTER, rules.DIALOG))
            if key == rules.CUTSCENE:
                if len(pending) != 1:
                    return 'premature_animation'
            elif player.air.active or (not reading and not rules.in_range(tw, row, key, body.spaceno, body.position)):
                return await _failure(session, name, tid, number, 18 if key == rules.EVENT else rules.REQUIRED.get(key, 26))
        else:
            if player.air.active:
                return 'task_conditions'
            if key == rules.GAMEPLAY:
                allowed = row.get('task_play_finish') or ()
                if (type(stuffs) is not int or stuffs not in allowed
                        or stuffs in rules.PLAY_EVENTS.values()):
                    return await _failure(session, name, tid, number, rules.REQUIRED[rules.GAMEPLAY])
            elif key == rules.NORMAL_Q:
                if not valid_answer_percent(stuffs, row):
                    return await _failure(session, name, tid, number, rules.REQUIRED[rules.NORMAL_Q])
            elif key in (rules.PINTU, rules.CUTSCENE):
                pass
            elif key == rules.LETTER and not row.get('finish_npc_no'):
                allowed = story_engine._allowed_scenes(row, row.get('task_npc_world'))
                if allowed and body.spaceno not in allowed:
                    return await _failure(session, name, tid, number, rules.REQUIRED[rules.LETTER])
            elif not rules.in_range(tw, row, key, body.spaceno, body.position):
                if (key == rules.DESTINATION and body.spaceno == row.get('target_space')
                        and any(story_engine.guide_parent(tw, tw.rows['tasks'].get(n, {})) == row
                                for n in row.get('post_task', ()))
                        and player.travel and pending == (rules.DESTINATION,)
                        and math.dist(body.position, row['target_position']) <= player.travel.limits.burst):
                    if not player.task_arrival:
                        player.task_arrival = ArrivalRequest(tid, player.view.epoch, time.monotonic() + .8, number)
                        session.log('protocol', event='task_wait_for_position', template=number)
                    return None
                return await _failure(session, name, tid, number, rules.REQUIRED.get(key, 26))
        value_arg = stuffs if key == rules.GAMEPLAY else None
        return await _mark(world, player, tid, number, key, value=value_arg)

    if not fetching and name == side.HAND_IN:
        if rules.HAND_IN in pending:
            if strict_legacy:
                return 'unsupported_request'
            if not _near_receiver(tw, row, body):
                return await _failure(session, name, tid, number, task_materials.NPC)
            return await _generic_hand_in_locked(world, player, name, tid, number, row, item, stuffs)
        return await _failure(session, name, tid, number, 15 if item.get(rules.HAND_IN) else STATE_ERROR)

    if not fetching and name != 'finish_task':
        return 'unsupported_request'
    if not fetching and pending:
        if (wait := getattr(player, 'task_arrival', None)) and wait.tid == tid and wait.number == number:
            wait.finish = True
            return None
        if pending == (rules.CUTSCENE,):
            return await play_finish_animation(player, tid, row)
        return await _failure(session, name, tid, number, rules.REQUIRED.get(pending[0], STATE_ERROR))
    if not fetching and mat_targets:
        snapshot = props.snapshot(View.OWNER)
        err = task_materials.check(snapshot, tw, tid)
        if err:
            return await _failure(session, name, tid, number, err)

    destination = None
    ft_target = None
    if not fetching:
        if strict_legacy:
            destination = row.get('finish_space_position')
            if destination is not None:
                if not position(destination) or row.get('finish_space_no') != body.spaceno:
                    return 'invalid_story_destination'
                if player.travel:
                    player.travel.limits.destination(destination, body.yaw)
        else:
            ft_target = story_engine.finish_transfer_target(tw, row)
            if ft_target and ft_target[0] in tw.rows.get('scene_info', {}):
                destination = ft_target[1] if position(ft_target[1]) else None
            else:
                ft_target = None

    interrupt = None
    if not fetching and session.chapter_interrupt and session.chapter_interrupt[0] == tid:
        _, interrupt = session.chapter_interrupt
        session.chapter_interrupt = None

    events = []

    def change(state):
        tasks = state[TASKS]
        if fetching:
            tasks[tid]['state'] = DOING
            if world.app.config.auto_chapter:
                tasks[CURRENT] = tid
            if not strict_legacy:
                _refresh_material_progress(state, tw, tid)
            return b'accepted'
        if mat_targets:
            if task_materials.settle(state, tw, tid):
                raise FieldError((TASKS,), 'hand_in_conflict')
        award_story(state, world, row)
        after_tasks = list(tasks[tid].get(rules.AFTER_TASKS) or ())
        state[FINISHED][number] = True
        del tasks[tid]
        tracked = tasks.get(CURRENT)
        if tracked == tid:
            tasks.pop(CURRENT)
        if strict_legacy:
            if world.app.config.auto_chapter:
                route = island.route if legacy_island else rules.route
                chain = route(tw, state['base']['school'])
                index = chain.index(number) + 1
                if index < len(chain):
                    _start(tasks, chain[index])
                if tracked in tasks:
                    tasks[CURRENT] = tracked
            elif number == START:
                _offer(tasks, NEXT)
        elif number in beginner_treasury.guides(tw):
            beginner_treasury.after_finish(state, tw, number, tracked == tid)
        elif school_task:
            if p9_zongpai.after_finish(state, tw, number, after_tasks):
                events.append(('rpc_zongpai_client_back', {'event': 'zongpai_join', 'e_c': 0}))
        elif guanshan:
            p9_guanshan.after_finish(state, tw, number, after_tasks)
        elif managed:
            events.extend(('rpc_fenxi_back', event)
                          for event in late.after_finish(state, tw, number, after_tasks))
        elif world.app.config.auto_chapter:
            cap = level_cap.realm_cap(world.tw, world.app.config)
            done_now = _main_done(tw, state[FINISHED])
            cands = story_engine.next_candidates(
                tw, state['base']['school'], done_now, current_row=row, chosen_next=after_tasks,
                level=state['base']['level'], level_cap=cap, choices=tasks.get(late.CHOICES))
            if not cands and not after_tasks:
                cands = story_engine.next_candidates(
                    tw, state['base']['school'], done_now,
                    level=state['base']['level'], level_cap=cap, choices=tasks.get(late.CHOICES))
            if cands:
                _start(tasks, cands[0])
            elif CURRENT not in tasks:
                for key_t, act in instances(tasks):
                    if act.get('state') == DOING and not _independent(tw, act['No']) and not _dedicated(tw, act):
                        tasks[CURRENT] = key_t
                        break
        if interrupt == 'rollback':
            raise SettlementInterrupted()
        return b'finished'

    post = None
    if not fetching and row.get('finish_task_get_mail'):
        from . import mail
        try:
            post = mail.task_letter(tw, props.entity_id, tid, row, int(time.time()))
        except (TableError, mail.MailError) as exc:
            session.log('protocol', event='task_mail_rejected', template=number,
                        mail=row['finish_task_get_mail'], reason=str(exc))
            return await _failure(session, name, tid, number, task_materials.REWARD)
    try:
        receipt = await world.change_locked(player, 'chapter.' + name + '.' + tid, change,
                                            extra_commit=post)
    except SettlementInterrupted:
        session.log('protocol', event='chapter_rollback', template=number, revision=props.revision)
        raise
    except rules.RewardError as exc:
        return await _reward_failure(session, tid, number, exc)
    except FieldError as exc:
        if exc.reason not in ('bag_full', 'over_limit', 'hand_in_conflict'):
            raise
        await _failure(session, name, tid, number, 119)
        return 'reward_capacity'
    if not fetching and (reward := late.missing_reward(tw, row)):
        session.log('protocol', event='task_reward_missing', template=number, reward=reward)
    if not fetching and row.get('reward_stuff_by_school_no') and not rules.school_items(tw, row, school):
        session.log('protocol', event='task_school_reward_missing', template=number, school=school)
    if interrupt == 'lost':
        session.log('protocol', event='chapter_notification_lost', template=number, revision=receipt.revision)
        raise SettlementInterrupted()

    if events:
        async with movement_delivery(session):
            await world.flush_owner(player)
            for event in events:
                await session.reply(*event)
    if not strict_legacy and destination is not None and not player.pending:
        if ft_target and ft_target[0] != player.actor.body.spaceno:
            # The transaction is durable. Leave its receipt undelivered until a
            # validated arrival (including a fallback home) or login recovery.
            player.pending_finish = (receipt, tid, number)
            try:
                if await _teleport_locked(world, player, *ft_target, reason='task_finish'):
                    return
            finally:
                if not player.pending:
                    player.pending_finish = None
        elif player.travel:
            try:
                player.travel.limits.destination(destination, body.yaw)
                await world.transform_locked(player, destination, body.yaw, source='chapter')
            except MoveError:
                pass
    elif strict_legacy and destination is not None:
        await world.transform_locked(player, destination, body.yaw, source='chapter')

    await notify_locked(world, player, receipt, tid, number, INSERT if fetching else DELETE,
                        client=not automatic)
    if fetching and not strict_legacy:
        await enter_drama_locked(world, player, 'task_fetch', tid=tid)
    if not fetching and MOWEN_GUIDE in row.get('post_task', ()):
        await _finish_mowen_guide(world, player)
    if not fetching and number == rules.END and world.app.config.auto_chapter:
        if session.chapter_recovered:
            await world.visits.leave_ship(player)
        else:
            # A movement sample may have started the chapter before the first
            # loading_completed. Consume the same one-shot recovery in that case.
            await recover_locked(world, player)
