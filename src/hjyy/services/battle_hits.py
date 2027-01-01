"""Verified TW skill cues and packed hits shared by avatars and monsters."""
import asyncio
from dataclasses import dataclass, field, replace
import math
import random
import time

from hjyy.sync.schema import View
from . import battle_effects as buffs, battle_rewards, boss_ai, chapter, kill_rewards, story_monsters
from . import equip_repair, equipment
from .battle_math import Hit, battle_config, calculate, player_attrs
from .battle_range import can_begin, in_area, in_reach, self_buff_point
from .combat import (Cast, RecordedLife, monster_manager, avatar_death, finish, valid_party, visible,
                     visible_dead_ally)
from .combat_effect import combat_effect
from .formula import graphs
from .revive import commit_damage
from .tables import TableError, positive
from .tw_contracts import sync_event


def _worn(actor):
    if actor.properties.has_root(equipment.WORN):
        return actor.properties.snapshot_root(equipment.WORN, View.OWNER)
    return {}


def combat_rates(actor, worn, tw, *, pvp=False, config=None):
    """server-only draft. Project permanent suit rates once per side.

    formula_player[1518,2006,2636] reads AA/BB rates. No timed effect,
    saved buff or multiplication of the entire hit (which includes elements).
    """
    from . import growth, p9_zongpai
    passive = equipment.suit_passives(worn, tw, actor.body.school)
    rates = {key: passive[key] for key in equipment.SUIT_RATES
             if key in passive and (pvp or not key.startswith('PVP_'))}
    # The persisted stats omit school-specific rates. Only 1–7 have both
    # STEADY targets and AA/BB consumers in formula_player[2696,2371].
    if pvp and growth.panel_aggregation_enabled(config) and actor.properties.has_root('bqk_data'):
        source = {k: actor.properties.snapshot_root(k, View.OWNER) for k in ('base', 'bqk_data')}
        for key, value in p9_zongpai.armory_attrs(source, tw).items():
            if key.startswith('SCHOOL_') and key in graphs()['player']['targets']:
                rates[key] = value
    return rates


def with_rates(attrs, rates, *, pvp):
    attrs = attrs.copy()
    for key, value in rates.items():
        if pvp or not key.startswith(('PVP_', 'SCHOOL_')):
            attrs[key] = attrs.get(key, 0) + value
    return attrs


def _combat_attrs(actor, tw, *, pvp=False, config=None):
    rates = combat_rates(actor, _worn(actor), tw, pvp=pvp, config=config)
    return with_rates(player_attrs(actor), rates, pvp=pvp)


def suit_skills(actor, tw):
    return equipment.conditional_suits(_worn(actor), tw, actor.body.school)


def next_attack(tw, effects, targets, now, scene):
    """Spend full stacks once per damaging cue, after computing the hit."""
    change = SuitChange()
    for no, fx in list(effects.items()):
        row = fx.row
        if not row.get('next_atk_stun_para'):
            continue
        del effects[no]
        if no == 16688:
            # 16689.CRI_RATE is the attacker's bonus, never a victim buff.
            continue
        # The third parameter is not a buff level (0 occurs, and the
        # standard stun/slow/root only exist at 1). Use the matching tier
        # for tiered effects, the single base row for shared controls.
        number, duration, _ = row['next_atk_stun_para']
        level = row['level'] if f"{number}_{row['level']}" in tw.rows['buffs'] else 1
        for target, innate in targets:
            if f'{number}_{level}' in tw.rows['buffs']:
                buffs.apply(target, tw, number, now, scene, level=level,
                            duration=duration, battle=True, innate=innate)
        for number in row.get('add_self_buff', ()):
            buffs.apply(effects, tw, number, now, scene, level=row['level'], battle=True)
        if area := row.get('add_teammate_buff_area'):
            for number in row.get('add_teammate_buff', ()):
                change.allies.append((number, row['level'], area))
    return change


def revealed(previous, current):
    return (buffs.has(previous, 'invisible_self') and not buffs.has(current, 'invisible_self'))


@dataclass
class SuitChange:
    """Stage cooldowns and secondary targets until the owner commit succeeds."""
    cooldowns: dict = field(default_factory=dict)
    allies: list = field(default_factory=list)
    restore: int = 0
    counter: tuple = ()
    rebound: float = 0


def _suit_stack(tw, effects, row, count, now, scene):
    # buffs[8125,16011,16001,...]. The full stack converts into a
    # separate next-attack effect and removes the original by table rule.
    no, level = row['buff_id'][0], row['buff_level']
    base = tw.get('buffs', f'{no}_{level}')
    limit, = base['when_stacks']
    full, = base['add_new_buff_while_stacks']
    if full in effects or (base.get('rm_cond') != 21 or base.get('add_result') != limit):
        return
    if no in effects and effects[no].row['level'] == level:
        count += effects[no].stacks
    if count >= limit:
        buffs.apply(effects, tw, full, now, scene, level=level, battle=True)
    else:
        buffs.apply(effects, tw, no, now, scene, level=level, battle=True)
        if no in effects and effects[no].start == now:
            effects[no] = effects[no]._replace(stacks=count)


def suit_event(tw, skills, effects, cooldowns, now, scene, *, incoming=(), **event):
    """server-only draft. Targets 0/1/2 are self, source of control, team.
    buffs[8111_5,8112_5] carry distinct durations. 8138_5 mitigates on
    crossing 40%, but its second target (stun 1) requires incoming control.
    """
    change = SuitChange()
    # 眩晕、定身、禁疗、惩戒. No inferred control from ordinary damage.
    controls = [no for no in incoming if no in effects
                and effects[no].row.get('state_type') in (1, 3, 6, 7, 9)]
    for row, count in equipment.suit_triggers(skills, now, cooldowns, controlled=bool(controls),
                                               roll=random.random, **event):
        targets, numbers = row['target'], row['buff_id']
        if len(targets) != len(numbers) or targets[0] != 0:
            continue
        no, level = numbers[0], row['buff_level']
        if row['condition'] in (4, 12, 19, 31):
            _suit_stack(tw, effects, row, count, now, scene)
            change.rebound += row.get('rebound_dmg_block', 0)
            continue
        base = tw.get('buffs', f'{no}_{level}')
        if row['condition'] == 34 and not (base.get('RATE_RE_FINAL') or controls):
            continue
        if base.get('rm_cond') != 1 or not base.get('rm_param'):
            continue
        buffs.apply(effects, tw, no, now, scene, level=level, battle=True)
        if no not in effects or effects[no].start != now:
            continue
        if row.get('cd'):
            change.cooldowns[no] = now + row['cd']
            effects[no] = effects[no]._replace(suit_until=change.cooldowns[no])
        if pulse := base.get('change_HPMPJP_PCT'):
            resource, _, rate, repeats, delay = pulse
            if resource == 1 and repeats == 1 and delay == 0:
                change.restore += int(event['maximum'] * rate)
        if targets == (0, 2):
            change.allies.append((numbers[1], level, None))
        elif targets == (0, 1) and controls:
            for key in controls:
                del effects[key]
            change.counter = numbers[1], row['duration']
    return change


def hurt_suits(tw, player, effects, attrs, hp, hit, now, *, gp=None, incoming=()):
    if not hp or not (hit.amount or incoming):
        return SuitChange()
    return suit_event(tw, suit_skills(player.actor, tw), effects, player.combat.suit_cooldowns,
                      now, player.actor.body.spaceno, before=attrs['HP'], hp=hp,
                      maximum=attrs['HP_MAX'], incoming=incoming, blocked=hit.blocked,
                      lost_gp=gp == 0 and attrs.get('GP', 0) > 0)


def cast_suits(world, player, ctx, effects, additions, now, skill):
    """Run once on the accepted cast, including skills without hit cues."""
    if effects:
        buffs.consume_link(world.tw, effects, additions, skill, now, player.actor.body.spaceno)
    if ctx:
        member = ctx.member
        skills = member.suit_skills
        hp, cap, timers = member.hp, member.maximum, member.suit_cooldowns
        now = ctx.clock()
    else:
        skills = suit_skills(player.actor, world.tw)
        if not skills:
            return SuitChange()
        from .lunjian_battle import duel_for
        timers = player.combat.suit_cooldowns
        if duel := duel_for(world, player):
            hp, cap = duel.vitals(player)
        else:
            attrs = player_attrs(player.actor)
            hp, cap = attrs['HP'], attrs['HP_MAX']
    return suit_event(world.tw, skills, additions, timers, now, player.actor.body.spaceno,
                      cast=skill, revealed=revealed(effects, additions), hp=hp, maximum=cap)


