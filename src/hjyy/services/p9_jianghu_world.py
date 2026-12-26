"""TW 63.1.1.79 table-driven common world events, server-only draft.

world_common_trigger_class:96/118/167/191/217/246 supplies wire entity,
radius, scene and region IDs. imp_world_common:14/23, world_common_const
and world_common_service:371/387/445/465/475/512 specify result envelopes,
NPC bubble str[], dialog npc_dialog[], graph/clip anim[] and durations.
avatar/world_function_attr:17/24/57 defines bounded, decaying values.
world_common_trigger_class:87/160/207/236 uses the derived client index
world_common_new_trigger_info. property_define/npc/__init__.py:26
defaults serial_id to 0 for actors lacking an authored static placement.
imp_area_tip:10/14 passes region_id to world_area_manager:95/115 unchanged.
area_service:76 iterates the region table keys. All 27 trigger rows with
direct actor creation place their actor inside the polygon of that ID.
region_tag is a separate index. Trigger 627 has no matching region ID in
scene 47 and process 1198 probability=0. Never substitute region 29.

SERVER_DRAFT_POLICY: use Taipei game-day boundaries, [low, high) sections,
seconds for cooldowns, per-character NPC state, first eligible process by
ID and one real transition per region edge. Unsupported conditions never
match, unsupported effects cancel the whole draft. No implicit success or
automatic task completion. The archive is not a runtime data source.
"""
from datetime import datetime
import math
import re
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC
from hjyy.sync.p9_jianghu import JOURNAL, WORLD
from hjyy.sync.schema import View
from . import day_play, story_engine
from .p9_jianghu import Observed, Rejected, require
from .movement import movement_delivery
from .tables import positive, position
from .task_items import NORMAL_BAG, item_entries
from .visibility import Actor, Stationary

TABLES = tuple('world_common_' + k for k in (
    'trigger_info', 'status_info', 'process_info', 'function_info', 'player', 'npc', 'basic_info'))
TRIGGERS, STATUS, PROCESSES, EFFECTS, PLAYERS, NPCS, BASIC = TABLES
CLIENT = 'world_common_new_trigger_info'
_CONDITIONS = frozenset("""
id player_attribute player_attribute_section npc_no npc_attribute npc_attribute_section
player_school date scene_range item_have
""".split())
_FUNCTIONS = frozenset("""
id npc_no npc_popo npc_popo_duration npc_dialog npc_dialog_duration npc_anmi
npc_attribute npc_attribute_change player_attribute player_attribute_change
player_popo player_popo_duration goto_id cutscene range_max fetch_task_no
npc_local_create npc_coordinate npc_yaw lifetime npc_delete
""".split())
_PATH = re.compile(r'([a-z_]+)\.([A-Za-z_]+)(?:\[([0-9]+)\])?')
_NAMES = {'enter_space': 'scene_in', 'enter_range': 'npc_range',
          'chat_with_npc': 'npc_chat', 'enter_region_in_space': 'scene_range_in',
          'leave_region_in_space': 'scene_range_out'}


def _index(tw):
    def build():
        require(tw, (*TABLES, CLIENT))
        grouped = {}
        for i, row in sorted(tw.rows[PROCESSES].items()):
            if row.get('trigger'):
                grouped.setdefault(row['trigger'], []).append(i)
        triggers = {}
        for row in sorted(tw.rows[TRIGGERS].values(), key=lambda x: x['id']):
            for kind in (*_NAMES.values(), 'npc_gift', 'task_finish'):
                if kind in row:
                    triggers.setdefault(kind, []).append(row)
        attrs = {key: {r['name']: r for r in tw.rows[key].values() if r.get('name')}
                 for key in (PLAYERS, NPCS)}
        return grouped, triggers, attrs
    return story_engine._cached(tw, 'p9_world_common', 0, build)


