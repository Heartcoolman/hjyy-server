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

Inference
- Candidates are drawn uniformly without replacement; ring tasks absent from the
  tasks table are skipped. One liveness credit per finished ring. A previous day's
  active ring can be abandoned but cannot count toward a new day.

Gaps
- The server's candidate weighting, refresh limit (loop_task.rerandom = 5),
  random_task_base2, additional_reward_no and ring rewards are not implemented.
- school_play_stuff (bin_table index101#62) supplies the refresh price.
  An older snapshot without it cannot charge for a refresh.
- The task instance itself belongs to the task system: the caller provides it
  (see imp_cycled_tasks) and reports completion through finish_task_locked().
- Guild loop 5 (play 3) is dispatched through guild_tasks.start under the guild lock
  and shares finish_task/abandon_task; its rewards are in guild_tasks.
"""
from hjyy.services import day_play
from hjyy.services.day_play import RANDOM, Unsupported, game_day
from hjyy.services.task_items import item_entries
from hjyy.sync.daily import CYCLED, NORMAL_BAG

# common/consts/cycled_task_consts.Cycled_Task_School_Map and Cycled_Task_BangPai
SCHOOL_LOOPS = {1: 1, 2: 7, 3: 9, 4: 33, 5: 34, 6: 111, 7: 179, 8: 217, 9: 251, 10: 293}
GUILD_LOOP = 5
# common/consts/task_const E_OK / E_TASK_*; 40 reads 任務正在進行中不能刷新.
OK, NOT_EXIST, OPEN_LEVEL, SCHOOL, STATE, SIMPLE_STUFF, IN_PROGRESS = 0, 1, 2, 4, 5, 8, 40


def _ordinal(tw, now):
    return game_day(tw, now).toordinal()


def _sequences(tw, loop_no):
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


def _draw(tw, loop_no, rng):
    return rng.sample(_sequences(tw, loop_no), tw.get('loop_task', loop_no)['task_num1'])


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
    loop_no = SCHOOL_LOOPS.get(data['base']['school'])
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
    loop_no = GUILD_LOOP if guild else SCHOOL_LOOPS.get(data['base']['school'])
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
    task_no = _ring_task(tw, sequence_no, rng, ring=ring)
    row = tw.get('tasks', task_no)
    if (row.get('task_type') != 3 or data['base']['school'] not in row['school_no']
            or data['base']['level'] < row['open_level']):
        raise Unsupported('invalid_school_task')
    return task_no


def _running(data, tid):
    entry = data[CYCLED].get(tid)
    return entry if entry and entry['ring_task_no'] else None


def start(data, tw, cycled_no, sequence_no, now, rng=RANDOM):
    """Pick one candidate and its ring task: (errcode, ring task number or 0)."""
    if cycled_no == GUILD_LOOP:
        raise Unsupported('guild_cycle_owned_by_guild')
    if SCHOOL_LOOPS.get(data['base']['school']) != cycled_no:
        return SCHOOL, 0
    if not _level_ok(data, tw, cycled_no):
        return OPEN_LEVEL, 0
    entry = refresh_day(data, tw, now, rng)
    if (entry['ring_task_no'] or entry['total_cnt'] >= _limit(tw, cycled_no)
            or entry['game_day'] != _ordinal(tw, now)
            or entry['random_result'] != -1):
        return STATE, 0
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


def finish_task(data, tw, tid, task_no, now):
    """A server-verified ring completion. True when it closed a round; None if stale."""
    entry = _valid_entry(data, tw, tid, now)
    if not entry or not task_no or entry['ring_task_no'] != task_no:
        return None
    loop = tw.get('loop_task', entry['No'])
    if not day_play.credit(data, tw, loop['loop_task_relate_gameplay'], now):
        return None
    entry['ring_task_no'] = 0
    entry['total_cnt'] += 1
    finished = entry['total_cnt'] % loop['loop_num_in_each_round'] == 0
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
    loop_no = SCHOOL_LOOPS.get(data['base']['school'])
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

    None for a stale or unknown ring, else whether it closed a round.
    """
    world = session.app.world
    if (world.players.get(player.actor.guid) is not player or player.session is not session
            or session.state != 'IN_GAME' or session.entity.guid != player.actor.guid
            or player.pending):
        return None
    tw, closed = world.tw, []

    def operate(data):
        finished = finish_task(data, tw, tid, task_no, now)
        closed.append(finished)
        return OK if finished is not None else STATE

    await day_play.transact(
        session, player, 'cycled_task_finish', lambda data: day_play.refresh(data, tw, now),
        operate, lambda code, data: ([('cycled_task_round_finish', tid, task_no)]
                                     if code == OK and closed[-1] else []))
    return closed[-1] if closed else None
