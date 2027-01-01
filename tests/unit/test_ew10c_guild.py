"""TW 63.1.1.79. Verify durable war benefits and fees under SQLite failure."""
import sqlite3

from hjyy.services import (b2_guild_force as force, guild, p11_treasure_guild_war as wars,
                           p12_pvp_guild_gaps as service)
from hjyy.services.tw_data import TwData
from hjyy.storage import guild as store
from hjyy.sync.store import _dump
from tests.unit import test_guild_p4c as fixture, test_p11b_pvp_guild as rooms


class PaidEffects(fixture.GuildCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.db.chat(lambda db: db.executescript(wars.SCHEMA + service.SCHEMA + force.SCHEMA))
        self.codec = self.world.app.codec
        leader = await self.player(level=80, gold=fixture.COST)
        member = await self.player(level=80)
        enemy = await self.player(level=80, gold=fixture.COST)
        wire = await self.found(leader)
        await self.admit(leader, wire, member)
        self.gid = self.codec.parse(wire)
        self.enemy = self.codec.parse(await self.found(enemy, '雲中', 5))
        self.pid, self.mate, self.foe = (p.session.char.id for p in (leader, member, enemy))

    async def fail_next_save(self, operation):
        def fail(db):
            db.execute("""CREATE TRIGGER fault BEFORE INSERT ON p12_force_state
                       BEGIN SELECT RAISE(ABORT,'effects'); END""")
            try:
                store.atomic(db, operation)
            finally:
                db.execute('DROP TRIGGER fault')
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'effects'):
            await self.db.chat(fail)

    async def test_paid_skill_writes_audience_and_deadline_or_rolls_everything_back(self):
        now = rooms.opened()
        rules = self.tw.get('guild_declare_war', 1)
        guest, scene = rules['guest_id'], rules['war_map'][0]
        skill, = self.tw.get('guild_force_follower_info', guest)['guild_skill']
        row = self.tw.get('guild_special_skill', skill)
        cost = row['guild_skill_cost'][0]

        def prepare(db):
            store.add_assets(db, self.gid, rules['war_fee_normal'] + cost, 0, 0,
                             self.tw.get('guild_level', 1)['fortune_storage_max'])
            proposal = wars.quote(db, self.tw, self.pid, 80, self.enemy, None, 0, False, now)
            wars.post_declaration(db, proposal)
            # Existing hire, as returned by _guests. No guest skills in its mutable fields.
            data = force._load(db, self.gid)
            force._guests(self.tw, 1, data)[guest].update(is_hire=True, hire_time=now)
            force._save(db, self.gid, data)
            return store.assets(db, self.gid)[0]

        before = await self.db.chat(store.atomic, prepare)

        def pay(db):
            return service._skill(db, self.tw, self.codec, self.pid, scene, guest, skill, now,
                                  {self.pid, self.mate, self.foe})

        await self.fail_next_save(pay)
        self.assertEqual((await self.db.chat(store.assets, self.gid))[0], before)
        self.assertEqual(await self.query('SELECT count(*) FROM p12_war_skills'), [(0,)])
        self.assertEqual(await self.db.chat(store.atomic, pay), {self.pid, self.mate})
        self.assertEqual((await self.db.chat(store.assets, self.gid))[0], before - cost)
        with self.assertRaises(guild.GuildError):
            await self.db.chat(store.atomic, pay)
        no, = row['guild_skill_buff']
        end = now + min(self.tw.get('buffs', f'{no}_1')['rm_param'], rules['war_length'])
        for pid in (self.pid, self.mate, self.foe):
            found = await self.db.chat(service._active_grants, pid, scene, None, None, now + 1)
            self.assertEqual(found, [] if pid == self.foe else [(now, no, end)])
            self.assertFalse(await self.db.chat(service._active_grants, pid, scene, None, None, end))

    async def test_resource_level_charge_and_buff_together(self):
        now = rooms.opened(27, 19, 45)
        scene = service.BATTLE2_SCENE
        war = await self.db.chat(store.atomic, wars.force_match, self.tw, self.gid, self.enemy, now, scene)
        binding = self.gid, war['id']
        roster = {self.codec.wire(pid) for pid in (self.pid, self.mate)}
        shop = force.battle_shop(self.tw)
        offer, = (r for r in shop.values() if r['button_type'] == 1 and 1 in r['level'])

        def prepare(db):
            for pid in (self.pid, self.mate):
                wars._participate(db, war['id'], pid, self.gid)
            data = service._force_data(db, war, self.gid)
            data['resource'] = dict(offer['cost'])
            db.execute('INSERT INTO p12_force_state VALUES(?,?,?)', (war['id'], self.gid, _dump(data)))
            return data

        before = await self.db.chat(store.atomic, prepare)

        def buy(db):
            return service._force_write(db, self.tw, self.codec, self.pid, binding, roster, {}, {},
                                        'up_level', (), (), now)

        await self.fail_next_save(buy)
        self.assertEqual(await self.db.chat(service._force_data, war, self.gid), before)
        await self.db.chat(store.atomic, buy)
        data = await self.db.chat(service._force_data, war, self.gid)
        self.assertEqual(data['level'], 2)
        self.assertFalse(sum(data['resource'].values()))
        no = self.tw.get('guild_battle2_base', 1)['level_buff'][1]
        for pid in (self.pid, self.mate):
            self.assertEqual(await self.db.chat(service._active_grants, pid, scene, war['map_id'],
                                                binding, now + 1), [(now, no, war['ends'])])
            self.assertFalse(await self.db.chat(service._active_grants, pid, scene, None, binding, now))
            self.assertFalse(await self.db.chat(service._active_grants, pid, scene, war['map_id'],
                                                binding, war['ends']))
