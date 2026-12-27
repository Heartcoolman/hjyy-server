"""TW 63.1.1.79, solo and team adventures with server-observed triggers. server-only draft.

Evidence: adventure_service.py:34/120/128/132, imp_adventure.py:17 and
adventure_consts.py:2 use adventure_do_event({event, errcode, data:{idx,
expire_ts}}), events 1/2/3 and success 1. AdventureManager:55/58/112 and
adventure_util:32/76 distinguish acceptance and final completion counts.
adventure_trigger.chat_npc_*, notify_trap_* and group_list_* are checked
against adventure, tasks, adventure_task_to_idx, adventure_reverse_tasks,
adventure_tasks and adventure_finish. Debate answers are read from the
existing debate_idx + debate graph, never from a client-proposed reward ID.
npc_collection_service:130 reconstructs completed forks by membership in
npc_favor_data.adventure_branch_tasks[idx]; adventure_service:31 checks
adventure_idx. Separate world guide handler validates the scene-21 prefix.
normal_answer_panel:284 and TaskService:1600 submit a ratio only. The
server checks the number of questions and the actual interaction radius
and cannot certify individual answers. 41119..41123 use task group 418
but reverse_tasks, task_to_idx, trigger and finish all identify 459.

SERVER_DRAFT_POLICY: one roll per genuine dialogue end or outside-to-inside
trap transition, one pending prompt at a time. Do not infer cd_time units.
Only route chains whose objectives, branches and whole payouts are supported.
For debates without a speaker, keep the prior conversation's radius.
Acknowledging the quiz never grants a score-based or per-answer bonus.
The authoritative turn-in transaction posts the final event. A client-requested
refresh of the final event cannot create or duplicate a reward.
"""
import math
from random import SystemRandom
import time
from uuid import uuid4

from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.p9_jianghu import FAVOR, JOURNAL
from hjyy.sync.schema import View
from . import adventure as legacy, chapter, chapter_rules as rules, day_play, level_cap
from . import p8_achieve_book, story_engine, p9_jianghu_guide as guide
from .movement import movement_delivery
from .tables import TableError, positive, position
from .item_routing import apply_stacks

HAPPENED, FINAL, CONFIRM = 1, 2, 3
OK, EXPIRED, UNFINISHED, CANNOT_FETCH = 1, 2, 3, 5
TASKS, DONE, CURRENT = chapter.TASKS, chapter.FINISHED, chapter.CURRENT
_OWNER_FIELDS = ('happened', 'finished', 'waiting_adventure', 'first_trig_time')
_ADVENTURE_FIELDS = frozenset("""
id name group try_times trig_count add_task_no percentage cd_time connect_npc_no
enter_trap_news_no collection_str get_str finish_str effect_play pic pic_scale pic_center
method instruction_detail exchange_guide_task exchange_part short_name unlock_instruction collection_type
unlock_goto player_level school_limit force_trigger
""".split())
_TASK_FIELDS = frozenset("""
adventure_task_group auto_go defined_show_type finish_npc_no init_cancel invalid_deal
no open_level post_task pre_task ques_argue_no ques_npc_no ques_npc_spaceno reward_table_no
share_goal skip sync_task task_desc_str task_name task_npc_open task_npc_world task_target_str
task_type animation_no animation_type create_local_npc target_position target_space
player_level school_no exp gold silver low_level_visible auto_fetch_task find_space_no
finish_ui_play reward_stuffs_no reward_stuffs_num ques_bank_no ques_num
event_npc_no event_npc_pos event_npc_time event_npc_type event_npc_world
event_npc_yaw need_event_no in_space_no
""".split())


def legacy_state(state):
    """Keep the legacy 一人一狗 prefix validator and its exact shape."""
    return {k: {legacy.IDX: state[k][legacy.IDX]} for k in _OWNER_FIELDS if legacy.IDX in state.get(k, {})}


def set_legacy(data, value):
    target = data.setdefault('adventure', {})
    for key in _OWNER_FIELDS:
        if key in target:
            target[key].pop(legacy.IDX, None)
            if not target[key]:
                del target[key]
    for key, entry in value.items():
        target.setdefault(key, {}).update(entry)


def _source(tw, idx, row):
    if row.get('connect_npc_no'):
        return tuple(f'chat_npc_{no}' for no in row['connect_npc_no'])
    if row.get('enter_trap_news_no'):
        return (f"notify_trap_{row['enter_trap_news_no']}",)
    return ()


