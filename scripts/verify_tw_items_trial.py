"""Verify the recorded TW item trial offline. Never read a save or contact a device."""
import argparse
import hashlib
from itertools import islice
import json
import math
from pathlib import Path
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from hjyy.services.outfits import Outfits
from hjyy.services.tables import BUILD, positive
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT

DEV = ROOT / 'runtime' / 'HJYY-Dev'
WORK = DEV / 'checks/tw-live'
LOG = DEV / 'catalog-server/logs/unknown_rpc.jsonl'

# Exact files reviewed in docs/tw_items_trial.md. Digest equality protects the
# reference, but does not infer anything about a screenshot's visual content.
REVIEWED = {
    '81-clothing': 'aca807d1610d411eaa8c355b105222722d8b9dd8b625914f38517eee81e18b22',
    '82-outfit-preview': '0d98f18a0f05800dc26777a250905478db43290bfbc2e0da9c00cbec3d362ccb',
    '85-hair-preview': 'ce1dee2e7d99e648d291f6ee5d449fe51df21404a9620877dbd1ff8be0fff2b4',
    '93-slot0': '5fcae218108947f5ba1400ffdfc1165da0ac66cd6cfe9abdcd1cd2bdf4a03a99',
    '94-use-202043': 'e885ac7f13d357858c8b6b285efd1dce011dbdde1a9322e3c11e58c338c62ec7',
    '96-use-201043': 'c413088e2a69b2df35274fdb1c575690910d218c3949bc286392c31e206f5df3',
    '97-task-slot0': '87743dea0d9cbd66d66e3369aa9fffdac1639cbfa398e483a4976c5cd60b977a',
    '98-use-task': 'bbf8784a0c7c817bf0261ee22aba95706ae9fb63af2aeae5a418d887694c9d35',
    '109-female-bag': '9f8003e87ec262ecfef4cf3546a9863f7f6d2547d9f9b16e9ae471f76fa64e73',
    '110-female-clothing': '39c911b6b397000685bd0cd9e4ad14d576365462c83ad55df33310dc65b1b5f1',
    '111-use-202045': '801515514429a3edb0d14a327bdb59daa511ee87f77b94b8bbc49dbf6dd609fd',
    '112-female-hair': '621c946236b6070901e69f9327a4dad881a71d4bb7123eeb44314dd029138070',
    '113-use-201045': '150557210b04641d5bb179d54bf53ea11e1a95b91b6a80ae3bcaffd15cbd8564',
}
# Time window, template, candidate view, sampled occurrence in the session.
REQUESTS = {
    'a-check': (('94-use-202043', 202043, 176, 1), ('96-use-201043', 201043, 175, 2),
                ('98-use-task', 700203, None, 4)),
    'b-confirm': (('111-use-202045', 202045, 182, 1), ('113-use-201045', 201045, 181, 2)),
}
USE = 'rpc_use_stuff'


class TrialError(Exception):
    """Only fixed reason codes may reach the public report."""


def require(ok, reason):
    if not ok:
        raise TrialError(reason)


def records(path, limit):
    # These logs can keep growing. The recorded trial ends at a fixed line.
    with path.open(encoding='utf8') as stream:
        rows = [json.loads(line) for line in islice(stream, limit)]
    require(len(rows) == limit, 'short_log')
    return rows


def screenshots():
    for stem, digest in REVIEWED.items():
        path = WORK / 'shots' / (stem + '.png')
        require(hashlib.sha256(path.read_bytes()).hexdigest() == digest, 'image_changed')


def session(label, events):
    r = json.loads((WORK / f'report-{label}.json').read_text(encoding='utf8'))
    require(r['simulated'] is False and r['states'][-2:] == ['IN_GAME', 'CLOSED']
            and r['server_errors'] == 0 and positive(r['entity'])
            and any(m['state'] == 'IN_GAME' and m['current_map_missing'] is False
                    and m['missing_count'] == 0 for m in r['map_reports']), 'android_report')
    times = [e['timestamp'] for e in events if e['session_id'] == r['session_id']]
    require(times and all(math.isfinite(t) for t in times), 'session_timeline')
    r['period'] = min(times), max(times)
    return r


def window(stem, report, events):
    start, stop = (float((WORK / f'{stem}.{part}').read_text()) for part in ('start', 'stop'))
    first, last = report['period']
    require(first <= start < stop <= last, 'time_window')
    return [e for e in events if e['session_id'] == report['session_id']
            and start <= e['timestamp'] <= stop and e['rpc_name'] == USE]


