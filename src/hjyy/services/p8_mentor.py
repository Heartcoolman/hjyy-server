"""Mentor (师徒) server logic for TW 63.1.1.79. server-only draft.

Client contract (read-only TW archive, hexm 63.1.1.79):
- net/entities/avatar_members/imp_mentor.py: mentor_do_event(Dict),
  mentor_chuangong_begin_notify(Dict), mentor_chuangong_end_notify(Dict),
  mentor_show_errcode_tip(Int), mentor_equip_chuangong_effect_back(),
  mentor_show_errcode_tip_with_args(Int, List), rpc_pull_contribute_taoli_
  ranklist_back(Int, Dict), rpc_mentor_chuangong_notify_by_student_callback(
  Int, Dict), rpc_mentor_chuangong_receive_reward_callback(Int, Dict).
- service/mentor/mentor_service.py: mentor_rpc_back reads event/errcode/data.
  Pull events 1/2 additionally read top-level 'filter' (_cache_list).
  _show_suc_tip handles event 4/3/38/42/16/15 and E_MODIFY_RELATION_NOTIFY=21
  data relation_cmd/master_id/student_id (cmds 3, 5, 7).
- gui/handler/mentor_handler.py: _handle_tackle_notify reads data.quest_type,
  data.choice, data.target_nick on E_TACKLE_REQUEST_NOTIFY=26.
- service/mentor/mentor_service.py: try_enter_chuangong_state reads
  change_space_flag then passes the same dict to the chuangong state machine.
- net/entities/avatar_members/imp_mentor_skill.py: rpc_mentor_skill_load/
  unload/use reply (Int err, List ldata); success dispatches
  E_MENTOR_EQUIP_SKILL(ldata) / E_MENTOR_USE_SKILL {'e_c','ldata'}.
- gui/controller/mentor/mentor_skill_popup.py is_skill_unlock: skills 1/2
  need mentor.my_master, skills 3/4 need mentor.my_students; get_equiped_skill
  reads mentor_skill_data.slot[0].
- gui/handler/mentor_handler.py _handle_add_taolizhi reads data.num;
  _handle_add_mentor_point reads data.delta.

All gameplay numbers come from world.tw locked tables: mentor_basic,
mentor_skills, mentor_chuangong, mentor_chuangong_effect,
mentor_master_level, mentor_level_reward, mentor_task_data.

SERVER_DRAFT_POLICY (server-only draft, not validated against a live client):
- Online-only relationship actions: personal relations, chuangong invites and
  sessions live in a per-world registry attached with
  getattr/setattr(world, '_p8_mentor_state'), never in runtime.py. Persistent
  relationship state (my_students, my_master, requests, posters, effects,
  skills, tasks, chuangong counters) lives in the avatar mentor roots.
- Locking: registry first, then both players in ascending guid order. The two
  checkpoints and receipts share one transaction. Keep both locks until both
  online revisions and any corresponding registry changes are published.
- Personal relation recruiting is transient by TW design (fields mask 2).
- Chuangong rewards: one completed session grants mentor_task_data[1].taoli
  and shimen_exp once (the locked tables give the same values for every task
  row; per-tick transmit_t/transmit_s effects are not simulated). Level is
  recomputed from mentor_master_level mentorship_point ranges.
- Death/space-distance checks only compare actor.body.spaceno; combat state
  (battle/dead) is not modelled because the locked tables carry no hp contract
  for this flow.
- stuff_func:1188–1191 passes the selected ID. stuff_item_no_to_type
  [204016/204017] = 3 (normal bag), mentor_chuangong_effect.stuff_num
  maps the template to one effect. Accept the legacy mentor bag too.
- Companion C2S routes (master_tackle_application, master_recruit_student,
  master_post_recruitment, mentor_abort_delete_relation_request,
  master_tackle_personal_application, master_recruit_personal_student) are
  present in the TW RPC catalog and are needed so a real client can complete
  the two-player request/accept/abort flows; they are declared beside the
  assigned routes.
"""
import asyncio
from collections.abc import Mapping
from contextlib import AsyncExitStack, asynccontextmanager
import re
import time
from uuid import uuid4

from hjyy.storage.lunjian import save_opponent
from hjyy.sync import p8_social
from hjyy.sync.schema import View
from hjyy.sync.store import _dump
from .task_items import NORMAL_BAG, item_entries
from .trade import text_id
from .tw_data import generation_index

# ---------------------------------------------------------------------------
# Client constants (hexm/common/consts/mentor_consts.py, TW 63.1.1.79)
# ---------------------------------------------------------------------------
MENTOR_EVENT_TAG = 'mentor_event_'
MENTOR_STUDENT_QUOTA = 4
POSTER_TYPE_APPLY = 1
POSTER_TYPE_RECRUIT = 2
POSTER_EXPIRE_GAP = 86400
MAX_REQUEST_LEN = 10
REQUEST_EXPIRE_GAP = 3600
MAX_POSTER_LEN = 20  # mentor_apply_edit_popup.py:64,98 slices Unicode, not UTF-8 bytes
MAX_NICK_LEN = 40
MAX_ATTENTION_NUM = 4
CHUANGONG_CD = 30
ADD_RELATION_CMD = 3
DELETE_RELATION_CMD = 5
ADD_PERSONAL_RELATION_CMD = 7
BREAK_RELATION_CMD = 4

# Client events.
E_PULL_RECRUITMENT = 1
E_PULL_APPLICATION = 2
E_UPDATE_RECRUITMENT = 3
E_UPDATE_APPLICATION = 4
E_BECOME_STUDENT_REQUEST = 5
E_BECOME_MASTER_REQUEST = 6
E_BECOME_STUDENT = 7
E_BECOME_MASTER = 8
E_BREAK_RELATION_REQUEST = 9
E_DELETE_RELATION_REQUEST = 10
E_ADD_RELATION_REQUEST = 11
E_BREAK_RELATION_CONFIRM = 12
E_DELETE_RELATION_CONFIRM = 13
E_ADD_RELATION_CONFIRM = 14
E_RECRUIT_STUDENT = 15
E_APPLY_MASTER = 16
E_RECRUIT_STUDENT_NOTIFY = 17
E_APPLY_MASTER_NOTIFY = 18
E_TACKLE_APPLICATION = 19
E_TACKLE_RECRUITMENT = 20
E_MODIFY_RELATION_NOTIFY = 21
E_MODIFY_POSTER = 22
E_CHANGE_NICKNAME = 23
E_MENTOR_LEVEL_UP = 24
E_REQUEST_DATA_CLEAR = 25
E_TACKLE_REQUEST_NOTIFY = 26
E_CLEAR_REQUEST = 27
E_ABORT_DELETE_REQUEST = 28
E_DELETE_RELATION_NOTIFY = 29
E_MODIFY_RELATION_REQUEST_BACK = 30
E_ADD_TAOLIZHI = 31
E_CANCEL_ATTENTION = 32
E_ADD_ATTENTION = 33
E_MASTER_MENTOR_LEVEL_UP = 34
E_APPLY_CHUANGONG_NOTIFY = 35
E_ADD_MENTOR_POINT = 36
E_OUT_OF_MENTOR = 37
E_APPLY_PERSONAL_MASTER = 38
E_APPLY_PERSONAL_MASTER_NOTIFY = 39
E_TACKLE_PERSONAL_APPLICATION = 40
E_BECOME_PERSONAL_STUDENT_REQUEST = 41
E_RECRUIT_PERSONAL_STUDENT = 42
E_TACKLE_PERSONAL_RECRUITMENT = 43
E_BECOME_PERSONAL_MASTER = 44
E_RECRUIT_PERSONAL_STUDENT_NOTIFY = 45
E_BECOME_PERSONAL_MASTER_REQUEST = 46
E_APPLY_CHUANGONG_NOTIFY_FROM_STUDENT = 47
E_APPLY_CHUANGONG_CONFIRM_FROM_MASTER = 48
E_MENTOR_REAL_RECRUIT_PERSONAL_STUDENT = 49

# Client error codes.
ERR_OK = 0
ERR_NOT_AVAILABLE = 120002
ERR_INVALID_CMD = 120003
ERR_NOT_QUALIFIED_MASTER = 120004
ERR_NOT_IN_RELATION = 120005
ERR_ALREADY_HAS_MASTER = 120006
ERR_STUDENT_QUOTA_EXCEED = 120007
ERR_WRONG_RELATION = 120008
ERR_QUALIFIED_MASTER = 120009
ERR_TARGET_NOT_LOCAL = 120010
ERR_TARGET_NOT_IN_APPLY_POSTER = 120011
ERR_TARGET_NOT_IN_RECRUIT_POSTER = 120012
ERR_ALREADY_GRADUDATE = 120013
ERR_TOO_MUCH_REQUEST = 120014
ERR_NO_SUCH_REQUEST = 120015
ERR_NOT_ENOUGH_MONEY = 120016
ERR_NICK_INVALID = 120017
ERR_LEVEL_LIMIT_DOWN = 120018
ERR_LEVEL_LIMIT_UP = 120019
ERR_IN_CD = 120020
ERR_TOO_FREQUENT = 120021
ERR_TARGET_NOT_QUALIFIED_MASTER = 120022
ERR_TARGET_ALREADY_HAS_MASTER = 120023
ERR_TARGET_STUDENT_QUOTA_EXCEED = 120024
ERR_TARGET_QUALIFIED_MASTER = 120025
ERR_TARGET_ALREADY_GRADUATED = 120026
ERR_TARGET_TOO_MUCH_REQUEST = 120027
ERR_INVALID_MSG = 120028
ERR_IN_CROSS_SERVER = 120058
ERR_MODIFY_POSTER_TOO_FREQUENT = 120062
ERR_PULL_POSTER_TOO_FREQUENT = 120063
ERR_CANNOT_ADD_NEW_RELATION_AS_MASTER_HAS_NEW_STUDENT = 120066
ERR_CANNOT_ADD_NEW_RELATION_AS_STUDENT_HAS_NEW_MASTER = 120067
ERR_CANNOT_ADD_NEW_RELATION_AS_OTHER_HAS_NEW_RELATION = 120068
ERR_CANNOT_ADD_NEW_RELATION_AS_SELF_HAS_NEW_RELATION = 120069
ERR_RELEASE_NEW_RELATION = 120072
ERR_CANNOT_BEGIN_OUT_TASK_AS_MASTER_IS_IN = 120073
ERR_CANNOT_BEGIN_OUT_TASK_AS_LEVEL_IS_NOT_ENOUGH = 120074
ERR_CANNOT_BEGIN_OUT_TASK_AS_HAS_GRADUATED = 120075
ERR_CANNOT_BEGIN_OUT_TASK_AS_HAS_TASK = 120076
MSG_FETCH_OUT_OF_MENTOR_TASK_SUCCESS = 120077
ERR_DELETE_RELATION_TOO_MUCH_THIS_WEEK = 107143

