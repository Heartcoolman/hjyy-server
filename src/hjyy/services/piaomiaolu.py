"""江湖缥缈录 chapters 1–4, solo challenge (TW 63.1.1.79).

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
  stay unanswered. gui/handler/piaomiaolu_handler then only calls refresh_right_info
  and shake_saodang_box; it reads no data.
- piaomiaolu_main refresh_right_info / _on_saodang_clicked: the sweep button needs
  piaomiaolu.all_boss_finished (else tip 209755) and base.level below level[1]=109,
  shows piaomiaolu_config.saodang_reward, and counts len(ins_finish_today) against
  times_week (else tip 209757).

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

- piaomiaolu_main._init_ins_info reads stage_list and liaoliaojibi_list[idx]
  (lljb_num). Chapters 2..4 have six 1-fragment stages. The obsolete difficulty
  groups do not describe this order. The boss pays tasks[boss_instance_no].reward_table_no.
- The route index derives the task -> NPC -> scene joins for chapter.validate and
  imp_tasks, which need to identify this feature's tasks without a table argument.

Choices the archive does not settle (server-only draft):
- SERVER_DRAFT_POLICY: times_day limits only draft repeat/sweep experience.
  The archived items and currency keep their existing weekly limit.
- The week starts Monday 05:00 (inference).
- exp_id is estimated only for repeats and sweeps on draft realms.
  extra_reward_list and buff_reward of the award rows are not paid.
- "All bosses" covers every chapter up to level_cap.HARD_CAP, independent of
  the character's current level. A sweep takes one of the weekly five
  under a key below 100, which no stage uses. 209758/209759 have no known trigger.
"""
from collections.abc import Mapping
from functools import cache
from dataclasses import dataclass
import random

from hjyy.protocol.entity_id import new_id
from hjyy.storage import emails
from hjyy.sync.live import FieldError
from hjyy.sync.piaomiaolu import ROOT
from hjyy.sync.schema import View
from . import day_play, draft_rewards, level_cap, mail
from .chapter import CURRENT, DOING, FAILED, TASKS
from .consumables import roll_reward
from .dungeon import weekly_reset_ts
from .movement import movement_delivery
from .tables import TableError
from .tw_data import TwData, generation_index

# hexm/common/consts/piaomiaolu_consts.py
PLAY_INDEX = 15
E_GET_INS, E_ADD_INS, E_EXCHANGE_CHIP, E_REWARD = 1, 2, 3, 4
E_CHALLENGE_BOSS, E_INS_RESULT, E_BOSS_RESULT, E_SHAO_DANG = 5, 6, 7, 8
ERR_OK, ERR_ERROR_IDX, ERR_NUM_LIMIT, ERR_INS_UNABLE = 1, 2, 3, 5
ERR_CHIP_OVER, ERR_CHIP_NUM_LIMIT, ERR_BOSS_OVER, ERR_LEVEL_LIMIT = 6, 7, 8, 10
ERR_INS_IS_DURING, ERR_HAS_CHALLENGE_BOSS, ERR_TASK_LEVEL_LIMIT = 11, 12, 14
ERR_NOT_FINISH_ALL, ERR_SHAO_DANG_LEVEL, ERR_SHAO_DANG_TIMES = 209755, 209756, 209757
ERR_ALL_FINISH, ERR_BEN_ZHOU_HAS_GET = 209758, 209759


@dataclass(frozen=True, slots=True)
class Routes:
    chains: dict
    scenes: dict
    bosses: dict
    stages: dict


@cache
def _defaults():
    # chapter.validate and imp_tasks have no world argument. Load the same
    # locked export lazily, never at module import or once per character.
    return load_rules(TwData.load()).routes


@cache
def __getattr__(name):
    if name in ('CHAPTERS', 'SCENE_TASKS', 'TASK_NUMBERS', 'BOSS_TASKS', 'STAGES'):
        routes = _defaults()
        return dict(CHAPTERS=routes.chains, SCENE_TASKS=routes.scenes,
                    TASK_NUMBERS=frozenset(routes.scenes.values()),
                    BOSS_TASKS=routes.bosses, STAGES=routes.stages)[name]
    raise AttributeError(name)


@dataclass(frozen=True, slots=True)
class Chapter:
    first_rewards: tuple
    repeat_rewards: tuple
    boss_reward: int
    fragments: tuple
    chips: tuple


