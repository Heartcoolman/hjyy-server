"""Read-only TW 63.1.1.79 ground geometry. No player state or gameplay grants.

scene_info.map_no -> map.resources -> Worlds/*.iworld.bin -> IEntity.Transform
and RigidBodies[].OffsetTransform/ShapeRes. Collision layers and motion types
are from client/consts/physic_consts. Physics._create_char_ctrl:387-410 and
scene_info.max_step_offset:149-152 supply controller parameters. MaxSlope
is metadata, not a measured bound on the rise of a vertical ray on a rock.
"""
from bisect import bisect_right
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import struct
from threading import Lock
from uuid import UUID

from hjyy.config import ROOT
from .tables import BUILD, _freeze, unique

FILE = ROOT / 'data/tw_ground_motion.json'
DIGEST = 'bca056c5dd88c5c32315ca306a235fefb5b0a05b9f16c0186ce9f97db8e85a91'
JUMP = ROOT / 'data/tw_ground_motion_jump.json'
JUMP_DIGEST = '803c274a2e923329181ff9d230c18509445c45f17002f4d99d55b52d7c253817'
SKILL = ROOT / 'data/tw_ground_motion_skill.json'
SKILL_DIGEST = '7ebad59f2f83ccd54d44d63b971fd7a6fdd1d697639681b80f362a0313144569'
ENTITY = b'c\x07\0IEntity'
RIGID = b'c\x12\0RigidBodyComponent'
TERRAIN = b'c\x10\0TerrainComponent'
STATIC, WALL, INDOOR, WATER = 2, 3, 20, 27
FIXED = 1
TILE = 16
EPS = 1e-8


def _property(block, name):
    tag = struct.pack('<H', len(name)) + name + b'p'
    start = block.index(tag) + len(tag)
    size, = struct.unpack_from('<I', block, start)
    end = start + 4 + size
    if end > len(block):
        raise ValueError('truncated property')
    return block[start+4:end]


def _vector(block, name, count):
    values = struct.unpack(f'<{count}f', _property(block, name))
    if not all(map(math.isfinite, values)):
        raise ValueError('nonfinite geometry')
    return values


def _transform(matrix, point, translation=True):
    x, y, z = point
    a, b, c, d, e, f, g, h, i, u, v, w = matrix
    if not translation:
        u = v = w = 0.
    return (a*x + d*y + g*z + u, b*x + e*y + h*z + v, c*x + f*y + i*z + w)


def _compose(world, local):
    # Scale is already present in the basis. Applying Scale a second time
    # moves the support surface away from WorldBound.
    m = tuple(v for i in range(0, 12, 3)
              for v in _transform(world, local[i:i+3], i == 9))
    a, b, c, d, e, f, g, h, i = m[:9]
    if a*(e*i-f*h) + b*(f*g-d*i) + c*(d*h-e*g) == 0:
        raise ValueError('singular transformation')
    return m


@dataclass(frozen=True, slots=True)
class Body:
    name: str
    shape: str
    layer: int
    matrix: tuple
    bounds: tuple
    enabled: bool


def bodies(world):
    """Length-tagged components only. Reject malformed or orphaned bodies."""
    count = 0
    for entity in world.split(ENTITY)[1:]:
        if RIGID not in entity:
            continue
        name = _property(entity, b'Name')
        if int.from_bytes(name[:2], 'little') != len(name)-2:
            raise ValueError('invalid entity name')
        label = name[2:].decode()
        world_matrix = _vector(entity, b'Transform', 12)
        disabled = bool(int.from_bytes(_property(entity, b'IsDisableCollision'), 'little'))
        for component in entity.split(RIGID)[1:]:
            count += 1
            layer, = struct.unpack('<I', _property(component, b'CollisionFilterInfo'))
            motion, = struct.unpack('<H', _property(component, b'MotionType'))
            trigger, = struct.unpack('<?', _property(component, b'IsTrigger'))
            bounds = _vector(component, b'WorldBound', 6)
            if any(a > b for a, b in zip(bounds[:3], bounds[3:])):
                raise ValueError('inverted world bounds')
            _vector(component, b'Scale', 3)
            matrix = _compose(world_matrix, _vector(component, b'OffsetTransform', 12))
            shape = UUID(bytes=_property(component, b'ShapeRes'))
            yield Body(label, str(shape), layer, matrix, bounds,
                       bool(shape.int and not disabled and not trigger and motion == FIXED))
    if count != world.count(RIGID):
        raise ValueError('orphaned body')


