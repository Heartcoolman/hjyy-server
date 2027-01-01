"""Data-driven TW main story graph, debate branches and generic objective checks.

Every rule reads tw.rows directly (tasks, debate, debate_idx, scene_info,
spaces.s*.npc, spaces.s*.trap, npc_navigate). No synthetic coordinates or IDs.
"""
from collections import deque
from dataclasses import dataclass
from functools import cache
import math

from .tables import TableError, position, positive
from .tw_data import TwData, generation_index as _cached

PROLOGUE_SCENE = 74
PROLOGUE_END = 15250
NPC_RADIUS = 5
TASKS_TABLE = 'tasks'


@cache
def locked_catalog():
    """Unmodified TW reference for strict contracts and callers without a world."""
    return TwData.load()


def linear_route(tw, start, previous=None, *, until=None):
    """Walk reciprocal single edges. A bounded segment must have a real exit."""
    route = []
    number = start
    while True:
        row = tw.get('tasks', number)
        edges = row.get('post_task', ())
        if (not positive(number) or number in route or row.get('no') != number
                or row.get('pre_task', ()) != (() if previous is None else (previous,))
                or type(edges) is not tuple or len(edges) > 1):
            raise TableError('tasks', number, reason='invalid_story_link')
        route.append(number)
        if until is None and not edges:
            return tuple(route)
        if not edges or not positive(edges[0]) or edges[0] in route:
            raise TableError('tasks', number, reason='missing_story_exit')
        if until is not None and until(row):
            if tw.get('tasks', edges[0]).get('pre_task') != (number,):
                raise TableError('tasks', number, reason='invalid_story_exit')
            return tuple(route)
        previous, number = number, edges[0]


def _task(tw, number):
    if type(number) is not int:
        return None
    return tw.rows.get(TASKS_TABLE, {}).get(number)


def _open_level(row):
    value = row.get('open_level')
    return value if positive(value) else 1


def is_prologue_number(tw, number) -> bool:
    """海船 74 上的序章任务由 chapter_rules.route 严格负责。"""
    row = _task(tw, number)
    return bool(row is not None and row.get('task_type') == 1
                and row.get('parallel_universes') == PROLOGUE_SCENE)


def is_generic_main(tw, number) -> bool:
    """task_type == 1 且非海船序章（74）的通用主线任务。"""
    row = _task(tw, number)
    if row is None or row.get('task_type') != 1 or row.get('no', number) != number:
        return False
    if row.get('parallel_universes') == PROLOGUE_SCENE:
        return False
    return True


def _debate_row(tw, ques_argue_no, step):
    idx_row = tw.rows.get('debate_idx', {}).get(f'{ques_argue_no}_{step}')
    if not idx_row:
        return None
    return tw.rows.get('debate', {}).get(idx_row.get('debate_idx'))


def _int_list(param):
    try:
        return tuple(int(str(v)) for v in param)
    except (TypeError, ValueError):
        return ()


def _walk_debate(tw, ques_argue_no):
    """BFS from question 1 following type_0 jumps; collect terminal options.

    Returns (task_branches, choice_afters):
      task_branches: set of tuple[int, ...] task_nos branches (() for '-1' no-branch).
      choice_afters: dict mapping task branch -> set of allowed after_task_nos tuples.
    """
    branches, afters = set(), {}

    def add_branch(task_tuple, after_tuple=()):
        branches.add(task_tuple)
        afters.setdefault(task_tuple, set()).add(after_tuple)
        if after_tuple:
            afters.setdefault(task_tuple, set()).add(())

    queue, seen = deque([1]), set()
    while queue:
        step = queue.popleft()
        if step in seen:
            continue
        seen.add(step)
        row = _debate_row(tw, ques_argue_no, step)
        if not row:
            continue
        for i in (1, 2, 3, 4):
            if not row.get(f'ans_{i}'):
                continue
            kind = row.get(f'type_{i}') or 0
            param = _int_list(row.get(f'param_{i}'))
            if not param:
                continue
            if kind == 0:
                target = param[0]
                if target > 0:
                    queue.append(target)
                elif target == -1:
                    # Client DebatePanel: p < 0 -> _send_result(-1) (debate_data only),
                    # and type_0/p == -1 branch also sets _task_nos = ('-1',).
                    add_branch(())
                # p == -2 only shows a failure tip on the client (no server RPC).
            elif kind == 1:
                add_branch(param if param[0] > 0 else ())
            elif kind in (4, 7):
                afters_tuple = param
                branches.add(())
                afters.setdefault((), set()).add(afters_tuple)
    return branches, afters


