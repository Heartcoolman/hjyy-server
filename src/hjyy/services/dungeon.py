"""Wave 3 general five-person team dungeon framework (server-only draft).

Client/archive evidence (TW 63.1.1.79):
- `scene_info[2040/2041/2050]`: space_type=1, team_min_num=1, is_confirm_needed=1,
  level_min=40/50/60, weekly_times=2/1/2, monster_level_min_max, entrance/orientation,
  out_space_no=5, duration=7200, boss_jinzhi_fuhuo=3 (no in-place revive during boss fight).
- `instance_guide` (level_limit, member_limit=5, hard_level 0=daily 05:00 / 1=Mon 05:00,
  reward_finish_count_down 120s, reward_loop_lenth, instance_name) and `fuben_rewards`
  (boss_no, boss_bonus_individual, boss_bonus_team, one_time_bonus).
- `fuben_confirm_data[1]` queren_zhuangtai_chixu_shijian=60 -> entry vote window (default 30s).
- `fuben_emails[1]` (title, content {instance}{level}, sender, sender_npc, remind_day) via
  `mail.mail_service.send_mail` for bag-full fallback and clear commemorative mail.
- `hexm/common/consts/vote.py`: VOTE_AGREE='a', VOTE_REJECT='r'; ROLL 'n' > 'g' > 'b'.
- Client `imp_space.py` handlers (`rpc_enter_space_back`, `rpc_start_fuben_vote`,
  `rpc_notify_fuben_vote`, `rpc_end_fuben_vote`, `rpc_start_roll_stuff`,
  `rpc_roll_stuff_point`, `rpc_notify_vote_result` flat [pid, vote_id, roll_point],
  `rpc_roll_stuff_timeout`, `rpc_fuben_roll_empty`, `rpc_instance_boss_reward_full`,
  `rpc_instance_get_email_reward`, `rpc_one_team_dungeon_destroy`,
  `rpc_instance_team_reward_mode_notify`).

Lock discipline: never hold two player locks at once; never call `send_mail` (which
acquires `player.lock` internally when online) while holding `player.lock`.
All `flush_owner` calls run inside `async with movement_delivery(session):`.
"""
import asyncio
from dataclasses import dataclass, field
import random
import math
import time
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.sync.live import FieldError, default_instance_data
from hjyy.sync.schema import View
from . import battle_effects as buffs, mail
from .battle_math import monster_attrs
from . import boss_ai
from . import dungeon_flow
from .monsters import MonsterPoint, Stationary, _attack
from .movement import MoveError, movement_delivery
from .tw_contracts import sync_event

ERR_OK = 0
ERR_ENTER_SPACE_OF_INVALID_SPACENO = 10400
ERR_ENTER_SPACE_OF_NOT_IN_TEAM = 10403
ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT = 10405
ERR_ENTER_SPACE_OF_MEMBER_LEVEL_LIMIT = 10410
ERR_ENTER_SPACE_OF_SPACE_IN_BOSS_BATTLE = 10413
ERR_ENTER_SPACE_OF_VOTE_FAIL = 10415
ERR_ENTER_SPACE_OF_VOTE_TIMEOUT = 10416
ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN = 10426
ERR_ENTER_SPACE_ONE_MEMBER_NOT_IN_WORLD = 10446

VOTE_AGREE = 'a'
VOTE_REJECT = 'r'
ROLL_NEED = 'n'
ROLL_GREED = 'g'
ROLL_ABSTAIN = 'b'
ROLL_ORDER = {ROLL_NEED: 3, ROLL_GREED: 2, ROLL_ABSTAIN: 1}

ENTRY_VOTE_TIMEOUT = 30.0
ROLL_TIMEOUT = 30.0
EMPTY_GRACE_SECONDS = 30.0
LOOP_INTERVAL = 0.1
# First-wave team dungeons explicitly enabled in Spec section 4.2 (2040/2041/2050).
SUPPORTED_SPACENOS = frozenset({2040, 2041, 2050})


def clamp_monster_level(avg_level, bounds):
    lo, hi = bounds
    return int(min(max(avg_level, lo), hi))


def can_need_item(tw, stuff_no, school):
    """School-bound equipment only allows Need ('n') for its own school."""
    eq = tw.rows.get('equips', {}).get(stuff_no)
    if not eq:
        return True
    req = eq.get('school_require', 0) or 0
    return req in (0, school)


def daily_reset_ts(now):
    """Most recent local 05:00 boundary at or before `now`."""
    lt = time.localtime(now)
    base = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 5, 0, 0, 0, 0, -1))
    return int(base if now >= base else base - 86400)


def weekly_reset_ts(now):
    """Most recent Monday 05:00 local boundary."""
    lt = time.localtime(now)
    base = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 5, 0, 0, 0, 0, -1)) - lt.tm_wday * 86400
    return int(base if now >= base else base - 7 * 86400)


def period_start(hard_level, now):
    return daily_reset_ts(now) if hard_level == 0 else weekly_reset_ts(now)


def period_limit(scene):
    # hard_level==0 uses weekly_times as the daily allowance (2 on 2040/2050);
    # hard_level==1 resets weekly with weekly_times (1 on 2041).
    return scene.get('weekly_times') or 1


def boss_reward_count(entry, boss_no, hard_level, now):
    """num_map[boss_no] = current period count; negative key stores period stamp."""
    key, stamp_key = int(boss_no), -abs(int(boss_no))
    num_map = entry.get('num_map') or {}
    if num_map.get(stamp_key, 0) < period_start(hard_level, now):
        return 0
    return num_map.get(key, 0)


def draw_pool(tw, pools, rng):
    """Weighted draw from each pool (slot weights; 0 = empty slot)."""
    counts = {}
    for pool in pools or ():
        entries = [tuple(item[:3]) for item in pool]
        weights = [max(0, int(e[2])) for e in entries]
        if not entries or not sum(weights):
            continue
        stuff_no, count, _ = rng.choices(entries, weights=weights, k=1)[0]
        if stuff_no and count > 0:
            counts[stuff_no] = counts.get(stuff_no, 0) + int(count)
    return counts


def draw_team_items(tw, row, rng):
    """Draw `reward_loop_lenth` (default 1) team roll drops weighted over pools."""
    flat = [tuple(item[:3]) for pool in (row.get('random_stuff_list') or ()) for item in pool]
    weights = [max(0, int(e[2])) for e in flat]
    if not flat or not sum(weights):
        return []
    loops = row.get('reward_loop_lenth') or 1
    loops = max(1, min(10, int(loops)))
    result = []
    for stuff_no, count, _ in rng.choices(flat, weights=weights, k=loops):
        if stuff_no and count > 0:
            result.append((int(stuff_no), int(count)))
    return result


def as_reward_pairs(counts):
    return [[int(no), int(cnt)] for no, cnt in sorted(counts.items()) if cnt > 0]


def resolve_roll_winner(choices):
    """choices: {pid: (vote_type, roll_point)} -> (winner_pid, roll_point).

    Strict 'n' > 'g' > 'b'; ties broken by largest roll_point; all 'b' -> (b'', 0).
    """
    ranked = [(ROLL_ORDER.get(kind, 0), point, pid)
              for pid, (kind, point) in choices.items() if kind in (ROLL_NEED, ROLL_GREED)]
    if not ranked:
        return b'', 0
    _, point, pid = max(ranked)
    return pid, int(point)


def dungeon_point(tw, scene_no, serial, number, level, *, placement=None):
    """Same side-effect-free template copy pattern as story_monsters.story_monster_point."""
    template = tw.get('monsters', number)
    row = placement if placement is not None else tw.get(f'spaces.s{scene_no}.monster', serial)
    xyz, yaw = row['position'], float(row.get('orientation') or 0.0)
    tpl = template if template.get('level') == level else dict(template, level=level)
    proto = tw.get('proto_monsters', tpl['prototype_id'])
    innate = tuple(tw.get('buffs', f'{n}_1') for n in tpl.get('birth_buff', ()))
    return MonsterPoint(scene_no, serial, number, Stationary(xyz, yaw), tpl,
                        monster_attrs(tw, tpl), innate,
                        boss_ai.engage_attack(tw, number) or _attack(tw, proto),
                        proto.get('death_remain_time', 8), None)


@dataclass(slots=True)
class EntryVote:
    vote_id: bytes
    spaceno: int
    leader_pid: bytes
    members: list
    started_at: float
    deadline: float
    votes: dict = field(default_factory=dict)   # pid(bytes) -> 'a' | 'r'
    team_id: object = None
    deciding: bool = False


@dataclass(slots=True)
class RollSession:
    vote_id: bytes
    stuff_no: int
    count: int
    boss_no: int
    spaceno: int
    stuff_rid: int
    vote_pids: list
    schools: dict
    started_at: float
    timeout_at: float
    choices: dict = field(default_factory=dict)   # pid(bytes) -> (vote_type, point)
    vote_data: dict = field(default_factory=dict)
    settled: bool = False


