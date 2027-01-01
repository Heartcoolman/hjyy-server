"""Jieyi (结义) server logic for TW 63.1.1.79. server-only draft.

Client contract (read-only TW archive, hexm 63.1.1.79):
- net/entities/avatar_members/imp_jieyi.py: every server push arrives as
  rpc_jieyi_event(Dict) with keys event / errcode / data / is_self. The avatar
  member dispatches the same payload to EVENT_FUNC handlers registered for
  EVENT_CREATE_TEAM(1), EVENT_VOTE(2), EVENT_GET_SEED(3), EVENT_PLANT_TREE(4),
  EVENT_MODIFY_NAME(5), EVENT_KICK_PLAYER(6), EVENT_DEMISE(7), EVENT_QUIT(8),
  EVENT_INVITE(9), EVENT_INVITE_VOTE(10), EVENT_SET_SKILL(12),
  EVENT_WATERING(13), EVENT_PICK_LETTER(14), EVENT_RESET_SKILL(19),
  EVENT_GET_DATA(20), EVENT_FETCH_ACCELERATE_TASk(39).
- service/jieyi/jieyi_service.py: rpc_jieyi_event reads d.get('be_kick') /
  d.get('need_disband') on EVENT_KICK_PLAYER(6) and EVENT_QUIT(8);
  d.get('get_tree_back_time') and jieyi_config[1].getback_cd * 3600 on
  ERR_GET_TREE_CD(128592); EVENT_JIEYI_RECRUIT_FIND(22) expects a dict keyed by
  recruit_id; EVENT_REQUEST_SCORE_REWARD(41) / EVENT_REQUEST_ACHIEVEMENT_REWARD
  (42) refresh the achievement UI; EVENT_GET_RECRUIT_LIST(32) dispatches the
  data dict (read pull_flag 1/2/3); EVENT_INVITE_PERSON(29) /
  EVENT_SELF_INFO_PERSON(35) / EVENT_SELF_INFO_TEAM(36) /
  EVENT_INVITE_PERSON_DELETE(30) / EVENT_INVITE_TEAM_DELETE(31) /
  EVENT_REQUEST_TEAM(34) / EVENT_RECRUIT_PUBLISH(33) / EVENT_DELETE_PUBLISH(37)
  dispatch their data dict to the GUI; EVENT_MODIFY_NAME(5) dispatch
  GUI_JIEYI_NAME_CHANGE(data) on success.
- service/jieyi/jieyi_achievement_service.py: jieyi_request_season_reward
  carries (season_id, reward_type, reward_id); SCORE_REWARD=1,
  ACHIEVEMENT_REWARD=2. jieyi_fetch_accelerate_task task_tips client map:
  234754 ok, 234755 not enough member, 234756 not around, 234725 not leader,
  234757 not in team (hexm/common/consts/jieyi_consts.py).
- imp_jieyi.py checks: jieyi_data.jid != '' for team presence; tree exists
  when tree_info.spaceno != -1; leader == own avatar id for leader ops;
  has_plant_tree from tree_info.spaceno. jieyi_data.leader / members keys use
  the 12/16-byte wire pid; jid is the text team id (used as chat group key).

All gameplay numbers come from world.tw locked tables: jieyi_config,
jieyi_score, jieyi_stage_skill, jieyi_skill_data, jieyi_accelerate_task,
jieyi_season_reward, jieyi_achievement, jieyi_achievement_season, jieyi_team,
jieyi_people, jieyi_mount_sysd.

SERVER_DRAFT_POLICY (server-only draft, not validated against a live client):
- Team and recruit directories are restored from the same realm's SQLite
  database. The local cache is rebuilt before the first request. Each team
  is mirrored into every online member's jieyi_data root on every mutation so
  the client properties stay coherent; leaving / being kicked / disband resets
  the member's jieyi_data root to the schema defaults. Offline members get
  the mirrored root on their next mutation. Unfinished invitation votes are
  transient. Old saves without a team directory do not fabricate recruit posts.
- Locking: every handler takes the per-world jieyi lock first, then locks all
  involved online players in ascending guid order (AsyncExitStack), commits
  through World.change_locked once, and saves peer mirrors and the directory
  through that transaction's extra_commit before publishing any peer.
- Single-server scope: create/vote check hostnum against
  world.app.config.server_id. Cross-server team previews stay in this world.
- JieyiService.invite_pid:499–504 sends no arguments (CALL_FUNCTION 1,
  method name only). detect_valid_operation:338 inspects team members.
  :948–949 sends (key, msg) for the separate recruitment board. Use the
  selected wire pid or one unambiguous nearby party member. Never guess
  between multiple candidates. A solo leader's invite is delivered at once as EVENT_INVITE(9); a
  multi-member team opens a vote (EVENT_INVITE_VOTE=10, all members must
  answer jieyi_invite_vote_reply with a truthy option) before event 9 is sent.
  jieyi_vote_reply accepts the newest invite, joins the team, and broadcasts
  EVENT_VOTE(2) to online members.
- jieyi_service:355–388,702: the leader without a tree or seed may
  collect one jieyi_config[1].prop_id (stuff_items[340001].wraplimit=1).
  Planting is a separate action. Collection never creates a tree.
  jieyi_get_tree hides
  the tree and records get_tree_back_time; config getback_cd is in hours
  (client multiplies by 3600). Existing trees retain the watering count and
  delay from config water_times and water_cd (hours), but receive no points:
  the locked tables do not establish a watering score. Reaching water_times
  allows jieyi_get_letter once per watering cycle.
- Skills: stage gates use jieyi_stage_skill rows and jieyi_score[stage].
  jieyi_num thresholds; reset counts per stage are capped by
  config skill_replace_times.
- Accelerate tasks: enforce the archived jieyi_accelerate_task.time window,
  pre_mission, player_num[stage-1] and same-spaceno checks. A request inside
  that window records a gap and refuses: the task completion contract and
  score base for the jieyi_add multiplier are not connected. No completion,
  reward flag or points are fabricated by fetching a task.
- JieyiAchievementService:275,285,383 reads per-season claims, sums score
  types for the season and checks jieyi_season_reward.score. Row 1 grants
  stuff_items[3105382] x 1. SERVER_DRAFT_POLICY: personal points and claims,
  stored atomically with delivery, including across roster changes. Separate
  achievement rewards still lack a verified grant contract.
- Recruiting: the old board (jieyi_recruit_create/find/apply/get_self) matches
  school_cond / level_cond / xiuwei_cond against the creator profile (draft
  xiuwei is base.max_xiuwei); gender_cond and time_cond are kept in the entry
  but not filtered. Recruits expire after config item_time days. The new 9
  routes keep person posts, team posts, invites and join requests in memory
  and expose them through self-info / list replies; no chat or mail is sent
  for accepts (no locked table gives a mail contract here).
"""
import asyncio
from collections.abc import Mapping
from contextlib import AsyncExitStack, asynccontextmanager
import copy
from datetime import datetime
import json
import math
import time
from uuid import uuid4

from hjyy.protocol.prop_codec import decimal_int
from hjyy.config import ROOT as PROJECT_ROOT
from hjyy.protocol.entity_id import new_id
from hjyy.sync import p8_social
from hjyy.sync.schema import View
from hjyy.sync.store import _dump, _unpack
from hjyy.storage.guild import atomic
from hjyy.storage.lunjian import save_opponent
from hjyy.sync.live import FieldError
from .p10_scene import finish_locked
from . import day_play, item_routing, p8_achieve_book

# ---------------------------------------------------------------------------
# Client constants (hexm/common/consts/jieyi_consts.py, TW 63.1.1.79)
# ---------------------------------------------------------------------------
JIEYI_SKILL_BUFF_NEED_NUM = 3
JIEYI_PAGE_SIZE = 10
JIEYI_CAPACITY = 5
CONFIRM_NUM_LIMIT = 3
SCORE_REWARD = 1
ACHIEVEMENT_REWARD = 2
GENDER_MAP = {'男': 1, '女': 2, '不限性別': 3}

EVENT_CREATE_TEAM = 1
EVENT_VOTE = 2
EVENT_GET_SEED = 3
EVENT_PLANT_TREE = 4
EVENT_MODIFY_NAME = 5
EVENT_KICK_PLAYER = 6
EVENT_DEMISE = 7
EVENT_QUIT = 8
EVENT_INVITE = 9
EVENT_INVITE_VOTE = 10
EVENT_SET_SKILL = 12
EVENT_WATERING = 13
EVENT_PICK_LETTER = 14
EVENT_RESET_SKILL = 19
EVENT_GET_DATA = 20
EVENT_JIEYI_RECRUIT_CREATE = 21
EVENT_JIEYI_RECRUIT_FIND = 22
EVENT_JIEYI_RECRUIT_APPLY = 23
EVENT_JIEYI_RECRUIT_GET_SELF = 26
EVENT_GET_BACK = 28
EVENT_INVITE_PERSON = 29
EVENT_INVITE_PERSON_DELETE = 30
EVENT_INVITE_TEAM_DELETE = 31
EVENT_GET_RECRUIT_LIST = 32
EVENT_RECRUIT_PUBLISH = 33
EVENT_REQUEST_TEAM = 34
EVENT_SELF_INFO_PERSON = 35
EVENT_SELF_INFO_TEAM = 36
EVENT_DELETE_PUBLISH = 37
EVENT_FETCH_ACCELERATE_TASk = 39
EVENT_REQUEST_SCORE_REWARD = 41
EVENT_REQUEST_ACHIEVEMENT_REWARD = 42

