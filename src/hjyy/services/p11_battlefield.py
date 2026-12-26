"""TW 63.1.1.79 local PvP rooms. server-only draft.

FairLunjianService:186, BattleFieldService:813, BattleFieldNewService:827,
BattleMobaService:594 and MatchService:24 send a mode or match id, never a
roster, score, kill, timer, reward, win or rank. Client result/report RPCs
are not used as verdicts. The combat entry validates cast, cue, distance and
subscriptions before resolve_hit. As in lunjian_battle, HP and battle buffs
belong to the room. Death never overwrites the persistent character.

SERVER_DRAFT_POLICY: no external matchmaking, AI substitutes, global ranks
or season mail. Without a full local pool, allow equal smaller sides after
the configured wait. Empty matches, incomplete loads and walks out give no
credit. Verdict rows are immutable; claim markers share the character commit.
"""
import asyncio
from bisect import bisect_left
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
import json
import math
import time
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.storage import guild as store
from hjyy.sync import p11_pvp_guild as props
from hjyy.sync.adventure import COLLECTED
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE_VERSION
from hjyy.sync.schema import View
from . import battle_effects, battle_math, day_play, lunjian, lunjian_battle
from . import p11_fair_lunjian as fair, p11_treasure_guild_war as treasure, p11_schedule
from .monsters import MonsterPoint
from .movement import MoveError, movement_delivery
from .p11_fair_lunjian import Reject, require
from .visibility import Actor, Stationary

SCHEMA = fair.SCHEMA + """
CREATE TABLE IF NOT EXISTS p11_results(
    battle TEXT NOT NULL, pid BLOB NOT NULL, verdict TEXT NOT NULL,
    settled INTEGER NOT NULL DEFAULT 0, reward TEXT, claimed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(battle,pid)
);
CREATE INDEX IF NOT EXISTS p11_outstanding ON p11_results(pid,claimed);
"""

OLD, NEW, MOBA, CHIJI = 'battlefield', 'battlefield_new', 'battlefield_moba', 'chiji'
FIELDS = (OLD, NEW, MOBA)
PLAY = {OLD: 25, NEW: 314, MOBA: 272, CHIJI: 124}
MAP = {OLD: 1, NEW: 3, MOBA: 2}
GROUND = 'battle_grounds_config'
POLL = .2
# BattleMobaService.sys_d:115/get_stuck_pos:680: zhulu_time[1].scene_no;
# the two end points are spaces.s24001.navipoint[1,3]. No inferred siege lane.
ZHULU = 24001
ZHULU_ENTRY = {1: (385.4173, 6.8401, 119.3535), 2: (379.4265, 6.4234, 431.1228)}
# MatchService.start_match:24 -> match_param[10]: 12 groups of up to 5.
GROUND_LIMIT, GROUND_SIZE, GROUND_WAIT = 12, 5, 30
LOADING, PREPARE, FIGHT, ENDED, VOID, DONE = (
    'loading', 'prepare', 'fight', 'ended', 'void', 'done')


@dataclass(eq=False)
class Entry:
    key: str
    group: object
    peers: tuple
    epochs: tuple
    band: int
    queued: float
    tid: bytes = b''


@dataclass(eq=False)
class Member:
    raw: bytes
    wire: bytes
    player: object
    base: dict
    camp: int
    origin: tuple
    attrs: dict
    score: int
    wei: int
    tid: bytes
    hp: int
    epoch: int | None = None
    left: bool = False
    respawn: float = 0
    kills: int = 0
    fires: int = 0
    assists: int = 0
    hits: dict = field(default_factory=dict)
    damage: int = 0
    rank: int = 0
    died: float = 0
    effects: dict = field(default_factory=dict)
    available: dict = field(default_factory=dict)
    selected: set = field(default_factory=set)
    carried: int = 0
    channel: tuple | None = None
    bag: dict = field(default_factory=dict)
    capacity: int = 0
    cooldowns: dict = field(default_factory=dict)
    flying: bool = False
    last_position: tuple = ()
    revision: int = -1

    @property
    def maximum(self):
        return int(self.attrs['HP_MAX'])


@dataclass(eq=False)
class Room:
    raw: bytes
    key: str
    scene: int
    created: float
    members: dict
    phase: str = LOADING
    starts: float = 0
    deadline: float = 0
    last_tick: float = 0
    end: int = 0
    winner: int = 0
    activity: bool = False
    score: dict = field(default_factory=lambda: {1: 0, 2: 0})
    fires: dict = field(default_factory=dict)
    fire_refresh: dict = field(default_factory=dict)
    points: dict = field(default_factory=dict)
    buffs: dict = field(default_factory=dict)
    buff_refresh: dict = field(default_factory=dict)
    bosses: dict = field(default_factory=dict)
    boss_spawned: bool = False
    boxes: dict = field(default_factory=dict)
    centers: list = field(default_factory=list)
    revision: int = 0
    notices: list = field(default_factory=list)
    results: dict = field(default_factory=dict)
    returned: set = field(default_factory=set)

    def touch(self, event=None, **payload):
        self.revision += 1
        if event:
            self.notices.append((event, payload))

    def side(self, camp):
        return [m for m in self.members.values() if m.camp == camp]

    def alive(self):
        return {m.camp for m in self.members.values() if m.hp > 0 and not m.left}


@dataclass(eq=False)
class Hub:
    world: object
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    queue: dict = field(default_factory=dict)
    rooms: dict = field(default_factory=dict)
    by_pid: dict = field(default_factory=dict)
    invites: dict = field(default_factory=dict)
    task: asyncio.Task | None = None

    def ensure_loop(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._loop(), name='p11-local-pvp')

    async def _loop(self):
        while self.queue or self.rooms:
            try:
                await tick(self.world)
            except Exception as exc:
                self.world.app.gaps.error(exc)
            await asyncio.sleep(POLL)


def state(world):
    hub = getattr(world, '_p11_pvp', None)
    if hub is None:
        world._p11_pvp = hub = Hub(world)
    return hub


async def close(world):
    hub = getattr(world, '_p11_pvp', None)
    if hub and hub.task:
        hub.task.cancel()
        await asyncio.gather(hub.task, return_exceptions=True)
    if hub:
        # App closes the loop before SQLite. Preserve a terminal hit that
        # landed between scheduler ticks, without completing unfinished rooms.
        for room in hub.rooms.values():
            if room.phase == ENDED:
                await _reserve_room(world, room)
        del world._p11_pvp


def _live(world, player):
    return (player is not None and world.players.get(player.actor.guid) is player
            and player.session.state == 'IN_GAME')


def _present(world, room, member):
    player = member.player
    return (_live(world, player) and not player.pending and not member.left
            and player.session.char.id == member.raw and player.space_id == room.raw
            and player.view.epoch == member.epoch and player.actor.body.spaceno == room.scene)


def busy(world, player):
    hub = getattr(world, '_p11_pvp', None)
    return bool(hub and (player.session.char.id in hub.queue or player.session.char.id in hub.by_pid))


def battle_for(world, player):
    hub = getattr(world, '_p11_pvp', None)
    if hub and player is not None:
        raw = player.session.char.id
        room = hub.by_pid.get(raw)
        if room and room.members[raw].player is player and not room.members[raw].left:
            return room
    return None


def _scene(tw, key):
    if key in fair.MODES:
        return tw.get('pvp_battle', fair.PROFILES[key])['match_space_no']
    if key == MOBA:
        return ZHULU
    if key == CHIJI:
        return tw.get(GROUND, 1)['space_id']
    return tw.get(key + '_space', 1)['battle_space_no']


def supported(tw, number):
    # Scene 1005 is shared with ordinary 论剑 and already handled by Visits.
    return bool(tw and GROUND in getattr(tw, 'rows', {})
                and any(number == _scene(tw, key) for key in PLAY))


def candidates_for(world, scene_id, viewer):
    room = battle_for(world, viewer)
    if room is None or scene_id != room.scene:
        return {} if supported(world.tw, scene_id) else None
    if not _present(world, room, room.members[viewer.session.char.id]):
        return {}
    actors = {m.player.actor.guid: m.player.actor for m in room.members.values()
              if m.player is not viewer and _present(world, room, m)}
    for group in (room.points, room.bosses, room.boxes):
        actors.update((actor.guid, actor) for actor in group.values())
    return actors


def on_player_offline(world, player):
    hub = getattr(world, '_p11_pvp', None)
    if not hub:
        return
    room = battle_for(world, player)
    if room:
        member = room.members[player.session.char.id]
        member.last_position = tuple(player.actor.body.position)
        member.channel = None
        member.epoch = None
        member.player = None
        room.touch()
    # The queue poll invalidates the whole party, including connected peers.
    if hub.queue or room:
        hub.ensure_loop()


def _play(tw, key):
    return fair.play(tw, key) if key in fair.MODES else PLAY[key]


def _root(key):
    return fair.ROOT if key in fair.MODES else key


def _event(key, event, data, error=0):
    if key == CHIJI:
        return 'chiji_do_event', dict(event=event, errcode=error, data=data)
    return _root(key) + '_do_event', dict(event=event, errcode=error, data=data)


