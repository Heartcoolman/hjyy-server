"""TW prologue and Canghai special monsters. One viewer per task instance."""
import math
import time

from hjyy.sync.schema import View
from .chapter import DOING, FINISHED, TASKS, instances
from .monsters import MonsterPoint
from .tables import TableError, position, positive


def _placements(row, number):
    # The reviewed story tasks have one wave, one position per monster and
    # one heading shared by that wave. Reject other layouts until reviewed.
    try:
        numbers, = row['special_monsters_no']
        counts, = row['special_monsters_num']
        positions, = row['special_monsters_pos']
        (yaw,), = row['special_monsters_yaw']
        life = row['special_monsters_live_time']
        if (not numbers or numbers != row['kill_special_monsters_no']
                or len(set(numbers)) != len(numbers)
                or counts != (1,) * len(numbers) or counts != row['kill_special_monsters_num']
                or row['special_monsters_type'] != counts
                or type(yaw) not in (float, int) or not -math.tau <= yaw <= math.tau):
            raise ValueError
        for no, xyz, duration in zip(numbers, positions, life, strict=True):
            if not position(xyz) or not positive(no) or not positive(duration):
                raise ValueError
            yield no, xyz, yaw, duration
    except (KeyError, TypeError, ValueError) as exc:
        raise TableError('tasks', number, reason='unsupported_story_placement') from exc


def _eligible(actor, number, row):
    scene = actor.body.spaceno
    if (row.get('no') != number
            or row.get('special_monsters_world') != scene or row.get('parallel_universes') != scene):
        return False
    if scene == 74:
        return True
    # Other school and daily tasks share this scene. Only the first duel
    # after the ship is reviewed. The chapter service validates the full route.
    if (scene != 23 or number != 15405 or row.get('school_no') != (actor.body.school,)
            or actor.body.level < row['open_level']):
        return False
    done = actor.properties.snapshot_root(FINISHED, View.OWNER)
    return not done.get(number) and all(done.get(n) is True for n in row['pre_task'])


def can_credit(player, monster, now):
    """Bind a special kill to the current subscription before the SQLite edit."""
    body = monster.body
    point = body.point
    if (point.scene != player.actor.body.spaceno or point.number != monster.template
            or body.died is not None or body.retired):
        return False
    if point.task_id is None:
        # Public mobs carry no task ID. The chapter checker excludes these
        # from special quotas, including a console copy with the same No.
        return True
    key = point.task_id, point.number
    return (player.view.private_monsters.get(key) is monster
            and body.expires is not None and now < body.expires)


def reconcile(world, player):
    """Synchronous; call under the owner lock or before the player is activated."""
    view, actor = player.view, player.actor
    scene = actor.body.spaceno
    now = time.time()
    tasks = actor.properties.snapshot_root(TASKS, View.OWNER)
    desired = {}
    for tid, task in instances(tasks):
        if task['state'] != DOING or task.get('ID') != tid:
            continue
        row = world.tw.get('tasks', task['No'])
        if not _eligible(actor, task['No'], row):
            continue
        progress = task.get('kill_special_monsters_num', {})
        for no, xyz, yaw, duration in _placements(row, task['No']):
            if progress.get(no, 0) == 0:
                desired[tid, no] = xyz, yaw, duration
    view.expired_monsters.intersection_update(desired)
    current = view.private_monsters
    for key, (xyz, yaw, duration) in desired.items():
        if key in current or key in view.expired_monsters:
            continue
        tid, no = key
        # No global placement serial exists. monster/__init__.py:31 defaults to 0.
        point = MonsterPoint.template_at(world.tw, scene, 0, no, xyz, yaw, task_id=tid)
        mob = point.create(world.app)
        mob.body.expires = now + duration
        current[key] = mob
    for key in current.keys() - desired.keys():
        # Let the killing blow's Die packet reach the victim before despawn.
        if current[key].body.died is None:
            del current[key]
    view.story_revision = actor.properties.revision


def tick(world, player, now):
    view = player.view
    if view.story_revision != player.actor.properties.revision:
        reconcile(world, player)
    for key, mob in list(view.private_monsters.items()):
        body = mob.body
        if body.died is not None:
            if now >= body.died + body.point.corpse_time:
                del view.private_monsters[key]
        elif now >= body.expires:
            # These task rows give a lifetime but no ordinary respawn delay.
            del view.private_monsters[key]
            view.expired_monsters.add(key)
