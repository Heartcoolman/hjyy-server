"""TW 63.1.1.79. Pulse receipts, damage_all tiers and shield-only bonuses."""
import unittest

from hjyy.services import battle_effects as buffs, battle_fields as fields, battle_hits as hits
from hjyy.services.tw_data import TwData
from tests.unit import test_p12_combat_dungeon as harness


def setUpModule():
    harness.setUpModule()


class Shields(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.rows = cls.tw.rows

    def test_every_damage_all_shield_tier_from_its_own_skill_growth(self):
        rows = self.rows['buffs']
        self.assertEqual(len(rows), 22273)
        expected = {key for key, row in rows.items() if row.get('shield_type_param5')}
        seen, skills = set(), set()
        damage = self.tw.get('avatar_attrs', '3_19_0')['HP_MAX']
        for point in self.rows['hit_points'].values():
            for spec in point.get('buffs', ()):
                if not spec.get('damage_all'):
                    continue
                no = spec['no']
                if rows[f'{no}_1'].get('shield_type') != 5:
                    continue
                skills.add(point['skill_id'])
                self.assertEqual((spec['level'], spec['target'], spec['percent']), (0, 1, 10000))
                for sid in expected:
                    row = rows[sid]
                    if row['No'] != no:
                        continue
                    growth = self.tw.get('skill_dmg', f"{point['skill_id']}_{row['level']}")
                    effects, pools = {}, {}
                    hits._apply(self.tw, effects, point, 1, 0, 0, 2127, True)
                    self.assertNotIn(no, effects)
                    hits.damage_shields(self.tw, effects, point, growth, damage, 0, 2127)
                    self.assertEqual(effects[no].row, row)
                    self.assertEqual(effects[no].duration, row['rm_param'])
                    self.assertTrue(buffs.pending_shields(effects, pools, {}))
                    buffs.init_shields(effects, {}, pools, {})
                    amount = damage * row['shield_type_param5']
                    self.assertEqual(pools[no], amount)
                    buffs.absorb_damage(effects, pools, 1, self.tw, 0, 2127)
                    buffs.init_shields(effects, {}, pools, {})
                    self.assertEqual(pools[no], amount - 1)
                    self.assertFalse(buffs.active(effects, row['rm_param'], 2127, battle=True).get(no))
                    seen.add(sid)
        self.assertEqual((len(skills), len(seen)), (10, 22))
        self.assertEqual(seen, expected)

    def test_unbound_or_zero_damage_cannot_mint_shield(self):
        point = self.tw.get('hit_points', '901503_1_90150301')
        growth = self.tw.get('skill_dmg', '901503_11')
        effects = {}
        for cue, tier, total in ((point, growth, 0), (point, growth, -1),
                                 (dict(point), growth, 1), (point, None, 1),
                                 (point, self.tw.get('skill_dmg', '901507_1'), 1)):
            hits.damage_shields(self.tw, effects, cue, tier, total, 0, 2127)
        self.assertFalse(effects)

    def test_medicine_multiplier_stops_at_the_shield_boundary(self):
        from types import SimpleNamespace
        point = self.tw.get('hit_points', '104709_1_10470903')
        shield, = point['buffs']
        medicine, = self.tw.get('magic_fields', '10411_1')['buffs']
        self.assertEqual(shield['duration'], 0)
        attacker, effects = {}, {}
        buffs.apply(attacker, self.tw, medicine['no'], 0, 2127, duration=medicine['duration'], battle=True)
        buffs.apply(effects, self.tw, shield['no'], 0, 2127, battle=True)
        no = shield['no']
        amount = effects[no].row['hp_shield']
        factor = 1 + attacker[medicine['no']].row['AGAINST_SHIELD_DAMAGE_CHANGE']
        body = SimpleNamespace(attrs=dict(HP=amount, HP_MAX=amount), point=SimpleNamespace(scene=2127))
        hit = hits.Hit(int(amount // factor), False, False, False)
        result = hits.monster_impact(self.tw, body, hit, effects, 0, attacker_effects=attacker)
        self.assertEqual(result.changed, 0)
        self.assertEqual(effects[no].shield_remaining, amount % factor)
        result = hits.monster_impact(self.tw, body, hit, effects, 0, attacker_effects=attacker)
        self.assertNotIn(no, effects)
        self.assertEqual(result.changed, hit.amount)
        self.assertEqual(hits.monster_impact(self.tw, body, hit, effects, 0,
                                             attacker_effects=attacker).changed, hit.amount)


class Pulses(harness.Case):
    cast_field = harness.Magic.cast_field

    async def test_status_only_ticks_acknowledge_once_and_do_not_extend(self):
        player, peer, mob, zone, uid = await self.cast_field(3, 323, 323007)
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[harness.pid(player)]], {}]
        no = zone.row['buffs'][0]['no']
        self.assertEqual(zone.timers[0], 0)
        self.assertEqual(len(zone.timers), 30)
        for i, delay in enumerate(zone.timers):
            self.world.now = zone.start + delay
            token = b'hit_%d' % i
            if i % 2:
                async with player.lock:
                    await fields.tick(self.world, player, self.world.now)
            self.assertTrue(await self.rpc(player, 'mf_hit', token, data))
            active = player.combat.effects[no]
            self.assertEqual(active.start, self.world.now)
            self.assertFalse(await self.rpc(player, 'mf_hit', token, data))
            self.assertIs(player.combat.effects[no], active)
            self.assertFalse(zone.receipts)
        self.assertNotIn(zone, player.combat.fields)

    async def test_raw_miss_uses_that_pulses_subscription_and_pose(self):
        p, peer, mob, zone, uid = await self.cast_field(4, 421, 421001)
        self.nearby(p, peer)
        peer.actor.body.position = p.actor.body.position
        remote = harness.TW.get('scene_info', 5)['entrance']
        mob.body.position = remote
        self.world.now = zone.start + zone.timers[0]
        async with p.lock:
            await fields.tick(self.world, p, self.world.now)
        peer.actor.body.position = remote
        mob.body.position = p.actor.body.position
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, [mob.entity.wire_id]))
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, [uid]))
        self.assertTrue(await self.rpc(p, 'mf_hit_none', uid, [harness.pid(peer)]))
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, []))
        self.assertFalse(zone.miss_candidates)

    async def test_borrowed_power_uses_field_damage_or_healing_type(self):
        from hjyy.services.combat import Cast
        for no, skill in ((314001, 314), (325002, 325)):
            row = harness.TW.get('magic_fields', f'{no}_1')
            p = await self.make(skill, 3)
            cast = Cast(harness.TW.get('skill', f'{skill}_1'), harness.TW.get('skill_dmg', f'{skill}_1'),
                        skill, 1, p.view.epoch, b'', self.world.now)
            sub, point = fields._resolve_cast(harness.TW, p, cast, row)
            self.assertEqual(sub.row['type'], row['damage_calc_type'])
            self.assertIs(point['field'], row)

    async def test_mixed_formation_cannot_claim_an_unrelated_status_animation(self):
        player, _, _, zone, uid = await self.cast_field(3, 320, 320001)
        cast = zone.cast
        data = [b'', 323007, 1, b'', b'', b'', b'', b'', cast.target, b'',
                b'create_2', cast.yaw, list(player.actor.body.position), cast.row['id'], b'']
        self.assertEqual(fields.create(self.world, player, data, self.world.now), 'unmatched_magic_field')
        self.assertEqual(set(self.manager.fields.by_owner[harness.pid(player)]), {uid})

    async def test_server_charge_selects_tier_and_combines_real_monster_losses_once(self):
        from hjyy.services.combat import Cast
        tw = harness.TW
        player, peer = await self.roster(school=1)
        inst = self.instance((player, peer), 2040)
        mobs = [self.boss(inst, i) for i in range(2)]
        now, scene = self.world.now, inst.spaceno
        passive = tw.get('passive_skills', '90103_11')
        charge, cooldown = passive['buff_id']
        row = tw.get('skill', '901503_1')
        skills = harness.root(player, 'skills')
        self.assertIsNone(buffs.linked_attack(tw, player.actor, row, {}, skills, now)[0])
        effects = {}
        buffs.apply(effects, tw, charge, now, scene, level=passive['buff_level'])
        special, active = buffs.linked_attack(tw, player.actor, row, effects, skills, now)
        self.assertEqual(special.panel['skill_slot'], 'attack')
        self.assertNotIn(row['id'], skills)
        self.assertEqual(active[row['id']]['_level'], passive['buff_level'])
        self.assertIsNone(buffs.linked_attack(tw, player.actor, tw.get('skill', '901507_1'),
                                              effects, skills, now)[0])
        point = tw.get('hit_points', '901503_1_90150301')
        no = point['buffs'][0]['no']
        growth = tw.get('skill_dmg', f"{row['id']}_{active[row['id']]['_level']}")
        cast = Cast(row, growth, row['id'], 1, player.view.epoch, mobs[0].entity.wire_id, now)
        before = sum(m.body.attrs['HP'] for m in mobs)
        async with player.lock:
            additions = effects.copy()
            hits.cast_suits(self.world, player, None, effects, additions, now, row['id'])
            self.assertNotIn(charge, additions)
            self.assertEqual(additions[cooldown].duration, tw.get('buffs', f'{cooldown}_11')['rm_param'])
            self.assertIsNone(buffs.linked_attack(tw, player.actor, row, additions, skills, now)[0])
            await player.combat.commit(self.world, player, effects=additions, realtime=True, now=now)
            self.assertIsNone(await hits.strike(self.world, player, mobs, cast, point, now))
        actual = before - sum(m.body.attrs['HP'] for m in mobs)
        self.assertGreater(actual, 0)
        self.assertEqual(player.combat.shields[no], actual * tw.get('buffs', f'{no}_11')['shield_type_param5'])
        self.assertIs(player.combat.effects[cooldown], additions[cooldown])