def _match_event(tw, key, phase, error=0, **data):
    if key == CHIJI:
        data['match_id'] = tw.get(GROUND, 1)['match_id']
        return 'match_rpc_event', error, dict(event=phase, data=data)
    if key in fair.MODES:
        phase = {1: 2, 2: 1, 3: 3}[phase]
        data['map_pvp_type'] = key
    return _event(key, phase, data, error)


async def _push(world, player, *frames):
    if _live(world, player):
        async with movement_delivery(player.session):
            await world.flush_owner(player)
            for frame in frames:
                await player.session.reply(*frame)


async def _write(world, player, callback, *, operation=None, extra=None):
    receipt = await world.change_locked(player, operation or uuid4().hex, callback,
                                        extra_commit=extra)
    await world.app.db.delivered(receipt)


def _party(world, player):
    wire = player.session.entity.wire_id
    group = world.teams.by_member.get(wire)
    if group is None:
        return None, (player,)
    require(group.leader == wire, fair.NOT_LEADER)
    require(len(group.slots) == fair.CAPACITY, fair.TEAM_SIZE)
    peers = tuple(world.teams.active(pid) for pid in group.slots if pid)
    require(all(peers) and player in peers and len({p.session.char.id for p in peers}) == len(peers),
            fair.NO_TEAM)
    return group, peers


def _band(tw, key, level):
    if key in fair.MODES:
        return lunjian.level_map(tw, level)
    return next((i for i, row in tw.rows['battlefield_level_map'].items()
                 if row['min_level'] <= level <= row['max_level']), None)


def _window(tw, key, size, now):
    local = datetime.fromtimestamp(now, day_play.TZ)
    if key == CHIJI:
        start, end = tw.get(GROUND, 1)['close_time'][:3], tw.get(GROUND, 1)['close_time'][3:]
        return not start <= (local.hour, local.minute, local.second) < end
    if not p11_schedule.active_window(tw, PLAY[key], now):
        return False
    cfg = tw.get(NEW if key == MOBA else key, 1)
    # SERVER_DRAFT_POLICY: use the common battlefield clock for local 逐鹿.
    # BattleMobaService:594 and the two field match panels gate party matches at 20.
    return (size == 1 or local.hour >= 20) and (
        cfg['begin_time'] <= (local.hour, local.minute) < cfg['end_time'])


def _check(world, key, group, peers, now, *, queued=False):
    tw = world.tw
    ordinary = lunjian_battle.peek(world)
    bases = []
    for p in peers:
        require(_live(world, p) and not p.pending and not p.combat.dead
                and not p.combat.in_battle and lunjian.is_main_world(tw, p.actor.body.spaceno),
                fair.NOT_WORLD)
        require(queued or not busy(world, p), fair.BUSY)
        require(not ordinary or (p.actor.guid not in ordinary.queue
                                 and p.actor.guid not in ordinary.by_guid), fair.BUSY)
        require(world.teams.by_member.get(p.session.entity.wire_id) is group, fair.WRONG_TEAM)
        require(p.actor.properties.snapshot_root('attr', View.OWNER)['HP'] > 0, fair.NOT_WORLD)
        bases.append(p.actor.properties.snapshot_root('base', View.OWNER))
    if key in fair.MODES:
        require(group is None or key == fair.TEAM, fair.IN_TEAM)
        require(key == fair.SINGLE or group is not None, fair.NO_TEAM)
        fair.check_entry(tw, key, bases, now)
    else:
        for base in bases:
            reason = p11_schedule.admission(tw, {'base': base}, PLAY[key], now, party_size=len(peers))
            require(not reason, fair.LOW if reason == 'level' else fair.CLOSED)
        limit = GROUND_SIZE if key == CHIJI else tw.get(
            (NEW if key == MOBA else key) + '_space', 1)['team_match_max']
        require(1 <= len(peers) <= limit, fair.TEAM_SIZE)
        require(_window(tw, key, len(peers), now), fair.CLOSED)
    bands = {_band(tw, key, b['level']) for b in bases}
    require(len(bands) == 1 and None not in bands, fair.TEAM_TYPE)
    return bands.pop()


def _queued(world, entry, now):
    try:
        leader = next((p for p in entry.peers if entry.group is None or
                       p.session.entity.wire_id == entry.group.leader), None)
        if not leader or _party(world, leader) != (entry.group, entry.peers):
            return False
        if entry.epochs != tuple(p.view.epoch for p in entry.peers):
            return False
        return entry.band == _check(world, entry.key, entry.group, entry.peers, now, queued=True)
    except Reject:
        return False


async def _flags(world, entry, queued):
    key = entry.key
    for player in entry.peers:
        async with player.lock:
            if not _live(world, player):
                continue

            def mutate(data):
                root = _root(key)
                props.clear_room(data, root)
                if queued:
                    if key == CHIJI:
                        data['match']['match_dict'] = {world.tw.get(GROUND, 1)['match_id']: int(entry.queued)}
                    else:
                        data[root].update(is_in_map=1, match_time=int(entry.queued))
                        if key in fair.MODES:
                            data[root]['map_pvp_type'] = key
                return b'p11-queue'

            await _write(world, player, mutate)
            await _push(world, player, _match_event(world.tw, key, 1 if queued else 2))


def _drop(hub, entry):
    for player in entry.peers:
        pid = player.session.char.id
        if hub.queue.get(pid) is entry:
            del hub.queue[pid]


async def enqueue(world, player, key, now):
    hub = state(world)
    group, peers = _party(world, player)
    _check(world, key, group, peers, now)
    tid = b''
    if key == fair.TEAM:
        row = await world.app.db.chat(fair.roster, player.session.char.id)
        require(row, fair.NO_CLUB)
        require(all(p.session.char.id in {r[0] for r in row[3]} for p in peers), fair.WRONG_TEAM)
        tid = row[0]
    for p in peers:
        # Finish older durable results before taking a pre-match rating.
        async with p.lock:
            await _recover_results(world, p)
    band = _check(world, key, group, peers, now)
    entry = Entry(key, group, peers, tuple(p.view.epoch for p in peers), band, now, tid)
    for p in peers:
        hub.queue[p.session.char.id] = entry
    try:
        await _flags(world, entry, True)
    except BaseException:
        _drop(hub, entry)
        await _flags(world, entry, False)
        raise
    hub.ensure_loop()


async def cancel(world, player, key):
    hub = state(world)
    entry = hub.queue.get(player.session.char.id)
    require(entry and player in entry.peers and key == entry.key, fair.NOT_QUEUED)
    _drop(hub, entry)
    await _flags(world, entry, False)


def _select(tw, entries, now):
    """Keep each squad intact. No greedy split that strands an odd-sized group."""
    head = entries[0]
    if head.key in fair.MODES:
        for other in entries[1:]:
            if not head.tid or head.tid != other.tid:
                return [(1, head), (2, other)]
        return []
    if head.key == CHIJI:
        if len(entries) < 2 or len(entries) < GROUND_LIMIT and now - head.queued < GROUND_WAIT:
            return []
        return list(zip(tw.get(GROUND, 1)['camp_id'], entries[:GROUND_LIMIT]))
    cfg = tw.get('battlefield_map', MAP[head.key])
    cap = cfg['team_num']
    choices = {(len(head.peers), 0): [(1, head)]}
    for entry in entries[1:]:
        size = len(entry.peers)
        for (a, b), path in list(choices.items()):
            for side, pair in ((1, (a + size, b)), (2, (a, b + size))):
                if max(pair) <= cap:
                    choices.setdefault(pair, path + [(side, entry)])
        if (cap, cap) in choices:
            return choices[cap, cap]
    if now - head.queued >= cfg['pool_1_wait_time']:
        for n in range(cap - 1, 0, -1):
            if (n, n) in choices:
                return choices[n, n]
    return []



def _spawn(tw, room, member, *, revive=False):
    side = str(member.camp)
    if room.key in fair.MODES:
        pos = tw.get('pvp_battle', fair.PROFILES[room.key])['pos_' + side]
        return pos[:3], float(pos[3])
    if room.key in (OLD, NEW):
        space = tw.get(room.key + '_space', 1)
        serial = space[('revive_pos_' if revive else 'pos_') + side]
        return tw.get(f'spaces.s{room.scene}.navipoint', serial)['position'], space['direction_' + side]
    yaw = float(tw.get('scene_info', room.scene).get('orientation', 0))
    if room.key == CHIJI:
        pos = tw.get('spaces.s4006.navipoint', 2)['position']
        require((pos[0], pos[2]) == tw.get(GROUND, 1)['start_point'])
        return pos, yaw
    return ZHULU_ENTRY[member.camp], yaw


