"""TW 63.1.1.79. Two loopback clients share a visit but fight in separate rooms.

Team creation and invitation follow team_handler:74 and team_invite_handler:45,78.
The vote follows imp_space:229 and dungeon_large_scale_enter_apply:1135.
Room selection and return follow npc_func:955–957,980–982 and instance_service:166–196.
Both loadouts are prepared before forming the team. During play only the
ordinary timers touch the server. All decisions use the received packets.
"""
import asyncio
from contextlib import closing
import json
import math
import sqlite3
from unittest.mock import patch

from hjyy.protocol.entity_id import IdCodec
from hjyy.services import dungeon, dungeon_flow, level_cap
from hjyy.sync.store import _unpack
from tests.e2e.support import OfflineTest
from tests.integration import test_dungeon_playable_all15 as solo
from tests.integration.dungeon_character import SCHOOL, prepare_character
from tests.integration.dungeon_wire import Phone
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import read_prop


class MemberPhone(Phone):
    def _handle(self, method, msg):
        super()._handle(method, msg)
        if method in (11, 13) and msg.method.md5 == b'rpc_start_fuben_vote':
            self.inbox.append(('rpc_start_fuben_vote', read_prop(msg.param)))


class PartyPlay(OfflineTest):
    """Reuse the solo driver's operations without inheriting its 15 test cases."""
    asyncSetUp = solo.Playable.asyncSetUp
    scene = 2050

    def controller(self, phone):
        role = solo.Playable()
        role.root, role.server, role.world = self.root, self.server, self.world
        role.audit = self.audit
        role.scene, role.tw, role.clock = self.scene, self.tw, self.clock
        role.trace, role.debug_battle = self.trace, self.debug_battle
        role.model, role.model_id = self.model, self.model_id
        role.run_speed, role.danger = self.run_speed, self.danger
        role.peer, role.viewer = phone, self.world.players[phone.raw.entity.guid]
        role.reset_controls()
        role.step = self.step
        return role

    async def step(self, seconds=0):
        # Advance a single game clock. Service both clients before another
        # action so that the idle player also receives damage and movies.
        for role in self.party:
            await solo.Playable.step(role, seconds if role is self.leader else 0)
            # PlayerAvatar.on_transform_updated(pos, yaw): a shared event
            # relocates even the idle member. Confirm the received pose
            # before the next clock advance, without waiting for a walk.
            phone = role.peer
            if len(phone.transforms) > getattr(role, 'confirmed_transforms', 0):
                pos, yaw = phone.transforms[-1]
                await phone.pose(pos, yaw, moving=False)
                await phone.barrier()
                role.confirmed_transforms = len(phone.transforms)

    async def prepare_member(self):
        client = await self.client().__aenter__()
        await client.login(self.config.users[1])
        school = self.tw.get('school_show', SCHOOL)
        with patch.dict(CHARACTER, school=SCHOOL, body_type=school['bodytype'][0]):
            pid = await client.create('观澜少侠')
        await client.enter(pid)
        phone = MemberPhone(client)
        self.addAsyncCleanup(phone.close)
        phone.now = lambda: self.clock.elapsed
        await self.world.change(client.entity.guid, 'dungeon_role',
                                lambda state: prepare_character(state, self.world))
        await phone.wait_for(lambda: phone.props['base']['level'] == level_cap.HARD_CAP,
                             desc='second loadout')
        return phone

    async def enter_together(self):
        leader, member = self.leader.peer, self.member.peer
        self.start_map = leader.raw.map_no
        self.assertEqual(member.raw.map_no, self.start_map)
        ids = [leader.raw.entity.id, member.raw.entity.id]
        self.assertNotEqual(*ids)
        await leader.call('team_create', self.tw.get('instance_guide', self.scene)['member_limit'])
        await leader.call('team_invite', ids[1], self.config.server_id)
        await leader.barrier()
        await member.call('team_deal_invite', ids[0], '0', {})
        for phone in (leader, member):
            await phone.wait_for(lambda: [pid for pid in phone.props['team']['members'] if pid] == ids,
                                 desc='two-member party')
        await leader.call('apply_enter_space', self.scene, b'', {})
        vote, = await member.wait_rpc('rpc_start_fuben_vote')
        await member.call('rpc_fuben_vote_result', vote, 'a')
        for role in self.party:
            await role.arrive(self.scene)
            p = role.peer
            self.assertIn(self.scene, p.space['fuben_info'])
            self.assertIn(p.space['quest_no'], role.rows('quest'))
            self.assertEqual(p.props['attr']['HP'], p.props['attr']['HP_MAX'])
            self.assertEqual(p.receipts['rpc_start_fuben_vote'], 1)
        self.space_id = leader.raw.space_id
        self.assertEqual(member.raw.space_id, self.space_id)
        await self.leader.jump()
        await leader.call('rpc_change_current_task',
                          [leader.props.get('tasks_data', {}).get('current_task_id', b''), b'dungeon'])
        await leader.call('bot_leader_start')
        await leader.barrier()
        await self.step(.1)
        self.assertTrue(leader.order)

    async def visit_rooms(self, params):
        # The member has the same selector on their wire and walks from the
        # first boss arena to the NPC, without claiming the leader's bot.
        self.assertEqual(self.leader.peer.raw.map_no, self.scene)
        serial = params['npc_sid']
        selector = self.leader.rows('npc')[serial]
        choices = []
        for role in self.party:
            npc = next(e for e in role.peer.entries.values() if e.kind in ('Npc', 'BattleNpc')
                       and e.serial == serial and e.number == selector['npc_no'])
            choices.append(npc.wire)
            if role is self.member:
                self.assertTrue(await role.walk(npc.xyz))
        self.assertEqual(*choices)
        room_ids = []
        for role in self.party:
            await solo.Playable.dialogue(role, params)
            p = role.peer
            self.assertIn(p.raw.map_no, self.tw.get('scene_info', self.scene)['child_ins_no'])
            self.assertEqual(p.raw.space_id, self.space_id)
            room_ids.append(p.raw.map_no)
        self.assertNotEqual(*room_ids)
        self.leader.note('party rooms', room_ids)
        targets = []
        for role in self.party:
            table = role.rows('monster')
            p = role.peer
            mobs = [e for e in p.entries.values() if e.kind == 'Monster']
            self.assertEqual(len(mobs), 5)
            self.assertEqual({m.serial: m.number for m in mobs},
                             {n: row['monster_no'] for n, row in table.items() if row['is_loaded']})
            self.assertTrue(all(m.hp == m.data['attr']['HP_MAX'] > 0 for m in mobs))
            targets.append({m.wire for m in mobs})
        self.assertTrue(targets[0].isdisjoint(targets[1]))
        # Take turns acting on each phone's own live targets and cooldowns.
        before = [role.tid for role in self.party]
        for _ in range(120):
            for role, ids in zip(self.party, targets):
                if alive := role.peer.living(ids):
                    await role.fight(alive)
            if all(ids <= role.peer.kills for role, ids in zip(self.party, targets)):
                break
        for i, role in enumerate(self.party):
            p = role.peer
            self.assertGreater(role.tid, before[i])
            self.assertIn(role.stamped, targets[i])
            self.assertLessEqual(targets[i], p.kills & p.hits.keys())
            self.assertTrue(targets[1 - i].isdisjoint(e[-1] for e in p.created))
            self.assertEqual(p.receipts['rpc_space_wanfa_yesu_enter_house_back'], 1)
            gate, = [e for e in p.entries.values() if e.kind in ('Npc', 'BattleNpc')
                     and self.tw.get('npcs', e.number).get('button_1_function') == 201]
            self.assertEqual(role.rows('npc')[gate.serial]['npc_no'], gate.number)
            self.assertTrue(await role.walk(gate.xyz))
            await solo.Playable.dialogue(role, dict(npc_sid=gate.serial))
            self.assertEqual((p.raw.map_no, p.raw.space_id), (self.scene, self.space_id))
        await self.step(.1)
        for a, b in (self.party, self.party[::-1]):
            self.assertIn(b.peer.raw.entity.id, {e.wire for e in a.peer.entries.values()})

    def check_rewards(self, bosses):
        database = self.config.database.resolve()
        self.assertTrue(database.is_relative_to(self.root.resolve()))
        space = self.space_id.hex()
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
            for role in self.party:
                p = role.peer
                owner = IdCodec(self.config.id_format).parse(p.raw.entity.id)
                doc, = db.execute('SELECT document FROM sync_state WHERE entity=?', (owner,)).fetchone()
                state = _unpack(json.loads(doc))
                self.assertEqual(state['instance_data']['finished_inst_no'][self.scene],
                                 p.props['instance_data']['finished_inst_no'][self.scene])
                for boss in bosses:
                    key = dungeon.counter_key(self.tw, self.scene, boss)
                    self.assertEqual(state['drop_ascrip_data']['num_map'][key], 1)
                payouts = db.execute("SELECT operation, delivered FROM sync_results WHERE entity=? "
                                     "AND (operation LIKE 'dungeon:boss:%' OR operation LIKE 'dungeon:clear:%')",
                                     (owner,)).fetchall()
                expected = [(f'dungeon:boss:{space}:drop_{n}', 1) for n in bosses]
                self.assertCountEqual(payouts, [*expected, (f'dungeon:clear:{space}', 1)])
                mail, = db.execute("SELECT count(*) FROM character_emails WHERE source='dungeon' "
                                   "AND character_id=? AND idempotency_key=?",
                                   (owner.hex(), f'dungeon:{space}:{owner.hex()}:clear')).fetchone()
                self.assertEqual(mail, 1)

    async def finish_together(self):
        bosses = self.tw.get('fuben_rewards', self.scene)['boss_no']
        self.assertEqual(len(bosses), 3)
        end, = (n for n, row in self.leader.rows('event').items() if row['No'] == dungeon_flow.OVER)
        countdown = f'forsee_space_events_{end}'
        await self.step(.1)
        for role in self.party:
            p = role.peer
            self.assertEqual(p.take('rpc_instance_get_email_reward'), [[self.scene]])
            self.assertGreater(p.props['instance_data']['finished_inst_no'][self.scene], 0)
            self.assertIn(countdown, p.space)
            self.assertEqual(set(p.stages), set(role.rows('quest')))
            for n, row in role.rows('event').items():
                if row.get('tele_des') is not None:
                    self.assertEqual(p.events.count(n), 1)
                    self.assertTrue(any(math.dist(xyz, row['tele_des']) < .01 for xyz, _ in p.transforms))
            role.verify_fights(bosses)
            for number in bosses:
                wire, = (w for scene, kind, _, no, w in p.created
                         if scene == self.scene and kind == 'Monster' and no == number)
                hp, maximum = self.member.peer.initial_hp[wire]
                self.assertEqual(hp, maximum)
                self.assertGreater(hp, 0)
        self.assertFalse(self.member.peer.actions)
        timer = self.leader.peer.space[countdown]
        # Quit on receipt of OVER, before the subsequent eviction tick.
        await solo.Playable.step(self.leader, timer['time'] + timer['delay'] - self.clock.time() + .05)
        for role in self.party:
            await role.peer.wait_for(lambda: role.peer.space.get(f'space_events_{end}') == end,
                                     desc='party OVER')
        await asyncio.gather(*(role.peer.call('apply_quit_space') for role in self.party))
        for role in self.party:
            await role.arrive(self.start_map)
            self.assertNotIn('quest_no', role.peer.space)
            self.assertFalse(role.peer.space.get('fuben_info'))
            self.assertFalse(role.peer.props['space_data'].get('fuben_info'))
            self.assertEqual(role.peer.receipts['rpc_instance_get_email_reward'], 1)
            role.note('party clear', role.tid, 'casts', len(role.peer.kills), 'kills observed')
        self.check_rewards(bosses)
        self.assertEqual(self.server.counters['rejected_moves'], 0)
        self.assertEqual(self.server.counters['position_corrections'], 0)
        self.assertFalse(self.audit.rejections)
        self.assertEqual(self.audit.events['skill_begin'], sum(role.tid for role in self.party))

    async def test_2050_two_players_separate_rooms_and_shared_clear(self):
        self.leader = self.controller(self.peer)
        self.member = self.controller(await self.prepare_member())
        self.party = self.leader, self.member
        self.leader.dialogue = self.visit_rooms
        await self.enter_together()
        await self.leader.drive(self.scene)
        await self.finish_together()
