"""江湖缥缈录 chapter 1, solo challenge (TW 63.1.1.79).

Android verified: list and acceptance of task 9008 (docs/wave_android.md).
Other paths remain server-only draft.

Evidence from the TW archive 63.1.1.79:

Client (hexm/client, hexm/common)
- service/piaomiaolu/piaomiaolu_service.py: C2S piaomiaolu_get_ins(),
  piaomiaolu_add_ins(ins_idx) (:33), piaomiaolu_exchange_chip(),
  piaomiaolu_challenge_boss(), rpc_piaomiaolu_send_a_key_message() (:116, server
  attr, team leader), piaomiaolu_sao_dang() (:140). S2C piaomiaolu_do_event takes one
  dict and reads exactly 'event', 'errcode', 'data'.
- ins_idx = boss * 100 + stage (stage counts from 0).
- gui/controller/piaomiaolu/piaomiaolu_main.py: keys of ins_finish_today mark this
  week's clears (len()/times_week), keys of ins_finish_before mark first clears,
  task_ins means a run is accepted, max_ins_avail < ins_idx means locked. After
  E_ADD_INS/E_CHALLENGE_BOSS the client walks to task_ins_id/task_boss_id, so the
  properties must be flushed before the event.
- piaomiaolu_piece_widget.py: reward data is {'num', 'task_ins'}; it exchanges while
  fragment >= chip_req{chip+1} and chip < 6, then calls piaomiaolu_challenge_boss.
  The boss result counts as a win only when chip == 0.
- E_SHAO_DANG shows the success tip whatever errcode says, so a refused sweep must
  stay unanswered.

Tables
- piaomiaolu_boss[1]: stage_list (9008, 9006, 9001), boss_instance_no 9002,
  first_award, daily_award, easy/mid/dif_reward 1/2/3, chip_req1..6 = 1, boss_level 50
  (a chapter gate, not the feature's). piaomiaolu_config[15]: times_day 2,
  times_week 5. play_index[15]: open_level 61, max_in_level 108.
- Entrance chain: tasks[n].task_entrance_npc_no -> npcs[npc].instance_id -> scene_info.
  Task numbers are not scene numbers (9001..9008 as scenes are a level 109 activity).

Repeat clears
- text_msg 209767: below level 109 five challenges a week, cleared or not, all
  pay; from 109 only uncleared stages may be entered, for the first clear.
  play_index[15].max_in_level is 108 and tag_havenotdone 每周5次.
- piaomiaolu_main: refresh_right_info:353 compares len(ins_finish_today) with
  times_week, refresh_btn:92 offers no run for a stage already done this week,
  and a repeat shows daily_award[stage] (first clear: first_award[stage]).
- So a repeat pays daily_award once per stage and week, never fragments, and a
  first clear also uses one of the five.

Choices the archive does not settle (gaps):
- easy/mid/dif_reward are paid as fragments on each stage's first clear (their sum
  equals the six chip_req).
- No client consumer of piaomiaolu_config.times_day: no daily limit is applied.
- The week starts Monday 05:00 (inference).
- exp_id curves and buff_reward of the award rows are not paid. Sweeping is not
  implemented.
"""
from collections.abc import Mapping
from dataclasses import dataclass
import random

from hjyy.protocol.entity_id import new_id
from hjyy.sync.live import FieldError
from hjyy.sync.piaomiaolu import ROOT
from hjyy.sync.schema import View
from . import mail
from .chapter import CURRENT, DOING, FAILED, TASKS
from .consumables import roll_reward
from .dungeon import weekly_reset_ts
from .movement import movement_delivery
from .tables import TableError

# hexm/common/consts/piaomiaolu_consts.py
PLAY_INDEX = 15
E_GET_INS, E_ADD_INS, E_EXCHANGE_CHIP, E_REWARD = 1, 2, 3, 4
E_CHALLENGE_BOSS, E_INS_RESULT, E_BOSS_RESULT, E_SHAO_DANG = 5, 6, 7, 8
ERR_OK, ERR_ERROR_IDX, ERR_NUM_LIMIT, ERR_INS_UNABLE = 1, 2, 3, 5
ERR_CHIP_OVER, ERR_CHIP_NUM_LIMIT, ERR_BOSS_OVER, ERR_LEVEL_LIMIT = 6, 7, 8, 10
ERR_INS_IS_DURING, ERR_HAS_CHALLENGE_BOSS, ERR_TASK_LEVEL_LIMIT = 11, 12, 14