def publish_suits(world, player, change, now):
    """Queue teammate effects for their own lock. Never edit a bystander."""
    player.combat.suit_cooldowns.update(change.cooldowns)
    if not change.allies:
        return
    from .combat import _teammates
    actor = player.actor
    for guid, member in tuple(player.view.members.items()):
        peer = world.players.get(guid)
        if (peer is None or peer is player or member.actor is not peer.actor
                or peer.combat.dead or peer.space_id != player.space_id
                or peer.actor.body.spaceno != actor.body.spaceno or not _teammates(world, player, peer.actor)):
            continue
        for no, level, area in change.allies:
            if area is None or math.dist(actor.body.position, peer.actor.body.position) <= area:
                peer.combat.suit_pending[actor.guid, no] = peer.view.epoch, level, now


def receive_suits(world, player, effects, now):
    from . import p11_battlefield
    from .combat import _teammates
    if player.combat.dead or p11_battlefield.battle_for(world, player):
        return
    for (guid, no), (epoch, level, start) in player.combat.suit_pending.items():
        source = world.players.get(guid)
        row = world.tw.get('buffs', f'{no}_{level}')
        if (source and epoch == player.view.epoch and source.space_id == player.space_id
                and _teammates(world, source, player.actor) and row.get('rm_cond') == 1
                and start + row.get('rm_param', 0) > now
                and (no not in effects or effects[no].start < start)):
            buffs.apply(effects, world.tw, no, start, player.actor.body.spaceno,
                        level=level, source_guid=guid, battle=True)
            # 16883 uses the granting 伽蓝's physical attack and the table cap.
            if no in effects and effects[no].start == start and row.get('add_self_p_atk_per'):
                rate, cap = row['add_self_p_atk_per']
                attrs = player_attrs(source.actor)
                bonus = {k: min(cap, attrs[k] * rate) for k in ('P_ATK_MIN', 'P_ATK_MAX')}
                effects[no] = effects[no]._replace(row=dict(row, **bonus))


def record_life(records, previous, effects, hp, owner=None):
    """TW skill[804_1] -> buffs.record_hp, dead_buff and revive_delay.
    The recorded effect and exact HP owner must survive the transition.
    """
    for no, record in tuple(records.items()):
        if record.owner is not owner:
            del records[no]
            continue
        if effects.get(no) is record.effect:
            continue
        del records[no]
        row = record.effect.row
        child = row.get('dead_buff')
        follow = effects.get(child)
        if (not record.triggered and follow and follow is not previous.get(child)
                and follow.start < record.due and _rate(row.get('revive_delay'))):
            records[child] = RecordedLife(follow, record.hp, follow.start + row['revive_delay'], True, owner)
    for no, fx in effects.items():
        if fx.row.get('record_hp') and fx.duration and previous.get(no) is not fx:
            records[no] = RecordedLife(fx, hp, fx.start + fx.duration, owner=owner)


def protect_lethal(tw, records, effects, now, scene, owner=None):
    """SERVER_DRAFT_POLICY: stay alive at one HP under the revival shield.
    Do not emit a death, elimination or reward while waiting for the child.
    """
    for no, record in records.items():
        fx = record.effect
        if (record.owner is not owner or record.triggered or effects.get(no) is not fx
                or fx.scene != scene or not fx.start <= now < record.due):
            continue
        delay, child = fx.row.get('revive_delay'), fx.row.get('dead_buff')
        if not (_rate(delay) and math.isfinite(delay) and positive(child)):
            continue
        proposed = effects.copy()
        del proposed[no]
        buffs.apply(proposed, tw, child, now, scene, battle=True)
        if proposed.get(child) is effects.get(child):
            continue
        buffs.apply(proposed, tw, 11, now, scene, duration=delay, battle=True)
        effects.clear()
        effects.update(proposed)
        return 1
    return 0


def life_due(tw, records, current, now, scene, owner=None, *, battle=True):
    for no, record in tuple(records.items()):
        if (record.owner is not owner or record.effect.scene != scene
                or current.get(no) is not record.effect):
            del records[no]
    ready = {no: r for no, r in records.items() if now >= r.due}
    if not ready:
        return
    effects = buffs.active(current, now, scene, battle=battle)
    for record in ready.values():
        if not record.triggered:
            continue
        row = record.effect.row
        for child, offset, duration in zip(row.get('add_new_buff', ()),
                                           row.get('add_new_buff_start_time', ()),
                                           row.get('add_new_buff_time', ())):
            start = record.effect.start + offset
            if start <= now < start + duration:
                buffs.apply(effects, tw, child, start, scene, duration=duration, battle=battle)
    return effects, max(r.hp for r in ready.values()), ready


@dataclass(frozen=True, slots=True)
class Impact:
    hit: Hit                # post-mitigation BehitPacked amount, including overkill
    hp: int                 # clamped server HP
    changed: int            # actual damage or healing for counters
    immune: bool = False


def resolve_health(tw, hit, hp, maximum, effects, now, scene, *, shields=None,
                   records=None, owner=None, bonus=None, shield_bonus=0):
    """One synchronous settlement, before any score, death or persistence.
    buffs.pt_*, fb_skill_heal and hp[_per]_shield apply to the active view.
    The caller stages a copy for Combat.commit or owns an in-memory room.
    """
    immune = (buffs.has(effects, 'fb_skill_heal') or buffs.has(effects, 'fb_heal')
              if hit.heal else _invincible(effects))
    if immune or hp <= 0:
        return Impact(Hit(0, False, False, hit.heal), hp, 0, True)
    amount = max(0, hit.amount)
    if hit.heal:
        after = min(maximum, hp + amount)
    else:
        if shields is not None and amount:
            buffs.init_shields(effects, {'HP': hp, 'HP_MAX': maximum}, shields, {})
            remaining, _ = buffs.absorb_damage(effects, shields, amount, tw, now, scene,
                                               shield_bonus=shield_bonus)
            amount = math.ceil(remaining)
        if amount and bonus:
            amount = bonus(replace(hit, amount=amount))
        after = max(0, hp - amount)
        if not after and buffs.has(effects, 'pt_no_die'):
            after = 1
        elif not after and records:
            after = protect_lethal(tw, records, effects, now, scene, owner)
    return Impact(replace(hit, amount=amount), after, abs(hp - after))


def monster_impact(tw, body, hit, effects, now, *, attacker_effects=None):
    """Monster has no Combat owner. Stage transient shields on the effects
    themselves, so a rejected award cannot spend the current incarnation's pool.
    """
    shields = {n: fx.shield_remaining for n, fx in effects.items() if fx.shield_remaining is not None}
    bonus = (buffs.modifier(attacker_effects, 'AGAINST_SHIELD_DAMAGE_CHANGE')
             if effects and attacker_effects else 0)
    impact = resolve_health(tw, hit, body.attrs['HP'], body.attrs['HP_MAX'], effects, now,
                            body.point.scene, shields=shields, shield_bonus=bonus)
    for no, remaining in shields.items():
        if no in effects:
            effects[no] = effects[no]._replace(shield_remaining=remaining)
    return impact


def duel_impact(world, battle, target, hit, *, now=None, effects=None, pools=None):
    """Apply a validated hit to a 1v1 overlay. The RPC stages its effects
    and pools for a live projection. Server-only direct calls own them here.
    """
    state = target.combat
    scene = target.actor.body.spaceno
    hp, maximum = battle.vitals(target)
    if now is None:
        now = time.time()
    direct = effects is None
    if direct:
        effects = buffs.active(state.effects, now, scene, battle=True)
        pools = state.shields, state.gp_shields, state.spent_gp
    impact = resolve_health(world.tw, hit, hp, maximum, effects, now, scene,
                            shields=pools[0], records=state.recorded_life, owner=battle)
    if direct:
        record_life(state.recorded_life, state.effects, effects, hp, battle)
        state.effects = effects
        buffs.prune_shields(effects, pools[0], pools[1])
    return impact


def _attack(actor, point, yaw=None):
    return [point['skill_id'], point['sid'], actor.entity.wire_id,
            list(actor.body.position), actor.body.yaw if yaw is None else yaw, 0, 0, None]


def _behit(actor, hit, skill):
    # hit_server.py:43-150. An immune target may still show damage without
    # running the hit animation. Packed hits trigger skill VFX even then.
    flinch = not hit.heal
    if actor.entity.kind == 'Monster':
        innate = actor.body.point.innate
        flinch &= not any(row.get('pt_hit') or row.get('pt_normal_hit') for row in innate)
    flags = int(flinch) | (hit.blocked << 3) | (hit.heal << 5) | (hit.critical << 6)
    if skill.get('_attack_kind', skill.get('atk_type')) == 2:
        flags |= 128
    return [actor.entity.wire_id, list(actor.body.position), actor.body.yaw,
            int(hit.blocked), hit.amount, 0, 0, flags]


def _packed(actor, attack, victims, *, owner=True, observers=True):
    # hit_server.py:652-722 expects an arbiter pair per target.
    actor.sync(sync_event('BehitPacked'), [attack, [[entry, [0, []]] for entry in victims]],
               owner=owner, observers=observers)


