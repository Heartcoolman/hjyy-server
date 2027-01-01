"""Offline TW compatibility preflight. Print counts and source locations, never account values."""
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services.tw_contracts import EXPORT, property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from scripts import preflight_server
from tests.integration.preflight_realm import SAMPLE, snapshots

PRIVATE = ('valentine', 'renwuzhi_draw_card', 'secret_book', 'jingmai_data', 'numerical_plan',
           'match_team_data', 'jingmai_enter', 'team_add', 'jieyuan_data')
ABSENT = object()


def lookup(value, path):
    for key in path:
        if isinstance(value, dict):
            value = value.get(key, ABSENT)
        elif isinstance(value, list) and type(key) is int and -len(value) <= key < len(value):
            value = value[key]
        else:
            return ABSENT
    return value


def classify(read, fields, *, observer=False):
    """Missing wire values are candidates, not proof a client class has no default."""
    path = read.path[1:]
    if observer:
        rule = CATALOG.children.get(path[0])
        if not rule or not rule.allows(View.OBSERVER):
            return 'private_or_unmodelled'
    if path[0] not in fields:
        return 'absent_root'
    if '?' in path:
        return 'dynamic_index'
    value = lookup(fields, path)
    if value is ABSENT:
        return 'absent_member'
    if read.operation == 'divide' and value == 0:
        return 'zero'
    if read.operation in ('iterate', 'len', 'list') and type(value) not in (bytes, list, dict):
        return 'not_iterable'
    return 'present'


def critical(owner, observer, tw):
    """Hard failures require a known login contract, independently of static reachability."""
    for key in PRIVATE:
        if not isinstance(owner.get(key), dict) or key in observer:
            yield ('visibility', key)
    for key in observer:
        if key not in CATALOG.children or not CATALOG.children[key].allows(View.OBSERVER):
            yield ('observer', key)
    for path in (('base', 'today_max_base_exp'), ('attr', 'HP_MAX'), ('attr', 'QINGGONG_VALUE')):
        value = lookup(owner, path)
        if type(value) not in (int, float) or not value > 0:
            yield ('denominator', *path)
    for path in (('valentine', 'pre_task_finished'), ('numerical_plan', 1), ('makeup_data', 'No'),
                 ('match_team_data', 'team_infos'), ('team_add', 'add_info'),
                 ('jingmai_enter', 'jingmai_cd_dic'), ('jieyuan_data', 'members')):
        if lookup(owner, path) is ABSENT:
            yield ('missing', *path)
    for index, row in tw.rows['renwuzhi_draw_card'].items():
        pool = owner.get('renwuzhi_draw_card', {}).get(index, {})
        for key in ('received', 'draw_times', 'fanli_reward'):
            if lookup(pool, ('total_draw_times_reward', key)) is ABSENT:
                yield ('draw', index, key)
        if row.get('type') == 5 and not isinstance(lookup(pool, ('xy_lottery', 1)), dict):
            yield ('lottery', index)


def history(directory, logs, catalog):
    """Count original TraceManager records once. MDump duplicates the same frames."""
    result = {}
    if directory:
        # R1/R2 have a combined report and RiverLog. Only R4 onward have
        # separately captured Python traces. Never treat missing dumps as clean.
        result['reports'] = len(list(directory.glob('playtest_report*catalog-fresh-*.md')))
        mobile = {}
        for log in sorted((directory / 'scratch').glob('phone_adb_r*.log')):
            signals = Counter()
            with log.open('rb') as stream:
                for line in stream:
                    signals['lines'] += 1
                    for key in (b'postScriptErrorWithOther', b'FATAL EXCEPTION', b'ANR in', b'SIGSEGV'):
                        if key in line:
                            signals[key.decode()] += 1
            mobile[log.name] = signals
        result['mobile'] = mobile
        for filename in ('py_errors_r4.log', 'py_errors_r5_delta.log', 'py_errors_r6_delta.log'):
            kinds = Counter()
            data = (directory / 'scratch' / filename).read_text(errors='replace')
            for part in data.split('=== ['):
                if 'TraceManager.post_script_error_with_other' not in part.partition('\n')[0]:
                    continue
                if 'trace_msg: [http request error' in part:
                    kinds['offline_http'] += 1
                    continue
                error = next((line for line in part.splitlines() if line.startswith("<type 'exceptions.")), '')
                kind = error.split('.')[1].split("'")[0] if error else next(
                    (s.partition(':')[0] for s in part.splitlines()
                     if s.partition(':')[0].isidentifier() and s.partition(':')[0].endswith('Error')), 'other')
                kinds[kind] += 1
            result[filename] = kinds
    if logs:
        registry = Registry(catalog=catalog).current
        active = registry.by_index

        def records(filename):
            with (logs / filename).open() as stream:
                for line in stream:
                    yield json.loads(line)

        forms = {(r['rpc_index'], r['positional_count'], r['keyword_count'])
                 for r in records('unknown_rpc.jsonl') if r['channel'] == 'entity'}
        unknown = {idx for idx, _, _ in forms}
        routes = registry.by_name
        result['signature_mismatches'] = sorted(
            idx for idx, pos, kw in forms if idx in active and (pos, kw) not in routes[active[idx]].signatures)
        result['historical_entity_indices'] = len(unknown)
        result['outside_member_registry'] = sorted(unknown - active.keys())
        result['server_errors'] = Counter(row['reason'] for row in records('errors.log'))
        result['gap_categories'] = Counter(row['category'] for row in records('gaps.jsonl'))
        result['protocol_events'] = Counter(row.get('event') for row in records('protocol.jsonl'))
    return result


