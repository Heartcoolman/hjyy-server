"""TW local navigation flights. Paths come from the current scene's navipoint.

TaskNavigate:172–182 reads both endpoints. StateNavigating:1566–1609
can follow the corresponding nav_diagram edge in either direction. No
quest or trap grants a flight, and no client position is a destination.
"""
from dataclasses import dataclass
import math
import time

from .movement import ARRIVAL_RADIUS, MoveError, blocked_segment
from .tables import position
from .tw_data import generation_index

# hexm/client/consts/nav_consts.py:22,25. Use these as server tolerances
# with the existing movement jitter allowance, not as teleport radii.
START_NAV_DIST = 2.0
END_NAV_DIST = 1.5
GRAVITY = 10.0  # Physics.init_gravity:260, downward along Y.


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
        result = []
        for serial, row in tw.rows.get(f'spaces.s{scene}.navipoint', {}).items():
            if row.get('No') != 2 or row.get('serial_id') != serial:
                continue
            a, b = row.get('position'), row.get('qinggong_coordinate')
            choice = row.get('qinggong_choice')
            if (not position(a) or not position(b) or a == b
                    or choice is not None and type(choice) is not int):
                continue
            result.extend((Edge(serial, a, b, choice), Edge(serial, b, a, choice)))
        return tuple(result)

    return generation_index(tw, 'navigation_flights', scene, build)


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

    @property
    def dest(self):
        return self.edge.dest

    def valid(self, player):
        return scope(player) == self.scope

    def near(self, pos, extra=0.):
        return (abs(pos[1] - self.dest[1]) <= START_NAV_DIST + ARRIVAL_RADIUS
                and self.over_endpoint(pos, extra))

    def over_endpoint(self, pos, extra=0.):
        # Paid motion already passed Travel.check. Include the same position
        # jitter used at takeoff. This cannot authorize a scripted teleport.
        return math.dist(pos[::2], self.dest[::2]) <= START_NAV_DIST + END_NAV_DIST + ARRIVAL_RADIUS + extra


def routes(player, *, scripted=False):
    """Collect *all* nearby edges. A shared takeoff can have several exits."""
    current = scope(player)
    if not current:
        return ()
    origin = player.actor.body.position
    # The last verified samples before start_local_move were 2.148 m and
    # 2.057 m from the R6 takeoffs. A paid jump may start farther down a
    # slope, but only uses this lookup to verify terrain after normal motion.
    radius = START_NAV_DIST + (ARRIVAL_RADIUS if scripted else player.travel.limits.burst)
    return tuple(Route(current, origin, edge)
                 for edge in edges(player.session.app.world.tw, current[0])
                 if math.dist(origin, edge.start) <= radius and origin != edge.dest)


def match_event(player, data, choices):
    """StateNavigating.__fly_anim:1409–1436. Rebuild all four observer fields."""
    if type(data) is not dict or set(data) != {'graph', 'flag', 'anim_name', 'dest'}:
        return None, None
    body, tw = player.actor.body, player.session.app.world.tw
    school = tw.get('school_show', body.school)
    models = dict(zip(school['bodytype'], school['model_id_2'], strict=True))
    graph = tw.rows['model'].get(models.get(body.body_type), {}).get('navigation_fly_graph')
    dest, flag = data['dest'], data['flag']
    if (not graph or data['graph'] != graph.encode() or data['anim_name'] != b'qfly'
            or type(dest) is not list or not position(tuple(dest))):
        return None, None
    # _use_fly_navigate:1643–44 maps an absent flag to 0. Some nav_diagram
    # entries use the empty string for that same missing choice.
    matches = (edge for edge in choices
               if (type(flag) is int and flag == (edge.choice or 0)
                   or flag == b'' and edge.choice is None)
               and math.dist(dest, edge.dest) <= ARRIVAL_RADIUS)
    edge = min(matches, key=lambda e: math.dist(dest, e.dest), default=None)
    if not edge:
        return None, None
    return edge, dict(graph=graph, anim_name='qfly', flag=edge.choice or 0, dest=list(edge.dest))