def _checked(tw, idx):
    row = tw.rows['adventure'].get(idx)
    if (not row or idx == legacy.IDX or set(row) - _ADVENTURE_FIELDS
            or row.get('force_trigger') or row.get('trig_count') != 0
            or not 0 < row.get('percentage', 0) <= 1):
        return None
    first = row.get('add_task_no')
    group = row['group']
    if 'adventure_idx' in tw.rows and not positive(tw.rows['adventure_idx'].get(idx, {}).get('collect_id')):
        return None
    events = _source(tw, idx, row)
    if (not events or idx not in tw.rows['adventure_task_to_idx'].get(first, {}).get('id_list', ())
            or any(idx not in tw.rows['adventure_trigger'].get(key, {}).get('adventure_list', ())
                   for key in (*events, f'group_list_{group}'))):
        return None
    chain = set(tw.rows['adventure_tasks'].get(idx, {}).get('task_nos', ()))
    if first not in chain:
        return None
    graph = {}
    for number in chain:
        task = tw.rows['tasks'].get(number, {})
        if (set(task) - _TASK_FIELDS or task.get('task_type') != 7
                or task.get('adventure_task_group') not in (idx, group)
                or task.get('open_level', 1) > 129
                or tw.rows['adventure_reverse_tasks'].get(number, {}).get('adventure') != idx):
            return None
        if task.get('event_npc_no') and (task.get('event_npc_type') != 1
                or task.get('need_event_no') != task['event_npc_no']
                or not position(task.get('event_npc_pos')) or not positive(task.get('event_npc_world'))
                or task['event_npc_no'] not in tw.rows['npcs']):
            return None
        amounts, items = (task.get(name, ()) for name in ('reward_stuffs_num', 'reward_stuffs_no'))
        if (len(amounts) != len(items) or len(items) != len(set(items)) or not all(map(positive, amounts))
                or any(day_play.split_bound(no, tw)[0] not in tw.rows['stuff_items'] for no in items)):
            return None
        if task.get('reward_table_no'):
            reward = tw.rows['rewards'].get(task['reward_table_no'])
            if (not reward or set(reward) - (p8_achieve_book._META_COLUMNS
                    | {'fixed_stuff', 'extra_reward_list', 'reward_level_limit', 'gold', 'silver', 'exp'})
                    or reward.get('is_random') or reward.get('extra_reward_list')
                    or any(day_play.split_bound(entry[0], tw)[0] not in tw.rows['stuff_items']
                           for entry in reward.get('fixed_stuff', ()))):
                return None
        objectives = tuple(rules.requirements(tw, task))
        if not objectives and not (number == first and row.get('enter_trap_news_no')):
            return None
        if rules.DEBATE in objectives:
            branches = story_engine.valid_debate_branches(tw, task['ques_argue_no'])
            if not branches or any(len(branch) > 1 for branch in branches):
                return None
            targets = {branch[0] for branch in branches if branch}
            if not targets:
                targets = set(task.get('post_task', ()))
                if len(targets) > 1:
                    return None
            if len(targets) > 1 and 'adventure_branch_tasks' in tw.rows and any(
                    tw.rows['adventure_branch_tasks'].get(i, {}).get('task_no') != i for i in targets):
                return None
        else:
            targets = set(task.get('post_task', ()))
            if len(targets) > 1:
                return None
        end = tw.rows['adventure_finish'].get(number, {}).get('finished_adventure') == idx
        if bool(targets) == end or not targets <= chain:
            return None
        graph[number] = targets
    reached, remaining = set(), [first]
    while remaining:
        number = remaining.pop()
        if number in reached:
            continue
        reached.add(number)
        remaining.extend(graph[number])
    return graph if reached == chain and any(not v for v in graph.values()) else None


def _catalog(tw):
    def build():
        graphs, reverse = {}, {}
        for idx in tw.rows.get('adventure', {}):
            graph = _checked(tw, idx)
            if graph:
                graphs[idx] = graph
                reverse.update(dict.fromkeys(graph, idx))
        return graphs, reverse
    return story_engine._cached(tw, 'p9_adventure', 0, build)


def owns(tw, number):
    return tw is not None and (number in guide.CHAIN or number in _catalog(tw)[1])


def _invalid():
    raise FieldError(('adventure',), 'invalid_adventure_progress')


# adventure[377..380].add_task_no -> tasks[30081/30101/30121/30141].
# These sync_task parents have two subset_task_list goals. Only their active
# entry is supported here. They must never become solo offers or completions.
TEAM_IDS = range(377, 381)