# Personal relation errors.
ERR_NOT_QUALIFIED_PERSONAL_MASTER = 124051
ERR_ALREADY_HAS_PERSONAL_RELATION = 124052
ERR_CANNOT_ADD_NEW_RELATION_AS_MASTER_HAS_PERSONAL_STUDENT = 124055
ERR_CANNOT_ADD_NEW_RELATION_AS_OTHER_HAS_PERSONAL_RELATION = 124056
ERR_CANNOT_ADD_NEW_RELATION_AS_SELF_HAS_PERSONAL_RELATION = 124057
ERR_CANNOT_ADD_NEW_RELATION_AS_STUDENT_HAS_PERSONAL_MASTER = 124058
ERR_OTHER_ALREADY_HAS_PERSONAL_RELATION = 124079
ERR_SELF_ALREADY_HAS_PERSONAL_RELATION = 124080
ERR_PERSONAL_BREAK_RELATION = 124073
ERR_DURING_DELETE_RELATION = 124074
ERR_ALREADY_HAS_NEW_MASTER_CANNOT_APPLY_PERSONAL = 124075
ERR_OTHER_PLAYER_LEVEL_UPPER_LIMIT = 124078

# Chuangong effect errors / tips.
ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_NO_STUFF = 107064
ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_STUFF_ERROR = 107065
ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_ALREADY_UNLOCK = 107066
ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_RM_STUFF_ERROR = 107067
ERR_CANNOT_EQUIP_CHUANGONG_EFFECT_AS_LOCKED = 107068
MSG_UNLOCK_CHUANGONG_EFFECT_SUCCESS = 107069
MSG_EQUIP_CHUANGONG_EFFECT_SUCCESS = 107070
ERR_CANNOT_EQUIP_CHUANGONG_EFFECT_AS_TIMEOUT = 107093
MSG_UNEQUIP_CHUANGONG_EFFECT_SUCCESS = 107099

# Chuangong errors / tips.
ERR_NOT_YOUR_STUDENT = 107021
ERR_OUT_STUDENT = 107022
ERR_HAS_CHUANGONG = 107023
ERR_WRONG_SPACE = 107024
ERR_ALREADY_IN = 107025
ERR_NOT_ONLINE = 107026
ERR_STUDENT_NOT_IN_MAIN_SPACE = 107014
ERR_STUDENT_IN_CHUANGONG = 107027
ERR_STUDENT_DONT_AGREE = 107016
ERR_MASTER_WRONG_SPACE = 107032
ERR_MASTER_ALREADY_IN = 107033
ERR_NOT_STUDENT = 107034
ERR_YOU_OUT_STUDENT = 107035
ERR_MASTER_NOT_ONLINE = 107080
ERR_MASTER_DONT_AGREE = 124060
MSG_CHUANGONG_BEGIN_STUDENT_AGREE = 107017
MSG_CHUANGONG_BEGIN_MASTER_AGREE = 124053
MSG_CHUANGONG_FINISH = 107020

# Required C2S routes (23) + companion routes (6).
ARITY = {
    'student_post_application': 1,
    'student_apply_master': 2,
    'student_apply_personal_master': 2,
    'student_tackle_recruitment': 2,
    'student_tackle_personal_recruitment': 2,
    'mentor_pull_application': 1,
    'mentor_pull_recruitment': 1,
    'mentor_clear_request': 0,
    'rpc_mentor_real_recruit_personal_student': 1,
    'mentor_begin_out_of_mentor': 0,
    'mentor_request_delete_relation': 2,
    'mentor_confirm_delete_relation_request': 1,
    'mentor_try_request_chuangong': 1,
    'mentor_try_request_chuangong_by_student': 0,
    'mentor_confirm_chuangong': 2,
    'mentor_confirm_chuangong_by_master': 2,
    'mentor_stop_chuangong': 0,
    'mentor_unlock_chuangong_effect': 1,
    'mentor_equip_chuangong_effect': 2,
    'refresh_mentor_task': 0,
    'rpc_mentor_skill_load': 1,
    'rpc_mentor_skill_unload': 1,
    'rpc_mentor_skill_use': 3,
    # companion routes (catalog C2S, positional):
    'master_tackle_application': 2,
    'master_recruit_student': 2,
    'master_post_recruitment': 1,
    'mentor_abort_delete_relation_request': 1,
    'master_tackle_personal_application': 2,
    'master_recruit_personal_student': 2,
}


def _now():
    return int(time.time())


class _MentorState:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.chuangong = {}       # (master_raw, student_raw) -> session dict
        self.chuangong_invite = {}  # (master_raw, student_raw) -> {'ts': int, 'from': 'master'|'student'}
        self.chuangong_confirm = {}  # (master_raw, student_raw) -> set of raw pids
        self.personal_applies = {}   # master_raw -> {student_raw: ts}
        self.personal_recruits = {}  # student_raw -> {master_raw: ts}
        self.personal_pairs = {}     # master_raw -> student_raw
        self.last_invite = {}        # (master_raw, student_raw) -> ts
        self.last_pull = {}          # (raw, event) -> ts


def _state(world):
    state = getattr(world, '_p8_mentor_state', None)
    if state is None:
        state = _MentorState()
        setattr(world, '_p8_mentor_state', state)
    return state


# ---------------------------------------------------------------------------
# Player / id / reply / commit helpers
# ---------------------------------------------------------------------------
def _player(world, session):
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session or session.state != 'IN_GAME':
        return None
    return player


def _live(world, player):
    return (world.players.get(player.actor.guid) is player
            and player.session.state == 'IN_GAME'
            and not getattr(player, 'pending', False))


def _online(world, raw):
    if not isinstance(raw, bytes):
        return None
    for player in world.players.values():
        char = player.session.char
        if char is not None and char.id == raw and player.session.state == 'IN_GAME':
            return player
    return None


def _raw(world, value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, bytes) and len(value) == 12:
        return bytes(value)
    try:
        raw = world.app.codec.parse(value)
    except (ValueError, TypeError, AttributeError):
        return None
    if isinstance(raw, bytes) and len(raw) == 12:
        return raw
    return None


def _wire(world, raw):
    return world.app.codec.wire(raw)


def _nick(player):
    char = player.session.char
    return char.nickname if char is not None and char.nickname else ''


def _base(player):
    return player.actor.properties.snapshot_root('base', View.OWNER)


def _level(player):
    return int(player.actor.body.level or _base(player).get('level', 0))


def _school(player):
    base = _base(player)
    if 'school' in base:
        return int(base['school'])
    return int(getattr(player.session.char, 'school', 0) or 0)


def _body_type(player):
    base = _base(player)
    if 'body_type' in base:
        return int(base['body_type'])
    return int(getattr(player.session.char, 'body_type', 0) or 0)


def _root(player, name='mentor'):
    return player.actor.properties.snapshot_root(name, View.OWNER)


def _tw_get(world, table, key):
    rows = world.tw.rows.get(table)
    if rows is None:
        return None
    return rows.get(key)


def _basic(world):
    row = _tw_get(world, 'mentor_basic', 1)
    return row if row is not None else {}


def _skill_row(world, idx):
    rows = world.tw.rows.get('mentor_skills')
    if rows is None or type(idx) is not int:
        return None
    return rows.get(idx)


def _effect_row_for_stuff(world, stuff_id):
    rows = world.tw.rows.get('mentor_chuangong_effect') or {}
    for key, row in rows.items():
        if not isinstance(row, Mapping):
            continue
        nums = row.get('stuff_num')
        if isinstance(nums, (tuple, list)) and stuff_id in nums:
            return row
    return None


def _effect_row(world, effect_no):
    rows = world.tw.rows.get('mentor_chuangong_effect') or {}
    row = rows.get(effect_no)
    if isinstance(row, Mapping) and row.get('skip') and not row.get('stuff_num'):
        return None
    return row if isinstance(row, Mapping) else None


def _mentor_level_for(world, point):
    rows = world.tw.rows.get('mentor_master_level') or {}
    for key in sorted(rows):
        row = rows[key]
        span = row.get('mentorship_point')
        if isinstance(span, (tuple, list)) and len(span) == 2 and span[0] <= point <= span[1]:
            return int(row.get('mentorship_level', key))
    return 0


def _student_quota(world, mentor_point):
    level = _mentor_level_for(world, mentor_point)
    rows = world.tw.rows.get('mentor_master_level') or {}
    row = rows.get(level)
    return int(row.get('apprentice_no', 0)) if row is not None else 0


async def _respond(session, event, errcode=0, data=None, **extra):
    payload = {'event': int(event), 'errcode': int(errcode), 'data': dict(data or {})}
    payload.update(extra)
    await session.reply('mentor_do_event', payload)


async def _event(player, event, errcode=0, data=None, **extra):
    await _respond(player.session, event, errcode, data, **extra)


async def _tip(session, code):
    await session.reply('mentor_show_errcode_tip', int(code))


async def _save(world, player, op, mutate):
    receipt = await world.change_locked(player, f'p8_mentor:{op}:{uuid4().hex}', mutate)
    await world.app.db.delivered(receipt)


async def _save_pair(world, op, first, change_first, second, change_second, *, on_commit=None):
    """Put any wallet edit on the primary. The peer changes mentor fields only."""
    primary, peer = first.actor.properties, second.actor.properties
    if primary.entity_id == peer.entity_id or not (first.lock.locked() and second.lock.locked()):
        raise RuntimeError('Expected two locked mentor participants')
    operation = f'p8_mentor:{op}:{uuid4().hex}'
    revision = primary.revision
    draft = peer.fork()
    peer_receipt = None

    def save_peer(db, entity, saved):
        nonlocal peer_receipt
        # A first-time apprentice may have never saved. Seed only revision zero
        # inside this transaction. save_opponent checks avatar, version and revision.
        if draft.revision == 0:
            db.execute('INSERT OR IGNORE INTO sync_state VALUES (?,?,?,?)',
                       (draft.entity_id, draft.version, 0, _dump(draft.snapshot(View.STORE))))
        peer_receipt = save_opponent(db, draft, operation, change_second)

    async def commit():
        if not all(_live(world, p) and p.actor.properties.entity_id == p.session.char.id
                   for p in (first, second)):
            raise ValueError('Expired mentor participant')
        try:
            receipt = await world.change_locked(first, operation, change_first, extra_commit=save_peer)
        finally:
            # The runtime may re-raise cancellation after publishing the primary.
            # The peer receipt alone is not proof: SQL can still roll back after save_peer.
            if primary.revision == revision + 1 and peer_receipt is not None:
                peer.publish(draft)
                if on_commit is not None:
                    on_commit()
        await world.app.db.delivered(receipt)
        if peer_receipt is not None:
            await world.app.db.delivered(peer_receipt)

    # A disconnected caller must not release either character lock while the
    # worker is still committing, even if the caller is cancelled more than once.
    pending = asyncio.create_task(commit())
    cancelled = False
    while not pending.done():
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            cancelled = True
    pending.result()
    if cancelled:
        raise asyncio.CancelledError


@asynccontextmanager
async def _held(world, *players):
    """Lock online players by ascending guid. Yields the list or None if stale."""
    live = sorted({p.actor.guid: p for p in players if p is not None}.values(),
                  key=lambda p: p.actor.guid)
    async with AsyncExitStack() as stack:
        for player in live:
            await stack.enter_async_context(player.lock)
        ok = bool(live) and all(_live(world, p) for p in live)
        yield live if ok else None


async def _flush(world, players):
    for player in players:
        await world.flush_owner(player)


# ---------------------------------------------------------------------------
# Shared state transitions
# ---------------------------------------------------------------------------
def _active_students(mentor):
    return [pid for pid, flag in mentor.get('my_students', {}).items() if flag == 0]


def _recount_active(mentor):
    count = len(_active_students(mentor))
    mentor['active_student_count'] = count
    return count


