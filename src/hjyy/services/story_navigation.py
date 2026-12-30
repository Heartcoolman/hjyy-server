"""Dispatch owner-local travel under the movement lock.

Task flights take priority. The shared local move handler checks free qfly
edges before considering a coach departure. Airborne samples stay private.
"""
from dataclasses import dataclass, replace
import math
import time

from hjyy.sync.schema import View
from . import chapter, chapter_rules as rules, xianyu_roof
from .movement import ARRIVAL_RADIUS, POSE_INTERVAL, Motion, blocked_segment
from .tables import position
from .tw_data import generation_index
from .visits import ARRIVAL_TIMEOUT


START, STOP = 'start_local_move', 'stop_local_move'


@dataclass(frozen=True, slots=True)
class GuideJump:
    """Guider.set_jump_point:894–899, StateGuiderJump:55–75.

    The fourth special_list value selects the animation. The observer
    always receives flag 0. This action can break into an airborne skill,
    so its checked frames cost normal horizontal credit and never warp.
    """
    task: str
    number: int
    choice: int
    section: int | None = None

    def current(self, player):
        tasks = player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)
        item = tasks.get(self.task, {})
        return item.get('No') == self.number and item.get('state') == chapter.DOING

    def skill_ready(self, player):
        from .p10_scene import root
        tw = player.session.app.world.tw
        school = player.actor.body.school
        return any(row.get('related_task_id') == self.number and row.get('is_stop')
                   and school in row.get('school', ()) and row.get('trigger_event')
                   and row.get('finish_event')
                   for row in _completed_steps(tw, root(player, 'guides')))


@dataclass(slots=True)
class GuideLanding:
    """One descent from a checked guide jump into its authored encounter.

    StateGuiderJump.leave:146, StateSkill:161–208 and SkillHelper:382–397.
    Pose sending may be disabled through a combo. Contact can precede STOP
    (EW7 P7118–23), or follow it after a sampled fall (P18480–98).
    """
    jump: xianyu_roof.ScriptedJump
    cast: object
    started: float
    stop: tuple | None = None
    contact: float | None = None

    def current(self, player, now):
        from .movement import _model
        return (0 <= now - self.started < ARRIVAL_TIMEOUT and self.jump.path.valid(player)
                and self.jump.motion.model == _model(player.session.app.world.tw, player.actor.body)
                and self.jump.guide.current(player) and not player.air.active
                and not player.air.playback and not player.travel.relocation)

    def follows(self, player, cast, now):
        return (not self.stop and self.current(player, now) and cast.tid > self.cast.tid
                and cast.row.get('is_fly_skill') and self.cast.row.get('combo') == cast.row['id'])

    def stopped(self, player, args, now):
        point, change = args
        if (self.stop or type(change) not in (int, bool) or change != 1
                or type(point) is not list or not position(tuple(point)) or not self.current(player, now)):
            return False
        self.stop = now, tuple(point)
        return True

    def covers(self, player, xyz, now, available):
        from .movement import _resources, _support_delta

        body, travel = player.actor.body, player.travel
        cast = self.cast
        if (not self.stop or self.contact is None or not player.air.on_land
                or player.combat.cast or not self.current(player, now)
                or player.combat.last_ended != (cast.epoch, cast.main, cast.row['id'], cast.tid)
                or not self.started <= self.contact <= now or not self.started <= self.stop[0] <= now
                or body.position != travel._last_pose or xyz[1] >= body.position[1]
                or math.dist(xyz[::2], body.position[::2]) > min(available, ARRIVAL_RADIUS)):
            return False
        stopped, point = self.stop
        if self.contact <= stopped:
            # The terminal combo's first post-STOP pose must be identical.
            if cast.row.get('combo') or now-stopped > POSE_INTERVAL or math.dist(point, xyz) > 1e-4:
                return False
        else:
            # An interrupted chain needs a checked fall before contact, not
            # merely a client LAND. Only finish straight down on that tick.
            prior = travel.previous_ground
            if (not prior or not stopped < travel.updated <= self.contact
                    or now-self.contact > xianyu_roof.JITTER or xyz[::2] != body.position[::2]
                    or not point[1] > prior[0][1] > body.position[1]
                    or math.dist(point[::2], body.position[::2]) > ARRIVAL_RADIUS):
                return False
        # A floor comes from the current task, never from STOP. Restrict
        # the landing to the same jump corridor and check loaded collision.
        row = player.session.app.world.tw.get('tasks', self.jump.guide.number)
        route = self.jump.path
        if (row.get('special_monsters_world') != body.spaceno
                or not xianyu_roof.corridor(route.origin, route.dest, xyz, ARRIVAL_RADIUS)[0]
                or not any(position(pos) and math.dist(pos[::2], route.dest[::2]) <= travel.limits.burst
                           and abs(pos[1]-xyz[1]) <= _support_delta()
                           for group in row.get('special_monsters_pos', ()) for pos in group)):
            return False
        support = _resources().query(body.spaceno, xyz, xyz)
        return support.status == 'unavailable' or bool(
            support.path and abs(support.height-xyz[1]) <= _support_delta())


