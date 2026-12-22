"""Verify or emit the diagnostic names from the complete local TW JSON pair."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.services.tw_export import EXPORT

INSTALLED = ROOT / 'data/rpc_names.json'
# Reviewed totals in rpc_catalog_full.json, stats, for 63.1.1.79. A smaller
# internally consistent pair cannot stand in for the full supplied catalog.
TOTALS = dict(total_unique_rpc_names=6787, total_s2c_decls=2168, total_c2s_call_sites=6609)


def _indices(path, session=None):
    """Use sampled entity identifiers only, never arguments or logged name guesses."""
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected a local journal')
    with path.open('rb') as source:
        for raw in source:
            try:
                row = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if not isinstance(row, dict) or row.get('channel') != 'entity':
                continue
            if session is not None and row.get('session_id') != session:
                continue
            index = row.get('rpc_index')
            if type(index) is int and 0 <= index < 2**31:
                yield index


def _json_file(path):
    if path.suffix != '.json' or path.is_symlink() or not path.is_file():
        raise ValueError('Expected a local JSON file')
    return path


def catalog(export=EXPORT, *, check=None):
    """Require matching forward, reverse and compatibility entries for every name."""
    root = Path(export)
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Expected a local export directory')
    full = _json_file(root / 'rpc_catalog_full.json')
    compat = _json_file(root / 'rpc_names_compat.json')
    methods = RpcCatalog.load(full, compat=compat)
    if any(methods.summary[key] != count for key, count in TOTALS.items()):
        raise ValueError('Incomplete TW RPC export')
    if check is not None:
        methods.verify_names(load_rpc_names(_json_file(Path(check))))
    return dict(build=methods.build, names=sorted(methods.by_name))


def main(argv=None):
    parser = argparse.ArgumentParser(description='用完整台服明文目录核验或生成诊断名单。')
    parser.add_argument('--export', type=Path, default=EXPORT, help='包含两份完整 JSON 的目录')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', type=Path, help='核对指定名单，默认核对 data/rpc_names.json')
    mode.add_argument('--output', type=Path, help='生成新的 JSON 名单，已有文件不会被覆盖')
    mode.add_argument('--stdout', action='store_true', help='只向终端输出完整 JSON 名单')
    args = parser.parse_args(argv)
    check = None if args.output or args.stdout else args.check or INSTALLED
    try:
        result = catalog(args.export, check=check)
        if check is None:
            payload = json.dumps(result, ensure_ascii=False, indent=2)
            if args.stdout:
                sys.stdout.write(payload)
                return
            if args.output.suffix != '.json':
                parser.error('输出文件需要使用 .json 后缀。')
            with args.output.open('x', encoding='utf8') as out:
                out.write(payload)
    except FileExistsError:
        parser.error('目标文件已存在，请指定新文件。')
    except (OSError, ValueError, RecursionError):
        parser.error('请检查完整导出包、诊断名单和文件路径。')
    print(json.dumps(dict(build=result['build'], names=len(result['names']),
                          action='checked' if check else 'created')))


if __name__ == '__main__':
    main()
