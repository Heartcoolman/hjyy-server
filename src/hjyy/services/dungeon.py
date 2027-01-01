"""TW formal five/ten-person dungeons through level 129 (server-only draft).

Client/archive evidence (TW 63.1.1.79):
- `scene_info[2040/2041/2050]`: space_type=1, team_min_num=1, is_confirm_needed=1,
  level_min=40/50/60, weekly_times=2/1/2, monster_level_min_max, entrance/orientation,
  out_space_no=5, duration=7200, boss_jinzhi_fuhuo=3 (no in-place revive during boss fight).
- `instance_guide` (level_limit, member_limit, hard_level,
  reward_finish_count_down 120s, reward_loop_lenth, instance_name) and `fuben_rewards`
  (boss_no, boss_bonus_individual, boss_bonus_team, one_time_bonus).
- `fuben_confirm_data[1]` queren_zhuangtai_chixu_shijian=60 -> entry vote window.
- `instance_guide` level_limit <= 129, member_limit 5/10, instance_name
  excludes 修习一. scene_info.need_team_type 1 identifies the ten-slot raids.
  The live team.members order/leader_id remains authoritative for both squads.
- `play_index[37].instance_no` includes the 15 difficulties. fuben_shop_manager
  _check_fuben_condition:319 reads finished_inst_no[space] as an epoch timestamp.
  SERVER_DRAFT_POLICY: use all_boss_id for counters on new difficulties since
  several scenes share identical monster ids. Keep existing Wave 3 counters.
- common/reward_pack/reward_pack.py: random_stuff_list draws one entry per
  weighted pool. Keep encoded bound IDs, aggregate equal stacks, apply fixed
  and level-range extra items. SERVER_DRAFT_POLICY: no server-step, auction,
  premium or time-limited promotion inferred from ancillary reward metadata.
  fuben_rewards[2084].boss_jingpai_rate_mode references auction rows (139).
  No evidence that fuben_reward_rate_with_avatar_num alters ordinary rolls.
- common/property_define/avatar/space.py FubenTimes:76,165,214,346-360:
  scene_info.daily_times/weekly_times determine the period. Completion shares
  counters across zongshi_type=1, hard_level in (2, 3), subject to level_min.
  No formal Lv1-129 entry uses reward_times_reserve. No assist award inferred.
  refresh_config[1].default_refresh_time=(5,0,0). SERVER_DRAFT_POLICY:
  use day_play's Taiwan clock and week boundary for the drop counters too.
- task_service.py:1632-1651 distinguishes temporarily leaving (apply_quit_space)
  from simultaneously leaving the team (apply_exit_from_team_dungeon).
- `fuben_emails[1]` (title, content {instance}{level}, sender, sender_npc,
  remind_day). Queue a bag-full fallback or commemorative letter inside the
  same SQLite commit as the counter and clear stamp. An offline roll winner
  uses the idempotent mail facade, with no online properties to mutate.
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
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import math
import random
import sqlite3
import time
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.storage.guild import atomic
from hjyy.sync.live import FieldError, default_instance_data
from hjyy.sync.schema import View
from . import battle_effects as buffs, day_play, level_cap, mail, p10_fuben_shop
from .team_contract import Event
from .battle_math import monster_attrs
from . import boss_ai
from . import dungeon_flow
from .dungeon_actors import SceneActors
from .monsters import MonsterPoint, Stationary, _attack, expire_corpses, instances_visible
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
ERR_ENTER_SPACE_TEAM_TYPE_ERROR_XIAODUI = 109390
ERR_ENTER_SPACE_TEAM_TYPE_ERROR_TUAN = 104011
ERR_ENTER_SPACE_MAP_NOT_DOWNLOAD = 108700

VOTE_AGREE = 'a'
VOTE_REJECT = 'r'
ROLL_NEED = 'n'
ROLL_GREED = 'g'
ROLL_ABSTAIN = 'b'
ROLL_ORDER = {ROLL_NEED: 3, ROLL_GREED: 2, ROLL_ABSTAIN: 1}

ROLL_TIMEOUT = 30.0
EMPTY_GRACE_SECONDS = 30.0
LOOP_INTERVAL = 0.1
# Independent acceptance manifest for this archive. Admission and gameplay
# use the loaded tables, not this list. The old counter keys remain readable
# to avoid resetting weekly limits on existing characters.
SUPPORTED_SPACENOS = frozenset({2040, 2041, 2042, 2050, 2060, 2070, 2081, 2082,
                                2084, 2085, 2090, 2091, 2092, 2126, 2127})
_MONSTER_KEYED_SAVES = frozenset({2040, 2041, 2050})


def formal_scenes(tw):
    """The level-capped clients' play index plus matching guide and map data."""
    from .tw_data import generation_index

    def build():
        rows = tw.rows
        eligible = set()
        for scene in rows.get('play_index', {}).get(37, {}).get('instance_no', ()):
            guide = rows.get('instance_guide', {}).get(scene, {})
            info = rows.get('scene_info', {}).get(scene, {})
            reward = rows.get('fuben_rewards', {}).get(scene, {})
            slots = guide.get('member_limit')
            if (slots in (5, 10) and guide.get('level_limit', math.inf) <= level_cap.HARD_CAP
                    and '修习一' not in guide.get('instance_name', '')
                    and info.get('space_type') == 1 and info.get('need_team_type', 0) == int(slots == 10)
                    and reward.get('boss_no')
                    and len(reward['boss_no']) == len(guide.get('all_boss_id', ()))
                    and all(rows.get(f'spaces.s{scene}.{k}') for k in ('monster', 'event', 'quest'))):
                eligible.add(scene)
        return frozenset(eligible)

    return generation_index(tw, 'dungeon.formal_scenes', None, build)


def is_child_scene(tw, number):
    """A night room is part of a dungeon but never a public entry point."""
    if type(number) is not int or tw is None:
        return False
    scenes = tw.rows.get('scene_info', {})
    parent = scenes.get(number, {}).get('main_scene')
    return (parent in formal_scenes(tw)
            and number in scenes.get(parent, {}).get('child_ins_no', ()))


def boss_plan(boss_no, tw=None):
    return boss_ai._plan(boss_no, tw)


def boss_fields(skill_id, tw=None):
    """Damage rows only. A creator in a clip can own several equal children."""
    tw = tw or boss_ai._default_tables()
    return boss_ai.boss_catalog(tw).damage_fields.get(skill_id, ())


def verified_boss_hit(tw, skill, point):
    """Only the original immutable TW rows may exceed the generic 1.0 cap.

    formula_monster nodes 218/236/237/902 multiply HIT_DAMAGE_PCT by
    SKILL_DAMAGE_PCT directly. E.g. 10510501 uses 4.0, not four percent.
    These reviewed offensive points all have atk_type=SKILL_TYPE=1.
    """
    no = skill.get('id')
    hit = point.get('hit_point')
    if (field := point.get('field')) is not None:
        # MFHitInfo:402–409 returns the table ratio without a 1.0 cap.
        # formula_monster:458,459,902 multiplies that by IS_MFSKILL.
        # Authenticate both immutable rows before accepting a heavy pulse.
        return (type(no) is int and no in boss_ai.boss_catalog(tw).skills
                and isinstance(field, Mapping) and type(field.get('id')) is str
                and tw.rows['skill'].get(f'{no}_1') is skill
                and tw.rows['magic_fields'].get(field.get('id')) is field
                and field.get('use_skill_num') == no == point.get('skill_id')
                and field.get('no') in boss_fields(no, tw)
                and field.get('id') == point.get('sid')
                and not field.get('use_skill_num_per_grow')
                and field.get('use_skill_num_per') == point.get('damage_pct', 0) > 1)
    if type(no) is not int or no not in boss_ai.boss_catalog(tw).skills or type(hit) is not int:
        return False
    sid = f'{no}_1_{hit}'
    return (tw.rows['skill'].get(f'{no}_1') is skill
            and tw.rows['hit_points'].get(sid) is point
            and point.get('sid') == sid and point.get('skill_id') == no
            and skill.get('atk_type') == skill.get('SKILL_TYPE') == 1
            and skill.get('type') in (1, 2, 3, 4)
            and point.get('damage_pct', 0) > 1)


def clamp_monster_level(avg_level, bounds):
    lo, hi = bounds
    return int(min(max(avg_level, lo), hi))


def can_need_item(tw, stuff_no, school):
    """dungeon_rolling_reward.py:35,460 checks base.school, never old_school.

    Bound moulds use stuff_items.school_require tuples on the underlying
    item; the button uses the first entry. Equipment uses an integer.
    """
    number, _ = day_play.split_bound(stuff_no, tw)
    item = tw.rows['equips'].get(number) or tw.rows['stuff_items'].get(number)
    if item is None:
        return False
    required = item.get('school_require')
    if isinstance(required, tuple):
        required = required[0] if required else None
    return required is None or required == school


def _reset_boundary(now):
    local = datetime.fromtimestamp(now, day_play.TZ)
    base = local.replace(hour=5, minute=0, second=0, microsecond=0)
    return base if local >= base else base - timedelta(days=1)


def daily_reset_ts(now):
    return int(_reset_boundary(now).timestamp())


def weekly_reset_ts(now):
    base = _reset_boundary(now)
    return int((base - timedelta(days=base.weekday())).timestamp())


def period_kind(tw, scene):
    return 0 if tw.get('scene_info', scene).get('daily_times') else 1


def period_start(kind, now):
    return daily_reset_ts(now) if kind == 0 else weekly_reset_ts(now)


def period_limit(scene):
    return scene.get('daily_times') or scene['weekly_times']


def _past_counter(key, start):
    # Server-only num_map uses signed int64 keys. Pack calendar day and
    # 32-bit boss key outside both the legacy stamps and kill reward groups.
    return -(datetime.fromtimestamp(start, day_play.TZ).toordinal() << 32 | key)