def _completed_steps(tw, bag):
    for record in bag.values():
        if isinstance(record, dict) and record.get('is_finished'):
            section = tw.rows['guider_section'].get(record['No'], {})
            if period := section.get('period_range'):
                yield tw.rows['guider_task'].get(period[-1], {})


def _platforms(tw, number, scene):
    """Nearest arrival on each predecessor chain. Never skip a transfer."""
    def build():
        pending, seen, starts = [number], set(), []
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            row = tw.rows['tasks'].get(key, {})
            if row.get('finish_space_no'):
                origin = row.get('finish_space_position')
                if row['finish_space_no'] == scene and position(origin):
                    starts.append(origin)
            elif row.get('parallel_universes') == scene:
                pending.extend(row.get('pre_task', ()))
        return tuple(starts)
    return generation_index(tw, 'guide.platforms', (number, scene), build)


def _guide_jump(world, player, current, now):
    from .p10_scene import root
    body = player.actor.body
    tw = world.tw
    for row in _completed_steps(tw, root(player, 'guides')):
        spec = row.get('special_list') or ()
        if (len(spec) != 4 or not row.get('is_stop') or not row.get('end_mark')
                or not position(spec[:3]) or not float(spec[3]).is_integer()):
            continue
        number = row.get('related_task_id')
        tasks = root(player, chapter.TASKS)
        tid = next((k for k, item in tasks.items() if isinstance(item, dict)
                    and item.get('No') == number and item.get('state') == chapter.DOING), None)
        task = tw.rows['tasks'].get(number, {})
        if not tid or task.get('parallel_universes') != body.spaceno:
            continue
        # The guide starts on the preceding chapter's arrival platform.
        for origin in _platforms(tw, number, body.spaceno):
            if math.dist(body.position, origin) <= player.travel.limits.burst:
                edge = xianyu_roof.Edge(row['id'], origin, spec[:3], 0)
                route = xianyu_roof.Route(current, body.position, edge, player.session,
                                         character=body.id)
                return xianyu_roof.ScriptedJump((route,), now,
                                                guide=GuideJump(tid, number, int(spec[3])))


def _active_jump(world, player, scope, key, now):
    """Guider.set_jump_point:894–899, StateGuiderJump:55–75.

    A multi-stage lesson sets the destination on the first active step.
    It starts from the player's checked pose, before the section finishes.
    """
    progress = getattr(player, 'guide_progress', None)
    tid, number, epoch = key
    if not progress or progress.epoch != epoch or not progress.active:
        return
    section, step = progress.active
    row = world.tw.rows['guider_task'].get(step, {})
    spec = row.get('special_list') or ()
    body, travel = player.actor.body, player.travel
    if (row.get('period') != section or row.get('special') != 'jump'
            or row.get('related_task_id') != number or len(spec) != 4
            or not position(spec[:3]) or not float(spec[3]).is_integer()
            or not player.air.on_land or travel.relocation or travel._last_pose != body.position
            or math.dist(body.position[::2], spec[:3:2]) > travel.limits.burst + ARRIVAL_RADIUS
            or not any(e.dest == spec[:3] and abs(e.start[1]-body.position[1])
                       <= xianyu_roof.START_NAV_DIST for e in task_edges(world.tw, number)[0])):
        return
    edge = xianyu_roof.Edge(step, body.position, spec[:3], 0)
    route = xianyu_roof.Route(scope, body.position, edge, player.session, character=body.id)
    guide = GuideJump(tid, number, int(spec[3]), section)
    return xianyu_roof.ScriptedJump((route,), now, guide=guide)


