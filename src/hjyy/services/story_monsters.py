"""TW 63.1.1.79 main-story special monsters. One private view per task. server-only draft."""
from dataclasses import replace
import math
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC
from hjyy.sync.schema import View
from .battle_math import _MONSTER_ATTRS, monster_attrs
from . import b3_collect_look, cycled_tasks, p8_renwuzhi, tasks as late
from .formula import evaluate, graphs
from .chapter import DOING, FINISHED, TASKS, instances
from .monsters import MonsterPoint, Stationary, _attack, check_template
from .tables import TableError, position, positive
from .visibility import Actor

ISLAND_SCENE, ISLAND_GATE, ISLAND_FIRST = 23, 15410, 15405


def quotas_of(row):
    return dict(zip(row.get('kill_special_monsters_no') or (),
                    row.get('kill_special_monsters_num') or ()))


def _entries(row, number):
    """Expand special_monsters_no/counts/pos/yaw/live_time into (no, xyz, yaw, duration)."""
    waves = row.get('special_monsters_no') or ()
    counts = row.get('special_monsters_num') or ()
    pos_waves = row.get('special_monsters_pos') or ()
    yaw_waves = row.get('special_monsters_yaw') or ()
    life = row.get('special_monsters_live_time') or ()
    if not waves or any(type(w) is not tuple or not w for w in waves):
        raise TableError('tasks', number, reason='unsupported_story_placement')
    total = sum(len(w) for w in waves)
    flat_i = 0
    result = []
    for wi, wave in enumerate(waves):
        w_counts = counts[wi] if wi < len(counts) and type(counts[wi]) is tuple else (1,) * len(wave)
        w_pos = pos_waves[wi] if wi < len(pos_waves) else ()
        w_yaw = yaw_waves[wi] if wi < len(yaw_waves) else ()
        for mi, no in enumerate(wave):
            amount = w_counts[mi] if mi < len(w_counts) else 0
            xyz = w_pos[mi] if mi < len(w_pos) else (w_pos[0] if w_pos else None)
            if not position(xyz) or not positive(no) or not positive(amount):
                raise TableError('tasks', number, reason='unsupported_story_placement')
            yaw = w_yaw[0] if len(w_yaw) == 1 else (w_yaw[mi] if mi < len(w_yaw) else 0.0)
            if type(yaw) not in (int, float) or not -math.tau <= yaw <= math.tau:
                yaw = 0.0
            if len(life) == 1 and positive(life[0]):
                duration = life[0]
            elif len(life) == total and positive(life[flat_i]):
                duration = life[flat_i]
            elif wi < len(life) and positive(life[wi]):
                duration = life[wi]
            else:
                duration = 600
            for _ in range(amount):
                result.append((no, tuple(xyz), float(yaw), duration))
            flat_i += 1
    return result


def _placements(row, number):
    return _entries(row, number)


def _eligible(tw, actor, number, row, tid):
    scene = actor.body.spaceno
    world_scene = row.get('special_monsters_world')
    pu = row.get('parallel_universes')
    if (row.get('no') != number or not world_scene or scene != world_scene
            or not row.get('kill_special_monsters_no') or not row.get('special_monsters_no')):
        return False
    if row.get('task_type') == 3:
        # Only an owned school or guild ring with actual placements and lifetimes.
        return (not pu and (tid in (str(cycled_tasks.GUILD_LOOP), '70', '71')
                            or actor.body.school in row.get('school_no', ()))
                and actor.body.level >= row.get('open_level', 1)
                and bool(row.get('special_monsters_pos') and row.get('special_monsters_live_time')))
    if pu is not None and pu != scene:
        return False
    if row.get('task_type') == 5:
        from . import p9_guanshan, p9_jianghu_adventure
        if p8_renwuzhi.active_task(tw, actor, number) or p9_guanshan.tutorial_eligible(tw, actor, row):
            return True
        # TW 14800, 14811, 14831, 14842 are private type-5 goal encounters.
        # The validated adventure path handles 14842's self-referencing pre_task.
        return (p9_jianghu_adventure.goal_task(tw, number)
                and actor.body.level >= row['open_level']
                and p9_jianghu_adventure.active_goal(actor.properties.snapshot(View.STORE), tw, number))
    if row.get('task_type') == 2:
        # Includes intermediate role steps omitted from chapter_task_order.
        return late.active_extra(tw, actor.properties, row, tid)
    if row.get('task_type') != 1:
        return False
    done = actor.properties.snapshot_root(FINISHED, View.OWNER)
    if done.get(number):
        return False
    if scene == 74:
        return pu == 74
    school = getattr(actor.body, 'school', None)
    level = getattr(actor.body, 'level', None)
    schools = row.get('school_no')
    open_level = row.get('open_level') or 1
    if (school is not None and schools and school not in schools
            or level is not None and level < open_level):
        return False
    pre = row.get('pre_task') or ()
    if scene == ISLAND_SCENE and number == ISLAND_FIRST:
        return (row.get('school_no') == (school,)
                and level is not None and level >= row.get('open_level', 1)
                and all(done.get(n) is True for n in pre))
    # On scene 23 generic story mobs wait for the reviewed 15400..15410 segment.
    if scene == ISLAND_SCENE and not done.get(ISLAND_GATE):
        return False
    return not pre or any(done.get(n) is True for n in pre)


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
    return (any(k[0] == point.task_id and m is monster
                for k, m in player.view.private_monsters.items())
            and body.expires is not None and now < body.expires)