def snapshot(commands, line, tw):
    command = commands[line - 1]
    verb, target, action = command['input'].split()
    require((verb, action) == ('@as', '@dump') and target.isdecimal(), 'snapshot_command')
    row = json.loads(command['output'])
    result = {}
    for name, table, bag in [('normal', 'stuff_items', 2), ('task', 'task_stuffs', 3)]:
        slots = tw.get('stuff_config', bag)['initial_num']
        require(row[name + '_capacity'] == slots, 'capacity')
        items = row[name + '_items']
        require(len({i[2] for i in items}) == len(items) <= slots, 'occupied_slots')
        for number, count, index in items:
            require(all(map(positive, (number, count, index))) and index <= slots, 'item_entry')
            item = tw.get(table, number)
            require(item['no'] == number and count <= item['wraplimit'], 'item_template')
        result[name] = sorted(items)
    require(row['stacks'] == len(result['normal']) and positive(row['level']), 'stack_count')
    return int(target), row['level'], result, row['revision']


def concurrent(a, b):
    require(a['entity'] != b['entity'] and a['session_id'] != b['session_id'], 'distinct_actors')
    require(max(a['period'][0], b['period'][0]) < min(a['period'][1], b['period'][1]),
            'concurrent_sessions')
    for owner, other in ((a, b), (b, a)):
        peer = owner['world']['peers'][str(other['entity'])]
        require(peer['observer'] == owner['entity'] and not peer['field_issues']
                and any(e['event'] == 'create' for e in peer['events']), 'mutual_visibility')


def history(commands, tw, sessions):
    # Fixed source line numbers pin the trial. Never pick a later unrelated dump
    # just because a runtime identifier happened to be reused.
    a, b = sessions['a-check'], sessions['b-check']
    concurrent(a, b)
    concurrent(sessions['a-doing'], sessions['b-tracked-login'])
    for line in (106, 119, 128, 134):
        row = commands[line - 1]
        require(row['input'] == '@status' and '本地控制台已启用' in row['output']
                and json.loads(row['output'].splitlines()[-1])['players'] == [], 'startup_marker')
    role_a = (108, 114, 118, 140)
    role_b = (109, 111, 115, 121, 125, 129, 135)
    snapshots = {i: snapshot(commands, i, tw) for i in role_a + role_b}
    ids = {i: s[0] for i, s in snapshots.items()}
    require(all(ids[i] == a['entity'] for i in (108, 114, 118))
            and all(ids[i] == b['entity'] for i in (109, 111, 115))
            and all(ids[i] == sessions['b-confirm']['entity'] for i in (121, 125))
            and ids[129] == sessions['b-tracking']['entity']
            and ids[135] == sessions['b-tracked-login']['entity']
            and ids[140] == sessions['a-doing']['entity'] and ids[135] != ids[140], 'actor_link')
    for line, indexes in ((107, (108, 109)), (117, (114, 115)), (120, (121,)), (139, (135, 140))):
        row = commands[line - 1]
        players = json.loads(row['output'])['players']
        expected = {ids[i]: snapshots[i][3] for i in indexes}
        require(row['input'] == '@status' and len(players) == len(indexes)
                and {p['guid']: p['revision'] for p in players} == expected
                and all(set(p['visible']) == set(expected) - {p['guid']} for p in players),
                'online_actors')
    for group in (role_a, role_b):
        require(all(snapshots[i][1:3] == snapshots[group[0]][1:3] for i in group),
                'inventory_changed')
    one, two = snapshots[114][2], snapshots[121][2]
    require(one != two and len(one['normal']) == 6 and len(one['task']) == 2
            and len(two['normal']) == 2 and not two['task'], 'bag_profiles')
    return {'a-check': snapshots[114][1:3], 'b-confirm': snapshots[121][1:3]}


def bodies(tw, item, view, level):
    row = tw.get('stuff_items', item)
    outfit = Outfits(tw)
    info = outfit.info(view)
    require(item in info.unlock_stuff_no and item in info.mapped_items and info.meshes_valid,
            'view_source')
    possible = set()
    for body, number in row['shape_meshes_list']:
        if number != view or body not in info.body_require:
            continue
        for school, settings in tw.rows['school_show'].items():
            if body not in settings['bodytype'] or not info.allows(school, body):
                continue
            base = {'school': school, 'body_type': body, 'level': level}
            if item in outfit.eligible_items(base, view):
                possible.add(body)
    return possible


