"""TW 63.1.1.79 on-foot combat distances. See docs/tw_combat.md."""
import math

from .battle_math import within
from .tables import TableError


def collision_radius(tw, actor):
    # common/misc.py:2568,3062. Ordinary scene monsters have no stage override.
    if actor.entity.kind == 'Monster':
        model = tw.get('monsters_show', actor.template)['model_id']
    elif actor.entity.kind == 'BattleNpc':
        model = tw.get('npcs_show', actor.template)['model_id']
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
    if horizontal is None and vertical is None:
        horizontal = skill.get('find_distance_horizontal')
        vertical = skill.get('find_distance_vertical')
        if horizontal is None and vertical is None:
            return True
    return bool(horizontal and vertical and within(
        source.body.position, target.body.position, horizontal + collision_radius(tw, target), vertical))


def incidental_target(skill):
    # SkillChase._get_chase_type:261, skill_helper:418. An unturned,
    # non-chasing self buff can carry the UI's selection through SkillBegin.
    return (skill.get('target_type') == 0 and skill.get('type') == 4
            and skill.get('chase') == 0 and skill.get('face') == 0
            and (skill.get('target_party') == (4,)
                 or skill.get('decontrol') == 1 and bool(skill.get('skill_begin_buff'))))


def self_buff_point(skill, point):
    """SkillHelper.do_hit:547 and Target.check_hit_target:697 retain the
    selection on a point hit. Only a zero-damage, caster-only effect can
    discard it. A sphere, fan or box still has to pass its own geometry.
    """
    if (not incidental_target(skill) or skill.get('attack_type') != 0
            or point.get('area_type') != 1 or point.get('damage_pct') != 0):
        return False
    recipients = {buff.get('target') for buff in point.get('buffs') or () if buff}
    return recipients == {1}


def can_begin(tw, source, target, skill):
    """Acquisition only. Hit points and field anchors still require in_reach."""
    if source is target:
        return True
    if incidental_target(skill):
        # Target._get_skill_targets:331–341 uses the acquisition cylinder.
        horizontal = skill.get('find_distance_horizontal')
        vertical = skill.get('find_distance_vertical')
        if horizontal and vertical:
            return within(source.body.position, target.body.position, horizontal, vertical)
    if in_reach(tw, source, target, skill):
        return True
    # skill_chase:14–20,187–198,277–279. Only CHASE_FLASH_LIST can close
    # distance in the activation itself. CHASE_WALK must arrive first. Never
    # install the client's destination or extend a hit from the starting pose.
    if skill.get('chase') in (4, 5, 6):
        horizontal = skill.get('chase_distance_horizontal')
        vertical = skill.get('chase_distance_vertical')
        if horizontal and vertical:
            return within(source.body.position, target.body.position,
                          horizontal + collision_radius(tw, target), vertical)
    return False


def facing(source, target, skill):
    # SkillChase.do_chase:60 and formula.vector_to_yaw:96 use +Z as forward.
    if target is not None and target is not source and skill.get('face') == 1:
        x, _, z = source.body.position
        tx, _, tz = target.body.position
        if (tx, tz) != (x, z):
            return math.atan2(tx - x, tz - z)
    return source.body.yaw


def _height_ok(point, y, ty):
    vertical = point.get('height')
    if vertical is None:
        return True
    top, bottom = vertical
    return bottom < ty - y < top


def in_area(tw, origin, yaw, point, target):
    """Target._find_calc_center and find_hit_entities for multi-target hits."""
    x, y, z = origin
    tx, ty, tz = target.body.position
    forward_x, forward_z = math.sin(yaw), math.cos(yaw)
    offset = point['offset'][-1] if point.get('offset') else 0
    x += offset * forward_x
    z += offset * forward_z
    radius = collision_radius(tw, target)
    # Target.find_hit_entities:806 uses type for field rows without area_type.
    area = point.get('area_type', point.get('type'))
    if area in (None, 1):
        # Single-target hits are already gated by locked target and in_reach.
        return True
    if area in (2, 4):
        reach = (point.get('radius') or 0) + radius
        dx, dz = tx - x, tz - z
        if dx * dx + dz * dz >= reach * reach or not _height_ok(point, y, ty):
            return False
        if area == 2:
            return True
        fan_yaw = yaw - (point.get('offset_angle') or 0)
        ndir_x, ndir_z = math.sin(fan_yaw), math.cos(fan_yaw)
        distance = math.hypot(dx, dz)
        if distance <= radius + 1e-6:
            return True
        angle = point.get('angle')
        if angle is None or angle >= 180:
            return True
        dot = (dx / distance) * ndir_x + (dz / distance) * ndir_z
        return dot + 1e-6 > math.cos(math.radians(angle))
    if area == 3:
        # formula.py:301,308,362. Rotate by -yaw, then intersect the target's
        # collision circle with a rectangle extending from zero to length.
        width, length = point.get('width'), point.get('length')
        if width is None or length is None:
            # Several area-3 rows store only a cylinder radius.
            reach = (point.get('radius') or 0) + radius
            dx, dz = tx - x, tz - z
            return dx * dx + dz * dz < reach * reach and _height_ok(point, y, ty)
        vertical = point.get('height')
        if vertical is not None:
            top, bottom = vertical
            if not bottom <= ty - y <= top:
                return False
        side = (tx - x) * forward_z - (tz - z) * forward_x
        ahead = (tx - x) * forward_x + (tz - z) * forward_z
        dx = max(abs(side) - width * .5, 0)
        dz = max(-ahead, ahead - length, 0)
        return dx * dx + dz * dz <= radius * radius
    if area == 5:
        # formula.py:449 sphere intersection is inclusive.
        reach = (point.get('radius') or 0) + radius
        dx, dy, dz = tx - x, ty - y, tz - z
        return dx * dx + dy * dy + dz * dz <= reach * reach
    return True