class PhaseWarnings(unittest.TestCase):
    def test_phase_warnings_never_reenter_the_melee_cooldown_loop(self):
        from types import SimpleNamespace
        from hjyy.services import boss_ai
        tw = harness.TW
        boss = tw.get('fuben_rewards', 2126)['boss_no'][-1]
        plan = boss_ai.boss_catalog(tw).plans[boss]
        self.assertEqual(plan['phase_actions'], (190503, 190504))
        state = boss_ai.BossState()
        actor = SimpleNamespace(template=boss, body=SimpleNamespace(boss_state=state))
        elapsed = 0
        for stage in range(1, len(plan['unlock']) + 1):
            state.stage = stage
            issued = []
            for _ in range(30):
                number = boss_ai.choose_skill(tw, actor, elapsed)
                issued.append(number)
                elapsed += tw.get('skill', f'{number}_1')['common_cd']
            for skill in plan['phase_actions']:
                self.assertEqual(issued.count(skill), 1)
        state.reset()
        self.assertEqual(boss_ai.choose_skill(tw, actor, elapsed), plan['phase_actions'][0])
        self.assertEqual(boss_ai._timers(tw.get('magic_fields', '10191_1')), ((3., 6., 9.), 11.5))
        self.assertEqual(boss_ai._timers(tw.get('magic_fields', '10192_1')), ((3.,), 5.))
