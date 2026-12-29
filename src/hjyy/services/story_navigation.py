"""Owner-local qfly samples never become a saved or published airborne pose."""
from dataclasses import dataclass
import math
import time

from hjyy.sync.schema import View
from . import chapter, chapter_rules as rules, xianyu_roof
from .movement import ARRIVAL_RADIUS, Motion, MoveError, blocked_segment
from .tables import position
from .tw_data import generation_index
from .visits import ARRIVAL_TIMEOUT


START, STOP = 'start_local_move', 'stop_local_move'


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
    edge: xianyu_roof.Edge | None = None
    scope: tuple | None = None

    @property
    def nav(self):
        return self.edge.nav if self.edge else None

    @property
    def deadline(self):
        # Wave 9 P2934–2995. guide_finish can clear the cursor before
        # stop_local_move. A verified pause adds only one timeout.
        return self.started + ARRIVAL_TIMEOUT * (2 if self.guided_jump else 1)

    def arm(self, player, data):
        # Chapter flights retain their task-specific ground and rollback rules.
        # Apply the same immutable animation check to the observer event only.
        world = player.session.app.world
        if (self.announced or not self.edge or not _valid(world, player, time.monotonic())
                or math.dist(player.actor.body.position, self.source) > player.travel.limits.burst):
            return None
        _, payload = xianyu_roof.match_event(player, data, (self.edge,))
        self.announced = payload is not None
        return payload

    def starts_at(self, actor, xyz, limits):
        """The first qfly sample may already be climbing from the accepted pose."""
        origin = actor.body.position
        # Compare progress to the same float32 position the client received.
        wire = actor.transform().pos
        start, first, end = (wire.x, wire.z), xyz[::2], self.air_end[::2]
        # A sloping takeoff can be partway along the segment. Starting
        # before the edge (P6389–6399) requires a verified JumpDes.
        near, _ = xianyu_roof.corridor(self.source, self.air_end, origin, self.radius)
        near |= math.dist(first, self.source[::2]) <= self.radius
        if self.announced:
            near |= math.dist(start, self.source[::2]) <= xianyu_roof.START_NAV_DIST + self.radius
        return (near and math.dist(origin, self.source) <= limits.burst
                and abs(origin[1] - self.source[1]) <= self.radius
                and xyz[1] >= self.source[1] - self.radius
                and math.dist(start, first) <= self.radius
                and math.dist(first, end) <= math.dist(start, end))

    def contains(self, xyz):
        """Horizontal corridor from the observed takeoff to the fixed nav point."""
        inside, interior = xianyu_roof.corridor(self.anchor, self.air_end, xyz, self.radius)
        if not inside:
            return False
        self.passed |= interior
        return True

    def arrived(self, tw, pos, limits, now):
        # A flight cue may occur before the deck height has settled.
        bottom, top = sorted((self.air_end[1], self.ground[1]))
        y = min(top, max(bottom, pos[1]))
        row = tw.get('tasks', self.number)
        trap_pos = pos
        if 'target_trap' in row and pos[1] < self.ground[1] and self.last is not None:
            # TW Android may report terrain below trap 19. Both samples must
            # reach its footprint, and the 3-D navigation tolerance still applies.
            trap_pos = (pos[0], self.ground[1], pos[2])
            if not chapter._inside(tw, row, (self.last[0], self.ground[1], self.last[2])):
                return False
        return (self.passed and self.last is not None
                and row['target_position'] == self.ground
                and ('target_trap' not in row or chapter._inside(tw, row, trap_pos))
                and math.dist(self.last, self.air_end) <= limits.burst
                and math.dist(self.anchor, self.ground) <= (now - self.started) * limits.max_speed
                and math.dist(pos, (self.ground[0], y, self.ground[2])) <= self.radius)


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


def _valid(world, player, now):
    flight = player.roof
    return (flight.started <= now <= flight.deadline
            and (flight.scope is None or flight.scope == xianyu_roof.scope(player))
            and (flight.anchor is None or flight.anchor == player.actor.body.position)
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
        if guide and guide.epoch == flight.epoch and guide.active:
            section, step_id = guide.active
            step = world.tw.rows['guider_task'].get(step_id, {})
            flight.guided_jump = (step.get('period') == section and step.get('special') == 'jump'
                                  and step.get('related_task_id') == flight.number
                                  and step.get('is_stop') == 1 and step.get('special_list') == flight.air_end)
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
            or retry.scope != xianyu_roof.scope(player)
            or blocked_segment(player, retry.anchor, retry.source)
            or _current(world, player) != (retry.task, retry.number, retry.epoch)
            or player.actor.body.position != retry.anchor
            or math.dist(xyz, retry.ground) > retry.radius
            or not chapter._inside(world.tw, world.tw.get('tasks', retry.number), xyz)):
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
        if player.air.mode(player, now) in (Motion.CUTSCENE, Motion.FREE_JUMP):
            return
        if name == START:
            player.roof = player.roof_retry = player.air.scripted = None
            key = _current(world, player)
            if not key:
                return await xianyu_roof.local_locked(world, player, True, args, now)
            scope = xianyu_roof.scope(player)
            space_id, = args
            number = key[1]
            if not scope or (space_id != session.app.codec.wire(scope[1])
                             and not (type(space_id) is int and space_id == 0
                                      and session.app.space.matches(player))):
                _trace(player, number, 'wrong_space')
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
            player.roof = flight
            _trace(player, number, 'start')
            return
        flight = player.roof
        if not flight:
            jump = player.air.scripted
            await xianyu_roof.local_locked(world, player, False, args, now)
            # A verified stop_local_move already confirms the qfly endpoint.
            # A subsequent trap warp to a different anchor still needs a pose.
            if (jump and jump.path and player.travel.relocation
                    and player.travel.relocation.anchor == jump.path.dest):
                player.travel.relocation = None
            return
        pos, change = args
        valid_pos = type(pos) is list and position(tuple(pos))
        if (type(change) not in (int, bool) or change != 1 or not valid_pos
                or not _valid(world, player, now)
                or blocked_segment(player, body.position, flight.ground)
                or not flight.arrived(world.tw, pos, player.travel.limits, now)):
            _trace(player, flight.number, 'invalid_end', elapsed_ms=round((now - flight.started) * 1000),
                   candidate=pos if valid_pos else None, last=flight.last)
            player.roof = None
            return
        player.roof = None
        await world.transform_locked(player, flight.ground, body.yaw, source='chapter_navigation')
        player.travel.relocation = None
        player.air.on_land = True
        if flight.ground != flight.air_end:
            player.travel.deck_end = flight, now
        await chapter.check_trap_locked(world, player)
