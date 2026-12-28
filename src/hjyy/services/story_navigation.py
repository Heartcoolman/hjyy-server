"""Owner-local qfly samples never become a saved or published airborne pose."""
from dataclasses import dataclass
import math
import time

from hjyy.sync.schema import View
from . import chapter, chapter_rules as rules, xianyu_roof
from .movement import ARRIVAL_RADIUS, MoveError
from .tables import position
from .visits import ARRIVAL_TIMEOUT


# TaskNavigate.__get_pos / __get_fly_tag:172–181, spaces.s74.navipoint (No=2).
# These are the only verified task/route pairs. 31 ends above the ship deck.
ROUTES = {50605: 22, 50606: 48, 50608: 31}
START, STOP = 'start_local_move', 'stop_local_move'


@dataclass(slots=True)
class Flight:
    task: str
    number: int
    epoch: int
    started: float
    source: tuple
    air_end: tuple
    ground: tuple
    radius: float
    anchor: tuple | None = None
    last: tuple | None = None
    passed: bool = False
    announced: bool = False
    guided_jump: bool = False

    @property
    def nav(self):
        return ROUTES[self.number]

    def arm(self, player, data):
        # Chapter flights retain their task-specific ground and rollback rules.
        # Apply the same immutable animation check to the observer event only.
        world = player.session.app.world
        if (self.announced or not _valid(world, player, time.monotonic())
                or math.dist(player.actor.body.position, self.source) > player.travel.limits.burst):
            return None
        choices = (e for e in xianyu_roof.edges(world.tw, player.actor.body.spaceno)
                   if e.nav == self.nav and e.dest == self.air_end)
        _, payload = xianyu_roof.match_event(player, data, choices)
        self.announced = payload is not None
        return payload

    def starts_at(self, actor, xyz, limits):
        """The first qfly sample may already be climbing from the accepted pose."""
        origin = actor.body.position
        # Compare progress to the same float32 position the client received.
        wire = actor.transform().pos
        start, first, end = (wire.x, wire.z), xyz[::2], self.air_end[::2]
        # 50606 may start on the roof slope, already along the route.
        # Keep the takeoff inside the lateral corridor of navipoint 48.
        near = math.dist(first, self.source[::2]) <= self.radius
        if self.number == 50608 and self.announced:
            # Pure Android P6389–6399 starts qfly before reaching point
            # 31. Require its verified graph, choice and destination, plus
            # the ordinary first-step and forward-progress checks below.
            near |= math.dist(start, self.source[::2]) <= xianyu_roof.START_NAV_DIST + self.radius
        if self.number == 50606:
            a, b = self.source[::2]
            dx, dz = end[0] - a, end[1] - b
            sx, sz = start[0] - a, start[1] - b
            near |= (math.hypot(sx, sz) <= self.radius
                     or sx * dx + sz * dz > 0
                     and abs(sx * dz - sz * dx) <= self.radius * math.hypot(dx, dz))
        return (near and math.dist(origin, self.source) <= limits.burst
                and abs(origin[1] - self.source[1]) <= self.radius
                and xyz[1] >= self.source[1] - self.radius
                and math.dist(start, first) <= self.radius
                and math.dist(first, end) <= math.dist(start, end))

    def contains(self, xyz):
        """Horizontal corridor from the observed takeoff to the fixed nav point."""
        start, end, sample = self.anchor[::2], self.air_end[::2], xyz[::2]
        length = math.dist(start, end)
        along = sum((p - a) * (b - a) for p, a, b in zip(sample, start, end)) / length
        u = min(1., max(0., along / length))
        nearest = tuple(a + u * (b - a) for a, b in zip(start, end))
        if math.dist(sample, nearest) > self.radius:
            return False
        if self.radius < along < length - self.radius:
            self.passed = True
        return True

    def arrived(self, tw, pos, limits, now):
        # A flight cue may occur before the deck height has settled.
        bottom, top = sorted((self.air_end[1], self.ground[1]))
        y = min(top, max(bottom, pos[1]))
        row = tw.get('tasks', self.number)
        trap_pos = pos
        if self.number == 50606 and pos[1] < self.ground[1] and self.last is not None:
            # TW Android may report terrain below trap 19. Both samples must
            # reach its footprint, and the 3-D navigation tolerance still applies.
            trap_pos = (pos[0], self.ground[1], pos[2])
            if not chapter._inside(tw, row, (self.last[0], self.ground[1], self.last[2])):
                return False
        return (self.passed and self.last is not None
                and row['target_position'] == self.ground
                and ('target_trap' not in row or chapter._inside(tw, row, trap_pos))
                and math.dist(self.last[::2], self.ground[::2]) <= limits.burst
                and math.dist(self.anchor, self.ground) <= (now - self.started) * limits.max_speed
                and math.dist(pos, (self.ground[0], y, self.ground[2])) <= self.radius)


