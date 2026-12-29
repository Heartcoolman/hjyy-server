"""Inspect the locked TW dungeon graphs. No login, runtime mutation or archive access.

The structural graph lists even detached editor nodes. The second pass models
the *available* inputs of one player, with separate namespaces for each optional
room. It proves dependency closure only. Wire and distance tests live in
tests/integration/test_dungeon_playable_all15.py.
"""
import argparse
from collections import Counter
from itertools import combinations, product
import json
from pathlib import Path
import sys

if __name__ == '__main__':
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
    events, quests, traps, monsters, npcs, nav, _, points, saves = (data[k] for k in TABLES)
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
        if len(row.get('next_event_delay', ())) > len(row.get('next_event', ())):
            issues.append(ref + '.next_event_delay')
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
        if row.get('events_triggered_by_hp') and len(row.get('trigger_hp_percent', ())) != len(
                row['events_triggered_by_hp']):
            issues.append(f'monster[{i}].trigger_hp_percent')
        if row.get('popo_talk_content') and not (
                len(row['popo_talk_content']) == len(row.get('popo_talk_trigger', ()))
                == len(row.get('popo_talk_duration', ()))):
            issues.append(f'monster[{i}].popo_talk')
        if row.get('monster_no') not in rows['monsters']:
            issues.append(f'monster[{i}].monster_no')
    for i, row in npcs.items():
        if row.get('npc_no') not in rows['npcs']:
            issues.append(f'npc[{i}].npc_no')
    for i, row in nav.items():
        if row.get('No') == 2 and len(row.get('qinggong_coordinate', ())) != 3:
            issues.append(f'navipoint[{i}].qinggong_coordinate')
    for i, row in points.items():
        check(f'interactPointStuff[{i}]', 'event',
              (v for mode, v in zip(row.get('ai_mode', ()), row.get('ai_para', ())) if mode == 6))
    for room, (_, plot, wait, end) in rooms.items():
        check(f'room[{room}]', 'event', (plot, wait, end))
    return sorted(set(events) - incoming - {i for i, r in events.items() if r['No'] == flow.START}), issues


def _usable_point_events(rows, row, present, npcs):
    key = f"{row.get('No')}_{row.get('state')}"
    config = rows['com_change'].get(key)
    if not config or not config.get('change_way_1') or key not in rows['components']:
        return
    controllers = set(row.get('npc_id') or present) & present
    if not any(npcs[i]['npc_no'] in row.get('npc_no', ()) for i in controllers):
        return
    for mode, event, action in zip(row.get('ai_mode', ()), row.get('ai_event', ()), row.get('ai_para', ())):
        if mode == 6 and rows['npc_talk_event'].get(event, {}).get('name') == 'interact_event':
            yield action


def simulate(rows, scene, data, chosen=None, *, survivors=frozenset()):
    """Saturate causal edges. A blocked gate may become feasible in a later pass."""
    events, quests, traps, monsters, npcs, _, _, points, _ = (data[k] for k in TABLES)
    pending = {i for i, r in events.items() if r['No'] == flow.START}
    available = {i for i, r in monsters.items() if r.get('is_loaded')}
    armed = {i for i, r in traps.items() if r.get('is_loaded')}
    active = {i for i, r in points.items() if r.get('is_loaded')}
    present = {i for i, r in npcs.items() if r.get('is_loaded')}
    created = {i for row in events.values() for i in row.get('trap_no_created', ())}
    portals, deleted = set(), set()
    done, pressed, stages, killed, bonuses = set(), set(), set(), set(), set()
    children, child_kills = set(), set()
    cleared = False
    supported = flow._CONTROL | flow._EMIT_KINDS
    while True:
        before = len(done), len(pending), len(pressed), len(killed)
        for sid in sorted(available - killed):
            row = monsters.get(sid)
            spec = rows['monsters'].get(row.get('monster_no')) if row else None
            if not spec or spec.get('is_able_choosed') == 0:
                continue
            if row.get('jinzhan_chufa_event'):
                pending.add(row['jinzhan_chufa_event'])
            # A living placement may be engaged. Do not give the route
            # credit for its death, or require damage to cross an HP gate.
            if sid in survivors:
                continue
            pending.update(row.get('events_triggered_by_hp', ()))
            killed.add(sid)
        for sid in active:
            row = points.get(sid, {})
            pending.update(_usable_point_events(rows, row, present, npcs))
        portals.update(sid for sid in armed if traps.get(sid, {}).get('type') == 6)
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
            if kind == flow.TRAP_CHECK and (not row.get('check_trap_id')
                                            or not set(row['check_trap_id']) <= pressed):
                continue
            if kind == flow.TRIGGER_TRAP:
                targets = set(row.get('trigger_trap_id', ()))
                if not targets or not targets <= armed:
                    continue
                pressed.update(targets)
            if kind == flow.OPEN_GAMEPLAY:
                if not chosen or not any(rows['npcs'].get(npcs[n]['npc_no'], {}).get('button_1_function') == 200
                                         for n in present):
                    continue
                child, plot, wait, end = chosen
                if child not in rows['scene_info'][scene].get('child_ins_no', ()):
                    continue
                pending.update((plot, wait))
                child_kills.update(k for k, x in rows.get(f'spaces.s{child}.monster', {}).items()
                                   if x.get('is_loaded') and x['monster_no'] in rows['monsters']
                                   and rows['monsters'][x['monster_no']].get('is_able_choosed') != 0)
                exits = events.get(end, {}).get('npc_put')
                placements = rows.get(f'spaces.s{child}.npc', {})
                if exits and all(k in placements and rows['npcs'].get(placements[k]['npc_no'], {}).get(
                        'button_1_function') == 201 for k in exits):
                    children.add(end)
            if kind == flow.DETECT_GAMEPLAY and not children.intersection(done):
                continue
            if kind == flow.BOSS_REWARD:
                bonuses.add(row['corresponding_boss_id'])
            available.update(row.get('monster_id_released', ()))
            available.difference_update(row.get('monster_id_removed', ()))
            if not row.get('effective_scene'):
                present.update(n for n in row.get('npc_put', ()) if n in npcs)
                present.difference_update(row.get('npc_removed', ()))
            deleted.update(row.get('e_210_delete_tap', ()))
            armed.update(set(row.get('trap_no_created', ())) - deleted)
            armed.difference_update(deleted)
            active.update(row.get('inter_put', ()))
            stage = row.get('is_quest_updated')
            if stage in quests:
                stages.add(stage)
                armed.update(t for t in quests[stage].get('trap_id', ()) if t not in created | deleted
                             and traps.get(t, {}).get('type') in (None, 0, 1))
            pending.update(row.get('next_event', ()))
            done.add(i)
            cleared |= kind == flow.OVER
        if before == (len(done), len(pending), len(pressed), len(killed)):
            break
    return dict(over=cleared, room=chosen[0] if chosen else None, portals=sorted(portals),
                events=sorted(done), quests=sorted(stages),
                waiting=sorted(pending - done), unrewarded=sorted(
                    set(rows['fuben_rewards'][scene]['boss_no']) - bonuses))


