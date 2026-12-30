"""Read-only links between exported scenes, NPC templates and task references.

This catalog never spawns entities. A stationary lab placement is requested
explicitly, one scene serial at a time, after checking for competing sources.
"""
from collections import defaultdict
from collections.abc import Mapping
from functools import cached_property
import math
import re

from .b4_scenes_team_login import SceneLayers
from .tables import TableError, positive, position


NPC_TABLE = re.compile(r'spaces\.s([1-9][0-9]*)\.npc')
CREATORS = {'create_local_npc': 'local_tasks', 'battle_npcs_no': 'battle_tasks',
            'event_npc_no': 'event_tasks'}
# TW bot/task_states/state_navigate.py:879,891,940,994,1007,1082,1094 and
# state_base.py:198,208. A speaker is not necessarily the task's battle ally.
TASK_CONTACTS = {
    'finish_npc_no': 'task_npc_world', 'fetch_npc_no': 'task_npc_world',
    'ques_npc_no': 'ques_npc_spaceno', 'talk_npc_no': 'find_space_no',
    'npc_no': 'npc_world_no', 'receiver_id': 'receiver_space_id',
    'seller_id': 'seller_space_id', 'give_task_npc_no': 'task_npc_world',
    'follow_npc_id': 'follow_npc_scene', 'interact_npc_no': 'task_npc_world',
    'task_entrance_npc_no': 'task_npc_world',
}
# Additional template references describe staging, cameras and combat goals.
# Keep them searchable without turning them into extra network spawns.
NPC_GROUPS = ('npc_come', 'npc_show_no', 'start_dialog_npc_no', 'guard_npc',
              'patrol_npc_id', 'color_npc', 'kill_battle_npcs_no')
NPC_REFS = ('event_npc_no', 'creat_special_npc_no', 'focus_npc', 'gift_npc_id', *TASK_CONTACTS)


def _identity(table, key, row, column):
    if (not positive(key) or not isinstance(row, Mapping)
            or not positive(row.get(column)) or row[column] != key):
        raise TableError(table, key if positive(key) else None, column, 'key_mismatch')
    return row


def _numbers(table, key, row, field):
    if not isinstance(row, Mapping):
        raise TableError(table, key, reason='bad_row')
    values = row.get(field, ())
    # Some task references exceed the local entity key range. Preserve those
    # as unresolved numbers instead of splitting or truncating them.
    if type(values) is not tuple or any(type(n) is not int or n <= 0 for n in values):
        raise TableError(table, key, field, 'invalid_reference')
    return values


def _pose(table, key, row, field):
    xyz, yaw = row.get(field), row.get('orientation')
    if not position(xyz):
        raise TableError(table, key, field, 'invalid_coordinates')
    if yaw is not None and (type(yaw) not in (int, float) or not -math.tau <= yaw <= math.tau):
        raise TableError(table, key, 'orientation', 'invalid_yaw')
    return xyz, yaw


