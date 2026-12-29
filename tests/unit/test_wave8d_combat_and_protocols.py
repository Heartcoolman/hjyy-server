"""TW 63.1.1.79, server-only draft. Exercise archived rows and old timer documents."""
from collections import Counter
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.services import b1_bag_daily as bag, battle_effects as buffs, battle_fields
from hjyy.services import battle_hits as hits, combat, equipment, item_routing
from hjyy.services.task_items import item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from tests.unit.test_school_mechanics_p2b import _World, _character
from tests.unit.test_school_skills_p1a import _cast_args
from tests.unit.test_wave6d_growth_stats import NOW, character
from tests.unit.test_wave7e_growth_combat import wear


def equip(tw, state, number, stage):
    key = equipment.grant(state, tw, number)
    equipment.move(state, tw, key, remove=False)
    row = state[equipment.WORN][key]
    row['stage'] = stage
    return row


class CombatAndProtocols(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_omitted_calls_are_not_counted_twice(self):
        catalog = RpcCatalog.load(EXPORT)
        for name, count, line, arity in (('rpc_shop_buy', 12, 86, 2),
                                         ('navigate_set_to_pos', 28, 423, 0)):
            method = catalog.get(name)
            self.assertEqual(method.c2s_call_count, count)
            self.assertIn((line, arity, 0),
                          [(p.lineno, p.n_pos, p.n_kw) for p in method.c2s_sample_callers])

    def test_boss_only_crit_and_field_reduction(self):
        tw = self.tw
        types = Counter(row['base_type'] for row in tw.rows['monsters'].values() if buffs.is_boss(row))
        self.assertEqual(types, {'boss': 19, 'BOSS': 404})
        player = _character(tw, school=3, level=129)
        piece = equip(tw, player.state, 102320, 1)
        for stage, rate in ((1, .10), (4, .15), (7, .20)):
            piece['stage'] = stage
            attrs = hits._combat_attrs(player.actor, tw)
            self.assertEqual(attrs['BOSS_RATE_UP_CRI'], rate)
            base = attrs['RATE_UP_CRI']
            for no in (81052, 81091, 56010, 18012):
                applied = buffs.against(tw, attrs, {}, tw.get('monsters', no))
                self.assertAlmostEqual(applied['RATE_UP_CRI'], base + (0 if no == 18012 else rate))
            self.assertEqual(bool(hits.suit_skills(player.actor, tw)), stage > 1)
        piece['durability'] = 0
        self.assertNotIn('BOSS_RATE_UP_CRI', hits._combat_attrs(player.actor, tw))
        row = next(row for row in tw.rows['magic_fields'].values() if row.get('reduce_cd_skill'))
        main = row['reduce_cd_skill'][0]
        field = SimpleNamespace(row=row, reduced=False, cast=SimpleNamespace(main=main))
        player.combat.pending_cd = main
        before = player.combat.duration = tw.get('skill', f'{main}_1')['cd']
        for no in (18012, 81091, 81052):
            mob = SimpleNamespace(body=SimpleNamespace(point=SimpleNamespace(template=tw.get('monsters', no))))
            battle_fields._reduce_cooldown(player, field, [mob])
            self.assertEqual(field.reduced, no != 18012)
        self.assertEqual(player.combat.duration, before - row['reduce_cd_time'][0])

    def test_secondary_attack_once_per_cue_even_without_team_area(self):
        tw = self.tw
        for no in (16023, 12083, 16783, 16883, 16688):
            for level in (1, 2, 3):
                with self.subTest(buff=no, level=level):
                    effects, victim = {}, {}
                    buffs.apply(effects, tw, no, NOW, 5, level=level)
                    row = effects[no].row
                    control, duration, _ = row['next_atk_stun_para']
                    if no == 16688:
                        self.assertEqual(buffs.adjust({}, effects, player_tw=tw)['CRI_RATE_UP'],
                                         tw.get('buffs', f'{control}_{level}')['CRI_RATE'])
                    change = hits.next_attack(tw, effects, [(victim, ())], NOW, 5)
                    self.assertFalse(effects or change.allies)
                    if no == 16688:
                        self.assertFalse(victim)
                    else:
                        self.assertEqual(victim[control].duration, duration)
                    second = {}
                    hits.next_attack(tw, effects, [(second, ())], NOW, 5)
                    self.assertFalse(second)

    async def test_flight_interrupt_grants_only_the_equipped_rank_until_expiry(self):
        tw, world = self.tw, _World(self.tw)
        player = _character(tw, school=4, level=129)
        world.add(player)
        pieces = list(wear(player.state, tw).values())
        for piece in pieces:
            piece['passive_skill'] = 87
        pieces[0]['durability'] = 0
        state = player.combat
        self.assertIsNone(await state.begin(world, player, _cast_args(4201), NOW))
        self.assertNotIn(11572, state.effects)
        state.stop(player, NOW + .1)
        await state.commit(world, player, now=NOW + .1)
        self.assertEqual(state.effects[11572].row, tw.get('buffs', '11572_129'))
        self.assertNotIn(11572, buffs.active(state.effects, NOW + 15.1, 5, battle=True))
        pieces = list(player.state[equipment.WORN].values())
        for piece in pieces[2:]:
            piece['durability'] = 0
        self.assertEqual(equipment.flight_passive(player.state[equipment.WORN], tw, 129)['No'], 11569)
        pieces[1]['durability'] = 0
        self.assertIsNone(equipment.flight_passive(player.state[equipment.WORN], tw, 129))

    def test_invalid_json_bad_siblings_missing_groups_and_expiry(self):
        for broken in (b'{', b'\xff', b'[]', b'null', b'{"effects":0}', b'{"charges":[{}]}'):
            state = {'base': {combat.TIMERS: broken}}
            self.assertTrue(combat.Combat().restore_checkpoint(self.tw, state, 5, NOW))
            self.assertNotIn(combat.TIMERS, state['base'])
        saved = dict(cooldowns={'131': dict(expires_at=NOW + 1), 'invalid': {}, '420': None},
                     suit_cooldowns={'8111': dict(expires_at=NOW + 30), '8138': dict(expires_at=NOW + 90),
                                     '8112': dict(expires_at=float('inf'))},
                     effects={'1018': dict(level=1, stacks=1, expires_at=NOW + 2, shield=[]),
                              '520128': dict(level=1, stacks=1, expires_at=NOW + 3)})
        data = {'base': {combat.TIMERS: json.dumps(saved).encode()}}
        restored = combat.Combat()
        restored.restore_checkpoint(self.tw, data, 5, NOW)
        self.assertEqual(restored.deadlines, {131: NOW + 1})
        self.assertEqual(restored.suit_cooldowns, {8111: NOW + 30, 8138: NOW + 90})
        self.assertEqual(set(restored.effects), {520128})
        self.assertEqual(restored.checkpoint(self.tw, NOW + 90), b'')
        self.assertEqual(json.loads(restored.checkpoint(self.tw, NOW + 30))['suit_cooldowns'],
                         {'8138': {'expires_at': NOW + 90}})

    def test_fragment_vectors_require_every_piece_and_preserve_binding(self):
        tw = self.tw
        seen = set()
        for no in (301711, 356008, 367051, 367055, 367057):
            state = character(tw)
            costs = tw.get('stuff_items', no)['synthesis']
            for piece, count in costs:
                seen.add(piece)
                before = deepcopy(state)
                with self.assertRaises(bag.Refused):
                    bag.compound(state, tw, no, 2, NOW)
                self.assertEqual(state, before)
                item_routing.grant_stacks(state, tw, [(piece, count * 2)], bind=1)
            self.assertEqual(bag.compound(state, tw, no, 2, NOW), dict(No=no))
            stacks = list(item_entries(state[item_routing.destination(tw, no)]))
            self.assertEqual(sum(v['wrap_count'] for _, v in stacks if v['No'] == no and v['bind']), 2)
        self.assertEqual(seen, {301770, 301771, 360064, 367053, 367058, 367060})
        with self.assertRaises(bag.Refused):
            bag.compound(state, tw, 201135, 1, NOW)
