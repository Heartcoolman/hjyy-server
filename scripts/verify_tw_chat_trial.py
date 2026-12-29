"""Read the closed TW world chat trial and emit counts only. See docs/tw_chat_trial.md."""
import argparse
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from hjyy.services.tables import BUILD, unique
from hjyy.services.tw_data import TwData

LAB = ROOT / 'runtime' / 'HJYY-Dev'
CHECKS = LAB / 'checks/tw-live'
LOGS = LAB / 'catalog-server/logs'
MARKS = {
    14: 'three', 15: 'ten', 16: 'early', 18: 'eleven', 19: 'twenty', 20: 'twentyone',
    21: 'below', 22: 'exact', 23: 'chatcard', 101: 'rejoin', 135: 'chat-normal',
    139: 'typed', 143: 'cloud',
}
# One-based terminal line numbers. The middle column is an acknowledged change
# between the initial snapshot and the debit, not another balance observation.
RECEIPTS = {
    14: (7, None, 36), 15: (8, 35, 37), 18: (42, None, 44), 19: (43, None, 45),
    20: (47, None, 49), 22: (51, 52, 53), 101: (114, None, 118),
    135: (156, None, 162), 139: (165, None, 171), 143: (166, 169, 172),
}
PAIRS = {'main': (14, 15, 16, 18, 19, 20, 21, 22, 23), 'check': (101,),
         'track-check': (135,), 'bubbles': (139, 143)}
REVIEWED = {
    '143-cloud': '33c04a40dbb2b6d8f87c364c0c737dd5cf8b6d3e767d092cf5ee905d6523df42',
    '144-both-portraits': '4e70ac28a11002a50e98cf5754f5053327ffeba43330ae4142102907eb79dd2a',
}


class EvidenceError(Exception):
    """Only constant diagnostic labels may leave this script on failure."""


def need(ok, step):
    if not ok:
        raise EvidenceError(step)


def _rows(path):
    with path.open('rb') as f:
        for line in f:
            yield json.loads(line, object_pairs_hook=unique)


def _windows():
    windows = {}
    shots = {'17-lv11', '144-both-portraits'}
    end = 0
    for n, label in MARKS.items():
        stem = f'{n}-{label}'
        start, stop = (float((CHECKS / f'{stem}.{ext}').read_text()) for ext in ('start', 'stop'))
        need(end < start < stop, 'window_order')
        windows[n] = start, stop
        end = stop
        if n <= 101:
            shots.update((stem + '-0-a', stem + '-0-b'))
        else:
            shots.add(stem)
    for name in shots:
        data = (CHECKS / 'shots' / (name + '.png')).read_bytes()
        need(data.startswith(b'\x89PNG\r\n\x1a\n'), 'screenshot_header')
        if name in REVIEWED:
            need(sha256(data).hexdigest() == REVIEWED[name], 'reviewed_file_changed')
    return windows, len(shots)


def _closed_pairs(windows):
    """Only the eight named reports select sessions. Do not follow the running server."""
    reports, pairs = {}, {}
    for group, trials in PAIRS.items():
        pair = {}
        for side in ('a', 'b'):
            path = CHECKS / f'report-{side}-{group}.json'
            r = json.loads(path.read_bytes(), object_pairs_hook=unique)
            sid = r['session_id']
            need(r['simulated'] is False and r['server_errors'] == 0 and r['heartbeat_seconds']
                 and r['states'][-2:] == ['IN_GAME', 'CLOSED'] and sid not in reports,
                 'closed_android_report')
            reports[sid] = r
            pair[sid] = r['entity']
        need(len(set(pair.values())) == 2, 'distinct_peers')
        for n in trials:
            pairs[n] = pair
    history = {sid: [] for sid in reports}
    closed = set()
    for event in _rows(LOGS / 'sessions.jsonl'):
        sid = event['session_id']
        if sid in history:
            history[sid].append(event)
            if event['state'] == 'CLOSED':
                closed.add(sid)
        if closed == reports.keys():
            break
    for sid, rows in history.items():
        need([r['state'] for r in rows] == reports[sid]['states'], 'session_history')
    for n, pair in pairs.items():
        start, stop = windows[n]
        need(all(history[s][-2]['timestamp'] <= start < stop <= history[s][-1]['timestamp']
                 for s in pair), 'peers_in_game')

    cutoff = max(h[-1]['timestamp'] for h in history.values())
    started, runs = None, []
    for row in _rows(LOGS / 'server.log'):
        if row['event'] == 'started':
            started = row['timestamp']
        elif row['event'] == 'stopped' and started is not None:
            runs.append((started, row['timestamp']))
            started = None
            if runs[-1][1] >= cutoff:
                break
    matched = []
    for trials in PAIRS.values():
        pair = pairs[trials[0]]
        run, = [r for r in runs if all(r[0] <= history[s][0]['timestamp']
                                       and history[s][-1]['timestamp'] <= r[1] for s in pair)]
        matched.append(run)
    need(all(a[1] < b[0] for a, b in zip(matched, matched[1:])), 'distinct_server_runs')
    return pairs


