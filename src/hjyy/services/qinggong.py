"""TW jump_consts, JumpAttr and SyncJump. See docs/tw_mobility.md."""
import time
from time import perf_counter
from uuid import uuid4

from hjyy.sync.live import CATALOG, LIVE, FieldError
from hjyy.sync.schema import View
from . import actions, combat, mounts
from .movement import Motion
from .tw_contracts import sync_event

WATER = 'rpc_jump_chg_water'
STAGE, JUMP = 15, 16
STAND, SLOW, FAST = 32, 64, 128
START, FLY, FALL, LAND, RUN = 256, 512, 1024, 2048, 4096
GLIDE = FAST | JUMP | FLY | 4
FALLING = FAST | JUMP | FALL | 1
LAST_FALL = FAST | JUMP | FALL | 4
STATES = frozenset(
    (mode | stage | phase | (0 if phase == LAND else JUMP))
    for mode, count in ((STAND, 3), (SLOW, 3), (FAST, 4))
    for phase in (START, FALL, LAND) for stage in range(1, count + 1)
) | {0, RUN | START, RUN | FALL, RUN | LAND, GLIDE}


def current_jp(jump, cap, now):
    elapsed = max(0.0, now - jump['JP_resume_ts'])
    value = (jump['JP'] + jump['JP_resume_speed'] * elapsed
             + jump['JP_resume_accelerated_speed'] * (elapsed + 1) * elapsed / 2)
    return min(float(cap), max(0.0, value))


def _reduction(attrs):
    return max(0.0, 1.0 - attrs.get('F_NAILI', 0))


def cost(tw, school, attrs, code, *, roll=False, battle=False):
    if roll:
        row = tw.get('jump_cost', f'{school}_roll_1')
        if battle:
            return abs(row['QP_pve_consume'])
        amount = row['QP_normal_consume']
    elif code & START and not code & RUN:
        mode = 'fast' if code & FAST else 'slow'
        row = tw.get('jump_cost', f'{school}_{mode}_{code & STAGE}')
        amount = row['QP_crash_consume' if code & FAST else 'QP_normal_consume']
    else:
        return 0.0
    return abs(amount) * _reduction(attrs)


def resume_speed(tw, school, attrs, code, battle):
    row = tw.get('jump_resume', school)
    if code == GLIDE:
        return -abs(tw.get('jump_cost', f'{school}_fast_4')['fly_cost_base']) * _reduction(attrs)
    if code & FALL:
        speed = abs(row['fall_qg_recovery'])
    elif code:
        speed = abs(row['QP_jump_recovery'])
    elif battle:
        speed = abs(row['QP_pve_recovery'])
    else:
        extra = (attrs['QINGGONG_VALUE'] - row['QP_total']) / row['QP_total']
        speed = abs(row['QP_normal_recovery']) * (1 + extra * row['QP_normal_recovery_ratio'])
    # JumpAttr:551–558 scales only positive regeneration. Glide is a debit.
    if speed > 0:
        speed *= 1 + attrs.get('QP_RECOVERY_RATE', 0)
    return float(speed)


def _jump_rule(player=None, sample=None, schema=None):
    if schema is not None:
        return schema.child('jump')
    props = getattr(getattr(player, 'actor', None), 'properties', None)
    psch = getattr(props, 'schema', None)
    if psch is not None:
        return psch.child('jump')
    if player is not None:
        return CATALOG.child('jump')
    if isinstance(sample, dict) and type(sample.get('JP')) is float:
        return CATALOG.child('jump')
    return LIVE.child('jump')


def _jump_fields(jr, *, jp=None, now=None, speed=None):
    is_int = jr.child('JP').kind is int
    out = {}
    if jp is not None:
        out['JP'] = int(round(jp)) if is_int else float(jp)
    if now is not None:
        out['JP_resume_ts'] = int(now) if is_int else float(now)
    if speed is not None:
        out['JP_resume_speed'] = int(round(speed)) if is_int else float(speed)
        out['JP_resume_accelerated_speed'] = 0 if is_int else 0.0
    return {k: v for k, v in out.items() if k in jr.children}


def _water_fields(jr, water=None, deep=None):
    out = {}
    if water is not None:
        out['InWater'] = water
    if deep is not None:
        out['InDeepWater'] = deep
    return {k: v for k, v in out.items() if k in jr.children}