def landscapes(world):
    for chunk in world.split(TERRAIN)[1:]:
        yield str(UUID(bytes=_property(chunk, b'Resource')))


def _resource(stream, entry):
    offset, size, digest = entry[:3]
    stream.seek(offset)
    data = stream.read(size)
    if len(data) != size or sha256(data).hexdigest() != digest:
        raise ValueError('archive checksum mismatch')
    return unpack(data)


def unpack(data):
    from compression import zstd
    data = data.removeprefix(b'CCCC')
    if data.startswith(b'ZSTD'):
        size, = struct.unpack_from('<I', data, 4)
        data = zstd.ZstdDecompressor().decompress(data[8:])
        if len(data) != size:
            raise ValueError('truncated asset')
    return data


def shape_layout(raw):
    """SEBD Android v3 shapes. Offsets below include the 22-byte wrapper."""
    if (raw[:8] != b'.MESSIAH' or raw[22:26] != b'SEBD'
            or struct.unpack_from('<HQ', raw, 12) != (5, len(raw)-22)):
        raise ValueError('invalid SEBD extent')
    kind, version, magic, _, rows, cols = struct.unpack_from('<HH4I', raw, 202)
    if version != 3 or magic != 0x12345678 or not rows or not cols:
        raise ValueError('invalid shape header')
    if kind == 1:
        scale = struct.unpack_from('<3f', raw, 514)
        if (rows*cols != struct.unpack_from('<I', raw, 298)[0]
                or 598 + rows*cols*4 > len(raw)
                or not all(math.isfinite(v) and v > 0 for v in scale)):
            raise ValueError('invalid heightfield')
        return 'heightfield', rows, cols, scale
    if kind != 3 or struct.unpack_from('<II', raw, 394) != (cols, rows):
        raise ValueError('invalid triangle counts')
    # 112-byte tree pages precede packed xyz floats and aligned index data.
    vertex = 790 + struct.unpack_from('<I', raw, 326)[0]*112
    faces = 22 + ((vertex-22 + rows*12 + 15) & ~15)
    fmt = '<3H' if raw[370] & 2 else '<3I'
    if faces + cols*struct.calcsize(fmt) > len(raw):
        raise ValueError('invalid mesh extent')
    return 'mesh', rows, cols, (vertex, faces, fmt)


def mesh(raw, layout):
    _, nv, nf, (vertex, faces, fmt) = layout
    data = memoryview(raw)
    vertices = tuple(struct.iter_unpack('<3f', data[vertex:vertex+12*nv]))
    indices = tuple(struct.iter_unpack(fmt, data[faces:faces+struct.calcsize(fmt)*nf]))
    if (any(max(face) >= nv for face in indices)
            or not all(math.isfinite(x) for p in vertices for x in p)):
        raise ValueError('invalid mesh')
    return vertices, indices