class SceneCatalog(SceneLayers):
    def __init__(self, tw):
        self.tw = tw

    def _get(self, table, key, column):
        if not positive(key):
            raise TableError(table, field=column, reason='invalid_key')
        return _identity(table, key, self.tw.get(table, key), column)

    def entrance(self, scene):
        info = self._get('scene_info', scene, 'space_no')
        entrance, yaw = _pose('scene_info', scene, info, 'entrance')
        if not positive(info.get('map_no')):
            raise TableError('scene_info', scene, 'map_no', 'invalid_reference')
        return dict(scene=scene, map_no=info['map_no'], entrance=entrance, yaw=yaw)

    def scene(self, scene):
        result = self.entrance(scene)
        result['points'] = None
        table = f'spaces.s{scene}.npc'
        if table in self.tw.rows:
            rows = self.tw.rows[table]
            loaded = unloaded = 0
            templates = set()
            for serial, row in rows.items():
                _identity(table, serial, row, 'serial_id')
                if not positive(row.get('npc_no')):
                    raise TableError(table, serial, 'npc_no', 'invalid_reference')
                templates.add(row['npc_no'])
                flag = row.get('is_loaded')
                if type(flag) is int:
                    loaded += flag == 1
                    unloaded += flag == 0
            result.update(points=len(rows), templates=len(templates), loaded=loaded,
                          unloaded=unloaded, load_unknown=len(rows) - loaded - unloaded)
        return result

    @cached_property
    def _creators(self):
        """Index explicit NPC references only. A missing table is not an empty one."""
        links = defaultdict(lambda: defaultdict(list))
        for task, row in self.tw.rows.get('tasks', {}).items():
            _identity('tasks', task, row, 'no')
            for field, kind in CREATORS.items():
                if field not in row:
                    continue
                if field == 'event_npc_no':
                    if not positive(row[field]):
                        raise TableError('tasks', task, field, 'invalid_reference')
                    numbers = (row[field],)
                else:
                    numbers = _numbers('tasks', task, row, field)
                for npc in numbers:
                    links[npc][kind].append(task)
        for key, row in self.tw.rows.get('task_create_npcs', {}).items():
            if not positive(key) or not isinstance(row, Mapping) or 'npc_list' not in row:
                raise TableError('task_create_npcs', reason='bad_row')
            for npc in _numbers('task_create_npcs', key, row, 'npc_list'):
                links[npc]['creation_rows'].append(key)
        return {npc: {kind: tuple(sorted(set(keys))) for kind, keys in refs.items()}
                for npc, refs in links.items()}

    def _template(self, npc):
        rows = self.tw.rows
        template = self._get('npcs', npc, 'npc_id') if npc in rows.get('npcs', {}) else None
        model = None
        # npcs.npc_show is not the key of npcs_show. Both tables use npc_id.
        if npc in rows.get('npcs_show', {}):
            model = self._get('npcs_show', npc, 'npc_id').get('model_id')
        return template, model if positive(model) else None

    def point(self, scene, serial):
        self._get('scene_info', scene, 'space_no')
        table = f'spaces.s{scene}.npc'
        row = self._get(table, serial, 'serial_id')
        npc = row.get('npc_no')
        if not positive(npc):
            raise TableError(table, serial, 'npc_no', 'invalid_reference')
        xyz, yaw = _pose(table, serial, row, 'position')
        template, model = self._template(npc)
        flag = row.get('is_loaded')
        blocked = []
        conditions = {}
        if type(flag) is not int or flag not in (0, 1):
            flag = None
            blocked.append('unknown_load_state')
        elif flag == 1:
            blocked.append('is_loaded')
        if yaw is None:
            blocked.append('missing_orientation')
        if any(k in row for k in ('rebirth_type', 'load_time', 'destroy_time', 'lifelong_time')):
            blocked.append('timed_spawn')
        if template is None:
            blocked.append('missing_template')
        else:
            battle = template.get('is_battle_type', 0)
            if type(battle) is not int or battle != 0:
                blocked.append('battle_type')
            if template.get('local_npc_force_displayed') or template.get('event_npc_created'):
                blocked.append('local_or_event')
            conditions = {k: _numbers('npcs', npc, template, k) for k in template
                          if type(k) is str and k.startswith('chang_task_')}
            if conditions:
                blocked.append('task_condition')
        # TW 63.1.1.79 server-only draft. spaces.s7.npc[300602] still links to
        # npcs_show[94007].model_id = 20070, absent from model.
        if model is None or model not in self.tw.rows.get('model', {}):
            blocked.append('missing_model')
        if not all(self.tw.rows.get(name) for name in ('tasks', 'task_create_npcs')):
            blocked.append('incomplete_task_tables')
        links = self._creators.get(npc, {})
        blocked.extend(sorted(links))
        return dict(scene=scene, serial=serial, npc=npc, position=xyz, yaw=yaw, is_loaded=flag,
                    model_id=model, has_template=template is not None, blocked=tuple(blocked),
                    task_conditions=conditions,
                    **{k: links.get(k, ()) for k in (*CREATORS.values(), 'creation_rows')})

    def points(self, scene, npc=None):
        self._get('scene_info', scene, 'space_no')
        table = f'spaces.s{scene}.npc'
        if table not in self.tw.rows:
            raise TableError(table)
        if npc is not None and not positive(npc):
            raise TableError(table, field='npc_no', reason='invalid_key')
        rows = self.tw.rows[table]
        return tuple(self.point(scene, key) for key in sorted(rows)
                     if npc is None or rows[key].get('npc_no') == npc)

    def _scene_rows(self, scene, kind):
        """Every row of one spaces.s{scene} table in serial order, IDs and poses checked."""
        self._get('scene_info', scene, 'space_no')
        table = f'spaces.s{scene}.{kind}'
        if table not in self.tw.rows:
            raise TableError(table)
        rows = self.tw.rows[table]
        for serial, row in rows.items():
            _identity(table, serial, row, 'serial_id')
            if not position(row.get('position')):
                raise TableError(table, serial, 'position', 'invalid_coordinates')
        return tuple(rows[key] for key in sorted(rows))

    def traps(self, scene):
        return self._scene_rows(scene, 'trap')

    def monsters(self, scene):
        return self._scene_rows(scene, 'monster')

    def reservations(self, scene):
        return self._scene_rows(scene, 'reservation')

    def placement(self, scene, serial):
        """Create a detached, inactive lab row. The caller owns map and AOI checks."""
        point = self.point(scene, serial)
        if point['blocked']:
            raise TableError(f'spaces.s{scene}.npc', serial, reason=point['blocked'][0])
        return dict(id=serial, scene=scene, serial=serial, npc=point['npc'],
                    position=point['position'], yaw=point['yaw'], source='server', active=False)

    @cached_property
    def _locations(self):
        result = defaultdict(list)
        for name in self.tw.rows:
            match = NPC_TABLE.fullmatch(name)
            if match:
                for serial, row in self.tw.rows[name].items():
                    _identity(name, serial, row, 'serial_id')
                    if positive(row.get('npc_no')):
                        result[row['npc_no']].append((int(match[1]), serial))
        return {k: tuple(sorted(v)) for k, v in result.items()}

    def task(self, no):
        """Keep task-specific coordinates distinct from matching static template IDs."""
        row = self._get('tasks', no, 'no')
        result = dict(task=no)
        roles = defaultdict(set)
        for field in ('pre_task', 'post_task', 'create_local_npc', 'battle_npcs_no', *NPC_GROUPS):
            if field in NPC_GROUPS and field not in row:
                continue
            result[field] = _numbers('tasks', no, row, field)
            if field in CREATORS or field in NPC_GROUPS:
                for npc in result[field]:
                    roles[npc].add(field)
        for field in ('open_level', 'event_npc_world', 'battle_npcs_world', 'parallel_universes',
                      'special_npc_scene', *dict.fromkeys(TASK_CONTACTS.values()), *NPC_REFS):
            if field in row:
                if type(row[field]) is not int:
                    raise TableError('tasks', no, field, 'invalid_reference')
                result[field] = row[field]
                if field in NPC_REFS and positive(row[field]):
                    roles[row[field]].add(field)
        if 'event_npc_pos' in row:
            if not position(row['event_npc_pos']):
                raise TableError('tasks', no, 'event_npc_pos', 'invalid_coordinates')
            result['event_npc_pos'] = row['event_npc_pos']
        if 'battle_npcs_pos' in row:
            points = row['battle_npcs_pos']
            if type(points) is not tuple or not all(map(position, points)):
                raise TableError('tasks', no, 'battle_npcs_pos', 'invalid_coordinates')
            result['battle_npcs_pos'] = points
        if no in self.tw.rows.get('task_create_npcs', {}):
            source = self.tw.get('task_create_npcs', no)
            result['npc_list'] = _numbers('task_create_npcs', no, source, 'npc_list')
            for npc in result['npc_list']:
                roles[npc].add('task_create_npcs')
        links = []
        for npc, fields in sorted(roles.items()):
            template, model = self._template(npc)
            links.append(dict(npc=npc, roles=tuple(sorted(fields)), has_template=template is not None,
                              model_id=model, points=self._locations.get(npc, ())))
        result['npcs'] = tuple(links)
        return result
