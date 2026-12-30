"""TW 63.1.1.79 late chapter transitions, shared by task settlement and login.

chapter_task_end_no is keyed by task_finish, not id. tasks.task_type=1 for
chapters 8..13, 2 for 57..59, 7 for branch_task_data encounters. Use actual
pre_task / pre_task_num (notably six branches for 88460) and debate_idx
type_1 choices. The six role cursors and the unlock tasks come from the
fenxi_role_play_order, fenxi_chapter_unlock_system and fenxi_tasks tables.
See fenxi_task_service.py:_task_event_back and chapter_rules for wire events
and objectives. No client code runs here. server-only draft.
"""
from collections import defaultdict
import math
from uuid import uuid4

from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.schema import View
from . import chapter_rules as rules, fenxi, p9_branch_quest as yiwen, story_engine, task_materials
from .tables import positive, position

MAIN = range(8, 14)
EXTRA = (57, 58, 59)
TASKS = 'tasks_data'
DONE = 'tasks_finish_map'
CURRENT = 'current_task_id'
# SERVER_DRAFT_POLICY: preserve the client's original (unshuffled) option
# index server-side to reconstruct mutually exclusive endings on resume.
CHOICES = 'p9_debate_choices'
HISTORY_SCHOOLS = 'p9_story_schools'
PAID_TASKS = 'p9_previous_awards'
METADATA = frozenset((CURRENT, CHOICES, yiwen.REWARDS))
POETRY, TOKEN = 'finish_answer_poetry', 'finish_task_token'
ACCESS, PHOTO = 'finish_task_access_interface', 'finish_task_photo'
INTERACT, PARTNER = 'finish_interact_npc', 'finish_avatar_interactive'
FASHION, MOTION = 'finish_task_fashion', 'finish_player_type'

# task_service.py:637/649/1074/1085/1529/1540/1797/1808. Each takes only
# task.ID, including the doubled "task" in the photo call. avatar/tasks.py
# stores each flag in the task instance, except for the integer photo count.
EXTRA_REQUESTS = {
    'task_try_finish_task_fashion': FASHION, 'task_try_finish_player_type': MOTION,
    'task_finish_avatar_interactive': PARTNER, 'rpc_task_finish_interact_npc': INTERACT,
    'finish_task_access_interface': ACCESS, 'finish_task_poetry': POETRY,
    'finish_task_token': TOKEN, 'finish_task_task_photo': PHOTO,
}


def extra_requirements(row):
    """task_checker.py:90/230/320/327 and state_open_ui.py:23/64/89.

    The UI may be a single name, or a list (88376..88380 have only the
    list). go_to_button by itself is navigation, not an objective.
    """
    if row.get('access_interface_needed') or row.get('access_interface_needed_random'):
        yield ACCESS
    if row.get('need_songshi'):
        yield POETRY
    if row.get('token_num'):
        yield TOKEN
    if row.get('photo_num'):
        yield PHOTO
    if row.get('interact_npc_no'):
        yield INTERACT
    if row.get('ptp_relationship') and row.get('ptp_action_name'):
        yield PARTNER
    if row.get('task_fashion'):
        yield FASHION
    if row.get('player_type'):
        yield MOTION


def objective_state(props, row):
    """Keep hidden branch answers and the real instance completion map."""
    roots = ['base', TASKS, DONE]
    if row.get('chapter_no') == fenxi.FENXI_CHAPTER:
        roots.append(fenxi.ROOT)
    if row.get('instance_id'):
        roots.append('instance_data')
    # base.school is supplied by character creation (ALL_CLIENT, not KEEP).
    return {key: props.snapshot_root(key, View.OWNER if key == 'base' else View.STORE)
            for key in roots if props.has_root(key)}


def _near_npc(tw, row, body, npc):
    if not npc or not position(body.position):
        return False
    if npc == row.get('event_npc_no'):
        return rules.in_range(tw, row, rules.EVENT, body.spaceno, body.position)
    if body.spaceno not in (row.get('parallel_universes'), row.get('task_npc_world')):
        return False
    # All TW main token and poetry NPCs have static positions. Never treat
    # being anywhere on the map as sufficient proof of a paid interaction.
    return any(math.dist(body.position, p) <= rules.NPC_RADIUS
               for p in story_engine.npc_points(tw, body.spaceno, npc))


def _photo_ok(tw, row, item, body):
    # screenshot_service.py:627, main_player.py:792 use 3D distance at
    # shutter time. state_take_photo.py:26 also checks the NPC on approach.
    point, radius = row.get('photo_nav_position'), row.get('photo_area')
    if (body.spaceno != row.get('photo_nav_space') or not position(point)
            or not position(body.position) or not radius or math.dist(point, body.position) > radius):
        return False
    return (not row.get('event_npc_no') or item.get(rules.EVENT) == 1
            or _near_npc(tw, row, body, row['event_npc_no']))


def _partner_ok(world, player, row):
    """TaskManager.get_interact_player_pid:1501, state_interact_player.py.

    SERVER_DRAFT_POLICY: require a live, reciprocal mentor link and the
    same team for relation_team rows. The UI never sends a partner ID.
    """
    props = player.actor.properties
    if not props.has_root('mentor') or not getattr(world, 'teams', None):
        return False
    mentor = props.snapshot_root('mentor', View.OWNER)
    kind = row['ptp_relationship']
    target = {1: mentor.get('new_master') or mentor.get('my_master'),
              2: mentor.get('new_student'), 3: mentor.get('outing_student')}.get(kind)
    pid = player.session.entity.wire_id
    team = world.teams.by_member.get(pid)
    if (not target or target == pid or row.get('relation_team') and (
            not team or world.teams.by_member.get(target) is not team)):
        return False
    partner = world.teams.active(target)
    if (not partner or partner is player or partner.pending
            or not partner.actor.properties.has_root('mentor')
            or partner.actor.properties.snapshot_root('attr', View.OWNER)['HP'] <= 0):
        return False
    other = partner.actor.properties.snapshot_root('mentor', View.OWNER)
    master, student, mwire, swire = ((other, mentor, target, pid) if kind == 1
                                      else (mentor, other, pid, target))
    a, b = player.actor.body, partner.actor.body
    return (master.get('my_students', {}).get(swire) == 0 and student.get('my_master') == mwire
            and a.spaceno == b.spaceno and position(a.position) and position(b.position)
            and math.dist(a.position, b.position) <= row.get('ptp_distance', 2))