def _heightfield(raw, layout, matrix, region):
    # SEBD signed height samples, X-major. Material 127 denotes a hole.
    # The high bit of material 0 chooses the cell diagonal.
    _, rows, cols, (sy, sx, sz) = layout
    a, b, c, d, e, f, g, h, i, ox, oy, oz = matrix
    if any((b, c, d, f, g, h)) or min(a, e, i) <= 0:
        raise ValueError('unsupported rotated heightfield')
    sx, sy, sz = sx*a, sy*e, sz*i
    x0, z0, x1, z1 = region

    def sample(u, v):
        y, left, right = struct.unpack_from('<hBB', raw, 598 + 4*(u*cols+v))
        return (ox+u*sx, oy+y*sy, oz+v*sz), left, right

    for u in range(max(0, math.floor((x0-ox)/sx)), min(rows-1, math.ceil((x1-ox)/sx))):
        for v in range(max(0, math.floor((z0-oz)/sz)), min(cols-1, math.ceil((z1-oz)/sz))):
            p, left, right = sample(u, v)
            q = sample(u, v+1)[0]
            r = sample(u+1, v)[0]
            s = sample(u+1, v+1)[0]
            if left & 127 != 127:
                yield (p, q, s) if left & 128 else (p, q, r)
            if right & 127 != 127:
                yield (p, s, r) if left & 128 else (q, s, r)


def _triangles(raw, body, region):
    layout = shape_layout(raw)
    if layout[0] == 'heightfield':
        yield from _heightfield(raw, layout, body.matrix, region)
        return
    vertices, indices = mesh(raw, layout)
    vertices = [_transform(body.matrix, v) for v in vertices]
    x0, z0, x1, z1 = region
    for i, j, k in indices:
        a, b, c = vertices[i], vertices[j], vertices[k]
        if (min(a[0], b[0], c[0]) <= x1 and max(a[0], b[0], c[0]) >= x0
                and min(a[2], b[2], c[2]) <= z1 and max(a[2], b[2], c[2]) >= z0):
            yield a, b, c


def _cells(lo, hi, size=1):
    return range(math.floor(lo/size), math.floor(hi/size)+1)


@dataclass(frozen=True, slots=True)
class Face:
    body: Body
    triangle: tuple


def _tile(stream, assets, candidates, tile):
    x, z = (v*TILE for v in tile)
    grid = defaultdict(list)
    for body in candidates:
        # physic_consts:27–33. Indoor weather volumes enclose walkable
        # outdoor roads too. Do not turn their trigger boundaries into
        # static walls. Neither the solid nor WALL layer is filtered here.
        if body.layer == INDOOR and body.name.startswith('rigidbody_weather_box_'):
            continue
        a, _, c, d, _, f = body.bounds
        if d < x or a > x+TILE or f < z or c > z+TILE:
            continue
        raw = _resource(stream, assets[body.shape])
        for triangle in _triangles(raw, body, (x, z, x+TILE, z+TILE)):
            xs, _, zs = zip(*triangle)
            face = Face(body, triangle)
            for u in _cells(max(x, min(xs)), min(x+TILE-1, max(xs))):
                for v in _cells(max(z, min(zs)), min(z+TILE-1, max(zs))):
                    grid[u, v].append(face)
    return {cell: tuple(faces) for cell, faces in grid.items()}


@dataclass(frozen=True, slots=True)
class Span:
    start: float
    end: float
    y: float
    dy: float
    face: Face

    def height(self, t):
        return self.y + self.dy*t


def _clip(face, p, q):
    """Clip a whole XZ segment to a triangle, including zero-length probes."""
    (x, y, z), b, c = face.triangle
    bx, by, bz = b[0]-x, b[1]-y, b[2]-z
    cx, cy, cz = c[0]-x, c[1]-y, c[2]-z
    det = bx*cz-bz*cx
    if abs(det) <= EPS:
        return None
    u = ((p[0]-x)*cz - (p[2]-z)*cx)/det
    v = (bx*(p[2]-z) - bz*(p[0]-x))/det
    dx, dz = q[0]-p[0], q[2]-p[2]
    du, dv = (dx*cz-dz*cx)/det, (bx*dz-bz*dx)/det
    lo, hi = 0., 1.
    for start, slope in ((u, du), (v, dv), (1-u-v, -du-dv)):
        if slope > EPS:
            lo = max(lo, -start/slope)
        elif slope < -EPS:
            hi = min(hi, -start/slope)
        elif start < -EPS:
            return None
    if hi - lo <= EPS:
        return None
    return Span(lo, hi, y + by*u + cy*v, by*du + cy*dv, face)