def team_start(state, tw, idx, now):
    if idx not in TEAM_IDS:
        return False
    row = tw.get('adventure', idx)
    no, group = row['add_task_no'], row['group']
    task = tw.get('tasks', no)
    journal = state.setdefault('adventure', {})
    if (task.get('team_adventure_id') != idx or task.get('sync_task') != 1
            or task.get('adventure_task_group') != idx or row.get('min_num') != 2
            or not _eligible(state, tw, idx) or journal.get('waiting_adventure')
            or group in journal.get('group_happened', {}) or no in state[DONE]
            or any(idx in journal.get(k, {}) for k in (*_OWNER_FIELDS, 'last_trig_time', 'finally_finished'))
            or any(item['No'] == no for _, item in chapter.instances(state[TASKS]))):
        return False
    for key in ('happened', 'finished', 'first_trig_time', 'last_trig_time'):
        journal.setdefault(key, {})[idx] = now if key.endswith('_time') else 1
    journal.setdefault('group_happened', {})[group] = 1
    chapter._start(state[TASKS], no)
    return True


def story_view(data, tw):
    """Validate each graph prefix before excluding it from main-story history."""
    if tw is None:
        return data
    data = guide.story_view(data, tw)
    state = data.get('adventure', {})
    graphs, reverse = _catalog(tw)
    tasks, done = data[TASKS], data[DONE]
    active = {key: entry for key, entry in chapter.instances(tasks) if entry.get('No') in reverse}
    visited = set(done) & reverse.keys()
    chosen = data.get(JOURNAL, {}).get('choice', {})
    indexes = {reverse[i] for i in visited}
    indexes.update(reverse[entry['No']] for entry in active.values())
    for field in (*_OWNER_FIELDS, 'last_trig_time', 'finally_finished'):
        indexes.update(set(state.get(field, {})) - {legacy.IDX})
    # Extend the validation view only. Never modify the shared solo catalog.
    for idx in indexes.intersection(TEAM_IDS):
        first = tw.get('adventure', idx)['add_task_no']
        if (first in done or idx in state.get('waiting_adventure', {})
                or tw.get('tasks', first).get('team_adventure_id') != idx):
            _invalid()
        graphs = {**graphs, idx: {first: ()}}
        active.update((key, item) for key, item in chapter.instances(tasks) if item.get('No') == first)
    groups = state.get('group_happened', {})
    if (set(chosen) - visited or any(len(graphs[reverse[n]][n]) < 2 for n in chosen)):
        _invalid()
    if not indexes:
        if groups:
            _invalid()
        return data
    if not indexes <= graphs.keys() or len(state.get('waiting_adventure', {})) > 1:
        _invalid()
    expected_groups = {}
    for idx in indexes:
        row = tw.get('adventure', idx)
        graph, group = graphs[idx], row['group']
        current = [(key, item) for key, item in active.items() if item['No'] in graph]
        completed = visited & graph.keys()
        pending = state.get('waiting_adventure', {}).get(idx)
        accepted = state.get('finished', {}).get(idx)
        final = state.get('finally_finished', {}).get(idx)
        start = state.get('first_trig_time', {}).get(idx)
        if (state.get('happened', {}).get(idx) != 1 or group in expected_groups
                or not _eligible(data, tw, idx, entry=False)):
            _invalid()
        expected_groups[group] = 1
        if pending is not None:
            if (not positive(pending) or pending <= legacy.EXPIRE_SECONDS
                    or completed or current or accepted is not None or final is not None
                    or start is not None or idx in state.get('last_trig_time', {})):
                _invalid()
            continue
        if (accepted != 1 or not positive(start) or state.get('last_trig_time', {}).get(idx) != start
                or final not in (None, 1) or len(current) != (0 if final else 1)):
            _invalid()
        cursor = row['add_task_no']
        while cursor in completed:
            completed.remove(cursor)
            if done[cursor] is not True:
                _invalid()
            targets = graph[cursor]
            if not targets:
                cursor = None
                break
            dest = chosen.get(cursor) if len(targets) > 1 else next(iter(targets))
            if dest not in targets:
                _invalid()
            cursor = dest
        if completed or (cursor is None) != (final == 1):
            _invalid()
        expected = [dest for src, dest in chosen.items() if src in graph]
        if data.get(FAVOR, {}).get('adventure_branch_tasks', {}).get(idx, []) != expected:
            _invalid()
        if cursor is not None:
            key, task = current[0]
            if (task['No'] != cursor or task.get('ID') != key or not INSTANCE_ID.fullmatch(key)
                    or task.get('state') != chapter.DOING):
                _invalid()
            definition = tw.get('tasks', cursor)
            if rules.DIALOG in task and not definition.get('finish_npc_no'):
                if task[rules.DIALOG] is not True or rules.DIALOG not in _goals(tw, definition):
                    _invalid()
                task = {k: v for k, v in task.items() if k != rules.DIALOG}
            rules.validate(tw, task, definition)
            selected = task.get(rules.AFTER_TASKS, [])
            if selected and (not task.get(rules.DEBATE) or len(selected) != 1
                             or selected[0] not in graph[cursor]):
                _invalid()
            if task.get(rules.DEBATE) and len(graph[cursor]) > 1 and not selected:
                _invalid()
    if groups != expected_groups:
        _invalid()
    result = {**data, 'adventure': legacy_state(state),
            TASKS: {k: v for k, v in tasks.items() if k not in active and not (k == CURRENT and v in active)},
            DONE: {k: v for k, v in done.items() if k not in visited}}
    if chosen:
        result[JOURNAL] = {k: v for k, v in data[JOURNAL].items() if k != 'choice'}
        result[FAVOR] = {k: v for k, v in data[FAVOR].items() if k != 'adventure_branch_tasks'}
    return result


