"""Public TW 63.1.1.79 NPC placements. server-only draft.

net/entities/npc.py:36 dispatches E_NPC_ENTER_AOI with No. npc_base.py:88
looks up npcs_show[No].model_id -> model and asserts on missing models.
npc_base.py:535/545/569 controls visibility. npc_talk.py:1147 reads positive
BattleNpc.chat.avail_chat_options. The normal Npc uses base.GraphParameters.
Use the initial pose from spaces.s*.npc until the patrol manager takes over.
"""
from collections import defaultdict
from collections.abc import Mapping
from functools import cached_property
import math

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC

from .tables import TableError, positive, position
from .tw_data import generation_index
from .visibility import Actor, Stationary
from .visits import public_scenes

LESSON = ('button_1_function', 300, 'button_1_params')
_TIMED = ('load_time', 'destroy_time', 'lifelong_time', 'rebirth_table',
          'task_no', 'task_conditions', 'show_condition', 'hide_condition')
_DYNAMIC = ('local_npc_force_displayed', 'event_npc_created', 'npc_life_time',
            'weather_appear', 'is_mobile_platform', 'is_public_boat', 'model_instead',
            'model_id_with_school_bodytype', 'npc_face_same_palyer')


def _model(tw, number):
    show = tw.rows['npcs_show'].get(number, {})
    model_id = show.get('model_id')
    if show.get('npc_id') != number or not positive(model_id):
        return False
    model = tw.rows['model'].get(model_id, {})
    meshes = show.get('meshes_top') or model.get('meshes_top') or model.get('meshes')
    return (model.get('model_id') == model_id and model.get('type') in ('npc', 'monster')
            and isinstance(model.get('skeleton'), str) and model['skeleton'].endswith('.skeleton')
            and isinstance(model.get('base_graph'), str) and model['base_graph'].endswith('.graph')
            and type(meshes) is tuple and meshes and all(isinstance(m, str) and m for m in meshes))


def _managed(tw):
    """Vendors, boats and private bounty targets have their own lifecycle."""
    def build():
        rows = tw.rows
        vendors = {(v['space_no'], v['npc_sid']) for v in rows.get('xingshang_npc_space', {}).values()}
        boatmen = {n for v in rows.get('boats', {}).values() for n in v.get('pay_npc_id', ())}
        targets = {pair for key in rows.get('assassination_baibang_base', {})
                   for pair in rows['tasks'].get(key, {}).get('kill_battle_npc_list', ())}
        return vendors, boatmen, targets
    return generation_index(tw, 'managed_npcs', None, build)


def placements(scenes, scene):
    """Yield one safe (serial, pose row, template) per authored scene point."""
    tw = scenes.tw
    if scene not in public_scenes(scenes):
        return
    vendors, boatmen, targets = _managed(tw)
    templates = tw.rows['npcs']
    local = tw.rows['local_npc_with_task']
    for serial, row in tw.rows.get(f'spaces.s{scene}.npc', {}).items():
        number, yaw = row.get('npc_no'), row.get('orientation')
        if (not positive(serial) or row.get('serial_id') != serial or not positive(number)
                or row.get('is_loaded') != 1 or row.get('rebirth_type', 1) != 1
                or any(k in row for k in _TIMED) or not position(row.get('position'))
                or type(yaw) not in (float, int) or not -math.tau <= yaw <= math.tau
                or (scene, serial) in vendors or number in boatmen or (scene, number) in targets
                or number in local):
            continue
        npc = templates.get(number)
        if (not npc or npc.get('npc_id') != number or any(npc.get(k) for k in _DYNAMIC)
                or npc.get('is_battle_type', 0) not in (0, 1)
                or npc.get('npc_show') == 0 and not npc.get('button_1_function')
                or not _model(tw, number)):
            continue
        # chang_task_* can also hide a permanent speaker. Only explicit
        # task-created local/event/battle roles disqualify a loaded point.
        links = scenes._creators.get(number, {})
        if not any(k in links for k in ('local_tasks', 'event_tasks', 'battle_tasks')):
            yield serial, row, npc


