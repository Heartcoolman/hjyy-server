"""TW 63.1.1.79, server-only draft. Real rules, tables and isolated SQLite."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from hjyy.entities.avatar_members.imp_instance import normalize_control
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import decode, encode
from hjyy.services import battle_fields, battle_range
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.unit import test_p12_combat_dungeon as harness


def setUpModule():
    harness.setUpModule()


class Contracts(unittest.TestCase):
    def test_only_client_boolean_markers_and_route_specific_keys(self):
        flags = dict(call_from_client=True, not_has_map_change=True)
        self.assertEqual(normalize_control({}), {})
        self.assertEqual(normalize_control(flags), {})
        self.assertEqual(normalize_control(decode(encode(flags))), {})
        self.assertEqual(normalize_control(dict(call_from_client=False)), {})
        for bad in (None, [], {'owner': True}, dict(flags, not_has_map_change=2),
                    dict(flags, call_from_client=1.0), dict(flags, call_from_client=b'true')):
            self.assertIsNone(normalize_control(bad))
        hint = dict(position=list(harness.TW.get('scene_info', 5)['entrance']))
        self.assertIsNone(normalize_control(dict(flags, **hint)))
        self.assertEqual(normalize_control(dict(flags, **hint), coach_trip=True), hint)

    def test_acquisition_is_never_damage_or_walk_chase_permission(self):
        tw = harness.TW
        point = tw.get('spaces.s2040.monster', 31)
        x, y, z = point['position']
        target = SimpleNamespace(entity=SimpleNamespace(kind='Monster'), template=point['monster_no'],
                                 body=SimpleNamespace(position=point['position']))
        src = SimpleNamespace(body=SimpleNamespace())
        radius = battle_range.collision_radius(tw, target)
        for number in (405, 511, 104, 117, 101):
            skill = tw.get('skill', f'{number}_1')
            with self.subTest(skill=number):
                prefix = 'find' if skill['chase'] == 0 else 'chase'
                reach = skill[prefix + '_distance_horizontal']
                middle = (skill['attack_distance_horizontal'] + radius + reach) / 2
                src.body.position = x + middle, y, z
                self.assertEqual(battle_range.can_begin(tw, src, target, skill), skill['chase'] != 1)
                self.assertFalse(battle_range.in_reach(tw, src, target, skill))
                src.body.position = x + reach + 2 * radius, y, z
                self.assertFalse(battle_range.can_begin(tw, src, target, skill))
                src.body.position = x + middle, y + 2 * abs(skill[prefix + '_distance_vertical'][1]), z
                self.assertFalse(battle_range.can_begin(tw, src, target, skill))

    def test_live_and_durable_revisions_pending_observer_and_rollback(self):
        tw = harness.TW
        row = tw.get('avatar_attrs', '1_1_0')
        hp, mp = row['HP_MAX'], row['MP_MAX']
        cost = tw.get('skill_dmg', '105_1')['MP']
        self.assertGreater(cost, 0)
        defaults = dict(attr=dict(HP=hp, MP=mp))
        entity = new_id()
        with TemporaryDirectory() as tmp, Checkpoints(Path(tmp) / 'db') as db:
            state = db.load(entity, 1, CATALOG, 1, defaults)
            owner = state.join('owner', 1, 1)
            peer = state.join('peer', 1, 2)
            pending = state.prepare(peer)
            state.sent(state.prepare(owner))
            state.snapshot(View.STORE)
            state.edit_live(('attr',), lambda d: d['attr'].update(MP=mp-cost))
            self.assertEqual(state.revision, 0)
            self.assertIsNotNone(state.dirty_since)
            self.assertEqual(state.snapshot(View.STORE)['attr']['MP'], mp-cost)
            self.assertNotIn('MP', state.snapshot(View.OBSERVER)['attr'])
            state.sent(pending)
            self.assertIsNone(state.prepare(peer))
            delta = state.prepare(owner)
            self.assertEqual(delta.revision, 1)
            state.sent(delta)
            with self.assertRaises(ValueError):
                state.edit_live(('attr',), lambda d: d['attr'].update(HP=False))
            with self.assertRaises(ValueError):
                state.edit_live(('attr',), lambda d: d.update(base={}))
            self.assertEqual(state.delivery_revision, 1)
            stale = state.fork()
            state.edit_live(('attr',), lambda d: d['attr'].update(HP=0))
            self.assertEqual(state.prepare(peer).delta[0].path, ('attr', 'HP'))

            def fail(*args):
                raise RuntimeError('transaction rollback')

            with self.assertRaises(RuntimeError):
                db.execute(entity, state.fork(), 'save', lambda d: b'', on_commit=fail)
            self.assertEqual(db.load(entity, 2, CATALOG, 1, defaults).snapshot(View.STORE), defaults)
            self.assertIsNotNone(state.dirty_since)
            draft = state.fork()
            db.execute(entity, draft, 'save', lambda d: b'')
            with self.assertRaises(ValueError):
                state.publish(stale)
            state.publish(draft)
            self.assertEqual((state.revision, state.delivery_revision), (1, 3))
            self.assertIsNone(state.dirty_since)
            self.assertEqual(db.load(entity, 2, CATALOG, 1, defaults).snapshot(View.STORE),
                             dict(attr=dict(HP=0, MP=mp-cost)))


class Pulse(harness.Case):
    cast_field = harness.Magic.cast_field

    async def test_late_pulse_can_only_acknowledge_actual_targets_once(self):
        player, other, mob, zone, uid = await self.cast_field(3, 320, 320001)
        data = [uid, zone.row['no'], list(zone.center), zone.yaw, [[mob.entity.wire_id]], {}]
        for i, offset in enumerate(zone.timers):
            self.world.now = zone.start + offset + .001
            async with player.lock:
                await battle_fields.tick(self.world, player, self.world.now)
            after = mob.body.attrs['HP']
            cue = b'hit_%d' % i
            self.assertFalse(await self.rpc(other, 'mf_hit', cue, data))
            self.assertFalse(await self.rpc(player, 'mf_hit', cue, data[:4] + [[[uid]], {}]))
            self.assertFalse(await self.rpc(player, 'mf_hit_none', uid, []))
            self.assertTrue(await self.rpc(player, 'mf_hit', cue, data))
            self.assertFalse(await self.rpc(player, 'mf_hit', b'hit_%d' % (i + 1), data))
            self.assertEqual(mob.body.attrs['HP'], after)
        self.assertNotIn(zone, player.combat.fields)

    async def test_empty_pulse_does_not_accept_distant_candidates_or_replay(self):
        p, _, mob, zone, uid = await self.cast_field(3, 320, 320001)
        mob.body.position = harness.TW.get('scene_info', 2040)['entrance']
        self.world.now += zone.timers[0] + .001
        async with p.lock:
            await battle_fields.tick(self.world, p, self.world.now)
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, [mob.entity.wire_id]))
        self.assertTrue(await self.rpc(p, 'mf_hit_none', uid, []))
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, []))
        self.world.now = zone.start + zone.row['lifetime']
        self.assertFalse(await self.rpc(p, 'mf_hit_none', uid, []))
