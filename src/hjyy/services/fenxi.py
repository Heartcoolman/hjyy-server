"""Lv40 万里长歌分线 (fenxi) state rules on the TW 63.1.1.79 tables. server-only draft.

Client evidence (hexm/client, hexm/common):
- common/consts/fenxi_main_line_consts.py: STATE_LOCK=0, STATE_UNLOCK=1,
  STATE_CAN_UNLOCK=2, STATE_FINISH=3; FENXI_VERSION=1, NPC_NOT_SELECTED=0,
  FENXI_CHAPTER=57, FENXI_ROLE_NUM=6, FENXI_LINE_PLAYER=1; ERR_OK=0,
  ERR_FENXI_NPC_LOCKED=164043, ERR_FENXI_NPC_FINISHED=164044,
  ERR_FENXI_TASK_LOCKED=164045, ERR_FENXI_SAME_NPC_NO=164046,
  ERR_FENXI_NOT_START=164047, ERR_NOT_IN_FENXI=164048; events
  FENXI_CHANGE_LINE=0, FENXI_FINISH_LINE=1, FENXI_FINISH_CHAPTER=2,
  FENXI_CAN_UNLOCK_NPC=3, FENXI_UNLOCK_STORY=4, FENXI_CAN_UNLOCK_STORY=5,
  FENXI_ABANDON_TASK=6, FENXI_FINISH=7.
- service/fenxi_task/fenxi_task_service.py _task_event_back: a non-zero errcode
  shows its message, except ERR_FENXI_SAME_NPC_NO which resumes the current
  task. FENXI_FINISH_CHAPTER reads finished_chapter / finished_npc and, when
  the finished chapter is not the last of the role order, offers to switch to
  fenxi_tasks[next_chapter.chapter_unlock_task].npc_id. FENXI_CAN_UNLOCK_STORY
  reads unlock_task (a fenxi_tasks key) and tips the chapter's npc_name;
  FENXI_CAN_UNLOCK_NPC reads unlock_npc. get_role_select_info takes state and
  cur_task from fenxi_main_line.story_bag[key] and derives the chapter from
  fenxi_tasks[cur_task].chapter_id; NPCStoryLine has npc_no, cur_task, state.
- gui/controller/fenxi_main_task/fenxi_select_role_main_panel.py:
  RoleItem._req_unlock sends rpc_fenxi_unlock_story_line(key) only in
  STATE_CAN_UNLOCK; _continue_play sends rpc_fenxi_change_story_line(key) in
  STATE_UNLOCK; _fenxi_event_back on FENXI_UNLOCK_STORY finds 'target_story'
  and reads 'unlock_task' for the need_change flag.

Tables (tw-typed-p7-fenxi, loaded through TwData):
- fenxi_config[1]: task_no 90123, start_time, change_buffs.
- fenxi_role_play_order[1..6]: npc_name, chapter_id_order, npc_unlock_task;
  role 6 also has npc_change_task 90061. First chapter's chapter_unlock_task
  equals the role's npc_unlock_task.
- fenxi_chapter_unlock_system[1..44]: chapter_task_order, chapter_unlock_task,
  npc_name, chapter_name. Every chapter unlock task is a fenxi_tasks row of
  another line; chapter 29 lists task 88255 twice in chapter_task_order.
- fenxi_tasks (370 rows): task_no, npc_id, chapter_id, pre_task,
  unlock_chapter_id.

SERVER_DRAFT_POLICY (not a TW archive rule):
- Progress is computed from the six lines' server-only ``finished_tasks`` and
  ``finished_chapters``. ``on_fenxi_task_finish`` is the pure hook the merger
  calls when a fenxi task finishes; no general task store is touched here.
- A chapter opens when its chapter_unlock_task is 0 or already in the global
  finished set; a role line opens when npc_unlock_task is 0 or already done.
  Lines advance strictly in chapter_task_order and never skip a chapter.
- unlock_story_line accepts STATE_LOCK / STATE_CAN_UNLOCK once npc_unlock_task
  is met and is idempotent in STATE_UNLOCK.
- change_story_line resumes the selected line at its next unfinished task; if
  that chapter is still gated it reports ERR_FENXI_TASK_LOCKED and leaves
  selected_npc unchanged.
- The fenxi_config start_time and change_buffs are recorded by the tables but
  no timed gate or buff is applied.
"""
from hjyy.sync.p7_fenxi import ROOT, defaults as root_defaults