def _apply(tw, effects, point, side, index, now, scene, battle, innate=(), *, source_guid=None):
    for buff in point.get('buffs', ()) or ():
        if not hasattr(buff, 'get'):
            continue
        no = buff.get('no')
        if no is None:
            continue
        if buff.get('target') != side or buff.get('req'):
            continue
        if (buff.get('damage_all') and positive(no)
                and tw.rows['buffs'].get(f'{no}_1', {}).get('shield_type') == 5):
            continue  # Only damage_shields can supply this cue's aggregate.
        if (buff.get('level') == 0 and positive(no) and no in effects
                and effects[no].row.get('add_new_buff_start_time') == (-2.0,)
                and point.get('skill_id') in buffs._shield_actions(tw)):
            # The one-shot replacement started its cooldown at cast time.
            continue
        target_num = buff.get('target_num')
        if target_num is not None and index >= target_num:
            continue
        percent = buff.get('percent')
        if percent is None:
            percent = 10000
        if random.randrange(10000) >= percent:
            continue
        level = buff.get('level')
        if type(level) is not int or level <= 0:
            level = 1
        numbers = no if type(no) in (tuple, list) else (no,)
        durations = buff.get('duration')
        for slot, number in enumerate(numbers):
            if not positive(number):
                continue
            if type(durations) in (tuple, list):
                duration = durations[slot] if slot < len(durations) else None
            else:
                duration = durations
            buffs.apply(effects, tw, number, now, scene, level=level,
                        duration=duration, battle=battle, innate=innate, source_guid=source_guid,
                        zongpai_no=point.get('_zongpai_no', -1))


def damage_shields(tw, effects, point, growth, damage, now, scene):
    """Apply once after settling every target, before publishing the attack.

    hit_points[901503_1_90150301] and its siblings use level=0 for
    damage_all. The server's skill_dmg tier selects the matching passive
    tier. Count only HP actually removed, excluding immunity and overkill.
    """
    if not point.get('buffs') or type(damage) is not int or damage <= 0 or not growth:
        return
    for spec in point['buffs']:
        if (not spec or spec.get('damage_all') != 1 or spec.get('target') != 1
                or spec.get('level') != 0 or spec.get('percent') != 10000
                or spec.get('req') or spec.get('req_list')):
            continue
        no, level = spec.get('no'), growth.get('level')
        if (not positive(no) or not positive(level) or growth.get('id') != point.get('skill_id')
                or tw.rows['hit_points'].get(point.get('sid')) is not point):
            continue
        row = tw.rows['buffs'].get(f'{no}_{level}')
        if not row or row.get('shield_type') != 5 or not row.get('shield_type_param5'):
            continue
        previous = effects.get(no)
        buffs.apply(effects, tw, no, now, scene, level=level, battle=True)
        if effects.get(no) is not previous:
            effects[no] = effects[no]._replace(damage_total=damage)


def _rate(value):
    return value if (type(value) in (int, float) and not isinstance(value, bool)
                     and value > 0) else 0


def _skill_gp_damage(cast, point):
    for row in (cast.growth, cast.row, point):
        if hasattr(row, 'get'):
            value = _rate(row.get('SKILL_GP_DAMAGE'))
            if value:
                return value
    return 0


def _apply_taunt(world, body, player, applied, now):
    previous = body.effects
    body.effects = applied
    for no, effect in applied.items():
        if (effect.row.get('target_change') == 1 and previous.get(no) != effect
                and effect.duration > 0):
            if not body.target:
                body.last_step = now
            body.taunt_by = player.actor.guid
            body.taunt_until = effect.start + effect.duration
    if getattr(body, 'taunt_by', None) is not None:
        body.select_target(world, now)


def _healing_hate(world, player, ally, skill, restored, now, source_guid):
    if restored <= 0:
        return
    healer = player if source_guid is None else world.players.get(source_guid)
    if not healer or healer.actor.body.spaceno != ally.actor.body.spaceno:
        return
    from . import p11_guild_bandit_pve
    if hasattr(world, 'p11_team'):
        world.p11_team.heal(healer, ally, restored, skill.get('id', 0))
    p11_guild_bandit_pve.record_support(world, healer, heal=restored)
    if 'skill_hate_para' not in skill:
        return
    for member in healer.view.members.values():
        mob = member.actor
        if mob.entity.kind != 'Monster':
            continue
        body = mob.body
        if (ally.actor.guid not in body.hate and ally.actor.entity.wire_id != body.target):
            continue
        if (body.died is not None or body.retired or body.returning or body.resolving
                or visible(world, healer, mob.entity.wire_id) is not mob
                or visible(world, ally, mob.entity.wire_id) is not mob
                or not body._eligible(ally)):
            continue
        before = body.target
        body.provoke(healer.actor, skill, restored, now, world)
        if before != body.target:
            body.publish(mob)


def prepare(tw):
    """Build the read-only first-cast and first-hit inputs before installing a catalog."""
    from . import battle_fields, battle_math

    for table in ('skill_dmg', 'battle_params', 'lost_skill_teach_base', 'magic_fields'):
        if not tw.rows.get(table):
            raise TableError(table, reason='missing_catalog')
    _hit_points(tw)
    _timed_only(tw)
    battle_fields.prepare(tw)
    for kind in graphs():
        battle_math._modifiers(kind)


def _timed_only(tw):
    """Exclude buff-owned hits from the client's ordinary skill report path."""
    from . import dungeon_cues
    from .tw_data import generation_index

    def build():
        # Only make a negative assertion when the animation is actually
        # present. Include every model and variant of the same attack.
        authored = {}
        for key, clip in dungeon_cues.records().items():
            numbers = authored.setdefault(int(key.partition('_')[0]), set())
            for _, kind, data in clip['events']:
                cue = data.partition(':')[0]
                if kind == dungeon_cues.HIT and cue.isdecimal():
                    numbers.add(int(cue))
        result = set()
        for buff in tw.rows.get('buffs', {}).values():
            if not buff.get('hit_start_times'):
                continue
            for entry in buff.get('add_hit_ids', ()):
                if not isinstance(entry, (tuple, list)) or not entry:
                    continue
                hit = entry[0]
                owner = _hit_points(tw).get(hit, {}).get('skill_id')
                if owner in authored and hit not in authored[owner]:
                    result.add((owner, hit))
        return frozenset(result)

    return generation_index(tw, 'battle.timed_only', None, build)


def _point(tw, cast, key):
    # The client uses either the full string SID or an integer cue. Resolve
    # once against the actual combo, never against a client-provided level.
    # hit_consts.hit_point_key fixes the cue level at one regardless of
    # skill_dmg level. Dream variants can explicitly name the base skill.
    if type(key) is bytes and key.isascii():
        key = key.decode('ascii')
    # AvatarSkillItemBase.get_hit_point:116–121 and SkillHelper._sync_hit:
    # 677–687 preserve the current combo in the string key. A replacement
    # such as skill[301001_1] references 301's animation and its 30101 cue.
    # Only bind that exact absent key to its declared source. Both encodings
    # share one cast.points entry and cannot deal a second hit.
    source = cast.row.get('skill_id')
    if positive(source) and type(key) is str:
        prefix = f"{cast.row['id']}_1_"
        if key.startswith(prefix) and key not in tw.rows['hit_points']:
            key = f'{source}_1_' + key[len(prefix):]
    for combo in (cast.row['id'], cast.row.get('skill_id')):
        if not positive(combo):
            continue
        prefix = f'{combo}_1_'
        lookup = prefix + str(key) if positive(key) else key
        if type(lookup) is not str or not lookup.startswith(prefix):
            continue
        point = tw.rows['hit_points'].get(lookup)
        if point and (combo, point.get('hit_point')) in _timed_only(tw):
            return
        branch = getattr(cast, 'zongpai_no', -1)
        if branch > 0 and lookup[len(prefix):].isdigit() and len(lookup) <= len(prefix) + 12:
            from . import p9_zongpai
            alt = p9_zongpai.effect_row(tw, 'hit_points', lookup, branch)
            if alt and alt.get('skill_id') == combo:
                # Keep the original client cue key for packing and replay rejection.
                cue = int(lookup[len(prefix):])
                if lookup == prefix + str(cue) and (point or alt.get('hit_point') == cue):
                    return dict(alt, sid=lookup, hit_point=cue, _zongpai_no=branch)
        if (point and point.get('sid') == lookup and point.get('skill_id') == combo
                and lookup == prefix + str(point['hit_point'])):
            return point