def initialize(state, tw, now, *, schema=None):
    school = state['base']['school']
    attrs = state['attr']
    cap = attrs.setdefault('QINGGONG_VALUE', tw.get('jump_resume', school)['QP_total'])
    attrs['FLY_SPD'] = float(tw.get('jump_cost', f'{school}_fast_4')['fly_speed'])
    jump = state.setdefault('jump', dict(JP=-1.0, is_promoter=0, fyzb_cd_data={}))
    if 'JP' not in jump or jump['JP'] < 0 and jump['JP'] != -1:
        raise FieldError(('jump', 'JP'), 'invalid_stamina')
    jr = _jump_rule(sample=jump, schema=schema)
    jump.update(_jump_fields(jr, jp=(cap if jump['JP'] == -1 else min(cap, jump['JP'])),
                             now=now, speed=resume_speed(tw, school, attrs, 0, False)))
    jump.update(_water_fields(jr, 0, 0))


def _context(player):
    props = player.actor.properties
    return (player.actor.body.school, props.snapshot_root('attr', View.OWNER),
            props.snapshot_root('jump', View.OWNER), getattr(player.combat, 'in_battle', False))


def _reject(player, name, reason):
    session = player.session
    session.log('protocol', event='action_rejected', rpc_name=name, reason=reason)
    session.app.gaps.record('action', name, reason, session=session)


async def tutorial_drop(session, name, args):
    """XinshouManager:36–52,63–69 -> StateXinshouDropDie:133–144.

    The polygon exit is local. P1431 still places the server inside tag.
    s74.rebirth_table and save_point are empty. Reuse checked ground only.
    StateXinshouDropDie:16–18 -> SyncRevive:12 -> StateRevive:40–45,67.
    """
    from . import chapter, chapter_rules, p11_spar

    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or player.pending or session.state != 'IN_GAME':
            return
        body = player.actor.body
        entry = world.tw.rows['xinshou_info'].get(body.school)
        props, travel, air = player.actor.properties, player.travel, player.air
        if (args or not entry or body.spaceno not in entry['space_no'] or not entry.get('drop_cutscene')
                or not travel or not session.app.space.matches(player)
                or mounts.blocked(player) or player.combat.in_battle
                or player.combat.cast or props.snapshot_root('mount', View.OWNER)['is_riding']):
            return
        done = props.snapshot_root(chapter.FINISHED, View.OWNER)
        if done.get(entry['abandon_task']):
            return
        session.log('protocol', event='action_notice', rpc_name=name,
                    scene=body.spaceno, epoch=player.view.epoch)
        tasks = props.snapshot_root(chapter.TASKS, View.OWNER)
        task = tasks.get(tasks.get(chapter.CURRENT), {})
        chain = chapter_rules.route(world.tw, body.school)
        number = task.get('No')
        now = time.monotonic()
        ground = air.ground_pose(player)
        if (task.get('state') != chapter.DOING or number not in chain[:chain.index(entry['abandon_task'])]
                or done.get(number) or air.mode(player, now) is Motion.CUTSCENE or not ground
                or travel.tutorial_recovery):
            return
        if not all(done.get(n) for n in world.tw.get('tasks', number).get('pre_task', ())):
            return
        pos, yaw = ground.position, ground.yaw
        if not p11_spar._inside(pos, entry['tag']):
            return
        from hjyy.entities.player_avatar import apply_local_pose_locked
        await apply_local_pose_locked(world, player, pos, yaw, now, source='tutorial_drop')
        travel.tutorial_recovery = player.view.epoch, ground.position
        player.actor.sync(sync_event('Revive'), dict(pos=list(ground.position), yaw=float(ground.yaw),
                                                      no_harm_text=True), observers=False)
        await combat.finish(world, player)


async def _publish(world, player, jump, *, event=None, force_fall=False, refresh=True,
                   after_commit=None, dismount=False, realtime=False, water_change=False):
    replies = []
    speed = None
    roots = ('jump',)
    if water_change or jump.get('InDeepWater'):
        patch = mounts.live_speed(world, player, jump=jump, mount={} if dismount else None)
        if mounts.speed_changed(player, patch):
            speed = patch
            roots += tuple(patch)
    if (speed or dismount) and player.travel:
        player.travel.reconcile_rate(player, time.monotonic())

    def save(state):
        if dismount:
            replies[:] = mounts.apply_dismount(world.tw, state)
        state['jump'] = jump
        if speed:
            mounts.apply_speed(state, speed)
        return b'jump'

    jr = _jump_rule(player)
    jump = {k: v for k, v in jump.items() if k in jr.children}
    receipt = None
    if not (realtime and combat.live_edit(world, player, roots, save)):
        with combat.measure_phase('commit_ms'):
            receipt = await world.change_locked(player, uuid4().hex, save)
    if dismount:
        mounts.publish_event(world, player, ('RideDown', {}))
    if after_commit is not None:
        after_commit()
    if event is not None:
        name, code = event
        number = sync_event(name)
        player.actor.sync(number, {'jump_state': code}, owner=False)
        team = getattr(world, 'p11_team', None)
        if team is not None:
            team.jump(player, number, {'jump_state': code})
    with combat.measure_phase('push_ms'):
        await world.flush_owner(player)
        for reply in replies:
            await player.session.reply(*reply)
        if refresh:
            await player.session.reply('rpc_client_jump_on_syn_info')
        if force_fall:
            await player.session.reply('rpc_client_jump_fall')
    if receipt is not None:
        with combat.measure_phase('commit_ms'):
            await world.app.db.delivered(receipt)