STATE_LOCK = 0
STATE_UNLOCK = 1
STATE_CAN_UNLOCK = 2
STATE_FINISH = 3

FENXI_VERSION = 1
NPC_NOT_SELECTED = 0
FENXI_CHAPTER = 57
FENXI_ROLE_NUM = 6
FENXI_LINE_PLAYER = 1

ERR_OK = 0
ERR_FENXI_NPC_LOCKED = 164043
ERR_FENXI_NPC_FINISHED = 164044
ERR_FENXI_TASK_LOCKED = 164045
ERR_FENXI_SAME_NPC_NO = 164046
ERR_FENXI_NOT_START = 164047
ERR_NOT_IN_FENXI = 164048

FENXI_CHANGE_LINE = 0
FENXI_FINISH_LINE = 1
FENXI_FINISH_CHAPTER = 2
FENXI_CAN_UNLOCK_NPC = 3
FENXI_UNLOCK_STORY = 4
FENXI_CAN_UNLOCK_STORY = 5
FENXI_ABANDON_TASK = 6
FENXI_FINISH = 7


def roles(tw):
    return tw.rows.get('fenxi_role_play_order') or {}


def chapters(tw):
    return tw.rows.get('fenxi_chapter_unlock_system') or {}


def tasks(tw):
    return tw.rows.get('fenxi_tasks') or {}


def _new_line(npc_no):
    return {'npc_no': npc_no, 'cur_task': 0, 'state': STATE_LOCK, 'cur_chapter': 0,
            'finished_chapters': [], 'finished_tasks': []}


def _done(bag):
    """Every fenxi task finished on any role line."""
    done = set()
    for line in bag.values():
        if isinstance(line, dict) and isinstance(line.get('finished_tasks'), list):
            done.update(task_no for task_no in line['finished_tasks']
                        if type(task_no) is int)
    return done


def _prereq(need, done):
    return not need or need in done


def promote(root, tw):
    """Mark STATE_LOCK lines whose npc_unlock_task is met as STATE_CAN_UNLOCK."""
    done = _done(root['story_bag'])
    changed = False
    for npc, role in sorted(roles(tw).items()):
        line = root['story_bag'].get(npc)
        if not isinstance(line, dict) or line.get('state') != STATE_LOCK:
            continue
        if _prereq(role.get('npc_unlock_task') or 0, done):
            line['state'] = STATE_CAN_UNLOCK
            changed = True
    return changed


def ensure(state, tw):
    """Create the root and the six role lines in place, then promote unlocks."""
    root = state.setdefault(ROOT, root_defaults())
    root.setdefault('version', FENXI_VERSION)
    root.setdefault('selected_npc', NPC_NOT_SELECTED)
    root.setdefault('in_main_line', 0)
    bag = root.setdefault('story_bag', {})
    for npc in sorted(roles(tw)):
        line = bag.get(npc)
        if not isinstance(line, dict):
            line = bag[npc] = _new_line(npc)
        for key, value in _new_line(npc).items():
            line.setdefault(key, [] if type(value) is list else value)
        line['npc_no'] = npc
    promote(root, tw)
    return root


def _chapter_complete(row, done):
    order = row.get('chapter_task_order') or ()
    return bool(order) and all(task_no in done for task_no in order)


def _chapter_open(row, done):
    return _prereq(row.get('chapter_unlock_task') or 0, done)


def _first_unfinished(row, done):
    for task_no in row.get('chapter_task_order') or ():
        if task_no not in done:
            return task_no
    return 0


