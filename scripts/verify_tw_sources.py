"""Read-only match of local raw samples against the user's backup. No client code is loaded."""
import argparse
import ast
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import tarfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PATCH = 'LocalData/Patch/'
LIST = 'patch_list_android_best_op.txt'


def audit(research, backup):
    # Treat the research script as text. No imports from the research or device tree.
    tree = ast.parse((research / 'tools/pull_net_scripts.py').read_text())
    modules, = [ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                and isinstance(n.targets[0], ast.Name) and n.targets[0].id == 'CORE_MODULES']
    index = json.loads((research / 'exported_tw_data/tw_module_index.json').read_bytes())
    paths, reverse = index['path_to_key'], index['key_to_meta']
    if (index['build'] != '63.1.1.79' or len(paths) != len(reverse)
            or any(reverse[key][0] != path for path, key in paths.items())):
        raise ValueError('Review the complete module index')
    names = {m: m.replace('/', '__') for m in modules}
    raw = {m: (research / 'decoded/raw' / (n + '.raw')).read_bytes() for m, n in names.items()}
    by_digest = {hashlib.sha256(data).digest(): m for m, data in raw.items()}
    with ZipFile(backup / 'base.apk') as apk:
        overrides = {name.removeprefix('assets/bairimeng/'): apk.read(name)
                     for name in apk.namelist() if name.startswith('assets/bairimeng/')
                     and not name.endswith('/')}
    manifest = (backup / 'verify' / PATCH / LIST).read_bytes()
    entries = json.loads(manifest)
    expected = {}
    for group in ('file_list_force', 'file_list_optional'):
        for version in entries[group].values():
            for key, record in version.items():
                if re.fullmatch('[a-f0-9]{2}/[a-f0-9]{32}', key):
                    expected.setdefault(key, set()).add(tuple(record[:2]))
    # Some keys live only in Package. Patch takes precedence over the bundled copy.
    coverage = {}
    if len(expected) != 62405 or len(overrides) != 4:
        raise ValueError('Not the expected 63.1.1.79 manifest and base APK')
    if set(reverse) != expected.keys():
        raise ValueError('Full module index differs from resource manifest')
    found, checked = {}, set()
    with tarfile.open(backup / 'resources.tar', 'r:', stream=True) as archive:
        for info in archive:
            if not info.isfile() or not info.name.startswith((PATCH, 'Package/')):
                continue
            prefix = PATCH if info.name.startswith(PATCH) else 'Package/'
            key = info.name.removeprefix(prefix)
            if prefix == PATCH and key == LIST:
                if archive.extractfile(info).read() != manifest:
                    raise ValueError('Manifest does not match the archive')
                checked.add(key)
                continue
            if key not in expected:
                continue
            if key in coverage and prefix == 'Package/':
                continue
            data = archive.extractfile(info).read()
            # MD5 is the file checksum stored in the legacy manifest.
            fingerprint = (hashlib.md5(data, usedforsecurity=False).hexdigest(), len(data))
            listed = fingerprint in expected.get(key, ())
            override = overrides.get(key) == data
            if not listed and not override:
                raise ValueError(f'Unverified content in {info.name}')
            coverage[key] = 'apk_override' if override else prefix
            if prefix != PATCH:
                continue
            module = by_digest.get(hashlib.sha256(data).digest())
            if module is None or raw[module] != data:
                continue
            if module in found:
                raise ValueError(f'Ambiguous archive mapping for {module}')
            origin = 'apk_override' if override else 'manifest'
            if paths.get(module + '.py') != key:
                raise ValueError(f'Different resource key for {module}')
            found[module] = (key, origin)
    errors = []
    for m in modules:
        key, origin = found.get(m, ('-', 'missing'))
        dis = research / 'decoded/dis' / (names[m] + '.dis.txt')
        if not dis.is_file() or not dis.stat().st_size or origin in ('missing', 'unverified'):
            errors.append(m)
        print(f'{origin:14} {key:35} {m}')
    print(f'Core {len(found)}/{len(modules)}', dict(Counter(o for _, o in found.values())))
    print(f'Indexed modules {len(paths)}/{len(expected)}')
    print(f'Resource keys {len(coverage)}/{len(expected)}', dict(Counter(coverage.values())))
    if len(coverage) != len(expected):
        raise ValueError(f'Missing {len(expected) - len(coverage)} resource keys')
    if errors or LIST not in checked:
        raise ValueError(f'Unverified core {errors} or manifest')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('backup', type=Path)
    parser.add_argument('--research', type=Path, default=ROOT.parent / 'hjyy-server-research')
    args = parser.parse_args()
    audit(args.research, args.backup)