E_OK = 0
E_JIEYI_TEAM_ERR = 1
E_ALREADY_IN_JIEYI = 2
E_NOT_IN_JIEYI_TEAM = 3
E_NOT_ENOUGH_MEMBER = 4
E_NOT_IN_TEAM = 5
E_NOT_LEADER = 6
E_NOT_AROUND = 7
E_NOT_ENOUGH_LEVEL = 8
E_ONLY_LEADER_GET_SEED = 9
E_HAS_SEED = 10
E_ONLY_LEADER_PLANT_TREE = 11
E_HAS_TREE = 108205
E_ONLY_LEADER_MODIFY_NAME = 13
E_MODIFY_NAME_MONEY_NOT_ENOUGH = 14
E_MSG_SENSITIVE = 15
E_ONLY_LEADER_KICK_PLAYER = 16
E_KICK_PLAYER_MUST_IN_TEAM = 17
E_ONLY_LEADER_CAN_DEMISE = 18
E_DEMISE_PLAYER_MUST_IN_TEAM = 19
E_INVITE_MUST_IN_TEAM = 20
E_INVITE_MUST_TEAM_LEADER = 21
E_INVITE_NOT_ALL_MEMBER_IN_TEAM = 22
E_INVITE_NOT_AROUND = 23
E_INVITE_HAS_NO_NEW = 24
E_INVITE_NOT_ENOUGH_LEVEL = 25
E_INVITE_ALREADY_JIEYI_TEAM = 26
E_SKILL_ONLY_LEADER = 29
E_SKILL_STAGE_ERROR = 30
E_SKILL_ID_ERROR = 31
E_SKILL_HAS_SET = 32
E_WATERING_TOO_MANY_TIMES = 33
E_WATERING_TIME_ERROR = 34
E_LETTER_HAS_PICK = 108306
E_SKILL_RESET_HAS_NOT_SET = 40
E_SKILL_RESET_ONLY_LEADER = 41
E_SKILL_RESET_STAGE_ERROR = 42
E_SKILL_RESET_TIMES = 43
E_PULL_DATA_HAS_NO_JID = 44
E_LETTER_NOT_WATERING_ENOUGH = 108305
E_TOO_MANY_PLAYER = 108648
E_LEVEL_TOO_LOW = 110219
E_NO_JIEYI_TREE = 110220
E_JIEYI_QUEST_NOT_IN_PROPERTY = 47
E_JIEYI_CREATE_NOT_SAME_SERVER = 48
E_JIEYI_INVITE_NOT_SAME_SERVER = 49
ERR_REPUBLISH = 50
ERR_NOT_FINISH_PRE_TASK = 234742
ERR_NOT_IN_TASK_TIME = 234743
ERR_TASK_HAS_FETCH = 234744
ERR_INVALID_REWARD_ID = 54
ERR_SCORE_LACK = 234745
ERR_ACHIEVEMENT_NOT_ACHIEVED = 234746
ERR_NOT_CUR_SEASON_REWARD = 234747
ERR_REWARD_HAS_GOT = 234750
ERR_GET_TREE_CD = 128592
ERR_ACCEL_NOT_IN_TEAM = 234757
ERR_ACCEL_NOT_LEADER = 234725
ERR_ACCEL_NOT_ENOUGH_MEMBER = 234755
ERR_ACCEL_NOT_AROUND = 234756

MAX_RECRUIT_MSG = 200
MAX_TEAM_NAME = 20

ARITY = {
    'jieyi_create_team': 0,
    'jieyi_invite': 0,
    'jieyi_invite_vote_reply': 1,
    'jieyi_vote_reply': 1,
    'jieyi_quit': 0,
    'jieyi_kick_player': 1,
    'jieyi_demise_leader': 1,
    'jieyi_modify_team_name': 1,
    'pull_jieyi_data': 1,
    'jieyi_get_seed': 0,
    'jieyi_get_tree': 0,
    'jieyi_watering': 0,
    'jieyi_get_letter': 0,
    'jieyi_set_skill': 2,
    'jieyi_reset_skill': 1,
    'rpc_get_jieyi_team_mount': 0,
    'jieyi_fetch_accelerate_task': 1,
    'jieyi_request_season_reward': 3,
    'jieyi_recruit_create': 8,
    'jieyi_recruit_find': 5,
    'jieyi_recruit_apply': 2,
    'jieyi_recruit_get_self': 0,
    'jieyi_recruit_new_delete': 0,
    'jieyi_recruit_new_delete_person': 1,
    'jieyi_recruit_new_delete_team': 1,
    'jieyi_recruit_new_get_info': 8,
    'jieyi_recruit_new_get_self_person_info': 0,
    'jieyi_recruit_new_get_self_team_info': 0,
    'jieyi_recruit_new_invite_person': 2,
    'jieyi_recruit_new_publish': 4,
    'jieyi_recruit_new_request_team': 2,
}


def _now():
    return int(time.time())


class _JieyiState:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.revision = 0
        self.saved = None
        self.teams = {}         # jid text -> team dict
        self.by_member = {}     # raw pid -> jid text
        self.invites = {}       # target raw -> {jid: invite entry}
        self.invite_vote = {}   # jid -> {'target': raw, 'votes': {raw: 0/1}, 'ts': int}
        self.recruits = {}      # old recruit id -> recruit entry
        self.person_posts = {}  # raw pid -> new recruit person post
        self.team_posts = {}    # jid -> new recruit team post
        self.post_keys = {}     # post key -> ('person', raw) | ('team', jid)
        self.new_invites = {}   # target raw -> {jid: invite entry}
        self.new_requests = {}  # jid -> {applicant raw: request entry}


def _state(world):
    state = getattr(world, '_p8_jieyi_state', None)
    if state is None:
        state = _JieyiState()
        setattr(world, '_p8_jieyi_state', state)
    return state


# jieyi_service.py:870/928 looks up recruit IDs and publishes personal and
# team advertisements. Persist these together with the authoritative team.
# SERVER_DRAFT_POLICY: one document per offline realm, with compare-and-swap
# to prevent a second World with stale state from erasing a newer posting.
SCHEMA = (PROJECT_ROOT / 'migrations' / '014_p8_jieyi.sql').read_text()
_PERSISTED = ('teams', 'recruits', 'person_posts', 'team_posts', 'new_invites', 'new_requests')


def _document(state):
    return _dump({name: getattr(state, name) for name in _PERSISTED})


def _directory(db, host):
    db.execute(SCHEMA)
    return db.execute('SELECT revision,document FROM jieyi_directory WHERE hostnum=?', (host,)).fetchone()


def _replace_directory(db, host, revision, document):
    if revision:
        changed = db.execute("""UPDATE jieyi_directory SET document=?,revision=revision+1
                              WHERE hostnum=? AND revision=?""", (document, host, revision))
    else:
        changed = db.execute('INSERT OR IGNORE INTO jieyi_directory VALUES (?,1,?)', (host, document))
    if changed.rowcount != 1:
        raise RuntimeError('Concurrent jieyi update')


def _restore_directory(state, payload):
    saved = _unpack(json.loads(payload))
    for name in _PERSISTED:
        setattr(state, name, saved[name])
    state.by_member = {raw: jid for jid, team in state.teams.items() for raw in team['members']}
    state.post_keys = {post['key']: ('person', raw) for raw, post in state.person_posts.items()}
    state.post_keys.update({jid: ('team', jid) for jid in state.team_posts})


async def _load_directory(world):
    state = _state(world)
    async with state.lock:
        if state.saved is not None:
            return
        row = await world.app.db.chat(_directory, world.app.config.server_id)
        # Ballots and direct invitations are scoped to the old live sessions.
        # Also discard them on a cache reload after a failed transaction.
        state.invite_vote.clear()
        state.invites.clear()
        if row is not None:
            state.revision, state.saved = row
            _restore_directory(state, state.saved)
        else:
            for name in _PERSISTED:
                setattr(state, name, {})
            state.by_member = {}
            state.post_keys = {}
            state.revision = 0
            state.saved = _document(state)


async def membership_view(world, raw):
    # The directory is committed even when the kicked avatar has no live mirror.
    await _load_directory(world)
    state = _state(world)
    async with state.lock:
        team = state.teams.get(state.by_member.get(raw))
        return _team_view(world, team) if team and raw in team['members'] else None


def restore_membership(data, view):
    previous = data.get('jieyi_data', {})
    if view is None and not previous.get('jid'):
        return False
    data['jieyi_data'] = view if view is not None else p8_social.defaults()['jieyi_data']
    p8_social.project_season(data)
    return previous != data['jieyi_data']


async def _persist(world, change=None):
    """Save before delivery, atomically with a paid member edit when present."""
    state = _state(world)
    payload = _document(state)
    if payload == state.saved:
        return await change(None) if change else None
    host, previous = world.app.config.server_id, state.revision
    try:
        if change:
            def extra(db, *_):
                _replace_directory(db, host, previous, payload)
            receipt = await change(extra)
        else:
            await world.app.db.chat(atomic, _replace_directory, host, previous, payload)
            receipt = None
    except BaseException:
        if state.saved is not None:
            _restore_directory(state, state.saved)
        state.saved = None  # reload the actual transaction outcome on next access
        raise
    state.saved = payload
    state.revision += 1
    return receipt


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


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError:
            return None
    return None