def _wears_suit(tw, props, row):
    # TaskManager.check_task_has_required_suit:1544 checks all five named
    # parts of any one suit ("omament" is the client's actual spelling).
    # TW index20#0 has no task_fashion or player_type rows. Do not infer
    # parts from the unrelated equip_suits or equip_view_suits tables.
    if not props.has_root('equip_views'):
        return False
    worn = props.snapshot_root('equip_views', View.OWNER).get('dress_views', {})
    for suit in row['task_fashion']:
        info = tw.rows.get('equip_suit_table', {}).get(suit, {})
        parts = {info[k] for k in ('head', 'top', 'omament', 'mount', 'effects') if info.get(k)}
        if parts and parts <= worn.keys():
            return True
    return False


async def submit_objective_locked(world, player, name, tid, item):
    """Validate the server-owned row under the character lock, before one edit.

    state_songshi.py:32/83 and state_token.py:32/53/63/86 select the
    give-task NPC or the finish NPC. Poetry answers and the UI page value
    are checked by the client only. Neither is a field in the wire request.
    """
    from . import chapter
    props, body, tw = player.actor.properties, player.actor.body, world.tw
    if (not tid or not item or item.get('ID') != tid or item.get('state') != chapter.DOING
            or not INSTANCE_ID.fullmatch(tid) or player.pending or player.air.active
            or props.snapshot_root('attr', View.OWNER)['HP'] <= 0):
        return 'no_owner_task'
    number = item['No']
    row, field = tw.get('tasks', number), EXTRA_REQUESTS[name]
    if field not in extra_requirements(row):
        return 'unsupported_request'
    state = objective_state(props, row)
    if (state[TASKS][tid]['No'] != number or request_error(state, tw, number)
            or field != PHOTO and item.get(field)):
        return 'task_conditions'
    cost, value = 0, True
    if field == ACCESS:
        if row.get('parallel_universes') and body.spaceno != row['parallel_universes']:
            return 'wrong_scene'
    elif field == PHOTO:
        value = item.get(field, 0) + 1
        if value > row['photo_num'] or not _photo_ok(tw, row, item, body):
            return 'task_conditions'
    elif field == PARTNER:
        if not _partner_ok(world, player, row):
            return 'task_conditions'
    elif field == FASHION:
        if not _wears_suit(tw, props, row):
            return 'task_conditions'
    elif field == MOTION:
        # TaskService:2000/2019 needs the target's school, body type and
        # emotion. No such TW rows or authenticated target/motion here.
        return 'unverified_task_motion'
    else:
        npc = ((row.get('event_npc_no') or row.get('interact_npc_no')) if field == INTERACT
               else (row.get('give_task_npc_no') or row.get('finish_npc_no')))
        if not _near_npc(tw, row, body, npc):
            return 'task_npc_range'
        if field == TOKEN:
            # tasks[2760/23305].token_num = ((3, 300/10000),).
            # wealth_token_definition[3] is gold. text_msg[203018] shows
            # payment after finish_task_token changes. Never charge again
            # on finish_task or after a dropped callback and reconnect.
            amounts = row['token_num']
            if len(amounts) != 1 or amounts[0][0] != 3:
                return 'unsupported_task_token'
            cost = amounts[0][1]
            if not positive(cost) or state['base'].get('gold', 0) < cost:
                return 'task_token_balance'

    def submit(draft):
        entry = draft[TASKS][tid]
        if (entry['No'] != number or entry['state'] != chapter.DOING
                or entry.get(field) != item.get(field) or draft['base'].get('gold', 0) < cost):
            raise FieldError((TASKS,), 'task_conflict')
        if cost:
            draft['base']['gold'] -= cost
        entry[field] = value
        return field.encode('ascii')

    receipt = await world.change_locked(player, name + '.' + tid + '.' + uuid4().hex, submit)
    await chapter.notify_locked(world, player, receipt, tid, number, chapter.MODIFY,
                                keys=(field,), client=True)


def _index(tw):
    reverse = defaultdict(list)
    late = set()
    for number, row in tw.rows['tasks'].items():
        if ((row.get('chapter_no') in MAIN and row.get('task_type') == 1)
                or (row.get('chapter_no') in EXTRA and row.get('task_type') == 2)):
            late.add(number)
            for parent in row.get('pre_task', ()):
                reverse[parent].append(number)
    return frozenset(late), {n: tuple(sorted(v)) for n, v in reverse.items()}


def index(tw):
    return story_engine._cached(tw, 'p9_chapters', True, lambda: _index(tw))


def is_task(tw, number):
    if not positive(number):
        return False
    row = tw.rows['tasks'].get(number)
    return bool(row and (row.get('task_type') == 2 and row.get('chapter_no') in EXTRA
                         or row.get('task_type') == 7 and number in yiwen.chapters(tw)))


def managed(tw, number):
    return positive(number) and (number in index(tw)[0] or is_task(tw, number))


def active_extra(tw, props, row, tid):
    """Use the same owner, chapter and selected-role gates for spawns and travel."""
    from .chapter import DOING
    if row.get('task_type') != 2 or row.get('chapter_no') not in EXTRA:
        return False
    state = objective_state(props, row)
    task = state[TASKS].get(tid, {})
    return (task.get('ID') == tid and task.get('No') == row['no'] and task.get('state') == DOING
            and not state['base'].get('rebirth_level') and not request_error(state, tw, row['no']))


def story_access(tw, props, row, tid):
    """Recheck role/branch eligibility for an already owned doing task."""
    if not managed(tw, row['no']):
        return True
    if row.get('task_type') == 2:
        return active_extra(tw, props, row, tid)
    return not request_error(objective_state(props, row), tw, row['no'])


def _scored_chapters(tw):
    """Generic chapters with an authored ending meter and its debate source."""
    def build():
        meters = defaultdict(set)
        questions = {}
        for n, row in tw.rows['tasks'].items():
            chapter = row.get('chapter_no')
            if not chapter or chapter in MAIN or not story_engine.is_generic_main(tw, n):
                continue
            if row.get('ending_value'):
                for group in row['ending_value']:
                    meters[chapter].update(int(key) for key, _, _ in group)
            if row.get('ques_argue_no'):
                questions[row['ques_argue_no']] = chapter
        result = set()
        for line in tw.rows['debate'].values():
            chapter = questions.get(line.get('ques_argue_no'))
            if chapter not in meters:
                continue
            for slot in range(1, 5):
                for reward in line.get(f'award_{slot}', ()):
                    changes = tw.rows['rewards'].get(reward, {}).get('ending_value', ())
                    if any(key in meters[chapter] for key, _ in changes):
                        result.add(chapter)
        return frozenset(result)
    return story_engine._cached(tw, 'story.scored_chapters', True, build)


