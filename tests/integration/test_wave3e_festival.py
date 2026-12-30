"""TW 63.1.1.79 server-only draft. Observe the socket's actual create/destroy frames."""
import asyncio
import math

from hjyy.services import chapter_rules, day_play, p12_festival_rules as rules
from tests.integration.lv129_support import Loopback


class Festival(Loopback):
    async def approach_grave(self, peer, player, scene, actor):
        # Independent map checkpoints avoid hours of inter-zone travel.
        # Cross the AOI edge and cover the last stretch with player input.
        radius = self.world.visits.scene(scene)['enter']
        x, y, z = actor.body.position
        if player.actor.body.spaceno != scene:
            await self.arrive(peer, player, scene, (x + radius + .25, y, z))
        else:
            await self.move_to(player, (x + radius + .25, y, z))
        await peer.drain(.1)
        self.assertNotIn(actor.guid, peer.scene_objects)
        limits = player.travel.limits
        speed = peer.props['move_data']['speed']
        gap = radius + .25
        while gap > chapter_rules.NPC_RADIUS / 2:
            step = min(gap, limits.burst / 2, speed / 4)
            await asyncio.sleep(step / speed + .02)
            gap -= step
            await peer.raw.send(peer.raw.movement(x + gap, y, z, speed=speed))
            await peer.wait_for(lambda: math.dist(player.actor.body.position, (x + gap, y, z)) < .01,
                                desc='accepted position')
        # Peer._handle records only method 12 (AreaCreateEntityMsg) here.
        await peer.wait_for(lambda: actor.guid in peer.scene_objects)
        kind, wire, data = peer.scene_objects[actor.guid]
        self.assertEqual((kind, wire, data['No'], data['serial_id']),
                         (b'Npc', actor.entity.wire_id, actor.template, actor.placement))
        return data['No'], wire

    async def test_each_gravestone_and_exchange_retirement(self):
        engine = self.world.festivals
        now = engine.now()
        engine.clock = lambda: now
        await engine.publish('graves', 1, festival_id=1, modes=[1, 4, 7, 9], npc_batch=1,
                             start_ts=now - 1, end_ts=now + 600, exchange_until=now + 900)
        players = [await self.new_peer(i, level=109) for i in range(2)]
        found = set()

        async def visit(pair, scene, count):
            peer, player = pair
            actors = engine.candidates(scene)
            self.assertEqual(len(actors), count)
            for actor in actors.values():
                no, wire = await self.approach_grave(peer, player, scene, actor)
                found.add(no)
                before = self.snapshot(player)
                reply, = await self.rpc(peer, 'rpc_guren_zhisi_worship', no, back='guren_zhisi_do_event')
                # guren_zhisi_consts requires 20079. No such task in this build.
                self.assertNotIn(20079, self.tw.rows['tasks'])
                self.assertEqual(reply, dict(event=b'e_worship', data=dict(errcode=125427)))
                after = self.snapshot(player)
                for root in ('normal_stuffs_data', 'base', 'tasks_data'):
                    self.assertEqual(before[root], after[root])
            return peer, actor.guid, wire

        visible = await asyncio.gather(visit(players[0], 21, 10), visit(players[1], 28, 4))
        self.assertEqual(found, set(self.tw.get('activity_npc_refresh_npc_batch', 1)['npc_id']))
        # Exercise an actual, independent shop debit and item grant in this batch.
        a, role = players[0]
        await self.grant(role, 397043, 100)
        price = self.item_count(role, 397043)
        self.assertEqual(await self.rpc(a, rules.SHOP, 5, 119, 1, back=rules.SHOP), [0, [[119, 1]]])
        sale = self.tw.get('festival_sale', 119)
        self.assertEqual(price - self.item_count(role, sale['currency_no']), sale['price'])
        item, bound = day_play.split_bound(sale['stuff_no'], self.tw)
        self.assertEqual(self.item_count(role, item), 1)
        self.assertEqual(next(v['bind'] for v in self.snapshot(role)['normal_stuffs_data'].values()
                              if isinstance(v, dict) and v['No'] == item), bound)
        balance = self.item_count(role, 397043)
        now += 600
        await engine.tick()
        for peer, guid, wire in visible:
            # Peer.destroyed is populated exclusively by method 4 (EntityInfo).
            await peer.wait_for(lambda: wire in peer.destroyed and guid not in peer.scene_objects)
            self.assertEqual(peer.destroyed.count(wire), 1)
        await self.restart()
        self.world.festivals.clock = lambda: now
        await self.world.festivals.tick()
        a, role = await self.resume(0)
        self.assertEqual(self.item_count(role, 397043), balance)
        self.assertEqual(self.item_count(role, item), 1)
        self.assertEqual(a.props['festival_shop_data'][119]['count'], 1)
        for scene in (21, 28):
            self.assertFalse(self.world.festivals.candidates(scene))