def _assemble(world, key, selected, now):
    tw = world.tw
    scene = _scene(tw, key)
    tw.get('scene_info', scene)
    room = Room(new_id(), key, scene, now, {})
    level = min(p.actor.body.level for _, e in selected for p in e.peers)
    pool = fair.teji_pool(tw) if key in fair.MODES else {}
    for camp, entry in selected:
        for peer in entry.peers:
            body = peer.actor.body
            raw = peer.session.char.id
            attr = battle_math.player_attrs(peer.actor)
            base = peer.actor.properties.snapshot_root('base', View.OWNER)
            # SERVER_DRAFT_POLICY: fair, 平起 and 剑冢 use normalized templates.
            normalized = key in (*fair.MODES, NEW, CHIJI)
            attrs = fair.normalized(tw, base, level) if normalized else attr
            if key in fair.MODES:
                ledger = peer.actor.properties.snapshot_root('p11_pvp', View.STORE)
                rating = fair.current_stats(ledger, key, entry.tid).get(
                    'score', tw.get('lunjian', 1)['init_score'])
            else:
                rating = peer.actor.properties.snapshot_root(key, View.OWNER)['season_score']
            origin = body.spaceno, tuple(body.position), float(body.yaw)
            member = Member(raw, peer.session.entity.wire_id, peer, base, camp, origin, attrs,
                            rating, int(attr.get('XIUWEI', 0)), entry.tid or raw,
                            int(attrs['HP_MAX']), available=pool.copy())
            if key == CHIJI:
                member.capacity = tw.get(GROUND, 1)['bag_init_num']
                member.flying = True
            room.members[raw] = member
    if key in (OLD, NEW):
        _objectives(world, room)
    if key == CHIJI:
        cfg = tw.get(GROUND, 1)
        # SERVER_DRAFT_POLICY: concentric safe zones about the archived start.
        room.centers = [list(cfg['start_point']) for _ in cfg['circle_radius']]
        _medicine_chest(world, room)
    world.visits.instances.setdefault(scene, new_id())
    return room


def _sides(room, member):
    mine, others = room.side(member.camp), [m for m in room.members.values() if m.camp != member.camp]
    return dict(battle_pids=[m.wire for m in mine], battle_to_pids=[m.wire for m in others],
                battle_hostnums=[m.base['server_hostnum'] for m in mine],
                battle_to_hostnums=[m.base['server_hostnum'] for m in others])


def _projection(tw, room, member):
    """Build a detached patch before the character worker receives it."""
    key = room.key
    sides = _sides(room, member)
    if key in fair.MODES:
        cfg = tw.get('pvp_battle', fair.PROFILES[key])
        duel = dict(**sides, is_in_map=0, match_time=0, map_pvp_type=key, is_in_fair_lunjian=True,
                    battle_idx=member.camp, wei=member.wei, battle_tid=member.player.session.app.codec.wire(
                        member.tid), teji=member.available.copy() if room.phase == PREPARE else {})
        arena = dict(is_in_prepare=room.phase == PREPARE, is_in_battle=room.phase == FIGHT,
                     arena_type=fair.ROOT, prepare_end_time=int(room.starts), pos_idx=member.camp,
                     team_pids=sides['battle_pids'], battle_round=cfg['rounds'],
                     battle_time=cfg['per_round_time'], round_end=int(room.deadline))
        return {fair.ROOT: duel, 'arena': arena}
    if key == CHIJI:
        participants = room.members.values()
        cfg = tw.get(GROUND, 1)
        # chiji_stuffs_data uses stable per-item string keys for temporary stacks.
        bag = {str(no): dict(No=no, wrap_count=count, index=i)
               for i, (no, count) in enumerate(member.bag.items())}
        phase = 'wait' if room.phase == LOADING else 'before' if room.phase == PREPARE else (
            'suoquan' if room.last_tick - room.starts >= cfg['circle_time'][0][0] else 'battle')
        ground = dict(camp_id=member.camp, state=phase, is_in_chiji=True,
                      is_in_feiting=member.flying, fake_dead=False, kill_num=member.kills,
                      feiting_begin_time=int(room.starts - cfg['wait_time']) if room.starts else 0,
                      live_num=sum(m.hp > 0 and not m.left for m in participants),
                      feiting_num=sum(m.flying for m in participants), center_pos=deepcopy(room.centers),
                      bag_capacity=member.capacity, chiji_stuffs_data=bag, route_id=0)
        return {CHIJI: ground, 'match': dict(match_dict={}, match_idx=member.camp,
                                             battle_pids=sides['battle_pids'],
                                             battle_to_pids=sides['battle_to_pids'])}
    common = dict(**sides, is_in_map=0, match_time=0)
    if key == MOBA:
        return {key: common}
    cfg = tw.get(key, 1)
    players = room.members.values()
    fire = {m.wire: m.fires * cfg['collected_score'] for m in players}
    common.update(is_in_battle=int(room.phase == FIGHT), battlefield_idx=member.camp,
                  battlefield_id=room.scene, prepare_end_time=int(room.starts),
                  kill_num=member.kills, buffs=room.buffs.copy(), fire_scores=fire,
                  person_scores={m.wire: fire[m.wire] + m.kills * cfg['kill_score'] for m in players},
                  person_nicknames={m.wire: m.base['nickname'] for m in players},
                  person_schools={m.wire: m.base['school'] for m in players},
                  person_body_types={m.wire: m.base['body_type'] for m in players},
                  effective_buffs={no: int(fx.start + fx.duration) for no, fx in member.effects.items()})
    if key == OLD:
        common.update(has_boss=int(bool(room.bosses)), fire_state=room.fires[1])
    else:
        common.update(fire_state_new=room.fires.copy())
    return {key: common}


async def _sync_locked(world, room, member):
    patch = _projection(world.tw, room, member)
    revision = room.revision

    def mutate(data):
        for name, changes in patch.items():
            data[name].update(changes)
        return b'p11-battle'

    await _write(world, member.player, mutate)
    member.revision = revision


async def _transfer_locked(world, room, member, *, reconnect=False, revive=False):
    player = member.player
    xyz, yaw = _spawn(world.tw, room, member, revive=revive)
    if reconnect and member.last_position:
        xyz = member.last_position
    await _sync_locked(world, room, member)
    if not revive:
        await _push(world, player, _match_event(world.tw, room.key, 3, idx=member.camp,
                                                 space_no=room.scene))
    await world.visits.story_transfer(player, room.scene, xyz, yaw, 'p11-enter',
                                      space_id=world.app.codec.wire(room.raw))
    member.epoch = player.view.epoch
    member.last_position = tuple(xyz)


async def _open(world, selected, now):
    hub = state(world)
    room = _assemble(world, selected[0][1].key, selected, now)
    for _, entry in selected:
        _drop(hub, entry)
    hub.rooms[room.raw] = room
    for raw in room.members:
        hub.by_pid[raw] = room
    try:
        for m in room.members.values():
            p = m.player
            require(p is not None, fair.NOT_WORLD)
            async with p.lock:
                require(_live(world, p) and m.player is p and not p.pending, fair.NOT_WORLD)
                await _transfer_locked(world, room, m)
    except (MoveError, Reject, OSError):
        room.phase = VOID
    except Exception:
        room.phase = VOID
        raise
    return room


def _prepare(world, room, now):
    tw = world.tw
    if room.key in fair.MODES:
        cfg = tw.get('pvp_battle', fair.PROFILES[room.key])
        warmup, duration = cfg['prepare_time'], cfg['per_round_time']
        room.touch(3, prepare_list={m.wire: 1 for m in room.members.values()})
    elif room.key == CHIJI:
        warmup = tw.get(GROUND, 1)['wait_time']
        duration = tw.get('scene_info', room.scene)['duration'] - warmup
        room.touch(3, state='before')
    else:
        if room.key == MOBA:
            # zhulu_time[1].time_start. Locked scene duration bounds the match.
            warmup = 20
            duration = tw.get('scene_info', room.scene)['duration'] - warmup
        else:
            cfg = tw.get(room.key, 1)
            warmup, duration = cfg['prepare_during'], cfg['battle_time']
        room.touch(4, space_no=room.scene)
    room.starts = room.last_tick = now + warmup
    room.deadline = room.starts + duration
    room.phase = PREPARE


def _begin(world, room):
    room.phase = FIGHT
    if room.key in fair.MODES:
        cfg = world.tw.get('pvp_battle', fair.PROFILES[room.key])
        for member in room.members.values():
            fair.activate(world.tw, room, member)
        room.touch(2, barrier=list(cfg['barrier']))
        room.touch(1, pids=[m.wire for m in room.members.values()])
    elif room.key == CHIJI:
        room.touch(4, state='battle')
    else:
        if room.key != MOBA:
            room.touch(7, barrier=list(world.tw.get(room.key + '_space', 1)['barrier']))
        room.touch(6, begin_time=int(room.starts))


def _notice(room, member, event, payload):
    if room.key in fair.MODES:
        # ArenaService.arena_do_event:212, OK=1, prepare_list is a dictionary.
        return 'arena_do_event', dict(event=event, errcode=1, data=payload)
    return _event(room.key, event, dict(payload, idx=member.camp))


async def _broadcast(world, room):
    notices, room.notices = room.notices, []
    for member in room.members.values():
        p = member.player
        if not _present(world, room, member) or not notices and member.revision == room.revision:
            continue
        async with p.lock:
            if member.player is not p or not _present(world, room, member):
                continue
            try:
                await _sync_locked(world, room, member)
                await _push(world, p, *(_notice(room, member, e, data) for e, data in notices))
            except OSError as exc:
                world.app.gaps.error(exc, p.session)



