#!/usr/bin/env python3
"""Verify the closed 2026-12-22 TW prologue sessions without opening any player store."""
import argparse
from collections import Counter
from hashlib import sha256
from itertools import islice
import json
import math
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'src'))

from hjyy.services.tw_export import EXPORT, ExportRows
from hjyy.services.tw_table_loader import EXPECTED_BUILD, load_table_with_meta


CHECKS = ROOT / 'runtime' / 'HJYY-Dev/checks/tw-live'
LOGS = ROOT / 'runtime' / 'HJYY-Dev/catalog-server/logs'
SELECT = 'rpc_change_current_task'
# One tuple per stopped server. Entity numbers can be recycled on each restart.
ROUNDS = (('a-check', 'b-check'), ('b-confirm',), ('b-tracking',),
          ('b-tracked-login', 'a-doing'), ('a-click',), ('a-track-check', 'b-track-check'))
# One-based inclusive historical lines. Never follow these append-only logs to EOF.
RANGES = {'sessions': (71, 160), 'protocol': (343, 691), 'world': (72, 115),
          'unknown_rpc': (466, 960), 'gaps': (431, 899)}
# These exact images were visually reviewed. See docs/tw_task_trial.md for observations.
SHOTS = """90-pre-offer-a 90-pre-offer-b 91-post-offer-a 91-post-offer-b 92-task-label
101-rejoin-0-b 105-rejoined-task 106-task-tab 114-back-task 116-doing
117-track 117-wake 117-tasks 118-after-track 119-tap-quest 120-at-trap
121-doing-only 122-relogin-doing 122-doing-loaded 123-track-tap 124-task-arrived
125-track-repeat 126-track-shape 127-track-after-restart 128-track-saved 129-track-b""".split()
REVIEW = 'd40414742b36795be5aa4707468974b413e135e1f81a9c88c0ece2681b7286d8'
INTERACTION = '64aa1681023c701266a40e6726cc4275db5e6e009a1c36601244323f2e037a26'


class EvidenceError(Exception):
    pass


def check(condition, label):
    if not condition:
        raise EvidenceError(label)


def lines(path, first, last):
    with path.open(encoding='utf-8') as f:
        result = [json.loads(line) for line in islice(f, first - 1, last)]
    check(len(result) == last - first + 1, 'incomplete log interval')
    return result


def fingerprint():
    digest = sha256()
    for name in SHOTS:
        digest.update((CHECKS / 'shots' / f'{name}.png').read_bytes())
    check(digest.hexdigest() == REVIEW, 'screenshots changed, review again')


def distance(position, center):
    x, y, z = position
    return math.hypot(x - center[0], z - center[2]), y - center[1]


def references():
    tables = ExportRows(EXPORT)
    task = tables['chapter_task_end_no'][15250]['task_start']
    row = tables['tasks'][task]
    space, serial = row['trap_space_no'], row['target_trap']
    check((task, space, serial) == (15229, 74, 7) and 'need_event_no' not in row, 'task reference')
    trap = tables[f'spaces.s{space}.trap'][serial]
    check(trap['serial_id'] == serial and trap['radius'] == trap['height'] == 1, 'trap reference')
    center = trap['position']

    # The archive uses mixed case here. Keep its exact spelling and pin the local file.
    name = f'spaces.s{space}.interactPointStuff'
    path = CHECKS / 'lookup-interaction' / 'tables' / f'{name}.json'
    check(sha256(path.read_bytes()).hexdigest() == INTERACTION, 'interaction file changed')
    meta, points = load_table_with_meta(path)
    check(meta['table'] == name and meta['source_ref'] == 'HD/bin_table/index220#144'
          and len(points) == meta['row_count'] == 13
          and all(p['serial_id'] == k for k, p in points.items()), 'interaction index')
    nearest = min(points, key=lambda k: distance(points[k]['position'], center)[0])
    summary = {'rows': len(points)}
    for field, key in [('nearest', nearest), ('same_serial', serial)]:
        horizontal, dy = distance(points[key]['position'], center)
        summary[field] = dict(serial=key, no=points[key]['No'], horizontal=round(horizontal, 4),
                              dy=round(dy, 4))
    return task, space, serial, center, summary


def closed_sessions():
    def samples(rows):
        return [(r['timestamp'], r['scene'], r['position']) for r in rows
                if r['event'] == 'checked_position']

    reports = {name: json.loads((CHECKS / f'report-{name}.json').read_bytes())
               for group in ROUNDS for name in group}
    names = {report['session_id']: key for key, report in reports.items()}
    check(len(names) == len(reports), 'duplicate report')
    runs = lines(LOGS / 'server.log', 11, 22)
    logs = {key: {name: [] for name in reports} for key in RANGES}
    for key, bounds in RANGES.items():
        for record in lines(LOGS / f'{key}.jsonl', *bounds):
            name = names.get(record['session_id'])
            check(name is not None, 'unexpected session in interval')
            logs[key][name].append(record)
    for group, start, stop in zip(ROUNDS, runs[::2], runs[1::2], strict=True):
        check((start['event'], stop['event']) == ('started', 'stopped'), 'server lifetime')
        for name in group:
            report = reports[name]
            session = logs['sessions'][name]
            states = [r['state'] for r in session]
            check(states == report['states'] and states[-1] == 'CLOSED' and 'IN_GAME' in states
                  and report['simulated'] is False and not report['server_errors']
                  and not report['unresolved_methods'], 'closed Android report')
            check(start['timestamp'] <= session[0]['timestamp']
                  < session[-1]['timestamp'] <= stop['timestamp'], 'restart boundary')
            check(samples(report['travel']['timeline']) == samples(logs['protocol'][name]),
                  'report movement mismatch')
    return reports, logs


