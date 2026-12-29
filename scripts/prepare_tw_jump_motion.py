"""Reproduce the TW 63.1.1.79 fast and ordinary jump tracks without extracting assets.

StateJump._change_state:149 selects model.fast_fly_graph, fly_fast_{stage}.
Resolve ActionNode.AnimName through the model skeleton, including cross-directory
aliases. The fourth state is a glide driven by jump_cost.fly_speed.
"""
import argparse
from dataclasses import dataclass
from hashlib import sha256
from itertools import pairwise
import json
import math
from pathlib import Path
import struct
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from scripts.inspect_tw_archive import BinTableReader, reader
from hjyy.services.tables import BUILD

OUTPUT = ROOT / 'data/tw_jump_motion.json'
SLOW = ROOT / 'data/tw_ground_motion_jump.json'
PREFIX = 'LocalData/Patch/Char/'


def _u32(data, offset):
    return struct.unpack_from('<I', data, offset)[0]


def _read(stream, index, name):
    from compression import zstd
    offset, size = index[name]
    stream.seek(offset)
    data = stream.read(size).removeprefix(b'CCCC')
    if data.startswith(b'ZSTD'):
        size = _u32(data, 4)
        data = zstd.ZstdDecompressor().decompress(data[8:])
        if len(data) != size:
            raise ValueError(f'truncated asset {name}')
    return data


def _scale(raw):
    # Typed ActionNode values after AnimName. Optional float, integer and
    # boolean properties precede the MotionScale vector (empty = identity).
    at = 0
    while raw[at:at+2] != b'\0\1':
        if raw[at] or raw[at+1] not in (2, 3, 5):
            raise ValueError('invalid ActionNode')
        at += 3 if raw[at+1] == 3 else 6
    value = raw[at+2:].split(b'\0', 1)[0]
    scale = tuple(map(float, value.split())) if value else (1., 1., 1.)
    if len(scale) != 3 or not all(math.isfinite(v) and v > 0 for v in scale):
        raise ValueError('invalid MotionScale')
    return scale


def _action(graph, skeleton, parent, stage):
    tag = f'jumpcrash{stage:02}'.encode()
    if b'\0\1fly_fast_' + str(stage).encode() + b'\0' not in graph:
        raise ValueError('missing fast jump tree')
    bindings = set()
    for node in graph.split(b'\0\1ActionNode\0\0\1')[1:]:
        label, _, fields = node.split(b'\0\0\1', 2)
        if not label.endswith(tag):
            continue
        name = fields.split(b'\0', 1)[0]
        scale = _scale(fields[len(name)+1:])
        # Older shared graphs also contain inherited actions. Prefer the
        # skeleton's own relative binding when both are present.
        for ref in skeleton.split(b'\0\1' + name + b'\0\0\1')[1:]:
            path = ref.split(b'\0', 1)[0].decode()
            if path.endswith('.anim'):
                bindings.add((path, scale))
    own = {(parent + path, scale) for path, scale in bindings if path.startswith('/')}
    binding, = own or bindings
    return binding


def _motion(raw):
    # CHAR::ANIM v1 uses 32-bit millisecond stamps, v2 uses 16-bit.
    # Header and channel sections are padded to 4-byte boundaries.
    if raw[4:14] != b'CHAR::ANIM' or raw[14] not in (1, 2):
        raise ValueError('unknown animation header')
    duration = _u32(raw, 20)
    index = len(raw) - _u32(raw, -4)
    directory = raw[index:]
    if not directory.endswith(b'MOTION_DATA\0' + raw[-4:]):
        raise ValueError('missing motion data')
    offset = (36 + _u32(directory, directory.index(b'HEADER') + 8) + 3) & ~3
    size = _u32(directory, directory.index(b'CHANNEL_DATA') + 12)
    fmt = struct.Struct('<I3f' if raw[14] == 1 else '<H3f')
    count = _u32(raw, offset)
    if size != 8 + count * fmt.size or (offset + size + 3) & ~3 != index - 4:
        raise ValueError('inconsistent keyframe count')
    keys = list(fmt.iter_unpack(raw[offset+4:offset+size-4]))
    if (keys[0][0] or keys[-1][0] > duration or any(a[0] >= b[0] for a, b in pairwise(keys))
            or not all(math.isfinite(v) for key in keys for v in key)):
        raise ValueError('invalid motion track')
    return duration, keys