BOSS = 1  # Only the first chapter is implemented.
# (task, scene) in play order, the boss run last. load_rules() checks the tables agree.
CHAIN = ((9008, 7103), (9006, 7102), (9001, 7002), (9002, 7001))
STAGE_TASKS = tuple(number for number, _ in CHAIN[:-1])
BOSS_TASK = CHAIN[-1][0]
TASK_NUMBERS = frozenset(number for number, _ in CHAIN)
SCENE_TASKS = {scene: number for number, scene in CHAIN}


@dataclass(frozen=True, slots=True)
class Rules:
    boss_levels: dict
    open_level: int
    max_level: int
    rewarded_per_day: int
    runs_per_week: int
    first_rewards: tuple
    repeat_rewards: tuple
    boss_reward: int
    fragments: tuple
    chips: tuple


def load_rules(tw):
    boss = tw.get('piaomiaolu_boss', BOSS)
    config = tw.get('piaomiaolu_config', PLAY_INDEX)
    play = tw.get('play_index', PLAY_INDEX)
    chain = []
    for number in (*boss['stage_list'], boss['boss_instance_no']):
        npc_no = tw.get('tasks', number)['task_entrance_npc_no']
        scene_no = tw.get('npcs', npc_no)['instance_id']
        tw.get('scene_info', scene_no)
        chain.append((number, scene_no))
    if tuple(chain) != CHAIN:
        raise TableError('piaomiaolu_boss', BOSS, 'stage_list', reason='changed_chain')
    if any(tuple(boss[name + '_group']) != (no,)
           for name, no in zip(('easy', 'mid', 'dif'), STAGE_TASKS, strict=True)):
        raise TableError('piaomiaolu_boss', BOSS, reason='changed_difficulty')
    return Rules(
        boss_levels={no: row['boss_level'] for no, row in tw.rows['piaomiaolu_boss'].items()},
        open_level=play['open_level'], max_level=play['max_in_level'],
        rewarded_per_day=config['times_day'], runs_per_week=config['times_week'],
        first_rewards=tuple(boss['first_award']), repeat_rewards=tuple(boss['daily_award']),
        boss_reward=tw.get('tasks', BOSS_TASK)['reward_table_no'],
        fragments=(boss['easy_reward'], boss['mid_reward'], boss['dif_reward']),
        chips=tuple(boss[f'chip_req{i}'] for i in range(1, 7)))


# Pure state rules. `root` is the piaomiaolu property, `state` the detached character.

def stale_clears(root, now):
    boundary = weekly_reset_ts(now)
    return [key for key, ts in root['ins_finish_today'].items() if ts < boundary]


def prune(root, now):
    for key in stale_clears(root, now):
        del root['ins_finish_today'][key]


def accept_error(rules, root, level, idx, now):
    if level < rules.open_level:
        return ERR_TASK_LEVEL_LIMIT
    if type(idx) is not int or idx < 100:
        return ERR_ERROR_IDX
    boss, stage = divmod(idx, 100)
    if boss != BOSS:
        need = rules.boss_levels.get(boss)
        return ERR_TASK_LEVEL_LIMIT if need is not None and level < need else ERR_ERROR_IDX
    if stage >= len(STAGE_TASKS):
        return ERR_ERROR_IDX
    if root['task_ins'] or root['task_boss_id']:
        return ERR_INS_IS_DURING
    if idx > root['max_ins_avail']:
        return ERR_INS_UNABLE
    if level > rules.max_level and idx in root['ins_finish_before']:
        return ERR_LEVEL_LIMIT
    done = set(root['ins_finish_today']) - set(stale_clears(root, now))
    if idx in done or len(done) >= rules.runs_per_week:
        return ERR_NUM_LIMIT
    return ERR_OK


def exchange_error(rules, root):
    if root['boss_idx'] != BOSS:
        return ERR_BOSS_OVER
    if root['chip'] >= len(rules.chips):
        return ERR_CHIP_OVER
    if root['fragment'] < rules.chips[root['chip']]:
        return ERR_CHIP_NUM_LIMIT
    return ERR_OK


def challenge_error(rules, root, level):
    if root['task_ins']:
        return ERR_INS_IS_DURING
    if root['task_boss_id']:
        return ERR_HAS_CHALLENGE_BOSS
    if root['boss_idx'] != BOSS:
        return ERR_BOSS_OVER
    if level < rules.open_level:
        return ERR_LEVEL_LIMIT
    if root['chip'] < len(rules.chips):
        return ERR_CHIP_NUM_LIMIT
    return ERR_OK


