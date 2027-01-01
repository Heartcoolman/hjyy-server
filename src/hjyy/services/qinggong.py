"""TW jump_consts, JumpAttr and SyncJump. See docs/tw_mobility.md."""
import time
from time import perf_counter
from uuid import uuid4

from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from . import actions, combat, mounts
from .airborne import FLIGHT_TIMEOUT, fast_track, slow_track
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


def allowed(previous, code):
    """Accept only reported phases and next_state transitions, never skipped costs."""
    if type(code) is not int or code not in STATES or code == previous:
        return False
    if code == 0:
        return True
    if not previous:
        return code == FALLING or bool(code & START and (code & STAGE == 1 or code & RUN))
    if previous & RUN or code & RUN:
        return bool(previous & RUN and code & RUN and
                    (code & LAND or previous & START and code & FALL))
    if bool(code & FAST) != bool(previous & FAST):
        return False
    stage = previous & STAGE
    if code & START:
        # A late fast fall can begin a new fast jump, not stage 5.
        if previous & FAST and previous & FALL and stage >= 3:
            return code & STAGE == 1
        return code & STAGE == stage + 1
    if code & STAGE != stage:
        return False
    if code & LAND:
        return True
    if code & FALL:
        return bool(previous & (START | FLY))
    return code == GLIDE and bool(previous & START)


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


def initialize(state, tw, now):
    school = state['base']['school']
    attrs = state['attr']
    cap = attrs.setdefault('QINGGONG_VALUE', tw.get('jump_resume', school)['QP_total'])
    attrs['FLY_SPD'] = float(tw.get('jump_cost', f'{school}_fast_4')['fly_speed'])
    jump = state.setdefault('jump', dict(JP=-1.0, is_promoter=0, fyzb_cd_data={}))
    if 'JP' not in jump or jump['JP'] < 0 and jump['JP'] != -1:
        raise FieldError(('jump', 'JP'), 'invalid_stamina')
    jump.update(JP=float(cap if jump['JP'] == -1 else min(cap, jump['JP'])),
                JP_resume_ts=float(now), JP_resume_speed=resume_speed(tw, school, attrs, 0, False),
                JP_resume_accelerated_speed=0.0, InWater=0, InDeepWater=0)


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
                or travel.tutorial_recovery or travel.relocation):
            return
        if not all(done.get(n) for n in world.tw.get('tasks', number).get('pre_task', ())):
            return
        pos, yaw = ground.position, ground.yaw
        if not p11_spar._inside(pos, entry['tag']):
            # If the boundary-crossing pose did reach the server, roll back
            # only that checked ground step. Never follow a supplied position.
            if air.active or not travel.previous_ground:
                return
            pos, yaw = travel.previous_ground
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


def _set_speed(tw, school, attrs, jump, code, battle, now):
    jump.update(JP_resume_ts=float(now), JP_resume_accelerated_speed=0.0,
                JP_resume_speed=resume_speed(tw, school, attrs, code, battle))


def _flight_limit(tw, attrs, code):
    if not code & FAST:
        return None
    key = 'qg_fast_change_fly_speed' if code & FLY else f'qg_fast{code & STAGE}_sp_add'
    return attrs['FLY_SPD'] + max(row[key] for row in tw.rows['jump_operation'].values())


