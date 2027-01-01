"""TW local navigation. Flights use navipoint, coaches use transportation_npc.

TaskNavigate:172–182 reads both endpoints. StateNavigating:1566–1609
follows the directed nav_diagram. A coach trip cannot authorize a flight.
"""
from bisect import bisect_right
from dataclasses import dataclass, replace
import math
from operator import itemgetter
import time

from . import navigation_data
from .movement import (ARRIVAL_RADIUS, ARRIVAL_TURN, MOVIE_TIMEOUT, POSE_INTERVAL,
                       MoveError, _model, blocked_segment)
from .tables import position
from .tw_data import generation_index

# hexm/client/consts/nav_consts.py:22,25. Use these as server tolerances
# with the existing movement jitter allowance, not as teleport radii.
START_NAV_DIST = 2.0
END_NAV_DIST = 1.5
FLY_DISTANCE = 1.5  # StateNavigating:64,1277–1280
GRAVITY = 10.0  # Physics.init_gravity:260, downward along Y.
DEFAULT_TRANSPORT_YAW = 1.5  # StateNavigating.start_navigate:1581–90, radians.


def _projection(a, b, point):
    """Progress along and distance from a finite navigation segment."""
    length = math.dist(a, b)
    if not length:
        return 0., 0., math.dist(point, a)
    along = sum((q - x) * (y - x) for q, x, y in zip(point, a, b)) / length
    t = min(1., max(0., along / length))
    nearest = tuple(x + t * (y - x) for x, y in zip(a, b))
    return along, length, math.dist(point, nearest)


def corridor(origin, dest, xyz, radius):
    """One directed corridor for task and free navigation, including vertical edges."""
    a, b, p = origin[::2], dest[::2], xyz[::2]
    if math.dist(a, b) <= ARRIVAL_RADIUS:
        a, b, p = origin, dest, xyz
    along, length, lateral = _projection(a, b, p)
    margin = min(END_NAV_DIST, length / 4)
    return lateral <= radius, margin < along < length - margin


@dataclass(frozen=True, slots=True)
class Edge:
    nav: int
    start: tuple
    dest: tuple
    choice: int | None


def edges(tw, scene):
    """Index just the directed qfly segments, once per table generation."""
    def build():
        return tuple(dict.fromkeys(Edge(*r) for r in navigation_data.directed(tw, scene)))

    return generation_index(tw, 'navigation_flights', scene, build)


def navigation(player):
    """Read the current local candidate or flight without arming or expiring it."""
    return player.air.scripted or getattr(player, 'roof', None)


def scope(player):
    """Bind local movement to the live map, including uninstanced world maps."""
    world = getattr(getattr(player.session, 'app', None), 'world', None)
    if (not getattr(world, 'tw', None) or not player.travel or player.pending
            or player.combat.dead or player.combat.forbid_move):
        return None
    scene = player.actor.body.spaceno
    space_id = getattr(player, 'space_id', None)
    manager = getattr(world, 'dungeons', None)
    inst = manager.instance_for_player(player) if manager else None
    if inst:
        if (not space_id or player.session.entity.wire_id not in inst.members_in_space
                or inst.flow and inst.flow.ended):
            return None
    elif manager and manager.supported(scene):
        return None
    if not space_id:
        # The initial on_teleport_in uses app.space.id before the first transfer.
        visits = getattr(world, 'visits', None)
        space_id = visits.instances.get(scene) if visits else None
    if space_id:
        return scene, space_id, player.view.epoch
    return None


@dataclass(frozen=True, slots=True)
class Route:
    scope: tuple
    origin: tuple
    edge: Edge
    owner: object = None
    flow: object = None
    character: bytes | None = None
    takeoff: tuple | None = None

    @property
    def dest(self):
        return self.edge.dest

    def valid(self, player):
        if (self.owner is not None and self.owner is not player.session
                or self.character is not None and self.character != player.actor.body.id
                or scope(player) != self.scope):
            return False
        manager = getattr(player.session.app.world, 'dungeons', None)
        inst = manager.instance_for_player(player) if manager else None
        return self.flow is (inst.flow if inst else None)

    def near(self, pos, extra=0.):
        return (abs(pos[1] - self.dest[1]) <= START_NAV_DIST + ARRIVAL_RADIUS
                and self.over_endpoint(pos, extra))

    def over_endpoint(self, pos, extra=0.):
        # Paid motion already passed Travel.check. Include the same position
        # jitter used at takeoff. This cannot authorize a scripted teleport.
        return math.dist(pos[::2], self.dest[::2]) <= START_NAV_DIST + END_NAV_DIST + ARRIVAL_RADIUS + extra


