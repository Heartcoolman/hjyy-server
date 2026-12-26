"""Table-driven five/ten-person dungeon flow and task guidance (server-only draft).

Driver for `spaces.s{space}.event` DAGs (TW 63.1.1.79):

- entry / reconnect snapshot: `set_space_data` keys `fuben_info`, `quest_no`,
  `monster_target` ({monster_no: [killed, goal]}), `trap_target`
  ({trap_tag: [done, goal]}) and every emitted `space_events_<serial>`.
  `fuben_info` is also projected into the avatar ``space_data`` map so the
  client mini-task panel (title_handler/desc_handler/dungeon.py) can read it.
- event adapters: START/OVER, CUTSCENE (9, needs {'No', 'id'}), DIALOG (10),
  TELEPORT (16), WAIT_KILL (23), RELEASE (24), TRAP_CHECK (45), trap creation
  (trap_no_created), kill progress, dynamic_airwall, interactPointStuff, night
  rooms and monster gameplay. See dungeon_editor_event_define, especially 59
  (s2126.event[7]) and the literal e_210_delete_tap spelling in s2042.event[137].
- Unexpected or incomplete blocking events never unlock their successors.
  SERVER_DRAFT_POLICY: the single reviewed bridge is event 10 in 2040/2041.
- Checkpoints: common/property_define/avatar/instance.py:28 and client/service/
  instance/instance_service.py:48-63 use save_points[spaceno].save_point_no
  as the quest key. Link save_point[quest].event to quest.birth_point and
  navipoint.position/yaw. Event 57 activates a separate No=11 revive point.
  SERVER_DRAFT_POLICY: use the most recently activated point in this private
  instance, falling back to the entrance yaw where the table omits it.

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
from hjyy.sync.schema import View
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
    CHANGE_TIME, SOUND, POPO, REVIVE_POINT,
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
        self.deleted_traps = set()
        self.active_walls = {sid for sid, x in self.dynamic_airwalls.items() if x.get('is_loaded')}
        self.boss_walls = set()
        self.interactive = {sid for sid, x in self.interact_points.items() if x.get('is_loaded')}
        self.used_points = set()
        self.blocked = set()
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
        flow = cls(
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
        if scene_info.get('is_progress_save'):
            flow.save_points = rows.get(f'spaces.s{inst.spaceno}.save_point', {})
        if inst.spaceno in (2050, 2060, 2070):
            flow.room_options = rows['subspace_options'][1]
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
        # s2127 80/81 releases two linked bosses for one 28060 reward row.
        if ((number in self.boss_numbers or self.scene == 2127 and number == 28061)
                and number not in inst.boss_actors):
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
        if self.scene not in (2040, 2041):
            return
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
            if serial not in self.deleted_traps:
                self.created_traps.add(serial)

    def _emit_targets(self, world, inst, *, force=False):
        progress = {}
        if self.gameplay_checks:
            for targets in self.room_targets.values():
                for serial in targets:
                    entry = progress.setdefault(inst.by_serial[serial].template, [0, 0])
                    entry[0] += int(serial in self.killed)
                    entry[1] += 1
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
            need = len(detected)
        if (type(need) is not int or not 0 < need <= len(set(valid))
                or len(set(valid)) != len(detected)):
            self._gap(world, f'spaces.s{self.scene}.event.{row.get("serial_id", "?")}',
                      'invalid_wait_kill')
            return False
        killed = sum(1 for serial in valid if serial in self.killed)
        return killed >= need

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
        row = self.events.get(10, {})
        if (self.scene in (2040, 2041) and 10 not in self.fired and not self.references.get(10)
                and row.get('No') == NULLEVENT and row.get('next_event')
                and row.get('is_quest_updated', 0) > self.quest):
            return 10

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
                    or any(t not in self.triggered_traps for t in row.get('trap_no_created', ()))
                    or row.get('monster_id_released')
                    or row.get('No') in (WAIT_KILL, TRAP_CHECK, OVER, MONSTER_GAMEPLAY, DETECT_GAMEPLAY)):
                return True
        return False

    def _stalled(self):
        if self.ended:
            return False
        if (self.armed or self.trap_checks or self.gameplay_checks or self.monster_checks
                or self.blocked or self._scheduled_can_progress()):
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
                if serial not in self.deleted_traps:
                    self.created_traps.add(serial)
        if row.get('monster_id_released'):
            for serial in row['monster_id_released']:
                self._station(world, inst, serial)
        if kind == MODEL_PUT:
            self.active_walls.update(row.get('model_put', ()))
        elif kind == MODEL_REMOVE:
            self.active_walls.difference_update(row.get('model_removed', ()))
        elif kind == MONSTER_REMOVE:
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
        elif kind == OVER:
            self.ended = True
            self.over_event = number
        self._emit_event(number, row)

    def _fire_event(self, world, inst, number, now):
        if number in self.fired:
            return False
        row = self.events.get(number)
        if row is None:
            self.blocked.add(number)
            self._gap(world, f'spaces.s{self.scene}.event.{number}', 'missing_event')
            return False
        kind = row.get('No')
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
        self.fired.add(number)
        self.fired_order.append(number)
        self._apply_action(world, inst, number, row, kind, now)
        quest_changed = False
        if row.get('is_quest_updated'):
            quest_changed = self._set_quest(world, inst, row['is_quest_updated'])
            self._checkpoint(world, inst, number, row['is_quest_updated'])

        if kind == WAIT_KILL:
            self.armed[number] = row
            if self.scene == 2127 and number == 56:
                # SERVER_DRAFT_POLICY: 51 releases patrol 17..19, but 52..54
                # have no parent edge. The exact eight targets share link_id 4.
                # Spawn the linked spiders too. Never lower number_killed.
                patrol = self.monsters[17]['link_id']
                required = set(row['monsters_id_detected'])
                for linked in (52, 53, 54):
                    ids = self.events[linked]['monster_id_released']
                    if ids and all(i in required and self.monsters[i]['link_id'] == patrol for i in ids):
                        self._schedule(linked, now)
            self._emit_targets(world, inst, force=True)
        elif kind == TRAP_CHECK:
            self.trap_checks[number] = row
        elif kind == DETECT_GAMEPLAY:
            self.gameplay_checks[number] = row
        elif kind == MONSTER_GAMEPLAY:
            self.monster_checks[number] = row
        else:
            self._schedule_successors(world, inst, row, now)
        self._emit_trap_target(world, inst, force=quest_changed)
        return True

    def pump(self, world, inst, now):
        self.last_now = max(self.last_now, now)
        if self.scene in (2081, 2082, 2084):
            # Events 38, 10, 44: 雪狼头目50%血量召狼. Link to the matching
            # placed pack, never spawn all three when a single wolf is hit.
            for number in (38, 10, 44):
                if number in self.fired or number not in self.events:
                    continue
                wolves = self.events[number]['monster_id_released']
                link = self.monsters[wolves[0]]['link_id']
                for serial, actor in inst.by_serial.items():
                    if (actor.template == 28010 and self.monsters[serial].get('link_id') == link
                            and actor.body.died is None
                            and 0 < actor.body.attrs['HP'] * 2 <= actor.body.attrs['HP_MAX']):
                        self._schedule(number, now)
                        break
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
            if self._advance_gameplay(world, inst, now):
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
        """Resolve a room from real parent events 20..24, never from client kill counts.

        SERVER_DRAFT_POLICY: keep the parent map loaded. Translate the child
        placements relative to its actual entrance onto the parent quest NPC.
        Keep rooms private and never put a child NPC into the parent namespace.
        """
        config = self.room_options
        if (not config or 1 not in self.gameplay_open
                or 1 in self.gameplay_done or pid not in inst.members_in_space
                or type(room) is not int or room not in self.room_status()):
            return False
        if room in self.room_members:
            return self.room_members[room] == pid
        if pid in self.room_members.values():
            return False
        child = config[f'room{room}_no']
        sources = world.tw.rows[f'spaces.s{child}.monster']
        entrance = world.tw.get('scene_info', child)['entrance']
        wait_id = config['gefangjian_guaiwusiwang'][room - 1]
        exit_id = config['wanfa_jieshu_jianting_event'][room - 1]
        wait, finish = self.events.get(wait_id, {}), self.events.get(exit_id, {})
        detected = wait.get('monsters_id_detected', ())
        # 2070.quest[3] has duiying_npc_id, without the optional yesu_choose_room flag.
        quest = self.quests.get(3, {})  # set by 2070.event[10], 2050/2060.event[11]
        npc = self.npcs.get(quest.get('duiying_npc_id'))
        if (not npc or wait.get('No') != WAIT_KILL or wait.get('effective_scene') != (room,)
                or not detected or wait.get('number_killed') != len(set(detected))
                or set(detected) != {n for n, row in sources.items() if row.get('is_loaded')}
                or wait.get('next_event') != (exit_id,) or finish.get('No') != NPC_PUT
                or finish.get('effective_scene') != (room,) or not finish.get('npc_put')
                or any(n not in world.tw.rows[f'spaces.s{child}.npc'] for n in finish['npc_put'])):
            return False
        from .dungeon import dungeon_point
        first = max((*self.monsters, *inst.by_serial), default=0)
        actors = {}
        for offset in detected:
            serial = first + offset
            source = sources[offset]
            xyz = tuple(origin + x - start for origin, x, start in
                        zip(npc['position'], source['position'], entrance))
            point = dungeon_point(world.tw, self.scene, serial, source['monster_no'],
                                  self.monster_level, placement=dict(source, position=xyz))
            actors[serial] = point.create(world.app)
        self.room_roster.update(inst.members_in_space)
        self.room_owners.update((actor.guid, pid) for actor in actors.values())
        self.room_members[room] = pid
        self.room_targets[room] = set(actors)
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

    def use_points(self, position, now):
        """SERVER_DRAFT_POLICY: proximity at a placed fire (s2081/2/4),
        using the corresponding type-3 trap's exact cylinder. No client event id.
        """
        from .world_traps import inside
        for point in sorted(self.interactive - self.used_points):
            item = self.interact_points[point]
            for mode, action in zip(item.get('ai_mode', ()), item.get('ai_para', ())):
                event = self.events.get(action, {})
                if mode != 6 or event.get('No') != TRIGGER_TRAP:
                    continue
                for target in event.get('trigger_trap_id', ()):
                    trap = self.traps.get(target, {})
                    if (trap.get('type') == 3 and target not in self.deleted_traps
                            and inside(dict(trap, position=item['position']), position)):
                        self.used_points.add(point)
                        self._schedule(action, now)
                        break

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
                self.fired.add(event_id)
                self.fired_order.append(event_id)
            # A disconnect cannot clear an unchosen room. An explicit exit
            # releases the slot, but leaves spawned enemies for the party.
            if (not (self.room_roster - inst.departed).issubset(self.room_members.values())
                    or self.room_targets.keys() != self.room_exits.keys()):
                continue
            self.gameplay_done.add(gameplay)
            del self.gameplay_checks[number]
            self._emit_targets(world, inst, force=True)
            self._schedule_successors(world, inst, row, now)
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
            self._schedule_successors(world, inst, row, now)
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
        if (type(serial) is not int or inst.by_serial.get(serial) is not actor
                or actor.body.died is None and actor.body.attrs.get('HP', 1) > 0):
            return False
        if serial in self.killed:
            return False
        self.killed.add(serial)
        if self.armed or self.gameplay_checks:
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
    def _refresh_boss_walls(self):
        # AirwallService.get_air_wall_name_list_by_boss_no:40 tests membership
        # in dynamic_airwall.related_boss_no. Some gates cover two encounters.
        self.boss_walls = {serial for serial, wall in self.dynamic_airwalls.items()
                           if any(n in self.boss_battle_keys for n in wall.get('related_boss_no', ()))}

    def quit_boss_battle(self, boss_no):
        key = self.boss_battle_keys.pop(boss_no, None)
        if key is not None:
            self._refresh_boss_walls()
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
        return [serial for serial in sorted(self.created_traps)
                if serial not in self.triggered_traps and serial in self.traps]

    async def _check_traps_for_player(self, world, inst, player, now):
        from . import world_traps
        if (not world_traps._ready(player) or player.actor.body.spaceno != self.scene
                or player.session.entity.wire_id not in inst.members_in_space):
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
        for serial in sorted(self.triggered_traps | self.deleted_traps):
            try:
                await world_traps.leave_interactive(world, player, serial)
            except Exception:
                pass
        position = getattr(getattr(player.actor, 'body', None), 'position', None)
        if position is None:
            return triggered
        self.use_points(position, now)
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
        if self.checkpoint and present:
            await manager.sync_checkpoint(inst, present)
        if self.ready_for_clear() and not self.over_notified:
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
        if self.gameplay_open - self.gameplay_done:
            ops.append(('rpc', 'rpc_instance_yesu_wanfa_init'))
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
                    if (player.actor.body.spaceno != self.scene or pid not in inst.members_in_space
                            or manager.instance_for_player(player) is not inst):
                        continue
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
        for point in sorted(self.interactive - self.used_points):
            item = self.interact_points[point]
            if 6 in item.get('ai_mode', ()):
                return list(item['position'])
        if self.gameplay_checks and not self.room_targets and quest.get('duiying_npc_id') in self.npcs:
            return list(self.npcs[quest['duiying_npc_id']]['position'])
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
            if kind == 'rpc':
                await session.reply(*op[1:])
            elif kind == 'space':
                key, value = op[1], op[2]
                message = pb.SpaceData(key=encode(key), value=encode(value))
                await conn.send(GATE_CLIENT['set_space_data'], message.SerializeToString())
                _log(session, event='send', rpc_name='set_space_data', key=key)
            elif kind == 'prop_root':
                key, value = op[1], op[2]
                if key == 'space_data' and 'fuben_times' not in value:
                    value = dict(value, fuben_times=owner_times(world, player))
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
