"""Body-specific TW animation evidence, never a relocation instruction."""
from functools import cache
from hashlib import sha256
import json

from hjyy.config import ROOT
from .tables import BUILD, TableError, _freeze, unique

FILE = ROOT / 'data/tw_cutscene_motion.json'
DIGEST = 'a719cec79195b7e0b68edec7c7cf192375b1ca2c2e5e503a2b51164306dd91fa'


@cache
def index():
    if FILE.resolve() != FILE:
        raise TableError('cutscene_motion', reason='redirected_source')
    raw = FILE.read_bytes()
    if sha256(raw).hexdigest() != DIGEST:
        raise TableError('cutscene_motion', reason='file_checksum')
    doc = json.loads(raw, object_pairs_hook=unique)
    if doc['build'] != BUILD or len(doc['movies']) != 2092:
        raise TableError('cutscene_motion', reason='invalid_projection')
    return _freeze(doc)


def branches(number, body):
    """Return (event, main actor) pairs in playback order, exact matches only."""
    data = index()
    movie = data['movies'].get(str(number))
    if not movie:
        return ()
    result = []
    for event in movie['branches']:
        if event['body'] is not None and event['body'] != body:
            continue
        graph = data['graphs'][event['graph']]
        if graph and (actor := graph['timelines'].get(event['name'])):
            result.append((event, actor))
    return tuple(result)