def boss_reward_count(entry, boss_no, kind, now):
    """Read the exact kill period, normalizing legacy intra-week timestamps."""
    key = int(boss_no)
    num_map = entry.get('num_map') or {}
    start = period_start(kind, now)
    latest = period_start(kind, num_map.get(-key, 0))
    if latest > start:
        return num_map.get(_past_counter(key, start), 0)
    return num_map.get(key, 0) if latest == start else 0


def counter_key(tw, scene, boss):
    if scene in _MONSTER_KEYED_SAVES:
        return boss
    index = tw.get('fuben_rewards', scene)['boss_no'].index(boss)
    return tw.get('instance_guide', scene)['all_boss_id'][index]


def _counts(tw, entry, scene, now):
    kind = period_kind(tw, scene)
    return {boss: boss_reward_count(entry, counter_key(tw, scene, boss), kind, now)
            for boss in tw.get('fuben_rewards', scene)['boss_no']}


def fuben_times(tw, entry, now):
    """Owner projection. Only client boss ids and counters, never storage keys."""
    result = {}
    if not entry.get('num_map'):
        return result
    for scene in sorted(formal_scenes(tw)):
        counts = _counts(tw, entry, scene, now)
        if not any(counts.values()):
            continue
        rewards = tw.get('fuben_rewards', scene)
        counts['fuben_times'] = min(counts.values())
        if assist := rewards.get('assist_times'):
            counts['zhuzhan_times'] = {n: 0 for n, limit in zip(rewards['boss_no'], assist) if limit != -1}
        result[scene] = counts
    return result


def _shared_zongshi(tw, scene):
    guide = tw.get('instance_guide', scene)
    return guide.get('zongshi_type') == 1 and guide.get('hard_level') in (2, 3)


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
    """Do not flatten independent pools or discard fixed team items."""
    counts = draw_pool(tw, row.get('random_stuff_list'), rng)
    for number, low, *high in row.get('fixed_stuff', ()):
        count = rng.randint(low, high[0]) if high and high[0] != low else low
        if number and count:
            counts[number] = counts.get(number, 0) + count
    return list(counts.items())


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
    if 'reservation_range' not in tpl:
        # SERVER_DRAFT_POLICY: 2127 has no reservation rows. Keep its own
        # sight leash on this spawn, never mutate the shared monster table.
        tpl = dict(tpl, reservation_range=tpl.get('release_range') or tpl['sight_range'])
    proto = tw.get('proto_monsters', tpl['prototype_id'])
    innate = tuple(tw.get('buffs', f'{n}_1') for n in tpl.get('birth_buff', ()))
    return MonsterPoint(scene_no, serial, number, Stationary(xyz, yaw), tpl,
                        monster_attrs(tw, tpl), innate,
                        boss_ai.engage_attack(tw, number) or _attack(tw, proto, tpl),
                        proto.get('death_remain_time', 8), None, watch=True,
                        residence=serial if placement is None else None)


def _summon_position(inst, mob, point, target, index):
    """combat_consts.CSW_CENTER_OWNER/TARGET/TARGET_MUL = 1/2/3.

    SERVER_DRAFT_POLICY: choose the aggro target for multiple-target centres,
    use an evenly spaced ring within the declared distances. Never invent a
    coordinate outside the bossArea polygon for inside_airwall summons.
    """
    body = mob.body
    reference = target.actor.body if point.get('csw_center') in (2, 3) else body
    center = point.get('csw_position_center', reference.position)
    x, y, z = center
    if point.get('csw_boss_y'):
        y = body.position[1]
    offsets = point.get('csw_offset')
    if offsets:
        dx, dy, dz = offsets[index % len(offsets)]
        c, s = math.cos(body.yaw), math.sin(body.yaw)
        return x + dx * c + dz * s, y + dy, z + dz * c - dx * s
    radius = point.get('leixing2_param', 0)
    if point.get('leixing1_param'):
        low, high = point['leixing1_param']
        radius = (low + high) / 2
    yaw = body.yaw + index * math.tau / point['csw_number']
    return x + radius * math.cos(yaw), y, z + radius * math.sin(yaw)


def summon_boss_wave(world, inst, mob, point, aggro):
    """hit_points.csw_* and common/consts/combat_consts.CSW_TYPE_MONSTER=1.

    SERVER_DRAFT_POLICY: at most one living wave per summon cue. Ghosts,
    markers, absent types and danren (solo-only) variants are not monsters
    for this team encounter. Dynamic actors cannot satisfy static quest IDs.
    """
    if (inst is None or inst.destroyed or inst.flow is None
            or inst.boss_actors.get(mob.template) is not mob or mob.body.retired
            or mob.body.died is not None or point.get('csw_type') != 1
            or not point.get('csw_number') or point.get('csw_no') in inst.boss_numbers):
        return ()
    number = point['csw_no']
    template = world.tw.rows['monsters'].get(number)
    if template is None or template.get('ai_SM', '').startswith('danren_'):
        return ()
    key = mob.guid, point['hit_point']
    previous = inst.summons.get(key, ())
    if any(actor.body.died is None and not actor.body.retired for actor in previous):
        return ()
    _retire_wave(inst, key)
    wave = []
    for index in range(point['csw_number']):
        xyz = _summon_position(inst, mob, point, aggro, index)
        if point.get('inside_airwall') and not boss_ai.in_boss_area(world.tw, inst.spaceno, mob.template, xyz):
            xyz = mob.body.position
            if not boss_ai.in_boss_area(world.tw, inst.spaceno, mob.template, xyz):
                continue
        serial = max((*inst.flow.monsters, *inst.by_serial, inst.last_summon_serial)) + 1
        inst.last_summon_serial = serial
        actor = dungeon_point(world.tw, inst.spaceno, serial, number, inst.flow.monster_level,
                              placement={'position': tuple(xyz), 'orientation': mob.body.yaw}).create(world.app)
        if actor.body.point.attack:
            actor.body.hate[aggro.actor.guid] = 0
            actor.body.last_step = time.time()
        wave.append(actor)
    if wave:
        inst.summons[key] = tuple(wave)
        inst.monsters.update((actor.guid, actor) for actor in wave)
    return tuple(wave)


def _retire_wave(inst, key):
    for actor in inst.summons.pop(key, ()):
        actor.body.retired = True
        inst.monsters.pop(actor.guid, None)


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
    notified: set = field(default_factory=set)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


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
    timeout: int = int(ROLL_TIMEOUT)
    recipients: dict = field(default_factory=dict)
    via_mail: bool = False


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
    slots: tuple = ()
    leader_pid: bytes = b''
    arrivals: set = field(default_factory=set)
    saved: dict = field(default_factory=dict)
    settling: set = field(default_factory=set)
    # Keep the draw stable if a player transaction must be retried.
    payouts: dict = field(default_factory=dict)
    opening_rolls: dict = field(default_factory=dict)
    pending_personal: dict = field(default_factory=dict)
    pending_since: dict = field(default_factory=dict)
    clear_pending: set = field(default_factory=set)
    clear_time: int = 0
    summons: dict = field(default_factory=dict)
    last_summon_serial: int = 0
    b1_encounters: dict = field(default_factory=dict)
    objects: SceneActors = field(default_factory=SceneActors)

    @property
    def can_return(self):
        """The reward countdown is already a clear, even before delayed OVER."""
        return (not self.destroyed and self.finish_at is None and self.flow is not None
                and not self.flow.ended and self.expires_at > time.time())