def _debate_options(tw, ques_argue_no):
    if not positive(ques_argue_no):
        return set(), {}
    return _cached(tw, 'debate', ques_argue_no, lambda: _walk_debate(tw, ques_argue_no))


def valid_debate_branches(tw, ques_argue_no) -> set[tuple[int, ...]]:
    """所有合法终结分支的 task_nos 元组集合（'-1' 终结规范化为 ()）。"""
    branches, _ = _debate_options(tw, ques_argue_no)
    return set(branches)


def debate_choice(tw, ques_argue_no, task_nos, after_task_nos):
    """Validate a finish_task_debate submission against real debate rows.

    Returns (ok, chosen_next_ids). For a '-1'/no-branch ending, chosen_next_ids
    is [] so settlement falls back to row['post_task'].
    """
    branches, afters = _debate_options(tw, ques_argue_no)
    if not branches:
        return False, []
    t_list = list(task_nos or [])
    a_list = list(after_task_nos or [])
    if any(type(x) is not int and not (type(x) is str and x.lstrip('-').isdigit())
           for x in (*t_list, *a_list)):
        return False, []
    try:
        t_tuple = tuple(int(x) for x in t_list)
        a_tuple = tuple(int(x) for x in a_list)
    except (TypeError, ValueError):
        return False, []
    if t_tuple == (-1,):
        t_tuple = ()
    # Primary candidates keyed by task branch; after_task_nos is an alternative
    # channel used when the option carries type_4/7 rather than type_1.
    if t_tuple in branches and a_tuple in afters.get(t_tuple, {()}):
        if t_tuple and a_tuple:
            return False, []
        return True, list(t_tuple)
    if not t_tuple and a_tuple and a_tuple in afters.get((), set()):
        return True, []
    # Also tolerate a pure task_nos match ignoring stray empty after_task_nos (already covered).
    return False, []


def _school_match(row, school):
    schools = row.get('school_no')
    return not schools or school in schools


def _eligible_node(tw, school, done_set, number, level, level_cap):
    if number in done_set or not is_generic_main(tw, number):
        return False
    row = _task(tw, number)
    if not _school_match(row, school):
        return False
    open_level = _open_level(row)
    if level < open_level:
        return False
    if level_cap is not None and open_level > level_cap:
        return False
    return True


def _sort_main_first(tw, numbers):
    order = {n: i for i, n in enumerate(numbers)}
    def key(n):
        r = _task(tw, n) or {}
        return (r.get('chapter_no') is None, not r.get('post_task'), order[n])
    return sorted(numbers, key=key)


def _main_graph(tw):
    """Precomputed directed indexes over non-prologue task_type==1 rows."""
    return _cached(tw, 'main_graph_v2', True, lambda: _build_main_graph(tw))


