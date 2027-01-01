"""Cross-check the supplied JSON export, local route metadata and sampled entity IDs."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import INDIRECT_CALLS, Registry, reviewed_indirect
from hjyy.sync.trade import SALE_SIGNATURES
from hjyy.protocol import rpc_index, rpc_router
from hjyy.services.tw_contracts import EXPORT
from scripts.build_rpc_catalog import _indices

LAB = ROOT / 'runtime' / 'HJYY-Dev'


def summarize(catalog, samples, expected, *, wrapped=()):
    """Preserve original catalog counts. Only reviewed wrappers can explain a gap."""
    missing = sorted(i for i in samples if catalog.get(i) is None)
    direction = sorted(i for i in samples if catalog.get(i)
                       and 'C2S' not in catalog.get(i).directions)
    candidates = [dict(hint, records=samples[i]) for i in missing
                  if (hint := catalog.callback_candidate(i)) is not None]
    # Independent of callback_candidate, which is always an unverified hint.
    reviewed = {name for _, name in INDIRECT_CALLS} | SALE_SIGNATURES.keys()
    verified = {rpc_index.calculate_rpc_index(name): name for name in reviewed if name in wrapped}
    indirect = [dict(index=i, name=verified[i], records=samples[i])
                for i in missing if i in verified]
    remaining = [i for i in missing if i not in verified]
    return dict(records=samples.total(), unique=len(samples),
                resolved=len(samples) - len(missing), unresolved=missing,
                verified_indirect=indirect, remaining_unresolved=remaining,
                resolved_with_indirect=len(samples) - len(remaining),
                callback_candidates=candidates,
                direction_mismatches=direction, exported=len(expected),
                missing_from_logs=sorted(expected - samples.keys()),
                added_since_export=sorted(samples.keys() - expected))


def coverage(catalog, lab, *, wrapped=()):
    """Never use payload values, session labels or a historical guess for a method name."""
    combined, groups = Counter(), {}
    for directory in sorted(lab.iterdir()) if lab.exists() else ():
        if directory.is_symlink() or not directory.is_dir():
            continue
        path = directory / 'logs' / 'unknown_rpc.jsonl'
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            continue
        samples = Counter(_indices(path))
        expected = catalog.observed_in.get(directory.name, set())
        groups[directory.name] = summarize(catalog, samples, expected, wrapped=wrapped)
        combined.update(samples)
    return dict(all=summarize(catalog, combined, catalog.observed.keys(), wrapped=wrapped),
                by_lab=groups,
                same_indices=combined.keys() == catalog.observed.keys(),
                same_record_counts=dict(combined) == catalog.observed)


def registrations(catalog, names):
    """Use server-owned registrations only. A compatibility name supplies no handler."""
    members = Registry(names).current
    if members.by_index != Registry().current.by_index:
        raise ValueError('Diagnostic names changed the inbound registry')
    if set(members.by_name).intersection(rpc_router._INBOUND):
        raise ValueError('Overlapping server routes')
    inbound = rpc_router._INBOUND | dict(members.by_name)
    indirect = {name for module, routes in members.modules.items() for name, route in routes.items()
                if reviewed_indirect(module, name, route)}
    missing, directions, differences, wrapped = [], [], {}, []
    for name, route in sorted(inbound.items()):
        row = catalog.get(name)
        if row is None and name in indirect:
            wrapped.append(name)
        elif row is None:
            missing.append(name)
        elif 'C2S' not in row.directions:
            directions.append(name)
        else:
            # A single method can have multiple wire forms (including
            # positional-only and keyword variants) outside its primary arity.
            shapes = route.signatures if name in members.by_name else {(n, 0) for n in route.arity}
            if set(row.sampled_arities) != shapes:
                differences[name] = dict(registered=sorted({n for n, _ in shapes}),
                                         sampled=catalog.describe(name)['c2s_arities'])
    builtin = {name: catalog.get(name) for name in rpc_index._NAMES}
    labels = Counter('+'.join(entry.directions) for entry in builtin.values() if entry)
    return dict(inbound=len(inbound), avatar_members=len(members.by_name), routes_unchanged=True,
                inbound_missing=missing, wrapped_calls=wrapped, direction_mismatches=directions,
                sampled_arity_differences=differences, builtins=len(builtin),
                builtin_directions=dict(labels), builtin_missing=sorted(
                    name for name, row in builtin.items() if row is None))


def verify(export, lab, installed):
    catalog = RpcCatalog.load(export, compat=export / 'rpc_names_compat.json')
    names = load_rpc_names(installed)
    catalog.verify_names(names)
    rows = catalog.by_name.values()
    declarations = [d for row in rows for d in row.s2c_decls]
    mismatches = [dict(name=row.name, type_count=len(d.arg_types), name_count=len(d.arg_names))
                  for row in sorted(rows, key=lambda method: method.name) for d in row.s2c_decls
                  if len(d.arg_types) != len(d.arg_names)]
    details = sum(len(row.c2s_sample_callers) for row in rows)
    limited = sum(row.c2s_call_count > len(row.c2s_sample_callers) for row in rows)
    routes = registrations(catalog, names)
    report = dict(build=catalog.build, catalog=dict(catalog.summary), installed_names=len(names),
                  c2s_samples=details, c2s_partial_methods=limited,
                  s2c_declaration_kinds=dict(Counter(d.rpc_type for d in declarations)),
                  s2c_parameter_mismatches=mismatches, registrations=routes,
                  coverage=coverage(catalog, lab, wrapped=routes['wrapped_calls']))
    checked = report['coverage']['all']
    # Sample counts can grow independently of the supplied export.
    current = report['coverage']['by_lab'].get('m1g-server', {})
    report['ok'] = bool(checked['exported'] and current.get('exported')
                        and not checked['missing_from_logs'] and not current['missing_from_logs']
                        and not checked['remaining_unresolved']
                        and not checked['direction_mismatches']
                        and not routes['inbound_missing'] and not routes['direction_mismatches'])
    report['catalog_only_ok'] = report['ok'] and not checked['unresolved']
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='只读核对台服 RPC 双向目录与本地日志')
    parser.add_argument('--export', type=Path, default=EXPORT, help='已提供的明文 JSON 目录')
    parser.add_argument('--lab', type=Path, default=LAB, help='仅统计各实验服的实体方法编号')
    parser.add_argument('--installed', type=Path, default=ROOT / 'data/rpc_names.json')
    parser.add_argument('--report', type=Path, help='保存到新文件，不覆盖现有报告')
    args = parser.parse_args(argv)
    try:
        report = verify(args.export, args.lab, args.installed)
        text = json.dumps(report, sort_keys=True, indent=2)
        if args.report:
            with args.report.open('x', encoding='utf8') as output:
                print(text, file=output)
    except (OSError, ValueError, RecursionError):
        parser.error('请检查本地导出包、诊断目录版本、实验日志和报告目标')
    print(text)
    return int(not report['ok'])


if __name__ == '__main__':
    sys.exit(main())
