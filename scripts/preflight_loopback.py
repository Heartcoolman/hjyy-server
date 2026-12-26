"""Replay only complete, observed zero-argument requests against a disposable copy.

The journal does not contain payloads. Do not guess arguments for other
requests. Rank page numbers and the correlation token come from RankService
:39,80,204-220 and the current local entity, independent of that journal.
"""
from collections import Counter
import json
from unittest.mock import patch

from hjyy.services import guides, xiuwei_rank as ranks
from hjyy.sync.schema import View
from tests.integration import test_dungeon_coop as coop
from tests.integration.preflight_realm import realm
from scripts.preflight_server import compare, required_keys


def observed(logs, routes, catalog):
    with (logs / 'protocol.jsonl').open() as stream:
        for line in stream:
            record = json.loads(line)
            if record.get('event') != 'receive' or record.get('state') != 'IN_GAME':
                continue
            name = record.get('rpc_name')
            method, row = routes.get(name), catalog.by_name.get(name)
            if (method and row and method.signatures == {(0, 0)}
                    and (0, 0) in row.sampled_arities and name != 'logout_manually'):
                yield name


def guide_replay(player, tw, logs):
    """Rewind just the guides started in R6. Never write the reconstructed state."""
    sessions = {}
    with (logs / 'protocol.jsonl').open() as stream:
        for line in stream:
            row = json.loads(line)
            if row['event'] in ('scene_entered', 'map_arrival', 'guide_transition'):
                sessions.setdefault(row['session_id'], []).append(row)
    # R6 four overlapping sections. Only undo the new starts the journal
    # proves were saved. Keep other prerequisites from the restored role.
    selected = [rows for rows in sessions.values() if
                any(r.get('section') in (165, 166, 167, 168) for r in rows)]
    if not selected:
        return {}
    props = player.actor.properties
    data = {k: props.snapshot_root(k, View.STORE)
            for k in ('base', 'guides', 'tasks_data', 'tasks_finish_map', 'jump') if props.has_root(k)}
    bag = data['guides']
    starts = {r['section'] for rows in selected for r in rows
              if r.get('rpc_name') == guides.START and r.get('result') == 'saved'}
    for key, record in list(bag.items()):
        if isinstance(record, dict) and record['No'] in starts:
            del bag[key]
            bag['count'] -= 1
    counts = Counter()
    for rows in selected:
        progress = guides.Progress()
        scene = None
        for row in rows:
            if row['event'] != 'guide_transition':
                scene = row['scene']
                progress = progress.for_epoch(progress.epoch + 1)
                continue
            if not scene or 'section' not in row:
                counts['incomplete'] += 1
                continue
            name, section = row['rpc_name'], row['section']
            args = (section,)
            if name == guides.STEP:
                if 'step' not in row or 'phase' not in row:
                    counts['incomplete'] += 1
                    continue
                args += (row['step'], int(row['phase'] == 'begin'))
            trial = progress.for_epoch(progress.epoch)
            try:
                changed = guides.apply(data, tw, scene, trial, name, args, row['timestamp'],
                                       auto_chapter=True)
            except guides.GuideError as exc:
                counts['rejected'] += 1
                counts[str(exc)] += 1
            else:
                counts['written' if changed else 'unchanged'] += 1
                counts['finished'] += int(name == guides.FINISH and changed)
                progress = trial
    guides.validate(data, tw)
    return counts


async def exercise(source, catalog, reads):
    """Check actual callback scalar types, including dynamically dispatched replies."""
    required = required_keys(reads)
    results = Counter()
    events, issues, review = Counter(), [], []
    async with realm(source) as (server, raw, player):
        names = {row.index: name for name, row in catalog.by_name.items() if row.s2c_decls}
        routes = server.avatar_members.current.by_name
        logs = source.parent.parent / 'logs'
        calls = list(dict.fromkeys(observed(logs, routes, catalog)))
        replay = guide_replay(player, server.world.tw, logs)
        if replay.get('rejected'):
            issues.append(('guide', 'rejected', replay['rejected']))
        with patch.dict(coop.IDX_MAP, names):
            peer = coop.Peer(raw, raw.properties)
            try:
                if not calls:
                    raise ValueError('No replayable TW requests in the selected journal')
                for name in calls:
                    await peer.call(name)
                # Same-stream barrier. Silent notifications do not require an ack.
                await peer.call('rpc_get_attr', [b'XIUWEI'])
                await peer.wait_for(lambda: peer.has_rpc('rpc_get_attr_back'), timeout=15)
                boards = server.world.tw.rows['rank_name_to_config']
                for board in boards:
                    await peer.call('rank_get_ranklist', board, ranks.FIRST_PAGE)
                    await peer.call('rank_get_my_data', board, raw.entity.id)
                    await peer.wait_for(lambda: peer.has_rpc(ranks.MY_DATA))
                    page, = peer.expect_rpc(ranks.RANKLIST)
                    mine, token = peer.expect_rpc(ranks.MY_DATA)
                    for name, values in ((ranks.RANKLIST, [page]), (ranks.MY_DATA, [mine, token])):
                        events[name] += 1
                        for issue in compare('loopback', name, values, catalog.by_name[name].s2c_decls, required):
                            (review if issue[0] == 'key_review' else issues).append(issue)
                    if (page['rank_name'] != board.encode() or page['r'] not in (0, 1)
                            or page['page'] != ranks.FIRST_PAGE or type(page['rank']) is not list
                            or mine['my_rank'] != page['my_rank'] or token != raw.entity.id
                            or mine['my_data'] != page['my_data']
                            or not page['r'] and (page['rank'] or mine['my_data'] or mine['my_rank'] != -1)):
                        issues.append(('board', board))
                    results['ranked' if page['r'] else 'closed'] += 1
                for name, values in peer.inbox:
                    row = catalog.by_name.get(name)
                    if not row:
                        review.append(('unresolved', name))
                        continue
                    events[name] += 1
                    for item in compare('loopback', name, values, row.s2c_decls, required):
                        (review if item[0] == 'key_review' else issues).append(item)
                if server._errors or player.session.state != 'IN_GAME':
                    issues.append(('session', 'unexpected_error'))
            finally:
                await peer.close()
    return dict(requests=calls, events=events, boards=results, guide=replay, failures=issues, review=review)