def _approach(player, edge, now):
    """Intersect the last checked run with the near side of the takeoff sphere.

    StateNavigating:1418–1422 uses physics.position, not the last transmitted
    pose. Do not move the server actor or use the first airborne XYZ to aim.
    """
    travel, body = player.travel, player.actor.body
    origin = body.position
    if (not travel.previous_ground or travel._last_pose != origin or travel.relocation
            or not 0 <= now - travel.updated <= travel.limits.burst / travel.limits.max_speed):
        return
    prior, _ = travel.previous_ground
    dx, dz = (b-a for a, b in zip(prior[::2], origin[::2]))
    length = math.hypot(dx, dz)
    if (length <= ARRIVAL_RADIUS
            or abs(math.remainder(math.atan2(dx, dz)-body.yaw, math.tau)) > ARRIVAL_TURN):
        return
    sx, sz = dx / length, dz / length
    x, y, z = (b-a for a, b in zip(origin, edge.start))
    side = x * sz - z * sx
    if abs(side) > ARRIVAL_RADIUS or abs(y) > ARRIVAL_RADIUS:
        return
    run = x * sx + z * sz - math.sqrt(FLY_DISTANCE**2 - y*y - side*side)
    credit = travel.remaining + (now - travel.updated) * travel.limits.max_speed
    if 0 < run <= min(length + ARRIVAL_RADIUS, travel.limits.burst, credit):
        point = origin[0] + run*sx, origin[1], origin[2] + run*sz
        if not blocked_segment(player, origin, point):
            return point


def routes(player, *, scripted=False, now=None):
    """Collect *all* nearby edges. A shared takeoff can have several exits."""
    current = scope(player)
    if not current:
        return ()
    origin = player.actor.body.position
    # The last verified samples before start_local_move were 2.148 m and
    # 2.057 m from the R6 takeoffs. A paid jump may start farther down a
    # slope, but only uses this lookup to verify terrain after normal motion.
    radius = START_NAV_DIST + (ARRIVAL_RADIUS if scripted else player.travel.limits.burst)
    manager = getattr(player.session.app.world, 'dungeons', None)
    inst = manager.instance_for_player(player) if manager else None
    result = []
    for edge in edges(player.session.app.world.tw, current[0]):
        distance = math.dist(origin, edge.start)
        if origin == edge.dest or distance > max(radius, FLY_DISTANCE + START_NAV_DIST):
            continue
        launch = None
        if scripted and now is not None and distance > FLY_DISTANCE:
            launch = _approach(player, edge, now)
        if launch or distance <= radius:
            result.append(Route(current, origin, edge, player.session, inst.flow if inst else None,
                                getattr(player.actor.body, 'id', None), launch))
    return tuple(result)


def match_event(player, data, choices):
    """StateNavigating.__fly_anim:1409–1436. Rebuild all four observer fields."""
    if type(data) is not dict or set(data) != {'graph', 'flag', 'anim_name', 'dest'}:
        return None, None
    body, tw = player.actor.body, player.session.app.world.tw
    model = _model(tw, body)
    graph = tw.rows['model'].get(model, {}).get('navigation_fly_graph')
    dest, flag = data['dest'], data['flag']
    if (not graph or data['graph'] != graph.encode() or data['anim_name'] != b'qfly'
            or type(dest) is not list or not position(tuple(dest))):
        return None, None
    # _use_fly_navigate:1643–44 maps an absent flag to 0. Some nav_diagram
    # entries use the empty string for that same missing choice.
    matches = (edge for edge in choices
               if (type(flag) is int and flag == (edge.choice or 0)
                   or flag == b'' and edge.choice is None)
               and navigation_data.wire(dest) == navigation_data.wire(edge.dest))
    edge = min(matches, key=lambda e: math.dist(dest, e.dest), default=None)
    if not edge:
        return None, None
    return edge, dict(graph=graph, anim_name='qfly', flag=edge.choice or 0, dest=list(edge.dest))


# Local sampling policy. P1062–1118 intervals are 0.04–0.245 s. Allow three
# physics ticks of jitter and two missed reports, never a bank of unused time.
JITTER = 3 * POSE_INTERVAL
MAX_GAP = 6 * JITTER