@dataclass(slots=True)
class DungeonInstance:
    space_id: bytes                       # wire space_id (matches on_teleport_in)
    spaceno: int
    team_id: object                       # wire team_id bytes or None
    owner_key: str
    created_at: float
    expires_at: float
    entrance: tuple
    orientation: float
    boss_numbers: tuple
    boss_rewards_ind: tuple
    boss_rewards_team: tuple
    one_time_bonus: int
    hard_level: int
    reward_limit: int
    avg_level: float
    monsters: dict = field(default_factory=dict)        # actor.guid -> Actor
    by_serial: dict = field(default_factory=dict)       # serial -> Actor
    boss_actors: dict = field(default_factory=dict)     # boss_no -> Actor
    members: dict = field(default_factory=dict)         # pid(bytes) -> (scene_no, xyz, yaw)
    member_guids: dict = field(default_factory=dict)    # pid(bytes) -> actor.guid
    member_online: dict = field(default_factory=dict)   # pid(bytes) -> bool
    members_in_space: set = field(default_factory=set)  # pid(bytes) currently inside
    departed: set = field(default_factory=set)          # pid(bytes) explicitly left
    killed_bosses: list = field(default_factory=list)
    settled_bosses: set = field(default_factory=set)
    rewarded_once: set = field(default_factory=set)     # pid(bytes) granted one_time_bonus
    active_rolls: dict = field(default_factory=dict)    # vote_id(bytes) -> RollSession
    stage_index: int = 0
    boss_in_combat: bool = False
    entered: set = field(default_factory=set)  # serials whose client entrance has finished
    wipe_in_progress: bool = False
    empty_since: float | None = None
    finish_at: float | None = None
    destroyed: bool = False
    flow: object | None = None