def _envelope(raw, scale):
    duration, keys = _motion(raw)
    count = len(keys)
    _, sy, sz = scale
    # Largest uninterrupted ascent. A second jump can dip before launch.
    start = keys[0]
    rises = []
    for a, b in pairwise(keys):
        if b[2] <= a[2]:
            start = b
        else:
            rises.append((b[2] - start[2], start[0], b[0]))
    rise, first, last = max(rises)
    def peak(axis):
        return max((b[axis] - a[axis]) * 1000 / (b[0] - a[0]) for a, b in pairwise(keys))

    zs = [p[3] for p in keys]
    return dict(frames=count, duration=duration / 1000, up_start=first / 1000, up_end=last / 1000,
                rise=rise * sy, up_speed=peak(2) * sy, forward=(max(zs) - min(zs)) * sz,
                forward_speed=peak(3) * sz, height=(max(p[2] for p in keys) - keys[0][2]) * sy)


@dataclass
class Node:
    tag: str
    value: object
    children: list

    @property
    def fields(self):
        return {c.tag: c.value for c in self.children if not c.children}

    def walk(self):
        yield self
        for child in self.children:
            if child.children:
                yield from child.walk()


def graph_nodes(raw):
    """TW .graph: string dictionary, breadth-first (tag, arity), typed values.

    The same Name (notably landing_*) can occur under several state machines.
    Binding by byte proximity would assign cues or actor tracks to the wrong tree.
    """
    if raw[:4] != b'\xc1YA\r' or _u32(raw, 4) != len(raw):
        raise ValueError('invalid graph')
    pos = 12

    def number():
        nonlocal pos
        value = 0
        for shift in range(0, 32, 7):
            bits = raw[pos]
            pos += 1
            value |= (bits & 127) << shift
            if bits < 128:
                return value
        raise ValueError('invalid graph varint')

    def string():
        nonlocal pos
        end = raw.index(0, pos)
        value = raw[pos:end].decode()
        pos = end + 1
        return value

    names = [string() for _ in range(number())]
    boundary = _u32(raw, pos + 1) + 12
    pos += 9
    layout = [(names[number()], number()) for _ in range(number())]
    if pos != boundary or sum(n for _, n in layout) != len(layout) - 1:
        raise ValueError('invalid graph layout')
    nodes = []
    for tag, _ in layout:
        marker, kind = raw[pos:pos+2]
        pos += 2
        if marker:
            raise ValueError('invalid value prefix')
        if kind == 1:
            value = string()
        elif kind == 6:  # packed float curve
            size = 4 * _u32(raw, pos)
            value = raw[pos+4:pos+4+size]
            pos += 4 + size
        else:
            fmt = {2: '<i', 3: '<?', 5: '<f'}[kind]
            value, = struct.unpack_from(fmt, raw, pos)
            pos += struct.calcsize(fmt)
        nodes.append(Node(tag, value, []))
    if pos != len(raw):
        raise ValueError('invalid graph extent')
    start = 1
    for i, (_, count) in enumerate(layout):
        if start <= i:
            raise ValueError('disconnected graph')
        nodes[i].children = nodes[start:start+count]
        start += count
    return nodes


def _clip(tree, skeleton, parent, stream, index, cue):
    action, = (n.fields for n in tree.walk() if n.fields.get('Type') == 'ActionNode')
    name = action['AnimName'].encode()
    paths = {part.split(b'\0', 1)[0].decode()
             for part in skeleton.split(b'\0\1' + name + b'\0\0\1')[1:]}
    own = {parent + p for p in paths if p.startswith('/') and p.endswith('.anim')}
    anim, = own or {p for p in paths if p.endswith('.anim')}
    raw = _read(stream, index, anim)
    rate = action.get('PlaybackSpeed', 1)
    scale = tuple(map(float, action.get('MotionScale', '1 1 1').split()))
    if len(scale) != 3 or not all(math.isfinite(v) and v > 0 for v in (*scale, rate)):
        raise ValueError('invalid action transform')
    ratio, = (n.fields.get('TimePer', 0) for n in tree.walk()
              if n.tag == 'Cue' and n.fields.get('Type') == cue)
    duration = _u32(raw, 20) / 1000
    return raw, dict(state=tree.fields['Name'], anim=anim, sha256=sha256(raw).hexdigest(),
                     speed=rate, scale=scale, duration=duration, cue=cue, time_per=ratio,
                     cue_seconds=duration * ratio / rate)


