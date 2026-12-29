"""TW 63.1.1.79 simulated three-client dungeon inputs (server-only draft).

Team votes: imp_space:229 and dungeon_large_scale_enter_apply:1135.
Combat: skill_helper:139–283,547–687,831–910, skill_base:134–237.
The skill_panel opener owns the skill_dmg level and cooldown. Only the
current model's skill_cues generate hit_points and magic_fields packets.
"""
from collections import Counter
import json
import math
from pathlib import Path

from hjyy.services import dungeon_cues
from tests.integration.dungeon_character import BASIC, CLEANSE, HEAL, HUASHAN, POTION, RENEW, SCHOOL, WUDANG
from tests.integration.dungeon_wire import Phone
from tests.simulator.protocol import read_prop


class Voter(Phone):
    def _handle(self, method, msg):
        super()._handle(method, msg)
        if method in (11, 13) and msg.method.md5 == b'rpc_start_fuben_vote':
            self.inbox.append(('rpc_start_fuben_vote', read_prop(msg.param)))


# skill_panel.default_skill, in order of preference. Five Peaks (133)
# locks one target, so keep the wider attacks ahead of it in a crowd.
ROTATION = {
    HUASHAN: (123, 133, 119, 116, 115, 136, 130, 101),
    WUDANG: (413, 420, 424, 422, 421, 409, 423, 401),
    SCHOOL: (323, 320, 321, 322, BASIC),
}
BREAK_CONTROL = {HUASHAN: 131, WUDANG: 405, SCHOOL: CLEANSE}


def reachable(origin, target, row):
    distance = row.get('attack_distance_horizontal')
    if not distance:
        return True
    top, bottom = row['attack_distance_vertical']
    return bottom < target[1] - origin[1] < top and math.dist(origin, target) <= distance


def inside(origin, yaw, point, target):
    """Target.find_hit_entities. Only report centres inside the authored area."""
    dx, dy, dz = (v - u for u, v in zip(origin, target))
    top, bottom = point['height']
    if not bottom < dy < top:
        return False
    forward = dx * math.sin(yaw) + dz * math.cos(yaw) - point.get('offset', (0,))[-1]
    side = dx * math.cos(yaw) - dz * math.sin(yaw)
    if point['area_type'] == 2:
        return math.hypot(forward, side) < point['radius']
    assert point['area_type'] == 3, point['sid']
    return 0 <= forward <= point['length'] and abs(side) <= point['width'] / 2


