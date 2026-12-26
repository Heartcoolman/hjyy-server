"""Generic table-driven five-person dungeon flow and task-guidance engine.

Driver for `spaces.s{space}.event` DAGs (TW 63.1.1.79):

- entry / reconnect snapshot: `set_space_data` keys `fuben_info`, `quest_no`,
  `monster_target` ({monster_no: [killed, goal]}), `trap_target`
  ({trap_tag: [done, goal]}) and every emitted `space_events_<serial>`.
  `fuben_info` is also projected into the avatar ``space_data`` map so the
  client mini-task panel (title_handler/desc_handler/dungeon.py) can read it.
- event adapters: START/OVER, CUTSCENE (9, needs {'No', 'id'}), DIALOG (10),
  TELEPORT (16), WAIT_KILL (23), RELEASE (24), TRAP_CHECK (45), trap creation
  (trap_no_created), kill progress, gameplay open/detect fallback.
- server-only gaps (SERVER_DRAFT_POLICY): gameplay 41/42 cannot be completed
  by a server simulation in this draft, so DETECT_GAMEPLAY auto-advances after
  recording a structured gap; NULLEVENT 18 orphan bridges (2040 event 10 has
  no incoming next_event in the locked table) are bridged when the DAG would
  otherwise stall. Unsupported event types emit the event and advance.

Only this module and `services/dungeon.py` write instance state; peer modules
must not acquire two player locks at once. Sends run under `movement_delivery`.
"""
import copy
import math
import time

from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.protocol.prop_codec import encode
from .movement import MoveError, movement_delivery

# Event `No` values (hexm/common/consts/space_event_consts.py).
START = 1
OVER = 2
CUTSCENE = 9
DIALOG = 10
NPC_PUT = 14
NPC_REMOVE = 15
TELEPORT = 16
NULLEVENT = 18
WAIT_KILL = 23
RELEASE = 24
WEATHER = 35
BOSS_REWARD = 36
NPC_AI = 38
OPEN_GAMEPLAY = 41
DETECT_GAMEPLAY = 42
CHANGE_TIME = 44
TRAP_CHECK = 45
SOUND = 48
POPO = 50
REVIVE_POINT = 57

TRAP_INTERACTIVE = 1
TRAP_TELEPORT = 6

# Emitted through set_space_data('space_events_<n>') to the client. Internal
# scheduling events are kept server-side only.
_EMIT_KINDS = frozenset({
    OVER, CUTSCENE, DIALOG, NPC_PUT, NPC_REMOVE, TELEPORT, NULLEVENT,
    WEATHER, BOSS_REWARD, NPC_AI, OPEN_GAMEPLAY, DETECT_GAMEPLAY,
    CHANGE_TIME, SOUND, POPO, REVIVE_POINT,
})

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


