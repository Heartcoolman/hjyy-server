"""Build a compact, offline TW scene -> iworld -> SEBD verification index.

Digests cover archived bytes including compression headers. Transforms and
bounds stay in the authenticated world instead of duplicating the mesh in Git.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import struct
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from scripts.inspect_tw_archive import BinTableReader, reader
from hjyy.services import ground_motion as ground
from hjyy.services.tables import BUILD

OUTPUT = ground.FILE
SEASONS = ('spring', 'summer', 'autumn', 'winter')


def _world(row, index):
    name = row.get('resources')
    if not name:
        return None
    # All seasonal maps in this build select the same season in every interval.
    if 'iworld_change' in row:
        season, = set(row['iworld_change'])
        name += '_' + SEASONS[season-1]
    path = f'Worlds/{name}.iworld.bin'
    return path if path in index else None


def _asset(stream, index, name):
    offset, size = index[name]
    stream.seek(offset)
    raw = stream.read(size)
    if len(raw) != size:
        raise ValueError('truncated archive')
    return ground.unpack(raw), [offset, size, sha256(raw).hexdigest()]


def _landscape(raw):
    if raw[:12] != b'.MESSIAH\x02\0\0\0':
        raise ValueError('unknown landscape')
    x, z, u, v, width = struct.unpack_from('<4Hf', raw, 20)
    if not math.isfinite(width) or width <= 0 or len(raw) != 36 + x*z*(4+4*(u+1)*(v+1)):
        raise ValueError('invalid landscape dimensions')
    return x, z, u, v, width


def project(source, stream, index):
    tables = BinTableReader(source)
    scenes = dict(tables.read_table('scene_info')['rows'])
    maps = dict(tables.read_table('map')['rows'])
    if len(scenes) != 1182 or len(maps) != 92:
        raise ValueError('incomplete TW maps')
    paths = {no: _world(row, index) for no, row in maps.items()}
    worlds, assets = {}, {}
    # Include all full-detail worlds, even those referenced only by map variants.
    for path in sorted(k for k in index if k.startswith('Worlds/')
                       and k.endswith('.iworld.bin') and not k.endswith(
                           ('_2gmem.iworld.bin', '_high_lowmem.iworld.bin'))):
        raw, entry = _asset(stream, index, path)
        layers, kinds = Counter(), Counter()
        refs = set()
        for body in ground.bodies(raw):
            layers[body.layer] += 1
            if body.enabled:
                refs.add(body.shape)
        landscape = sorted(set(ground.landscapes(raw)))
        for uid in sorted(refs.union(landscape)):
            if uid not in assets:
                data, meta = _asset(stream, index, uid[:2] + '/' + uid)
                if uid in landscape:
                    assets[uid] = [*meta, 'landscape', *_landscape(data)]
                else:
                    layout = ground.shape_layout(data)
                    if layout[0] == 'mesh':
                        ground.mesh(data, layout)
                    assets[uid] = [*meta, *layout[:3]]
            kinds[assets[uid][3]] += 1
        worlds[path] = dict(file=entry, layers=layers, kinds=kinds, landscape=landscape,
                            refs_sha256=sha256(''.join(sorted(refs)).encode()).hexdigest())
    return dict(build=BUILD, worlds=worlds, assets=assets,
                maps={no: dict(resources=row.get('resources'), world=paths[no])
                      for no, row in maps.items()},
                scenes={no: row['map_no'] for no, row in scenes.items()},
                controller=dict(StepOffset=.7, MaxSlope=.75, SupportedDelta=.1),
                steps={no: row['max_step_offset'] for no, row in scenes.items()
                       if 'max_step_offset' in row})


def generate():
    with reader() as source, source.tar_path.open('rb') as stream:
        with tarfile.open(fileobj=stream, mode='r:', stream=True) as tar:
            index = {m.name.removeprefix('LocalData/Patch/'): (m.offset_data, m.size)
                     for m in tar if m.isfile() and m.name.startswith('LocalData/Patch/')}
        doc = project(source, stream, index)
    return json.dumps(doc, sort_keys=True, allow_nan=False, separators=(',', ':')).encode() + b'\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    result = generate()
    if parser.parse_args().check:
        if OUTPUT.read_bytes() != result:
            raise SystemExit('ground projection mismatch')
    else:
        OUTPUT.write_bytes(result)
    print(sha256(result).hexdigest(), OUTPUT.name)