def _int_arg(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = _text(value)
    if text is None:
        return None
    return decimal_int(text.strip(), signed=True)


def _vote_option(value):
    # vote_base.py:120,123 -> jieyi_vote.py:147,149 -> jieyi_service.py:
    # 479,508. The buttons send True/False via the integer wire field.
    if type(value) in (bool, int) and value in (0, 1):
        return bool(value)
    return None


def _int_list(value):
    if not isinstance(value, (list, tuple)):
        return None
    out = []
    for item in value:
        number = _int_arg(item)
        if number is None:
            return None
        out.append(number)
    return out


def _int_pair(value):
    items = _int_list(value)
    if items is None or len(items) != 2:
        return None
    return items


def _unset(value):
    return value in (None, '', 0, '0') or value in (b'', b'0')


def _valid_text(value, limit):
    text = _text(value)
    if text is None:
        return None
    text = text.strip()
    if not text or len(text) > limit:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    return text


# jieyi_service.py:928,932,937,941. Keep nonnumeric text tags intact.
def _norm_online(value):
    if value is None:
        return 0
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = _text(value)
    if text is None:
        return None
    text = text.strip()
    if not text:
        return 0
    if text.isdigit():
        return decimal_int(text)
    return text


def _tag_norm(world, value, table):
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = _text(value)
    if text is None:
        return None
    text = text.strip()
    if text.isdigit():
        return decimal_int(text)
    names = ()
    if table == 'team_tag_list':
        names = ((world.tw.rows.get('jieyi_team') or {}).get(1) or {}).get(
            'team_tag_list', ())
    else:
        names = ((world.tw.rows.get('jieyi_people') or {}).get(1) or {}).get(
            'single_tag_list', ())
    if isinstance(names, (list, tuple)) and text in names:
        return names.index(text) + 1
    return text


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


def _gender(player):
    return int(_base(player).get('body_type', 0))


def _xiuwei(player):
    base = _base(player)
    return int(base.get('max_xiuwei', base.get('xiuwei', 0)))


def _config(world):
    rows = world.tw.rows.get('jieyi_config') or {}
    row = rows.get(1)
    return row if isinstance(row, Mapping) else {}


def _stage_for(world, number):
    rows = world.tw.rows.get('jieyi_score') or {}
    best = None
    best_th = None
    for key in sorted(rows):
        row = rows[key]
        if not isinstance(row, Mapping):
            continue
        threshold = int(row.get('jieyi_num', 0))
        if threshold <= int(number) and (best_th is None or threshold >= best_th):
            best, best_th = key, threshold
    if best is None:
        if rows:
            best = sorted(rows)[0]
        else:
            best = 1
    try:
        return int(best)
    except (TypeError, ValueError):
        return 1


def _stage_threshold(world, stage_id):
    rows = world.tw.rows.get('jieyi_score') or {}
    row = rows.get(stage_id)
    if isinstance(row, Mapping):
        return int(row.get('jieyi_num', 0))
    return None


def _team_capacity(world, team):
    stage = _stage_for(world, int(team.get('jieyi_num', 0)))
    rows = world.tw.rows.get('jieyi_score') or {}
    row = rows.get(stage) or {}
    cap = int(row.get('max_member', 0)) if isinstance(row, Mapping) else 0
    if not cap:
        cap = int(_config(world).get('team_max_num', 0)) or JIEYI_CAPACITY
    hard = int(_config(world).get('team_max_num', 0))
    if hard:
        cap = min(cap, hard)
    return max(1, cap)


def _has_tree(team):
    info = team.get('tree_info') or {}
    return int(info.get('spaceno', -1)) != -1


def _member_info(player, now):
    return {'join_time': int(now), 'name': _nick(player),
            'level': _level(player), 'school': _school(player)}


def _online_members(world, team):
    out = []
    for raw in team.get('members', {}):
        player = _online(world, raw)
        if player is not None:
            out.append(player)
    return out


def _fresh_list(value):
    return [copy.deepcopy(item) for item in value]


async def _respond(session, event, errcode=0, data=None, is_self=True):
    if errcode == 0:
        await _persist(session.app.world)
    await session.reply('rpc_jieyi_event', {
        'event': int(event), 'errcode': int(errcode),
        'data': copy.deepcopy(dict(data or {})), 'is_self': bool(is_self)})


async def _event(player, event, errcode=0, data=None, is_self=False):
    await _respond(player.session, event, errcode, data, is_self)


async def _save(world, player, op, mutate):
    async def commit(extra):
        return await world.change_locked(player, f'p8_jieyi:{op}:{uuid4().hex}', mutate,
                                         extra_commit=extra)
    receipt = await _persist(world, commit)
    await world.app.db.delivered(receipt)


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


def _team_view(world, team):
    members = {}
    for raw, info in team.get('members', {}).items():
        members[_wire(world, raw)] = {
            'join_time': int(info.get('join_time', 0)),
            'name': info.get('name', ''),
            'level': int(info.get('level', 0)),
            'school': int(info.get('school', 0)),
        }
    tree = team.get('tree_info') or {}
    return {
        'jid': team.get('jid', ''),
        'hostnum': int(team.get('hostnum', 0)),
        'members': members,
        'leader': _wire(world, team['leader']),
        'team_name': team.get('team_name', ''),
        'name_modify_times': int(team.get('name_modify_times', 0)),
        'tree_info': {
            'pos': [float(v) for v in tree.get('pos', [])],
            'spaceno': int(tree.get('spaceno', -1)),
        },
        'get_tree_back_time': int(team.get('get_tree_back_time', 0)),
        'jieyi_num': int(team.get('jieyi_num', 0)),
        'histroy_max_jieyi_num': int(team.get('histroy_max_jieyi_num', 0)),
        'today_jieyi_num': int(team.get('today_jieyi_num', 0)),
        'week_jieyi_num': int(team.get('week_jieyi_num', 0)),
        'frozen_jieyi_num': {},
        'total_frozen_jieyi_num': 0,
        'skill_info': {int(k): int(v) for k, v in team.get('skill_info', {}).items()},
        'team_online_tags': [int(v) for v in team.get('team_online_tags', [])],
        'achievement': {int(k): int(v) for k, v in team.get('achievement', {}).items()},
        'accelerate_tasks': {int(k): int(v) for k, v in team.get('accelerate_tasks', {}).items()},
        'chat_active_event': {},
        'create_time': int(team.get('create_time', 0)),
        'watering_num': int(team.get('watering_num', 0)),
        'next_watering_time': int(team.get('next_watering_time', 0)),
        'has_pick_letter': bool(team.get('has_pick_letter', False)),
        'lantern_riddles': {},
        'self_lantern_riddles': {},
        'jieyi_recruit_dot': False,
        'recruit_id': team.get('recruit_id', ''),
        'forbidden_comment_time': 0,
        'forbidden_jieyi_tree_comment': False,
        'refresh_time': int(team.get('refresh_time', 0)),
        'online_tags': [int(v) for v in team.get('online_tags', [])],
        'weekly_online_info': {},
        'meet_rec_id': '',
        'season_score_reward': p8_social.season_claims(team.get('season_score_reward', {})),
        'season_achievement_reward': {
            int(k): int(v) for k, v in team.get('season_achievement_reward', {}).items()},
        'accelerate_reward': {int(k): int(v) for k, v in team.get('accelerate_reward', {}).items()},
    }


class InsufficientSilver(Exception):
    pass


async def _commit_mirror(world, held, team, reset=(), extra=None, op='mirror'):
    """One checkpoint transaction for the payer, every mirror and the directory."""
    operation = f'p8_jieyi:{op}:{uuid4().hex}'
    tag = ('p8_jieyi:' + op).encode()
    reset_set = set(reset)
    view = _team_view(world, team) if team else None
    members = team['members'] if team else {}
    people = [p for p in held if p.session.char.id in members or p.session.char.id in reset_set]
    if extra:
        # Locks are already held in GUID order. Route the payer through the
        # normal world validator, and change only social roots on other avatars.
        people.sort(key=lambda p: p.session.char.id != team['leader'])
    first, *others = people
    primary = first.actor.properties
    previous = primary.revision
    peers = [(p, p.actor.properties.fork()) for p in others]
    receipts = []

    def mirror(player, doc):
        raw = player.session.char.id
        p8_social.restore(doc)
        if extra and player is first:
            extra(raw, doc)
        if raw in members:
            doc['jieyi_data'] = copy.deepcopy(view)
            p8_social.project_season(doc)
        else:
            doc['jieyi_data'] = p8_social.defaults()['jieyi_data']
        return tag

    async def change(directory):
        def save(db, entity, saved):
            if directory:
                directory(db, entity, saved)
            for player, draft in peers:
                if not draft.revision:
                    db.execute('INSERT OR IGNORE INTO sync_state VALUES (?,?,?,?)',
                               (draft.entity_id, draft.version, 0, _dump(draft.snapshot(View.STORE))))
                receipts.append(save_opponent(db, draft, operation,
                                              lambda doc, p=player: mirror(p, doc)))

        if not all(_live(world, p) and p.lock.locked()
                   and p.actor.properties.entity_id == p.session.char.id for p in people):
            raise ValueError('Expired jieyi participant')
        try:
            return await world.change_locked(first, operation, lambda doc: mirror(first, doc),
                                             extra_commit=save)
        finally:
            if primary.revision == previous + 1:
                for player, draft in peers:
                    player.actor.properties.publish(draft)

    async def commit():
        receipt = await _persist(world, change)
        for result in (receipt, *receipts):
            await world.app.db.delivered(result)

    await finish_locked(commit(), 'jieyi-commit')
    await _flush(world, people)


def _new_team(world, jid, raw, player, now):
    return {
        'jid': jid,
        'hostnum': int(getattr(world.app.config, 'server_id', 0)),
        'leader': raw,
        'team_name': '',
        'name_modify_times': 0,
        'members': {raw: _member_info(player, now)},
        'tree_info': {'pos': [], 'spaceno': -1},
        'get_tree_back_time': 0,
        'has_seed': False,
        'jieyi_num': 0,
        'histroy_max_jieyi_num': 0,
        'today_jieyi_num': 0,
        'week_jieyi_num': 0,
        'skill_info': {},
        'skill_reset_times': {},
        'achievement': {},
        'accelerate_tasks': {},
        'accelerate_reward': {},
        'season_score_reward': {},
        'season_achievement_reward': {},
        'create_time': int(now),
        'watering_num': 0,
        'next_watering_time': 0,
        'has_pick_letter': False,
        'recruit_id': '',
        'online_tags': [],
        'refresh_time': 0,
        'team_online_tags': [],
    }


def _invite_entry(world, team, inviter_raw, msg=''):
    members = team.get('members', {})
    leader_raw = team.get('leader')
    lead = members.get(leader_raw, {})
    inviter = members.get(inviter_raw, {})
    return {
        'jid': team.get('jid', ''),
        'team_name': team.get('team_name', ''),
        'leader': _wire(world, leader_raw) if leader_raw else b'',
        'leader_name': lead.get('name', ''),
        'inviter': _wire(world, inviter_raw) if inviter_raw else b'',
        'pid': _wire(world, inviter_raw) if inviter_raw else b'',
        'name': inviter.get('name', ''),
        'team_num': len(members),
        'hostnum': int(team.get('hostnum', 0)),
        'msg': msg,
        'ts': _now(),
    }


def _add_jieyi_points(world, team, amount, now=None):
    if amount <= 0:
        return 0
    cfg = _config(world)
    week_cap = int(cfg.get('week_max', 0))
    week = int(team.get('week_jieyi_num', 0))
    if week_cap:
        amount = min(amount, max(0, week_cap - week))
    if amount <= 0:
        return 0
    team['jieyi_num'] = int(team.get('jieyi_num', 0)) + amount
    team['today_jieyi_num'] = int(team.get('today_jieyi_num', 0)) + amount
    team['week_jieyi_num'] = week + amount
    if team['jieyi_num'] > int(team.get('histroy_max_jieyi_num', 0)):
        team['histroy_max_jieyi_num'] = team['jieyi_num']
    return amount


def _cleanup_team_refs(state, jid):
    state.team_posts.pop(jid, None)
    state.invite_vote.pop(jid, None)
    state.new_requests.pop(jid, None)
    for target in list(state.invites):
        state.invites[target].pop(jid, None)
        if not state.invites[target]:
            state.invites.pop(target, None)
    for target in list(state.new_invites):
        state.new_invites[target].pop(jid, None)
        if not state.new_invites[target]:
            state.new_invites.pop(target, None)
    for rid, entry in list(state.recruits.items()):
        if entry.get('jid') == jid:
            state.recruits.pop(rid, None)
    for key, (kind, ident) in list(state.post_keys.items()):
        if kind == 'team' and ident == jid:
            state.post_keys.pop(key, None)


def _team_from_key(state, world, key):
    text = _text(key)
    if text is None:
        return None
    text = text.strip()
    if text in state.teams:
        return text
    known = state.post_keys.get(text)
    if known is not None and known[0] == 'team':
        return known[1]
    if text in state.team_posts:
        return text
    try:
        raw = world.app.codec.parse(text)
        jid = world.app.codec.text(raw)
    except (ValueError, TypeError):
        return None
    return jid if jid in state.teams else None


def _person_from_key(state, world, key):
    text = _text(key)
    if text is None:
        if isinstance(key, bytes) and len(key) == 12:
            text = world.app.codec.text(key)
        else:
            return None
    text = text.strip()
    known = state.post_keys.get(text)
    if known is not None:
        return known[1] if known[0] == 'person' else None
    raw = _raw(world, text)
    if raw is not None and raw not in state.by_member:
        return raw
    return None


def _sent_invites(state, world, jid):
    sent = []
    for target_raw, by_team in state.new_invites.items():
        entry = by_team.get(jid)
        if entry is None:
            continue
        item = copy.deepcopy(entry)
        item['target'] = _wire(world, target_raw)
        sent.append(item)
    sent.sort(key=lambda item: item.get('ts', 0), reverse=True)
    return sent


def _received_invites(state, world, raw):
    invites = [copy.deepcopy(entry) for entry in state.new_invites.get(raw, {}).values()]
    invites.sort(key=lambda item: item.get('ts', 0), reverse=True)
    return invites


def _requests_list(state, world, jid):
    items = [copy.deepcopy(entry) for entry in state.new_requests.get(jid, {}).values()]
    items.sort(key=lambda item: item.get('ts', 0))
    return items


# ---------------------------------------------------------------------------
# Team lifecycle / membership
# ---------------------------------------------------------------------------
async def _op_jieyi_create_team(world, session, args):
    state = _state(world)
    ev = EVENT_CREATE_TEAM
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        if raw in state.by_member:
            await _respond(session, ev, E_ALREADY_IN_JIEYI, {})
            return
        if _level(caller) < world.tw.get('gameplay_opening_rule', 10)['level']:
            return await _respond(session, ev, E_NOT_ENOUGH_LEVEL, {})
        async with _held(world, caller) as held:
            if held is None:
                return
            now = _now()
            jid = world.app.codec.text(new_id())
            team = _new_team(world, jid, raw, caller, now)
            state.teams[jid] = team
            state.by_member[raw] = jid
            await _commit_mirror(world, held, team, op='create_team')
            await _respond(session, ev, 0, _team_view(world, team))


def _invite_error(world, state, caller, player):
    if (caller is None or player is None or caller is player or not _live(world, caller)
            or not _live(world, player) or caller.actor.body.spaceno != player.actor.body.spaceno
            or getattr(caller, 'space_id', None) != getattr(player, 'space_id', None)
            or math.dist(caller.actor.body.position, player.actor.body.position)
            > world.tw.get('team_data', 1)['nearest_distance']):
        return E_INVITE_NOT_AROUND
    if player.session.char.id in state.by_member:
        return E_INVITE_ALREADY_JIEYI_TEAM
    if min(_level(caller), _level(player)) < world.tw.get('gameplay_opening_rule', 10)['level']:
        return E_INVITE_NOT_ENOUGH_LEVEL
    if getattr(world, 'chat', None) and world.chat.blocked_pair(caller.session.char.id, player.session.char.id):
        return E_INVITE_HAS_NO_NEW
    return 0


def _find_invite_candidate(world, state, caller):
    # SERVER_DRAFT_POLICY: never fall through from a stale/invalid selection.
    chosen = getattr(getattr(caller, 'combat', None), 'target', b'')
    party = world.teams.by_member.get(_wire(world, caller.session.char.id)) if hasattr(world, 'teams') else None
    if chosen:
        target = _online(world, _raw(world, chosen))
        if party and chosen not in party.profiles:
            return None, E_INVITE_NOT_ALL_MEMBER_IN_TEAM
        return target, _invite_error(world, state, caller, target)
    if not party:
        return None, E_INVITE_HAS_NO_NEW
    candidates = [p for p in world.players.values()
                  if _wire(world, p.session.char.id) in party.profiles
                  and not _invite_error(world, state, caller, p)]
    if len(candidates) == 1:
        return candidates[0], 0
    return None, E_INVITE_HAS_NO_NEW


def _expire_invites(world, state):
    now, cfg = _now(), _config(world)
    for jid, vote in tuple(state.invite_vote.items()):
        team = state.teams.get(jid)
        if (not team or now >= vote['ts'] + cfg['vote_time']
                or vote['members'] != tuple(team['members']) or vote['leader'] != team['leader']
                or _invite_error(world, state, _online(world, team['leader']), _online(world, vote['target']))):
            del state.invite_vote[jid]
    for target, pending in tuple(state.invites.items()):
        for jid, entry in tuple(pending.items()):
            team = state.teams.get(jid)
            if (not team or now >= entry['ts'] + cfg['confirmation_time']
                    or entry['leader'] != _wire(world, team['leader'])
                    or _invite_error(world, state, _online(world, team['leader']), _online(world, target))):
                del pending[jid]
        if not pending:
            del state.invites[target]


async def _op_jieyi_invite(world, session, args):
    state = _state(world)
    ev = EVENT_INVITE_VOTE
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_INVITE_MUST_IN_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_INVITE_MUST_TEAM_LEADER, {})
            return
        if len(team.get('members', {})) >= _team_capacity(world, team):
            await _respond(session, ev, E_TOO_MANY_PLAYER, {})
            return
        _expire_invites(world, state)
        target, error = _find_invite_candidate(world, state, caller)
        if error:
            await _respond(session, ev, error, {})
            return
        target_raw = target.session.char.id
        if (jid in state.invite_vote or state.invites.get(target_raw)
                or any(v['target'] == target_raw for v in state.invite_vote.values())):
            await _respond(session, ev, E_INVITE_NOT_ALL_MEMBER_IN_TEAM, {})
            return
        players = _online_members(world, team)
        async with _held(world, target, *players) as held:
            if held is None or _find_invite_candidate(world, state, caller)[0] is not target:
                await _respond(session, ev, E_INVITE_NOT_AROUND, {})
                return
            now = _now()
            target_wire = _wire(world, target_raw)
            if len(team.get('members', {})) <= 1:
                entry = _invite_entry(world, team, raw, '')
                state.invites.setdefault(target_raw, {})[jid] = entry
                data = {'jid': jid, 'pid': target_wire, 'target_name': _nick(target),
                        'need_vote': 0, 'result': 1, 'opt': 1,
                        'votes': {_wire(world, raw): 1}}
                await _respond(session, ev, 0, data)
                await _event(target, EVENT_INVITE, 0, entry)
                return
            vote = {'target': target_raw, 'votes': {raw: 1}, 'ts': now,
                    'members': tuple(team['members']), 'leader': raw}
            state.invite_vote[jid] = vote
            data = {'jid': jid, 'pid': target_wire, 'target_name': _nick(target),
                    'target_level': _level(target), 'target_school': _school(target),
                    'need_vote': 1, 'result': 0,
                    'votes': {_wire(world, raw): 1}, 'ts': now}
            await _respond(session, ev, 0, data)
            for player in players:
                if player is not caller:
                    await _event(player, ev, 0, data)