class DungeonFlow:
    """One instance's live event DAG state plus client synchronization."""

    def __init__(self, scene, events, quests, navipoints, traps, npcs, monsters,
                 dynamic_airwalls, interact_points, boss_numbers, avg_level,
                 level_bounds, instance_name=''):
        self.scene = scene
        self.events = events or {}
        self.quests = quests or {}
        self.navipoints = navipoints or {}
        self.traps = traps or {}
        self.npcs = npcs or {}
        self.monsters = monsters or {}
        self.dynamic_airwalls = dynamic_airwalls or {}
        self.interact_points = interact_points or {}
        self.boss_numbers = tuple(boss_numbers or ())
        self.monster_level = _level_clamp(avg_level, level_bounds)
        self.instance_name = instance_name

        # Static incoming references (next_event + trap trigger_event).
        self.references = {}
        for serial, row in self.events.items():
            for nxt in _sequence(row.get('next_event')):
                self.references.setdefault(nxt, set()).add(('event', serial))
        for serial, row in self.traps.items():
            trig = row.get('trigger_event')
            if trig:
                self.references.setdefault(trig, set()).add(('trap', serial))

        # DAG / scheduler state.
        self.started = False
        self.started_at = 0.0
        self.last_now = 0.0
        self._clock_anchored = False
        self._seq = 0
        self.fired = set()             # event serials already executed
        self.fired_order = []
        self.armed = {}                # WAIT_KILL event serial -> row
        self.trap_checks = {}          # TRAP_CHECK event serial -> row
        self.scheduled = []            # [(due_mono, seq, event_serial)]
        self.quest = 0
        self.monster_target = {}       # {monster_no: [killed, goal]}
        self.trap_target = {}          # {trap_tag: [done, goal]}
        self.killed = set()            # killed monster serials (flow table)
        self.released = set()          # monster serials spawned by flow/preload
        self.created_traps = set()
        self.triggered_traps = set()
        self.npcs_present = set()
        self.teleports = []            # [(event_serial, tele_des, tele_face, delay)]
        self.weather = None
        self.time_setting = None
        self.revive_points = set()
        self.boss_reward_events = set()
        self.gameplay_open = set()
        self.gameplay_auto = set()
        self.emitted_events = []       # [(event_serial, value)] for snapshots
        self.outbox = []               # pending client ops
        self.boss_battle_keys = {}     # boss_no -> active boss_in_battle key
        self.ended = False
        self.over_event = None
        self.over_notified = False
        self.guidance_dirty = False
        self.gaps = []                 # structured (subject, reason) records
        self.synced_players = set()    # wire pids that received the space_data root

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
        return cls(
            inst.spaceno, events, quests,
            rows.get(f'spaces.s{inst.spaceno}.navipoint') or {},
            rows.get(f'spaces.s{inst.spaceno}.trap') or {},
            rows.get(f'spaces.s{inst.spaceno}.npc') or {},
            rows.get(f'spaces.s{inst.spaceno}.monster') or {},
            rows.get(f'spaces.s{inst.spaceno}.dynamic_airwall') or {},
            rows.get(f'spaces.s{inst.spaceno}.interactPointStuff') or {},
            inst.boss_numbers, inst.avg_level, bounds,
            guide.get('instance_name', ''),
        )

    # --------------------------------------------------------------- utilities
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

    def _is_boss_serial(self, serial):
        row = self.monsters.get(serial)
        return row is not None and row.get('monster_no') in self.boss_numbers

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
        number = row['monster_no']
        if number in self.boss_numbers and number not in inst.boss_actors:
            inst.boss_actors[number] = actor
        self.released.add(serial)
        return actor

    def preload_initial(self, world, inst):
        """Compatibility warm-up: preload opening non-boss troop waves only.

        Tests and the legacy framework expect the first visible non-boss wave
        (3..11) and one non-entrance monster to exist on entry (2040/2041).
        Dungeons that open with a boss RELEASE event (2050 serial 5 boss 18027)
        preload nothing so their boss/waves stay event-driven.
        """
        waves = []
        for serial in sorted(self.events):
            row = self.events[serial]
            if row.get('No') != RELEASE:
                continue
            monsters = tuple(row.get('monster_id_released') or ())
            if not monsters:
                continue
            if any(self._is_boss_serial(s) for s in monsters):
                break
            waves.append(monsters)
            if len(waves) >= 2:
                break
        for monsters in waves:
            for serial in monsters:
                self._station(world, inst, serial)

    def _rebase_clock(self, now_mono):
        """Allow unit tests to drive the flow with their own monotonic origin."""
        if not self._clock_anchored:
            self._clock_anchored = True
            if abs(now_mono - self.started_at) > 1.0:
                delta = self.started_at - now_mono
                self.scheduled = [(due - delta, seq, serial)
                                  for due, seq, serial in self.scheduled]
                self.started_at = now_mono
        return now_mono

    def _schedule(self, event_serial, due):
        if event_serial in self.fired:
            return
        if any(item[2] == event_serial for item in self.scheduled):
            return
        if event_serial in self.armed or event_serial in self.trap_checks:
            return
        self.scheduled.append((due, self._next_seq(), event_serial))

    def _schedule_successors(self, world, inst, row, now):
        successors = _sequence(row.get('next_event'))
        delays = _sequence(row.get('next_event_delay'))
        for index, successor in enumerate(successors):
            if not isinstance(successor, int):
                continue
            if successor not in self.events:
                self._gap(world, f'spaces.s{self.scene}.event.{successor}', 'missing_event')
            delay = delays[index] if index < len(delays) else 0
            if not isinstance(delay, (int, float)) or not math.isfinite(delay) or delay < 0:
                delay = 0
            self._schedule(successor, now + float(delay))

    # ------------------------------------------------------------ state emit
    def _push(self, *op):
        self.outbox.append(op)

    def _emit_event(self, number, row):
        kind = row.get('No')
        if kind not in _EMIT_KINDS:
            return
        if kind == CUTSCENE:
            value = {'No': row.get('anim_id', 0), 'id': number}
        else:
            value = number
        self.emitted_events.append((number, copy.deepcopy(value)))
        self._push('space', f'space_events_{number}', value)

    def _set_quest(self, world, inst, quest):
        if not isinstance(quest, int):
            return False
        if quest not in self.quests:
            self._gap(world, f'spaces.s{self.scene}.quest.{quest}', 'missing_quest')
        changed = quest != self.quest
        if changed:
            self.quest = quest
            self.guidance_dirty = True
            self._push('space', 'quest_no', quest)
            self._arm_quest_traps(quest)
        return changed

    def _arm_quest_traps(self, quest):
        """A quest's trap rows are live once the stage opens.

        The locked 2041 table omits event 1's ``trap_no_created (50,)`` that
        2040 carries, so arming from ``quest.trap_id`` keeps both trees
        playable; traps an event also creates stay idempotent.
        """
        row = self.quests.get(quest) or {}
        for serial in row.get('trap_id') or ():
            trap = self.traps.get(serial)
            if trap is None:
                continue
            if trap.get('type') == TRAP_TELEPORT or trap.get('always_live'):
                continue
            self.created_traps.add(serial)

    def _emit_targets(self, world, inst, *, force=False):
        progress = {}
        for serial in sorted(self.armed):
            row = self.armed[serial]
            detected = row.get('monsters_id_detected') or ()
            for monster_serial in detected:
                monster = self.monsters.get(monster_serial)
                if monster is None:
                    self._gap(world, f'spaces.s{self.scene}.monster.{monster_serial}',
                              'missing_wait_kill_monster')
                    continue
                number = monster['monster_no']
                entry = progress.setdefault(number, [0, 0])
                entry[0] += 1 if monster_serial in self.killed else 0
                entry[1] += 1
        if progress or force:
            if progress != self.monster_target or force:
                self.monster_target = progress
                self._push('space', 'monster_target', copy.deepcopy(progress))

    def _emit_trap_target(self, world, inst, *, force=False):
        quest = self.quests.get(self.quest) or {}
        groups = {}
        for serial in quest.get('trap_id') or ():
            row = self.traps.get(serial)
            if row is None:
                self._gap(world, f'spaces.s{self.scene}.trap.{serial}', 'missing_quest_trap')
                continue
            if row.get('type') == TRAP_TELEPORT or row.get('always_live'):
                continue
            tag = row.get('tag', -1)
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
        self.started_at = now_mono
        self.last_now = now_mono
        start_serial = None
        for serial in sorted(self.events):
            if self.events[serial].get('No') == START:
                start_serial = serial
                break
        if start_serial is None:
            self._gap(world, f'spaces.s{self.scene}.event', 'missing_start_event')
            return
        self._schedule(start_serial, now_mono)
        self.pump(world, inst, now_mono)
        # No players can be present before the instance is registered/entered;
        # the entry snapshot carries the complete state and fired events.
        self.outbox.clear()

    # --------------------------------------------------------------- firing DAG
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
            need = len(valid)
        if not isinstance(need, int) or need <= 0 or not valid:
            if not valid:
                self._gap(world, f'spaces.s{self.scene}.event.{row.get("serial_id", "?")}',
                          'SERVER_DRAFT_POLICY:empty_wait_kill_auto_advance')
            return True
        killed = sum(1 for serial in valid if serial in self.killed)
        return killed >= need

    def _trap_check_ready(self, world, row):
        wanted = tuple(row.get('check_trap_id') or ())
        if not wanted:
            return True
        for serial in wanted:
            if serial not in self.traps:
                self._gap(world, f'spaces.s{self.scene}.trap.{serial}', 'missing_check_trap')
                continue
            if serial not in self.triggered_traps:
                return False
        return True

    def _untracked_created_trap(self):
        for serial in self.created_traps:
            if serial in self.triggered_traps:
                continue
            row = self.traps.get(serial)
            if row is None:
                continue
            if row.get('trigger_event') or row.get('type', 0) in (0, None, TRAP_INTERACTIVE):
                return serial
        return None

    def _orphan_bridge(self, world):
        candidates = []
        for serial in sorted(self.events):
            if serial in self.fired:
                continue
            row = self.events[serial]
            if row.get('No') != NULLEVENT:
                continue
            if self.references.get(serial):
                continue
            if not row.get('next_event'):
                continue
            quest = row.get('is_quest_updated')
            if not isinstance(quest, int) or quest <= self.quest:
                continue
            candidates.append(serial)
        return candidates[0] if candidates else None

    def _scheduled_can_progress(self):
        """True when a pending event can still change the DAG.

        Dead-end ambient events (2040 event 133: NULLEVENT 18 with no successor
        and no quest change) must not hide an otherwise stalled chain from the
        orphan bridge.
        """
        for _due, _seq, serial in self.scheduled:
            row = self.events.get(serial)
            if row is None:
                continue
            if (row.get('next_event') or row.get('is_quest_updated')
                    or row.get('monster_id_released')
                    or row.get('No') in (WAIT_KILL, TRAP_CHECK)):
                return True
        return False

    def _stalled(self):
        if self.ended:
            return False
        if self.armed or self.trap_checks or self._scheduled_can_progress():
            return False
        if self._untracked_created_trap() is not None:
            return False
        return True

    def _apply_action(self, world, inst, number, row, kind, now):
        if row.get('trap_no_created'):
            for serial in row['trap_no_created']:
                if serial not in self.traps:
                    self._gap(world, f'spaces.s{self.scene}.trap.{serial}',
                              'missing_trap_no_created')
                    continue
                self.created_traps.add(serial)
        if row.get('monster_id_released'):
            for serial in row['monster_id_released']:
                self._station(world, inst, serial)
        if kind == NPC_PUT:
            for npc in row.get('npc_put') or ():
                self.npcs_present.add(npc)
        elif kind == NPC_REMOVE:
            for npc in row.get('npc_removed') or ():
                self.npcs_present.discard(npc)
        elif kind == TELEPORT:
            self.teleports.append((number, tuple(row.get('tele_des') or ()),
                                   row.get('tele_face'), row.get('tele_delay')))
        elif kind == WEATHER:
            self.weather = row.get('weather_id')
        elif kind == CHANGE_TIME:
            self.time_setting = row.get('change_time')
        elif kind == BOSS_REWARD:
            boss_no = row.get('corresponding_boss_id')
            if boss_no is not None:
                self.boss_reward_events.add(boss_no)
        elif kind == REVIVE_POINT:
            for revive in _sequence(row.get('activate_revive_point')):
                if isinstance(revive, int):
                    self.revive_points.add(revive)
        elif kind == OPEN_GAMEPLAY:
            gameplay = row.get('open_gameplay_id')
            if gameplay is not None:
                self.gameplay_open.add(gameplay)
            self._gap(world, f'spaces.s{self.scene}.event.{number}',
                      'SERVER_DRAFT_POLICY:open_gameplay_no_server_sim')
        elif kind == DETECT_GAMEPLAY:
            gameplay = row.get('detect_gameplay_id')
            if gameplay is not None:
                self.gameplay_auto.add(gameplay)
            self._gap(world, f'spaces.s{self.scene}.event.{number}',
                      'SERVER_DRAFT_POLICY:auto_advance_gameplay_detect')
        elif kind == OVER:
            self.ended = True
            self.over_event = number
        self._emit_event(number, row)

    def _fire_event(self, world, inst, number, now):
        if number in self.fired:
            return False
        row = self.events.get(number)
        if row is None:
            self.fired.add(number)
            self._gap(world, f'spaces.s{self.scene}.event.{number}', 'missing_event')
            return False
        self.fired.add(number)
        self.fired_order.append(number)
        kind = row.get('No')
        self._apply_action(world, inst, number, row, kind, now)
        quest_changed = False
        if row.get('is_quest_updated'):
            quest_changed = self._set_quest(world, inst, row['is_quest_updated'])

        if kind == WAIT_KILL:
            self.armed[number] = row
            self._emit_targets(world, inst, force=True)
        elif kind == TRAP_CHECK:
            self.trap_checks[number] = row
        else:
            if kind not in _EMIT_KINDS:
                # Server-side control/unknown kinds advance safely if they have
                # successors; record an unsupported type once for visibility.
                if kind not in (START, WAIT_KILL, RELEASE, TRAP_CHECK):
                    self._gap(world, f'spaces.s{self.scene}.event.{number}',
                              f'SERVER_DRAFT_POLICY:unsupported_event_type_{kind}')
            # DETECT_GAMEPLAY completes without a server callback, so it also
            # schedules immediately; see SERVER_DRAFT_POLICY above.
            self._schedule_successors(world, inst, row, now)
        self._emit_trap_target(world, inst, force=quest_changed)
        return True

    def pump(self, world, inst, now):
        self.last_now = max(self.last_now, now)
        for _ in range(10000):
            progress = False
            due = [item for item in self.scheduled if item[0] <= now]
            if due:
                due.sort(key=lambda item: (item[0], item[1]))
                due_item = due[0]
                self.scheduled.remove(due_item)
                self._fire_event(world, inst, due_item[2], now)
                progress = True
                continue
            for serial in sorted(self.armed):
                row = self.armed[serial]
                if self._wait_kill_ready(world, row):
                    # send the completed progress while still armed (piaomiaolu
                    # keeps the final count on the panel during cutscene stage).
                    self._emit_targets(world, inst, force=True)
                    del self.armed[serial]
                    self._schedule_successors(world, inst, row, now)
                    progress = True
                    break
            if progress:
                continue
            for serial in sorted(self.trap_checks):
                row = self.trap_checks[serial]
                if self._trap_check_ready(world, row):
                    del self.trap_checks[serial]
                    self._schedule_successors(world, inst, row, now)
                    progress = True
                    break
            if progress:
                continue
            if self._stalled():
                bridge = self._orphan_bridge(world)
                if bridge is not None:
                    self._gap(world, f'spaces.s{self.scene}.event.{bridge}',
                              'SERVER_DRAFT_POLICY:orphan_event_bridge')
                    self._fire_event(world, inst, bridge, now)
                    progress = True
                    continue
                # Nothing can advance this DAG any more. Keep the instance
                # alive (duration/empty-grace still recycle it) and expose the
                # dead end once instead of spinning silently.
                self._gap(world, f'spaces.s{self.scene}.event',
                          'SERVER_DRAFT_POLICY:flow_stalled')
            break

    # --------------------------------------------------------------- gameplay
    def trigger_trap(self, world, inst, serial, *, now):
        if serial in self.triggered_traps:
            return False
        row = self.traps.get(serial)
        if row is None:
            self._gap(world, f'spaces.s{self.scene}.trap.{serial}', 'missing_trap')
            self.triggered_traps.add(serial)
            return False
        self.triggered_traps.add(serial)
        self.guidance_dirty = True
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
        if not isinstance(serial, int):
            return False
        if serial in self.killed:
            return False
        self.killed.add(serial)
        if self.armed:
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
    def quit_boss_battle(self, boss_no):
        key = self.boss_battle_keys.pop(boss_no, None)
        if key is not None:
            self._push('prop_del', key)

    def on_boss_settled(self, inst, actor):
        number = getattr(actor, 'template', None)
        if number in self.boss_battle_keys:
            self.quit_boss_battle(number)

    def _sync_boss_battle(self, world, inst):
        alive_active = set()
        for boss_no, actor in inst.boss_actors.items():
            body = getattr(actor, 'body', None)
            if body is None or body.died is not None or body.attrs.get('HP', 1) <= 0:
                continue
            if getattr(body, 'hate', None) or getattr(body, 'target', b''):
                alive_active.add(boss_no)
                if boss_no not in self.boss_battle_keys:
                    key = f'boss_in_battle_{boss_no}_{getattr(actor, "placement", 0) or 0}'
                    self.boss_battle_keys[boss_no] = key
                    self._push('space', key, 1)
                    self._push('prop_set', key, 1)
        for boss_no in list(self.boss_battle_keys):
            if boss_no not in alive_active:
                self.quit_boss_battle(boss_no)

    # -------------------------------------------------------------- trap checks
    def _active_trap_serials(self):
        return [serial for serial in sorted(self.created_traps)
                if serial not in self.triggered_traps and serial in self.traps]

    async def _check_traps_for_player(self, world, inst, player, now):
        from . import world_traps
        if not world_traps._ready(player):
            return []
        try:
            memory = world_traps.memory_for(player.session)
        except Exception:
            return []
        scope = (self.scene, inst.space_id)
        triggered = []
        # Presses recorded by imp_instance_trap.press_interactive.
        for serial in self._active_trap_serials():
            if (scope, serial) in memory.triggered:
                triggered.append(serial)
        # Withdraw stale prompts for traps already triggered elsewhere.
        for serial in sorted(self.triggered_traps):
            try:
                await world_traps.leave_interactive(world, player, serial)
            except Exception:
                pass
        position = getattr(getattr(player.actor, 'body', None), 'position', None)
        if position is None:
            return triggered
        for serial in self._active_trap_serials():
            row = self.traps.get(serial)
            if row is None:
                continue
            kind = row.get('type', 0)
            if kind == TRAP_TELEPORT or row.get('always_live'):
                continue
            if not world_traps.inside(row, position):
                try:
                    await world_traps.leave_interactive(world, player, serial)
                except Exception:
                    pass
                continue
            if kind == TRAP_INTERACTIVE:
                try:
                    async with movement_delivery(player.session):
                        await world_traps.enter_interactive(world, player, serial)
                except _NETWORK:
                    pass
            elif kind in (0, None):
                triggered.append(serial)
        return triggered

    # ------------------------------------------------------------------ tick
    async def tick(self, inst, manager, now_mono, now_wall, present=None):
        world = manager.world
        if not self.started:
            self.start(world, inst, now_mono)
        self._rebase_clock(now_mono)
        # Catch direct HP<=0 kills (tests/tools) not routed through battle_hits.
        self.sweep_kills(world, inst)
        present = set(present) if present is not None else set()
        # Trigger due traps/prompts from confirmed player positions.
        for pid in sorted(present):
            player = manager._online_player(inst, pid)
            if player is None or player.session.state != 'IN_GAME':
                continue
            try:
                async with player.lock:
                    fired = await self._check_traps_for_player(world, inst, player, now_mono)
            except _NETWORK:
                continue
            for serial in fired:
                self.trigger_trap(world, inst, serial, now=now_mono)
        self.pump(world, inst, now_mono)
        if self.over_event is not None and not self.over_notified:
            self.over_notified = True
            hook = getattr(manager, 'on_flow_over', None)
            if hook is not None:
                await hook(inst)
        self._sync_boss_battle(world, inst)
        await self.flush(world, inst, manager, present)
        return self.outbox

    # ----------------------------------------------------------------- flush
    def return_info(self, inst, now_wall=None):
        stamp = time.time() if now_wall is None else float(now_wall)
        hostnum = 0
        return {self.scene: {
            'pos': [float(v) for v in inst.entrance],
            'dir': float(inst.orientation),
            'timestamp': stamp,
            'hostnum': int(hostnum),
            'is_cs_fuben': 0,
        }}

    def snapshot_ops(self, inst, now_wall=None):
        fuben = self.return_info(inst, now_wall)
        ops = [
            # Root assignment creates/projects avatar.space_data for the mini
            # task panel. A child path write would fail on clients that have
            # not cached the root yet; later updates use the child path.
            ('prop_root', 'space_data', {'fuben_info': copy.deepcopy(fuben)}),
            ('space', 'fuben_info', copy.deepcopy(fuben)),
            ('space', 'quest_no', self.quest),
            ('space', 'monster_target', copy.deepcopy(self.monster_target)),
            ('space', 'trap_target', copy.deepcopy(self.trap_target)),
        ]
        for number, value in self.emitted_events:
            ops.append(('space', f'space_events_{number}', copy.deepcopy(value)))
        for key in self.boss_battle_keys.values():
            ops.append(('space', key, 1))
            ops.append(('prop_set', key, 1))
        return ops

    def clear_ops(self, *, drop_prop=True):
        ops = []
        if drop_prop:
            ops.append(('prop_del', 'fuben_info'))
        ops.extend([
            ('space', 'fuben_info', {}),
            ('space', 'quest_no', 0),
            ('space', 'monster_target', {}),
            ('space', 'trap_target', {}),
        ])
        for key in self.boss_battle_keys.values():
            ops.append(('prop_del', key))
        return ops

    async def flush(self, world, inst, manager, present=None):
        if not self.outbox:
            return
        ops, self.outbox = self.outbox, []
        if present is None:
            present = set(getattr(inst, 'members_in_space', ()))
        for pid in sorted(present):
            player = manager._online_player(inst, pid) if manager is not None else None
            if player is None or player.session.state != 'IN_GAME':
                continue
            try:
                async with player.lock:
                    await _send_ops(world, player, ops)
            except _NETWORK:
                continue

    async def send_return_info_locked(self, world, inst, player, now_wall=None):
        """Restore the avatar's return panel, without touching the current space.

        TW dungeon/dungeon_leave_back.py:1323 try_show_panel reads
        G.service.attr.get('space_data').fuben_info and, outside a dungeon,
        get_last_fuben_info(). Quest/event set_space_data must wait until entry.
        Caller holds player.lock.
        """
        if player is None or player.session.state != 'IN_GAME':
            return
        try:
            await _send_ops(world, player, [
                ('prop_root', 'space_data', {'fuben_info': self.return_info(inst, now_wall)}),
            ])
        except _NETWORK:
            return
        self.synced_players.add(player.session.entity.wire_id)

    async def send_snapshot_locked(self, world, inst, player, now_wall=None):
        """Send the full snapshot. Caller holds player.lock."""
        if player is None or player.session.state != 'IN_GAME':
            return
        try:
            await _send_ops(world, player, self.snapshot_ops(inst, now_wall))
        except _NETWORK:
            return
        pid = getattr(getattr(getattr(player, 'session', None), 'entity', None),
                      'wire_id', None)
        if pid is not None:
            self.synced_players.add(pid)

    async def send_snapshot(self, world, inst, player, manager=None):
        if player is None or player.session.state != 'IN_GAME':
            return
        try:
            async with player.lock:
                await self.send_snapshot_locked(world, inst, player)
        except _NETWORK:
            pass

    async def clear_for_player_locked(self, world, inst, player):
        """Clear the player's dungeon task/space data. Caller holds lock."""
        if player is None or player.session.state != 'IN_GAME':
            return
        pid = getattr(getattr(getattr(player, 'session', None), 'entity', None),
                      'wire_id', None)
        drop_prop = pid in self.synced_players
        if pid is not None:
            self.synced_players.discard(pid)
        try:
            await _send_ops(world, player, self.clear_ops(drop_prop=drop_prop))
        except _NETWORK:
            pass

    # -------------------------------------------------------------- guidance
    def guidance_target(self, world, inst, player=None):
        """Position the client bot leader should navigate to, or None."""
        if self.ended:
            return None
        quest = self.quests.get(self.quest) or {}
        navipoint = quest.get('corresponding_quest_navipoint')
        if isinstance(navipoint, int):
            row = self.navipoints.get(navipoint)
            if row and row.get('position'):
                return [float(v) for v in row['position']]
        # 2050 quests have no corresponding_quest_navipoint; guide to the
        # current quest trap or active untriggered trap, then live boss/mob.
        trap_ids = list(quest.get('trap_id') or ()) + sorted(self.created_traps)
        seen = set()
        for serial in trap_ids:
            if serial in seen:
                continue
            seen.add(serial)
            row = self.traps.get(serial)
            if row is None:
                continue
            if (serial in self.triggered_traps or row.get('type') == TRAP_TELEPORT
                    or row.get('always_live')):
                continue
            if row.get('position'):
                return [float(v) for v in row['position']]
        # nearest live released monster / boss
        origin = None
        if player is not None:
            origin = getattr(getattr(player.actor, 'body', None), 'position', None)
        best = None
        for number, actor in inst.boss_actors.items():
            body = getattr(actor, 'body', None)
            if body is None or body.died is not None or body.attrs.get('HP', 1) <= 0:
                continue
            pos = getattr(body, 'position', None)
            if pos is not None:
                return [float(v) for v in pos]
        for serial, actor in inst.by_serial.items():
            body = getattr(actor, 'body', None)
            if body is None or body.died is not None:
                continue
            pos = getattr(body, 'position', None)
            if pos is None:
                continue
            target = [float(v) for v in pos]
            if origin is None:
                return target
            d = math.hypot(pos[0] - origin[0], pos[2] - origin[2])
            if best is None or d < best[0]:
                best = (d, target)
        return best[1] if best is not None else None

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