@dataclass(frozen=True, slots=True)
class Support:
    status: str
    height: float | None = None
    path: tuple = ()


UNAVAILABLE = Support('unavailable')
UNSUPPORTED = Support('unsupported')


def _blocked(face, p, q, path):
    """Intersect the traced path with a vertical face or explicit wall."""
    a, b, c = face.triangle
    dx, dz = q[0]-p[0], q[2]-p[2]
    for start, end, span in path:
        # Möller-Trumbore in the original segment parameter.
        ex, ey, ez = b[0]-a[0], b[1]-a[1], b[2]-a[2]
        fx, fy, fz = c[0]-a[0], c[1]-a[1], c[2]-a[2]
        hx, hy, hz = span.dy*fz-dz*fy, dz*fx-dx*fz, dx*fy-span.dy*fx
        det = ex*hx + ey*hy + ez*hz
        if abs(det) <= EPS:
            continue
        sx, sy, sz = p[0]-a[0], span.y-a[1], p[2]-a[2]
        u = (sx*hx + sy*hy + sz*hz)/det
        kx, ky, kz = sy*ez-sz*ey, sz*ex-sx*ez, sx*ey-sy*ex
        v = (dx*kx + span.dy*ky + dz*kz)/det
        t = (fx*kx + fy*ky + fz*kz)/det
        if (u >= -EPS and v >= -EPS and u+v <= 1+EPS
                and start-EPS <= t <= end+EPS and EPS < t < 1-EPS):
            return True
    return False


def _contact(span, t, height, step, delta):
    """A controller capsule touches a slope off-axis (Physics:399–410).

    Never apply an extra step on a flat sheet. The envelope is measured
    from this triangle, not from the preceding packet's reported height.
    """
    gap = height - span.height(t)
    if abs(gap) <= delta:
        return True
    if not 0 < gap <= step + delta:
        return False
    a, b, c = span.face.triangle
    x, y, z = (v-u for u, v in zip(a, b))
    u, v, w = (v-u for u, v in zip(a, c))
    grade = math.hypot(y*w-z*v, x*v-y*u) / abs(z*u-x*w)
    return gap <= delta + step * min(1., grade)


def _barrier(face, p, q, path, step):
    if not step or face.body.layer == WALL:
        return _blocked(face, p, q, path)
    # Test the height at the crossing, not the tallest vertex of a long
    # sloping bridge skirt. A solid face above step height still blocks.
    raised = ((a, b, Span(a, b, s.y + step, s.dy, s.face)) for a, b, s in path)
    return _blocked(face, p, q, raised)