def _eligible(state, tw, idx, *, entry=True):
    base = state.get('base', {})
    level, school = base.get('level'), base.get('school')
    if type(level) is not int or not 1 <= level <= 129 or base.get('rebirth_level', 0):
        return False
    row = tw.get('adventure', idx)
    for spec in (row, tw.get('tasks', row['add_task_no'])):
        low, high = spec.get('player_level', (1, 129))
        if level < max(low, spec.get('open_level', 1)) or entry and level > high:
            return False
        schools = spec.get('school_no') or spec.get('school_limit')
        if entry and schools and school not in schools:
            return False
    return True


def _event(kind, idx, code=OK, **extra):
    return 'adventure_do_event', dict(event=kind, errcode=code, data=dict(idx=idx, **extra))


def _triggered(state, tw, event, scene, xyz, now, rng):
    tree = state.get('adventure', {})
    if tree.get('waiting_adventure') or state.get('attr', {}).get('HP', 1) <= 0:
        return None
    for idx in tw.rows['adventure_trigger'].get(event, {}).get('adventure_list', ()):
        if idx not in _catalog(tw)[0] or not _eligible(state, tw, idx):
            continue
        row = tw.get('adventure', idx)
        if tw.get('tasks', row['add_task_no']).get('in_space_no', scene) != scene:
            continue
        group = row['group']
        if (event not in _source(tw, idx, row) or idx in tree.get('happened', {})
                or group in tree.get('group_happened', {})):
            continue
        if row.get('connect_npc_no'):
            npc = int(event.removeprefix('chat_npc_'))
            points = story_engine.npc_points(tw, scene, npc)
            if not any(math.dist(xyz, point) <= rules.NPC_RADIUS for point in points):
                continue
        if rng.random() >= row['percentage']:
            return None
        owner = state.setdefault('adventure', {})
        expiry = now + legacy.EXPIRE_SECONDS
        owner.setdefault('happened', {})[idx] = 1
        owner.setdefault('group_happened', {})[group] = 1
        owner.setdefault('waiting_adventure', {})[idx] = expiry
        return _event(HAPPENED, idx, expire_ts=expiry)
    return None


def _traps(tw, scene):
    def build():
        found = []
        for row in tw.rows.get(f'spaces.s{scene}.trap', {}).values():
            if not row.get('news_no') or not row.get('is_loaded') or not position(row.get('position')):
                continue
            event = f"notify_trap_{row['news_no']}"
            if any(idx in _catalog(tw)[0] for idx in tw.rows['adventure_trigger'].get(event, {}).get('adventure_list', ())):
                found.append(row)
        return found
    return story_engine._cached(tw, 'p9_adventure_traps', scene, build)


def _inside(trap, xyz):
    x, y, z = trap['position']
    return (abs(y - xyz[1]) <= trap['height']
            and math.hypot(x - xyz[0], z - xyz[2]) <= trap['radius'])