async def _send_ops(world, player, ops):
    session = player.session
    conn = getattr(session, 'conn', None)
    if conn is None:
        return
    async with movement_delivery(session):
        for op in ops:
            kind = op[0]
            if kind == 'space':
                key, value = op[1], op[2]
                message = pb.SpaceData(key=encode(key), value=encode(value))
                await conn.send(GATE_CLIENT['set_space_data'], message.SerializeToString())
                _log(session, event='send', rpc_name='set_space_data', key=key)
            elif kind == 'prop_root':
                key, value = op[1], op[2]
                packet = pb.AoiProp(guid=player.actor.guid)
                packet.props.extend(assignments({key: value}))
                await conn.send(GATE_CLIENT['update_aoi_props'], packet.SerializeToString())
            elif kind == 'prop_set':
                key, value = op[1], op[2]
                item, = assignments({key: value})
                item.path.add(svalue=b'space_data')
                packet = pb.AoiProp(guid=player.actor.guid, props=[item])
                await conn.send(GATE_CLIENT['update_aoi_props'], packet.SerializeToString())
            elif kind == 'prop_del':
                key = op[1]
                item = pb.PropItem(oper=4)
                item.name.svalue = key.encode('utf-8')
                item.path.add(svalue=b'space_data')
                packet = pb.AoiProp(guid=player.actor.guid, props=[item])
                await conn.send(GATE_CLIENT['update_aoi_props'], packet.SerializeToString())