def _targets(world, player, cast, point, rows, selected):
    if type(rows) is not list or type(selected) is not bytes:
        return 'invalid_hit_target'
    bound = getattr(cast, 'combo_target', b'')
    caster_only = self_buff_point(cast.row, point)
    single = caster_only or point.get('attack_range') == 1 or bool(bound and point.get('area_type') == 1)
    if len(rows) > len(player.view.members) + 1 or single and len(rows) > 1:
        return 'hit_target_count'
    # skill_helper.py:547,656 sends the locked ID even when an area misses it.
    # Never use selected or the reported transforms to aim or centre a hit.
    area = (not single and point.get('area_type') in (2, 3, 4, 5)
            and point.get('center_type', 1) in (1, 2))
    center = player.actor.body.position
    if area and point.get('center_type') == 2 and cast.target:
        anchor = visible(world, player, cast.target)
        if anchor is None and cast.row.get('target_type') == 3:
            anchor = visible_dead_ally(world, player, cast.target)
        if anchor is None or (cast.row.get('target_type') != 3
                              and not in_reach(world.tw, player.actor, anchor, cast.row)):
            return 'hit_anchor_unavailable'
        center = anchor.body.position
    seen, found = set(), []
    for entry in rows:
        if type(entry) is not list or not entry or type(entry[-1]) is not bytes:
            return 'invalid_hit_entry'
        eid = entry[-1]  # Disregard the status prefix reported by the client.
        if not eid or eid in seen:
            return 'invalid_hit_id'
        seen.add(eid)
        actor = visible(world, player, eid)
        dead_target = False
        if actor is None and cast.row.get('target_type') == 3:
            actor = visible_dead_ally(world, player, eid)
            dead_target = actor is not None
        if actor is None:
            return 'hit_target_not_visible'
        if caster_only:
            # SkillHelper._sync_hit:656 carries the UI target even though
            # Combat.begin cleared the lock. Never credit it as a victim.
            if not can_begin(world.tw, player.actor, actor, cast.row):
                return 'hit_out_of_reach'
            continue
        if not valid_party(player, actor, cast.row):
            return 'hit_target_party'
        if actor.entity.kind == 'Monster' and actor.body.resolving:
            return getattr(actor.body, 'resolution', None) or 'hit_target_busy'
        if actor.entity.kind == 'Monster':
            from . import p11_guild_bandit_pve
            if not p11_guild_bandit_pve.can_hit(world, player, actor):
                return 'hit_target_unavailable'
        if not dead_target:
            if area:
                if (not in_area(world.tw, center, cast.yaw, point, actor)
                        and not (point.get('ignore_region') == 1 and eid == cast.target
                                 and in_reach(world.tw, player.actor, actor, cast.row))):
                    continue
            elif not in_reach(world.tw, player.actor, actor, cast.row):
                return 'hit_out_of_reach'
        found.append(actor)
    if caster_only:
        if selected and selected not in seen:
            if rows:
                return 'hit_target_mismatch'
            actor = visible(world, player, selected)
            if actor is None or not can_begin(world.tw, player.actor, actor, cast.row):
                return 'hit_target_unavailable'
        return []
    # 6209 heals the selected teammate (620901) and the caster (620903).
    # The UI can retain the teammate in the selection slot for both.
    self_hit = (bound and point.get('type_floor') == 4 and found == [player.actor]
                and 4 in cast.row.get('target_party', ()))
    if selected and selected not in seen and (not (area or self_hit) or selected != cast.target):
        return 'hit_target_mismatch'
    if single and cast.target and found and cast.target not in seen and not self_hit:
        return 'hit_target_mismatch'
    if rows and not found:
        return 'hit_outside_area'
    return found


def _revive_duration(point):
    for buff in point.get('buffs') or ():
        if hasattr(buff, 'get') and buff.get('no') == 11:
            duration = _rate(buff.get('duration'))
            if duration and math.isfinite(duration):
                return float(duration)
    return 3.0


async def report(world, player, args, now):
    from . import p11_battlefield as pvp
    state = player.combat
    context = pvp.cast_context(world, player, now)
    tid, data, extra = args
    cast = state.cast
    if (not cast or cast.epoch != player.view.epoch
            or state.dead or now > cast.expiry or context and not context.enabled
            or buffs.has(context.effects if context else state.effects, 'fb_skill')
            or not positive(tid) or tid != cast.tid + 1 or type(extra) is not dict
            or type(data) is not list or len(data) != 6 or not positive(data[0])
            or data[0] != cast.row['id']):
        return 'unmatched_hit'
    point = _point(world.tw, cast, data[1])
    # HD skill_cues[(4102, 1003/1009)] emits 210101, unlike skill.hitpoint.
    # skill_helper.py:565–573 preserves the original key even on a local fallback.
    if (not point and cast.main == 4101 and cast.row['id'] == 4102
            and cast.row.get('mode') == 'drop' and cast.row.get('start') == cast.main
            and cast.row.get('school') == 4):
        if type(data[4]) is not list or type(data[5]) is not bytes:
            return 'invalid_hit_target'
        matches = data[1] == b'4102_1_210101'
        player.session.log('protocol', event='drop_landing_cue', skill=4102,
                           matches_animation=matches, target_count=len(data[4]),
                           empty_selection=not data[5])
        if not matches or 210101 in cast.points:
            return 'invalid_hit_point'
        if data[4] or data[5]:
            return 'missing_drop_hit_definition'
        cast.points.add(210101)
        return
    if not point or point['hit_point'] in cast.points:
        return 'invalid_hit_point'
    targets = _targets(world, player, cast, point, data[4], data[5])
    while isinstance(targets, asyncio.Event):
        # A teammate's SQLite commit or the monster's outgoing attack may
        # yield between two otherwise simultaneous TCP cues. Wait for that
        # incarnation only. Recheck all IDs, AOI, distance, and the original
        # cast before consuming its point or claiming another kill.
        await targets.wait()
        if (state.cast is not cast or state.dead or cast.epoch != player.view.epoch
                or point['hit_point'] in cast.points or player.pending
                or player.session.state != 'IN_GAME' or buffs.has(state.effects, 'fb_skill')
                or world.players.get(player.actor.guid) is not player):
            return 'unmatched_hit'
        targets = _targets(world, player, cast, point, data[4], data[5])
    if isinstance(targets, str):
        return targets
    if not context and targets and targets[0].entity.kind == 'Avatar':
        # A monster wait above may have changed escrow membership since preflight.
        from . import assassination, combat
        peer = world.players.get(targets[0].guid)
        if peer and assassination.permitted(world, player, targets[0], cast.row):
            order = assassination.active_order(world, player) or assassination.active_order(world, peer)
            if not order or not all(combat.owns(p) for p in (player, peer, order.issuer)):
                return 'hunt_settlement_busy'
    cast.points.add(point['hit_point'])
    if context:
        reason = pvp.resolve_hit(world, player, targets, cast, point, now)
        if not reason and targets:
            await pvp.push_hit_locked(world, player, targets)
        return reason
    if (cast.row.get('type') == 7 and cast.row.get('target_type') == 3
            and any(target.entity.kind == 'Avatar' for target in targets)):
        from .revive import revive_ally_locked
        inv_sec = _revive_duration(point)
        remaining, revived = [], False
        for target in targets:
            if target.entity.kind != 'Avatar':
                remaining.append(target)
                continue
            owner = world.players.get(target.guid)
            if owner is None or not owner.combat.dead:
                remaining.append(target)
                continue
            if (buffs.has(owner.combat.effects, 'fb_revive')
                    or buffs.has(owner.combat.effects, 'cannot_revive')):
                continue
            if owner is not player and not owner.lock.locked():
                return 'unlocked_heal_target'
            if await revive_ally_locked(world, player, owner, now, invincible_sec=inv_sec):
                revived = True
        targets = remaining
        if revived and not targets:
            return await _functional_hit(world, player, [], cast, point, now)
    if cast.row.get('type') == 6:
        if not targets:
            return 'invalid_heal_target'
        allies = []
        for target in targets:
            if target.entity.kind != 'Avatar':
                return 'invalid_heal_target'
            ally = world.players.get(target.guid)
            if ally is None:
                return 'invalid_heal_target'
            if not ally.lock.locked():
                return 'unlocked_heal_target'
            allies.append(ally)
        if not point.get('damage_pct'):
            return await _functional_hit(world, player, targets, cast, point, now)
        if cast.growth is None:
            return 'invalid_hit_point'
        return await _heal_many(world, player, allies, cast, point, now)
    if not point.get('damage_pct'):
        return await _functional_hit(world, player, targets, cast, point, now)
    if not targets:
        return
    from . import assassination
    if assassination.permitted(world, player, targets[0], cast.row):
        return await assassination.resolve_hit(world, player, targets, cast, point, now)
    if any(target.entity.kind != 'Monster' for target in targets):
        from .lunjian_battle import duel_for
        if duel_for(world, player) is not None and any(t is not player.actor for t in targets):
            return await duel_hit(world, player, targets, cast, point, now)
        if (0 in (cast.row.get('target_party') or (0,))
                and any(t.entity.kind == 'Avatar' and t is not player.actor for t in targets)):
            return await _guild_hits(world, player, targets, cast, point, now)
        return await _functional_hit(world, player, targets, cast, point, now)
    if cast.growth is None:
        return 'invalid_hit_point'
    return await strike(world, player, targets, cast, point, now)