class PartyBattle:
    def __init__(self, leader):
        self.leader, self.tw, self.clock = leader, leader.tw, leader.clock
        self.stats = Counter()
        self.spread = None

    def skill(self, sid):
        return self.tw.get('skill', f'{sid}_1')

    async def check_stats(self):
        # damage_stat_service:219–284, avatar/damage_stat:119–251.
        # Read each owner's wire totals; shared monster HP is not evidence
        # that a particular player actually dealt damage.
        damage = {}
        for role in self.leader.party:
            async with role.viewer.lock:
                await self.leader.world.p11_team.tick_locked(role.viewer)
                await self.leader.world.flush_owner(role.viewer)
            await role.peer.barrier()
            props = role.peer.props
            totals = props['damage_stat_data']['xps']
            damage[props['base']['school']] = totals['sum_damage']
            role.assertGreater(totals['sum_damage'], 0)
            if role is not self.leader:
                self.stats['healing_received'] += totals['sum_taken_heal']
        self.leader.assertEqual(set(damage), set(ROTATION))
        self.leader.assertGreater(self.stats['shared_aggro'], 0)
        self.leader.assertGreater(self.stats['ally_renewals'], 0)
        self.stats['damage'] = damage

    def ready(self, role, sid):
        spec = self.skill(sid)
        main = spec.get('main_skill') or sid
        if self.clock.elapsed < max(role.cd.get(main, 0), role.cd.get('common', 0)):
            return False
        attrs = role.peer.props['attr']
        level = role.peer.props['skills'][main]['_level']
        cost = self.tw.get('skill_dmg', f'{main}_{level}').get('MP', 0)
        return attrs['MP'] >= cost and attrs.get('SCHOOL_RES', 0) >= spec.get('SCHOOL_RES', 0)

    def choose(self, role, mob, group, crowd, boss):
        p = role.peer
        school = p.props['base']['school']
        effects = p.props.get('buffs_data', {}).get('oc_buffs', {})
        if school == SCHOOL or role.scene == 2126:
            warning = any(self.tw.get('buffs', f'{child}_1').get('control')
                          for fx in effects.values() for _, child in
                          self.tw.get('buffs', f"{fx['No']}_{fx['level']}").get('create_new_buffs', ()))
            # 10164 marks three real victims. 30063 creates 30064 after
            # 6.5 s. 1028/3027 purge the warning and 4019 provides immunity
            # through the freeze. Each phone pays for its own response.
            counter = BREAK_CONTROL[school]
            if (role.controlled() or warning) and self.ready(role, counter):
                return counter, p.raw.entity.id
        if role.controlled():
            return None
        tracked = self.spread and self.spread.tracking
        if tracked and school == HUASHAN and self.ready(role, BREAK_CONTROL[school]):
            # 弹剑啸歌's 13101 gives the caster 1018 for ten seconds.
            if p.props['attr']['HP'] < .9 * p.props['attr']['HP_MAX']:
                return BREAK_CONTROL[school], p.raw.entity.id
        if school == SCHOOL:
            low = min(group, key=lambda r: r.peer.props['attr']['HP'] / r.peer.props['attr']['HP_MAX'])
            attrs = low.peer.props['attr']
            stacks = effects.get('3168196', {}).get('charge_level', 0)
            boost = (boss and p.props['combat']['in_battle']
                     and stacks < len(self.tw.get('buffs', '3168196_1')['buff_level_coefficient']))
            # Elite waves on Fenglei Island hit several players per cue.
            # Refresh the party's 20 s HoT and heal the group before
            # spending the remaining mana on a single-target top-up.
            wave = role.scene == 2126 and not boss and len(group) == 3
            # Before the ice-prison phase, 190403 hits the whole party.
            # Save 325 for the 30063 warning as the boss approaches half HP.
            ice = mob.number == 22125 and mob.hp <= .55 * mob.data['attr']['HP_MAX']
            if (tracked and low is not role and attrs['HP'] < .8 * attrs['HP_MAX']
                    and self.ready(role, 327) and reachable(p.raw.xyz, low.peer.raw.xyz, self.skill(327))):
                return 327, low.peer.raw.entity.id
            if ((wave or self.spread) and not ice and attrs['HP'] < .78 * attrs['HP_MAX']
                    and self.ready(role, CLEANSE)):
                return CLEANSE, p.raw.entity.id
            if wave and self.ready(role, RENEW):
                return self.skill(RENEW)['skill_change_on_start'][1], p.raw.entity.id
            if wave and self.ready(role, 314):
                return 314, p.raw.entity.id
            if attrs['HP'] < .85 * attrs['HP_MAX'] and self.ready(role, HEAL):
                return HEAL, low.peer.raw.entity.id
            if boss and self.ready(role, RENEW):
                mode, variant = self.skill(RENEW)['skill_change_on_start']
                assert mode == 3
                return variant, p.raw.entity.id
            if tracked:
                # A healer already earns threat for each ally restored.
                # Let the damage dealers hold the boss instead of adding
                # an offensive rotation and a second area of effect.
                return None
            if boost and self.ready(role, HEAL):
                return HEAL, p.raw.entity.id
            if self.ready(role, 314):
                return 314, p.raw.entity.id
        rotation = ROTATION[school]
        if crowd and school == HUASHAN:
            rotation = (123, 136, 115, 119, 116, 130, 133, 101)
        for sid in rotation:
            if sid in (321, 322, 421) and math.dist(p.raw.xyz, mob.xyz) > 4:
                continue
            if not self.ready(role, sid) or not reachable(p.raw.xyz, mob.xyz, self.skill(sid)):
                continue
            if sid == BASIC and '3003' in effects:
                sid = self.tw.get('buffs', '3003_1')['skill_replace'][1]
            return sid, mob.wire

    def targets(self, role, mob, skill, point, eid, yaw, group):
        p = role.peer
        if skill.get('type') in (4, 6, 7):
            if skill.get('main_skill') == RENEW:
                return [r.peer.raw.entity.id for r in group if inside(p.raw.xyz, yaw, point, r.peer.raw.xyz)]
            return [eid]
        if point.get('attack_range') == 1:
            return [eid] if reachable(p.raw.xyz, mob.xyz, skill) else []
        origin = mob.xyz if point.get('center_type') == 2 else p.raw.xyz
        found = [e.wire for e in p.entries.values() if e.kind == 'Monster' and e.hp
                 and self.tw.get('monsters', e.number).get('is_able_choosed', 1)
                 and inside(origin, yaw, point, e.xyz)]
        found.sort(key=lambda w: w != eid)
        return found[:point.get('target_num')]

    async def cast(self, role, mob, group, sid, eid):
        """Yield absolute game times. Re-read live targets at every hit, even
        within one combo: another socket or a field may have killed the anchor.
        """
        p = role.peer
        opener = sid
        main = self.skill(sid).get('main_skill') or sid
        attack = eid == mob.wire
        while True:
            skill = self.skill(sid)
            start = self.clock.elapsed
            xyz = list(p.raw.xyz)
            yaw = math.atan2(mob.xyz[0] - xyz[0], mob.xyz[2] - xyz[2])
            await p.pose(xyz, yaw, moving=False)
            role.tid += 1
            await p.call('combat_skill_begin', [yaw, xyz, b'', 0, eid, b'', 0, 1, sid, role.tid, [], b'', []])
            await p.barrier()
            ok = p.take('rpc_combat_skill_begin_succ')
            if not ok:
                role.fail((sid, role.where(), p.inbox[-3:], role.last_rejections()))
            role.assertEqual(ok[-1][0]['skill_tid'], role.tid)
            role.skills_used[sid] += 1
            # StateSkill.leave:197–210 clears the common timer on a normal
            # exit. Control may have already ended the cast before our
            # SkillEnd arrives. Respect the whole published interval even
            # then, including before cleanse; combos keep the same owner.
            if not self.skill(main).get('auto_attack') and not skill.get('ignore_gcd'):
                role.cd['common'] = (start + skill.get('common_cd', 0)
                                     + self.tw.get('operation_config', 1)['skill_common_cd_time'] + .001)
            source = skill.get('skill_id') or sid
            clip = dungeon_cues.timeline(source, role.model_id)
            seq = 0
            # ComboTick schedules 梦动千湖 from the skill table. The
            # animation alone has no hit cues and no end marker.
            events = list(clip['events'])
            for at, number in zip(skill.get('magic_start_times', ()), skill.get('magic_ids', ())):
                events.append((at, dungeon_cues.MAGIC, str(number)))
            for at, kind, key in sorted(events):
                if (yield start + at):
                    break
                if role.controlled() or attack and (not mob.hp or mob.guid not in p.entries):
                    break
                if kind == dungeon_cues.HIT:
                    point = self.tw.get('hit_points', f'{source}_1_{key}')
                    ids = self.targets(role, mob, skill, point, eid, yaw, group)
                    if not ids:
                        continue
                    if point.get('center_type') == 2 and attack and not reachable(xyz, mob.xyz, skill):
                        continue
                    await p.call('combat_hit', role.tid + 1, [sid, int(key), xyz, yaw, [[w] for w in ids], eid],
                                 dict(client_hit_ts=0, discard_entities_data=[]))
                    if attack and len(ids) > 1:
                        self.stats['area_hits'] += 1
                elif kind == dungeon_cues.MAGIC:
                    seq += 1
                    if attack and not reachable(xyz, mob.xyz, skill):
                        continue
                    await p.call('combat_magic_field', [b'', int(key), 1, b'', b'', b'', b'', b'', eid, b'',
                                                        f'create_{seq}'.encode(), yaw, xyz, sid, b''])
                await p.barrier()
                if kind == dungeon_cues.HIT and sid == HEAL and eid != p.raw.entity.id:
                    self.stats['ally_heals'] += 1
                if skill.get('main_skill') == RENEW:
                    for ally in group[1:]:
                        await ally.peer.barrier()
                        buffs = ally.peer.props['buffs_data']['oc_buffs']
                        role.assertIn('3019', buffs)
                        role.assertIn('3036', buffs)
                        self.stats['ally_renewals'] += 1
            else:
                # Respect the animation's minimum, or its combo transition
                # window for 133/134. Other skills finish their full clip.
                duration = (skill.get('skill_time') if skill.get('magic_start_times') else
                            clip.get('min_duration') or (skill['common_cd'] if skill.get('combo') else clip['end']))
                if (yield start + duration):
                    break
                follow = skill.get('combo')
                if (follow and not role.controlled() and mob.hp and mob.guid in p.entries
                        and reachable(p.raw.xyz, mob.xyz, self.skill(follow))):
                    sid = follow
                    continue
            break
        await p.call('rpc_combat_skill_end', [opener, 0, role.tid + 1])
        await p.keyword('combat_skill_start_cd', skill_id=[opener])
        await p.barrier()
        role.cd[main] = self.clock.elapsed + self.skill(main)['cd']

    def circles(self, lead):
        # net/entities/magic_field:27–48. Track every live stationary
        # pulse, including overlapping 10172 landings and 10185/10299.
        for e in lead.peer.entries.values():
            # tag_consts:16,20,24. Only TAG_MONSTER is hostile. In
            # particular the caster's own 323001 covers the melee ring.
            if e.kind != 'MagicFieldEntity' or e.data.get('owner_tag') != 4:
                continue
            row = self.tw.get('magic_fields', f"{e.number}_{e.data['level']}")
            radius = row.get('radius')
            if (row.get('movement') == 1 and radius and radius < 15 and row.get('use_skill_num_per')
                    and row.get('interval', 0) < row.get('lifetime', 0)):
                yield e.xyz, radius + lead.model['cap_box'][0] + .2

    def safe_position(self, lead, mob):
        fields = list(self.circles(lead))
        origin = lead.peer.raw.xyz

        def clear(pos):
            return all(math.dist(pos[::2], center[::2]) > margin for center, margin in fields)

        reach = self.skill(101)['attack_distance_horizontal']
        if not fields or clear(origin) and math.dist(origin, mob.xyz) <= reach:
            return None
        # Try the nearest legal melee angle first, then the ranged ring.
        # A puddle covering the approach must not send us straight back in.
        x, y, z = mob.xyz
        for radius in (reach - .1, self.skill(119)['attack_distance_horizontal'] - .1,
                       self.skill(BASIC)['attack_distance_horizontal'] - .1):
            options = [(x + radius*math.sin(i*math.pi/24), y, z + radius*math.cos(i*math.pi/24))
                       for i in range(48)]
            dest = min(filter(clear, options), key=lambda pos: math.dist(pos, origin), default=None)
            if dest is not None:
                return dest if not clear(origin) or radius < reach else None

    async def escape(self, lead, mob):
        if dest := self.safe_position(lead, mob):
            if await lead.walk(dest):
                lead.dodges += 1
                lead.note('left field', mob.number, lead.dodges)
            return True
        return False

    async def regroup(self):
        if self.spread:
            await self.spread.move([self.leader.peer.raw.xyz] * len(self.leader.party))
            if any(math.dist(r.peer.raw.xyz, self.leader.peer.raw.xyz) > .01 for r in self.leader.party):
                await self.leader.step(.25)
                return
            self.spread = None

    async def rescue(self, group):
        # 310 targets a downed teammate; 326 is only the living variant.
        # A real rescue cannot turn a run with an avatar death green.
        for role in group[1:]:
            if role.peer.props['attr']['HP']:
                continue
            healer = role.healer
            if (not healer.controlled() and self.ready(healer, RENEW)
                    and reachable(healer.peer.raw.xyz, role.peer.raw.xyz, self.skill(RENEW))):
                await healer.cast(RENEW, [role.peer.raw.entity.id])
                await role.peer.barrier()
                healer.assertGreater(role.peer.props['attr']['HP'], 0)
            healer.fail(f'avatar died {role.where()}')

    async def fight(self, lead, enemies):
        group = lead.formation()
        await self.rescue(group)
        p = lead.peer
        # buffs.add_relate_monster names the ice prison / web. The other
        # players can break the real linked body while its victim is held.
        linked = {link[0] for r in group
                  for fx in r.peer.props.get('buffs_data', {}).get('oc_buffs', {}).values()
                  if (link := self.tw.get('buffs', f"{fx['No']}_{fx['level']}").get('add_relate_monster'))}
        prisons = [e for e in p.entries.values() if e.kind == 'Monster' and e.hp and e.number in linked]
        pack = self.spread and self.spread.mob.number not in RaidFormation.BLAST
        if self.spread and (not self.spread.mob.hp or self.spread.mob.guid not in p.entries):
            await self.regroup()
            return
        mob = (self.spread.mob if pack and not prisons else
               min(prisons or enemies, key=lambda m: math.dist(m.xyz, p.raw.xyz)))
        boss = self.tw.get('monsters', mob.number).get('base_type') == 'BOSS'
        if boss and not lead.aggro() and await lead.portal(mob):
            return
        raid = mob.number in RaidFormation.BLAST and lead.scene == 2126
        if raid and math.dist(p.raw.xyz, mob.xyz) <= self.skill(BASIC)['attack_distance_horizontal']:
            self.spread = self.spread or RaidFormation(self, mob)
        if (not self.spread and not boss and not prisons and lead.scene == 2126 and len(group) == 3
                and reachable(p.raw.xyz, mob.xyz, self.skill(101))):
            self.spread = RaidFormation(self, mob)
        mobile = not any(r.prohibited('fb_move') for r in group)
        if self.spread and mobile:
            if dest := self.spread.destinations():
                await self.spread.move(dest)
                return
        elif boss and not raid and not lead.controlled() and mobile:
            if await self.escape(lead, mob) or await lead.evade(mob):
                return
        if not mob.hp or mob.guid not in p.entries:
            return
        if lead.stamped != mob.wire:
            lead.note('target', mob.number, mob.hp, 'casts', [r.tid for r in group])
            for role in group:
                await role.peer.call('combat_change_target', mob.wire)
                await role.peer.barrier()
                role.assertEqual(role.peer.props['combat']['target_id'], mob.wire)
                role.stamped = mob.wire
        for role in group:
            await role.sustain()
        reach = self.skill(101)['attack_distance_horizontal']
        if raid or self.spread or boss and any(self.circles(lead)):
            reach = self.skill(BASIC)['attack_distance_horizontal']
        span = math.dist(mob.xyz, p.raw.xyz)
        if not self.spread and (span > reach or abs(mob.xyz[1] - p.raw.xyz[1]) > 1.7):
            # Keep a nonzero forward vector for face=1. At the monster's
            # exact centre wire rounding can turn a rectangle backwards.
            dest = lead.stand_off(p.raw.xyz, mob.xyz, reach - .1 if boss else reach / 2)
            if span > 17:
                await lead.navigate(dest)
            else:
                await lead.walk(dest)
            return
        if sum(mob.wire in {e.wire for e in r.aggro()} for r in group) > 1:
            self.stats['shared_aggro'] += 1
        pending = []
        for role in group:
            target = role.peer.entries.get(mob.guid)
            if not target or not target.hp:
                continue
            choice = self.choose(role, target, group, len(enemies) > 1, boss)
            if choice:
                action = self.cast(role, target, group, *choice)
                pending.append((await anext(action), action, role))
        if not pending:
            await lead.step(.25)
            return
        # Merge three concurrent animation tracks on one clock. Fence each
        # TCP cue before any other client can select a now-dead target.
        while pending:
            pending.sort(key=lambda action: action[0])
            at, action, role = pending[0]
            if at > self.clock.elapsed:
                await lead.step(min(.3, at - self.clock.elapsed))
                dest = None
                jump = None
                if (boss and mob.hp and mob.guid in p.entries and not lead.controlled()
                        and not any(r.prohibited('fb_move') for r in group)):
                    dest = self.spread.destinations(urgent=True) if self.spread else self.safe_position(lead, mob)
                    if self.spread:
                        jump = self.spread.ground_impact()
                if dest or jump:
                    for _, active, _ in pending:
                        try:
                            await active.asend(True)
                        except StopAsyncIteration:
                            pass
                    if jump:
                        await self.spread.jump(jump)
                    elif self.spread:
                        await self.spread.move(dest)
                    else:
                        await self.escape(lead, mob)
                    break
                if at > self.clock.elapsed:
                    continue
            pending.pop(0)
            due = await anext(action, None)
            if due is not None:
                pending.append((due, action, role))
            elif (self.spread and self.spread.tracking and role is not lead
                  and any(owner is lead for _, _, owner in pending)):
                # The healer can channel for several seconds. Other clients
                # keep attacking on their own animation/cooldown clocks.
                target = role.peer.entries.get(mob.guid)
                if target and target.hp and mob.hp and not role.controlled():
                    choice = self.choose(role, target, group, False, boss)
                    if choice:
                        follow = self.cast(role, target, group, *choice)
                        pending.append((await anext(follow), follow, role))
        await lead.step(.1)
        await self.rescue(group)
        if self.spread and (not self.spread.mob.hp or self.spread.mob.guid not in p.entries):
            await self.regroup()
        if self.leader.audit.rejections:
            lead.fail((lead.where(), self.leader.audit.rejections, lead.last_rejections()))
        if lead.debug_battle or lead.tid % 50 == 0:
            lead.note('combat', mob.number, mob.hp, [r.peer.props['attr']['HP'] for r in group], lead.tid)


