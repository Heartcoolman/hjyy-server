"""TW 63.1.1.79 local PvP rooms. server-only draft.

FairLunjianService:186, BattleFieldService:813, BattleFieldNewService:827,
BattleMobaService:594 and MatchService:24 send a mode or match id, never a
roster, score, kill, timer, reward, win or rank. Client result/report RPCs
are not used as verdicts. The combat entry validates cast, cue, distance and
subscriptions before resolve_hit. As in lunjian_battle, HP and battle buffs
belong to the room. Death never overwrites the persistent character.

SERVER_DRAFT_POLICY: no external matchmaking, AI substitutes, global ranks
or ranking-only promotions. Allow smaller local sides after
the configured wait. Empty matches, incomplete loads and walks out give no
credit. Verdict rows are immutable; claim markers share the character commit.
"""
import asyncio
from bisect import bisect_left
from collections import Counter
from copy import copy, deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
import json
import math
import time
from uuid import uuid4

from generated import common_pb2 as pb
from hjyy.config import ROOT as PROJECT_ROOT
from hjyy.protocol.entity_id import new_id
from hjyy.sync.growth import ATTRS
from hjyy.sync.nested import child_writes
from hjyy.sync.snapshot import owner_fields
from hjyy.storage import guild as store
from hjyy.sync import p11_pvp_guild as props
from hjyy.sync.adventure import COLLECTED
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE_VERSION
from hjyy.sync.schema import View
from . import airwalls, battle_effects, battle_math, combat, day_play, equipment, kill_rewards, lunjian
from . import lunjian_battle, mail, piaomiaolu
from . import p12_pvp_guild_gaps as gaps
from . import p11_fair_lunjian as fair, p11_treasure_guild_war as treasure, p11_schedule
from .monsters import MonsterPoint
from .movement import MoveError, movement_delivery
from .p11_fair_lunjian import Reject, require
from .tw_contracts import sync_event
from .visibility import Actor, Stationary, frame

SCHEMA = fair.SCHEMA + (PROJECT_ROOT / 'migrations' / '011_p11_battlefield.sql').read_text()