async def _change(world, player, code, *, force_fall=False, realtime=False, received_at=None):
    air, tw = player.air, world.tw
    old = air.jump_state
    if code == old:
        return
    if not allowed(old, code):
        return _reject(player, actions.JUMP, 'invalid_transition')
    end = not code or bool(code & LAND)
    tick = time.monotonic() if received_at is None else received_at
    if air.active and tick >= air.deadline:
        return _reject(player, actions.JUMP, 'expired_flight')
    # TW RUN_JUMP -> RUN_FALL -> RUN_LAND (4352, 5120, 6144).
    # A transient contact can restart RUN before the first stable ground.
    downhill = (not old and code == (RUN | START) and air.can_resume_run(player, tick))
    relaunch = bool(not old and code & START and code & STAGE == 1 and not code & RUN
                    and air.can_relaunch(player, tick))
    if not old and ((air.active and not (relaunch or downhill)) or not player.travel or player.pending):
        return _reject(player, actions.JUMP, 'unsettled_landing')
    dismount = False
    if not end:
        mount = player.actor.properties.snapshot_root('mount', View.OWNER)
        # StateJump._report_state:265 can precede MountService.down:110.
        # A duplicate down following the combined commit is a no-op.
        dismount = bool(not old and code & START and code & STAGE == 1 and mounts.solo_rider(mount))
        if mounts.blocked(player) or mount['is_riding'] and not dismount:
            return _reject(player, actions.JUMP, 'state_forbidden')
    school, attrs, jump, battle = _context(player)
    now = time.time()
    jump['JP'] = current_jp(jump, attrs['QINGGONG_VALUE'], now)
    required = cost(tw, school, attrs, code)
    if required <= 0 and code & START and code & STAGE == 1 and not code & RUN:
        return _reject(player, actions.JUMP, 'invalid_transition')
    if jump['JP'] < required:
        _reject(player, actions.JUMP, 'not_enough_jp')
        await player.session.reply('rpc_client_jump_fall')
        return
    jump['JP'] -= required
    _set_speed(tw, school, attrs, jump, 0 if end else code, battle, now)
    action = 'JumpEnd' if end else 'JumpContinue' if old else 'Jump'
    speed_limit = None if end else _flight_limit(tw, attrs, code)

    track = fast_track(tw, player.actor.body, code & STAGE) if code & FAST and code & START else None
    arc = (slow_track(tw, player.actor.body, code & STAGE)
           if code & START and code & (STAND | SLOW) else None)

    def advance():
        # The lock spans validation, the SQLite commit and this transition.
        # Never expose a new airborne body before its charge has committed.
        if not old and not downhill:
            air.begin(player, tick, relaunch=relaunch)
        if code & RUN and not end:
            air.run_phase(tick, falling=bool(code & FALL))
        elif code & START:
            air.paid_stage(player.travel, tick, speed_limit or attrs['FLY_SPD'], arc,
                           sustained=code == (FAST | JUMP | START | (GLIDE & STAGE)))
        elif code & FALL:
            air.falling(player.travel)
        # JumpEnd can precede the first drop cast. Freeze the paid arc
        # across that boundary. FALL, LAND and glide disarm it immediately.
        if code:
            air.set_fast_jump(tick, code & STAGE, track)
        # StateJump._change_state:170–175. Standing and moving descents
        # can precede both FALL and LAND cues (:504,520).
        if code & START and code & (STAND | SLOW) and code & STAGE == 3:
            air.start_standing_return(tick)
        air.jump_state = 0 if end else code
        air.speed_limit = speed_limit
        air.glide_until = 0.0
        if end:
            if air.land(player, tick, stationary=True, land_cue=bool(code & LAND),
                        first_stage=old & STAGE == 1):
                actions.settled(player)
            return
        if code == GLIDE and jump['JP_resume_speed'] < 0:
            air.glide_until = tick + jump['JP'] / -jump['JP_resume_speed'] + 0.1
        if not code & RUN:
            air.deadline = max(tick, air.glide_until) + FLIGHT_TIMEOUT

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
                jump.update(JP=current_jp(jump, attrs['QINGGONG_VALUE'], now),
                            JP_resume_speed=speed, JP_resume_accelerated_speed=0., JP_resume_ts=now)
        jump['InWater'] = water
        await _publish(world, player, jump, refresh=False, water_change=changed)
        if player.travel:
            tick = time.monotonic() if received_at is None else received_at
            player.travel.water_changed(player, code, tick)


