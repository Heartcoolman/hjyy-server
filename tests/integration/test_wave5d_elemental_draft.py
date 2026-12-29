"""TW 63.1.1.79, server-only draft. Loopback TCP and per-test SQLite only."""
from dataclasses import replace
import json
import time
from unittest.mock import patch

from hjyy.protocol.entity_id import new_id
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import equip_gems, equip_upgrade, equipment, p9_guanshan as gs
from tests.integration import test_dungeon_coop as coop, test_wave2a_combat as wire
from tests.integration.lv129_support import Loopback
from tests.unit import test_p9c_guanshan as guanshan


class ElementalWire(guanshan.Fixtures, Loopback):
    cast = wire.CombatWire.cast
    cue = wire.CombatWire.cue
    packet = wire.CombatWire.packet

    async def asyncSetUp(self):
        self.config = replace(self.config, draft_kill_rewards=False)
        await super().asyncSetUp()
        coop.IDX_MAP[calculate_rpc_index('sync_by_id')] = 'sync_by_id'
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5

    def outfit(self, state):
        # Huashan's level-120 霹雳 set. Use each template's upper roll,
        # stage and enhancement caps, and fill the five unlocked sockets.
        tw = self.tw
        limit = tw.get('equip_enhance_limit', 120)['enhance_max_level']
        for number in (101108, 102108, 103108, 104108, 105108, 106108,
                       107108, 108108, 109108, 110108, 111108, 112108):
            row = tw.get('equips', number)
            self.assertEqual(row['level_require'], 120)
            item = equipment._entry(row, {k: row.get(k + '_MAX') for k in equipment.ATTRS})
            curve = equip_upgrade._curve(tw, row)
            cap = min(len(curve), limit)
            item.update(stage=row['upstep_num'], enhance_level=cap, power=curve[cap - 1])
            mode = tw.get('diamond_mode', row['gem_mode'])
            for slot in equip_gems.SLOTS:
                choices = mode[f'gem_proplist_hole{slot}']
                prop = next((p for p in (15, 33) if p in choices), choices[0])
                gem = tw.get('jewel_type_level', f"{prop}_{row['gem_level_max']}")['jewel_no']
                if equip_gems._slot(tw, state, row, item, slot, gem) == equip_gems.OK:
                    item.setdefault('diamond_info', {})[slot] = gem
            self.assertEqual(len(item['diamond_info']), 5)
            state[equipment.WORN][new_id().hex()] = item
        self.refine(state, 11)

    def refine(self, state, line):
        # refine_data[3120] lines 11 and 9 give equal wind and poison
        # attack. Change only those lines and their matching socket stones.
        tw = self.tw
        detail = tw.get('refine_data', 3120)
        for _, item in equipment.iter_items(state[equipment.WORN]):
            lines = {i: [detail[f'item_prop_{n}'], detail[f'item_max_{n}']]
                     for i, n in enumerate((line, line, line, 1, 6), 1)}
            item.update(refine_info=lines, refine_info_new={}, limit_refine_last_ts=int(time.time()),
                        limit_refine_count=1)
            if line == 9:
                for slot, number in item['diamond_info'].items():
                    gem = tw.get('stuff_items', number)
                    prop = {15: 11, 33: 31}.get(gem['gem_prop'])
                    if prop:
                        item['diamond_info'][slot] = tw.get(
                            'jewel_type_level', f"{prop}_{gem['gem_level']}")['jewel_no']
        equipment.validate(state, tw)

    async def strike(self, peer, player, school, *, expect_omission=False):
        self.assertEqual(self.base(player)['school'], school)
        mob = await self.world.spawn_monster(5, 10032, reservation=True)
        await self.arrive(peer, player, 5, mob.body.position)
        await self.approach(peer, player, mob)
        await peer.wait_for(lambda: mob.guid in peer.scene_objects)
        _, target, fields = peer.scene_objects[mob.guid]
        self.assertEqual(fields['No'], 72001)
        before = fields['attr']['HP_MAX']
        self.assertEqual(fields['attr']['HP'], before)
        skill = self.tw.get('skill_panel', (school, 0))['default_skill']
        point = self.tw.get('hit_points', f'{skill}_1_{skill}01')['hit_point']
        log = self.root / 'logs/protocol.jsonl'
        offset = log.stat().st_size
        await self.cast(peer, player, skill, target)
        await self.cue(peer, player, skill, point, target)
        hit = await self.packet(peer, skill, point, target)
        await peer.wait_for(lambda: fields['attr']['HP'] < before, desc='monster HP over TCP')
        self.assertGreater(fields['attr']['HP'], 0)
        damage = before - fields['attr']['HP']
        self.assertEqual(damage, hit[4])
        self.assertEqual(fields['attr']['HP'], mob.body.attrs['HP'])
        events = [json.loads(s) for s in log.read_bytes()[offset:].splitlines()]
        self.assertTrue(any(e['event'] == 'skill_begin' and e['skill'] == skill for e in events))
        omitted = [(e['skill'], e['component'], e['table']) for e in events
                   if e['event'] == 'damage_component_unavailable']
        self.assertEqual(omitted, [(skill, 'PRO_DMG', 'school_c_pro_atk')] if expect_omission else [])
        return damage

    async def compare(self, school):
        peer, player = await self.new_peer(0, school=1, level=120)
        await self.edit(player, self.outfit)
        if school == 10:
            def prepare_transfer(data):
                data['base']['gold'] = 5_000_000
                self.ready(data)
            await self.edit(player, prepare_transfer)
            args = guanshan.transfer_args(10, self.base(player)['body_type'])
            result = await self.rpc(peer, gs.CHANGE, *args, back='rpc_change_body_type_by_stuff_back')
            self.assertEqual(result[0], 0)
            peer, player = await self.reconnect(peer, player)
            self.assertEqual(self.base(player)['old_school'], 1)
        attack = self.snapshot(player)['attr']['PRO_ATK_C']
        self.assertGreater(attack, 0)
        pure = await self.strike(peer, player, school, expect_omission=True)

        # The same character, persisted equipment and full-health monster
        # template on each boot. Never replace a live world's config.
        self.config = replace(self.config, draft_kill_rewards=True)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(self.snapshot(player)['attr']['PRO_ATK_C'], attack)
        primary = await self.strike(peer, player, school)
        await self.restart()
        peer, player = await self.resume(0)
        await self.edit(player, lambda data: self.refine(data, 9))
        attrs = self.snapshot(player)['attr']
        self.assertEqual((attrs['PRO_ATK_A'], attrs['PRO_ATK_C']), (attack, 0))
        secondary = await self.strike(peer, player, school)
        self.assertGreater(primary, secondary)
        self.assertGreater(secondary, pure)
        self.assertAlmostEqual(primary - pure, 2 * (secondary - pure), delta=1)

    async def test_huashan(self):
        await self.compare(1)

    async def test_guanshan_after_formal_transfer_from_huashan(self):
        await self.compare(10)

    async def test_no_elemental_inputs_no_omission_and_identical_damage(self):
        peer, player = await self.new_peer(0, school=1, level=120)
        attrs = self.snapshot(player)['attr']
        self.assertFalse(any(attrs['PRO_ATK_' + k] for k in 'ABCDE'))
        pure = await self.strike(peer, player, 1)
        self.config = replace(self.config, draft_kill_rewards=True)
        await self.restart()
        peer, player = await self.resume(0)
        self.assertEqual(await self.strike(peer, player, 1), pure)