async def duel_hit(world, player, targets, cast, point, now):
    """One verified hit on the current 1v1 overlay. Both owners are locked."""
    from . import lunjian_battle, p11_spar
    duel = lunjian_battle if lunjian_battle.battle_for(world, player) else p11_spar
    if len(targets) != 1:
        return 'invalid_duel_target'
    opponent = world.players.get(targets[0].guid)
    if (opponent is None or opponent.actor is not targets[0]
            or cast.growth is None or not duel.can_damage(world, player, opponent)):
        return 'invalid_duel_target'
    await opponent.combat.restore_life(world, opponent, now)
    # No await between validating the two arena sessions and recording damage.
    source, victim = player.actor, opponent.actor
    config = battle_config(world)
    attacker = _combat_attrs(source, world.tw, pvp=True, config=config)
    defender = _combat_attrs(victim, world.tw, pvp=True, config=config)
    battle = duel.battle_for(world, player)
    if not battle or not duel.can_damage(world, player, opponent):
        return 'invalid_duel_target'
    attacker['HP'], attacker['HP_MAX'] = battle.vitals(player)
    defender['HP'], defender['HP_MAX'] = battle.vitals(opponent)
    scene = source.body.spaceno
    outgoing = buffs.active(player.combat.effects, now, scene, battle=True)
    incoming = buffs.active(opponent.combat.effects, now, scene, battle=True)
    hit = calculate(world.tw, 'player', buffs.adjust(attacker, outgoing, player_tw=world.tw),
                    buffs.adjust(defender, incoming, player_tw=world.tw),
                    cast.row, cast.growth, point, pvp=True, config=config)
    receipts = {}
    if hit.amount:
        peer = opponent.combat
        pools = peer.shields.copy(), peer.gp_shields.copy(), peer.spent_gp.copy()
        result = duel.apply_damage(world, player, opponent, hit.amount, skill_id=cast.row['id'],
                                   critical=hit.critical, blocked=hit.blocked, now=now,
                                   effects=incoming, pools=pools)
        if result is None:
            return 'invalid_duel_target'
        hit = result['hit']
        suit, spent = SuitChange(), SuitChange()
        if hit.amount:
            damage_shields(world.tw, outgoing, point, cast.growth,
                           defender['HP'] - result['hp'], now, scene)
            previous = incoming.copy()
            spent = next_attack(world.tw, outgoing, [] if result['dead'] else [(incoming, ())],
                                now, scene)
            controls = tuple(k for k, fx in incoming.items() if previous.get(k) != fx)
            suit = hurt_suits(world.tw, opponent, incoming, defender, result['hp'], hit, now,
                              incoming=controls)
            if suit.counter:
                no, duration = suit.counter
                buffs.apply(outgoing, world.tw, no, now, scene, duration=duration, battle=True)
        for owner, effects, change, staged in ((opponent, incoming, suit, pools),
                                               (player, outgoing, spent, None)):
            if effects != owner.combat.effects or staged and staged[0] != peer.shields:
                receipt = await owner.combat.commit(world, owner, realtime=True, effects=effects,
                                                    pools=staged, now=now)
                publish_suits(world, owner, change, now)
                receipts[owner.actor.guid] = receipt
    attack, packet = _attack(source, point, cast.yaw), _behit(victim, hit, cast.row)
    _packed(source, attack, [packet])
    for owner in (opponent, player):
        await finish(world, owner, receipts.get(owner.actor.guid))


async def _guild_hits(world, player, targets, cast, point, now):
    """A confirmed attack in a declared war. The RPC locked owners in guid order.

    SERVER_DRAFT_POLICY: use the same hit formula as local duels, ordinary
    avatar death and revival, and count each confirmed kill at most once.
    No client score is accepted. No unverified created-skill name is sent.
    """
    from uuid import uuid4
    from . import p11_treasure_guild_war as wars
    source, tw = player.actor, world.tw
    if cast.growth is None or not targets:
        return 'invalid_war_target'
    peers = []
    for actor in targets:
        peer = world.players.get(actor.guid)
        if (peer is None or peer.actor is not actor or not peer.lock.locked()
                or not wars.war_pair(world, player, peer)):
            return 'invalid_war_target'
        peers.append(peer)
    base = source.properties.snapshot_root('base', View.OWNER)
    attack = _attack(source, point, cast.yaw)
    config = battle_config(world)
    attacker = _combat_attrs(source, tw, pvp=True, config=config)
    for peer in peers:
        state, actor = peer.combat, peer.actor
        # Multi-target delivery can yield between victims. Check the current
        # declaration before each live debit. Only a death needs the score
        # transaction, which rechecks eligibility on its own connection.
        await state.restore_life(world, peer, now)
        if not wars.war_pair(world, player, peer):
            return 'invalid_war_target'
        effects = buffs.active(state.effects, now, actor.body.spaceno, battle=True)
        if _invincible(effects):
            continue
        defender = _combat_attrs(actor, tw, pvp=True, config=config)
        hit = calculate(tw, 'player', buffs.adjust(attacker, player.combat.effects),
                        buffs.adjust(defender, effects), cast.row, cast.growth, point,
                        pvp=True, config=config)
        pools = (state.shields.copy(), state.gp_shields.copy(), state.spent_gp.copy())
        if hit.amount <= 0:
            continue
        impact = resolve_health(tw, hit, defender['HP'], defender['HP_MAX'], effects, now,
                                actor.body.spaceno, shields=pools[0], records=state.recorded_life)
        hit, damage = impact.hit, impact.changed
        fatal = damage == defender['HP']
        suit = hurt_suits(tw, peer, effects, defender, defender['HP'] - damage, hit, now)

        def hurt(data, amount=damage):
            data['attr']['HP'] -= amount
            if not data['attr']['HP']:
                data['base']['dead_client_info'] = dict(
                    is_monster=0, killer_id=source.entity.wire_id, player_name=base['nickname'],
                    killer_name=base['nickname'], hostnum=base['server_hostnum'])

        key = 'guild_hit:' + uuid4().hex if fatal else None
        try:
            receipt = await commit_damage(
                world, peer, now, effects, hurt, fatal=fatal, pools=pools, operation=key,
                extra_commit=wars.hit_guard(world, player, peer, key, fatal) if fatal else None)
        except wars.WarEnded:
            return 'invalid_war_target'
        publish_suits(world, peer, suit, now)
        world.p11_team.hit(player, actor, damage, cast.row['id'],
                           critical=hit.critical, blocked=hit.blocked)
        world.p11_team.taken(peer, source, damage, cast.row['id'])
        packet = _behit(actor, hit, cast.row)
        _packed(source, attack, [packet])
        if fatal:
            actor.sync(sync_event('Die'), avatar_death([attack, packet]))
        await finish(world, peer, receipt)
    await finish(world, player)


async def _functional_hit(world, player, targets, cast, point, now):
    state, source, tw = player.combat, player.actor, world.tw
    scene = source.body.spaceno
    effects = state.effects.copy()
    _apply(tw, effects, point, 1, 0, now, scene, state.in_battle)
    monster_updates, ally_updates = [], []
    friend_index = 0
    for index, target in enumerate(targets):
        if target.entity.kind == 'Monster':
            body = target.body
            battle_rewards.participation(world, player, target)
            applied = body.effects.copy()
            _apply(tw, applied, point, 2, index, now, body.point.scene, True,
                   body.point.innate)
            if applied != body.effects:
                monster_updates.append((target, applied))
        elif target.entity.kind == 'Avatar':
            owner = player if target is source else world.players.get(target.guid)
            if owner is None:
                continue
            if owner is player:
                _apply(tw, effects, point, 2, index, now, scene, state.in_battle)
            else:
                if not owner.lock.locked():
                    return 'unlocked_heal_target'
                applied = owner.combat.effects.copy()
                _apply(tw, applied, point, 2, index, now,
                       owner.actor.body.spaceno, True, source_guid=source.guid)
                # combat_consts:53–62, skill[326_1].des_show and hit
                # 32601: side 1 is self, side 4 is *other* party members.
                # Counting the caster here also steals one of the two slots.
                teams = getattr(world, 'teams', None)
                team = teams and teams.by_member.get(source.entity.wire_id)
                if team is not None and teams.by_member.get(target.entity.wire_id) is team:
                    _apply(tw, applied, point, 4, friend_index, now,
                           owner.actor.body.spaceno, True, source_guid=source.guid)
                    friend_index += 1
                if applied != owner.combat.effects:
                    ally_updates.append((owner, applied))
    receipt = await state.commit(world, player, realtime=True, effects=effects)
    ally_receipts = []
    for owner, applied in ally_updates:
        ally_receipt = await owner.combat.commit(world, owner, realtime=True, effects=applied)
        ally_receipts.append((owner, ally_receipt))
    for target, applied in monster_updates:
        body = target.body
        if body.died is None and not body.resolving:
            _apply_taunt(world, body, player, applied, now)
            body.publish(target)
    await finish(world, player, receipt)
    for owner, ally_receipt in ally_receipts:
        await finish(world, owner, ally_receipt)