class RaidFormation:
    """Keep marked players apart without leaving Yunmeng's healing range.

    10179 -> 10180 -> 10181 and 10148 -> 10149..10151 -> 10152 land
    one blast per victim. 10191 follows its victim. ServerSkill supplies
    the position and facing of 190203/190210 before the rectangular hit.
    """
    BLAST = {22123: 10181, 22124: 10152, 22125: 10165, 22126: 10191}

    def __init__(self, battle, mob):
        self.battle, self.mob = battle, mob
        self.lead = battle.leader
        self.group = self.lead.party
        self.margin = max(r.model['cap_box'][0] for r in self.group) + .2
        self.heal = battle.skill(HEAL)['attack_distance_horizontal'] - .1
        self.melee = battle.skill(101)['attack_distance_horizontal'] - .1
        self.ranged = battle.skill(BASIC)['attack_distance_horizontal'] - .1
        if mob.number in self.BLAST:
            self.spacing = self.lead.tw.get('magic_fields', f'{self.BLAST[mob.number]}_1')['radius'] + self.margin
        self.bait = None
        self.angle = None
        self.beam = None
        self.web_cast = None
        self.tracking = False

    def ground_impact(self):
        """Use only the announced cast, TW jump hint and real animation cue."""
        if not self.tracking:
            return
        for when, who, args in reversed(self.lead.peer.hostile_casts[-8:]):
            if who != self.mob.wire:
                continue
            sid, variant = args[1], args[5]
            tip = self.lead.tw.rows['boss_skill_tips_info'].get(sid, {})
            if '跳起躲避' not in tip.get('solution_hint', ''):
                return
            clip = dungeon_cues.monster_clip(self.lead.tw, self.mob.number, sid, variant=variant)
            for at, kind, key in clip['events'] if clip else ():
                if kind != dungeon_cues.HIT:
                    continue
                point = self.lead.tw.get('hit_points', f'{sid}_1_{key}')
                left = when + at - self.lead.clock.elapsed
                if point.get('type_floor') == 1 and .3 <= left <= .8:
                    return left
            return

    async def jump(self, left):
        # Same recorded arc as DungeonPlayer.jump. Advance one shared
        # clock for the three independent, stamina-paying clients.
        trace = json.loads((Path(__file__).parents[1] / 'fixtures/standing_jumps.json').read_text())[0]
        ground = trace['ground']['position']
        origins = [(r.peer, r.peer.raw.xyz) for r in self.group]
        peak = max((f for f in trace['timeline'] if 'position' in f), key=lambda f: f['position'][1])
        await self.lead.step(left - peak['ms'] / 1000)
        start = self.lead.clock.elapsed
        for frame in trace['timeline']:
            self.lead.clock.elapsed = start + frame['ms'] / 1000
            for p, origin in origins:
                if 'position' in frame:
                    await p.pose([a + b - c for a, b, c in zip(origin, frame['position'], ground)], p.raw.yaw)
                elif frame['rpc'] == 'rpc_jump_state_change':
                    await p.call(frame['rpc'], frame['code'], list(origin), origin[1])
                else:
                    await p.call(frame['rpc'], frame['code'])
            for p, _ in origins:
                await p.barrier()
            await self.lead.step()
        self.lead.note('jump over ground hit', self.mob.number)

    def web_route(self, origin, safe):
        """Keep 10183 -> 10184 -> 10185 on the perimeter, in one place.

        In the observed 190203 / 190204 / 190210 sequence the party can
        gather outside the first beam, then run inward when the webs land.
        Seven evenly spaced approaches keep the return path away from
        earlier 5 m webs. Use only the visible boss, casts and ground actors.
        """
        casts = [args for _, who, args in self.lead.peer.hostile_casts[-8:] if who == self.mob.wire]
        if not casts:
            return
        x, y, z = self.mob.xyz

        def polar(angle, radius):
            return x + radius * math.sin(angle), y, z + radius * math.cos(angle)

        current = casts[-1]
        seq, sid, yaw = current[:3]
        webs = {e.wire for e in self.lead.peer.entries.values() if e.kind == 'MagicFieldEntity'
                and e.number == 10185 and e.data.get('owner_id') == self.mob.wire}
        # A phase change can put 190204 first, without a 190203 warning.
        # Never start another gather after the projectiles have landed.
        prepare = sid == 190203 and self.beam != seq
        if prepare:
            self.beam, self.bait = seq, None
        if sid == 190204 and self.web_cast != seq:
            self.web_cast = seq
            prepare = self.bait is None
        if prepare:
            choices = [(i * math.tau / 7, polar(i * math.tau / 7, self.ranged)) for i in range(7)]
            open_lanes = [(angle, pt) for angle, pt in choices if safe(pt)]
            if open_lanes:
                self.angle, self.bait = min(open_lanes, key=lambda opt: max(math.dist(a, opt[1]) for a in origin))
                self.known = webs
                self.lead.note('gather for webs')
        if self.bait and sid in (190203, 190204) and not webs - self.known and safe(self.bait):
            return [self.bait] * 3
        self.bait = None
        if self.angle is None:
            return
        if sid == 190210:
            self.angle = yaw
        # Two flanks beyond the 7 m beam and one melee attacker behind
        # the boss. Keep all three inside the clear inner ring and more
        # than 10181.radius + collision radius apart for the next blast.
        point = self.lead.tw.get('hit_points', '190210_1_19021001')
        side = point['width'] / 2 + self.margin + .05
        radius = self.ranged - self.lead.tw.get('magic_fields', '10185_1')['radius'] - self.margin - .05
        delta = math.asin(side / radius)
        route = [polar(self.angle + delta, radius), polar(self.angle + math.pi, self.melee),
                 polar(self.angle - delta, radius)]
        # The carriers track each player until impact. A web laid short of
        # the perimeter can cover the nominal inner ring for another minute.
        # Hold this formation through the short 190208/190209 pulses. A
        # second dash to the rim would cross webs and interrupt the healer.
        fields = list(self.battle.circles(self.lead))
        if all(math.dist(pt[::2], center[::2]) > gap for pt in route for center, gap in fields):
            return route

    def warnings(self):
        circles = list(self.battle.circles(self.lead))
        lines = []
        now = self.lead.clock.elapsed
        for when, who, args in reversed(self.lead.peer.hostile_casts[-8:]):
            if who != self.mob.wire:
                continue
            _, sid, yaw, _, _, variant, pos = args[:7]
            clip = dungeon_cues.monster_clip(self.lead.tw, self.mob.number, sid, variant=variant)
            for at, kind, key in clip['events'] if clip else ():
                if kind != dungeon_cues.HIT or when + at <= now or at < 1:
                    continue
                point = self.lead.tw.rows['hit_points'].get(f"{sid}_1_{key.partition(':')[0]}", {})
                if point.get('center_type') != 1:
                    continue
                if point.get('area_type') == 3 and point.get('width'):
                    offset = point.get('offset', (0,))[-1]
                    anchor = pos[0] + offset * math.sin(yaw), pos[1], pos[2] + offset * math.cos(yaw)
                    lines.append((anchor, yaw, point['width'] / 2 + self.margin, point['length']))
                elif point.get('area_type') == 2 and 0 < point.get('radius', 0) < self.ranged:
                    circles.append((pos, point['radius'] + self.margin))
        for e in self.lead.peer.entries.values():
            if e.kind != 'MagicFieldEntity' or e.data.get('owner_id') != self.mob.wire:
                continue
            row = self.lead.tw.get('magic_fields', f"{e.number}_{e.data['level']}")
            if (row.get('movement') == 2 and row.get('radius') and row.get('use_skill_num_per')
                    and row.get('interval', row['lifetime']) < row['lifetime']):
                self.tracking = True
            if e.data['create_time'] + row.get('delay_settlement', 0) <= self.lead.clock.time():
                continue
            if row.get('width') and row.get('length'):
                lines.append((e.xyz, e.yaw, row['width'] / 2 + self.margin, row['length']))
            elif row.get('movement') == 1 and 0 < row.get('radius', 0) < self.ranged:
                circles.append((e.xyz, row['radius'] + self.margin))
        return circles, lines

    def destinations(self, *, urgent=False):
        origin = [role.peer.raw.xyz for role in self.group]
        if self.mob.number not in self.BLAST:
            # 102601/102801 strike 4 m wide rectangles, 102701 a 2 m
            # strip. Face the same target from three sides instead of
            # lining all three characters up with the current hate target.
            if all(math.dist(a, b) > self.melee for i, a in enumerate(origin) for b in origin[:i]):
                if all(reachable(pos, self.mob.xyz, self.battle.skill(101)) for pos in origin):
                    return
            x, y, z = self.mob.xyz
            angle = math.atan2(origin[0][0] - x, origin[0][2] - z)
            radius = self.melee - self.margin
            return [(x + radius * math.sin(a), y, z + radius * math.cos(a))
                    for a in (angle, angle + math.tau/3, angle - math.tau/3)]
        circles, lines = self.warnings()

        def safe(pos):
            if any(math.dist(pos[::2], center[::2]) <= width for center, width in circles):
                return False
            for center, yaw, width, length in lines:
                dx, dz = pos[0] - center[0], pos[2] - center[2]
                if (-self.margin <= dx * math.sin(yaw) + dz * math.cos(yaw) <= length
                        and abs(dx * math.cos(yaw) - dz * math.sin(yaw)) <= width):
                    return False
            return True

        hazard = [not safe(pos) for pos in origin]
        distance = [math.dist(pos, self.mob.xyz) for pos in origin]
        if self.mob.number == 22123 and self.mob.hp < .8 * self.mob.data['attr']['HP_MAX']:
            if route := self.web_route(origin, safe):
                if any(math.dist(a, b) > .05 for a, b in zip(origin, route)):
                    return route
                return
        if not any(hazard):
            if urgent:
                return
            apart = all(math.dist(a, b) > self.spacing for i, a in enumerate(origin) for b in origin[:i])
            if apart and max(distance) <= self.ranged and distance[1] <= self.melee + .1:
                return
        x, y, z = self.mob.xyz
        # Prefer the melee ring for Huashan. If the boss is surrounded by
        # webs, use ranged skills from a clear angle until they disperse.
        points = [(x + r * math.sin(i * math.pi / 24), y, z + r * math.cos(i * math.pi / 24))
                  for r in (self.melee, self.ranged - 1, self.ranged) for i in range(48)]
        options = list(filter(safe, points))
        if not options:
            return
        chosen = {}
        for i in (1, 0, 2):
            def rank(pos):
                gaps = [math.dist(pos, other) for other in chosen.values()]
                near = min(gaps, default=math.inf)
                far = max(gaps, default=0)
                front = math.dist(pos, self.mob.xyz) <= self.melee + .1
                return (far > self.heal, max(0, self.spacing - near), front != (i == 1),
                        math.dist(origin[i], pos))
            chosen[i] = min(options, key=rank)
        dest = [chosen[i] for i in range(3)]
        if any(math.dist(a, b) > .05 for a, b in zip(origin, dest)):
            return dest

    async def move(self, dest):
        origins = [r.peer.raw.xyz for r in self.group]
        longest = max(math.dist(a, b) for a, b in zip(origins, dest))
        lengths = [math.dist(start, end) for start, end in zip(origins, dest)]
        covered = 0.
        while covered < longest:
            if any(r.prohibited('fb_move') for r in self.group):
                return
            for role in self.group:
                attr = role.peer.props['attr']
                role.assertGreater(attr['HP'], 0, role.where())
                if attr['HP'] < .7 * attr['HP_MAX'] and self.lead.clock.elapsed >= role.cd.get(POTION, 0):
                    await role.use(POTION)
            effects = (fx for r in self.group for fx in r.peer.props['buffs_data']['oc_buffs'].values())
            slow = min((self.lead.tw.get('buffs', f"{fx['No']}_{fx['level']}").get('SPD_SLOW_RATE', 0)
                        for fx in effects), default=0)
            if slow <= -1:
                return
            # Shorter routes finish first. Do not slow a nearby player
            # inside a damaging circle to match the longest route.
            stride = min(1.2, longest - covered)
            self.lead.clock.elapsed += stride / self.lead.run_speed / (1 + min(0, slow))
            covered += stride
            for r, start, end, length in zip(self.group, origins, dest, lengths):
                if length > covered - stride:
                    await r.peer.pose(tuple(a + (b-a)*min(1, covered/length) for a, b in zip(start, end)))
            for r in self.group:
                await r.peer.barrier()
            await self.lead.step()
        self.lead.dodges += 1
        self.lead.note('spread', self.mob.number, [round(math.dist(pos, self.mob.xyz), 1) for pos in dest])