def task_edges(tw, number):
    """TaskNavigate:172–182. Match No=2 edges to tasks.target_position.

    The animated destination may sit just above the task's ground. Multiple
    edges may share it (s74 points 45 and 48). Prefer the previous objective
    when it is an exact takeoff, then select by the actual ground pose.
    """
    def build():
        row = tw.rows['tasks'].get(number, {})
        scene, ground = row.get('target_space'), row.get('target_position')
        if not scene or not position(ground):
            return (), ()
        previous = tuple(p['target_position'] for n in row.get('pre_task', ())
                         if (p := tw.rows['tasks'].get(n, {})).get('target_space') == scene
                         and position(p.get('target_position')))
        choices = tuple(edge for edge in xianyu_roof.edges(tw, scene)
                        if edge.dest[::2] == ground[::2]
                        and abs(edge.dest[1] - ground[1]) <= xianyu_roof.START_NAV_DIST)
        linked = tuple(edge for edge in choices if edge.start in previous)
        return linked or choices, previous

    return generation_index(tw, 'task_flights', number, build)


@dataclass(frozen=True, slots=True)
class TaskGoal:
    """TaskNavigate:172–182 adds a required objective to the shared qfly edge."""
    task: str
    number: int
    epoch: int
    source: tuple
    air_end: tuple
    ground: tuple
    radius: float
    scope: tuple | None

    def current(self, world, player):
        return ((self.scope is None or self.scope == xianyu_roof.scope(player))
                and _current(world, player) == (self.task, self.number, self.epoch))

    def guide_pause(self, player):
        # Guider.pre_exec_task:727. Only an active, related stop at this endpoint.
        guide = getattr(player, 'guide_progress', None)
        if not guide or guide.epoch != self.epoch or not guide.active:
            return False
        section, step_id = guide.active
        step = player.session.app.world.tw.rows['guider_task'].get(step_id, {})
        return (step.get('period') == section and step.get('special') == 'jump'
                and step.get('related_task_id') == self.number and step.get('is_stop') == 1
                and step.get('special_list') == self.air_end)

    def reached(self, tw, pos, last):
        bottom, top = sorted((self.air_end[1], self.ground[1]))
        y = min(top, max(bottom, pos[1]))
        row = tw.get('tasks', self.number)
        trap_pos = pos
        if 'target_trap' in row and pos[1] < self.ground[1]:
            # Terrain below the trap still requires two samples in its footprint.
            trap_pos = (pos[0], self.ground[1], pos[2])
            if not chapter._inside(tw, row, (last[0], self.ground[1], last[2])):
                return False
        return (row['target_position'] == self.ground
                and ('target_trap' not in row or chapter._inside(tw, row, trap_pos))
                and math.dist(pos, (self.ground[0], y, self.ground[2])) <= self.radius)

    def trace(self, player, action, **fields):
        _trace(player, self.number, action, **fields)

    async def complete(self, world, player):
        await chapter.check_trap_locked(world, player)


class Flight(xianyu_roof.NavigationFlight):
    """The chapter slot has the same trajectory and lifecycle as a free route."""
    __slots__ = ('resuming', 'last_report')

    def __init__(self, task, number, epoch, started, source, air_end, ground, radius,
                 *, edge=None, scope=None, anchor=None, last=None, passed=False):
        goal = TaskGoal(task, number, epoch, source, air_end, ground, radius, scope)
        routes = (xianyu_roof.Route(scope, source, edge),) if edge else ()
        super().__init__(routes, started, goal=goal, anchor=anchor, last=last, passed=passed)
        self.resuming = False
        self.last_report = None

    @property
    def epoch(self):
        return self.goal.epoch

    @epoch.setter
    def epoch(self, value):
        self.goal = replace(self.goal, epoch=value)

    def arm(self, player, data):
        result = super().arm(player, data, now=time.monotonic())
        if self.resuming:
            if not result:
                self.cancel(player)
            self.resuming = False
        return result

    def resume(self, player, space_id, now):
        """StateNavigating.__fly_anim -> StateGuiderJump.__do_fly_next.

        P5291–96 already took off. P5337 repeats START during the matching
        jump guide, before STOP. Keep the original clock and private anchor.
        The new JumpDes must still identify the very same directed edge.
        """
        if (self.guided_jump or not self.announced or self.anchor is None or not self.path
                or self.last is None or player.air.on_land or not self.valid(player, now)
                or not self.goal.scope or space_id != player.session.app.codec.wire(self.goal.scope[1])
                or not self.goal.guide_pause(player)):
            return False
        self.guided_jump = self.resuming = True
        self.announced = False
        self.goal.trace(player, 'guide_resume')
        return True

    def sample(self, player, xyz, yaw, speed, now):
        if self.resuming:
            self.cancel(player)
            return False
        if self.guided_jump and self.last_report is not None:
            # Do not turn the guide's pause into reusable per-step credit.
            limits = player.travel.limits
            elapsed = now - self.last_report
            if (elapsed < 0 or math.dist(self.last, xyz) > limits.burst + limits.max_speed*elapsed
                    or math.dist(xyz[::2], self.air_end[::2])
                    > math.dist(self.last[::2], self.air_end[::2]) + ARRIVAL_RADIUS
                    or blocked_segment(player, self.last, xyz)):
                self.cancel(player)
                return False
        consumed = super().sample(player, xyz, yaw, speed, now)
        if consumed:
            self.last_report = now
        return consumed

    def can_stop(self, player, args, now):
        return not self.resuming and super().can_stop(player, args, now)

    def arrived(self, tw, pos, limits, now):
        return self.reached(tw, pos, limits, now)