def _position(tw, npc, done):
    """(cur_chapter, cur_task, finished_chapters) of one role line from finished tasks."""
    order = (roles(tw).get(npc) or {}).get('chapter_id_order') or ()
    rows = chapters(tw)
    finished = []
    chapter, task = 0, 0
    for chapter_no in order:
        row = rows.get(chapter_no)
        if row is None:
            continue
        if _chapter_complete(row, done):
            finished.append(chapter_no)
            continue
        chapter = chapter_no
        task = _first_unfinished(row, done) if _chapter_open(row, done) else 0
        break
    else:
        chapter = finished[-1] if finished else 0
    return chapter, task, finished


def _resume(tw, npc, line, done):
    chapter, task, finished = _position(tw, npc, done)
    line['cur_chapter'] = chapter
    line['cur_task'] = task
    line['finished_chapters'] = finished
    return task


def unlock_story_line(state, tw, npc_id):
    """Apply rpc_fenxi_unlock_story_line(npc_id) and return the rpc_fenxi_back payload."""
    root = ensure(state, tw)
    role = roles(tw).get(npc_id) if type(npc_id) is int else None
    line = root['story_bag'].get(npc_id) if type(npc_id) is int else None
    if role is None or not isinstance(line, dict):
        return {'event': FENXI_UNLOCK_STORY, 'errcode': ERR_FENXI_NPC_LOCKED,
                'npc_id': npc_id}
    if line['state'] == STATE_FINISH:
        return {'event': FENXI_UNLOCK_STORY, 'errcode': ERR_FENXI_NPC_FINISHED,
                'npc_id': npc_id}
    if line['state'] not in (STATE_LOCK, STATE_CAN_UNLOCK, STATE_UNLOCK):
        return {'event': FENXI_UNLOCK_STORY, 'errcode': ERR_FENXI_NPC_LOCKED,
                'npc_id': npc_id}
    done = _done(root['story_bag'])
    need = role.get('npc_unlock_task') or 0
    if line['state'] != STATE_UNLOCK and not _prereq(need, done):
        return {'event': FENXI_UNLOCK_STORY, 'errcode': ERR_FENXI_NPC_LOCKED,
                'npc_id': npc_id}
    line['state'] = STATE_UNLOCK
    _resume(tw, npc_id, line, done)
    # The panel matches 'target_story' and reads 'unlock_task' for need_change;
    # the spec and service both name 'npc_id'.
    return {'event': FENXI_UNLOCK_STORY, 'errcode': ERR_OK, 'npc_id': npc_id,
            'target_story': npc_id, 'unlock_task': need, 'cur_task': line['cur_task']}


def change_story_line(state, tw, npc_id):
    """Apply rpc_fenxi_change_story_line(npc_id) and return the rpc_fenxi_back payload."""
    root = ensure(state, tw)
    role = roles(tw).get(npc_id) if type(npc_id) is int else None
    line = root['story_bag'].get(npc_id) if type(npc_id) is int else None
    if role is None or not isinstance(line, dict):
        return {'event': FENXI_CHANGE_LINE, 'errcode': ERR_FENXI_NPC_LOCKED, 'npc_id': npc_id}
    if line['state'] == STATE_FINISH:
        return {'event': FENXI_CHANGE_LINE, 'errcode': ERR_FENXI_NPC_FINISHED,
                'npc_id': npc_id}
    if line['state'] != STATE_UNLOCK:
        return {'event': FENXI_CHANGE_LINE, 'errcode': ERR_FENXI_NPC_LOCKED, 'npc_id': npc_id}
    if root.get('selected_npc', NPC_NOT_SELECTED) == npc_id:
        return {'event': FENXI_CHANGE_LINE, 'errcode': ERR_FENXI_SAME_NPC_NO,
                'npc_id': npc_id}
    done = _done(root['story_bag'])
    cur_task = _resume(tw, npc_id, line, done)
    if not cur_task:
        return {'event': FENXI_CHANGE_LINE, 'errcode': ERR_FENXI_TASK_LOCKED,
                'npc_id': npc_id}
    root['selected_npc'] = npc_id
    return {'event': FENXI_CHANGE_LINE, 'errcode': ERR_OK, 'npc_id': npc_id,
            'cur_task': cur_task}


