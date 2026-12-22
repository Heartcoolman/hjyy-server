"""Only the prologue's task owner can see or interact with a task spawn."""
from itertools import count
from types import SimpleNamespace
import unittest

from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.services import story_monsters
from hjyy.services.combat import visible
from hjyy.services.tw_data import TwData
from hjyy.sync.schema import View


class StoryMonsters(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        guids = count(1)
        app = SimpleNamespace(entity=lambda kind, eid: Entity(kind, eid, next(guids)))
        self.world = SimpleNamespace(tw=self.tw, app=app, monsters={},
                                     candidates=lambda *_args, **_kwargs: {})
        self.tid = new_id().hex()
        self.task = dict(No=15238, ID=self.tid, state=3, kill_special_monsters_num={})

    def player(self):
        props = SimpleNamespace(snapshot_root=lambda *_: {self.tid: self.task}, revision=0)
        view = SimpleNamespace(private_monsters={}, expired_monsters=set(), members={})
        actor = SimpleNamespace(properties=props, body=SimpleNamespace(spaceno=74),
                                entity=SimpleNamespace(wire_id=new_id()))
        return SimpleNamespace(view=view, actor=actor, session=SimpleNamespace(is_simulator=True))

    def test_archived_positions_for_all_five_waves(self):
        player = self.player()
        for number in (15238, 15256, 15244, 50607, 15248):
            self.task['No'] = number
            story_monsters.reconcile(self.world, player)
            row = self.tw.get('tasks', number)
            monsters = player.view.private_monsters
            self.assertEqual(len(monsters), len(row['kill_special_monsters_no']))
            for i, no in enumerate(row['kill_special_monsters_no']):
                mob = monsters[self.tid, no]
                self.assertEqual(mob.body.position, row['special_monsters_pos'][0][i])
                self.assertEqual(mob.body.yaw, row['special_monsters_yaw'][0][0])
                self.assertEqual(mob.body.point.attack[1]['skill_id'], mob.body.point.attack[0]['id'])
                wire = mob.properties.snapshot(View.OBSERVER)
                self.assertEqual(wire['No'], no)
                self.assertEqual(wire['task_data']['task_id'], self.tid)
                self.assertEqual(wire['attr']['HP'], wire['attr']['HP_MAX'])

    def test_visibility_lifetime_task_completion_and_relogin(self):
        owner, peer = self.player(), self.player()
        for player in (owner, peer):
            story_monsters.reconcile(self.world, player)
        key = self.tid, 81013
        mob = owner.view.private_monsters[key]
        self.assertNotEqual(mob.entity.wire_id, peer.view.private_monsters[key].entity.wire_id)
        self.assertFalse(self.world.monsters)
        # Even a stale subscription on the other viewer never authorizes a hit.
        for player in (owner, peer):
            player.view.members[mob.guid] = SimpleNamespace(actor=mob)
        self.assertIs(visible(self.world, owner, mob.entity.wire_id), mob)
        self.assertIsNone(visible(self.world, peer, mob.entity.wire_id))
        story_monsters.reconcile(self.world, owner)
        self.assertIs(owner.view.private_monsters[key], mob)
        self.task['kill_special_monsters_num'][81013] = 1
        story_monsters.reconcile(self.world, owner)
        self.assertNotIn(key, owner.view.private_monsters)
        self.assertIn(key, peer.view.private_monsters)
        cutoff = max(m.body.expires for m in owner.view.private_monsters.values())
        story_monsters.tick(self.world, owner, cutoff)
        story_monsters.reconcile(self.world, owner)
        self.assertFalse(owner.view.private_monsters)
        again = self.player()
        story_monsters.reconcile(self.world, again)
        self.assertEqual({m.template for m in again.view.private_monsters.values()}, {81014, 81015, 81016})
        self.task['state'] = 2
        story_monsters.reconcile(self.world, again)
        self.assertFalse(again.view.private_monsters)
