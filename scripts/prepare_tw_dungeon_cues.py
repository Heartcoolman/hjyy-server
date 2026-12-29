"""Reproduce TW combat timelines and all seven shards' animation translations."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from struct import Struct
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
sys.dont_write_bytecode = True

from scripts.inspect_tw_archive import eval_pyc_table_module, pyc_tool, reader
from hjyy.services.dungeon import SUPPORTED_SPACENOS
from hjyy.services.monsters import positive_skills
from hjyy.services.tables import BUILD
from hjyy.services.tw_data import TwData

OUTPUT = ROOT / 'data/tw_dungeon_skill_cues.json'
# The split is ordered by lexicographic SID, not by the HD file names.
PREFIX = 'LocalData/Patch/HD/QZDLDSDODOI3DZQIDIQZI3Z'
SUFFIXES = '@_`ZXID'
ROWS = 62344
TRANSLATIONS = 89382
_U16, _I32, _U32, _F32 = map(Struct, ('<H', '<i', '<I', '<f'))
_COLUMNS = ('duration', 'wait_client', 'sid', 'cues', 'min_duration')


class Shard:
    """Read pool offsets, typed values and row columns. No client code is executed."""

    def __init__(self, raw):
        data = self.data = zlib.decompress(raw[4:])
        if len(data) != _U32.unpack_from(raw)[0] or _U32.unpack_from(data, len(data) - 4)[0] != 2:
            raise ValueError('wrong skill cue envelope')
        # The offset vector starts with the offsets of the first four
        # column-name strings. Its last offset points to the column directory.
        pool_start = data.index(b'\x01\x08\x00duration\x01\x0b\x00wait_client')
        self.end = data.rindex(b''.join(_U32.pack(i) for i in (0, 11, 25, 31)))
        offsets = [item[0] for item in _U32.iter_unpack(data[self.end:-4])]
        self.pool = []
        self.at = pool_start
        for offset in offsets[:-1]:
            if self.at != pool_start + offset:
                raise ValueError('bad MHexData pool offset')
            self.pool.append(self.value())
        if self.at != pool_start + offsets[-1] or self.number(_U16) != len(_COLUMNS):
            raise ValueError('bad MHexData directory')
        for column in _COLUMNS:
            if self.value() != column or self.data[self.at] != 0:
                raise ValueError('unexpected MHexData column')
            self.at += 1

    def number(self, fmt):
        value = fmt.unpack_from(self.data, self.at)[0]
        self.at += fmt.size
        return value

    def value(self):
        tag = self.data[self.at]
        self.at += 1
        if tag == 128:
            return self.pool[self.number(_U16)]
        if tag == 1:
            size = self.number(_U16)
            self.at += size
            return self.data[self.at-size:self.at].decode()
        if tag == 2:
            return self.number(_I32)
        if tag == 3:
            return self.number(_F32)
        if tag == 4:
            return {self.value(): self.value() for _ in range(self.number(_U16))}
        if tag == 5:
            return tuple(self.value() for _ in range(self.number(_U16)))
        if tag in (8, 9):
            return tag == 9
        raise ValueError(f'unsupported MHexData tag {tag}')

    def rows(self):
        keys = {x for x in self.pool if type(x) is str}
        while self.at < self.end:
            offset = self.at
            size = self.number(_U16)
            row = {_COLUMNS[self.number(_U16)]: self.value() for _ in range(size)}
            sid = row['sid']
            key = '_'.join(map(str, sid))
            if (len(row) != size or len(sid) not in (2, 3) or key not in keys
                    or not all(type(value) is int for value in sid)
                    or type(row['wait_client']) is not bool or row['duration'] <= 0
                    or any(not 0 <= cue['ts'] <= row['duration'] for cue in row['cues'])):
                raise ValueError(f'invalid skill cue {key}')
            yield key, offset, row
        if self.at != self.end:
            raise ValueError('bad skill cue boundary')


def _declaration(source, name, variable):
    path = f'hexm/client/data/{name}.py'
    code = source.load_module_code(path)
    if code.filename.decode() != path or code.name != b'<module>':
        raise ValueError('wrong cue loader')
    parsed = eval_pyc_table_module(code, name, pyc_tool.module_to_relpath(path))
    return dict(parsed['rows'])[variable]['skill_cues']


def _pairs(tw):
    """Real reachable actor models and declared positive skills, including summons."""
    spaces = set(SUPPORTED_SPACENOS)
    for scene in SUPPORTED_SPACENOS:
        spaces.update(tw.get('scene_info', scene).get('child_ins_no', ()))
    monsters = {row['monster_no'] for scene in spaces
                for row in tw.rows[f'spaces.s{scene}.monster'].values()}
    summons = {}
    for point in tw.rows['hit_points'].values():
        if point.get('csw_type') == 1 and point.get('csw_no'):
            summons.setdefault(point['skill_id'], set()).add(point['csw_no'])
    pairs, visited = set(), set()
    while monsters:
        no = monsters.pop()
        if no in visited:
            continue
        visited.add(no)
        spec = tw.get('monsters', no)
        model = tw.get('monsters_show', no)['model_id']
        stages = tw.rows['boss_stage'].get(no, {}).get('stages', ())
        for skill in positive_skills(spec, tw.get('proto_monsters', spec['prototype_id'])):
            pairs.add((skill, model))
            pairs.update((skill, key) for key, _ in stages)
            monsters.update(summons.get(skill, set()))
    for row in tw.rows['skill_panel'].values():
        models = tw.get('school_show', row['school_id'])['model_id_2']
        skills = [row['default_skill']]
        combo = set()
        while skills:
            skill = skills.pop()
            if not skill or skill in combo:
                continue
            combo.add(skill)
            pairs.update((skill, model) for model in models)
            spec = tw.rows['skill'].get(f'{skill}_1', {})
            skills.append(spec.get('combo'))
            # SkillUseHelper:481–513 chooses a variant before reporting
            # a cast. On-start is (mode,id), on-end is (id,seconds).
            if change := spec.get('skill_change_on_start'):
                skills.append(change[1])
            if change := spec.get('skill_change_on_end'):
                skills.append(change[0])
    return pairs


def generate():
    pairs = _pairs(TwData.load())
    result, motion, shards, seen = {}, {}, [], set()
    translated = 0
    with reader() as source:
        split = _declaration(source, 'py2cpp_split', 'split')
        if (_declaration(source, 'py2cpp', 'targets') != (6, 'str')
                or split['method'] != 1 or split['num'] != len(SUFFIXES)
                or len(split['indexes']) + 1 != len(SUFFIXES)):
            raise ValueError('unexpected skill_cues split definition')
        for index, suffix in enumerate(SUFFIXES):
            name = PREFIX + suffix
            raw = source.get_named(name)
            keys = []
            for key, offset, row in Shard(raw).rows():
                if key in seen:
                    raise ValueError(f'duplicate skill cue {key}')
                seen.add(key)
                keys.append(key)
                # Cumulative model-local XYZ at the cue, including markers
                # without data (type 0). Never sum the samples or sort ties.
                trans = [(c['ts'], c['type'], c['trans']) for c in row['cues'] if 'trans' in c]
                if any(len(xyz) != 3 or any(type(v) not in (int, float) for v in xyz)
                       for _, _, xyz in trans):
                    raise ValueError(f'invalid translation {key}')
                translated += len(trans)
                if row['sid'][:2] not in pairs:
                    # Do not turn an unreviewed animation into a combat timeline.
                    if trans:
                        motion[key] = [row['duration'], trans]
                    continue
                # cue_consts.py:18/39/43. Keep source order and repeated hits.
                record = {k: row[k] for k in ('duration', 'wait_client', 'min_duration') if k in row}
                record['source'] = [index, offset]
                record['trans'] = trans
                record['events'] = [(c['ts'], c['type'], c['data']) for c in row['cues']
                                    if c['type'] in (5, 104)]
                ends = [c['ts'] for c in row['cues'] if c['type'] == 105]
                if ends:
                    record['end'] = max(ends)
                if any(b[0] < a[0] for a, b in zip(record['events'], record['events'][1:])):
                    raise ValueError(f'nonmonotonic animation cues {key}')
                result[key] = record
            if ((index and min(keys) <= split['indexes'][index - 1])
                    or (index < len(split['indexes']) and max(keys) != split['indexes'][index])):
                raise ValueError('skill_cues split boundary mismatch')
            shards.append(dict(name=name, sha256=sha256(raw).hexdigest(), count=len(keys)))
    if len(seen) != ROWS or translated != TRANSLATIONS:
        raise ValueError('incomplete skill_cues')
    doc = dict(build=BUILD, table='skill_cues', count=len(seen), shards=shards, rows=result,
               motion=motion, translations=translated)
    return json.dumps(doc, sort_keys=True, separators=(',', ':'), allow_nan=False).encode() + b'\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    data = generate()
    if OUTPUT.resolve() != OUTPUT:
        raise ValueError('redirected cue projection')
    if not args.check and not OUTPUT.exists():
        with OUTPUT.open('xb') as file:
            file.write(data)
    if OUTPUT.read_bytes() != data:
        raise ValueError('existing projection differs, refusing to overwrite')
    print(f'{BUILD} {ROWS} rows, {len(json.loads(data)["rows"])} projected, sha256={sha256(data).hexdigest()}')