def entry_hit(tw, player, monster, effects, hit, now):
    """Apply the scene's real final rate only to the owner's story boss.

    buffs 30553, 30554, 30596 and 30910 describe RATE_UP_FINAL_REAL as
    +100%, +200%, -30% and -100%. Only scene_info[74].entre_add_buff has
    this field (31188). Applying it after the capped RATE_UP_FINAL graph is
    a server-only inference. Leave ordinary encounters and other buffs alone.
    """
    point = monster.body.point
    if (not point.task_id or point.template.get('base_type') != 'BOSS'
            or hit.heal or not can_credit(player, monster, now)):
        return hit
    for no in tw.get('scene_info', point.scene).get('entre_add_buff', ()):
        effect = effects.get(no)
        if (not effect or effect.scene != point.scene or effect.start > now
                or effect.duration and now >= effect.start + effect.duration):
            continue
        rate = effect.row.get('RATE_UP_FINAL_REAL')
        if rate and effect.row == tw.get('buffs', f'{no}_1'):
            return replace(hit, amount=int(hit.amount * max(0, 1 + rate)))
    return hit


def _story_attrs(tw, template):
    try:
        return monster_attrs(tw, template)
    except TableError as exc:
        if exc.reason != 'invalid_health':
            raise
        # TW 81103 has positive fractional HP (6564 × 0.0001). The wire HP
        # is integral. Round up only sub-unit caps, never zero/negative rows.
        leaves = {v[1]: 1 for v in graphs()['monster']['nodes']
                  if v[0] == 'NameExpr' and v[1].startswith('MO_X4_')}
        level = template['level']
        leaves.update(sys_d_name='monsters', monster_id=template['No'], monster_level=level)
        attrs = evaluate(tw, 'monster', _MONSTER_ATTRS, leaves)
        if not 0 < attrs['HP_MAX'] < 1:
            raise
        cap = math.ceil(attrs['HP_MAX'])
        return dict(attrs, HP=cap, HP_MAX=cap, level=level)


def story_monster_point(tw, actor, row, scene, no, xyz, yaw, duration, tid):
    """Build a private MonsterPoint resolving story create_monster_level_mode from tables.

    TW monsters rows for create_monster_level_mode=1 tasks often omit `level`.
    Derive from task_level / mode / monsters.level without editing archived rows.
    """
    template = tw.get('monsters', no)
    mode = row.get('create_monster_level_mode')
    if mode == 0 or mode is None:
        level = template.get('level')
        if not positive(level) and mode is None and positive(row.get('task_level')):
            level = row['task_level']
    elif mode > 1:
        level = mode
    else:
        level = row.get('task_level') or template.get('level')
    if not positive(level):
        level = row.get('open_level') or actor.body.level or 1
    level = int(level)
    if template.get('level') != level or row.get('task_type') == 2:
        template = dict(template, level=level)
        check_template(tw, no, template)
        proto = tw.get('proto_monsters', template['prototype_id'])
        innate = tuple(tw.get('buffs', f'{n}_1') for n in template.get('birth_buff', ()))
        return MonsterPoint(
            scene, 0, no, Stationary(xyz, yaw), template,
            _story_attrs(tw, template), innate, _attack(tw, proto),
            proto.get('death_remain_time', 8), None, tid)
    return MonsterPoint.template_at(tw, scene, 0, no, xyz, yaw, task_id=tid)


def _banquet_ally(world, row, duration):
    # 50607 spawns one battle NPC for exactly the same lifetime as 81022.
    # Point 77 is unloaded. Use the task pose, not its static placement.
    no = 96005
    if (row.get('battle_npcs_world') != 74 or row.get('battle_npcs_no') != (no,)
            or row.get('battle_npcs_num') != (1,) or row.get('battle_npcs_type') != (3,)
            or row.get('battle_npcs_live_time') != (duration,)
            or world.tw.get('npcs', no).get('is_battle_type') != 1
            or not positive(world.tw.get('npcs_show', no).get('model_id'))):
        raise TableError('tasks', row['no'], reason='unsupported_banquet_ally')
    xyz, = row['battle_npcs_pos']
    yaw, = row['battle_npcs_yaw']
    if not position(xyz) or type(yaw) not in (float, int) or not math.isfinite(yaw):
        raise TableError('tasks', row['no'], reason='invalid_banquet_placement')
    entity = world.app.entity('BattleNpc', new_id())
    props = Properties(entity.guid, NPC, LIVE_VERSION, dict(No=no, serial_id=0))
    return Actor(entity, props, Stationary(tuple(xyz), float(yaw)), 0, no)


