"""Private one player scenes for 江湖缥缈录 (TW 63.1.1.79).

Android verified: scholar dialogue and entry into 7103 (docs/wave_android.md).
Other paths remain server-only draft.

Evidence, TW archive only:
- scene_info 7001/7002/7102/7103: space_type 20, duration 600, no team needed, entrance
  and orientation. 7103 adjusts monster level inside monster_level_min_max; the others
  carry a fixed level (template level is a placeholder). No client code reads
  monster_level_adjust_mode, so that reading of it is an inference.
- spaces.s*.event: No is the event type (1 start, 2 over, 9 cutscene, 10 dialog, 23 wait
  for monsters_id_detected to die, 24 release monster_id_released). next_event_delay is
  parallel to next_event. spaces.s*.monster rows are all is_loaded=0: nothing exists
  until a type 24 event releases it. 7001 serial 1 is monster 8006.
- imp_space_event._on_set_space_data: 'quest_no' is the quest serial, 'monster_target'
  is {monster_no: [killed, goal]}. SpaceEventHandlerManager reads 'space_events_<serial>':
  type 2 and 10 ignore the value, type 9 needs {'No': anim_id, 'id': callback}.
- tasks 9008/9006/9001/9002 carry instance_abandon_as_failed=1 (leaving fails the task)
  and is_instance_over_as_complete=1 (the over event completes it).

Gaps: the server does not wait for cutscenes; 7103 #5 points to serial 10 absent
from both bin_table and pyc, not a type-10 dialog. Keep the gap diagnostic.
The unreferenced events (7103 #3/#8, 7002 #5) are never fired;
trap_no_created is ignored; monsters only fight back, as in team dungeons; a restart
loses the run, not the accepted task.
"""
import asyncio
from dataclasses import dataclass, field
import time

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.protocol.prop_codec import encode
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC
from hjyy.sync.piaomiaolu import ROOT
from hjyy.sync.schema import View
from . import mail, piaomiaolu as rules_of
from .dungeon import (ERR_ENTER_SPACE_OF_INVALID_SPACENO, ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT,
                      ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN, dungeon_point)
from .dungeon_flow import CUTSCENE, DIALOG, OVER, RELEASE, START, WAIT_KILL, EventEngine
from .movement import MoveError, movement_delivery
from .tables import TableError
from .visibility import Actor, Stationary

LOOP_INTERVAL = 0.2
RETRY_DELAY = 5.0
_NETWORK = (ConnectionError, OSError, TimeoutError, MoveError)
ENTRANCE_SCENE = 5


def entrance_actor(app, scenes):
    """TW play_index[15] leads to 小小书生. The client supplies the 前去打探 button."""
    tw = scenes.tw
    point = scenes.point(ENTRANCE_SCENE, 17)
    spawn = tw.get('spaces.s5.npc', 17)
    npc = tw.get('npcs', 9007)
    # This loaded point has a respawn policy, not a time-limited appearance.
    # Never relax SceneCatalog.placement for unrelated timed or local actors.
    if (tw.get('play_index', rules_of.PLAY_INDEX)['npc_id'] != 9007 or point['npc'] != 9007
            or point['blocked'] != ('is_loaded', 'timed_spawn', 'battle_type')
            or spawn.get('rebirth_type') != 1 or any(k in spawn for k in ('load_time', 'destroy_time', 'lifelong_time'))
            or npc.get('is_battle_type') != 1 or 9007 in tw.rows['local_npc_with_task']
            or npc.get('button_1_function') != 14 or npc.get('button_1_params') != (61,)):
        raise TableError('spaces.s5.npc', 17, reason='unverified_piaomiaolu_entrance')
    entity = app.entity('BattleNpc', new_id())
    # TW npc_talk.py:1147 only lists positive avail_chat_options for BattleNpc.
    # npcs[9007] button 1 -> npc_func.py:533 (14); the UI checks the level.
    props = {'No': point['npc'], 'serial_id': point['serial'],
             'chat': {'avail_chat_options': {1: 1}}}
    return Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, props),
                 Stationary(point['position'], point['yaw']), point['serial'], point['npc'])