def scored_question(tw, row):
    return (row.get('task_type') == 1 and row.get('ques_argue_no')
            and row.get('chapter_no') in _scored_chapters(tw))


def _question_ids(tw):
    """debate_idx keys point to the debate.id used by the client's _click_data."""
    def build():
        questions = {row['ques_argue_no']: n for n, row in tw.rows['tasks'].items()
                     if scored_question(tw, row)}
        for n in index(tw)[0] | yiwen.chapters(tw).keys():
            question = tw.get('tasks', n).get('ques_argue_no')
            if question:
                questions[question] = n
        return {i: questions[row['ques_argue_no']] for i, row in tw.rows['debate'].items()
                if row.get('ques_argue_no') in questions}
    return story_engine._cached(tw, 'p9_questions', True, build)


def _outcome(tw, number, clicks):
    """DebatePanel._real_select_answer:623, _send_result:699, destroy_object:719.

    Keys are debate.id; values are the original 1-based option, even when
    the panel shuffles the buttons. TW late questions use only types 0 and 1.
    """
    question = tw.get('tasks', number).get('ques_argue_no')
    if (not question or type(clicks) is not dict or not clicks
            or not all(positive(idx) and positive(slot) for idx, slot in clicks.items())):
        return None
    if number == 23307 and len(clicks) == 9:
        # 3163/3164 option 2 ("我还想知道点别的") returns to step 1.
        # _click_data keeps the old branch but overwrites the 3156 answer.
        # The two paths have no award fields. Require the exact detour.
        prior = (3158, 3160, 3162, 3164) if clicks.get(3156) == 1 else (3157, 3159, 3161, 3163)
        if tuple(clicks.get(k) for k in prior) != (1, 1, 1, 2):
            return None
        clicks = {idx: slot for idx, slot in clicks.items() if idx not in prior}
    step = 1
    visited = set()
    while len(visited) < len(clicks):
        row = story_engine._debate_row(tw, question, step)
        if not row or row['id'] in visited:
            return None
        visited.add(row['id'])
        slot = clicks.get(row['id'])
        if not positive(slot) or slot > 4 or not row.get(f'ans_{slot}'):
            return None
        param = story_engine._int_list(row.get(f'param_{slot}'))
        kind = row.get(f'type_{slot}', 0)
        if kind == 0 and len(param) == 1 and param[0] > 0:
            step = param[0]
            continue
        if len(visited) != len(clicks):
            return None
        if kind == 1 and param and all(map(positive, param)):
            return param
        if kind == 0 and param == (-1,):
            return ()
        return None
    return None


def valid_debate(tw, number, task_nos, debate_data, after_nos):
    """TaskService.finish_task_debate:1545 sends two lists and the click map."""
    if (not managed(tw, number) or type(task_nos) not in (list, tuple)
            or type(after_nos) not in (list, tuple) or after_nos
            or any(type(n) is not int for n in task_nos)):
        return False
    question = tw.get('tasks', number).get('ques_argue_no')
    ok, branch = story_engine.debate_choice(tw, question, task_nos, after_nos)
    if not ok:
        return False
    # The late chapter panel supplies _click_data for both kinds of exit.
    # Never infer or skip a score-changing answer from the branch alone.
    return _outcome(tw, number, debate_data) == tuple(branch)


def record_debate(state, tw, number, debate_data):
    """Append only a verified answer trail in the same edit as finish_debate."""
    if (_outcome(tw, number, debate_data) is None
            or not set(debate_data).isdisjoint(state[TASKS].get(CHOICES, {}))):
        raise FieldError((TASKS,), 'debate_branch')
    state[TASKS].setdefault(CHOICES, {}).update(debate_data)


def _ending(tw, row, choices):
    """SERVER_DRAFT_POLICY: sum debate.award_* -> rewards.ending_value.

    The 24 gated rows use one inclusive range each. 'M' denotes a missing
    bound. A legacy save with no answer trail has no recorded score changes.
    """
    conditions = row.get('ending_value')
    if not conditions:
        return True
    ((key, low, high),), = conditions
    score = 0
    for idx, answer in (choices or {}).items():
        question = tw.get('debate', idx)
        for reward in question.get(f'award_{answer}', ()):
            for meter, change in tw.rows['rewards'].get(reward, {}).get('ending_value', ()):
                if meter == int(key):
                    score += change
    return (low == 'M' or score >= int(low)) and (high == 'M' or score <= int(high))


def available_ending(tw, row, done, choices):
    """Do not issue another ending after a legacy save has already taken one."""
    if row.get('chapter_no') not in _scored_chapters(tw):
        return True
    for parent in row.get('pre_task', ()):
        for sibling in tw.get('tasks', parent).get('post_task', ()):
            if sibling in done and tw.get('tasks', sibling).get('ending_value'):
                return False
    return _ending(tw, row, choices)


def _chapter_level(tw, row):
    # Some intermediate rows omit open_level (chapter 9), or specify Lv40
    # within a Lv89 chapter (57). A restored task cannot skip its entry gate.
    def build():
        starts = (tw.rows['tasks'].get(r.get('task_start'), {})
                  for r in tw.rows['chapter_task_end_no'].values())
        return {first['chapter_no']: first.get('open_level', 1) for first in starts
                if first.get('no') in index(tw)[0]}
    bounds = story_engine._cached(tw, 'p9_starts', True, build)
    return max(row.get('open_level', 1), bounds.get(row.get('chapter_no'), 1))


def _open(row, done, school, level, *, tw=None):
    required = _chapter_level(tw, row) if tw else row.get('open_level', 1)
    if (not positive(level) or not positive(school) or required > min(129, level)
            or row['no'] in done
            or row.get('school_no') and school not in row['school_no']):
        return False
    needed = row.get('pre_task', ())
    if needed and len(done.intersection(needed)) < row.get('pre_task_num', 1):
        return False
    previous = row.get('pre_finish_task_list')
    return not previous or not done.isdisjoint(previous)


def _choices(tw, row):
    return {n for branch in story_engine.valid_debate_branches(tw, row.get('ques_argue_no'))
            for n in branch}