def reconcile(world, player, *, now=None, replaced=None):
    """Synchronous; call under the owner lock or before the player is activated."""
    view, actor = player.view, player.actor
    if replaced is not None:
        # School loops reuse the same wire ID, even on consecutive identical
        # draws. The previous Die has already flushed before hand-in. Its
        # corpse must not occupy the new task's (tid, template, slot).
        for key in tuple(view.private_monsters):
            if key[0] == replaced:
                del view.private_monsters[key]
        view.expired_monsters.difference_update({k for k in view.expired_monsters if k[0] == replaced})
    scene = actor.body.spaceno
    if now is None:
        now = time.time()
    tasks = actor.properties.snapshot_root(TASKS, View.OWNER)
    desired = {}
    for tid, task in instances(tasks):
        if task['state'] != DOING or task.get('ID') != tid:
            continue
        row = world.tw.get('tasks', task['No'])
        if not _eligible(world.tw, actor, task['No'], row, tid):
            continue
        progress = task.get('kill_special_monsters_num', {})
        quotas = quotas_of(row)
        remaining = {no: count - progress.get(no, 0) for no, count in quotas.items()}
        occurrences = {}
        slots = []
        for no, xyz, yaw, duration in _entries(row, task['No']):
            occ = occurrences.get(no, 0)
            occurrences[no] = occ + 1
            key = (tid, no) if occ == 0 else (tid, no, occ)
            slots.append((key, no, xyz, yaw, duration))
        # Preserve surviving siblings when a lower-index copy dies first.
        # A corpse keeps its own key until its Die event has been delivered.
        for key, no, xyz, yaw, duration in sorted(slots, key=lambda s: s[0] not in view.private_monsters):
            existing = view.private_monsters.get(key)
            if remaining.get(no, 0) <= 0 or existing and existing.body.died is not None:
                continue
            remaining[no] -= 1
            desired[key] = (row, no, xyz, yaw, duration)
    view.expired_monsters.intersection_update(desired)
    current = view.private_monsters
    for key, (row, no, xyz, yaw, duration) in desired.items():
        if key in current or key in view.expired_monsters:
            continue
        # No global placement serial exists. monster/__init__.py:31 defaults to 0.
        try:
            point = story_monster_point(world.tw, actor, row, scene, no, xyz, yaw, duration, key[0])
        except TableError as exc:
            if exc.reason != 'missing_model':
                raise
            continue  # Never publish a bad actor or grant its kill credit.
        ai = point.template.get('ai_SM')
        deck = (row['no'] in (15238, 15256, 15244)
                and ai in ('haichuan_monster_melee_circle_fsm', 'xinhaichuan_elite_monster_fsm'))
        jindao = (row['no'], no, ai) in (
            (50607, 81022, 'xinhaichuan_boss_fsm'),
            (15248, 81023, 'monster_jiaoxuewuweiyang_fsm'),
        )
        if scene == 74 and (deck or jindao):
            # ServerNonAvatarAgent.get_speed_with_move_mode:887 and
            # change_speed_with_move_mode:908. Don't edit the shared TW row.
            model = world.tw.get('model', world.tw.get('monsters_show', no)['model_id'])
            speed = point.template.get('run_move_speed') or model.get('run_move_speed') or 5
            point = replace(point, template=dict(point.template, run_move_speed=speed), watch=True)
        mob = point.create(world.app, owner_id=actor.entity.wire_id)
        mob.body.expires = now + duration
        if scene == 74 and row['no'] == 50607 and no == 81022:
            mob.body.story_ally = _banquet_ally(world, row, duration)
        current[key] = mob
    training = b3_collect_look.training_monster(world, player, now)
    for key in current.keys() - desired.keys():
        if key == training:
            continue
        # Let the killing blow's Die packet reach the victim before despawn.
        if current[key].body.died is None:
            del current[key]
    view.story_revision = actor.properties.revision


def tick(world, player, now):
    view = player.view
    if view.expired_monsters or view.story_revision != player.actor.properties.revision:
        # Retire expired subscriptions for one tick, then rebuild only active,
        # uncredited placements with fresh entity IDs and a full TW lifetime.
        view.expired_monsters.clear()
        reconcile(world, player, now=now)
    for key, mob in list(view.private_monsters.items()):
        body = mob.body
        if body.died is not None:
            if now >= body.died + body.point.corpse_time:
                del view.private_monsters[key]
        elif now >= body.expires:
            # These task rows give a lifetime but no ordinary respawn delay.
            del view.private_monsters[key]
            view.expired_monsters.add(key)
        elif body.story_ally is not None and (trial := getattr(world, 'banquet_trial', None)):
            trial(world.tw, player, mob, now)
