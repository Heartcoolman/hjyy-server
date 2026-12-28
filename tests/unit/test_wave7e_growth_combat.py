"""TW 63.1.1.79. Real formulas, no saved characters. server-only draft."""
from collections import Counter
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from hjyy.protocol.entity_id import new_id
from hjyy.services import battle_effects as buffs, battle_hits as hits, battle_math as math
from hjyy.services import b2_xingdang_jail as jobs, equipment, growth, guild_skills, qinggong
from hjyy.services.monsters import MonsterPoint
from hjyy.services.tw_data import TwData
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View
from tests.unit.test_wave6d_growth_stats import DRAFT, NOW, PURE, character
from tests.unit.test_school_mechanics_p2b import _World, _character, _real_monster


def wear(state, tw, *, level=120, stages=None):
    school = state['base']['school']
    pieces = {}
    for slot in range(3, 9):
        no = next(no for no, row in tw.rows['equips'].items()
                  if row.get('suit_id') == 1000 * school + 310 and row.get('subtype') == slot
                  and row['level_require'] == level and row.get('upstep_num'))
        row = tw.get('equips', no)
        item = equipment._entry(row, {k: row.get(k + '_MAX') for k in equipment.ATTRS})
        item['stage'] = stages or row['upstep_num']
        pieces[new_id().hex()] = item
    state[equipment.WORN].update(pieces)
    equipment.validate(state, tw)
    return pieces