def successors(tw, row, done, school, level, chosen=(), *, choices=None):
    """Resolve an explicit debate before considering a reverse edge.

    TW has nonreciprocal forward edges (42088 -> 23217) so post_task is
    authoritative whenever present. A valid chosen edge must also belong to
    this question. Never silently take the other alternative on failure.
    """
    number = row['no']
    done = {n for n in done if done[n] is True} if isinstance(done, dict) else set(done)
    if number not in done or not managed(tw, number):
        return ()
    branches = _choices(tw, row)
    if chosen or branches:
        if (not chosen or any(not positive(n) for n in chosen)
                or tuple(chosen) not in story_engine.valid_debate_branches(tw, row.get('ques_argue_no'))):
            return ()
        edges = chosen
    else:
        edges = row.get('post_task') or index(tw)[1].get(number, ())
    result = []
    for n in edges:
        child = tw.rows['tasks'].get(n)
        if child is None or child.get('task_type') != row.get('task_type'):
            continue
        if row.get('task_type') == 7:
            if not yiwen.chapters(tw).get(n) or yiwen.chapters(tw)[n] != yiwen.chapters(tw).get(number):
                continue
        elif n not in index(tw)[0]:
            continue
        elif row.get('task_type') == 2 and child.get('chapter_no') != row.get('chapter_no'):
            continue
        if _open(child, done, school, level, tw=tw) and _ending(tw, child, choices):
            result.append(n)
    # SERVER_DRAFT_POLICY: keep the main strand tracked alongside the
    # independent instance objective (23412 -> 23414 and 23413/2085).
    if row.get('task_type') == 1:
        result.sort(key=lambda n: bool(tw.get('tasks', n).get('instance_id')))
    return tuple(result)


def main_frontier(tw, done, school, level, choices=None):
    """Resume a late main chain at its frontier, never an unchosen sibling."""
    done = {n for n in done if done[n] is True} if isinstance(done, dict) else set(done)
    rows = tw.rows['tasks']
    last = [n for n in done if n in index(tw)[0] and rows[n]['chapter_no'] in MAIN
            and not rows[n].get('instance_id')]
    if not last:
        # At the chapter 7/8 boundary there is no late task in history yet.
        start = next((r['task_start'] for r in tw.rows['chapter_task_end_no'].values()
                      if rows.get(r.get('task_start'), {}).get('chapter_no') == MAIN.start), None)
        if start and done.intersection(rows[start].get('pre_task', ())):
            return [start] if _open(rows[start], done, school, level, tw=tw) else []
        return None
    options = []
    for n in sorted(last):
        row = rows[n]
        if not done.isdisjoint(row.get('post_task', ())) or not done.isdisjoint(_choices(tw, row)):
            continue
        options.extend(successors(tw, row, done, school, level, choices=choices))
    return [n for n in dict.fromkeys(options) if not rows[n].get('instance_id')]


def instance_objectives(tw, number, done):
    """Both 25272 (2090) and 23413 (2085) have an independent instance_id."""
    return tuple(n for n in index(tw)[1].get(number, ()) if number in done
                 if n not in done and tw.get('tasks', n).get('instance_id'))


def _role_segments(tw):
    """Map tasks between two listed steps to the same role (e.g. 88022/23)."""
    rows = tw.rows['tasks']
    segments = {}
    owners = {}
    for role, config in fenxi.roles(tw).items():
        for part in config['chapter_id_order']:
            order = fenxi.chapters(tw)[part]['chapter_task_order']
            members = set(order)
            for n in order:
                parents = rows[n].get('pre_task', ())
                while (len(parents) == 1 and parents[0] not in members
                       and parents[0] not in fenxi.tasks(tw)
                       and rows[parents[0]].get('chapter_no') == fenxi.FENXI_CHAPTER):
                    members.add(parents[0])
                    parents = rows[parents[0]].get('pre_task', ())
            start = order[0]
            while len(rows[start].get('pre_task', ())) == 1 and rows[start]['pre_task'][0] in members:
                start = rows[start]['pre_task'][0]
            segments[part] = start, frozenset(members)
            for n in members:
                owners[n] = role
    return segments, owners


def role_segments(tw):
    return story_engine._cached(tw, 'p9_roles', True, lambda: _role_segments(tw))


def _role_cursor(tw, npc, done, pending=(), *, trail=None):
    """Walk one role's chosen path. Skipped alternatives are never marked done."""
    segments, _ = role_segments(tw)
    completed = []
    for part in fenxi.roles(tw)[npc]['chapter_id_order']:
        need = fenxi.chapters(tw)[part].get('chapter_unlock_task')
        if need and need not in done:
            return part, 0, completed
        number, members = segments[part]
        seen = set()
        while number in members:
            if number not in done:
                return part, number, completed
            if number in seen:
                raise FieldError((fenxi.ROOT,), 'cyclic_chapter')
            seen.add(number)
            if trail is not None:
                trail.append(number)
            row = tw.get('tasks', number)
            choices = _choices(tw, row)
            if choices:
                # Some choices are successive steps (92143 -> 92144).
                options = choices.intersection(done) or choices.intersection(pending)
                if not options:
                    return part, 0, completed
                number = min(options, key=fenxi.chapters(tw)[part]['chapter_task_order'].index)
            else:
                edges = row.get('post_task') or index(tw)[1].get(number, ())
                number = next((v for v in edges if v in members), 0)
        completed.append(part)
    return completed[-1], 0, completed


def _active(tasks):
    return {item['No']: tid for tid, item in tasks.items()
            if tid not in METADATA}


def refresh_roles(state, tw, *, pending=()):
    """Synchronize the P7 role selector and the actual task instances."""
    root = fenxi.ensure(state, tw)
    done = {n for n, flag in state[DONE].items() if flag is True}
    active = set(_active(state[TASKS])).union(pending)
    events = []
    for npc, line in root['story_bag'].items():
        if line['state'] != fenxi.STATE_UNLOCK:
            continue
        part, number, completed = _role_cursor(tw, npc, done, active)
        for key in completed:
            if key not in line['finished_chapters']:
                events.append(dict(event=fenxi.FENXI_FINISH_CHAPTER, errcode=fenxi.ERR_OK,
                                   finished_chapter=key, finished_npc=npc, npc_id=npc))
        if number and not line['cur_task']:
            need = fenxi.chapters(tw)[part].get('chapter_unlock_task')
            if need:
                events.append(dict(event=fenxi.FENXI_CAN_UNLOCK_STORY, errcode=fenxi.ERR_OK,
                                   unlock_task=need, npc_id=npc, chapter_id=part, cur_task=number))
        line.update(cur_chapter=part, cur_task=number, finished_chapters=completed)
        if len(completed) == len(fenxi.roles(tw)[npc]['chapter_id_order']):
            line['state'] = fenxi.STATE_FINISH
            events.append(dict(event=fenxi.FENXI_FINISH_LINE, errcode=fenxi.ERR_OK,
                               finished_npc=npc, npc_id=npc))
    if events and all(v['state'] == fenxi.STATE_FINISH for v in root['story_bag'].values()):
        events.append(dict(event=fenxi.FENXI_FINISH, errcode=fenxi.ERR_OK))
    return events