async def run(sample, traces, detail, smoke=False):
    from scripts import preflight_client, preflight_routing
    tw, catalog = TwData.load(), RpcCatalog.load(EXPORT)
    roots = property_schema()['root_entities']['avatar']['properties']
    counts, reads, signatures = preflight_client.scan(roots, catalog)
    failures, comparisons, candidates = [], {}, []
    client_conflicts = []
    for (path, name, line), (argc, varargs) in signatures.items():
        if not any(d.module == path and (argc == len(d.arg_types) or varargs and argc < len(d.arg_types))
                   for d in catalog.by_name[name].s2c_decls):
            # Some client-only declarations disagree with their own method.
            # Record these separately and fail if the server actually sends one.
            client_conflicts.append((name, path, line))
    active = set()
    for profile, source in [('fresh', None), ('saved', sample)]:
        if profile == 'saved' and not sample:
            continue
        owner, observer = await snapshots(source)
        active.update(owner)
        failures.extend((profile, *x) for x in critical(owner, observer, tw))
        for view, fields in [('owner', owner), ('observer', observer)]:
            statuses = Counter()
            for read in reads:
                if read.path[0] != 'root' or read.operation == 'get':
                    continue
                state = classify(read, fields, observer=view == 'observer')
                statuses[state] += 1
                if detail and state not in ('present', 'private_or_unmodelled'):
                    candidates.append((profile, view, state, asdict(read)))
            comparisons[profile+'_'+view] = dict(roots=len(fields), reads=statuses)
    server, issues, sites = preflight_server.audit(catalog, reads, active)
    for name, path, line in client_conflicts:
        if any(method == repr(name) for _, _, method in sites):
            failures.append(('signature', name, path, line))
    routing = preflight_routing.audit(tw, detail=detail)
    failures.extend(routing['violations'])
    failures.extend(x for x in issues if x[0] in ('arity', 'scalar', 'event', 'snapshot_review',
                                                'duration', 'sync_envelope')
                    or x[:2] == ('tuple_review', 'duration'))
    result = dict(build=preflight_client.standard.BUILD, client=counts, reads=len(reads),
                  client_conflicts=client_conflicts, task_writes=preflight_server.task_writes(),
                  categories=Counter(r.operation for r in reads), comparisons=comparisons, server=server,
                  review=Counter(row[0] for row in issues), routing=routing,
                  history=history(traces, sample.parent.parent/'logs' if sample else None, catalog),
                  failures=failures)
    for category in ('outside_member_registry', 'signature_mismatches'):
        failures.extend((category, idx) for idx in result['history'].get(category, ()))
    if smoke:
        from scripts.preflight_loopback import exercise
        result['loopback'] = await exercise(sample, catalog, reads)
        failures.extend(result['loopback']['failures'])
    if detail:
        result.update(candidates=candidates, server_sites=sites, server_review=issues,
                      callback_reads=[asdict(r) for r in reads if r.path[0] == 'arg'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sample', type=Path, nargs='?', const=SAMPLE, help='stopped R6 checkpoint')
    parser.add_argument('--traces', type=Path, help='directory containing scratch/py_errors_*.log')
    parser.add_argument('--detail', action='store_true', help='include review candidates and source lines')
    parser.add_argument('--smoke', action='store_true', help='exercise recorded queries and every board on a temporary copy')
    args = parser.parse_args()
    if args.smoke and not args.sample:
        parser.error('--smoke requires --sample')
    report = asyncio.run(run(args.sample, args.traces, args.detail, args.smoke))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(bool(report['failures']))