def alternatives(rows, scene, data, rooms, reached):
    """Enumerate all minimum-sized kill subsets, holding other placements alive."""
    choices = {}
    for i in reached:
        row = data['event'][i]
        if row['No'] != flow.WAIT_KILL or row.get('effective_scene'):
            continue
        pool = row['monsters_id_detected']
        goal = row.get('number_killed', len(pool))
        if 0 < goal < len(pool):
            choices[i] = tuple(combinations(pool, len(pool) - goal))
    count, blocked = 0, []
    for room in rooms.values() or [None]:
        for variant in product(*choices.values()):
            count += 1
            if not variant:
                continue  # Already simulated this room above.
            alive = frozenset().union(*variant)
            run = simulate(rows, scene, data, room, survivors=alive)
            if run['waiting'] or run['unrewarded'] or not run['over']:
                blocked.append(dict(room=run['room'], alive=sorted(alive), waiting=run['waiting'],
                                    unrewarded=run['unrewarded'], over=run['over']))
    return dict(combinations=count, choices={i: len(v) for i, v in sorted(choices.items())},
                deadlocks=blocked)


def cycles(events):
    """Return back edges, including cycles not reachable from START."""
    stack, visited, result = [], set(), []

    def visit(i):
        if i in stack:
            result.append(stack[stack.index(i):] + [i])
            return
        if i in visited:
            return
        stack.append(i)
        visited.add(i)
        for child in events.get(i, {}).get('next_event', ()):
            visit(child)
        stack.pop()

    for i in events:
        visit(i)
    return result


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
    # Like DungeonFlow._arm_quest_traps, a quest must not activate a trap
    # assigned to a creation event, even when that event is detached.
    owned = {i for e in events.values() for i in e.get('trap_no_created', ())}
    sources = {i for n in reached for i in events[n].get('trap_no_created', ())}
    sources.update(i for q in stages for i in data['quest'][q].get('trap_id', ())
                   if i not in owned and data['trap'].get(i, {}).get('type') in (None, 0, 1))
    revives = {v for e in events.values() for v in e.get('activate_revive_point', ())}
    activated = {v for n in reached for v in events[n].get('activate_revive_point', ())}
    inactive = sorted(i for i, t in data['trap'].items() if not t.get('is_loaded') and i not in sources)
    return dict(scene=scene, counts={k: len(v) for k, v in data.items()},
                kinds=dict(sorted(Counter(r['No'] for r in events.values()).items())),
                isolated=isolated, unreachable=missing, inactive_traps=inactive,
                unassigned_quests=sorted(data['quest'].keys() - stages), broken=sorted(broken),
                unreachable_gates=[i for i in missing if events[i]['No'] in GATES],
                unbound_hp=[i for i, r in data['monster'].items() if r.get('trigger_hp_percent')
                            and not r.get('events_triggered_by_hp')],
                unsupported=sorted({r['No'] for r in events.values()} - supported),
                cycles=cycles(events), minimum_kills=alternatives(rows, scene, data, rooms, reached),
                revives=sorted(revives), inactive_revives=sorted(revives - activated),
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
                  'links', x['broken'], 'unsupported', x['unsupported'], 'revives', x['revives'],
                  'inactive revives', x['inactive_revives'],
                  'cycles', x['cycles'], 'minimum kills', x['minimum_kills'],
                  'routes', [(r['room'], r['over'], r['waiting'], r['unrewarded']) for r in x['scenarios']])
    return int(any(x['unsupported'] or x['no_solo_entry'] or x['cycles'] or x['minimum_kills']['deadlocks'] or any(
        r['waiting'] or r['unrewarded'] or not r['over'] for r in x['scenarios']) for x in reports))


if __name__ == '__main__':
    raise SystemExit(main())