async def handle_locked(world, player, name, args, *, received_at=None):
    tick = time.monotonic() if received_at is None else received_at
    mode = player.air.mode(player, tick)
    if mode is Motion.CUTSCENE:
        return
    if mode is Motion.NAVIGATION and name in (actions.JUMP, actions.ROLL_COST):
        return _reject(player, name, 'state_forbidden')
    if name == actions.GROUND:
        if args[0] not in (0, 1):
            return _reject(player, name, 'invalid_ground_state')
        # Android may notify ground contact before LAND and the last height.
        # This is never enough to publish a new pose or charge another stage.
        if player.air.contact(player, bool(args[0]), tick):
            actions.settled(player)
    elif name == WATER:
        await _water(world, player, *args, received_at=tick)
    elif name == actions.JUMP:
        await _change(world, player, args[0], received_at=tick)
    elif name == actions.ROLL_COST:
        if (player.air.active or mounts.blocked(player)
                or player.actor.properties.snapshot_root('mount', View.OWNER)['is_riding']):
            return _reject(player, name, 'state_forbidden')
        roll = player.travel.unpaid_roll(player, tick) if player.travel else None
        if roll is None:
            return _reject(player, name, 'unmatched_roll')
        school, attrs, jump, battle = _context(player)
        now = time.time()
        required = cost(world.tw, school, attrs, 0, roll=True, battle=battle)
        jump['JP'] = current_jp(jump, attrs['QINGGONG_VALUE'], now)
        if jump['JP'] < required:
            return _reject(player, name, 'not_enough_jp')
        jump['JP'] -= required
        _set_speed(world.tw, school, attrs, jump, 0, battle, now)

        def confirm_roll():
            roll.paid = True

        with combat.observe(player.session, name, perf_counter()):
            await _publish(world, player, jump, after_commit=confirm_roll, realtime=True)


async def tick_locked(world, player, tick, *, interrupted=False, reset_water=False, realtime=False):
    """Apply changes of rate and the two endpoints, not one write per tick."""
    air = player.air
    if getattr(player, 'travel', None) and player.travel.has_motion and player.combat.forbid_move:
        player.travel.interrupt('control')
    if air.active and not interrupted and mounts.blocked(player):
        interrupted = await air.recover(player, tick, 'movement_forbidden')
    interrupted = interrupted or not air.active
    school, attrs, jump, battle = _context(player)
    if air.glide_until and tick >= air.glide_until and not interrupted:
        await _change(world, player, LAST_FALL, force_fall=True, realtime=realtime)
        return
    event = None
    if interrupted and air.jump_state:
        event = ('JumpEnd', 0)
        air.jump_state, air.glide_until, air.speed_limit = 0, 0.0, None
    now, cap = time.time(), attrs['QINGGONG_VALUE']
    speed = _movement_rate(world.tw, player, school, attrs, battle, jump, reset_water=reset_water)
    jp = current_jp(jump, cap, now)
    wet = reset_water and (jump['InWater'] or jump['InDeepWater'])
    previous = jump['JP_resume_speed']
    exhausted = jump['InDeepWater'] and jump['JP'] > 0 and jp == 0
    if event or wet or exhausted or previous != speed or jump['JP'] < cap == jp:
        # Only a switch between jump_resume's normal and combat rates can
        # share the combat checkpoint. Water, action and cap-only edits cannot.
        combat_rate = (previous != speed and not event and not reset_water and not air.jump_state
                       and not jump['InDeepWater']
                       and previous == resume_speed(world.tw, school, attrs, 0, not battle))
        if wet:
            jump.update(InWater=0, InDeepWater=0)
        jump.update(JP=jp, JP_resume_ts=now, JP_resume_accelerated_speed=0., JP_resume_speed=speed)
        await _publish(world, player, jump, event=event, realtime=realtime or combat_rate,
                       water_change=wet)


async def cancel_flight_locked(world, player, *, realtime=False, relocating=False, now=None):
    """End a flight before death or another server-side interruption."""
    tick = time.monotonic() if now is None else now
    interrupted = player.air.cancel(player, tick, relocating=relocating)
    if not interrupted and not player.air.jump_state:
        return False
    if player.actor.properties.has_root('mount'):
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

    def save(state):
        state['jump'].update(JP=current, JP_resume_ts=now)
        return b'jump_logout'

    return save
