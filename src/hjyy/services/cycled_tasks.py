"""TW 63.1.1.79 school daily task loops (门派课业). server-only draft.

Client contract (direct evidence)
- client/service/task/task_service.py:1173 start_to_play_cycled_task(cycled_task_no,
  random_index), :1177 cycled_task_refresh(). Replies (imp_cycled_task.py):
  start_to_play_back(ret, errcode), cycled_task_refresh_back(ret, errcode),
  cycled_task_round_finish(tid, task_no). Errors are task_const codes.
- gui/controller/master_homegate/master_task.py: the school's loop number comes
  from cycled_task_consts.Cycled_Task_School_Map; random_list holds
  loop_task_sequence numbers (three are drawn), random_index is the one picked,
  the task instance id is str(cycled_task_no); refreshing asks for
  school_play_stuff[school].school_item.
- task_service: total_cnt counts the day's finished rings; the limit is
  loop_task.loop_num_in_each_round * cycle_max_num.
- loop_task rows 1,7,9,...,293: index = sequence rows, task_num1 = 3 candidates,
  relate the ten school play_index rows; their epilogues say the work is daily.
- loop_task_sequence.random_task_base / appear_ratio: weighted ring tasks.
- master_task.py:109–113,125–144 gates the picker on tasks_data[tid].state,
  not random_result. TaskService:1333–1378 reads total_cnt and cycle_number.
  imp_cycled_task:20 -> TaskService:1187–1188 signals a complete round only.

Inference
- Candidates are drawn uniformly without replacement; ring tasks absent from the
  tasks table are skipped. One liveness credit per finished ring. A previous day's
  active ring can be abandoned but cannot count toward a new day.
- Each finished ring pays the chosen sequence's additional_reward_no once
  (text_msg 113024: every ring gives merit and building experience).
- EW5 P12297–12498,16614–16902: no fetch after hand-in. Keep the choice
  and install the next instance in the hand-in transaction. Older saves
  between rings may resume the same choice through the picker.

Extra ring reward
- loop_task_sequence.additional_reward_no -> rewards 16001..16018: school_gongxun
  80/72/64, school_building_exp 160/144/128, item 335001 x3..9; gongxun_type is
  the sequence's schooltasktype, gongxun_source 1 = REWARD_SOURCE_SCHOOL_TASKS.
  reward_pack.py passes both amounts with that type; loop_ratio is not applied.
- They land in avatar school_play as property_define/avatar/school_play.py
  add_feats (feats and gongxun) and add_build_exp write them, with the day and
  week counters reset as refresh_day_play does.

Gaps
- The server's candidate weighting, refresh limit (loop_task.rerandom = 5)
  and non-item portions of the final ring reward are not implemented.
- The extra reward's exp_id/gold_id curves are not in the archive and its
  buff_reward is not applied: no exp or money. The school building itself has
  no server state.
- school_play_data's daily bounds (gongxun 1000, building 4000 at every level)
  are not in the locked tables and not checked; five rings give 400 and 800.
- school_play_stuff (bin_table index101#62) supplies the refresh price.
  An older snapshot without it cannot charge for a refresh.
- The task instance itself belongs to the task system: the caller provides it
  (see imp_cycled_tasks) and reports completion through finish_task_locked().
- Guild loop 5 (play 3) is dispatched through guild_tasks.start under the guild lock
  and shares finish_task/abandon_task; its rewards are in guild_tasks.
"""
from random import Random
from types import MappingProxyType
from typing import NamedTuple

from hjyy.services import day_play
from hjyy.services.tables import TableError, positive
from hjyy.services.day_play import RANDOM, Unsupported, game_day, week_of
from hjyy.services.task_items import item_entries
from hjyy.services.tw_data import generation_index
from hjyy.sync.daily import CYCLED, NORMAL_BAG, SCHOOL_PLAY, supports_bound_items
from hjyy.sync.live import FieldError