def _start(state, tw, number, *, track=True):
    from . import chapter
    tasks = state[TASKS]
    row = tw.get('tasks', number)
    if (not _open(row, {n for n, flag in state[DONE].items() if flag is True},
                  state['base']['school'], state['base']['level'], tw=tw)
            or not _ending(tw, row, tasks.get(CHOICES))):
        return None
    tid = _active(tasks).get(number)
    if tid is not None:
        if track and tasks[tid]['state'] == chapter.DOING:
            tasks[CURRENT] = tid
        return tid
    tracked = tasks.get(CURRENT)
    tid = chapter._start(tasks, number)
    if not track and tracked:
        tasks[CURRENT] = tracked
    chapter._refresh_material_progress(state, tw, tid)
    return tid


def resume_role(state, tw):
    """Select an unlocked line through the existing rpc_fenxi_change_story_line."""
    root = state[fenxi.ROOT]
    line = root['story_bag'].get(root['selected_npc'])
    if not line or line['state'] != fenxi.STATE_UNLOCK:
        return None
    refresh_roles(state, tw)
    number = line['cur_task']
    if not number or role_segments(tw)[1].get(number) != root['selected_npc']:
        return None
    return _start(state, tw, number)


def role_request(state, tw, npc_id, *, unlock=False):
    """Use the real role cursor even when an earlier alternative was skipped.

    P7 allows the panel to select the player line before the Lv89 story
    unlocks. Keep that panel selection but do not create a premature quest.
    """
    if TASKS not in state or DONE not in state:
        apply = fenxi.unlock_story_line if unlock else fenxi.change_story_line
        return apply(state, tw, npc_id)
    root = fenxi.ensure(state, tw)
    role = fenxi.roles(tw).get(npc_id) if positive(npc_id) else None
    line = root['story_bag'].get(npc_id) if role else None
    event = fenxi.FENXI_UNLOCK_STORY if unlock else fenxi.FENXI_CHANGE_LINE

    def rejected(reason):
        return dict(event=event, errcode=reason, npc_id=npc_id)

    if not role or role.get('npc_unlock_task') and state[DONE].get(role['npc_unlock_task']) is not True:
        return rejected(fenxi.ERR_FENXI_NPC_LOCKED)
    if line['state'] == fenxi.STATE_FINISH:
        return rejected(fenxi.ERR_FENXI_NPC_FINISHED)
    if unlock:
        result = fenxi.unlock_story_line(state, tw, npc_id)
        if result['errcode'] == fenxi.ERR_OK:
            refresh_roles(state, tw)
            result['cur_task'] = line['cur_task']
        return result
    if line['state'] != fenxi.STATE_UNLOCK:
        return rejected(fenxi.ERR_FENXI_NPC_LOCKED)
    if root['selected_npc'] == npc_id:
        return rejected(fenxi.ERR_FENXI_SAME_NPC_NO)
    done = {n for n, flag in state[DONE].items() if flag is True}
    _, number, _ = _role_cursor(tw, npc_id, done, _active(state[TASKS]))
    if not number:
        return rejected(fenxi.ERR_FENXI_TASK_LOCKED)
    root['selected_npc'] = npc_id
    refresh_roles(state, tw)
    if state['base']['level'] >= _chapter_level(tw, tw.get('tasks', number)):
        _start(state, tw, number)
    return dict(event=event, errcode=fenxi.ERR_OK, npc_id=npc_id, cur_task=number)


def entries(state, tw):
    """Independent Lv89 starts, gated by the actual chapter table and task rows."""
    starts = {}
    done = {n for n, flag in state[DONE].items() if flag is True}
    active = _active(state[TASKS])
    base = state['base']
    for row in tw.rows['chapter_task_end_no'].values():
        n = row.get('task_start')
        task = tw.rows['tasks'].get(n)
        if (task and task.get('chapter_no') in EXTRA and task.get('task_type') == 2
                and n not in active and row['task_finish'] not in done
                and _open(task, done, base['school'], base['level'], tw=tw)):
            starts[task['chapter_no']] = n
    return starts


def start_available(state, tw):
    """SERVER_DRAFT_POLICY: offer independent side chapters without stealing tracking."""
    from . import chapter
    created = []
    for section, number in sorted(entries(state, tw).items()):
        if section == fenxi.FENXI_CHAPTER:
            # The role panel starts tasks for the chosen NPC. A P7 character
            # may already have selected the player line before reaching Lv89.
            root = fenxi.ensure(state, tw)
            if root['selected_npc'] != fenxi.FENXI_LINE_PLAYER:
                continue
            tid = resume_role(state, tw)
        else:
            tid = chapter._offer(state[TASKS], number)
        if tid:
            created.append((tid, number))
    return created


def _retry(tw, state, row):
    """SERVER_DRAFT_POLICY: a wrong tea-house answer loops back to the table's
    own entry point. Retire the failed attempt without retaining its answer.
    Only restart if every step in the loop is reward-free in the TW tables.
    """
    if row.get('chapter_no') != 59 or len(row.get('post_task', ())) != 1:
        return False
    first, = row['post_task']
    if first not in state[DONE] or len(row.get('pre_task', ())) != 1:
        return False
    question, = row['pre_task']
    reset = (first, question, row['no'])
    if (tw.get('tasks', first).get('post_task') != (question,)
            or row['no'] not in _choices(tw, tw.get('tasks', question))
            or any(n not in state[DONE] or any(tw.get('tasks', n).get(k) for k in (
                'gold', 'silver', 'exp', 'reward_table_no', 'reward_stuffs_no', 'reward_task_stuffs_no'))
                   for n in reset)):
        return False
    for n in reset:
        del state[DONE][n]
    clear_debate(state, tw, question)
    _start(state, tw, first)
    return True


def clear_debate(state, tw, number):
    choices = state[TASKS].get(CHOICES)
    if choices:
        ids = _question_ids(tw)
        for key in tuple(choices):
            if ids.get(key) == number:
                del choices[key]
        if not choices:
            del state[TASKS][CHOICES]


