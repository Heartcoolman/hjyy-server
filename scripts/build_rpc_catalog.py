"""Create a diagnostic-only name list. Text inputs are never loaded as code."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from hjyy.diagnostics.gaps import load_rpc_names
from hjyy.protocol.rpc_index import calculate_rpc_index, lookup
from hjyy.services.tables import BUILD
from scripts.rpc_inventory import SYMBOL, from_listing, from_source, scan


def _indices(path, session=None):
    """Use sampled entity identifiers only, never arguments or logged name guesses."""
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


def observed(trace, journal, session):
    """Accept identifiers only when the same offline session logged the index."""
    if not re.fullmatch(r'[0-9a-f]{32}', session):
        raise ValueError('Expected a single laboratory session')
    indices = set(_indices(journal, session))
    if trace.is_symlink() or not trace.is_file():
        raise ValueError('Expected a local trace')
    with trace.open(encoding='utf8') as source:
        symbols = {match[1] for line in source if
                   (match := re.fullmatch(r'[0-9]+\.[0-9]+ api (' + SYMBOL + r')', line.rstrip()))}
    return {name for name in symbols if calculate_rpc_index(name) in indices}


def coverage(path, before, after):
    sampled = Counter(_indices(path))
    pending = {index for index in sampled if lookup(index) is None}
    unknown = sorted(pending.difference(after))
    return dict(records=sampled.total(), distinct=len(sampled),
                before=len(sampled) - len(pending.difference(before)),
                after=len(sampled) - len(unknown),
                unresolved=[dict(rpc_index=i, records=sampled[i]) for i in unknown])


def catalog(inputs, *, base=None, extra=(), journal=None):
    """Preserve the validated baseline. Ambiguous and document-only names never expand it."""
    direct, mentions, report = scan(inputs)
    if base and (base.is_symlink() or not base.is_file()):
        raise ValueError('Expected a local baseline')
    baseline = load_rpc_names(base) if base else {}
    observed_names = set(extra)
    claims = defaultdict(set)
    for name in direct | observed_names:
        if not isinstance(name, str) or not re.fullmatch(SYMBOL, name):
            raise ValueError('Invalid method name')
        claims[calculate_rpc_index(name)].add(name)
    result = baseline.copy()
    conflicts, added = [], []
    for index, names in sorted(claims.items()):
        existing = lookup(index) or baseline.get(index)
        if existing:
            names.add(existing)
        if len(names) > 1:
            conflicts.append(dict(rpc_index=index, names=sorted(names)))
        elif not existing:
            result[index], = names
            added.append(result[index])
    spec_only = mentions - direct - observed_names
    review = sorted(name for name in spec_only if name not in baseline.values()
                    and lookup(calculate_rpc_index(name)) is None)
    report.update(build=BUILD, added=sorted(added), conflicts=conflicts,
                  observed=sorted(observed_names), spec_only=sorted(spec_only), review=review,
                  counts=dict(baseline=len(baseline), direct=len(direct),
                              mentions=len(mentions), spec_only=len(spec_only),
                              review=len(review),
                              observed=len(observed_names), conflicts=len(conflicts),
                              added=len(added), candidate=len(result)))
    if journal:
        report['coverage'] = coverage(journal, baseline, result)
    return dict(build=BUILD, names=sorted(result.values())), report


def collect(inputs, *, extra=()):
    candidate, report = catalog(inputs, extra=extra)
    if report['conflicts']:
        raise ValueError('Conflicting RPC identifiers')
    return candidate['names']


def main(argv=None):
    parser = argparse.ArgumentParser(description='只从本地可读资料收集诊断用的方法名')
    parser.add_argument('files', type=Path, nargs='+', help='本地文件或目录，目录按路径排序递归扫描')
    parser.add_argument('--base', type=Path, help='保留现有诊断目录的有效名称')
    parser.add_argument('--coverage', type=Path, help='只统计本机日志的实体方法编号')
    parser.add_argument('--report', type=Path, help='另存来源序号、计数、冲突和未识别编号，不覆盖旧文件')
    parser.add_argument('--trace', type=Path, help='可选的本地开发方法名日志')
    parser.add_argument('--journal', type=Path, help='对应的 unknown_rpc.jsonl')
    parser.add_argument('--session', help='本次联调的完整会话编号')
    options = parser.parse_args(argv)
    pairing = options.trace, options.journal, options.session
    if any(pairing) and not all(pairing):
        parser.error('--trace、--journal 和 --session 需要一起提供')
    try:
        extra = observed(*pairing) if all(pairing) else ()
        candidate, report = catalog(options.files, base=options.base, extra=extra,
                                    journal=options.coverage)
        if options.report:
            with options.report.open('x', encoding='utf8') as output:
                print(json.dumps(report, indent=2, sort_keys=True), file=output)
        elif report['conflicts']:
            parser.error('有方法编号冲突，请指定 --report 查看')
    except (OSError, ValueError):
        parser.error('无法读取本机输入或创建新报告，请核对目录及文件是否已存在')
    print(json.dumps(candidate, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
