"""Compile the four bundled schema snapshots without editing the originals."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'schemas' / 'original'
DEST = ROOT / 'src' / 'generated'
COUNTS = {'common': 7, 'server_common': 8, 'gate_game': 2, 'client_gate': 0}
EMPTY = re.compile(r'(optional bytes \w+ = \d+ \[default = )\];')


def build():
    manifest = {}
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        normalized = base / 'generated'
        normalized.mkdir()
        for name, expected in COUNTS.items():
            source = SOURCE / (name + '.proto')
            raw = source.read_bytes()
            schema, count = EMPTY.subn(r'\1""];', raw.decode())
            if count != expected:
                raise ValueError(f'{source}: expected {expected} fixes, got {count}')
            # Protoc generates absolute imports based on the virtual path.
            schema = schema.replace('import "', 'import "generated/')
            (normalized / source.name).write_text(schema, encoding='utf8')
            manifest[source.name] = {'sha256': hashlib.sha256(raw).hexdigest(),
                                     'empty_bytes_defaults': count}
        subprocess.run(['protoc', '-I.', '--python_out=.',
                        *(f'generated/{file}' for file in manifest)], cwd=base, check=True)
        DEST.mkdir(parents=True, exist_ok=True)
        for name in COUNTS:
            shutil.copyfile(normalized / f'{name}_pb2.py', DEST / f'{name}_pb2.py')
    (SOURCE.parent / 'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
    print('Generated 4 protobuf modules. Normalized 17 empty bytes defaults.')


if __name__ == '__main__':
    build()
