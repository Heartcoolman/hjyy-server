"""TW 63.1.1.79, isolated SQLite and local character sessions. server-only draft."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from hjyy.entities.avatar_members.imp_p12_pvp_guild import ROUTES
from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import new_id
from hjyy.services import (equipment, guild, mail, p10_scene, p10_scene_actions,
                           p11_battlefield as pvp, p11_fair_lunjian as fair,
                           p11_treasure_guild_war as wars, p12_pvp_guild_gaps as svc)
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.storage import emails, guild as store
from hjyy.sync import p12_pvp_guild as sync
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from tests.unit import test_guild_p4c as guild_cases, test_p11b_pvp_guild as rooms

GET = 'rpc_get_guild_bank_stuffs_data'
DEPOSIT = 'rpc_guild_add_stuff_to_bank'
GIVE_BACK = 'rpc_guild_bank_give_back_stuff'
EXPAND = 'rpc_guild_bank_expand_capacity'
AUTH = 'rpc_guild_bank_set_authority'
PREFIX = svc.WAR_PREFIX


async def request(peer, name, *args):
    method = ROUTES[name]
    method.match_keywords(len(args), {})
    before = len(peer.session.sent)
    await method.handler(peer.session, name, args)
    return [item for item in peer.session.sent[before:] if item[0] != 'properties']


class Guild(guild_cases.GuildCase):
    """P4 GuildHost uses real World.change_locked and Database.commit_properties."""

    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.db.chat(lambda conn: conn.executescript(svc.SCHEMA))
        self.items = self.world.normal_items = NormalItems.load(self.tw)
        self.leader = await self.player(level=80, gold=guild_cases.COST)
        self.gid = await self.found(self.leader)
        self.raw = self.world.app.codec.parse(self.gid)
        self.member = await self.player(level=80)
        await self.admit(self.leader, self.gid, self.member)
        self.no = self.tw.get('guild_bank_type_stuffs', 1)['item_number'][0]
        self.conf = self.tw.get('guild_bank_conf', 1)

    async def load(self, char, guid, base):
        data = guild_cases.defaults(char, guid, guild_cases.HOST)
        data['base'].update(base)
        equipment.initialize(data, self.tw)
        schema = replace(guild_cases.SCHEMA, children={
            **guild_cases.SCHEMA.children,
            **{key: CATALOG.children[key] for key in (equipment.BAG, equipment.WORN, NORMAL_BAG, 'identity_stuffs_data')}})

        def restore(state):
            guild_cases.sync.initialize(state, self.tw)

        restore(data)
        return await self.db.load_properties(char.id, guid, schema, guild_cases.LIVE_VERSION, data,
                                             post_restore=restore)

    def connect(self, char, document, spaceno):
        player = super().connect(char, document, spaceno)
        player.session.is_simulator = True
        player.session.entity = Entity('Avatar', self.world.app.codec.wire(char.id), document.guid)
        player.actor.entity = player.session.entity
        player.combat = NS(dead=False)
        player.view = NS(members={}, epoch=1)
        return player

    async def funds(self, amount):
        await self.db.chat(store.atomic, store.add_assets, self.raw, amount, 0, 0,
                           self.tw.get('guild_level', 1)['fortune_storage_max'])

    async def give(self, player, amount, no=None):
        no = no if no is not None else self.no

        def edit(state):
            self.items.initialize(state)
            self.items.grant(state, no, amount)
            return b'grant'

        async with player.lock:
            receipt = await self.world.change_locked(player, uuid4().hex, edit)
            await self.db.delivered(receipt)
        return next(key for key, stack in self.bag(player) if stack['No'] == no)

    def bag(self, player):
        saved = player.actor.properties.snapshot(View.STORE)
        return [pair for root in (NORMAL_BAG, 'identity_stuffs_data')
                for pair in item_entries(saved.get(root, {}))]

    async def rpc(self, player, name, *args):
        messages = await request(player, name, *args)
        if name in svc.BANK:
            self.assertEqual(len(messages), 1)
            back, payload = messages[0]
            self.assertEqual(back, name + '_back')
            code, echoed, info = payload
            self.assertEqual(echoed, back.encode())
            return code, info
        return messages

    async def race(self, player, name, *args):
        start = len(player.session.sent)
        await asyncio.gather(*(request(player, name, *args) for _ in range(2)))
        codes = [a[0] for n, a in player.session.sent[start:] if n == name + '_back']
        self.assertEqual(len(codes), 2)
        return codes

    async def view(self, player):
        code, info = await self.rpc(player, GET, [1])
        self.assertEqual(code, 0)
        return info['__cc_par_bank__'][1]

    async def test_deposit_manager_return_preserves_owner_and_relogin(self):
        key = await self.give(self.member, 5)
        self.assertEqual((await self.rpc(self.member, DEPOSIT, key.encode(), 2))[0], 0)
        self.assertEqual((await self.rpc(self.member, DEPOSIT, key, 1))[0], 0)
        self.offline(self.member)
        owner = await self.relogin(self.member)
        self.assertEqual(self.bag(owner)[0][1]['wrap_count'], 2)
        before = await self.view(owner)
        self.assertEqual(before['capacity'], self.conf['origh_number'])
        slot, = before['bag']
        self.assertEqual(before['bag'][slot]['c'], 3)
        self.assertEqual(before['bag'][slot]['o'], self.wire(owner))
        self.assertEqual((await self.rpc(owner, GIVE_BACK, slot, 1, 1))[0], svc.NO_SET)
        self.assertEqual((await self.rpc(self.leader, GIVE_BACK, slot, 4, 1))[0], svc.SHORT)
        self.assertEqual((await self.rpc(self.leader, GIVE_BACK, slot, 3, 1))[0], 0)
        self.assertEqual((await self.view(owner))['bag'], {})
        self.assertFalse(self.bag(self.leader))
        rows = await self.db.chat(lambda db: [dict(r) for r in db.execute('SELECT * FROM character_emails')])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['template_no'], 4339)
        self.assertEqual(row['character_id'], owner.session.char.id.hex())
        reward = emails.reward_of(row)
        self.assertEqual(reward, {'stuffs': [[self.no, 3]]})
        before = owner.actor.properties.snapshot(View.STORE)
        svc.claim_bank_return(self.tw, before, row, reward)
        self.assertEqual(sum(v['wrap_count'] for _, v in item_entries(before['identity_stuffs_data'])), 5)
        self.assertEqual(len(await self.query('SELECT * FROM p12_bank_events')), 3)

    async def test_return_mail_rejects_full_bag_then_claims_once_after_relogin(self):
        key = await self.give(self.member, 1)
        await self.rpc(self.member, DEPOSIT, key, 1)
        slot, = (await self.view(self.leader))['bag']
        second = self.tw.get('guild_bank_type_stuffs', 1)['item_number'][1]
        size, _ = self.items.limits(second)
        slots = self.tw.get('stuff_config', 27)['initial_num']
        filler = await self.give(self.member, size * slots, second)
        before = self.bag(self.member)
        self.assertEqual(len(before), slots)
        self.assertEqual((await self.rpc(self.leader, GIVE_BACK, slot, 1, 1))[0], 0)
        eid, = (await self.query('SELECT eid FROM character_emails'))[0]
        code, receipt, _ = await mail.claim_reward(self.world, self.member, mail.GUILD_EMAIL, eid)
        self.assertEqual(code, mail.ERR_BAG_NORMAL_FULL)
        self.assertIsNone(receipt)
        self.assertEqual(await self.query('SELECT is_claimed FROM character_emails'), [(0,)])
        self.assertEqual(self.bag(self.member), before)
        self.assertEqual((await self.rpc(self.member, DEPOSIT, filler, size))[0], 0)
        code, receipt, _ = await mail.claim_reward(self.world, self.member, mail.GUILD_EMAIL, eid)
        self.assertEqual(code, 0)
        await self.db.delivered(receipt)
        self.offline(self.member)
        player = await self.relogin(self.member)
        code, _, _ = await mail.claim_reward(self.world, player, mail.GUILD_EMAIL, eid)
        self.assertEqual(code, mail.ERR_EMAIL_RECEIVE_AGAIN)
        self.assertEqual(sum(r['wrap_count'] for _, r in self.bag(player) if r['No'] == self.no), 1)

    async def test_last_expand_uses_last_price_and_stops_at_300(self):
        last = self.conf['explore_cost'][-1]
        maximum = self.conf['number_max']
        await self.funds(last * 2)
        await self.db.chat(store.atomic, lambda db: db.execute(
            'INSERT INTO p12_guild_banks(gid,kind,capacity) VALUES(?,?,?)',
            (self.raw, 1, maximum - 5)))
        await self.db.chat(lambda conn: conn.executescript("""
            CREATE TRIGGER fail_expand BEFORE UPDATE OF capacity ON p12_guild_banks
            BEGIN SELECT RAISE(ABORT, 'expansion interrupted'); END;"""))
        self.assertEqual((await self.rpc(self.leader, EXPAND, 1))[0], fair.DB_ERROR)
        self.assertEqual((await self.db.chat(store.assets, self.raw))[0], last * 2)
        await self.db.chat(lambda conn: conn.executescript('DROP TRIGGER fail_expand;'))
        self.assertEqual((await self.rpc(self.leader, EXPAND, 1))[0], 0)
        self.assertEqual((await self.view(self.member))['capacity'], maximum)
        self.assertEqual((await self.rpc(self.leader, EXPAND, 1))[0], svc.MAX_CAP)
        self.assertEqual((await self.db.chat(store.assets, self.raw))[0], last)

    async def test_all_eight_force_npcs_resolve_only_their_actual_temporary_skill(self):
        records = [(key, row) for key, row in self.tw.rows['npcs'].items()
                   if row.get('button_1_function') == 921]
        self.assertEqual(len(records), 8)
        for npc, row in records:
            number, = row['button_1_params']
            gift = svc.npc_gift(self.tw, npc, number)
            self.assertTrue(gift['change_space_des'])
            self.assertTrue(all(f'{no}_1' in self.tw.rows['buffs'] for no in gift['add_buff']))
            with self.assertRaises(guild.GuildError):
                svc.npc_gift(self.tw, npc, self.no)

    async def test_expand_and_authority_are_guild_funded_and_persistent(self):
        price = self.conf['explore_cost'][0]
        await self.funds(price - 1)
        self.assertEqual((await self.rpc(self.member, EXPAND, 1))[0], svc.NO_SET)
        self.assertEqual((await self.rpc(self.leader, EXPAND, 1))[0], svc.SHORT_FUNDS)
        self.assertEqual((await self.db.chat(store.assets, self.raw))[0], price - 1)
        self.assertEqual((await self.view(self.leader))['capacity'], 50)
        await self.funds(1)
        results = await self.race(self.leader, EXPAND, 1)
        self.assertCountEqual(results, [0, svc.SHORT_FUNDS])
        self.assertEqual((await self.db.chat(store.assets, self.raw))[0], 0)
        for peer, args, code in ((self.member, [1, 2, 10], svc.NO_SET),
                                 (self.leader, [1, 4, 0], guild.PARA),
                                 (self.leader, [1, 2, -1], guild.PARA),
                                 (self.leader, [1, 2, 1000000], guild.PARA),
                                 (self.leader, [1, 2, 100], 0)):
            self.assertEqual((await self.rpc(peer, AUTH, *args))[0], code)
        self.offline(self.leader)
        leader = await self.relogin(self.leader)
        self.assertEqual(await self.view(leader), dict(bag={}, capacity=55, fetch_level=2, dkp=100))
        self.assertEqual(self.base(leader)['gold'], 0)
        await self.db.chat(lambda db: db.executescript(svc.SCHEMA))
        self.assertEqual((await self.view(self.member))['capacity'], 55)

    async def test_simultaneous_deposits_returns_and_quit_do_not_duplicate(self):
        key = await self.give(self.member, 3)
        calls = await self.race(self.member, DEPOSIT, key, 3)
        self.assertCountEqual(calls, [0, svc.BAG_MISSING])
        slot, = (await self.view(self.leader))['bag']
        calls = await self.race(self.leader, GIVE_BACK, slot, 2, 1)
        self.assertCountEqual(calls, [0, svc.SHORT])
        await self.db.chat(store.atomic, store.remove_member, self.member.session.char.id)
        self.assertEqual((await self.rpc(self.member, GET, [1]))[0], wars.NO_GUILD)
        self.assertFalse((await self.view(self.leader))['bag'])
        rows = await self.query('SELECT character_id,reward_json FROM character_emails')
        self.assertCountEqual([json.loads(r)['stuffs'][0][1] for _, r in rows], [2, 1])
        self.assertEqual(await self.query("SELECT SUM(quantity) FROM p12_bank_events WHERE action='get'"), [(3,)])
        self.assertEqual({pid for pid, _ in rows}, {self.member.session.char.id.hex()})

    async def test_count_rejection_and_injected_storage_failure_roll_back_checkpoint(self):
        key = await self.give(self.member, 3)
        for count, code in ((True, svc.BAG_SHORT), (0, svc.BAG_SHORT), (4, svc.BAG_SHORT)):
            self.assertEqual((await self.rpc(self.member, DEPOSIT, key, count))[0], code)
        before = self.bag(self.member)
        await self.db.chat(lambda conn: conn.executescript('''
            CREATE TRIGGER fail_bank BEFORE INSERT ON p12_bank_events
            BEGIN SELECT RAISE(ABORT, 'bank interruption'); END;'''))
        self.assertEqual((await self.rpc(self.member, DEPOSIT, key, 1))[0], fair.DB_ERROR)
        self.assertFalse((await self.view(self.leader))['bag'])
        self.assertEqual(self.bag(self.member), before)
        await self.db.chat(lambda conn: conn.executescript('DROP TRIGGER fail_bank;'))
        self.offline(self.member)
        self.member = await self.relogin(self.member)
        self.assertEqual(self.bag(self.member), before)
        self.assertEqual((await self.rpc(self.member, DEPOSIT, key, 1))[0], 0)
        self.assertEqual((await self.rpc(self.leader, GET, [True]))[0], svc.BAD_STUFF)
        self.assertEqual((await self.rpc(self.leader, GET, []))[0], guild.PARA)
        self.assertEqual((await self.rpc(self.leader, GET, [1, 1]))[0], guild.PARA)

    async def test_full_bank_rejects_new_slot_but_stacks_existing_owner_item(self):
        numbers = [no for no in self.tw.get('guild_bank_type_stuffs', 1)['item_number']
                   if no in self.tw.rows['stuff_items']]
        limit = self.conf['origh_number']
        for no in numbers[:limit]:
            key = await self.give(self.member, 1, no)
            self.assertEqual((await self.rpc(self.member, DEPOSIT, key, 1))[0], 0)
        key = await self.give(self.member, 1, numbers[limit])
        original = self.bag(self.member)
        self.assertEqual((await self.rpc(self.member, DEPOSIT, key, 1))[0], svc.FULL)
        self.assertEqual(self.bag(self.member), original)
        more = await self.give(self.member, 1)
        self.assertEqual((await self.rpc(self.member, DEPOSIT, more, 1))[0], 0)
        self.assertEqual(len((await self.view(self.leader))['bag']), limit)
        # A different depositor cannot take over the first person's slot.
        other = await self.give(self.leader, 1)
        self.assertEqual((await self.rpc(self.leader, DEPOSIT, other, 1))[0], svc.FULL)

    async def test_gear_and_locked_stacks_retain_metadata_when_mailed(self):
        self.assertEqual(len(self.tw.rows['guild_bank_stuffs']), 248)
        no = next(n for n in self.tw.rows['guild_bank_stuffs'] if n in self.tw.rows['equips'])
        row = self.tw.get('equips', no)
        self.assertEqual(row['is_life'], 1)
        key = new_id().hex()
        item = dict(No=no, index=0, durability=row['durability'] - 1, durability_max=row['durability'])
        state = {equipment.BAG: {'capacity': self.tw.get('stuff_config', 1)['initial_num'], key: item}}
        lot = svc.detach_deposit(state, self.tw, key, 1, rooms.opened())
        self.assertNotIn(key, state[equipment.BAG])
        pid = self.member.session.char.id
        expected = await self.db.chat(store.membership, pid)
        await self.db.chat(store.atomic, svc._bank_action, self.tw, self.world.app.codec,
                           pid, expected, DEPOSIT, (key, 1), lot, rooms.opened())
        slot, = (await self.view(self.leader))['bag']
        self.assertEqual((await self.rpc(self.leader, GIVE_BACK, slot, 1, 1))[0], 0)
        message = await self.db.chat(lambda conn: dict(conn.execute('SELECT * FROM character_emails').fetchone()))
        svc.claim_bank_return(self.tw, state, message, emails.reward_of(message))
        self.assertEqual(state[equipment.BAG][key], item)
        for flag, value in (('bind', 1), ('ts_sale_lock', rooms.opened() + 1)):
            stack = dict(No=self.no, wrap_count=5, index=1)
            stack[flag] = value
            with self.assertRaises(guild.GuildError) as denied:
                svc.detach_deposit({NORMAL_BAG: {key: stack}}, self.tw, key, 2, rooms.opened())
            self.assertEqual(denied.exception.code, svc.LOCKED)
            self.assertEqual(stack['wrap_count'], 5)

    async def other_guild(self, name, force):
        peer = await self.player(level=80, gold=guild_cases.COST)
        wire = await self.found(peer, name, force)
        return peer, wire, self.world.app.codec.parse(wire)

    async def declare(self, player, action, *args):
        name = svc.ENTER if action == 'enter_alliance_battle' else PREFIX + action
        calls = await self.rpc(player, name, *args)
        back = PREFIX + action + '_back'
        frames = [values for method, values in calls if method == back]
        self.assertEqual(len(frames), 1)
        return frames[0][0]

    async def test_application_and_enemy_direction_permissions_expiry_and_fees(self):
        peer, wire, raw = await self.other_guild('長風', 5)
        now = rooms.opened()
        self.enterContext(patch.object(svc, 'time', NS(time=lambda: now)))
        self.assertEqual(await self.declare(self.member, 'apply_alliance', wire), wars.NO_AUTH)
        self.assertEqual(await self.declare(self.leader, 'apply_alliance', self.gid), wars.SELF)
        self.assertEqual(await self.declare(self.leader, 'apply_alliance', wire), 0)
        self.assertEqual(await self.declare(self.leader, 'apply_alliance', wire), 233228)
        self.assertEqual(await self.declare(peer, 'reply_alliance_application', self.gid, False), 0)
        self.assertEqual(await self.declare(peer, 'reply_alliance_application', self.gid, True), 233229)
        self.assertEqual(await self.declare(self.leader, 'apply_alliance', wire), 0)
        rules = self.tw.get('guild_declare_war', 1)
        now += rules['ally_confirm_time'] * svc.DAY
        self.assertEqual(await self.declare(peer, 'reply_alliance_application', self.gid, True), 233229)
        self.assertEqual(await self.declare(self.leader, 'set_enemy', wire), 233291)
        await self.db.chat(store.atomic, lambda db: db.execute(
            'UPDATE guilds SET level=?', (rules['rival_guild_level'],)))
        self.assertEqual(await self.declare(self.leader, 'set_enemy', wire), 0)
        self.assertEqual(await self.declare(self.leader, 'get_relationship_info'), 0)
        self.assertTrue(await self.db.chat(svc.validate_declaration, self.tw, self.raw, raw, now))
        self.assertFalse(await self.db.chat(svc.validate_declaration, self.tw, raw, self.raw, now))
        self.assertEqual(await self.declare(peer, 'apply_alliance', self.gid), 233185)
        self.assertEqual(await self.declare(self.leader, 'cancel_enemy', wire), 233290)
        now += rules['rival_delete_cd'] * svc.DAY
        self.assertEqual(await self.declare(self.leader, 'cancel_enemy', wire), 0)
        self.assertEqual(await self.declare(self.leader, 'set_enemy', wire), 233188)
        now += rules['re_rival_cd'] * svc.DAY
        self.assertEqual(await self.declare(self.leader, 'set_enemy', wire), 0)

    async def test_alliance_invite_real_opponent_insufficient_and_one_atomic_payment(self):
        peer, wire, raw = await self.other_guild('長風', 5)
        foe, target, foe_raw = await self.other_guild('雲中', 6)
        now = rooms.opened()
        self.enterContext(patch.object(svc, 'time', NS(time=lambda: now)))
        self.assertEqual(await self.declare(self.leader, 'apply_alliance', wire), 0)
        self.assertEqual(await self.declare(peer, 'reply_alliance_application', self.gid, True), 0)
        self.assertEqual(await self.declare(peer, 'cancel_alliance', self.gid), 233289)
        with self.assertRaises(guild.GuildError):
            await self.db.chat(svc.validate_declaration, self.tw, self.raw, raw, now)
        rules = self.tw.get('guild_declare_war', 1)
        await self.funds(rules['war_fee_normal'])
        proposal = await self.db.chat(wars.quote, self.tw, self.leader.session.char.id, 80,
                                      foe_raw, None, 0, False, now)
        await self.db.chat(store.atomic, wars.post_declaration, proposal)
        self.assertEqual(await self.declare(self.leader, 'invite_alliance_to_war', target), 0)
        self.assertEqual(await self.declare(self.leader, 'invite_alliance_to_war', target), 233378)
        notice = self.notices(peer, 'rpc_notify_guild_declare_war_alliance_invite_war')
        self.assertEqual(len(notice), 1)
        self.assertEqual(notice[0][-1]['opponent_gid'], target)
        self.assertEqual(await self.declare(peer, 'enter_alliance_battle', self.gid, target), 233322)
        self.assertEqual(await self.query('SELECT accepted FROM p12_alliance_help'), [(0,)])
        await self.db.chat(store.atomic, store.add_assets, raw, rules['ally_war_fee'], 0, 0,
                           self.tw.get('guild_level', 1)['fortune_storage_max'])
        self.assertEqual(await self.declare(peer, 'enter_alliance_battle', self.gid, target), 0)
        self.assertEqual(await self.declare(peer, 'enter_alliance_battle', self.gid, target), 233321)
        self.assertEqual((await self.db.chat(store.assets, raw))[0], 0)
        scene = rules['war_map'][0]
        accepted = await self.db.chat(svc.alliance_opposed, raw, foe_raw, scene, now)
        self.assertEqual(accepted[1:], (self.raw, foe_raw))
        self.assertIsNone(await self.db.chat(svc.alliance_opposed, raw, self.raw, scene, now))
        self.assertIsNone(await self.db.chat(svc.alliance_opposed, raw, foe_raw, scene, now + rules['war_length']))
        self.assertEqual(await self.declare(self.leader, 'use_guild_skill', rules['guest_id'], 1), wars.WRONG_SPACE)
        self.leader.actor.body.spaceno = scene
        self.assertEqual(await self.declare(self.leader, 'use_guild_skill', rules['guest_id'], 1), 109096)
        point = next(r['position'] for r in self.tw.rows[f'spaces.s{scene}.navipoint'].values() if r['No'] == 11)
        self.assertEqual(svc.revival_point(self.tw, scene, point), point)
        wrong = next(r['position'] for r in self.tw.rows[f'spaces.s{scene}.navipoint'].values() if r.get('No') != 11)
        with self.assertRaises(guild.GuildError):
            svc.revival_point(self.tw, scene, wrong)
        denied = await self.rpc(self.leader, PREFIX + 'choose_revive_place', point)
        self.assertEqual(denied[-1][0], 'rpc_show_client_tip')
        now += rules['ally_delete_cd'] * svc.DAY
        self.assertEqual(await self.declare(peer, 'cancel_alliance', self.gid), 0)
        self.assertEqual(await self.declare(self.leader, 'apply_alliance', wire), 233183)

    async def test_avoid_war_one_token_and_no_unauthorized_or_repeated_charge(self):
        _, _, target = await self.other_guild('長風', 5)
        now = rooms.opened()
        self.enterContext(patch.object(svc, 'time', NS(time=lambda: now)))
        rules = self.tw.get('guild_declare_war', 1)
        action = PREFIX + 'use_avoid_war_stuff'
        key = await self.give(self.member, 1, rules['avoid_war_item'])
        self.assertEqual((await self.rpc(self.member, action))[-1][0], 'rpc_show_client_tip')
        self.assertEqual(self.bag(self.member)[0][0], key)
        await self.give(self.leader, 2, rules['avoid_war_item'])
        await self.rpc(self.leader, action)
        await self.rpc(self.leader, action)
        self.assertEqual(self.bag(self.leader)[0][1]['wrap_count'], 1)
        for source, peer, code in ((self.raw, target, 233285), (target, self.raw, 233181)):
            with self.assertRaises(guild.GuildError) as blocked:
                await self.db.chat(svc.validate_declaration, self.tw, source, peer, now)
            self.assertEqual(blocked.exception.code, code)
        self.assertFalse(await self.db.chat(svc.validate_declaration, self.tw, self.raw, target,
                                            now + rules['avoid_war_length']))

    async def force_setup(self):
        foe, _, other = await self.other_guild('雲中', 5)
        now = rooms.opened(24, 20, 0)
        battle = await self.db.chat(store.atomic, wars.force_match, self.tw, self.raw, other,
                                    rooms.opened(24, 19, 45))
        hub = wars._hub(self.world)
        hub.maps[battle['id']] = battle['map_id']
        self.world.teams = NS(by_member={})
        for player, gid in ((self.leader, self.raw), (self.member, self.raw), (foe, other)):
            pid = player.session.char.id
            hub.participants[pid] = gid, battle['id']
            await self.db.chat(store.atomic, wars._participate, battle['id'], pid, gid)
            player.space_id = battle['map_id']
            player.actor.body.spaceno = battle['scene']
            player.actor.body.position = self.tw.get('guild_force_battle_base', 1)['default_1']
        self.now = now
        self.enterContext(patch.object(svc, 'time', NS(time=lambda: self.now)))
        return battle, foe

    async def test_force_real_membership_transfer_commands_and_forged_target(self):
        battle, foe = await self.force_setup()
        transfer = 'guild_force_battle_change_commander'
        teams = 'guild_force_battle_get_team_info'
        give = 'guild_force_battle_give_command'
        answer = await self.rpc(self.member, teams)
        self.assertEqual(answer[-1][1][0]['errcode'], svc.NO_COMMAND)
        roster = (await self.rpc(self.leader, teams))[-1][1][0]
        self.assertEqual(roster['event'], svc.TEAM_EVENT.encode())
        self.assertCountEqual(roster['data']['no_team'], [self.wire(self.leader), self.wire(self.member)])
        denied = await self.rpc(self.leader, transfer, self.wire(foe))
        self.assertEqual(denied[0][1][0]['errcode'], guild.MEM_NOT_IN_GUILD)
        results = await self.rpc(self.leader, transfer, self.wire(self.member))
        self.assertEqual(results[0][1][0]['errcode'], 0)
        self.assertEqual(results[-1][1][0]['commander'], [self.wire(self.member)])
        point, = wars.force_points(self.tw, battle, self.now)
        position = point[1]['point_position']
        params = {b'pos': position, b'sh_no': point[0], b'command': 1,
                  b'no_team': [self.wire(self.leader)]}
        self.assertEqual((await self.rpc(self.leader, give, params))[-1][0], 'rpc_show_client_tip')
        self.assertEqual((await self.rpc(self.member, give, {**params, b'no_team': [self.wire(foe)]}))[-1][0],
                         'rpc_show_client_tip')
        self.assertEqual((await self.rpc(self.member, give, {**params, b'ts': self.now}))[-1][0],
                         'rpc_show_client_tip')
        await self.rpc(self.member, give, params)
        notice = 'rpc_guild_battle_receive_command_notice'
        calls = self.notices(self.leader, notice)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0]['ts'], self.now)
        self.assertEqual(calls[0][0]['sh_no'], point[0])
        self.assertEqual(self.notices(foe, notice), [])
        self.assertEqual((await self.rpc(self.member, give, params))[-1][1][0]['text_id'], 116975)
        self.member.space_id = new_id()
        self.assertEqual((await self.rpc(self.member, teams))[-1][1][0]['errcode'], wars.FORCE_TIME)
        saved = await self.db.chat(svc.force_projection, self.world.app.codec, self.tw, battle, self.raw)
        self.assertEqual(saved['commander'], [self.wire(self.member)])

    async def test_no_unsupported_battle2_offer_guest_or_free_supply_from_other_mode(self):
        battle, foe = await self.force_setup()
        templates = self.tw.get('guild_battle2_rewards', 1)
        self.assertEqual(svc.stronghold_effect(self.tw, self.gid, self.gid)[0],
                         self.tw.get('guild_force_battle_effect', 1)['blue_group'])
        with self.assertRaises(guild.GuildError):
            svc.battle2_reward_plan(self.tw, dict(battle, closed=1), self.raw)
        final = dict(battle, closed=1, winner=self.raw, scene=svc.BATTLE2_SCENE)
        self.assertEqual(svc.battle2_reward_plan(self.tw, final, self.raw),
                         tuple(templates[f'treasure_{k}'] for k in templates['winner_treasure']))
        number = self.no  # a real, unrelated item cannot become a free siege weapon
        for key, args, expected in (
                ('buy_material', (number, 1), svc.NO_MATERIAL),
                ('buy_material', (number, -1), guild.PARA),
                ('use_material', (number, 1), svc.NO_MATERIAL),
                ('up_level', (), svc.NO_RESOURCE),
                ('interact_npc', (self.wire(foe), number), 116710)):
            method = 'guild_force_battle_' + key
            answer = (await self.rpc(self.leader, method, *args))[-1]
            self.assertEqual(answer[1][0]['text_id'], expected)
        reply = (await self.rpc(self.leader, svc.FORCE_GUEST, 34))[-1]
        self.assertEqual(reply[0], 'rpc_delivery_guild_battle_do_event')
        self.assertEqual(reply[1][0]['e_c'], 148032)
        self.assertFalse(await self.query('SELECT * FROM p12_force_state'))
        self.assertFalse(await self.query('SELECT * FROM guild_force_vault'))

    async def test_enemy_owner_only_stored_no_duplicate_and_sit_view_is_local(self):
        from hjyy.services.chat import Chat
        self.world.chat = Chat(limits=self.tw.chat_limits(), hostnum=1)
        self.world.friends_lock = asyncio.Lock()
        self.world.app.space = NS(occupants={})
        hall = new_id()
        for index, player in enumerate((self.member, self.leader), 1):
            session = player.session
            session.session_id = uuid4().hex
            session.conn.send = AsyncMock()
            player.space_id = hall
            player.actor.body.id = session.char.id
            player.actor.body.position = self.tw.get('guild_sit_position', index)['position']
            self.world.app.space.occupants[session.char.id] = session.char
        me, target = self.member.session.char.id, self.leader.session.char.id
        wire = self.wire(self.leader)
        call = 'friend_add_enemy'
        self.assertEqual((await self.rpc(self.member, call, wire, 0))[-1][0], 'rpc_show_client_tip')
        self.assertEqual((await self.rpc(self.member, call, self.wire(self.member), 1))[-1][0],
                         'rpc_show_client_tip')
        result = await self.rpc(self.member, call, wire, 1)
        self.assertEqual(result[0][0], 'friend_do_event')
        self.assertEqual(result[0][1][0]['event'], 1)
        self.assertEqual(result[0][1][0]['data']['id'], wire)
        self.assertFalse(await self.rpc(self.member, call, wire, 1))
        self.assertEqual(await self.db.chat(svc.enemy_snapshot, me, self.world.app.codec), {'enemys': {wire: 1}})
        self.assertEqual(await self.db.chat(svc.enemy_snapshot, target, self.world.app.codec), {})
        self.assertEqual(len(await self.query('SELECT * FROM p12_friend_enemies')), 1)
        actors = {p.actor.guid: p.actor for p in (self.leader, self.member)}
        await self.rpc(self.member, 'rpc_guild_sit_set_aoi_num', 0)
        self.assertEqual(svc.limit_sit_visibility(self.member, actors), {})
        self.assertIs(svc.limit_sit_visibility(self.leader, actors), actors)
        await self.rpc(self.member, 'rpc_guild_sit_set_aoi_num', 1)
        self.assertEqual(list(svc.limit_sit_visibility(self.member, actors)), [self.leader.actor.guid])
        await self.rpc(self.member, 'rpc_guild_sit_set_aoi_num', 31)
        self.assertEqual(self.member.view.guild_sit_limit, 1)


class Battle(unittest.IsolatedAsyncioTestCase):
    """Reuse P11's real match preparation, room participants and wire encoding."""
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.names = rooms.load_rpc_names(rooms.PROJECT / 'data/rpc_names.json')
        cls.catalog = rooms.RpcCatalog.load(rooms.EXPORT, compat=rooms.PROJECT / 'data/rpc_names.json')
        cls.registry = rooms.Registry(cls.names, catalog=cls.catalog).current
        cls.schema = rooms.composed_schema()

    props = rooms.LocalPvP.props
    queue_call = rooms.LocalPvP.queue_call
    rpc = rooms.LocalPvP.rpc
    tick = rooms.LocalPvP.tick
    member = rooms.LocalPvP.member
    start = rooms.LocalPvP.start
    group = rooms.LocalPvP.group
    disconnect = rooms.LocalPvP.disconnect
    see = rooms.LocalPvP.see

    def setUp(self):
        rooms.LocalPvP.setUp(self)
        self.enterContext(patch.object(svc, 'time', pvp.time))
        self.world.transform_locked = AsyncMock(side_effect=self.transform)

    def player(self, school, **kwargs):
        player = rooms.LocalPvP.player(self, school, **kwargs)
        player.session.conn.send = AsyncMock()
        sync.restore(self.props(player))
        return player

    async def transform(self, player, position, yaw, *, source):
        self.assertTrue(player.lock.locked())
        player.actor.body.position, player.actor.body.yaw = position, yaw

    def test_exact_frozen_routes_catalog_and_permission_flags(self):
        from hashlib import sha256
        # Sorted subset from the frozen priority_rpcs scan, trailing newline included.
        self.assertEqual(sha256(('\n'.join(sorted(ROUTES)) + '\n').encode()).hexdigest(),
                         '4313e06dc14057e01917f5906b75111c9d33dc05c79dffb076628f025b743879')
        self.assertEqual([len(ROUTES), len(svc.BATTLE), len(svc.BANK), len(svc.DECLARE), len(svc.FORCE)],
                         [46, 20, 5, 11, 8])
        indirect = {'friend_add_enemy': (2, 0), 'rpc_guild_sit_set_aoi_num': (1, 0)}
        for name, method in ROUTES.items():
            self.assertEqual(method.requires, 'catalog')
            if name in indirect:
                self.assertEqual(method.signatures, {indirect[name]})
            else:
                self.assertEqual(method.signatures, set(self.catalog.get(name).sampled_arities), name)
        self.assertIn('rpc_chiji_gauanzhan_equips', ROUTES)
        verify_permissions(sync.extend(CATALOG))
        for root in sync.FIELDS:
            field = self.schema.children[root]
            self.assertTrue(field.children['hangup_time'].allows(View.STORE))
            self.assertEqual(field.children['report'].allows(View.STORE), root == pvp.OLD)
            self.assertFalse(field.allows(View.OBSERVER))
        saved = {pvp.OLD: dict(hangup_time=3, report={self.a.session.entity.wire_id: 1})}
        sync.restore(saved)
        self.assertEqual(sync.restore(deepcopy(saved)), saved)
        self.assertEqual(saved[pvp.OLD]['hangup_time'], 3)
        self.assertEqual(svc.match_rule(self.tw, pvp.CHIJI)['id'], 10)
        self.assertEqual(svc.match_rule(self.tw, pvp.MOBA)['id'], 27)
        with self.assertRaises(fair.Reject):
            svc.match_rule(self.tw, pvp.OLD)

    async def test_all_battle_routes_reject_absent_or_stale_room(self):
        before = deepcopy(self.props(self.a))
        for name, arity in svc.BATTLE.items():
            events = await request(self.a, name, *([None] * arity))
            self.assertEqual(events[-1][0], 'rpc_show_client_tip', name)
        self.assertEqual(self.props(self.a), before)
        self.assertFalse(pvp.state(self.world).rooms)

    async def fields(self, key):
        self.now = rooms.opened({pvp.OLD: 23, pvp.NEW: 22, pvp.MOBA: 25}[key], 21)
        self.c, self.d = self.player(3), self.player(4)
        for player in (self.a, self.b, self.c, self.d):
            await self.rpc(player, *self.queue_call(key))
        await self.tick(30)
        room = pvp.battle_for(self.world, self.a)
        await self.tick(room.starts - self.now)
        self.assertEqual(room.phase, pvp.FIGHT)
        myself = self.member(self.a)
        partner, = [m for m in room.side(myself.camp) if m is not myself]
        enemy = next(m for m in room.members.values() if m.camp != myself.camp)
        return room, myself, partner, enemy

    async def report_and_idle(self, key):
        room, member, partner, enemy = await self.fields(key)
        method = key + '_report'
        self.assertEqual((await request(self.a, method, enemy.wire))[-1][1]['text_id'], 108896)
        self.assertEqual((await request(self.a, method, member.wire))[-1][1]['text_id'], 108896)
        success = (await request(self.a, method, partner.wire))[-1]
        self.assertEqual(success[1]['event'], 19)
        self.assertEqual(self.props(self.a)[key]['report'], {partner.wire: 1})
        self.assertEqual((await request(self.a, method, partner.wire))[-1][1]['text_id'], 108895)
        self.assertFalse(self.props(self.b)[key]['report'])
        delay = self.tw.get('zhulu_reborn_param', 1)['guaji_delay'] if key == pvp.MOBA else 0
        self.now += delay + 5
        extra = (False,) if key == pvp.MOBA else ()
        for _ in range(2):
            await request(self.a, key + '_add_hangup_time', 50, *extra)
        self.assertEqual(self.props(self.a)[key]['hangup_time'], 5)
        self.assertFalse(room.activity)
        self.assertFalse(room.results)
        self.assertEqual(room.score, {1: 0, 2: 0})
        return room, member, partner, enemy

    async def test_only_bounded_self_samples_reach_the_private_hangup_verdict(self):
        room, member, partner, _ = await self.fields(pvp.OLD)
        rule = self.tw.get('battlefield_hangup', 1)
        elapsed = rule['a_times_start'] + 1
        self.now += elapsed
        await request(self.a, pvp.OLD + '_add_hangup_time', elapsed * 2)
        self.assertEqual(member.hangup_seconds, elapsed)
        room.end = self.now
        results = dict(pvp._verdicts(self.tw, room))
        self.assertTrue(results[member.raw]['hangup'])
        self.assertFalse(results[partner.raw]['hangup'])
        self.assertEqual(results[member.raw]['result'], results[partner.raw]['result'])

    async def exercise_heal(self, key):
        room, member, _, enemy = await self.report_and_idle(key)
        field = self.tw.get(key + '_space', 1)
        no = field['life_buff_no']
        member.hp = 1
        member.attrs['MP'] = 0
        await request(self.a, key + '_add_heal')
        self.assertTrue(self.props(self.a)[key]['in_heal'])
        self.assertIn(no, member.effects)
        before = self.props(self.a)['attr']['HP']
        interval, rate = self.tw.get('buffs', f'{no}_1')['timer_add_HP_RATE']
        self.now += interval
        svc.advance_room(self.world, room, self.now)
        self.assertEqual(member.hp, 1 + int(member.maximum * rate))
        self.assertGreater(member.attrs['MP'], 0)
        self.assertEqual(self.props(self.a)['attr']['HP'], before)
        await request(self.a, key + '_remove_heal')
        self.assertFalse(self.props(self.a)[key]['in_heal'])
        self.assertNotIn(no, member.effects)
        await request(self.a, key + '_add_heal')
        self.a.actor.body.position = enemy.player.actor.body.position
        svc.advance_room(self.world, room, self.now + interval)
        self.assertNotIn(no, member.effects)
        self.assertEqual((await request(self.a, key + '_add_heal'))[-1][1]['text_id'], 108040)
        return room, member

    async def test_old_field_guard_range_heal_removal_idle_report(self):
        await self.exercise_heal(pvp.OLD)

    async def test_new_field_three_effects_and_only_collected_alternative(self):
        room, member = await self.exercise_heal(pvp.NEW)
        numbers = self.tw.get('battlefield_new_buffs', 1)['buff_a_no']
        for no in numbers[:4]:
            svc.collect_field_buff(self.tw, room, member, no, self.now)
        self.assertEqual(len(member.effects), 3)
        self.assertEqual(member.alternative[0], numbers[3])
        await request(self.a, 'battlefield_new_exchange_buff', numbers[0], numbers[4])
        self.assertNotIn(numbers[4], member.effects)
        await request(self.a, 'battlefield_new_exchange_buff', numbers[0], numbers[3])
        self.assertEqual(set(member.effects), set(numbers[1:4]))
        self.assertFalse(self.props(self.a)[room.key]['alternative_buff'])
        await request(self.a, 'battlefield_new_exchange_buff', numbers[1], numbers[0])
        self.assertNotIn(numbers[0], member.effects)

    async def test_moba_event_bindings_traps_supplement_recheck_and_replay(self):
        room, member, partner, _ = await self.report_and_idle(pvp.MOBA)
        self.assertTrue(member.hung_up)
        await request(self.a, 'battlefield_moba_end_hangup')
        self.assertFalse(member.hung_up)
        self.assertEqual(room.zhulu_calculations, (120, 121))
        point = self.tw.get('spaces.s24001.interactPointStuff', 1)
        self.assertEqual(room.points[1].template, point['No'])
        self.assertEqual(room.points[1].body.position, point['position'])
        self.assertEqual(len(room.zhulu_traps), 8)
        incorrect = next(trap for trap in room.zhulu_traps if trap['jiaohu_buff_must'] not in member.effects)
        self.a.actor.body.position = incorrect['position']
        await svc.move_in_room(self.world, room, self.now)
        self.world.transform_locked.assert_not_awaited()
        correct = next(trap for trap in room.zhulu_traps if trap['jiaohu_buff_must'] in member.effects)
        self.a.actor.body.position = correct['position']
        await svc.move_in_room(self.world, room, self.now)
        self.assertEqual(self.a.actor.body.position, correct['chuansong_zuobiao'])
        self.assertIn(correct['trigger_buff'], member.effects)
        self.disconnect(partner.player)
        svc.advance_room(self.world, room, self.now)
        self.now += self.tw.get('zhulu_reborn_param', 1)['start_kick_time']
        extra = self.player(5)
        await self.rpc(extra, *self.queue_call(pvp.MOBA))
        hub = pvp.state(self.world)
        async with hub.lock:
            await svc.expand_queue(self.world, hub, self.now)
        invitation = extra.session.sent[-1][1]
        self.assertEqual(invitation['errcode'], 129303)
        tid = invitation['data']['tid']
        await request(extra, svc.SUPPLEMENT, True, tid, member.camp + 1)
        self.assertIsNone(pvp.battle_for(self.world, extra))
        await request(extra, svc.SUPPLEMENT, True, tid, member.camp)
        self.assertIs(pvp.battle_for(self.world, extra), room)
        self.assertNotIn(partner.raw, hub.by_pid)
        self.assertEqual(self.props(extra)[pvp.MOBA]['is_supplement'], 1)
        self.assertEqual(extra.session.sent[-1][1]['event'], 34)
        replay = await request(extra, svc.SUPPLEMENT, True, tid, member.camp)
        self.assertEqual(replay[-1][0], 'rpc_show_client_tip')
        self.assertEqual(len(room.members), 4)

    async def expanded(self, key, accept, day):
        self.now = rooms.opened(day, 21)
        older = self.player(4, level=self.tw.get('battlefield_level_map', 3)['min_level'])
        for p in (self.a, older):
            await self.rpc(p, *self.queue_call(key))
        hub = pvp.state(self.world)
        self.assertEqual(len(hub.queue), 2)
        self.now += 30
        async with hub.lock:
            await svc.expand_queue(self.world, hub, self.now)
        self.assertEqual(self.a.session.sent[-1][0], svc.ASK_MAP[key])
        await request(older, accept)
        async with hub.lock:
            await svc.expand_queue(self.world, hub, self.now)
        self.assertFalse(hub.rooms)
        await request(self.a, accept)
        async with hub.lock:
            await svc.expand_queue(self.world, hub, self.now)
        self.assertEqual(len(hub.rooms), 1)
        self.assertIs(pvp.battle_for(self.world, older), pvp.battle_for(self.world, self.a))

    async def test_map_expansion_new_service_shares_old_route(self):
        await self.expanded(pvp.NEW, 'battlefield_add_level_map', 22)

    async def test_map_expansion_moba_requires_lower_bracket_consent(self):
        await self.expanded(pvp.MOBA, 'battlefield_moba_add_level_map', 25)

    async def test_map_expansion_fair_requires_queued_duellist(self):
        await self.expanded(fair.SINGLE, 'fair_lunjian_all_map_bucket', 22)

    async def sword_tomb(self):
        self.c = self.player(3)
        self.group((self.a, self.c))
        room = await self.start(pvp.CHIJI)
        pos = pvp._aircraft(self.tw, room, 0)
        for player in (self.a, self.b, self.c):
            await self.rpc(player, 'chiji_leave_feiting', pos)
        return room, self.member(self.a), self.member(self.b), self.member(self.c)

    async def test_sword_tomb_fake_die_only_in_range_and_accepted_action(self):
        from hjyy.services import mounts
        room, actor, other, _ = await self.sword_tomb()
        name = 'chiji_add_fake_dead_buff'
        cfg = self.tw.get(pvp.GROUND, 1)
        self.see(self.a, self.b.actor)
        denied = await request(self.a, name, other.wire)
        self.assertEqual(denied[-1][0], 'rpc_show_client_tip')
        ctx = p10_scene.local(self.world, self.b)
        p10_scene_actions._emotion(self.world, self.b, ctx, 'emotion_begin', (cfg['zhuangsi'][0],), self.now)
        await svc.move_in_room(self.world, room, self.now)
        self.a.session.conn.send.assert_awaited_once()
        self.a.actor.body.position = self.tw.get('spaces.s4006.navipoint', 2)['position']
        self.assertEqual((await request(self.a, name, other.wire))[-1][1]['text_id'], fair.FAR)
        self.see(self.a, self.b.actor)
        await request(self.a, name, other.wire)
        self.assertIn(cfg['fake_dead_buff'], actor.effects)
        self.assertFalse(ctx.emotion)
        self.assertFalse(self.props(self.b)[pvp.CHIJI]['fake_dead'])
        self.assertGreater(other.hp, 0)
        self.assertFalse(room.activity)
        self.assertEqual((await request(self.a, name, other.wire))[-1][0], 'rpc_show_client_tip')
        # The real mount tuple, not a supplied mount number, is cleared.
        horse = next(no for no, r in self.tw.rows['ride_data'].items() if mounts._supports(r, mounts.LAND))
        mode = mounts._modes(self.tw.get('ride_data', horse))[0]
        state = self.props(self.a)
        state['mount'] = dict(is_riding=True, used_mount=str(horse), riding_mode=mode, is_flying=False)
        state['mounts_data'] = dict(has_mounts={horse: -1}, dress_mount=horse, dress_mounts={mounts.LAND: horse})
        mounts.validate(state, self.tw)
        await request(self.a, 'rpc_chiji_single_horse_mount_down')
        self.assertFalse(self.props(self.a)['mount']['is_riding'])
        self.assertEqual(self.props(self.a)['mounts_data']['has_mounts'], {horse: -1})
        self.assertEqual(self.props(self.a)['move_data']['speed'], self.tw.get('move_speed', 1)['run'])

    async def test_sword_tomb_only_dead_ally_can_watch_actual_match_gear(self):
        room, me, enemy, buddy = await self.sword_tomb()
        watch, gear = 'rpc_chiji_guanzhan_avatar', 'rpc_chiji_gauanzhan_equips'
        self.assertEqual((await request(self.a, watch, buddy.wire))[-1][0], 'rpc_show_client_tip')
        pvp._dead(self.world, room, me, self.now, enemy)
        self.assertEqual((await request(self.a, watch, enemy.wire))[-1][0], 'rpc_show_client_tip')
        self.assertEqual((await request(self.a, gear, buddy.wire))[0], ('rpc_chiji_get_avatar_equips_back', {}))
        # TW rewards 68077 and 68097, same temporary gear source as P11.
        pvp._drop_box(self.world, room, buddy, {103197: 1, 3106021: 1})
        box = next(obj for obj in room.boxes.values() if obj.template == 25004)
        self.see(self.c, box)
        await self.rpc(self.c, 'rpc_pick_up_all_chiji_stuff', box.entity.wire_id)
        key, = buddy.spare
        await self.rpc(self.c, 'rpc_equip_chiji_stuff', key.encode())
        self.assertEqual((await request(self.a, watch, buddy.wire))[0][0], 'on_transform_updated')
        reply = (await request(self.a, gear, buddy.wire))[0]
        self.assertEqual(reply[0], 'rpc_chiji_get_avatar_equips_back')
        self.assertEqual(set(reply[1]), {key})
        self.assertEqual(reply[1][key]['No'], 103197)
        self.assertNotIn('BASE_ATTR_RATE', reply[1][key])
        self.assertEqual((await request(self.a, gear, enemy.wire))[0][1], {})
        self.assertFalse(self.props(self.a)[pvp.CHIJI]['chiji_stuffs_data'])