# BattleFieldService.get_submit_no_by_idx:103 and BattleFieldNewService:104
# read these entrance coordinates from spaces.s4007/s4001.collection_stuffs
# [1,8,9,14]. Only referenced entrances, never a replacement placement table.
def _beacon(world, room, index, *, dropped=None):
    space = world.tw.get(room.key + '_space', 1)
    if dropped is not None:
        no, xyz = space['fire_lost'], dropped
    elif index == space['fire_target_pos_1']:
        no, xyz = 7003, (376.4128, 2.4021, 192.9447)
    elif index == space['fire_target_pos_2']:
        no, xyz = 7005, (380.0887, 2.04, 325.0634)
    elif index == space['fire_pos']:
        no, xyz = 7008 if room.key == OLD else 7001, (419.834, 3.4706, 251.6297)
    else:
        require(index == 14 and room.key == NEW)
        no, xyz = 7007, (367.949, 3.4706, 258.3768)
    world.tw.get('collection_stuffs', no)
    entity = world.app.entity('CollectedEntity', new_id())
    fields = dict(No=no, collect_tag=index, collector_num=0)
    obj = Actor(entity, Properties(entity.guid, COLLECTED, LIVE_VERSION, fields),
                Stationary(xyz, 2.2754), index, no)
    room.points[index] = obj


def _objectives(world, room):
    tw, key = world.tw, room.key
    space = tw.get(key + '_space', 1)
    for idx in space.get('fire_no', (space['fire_pos'],)):
        room.fires[idx] = b'0'
        _beacon(world, room, idx)
    for side in ('1', '2'):
        _beacon(world, room, space['fire_target_pos_' + side])
    cfg = tw.get(key + '_buffs', 1)
    # SERVER_DRAFT_POLICY: symmetric initial buffs, reappear after refresh_time.
    numbers = cfg.get('buff_a_no', cfg['strong_buff_no'])
    available = [n for n in numbers if f'{n}_1' in tw.rows['buffs'] and n in tw.rows[key + '_effects']]
    if available:
        order = fair.RANDOM.sample(available, len(available))
        for side in ('1', '2'):
            for i, index in enumerate(cfg['buff_id_' + side]):
                tw.get(f'spaces.s{room.scene}.navipoint', index)
                room.buffs[index] = order[i % len(order)]


def _near(member, objects, cid, radius):
    require(type(cid) is bytes)
    player = member.player
    actor = next((p for p in objects.values() if p.entity.wire_id == cid), None)
    require(actor is not None and getattr(player.view.members.get(actor.guid), 'actor', None) is actor,
            fair.FAR)
    require(math.dist(actor.body.position, player.actor.body.position) <= radius, fair.FAR)
    return actor


def _start_collect(world, room, member, operation, cid, now):
    tw = world.tw
    space = tw.get(room.key + '_space', 1)
    actor = _near(member, room.points, cid, math.inf)
    cfg = tw.get('collection_stuffs', actor.template)
    _near(member, room.points, cid, cfg['mining_distance'])
    index = actor.placement
    require(not member.channel, fair.BUSY)
    require(not any(m.channel and m.channel[1] == cid for m in room.members.values()), fair.BUSY)
    if operation == 14:
        require(member.carried and index == space[f'fire_target_pos_{member.camp}'])
    else:
        require(not member.carried and index in room.fires and (actor.template == space['fire_lost'])
                == (operation == 15))
    member.channel = operation, cid, now + cfg['duration'], tuple(member.player.actor.body.position)


def _take_buff(world, room, member, index, reported, now):
    tw = world.tw
    require(type(index) is int and index in room.buffs and fair.location(reported))
    cfg = tw.get(room.key + '_buffs', 1)
    require(index in cfg['buff_id_' + str(member.camp)], fair.FAR)
    target = tw.get(f'spaces.s{room.scene}.navipoint', index)['position']
    # SERVER_DRAFT_POLICY: cap collection at the space's life-buff radius.
    radius = tw.get(room.key + '_space', 1)['life_buff_radius']
    require(math.dist(member.player.actor.body.position, target) <= radius
            and math.dist(reported, target) <= radius, fair.FAR)
    no = room.buffs.pop(index)
    battle_effects.apply(member.effects, tw, no, now, room.scene, battle=True)
    room.buff_refresh[index] = now + cfg['refresh_time'], no
    room.touch(13, buff_no=no, buff_pos_idx=index, pid=member.wire)


def _finish_collect(world, room, member, now):
    event, cid, _, _ = member.channel
    member.channel = None
    tw, key = world.tw, room.key
    cfg, space = tw.get(key, 1), tw.get(key + '_space', 1)
    actor = _near(member, room.points, cid, math.inf)
    actor = _near(member, room.points, cid, tw.get('collection_stuffs', actor.template)['mining_distance'])
    idx = actor.placement
    if event == 14:
        index = member.carried
        require(index and room.fires[index] == member.wire)
        member.carried = 0
        member.effects.pop(space['fire_buff'], None)
        member.fires += 1
        room.fires[index] = b'4' if member.camp == 1 else b'5'
        room.score[member.camp] += cfg['collected_score']
        room.fire_refresh[index] = now + cfg['fire_refresh_time']
        room.activity = True
        room.touch(10, score=room.score.copy())
    else:
        require(idx in room.fires and not member.carried)
        room.points.pop(idx)
        room.fire_refresh.pop(idx, None)
        member.carried = idx
        room.fires[idx] = member.wire
        battle_effects.apply(member.effects, tw, space['fire_buff'], now, room.scene, battle=True)
    room.touch(event, cid=cid, pid=member.wire, score=room.score.copy())


def _drop_fire(world, room, member, now):
    idx = member.carried
    if idx:
        member.carried = 0
        pos = tuple(member.player.actor.body.position) if member.player else member.last_position
        _beacon(world, room, idx, dropped=pos)
        room.fires[idx] = b'3'
        room.fire_refresh[idx] = now + world.tw.get(room.key, 1)['pickup_fire_time']
        room.touch(16, pid=member.wire, pos=list(pos))


def _field_tick(world, room, now):
    tw = world.tw
    for idx, due in list(room.fire_refresh.items()):
        if now >= due:
            room.fires[idx] = b'0'
            del room.fire_refresh[idx]
            _beacon(world, room, idx)
            room.touch()
    for idx, (due, no) in list(room.buff_refresh.items()):
        if now >= due:
            room.buffs[idx] = no
            del room.buff_refresh[idx]
            room.touch()
    cfg = tw.get(room.key + '_boss', 1)
    # SERVER_DRAFT_POLICY: show_time in minutes, one real target among decoys.
    if not room.boss_spawned and now >= room.starts + cfg['show_time'] * 60:
        real = fair.RANDOM.randrange(len(cfg['pos_random']))
        for i, pos in enumerate(cfg['pos_random']):
            no = cfg['real_boss_id' if i == real else 'other_boss_id']
            actor = MonsterPoint.template_at(tw, room.scene, i + 1, no, pos,
                                             cfg['yaw_random'][i]).create(world.app)
            room.bosses[actor.guid] = actor
        room.boss_spawned = True
        room.touch(18, show_time=int(now))


def _boss_damage(world, room, source, actor, amount, now):
    actor.body.attrs['HP'] = max(0, actor.body.attrs['HP'] - amount)
    actor.body.publish(actor)
    if actor.body.attrs['HP']:
        return
    actor.body.died = time.monotonic()
    room.bosses.pop(actor.guid, None)
    cfg = world.tw.get(room.key + '_boss', 1)
    if actor.template != cfg['real_boss_id']:
        return
    room.bosses.clear()
    opponent = 3 - source.camp
    room.score[opponent] = max(0, room.score[opponent] - cfg['score_lose'])
    for ally in room.side(source.camp):
        if ally.hp > 0:
            for no in cfg['get_buff']:
                battle_effects.apply(ally.effects, world.tw, no, now, room.scene, battle=True)
    room.activity = True
    room.touch(17, pid=source.wire, score=room.score.copy())


def _can_act(world, room, member, now):
    return (room.phase == FIGHT and room.starts <= now < room.deadline and member.hp > 0
            and not member.flying and _present(world, room, member))


def valid_party(player, actor, row):
    world = getattr(getattr(getattr(player, 'session', None), 'app', None), 'world', None)
    room = battle_for(world, player)
    if room is None:
        return None
    source = room.members[player.session.char.id]
    now = time.time()
    if not _can_act(world, room, source, now):
        return False
    party = row.get('target_party') or (0,)
    heal = row.get('type') == 6
    if actor.entity.kind == 'Monster':
        return room.bosses.get(actor.guid) is actor and 0 in party and not heal
    target = world.players.get(actor.guid)
    if target is None or target.actor is not actor or battle_for(world, target) is not room:
        return False
    dest = room.members[target.session.char.id]
    if not _can_act(world, room, dest, now):
        return False
    if dest.camp == source.camp:
        return 1 in party or 3 in party or heal or (
            source is dest and (4 in party or row.get('type') in (4, 7)))
    return 0 in party and not heal