class GrowthCombat(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_all_sf_rows_acc_and_school_switch(self):
        tw = self.tw
        keys = {p.upper() for p in jobs.ATTR}
        for key in keys:
            table = tw.rows['identity_attr_' + key.lower() + '_sf']
            self.assertEqual(len(table), 40)
            total = 0
            for lv in range(1, 41):
                total += table[lv][key + '_SF']
                self.assertEqual(table[lv]['ACC'], total)
        for school, old, kind in ((1, 0, 'P'), (4, 0, 'M'), (10, 1, 'P'), (10, 4, 'M')):
            data = character(tw, school=school)
            data['base']['old_school'] = old
            growth.recalculate(data, tw)
            before = data['attr'].copy()
            data['identity'] = dict(attr_cultivate_level=dict.fromkeys(keys, 2))
            inputs = growth.formula_inputs(data, tw, config=PURE)
            expected = {'SF_' + (kind + '_ATK' if key == 'ATK' else key):
                        tw.get('identity_attr_' + key.lower() + '_sf', 2)['ACC'] for key in keys}
            self.assertEqual({k: v for k, v in inputs.items() if k.startswith('SF_')}, expected)
            growth.recalculate(data, tw, config=PURE)
            for key in ('P_ATK_MIN', 'P_ATK_MAX', 'M_ATK_MIN', 'M_ATK_MAX'):
                self.assertAlmostEqual(data['attr'][key] - before[key], expected.get('SF_' + key[:5], 0))
            self.assertGreater(data['attr']['XIUWEI'], before['XIUWEI'])

    def test_face_collection_all_numeric_columns_and_text_only(self):
        data, tw = character(self.tw), self.tw
        before = data['attr'].copy()
        faces = {145: dict(ID=145)}
        data['character'] = dict(faces=faces, equip_faces={})
        growth.recalculate(data, tw)
        self.assertEqual(data['attr'], before)
        total = Counter()
        for no, row in tw.rows['character_face'].items():
            faces[no] = dict(ID=no)
            total.update({'MASK_' + k: v for k, v in row.items() if k.isupper()})
        self.assertEqual(len(total), 16)
        for equipped in ({}, {1: 1}):
            data['character']['equip_faces'] = equipped
            inputs = growth.formula_inputs(data, tw, config=PURE)
            self.assertEqual({k: v for k, v in inputs.items() if k.startswith('MASK_')}, total)
        growth.recalculate(data, tw)
        self.assertGreater(data['attr']['XIUWEI'], before['XIUWEI'])

    def test_hall_state_fixed_sums_and_pure_isolation(self):
        tw, data = self.tw, character(self.tw)
        data['guild'] = {'guild_skill_level': {}}
        baseline = data['attr'].copy()
        base = dict(data['base'], **guild_skills.next_cost(tw, 14, 1))
        (_, no, level), = tw.get('guild_skill_data', 14)['unlock_build_id_level']
        for entry, ok in ((None, False), (dict(state=2), False), (dict(state=1, level=level), False),
                          (dict(state=2, level=level), True), (dict(state=3, level=level), True)):
            hall = {no: {'buildings': {no: entry}}} if entry else None
            code, _ = guild_skills.upgrade_code(tw, data['guild'], base, 14, buildings=hall)
            self.assertEqual(code, 0 if ok else guild_skills.SKILL_LOCKED)
        data['guild']['guild_skill_level'] = dict.fromkeys(range(14, 21), 2)
        guild_skills.derive(data, tw)
        growth.recalculate(data, tw, config=PURE)
        self.assertEqual(data['attr'], baseline)
        growth.recalculate(data, tw, config=DRAFT)
        fixed = guild_skills.fixed_bonuses(data, tw)
        self.assertEqual(len(fixed), 9)
        for key, amount in fixed.items():
            self.assertEqual(amount, 9 if key.startswith(('P_', 'M_')) else 6)
            self.assertAlmostEqual(data['attr'][key] - baseline[key], amount)
            self.assertNotIn('GANG_' + key, growth.formula_inputs(data, tw, config=DRAFT))

    def test_recovery_and_ride_speed_only_from_equipped_talents(self):
        data, tw = character(self.tw), self.tw
        baseline = data['attr'].copy()
        data['character'] = {'talent': {1: 146, 2: 119}}
        growth.recalculate(data, tw)
        self.assertEqual(data['attr'], dict(baseline, QP_RECOVERY_RATE=.12))
        props = Properties(1, CATALOG, LIVE_VERSION, data)
        self.assertNotIn('QP_RECOVERY_RATE', props.snapshot_root('attr', View.OBSERVER))
        self.assertEqual(props.snapshot_root('attr', View.STORE)['QP_RECOVERY_RATE'], .12)
        for code, battle in ((0, False), (0, True), (qinggong.FALLING, False), (qinggong.GLIDE, False)):
            speed = qinggong.resume_speed(tw, 4, baseline, code, battle)
            self.assertAlmostEqual(qinggong.resume_speed(tw, 4, data['attr'], code, battle),
                                   speed * 1.12 if speed > 0 else speed)
        self.assertAlmostEqual(growth.ride_talent_multiplier(data['character'], tw), 1.1)
        data['character']['talent'].clear()
        self.assertEqual(growth.ride_talent_multiplier(data['character'], tw), 1)

    def test_heal_uses_space_tag_independent_of_hit_type(self):
        tw = self.tw
        attrs = dict(character(tw, school=3)['attr'], level=129, m_school=3)
        for scene in (6, 1005, 4007, 4001, 10004, 10005, 12004, 24001, 4006, 5):
            tagged = scene not in (24001, 4006, 5)
            self.assertEqual(math.is_pvp_space(tw, scene), tagged)
            for pvp in (True, False):
                hit = math.calculate(tw, 'player', attrs, attrs, tw.get('skill', '308_1'),
                                     tw.get('skill_dmg', '308_1'), tw.get('hit_points', '308_1_30801'),
                                     scene=scene, pvp=pvp, random_float=lambda: .5)
                self.assertEqual(hit.amount, 584 if tagged else 763)

    def test_real_suit_cast_cooldown_team_and_low_hp_control(self):
        tw, data = self.tw, character(self.tw)
        worn = wear(data, tw, stages=7)
        skills = equipment.conditional_suits(worn, tw, 4)
        self.assertEqual([s['id'] for s in skills], ['16445_1', '16467_1'])
        effects, timers = {}, {}
        def event(now=NOW, **event):
            result = hits.suit_event(tw, skills, effects, timers, now, 5, **event)
            timers.update(result.cooldowns)
            return result
        event(cast=401)
        event(before=41, hp=40, maximum=100)
        self.assertFalse(effects)
        self.assertEqual(event(cast=420).allies, [(8112, 5, None)])
        self.assertEqual(set(effects), {8111})
        self.assertEqual((effects[8111].duration, buffs.modifier(effects, 'RATE_UP_FINAL')), (15, .2))
        self.assertFalse(buffs.active(effects, NOW + 15, 5, battle=True))
        self.assertFalse(event(NOW + 29, cast=424).allies)
        self.assertTrue(event(NOW + 30, cast=424).allies)
        self.assertFalse(event(NOW + 31, before=40, hp=39, maximum=100).counter)
        self.assertEqual((effects[8138].duration, buffs.modifier(effects, 'RATE_RE_FINAL')), (4, .1))
        self.assertEqual(timers[8138], NOW + 121)
        buffs.apply(effects, tw, 1, NOW + 121, 5, duration=4)
        counter = event(NOW + 121, before=39, hp=38, maximum=100, incoming=(1,))
        self.assertEqual(counter.counter, (1, 4.))
        self.assertNotIn(1, effects)
        next(iter(worn.values()))['durability'] = 0
        self.assertFalse(any(s['condition'] == 34 for s in equipment.conditional_suits(worn, tw, 4)))

    def test_reveal_low_hp_cast_block_stacks_and_full_spend(self):
        tw = self.tw
        def proc(no, effects, **kw):
            skill = tw.get('passive_skills', f'{no}_1')
            return hits.suit_event(tw, (skill,), effects, {}, NOW, 5, **kw)
        effects = {}
        buffs.apply(effects, tw, 5002, NOW, 5)
        after = buffs.active(effects, NOW + 1, 5, battle=True, casting=True)
        self.assertTrue(hits.revealed(effects, after))
        proc(16541, after, cast=511)
        self.assertFalse(after)
        proc(16541, after, revealed=True)
        self.assertIn(8114, after)
        effects.clear()
        proc(16051, effects, hp=50, maximum=100, cast=131)
        proc(16051, effects, hp=49, maximum=100, cast=101)
        self.assertFalse(effects)
        proc(16051, effects, hp=49, maximum=100, cast=131)
        self.assertEqual(effects[520128].duration, 8)
        effects.clear()
        with patch.object(hits.random, 'random', return_value=.5):
            proc(16281, effects, blocked=True)
            self.assertFalse(effects)
        with patch.object(hits.random, 'random', return_value=.49):
            for _ in range(5):
                self.assertEqual(proc(16281, effects, blocked=True).rebound, .3)
        self.assertEqual(set(effects), {16012})
        victim = {}
        hits.next_attack(tw, effects, [(victim, ())], NOW, 5)
        self.assertIn(2, victim)
        self.assertEqual(set(effects), {16013})
        effects.clear()
        proc(16381, effects, before=100, hp=85, maximum=100)
        self.assertEqual(buffs.modifier(effects, 'RATE_UP_FINAL'), .03)


class Guard(IsolatedAsyncioTestCase):
    async def test_real_block_and_reflection_are_conditional(self):
        tw = TwData.load()
        world = _World(tw)
        point = MonsterPoint.load(tw, 2104, 1)
        pos = point.location.position
        player = _character(tw, school=2, level=129, scene=2104, pos=pos)
        world.add(player)
        mob = _real_monster(tw, no=point.number, xyz=pos, scene=2104, hp=None)
        world.add_monster(mob)
        key = equipment.grant(player.state, tw, 101220)
        equipment.move(player.state, tw, key, remove=False)
        player.state[equipment.WORN][key]['stage'] = 4
        skill, cue, *_ = point.attack
        buffs.apply(player.combat.effects, tw, 520129, NOW, 2104)
        before = mob.body.attrs['HP']
        hp = player.state['attr']['HP']
        with patch('hjyy.services.formula.random') as rng, patch.object(hits.random, 'random', return_value=.49):
            rng.random.return_value = .5
            await hits.monster_hit(world, player, mob, skill, cue, NOW + 1)
        dealt = hp - player.state['attr']['HP']
        self.assertGreater(dealt, 0)
        self.assertEqual(before - mob.body.attrs['HP'], int(dealt * .3))
        self.assertEqual(player.combat.effects[16011].stacks, 1)
        self.assertNotIn(520129, buffs.active(player.combat.effects, NOW + 2, 2104, battle=True))