def verify(scenes, scene, serial, number, kind, param):
    """Check an external consumer's button/parameter against a resident."""
    point = scenes.point(scene, serial)
    npc = scenes.tw.get('npcs', number)
    field, function, param_field = kind
    if (point['npc'] != number or npc.get(field) != function or npc.get(param_field) != param
            or not any(key == serial for key, _, _ in placements(scenes, scene))):
        raise TableError(f'spaces.s{scene}.npc', serial, reason='unverified_entrance_npc')
    return point, npc


def _create(app, serial, row, npc):
    number = row['npc_no']
    battle = npc.get('is_battle_type') == 1
    entity = app.entity('BattleNpc' if battle else 'Npc', new_id())
    data = {'No': number, 'serial_id': serial}
    if battle:
        # NpcTalk._get_options_range:1147 reads positive, one-based slots.
        options = {slot: 1 for slot in range(1, 6) if positive(npc.get(f'button_{slot}_function'))}
        data['chat'] = {'avail_chat_options': options}
    else:
        data['base'] = {'GraphParameters': {}}
    return Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                 Stationary(row['position'], row['orientation']), serial, number)


class Residents(Mapping):
    """Lazy scene populations with stable GUIDs for the lifetime of one world."""
    def __init__(self, app, scenes):
        self.app, self.scenes = app, scenes
        self.loaded = {}
        self.cells = {}

    @cached_property
    def numbers(self):
        return frozenset(n for n in public_scenes(self.scenes) if f'spaces.s{n}.npc' in self.scenes.tw.rows)

    def __len__(self):
        return len(self.numbers)

    def __iter__(self):
        return iter(self.numbers)

    def __getitem__(self, scene):
        if scene not in self.numbers:
            raise KeyError(scene)
        if scene not in self.loaded:
            self.loaded[scene] = self._build(scene)
        return self.loaded[scene]

    def _build(self, scene):
        from . import adventure, p11_guild_bandit_pve as guild, piaomiaolu_instance, task_receiver
        world = getattr(self.app, 'world', None)
        contacts = ((task_receiver.SCENE, getattr(world, 'task_receiver', None)),
                    (adventure.SCENE, getattr(world, 'adventure_npc', None)),
                    (piaomiaolu_instance.ENTRANCE_SCENE, getattr(world, 'piaomiaolu_npc', None)))
        reserved = {actor.placement for area, actor in contacts if area == scene and actor}
        rows = {}
        for serial, row, npc in placements(self.scenes, scene):
            if serial not in reserved:
                actor = _create(self.app, serial, row, npc)
                rows[actor.guid] = actor
        # Keep the task portal (no serial) beside its already placed contact.
        tw = self.scenes.tw
        task = tw.rows['tasks'].get(guild.JINLING_TASK, {})
        if task.get('task_npc_world') == scene and _model(tw, task['task_entrance_npc_no']):
            contact = tw.get('play_index', guild.JINLING_PLAY)['npc_id']
            if any(a.template == contact for a in rows.values()):
                guild.add_entrances(self.app, self.scenes, {scene: rows})
        return rows

    def nearby(self, scene, viewer, radius):
        rows = self.get(scene, {})
        if not rows or radius is None:
            return rows
        # Same horizontal metric as visibility.distance. Moving patrols are
        # also supplied at their current positions by p9_jianghu_world.
        key = scene, radius
        if key not in self.cells:
            cells = defaultdict(list)
            for actor in rows.values():
                x, _, z = actor.body.position
                cells[math.floor(x / radius), math.floor(z / radius)].append(actor)
            self.cells[key] = cells
        cells = self.cells[key]
        x, _, z = viewer.actor.body.position
        ix, iz = math.floor(x / radius), math.floor(z / radius)
        nearby = {a.guid: a for i in range(ix - 1, ix + 2) for j in range(iz - 1, iz + 2)
                  for a in cells.get((i, j), ())}
        # Visibility needs the old incarnation to distinguish leave from remove.
        nearby.update((g, rows[g]) for g in viewer.view.members if g in rows)
        return nearby


def actors(app, scenes):
    return Residents(app, scenes)