def observe(state, tw, scene, xyz, now, *, actor_no=None, rng=None):
    if not position(xyz):
        return None
    rng = rng or SystemRandom()
    if actor_no is not None:
        return _triggered(state, tw, f'chat_npc_{actor_no}', scene, xyz, now, rng)
    trap = next((r for r in _traps(tw, scene) if _inside(r, xyz)), None)
    previous = state.get(JOURNAL, {}).get('trap')
    if trap is None:
        if previous:
            state[JOURNAL].pop('trap', None)
        return None
    if previous == trap['news_no']:
        return None
    state.setdefault(JOURNAL, {})['trap'] = trap['news_no']
    return _triggered(state, tw, f"notify_trap_{trap['news_no']}", scene, xyz, now, rng)


def confirm(state, tw, idx, opt, now):
    if (type(idx) is not int or idx not in _catalog(tw)[0]
            or type(opt) is not int or opt not in (0, 1)):
        return None
    owner = state.get('adventure', {})
    pending = owner.get('waiting_adventure', {})
    if idx not in pending:
        return None
    row, expires = tw.get('adventure', idx), pending[idx]
    first = row['add_task_no']
    code = EXPIRED if expires <= now else OK
    if opt and code == OK and (not _eligible(state, tw, idx) or state.get('attr', {}).get('HP', 1) <= 0
            or first in state[DONE] or any(r['No'] == first for _, r in chapter.instances(state[TASKS]))):
        code = CANNOT_FETCH
    del pending[idx]
    if code != OK or not opt:
        owner['happened'].pop(idx, None)
        owner['group_happened'].pop(row['group'], None)
    else:
        for key in ('first_trig_time', 'last_trig_time'):
            owner.setdefault(key, {})[idx] = expires - legacy.EXPIRE_SECONDS
        owner.setdefault('finished', {})[idx] = 1
        chapter._start(state[TASKS], first)
    for key in tuple(owner):
        if not owner[key]:
            del owner[key]
    return _event(CONFIRM, idx, code)


def _goals(tw, row):
    goals = tuple(rules.requirements(tw, row))
    if not goals and tw.rows['finish_task_dialogs'].get(row['no'], {}).get('type') == 2:
        return (rules.DIALOG,)
    return goals


def _near(tw, row, goal, scene, xyz):
    if not position(xyz):
        return False
    if goal == rules.CUTSCENE:
        location = rules.DESTINATION if row.get('target_position') else rules.DIALOG
        return _near(tw, row, location, scene, xyz)
    if goal == rules.NORMAL_Q:
        return _near(tw, row, rules.DIALOG, scene, xyz)
    if goal == rules.DEBATE and not row.get('ques_npc_no'):
        for previous in row.get('pre_task', ()):
            source = tw.get('tasks', previous)
            if source.get('finish_npc_no') and source.get('task_npc_world') == scene:
                return _near(tw, source, rules.DIALOG, scene, xyz)
        return False
    if goal == rules.DIALOG and not row.get('finish_npc_no'):
        news = tw.get('adventure', row['adventure_task_group'])['enter_trap_news_no']
        return any(r['news_no'] == news and _inside(r, xyz) for r in _traps(tw, scene))
    if goal == rules.DIALOG and not story_engine.npc_points(tw, scene, row.get('finish_npc_no')):
        # 14865/14866 are alternate reward talks following 14864 in the same
        # encounter. Neither hand-in NPC has a permanent Jiangnan map point.
        # SERVER_DRAFT_POLICY: require the preceding debate NPC's actual radius.
        if row.get('task_npc_world') != scene:
            return False
        for previous in row.get('pre_task', ()):
            entry = tw.get('tasks', previous)
            if entry.get('ques_argue_no') and entry.get('ques_npc_spaceno') == scene:
                return any(math.dist(xyz, pos) <= rules.NPC_RADIUS
                           for pos in story_engine.npc_points(tw, scene, entry['ques_npc_no']))
        return False
    return story_engine.in_range_generic(tw, row, goal, scene, xyz)


def _award(state, tw, row, cap):
    base = state['base']
    gold, silver, exp = (row.get(name, 0) for name in ('gold', 'silver', 'exp'))
    if row.get('reward_stuffs_no'):
        day_play.grant(state, tw, dict(zip(row['reward_stuffs_no'], row['reward_stuffs_num'], strict=True)),
                       bound=True)
    if no := row.get('reward_table_no'):
        roll = p8_achieve_book.roll_reward(tw, no, base['level'])
        if roll.gaps:
            raise FieldError(('adventure',), 'unavailable_reward')
        if roll.items:
            day_play.grant(state, tw, dict(roll.items), bound=True)
        gold += roll.gold
        silver += roll.silver
        exp += roll.exp
    if exp:
        level_cap.grant_exp_capped(tw, base, exp, min(cap or 129, 129))
    if gold:
        base['gold'] = base.get('gold', 0) + gold
    if silver:
        base['silver'] = base.get('silver', 0) + silver


