"""TW 63.1.1.79 server-only draft. Fresh accounts and loopback TCP, disposable SQLite."""
import asyncio
from dataclasses import replace
import math
from random import Random
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import coach, combat, draft_policy, formula, kill_rewards
from hjyy.services.tw_contracts import sync_event
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback
from tests.simulator.protocol import read_prop


class FieldPeer(coop.Peer):
    def __init__(self, raw):
        self.positions = {}
        self.deaths = {}
        super().__init__(raw, raw.properties)

    def _handle(self, method, msg):
        super()._handle(method, msg)
        if method == 12 and msg.name == b'Monster':
            p = msg.props.pos.pos
            self.positions[msg.id] = (p.x, p.y, p.z)
        if method == 8:
            for move in msg.pos:
                self.positions[move.eid] = (move.pos.x, move.pos.y, move.pos.z)
        if method == 11 and msg.method.index == calculate_rpc_index('rpc_sync'):
            event, payload = read_prop(msg.param)
            if event == sync_event('Die'):
                self.deaths[msg.id] = payload[0]

    def group(self, number):
        return {eid: fields for kind, eid, fields in self.scene_objects.values()
                if kind == b'Monster' and fields['No'] == number}


class OpenWorld(Loopback):
    async def asyncSetUp(self):
        self.config = replace(self.config, framework=True, catalog_items=True, spaceno=8,
                              travel_checks=True, share_avatars=True, tick_seconds=.05)
        self.enterContext(patch.dict(coop.IDX_MAP, {calculate_rpc_index('sync_by_id'): 'sync_by_id'}))

    async def journey(self, serial, draft):
        self.config = replace(self.config, draft_kill_rewards=draft)
        await self.start()
        self.world = self.server.world
        self.tw = self.world.tw
        self.routes = self.server.avatar_members.current
        row = self.tw.get('spaces.s5.reservation', serial)
        station = min(coach.coaches(self.tw, 5),
                      key=lambda r: math.dist(r['position'], row['position']))
        dest, _ = coach.coach_stand_point(station)
        for index in range(2):
            raw = await self.client().__aenter__()
            try:
                self.assertEqual(await raw.login(self.config.users[index]), [])
                await raw.enter(await raw.create(('云渡', '观潮')[index]))
            except BaseException:
                await raw.__aexit__(None, None, None)
                raise
            peer = FieldPeer(raw)
            self.open_peers.append(peer)
            self.assertEqual((raw.map_no, peer.props['base']['level']), (8, 1))
        self.hero, self.other = self.open_peers
        self.assertFalse(self.world.monsters)

        async def travel(peer):
            # state_navigating._navigate_change_space_by_transport -> apply_enter_space.
            await peer.call('apply_enter_space', 5, b'', dict(position=list(dest),
                            call_from_client=True, not_has_map_change=True))
            await peer.wait_for(lambda: peer.raw.map_no == 5, desc='Jiangnan coach')
            await peer.confirm_arrival()
            self.assertLess(math.dist(peer.raw.xyz, dest), .01)
            self.assertFalse(peer.group(row['monsters_No'][0]))

        await asyncio.gather(*(travel(p) for p in self.open_peers))
        self.assertEqual(self.hero.raw.space_id, self.other.raw.space_id)
        await asyncio.gather(*(self.walk(p, row['position']) for p in self.open_peers))
        return row

    async def walk(self, peer, end):
        start = peer.raw.xyz
        role = self.world.players[peer.raw.entity.guid]
        length = math.dist(start, end)
        await peer.call('rpc_run_set_mode', 1)
        await peer.wait_for(lambda: peer.props['move_data']['run_mode'] == 1, desc='fast run')
        speed = peer.props['move_data']['speed']
        steps = math.ceil(length / (role.travel.limits.burst / 2))
        yaw = math.atan2(end[0] - start[0], end[2] - start[2])
        for i in range(1, steps + 1):
            await asyncio.sleep(length / steps / speed)
            xyz = [a + (b - a) * i / steps for a, b in zip(start, end)]
            await peer.raw.send(peer.raw.movement(*xyz, yaw=yaw, speed=speed))
        await peer.raw.send(peer.raw.movement(*end, yaw=yaw, speed=0))
        await peer.wait_for(lambda: math.dist(role.actor.body.position, end) < .01, desc='walk')
        self.assertFalse(peer.transforms)
        peer.raw.xyz = end

    async def swing(self, tid, eid):
        # skill_helper._sync_hit and hit_server.BehitPacked, using the target's wire ID.
        hero = self.hero
        xyz = list(hero.raw.xyz)
        x, _, z = hero.positions[eid]
        yaw = math.atan2(x - xyz[0], z - xyz[2])
        skill = self.tw.get('skill_panel', (hero.props['base']['school'], 0))['default_skill']
        self.assertEqual(skill, 101)
        reply = await self.rpc(hero, 'combat_skill_begin',
                               [yaw, xyz, b'', 0, eid, b'', 0, 1, skill, tid, [], b'', []],
                               back='rpc_combat_skill_begin_succ')
        self.assertEqual(reply, [dict(skill_tid=tid)])
        await hero.call('combat_hit', tid + 1, [skill, 10101, xyz, yaw, [[eid]], eid],
                        dict(client_hit_ts=0, discard_entities_data=[]))
        await self.keyword_call(hero, 'combat_skill_start_cd', skill_id=[skill])
        await hero.call('rpc_combat_skill_end', [skill, 0, tid + 1])
        for peer in self.open_peers:
            _, _, ((attack, ((hit, _),)),) = await peer.wait_rpc(
                'sync_by_id', lambda a: a[:2] == [hero.raw.entity.id, sync_event('BehitPacked')])
            self.assertEqual((attack[:2], hit[0]), ([101, b'101_1_10101'], eid))
            self.assertGreater(hit[4], 0)

    @staticmethod
    def balance(peer):
        base = peer.props['base']
        return base.get('gold', 0), base['exp']

    async def fight(self, row):
        number, = row['monsters_No']
        hero, other = self.open_peers
        for peer in self.open_peers:
            await peer.wait_for(lambda: len(peer.group(number)) == 3, desc='three monsters')
            self.assertEqual(len([f for _, f in peer.mob_creates if f['No'] == number]), 3)
            for wire, fields in peer.group(number).items():
                self.assertEqual(fields['serial_id'], row['serial_id'])
                self.assertTrue(fields['base']['from_reservation'])
                self.assertLessEqual(math.dist(peer.positions[wire], row['position']), row['refresh_radius'])
        original = set(hero.group(number))
        self.assertEqual(original, set(other.group(number)))
        self.assertEqual(len({hero.positions[eid] for eid in original}), 3)
        # Hit a non-central slot so a centre-only reward key cannot pass.
        eid = max(original, key=lambda k: math.dist(hero.positions[k], row['position']))
        start = hero.positions[eid]
        mob = hero.group(number)[eid]
        full = mob['attr']['HP_MAX']
        self.assertEqual(mob['attr']['HP'], full)
        self.assertFalse(mob['combat']['in_battle'])
        hp = hero.props['attr']['HP']
        spectator = self.balance(other)
        # A repeatable random stream keeps the first real attack from sometimes
        # killing a 12 HP target outright. The formula and both actors are unmodified.
        with patch.object(formula, 'random', Random(0)):
            await self.swing(1, eid)
            self.assertTrue(0 < mob['attr']['HP'] < full)
            await hero.wait_for(lambda: hero.props['attr']['HP'] < hp, desc='retaliation')
            for peer in self.open_peers:
                fields = peer.group(number)[eid]
                await peer.wait_for(lambda: fields['combat']['max_aggro_entity_id'] == hero.raw.entity.id,
                                    desc='attacker visible on monster')
                self.assertEqual(fields['combat']['max_aggro_entity_id'], hero.raw.entity.id)
                self.assertEqual(fields['attr']['HP'], mob['attr']['HP'])
                if row['serial_id'] == 11:
                    await peer.wait_for(lambda: peer.positions[eid] != start, desc='chase')
                    self.assertLess(math.dist(peer.positions[eid], row['position']),
                                    math.dist(start, row['position']))
            for tid in range(2, 6):
                await asyncio.sleep(self.tw.get('skill', '101_1')['cd'])
                await self.swing(tid, eid)
                if mob['attr']['HP'] == 0:
                    break
        for peer in self.open_peers:
            await peer.wait_for(lambda: eid in peer.deaths, desc='Die')
            attack, hit = peer.deaths[eid]
            self.assertEqual((attack[2], hit[0]), (hero.raw.entity.id, eid))
            self.assertEqual(peer.group(number)[eid]['attr']['HP'], 0)
        self.assertEqual(self.balance(other), spectator)
        for peer in self.open_peers:
            await peer.wait_for(lambda: eid in peer.destroyed and eid not in peer.group(number),
                                desc='corpse removal')
            self.assertEqual(set(peer.group(number)), original - {eid})
        self.assertEqual(row['refresh_time'], 60)
        # Only the battle clock advances. Both sockets rely on the usual watch loop.
        clock = SimpleNamespace(time=lambda: time.time() + row['refresh_time'], monotonic=time.monotonic)
        with patch.object(combat, 'time', clock):
            for peer in self.open_peers:
                await peer.wait_for(lambda: len(peer.group(number)) == 3, desc='respawn')
                new, = set(peer.group(number)) - original
                self.assertEqual(set(peer.group(number)), (original - {eid}) | {new})
                self.assertEqual(peer.positions[new], start)
                self.assertEqual(peer.group(number)[new]['attr'], dict(HP=full, HP_MAX=full))
            self.assertEqual(hero.group(number), other.group(number))

    async def test_jiangnan_11_kill_respawn_and_restart(self):
        row = await self.journey(11, True)
        self.assertEqual(row['monsters_No'], (10021,))
        before = self.balance(self.hero)
        await self.fight(row)
        rule = draft_policy.load()['monster_kill']
        after = self.balance(self.hero)
        self.assertEqual(after, (before[0] + rule['gold_per_level'], before[1] + rule['exp_per_level']))
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.balance(peer), after)
        self.assertEqual(self.snapshot(role)[kill_rewards.ROOT]['num_map'][kill_rewards.DRAFT_COUNTER], 1)

    async def test_jiangnan_12_pure_kill_without_invented_drop(self):
        row = await self.journey(12, False)
        self.assertEqual(row['monsters_No'], (10022,))
        self.assertNotIn('related_drop_num', self.tw.get('monsters', 10022))
        before = self.balance(self.hero)
        await self.fight(row)
        self.assertEqual(self.balance(self.hero), before)
        role = self.world.players[self.hero.raw.entity.guid]
        self.assertNotIn(kill_rewards.DRAFT_COUNTER, self.snapshot(role)[kill_rewards.ROOT]['num_map'])