def drop_task(state, tid):
    tasks = state[TASKS]
    tasks.pop(tid, None)
    if tasks.get(CURRENT) == tid:
        del tasks[CURRENT]


def add_task(state, number):
    tasks = state[TASKS]
    for tid in [t for t, row in tasks.items() if t != CURRENT and row.get('No') == number]:
        drop_task(state, tid)
    tid = new_id().hex()
    tasks[tid] = {'ID': tid, 'No': number, 'state': DOING}
    return tid


def clear_pointer(root, number):
    if number == BOSS_TASK:
        root['task_boss_id'] = ''
    else:
        root['task_ins'], root['task_ins_id'] = 0, ''


def is_live(state, number, tid, idx):
    """The stored pointer and task entry still describe this very run."""
    root, entry = state[ROOT], state[TASKS].get(tid)
    if number != BOSS_TASK and root['task_ins'] != idx:
        return False
    pointer = root['task_boss_id' if number == BOSS_TASK else 'task_ins_id']
    return (pointer == tid and isinstance(entry, Mapping)
            and entry.get('No') == number and entry.get('state') == DOING)


def fail_task(state, number, tid):
    tasks = state[TASKS]
    tasks[tid]['state'] = FAILED
    if tasks.get(CURRENT) == tid:
        del tasks[CURRENT]
    clear_pointer(state[ROOT], number)


def owed(rules, state, number, idx, now):
    """(reward row or None, fragments) for finishing this run at `now`."""
    if number == BOSS_TASK:
        return rules.boss_reward, 0
    root, stage = state[ROOT], idx % 100
    if idx not in root['ins_finish_before']:
        return rules.first_rewards[stage], rules.fragments[stage]
    done = set(root['ins_finish_today']) - set(stale_clears(root, now))
    if (state['base']['level'] <= rules.max_level and idx not in done
            and len(done) < rules.runs_per_week):
        return rules.repeat_rewards[stage], 0
    return None, 0


def roll(tw, reward_no, level):
    """One canonical mail.apply_reward mapping. Level gated extras fail closed."""
    row = tw.get('rewards', reward_no)
    if row.get('id') != reward_no:
        raise TableError('rewards', reward_no, 'id', reason='mismatch')
    for name, limit in row.items():
        if name.startswith('reward_level_limit'):
            ranges = limit if name == 'reward_level_limit' else (limit,)
            if any(low <= level <= high for low, high in ranges):
                raise TableError('rewards', reward_no, name, reason='unsupported_extra_reward')
    payload = roll_reward(tw, row, 1)
    if 'exp' in row:
        payload['exp'] = random.randint(*row['exp'])
    return payload


def settle(world, state, number, tid, idx, reward, fragments, now):
    """Apply one finished run. A full bag raises before anything changes."""
    if reward:
        mail.apply_reward(world, state, reward)
    if 'day_play' in state:
        from .day_play import credit
        credit(state, world.tw, PLAY_INDEX, now)
    root = state[ROOT]
    prune(root, now)
    if number == BOSS_TASK:
        root['boss_idx'], root['chip'] = BOSS + 1, 0
        root['max_ins_avail'] = max(root['max_ins_avail'], (BOSS + 1) * 100)
    else:
        root['ins_finish_before'].setdefault(idx, now)
        root['ins_finish_today'][idx] = now
        root['fragment'] += fragments
        if idx % 100 + 1 < len(STAGE_TASKS):
            root['max_ins_avail'] = max(root['max_ins_avail'], idx + 1)
    clear_pointer(root, number)
    drop_task(state, tid)


def story_view(data):
    """`data` as chapter.validate_offer should see it: without this feature's tasks,
    including a tracking pointer that names one of them."""
    tasks = data.get(TASKS, {})
    own = {tid for tid, row in tasks.items() if tid != CURRENT and row.get('No') in TASK_NUMBERS}
    if not own:
        return data
    kept = {key: row for key, row in tasks.items()
            if key not in own and not (key == CURRENT and row in own)}
    return {**data, TASKS: kept}