def progress(state, tw, scene, xyz, name, tid, task_nos=None, *extra, cap=None):
    """Mutate a detached transaction only. Invalid requests never debit or select."""
    entry = state[TASKS].get(tid)
    if (not entry or entry.get('ID') != tid or entry.get('state') != chapter.DOING
            or not owns(tw, entry['No']) or entry['No'] in state[DONE]):
        return None
    number = entry['No']
    if number in guide.CHAIN:
        return guide.progress(state, tw, scene, xyz, name, tid, cap)
    row = tw.get('tasks', number)
    idx = _catalog(tw)[1][number]
    tree = state.get('adventure', {})
    if (not tree.get('finished', {}).get(idx) or idx in tree.get('finally_finished', {})
            or not _eligible(state, tw, idx, entry=False)
            or state['base']['level'] < row.get('open_level', 1)
            or state.get('attr', {}).get('HP', 1) <= 0):
        return None
    goals = _goals(tw, row)
    pending = [key for key in goals if not entry.get(key)]
    targets = _catalog(tw)[0][idx][number]
    if name != 'finish_task':
        key = rules.REQUESTS.get(name)
        if key not in pending or not _near(tw, row, key, scene, xyz):
            return None
        if key == rules.DEBATE:
            if (type(task_nos) not in (list, tuple) or len(extra) != 2
                    or type(extra[1]) not in (list, tuple)
                    or len(task_nos) > 1 or len(extra[1]) > 1):
                return None
            ok, branch = story_engine.debate_choice(tw, row['ques_argue_no'], task_nos, extra[1])
            if not ok or (len(targets) > 1 and not branch) or set(branch) - targets:
                return None
            entry[rules.AFTER_TASKS] = branch
        elif key == rules.NORMAL_Q:
            if not chapter.valid_answer_percent(task_nos):
                return None
            correct = row['ques_num'] * task_nos
            if not math.isclose(correct, round(correct), abs_tol=1e-6):
                return None
        entry[key] = 1 if key in (rules.EVENT, rules.NORMAL_Q) else True
        return chapter.MODIFY, (key,), None
    if pending or not goals or not all(_near(tw, row, key, scene, xyz) for key in goals):
        return None
    chosen = entry.get(rules.AFTER_TASKS, [])
    if chosen:
        if len(chosen) != 1 or chosen[0] not in targets:
            return None
        target = chosen[0]
    elif len(targets) > 1:
        return None
    else:
        target = next(iter(targets), None)
    if target and (target in state[DONE] or state['base']['level'] < tw.get('tasks', target).get('open_level', 1)):
        return None
    _award(state, tw, row, cap)
    if len(targets) > 1:
        state.setdefault(JOURNAL, {}).setdefault('choice', {})[number] = target
        state.setdefault(FAVOR, {}).setdefault('adventure_branch_tasks', {}).setdefault(idx, []).append(target)
    tasks = state[TASKS]
    old_track = tasks.get(CURRENT)
    del tasks[tid]
    state[DONE][number] = True
    if target:
        chapter._start(tasks, target)
        if old_track in tasks:
            tasks[CURRENT] = old_track
        return chapter.DELETE, (), None
    if old_track == tid:
        tasks.pop(CURRENT, None)
    tree.setdefault('finally_finished', {})[idx] = 1
    return chapter.DELETE, (), _event(FINAL, idx)


def _ready(world, player):
    return (not player.pending and world.players.get(player.actor.guid) is player
            and player.session.state == 'IN_GAME' and not player.air.active and not player.combat.dead)


async def _observe_locked(world, player, actor_no=None):
    if actor_no is not None and not any(
            idx in _catalog(world.tw)[0] for idx in world.tw.rows['adventure_trigger'].get(
                f'chat_npc_{actor_no}', {}).get('adventure_list', ())):
        return
    if not _ready(world, player):
        return
    props, body = player.actor.properties, player.actor.body
    scene, xyz = body.spaceno, body.position
    if actor_no is None:
        previous = props.snapshot_root(JOURNAL, View.STORE).get('trap') if props.has_root(JOURNAL) else None
        hit = next((r['news_no'] for r in _traps(world.tw, scene) if _inside(r, xyz)), None)
        if previous == hit:
            return
    draft = props.snapshot(View.STORE)
    draft['base']['school'] = props.snapshot_root('base', View.OWNER)['school']
    response = observe(draft, world.tw, scene, xyz, int(time.time()), actor_no=actor_no)
    if not response and actor_no is not None:
        return

    def save(state):
        for key in (JOURNAL, 'adventure'):
            if key in draft:
                state[key] = draft[key]
        return b'adventure.observe'

    receipt = await world.change_locked(player, uuid4().hex, save)
    async with movement_delivery(player.session):
        await world.flush_owner(player)
        if response:
            await player.session.reply(*response)
    await world.app.db.delivered(receipt)


