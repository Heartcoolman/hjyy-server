"""Read one HJYY-Dev session. Rendering and actual travel require separate evidence."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

LOGS = Path(__file__).resolve().parents[1] / 'runtime' / 'HJYY-Dev/server/logs'
WORLD_LOGS = LOGS.parents[1] / 'm1-server/logs'
PAIR_LOGS = LOGS.parents[1] / 'm1c-server/logs'
TRAVEL_LOGS = LOGS.parents[1] / 'm1d-server/logs'
TOUR_LOGS = LOGS.parents[1] / 'm1g-server/logs'
PEER_FIELDS = {'base.level', 'base.school', 'base.nickname', 'base.body_type',
               'equip_views.hide_weapon'}
ALLOWED_PEER_FIELDS = PEER_FIELDS | {
    'equip_views.dress_views', 'equip_views.dress_pos', 'equip_views.EquipView',
}
CATALOG_COMBAT = {
    'combat.in_battle', 'combat.in_manual_battle', 'combat.target_id', 'buffs_data.control', 'buffs_data.pt_attack',
    'buffs_data.pt_skill', 'buffs_data.pt_hit', 'buffs_data.pt_normal_hit', 'buffs_data.pt_special_hit',
}
CATALOG_TEAM = {'team.team_id', 'team.leader_id', 'team.capacity', 'team.cs_team_tag',
                'team.cs_team_members'}
CATALOG_TITLE = {'title.equip_title', 'title.auto', 'title.speed'}
# TW other_avatar/replace_effect:26–28. Both inventories remain private.
CATALOG_EFFECTS = {'replace_effect.equip_no', 'replace_effect.fly_no', 'replace_effect.effects'}
CATALOG_FALL = {'fall.is_disabled', 'fall.is_during_recover', 'fall.remain_progress',
                'fall.fall_recover_ts', 'fall.help_target', 'fall.helper_num',
                'fall.help_speedup', 'fall.recover_mates'}
CATALOG_VITALS = {
    'attr.HP', 'attr.HP_MAX', 'attr.QINGGONG_VALUE',
    'attr.SPD_SLOW', 'attr.SPD_FAST', 'attr.SPD_RIDE_FAST',
    'jump.InWater', 'jump.InDeepWater',
    'mount.is_riding', 'mount.used_mount', 'mount.is_flying', 'mount.riding_mode',
    'mounts_data.has_mounts', 'mounts_data.dress_mount', 'mounts_data.dress_mounts',
}


def rows(directory, name):
    path = directory / name
    for part in (directory / (name + '.2'), directory / (name + '.1'), path):
        if part != path and not part.is_file():
            continue
        with part.open(encoding='utf8') as stream:
            for line in stream:
                yield json.loads(line)


def report(directory, session=None):
    states = list(rows(directory, 'sessions.jsonl'))
    if not states:
        raise ValueError('尚未记录连接')
    # Never substitute an older successful login when the latest attempt failed.
    if session is None:
        session = states[-1]['session_id']
    states = [r for r in states if r['session_id'] == session]
    if not states:
        raise ValueError('未找到指定会话')

    def selected(name):
        return (r for r in rows(directory, name) if r.get('session_id') == session)

    packets = list(selected('protocol.jsonl'))
    origin = next((r['timestamp'] for r in states if r['state'] == 'IN_GAME'), None)

    def offsets(name):
        return [round(r['timestamp'] - origin, 3) for r in packets
                if origin is not None and r['state'] == 'IN_GAME' and r['event'] == 'receive'
                and r.get('rpc_name') == name]

    maps = [dict(state=r['state'], missing_count=r['missing_count'],
                 current_map_missing=r['current_map_missing'])
            for r in packets if r['event'] == 'map_resources']
    unhandled = {(r['channel'], r['entity_type'], r['rpc_index']) for r in selected('unknown_rpc.jsonl')}
    totals = [r for r in packets if r['event'] == 'movement_total']
    summary = totals[-1] if totals else {}
    return dict(session_id=session, states=[r['state'] for r in states],
                map_reports=maps, heartbeat_seconds=offsets('avatar_heart_bit'),
                time_request_seconds=offsets('time_sync'),
                entity=summary.get('entity'), simulated=summary.get('simulated'),
                run_stop_requests=len(offsets('rpc_stop_run')),
                accepted_moves=summary.get('accepted'),
                accepted_moves_at_least=max((r['count'] for r in packets
                                             if r['event'] == 'accepted_move'), default=0),
                rejected_moves=sum(r['event'] == 'rejected_move' for r in packets),
                unhandled_methods=len(unhandled), server_errors=sum(1 for _ in selected('errors.log')))


def world_report(directory, session=None):
    """Summarize recorded sends. Only client observation can confirm rendering."""
    result = report(directory, session)

    def selected(filename):
        return (r for r in rows(directory, filename) if r.get('session_id') == result['session_id'])

    methods = {}
    for r in selected('unknown_rpc.jsonl'):
        key = r['channel'], r['entity_type'], r['rpc_index']
        name = r.get('rpc_name') or ''
        if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,99}', name):
            name = None
        count = max(r['occurrence_count'], methods.get(key, {}).get('calls_at_least', 0))
        methods[key] = dict(channel=key[0], entity=key[1], index=key[2], method=name,
                            calls_at_least=count)
    for packet in selected('protocol.jsonl'):
        if packet['event'] == 'unhandled_totals':
            for channel, entity, index, count in packet['methods']:
                key = channel, entity, index
                if key in methods:
                    item = methods[key]
                    item['calls_at_least'] = max(count, item['calls_at_least'])
    result['unresolved_methods'] = sum(v['method'] is None for v in methods.values())
    result['unhandled'] = sorted(methods.values(), key=lambda x: (-x['calls_at_least'], x['index']))
    live, events, changed = set(), Counter(), Counter()
    timeline, anomalies = [], []
    replay = {k: Counter() for k in ('owner', 'peer', 'monster', 'npc')}
    sync = {k: Counter() for k in replay}
    peers, previous, catalog = {}, {}, set()
    for record in selected('world.jsonl'):
        action = record['event']
        events[action] += 1
        # A frozen request belongs to a session, not to an observed entity.
        if action == 'frozen_feature_rejected':
            continue
        key = record['epoch'], record['observer'], record['target']
        role = ('owner' if key[1] == key[2] else 'peer') if record['kind'] == 'Avatar' else record['kind'].lower()
        if role in replay:
            if action == 'update' and 'replay' in record:
                replay[role].update(record['replay'])
            if action == 'sync':
                sync[role][record['sync_event']] += 1
        if record['kind'] == 'Avatar' and key[1] != key[2]:
            peer = peers.setdefault(key[2], dict(observer=key[1], events=[], positions=0,
                                                stop_frames=0, turns=0, updates=[],
                                                omitted_speeds=0, field_issues=[]))
            if action in ('create', 'remove', 'leave'):
                peer['events'].append(dict(event=action, distance=record.get('distance')))
                previous.pop(key, None)
            if action == 'create':
                fields = set(record.get('fields', []))
                catalog.discard(key)
                if record.get('catalog_vitals') is True:
                    catalog.add(key)
                    good = (PEER_FIELDS | CATALOG_VITALS <= fields
                            <= ALLOWED_PEER_FIELDS | CATALOG_VITALS | CATALOG_COMBAT | CATALOG_TEAM
                            | CATALOG_TITLE | CATALOG_FALL | CATALOG_EFFECTS
                            and 'alive_marker' not in record)
                else:
                    good = (PEER_FIELDS <= fields <= ALLOWED_PEER_FIELDS
                            and record.get('alive_marker') is True)
                if not good:
                    peer['field_issues'].append('unexpected_snapshot')
            if action == 'update':
                fields = set(record.get('fields', []))
                allowed = ALLOWED_PEER_FIELDS
                if key in catalog:
                    allowed = (allowed | CATALOG_VITALS | CATALOG_COMBAT | CATALOG_TEAM
                               | CATALOG_TITLE | CATALOG_FALL | CATALOG_EFFECTS)
                if not fields or not fields <= allowed:
                    peer['field_issues'].append('unexpected_update')
                peer['updates'].extend(sorted(fields & allowed))
            if action == 'position':
                if key not in live:
                    anomalies.append('position_without_create')
                peer['positions'] += 1
            if action in ('create', 'position') and 'motion' in record:
                motion = record['motion']
                prior = previous.get(key)
                if prior:
                    if motion[4] is None:
                        peer['omitted_speeds'] += 1
                    if prior[4] != 0 and motion[4] == 0:
                        peer['stop_frames'] += 1
                    if prior[3] != motion[3]:
                        peer['turns'] += 1
                previous[key] = motion
        if action == 'update':
            changed.update(record.get('fields', ()))
            if key[1] != key[2] and key not in live:
                anomalies.append('update_without_create')
            continue
        if action == 'create':
            if key in live:
                anomalies.append('duplicate_create')
            live.add(key)
        elif action in ('leave', 'remove'):
            if key not in live:
                anomalies.append('exit_without_create')
            live.discard(key)
        if record['kind'] == 'Npc':
            timeline.append({k: record[k] for k in (
                'event', 'target', 'placement', 'template', 'distance', 'epoch') if k in record})
    result['world'] = dict(events=dict(events), changed_fields=dict(changed),
                           npc_events=timeline, peers=peers, sequence_issues=anomalies,
                           replay={k: dict(v) for k, v in replay.items() if v},
                           sync={k: dict(v) for k, v in sync.items() if v})
    result['non_rpc_gaps'] = [{k: row[k] for k in ('category', 'subject', 'reason')}
                              for row in selected('gaps.jsonl') if row['category'] != 'rpc']
    return result


def travel_report(directory, session=None):
    result = world_report(directory, session)
    timeline, reasons = [], Counter()
    for row in rows(directory, 'protocol.jsonl'):
        if row.get('session_id') != result['session_id']:
            continue
        event = row['event']
        if event == 'rejected_move':
            reasons[row.get('reason', 'unclassified')] += 1
        if event in ('local_relocation', 'checked_position', 'position_correction', 'map_change',
                     'map_arrival', 'map_return_unconfirmed', 'test_omitted_arrival',
                     'action_notice', 'action_rejected', 'jump_settled', 'jump_recovery',
                     'chat_accepted', 'chat_delivered', 'chat_rejected'):
            timeline.append({key: row[key] for key in (
                'timestamp', 'event', 'source', 'reason', 'position', 'yaw', 'speed',
                'cause', 'dest', 'scene', 'epoch', 'rpc_name', 'code', 'components',
                'channel', 'recipients') if key in row})
    result['travel'] = dict(rejected=dict(reasons),
                            events=dict(Counter(row['event'] for row in timeline)),
                            timeline=timeline)
    return result


def catalog_logs(name, lab=LOGS.parents[1]):
    if not re.fullmatch(r'catalog-(copy|fresh)-[a-z0-9_]{8}', name):
        raise ValueError('仅支持独立实验目录名')
    directory = lab / name
    marker = directory / '.lab-session'
    logs = directory / 'logs'
    if (logs.resolve() != logs or not marker.is_file() or marker.is_symlink()
            or marker.read_text() != name or not logs.is_dir()):
        raise ValueError('未找到独立实验标记或日志')
    return logs


def catalog_summary(directory, *, latest=False):
    """Count recorded deliveries across restarts without exposing account or instance IDs."""
    since = None
    if latest:
        for record in rows(directory, 'server.log') if (directory / 'server.log').is_file() else ():
            if record['event'] == 'started':
                since = record['timestamp']
        if since is None:
            raise ValueError('未找到本轮服务的启动时间')
    sessions = list(dict.fromkeys(row['session_id'] for row in rows(directory, 'sessions.jsonl')
                                 if row['state'] == 'IN_GAME' and (since is None or row['timestamp'] >= since)))
    calls, protocol, replay, sync = Counter(), Counter(), defaultdict(Counter), defaultdict(Counter)
    sent, teams, stacks = Counter(), defaultdict(Counter), defaultdict(Counter)
    skills, partial_hits, denied_cues = Counter(), Counter(), Counter()
    summaries = []
    for sid in sessions:
        report = world_report(directory, sid)
        world = report['world']
        for name, data in world['replay'].items():
            replay[name].update(data)
        for name, data in world['sync'].items():
            sync[name].update(data)
        issues = [issue for peer in world['peers'].values() for issue in peer['field_issues']]
        summaries.append(dict(moves=report['accepted_moves'], rejected=report['rejected_moves'],
                              simulated=report['simulated'], connected='CLOSED' not in report['states'],
                              events=world['events'], peers=len(world['peers']), field_issues=issues,
                              sequence_issues=world['sequence_issues'], errors=report['server_errors'],
                              unhandled=report['unhandled_methods']))
    snapshots = Counter()
    for record in rows(directory, 'world.jsonl'):
        if (record.get('session_id') in sessions and record['event'] == 'create'
                and record.get('kind') == 'Avatar' and record.get('empty_plans') == 10):
            snapshots['peer'] += 1
    for record in rows(directory, 'protocol.jsonl'):
        if record.get('session_id') not in sessions:
            continue
        protocol[record['event']] += 1
        if record['event'] == 'avatar_snapshot' and record.get('empty_plans') == 10:
            snapshots['owner'] += 1
        # Only server-defined numeric codes. Exclude player IDs, positions,
        # team identifiers, conversation content and RPC arguments.
        if record['event'] == 'team_event':
            code, result = record.get('code'), record.get('result')
            if type(code) is int and type(result) is int:
                teams[code][result] += 1
        elif record['event'] == 'buff_stack':
            buff, count = record.get('buff'), record.get('stacks')
            if type(buff) is int and type(count) is int:
                stacks[buff][count] += 1
        elif record['event'] == 'skill_begin' and type(record.get('skill')) is int:
            skills[record['skill']] += 1
        elif (record['event'] == 'damage_component_unavailable'
              and record.get('component') == 'PRO_DMG' and type(record.get('skill')) is int):
            partial_hits[record['skill']] += 1
        elif record['event'] == 'combat_cue_rejected':
            reason = record.get('reason')
            if isinstance(reason, str) and re.fullmatch('[a-z_]{1,60}', reason):
                denied_cues[reason] += 1
        name = record.get('rpc_name')
        if (record['event'] in ('receive', 'send') and isinstance(name, str)
                and re.fullmatch('[A-Za-z_][A-Za-z_0-9]{0,99}', name)):
            target = calls if record['event'] == 'receive' else sent
            target[name] += 1
    return dict(sessions=summaries, replay=dict(replay), sync=dict(sync),
                sent=dict(sent), team_results=dict(teams), buff_stacks=dict(stacks),
                skill_starts=dict(skills), casts_without_element_damage=dict(partial_hits),
                rejected_combat_cues=dict(denied_cues),
                protocol=dict(protocol), received=dict(calls), empty_plan_snapshots=dict(snapshots))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='只读检查实验服的单次会话，时间从进入 IN_GAME 开始计算。')
    parser.add_argument('--session', help='完整 session_id，默认取最后一条会话记录')
    lab = parser.add_mutually_exclusive_group()
    lab.add_argument('--m1', action='store_true', help='检查独立 M1 服务端的场景、属性和缺口日志')
    lab.add_argument('--pair', action='store_true', help='检查双人实验服的视野、移动、停步和公开字段')
    lab.add_argument('--travel', action='store_true', help='检查定位实验服的位置、速度、拒绝原因和纠偏')
    lab.add_argument('--tour', action='store_true', help='检查连续游玩实验服的会话')
    lab.add_argument('--catalog-run', help='指定独立副本目录名，默认汇总所有进场会话')
    parser.add_argument('--latest', action='store_true', help='仅汇总独立副本最近一次启动后的进场会话')
    args = parser.parse_args()
    if args.latest and (not args.catalog_run or args.session):
        parser.error('--latest 只适用于未指定会话的 --catalog-run 汇总')
    try:
        if args.catalog_run:
            directory = catalog_logs(args.catalog_run)
            result = world_report(directory, args.session) if args.session else catalog_summary(
                directory, latest=args.latest)
        elif args.travel or args.tour:
            result = travel_report(TOUR_LOGS if args.tour else TRAVEL_LOGS, args.session)
        elif args.pair:
            result = world_report(PAIR_LOGS, args.session)
        else:
            result = world_report(WORLD_LOGS, args.session) if args.m1 else report(LOGS, args.session)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
