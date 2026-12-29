"""TW 63.1.1.79 server-only draft. Real loopback RPCs and temporary SQLite."""
from random import Random
import time
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_p10_fuben_shop
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b2_guild_force as force, guild, guild_skills, mall, p8_achieve_book as book
from hjyy.services import p8_renwuzhi as persona, p10_fuben_shop as fuben, p11_dmj as dmj
from hjyy.services import replace_effects, shop
from hjyy.services.item_routing import GRANT_BAGS
from hjyy.storage import guild as store
from hjyy.sync.b2_guild_force import LOCAL
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.integration import test_wave_p9_p10_p11 as prior
from tests.integration.lv129_support import Loopback
from tests.integration.test_dungeon_coop import IDX_MAP


class Economy(Loopback):
    async def npc(self, peer, no, code):
        self.assertEqual(await self.rpc(peer, 'npcshop_buy', no, 1, back='rpc_npcshop'),
                         [b'buy', code, {'errcode': code}])

    async def order(self, peer, kind, no, count, code):
        self.assertEqual(await self.rpc(peer, 'rpc_shop_buy', kind, no, count, back='rpc_shop_buy'),
                         [code, kind, [] if code else [[no, count]]])

    async def test_refusals_keep_three_shops_bags_balances_and_limits(self):
        peer, role = await self.new_peer(0, level=129, school=1)
        mentor_row = self.tw.get('npcshop_items', 2891)
        effect = self.tw.get('stuff_items', 204022)['effect_change'][0][0]

        def fund(state):
            state['base'].update(diamond=100000, fuben_high=100000, festival_coins={2000: 7600})
            state['mentor'].update(mentor_level=mentor_row['mentorship_level_limit'],
                                   taolizhi=mentor_row['price'])
            state[replace_effects.ROOT]['bag'][effect] = dict(ID=effect, ts=int(time.time()), expire_ts=0)

        await self.edit(role, fund)
        await self.grant(role, 301820, 4)
        await self.order(peer, 12, 5, 2, mall.FORBIDDEN)
        await self.order(peer, 12, 5, 1, 0)

        def balances():
            data = self.snapshot(role)
            keys = ('diamond', 'fuben_high', 'festival_coins')
            return ({key: data['base'][key] for key in keys}, data['mentor']['taolizhi'],
                    {k: data.get(k) for k in (*GRANT_BAGS, 'mall_data', book.SHOP, shop.SHOP, fuben.ROOT)})

        before = balances()
        for kind, no in ((6, 229), (2, 6), (2, 7)):
            self.assertEqual(await self.rpc(peer, 'mall_buy', kind, no, 1, back='rpc_mall'),
                             [b'buy', mall.FORBIDDEN, {}])
        await self.order(peer, 12, 5, 1, mall.FORBIDDEN)
        await self.order(peer, 12, 25, 1, replace_effects.PERMANENT)
        await self.order(peer, 13, 1, 1, mall.FORBIDDEN)
        await self.npc(peer, 2891, shop.FORBIDDEN)
        for no in (283, 284):
            await self.order(peer, 16, no, 1, fuben.LOCKED)
        self.assertEqual(balances(), before)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(balances(), before)
        await self.order(peer, 12, 5, 1, mall.FORBIDDEN)
        self.assertEqual(balances(), before)

    async def test_story_credit_hongfu_and_yueli_persist_without_reconverting_free_diamond(self):
        peer, role = await self.new_peer(0, level=129, school=1)
        goods = {no: self.tw.get('npcshop_items', no) for no in (3936, 623, 647)}

        def fund(data):
            data['base'].update(yueli=goods[647]['price'], token_hongfu=goods[623]['price'],
                                free_diamond=goods[647]['price'], festival_coins={2000: 25})
            persona.grant_persona_reward(data, self.tw, self.world.normal_items, 83208, Random(1), [])

        await self.edit(role, fund)
        self.assertEqual(self.base(role)['festival_coins'][1157], goods[3936]['price'])
        for no, row in goods.items():
            await self.npc(peer, no, 0)
            self.assertEqual(self.item_count(role, row['prop_equip_no']), 1)
            self.assertEqual(peer.props[shop.SHOP][no]['count'], 1)
        for _ in range(2):
            await self.restart()
            peer, role = await self.resume(0)
            base = peer.props['base']
            self.assertEqual((base['token_hongfu'], base['yueli'], base['free_diamond']),
                             (0, 0, goods[647]['price']))
            self.assertEqual(base['festival_coins'], {1157: 0, 2000: 25})
            for no, row in goods.items():
                await self.npc(peer, no, shop.LIMIT if row['limit_max'] == 1 else shop.LACK)
                self.assertEqual(self.item_count(role, row['prop_equip_no']), 1)

    async def test_solo_boss_clear_unlocks_shop_and_survives_restart(self):
        await self.private_clock()
        self.now -= 7 * 86400  # Same TW week, with the dungeon and shop clocks aligned.
        peer, role = await self.new_peer(0, level=129, school=1)

        def prepare(state):
            # Use the archived tier. No synthetic completion, floor or shop stamp.
            state[dmj.SOLO]['duanwei'] = self.tw.get('dmj_single_duanwei', 11)['id']
            state['base'].update(fuben_low=5000, fuben_share=280)

        await self.edit(role, prepare)
        with patch.object(imp_p10_fuben_shop, 'time', SimpleNamespace(time=lambda: self.now)):
            await self.order(peer, 16, 269, 1, fuben.LOCKED)
            await self.order(peer, 16, 278, 7, fuben.LIMIT)
            await peer.call('rpc_trial_single_enter_space', 1)
            await self.acknowledge_transfer([peer], [role])
            run = self.pve.instance_for_player(role)
            self.assertEqual(self.snapshot(role)[fuben.ROOT]['jf_level_up_time'], 0)
            self.now += 7
            await prior.Live.defeat(self, run)
            self.assertEqual(run.phase, dmj.PASS)
            self.assertEqual(self.snapshot(role)[fuben.ROOT]['jf_level_up_time'], run.cleared_at)
            await peer.call('rpc_trial_single_giveup')
            await peer.wait_for(lambda: run.phase == dmj.GIVEUP)
            await peer.call('rpc_dmj_single_set_resume_reward_num', False)
            await self.acknowledge_transfer([peer], [role])
            await self.order(peer, 16, 269, 1, 0)
            await self.order(peer, 16, 278, 7, 0)
            self.now += 1
            result, = await self.rpc(peer, 'trial_single_change_duanwei', False, back='rpc_trial_single_back')
            self.assertEqual(result['errcode'], 0)
            self.assertEqual(self.snapshot(role)[dmj.SOLO]['duanwei'], run.tier - 1)
            await self.restart()
            peer, role = await self.resume(0)
            self.assertEqual(peer.props[fuben.ROOT]['jf_level_up_time'], self.now)
            await self.order(peer, 16, 269, 1, fuben.LIMIT)
            self.assertEqual((self.base(role)['fuben_low'], self.base(role)['fuben_share']), (0, 0))

    async def test_saved_hall_and_shared_stock_checked_in_member_transaction(self):
        peer, role = await self.new_peer(0, level=129, school=1)
        gid = await self.found_guild([role], funds=0)
        skill = 'rpc_guild_learn_skill'
        buy = 'rpc_guild_buy_stuff'

        async def request(name, **kwargs):
            back = name + '_back'
            IDX_MAP[calculate_rpc_index(back)] = back
            await self.keyword_call(peer, name, **kwargs)
            return (await self.read_event(peer, back))[0]

        costs = guild_skills.consumed(self.tw, dict.fromkeys(range(14, 21), 1))
        row = self.tw.get('guild_mall_prop', 87)
        old = int(time.time()) - 7 * 86400

        def setup(state):
            state['base'].update(costs, silver=row['price1'][1])
            state[LOCAL]['refreshed'] = old
            state['guild']['item_times'][87] = row['max_buy_per']

        await self.edit(role, setup)
        self.assertEqual(await request(skill, skill_id=14), guild_skills.SKILL_LOCKED)
        (_, no, level), = self.tw.get('guild_skill_data', 14)['unlock_build_id_level']
        building = {no: {'buildings': {no: dict(state=2, level=level)}}}
        ledger = dict(guild_home_world={'building_info': building}, guests={25: dict(is_hire=True, level=1)})
        total = force.stock(self.tw, ledger, old)[87]
        force.reserve(self.tw, ledger, old, 87, total)
        await self.server.db.chat(store.atomic, force._save, gid, ledger)
        info = (await guild.viewer_data(self.world, role.session.char.id))['__cc_guild__']
        self.assertEqual(info['guild_home_world']['building_info'], building)
        self.assertEqual(info['yanwu_level'], level)
        for no in range(14, 21):
            self.assertEqual(await request(skill, skill_id=no), 0)
        self.assertEqual(await request(buy, prop_id=87, num=1), 0)
        self.assertEqual(self.base(role)['silver'], 0)
        await self.restart()
        peer, role = await self.resume(0)
        state = self.snapshot(role)
        self.assertEqual(state['guild']['item_times'], {87: 1})
        self.assertEqual(state['guild']['guild_skill_level'], dict.fromkeys(range(14, 21), 1))
        self.assertTrue(all(state['base'][k] == 0 for k in costs))
        self.assertEqual((await self.server.db.chat(force._load, gid))['sold'], {87: 1})
        self.assertEqual(await request(skill, skill_id=14), guild_skills.LACK_DKP)

    async def test_expired_chat_frame_removed_before_login_projection_and_friend_dict(self):
        peer, role = await self.new_peer(0, school=1)
        frame = self.tw.get('chat_custom_stuffs', 3105010)['custom_no']
        key = await self.grant(role, 3105010)
        IDX_MAP[calculate_rpc_index('chat_do_event')] = 'chat_do_event'
        self.assertEqual((await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back'))[1], 0)
        await self.read_event(peer, 'chat_do_event')
        event, = await self.rpc(peer, 'chat_use_custom_show', 'touxiang', frame, back='chat_do_event')
        self.assertEqual(event['errcode'], 0)
        expired = int(time.time()) - 1
        await self.edit(role, lambda s: s['chat']['custom_show_expire_ts']['touxiang'].update({frame: expired}))
        self.assertEqual(self.snapshot(role)['chat']['custom_show']['touxiang'], frame)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertNotIn('touxiang', peer.props['chat']['custom_show'])
        # Read the checkpoint before logout or another login can repair it again.
        props = role.actor.properties
        with Checkpoints(self.config.database) as db:
            saved = db.load(props.entity_id, props.guid, props.schema, props.version, {}).snapshot(View.STORE)
        self.assertNotIn('touxiang', saved['chat']['custom_show'])
        self.assertEqual(saved['chat']['custom_show_expire_ts']['touxiang'][frame], expired)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertNotIn('touxiang', self.snapshot(role)['chat']['custom_show'])
        self.assertEqual(await self.rpc(peer, 'tianjige_get_friend_achievement',
                                        back='tianjige_get_friend_achievement_back'), [0, {}])
