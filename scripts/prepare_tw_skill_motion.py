"""Static TW 63.1.1.79 player root motion where HD skill_cues omits trans.

Scan every school/body, HD shard and corresponding model graph. Match actual
typed graph cues to HD events. For destination controllers whose cues live
outside the ActionNode, require a unique timed destination binding. Never
use a skill name, an icon or a guessed motion for an ambiguous clip.
"""
import argparse
from collections import Counter, defaultdict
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
sys.dont_write_bytecode = True

from scripts.inspect_tw_archive import BinTableReader, reader
from scripts.prepare_tw_dungeon_cues import PREFIX, ROWS, SUFFIXES, Shard
from scripts.prepare_tw_jump_motion import PREFIX as CHAR, _read, _scale, _u32
from hjyy.services.tables import BUILD

OUTPUT = ROOT / 'data/tw_skill_motion.json'


def _events(block):
    # Cue01/02: normalized time, editor label, integer data and cue type.
    events = []
    for cue in block.split(b'\0\1Cue')[1:]:
        if (cue[3:5] not in (b'\0\2', b'\0\5') or cue[9:11] != b'\0\1'):
            continue
        fields = cue[11:].partition(b'\0')[2]
        if fields[:2] == fields[6:8] == b'\0\2' and _u32(fields, 8) in (5, 104):
            t, = struct.unpack_from('<f' if cue[4] == 5 else '<i', cue, 5)
            events.append((round(t, 4), _u32(fields, 8), str(_u32(fields, 2))))
    return sorted(events)


def _keys(raw):
    # Same CHAR::ANIM MOTION_DATA directory as prepare_tw_jump_motion.
    if raw[4:14] != b'CHAR::ANIM' or raw[14] not in (1, 2):
        raise ValueError('unknown animation format')
    end = len(raw) - _u32(raw, -4)
    directory = raw[end:]
    if not directory.endswith(b'MOTION_DATA\0' + raw[-4:]):
        return ()
    off = (36 + _u32(directory, directory.index(b'HEADER') + 8) + 3) & ~3
    size = _u32(directory, directory.index(b'CHANNEL_DATA') + 12)
    fmt = struct.Struct('<I3f' if raw[14] == 1 else '<H3f')
    if size != 8 + _u32(raw, off) * fmt.size or (off + size + 3) & ~3 != end - 4:
        raise ValueError('inconsistent motion block')
    keys = tuple(fmt.iter_unpack(raw[off+4:off+size-4]))
    if keys and (keys[0][0] or keys[-1][0] > _u32(raw, 20)
                 or any(a[0] > b[0] for a, b in pairwise(keys))
                 or not all(math.isfinite(x) for key in keys for x in key)):
        raise ValueError('invalid motion keys')
    return keys


def _bindings(model, stream, index):
    parent = model['skeleton'].rsplit('/', 1)[0]
    skeleton = _read(stream, index, model['skeleton'])
    aliases = defaultdict(set)
    for key, ref in pairwise(skeleton.split(b'\0\1')):
        path = ref.partition(b'\0')[0]
        if key.endswith(b'\0') and path.endswith(b'.anim'):
            anim = path.decode()
            aliases[key[:-1]].add(parent + anim if anim.startswith('/') else anim)
    for field in ('base_graph', 'fly_skill_graph', 'sub_school_graph'):
        path = model.get(field)
        if not path:
            continue
        graph = _read(stream, index, path)
        for node in graph.split(b'\0\1ActionNode\0\0\1')[1:]:
            _, _, tail = node.split(b'\0\0\1', 2)
            name, _, fields = tail.partition(b'\0')
            if not name:
                continue
            if len(aliases[name]) != 1:
                continue
            anim, = aliases[name]
            if anim not in index:
                continue
            # Optional float PlaybackSpeed follows the integer start frame.
            speed = (struct.unpack_from('<f', fields, 8)[0]
                     if fields[:2] == b'\0\2' and fields[6:8] == b'\0\5' else 1.)
            if speed > 0 and math.isfinite(speed):
                yield path, anim, speed, fields, node


