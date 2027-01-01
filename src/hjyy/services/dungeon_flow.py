"""TW 63.1.1.79 dungeon event graph and player projections (server-only draft).

Evidence and table discrepancies are documented in docs/dungeon_system_deep_audit.md.
A scheduled wait is not a completed event. Its side effects, including new traps,
are released only after the real condition. The wire projection separates current
state from one-shot actions so a reconnect cannot replay old cutscenes or warps.
"""
import base64
import copy
import math
import time

from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.protocol.prop_codec import encode
from hjyy.sync.schema import View
from . import airwalls
from .movement import MoveError, movement_delivery

# Event `No` values (hexm/common/consts/space_event_consts.py).
START = 1
OVER = 2
MODEL_PUT = 7
MODEL_REMOVE = 8
CUTSCENE = 9
DIALOG = 10
NPC_PUT = 14
NPC_REMOVE = 15
TELEPORT = 16
NULLEVENT = 18
WAIT_KILL = 23
RELEASE = 24
MONSTER_REMOVE = 25
INSTANCE_TITLE = 26
WEATHER = 35
BOSS_REWARD = 36
NPC_AI = 38
OPEN_GAMEPLAY = 41
DETECT_GAMEPLAY = 42
CHANGE_TIME = 44
TRAP_CHECK = 45
SOUND = 48
SOUND_STOP = 49
POPO = 50
TRIGGER_TRAP = 54
INTER_PUT = 55
REVIVE_POINT = 57
MONSTER_GAMEPLAY = 59
DELETE_TRAP = 210

TRAP_INTERACTIVE = 1
TRAP_TELEPORT = 6

# Emitted through set_space_data('space_events_<n>') to the client. Internal
# scheduling events are kept server-side only.
_EMIT_KINDS = frozenset({
    OVER, CUTSCENE, DIALOG, NPC_PUT, NPC_REMOVE, TELEPORT, NULLEVENT,
    WEATHER, BOSS_REWARD, NPC_AI, OPEN_GAMEPLAY, DETECT_GAMEPLAY,
    CHANGE_TIME, SOUND, SOUND_STOP, POPO, REVIVE_POINT,
    MODEL_PUT, MODEL_REMOVE, MONSTER_REMOVE, INSTANCE_TITLE, INTER_PUT, DELETE_TRAP,
})
_CONTROL = frozenset({START, WAIT_KILL, RELEASE, TRAP_CHECK, TRIGGER_TRAP, MONSTER_GAMEPLAY})

# space_consts.py YESU_HOUSE_* and subspace_select_dialog.py:195,214.
# subspace_options[1] binds rooms 1..5 to s2051..s2055. Each room's monster
# placements 1..5 reference the same template. All 5 templates are in monsters.
_HOUSE_FREE, _HOUSE_OCCUPIED, _HOUSE_FINISHED = 1, 2, 4

_NETWORK = (ConnectionError, OSError, TimeoutError, MoveError, ValueError)


def _sequence(value):
    if value is None:
        return ()
    if type(value) in (tuple, list):
        return tuple(value)
    return (value,)


def _level_clamp(avg, bounds):
    lo, hi = bounds
    return int(min(max(avg, lo), hi))


def boss_encounter(flow, serial):
    """Map a placement to its single payout and alternative combatants.

    A one-of-many WAIT_KILL with a direct BOSS_REWARD (e.g. s2127 81→68)
    can be won by either sibling. Room serials belong to a separate table.
    """
    number = flow.monsters.get(serial, {}).get('monster_no')
    if not number:
        return None
    for wait in flow.events.values():
        detected = wait.get('monsters_id_detected', ())
        if (wait.get('No') != WAIT_KILL or wait.get('effective_scene')
                or wait.get('number_killed') != 1 or len(detected) <= 1 or serial not in detected):
            continue
        for nxt in wait.get('next_event', ()):
            reward = flow.events.get(nxt, {})
            boss = reward.get('corresponding_boss_id')
            if (reward.get('No') == BOSS_REWARD and boss in flow.boss_numbers
                    and all(s in flow.monsters for s in detected)
                    and boss in {flow.monsters[s]['monster_no'] for s in detected}):
                return boss, tuple(s for s in detected if s != serial)
    if number in flow.boss_numbers:
        return number, ()


class EventEngine:
    """TW spaces.s*.event. A serial fires once, a wait completes only after
    its distinct placements die. Adapters own actor creation, UI and awards.
    Times are in the instance clock (monotonic or persisted wall time).
    """

    def __init__(self, scene, events, monsters, dynamic_airwalls=None):
        self.scene = scene
        self.events = events or {}
        self.monsters = monsters or {}
        self.dynamic_airwalls = dynamic_airwalls if dynamic_airwalls is not None else {}
        self.active_walls = {i for i, _ in airwalls.loaded(self.dynamic_airwalls)}
        self._seq = 0
        self.scheduled = []  # (due, insertion order, serial)
        self.fired = set()
        self.fired_order = []
        self.armed = {}
        self.killed = set()
        self.blocked = set()
        self.gaps = []
        self.ended = False
        self.ended_at = None
        self.over_event = None

    def schedule_start(self, world, now):
        start = min((n for n, row in self.events.items() if row.get('No') == START), default=None)
        if start is None:
            self._gap(world, f'spaces.s{self.scene}.event', 'missing_start_event')
        else:
            self._schedule(start, now)

    @staticmethod
    def health_edges(row, maximum):
        # Both fractional and whole-percent forms occur in spaces.s*.monster.
        for threshold, event in zip(row.get('trigger_hp_percent', ()),
                                    row.get('events_triggered_by_hp', ())):
            yield math.floor(maximum * (threshold / 100 if threshold > 1 else threshold)), event

    def trigger_health(self, row, hp, maximum, now, *, dead=False):
        for limit, event in self.health_edges(row, maximum):
            if dead or hp <= limit:
                self._schedule(event, now)

    def _next_seq(self):
        self._seq += 1
        return self._seq

    def _gap(self, world, subject, reason):
        record = (subject, reason)
        if record in self.gaps:
            return
        self.gaps.append(record)
        gaps = getattr(getattr(world, 'app', None), 'gaps', None)
        if gaps is not None and hasattr(gaps, 'record'):
            try:
                gaps.record('dungeon_flow', subject, reason)
            except Exception:
                pass

    def _schedule(self, event_serial, due):
        if event_serial in self.fired or event_serial in self.blocked:
            return
        if any(item[2] == event_serial for item in self.scheduled):
            return
        self.scheduled.append((due, self._next_seq(), event_serial))

    def _schedule_successors(self, world, inst, row, now):
        successors = _sequence(row.get('next_event'))
        delays = _sequence(row.get('next_event_delay'))
        for index, successor in enumerate(successors):
            if type(successor) is not int:
                continue
            if successor not in self.events:
                self._gap(world, f'spaces.s{self.scene}.event.{successor}', 'missing_event')
            delay = delays[index] if index < len(delays) else 0
            if type(delay) not in (int, float) or not math.isfinite(delay) or delay < 0:
                delay = 0
            self._schedule(successor, now + float(delay))

    def _wait_kill_ready(self, world, row):
        detected = tuple(row.get('monsters_id_detected') or ())
        need = row.get('number_killed')
        valid = []
        for serial in detected:
            if serial not in self.monsters:
                self._gap(world, f'spaces.s{self.scene}.monster.{serial}',
                          'missing_wait_kill_monster')
                continue
            valid.append(serial)
        if need is None:
            need = len(detected)
        if (type(need) is not int or not 0 < need <= len(set(valid))
                or len(set(valid)) != len(detected)):
            self._gap(world, f'spaces.s{self.scene}.event.{row.get("serial_id", "?")}',
                      'invalid_wait_kill')
            return False
        killed = sum(1 for serial in valid if serial in self.killed)
        return killed >= need

    def _validate(self, world, number, row, kind):
        return kind in (START, RELEASE, WAIT_KILL, OVER, MODEL_PUT, MODEL_REMOVE, DIALOG, CUTSCENE)

    def _defer(self, world, inst, number, row, kind):
        return False

    def _advance_extra(self, world, inst, now):
        return False

    def _on_wait(self, world, inst):
        pass

    def _fire_event(self, world, inst, number, now):
        if number in self.fired:
            return False
        row = self.events.get(number)
        if not row or not self._validate(world, number, row, row.get('No')):
            if number not in self.blocked:
                self.blocked.add(number)
                self._gap(world, f'spaces.s{self.scene}.event.{number}',
                          'unsupported_event' if row else 'missing_event')
            return False
        self.fired.add(number)
        self.fired_order.append(number)
        if row['No'] == WAIT_KILL:
            self.armed[number] = row
            self._on_wait(world, inst)
        elif not self._defer(world, inst, number, row, row['No']):
            self._complete(world, inst, number, row, now)
        return True

    def _release_points(self, world, row):
        return row.get('monster_id_released') or ()

    def _complete(self, world, inst, number, row, now):
        for serial in self._release_points(world, row):
            self._station(world, inst, serial)
        if row['No'] == MODEL_PUT:
            self.active_walls.update(row.get('model_put', ()))
        elif row['No'] == MODEL_REMOVE:
            self.active_walls.difference_update(row.get('model_removed', ()))
        elif row['No'] == OVER and not self.ended:
            self.ended = True
            self.ended_at = now
            self.over_event = number
        self._after_event(world, inst, number, row, now)
        self._schedule_successors(world, inst, row, now)

    def run_due(self, world, inst, now, *, deadline=math.inf, replay=False):
        # Each event is consumed once. A gate may arm on the same tick as
        # a release or after its targets died. Never count a serial twice.
        while True:
            due = min(self.scheduled, default=None)
            if due and due[0] <= now and due[0] < deadline:
                self.scheduled.remove(due)
                self._fire_event(world, inst, due[2], due[0] if replay else now)
                continue
            for serial in sorted(self.armed):
                row = self.armed[serial]
                if self._wait_kill_ready(world, row):
                    self._on_wait(world, inst)
                    del self.armed[serial]
                    self._complete(world, inst, serial, row, now)
                    break
            else:
                if not self._advance_extra(world, inst, now):
                    return