async def _op_jieyi_invite_vote_reply(world, session, args):
    state = _state(world)
    ev = EVENT_INVITE_VOTE
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        opt = _vote_option(args[0]) if args else None
        if opt is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_INVITE_MUST_IN_TEAM, {})
            return
        _expire_invites(world, state)
        vote = state.invite_vote.get(jid)
        if vote is None:
            await _respond(session, ev, E_INVITE_HAS_NO_NEW, {})
            return
        target_raw = vote['target']
        target = _online(world, target_raw)
        if target is None:
            state.invite_vote.pop(jid, None)
            await _respond(session, ev, E_INVITE_NOT_AROUND, {})
            return
        target_wire = _wire(world, target_raw)
        votes = vote['votes']
        if not opt:
            state.invite_vote.pop(jid, None)
            votes = {k: v for k, v in votes.items()}
            data = {'jid': jid, 'pid': target_wire, 'opt': 0, 'result': 0,
                    'voter': _wire(world, raw),
                    'votes': {_wire(world, k): v for k, v in votes.items()}}
            await _respond(session, ev, 0, data)
            for player in _online_members(world, team):
                if player is not caller:
                    await _event(player, ev, 0, data)
            return
        votes[raw] = 1
        all_yes = all(votes.get(member_raw) == 1 for member_raw in team.get('members', {}))
        vote_data = {_wire(world, k): v for k, v in votes.items()}
        if not all_yes:
            data = {'jid': jid, 'pid': target_wire, 'opt': 1, 'result': 0,
                    'voter': _wire(world, raw), 'votes': vote_data}
            await _respond(session, ev, 0, data)
            for player in _online_members(world, team):
                if player is not caller:
                    await _event(player, ev, 0, data)
            return
        state.invite_vote.pop(jid, None)
        entry = _invite_entry(world, team, team.get('leader'), '')
        state.invites.setdefault(target_raw, {})[jid] = entry
        data = {'jid': jid, 'pid': target_wire, 'opt': 1, 'result': 1,
                'voter': _wire(world, raw), 'votes': vote_data, 'invite': entry}
        await _respond(session, ev, 0, data)
        await _event(target, EVENT_INVITE, 0, entry)
        for player in _online_members(world, team):
            if player is not caller:
                await _event(player, ev, 0, data)


async def _op_jieyi_vote_reply(world, session, args):
    state = _state(world)
    ev = EVENT_VOTE
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        opt = _vote_option(args[0]) if args else None
        if opt is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        if raw in state.by_member:
            await _respond(session, ev, E_ALREADY_IN_JIEYI, {})
            return
        _expire_invites(world, state)
        invites = state.invites.get(raw) or {}
        if not invites:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        jid = max(invites, key=lambda key: invites[key].get('ts', 0))
        team = state.teams.get(jid)
        if team is None:
            invites.pop(jid, None)
            if not invites:
                state.invites.pop(raw, None)
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        name = _nick(caller)
        if not opt:
            state.invites.pop(raw, None)
            data = {'jid': jid, 'pid': _wire(world, raw), 'name': name,
                    'vote': 0, 'opt': 0}
            await _respond(session, ev, 0, data)
            for player in _online_members(world, team):
                await _event(player, ev, 0, data)
            return
        if len(team.get('members', {})) >= _team_capacity(world, team):
            await _respond(session, ev, E_TOO_MANY_PLAYER, {})
            return
        hostnum = int(team.get('hostnum', 0))
        own = int(getattr(world.app.config, 'server_id', 0))
        if hostnum and own and hostnum != own:
            await _respond(session, ev, E_JIEYI_INVITE_NOT_SAME_SERVER, {})
            return
        players = _online_members(world, team)
        async with _held(world, caller, *players) as held:
            if held is None:
                return
            _expire_invites(world, state)
            if jid not in state.invites.get(raw, {}):
                await _respond(session, ev, E_INVITE_NOT_AROUND, {})
                return
            now = _now()
            team.setdefault('members', {})[raw] = _member_info(caller, now)
            state.by_member[raw] = jid
            state.invites.pop(raw, None)
            await _commit_mirror(world, held, team, op='vote_join')
            data = {
                'jid': jid,
                'team_name': team.get('team_name', ''),
                'leader': _wire(world, team['leader']),
                'pid': _wire(world, raw),
                'name': name,
                'vote': 1,
                'opt': 1,
                'members': [_wire(world, m) for m in team.get('members', {})],
            }
            await _respond(session, ev, 0, data)
            for player in held:
                if player is not caller:
                    await _event(player, ev, 0, data)