def _attributes(world, room, member, now):
    effects = battle_effects.active(member.effects, now, room.scene, battle=True)
    return battle_effects.adjust(dict(member.attrs, HP=member.hp), effects, player_tw=world.tw)


def _dead(world, room, target, now, attacker=None):
    target.died = now
    target.hp = 0
    target.channel = None
    target.effects.clear()
    if attacker:
        attacker.kills += 1
    if room.key in FIELDS:
        if room.key == MOBA:
            # BattleMobaService.get_revive_time:536, zhulu_reborn_param[1].
            duration = min(10, 4 + (now - room.starts) * .01)
        else:
            cfg = world.tw.get(room.key, 1)
            _drop_fire(world, room, target, now)
            duration = cfg['revive_time']
            for pid, hit_time in target.hits.items():
                if attacker and pid != attacker.raw and now - hit_time <= cfg['kill_help_time']:
                    room.members[pid].assists += 1
        target.respawn = now + duration
        if attacker:
            # SERVER_DRAFT_POLICY: local 逐鹿 records player kills only.
            points = 1 if room.key == MOBA else cfg['kill_score']
            room.score[attacker.camp] += points
            room.touch(10, score=room.score.copy(), pid=attacker.wire)
    elif room.key == CHIJI:
        target.rank = 1 + sum(bool(m.hp) for m in room.members.values() if not m.left)
        if target.bag:
            _drop_box(world, room, target, target.bag.copy())
            target.bag.clear()
        room.touch(12, to_pid=target.wire, pid=attacker.wire if attacker else b'', fake_dead=False)
    target.hits.clear()
    room.touch()


def resolve_hit(world, player, targets, cast, point, now):
    """Called inside battle_hits.report, after consuming a real, validated cue.

    No await between the identity/side checks and the verdict. Never accept
    an HP value, item, elimination, damage total or target pose from the wire.
    """
    from . import battle_hits
    room = battle_for(world, player)
    wall = time.time()
    if room is None or not _can_act(world, room, room.members[player.session.char.id], wall):
        return 'p11_not_fighting'
    if not targets:
        return
    normalized = room.key in (*fair.MODES, NEW, CHIJI)
    growth = fair.normalized_skill(world.tw, cast) if normalized else cast.growth
    if not point.get('damage_pct') or growth is None:
        return 'p11_unsupported_cue'
    source = room.members[player.session.char.id]
    hits = []
    for actor in targets:
        if not valid_party(player, actor, cast.row):
            return 'p11_target'
        boss = actor.entity.kind == 'Monster'
        dest = None if boss else room.members[world.players[actor.guid].session.char.id]
        heal = cast.row.get('type') == 6
        if not boss and (dest.camp == source.camp) != heal:
            return 'p11_side'
        hit = battle_math.calculate(world.tw, 'player', _attributes(world, room, source, wall),
                                    actor.body.attrs if boss else _attributes(world, room, dest, wall),
                                    cast.row, growth, point, pvp=not boss, boss=boss)
        hits.append((actor, dest, hit))
    packets = []
    for actor, dest, hit in hits:
        amount = max(0, hit.amount)
        if dest is None:
            if actor.guid not in room.bosses:
                continue
            _boss_damage(world, room, source, actor, amount, wall)
        elif hit.heal:
            dest.hp = min(dest.maximum, dest.hp + amount)
        elif amount:
            room.activity = True
            dest.hits[source.raw] = wall
            source.damage += min(amount, dest.hp)
            dest.channel = None
            dest.hp = max(0, dest.hp - amount)
            if not dest.hp:
                _dead(world, room, dest, wall, source)
        if room.key in fair.MODES and dest is not None and dest.hp and amount:
            fair.proc(world.tw, room, source, dest, hit.heal, wall)
        packets.append(battle_hits._behit(actor, hit, cast.row))
    _decide(world, room, wall)
    battle_hits._packed(player.actor, battle_hits._attack(player.actor, point, cast.yaw), packets)



# BattleGroundsService:958–982, BagHandler:136/198 and imp_chiji:19.
STUFF = {'rpc_pick_up_chiji_stuff': 'pick_one', 'rpc_pick_up_all_chiji_stuff': 'pick_all',
         'rpc_use_chiji_stuff': 'use', 'rpc_abandon_chiji_stuff': 'abandon'}


def _box(world, room, number, serial, position, contents):
    entity = world.app.entity('InteractComEntity', new_id())
    data = dict(No=f'{number}_1', Origin_No=number, com_serial_id=serial, chiji_stuffs=dict(contents))
    fields = Properties(entity.guid, props.BOX, LIVE_VERSION, data)
    room.boxes[entity.guid] = Actor(entity, fields, Stationary(position, 0.0), serial, number)


def _medicine_chest(world, room):
    # SERVER_DRAFT_POLICY: one validated medicine chest near the landing.
    # spaces.s4006.interactAreaStuff[82] permits 25022. InteractComEntity.sys_d:34
    # reads components['25022_1'].reward_list=68092. Do not reinterpret the
    # horses, columns and traps in interactPointStuff as treasure boxes.
    pack = treasure._roll(world.tw, 68092)
    subtypes = world.tw.get('chiji_bag_config', 1)['subtype_list']
    contents = {no: n for no, n in pack['stuffs']
                if world.tw.get('stuff_items', no)['subtype'] in subtypes}
    if contents:
        _box(world, room, 25022, 82, (985.7673, -210.272705078125, 1193.9196), contents)


def _drop_box(world, room, member, contents):
    pos = tuple(member.player.actor.body.position) if member.player else member.last_position
    _box(world, room, world.tw.get(GROUND, 1)['drop_stuff_id'], 0, pos, contents)


def _pick(world, room, member, cid, number=None):
    tw = world.tw
    obj = _near(member, room.boxes, cid, tw.get(GROUND, 1)['distance'])
    items = obj.properties.snapshot_root('chiji_stuffs', View.OWNER)
    if number is not None:
        require(type(number) is int and number in items, 127206)
        taken = {number: items.pop(number)}
    else:
        taken, items = items, {}
    require(taken, 127206)
    bag = member.bag.copy()
    for no, count in taken.items():
        row = tw.get('stuff_items', no)
        require(row['subtype'] in tw.get('chiji_bag_config', 1)['subtype_list'])
        bag[no] = count + bag.get(no, 0)
        require(bag[no] <= row.get('wraplimit', 1), fair.FULL)
    require(sum(bag.values()) <= member.capacity, fair.FULL)
    # Atomic within an event loop turn, no overlap between two simultaneous picks.
    member.bag = bag
    if items:
        with obj.properties.edit() as fields:
            fields['chiji_stuffs'] = items
    else:
        room.boxes.pop(obj.guid)
    room.touch()
    return dict(box_id=cid, item_no=number or 0, stuffs=taken)


def _consume(world, room, member, number, abandon, now):
    require(type(number) is int and number in member.bag, 127206)
    tw = world.tw
    row = tw.get('stuff_items', number)
    if abandon:
        _drop_box(world, room, member, {number: 1})
    else:
        key = row.get('CD_share', number)
        require(now >= member.cooldowns.get(key, 0), fair.BUSY)
        if row.get('unlock_bag'):
            require(row['unlock_bag'] > member.capacity, fair.TAKEN)
            member.capacity = row['unlock_bag']
        elif row.get('buff_no'):
            effect = tw.get('buffs', f"{row['buff_no']}_1")
            require('timer_add_HP' in effect and effect['timer_add_HP'][1] > 0)
            require(member.hp < member.maximum)
            # BagHandler._real_use_item:198 calls back *after* bf_sing_time.
            member.hp = min(member.maximum, member.hp + int(effect['timer_add_HP'][1]))
        else:
            # No fake disguise or equipment grant for unsupported temporary items.
            raise Reject(fair.CLOSED)
        member.cooldowns[key] = now + row.get('CD', 0)
    member.bag[number] -= 1
    if not member.bag[number]:
        del member.bag[number]
    room.touch()
    return dict(item_no=number, wrap_count=member.bag.get(number, 0))


def _jump(room, member, reported, now):
    require(member.flying and room.phase == FIGHT and fair.location(reported))
    # flying_state._init_aircraft and counter_handler.get_two_circle_info:50
    # read battle_grounds_landing[1].pos[0], height, fly_speed.
    # SERVER_DRAFT_POLICY: only route zero. Never accept a free teleport from
    # client coordinates. Allow one synchronization interval on either side.
    start, end = (126., 380.), (1823., 1501.)
    length = math.dist(start, end)
    t = min(1., (now - room.starts) * 15. / length)
    x, z = (a + (b - a) * t for a, b in zip(start, end))
    point = (x, 75., z)
    require(math.dist(point, reported) <= 15. * 2, fair.FAR)
    member.flying = False
    room.touch()
    return point


def circle(cfg, elapsed):
    """counter_handler.get_two_circle_info:50, linear interpolation between circles."""
    radii = cfg['circle_radius']
    for i, (start, end) in enumerate(cfg['circle_time']):
        if elapsed < start:
            return i, radii[i]
        if elapsed < end:
            fraction = (elapsed - start) / (end - start)
            return i, radii[i] + (radii[i+1] - radii[i]) * fraction
    return len(radii) - 1, radii[-1]


