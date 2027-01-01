"""Verify or restore the reviewed TW exports, without replacing files."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from hjyy.services.tables import BUILD, TableError, unique
from hjyy.services import tw_export
from hjyy.services.tw_export import (EXPORT, M2DE, SUPPLEMENTS, WAVE9C_FISHPOINT,
                                    _checked, files, supplement_lock)

TOOLS = EXPORT.parent / 'tools'
BACKUP = ROOT / 'runtime' / 'backups/com.hjyy.clx-20261221-2345'
SANDBOX = '/usr/bin/sandbox-exec'
PROFILE = """
(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath (param "OUTPUT")))
(deny file-write* (subpath (param "RESEARCH")) (subpath (param "BACKUPS")))
(deny file-read* (literal (param "APK")))
"""


def wallet_catalog():
    """Static declarations in money_consts.py, joined to the locked wealth table.

    Resolve named wallets before applying the actual client fallback predicate.
    Never execute client code or infer a route from an unregistered number.
    """
    sys.path.insert(0, str(ROOT))
    try:
        from scripts.inspect_tw_archive import reader, pyc_tool, standard
    finally:
        sys.path.pop(0)
    from hjyy.services.tw_table_loader import load_table_with_meta

    module = 'hexm/common/consts/money_consts.py'
    with reader() as archive:
        code = pyc_tool.convert_code_to_std27(archive.load_module_code(module))
    ops = list(standard._instructions(code))
    constants, attrs = {}, {}
    for i, op in enumerate(ops):
        if op.op == 90 and ops[i - 1].op == 100:
            off = ops[i - 1].offset + 1
            val = code.consts[int.from_bytes(code.code[off:off + 2], 'little')]
            if type(val) is int:
                constants[op.arg] = val
        if op.op == 90 and op.arg in ('TOKEN_TAG_ATTR_NAME_DICT', 'MONEY2ATTR_NAME'):
            start = next(j for j in range(i - 1, -1, -1) if ops[j].op == 105)
            for j in range(start + 1, i, 3):
                field, token, store = ops[j:j + 3]
                if (field.op, token.op, store.op) != (100, 101, 54) or type(field.arg) is not str:
                    raise TableError(module, reason='wallet_declaration')
                attrs[constants[token.arg]] = field.arg
    fn, = (c for c in code.consts if getattr(c, 'name', None) == b'is_festival_coin')
    test = list(standard._instructions(fn))
    # Python 2 COMPARE_OP 5. Refuse a changed predicate instead of guessing.
    if ([(op.op, op.arg) for op in test[-4:]] != [
            (124, 0), (116, 'TYPE_LIMIT_FESTIVAL_COIN'), (107, 5), (83, None)]
            or len(attrs) != 30):
        raise TableError(module, reason='currency_contract')
    attrs[constants['TYPE_DIAMOND']] = 'diamond'
    guild = {v for k, v in constants.items() if k.startswith(('TYPE_GUILD_', 'TYPE_TOKEN_GUILD_'))}
    entry = files(EXPORT)['wealth_token_definition']
    _checked(entry)
    _, tokens = load_table_with_meta(entry.path)
    coins = sorted(n for n in tokens if n not in attrs and n not in guild
                   and n >= constants[test[-3].arg])
    result = dict(build=BUILD, module=module, base=dict(sorted(attrs.items())), festival=coins)
    return (json.dumps(result, separators=(',', ':')) + '\n').encode()


def _sources():
    """Match the lock to the original location index before planning any work."""
    groups = supplement_lock()
    # move_speed is the sole historical, byte-identical M2DE overlap (EXTRA).
    primary = files(EXPORT).keys() | (files(M2DE).keys() - {'move_speed'})
    index = json.loads((EXPORT / 'tables_index.json').read_bytes(), object_pairs_hook=unique)
    if index.get('build') != BUILD or type(index.get('tables')) is not dict:
        raise TableError('tables_index', reason='build')
    for group, tables in groups.items():
        for name, entry in tables.items():
            if name in primary:
                raise TableError(name, reason='duplicate_table_source')
            source = index['tables'].get(name)
            script = entry.get('source', '').startswith('pyc_static:')
            # build_tables_index lists the binary copy first. The reviewed TW
            # scene export uses the tagged module, so check both indices.
            if group == WAVE9C_FISHPOINT.name and name == 'spaces.s5.fishPoint' and script:
                modules = json.loads((EXPORT / 'tw_module_index.json').read_bytes(), object_pairs_hook=unique)
                path = 'hexm/client/data/spaces/s5/fishPoint.py'
                key = modules['path_to_key'].get(path)
                if (modules.get('build') != BUILD or not key or modules['key_to_meta'][key][0] != path
                        or type(source) is not dict or source.get('source') != 'bin_table'
                        or source.get('has_pyc') is not True or entry['source_ref'] != f'{path} ({key})'
                        or any(source.get(k) != entry[k] for k in ('row_count', 'col_count', 'key_type'))):
                    raise TableError(name, reason='source_mismatch')
                continue
            fields = ('source_ref',) if script else ('source_ref', 'row_count', 'col_count', 'key_type')
            if (type(source) is not dict
                    or source.get('source') != ('pyc_only' if script else 'bin_table')
                    or any(source.get(k) != entry[k] for k in fields)):
                raise TableError(name, reason='source_mismatch')
    # school_change_letter.check_agree_success and the task panel must agree.
    if set(groups[tw_export.EW10C_SCLETTER.name]) != {'scletter_setting'}:
        raise TableError('scletter_setting', reason='missing_contract')
    return groups


def _verify(folder, expected):
    if any(p.is_symlink() for p in folder.rglob('*')):
        raise TableError(folder.name, reason='redirected_member')
    for entry in files(folder, locked=expected).values():
        _checked(entry)


def _run_exporter(stage, tables):
    env = dict(PYTHONDONTWRITEBYTECODE='1', PYTHONHASHSEED=os.getenv('PYTHONHASHSEED', '0'), PYTHONPATH=str(TOOLS),
               PYTHONPYCACHEPREFIX=str(stage / '.cache'), TMPDIR=str(stage))
    # Dedicated script-only groups must never replace a binary table.
    modes = {entry.get('source', 'bin_table').split(':')[0] for entry in tables.values()}
    if len(modes) != 1 or not modes <= {'bin_table', 'pyc_static'}:
        raise TableError(stage.name, reason='mixed_sources')
    backend = 'pyc' if modes == {'pyc_static'} else 'bin'
    cmd = [SANDBOX, '-D', f'OUTPUT={stage}', '-D', f'APK={BACKUP / "base.apk"}',
           '-D', f'RESEARCH={EXPORT.parent}', '-D', f'BACKUPS={BACKUP.parent}', '-p', PROFILE,
           sys.executable, '-B', '-S', str(TOOLS / 'export_tw_tables.py'), '--out', str(stage),
           '--backup-dir', str(BACKUP), '--backend', backend, '--encoding', 'typed',
           '--tables', ','.join(tables)]
    subprocess.run(cmd, cwd=stage, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   check=True, timeout=120)


def _export(stage, tables):
    # The supplied exporter uses its output folder for its archive index. Keep
    # this copy private, forbid writing anywhere else, and never auto-select a backend.
    cache = EXPORT / '.tw_tar_index.json'
    archive = BACKUP / 'resources.tar'
    exporter = TOOLS / 'export_tw_tables.py'
    if any(p.resolve() != p or not p.is_file() for p in (cache, archive, exporter)):
        raise TableError('supplements', reason='missing_or_redirected_source')
    copied = stage / cache.name
    shutil.copyfile(cache, copied)
    index = json.loads(copied.read_bytes(), object_pairs_hook=unique)
    stat = archive.stat()
    if (index.get('tar_path') != str(archive)
            or index.get('fingerprint') != dict(size=stat.st_size, mtime_ns=stat.st_mtime_ns)
            or type(index.get('entries')) is not dict
            or 'LocalData/Patch/HD/bin_table/MANIFEST' not in index.get('named_entries', {})):
        raise TableError('supplements', reason='archive_index_mismatch')
    _run_exporter(stage, tables)
    if copied.read_bytes() != cache.read_bytes():
        raise TableError('supplements', reason='archive_index_changed')
    copied.unlink()
    if ({p.name for p in stage.iterdir()} != {'tables', 'exported_tables_manifest.json'}
            or {p.name for p in (stage / 'tables').iterdir()} != {f'{n}.json' for n in tables}):
        raise TableError(stage.name, reason='unexpected_export_files')


def _install(stage, target):
    """Darwin renamex_np + RENAME_EXCL also refuses a concurrently created empty folder."""
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(os.fsencode(stage), os.fsencode(target), 0x00000004):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), target.name)


def prepare(*, check=False, rebuild_check=False):
    if check and rebuild_check:
        raise ValueError('conflicting modes')
    tw_export.wallet_catalog()
    if rebuild_check and wallet_catalog() != tw_export.WALLETS.read_bytes():
        raise TableError('wallets', reason='source_mismatch')
    groups = _sources()
    pending = []
    for folder in SUPPLEMENTS:
        if folder.resolve() != folder:
            raise TableError(folder.name, reason='redirected_directory')
        present = folder.exists()
        if present:
            _verify(folder, groups[folder.name])
        elif check:
            raise TableError(folder.name, reason='missing_group')
        if rebuild_check or not present:
            pending.append(folder)
    if pending:
        if sys.platform != 'darwin' or not os.access(SANDBOX, os.X_OK):
            raise TableError('supplements', reason='sandbox_unavailable')
        parent = SUPPLEMENTS[0].parent
        if not rebuild_check:
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.tw-build-',
                                         dir=parent if parent.exists() else None) as scratch:
            for folder in pending:
                stage = Path(scratch).resolve() / folder.name
                stage.mkdir(mode=0o700)
                _export(stage, groups[folder.name])
                _verify(stage, groups[folder.name])
            if not rebuild_check:
                for folder in pending:
                    _install(Path(scratch) / folder.name, folder)
    items = [item for group in groups.values() for item in group.values()]
    rebuilt = [f.name for f in pending]
    names = set(files(EXPORT)) | set(files(M2DE)) | {k for g in groups.values() for k in g}
    return dict(build=BUILD, groups=len(groups), tables=len(items), unique_tables=len(names),
                rows=sum(t['row_count'] for t in items), bytes=sum(t['bytes'] for t in items),
                rebuilt=rebuilt, installed=[] if rebuild_check else rebuilt)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check', action='store_true',
                       help='只核对已导出的文件和原始索引')
    modes.add_argument('--rebuild-check', action='store_true',
                       help='临时重建全部补充表并核对')
    args = parser.parse_args(argv)
    try:
        result = prepare(check=args.check, rebuild_check=args.rebuild_check)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