@dataclass(frozen=True, slots=True)
class Rules:
    boss_levels: dict
    open_level: int
    max_level: int
    rewarded_per_day: int
    runs_per_week: int
    chapters: dict
    sweep_reward: int
    routes: Routes


def load_rules(tw):
    return generation_index(tw, 'piaomiaolu', 'rules', lambda: _load_rules(tw))


def _load_rules(tw):
    config = tw.get('piaomiaolu_config', PLAY_INDEX)
    play = tw.get('play_index', PLAY_INDEX)
    chapters, levels = {}, {}
    chains, scenes, bosses, stages = {}, {}, {}, {}
    seen = set()
    for no, boss in tw.rows['piaomiaolu_boss'].items():
        levels[no] = boss['boss_level']
        if levels[no] > level_cap.HARD_CAP:
            continue
        chain = []
        for number in (*boss['stage_list'], boss['boss_instance_no']):
            npc = tw.get('tasks', number)['task_entrance_npc_no']
            scene = tw.get('npcs', npc)['instance_id']
            if (tw.get('scene_info', scene).get('space_type') != 20
                    or number in seen or scene in scenes):
                raise TableError('piaomiaolu_boss', no, 'stage_list', reason='invalid_route')
            seen.add(number)
            scenes[scene] = number
            chain.append((number, scene))
        chains[no] = tuple(chain)
        bosses[chain[-1][0]] = no
        stages.update((no * 100 + i, task) for i, (task, _) in enumerate(chain[:-1]))
        chapter = Chapter(tuple(boss['first_award']), tuple(boss['daily_award']),
                          tw.get('tasks', boss['boss_instance_no'])['reward_table_no'],
                          tuple(boss['liaoliaojibi_list']),
                          tuple(boss[f'chip_req{i}'] for i in range(1, 7)))
        if (not len(chapter.fragments) == len(chapter.first_rewards)
                == len(chapter.repeat_rewards) == len(chain) - 1
                or sum(chapter.fragments) != sum(chapter.chips)):
            raise TableError('piaomiaolu_boss', no, reason='stage_rewards')
        chapters[no] = chapter
    if not chapters or set(chapters) != set(range(1, len(chapters) + 1)):
        raise TableError('piaomiaolu_boss', reason='chapter_coverage')
    return Rules(levels, play['open_level'], play['max_in_level'], config['times_day'],
                 config['times_week'], chapters, config['saodang_reward'],
                 Routes(chains, scenes, bosses, stages))


def active_task(root, routes=None):
    routes = routes or _defaults()
    if root['task_boss_id']:
        chain = routes.chains.get(root['boss_idx'])
        return chain[-1][0] if chain else None
    if root['task_ins_id']:
        return routes.stages.get(root['task_ins'])


def scene_ready(tw, scene):
    return all(f'spaces.s{scene}.{kind}' in tw.rows for kind in ('event', 'monster'))


# Pure state rules. `root` is the piaomiaolu property, `state` the detached character.

def stale_clears(root, now):
    boundary = weekly_reset_ts(now)
    return [key for key, ts in root['ins_finish_today'].items() if ts < boundary]


def prune(root, now):
    stale = stale_clears(root, now)
    if stale:
        # SERVER_DRAFT_POLICY: retain the observed week after deleting
        # its predecessor's clears. A wall-clock rollback must not reopen it.
        root['get_ins_time'] = max(root['get_ins_time'], weekly_reset_ts(now))
    for key in stale:
        del root['ins_finish_today'][key]


def _available(rules, root, now, idx=None):
    """Normal runs and sweeps share the same weekly ledger (refresh_right_info:353)."""
    latest = max(root['get_ins_time'], *root['ins_finish_today'].values(), 0)
    if latest > now and weekly_reset_ts(latest) > now:
        return False
    done = set(root['ins_finish_today']) - set(stale_clears(root, now))
    return idx not in done and len(done) < rules.runs_per_week