class DungeonManager:
    def __init__(self, world):
        self.world = world
        self.instances = {}            # wire space_id(bytes) -> DungeonInstance
        self.by_team = {}              # team_id.hex() -> wire space_id(bytes)
        self.pending_votes = {}        # vote_id(bytes) -> EntryVote
        self._player_votes = {}        # pid(bytes) -> vote_id(bytes)
        self._loop_task = None
        self._jobs = set()
        self._closed = False

    # ------------------------------------------------------------------ helpers
    def supported(self, spaceno):
        if type(spaceno) is not int or self.world is None or spaceno not in SUPPORTED_SPACENOS:
            return False
        rows = self.world.tw.rows
        return (spaceno in rows.get('fuben_rewards', {})
                and spaceno in rows.get('instance_guide', {})
                and f'spaces.s{spaceno}.monster' in rows
                and rows.get('scene_info', {}).get(spaceno, {}).get('space_type') == 1)

    def instance_for(self, space_id):
        if type(space_id) is str:
            space_id = space_id.encode('utf-8')
        if type(space_id) is not bytes or not space_id:
            return None
        inst = self.instances.get(space_id)
        if inst is not None:
            return inst
        codec = self.world.app.codec
        try:
            raw = codec.parse(space_id)
        except Exception:
            raw = None
        if raw is not None:
            for key, candidate in self.instances.items():
                if key == raw or codec.wire(raw) == key:
                    return candidate
        return None

    def instance_for_player(self, player):
        if player is None or self.instance_for_player_scene(player) is None:
            return
        inst = self.instance_for_player_scene(player)
        return None if inst.destroyed else inst

    def instance_for_player_scene(self, player):
        scene_no = player.actor.body.spaceno
        if scene_no not in (2040, 2041, 2050):
            return None
        pid = player.session.entity.wire_id
        for inst in self.instances.values():
            if inst.destroyed or inst.spaceno != scene_no:
                continue
            if pid in inst.members and (pid in inst.members_in_space or pid not in inst.departed):
                return inst
        return None

    def instance_for_pid(self, pid):
        for inst in self.instances.values():
            if not inst.destroyed and pid in inst.members and pid not in inst.departed:
                return inst
        return None

    def _team_of_pid(self, pid):
        return self.world.teams.by_member.get(pid)

    def _owner_key_for_player(self, player):
        team = self._team_of_pid(player.session.entity.wire_id)
        return f'team:{team.tid.hex()}' if team is not None else f'solo:{player.session.char.id.hex()}'

    def _level_cap(self):
        return getattr(self.world.app.config, 'level_cap', None)

    def _level_error_for(self, target, spaceno):
        scene = self.world.tw.get('scene_info', spaceno)
        guide = self.world.tw.get('instance_guide', spaceno)
        minimum = max(scene.get('level_min', 1), guide.get('level_limit', 1))
        cap = self._level_cap()
        level = target.actor.properties.snapshot_root('base', View.OWNER)['level']
        if level < minimum or (cap is not None and cap < minimum):
            return True
        return False

    def _team_members_of(self, player):
        team = self._team_of_pid(player.session.entity.wire_id)
        if team is None:
            return None, []
        return team, [pid for pid in team.slots if pid]

    def _validate_entry_locked(self, player, spaceno):
        """Caller holds `player.lock`. Returns (error_code, member_players)."""
        if not self.supported(spaceno):
            return ERR_ENTER_SPACE_OF_INVALID_SPACENO, []
        current_inst = self.instance_for_player(player)
        if current_inst is not None and not current_inst.destroyed:
            return (ERR_OK, [player]) if current_inst.spaceno == spaceno else (
                ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN, [])
        team, member_pids = self._team_members_of(player)
        if team is None or player.session.entity.wire_id not in member_pids:
            return ERR_ENTER_SPACE_OF_NOT_IN_TEAM, []
        pid = player.session.entity.wire_id
        if team.leader != pid:
            return ERR_ENTER_SPACE_OF_NOT_IN_TEAM, []
        scene = self.world.tw.get('scene_info', spaceno)
        guide = self.world.tw.get('instance_guide', spaceno)
        member_limit = guide.get('member_limit') or 5
        team_min = scene.get('team_min_num') or 1
        if not team_min <= len(member_pids) <= member_limit:
            return ERR_ENTER_SPACE_OF_NOT_IN_TEAM, []
        if self._level_error_for(player, spaceno):
            return ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT, []
        players = []
        for mpid in member_pids:
            info = team.profiles.get(mpid, {})
            target = self.world.teams.active(mpid)
            if target is None or target.pending or info.get('online', 1) == 0:
                return ERR_ENTER_SPACE_ONE_MEMBER_NOT_IN_WORLD, []
            other = self.instance_for_player(target)
            if other is not None and not other.destroyed:
                if other.spaceno == spaceno and other.team_id == team.tid and other.boss_in_combat:
                    return ERR_ENTER_SPACE_OF_SPACE_IN_BOSS_BATTLE, []
                return ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN, []
            src = target.actor.body.spaceno
            if self.world.visits.is_dungeon(src) and not self.supported(src):
                return ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN, []
            if src not in self.world.tables.rows.get('scenes', {}) and not self.supported(src):
                # Allow catalog story/maps via scene_info too.
                if src not in self.world.tw.rows.get('scene_info', {}):
                    return ERR_ENTER_SPACE_ONE_MEMBER_NOT_IN_WORLD, []
            if self._level_error_for(target, spaceno):
                return (ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT if mpid == pid
                        else ERR_ENTER_SPACE_OF_MEMBER_LEVEL_LIMIT), []
            players.append(target)
        return ERR_OK, players

    # -------------------------------------------------------- property helpers
    async def _mutate_locked(self, player, operation, mutate):
        """Commit property change under the caller's held `player.lock`."""
        receipt = await self.world.change_locked(player, operation, mutate)
        await self.world.app.db.delivered(receipt)
        return receipt

    async def _edit_player(self, player, operation, mutate):
        if (self.world.players.get(player.actor.guid) is not player
                or player.session.state != 'IN_GAME'):
            return False
        async with player.lock:
            await self._mutate_locked(player, operation, mutate)
            if not player.pending:
                async with movement_delivery(player.session):
                    await self.world.flush_owner(player)
        return True

    def _ensure_roots(self, state):
        defaults = default_instance_data()
        inst = state.get('instance_data')
        if not isinstance(inst, dict):
            inst = state['instance_data'] = {}
        for key, val in defaults.items():
            inst.setdefault(key, val)
        drop = state.get('drop_ascrip_data')
        if not isinstance(drop, dict):
            drop = state['drop_ascrip_data'] = {'refresh_ts': 0, 'num_map': {}}
        drop.setdefault('refresh_ts', 0)
        drop.setdefault('num_map', {})
        if not isinstance(state.get('votes'), dict):
            state['votes'] = {}
        if not isinstance(state.get('roll_votes'), dict):
            state['roll_votes'] = {}

    def _bump_num_map(self, state, boss_no, hard_level, now):
        self._ensure_roots(state)
        start = period_start(hard_level, now)
        num_map = state['drop_ascrip_data']['num_map']
        stamp_key = -abs(int(boss_no))
        if num_map.get(stamp_key, 0) < start:
            num_map[int(boss_no)] = 0
            num_map[stamp_key] = start
        num_map[int(boss_no)] = num_map.get(int(boss_no), 0) + 1
        state['drop_ascrip_data']['refresh_ts'] = daily_reset_ts(now)

    def _member_drop_entry(self, player):
        props = player.actor.properties
        try:
            return props.snapshot_root('drop_ascrip_data', View.STORE)
        except Exception:
            return {'refresh_ts': 0, 'num_map': {}}

    def _member_finished(self, player):
        props = player.actor.properties
        if not props.has_root('instance_data'):
            return {}
        return props.snapshot_root('instance_data', View.STORE).get('finished_inst_no', {})

    # ------------------------------------------------------------ entry flow
    async def apply_enter(self, session, spaceno, spaceid, cntl_info):
        world = self.world
        player = world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return
        if type(spaceno) is not int:
            await self._fail(session, int(spaceno) if str(spaceno).isdigit() else 0,
                             ERR_ENTER_SPACE_OF_INVALID_SPACENO)
            return
        async with player.lock:
            code, players = self._validate_entry_locked(player, spaceno)
            current = self.instance_for_player(player)
            if code:
                await self._fail(session, spaceno, code)
                return
            if current is not None:
                await self._enter_player_locked(current, player)
                return

        # Re-join an existing instance owned by this team if still alive and not full.
        existing = self._team_live_instance(players, spaceno)
        if existing is not None and self._member_belongs(existing, session.entity.wire_id, players):
            if existing.boss_in_combat:
                await self._fail(session, spaceno, ERR_ENTER_SPACE_OF_SPACE_IN_BOSS_BATTLE)
                return
            await self._enter_group(existing, players)
            return

        if len(players) == 1:
            await self._create_and_dispatch(player, spaceno)
            return

        # 2..5 players: create entry confirmation vote.
        vote_id = new_id()
        now = time.monotonic()
        team = self._team_of_pid(session.entity.wire_id)
        vote = EntryVote(
            vote_id=vote_id, spaceno=spaceno, leader_pid=session.entity.wire_id,
            members=list(players), started_at=now,
            deadline=now + ENTRY_VOTE_TIMEOUT,
            votes={session.entity.wire_id: VOTE_AGREE},
            team_id=team.tid if team is not None else None,
        )
        self.pending_votes[vote_id] = vote
        self.ensure_loop()
        for p in players:
            self._player_votes[p.session.entity.wire_id] = vote_id
        ts = int(time.time())
        for p in players:
            if self.world.players.get(p.actor.guid) is not p or p.session.state != 'IN_GAME':
                continue
            try:
                async with p.lock:
                    def write(state, vid=vote_id, sp=spaceno, ld=session.entity.wire_id, stamp=ts):
                        self._ensure_roots(state)
                        state['votes'][vid] = {
                            'votes': {ld: VOTE_AGREE},
                            'extra': {'spaceno': sp, 'leader_id': ld}, 'ts': stamp,
                        }
                        return b'dungeon_vote'
                    await self._mutate_locked(p, f'dungeon:vote:create:{vote_id.hex()}', write)
                    async with movement_delivery(p.session):
                        await p.session.reply('rpc_start_fuben_vote', vote_id)
                        await self.world.flush_owner(p)
            except (ConnectionError, OSError, TimeoutError, MoveError):
                continue

    def _team_live_instance(self, players, spaceno):
        if not players:
            return None
        pid = players[0].session.entity.wire_id
        team = self._team_of_pid(pid)
        owner_key = self._owner_key_for_player(players[0])
        for inst in self.instances.values():
            if inst.spaceno != spaceno or inst.destroyed or inst.expires_at < time.time():
                continue
            if team is not None and inst.team_id == team.tid:
                return inst
            if inst.owner_key == owner_key:
                return inst
        return None

    def _member_belongs(self, inst, pid, players):
        return pid in inst.members or any(p.session.entity.wire_id in inst.members for p in players)

    async def _fail(self, session, spaceno, code):
        async with movement_delivery(session):
            await session.reply('rpc_enter_space_back', int(spaceno), int(code), {})

    async def fuben_vote(self, session, vote_id, result):
        player = self.world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return
        if type(vote_id) is str:
            vote_id = vote_id.encode('utf-8')
        if type(result) is bytes:
            result = result.decode('utf-8', 'ignore')
        if result not in (VOTE_AGREE, VOTE_REJECT):
            return
        async with player.lock:
            vote = self.pending_votes.get(vote_id)
            if vote is None or vote.deciding:
                return
            pid = session.entity.wire_id
            if pid not in {m.session.entity.wire_id for m in vote.members}:
                return
            vote.votes[pid] = result
            if result == VOTE_REJECT:
                vote.deciding = True
                outcome = 'reject'
            elif all(m.session.entity.wire_id in vote.votes
                     and vote.votes[m.session.entity.wire_id] == VOTE_AGREE for m in vote.members):
                vote.deciding = True
                outcome = 'agree'
            else:
                outcome = 'continue'

        if outcome == 'continue':
            # Broadcast state + persist to participants' votes map, one lock at a time.
            for m in list(vote.members):
                await self._record_vote_entry(vote, m, pid)
            return

        # Cancel/complete: remove from pending synchronously so timeout tick won't race.
        self.pending_votes.pop(vote_id, None)
        for m in vote.members:
            if self._player_votes.get(m.session.entity.wire_id) == vote_id:
                self._player_votes.pop(m.session.entity.wire_id, None)

        spaceno = vote.spaceno
        if outcome == 'agree':
            # Write all 'a' votes then end_fuben_vote and teleport.
            for m in list(vote.members):
                await self._record_vote_entry(vote, m, pid)
        for m in list(vote.members):
            await self._close_vote_for(vote, m)
        if outcome == 'agree':
            leader = next(m for m in vote.members if m.session.entity.wire_id == vote.leader_pid)
            await self._create_and_dispatch(leader, spaceno, vote=vote)
        else:
            for m in list(vote.members):
                p = self.world.players.get(m.actor.guid)
                if p is not None and p.session.state == 'IN_GAME':
                    async with p.lock:
                        await self._fail(p.session, spaceno, ERR_ENTER_SPACE_OF_VOTE_FAIL)

    async def _record_vote_entry(self, vote, member, pid):
        p = self.world.players.get(member.actor.guid)
        if p is None or p.session.state != 'IN_GAME':
            return
        votes_snapshot = dict(vote.votes)
        try:
            async with p.lock:
                def write(state, vid=vote.vote_id):
                    self._ensure_roots(state)
                    entry = state['votes'].get(vid)
                    if entry is not None:
                        entry['votes'].update(votes_snapshot)
                    return b'dungeon_vote'
                if p.actor.properties.has_root('votes'):
                    await self._mutate_locked(p, f'dungeon:vote:{vote.vote_id.hex()}:{uuid4().hex}', write)
                async with movement_delivery(p.session):
                    await p.session.reply('rpc_notify_fuben_vote', vote.vote_id, pid)
                    await self.world.flush_owner(p)
        except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
            pass

    async def _close_vote_for(self, vote, member):
        p = self.world.players.get(member.actor.guid)
        if p is None or p.session.state != 'IN_GAME':
            return
        try:
            async with p.lock:
                if p.actor.properties.has_root('votes'):
                    def clear(state, vid=vote.vote_id):
                        state.get('votes', {}).pop(vid, None)
                        return b'dungeon_vote'
                    await self._mutate_locked(p, f'dungeon:vote:close:{vote.vote_id.hex()}', clear)
                async with movement_delivery(p.session):
                    await p.session.reply('rpc_end_fuben_vote', vote.vote_id)
                    await self.world.flush_owner(p)
        except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
            pass

    # -------------------------------------------------------- instance build
    def _build_monsters(self, inst):
        flow = getattr(inst, 'flow', None)
        if flow is not None:
            flow.preload_initial(self.world, inst)
            return
        tw, app, scene_no = self.world.tw, self.world.app, inst.spaceno
        lo, hi = tw.get('scene_info', scene_no)['monster_level_min_max']
        level = clamp_monster_level(inst.avg_level, (lo, hi))
        table = tw.rows[f'spaces.s{scene_no}.monster']
        boss_set = set(inst.boss_numbers)
        for key in sorted(table.keys()):
            row = table[key]
            serial = row['serial_id']
            number = row['monster_no']
            point = dungeon_point(tw, scene_no, serial, number, level)
            actor = point.create(app)
            inst.monsters[actor.guid] = actor
            inst.by_serial[serial] = actor
            if number in boss_set and number not in inst.boss_actors:
                inst.boss_actors[number] = actor

    def _average_level(self, players):
        levels = [p.actor.properties.snapshot_root('base', View.OWNER)['level'] for p in players]
        return sum(levels) / max(1, len(levels)) or 1.0

    async def _create_and_dispatch(self, leader, spaceno, *, vote=None):
        async with leader.lock:
            if (self.world.players.get(leader.actor.guid) is not leader
                    or leader.session.state != 'IN_GAME'):
                return None
            code, players_checked = self._validate_entry_locked(leader, spaceno)
            team = self._team_of_pid(leader.session.entity.wire_id)
            # A smaller team can still meet team_min_num. Only the original
            # team and the sessions that voted may use this confirmation.
            if code == ERR_OK and self.instance_for_player(leader) is not None:
                code = ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN
            if code == ERR_OK and vote is not None:
                if (team is None or team.tid != vote.team_id
                        or {p.session.entity.wire_id for p in players_checked} != set(vote.votes)):
                    code = ERR_ENTER_SPACE_OF_NOT_IN_TEAM
                elif any(self.world.players.get(p.actor.guid) is not p for p in vote.members):
                    code = ERR_ENTER_SPACE_ONE_MEMBER_NOT_IN_WORLD
            if code != ERR_OK:
                await self._fail(leader.session, spaceno, code)
                return None

        avg_level = self._average_level(players_checked)
        scene = self.world.tw.get('scene_info', spaceno)
        guide = self.world.tw.get('instance_guide', spaceno)
        rewards = self.world.tw.get('fuben_rewards', spaceno)
        raw_space_id = new_id()
        wire_space_id = self.world.app.codec.wire(raw_space_id)
        now = time.time()
        inst = DungeonInstance(
            space_id=wire_space_id, spaceno=spaceno,
            team_id=team.tid,
            owner_key=self._owner_key_for_player(leader),
            created_at=now, expires_at=now + (scene.get('duration') or 7200),
            entrance=tuple(float(v) for v in scene['entrance']),
            orientation=float(scene.get('orientation') or 0.0),
            boss_numbers=tuple(rewards['boss_no']),
            boss_rewards_ind=tuple(rewards['boss_bonus_individual']),
            boss_rewards_team=tuple(rewards['boss_bonus_team']),
            one_time_bonus=rewards.get('one_time_bonus') or 0,
            hard_level=guide.get('hard_level', 0),
            reward_limit=period_limit(scene),
            avg_level=avg_level,
        )
        for p in players_checked:
            pid = p.session.entity.wire_id
            inst.members[pid] = (p.actor.body.spaceno, tuple(p.actor.body.position), float(p.actor.body.yaw))
            inst.member_guids[pid] = p.actor.guid
            inst.member_online[pid] = True
        inst.flow = dungeon_flow.DungeonFlow.for_instance(self.world, inst)
        if inst.flow is not None:
            inst.flow.start(self.world, inst, time.monotonic())
        self._build_monsters(inst)
        self.instances[wire_space_id] = inst
        if inst.team_id is not None:
            self.by_team[inst.team_id.hex()] = wire_space_id
        # teams.profile() reads visits.instances[spaceno] each tick.
        self.world.visits.instances.setdefault(spaceno, raw_space_id)
        self.ensure_loop()
        await self._enter_group(inst, players_checked)
        return inst

    async def _enter_group(self, inst, players):
        for p in players:
            if self.world.players.get(p.actor.guid) is not p or p.session.state != 'IN_GAME':
                continue
            try:
                async with p.lock:
                    await self._enter_player_locked(inst, p)
            except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                continue

    async def _enter_player_locked(self, inst, player):
        """Caller holds player.lock."""
        if inst.boss_in_combat:
            await self._fail(player.session, inst.spaceno, ERR_ENTER_SPACE_OF_SPACE_IN_BOSS_BATTLE)
            return
        pid = player.session.entity.wire_id
        inst.departed.discard(pid)
        inst.members_in_space.add(pid)
        inst.empty_since = None
        inst.member_online[pid] = True
        if pid not in inst.members:
            inst.members[pid] = (self.world.scene['id'], tuple(self.world.scene['spawn']), 0.0)
            inst.member_guids[pid] = player.actor.guid
            inst.member_online[pid] = True
        # Ensure roots exist & clear stale entry votes before transfer.
        def prep(state):
            self._ensure_roots(state)
            state['votes'] = {}
            return b'dungeon_enter'
        await self._mutate_locked(player, f'dungeon:enter:{inst.space_id.hex()}:{uuid4().hex}', prep)
        await self.world.visits.dungeon_transfer(
            player, inst.spaceno, inst.space_id, inst.entrance, inst.orientation, 'dungeon_enter')
        flow = getattr(inst, 'flow', None)
        if flow is not None:
            await flow.send_snapshot_locked(self.world, inst, player)
        # NOTE: never call visits.landed here; client position packet confirms arrival.

    async def exit_player(self, session, *, reason='dungeon_exit'):
        world = self.world
        player = world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return
        async with player.lock:
            if (world.players.get(session.entity.guid) is not player or player.session is not session
                    or session.state != 'IN_GAME'):
                return
            inst = self.instance_for_player(player)
            if inst is None:
                return
            await self._leave_instance_locked(player, inst, reason=reason)
        self._schedule_maintenance(inst)

    # ------------------------------------------------------- monster entrance
    def finish_enter_action(self, session, entity_id, position, yaw):
        """Record C2S report_enter_action_end(entity_id, pos, yaw); return the serial.

        TW Monster._enter_action_end sends it once per monster with an entrance
        skill and waits for no reply. The server already holds that monster at
        its row position, where the entrance ends, so the client pose is checked
        but never adopted.
        """
        player = self.world.players.get(session.entity.guid)
        if player is None or player.session is not session:
            return None
        inst = self.instance_for_player(player)
        if (inst is None or type(entity_id) is not bytes or type(position) not in (list, tuple)
                or len(position) != 3
                or not all(type(v) in (int, float) and math.isfinite(v) for v in (*position, yaw))):
            return None
        for serial, actor in inst.by_serial.items():
            if actor.entity.wire_id == entity_id:
                if (serial in inst.entered or actor.body.died is not None
                        or not actor.body.point.template.get('enter_action')):
                    return None
                inst.entered.add(serial)
                return serial
        return None

    async def _leave_instance_locked(self, player, inst, *, reason='dungeon_exit'):
        """Caller holds player.lock."""
        world = self.world
        pid = player.session.entity.wire_id
        if inst is not None:
            inst.departed.add(pid)
            inst.members_in_space.discard(pid)
            scene_no, xyz, yaw = inst.members.get(pid, (5, None, 0.0))
        else:
            scene_no, xyz, yaw = 5, None, 0.0
        target_scene, target_xyz, target_yaw = world.visits.return_point(player, (scene_no, xyz, yaw))
        if player.actor.properties.has_root('votes') or player.actor.properties.has_root('roll_votes'):
            def clear(state):
                state['votes'] = {}
                state['roll_votes'] = {}
                return b'dungeon_leave'
            await self._mutate_locked(player, f'dungeon:leave:{uuid4().hex}', clear)
        if inst is not None:
            flow = getattr(inst, 'flow', None)
            if flow is not None:
                await flow.clear_for_player_locked(self.world, inst, player)
            try:
                from hjyy.entities.avatar_members import imp_bot_leader
                await imp_bot_leader.stop_for_player_locked(self.world, player)
            except Exception:
                pass
        if player.actor.body.spaceno != target_scene:
            # Clear arrival guard only via a fresh transfer (sets new arrival_deadline).
            await world.visits.story_transfer(player, target_scene, target_xyz, target_yaw, reason)
        else:
            if player.pending:
                player.arrival_deadline = 0.0
                player.return_unconfirmed = False
            await world.transform_locked(player, target_xyz, target_yaw, source=reason)

    def _schedule_maintenance(self, inst):
        self.ensure_loop()

    # --------------------------------------------------- back to instance RPC
    async def back_to_space(self, session, space_id):
        world = self.world
        player = world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return
        async with player.lock:
            inst = self._resolve_back_target_locked(player, space_id)
            if inst is None or inst.destroyed or inst.expires_at < time.time():
                return
            pid = session.entity.wire_id
            if pid not in inst.members:
                return
            await self._enter_player_locked(inst, player)

    def _resolve_back_target_locked(self, player, space_id):
        pid = player.session.entity.wire_id
        inst = self.instance_for(space_id)
        if inst is None and isinstance(space_id, int) and self.supported(space_id):
            # TW client DungeonLeaveBack.back_to_fuben(spaceno) passes spaceno.
            inst = self.instance_for_pid(pid)
            if inst is None or inst.spaceno != space_id:
                inst = next((c for c in self.instances.values()
                             if not c.destroyed and c.spaceno == space_id and pid in c.members), None)
        elif inst is None and isinstance(space_id, (bytes, str)):
            try:
                text = space_id.decode() if isinstance(space_id, bytes) else space_id
                num = int(text)
            except ValueError:
                num = 0
            if self.supported(num):
                inst = self.instance_for_pid(pid)
                if inst is not None and inst.spaceno != num:
                    inst = None
        return inst

    async def on_relogin(self, player):
        """Restore instance membership visibility after reconnect if still in members."""
        if player is None or getattr(player.session, 'state', None) != 'IN_GAME':
            return
        pid = player.session.entity.wire_id
        inst = self.instance_for_player_scene(player)
        if inst is None or inst.destroyed:
            inst = self.instance_for_pid(pid)
        if inst is None or inst.destroyed:
            return
        if pid not in inst.members or pid in inst.departed:
            return

        async def restore():
            inst.member_guids[pid] = player.actor.guid
            inst.member_online[pid] = True
            in_instance = (player.actor.body.spaceno == inst.spaceno
                           and not getattr(player, 'pending', False))
            if in_instance:
                inst.members_in_space.add(pid)
            flow = getattr(inst, 'flow', None)
            if flow is not None:
                if in_instance:
                    await flow.send_snapshot_locked(self.world, inst, player)
                else:
                    await flow.send_return_info_locked(self.world, inst, player)

        lock = getattr(player, 'lock', None)
        if lock is None:
            await restore()
        else:
            async with lock:
                await restore()

    # -------------------------------------------------------------- roll RPC
    async def roll_vote(self, session, vote_id, vote_type):
        player = self.world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return
        if type(vote_id) is str:
            vote_id = vote_id.encode('utf-8')
        if type(vote_type) is bytes:
            vote_type = vote_type.decode('utf-8', 'ignore')
        if vote_type not in (ROLL_NEED, ROLL_GREED, ROLL_ABSTAIN):
            return
        rs = inst = None
        finish_now = False
        async with player.lock:
            pid = session.entity.wire_id
            inst = self.instance_for_pid(pid)
            if inst is None:
                inst = self._instance_with_roll(vote_id)
            if inst is None:
                return
            rs = inst.active_rolls.get(vote_id)
            if rs is None or rs.settled or pid not in rs.vote_pids or pid in rs.choices:
                return
            school = player.actor.properties.snapshot_root('base', View.OWNER)['school']
            rs.schools[pid] = school
            if vote_type == ROLL_NEED and not can_need_item(self.world.tw, rs.stuff_no, school):
                # Cross-school Need intercepted: reject without consuming their vote.
                async with movement_delivery(session):
                    await session.reply('rpc_roll_stuff_point', vote_id, vote_type, 0)
                return
            point = 0 if vote_type == ROLL_ABSTAIN else random.randint(1, 100)
            rs.choices[pid] = (vote_type, point)
            rs.vote_data[pid] = {'roll_num': point, 'timestamp': float(time.time()), 'vote_type': vote_type}
            entry = rs.vote_data[pid]
            def record_roll(state, vid=vote_id, m_pid=pid, ent=entry, session_rs=rs):
                self._write_roll_vote(state, vid, m_pid, ent, session_rs)
                return b'dungeon_roll'
            await self._mutate_locked(
                player, f'dungeon:roll:vote:{vote_id.hex()}:{uuid4().hex}', record_roll)
            async with movement_delivery(session):
                await session.reply('rpc_roll_stuff_point', vote_id, vote_type, point)
                await self.world.flush_owner(player)
            if set(rs.vote_pids).issubset(rs.choices.keys()):
                finish_now = True

        if finish_now and inst is not None and rs is not None:
            await self._settle_roll(inst, rs, timeout=False)

    def _instance_with_roll(self, vote_id):
        for inst in self.instances.values():
            if vote_id in inst.active_rolls:
                return inst
        return None

    @staticmethod
    def _write_roll_vote(state, vote_id, pid, entry, rs):
        if not isinstance(state.get('roll_votes'), dict):
            state['roll_votes'] = {}
        slot = state['roll_votes'].setdefault(vote_id, {
            'votes': {},
            'extra': {'stuff_no': rs.stuff_no, 'count': rs.count,
                      'boss_no': rs.boss_no, 'spaceno': rs.spaceno},
            'ts': int(rs.started_at if rs.started_at > 1e9 else time.time()),
            'vote_pids': list(rs.vote_pids),
            'vote_timeout': int(ROLL_TIMEOUT),
            'vote_weights': [],
        })
        slot['votes'][pid] = dict(entry)

    async def start_roll(self, inst, boss_no, stuff_no, count, eligible_pids, *, stuff_rid=0, timeout=ROLL_TIMEOUT):
        """Open a team roll session on a specific real table item. Public for tests."""
        vote_id = new_id()
        now = time.monotonic()
        vote_pids = [pid for pid in eligible_pids if self._online_player(inst, pid) is not None]
        schools = {}
        for pid in vote_pids:
            p = self._online_player(inst, pid)
            schools[pid] = p.actor.properties.snapshot_root('base', View.OWNER)['school']
        rs = RollSession(
            vote_id=vote_id, stuff_no=stuff_no, count=count, boss_no=boss_no,
            spaceno=inst.spaceno, stuff_rid=stuff_rid, vote_pids=vote_pids,
            schools=schools, started_at=now, timeout_at=now + timeout,
        )
        inst.active_rolls[vote_id] = rs
        ts = int(time.time())
        for pid in vote_pids:
            p = self._online_player(inst, pid)
            if p is None:
                continue
            try:
                async with p.lock:
                    def write(state, vid=vote_id, rs=rs, stamp=ts):
                        self._ensure_roots(state)
                        state['roll_votes'][vid] = {
                            'votes': {},
                            'extra': {'stuff_no': rs.stuff_no, 'count': rs.count,
                                      'boss_no': rs.boss_no, 'spaceno': rs.spaceno},
                            'ts': stamp, 'vote_pids': list(rs.vote_pids),
                            'vote_timeout': int(ROLL_TIMEOUT), 'vote_weights': [],
                        }
                        return b'dungeon_roll'
                    await self._mutate_locked(p, f'dungeon:roll:start:{vote_id.hex()}:{pid.hex()}', write)
                    async with movement_delivery(p.session):
                        await p.session.reply('rpc_start_roll_stuff', vote_id)
                        await self.world.flush_owner(p)
            except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                continue
        return rs

    async def _settle_roll(self, inst, rs, *, timeout=False):
        if rs.settled:
            return
        rs.settled = True
        inst.active_rolls.pop(rs.vote_id, None)
        for pid in rs.vote_pids:
            rs.choices.setdefault(pid, (ROLL_ABSTAIN, 0))
        winner_pid, winner_point = resolve_roll_winner(rs.choices)

        # Clear roll_votes and notify timeout if applicable (one player lock at a time).
        for pid in rs.vote_pids:
            p = self._online_player(inst, pid)
            if p is None:
                continue
            try:
                async with p.lock:
                    def clear(state, vid=rs.vote_id):
                        state.get('roll_votes', {}).pop(vid, None)
                        return b'dungeon_roll'
                    await self._mutate_locked(p, f'dungeon:roll:close:{rs.vote_id.hex()}:{pid.hex()}', clear)
                    async with movement_delivery(p.session):
                        if timeout:
                            await p.session.reply('rpc_roll_stuff_timeout', rs.vote_id)
                        await self.world.flush_owner(p)
            except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                continue

        # Winner receives the item (bag full -> mail fallback).
        if winner_pid:
            wp = self._online_player(inst, winner_pid)
            if wp is not None:
                await self._grant_with_mail(
                    wp, inst, rs.boss_no, {'stuffs': [[rs.stuff_no, rs.count]]},
                    increment=False, tag=f'roll_{rs.vote_id.hex()}')

        # Broadcast settlement result (imp_space.rpc_notify_vote_result expects flat list).
        for pid in rs.vote_pids:
            p = self._online_player(inst, pid)
            if p is None:
                continue
            try:
                async with p.lock:
                    async with movement_delivery(p.session):
                        await p.session.reply('rpc_notify_vote_result',
                                              [winner_pid, rs.vote_id, winner_point])
            except (ConnectionError, OSError, TimeoutError, MoveError):
                continue

    # -------------------------------------------------------- reward engine
    def _online_player(self, inst, pid):
        """Resolve by stable wire pid (survives reconnect where actor.guid changes)."""
        if inst is not None:
            guid = inst.member_guids.get(pid)
            if guid is not None:
                p = self.world.players.get(guid)
                if p is not None and p.session.state == 'IN_GAME' and p.session.entity.wire_id == pid:
                    return p
        for p in self.world.players.values():
            if (p.session.entity.wire_id == pid and p.session.state == 'IN_GAME'):
                if inst is not None:
                    inst.member_guids[pid] = p.actor.guid
                return p
        return None

    def notify_monster_dead(self, inst, actor):
        """Called by combat when a private monster's HP hits zero. Non-blocking."""
        if inst is None or inst.destroyed or actor.body.died is None:
            return
        flow = getattr(inst, 'flow', None)
        if flow is not None:
            flow.record_kill(self.world, inst, actor)
        if actor.template not in inst.boss_numbers:
            return
        self._schedule_coro(self._settle_boss_death(inst, actor))

    async def on_monster_killed(self, inst, actor, killer=None):
        """Explicit synchronous-awaited boss settlement (also used by tests/tools)."""
        if actor.body.died is None:
            actor.body.died = time.time()
        flow = getattr(inst, 'flow', None)
        if flow is not None:
            flow.record_kill(self.world, inst, actor)
        await self._settle_boss_death(inst, actor)
        if flow is not None:
            await self._advance_flow(inst)

    async def _settle_boss_death(self, inst, actor):
        number = actor.template
        if (inst.destroyed or number not in inst.boss_numbers or number in inst.settled_bosses
                or inst.boss_actors.get(number) is not actor or actor.body.died is None):
            return
        flow = getattr(inst, 'flow', None)
        if flow is not None:
            flow.record_kill(self.world, inst, actor)
            flow.on_boss_settled(inst, actor)
        boss_ai.reset(actor.body)
        inst.settled_bosses.add(number)
        inst.killed_bosses.append(number)
        inst.boss_in_combat = False
        boss_idx = inst.boss_numbers.index(number)
        inst.stage_index = max(inst.stage_index, boss_idx + 1)
        ind_rid = inst.boss_rewards_ind[boss_idx] if boss_idx < len(inst.boss_rewards_ind) else 0
        team_rid = inst.boss_rewards_team[boss_idx] if boss_idx < len(inst.boss_rewards_team) else 0
        tw = self.world.tw

        present = self._present_members(inst)
        eligible, full_list = [], []
        for pid in sorted(present, key=lambda k: inst.member_guids.get(k, 0)):
            p = self._online_player(inst, pid)
            if p is None:
                continue
            count = self._reward_count(p, number, inst.hard_level)
            if count >= inst.reward_limit:
                full_list.append((pid, p))
            else:
                eligible.append((pid, p))

        # 1) Limit-exhausted members: rpc_instance_boss_reward_full(boss_no), no rewards.
        for _, p in full_list:
            await self._send_rpc(p, 'rpc_instance_boss_reward_full', (number,))

        # 2) Personal reward (boss_bonus_individual) for eligible members.
        personal = self._reward_payload(ind_rid)
        for _, p in eligible:
            await self._grant_with_mail(p, inst, number, personal, increment=True, tag=f'drop_{number}')

        # 3) Team roll rewards (boss_bonus_team random_stuff_list).
        team_items = []
        if team_rid and team_rid in tw.rows.get('rewards', {}):
            trow = tw.get('rewards', team_rid)
            team_items = draw_team_items(tw, trow, random)
            team_items = [(no, cnt) for no, cnt in team_items if self._is_rollable(no)]
        if not team_items:
            for _, p in eligible:
                if team_rid:
                    await self._send_rpc(p, 'rpc_fuben_roll_empty', (number,))
        else:
            for index, (no, cnt) in enumerate(team_items):
                if not eligible:
                    break
                if len(eligible) == 1:
                    _, p = eligible[0]
                    await self._grant_with_mail(
                        p, inst, number, {'stuffs': [[no, cnt]]},
                        increment=False, tag=f'team_{number}_{index}')
                else:
                    # Start one RollSession per item (sequential or concurrent; per-item vote_id).
                    rs = await self.start_roll(inst, number, no, cnt, [pid for pid, _ in eligible],
                                               stuff_rid=team_rid)
                    if len(rs.vote_pids) < 2:
                        inst.active_rolls.pop(rs.vote_id, None)
                        if rs.vote_pids:
                            p = self._online_player(inst, rs.vote_pids[0])
                            if p is not None:
                                await self._grant_with_mail(
                                    p, inst, number, {'stuffs': [[rs.stuff_no, rs.count]]},
                                    increment=False, tag=f'roll_{rs.vote_id.hex()}')

        # Either the last boss or the OVER countdown may arrive first.
        if ((flow is None or flow.ready_for_clear())
                and all(b in inst.killed_bosses for b in inst.boss_numbers)):
            await self._finish_dungeon(inst)

    def _is_rollable(self, stuff_no):
        try:
            return mail.item_kind(self.world.tw, stuff_no) in ('equip', 'normal', 'diamond', 'task')
        except Exception:
            return False

    def _reward_payload(self, rid):
        tw = self.world.tw
        if not rid or rid not in tw.rows.get('rewards', {}):
            return {'stuffs': []}
        row = tw.get('rewards', rid)
        counts = {}
        for item in row.get('fixed_stuff') or ():
            no, count = item[0], item[1]
            if no and count > 0:
                counts[int(no)] = counts.get(int(no), 0) + int(count)
        for no, cnt in draw_pool(tw, row.get('random_stuff_list'), random).items():
            counts[no] = counts.get(no, 0) + cnt
        return {'stuffs': as_reward_pairs(counts)}

    def _reward_count(self, player, boss_no, hard_level, now=None):
        entry = self._member_drop_entry(player)
        return boss_reward_count(entry, boss_no, hard_level, time.time() if now is None else now)

    async def _grant_with_mail(self, player, inst, boss_no, reward, *, increment, tag):
        """Grant atomically into bag + bump num_map; fall back to mail on bag full."""
        hard_level = inst.hard_level
        stuffs = reward.get('stuffs') or []
        if not stuffs:
            if increment:
                await self._bump_drop_count(player, boss_no, hard_level)
            return False
        delivered = False
        if (self.world.players.get(player.actor.guid) is player
                and player.session.state == 'IN_GAME'):
            try:
                async with player.lock:
                    def mutate(state):
                        mail.apply_reward(self.world, state, reward)
                        if increment:
                            self._bump_num_map(state, boss_no, hard_level, time.time())
                        self._ensure_roots(state)
                        return b'dungeon_reward'
                    await self._mutate_locked(player, f'dungeon:drop:{boss_no}:{uuid4().hex}', mutate)
                    async with movement_delivery(player.session):
                        await self.world.flush_owner(player)
                    delivered = True
            except (FieldError, mail.MailError, ValueError, KeyError):
                delivered = False
            except (ConnectionError, OSError):
                delivered = False
        if delivered:
            return True
        # Full bag (or offline during commit): fallback to Wave 2B mail (never lose drops).
        if increment and player.actor.properties.entity_id is not None:
            await self._bump_drop_count(player, boss_no, hard_level)
        await self._send_dungeon_mail(player, inst, reward=reward, tag=tag)
        return False

    async def _bump_drop_count(self, player, boss_no, hard_level):
        if (self.world.players.get(player.actor.guid) is player
                and player.session.state == 'IN_GAME'):
            try:
                async with player.lock:
                    def mutate(state):
                        self._bump_num_map(state, boss_no, hard_level, time.time())
                        return b'dungeon_count'
                    await self._mutate_locked(player, f'dungeon:cnt:{boss_no}:{uuid4().hex}', mutate)
                    async with movement_delivery(player.session):
                        await self.world.flush_owner(player)
                return
            except (ConnectionError, OSError, ValueError):
                return

    async def _grant_first_clear(self, player, inst, reward):
        spaceno = inst.spaceno
        granted = False
        if (self.world.players.get(player.actor.guid) is player
                and player.session.state == 'IN_GAME'):
            try:
                async with player.lock:
                    def mutate(state):
                        mail.apply_reward(self.world, state, reward)
                        self._ensure_roots(state)
                        fin = state['instance_data']['finished_inst_no']
                        fin[spaceno] = fin.get(spaceno, 0) + 1
                        return b'dungeon_first'
                    await self._mutate_locked(player, f'dungeon:first:{inst.space_id.hex()}:{spaceno}', mutate)
                    async with movement_delivery(player.session):
                        await self.world.flush_owner(player)
                    granted = True
            except (FieldError, mail.MailError, ValueError, KeyError, ConnectionError, OSError):
                granted = False
        if not granted:
            # Full bag fallback: mail first-clear items and still record first clear once.
            await self._bump_finished_only(player, inst)
            if reward.get('stuffs'):
                await self._send_dungeon_mail(player, inst, reward=reward, tag='first_bonus')
        inst.rewarded_once.add(player.session.entity.wire_id)

    async def _bump_finished_only(self, player, inst):
        spaceno = inst.spaceno
        try:
            async with player.lock:
                def mutate(state):
                    self._ensure_roots(state)
                    fin = state['instance_data']['finished_inst_no']
                    fin[spaceno] = fin.get(spaceno, 0) + 1
                    return b'dungeon_first_mail'
                await self._mutate_locked(player, f'dungeon:firstcnt:{inst.space_id.hex()}:{spaceno}', mutate)
        except Exception:
            pass

    async def on_flow_over(self, inst):
        """The flow reached its OVER countdown. Require the real boss settlements too."""
        if inst is None or inst.destroyed:
            return
        if (inst.finish_at is None and inst.flow is not None and inst.flow.ready_for_clear()
                and set(inst.boss_numbers) <= inst.settled_bosses):
            await self._finish_dungeon(inst)

    async def yesu(self, session, *, choose=False, room=None):
        """imp_instance.py:140/144 (Bool, Dict), instance_service.py:139/191."""
        player = self.world.players.get(session.entity.guid)
        if player is None or player.session is not session:
            return
        async with player.lock:
            inst = self.instance_for_player(player)
            pid = session.entity.wire_id
            if (inst is None or inst.flow is None or pid not in inst.members_in_space
                    or session.state != 'IN_GAME' or player.pending or player.combat.dead
                    or self.world.players.get(player.actor.guid) is not player):
                return
            flow = inst.flow
            if 1 not in flow.gameplay_open or 1 in flow.gameplay_done:
                return
            if choose:
                ok = flow.select_room(self.world, inst, pid, room, time.monotonic())
                name = 'rpc_space_wanfa_yesu_enter_house_back'
            else:
                ok = True
                name = 'rpc_space_wanfa_yesu_get_house_status_back'
            async with movement_delivery(session):
                await session.reply(name, ok, flow.room_status())

    async def _advance_flow(self, inst, now_mono=None, now_wall=None):
        flow = getattr(inst, 'flow', None)
        if flow is None or inst.destroyed:
            return
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_wall = time.time() if now_wall is None else now_wall
        present = self._present_members(inst)
        await flow.tick(inst, self, now_mono, now_wall, present)
        await self._refresh_bot_leaders(inst)

    async def _refresh_bot_leaders(self, inst):
        try:
            from hjyy.entities.avatar_members import imp_bot_leader
            await imp_bot_leader.refresh(self, inst)
        except Exception:
            pass

    async def _finish_dungeon(self, inst):
        if inst.finish_at is not None or inst.destroyed:
            return
        guide = self.world.tw.get('instance_guide', inst.spaceno)
        countdown = guide.get('reward_finish_count_down') or 120
        if inst.finish_at is None:
            inst.finish_at = time.monotonic() + countdown
        present = self._present_members(inst)
        for pid in list(present):
            p = self._online_player(inst, pid)
            if p is None:
                continue
            fin = self._member_finished(p)
            already_first = fin.get(inst.spaceno, 0) > 0 or pid in inst.rewarded_once
            if not already_first and inst.one_time_bonus:
                await self._grant_first_clear(p, inst, self._reward_payload(inst.one_time_bonus))
            else:
                inst.rewarded_once.add(pid)
            # Clear commemorative mail + right-bottom congratulation dialog.
            await self._send_dungeon_mail(p, inst, reward=None, tag='clear')
            await self._send_rpc(p, 'rpc_instance_get_email_reward', (inst.spaceno,))

    async def _send_dungeon_mail(self, player, inst, *, reward, tag):
        tpl = self.world.tw.rows.get('fuben_emails', {}).get(1)
        guide = self.world.tw.get('instance_guide', inst.spaceno)
        if tpl is None:
            tpl = {'title': '系统邮件', 'content': '{instance}', 'sender': '系统管理员',
                   'sender_npc': 8007, 'remind_day': 30}
        try:
            content = str(tpl['content']).format(
                instance=guide.get('instance_name', ''), level=guide.get('level_limit', 0))
        except (KeyError, IndexError):
            content = str(tpl.get('content', ''))
        try:
            # Must go through mail.mail_service.send_mail (Wave 2B facade, patchable in tests).
            await mail.mail_service.send_mail(
                self.world.app, player.session.char.id,
                etype=mail.SYS_EMAIL, title=tpl['title'], content=content,
                sender=tpl['sender'], sender_npc=tpl.get('sender_npc', 0),
                template_no=tpl.get('id', 1), reward=reward,
                expire_days=tpl.get('remind_day', 30), source='dungeon',
                idempotency_key=f'dungeon:{inst.space_id.hex()}:{player.session.char.id.hex()}:{tag}')
        except Exception as exc:
            if hasattr(self.world.app, 'gaps'):
                self.world.app.gaps.error(exc)

    async def _send_rpc(self, player, rpc_name, args):
        if (player.session.state != 'IN_GAME'
                or self.world.players.get(player.actor.guid) is not player):
            return
        try:
            if player.lock.locked():
                async with movement_delivery(player.session):
                    await player.session.reply(rpc_name, *args)
            else:
                async with player.lock:
                    async with movement_delivery(player.session):
                        await player.session.reply(rpc_name, *args)
        except (ConnectionError, OSError, TimeoutError, MoveError):
            pass

    # --------------------------------------------------------- teammate info
    async def teammate_boss_reward_num(self, session):
        world = self.world
        player = world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return
        async with player.lock:
            inst = self.instance_for_player(player)
            pid = session.entity.wire_id
            members = list(inst.members.keys()) if inst is not None else [pid]
            boss_reward = {}
            for member_pid in members:
                target = self._online_player(inst, member_pid) if inst is not None else player
                if target is None:
                    continue
                num_map = self._member_drop_entry(target).get('num_map', {})
                boss_reward[world.app.codec.text(member_pid)] = {str(k): v for k, v in num_map.items() if k > 0}
            data = {'spaceno': inst.spaceno if inst is not None else 0, 'boss_reward': boss_reward}
            async with movement_delivery(session):
                await session.reply('rpc_instance_team_reward_mode_notify', 'reward_num', 0, data)

    # ------------------------------------------------------------- loop/tick
    def ensure_loop(self):
        task = self._loop_task
        if self._closed or (task is not None and not task.done()):
            return
        self._loop_task = asyncio.create_task(self._loop(), name='dungeon-manager-loop')

    async def _loop(self):
        try:
            while True:
                await asyncio.sleep(LOOP_INTERVAL)
                if getattr(self.world.app, '_stopping', None) is not None and self.world.app._stopping.is_set():
                    return
                if (not self.instances and not self.pending_votes
                        and not getattr(self.world, 'players', {})):
                    return
                await self.tick(time.monotonic(), time.time())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if hasattr(self.world.app, 'gaps'):
                self.world.app.gaps.error(exc)

    def _schedule_coro(self, coro):
        if self._closed:
            coro.close()
            return
        task = asyncio.create_task(coro, name='dungeon-job')
        self._jobs.add(task)
        task.add_done_callback(self._job_done)

    def _job_done(self, task):
        self._jobs.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None and not isinstance(exc, (ConnectionError, OSError)):
                self.world.app.gaps.error(exc)

    async def shutdown(self):
        """Stop accepting work before cancelling jobs, including their cleanup."""
        self._closed = True
        tasks = set(self._jobs)
        if self._loop_task is not None:
            tasks.add(self._loop_task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._loop_task = None

    async def tick(self, now_mono=None, now_wall=None):
        """Advance votes, rolls, wipe resets and instance lifecycle timers."""
        now_mono = time.monotonic() if now_mono is None else now_mono
        now_wall = time.time() if now_wall is None else now_wall

        # Entry vote timeouts.
        expired = [vid for vid, v in self.pending_votes.items() if now_mono >= v.deadline and not v.deciding]
        for vid in expired:
            vote = self.pending_votes.get(vid)
            if vote is None:
                continue
            vote.deciding = True
            await self._expire_vote(vote)

        for inst in list(self.instances.values()):
            if inst.destroyed:
                continue
            # Roll timeouts.
            for vid, rs in list(inst.active_rolls.items()):
                if not rs.settled and now_mono >= rs.timeout_at:
                    await self._settle_roll(inst, rs, timeout=True)
            # Instance duration expiry.
            if now_wall >= inst.expires_at and not inst.active_rolls:
                await self._destroy_instance(inst, notify=True)
                continue

            # Combat timestamps deaths in wall time. Keep bosses for encounter tracking.
            for actor in inst.monsters.values():
                body = actor.body
                if (body.died is not None and not body.resolving and not body.retired
                        and actor.template not in inst.boss_numbers
                        and now_wall >= body.died + body.point.corpse_time):
                    body.retired = True

            present = self._present_members(inst)
            for pid in list(inst.members):
                inst.member_online[pid] = self._online_player(inst, pid) is not None

            await self._track_boss_and_wipe(inst, present)
            if not inst.wipe_in_progress:
                await boss_ai.tick(self.world, inst, now_wall)
            flow = getattr(inst, 'flow', None)
            if flow is not None:
                await flow.tick(inst, self, now_mono, now_wall, present)
                await self._refresh_bot_leaders(inst)

            # Finish countdown cleanup.
            if inst.finish_at is not None and now_mono >= inst.finish_at and not inst.active_rolls:
                for pid in list(present):
                    p = self._online_player(inst, pid)
                    if p is not None:
                        try:
                            async with p.lock:
                                await self._leave_instance_locked(p, inst, reason='dungeon_finish_exit')
                        except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                            pass
                await self._destroy_instance(inst, notify=True)
                continue

            # Empty instance grace recycle.
            if not present:
                if inst.empty_since is None:
                    inst.empty_since = now_mono
                elif now_mono - inst.empty_since >= EMPTY_GRACE_SECONDS and not inst.active_rolls:
                    await self._destroy_instance(inst, notify=True)
            else:
                inst.empty_since = None

    async def _expire_vote(self, vote):
        self.pending_votes.pop(vote.vote_id, None)
        for m in vote.members:
            if self._player_votes.get(m.session.entity.wire_id) == vote.vote_id:
                self._player_votes.pop(m.session.entity.wire_id, None)
        for m in vote.members:
            await self._close_vote_for(vote, m)
        for m in vote.members:
            p = self.world.players.get(m.actor.guid)
            if p is not None and p.session.state == 'IN_GAME':
                try:
                    async with p.lock:
                        await self._fail(p.session, vote.spaceno, ERR_ENTER_SPACE_OF_VOTE_TIMEOUT)
                except (ConnectionError, OSError, TimeoutError, MoveError):
                    pass

    def _present_members(self, inst):
        present = set()
        for pid in inst.members:
            if pid in inst.departed or not inst.member_online.get(pid, True):
                continue
            p = self._online_player(inst, pid)
            if p is None or p.pending or p.actor.body.spaceno != inst.spaceno:
                continue
            present.add(pid)
        inst.members_in_space = set(present)
        return present

    async def _track_boss_and_wipe(self, inst, present):
        alive_bosses = []
        in_combat = False
        for no, actor in inst.boss_actors.items():
            # Do not let the polling fallback settle a kill before combat finishes.
            if actor.body.resolving and actor.body.died is not None:
                continue
            if no in inst.killed_bosses or actor.body.died is not None:
                # Catch direct HP=0 kills not yet settled via combat callbacks.
                if actor.body.died is None and actor.body.attrs['HP'] <= 0:
                    actor.body.died = time.time()
                if actor.body.died is not None and no not in inst.settled_bosses:
                    await self._settle_boss_death(inst, actor)
                continue
            if actor.body.attrs['HP'] <= 0:
                actor.body.died = time.time()
                if no not in inst.settled_bosses:
                    await self._settle_boss_death(inst, actor)
                continue
            alive_bosses.append(actor)
            if actor.body.hate or actor.body.target:
                in_combat = True
            stage = boss_ai.stage_announcement(self.world.tw, actor)
            if stage:
                for pid in present:
                    player = self._online_player(inst, pid)
                    if player is not None:
                        await self._send_rpc(player, 'rpc_boss_stage_changed',
                                             (no, False, stage))
        inst.boss_in_combat = bool(in_combat and alive_bosses)

        if inst.wipe_in_progress or not present or not alive_bosses:
            return
        players = [p for pid in present if (p := self._online_player(inst, pid)) is not None]
        if players and all(p.combat.dead for p in players):
            inst.wipe_in_progress = True
            self._schedule_coro(self._reset_wipe(inst))

    async def _reset_wipe(self, inst):
        """Reset surviving bosses to full HP and revive all members at entrance/save point."""
        try:
            xyz, yaw = self._wipe_spawn_point(inst)
            for actor in inst.monsters.values():
                body = actor.body
                if body.died is not None:
                    continue
                body.attrs['HP'] = body.attrs['HP_MAX']
                body.hate.clear()
                body.taunt_by, body.taunt_until = None, 0.0
                body.target = b''
                body.returning = False
                body.position = body.point.location.position
                body.yaw = body.point.location.yaw
                body.effects.clear()
                body.next_attack = 0
                boss_ai.reset(body)
                body.publish(actor)
            inst.boss_in_combat = False

            pids = list(inst.members.keys())
            for pid in pids:
                p = self._online_player(inst, pid)
                if p is None or p.session.state != 'IN_GAME':
                    continue
                try:
                    async with p.lock:
                        if not p.combat.dead:
                            continue
                        await self._revive_at_point_locked(p, xyz, yaw)
                        inst.departed.discard(p.session.entity.wire_id)
                        inst.members_in_space.add(p.session.entity.wire_id)
                except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                    continue
        finally:
            inst.wipe_in_progress = False

    def _wipe_spawn_point(self, inst):
        # Prefer latest save_point if unlocked for the instance members, else entrance.
        if inst.members:
            first_pid = next(iter(inst.members))
            p = self._online_player(inst, first_pid)
            if p is not None:
                try:
                    sp = p.actor.properties.snapshot_root('instance_data', View.OWNER).get('save_points', {})
                    if sp:
                        entry = sp[sorted(sp)[-1]]
                        if entry.get('pos') and entry['pos'] != [0.0, 0.0, 0.0]:
                            return tuple(float(v) for v in entry['pos']), float(entry.get('yaw', inst.orientation))
                except Exception:
                    pass
        return inst.entrance, inst.orientation

    async def _revive_at_point_locked(self, player, xyz, yaw):
        """Caller holds player.lock. Also used by tests/GM to revive at entrance."""
        world, actor = self.world, player.actor
        scene_no = actor.body.spaceno
        world.visits.limits_for(scene_no).destination(xyz, yaw)
        effects = player.combat.effects.copy()
        buffs.apply(effects, world.tw, 11, time.time(), scene_no, duration=5)

        def restore(state):
            attr = state['attr']
            attr['HP'] = attr['HP_MAX']
            if 'MP' in attr and 'MP_MAX' in attr:
                attr['MP'] = attr['MP_MAX']
            state['base']['dead_client_info'] = {}
            self._ensure_roots(state)
            inst_data = state['instance_data']
            inst_data['deaths'] = inst_data.get('deaths', 0) + 1

        receipt = await player.combat.commit(world, player, effects=effects, battle=False,
                                            target=b'', edit=restore)
        player.combat.dead = False
        stamp = time.monotonic()
        actor.body.position, actor.body.yaw = tuple(float(v) for v in xyz), float(yaw)
        actor.stop_run(stamp, landing=True)
        if player.travel:
            player.travel.relocate(stamp)
        player.arrival_deadline = 0.0
        player.return_unconfirmed = False
        actor.sync(sync_event('Revive'), dict(pos=list(xyz), yaw=float(yaw)))
        async with movement_delivery(player.session):
            await world.flush_owner(player)
        await world.app.db.delivered(receipt)

    # ------------------------------------------------------ leave/offline hooks
    def on_player_offline(self, player):
        pid = player.session.entity.wire_id
        vote_id = self._player_votes.pop(pid, None)
        if vote_id and vote_id in self.pending_votes:
            vote = self.pending_votes[vote_id]
            if not vote.deciding:
                vote.deciding = True
                self._schedule_coro(self._cancel_entry_vote(vote, ERR_ENTER_SPACE_ONE_MEMBER_NOT_IN_WORLD))
        for inst in self.instances.values():
            if pid in inst.members and not inst.destroyed:
                inst.member_online[pid] = False
                inst.members_in_space.discard(pid)
        try:
            from hjyy.entities.avatar_members import imp_bot_leader
            imp_bot_leader.on_player_offline(self.world, player)
        except Exception:
            pass

    async def _cancel_entry_vote(self, vote, code):
        self.pending_votes.pop(vote.vote_id, None)
        for m in vote.members:
            if self._player_votes.get(m.session.entity.wire_id) == vote.vote_id:
                self._player_votes.pop(m.session.entity.wire_id, None)
        for m in vote.members:
            await self._close_vote_for(vote, m)
            p = self.world.players.get(m.actor.guid)
            if p is not None and p.session.state == 'IN_GAME' and code:
                async with p.lock:
                    await self._fail(p.session, vote.spaceno, code)

    async def _destroy_instance(self, inst, *, notify=False):
        if inst.destroyed:
            return
        inst.destroyed = True
        self.instances.pop(inst.space_id, None)
        if inst.team_id is not None and self.by_team.get(inst.team_id.hex()) == inst.space_id:
            self.by_team.pop(inst.team_id.hex(), None)
        for pid in list(inst.members.keys()):
            p = self._online_player(inst, pid)
            if p is None:
                continue
            try:
                async with p.lock:
                    if p.actor.body.spaceno == inst.spaceno:
                        await self._leave_instance_locked(p, inst, reason='dungeon_destroy')
                    if notify:
                        async with movement_delivery(p.session):
                            await p.session.reply('rpc_one_team_dungeon_destroy')
            except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                continue
        try:
            from hjyy.entities.avatar_members import imp_bot_leader
            await imp_bot_leader.stop_for_instance(self.world, inst, reason='dungeon_destroy')
        except Exception:
            pass
        for actor in inst.boss_actors.values():
            boss_ai.reset(actor.body)
        inst.monsters.clear()
        inst.by_serial.clear()
        inst.boss_actors.clear()
        inst.active_rolls.clear()

    # --------------------------------------------------------------- AOI hooks
    def candidates_for(self, player):
        inst = self.instance_for_player(player)
        if inst is None or inst.destroyed:
            return None
        result = {actor.guid: actor for actor in inst.monsters.values() if not actor.body.retired}
        for other in self.world.players.values():
            if (other is not player and not other.pending
                    and other.actor.body.spaceno == inst.spaceno
                    and other.session.entity.wire_id in inst.members
                    and other.session.entity.wire_id not in inst.departed
                    and other.session.entity.wire_id in inst.members_in_space):
                result[other.actor.guid] = other.actor
        return result

    def private_monster_pool(self, inst):
        return list(inst.monsters.values())