def after_finish(state, tw, number, chosen):
    """Called after the task has been removed and DONE updated in the same write."""
    row = tw.get('tasks', number)
    base = state['base']
    if state[DONE].get(number) is not True:
        raise FieldError((DONE,), 'invalid_history')
    if _retry(tw, state, row):
        return []
    following = successors(tw, row, state[DONE], base['school'], base['level'], chosen,
                           choices=state[TASKS].get(CHOICES))
    if (chosen or _choices(tw, row)) and not following:
        raise FieldError((TASKS,), 'debate_branch')
    if row.get('chapter_no') != fenxi.FENXI_CHAPTER:
        # 88372 has six independent children. 88460 requires six distinct
        # completions, including only one of the 88451 debate alternatives.
        if row.get('task_type') == 1:
            # 25272 has only a pre_task edge. 23413 is also in post_task.
            following = tuple(dict.fromkeys((*following, *instance_objectives(tw, number, state[DONE]))))
        for pos, n in enumerate(following):
            _start(state, tw, n, track=not pos and not tw.get('tasks', n).get('instance_id'))
        return []
    npc = role_segments(tw)[1].get(number)
    root = fenxi.ensure(state, tw)
    line = root['story_bag'].get(npc)
    if (not line or line['state'] != fenxi.STATE_UNLOCK
            or line['cur_task'] != number or root['selected_npc'] != npc):
        raise FieldError((fenxi.ROOT,), 'wrong_role')
    if number in line['finished_tasks']:
        raise FieldError((fenxi.ROOT,), 'invalid_history')
    line['finished_tasks'].append(number)
    events = refresh_roles(state, tw, pending=following)
    for key, other in root['story_bag'].items():
        if (other['state'] == fenxi.STATE_CAN_UNLOCK
                and fenxi.roles(tw)[key].get('npc_unlock_task') == number):
            events.append(dict(event=fenxi.FENXI_CAN_UNLOCK_NPC, errcode=fenxi.ERR_OK,
                               unlock_npc=key, npc_id=key, unlock_task=number))
    if line['cur_task']:
        _start(state, tw, line['cur_task'])
    return events


def _school_anchor(tw, done, number):
    """Follow the actual path backwards. 23327.pre_task skips 23326."""
    def build():
        parents = defaultdict(set)
        for no, record in tw.rows['tasks'].items():
            if record.get('task_type') == 1:
                for child in record.get('post_task', ()):
                    parents[child].add(no)
        return parents
    parents = story_engine._cached(tw, 'p9_story_parents', True, build)
    retired = set()
    row = tw.get('tasks', number)
    while row.get('school_no'):
        source = parents.get(row['no'], set()) & done
        if not source:
            source = set(row.get('pre_task', ())) & done
        if len(source) != 1 or source & retired:
            raise FieldError((TASKS,), 'unverified_school_branch')
        previous, = source
        row = tw.get('tasks', previous)
        if row.get('task_type') != 1 or not story_engine.is_generic_main(tw, previous):
            raise FieldError((TASKS,), 'unverified_school_anchor')
        retired.add(previous)
    return row['no'], retired


def change_school(state, tw, previous, now):
    """school_change_data[1].instruction[0]. Called in the transfer checkpoint.

    Expire school-restricted rings and side objectives. Restart an active
    restricted main quest at the last unrestricted task along its actual path.
    SERVER_DRAFT_POLICY: keep historical school evidence for completed branches,
    and a private ledger of retired rewards. No duplicated EXP, gold or items.
    """
    from . import cycled_tasks
    base, bag, history = state['base'], state[TASKS], state[DONE]
    if base['school'] == previous:
        return
    rows = tw.rows['tasks']
    done = {n for n, flag in history.items() if flag is True}
    schools = base.setdefault(HISTORY_SCHOOLS, {})
    for n in done:
        row = rows.get(n, {})
        if row.get('task_type') == 1 and row.get('school_no'):
            if schools.setdefault(n, previous) not in row['school_no']:
                raise FieldError((DONE,), 'wrong_source_school')
    anchor = None
    for n, tid in _active(bag).items():
        row = rows.get(n, {})
        if not row.get('school_no'):
            continue
        kind = row.get('task_type')
        if kind == 1:
            if anchor:
                raise FieldError((TASKS,), 'ambiguous_school_branch')
            anchor, retired = _school_anchor(tw, done, n)
            for old in retired:
                history.pop(old)
                schools.pop(old, None)
                base.setdefault(PAID_TASKS, {})[old] = True
                clear_debate(state, tw, old)
            clear_debate(state, tw, n)
        elif kind == 3 and tid == str(cycled_tasks.school_loops(tw)[previous]):
            if not cycled_tasks.abandon_task(state, tid):
                raise FieldError((TASKS,), 'cycle_conflict')
        elif kind not in (2, 7):
            continue
        del bag[tid]
        if bag.get(CURRENT) == tid:
            del bag[CURRENT]
    if cycled_tasks.CYCLED in state:
        cycled_tasks.refresh_day(state, tw, now)
    if anchor and _start(state, tw, anchor, track=CURRENT not in bag) is None:
        raise FieldError((TASKS,), 'unavailable_school_anchor')


def missing_reward(tw, row):
    # TW 63.1.1.79 has 47 references but no entry in HD/bin_table/rewards
    # (index9#0), rewards_switch (index156#96), rewards_old or rewards_switch_index.
    reward = row.get('reward_table_no')
    if not positive(reward) or reward in tw.rows['rewards']:
        return None
    # Only a known dangling reference may be omitted. A missing loaded row
    # or a changed reference must fail settlement, not erase an entitlement.
    locked = story_engine.locked_catalog()
    if (reward not in locked.rows['rewards']
            and locked.rows['tasks'].get(row.get('no'), {}).get('reward_table_no') == reward):
        return reward


def reward_row(tw, row):
    """Do not pay the same 51070 at task retirement and again at the Yiwen button."""
    reward = row.get('reward_table_no')
    if not reward:
        return row
    branch = yiwen.chapters(tw).get(row['no'])
    if branch:
        config = tw.get('branch_task_data', branch)
        if row['no'] in config['finish_quest'] and reward == config['reward_id']:
            return {k: v for k, v in row.items() if k != 'reward_table_no'}
    if missing_reward(tw, row):
        return {k: v for k, v in row.items() if k != 'reward_table_no'}
    return row


