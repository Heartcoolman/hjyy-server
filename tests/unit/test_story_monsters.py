"""Only the prologue's task owner can see or interact with a task spawn."""
import asyncio
from itertools import count
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from hjyy.entities.avatar_members import imp_tasks
from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.services import chapter_rules as rules, story_monsters
from hjyy.services.battle_hits import _targets
from hjyy.services.battle_range import collision_radius, facing
from hjyy.services.combat import Cast, _visible_target, visible
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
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

    def wave(self, number):
        player = self.player()
        self.task['No'] = number
        story_monsters.reconcile(self.world, player)
        monsters = {}
        for (_, no), mob in player.view.private_monsters.items():
            player.view.members[mob.guid] = SimpleNamespace(actor=mob)
            monsters[no] = mob
        return player, monsters

    def test_15238_android_stop_point_and_strict_cast_boundaries(self):
        owner, mobs = self.wave(15238)
        body, target = owner.actor.body, mobs[81013]
        attack = self.tw.get('skill', '101_1')
        self.assertEqual(collision_radius(self.tw, target), 1)
        x, y, z = target.body.position
        edge = x - attack['attack_distance_horizontal'] - collision_radius(self.tw, target)
        top, bottom = attack['attack_distance_vertical']
        for position, allowed in (
            ((396.6138610839844, 62.16825866699219, 385.2635803222656), True),
            ((397.5899, 62.0717, 384.0459), True),
            ((edge, y, z), False),
            ((x - attack['chase_distance_horizontal'], y, z), False),
            ((x, y - top, z), False),
            ((x, y - bottom, z), False),
        ):
            with self.subTest(position=position):
                body.position = position
                self.assertEqual(_visible_target(self.world, owner, target.entity.wire_id, attack), allowed)

    def test_15238_camera_end_only_persists_owner_flag_once(self):
        name = 'rpc_task_finish_show_monster'
        self.assertIn(name, imp_tasks.ROUTES)
        method = imp_tasks.ROUTES[name]
        self.assertEqual((method.arity, method.requires), ((1,), 'catalog'))
        player, mobs = self.wave(15238)
        entity = self.world.app.entity('Avatar', new_id())
        props = Properties(entity.guid, CATALOG, LIVE_VERSION, {'tasks_data': {self.tid: self.task}})
        player.actor.properties = props
        player.pending, player.lock = False, asyncio.Lock()
        session, app = player.session, self.world.app
        session.app, session.entity, session.state, session.log = app, entity, 'IN_GAME', Mock()
        app.world, app.gaps, app.db = self.world, Mock(), AsyncMock()
        self.world.players = {entity.guid: player}
        self.world.flush_owner = AsyncMock()

        async def commit(owner, operation, apply):
            self.assertTrue(owner.lock.locked())
            with props.edit() as draft:
                return apply(draft)

        self.world.change_locked = commit
        tid = self.tid.encode()

        async def exercise():
            await method.handler(session, name, (new_id().hex().encode(),))
            player.actor.body.spaceno = 5
            await method.handler(session, name, (tid,))
            player.actor.body.spaceno = 74
            members, player.view.members = player.view.members, {}
            await method.handler(session, name, (tid,))
            self.assertEqual(props.revision, 0)
            player.view.members = members
            await method.handler(session, name, (tid,))
            await method.handler(session, name, (tid,))

        asyncio.run(exercise())
        self.assertEqual(props.revision, 1)
        app.db.delivered.assert_awaited_once()
        self.world.flush_owner.assert_awaited_once()
        self.assertNotIn('tasks_data', props.snapshot(View.OBSERVER))
        for view in (View.OWNER, View.STORE):
            item = props.snapshot_root('tasks_data', view)[self.tid]
            self.assertEqual(item, dict(self.task, finish_monster_show=True))
        row = self.tw.get('tasks', 15238)
        rules.validate(self.tw, item, row)
        self.assertEqual(list(rules.missing(self.tw, row, item)), [rules.KILLS])
        self.assertEqual(set(mobs), set(row['kill_special_monsters_no']))

    def test_15256_multi_hit_geometry_at_android_navigation_stop(self):
        owner, mobs = self.wave(15256)
        owner.actor.body.position = (337.446533203125, 76.17986297607422, 417.9350280761719)
        owner.actor.body.yaw = -0.4402867555618286
        target = mobs[81012]
        locked = target.entity.wire_id
        entries = {n: [m.entity.wire_id] for n, m in mobs.items()}

        def check(no, cue, rows):
            skill = self.tw.get('skill', f'{no}_1')
            yaw = facing(owner.actor, target, skill)
            self.assertAlmostEqual(yaw, owner.actor.body.yaw, places=5)
            cast = Cast(skill, None, skill.get('main_skill', no), 1, 1, locked, 0, yaw=yaw)
            point = self.tw.get('hit_points', f'{no}_1_{cue}')
            return _targets(self.world, owner, cast, point, rows, locked)

        for no, cue in [(101, 10101), (102, 10201), *[(115, i) for i in range(11501, 11506)]]:
            with self.subTest(skill=no, cue=cue):
                hits = check(no, cue, list(entries.values()))
                self.assertEqual({mob.template for mob in hits}, {81017, 81018, 81019, 81012})
                self.assertEqual(check(no, cue, [entries[81020]]), 'hit_outside_area')
        # 11506 is centred on the boss. Yunmeng 321 moves the area forward,
        # so the locked entity may be absent from an otherwise valid hit list.
        self.assertEqual(len(check(115, 11506, list(entries.values()))), 5)
        self.assertEqual(check(321, 32103, [entries[81018]]), [mobs[81018]])
        self.assertEqual(check(321, 32104, [entries[81018]]), 'hit_outside_area')
        self.assertEqual(check(101, 10101, [entries[81012]] * 2), 'invalid_hit_id')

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

    def test_deck_mobs_notice_chase_and_strike_before_first_hit(self):
        for task in (15238, 15256, 15244):
            player, mobs = self.wave(task)
            player.pending = False
            player.view.scene_loaded = True
            player.combat = SimpleNamespace(dead=False, effects={})
            player.actor.guid = 100
            self.world.players = {player.actor.guid: player}
            for no, mob in mobs.items():
                with self.subTest(task=task, monster=no):
                    body = mob.body
                    x, y, z = body.position
                    sight = body.point.template['sight_range']
                    player.actor.body.position = (x + sight + 1, y, z)
                    body.notice(player, mob, 100)
                    self.assertFalse(body.hate)
                    player.actor.body.position = (x + sight, y, z)
                    member = player.view.members.pop(mob.guid)
                    body.notice(player, mob, 100)
                    self.assertFalse(body.hate)
                    player.view.members[mob.guid] = member
                    player.view.private_monsters.pop((self.tid, no))
                    body.notice(player, mob, 100)
                    self.assertFalse(body.hate)
                    player.view.private_monsters[self.tid, no] = mob
                    player.view.scene_loaded = False
                    body.notice(player, mob, 100)
                    self.assertFalse(body.hate)
                    player.view.scene_loaded = True
                    body.notice(player, mob, 100)
                    self.assertEqual(body.hate, {player.actor.guid: 0})
                    self.assertFalse(body.advance(self.world, player, mob, 101))
                    self.assertEqual(body.target, player.actor.entity.wire_id)
                    self.assertAlmostEqual(body.position[0] - x, 5)
                    self.assertFalse(body.advance(self.world, player, mob, 102))
                    self.assertFalse(body.advance(self.world, player, mob, 103))
                    self.assertTrue(body.advance(self.world, player, mob, 104))
                    events = list(mob.stream.since(0, own=False))
                    self.assertEqual([(e.number, e.data) for e in events], [
                        (sync_event('ChangePos'), dict(pos=list(body.position), yaw=body.yaw))])
                    body.advance(self.world, player, mob, 105)
                    self.assertEqual(mob.stream.cursor, events[0].serial)
                    player.combat.dead = True
                    body.advance(self.world, player, mob, 110)
                    player.combat.dead = False
                    self.assertEqual(body.position, body.point.location.position)
                    self.assertEqual([e.data for e in mob.stream.since(events[0].serial, own=False)],
                                     [dict(pos=list(body.position), yaw=body.point.location.yaw)])
                    self.assertNotIn('run_move_speed', self.tw.get('monsters', no))

    def test_jindao_notices_before_hit_and_follows_owner_outside_melee(self):
        for task, no in ((50607, 81022), (15248, 81023)):
            with self.subTest(task=task):
                player, mobs = self.wave(task)
                mob = mobs[no]
                body = mob.body
                player.pending = False
                player.combat = SimpleNamespace(dead=False, effects={})
                player.actor.guid = 100
                self.world.players = {player.actor.guid: player}
                x, y, z = body.position
                player.actor.body.nickname = '测试角色'
                player.actor.body.position = (x + 15, y, z)
                player.view.scene_loaded = False
                body.notice(player, mob, 99)
                self.assertFalse(body.hate)
                player.view.scene_loaded = True
                body.notice(player, mob, 100)
                self.assertIn(player.actor.guid, body.hate)
                self.assertFalse(body.advance(self.world, player, mob, 101))
                self.assertEqual(body.target, player.actor.entity.wire_id)
                self.assertEqual(mob.properties.snapshot(View.OBSERVER)['combat']['max_aggro_entity_name'],
                                 player.actor.body.nickname)
                self.assertAlmostEqual(body.position[0], x + 5)
                self.assertFalse(body.advance(self.world, player, mob, 102))
                self.assertTrue(body.advance(self.world, player, mob, 103))
                self.assertEqual(body.point.attack[0]['id'], 300401)
                self.assertEqual(body.attrs['HP_MAX'], 600000)
                player.actor.body.position = (x + 26, y, z)
                self.assertFalse(body.advance(self.world, player, mob, 106))
                self.assertFalse(body.hate)
                self.assertEqual(body.position, (x, y, z))
                self.assertEqual(mob.properties.snapshot(View.OBSERVER)['combat']['max_aggro_entity_name'], '')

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