def trace(faces, p, q, step, delta, *, steps=False):
    """Follow the current sheet, switching at intersections or a supported edge.

    XZ alone determines the path after the initial contact. The requested
    endpoint Y is checked only after traversal, never used to select a layer.
    """
    spans, walls = [], []
    horizontal = math.dist(p[::2], q[::2])
    for face in faces:
        a, b, c = face.triangle
        ny = (b[2]-a[2])*(c[0]-a[0]) - (b[0]-a[0])*(c[2]-a[2])
        if face.body.layer == WALL or abs(ny) <= EPS:
            # A mesh skirt ends at the tread and intersects its very own
            # support at the seam. Keep actual barriers (including low
            # explicit walls) and faces protruding above the feet.
            if (not steps or face.body.layer == WALL or
                    max(a[1], b[1], c[1]) > min(p[1], q[1]) + step):
                walls.append(face)
        elif ny > 0 and (span := _clip(face, p, q)):
            # Exported vertical stair sides can be a few float32 units
            # off vertical. Do not follow one down under the next tread.
            if (not steps or span.dy >= 0 or (span.end-span.start)*horizontal >= delta
                    or -span.dy*(span.end-span.start) <= delta):
                spans.append(span)
            else:
                walls.append(face)
    if not spans:
        return UNAVAILABLE
    path = []
    climb = None
    t, y = 0., p[1]
    while t < 1-EPS:
        options = [s for s in spans if s.start <= t+EPS and s.end > t+EPS]
        if (steps and path and horizontal and not climb
                and not any(abs(s.height(t)-y) <= delta for s in options)):
            # Float32 SEBD transforms can separate a bridge tread and its
            # attached riser by less than one coordinate ULP. A lower mesh
            # visible through that seam must not steal the current sheet.
            previous = path[-1][2].face.body
            seam = max(abs(v) for v in (*p[::2], *q[::2])) * 2**-23
            for s in spans:
                a = s.start
                if (s.face.body != previous or not t+EPS < a < 1-EPS
                        or (a-t)*horizontal > min(delta, seam) or abs(s.dy) > horizontal
                        or not delta < s.height(a)-y <= step):
                    continue
                top = (p[0]+a*(q[0]-p[0]), s.height(a), p[2]+a*(q[2]-p[2]))
                if _riser(faces, s.face, top, y, delta):
                    climb = s
                    break
            if climb:
                path.append((t, climb.start, Span(t, climb.start, y, 0., path[-1][2].face)))
                t = climb.start
                continue
        if (steps and path and horizontal and
                not any(abs(s.height(t)-y) <= step for s in options)):
            # Coplanar strips in adjacent SEBD meshes need not share
            # vertices. Bridge only a sub-contact gap to a verified tread.
            next_span = min((s for s in spans if s.start > t+EPS
                             and (s.start-t)*horizontal <= delta
                             and abs(s.height(s.start)-y) <= step),
                            key=lambda s: s.start, default=None)
            if next_span:
                end = next_span.start
                dy = (next_span.height(end)-y)/(end-t)
                path.append((t, end, Span(t, end, y-dy*t, dy, next_span.face)))
                t, y = end, next_span.height(end)
                continue
        if not options:
            return UNSUPPORTED
        gap = min(abs(s.height(t)-y) for s in options)
        if gap > (step if path else step + delta if steps else delta):
            return UNSUPPORTED
        current = climb or max((s for s in options if abs(s.height(t)-y) <= gap+EPS),
                               key=lambda s: (s.dy, s.end))
        if steps and not path and not _contact(current, t, y, step, delta):
            return UNSUPPORTED
        climb = None
        end = current.end
        for other in spans:
            # A stair may have *several* leading edges over a continuous
            # floor in one packet. Only step onto an attached riser on
            # the crossed edge, never a suspended sheet at the same XZ.
            at = other.start
            if (steps and horizontal and t+EPS < at <= end+EPS and at < 1-EPS
                    and delta < other.height(at)-current.height(at) <= step
                    and abs(other.dy) <= horizontal):
                top = (p[0]+at*(q[0]-p[0]), other.height(at), p[2]+at*(q[2]-p[2]))
                if _riser(faces, other.face, top, current.height(at), delta):
                    end, climb = at, other
            if other.dy <= current.dy or other.start > end or other.end <= t:
                continue
            crossing = (current.y-other.y)/(other.dy-current.dy)
            if t+EPS < crossing < end and other.start-EPS <= crossing < other.end-EPS:
                end, climb = crossing, None
        path.append((t, end, current))
        t, y = end, current.height(end)
    if any(_barrier(w, p, q, path, step if steps else 0.) for w in walls):
        return Support('blocked') if steps else UNSUPPORTED
    if abs(q[1]-y) > delta and not (steps and (
            _contact(current, 1., q[1], step, delta)
            or q[1] < p[1] and 0 < q[1]-y <= step and path[0][2].height(0) > y + delta)):
        return UNSUPPORTED
    return Support('supported', y, tuple(path))


def _riser(faces, upper, top, lower_y, delta):
    """The crossed edge must join a face reaching the current floor."""
    vertices = set(upper.triangle)
    for face in faces:
        if (face is upper or face.body != upper.body
                or min(v[1] for v in face.triangle) > lower_y + delta):
            continue
        edge = vertices.intersection(face.triangle)
        if len(edge) == 2:
            a, b = edge
            if math.dist(a, top) + math.dist(top, b) <= math.dist(a, b) + EPS:
                return True
    return False