def _reserve(body):
    body.resolving = True
    if getattr(body, 'private_space', None) is not None:
        body.resolution = asyncio.Event()


def _release(body):
    body.resolving = False
    event = getattr(body, 'resolution', None)
    if event is not None:
        body.resolution = None
        event.set()


async def strike(world, player, targets, cast, point, now):
    from . import p11_guild_bandit_pve
    if any(not p11_guild_bandit_pve.can_hit(world, player, actor) for actor in targets):
        return 'hit_target_unavailable'
    # No second viewer may consume an incarnation during the owner's commit.
    for actor in targets:
        _reserve(actor.body)
    # A disconnect must not let a second player kill an incarnation while
    # SQLite has committed the first kill but its in-memory HP is still live.
    pending = asyncio.create_task(_strike(world, player, targets, cast, point, now))
    cancelled = False
    try:
        while not pending.done():
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                cancelled = True
        result = pending.result()
        if cancelled:
            raise asyncio.CancelledError
        return result
    finally:
        for actor in targets:
            _release(actor.body)


async def _heal(world, player, ally, cast, point, now):
    return await _heal_many(world, player, [ally], cast, point, now)


async def _heal_many(world, player, allies, cast, point, now, *, hate_skill=None, source_guid=None):
    from .lunjian_battle import duel_for
    if hate_skill is None:
        hate_skill = cast.row
    src, tw = player.actor, world.tw
    scene = src.body.spaceno
    state = player.combat
    duel = duel_for(world, player)
    if any(ally is not player and (duel or duel_for(world, ally)) for ally in allies):
        return 'invalid_heal_target'
    effects = state.effects.copy()
    _apply(tw, effects, point, 1, 0, now, scene, state.in_battle)
    caster_attrs = player_attrs(src)
    if duel:
        caster_attrs['HP'], caster_attrs['HP_MAX'] = duel.vitals(player)
    # A periodic heal is serviced under its recipient's lock. 32601
    # grants 3019 to two friends; the HP formula's AA is still the caster.
    if source_guid is not None and source_guid != src.guid:
        healer = world.players.get(source_guid)
        if (not healer or healer.actor.body.spaceno != scene
                or getattr(healer, 'space_id', None) != getattr(player, 'space_id', None)):
            return 'missing_healer'
        current = buffs.active(healer.combat.effects, now, scene, battle=healer.combat.in_battle)
        attacker = buffs.adjust(player_attrs(healer.actor), current, player_tw=tw)
    else:
        attacker = buffs.adjust(caster_attrs, effects, player_tw=tw)
    prepared = []
    for index, ally in enumerate(allies):
        dst = ally.actor
        active = buffs.active(ally.combat.effects, now, dst.body.spaceno, battle=True)
        attr = caster_attrs if ally is player else player_attrs(dst)
        victim = buffs.adjust(attr, active, player_tw=tw)
        hit = calculate(tw, 'player', attacker, victim, cast.row, cast.growth, point,
                        scene=scene, config=battle_config(world))
        impact = resolve_health(tw, hit, attr['HP'], attr['HP_MAX'], active, now, scene)
        if ally is player:
            applied = effects
            _apply(tw, applied, point, 2, index, now, scene, state.in_battle)
            _apply(tw, applied, point, 4, index, now, scene, state.in_battle)
        else:
            if not ally.lock.locked():
                return 'unlocked_heal_target'
            applied = ally.combat.effects.copy()
            _apply(tw, applied, point, 2, index, now, dst.body.spaceno, True, source_guid=src.guid)
            _apply(tw, applied, point, 4, index, now, dst.body.spaceno, True, source_guid=src.guid)
        prepared.append((ally, impact, applied))

    receipts = []
    procs = {}
    for ally, impact, applied in prepared:
        if impact.changed:
            procs[ally.actor.guid] = suit_event(
                tw, suit_skills(ally.actor, tw), applied, ally.combat.suit_cooldowns,
                now, scene, healed=True)
    for ally, impact, applied in prepared:
        if ally is player:
            continue

        before = player_attrs(ally.actor)['HP']

        def heal(state, hp=impact.hp):
            state['attr']['HP'] = hp

        receipt = await ally.combat.commit(world, ally, effects=applied, edit=heal,
                                            realtime=True, roots=('attr',))
        if ally.actor.guid in procs:
            publish_suits(world, ally, procs[ally.actor.guid], now)
        _healing_hate(world, player, ally, hate_skill, player_attrs(ally.actor)['HP'] - before,
                      now, source_guid)
        battle_rewards.assisted(world, player, ally)
        receipts.append((ally, receipt))
    self_hit = next((impact for ally, impact, _ in prepared if ally is player), None)

    def heal_self(state):
        if self_hit is not None:
            state['attr']['HP'] = self_hit.hp

    caster = await player.combat.commit(
        world, player, effects=effects, realtime=True, roots=('attr',),
        edit=heal_self if self_hit is not None and not duel else None)
    if src.guid in procs:
        publish_suits(world, player, procs[src.guid], now)
    if self_hit is not None and duel:
        duel.heal(world, player, self_hit.changed)
    elif self_hit is not None:
        _healing_hate(world, player, player, hate_skill, player_attrs(src)['HP'] - caster_attrs['HP'],
                      now, source_guid)
        battle_rewards.assisted(world, player, player)
    _packed(src, _attack(src, point, cast.yaw),
            [_behit(ally.actor, impact.hit, cast.row) for ally, impact, _ in prepared])
    for ally, receipt in receipts:
        await finish(world, ally, receipt)
    await finish(world, player, caster)


@dataclass(slots=True)
class Strike:
    target: object
    hit: Hit
    health: int
    effects: dict
    packet: list | None


def _wear(player, tw, *, died=False):
    """Roll once on a detached bag. Only durability crosses into the live edit."""
    props = player.actor.properties
    if not props.has_root(equipment.WORN):
        return {}
    worn = props.snapshot_root(equipment.WORN, View.OWNER)
    if not any(item.get('durability', 0) > 0 for _, item in equipment.iter_items(worn)):
        return {}
    changed = equip_repair.apply_combat_wear({equipment.WORN: worn}, tw, died=died)
    return {key: worn[key]['durability'] for key in changed}