@dataclass(slots=True)
class Qfly:
    """Private motion along a single animation, in server seconds and world XYZ."""
    model: int
    keys: tuple
    reach: float
    end: float
    phase: float = 0.
    elapsed: float = 0.
    grounded: bool | None = None

    @classmethod
    def bind(cls, model, clip, origin, dest):
        # ActionMotionCtrl(ScaleY=False) + G_MOTION_DEST_POS and G_YAW.
        # Fit the forward axis to the actual takeoff, add the scaled local
        # height and side excursions, removing any residual endpoint offset.
        dx, dy, dz = (b - a for a, b in zip(origin, dest))
        span = math.hypot(dx, dz)
        nx, nz = (dz / span, -dx / span) if span else (1., 0.)
        frames = clip['frames']
        # In some clips CUE_SKILL_END precedes a small amount of root
        # drift. Interpolate the executed portion, excluding unused keys.
        reach = clip['reach_dest_sec']
        stop = bisect_right(frames, reach, key=itemgetter(0))
        t, *end = frames[stop-1]
        if t < reach:
            u, *tail = frames[stop]
            end = [a + (b-a) * (reach-t) / (u-t) for a, b in zip(end, tail)]
        forward, end_x, end_y = end
        keys = []
        for t, f, x, y in frames[:stop]:
            if t >= reach:
                break
            f /= forward
            side = x - f * end_x
            xyz = (origin[0] + f * dx + side * nx, origin[1] + f * (dy-end_y) + y,
                   origin[2] + f * dz + side * nz)
            keys.append((t, xyz))
        keys.extend(((reach, dest), (clip['end_sec'] + MAX_GAP, dest)))
        return cls(model, tuple(keys), reach, clip['end_sec'])

    def near_end(self, xyz):
        a, b = self.keys[0][1], self.keys[-1][1]
        return math.dist(xyz, b) <= min(ARRIVAL_RADIUS, max(1e-4, math.dist(a, b) / 4))

    @property
    def max_stride(self):
        # Long clips may be sparsely sampled. Never skip an entire flight
        # in one stride, even if STOP waits for the animation to finish.
        return max(MAX_GAP, self.reach / 2)

    def live(self, elapsed):
        return (self.elapsed <= elapsed < self.end + MAX_GAP
                and (elapsed - self.elapsed <= self.max_stride + JITTER or self.phase >= self.reach))

    def interrupted_at(self, point):
        # StateGuiderJump.leave:151 reports the physics pose, not necessarily
        # the last sample sent before the guide paused. Check only the next
        # jitter interval on this clip. The STOP cannot advance the actor.
        for (t, a), (u, b) in zip(self.keys, self.keys[1:]):
            if u < self.phase or t > self.phase + JITTER:
                continue
            along, length, error = _projection(a, b, point)
            if length and error <= ARRIVAL_RADIUS:
                phase = t + (u-t)*max(0., min(1., along/length))
                if self.phase <= phase <= self.phase + JITTER:
                    return True
        return False

    def check(self, xyz, elapsed):
        """Check the directed 3-D corridor, independently of per-frame animation time."""
        if not self.live(elapsed):
            raise MoveError('invalid_navigation_route', stage='step')
        if self.phase >= self.reach:
            if not self.near_end(xyz):
                raise MoveError('invalid_navigation_route', stage='hold')
            self.elapsed = elapsed
            return False

        # A client can run ahead of the pose sender or buffer a group of poses.
        # Search the whole remaining path up to one reporting window ahead.
        # Keep the closest segment, using time only to disambiguate loops/holds.
        low = max(0., self.phase - JITTER)
        high = min(self.reach, elapsed + MAX_GAP / 2, self.phase + self.max_stride + JITTER)
        start = max(0, bisect_right(self.keys, low, key=itemgetter(0)) - 1)
        best = (math.inf, math.inf, 0.)
        for j in range(start, len(self.keys) - 1):
            t, a = self.keys[j]
            u, b = self.keys[j+1]
            if t > high:
                break
            along, length, error = _projection(a, b, xyz)
            phase = (t + (u-t)*max(0., min(1., along/length)) if length
                     else max(t, min(u, elapsed)))
            if low <= phase <= high and error <= END_NAV_DIST:
                best = min(best, (max(0., error - ARRIVAL_RADIUS), abs(phase-elapsed), phase))
        error, _, phase = best
        if not math.isfinite(error):
            raise MoveError('invalid_navigation_route', stage='curve', elapsed_ms=round(elapsed*1000))
        self.phase, self.elapsed = max(self.phase, phase), elapsed
        if elapsed >= self.reach - JITTER and self.near_end(xyz):
            self.phase = self.reach
        # A near-terminal hold or the takeoff alone is never mid-route evidence.
        a, b = self.keys[0][1], self.keys[-1][1]
        margin = min(ARRIVAL_RADIUS, math.dist(a, b) / 4)
        return (.15 * self.reach < phase < .85 * self.reach
                and min(math.dist(a, xyz), math.dist(b, xyz)) > margin)


