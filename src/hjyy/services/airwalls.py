"""TW HD dynamic_airwall. Server-only draft, no client or archive I/O on startup."""
from dataclasses import dataclass
from functools import cache, lru_cache
from hashlib import sha256
import json
import math
from types import MappingProxyType

from hjyy.config import ROOT


FILE = ROOT / 'data/tw_dynamic_airwalls.json'
DIGEST = 'bf15d104d9f8d9b4920531c51043f470ee02c86b1b60ed5b6ad013781a11fab0'
EMPTY = MappingProxyType({})


@cache
def _index():
    from .tables import BUILD, TableError, unique

    if FILE.resolve() != FILE:
        raise TableError('dynamic_airwall', reason='redirected_source')
    raw = FILE.read_bytes()
    if sha256(raw).hexdigest() != DIGEST:
        raise TableError('dynamic_airwall', reason='file_checksum')
    head, payload = raw.removesuffix(b'\n}}\n').split(b',"scenes":{\n', 1)
    meta = json.loads(head + b'}', object_pairs_hook=unique)
    index = {int(key.strip(b'"')): rows for line in payload.split(b',\n')
             for key, rows in (line.split(b':', 1),)}
    if (meta['build'] != BUILD or meta['counts']['tables'] != len(index)
            or meta['sha256'] != sha256(payload).hexdigest()):
        raise TableError('dynamic_airwall', reason='invalid_projection')
    return MappingProxyType(index)


@lru_cache(maxsize=512)
def scene(number):
    """Shared geometry by serial_id. Instances own activation, including dormant gates."""
    from .tables import _freeze, unique

    data = _index().get(number)
    if not data:
        return EMPTY
    rows = json.loads(data, object_pairs_hook=unique)
    return _freeze({int(k): v for k, v in rows.items()})


def ordinary(row):
    # Airwall.__init__:46–50, physic_consts:21,49,61,109–126. Don't
    # promote monster/player skill filters to universal player barriers.
    return (row.get('barrier_position') is not None and not row.get('type')
            and row.get('collision_type') is None)


def loaded(rows):
    """Preloaded serials and their geometry, before instance events take over."""
    return ((serial, row) for serial, row in rows.items() if row.get('is_loaded'))


@lru_cache(maxsize=512)
def initial(number):
    # WorldManager:1777–1794 filters race_road by the active boat lane.
    # No lane is authoritative in normal player movement.
    return tuple(row for _, row in loaded(scene(number))
                 if not row.get('race_road') and ordinary(row))


class WallLedger:
    """Instance switches over immutable HD geometry, keyed by (scene, raw space_id)."""

    def __init__(self):
        self._removed = {}
        self._active = {}

    def remove(self, scope_key, serials):
        self._removed.setdefault(scope_key, set()).update(serials)

    def set_active(self, scope_key, walls):
        # An authoritative snapshot can also close a previously opened gate.
        self._active[scope_key] = tuple(walls)
        self._removed.pop(scope_key, None)

    def clear(self, scope_key):
        self._active.pop(scope_key, None)
        self._removed.pop(scope_key, None)

    def is_default(self, scene, scope_key):
        return (scope_key[0] != scene or
                scope_key not in self._active and scope_key not in self._removed)

    def resolve(self, scene, scope_key, default=None):
        if scope_key[0] == scene and scope_key in self._active:
            walls = self._active[scope_key]
        else:
            walls = initial(scene) if default is None else tuple(default)
        removed = self._removed.get(scope_key) if scope_key[0] == scene else None
        if removed:
            return tuple(wall for wall in walls if wall['serial_id'] not in removed)
        return walls


def ledger(world):
    switches = getattr(world, '_wall_ledger', None)
    if switches is None:
        world._wall_ledger = switches = WallLedger()
    return switches


def blocked_segment(world, scene, space_id, old, new):
    """Physical gates only. No player navigation, interaction or skill exceptions."""
    walls = ledger(world).resolve(scene, (scene, space_id))
    return any(crosses_wall(wall, old, new) for wall in walls)


@dataclass(frozen=True, slots=True)
class Box:
    center: tuple
    half: tuple
    sin_yaw: float
    cos_yaw: float
    sin_pitch: float
    cos_pitch: float

    def local(self, pos):
        x, y, z = (p - c for p, c in zip(pos, self.center))
        forward = x * self.sin_yaw + z * self.cos_yaw
        return (x * self.cos_yaw - z * self.sin_yaw,
                y * self.cos_pitch - forward * self.sin_pitch,
                forward * self.cos_pitch + y * self.sin_pitch)

    def intersects(self, old, new):
        # Clip against all three pairs of local faces. If a gate closed
        # around a player, permit withdrawal through the nearest face.
        a, b = self.local(old), self.local(new)
        enter, leave = 0., 1.
        nearest, retreat = math.inf, False
        for x, y, half in zip(a, b, self.half):
            if min(x, y) > half or max(x, y) < -half:
                return False
            if half - abs(x) < nearest:
                nearest = half - abs(x)
                retreat = abs(y) > abs(x) and x * y >= 0
            if x != y:
                first, last = (-half - x) / (y - x), (half - x) / (y - x)
                enter = max(enter, min(first, last))
                leave = min(leave, max(first, last))
                if enter > leave:
                    return False
        return not (nearest >= 0 and retreat and a[2] * b[2] >= 0)


@lru_cache(maxsize=8192)
def _box(base, width, height, depth, yaw, pitch):
    # Airwall:21–44,132–137 offsets the centre by half height. Its
    # update_postion_by_rotate passes (yaw,pitch,0) to set_pitch_yaw_roll,
    # while VirtualPhysics.reset_position_rotation:59 passes (pitch,yaw,0)
    # for the actual box. All six pitched HD rows have zero yaw.
    sy, cy, sp, cp = math.sin(yaw), math.cos(yaw), math.sin(pitch), math.cos(pitch)
    x, y, z = base
    h = height / 2
    center = (x - h * sy * sp, y + h * cy, z - h * sy * cp) if pitch else (x, y+h, z)
    return Box(center, (width / 2, h, depth / 2), sy, cy, sp, cp)


def crosses_wall(row, old, new):
    if old == new or not ordinary(row):
        return False
    base = row['barrier_position']
    box = _box(tuple(base), row.get('width') or .02, row.get('height') or .02,
               row.get('thickness', .02), row.get('orientation', 0.), row.get('pitch', 0.))
    # _wall_contact can snap an interaction to the float immediately
    # before an upright gate's centre. It must remain on its original side.
    if (not row.get('thickness') and not row.get('pitch')
            and math.dist(new[::2], base[::2]) <= max(math.ulp(v) for v in base[::2]) * 2
            and box.local(old)[2] * box.local(new)[2] > 0):
        return False
    return box.intersects(old, new)