def _rim_contact(faces, p, q, step, delta, radius, mounting):
    """Physics._create_char_ctrl:399–410. Probe the uphill capsule rim.

    Require an unbroken mesh from *both* centre rays to one sloping
    triangle. Never search for a floor by the requested endpoint height.
    """
    for face in faces:
        if face.body.layer != STATIC:
            continue
        a, b, c = face.triangle
        x, y, z = (j-i for i, j in zip(a, b))
        u, v, w = (j-i for i, j in zip(a, c))
        nx, ny, nz = y*w-z*v, z*u-x*w, x*v-y*u
        length = math.hypot(nx, nz)
        if not EPS < length <= ny:
            continue
        dx, dz = -radius*nx/length, -radius*nz/length
        start = (p[0]+dx, p[1], p[2]+dz)
        end = (q[0]+dx, q[1], q[2]+dz)
        rim = _clip(face, start, end)
        if (not rim or rim.start or rim.end != 1 or abs(rim.height(1)-q[1]) > delta
                or not mounting and abs(rim.y-p[1]) > delta):
            continue
        # A mount change may settle from the inner part of the same
        # slope onto its rim once. Subsequent rises must follow its grade.
        inner = _clip(face, p, start)
        if (not inner or not inner.start or inner.height(inner.start) > p[1]+delta
                or not mounting and q[1]-p[1] > rim.dy + abs(q[1])*2**-23):
            continue
        for point, edge, height in ((p, start, rim.y), (q, end, rim.height(1))):
            base = max((s.y for f in faces if f.body == face.body
                        and (s := _clip(f, point, point)) and s.y <= point[1]+delta),
                       default=-math.inf)
            if not delta < point[1]-base <= step:
                break
            radial = trace(faces, (point[0], base, point[2]), (edge[0], height, edge[2]),
                           EPS, EPS)
            if not radial.path or any(s.face.body != face.body for _, _, s in radial.path):
                break
        else:
            path = ((0., 1., rim),)
            if any(_blocked(f, p, q, path) for f in faces if f is not face):
                return Support('blocked')
            return Support('supported', rim.height(1), path)
    return UNSUPPORTED


def _step_across(faces, p, q, step, delta):
    """A low curb may overlap a lower sheet that continues under it.

    Trace from the old floor up to an exposed leading edge, then forward
    on that edge. Never select the highest surface at the requested XZ.
    """
    edges = []
    for face in faces:
        a, b, c = face.triangle
        ny = (b[2]-a[2])*(c[0]-a[0]) - (b[0]-a[0])*(c[2]-a[2])
        # A curb's vertical riser can intersect the chord just below its
        # support (float32 rounding). A wall extends above both foot poses.
        if face.body.layer == WALL or (abs(ny) <= EPS and
                max(a[1], b[1], c[1]) > max(p[1], q[1]) + delta):
            chord = Span(0., 1., p[1], q[1]-p[1], face)
            if _blocked(face, p, q, ((0., 1., chord),)):
                return Support('blocked')
            continue
        if ny <= EPS or q[1] <= p[1]:
            continue
        span = _clip(face, p, q)
        if span and EPS < span.start < 1-EPS:
            edges.append(span)
    # Bound work in dense stacked scenery. Only cross a single step.
    for span in sorted(edges, key=lambda s: s.start)[:TILE]:
        t = span.start
        x, z = (a + (b-a)*t for a, b in zip(p[::2], q[::2]))
        top = (x, span.height(t), z)
        before = trace(faces, p, top, step, step)
        if not before.path or not delta < top[1]-before.height <= step:
            continue
        # The wider tolerance applies only to the vertical step itself.
        if (abs(before.path[0][2].height(0)-p[1]) > delta
                or not _riser(faces, span.face, top, before.height, delta)):
            continue
        after = trace(faces, top, q, step, delta)
        if not after.path:
            continue
        path = []
        for part, base, scale in ((before, 0., t), (after, t, 1-t)):
            for lo, hi, seg in part.path:
                start, end = base+scale*lo, base+scale*hi
                full = Span(start, end, seg.y-base*seg.dy/scale, seg.dy/scale, seg.face)
                path.append((start, end, full))
        if not any(_blocked(f, p, q, path) for f in faces if f.body.layer == WALL):
            return Support('supported', after.height, tuple(path))
    return UNSUPPORTED