@dataclass(slots=True)
class NavigationFlight:
    """One private qfly trajectory, with an optional chapter objective.

    A task can authorize a manual takeoff before JumpDes. A free route
    needs the matching graph event. Neither publishes intermediate poses.
    """
    candidates: tuple[Route, ...]
    started: float
    path: Route | None = None
    goal: object | None = None
    anchor: tuple | None = None
    announced: bool = False
    guided_jump: bool = False
    passed: bool = False
    last: tuple | None = None
    motion: Qfly | None = None
    same_node: bool = False
    closed: bool = False
    guide: object | None = None

    @property
    def start(self):
        return self.started

    @property
    def air_end(self):
        return self.goal.air_end if self.goal else self.path.dest

    @property
    def armed(self):
        return not self.closed and (self.announced or self.anchor is not None)

    @property
    def nav(self):
        if self.path:
            return self.path.edge.nav
        return self.candidates[0].edge.nav if len(self.candidates) == 1 else None

    def valid(self, player, now):
        from .airborne import FLIGHT_TIMEOUT
        if (self.closed or player.air.active or player.pending or not player.travel or now < self.started
                or not self.guide and self.anchor is not None and self.anchor != player.actor.body.position):
            return False
        world = player.session.app.world
        if self.goal:
            from .visits import ARRIVAL_TIMEOUT
            # A verified guider pause adds one window, even if the guide
            # cursor has already advanced when stop_local_move arrives.
            timeout = ARRIVAL_TIMEOUT * (2 if self.guided_jump else 1)
            if not self.goal.current(world, player):
                return False
        else:
            path = self.path or self.candidates[0]
            expected = self.last if self.guide and self.last else path.origin
            if player.actor.body.position != expected or not path.valid(player):
                return False
            if self.guide and not self.guide.current(player):
                return False
            if self.announced and blocked_segment(player, path.origin, path.dest):
                return False
            if self.motion:
                from .visits import ARRIVAL_TIMEOUT
                paused = self.guide and self.passed and now - self.started < ARRIVAL_TIMEOUT
                return (self.motion.model == _model(world.tw, player.actor.body)
                        and (self.motion.live(now - self.started) or bool(paused)))
            timeout = FLIGHT_TIMEOUT
            if self.armed:
                # P9808–9850: downhill qfly can outlast the animation.
                run = world.tw.get('move_speed', 1)['run']
                limits = player.travel.limits
                drop = max(0., path.origin[1] - path.dest[1])
                timeout = max(timeout, math.dist(path.origin, path.dest) / run
                              + math.sqrt(2 * drop / GRAVITY) + limits.burst / limits.max_speed)
        return now - self.started < timeout

    def arm(self, player, data, *, now=None):
        now = time.monotonic() if now is None else now
        if self.announced or not self.candidates or not self.valid(player, now):
            return None
        if self.goal and math.dist(player.actor.body.position, self.goal.source) > player.travel.limits.burst:
            return None
        edge, payload = match_event(player, data, (r.edge for r in self.candidates))
        guide_choice = None
        if not edge and self.goal and type(data) is dict and data.get('flag') == 0:
            guide_choice = self.goal.guide_choice(player)
            if guide_choice is not None:
                choices = {replace(r.edge, choice=0): r.edge for r in self.candidates
                           if r.edge.dest == self.goal.air_end}
                match, payload = match_event(player, data, choices)
                edge = choices.get(match)
        repeat = None
        if not edge and not self.goal and not self.guide:
            # P11957/12016. Re-entering navigation at a shared node can
            # replay the arrival animation. Only the incoming directed edge
            # already completed here can identify this same-node JumpDes.
            receipt = player.air.qfly_landing
            if (receipt and receipt.path and 0 <= now - receipt.landed < MOVIE_TIMEOUT
                    and receipt.path.valid(player)
                    and receipt.path.edge in edges(player.session.app.world.tw, receipt.scope[0])
                    and math.dist(player.actor.body.position, receipt.dest) <= ARRIVAL_RADIUS
                    and any(r.edge.start == receipt.dest for r in self.candidates)):
                edge, payload = match_event(player, data, (receipt.path.edge,))
                if edge:
                    repeat = replace(receipt.path, origin=player.actor.body.position, takeoff=None)
        if edge:
            path = repeat or next(r for r in self.candidates if r.edge is edge)
            body = player.actor.body
            model = _model(player.session.app.world.tw, body)
            choice = self.guide.choice if self.guide else payload['flag']
            if guide_choice is not None:
                choice = guide_choice
            clip = navigation_data.curve(body, model, payload['graph'], choice)
            if not clip or blocked_segment(player, body.position, edge.dest):
                return None
            # StateRiding.on_navi_start_fly:149 temporarily hides the mount.
            # No ground leave RPC is required for that animation (P19114).
            from .p10_scene import root
            if not self.goal and (repeat or path.flow is None or root(player, 'mount').get('is_riding')):
                launch = path.takeoff or body.position
                if launch != body.position and blocked_segment(player, launch, edge.dest):
                    return None
                self.motion = Qfly.bind(model, clip, launch, edge.dest)
                self.started = now
            if repeat:
                player.air.qfly_landing = None
                self.same_node = True
            self.path = path
            self.announced = True
            player.travel.interrupt('navigation')
        return payload

    def starts_at(self, actor, xyz, limits):
        # P6389–6399. A sloped approach may reach the edge while climbing.
        # Compare progress to the float32 pose supplied to the owner.
        goal = self.goal
        origin, wire = actor.body.position, actor.transform().pos
        start, first, end = (wire.x, wire.z), xyz[::2], goal.air_end[::2]
        near, _ = corridor(goal.source, goal.air_end, origin, goal.radius)
        near |= math.dist(first, goal.source[::2]) <= goal.radius
        if self.announced:
            near |= math.dist(start, goal.source[::2]) <= START_NAV_DIST + goal.radius
        return (near and math.dist(origin, goal.source) <= limits.burst
                and abs(origin[1] - goal.source[1]) <= goal.radius
                and xyz[1] >= goal.source[1] - goal.radius
                and math.dist(start, first) <= goal.radius
                and math.dist(first, end) <= math.dist(start, end))

    def cancel(self, player):
        self.closed = True
        if self.goal and getattr(player, 'roof', None) is self:
            player.roof = None
        elif player.air.scripted is self:
            if self.motion and self.motion.grounded is not None:
                player.air.on_land = self.motion.grounded
            player.air.scripted = None

    def sample(self, player, xyz, yaw, speed, now):
        if not self.valid(player, now) or not (self.goal or self.announced):
            self.cancel(player)
            if self.motion:
                raise MoveError('invalid_navigation_route', stage='expired_or_blocked')
            return False
        if (self.announced or self.goal) and blocked_segment(
                player, self.last or player.actor.body.position, xyz,
                flight=self if self.path else None):
            self.cancel(player)
            raise MoveError('active_airwall', stage='step')
        if self.motion:
            try:
                player.travel.limits.destination(xyz, yaw)
                if not 0 <= speed <= player.travel.limits.max_speed:
                    raise MoveError('speed_range')
                self.passed |= self.motion.check(xyz, now - self.started)
            except MoveError:
                self.cancel(player)
                raise
            if self.anchor is None:
                self.anchor = self.path.origin
                self.motion.grounded = player.air.on_land
            player.air.on_land = False
            self.last = xyz
            return not self.guide
        if player.air.on_land and (self.anchor is None or not self.goal and not self.passed):
            return False
        limits = player.travel.limits
        if self.anchor is None:
            origin = player.actor.body.position
            if self.goal:
                if not self.starts_at(player.actor, xyz, limits):
                    self.goal.trace(player, 'wrong_origin', candidate=xyz)
                    self.cancel(player)
                    return False
                player.travel.check(origin, xyz, yaw, speed, now, takeoff=True)
                player.travel.landing = None
                self.guided_jump = self.goal.guide_pause(player)
                self.anchor, self.last, self.started = origin, xyz, now
                self.goal.trace(player, 'takeoff')
                return True
            self.anchor = origin
        limits.destination(xyz, yaw)
        if not 0 <= speed <= limits.max_speed:
            raise MoveError('speed_range')
        dest = self.air_end
        radius = self.goal.radius if self.goal else START_NAV_DIST + ARRIVAL_RADIUS
        inside, interior = corridor(self.anchor, dest, xyz, radius)
        if (not inside or not self.goal and xyz[1] < min(self.anchor[1], dest[1]) - END_NAV_DIST
                or math.dist(xyz, self.anchor) > limits.burst + limits.max_speed * (now - self.started)):
            if self.goal:
                self.goal.trace(player, 'off_route', candidate=xyz)
                self.cancel(player)
                return False
            raise MoveError('invalid_navigation_route')
        self.passed |= interior
        self.last = xyz
        return True

    @property
    def ground(self):
        return self.goal.ground if self.goal else self.path.dest

    def reached(self, tw, pos, limits, now):
        dest = self.air_end
        if self.motion:
            # At a repeated node the last near-zero XZ step can precede
            # STOP by a whole sampling window. Still require the apex,
            # both exact end samples and the original animation duration.
            phase = self.motion.phase
            if self.same_node and self.motion.reach - phase <= MAX_GAP / 2:
                phase = self.motion.reach
            return (self.passed and self.last is not None and self.motion.near_end(self.last)
                    and self.motion.near_end(pos) and phase >= self.motion.reach
                    and now >= self.started + max(self.motion.reach, self.motion.end - JITTER))
        return (self.passed and self.last is not None and self.anchor is not None
                and math.dist(self.last, dest) <= limits.burst
                and math.dist(self.anchor, self.ground) <= limits.max_speed * (now - self.started)
                and (self.goal.reached(tw, pos, self.last) if self.goal else
                     math.dist(pos, dest) <= END_NAV_DIST + ARRIVAL_RADIUS))

    def can_stop(self, player, args, now):
        pos, change = args
        return (self.armed and self.valid(player, now) and self.anchor is not None
                and type(change) in (int, bool) and change == 1
                and type(pos) is list and position(tuple(pos))
                and self.reached(player.session.app.world.tw, pos, player.travel.limits, now)
                and not blocked_segment(player, self.last, self.ground, flight=self if self.path else None)
                and not blocked_segment(player, self.anchor, self.ground))