def _events(windows, pairs):
    batches = {n: [] for n in windows}
    for event in _rows(LOGS / 'protocol.jsonl'):
        t = event['timestamp']
        if t > windows[143][1]:
            break
        if (event.get('rpc_name') not in ('chat_send_message', 'chat_rpc_receive_chat_message')
                and event['event'] != 'world_chat_debited'
                and not event['event'].startswith('chat_')):
            continue
        for n, (start, stop) in windows.items():
            if start <= t <= stop and event['session_id'] in pairs[n]:
                batches[n].append(event)
    debits = {}
    for n, events in batches.items():
        if n not in RECEIPTS:
            need(not events, 'unexpected_chat_in_quiet_window')
            continue
        need(len(events) == 7 and all(e['state'] == 'IN_GAME' for e in events),
             'chat_event_count')
        request, debit, accept, *outbound = events
        sender = request['session_id']
        need(request['event'] == 'receive' and request['rpc_name'] == 'chat_send_message'
             and debit['event'] == 'world_chat_debited' and accept['event'] == 'chat_accepted'
             and sender == debit['session_id'] == accept['session_id']
             and accept['channel'] == 'world' and accept['recipients'] == 2, 'one_world_debit')
        for sid in pairs[n]:
            sent, delivered = [e for e in outbound if e['session_id'] == sid]
            need(sent['event'] == 'send' and sent['rpc_name'] == 'chat_rpc_receive_chat_message'
                 and delivered['event'] == 'chat_delivered' and delivered['channel'] == 'world',
                 'one_delivery_per_peer')
        debits[n] = (pairs[n][sender], debit['revision'], debit['timestamp'])
    return debits


def _terminal():
    wanted = {i for triplet in RECEIPTS.values() for i in triplet if i is not None}
    wanted.update((50, 164, 167, 168, 170))
    return {n: (c['input'].split(), json.loads(c['output'], object_pairs_hook=unique))
            for n, c in enumerate(islice(_rows(CHECKS / 'commands.jsonl'), max(wanted)), 1)
            if n in wanted}


def _actor_row(command, entity, verb):
    parts, reply = command
    need(parts[:3] == ['@as', str(entity), '@' + verb]
         and (verb == 'dump' or reply['command'] == verb), 'terminal_actor')
    return parts[3:], reply


def _balances(commands, debits, tariff):
    observations = {}
    for n, (prior, change, final) in RECEIPTS.items():
        entity, revision, _ = debits[n]
        _, before = _actor_row(commands[prior], entity, 'dump')
        _, after = _actor_row(commands[final], entity, 'dump')
        level, gold = before['level'], before['gold']
        if change:
            verb = 'lv' if n == 15 else 'fixture'
            values, ack = _actor_row(commands[change], entity, verb)
            need(before['revision'] + 1 == ack['revision'] == revision - 1, 'receipt_order')
            if verb == 'lv':
                level = int(values[0])
            else:
                need(values[0] == 'gold', 'balance_currency')
                gold = int(values[1])
        else:
            need(before['revision'] == revision - 1, 'snapshot_order')
        cost = tariff.price(level)
        need(after['revision'] == revision and level == after['level'] >= tariff.minimum
             and gold - after['gold'] == cost and after['gold'] >= 0, 'table_price')
        observations[n] = dict(level=level, cost=cost, remaining=after['gold'],
                               initial=gold, seconds=tariff.cooldown(level))
    expected = [tariff.minimum, tariff.levels[0], tariff.levels[0] + 1,
                tariff.levels[1], tariff.levels[1] + 1]
    need([observations[n]['level'] for n in (14, 15, 18, 19, 20)] == expected,
         'sampled_band_edges')
    return observations


