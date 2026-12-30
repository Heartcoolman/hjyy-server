"""Public and owner-scoped TW 63.1.1.79 NPC placements. server-only draft.

net/entities/npc.py:36 dispatches E_NPC_ENTER_AOI with No. npc_base.py:88
looks up npcs_show[No].model_id -> model and asserts on missing models.
npc_base.py:535/545/569 controls visibility. npc_talk.py:1147 reads positive
BattleNpc.chat.avail_chat_options. The normal Npc uses base.GraphParameters.
Use the initial pose from spaces.s*.npc until the patrol manager takes over.
"""
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
import math
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC
from hjyy.sync.schema import View

from . import chapter, story_engine, tasks
from .scene_catalog import TASK_CONTACTS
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


def _model(tw, number, *, ally=False):
    show = tw.rows['npcs_show'].get(number, {})
    model_id = show.get('model_id')
    if show.get('npc_id') != number or not positive(model_id):
        return False
    model = tw.rows['model'].get(model_id, {})
    meshes = show.get('meshes_top') or model.get('meshes_top') or model.get('meshes')
    # Task allies also use boss skeletons and split costumes with an empty
    # first slot. Keep the stricter resident rule unchanged.
    return (model.get('model_id') == model_id
            and (model.get('type') in ('npc', 'monster') or ally and model.get('type') == 'boss')
            and isinstance(model.get('skeleton'), str) and model['skeleton'].endswith('.skeleton')
            and isinstance(model.get('base_graph'), str) and model['base_graph'].endswith('.graph')
            and type(meshes) is tuple and any(meshes)
            and all(isinstance(m, str) and (ally or m) for m in meshes))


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


def task_contacts(tw, task):
    """One authored scene point per role, including client-managed contacts.

    state_navigate:994,1094 prefers parallel_universes. misc:549 returns
    the first matching point in table order, not every copy of the template.
    Event positions and task_create_npcs belong to LocalNpcManager:191,330,501.
    """
    for role, field in TASK_CONTACTS.items():
        number = task.get(role)
        if not positive(number):
            continue
        scene = task.get('parallel_universes') or task.get(field)
        if not scene and role == 'finish_npc_no':
            scene = story_engine.dialog_scene(tw, task)
        if not positive(scene):
            continue
        points = tw.rows.get(f'spaces.s{scene}.npc', {})
        for serial, point in points.items():
            if point.get('npc_no') == number:
                if positive(serial) and point.get('serial_id') == serial:
                    yield role, scene, serial, point
                break


def local_contact(tw, task, point):
    """LocalNpcManager:501,548 and misc.check_npc_is_local:2283."""
    number = point['npc_no']
    npc = tw.rows['npcs'].get(number, {})
    return (number in task.get('create_local_npc', ()) or number in tw.rows['local_npc_with_task']
            or number == task.get('event_npc_no')
            or bool(point.get('is_loaded') and npc.get('npc_show') is not None and npc.get('chang_task_1')))


def _battle_points(tw, task):
    """Continue an authored ally across consecutive steps of the same chain.

    battle_npcs_exist_position is a proximity condition, never a spawn pose.
    The banquet ally on the ship already belongs to story_monsters.
    """
    numbers = task.get('battle_npcs_no')
    if not numbers or not story_engine.is_generic_main(tw, task['no']):
        return
    scene = task.get('battle_npcs_world')
    source, seen = task, set()
    while not source.get('battle_npcs_pos'):
        parents = source.get('pre_task', ())
        if len(parents) != 1 or parents[0] in seen:
            return
        seen.add(parents[0])
        previous = tw.rows['tasks'].get(parents[0], {})
        if (source['no'] not in previous.get('post_task', ())
                or previous.get('battle_npcs_world') != scene or previous.get('battle_npcs_no') != numbers):
            return
        source = previous
    fields = (task.get('battle_npcs_type', ()), task.get('battle_npcs_num', ()),
              source['battle_npcs_pos'], source.get('battle_npcs_yaw', ()))
    if any(len(values) != len(numbers) for values in fields):
        return
    lives = task.get('battle_npcs_live_time', ())
    for i, (number, kind, count, xyz, yaw) in enumerate(zip(numbers, *fields)):
        if (kind == 3 and count == 1 and tw.rows['npcs'].get(number, {}).get('is_battle_type') == 1
                and _model(tw, number, ally=True)):
            yield scene, dict(npc_no=number, position=xyz, orientation=yaw), (
                lives[i] if i < len(lives) else None)