def _story_transport(world, player):
    """Local transport nodes in a school quest's parallel universe.

    StateNavigating.start_navigate:1566–1609 uses nav_points, not the NPC
    model yaw. In this TW build the school task graphs have every directed
    pair of active transport nodes and use the default node yaw (1.5).
    The archive test verifies that join for the entire eligible population.
    """
    from . import chapter, chapter_rules, p10_scene

    body = player.actor.body
    scene, tw = body.spaceno, world.tw
    info = tw.rows['scene_info'].get(scene, {})
    rows = tw.rows.get(f'spaces.s{scene}.transportation_npc')
    if (not rows or len(rows) < 2 or info.get('space_type') != 10 or info.get('forbid_auto_wagon')
            or not world.app.config.auto_chapter or not player.air.on_land or player.travel.relocation
            or player.travel._last_pose != body.position):
        return
    tasks = p10_scene.root(player, chapter.TASKS)
    tid = tasks.get(chapter.CURRENT)
    item = tasks.get(tid, {})
    number = item.get('No')
    quest = tw.rows['tasks'].get(number, {})
    if (not tid or item.get('state') != chapter.DOING or item.get(chapter.ENTERED)
            or item.get(chapter_rules.DESTINATION) or quest.get('parallel_universes') != scene
            or quest.get('target_space') != scene or body.school not in quest.get('school_no', ())
            or not position(quest.get('target_position'))):
        return
    points = tw.rows.get(f'spaces.s{scene}.navipoint', {})
    active = tuple(row for row in rows.values()
                   if row.get('is_actived') == row.get('is_loaded') == 1
                   and row.get('link_navipoint') and all(n in points for n in row['link_navipoint']))
    origin = min(active, key=lambda r: math.dist(body.position, r['position']), default=None)
    if origin and math.dist(body.position, origin['position']) <= origin['radius'] + ARRIVAL_RADIUS:
        return (tid, number), origin, active