async def _strike(world, player, targets, cast, point, now):
    from . import b2_xingdang_jail, p11_guild_bandit_pve
    state, source, tw = player.combat, player.actor, world.tw
    scene = source.body.spaceno
    effects = buffs.active(state.effects, now, scene, battle=True)
    attrs = _combat_attrs(source, tw)
    strikes = []
    for index, target in enumerate(targets):
        body = target.body
        attacker = buffs.against(tw, attrs, effects, body.point.template)
        if buffs.has(effects, 'must_cri_next_atk'):
            attacker = dict(attacker, MUST_CRI=1)
        applied = buffs.active(body.effects, now, scene, battle=True)
        victim = buffs.adjust(body.attrs, applied)
        hit = calculate(tw, 'player', attacker, victim, cast.row, cast.growth, point,
                        boss=buffs.is_boss(body.point.template), config=battle_config(world))
        if body.point.task_id:
            hit = story_monsters.entry_hit(tw, player, target, effects, hit, now)
        impact = monster_impact(tw, body, hit, applied, now, attacker_effects=effects)
        hit, health = impact.hit, impact.hp
        health = p11_guild_bandit_pve.limit_health(world, player, target, health)
        health = b2_xingdang_jail.limit_health(world, player, target, health)
        gp_damage = 0 if impact.immune else _skill_gp_damage(cast, point)
        if gp_damage:
            gp = body.attrs.get('GP')
            if type(gp) in (int, float) and not isinstance(gp, bool) and gp > 0:
                body.attrs['GP'] = max(0, gp - gp_damage)
        if health and not impact.immune:
            _apply(tw, applied, point, 2, index, now, scene, True, body.point.innate)
        strikes.append(Strike(target, hit, health, applied, _behit(target, hit, cast.row)))
    suit = SuitChange()
    if any(s.hit.amount for s in strikes):
        living = [(s.effects, s.target.body.point.innate) for s in strikes if s.health and s.hit.amount]
        suit = next_attack(tw, effects, living, now, scene)
        suit_event(tw, suit_skills(source, tw), effects, state.suit_cooldowns,
                   now, scene, dealt=True)
    _apply(tw, effects, point, 1, 0, now, scene, True)
    if point.get('buffs'):
        damage = sum(max(0, s.target.body.attrs['HP'] - s.health) for s in strikes)
        damage_shields(tw, effects, point, cast.growth, damage, now, scene)
    # buffs[3003_1].description grants 20% life steal on basic attacks.
    drain = 0
    if 3003 in effects and cast.row.get('auto_attack'):
        drain = min(attrs['HP_MAX'] - attrs['HP'], sum(s.hit.amount for s in strikes) // 5)
    return await _settle_strikes(world, player, strikes, effects, now, suit,
                                 skill=cast.row, attack=_attack(source, point, cast.yaw), drain=drain)


async def _settle_strikes(world, player, strikes, effects, now, suit, *, skill, attack, drain=0):
    """Share kill checks, drops and publication with passive reflected damage."""
    from . import b2_xingdang_jail, p11_guild_bandit_pve
    state, source, tw = player.combat, player.actor, world.tw
    defeated = [s.target for s in strikes if not s.health]
    reward, item = battle_rewards.evaluate(world, player, strikes)
    if reward == 'reward_capacity':
        player.session.log('protocol', event='monster_secret', item=item, outcome=reward)
        return reward
    drops = kill_rewards.prepare(world, player, defeated)
    if drops is not None and drops.full:
        player.session.log('protocol', event='kill_reward', outcome='reward_capacity')
        return 'reward_capacity'
    battle = state.in_battle or any(s.health for s in strikes)
    target = state.target
    if any(m.entity.wire_id == target for m in defeated):
        target = b''
    candidates = [(m.template, m.body.point.task_id, m.body.point.scene)
                  for m in defeated if story_monsters.can_credit(player, m, now)]
    # A private wave can die on every pulse. Check the actual task quotas
    # on a detached root before opening a kill transaction. Special spawns
    # can grant inventory too, so always run them on the full transaction.
    if (candidates and all(tid is None for _, tid, _ in candidates)
            and source.properties.has_root(chapter.TASKS)):
        probe = {chapter.TASKS: source.properties.snapshot_root(chapter.TASKS, View.STORE)}
        if not any(chapter.on_kill(probe, tw, number, task_id=None, scene=scene)
                   for number, _, scene in candidates):
            candidates = []
    settlement = bool(candidates or reward or drops is not None)
    credited = []
    wear = _wear(player, tw) if attack and strikes else None

    def award(data):
        if drain:
            data['attr']['HP'] += drain
        # Record only actual progress. Chapter rewards come at hand-in.
        for number, tid, scene_no in candidates:
            if chapter.on_kill(data, tw, number, task_id=tid, scene=scene_no):
                credited.append(number)
        if reward == 'grant':
            world.normal_items.grant(data, item, 1)
        if drops is not None:
            drops.apply(data)

    operation = 'kill:' + ':'.join(sorted(m.entity.wire_id.hex() for m in defeated)) if settlement else None
    receipt = await state.commit(world, player, effects=effects, battle=battle, target=target,
                                 realtime=not settlement, roots=('attr',) if drain else (), wear=wear,
                                 edit=award if drain or settlement else None,
                                 operation=operation, extra_commit=drops.commit if drops else None)
    publish_suits(world, player, suit, now)
    if reward:
        player.session.log('protocol', event='monster_secret', item=item, outcome=reward)
    if attack:
        public = [s.packet for s in strikes if not s.target.body.point.task_id]
        private = len(public) != len(strikes)
        _packed(source, attack, [s.packet for s in strikes], observers=not private)
        if private and public:
            _packed(source, attack, public, owner=False)
    combat_effect(source, 'hp', drain)
    for strike in strikes:
        actor = strike.target
        body = actor.body
        actual = max(0, body.attrs['HP'] - strike.health)
        if actual and hasattr(world, 'p11_team'):
            world.p11_team.hit(player, actor, actual, skill.get('id', 0),
                               critical=strike.hit.critical, blocked=strike.hit.blocked)
        body.attrs['HP'] = strike.health
        if strike.health:
            _apply_taunt(world, body, player, strike.effects, now)
            body.provoke(source, skill, strike.hit.amount, now, world)
        else:
            body.died = now
            body.target = b''
            body.hate.clear()
            body.taunt_by, body.taunt_until = None, 0.0
            body.effects.clear()
            # monster/sync_die.py:72–76 accepts die_idle for a death without a skill cue.
            actor.sync(sync_event('Die'), [attack, strike.packet] if attack else {'die_idle': True})
            player.session.log('protocol', event='monster_killed', monster=actor.template,
                               placement=actor.placement, guid=actor.guid)
        body.publish(actor)
        await p11_guild_bandit_pve.record_hit(world, player, actor, actual)
        b2_xingdang_jail.record_hit(world, player, actor)
    await finish(world, player, receipt)
    await kill_rewards.deliver(world, player, drops)
    manager = monster_manager(world, player) if defeated else None
    if manager is not None:
        inst = manager.instance_for_player(player)
        if inst is not None:
            for actor in defeated:
                if inst.monsters.get(actor.guid) is actor:
                    manager.notify_monster_dead(inst, actor)
    if credited:
        await chapter.notify_kills_locked(world, player, credited)


async def monster_strike(world, player, mob, now):
    body = mob.body
    _reserve(body)
    try:
        if boss_ai.instance_of(world, player, mob) is not None:
            await boss_ai.boss_strike(world, player, mob, now)
        else:
            await _monster_strike(world, player, mob, now)
    finally:
        _release(body)


def _invincible(effects):
    for effect in effects.values():
        row = effect.row
        if (row.get('pt_no_die') and (row.get('pt_attack') or row.get('pt_hit')
                                      or row.get('pt_skill'))
                or row.get('pt_attack') and row.get('pt_hit') and row.get('pt_skill')):
            return True
    return False


def _extra_skill_dmg(effects, skill_id):
    """Buffs such as 10016 raise damage taken from the skills they name."""
    return sum(rate for effect in effects.values()
               for number, rate in effect.row.get('extra_skill_dmg') or ()
               if number == skill_id)


async def _monster_strike(world, player, mob, now):
    body = mob.body
    skill, point, _, delay = body.point.attack

    def announce():
        body.next_attack, body.sequence = now + delay, body.sequence + 1
        # combat_net_info.SyncSkillBeginInfo: no client arbiter owns a server hit.
        mob.sync(sync_event('ServerSkill'), [body.sequence, skill['id'], body.yaw,
                                             [player.actor.entity.wire_id], [], 0,
                                             list(body.position)])

    await monster_hit(world, player, mob, skill, point, now, announce=announce)


async def monster_hit(world, player, mob, skill, point, now, *, index=0, announce=None):
    """Resolve one server-owned monster cue on a locked, living player."""
    from . import p11_dmj, p11_guild_bandit_pve
    actor, state, tw, body = player.actor, player.combat, world.tw, mob.body
    await state.restore_life(world, player, now)
    damaging = bool(point.get('damage_pct'))
    attacker = buffs.adjust(body.attrs, body.effects)
    scene = actor.body.spaceno
    effects = buffs.active(state.effects, now, scene, battle=True, death=False)
    attrs = buffs.adjust(_combat_attrs(actor, tw), effects, player_tw=tw)
    invincible = _invincible(effects)
    if invincible or not damaging:
        hit = Hit(0, False, False, False)
    else:
        hit = calculate(tw, 'monster', attacker, attrs, skill, skill, point,
                        boss=buffs.is_boss(body.point.template), config=battle_config(world))
        bonus = _extra_skill_dmg(effects, skill['id'])
        if bonus:
            hit = Hit(int(hit.amount * (1 + bonus)), hit.critical, hit.blocked, hit.heal)
    shields, gp_shields, spent = state.shields.copy(), state.gp_shields.copy(), state.spent_gp.copy()
    buffs.init_shields(effects, attrs, shields, gp_shields, spent)
    impact = resolve_health(tw, hit, attrs['HP'], attrs['HP_MAX'], effects, now, scene,
                            shields=shields, records=state.recorded_life)
    hit, hp = impact.hit, impact.hp
    gp_after = None
    if not invincible and damaging:
        raw_gp = _rate(skill.get('SKILL_GP_DAMAGE')) or _rate(point.get('SKILL_GP_DAMAGE'))
        if raw_gp:
            reduce = buffs.modifier(effects, 'REDUCE_GP_DAMAGE')
            gp_damage = raw_gp * max(0.0, 1.0 - reduce)
            for no in list(gp_shields):
                if gp_damage <= 0:
                    break
                if no not in effects:
                    del gp_shields[no]
                    continue
                value = gp_shields[no]
                if value <= 0:
                    continue
                if gp_damage >= value:
                    gp_damage -= value
                    del gp_shields[no]
                    spent.add((no, effects[no].start))
                else:
                    gp_shields[no] = value - gp_damage
                    gp_damage = 0.0
            if gp_damage > 0:
                before = attrs.get('GP', 0)
                if type(before) in (int, float) and not isinstance(before, bool):
                    gp_after = max(0, int(before - gp_damage))
    suit = SuitChange()
    if hp:
        previous = effects.copy()
        _apply(tw, effects, point, 2, index, now, scene, True)
        if not invincible:
            incoming = tuple(no for no, fx in effects.items() if previous.get(no) != fx)
            suit = hurt_suits(tw, player, effects, attrs, hp, hit, now, gp=gp_after, incoming=incoming)
        if impact.changed:
            p11_dmj.on_monster_hit(world, player, mob, effects, now)
    wear = _wear(player, tw, died=not hp) if damaging and not invincible else None

    def hurt(data):
        data['attr']['HP'] = hp
        if gp_after is not None:
            data['attr']['GP'] = gp_after
        if not hp:
            data['base']['dead_client_info'] = dict(is_monster=1, killer=mob.template,
                                                    killer_id=mob.entity.wire_id)
            state.resolve_killer(tw, data['base'])

    receipt = await commit_damage(world, player, now, effects, hurt, fatal=not hp, wear=wear,
                                  pools=(shields, gp_shields, spent))
    publish_suits(world, player, suit, now)
    if suit.counter:
        number, duration = suit.counter
        buffs.apply(body.effects, tw, number, now, scene, duration=duration, battle=True,
                    innate=body.point.innate, source_guid=actor.guid)
        body.publish(mob)
    actual = max(0, attrs['HP'] - hp)
    if actual and hasattr(world, 'p11_team'):
        world.p11_team.taken(player, mob, actual, skill.get('id', 0))
    p11_guild_bandit_pve.record_support(world, player, bear=actual)
    if announce:
        announce()
    attack, behit = _attack(mob, point), _behit(actor, hit, skill)
    if damaging:
        _packed(mob, attack, [behit])
    if not hp:
        actor.sync(sync_event('Die'), avatar_death([attack, behit]), observers=not body.point.task_id)
        if body.point.task_id:
            actor.sync(sync_event('Die'), avatar_death(), owner=False)
        player.session.log('protocol', event='avatar_died', monster=mob.template)
    elif buffs.has(effects, 'fb_skill'):
        state.stop(player, now)
    await finish(world, player, receipt)
    reflected = int(actual * suit.rebound)
    if (reflected and body.died is None and not _invincible(body.effects)
            and p11_guild_bandit_pve.can_hit(world, player, mob)):
        from . import b2_xingdang_jail
        effects = buffs.active(body.effects, now, body.point.scene, battle=True)
        impact = monster_impact(tw, body, Hit(reflected, False, False, False), effects, now)
        health = impact.hp
        health = p11_guild_bandit_pve.limit_health(world, player, mob, health)
        health = b2_xingdang_jail.limit_health(world, player, mob, health)
        strike = Strike(mob, impact.hit, health, effects, None)
        await _settle_strikes(world, player, [strike], state.effects, now, SuitChange(),
                              skill={}, attack=None)


def _hit_points(tw):
    from .tw_data import generation_index
    return generation_index(tw, 'battle.hit_points', None, lambda: _index_hits(tw))


def _index_hits(tw):
    index = {}
    for key, point in tw.rows.get('hit_points', {}).items():
        if not hasattr(point, 'get'):
            continue
        number = point.get('hit_point')
        if type(number) is not int:
            sid = point.get('sid')
            text = (sid if isinstance(sid, str) else str(key)).rsplit('_', 1)[-1]
            number = int(text) if text.isdigit() else None
        if type(number) is int and number > 0:
            index.setdefault(number, point)
    return index


def _buff_targets(world, player, cast, skill):
    locked = player.combat.target
    if type(locked) is bytes and locked:
        target = visible(world, player, locked)
        if (target is not None and target.entity.kind == 'Monster'
                and target.body.died is None and not target.body.resolving
                and in_reach(world.tw, player.actor, target, skill)):
            return [target]
    scene = player.actor.body.spaceno
    actors = {}
    candidates = getattr(world, 'candidates', None)
    if candidates is not None:
        try:
            actors.update(candidates(scene, simulator=getattr(
                player.session, 'is_simulator', False), viewer=player))
        except TypeError:
            actors.update(candidates(scene))
    else:
        actors.update(getattr(world, 'monsters', {}) or {})
    for guid, mob in getattr(player.view, 'private_monsters', {}).items():
        if isinstance(mob, (bytes, str)):
            continue
        actors.setdefault(guid, mob)
    origin = player.actor.body.position
    choices = []
    for guid, actor in actors.items():
        if actor.entity.kind != 'Monster' or actor.body.died is not None:
            continue
        if actor.body.resolving:
            continue
        if visible(world, player, actor.entity.wire_id) is not actor:
            continue
        if not in_reach(world.tw, player.actor, actor, skill):
            continue
        choices.append((math.dist(origin, actor.body.position), guid, actor))
    if not choices:
        return []
    choices.sort(key=lambda entry: (entry[0], entry[1]))
    return [choices[0][2]]


async def field_host_hit(world, player, cast, host, effect, now):
    """TW magic_fields 217001/314002 target=2, buffs 540200/540213.

    The field supplies the period. Each short-lived effect has exactly one
    immediate hit and the hit belongs to this host, never the selected mob.
    Retain the originating cast's learned damage row and kill ownership.
    """
    if (effect.row.get('hit_start_times') != (0.0,) or cast.growth is None
            or player.combat.dead or cast.epoch != player.view.epoch
            or effect.source_guid != player.actor.guid or host.body.resolving
            or host.body.effects.get(effect.row['No']) is not effect
            or visible(world, player, host.entity.wire_id) is not host):
        return
    hits = effect.row['add_hit_ids']
    if len(hits) != 1:
        return
    hit_id, level = hits[0]
    sid = f"{cast.row['id']}_{level}_{hit_id}"
    point = world.tw.rows['hit_points'].get(sid)
    if (point and point.get('sid') == sid and point.get('hit_point') == hit_id
            and point.get('skill_id') == cast.row['id'] and point.get('ignore_region') == 1
            and 0 in point.get('target_party', cast.row.get('target_party', ()))
            and point.get('damage_pct')):
        await strike(world, player, [host], cast, point, now)


async def _buff_hit(world, player, hit_id, hit_lv, now, source_guid=None):
    tw = world.tw
    point = _hit_points(tw).get(hit_id)
    if point is None:
        return
    skill_no = point.get('skill_id')
    if type(skill_no) is not int or skill_no <= 0:
        return
    skill = tw.rows.get('skill', {}).get(f'{skill_no}_1')
    if not skill:
        return
    main = skill.get('main_skill') or skill['id']
    growths = tw.rows.get('skill_dmg', {})
    if skill.get('type') == 6:
        # add_hit_ids supplies a hit-point level. As for a direct 32601
        # report, skill_dmg uses the learned opener level, not the cue key.
        from .battle_fields import _skill_level
        source = world.players.get(source_guid) if source_guid is not None else player
        if not source:
            return
        hit_lv = _skill_level(source, main, skill_no)
    growth = growths.get(f'{main}_{hit_lv}') or growths.get(f'{main}_1')
    if growth is None:
        return
    cast = Cast(skill, growth, main, 0, player.view.epoch, b'', now + 1.0)
    if skill.get('type') == 6:
        await _heal_many(world, player, [player], cast, point, now, source_guid=source_guid)
        return
    targets = _buff_targets(world, player, cast, skill)
    if targets:
        await strike(world, player, targets, cast, point, now)


async def tick_buff_hits(world, player, now):
    state = player.combat
    if state.dead:
        return
    scene = player.actor.body.spaceno
    current = buffs.active(state.effects, now, scene, battle=True)
    active = {}
    for no, effect in current.items():
        if no in (540200, 540213):
            continue  # Only the hostile field's monster host can emit these hits.
        times = effect.row.get('hit_start_times')
        hits = effect.row.get('add_hit_ids')
        if not times or not hits:
            continue
        if type(times) not in (tuple, list):
            times = (times,)
        if type(hits) not in (tuple, list):
            hits = (hits,)
        active[(no, effect.start)] = (effect, times, hits)
    for key in list(state.buff_hit_progress):
        if key not in active:
            del state.buff_hit_progress[key]
    for key, (effect, times, hits) in active.items():
        idx = state.buff_hit_progress.get(key, 0)
        while idx < len(times):
            start_time = times[idx]
            if (type(start_time) not in (int, float) or isinstance(start_time, bool)
                    or now - effect.start < start_time):
                break
            entry = hits[min(idx, len(hits) - 1)]
            idx += 1
            state.buff_hit_progress[key] = idx
            if type(entry) in (tuple, list):
                if not entry:
                    continue
                hit_id = entry[0]
                hit_lv = entry[1] if len(entry) > 1 else 1
            else:
                hit_id, hit_lv = entry, 1
            if type(hit_id) is not int or hit_id <= 0:
                continue
            if type(hit_lv) is not int or hit_lv <= 0:
                hit_lv = 1
            try:
                await _buff_hit(world, player, hit_id, hit_lv, now, effect.source_guid)
            except TableError:
                continue