@dataclass(slots=True)
class ScriptedJump:
    """Observe a bounded animation privately, then commit its table endpoint."""
    candidates: tuple[Route, ...]
    start: float
    path: Route | None = None
    passed: bool = False
    last: tuple | None = None

    @property
    def armed(self):
        return self.path is not None

    def valid(self, player, now):
        from .airborne import FLIGHT_TIMEOUT
        path = self.path or self.candidates[0]
        if (player.air.active or player.actor.body.position != path.origin
                or not path.valid(player)):
            return False
        # StateNavigating._fly_end:1452 can trail the last pose. Allow the
        # descent time separately for downhill edges (P9808–9850, 5.511 s).
        # This only extends observation, never the endpoint or speed limits.
        timeout = FLIGHT_TIMEOUT
        if self.armed:
            run = player.session.app.world.tw.get('move_speed', 1)['run']
            limits = player.travel.limits
            drop = max(0., path.origin[1] - path.dest[1])
            timeout = max(timeout, math.dist(path.origin, path.dest) / run + math.sqrt(2 * drop / GRAVITY)
                          + limits.burst / limits.max_speed)
        return 0 <= now - self.start < timeout

    @property
    def nav(self):
        if self.path:
            return self.path.edge.nav
        return self.candidates[0].edge.nav if len(self.candidates) == 1 else None

    def arm(self, player, data):
        if self.armed or not self.valid(player, time.monotonic()):
            return None
        edge, payload = match_event(player, data, (r.edge for r in self.candidates))
        if edge:
            self.path = next(r for r in self.candidates if r.edge is edge)
        return payload

    def sample(self, player, xyz, yaw, speed, now):
        if not self.armed or not self.valid(player, now):
            player.air.scripted = None
            return False
        if player.air.on_land and not self.passed:
            return False
        limits = player.travel.limits
        limits.destination(xyz, yaw)
        if not 0 <= speed <= limits.max_speed:
            raise MoveError('speed_range')
        origin, dest = self.path.origin, self.path.dest
        inside, interior = corridor(origin, dest, xyz, START_NAV_DIST + ARRIVAL_RADIUS)
        if (not inside
                or xyz[1] < min(origin[1], dest[1]) - END_NAV_DIST
                or math.dist(xyz, origin) > limits.burst + limits.max_speed * (now - self.start)):
            raise MoveError('invalid_navigation_route')
        # A downhill edge can descend immediately. Require genuine interior
        # motion, including on short edges whose endpoint radii overlap.
        self.passed |= interior
        self.last = xyz
        return True

    def arrived(self, player, args, now):
        pos, change = args
        path, limits = self.path, player.travel.limits
        return (self.armed and self.passed and self.valid(player, now)
                and type(change) in (int, bool) and change == 1
                and type(pos) is list and position(tuple(pos))
                and math.dist(pos, path.dest) <= END_NAV_DIST + ARRIVAL_RADIUS
                and math.dist(self.last, path.dest) <= limits.burst
                and not blocked_segment(player, path.origin, path.dest)
                and math.dist(path.origin, path.dest) <= limits.max_speed * (now - self.start))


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


async def local_locked(world, player, start, args, now):
    air = player.air
    jump, air.scripted = air.scripted, None
    if start:
        candidates = routes(player, scripted=True) if not air.active else ()
        if candidates and args[0] == world.app.codec.wire(candidates[0].scope[1]):
            air.scripted = ScriptedJump(candidates, now)
    elif jump and jump.arrived(player, args, now):
        await world.transform_locked(player, jump.path.dest, player.actor.body.yaw,
                                     source='navigation_flight')
        air.on_land = True
        air.descent = LandingDescent.at_landing(player, jump.path, now)
        # This transform is itself the accepted landing. Do not depend on
        # an extra ground packet before the next leg starts.
        inst = world.dungeons.instance_for_player(player) if world.dungeons else None
        if inst and inst.flow:
            await inst.flow.check_position_locked(world, inst, player, now)
