"""Export every TW 63.1.1.79 HD dynamic_airwall table, without running client code."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
sys.dont_write_bytecode = True

from scripts.inspect_tw_archive import BinTableReader, reader
from hjyy.services.tables import BUILD

OUTPUT = ROOT / 'data/tw_dynamic_airwalls.json'


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def generate():
    scenes = {}
    # The .pyc directory also has stale and empty tables. Use the same HD
    # MANIFEST and typed columns as the locked dungeon and arena tables.
    with reader() as source:
        tables = BinTableReader(source)
        for name in sorted(tables.targets):
            if not (name.startswith('spaces.s') and name.endswith('.dynamic_airwall')):
                continue
            scene = int(name.split('.')[1][1:])
            rows = tables.read_table(name)['rows']
            if (not rows or scene in scenes or len(dict(rows)) != len(rows)
                    or any(type(k) is not int or k != row['serial_id'] for k, row in rows)):
                raise ValueError(f'invalid airwall table {name}')
            scenes[scene] = dict(rows)
    rows = [r for table in scenes.values() for r in table.values()]
    counts = dict(tables=len(scenes), rows=len(rows),
                  loaded=sum(r.get('is_loaded') == 1 for r in rows),
                  # Reproduce the earlier width-present, missing-flag-on estimate
                  # separately. Never write those assumptions into the source rows.
                  width_default_on=sum('width' in r and r.get('is_loaded', 1) == 1 for r in rows))
    if counts != dict(tables=474, rows=7035, loaded=3873, width_default_on=3565):
        raise ValueError(f'incomplete TW airwalls {counts}')
    # One scene per line permits delayed JSON decoding and O(1) scene lookup.
    lines = [encode(str(scene)) + b':' + encode(scenes[scene]) for scene in sorted(scenes)]
    payload = b',\n'.join(lines)
    header = dict(build=BUILD, counts=counts, sha256=sha256(payload).hexdigest())
    return encode(header)[:-1] + b',"scenes":{\n' + payload + b'\n}}\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    raw = generate()
    if args.check:
        if OUTPUT.read_bytes() != raw:
            raise SystemExit('TW airwall projection differs')
    else:
        OUTPUT.write_bytes(raw)
    print(sha256(raw).hexdigest(), OUTPUT.name)