# common/consts/cycled_task_consts.Cycled_Task_BangPai
GUILD_LOOP = 5
# common/consts/task_const E_OK / E_TASK_*; 40 reads 任務正在進行中不能刷新.
OK, NOT_EXIST, OPEN_LEVEL, SCHOOL, STATE, SIMPLE_STUFF, IN_PROGRESS = 0, 1, 2, 4, 5, 8, 40


def _ordinal(tw, now):
    return game_day(tw, now).toordinal()


def _indexed_sequences(tw, loop_no):
    """master_task.py:92 reads schooltasktype for the displayed candidates.

    Each school has 18 indexed rows, with difficulty 1/2/3 and no loop
    bounds. sequence_no is 1 for all 180. Numeric sequence_no matches
    outside index (e.g. rows 1..3) belong to other configurations.
    """
    loop = tw.get('loop_task', loop_no)
    if loop['task_sequence_no'] != loop_no:
        raise Unsupported('unexpected_school_loop')
    numbers = (number for group in loop['index']
               for start, end in group for number in range(start, end + 1))
    result = []
    for number in numbers:
        row = tw.get('loop_task_sequence', number)
        if not row.get('schooltasktype') or row.get('difficulty') not in (1, 2, 3):
            raise Unsupported('unexpected_school_sequence')
        result.append(number)
    return result


class _SchoolIndex(NamedTuple):
    loops: MappingProxyType
    sequences: dict[int, tuple[int, ...]]
    supplies: dict[int, int]
    ids: frozenset[str]


def _school_index(tw):
    """loop_task.index owns the sequence, random_task_base2 owns the school."""
    # A partial legacy snapshot can report a missing refresh price, but
    # cannot issue or verify a school ring without tasks and rewards.
    if 'tasks' not in tw.rows or 'rewards' not in tw.rows:
        return _SchoolIndex(MappingProxyType({}), {}, {}, frozenset())
    loops, sequences, supplies = {}, {}, {}
    seen = set()
    for number, loop in tw.rows['loop_task'].items():
        if not loop.get('task_school_sure'):
            continue
        choices = tuple(_indexed_sequences(tw, number))
        if (not choices or len(set(choices)) != len(choices) or seen.intersection(choices)
                or loop['task_school_sure'] != loop['loop_num_in_each_round']):
            raise Unsupported('ambiguous_school_sequence')
        seen.update(choices)
        schools = set()
        for key in choices:
            seq = tw.get('loop_task_sequence', key)
            fixed = seq.get('random_task_base2', ())
            if seq.get('no') != key or len(fixed) != 1:
                raise Unsupported('invalid_school_supply')
            task = tw.get('tasks', fixed[0])
            owner = task.get('school_no', ())
            if (task.get('no') != fixed[0] or task.get('task_type') != 3 or len(owner) != 1
                    or not positive(owner[0]) or not task.get('receiver_id') or task.get('post_task')
                    or not task.get('normal_stuffs_prop')):
                raise Unsupported('invalid_school_supply')
            reward = tw.get('rewards', seq.get('additional_reward_no'))
            final = tw.get('rewards', task.get('reward_table_no'))
            if (reward.get('gongxun_type') != seq['schooltasktype']
                    or reward.get('id') != seq['additional_reward_no']
                    or final.get('id') != task['reward_table_no'] or not final.get('fixed_stuff')):
                raise Unsupported('unexpected_school_reward')
            schools.add(owner[0])
            supplies[fixed[0]] = task['reward_table_no']
        if len(schools) != 1 or schools.intersection(loops):
            raise Unsupported('ambiguous_school_loop')
        loops[schools.pop()] = number
        sequences[number] = choices
    return _SchoolIndex(MappingProxyType(loops), sequences, supplies, frozenset(map(str, sequences)))


def _schools(tw):
    return generation_index(tw, 'cycled.schools', None, lambda: _school_index(tw))


def school_loops(tw):
    return _schools(tw).loops


def school_ids(tw):
    return _schools(tw).ids


