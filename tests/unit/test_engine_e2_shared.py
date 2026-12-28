"""Shared TW boss progress, server-only draft. Temporary SQLite and real table rows."""
import json
from unittest.mock import patch

from hjyy.config import Config
from hjyy.services import battle_math, p11_guild_bandit_pve as pve
from tests.unit import test_p11a_dmj_pve as rooms


def setUpModule():
    rooms.setUpModule()


class SharedDamage(rooms.Case):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.world.app.config.save_interval = Config.for_test(self.db.path.parent).save_interval

    def basic_hit(self, player, mob):
        tw = self.world.tw
        roll = iter([.5] * 8).__next__
        hit = battle_math.calculate(tw, 'player', battle_math.player_attrs(player.actor), mob.body.attrs,
                                    tw.get('skill', '101_1'), tw.get('skill_dmg', '101_1'),
                                    tw.get('hit_points', '101_1_10101'), boss=True, random_float=roll)
        self.assertGreater(hit.amount, 0)
        return hit.amount

    async def test_fight_progress_retries_periodic_save_without_repeating_damage(self):
        player = await self.character()
        self.world.now = rooms.at(2, 19, 35)
        await self.manager.start()
        public = self.manager.public
        mob, = public.actors.values()
        before = public.manager.hp
        loss = self.basic_hit(player, mob)
        with patch.object(pve, '_store_shared', side_effect=AssertionError('hot write')):
            for _ in range(2):
                await rooms.Public.hit(self, player, mob, loss)
                await public.refresh()
        self.assertEqual(public.manager.hp, before - 2 * loss)
        self.assertEqual((await self.db.chat(pve._load_shared))['hp'], before)
        self.world.now += self.world.app.config.save_interval
        with patch.object(pve, '_store_shared', side_effect=ValueError('save failed')):
            with self.assertRaisesRegex(ValueError, 'save failed'):
                await public.refresh()
        await public.refresh()
        self.assertEqual((await self.db.chat(pve._load_shared))['hp'], before - 2 * loss)
        self.assertEqual(public.manager.dealers[player.session.char.id].damage, 2 * loss)
        await rooms.Public.hit(self, player, mob, loss)
        await self.manager.shutdown()
        self.assertEqual((await self.db.chat(pve._load_shared))['hp'], before - 3 * loss)

    party = rooms.Jinling.party
    enter_party = rooms.Jinling.enter_party
    request = rooms.Jinling.request
    monster = rooms.Jinling.monster
    hit = rooms.Jinling.hit
    minions = rooms.Jinling.minions

    async def test_private_boss_first_team_is_durable_then_hits_coalesce(self):
        self.world.now = rooms.at(3)
        with patch.object(pve.Jinling, 'display'):
            players = await self.party()
            run = await self.enter_party(players)
            p = players[0]
            await self.minions(p, run)
            serial, = self.world.tw.get('spaces.s11000.event', 100)['monsters_id_detected']
            loss = self.basic_hit(p, self.monster(run, serial))
            actor = await self.hit(p, run, serial, loss)
            first = actor.body.attrs['HP']

            async def read_hp():
                (raw,), = await self.rows("SELECT payload FROM p11_pve_shared WHERE kind LIKE 'jlpd:%'")
                return json.loads(raw)['alive'][str(serial)]

            self.assertEqual(await read_hp(), first)
            with patch.object(pve, '_save_jinling', side_effect=AssertionError('hot write')):
                await self.hit(p, run, serial, loss)
                await self.manager.tick()
            self.assertEqual(await read_hp(), first)
            self.world.now += self.world.app.config.save_interval
            await self.manager.tick()
            self.assertEqual(await read_hp(), first - loss)