def _current(world, player):
    body, props = player.actor.body, player.actor.properties
    if (not world.app.config.auto_chapter or body.spaceno != rules.SHIP
            or not player.travel or player.pending or player.air.active or player.combat.forbid_move):
        return None
    tasks = props.snapshot_root(chapter.TASKS, View.OWNER)
    tid = tasks.get(chapter.CURRENT)
    item = tasks.get(tid, {})
    number = item.get('No')
    if (number not in ROUTES or item.get('state') != chapter.DOING
            or item.get(chapter.ENTERED) or item.get(rules.DESTINATION)
            or props.snapshot_root('attr', View.OWNER)['HP'] <= 0):
        return None
    row = world.tw.get('tasks', number)
    finished = props.snapshot_root(chapter.FINISHED, View.OWNER)
    if row['target_space'] == rules.SHIP and all(finished.get(n) for n in row['pre_task']):
        return tid, number, player.view.epoch


def _trace(player, number, action, **fields):
    player.session.log('protocol', event='chapter_navigation', action=action,
                       template=number, **fields)


def deck_catchup(player, xyz, elapsed):
    """One delayed ground sample, never a flight or a new speed budget.

    TW 63.1.1.79 server-only draft. Pure P6238–6251: the accepted part
    of 605 stops at z=73.861. P6362: after 50607/15258 the first ground
    report continues on that heading to z=79.032, still within 605's
    reach from z=68.256. Rejecting it strands the player before nav 31.
    """
    world = player.session.app.world
    epoch, tid, origin, yaw = player.travel.banquet_dash
    if (player.view.epoch != epoch or player.combat.last_ended != (epoch, 605, 605, tid)
            or player.roof or not player.air.on_land):
        return False
    key = _current(world, player)
    if not key or key[1] != 50608:
        return False
    player.travel.banquet_dash = None
    row = world.tw.get('skill', '605_1')
    old = player.actor.body.position
    dx, dy, dz = (b - a for a, b in zip(origin, xyz))
    sx, sz = math.sin(yaw), math.cos(yaw)
    ox, oz = old[0] - origin[0], old[2] - origin[2]
    prior = ox * sx + oz * sz
    return (player.actor.body.school == row['school'] and row.get('attack_move_control') == 1
            and 0 < prior < dx * sx + dz * sz <= row['attack_distance_horizontal']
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


def _valid(world, player, now):
    flight = player.roof
    # TW 63.1.1.79 server-only draft. Wave 9 pure P2934–2995:
    # the forced pauses last past 25 s and guide_finish clears the cursor
    # before stop_local_move. Allow one extra timeout on this flight only.
    # Never move started, reset the distance budget or waive trap 19.
    timeout = ARRIVAL_TIMEOUT * (2 if flight.guided_jump else 1)
    return (0 <= now - flight.started <= timeout
            and _current(world, player) == (flight.task, flight.number, flight.epoch))


def sample_locked(world, player, xyz, yaw, speed, now):
    """Suppress only an eligible local animation, never grant movement credit."""
    flight, travel = player.roof, player.travel
    if not _valid(world, player, now):
        player.roof = None
        return False
    if flight.anchor is None:
        if player.air.on_land:
            return False
        # StateNavigating.__fly_anim:1389 starts local move before the animation.
        # Do not use an already airborne sample as ground or grant it for free.
        if not flight.starts_at(player.actor, xyz, travel.limits):
            _trace(player, flight.number, 'wrong_origin', candidate=xyz)
            player.roof = None
            return False
        origin = player.actor.body.position
        travel.check(origin, xyz, yaw, speed, now)
        flight.anchor, flight.last = origin, xyz
        flight.started = now
        # Guider.pre_exec_task:727, guider_section[12], guider_task[19..23]
        # set is_stop during the manual jump. Step 19 names nav 48's endpoint.
        guide = getattr(player, 'guide_progress', None)
        if (flight.number == 50606 and guide and guide.epoch == flight.epoch
                and guide.active == (12, 19)):
            step = world.tw.get('guider_task', 19)
            flight.guided_jump = (step['related_task_id'] == flight.number and step['is_stop'] == 1
                                  and step['special_list'] == flight.air_end)
        _trace(player, flight.number, 'takeoff')
        return True
    limits = travel.limits
    limits.destination(xyz, yaw)
    if not 0 <= speed <= limits.max_speed:
        raise MoveError('speed_range')
    # No verified per-frame animation velocity. Only observe, never publish,
    # and require progression within the ordinary elapsed distance envelope.
    if (math.dist(flight.anchor, xyz) > limits.burst + limits.max_speed * (now - flight.started)
            or not flight.contains(xyz)):
        _trace(player, flight.number, 'off_route', candidate=xyz)
        player.roof = None
        return False
    flight.last = xyz
    return True


async def recover_roof_locked(world, player, xyz, now):
    """Reject an instantaneous 50606 landing, returning only to the previous roof."""
    retry, player.roof_retry = player.roof_retry, None
    if (not retry or not 0 <= now - retry.started <= ARRIVAL_TIMEOUT
            or _current(world, player) != (retry.task, 50606, retry.epoch)
            or player.actor.body.position != retry.anchor
            or math.dist(xyz, retry.ground) > retry.radius
            or not chapter._inside(world.tw, world.tw.get('tasks', 50606), xyz)):
        return False
    await world.transform_locked(player, retry.source, player.actor.body.yaw,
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
        if name == START:
            player.roof = player.roof_retry = player.air.scripted = None
            key = _current(world, player)
            if not key:
                return await xianyu_roof.local_locked(world, player, True, args, now)
            space_id, = args
            number = key[1]
            expected = session.app.codec.wire(world.visits.instances[rules.SHIP])
            if space_id != expected and not (type(space_id) is int and space_id == 0):
                _trace(player, number, 'wrong_space')
                return
            point = world.tw.get('spaces.s74.navipoint', ROUTES[number])
            ground = world.tw.get('tasks', number)['target_position']
            source, dest = point['position'], point['qinggong_coordinate']
            radius = world.tw.get('npc_navigate', 1)['find_npc_radius']
            # TW phone: qfly can start directly at the just-completed deck
            # objective. The animation still needs the full route and trap.
            if number == 50605:
                deck = world.tw.get('tasks', 50604)['target_position']
                if math.dist(body.position, deck) <= radius:
                    source = deck
            if (point['No'] != 2 or point['serial_id'] != ROUTES[number]
                    or dest[::2] != ground[::2]):
                _trace(player, number, 'invalid_route')
                return
            if math.dist(body.position, source) > player.travel.limits.burst:
                # The phone can rejoin below the route after a rejected flight.
                # Remember this attempt only; the start signal cannot move anyone.
                if (number == 50606 and source == world.tw.get('tasks', 50605)['target_position']
                        and body.position[1] < min(source[1], ground[1])
                        and all(min(a, b) < v < max(a, b) for a, b, v in
                                zip(source[::2], ground[::2], body.position[::2]))):
                    player.roof_retry = Flight(*key, now, source, dest, ground, radius,
                                               anchor=body.position)
                _trace(player, number, 'outside_start')
                if not player.roof_retry:
                    # Another real navigation point on the same map cannot
                    # complete this objective, but may start its own qfly.
                    return await xianyu_roof.local_locked(world, player, True, args, now)
                return
            player.roof = Flight(*key, now, source, dest, ground, radius)
            _trace(player, number, 'start')
            return
        flight = player.roof
        if not flight:
            return await xianyu_roof.local_locked(world, player, False, args, now)
        pos, change = args
        valid_pos = type(pos) is list and position(tuple(pos))
        if (type(change) not in (int, bool) or change != 1 or not valid_pos
                or not _valid(world, player, now)
                or not flight.arrived(world.tw, pos, player.travel.limits, now)):
            _trace(player, flight.number, 'invalid_end', elapsed_ms=round((now - flight.started) * 1000),
                   candidate=pos if valid_pos else None, last=flight.last)
            player.roof = None
            return
        player.roof = None
        await world.transform_locked(player, flight.ground, body.yaw, source='chapter_navigation')
        if flight.number == 50608:
            player.travel.deck_end = flight, now
        await chapter.check_trap_locked(world, player)
