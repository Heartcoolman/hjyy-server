"""Checked timing data for server-owned TW combat animations (63.1.1.79).

common/datam_misc.get_skill_cue_sys_d:165 uses (skill, model, variant)
then (skill, model). SyncSkillBeginInfo:167–176 carries g_random_noratk.
SyncServerSkill.do_skill:195–206 selects that animation and registers the
hit and field cues if the client is an arbiter. Local PvE uses no client
arbiter and judges geometry on the authoritative clock.
"""
from functools import cache
from hashlib import sha256
import json

from hjyy.config import ROOT
from .tables import BUILD, TableError, _freeze, unique

FILE = ROOT / 'data/tw_dungeon_skill_cues.json'
DIGEST = '272ed77b2af814bd97ecf5269298e4207f2168194e5a1f326c887abd0507522a'
HIT, MAGIC = 104, 5  # common/consts/cue_consts.py:39,18


@cache
def _load():
    if FILE.resolve() != FILE:
        raise TableError('skill_cues', reason='redirected_source')
    data = FILE.read_bytes()
    if sha256(data).hexdigest() != DIGEST:
        raise TableError('skill_cues', reason='file_checksum')
    doc = json.loads(data, object_pairs_hook=unique)
    if (doc['build'] != BUILD or doc['table'] != 'skill_cues' or doc['count'] != 62344
            or len(doc['shards']) != 7 or sum(src['count'] for src in doc['shards']) != doc['count']
            or doc['translations'] != 89382):
        raise TableError('skill_cues', reason='invalid_projection')
    # Keep the unprojected animations out of hit/field lookup. Freeze their
    # vectors only when a server-approved player skill actually needs them.
    return _freeze(doc['rows']), doc['motion']


def records():
    return _load()[0]


def timeline(skill_id, model_id, variant=0, *, motion=False):
    key = f'{skill_id}_{model_id}'
    rows, extras = _load()
    for candidate in ((f'{key}_{variant}', key) if variant >= 0 else (key,)):
        if clip := rows.get(candidate):
            return clip
        if motion and candidate in extras:
            duration, trans = extras[candidate]
            return _freeze(dict(duration=duration, trans=trans))


def monster_clip(tw, template, skill_id, *, stage=1, variant=0):
    """Prefer the active boss_stage model. Never borrow another monster's clip."""
    model = tw.get('monsters_show', template)['model_id']
    stages = tw.rows.get('boss_stage', {}).get(template, {}).get('stages', ())
    if 1 <= stage <= len(stages):
        clip = timeline(skill_id, stages[stage - 1][0], variant)
        if clip:
            return clip
    return timeline(skill_id, model, variant)