def _inside(tw, seen, area):
    row = tw.rows.get(f'spaces.s{seen.scene}.region', {}).get(area, {})
    polygon = row.get('region_coordinate', ())
    if row.get('region_id') != area or len(polygon) < 3 or not all(map(position, polygon)):
        return None
    x, _, z = seen.xyz
    inside = False
    x0, _, z0 = polygon[-1]
    for x1, _, z1 in polygon:
        if (z1 > z) != (z0 > z) and x < x1 + (z-z1)*(x0-x1)/(z0-z1):
            inside = not inside
        x0, z0 = x1, z1
    return inside


async def notify_regions_locked(world, player):
    """The client waits for these callbacks before reporting a trigger to us."""
    tw, body, view = world.tw, player.actor.body, player.view
    if CLIENT not in tw.rows:
        return
    scene = body.spaceno
    previous = getattr(view, 'jianghu_areas', frozenset())
    prior_scene = getattr(view, 'jianghu_area_scene', None)
    if prior_scene != scene:
        previous = frozenset()
    if not position(body.position):
        return
    areas = tw.rows[CLIENT].get('scene_range_in', {}).get(str(scene), ())
    seen = Observed(scene, body.position, 0, b'')
    active = frozenset(no for no in set(areas) if _inside(tw, seen, no))
    if previous != active:
        async with movement_delivery(player.session):
            for no in sorted(previous - active):
                await player.session.reply('area_tip_leave_area', no)
            for no in sorted(active - previous):
                await player.session.reply('area_tip_enter_area', no)
    view.jianghu_areas = active
    view.jianghu_area_scene = scene


def _reset(tw, definition, timestamp, now):
    kind = definition['reset_type']
    if kind == 0:
        limit = datetime(*definition['reset_time'], tzinfo=day_play.TZ).timestamp()
        return timestamp < limit <= now
    before, after = (day_play.game_day(tw, n) for n in (timestamp, now))
    if kind == 1:
        return before != after
    if kind == 2:
        return day_play.week_of(before) != day_play.week_of(after)
    if kind == 3:
        return (before.year, before.month) != (after.year, after.month)
    raise Rejected('unknown_world_reset')


def _clamp(value, definition):
    low, high = definition['value_range']
    return float(min(max(value, low), high))


