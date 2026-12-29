"""TW CutsceneManager.init_events and processor/StartTimeline.istart.

Condition is base.body_type. TimelineBase._OnSetModelData reads entityID=0
and _ConvertPosition offsets only PositionType 1. The Director's MainPoseCtrl
is distinct from the model's mode. Keep both, including absent attributes.
"""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from scripts.inspect_tw_archive import eval_pyc_table_module, reader, standard
from scripts.prepare_tw_jump_motion import _read, graph_nodes
from hjyy.services.tables import BUILD

OUTPUT = ROOT / 'data/tw_cutscene_motion.json'
PREFIX = 'hexm/client/data/cutscene/scene'


def _point(pos):
    if len(pos) not in (2, 3) or not all(math.isfinite(x) for x in pos):
        raise ValueError('invalid timeline point')
    return pos


def _timeline(tree):
    actor, = (json.loads(n.fields['Data']) for n in tree.walk()
              if n.tag == 'ModelData' and n.fields['EntityID'] == 0)
    if actor['entityID'] != 0:
        raise ValueError('inconsistent main actor')
    tracks = [n for n in tree.walk() if n.tag == 'Track']
    director, = (n.fields for n in tracks if n.fields['Type'] == 'Director')
    frames = []
    for track in tracks:
        if track.fields['Type'] != 'Motion' or track.fields.get('EntityID', 0) != 0:
            continue
        for key in track.children:
            if key.tag == 'KeyFrame':
                d = key.fields
                frames.append(dict(time=d.get('Time', 0), yaw=d.get('Yaw'),
                                   yaw_mode=d.get('YawMode'),
                                   position=_point(list(map(float, d['Position'].split())))))
    return dict(position=_point(actor['position']), yaw=actor['yaw'], mode=actor['mode'],
                pose_ctrl=director.get('MainPoseCtrl'), restore=director.get('MainPoseCtrl') == 2,
                position_type=director.get('PositionType'), hide=director.get('HidePlayer', False),
                motion=frames)


def _graph(raw):
    timelines = {}
    for node in graph_nodes(raw):
        if node.fields.get('Type') == 'TimelineNode':
            name = str(node.fields['Name'])
            if name in timelines:
                raise ValueError('ambiguous timeline name')
            timelines[name] = _timeline(node)
    return dict(sha256=sha256(raw).hexdigest(), timelines=timelines)


def project(source, stream, index):
    movies, graphs = {}, {}
    for path in sorted(standard.module_paths()):
        if not path.startswith(PREFIX):
            continue
        no = path[len(PREFIX):-3]
        rows = eval_pyc_table_module(source.load_module_code(path), path, path)['rows']
        events = dict(rows)['events']
        branches, poses = [], []
        for time, event, *args in events:
            if event == 'StartTimeline':
                graph, name, _, *body = args
                if graph not in graphs:
                    graphs[graph] = _graph(_read(stream, index, graph)) if graph in index else None
                branches.append(dict(time=time, body=body[0] if body else None,
                                     graph=graph, name=str(name)))
            elif event == 'CreateSelf':
                poses.append(dict(time=time, event=event, position=_point(args[1]), yaw=args[2]))
            elif event == 'SetPlayerPos':
                poses.append(dict(time=time, event=event, position=_point(args[1]), yaw=args[0]))
            # AnimChar/CreateChar graphs drive named actors, not Timeline ModelData.
            for arg in args:
                if isinstance(arg, str) and arg.endswith('.graph') and arg not in graphs:
                    graphs[arg] = _graph(_read(stream, index, arg)) if arg in index else None
        movies[no] = dict(end=max(e[0] for e in events if e[1] == 'End'),
                          branches=branches, poses=poses)
    if len(movies) != 2092:
        raise ValueError('incomplete TW cutscenes')
    return dict(build=BUILD, movies=movies, graphs=graphs)


def generate():
    with reader() as source, source.tar_path.open('rb') as stream:
        with tarfile.open(fileobj=stream, mode='r:', stream=True) as tar:
            index = {m.name.removeprefix('LocalData/Patch/'): (m.offset_data, m.size)
                     for m in tar if m.isfile() and m.name.endswith('.graph')}
        doc = project(source, stream, index)
    return json.dumps(doc, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode() + b'\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    result = generate()
    if parser.parse_args().check:
        if OUTPUT.read_bytes() != result:
            raise SystemExit('cutscene projection mismatch')
    else:
        OUTPUT.write_bytes(result)
    print(sha256(result).hexdigest(), OUTPUT.name)