def _slow(graph, skeleton, parent, stream, index, school, jumps):
    # StateJump._change_state:167–197, __input_walk_handler:302–310.
    # LAND is relative to the landing clip triggered by detect_land, never
    # an absolute deadline from launch. Keys retain source milliseconds/XYZ.
    nodes = graph_nodes(graph)
    states = {n.fields['Name']: n for n in nodes if n.fields.get('Type') == 'StateMachine'}
    stages = {}
    for stage in range(1, 4):
        row = dict(skill=jumps[f'{school}_slow_{stage}']['id'])
        for mode, label in (('stand', 'stand'), ('move', 'run')):
            state = states[f'fly_{mode}_{stage:02}']
            start = state.fields['StartNode']
            children = {n.fields['Name']: n for n in state.children if n.tag == 'Input'}
            links = [n.fields for n in state.children if n.tag == 'Transition']
            land, = (d['End'] for d in links
                     if d['Start'] == start and d['End'].startswith('landing_'))
            raw, track = _clip(children[start], skeleton, parent, stream, index, 400)
            _, landing = _clip(children[land], skeleton, parent, stream, index, 404)
            _, keys = _motion(raw)
            row['fly_' + label] = dict(**track, keys=keys, fall=track['cue_seconds'],
                                       land=landing, transitions=links)
        stages[str(stage)] = row
    switches = [n.fields for n in nodes if n.tag == 'Transition' and 'EndNest' in n.fields]
    return dict(stages=stages, switches=switches)


def _projections():
    rows, slow = {}, {}
    with reader() as source, source.tar_path.open('rb') as stream:
        tables = BinTableReader(source)
        schools = tables.read_table('school_show')['rows']
        models = dict(tables.read_table('model')['rows'])
        jumps = dict(tables.read_table('jump_cost')['rows'])
        with tarfile.open(fileobj=stream, mode='r:', stream=True) as archive:
            index = {m.name.removeprefix('LocalData/Patch/'): (m.offset_data, m.size)
                     for m in archive if m.isfile() and m.name.startswith(PREFIX)
                     and m.name.endswith(('.skeleton', '.anim', '.graph'))}
        for school, show in schools:
            for body, model in zip(show['bodytype'], show['model_id_2'], strict=True):
                cfg = models[model]
                graph = _read(stream, index, cfg['fast_fly_graph'])
                skeleton = _read(stream, index, cfg['skeleton'])
                parent = cfg['skeleton'].rsplit('/', 1)[0]
                ordinary = _read(stream, index, cfg['fly_graph'])
                slow[str(model)] = dict(school=school, body=body, graph=cfg['fly_graph'],
                    graph_sha256=sha256(ordinary).hexdigest(), skeleton=cfg['skeleton'],
                    skeleton_sha256=sha256(skeleton).hexdigest(),
                    **_slow(ordinary, skeleton, parent, stream, index, school, jumps))
                stages = {}
                for stage in range(1, 4):
                    row = jumps[f'{school}_fast_{stage}']
                    path, scale = _action(graph, skeleton, parent, stage)
                    raw = _read(stream, index, path)
                    stages[str(stage)] = dict(skill=row['id'], anim=path, scale=scale,
                                              sha256=sha256(raw).hexdigest(), **_envelope(raw, scale))
                rows[str(model)] = dict(school=school, body=body, graph=cfg['fast_fly_graph'],
                                        graph_sha256=sha256(graph).hexdigest(), stages=stages)
    if len(schools) != 10 or len(rows) != 22:
        raise ValueError('incomplete TW jump models')
    return _encode(rows), _encode(slow)


def _encode(rows):
    return json.dumps(dict(build=BUILD, models=rows), sort_keys=True,
                      allow_nan=False, separators=(',', ':')).encode() + b'\n'


def generate():
    # Preserve the byte-for-byte contract with airborne.JUMP_DIGEST.
    return _projections()[0]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    for path, result in zip((OUTPUT, SLOW), _projections(), strict=True):
        if args.check:
            if path.read_bytes() != result:
                raise SystemExit(f'{path.name} mismatch')
        else:
            path.write_bytes(result)
        print(sha256(result).hexdigest(), path.name)