def _build_main_graph(tw):
    main_nos = {n for n, r in tw.rows.get(TASKS_TABLE, {}).items()
                if r.get('task_type') == 1 and r.get('parallel_universes') != PROLOGUE_SCENE
                and r.get('no') == n}
    rows = {n: tw.rows[TASKS_TABLE][n] for n in main_nos}
    pre_map = {n: {p for p in (rows[n].get('pre_task') or ()) if p in main_nos} for n in main_nos}
    post_map = {n: {p for p in (rows[n].get('post_task') or ()) if p in main_nos} for n in main_nos}
    children = {n: set(post_map[n]) for n in main_nos}
    insertions = {}
    for n, pres in pre_map.items():
        for p in pres:
            children[p].add(n)
            # pre_task can predate an entire inserted sequence. Keep that
            # edge for validating old history, but never skip or replay the
            # reciprocal post_task path (2754 -> 2818 -> 2819 -> 2755).
            previous, path = p, set()
            while len(post_map[previous]) == 1:
                via, = post_map[previous]
                if via == n:
                    insertions.update(dict.fromkeys(path, n))
                    break
                if via in path or pre_map[via] != {previous}:
                    break
                path.add(via)
                previous = via

    # Forward reachability for branch-descendant sets uses both post_task and
    # pre_task links (some branch roots such as 2460 have no post_task and link
    # to their successors only through pre_task). Merge nodes reachable from
    # several branches appear in every desc set and are never excluded below;
    # nested debate forks carry their own fork_index entries.
    debate_nodes = {n for n in main_nos if positive(rows[n].get('ques_argue_no'))}
    plain_children = children

    # Debate forks: group branch roots that are serially linked by post_task
    # (e.g. 2516 -> 2517) into one chain; only >=2 non-chained groups are mutex.
    post_desc = {}
    for n in main_nos:
        seen = {n}
        queue = [n]
        while queue:
            u = queue.pop()
            for v in post_map[u]:
                if v not in seen:
                    seen.add(v)
                    queue.append(v)
        post_desc[n] = seen

    fork_index = {}
    branch_desc = {}
    member_owners = {}
    detours = set()
    for n in sorted(debate_nodes):
        q = rows[n]['ques_argue_no']
        if q in fork_index:
            continue
        bs = [b for b in sorted(valid_debate_branches(tw, q)) if b]
        if len(bs) < 2:
            continue
        # debate_idx[2815_1] -> debate[374] offers 2816 or 2752 directly.
        # tasks[2752].pre_task_num=1 accepts either predecessor. Once the
        # join is complete, recovery must not reissue the skipped errand.
        single = {b[0] for b in bs if len(b) == 1 and b[0] in main_nos}
        for via in single:
            for join in single & post_map[via]:
                if (n in pre_map[via] and post_map[via] == {join}
                        and {n, via} <= pre_map[join] and rows[join].get('pre_task_num') == 1):
                    detours.add((n, via, join))
        roots = [b[0] for b in bs]
        groups = []
        for r in roots:
            placed = False
            for g in groups:
                if any(r in post_desc[x] or x in post_desc[r] for x in g):
                    if r not in g:
                        g.append(r)
                    placed = True
                    break
            if not placed:
                groups.append([r])
        merged = True
        while merged:
            merged = False
            for i in range(len(groups)):
                for j in range(i + 1, len(groups)):
                    if any(a in post_desc[b] or b in post_desc[a] for a in groups[i] for b in groups[j]):
                        groups[i].extend(groups.pop(j))
                        merged = True
                        break
                if merged:
                    break
        if len(groups) < 2:
            continue

        group_desc = []
        for g in groups:
            # Reachable via plain non-debate links from the first (minimal) root.
            plain = {g[0]}
            queue = [g[0]]
            while queue:
                u = queue.pop()
                for v in plain_children[u]:
                    if v not in plain:
                        plain.add(v)
                        queue.append(v)
            group_desc.append(frozenset(plain))
            for x in g:
                member_owners.setdefault(x, set()).add((q, len(group_desc) - 1))
        fork_index[q] = tuple(g[0] for g in groups), tuple(group_desc)

    forks = {q: None for q in fork_index}
    return dict(main_nos=main_nos, pre_map=pre_map, post_map=post_map, children=children,
                forks=forks, fork_index=fork_index, member_owners=member_owners, branch_desc=branch_desc,
                detours=detours, insertions=insertions)


def _excluded_branches(tw, done_set, graph=None):
    """Branch-exclusive nodes unreachable from an already-taken debate branch."""
    graph = graph or _main_graph(tw)
    done_set = set(done_set)
    excl = {via for start, via, join in graph['detours'] if start in done_set and join in done_set}
    for q, entry in graph['fork_index'].items():
        roots, descs = entry
        taken = [i for i, r in enumerate(roots) if r in done_set]
        if not taken:
            continue
        chosen_plain = frozenset().union(*(descs[i] for i in taken))
        for i in range(len(roots)):
            if i not in taken:
                excl.update(descs[i] - chosen_plain)
    return excl


def guide_parent(tw, row):
    """A qiyu leaf resumes only through its unique reciprocal main parent."""
    parents = row.get('pre_task', ())
    if row.get('complete_qiyu_group') and not row.get('post_task') and len(parents) == 1:
        parent = _task(tw, parents[0])
        if (parent and is_generic_main(tw, parents[0])
                and row['no'] in parent.get('post_task', ())):
            return parent


