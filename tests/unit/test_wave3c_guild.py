"""TW 63.1.1.79 server-only draft. Residence scope, retained force counters and gates."""
from dataclasses import replace
from itertools import count
from types import SimpleNamespace as NS
import time
import unittest

from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.services import cycled_tasks, guild, guild_skills, guild_tasks, story_monsters
from hjyy.services.tw_data import TwData
from hjyy.sync import b2_guild_force
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View


class GuildChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_steward_is_shared_only_in_the_current_guild_space(self):
        codec, guids = IdCodec('base64'), count(1)
        app = NS(codec=codec, entity=lambda kind, raw: Entity(kind, codec.wire(raw), next(guids)))
        world = NS(tw=self.tw, app=app)
        a, b = new_id(), new_id()

        def visit(gid, scene=10001, space=None, ring=None):
            data = {'guild': {'gid': codec.wire(gid)}, 'tasks_data': {}}
            if ring:
                data['tasks_data']['5'] = {'ID': '5', 'No': ring, 'state': 3, 'cycle_number': 1}
            props = Properties(next(guids), CATALOG, LIVE_VERSION, data)
            player = NS(actor=NS(body=NS(spaceno=scene), properties=props), space_id=space or gid)
            return guild.steward_candidates(world, player)

        actor, = visit(a).values()
        row = self.tw.get('spaces.s10001.npc', 1)
        self.assertEqual((actor.entity.kind, actor.template, actor.placement), ('Npc', 10002, 1))
        self.assertEqual(actor.pose, (*row['position'], row['orientation']))
        self.assertEqual(actor.properties.snapshot(View.OBSERVER)['No'], 10002)
        self.assertFalse(actor.instance_wide)
        self.assertIs(visit(a)[actor.guid], actor)
        self.assertNotIn(actor.guid, visit(b))
        self.assertFalse(visit(a, space=b))
        self.assertFalse(visit(a, scene=7))
        for task in (11023, 11037):
            self.assertEqual({p.template for p in visit(a, ring=task).values()}, {10002, 10003})
        world.tw = replace(self.tw, rows={**self.tw.rows, 'local_npc_with_task': {10002: True}})
        self.assertEqual(visit(a), {})

    def test_partial_kill_keeps_the_original_middle_monster(self):
        # Sequence 205, task 10003: three 40017 placements share one quota.
        task = {'ID': '70', 'No': 10003, 'state': 3, 'cycle_number': 1,
                'kill_special_monsters_num': {40017: 2}}
        props = Properties(1, CATALOG, LIVE_VERSION, {'tasks_data': {'70': task}})
        actor = NS(properties=props, body=NS(spaceno=5, level=90, school=1))
        live = NS(body=NS(died=None))
        mobs = {('70', 40017): NS(body=NS(died=time.time())), ('70', 40017, 1): live,
                ('70', 40017, 2): NS(body=NS(died=time.time()))}
        player = NS(actor=actor, view=NS(private_monsters=mobs, expired_monsters=set()))
        story_monsters.reconcile(NS(tw=self.tw), player)
        self.assertIs(mobs[('70', 40017, 1)], live)
        self.assertEqual(len(mobs), 3)  # Both pending Die packets still have an entity.
        del mobs[('70', 40017)]
        story_monsters.reconcile(NS(tw=self.tw), player)
        self.assertEqual([m for m in mobs.values() if m.body.died is None], [live])

    def test_force_does_not_accept_yesterday_or_an_active_cycle(self):
        now = int(time.time())
        day = cycled_tasks._ordinal(self.tw, now)
        rings = {'game_day': day - 1, 'total_cnt': 5, 'ring_task_no': 0}
        state = {'tasks_data': {}, 'cycled_tasks_data': {'5': rings}, 'guild': {'gid_force': 4}}
        with self.assertRaises(guild.GuildError) as error:
            guild_tasks._begin_force(state, self.tw, now)
        self.assertEqual(error.exception.code, 110058)
        rings['game_day'] = day
        guild_tasks._begin_force(state, self.tw, now)
        with self.assertRaises(guild.GuildError) as error:
            guild_tasks._begin_force(state, self.tw, now)
        self.assertEqual(error.exception.code, 116019)

    def test_old_force_data_and_estate_gate(self):
        saved = {'forces': {'forces_score': {4: 10}}}
        b2_guild_force.restore(saved)
        self.assertEqual(saved['forces']['forces_num'], {})
        saved['forces']['forces_num'][4] = [0, 60]
        b2_guild_force.restore(saved)
        self.assertEqual(saved['forces']['forces_num'], {4: [0, 60]})
        b2_guild_force.ROOTS['forces'].validate(saved['forces'])
        self.assertEqual(self.tw.get('guild_estate_unlock', 8)['build_level'], 2)
        for no in range(14, 21):
            self.assertEqual(self.tw.get('guild_skill_data', no)['unlock_build_id_level'], ((1, 8, 2),))
            self.assertEqual(guild_skills.level_limit(self.tw, no, 129), (False, 0))