def attribute(data, tw, now, key, npc=None):
    definition = _index(tw)[2][PLAYERS if npc is None else NPCS].get(key)
    if not definition:
        if npc is not None or not (path := _PATH.fullmatch(key)):
            return None
        root, field, index = path.groups()
        value = data.get(root, {}).get(field)
        if index:
            value = value.get(int(index)) if type(value) is dict else None
        return value if type(value) in (int, float, bool) else None
    if npc is None:
        values, times = (data.get(WORLD, {}).get(k, {}) for k in ('attr', 'reset_ts'))
    else:
        values, times = (data.get(JOURNAL, {}).get(k, {}).get(npc, {}) for k in ('npc_attributes', 'npc_times'))
    stamp = times.get(key)
    if not stamp or key not in values or _reset(tw, definition, stamp, now):
        return definition['default_value']
    if now < stamp:
        raise Rejected('world_clock_regression')
    value = values[key]
    cycle = definition.get('change_cycle')
    if cycle:
        value += ((now - stamp) // cycle) * definition['change_value']
    return _clamp(value, definition)


def _change(data, tw, seen, key, amount, npc=None):
    definition = _index(tw)[2][PLAYERS if npc is None else NPCS].get(key)
    if not definition or not math.isfinite(amount):
        raise Rejected('unknown_world_attribute')
    value = attribute(data, tw, seen.now, key, npc)
    if npc is None:
        values, times = (data.setdefault(WORLD, {}).setdefault(k, {}) for k in ('attr', 'reset_ts'))
    else:
        values, times = (data.setdefault(JOURNAL, {}).setdefault(k, {}).setdefault(npc, {})
                         for k in ('npc_attributes', 'npc_times'))
    values[key], times[key] = _clamp(value + amount, definition), seen.now


def _eligible(data, tw, seen, number, npc):
    row = tw.get(STATUS, number)
    if set(row) - _CONDITIONS:
        return False
    if row.get('player_school') and data['base']['school'] not in row['player_school']:
        return False
    if row.get('npc_no') and row['npc_no'] != npc:
        return False
    if row.get('date'):
        start, end = (datetime(*t, tzinfo=day_play.TZ).timestamp() for t in row['date'])
        if not start <= seen.now < end:
            return False
    if row.get('scene_range') and not any(seen.scene == s and _inside(tw, seen, area)
                                          for s, area in row['scene_range']):
        return False
    if row.get('item_have'):
        owned = {item['No'] for _, item in item_entries(data.get(NORMAL_BAG, {})) if item['wrap_count'] > 0}
        if not owned.issuperset(row['item_have']):
            return False
    for field in ('player_attribute', 'npc_attribute'):
        if field in row:
            value = attribute(data, tw, seen.now, row[field], npc if field == 'npc_attribute' else None)
            low, high = row[field + '_section']
            if value is None or not low <= value < high:
                return False
    return True


def _effect(plan, tw, seen, number, source_wire, source_npc):
    from . import p9_jianghu_guide as guide
    row = tw.get(EFFECTS, number)
    if set(row) - _FUNCTIONS:
        raise Rejected(f'unsupported_world_function_{number}')
    npc = row.get('npc_no')
    if npc and npc != source_npc:
        wire = next((w for w, n in seen.nearby(row.get('range_max', tw.get(BASIC, 1)['range_max'])).items()
                     if n == npc), None)
    else:
        wire = source_wire
    if npc and not wire:
        # Multi-NPC rows contain a separate line for each visible actor.
        if not set(row).intersection({'player_attribute', 'npc_attribute', 'fetch_task_no'}):
            return False
        raise Rejected('missing_world_actor')
    for field in ('player_attribute', 'npc_attribute'):
        if field in row:
            if field == 'npc_attribute' and not npc:
                raise Rejected('missing_world_actor')
            names, amounts = row[field], row[field + '_change']
            if len(names) != len(amounts):
                raise Rejected('invalid_world_attribute_delta')
            for key, delta in zip(names, amounts):
                _change(plan.data, tw, seen, key, delta, npc if field == 'npc_attribute' else None)
    if 'fetch_task_no' in row:
        guide.offer(plan.data, tw, seen, row['fetch_task_no'])
    if local := row.get('npc_local_create'):
        spec = tw.get('npcs', local)
        seconds = row.get('lifetime', tw.get(BASIC, 1)['lifetime'])
        if (spec.get('is_battle_type') or not position(row.get('npc_coordinate'))
                or not positive(seconds) or not math.isfinite(row.get('npc_yaw', 0))):
            raise Rejected('unverified_world_spawn')
        slots = plan.data.setdefault(JOURNAL, {}).setdefault('local_npcs', {})
        for no, entry in tuple(slots.items()):
            if entry['expires'] <= seen.now:
                del slots[no]
        slots[local] = dict(scene=seen.scene, function=number, expires=seen.now + seconds)
    if deleted := row.get('npc_delete'):
        slots = plan.data.get(JOURNAL, {}).get('local_npcs', {})
        entry = slots.get(deleted)
        if entry and entry['scene'] == seen.scene:
            del slots[deleted]

    def reply(event, payload):
        plan.messages.append(('world_common_result_client', dict(event=event, e_c=0, data=payload)))

    if row.get('npc_popo'):
        reply('npc_popo', dict(npc_id=wire, str=list(row['npc_popo']), duration=row['npc_popo_duration']))
    if row.get('npc_dialog'):
        reply('npc_dialog', dict(npc_id=wire, npc_dialog=list(row['npc_dialog']), duration=row['npc_dialog_duration']))
    if row.get('npc_anmi'):
        reply('npc_anmi', dict(npc_id=wire, anim=list(row['npc_anmi'])))
    if row.get('player_popo'):
        reply('player_popo', dict(player_popo=list(row['player_popo']), duration=row['player_popo_duration']))
    for key in ('goto_id', 'cutscene'):
        if row.get(key):
            reply(key, row[key])
    return True


def _process(plan, tw, seen, number, wire, npc, rng, visited):
    if number in visited:
        raise Rejected('cyclic_world_process')
    visited = visited | {number}
    row = tw.get(PROCESSES, number)
    data = plan.data
    if (seen.now < data.get(JOURNAL, {}).get('process_until', {}).get(number, 0)
            or not all(_eligible(data, tw, seen, state, npc) for state in row.get('state', ()))):
        return False
    passed = rng.random() < row.get('probability', 1.0)
    effects = row.get('function' if passed else 'fail_function', ())
    applied = False
    for effect in effects:
        if _effect(plan, tw, seen, effect, wire, npc):
            applied = True
    if passed and row.get('next_process'):
        children = row['next_process']
        if weights := row.get('next_process_weight'):
            children = rng.choices(children, weights=weights)
        for child in children:
            if _process(plan, tw, seen, child, wire, npc, rng, visited):
                applied = True
                break
    if not applied and (effects or passed):
        raise Rejected('unavailable_world_effect')
    if row.get('trigger_cd'):
        data.setdefault(JOURNAL, {}).setdefault('process_until', {})[number] = float(seen.now + row['trigger_cd'])
    return True


def trigger(plan, tw, seen, kind, match, rng):
    """Only invoke gift/task events after an authoritative debit or turn-in."""
    groups, triggers, _ = _index(tw)
    wire, npc, arg = match
    if kind != 'task_finish':
        allowed = tw.rows[CLIENT].get(kind, ())
        if kind == 'npc_range' and arg not in allowed.get(str(npc), ()):
            return False
        if kind == 'npc_chat' and npc not in allowed:
            return False
        if kind == 'scene_in' and arg not in allowed:
            return False
        if kind == 'npc_gift' and not any(arg in gift for gift in allowed.get(str(npc), ())):
            return False
        if kind.startswith('scene_range_') and arg[1] not in allowed.get(str(arg[0]), ()):
            return False
    for row in triggers.get(kind, ()):
        if row.get('npc_no') and npc not in row['npc_no']:
            continue
        if kind in ('npc_range', 'npc_chat'):
            if row[kind] != arg:
                continue
        elif arg not in row[kind]:
            continue
        no = row['id']
        if seen.now < plan.data.get(JOURNAL, {}).get('trigger_until', {}).get(no, 0):
            raise Rejected('world_cooldown')
        for number in groups.get(no, ()):
            if _process(plan, tw, seen, number, wire, npc, rng, set()):
                cooldown = max(row.get('cd', 0), row.get('trigger_cd', 0))
                if cooldown:
                    plan.data.setdefault(JOURNAL, {}).setdefault('trigger_until', {})[no] = float(seen.now + cooldown)
                return True
    return False


def request(plan, tw, seen, name, args, rng):
    operation = name.removeprefix('rpc_bigjianghu_')
    kind = _NAMES.get(operation)
    journal = plan.data.get(JOURNAL, {})
    wire = npc = None
    if kind == 'npc_range':
        wire, arg = args
        if type(arg) not in (int, float) or not math.isfinite(arg) or arg <= 0:
            raise Rejected('invalid_world_radius')
        npc = seen.target(wire, arg)
    elif kind == 'npc_chat':
        wire, = args
        npc = seen.target(wire)
        if seen.dialog_id != wire:
            raise Rejected('world_dialog_not_open')
        arg = 1
    elif kind == 'scene_in':
        arg, = args
        if not positive(arg) or seen.scene != arg or journal.get('scene') == arg:
            raise Rejected('invalid_scene_edge')
    elif operation == 'leave_space':
        scene, = args
        if not positive(scene) or journal.get('scene') != scene or seen.scene == scene:
            raise Rejected('invalid_scene_edge')
        require(tw, TABLES)
        journal.pop('scene')
        journal.pop('regions', None)
        return
    elif kind in ('scene_range_in', 'scene_range_out'):
        scene, area = args
        entering = kind == 'scene_range_in'
        if (not positive(scene) or scene != seen.scene or not positive(area)
                or _inside(tw, seen, area) is not entering
                or (journal.get('regions', {}).get(area) == scene) == entering):
            raise Rejected('invalid_region_edge')
        arg = scene, area
    else:
        raise Rejected('unsupported_world_event')
    if not trigger(plan, tw, seen, kind, (wire, npc, arg), rng):
        # Several genuine scene_range_out notifications have no process.
        # Their only effect is closing the matching server-observed edge.
        if (kind != 'scene_range_out'
                or area not in tw.rows[CLIENT][kind].get(str(scene), ())):
            raise Rejected('no_eligible_world_process')
    if kind == 'scene_in':
        journal = plan.data.setdefault(JOURNAL, {})
        journal['scene'] = seen.scene
        journal.pop('regions', None)
    elif kind in ('scene_range_in', 'scene_range_out'):
        if area not in tw.rows[CLIENT]['scene_range_out'].get(str(scene), ()):
            return
        journal = plan.data.setdefault(JOURNAL, {})
        regions = journal.setdefault('regions', {})
        if entering:
            regions[area] = seen.scene
        else:
            regions.pop(area)

def candidates(world, viewer, scene_id):
    """Project authored local spawns onto this viewer only, including after reconnect."""
    props = viewer.actor.properties
    view = getattr(viewer, 'view', None)
    if not view or not props.has_root(JOURNAL) or viewer.actor.body.spaceno != scene_id:
        return {}
    now = time.time()
    slots = props.snapshot_root(JOURNAL, View.STORE).get('local_npcs', {})
    cache, actors = getattr(view, 'jianghu_actors', {}), {}
    for npc, entry in slots.items():
        if entry['scene'] != scene_id or entry['expires'] <= now:
            continue
        key = npc, entry['function'], entry['expires']
        row = world.tw.rows.get(EFFECTS, {}).get(entry['function'])
        if (not row or row.get('npc_local_create') != npc or not position(row.get('npc_coordinate'))
                or npc not in world.tw.rows['npcs']):
            continue
        actor = cache.get(key)
        if actor is None:
            entity = world.app.entity('Npc', new_id())
            fields = dict(No=npc, serial_id=0, base=dict(GraphParameters={}))
            state = Properties(entity.guid, NPC, LIVE_VERSION, fields)
            pose = Stationary(row['npc_coordinate'], float(row.get('npc_yaw', 0)))
            actor = Actor(entity, state, pose, None, npc)
        actors[key] = actor
    view.jianghu_actors = actors
    return {actor.guid: actor for actor in actors.values()}

def local_range(tw, scene, xyz, radius):
    """world_common_aoi_manager:141/224. A local wire ID has no shared identity.

    SERVER_DRAFT_POLICY: resolve only one unambiguous authored spawn within
    the requested configured radius. Never publish this ID to another viewer.
    """
    if (type(radius) not in (float, int) or not math.isfinite(radius) or radius <= 0
            or not position(xyz) or CLIENT not in tw.rows):
        return None

    def build():
        enabled = tw.rows[CLIENT]['npc_range']
        rows = []
        for row in tw.rows.get(f'spaces.s{scene}.npc', {}).values():
            if (row.get('is_loaded') != 1 or not position(row.get('position'))
                    or any(k in row for k in ('task_no', 'task_conditions', 'show_condition', 'hide_condition'))):
                continue
            ranges = enabled.get(str(row['npc_no']), ())
            if ranges:
                rows.append((row, ranges))
        return rows

    candidates = story_engine._cached(tw, 'p9_local_range', scene, build)
    nearby = [row for row, ranges in candidates if radius in ranges and math.dist(xyz, row['position']) <= radius]
    return nearby[0] if len(nearby) == 1 else None
