"""Table-backed boss drops in a temporary SQLite world with no listener."""
import asyncio
from dataclasses import replace
from math import nextafter
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from generated import common_pb2 as pb
from hjyy.app import Server
from hjyy.config import Config
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.protocol.prop_codec import encode
from hjyy.services import battle_hits, battle_rewards as rewards
from hjyy.services.battle_math import Hit
from hjyy.services.combat import Cast
from hjyy.services.monsters import refresh
from hjyy.services.runtime import World
from hjyy.services.tables import TableError
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.services.team_contract import Event
from hjyy.storage.models import Character
from hjyy.sync.schema import View
from tests.e2e.world_case import transfer_for_test


class BattleRewards(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        config = replace(Config.for_test(Path(temp.name)), framework=True, catalog_items=True,
                         auto_chapter=True, travel_checks=True, spaceno=74, id_format='base64')
        self.app = Server(config)
        self.app.gaps = Mock()
        await self.app.db.open()
        self.addAsyncCleanup(self.app.db.close)
        await self.app.db.enable_properties()
        self.world = self.app.world = await asyncio.to_thread(World, self.app)
        self.teams = self.world.teams
        self.a = await self.login('一')
        self.pid = self.a.actor.entity.wire_id

    async def login(self, name):
        app, world, config = self.app, self.world, self.app.config
        aid = await app.db.login(name)
        existing = await app.db.characters(aid, config.server_id)
        if not existing:
            char = Character(new_id(), name, 1, 1, 1, {}, 74, config.spawn, config.yaw, 1)
            await app.db.create(aid, config.server_id, char, encode({}).SerializeToString())
        else:
            char, = existing
        avatar = app.entity('Avatar', char.id)
        session = SimpleNamespace(app=app, session_id=str(avatar.guid), entity=avatar, char=char,
                                  state='IN_GAME', is_simulator=False, missing_maps=set(), log=Mock(),
                                  reply=AsyncMock(), conn=SimpleNamespace(
                                      send_batch=AsyncMock(), send=AsyncMock(), abort=Mock()))
        player, delivery, _ = await world.prepare(session, char, avatar)
        player.actor.properties.sent(delivery)
        world.players[avatar.guid] = player
        app.space.occupants[char.id] = char
        self.teams.online(player)
        return player

    def logout(self, player):
        self.teams.offline(player)
        self.world.players.pop(player.actor.guid)
        self.app.space.occupants.pop(player.session.char.id)
        player.view.release()

    async def visit(self, player, scene=2096):
        await transfer_for_test(self.world, player, scene)
        async with player.lock:
            self.world.visits.landed(player)
            await player.combat.tick(player)

    async def spawn(self):
        self.teams.create(self.pid, 5)
        await self.visit(self.a)
        self.mob = self.world.monsters[2096, 1]
        self.record = self.world.reward_encounters[self.world.visits.instances[2096]]
        self.secret = self.record.secret

    def bag(self, player):
        return player.actor.properties.snapshot_root(NORMAL_BAG, View.STORE)

    async def lethal(self, player):
        # Supply a completed damage calculation to isolate the kill transaction.
        # No change to the table, actual spawn HP or drop chance.
        tw, mob = self.world.tw, self.mob
        skill = tw.get('skill', '101_1')
        cast = Cast(skill, tw.get('skill_dmg', '101_1'), 101, 1, player.view.epoch,
                    mob.entity.wire_id, 0)
        point = tw.get('hit_points', '101_1_10101')
        hit = Hit(mob.body.attrs['HP'], False, False, False)
        async with player.lock:
            with patch.object(battle_hits, 'calculate', return_value=hit):
                return await battle_hits.strike(self.world, player, [mob], cast, point, time.time())

    async def test_natural_placement_teams_scene_and_debug_replacement(self):
        await self.visit(self.a)
        self.assertFalse(self.world.monsters)
        await self.visit(self.a, 74)
        await self.spawn()
        self.assertEqual((self.mob.template, self.mob.body.attrs['HP']), (19357, 3938400))
        self.assertEqual(self.secret, rewards.Secret(3, 3166924, 0.1))
        await self.visit(self.a, 74)
        await self.visit(self.a)
        self.assertIs(self.world.monsters[2096, 1], self.mob)
        del self.world.monsters[2096, 1]
        await rewards.arrive(self.world, self.a)
        self.assertFalse(self.world.monsters)
        other = self.mob.body.point.create(self.app)
        self.world.monsters[2096, 1] = other
        self.assertIsNone(rewards.participation(self.world, self.a, other))
        self.assertIsNone(rewards.participation(self.world, self.a, self.mob))

    async def test_wire_bag_insert_and_boss_hp_precede_death_event(self):
        await self.spawn()
        await self.world.relocate(self.a, ['monster:1'])
        async with self.a.lock:
            await self.world.flush_owner(self.a)
        with patch.object(rewards, 'random', return_value=0.):
            await self.lethal(self.a)
        (frames,), _ = self.a.session.conn.send_batch.call_args
        props, died = {}, None
        for i, (code, payload) in enumerate(frames):
            if code == GATE_CLIENT['update_aoi_props']:
                frame = pb.AoiProp.FromString(payload)
                props[frame.guid] = i, frame.props
            elif code == GATE_CLIENT['entity_method']:
                msg = pb.AreaMessage.FromString(payload)
                if msg.guid == self.mob.guid and msg.method.md5 == b'rpc_sync':
                    died = i
        owner_index, updates = props[self.a.actor.guid]
        boss_index, hp = props[self.mob.guid]
        self.assertLess(max(owner_index, boss_index), died)
        self.assertTrue(any(p.name.svalue == b'HP' and p.value.ivalue == 0 for p in hp))
        changes = {p.name.svalue: p for p in updates
                   if [k.svalue for k in p.path] == [NORMAL_BAG.encode()]}
        self.assertEqual(changes.pop(b'count').value.ivalue, 1)
        ((iid, insert),) = changes.items()
        self.assertEqual(insert.oper, 10)
        item = {p.name.svalue: p.value for p in insert.dict.item}
        self.assertEqual(item[b'ID'].svalue, iid)
        self.assertEqual((item[b'No'].ivalue, item[b'wc'].ivalue, item[b'index'].ivalue), (3166924, 1, 0))
        self.assertFalse(await self.app.db.pending(self.a.session.char.id))

    async def test_invalid_or_unloaded_placement_is_never_a_secret_drop(self):
        original = self.world.tw
        for table, key, change in (
                ('scene_info', 2096, {'level_min': original.get('scene_info', 2104)['level_min']}),
                ('spaces.s2096.monster', 1, {'is_loaded': 0}),
                ('tianjimilu_miwen_condition', 42, {'target_monster_id': 3061}),
                ('tianjimilu_miwen_condition', 42, {'monster_percentage': float('nan')}),
                ('tianjimilu_miwen_base', 42, {'secret_item_id': 3166923}),
                ('tianjimilu_miwen_stuff', 3166924, {'secret_id': 40})):
            with self.subTest(table=table, key=key, change=change):
                def get(name, number):
                    row = original.get(name, number)
                    return dict(row, **change) if (table, key) == (name, number) else row
                with self.assertRaises(TableError):
                    rewards.load(SimpleNamespace(get=get))

        self.teams.create(self.pid, 5)
        err = TableError('tianjimilu_miwen_condition', 42)
        with patch.object(rewards, 'load', side_effect=err) as load:
            await self.visit(self.a)
            await rewards.arrive(self.world, self.a)
        load.assert_called_once_with(self.world.tw)
        self.app.gaps.error.assert_called_once_with(err, self.a.session)
        self.assertFalse(self.world.monsters)

    async def test_miss_after_exact_boundary_never_reopens_on_return(self):
        await self.spawn()
        with patch.object(rewards, 'random', return_value=self.secret.chance) as roll:
            await self.lethal(self.a)
        roll.assert_called_once_with()
        self.assertFalse(list(item_entries(self.bag(self.a))))
        refresh(self.world, self.mob.body.died + self.mob.body.point.corpse_time)
        await self.visit(self.a, 74)
        await self.visit(self.a)
        self.assertFalse(self.world.monsters)

    async def test_commit_before_lost_notification_rejoin_and_idempotent_retry(self):
        await self.spawn()
        self.a.session.conn.send_batch.side_effect = ConnectionError
        with patch.object(rewards, 'random', return_value=nextafter(self.secret.chance, 0)) as roll:
            with self.assertRaises(ConnectionError):
                await self.lethal(self.a)
        roll.assert_called_once_with()
        self.assertIsNotNone(self.mob.body.died)
        self.assertFalse(self.mob.body.resolving)
        receipt, = await self.app.db.pending(self.a.session.char.id)
        self.assertEqual(receipt.operation, 'kill:' + self.mob.entity.wire_id.hex())
        self.logout(self.a)
        again = await self.login('一')
        self.assertNotIn(NORMAL_BAG, again.actor.properties.snapshot(View.OBSERVER))
        ((iid, entry),) = item_entries(self.bag(again))
        self.assertEqual((entry['No'], entry['wrap_count']), (3166924, 1))
        replay = await self.world.change(again.actor.guid, receipt.operation,
                                         lambda _: self.fail('replayed'))
        self.assertEqual(replay, receipt)
        self.assertEqual(dict(item_entries(self.bag(again))), {iid: entry})
        await self.visit(again)
        self.assertIsNone(rewards.participation(self.world, again, self.mob))
        self.assertEqual(self.world.reward_encounters[self.world.visits.instances[2096]], self.record)

    async def test_full_bag_retry_and_failed_inventory_mutation_keep_one_roll(self):
        await self.spawn()
        inventory = self.world.normal_items
        hp = self.mob.body.attrs['HP']

        def fill(data):
            inventory.grant(data, 3166923, inventory.slots)
            return b'fill'

        def free(data):
            bag = data[NORMAL_BAG]
            del bag[next(iter(item_entries(bag)))[0]]
            return b'free'

        await self.world.change(self.a.actor.guid, 'fill', fill)
        with patch.object(rewards, 'random', return_value=0.) as roll:
            self.assertEqual(await self.lethal(self.a), 'reward_capacity')
            self.assertIsNone(self.mob.body.died)
            self.assertEqual(self.mob.body.attrs['HP'], hp)
            await self.world.change(self.a.actor.guid, 'free', free)
            original = self.bag(self.a)

            def fail_after_grant(_, data, item, amount):
                inventory_grant(data, item, amount)
                raise RuntimeError('injected rollback')

            inventory_grant = inventory.grant
            with patch.object(type(inventory), 'grant', fail_after_grant):
                with self.assertRaisesRegex(RuntimeError, 'injected rollback'):
                    await self.lethal(self.a)
            self.assertEqual(self.bag(self.a), original)
            self.assertFalse(self.mob.body.resolving)
            self.assertIsNone(self.mob.body.died)
            self.assertEqual(self.mob.body.attrs['HP'], hp)
            self.logout(self.a)
            again = await self.login('一')
            await self.visit(again)
            self.assertIs(self.world.monsters[2096, 1], self.mob)
            await self.lethal(again)
        roll.assert_called_once_with()
        self.assertIsNotNone(self.mob.body.died)
        self.assertEqual(sum(v['No'] == 3166924 for _, v in item_entries(self.bag(again))), 1)

    async def test_already_held_or_unlocked_does_not_roll(self):
        await self.spawn()
        inventory = self.world.normal_items

        def grant(data):
            inventory.grant(data, self.secret.item, 1)
            return b'held'

        with patch.object(rewards, 'random') as roll:
            self.assertEqual(rewards.outcome(self.record, self.bag(self.a), {3: {42: 1}}), 'unlocked')
            await self.world.change(self.a.actor.guid, 'preexisting', grant)
            original = self.bag(self.a)
            await self.lethal(self.a)
            self.assertEqual(self.bag(self.a), original)
        roll.assert_not_called()

    async def test_later_solo_team_cannot_inherit_first_players_encounter(self):
        await self.spawn()
        self.logout(self.a)
        b = await self.login('二')
        self.teams.create(b.actor.entity.wire_id, 5)
        await self.visit(b)
        self.assertIs(self.world.monsters[2096, 1], self.mob)
        self.assertEqual(self.record.owner, self.pid)
        with patch.object(rewards, 'random') as roll:
            await self.lethal(b)
        roll.assert_not_called()
        self.assertTrue(self.record.contested)
        self.assertFalse(list(item_entries(self.bag(b))))

    async def test_two_arrivals_share_one_spawn_bound_to_the_first_eligible_team(self):
        b = await self.login('二')
        await self.visit(self.a)
        await self.visit(b)
        for pid in (self.pid, b.actor.entity.wire_id):
            self.teams.create(pid, 5)
        with patch.object(rewards, 'load', wraps=rewards.load) as load:
            await asyncio.gather(rewards.arrive(self.world, self.a), rewards.arrive(self.world, b))
        load.assert_called_once_with(self.world.tw)
        mob = self.world.monsters[2096, 1]
        encounter = rewards.participation(self.world, self.a, mob)
        self.assertEqual((encounter.owner, encounter.team), (self.pid, self.teams.by_member[self.pid].tid))
        self.assertFalse(encounter.contested)

    async def test_disband_and_recreate_cannot_restore_eligibility(self):
        await self.spawn()
        self.teams.leave(self.teams.by_member[self.pid], self.pid, Event.LEAVE)
        self.teams.create(self.pid, 5)
        self.assertNotEqual(self.record.team, self.teams.by_member[self.pid].tid)
        with patch.object(rewards, 'random') as roll:
            await self.lethal(self.a)
        roll.assert_not_called()
        self.assertTrue(self.record.contested)

    async def test_no_initial_party_or_debug_monster_rewards(self):
        b = await self.login('二')
        other = b.actor.entity.wire_id
        self.teams.create(self.pid, 5)
        team = self.teams.by_member[self.pid]
        self.teams.join(team, other, Event.ACCEPT)
        await self.visit(self.a)
        self.assertFalse(self.world.monsters)
        mob = await self.world.spawn_monster(2096, 1)
        self.teams.leave(team, other, Event.LEAVE)
        await rewards.arrive(self.world, self.a)
        self.assertIsNone(rewards.participation(self.world, self.a, mob))
        self.assertFalse(self.world.reward_encounters)

    async def test_other_player_attack_uses_real_formula_and_taints_encounter_after_logout(self):
        await self.spawn()
        b = await self.login('二')
        await self.visit(b)
        tw = self.world.tw
        await self.world.relocate(b, ['monster:1'])
        async with b.lock:
            await self.world.flush_owner(b)
            target = self.mob.entity.wire_id
            self.assertIn(self.mob.guid, b.view.members)
            now = time.time()
            b.combat.cast = Cast(tw.get('skill', '101_1'), tw.get('skill_dmg', '101_1'), 101, 1,
                                 b.view.epoch, target, now + 1)
            data = [101, 10101, [], 0., [[target]], target]
            self.assertIsNone(await battle_hits.report(self.world, b, [2, data, {}], now))
        self.assertIn(b.actor.guid, self.mob.body.hate)
        self.assertTrue(self.record.contested)
        self.logout(b)
        with patch.object(rewards, 'random') as roll:
            await self.lethal(self.a)
        roll.assert_not_called()

    async def test_assistance_blocks_owner_but_self_heal_does_not(self):
        await self.spawn()
        b = await self.login('二')
        await self.visit(b)
        self.a.combat.in_battle = True
        rewards.assisted(self.world, self.a, self.a)
        self.assertFalse(self.record.contested)
        rewards.assisted(self.world, b, self.a)
        self.assertTrue(self.record.contested)