@dataclass(frozen=True, slots=True)
class CoachWarp:
    """Single-use local move between two active NPCs, scoped like a qfly.

    StateNavigating:1581–1590,1991,2053–2067 completes the progress bar
    *before* MainPlayerService:1314–1320 sends the adjacent start/stop.
    Five seconds is a server expiry, not a second progress bar.
    """
    scope: tuple
    origin_coach: object
    anchor: tuple
    started: float
    task: tuple | None = None

    @classmethod
    def begin(cls, world, player, space_id, now):
        from . import coach
        current = scope(player)
        if not current or space_id != world.app.codec.wire(current[1]):
            return None
        anchor = player.actor.body.position
        row = coach.departure(world.tw, current[0], anchor)
        if row and coach.available(world, player):
            return cls(current, row, anchor, now)
        if not row and (trip := _story_transport(world, player)) and coach.available(world, player):
            return cls(current, trip[1], anchor, now, trip[0])

    def valid(self, player, now):
        from . import coach
        world = player.session.app.world
        if not (0 <= now - self.started < 5.0 and player.actor.body.position == self.anchor
                and scope(player) == self.scope and coach.available(world, player)):
            return False
        if self.task:
            trip = _story_transport(world, player)
            return bool(trip and trip[:2] == (self.task, self.origin_coach))
        return coach.departure(world.tw, self.scope[0], self.anchor) == self.origin_coach

    async def finish(self, world, player, args, now):
        from . import coach
        pos, change = args
        # SyncMainPlayer:51,65 defaults change_pos to True (wire ivalue 1).
        if type(change) not in (bool, int) or change != 1 or not self.valid(player, now):
            return
        if self.task:
            if not coach.valid_position(pos):
                return
            target = None
            for row in _story_transport(world, player)[2]:
                if row == self.origin_coach:
                    continue
                stand, yaw = coach.coach_stand_point(dict(row, orientation=DEFAULT_TRANSPORT_YAW))
                if math.dist(pos, stand) <= 1e-4:
                    target = stand, yaw
                    break
        else:
            target = coach.same_map_landing(world.tw, self.scope[0], self.anchor, pos,
                                            origin_coach=self.origin_coach)
        if target:
            # The owner already set physics.position. SyncMainPlayer:23–24
            # applies server poses with sync_server=False, and Physics:1435
            # ignores a nearby echo. This verified stop confirms the transform.
            await world.transform_locked(player, *target, source='navigation_coach')
            player.travel.relocation = None