def school_instance(tid, item):
    """master_task:95–128 uses the loop ID and the task's cycle_number.

    Owner projection hooks have no World. Use the same locked school index
    as instance_key. Force loops can also have random_list and random_result.
    """
    from .story_engine import locked_catalog
    return 'cycle_number' in item and tid in school_ids(locked_catalog())


def __getattr__(name):
    # Compatibility for shop, task_materials and older callers without a catalog.
    from .story_engine import locked_catalog
    if name == 'SCHOOL_LOOPS':
        return school_loops(locked_catalog())
    if name == 'SCHOOL_IDS':
        return school_ids(locked_catalog())
    raise AttributeError(name)


def _sequences(tw, loop_no):
    sequences = _schools(tw).sequences
    if loop_no not in sequences:
        raise Unsupported('unexpected_school_loop')
    return list(sequences[loop_no])


def _draw(tw, loop_no, rng):
    return rng.sample(_sequences(tw, loop_no), tw.get('loop_task', loop_no)['task_num1'])


def is_school_supply(tw, row):
    """Ten school loops, 180 sequences, 30 terminal hand-ins. No guild rows."""
    return bool(row.get('task_type') == 3 and row.get('receiver_id') and row.get('normal_stuffs_prop')
                and not row.get('post_task') and row.get('reward_table_no')
                and _schools(tw).supplies.get(row['no']) == row['reward_table_no']
                and row.get('school_no') == tw.get('tasks', row['no']).get('school_no'))


def supply_materials(tw, row, level):
    """SERVER_DRAFT_POLICY: stable weighted selection across projections/relogin.

    tasks.normal_stuffs_{by_level,no,num,prop} are parallel arrays. The
    generic hand-in path re-reads them before debiting exact bag instances.
    """
    def require(ok):
        if not ok:
            raise TableError('tasks', row['no'], reason='invalid_school_materials')

    require(is_school_supply(tw, row))
    bands = row['normal_stuffs_by_level']
    matches = [i for i, (low, high) in enumerate(bands) if low <= level <= high]
    require(len(matches) == 1)
    slot = matches[0]
    groups = [row[k] for k in ('normal_stuffs_no', 'normal_stuffs_num', 'normal_stuffs_prop')]
    require(all(len(group) == len(bands) for group in groups))
    numbers, counts, weights = (group[slot] for group in groups)
    require(numbers and len(numbers) == len(counts) == len(weights) and all(map(positive, weights)))
    # Later bands also contain equipment (e.g. 106007), which the ordinary
    # task hand-in RPC cannot debit. Keep the authored relative weights only
    # among packages the normal-stuff inventory can actually submit.
    choices = [i for i, ids in enumerate(numbers) if ids and all(no in tw.rows['stuff_items'] for no in ids)]
    require(choices)
    choice = Random(f"{row['no']}:{slot}").choices(choices, weights=[weights[i] for i in choices])[0]
    ids, amounts = numbers[choice], counts[choice]
    require(ids and len(ids) == len(amounts) == len(set(ids)) and all(map(positive, ids + amounts)))
    return dict(zip(ids, amounts, strict=True))


def _ring_task(tw, sequence_no, rng, *, ring=1):
    row = tw.get('loop_task_sequence', sequence_no)
    if ring < row.get('start_loop', 1) or ring > row.get('finish_loop', ring):
        raise Unsupported('sequence_outside_ring')
    pool = [(task, weight) for task, weight in zip(row['random_task_base'], row['appear_ratio'],
                                                   strict=True) if task in tw.rows['tasks']]
    if not pool:
        raise Unsupported('no_ring_task')
    tasks, weights = zip(*pool)
    return rng.choices(tasks, weights=weights)[0]


def _limit(tw, loop_no):
    row = tw.get('loop_task', loop_no)
    return row['loop_num_in_each_round'] * row['cycle_max_num']


def _level_ok(data, tw, loop_no):
    play = tw.get('play_index', tw.get('loop_task', loop_no)['loop_task_relate_gameplay'])
    return data['base']['level'] >= max(play['open_level'], play['require_level'])