@dataclass(slots=True, eq=False)
class Run:
    char_id: bytes
    number: int                 # tasks row
    tid: str                    # tasks_data instance
    idx: int                    # boss * 100 + stage, 0 for the boss run
    scene: int
    space_id: bytes
    expires_at: float
    events: dict
    points: dict                # monster serial -> MonsterPoint
    home: tuple = (None, None, None)    # visits.return_point fallback
    owner: object = None        # PlayerRuntime that is inside
    epoch: int | None = None
    started: bool = False
    resend: bool = False
    script: 'SoloEvents' = field(init=False)
    monsters: dict = field(default_factory=dict)    # actor guid -> Actor
    killed: set = field(default_factory=set)        # monster serials
    reported: int = 0                               # kills already sent
    quest: int = 0
    finished_at: float | None = None
    reward: tuple | None = None                     # (payload or None, fragments)
    retry_at: float = 0.0
    blocked: bool = False                           # settlement refusal already logged
    settled: bool = False
    boss_in_combat: bool = False                    # revive.py reads this on instances

    def __post_init__(self):
        self.script = SoloEvents(self.scene, self.events, self.points)
        self.script.killed = self.killed

    @property
    def finished(self):
        return self.finished_at is not None


def monster_level(scene, info, level):
    mode = info.get('monster_level_adjust_mode')
    if mode == 1:
        low, high = info['monster_level_min_max']
        return min(max(level, low), high)
    if mode != 0:
        raise TableError('scene_info', scene, 'monster_level_adjust_mode', reason='unsupported')
    return info['level']


def _script(tw, scene):
    """Copy only the two inconsistent TW rows. Never change the reviewed data.

    Server-only draft inferences, verified against both bin_table and spaces pyc:
    7116 #3 references absent monsters[9092]. Its own reinforcement branch
    (202 -> 102 -> 204 -> 104) uses 8092 at both successor points 5 and 7.
    7115 #2 releases exactly (2, 3) and #3 watches those two, yet asks for
    three deaths. Require every released target, never synthesize a kill.
    """
    events = dict(tw.rows[f'spaces.s{scene}.event'])
    rows = dict(tw.rows[f'spaces.s{scene}.monster'])
    if (scene == 7116 and rows[3]['monster_no'] == 9092 and 9092 not in tw.rows['monsters']
            and rows[5]['monster_no'] == rows[7]['monster_no'] == 8092):
        rows[3] = dict(rows[3], monster_no=rows[5]['monster_no'])
    if (scene == 7115 and events[3]['number_killed'] == 3
            and events[3]['monsters_id_detected'] == events[2]['monster_id_released'] == (2, 3)):
        events[3] = dict(events[3], number_killed=len(events[3]['monsters_id_detected']))
    return events, rows


class SoloEvents(EventEngine):
    """Stage owner-only operations in order. Send after advancing the graph."""

    def __init__(self, scene, events, points):
        super().__init__(scene, events, points)
        self.outbox = []
        self.released = set()

    def _gap(self, world, subject, reason):
        if (subject, reason) not in self.gaps:
            self.gaps.append((subject, reason))
            world.app.gaps.record('piaomiaolu', subject, reason)

    def _validate(self, world, number, row, kind):
        # SpaceEventHandlerManager:117–123,264–270 indexes dialog_id on
        # the real scene row, never on a successor serial or its payload.
        if kind == DIALOG:
            return bool(row.get('dialog_id'))
        return super()._validate(world, number, row, kind)

    def _station(self, world, run, serial):
        if serial not in self.released:
            actor = run.points[serial].create(world.app)
            run.monsters[actor.guid] = actor
            self.released.add(serial)

    def _on_wait(self, world, run):
        progress = {}
        for row in self.armed.values():
            for serial in row['monsters_id_detected']:
                entry = progress.setdefault(run.points[serial].number, [0, 0])
                entry[0] += serial in self.killed
                entry[1] += 1
        if progress:
            self.outbox.append(('monster_target', progress))
        run.reported = len(self.killed)

    def _after_event(self, world, run, number, row, now):
        kind = row['No']
        if kind == CUTSCENE:
            self.outbox.append((f'space_events_{number}', {'No': row['anim_id'], 'id': number}))
        elif kind in (DIALOG, OVER):
            self.outbox.append((f'space_events_{number}', number))
            if kind == OVER:
                run.finished_at = self.ended_at
        if row.get('is_quest_updated'):
            run.quest = row['is_quest_updated']
            self.outbox.append(('quest_no', run.quest))