def _current(world, player):
    body, props = player.actor.body, player.actor.properties
    if (not world.app.config.auto_chapter
            or not player.travel or player.pending or player.air.active or player.combat.forbid_move):
        return None
    tasks = props.snapshot_root(chapter.TASKS, View.OWNER)
    tid = tasks.get(chapter.CURRENT)
    item = tasks.get(tid, {})
    number = item.get('No')
    if (not number or item.get('state') != chapter.DOING
            or item.get(chapter.ENTERED) or item.get(rules.DESTINATION)
            or props.snapshot_root('attr', View.OWNER)['HP'] <= 0):
        return None
    row = world.tw.get('tasks', number)
    if row.get('target_space') != body.spaceno or not task_edges(world.tw, number)[0]:
        return None
    finished = props.snapshot_root(chapter.FINISHED, View.OWNER)
    if all(finished.get(n) for n in row.get('pre_task', ())):
        return tid, number, player.view.epoch


def _trace(player, number, action, **fields):
    player.session.log('protocol', event='chapter_navigation', action=action,
                       template=number, **fields)


def deck_catchup(player, xyz, elapsed):
    """First post-story pose after an untargeted destination skill.

    Pure P6238–6251, P6362: a story pause can exceed the entire clip.
    Only the next unsampled segment of its original translation may finish.
    """
    from .dungeon_cues import timeline
    from .movement import _model, _translation

    world = player.session.app.world
    epoch, tid, origin, yaw, *issued = player.travel.banquet_dash
    ended = player.combat.last_ended
    if (player.view.epoch != epoch or not ended or (ended[0], ended[3]) != (epoch, tid)
            or player.combat.cast or player.roof or player.air.active or not player.air.on_land):
        return False
    player.travel.banquet_dash = None
    key = _current(world, player)
    if not key or not any(e.dest[1] > world.tw.get('tasks', key[1])['target_position'][1]
                          for e in task_edges(world.tw, key[1])[0]):
        return False
    body = player.actor.body
    row = world.tw.rows['skill'].get(f'{ended[2]}_1')
    if not row or row.get('school') != body.school or row.get('attack_move_control') != 1:
        return False
    model = _model(world.tw, body)
    if issued and issued != [model]:
        return False
    # Old four-field receipts did not record a model. Use only a distance
    # common to every school model when that historical body is unavailable.
    models = (model,) if model else world.tw.get('school_show', body.school)['model_id_2']
    reach = row.get('attack_distance_horizontal', 0.)
    for model in models:
        clip = timeline(row.get('skill_id') or row['id'], model, motion=True)
        if not clip:
            return False
        reach = min(reach, _translation(clip)[2])
    old = body.position
    dx, dy, dz = (b - a for a, b in zip(origin, xyz))
    sx, sz = math.sin(yaw), math.cos(yaw)
    ox, oz = old[0] - origin[0], old[2] - origin[2]
    prior = ox * sx + oz * sz
    return (0 < prior < dx * sx + dz * sz <= reach
            and abs(ox * sz - oz * sx) <= ARRIVAL_RADIUS
            and math.hypot(dx * sz - dz * sx, dy) <= ARRIVAL_RADIUS
            and abs(old[1] - xyz[1]) <= ARRIVAL_RADIUS
            and math.dist(old, xyz) <= world.tw.get('move_speed', 1)['run'] * elapsed)