async def _op_jieyi_quit(world, session, args):
    state = _state(world)
    ev = EVENT_QUIT
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        players = _online_members(world, team)
        async with _held(world, caller, *players) as held:
            if held is None:
                return
            team['members'].pop(raw, None)
            state.by_member.pop(raw, None)
            state.invites.pop(raw, None)
            empty = not team.get('members')
            new_leader = None
            live_team = None
            if empty:
                state.teams.pop(jid, None)
                _cleanup_team_refs(state, jid)
            else:
                if team.get('leader') == raw:
                    new_leader = min(
                        team['members'],
                        key=lambda member_raw: (team['members'][member_raw]['join_time'],
                                                member_raw))
                    team['leader'] = new_leader
                live_team = team
            await _commit_mirror(world, held, live_team, reset=[raw], op='quit')
            leader_wire = _wire(world, new_leader) if new_leader else b''
            await _respond(session, ev, 0, {
                'quit': 1, 'need_disband': 1 if empty else 0, 'jid': jid,
                'pid': _wire(world, raw), 'new_leader': leader_wire})
            for player in held:
                if player is caller:
                    continue
                await _event(player, ev, 0, {
                    'quit': 0, 'need_disband': 0, 'jid': jid,
                    'pid': _wire(world, raw), 'new_leader': leader_wire})


async def _op_jieyi_kick_player(world, session, args):
    state = _state(world)
    ev = EVENT_KICK_PLAYER
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_ONLY_LEADER_KICK_PLAYER, {})
            return
        kick_raw = _raw(world, args[0]) if args else None
        if kick_raw is None or kick_raw == raw or kick_raw not in team.get('members', {}):
            await _respond(session, ev, E_KICK_PLAYER_MUST_IN_TEAM, {})
            return
        target = _online(world, kick_raw)
        players = [player for player in _online_members(world, team)
                   if player is not caller and player is not target]
        if target is not None:
            players.append(target)
        players.append(caller)
        async with _held(world, *players) as held:
            if held is None:
                return
            team['members'].pop(kick_raw, None)
            state.by_member.pop(kick_raw, None)
            state.invites.pop(kick_raw, None)
            await _commit_mirror(world, held, team, reset=[kick_raw], op='kick')
            kick_wire = _wire(world, kick_raw)
            data = {'be_kick': 0, 'need_disband': 0, 'jid': jid, 'kick_pid': kick_wire}
            if target is not None:
                await _event(target, ev, 0, {
                    'be_kick': 1, 'need_disband': 0, 'jid': jid, 'kick_pid': kick_wire})
            await _respond(session, ev, 0, data)
            for player in held:
                if player is caller or player is target:
                    continue
                await _event(player, ev, 0, data)


async def _op_jieyi_demise_leader(world, session, args):
    state = _state(world)
    ev = EVENT_DEMISE
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_ONLY_LEADER_CAN_DEMISE, {})
            return
        demise_raw = _raw(world, args[0]) if args else None
        if (demise_raw is None or demise_raw == raw
                or demise_raw not in team.get('members', {})):
            await _respond(session, ev, E_DEMISE_PLAYER_MUST_IN_TEAM, {})
            return
        players = _online_members(world, team)
        async with _held(world, *players) as held:
            if held is None:
                return
            team['leader'] = demise_raw
            await _commit_mirror(world, held, team, op='demise')
            data = {'jid': jid, 'leader': _wire(world, demise_raw),
                    'new_leader': _wire(world, demise_raw), 'pid': _wire(world, raw)}
            await _respond(session, ev, 0, data)
            for player in held:
                if player is not caller:
                    await _event(player, ev, 0, data)


async def _op_jieyi_modify_team_name(world, session, args):
    state = _state(world)
    ev = EVENT_MODIFY_NAME
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_ONLY_LEADER_MODIFY_NAME, {})
            return
        name = _valid_text(args[0], MAX_TEAM_NAME) if args else None
        if name is None:
            await _respond(session, ev, E_MSG_SENSITIVE, {})
            return
        fee = int(_config(world).get('change_name_fee', 0))
        players = _online_members(world, team)
        async with _held(world, *players) as held:
            if held is None:
                return
            team['team_name'] = name
            team['name_modify_times'] = int(team.get('name_modify_times', 0)) + 1

            def extra(player_raw, doc):
                if player_raw == raw and fee:
                    base = doc.setdefault('base', {})
                    if base.get('silver', 0) < fee:
                        raise InsufficientSilver()
                    base['silver'] -= fee

            try:
                await _commit_mirror(world, held, team, extra=extra, op='modify_name')
            except InsufficientSilver:
                await _respond(session, ev, E_MODIFY_NAME_MONEY_NOT_ENOUGH, {})
                return
            data = {'jid': jid, 'team_name': name,
                    'name_modify_times': team['name_modify_times'], 'fee': fee}
            await _respond(session, ev, 0, data)
            for player in held:
                if player is not caller:
                    await _event(player, ev, 0, data)


# ---------------------------------------------------------------------------
# Tree / watering / letter
# ---------------------------------------------------------------------------
async def _op_jieyi_get_seed(world, session, args):
    state = _state(world)
    ev = EVENT_GET_SEED
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_ONLY_LEADER_GET_SEED, {})
            return
        if _has_tree(team):
            await _respond(session, ev, E_HAS_TREE, {})
            return
        if team.get('has_seed'):
            await _respond(session, ev, E_HAS_SEED, {})
            return
        if not world.app.config.catalog_items:
            world.app.gaps.record('gameplay', 'jieyi_get_seed', 'seed_requires_catalog', session)
            return await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
        async with _held(world, caller) as held:
            if not held:
                return
            no = _config(world)['prop_id']
            root = item_routing.destination(world.tw, no)
            props = caller.actor.properties
            bag = props.snapshot_root(root, View.OWNER) if props.has_root(root) else {}
            if any(isinstance(v, dict) and v.get('No') == no for v in bag.values()):
                return await _respond(session, ev, E_HAS_SEED, {})

            def collect(doc):
                item_routing.grant_stacks(doc, world.tw, [(no, 1)], bind=1)
                return b'jieyi_seed'

            try:
                await _save(world, caller, 'seed', collect)
            except FieldError:
                return await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            await _flush(world, held)
            await _respond(session, ev, 0, {})


async def _op_jieyi_get_tree(world, session, args):
    state = _state(world)
    ev = EVENT_GET_BACK
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_ONLY_LEADER_PLANT_TREE, {})
            return
        if not _has_tree(team):
            await _respond(session, ev, E_NO_JIEYI_TREE, {})
            return
        cfg = _config(world)
        cd_hours = int(cfg.get('getback_cd', 0))
        cd_sec = cd_hours * 3600
        now = _now()
        last = int(team.get('get_tree_back_time', 0))
        if last and cd_sec and now - last < cd_sec:
            await _respond(session, ev, ERR_GET_TREE_CD, {
                'get_tree_back_time': last, 'getback_cd': cd_hours})
            return
        players = _online_members(world, team)
        async with _held(world, *players) as held:
            if held is None:
                return
            team['tree_info'] = {'pos': [], 'spaceno': -1}
            team['get_tree_back_time'] = now
            team['has_seed'] = False
            await _commit_mirror(world, held, team, op='get_tree')
            data = {'jid': jid, 'team_name': team.get('team_name', ''),
                    'get_tree_back_time': now}
            await _respond(session, ev, 0, data)
            for player in held:
                if player is not caller:
                    await _event(player, ev, 0, data)


async def _op_jieyi_watering(world, session, args):
    state = _state(world)
    ev = EVENT_WATERING
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if not _has_tree(team):
            await _respond(session, ev, E_NO_JIEYI_TREE, {})
            return
        cfg = _config(world)
        water_times = int(cfg.get('water_times', 0))
        cd_sec = max(1, int(cfg.get('water_cd', 0))) * 3600
        now = _now()
        next_ts = int(team.get('next_watering_time', 0))
        if next_ts and now >= next_ts:
            team['watering_num'] = 0
            team['next_watering_time'] = 0
            team['has_pick_letter'] = False
            next_ts = 0
        if int(team.get('watering_num', 0)) >= water_times:
            await _respond(session, ev, E_WATERING_TOO_MANY_TIMES, {})
            return
        players = _online_members(world, team)
        async with _held(world, *players) as held:
            if held is None:
                return
            count = int(team.get('watering_num', 0)) + 1
            team['watering_num'] = count
            if count >= water_times:
                team['next_watering_time'] = now + cd_sec
            # The archive supplies the water counter/cooldown, not a score.
            added = 0
            await _commit_mirror(world, held, team, op='watering')
            data = {
                'jid': jid, 'pid': _wire(world, raw), 'name': _nick(caller),
                'watering_num': count,
                'next_watering_time': int(team.get('next_watering_time', 0)),
                'jieyi_num': int(team.get('jieyi_num', 0)), 'add': added,
            }
            await _respond(session, ev, 0, data)
            for player in held:
                if player is not caller:
                    await _event(player, ev, 0, data)


async def _op_jieyi_get_letter(world, session, args):
    state = _state(world)
    ev = EVENT_PICK_LETTER
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if not _has_tree(team):
            await _respond(session, ev, E_NO_JIEYI_TREE, {})
            return
        water_times = int(_config(world).get('water_times', 0))
        if int(team.get('watering_num', 0)) < water_times:
            await _respond(session, ev, E_LETTER_NOT_WATERING_ENOUGH, {})
            return
        if team.get('has_pick_letter'):
            await _respond(session, ev, E_LETTER_HAS_PICK, {})
            return
        players = _online_members(world, team)
        async with _held(world, *players) as held:
            if held is None:
                return
            team['has_pick_letter'] = True
            await _commit_mirror(world, held, team, op='pick_letter')
            data = {
                'jid': jid, 'pid': _wire(world, raw), 'name': _nick(caller),
                'has_pick_letter': True,
                'watering_num': int(team.get('watering_num', 0)),
            }
            await _respond(session, ev, 0, data)
            for player in held:
                if player is not caller:
                    await _event(player, ev, 0, data)