async def chat_locked(world, player, actor):
    """Called only after imp_npc_dialog matched a valid begin/end for the same NPC."""
    return await _observe_locked(world, player, actor.template)


async def local_chat_locked(world, player, name, row):
    """Pair client-loaded actors by ID and independently check the real spawn at each end."""
    from .p9_jianghu import Observed
    from .p9_jianghu_favor import _local
    number = row['npc_no']
    candidates = world.tw.rows['adventure_trigger'].get(f'chat_npc_{number}', {}).get('adventure_list', ())
    if not candidates or not any(n in _catalog(world.tw)[0] for n in candidates):
        return False
    body, view = player.actor.body, player.view
    key = (body.spaceno, number, row['npc_id'])
    if (not _ready(world, player) or not _local(world.tw, Observed(body.spaceno, body.position, 0, b''), number)
            or view.dialog_npc is not None):
        view.jianghu_dialog = None
        return False
    if name == 'chat_with_npc_begin':
        view.jianghu_dialog = key
        return True
    pending = getattr(view, 'jianghu_dialog', None)
    view.jianghu_dialog = None
    if name != 'chat_with_npc_end' or pending != key:
        return False
    await _observe_locked(world, player, number)
    return True


def _team_encounter(world, player):
    """TW adventure 377–380 and adventure_trigger.notify_trap_*.

    SERVER_DRAFT_POLICY: one roll per group entry on the leader's accepted
    movement or that of the second partner. Only unanimous votes issue tasks.
    """
    pid = player.actor.entity.wire_id
    team = world.teams.by_member.get(pid)
    if not team or len(team.profiles) != 2:
        return
    leader = world.teams.active(team.leader)
    if leader is None:
        return
    from . import b3_jianghu_story as story
    tw, scene = world.tw, player.actor.body.spaceno

    def build():
        result = []
        for point in tw.rows.get(f'spaces.s{scene}.trap', {}).values():
            news = point.get('news_no')
            if not news or point.get('is_loaded') != 1 or not position(point.get('position')):
                continue
            rule = tw.rows['adventure_trigger'].get(f'notify_trap_{news}', {})
            for idx in rule.get('adventure_list', ()):
                row = tw.rows['adventure'].get(idx, {})
                if (row.get('team_requirement') == 1 and row.get('enter_trap_news_no') == news
                        and row.get('min_num') == 2 and row.get('percentage')):
                    result.append((point, row))
        return result

    points = story_engine._cached(tw, 'b3_team_encounters', scene, build)
    partners = [world.teams.active(uid) for uid in team.profiles]
    hit = next((row for point, row in points if row['id'] in TEAM_IDS and all(
        p and p.actor.body.spaceno == scene and p.space_id == leader.space_id
        and _inside(point, p.actor.body.position) for p in partners)), None)
    if hit is None:
        leader.b3_story.pop('trap', None)
        return
    key = (team.tid, scene, hit['id'], tuple(team.profiles))
    if leader.b3_story.get('trap') == key:
        return
    leader.b3_story['trap'] = key
    if len(partners) != hit['min_num']:
        return
    for field, attr in (('shape_limit', 'body_type'), ('school_limit', 'school')):
        if field in hit and sorted(hit[field]) != sorted(getattr(p.actor.body, attr) for p in partners):
            return
    if any(not _ready(world, p) or p.combat.in_battle for p in partners):
        return
    if SystemRandom().random() < hit['percentage']:
        try:
            story.begin_vote(world, leader, hit['id'])
        except story.Rejected:
            # Another vote, a stale partner, distance or a prior completion.
            return


async def movement_locked(world, player):
    if not _ready(world, player):
        return
    from .p9_jianghu_world import notify_regions_locked
    await notify_regions_locked(world, player)
    if getattr(world, 'teams', None) is not None:
        _team_encounter(world, player)
    pending = getattr(player.view, 'jianghu_dialog', None)
    if pending:
        body = player.actor.body
        if pending[0] != body.spaceno or not any(math.dist(body.position, pt) <= rules.NPC_RADIUS
                for pt in story_engine.npc_points(world.tw, body.spaceno, pending[1])):
            player.view.jianghu_dialog = None
    return await _observe_locked(world, player)