def accept_error(rules, root, level, idx, now):
    if level < rules.open_level:
        return ERR_TASK_LEVEL_LIMIT
    if type(idx) is not int or idx < 100:
        return ERR_ERROR_IDX
    boss = idx // 100
    if level < rules.boss_levels.get(boss, 0):
        return ERR_TASK_LEVEL_LIMIT
    if idx not in rules.routes.stages:
        return ERR_ERROR_IDX
    if root['task_ins'] or root['task_boss_id']:
        return ERR_INS_IS_DURING
    if boss > root['boss_idx'] or idx > root['max_ins_avail']:
        return ERR_INS_UNABLE
    if level > rules.max_level and idx in root['ins_finish_before']:
        return ERR_LEVEL_LIMIT
    if not _available(rules, root, now, idx):
        return ERR_NUM_LIMIT
    return ERR_OK


def exchange_error(rules, root):
    chapter = rules.chapters.get(root['boss_idx'])
    if chapter is None:
        return ERR_BOSS_OVER
    if root['chip'] >= len(chapter.chips):
        return ERR_CHIP_OVER
    if root['fragment'] < chapter.chips[root['chip']]:
        return ERR_CHIP_NUM_LIMIT
    return ERR_OK


def challenge_error(rules, root, level):
    if root['task_ins']:
        return ERR_INS_IS_DURING
    if root['task_boss_id']:
        return ERR_HAS_CHALLENGE_BOSS
    chapter = rules.chapters.get(root['boss_idx'])
    if chapter is None:
        return ERR_BOSS_OVER
    if level < max(rules.open_level, rules.boss_levels[root['boss_idx']]):
        return ERR_LEVEL_LIMIT
    if root['chip'] < len(chapter.chips):
        return ERR_CHIP_NUM_LIMIT
    return ERR_OK


def sweep_error(rules, root, level, now):
    if not rules.open_level <= level <= rules.max_level:
        return ERR_SHAO_DANG_LEVEL
    if root['boss_idx'] <= max(rules.chapters):
        return ERR_NOT_FINISH_ALL
    if root['task_ins'] or root['task_boss_id']:
        return ERR_INS_IS_DURING
    if not _available(rules, root, now):
        return ERR_SHAO_DANG_TIMES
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


def clear_pointer(root, number, routes=None):
    if number in (routes or _defaults()).bosses:
        root['task_boss_id'] = ''
    else:
        root['task_ins'], root['task_ins_id'] = 0, ''


def is_live(state, number, tid, idx, routes=None):
    """The stored pointer and task entry still describe this very run."""
    root, entry = state[ROOT], state[TASKS].get(tid)
    routes = routes or _defaults()
    if active_task(root, routes) != number or root['task_ins'] != idx:
        return False
    pointer = root['task_boss_id' if number in routes.bosses else 'task_ins_id']
    return (pointer == tid and isinstance(entry, Mapping)
            and entry.get('No') == number and entry.get('state') == DOING)


def fail_task(state, number, tid, routes=None):
    tasks = state[TASKS]
    tasks[tid]['state'] = FAILED
    if tasks.get(CURRENT) == tid:
        del tasks[CURRENT]
    clear_pointer(state[ROOT], number, routes)