def refresh_day(data, tw, now, rng=RANDOM):
    """Create or reset the character's school entry. None without a school loop."""
    loop_no = school_loops(tw).get(data['base']['school'])
    if loop_no is None:
        return None
    bag, key, today = data[CYCLED], str(loop_no), _ordinal(tw, now)
    entry = bag.get(key)
    if entry is None or (entry['game_day'] < today and not entry['ring_task_no']):
        bag[key] = entry = dict(No=loop_no, ID=key, round=1, total_cnt=0,
                                random_list=_draw(tw, loop_no, rng), random_result=-1,
                                last_play_timestamp=0, ring_task_no=0, game_day=today)
    return entry


def _valid_entry(data, tw, tid, now):
    entry = data[CYCLED].get(tid)
    # The guild loop has no school and no drawn candidate.
    guild = bool(entry) and entry['No'] == GUILD_LOOP
    loop_no = GUILD_LOOP if guild else school_loops(tw).get(data['base']['school'])
    if (not entry or not loop_no or entry['No'] != loop_no or tid != str(loop_no)
            or entry['ID'] != tid or entry['game_day'] != _ordinal(tw, now)
            or entry['total_cnt'] >= _limit(tw, loop_no) or not _level_ok(data, tw, loop_no)
            or not guild and (entry['random_result'] not in entry['random_list']
                              or entry['random_result'] not in _sequences(tw, loop_no))):
        return None
    return entry


def _choose(data, tw, entry, sequence_no, rng):
    loop = tw.get('loop_task', entry['No'])
    ring = entry['total_cnt'] % loop['loop_num_in_each_round'] + 1
    # All ten school loops have task_school_sure == loop_num_in_each_round
    # and one separate random_task_base2 entry per sequence. Infer that this
    # is the guaranteed final ring, never an extra grant on the first four.
    if ring == loop.get('task_school_sure'):
        fixed = tw.get('loop_task_sequence', sequence_no).get('random_task_base2', ())
        if len(fixed) != 1 or not is_school_supply(tw, tw.get('tasks', fixed[0])):
            raise Unsupported('invalid_school_supply')
        task_no = fixed[0]
    else:
        task_no = _ring_task(tw, sequence_no, rng, ring=ring)
    row = tw.get('tasks', task_no)
    if (row.get('task_type') != 3 or data['base']['school'] not in row['school_no']
            or data['base']['level'] < row['open_level']):
        raise Unsupported('invalid_school_task')
    return task_no


def _supply_reward(data, tw, entry, task_no, rng, bound):
    task = tw.get('tasks', task_no)
    if not task.get('reward_table_no'):
        return
    loop = tw.get('loop_task', entry['No'])
    sequence = tw.get('loop_task_sequence', entry['random_result'])
    if (not is_school_supply(tw, task) or data['base']['school'] not in task['school_no']
            or entry['total_cnt'] + 1 != loop['task_school_sure']
            or sequence['random_task_base2'] != (task_no,)):
        raise Unsupported('invalid_school_supply')
    reward = tw.get('rewards', task['reward_table_no'])
    # The terminal task owns its fixed_stuff. No historical event
    # substitutions, recursive extras or inferred currency.
    items = {no: rng.randint(low, high) for no, low, high in reward['fixed_stuff']}
    day_play.grant(data, tw, items, bound=bound)


def _running(data, tid):
    entry = data[CYCLED].get(tid)
    return entry if entry and entry['ring_task_no'] else None