def award(state, world, row):
    """Called inside the same detached edit as retirement and the next offer."""
    if state['base'].get(PAID_TASKS, {}).get(row['no']):
        return
    rules.award(state, world, reward_row(world.tw, row))
    # Settle the clicked option only on retirement, so cancelling the
    # question before hand-in cannot pay twice. Ending meters are derived
    # from the hidden trail. Only personality awards go through RewardPack.
    if scored_question(world.tw, row):
        ids = _question_ids(world.tw)
        for idx, slot in state[TASKS].get(CHOICES, {}).items():
            if ids.get(idx) != row['no']:
                continue
            line = world.tw.get('debate', idx)
            for key in line.get(f'award_{slot}', ()):
                if world.tw.get('rewards', key).get('zhijie_zengjia_guding_xingge'):
                    rules.award(state, world, dict(task_type=row['task_type'], reward_table_no=key))


def request_error(state, tw, number, *, finish=False):
    """Recheck current actor and prerequisites before *any* objective edit.

    Codes are common/consts/task_const.E_TASK_* (2 level, 4 school, 5 state,
    12 instance, 13 prerequisite, 30 poetry, 31 debate, 36 mismatch, 65 token).
    Hidden state such as after_task_nos must come from the STORE projection.
    """
    row = tw.rows['tasks'].get(number)
    late = managed(tw, number)
    if not row or not late and not any(extra_requirements(row)):
        return task_materials.OK
    base, bag, history = state['base'], state[TASKS], state[DONE]
    done = {n for n, ok in history.items() if ok is True}
    tid = _active(bag).get(number)
    if not tid or number in history or bag[tid].get('ID') != tid:
        return task_materials.STATE
    if base['level'] < _chapter_level(tw, row):
        return task_materials.LEVEL
    if row.get('school_no') and base['school'] not in row['school_no']:
        return task_materials.SCHOOL
    if not _open(row, done, base['school'], base['level'], tw=tw):
        return task_materials.PRE
    if late and not _ending(tw, row, bag.get(CHOICES)):
        return 64  # E_TASK_FETCH_ENDING_VAL
    if late and row.get('chapter_no') == fenxi.FENXI_CHAPTER:
        npc = role_segments(tw)[1].get(number)
        root = state.get(fenxi.ROOT, {})
        line = root.get('story_bag', {}).get(npc, {})
        if (not npc or root.get('selected_npc') != npc or line.get('cur_task') != number
                or line.get('state') != fenxi.STATE_UNLOCK
                or _role_cursor(tw, npc, done, _active(bag))[1] != number):
            return task_materials.MISMATCH
    if late and row.get('task_type') == 7:
        branch = yiwen.chapters(tw)[number]
        if (not yiwen.available(tw, branch, base['level'], history)
                or branch in bag.get(yiwen.REWARDS, {})
                or number not in (yiwen.frontier(tw, branch, history) or ())):
            return task_materials.PRE
    if finish:
        item = bag[tid]
        if row.get('instance_id') and not positive(state.get('instance_data', {}).get(
                'finished_inst_no', {}).get(row['instance_id'])):
            return 12
        for field in extra_requirements(row):
            if field == PHOTO:
                if type(item.get(field)) is not int or item[field] != row['photo_num']:
                    return 89
            elif item.get(field) is not True:
                # common/consts/task_const.py E_TASK_* objective errors.
                return {ACCESS: 35, POETRY: 30, TOKEN: 65, INTERACT: 96,
                        PARTNER: 78, FASHION: 79, MOTION: 81}[field]
        if late and row.get('ques_argue_no'):
            ids = _question_ids(tw)
            clicks = {i: k for i, k in bag.get(CHOICES, {}).items() if ids.get(i) == number}
            if (item.get(rules.DEBATE) is not True or rules.AFTER_TASKS not in item
                    or _outcome(tw, number, clicks) != tuple(item[rules.AFTER_TASKS])):
                return rules.REQUIRED[rules.DEBATE]
    return task_materials.OK


def _validate_role_paths(data, tw, done, active):
    """Reject abandoned alternatives and jumps, including cross-role skips."""
    _, actors = role_segments(tw)
    root = data.get(fenxi.ROOT, {})
    bag = root.get('story_bag', {})
    selected = root.get('selected_npc', 0)
    tracked = data[TASKS].get(data[TASKS].get(CURRENT), {})
    tracked_role = actors.get(tracked.get('No'))
    if (set(bag) != set(fenxi.roles(tw)) or type(selected) is not int
            or selected and selected not in bag or tracked_role and selected != tracked_role):
        raise FieldError((fenxi.ROOT,), 'wrong_role')
    for npc, role in fenxi.roles(tw).items():
        history = {n for n in done if actors.get(n) == npc}
        current = {n for n in active if actors.get(n) == npc}
        line = bag[npc]
        need = role.get('npc_unlock_task')
        if (line.get('npc_no') != npc or history != set(line.get('finished_tasks', ()))
                or len(current) > 1 or current and line.get('cur_task') not in current):
            raise FieldError((fenxi.ROOT,), 'invalid_history')
        if line.get('state') in (fenxi.STATE_LOCK, fenxi.STATE_CAN_UNLOCK):
            if (history or current or selected == npc or line.get('cur_task')
                    or line.get('finished_chapters') or line.get('cur_chapter')
                    or (line['state'] == fenxi.STATE_LOCK) != bool(need and need not in done)):
                raise FieldError((fenxi.ROOT,), 'invalid_history')
            continue
        trail = []
        part, task, complete = _role_cursor(tw, npc, done, active, trail=trail)
        finished = len(complete) == len(role['chapter_id_order'])
        if (need and need not in done or trail != line.get('finished_tasks')
                or line.get('state') != (fenxi.STATE_FINISH if finished else fenxi.STATE_UNLOCK)):
            raise FieldError((fenxi.ROOT,), 'invalid_history')
        if (part != line.get('cur_chapter') or task != line.get('cur_task')
                or complete != line.get('finished_chapters')):
            raise FieldError((fenxi.ROOT,), 'invalid_cursor')