class DungeonFlow(EventEngine):
    """One instance's live event DAG state plus client synchronization."""

    def __init__(self, scene, events, quests, navipoints, traps, npcs, monsters,
                 dynamic_airwalls, interact_points, boss_numbers, avg_level,
                 level_bounds, instance_name=''):
        super().__init__(scene, events, monsters, dynamic_airwalls)
        self.quests = quests or {}
        self.navipoints = navipoints or {}
        self.traps = traps or {}
        self.npcs = npcs or {}
        self.interact_points = interact_points or {}
        self.boss_numbers = tuple(boss_numbers or ())
        self.monster_level = _level_clamp(avg_level, level_bounds)
        self.instance_name = instance_name

        # Quest rows describe UI targets. An explicit creation event, possibly
        # delayed, takes precedence over a reference in a quest (e.g. s2041).
        self.trap_sources = {i for row in self.events.values()
                             for i in row.get('trap_no_created', ())}
        self.combat_events = {i: r for i, r in self.monsters.items()
                              if r.get('jinzhan_chufa_event') or r.get('events_triggered_by_hp')}

        # DAG / scheduler state.
        self.started = False
        self.started_at = 0.0
        self.last_now = 0.0
        self._clock_anchored = False
        self.trap_checks = {}          # TRAP_CHECK event serial -> row
        self.quest = 0
        self.monster_target = {}       # {monster_no: [killed, goal]}
        self.trap_target = {}          # {trap_tag: [done, goal]}
        self.released = set()          # monster serials spawned by flow/preload
        self.created_traps = {i for i, row in self.traps.items() if row.get('is_loaded')}
        self.triggered_traps = set()
        self.used_portals = set()      # (wire pid, serial) for this attempt
        self.npcs_present = {i for i, row in self.npcs.items() if row.get('is_loaded')}
        self.teleports = []            # due time, event, recipient generation(s)
        self.entities_dirty = False
        self.countdown = None
        self.movies = {}               # callback id -> animation number
        self.playing = {}              # player -> callback id
        self.weather = None
        self.time_setting = None
        self.ambient = None
        self.ambient_views = {}
        self.revive_points = set()
        self.revive_point = None
        self.save_points = {}
        self.checkpoint = None
        self.boss_reward_events = set()
        self.gameplay_open = set()
        self.gameplay_done = set()
        self.gameplay_checks = {}
        self.monster_checks = {}
        self.monster_deadlines = {}
        self.room_members = {}
        self.room_targets = {}
        self.room_options = {}
        self.room_roster = set()
        self.room_owners = {}
        self.room_exits = {}
        self.room_returned = set()
        self.room_notices = set()
        self.point_actors = {}
        self.point_actions = {}
        self.point_holds = {}
        self.point_pulses = {}
        self.deleted_traps = set()
        self.boss_walls = set()
        self._wall_scope = None
        self.interactive = {sid for sid, x in self.interact_points.items() if x.get('is_loaded')}
        self.used_points = set()
        self.emitted_events = []       # history, never replay one-shot effects
        self.initial_ops = ()
        self.joined = set()
        self.issued_movies = set()
        self.outbox = []               # pending client ops
        self.boss_battle_keys = {}     # boss_no -> active boss_in_battle key
        self.over_notified = False
        self.guidance_dirty = False

    # ------------------------------------------------------------------ build
    @classmethod
    def for_instance(cls, world, inst):
        rows = world.tw.rows
        events = rows.get(f'spaces.s{inst.spaceno}.event')
        quests = rows.get(f'spaces.s{inst.spaceno}.quest')
        if not events or not quests:
            return None
        scene_info = rows.get('scene_info', {}).get(inst.spaceno, {})
        guide = rows.get('instance_guide', {}).get(inst.spaceno, {})
        bounds = scene_info.get('monster_level_min_max') or (1, 999)
        flow = cls(
            inst.spaceno, events, quests,
            rows.get(f'spaces.s{inst.spaceno}.navipoint') or {},
            rows.get(f'spaces.s{inst.spaceno}.trap') or {},
            rows.get(f'spaces.s{inst.spaceno}.npc') or {},
            rows.get(f'spaces.s{inst.spaceno}.monster') or {},
            airwalls.scene(inst.spaceno),
            rows.get(f'spaces.s{inst.spaceno}.interactPointStuff') or {},
            inst.boss_numbers, inst.avg_level, bounds,
            guide.get('instance_name', ''),
        )
        if scene_info.get('is_progress_save'):
            flow.save_points = rows.get(f'spaces.s{inst.spaceno}.save_point', {})
        for event in events.values():
            if event['No'] == OPEN_GAMEPLAY:
                flow.room_options = rows.get('subspace_options', {}).get(event.get('open_gameplay_id'), {})
                break
        return flow

    def _location(self, inst, index):
        point = self.navipoints.get(index)
        if point is None or not point.get('position'):
            return None
        return tuple(map(float, point['position'])), float(point.get('yaw', inst.orientation))

    def _checkpoint(self, world, inst, number, quest):
        save = self.save_points.get(quest)
        if not save or save['event'] != number:
            return
        row = self.quests.get(quest, {})
        location = self._location(inst, row.get('birth_point'))
        if not row.get('is_save_point') or not location:
            self._gap(world, f'spaces.s{self.scene}.save_point.{quest}', 'invalid_checkpoint')
            return
        pos, yaw = location
        self.checkpoint = dict(save_point_no=quest, pos=list(pos), yaw=yaw)

    def spawn_point(self, inst, *, reenter=False):
        if reenter and self.checkpoint:
            return tuple(self.checkpoint['pos']), self.checkpoint['yaw']
        if self.revive_point is not None:
            return self.revive_point
        if self.checkpoint:
            return tuple(self.checkpoint['pos']), self.checkpoint['yaw']
        return inst.entrance, inst.orientation

    # --------------------------------------------------------------- utilities
    def _station(self, world, inst, serial):
        row = self.monsters.get(serial)
        if row is None:
            self._gap(world, f'spaces.s{self.scene}.monster.{serial}', 'missing_monster')
            return None
        actor = inst.by_serial.get(serial)
        if actor is not None:
            return actor
        if serial in self.killed:
            return None
        from .dungeon import dungeon_point
        number = row['monster_no']
        point = dungeon_point(world.tw, self.scene, serial, number, self.monster_level)
        actor = point.create(world.app)
        inst.monsters[actor.guid] = actor
        inst.by_serial[serial] = actor
        if boss_encounter(self, serial):
            inst.boss_actors.setdefault(number, actor)
        self.released.add(serial)
        self.entities_dirty = self.guidance_dirty = True
        return actor

    def preload_initial(self, world, inst):
        """is_loaded is the only permission to spawn before RELEASE."""
        for serial, row in self.monsters.items():
            if row.get('is_loaded'):
                self._station(world, inst, serial)

    def _combat_triggers(self, world, inst, now):
        # Poll only placements with explicit edges. A lethal hit may cross
        # all thresholds between two ticks and clear hate before this runs.
        for serial, row in self.combat_events.items():
            actor = inst.by_serial.get(serial)
            if actor is None:
                continue
            body = actor.body
            hp = body.attrs.get('HP')
            maximum = body.attrs.get('HP_MAX')
            if hp is None or not maximum or maximum <= 0:
                continue
            if (not body.hate and not body.target and hp >= maximum
                    and body.died is None and serial not in self.killed):
                continue
            entry = row.get('jinzhan_chufa_event')
            if entry:
                self._schedule(entry, now)
            self.trigger_health(row, hp, maximum, now, dead=body.died is not None)

    def notice_linked_wave(self, inst, player, now):
        """Re-engage the current pack using its live positions and leash.

        TW s2040.monster[30..41].link_id=30, [30].jinzhan_chufa_event
        -> event[10] -> WAIT_KILL[11]. Android W2521–2529: the survivors
        reset home outside sight (8), still inside release_range (15).
        Server-only inference: a casualty alerts linked guards still in
        this active fight. No pull across waves, rooms or release bounds.
        """
        if self.ended:
            return
        for wait in self.armed.values():
            if wait.get('No') != WAIT_KILL:
                continue
            ids = wait.get('monsters_id_detected', ())
            links = {self.monsters[i].get('link_id') for i in ids if i in self.killed and i in self.monsters}
            for serial in ids:
                link = self.monsters.get(serial, {}).get('link_id')
                if not link or link not in links or serial in self.killed:
                    continue
                mob = inst.by_serial.get(serial)
                if mob is None or mob.guid not in player.view.members:
                    continue
                body = mob.body
                row = body.point.template
                if (not body.point.attack or body.retired or body.resolving or body.returning
                        or body.died is not None or body.hate or body.target
                        or row.get('aggro_type') != 0 or not row.get('release_range')
                        or not body._eligible(player)):
                    continue
                body.last_step = now
                body.hate[player.actor.guid] = 0

    def _rebase_clock(self, now_mono):
        """Allow unit tests to drive the flow with their own monotonic origin."""
        if not self._clock_anchored:
            self._clock_anchored = True
            if abs(now_mono - self.started_at) > 1.0:
                delta = self.started_at - now_mono
                self.scheduled = [(due - delta, seq, serial)
                                  for due, seq, serial in self.scheduled]
                self.teleports = [(due - delta, n, members)
                                  for due, n, members in self.teleports]
                self.started_at = now_mono
        return now_mono

    # ------------------------------------------------------------ state emit
    def _push(self, *op):
        self.outbox.append(op)

    def _emit_event(self, number, row):
        kind = row.get('No')
        if kind not in _EMIT_KINDS:
            return
        # imp_space_event:76-79 forwards the serial to dungeon_optimize.
        # Only the cutscene handler reads both values out of the payload.
        if kind == CUTSCENE:
            if not row.get('anim_id'):
                return
            callback = base64.b64encode(new_id())
            self.movies[callback] = row['anim_id']
            value = {'No': row['anim_id'], 'id': callback}
        elif kind == DIALOG and not row.get('dialog_id'):
            return
        else:
            value = number
        self.emitted_events.append((number, copy.deepcopy(value)))
        self._push('space', f'space_events_{number}', value)

    def _set_quest(self, world, inst, quest):
        if type(quest) is not int:
            return False
        if quest not in self.quests:
            self._gap(world, f'spaces.s{self.scene}.quest.{quest}', 'missing_quest')
            return False  # misc.is_critical_quest dereferences the missing row.
        changed = quest != self.quest
        if changed:
            self.quest = quest
            self.guidance_dirty = True
            self._push('space', 'quest_no', quest)
            self._arm_quest_traps(quest)
        return changed

    def _arm_quest_traps(self, quest):
        for serial in self.quests[quest].get('trap_id', ()):
            row = self.traps.get(serial)
            if (row and serial not in self.deleted_traps and serial not in self.trap_sources
                    and row.get('type') in (None, 0, TRAP_INTERACTIVE)):
                self.created_traps.add(serial)

    def _emit_targets(self, world, inst, *, force=False):
        progress = {}
        if self.gameplay_checks:
            for targets in self.room_targets.values():
                for serial in targets:
                    entry = progress.setdefault(inst.by_serial[serial].template, [0, 0])
                    entry[0] += int(serial in self.killed)
                    entry[1] += 1
        for row in (*self.armed.values(), *self.monster_checks.values()):
            detected = row.get('monsters_id_detected') or ()
            targets = {}
            for monster_serial in detected:
                monster = self.monsters.get(monster_serial)
                if monster is None:
                    self._gap(world, f'spaces.s{self.scene}.monster.{monster_serial}',
                              'missing_wait_kill_monster')
                    continue
                number = monster['monster_no']
                entry = targets.setdefault(number, [0, 0])
                entry[0] += 1 if monster_serial in self.killed else 0
                entry[1] += 1
            # DungeonKillRequest:33–50 merges counters by displayed name.
            # For one named group with a partial quota, show the authored
            # goal once, without inventing a quota for any one template.
            need = row.get('number_killed')
            if targets and type(need) is int and 0 < need < len(detected):
                names = {world.tw.rows['monsters_show'].get(n, {}).get('name') for n in targets}
                if len(names) == 1 and all(names):
                    done = sum(count for count, _ in targets.values())
                    targets = {next(iter(targets)): [min(done, need), need]}
            for number, (done, goal) in targets.items():
                entry = progress.setdefault(number, [0, 0])
                entry[0] += done
                entry[1] += goal
        if progress != self.monster_target or force:
            self.monster_target = progress
            self._push('space', 'monster_target', copy.deepcopy(progress))

    def _emit_trap_target(self, world, inst, *, force=False):
        quest = self.quests.get(self.quest) or {}
        groups = {}
        # Some difficulties bind a named group only via the active
        # TRAP_CHECK. Do not show other, pre-created traps from later waves.
        required = set(quest.get('trap_id') or ())
        for check in self.trap_checks.values():
            required.update(check.get('check_trap_id') or ())
        for serial in sorted(required):
            row = self.traps.get(serial)
            if row is None:
                self._gap(world, f'spaces.s{self.scene}.trap.{serial}', 'missing_quest_trap')
                continue
            # DungeonTrapRequest._get_no:23–43 resolves a tag by scanning
            # named rows. A synthetic -1 would display "陷阱[-1]不存在".
            tag = row.get('tag')
            if (row.get('type') == TRAP_TELEPORT or type(tag) is not int or not row.get('name')
                    or serial in self.deleted_traps or serial not in self.created_traps):
                continue
            entry = groups.setdefault(tag, [0, 0])
            entry[1] += 1
            if serial in self.triggered_traps:
                entry[0] += 1
        if groups != self.trap_target or force:
            self.trap_target = groups
            self._push('space', 'trap_target', copy.deepcopy(groups))

    # ------------------------------------------------------------------ start
    def start(self, world, inst, now_mono):
        if self.started:
            return
        self.started = True
        if (fn := getattr(airwalls, 'ledger', None)) and getattr(inst, 'space_id', None):
            raw = inst.space_id if len(inst.space_id) == 12 else world.app.codec.parse(inst.space_id)
            self._wall_scope = fn(world), (self.scene, raw)
            self._publish_walls()
        self.started_at = now_mono
        self.last_now = now_mono
        self.schedule_start(world, now_mono)
        self.pump(world, inst, now_mono)
        # No players can be present before the instance is registered/entered;
        # the entry snapshot carries the complete state and fired events.
        self.initial_ops = tuple(self.outbox)
        self.outbox.clear()

    # --------------------------------------------------------------- firing DAG
    def _trap_check_ready(self, world, row):
        wanted = tuple(row.get('check_trap_id') or ())
        if not wanted:
            self._gap(world, f'spaces.s{self.scene}.event.{row.get("serial_id", "?")}',
                      'empty_check_trap')
            return False
        for serial in wanted:
            if serial not in self.traps:
                self._gap(world, f'spaces.s{self.scene}.trap.{serial}', 'missing_check_trap')
                return False
            if serial not in self.triggered_traps:
                return False
        return True

    def _apply_action(self, world, inst, number, row, kind, now):
        if kind in (NPC_PUT, NPC_REMOVE, MONSTER_REMOVE, INTER_PUT, DELETE_TRAP) or row.get('trap_no_created'):
            self.entities_dirty = self.guidance_dirty = True
        if row.get('trap_no_created'):
            for serial in row['trap_no_created']:
                if serial not in self.traps:
                    self._gap(world, f'spaces.s{self.scene}.trap.{serial}',
                              'missing_trap_no_created')
                    continue
                if serial not in self.deleted_traps:
                    self.created_traps.add(serial)
        if kind == MONSTER_REMOVE:
            for serial in row.get('monster_id_removed', ()):
                actor = inst.by_serial.pop(serial, None)
                if actor is not None:
                    inst.monsters.pop(actor.guid, None)
                    if inst.boss_actors.get(actor.template) is actor:
                        inst.boss_actors.pop(actor.template)
                    actor.body.retired = True
                self.released.discard(serial)
        elif kind == TRIGGER_TRAP:
            for serial in row.get('trigger_trap_id', ()):
                self.trigger_trap(world, inst, serial, now=now)
        elif kind == INTER_PUT:
            for serial in row.get('inter_put', ()):
                if serial not in self.interact_points:
                    self._gap(world, f'spaces.s{self.scene}.interactPointStuff.{serial}',
                              'missing_interaction_point')
                else:
                    self.interactive.add(serial)
        elif kind == DELETE_TRAP:
            for serial in row.get('e_210_delete_tap', ()):
                self.created_traps.discard(serial)
                self.deleted_traps.add(serial)
        elif kind == NPC_PUT:
            self.npcs_present.update(s for s in row.get('npc_put', ()) if s in self.npcs)
        elif kind == NPC_REMOVE:
            for npc in row.get('npc_removed') or ():
                self.npcs_present.discard(npc)
        elif kind == TELEPORT:
            # Five rows only create portals. A real warp must have both
            # fields read by SpaceEventHandlerManager._handle_teleport.
            if row.get('tele_des') is not None and row.get('tele_face') is not None:
                # Re-entering a copy can reuse the avatar GUID. A delayed
                # relocation belongs only to the connection and world view
                # which saw the encounter begin.
                recipients = {
                    pid: (member.session.session_id, member.view.epoch)
                    for pid in inst.members_in_space
                    if (member := world.players.get(inst.member_guids.get(pid)))
                    and not member.pending and member.actor.body.spaceno == self.scene
                }
                self.teleports.append((now + row.get('tele_delay', 0), number, recipients))
                return
        elif kind == WEATHER:
            self.weather = row.get('weather_id')
            self._push('climate')
        elif kind == CHANGE_TIME:
            self.time_setting = row.get('change_time')
            self._push('climate')
        elif kind == SOUND and row.get('bofang_yinxiao_lujing') and not row.get('effective_scene'):
            # SpaceEventHandlerManager:94–115,226–236. The current
            # parent ambience can start while the whole party is still
            # in child rooms. Those views cannot handle the parent's row.
            self.ambient = number
        elif kind == SOUND_STOP and not row.get('effective_scene'):
            self.ambient = None
            self.ambient_views.clear()
        elif kind == POPO:
            if row.get('popo_no_50') in world.tw.rows.get('player_popo_text', {}):
                self._push('rpc', 'rpc_space_popo_event', number)
        elif kind == INSTANCE_TITLE and row.get('instance_name_anim'):
            self._push('rpc', 'rpc_instance_create_effect', row['instance_name_anim'])
        elif kind == BOSS_REWARD:
            boss_no = row.get('corresponding_boss_id')
            if boss_no is not None:
                self.boss_reward_events.add(boss_no)
        elif kind == REVIVE_POINT:
            for revive in _sequence(row.get('activate_revive_point')):
                if isinstance(revive, int):
                    self.revive_points.add(revive)
                    point = self._location(inst, revive)
                    if point is not None and self.navipoints[revive].get('No') == 11:
                        self.revive_point = point
                    else:
                        self._gap(world, f'spaces.s{self.scene}.navipoint.{revive}', 'invalid_revive_point')
        elif kind == OPEN_GAMEPLAY:
            gameplay = row.get('open_gameplay_id')
            self.room_roster.update(inst.members_in_space)
            self.gameplay_open.add(gameplay)
            self._push('rpc', 'rpc_instance_yesu_wanfa_init')
            self.outbox.extend(self.room_ops())
        elif kind == OVER:
            if self.countdown:
                self._push('space_del', self.countdown[0])
                self.countdown = None
        self._emit_event(number, row)

    def _validate(self, world, number, row, kind):
        if (kind not in _CONTROL and kind not in _EMIT_KINDS
                or kind == OPEN_GAMEPLAY and row.get('open_gameplay_id') != 1
                or kind == DETECT_GAMEPLAY and row.get('detect_gameplay_id') != 1
                or kind == TRIGGER_TRAP and (not row.get('trigger_trap_id')
                    or any(i not in self.traps or i in self.deleted_traps for i in row['trigger_trap_id']))):
            self.blocked.add(number)
            self._gap(world, f'spaces.s{self.scene}.event.{number}', f'unsupported_event_type_{kind}')
            return False
        if kind == MONSTER_GAMEPLAY and (not row.get('monsters_id_detected')
                                         or not row.get('monster_gameplay_finish')):
            self.blocked.add(number)
            self._gap(world, f'spaces.s{self.scene}.event.{number}', 'empty_monster_gameplay')
            return False
        if kind == OVER and self._outstanding_requirements():
            self.blocked.add(number)
            self._gap(world, f'spaces.s{self.scene}.event.{number}', 'premature_over')
            return False
        return True

    def _on_wait(self, world, inst):
        self.guidance_dirty = True
        self._emit_targets(world, inst, force=True)

    def _defer(self, world, inst, number, row, kind):
        if kind == TRAP_CHECK:
            self.trap_checks[number] = row
            self._emit_trap_target(world, inst)
        elif kind == DETECT_GAMEPLAY:
            self.gameplay_checks[number] = row
        elif kind == MONSTER_GAMEPLAY:
            self.monster_checks[number] = row
            self._emit_targets(world, inst, force=True)
        else:
            return False
        return True

    def _after_event(self, world, inst, number, row, now):
        """Only completed gates can publish a new quest or arm its objects."""
        if row['No'] in (MODEL_PUT, MODEL_REMOVE):
            self._publish_walls()
        self._apply_action(world, inst, number, row, row['No'], now)
        quest = row.get('is_quest_updated')
        changed = bool(quest) and self._set_quest(world, inst, quest)
        if quest:
            self._checkpoint(world, inst, number, quest)
        if changed or row['No'] in (WAIT_KILL, MONSTER_GAMEPLAY):
            self._emit_targets(world, inst)
        self._emit_trap_target(world, inst, force=changed)

    def _advance_extra(self, world, inst, now):
        for serial in sorted(self.trap_checks):
            row = self.trap_checks[serial]
            if self._trap_check_ready(world, row):
                del self.trap_checks[serial]
                self._complete(world, inst, serial, row, now)
                return True
        return self._advance_gameplay(world, inst, now)

    def pump(self, world, inst, now):
        self.last_now = max(self.last_now, now)
        self._combat_triggers(world, inst, now)
        self.run_due(world, inst, now)
        for due, number, members in tuple(self.teleports):
            if due <= now:
                self.teleports.remove((due, number, members))
                self._push('warp', number, members)

    # --------------------------------------------------------------- gameplay
    def room_for(self, pid):
        return next((n for n, owner in self.room_members.items() if owner == pid), None)

    def room_scene(self, pid):
        room = self.room_for(pid)
        if room and room not in self.room_returned:
            return self.room_options[f'room{room}_no']

    def room_chooser_quest(self):
        # duiying_npc_id, unlike yesu_choose_room, is present for every difficulty.
        if self.room_options:
            return next((n for n, row in self.quests.items()
                         if row.get('duiying_npc_id') in self.npcs), None)

    def room_chooser(self):
        quest = self.quests.get(self.room_chooser_quest(), {})
        return self.npcs.get(quest.get('duiying_npc_id'))

    def room_ops(self):
        """space_consts.py:23–30, imp_space_event.py:69–72,456–464."""
        if not self.room_options:
            return []
        return [('space', 'yesu_select_house_key', dict(self.room_members)),
                ('space', 'yesu_select_house_key_ex', self.room_status())]

    def room_status(self):
        """TW SubspaceSelectOptions.refresh_rooms and RoomItem.set expect [status, pids]."""
        result = {}
        for room, _ in enumerate(self.room_options.get('gefangjian_guaiwusiwang', ()), 1):
            targets = self.room_targets.get(room)
            if not targets:
                result[room] = [_HOUSE_FREE, []]
            else:
                status = _HOUSE_FINISHED if room in self.room_exits else _HOUSE_OCCUPIED
                result[room] = [status, [self.room_members[room]]]
        return result

    def select_room(self, world, inst, pid, room, now):
        """Bind a child room to this player and validate its authored death set."""
        config = self.room_options
        if (not config or config['id'] not in self.gameplay_open
                or config['id'] in self.gameplay_done or pid not in inst.members_in_space
                or type(room) is not int or room not in self.room_status()):
            return False
        if room in self.room_members:
            return self.room_members[room] == pid and room not in self.room_returned
        if pid in self.room_members.values():
            return False
        child = config[f'room{room}_no']
        if child not in world.tw.get('scene_info', self.scene).get('child_ins_no', ()):
            return False
        sources = world.tw.rows.get(f'spaces.s{child}.monster', {})
        wait_id = config['gefangjian_guaiwusiwang'][room - 1]
        exit_id = config['wanfa_jieshu_jianting_event'][room - 1]
        wait, finish = self.events.get(wait_id, {}), self.events.get(exit_id, {})
        detected = wait.get('monsters_id_detected', ())
        npc = self.room_chooser()
        if (not npc or wait.get('No') != WAIT_KILL or wait.get('effective_scene') != (room,)
                or not detected or wait.get('number_killed') != len(set(detected))
                or set(detected) != {n for n, row in sources.items() if row.get('is_loaded')}
                or wait.get('next_event') != (exit_id,) or finish.get('No') != NPC_PUT
                or finish.get('effective_scene') != (room,) or not finish.get('npc_put')
                or any(n not in world.tw.rows.get(f'spaces.s{child}.npc', {}) for n in finish['npc_put'])):
            return False
        from .dungeon import dungeon_point
        first = max((*self.monsters, *inst.by_serial), default=0)
        actors = {}
        for offset in detected:
            serial = first + offset
            source = sources[offset]
            point = dungeon_point(world.tw, child, offset, source['monster_no'], self.monster_level)
            actor = point.create(world.app)
            # The client sees the original child-map serial. Only the parent
            # scheduler needs disjoint keys for simultaneous rooms and waves.
            actor.placement = serial
            actors[serial] = actor
        self.room_roster.update(inst.members_in_space)
        self.room_owners.update((actor.guid, pid) for actor in actors.values())
        self.room_members[room] = pid
        self.room_targets[room] = set(actors)
        self.entities_dirty = self.guidance_dirty = True
        self.outbox.extend(self.room_ops())
        self.fired.add(wait_id)
        self.fired_order.append(wait_id)
        inst.by_serial.update(actors)
        inst.monsters.update((actor.guid, actor) for actor in actors.values())
        self.released.update(actors)
        if len(self.room_members) == 1:
            self._schedule(config['yesu_juqing_event'], now)
        self._emit_targets(world, inst, force=True)
        self.pump(world, inst, now)
        return True

    def point_event(self, world, serial):
        """Resolve an initiative change through its active NPC and type-3 trap.

        interactcom_consts:61, InteractComEntity.get_ai_event_modes:2244–2252.
        The trigger comes from ai_para, never from a client action parameter.
        """
        if serial not in self.interactive or serial in self.used_points:
            return
        row = self.interact_points[serial]
        links = zip(row.get('ai_mode', ()), row.get('ai_event', ()), row.get('ai_para', ()))
        for mode, event, action in links:
            if mode != 6 or world.tw.rows['npc_talk_event'].get(event, {}).get('name') != 'interact_event':
                continue
            # Some rows omit npc_id and only specify the NPC template.
            controllers = row.get('npc_id') or self.npcs_present
            if not any(n in self.npcs_present and self.npcs[n]['npc_no'] in row.get('npc_no', ())
                       for n in controllers):
                continue
            event = self.events.get(action, {})
            targets = event.get('trigger_trap_id', ())
            if (event.get('No') == TRIGGER_TRAP and targets and action not in self.fired
                    and all(t in self.created_traps and t not in self.deleted_traps
                            and t not in self.triggered_traps and self.traps[t].get('type') == 3
                            for t in targets)):
                return action

    def complete_point(self, world, serial, now):
        action = self.point_event(world, serial)
        if action is None:
            return False
        self.used_points.add(serial)
        self._schedule(action, now)
        return True

    def _advance_gameplay(self, world, inst, now):
        for number, row in list(self.gameplay_checks.items()):
            gameplay = row['detect_gameplay_id']
            if gameplay not in self.gameplay_open or not self.room_targets:
                continue
            # subspace_select_dialog.on_click_room:221 tells the player to
            # wait for the other players' choices. A fast kill in one room
            # must not finish a teammate's unselected room.
            self.room_roster.update(inst.members_in_space)
            for room, targets in self.room_targets.items():
                if room in self.room_exits or not targets <= self.killed:
                    continue
                child = self.room_options[f'room{room}_no']
                event_id = self.room_options['wanfa_jieshu_jianting_event'][room - 1]
                npcs = world.tw.rows[f'spaces.s{child}.npc']
                self.room_exits[room] = tuple(npcs[n] for n in self.events[event_id]['npc_put'])
                self.entities_dirty = self.guidance_dirty = True
                self.outbox.extend(self.room_ops())
                self.fired.add(event_id)
                self.fired_order.append(event_id)
            # An offline member retains their room. An explicit departure
            # cannot require teammates to attack monsters in an inaccessible
            # child scene. Never award progress by emptying the entire room.
            roster = self.room_roster - inst.departed
            required = {n for n, owner in self.room_members.items() if owner in roster}
            if (not required or not roster.issubset(self.room_members.values())
                    or not required.issubset(self.room_exits)):
                continue
            for room in self.room_targets.keys() - required:
                self.room_returned.add(room)
                for key in self.room_targets[room]:
                    inst.by_serial[key].body.retired = True
            self.gameplay_done.add(gameplay)
            del self.gameplay_checks[number]
            self._emit_targets(world, inst, force=True)
            self._complete(world, inst, number, row, now)
            return True
        for number, row in list(self.monster_checks.items()):
            templates = row.get('monster_gameplay_finish', ())
            watched = row.get('monsters_id_detected', ())
            # s2126[7]: serial 1 is 22121. 22122 has no static placement.
            # SERVER_DRAFT_POLICY: require real watched deaths and every
            # actually summoned alternate to end before starting the delay.
            if (not watched or not templates or any(
                    i not in self.killed or self.monsters.get(i, {}).get('monster_no') not in templates
                    for i in watched) or any(
                    a.template in templates and a.body.died is None and not a.body.retired
                    and a.placement not in self.killed for a in inst.monsters.values())):
                self.monster_deadlines.pop(number, None)
                continue
            delay = row.get('monster_gameplay_delay', 0)
            deadline = self.monster_deadlines.setdefault(number, now + delay)
            if now < deadline:
                continue
            del self.monster_checks[number], self.monster_deadlines[number]
            self._complete(world, inst, number, row, now)
            return True
        return False

    def trigger_trap(self, world, inst, serial, *, now):
        if serial in self.triggered_traps or serial in self.deleted_traps:
            return False
        row = self.traps.get(serial)
        if row is None:
            self._gap(world, f'spaces.s{self.scene}.trap.{serial}', 'missing_trap')
            return False
        self.triggered_traps.add(serial)
        self.entities_dirty = self.guidance_dirty = True
        self._emit_trap_target(world, inst)
        trigger = row.get('trigger_event')
        if trigger is not None:
            if trigger not in self.events:
                self._gap(world, f'spaces.s{self.scene}.event.{trigger}',
                          'missing_trap_trigger_event')
            else:
                self._schedule(trigger, now)
        return True

    def record_kill(self, world, inst, actor):
        serial = getattr(actor, 'placement', None)
        if serial is None:
            for candidate, other in inst.by_serial.items():
                if other is actor:
                    serial = candidate
                    break
        if (type(serial) is not int or inst.by_serial.get(serial) is not actor
                or actor.body.died is None and actor.body.attrs.get('HP', 1) > 0):
            return False
        if serial in self.killed:
            return False
        self.killed.add(serial)
        self.guidance_dirty = True
        if self.armed or self.gameplay_checks or self.monster_checks:
            self._emit_targets(world, inst)
        return True

    def sweep_kills(self, world, inst):
        changed = False
        for serial, actor in list(inst.by_serial.items()):
            body = getattr(actor, 'body', None)
            if body is None:
                continue
            attrs = getattr(body, 'attrs', None) or {}
            if getattr(body, 'died', None) is not None or attrs.get('HP', 1) <= 0:
                if self.record_kill(world, inst, actor):
                    changed = True
        return changed

    # -------------------------------------------------------------- boss/airwall
    def _publish_walls(self):
        if self._wall_scope:
            switches, scope = self._wall_scope
            switches.set_active(scope, tuple(self.dynamic_airwalls[n]
                                             for n in sorted(self.active_walls | self.boss_walls)
                                             if n in self.dynamic_airwalls))

    def clear_walls(self):
        if self._wall_scope:
            switches, scope = self._wall_scope
            switches.clear(scope)
            self._wall_scope = None

    def _refresh_boss_walls(self):
        # AirwallService.get_air_wall_name_list_by_boss_no:40 tests membership
        # in dynamic_airwall.related_boss_no. Some gates cover two encounters.
        self.boss_walls = {serial for serial, wall in self.dynamic_airwalls.items()
                           if any(n in self.boss_battle_keys for n in wall.get('related_boss_no', ()))}
        self._publish_walls()

    def quit_boss_battle(self, boss_no):
        key = self.boss_battle_keys.pop(boss_no, None)
        if key is not None:
            self._refresh_boss_walls()
            self._push('space_del', key)
            self._push('prop_del', key)

    def on_boss_settled(self, inst, actor):
        number = getattr(actor, 'template', None)
        if number in self.boss_battle_keys:
            self.quit_boss_battle(number)

    def _sync_boss_battle(self, world, inst):
        alive_active = set()
        for boss_no, actor in inst.boss_actors.items():
            body = getattr(actor, 'body', None)
            if body is None or body.retired or body.died is not None or body.attrs.get('HP', 1) <= 0:
                continue
            if getattr(body, 'hate', None) or getattr(body, 'target', b''):
                alive_active.add(boss_no)
                if boss_no not in self.boss_battle_keys:
                    key = f'boss_in_battle_{boss_no}_{getattr(actor, "placement", 0) or 0}'
                    self.boss_battle_keys[boss_no] = key
                    self._refresh_boss_walls()
                    self._push('space', key, 1)
                    self._push('prop_set', key, 1)
        for boss_no in list(self.boss_battle_keys):
            if boss_no not in alive_active:
                self.quit_boss_battle(boss_no)

    # -------------------------------------------------------------- trap checks
    def _active_trap_serials(self):
        return [serial for serial in sorted(self.created_traps - self.deleted_traps)
                if serial in self.traps and (serial not in self.triggered_traps
                                             or self.traps[serial].get('always_live'))]

    async def check_position_locked(self, world, inst, player, now):
        """Share accepted movement and tick paths. Never run the graph under a player lock."""
        for serial in await self._check_traps_for_player(world, inst, player, now):
            self.trigger_trap(world, inst, serial, now=now)

    async def _check_traps_for_player(self, world, inst, player, now):
        from . import world_traps
        if (not world_traps._ready(player) or player.actor.body.spaceno != self.scene
                or player.session.entity.wire_id not in inst.members_in_space):
            return []
        session = player.session
        pid = session.entity.wire_id
        memory = world_traps.memory_for(session)
        scope = (self.scene, inst.space_id)
        if memory.scope != scope:
            memory.reset(scope)
        position = player.actor.body.position
        active = self._active_trap_serials()
        inside = {i for i in active if world_traps.inside(self.traps[i], position)}
        # CLOSE_INSTANCE_SIMPLE_INTERACT_UI closes the single shared panel.
        # Withdraw an old prompt *before* showing the next overlapping one.
        async with movement_delivery(session):
            for key, serial in list(memory.prompts.values()):
                if key == scope and serial not in inside:
                    await world_traps.leave_interactive(world, player, serial)
            if world_traps.in_flight(player):
                return []
            entered = inside - memory.active
            for serial in sorted(entered):
                row = self.traps[serial]
                if row.get('type') != TRAP_TELEPORT or (pid, serial) in self.used_portals:
                    continue
                target = world_traps.teleport_target(world.tw, self.scene, serial)
                if target is None:
                    self._gap(world, f'spaces.s{self.scene}.trap.{serial}', 'invalid_teleport')
                    continue
                await world.transform_locked(player, target[1], player.actor.body.yaw,
                                             source='dungeon_portal')
                memory.active = frozenset(inside)
                # A successful warp has no shared kill/check credit. The
                # shared trap remains available to other players until its
                # authored DELETE_TRAP. A wipe resets personal consumption.
                if not row.get('always_live'):
                    self.used_portals.add((pid, serial))
                    self.entities_dirty = True
                return []
            memory.active = frozenset(inside)
            for serial in sorted(inside):
                if self.traps[serial].get('type') == TRAP_INTERACTIVE and not memory.prompts:
                    await world_traps.enter_interactive(world, player, serial, now=now)
        # Type 3 traps are signals from INTERACTCOM_AI_INITIATIVE_CHANGE,
        # not floor switches. Merely crossing the fire cannot light it.
        return [i for i in sorted(inside) if self.traps[i].get('type') in (None, 0)]

    # ------------------------------------------------------------------ tick
    def _outstanding_requirements(self):
        if (self.blocked or self.armed or self.trap_checks or self.gameplay_checks
                or self.monster_checks or self.gameplay_open - self.gameplay_done):
            return True
        # An OVER queued in parallel with a delayed wait or unknown event is
        # insufficient evidence of a clear, even before that wait is armed.
        for _, _, serial in self.scheduled:
            kind = self.events.get(serial, {}).get('No')
            if (kind not in _CONTROL and kind not in _EMIT_KINDS
                    or kind in (WAIT_KILL, TRAP_CHECK, MONSTER_GAMEPLAY, OPEN_GAMEPLAY, DETECT_GAMEPLAY)):
                return True
        return False

    def ready_for_clear(self):
        """An OVER countdown is reachable only after the final encounter.

        All 15 official tables delay OVER by 300 s. The guide can start the
        reward countdown earlier (e.g. 120 s in 2040); don't wait five minutes
        to grant clear rewards, and never grant them solely from a boss list.
        """
        if self._outstanding_requirements():
            return False
        return self.ended or any(self.events.get(i, {}).get('No') == OVER for _, _, i in self.scheduled)

    async def tick(self, inst, manager, now_mono, now_wall, present=None):
        from . import dungeon_interactions
        world = manager.world
        if not self.started:
            self.start(world, inst, now_mono)
        self._rebase_clock(now_mono)
        # Skills, damage-over-time and encounter scripts share one death ledger.
        self.sweep_kills(world, inst)
        present = set(present) if present is not None else set()
        # Trigger due traps/prompts from confirmed player positions.
        for pid in sorted(present):
            player = manager._online_player(inst, pid)
            if player is None or player.session.state != 'IN_GAME':
                continue
            try:
                async with player.lock:
                    if manager.instance_for_player(player) is not inst:
                        continue
                    await dungeon_interactions.tick_locked(world, inst, player, now_mono)
                    await self.check_position_locked(world, inst, player, now_mono)
            except _NETWORK:
                continue
        self.pump(world, inst, now_mono)
        if self.checkpoint and present:
            await manager.sync_checkpoint(inst, present)
        if self.ready_for_clear() and not self.over_notified:
            hook = getattr(manager, 'on_flow_over', None)
            if hook is not None:
                await hook(inst)
            if inst.finish_at is not None:
                self.over_notified = True
                self._open_countdown(inst, now_mono, now_wall)
        self._sync_boss_battle(world, inst)
        await self.flush(world, inst, manager, present)
        return self.outbox

    def _open_countdown(self, inst, now_mono, now_wall):
        # The misspelling "forsee" is part of the client key. TW interprets
        # time as a wall-clock origin, never as a monotonic deadline.
        for due, seq, serial in tuple(self.scheduled):
            if self.events[serial]['No'] != OVER:
                continue
            end = min(due, inst.finish_at)
            if end < due:
                self.scheduled.remove((due, seq, serial))
                self.scheduled.append((end, seq, serial))
            self.countdown = (f'forsee_space_events_{serial}',
                              {'delay': max(0., end - now_mono), 'time': now_wall})
            self._push('space', *self.countdown)
            return

    def movie_notice(self, player, number, callback, *, start):
        """Observe declared movie acknowledgements. No callback unlocks a gate."""
        pid = player.session.entity.wire_id
        if (type(callback) is not bytes or self.movies.get(callback) != number
                or (pid, callback) not in self.issued_movies):
            return False
        if start:
            self.playing[pid] = callback
        elif self.playing.get(pid) == callback:
            del self.playing[pid]
            self.issued_movies.discard((pid, callback))
        else:
            return False
        return True

    # ----------------------------------------------------------------- flush
    def return_info(self, inst, now_wall=None):
        stamp = time.time() if now_wall is None else float(now_wall)
        hostnum = 0
        pos, yaw = self.spawn_point(inst, reenter=True)
        return {self.scene: {
            'pos': [float(v) for v in pos],
            'dir': float(yaw),
            'timestamp': stamp,
            'hostnum': int(hostnum),
            'is_cs_fuben': 0,
        }}

    def snapshot_ops(self, inst, now_wall=None):
        fuben = self.return_info(inst, now_wall)
        ops = [
            ('prop_set', 'fuben_info', fuben),
            ('space', 'fuben_info', fuben),
        ]
        if self.quest in self.quests:
            ops.append(('space', 'quest_no', self.quest))
        ops.extend([
            ('space', 'monster_target', copy.deepcopy(self.monster_target)),
            ('space', 'trap_target', copy.deepcopy(self.trap_target)),
        ])
        # Restoring a set of walls in firing order reconstructs the visible
        # barriers. Never replay past dialogues, relocations, bubbles or movies.
        for number, value in self.emitted_events:
            if self.events[number]['No'] in (MODEL_PUT, MODEL_REMOVE) or number == self.ambient:
                ops.append(('space', f'space_events_{number}', value))
        if self.gameplay_open - self.gameplay_done:
            ops.append(('rpc', 'rpc_instance_yesu_wanfa_init'))
            ops.extend(self.room_ops())
        if self.countdown:
            ops.append(('space', *self.countdown))
        for key in self.boss_battle_keys.values():
            ops.append(('space', key, 1))
            ops.append(('prop_set', key, 1))
        return ops

    def clear_ops(self, *, drop_prop=True, close_panel=True):
        ops = []
        if self.countdown:
            # space_event_handler_manager:303–307 closes the active countdown.
            # Only this departing viewer gets OVER now. Do not run the shared
            # scheduler early or grant a second clear to the rest of the team.
            key = self.countdown[0]
            serial = int(key.rsplit('_', 1)[1])
            ops.extend([('space_del', key), ('space', f'space_events_{serial}', serial)])
        if drop_prop:
            ops.append(('prop_del', 'fuben_info'))
        ops.extend([
            ('space_del', 'fuben_info'),
            ('space_del', 'quest_no'),
            ('space_del', 'monster_target'),
            ('space_del', 'trap_target'),
        ])
        if self.gameplay_open:
            ops.extend(('space_del', k) for _, k, _ in self.room_ops())
        for key in self.boss_battle_keys.values():
            ops.append(('space_del', key))
            ops.append(('prop_del', key))
        if drop_prop and close_panel:
            # imp_space_event:185 does not reset avatar.quest_no on deletion.
            # imp_instance:101–103 -> new_world_task:440,835–836,994–1003,
            # 1837–1848 rebuilds the list from the now empty owner fuben_info.
            ops.append(('rpc', 'rpc_one_team_dungeon_destroy'))
        return ops

    def _ops_for(self, inst, player, ops):
        """A parent graph drives several child worlds with disjoint actor ids."""
        pid = player.session.entity.wire_id
        child = player.actor.body.spaceno != self.scene
        room = self.room_for(pid) if child else None
        for op in ops:
            kind = op[0]
            if (child and kind in ('space', 'space_del', 'prop_set', 'prop_del')
                    and op[1].startswith('boss_in_battle_')):
                continue
            if kind == 'space' and op[1].startswith('space_events_'):
                number = int(op[1].rsplit('_', 1)[1])
                row = self.events[number]
                scope = row.get('effective_scene')
                if (child and room not in (scope or ())) or (not child and scope):
                    continue
                if row['No'] == SOUND and not child:
                    generation = (player.session.session_id, player.view.epoch, number)
                    if self.ambient_views.get(pid) == generation:
                        continue
                    self.ambient_views[pid] = generation
                if child and row['No'] in (CUTSCENE, DIALOG):
                    # A player can load their room after other members have
                    # received its scene-specific introduction.
                    if (pid, number) in self.room_notices:
                        continue
                    self.room_notices.add((pid, number))
                if row['No'] == CUTSCENE:
                    self.issued_movies.add((pid, op[2]['id']))
            if kind == 'space' and op[1] == 'quest_no' and self.gameplay_open - self.gameplay_done:
                if not child and pid not in self.room_members.values():
                    op = ('space', 'quest_no', self.room_chooser_quest() or op[2])
            if kind == 'space' and op[1] == 'monster_target' and self.gameplay_checks:
                targets = {}
                for serial in self.room_targets.get(room, ()):
                    mob = inst.by_serial[serial]
                    info = targets.setdefault(mob.template, [0, 0])
                    info[0] += int(serial in self.killed)
                    info[1] += 1
                op = ('space', 'monster_target', targets)
            if kind == 'warp':
                _, number, members = op
                if (child or player.pending or player.combat.dead
                        or members.get(pid) != (player.session.session_id, player.view.epoch)):
                    continue
                row = self.events[number]
                yield ('transform', tuple(row['tele_des']), row['tele_face'])
                yield ('space', f'space_events_{number}', number)
                continue
            yield op

    async def flush(self, world, inst, manager, present=None):
        if not self.outbox and not self.entities_dirty:
            return
        ops, self.outbox = self.outbox, []
        dirty, self.entities_dirty = self.entities_dirty, False
        if present is None:
            present = set(inst.members_in_space)
        for pid in sorted(present):
            player = manager._online_player(inst, pid)
            if player is None or player.session.state != 'IN_GAME':
                continue
            try:
                async with player.lock:
                    if (pid not in inst.members_in_space or player.pending
                            or manager.instance_for_player(player) is not inst):
                        continue
                    if dirty:
                        async with movement_delivery(player.session):
                            await world.flush_owner(player)
                    await _send_ops(world, player, self._ops_for(inst, player, ops))
            except _NETWORK:
                continue

    async def send_return_info_locked(self, world, inst, player, now_wall=None):
        """Restore the avatar's return panel, without touching the current space.

        TW dungeon/dungeon_leave_back.py:1323 try_show_panel reads
        G.service.attr.get('space_data').fuben_info and, outside a dungeon,
        get_last_fuben_info(). Quest/event set_space_data must wait until entry.
        Caller holds player.lock.
        """
        if not inst.can_return or player is None or player.session.state != 'IN_GAME':
            return
        try:
            await _send_ops(world, player, [
                ('prop_set', 'fuben_info', self.return_info(inst, now_wall)),
            ])
        except _NETWORK:
            return
        player.dungeon_panel = inst.space_id

    async def withdraw_return_info_locked(self, world, inst, player, *, notify=True):
        """Retire the owner ticket, never the current world's quest or effects."""
        if getattr(player, 'dungeon_panel', None) != inst.space_id:
            return
        player.dungeon_panel = None
        ops = [('prop_del', 'fuben_info')]
        if notify:
            ops.append(('rpc', 'rpc_one_team_dungeon_destroy'))
        await _send_ops(world, player, ops)

    async def send_snapshot_locked(self, world, inst, player, now_wall=None):
        """Send the full snapshot. Caller holds player.lock."""
        if player is None or player.session.state != 'IN_GAME':
            return
        pid = player.session.entity.wire_id
        ops = self.snapshot_ops(inst, now_wall)
        room = self.room_for(pid)
        if player.actor.body.spaceno != self.scene and room and room not in self.room_exits:
            for number, value in self.emitted_events:
                row = self.events[number]
                if row['No'] in (CUTSCENE, DIALOG) and room in row.get('effective_scene', ()):
                    ops.append(('space', f'space_events_{number}', value))
        if pid not in self.joined:
            ops.extend(op for op in self.initial_ops
                       if op[0] == 'rpc' or op[0] == 'space' and op[1].startswith('space_events_')
                       and op not in ops)
        try:
            await _send_ops(world, player, self._ops_for(inst, player, ops))
        except _NETWORK:
            return
        self.joined.add(pid)
        player.dungeon_panel = inst.space_id

    async def send_snapshot(self, world, inst, player, manager=None):
        if player is None or player.session.state != 'IN_GAME':
            return
        try:
            async with player.lock:
                await self.send_snapshot_locked(world, inst, player)
        except _NETWORK:
            pass

    async def clear_for_player_locked(self, world, inst, player, *, close_panel=True):
        """Clear the player's dungeon task/space data. Caller holds lock."""
        if player is None or player.session.state != 'IN_GAME':
            return
        pid = getattr(getattr(getattr(player, 'session', None), 'entity', None),
                      'wire_id', None)
        drop_prop = getattr(player, 'dungeon_panel', None) == inst.space_id
        if drop_prop:
            player.dungeon_panel = None
        if pid is not None:
            self.ambient_views.pop(pid, None)
            self.used_portals = {item for item in self.used_portals if item[0] != pid}
            self.playing.pop(pid, None)
            self.issued_movies = {item for item in self.issued_movies if item[0] != pid}
        from .world_traps import memory_for
        memory_for(player.session).reset(None)
        try:
            await _send_ops(world, player, self.clear_ops(drop_prop=drop_prop, close_panel=close_panel))
        except _NETWORK:
            pass

    # -------------------------------------------------------------- guidance
    def guidance_target(self, world, inst, player=None):
        """Position for consumers which do not need the complete bot order."""
        from .dungeon_guidance import order
        command = order(world, inst, player)
        return list(command.position) if command else None

    def take_guidance_dirty(self):
        value = self.guidance_dirty
        self.guidance_dirty = False
        return value