def _set_speed(jr, tw, school, attrs, jump, code, battle, now):
    jump.update(_jump_fields(jr, now=now, speed=resume_speed(tw, school, attrs, code, battle)))


async def _change(world, player, code, *, force_fall=False, realtime=False, received_at=None):
    air, tw = player.air, world.tw
    if type(code) is not int or code not in STATES:
        return _reject(player, actions.JUMP, 'invalid_parameter')
    old = air.jump_state
    if code == old:
        return
    end = not code or bool(code & LAND)
    tick = time.monotonic() if received_at is None else received_at
    if not end and player.pending:
        return
    dismount = False
    if not end:
        mount = player.actor.properties.snapshot_root('mount', View.OWNER)
        dismount = bool(code & START and mounts.solo_rider(mount))
        if mounts.blocked(player) or (mount['is_riding'] and not dismount):
            return _reject(player, actions.JUMP, 'state_forbidden')
    jr = _jump_rule(player)
    school, attrs, jump, battle = _context(player)
    now = time.time()
    jump.update(_jump_fields(jr, jp=current_jp(jump, attrs['QINGGONG_VALUE'], now)))
    required = cost(tw, school, attrs, code)
    if jump['JP'] < required:
        _reject(player, actions.JUMP, 'not_enough_jp')
        await player.session.reply('rpc_client_jump_fall')
        return
    jump['JP'] = jr.child('JP').kind(jump['JP'] - required)
    _set_speed(jr, tw, school, attrs, jump, 0 if end else code, battle, now)
    action = 'JumpEnd' if end else 'JumpContinue' if old else 'Jump'

    def advance():
        if not end and not air.active:
            air.begin(player, tick)
        air.jump_state = 0 if end else code
        air.speed_limit = None
        air.glide_until = 0.0
        if end:
            if air.land(player, tick):
                actions.settled(player)
            return
        air.on_land = False
        if code == GLIDE and jump['JP_resume_speed'] < 0:
            air.glide_until = tick + jump['JP'] / -jump['JP_resume_speed'] + 0.1

    await _publish(world, player, jump, event=(action, code), force_fall=force_fall,
                   after_commit=advance, dismount=dismount, realtime=realtime and not dismount)


def _movement_rate(tw, player, school, attrs, battle, jump, *, reset_water=False):
    air = player.air
    speed = resume_speed(tw, school, attrs, air.jump_state, battle)
    if not reset_water and not air.active and jump.get('InDeepWater'):
        from . import b3_scene_interact
        return b3_scene_interact.swim_speed(tw, player, jump, speed)
    return speed


async def _water(world, player, code, scene, *, received_at=None):
    if type(scene) is not int or scene != player.actor.body.spaceno or code not in range(4):
        return _reject(player, WATER, 'invalid_water_state')
    jr = _jump_rule(player)
    if 'InDeepWater' not in jr.children:
        return _reject(player, WATER, 'invalid_water_state')
    jump = player.actor.properties.snapshot_root('jump', View.OWNER)
    states = ((1, jump['InDeepWater']), (0, 0), (1, 1), (jump['InWater'], 0))
    water, deep = states[code]
    if (water, deep) != (jump['InWater'], jump['InDeepWater']):
        changed = deep != jump['InDeepWater']
        if changed:
            await mounts.check_ground_locked(world, player, deep)
            # Only entering or leaving deep water changes the movement rate.
            # Settle it together with the water flags before the next ride.
            jump['InDeepWater'] = deep
            school, attrs, _, battle = _context(player)
            speed = _movement_rate(world.tw, player, school, attrs, battle, jump)
            if speed != jump['JP_resume_speed']:
                now = time.time()
                jump.update(_jump_fields(jr, jp=current_jp(jump, attrs['QINGGONG_VALUE'], now),
                                         now=now, speed=speed))
        jump.update(_water_fields(jr, water))
        await _publish(world, player, jump, refresh=False, water_change=changed)


