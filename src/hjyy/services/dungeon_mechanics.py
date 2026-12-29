"""Breakable controls from TW 63.1.1.79 dungeon field generators.

skill_cues[190407_4099] -> magic_fields[10164_1].cf_create_no ->
buffs[30063_1].create_new_buffs -> 30064.add_relate_monster/add_magic_ids.
The warning and the prison have independent lifetimes. buff_consts:34,57–58
defines condition 22 (monster dead) and the caster's leave/death flags.
target_checker.filter_targets:84–88 excludes the marked target of the blast.
This is a server-only draft. No server FSM is included in the client archive.
"""
from dataclasses import dataclass
import time

from . import battle_effects as buffs, boss_ai, dungeon, qinggong
from .battle_range import in_area
from .combat import finish
from .movement import MoveError, movement_delivery


@dataclass(slots=True)
class _Prison:
    pid: bytes
    guid: int
    skill: int
    warning: object | None
    control: object
    start: float
    freeze: float
    marked: bool = False
    frozen: bool = False
    jp_steps: int = 0
    hp_steps: int = 0
    prison: object | None = None
    direct: buffs.Effect | None = None

    def key(self):
        return self.pid, self.control['No']


def spawn(tw, state, skill, mob, now, aggro, victims, entry):
    """Queue only declared warning -> linked control chains, without player writes."""
    if entry.get('cf_create_type') != 2:
        return
    # cf_create_pos_param has no decoder in the TW client. Preserve the
    # caller's eligible order without inventing a school priority or filling
    # unused slots by targeting a solo character multiple times.
    area = boss_ai._area(entry)
    candidates = {}
    for player in victims:
        if (not player.pending and not player.combat.dead
                and player.actor.body.spaceno == mob.body.point.scene
                and in_area(tw, mob.body.position, mob.body.yaw, area, player.actor)):
            candidates.setdefault(player.session.entity.wire_id, player)
    for no, delay, pid in zip(entry['cf_create_no'], entry['cf_create_time'], candidates):
        warning = tw.get('buffs', f'{no}_1')
        for after, child in warning.get('create_new_buffs', ()):
            control = tw.get('buffs', f'{child}_1')
            if (control.get('rm_cond') != 22 or not control.get('add_relate_monster')
                    or not control.get('control') or control.get('can_cause_death')):
                continue
            item = _Prison(pid, candidates[pid].actor.guid, skill['id'], warning, control,
                           now + delay, now + delay + after)
            state.mechanics.setdefault(item.key(), item)


def linked_effect(state, mob, player, point, now):
    """Bind a real field hit to its *already applied* timed effect.

    307302_4094 -> 10473 (吐丝) -> 30534_1 -> monster 19399. The field
    specifies 30 s, even though the default buff row has rm_param=120.
    No extra roll, target choice, or grant occurs in this callback.
    """
    if (state is not mob.body.boss_state or player.combat.dead or not point.get('field')
            or point['field'].get('use_skill_num') != point.get('skill_id')):
        return
    for spec in point.get('buffs') or ():
        if not hasattr(spec, 'get'):
            continue
        no = spec.get('no')
        if spec.get('target') != 2 or type(no) is not int:
            continue
        effect = player.combat.effects.get(no)
        if (effect is None or effect.start != now or not effect.duration
                or effect.row.get('rm_cond') != 22 or not effect.row.get('add_relate_monster')
                or not effect.row.get('control')):
            continue
        key = player.session.entity.wire_id, no
        item = state.mechanics.get(key)
        if item is None:
            item = _Prison(key[0], player.actor.guid, point['skill_id'], None, effect.row, now, now,
                           direct=effect)
            state.mechanics[key] = item
        elif item.direct is not None and item.guid == player.actor.guid:
            item.direct = effect
            item.freeze = now


def _ours(effects, row, mob, start):
    effect = effects.get(row['No'])
    return effect is not None and effect.source_guid == mob.guid and effect.start == start