def _quiet_windows(windows, commands, debits, balances):
    # Session timestamps establish the intervals. The terminal record has no
    # timestamps, so it cannot independently identify a click or a UI warning.
    need(debits[14][0] != debits[15][0] and balances[14]['remaining'] >= balances[14]['cost']
         and all(0 < windows[16][1] - debits[n][2] < balances[n]['seconds'] for n in (14, 15)),
         'cooldown_interval')
    for previous, later in ((14, 18), (15, 19), (18, 20), (19, 22)):
        interval = debits[later][2] - debits[previous][2]
        need(debits[previous][0] == debits[later][0] and interval > balances[previous]['seconds'],
             'resend_after_table_cooldown')
    sender, revision, _ = debits[22]
    values, ack = _actor_row(commands[50], sender, 'fixture')
    _, below = _actor_row(commands[51], sender, 'dump')
    need(debits[19][0] == sender and windows[21][0] - debits[19][2] > balances[19]['seconds']
         and values[0] == 'gold' and ack['revision'] == below['revision'] == revision - 2
         and int(values[1]) == below['gold'] == balances[22]['cost'] - 1
         and balances[22]['initial'] == balances[22]['cost'] and balances[22]['remaining'] == 0,
         'balance_boundary')


def _reload(commands, pairs, debits, balances):
    def status(line):
        parts, reply = commands[line]
        players = reply['players']
        guids = set(pairs[139].values())
        need(parts == ['@status'] and len(players) == 2 and {p['guid'] for p in players} == guids
             and all(not p['pending'] and guids - {p['guid']} <= set(p['visible'])
                     for p in players),
             'peers_during_reload')
        return {p['guid']: p['revision'] for p in players}

    need(debits[135][1] + 1 == debits[139][1]
         and balances[135]['remaining'] == balances[139]['initial'], 'restart_balance')
    parts, result = commands[167]
    before, live, final = (status(i) for i in (164, 168, 170))
    first, other = debits[139][0], debits[143][0]
    need(parts == ['@reload', 'tables'] and result['reloaded'] == 'tables' and before == live
         and first != other and pairs[139] == pairs[143]
         and live[first] + 1 == final[first] == debits[139][1]
         and live[other] + 2 == final[other] == debits[143][1], 'two_way_after_reload')


def verify():
    windows, pictures = _windows()
    pairs = _closed_pairs(windows)
    debits = _events(windows, pairs)
    commands = _terminal()
    tariff = TwData.load().chat_price()
    balances = _balances(commands, debits, tariff)
    _quiet_windows(windows, commands, debits, balances)
    _reload(commands, pairs, debits, balances)
    edges = {k: [balances[k][field] for field in ('level', 'cost', 'seconds')]
             for k in (14, 15, 18, 19, 20)}
    return dict(ok=True, build=BUILD, environment='offline_android_pair', windows=len(windows),
                closed_sessions=len({s for pair in pairs.values() for s in pair}),
                server_runs=len(PAIRS), charged_once=len(debits),
                messages_delivered_once_per_peer=len(debits),
                deliveries=sum(len(pairs[n]) for n in debits),
                total_gold_charged=sum(b['cost'] for b in balances.values()),
                level_cost_seconds_by_window=edges,
                adjacent_snapshots=[n for n, (_, ack, _) in RECEIPTS.items() if not ack],
                bridged_by_receipt=[n for n, (_, ack, _) in RECEIPTS.items() if ack],
                no_chat_uplink=sorted(windows.keys() - debits.keys()),
                cooldown_interval_no_uplink=True, below_then_exact_price=True,
                restart_rejoin=True, two_way_after_reload=True,
                screenshot_headers=pictures, reviewed_files_unchanged=len(REVIEWED),
                unverified_by_logs=['ui_rejection_reason', 'exact_cooldown_cutoff',
                                    'message_type_value',
                                    'portrait_and_level_display', 'cooldown_across_restart'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path,
                        help='另存为新的 JSON 文件，不覆盖已有文件')
    args = parser.parse_args(argv)
    try:
        result = verify()
        text = json.dumps(result, sort_keys=True, allow_nan=False)
        if args.out:
            with args.out.open('x', encoding='utf-8') as output:
                print(text, file=output)
    except EvidenceError as error:
        print(json.dumps(dict(ok=False, check=str(error))))
        return 1
    except FileExistsError:
        print(json.dumps(dict(ok=False, check='output_exists')))
        return 1
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError):
        print(json.dumps(dict(ok=False, check='evidence_or_output')))
        return 1
    print(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