def completed_school_hub(tw, history):
    """Find the shared public destination after the school introductions.

    TW tasks[6020].pre_task omits the newer schools. Follow the completed
    school's forward edge and require the destination itself to be complete.
    """
    scenes = set()
    for number, finished in history.items():
        if finished is not True or not is_generic_main(tw, number):
            continue
        row = _task(tw, number)
        if not row.get('school_no'):
            continue
        for child in row.get('post_task', ()):
            if history.get(child) is not True or not is_generic_main(tw, child):
                continue
            target = _task(tw, child)
            scene = target.get('target_space')
            if (target.get('auto_fetch_task') and not target.get('school_no')
                    and tw.rows['scene_info'].get(scene, {}).get('space_type') == 0):
                scenes.add(scene)
    if len(scenes) == 1:
        scene, = scenes
        return transfer_target(tw, {}, scene)


def _drop_side_leaves(tw, pool, school, done, level, cap):
    """Prefer a chapter edge. Keep its qiyu guide only while that edge is locked."""
    pool = list(dict.fromkeys(pool))
    leaves = {n for n in pool if _task(tw, n) and _task(tw, n).get('chapter_no') is None
              and not _task(tw, n).get('post_task')}
    parents = {p for n in pool if n not in leaves and _task(tw, n)
               for p in _task(tw, n).get('pre_task', ())}
    for n in leaves:
        row = _task(tw, n)
        parent = guide_parent(tw, row)
        if parent:
            siblings = [m for m in parent['post_task'] if m != n and is_generic_main(tw, m)
                        and parent['no'] in _task(tw, m).get('pre_task', ())
                        and _task(tw, m).get('chapter_no') and _school_match(_task(tw, m), school)]
            if not any(m in done or _eligible_node(tw, school, done, m, level, cap) for m in siblings):
                continue
        if parents.intersection(row.get('pre_task', ())):
            pool.remove(n)
    return _sort_main_first(tw, pool)


def next_candidates(tw, school, done, current_row=None, chosen_next=None, level=1, level_cap=None,
                    *, choices=None) -> list[int]:
    """按 post_task / 门派入口 / debate 已选分支推导可接的通用主线任务列表。"""
    done_set = {n for n, flag in done.items() if flag is True} if isinstance(done, dict) else set(done or ())
    result = []

    def push(seq):
        for n in _drop_side_leaves(tw, seq or (), school, done_set, level, level_cap):
            if n not in result and _eligible_node(tw, school, done_set, n, level, level_cap):
                row = _task(tw, n)
                if row.get('ending_value'):
                    from . import tasks
                    if not tasks.available_ending(tw, row, done_set, choices):
                        continue
                result.append(n)

    if chosen_next:
        seq = (chosen_next,) if type(chosen_next) is int else tuple(chosen_next)
        push(seq)
        return result

    if current_row is not None:
        parent = guide_parent(tw, current_row)
        if parent and {parent['no'], current_row['no']} <= done_set:
            push(n for n in parent['post_task'] if parent['no'] in (_task(tw, n) or {}).get('pre_task', ()))
        else:
            push(current_row.get('post_task'))
        return result

    if PROLOGUE_END not in done_set:
        return result

    graph = _main_graph(tw)
    children = graph['children']
    excl = _excluded_branches(tw, done_set, graph)
    for via, end in graph['insertions'].items():
        if end in done_set:
            excl.add(via)
        elif (graph['pre_map'][via] <= done_set and via not in excl
              and _eligible_node(tw, school, done_set, via, level, level_cap)):
            excl.add(end)
    pool = []
    for n in (_task(tw, PROLOGUE_END) or {}).get('post_task') or ():
        if n in graph['main_nos'] and n not in pool:
            pool.append(n)
    for m in sorted(done_set):
        for n in sorted(children.get(m, ())):
            if n not in pool:
                pool.append(n)
    pool = [n for n in pool if n not in excl]
    push(pool)
    return result