class Instances:
    """world.piaomiaolu. Runs are keyed by (character, task)."""

    def __init__(self, world, *, auto=True):
        self.world, self.auto = world, auto
        self.clock = time.time
        self.runs = {}
        self._guides = {}
        self._guide_tables = None
        self._task = None
        self._closed = False

    # ------------------------------------------------------------ combat/AOI hooks
    @property
    def routes(self):
        return rules_of.load_rules(self.world.tw).routes if self.world else rules_of._defaults()

    def supported(self, spaceno):
        return spaceno in self.routes.scenes

    def task_entrance(self, player, scene):
        # TW task_manager.py:653 resolves the instance through task_entrance_npc_no.
        # npc_func.py button function 6 uses button_1_params. These are task
        # positions, not permanent space placements and have no placement serial.
        props = player.actor.properties
        if player.actor.body.spaceno != scene or not props.has_root(ROOT):
            return None
        root = props.snapshot_root(ROOT, View.OWNER)
        number = rules_of.active_task(root, self.routes)
        if number is None:
            return None
        tw = self.world.tw
        task = tw.get('tasks', number)
        if task['task_npc_world'] != scene or self._entry_code(player, number)[0]:
            return None
        if tw is not self._guide_tables:
            self._guides.clear()
            self._guide_tables = tw
        if number not in self._guides:
            no = task['task_entrance_npc_no']
            npc = tw.get('npcs', no)
            if (npc.get('is_battle_type') or no in tw.rows['local_npc_with_task']
                    or npc.get('button_1_function') != 6
                    or npc.get('button_1_params') != (npc['instance_id'],)):
                raise TableError('npcs', no, reason='unverified_task_entrance')
            entity = self.world.app.entity('Npc', new_id())
            data = {'No': no, 'base': {'GraphParameters': {}}}
            self._guides[number] = Actor(
                entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                Stationary(task['task_npc_pos'], task['task_npc_yaw']), template=no)
        return self._guides[number]

    def instance_for_player(self, player):
        number = self.routes.scenes.get(player.actor.body.spaceno)
        if number is None:
            return None
        run = self.runs.get((player.session.char.id, number))
        if run is None or run.owner is not player or not self._current(player, run.scene):
            return None
        if run.epoch is not None and player.view.epoch != run.epoch:
            return None
        return run

    def candidates_for(self, player):
        run = self.instance_for_player(player)
        if run is None:
            return None
        return {guid: actor for guid, actor in run.monsters.items() if not actor.body.retired}

    def private_monster_pool(self, run):
        return list(run.monsters.values())

    def notify_monster_dead(self, run, actor):
        """Count a kill only for the run that owns this very actor."""
        if (run.monsters.get(actor.guid) is actor and actor.body.died is not None
                and actor.body.attrs['HP'] == 0 and not run.finished):
            run.killed.add(actor.placement)

    def on_player_offline(self, player):
        char_id = player.session.char.id
        for key, run in list(self.runs.items()):
            if key[0] == char_id and run.owner is player:
                run.owner = None
                if run.settled:
                    self._discard(run)

    # ------------------------------------------------------------ entry and exit
    def _player(self, char_id):
        return next((p for p in self.world.players.values()
                     if p.session.char.id == char_id and p.session.state == 'IN_GAME'), None)

    def _current(self, player, spaceno):
        return (self.world.players.get(player.actor.guid) is player
                and player.session.state == 'IN_GAME' and player.actor.body.spaceno == spaceno)

    def _entry_code(self, player, number):
        """(code, tid, idx) from the persisted pointers only."""
        props = player.actor.properties
        if not props.has_root(ROOT):
            return ERR_ENTER_SPACE_OF_INVALID_SPACENO, '', 0
        root = props.snapshot_root(ROOT, View.OWNER)
        if rules_of.active_task(root, self.routes) != number:
            return ERR_ENTER_SPACE_OF_INVALID_SPACENO, '', 0
        tid, idx = root['task_boss_id'] or root['task_ins_id'], root['task_ins']
        entry = props.snapshot_root('tasks_data', View.OWNER).get(tid) if tid else None
        if not entry or entry['No'] != number or entry['state'] != rules_of.DOING:
            return ERR_ENTER_SPACE_OF_INVALID_SPACENO, '', 0
        level = props.snapshot_root('base', View.OWNER)['level']
        rules = rules_of.load_rules(self.world.tw)
        chapter = idx // 100 if idx else root['boss_idx']
        if level < max(rules.open_level, rules.boss_levels[chapter]):
            return ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT, '', 0
        return 0, tid, idx

    def _create(self, player, number, tid, idx, scene, now):
        tw = self.world.tw
        info = tw.get('scene_info', scene)
        level = monster_level(scene, info, player.actor.body.level)
        events, rows = _script(tw, scene)
        points = {serial: dungeon_point(tw, scene, serial, row['monster_no'], level)
                  for serial, row in rows.items()}
        for serial, row in events.items():
            if row['No'] == WAIT_KILL and (row['number_killed'] != len(row['monsters_id_detected'])
                                           or not set(row['monsters_id_detected']) <= points.keys()):
                raise TableError(f'spaces.s{scene}.event', serial, 'number_killed',
                                 reason='unsupported')
            if row['No'] == RELEASE and not set(row['monster_id_released']) <= points.keys():
                raise TableError(f'spaces.s{scene}.event', serial, 'monster_id_released',
                                 reason='invalid_reference')
        if sum(row['No'] == START for row in events.values()) != 1:
            raise TableError(f'spaces.s{scene}.event', field='No', reason='start')
        return Run(player.session.char.id, number, tid, idx, scene,
                   self.world.app.codec.wire(new_id()), now + info['duration'], events, points)

    async def _refuse(self, session, spaceno, code):
        async with movement_delivery(session):
            await session.reply('rpc_enter_space_back', int(spaceno), int(code), {})

    async def enter_space(self, session, spaceno, *, expected_tid=None):
        """apply_enter_space for the selected task scene. Also resumes after a disconnect."""
        world = self.world
        player = world.players.get(session.entity.guid)
        if (player is None or player.session is not session or session.state != 'IN_GAME'
                or type(spaceno) is not int or not self.supported(spaceno)):
            return
        number = self.routes.scenes[spaceno]
        async with player.lock:
            if (world.players.get(session.entity.guid) is not player or player.session is not session
                    or player.pending or session.state != 'IN_GAME'):
                return
            dungeons = getattr(world, 'dungeons', None)
            from .visits import occupied
            if occupied(world, player):
                await self._refuse(session, spaceno, ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN)
                return
            if (self.instance_for_player(player) is not None
                    or dungeons is not None and dungeons.instance_for_player(player) is not None):
                if player.actor.body.spaceno != spaceno:
                    await self._refuse(session, spaceno, ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN)
                return
            if (player.actor.properties.snapshot_root('attr', View.OWNER)['HP'] <= 0
                    or spaceno in getattr(session, 'missing_maps', ())
                    or (hasattr(world.visits, 'is_dungeon')
                        and world.visits.is_dungeon(player.actor.body.spaceno))):
                await self._refuse(session, spaceno, ERR_ENTER_SPACE_OF_INVALID_SPACENO)
                return
            code, tid, idx = self._entry_code(player, number)
            if expected_tid is not None and tid != expected_tid:
                return
            if not rules_of.scene_ready(world.tw, spaceno):
                code = ERR_ENTER_SPACE_OF_INVALID_SPACENO
            if code:
                await self._refuse(session, spaceno, code)
                return
            now = self.clock()
            key = player.session.char.id, number
            run = self.runs.get(key)
            if run is None or run.tid != tid or not run.finished and now >= run.expires_at:
                run = self._create(player, number, tid, idx, spaceno, now)
            body = player.actor.body
            if not self.supported(body.spaceno):
                run.home = body.spaceno, tuple(body.position), float(body.yaw)
            info = world.tw.get('scene_info', spaceno)
            await world.visits.dungeon_transfer(
                player, spaceno, run.space_id, tuple(float(v) for v in info['entrance']),
                float(info['orientation']), 'piaomiaolu_enter')
            run.owner, run.resend = player, run.started
            run.epoch = getattr(getattr(player, "view", None), "epoch", None)
            self.runs[key] = run
        self.ensure_loop()

    async def exit_player(self, session, *, reason='piaomiaolu_exit'):
        """apply_exit_space. False when the caller is not inside one of these runs."""
        player = self.world.players.get(session.entity.guid)
        if player is None or player.session is not session or session.state != 'IN_GAME':
            return False
        async with player.lock:
            if (self.world.players.get(session.entity.guid) is not player
                    or player.session is not session or session.state != 'IN_GAME' or player.pending):
                return False
            run = self.instance_for_player(player)
            if run is None:
                return False
            if not run.finished:
                await self._fail(run, player)
            await self._leave(run, player, reason)
        return True

    async def _leave(self, run, player, reason):
        if self._current(player, run.scene):
            scene, xyz, yaw = self.world.visits.return_point(player, run.home)
            await self.world.visits.story_transfer(player, scene, xyz, yaw, reason)
        run.owner = None
        if run.settled:
            self._discard(run)

    def _discard(self, run):
        if self.runs.get((run.char_id, run.number)) is run:
            del self.runs[run.char_id, run.number]
        run.owner = None
        run.monsters.clear()

    async def _fail(self, run, player):
        """Caller holds player.lock. The accepted task fails; chips and clears stay."""
        state = player.actor.properties.snapshot(View.STORE)
        live = rules_of.is_live(state, run.number, run.tid, run.idx, self.routes)
        if live:
            def mutate(state):
                rules_of.fail_task(state, run.number, run.tid, self.routes)
                return b'fail'
            await rules_of.commit(self.world, player, f'piaomiaolu:fail:{run.tid}', mutate)
        self.runs.pop((run.char_id, run.number), None)
        if live and run.number in self.routes.bosses:
            # chip is still 6, which the client reports as a loss.
            await rules_of.send_event(player.session, rules_of.E_BOSS_RESULT)

    # ------------------------------------------------------------ script
    async def _space_data(self, session, key, value):
        message = pb.SpaceData(key=encode(key), value=encode(value))
        async with movement_delivery(session):
            await session.conn.send(GATE_CLIENT['set_space_data'], message.SerializeToString())
        session.log('protocol', event='send', rpc_name='set_space_data', key=key)

    async def _play(self, run, player, now):
        script = run.script
        if not run.started:
            run.started = True
            script.schedule_start(self.world, now)
        elif run.resend:
            run.resend = False
            if run.quest:
                script.outbox.append(('quest_no', run.quest))
            script._on_wait(self.world, run)
        script.run_due(self.world, run, now)
        if len(run.killed) != run.reported:
            script._on_wait(self.world, run)
        while script.outbox:
            await self._space_data(player.session, *script.outbox[0])
            script.outbox.pop(0)

    async def _settle(self, run, player, now):
        world = self.world
        state = player.actor.properties.snapshot(View.STORE)
        if not rules_of.is_live(state, run.number, run.tid, run.idx, self.routes):
            run.settled = True
            return
        rules = rules_of.load_rules(world.tw)
        row, fragments = rules_of.owed(rules, state, run.number, run.idx, run.finished_at)
        if row is None:
            # A retry after a full bag must still own the weekly claim.
            # Retire an ineligible run without a payout or a success event.
            await self._fail(run, player)
            await self._leave(run, player, 'piaomiaolu_exit')
            return
        try:
            if run.reward is None:
                level = state['base']['level']
                run.reward = rules_of.roll(world.tw, row, level), fragments
            payload, fragments = run.reward
            if payload:
                mail.apply_reward(world, state, payload)   # preview on the copy

            def mutate(state):
                rules_of.settle(world, state, run.number, run.tid, run.idx, payload,
                                fragments, int(run.finished_at))
                return b'settle'
            await rules_of.commit(world, player, f'piaomiaolu:settle:{run.tid}', mutate)
        except ValueError as exc:
            # Usually a full bag. Nothing changed; keep the finished run and retry.
            run.retry_at = now + RETRY_DELAY
            if not run.blocked:
                run.blocked = True
                player.session.app.gaps.error(exc, player.session)
            return
        run.settled = True
        if fragments:
            await rules_of.send_event(player.session, rules_of.E_REWARD,
                                      data={'num': fragments, 'task_ins': run.idx})
        if run.number in self.routes.bosses:
            await rules_of.send_event(player.session, rules_of.E_BOSS_RESULT)
        else:
            await rules_of.send_event(player.session, rules_of.E_INS_RESULT,
                                      data={'task_ins': run.idx})

    async def _step(self, run, player, now):
        """Caller holds player.lock."""
        if run.owner is not None and run.owner is not player:
            run.owner = None                      # a new login replaced the session
        inside = run.owner is player
        if inside and self.instance_for_player(player) is not run:
            run.owner, inside = None, False       # left by some other road
            # A map that never arrived is returned home by visits: no penalty.
            if run.started and not run.finished:
                await self._fail(run, player)
                return
        if inside and not run.finished and now >= run.expires_at:
            await self._fail(run, player)
            await self._leave(run, player, 'piaomiaolu_timeout')
            return
        # FBFINISHEVENT dispatches E_DUNGEON_OVER. piaomiaolu_service:86–94
        # queues the results but issues no exit RPC. SERVER_DRAFT_POLICY:
        # return on the tick after settlement, behind all reward/result frames.
        # A rejected settlement, a pending transfer or a new epoch cannot exit.
        if run.settled:
            if not inside:
                self._discard(run)
            elif not player.pending:
                await self._leave(run, player, 'piaomiaolu_complete')
            return
        if inside and not player.pending:
            for actor in run.monsters.values():
                body = actor.body
                if body.died is not None and now >= body.died + body.point.corpse_time:
                    body.retired = True
            await self._play(run, player, now)
        if run.finished and not run.settled and not player.pending and now >= run.retry_at:
            await self._settle(run, player, now)
        if run.settled and run.owner is None:
            self._discard(run)

    async def tick(self, now=None):
        now = self.clock() if now is None else now
        for key, run in list(self.runs.items()):
            if self.runs.get(key) is not run:
                continue
            player = self._player(run.char_id)
            if player is None:
                run.owner = None
                if run.settled or not run.finished and now >= run.expires_at:
                    self._discard(run)
                continue
            try:
                async with player.lock:
                    if self.runs.get(key) is not run:
                        continue
                    if run.owner is None and not run.finished and now >= run.expires_at:
                        self._discard(run)        # expired while away: no penalty
                    elif self.world.players.get(player.actor.guid) is player:
                        await self._step(run, player, now)
            except _NETWORK:
                continue
            except Exception as exc:
                run.retry_at = now + RETRY_DELAY
                self.world.app.gaps.error(exc, player.session)

    # ------------------------------------------------------------ lifecycle
    def ensure_loop(self):
        if not self.auto or self._closed or self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop(), name='piaomiaolu-loop')

    async def _loop(self):
        while self.runs:
            await asyncio.sleep(LOOP_INTERVAL)
            await self.tick()

    async def shutdown(self):
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None