def _fresh_request(req, now):
    return {pid: ts for pid, ts in req.items() if now - int(ts) <= REQUEST_EXPIRE_GAP}


def _prune_requests(mentor, now):
    for key in ('apply_request', 'recruit_request', 'delete_request'):
        mentor[key] = _fresh_request(mentor.get(key, {}), now)


def _check_student_level(world, player):
    basic = _basic(world)
    level = _level(player)
    floor = int(basic.get('apprentice_level_floor', 0))
    limit = int(basic.get('apprentice_level_limit', 0))
    if level < floor:
        return ERR_LEVEL_LIMIT_DOWN
    if limit and level > limit:
        return ERR_LEVEL_LIMIT_UP
    return ERR_OK


def _master_qualified(world, player):
    return _level(player) >= int(_basic(world).get('master_level', 0))


def _master_quota_ok(world, mentor):
    quota = _student_quota(world, int(mentor.get('mentor_point', 0)))
    return len(_active_students(mentor)) < quota


def _add_relation(master_state, student_state, mwire, swire, now):
    m = master_state['mentor']
    s = student_state['mentor']
    m['my_students'][swire] = 0
    m['my_student_ts'] = now
    m['new_student'] = swire
    m['is_qualified'] = 1
    _recount_active(m)
    m['recruit_request'].pop(swire, None)
    m['apply_request'].pop(swire, None)
    m['delete_request'].pop(swire, None)
    s['my_master'] = mwire
    s['new_master'] = mwire
    s['apply_request'].pop(mwire, None)
    s['recruit_request'].pop(mwire, None)
    s['delete_request'].pop(mwire, None)


def _remove_relation(master_state, student_state, mwire, swire):
    m = master_state['mentor']
    s = student_state['mentor']
    m['my_students'].pop(swire, None)
    _recount_active(m)
    if m.get('new_student') == swire:
        m['new_student'] = b''
    m['apply_request'].pop(swire, None)
    m['recruit_request'].pop(swire, None)
    m['delete_request'].pop(swire, None)
    if s.get('my_master') == mwire:
        s['my_master'] = b''
    if s.get('new_master') == mwire:
        s['new_master'] = b''
    s['apply_request'].pop(mwire, None)
    s['recruit_request'].pop(mwire, None)
    s['delete_request'].pop(mwire, None)


def _add_personal_relation(master_state, student_state, mwire, swire):
    m = master_state['mentor']
    s = student_state['mentor']
    m['personal_student'] = swire
    m['is_personal_qualified'] = 1
    s['personal_master'] = mwire
    m['apply_request'].pop(swire, None)
    s['recruit_request'].pop(mwire, None)


def _clear_chuangong_fields(player_state, other_wire):
    mentor = player_state['mentor']
    mentor['chuangonging'] = False
    mentor['chuangong_other_id'] = b''
    if mentor.get('new_student') == other_wire:
        mentor['new_student'] = b''
    if mentor.get('new_master') == other_wire:
        mentor['new_master'] = b''


def _chuangong_row(world):
    return _tw_get(world, 'mentor_chuangong', 1) or {}


def _chuangong_reward(world):
    rows = world.tw.rows.get('mentor_task_data') or {}
    row = rows.get(1)
    if row is None and rows:
        row = rows[min(rows)]
    if row is None:
        return 0, 0
    return int(row.get('taoli', 0)), int(row.get('shimen_exp', 0))


def _forget_pair(state, master, student):
    key = (master, student)
    state.chuangong_invite.pop(key, None)
    state.chuangong_confirm.pop(key, None)
    state.chuangong.pop(key, None)


async def _start_chuangong(world, state, master, student):
    now = _now()
    duration = int(_chuangong_row(world).get('last_time', 0))
    key = (master.session.char.id, student.session.char.id)
    mwire, swire = (_wire(world, pid) for pid in key)

    def begin(doc, other):
        p8_social.restore(doc)
        _clear_chuangong_fields(doc, other)
        doc['mentor'].update(chuangonging=True, chuangong_other_id=other, chuangong_time=now)
        return b'p8_mentor:chuangong_begin'

    def started():
        state.chuangong[key] = {
            'master': key[0], 'student': key[1],
            'start': now, 'end': now + duration, 'duration': duration,
        }
        state.chuangong_invite.pop(key, None)
        state.chuangong_confirm.pop(key, None)

    await _save_pair(world, 'chuangong_begin', master, lambda doc: begin(doc, swire),
                     student, lambda doc: begin(doc, mwire), on_commit=started)
    return {'change_space_flag': 0, 'master_id': mwire, 'student_id': swire,
            'master_nick': _nick(master), 'student_nick': _nick(student),
            'other_id': swire, 'last_time': duration, 'start_time': now,
            'end_time': now + duration}


async def _end_chuangong(world, state, key, finished):
    session = state.chuangong.get(key)
    if session is None:
        return False
    m_raw, s_raw = key
    master = _online(world, m_raw)
    student = _online(world, s_raw)
    # Never settle just the remaining player. A pending session can be retried
    # once both characters are available or after a failed database commit.
    if master is None or student is None:
        return False
    async with _held(world, master, student) as held:
        if held is None:
            return False
        now = _now()
        mwire = _wire(world, m_raw)
        swire = _wire(world, s_raw)
        taoli, exp = _chuangong_reward(world) if finished else (0, 0)
        level_up = None

        def mutate_master(doc):
            nonlocal level_up
            p8_social.restore(doc)
            _clear_chuangong_fields(doc, swire)
            if finished:
                mentor = doc['mentor']
                mentor['taolizhi'] += taoli
                mentor['today_add_taolizhi'] += taoli
                mentor['mentor_point'] += exp
                mentor['today_add_point'] += exp
                mentor['chuangong_info'][swire] = mentor['chuangong_info'].get(swire, 0) + 1
                mentor['chuangong_time'] = now
                old = mentor['mentor_level']
                new = _mentor_level_for(world, mentor['mentor_point'])
                mentor['mentor_level'] = new
                if new > old:
                    level_up = new
            return b'p8_mentor:chuangong_end'

        def mutate_student(doc):
            p8_social.restore(doc)
            _clear_chuangong_fields(doc, mwire)
            return b'p8_mentor:chuangong_end'

        await _save_pair(world, 'chuangong_end', master, mutate_master, student, mutate_student,
                         on_commit=lambda: state.chuangong.pop(key))
        await _flush(world, held)
        data = {'master_id': mwire, 'student_id': swire,
                'reason': 'finish' if finished else 'stop',
                'taoli': taoli, 'shimen_exp': exp, 'duration': session['duration']}
        for player in held:
            await player.session.reply('mentor_chuangong_end_notify', dict(data))
        if finished:
            await _event(master, E_ADD_TAOLIZHI, 0, {'num': taoli})
            await _event(master, E_ADD_MENTOR_POINT, 0, {'delta': exp})
            if level_up is not None:
                await _event(master, E_MENTOR_LEVEL_UP, 0, {'level': level_up})
        return True


async def _settle_locked(world, state):
    now = _now()
    due = [key for key, session in list(state.chuangong.items()) if session['end'] <= now]
    for key in due:
        await _end_chuangong(world, state, key, True)


async def settle_due(world):
    """Public helper: finish any chuangong session whose timer elapsed."""
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)


# ---------------------------------------------------------------------------
# Posters / recruit board / requests
# ---------------------------------------------------------------------------
def _poster_text(tw, content):
    """TW mentor_apply_edit_popup.py:112–136 → mentor_service.py:273–279.

    The client submits {'msg': text} for both tabs. Preserve direct text for
    older local clients. Use SensitiveSDKManager.check_content:75's offline
    literal shield check and SensitiveManager.check_words:74's intercept
    expressions. No remote SDK service is contacted (server-only draft).
    """
    if type(content) is dict:
        content = content.get('msg') if set(content) == {'msg'} else None
    if isinstance(content, bytes):
        try:
            content = content.decode('utf8')
        except UnicodeDecodeError:
            return ''
    if not isinstance(content, str) or not 0 < len(content) <= MAX_POSTER_LEN:
        return ''
    if not content.isprintable() or not (text := content.strip()):
        return ''
    patterns = generation_index(tw, 'mentor', 'intercept', lambda: tuple(
        re.compile(row['word']) for row in tw.rows['sensitive_intercept'].values()))
    if any(pattern.search(text) for pattern in patterns):
        return ''
    if any(row['word'] in text for row in tw.rows['sensitive_shield'].values()):
        return ''
    return text