def justify_history(tw, school, done, *, historical_schools=None) -> bool:
    """True iff generic main nodes in done form one reachable path set from 15250."""
    done_set = set(done or ())
    if PROLOGUE_END not in done_set:
        return False
    graph = _main_graph(tw)
    gen_done = done_set & graph['main_nos']
    historical_schools = historical_schools or {}
    for n in gen_done:
        if not _school_match(_task(tw, n), historical_schools.get(n, school)):
            return False

    # Mutual exclusion on branch entries: at most one mutex group root per fork.
    for q, entry in graph['fork_index'].items():
        roots = entry[0]
        if sum(1 for r in roots if r in done_set) > 1:
            return False

    children = graph['children']
    adj = {PROLOGUE_END: {n for n in (_task(tw, PROLOGUE_END) or {}).get('post_task') or ()
                          if n in gen_done and _school_match(_task(tw, n), historical_schools.get(n, school))}}
    for m in gen_done:
        adj[m] = {n for n in children.get(m, ()) if n in gen_done}
    seen = {PROLOGUE_END}
    queue = [PROLOGUE_END]
    while queue:
        u = queue.pop()
        for v in adj[u]:
            if v not in seen:
                seen.add(v)
                queue.append(v)
    return gen_done <= seen


def _trap_row(tw, scene, serial):
    table = f'spaces.s{scene}.trap'
    if scene and table in tw.rows:
        return tw.rows[table].get(serial)
    return None


def npc_points(tw, scene, npc_no):
    table = f'spaces.s{scene}.npc'
    if not scene or table not in tw.rows or not npc_no:
        return []
    return [r['position'] for r in tw.rows[table].values()
            if r.get('npc_no') == npc_no and position(r.get('position'))]


def near_npc(tw, body, scene, npc_no):
    """A school purchase or hand-in needs an actual NPC placement."""
    return body.spaceno == scene and any(
        math.dist(body.position, point) <= NPC_RADIUS for point in npc_points(tw, scene, npc_no))


def dialog_scene(tw, row):
    """Consecutive conversations may omit task_npc_world on the second row.

    Inherit only a unanimous placement of the same NPC on reciprocal edges.
    Don't infer a world from an NPC number shared by several instances.
    """
    if scene := row.get('task_npc_world') or row.get('parallel_universes'):
        return scene
    npc = row.get('finish_npc_no')
    parents = row.get('pre_task', ())
    if not npc or not parents:
        return None
    scenes = set()
    for number in parents:
        parent = _task(tw, number)
        if (not parent or parent.get('finish_npc_no') != npc
                or row['no'] not in parent.get('post_task', ())):
            return None
        scenes.add(parent.get('finish_space_no') or parent.get('parallel_universes')
                   or parent.get('task_npc_world'))
    if len(scenes) == 1:
        scene, = scenes
        if npc_points(tw, scene, npc):
            return scene


def _find_radius(tw):
    try:
        value = tw.get('npc_navigate', 1).get('find_npc_radius')
    except Exception:
        value = None
    return float(value) if positive(value) else 1.5


def _gt0(value):
    return type(value) in (int, float) and value > 0


def _allowed_scenes(row, *explicit):
    """Scene numbers a client may legitimately report from (parallel instance or public map)."""
    pu = row.get('parallel_universes')
    scenes = {s for s in explicit if _gt0(s)}
    if _gt0(pu):
        scenes.add(pu)
    return scenes


