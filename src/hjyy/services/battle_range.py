"""TW 63.1.1.79 on-foot combat distances. See docs/tw_combat.md."""
import math

from .battle_math import within
from .tables import TableError


def collision_radius(tw, actor):
    # common/misc.py:2568,3062. Ordinary scene monsters have no stage override.
    if actor.entity.kind == 'Monster':
        model = tw.get('monsters_show', actor.template)['model_id']
    else:
        school = tw.get('school_show', actor.body.school)
        try:
            model = school['model_id_2'][school['bodytype'].index(actor.body.body_type)]
        except (KeyError, ValueError, IndexError) as exc:
            raise TableError('school_show', actor.body.school, reason='invalid_models') from exc
    # Physics._create_char_ctrl:349 stores cap_box's first component in
    # _sys_width. Physics.collision_radius:800 returns that value directly.
    size = tw.get('model', model).get('cap_box')
    return size[0] if size else 0.5


def in_reach(tw, source, target, skill):
    if source is target:
        return True
    horizontal = skill.get('attack_distance_horizontal')
    vertical = skill.get('attack_distance_vertical')
    return bool(horizontal and vertical and within(
        source.body.position, target.body.position, horizontal + collision_radius(tw, target), vertical))


def facing(source, target, skill):
    # SkillChase.do_chase:60 and formula.vector_to_yaw:96 use +Z as forward.
    if target is not None and target is not source and skill.get('face') == 1:
        x, _, z = source.body.position
        tx, _, tz = target.body.position
        if (tx, tz) != (x, z):
            return math.atan2(tx - x, tz - z)
    return source.body.yaw


def in_area(tw, origin, yaw, point, target):
    """Target._find_calc_center and find_hit_entities for multi-target hits."""
    x, y, z = origin
    tx, ty, tz = target.body.position
    forward_x, forward_z = math.sin(yaw), math.cos(yaw)
    offset = point['offset'][-1] if point.get('offset') else 0
    x += offset * forward_x
    z += offset * forward_z
    radius = collision_radius(tw, target)
    if point['area_type'] == 2:
        return within((x, y, z), target.body.position, point['radius'] + radius, point['height'])

    # formula.py:301,308,362. Rotate by -yaw, then intersect the target's
    # collision circle with a rectangle extending from zero to length.
    top, bottom = point['height']
    if not bottom <= ty - y <= top:
        return False
    side = (tx - x) * forward_z - (tz - z) * forward_x
    ahead = (tx - x) * forward_x + (tz - z) * forward_z
    dx = max(abs(side) - point['width'] * .5, 0)
    dz = max(-ahead, ahead - point['length'], 0)
    return dx * dx + dz * dz <= radius * radius