def start(data, tw, cycled_no, sequence_no, now, rng=RANDOM):
    """Pick one candidate and its ring task: (errcode, ring task number or 0)."""
    if cycled_no == GUILD_LOOP:
        raise Unsupported('guild_cycle_owned_by_guild')
    if school_loops(tw).get(data['base']['school']) != cycled_no:
        return SCHOOL, 0
    if not _level_ok(data, tw, cycled_no):
        return OPEN_LEVEL, 0
    entry = refresh_day(data, tw, now, rng)
    if (entry['ring_task_no'] or entry['total_cnt'] >= _limit(tw, cycled_no)
            or entry['game_day'] != _ordinal(tw, now)):
        return STATE, 0
    if entry['random_result'] != -1:
        if not entry['total_cnt'] or sequence_no != entry['random_result']:
            return STATE, 0
        task_no = fetch_task(data, tw, str(cycled_no), now, rng)
        return (OK, task_no) if task_no else (STATE, 0)
    if (sequence_no not in entry['random_list']
            or sequence_no not in _sequences(tw, cycled_no)):
        return NOT_EXIST, 0
    task_no = _choose(data, tw, entry, sequence_no, rng)
    entry.update(random_result=sequence_no, ring_task_no=task_no, last_play_timestamp=int(now))
    return OK, task_no


def fetch_task(data, tw, tid, now, rng=RANDOM):
    """The next ring of the chosen candidate, or the running one. None if neither."""
    entry = _valid_entry(data, tw, tid, now)
    if not entry:
        return None
    if entry['ring_task_no']:
        return entry['ring_task_no']
    if entry['No'] == GUILD_LOOP:
        return None  # The next guild ring is taken at the NPC again.
    entry['ring_task_no'] = _choose(data, tw, entry, entry['random_result'], rng)
    entry['last_play_timestamp'] = int(now)
    return entry['ring_task_no']


def try_transfer_to_task_inst(data, tid):
    """The running ring task, so the task system can decide about an instance."""
    entry = _running(data, tid)
    return entry['ring_task_no'] if entry else None


def abandon_task(data, tid):
    """loop_task.give_up = 1: drop the running ring and the choice, keep the count."""
    entry = _running(data, tid)
    if not entry:
        return False
    entry.update(ring_task_no=0, random_result=-1)
    return True


def refresh_school_play(data, tw, now):
    """school_play.py refresh_day_play: drop the day and week counters."""
    state = data[SCHOOL_PLAY]
    last, today = state['day_play_refresh_time'], game_day(tw, now)
    last_day = game_day(tw, last) if last else None
    if last_day is not None and last_day >= today:
        return
    for name in ('day_feats', 'day_feats_by_reason', 'day_build_exp', 'day_build_exp_by_reason'):
        state[name] = {}
    if last_day is None or week_of(last_day) != week_of(today):
        state['week_feats'], state['week_build_exp'] = {}, {}
    state['day_play_refresh_time'] = int(now)


def _school_reward(data, tw, sequence_no, now, rng, bound):
    """One ring's additional_reward_no. FieldError when the bag cannot take it."""
    sequence = tw.get('loop_task_sequence', sequence_no)
    number = sequence.get('additional_reward_no')
    if number is None:
        return
    reward = tw.get('rewards', number)
    kind, source = reward.get('gongxun_type'), reward.get('gongxun_source')
    if kind != sequence.get('schooltasktype') or source != 1:
        raise Unsupported('unexpected_school_reward')
    items = {}
    for item, low, high in reward.get('fixed_stuff', ()):
        items[item] = items.get(item, 0) + rng.randint(low, high)
    if items:
        day_play.grant(data, tw, items, bound=bound)
    refresh_school_play(data, tw, now)
    state = data[SCHOOL_PLAY]
    for column, maps, reasons in (
            ('school_gongxun', ('feats', 'week_feats', 'day_feats'), 'day_feats_by_reason'),
            ('school_building_exp', ('build_exp', 'week_build_exp', 'day_build_exp'),
             'day_build_exp_by_reason')):
        amount = reward.get(column, 0)
        if not amount:
            continue
        for name in maps:
            state[name][kind] = state[name].get(kind, 0) + amount
        state[reasons][source] = state[reasons].get(source, 0) + amount
        if column == 'school_gongxun':
            state['gongxun'] += amount