@dataclass(slots=True)
class ScriptedJump(NavigationFlight):
    """Unarmed local movement. Only a graph event can authorize a qfly."""
    warp: CoachWarp | None = None

    def valid(self, player, now):
        if self.closed:
            return False
        if self.warp:
            return self.warp.valid(player, now)
        from . import p10_scene, p11_battlefield
        session, world = player.session, player.session.app.world
        if (not self.candidates or session.state != 'IN_GAME'
                or session.entity.guid != player.actor.guid
                or session.entity.wire_id != player.actor.entity.wire_id
                or world.players.get(player.actor.guid) is not player
                or player.air.jump_state or player.air.playback
                or p10_scene.root(player, 'attr').get('HP', 0) <= 0):
            return False
        if (getattr(getattr(session.app, 'config', None), 'catalog_items', False)
                and (p10_scene.anchored(player) or p11_battlefield.forbid_move(world, player))):
            return False
        return super().valid(player, now)

    def arm(self, player, data, *, now=None):
        if self.warp:
            self.cancel(player)
            return None
        return super().arm(player, data, now=now)

    def arrived(self, player, args, now):
        return self.can_stop(player, args, now)


@dataclass(slots=True)
class QflyLanding:
    """Receipt for duplicate STOPs and the single buffered terrain sample."""
    scope: tuple
    dest: tuple
    landed: float
    settled: bool = False
    path: Route | None = None

    def duplicate(self, player, pos):
        return (type(pos) is list and position(tuple(pos)) and scope(player) == self.scope
                and math.dist(player.actor.body.position, self.dest) <= ARRIVAL_RADIUS
                and math.dist(pos, self.dest) <= ARRIVAL_RADIUS)

    def settle(self, player, xyz, now):
        # P1118–1124: after STOP the client's first stationary pose was
        # 0.0163 m lower. Never turn that residual into another relocation.
        from .airborne import STABLE_HEIGHT
        if not self.settled:
            self.settled = True
            if (0 <= now - self.landed <= JITTER and scope(player) == self.scope
                    and player.actor.body.position == self.dest
                    and math.dist(xyz[::2], self.dest[::2]) < .001
                    and abs(xyz[1] - self.dest[1]) <= STABLE_HEIGHT):
                return self.dest
        return xyz


