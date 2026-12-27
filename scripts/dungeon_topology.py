"""Inspect the locked TW dungeon graphs. No login, runtime mutation or archive access.

The structural graph lists even detached editor nodes. The second pass models
the *available* inputs of one player, with separate namespaces for each optional
room. It proves dependency closure only. Wire and distance tests live in
tests/integration/test_dungeon_playable_all15.py.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from hjyy.services import dungeon_flow as flow
from hjyy.services.dungeon import SUPPORTED_SPACENOS
from hjyy.services.tw_data import TwData


GATES = (flow.WAIT_KILL, flow.TRAP_CHECK, flow.DETECT_GAMEPLAY, flow.MONSTER_GAMEPLAY)
TABLES = ('event', 'quest', 'trap', 'monster', 'npc', 'navipoint',
          'dynamic_airwall', 'interactPointStuff', 'save_point')


def child_rooms(rows, events):
    for row in events.values():
        if row['No'] == flow.OPEN_GAMEPLAY:
            config = rows.get('subspace_options', {}).get(row.get('open_gameplay_id'), {})
            waits = config.get('gefangjian_guaiwusiwang', ())
            exits = config.get('wanfa_jieshu_jianting_event', ())
            for i, (wait, exit_id) in enumerate(zip(waits, exits), 1):
                yield i, (config.get(f'room{i}_no'), config.get('yesu_juqing_event'), wait, exit_id)


def inventory(rows, scene, data, rooms):
    events, quests, traps, monsters, _, nav, _, points, saves = data.values()
    incoming = set()
    issues = []

    def check(source, target, ids, space=scene):
        table = rows.get(f'spaces.s{space}.{target}', {})
        for i in ids:
            if i is None:
                continue
            if i not in table:
                issues.append(f'{source}→{space}.{target}[{i}]')
            if target == 'event':
                incoming.add(i)

    for i, row in events.items():
        ref = f'event[{i}]'
        check(ref, 'event', row.get('next_event', ()))
        check(ref, 'quest', [row.get('is_quest_updated')])
        for field, target in (
                ('npc_put', 'npc'), ('npc_removed', 'npc'), ('monster_id_released', 'monster'),
                ('monster_id_removed', 'monster'), ('monsters_id_detected', 'monster'),
                ('activate_revive_point', 'navipoint'), ('model_put', 'dynamic_airwall'),
                ('model_removed', 'dynamic_airwall'), ('trap_no_created', 'trap'),
                ('trigger_trap_id', 'trap'), ('check_trap_id', 'trap'),
                ('e_210_delete_tap', 'trap'), ('inter_put', 'interactPointStuff')):
            for room in row.get('effective_scene') or (0,):
                dest = rooms.get(room, (None,))[0] if room else scene
                check(ref, target, row.get(field, ()), dest)
        if row['No'] == flow.CUTSCENE and not row.get('anim_id'):
            issues.append(ref + '.anim_id')
        if row['No'] == flow.DIALOG:
            if 'dialog_id' in row:
                check(ref, 'dialog', [row['dialog_id']])
            else:
                issues.append(ref + '.dialog_id')
        if row['No'] == flow.REVIVE_POINT:
            for k in row.get('activate_revive_point', ()):
                if nav.get(k, {}).get('No') != 11:
                    issues.append(f'{ref}.revive[{k}]')
    for i, row in quests.items():
        check(f'quest[{i}]', 'trap', row.get('trap_id', ()))
        check(f'quest[{i}]', 'navipoint', [row.get('corresponding_quest_navipoint'),
                                         row.get('birth_point')])
        check(f'quest[{i}]', 'npc', [row.get('duiying_npc_id')])
        if row.get('is_save_point') and i not in saves:
            issues.append(f'quest[{i}].save_point')
    for i, row in saves.items():
        event = events.get(row.get('event'), {})
        quest = quests.get(i, {})
        if (event.get('is_quest_updated') != i or not quest.get('is_save_point')
                or quest.get('birth_point') not in nav):
            issues.append(f'save_point[{i}].event/birth_point')
    for i, row in traps.items():
        check(f'trap[{i}]', 'event', [row.get('trigger_event')])
        if row.get('type') == 6 and len(row.get('chuansong_zuobiao', ())) != 3:
            issues.append(f'trap[{i}].chuansong_zuobiao')
    for i, row in monsters.items():
        check(f'monster[{i}]', 'event', [row.get('jinzhan_chufa_event'),
                                         *row.get('events_triggered_by_hp', ())])
    for i, row in points.items():
        check(f'interactPointStuff[{i}]', 'event',
              (v for mode, v in zip(row.get('ai_mode', ()), row.get('ai_para', ())) if mode == 6))
    for room, (_, plot, wait, end) in rooms.items():
        check(f'room[{room}]', 'event', (plot, wait, end))
    return sorted(set(events) - incoming - {i for i, r in events.items() if r['No'] == flow.START}), issues


def simulate(rows, scene, data, chosen=None):
    """Saturate causal edges. A blocked gate may become feasible in a later pass."""
    events, quests, traps, monsters, _, _, _, points, _ = data.values()
    pending = {i for i, r in events.items() if r['No'] == flow.START}
    available = {i for i, r in monsters.items() if r.get('is_loaded')}
    armed = {i for i, r in traps.items() if r.get('is_loaded')}
    active = {i for i, r in points.items() if r.get('is_loaded')}
    done, pressed, stages, killed, bonuses = set(), set(), set(), set(), set()
    children, child_kills = set(), set()
    cleared = False
    supported = flow._CONTROL | flow._EMIT_KINDS
    while True:
        before = len(done), len(pending), len(pressed), len(killed)
        for sid in sorted(available - killed):
            row = monsters.get(sid)
            if not row or row['monster_no'] not in rows['monsters']:
                continue
            if row.get('jinzhan_chufa_event'):
                pending.add(row['jinzhan_chufa_event'])
            pending.update(row.get('events_triggered_by_hp', ()))
            killed.add(sid)
        for sid in active:
            row = points.get(sid, {})
            for mode, event in zip(row.get('ai_mode', ()), row.get('ai_para', ())):
                if mode == 6:
                    pending.add(event)
        for sid in armed - pressed:
            trap = traps.get(sid, {})
            if not trap or trap.get('type') not in (None, 0, 1):
                continue
            if trap.get('type') == 1 and not all(trap.get(k) for k in (
                    'jiaohu_wenzi', 'pre_click_icon', 'pro_click_icon', 'jiaohu_shijian')):
                continue
            pressed.add(sid)
            if trap.get('trigger_event'):
                pending.add(trap['trigger_event'])
        for i in sorted(pending - done):
            row = events.get(i, {})
            kind = row.get('No')
            if kind not in supported:
                continue
            required = set(row.get('monsters_id_detected', ()))
            if kind in (flow.WAIT_KILL, flow.MONSTER_GAMEPLAY):
                source = child_kills if row.get('effective_scene') else killed
                if not required or len(source & required) < row.get('number_killed', len(required)):
                    continue
                if kind == flow.MONSTER_GAMEPLAY and not all(
                        monsters[k]['monster_no'] in row.get('monster_gameplay_finish', ())
                        for k in required):
                    continue
            if kind == flow.TRAP_CHECK and not set(row.get('check_trap_id', ())) <= pressed:
                continue
            if kind == flow.TRIGGER_TRAP:
                targets = set(row.get('trigger_trap_id', ()))
                if not targets or not targets <= armed:
                    continue
                pressed.update(targets)
            if kind == flow.OPEN_GAMEPLAY and chosen:
                child, plot, wait, end = chosen
                if child not in rows['scene_info'][scene].get('child_ins_no', ()):
                    continue
                pending.update((plot, wait))
                child_kills.update(k for k, x in rows[f'spaces.s{child}.monster'].items()
                                   if x.get('is_loaded') and x['monster_no'] in rows['monsters'])
                if all(k in rows[f'spaces.s{child}.npc'] for k in events[end].get('npc_put', ())):
                    children.add(end)
            if kind == flow.DETECT_GAMEPLAY and not children.intersection(done):
                continue
            if kind == flow.BOSS_REWARD:
                bonuses.add(row['corresponding_boss_id'])
            available.update(row.get('monster_id_released', ()))
            armed.update(row.get('trap_no_created', ()))
            armed.difference_update(row.get('e_210_delete_tap', ()))
            active.update(row.get('inter_put', ()))
            stage = row.get('is_quest_updated')
            if stage in quests:
                stages.add(stage)
            pending.update(row.get('next_event', ()))
            done.add(i)
            cleared |= kind == flow.OVER
        if before == (len(done), len(pending), len(pressed), len(killed)):
            break
    return dict(over=cleared, events=sorted(done), quests=sorted(stages),
                waiting=sorted(pending - done), unrewarded=sorted(
                    set(rows['fuben_rewards'][scene]['boss_no']) - bonuses))


def inspect(rows, scene):
    data = {t: rows.get(f'spaces.s{scene}.{t}', {}) for t in TABLES}
    events = data['event']
    rooms = dict(child_rooms(rows, events))
    isolated, broken = inventory(rows, scene, data, rooms)
    runs = [simulate(rows, scene, data, choice) for choice in rooms.values() or [None]]
    reached = {k for run in runs for k in run['events']}
    stages = {k for run in runs for k in run['quests']}
    missing = sorted(events.keys() - reached)
    supported = flow._CONTROL | flow._EMIT_KINDS
    sources = {i for e in events.values() for i in e.get('trap_no_created', ())}
    inactive = sorted(i for i, t in data['trap'].items() if not t.get('is_loaded') and i not in sources)
    return dict(scene=scene, counts={k: len(v) for k, v in data.items()},
                kinds=dict(sorted(Counter(r['No'] for r in events.values()).items())),
                isolated=isolated, unreachable=missing, inactive_traps=inactive,
                unassigned_quests=sorted(data['quest'].keys() - stages), broken=sorted(broken),
                unreachable_gates=[i for i in missing if events[i]['No'] in GATES],
                unsupported=sorted({r['No'] for r in events.values()} - supported),
                revives=sorted(v for e in events.values() for v in e.get('activate_revive_point', ())),
                no_solo_entry=rows['scene_info'][scene].get('team_min_num', 1) > 1,
                scenarios=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true')
    parser.add_argument('scenes', type=int, nargs='*')
    args = parser.parse_args()
    rows = TwData.load().rows
    reports = [inspect(rows, s) for s in sorted(args.scenes or SUPPORTED_SPACENOS)]
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        for x in reports:
            print(x['scene'], 'events', x['counts']['event'], 'roots', x['isolated'],
                  'unreachable', x['unreachable'], 'gates', x['unreachable_gates'],
                  'traps', x['inactive_traps'], 'quests', x['unassigned_quests'],
                  'links', x['broken'], 'rooms/routes', len(x['scenarios']))
    return int(any(x['unsupported'] or x['no_solo_entry'] or any(
        r['waiting'] or r['unrewarded'] or not r['over'] for r in x['scenarios']) for x in reports))


if __name__ == '__main__':
    raise SystemExit(main())