# ---------------------------------------------------------------------------
# Skills / mount / accelerate / season rewards
# ---------------------------------------------------------------------------
async def _op_jieyi_set_skill(world, session, args):
    state = _state(world)
    ev = EVENT_SET_SKILL
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_SKILL_ONLY_LEADER, {})
            return
        stage_id = _int_arg(args[0]) if args else None
        skill_id = _int_arg(args[1]) if len(args) > 1 else None
        if stage_id is None:
            await _respond(session, ev, E_SKILL_STAGE_ERROR, {})
            return
        if skill_id is None:
            await _respond(session, ev, E_SKILL_ID_ERROR, {})
            return
        rows = world.tw.rows.get('jieyi_stage_skill') or {}
        row = rows.get(stage_id)
        if not isinstance(row, Mapping):
            await _respond(session, ev, E_SKILL_STAGE_ERROR, {})
            return
        threshold = _stage_threshold(world, stage_id)
        if threshold is None or int(team.get('jieyi_num', 0)) < threshold:
            await _respond(session, ev, E_SKILL_STAGE_ERROR, {})
            return
        allowed = row.get('skill_id') or ()
        if skill_id not in allowed:
            await _respond(session, ev, E_SKILL_ID_ERROR, {})
            return
        skill_info = team.setdefault('skill_info', {})
        if stage_id in skill_info:
            await _respond(session, ev, E_SKILL_HAS_SET, {})
            return
        players = _online_members(world, team)
        async with _held(world, *players) as held:
            if held is None:
                return
            skill_info[stage_id] = skill_id
            await _commit_mirror(world, held, team, op='set_skill')
            data = {'jid': jid, 'stage_id': stage_id, 'skill_id': skill_id,
                    'skill_info': dict(skill_info)}
            await _respond(session, ev, 0, data)
            for player in held:
                if player is not caller:
                    await _event(player, ev, 0, data)


async def _op_jieyi_reset_skill(world, session, args):
    state = _state(world)
    ev = EVENT_RESET_SKILL
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_SKILL_RESET_ONLY_LEADER, {})
            return
        stage_id = _int_arg(args[0]) if args else None
        rows = world.tw.rows.get('jieyi_stage_skill') or {}
        if stage_id is None or not isinstance(rows.get(stage_id), Mapping):
            await _respond(session, ev, E_SKILL_RESET_STAGE_ERROR, {})
            return
        skill_info = team.setdefault('skill_info', {})
        if stage_id not in skill_info:
            await _respond(session, ev, E_SKILL_RESET_HAS_NOT_SET, {})
            return
        limit = int(_config(world).get('skill_replace_times', 0))
        resets = team.setdefault('skill_reset_times', {})
        used = int(resets.get(stage_id, 0))
        if used >= limit:
            await _respond(session, ev, E_SKILL_RESET_TIMES, {})
            return
        players = _online_members(world, team)
        async with _held(world, *players) as held:
            if held is None:
                return
            resets[stage_id] = used + 1
            skill_info.pop(stage_id, None)
            await _commit_mirror(world, held, team, op='reset_skill')
            data = {'jid': jid, 'stage_id': stage_id,
                    'skill_info': dict(skill_info), 'reset_times': resets[stage_id]}
            await _respond(session, ev, 0, data)
            for player in held:
                if player is not caller:
                    await _event(player, ev, 0, data)


async def _op_rpc_get_jieyi_team_mount(world, session, args):
    state = _state(world)
    ev = EVENT_GET_DATA
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        cfg = (world.tw.rows.get('jieyi_mount_sysd') or {}).get(1) or {}
        need = int(cfg.get('qingyi', 0))
        if int(team.get('histroy_max_jieyi_num', 0)) < need:
            await _respond(session, ev, E_LEVEL_TOO_LOW, {'need': need})
            return
        data = _team_view(world, team)
        data['mount'] = {'id': 1, 'level': int(cfg.get('level', 0)),
                         'mail_no': int(cfg.get('mail_no', 0)), 'qingyi': need}
        await _respond(session, ev, 0, data)


async def _op_jieyi_fetch_accelerate_task(world, session, args):
    state = _state(world)
    ev = EVENT_FETCH_ACCELERATE_TASk
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, ERR_ACCEL_NOT_IN_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, ERR_ACCEL_NOT_LEADER, {})
            return
        task_id = _int_arg(args[0]) if args else None
        rows = world.tw.rows.get('jieyi_accelerate_task') or {}
        row = rows.get(task_id) if task_id is not None else None
        if not isinstance(row, Mapping):
            await _respond(session, ev, E_JIEYI_QUEST_NOT_IN_PROPERTY, {})
            return
        tasks = team.setdefault('accelerate_tasks', {})
        if task_id in tasks:
            await _respond(session, ev, ERR_TASK_HAS_FETCH, {})
            return
        pre = row.get('pre_mission')
        if pre is not None and int(pre) not in tasks:
            await _respond(session, ev, ERR_NOT_FINISH_PRE_TASK, {})
            return
        stage = _stage_for(world, int(team.get('jieyi_num', 0)))
        player_num = row.get('player_num') or ()
        idx = stage - 1 if player_num else 0
        idx = max(0, min(len(player_num) - 1, idx)) if player_num else 0
        need_num = int(player_num[idx]) if player_num else 0
        if len(team.get('members', {})) < need_num:
            await _respond(session, ev, ERR_ACCEL_NOT_ENOUGH_MEMBER, {})
            return
        players = _online_members(world, team)
        if any(player.actor.body.spaceno != caller.actor.body.spaceno
               for player in players):
            await _respond(session, ev, ERR_ACCEL_NOT_AROUND, {})
            return
        window = row.get('time')
        if (not window or len(window) != 2
                or not datetime(*window[0], tzinfo=day_play.TZ).timestamp() <= _now()
                <= datetime(*window[1], tzinfo=day_play.TZ).timestamp()):
            await _respond(session, ev, ERR_NOT_IN_TASK_TIME, {})
            return
        world.app.gaps.record('gameplay', 'jieyi_fetch_accelerate_task',
                              'task_completion_and_reward_contract_missing', session)
        await _respond(session, ev, E_JIEYI_TEAM_ERR, {})


async def _op_jieyi_request_season_reward(world, session, args):
    state = _state(world)
    season_id = _int_arg(args[0]) if args else None
    reward_type = _int_arg(args[1]) if len(args) > 1 else None
    reward_id = _int_arg(args[2]) if len(args) > 2 else None
    ev = (EVENT_REQUEST_ACHIEVEMENT_REWARD if reward_type == ACHIEVEMENT_REWARD
          else EVENT_REQUEST_SCORE_REWARD)
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if season_id is None or reward_type is None or reward_id is None:
            await _respond(session, ev, ERR_INVALID_REWARD_ID, {})
            return
        seasons = world.tw.rows.get('jieyi_achievement_season') or {}
        if season_id != p8_achieve_book.active_season(world.tw, _now()):
            await _respond(session, ev, ERR_NOT_CUR_SEASON_REWARD, {})
            return
        if reward_type == SCORE_REWARD:
            rows = world.tw.rows.get('jieyi_season_reward') or {}
            row = rows.get(reward_id)
            if (not isinstance(row, Mapping) or reward_id not in seasons[season_id]['reward']
                    or row.get('type') != 3 or row.get('score') not in seasons[season_id]['score']
                    or row.get('reward') not in world.tw.rows['stuff_items']
                    or type(row.get('num')) is not int or row['num'] <= 0):
                await _respond(session, ev, ERR_INVALID_REWARD_ID, {})
                return
            async with _held(world, caller) as held:
                if not held:
                    return
                if season_id != p8_achieve_book.active_season(world.tw, _now()):
                    return await _respond(session, ev, ERR_NOT_CUR_SEASON_REWARD, {})
                props = caller.actor.properties
                ledger = (props.snapshot_root('achievement', View.STORE)
                          if props.has_root('achievement') else {})
                mirror = props.snapshot_root('jieyi_data', View.OWNER)
                if any(claims.get(season_id, {}).get(reward_id) for claims in (
                        ledger.get('season_claims', {}), mirror.get('season_score_reward', {}),
                        p8_social.season_claims(team.get('season_score_reward', {})))):
                    return await _respond(session, ev, ERR_REWARD_HAS_GOT, {})
                scores = ledger.get('season_to_score', {}).get(season_id, {})
                if sum(scores.get(kind, 0) for kind in (1, 2)) < row['score']:
                    return await _respond(session, ev, ERR_SCORE_LACK, {})

                def collect(doc):
                    item_routing.grant_stacks(doc, world.tw, [(row['reward'], row['num'])], bind=1)
                    claims = doc['achievement'].setdefault('season_claims', {})
                    claims.setdefault(season_id, {})[reward_id] = 1
                    p8_social.project_season(doc)
                    return b'jieyi_season'

                try:
                    await _save(world, caller, 'season', collect)
                except FieldError:
                    return await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
                await _flush(world, held)
                await _respond(session, ev, 0, {})
            return
        if reward_type == ACHIEVEMENT_REWARD:
            rows = world.tw.rows.get('jieyi_achievement') or {}
            row = rows.get(reward_id)
            if not isinstance(row, Mapping) or row.get('season') != season_id:
                await _respond(session, ev, ERR_INVALID_REWARD_ID, {})
                return
            if not team.get('achievement', {}).get(reward_id):
                await _respond(session, ev, ERR_ACHIEVEMENT_NOT_ACHIEVED, {})
                return
            claimed = team.setdefault('season_achievement_reward', {})
            if reward_id in claimed:
                await _respond(session, ev, ERR_REWARD_HAS_GOT, {})
                return
            world.app.gaps.record('gameplay', 'jieyi_request_season_reward',
                                  'season_reward_grant_contract_missing', session)
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        await _respond(session, ev, ERR_INVALID_REWARD_ID, {})