@dataclass(slots=True)
class LandingDescent:
    """Local guard for a buffered descent off an authorized qfly landing.

    A ground report alone grants nothing. Only the nearest regular waypoint
    below this landing can constrain a downhill continuation. Physics:259–261
    sets gravity to (0,-10,0); R6 does not contain the rejected coordinates.
    """
    path: Route
    floor: tuple
    run: float
    ready: float
    departed: float | None = None

    @classmethod
    def at_landing(cls, player, path, now):
        from .airborne import FLIGHT_TIMEOUT
        tw = player.session.app.world.tw
        scene, _, _ = path.scope
        rows = tw.rows[f'spaces.s{scene}.navipoint']
        floor = min((v['position'] for v in rows.values()
                     if v.get('No') == 0 and not v.get('is_not_active')
                     and position(v.get('position'))),
                    key=lambda p: math.dist(path.dest, p), default=None)
        run = tw.get('move_speed', 1)['run']
        if (floor and path.dest[1] - floor[1] > player.travel.limits.burst
                and math.dist(path.dest, floor) <= run * FLIGHT_TIMEOUT):
            return cls(path, floor, run, now)
        return None

    def contact(self, player, on_land, now):
        from .airborne import RECOVERY_GRACE
        if self.departed is None:
            if (not 0 <= now - self.ready <= RECOVERY_GRACE
                    or math.dist(self.path.dest, player.actor.body.position) > ARRIVAL_RADIUS):
                return False
            if not on_land:
                self.departed = now
        elif on_land:
            return False
        return True

    def covers(self, player, xyz, now):
        from .airborne import FLIGHT_TIMEOUT, STABLE_HEIGHT
        if self.departed is None or not self.path.valid(player):
            return False
        elapsed = now - self.departed
        if not 0 < elapsed <= FLIGHT_TIMEOUT:
            return False
        dt = min(now - player.travel.updated, elapsed)
        start, end = self.path.dest, self.floor
        old = player.actor.body.position
        # Require a prior descent accepted under ordinary limits. Apply both
        # total and per-packet caps. Never exchange drop for lateral credit.
        if not (dt > 0 and end[1] - ARRIVAL_RADIUS <= xyz[1] < old[1] < start[1] - STABLE_HEIGHT
                and start[1] - xyz[1] <= .5 * GRAVITY * elapsed**2 + ARRIVAL_RADIUS
                and old[1] - xyz[1] <= GRAVITY * dt * (elapsed - .5 * dt) + ARRIVAL_RADIUS
                and math.dist(old[::2], xyz[::2]) <= self.run * dt + ARRIVAL_RADIUS
                and math.dist(start[::2], xyz[::2]) <= self.run * elapsed + ARRIVAL_RADIUS):
            return False
        a, b = start[::2], end[::2]
        return (math.dist(xyz[::2], b) <= math.dist(old[::2], b)
                and all(_projection(a, b, p)[2] <= END_NAV_DIST for p in (old[::2], xyz[::2])))


async def local_locked(world, player, start, args, now, *, flight=None):
    air = player.air
    jump = navigation(player)
    if start:
        if jump:
            jump.cancel(player)
        if flight:
            player.roof = flight
            flight.goal.trace(player, 'start')
        else:
            candidates = routes(player, scripted=True, now=now) if not air.active else ()
            if candidates and args[0] == world.app.codec.wire(candidates[0].scope[1]):
                air.scripted = ScriptedJump(candidates, now)
            elif not candidates and not air.active:
                warp = CoachWarp.begin(world, player, args[0], now)
                if warp:
                    air.scripted = ScriptedJump((), now, warp=warp)
        return
    if not jump:
        return
    if (air.qfly_landing and air.qfly_landing.duplicate(player, args[0])
            and (not jump.path or jump.path.dest != air.qfly_landing.dest)):
        return
    if isinstance(jump, ScriptedJump) and jump.warp:
        jump.cancel(player)
        return await jump.warp.finish(world, player, args, now)
    if jump.guide:
        # StateGuiderJump:59–62 sets _can_use_skill only for choice 4.
        # STOP never promotes its position, only a checked pose can start a skill.
        if (jump.passed and jump.valid(player, now) and jump.guide.choice == 4
                and jump.guide.skill_ready(player)
                and type(args[1]) in (int, bool) and args[1] == 1
                and type(args[0]) is list and position(tuple(args[0]))
                and (math.dist(args[0], jump.last) <= ARRIVAL_RADIUS
                     or jump.motion.interrupted_at(args[0]))):
            player.travel.guide_stop = jump, now
        jump.cancel(player)
        return
    accepted = jump.can_stop(player, args, now)
    jump.cancel(player)
    if not accepted:
        if jump.goal:
            jump.goal.trace(player, 'invalid_end', elapsed_ms=round((now - jump.start) * 1000),
                            candidate=args[0] if type(args[0]) is list and position(tuple(args[0])) else None,
                            last=jump.last)
        elif jump.announced:
            player.session.log('protocol', event='navigation_rejected', stage='stop',
                               elapsed_ms=round((now-jump.start)*1000), passed=jump.passed,
                               position=args[0] if type(args[0]) is list and position(tuple(args[0])) else None,
                               nav=jump.nav, choice=jump.path.edge.choice or 0, last=jump.last,
                               jump_state=air.jump_state, on_land=air.on_land)
        return
    source = 'chapter_navigation' if jump.goal else 'navigation_flight'
    await world.transform_locked(player, jump.ground, player.actor.body.yaw, source=source)
    # The verified stop confirms this transform, never a later trap warp.
    player.travel.relocation = None
    air.on_land = True
    if jump.goal:
        await jump.goal.complete(world, player)
    else:
        air.qfly_landing = QflyLanding(jump.path.scope, jump.ground, now,
                                        settled=not jump.motion, path=None if jump.same_node else jump.path)
        air.descent = LandingDescent.at_landing(player, jump.path, now)
        inst = world.dungeons.instance_for_player(player) if world.dungeons else None
        if inst and inst.flow:
            await inst.flow.check_position_locked(world, inst, player, now)