def _poison(world, room, now):
    cfg = world.tw.get(GROUND, 1)
    # The client looks up hp_percent buff IDs, not literal HP percentages.
    # SERVER_DRAFT_POLICY: if there is no jump, finish the timed flight at
    # the server landing point. Never grant a win solely for staying aboard.
    for member in room.members.values():
        if member.flying and now >= room.starts + 100:  # battle_grounds_landing.max_time
            member.flying = False
            room.touch()
    while room.last_tick + 1 <= now and room.phase == FIGHT:
        room.last_tick += 1
        elapsed = room.last_tick - room.starts
        i, radius = circle(cfg, elapsed)
        if elapsed == cfg['circle_time'][0][0]:
            room.touch(4, state='suoquan')
        center = room.centers[i]
        interval, rate = world.tw.get('buffs', f"{cfg['hp_percent'][i]}_1")['timer_add_HP_RATE']
        if int(elapsed) % interval:
            continue
        dead = []
        for m in room.members.values():
            if not m.hp or m.left or m.flying:
                continue
            pos = m.player.actor.body.position if _present(world, room, m) else m.last_position
            if math.hypot(pos[0] - center[0], pos[2] - center[1]) > radius:
                m.hp = max(0, m.hp - max(1, round(-m.maximum * rate)))
                if not m.hp:
                    dead.append(m)
        # Simultaneous damage must not pick a winner by dictionary order.
        for m in dead:
            _dead(world, room, m, room.last_tick)
        if dead and room.alive():
            room.activity = True
        if dead:
            _decide(world, room, room.last_tick)


def _decide(world, room, now):
    if room.phase != FIGHT:
        return
    winner = None
    if room.key in FIELDS:
        if room.key != MOBA:
            limit = world.tw.get(room.key, 1)['win_score']
            if max(room.score.values()) >= limit:
                winner = max(room.score, key=room.score.get)
        if now >= room.deadline and winner is None:
            winner = 0 if room.score[1] == room.score[2] else max(room.score, key=room.score.get)
    elif len(room.alive()) <= 1:
        winner = next(iter(room.alive()), 0)
    elif now >= room.deadline:
        winner = 0
    if winner is None:
        return
    room.end, room.winner = int(min(now, room.deadline)), winner
    # No score, liveness or rewards for an unplayed lobby or forfeited room.
    room.phase = ENDED if room.activity else VOID
    for member in room.members.values():
        member.channel = None


def _advance(world, room, now):
    if room.phase == LOADING:
        if all(_present(world, room, m) for m in room.members.values()):
            _prepare(world, room, now)
        elif now >= room.created + world.tw.get('scene_info', room.scene).get('loading_time', 60):
            room.phase = VOID
    if room.phase == PREPARE and now >= room.starts:
        if not all(_present(world, room, m) for m in room.members.values()):
            room.phase = VOID
        else:
            _begin(world, room)
    if room.phase != FIGHT:
        return
    # SERVER_DRAFT_POLICY: do not turn a disconnect into a timeout victory.
    # A duel already decided by a terminal hit is ENDED and bypasses this.
    if now >= room.deadline and any(
            m.hp > 0 and not _present(world, room, m) for m in room.members.values()):
        room.phase = VOID
        return
    for member in room.members.values():
        if member.left:
            continue
        p = member.player
        if _live(world, p) and not p.pending and not _present(world, room, member):
            room.phase = VOID
            return
        if member.channel:
            event, _, due, position = member.channel
            if not _present(world, room, member) or math.dist(position, p.actor.body.position) > .15:
                member.channel = None
            elif now >= due and due < room.deadline:
                try:
                    _finish_collect(world, room, member, now)
                except Reject:
                    member.channel = None
        if member.effects:
            active = battle_effects.active(member.effects, now, room.scene, battle=True)
            if len(active) != len(member.effects):
                member.effects = active
                room.touch()
    if room.key == CHIJI:
        _poison(world, room, min(now, room.deadline))
    elif room.key in (OLD, NEW):
        _field_tick(world, room, now)
    _decide(world, room, now)



def _rating(tw, key, before, own, other, verdict):
    if not verdict or key == CHIJI:
        # avatar/chiji.py:145 also requires chiji_season_param and
        # chiji_season_level_param. Do not invent a season delta.
        return before
    if key in fair.MODES:
        return fair.score(tw, before, own, other, verdict)
    # avatar/{battlefield:118,battlefield_new:69}. Both point at row 1.
    # SERVER_DRAFT_POLICY: 逐鹿 uses only the verified row-2 base calculation,
    # without zhulu_pingfen MVP/statistic adjustments.
    row = tw.get('battlefield_score', 2 if key == MOBA else 1)
    expected = 1. / (1. + 10 ** ((other - own) / row['M']))
    k = row['K'][bisect_left(row['score_seq'], before)]
    return min(row['final_score'], max(0, int(before + k * (int(verdict > 0) - expected))))


def _verdicts(tw, room):
    levels = tw.rows['chiji_season_level']
    for m in room.members.values():
        team = room.side(m.camp)
        rivals = [r for r in room.members.values() if r.camp != m.camp]
        own = sum(a.score for a in team) / len(team)
        other = sum(a.score for a in rivals) / len(rivals)
        verdict = (1 if m.camp == room.winner else -1) if room.winner else 0
        after = _rating(tw, room.key, m.score, own, other, verdict)
        rank = m.rank or (1 if verdict > 0 else 0)
        level = next((i for i, row in levels.items() if row['lower'] <= m.score < row['upper']), 1)
        yield m.raw, dict(key=room.key, finished=room.end, result=verdict, allied=own, enemy=other,
                          before=m.score, after=after, level=m.base['level'], kill=m.kills,
                          fires=m.fires, damage=m.damage, assist=m.assists, rank=rank,
                          season_level=level, tid=m.tid.hex(), duration=max(0, int((m.died or room.end) - room.starts)))


def _reserve(db, battle, rows):
    """One immutable set of outcomes before any score is published."""
    for pid, verdict in rows.items():
        value = json.dumps(verdict, sort_keys=True)
        db.execute('INSERT OR IGNORE INTO p11_results(battle,pid,verdict) VALUES(?,?,?)',
                   (battle, pid, value))
        saved = db.execute('SELECT verdict FROM p11_results WHERE battle=? AND pid=?',
                           (battle, pid)).fetchone()
        require(saved and saved[0] == value, fair.DB_ERROR)


def _pending(db, pid):
    return list(db.execute('SELECT battle,verdict,settled,reward FROM p11_results '
                           'WHERE pid=? AND claimed=0 ORDER BY rowid', (pid,)))


def _settled(db, battle, pid, pack):
    empty = not pack.get('stuffs') and not pack.get('gold') and not pack.get('silver')
    changed = db.execute('UPDATE p11_results SET settled=1,reward=?,claimed=? '
                         'WHERE battle=? AND pid=? AND settled=0',
                         (json.dumps(pack), int(empty), battle, pid))
    require(changed.rowcount == 1, fair.DB_ERROR)


def _claimed(db, battle, pid):
    changed = db.execute('UPDATE p11_results SET claimed=1 '
                         'WHERE battle=? AND pid=? AND claimed=0 AND settled=1', (battle, pid))
    require(changed.rowcount == 1, fair.DB_ERROR)


def _reward_pack(tw, numbers, level):
    """Base goods, bound stacks and eligible level additions from locked pools.

    SERVER_DRAFT_POLICY: exp_id has no archived curve. Never synthesize XP,
    expired events, buff-conditional bonuses or random personality points.
    """
    items = Counter()
    pack = {}

    def add(no):
        row = tw.get('rewards', no)
        payload = treasure._roll(tw, no)
        items.update(dict(payload['stuffs']))
        for money in ('gold', 'silver'):
            if money in payload:
                pack[money] = pack.get(money, 0) + payload[money]
        for (low, high), children in zip(row.get('reward_level_limit', ()),
                                         row.get('extra_reward_list', ()), strict=True):
            if low <= level <= high:
                for child in children:
                    add(child)

    for no in numbers:
        add(no)
    pack['stuffs'] = sorted(items.items())
    return pack