def _matches(model, clips, stream, index):
    matches = defaultdict(dict)
    for path, anim, speed, fields, node in _bindings(model, stream, index):
        events = _events(node)
        dest = b'\0\1G_MOTION_DEST_POS\0' in node or b'\0\1USE_DEST_POS\0' in node
        if not events and not dest:
            continue
        raw = _read(stream, index, anim)
        duration = _u32(raw, 20) / 1000 / speed
        for key, (row, cue) in clips.items():
            if not math.isclose(cue['duration'], duration, abs_tol=1e-5):
                continue
            expected = sorted((round(c['ts'] / duration, 4), c['type'], c['data'])
                              for c in cue['cues'] if c['type'] in (5, 104))
            direct = bool(events and events == expected)
            if not direct and not (dest and row.get('attack_move_control') == 1):
                continue
            scale = _scale(fields)
            keys = _keys(raw)
            if len(keys) < 2:
                continue
            points = [(t / 1000 / speed, (x-keys[0][1])*scale[0], (z-keys[0][3])*scale[2])
                      for t, x, _, z in keys]
            peak = max(range(len(points)), key=lambda i: math.hypot(*points[i][1:]))
            _, x, z = points[peak]
            if math.hypot(x, z) < .001:
                continue
            # Last plateau key before the reverse stroke. A terminal
            # translation with no return remains a one-way movement.
            back = returned = None
            if z > 0 and math.hypot(*points[-1][1:]) < .001:
                back = max(t for t, _, v in points if abs(v-z) < .001)
                returned = min(t for t, u, v in points if t > back and math.hypot(u, v) < .001)
            matches[key][anim, speed, scale] = dict(
                graph=path, anim=anim, sha256=sha256(raw).hexdigest(), frames=len(keys),
                duration=duration, scale=scale, peak=(x, z), end=points[-1][1:],
                return_at=back, returned=returned, destination=dest, cue_match=direct)
    return matches


def project(source, stream, index):
    tables = BinTableReader(source)
    schools = dict(tables.read_table('school_show')['rows'])
    models = dict(tables.read_table('model')['rows'])
    owners = {m: school for school, r in schools.items() for m in r['model_id_2']}
    skills = {(row['school'], row.get('skill_id') or row['id']): row
              for _, row in tables.read_table('skill')['rows'] if row.get('school') in schools}
    clips, seen = defaultdict(dict), set()
    for suffix in SUFFIXES:
        for key, _, cue in Shard(source.get_named(PREFIX + suffix)).rows():
            if key in seen:
                raise ValueError('duplicate skill cue')
            seen.add(key)
            no, model = cue['sid'][:2]
            row = skills.get((owners.get(model), no))
            if row and not any('trans' in c for c in cue['cues']):
                clips[model][key] = row, cue
    if (len(schools), len(owners), len(seen)) != (10, 22, ROWS):
        raise ValueError('incomplete TW school timelines')
    rows, counts = {}, Counter()
    for model in sorted(owners):
        matches = _matches(models[model], clips[model], stream, index)
        for key in sorted(clips[model]):
            options = list(matches[key].values())
            options = [r for r in options if r['cue_match']] or options
            if len(options) == 1:
                rows[key] = options[0]
                counts['bound'] += 1
            else:
                counts['ambiguous' if options else 'unbound'] += 1
    return dict(build=BUILD, schools=len(schools), models=len(owners), scanned=len(seen),
                empty_trans=sum(counts.values()), counts=counts, rows=rows)


def generate():
    with reader() as source, source.tar_path.open('rb') as stream:
        with tarfile.open(fileobj=stream, mode='r:', stream=True) as tar:
            index = {m.name.removeprefix('LocalData/Patch/'): (m.offset_data, m.size)
                     for m in tar if m.isfile() and m.name.startswith(CHAR)
                     and m.name.endswith(('.skeleton', '.anim', '.graph'))}
        doc = project(source, stream, index)
    return json.dumps(doc, sort_keys=True, allow_nan=False, separators=(',', ':')).encode() + b'\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    data = generate()
    if args.check:
        if OUTPUT.read_bytes() != data:
            raise SystemExit('TW skill motion projection differs')
    else:
        OUTPUT.write_bytes(data)
    print(sha256(data).hexdigest(), OUTPUT.name)
