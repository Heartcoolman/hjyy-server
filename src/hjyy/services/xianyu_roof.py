"""TW 63.1.1.79 Xianyu roofs and Wanjie entrance. See docs/tw_mobility.md."""
from collections.abc import Mapping
from dataclasses import dataclass
import math
import time

from .movement import ARRIVAL_RADIUS, MoveError
from .tables import position
from .world_traps import inside

WANJIE = (2050, 2060, 2070)
SCENES = (2040, 2041, *WANJIE)


def _flow(player):
    if (player.actor.body.spaceno not in SCENES or not player.travel or player.pending
            or player.combat.dead or player.combat.forbid_move):
        return None
    session = player.session
    inst = session.app.world.dungeons.instance_for_player(player)
    if (not inst or not inst.flow or inst.flow.ended or not player.space_id
            or session.entity.wire_id not in inst.members_in_space):
        return None
    return inst.flow


@dataclass(frozen=True, slots=True)
class Route:
    epoch: int
    space_id: bytes
    nav: int
    origin: tuple
    dest: tuple
    trap: Mapping
    choice: int

    @property
    def radius(self):
        return self.trap['radius']

    def crossed_first(self, pos):
        return self.nav == 50 and inside(self.trap, pos)

    def valid(self, player):
        if player.view.epoch != self.epoch or player.space_id != self.space_id:
            return False
        flow = _flow(player)
        if self.nav == 223:
            return bool(flow and flow.quest == 1 and 1 in flow.created_traps
                        and 1 not in flow.triggered_traps and 1 not in flow.deleted_traps)
        return bool(flow and (flow.quest == 34 or (flow.quest == 32 and self.nav == 50)))

    def near(self, pos, extra=0.):
        return (abs(pos[1] - self.dest[1]) <= self.radius
                and (inside(self.trap, pos)
                     or math.dist(pos[::2], self.dest[::2]) <= self.radius + extra))


def route(player, *, relaunch=False, scripted=False):
    """The first roof remains accessible to a teammate after trap 1 fires."""
    flow = _flow(player)
    if not flow:
        return None
    origin = player.actor.body.position
    if player.actor.body.spaceno in WANJIE:
        # spaces.s{2050,2060,2070}.quest[1].trap_id=(1,); navipoint[223]
        # lands exactly on that trap. Never extend manual jump permissions.
        if not scripted or flow.quest != 1:
            return None
        row, trap = flow.navipoints.get(223), flow.traps.get(1)
        if (not row or not trap or flow.quests[1].get('trap_id') != (1,)
                or row.get('No') != 2 or row.get('qinggong_coordinate') != trap['position']
                or math.dist(origin, row['position']) > trap['radius']):
            return None
        path = Route(player.view.epoch, player.space_id, 223, origin, trap['position'],
                     trap, row['qinggong_choice'])
        return path if path.valid(player) else None
    if flow.quest not in (32, 34):
        return None
    for nav, quest, trap in ((50, 32, 1), (51, 34, 20)):
        if nav == 51 and flow.quest != 34:
            continue
        row = flow.navipoints[nav]
        dest = row['qinggong_coordinate']
        target = flow.quests[quest]['corresponding_quest_navipoint']
        if (row['No'] != 2 or flow.navipoints[target]['position'] != dest
                or not inside(flow.traps[trap], dest)):
            continue
        radius = flow.traps[trap]['radius']
        # R6 protocol:16509 is 2.148 m from nav 50, 102 ms before
        # start_local_move; the first airborne sample is already inside.
        extra = ARRIVAL_RADIUS if scripted and nav == 50 else 0.
        # A paid second jump may follow movement along the pitched first roof.
        if relaunch and nav == 51:
            extra = player.travel.limits.burst
        if math.dist(origin, row['position']) <= radius + extra:
            return Route(player.view.epoch, player.space_id, nav, origin, dest,
                         flow.traps[trap], row['qinggong_choice'])
    return None


@dataclass(slots=True)
class ScriptedJump:
    """A qfly is observed locally. Only a verified table endpoint can be applied."""
    path: Route
    start: float
    armed: bool = False
    passed: bool = False
    last: tuple | None = None

    def valid(self, player, now):
        from .airborne import FLIGHT_TIMEOUT
        timeout = FLIGHT_TIMEOUT
        # R6 protocol:17763, Wanjie sends stop_local_move after 5.608 s.
        # Bound the longer animation by one extra route traversal at max speed.
        if self.path.nav == 223 and player.travel:
            timeout += math.dist(self.path.origin, self.path.dest) / player.travel.limits.max_speed
        return (0 <= now - self.start < timeout and not player.air.active
                and self.path.origin == player.actor.body.position and self.path.valid(player))

    def arm(self, player, data):
        # StateNavigating.__fly_anim:1389. Rebuild all four fields from the
        # current avatar and route, never pass a user-provided graph to a peer.
        if (self.armed or not self.valid(player, time.monotonic())
                or set(data) != {'graph', 'flag', 'anim_name', 'dest'}):
            return None
        body = player.actor.body
        tw = player.session.app.world.tw
        school = tw.get('school_show', body.school)
        models = dict(zip(school['bodytype'], school['model_id_2'], strict=True))
        graph = tw.rows['model'].get(models.get(body.body_type), {}).get('navigation_fly_graph')
        flag = self.path.choice
        dest = data['dest']
        if (not graph or data['graph'] != graph.encode() or data['anim_name'] != b'qfly'
                or type(data['flag']) is not int or data['flag'] != flag
                or type(dest) is not list or not position(tuple(dest))
                or math.dist(dest, self.path.dest) > ARRIVAL_RADIUS):
            return None
        self.armed = True
        return dict(graph=graph, anim_name='qfly', flag=flag, dest=list(self.path.dest))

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
        origin, dest, radius = self.path.origin, self.path.dest, self.path.radius
        a, b = origin[::2], dest[::2]
        horizontal = math.dist(a, b)
        along = sum((p - x) * (y - x) for p, x, y in zip(xyz[::2], a, b)) / horizontal
        t = min(1., max(0., along / horizontal))
        nearest = tuple(x + t * (y - x) for x, y in zip(a, b))
        if (math.dist(xyz[::2], nearest) > radius or xyz[1] < origin[1] - radius
                or math.dist(xyz, origin) > limits.burst + limits.max_speed * (now - self.start)):
            raise MoveError('invalid_roof_route')
        self.passed |= radius < along < horizontal - radius and xyz[1] > origin[1]
        self.last = xyz
        return True

    def arrived(self, player, args, now):
        pos, change = args
        path, limits = self.path, player.travel.limits
        return (self.valid(player, now) and self.armed and self.passed
                and type(change) in (int, bool) and change == 1
                and type(pos) is list and position(tuple(pos))
                and math.dist(pos, path.dest) <= path.radius
                and self.last[1] >= path.dest[1] - path.radius
                and math.dist(self.last[::2], path.dest[::2]) <= limits.burst
                and math.dist(path.origin, path.dest) <= limits.max_speed * (now - self.start))


async def local_locked(world, player, start, args, now):
    air = player.air
    jump, air.scripted = air.scripted, None
    if start:
        path = route(player, scripted=True)
        if path and not air.active and args[0] == world.app.codec.wire(path.space_id):
            air.scripted = ScriptedJump(path, now)
    elif jump and jump.arrived(player, args, now):
        await world.transform_locked(player, jump.path.dest, player.actor.body.yaw,
                                     source='wanjie_wall' if jump.path.nav == 223 else 'xianyu_roof')