def _pulses(row, start, now, resource):
    # VariableTextManager._get_jineng_num:554–556 uses fraction / interval.
    # Both TW ice rows specify (resource, interval, fraction, count, delay).
    kind, interval, rate, count, delay = row['change_HPMPJP_PCT']
    if kind != resource or now < start + delay:
        return 0, 0., start
    steps = min(count, int((now - start - delay) / interval) + 1)
    return steps, rate, start + delay + (steps - 1) * interval


def _spawn_linked(world, inst, mob, player, item, now):
    flow = inst.flow
    # SERVER_DRAFT_POLICY: interpret the second value as a spawn delay.
    # The original monsters and the explicit level override supply all HP.
    number, delay = item.control['add_relate_monster']
    if flow is None or item.prison is not None or now < item.freeze + delay:
        return
    # Dynamic placements share the usual allocator and encounter teardown
    # but never pollute by_serial, WAIT_KILL or the first-clear ledger.
    serial = max((*flow.monsters, *inst.by_serial, inst.last_summon_serial)) + 1
    body = player.actor.body
    position = dict(position=tuple(body.position), orientation=body.yaw)
    level = item.control.get('relate_monster_lv') or flow.monster_level
    point = dungeon.dungeon_point(world.tw, inst.spaceno, serial, number, level,
                                  placement=position)
    actor = point.create(world.app)
    inst.last_summon_serial = serial
    inst.monsters[actor.guid] = actor
    inst.summons[mob.guid, item.key()] = (actor,)
    item.prison = actor
    flow.entities_dirty = True


def _forget(inst, mob, state, item):
    if state.mechanics.get(item.key()) is not item:
        return
    del state.mechanics[item.key()]
    if item.prison is not None:
        dungeon._retire_wave(inst, (mob.guid, item.key()))
        if inst.flow is not None:
            inst.flow.entities_dirty = True


async def _release_locked(world, inst, mob, state, player, item):
    effects = player.combat.effects.copy()
    if item.direct is not None:
        if effects.get(item.control['No']) is item.direct:
            del effects[item.control['No']]
    else:
        for row, start in ((item.warning, item.start), (item.control, item.freeze)):
            if _ours(effects, row, mob, start):
                del effects[row['No']]
    if effects != player.combat.effects:
        receipt = await player.combat.commit(world, player, effects=effects, realtime=True)
        _forget(inst, mob, state, item)
        await finish(world, player, receipt)
    else:
        _forget(inst, mob, state, item)