# ---------------------------------------------------------------------------
# Old recruit board (jieyi_recruit_*)
# ---------------------------------------------------------------------------
async def _op_jieyi_recruit_create(world, session, args):
    state = _state(world)
    ev = EVENT_JIEYI_RECRUIT_CREATE
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_NOT_LEADER, {})
            return
        rid_existing = team.get('recruit_id')
        if rid_existing and rid_existing in state.recruits:
            await _respond(session, ev, ERR_REPUBLISH, {})
            return
        school_cond = _int_list(args[0]) if args else None
        level_cond = _int_pair(args[1]) if len(args) > 1 else None
        gender_cond = _int_arg(args[2]) if len(args) > 2 else None
        space_cond = _int_list(args[3]) if len(args) > 3 else None
        xiuwei_cond = _int_pair(args[4]) if len(args) > 4 else None
        time_cond = _int_list(args[5]) if len(args) > 5 else None
        gameplay_cond = _int_list(args[6]) if len(args) > 6 else None
        msg = _valid_text(args[7], MAX_RECRUIT_MSG) if len(args) > 7 else None
        if None in (school_cond, level_cond, gender_cond, space_cond,
                    xiuwei_cond, time_cond, gameplay_cond):
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        if msg is None:
            await _respond(session, ev, E_MSG_SENSITIVE, {})
            return
        players = _online_members(world, team)
        async with _held(world, *players) as held:
            if held is None:
                return
            now = _now()
            rid = world.app.codec.text(new_id())
            entry = {
                'recruit_id': rid,
                'pid': _wire(world, raw),
                'name': _nick(caller),
                'level': _level(caller),
                'school': _school(caller),
                'gender': _gender(caller),
                'xiuwei': _xiuwei(caller),
                'hostnum': int(team.get('hostnum', 0)),
                'jid': jid,
                'team_name': team.get('team_name', ''),
                'team_num': len(team.get('members', {})),
                'school_cond': school_cond,
                'level_cond': level_cond,
                'gender_cond': int(gender_cond),
                'space_cond': space_cond,
                'xiuwei_cond': xiuwei_cond,
                'time_cond': time_cond,
                'gameplay_cond': gameplay_cond,
                'msg': msg,
                'accept_list': [],
                'ts': now,
            }
            state.recruits[rid] = entry
            team['recruit_id'] = rid
            await _commit_mirror(world, held, team, op='recruit_create')
            await _respond(session, ev, 0, entry)


async def _op_jieyi_recruit_find(world, session, args):
    state = _state(world)
    ev = EVENT_JIEYI_RECRUIT_FIND
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        school_cond = _int_list(args[0]) if args else None
        level_cond = _int_pair(args[1]) if len(args) > 1 else None
        xiuwei_cond = _int_pair(args[2]) if len(args) > 2 else None
        time_cond = _int_list(args[4]) if len(args) > 4 else None
        if None in (school_cond, level_cond, xiuwei_cond, time_cond):
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {'no_refresh': True})
            return
        now = _now()
        item_time = int(_config(world).get('item_time', 0))
        result = {}
        for rid, entry in state.recruits.items():
            if item_time and now - int(entry.get('ts', 0)) > item_time * 86400:
                continue
            team = state.teams.get(entry.get('jid'))
            if team is None or team.get('recruit_id') != rid:
                continue
            if school_cond and int(entry.get('school', 0)) not in school_cond:
                continue
            level = int(entry.get('level', 0))
            if level_cond[0] <= level_cond[1] and not (level_cond[0] <= level <= level_cond[1]):
                continue
            xiuwei = int(entry.get('xiuwei', 0))
            if xiuwei_cond[0] <= xiuwei_cond[1] and not (
                    xiuwei_cond[0] <= xiuwei <= xiuwei_cond[1]):
                continue
            result[rid] = copy.deepcopy(entry)
        await _respond(session, ev, 0, result)


async def _op_jieyi_recruit_apply(world, session, args):
    state = _state(world)
    ev = EVENT_JIEYI_RECRUIT_APPLY
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        if raw in state.by_member:
            await _respond(session, ev, E_ALREADY_IN_JIEYI, {})
            return
        rid = _text(args[0]) if args else None
        if rid is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        entry = state.recruits.get(rid.strip())
        team = state.teams.get(entry.get('jid')) if isinstance(entry, dict) else None
        if (not isinstance(entry, dict) or team is None
                or team.get('recruit_id') != rid.strip()):
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        wire = _wire(world, raw)
        if entry.get('pid') == wire:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        msg = _text(args[1]) if len(args) > 1 else ''
        if msg is None:
            await _respond(session, ev, E_MSG_SENSITIVE, {})
            return
        msg = msg.strip()
        if len(msg) > MAX_RECRUIT_MSG or any(ord(ch) < 32 for ch in msg):
            await _respond(session, ev, E_MSG_SENSITIVE, {})
            return
        accept = entry.setdefault('accept_list', [])
        if any(item.get('pid') == wire for item in accept):
            await _respond(session, ev, ERR_REPUBLISH, {})
            return
        now = _now()
        accept.append({'pid': wire, 'name': _nick(caller), 'level': _level(caller),
                       'school': _school(caller), 'msg': msg, 'ts': now})
        await _respond(session, ev, 0, {'recruit_id': rid.strip(), 'msg': msg,
                                        'pid': wire})


async def _op_jieyi_recruit_get_self(world, session, args):
    state = _state(world)
    ev = EVENT_JIEYI_RECRUIT_GET_SELF
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        entry = None
        if team is not None and team.get('recruit_id'):
            entry = state.recruits.get(team['recruit_id'])
        if entry is None:
            await _respond(session, ev, 0, {'recruit_id': '', 'accept_list': []})
            return
        await _respond(session, ev, 0, entry)


# ---------------------------------------------------------------------------
# New recruit board (jieyi_recruit_new_*)
# ---------------------------------------------------------------------------
def _person_post(world, caller, team, jid, raw, flag, tag, msg, online, now):
    key = world.app.codec.text(raw)
    return {
        'key': key,
        'publish_flag': flag,
        'tag': tag,
        'msg': msg,
        'online_tag': online,
        'ts': now,
        'pid': _wire(world, raw),
        'name': _nick(caller),
        'level': _level(caller),
        'school': _school(caller),
        'gender': _gender(caller),
        'xiuwei': _xiuwei(caller),
        'hostnum': int(team.get('hostnum', 0)) if team else int(
            getattr(world.app.config, 'server_id', 0)),
        'jid': jid or '',
        'team_name': team.get('team_name', '') if team else '',
        'team_num': len(team.get('members', {})) if team else 1,
    }


async def _op_jieyi_recruit_new_publish(world, session, args):
    state = _state(world)
    ev = EVENT_RECRUIT_PUBLISH
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        flag = _int_arg(args[0]) if args else None
        if flag not in (1, 2):
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        table = 'team_tag_list' if flag == 2 else 'single_tag_list'
        tag = _tag_norm(world, args[1], table) if len(args) > 1 else None
        online = _norm_online(args[3]) if len(args) > 3 else None
        msg = _valid_text(args[2], MAX_RECRUIT_MSG) if len(args) > 2 else None
        if tag is None or online is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        if msg is None:
            await _respond(session, ev, E_MSG_SENSITIVE, {})
            return
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        now = _now()
        if flag == 2:
            if team is None:
                await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
                return
            if team.get('leader') != raw:
                await _respond(session, ev, E_NOT_LEADER, {})
                return
            if jid in state.team_posts:
                await _respond(session, ev, ERR_REPUBLISH, {})
                return
            players = _online_members(world, team)
            async with _held(world, *players) as held:
                if held is None:
                    return
                post = {
                    'key': jid, 'publish_flag': 2, 'tag': tag, 'msg': msg,
                    'online_tag': online, 'ts': now, 'pid': _wire(world, raw),
                    'name': _nick(caller), 'level': _level(caller),
                    'school': _school(caller), 'gender': _gender(caller),
                    'xiuwei': _xiuwei(caller),
                    'hostnum': int(team.get('hostnum', 0)), 'jid': jid,
                    'team_name': team.get('team_name', ''),
                    'team_num': len(team.get('members', {})),
                    'leader': _wire(world, team.get('leader')),
                }
                state.team_posts[jid] = post
                state.post_keys[jid] = ('team', jid)
                team['online_tags'] = [online] if isinstance(online, int) else []
                team['team_online_tags'] = [online] if isinstance(online, int) else []
                team['refresh_time'] = now
                await _commit_mirror(world, held, team, op='recruit_publish')
                await _respond(session, ev, 0, post)
            return
        if raw in state.person_posts:
            await _respond(session, ev, ERR_REPUBLISH, {})
            return
        post = _person_post(world, caller, team, jid, raw, 1, tag, msg, online, now)
        state.person_posts[raw] = post
        state.post_keys[post['key']] = ('person', raw)
        await _respond(session, ev, 0, post)


async def _op_jieyi_recruit_new_get_info(world, session, args):
    state = _state(world)
    ev = EVENT_GET_RECRUIT_LIST
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        flag = _int_arg(args[0]) if args else None
        page_id = _int_arg(args[1]) if len(args) > 1 else 0
        if flag not in (1, 2, 3) or page_id is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {
                'pull_flag': flag if isinstance(flag, int) else 0,
                'page_id': page_id or 0, 'max_page': 0, 'list': [], 'infos': {}})
            return
        table = 'single_tag_list' if flag == 1 else 'team_tag_list'
        tag = (_tag_norm(world, args[2], table)
               if len(args) > 2 else '') if len(args) > 2 else ''
        if tag is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {
                'pull_flag': flag, 'page_id': page_id, 'max_page': 0,
                'list': [], 'infos': {}})
            return
        number = _int_arg(args[3]) if len(args) > 3 else 0
        name_find = _text(args[5]) if len(args) > 5 and args[5] is not None else ''
        if name_find is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {
                'pull_flag': flag, 'page_id': page_id, 'max_page': 0,
                'list': [], 'infos': {}})
            return
        name_find = name_find.strip()
        online = _norm_online(args[7]) if len(args) > 7 else 0
        if online is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {
                'pull_flag': flag, 'page_id': page_id, 'max_page': 0,
                'list': [], 'infos': {}})
            return
        if flag == 1:
            source = list(state.person_posts.values())
        else:
            source = list(state.team_posts.values())
        items = []
        for post in source:
            if not _unset(tag) and post.get('tag') != tag:
                continue
            if not _unset(number):
                if flag == 1:
                    if int(post.get('school', 0)) != int(number):
                        continue
                else:
                    if int(post.get('team_num', 0)) != int(number):
                        continue
            if name_find and name_find not in post.get('name', '') \
                    and name_find not in post.get('team_name', ''):
                continue
            if not _unset(online) and post.get('online_tag') != online:
                continue
            items.append(copy.deepcopy(post))
        items.sort(key=lambda item: item.get('ts', 0), reverse=True)
        total = len(items)
        max_page = max(0, (total - 1) // JIEYI_PAGE_SIZE) if total else 0
        page = max(0, min(page_id, max_page))
        selected = items[page * JIEYI_PAGE_SIZE:(page + 1) * JIEYI_PAGE_SIZE]
        await _respond(session, ev, 0, {
            'pull_flag': flag, 'page_id': page, 'max_page': max_page,
            'total': total, 'list': selected,
            'infos': {item['key']: item for item in selected},
        })


async def _op_jieyi_recruit_new_get_self_person_info(world, session, args):
    state = _state(world)
    ev = EVENT_SELF_INFO_PERSON
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        post = state.person_posts.get(raw)
        await _respond(session, ev, 0, {
            'invite_info': _received_invites(state, world, raw),
            'publish': copy.deepcopy(post) if post else {},
        })


async def _op_jieyi_recruit_new_get_self_team_info(world, session, args):
    state = _state(world)
    ev = EVENT_SELF_INFO_TEAM
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        post = state.team_posts.get(jid)
        await _respond(session, ev, 0, {
            'require_info': _requests_list(state, world, jid),
            'invite_info': _sent_invites(state, world, jid),
            'publish': copy.deepcopy(post) if post else {},
        })


async def _op_jieyi_recruit_new_invite_person(world, session, args):
    state = _state(world)
    ev = EVENT_INVITE_PERSON
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_NOT_LEADER, {})
            return
        target_raw = _person_from_key(state, world, args[0]) if args else None
        if target_raw is None:
            # A direct pid that already belongs to a team reports the TW
            # E_ALREADY_IN_JIEYI(2) error before the generic "no poster" error.
            direct = _raw(world, args[0]) if args else None
            if direct is not None and direct in state.by_member:
                await _respond(session, ev, E_ALREADY_IN_JIEYI, {})
                return
            await _respond(session, ev, E_INVITE_HAS_NO_NEW, {})
            return
        if target_raw in state.by_member:
            await _respond(session, ev, E_ALREADY_IN_JIEYI, {})
            return
        if jid in state.new_invites.get(target_raw, {}):
            await _respond(session, ev, ERR_REPUBLISH, {})
            return
        msg = _text(args[1]) if len(args) > 1 and args[1] is not None else ''
        if msg is None or len(msg.strip()) > MAX_RECRUIT_MSG \
                or any(ord(ch) < 32 for ch in msg.strip()):
            await _respond(session, ev, E_MSG_SENSITIVE, {})
            return
        msg = msg.strip()
        key_text = _text(args[0]) or world.app.codec.text(target_raw)
        target = _online(world, target_raw)
        error = _invite_error(world, state, caller, target)
        if error:
            return await _respond(session, ev, error, {})
        post = state.person_posts.get(target_raw)
        name = _nick(target) if target is not None else (post or {}).get('name', '')
        level = _level(target) if target is not None else int((post or {}).get('level', 0))
        school = _school(target) if target is not None else int((post or {}).get('school', 0))
        now = _now()
        members = team.get('members', {})
        entry = {
            'jid': jid, 'key': key_text,
            'team_name': team.get('team_name', ''),
            'leader': _wire(world, team.get('leader')),
            'leader_name': members.get(team.get('leader'), {}).get('name', ''),
            'pid': _wire(world, raw),
            'team_num': len(members),
            'msg': msg, 'ts': now,
            'target': _wire(world, target_raw), 'name': name,
            'level': level, 'school': school,
        }
        state.new_invites.setdefault(target_raw, {})[jid] = entry
        await _respond(session, ev, 0, {
            'key': key_text, 'pid': _wire(world, target_raw), 'msg': msg,
            'invite_info': _sent_invites(state, world, jid),
            'require_info': _requests_list(state, world, jid),
        })