def _task_points(tw, task):
    vendors, boatmen, targets = _managed(tw)
    for _, scene, serial, point in task_contacts(tw, task):
        number = point['npc_no']
        npc = tw.rows['npcs'].get(number, {})
        # task_manager.get_inst_space_no:653 also uses model-less entrance
        # records solely as instance_id links. npc_base:88 requires a model.
        if (point.get('is_loaded') == 1 and point.get('rebirth_type', 1) == 1
                and not local_contact(tw, task, point)
                and (scene, serial) not in vendors and number not in boatmen and (scene, number) not in targets
                and npc.get('is_battle_type', 0) in (0, 1) and not any(npc.get(k) for k in _DYNAMIC)
                and not any(field in point for field in _TIMED)
                and _model(tw, number)):
            yield scene, serial, point, None
    for scene, point, lifetime in _battle_points(tw, task):
        yield scene, None, point, lifetime


@dataclass
class _TaskView:
    scope: tuple
    revision: int
    actors: dict
    expires: dict


def _create(app, serial, row, npc):
    number = row['npc_no']
    battle = npc.get('is_battle_type') == 1
    entity = app.entity('BattleNpc' if battle else 'Npc', new_id())
    data = {'No': number, 'serial_id': serial or 0}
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
        self.serials = {}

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
            self.serials[scene] = {a.placement for a in self.loaded[scene].values()}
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
        private = self._private(scene, viewer) if viewer is not None else {}
        if not rows or radius is None:
            return rows | private if private else rows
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
        nearby.update(private)
        return nearby

    def _private(self, scene, viewer):
        """Only the owner's subscription holds these actors. Visibility handles radius and exit."""
        if viewer.actor.body.spaceno != scene or viewer.pending:
            return {}
        view, props, tw = viewer.view, viewer.actor.properties, self.scenes.tw
        if (not props.has_root(chapter.TASKS)
                or tw.rows['scene_info'].get(scene, {}).get('is_persona')):
            return {}
        scope = self.scenes, view.epoch, scene, viewer.space_id
        cache = getattr(view, 'task_npcs', None)
        if cache is None or cache.scope != scope:
            cache = view.task_npcs = _TaskView(scope, -1, {}, {})
        if cache.revision != props.revision:
            bag = props.snapshot_root(chapter.TASKS, View.OWNER)
            desired, expires = {}, {}
            for tid, item in chapter.instances(bag):
                if item.get('ID') != tid or item.get('state') != chapter.DOING:
                    continue
                task = tw.rows['tasks'].get(item['No'])
                if not task or task.get('parallel_universes', scene) != scene:
                    continue
                points = generation_index(tw, 'task_contacts', item['No'],
                                          lambda: tuple(_task_points(tw, task)))
                if not points or not tasks.story_access(tw, props, task, tid):
                    continue
                for area, serial, point, lifetime in points:
                    if area != scene or serial is not None and serial in self.serials.get(scene, ()):
                        continue
                    number, yaw = point['npc_no'], point.get('orientation')
                    npc = tw.rows['npcs'].get(number, {})
                    if (npc.get('npc_id') != number or not position(point.get('position'))
                            or type(yaw) not in (int, float) or not -math.tau <= yaw <= math.tau):
                        continue
                    key = serial, number, point['position'], yaw
                    if key in desired:
                        continue
                    desired[key] = cache.actors.get(key) or _create(self.app, serial, point, npc)
                    if positive(lifetime):
                        expires[key] = cache.expires.get(key, time.monotonic() + lifetime)
            cache.actors, cache.expires, cache.revision = desired, expires, props.revision
        now = time.monotonic()
        return {a.guid: a for key, a in cache.actors.items()
                if key not in cache.expires or cache.expires[key] > now}


def actors(app, scenes):
    return Residents(app, scenes)