def _checked(path, digest):
    if path.resolve() != path:
        raise ValueError('redirected motion index')
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError('motion index checksum mismatch')
    doc = json.loads(raw, object_pairs_hook=unique)
    if doc['build'] != BUILD:
        raise ValueError('wrong motion build')
    return _freeze(doc)


@cache
def index():
    return _checked(FILE, DIGEST)


@cache
def jump_models():
    return _checked(JUMP, JUMP_DIGEST)['models']


@cache
def skill_tracks():
    return _checked(SKILL, SKILL_DIGEST)


def cut_position(key, elapsed):
    """Linear interpolation of scaled root keys. Never extrapolate sparse HD cues."""
    track = skill_tracks()['rows'].get(key)
    if track is None or not 0 <= elapsed <= track['duration']:
        return None
    keys = track['keys']
    i = bisect_right(keys, elapsed, key=lambda p: p[0])
    a = keys[i-1]
    if i == len(keys):
        return a[1:]
    b = keys[i]
    t = (elapsed-a[0])/(b[0]-a[0])
    return tuple(v + (w-v)*t for v, w in zip(a[1:], b[1:]))


def _disabled():
    return any(os.getenv(k) == '1' for k in ('HJYY_SKIP_ARCHIVE_TESTS', 'HJYY_TEST_NO_ARCHIVE'))


def _archive():
    if path := os.getenv('HJYY_TW_RESOURCES'):
        return Path(path)
    # Same read-only source as scripts.inspect_tw_archive.reader. No import
    # of the research tools, no archive scan or index creation at runtime.
    info = ROOT.parent / 'hjyy-server-research/exported_tw_data/.tw_tar_index.json'
    if info.resolve() != info:
        raise ValueError('redirected archive index')
    path = Path(json.loads(info.read_bytes())['tar_path'])
    if not path.is_absolute() or path.name != 'resources.tar':
        raise ValueError('invalid archive location')
    return path


def _tiles(p, q):
    if len(p) != 3 or len(q) != 3 or not all(math.isfinite(v) for v in (*p, *q)):
        return ()
    x, z = sorted((p[0], q[0])), sorted((p[2], q[2]))
    # Bound cold work. Longer requests must fall back to normal validation.
    if x[1]-x[0] > TILE or z[1]-z[0] > TILE:
        return ()
    return tuple((i, j) for i in _cells(*x, TILE) for j in _cells(*z, TILE))


def _put(cache, key, value, limit):
    cache[key] = value
    cache.move_to_end(key)
    if len(cache) > limit:
        cache.popitem(last=False)