OLD, NEW, MOBA, CHIJI = 'battlefield', 'battlefield_new', 'battlefield_moba', 'chiji'
FIELDS = (OLD, NEW, MOBA)
PLAY = {OLD: 25, NEW: 314, MOBA: 272, CHIJI: 124}
MAP = {OLD: 1, NEW: 3, MOBA: 2}
GROUND = 'battle_grounds_config'
POLL = .2
# BattleMobaService.sys_d:115/get_stuck_pos:680; navipoint and p_born
# describe the same entrances. The latter also has the facing direction.
def _zhulu_entry(tw, side, index=0):
    ids = tw.get('zhulu_time', 1)['chuansong_start']
    entrances = ids[:len(ids)//2] if side == 1 else ids[len(ids)//2:]
    # BattleMobaService.get_stuck_pos:680: pid index // MAX_TEAM_NUMBER (5).
    no = entrances[index // tw.get(fair.TEAM_CONFIG, 1)['team_3v3_num']]
    point = tw.get('spaces.s24001.navipoint', no)['position']
    pose = tw.get('zhulu_position', 1)[f'p_born{no}']
    require(pose[:3] == point, fair.DB_ERROR)
    return point, pose[3]


class _Entrances:
    """Read-only convenience view of the default team leader positions."""

    def __getitem__(self, side):
        from .tw_data import TwData
        return _zhulu_entry(TwData.load(), side)[0]


ZHULU_ENTRY = _Entrances()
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
    stage: int = 1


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
    death_hit: list | None = None
    effects: dict = field(default_factory=dict)
    available: dict = field(default_factory=dict)
    selected: set = field(default_factory=set)
    carried: int = 0
    channel: tuple | None = None
    bag: dict = field(default_factory=dict)
    capacity: int = 0
    cooldowns: dict = field(default_factory=dict)
    flying: bool = False
    drop_due: bool = False
    joining: object = None
    last_position: tuple = ()
    revision: int = -1
    worn: dict = field(default_factory=dict)
    deaths: int = 0
    healed: int = 0
    taken: int = 0
    siege: int = 0
    capture: int = 0
    flag: tuple = ()
    spare: dict = field(default_factory=dict)
    backup: dict = field(default_factory=dict)
    shown: dict = field(default_factory=dict)
    restoring: bool = False
    common: object = None
    rates: dict = field(default_factory=dict)
    suit_skills: tuple = ()
    suit_party: tuple = ()
    suit_cooldowns: dict = field(default_factory=dict)
    suit_shields: dict = field(default_factory=dict)
    recorded_life: dict = field(default_factory=dict)

    @property
    def maximum(self):
        bonus = sum(fx.row.get('HP_MAX', 0) * fx.stacks for fx in self.effects.values())
        return int(self.attrs['HP_MAX'] + bonus)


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
    route: int = 0
    band: int = 0
    loot: dict = field(default_factory=dict)
    warcraft_wave: int = -1
    next_tactics: float = 0
    barracks: dict = field(default_factory=dict)
    units: dict = field(default_factory=dict)
    waves: dict = field(default_factory=dict)
    general_due: dict = field(default_factory=dict)
    captured_at: dict = field(default_factory=dict)
    engines: dict = field(default_factory=dict)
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
class Spectator:
    player: object
    room: Room
    origin: tuple
    source_epoch: int
    epoch: int | None = None
    shown: dict = field(default_factory=dict)
    restoring: bool = False
    effects: dict = field(default_factory=dict)
    enabled: bool = False  # Combat.begin and battle_hits.report refuse casts.


@dataclass(eq=False)
class Hub:
    world: object
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    queue: dict = field(default_factory=dict)
    rooms: dict = field(default_factory=dict)
    by_pid: dict = field(default_factory=dict)
    watchers: dict = field(default_factory=dict)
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
            airwalls.ledger(world).clear((room.scene, room.raw))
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


def spectator(world, player):
    hub = getattr(world, '_p11_pvp', None)
    if hub and player is not None:
        watch = hub.watchers.get(player.session.char.id)
        if watch and watch.player is player:
            return watch


def watching_here(world, player):
    watch = spectator(world, player)
    if (watch and watch.epoch == player.view.epoch and player.space_id == watch.room.raw
            and player.actor.body.spaceno == watch.room.scene and not player.pending
            and watch.room.phase in (PREPARE, FIGHT) and _live(world, player)):
        return watch


def watch_candidates(world, player):
    watch = watching_here(world, player)
    if not watch:
        return {}
    # Normal Visibility subscriptions filter private properties and forward
    # public movement / skill streams. Watchers never join room.members.
    return {m.player.actor.guid: m.player.actor for m in watch.room.members.values()
            if _present(world, watch.room, m) and not _hidden(m)}


async def _enter_watchers(world, hub, room):
    for watcher in tuple(hub.watchers.values()):
        if watcher.room is not room or watcher.epoch is not None:
            continue
        player = watcher.player
        async with player.lock:
            if (not _live(world, player) or player.pending or player.view.epoch != watcher.source_epoch
                    or spectator(world, player) is not watcher):
                continue
            # Fair 1005 shares the archived lunjian[1].mid_pos.
            pos = world.tw.get('lunjian', 1)['mid_pos']
            yaw = world.scenes.entrance(room.scene)['yaw'] or 0.
            await world.visits.story_transfer(player, room.scene, pos, yaw, 'p11-watch',
                                              space_id=world.app.codec.wire(room.raw))
            watcher.epoch = player.view.epoch


def busy(world, player):
    hub = getattr(world, '_p11_pvp', None)
    return bool(hub and (player.session.char.id in hub.queue or player.session.char.id in hub.by_pid
                         or spectator(world, player)))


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
        return tw.get('zhulu_time', 1)['scene_no']
    if key == CHIJI:
        return tw.get(GROUND, 1)['space_id']
    return tw.get(key + '_space', 1)['battle_space_no']


def supported(tw, number):
    # Scene 1005 is shared with ordinary 论剑 and already handled by Visits.
    if number == treasure.BATTLE2_SPACE:
        return True  # never expose the private guild map to public scene candidates
    return bool(tw and GROUND in getattr(tw, 'rows', {})
                and any(number == _scene(tw, key) for key in PLAY))


def candidates_for(world, scene_id, viewer):
    if scene_id == treasure.BATTLE2_SPACE:
        return treasure.battle2_candidates(world, viewer)
    room = battle_for(world, viewer)
    if room is None or scene_id != room.scene:
        return {} if supported(world.tw, scene_id) else None
    if not _present(world, room, room.members[viewer.session.char.id]):
        return {}
    observer = room.members[viewer.session.char.id]
    actors = {m.player.actor.guid: m.player.actor for m in room.members.values()
              if m.player is not viewer and _present(world, room, m)
              and (m.camp == observer.camp or not _hidden(m))}
    if room.key == CHIJI:
        _reveal_areas(world, room, viewer.actor.body.position)
    if room.key == MOBA:
        # Each viewer owns one local CommonPlay entity representing this room.
        # It remains in scope as the avatar traverses the map.
        # Reinforcements have BattleNpc models but no matching monster row.
        actors.update((u.actor.guid, u.actor) for u in room.units.values()
                      if u.actor.entity.kind == 'BattleNpc')
        play = room.members[viewer.session.char.id].common
        if play:
            actors[play.guid] = play
    for group in (room.points, room.bosses, room.boxes):
        actors.update((actor.guid, actor) for actor in group.values())
    return actors


def _visible_layers(world, room, member, owner, now):
    """View-only overlays. No writes to attr, equipped inventory or buffs_data.

    TW common_prop/attr_base exposes HP/HP_MAX, avatar/equips is owner
    only. Keep the full normal inventory in Properties for every checkpoint.
    """
    state = member.player.actor.properties
    role = View.OWNER if owner else View.OBSERVER
    roots = {}
    try:
        public = state.snapshot_root('attr', role)
    except KeyError:
        public = {}
    keys = ATTRS if owner else ('HP', 'HP_MAX')
    roots['attr'] = {key: public[key] for key in keys if key in public}
    attrs = _attributes(world, room, member, now)
    changed = {'attr': {key: ATTRS[key].kind(attrs.get(key, value))
                        for key, value in roots['attr'].items()}}
    if owner and state.has_root('buffs_data'):
        roots['buffs_data'] = state.snapshot_root('buffs_data', role)
        active = battle_effects.active(member.effects, now, room.scene, battle=True)
        changed['buffs_data'] = battle_effects.fields(active)
    if owner and room.key in (*fair.MODES, CHIJI) and state.has_root(equipment.WORN):
        current = state.snapshot_root(equipment.WORN, role)
        worn = {item['ID']: item for item in member.worn.values()}
        roots.update(owner_fields({equipment.WORN: current}))
        changed.update(owner_fields({equipment.WORN: worn}))
    return roots, changed


async def flush_visible(world, player):
    """Call immediately after World.flush_owner's view.flush, under the viewer lock.

    Each observer sees only the vitals allowed by the observer schema for
    a currently subscribed actor. The ordinary delivery cursor stays intact,
    and a real character edit underneath a temporary stat is covered again.
    """
    await lunjian_battle.flush_vitals(world, player)
    room = battle_for(world, player)
    watch = watching_here(world, player)
    if watch:
        room, viewer = watch.room, watch
    elif room and _present(world, room, room.members[player.session.char.id]):
        viewer = room.members[player.session.char.id]
    else:
        return
    now = time.time()
    keep = set()
    for target in room.members.values():
        if not _present(world, room, target):
            continue
        actor = target.player.actor
        owner = viewer is target
        subscription = player.view if owner else player.view.members.get(actor.guid)
        if not owner and getattr(subscription, 'actor', None) is not actor:
            continue
        keep.add(actor.guid)
        cached = viewer.shown.get(actor.guid)
        if cached and cached[0] is not subscription:
            cached = None
        token = (getattr(actor.properties, 'delivery_revision', None), target.hp, id(target.attrs),
                 target.attrs.get('MP'), target.attrs.get('SCHOOL_RES'),
                 tuple((n, fx.start, fx.stacks) for n, fx in target.effects.items()),
                 viewer.restoring, target.restoring)
        if cached and cached[1] == token:
            continue
        original, overlay = _visible_layers(world, room, target, owner, now)
        if viewer.restoring or target.restoring:
            overlay = original
        packet = pb.AoiProp(guid=actor.guid)
        for root, current in original.items():
            before = current
            if cached:
                old, sent = cached[2][root], cached[3][root]
                before = sent.copy()
                for name in old.keys() | current.keys():
                    if old.get(name) != current.get(name):
                        if name in current:
                            before[name] = current[name]
                        else:
                            before.pop(name, None)
            packet.props.extend(child_writes(root, before, overlay[root]))
        if packet.props:
            await player.session.conn.send(*frame('update_aoi_props', packet))
        # state_die.enter:30 consumes FushenDeadInfo. state_revive.enter:35
        # reads pos/yaw. Send these *after* the projected HP, just to this
        # subscription. Rejoining a dead player needs a fresh Die without
        # replaying the old attack. Neither event belongs in a later scene.
        old_hp = cached[3]['attr'].get('HP') if cached else None
        hp = overlay['attr'].get('HP')
        if hp == 0 and old_hp != 0:
            from .combat import avatar_death
            data = avatar_death(target.death_hit if cached else None)
            await player.session.reply('sync_by_id', actor.entity.wire_id, sync_event('Die'), [data])
        elif old_hp == 0 and hp:
            data = dict(pos=list(actor.body.position), yaw=float(actor.body.yaw))
            await player.session.reply('sync_by_id', actor.entity.wire_id, sync_event('Revive'), [data])
        viewer.shown[actor.guid] = (subscription, token, original, overlay)
    for guid in viewer.shown.keys() - keep:
        viewer.shown.pop(guid)


def on_player_offline(world, player):
    hub = getattr(world, '_p11_pvp', None)
    if not hub:
        return
    room = hub.by_pid.get(player.session.char.id)
    if room:
        member = room.members[player.session.char.id]
        if member.joining is player:
            member.joining = None
        if member.player is not player or member.left:
            return
        # World.leave has already removed this owner and cancelled arrival.
        # Never take the temporary flight body or another instance's pose.
        if (not player.pending and player.space_id == room.raw
                and player.view.epoch == member.epoch and player.actor.body.spaceno == room.scene):
            air = getattr(player, 'air', None)
            ground = air.ground_pose(player) if air else player.actor.body
            if ground is not None and ground.spaceno == room.scene:
                member.last_position = tuple(ground.position)
        member.shown.clear()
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


def client_tip(code):
    """imp_bumper_boats.py:21–24 forwards this dict to E_DUNGEON_EVENT_TIP.

    slide_heading_tip_manager.py:36 maps hint_time to length, then
    boss_skill_tip.py:66–68,53 passes it to cc.DelayTime. Use the same
    event's five seconds from hp_bar_handler.py:201–204 for offline tips.
    """
    return 'rpc_show_client_tip', {'text_id': code, 'hint_time': 5.0}


async def _push(world, player, *frames):
    if _live(world, player):
        with combat.measure_phase('push_ms'):
            async with movement_delivery(player.session):
                await world.flush_owner(player)
                for frame in frames:
                    await player.session.reply(*frame)


async def _write(world, player, callback, *, operation=None, extra=None):
    with combat.measure_phase('commit_ms'):
        receipt = await world.change_locked(player, operation or uuid4().hex, callback,
                                            extra_commit=extra)
        await world.app.db.delivered(receipt)


def _party(world, player):
    wire = player.session.entity.wire_id
    group = world.teams.by_member.get(wire)
    if group is None:
        return None, (player,)
    require(group.leader == wire, fair.NOT_LEADER)
    require(len(group.slots) == world.tw.get(fair.TEAM_CONFIG, 1)['team_3v3_num'],
            fair.TEAM_SIZE)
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
    cfg = tw.get('zhulu_time' if key == MOBA else key, 1)
    # BattleMobaService:594 and the two field match panels gate party matches at 20.
    return (size == 1 or local.hour >= 20) and (
        cfg['begin_time'] <= (local.hour, local.minute) < cfg['end_time'])


def _check(world, key, group, peers, now, *, queued=False):
    from .visits import occupied
    tw = world.tw
    bases = []
    for p in peers:
        require(_live(world, p) and not p.pending and not p.combat.dead
                and not p.combat.in_battle and lunjian.is_main_world(tw, p.actor.body.spaceno),
                fair.NOT_WORLD)
        require(queued or not busy(world, p), fair.BUSY)
        require(not occupied(world, p, 'arena'), fair.BUSY)
        require(world.teams.by_member.get(p.session.entity.wire_id) is group, fair.WRONG_TEAM)
        require(p.actor.properties.snapshot_root('attr', View.OWNER)['HP'] > 0, fair.NOT_WORLD)
        bases.append(p.actor.properties.snapshot_root('base', View.OWNER))
    if key in fair.MODES:
        require(group is None or key == fair.TEAM, fair.IN_TEAM)
        require(key == fair.SINGLE or group is not None, fair.NO_TEAM)
        fair.check_entry(tw, key, bases, now, config=getattr(world.app, 'config', None))
    else:
        override = fair.ignore_schedule(getattr(world.app, 'config', None))
        # Admission also validates level, team and gameplay prerequisites. Run it
        # inside a real table window in debug so only its clock gate is bypassed.
        at = p11_schedule.next_open(tw, PLAY[key], now) if override else now
        require(at is not None, fair.CLOSED)
        for base in bases:
            reason = p11_schedule.admission(tw, {'base': base}, PLAY[key], at, party_size=len(peers))
            require(not reason, fair.LOW if reason == 'level' else fair.CLOSED)
        if key in (CHIJI, MOBA):
            gaps.match_rule(tw, key)
        if key == CHIJI:
            match = tw.get('match_param', tw.get(GROUND, 1)['match_id'])
            require(match['gameplay_id'] == PLAY[key] and not match[
                'forbid_team' if group else 'forbid_single'], fair.CLOSED)
            require(any(lo <= len(peers) <= hi for lo, hi in match['require_people']), fair.TEAM_SIZE)
        else:
            limit = tw.get('zhulu_time' if key == MOBA else key + '_space', 1)['team_match_max']
            require(1 <= len(peers) <= limit, fair.TEAM_SIZE)
        require(override or _window(tw, key, len(peers), now), fair.CLOSED)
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
            await season_refresh_locked(world, p, now)
    band = _check(world, key, group, peers, now)
    entry = Entry(key, group, peers, tuple(p.view.epoch for p in peers), band, now, tid)
    if key in fair.MODES:
        # SERVER_DRAFT_POLICY: use the highest participating stage. No one
        # can reduce a 3v3 party's stage by joining it on a fresh character.
        entry.stage = max(fair.current_stats(
            p.actor.properties.snapshot_root('p11_pvp', View.STORE), key, tid
        ).get('map_level', 1) for p in peers)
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
        cfg = tw.get(fair.ROOT, 1)
        # SERVER_DRAFT_POLICY: the oldest eligible pair uses the older
        # entry's wait. Match the same stage first. TW fair_lunjian[1] has
        # three time thresholds, but only two explicit expansion distances.
        # At the third boundary allow all stages in this level bracket.
        for index, first in enumerate(entries):
            waited = now - first.queued
            allowed = (len(tw.rows['fair_lunjian_stage']) if waited >= cfg['match_expand_time_3']
                       else cfg['match_expand_rank_2'] if waited >= cfg['match_expand_time_2']
                       else cfg['match_expand_rank_1'] if waited >= cfg['match_expand_time_1']
                       else 0)
            other = min((e for e in entries[index+1:] if (not first.tid or first.tid != e.tid)
                         and abs(first.stage - e.stage) <= allowed),
                        key=lambda e: (abs(first.stage - e.stage), e.queued), default=None)
            if other:
                return [(1, first), (2, other)]
        return []
    if head.key == CHIJI:
        cfg = tw.get(GROUND, 1)
        match = tw.get('match_param', cfg['match_id'])
        cap = match['group_number']
        seats = match['group_people'][:cap]
        camps = cfg['camp_id'][:cap]
        require(len(seats) == len(camps) == cap, fair.DB_ERROR)
        count = sum(len(e.peers) for e in entries)
        if len(entries) < 2 or count < sum(seats) and now - head.queued < match['time_node']:
            return []
        # SERVER_DRAFT_POLICY: place intact parties before solo players. At
        # time_node allow a smaller game with at least two hostile camps.
        # Never count one solo player as an entire five-person match group.
        remaining = list(seats)
        # Keep the oldest party even if 12 full newer groups arrive at once.
        # At time_node it must not strand every room behind a single solo.
        result = []
        for entry in [head, *sorted(entries[1:], key=lambda e: -len(e.peers))]:
            index = max(range(cap), key=lambda i: remaining[i])
            if remaining[index] >= len(entry.peers):
                remaining[index] -= len(entry.peers)
                result.append((camps[index], entry))
        if head not in [e for _, e in result] or len({c for c, _ in result}) < 2:
            return []
        if any(remaining) and now - head.queued < match['time_node']:
            return []
        return result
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
    return _zhulu_entry(tw, member.camp, room.side(member.camp).index(member))


def _assemble(world, key, selected, now):
    from . import battle_hits
    tw = world.tw
    scene = _scene(tw, key)
    tw.get('scene_info', scene)
    room = Room(new_id(), key, scene, now, {}, band=selected[0][1].band)
    level = min(p.actor.body.level for _, e in selected for p in e.peers)
    pool = fair.teji_pool(tw) if key in fair.MODES else {}
    gems = fair.gemstone_index(tw) if key in fair.MODES else {}
    for camp, entry in selected:
        for peer in entry.peers:
            body = peer.actor.body
            raw = peer.session.char.id
            attr = battle_math.player_attrs(peer.actor)
            base = peer.actor.properties.snapshot_root('base', View.OWNER)
            # SERVER_DRAFT_POLICY: fair, 平起 and 剑冢 use normalized templates.
            normalized = key in (*fair.MODES, NEW, CHIJI)
            worn = fair.loadout(tw, base, gems) if key in fair.MODES else {}
            books = (fair.book_bonuses(tw, peer.actor.properties, base, now)
                     if key in fair.MODES else {})
            attrs = fair.normalized(tw, base, level, worn=worn, books=books) if normalized else attr
            if normalized:
                attrs['SCHOOL_RES'] = 0
            if key in fair.MODES:
                ledger = peer.actor.properties.snapshot_root('p11_pvp', View.STORE)
                rating = fair.current_stats(ledger, key, entry.tid).get(
                    'score', tw.get('lunjian', 1)['init_score'])
            else:
                rating = peer.actor.properties.snapshot_root(key, View.OWNER)['season_score']
            origin = body.spaceno, tuple(body.position), float(body.yaw)
            member = Member(raw, peer.session.entity.wire_id, peer, base, camp, origin, attrs,
                            rating, int(attr.get('XIUWEI', 0)), entry.tid or raw,
                            int(attrs['HP_MAX']), available=pool.copy(), worn=worn)
            if not normalized:
                # Freeze private gear and armory at entry for OLD/MOBA only.
                gear = battle_hits._worn(peer.actor)
                member.rates = battle_hits.combat_rates(
                    peer.actor, gear, tw, pvp=True, config=battle_math.battle_config(world))
                member.suit_skills = equipment.conditional_suits(gear, tw, body.school)
                member.suit_party = tuple(p.session.char.id for p in entry.peers)
            for item in worn.values():
                item['ID'] = new_id().hex()
            if key == CHIJI:
                member.capacity = tw.get(GROUND, 1)['bag_init_num']
                member.flying = True
            room.members[raw] = member
    if key in (OLD, NEW):
        _objectives(world, room)
    if key == CHIJI:
        cfg = tw.get(GROUND, 1)
        # SERVER_DRAFT_POLICY: rotate the route per locally created room. Do
        # not accept a selected route or arbitrary landing from the client.
        landing = tw.get('battle_grounds_landing', 1)
        room.route = getattr(world, '_p11_route', 0) % len(landing['pos'])
        world._p11_route = room.route + 1
        room.centers = _centers(tw)
        _seed_areas(world, room)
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
        bag = {str(no): dict(ID=str(no), No=no, wc=count, wrap_count=count, index=i)
               for i, (no, count) in enumerate(member.bag.items(), 1)}
        spare = {uid: _bag_item(item, i) for i, (uid, item) in enumerate(member.spare.items(), 1)}
        phase = 'wait' if room.phase == LOADING else 'before' if room.phase == PREPARE else (
            'suoquan' if room.last_tick - room.starts >= cfg['circle_time'][0][0] else 'battle')
        ground = dict(camp_id=member.camp, state=phase, is_in_chiji=True,
                      is_in_feiting=member.flying, fake_dead=False, kill_num=member.kills,
                      feiting_begin_time=int(room.starts),
                      live_num=sum(m.hp > 0 and not m.left for m in participants),
                      feiting_num=sum(m.flying for m in participants), center_pos=deepcopy(room.centers),
                      bag_capacity=member.capacity, chiji_stuffs_data=bag, route_id=room.route,
                      equip_stuffs_data=spare, flag_pos=list(member.flag),
                      backup_equip=_bag_item(member.backup, 1) if member.backup else {})
        return {CHIJI: ground, 'match': dict(match_dict={}, match_idx=member.camp,
                                             battle_pids=sides['battle_pids'],
                                             battle_to_pids=sides['battle_to_pids'])}
    common = dict(**sides, is_in_map=0, match_time=0)
    if key == MOBA:
        return {key: common, 'faction': dict(camp=3000 + member.camp)}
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


async def _sync_locked(world, room, member, *, opening=False):
    """Keep room-only vitals in Member. Only mirror the mode's declared roots."""
    patch = _projection(world.tw, room, member)
    gaps.project_battle(world.tw, room, member, patch)
    revision = room.revision

    def mutate(data):
        for name, changes in patch.items():
            data[name].update(changes)
        return b'p11-battle'

    if opening or not combat.live_edit(world, member.player, patch, mutate):
        await _write(world, member.player, mutate)
    member.revision = revision


async def _transfer_locked(world, room, member, *, reconnect=None):
    player = reconnect or member.player
    xyz, yaw = _spawn(world.tw, room, member)
    if reconnect and member.last_position:
        xyz = member.last_position
    # Login already holds the character lock. Never wait for the hub here.
    # Keep the original member offline while the projection and teleport yield.
    staged = copy(member) if reconnect else member
    staged.player = player
    await _sync_locked(world, room, staged, opening=True)
    if reconnect:
        if not _live(world, player) or member.joining is not player:
            return
        if room.phase not in (LOADING, PREPARE, FIGHT):
            # A terminal verdict or close may already be waiting for this lock.
            member.player = player
            return
    member.shown.clear()
    await _push(world, player, _match_event(world.tw, room.key, 3, idx=member.camp,
                                             space_no=room.scene))
    await world.visits.story_transfer(player, room.scene, xyz, yaw, 'p11-enter',
                                      space_id=world.app.codec.wire(room.raw))
    staged.epoch = player.view.epoch
    staged.last_position = tuple(xyz)
    if room.key == MOBA:
        # The new CommonPlay subscription must follow the replacement body.
        staged.common = _common_actor(world, player)
    if not reconnect:
        return

    async def landed():
        if (member.joining is not player or not _present(world, room, staged)
                or state(world).by_pid.get(member.raw) is not room or member.left):
            return
        member.player, member.joining = player, None
        member.epoch, member.common = staged.epoch, staged.common
        member.last_position = staged.last_position
        room.touch()
        if room.phase == FIGHT:
            await _resume_fight_locked(world, room, member)

    if player.pending:
        return world.visits.defer_until_landed(player, 'p11-reconnect', landed)
    await landed()


async def _resume_fight_locked(world, room, member):
    notices = []
    if room.key in (*fair.MODES, OLD, NEW):
        # Replay only gates actually absent from this instance.
        active = {wall['serial_id'] for wall in airwalls.ledger(world).resolve(
            room.scene, (room.scene, room.raw))}
        removed = [wall['serial_id'] for wall in airwalls.initial(room.scene)
                   if wall['serial_id'] not in active]
        if removed:
            notices.append(_notice(room, member, 2 if room.key in fair.MODES else 7,
                                   dict(barrier=removed)))
    if room.key == CHIJI and member.flying:
        limit = world.tw.get('battle_grounds_landing', 1)['max_time']
        if member.drop_due or time.time() >= room.starts + limit:
            point = _aircraft(world.tw, room, limit)
            await _disembark_locked(world, member, point)
            room.touch()
            notices.append(_notice(room, member, 1, dict(pos=list(point), flying_pid=member.wire)))
    await _sync_locked(world, room, member)
    await _push(world, member.player, *notices)


async def _open(world, selected, now):
    hub = state(world)
    room = _assemble(world, selected[0][1].key, selected, now)
    for _, entry in selected:
        _drop(hub, entry)
    hub.rooms[room.raw] = room
    airwalls.ledger(world).set_active((room.scene, room.raw), airwalls.initial(room.scene))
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
            # zhulu_time[1].time_start. The earlier 272_111 timer triggers
            # the HP comparison, scene_info bounds the room lifetime.
            warmup = tw.get('zhulu_time', 1)['time_start']
            duration = min(tw.get('scene_info', room.scene)['duration'] - warmup,
                           tw.get('wanfa_events', '272_111')['e10_jishishijian'])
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
        for member in room.members.values():
            fair.activate(world.tw, room, member)
        room.touch(2, barrier=fair.open_barriers(world, room))
        room.touch(1, pids=[m.wire for m in room.members.values()])
    elif room.key == CHIJI:
        room.touch(4, state='battle')
    else:
        if room.key == MOBA:
            _moba_begin(world, room)
        else:
            barriers = list(world.tw.get(room.key + '_space', 1)['barrier'])
            airwalls.ledger(world).remove((room.scene, room.raw), barriers)
            room.touch(7, barrier=barriers)
        room.touch(6, begin_time=int(room.starts))


def _notice(room, member, event, payload):
    if room.key in fair.MODES:
        # ArenaService.arena_do_event:212, OK=1, prepare_list is a dictionary.
        return 'arena_do_event', dict(event=event, errcode=1, data=payload)
    if room.key == MOBA and isinstance(event, str):
        return _common_frame(member, event, payload)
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
                await _push(world, p, *(_notice(room, member, e, data) for e, data in notices
                                         if 'flying_pid' not in data or data['flying_pid'] == member.wire))
            except OSError as exc:
                world.app.gaps.error(exc, p.session)



# BattleFieldService.get_submit_no_by_idx:103 and BattleFieldNewService:104
# read these entrance coordinates from spaces.s4007/s4001.collection_stuffs
# [1,8,9,14]. Only referenced entrances, never a replacement placement table.
def _beacon(world, room, index, *, dropped=None):
    space = world.tw.get(room.key + '_space', 1)
    placement = world.tw.get(f'spaces.s{room.scene}.collection_stuffs', index)
    if dropped is not None:
        no, xyz = space['fire_lost'], dropped
    else:
        no, xyz = placement['collection_stuffs_no'], placement['position']
    world.tw.get('collection_stuffs', no)
    entity = world.app.entity('CollectedEntity', new_id())
    fields = dict(No=no, collect_tag=index, collector_num=0)
    obj = Actor(entity, Properties(entity.guid, COLLECTED, LIVE_VERSION, fields),
                Stationary(xyz, placement['orientation']), index, no)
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
    gaps.collect_field_buff(tw, room, member, no, now)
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
    if room.key == MOBA:
        return _zhulu_hit(world, room, source, actor, amount, now)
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


def _hidden(member):
    # buffs[505000_1] (隐身丸), ends on cast or taking damage.
    return any(fx.row.get('invisible_self_canbehit') for fx in member.effects.values())


def _can_act(world, room, member, now):
    return (room.phase == FIGHT and room.starts <= now < room.deadline and member.hp > 0
            and not member.flying and _present(world, room, member))


def forbid_move(world, player):
    """Keep ordinary movement rules outside the current private scene."""
    if spectator(world, player):
        return True
    room = battle_for(world, player)
    if not room:
        return False
    member = room.members[player.session.char.id]
    return (_present(world, room, member) and (
        not member.hp or member.restoring or battle_effects.has(member.effects, 'fb_move')))


@dataclass(frozen=True)
class CastContext:
    """Combat.begin uses this only after its own slot and learned-level checks.

    Do not change the ordinary skill list or the cooldown/target/cue path.
    SCHOOL_RES and MP use Combat.begin's existing debit function. The battle
    effects and debit end at the room boundary without a character checkpoint.
    """

    world: object
    room: Room
    member: Member
    player: object
    epoch: int
    effects: dict

    @property
    def enabled(self):
        return (self.member.player is self.player and self.member.epoch == self.epoch
                and not self.member.restoring
                and _can_act(self.world, self.room, self.member, time.time()))

    def inputs(self, main, skill, growth):
        # avatar/skill_item.py:63 COST_MP. Same level-one growth as
        # normalized_skill, with no private skill training discount.
        if self.room.key in (*fair.MODES, NEW, CHIJI):
            growth = self.world.tw.rows['skill_dmg'].get(f'{main}_1')
            skill = {}
        return growth, self.member.attrs.copy(), skill

    @staticmethod
    def clock():
        return time.time()

    def apply(self, additions, debit, *, suit=None):
        # Dismount may have yielded. A new control effect, elimination or
        # reconnect must invalidate this cast, never clear a later effect.
        now = time.time()
        if not self.enabled or self.effects != battle_effects.active(
                self.member.effects, now, self.room.scene, battle=True):
            return False
        attrs = self.member.attrs.copy()
        debit({'attr': attrs})
        if attrs['MP'] < 0 or attrs.get('SCHOOL_RES', 0) < 0:
            return False
        if attrs != self.member.attrs or additions != self.member.effects:
            self.member.attrs = attrs
            _set_effects(self.member, additions.copy())
            self.member.hp = min(self.member.maximum, self.member.hp)
            self.room.touch()
        if suit and self.member.suit_skills:
            _publish_suits(self.world, self.room, self.member, suit, now)
        return True


def _publish_suits(world, room, member, change, now):
    member.suit_cooldowns.update(change.cooldowns)
    if change.restore:
        member.hp = min(member.maximum, member.hp + change.restore)
    for no, level, area in change.allies:
        for ally in room.side(member.camp):
            if (ally is member or ally.raw not in member.suit_party or not ally.hp or not _present(world, room, ally)
                    or area is not None and math.dist(member.player.actor.body.position,
                                                       ally.player.actor.body.position) > area):
                continue
            battle_effects.apply(ally.effects, world.tw, no, now, room.scene, level=level, battle=True)
            room.touch()


def cast_context(world, player, now):
    if watch := spectator(world, player):
        return watch
    room = battle_for(world, player)
    if room is None:
        return None
    member = room.members[player.session.char.id]
    effects = battle_effects.active(member.effects, now, room.scene, battle=True)
    return CastContext(world, room, member, player, member.epoch, effects)


def _enemy_unit(room, source, actor):
    if room.bosses.get(actor.guid) is not actor or actor.body.died is not None:
        return False
    if room.key != MOBA:
        return True
    unit = room.units.get(actor.guid)
    return unit is not None and unit.camp != source.camp


def valid_party(player, actor, row):
    world = getattr(getattr(getattr(player, 'session', None), 'app', None), 'world', None)
    if spectator(world, player):
        return False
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
        return 0 in party and not heal and _enemy_unit(room, source, actor)
    target = world.players.get(actor.guid)
    if target is None or target.actor is not actor or battle_for(world, target) is not room:
        return False
    dest = room.members[target.session.char.id]
    if not _can_act(world, room, dest, now):
        return False
    if dest.camp == source.camp:
        return combat.friendly_party(world, player, actor, row)
    return 0 in party and not heal and not _hidden(dest)


def _attributes(world, room, member, now):
    effects = battle_effects.active(member.effects, now, room.scene, battle=True)
    # The ordinary adjustment helper handles rate changes but not HP_MAX.
    result = battle_effects.adjust(dict(member.attrs, HP=member.hp), effects, player_tw=world.tw)
    result['HP_MAX'] = member.maximum
    if room.key == MOBA:
        # buffs[19138_1] scales additive toughness with its charge level.
        no = world.tw.get('zhulu_warcraft', 1)['zhulu_buff']
        if no in effects:
            fx = effects[no]
            result['PVP_DMG_RE'] += fx.row['PVP_DMG_RE'] * fx.stacks - battle_effects.modifier(
                {no: fx}, 'PVP_DMG_RE')
    return result


def _set_effects(member, effects):
    """A recast starts a fresh pool. Ordinary hits keep its remainder."""
    from . import battle_hits
    for no in tuple(member.suit_shields):
        if no not in effects or effects[no] is not member.effects.get(no):
            del member.suit_shields[no]
    battle_hits.record_life(member.recorded_life, member.effects, effects, member.hp)
    member.effects = effects
    battle_effects.init_shields(effects, {'HP': member.hp, 'HP_MAX': member.maximum},
                                member.suit_shields, {})


def _restore_member(world, room, member, now):
    from . import battle_hits
    if member.recorded_life and member.hp:
        result = battle_hits.life_due(world.tw, member.recorded_life, member.effects, now, room.scene)
        if result:
            effects, saved, ready = result
            _set_effects(member, effects)
            for no in ready:
                member.recorded_life.pop(no, None)
            member.hp = min(member.maximum, max(member.hp, saved))
            room.touch()


def _member_impact(world, room, member, hit, now, source=None):
    from . import battle_hits
    _restore_member(world, room, member, now)
    effects = battle_effects.active(member.effects, now, room.scene, battle=True)
    bonus = None
    if source is not None and room.key in fair.MODES:
        def bonus(hit):
            return fair.strike_bonus(source, member, hit)
    impact = battle_hits.resolve_health(
        world.tw, hit, member.hp, member.maximum, effects, now, room.scene,
        shields=member.suit_shields, records=member.recorded_life, bonus=bonus)
    if effects != member.effects:
        _set_effects(member, effects)
    member.hp = impact.hp
    return impact


def _dead(world, room, target, now, attacker=None):
    target.died = now
    target.death_hit = None
    target.deaths += 1
    target.hp = 0
    target.channel = None
    target.effects.clear()
    target.suit_shields.clear()
    target.recorded_life.clear()
    if attacker:
        attacker.kills += 1
    if room.key in FIELDS:
        if room.key == MOBA:
            # BattleMobaService.get_revive_time:536, zhulu_reborn_param[1].
            cfg = world.tw.get('zhulu_reborn_param', 1)
            duration = min(cfg['reborn_z'], cfg['reborn_x'] + (now - room.starts) * cfg['reborn_y'])
        else:
            cfg = world.tw.get(room.key, 1)
            _drop_fire(world, room, target, now)
            duration = cfg['revive_time']
            for pid, hit_time in target.hits.items():
                if attacker and pid != attacker.raw and now - hit_time <= cfg['kill_help_time']:
                    room.members[pid].assists += 1
        if room.key == MOBA:
            window = world.tw.get('zhulu_pingfen', 1)['help_time1']
            for pid, stamp in target.hits.items():
                if attacker and pid != attacker.raw and now - stamp <= window:
                    room.members[pid].assists += 1
        target.respawn = now + duration
        if attacker:
            # SERVER_DRAFT_POLICY: a tie at timeout uses confirmed kills.
            # Missing BattleNPC health templates must never award a siege kill.
            points = 1 if room.key == MOBA else cfg['kill_score']
            room.score[attacker.camp] += points
            if room.key == MOBA:
                room.touch('26', pid=attacker.wire, kill_num=attacker.kills, to_pid=target.wire)
            else:
                room.touch(10, score=room.score.copy(), pid=attacker.wire)
    elif room.key == CHIJI:
        target.rank = 1 + sum(bool(m.hp) for m in room.members.values() if not m.left)
        dropped = Counter(target.bag)
        dropped.update(item['No'] for item in (*target.spare.values(), *target.worn.values()))
        if target.backup:
            dropped[target.backup['No']] += 1
        if dropped:
            _drop_box(world, room, target, dropped)
        target.bag.clear()
        target.spare.clear()
        target.worn.clear()
        target.backup.clear()
        room.touch(12, to_pid=target.wire, pid=attacker.wire if attacker else b'', fake_dead=False)
    target.hits.clear()
    room.touch()


def field_targets(world, player, field, now=None):
    """One filter and shared PvP cap for preflight, owner locks and damage."""
    room = battle_for(world, player)
    if not room:
        return None
    from . import battle_fields as fields
    source = room.members[player.session.char.id]
    row, cast = field.row, field.cast
    if now is None:
        now = time.time()
    # Re-evaluate range and subscription for each pulse. An old observer
    # object, a player of the opposite team or a player in another instance
    # cannot receive the friendly side of a field.
    visible = candidates_for(world, room.scene, player)
    friends, enemies = [], []
    for actor in (player.actor, *(entry.actor for entry in player.view.members.values())):
        if actor is not player.actor and visible.get(actor.guid) is not actor:
            continue
        if actor.entity.kind == 'Avatar':
            peer = world.players.get(actor.guid)
            if peer is None or peer.actor is not actor:
                continue
            member = room.members.get(peer.session.char.id)
            if not member or member.player is not peer or not _can_act(world, room, member, now):
                continue
            if source.camp == member.camp:
                if actor is not player.actor and not combat.friendly_party(world, player, actor, row):
                    continue
                selected = friends
            elif not _hidden(member):
                selected = enemies
            else:
                continue
        elif actor.entity.kind == 'Monster' and _enemy_unit(room, source, actor):
            selected = enemies
        else:
            continue
        if fields._inside(world, field, actor):
            selected.append(actor)
    limit = fields.target_limit(world.tw, row, pvp=True)
    for actors in (friends, enemies):
        actors.sort(key=lambda actor: actor.entity.wire_id != cast.target)
        if type(limit) is int and limit > 0:
            del actors[limit:]
    return friends, enemies


def resolve_field(world, player, field, now):
    """battle_fields._fire hook after TW cast registration and the pulse timer.

    A room pulse must never fall through to the PvE healing, monster reward
    or stored buff paths, including after death and during scene transfer.
    """
    room = battle_for(world, player)
    if not room:
        return False
    from . import battle_fields as fields

    source = room.members[player.session.char.id]
    row, cast = field.row, field.cast
    if (cast.epoch != player.view.epoch or not _can_act(world, room, source, now)
            or not room.starts <= field.start <= now < field.start + row['lifetime']
            or field.start <= source.died or row.get('school') != player.actor.body.school
            or not fields._attributed(world.tw, row, cast)):
        return True

    friends, enemies = field_targets(world, player, field, now)
    party = tuple(row.get('target_party') or ())
    allies = [actor for actor in friends if 1 in party or 3 in party
              or actor is player.actor and 4 in party]
    opponents = enemies if 0 in party else []
    resolved = fields._resolve_cast(world.tw, player, cast, row, field)
    affected = opponents + allies
    if resolved:
        skill, point = resolved
        healing = row['damage_calc_type'] == 6
        targets = allies if healing else opponents
        affected = targets
        if targets:
            # The TW field, not the source skill's ordinary target mode,
            # determines who takes this pulse. Buffs are processed once below.
            skill = replace(skill, row=dict(skill.row, target_party=party,
                                             type=row['damage_calc_type']))
            result = resolve_hit(world, player, targets, skill, dict(point, buffs=()), now)
            if result:
                return True
    field.last_targets = frozenset(actor.entity.wire_id for actor in affected)
    if room.phase != FIGHT:
        return True
    # battle_fields._buff_targets and _apply_one_buff implement the TW
    # target categories, chance and duration. Never call _apply_ally_buff
    # here, since that would commit a battle effect to the actual character.
    for buff in row.get('buffs') or ():
        if not hasattr(buff, 'get'):
            continue
        types = buff.get('target_type') or ()
        if types and not any(t in (0, 1, 4) for t in types):  # combat_consts: all/alive/player
            continue
        code = buff.get('target')
        if code == 1:
            targets = [player.actor]
        elif code == 12:
            targets = [player.actor] if player.actor in friends else []
        elif code in (3, 9, 13):
            targets = [a for a in friends if (a is player.actor and code != 9)
                       or (a is not player.actor and (1 in party or 3 in party))]
        elif code == 2:
            targets = opponents + allies
        elif code == 8:
            targets = enemies
        else:
            continue
        for index, actor in enumerate(targets):
            if actor.entity.kind != 'Avatar':
                continue
            member = room.members[world.players[actor.guid].session.char.id]
            if not member.hp:
                continue
            effects = member.effects.copy()
            fields._apply_one_buff(world.tw, effects, buff, index, now, room.scene, True)
            if effects != member.effects:
                _set_effects(member, effects)
                member.hp = min(member.hp, member.maximum)
                room.touch()
    return True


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
    field = point.get('field')
    if field and field.get('no') == cast.row['id'] and field.get('SKILL_POWER'):
        growth = cast.growth  # a field with its own level-one power row
    else:
        growth = fair.normalized_skill(world.tw, cast) if normalized else cast.growth
    source = room.members[player.session.char.id]
    if not point.get('damage_pct'):
        # TW hit_points[804_1_80401] is a friendly record_hp application
        # without a damage component. Keep every effect inside the room.
        if not point.get('buffs') or any(a.entity.kind != 'Avatar' or not valid_party(player, a, cast.row)
                                        for a in targets):
            return 'p11_unsupported_cue'
        staged = {source: battle_effects.active(source.effects, wall, room.scene, battle=True)}
        battle_hits._apply(world.tw, staged[source], point, 1, 0, wall, room.scene, True)
        for index, actor in enumerate(targets):
            member = room.members[world.players[actor.guid].session.char.id]
            if member not in staged:
                staged[member] = battle_effects.active(member.effects, wall, room.scene, battle=True)
            battle_hits._apply(world.tw, staged[member], point, 2, index, wall, room.scene, True,
                               source_guid=player.actor.guid)
        for member, effects in staged.items():
            if effects != member.effects:
                _set_effects(member, effects)
                room.touch()
        return
    if growth is None:
        return 'p11_unsupported_cue'
    hits = []
    for actor in targets:
        if not valid_party(player, actor, cast.row):
            return 'p11_target'
        monster = actor.entity.kind == 'Monster'
        dest = None if monster else room.members[world.players[actor.guid].session.char.id]
        heal = cast.row.get('type') == 6
        if not monster and (dest.camp == source.camp) != heal:
            return 'p11_side'
        boss = monster and (room.key != MOBA or actor.body.point.template.get('base_type') == 'BOSS')
        attacker = battle_hits.with_rates(_attributes(world, room, source, wall),
                                          source.rates, pvp=not monster)
        if source.suit_skills and battle_effects.has(source.effects, 'must_cri_next_atk'):
            attacker['MUST_CRI'] = 1
        victim = actor.body.attrs if monster else battle_hits.with_rates(
            _attributes(world, room, dest, wall), dest.rates, pvp=True)
        hit = battle_math.calculate(world.tw, 'player', attacker, victim,
                                    cast.row, growth, point, pvp=not monster, boss=boss, scene=room.scene,
                                    config=battle_math.battle_config(world))
        hits.append((actor, dest, hit))
    if _hidden(source):
        source.effects = battle_effects.active(source.effects, wall, room.scene, battle=True, casting=True)
        room.touch()
    packets = []
    attack = battle_hits._attack(player.actor, point, cast.yaw)
    landed = []
    damage = 0
    for actor, dest, hit in hits:
        amount = max(0, hit.amount)
        if dest is not None:
            impact = _member_impact(world, room, dest, hit, wall, source)
            hit, amount = impact.hit, impact.hit.amount
        if dest is None:
            if actor.guid not in room.bosses:
                continue
            effects = battle_effects.active(actor.body.effects, wall, room.scene, battle=True)
            impact = battle_hits.monster_impact(world.tw, actor.body, hit, effects, wall,
                                                attacker_effects=source.effects)
            actor.body.effects = effects
            hit, amount = impact.hit, impact.changed
            _boss_damage(world, room, source, actor, amount, wall)
        elif hit.heal:
            restored = impact.changed
            source.healed += restored
            if restored and dest.suit_skills:
                change = battle_hits.suit_event(world.tw, dest.suit_skills, dest.effects,
                                                dest.suit_cooldowns, wall, room.scene, healed=True)
                _publish_suits(world, room, dest, change, wall)
        elif amount:
            room.activity = True
            dest.hits[source.raw] = wall
            dealt = impact.changed
            source.damage += dealt
            dest.taken += dealt
            dest.channel = None
            if not dest.hp:
                _dead(world, room, dest, wall, source)
            elif dest.suit_skills:
                change = battle_hits.suit_event(
                    world.tw, dest.suit_skills, dest.effects, dest.suit_cooldowns, wall,
                    room.scene, hp=dest.hp, maximum=dest.maximum, before=dest.hp + dealt,
                    blocked=hit.blocked)
                _publish_suits(world, room, dest, change, wall)
                if change.rebound and source.hp:
                    rebound = battle_math.Hit(int(dealt * change.rebound), False, False, False)
                    reflected = _member_impact(world, room, source, rebound, wall).changed
                    source.taken += reflected
                    dest.damage += reflected
                    if not source.hp:
                        _dead(world, room, source, wall, dest)
            if room.key in fair.MODES:
                fair.recover_damage(room, source, dest, dealt, wall)
        if room.key in fair.MODES and dest is not None and dest.hp and amount:
            fair.proc(world.tw, room, source, dest, hit.heal, wall)
        if amount and not hit.heal:
            damage += impact.changed
            landed.append(dest)
        packets.append(battle_hits._behit(actor, hit, cast.row))
        if dest and dest.hp == 0:
            dest.death_hit = [attack, packets[-1]]
    if damage and source.hp and point.get('buffs'):
        outgoing = source.effects.copy()
        battle_hits.damage_shields(world.tw, outgoing, point, growth, damage, wall, room.scene)
        if outgoing != source.effects:
            _set_effects(source, outgoing)
    if landed and source.hp and source.suit_skills:
        change = battle_hits.next_attack(world.tw, source.effects,
                                         [(m.effects, ()) for m in landed if m and m.hp],
                                         wall, room.scene)
        _publish_suits(world, room, source, change, wall)
        battle_hits.suit_event(world.tw, source.suit_skills, source.effects,
                               source.suit_cooldowns, wall, room.scene, dealt=True)
    _decide(world, room, wall)
    battle_hits._packed(player.actor, attack, packets)
    if packets:
        room.touch()


async def push_hit_locked(world, player, targets):
    """imp_combat owns these locks already. Other viewers catch up in _broadcast."""
    room = battle_for(world, player)
    if not room:
        return
    victims = [a for a in targets if a is not player.actor and a.entity.kind == 'Avatar']
    for actor in (*victims, player.actor):
        peer = world.players.get(actor.guid)
        if not peer or peer.actor is not actor:
            continue
        member = room.members.get(peer.session.char.id)
        if not member or member.player is not peer or not _present(world, room, member):
            continue
        if peer is not player and not combat.owns(peer):
            # Timer pulses run under the caster lock alone. Flush victims as
            # soon as it is released, without acquiring a peer in reverse order.
            player.combat.room_pushes[peer.actor.guid] = room, peer, member.epoch
        elif peer.lock.locked():
            await _sync_locked(world, room, member)
            await combat.finish(world, peer)


async def push_pending(world, player):
    pending, player.combat.room_pushes = player.combat.room_pushes, {}
    for room, peer, epoch in pending.values():
        async with peer.lock:
            if battle_for(world, peer) is not room or peer.view.epoch != epoch:
                continue
            member = room.members[peer.session.char.id]
            if _present(world, room, member):
                await _sync_locked(world, room, member)
                await combat.finish(world, peer)



# BattleGroundsService:958–982, BagHandler:136/198 and imp_chiji:19.
STUFF = {'rpc_pick_up_chiji_stuff': 'pick_one', 'rpc_pick_up_all_chiji_stuff': 'pick_all',
         'rpc_use_chiji_stuff': 'use', 'rpc_abandon_chiji_stuff': 'abandon'}


GEAR = {
    'rpc_equip_chiji_stuff': 'equip_stuff',
    'rpc_equip_backup_chiji_stuff': 'equip_backup_stuff',
    'rpc_switch_backup_chiji_equip': 'switch_backup_equip',
    'rpc_take_off_chiji_equip': 'chiji_take_off_zhuangbei',
    'rpc_take_off_backup_chiji_equip': 'chiji_take_off_backup_zhuangbei',
}


def _box(world, room, number, serial, position, contents):
    entity = world.app.entity('InteractComEntity', new_id())
    data = dict(No=f'{number}_1', Origin_No=number, com_serial_id=serial, chiji_stuffs=dict(contents))
    fields = Properties(entity.guid, props.BOX, LIVE_VERSION, data)
    room.boxes[entity.guid] = Actor(entity, fields, Stationary(position, 0.0), serial, number)


def _centers(tw):
    # SERVER_DRAFT_POLICY: pick an archived area centre within the previous
    # circle minus the new radius. Start near the landing, keep all subsequent
    # zones nested. CounterHandler.get_two_circle_info interpolates both axes.
    cfg = tw.get(GROUND, 1)
    radii = cfg['circle_radius']
    centers = [list(cfg['start_point'])]
    areas = tw.rows['spaces.s4006.interactAreaStuff']
    points = [(r['center_coordinate'][0], r['center_coordinate'][2]) for r in areas.values()]
    for a, b in zip(radii, radii[1:]):
        prior = centers[-1]
        choices = [point for point in points if math.dist(point, prior) <= min(a-b, b or a)]
        centers.append(list(min(choices, key=lambda p: math.dist(p, prior))
                            if len(centers) == 1 and choices else fair.RANDOM.choice(choices)
                            if choices else prior))
    return centers


def _seed_areas(world, room):
    """One immutable draw per area, materialized once when a player approaches.

    SERVER_DRAFT_POLICY: choose one point at the validated region centre
    instead of guessing floor heights for scattered spawns. All areas,
    including 82, use their own inter_stuff_rate. InteractPointStuff also
    contains mounts and traps, not boxes.
    """
    tw = world.tw
    cfg = tw.get(GROUND, 1)
    areas = tw.rows['spaces.s4006.interactAreaStuff']
    for serial, row in areas.items():
        if row['inter_region_max'] <= 0 or row.get('allow_condition'):
            continue
        ids = row['inter_stuff_list']
        weights = row['inter_stuff_rate']
        require(len(ids) == len(weights) and sum(weights) > 0, fair.DB_ERROR)
        no = fair.RANDOM.choices(ids, weights=weights)[0]
        status = row['inter_stuff_state_list'][ids.index(no)]
        obj = tw.get('components', f'{no}_{status}')
        require(status == 1 and obj['stuff_id'] == no, fair.DB_ERROR)
        reward = tw.get('rewards', obj['reward_list'])
        require(reward['id'] == obj['reward_list'], fair.DB_ERROR)
        room.loot[serial] = (no, row['center_coordinate'], obj['reward_list'])
    _reveal_areas(world, room, tw.get(f"spaces.s{cfg['space_id']}.navipoint", 2)['position'])


def _reveal_areas(world, room, position):
    if not room.loot:
        return
    tw = world.tw
    reach = tw.get(GROUND, 1)['aoi_distance']
    for serial in tuple(room.loot):
        no, xyz, reward = room.loot[serial]
        if math.hypot(position[0] - xyz[0], position[2] - xyz[2]) > reach:
            continue
        contents = dict(treasure._roll(tw, reward)['stuffs'])
        if contents:
            _box(world, room, no, serial, xyz, contents)
        del room.loot[serial]


def _bag_item(item, index):
    return {key: item[key] for key in ('No', 'ID', 'durability', 'durability_max', 'bind')} | {
        'wc': 1, 'index': index}


def _ground_equip(world, room, member, name, item_id):
    # BagHandler:48–113 uses string instance IDs, switch_weapon:1013
    # passes the current main weapon id or the literal '0'.
    require(type(item_id) in (bytes, str))
    key = fair.text(item_id)
    require(key or item_id in ('', b''), fair.INVALID)
    tw = world.tw
    bag, worn, backup = member.spare.copy(), member.worn.copy(), member.backup
    if name == 'rpc_switch_backup_chiji_equip':
        main = worn.get(1)
        require(backup and key == (main['ID'] if main else '0'), 127206)
        worn[1], backup = backup, main or {}
    elif name == 'rpc_take_off_backup_chiji_equip':
        require(backup and key in ('', backup['ID']), 127206)
        key = backup['ID']
        bag[key], backup = backup, {}
    elif name == 'rpc_take_off_chiji_equip':
        slot = next((i for i, v in worn.items() if v['ID'] == key), None)
        require(slot, 127206)
        bag[key] = worn.pop(slot)
    else:
        require(key in bag, 127206)
        item = bag.pop(key)
        slot = tw.get('equips', item['No'])['subtype']
        if name == 'rpc_equip_backup_chiji_stuff':
            require(slot == 1)
            if backup:
                bag[backup['ID']] = backup
            backup = item
        else:
            if slot in worn:
                bag[worn[slot]['ID']] = worn[slot]
            worn[slot] = item
    require(len(bag) + len(member.bag) <= member.capacity, fair.FULL)
    attrs = fair.normalized(tw, member.base, member.attrs['level'], worn=worn)
    # Equipping a temporary weapon must not refill any spent resource.
    for resource in ('MP', 'GP'):
        attrs[resource] = min(member.attrs[resource], attrs[resource + '_MAX'])
    attrs['SCHOOL_RES'] = member.attrs.get('SCHOOL_RES', 0)
    member.spare, member.worn, member.backup = bag, worn, backup
    member.attrs = attrs
    member.hp = min(member.hp, member.maximum)
    room.touch()
    if name.startswith('rpc_take_off'):
        return name, 0, key.encode()
    return 'chiji_stuff_operation_back', GEAR[name], 0, dict(id=key, ID=key)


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
    # BagHandler.get_current_bag_items_count:240 counts entries, not units.
    bag, spare = member.bag.copy(), member.spare.copy()
    for no, count in taken.items():
        require(type(count) is int and count > 0)
        if no in tw.rows['equips']:
            require(len(spare) + len(bag) + count <= member.capacity, fair.FULL)
            row = tw.get('equips', no)
            for _ in range(count):
                uid = new_id().hex()
                spare[uid] = dict(equipment._entry(row), ID=uid)
            continue
        row = tw.get('stuff_items', no)
        require(row['subtype'] in tw.get('chiji_bag_config', 1)['subtype_list'])
        bag[no] = count + bag.get(no, 0)
        require(bag[no] <= row.get('wraplimit', 1), fair.FULL)
    require(len(bag) + len(spare) <= member.capacity, fair.FULL)
    # Atomic within an event loop turn, no overlap between simultaneous picks.
    member.bag, member.spare = bag, spare
    if items:
        with obj.properties.edit() as fields:
            fields['chiji_stuffs'] = items
    else:
        room.boxes.pop(obj.guid)
    room.touch()
    # BattleGroundPickupFloat._do_event:399 calls get('No') on a single
    # pickup and iteritems() on added_no for an all-items pickup.
    return dict(box_id=cid, No=number or 0, item_no=number or 0, added_no=taken, stuffs=taken)


def _consume(world, room, member, number, abandon, now):
    require(type(number) is int, 127206)
    if abandon and number in world.tw.rows['equips']:
        uid = next((i for i, v in member.spare.items() if v['No'] == number), None)
        require(uid, 127206)
        _drop_box(world, room, member, {number: 1})
        del member.spare[uid]
        room.touch()
        return dict(No=number, id=uid)
    require(number in member.bag, 127206)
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
            if effect.get('invisible_self_canbehit'):
                require(not _hidden(member), fair.BUSY)
                battle_effects.apply(member.effects, tw, row['buff_no'], now, room.scene, battle=True)
            elif effect.get('timer_add_MP'):
                # 3106022 丹青饮, buffs[505006_1]. Only the room MP changes.
                amount = int(effect['timer_add_MP'][1])
                attrs = member.attrs
                require(amount > 0 and attrs['MP'] < attrs['MP_MAX'])
                member.attrs = dict(attrs, MP=min(attrs['MP_MAX'], attrs['MP'] + amount))
            else:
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
    return dict(No=number, item_no=number, wrap_count=member.bag.get(number, 0))


def _aircraft(tw, room, elapsed):
    # flying_state.init_aircraft:99 indexes pos[route_id], zero based.
    cfg = tw.get('battle_grounds_landing', 1)
    start, end = cfg['pos'][room.route]
    fraction = min(1., max(0, elapsed) * cfg['fly_speed'] / math.dist(start, end))
    x, z = (a + (b-a) * fraction for a, b in zip(start, end))
    return x, cfg['height'], z


async def _disembark_locked(world, member, point):
    from hjyy.entities.player_avatar import apply_local_pose_locked
    player = member.player
    await apply_local_pose_locked(world, player, point, player.actor.body.yaw, time.monotonic(),
                                  source='battlefield_aircraft')
    member.last_position = point
    member.flying = member.drop_due = False


async def _jump(world, room, member, reported, now):
    tw = world.tw
    require(member.flying and room.phase == FIGHT and fair.location(reported))
    cfg = tw.get('battle_grounds_landing', 1)
    elapsed = now - room.starts
    require(0 <= elapsed <= cfg['max_time'], fair.NOT_FIGHTING)
    point = _aircraft(tw, room, elapsed)
    # SERVER_DRAFT_POLICY: accept two seconds of flight latency but always
    # use the server position. BattleGroundsService:712 installs data.pos.
    require(math.dist(point, reported) <= cfg['fly_speed'] * 2, fair.FAR)
    await _disembark_locked(world, member, point)
    room.touch()
    return point


def _ground_flag(tw, room, member, args):
    # BattleGroundsAreaMap.on_map_click_ended:3129 sends x, nav height, z.
    if args:
        pos, = args
        require(fair.location(pos))
        cfg = tw.get(GROUND, 1)
        require(math.dist((pos[0], pos[2]), cfg['start_point']) <= cfg['circle_radius'][0]
                and abs(pos[1]) <= cfg['circle_radius'][0], fair.FAR)
        member.flag = tuple(map(float, pos))
    else:
        require(member.flag)
        member.flag = ()
    room.touch()
    return _event(CHIJI, 8 if args else 9, dict(pid=member.wire, pos=list(member.flag)))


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


async def _poison(world, room, now):
    cfg = world.tw.get(GROUND, 1)
    # The client looks up hp_percent buff IDs, not literal HP percentages.
    # SERVER_DRAFT_POLICY: finish an unclaimed flight when the locked route
    # timer expires. Never grant a win solely for staying aboard.
    landing = world.tw.get('battle_grounds_landing', 1)
    for member in room.members.values():
        if member.flying and now >= room.starts + landing['max_time']:
            point = _aircraft(world.tw, room, landing['max_time'])
            if _present(world, room, member):
                # Same lock order as handle(): hub then a single player. A
                # disconnect can replace the body while this timer is queued.
                player = member.player
                async with player.lock:
                    if not member.flying:
                        continue  # Arrival or a manual jump already notified this owner.
                    if player is member.player and _present(world, room, member):
                        await _disembark_locked(world, member, point)
            if member.flying:
                # Arrival owns this transition. Do not spend a notification on an absent owner.
                member.drop_due = True
                continue
            room.touch(1, pos=list(member.last_position), flying_pid=member.wire)
    while room.last_tick + 1 <= now and room.phase == FIGHT:
        room.last_tick += 1
        elapsed = room.last_tick - room.starts
        i, radius = circle(cfg, elapsed)
        if elapsed == cfg['circle_time'][0][0]:
            room.touch(4, state='suoquan')
        center = room.centers[i]
        if i < len(cfg['circle_time']):
            start, end = cfg['circle_time'][i]
            if elapsed > start:
                fraction = min(1., (elapsed-start) / (end-start))
                center = [a + fraction*(b-a) for a, b in zip(center, room.centers[i+1])]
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
        if room.key == MOBA and room.engines:
            # wanfa_events[272_115,272_112] watches cart death and compares
            # remaining HP. Preserve the local player-kill tiebreak on a draw.
            carts = {side: actor.body.attrs['HP'] for side, actor in room.engines.items()}
            if min(carts.values()) == 0 or (now >= room.deadline and carts[1] != carts[2]):
                winner = max(carts, key=carts.get)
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


async def _advance(world, room, now):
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
        _restore_member(world, room, member, now)
        if member.effects:
            active = battle_effects.active(member.effects, now, room.scene, battle=True)
            if len(active) != len(member.effects):
                if member.suit_skills:
                    from . import battle_hits
                    if battle_hits.revealed(member.effects, active):
                        change = battle_hits.suit_event(world.tw, member.suit_skills, active,
                                                        member.suit_cooldowns, now, room.scene, revealed=True)
                        _publish_suits(world, room, member, change, now)
                _set_effects(member, active)
                member.hp = min(member.maximum, member.hp)
                room.touch()
    gaps.advance_room(world, room, now)
    if room.key == CHIJI:
        await _poison(world, room, min(now, room.deadline))
    elif room.key in (OLD, NEW):
        _field_tick(world, room, now)
    elif room.key == MOBA and now < room.deadline:
        _moba_tick(world, room, now)
    _decide(world, room, now)



def chiji_level(tw, score):
    # Levels 12..15 require an actual ranking, not just high season points.
    return max(n for n, row in tw.rows['chiji_season_level'].items()
               if 'lower' in row and score >= row['lower'])


def chiji_score(tw, rank, score, kills, total, players):
    """avatar/chiji.ChijiProp.get_new_season_score:145–181, including ceil."""
    level = chiji_level(tw, score)
    cfg = tw.get('chiji_season_level_param', level)
    placement = tw.get('chiji_season_param', rank)[f'dw_{level}']
    mean = total / players
    bonus = cfg['base_value'] * (mean - score) / max(1, score, mean)
    delta = (cfg['A'] * placement + min(cfg['kill_max'], cfg['B'] * kills)
             + max(cfg['base_value_min'], bonus))
    bound = cfg['max_score']
    return max(0, math.ceil(score + max(-bound, min(bound, delta))))


def season_end(tw, key, now, opened=0):
    """TW ChijiProp.get_next_season_time:119 and FairLunjianService:517.

    The quarterly client cutoff is 05:30 on the following first of month.
    The client function does not use the distinct 05:45 refresh_time field.
    """
    local = datetime.fromtimestamp(now, day_play.TZ)
    if key == CHIJI:
        months = tw.get('chiji_season', 1)['cal_time']
        return next(int(dt.timestamp()) for year in (local.year - 1, local.year, local.year + 1)
                    for m in months
                    if (dt := datetime(year + m // 12, m % 12 + 1, 1, 5, 30,
                                       tzinfo=day_play.TZ)) > local)
    row = tw.get(fair.ROOT, 1)
    require(row['season_type'] == 1, fair.DB_ERROR)
    refresh = tw.get('refresh_config', 1)['default_refresh_time']
    year, month = local.year, local.month
    while True:
        dt = datetime(year, month, 1, *refresh, tzinfo=day_play.TZ)
        if dt > local and (not opened or (
                day_play.game_day(tw, dt.timestamp()) - day_play.game_day(tw, opened)
                ).days > row['season_no_reward']):
            return int(dt.timestamp())
        year, month = year + month // 12, month % 12 + 1


def _season_record(world, data, key, finished):
    row = data['p11_pvp'][key]
    opened = getattr(getattr(world.app, 'config', None), 'server_open_ts', 0) or 0
    if finished < row.get('last_reward_season', 0):
        return
    if not row.get('season_end'):
        row['season_end'] = season_end(world.tw, key, finished, opened)
    row['season_games'] = row.get('season_games', 0) + 1
    if key == CHIJI:
        data[key]['season_refresh_time'] = row['season_end']


def _season_mail(world, data, pid, key, end, now):
    tw = world.tw
    row = data['p11_pvp'][key]
    if key == CHIJI:
        root = data[key]
        stage = root['max_season_score_level']
        level = tw.get('chiji_season_level', stage)
        notice = level['email_id']
        score = level.get('jiangduan_score', tw.get('chiji_season', 1)['initial_score'])
        current = chiji_level(tw, score)
        root.update(season_score=score, season_score_level=current,
                    max_season_score_level=current, new_season_score=score,
                    new_season_score_time=now, new_season_score_tag=True,
                    first_season_level=False, season_refresh_time=0)
    else:
        cfg = tw.get(fair.ROOT, 1)
        stage = row['max_map_level']
        notice = cfg['season_reward_email' + fair.suffix(key)][stage - 1]
        # SERVER_DRAFT_POLICY: use the peak stage of the completed season.
        # Apply the locked loss only above its protection floor. Keep the
        # historical game and win counters and the original private team id.
        floor = cfg['lose_score_limite']
        score = row['score']
        if score > floor:
            score = max(floor, score - cfg['lose_score'])
        row.update(score=score, max_map_level=1, map_level=1, combo_win=0, delta_score=0)
        row.pop('win_tag', None)
        row.pop('last_win_tag', None)
        data[fair.ROOT]['score'] = score
    row.update(season_end=0, season_games=0, last_reward_season=end)
    template = tw.get('npc_emails', notice)
    pack = _reward_pack(tw, template['reward_no_list'], data['base']['level'])
    tokens = [[number, pack[field]] for number, field in mail.TOKEN_FIELDS.items() if pack.get(field)]
    require(pack['stuffs'] or tokens, fair.DB_ERROR)
    return mail.prepare_record(
        tw, pid, title=template['title'], content=template['content'],
        sender=tw.get('npcs', template['sender_npc'])['npc_name'], sender_npc=template['sender_npc'],
        template_no=notice, source='p11_arena_season', reward=dict(stuffs=pack['stuffs'], tokens=tokens),
        idempotency_key=f'p11:season:{pid.hex()}:{key}:{end}', now=now)


async def season_refresh_locked(world, player, now=None):
    """Login or pre-queue rollover. Save mail and demotion in one transaction."""
    now = int(time.time() if now is None else now)
    ledger = player.actor.properties.snapshot_root('p11_pvp', View.STORE)
    due = {key: ledger[key]['season_end'] for key in (*fair.MODES, CHIJI)
           if ledger[key].get('season_games') and 0 < ledger[key].get('season_end', 0) <= now}
    if not due:
        return
    pid = player.session.char.id
    pending = {}

    def change(data):
        for key, end in due.items():
            row = data['p11_pvp'][key]
            require(row.get('season_end') == end and row.get('season_games'), fair.DB_ERROR)
            pending[key] = _season_mail(world, data, pid, key, end, now)
        return b'p11-season'

    def post(db, entity, saved):
        require(entity == pid, fair.DB_ERROR)
        for fields in pending.values():
            exists = db.execute('SELECT character_id, template_no FROM character_emails '
                                'WHERE idempotency_key=?', (fields['idempotency_key'],)).fetchone()
            if exists:
                require(tuple(exists) == (fields['character_id'], fields['template_no']), fair.DB_ERROR)
            else:
                piaomiaolu.post_mail(db, fields)

    await _write(world, player, change, extra=post)


def _common_actor(world, player):
    # common_play_consts.WANFA_MODULES[25] = ('zhulu', 'ZhuLu').
    # net/entities/common_play.create_local_entity:28 checks common_plays.
    no = world.tw.get('common_plays', 25)['id']
    entity = world.app.entity('CommonPlay', new_id())
    fields = Properties(entity.guid, props.COMMON_PLAY, LIVE_VERSION, dict(No=no, wanfa_data=dict(No=no)))
    return Actor(entity, fields, player.actor.body, template=no, instance_wide=True)


def _common_frame(member, event, data):
    # imp_common_play:16 locates the local entity by eid and forwards Str,
    # Dict to ZhuLu.do_event:45. Numeric event constants are sent as text.
    return 'rpc_common_play_do_event', event.encode(), dict(data, eid=member.common.entity.wire_id)


def _moba_begin(world, room):
    tw = world.tw
    cfg = tw.get('zhulu_time', 1)
    require(cfg['gameplay_id'] == PLAY[MOBA], fair.DB_ERROR)
    for m in room.members.values():
        no = tw.get('zhulu_reborn_param', 1)[f'buff_for{3000 + m.camp}']
        battle_effects.apply(m.effects, tw, no, room.starts, room.scene, battle=True)
    room.next_tactics = room.starts + cfg['time_zhanfa1']
    room.touch('29', cur_time=int(room.starts), time_to_refresh=cfg['time_zhanfa1'])
    gaps.open_zhulu(world, room)
    positions = tw.get('zhulu_position', 1)
    for camp in (1, 2):
        no = positions[f'nuche{camp}']
        require(no in tw.get('wanfa_events', '272_115')['e73_npc_die'], fair.DB_ERROR)
        room.engines[camp] = _zhulu_spawn(world, room, no, camp, positions[f'p_base{camp}'],
                                          room.starts, cart=True)
        room.general_due[camp] = room.starts + cfg['time_barrack1']
    room.touch('20', time_to_refresh=cfg['time_barrack1'])


def _tactic_wave(world, room, wave):
    tw = world.tw
    cfg = tw.get('zhulu_warcraft', 1)
    points = tw.get('zhulu_position', 1)
    row = next((values for values in cfg['bingfa'] if int(values[0]) == room.band), None)
    require(row, fair.DB_ERROR)
    room.buffs.clear()
    for index in range(1, len(row)):
        xyz = points[f'p_zhanfa{index}']
        number = cfg['initial_bingfa'] if wave == 0 else row[index]
        component = tw.get('components', number)
        entity = world.app.entity('InteractComEntity', new_id())
        no = component['stuff_id']
        fields = Properties(entity.guid, props.WARCRAFT, LIVE_VERSION,
                            dict(No=number, Origin_No=no, com_serial_id=index))
        room.points[index] = Actor(entity, fields, Stationary(xyz[:3], xyz[3]), index, no)
        room.buffs[index] = number
    room.warcraft_wave = wave
    room.touch('23', bingfa=list(room.buffs))


def _take_tactic(world, room, member, index, now):
    """A room-owned component can be consumed exactly once per wave."""
    require(index in room.points and index in room.buffs and _can_act(world, room, member, now))
    tw = world.tw
    actor = room.points[index]
    item = tw.get('components', room.buffs[index])
    require(math.dist(member.player.actor.body.position, actor.body.position) <= item['area'], fair.FAR)
    before = member.maximum
    # SERVER_DRAFT_POLICY: replace temporary tactic buffs, keep the separate
    # zhulu_buff stacks. The permanent equipment and original HP remain intact.
    cfg = tw.get('zhulu_warcraft', 1)
    for values in cfg['bingfa']:
        if int(values[0]) == room.band:
            for part in values[1:]:
                for no in tw.get('components', part)['buff']:
                    if no != cfg['zhulu_buff']:
                        member.effects.pop(no, None)
    for no in item['buff']:
        battle_effects.apply(member.effects, tw, no, now, room.scene, battle=True)
    member.hp = min(member.maximum, member.hp + max(0, member.maximum - before))
    del room.buffs[index]
    del room.points[index]
    room.touch('27', **_map_data(room))


def _map_data(room):
    # BattleMobaService.save_bingfa_barrack_info:851 parses item[0], item[2:].
    return dict(bingfa=sorted(room.buffs),
                barrack_infos=[f'{point}_{camp}' for point, camp in sorted(room.barracks.items())])


# The cart and general pairs have identical npcs_show / monsters_show
# model_ids 3319..3322 and 6410001 / 6410201 skills. The soldier models
# differ. Local mapping by faction, lane and weapon (proto_monsters
# 64104/64105 -> 刀盾普攻/弓箭普攻). Both central lines use the archer.
_ZHULU_COMBAT = {
    328003: 64100, 328004: 64101, 328005: 64102, 328006: 64103,
    328007: 64106, 328008: 64105, 328009: 64105, 328010: 64104,
    328011: 64109, 328012: 64108, 328013: 64108, 328014: 64107,
}


@dataclass
class FieldUnit:
    actor: Actor
    npc: int
    camp: int
    spawned: float
    origin: tuple
    route: tuple = ()
    general: int = 0
    cart: bool = False
    line: int = 0


def _zhulu_spawn(world, room, no, camp, pose, now, *, general=0, cart=False, line=0):
    tw = world.tw
    require(tw.get('npcs', no)['is_battle_type'], fair.DB_ERROR)
    number = _ZHULU_COMBAT.get(no)
    serial = line or no
    if number:
        if general or cart:
            require(tw.get('npcs_show', no)['model_id'] ==
                    tw.get('monsters_show', number)['model_id'], fair.DB_ERROR)
        point = MonsterPoint.template_at(tw, room.scene, serial, number, pose[:3], pose[3])
        level = dict(tw.get('zhulu_soldier_line', 1)['match_monsterlevel'])[room.band]
        template = dict(point.template, level=level)
        point = replace(point, template=template, attrs=battle_math.monster_attrs(tw, template))
        actor = point.create(world.app)
        actor.instance_wide = cart
        room.bosses[actor.guid] = actor
    else:
        from .p10_scene_seats import NPC, _spawn
        actor = _spawn(world, 'BattleNpc', no, serial, pose[:3], pose[3], NPC,
                       dict(No=no, serial_id=serial))
    route = ()
    if line:
        # s24001.patrol starts at the corresponding lane, in reverse
        # x order on both sides. 9/10 start east, 11/12 west.
        row = tw.rows.get('spaces.s24001.patrol', {}).get((9 if line <= 8 else 21) - line, {})
        route = tuple(row[f'point{i}'] for i in range(1, len(row)+1) if f'point{i}' in row)
    room.units[actor.guid] = FieldUnit(actor, no, camp, now, tuple(pose[:3]), route, general, cart, line)
    return actor


def _zhulu_hit(world, room, source, actor, amount, now):
    unit = room.units[actor.guid]
    actual = min(amount, actor.body.attrs['HP'])
    if not actual or source.camp == unit.camp:
        return
    actor.body.attrs['HP'] -= actual
    actor.body.publish(actor)
    room.activity = True
    if unit.npc in world.tw.get('zhulu_pingfen', 1)['gc_id']:
        source.siege += actual
    if actor.body.attrs['HP']:
        return
    actor.body.died = now
    del room.bosses[actor.guid]
    del room.units[actor.guid]
    if unit.general:
        # ZhuLu.do_event:53 and BattleMobaService.save_barrack_info:868.
        source.capture += 1
        camp = 3000 + source.camp
        room.barracks[unit.general] = camp
        room.captured_at[unit.general] = now
        room.general_due[unit.general] = now + world.tw.get('zhulu_time', 1)['time_barrack']
        room.touch('21', point=unit.general, killer_camp=camp)
        room.touch('27', **_map_data(room))
    elif unit.cart:
        room.touch('24', nuche_no=unit.npc, lose_faction=3000 + unit.camp)
    else:
        room.touch()


def _patrol(unit, speed, now):
    # No run_move_speed on the 64104..9 templates. SERVER_DRAFT_POLICY:
    # use move_speed[1].run along the 3-D route at a constant speed.
    remaining = max(0., now - unit.spawned) * speed
    actor = unit.actor
    start = unit.origin
    for end in unit.route:
        length = math.dist(start, end)
        if length and remaining < length:
            xyz = tuple(a + (b - a) * remaining / length for a, b in zip(start, end))
            yaw = math.atan2(end[0] - start[0], end[2] - start[2])
            if actor.entity.kind == 'Monster':
                actor.body.position, actor.body.yaw = xyz, yaw
            else:
                actor.body = Stationary(xyz, yaw)
            return True
        remaining -= length
        start = end
    return not unit.route


def _soldier_tick(world, room, now):
    tw = world.tw
    line, cfg = tw.get('zhulu_soldier_line', 1), tw.get('zhulu_reborn_param', 1)
    for point, due in tuple(room.general_due.items()):
        if now < due:
            continue
        del room.general_due[point]
        room.barracks.pop(point, None)
        room.captured_at.pop(point, None)
        positions = tw.get('zhulu_position', 1)
        _zhulu_spawn(world, room, positions[f'general{point}'], 0, positions[f'p_barrack{point}'],
                      due, general=point)
        room.touch('31', point=point)
    for slot in range(1, 13):
        interval = line[f'interval_soldier{slot}']
        start = room.starts + line[f'time_soldier{slot}']
        if now < start:
            continue
        wave = start + int((now - start) // interval) * interval
        for index, (number, delay) in enumerate(line[f'c_soldier{slot}']):
            due = wave + delay
            if due > now or room.waves.get((slot, index)) == wave:
                continue
            room.waves[slot, index] = wave
            no = int(number)
            camp = 1 if no in cfg['blue_soldier'] else 2
            require(camp == 1 or no in cfg['red_soldier'], fair.DB_ERROR)
            if slot >= 9:
                point = 1 if slot < 11 else 2
                if room.barracks.get(point) != 3000 + camp or due < room.captured_at[point]:
                    continue
            if sum(1 for u in room.units.values() if u.line) >= cfg['limit_soldier']:
                continue
            _zhulu_spawn(world, room, no, camp, line[f'p_soldier{slot}'], due, line=slot)
    speed = tw.get('move_speed', 1)['run']
    for guid, unit in tuple(room.units.items()):
        if not unit.line:
            continue
        if not _patrol(unit, speed, now) or (
                not unit.route and now >= unit.spawned + line[f'interval_soldier{unit.line}']):
            room.bosses.pop(guid, None)
            del room.units[guid]


def _soldier_positions(tw, room):
    # BattleMobaService.save_soldier_info:892 reads flat X/Z pairs by
    # faction. Read the live actors so a kill cannot leave a stale marker.
    limit = tw.get('zhulu_reborn_param', 1)['limit_mapsoldier']
    groups = {3001: [], 3002: []}
    for unit in room.units.values():
        if unit.line and len(groups[3000 + unit.camp]) // 2 < limit:
            x, _, z = unit.actor.body.position
            groups[3000 + unit.camp].extend((x, z))
    return groups


def _moba_tick(world, room, now):
    tw = world.tw
    cfg = tw.get('zhulu_time', 1)
    interval = tw.get('zhulu_warcraft', 1)['time_interval']
    first = room.starts + cfg['time_zhanfa1']
    if now >= room.next_tactics:
        # SERVER_DRAFT_POLICY: one initial synchronized wave, then one
        # level-specific wave per interval. Skip missed waves on a slow tick.
        wave = int((now - first) // interval)
        _tactic_wave(world, room, wave)
        room.next_tactics = first + (wave + 1) * interval
        room.touch('29', cur_time=int(now), time_to_refresh=int(room.next_tactics-now))
    for index, actor in list(room.points.items()):
        item = tw.get('components', room.buffs[index])
        near = [m for m in room.members.values() if _can_act(world, room, m, now)
                and math.dist(m.player.actor.body.position, actor.body.position) <= item['area']]
        if len(near) == 1:
            _take_tactic(world, room, near[0], index, now)
    _soldier_tick(world, room, now)


async def _common_request(world, room, member, args, now):
    eid, raw_event, data = args
    player = member.player
    require(member.common and type(eid) is bytes and eid == member.common.entity.wire_id)
    require(getattr(player.view.members.get(member.common.guid), 'actor', None) is member.common)
    require(type(data) is dict and room.phase in (PREPARE, FIGHT, DONE))
    params = {fair.text(key): value for key, value in data.items()}
    event = fair.text(raw_event)
    expected = {'avatar_id', 'command_id'} if event == 'e_broadcast_cmd' else {'avatar_id'}
    require(len(data) == len(expected) and set(params) == expected and params['avatar_id'] == member.wire)
    if event == 'e_request_map':
        packet = _common_frame(member, '27', _map_data(room))
    elif event == 'e_request_soldiers':
        packet = _common_frame(member, '30', _soldier_positions(world.tw, room))
    elif event == 'e_moba_start_jiesuan':
        require(room.phase == DONE and room.results, fair.NOT_FIGHTING)
        packet = _event(MOBA, 28, _moba_result(room))
    elif event == 'e_broadcast_cmd':
        cmd = params['command_id']
        require(type(cmd) is int and 1 <= cmd <= 9 and _can_act(world, room, member, now))
        require(now >= member.cooldowns.get('command', 0), fair.BUSY)
        member.cooldowns['command'] = now + world.tw.get('zhulu_reborn_param', 1)['time_zhiling']
        for ally in room.side(member.camp):
            if ally is member or not _present(world, room, ally):
                continue
            async with movement_delivery(ally.player.session):
                await ally.player.session.reply(*_common_frame(ally, 'e_bradcast_cmd_back', params))
        packet = _common_frame(member, 'e_bradcast_cmd_back', params)
    else:
        raise Reject(fair.INVALID)
    await _push(world, player, packet)


def _moba_stats(tw, room):
    """BattleMobaService._assemble_helper:318 and _assemble_result_helper:378.

    SERVER_DRAFT_POLICY: order each camp by a weighted sum of the six
    zhulu_pingfen dimensions. Normalize positive values by in-team rank,
    giving tied performances the same rank. No guessed global leaderboard.
    """
    cfg = tw.get('zhulu_pingfen', 1)
    results = {}
    for camp in room.score:
        squad = room.side(camp)
        for m in squad:
            results[m.raw] = dict(
                id=m.wire, xiuwei=m.wei, kill_num=m.kills, dead_num=m.deaths,
                assist_num=m.assists, gongzhan=m.capture, shuchu=m.damage,
                shengcun=m.taken, zhiliao=m.healed, gongcheng=m.siege,
                kda_score=(m.kills + cfg['c_kda'] * m.assists) / max(1, m.deaths),
                total_score=0, season_score_change=0, jifen=m.score,
                bingfa_buff=sum(fx.stacks for fx in m.effects.values()
                                if fx.row.get('No') == tw.get('zhulu_warcraft', 1)['zhulu_buff']))
        rows = [results[m.raw] for m in squad]
        for k in ('kda_score', 'shuchu', 'shengcun', 'zhiliao', 'gongcheng', 'gongzhan'):
            weight = cfg['kda' if k == 'kda_score' else k]
            for row in rows:
                if row[k] > 0:
                    index = sum(other[k] > row[k] for other in rows)
                    row['total_score'] += weight * cfg['paiming'][index]
        for row in rows:
            row['rank'] = 1 + sum(other['total_score'] > row['total_score'] for other in rows)
    return results


def _moba_result(room):
    # event 28 carries a list of statistics keyed by 'id', unlike event 272
    # which sends a {pid: stats} dictionary. Never read rankings from a caller.
    return [dict(room.results[m.raw]['stats'], id=m.wire) for m in room.members.values()]


def _moba_titles(tw, room, requested):
    require(type(requested) in (list, tuple) and 0 < len(requested) <= len(room.members))
    peers = {m.wire: m for m in room.members.values()}
    require(all(type(pid) is bytes and pid in peers for pid in requested))
    require(len(set(requested)) == len(requested))
    titles = tw.get('zhulu_time', 1)['title_show']
    result = {}
    for pid in requested:
        peer = peers[pid].player
        if not peer:
            continue
        state = peer.actor.properties
        public = state.snapshot_root('title', View.OBSERVER) if state.has_root('title') else {}
        wearing = {t['tid'] for t in public.get('equip_title', ())}
        result[pid] = next((n for n in titles if str(n) in wearing), 0)
    require(result, fair.NOT_WORLD)
    return result


def _rating(tw, key, before, own, other, verdict, idx=0):
    if not verdict or key == CHIJI:
        return before
    if key in fair.MODES:
        return fair.score(tw, before, own, other, verdict)
    # avatar/{battlefield:118,battlefield_new:69}. Both point at row 1.
    # avatar/battlefield_moba.set_map_score:53 uses the individual score
    # against the other camp's mean, then adds the per-position adjustment.
    row = tw.get('battlefield_score', 2 if key == MOBA else 1)
    base = before if key == MOBA else own
    expected = 1. / (1. + 10 ** ((other - base) / row['M']))
    k = row['K'][bisect_left(row['score_seq'], before)]
    score = min(row['final_score'], max(0, int(before + k * (int(verdict > 0) - expected))))
    if key == MOBA:
        cfg = tw.get('zhulu_pingfen', 1)
        if verdict > 0:
            score += cfg['win_zhulu'][idx]
        else:
            score = before - max(before - score - cfg['lose_zhulu'][idx], 0)
    return score


def _verdicts(tw, room):
    from .b2_pvp_social import hangup
    total = sum(m.score for m in room.members.values())
    stats = _moba_stats(tw, room) if room.key == MOBA else {}
    for m in room.members.values():
        team = room.side(m.camp)
        rivals = [r for r in room.members.values() if r.camp != m.camp]
        own = sum(a.score for a in team) / len(team)
        other = sum(a.score for a in rivals) / len(rivals)
        verdict = (1 if m.camp == room.winner else -1) if room.winner else 0
        idx = stats[m.raw]['rank'] - 1 if stats else 0
        after = _rating(tw, room.key, m.score, own, other, verdict, idx)
        detail = {}
        if stats:
            detail = stats[m.raw]
            detail.pop('id')  # immutable SQLite verdict contains no wire ids
            detail.update(season_score_change=after-m.score, jifen=after)
        rank = m.rank or (1 if verdict > 0 else 0)
        if room.key == CHIJI and verdict and rank:
            after = chiji_score(tw, rank, m.score, m.kills, total, len(room.members))
        level = chiji_level(tw, after) if room.key == CHIJI else 0
        duration = max(0, int((m.died or room.end) - room.starts))
        report = dict(key=room.key, finished=room.end, result=verdict, allied=own, enemy=other,
                      before=m.score, after=after, level=m.base['level'], kill=m.kills,
                      fires=m.fires, damage=m.damage, assist=m.assists, rank=rank,
                      season_level=level, stats=detail, tid=m.tid.hex(), duration=duration)
        if room.key in FIELDS:
            # Private receipt only. The bounded self-samples in P12 cannot
            # establish a disciplinary penalty or change the match score.
            report['hangup'] = hangup(tw, room.key, duration, getattr(m, 'hangup_seconds', 0))
        yield m.raw, report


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


def _limited(tw, ledger, no, day):
    group = kill_rewards.daily_group(tw, no)
    if group is None:
        return True
    number, limit = group
    slot = f'count{number}'
    previous = ledger.get(f'day{number}', 0)
    if day < previous:
        return False
    if day > previous:
        ledger[f'day{number}'] = day
        ledger[slot] = 0
    if ledger[slot] >= limit:
        return False
    ledger[slot] += 1
    return True


def _moba_rewards(tw, data, report):
    # BattleMobaService.check_daily_first:545 and reward_no_group.
    # 83167/83171 share one daily participation grant; 83168 is first win.
    if not report['result']:
        return ()
    cfg = tw.get('zhulu_time', 1)
    ledger = data['p11_pvp'][MOBA]
    now = report['finished']
    day = day_play.game_day(tw, now).toordinal()
    numbers = cfg['reward_win' if report['result'] > 0 else 'reward_lose']
    items, credit = [], 0
    limit = tw.get('top_limit_wanfa', 15)
    field = data[OLD]
    if now >= field['week_refresh_time']:
        field.update(week_refresh_time=lunjian.next_week(now), week_score_limit=0)
    if now >= ledger.get('week', 0):
        ledger.update(week=lunjian.next_week(now), earned=0)
    for number in numbers:
        if not _limited(tw, ledger, number, day):
            continue
        row = tw.get('rewards', number)
        if any(row.get(k) for k in ('fixed_stuff', 'gold', 'silver', 'random_stuff_list')):
            items.append(number)
            continue
        for (lo, hi), children in zip(row['reward_level_limit'], row['extra_reward_list'], strict=True):
            if not lo <= report['level'] <= hi:
                continue
            for n in children:
                if not _limited(tw, ledger, n, day):
                    continue
                pool = tw.get('rewards', n)
                for ident, low, high in pool['gamescore']:
                    require(ident == limit['link_id'] and low == high, fair.DB_ERROR)
                    credit += low
    credit = max(0, min(credit, limit['max'] - ledger['earned'],
                        tw.get('top_limit_wanfa', 1)['max'] - field['week_score_limit']))
    field['week_score_limit'] += credit
    ledger['earned'] += credit
    field['score'] += credit
    return tuple(items)


def _promotion_rewards(tw, root, report):
    # SERVER_DRAFT_POLICY: each newly attained tier once per season.
    # A demotion and recovery cannot re-award the same tier.
    peak, stage = root['max_season_score_level'], report['season_level']
    root.update(season_score_level=stage, max_season_score_level=max(peak, stage))
    if stage > peak:
        root['first_season_level'] = True
    return tuple(tw.get('chiji_season_level', n)['reward_list']
                 for n in range(peak + 1, stage + 1))


def _field_outcome(tw, data, report):
    key, now, outcome = report['key'], report['finished'], report['result']
    root, field = data[key], data[OLD]
    root['attend_num'] += 1
    root['season_score'] = report['after']
    day = day_play.game_day(tw, now).toordinal()
    if key in (MOBA, CHIJI):
        ledger = data['p11_pvp'][key]
        if 'max_day' not in ledger:
            # Older saves only have per-group day stamps.
            ledger['max_day'] = max((v for k, v in ledger.items() if k.startswith('day')), default=0)
        if day < ledger['max_day']:
            return ()
        ledger['max_day'] = day
    elif root['reward_time'] and day < day_play.game_day(tw, root['reward_time']).toordinal():
        return ()
    if key == MOBA:
        if now >= root['week_refresh_time']:
            root.update(week_refresh_time=lunjian.next_week(now), battlefield_reward_times_weekly=0)
        root['total_kill_num'] += report['kill']
        root['season_kill_num'] += report['kill']
        root['battlefield_reward_times_weekly'] += 1
        return _moba_rewards(tw, data, report)
    if key == CHIJI:
        cfg = tw.get(GROUND, 1)
        ledger = data['p11_pvp'][CHIJI]
        root.update(rank=report['rank'], survial_time=report['duration'], reward_No=cfg['chiji_reward'])
        if now >= ledger.get('week', 0):
            ledger.update(week=lunjian.next_week(now), earned=0)
        limit = tw.get('top_limit_wanfa', 7)
        no = cfg['chiji_reward']
        if not _limited(tw, ledger, no, day):
            root['battlefield_score'] = root['reward_No'] = 0
            return _promotion_rewards(tw, root, report)
        ident, low, high = tw.get('rewards', no)['gamescore'][0]
        require(ident == limit['link_id'] and low == high)
        grant = min(low, max(0, limit['max'] - ledger['earned']))
        ledger['earned'] += grant
        root['battlefield_score'] = grant
        field['score'] += grant
        return (no, *_promotion_rewards(tw, root, report))
    cfg = tw.get(key, 1)
    if now >= field['week_refresh_time']:
        field.update(week_refresh_time=lunjian.next_week(now), week_score_limit=0)
    if not root['reward_time'] or day_play.game_day(tw, root['reward_time']).toordinal() < day:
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
        if key in (*fair.MODES, CHIJI):
            _season_record(world, data, key, report['finished'])
        from . import b2_pvp_social
        b2_pvp_social.progress(data, tw, key, report['finished'], report['duration'])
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
            await _push(world, player, client_tip(fair.FULL))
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
    if room.key == MOBA:
        return _event(MOBA, 28, _moba_result(room))
    if room.key == CHIJI:
        report = room.results[member.raw]
        if report['result'] <= 0:
            return _event(CHIJI, 6, dict(rank=report['rank'], kill=member.kills, time=report['duration'],
                                         season_score=report['after'],
                                         season_score_delta=report['after'] - report['before'],
                                         season_score_level=report['season_level']))
        data = {}
        for m in room.side(member.camp):
            item, detail = winners[m.wire], room.results[m.raw]
            item.update(team_rank=1, score=detail['after'], person_rank=detail['rank'],
                        live_time=detail['duration'], season_score=detail['after'],
                        season_score_delta=detail['after'] - detail['before'],
                        season_score_level=detail['season_level'])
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
    member.restoring = True
    await _push(world, p)
    if p.space_id == room.raw and p.actor.body.spaceno == room.scene:
        dest, xyz, yaw = world.visits.return_point(p, member.origin)
        await world.visits.story_transfer(p, dest, xyz, yaw, 'p11-return')
    member.left = True
    member.bag.clear()
    member.spare.clear()
    member.backup.clear()
    member.worn.clear()
    member.shown.clear()
    room.returned.add(member.raw)


async def _reserve_room(world, room):
    if not room.results:
        room.results = dict(_verdicts(world.tw, room))
    await world.app.db.chat(store.atomic, _reserve, room.raw.hex(), room.results)


async def _settle(world, room):
    await _reserve_room(world, room)
    for m in room.members.values():
        p = m.joining or m.player
        if not _live(world, p):
            continue
        async with p.lock:
            if (m.joining or m.player) is not p or not _live(world, p):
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
    await season_refresh_locked(world, player)
    await fair.update_team_locked(world, player, now=time.time(), on_login=True)
    raw = player.session.char.id
    room = state(world).by_pid.get(raw)
    if room:
        member = room.members[raw]
        if member.left or member.player is player:
            return
        if room.phase in (LOADING, PREPARE, FIGHT) and not _live(world, member.player):
            if _live(world, member.joining):
                return
            member.joining = player
            deferred = False
            try:
                deferred = await _transfer_locked(world, room, member, reconnect=player)
            finally:
                if not deferred and member.joining is player:
                    member.joining = None
            return
        if room.phase in (ENDED, DONE):
            member.player = player
            if room.phase == DONE:
                await _push(world, player, _result(room, member))
    await _push(world, player)


async def _close_room(world, room):
    hub = state(world)
    for m in room.members.values():
        p = m.joining or m.player
        if not _live(world, p) or m.raw in room.returned:
            continue
        async with p.lock:
            if (m.joining or m.player) is p and _live(world, p):
                m.player, m.joining = p, None
                try:
                    await _return_locked(world, room, m)
                except OSError as exc:
                    world.app.gaps.error(exc, p.session)
    for raw in room.members:
        if hub.by_pid.get(raw) is room:
            del hub.by_pid[raw]
    hub.rooms.pop(room.raw, None)
    airwalls.ledger(world).clear((room.scene, room.raw))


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
        await gaps.expand_queue(world, hub, now)
        for room in list(hub.rooms.values()):
            try:
                await _advance(world, room, now)
                if room.phase in (PREPARE, FIGHT):
                    await _enter_watchers(world, hub, room)
                if room.phase in (PREPARE, FIGHT, ENDED):
                    await gaps.move_in_room(world, room, now)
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
# net/net.py:214 calls avatar.server; modules/zhulu.py:117–132 uses
# keyword arguments, with the CommonPlay id inside the payload.
KEYWORDS = {'common_play_do_event': ('eid', 'event', 'data')}
REQUESTS = {
    'common_play_do_event': 0, 'get_battlefiled_moba_statistics': 0,
    'rpc_check_cross_pvp_rank': 1, 'school_pvp_get_select_schools': 0,
    'battle_team_create': 1, 'battle_team_invite': 1, 'battle_team_deal_invite': 2,
    'battle_team_kick': 1, 'change_battle_team_leader': 1, 'leave_battle_team': 0,
    'fair_lunjian_match': 1, 'fair_lunjian_remove_match': 1, 'fair_lunjian_reward': 1,
    'fair_lunjian_collect_teji': 2, 'match_match': 1, 'match_remove_match': 1,
    'chiji_leave_feiting': 1, 'chiji_leave_space': 0, 'rpc_pick_up_chiji_stuff': 2,
    'chiji_set_flag': 1, 'chiji_unset_flag': 0, 'chiji_remove_first_season_level': 0,
    **{name: 1 for name in GEAR},
    'rpc_pick_up_all_chiji_stuff': 1, 'rpc_use_chiji_stuff': 1, 'rpc_abandon_chiji_stuff': 1,
    'battlefield_collect_lose_fire': 1, 'battlefield_fire_fire': 1,
    'revive_in_battlefield': 1, 'revive_in_battlefield_moba': 0,
    'battlefield_moba_get_weekly_combine_reward': 0,
    'get_battlefield_moba_ping_fen': 0, 'rpc_battlefield_moba_get_titles': 1,
    **{key + ending: 0 for key in FIELDS for ending in ('_match', '_remove_match')},
    **{key + ending: arity for key in (OLD, NEW) for ending, arity in (
        ('_collect_start', 1), ('_collect_buff', 2), ('_get_battle_state', 0), ('_leave_space', 0))},
}


def _key(name):
    if name in STUFF or name in GEAR or name.startswith(('chiji_', 'match_')):
        return CHIJI
    if name.startswith('fair_lunjian'):
        return fair.SINGLE
    if name.startswith('battlefield_new_'):
        return NEW
    if 'battlefield_moba' in name or name in ('common_play_do_event', 'get_battlefiled_moba_statistics'):
        return MOBA
    return OLD


def _failure(tw, name, key, code):
    if name == 'common_play_do_event':
        return client_tip(code)
    if name in fair.TEAM_EVENTS:
        return 'battle_team_event', fair.TEAM_EVENTS[name], code, dict(battle_team_type=fair.TEAM)
    if name in GEAR:
        if name.startswith('rpc_take_off'):
            return name, code, b''
        return 'chiji_stuff_operation_back', GEAR[name], code, dict(operation=GEAR[name])
    if name in STUFF:
        return 'chiji_stuff_operation_back', STUFF[name], code, dict(operation=STUFF[name])
    if name == 'school_pvp_get_select_schools':
        return _event('school_pvp', 6, dict(available=False), code)
    if name.endswith('_match'):
        return _match_event(tw, key, 2 if 'remove' in name else 1, code)
    if name == 'rpc_check_cross_pvp_rank':
        return client_tip(code)
    action = {'fair_lunjian_collect_teji': 5, 'fair_lunjian_reward': 4,
              'battlefield_fire_fire': 14, 'battlefield_collect_lose_fire': 15,
              'chiji_leave_feiting': 1, 'chiji_leave_space': 7,
              'chiji_set_flag': 8, 'chiji_unset_flag': 9,
              'get_battlefiled_moba_statistics': 272, 'get_battlefield_moba_ping_fen': 28, 'rpc_battlefield_moba_get_titles': 38,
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
                    client_tip(fair.CLOSED))
    elif name == 'chiji_remove_first_season_level':
        # BattleFieldMatchNew.show_battle_battle_grounds_score:872 clears
        # the first-promotion tip. No independent success RPC exists.
        if player.actor.properties.snapshot_root(CHIJI, View.OWNER)['first_season_level']:
            def clear(data):
                data[CHIJI]['first_season_level'] = False
                return b'p11-first-season-tip'
            await _write(world, player, clear)
        await _push(world, player)
    elif name == 'school_pvp_get_select_schools':
        result = {}

        def schools(data):
            require(data['base']['level'] >= minimum, fair.LOW)
            result['select_schools'] = fair.select_schools(tw, data, now)
            return b'p11-school-pvp'

        minimum = max(tw.get('play_index', 42)['open_level'], tw.get('school_pvp', 1)['level'])
        require(player.actor.body.level >= minimum, fair.LOW)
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
        operation = lunjian.reward_operation(tw, player.session.char.id, key, now)
        await _write(world, player, claim, operation=operation)
        await _push(world, player, _event(key, 4, result))


async def _revive_locked(world, room, member, args, now):
    require(room.key in FIELDS and room.phase == FIGHT and member.hp == 0
            and 0 < member.respawn <= now < room.deadline, fair.NOT_FIGHTING)
    xyz, yaw = _spawn(world.tw, room, member, revive=True)
    if room.key != MOBA:
        require(fair.location(args[0]) and math.dist(xyz, args[0]) < .01, fair.FAR)
    # BattleFieldService.revive:848 and BattleMobaService.revive:676
    # target this instance. Like Dungeon.revive, keep the scene subscription.
    player = member.player
    from hjyy.entities.player_avatar import apply_local_pose_locked
    await apply_local_pose_locked(world, player, xyz, yaw, time.monotonic(), source='battlefield_revive')
    member.last_position = player.actor.body.position
    member.respawn = 0
    member.death_hit = None
    member.hp = member.maximum
    room.touch(12, pid=member.wire, revived=True)
    await _push(world, player)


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
    if name == 'common_play_do_event':
        return await _common_request(world, room, member, args, now)
    if name == 'get_battlefiled_moba_statistics':
        # The 'filed' spelling is present at BattleMobaService:665.
        stats = {row['id']: row for row in _moba_stats(world.tw, room).values()}
        return await _push(world, player, _event(MOBA, 272, stats))
    if name == 'get_battlefield_moba_ping_fen':
        require(room.phase == DONE and room.results, fair.NOT_FIGHTING)
        return await _push(world, player, _event(MOBA, 28, _moba_result(room)))
    if name == 'rpc_battlefield_moba_get_titles':
        return await _push(world, player, _event(MOBA, 38, _moba_titles(world.tw, room, args[0])))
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
        pos = await _jump(world, room, member, args[0], now)
        frame = _event(CHIJI, 1, dict(pos=list(pos)))
    else:
        require(_can_act(world, room, member, now), fair.NOT_FIGHTING)
        if name in ('chiji_set_flag', 'chiji_unset_flag'):
            frame = _ground_flag(world.tw, room, member, args)
        elif name in GEAR:
            frame = _ground_equip(world, room, member, name, args[0])
        elif name in STUFF:
            if STUFF[name].startswith('pick'):
                require(len(args) == 1 or type(args[1]) is int)
                detail = _pick(world, room, member, *args)
            else:
                detail = _consume(world, room, member, args[0], STUFF[name] == 'abandon', now)
            frame = ('chiji_stuff_operation_back', STUFF[name], 0, detail)
        elif name.endswith('_collect_buff'):
            _take_buff(world, room, member, *args, now)
            await _sync_locked(world, room, member)
            return await _push(world, player)
        else:
            event = 14 if name == 'battlefield_fire_fire' else 15 if name == 'battlefield_collect_lose_fire' else 5
            _start_collect(world, room, member, event, args[0], now)
            # E_COLLECT_FIRE means completion, never acknowledge before duration.
            return
    await _sync_locked(world, room, member)
    await _push(world, player, frame)


async def intercept(session, name, args):
    """Shared collection routes must call this *before* their player lock.

    BattleFieldService._notify_interrupted:916 passes the interrupt reason,
    not the objective id. MiningCheck.interact_com_check:246 sends (eid,
    str(tool_id)). Only local room actors and verified server timers count.
    """
    if name not in ('rpc_interactcom_collect', 'rpc_abandon_collect', 'rpc_ahead_finish_collect'):
        return False
    world = session.app.world
    player = world.players.get(session.entity.guid)
    room = battle_for(world, player)
    if room is None or player.session is not session:
        return False
    async with state(world).lock, player.lock:
        if battle_for(world, player) is not room:
            return False
        member = room.members[player.session.char.id]
        now = time.time()
        if name in ('rpc_abandon_collect', 'rpc_ahead_finish_collect') and not member.channel:
            return False
        if name == 'rpc_abandon_collect':
            member.channel = None
            room.touch()
            return True
        response = ('rpc_interactcom_collect_back' if name == 'rpc_interactcom_collect'
                    else 'rpc_interactcom_finish_collect_back')
        try:
            require(_can_act(world, room, member, now), fair.NOT_FIGHTING)
            if name == 'rpc_interactcom_collect':
                require(room.key == MOBA and len(args) == 2 and type(args[1]) in (bytes, str))
                actor = _near(member, room.points, args[0], world.tw.get('zhulu_warcraft', 1)['radius'])
                _take_tactic(world, room, member, actor.placement, now)
            else:
                require(room.key in (OLD, NEW) and len(args) == 1 and member.channel)
                _, cid, finish, point = member.channel
                require(cid == args[0] and finish <= now, fair.BUSY)
                require(math.dist(point, player.actor.body.position) <= .15, fair.FAR)
                _finish_collect(world, room, member, now)
            await _sync_locked(world, room, member)
            await _push(world, player, (response, 0))
        except Reject as exc:
            await _push(world, player, (response, exc.code))
        return True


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
            require(len(args) == REQUESTS[name] + len(KEYWORDS.get(name, ())))
            require(_live(world, player) and not player.pending, fair.NOT_WORLD)
            # dispatcher flattens keywords into args. Reject the separate poker
            # protocol before resolving a room, even for a valid Zhulu eid.
            if (name == 'common_play_do_event'
                    and getattr(session, 'rpc_shape', {}).get('positional_count') == 3):
                raise Reject(fair.INVALID)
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
                            'fair_lunjian_reward', 'chiji_remove_first_season_level'):
                    return await _personal(world, player, name, args, now)
                if name == 'battlefield_moba_get_weekly_combine_reward':
                    cfg = world.tw.get('zhulu_time', 1)
                    require(player.actor.body.level >= cfg['reward_week_level'], 129298)
                    raise Reject(fair.CLOSED)  # level 160 is outside the offline level cap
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