def in_range_generic(tw, row, key, scene, xyz) -> bool:
    """通用目标位置/场景校验（多场景、小位面与动态 NPC 安全兜底）。

    Client state_navigate resolves DIALOG/DEBATE targets inside parallel_universes
    when set, falling back to task_npc_world/ques_npc_spaceno. When the NPC has no
    static row in the player's scene (create_local_npc / pattern NPC), the scene
    consistency check is sufficient.
    """
    if not position(xyz):
        return False
    pu = row.get('parallel_universes')
    if key == 'finish_enter_trap':
        trap_space = row.get('trap_space_no')
        if not trap_space or scene != trap_space or not row.get('target_trap'):
            return False
        trap = _trap_row(tw, trap_space, row['target_trap'])
        if trap and position(trap.get('position')) and _gt0(trap.get('radius')) and _gt0(trap.get('height')):
            x, y, z = trap['position']
            return abs(xyz[1] - y) <= trap['height'] and math.hypot(xyz[0] - x, xyz[2] - z) <= trap['radius']
        return False
    if key == 'finish_target_position':
        allowed = _allowed_scenes(row, row.get('target_space')) if not pu else {pu} if scene == pu else {row.get('target_space')}
        if scene not in allowed or not position(row.get('target_position')):
            return False
        # A parallel instance copies terrain coordinates; accept target_position there or in target_space.
        detect = row.get('position_detect')
        radius = max(_find_radius(tw), detect) if _gt0(detect) else _find_radius(tw)
        return math.dist(xyz, row['target_position']) <= radius
    if key == 'finish_task_event':
        allowed = _allowed_scenes(row, row.get('event_npc_world'))
        return (scene in allowed and position(row.get('event_npc_pos'))
                and math.dist(xyz, row['event_npc_pos']) <= NPC_RADIUS)
    if key == 'finish_dialog':
        allowed = _allowed_scenes(row, dialog_scene(tw, row)) or {scene}
        if scene not in allowed:
            return False
        no = row.get('finish_npc_no')
        if no:
            points = npc_points(tw, scene, no)
            if points:
                return any(math.dist(xyz, p) <= NPC_RADIUS for p in points)
            if position(row.get('finish_npc_pos')) and scene == (row.get('task_npc_world') or pu):
                return math.dist(xyz, row['finish_npc_pos']) <= NPC_RADIUS
        # Dynamic/create_local_npc or pure monologue: scene consistency is sufficient.
        return True
    if key == 'finish_open_letter':
        allowed = _allowed_scenes(row, row.get('task_npc_world'))
        return not allowed or scene in allowed
    if key == 'finish_debate':
        allowed = _allowed_scenes(row, row.get('ques_npc_spaceno'), row.get('task_npc_world'))
        if allowed and scene not in allowed:
            return False
        points = npc_points(tw, scene, row.get('ques_npc_no'))
        if points:
            return any(math.dist(xyz, p) <= NPC_RADIUS for p in points)
        return True
    if key == 'finish_follow_npc':
        allowed = _allowed_scenes(row, row.get('follow_npc_scene'),
                                  row.get('follow_npc_start_player_scene'))
        if allowed and scene not in allowed:
            return False
        pos, dist = row.get('follow_npc_position'), row.get('follow_npc_distance')
        if position(pos) and (scene == row.get('follow_npc_scene') or not npc_points(tw, scene, row.get('follow_npc_id'))):
            radius = float(dist[-1]) if isinstance(dist, (tuple, list)) and dist and _gt0(dist[-1]) else NPC_RADIUS
            return math.dist(xyz, pos) <= max(radius, NPC_RADIUS)
        return True
    # UI mini-game callbacks (pintu / gameplay / normal_question) and kills carry no walk target.
    return not pu or scene == pu


def drama_scene(tw, scene):
    """SpaceTag.is_drama:1459. Only ordinary story rooms use this route.

    WorldManager.is_space_type_single_story_dungeon:2046 also recognizes
    other activities. Persona, player-authored and team spaces keep their managers.
    """
    info = tw.rows.get('scene_info', {}).get(scene, {})
    return (positive(scene) and info.get('space_no') == scene and info.get('space_type') == 10
            and not (info.get('is_persona') or info.get('is_dungeon') or info.get('is_team_needed')))


def drama_destination(tw, row):
    """Only the current step can authorize entry. finish_space_no is a future reward."""
    dest = (row.get('parallel_universes') or row.get('fetch_space_no') or row.get('task_npc_world')
            or row.get('target_space') or row.get('ques_npc_spaceno') or row.get('event_npc_world')
            or row.get('special_monsters_world'))
    if not drama_scene(tw, dest) or row.get('team_fb'):
        return None
    from . import tasks
    if is_generic_main(tw, row.get('no')) or tasks.is_task(tw, row.get('no')):
        return dest


def drama_rooms(tw):
    return _cached(tw, 'story.rooms', None, lambda: frozenset(
        scene for row in tw.rows['tasks'].values() if (scene := drama_destination(tw, row))))


def drama_world(tw, scene):
    """MainPlayerService._navigate_from_world_to_other_drama:894–910."""
    terrain = tw.get('scene_info', scene)['map_no']
    return tw.rows['map_no_to_world_space'].get(terrain, {}).get('space_no')