def finish_task(data, tw, tid, task_no, now, *, rng=RANDOM, bound=False):
    """A server-verified ring completion. True when it closed a round; None if stale.

    A school ring also pays its extra reward; guild rings are paid by guild_tasks
    and carry no drawn sequence. A full bag raises FieldError: the caller must
    discard the whole transaction.
    """
    entry = _valid_entry(data, tw, tid, now)
    if not entry or not task_no or entry['ring_task_no'] != task_no:
        return None
    loop = tw.get('loop_task', entry['No'])
    if not day_play.credit(data, tw, loop['loop_task_relate_gameplay'], now):
        return None
    if entry['No'] != GUILD_LOOP:
        _supply_reward(data, tw, entry, task_no, rng, bound)
        _school_reward(data, tw, entry['random_result'], now, rng, bound)
    entry['ring_task_no'] = 0
    entry['total_cnt'] += 1
    finished = entry['total_cnt'] % loop['loop_num_in_each_round'] == 0
    if finished and entry['No'] == GUILD_LOOP:
        from .beginner_treasury import record_action
        record_action(data, tw, 'task_gang_num')
    if finished and entry['total_cnt'] < _limit(tw, entry['No']):
        entry['round'] += 1
    return finished


def _consume(data, number, amount):
    """Take `amount` of one item, bound stacks first. False when there are too few."""
    bag = data.get(NORMAL_BAG, {})
    stacks = sorted(((key, item) for key, item in item_entries(bag) if item['No'] == number),
                    key=lambda pair: (-pair[1].get('bind', 0), pair[1]['index']))
    if sum(item['wrap_count'] for _, item in stacks) < amount:
        return False
    for key, item in stacks:
        taken = min(amount, item['wrap_count'])
        item['wrap_count'] -= taken
        amount -= taken
        if not item['wrap_count']:
            del bag[key]
        if not amount:
            break
    return True


def refresh(data, tw, now, rng=RANDOM):
    """cycled_task_refresh: pay the school item and draw new candidates."""
    if 'school_play_stuff' not in tw.rows:
        raise Unsupported('school_play_stuff_not_exported')
    loop_no = school_loops(tw).get(data['base']['school'])
    if loop_no is None:
        return SCHOOL
    if not _level_ok(data, tw, loop_no):
        return OPEN_LEVEL
    entry = refresh_day(data, tw, now, rng)
    if entry['total_cnt'] >= _limit(tw, loop_no):
        return STATE
    if entry['ring_task_no'] or entry['random_result'] != -1:
        return IN_PROGRESS
    cost = tw.rows.get('school_play_stuff', {}).get(data['base']['school'])
    if not cost:
        raise Unsupported('school_play_stuff_not_exported')
    number, amount = cost['school_item']
    if not _consume(data, number, amount):
        return SIMPLE_STUFF
    entry.update(random_list=_draw(tw, loop_no, rng), random_result=-1)
    return OK


async def finish_task_locked(session, player, tid, task_no, now):
    """For the task system, holding player.lock: record a ring and announce a round.

    None for a stale or unknown ring or a full bag (nothing changes), else
    whether it closed a round.
    """
    world = session.app.world
    if (world.players.get(player.actor.guid) is not player or player.session is not session
            or session.state != 'IN_GAME' or session.entity.guid != player.actor.guid
            or player.pending):
        return None
    tw, closed = world.tw, []
    bound = supports_bound_items(player.actor.properties.schema)

    def operate(data):
        try:
            finished = finish_task(data, tw, tid, task_no, now, bound=bound)
        except FieldError as exc:
            if exc.reason not in ('bag_full', 'over_limit'):
                raise
            return day_play.BAG_FULL
        closed.append(finished)
        return OK if finished is not None else STATE

    await day_play.transact(
        session, player, 'cycled_task_finish', lambda data: day_play.refresh(data, tw, now),
        operate, lambda code, data: ([('cycled_task_round_finish', tid, task_no)]
                                     if code == OK and closed[-1] else []))
    return closed[-1] if closed else None