async def _post_poster(world, session, content, poster_type):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        event = E_UPDATE_APPLICATION if poster_type == POSTER_TYPE_APPLY else E_UPDATE_RECRUITMENT
        text = _poster_text(world.tw, content)
        if not text:
            await _respond(session, event, ERR_INVALID_MSG, {})
            return
        async with _held(world, caller) as held:
            if held is None:
                return
            now = _now()
            root = _root(caller)
            if int(root.get('next_poster_ts', 0)) > now:
                await _respond(session, event, ERR_MODIFY_POSTER_TOO_FREQUENT, {})
                return

            def mutate(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['my_poster']['msg'] = text
                mentor['my_poster'][poster_type] = {'content': text, 'ts': now}
                mentor['next_poster_ts'] = now + POSTER_EXPIRE_GAP
                return b'p8_mentor:post'

            await _save(world, caller, 'post', mutate)
            await _flush(world, held)
            await _respond(session, event, 0, {
                'type': poster_type, 'poster_type': poster_type,
                'content': text, 'ts': now})


async def _op_student_post_application(world, session, args):
    await _post_poster(world, session, args[0], POSTER_TYPE_APPLY)


async def _op_master_post_recruitment(world, session, args):
    await _post_poster(world, session, args[0], POSTER_TYPE_RECRUIT)


async def _op_student_apply_master(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        master_raw = _raw(world, args[0])
        ev = E_APPLY_MASTER
        if master_raw is None or master_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        master = _online(world, master_raw)
        if master is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, master) as held:
            if held is None:
                return
            now = _now()
            croot = _root(caller)
            mroot = _root(master)
            cwire = _wire(world, caller.session.char.id)
            mwire = _wire(world, master_raw)
            err = _check_student_level(world, caller)
            if err:
                await _respond(session, ev, err, {})
                return
            if croot.get('my_master'):
                await _respond(session, ev, ERR_ALREADY_HAS_MASTER, {})
                return
            if croot.get('is_qualified') or croot.get('is_personal_qualified'):
                await _respond(session, ev, ERR_QUALIFIED_MASTER, {})
                return
            if croot.get('is_personal_qualified'):
                await _respond(session, ev,
                               ERR_ALREADY_HAS_NEW_MASTER_CANNOT_APPLY_PERSONAL, {})
                return
            if not _master_qualified(world, master):
                await _respond(session, ev, ERR_TARGET_NOT_QUALIFIED_MASTER, {})
                return
            _prune_requests(mroot, now)
            if not _master_quota_ok(world, mroot):
                await _respond(session, ev, ERR_TARGET_STUDENT_QUOTA_EXCEED, {})
                return
            if cwire in mroot['apply_request']:
                await _respond(session, ev, ERR_TOO_MUCH_REQUEST, {})
                return
            if len(mroot['apply_request']) >= MAX_REQUEST_LEN:
                await _respond(session, ev, ERR_TARGET_TOO_MUCH_REQUEST, {})
                return

            def mutate(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['apply_request'][cwire] = now
                return b'p8_mentor:apply_master'

            await _save(world, master, 'apply_master', mutate)
            await _flush(world, held)
            data = {'master_id': mwire, 'student_id': cwire,
                    'master_nick': _nick(master), 'student_nick': _nick(caller)}
            await _respond(session, ev, 0, data)
            await _event(master, E_APPLY_MASTER_NOTIFY, 0, {
                **data, 'pid': cwire, 'target_nick': _nick(caller),
                'level': _level(caller), 'school': _school(caller)})


async def _op_master_recruit_student(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        student_raw = _raw(world, args[0])
        ev = E_RECRUIT_STUDENT
        if student_raw is None or student_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        student = _online(world, student_raw)
        if student is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, student) as held:
            if held is None:
                return
            now = _now()
            croot = _root(caller)
            sroot = _root(student)
            mwire = _wire(world, caller.session.char.id)
            swire = _wire(world, student_raw)
            if not _master_qualified(world, caller):
                await _respond(session, ev, ERR_NOT_QUALIFIED_MASTER, {})
                return
            if not _master_quota_ok(world, croot):
                await _respond(session, ev, ERR_STUDENT_QUOTA_EXCEED, {})
                return
            err = _check_student_level(world, student)
            if err:
                await _respond(session, ev, err, {})
                return
            if sroot.get('my_master'):
                await _respond(session, ev, ERR_TARGET_ALREADY_HAS_MASTER, {})
                return
            _prune_requests(sroot, now)
            if mwire in sroot['recruit_request']:
                await _respond(session, ev, ERR_TOO_MUCH_REQUEST, {})
                return
            if len(sroot['recruit_request']) >= MAX_REQUEST_LEN:
                await _respond(session, ev, ERR_TARGET_TOO_MUCH_REQUEST, {})
                return

            def mutate(doc):
                p8_social.restore(doc)
                doc['mentor']['recruit_request'][mwire] = now
                return b'p8_mentor:recruit_student'

            await _save(world, student, 'recruit_student', mutate)
            await _flush(world, held)
            data = {'master_id': mwire, 'student_id': swire,
                    'master_nick': _nick(caller), 'student_nick': _nick(student)}
            await _respond(session, ev, 0, data)
            await _event(student, E_RECRUIT_STUDENT_NOTIFY, 0, {
                **data, 'pid': mwire, 'target_nick': _nick(caller),
                'level': _level(caller), 'school': _school(caller)})


async def _op_student_tackle_recruitment(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_TACKLE_RECRUITMENT
        master_raw = _raw(world, args[0])
        choice = bool(args[1])
        if master_raw is None or master_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        master = _online(world, master_raw)
        if master is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, master) as held:
            if held is None:
                return
            now = _now()
            croot = _root(caller)
            mroot = _root(master)
            cwire = _wire(world, caller.session.char.id)
            mwire = _wire(world, master_raw)
            _prune_requests(croot, now)
            if mwire not in croot['recruit_request']:
                await _respond(session, ev, ERR_NO_SUCH_REQUEST, {})
                return
            if not choice:
                def mutate(doc):
                    p8_social.restore(doc)
                    doc['mentor']['recruit_request'].pop(mwire, None)
                    doc['mentor']['my_student_ts'] = doc['mentor'].get('my_student_ts', 0)
                    return b'p8_mentor:tackle_recruitment_no'

                await _save(world, caller, 'tackle_recruitment_no', mutate)
                await _flush(world, held)
                await _respond(session, ev, 0, {'master_id': mwire, 'student_id': cwire,
                                                'choice': 0})
                await _event(master, E_TACKLE_REQUEST_NOTIFY, 0, {
                    'quest_type': E_BECOME_STUDENT_REQUEST, 'choice': False,
                    'target_nick': _nick(caller), 'master_id': mwire,
                    'student_id': cwire})
                return
            err = _check_student_level(world, caller)
            if err:
                await _respond(session, ev, err, {})
                return
            if croot.get('my_master'):
                await _respond(session, ev, ERR_ALREADY_HAS_MASTER, {})
                return
            if not _master_qualified(world, master):
                await _respond(session, ev, ERR_TARGET_NOT_QUALIFIED_MASTER, {})
                return
            if not _master_quota_ok(world, mroot):
                await _respond(session, ev, ERR_STUDENT_QUOTA_EXCEED, {})
                return

            def mutate_master(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['my_students'][cwire] = 0
                mentor['my_student_ts'] = now
                mentor['new_student'] = cwire
                mentor['is_qualified'] = 1
                _recount_active(mentor)
                mentor['recruit_request'].pop(cwire, None)
                mentor['delete_request'].pop(cwire, None)
                return b'p8_mentor:accept_recruitment'

            def mutate_student(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['my_master'] = mwire
                mentor['new_master'] = mwire
                mentor['recruit_request'].pop(mwire, None)
                mentor['apply_request'].pop(mwire, None)
                mentor['delete_request'].pop(mwire, None)
                return b'p8_mentor:accept_recruitment_student'

            await _save_pair(world, 'accept_recruitment', master, mutate_master, caller, mutate_student)
            await _flush(world, held)
            data = {'relation_cmd': ADD_RELATION_CMD, 'master_id': mwire,
                    'student_id': cwire, 'master_nick': _nick(master),
                    'student_nick': _nick(caller)}
            await _respond(session, ev, 0, data)
            await _event(master, E_MODIFY_RELATION_NOTIFY, 0, data)
            await _event(caller, E_MODIFY_RELATION_NOTIFY, 0, data)
            await _event(master, E_TACKLE_REQUEST_NOTIFY, 0, {
                'quest_type': E_BECOME_STUDENT_REQUEST, 'choice': True,
                'target_nick': _nick(caller), 'master_id': mwire,
                'student_id': cwire})


async def _op_master_tackle_application(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_TACKLE_APPLICATION
        student_raw = _raw(world, args[0])
        choice = bool(args[1])
        if student_raw is None or student_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        student = _online(world, student_raw)
        if student is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, student) as held:
            if held is None:
                return
            now = _now()
            croot = _root(caller)
            sroot = _root(student)
            mwire = _wire(world, caller.session.char.id)
            swire = _wire(world, student_raw)
            _prune_requests(croot, now)
            if swire not in croot['apply_request']:
                await _respond(session, ev, ERR_NO_SUCH_REQUEST, {})
                return
            if not choice:
                def mutate(doc):
                    p8_social.restore(doc)
                    doc['mentor']['apply_request'].pop(swire, None)
                    return b'p8_mentor:tackle_application_no'

                await _save(world, caller, 'tackle_application_no', mutate)
                await _flush(world, held)
                await _respond(session, ev, 0, {'master_id': mwire,
                                                'student_id': swire, 'choice': 0})
                await _event(student, E_TACKLE_REQUEST_NOTIFY, 0, {
                    'quest_type': E_BECOME_MASTER_REQUEST, 'choice': False,
                    'target_nick': _nick(caller), 'master_id': mwire,
                    'student_id': swire})
                return
            if not _master_qualified(world, caller):
                await _respond(session, ev, ERR_NOT_QUALIFIED_MASTER, {})
                return
            if not _master_quota_ok(world, croot):
                await _respond(session, ev, ERR_STUDENT_QUOTA_EXCEED, {})
                return
            if sroot.get('my_master'):
                await _respond(session, ev, ERR_TARGET_ALREADY_HAS_MASTER, {})
                return
            err = _check_student_level(world, student)
            if err:
                await _respond(session, ev, err, {})
                return

            def mutate_master(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['my_students'][swire] = 0
                mentor['my_student_ts'] = now
                mentor['new_student'] = swire
                mentor['is_qualified'] = 1
                _recount_active(mentor)
                mentor['apply_request'].pop(swire, None)
                mentor['delete_request'].pop(swire, None)
                return b'p8_mentor:accept_application'

            def mutate_student(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['my_master'] = mwire
                mentor['new_master'] = mwire
                mentor['apply_request'].pop(mwire, None)
                mentor['recruit_request'].pop(mwire, None)
                mentor['delete_request'].pop(mwire, None)
                return b'p8_mentor:accept_application_student'

            await _save_pair(world, 'accept_application', caller, mutate_master, student, mutate_student)
            await _flush(world, held)
            data = {'relation_cmd': ADD_RELATION_CMD, 'master_id': mwire,
                    'student_id': swire, 'master_nick': _nick(caller),
                    'student_nick': _nick(student)}
            await _respond(session, ev, 0, data)
            await _event(student, E_MODIFY_RELATION_NOTIFY, 0, data)
            await _event(caller, E_MODIFY_RELATION_NOTIFY, 0, data)
            await _event(student, E_TACKLE_REQUEST_NOTIFY, 0, {
                'quest_type': E_BECOME_MASTER_REQUEST, 'choice': True,
                'target_nick': _nick(caller), 'master_id': mwire,
                'student_id': swire})


async def _op_student_apply_personal_master(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_APPLY_PERSONAL_MASTER
        master_raw = _raw(world, args[0])
        if master_raw is None or master_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        master = _online(world, master_raw)
        if master is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, master) as held:
            if held is None:
                return
            now = _now()
            croot = _root(caller)
            mroot = _root(master)
            c_raw = caller.session.char.id
            m_raw = master_raw
            cwire = _wire(world, c_raw)
            mwire = _wire(world, m_raw)
            err = _check_student_level(world, caller)
            if err:
                await _respond(session, ev, err, {})
                return
            if croot.get('my_master'):
                await _respond(session, ev, ERR_ALREADY_HAS_MASTER, {})
                return
            if croot.get('personal_master'):
                await _respond(session, ev, ERR_SELF_ALREADY_HAS_PERSONAL_RELATION, {})
                return
            if mroot.get('personal_student'):
                await _respond(session, ev, ERR_OTHER_ALREADY_HAS_PERSONAL_RELATION, {})
                return
            if not _master_qualified(world, master):
                await _respond(session, ev, ERR_NOT_QUALIFIED_PERSONAL_MASTER, {})
                return
            if c_raw in state.personal_applies.get(m_raw, {}):
                await _respond(session, ev, ERR_TOO_MUCH_REQUEST, {})
                return

            def mutate(doc):
                p8_social.restore(doc)
                doc['mentor']['apply_request'][cwire] = now
                return b'p8_mentor:personal_apply'

            await _save(world, master, 'personal_apply', mutate)
            state.personal_applies.setdefault(m_raw, {})[c_raw] = now
            await _flush(world, held)
            data = {'master_id': mwire, 'student_id': cwire,
                    'master_nick': _nick(master), 'student_nick': _nick(caller)}
            await _respond(session, ev, 0, data)
            await _event(master, E_APPLY_PERSONAL_MASTER_NOTIFY, 0, {
                **data, 'pid': cwire, 'target_nick': _nick(caller)})


async def _op_master_tackle_personal_application(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_TACKLE_PERSONAL_APPLICATION
        student_raw = _raw(world, args[0])
        choice = bool(args[1])
        if student_raw is None or student_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        student = _online(world, student_raw)
        if student is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, student) as held:
            if held is None:
                return
            c_raw = caller.session.char.id
            s_raw = student_raw
            cwire = _wire(world, c_raw)
            swire = _wire(world, s_raw)
            pending = state.personal_applies.get(c_raw, {})
            if s_raw not in pending and swire not in _root(caller)['apply_request']:
                await _respond(session, ev, ERR_NO_SUCH_REQUEST, {})
                return
            if not choice:
                pending.pop(s_raw, None)

                def mutate(doc):
                    p8_social.restore(doc)
                    doc['mentor']['apply_request'].pop(swire, None)
                    return b'p8_mentor:personal_apply_no'

                await _save(world, caller, 'personal_apply_no', mutate)
                await _flush(world, held)
                await _respond(session, ev, 0, {'master_id': cwire,
                                                'student_id': swire, 'choice': 0})
                await _event(student, E_TACKLE_REQUEST_NOTIFY, 0, {
                    'quest_type': E_BECOME_PERSONAL_MASTER_REQUEST, 'choice': False,
                    'target_nick': _nick(caller), 'master_id': cwire,
                    'student_id': swire})
                return
            croot = _root(caller)
            sroot = _root(student)
            if croot.get('personal_student'):
                await _respond(session, ev, ERR_ALREADY_HAS_PERSONAL_RELATION, {})
                return
            if sroot.get('personal_master'):
                await _respond(session, ev, ERR_OTHER_ALREADY_HAS_PERSONAL_RELATION, {})
                return

            def mutate_master(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['personal_student'] = swire
                mentor['is_personal_qualified'] = 1
                mentor['apply_request'].pop(swire, None)
                return b'p8_mentor:accept_personal_apply'

            def mutate_student(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['personal_master'] = cwire
                mentor['apply_request'].pop(cwire, None)
                return b'p8_mentor:accept_personal_apply_student'

            def accepted():
                pending.pop(s_raw, None)
                state.personal_pairs[c_raw] = s_raw

            await _save_pair(world, 'accept_personal_apply', caller, mutate_master,
                             student, mutate_student, on_commit=accepted)
            await _flush(world, held)
            data = {'relation_cmd': ADD_PERSONAL_RELATION_CMD,
                    'master_id': cwire, 'student_id': swire,
                    'master_nick': _nick(caller), 'student_nick': _nick(student)}
            await _respond(session, ev, 0, data)
            await _event(student, E_MODIFY_RELATION_NOTIFY, 0, data)
            await _event(caller, E_MODIFY_RELATION_NOTIFY, 0, data)
            await _event(student, E_TACKLE_REQUEST_NOTIFY, 0, {
                'quest_type': E_BECOME_PERSONAL_MASTER_REQUEST, 'choice': True,
                'target_nick': _nick(caller), 'master_id': cwire,
                'student_id': swire})


async def _op_master_recruit_personal_student(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_RECRUIT_PERSONAL_STUDENT
        student_raw = _raw(world, args[0])
        if student_raw is None or student_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        student = _online(world, student_raw)
        if student is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, student) as held:
            if held is None:
                return
            now = _now()
            c_raw = caller.session.char.id
            s_raw = student_raw
            cwire = _wire(world, c_raw)
            swire = _wire(world, s_raw)
            croot = _root(caller)
            sroot = _root(student)
            if not _master_qualified(world, caller):
                await _respond(session, ev, ERR_NOT_QUALIFIED_PERSONAL_MASTER, {})
                return
            if croot.get('personal_student'):
                await _respond(session, ev, ERR_ALREADY_HAS_PERSONAL_RELATION, {})
                return
            if sroot.get('personal_master'):
                await _respond(session, ev, ERR_OTHER_ALREADY_HAS_PERSONAL_RELATION, {})
                return
            err = _check_student_level(world, student)
            if err:
                await _respond(session, ev, err, {})
                return
            if c_raw in state.personal_recruits.get(s_raw, {}):
                await _respond(session, ev, ERR_TOO_MUCH_REQUEST, {})
                return

            def mutate(doc):
                p8_social.restore(doc)
                doc['mentor']['recruit_request'][cwire] = now
                return b'p8_mentor:personal_recruit'

            await _save(world, student, 'personal_recruit', mutate)
            state.personal_recruits.setdefault(s_raw, {})[c_raw] = now
            await _flush(world, held)
            data = {'master_id': cwire, 'student_id': swire,
                    'master_nick': _nick(caller), 'student_nick': _nick(student)}
            await _respond(session, ev, 0, data)
            await _event(student, E_RECRUIT_PERSONAL_STUDENT_NOTIFY, 0, {
                **data, 'pid': cwire, 'target_nick': _nick(caller)})


async def _op_student_tackle_personal_recruitment(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_TACKLE_PERSONAL_RECRUITMENT
        master_raw = _raw(world, args[0])
        choice = bool(args[1])
        if master_raw is None or master_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        master = _online(world, master_raw)
        if master is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, master) as held:
            if held is None:
                return
            c_raw = caller.session.char.id
            m_raw = master_raw
            cwire = _wire(world, c_raw)
            mwire = _wire(world, m_raw)
            croot = _root(caller)
            mroot = _root(master)
            pending = state.personal_recruits.get(c_raw, {})
            if m_raw not in pending and mwire not in croot.get('recruit_request', {}):
                await _respond(session, ev, ERR_NO_SUCH_REQUEST, {})
                return
            if not choice:
                pending.pop(m_raw, None)

                def mutate(doc):
                    p8_social.restore(doc)
                    doc['mentor']['recruit_request'].pop(mwire, None)
                    return b'p8_mentor:personal_recruit_no'

                await _save(world, caller, 'personal_recruit_no', mutate)
                await _flush(world, held)
                await _respond(session, ev, 0, {'master_id': mwire,
                                                'student_id': cwire, 'choice': 0})
                await _event(master, E_TACKLE_REQUEST_NOTIFY, 0, {
                    'quest_type': E_BECOME_PERSONAL_STUDENT_REQUEST, 'choice': False,
                    'target_nick': _nick(caller), 'master_id': mwire,
                    'student_id': cwire})
                return
            if not _master_qualified(world, master):
                await _respond(session, ev, ERR_NOT_QUALIFIED_PERSONAL_MASTER, {})
                return
            if croot.get('personal_master'):
                await _respond(session, ev, ERR_SELF_ALREADY_HAS_PERSONAL_RELATION, {})
                return
            if mroot.get('personal_student'):
                await _respond(session, ev, ERR_OTHER_ALREADY_HAS_PERSONAL_RELATION, {})
                return

            def mutate_master(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['personal_student'] = cwire
                mentor['is_personal_qualified'] = 1
                mentor['recruit_request'].pop(cwire, None)
                return b'p8_mentor:accept_personal_recruit'

            def mutate_student(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['personal_master'] = mwire
                mentor['recruit_request'].pop(mwire, None)
                return b'p8_mentor:accept_personal_recruit_student'

            def accepted():
                pending.pop(m_raw, None)
                state.personal_pairs[m_raw] = c_raw

            await _save_pair(world, 'accept_personal_recruit', master, mutate_master,
                             caller, mutate_student, on_commit=accepted)
            await _flush(world, held)
            data = {'relation_cmd': ADD_PERSONAL_RELATION_CMD,
                    'master_id': mwire, 'student_id': cwire,
                    'master_nick': _nick(master), 'student_nick': _nick(caller)}
            await _respond(session, ev, 0, data)
            await _event(master, E_MODIFY_RELATION_NOTIFY, 0, data)
            await _event(caller, E_MODIFY_RELATION_NOTIFY, 0, data)
            await _event(master, E_TACKLE_REQUEST_NOTIFY, 0, {
                'quest_type': E_BECOME_PERSONAL_STUDENT_REQUEST, 'choice': True,
                'target_nick': _nick(caller), 'master_id': mwire,
                'student_id': cwire})


async def _op_rpc_mentor_real_recruit_personal_student(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_MENTOR_REAL_RECRUIT_PERSONAL_STUDENT
        student_raw = _raw(world, args[0])
        if student_raw is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        c_raw = caller.session.char.id
        if state.personal_pairs.get(c_raw) != student_raw:
            # Allow finalizing a directly established transient pair.
            root = _root(caller)
            if root.get('personal_student') != _wire(world, student_raw):
                await _respond(session, ev, ERR_NO_SUCH_REQUEST, {})
                return
        # Prefer the real online student for the relation notification.
        student = _online(world, student_raw)
        if student is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, student) as held:
            if held is None:
                return
            cwire = _wire(world, c_raw)
            swire = _wire(world, student_raw)
            data = {'relation_cmd': ADD_PERSONAL_RELATION_CMD,
                    'master_id': cwire, 'student_id': swire,
                    'master_nick': _nick(caller), 'student_nick': _nick(student)}
            await _respond(session, ev, 0, data)
            await _event(student, E_MODIFY_RELATION_NOTIFY, 0, data)


def _poster_matches(filters, player):
    # mentor_list_board.py:262/503 filters by school, nickname or number_id.
    # Do not treat a local character id as an official numeric player id.
    school = filters.get('school', 0)
    if type(school) is not int or school and _school(player) != school:
        return False
    if 'nickname' in filters:
        nick = filters['nickname']
        if isinstance(nick, bytes):
            try:
                nick = nick.decode('utf-8')
            except UnicodeDecodeError:
                return False
        if not isinstance(nick, str) or nick != _nick(player):
            return False
    if 'number_id' in filters:
        own = _base(player).get('number_id')
        if not own or filters['number_id'] != own:
            return False
    return True


def _poster_entry(world, player, poster, kind):
    root = _root(player)
    pid = _wire(world, player.session.char.id)
    # mentor_list_board.py:283,308,319,322 sorts custom_list.values(),
    # indexes each value by id, and reads nickname, msg and mentor_level.
    info = dict(id=pid, pid=pid, nickname=_nick(player), level=_level(player),
                school=_school(player), body_type=_body_type(player),
                mentor_level=int(root.get('mentor_level', 0)),
                msg=poster.get('content', ''), ts=int(poster.get('ts', 0)))
    props = player.actor.properties
    if props.has_root('guild'):
        info['guild_name'] = _root(player, 'guild').get('name', '')
    if kind == POSTER_TYPE_RECRUIT:
        info.update(master_id=pid, apprentice_no=_student_quota(world, int(root.get('mentor_point', 0))),
                    active_student_count=len(_active_students(root)))
    else:
        info.update(student_id=pid)
    return info


async def _pull_posters(world, session, args, kind):
    state = _state(world)
    recruit = kind == POSTER_TYPE_RECRUIT
    event = E_PULL_RECRUITMENT if recruit else E_PULL_APPLICATION
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        filters = args[0]
        if (type(filters) is not dict or len(filters) > 16 or not all(
                type(x) is int or type(x) in (str, bytes) and len(x) <= 128
                for x in (*filters, *filters.values()))):
            await _respond(session, event, ERR_INVALID_MSG, {}, filter={})
            return
        async with _held(world, caller) as held:
            if held is None:
                return
            now = _now()
            rows = {}
            for peer in world.players.values():
                if not _live(world, peer) or not _poster_matches(filters, peer):
                    continue
                root = _root(peer)
                poster = root.get('my_poster', {}).get(kind)
                if not poster or not 0 <= now - int(poster.get('ts', 0)) < POSTER_EXPIRE_GAP:
                    continue
                if recruit:
                    if not _master_qualified(world, peer) or not _master_quota_ok(world, root):
                        continue
                elif root.get('my_master') or _check_student_level(world, peer):
                    continue
                info = _poster_entry(world, peer, poster, kind)
                rows[info['id']] = info
            # mentor_service.py:213 indexes its cache by the top-level filter.
            await _respond(session, event, 0, rows, filter=filters)


async def _op_mentor_pull_application(world, session, args):
    await _pull_posters(world, session, args, POSTER_TYPE_APPLY)


async def _op_mentor_pull_recruitment(world, session, args):
    await _pull_posters(world, session, args, POSTER_TYPE_RECRUIT)


async def _op_mentor_clear_request(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        async with _held(world, caller) as held:
            if held is None:
                return
            c_raw = caller.session.char.id
            cwire = _wire(world, c_raw)

            def mutate(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                for key in ('apply_request', 'recruit_request', 'delete_request'):
                    mentor[key].clear()
                return b'p8_mentor:clear_request'

            await _save(world, caller, 'clear_request', mutate)
            state.personal_applies.pop(c_raw, None)
            state.personal_recruits.pop(c_raw, None)
            for m_raw, pending in list(state.personal_applies.items()):
                pending.pop(c_raw, None)
            for s_raw, pending in list(state.personal_recruits.items()):
                pending.pop(c_raw, None)
            await _flush(world, held)
            await _respond(session, E_CLEAR_REQUEST, 0, {'pid': cwire})


# ---------------------------------------------------------------------------
# Graduation / delete relation
# ---------------------------------------------------------------------------
async def _op_mentor_begin_out_of_mentor(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_OUT_OF_MENTOR
        c_raw = caller.session.char.id
        croot = _root(caller)
        active = _active_students(croot)
        if not active:
            await _respond(session, ev, ERR_NOT_IN_RELATION, {})
            return
        chosen = None
        outing = croot.get('outing_student', b'')
        if isinstance(outing, bytes) and len(outing) == 12:
            for wire_pid in active:
                raw = _raw(world, wire_pid)
                if raw == _raw(world, outing):
                    chosen = raw
                    break
        if chosen is None:
            chosen = _raw(world, active[0])
        if chosen is None:
            await _respond(session, ev, ERR_NOT_IN_RELATION, {})
            return
        student = _online(world, chosen)
        if student is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, student) as held:
            if held is None:
                return
            basic = _basic(world)
            croot = _root(caller)
            sroot = _root(student)
            cwire = _wire(world, c_raw)
            swire = _wire(world, chosen)
            if swire not in croot.get('my_students', {}) or croot['my_students'].get(swire) != 0:
                await _respond(session, ev, ERR_NOT_IN_RELATION, {})
                return
            if sroot.get('my_master') != cwire:
                await _respond(session, ev, ERR_NOT_IN_RELATION, {})
                return
            if _level(student) < int(basic.get('graduate_level', 0)):
                await _respond(session, ev, ERR_CANNOT_BEGIN_OUT_TASK_AS_LEVEL_IS_NOT_ENOUGH, {})
                return
            sbase = _base(student)
            if int(sbase.get('max_xiuwei', 0)) < int(basic.get('graduate_xiuwei', 0)):
                await _respond(session, ev, ERR_CANNOT_BEGIN_OUT_TASK_AS_LEVEL_IS_NOT_ENOUGH, {})
                return
            if sroot.get('chuangonging') or croot.get('chuangonging'):
                await _respond(session, ev, ERR_CANNOT_BEGIN_OUT_TASK_AS_MASTER_IS_IN, {})
                return
            now = _now()

            def mutate_master(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['my_students'][swire] = 1
                mentor['outing_student'] = b''
                mentor['out_time'] = now
                mentor['my_student_ts'] = now
                _recount_active(mentor)
                mentor['delete_request'].pop(swire, None)
                return b'p8_mentor:graduate'

            def mutate_student(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['my_master'] = b''
                mentor['is_graduated'] = 1
                mentor['new_master'] = b''
                mentor['apply_request'].pop(cwire, None)
                mentor['recruit_request'].pop(cwire, None)
                mentor['delete_request'].pop(cwire, None)
                return b'p8_mentor:graduate_student'

            await _save_pair(world, 'graduate', caller, mutate_master, student, mutate_student,
                             on_commit=lambda: _forget_pair(state, c_raw, chosen))
            await _flush(world, held)
            data = {'master_id': cwire, 'student_id': swire,
                    'master_nick': _nick(caller), 'student_nick': _nick(student),
                    'title': int(basic.get('graduate_title', 0))}
            await _respond(session, ev, 0, data)
            await _event(student, ev, 0, data)


async def _op_mentor_request_delete_relation(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_DELETE_RELATION_REQUEST
        target_raw = _raw(world, args[0])
        with_money = bool(args[1])
        if target_raw is None or target_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        target = _online(world, target_raw)
        if target is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, target) as held:
            if held is None:
                return
            now = _now()
            c_raw = caller.session.char.id
            croot = _root(caller)
            troot = _root(target)
            cwire = _wire(world, c_raw)
            twire = _wire(world, target_raw)
            caller_is_master = croot.get('my_students', {}).get(twire) == 0
            caller_is_student = croot.get('my_master') == twire
            if not caller_is_master and not caller_is_student:
                await _respond(session, ev, ERR_NOT_IN_RELATION, {})
                return
            # Must be mirrored on the partner too.
            if caller_is_master and troot.get('my_master') != cwire:
                await _respond(session, ev, ERR_NOT_IN_RELATION, {})
                return
            if caller_is_student and troot.get('my_students', {}).get(cwire) != 0:
                await _respond(session, ev, ERR_NOT_IN_RELATION, {})
                return
            basic = _basic(world)
            week_cap = int(basic.get('break_limit_per_week', 0))
            if week_cap and len(croot.get('del_members_this_week', [])) >= week_cap:
                await _respond(session, ev, ERR_DELETE_RELATION_TOO_MUCH_THIS_WEEK, {})
                return
            break_cd = int(basic.get('break_up_cd', 0)) * 3600
            last = int(croot.get('delete_relation_ts', 0))
            if break_cd and last and now - last < break_cd:
                await _respond(session, ev, ERR_IN_CD, {})
                return
            if croot.get('chuangonging') or troot.get('chuangonging'):
                await _respond(session, ev, ERR_DURING_DELETE_RELATION, {})
                return
            if cwire in troot.get('delete_request', {}):
                await _respond(session, ev, ERR_TOO_MUCH_REQUEST, {})
                return
            cost = int(basic['break_up_silver']) if with_money else 0
            silver = int(_base(caller).get('silver', 0))
            if with_money and silver < cost:
                await _respond(session, ev, ERR_NOT_ENOUGH_MONEY, {})
                return

            def mutate_caller(doc):
                p8_social.restore(doc)
                if with_money:
                    base = doc.setdefault('base', {})
                    base['silver'] = int(base.get('silver', 0)) - cost
                return b'p8_mentor:delete_request'

            def mutate_target(doc):
                p8_social.restore(doc)
                doc['mentor']['delete_request'][cwire] = 1 if with_money else 0
                return b'p8_mentor:delete_request_target'

            await _save_pair(world, 'delete_request', caller, mutate_caller, target, mutate_target)
            await _flush(world, held)
            master_id, student_id = (cwire, twire) if caller_is_master else (twire, cwire)
            data = {'master_id': master_id, 'student_id': student_id,
                    'requester': cwire, 'target_id': twire,
                    'with_money': 1 if with_money else 0, 'cost': cost}
            await _respond(session, ev, 0, data)
            await _event(target, ev, 0, {**data, 'pid': cwire,
                                         'target_nick': _nick(caller)})


async def _op_mentor_confirm_delete_relation_request(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_MODIFY_RELATION_NOTIFY
        requester_raw = _raw(world, args[0])
        if requester_raw is None or requester_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        requester = _online(world, requester_raw)
        if requester is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, requester) as held:
            if held is None:
                return
            now = _now()
            c_raw = caller.session.char.id
            croot = _root(caller)
            rroot = _root(requester)
            cwire = _wire(world, c_raw)
            rwire = _wire(world, requester_raw)
            if rwire not in croot.get('delete_request', {}):
                await _respond(session, ev, ERR_NO_SUCH_REQUEST, {})
                return
            caller_is_master = croot.get('my_master') != rwire and \
                croot.get('my_students', {}).get(rwire) == 0
            caller_is_student = croot.get('my_master') == rwire
            if not caller_is_master and not caller_is_student:
                await _respond(session, ev, ERR_NOT_IN_RELATION, {})
                return
            if caller_is_master:
                master, student = caller, requester
                master_raw, student_raw = c_raw, requester_raw
                mwire, swire = cwire, rwire
            else:
                master, student = requester, caller
                master_raw, student_raw = requester_raw, c_raw
                mwire, swire = rwire, cwire
            if student.session.char.id != student_raw or master.session.char.id != master_raw:
                await _respond(session, ev, ERR_NOT_IN_RELATION, {})
                return
            mroot = _root(master)
            sroot = _root(student)
            if mroot.get('my_students', {}).get(swire) != 0 or sroot.get('my_master') != mwire:
                await _respond(session, ev, ERR_NOT_IN_RELATION, {})
                return

            def mutate_master(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                mentor['my_students'].pop(swire, None)
                _recount_active(mentor)
                if mentor.get('new_student') == swire:
                    mentor['new_student'] = b''
                mentor['delete_request'].pop(swire, None)
                mentor['apply_request'].pop(swire, None)
                mentor['recruit_request'].pop(swire, None)
                mentor['delete_relation_ts'] = now
                if swire not in mentor['del_members_this_week']:
                    mentor['del_members_this_week'].append(swire)
                if mentor.get('chuangong_other_id') == swire:
                    mentor['chuangonging'] = False
                    mentor['chuangong_other_id'] = b''
                return b'p8_mentor:delete_relation'

            def mutate_student(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                if mentor.get('my_master') == mwire:
                    mentor['my_master'] = b''
                if mentor.get('new_master') == mwire:
                    mentor['new_master'] = b''
                mentor['delete_request'].pop(mwire, None)
                mentor['apply_request'].pop(mwire, None)
                mentor['recruit_request'].pop(mwire, None)
                mentor['delete_relation_ts'] = now
                if mwire not in mentor['del_members_this_week']:
                    mentor['del_members_this_week'].append(mwire)
                if mentor.get('chuangong_other_id') == mwire:
                    mentor['chuangonging'] = False
                    mentor['chuangong_other_id'] = b''
                return b'p8_mentor:delete_relation_student'

            await _save_pair(world, 'delete_relation', master, mutate_master, student, mutate_student,
                             on_commit=lambda: _forget_pair(state, master_raw, student_raw))
            await _flush(world, held)
            data = {'relation_cmd': DELETE_RELATION_CMD, 'master_id': mwire,
                    'student_id': swire, 'master_nick': _nick(master),
                    'student_nick': _nick(student)}
            await _respond(session, ev, 0, data)
            other = requester if caller is master else master
            if other is not None and other is not caller:
                await _event(other, ev, 0, data)


async def _op_mentor_abort_delete_relation_request(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_ABORT_DELETE_REQUEST
        target_raw = _raw(world, args[0])
        if target_raw is None or target_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        target = _online(world, target_raw)
        if target is None:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        async with _held(world, caller, target) as held:
            if held is None:
                return
            c_raw = caller.session.char.id
            cwire = _wire(world, c_raw)
            troot = _root(target)
            # The durable request records the paid flag in the debit transaction.
            # Only this build's 0/1 receipts can be cancelled, including after restart.
            paid = troot.get('delete_request', {}).get(cwire)
            if paid not in (0, 1):
                await _respond(session, ev, ERR_NO_SUCH_REQUEST, {})
                return
            cost = int(_basic(world)['break_up_silver']) if paid else 0

            def mutate_target(doc):
                p8_social.restore(doc)
                doc['mentor']['delete_request'].pop(cwire, None)
                return b'p8_mentor:abort_delete_request_target'

            def mutate_caller(doc):
                p8_social.restore(doc)
                if cost:
                    base = doc.setdefault('base', {})
                    base['silver'] = int(base.get('silver', 0)) + cost
                return b'p8_mentor:abort_delete_request'

            await _save_pair(world, 'abort_delete_request', caller, mutate_caller, target, mutate_target)
            await _flush(world, held)
            data = {'pid': cwire, 'target_id': _wire(world, target_raw)}
            await _respond(session, ev, 0, data)
            await _event(target, ev, 0, data)


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------
async def _op_refresh_mentor_task(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        async with _held(world, caller) as held:
            if held is None:
                return
            basic = _basic(world)
            common_n = int(basic.get('common_task', 0))
            personal_n = int(basic.get('personal_task', 0))
            rows = world.tw.rows.get('mentor_task_data') or {}
            ids = sorted(rows)
            common_ids = ids[:common_n]
            personal_ids = ids[common_n:common_n + personal_n]
            if len(personal_ids) < personal_n:
                personal_ids = ids[len(ids) - personal_n:] if personal_n else []
            now = _now()

            def mutate(doc):
                p8_social.restore(doc)
                mentor = doc['mentor']
                tasks = {}
                if common_ids:
                    tasks[0] = {int(tid): {'task_done_num': 0, 'personal': 0}
                                for tid in common_ids}
                if personal_ids:
                    tasks[1] = {int(tid): {'task_done_num': 0, 'personal': 1}
                                for tid in personal_ids}
                mentor['mentor_tasks'] = tasks
                mentor['refresh_ts'] = now
                mentor['init_tasks'] = [int(tid) for tid in (*common_ids, *personal_ids)]
                return b'p8_mentor:refresh_task'

            await _save(world, caller, 'refresh_task', mutate)
            await _flush(world, held)
            sent = {}
            if common_ids:
                sent['0'] = {str(tid): {'task_done_num': 0, 'personal': 0}
                             for tid in common_ids}
            if personal_ids:
                sent['1'] = {str(tid): {'task_done_num': 0, 'personal': 1}
                             for tid in personal_ids}
            await _respond(session, 0, 0, {'tasks': sent, 'refresh_ts': now})


# ---------------------------------------------------------------------------
# Chuangong
# ---------------------------------------------------------------------------
async def _op_mentor_try_request_chuangong(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_APPLY_CHUANGONG_NOTIFY
        student_raw = _raw(world, args[0])
        if student_raw is None or student_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        student = _online(world, student_raw)
        if student is None:
            await _respond(session, ev, ERR_NOT_ONLINE, {})
            return
        async with _held(world, caller, student) as held:
            if held is None:
                return
            now = _now()
            c_raw = caller.session.char.id
            croot = _root(caller)
            sroot = _root(student)
            cwire = _wire(world, c_raw)
            swire = _wire(world, student_raw)
            if croot.get('my_students', {}).get(swire) != 0:
                await _respond(session, ev, ERR_NOT_YOUR_STUDENT, {})
                return
            if sroot.get('my_master') != cwire:
                await _respond(session, ev, ERR_NOT_YOUR_STUDENT, {})
                return
            if croot.get('chuangonging'):
                await _respond(session, ev, ERR_HAS_CHUANGONG, {})
                return
            if sroot.get('chuangonging'):
                await _respond(session, ev, ERR_STUDENT_IN_CHUANGONG, {})
                return
            if caller.actor.body.spaceno != student.actor.body.spaceno:
                await _respond(session, ev, ERR_WRONG_SPACE, {})
                return
            cd = int(_chuangong_row(world).get('invitation_cd', 0))
            key = (c_raw, student_raw)
            last = state.last_invite.get(key, 0)
            if cd and last and now - last < cd:
                await _respond(session, ev, ERR_IN_CD, {})
                return
            state.last_invite[key] = now
            state.chuangong_invite[key] = {'ts': now, 'from': 'master'}
            state.chuangong_confirm.pop(key, None)
            data = {'master_id': cwire, 'student_id': swire, 'pid': cwire,
                    'master_nick': _nick(caller), 'student_nick': _nick(student)}
            await _respond(session, ev, 0, data)
            await _event(student, ev, 0, data)


async def _op_mentor_try_request_chuangong_by_student(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_APPLY_CHUANGONG_NOTIFY_FROM_STUDENT
        croot = _root(caller)
        mwire = croot.get('my_master', b'')
        master_raw = _raw(world, mwire)
        if master_raw is None:
            await _respond(session, ev, ERR_NOT_STUDENT, {})
            return
        master = _online(world, master_raw)
        if master is None:
            await _respond(session, ev, ERR_MASTER_NOT_ONLINE, {})
            return
        async with _held(world, caller, master) as held:
            if held is None:
                return
            now = _now()
            c_raw = caller.session.char.id
            m_raw = master_raw
            cwire = _wire(world, c_raw)
            mwire_w = _wire(world, m_raw)
            croot = _root(caller)
            mroot = _root(master)
            if croot.get('my_master') != mwire_w or \
                    mroot.get('my_students', {}).get(cwire) != 0:
                await _respond(session, ev, ERR_NOT_STUDENT, {})
                return
            if croot.get('chuangonging'):
                await _respond(session, ev, ERR_ALREADY_IN, {})
                return
            if mroot.get('chuangonging'):
                await _respond(session, ev, ERR_MASTER_ALREADY_IN, {})
                return
            if caller.actor.body.spaceno != master.actor.body.spaceno:
                await _respond(session, ev, ERR_MASTER_WRONG_SPACE, {})
                return
            cd = int(_chuangong_row(world).get('invitation_cd', 0))
            key = (m_raw, c_raw)
            last = state.last_invite.get(key, 0)
            if cd and last and now - last < cd:
                await _respond(session, ev, ERR_IN_CD, {})
                return
            state.last_invite[key] = now
            state.chuangong_invite[key] = {'ts': now, 'from': 'student'}
            state.chuangong_confirm.pop(key, None)
            data = {'master_id': mwire_w, 'student_id': cwire, 'pid': cwire,
                    'master_nick': _nick(master), 'student_nick': _nick(caller)}
            await _respond(session, ev, 0, data)
            await _event(master, ev, 0, data)


async def _op_mentor_confirm_chuangong(world, session, args):
    """Student confirms (agree, master_id)."""
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_APPLY_CHUANGONG_NOTIFY
        agree = bool(args[0])
        master_raw = _raw(world, args[1])
        if master_raw is None or master_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        master = _online(world, master_raw)
        if master is None:
            await _respond(session, ev, ERR_MASTER_NOT_ONLINE, {})
            return
        async with _held(world, caller, master) as held:
            if held is None:
                return
            c_raw = caller.session.char.id
            m_raw = master_raw
            cwire = _wire(world, c_raw)
            mwire = _wire(world, m_raw)
            key = (m_raw, c_raw)
            croot = _root(caller)
            mroot = _root(master)
            if croot.get('my_master') != mwire or \
                    mroot.get('my_students', {}).get(cwire) != 0:
                await _respond(session, ev, ERR_NOT_STUDENT, {})
                return
            if key not in state.chuangong_invite and key not in state.chuangong_confirm:
                await _respond(session, ev, ERR_NO_SUCH_REQUEST, {})
                return
            data = {'master_id': mwire, 'student_id': cwire,
                    'master_nick': _nick(master), 'student_nick': _nick(caller),
                    'agree': 1 if agree else 0}
            if not agree:
                state.chuangong_invite.pop(key, None)
                state.chuangong_confirm.pop(key, None)
                await _respond(session, ev, 0, data)
                await _event(master, ev, ERR_STUDENT_DONT_AGREE, data)
                return
            confirmed = state.chuangong_confirm.setdefault(key, set())
            if m_raw not in confirmed:
                confirmed.add(c_raw)
                await _respond(session, ev, 0, data)
                await _event(master, ev, 0, {**data, 'confirmed': 1, 'waiting_master': 1})
                return
            if croot.get('chuangonging') or mroot.get('chuangonging'):
                await _respond(session, ev, ERR_ALREADY_IN, {})
                return
            begin = await _start_chuangong(world, state, master, caller)
            await _flush(world, held)
            await _respond(session, ev, 0, data)
            await master.session.reply('mentor_chuangong_begin_notify', dict(begin))
            await caller.session.reply('mentor_chuangong_begin_notify', dict(begin))
            await _respond(session, E_APPLY_CHUANGONG_CONFIRM_FROM_MASTER, 0, {
                **data, 'state': 1})
            await _event(master, E_APPLY_CHUANGONG_CONFIRM_FROM_MASTER, 0, {
                **data, 'state': 1})


async def _op_mentor_confirm_chuangong_by_master(world, session, args):
    """Master confirms (agree, student_id)."""
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_APPLY_CHUANGONG_CONFIRM_FROM_MASTER
        agree = bool(args[0])
        student_raw = _raw(world, args[1])
        if student_raw is None or student_raw == caller.session.char.id:
            await _respond(session, ev, ERR_TARGET_NOT_LOCAL, {})
            return
        student = _online(world, student_raw)
        if student is None:
            await _respond(session, ev, ERR_NOT_ONLINE, {})
            return
        async with _held(world, caller, student) as held:
            if held is None:
                return
            c_raw = caller.session.char.id
            s_raw = student_raw
            cwire = _wire(world, c_raw)
            swire = _wire(world, s_raw)
            key = (c_raw, s_raw)
            croot = _root(caller)
            sroot = _root(student)
            if croot.get('my_students', {}).get(swire) != 0 or \
                    sroot.get('my_master') != cwire:
                await _respond(session, ev, ERR_NOT_YOUR_STUDENT, {})
                return
            if key not in state.chuangong_invite and key not in state.chuangong_confirm:
                await _respond(session, ev, ERR_NO_SUCH_REQUEST, {})
                return
            data = {'master_id': cwire, 'student_id': swire,
                    'master_nick': _nick(caller), 'student_nick': _nick(student),
                    'agree': 1 if agree else 0}
            if not agree:
                state.chuangong_invite.pop(key, None)
                state.chuangong_confirm.pop(key, None)
                await _respond(session, ev, 0, data)
                await _event(student, E_APPLY_CHUANGONG_NOTIFY, ERR_MASTER_DONT_AGREE, data)
                return
            confirmed = state.chuangong_confirm.setdefault(key, set())
            if s_raw not in confirmed:
                confirmed.add(c_raw)
                await _respond(session, ev, 0, {**data, 'waiting_student': 1})
                return
            if croot.get('chuangonging') or sroot.get('chuangonging'):
                await _respond(session, ev, ERR_ALREADY_IN, {})
                return
            begin = await _start_chuangong(world, state, caller, student)
            await _flush(world, held)
            await caller.session.reply('mentor_chuangong_begin_notify', dict(begin))
            await student.session.reply('mentor_chuangong_begin_notify', dict(begin))
            await _respond(session, ev, 0, {**data, 'state': 1})
            await _event(student, ev, 0, {**data, 'state': 1})


async def _op_mentor_stop_chuangong(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        ev = E_APPLY_CHUANGONG_CONFIRM_FROM_MASTER
        c_raw = caller.session.char.id
        key = None
        for pair in list(state.chuangong):
            if c_raw in pair:
                key = pair
                break
        if key is None:
            await _respond(session, ev, ERR_NOT_IN_RELATION, {})
            return
        if not await _end_chuangong(world, state, key, False):
            await _respond(session, ev, ERR_NOT_ONLINE, {})
            return
        await _respond(session, ev, 0, {'reason': 'stop', 'state': 0})


# ---------------------------------------------------------------------------
# Chuangong effect unlock / equip
# ---------------------------------------------------------------------------
def _usable_effect_stack(stack):
    return (isinstance(stack, dict) and stack.get('wrap_count', 0) > 0
            and not stack.get('locked') and not stack.get('is_lock'))


def _effect_source(player, raw):
    """Only legacy integers may select by template. Never substitute a lost ID."""
    key = text_id(raw)
    number = raw if type(raw) is int else None
    if not key and number is None:
        return None, None
    for bag in (NORMAL_BAG, 'mentor_stuffs_data'):
        items = player.actor.properties.snapshot_root(bag, View.STORE)
        if key:
            stack = items.get(key)
            if _usable_effect_stack(stack):
                return stack['No'], (bag, key)
        else:
            for iid, stack in item_entries(items):
                if _usable_effect_stack(stack) and stack.get('No') == number:
                    return number, (bag, iid)
    return number, None


async def _op_mentor_unlock_chuangong_effect(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        async with _held(world, caller) as held:
            if held is None:
                return
            number, source = _effect_source(caller, args[0])
            row = _effect_row_for_stuff(world, number)
            if row is None:
                await _tip(session, ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_NO_STUFF)
                return
            effect_no = row['id']
            if effect_no in _root(caller).get('unlock_effects', {}):
                await _tip(session, ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_ALREADY_UNLOCK)
                return
            if not source:
                await _tip(session, ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_NO_STUFF)
                return
            bag, key = source

            def mutate(doc):
                p8_social.restore(doc)
                stack = doc[bag].get(key)
                if not _usable_effect_stack(stack) or stack.get('No') != number:
                    raise ValueError('invalid effect item')
                stack['wrap_count'] -= 1
                if not stack['wrap_count']:
                    del doc[bag][key]
                doc['mentor']['unlock_effects'][effect_no] = 1
                return b'p8_mentor:unlock_effect'

            try:
                await _save(world, caller, 'unlock_effect', mutate)
            except ValueError:
                await _tip(session, ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_RM_STUFF_ERROR)
                return
            await _flush(world, held)
            await session.reply('mentor_equip_chuangong_effect_back')
            await _tip(session, MSG_UNLOCK_CHUANGONG_EFFECT_SUCCESS)


async def _op_mentor_equip_chuangong_effect(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        effect_no = args[0]
        if type(effect_no) is not int or isinstance(effect_no, bool):
            await _tip(session, ERR_CANNOT_EQUIP_CHUANGONG_EFFECT_AS_LOCKED)
            return
        async with _held(world, caller) as held:
            if held is None:
                return
            root = _root(caller)
            if effect_no != 0:
                if _effect_row(world, effect_no) is None:
                    await _tip(session, ERR_CANNOT_EQUIP_CHUANGONG_EFFECT_AS_LOCKED)
                    return
                if effect_no not in root.get('unlock_effects', {}):
                    await _tip(session, ERR_CANNOT_EQUIP_CHUANGONG_EFFECT_AS_LOCKED)
                    return
            now = _now()

            def mutate(doc):
                p8_social.restore(doc)
                doc['mentor']['equip_effect'] = effect_no
                doc['mentor']['effect_ts'] = now
                return b'p8_mentor:equip_effect'

            await _save(world, caller, 'equip_effect', mutate)
            await _flush(world, held)
            await session.reply('mentor_equip_chuangong_effect_back')
            await _tip(session, MSG_UNEQUIP_CHUANGONG_EFFECT_SUCCESS if effect_no == 0
                       else MSG_EQUIP_CHUANGONG_EFFECT_SUCCESS)


# ---------------------------------------------------------------------------
# Mentor skills
# ---------------------------------------------------------------------------
async def _op_rpc_mentor_skill_load(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        name = 'rpc_mentor_skill_load'
        idx = args[0]
        if type(idx) is not int or isinstance(idx, bool):
            await session.reply(name, ERR_INVALID_CMD, [])
            return
        row = _skill_row(world, idx)
        if row is None:
            await session.reply(name, ERR_INVALID_CMD, [])
            return
        async with _held(world, caller) as held:
            if held is None:
                return
            root = _root(caller)
            skill_root = _root(caller, 'mentor_skill_data')
            identity = int(row.get('identity', 0))
            if identity == 1:
                if not root.get('my_master'):
                    await session.reply(name, ERR_WRONG_RELATION, [])
                    return
            elif identity == 2:
                if not root.get('my_students'):
                    await session.reply(name, ERR_WRONG_RELATION, [])
                    return
            else:
                await session.reply(name, ERR_INVALID_CMD, [])
                return
            if idx in skill_root.get('slot', []):
                await session.reply(name, ERR_NOT_AVAILABLE, [])
                return

            def mutate(doc):
                p8_social.restore(doc)
                doc['mentor_skill_data']['slot'] = [idx]
                return b'p8_mentor:skill_load'

            await _save(world, caller, 'skill_load', mutate)
            await _flush(world, held)
            await session.reply(name, 0, [idx])


async def _op_rpc_mentor_skill_unload(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        name = 'rpc_mentor_skill_unload'
        idx = args[0]
        if type(idx) is not int or isinstance(idx, bool):
            await session.reply(name, ERR_INVALID_CMD, [])
            return
        async with _held(world, caller) as held:
            if held is None:
                return
            skill_root = _root(caller, 'mentor_skill_data')
            if idx not in skill_root.get('slot', []):
                await session.reply(name, ERR_NOT_AVAILABLE, [])
                return

            def mutate(doc):
                p8_social.restore(doc)
                slot = [i for i in doc['mentor_skill_data']['slot'] if i != idx]
                doc['mentor_skill_data']['slot'] = slot
                return b'p8_mentor:skill_unload'

            await _save(world, caller, 'skill_unload', mutate)
            await _flush(world, held)
            await session.reply(name, 0, [idx])


def _skill_target_ok(caller_root, target_root, cwire, twire, identity):
    if identity == 1:
        # Student skill (1/2): target must be the caller's master.
        return caller_root.get('my_master') == twire and \
            target_root.get('my_students', {}).get(cwire) == 0
    if identity == 2:
        # Master skill (3/4): target must be the caller's active student.
        return caller_root.get('my_students', {}).get(twire) == 0 and \
            target_root.get('my_master') == cwire
    return False


async def _op_rpc_mentor_skill_use(world, session, args):
    state = _state(world)
    async with state.lock:
        await _settle_locked(world, state)
        caller = _player(world, session)
        if caller is None:
            return
        name = 'rpc_mentor_skill_use'
        idx = args[0]
        if type(idx) is not int or isinstance(idx, bool):
            await session.reply(name, ERR_INVALID_CMD, [])
            return
        row = _skill_row(world, idx)
        if row is None:
            await session.reply(name, ERR_INVALID_CMD, [])
            return
        target_raw = _raw(world, args[1])
        if target_raw is None or target_raw == caller.session.char.id:
            await session.reply(name, ERR_TARGET_NOT_LOCAL, [])
            return
        target = _online(world, target_raw)
        if target is None:
            await session.reply(name, ERR_TARGET_NOT_LOCAL, [])
            return
        async with _held(world, caller, target) as held:
            if held is None:
                return
            skill_root = _root(caller, 'mentor_skill_data')
            if idx not in skill_root.get('slot', []):
                await session.reply(name, ERR_NOT_AVAILABLE, [])
                return
            cwire = _wire(world, caller.session.char.id)
            twire = _wire(world, target_raw)
            croot = _root(caller)
            troot = _root(target)
            identity = int(row.get('identity', 0))
            if identity not in (1, 2, 3, 4) or not _skill_target_ok(
                    croot, troot, cwire, twire, identity):
                await session.reply(name, ERR_WRONG_RELATION, [])
                return
            if 'active_skill' not in row:
                await session.reply(name, ERR_INVALID_CMD, [])
                return
            now = _now()
            cds = skill_root.get('skills_cd', {})
            if int(cds.get(idx, 0)) > now:
                await session.reply(name, ERR_IN_CD, [])
                return
            cd = int(row.get('cd', 0))
            new_cd = now + cd

            def mutate(doc):
                p8_social.restore(doc)
                doc['mentor_skill_data']['skills_cd'][idx] = new_cd
                return b'p8_mentor:skill_use'

            await _save(world, caller, 'skill_use', mutate)
            await _flush(world, held)
            await session.reply(name, 0, [idx])


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
HANDLERS = {
    'student_post_application': _op_student_post_application,
    'master_post_recruitment': _op_master_post_recruitment,
    'student_apply_master': _op_student_apply_master,
    'student_apply_personal_master': _op_student_apply_personal_master,
    'master_recruit_student': _op_master_recruit_student,
    'master_recruit_personal_student': _op_master_recruit_personal_student,
    'mentor_pull_application': _op_mentor_pull_application,
    'mentor_pull_recruitment': _op_mentor_pull_recruitment,
    'mentor_clear_request': _op_mentor_clear_request,
    'student_tackle_recruitment': _op_student_tackle_recruitment,
    'student_tackle_personal_recruitment': _op_student_tackle_personal_recruitment,
    'master_tackle_application': _op_master_tackle_application,
    'master_tackle_personal_application': _op_master_tackle_personal_application,
    'rpc_mentor_real_recruit_personal_student': _op_rpc_mentor_real_recruit_personal_student,
    'mentor_begin_out_of_mentor': _op_mentor_begin_out_of_mentor,
    'mentor_request_delete_relation': _op_mentor_request_delete_relation,
    'mentor_confirm_delete_relation_request': _op_mentor_confirm_delete_relation_request,
    'mentor_abort_delete_relation_request': _op_mentor_abort_delete_relation_request,
    'refresh_mentor_task': _op_refresh_mentor_task,
    'mentor_try_request_chuangong': _op_mentor_try_request_chuangong,
    'mentor_try_request_chuangong_by_student': _op_mentor_try_request_chuangong_by_student,
    'mentor_confirm_chuangong': _op_mentor_confirm_chuangong,
    'mentor_confirm_chuangong_by_master': _op_mentor_confirm_chuangong_by_master,
    'mentor_stop_chuangong': _op_mentor_stop_chuangong,
    'mentor_unlock_chuangong_effect': _op_mentor_unlock_chuangong_effect,
    'mentor_equip_chuangong_effect': _op_mentor_equip_chuangong_effect,
    'rpc_mentor_skill_load': _op_rpc_mentor_skill_load,
    'rpc_mentor_skill_unload': _op_rpc_mentor_skill_unload,
    'rpc_mentor_skill_use': _op_rpc_mentor_skill_use,
}


async def handle(session, name, args):
    world = getattr(session.app, 'world', None)
    if world is None:
        return
    fn = HANDLERS.get(name)
    if fn is None:
        return
    await fn(world, session, list(args))