def _advance(tw, npc, line, done):
    """Advance one unlocked line. Returns (events, finished_now)."""
    order = (roles(tw).get(npc) or {}).get('chapter_id_order') or ()
    before = set(line.get('finished_chapters') or ())
    chapter, task, finished = _position(tw, npc, done)
    events = []
    for chapter_no in finished:
        if chapter_no not in before:
            events.append({'event': FENXI_FINISH_CHAPTER, 'errcode': ERR_OK,
                           'finished_chapter': chapter_no, 'finished_npc': npc,
                           'npc_id': npc})
    line['finished_chapters'] = finished
    if order and tuple(finished) == tuple(order):
        line['state'] = STATE_FINISH
        line['cur_chapter'] = order[-1]
        line['cur_task'] = 0
        events.append({'event': FENXI_FINISH_LINE, 'errcode': ERR_OK,
                       'finished_npc': npc, 'npc_id': npc})
        return events, True
    line['cur_chapter'] = chapter
    line['cur_task'] = task
    return events, False


def _propagate(tw, root, done, task_no):
    """Promote newly unlockable role lines and reopen gated chapters."""
    events = []
    rows = chapters(tw)
    for npc, role in sorted(roles(tw).items()):
        line = root['story_bag'].get(npc)
        if not isinstance(line, dict):
            continue
        if line['state'] == STATE_LOCK:
            need = role.get('npc_unlock_task') or 0
            if _prereq(need, done):
                line['state'] = STATE_CAN_UNLOCK
                events.append({'event': FENXI_CAN_UNLOCK_NPC, 'errcode': ERR_OK,
                               'unlock_npc': npc, 'npc_id': npc, 'unlock_task': need})
        elif line['state'] == STATE_UNLOCK and not line['cur_task']:
            chapter, task, finished = _position(tw, npc, done)
            if task:
                line['cur_chapter'] = chapter
                line['cur_task'] = task
                line['finished_chapters'] = finished
                row = rows.get(chapter) or {}
                events.append({'event': FENXI_CAN_UNLOCK_STORY, 'errcode': ERR_OK,
                               'unlock_task': row.get('chapter_unlock_task') or task_no,
                               'npc_id': npc, 'chapter_id': chapter, 'cur_task': task})
    return events


def on_fenxi_task_finish(state, tw, task_no):
    """Record one finished fenxi task and advance its story line in place.

    Returns the ordered rpc_fenxi_back payloads to push; tasks outside
    fenxi_tasks and non-integer values are ignored.
    """
    if type(task_no) is not int:
        return []
    row = tasks(tw).get(task_no)
    if not row:
        return []
    root = ensure(state, tw)
    npc = row.get('npc_id')
    line = root['story_bag'].get(npc)
    if not isinstance(line, dict):
        return []
    if task_no not in line['finished_tasks']:
        line['finished_tasks'].append(task_no)
    done = _done(root['story_bag'])
    events = []
    finished_now = False
    if line['state'] == STATE_UNLOCK:
        line_events, finished_now = _advance(tw, npc, line, done)
        events.extend(line_events)
    events.extend(_propagate(tw, root, done, task_no))
    if finished_now and all(
            (root['story_bag'].get(npc_no) or {}).get('state') == STATE_FINISH
            for npc_no in roles(tw)):
        events.append({'event': FENXI_FINISH, 'errcode': ERR_OK})
    return events


def task_error(state, tw, task_no):
    """Error code for acting on a fenxi task outside its current line step.

    Intended for the task request wrapper (the merger wires it): a task outside
    fenxi_tasks is ERR_NOT_IN_FENXI, one without an unlocked selected line is
    ERR_FENXI_NOT_START, and one that is not the line's cur_task is
    ERR_FENXI_TASK_LOCKED (SERVER_DRAFT_POLICY).
    """
    if type(task_no) is not int or task_no not in tasks(tw):
        return ERR_NOT_IN_FENXI
    root = ensure(state, tw)
    line = root['story_bag'].get(root.get('selected_npc', NPC_NOT_SELECTED))
    if not isinstance(line, dict) or line.get('state') != STATE_UNLOCK:
        return ERR_FENXI_NOT_START
    if line.get('cur_task') != task_no:
        return ERR_FENXI_TASK_LOCKED
    return ERR_OK