def requests(tw, sessions, events, owners):
    catalog = json.loads((EXPORT / 'rpc_catalog_full.json').read_text(encoding='utf8'))
    method = catalog['by_name'][USE]
    require(catalog['build'] == BUILD and 'C2S' in method['directions']
            and any(c['n_pos'] == 1 and c['n_kw'] == 0 for c in method['c2s_sample_callers']),
            'method_contract')
    groups = []
    for label, cases in REQUESTS.items():
        r = sessions[label]
        level, bag = owners[label]
        possible = {body for row in tw.rows['school_show'].values() for body in row['bodytype']}
        require(any(m['method'] == USE and m['index'] == method['index']
                    and m['calls_at_least'] >= cases[-1][-1] for m in r['unhandled']),
                'reported_calls')
        for stem, item, view, occurrence in cases:
            matches = window(stem, r, events)
            require(len(matches) == 1, 'sampled_use_count')
            event, = matches
            require(event['state'] == 'IN_GAME' and event['channel'] == 'entity'
                    and event['entity_type'] == 'PlayerAvatar'
                    and event['rpc_index'] == method['index']
                    and event['arguments'] == ['bytes'] and event['positional_count'] == 1
                    and event['keyword_count'] == 0 and event['occurrence_count'] == occurrence,
                    'request_shape')
            kind = 'normal' if view is not None else 'task'
            observation = event.get('observation', {})
            require(observation.get('match') == 'owner_item'
                    and observation.get('container') == kind + '_stuffs_data'
                    and observation.get('template') == item
                    and observation.get('candidate_view') == view, 'owner_match')
            require(any(n == item for n, _, _ in bag[kind])
                    and all(n != item for other, (_, inventory) in owners.items()
                            if other != label for n, _, _ in inventory[kind]), 'owner_inventory')
            if view is not None:
                possible &= bodies(tw, item, view, level)
        require(possible, 'body_mapping')
        groups.append(sorted(possible))
    require(not set(groups[0]).intersection(groups[1]), 'distinct_body_groups')
    return groups


def verify():
    screenshots()
    tw = TwData.load()
    events = records(LOG, 814)
    labels = ('a-id', 'a-check', 'b-check', 'b-confirm',
              'b-tracking', 'b-tracked-login', 'a-doing')
    sessions = {k: session(k, events) for k in labels}
    require(len({s['session_id'] for s in sessions.values()}) == len(labels), 'session_reuse')
    require(sessions['a-id']['period'][1] < sessions['a-check']['period'][0]
            and sessions['b-check']['period'][1] < sessions['b-confirm']['period'][0]
            and sessions['b-confirm']['period'][1] < sessions['b-tracking']['period'][0]
            and sessions['b-tracking']['period'][1] < sessions['b-tracked-login']['period'][0],
            'session_order')
    for stem in ('81-clothing', '82-outfit-preview', '85-hair-preview'):
        require(not window(stem, sessions['a-id'], events), 'preview_use_sample')
    owners = history(records(WORK / 'commands.jsonl', 140), tw, sessions)
    groups = requests(tw, sessions, events, owners)
    samples = [entry for cases in REQUESTS.values() for entry in cases]
    return dict(build=BUILD, status='server-only draft', scope='record_consistency', verified=True,
                android_reports=len(sessions), concurrent_actors=len(owners),
                owner_item_samples=len(samples),
                candidate_views=sum(e[2] is not None for e in samples),
                possible_body_types=groups, identical_inventory_snapshots=[4, 7],
                startup_markers=4, net_quantity_change=0, reviewed_image_digests=len(REVIEWED),
                limits=['sampled_calls', 'untimed_commands', 'no_persistent_identity',
                        'no_automatic_visual_check', 'no_proof_of_successful_use_or_wear'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    try:
        report = verify()
        summary = json.dumps(report, ensure_ascii=False, separators=(',', ':'))
        if args.out:
            with args.out.open('x', encoding='utf8') as stream:
                stream.write(summary + '\n')
        print(summary)
    except Exception as exc:
        reason = exc.args[0] if isinstance(exc, TrialError) else (
            'output_exists' if isinstance(exc, FileExistsError) else 'invalid_or_missing_evidence')
        print(json.dumps({'verified': False, 'reason': reason}))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