def revision_history(reports, logs, task):
    # commands.jsonl has no timestamps. Join the reviewed line to its own session's entity.
    commands = dict(enumerate(lines(CHECKS / 'commands.jsonl', 108, 162), start=108))

    def command(line, session, action):
        record = commands[line]
        tokens = record['input'].split()
        check(tokens[:3] == ['@as', str(reports[session]['entity']), '@' + action],
              'command order or owner')
        return json.loads(record['output'])

    manual = [('b-check', 110, 'offer', 32), ('b-tracking', 130, 'accept', 33),
              ('b-tracking', 132, 'track', 34), ('a-doing', 141, 'offer', 56),
              ('a-doing', 142, 'accept', 57)]
    changes = []
    for session, line, action, revision in manual:
        out = command(line, session, action)
        check((out['command'], out['task'], out['revision']) == (action, task, revision),
              'manual revision')
        changes.append((session, revision))
    # Compare before/after snapshots, including the first readback in each new process.
    snapshots = [
        ('a-check', 108, 54, None, None), ('b-check', 109, 31, None, None),
        ('b-check', 111, 32, 2, None), ('a-check', 114, 54, None, None),
        ('b-confirm', 121, 32, 2, None), ('b-tracking', 129, 32, 2, False),
        ('b-tracking', 131, 33, 3, False), ('b-tracking', 133, 34, 3, True),
        ('b-tracked-login', 135, 34, 3, True), ('a-doing', 140, 55, None, False),
        ('a-doing', 143, 57, 3, False), ('a-click', 145, 57, 3, False),
        ('a-click', 146, 58, 3, True), ('a-click', 149, 58, 3, True),
        ('a-track-check', 156, 58, 3, True), ('a-track-check', 162, 59, 3, True)]
    for name, line, version, state, tracking in snapshots:
        dump = command(line, name, 'dump')
        expected = [] if state is None else [[task, state]]
        check(dump['revision'] == version and dump['tasks'] == expected
              and dump.get('tracking') is tracking, 'task readback')
    updates = []
    for name, records in logs['world'].items():
        count = 0
        for r in records:
            fields = r.get('fields', [])
            check('tasks_finish_map' not in fields, 'completion map update')
            if 'tasks_data' in fields:
                check(r['event'] == 'update'
                      and r['observer'] == r['target'] == reports[name]['entity'], 'visibility')
                updates.append((name, r['revision']))
                count += 1
        check(reports[name]['world']['changed_fields'].get('tasks_data', 0) == count,
              'report task update count')
    check(updates == changes + [('a-click', 58)], 'unexpected task change')
    status = json.loads(commands[157]['output'])
    revisions = {r['guid']: r['revision'] for r in status['players']}
    for name, other, version in [('a-track-check', 'b-track-check', 34),
                                 ('b-track-check', 'a-track-check', 58)]:
        peer = reports[other]['entity']
        check(revisions[peer] == version and any(
            r['event'] == 'create' and r['kind'] == 'Avatar' and r['revision'] == version
            and r['target'] == peer and r['observer'] == reports[name]['entity']
            for r in logs['world'][name]), 'peer snapshot')
    check(any(r['event'] == 'world_chat_debited' and r['revision'] == 59
              for r in logs['protocol']['a-track-check']), 'separate chat debit')
    return len(updates)


def task_calls(logs, task):
    catalog = json.loads((EXPORT / 'rpc_catalog_full.json').read_bytes())
    methods = catalog['by_name']
    check(catalog['build'] == EXPECTED_BUILD and methods[SELECT]['directions'] == ['C2S'],
          'RPC catalog')
    related = {key for key, row in methods.items() if 'task' in key or any(
        c['module'].endswith('/service/task/task_service.py') for c in row['c2s_sample_callers'])}
    incoming = []
    for name, protocol in logs['protocol'].items():
        for r in protocol + logs['unknown_rpc'][name]:
            if r.get('event', 'receive') == 'receive' and r['rpc_name'] in related:
                check(r['rpc_name'] == SELECT and r['state'] == 'IN_GAME', 'other task request')
                incoming.append((name, r))
    check(Counter(n for n, _ in incoming) == Counter({
        'b-tracked-login': 1, 'a-click': 5, 'a-track-check': 1, 'b-track-check': 1}),
        'selection totals')
    old = next(r for n, r in incoming if n == 'b-tracked-login')
    check(old['rpc_index'] == methods[SELECT]['index'] and old['positional_count'] == 1
          and old['keyword_count'] == 0 and old['observation'] == {
              'match': 'owner_task', 'template': task, 'task_state': 3}, 'first selection')
    return incoming


