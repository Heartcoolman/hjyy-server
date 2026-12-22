"""Read-only button and task references. No character state or completion rules."""
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from .scene_catalog import SceneCatalog
from .tables import TableError, positive, position


def _fields(row, *names):
    """Project selected scalar and flat tuple fields, retaining absence and order."""
    return {k: list(row[k]) if type(row[k]) is tuple else row[k]
            for k in names if k in row}


class Opening:
    def __init__(self, tw):
        self.tw = tw
        self.scenes = SceneCatalog(tw)

    def _chapter(self, task):
        table = 'chapter_task_end_no'
        if task not in self.tw.rows.get(table, {}):
            return None
        row = self.tw.get(table, task)
        if row.get('task_finish') != task:
            raise TableError(table, task, 'task_finish', 'key_mismatch')
        return _fields(row, 'id', 'type', 'task_start', 'task_finish', 'task_final',
                       'record_count')

    def button(self, button_id):
        """Select the indexed rule, keeping other matching IDs separate."""
        table = 'gameplay_opening_btn_rule'
        if type(button_id) is not str or not button_id:
            raise TableError(table, field='button_id', reason='invalid_key')
        row = self.tw.get(table, button_id)
        if row.get('button_id') != button_id or not positive(row.get('id')):
            raise TableError(table, field='button_id', reason='key_mismatch')
        if row != self.tw.get('gameplay_opening_rule', row['id']):
            raise TableError(table, row['id'], 'id', 'index_mismatch')
        rules = self.tw.rows['gameplay_opening_rule']
        result = _fields(row, 'id', 'level', 'need_task', 'hide', 'skip', 'unlock_mode',
                         'notice_mode', 'if_storage', 'storage_attrib', 'special_user_hide',
                         'special_user_show', 'start_time', 'end_time')
        result['button_id'] = button_id
        result['rule_ids'] = sorted(k for k, r in rules.items() if r.get('button_id') == button_id)
        ui = self.tw.rows['unlock_buttons_data']
        result['ui_ids'] = sorted(k for k, r in ui.items() if r.get('UI_name') == button_id)
        # The UI-name index stores a textual id, unlike its numeric counterpart.
        for key in result['ui_ids']:
            if dict(ui[key], id=button_id) != self.tw.get('unlock_buttons', button_id):
                raise TableError('unlock_buttons_data', key, 'UI_name', 'index_mismatch')
        result['config_ids'] = sorted(k for k, r in self.tw.rows['function_button_config'].items()
                                      if r.get('button_name') == button_id)
        if 'need_task' in row:
            task = row['need_task']
            result['chapter'] = self._chapter(task)
            if task not in self.tw.rows['tasks']:
                result['gaps'] = {'missing_tasks': [task]}
        return result

    def start(self, button_id):
        """Inspect the declared chapter start. This never constructs a player task."""
        rule = self.button(button_id)
        if 'need_task' not in rule:
            raise TableError('gameplay_opening_btn_rule', rule['id'], 'need_task')
        chapter = rule['chapter']
        if chapter is None:
            raise TableError('chapter_task_end_no', rule['need_task'])
        task = chapter.get('task_start')
        if not positive(task):
            raise TableError('chapter_task_end_no', rule['need_task'], 'task_start')
        info = self.scenes.task(task)
        row = self.tw.get('tasks', task)
        graph = self.chain(rule['need_task'])
        gaps = dict(chain=graph['gaps'], unverified=[
            'tasks_data_key', 'instance_id', 'initial_state', 'current_task_id',
            'trap_event', 'npc_creation', 'animation_timing', 'branch_conditions',
            'task_completion', 'button_refresh'])
        if task not in graph['roots']:
            gaps['start_not_root'] = task
        targets = ('auto_go', 'target_space', 'target_position', 'target_position_yaw')
        guide = _fields(row, 'task_name', 'scene_name', 'task_target_str', 'defined_show_type',
                        'trap_name', 'trap_space_no', 'target_trap', 'trap_type', 'trap_state',
                        'trap_necessary', 'animation_no', 'animation_type', 'animation_news_delay',
                        *targets)
        gaps['absent_target_fields'] = [name for name in targets if name not in guide]
        scene, trap = self._start_location(guide, gaps)
        battle = _fields(row, 'battle_npcs_world', 'battle_npcs_no', 'battle_npcs_num',
                         'battle_npcs_type', 'battle_npcs_yaw')
        if 'battle_npcs_pos' in info:
            battle['battle_npcs_pos'] = [list(p) for p in info['battle_npcs_pos']]
        self._school_branches(graph, gaps)
        return dict(button_id=button_id, id=rule['id'], need_task=rule['need_task'],
                    chapter=chapter, task=task, guide=guide, scene=scene, trap=trap,
                    battle=battle, npcs=self._start_npcs(info), branches=graph['branches'],
                    schools=graph['schools'], gaps=gaps,
                    **_fields(row, 'chapter_no', 'task_type', 'open_level', 'task_level',
                              'parallel_universes', 'pre_task', 'post_task', 'school_no',
                              'create_local_npc'))

    def _start_location(self, guide, gaps):
        """Only follow the task's trap keys. Never substitute a navigation point."""
        space, serial = guide.get('trap_space_no'), guide.get('target_trap')
        if not positive(space) or not positive(serial):
            gaps['missing_trap_reference'] = True
            return None, None
        scene = self.tw.get('scene_info', space)
        if scene.get('space_no') != space or not position(scene.get('entrance')):
            raise TableError('scene_info', space, reason='invalid_scene')
        scene = _fields(scene, 'space_no', 'map_no', 'entrance', 'orientation')
        map_no = scene.get('map_no')
        maps = self.tw.rows.get('map', {})
        if not positive(map_no) or maps.get(map_no, {}).get('map_no') != map_no:
            gaps['unmatched_map'] = map_no
        name = f'spaces.s{space}.trap'
        if serial not in self.tw.rows.get(name, {}):
            gaps['missing_start_trap'] = [space, serial]
            return scene, None
        point = self.tw.get(name, serial)
        if point.get('serial_id') != serial or not position(point.get('position')):
            raise TableError(name, serial, reason='invalid_trap')
        return scene, _fields(point, 'serial_id', 'type', 'position', 'radius', 'height',
                              'always_live', 'is_loaded')

    def _start_npcs(self, info):
        result = []
        for link in info['npcs']:
            points = []
            for scene, serial in link['points']:
                name = f'spaces.s{scene}.npc'
                point = self.tw.get(name, serial)
                if point.get('npc_no') != link['npc'] or not position(point.get('position')):
                    raise TableError(name, serial, reason='invalid_npc_point')
                points.append(dict(scene=scene, **_fields(
                    point, 'serial_id', 'position', 'orientation', 'is_loaded')))
            result.append(dict(points=points, **_fields(
                link, 'npc', 'roles', 'has_template', 'model_id')))
        return result

    def _school_branches(self, graph, gaps):
        """Compare explicit school lists. Absence never chooses an alternative path."""
        known = set()
        for school, row in self.tw.rows['school_show'].items():
            if not positive(school) or row.get('id') != school:
                raise TableError('school_show', school, 'id', 'key_mismatch')
            known.add(school)
        tasks = self.tw.rows['tasks']
        schools = dict(graph['schools'])
        missing = []
        for branch in graph['branches']:
            parents = branch['pre_task']
            branch['from_tasks'] = sorted({
                p for k in parents for p in tasks.get(k, {}).get('pre_task', ())})
            listed = {s for k in parents for s in schools.get(k, ())}
            if listed and known - listed:
                missing.append([branch['task'], sorted(known - listed)])
        if missing:
            gaps['schools_not_listed'] = missing

    def chain(self, task):
        """Walk explicit predecessors once. Successors are evidence, not traversal edges."""
        if not positive(task):
            raise TableError('tasks', field='no', reason='invalid_key')
        self.tw.get('tasks', task)
        tasks = self.tw.rows['tasks']
        nodes, missing, pending = {}, set(), [task]
        while pending:
            key = pending.pop()
            if key in nodes:
                continue
            if key not in tasks:
                missing.add(key)
                continue
            nodes[key] = self.scenes.task(key)
            pending.extend(nodes[key]['pre_task'])

        graph = {k: nodes[k]['pre_task'] for k in sorted(nodes)}
        edges = [[p, k] for k, parents in graph.items() for p in parents]
        post = list(nodes[task]['post_task'])
        missing.update(k for k in post if k not in tasks)
        gaps = dict(missing_tasks=sorted(missing), missing_post_task=[
            [p, k] for p, k in edges if p in nodes and k not in nodes[p]['post_task']])
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            gaps['cycle_example'] = exc.args[1]

        branches = [dict(task=k, **_fields(tasks[k], 'pre_task', 'pre_task_num'))
                    for k, parents in graph.items() if len(parents) > 1]
        gaps['no_pre_task_num'] = [b['task'] for b in branches if 'pre_task_num' not in b]
        schools = [[k, list(tasks[k]['school_no'])] for k in sorted(set(graph).union(post))
                   if k in tasks and 'school_no' in tasks[k]]
        result = dict(task=task, chapter=self._chapter(task), task_count=len(nodes),
                      edge_count=len(edges), roots=[k for k in graph if not graph[k]],
                      edges=edges, branches=branches, schools=schools, post_task=post,
                      **_fields(tasks[task], 'chapter_no', 'open_level', 'pre_task',
                                'pre_task_num', 'parallel_universes'))
        result.update(self._entities(nodes, task, gaps))
        result['gaps'] = {name: values for name, values in gaps.items() if values}
        return result

    def _entities(self, nodes, target, gaps):
        """Matching static IDs do not establish where or whether to spawn anything."""
        roles, direct, links = defaultdict(set), defaultdict(list), {}
        traps, monsters = set(), set()
        rows = self.tw.rows
        for task, info in nodes.items():
            for link in info['npcs']:
                npc = link['npc']
                links[npc] = link
                for role in link['roles']:
                    roles[role].add(npc)
                    if task == target:
                        direct[role].append(npc)
            row = rows['tasks'][task]
            if 'target_trap' in row and positive(row.get('trap_space_no')):
                traps.add((row['trap_space_no'], row['target_trap']))
            elif 'target_trap' in row:
                gaps.setdefault('missing_trap_space', []).append(task)
            monsters.update(row.get('kill_special_monsters_no', ()))
        gaps['no_static_point'] = sorted(k for k, link in links.items() if not link['points'])
        gaps['no_npc_template'] = sorted(k for k, link in links.items() if not link['has_template'])
        gaps['no_npc_model'] = sorted(k for k, link in links.items() if link['model_id'] is None)
        gaps['missing_traps'] = [
            [s, n] for s, n in sorted(traps)
            if rows.get(f'spaces.s{s}.trap', {}).get(n, {}).get('serial_id') != n]
        for name in ('monsters', 'monsters_show'):
            table = rows.get(name, {}) if monsters else {}
            gaps['missing_' + name] = sorted(m for m in monsters if table.get(m, {}).get('No') != m)
        return dict(npc_count=len(links), npcs={k: sorted(v) for k, v in sorted(roles.items())},
                    target_npcs=dict(direct),
                    npc_points=[[k, scene, serial] for k in sorted(links)
                                for scene, serial in links[k]['points']],
                    traps=[list(pair) for pair in sorted(traps)], monsters=sorted(monsters))