async def finish_locked(world, player, idx):
    if type(idx) is not int or idx not in _catalog(world.tw)[0] or not _ready(world, player):
        return 'invalid_adventure'
    state = player.actor.properties.snapshot(View.STORE)
    story_view(state, world.tw)
    final = state.get('adventure', {}).get('finally_finished', {}).get(idx) == 1
    async with movement_delivery(player.session):
        await player.session.reply(*_event(FINAL, idx, OK if final else UNFINISHED))
    return None if final else 'unfinished_adventure'


async def confirm_locked(world, player, idx, opt=1):
    if type(idx) is not int or idx not in _catalog(world.tw)[0] or not _ready(world, player):
        return 'invalid_confirmation'
    props = player.actor.properties
    draft = props.snapshot(View.STORE)
    draft['base']['school'] = props.snapshot_root('base', View.OWNER)['school']
    message = confirm(draft, world.tw, idx, opt, int(time.time()))
    if not message:
        return 'not_waiting'
    accepted = opt and message[1]['errcode'] == OK

    def save(state):
        state['adventure'] = draft['adventure']
        if accepted:
            tid = draft[TASKS][CURRENT]
            state[TASKS][tid] = draft[TASKS][tid]
            state[TASKS][CURRENT] = tid
        return b'adventure.confirm'

    receipt = await world.change_locked(player, uuid4().hex, save)
    if accepted:
        tid = draft[TASKS][CURRENT]
        await chapter.notify_locked(world, player, receipt, tid, draft[TASKS][tid]['No'], chapter.INSERT)
    async with movement_delivery(player.session):
        if not accepted:
            await world.flush_owner(player)
        await player.session.reply(*message)
    if not accepted:
        await world.app.db.delivered(receipt)


async def expire_locked(world, player):
    for idx, until in legacy.status(player).get('waiting_adventure', {}).items():
        if idx != legacy.IDX and time.time() >= until:
            await confirm_locked(world, player, idx, 0)


async def request_locked(world, player, name, tid, item, stuffs=None, *extra):
    if not _ready(world, player):
        return 'task_conditions'
    props, body = player.actor.properties, player.actor.body
    draft = props.snapshot(View.STORE)
    draft['base']['school'] = props.snapshot_root('base', View.OWNER)['school']
    if props.has_root('attr'):
        draft['attr'] = props.snapshot_root('attr', View.OWNER)
    if draft[TASKS].get(tid, {}).get('No') != item.get('No'):
        return 'no_owner_task'
    before = set(draft[TASKS])

    def save(state):
        # Apply only the owned instance, preserving unrelated transient
        # objective counts, appearance and other live-only state.
        tasks = state[TASKS]
        if tid in draft[TASKS]:
            tasks[tid].update(draft[TASKS][tid])
        else:
            del tasks[tid]
            for key in draft[TASKS].keys() - before:
                tasks[key] = draft[TASKS][key]
            if CURRENT in draft[TASKS]:
                tasks[CURRENT] = draft[TASKS][CURRENT]
            else:
                tasks.pop(CURRENT, None)
            state[DONE][item['No']] = True
            apply_stacks(state, draft)
            for key in ('adventure', JOURNAL, FAVOR):
                if key in draft:
                    state[key] = draft[key]
            for key in ('level', 'exp', 'gold', 'silver'):
                if key in draft['base']:
                    state['base'][key] = draft['base'][key]
        return b'adventure.progress'

    key = 'chapter.finish_task.' + tid if name == 'finish_task' else uuid4().hex
    try:
        story_view(draft, world.tw)
        result = progress(draft, world.tw, body.spaceno, body.position, name, tid, stuffs, *extra,
                          cap=level_cap.realm_cap(world.tw, world.app.config))
        if not result:
            return await chapter._failure(player.session, name, tid, item['No'], chapter.STATE_ERROR)
        receipt = await world.change_locked(player, key, save)
    except (FieldError, day_play.Unsupported, TableError) as exc:
        code = 119 if getattr(exc, 'reason', '') in ('bag_full', 'over_limit') else chapter.STATE_ERROR
        return await chapter._failure(player.session, name, tid, item['No'], code)
    event, fields, final = result
    await chapter.notify_locked(world, player, receipt, tid, item['No'], event, client=True, keys=fields)
    if final:
        async with movement_delivery(player.session):
            await player.session.reply(*final)