def owed(rules, state, number, idx, now):
    """(reward row or None, fragments) for finishing this run at `now`."""
    if number in rules.routes.bosses:
        return rules.chapters[rules.routes.bosses[number]].boss_reward, 0
    root, stage = state[ROOT], idx % 100
    if rules.routes.stages.get(idx) != number or not _available(rules, root, now, idx):
        return None, 0
    chapter = rules.chapters[idx // 100]
    if idx not in root['ins_finish_before']:
        return chapter.first_rewards[stage], chapter.fragments[stage]
    if state['base']['level'] <= rules.max_level:
        return chapter.repeat_rewards[stage], 0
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


def _repeat_exp(world, state, rules, reward_no, now):
    config = getattr(getattr(world, 'app', None), 'config', None)
    if not getattr(config, 'draft_kill_rewards', False):
        return
    row = world.tw.get('rewards', reward_no)
    if row.get('source_no') != 21 or row.get('exp_id') != reward_no:
        return
    root = state[ROOT]
    today = day_play.game_day(world.tw, now)
    used = sum(day_play.game_day(world.tw, stamp) == today
               for key, stamp in root['ins_finish_today'].items()
               if stamp != root['ins_finish_before'].get(key))
    if used < rules.rewarded_per_day:
        draft_rewards.grant_routine(state, world.tw, config, row)


def settle(world, state, number, tid, idx, reward, fragments, now):
    """Apply one finished run. A full bag raises before anything changes."""
    rules = load_rules(world.tw)
    routes = rules.routes
    if not is_live(state, number, tid, idx, routes):
        raise FieldError((ROOT,), 'stale_run')
    row, expected = owed(rules, state, number, idx, now)
    if row is None or fragments != expected:
        raise FieldError((ROOT,), 'stale_reward')
    if reward:
        mail.apply_reward(world, state, reward)
        if number not in routes.bosses and idx in state[ROOT]['ins_finish_before']:
            _repeat_exp(world, state, rules, rules.chapters[idx // 100].repeat_rewards[idx % 100], now)
    if 'day_play' in state:
        day_play.credit(state, world.tw, PLAY_INDEX, now)
    root = state[ROOT]
    prune(root, now)
    if number in routes.bosses:
        following = routes.bosses[number] + 1
        root.update(boss_idx=following, chip=0, all_boss_finished=following > max(routes.chains))
        if following in routes.chains:
            root['max_ins_avail'] = following * 100
    else:
        root['ins_finish_before'].setdefault(idx, now)
        root['ins_finish_today'][idx] = now
        root['fragment'] += fragments
        if idx + 1 in routes.stages:
            root['max_ins_avail'] = max(root['max_ins_avail'], idx + 1)
    clear_pointer(root, number, routes)
    drop_task(state, tid)


def story_view(data):
    """`data` as chapter.validate_offer should see it: without this feature's tasks,
    including a tracking pointer that names one of them."""
    tasks = data.get(TASKS, {})
    own = {tid for tid, row in tasks.items() if tid != CURRENT and row.get('No') in _defaults().scenes.values()}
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

    if root['fragment'] < 0 or not 0 <= root['chip'] <= 6 or not 1 <= root['boss_idx'] <= max(_defaults().chains) + 1:
        refuse('range')
    if bool(root['task_ins']) != bool(root['task_ins_id']):
        refuse('pointer')
    tasks, pointed = data.get(TASKS, {}), {}
    if root['task_ins_id'] or root['task_boss_id']:
        number = active_task(root)
        if (not number or root['task_boss_id'] and (root['task_ins_id'] or root['chip'] != 6)
                or root['task_ins'] // 100 > root['boss_idx']
                or root['task_ins'] > root['max_ins_avail']):
            refuse('pointer')
        pointed[root['task_ins_id'] or root['task_boss_id']] = number
    for tid, number in pointed.items():
        entry = tasks.get(tid)
        if not isinstance(entry, Mapping) or entry.get('No') != number or entry.get('state') != DOING:
            refuse('pointer')
    for tid, entry in tasks.items():
        if tid != CURRENT and entry.get('No') in _defaults().scenes.values() and (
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
    root = _owner(player, ROOT)
    # Repair both old first-chapter-only flags and missing final flags.
    complete = root['boss_idx'] > max(rules.chapters)
    if complete != root.get('all_boss_finished') or stale_clears(root, now):
        def mutate(state):
            prune(state[ROOT], now)
            state[ROOT]['all_boss_finished'] = complete
            return b'week'
        await commit(world, player, f'piaomiaolu:week:{new_id().hex()}', mutate)
    await send_event(player.session, E_GET_INS)


async def _add_ins(world, player, rules, now, idx):
    code = accept_error(rules, _owner(player, ROOT), _owner(player, 'base')['level'], idx, now)
    if code == ERR_OK and not scene_ready(world.tw, rules.routes.chains[idx // 100][idx % 100][1]):
        code = ERR_INS_UNABLE
    if code != ERR_OK:
        await send_event(player.session, E_ADD_INS, code)
        return

    def mutate(state):
        prune(state[ROOT], now)
        tid = add_task(state, rules.routes.stages[idx])
        state[ROOT].update(task_ins=idx, task_ins_id=tid, get_ins_time=now)
        return tid.encode()

    await commit(world, player, f'piaomiaolu:add:{new_id().hex()}', mutate)
    await send_event(player.session, E_ADD_INS, data={'task_ins': idx})


async def _exchange_chip(world, player, rules, now):
    code = exchange_error(rules, _owner(player, ROOT))
    if code == ERR_OK:
        def mutate(state):
            root = state[ROOT]
            root['fragment'] -= rules.chapters[root['boss_idx']].chips[root['chip']]
            root['chip'] += 1
            return b'chip'
        await commit(world, player, f'piaomiaolu:chip:{new_id().hex()}', mutate)
    await send_event(player.session, E_EXCHANGE_CHIP, code)


async def _challenge_boss(world, player, rules, now):
    root = _owner(player, ROOT)
    code = challenge_error(rules, root, _owner(player, 'base')['level'])
    if code == ERR_OK:
        number, scene = rules.routes.chains[root['boss_idx']][-1]
        if not scene_ready(world.tw, scene):
            code = ERR_INS_UNABLE
    if code == ERR_OK:
        def mutate(state):
            tid = add_task(state, number)
            state[ROOT]['task_boss_id'] = tid
            return tid.encode()
        await commit(world, player, f'piaomiaolu:boss:{new_id().hex()}', mutate)
    await send_event(player.session, E_CHALLENGE_BOSS, code)


def post_mail(db, fields):
    """Queue a mail inside the character commit. emails.insert_email would commit."""
    db.execute(f'INSERT INTO character_emails ({", ".join(fields)}, is_read, is_claimed, deleted) '
               f'VALUES ({", ".join("?" * len(fields))}, 0, 0, 0)', tuple(fields.values()))


async def announce_mail(world, session, fields):
    """Tell the online owner about a mail post_mail committed. Caller holds their lock."""
    owner = fields['character_id']
    row = await world.app.db.chat(emails.get_email, owner, fields['eid'])
    unread = await world.app.db.chat(emails.count_unread, owner, mail.SYS_EMAIL,
                                     fields['created_at'])
    await session.reply('rpc_email_receive_email', mail.ERR_OK,
                        mail.serialize_email(row, character_id=owner))
    await session.reply('rpc_email_unread_num_changed', mail.ERR_OK, mail.SYS_EMAIL, unread)


async def _sao_dang(world, player, rules, now):
    session = player.session
    level = _owner(player, 'base')['level']
    code = sweep_error(rules, _owner(player, ROOT), level, now)
    if code != ERR_OK:
        # The client would show success for any E_SHAO_DANG, so send nothing.
        session.app.gaps.record('piaomiaolu', 'piaomiaolu_sao_dang', f'sweep_refused_{code}',
                                session=session)
        return
    reward = roll(world.tw, rules.sweep_reward, level)
    operation = f'piaomiaolu:sweep:{new_id().hex()}'
    overflow = []

    def mutate(state):
        try:
            mail.apply_reward(world, state, reward)
        except FieldError as exc:
            if exc.reason not in ('bag_full', 'over_limit'):
                raise
            overflow.append(mail.prepare_record(
                world.tw, session.char.id, title='縹緲錄掃蕩獎勵',
                content='行囊已滿，本次掃蕩獎勵改由郵件發放。', reward=reward,
                source='piaomiaolu', idempotency_key=operation))
        # Pay capped draft EXP now, never smuggle it into a later pure-mode
        # mail claim. The overflow letter contains only archived rewards.
        _repeat_exp(world, state, rules, rules.sweep_reward, now)
        if 'day_play' in state:
            day_play.credit(state, world.tw, PLAY_INDEX, now)
        root = state[ROOT]
        prune(root, now)
        key = next(n for n in range(1, rules.runs_per_week + 1) if n not in root['ins_finish_today'])
        root['ins_finish_today'][key] = now
        root['all_boss_finished'] = True
        return operation.encode()

    def extra(db, entity, saved):
        for fields in overflow:
            post_mail(db, fields)

    receipt = await world.change_locked(player, operation, mutate, extra_commit=extra)
    await world.app.db.delivered(receipt)
    async with movement_delivery(session):
        await world.flush_owner(player)
        for fields in overflow:
            await announce_mail(world, session, fields)
    await send_event(session, E_SHAO_DANG)


_HANDLERS = {'piaomiaolu_get_ins': _get_ins, 'piaomiaolu_add_ins': _add_ins,
             'piaomiaolu_exchange_chip': _exchange_chip,
             'piaomiaolu_challenge_boss': _challenge_boss,
             'piaomiaolu_sao_dang': _sao_dang}
_REFUSED = {'rpc_piaomiaolu_send_a_key_message': 'team_broadcast_unimplemented'}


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
