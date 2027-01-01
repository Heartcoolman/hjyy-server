"""TW 63.1.1.79, server-only draft. Only catalog effects and formula inputs."""
import math
import unittest

from hjyy.services import battle_effects as buffs, battle_fields as fields, battle_math as math_rules
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from tests.unit import test_magic_fields_p2a as fixture


class Fields(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.roster()

    def roster(self):
        self.world = fixture._World(self.tw)
        self.caster, self.ally = self.world.add(fixture._character(self.tw),
                                                 fixture._character(self.tw, guid=2))
        self.ally.state['attr']['HP'] = 1

    def cast(self, number, branch=-1):
        cast = fixture._cast(self.tw, number, target=self.ally.actor.entity.wire_id)
        cast.zongpai_no = branch
        self.caster.combat.cast = cast
        return cast

    def create(self, number):
        cast = self.caster.combat.cast
        data = fixture._field_request(number, cast.target, cast.row['id'])
        return fields.create(self.world, self.caster, data, 1000.)

    def test_only_original_cue_on_the_authorized_branch_can_replace(self):
        for (cue, branch), link in self.tw.rows['zongpai_replace_mf'].items():
            replacement = link['replace']
            row = self.tw.get('magic_fields', f'{replacement}_1')
            skill = row['use_skill_num']
            for selected in (-1, branch):
                self.cast(skill, selected)
                self.assertEqual(self.create(replacement), 'unavailable_magic_replacement')
            self.cast(skill)
            self.assertIsNone(self.create(cue))
            self.assertFalse(self.caster.combat.fields)
            self.assertEqual(self.create(cue), 'duplicate_magic_field')
            self.cast(325, branch)
            self.assertEqual(self.create(cue), 'unmatched_magic_field')
        self.cast(324, 1)
        self.assertIsNone(self.create(324001))
        self.assertFalse(self.caster.combat.fields)
        self.cast(324, 2)
        self.assertIsNone(self.create(b'324001_1'))
        zone, = self.caster.combat.fields
        self.assertEqual(zone.row['no'], 324002)
        self.assertEqual(self.create(324001), 'duplicate_magic_field')

    def test_authored_high_multipliers_reach_the_formula_and_cannot_be_forged(self):
        actor = fixture._character(self.tw, school=7).actor
        attacker = math_rules.player_attrs(actor)
        target = fixture._monster(self.tw).body.attrs
        for number, ratio in ((723001, 1.5), (734001, 1.7)):
            row = self.tw.get('magic_fields', f'{number}_1')
            cast = self.cast(row['use_skill_num'])
            sub, point = fields._resolve_cast(self.tw, self.caster, cast, row)
            self.assertEqual(point['damage_pct'], ratio)

            def hit(data):
                return math_rules.calculate(self.tw, 'player', attacker, target, sub.row, sub.growth,
                                            data, random_float=lambda: .5).amount

            self.assertGreater(hit(point), hit(dict(point, damage_pct=1.)))
            for change in (dict(damage_pct=ratio + .1), dict(field=dict(row)),
                           dict(sid=cast.row['sid']), dict(skill_id=cast.row['school'])):
                with self.assertRaises(TableError):
                    hit(dict(point, **change))
            for bad in (0, -1, True, None, math.inf, math.nan):
                self.assertIsNone(fields._resolve_cast(
                    self.tw, self.caster, cast, dict(row, use_skill_num_per=bad)))

    async def test_last_heal_and_buff_wait_for_the_busy_recipient_only(self):
        self.cast(324, 2)
        self.assertIsNone(self.create(324001))
        heal, = self.caster.combat.fields
        row = self.tw.get('magic_fields', '20003_1')
        shield = fields.Field(self.cast(3201), row, self.caster.actor.body.position, 1000.,
                              fields._build_timers(row))
        self.caster.combat.fields.append(shield)
        number = row['buffs'][0]['no']
        async with self.caster.lock:
            async with self.ally.lock:
                for now in (1000., 1000.01):
                    await fields.tick(self.world, self.caster, now)
                self.assertEqual(self.ally.state['attr']['HP'], 1)
                self.assertNotIn(number, self.ally.combat.effects)
                self.assertEqual([len(f.pending) for f in (heal, shield)], [1, 1])
                self.assertIn(number, self.caster.combat.effects)
            await fields.tick(self.world, self.caster, 1000.02)
            self.assertEqual(self.ally.state['attr']['HP'], 1)
        await fields.dispatch_pending(self.world, self.caster, 1000.02)
        hp = self.ally.state['attr']['HP']
        self.assertGreater(hp, 1)
        self.assertIn(number, self.ally.combat.effects)
        self.assertEqual(heal.receipts[1][1], {self.ally.actor.entity.wire_id,
                                               self.caster.actor.entity.wire_id})
        async with self.caster.lock:
            await fields.tick(self.world, self.caster, 1000.03)
        await fields.dispatch_pending(self.world, self.caster, 1000.03)
        self.assertEqual(self.ally.state['attr']['HP'], hp)
        self.assertFalse(heal.pending or shield.pending)
        self.assertNotIn(heal, self.caster.combat.fields)

    async def test_busy_target_cannot_receive_a_stale_pulse(self):
        for change in ('expired', 'dead', 'epoch', 'scene', 'left'):
            with self.subTest(change=change):
                self.roster()
                self.cast(324, 2)
                self.assertIsNone(self.create(324001))
                zone, = self.caster.combat.fields
                async with self.caster.lock, self.ally.lock:
                    await fields.tick(self.world, self.caster, 1000.)
                self.assertEqual(len(zone.pending), 1)
                if change == 'dead':
                    self.ally.combat.dead = True
                elif change == 'epoch':
                    self.ally.view.epoch += 1
                elif change == 'scene':
                    self.ally.actor.body.spaceno = 7
                elif change == 'left':
                    del self.world.players[self.ally.guid]
                delay = zone.row['lifetime'] if change == 'expired' else .1
                async with self.caster.lock:
                    await fields.tick(self.world, self.caster, 1000. + delay)
                await fields.dispatch_pending(self.world, self.caster, 1000. + delay)
                self.assertFalse(self.caster.combat.fields)
                self.assertEqual(self.ally.state['attr']['HP'], 1)

    async def test_record_hp_expiry_uses_the_latest_application_and_never_lowers_hp(self):
        player = self.ally
        state, maximum = player.combat, player.state['attr']['HP_MAX']
        for no in (80001, 7828):
            row = self.tw.get('buffs', f'{no}_1')
            self.assertTrue(row['record_hp'])
            for current in (1, maximum):
                for start, hp in ((1000., maximum), (1001., maximum // 2)):
                    player.state['attr']['HP'] = hp
                    effects = state.effects.copy()
                    buffs.apply(effects, self.tw, no, start, player.actor.body.spaceno)
                    await state.commit(self.world, player, effects=effects, now=start, realtime=True)
                player.state['attr']['HP'] = current
                due = start + row['rm_param']
                await state.restore_life(self.world, player, due - .01)
                self.assertEqual(player.state['attr']['HP'], current)
                await state.restore_life(self.world, player, due)
                self.assertEqual(player.state['attr']['HP'], max(hp, current))
                self.assertNotIn(no, state.effects)
                self.assertFalse(state.recorded_life)