def _log(session, **fields):
    log = getattr(session, 'log', None)
    if log is None:
        return
    try:
        log('protocol', **fields)
    except Exception:
        pass


def owner_times(world, player):
    from .dungeon import fuben_times
    props = getattr(player.actor, 'properties', None)
    if props is None or not props.has_root('drop_ascrip_data'):
        return {}
    return fuben_times(world.tw, props.snapshot_root('drop_ascrip_data', View.STORE), time.time())


async def _send_ops(world, player, ops):
    session = player.session
    conn = getattr(session, 'conn', None)
    if conn is None:
        return
    async with movement_delivery(session):
        for op in ops:
            kind = op[0]
            if kind == 'transform':
                await world.transform_locked(player, op[1], op[2], source='dungeon_event')
            elif kind == 'climate':
                from . import p10_scene, p10_scene_actions
                if p10_scene.active(world, player):
                    await p10_scene_actions._refresh_weather(
                        world, player, p10_scene.local(world, player), force=True)
            elif kind == 'rpc':
                await session.reply(*op[1:])
            elif kind in ('space', 'space_del'):
                # PlayerAvatar.on_del_space_data requires an absent value,
                # not a zero, None, or empty PropItem (gateway method 14).
                key = op[1]
                message = pb.SpaceData(key=encode(key))
                if kind == 'space':
                    message.value.CopyFrom(encode(op[2]))
                await conn.send(GATE_CLIENT['set_space_data'], message.SerializeToString())
                _log(session, event='send', rpc_name='set_space_data', key=key,
                     deleted=kind == 'space_del')
            elif kind == 'prop_set':
                fields = {op[1]: op[2]}
                if 'fuben_info' in fields:
                    fields['fuben_times'] = owner_times(world, player)
                packet = pb.AoiProp(guid=player.actor.guid, props=assignments(fields))
                for item in packet.props:
                    item.path.add(svalue=b'space_data')
                await conn.send(GATE_CLIENT['update_aoi_props'], packet.SerializeToString())
            elif kind == 'prop_del':
                key = op[1]
                item = pb.PropItem(oper=4)
                item.name.svalue = key.encode('utf-8')
                item.path.add(svalue=b'space_data')
                packet = pb.AoiProp(guid=player.actor.guid, props=[item])
                await conn.send(GATE_CLIENT['update_aoi_props'], packet.SerializeToString())
