"""Recompute canonical row digests and round-trip every supplied typed table."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from hjyy.services.tables import BUILD
from hjyy.services.tw_contracts import property_schema, sync_events
from hjyy.services.tw_export import EXPORT, SUPPLEMENTS, catalog_files, _checked


def verify(root=EXPORT, *, extra=None, m2=False):
    if ((ROOT / 'src/hjyy/services/tw_table_loader.py').read_bytes()
            != (root / 'tw_table_loader.py').read_bytes()):
        raise ValueError('Review the changed loader before using a new export')
    entries = catalog_files(root, extra=extra, m2=m2)
    result = {}
    for name, meta in entries.items():
        rows = _checked(meta)
        result[name] = dict(rows=len(rows), source=meta.source, sha256=meta.digest)
        del rows
    contracts = {}
    if m2:
        contracts = dict(sync_events=len(sync_events()),
                         properties=property_schema()['stats']['total_properties'])
    return dict(build=BUILD, **contracts, loader_matches=True, tables=len(entries),
                total_rows=sum(v.rows for v in entries.values()),
                total_bytes=sum(v.size for v in entries.values()), verified=result)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=EXPORT)
    p.add_argument('--extra', type=Path, nargs='?', const=SUPPLEMENTS)
    p.add_argument('--m2', action='store_true')
    p.add_argument('--out', type=Path)
    args = p.parse_args()
    summary = verify(args.root, extra=args.extra, m2=args.m2)
    if args.out:
        with args.out.open('x', encoding='utf8') as out:
            json.dump(summary, out, ensure_ascii=False, indent=2)
            out.write('\n')
    print(json.dumps({k: v for k, v in summary.items() if k != 'verified'}))