async def _op_jieyi_recruit_new_delete_person(world, session, args):
    state = _state(world)
    ev = EVENT_INVITE_PERSON_DELETE
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        other_raw = _raw(world, args[0]) if args else None
        if other_raw is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {
                'invite_info': _received_invites(state, world, raw)})
            return
        other_wire = _wire(world, other_raw)
        removed = False
        received = state.new_invites.get(raw, {})
        for team_jid in list(received):
            entry = received[team_jid]
            if entry.get('pid') == other_wire or entry.get('leader') == other_wire:
                received.pop(team_jid, None)
                removed = True
        if not received:
            state.new_invites.pop(raw, None)
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if not removed and team is not None and team.get('leader') == raw:
            by_team = state.new_invites.get(other_raw)
            if by_team is not None and jid in by_team:
                by_team.pop(jid, None)
                if not by_team:
                    state.new_invites.pop(other_raw, None)
                removed = True
        if not removed:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {
                'invite_info': _received_invites(state, world, raw)})
            return
        await _respond(session, ev, 0, {
            'invite_info': _received_invites(state, world, raw)})


async def _op_jieyi_recruit_new_request_team(world, session, args):
    state = _state(world)
    ev = EVENT_REQUEST_TEAM
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        if raw in state.by_member:
            await _respond(session, ev, E_ALREADY_IN_JIEYI, {})
            return
        key_text = _text(args[0]) if args else None
        jid = _team_from_key(state, world, key_text) if key_text is not None else None
        team = state.teams.get(jid) if jid else None
        if team is None or key_text is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        msg = _text(args[1]) if len(args) > 1 and args[1] is not None else ''
        if msg is None or len(msg.strip()) > MAX_RECRUIT_MSG \
                or any(ord(ch) < 32 for ch in msg.strip()):
            await _respond(session, ev, E_MSG_SENSITIVE, {})
            return
        msg = msg.strip()
        requests = state.new_requests.setdefault(jid, {})
        if raw in requests:
            await _respond(session, ev, ERR_REPUBLISH, {})
            return
        limit = int(((world.tw.rows.get('jieyi_team') or {}).get(1) or {}).get(
            'team_apply_limit', 0))
        if limit and len(requests) >= limit:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {})
            return
        now = _now()
        entry = {
            'jid': jid, 'key': key_text.strip(), 'pid': _wire(world, raw),
            'name': _nick(caller), 'level': _level(caller),
            'school': _school(caller), 'gender': _gender(caller),
            'xiuwei': _xiuwei(caller), 'msg': msg, 'ts': now,
        }
        requests[raw] = entry
        await _respond(session, ev, 0, {
            'key': key_text.strip(), 'jid': jid, 'pid': _wire(world, raw),
            'msg': msg, 'require_info': _requests_list(state, world, jid),
        })


async def _op_jieyi_recruit_new_delete_team(world, session, args):
    state = _state(world)
    ev = EVENT_INVITE_TEAM_DELETE
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_NOT_IN_JIEYI_TEAM, {})
            return
        if team.get('leader') != raw:
            await _respond(session, ev, E_NOT_LEADER, {})
            return
        req_raw = _raw(world, args[0]) if args else None
        requests = state.new_requests.setdefault(jid, {})
        removed = requests.pop(req_raw, None) if req_raw is not None else None
        if removed is None:
            await _respond(session, ev, E_JIEYI_TEAM_ERR, {
                'require_info': _requests_list(state, world, jid)})
            return
        await _respond(session, ev, 0, {
            'require_info': _requests_list(state, world, jid)})


async def _op_jieyi_recruit_new_delete(world, session, args):
    state = _state(world)
    ev = EVENT_DELETE_PUBLISH
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        raw = caller.session.char.id
        jid = state.by_member.get(raw)
        team = state.teams.get(jid) if jid else None
        if (team is not None and team.get('leader') == raw
                and jid in state.team_posts):
            state.team_posts.pop(jid, None)
            state.post_keys.pop(jid, None)
            state.new_requests.pop(jid, None)
            await _respond(session, ev, 0, {'publish_flag': 2, 'deleted': 1})
            return
        if raw in state.person_posts:
            post = state.person_posts.pop(raw)
            state.post_keys.pop(post.get('key'), None)
            await _respond(session, ev, 0, {'publish_flag': 1, 'deleted': 1})
            return
        await _respond(session, ev, E_JIEYI_TEAM_ERR, {'deleted': 0})


async def _op_pull_jieyi_data(world, session, args):
    state = _state(world)
    ev = EVENT_GET_DATA
    async with state.lock:
        caller = _player(world, session)
        if caller is None:
            return
        jid = _team_from_key(state, world, args[0]) if args else None
        team = state.teams.get(jid) if jid else None
        if team is None:
            await _respond(session, ev, E_PULL_DATA_HAS_NO_JID, {})
            return
        # other_avatar/jieyi.Jieyi: only jid is public. Even the owner's
        # response must omit PERSISTENT-only refresh_time.
        view = _team_view(world, team)
        if session.char.id in team['members']:
            view = p8_social.ROOTS['jieyi_data'].project(view, View.OWNER)
        else:
            fields = p8_social.ROOTS['jieyi_data'].children
            view = {key: value for key, value in view.items() if fields[key].allows(View.OBSERVER)}
        await _respond(session, ev, 0, view, is_self=False)


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
HANDLERS = {
    'jieyi_create_team': _op_jieyi_create_team,
    'jieyi_invite': _op_jieyi_invite,
    'jieyi_invite_vote_reply': _op_jieyi_invite_vote_reply,
    'jieyi_vote_reply': _op_jieyi_vote_reply,
    'jieyi_quit': _op_jieyi_quit,
    'jieyi_kick_player': _op_jieyi_kick_player,
    'jieyi_demise_leader': _op_jieyi_demise_leader,
    'jieyi_modify_team_name': _op_jieyi_modify_team_name,
    'pull_jieyi_data': _op_pull_jieyi_data,
    'jieyi_get_seed': _op_jieyi_get_seed,
    'jieyi_get_tree': _op_jieyi_get_tree,
    'jieyi_watering': _op_jieyi_watering,
    'jieyi_get_letter': _op_jieyi_get_letter,
    'jieyi_set_skill': _op_jieyi_set_skill,
    'jieyi_reset_skill': _op_jieyi_reset_skill,
    'rpc_get_jieyi_team_mount': _op_rpc_get_jieyi_team_mount,
    'jieyi_fetch_accelerate_task': _op_jieyi_fetch_accelerate_task,
    'jieyi_request_season_reward': _op_jieyi_request_season_reward,
    'jieyi_recruit_create': _op_jieyi_recruit_create,
    'jieyi_recruit_find': _op_jieyi_recruit_find,
    'jieyi_recruit_apply': _op_jieyi_recruit_apply,
    'jieyi_recruit_get_self': _op_jieyi_recruit_get_self,
    'jieyi_recruit_new_delete': _op_jieyi_recruit_new_delete,
    'jieyi_recruit_new_delete_person': _op_jieyi_recruit_new_delete_person,
    'jieyi_recruit_new_delete_team': _op_jieyi_recruit_new_delete_team,
    'jieyi_recruit_new_get_info': _op_jieyi_recruit_new_get_info,
    'jieyi_recruit_new_get_self_person_info': _op_jieyi_recruit_new_get_self_person_info,
    'jieyi_recruit_new_get_self_team_info': _op_jieyi_recruit_new_get_self_team_info,
    'jieyi_recruit_new_invite_person': _op_jieyi_recruit_new_invite_person,
    'jieyi_recruit_new_publish': _op_jieyi_recruit_new_publish,
    'jieyi_recruit_new_request_team': _op_jieyi_recruit_new_request_team,
}


async def handle(session, name, args):
    world = getattr(session.app, 'world', None)
    if world is None:
        return
    fn = HANDLERS.get(name)
    if fn is None:
        return
    await _load_directory(world)
    await fn(world, session, list(args))