def _validate_choices(tw, bag, history, active):
    """Prove saved question trails belong to the recorded current or past task."""
    answers = bag.get(CHOICES, {})
    if type(answers) is not dict:
        raise FieldError((TASKS,), 'debate_branch')
    trails = defaultdict(dict)
    if answers:
        ids = _question_ids(tw)
        for idx, slot in answers.items():
            if not positive(idx) or idx not in ids:
                raise FieldError((TASKS,), 'debate_branch')
            trails[ids[idx]][idx] = slot
    # The same hidden map stores verified early chapter answers. Legacy
    # branch-only instances have no click trail and remain readable.
    occupied = history | active.keys()
    if trails:
        current = {item['No']: item for tid, item in bag.items() if tid not in METADATA}
        occupied.update(current)
        active = {**active, **{n: item for n, item in current.items() if n in trails}}
    chosen = {}
    for n, trail in trails.items():
        target = _outcome(tw, n, trail)
        if (target is None or n not in occupied
                or n in active and (not active[n].get(rules.DEBATE)
                                    or tuple(active[n].get(rules.AFTER_TASKS, ())) != target)
                or n in history and not set(target) <= occupied):
            raise FieldError((TASKS,), 'debate_branch')
        chosen[n] = target
    # TW 23105 can lead directly to 23107, or via 23106 then 23107.
    # 88138, 92142, 92145 and 92148 also rejoin. Two occupied targets
    # require a completed first step and its actual post_task edge. A
    # recorded direct choice must never authorize the skipped detour.
    for n in occupied & (index(tw)[0] | yiwen.chapters(tw).keys()):
        row = tw.get('tasks', n)
        if not row.get('ques_argue_no'):
            continue
        taken = _choices(tw, row) & occupied
        if taken and n in active:
            raise FieldError((TASKS,), 'debate_branch')
        if len(taken) > 1 and not any(
                first in history and (n not in chosen or first in chosen[n])
                and taken - {first} <= set(tw.get('tasks', first).get('post_task', ()))
                for first in taken):
            raise FieldError((DONE,), 'debate_branch')
    for n, item in active.items():
        row = tw.get('tasks', n)
        if rules.AFTER_TASKS not in item and not item.get(rules.DEBATE):
            continue
        if (n not in trails or item.get(rules.DEBATE) is not True or rules.AFTER_TASKS not in item
                or tuple(item[rules.AFTER_TASKS]) not in
                story_engine.valid_debate_branches(tw, row.get('ques_argue_no'))):
            raise FieldError((TASKS,), 'debate_branch')


def _validate_main(data, tw, actual, active):
    """Check live gates and exclusive branches before legacy graph validation."""
    rows = tw.rows['tasks']
    base = data['base']
    selected = actual | active.keys()
    for n in selected & index(tw)[0]:
        row = rows[n]
        if row['chapter_no'] not in MAIN:
            continue
        if n in active:
            if (not _open(row, actual, base['school'], base['level'], tw=tw)
                    or not _ending(tw, row, data[TASKS].get(CHOICES))):
                raise FieldError((TASKS,), 'invalid_offer')
        elif (_chapter_level(tw, row) > base['level'] or row.get('school_no')
              and base.get(HISTORY_SCHOOLS, {}).get(n, base['school']) not in row['school_no']
              or row.get('pre_finish_task_list')
              and actual.isdisjoint(row['pre_finish_task_list'])):
            raise FieldError((DONE,), 'invalid_history')
        # All parallel main alternatives are exclusive except true instance
        # leaves. This also stops a former school's branch after a school change.
        if len(row.get('post_task', ())) > 1:
            choices = [child for child in row['post_task'] if child in selected
                       and not rows[child].get('instance_id')]
            if len(choices) > 1:
                raise FieldError((DONE,), 'invalid_history')


def story_view(data, tw):
    """Validate late side quests separately; keep legacy prefix verification intact."""
    tasks, history = data[TASKS], data[DONE]
    done = {n for n in history if is_task(tw, n)}
    actual = {n for n, finished in history.items() if finished is True}
    active = {}
    seen = set()
    level = data.get('base', {}).get('level', 1)
    items = {}
    for tid, item in tasks.items():
        if tid in METADATA or not managed(tw, item.get('No')):
            continue
        n = item['No']
        if (type(tid) is not str or not INSTANCE_ID.fullmatch(tid) or item.get('ID') != tid
                or n in history or n in items
                or item.get('state') not in (2, 3)
                or tasks.get(CURRENT) == tid and item.get('state') != 3):
            raise FieldError((TASKS,), 'invalid_offer')
        items[n] = item
        if not is_task(tw, n):
            continue
        row = tw.get('tasks', n)
        rules.validate(tw, item, row)
        active[tid] = n
        seen.add(n)
    _validate_choices(tw, tasks, actual, items)
    _validate_main(data, tw, actual, items)
    root = data.get(fenxi.ROOT, {})
    if (root.get('story_bag') or root.get('selected_npc')
            or any(tw.get('tasks', n).get('chapter_no') == fenxi.FENXI_CHAPTER for n in done | seen)):
        _validate_role_paths(data, tw, done, seen)
    if not done and not active and yiwen.REWARDS not in tasks and CHOICES not in tasks:
        return data
    all_ids = done | seen
    chapters = set()
    for n in all_ids:
        row = tw.get('tasks', n)
        if (n in done and history[n] is not True or level < _chapter_level(tw, row)
                or len(actual.intersection(row.get('pre_task', ()))) <
                row.get('pre_task_num', int(bool(row.get('pre_task'))))):
            raise FieldError((DONE,), 'invalid_history')
        branch = yiwen.chapters(tw).get(n)
        if branch:
            chapters.add(branch)
        if row.get('chapter_no') == fenxi.FENXI_CHAPTER and n not in role_segments(tw)[1]:
            raise FieldError((DONE,), 'invalid_history')
    for branch in chapters:
        pending = yiwen.frontier(tw, branch, history)
        open_tasks = [n for n in seen if yiwen.chapters(tw).get(n) == branch]
        if (not yiwen.available(tw, branch, level, history) or pending is None
                or len(open_tasks) > 1 or open_tasks and open_tasks[0] not in pending):
            raise FieldError((DONE,), 'unavailable_yiwen')
    if type(tasks.get(yiwen.REWARDS, {})) is not dict:
        raise FieldError((TASKS,), 'invalid_yiwen_reward')
    for n, paid in tasks.get(yiwen.REWARDS, {}).items():
        if (paid is not True or not yiwen.available(tw, n, level, actual)
                or not yiwen.ready(tw, n, actual)):
            raise FieldError((TASKS,), 'invalid_yiwen_reward')
    return {**data, DONE: {n: flag for n, flag in history.items() if n not in done},
            TASKS: {tid: v for tid, v in tasks.items() if tid not in (yiwen.REWARDS, CHOICES)
                    and tid not in active and not (tid == CURRENT and v in active)}}