@dataclass(frozen=True, slots=True)
class DramaRoute:
    scene: int
    position: tuple
    yaw: float
    previous: int | None


def resume_destination(tw, row):
    """Only the main story can restore an ordinary map, including indoor fetches.

    Do not add these maps to the private-room or free travel catalogs.
    """
    if room := drama_destination(tw, row):
        return room
    if row.get('team_fb') or not is_generic_main(tw, row.get('no')):
        return None
    dest = row.get('parallel_universes') or row.get('fetch_space_no')
    info = tw.rows['scene_info'].get(dest, {})
    if (positive(dest) and info.get('space_type') == 0 and not info.get('is_persona')
            and not info.get('is_dungeon') and not info.get('is_team_needed')
            and not info.get('duration') and not info.get('main_scene')
            and tw.rows['map_no_to_world_space'].get(info.get('map_no'), {}).get('space_no') == dest):
        return dest


def drama_entry(tw, row, done, *, resume=False):
    """Follow completed reciprocal edges back to the last authored entrance.

    A fork without a unique predecessor falls back to scene_info, never
    an objective or client-supplied position.
    """
    destination = resume_destination if resume else drama_destination
    scene = destination(tw, row)
    if not scene:
        return None
    if (resume and not drama_scene(tw, scene) and row.get('pre_task')
            and not any(done.get(no) is True for no in row['pre_task'])):
        return None
    seen, landing, previous = set(), None, None
    while row['no'] not in seen:
        seen.add(row['no'])
        if not landing and row.get('fetch_space_no') == scene and position(row.get('fetch_space_position')):
            landing = transfer_target(tw, row, scene)
        parents = []
        for n in row.get('pre_task', ()):
            parent = _task(tw, n)
            if not parent or not done.get(n):
                continue
            if (row['no'] in parent.get('post_task', ())
                    or any(row['no'] in branch for branch in
                           valid_debate_branches(tw, parent.get('ques_argue_no')))):
                parents.append(parent)
        if len(parents) != 1:
            break
        row, = parents
        if row.get('finish_space_no'):
            if row['finish_space_no'] == scene:
                previous = row.get('parallel_universes') or row.get('target_space') or row.get('task_npc_world')
                landing = landing or finish_transfer_target(tw, row)
            break
        if destination(tw, row) != scene:
            break
    landing = landing or transfer_target(tw, {}, scene)
    return DramaRoute(*landing, previous) if landing else None


def drama_exits(tw, route):
    """Resolve a nested room's previous drama to its world, never to another private copy."""
    info = tw.get('scene_info', route.scene)
    if out := info.get('out_space_no_online'):
        yield out, info.get('out_point')
    if previous := route.previous:
        yield (drama_world(tw, previous) if drama_scene(tw, previous) else previous), None
    if out := info.get('out_space_no'):
        yield out, None
    yield drama_world(tw, route.scene), None


def transfer_target(tw, row, target_space=None):
    """剧情小位面传送落点 (scene, xyz, yaw)。优先 fetch_space_position，否则 scene_info 入口。"""
    space = (target_space or row.get('parallel_universes') or row.get('fetch_space_no')
             or row.get('task_npc_world') or row.get('target_space'))
    info = tw.rows.get('scene_info', {}).get(space) if positive(space) else None
    if not info:
        return None
    xyz = None
    if position(row.get('fetch_space_position')) and row.get('fetch_space_no') == space:
        xyz = row['fetch_space_position']
    if xyz is None and position(info.get('entrance')):
        xyz = info['entrance']
    if xyz is None:
        return None
    yaw = info.get('orientation', 0.0)
    return space, tuple(float(v) for v in xyz), float(yaw)


def finish_transfer_target(tw, row):
    """结算后 finish_space_no 传送落点 (scene, xyz, yaw)。"""
    space = row.get('finish_space_no')
    info = tw.rows.get('scene_info', {}).get(space) if positive(space) else None
    if not info:
        return None
    if position(row.get('finish_space_position')):
        xyz = row['finish_space_position']
    elif position(info.get('entrance')):
        xyz = info['entrance']
    else:
        return None
    return space, tuple(float(v) for v in xyz), float(info.get('orientation', 0.0))