async def _advance_locked(world, inst, mob, state, player, item, now):
    tw, combat = world.tw, player.combat
    warning, control = item.warning, item.control
    ice = item.prison
    if ice is not None and (ice.body.died is not None or ice.body.retired
                            or inst.monsters.get(ice.guid) is not ice):
        return await _release_locked(world, inst, mob, state, player, item)
    if item.direct is not None:
        if (combat.effects.get(control['No']) is not item.direct
                or now >= item.direct.start + item.direct.duration):
            return await _release_locked(world, inst, mob, state, player, item)
        if not item.frozen:
            if control.get('hit_ground_flag'):
                await qinggong.cancel_flight_locked(world, player, realtime=True)
            player.actor.stop_run(time.monotonic())
            item.frozen = True
        _spawn_linked(world, inst, mob, player, item, now)
        return
    effects = buffs.active(combat.effects, now, inst.spaceno, battle=True)
    if not item.marked:
        buffs.apply(effects, tw, warning['No'], item.start, inst.spaceno,
                    battle=True, source_guid=mob.guid)
    # If an immunity or a cleanse removed the warning before expiry, cancel
    # its child. A late tick may legitimately cross both scheduled times.
    expired = now >= item.start + warning['rm_param']
    if (not item.frozen and not _ours(effects, warning, mob, item.start)
            and not (item.marked and expired)):
        return await _release_locked(world, inst, mob, state, player, item)
    freeze = now >= item.freeze
    if freeze and not item.frozen:
        buffs.apply(effects, tw, control['No'], item.freeze, inst.spaceno,
                    battle=True, source_guid=mob.guid)
    if expired and _ours(effects, warning, mob, item.start):
        del effects[warning['No']]
    if freeze and (not _ours(effects, control, mob, item.freeze)
                   or now >= item.freeze + control['rm_param']):
        return await _release_locked(world, inst, mob, state, player, item)

    jp, jp_rate, latest = _pulses(warning, item.start, now, 3)
    hp, hp_rate, _ = _pulses(control, item.freeze, now, 1)
    drain_jp = jp > item.jp_steps and player.actor.properties.has_root('jump')
    lost_steps = hp - item.hp_steps
    if not item.marked and warning.get('hit_ground_flag'):
        await qinggong.cancel_flight_locked(world, player, realtime=True)

    def apply(data):
        attrs = data['attr']
        if drain_jp:
            jump, cap = data['jump'], attrs['QINGGONG_VALUE']
            # The warning drains a full JP bar at each pulse. Do not erase
            # recovery after the last pulse when several fall in one tick.
            at = max(latest, jump['JP_resume_ts'])
            jump.update(JP=max(0., qinggong.current_jp(jump, cap, at) + cap * jp_rate),
                        JP_resume_ts=at)
        if lost_steps > 0 and attrs['HP'] > 0:
            loss = round(attrs['HP_MAX'] * -hp_rate) * lost_steps
            # Only this non-lethal linked drain lacks can_cause_death. All
            # ordinary attacks and field damage retain normal death handling.
            attrs['HP'] = max(1, attrs['HP'] - loss)

    changed = effects != combat.effects or not combat.in_battle or drain_jp or lost_steps > 0
    receipt = await combat.commit(world, player, effects=effects, battle=True, realtime=True, now=now,
                                  roots=('attr', 'jump') if drain_jp else ('attr',),
                                  edit=apply if drain_jp or lost_steps > 0 else None)
    item.marked = True
    item.jp_steps, item.hp_steps = jp, hp
    if freeze and not item.frozen:
        item.frozen = True
        combat.stop(player, now)
        player.actor.stop_run(time.monotonic())
        for field_no, delay in control['add_magic_ids']:
            row = tw.get('magic_fields', f'{field_no}_1')
            if row.get('use_skill_num') == item.skill:
                boss_ai._add_field(tw, state, item.skill, row, item.freeze + delay, mob,
                                   item.pid, center=tuple(player.actor.body.position))
    if freeze:
        _spawn_linked(world, inst, mob, player, item, now)
    if receipt or changed:
        await finish(world, player, receipt)
    if drain_jp:
        # imp_jump.py:17–20 refreshes client stamina from the updated root.
        async with movement_delivery(player.session):
            await player.session.reply('rpc_client_jump_on_syn_info')


async def _run(world, inst, mob, now):
    state = getattr(getattr(mob, 'body', None), 'boss_state', None)
    if not getattr(state, 'mechanics', None):
        return
    for key, item in tuple(state.mechanics.items()):
        if now is not None and now < item.start:
            continue
        player = world.dungeons._online_player(inst, item.pid)
        if not player or player.actor.guid != item.guid:
            _forget(inst, mob, state, item)
            continue
        if now is not None and player.lock.locked():
            continue
        try:
            async with player.lock:
                if state.mechanics.get(key) is not item:
                    continue
                if world.players.get(item.guid) is not player:
                    _forget(inst, mob, state, item)
                    continue
                body = mob.body
                if (now is None or inst.destroyed or inst.wipe_in_progress or body.retired
                        or body.returning or body.died is not None or player.combat.dead
                        or not boss_ai._watching(world, inst, mob, player)):
                    await _release_locked(world, inst, mob, state, player, item)
                else:
                    await _advance_locked(world, inst, mob, state, player, item, now)
        except (ConnectionError, OSError, TimeoutError, MoveError) as exc:
            player.session.log('protocol', event='linked_control_delivery', error=type(exc).__name__)


async def tick(world, inst, mob, now):
    """Run after the animation cue and before field damage, outside player locks."""
    await _run(world, inst, mob, now)


async def clear(world, inst, mob):
    """Remove only this caster's owned effects and dynamic actors before reset."""
    await _run(world, inst, mob, None)