class DungeonManager:
    def __init__(self, world):
        self.world = world
        self.instances = {}            # wire space_id(bytes) -> DungeonInstance
        self.by_team = {}              # team_id.hex() -> wire space_id(bytes)
        self.pending_votes = {}        # vote_id(bytes) -> EntryVote
        self._player_votes = {}        # (pid, difficulty) -> vote_id
        self._entering = set()         # team IDs mid-transfer
        self._loop_task = None
        self._jobs = set()
        self._closed = False

    # ------------------------------------------------------------------ helpers
    def supported(self, spaceno):
        return (type(spaceno) is int and self.world is not None
                and spaceno in formal_scenes(self.world.tw))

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
        return self.instance_for_player_scene(player) if player is not None else None

    def _in_copy(self, inst, player):
        raw = getattr(player, 'space_id', None)
        if getattr(inst, 'flow', None) is not None and not raw:
            return False
        if raw and self.world.app.codec.wire(raw) != inst.space_id:
            return False
        scene = player.actor.body.spaceno
        if scene == inst.spaceno:
            return True
        return bool(raw and inst.flow and is_child_scene(self.world.tw, scene)
                    and inst.flow.room_scene(player.session.entity.wire_id) == scene)

    def instance_for_player_scene(self, player):
        scene_no = player.actor.body.spaceno
        if not self.supported(scene_no) and not is_child_scene(self.world.tw, scene_no):
            return None
        pid = player.session.entity.wire_id
        for inst in self.instances.values():
            if inst.destroyed or not self._in_copy(inst, player):
                continue
            if pid in inst.members and pid not in getattr(inst, 'departed', ()):
                return inst
        return None

    def instance_for_pid(self, pid):
        for inst in self.instances.values():
            if not inst.destroyed and pid in inst.members and pid not in inst.departed:
                return inst
        return None

    def panel_for_player(self, player):
        """Match the current dungeon task or a still-valid return panel after a temporary exit."""
        pid = player.session.entity.wire_id
        team = self._team_of_pid(pid)
        if not team or player.pending:
            return None
        for inst in self.instances.values():
            if (inst.destroyed or inst.expires_at <= time.time() or inst.team_id != team.tid
                    or pid not in inst.members or inst.member_guids.get(pid) != player.actor.guid
                    or not inst.flow or inst.flow.ended or getattr(player, 'dungeon_panel', None) != inst.space_id
                    or inst.flow.quest not in inst.flow.quests):
                continue
            if self._in_copy(inst, player):
                if pid in inst.members_in_space and pid not in inst.departed:
                    return inst
            elif (inst.can_return and not self.world.visits.is_dungeon(player.actor.body.spaceno)
                  and pid not in inst.members_in_space):
                return inst
        return None

    def _team_of_pid(self, pid):
        return self.world.teams.by_member.get(pid)

    def _sync_roster(self, inst):
        """Keep the original two five-slot squads including holes and swaps."""
        if inst.team_id is None:
            return set(inst.members)
        team = self.world.teams.groups.get(inst.team_id)
        if team is None:
            inst.slots = ()
            inst.leader_pid = b''
            return set()
        inst.slots = tuple(team.slots)
        inst.leader_pid = team.leader
        return set(team.profiles)

    async def _update_roster(self, inst):
        """A kick, team_leave or disband can happen outside the dungeon RPC."""
        missing = set(inst.members) - self._sync_roster(inst)
        for pid in missing:
            p = self._online_player(inst, pid)
            if p is not None:
                async with p.lock:
                    if pid in self._sync_roster(inst):
                        continue
                    try:
                        if self._in_copy(inst, p):
                            await self._leave_instance_locked(p, inst, reason='dungeon_team_exit')
                        elif inst.flow:
                            await inst.flow.withdraw_return_info_locked(self.world, inst, p)
                    except (ConnectionError, OSError, TimeoutError, MoveError):
                        continue
            inst.members.pop(pid, None)
            inst.members_in_space.discard(pid)
            inst.departed.add(pid)

    def _owner_key_for_player(self, player):
        team = self._team_of_pid(player.session.entity.wire_id)
        return f'team:{team.tid.hex()}' if team is not None else f'solo:{player.session.char.id.hex()}'

    def _level_cap(self):
        return level_cap.realm_cap(self.world.tw, self.world.app.config)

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
        from .visits import occupied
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
        if team.tid in self._entering:
            return ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN, []
        scene = self.world.tw.get('scene_info', spaceno)
        guide = self.world.tw.get('instance_guide', spaceno)
        member_limit = guide.get('member_limit') or 5
        team_min = scene.get('team_min_num') or 1
        if len(team.slots) != member_limit:
            return (ERR_ENTER_SPACE_TEAM_TYPE_ERROR_TUAN if member_limit == 10
                    else ERR_ENTER_SPACE_TEAM_TYPE_ERROR_XIAODUI), []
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
            if spaceno in target.session.missing_maps:
                return ERR_ENTER_SPACE_MAP_NOT_DOWNLOAD, []
            if target.combat.dead:
                return ERR_ENTER_SPACE_OF_VOTE_FAIL, []
            if occupied(self.world, target, self):
                return ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN, []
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
    async def _mutate_locked(self, player, operation, mutate, *, letters=None, entitlement=False):
        """Commit property change under the caller's held `player.lock`."""
        from .piaomiaolu import announce_mail, post_mail
        if letters is None:
            receipt = await self.world.change_locked(player, operation, mutate)
        else:
            def enqueue(db, entity, saved):
                if entitlement:
                    self._consume_pending(db, entity, operation)
                for letter in letters:
                    if letter['character_id'] != entity.hex():
                        raise mail.MailError('wrong dungeon mail owner')
                    post_mail(db, letter)
            receipt = await self.world.change_locked(player, operation, mutate, extra_commit=enqueue)
        await self.world.app.db.delivered(receipt)
        if letters and getattr(player, 'mail_login_task', None) is not None:
            try:
                async with movement_delivery(player.session):
                    for letter in letters:
                        await announce_mail(self.world, player.session, letter)
            except (ConnectionError, OSError, TimeoutError, MoveError):
                pass  # Reloading the persistent inbox is sufficient.
        return receipt

    async def _edit_player(self, player, operation, mutate):
        if (self.world.players.get(player.actor.guid) is not player
                or player.session.state != 'IN_GAME'):
            return False
        async with player.lock:
            if (self.world.players.get(player.actor.guid) is not player
                    or player.session.state != 'IN_GAME'):
                return False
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

    def _bump_num_map(self, state, boss_no, kind, now):
        self._ensure_roots(state)
        start = period_start(kind, now)
        num_map = state['drop_ascrip_data']['num_map']
        stamp_key = -abs(int(boss_no))
        latest = period_start(kind, num_map.get(stamp_key, 0))
        key = int(boss_no)
        if latest < start:
            if num_map.get(key):
                num_map[_past_counter(key, latest)] = num_map[key]
            num_map[key] = 0
            num_map[stamp_key] = start
        elif latest > start:
            key = _past_counter(key, start)
        num_map[key] = num_map.get(key, 0) + 1
        drop = state['drop_ascrip_data']
        drop['refresh_ts'] = max(drop['refresh_ts'], daily_reset_ts(now))

    def consume_boss(self, state, scene, boss, now):
        """Apply FubenTimes.increase_boss_times inside the reward transaction."""
        tw = self.world.tw
        entry = state['drop_ascrip_data']
        counts = _counts(tw, entry, scene, now)
        if counts[boss] >= period_limit(tw.get('scene_info', scene)):
            return False
        self._bump_num_map(state, counter_key(tw, scene, boss), period_kind(tw, scene), now)
        if not _shared_zongshi(tw, scene):
            return True
        complete = min(counts.values())
        counts[boss] += 1
        if min(counts.values()) == complete:
            return True
        for other in sorted(formal_scenes(tw) - {scene}):
            if not _shared_zongshi(tw, other):
                continue
            info = tw.get('scene_info', other)
            related = _counts(tw, entry, other, now)
            if state['base']['level'] < info['level_min'] and not any(related.values()):
                continue
            for no, count in related.items():
                if count < period_limit(info):
                    self._bump_num_map(state, counter_key(tw, other, no), period_kind(tw, other), now)
        return True

    # ------------------------------------------------------------ entry flow
    async def apply_enter(self, session, spaceno, spaceid, cntl_info):
        world = self.world
        player = world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return
        # imp_space.apply_enter_space:321 normalizes None to '' and {}, and
        # instance_service:372 passes None for the private space ID.
        if type(spaceno) is not int or not 0 < spaceno < 2**31:
            await self._fail(session, 0, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
            return
        if spaceid not in ('', b'') or type(cntl_info) is not dict:
            await self._fail(session, spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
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

        # Duplicate clicks must not create a second vote for this difficulty.
        # Distinct difficulty choices must be revalidated upon confirmation.
        if any((p.session.entity.wire_id, spaceno) in self._player_votes for p in players):
            return
        vote_id = new_id()
        now = time.monotonic()
        team = self._team_of_pid(session.entity.wire_id)
        vote = EntryVote(
            vote_id=vote_id, spaceno=spaceno, leader_pid=session.entity.wire_id,
            members=list(players), started_at=now,
            deadline=now + world.tw.get('fuben_confirm_data', 1)['queren_zhuangtai_chixu_shijian'],
            votes={session.entity.wire_id: VOTE_AGREE},
            team_id=team.tid if team is not None else None,
        )
        self.pending_votes[vote_id] = vote
        self.ensure_loop()
        for p in players:
            self._player_votes[p.session.entity.wire_id, spaceno] = vote_id
        ts = int(time.time())
        for p in players:
            if self.world.players.get(p.actor.guid) is not p or p.session.state != 'IN_GAME':
                continue
            try:
                async with p.lock:
                    if vote.deciding:
                        break
                    def write(state, vid=vote_id, sp=spaceno, ld=session.entity.wire_id, stamp=ts):
                        self._ensure_roots(state)
                        state['votes'][vid] = {
                            'votes': dict(vote.votes),
                            'extra': {'spaceno': sp, 'leader_id': ld}, 'ts': stamp,
                        }
                        return b'dungeon_vote'
                    await self._mutate_locked(p, f'dungeon:vote:create:{vote_id.hex()}', write)
                    async with movement_delivery(p.session):
                        await self.world.flush_owner(p)
                        await p.session.reply('rpc_start_fuben_vote', vote_id)
            except (ConnectionError, OSError, TimeoutError, MoveError):
                continue

    def _team_live_instance(self, players, spaceno):
        if not players:
            return None
        pid = players[0].session.entity.wire_id
        team = self._team_of_pid(pid)
        owner_key = self._owner_key_for_player(players[0])
        for inst in self.instances.values():
            if inst.spaceno != spaceno or not inst.can_return:
                continue
            if team is not None and inst.team_id == team.tid:
                return inst
            if inst.owner_key == owner_key:
                return inst
        return None

    def _member_belongs(self, inst, pid, players):
        return pid in inst.members and all(p.session.entity.wire_id in inst.members for p in players)

    async def _fail(self, session, spaceno, code):
        async with movement_delivery(session):
            await session.reply('rpc_enter_space_back', int(spaceno), int(code), {})

    async def fuben_vote(self, session, vote_id, result):
        player = self.world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return
        if type(vote_id) is str:
            vote_id = vote_id.encode('utf-8')
        if type(vote_id) is not bytes:
            return
        if type(result) is bytes:
            result = {b'a': VOTE_AGREE, b'r': VOTE_REJECT}.get(result)
        if result not in (VOTE_AGREE, VOTE_REJECT):
            return
        vote = self.pending_votes.get(vote_id)
        if vote is None:
            return
        async with vote.lock:
            await self._apply_vote(player, session, vote, result)

    async def _apply_vote(self, player, session, vote, result):
        vote_id = vote.vote_id
        if vote.deciding or self.pending_votes.get(vote_id) is not vote:
            return
        if time.monotonic() >= vote.deadline:
            vote.deciding = True
            await self._expire_vote(vote)
            return
        async with player.lock:
            if vote.deciding or self.world.players.get(player.actor.guid) is not player:
                return
            pid = session.entity.wire_id
            if pid in vote.notified or not any(m is player for m in vote.members):
                return
            vote.notified.add(pid)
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

        # Keep the per-member reservation through the last transfer or refusal.
        self.pending_votes.pop(vote_id, None)
        try:
            await self._finish_vote(vote, pid, outcome)
        finally:
            self._release_vote(vote)

    def _release_vote(self, vote):
        for member in vote.members:
            key = member.session.entity.wire_id, vote.spaceno
            if self._player_votes.get(key) == vote.vote_id:
                self._player_votes.pop(key)

    async def _finish_vote(self, vote, pid, outcome):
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
        if p is not member or p.session.state != 'IN_GAME':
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
                    await self.world.flush_owner(p)
                    await p.session.reply('rpc_notify_fuben_vote', vote.vote_id, pid)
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
            if code == ERR_OK and (self.instance_for_player(leader) is not None
                                   or self._team_live_instance(players_checked, spaceno) is not None):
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
        if inst.flow is None:
            await self._fail(leader.session, spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
            return None
        self._sync_roster(inst)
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
        if inst.team_id in self._entering:
            return
        self._entering.add(inst.team_id)
        try:
            await self._transfer_members(inst, players)
        finally:
            self._entering.discard(inst.team_id)

    async def _transfer_members(self, inst, players):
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
        pid = player.session.entity.wire_id
        team = self._team_of_pid(pid)
        if (not inst.can_return or player.pending or player.session.state != 'IN_GAME'
                or self.world.players.get(player.actor.guid) is not player
                or pid not in inst.members or team is None or team.tid != inst.team_id
                or len(team.slots) != self.world.tw.get('instance_guide', inst.spaceno)['member_limit']):
            return
        if inst.boss_in_combat:
            await self._fail(player.session, inst.spaceno, ERR_ENTER_SPACE_OF_SPACE_IN_BOSS_BATTLE)
            return
        if self.world.visits.is_dungeon(player.actor.body.spaceno):
            if self.instance_for_player(player) is inst:
                await inst.flow.send_snapshot_locked(self.world, inst, player)
            else:
                await self._fail(player.session, inst.spaceno, ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN)
            return
        if self._level_error_for(player, inst.spaceno) or player.combat.dead:
            await self._fail(player.session, inst.spaceno, ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT)
            return
        self._sync_roster(inst)
        dest = inst.flow.room_scene(pid) or inst.spaceno
        if dest in player.session.missing_maps:
            await self._fail(player.session, dest, ERR_ENTER_SPACE_MAP_NOT_DOWNLOAD)
            return
        pos, yaw = inst.entrance, inst.orientation
        if dest != inst.spaceno:
            child = self.world.scenes.entrance(dest)
            pos, yaw = child['entrance'], child['yaw']
        elif pid in inst.arrivals:
            pos, yaw = inst.flow.spawn_point(inst, reenter=True)
        # Ensure roots exist & clear stale entry votes before transfer.
        def prep(state):
            self._ensure_roots(state)
            state['votes'] = {}
            return b'dungeon_enter'
        await self._mutate_locked(player, f'dungeon:enter:{inst.space_id.hex()}:{uuid4().hex}', prep)
        if not inst.can_return or self._team_of_pid(pid) is not team:
            return
        await self.world.visits.dungeon_transfer(
            player, dest, inst.space_id, pos, yaw, 'dungeon_enter')
        inst.departed.discard(pid)
        inst.arrivals.add(pid)
        inst.members_in_space.add(pid)
        inst.empty_since = None
        inst.member_online[pid] = True
        inst.member_guids[pid] = player.actor.guid
        await inst.flow.send_snapshot_locked(self.world, inst, player)
        await self._restore_rolls_locked(inst, player)
        # Visits owns confirmation, including unchanged same-map transfers.

    async def exit_player(self, session, *, reason='dungeon_exit', leave_team=False):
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
            await self._leave_instance_locked(player, inst, reason='dungeon_team_exit' if leave_team else reason)
            pid = session.entity.wire_id
            if leave_team:
                team = self._team_of_pid(pid)
                if team is not None and team.tid == inst.team_id:
                    world.teams.leave(team, pid, Event.LEAVE)
                inst.members.pop(pid, None)
                self._sync_roster(inst)
            elif reason == 'dungeon_exit' and inst.can_return:
                await inst.flow.send_return_info_locked(world, inst, player)
        self._schedule_maintenance(inst)

    async def sync_checkpoint(self, inst, present):
        """Save exactly the quest activated by this instance, once per member."""
        marker = inst.flow.checkpoint
        for pid in sorted(present):
            if inst.saved.get(pid) == marker['save_point_no']:
                continue
            p = self._online_player(inst, pid)
            if p is None:
                continue
            try:
                async with p.lock:
                    if (inst.flow.checkpoint is not marker or self.instance_for_player(p) is not inst
                            or p.pending or inst.saved.get(pid) == marker['save_point_no']):
                        continue
                    def save(state):
                        self._ensure_roots(state)
                        if p10_fuben_shop.ROOT in state:
                            p10_fuben_shop.refresh(state, self.world.tw, time.time())
                        state['instance_data']['save_points'][inst.spaceno] = dict(
                            marker, pos=list(marker['pos']))
                        return b'dungeon_save'
                    await self._mutate_locked(
                        p, f'dungeon:save:{inst.space_id.hex()}:{marker["save_point_no"]}', save)
                    inst.saved[pid] = marker['save_point_no']
                    async with movement_delivery(p.session):
                        await self.world.flush_owner(p)
            except (ConnectionError, OSError, TimeoutError, MoveError):
                continue

    async def remove_save(self, session, scene):
        """InstanceService.rm_save_point:63. No client-supplied pose or quest."""
        player = self.world.players.get(session.entity.guid)
        if not self.supported(scene) or player is None or player.session is not session:
            return
        def remove(state):
            state['instance_data']['save_points'].pop(scene, None)
            return b'dungeon_rm_save'
        await self._edit_player(player, f'dungeon:rm_save:{uuid4().hex}', remove)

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
                member = player.view.members.get(actor.guid)
                if (player.pending or actor.body.point.scene != player.actor.body.spaceno
                        or member is None or member.actor is not actor
                        or serial in inst.entered or actor.body.died is not None or actor.body.retired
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
                from . import dungeon_interactions
                dungeon_interactions.leave(flow, pid)
                temporary = reason == 'dungeon_exit' and inst.can_return
                await flow.clear_for_player_locked(self.world, inst, player, close_panel=not temporary)
            try:
                from hjyy.entities.avatar_members import imp_bot_leader
                await imp_bot_leader.stop_for_player_locked(self.world, player)
            except Exception:
                pass
        if player.actor.body.spaceno != target_scene:
            # Clear arrival guard only via a fresh transfer (sets new arrival_deadline).
            await world.visits.story_transfer(player, target_scene, target_xyz, target_yaw, reason)
        else:
            world.visits.cancel_arrival(player)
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
            if inst is None or not inst.can_return:
                return
            pid = session.entity.wire_id
            if pid not in inst.members or player.pending:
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
        if inst is None:
            inst = next((i for i in reversed(self.instances.values()) if pid in i.departed and pid in i.members
                         and i.can_return), None)
        if inst is None or inst.destroyed:
            if getattr(player, 'lock', None) is not None:
                async with player.lock:
                    await self.sync_times_locked(player, initial=True)
            return
        team = self._team_of_pid(pid)
        if (pid not in inst.members or team is None or team.tid != inst.team_id
                or inst.expires_at <= time.time()):
            return

        async def restore():
            inst.member_guids[pid] = player.actor.guid
            inst.member_online[pid] = True
            in_instance = (self._in_copy(inst, player) and pid not in inst.departed
                           and not getattr(player, 'pending', False))
            if in_instance:
                inst.members_in_space.add(pid)
            flow = getattr(inst, 'flow', None)
            if flow is not None:
                if in_instance:
                    await flow.send_snapshot_locked(self.world, inst, player)
                    await self._restore_rolls_locked(inst, player)
                elif inst.can_return:
                    await flow.send_return_info_locked(self.world, inst, player)

        lock = getattr(player, 'lock', None)
        if lock is None:
            await restore()
        else:
            async with lock:
                await restore()

    # -------------------------------------------------------------- roll RPC
    async def set_reward_mode(self, session, mode, scene, pids):
        """InstanceService:383, imp_instance:271. Success continues to the vote.

        SERVER_DRAFT_POLICY: only MODE_NORMAL (1), with no designated novices.
        Errors are from common/consts/instance_reward_consts.py.
        """
        player = self.world.players.get(session.entity.guid)
        if (player is None or player.session is not session or session.state != 'IN_GAME'
                or type(mode) is not int or not self.supported(scene) or type(pids) is not list):
            return
        async with player.lock:
            pid = session.entity.wire_id
            if self.world.players.get(session.entity.guid) is not player or player.pending:
                return
            team = self._team_of_pid(pid)
            error = 0
            if team is None or team.leader != pid:
                error = 104632
            elif self.instance_for_player(player) is not None:
                error = 104633
            elif mode != 1 or pids:
                error = 104636
            async with movement_delivery(session):
                await session.reply('rpc_instance_team_reward_mode_notify', 'set_mode', error,
                                    {'mode': mode, 'spaceno': scene, 'pids': []})

    async def roll_vote(self, session, vote_id, vote_type):
        player = self.world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return
        if type(vote_id) is str:
            vote_id = vote_id.encode('utf-8')
        if vote_type in (b'n', b'g', b'b'):
            vote_type = vote_type.decode('ascii')
        if type(vote_id) is not bytes or vote_type not in (ROLL_NEED, ROLL_GREED, ROLL_ABSTAIN):
            return
        async with player.lock:
            pid = session.entity.wire_id
            inst = self.instance_for_player(player)
            if (inst is None or self.world.players.get(session.entity.guid) is not player
                    or pid not in self._sync_roster(inst)):
                return
            rs = inst.active_rolls.get(vote_id)
            if (rs is None or rs.settled or pid not in rs.vote_pids or pid in rs.choices
                    or time.monotonic() >= rs.timeout_at):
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
            def record_roll(state):
                state['roll_votes'][vote_id] = self._roll_snapshot(rs)
                return b'dungeon_roll'
            await self._mutate_locked(player, f'dungeon:roll:vote:{vote_id.hex()}', record_roll)
            try:
                async with movement_delivery(session):
                    await self.world.flush_owner(player)
                    await session.reply('rpc_roll_stuff_point', vote_id, vote_type, point)
            except (ConnectionError, OSError, TimeoutError, MoveError):
                pass
        if set(rs.vote_pids).issubset(rs.choices):
            await self._settle_roll(inst, rs, timeout=False)

    @staticmethod
    def _roll_snapshot(rs):
        # roll_votes.py:108 suppresses expired and already answered offers.
        return {
            'votes': {pid: dict(entry) for pid, entry in rs.vote_data.items()},
            'extra': {'stuff_no': rs.stuff_no, 'count': rs.count,
                      'boss_no': rs.boss_no, 'spaceno': rs.spaceno},
            'ts': int(rs.started_at),
            'vote_pids': list(rs.vote_pids),
            'vote_timeout': rs.timeout,
            'vote_weights': [],
        }

    async def _restore_rolls_locked(self, inst, player):
        pid = player.session.entity.wire_id
        pending = [rs for rs in inst.active_rolls.values()
                   if not rs.settled and pid in rs.vote_pids and rs.timeout_at > time.monotonic()]
        if not pending:
            return
        def restore(state):
            state['roll_votes'] = {rs.vote_id: self._roll_snapshot(rs) for rs in pending}
            return b'dungeon_roll'
        await self._mutate_locked(player, f'dungeon:roll:restore:{uuid4().hex}', restore)
        async with movement_delivery(player.session):
            await self.world.flush_owner(player)
            for rs in pending:
                if not rs.settled and pid not in rs.choices:
                    await player.session.reply('rpc_start_roll_stuff', rs.vote_id)

    async def start_roll(self, inst, boss_no, stuff_no, count, eligible_pids, *, stuff_rid=0, timeout=ROLL_TIMEOUT):
        rolls = await self._open_rolls(inst, boss_no, [(stuff_no, count)], eligible_pids,
                                       stuff_rid=stuff_rid, timeout=timeout)
        return rolls[0]

    async def _open_rolls(self, inst, boss_no, items, eligible_pids, *, stuff_rid, timeout=ROLL_TIMEOUT):
        """Publish all offers for a kill in one property transaction per member."""
        now = time.monotonic()
        # The eligible list is frozen at death. A player may be waiting for a
        # teleport acknowledgement by the time their offer is delivered.
        present = (set(inst.members) - inst.departed) & self._sync_roster(inst)
        players = {pid: p for pid in eligible_pids if pid in present
                   and (p := self._online_player(inst, pid)) is not None}
        vote_pids = list(players)
        schools = {pid: p.actor.properties.snapshot_root('base', View.OWNER)['school']
                   for pid, p in players.items()}
        rolls = [RollSession(
            vote_id=new_id(), stuff_no=number, count=count, boss_no=boss_no,
            spaceno=inst.spaceno, stuff_rid=stuff_rid, vote_pids=vote_pids,
            schools=schools, started_at=time.time(), timeout_at=now + timeout,
            timeout=math.ceil(timeout), recipients={pid: p.session.char.id for pid, p in players.items()},
        ) for number, count in items]
        if boss_no in inst.payouts:
            # A database interruption while publishing the offer must not
            # create another set of vote IDs or reset the original timer.
            rolls = inst.opening_rolls.setdefault(boss_no, rolls)
            vote_pids = rolls[0].vote_pids
        if len(vote_pids) < 2:
            return rolls
        inst.active_rolls.update({rs.vote_id: rs for rs in rolls if not rs.settled})
        for pid in vote_pids:
            p = self._online_player(inst, pid)
            if p is None:
                continue
            try:
                async with p.lock:
                    if self.instance_for_player(p) is not inst:
                        continue
                    def write(state):
                        self._ensure_roots(state)
                        for rs in rolls:
                            if not rs.settled:
                                state['roll_votes'][rs.vote_id] = self._roll_snapshot(rs)
                        return b'dungeon_roll'
                    await self._mutate_locked(p, f'dungeon:roll:start:{rolls[0].vote_id.hex()}', write)
                    async with movement_delivery(p.session):
                        # dungeon_rolling_reward.py:1482 reads roll_votes on this RPC.
                        await self.world.flush_owner(p)
                        for rs in rolls:
                            if not rs.settled:
                                await p.session.reply('rpc_start_roll_stuff', rs.vote_id)
            except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                continue
        return rolls

    async def _settle_roll(self, inst, rs, *, timeout=False):
        await self._settle_rolls(inst, [rs], timeout=timeout)

    async def _settle_rolls(self, inst, rolls, *, timeout):
        """Reserve each result synchronously and close simultaneous offers together.

        A single raid boss can drop dozens of stacks. Removing all expired
        offers in one commit per member keeps the instance tick responsive.
        """
        winners, by_member = {}, {}
        for rs in rolls:
            if rs.settled or inst.active_rolls.get(rs.vote_id) is not rs:
                continue
            rs.settled = True
            for pid in rs.vote_pids:
                rs.choices.setdefault(pid, (ROLL_ABSTAIN, 0))
                by_member.setdefault(pid, []).append(rs.vote_id)
            winners[rs.vote_id] = resolve_roll_winner(rs.choices)
        if not winners:
            return
        try:
            await self._close_rolls(inst, winners, by_member, timeout)
        finally:
            # Preserve choices, including timeout abstentions. Only undelivered
            # awards remain in active_rolls and can be retried by the timer.
            for vid in winners:
                if (rs := inst.active_rolls.get(vid)) is not None:
                    rs.settled = False

    async def _close_rolls(self, inst, winners, by_member, timeout):
        # Clear roll_votes and notify timeout if applicable (one player lock at a time).
        for pid, ids in by_member.items():
            p = self._online_player(inst, pid)
            if p is None:
                continue
            try:
                async with p.lock:
                    if self._online_player(inst, pid) is not p:
                        continue
                    def clear(state):
                        for vid in ids:
                            state.get('roll_votes', {}).pop(vid, None)
                        return b'dungeon_roll'
                    await self._mutate_locked(p, f'dungeon:roll:close:{ids[0].hex()}:{pid.hex()}', clear)
                    async with movement_delivery(p.session):
                        if timeout:
                            for vid in ids:
                                await p.session.reply('rpc_roll_stuff_timeout', vid)
                        await self.world.flush_owner(p)
            except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                continue

        for vid, (winner_pid, _) in winners.items():
            rs = inst.active_rolls[vid]
            if winner_pid:
                wp = self._online_player(inst, winner_pid)
                reward = {'stuffs': [[rs.stuff_no, rs.count]]}
                tag = f'roll_{vid.hex()}'
                if not rs.via_mail and wp is not None:
                    result = await self._grant_with_mail(wp, inst, rs.boss_no, reward,
                                                         increment=False, tag=tag)
                    rs.via_mail = result is None
                else:
                    rs.via_mail = True
                if rs.via_mail:
                    owner = rs.recipients[winner_pid]
                    # A cancelled delivery can leave the character checkpoint
                    # committed just before the winner went offline.
                    operation = f'dungeon:grant:{inst.space_id.hex()}:{tag}'
                    paid = await self.world.app.db.chat(
                        lambda db: db.execute('SELECT 1 FROM sync_results WHERE entity=? AND operation=?',
                                              (owner, operation)).fetchone())
                    if not paid:
                        await self._send_dungeon_mail(None, inst, reward=reward, tag=tag,
                                                      character_id=owner)
        for vid in winners:
            inst.active_rolls.pop(vid, None)

        # Broadcast settlement result (imp_space.rpc_notify_vote_result expects flat list).
        for pid, ids in by_member.items():
            p = self._online_player(inst, pid)
            if p is None:
                continue
            try:
                async with p.lock:
                    async with movement_delivery(p.session):
                        for vid in ids:
                            winner_pid, point = winners[vid]
                            await p.session.reply('rpc_notify_vote_result', [winner_pid, vid, point])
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
        if (inst is None or inst.destroyed or inst.monsters.get(actor.guid) is not actor
                or actor.body.died is None or actor.body.attrs['HP'] > 0):
            return
        flow = getattr(inst, 'flow', None)
        if flow is not None:
            flow.record_kill(self.world, inst, actor)
        if inst.boss_actors.get(actor.template) is not actor:
            return
        self._schedule_coro(self._settle_boss_death(inst, actor))

    async def on_monster_killed(self, inst, actor, killer=None):
        """Explicit synchronous-awaited boss settlement (also used by tests/tools)."""
        if (inst is None or inst.destroyed or inst.monsters.get(actor.guid) is not actor
                or actor.body.attrs['HP'] > 0):
            return
        if actor.body.died is None:
            actor.body.died = time.time()
        flow = getattr(inst, 'flow', None)
        if flow is not None:
            flow.record_kill(self.world, inst, actor)
        await self._settle_boss_death(inst, actor)
        if flow is not None:
            await self._advance_flow(inst)

    async def _settle_boss_death(self, inst, actor):
        from . import dungeon_mechanics
        number, siblings = actor.template, ()
        if inst.flow is not None:
            encounter = dungeon_flow.boss_encounter(inst.flow, actor.placement)
            if encounter is None or inst.by_serial.get(actor.placement) is not actor:
                return
            number, siblings = encounter
        if (inst.destroyed or number not in inst.boss_numbers or number in inst.settling
                or number in inst.settled_bosses
                or inst.boss_actors.get(actor.template) is not actor or actor.body.died is None
                or actor.body.attrs['HP'] > 0):
            return
        # The combat callback, polling and OVER can coincide. Reserve before
        # awaiting any character and mark settled only after all the drops.
        inst.settling.add(number)
        try:
            self._freeze_drops(inst, actor, number)
            await self._preserve_personal(inst, handoff=False)
            # Withdraw surviving alternatives without manufacturing kills.
            for serial in siblings:
                twin = inst.by_serial.get(serial)
                if twin is not None and twin.body.died is None:
                    await dungeon_mechanics.clear(self.world, inst, twin)
                    boss_ai.reset(twin.body)
                    twin.body.hate.clear()
                    twin.body.target = b''
                    twin.body.retired = True
                    for key in list(inst.summons):
                        if key[0] == twin.guid:
                            _retire_wave(inst, key)
                    inst.flow.quit_boss_battle(twin.template)
            await self._pay_boss(inst, actor, number)
            inst.payouts.pop(number, None)
            inst.opening_rolls.pop(number, None)
            inst.settled_bosses.add(number)
            inst.killed_bosses.append(number)
        finally:
            inst.settling.discard(number)
        await self.on_flow_over(inst)

    def _counter_key(self, inst, number):
        return counter_key(self.world.tw, inst.spaceno, number)

    async def _pay_boss(self, inst, actor, number):
        from . import dungeon_mechanics
        flow = getattr(inst, 'flow', None)
        if flow is not None:
            flow.record_kill(self.world, inst, actor)
            flow.on_boss_settled(inst, actor)
        await dungeon_mechanics.clear(self.world, inst, actor)
        boss_ai.reset(actor.body)
        for key in list(inst.summons):
            if key[0] == actor.guid:
                _retire_wave(inst, key)
        inst.boss_in_combat = any(b.body.died is None and not b.body.retired
                                  and (b.body.hate or b.body.target) for b in inst.boss_actors.values())
        boss_idx = inst.boss_numbers.index(number)
        inst.stage_index = max(inst.stage_index, boss_idx + 1)
        team_rid = inst.boss_rewards_team[boss_idx] if boss_idx < len(inst.boss_rewards_team) else 0
        personal, full, items = inst.payouts[number]
        for pid in full:
            if (p := self._online_player(inst, pid)) is not None:
                await self._send_rpc(p, 'rpc_instance_boss_reward_full', (number,))
        for pid, reward in personal.items():
            if (pid, f'drop_{number}') in inst.pending_personal:
                await self._pay_member(inst, pid, number, reward, f'drop_{number}', boss_idx)

        if not items:
            for pid in personal:
                if team_rid and (p := self._online_player(inst, pid)) is not None:
                    await self._send_rpc(p, 'rpc_fuben_roll_empty', (number,))
            return
        eligible = list(personal)
        if len(eligible) > 1:
            rolls = await self._open_rolls(inst, number, items, eligible, stuff_rid=team_rid)
            if len(rolls[0].vote_pids) != 1:
                return
            eligible = rolls[0].vote_pids
        if eligible:
            for index, (no, cnt) in enumerate(items):
                await self._pay_member(inst, eligible[0], number, {'stuffs': [[no, cnt]]},
                                       f'team_{number}_{index}', None)

    def _freeze_drops(self, inst, actor, number):
        if number not in inst.payouts:
            tw, stamp = self.world.tw, int(actor.body.died)
            boss_idx = inst.boss_numbers.index(number)
            ind_rid = inst.boss_rewards_ind[boss_idx] if boss_idx < len(inst.boss_rewards_ind) else 0
            team_rid = inst.boss_rewards_team[boss_idx] if boss_idx < len(inst.boss_rewards_team) else 0
            # Freeze membership, limits and random drops before the first await.
            # An exhausted counter from a partial delivery cannot move a teammate
            # into (or out of) the roll pool on a retry.
            personal, full = {}, []
            for pid in sorted(self._present_members(inst), key=lambda k: inst.member_guids.get(k, 0)):
                p = self._online_player(inst, pid)
                if p is None:
                    continue
                count = self._reward_count(p, self._counter_key(inst, number),
                                           period_kind(tw, inst.spaceno), stamp)
                if count >= inst.reward_limit:
                    full.append(pid)
                else:
                    level = p.actor.properties.snapshot_root('base', View.OWNER)['level']
                    personal[pid] = self._reward_payload(ind_rid, level)
            items = []
            if personal and team_rid and team_rid in tw.rows.get('rewards', {}):
                items = [(no, cnt) for no, cnt in draw_team_items(tw, tw.get('rewards', team_rid), random)
                         if self._is_rollable(no)]
            inst.payouts[number] = personal, full, items
            for pid, reward in personal.items():
                key = pid, f'drop_{number}'
                inst.pending_personal[key] = number, reward, boss_idx
                inst.pending_since[key] = stamp
            if len(personal) == 1:
                pid, = personal
                for index, (no, cnt) in enumerate(items):
                    key = pid, f'team_{number}_{index}'
                    inst.pending_personal[key] = number, {'stuffs': [[no, cnt]]}, None
                    inst.pending_since[key] = stamp

    async def _pay_member(self, inst, pid, number, reward, tag, index):
        # A session may vanish between counter preflight and lock acquisition.
        # Retry the same player operation while the room lives. Never send a
        # free personal award without committing its counter.
        key = pid, tag
        if key not in inst.pending_personal:
            inst.pending_personal[key] = number, reward, index
            inst.pending_since[key] = int(time.time())
            await self._preserve_personal(inst, handoff=False)
        player = self._online_player(inst, pid)
        if player is not None:
            result = await self._grant_with_mail(player, inst, number, reward,
                                                 increment=index is not None, tag=tag,
                                                 boss_index=index, stamp=inst.pending_since[key])
            if result is not None:
                inst.pending_personal.pop(key, None)
                inst.pending_since.pop(key, None)
                return

    async def _preserve_personal(self, inst, *, handoff=True):
        """Register the complete draw atomically before delivery or final teardown."""
        if not inst.pending_personal:
            return
        rows = []
        pending = inst.pending_personal.copy()
        for key, (number, reward, index) in pending.items():
            pid, tag = key
            owner = self.world.app.codec.parse(pid)
            kind = 'boss' if index is not None else 'grant'
            operation = f'dungeon:{kind}:{inst.space_id.hex()}:{tag}'
            stamp = inst.pending_since[key]
            period = period_start(period_kind(self.world.tw, inst.spaceno), stamp)
            payload = json.dumps(dict(scene=inst.spaceno, boss=number, index=index, reward=reward,
                                      stamp=stamp, period=period, tag=tag, space=inst.space_id.hex()))
            rows.append((owner, operation, day_play.game_day(self.world.tw, stamp).toordinal(),
                         payload, owner, operation))

        def store(db):
            db.executemany('''INSERT INTO kill_reward_pending(character_id,kill_id,game_day,awards)
                SELECT ?,?,?,? WHERE NOT EXISTS (
                    SELECT 1 FROM sync_results WHERE entity=? AND operation=?)
                ON CONFLICT(character_id,kill_id) DO NOTHING''', rows)

        await self.world.app.db.chat(atomic, store)
        if not handoff:
            return
        for key, value in pending.items():
            if inst.pending_personal.get(key) is value:
                del inst.pending_personal[key]
                inst.pending_since.pop(key, None)

    @staticmethod
    def _consume_pending(db, entity, operation):
        if db.execute('DELETE FROM kill_reward_pending WHERE character_id=? AND kill_id=?',
                      (entity, operation)).rowcount != 1:
            raise RuntimeError('Missing dungeon entitlement')

    def _credit_boss(self, state, scene, boss, index, stamp):
        if not self.consume_boss(state, scene, boss, stamp):
            return False
        if index is not None:
            # Credit the wallet but never charge a later week's shop milestones.
            week = state.get(p10_fuben_shop.ROOT, {}).get('ts_refresh_week', 0)
            if weekly_reset_ts(week) > weekly_reset_ts(stamp):
                state = dict(state, money_limit_data={'bag': {}})
            p10_fuben_shop.credit_boss(state, self.world.tw, scene, index, stamp)
        return True

    async def claim_personal_locked(self, player, operation, payload):
        """Consume the original entitlement, counter and mail in a single revision."""
        from .piaomiaolu import post_mail
        drop = json.loads(payload)
        scene, stamp = drop['scene'], drop['stamp']
        if 'period' in drop and drop['period'] != period_start(period_kind(self.world.tw, scene), stamp):
            raise ValueError('Dungeon reward period mismatch')
        owner = player.session.char.id
        letters = []

        def grant(state):
            if drop['index'] is not None and not self._credit_boss(
                    state, scene, drop['boss'], drop['index'], stamp):
                return b'dungeon_exhausted'
            if drop['reward'].get('stuffs'):
                fields = self._letter_fields(scene, bytes.fromhex(drop['space']), owner,
                                             drop['tag'], drop['reward'])
                letters.append(mail.prepare_record(self.world.tw, owner, **fields))
            return b'dungeon_mail'

        def consume(db, entity, saved):
            self._consume_pending(db, entity, operation)
            for letter in letters:
                post_mail(db, letter)

        receipt = await self.world.change_locked(player, operation, grant, extra_commit=consume)
        await self.world.app.db.delivered(receipt)
        await self._flush_reward_locked(player)
        await self.sync_times_locked(player)

    def _is_rollable(self, stuff_no):
        try:
            number, _ = day_play.split_bound(stuff_no, self.world.tw)
            return bool(mail.item_kind(self.world.tw, number))
        except (mail.MailError, day_play.Unsupported):
            return False

    def _reward_payload(self, rid, level):
        tw = self.world.tw
        if not rid or rid not in tw.rows.get('rewards', {}):
            return {'stuffs': []}
        row = tw.get('rewards', rid)
        counts = dict(draw_team_items(tw, row, random))
        for (low, high), ids in zip(row.get('reward_level_limit', ()), row.get('extra_reward_list', ())):
            if low <= level <= high:
                for extra in ids:
                    day_play.roll(tw, extra, level, random, into=counts)
        return {'stuffs': as_reward_pairs(counts)}

    def _reward_count(self, player, boss_no, kind, now=None):
        entry = player.actor.properties.snapshot_root('drop_ascrip_data', View.STORE)
        return boss_reward_count(entry, boss_no, kind, time.time() if now is None else now)

    def _award_items(self, state, reward):
        """mail.apply_reward preflights *all* bags before publishing any stack."""
        if not reward.get('stuffs'):
            return b'dungeon_empty'
        from . import b1_bag_daily
        try:
            if state.get(b1_bag_daily.LOCAL, {}).get('recycle'):
                # Isolate the grant and its conversion together. A failed
                # conversion sends only the original drop by mail.
                from copy import deepcopy
                trial = deepcopy(state)
                mail.apply_reward(self.world, trial, reward)
                b1_bag_daily.apply_recycle(trial, self.world.tw, state['normal_stuffs_data'])
                state.update(trial)
            else:
                mail.apply_reward(self.world, state, reward)
            return b'dungeon_reward'
        except (FieldError, mail.MailError, b1_bag_daily.Refused):
            return b'dungeon_mail'

    async def _flush_reward_locked(self, player):
        # A disconnect after commit must never send another copy via mail.
        try:
            async with movement_delivery(player.session):
                await self.world.flush_owner(player)
        except (ConnectionError, OSError, TimeoutError, MoveError):
            pass

    async def sync_times_locked(self, player, *, initial=False):
        if not getattr(player.session, 'conn', None):
            return
        times = dungeon_flow.owner_times(self.world, player)
        if initial and not times:
            return
        try:
            await dungeon_flow._send_ops(self.world, player, [('prop_set', 'fuben_times', times)])
        except (ConnectionError, OSError, TimeoutError, MoveError):
            pass  # A new session reprojects the committed values.

    async def _grant_with_mail(self, player, inst, boss_no, reward, *, increment, tag,
                               boss_index=None, stamp=None):
        """Atomically grant items, mark the period and credit self-reliant tokens."""
        now = int(time.time()) if stamp is None else stamp
        letters = []
        owner = player.session.char.id
        def mutate(state):
            if increment and not self._credit_boss(state, inst.spaceno, boss_no, boss_index, now):
                return b'dungeon_exhausted'
            result = self._award_items(state, reward)
            if result == b'dungeon_mail':
                letters.append(self._prepare_letter(inst, owner, tag, reward))
            return result

        async with player.lock:
            if (self.world.players.get(player.actor.guid) is player
                    and player.session.state == 'IN_GAME'):
                kind = 'boss' if boss_index is not None else 'grant'
                receipt = await self._mutate_locked(
                    player, f'dungeon:{kind}:{inst.space_id.hex()}:{tag}', mutate, letters=letters,
                    entitlement=stamp is not None)
                await self._flush_reward_locked(player)
                if increment:
                    await self.sync_times_locked(player)
                return receipt.result == b'dungeon_reward'
        # NONE is a vanished session, distinct from a committed full-bag mail.
        return None

    async def _commit_clear(self, player, inst):
        """First and repeat clears both count once. Legacy 1 means already cleared."""
        pid = player.session.entity.wire_id
        tw, scene, now = self.world.tw, inst.spaceno, inst.clear_time
        async with player.lock:
            if (pid not in inst.clear_pending or self.world.players.get(player.actor.guid) is not player
                    or player.session.state != 'IN_GAME'):
                return
            level = player.actor.properties.snapshot_root('base', View.OWNER)['level']
            reward = self._reward_payload(inst.one_time_bonus, level)
            owner, letters = player.session.char.id, []
            def mutate(state):
                self._ensure_roots(state)
                finished = state['instance_data']['finished_inst_no']
                first = not finished.get(scene)
                finished[scene] = max(now, finished.get(scene, 0))
                play = tw.rows['play_index'].get(37)
                if play and scene in play.get('instance_no', ()) and day_play.DAY_PLAY in state:
                    day_play.credit(state, tw, play['no'], now)
                result = self._award_items(state, reward) if first else b'dungeon_repeat'
                if result == b'dungeon_mail':
                    letters.append(self._prepare_letter(inst, owner, 'first_bonus', reward))
                letters.append(self._prepare_letter(inst, owner, 'clear', None))
                return result
            await self._mutate_locked(player, f'dungeon:clear:{inst.space_id.hex()}', mutate,
                                      letters=letters)
            inst.clear_pending.remove(pid)
            inst.rewarded_once.add(pid)
            await self._flush_reward_locked(player)
        await self._send_rpc(player, 'rpc_instance_get_email_reward', (scene,))

    async def on_flow_over(self, inst):
        """The flow reached its OVER countdown. Require the real boss settlements too."""
        if inst is None or inst.destroyed:
            return
        if (inst.finish_at is None and inst.flow is not None and inst.flow.ready_for_clear()
                and set(inst.boss_numbers) <= inst.settled_bosses):
            await self._finish_dungeon(inst)

    async def yesu(self, session, *, choose=False, room=None):
        """imp_instance:140–151, instance_service:139–196, npc_func:955–957.

        A status query opens the room picker. A successful selection also
        changes space, preserving the team's private copy id.
        """
        from . import dungeon_interactions
        player = self.world.players.get(session.entity.guid)
        if player is None or player.session is not session:
            return
        async with player.lock:
            inst = self.instance_for_player(player)
            pid = session.entity.wire_id
            if (inst is None or inst.flow is None or not inst.flow.room_options
                    or session.state != 'IN_GAME' or player.pending or player.combat.dead
                    or inst.wipe_in_progress or player.air.active
                    or self.world.players.get(player.actor.guid) is not player
                    or pid not in self._sync_roster(inst)):
                return
            flow = inst.flow
            game = flow.room_options['id']
            if game not in flow.gameplay_open or game in flow.gameplay_done:
                return
            npc = flow.room_chooser()
            parent = player.actor.body.spaceno == inst.spaceno
            nearby = (parent and npc and npc['serial_id'] in flow.npcs_present
                      and dungeon_interactions.at_npc(self.world, player, npc, 200))
            # imp_instance:150 can auto-open for configured rooms. Normal
            # requests originate at the room selector NPC, never a remote pose.
            can_open = parent and (nearby or flow.room_options.get('kaiqi_dakai_jiemian'))
            inst.members_in_space.add(pid)  # a confirmed arrival can precede the next tick
            if choose:
                child = flow.room_options.get(f'room{room}_no') if type(room) is int else None
                if parent:
                    ok = bool(can_open and child and child not in session.missing_maps
                              and flow.select_room(self.world, inst, pid, room, time.monotonic()))
                else:
                    ok = bool(child and child == player.actor.body.spaceno
                              and flow.room_members.get(room) == pid)
                name = 'rpc_space_wanfa_yesu_enter_house_back'
            else:
                if not can_open:
                    return
                ok = True
                name = 'rpc_space_wanfa_yesu_get_house_status_back'
            async with movement_delivery(session):
                await session.reply(name, ok, flow.room_status())
            if choose and ok and parent and self.instance_for_player(player) is inst:
                entry = self.world.scenes.entrance(child)
                dungeon_interactions.leave(flow, pid)
                await self.world.visits.dungeon_transfer(
                    player, child, inst.space_id, entry['entrance'], entry['yaw'], 'dungeon_room_enter')
                await flow.send_snapshot_locked(self.world, inst, player)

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
        from hjyy.entities.avatar_members import imp_bot_leader
        await imp_bot_leader.refresh(self, inst)

    async def _finish_dungeon(self, inst):
        if (inst.destroyed or inst.flow is None or not inst.flow.ready_for_clear()
                or not inst.boss_numbers or not set(inst.boss_numbers) <= inst.settled_bosses):
            return
        if inst.finish_at is None:
            guide = self.world.tw.get('instance_guide', inst.spaceno)
            countdown = guide.get('reward_finish_count_down')
            if countdown is None:
                # Higher difficulties use the actual delayed OVER event.
                countdown = min((max(0, due - inst.flow.last_now)
                                 for due, _, i in inst.flow.scheduled
                                 if inst.flow.events[i]['No'] == dungeon_flow.OVER), default=0)
            inst.finish_at = time.monotonic() + countdown
            inst.clear_time = int(time.time())
            # Eligibility is frozen at the actual clear, including reconnects
            # during distribution. Late arrivals never receive a free clear.
            inst.clear_pending = self._present_members(inst)
            # A teammate may be outside with a temporary return ticket.
            for pid in tuple(inst.departed):
                player = self._online_player(inst, pid)
                if player is not None:
                    try:
                        async with player.lock:
                            await inst.flow.withdraw_return_info_locked(self.world, inst, player)
                    except (ConnectionError, OSError, TimeoutError, MoveError):
                        continue  # A broken outside link cannot block clear payments.
        for pid in sorted(inst.clear_pending):
            player = self._online_player(inst, pid)
            if player is not None:
                await self._commit_clear(player, inst)

    def _letter(self, inst, character_id, tag, reward):
        return self._letter_fields(inst.spaceno, inst.space_id, character_id, tag, reward)

    def _letter_fields(self, scene, space, character_id, tag, reward):
        tpl = self.world.tw.get('fuben_emails', 1)
        guide = self.world.tw.get('instance_guide', scene)
        try:
            content = str(tpl['content']).format(
                instance=guide.get('instance_name', ''), level=guide.get('level_limit', 0))
        except (KeyError, IndexError):
            content = str(tpl.get('content', ''))
        return dict(etype=mail.SYS_EMAIL, title=tpl['title'], content=content,
                    sender=tpl['sender'], sender_npc=tpl.get('sender_npc', 0),
                    template_no=tpl.get('id', 1), reward=reward,
                    expire_days=tpl.get('remind_day', 30), source='dungeon',
                    idempotency_key=f'dungeon:{space.hex()}:{character_id.hex()}:{tag}')

    def _prepare_letter(self, inst, owner, tag, reward):
        return mail.prepare_record(self.world.tw, owner, **self._letter(inst, owner, tag, reward))

    async def _send_dungeon_mail(self, player, inst, *, reward, tag, character_id=None):
        owner = character_id if character_id is not None else player.session.char.id
        return await mail.mail_service.send_mail(
            self.world.app, owner, **self._letter(inst, owner, tag, reward))

    async def _send_rpc(self, player, rpc_name, args):
        if (player.session.state != 'IN_GAME'
                or self.world.players.get(player.actor.guid) is not player):
            return
        try:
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
                # Never expose server-only period stamps or unrelated kill counters.
                counts = {}
                if inst is not None:
                    for no in inst.boss_numbers:
                        count = self._reward_count(target, self._counter_key(inst, no),
                                                   period_kind(world.tw, inst.spaceno))
                        if count:
                            counts[str(no)] = count
                boss_reward[world.app.codec.text(target.session.char.id)] = counts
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
                try:
                    await self.tick(time.monotonic(), time.time())
                except sqlite3.OperationalError as exc:
                    # A transient SQLite write failure must not permanently
                    # stop all dungeon clocks or consume a pending drop.
                    self.world.app.gaps.error(exc)
                    await asyncio.sleep(1)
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
        for inst in list(self.instances.values()):
            await self._preserve_personal(inst)
            if isinstance(inst.flow, dungeon_flow.DungeonFlow):
                inst.flow.clear_walls()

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
            if inst.members:
                await self._update_roster(inst)
            for (pid, tag), (number, reward, index) in list(inst.pending_personal.items()):
                if number not in inst.payouts and self._online_player(inst, pid) is not None:
                    await self._pay_member(inst, pid, number, reward, tag, index)
            if inst.clear_pending:
                await self._finish_dungeon(inst)
            # Roll timeouts.
            expired = [rs for rs in inst.active_rolls.values() if not rs.settled and now_mono >= rs.timeout_at]
            if expired:
                await self._settle_rolls(inst, expired, timeout=True)
            # Instance duration expiry.
            if now_wall >= inst.expires_at and not inst.active_rolls and not inst.settling:
                await self._destroy_instance(inst, notify=True)
                continue

            # A boss stays in the encounter ledger after its display timeout.
            expire_corpses(inst.monsters.values(), now_wall)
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

            # The OVER notification closes the countdown and dispatches
            # E_DUNGEON_OVER in the old world (handler:306–307). Do not tear
            # down that view in the frame which delivered it. A voluntary
            # apply_quit_space is still valid before the next cleanup tick.
            if inst.finish_at is not None and now_mono >= inst.finish_at and not inst.active_rolls:
                if flow is not None and (flow.ended_at is None or now_mono <= flow.ended_at):
                    continue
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
                elif (now_mono - inst.empty_since >= EMPTY_GRACE_SECONDS
                      and not inst.active_rolls and not inst.settling):
                    await self._destroy_instance(inst, notify=True)
            else:
                inst.empty_since = None

    async def _expire_vote(self, vote):
        await self._cancel_entry_vote(vote, ERR_ENTER_SPACE_OF_VOTE_TIMEOUT)

    def _present_members(self, inst):
        present = set()
        roster = self._sync_roster(inst) if inst.members else set()
        for pid in inst.members:
            if pid in inst.departed or pid not in roster or not inst.member_online.get(pid, True):
                continue
            p = self._online_player(inst, pid)
            if p is None or p.pending or not self._in_copy(inst, p):
                continue
            present.add(pid)
        inst.members_in_space = set(present)
        return present

    async def _track_boss_and_wipe(self, inst, present):
        alive_bosses = []
        in_combat = False
        for no, actor in list(inst.boss_actors.items()):
            if actor.body.retired and actor.body.died is None:
                continue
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
                    if (player is not None and not player.pending
                            and player.actor.body.spaceno == actor.body.point.scene
                            and actor.guid in player.view.members):
                        await self._send_rpc(player, 'rpc_boss_stage_changed',
                                             (no, False, stage))
        inst.boss_in_combat = bool(in_combat and alive_bosses)

        if inst.wipe_in_progress or not present or inst.finish_at is not None:
            return
        players = [p for pid in present if (p := self._online_player(inst, pid)) is not None]
        if players and all(p.combat.dead for p in players):
            inst.wipe_in_progress = True
            self._schedule_coro(self._reset_wipe(inst))

    async def _reset_wipe(self, inst):
        """Reset surviving bosses to full HP and revive all members at entrance/save point."""
        from . import dungeon_mechanics
        try:
            if inst.flow is not None:
                inst.flow.used_portals.clear()
            for mob in list(inst.boss_actors.values()):
                await dungeon_mechanics.clear(self.world, inst, mob)
            for key in list(inst.summons):
                _retire_wave(inst, key)
            for actor in inst.monsters.values():
                body = actor.body
                if body.died is not None or body.retired:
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

            pids = self._present_members(inst)
            for pid in pids:
                p = self._online_player(inst, pid)
                if p is None or p.session.state != 'IN_GAME':
                    continue
                try:
                    async with p.lock:
                        if not p.combat.dead or p.pending or self.instance_for_player(p) is not inst:
                            continue
                        xyz, yaw = self._wipe_spawn_point(inst, p)
                        await self._revive_at_point_locked(p, xyz, yaw)
                        inst.departed.discard(p.session.entity.wire_id)
                        inst.members_in_space.add(p.session.entity.wire_id)
                except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                    continue
        finally:
            inst.wipe_in_progress = False

    def _wipe_spawn_point(self, inst, player=None):
        # Never use stale saves from a different scene, member or private copy.
        if player and player.actor.body.spaceno != inst.spaceno and self._in_copy(inst, player):
            child = self.world.scenes.entrance(player.actor.body.spaceno)
            return child['entrance'], child['yaw']
        return inst.flow.spawn_point(inst) if inst.flow else (inst.entrance, inst.orientation)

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
        from hjyy.entities.player_avatar import apply_local_pose_locked
        world.visits.cancel_arrival(player)
        await apply_local_pose_locked(world, player, tuple(map(float, xyz)), yaw, time.monotonic(),
                                      source='dungeon_revive')
        actor.sync(sync_event('Revive'), dict(pos=list(xyz), yaw=float(yaw)))
        async with movement_delivery(player.session):
            await world.flush_owner(player)
        await world.app.db.delivered(receipt)

    # ------------------------------------------------------ leave/offline hooks
    def on_player_offline(self, player):
        pid = player.session.entity.wire_id
        for (member, _), vote_id in list(self._player_votes.items()):
            vote = self.pending_votes.get(vote_id)
            if member == pid and vote is not None and not vote.deciding:
                vote.deciding = True
                self._schedule_coro(self._cancel_entry_vote(vote, ERR_ENTER_SPACE_ONE_MEMBER_NOT_IN_WORLD))
        for inst in self.instances.values():
            if pid in inst.members and not inst.destroyed:
                inst.member_online[pid] = False
                inst.members_in_space.discard(pid)
                if inst.flow:
                    from . import dungeon_interactions
                    dungeon_interactions.leave(inst.flow, pid)
        try:
            from hjyy.entities.avatar_members import imp_bot_leader
            imp_bot_leader.on_player_offline(self.world, player)
        except Exception:
            pass

    async def _cancel_entry_vote(self, vote, code):
        self.pending_votes.pop(vote.vote_id, None)
        self._release_vote(vote)
        for m in vote.members:
            await self._close_vote_for(vote, m)
        for m in vote.members:
            p = self.world.players.get(m.actor.guid)
            if p is m and code:
                await self._send_rpc(p, 'rpc_enter_space_back', (vote.spaceno, code, {}))

    async def _destroy_instance(self, inst, *, notify=False):
        from . import dungeon_mechanics
        if inst.destroyed:
            return
        while inst.pending_personal:
            await self._preserve_personal(inst)
            if inst.destroyed:
                return
        inst.destroyed = True
        if isinstance(inst.flow, dungeon_flow.DungeonFlow):
            inst.flow.clear_walls()
        self.instances.pop(inst.space_id, None)
        if inst.team_id is not None and self.by_team.get(inst.team_id.hex()) == inst.space_id:
            self.by_team.pop(inst.team_id.hex(), None)
        for pid in list(inst.members.keys()):
            p = self._online_player(inst, pid)
            if p is None:
                continue
            try:
                async with p.lock:
                    if self._in_copy(inst, p):
                        await self._leave_instance_locked(p, inst, reason='dungeon_destroy')
                    elif inst.flow:
                        await inst.flow.withdraw_return_info_locked(self.world, inst, p, notify=notify)
            except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
                continue
        try:
            from hjyy.entities.avatar_members import imp_bot_leader
            await imp_bot_leader.stop_for_instance(self.world, inst, reason='dungeon_destroy')
        except Exception:
            pass
        for actor in inst.boss_actors.values():
            await dungeon_mechanics.clear(self.world, inst, actor)
            boss_ai.reset(actor.body)
        inst.monsters.clear()
        inst.objects = SceneActors()
        inst.summons.clear()
        inst.by_serial.clear()
        inst.boss_actors.clear()
        inst.active_rolls.clear()

    # --------------------------------------------------------------- AOI hooks
    def candidates_for(self, player):
        inst = self.instance_for_player(player)
        if inst is None or inst.destroyed:
            return None
        owners = inst.flow.room_owners if inst.flow is not None else {}
        mobs = instances_visible(inst.monsters.values(), player, inst.space_id, owners)
        result = {mob.guid: mob for mob in mobs}
        if inst.flow is not None:
            result.update((actor.guid, actor)
                          for actor in inst.objects.candidates(self.world, inst, player))
        for other in self.world.players.values():
            if (other is not player and not other.pending
                    and other.actor.body.spaceno == player.actor.body.spaceno
                    and self._in_copy(inst, other)
                    and other.session.entity.wire_id in inst.members
                    and other.session.entity.wire_id not in inst.departed
                    and other.session.entity.wire_id in inst.members_in_space):
                result[other.actor.guid] = other.actor
        return result

    def private_monster_pool(self, inst):
        return [actor for actor in inst.monsters.values() if not actor.body.retired]