def _field_outcome(tw, data, report):
    key, now, outcome = report['key'], report['finished'], report['result']
    root, field = data[key], data[OLD]
    root['attend_num'] += 1
    root['season_score'] = report['after']
    if key == MOBA:
        if now >= root['week_refresh_time']:
            root.update(week_refresh_time=lunjian.next_week(now), battlefield_reward_times_weekly=0)
        root['total_kill_num'] += report['kill']
        root['season_kill_num'] += report['kill']
        root['battlefield_reward_times_weekly'] += 1
        # Level 160 required for weekly combine; no unverified item bands.
        return ()
    if key == CHIJI:
        cfg = tw.get(GROUND, 1)
        ledger = data['p11_pvp'][CHIJI]
        root.update(rank=report['rank'], survial_time=report['duration'], reward_No=cfg['chiji_reward'])
        if now >= ledger.get('week', 0):
            ledger.update(week=lunjian.next_week(now), earned=0)
        limit = tw.get('top_limit_wanfa', 7)
        no = cfg['chiji_reward']
        ident, low, high = tw.get('rewards', no)['gamescore'][0]
        require(ident == limit['link_id'] and low == high)
        grant = min(low, max(0, limit['max'] - ledger['earned']))
        ledger['earned'] += grant
        root['battlefield_score'] = grant
        field['score'] += grant
        return (no,)
    cfg = tw.get(key, 1)
    if now >= field['week_refresh_time']:
        field.update(week_refresh_time=lunjian.next_week(now), week_score_limit=0)
    if not root['reward_time'] or day_play.game_day(tw, root['reward_time']) < day_play.game_day(tw, now):
        root.update(reward_time=now, reward_day_limit=0)
    if not outcome or root['reward_day_limit'] >= cfg['reward_day_limit']:
        return ()
    root['reward_day_limit'] += 1
    amount = cfg['win_battlefield_score' if outcome > 0 else 'fail_battlefield_score']
    cap = min(tw.get('top_limit_wanfa', 1)['max'], cfg['week_score_limit'])
    amount = min(amount, max(0, cap - field['week_score_limit']))
    field['score'] += amount
    field['week_score_limit'] += amount
    return (cfg['win_reward' if outcome > 0 else 'lose_reward'],)


async def _settle_locked(world, player, battle, report):
    tw, key, pid = world.tw, report['key'], player.session.char.id
    record = await world.app.db.chat(fair.roster, pid) if key in fair.MODES else None
    pack = {}

    def apply(data):
        if key in fair.MODES:
            if key == fair.TEAM:
                # Keep the original team identity even if this deferred verdict
                # arrives after a roster change. Never carry points to a new team.
                tid = bytes.fromhex(report['tid'])
                if not fair.current_stats(data['p11_pvp'], key, tid):
                    data['p11_pvp'][key] = {}
            _, numbers = fair.outcome(tw, data, key, report)
            require(data['p11_pvp'][key]['score'] == report['after'], fair.DB_ERROR)
            if key == fair.TEAM:
                owner = record[0] if record and record[0] == tid else tid
                data['p11_pvp'][key].update(fair.team_key(owner))
            fair.projection(world, data, pid, record)
        else:
            numbers = _field_outcome(tw, data, report)
        if 'day_play' in data:
            day_play.credit(data, tw, _play(tw, key), report['finished'])
        pack.update(_reward_pack(tw, numbers, report['level']))
        return b'p11-settled'

    def mark(conn, entity, saved):
        require(entity == pid, fair.DB_ERROR)
        _settled(conn, battle, entity, pack)

    await _write(world, player, apply, operation=f'p11:score:{battle}:{pid.hex()}', extra=mark)


async def _recover_results(world, player):
    db, pid = world.app.db, player.session.char.id
    due = await db.chat(_pending, pid)
    if not due:
        return False
    for battle, value, settled, _ in due:
        if not settled:
            await _settle_locked(world, player, battle, json.loads(value))
    for battle, _, settled, payload in await db.chat(_pending, pid):
        if not settled:
            continue
        pack = json.loads(payload)

        def apply(data, value=pack):
            treasure._grant(data, world.tw, value)
            return b'p11-reward'

        def mark(conn, entity, saved, ident=battle):
            require(entity == pid, fair.DB_ERROR)
            _claimed(conn, ident, entity)

        try:
            apply(player.actor.properties.snapshot(View.STORE))
        except (FieldError, day_play.Unsupported):
            # Same pack remains claimable after clearing space; no second score.
            await _push(world, player, ('rpc_show_client_tip', {'text_id': fair.FULL}))
            continue
        await _write(world, player, apply, operation=f'p11:pack:{battle}:{pid.hex()}', extra=mark)
    return True


def _result(room, member):
    winners, losers = {}, {}
    for m in room.members.values():
        report = room.results[m.raw]
        item = dict(pid=m.wire, nickname=m.base['nickname'], school=m.base['school'],
                    body_type=m.base['body_type'], wei=m.wei, b=report['before'], e=report['after'],
                    kill=m.kills, fire=m.fires, assist=m.assists, before_arena_score=report['before'],
                    after_arena_score=report['after'])
        target = winners if m.camp == (room.winner or 1) else losers
        target[m.wire] = item
    if room.key in fair.MODES:
        return _notice(room, member, 4, dict(tie=not room.winner, map_pvp_type=room.key,
                                            win=list(winners.values()), lose=list(losers.values())))
    if room.key == CHIJI:
        report = room.results[member.raw]
        if report['result'] <= 0:
            return _event(CHIJI, 6, dict(rank=report['rank'], kill=member.kills, time=report['duration'],
                                         season_score=report['after'], season_score_delta=0,
                                         season_score_level=report['season_level']))
        data = {}
        for m in room.side(member.camp):
            item, detail = winners[m.wire], room.results[m.raw]
            item.update(team_rank=1, score=detail['after'], person_rank=detail['rank'],
                        live_time=detail['duration'], season_score=detail['after'],
                        season_score_delta=0, season_score_level=detail['season_level'])
            data[m.wire] = item
        data['is_competition'] = False
        return _event(CHIJI, 5, data)
    return _event(room.key, 9, dict(win=winners, fail=losers, score=room.score.copy(),
                                    idx=member.camp, tie=not room.winner))


async def _return_locked(world, room, member):
    p = member.player

    def reset(data):
        props.clear_room(data, _root(room.key))
        return b'p11-return'

    await _write(world, p, reset)
    await _push(world, p)
    if p.space_id == room.raw and p.actor.body.spaceno == room.scene:
        dest, xyz, yaw = world.visits.return_point(p, member.origin)
        await world.visits.story_transfer(p, dest, xyz, yaw, 'p11-return')
    member.left = True
    member.bag.clear()
    room.returned.add(member.raw)


async def _reserve_room(world, room):
    if not room.results:
        room.results = dict(_verdicts(world.tw, room))
    await world.app.db.chat(store.atomic, _reserve, room.raw.hex(), room.results)


async def _settle(world, room):
    await _reserve_room(world, room)
    for m in room.members.values():
        p = m.player
        if not _live(world, p):
            continue
        async with p.lock:
            if m.player is not p or not _live(world, p):
                continue
            try:
                await _recover_results(world, p)
                await _push(world, p, _result(room, m))
            except OSError as exc:
                world.app.gaps.error(exc, p.session)
    room.phase = DONE


async def recover_locked(world, player):
    """Login hook. Rebind only the original character, never reset HP or scores."""
    if not player.actor.properties.has_root('p11_pvp'):
        return
    await _recover_results(world, player)
    await fair.update_team_locked(world, player, now=time.time())
    raw = player.session.char.id
    room = state(world).by_pid.get(raw)
    if room:
        member = room.members[raw]
        if member.left or member.player is player:
            return
        if room.phase in (LOADING, PREPARE, FIGHT) and not _live(world, member.player):
            member.player = player
            await _transfer_locked(world, room, member, reconnect=True)
            return
        if room.phase in (ENDED, DONE):
            member.player = player
            if room.phase == DONE:
                await _push(world, player, _result(room, member))
    await _push(world, player)


async def _close_room(world, room):
    hub = state(world)
    for m in room.members.values():
        p = m.player
        if not _live(world, p) or m.raw in room.returned:
            continue
        async with p.lock:
            if m.player is p and _live(world, p):
                try:
                    await _return_locked(world, room, m)
                except OSError as exc:
                    world.app.gaps.error(exc, p.session)
    for raw in room.members:
        if hub.by_pid.get(raw) is room:
            del hub.by_pid[raw]
    hub.rooms.pop(room.raw, None)


async def tick(world, now=None):
    hub = state(world)
    async with hub.lock:
        now = time.time() if now is None else now
        buckets = {}
        for entry in dict.fromkeys(hub.queue.values()):
            if not _queued(world, entry, now):
                _drop(hub, entry)
                await _flags(world, entry, False)
            else:
                buckets.setdefault((entry.key, entry.band), []).append(entry)
        for entries in buckets.values():
            selected = _select(world.tw, entries, now)
            if selected and all(_queued(world, entry, now) for _, entry in selected):
                await _open(world, selected, now)
        for room in list(hub.rooms.values()):
            try:
                _advance(world, room, now)
                if room.phase in (PREPARE, FIGHT, ENDED):
                    await _broadcast(world, room)
                if room.phase == ENDED:
                    await _settle(world, room)
                delay = (world.tw.get(GROUND, 1)['leave_time'] if room.key == CHIJI else
                         world.tw.get('lunjian', 1)['back_time'])
                if room.phase == VOID or room.phase == DONE and now >= room.end + delay:
                    await _close_room(world, room)
            except Exception as exc:
                # A single failed checkpoint must not stop unrelated rooms.
                world.app.gaps.error(exc)