class GroundMotion:
    """Thread-safe worker-side preparation and nonblocking hot-path query.

    prepare() is for offline checks or a loading worker. query() never
    opens the archive or waits for a worker, even on the first request.
    """
    def __init__(self, archive=None):
        self.archive = Path(archive) if archive is not None else None
        self._worlds = OrderedDict()
        self._tiles = OrderedDict()
        self._pending = set()
        self._lock = Lock()
        self._loading = Lock()
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ground')
        self._source = None
        self._closed = False

    def close(self):
        with self._lock:
            self._closed = True
        self._worker.shutdown(cancel_futures=True)
        with self._loading, self._lock:
            self._tiles.clear()
            self._worlds.clear()
            self._pending.clear()

    def _load(self, scene, tiles):
        data = index()
        path = data['maps'][str(data['scenes'][scene])]['world']
        if not path:
            return False
        world = data['worlds'][path]
        archive = self.archive or _archive()
        if archive.resolve() != archive or not archive.is_file():
            return False
        stat = archive.stat()
        identity = archive, stat.st_ino, stat.st_mtime_ns, stat.st_size
        if identity != self._source:
            self._worlds.clear()
            with self._lock:
                self._tiles.clear()
            self._source = identity
        config = data['controller']
        step = data['steps'].get(scene, config['StepOffset'])
        with archive.open('rb') as stream:
            if path not in self._worlds:
                raw = _resource(stream, world['file'])
                candidates = tuple(b for b in bodies(raw) if b.enabled)
                refs = ''.join(sorted({b.shape for b in candidates}))
                if sha256(refs.encode()).hexdigest() != world['refs_sha256']:
                    return False
                for uid in world['landscape']:
                    _resource(stream, data['assets'][uid])
                _put(self._worlds, path, tuple(b for b in candidates
                                              if b.layer in (STATIC, INDOOR, WALL)), 2)
            self._worlds.move_to_end(path)
            for tile in tiles:
                key = scene, tile
                with self._lock:
                    if key in self._tiles:
                        self._tiles.move_to_end(key)
                        continue
                grid = _tile(stream, data['assets'], self._worlds[path], tile)
                with self._lock:
                    _put(self._tiles, key, (grid, step, config['SupportedDelta']), 16)
        return True

    def prepare(self, scene, p, q):
        try:
            if _disabled() or not (tiles := _tiles(p, q)):
                return False
        except (ValueError, TypeError, OverflowError):
            return False
        with self._loading:
            if self._closed:
                return False
            try:
                if self._load(str(scene), tiles):
                    return True
            except (OSError, KeyError, ValueError, IndexError, TypeError, OverflowError,
                    struct.error, RecursionError):
                pass
            # A failed refresh must not leave a partially published path.
            with self._lock:
                for tile in tiles:
                    self._tiles.pop((str(scene), tile), None)
            return False

    def _warm(self, request, p, q):
        try:
            self.prepare(request[0], p, q)
        finally:
            with self._lock:
                self._pending.discard(request)

    def query(self, scene, p, q, *, steps=False, radius=0., mounting=False):
        try:
            lo, hi = p, q
            if radius:
                if not 0 < math.dist(p[::2], q[::2]) <= radius:
                    return UNSUPPORTED
                lo = (min(p[0], q[0])-radius, p[1], min(p[2], q[2])-radius)
                hi = (max(p[0], q[0])+radius, q[1], max(p[2], q[2])+radius)
            if _disabled() or not (tiles := _tiles(lo, hi)):
                return UNAVAILABLE
            scene = str(scene)
            with self._lock:
                if self._closed:
                    return UNAVAILABLE
                if any((scene, tile) not in self._tiles for tile in tiles):
                    request = scene, tiles
                    if request not in self._pending and len(self._pending) < 4:
                        self._pending.add(request)
                        self._worker.submit(self._warm, request, tuple(lo), tuple(hi))
                    return UNAVAILABLE
                grids = []
                for tile in tiles:
                    grid, step, delta = self._tiles[scene, tile]
                    self._tiles.move_to_end((scene, tile))
                    grids.append(grid)
            faces = {}
            for grid in grids:
                for x in _cells(*sorted((lo[0], hi[0]))):
                    for z in _cells(*sorted((lo[2], hi[2]))):
                        for face in grid.get((x, z), ()):
                            faces[id(face)] = face
            if radius:
                return _rim_contact(faces.values(), p, q, step, delta, radius, mounting)
            result = trace(faces.values(), p, q, step, delta, steps=steps)
            if steps and faces and not result.path and result.status != 'blocked':
                # A vertical wall can be the only loaded geometry on this
                # line. Keep the original miss status if no wall or step fits.
                crossing = _step_across(faces.values(), p, q, step, delta)
                if crossing != UNSUPPORTED:
                    return crossing
            return result
        except (ValueError, TypeError, OverflowError, RuntimeError):
            return UNAVAILABLE
