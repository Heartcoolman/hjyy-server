"""Project verified TW rows into immutable views for the local world."""
import math
import tomllib

from hjyy.config import ROOT
from . import chapter_rules
from .tables import Tables, TableError, _freeze, positive

POLICY = ROOT / 'config/diagnostics/catalog.toml'


def catalog_world(catalog, home, *, policy_path=POLICY, auto_chapter=False):
    """No gameplay data or legacy world.json is loaded from the diagnostics file."""
    tw = catalog.tw
    with policy_path.open('rb') as stream:
        lab = tomllib.load(stream)
    if set(lab) != {'visibility_enter', 'visibility_leave', 'burst_distance', 'visit_scenes'}:
        raise TableError('diagnostics', reason='unknown_policy')
    enter, leave, burst = (lab[k] for k in ('visibility_enter', 'visibility_leave', 'burst_distance'))
    visits = lab['visit_scenes']
    if auto_chapter and home == 7 and isinstance(visits, list) and visits.count(home) == 1:
        visits.remove(home)  # In the Jinling trial the usual day trip is the home map.
    if (not all(type(v) in (int, float) and math.isfinite(v) and v > 0
                for v in (enter, leave, burst)) or enter >= leave
            or type(visits) is not list or not all(map(positive, visits))
            or len(set(visits)) != len(visits) or home in visits):
        raise TableError('diagnostics', reason='invalid_policy')
    movement = tw.get('move_speed', 1)
    # Lab transport envelope only. No character speed, map extents or
    # collision rules are inferred from the old two-scene test box.
    speeds = [movement.get(k) for k in ('run', 'swim', 'crash', 'riding_run', 'riding_crash',
                                         'boat_speed_normal', 'water_crash')]
    if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in speeds):
        raise TableError('move_speed', 1, reason='invalid_speeds')
    result = {k: {} for k in ('scenes', 'movement', 'visits', 'markers', 'placements', 'npcs')}
    destinations = [home, *visits]
    if auto_chapter and home == chapter_rules.SHIP:
        exits = {}
        for school in tw.rows['xinshou_info']:
            scene, xyz = chapter_rules.school_landing(tw, school)
            exits[school] = dict(scene=scene, position=xyz)
            destinations.append(scene)
        result['chapter_exits'] = exits
    # School destinations need the regular movement and visibility rules, but
    # do not add any routes to the local console's diagnostic allow-list.
    for number in dict.fromkeys(destinations):
        scene = catalog.scene(number)
        result['scenes'][number] = dict(id=number, map_no=scene['map_no'], spawn=scene['entrance'],
                                        yaw=scene['yaw'], enter=enter, leave=leave)
        # No verified map boundaries. Only finite float32 positions are representable.
        result['movement'][number] = dict(id=number, minimum=(-3.4e38,) * 3, maximum=(3.4e38,) * 3,
                                          max_speed=max(speeds), burst=burst)
        if number in visits:
            result['visits'][number] = dict(id=number, home=home)
    for point in catalog.points(home):
        serial, npc = point['serial'], point['npc']
        # A waypoint lookup never creates a copy of its client-side NPC.
        result['markers'][serial] = dict(id=serial, scene=home, name=f'point{serial}',
                                         position=point['position'], yaw=point['yaw'])
        if point['blocked']:
            continue
        result['placements'][serial] = catalog.placement(home, serial)
        result['npcs'][npc] = dict(id=npc, kind='Npc')
    return Tables(_freeze(result), tw.schools())
