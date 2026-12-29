"""Static TW 63.1.1.79 qfly projection. No client code or assets are installed.

StateNavigating._use_fly_navigate:1643 and __fly_anim:1406–1436 select
qinggong_choice, face the destination and play qfly with G_MOTION_DEST_POS.
Only nav_diagram supplies direction. TaskNavigate:172–182 supplies the
independent No=2 endpoint witness. SyncMainPlayer:42–69 brackets local motion.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import struct
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from scripts.inspect_tw_archive import BinTableReader, eval_pyc_table_module, pyc_tool, reader, standard
from scripts.prepare_tw_jump_motion import PREFIX, _read, _u32
from scripts.prepare_tw_skill_motion import _keys
from hjyy.services.tables import BUILD, position

OUTPUT = ROOT / 'data/tw_navigation.json'
SPACES = 'hexm/client/data/spaces/'


def _rows(source, path):
    name = Path(path).stem
    module = source.load_module_code(path)
    return eval_pyc_table_module(module, name, pyc_tool.module_to_relpath(path))['rows']


def _routes(source, scenes):
    files = defaultdict(dict)
    for path in standard.module_paths():
        if path.startswith(SPACES) and path.endswith(('/nav_data.py', '/navipoint.py')):
            scene, name = path.removeprefix(SPACES + 's').split('/')
            files[int(scene)][name[:-3]] = path
    counts, edges = Counter(), {}
    for scene, paths in sorted(files.items()):
        witness = defaultdict(list)
        if 'navipoint' in paths:
            counts['navipoint'] += 1
            for serial, row in _rows(source, paths['navipoint']):
                if row.get('No') != 2:
                    continue
                a, b = row.get('position'), row.get('qinggong_coordinate')
                flag = row.get('qinggong_choice', 0)
                if (row.get('serial_id') == serial and position(a) and position(b)
                        and a != b and type(flag) is int and flag in range(5)):
                    witness[a, b, flag].append(serial)
                    witness[b, a, flag].append(serial)
        if 'nav_data' not in paths:
            continue
        nav = dict(_rows(source, paths['nav_data']))
        version = nav.get('_version', 1)
        if version not in (1, 2):
            raise ValueError('unknown nav_data version')
        counts[f'v{version}'] += 1
        points = nav['nav_points']
        nonzero = 0
        rows = []
        for origin, adjacent in sorted(nav['nav_diagram'].items()):
            for target, (_, flag) in sorted(adjacent.items()):
                # An empty choice in nav_diagram has the client's default 0.
                if flag == '':
                    flag = 0
                    counts['empty_choice'] += 1
                if type(flag) is not int or flag not in range(5) or scene not in scenes:
                    continue
                a, b = points[origin][0], points[target][0]
                if a == b:
                    counts['zero'] += 1
                    continue
                nonzero += 1
                serials = witness.get((a, b, flag))
                if not serials:
                    counts['unmatched'] += 1
                    continue
                rows.append(dict(nodes=(origin, target), nav=sorted(serials),
                                 start=a, dest=b, choice=flag))
        counts['nonzero'] += nonzero
        counts['scenes'] += bool(nonzero)
        if rows:
            edges[str(scene)] = rows
            counts['authorized'] += len(rows)
    counts['authorized_scenes'] = len(edges)
    counts['gaps'] = counts['zero'] + counts['unmatched']
    if (counts['v1'] + counts['v2'], counts['navipoint']) != (1157, 1181):
        raise ValueError('incomplete TW navigation scan')
    return edges, counts


def _graph(raw):
    """Decode the typed breadth-first graph tree, retaining repeated Input/Cue order."""
    if raw[:4] != b'\xc1YA\r' or _u32(raw, 4) != len(raw):
        raise ValueError('unknown graph header')
    names = raw[13:].split(b'\0', raw[12])
    at = len(raw) - len(names.pop()) + 1
    cursor = _u32(raw, at) + 12
    at += 8
    count = (raw[at] & 127) | (raw[at+1] << 7)
    at += 2
    if cursor != at + 2 * count:
        raise ValueError('invalid graph directory')
    nodes = [{} for _ in range(count)]
    child = 1
    for i, node in enumerate(nodes):
        name, size = raw[at+2*i:at+2*i+2]
        tag = raw[cursor:cursor+2]
        cursor += 2
        if tag == b'\0\1':
            stop = raw.index(0, cursor)
            value = raw[cursor:stop].decode()
            cursor = stop + 1
        else:
            fmt = {b'\0\2': '<i', b'\0\3': '<?', b'\0\5': '<f'}[tag]
            value, = struct.unpack_from(fmt, raw, cursor)
            cursor += struct.calcsize(fmt)
        node.update(key=names[name].decode(), value=value, children=nodes[child:child+size])
        child += size
    if cursor != len(raw) or child != count or nodes[0]['key'] != 'Root':
        raise ValueError('invalid graph tree')
    return nodes[0]


def _children(node, key='Input'):
    return [c for c in node['children'] if c['key'] == key]


def _fields(node):
    return {c['key']: c['value'] for c in node['children'] if not c['children']}


def _selectors(node, in_flight=False):
    fields = _fields(node)
    if fields.get('Type') == 'BlendTree':
        in_flight = fields['Name'] == 'qfly'
    if in_flight and fields.get('Type') == 'InputSelector':
        yield node
    for child in _children(node):
        yield from _selectors(child, in_flight)


def _actions(graph):
    selector, = _selectors(_graph(graph))
    branches = _children(selector)
    variable = _fields(branches.pop())
    if (len(branches) != 5 or _fields(selector).get('SelectType') != 'param'
            or variable.get('VariableName') != 'qinggong_choice'):
        raise ValueError('unknown qfly selector')
    for branch in branches:
        action, dest = _children(branch)
        node = _fields(action)
        if (_fields(branch).get('Type') != 'ActionMotionCtrl' or _fields(branch).get('ScaleY')
                or _fields(dest).get('VariableName') != 'G_MOTION_DEST_POS'
                or node.get('Type') != 'ActionNode' or not node.get('ApplyMotionToEntity')
                or node.get('StartTime') or node.get('BeginTime')):
            raise ValueError('unsupported qfly controller')
        # common/consts/cue_consts.py:43 CUE_SKILL_END, not the editor EndTime.
        cue, = (c['TimePer'] for c in map(_fields, _children(action, 'Cue')) if c['Type'] == 105)
        yield node, cue


def _animation(skeleton, parent, name):
    # As for paid jumps, model-local skeleton entries override inherited aliases.
    refs = skeleton.split(b'\0\1' + name.encode() + b'\0\0\1')[1:]
    bindings = {ref.partition(b'\0')[0].decode() for ref in refs
                if ref.partition(b'\0')[0].endswith(b'.anim')}
    local = {parent + s for s in bindings if s.startswith('/')}
    path, = local or bindings  # missing/ambiguous bindings abort the entire projection
    return path


def _curve(raw, node, cue):
    keys = _keys(raw)
    speed = node.get('PlaybackSpeed', 1.)
    scale = tuple(map(float, node.get('MotionScale', '1 1 1').split()))
    if (len(keys) < 2 or len(scale) != 3 or not 0 < cue <= node.get('EndTime', 1.)
            or not all(math.isfinite(x) and x > 0 for x in (*scale, speed))):
        raise ValueError('unsupported qfly motion')
    duration = _u32(raw, 20) / 1000
    end = duration * cue / speed
    # Some clips have a second key at t=0. Use the last value at that stamp.
    motion = {ms: (x, y, z) for ms, x, y, z in keys}
    x0, y0, z0 = motion[0]
    forward = (keys[-1][3] - z0) * scale[2]
    if forward <= 0:
        raise ValueError('missing forward motion')
    frames = [(ms / 1000 / speed, (z-z0)*scale[2]/forward, (x-x0)*scale[0], (y-y0)*scale[1])
              for ms, (x, y, z) in motion.items()]
    # First key of the terminal hold, bounded by the actual end event for
    # clips with residual root drift. Never use a transient apex as arrival.
    i = len(frames) - 1
    while i and math.dist(frames[i-1][1:], frames[-1][1:]) < 1e-6:
        i -= 1
    return dict(anim=node['AnimName'], sha256=sha256(raw).hexdigest(), duration=duration,
                play_speed=speed, motion_scale=scale, time_per=cue, forward=forward,
                reach_dest_sec=min(frames[i][0], end), end_sec=end, frames=frames)


def _models(tables, stream, index):
    schools = tables.read_table('school_show')['rows']
    models = dict(tables.read_table('model')['rows'])
    result = {}
    for school, show in schools:
        for body, model in zip(show['bodytype'], show['model_id_2'], strict=True):
            cfg = models[model]
            graph = _read(stream, index, cfg['navigation_fly_graph'])
            skeleton = _read(stream, index, cfg['skeleton'])
            parent = cfg['skeleton'].rsplit('/', 1)[0]
            choices = {}
            for choice, (node, cue) in enumerate(_actions(graph)):
                path = _animation(skeleton, parent, node['AnimName'])
                choices[str(choice)] = dict(path=path, **_curve(_read(stream, index, path), node, cue))
            result[str(model)] = dict(school=school, body=body, graph=cfg['navigation_fly_graph'],
                                      graph_sha256=sha256(graph).hexdigest(), choices=choices)
    if len(schools) != 10 or len(result) != 22:
        raise ValueError('incomplete TW qfly models')
    return result


def _encode(doc):
    return json.dumps(doc, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()


def generate():
    with reader() as source, source.tar_path.open('rb') as stream:
        tables = BinTableReader(source)
        edges, counts = _routes(source, dict(tables.read_table('scene_info')['rows']))
        with tarfile.open(fileobj=stream, mode='r:', stream=True) as tar:
            index = {m.name.removeprefix('LocalData/Patch/'): (m.offset_data, m.size)
                     for m in tar if m.isfile() and m.name.startswith(PREFIX)
                     and m.name.endswith(('.skeleton', '.anim', '.graph'))}
        models = _models(tables, stream, index)
    doc = dict(build=BUILD, counts=counts, edges=edges, models=models)
    doc['sha256'] = sha256(_encode(doc)).hexdigest()
    return _encode(doc) + b'\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    data = generate()
    if args.check:
        if OUTPUT.read_bytes() != data:
            raise SystemExit('TW navigation projection differs')
    else:
        OUTPUT.write_bytes(data)
    print(sha256(data).hexdigest(), OUTPUT.name)