async def handle_locked(world, player, name, args, *, received_at=None):
    tick = time.monotonic() if received_at is None else received_at
    if player.air.mode(player, tick) is Motion.CUTSCENE:
        return
    if name == actions.GROUND:
        if not args or args[0] not in (0, 1):
            return _reject(player, name, 'invalid_ground_state')
        if player.air.contact(player, bool(args[0]), tick):
            actions.settled(player)
    elif name == WATER:
        if len(args) < 2:
            return _reject(player, WATER, 'invalid_water_state')
        await _water(world, player, *args[:2], received_at=tick)
    elif name == actions.JUMP:
        if not args or type(args[0]) is not int:
            return _reject(player, actions.JUMP, 'invalid_parameter')
        await _change(world, player, args[0], received_at=tick)
    elif name == actions.ROLL_COST:
        if (mounts.blocked(player)
                or player.actor.properties.snapshot_root('mount', View.OWNER)['is_riding']):
            return _reject(player, name, 'state_forbidden')
        roll = player.travel.unpaid_roll(player, tick) if player.travel else None
        if roll is None:
            return _reject(player, name, 'unmatched_roll')
        jr = _jump_rule(player)
        school, attrs, jump, battle = _context(player)
        now = time.time()
        required = cost(world.tw, school, attrs, 0, roll=True, battle=battle)
        jump.update(_jump_fields(jr, jp=current_jp(jump, attrs['QINGGONG_VALUE'], now)))
        if jump['JP'] < required:
            return _reject(player, name, 'not_enough_jp')
        jump['JP'] = jr.child('JP').kind(jump['JP'] - required)
        _set_speed(jr, world.tw, school, attrs, jump, 0, battle, now)

        def confirm_roll():
            roll.paid = True

        with combat.observe(player.session, name, perf_counter()):
            await _publish(world, player, jump, after_commit=confirm_roll, realtime=True)


async def tick_locked(world, player, tick, *, interrupted=False, reset_water=False, realtime=False):
    """Apply changes of rate and the two endpoints, not one write per tick."""
    air = player.air
    if air.active and not interrupted and mounts.blocked(player):
        interrupted = await air.recover(player, tick, 'movement_forbidden')
    interrupted = interrupted or not air.active
    school, attrs, jump, battle = _context(player)
    if air.glide_until and tick >= air.glide_until and not interrupted:
        await _change(world, player, LAST_FALL, force_fall=True, realtime=realtime)
        return
    event = None
    ended_jump = air.consume_ended_jump() if hasattr(air, 'consume_ended_jump') else 0
    if (interrupted or ended_jump) and (air.jump_state or ended_jump):
        event = ('JumpEnd', 0)
        air.jump_state, air.glide_until, air.speed_limit = 0, 0.0, None
    now, cap = time.time(), attrs['QINGGONG_VALUE']
    speed = _movement_rate(world.tw, player, school, attrs, battle, jump, reset_water=reset_water)
    jp = current_jp(jump, cap, now)
    wet = reset_water and (jump.get('InWater') or jump.get('InDeepWater'))
    previous = jump['JP_resume_speed']
    exhausted = jump.get('InDeepWater') and jump['JP'] > 0 and jp == 0
    if event or wet or exhausted or previous != speed or jump['JP'] < cap == jp:
        # Only a switch between jump_resume's normal and combat rates can
        # share the combat checkpoint. Water, action and cap-only edits cannot.
        combat_rate = (previous != speed and not event and not reset_water and not air.jump_state
                       and not jump.get('InDeepWater')
                       and previous == resume_speed(world.tw, school, attrs, 0, not battle))
        jr = _jump_rule(player)
        if wet:
            jump.update(_water_fields(jr, 0, 0))
        jump.update(_jump_fields(jr, jp=jp, now=now, speed=speed))
        await _publish(world, player, jump, event=event, realtime=realtime or combat_rate,
                       water_change=wet)


async def cancel_flight_locked(world, player, *, realtime=False, relocating=False, now=None):
    """End a flight before death or another server-side interruption."""
    tick = time.monotonic() if now is None else now
    interrupted = player.air.cancel(player, tick, relocating=relocating)
    if not interrupted and not player.air._ended_jump:
        return False
    props = player.actor.properties
    if props.has_root('jump') and props.has_root('attr'):
        await tick_locked(world, player, tick, interrupted=True, realtime=realtime)
    return True


def logout_change(player, now):
    """Detach the online interval before server_init_on_player_login resets it."""
    if getattr(player, 'travel', None):
        player.travel.interrupt('logout')
    _, attrs, jump, _ = _context(player)
    current = current_jp(jump, attrs['QINGGONG_VALUE'], now)
    if current == jump['JP']:
        return None

    jr = _jump_rule(player)
    def save(state):
        state['jump'].update(_jump_fields(jr, jp=current, now=now))
        return b'jump_logout'

    return save
