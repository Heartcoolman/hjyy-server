"""TW 63.1.1.79 server-only draft. Live combat and durable SQLite checkpoints."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from hjyy.config import Config
from hjyy.services import battle_effects, battle_hits, combat, revive
from hjyy.services.battle_math import Hit
from hjyy.services.monsters import MonsterPoint
from hjyy.services.task_items import NormalItems, item_entries, NORMAL_BAG
from hjyy.services.tw_data import TwData
from hjyy.sync.avatar import SERVER, KEEP
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import Rule, View
from hjyy.sync.store import Checkpoints
from tests.unit.test_school_mechanics_p2b import _World, _character, _real_monster
from tests.unit.test_school_skills_p1a import _cast_args


class PersistentCombat(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        # Same optional base field intended for live.py; invisible in both wire views.
        base = CATALOG.children['base']
        base = replace(base, children={combat.TIMERS: Rule(bytes, SERVER | KEEP), **base.children})
        cls.schema = replace(CATALOG, children={**CATALOG.children, 'base': base})

    def setUp(self):
        self.enterContext(patch('hjyy.services.formula.random')).random.return_value = .5
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'combat.sqlite'
        self.world = _World(self.tw)
        self.world.app.config = replace(Config.for_test(self.path.parent), save_interval=.5)
        self.now = time.time()
        self.entity = b'combat-tw-01'

        async def commit(owner, operation, fn, **kwargs):
            self.assertTrue(owner.lock.locked())
            with Checkpoints(self.path) as db:
                receipt = db.execute(self.entity, owner.actor.properties, operation, fn)
                db.delivered(receipt)
                return receipt

        self.world.change_locked = commit

    def login(self, school, now):
        p = _character(self.tw, school=school, level=40)
        p.travel = None
        NormalItems.load(self.tw).initialize(p.state)
        with Checkpoints(self.path) as db:
            def load(data):
                combat.Combat.resolve_killer(self.tw, data['base'])
                return p.combat.restore_checkpoint(self.tw, data, 5, now)
            p.actor.properties = db.load(self.entity, p.actor.guid, self.schema,
                                         LIVE_VERSION, p.state, post_restore=load)
        if p.actor.properties.snapshot_root('base', View.OWNER).get('dead_client_info'):
            p.combat.restore_death(p)
        p.combat.enter_scene(self.tw, 5)
        self.world.add(p)
        for view in (View.OWNER, View.OBSERVER):
            self.assertNotIn(combat.TIMERS, p.actor.properties.snapshot_root('base', view))
        return p

    def saved(self, player):
        return player.actor.properties.snapshot_root('base', View.STORE).get(combat.TIMERS)

    async def checkpoint_charge(self, p, now):
        # Simulate a process loss after the timer fires, without SkillEnd or
        # logout. A cast alone advances only the live revision.
        props = p.actor.properties
        revision = props.revision
        async with p.lock:
            self.assertIsNone(await p.combat.begin(self.world, p, _cast_args(705), now))
            self.assertEqual(props.revision, revision)
            self.assertIsNotNone(props.dirty_since)
            interval = self.world.app.config.save_interval
            with patch.object(combat, 'time', wraps=time) as clock:
                clock.time.return_value = now + interval
                clock.monotonic.return_value = props.dirty_since + interval
                await p.combat.save_dirty(self.world, p, periodic=True)
            self.assertEqual(props.revision, revision + 1)
            self.assertIsNone(props.dirty_since)
            self.assertIsNotNone(p.combat.cast)

    async def test_live_cast_requires_the_current_locked_owner(self):
        p = self.login(7, self.now)
        with self.assertRaisesRegex(RuntimeError, 'Character lock required'):
            await p.combat.begin(self.world, p, _cast_args(705), self.now)
        self.login(7, self.now)
        async with p.lock:
            with self.assertRaisesRegex(ValueError, 'Expired character session'):
                await p.combat.begin(self.world, p, _cast_args(705), self.now)
        self.assertFalse(p.combat.cast or p.combat.charges or self.saved(p))

    async def test_131_real_shield_partial_absorption_and_disconnect_during_cast(self):
        now = self.now
        p = self.login(1, now)
        async with p.lock:
            self.assertIsNone(await p.combat.begin(self.world, p, _cast_args(131), now))
            await battle_hits.report(self.world, p, [2, [131, 13101, [], 0., [], b''], {}], now)
            full = p.combat.shields[1018]
            mob = _real_monster(self.tw, hp=None)
            skill, point, *_ = MonsterPoint.load(self.tw, 2104, 1).attack
            with patch.object(battle_hits, 'calculate', return_value=Hit(int(full / 3), False, False, False)):
                await battle_hits.monster_hit(self.world, p, mob, skill, point, now + .5)
            left = full - int(full / 3)
            self.assertEqual(p.combat.shields[1018], left)
            save = p.combat.logout_change(p, now + 1)
            await self.world.change_locked(p, 'exit', save)
        data = json.loads(self.saved(p))
        self.assertEqual(data['effects']['1018']['expires_at'], now + 10)
        end = now + 1 + self.tw.get('skill', '131_1')['cd']
        self.assertEqual(data['cooldowns']['131']['expires_at'], end)
        p = self.login(1, now + 3)
        self.assertEqual(p.combat.shields, {1018: left})
        self.assertEqual(p.combat.effects[1018].duration, 7)
        self.assertEqual(p.actor.properties.snapshot_root('buffs_data', View.OWNER)
                         ['oc_buffs']['1018']['duration'], 70)
        self.assertIsNone(p.combat.cast)
        async with p.lock:
            self.assertEqual(await p.combat.begin(self.world, p, _cast_args(131), now + 3), 'cooldown')
        p = self.login(1, end + 10)
        self.assertFalse(p.combat.shields or p.combat.effects or p.combat.deadlines or self.saved(p))

    async def test_checkpointed_charge_debit_survives_crash_without_end_or_logout(self):
        p = self.login(7, self.now)
        await self.checkpoint_charge(p, self.now)
        self.assertEqual(json.loads(self.saved(p))['charges']['705']['remaining'], 1)
        p = self.login(7, self.now + 2)
        self.assertEqual(p.combat.charges[705], (1, self.now + 20))
        await self.checkpoint_charge(p, self.now + 3)
        p = self.login(7, self.now + 4)
        self.assertFalse(p.combat.charges)
        async with p.lock:
            self.assertEqual(await p.combat.begin(self.world, p, _cast_args(705), self.now + 4), 'cooldown')
        p = self.login(7, self.now + 24)
        self.assertFalse(self.saved(p))

    async def test_interrupted_flight_skill_keeps_absolute_long_deadline(self):
        p = self.login(6, self.now)
        async with p.lock:
            self.assertIsNone(await p.combat.begin(self.world, p, _cast_args(6201), self.now))
            p.combat.stop(p, self.now + .5)
            await p.combat.commit(self.world, p, now=self.now + .5)
        end = self.now + .5 + self.tw.get('skill', '6201_1')['cd']
        for elapsed in (5, 40, 59):
            p = self.login(6, self.now + elapsed)
            self.assertEqual(p.combat.deadlines, {6201: end})
            self.assertIsNone(p.combat.combo)
            async with p.lock:
                self.assertEqual(await p.combat.begin(self.world, p, _cast_args(6201), self.now + elapsed),
                                 'cooldown')
        self.assertFalse(self.saved(self.login(6, end)))

    async def test_charge_window_that_ends_offline_does_not_restart_at_login(self):
        p = self.login(7, self.now)
        await self.checkpoint_charge(p, self.now)
        until = p.combat.charges[705][1]
        p = self.login(7, until + 1)
        self.assertFalse(p.combat.charges)
        end = until + self.tw.get('skill', '705_1')['cd']
        self.assertEqual(p.combat.deadlines, {705: end})
        self.assertFalse(self.saved(self.login(7, end)))

    async def test_spent_gp_scene_filter_and_no_offline_heal_replay(self):
        p = self.login(9, self.now)
        fx = {}
        for no, duration in ((7865, 15), (3019, 20), (103, 5), (540022, 4)):
            battle_effects.apply(fx, self.tw, no, self.now, 5, duration=duration)
        async with p.lock:
            await p.combat.commit(self.world, p, effects=fx, now=self.now)
            self.assertEqual(p.combat.gp_shields[7865], 100)
            p.combat.gp_shields.clear()
            p.combat.spent_gp.add((7865, self.now))
            await p.combat.commit(self.world, p, now=self.now + .1)
        p = self.login(9, self.now + 3)
        self.assertEqual(set(p.combat.effects), {7865, 3019})
        async with p.lock:
            await p.combat.commit(self.world, p, now=self.now + 3)
        self.assertEqual(p.combat.gp_shields, {})
        self.assertEqual(p.combat.buff_hit_progress[(3019, self.now)], 2)
        self.assertFalse(self.saved(self.login(9, self.now + 20)))

    async def test_lethal_commit_rolls_back_then_preserves_killer_and_revive(self):
        p = self.login(1, self.now)
        items = NormalItems.load(self.tw)
        async with p.lock:
            await p.combat.commit(self.world, p, edit=lambda s: items.grant(s, 328001, 2))
            self.assertIsNone(await p.combat.begin(self.world, p, _cast_args(131), self.now))
            await battle_hits.report(self.world, p, [2, [131, 13101, [], 0., [], b''], {}], self.now)
            before, pool = self.saved(p), p.combat.shields.copy()
            mob = _real_monster(self.tw, no=3061, scene=2104, hp=None)
            skill, point, *_ = mob.body.point.attack
            with patch.object(self.world, 'change_locked', side_effect=RuntimeError('rollback')):
                with self.assertRaisesRegex(RuntimeError, 'rollback'):
                    await battle_hits.monster_hit(self.world, p, mob, skill, point, self.now + 1)
            self.assertEqual((self.saved(p), p.combat.shields), (before, pool))
            self.assertFalse(p.combat.dead)
            self.assertIsNotNone(p.combat.cast)
            await battle_hits.monster_hit(self.world, p, mob, skill, point, self.now + 1)
        self.assertTrue(p.combat.dead)
        self.assertFalse(p.combat.cast or p.combat.shields or p.combat.target)
        p = self.login(1, self.now + 2)
        self.assertTrue(p.combat.dead)
        self.assertEqual(p.actor.properties.snapshot_root('base', View.OWNER)
                         ['dead_client_info']['killer_name'], self.tw.get('monsters_show', 3061)['name'])
        async with p.lock:
            self.assertIsNone(await revive.revive(self.world, p, 'revive_inplace', self.now + 3))
            self.assertEqual(await revive.revive(self.world, p, 'revive_inplace', self.now + 3), 'not_dead')
        p = self.login(1, self.now + 5)
        self.assertFalse(p.combat.dead)
        self.assertEqual(p.combat.effects[11].duration, 6)
        bag = p.actor.properties.snapshot_root(NORMAL_BAG, View.OWNER)
        self.assertEqual(sum(s['wrap_count'] for _, s in item_entries(bag) if s['No'] == 328001), 1)
        self.assertNotIn(11, self.login(1, self.now + 11).combat.effects)