# Client callers/arity: fair_lunjian_service:166–196, battle_field_service:
# 813–892, battle_new_service:827–907, battle_moba_service:597/678,
# match_service:37/40, battle_field_collect:95, battle_grounds_service:963/
# 982/1117, bag_handler:140/202, rank_service:83, school_play_service:198.
REQUESTS = {
    'rpc_check_cross_pvp_rank': 1, 'school_pvp_get_select_schools': 0,
    'battle_team_create': 1, 'battle_team_invite': 1, 'battle_team_deal_invite': 2,
    'battle_team_kick': 1, 'change_battle_team_leader': 1, 'leave_battle_team': 0,
    'fair_lunjian_match': 1, 'fair_lunjian_remove_match': 1, 'fair_lunjian_reward': 1,
    'fair_lunjian_collect_teji': 2, 'match_match': 1, 'match_remove_match': 1,
    'chiji_leave_feiting': 1, 'chiji_leave_space': 0, 'rpc_pick_up_chiji_stuff': 2,
    'rpc_pick_up_all_chiji_stuff': 1, 'rpc_use_chiji_stuff': 1, 'rpc_abandon_chiji_stuff': 1,
    'battlefield_collect_lose_fire': 1, 'battlefield_fire_fire': 1,
    'revive_in_battlefield': 1, 'revive_in_battlefield_moba': 0,
    'battlefield_moba_get_weekly_combine_reward': 0,
    **{key + ending: 0 for key in FIELDS for ending in ('_match', '_remove_match')},
    **{key + ending: arity for key in (OLD, NEW) for ending, arity in (
        ('_collect_start', 1), ('_collect_buff', 2), ('_get_battle_state', 0), ('_leave_space', 0))},
}


def _key(name):
    if name in STUFF or name.startswith(('chiji_', 'match_')):
        return CHIJI
    if name.startswith('fair_lunjian'):
        return fair.SINGLE
    if name.startswith('battlefield_new_'):
        return NEW
    if 'battlefield_moba' in name:
        return MOBA
    return OLD


def _failure(tw, name, key, code):
    if name in fair.TEAM_EVENTS:
        return 'battle_team_event', fair.TEAM_EVENTS[name], code, dict(battle_team_type=fair.TEAM)
    if name in STUFF:
        return 'chiji_stuff_operation_back', STUFF[name], code, dict(operation=STUFF[name])
    if name == 'school_pvp_get_select_schools':
        return _event('school_pvp', 6, dict(available=False), code)
    if name.endswith('_match'):
        return _match_event(tw, key, 2 if 'remove' in name else 1, code)
    if name == 'rpc_check_cross_pvp_rank':
        return 'rpc_show_client_tip', {'text_id': code}
    action = {'fair_lunjian_collect_teji': 5, 'fair_lunjian_reward': 4,
              'battlefield_fire_fire': 14, 'battlefield_collect_lose_fire': 15,
              'chiji_leave_feiting': 1, 'chiji_leave_space': 7,
              'battlefield_moba_get_weekly_combine_reward': 37}.get(name)
    if action is None:
        action = 5 if name.endswith('collect_start') else 13 if name.endswith('collect_buff') else 12
    return _event(key, action, dict(available=False), code)


async def _personal(world, player, name, args, now):
    tw = world.tw
    if name == 'rpc_check_cross_pvp_rank':
        rank, = args
        require(type(rank) is bytes and fair.text(rank).strip())
        # rank_main._check_cross_pvp_rank_back:270 removes an unavailable tab.
        # Offline only. Do not dispatch a cross-server query or fabricate a list.
        await _push(world, player, ('rpc_check_cross_pvp_rank_back', rank, False),
                    ('rpc_show_client_tip', {'text_id': fair.CLOSED}))
    elif name == 'school_pvp_get_select_schools':
        result = {}

        def schools(data):
            require(data['base']['level'] >= tw.get('play_index', 42)['open_level'], fair.LOW)
            result['select_schools'] = fair.select_schools(tw, data, now)
            return b'p11-school-pvp'

        require(player.actor.body.level >= tw.get('play_index', 42)['open_level'], fair.LOW)
        await _write(world, player, schools)
        await _push(world, player, _event('school_pvp', 6, result))
    else:
        key = fair.mode(args[0])
        await _recover_results(world, player)
        result = dict(map_pvp_type=key)

        def claim(data):
            result['reward_no'] = fair.claim(world, data, key, now)
            return b'p11-fair-reward'

        # A refused claim is an ordinary response, not a failed checkpoint.
        claim(player.actor.properties.snapshot(View.STORE))
        await _write(world, player, claim)
        await _push(world, player, _event(key, 4, result))


async def _revive_locked(world, room, member, args, now):
    require(room.key in FIELDS and room.phase == FIGHT and member.hp == 0
            and 0 < member.respawn <= now < room.deadline, fair.NOT_FIGHTING)
    if room.key != MOBA:
        xyz, _ = _spawn(world.tw, room, member, revive=True)
        require(fair.location(args[0]) and math.dist(xyz, args[0]) < .01, fair.FAR)
    await _transfer_locked(world, room, member, revive=True)
    member.respawn = 0
    member.hp = member.maximum
    room.touch(12, pid=member.wire, revived=True)


async def _in_room(world, player, room, name, args, now):
    require(room is not None, fair.NOT_FIGHTING)
    key, member = room.key, room.members[player.session.char.id]
    require(_present(world, room, member), fair.NOT_FIGHTING)
    if name.endswith('_leave_space'):
        require(room.phase in (DONE, VOID) or key == CHIJI and member.hp <= 0, fair.BUSY)
        await _return_locked(world, room, member)
        return
    if name.startswith('revive_'):
        return await _revive_locked(world, room, member, args, now)
    if name.endswith('_get_battle_state'):
        await _sync_locked(world, room, member)
        await _push(world, player, _event(key, 12, dict(score=room.score.copy(), idx=member.camp,
                                                       state=room.phase, kill=member.kills)))
        return
    if name == 'fair_lunjian_collect_teji':
        require(room.phase == PREPARE, fair.NOT_FIGHTING)
        detail = fair.collect(world.tw, member, *args, now, room.starts)
        room.touch()
        frame = _event(key, 5, detail)
    elif name == 'chiji_leave_feiting':
        pos = _jump(room, member, args[0], now)
        frame = _event(CHIJI, 1, dict(pos=list(pos)))
    else:
        require(_can_act(world, room, member, now), fair.NOT_FIGHTING)
        if name in STUFF:
            if STUFF[name].startswith('pick'):
                require(len(args) == 1 or type(args[1]) is int)
                detail = _pick(world, room, member, *args)
            else:
                detail = _consume(world, room, member, args[0], STUFF[name] == 'abandon', now)
            frame = ('chiji_stuff_operation_back', STUFF[name], 0, detail)
        elif name.endswith('_collect_buff'):
            _take_buff(world, room, member, *args, now)
            return
        else:
            event = 14 if name == 'battlefield_fire_fire' else 15 if name == 'battlefield_collect_lose_fire' else 5
            _start_collect(world, room, member, event, args[0], now)
            # E_COLLECT_FIRE means completion, never acknowledge before duration.
            return
    await _sync_locked(world, room, member)
    await _push(world, player, frame)


async def handle(session, name, args):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if not _live(world, player) or player.session is not session:
        return
    hub = state(world)
    async with hub.lock:
        now = time.time()
        key = _key(name)
        try:
            require(len(args) == REQUESTS[name])
            require(_live(world, player) and not player.pending, fair.NOT_WORLD)
            if name in fair.TEAM_EVENTS:
                hub.invites = {k: v for k, v in hub.invites.items() if v[1] > now}
                data = await fair.team_request(world, player, name, args, now, hub)
                async with player.lock:
                    await _push(world, player, ('battle_team_event', fair.TEAM_EVENTS[name], 1, data))
                return
            if name.endswith('_match'):
                if key in fair.MODES:
                    key = fair.mode(args[0])
                elif key == CHIJI:
                    require(type(args[0]) is int and args[0] == world.tw.get(GROUND, 1)['match_id'],
                            fair.CLOSED)
                if 'remove' in name:
                    return await cancel(world, player, key)
                return await enqueue(world, player, key, now)
            async with player.lock:
                require(_live(world, player) and not player.pending, fair.NOT_WORLD)
                if name in ('rpc_check_cross_pvp_rank', 'school_pvp_get_select_schools',
                            'fair_lunjian_reward'):
                    return await _personal(world, player, name, args, now)
                if name == 'battlefield_moba_get_weekly_combine_reward':
                    raise Reject(129298)  # battlefield_moba_consts.BATTLE_FIELD_MOBA_WEEK_REWARD_LEVEL
                room = battle_for(world, player)
                require(room, fair.NOT_FIGHTING)
                # The two BattleField services share submit, lost-fire and revive RPCs.
                if key == OLD and name in ('battlefield_fire_fire', 'battlefield_collect_lose_fire',
                                            'revive_in_battlefield'):
                    require(room.key in (OLD, NEW))
                else:
                    require(_root(room.key) == _root(key))
                key = room.key
                await _in_room(world, player, room, name, args, now)
        except Reject as exc:
            async with player.lock:
                await _push(world, player, _failure(world.tw, name, key, exc.code))