def validate(data):
    """Invariants for the character commit: pointers and task entries agree."""
    root = data.get(ROOT)
    if root is None:
        return

    def refuse(reason):
        raise FieldError((ROOT,), reason)

    if root['fragment'] < 0 or not 0 <= root['chip'] <= 6 or root['boss_idx'] < BOSS:
        refuse('range')
    if bool(root['task_ins']) != bool(root['task_ins_id']):
        refuse('pointer')
    tasks, pointed = data.get(TASKS, {}), {}
    if root['task_ins_id']:
        stage = root['task_ins'] - BOSS * 100
        if not 0 <= stage < len(STAGE_TASKS):
            refuse('pointer')
        pointed[root['task_ins_id']] = STAGE_TASKS[stage]
    if root['task_boss_id']:
        if pointed or root['chip'] != 6 or root['boss_idx'] != BOSS:
            refuse('pointer')
        pointed[root['task_boss_id']] = BOSS_TASK
    for tid, number in pointed.items():
        entry = tasks.get(tid)
        if not isinstance(entry, Mapping) or entry.get('No') != number or entry.get('state') != DOING:
            refuse('pointer')
    for tid, entry in tasks.items():
        if tid != CURRENT and entry.get('No') in TASK_NUMBERS and (
                entry.get('ID') != tid or entry.get('state') != (DOING if tid in pointed else FAILED)):
            refuse('task')


# Delivery and C2S handlers. Callers hold player.lock.

async def send_event(session, event, errcode=ERR_OK, data=None):
    async with movement_delivery(session):
        await session.reply('piaomiaolu_do_event',
                            {'event': event, 'errcode': errcode, 'data': data or {}})


async def commit(world, player, operation, mutate):
    receipt = await world.change_locked(player, operation, mutate)
    await world.app.db.delivered(receipt)
    async with movement_delivery(player.session):
        await world.flush_owner(player)
    return receipt


def _owner(player, name):
    return player.actor.properties.snapshot_root(name, View.OWNER)


async def _get_ins(world, player, rules, now):
    if stale_clears(_owner(player, ROOT), now):
        def mutate(state):
            prune(state[ROOT], now)
            return b'week'
        await commit(world, player, f'piaomiaolu:week:{new_id().hex()}', mutate)
    await send_event(player.session, E_GET_INS)


async def _add_ins(world, player, rules, now, idx):
    code = accept_error(rules, _owner(player, ROOT), _owner(player, 'base')['level'], idx, now)
    if code != ERR_OK:
        await send_event(player.session, E_ADD_INS, code)
        return

    def mutate(state):
        prune(state[ROOT], now)
        tid = add_task(state, STAGE_TASKS[idx % 100])
        state[ROOT].update(task_ins=idx, task_ins_id=tid, get_ins_time=now)
        return tid.encode()

    await commit(world, player, f'piaomiaolu:add:{new_id().hex()}', mutate)
    await send_event(player.session, E_ADD_INS, data={'task_ins': idx})


async def _exchange_chip(world, player, rules, now):
    code = exchange_error(rules, _owner(player, ROOT))
    if code == ERR_OK:
        def mutate(state):
            root = state[ROOT]
            root['fragment'] -= rules.chips[root['chip']]
            root['chip'] += 1
            return b'chip'
        await commit(world, player, f'piaomiaolu:chip:{new_id().hex()}', mutate)
    await send_event(player.session, E_EXCHANGE_CHIP, code)


async def _challenge_boss(world, player, rules, now):
    code = challenge_error(rules, _owner(player, ROOT), _owner(player, 'base')['level'])
    if code == ERR_OK:
        def mutate(state):
            tid = add_task(state, BOSS_TASK)
            state[ROOT]['task_boss_id'] = tid
            return tid.encode()
        await commit(world, player, f'piaomiaolu:boss:{new_id().hex()}', mutate)
    await send_event(player.session, E_CHALLENGE_BOSS, code)


_HANDLERS = {'piaomiaolu_get_ins': _get_ins, 'piaomiaolu_add_ins': _add_ins,
             'piaomiaolu_exchange_chip': _exchange_chip,
             'piaomiaolu_challenge_boss': _challenge_boss}
_REFUSED = {'piaomiaolu_sao_dang': 'sweep_unimplemented',
            'rpc_piaomiaolu_send_a_key_message': 'team_broadcast_unimplemented'}


async def request(session, name, args):
    world = getattr(session.app, 'world', None)
    manager = getattr(world, 'piaomiaolu', None)
    if manager is None:
        return
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session or session.state != 'IN_GAME':
        return
    if name in _REFUSED:
        session.app.gaps.record('piaomiaolu', name, _REFUSED[name], session=session)
        return
    if not player.actor.properties.has_root(ROOT):
        session.app.gaps.record('piaomiaolu', name, 'root_not_initialized', session=session)
        return
    rules = load_rules(world.tw)
    async with player.lock:
        if (world.players.get(session.entity.guid) is not player or player.session is not session
                or player.pending or session.state != 'IN_GAME'):
            return
        await _HANDLERS[name](world, player, rules, int(manager.clock()), *args)