def window(label):
    start, stop = (float((CHECKS / f'{label}.{ext}').read_text()) for ext in ('start', 'stop'))
    check(start < stop, 'tap markers')
    return start, stop


def movements(logs, calls, space, center):
    for label, owner in [('92-task-label', 'b-check'), ('106-task-tab', 'b-confirm'),
                         ('117-wake', 'b-tracking'), ('117-tasks', 'b-tracking')]:
        start, stop = window(label)
        session = logs['sessions'][owner]
        check(session[0]['timestamp'] <= start < stop <= session[-1]['timestamp']
              and not any(start <= r['timestamp'] <= stop for _, r in calls), 'early tab')
    trials = [
        ('119-tap-quest', 'b-tracked-login', 'observed', None, None),
        ('123-track-tap', 'a-click', 'track', 58, None),
        ('125-track-repeat', 'a-click', 'invalid_id', None, None),
        ('126-track-shape', 'a-click', 'invalid_id', None, 'other_bytes'),
        ('128-track-saved', 'a-track-check', 'unchanged', 58, 'single_byte'),
        ('129-track-b', 'b-track-check', 'unchanged', 34, 'single_byte')]
    results = {}
    for label, name, result, revision, old_type in trials:
        start, stop = window(label)
        hits = [r for n, r in calls if n == name and start <= r['timestamp'] <= stop]
        check(len(hits) == 1, 'selection timing')
        sent = hits[0]['timestamp']
        records = logs['protocol'][name]
        inside = [r for r in records if sent <= r['timestamp'] <= stop]
        shapes = [r['slots'] for r in inside if r['event'] == 'task_selection_shape']
        check(shapes == ([[old_type, 'current']] if old_type else []), 'slot shape')
        changes = [(r['result'], r['revision']) for r in inside if r['event'] == 'task_selection']
        check(changes == ([(result, revision)] if revision else []), 'selection outcome')
        errors = [r['reason'] for r in logs['gaps'][name] if r.get('subject') == SELECT
                  and sent <= r['timestamp'] <= stop]
        check(errors == (['invalid_id'] if result == 'invalid_id' else []), 'selection rejection')
        entry = results[label[:3]] = {'outcome': result}
        if old_type:
            entry['old_type'] = old_type
        if revision:
            entry['revision'] = revision
        if result == 'invalid_id':
            continue
        # A tap marker can end before walking stops. Exclude the next request or manual teleport.
        end = min(r['timestamp'] for r in records if r['timestamp'] > sent and (
            r['event'] == 'local_relocation' or r.get('rpc_name') == SELECT))
        path = [r for r in records if sent <= r['timestamp'] < end
                and r['event'] == 'checked_position']
        check(len(path) > 1 and all(r['scene'] == space for r in path), 'movement segment')
        horizontal, dy = distance(path[-1]['position'], center)
        check(horizontal < distance(path[0]['position'], center)[0], 'approach')
        entry.update(samples=len(path), horizontal=round(horizontal, 4), dy=round(dy, 4))
    tail = window('126-track-shape')[1]
    extra = [r for r in logs['protocol']['a-click'] if r['timestamp'] > tail
             and r['event'] == 'task_selection_shape']
    check([r['slots'] for r in extra] == [['single_byte', 'current']] * 2, 'late samples')
    denied = [r for r in logs['gaps']['a-click'] if r['subject'] == SELECT]
    check([r['count'] for r in denied] == [1, 2, 4]
          and denied[-1]['timestamp'] >= extra[-1]['timestamp'], 'sampled refusals')
    return results


def verify():
    fingerprint()
    task, scene, serial, center, interaction = references()
    reports, logs = closed_sessions()
    updates = revision_history(reports, logs, task)
    calls = task_calls(logs, task)
    clicks = movements(logs, calls, scene, center)
    return dict(build=EXPECTED_BUILD, scope='server-only draft', task=task,
                scene=scene, trap=serial, stopped_runs=len(ROUNDS), closed_sessions=len(reports),
                reviewed_images_sha256_matched=len(SHOTS), owner_only_changes=updates,
                manual={'B': ['INIT 32', 'DOING 33', 'track 34'], 'A': ['INIT 56', 'DOING 57']},
                restart_tracking={'A': 58, 'B': 34}, clicks=clicks, extra_single_byte_samples=2,
                task_selection_calls=len(calls), other_task_requests_observed=0,
                interaction=interaction)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, help='Create a new JSON file, never overwrite.')
    args = parser.parse_args()
    try:
        result = json.dumps(verify(), ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        if args.out is None:
            print(result)
        else:
            with open(args.out, 'x', encoding='utf-8',
                      opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
                stream.write(result + '\n')
    except FileExistsError:
        parser.error('output already exists')
    except EvidenceError as exc:
        parser.error(str(exc))
    except (OSError, ValueError, KeyError, TypeError, IndexError, StopIteration):
        parser.error('missing or invalid evidence, or output unavailable')


if __name__ == '__main__':
    main()
