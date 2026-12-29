"""Verified TW qfly projection. Runtime tables use HD float32 coordinates."""
from functools import cache
from hashlib import sha256
import json
import struct

from hjyy.config import ROOT
from .tables import BUILD, TableError, _freeze, position, unique

FILE = ROOT / 'data/tw_navigation.json'
DIGEST = 'f9db408ebd54be1a862d5326d1d4b0f3cbf193a50d4496d0855cdcd7353626b1'


@cache
def load():
    if FILE.resolve() != FILE:
        raise TableError('navigation', reason='redirected_source')
    raw = FILE.read_bytes()
    if sha256(raw).hexdigest() != DIGEST:
        raise TableError('navigation', reason='file_checksum')
    doc = json.loads(raw, object_pairs_hook=unique)
    digest = doc.pop('sha256')
    content = json.dumps(doc, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()
    if (doc['build'] != BUILD or digest != sha256(content).hexdigest()
            or len(doc['edges']) != doc['counts']['authorized_scenes']
            or sum(map(len, doc['edges'].values())) != doc['counts']['authorized']):
        raise TableError('navigation', reason='invalid_projection')
    return _freeze(doc)


def wire(xyz):
    return struct.pack('<3f', *xyz)


def directed(tw, scene):
    """Join the exact directed graph to this generation's typed No=2 table."""
    rows = load()['edges'].get(str(scene), ())
    points = tw.rows.get(f'spaces.s{scene}.navipoint', {})
    directions = {(r['nodes'], r['choice']) for r in rows}
    # JumpDes has no node IDs. If two source nodes coincide and just one
    # has a return arc, its reverse would also authorize the one-way arc
    # backwards. Fail closed for that indistinguishable wire destination.
    ambiguous = {(wire(r['dest']), wire(r['start']), r['choice']) for r in rows
                 if (r['nodes'][::-1], r['choice']) not in directions}
    for row in rows:
        start, end = wire(row['start']), wire(row['dest'])
        if (start, end, row['choice']) in ambiguous:
            continue
        for serial in row['nav']:
            point = points.get(serial, {})
            a, b = point.get('position'), point.get('qinggong_coordinate')
            choice = point.get('qinggong_choice')
            if (point.get('No') != 2 or point.get('serial_id') != serial
                    or not position(a) or not position(b)
                    or (choice is not None and type(choice) is not int)
                    or (choice or 0) != row['choice']):
                continue
            if (wire(a), wire(b)) == (start, end):
                yield serial, a, b, choice
            elif (wire(b), wire(a)) == (start, end):
                yield serial, b, a, choice


def curve(body, model, graph, choice):
    data = load()['models'].get(str(model))
    if (data and (data['school'], data['body'], data['graph'])
            == (body.school, body.body_type, graph)):
        return data['choices'].get(str(choice))