def deck_height(player, xyz, now):
    # TW SyncMainPlayer.stop_local_move:51. P6504–6511: one late frame
    # at -15.4837 follows qfly's -15.468, before finish_task_position.
    # Preserve the validated tasks[50608] deck Y only for that frame.
    # Horizontal motion, facing and speed still pass Travel.check.
    flight, landed = player.travel.deck_end
    player.travel.deck_end = None
    limits = player.travel.limits
    if (0 <= now - landed <= limits.burst / limits.max_speed
            and player.actor.body.position == flight.ground and not player.air.active
            and player.view.epoch == flight.epoch and math.dist(xyz, flight.air_end) <= ARRIVAL_RADIUS):
        return xyz[0], flight.ground[1], xyz[2]
    return xyz


def sample_locked(world, player, xyz, yaw, speed, now):
    return player.roof.sample(player, xyz, yaw, speed, now)


async def recover_roof_locked(world, player, xyz, now):
    """An interrupted flight can only return to its completed takeoff."""
    retry, player.roof_retry = player.roof_retry, None
    if not retry or not 0 <= now - retry.start <= ARRIVAL_TIMEOUT or not retry.valid(player, now):
        return False
    goal = retry.goal
    if (blocked_segment(player, retry.anchor, goal.source)
            or math.dist(xyz, goal.ground) > goal.radius
            or not chapter._inside(world.tw, world.tw.get('tasks', goal.number), xyz)):
        return False
    await world.transform_locked(player, goal.source, player.actor.body.yaw,
                                 source='chapter_retry_takeoff')
    return True


async def local_move(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME':
            return
        now = time.monotonic()
        body = player.actor.body
        if player.air.mode(player, now) in (Motion.CUTSCENE, Motion.FREE_JUMP):
            return
        if (name == START and isinstance(player.roof, Flight)
                and player.roof.resume(player, args[0], now)):
            return
        # StateSkill.leave and navigation share SyncMainPlayer's transition.
        # Record evidence only. The existing route/coach handler owns any warp.
        if player.travel:
            player.travel.local_move(player, name == START, args, now)
        if name == START:
            if player.air.scripted:
                player.air.scripted.cancel(player)
            player.roof = player.roof_retry = None
            key = _current(world, player)
            if not key:
                current = xianyu_roof.scope(player)
                if (world.app.config.auto_chapter and current
                        and args[0] == world.app.codec.wire(current[1])
                        and (guided := _guide_jump(world, player, current, now))):
                    player.air.scripted = guided
                    return
                return await xianyu_roof.local_locked(world, player, True, args, now)
            scope = xianyu_roof.scope(player)
            space_id, = args
            number = key[1]
            if not scope or (space_id != session.app.codec.wire(scope[1])
                             and not (type(space_id) is int and space_id == 0
                                      and session.app.space.matches(player))):
                _trace(player, number, 'wrong_space')
                return
            if (space_id == session.app.codec.wire(scope[1])
                    and (guided := _active_jump(world, player, scope, key, now))):
                player.air.scripted = guided
                return
            row = world.tw.get('tasks', number)
            ground = row['target_position']
            choices, previous = task_edges(world.tw, number)
            edge = min(choices, key=lambda e: math.dist(body.position, e.start))
            radius = world.tw.get('npc_navigate', 1)['find_npc_radius']
            burst = player.travel.limits.burst
            # The phone may begin directly from the preceding objective,
            # within the takeoff and packet tolerances of this same edge.
            source = next((p for p in previous if math.dist(body.position, p) <= radius
                           and math.dist(p, edge.start) <= burst + xianyu_roof.START_NAV_DIST + radius),
                          edge.start)
            flight = Flight(*key, now, source, edge.dest, ground, radius, edge=edge, scope=scope)
            if math.dist(body.position, source) > burst:
                # An interrupted jump may rejoin below its *completed*
                # takeoff. No retry can move the player to the destination.
                if ('target_trap' in row and source in previous and source == edge.start
                        and body.position[1] < min(source[1], ground[1])
                        and all(min(a, b) < v < max(a, b) for a, b, v in
                                zip(source[::2], ground[::2], body.position[::2]))):
                    flight.anchor = body.position
                    player.roof_retry = flight
                    _trace(player, number, 'outside_start')
                    return
                return await xianyu_roof.local_locked(world, player, True, args, now)
            return await xianyu_roof.local_locked(world, player, True, args, now, flight=flight)
        await xianyu_roof.local_locked(world, player, False, args, now)
