"""TW 63.1.1.79 server-only draft. Real loopback TCP with temporary SQLite only."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import p8_achieve_book as book, p8_ziwei as zw
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.integration.lv129_support import Loopback
from tests.integration.test_dungeon_coop import IDX_MAP


class Wave6C(Loopback):
    def count(self, role, no):
        return sum(row['wrap_count'] for _, row in item_entries(self.snapshot(role)[NORMAL_BAG])
                   if row['No'] == no)

    async def test_old_yayun_progress_notifications_and_claim_once(self):
        peer, role = await self.new_peer(0, level=90, school=4)
        notice = 'rpc_yayun_achieve_finish'
        IDX_MAP[calculate_rpc_index(notice)] = notice

        def old_save(state):
            state['equip_views']['has_views'].update(dict.fromkeys((1115, 1116, 1121, 1122), -1))
            state['yayun_achieve'].update(show_ts=1, achievements={}, charm_score=0, charm_level=0)
            state['base'].setdefault('festival_coins', {})[2000] = 500

        await self.edit(role, old_save)
        await peer.call('rpc_yayun_show_refresh')
        for aid in (532, 548):
            self.assertEqual(await self.read_event(peer, notice), [aid, []])
        ya = peer.props['yayun_achieve']
        self.assertEqual((ya['charm_score'], ya['charm_level']), (35, 2))
        self.assertEqual(ya['achievements']['532'], {'1115': 1, '1116': 1, 'finish': 1})
        self.assertEqual(ya['achievements']['548'], {'1121': 1, '1122': 1, 'finish': 1})
        self.assertNotIn('d_dyeing_used', ya)
        await peer.call('rpc_yayun_show_refresh')
        # Class 2 does not unlock shop 4. Add another permanent outfit
        # without querying first: the purchase must also rebuild the book.
        await peer.call('yayun_bitch_buy_jinfangxiu', {51: 1})
        level_reward = 'achievement_get_reward'
        event, = await self.rpc(peer, level_reward, 1010109, back='achievement_do_event')
        self.assertEqual(event['errcode'], 0)
        self.assertEqual(self.base(role)['festival_coins'][2000], 500)
        self.assertEqual(peer.take(notice), [])
        await self.edit(role, lambda s: s['equip_views']['has_views'].update({830: -1, 831: -1}))
        await peer.call('yayun_bitch_buy_jinfangxiu', {51: 1})
        await peer.wait_for(lambda: peer.props['yayun_shop_data'].get(51, {}).get('count') == 1)
        self.assertEqual(peer.take(notice), [[297, []]])
        self.assertEqual(peer.props['yayun_achieve']['charm_score'], 235)
        self.assertEqual(self.base(role)['festival_coins'][2000], 405)
        self.assertEqual(self.count(role, 301820), 1)

        # The timed reback event is separate from the weekly rank preview.
        # TW yayun_reback_theme_collect[1]: four permanent accessories.
        accessories = [self.tw.get('stuff_items', n)['meshes']
                       for n in (205257, 205420, 205362, 205291)]
        await self.edit(role, lambda s: s['equip_views']['has_views'].update(
            dict.fromkeys(accessories, -1)))
        reback = 'rpc_yayun_reback_event'
        payload = {'event': book.REBACK_EVENT, 'theme_id': 1}
        stamp = book._parse_ts(self.tw.get('yayun_reback_open_index', 1)['time'][0]) + 1

        async def claim(expected):
            handler = self.routes.by_name[reback].handler
            with patch.dict(handler.__globals__, time=SimpleNamespace(time=lambda: stamp)):
                code, data = await self.rpc(peer, reback, payload, back=reback)
            self.assertEqual((code, data['err']), (expected, expected))

        await claim(0)
        self.assertEqual(sorted(aid for aid, _ in peer.take(notice)), [334, 371, 523, 526])
        self.assertEqual(self.count(role, 3105246), 1)
        saved = deepcopy(peer.props['yayun_achieve'])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props['yayun_achieve'], saved)
        await peer.call('rpc_yayun_show_refresh')
        await claim(book.REBACK_REWARDED_ERR)
        event, = await self.rpc(peer, level_reward, 1010109, back='achievement_do_event')
        self.assertEqual(event['errcode'], book.ERR_REWARD_HAS_GET)
        self.assertEqual(self.count(role, 3105246), 1)
        self.assertEqual(peer.take(notice), [])
        self.assertEqual(peer.props['yayun_achieve'], saved)
        self.assertEqual(self.base(role)['festival_coins'][2000], 405)

    async def test_fast_ziwei_stop_break_continue_and_restart(self):
        peer, role = await self.new_peer(0, level=129)
        upgrade = self.tw.get('ziwei_upgrade_cost', 1)
        inner = self.tw.get('ziwei_break_inner_limit', 5)
        stone, pill = upgrade['level_up_item'][0], inner['level_up_item'][0]
        await self.grant(role, stone, 600)
        await self.grant(role, pill, inner['level_up_item_num'][0])
        gold = 3_000_000
        await self.edit(role, lambda s: s['base'].update(gold=gold))

        async def train(times, code=0):
            event, = await self.rpc(peer, 'rpc_ziwei_doushu_upgrade', times, back='ziwei_do_event')
            self.assertEqual((event['event'], event['errcode']), (b'e_ziwei_upgrade', code))
            return event['data']

        data = await train(180)
        self.assertEqual(data['count'], 96)
        self.assertEqual({key: row['exp'] for key, row in data['mingpu_dict'].items()},
                         {f'{d}_1_0': 2400 for d in zw.DIRECTIONS})
        self.assertEqual(peer.props[zw.ROOT]['upgrade_daily_times'], 96)
        self.assertEqual((self.count(role, stone), self.base(role)['gold']), (315, gold - 950500))
        self.assertEqual(await train(1, 143151), {})
        self.assertEqual((self.count(role, stone), self.base(role)['gold']), (315, gold - 950500))
        self.assertEqual(self.snapshot(role)[zw.ROOT]['upgrade_daily_times'], 96)
        event, = await self.rpc(peer, 'rpc_ziwei_doushu_break', back='ziwei_do_event')
        self.assertEqual((event['errcode'], event['data']['inner_break']), (0, 1))
        self.assertEqual(self.count(role, pill), 0)
        data = await train(1)
        self.assertEqual(sum(row['exp'] for row in data['mingpu_dict'].values()), 100)
        self.assertEqual(sorted(n['level'] for n in peer.props[zw.ROOT]['level'].values()), [5, 5, 5, 6])
        self.assertEqual(peer.props[zw.ROOT]['upgrade_daily_times'], 97)
        saved = deepcopy(peer.props[zw.ROOT])
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props[zw.ROOT], saved)
        self.assertEqual(self.count(role, stone), 312)
        self.assertEqual(self.base(role)['gold'], gold - 960500 - inner['level_up_bronze'])

    async def test_zhan_wuji_48_pills_and_legacy_exp(self):
        peer, role = await self.new_peer(0, level=90, school=4)
        manager = 'rpc_skill_manager'
        IDX_MAP[calculate_rpc_index(manager)] = manager
        key = await self.grant(role, 324001, 48)
        score, gold = self.snapshot(role)['attr']['XIUWEI'], self.base(role).get('gold', 0)
        self.assertEqual(self.snapshot(role)['skills'][413]['_level'], 1)
        for i in range(1, 49):
            self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back'),
                             [1, 0, {'No': 324001}])
            if i in (10, 38):
                self.assertEqual(await self.read_event(peer, manager), [b'enhance', 0, {'ID': 413}])
            stage = 1 + (i >= 10) + (i >= 38)
            skill = peer.props['skills'][413]
            self.assertEqual((skill['_level'], skill['exp']), (stage, i * 10 - (0, 100, 380)[stage - 1]))
            self.assertEqual(peer.props['attr']['XIUWEI'], score + 20 * (stage - 1))
        self.assertEqual(peer.take(manager), [])
        self.assertEqual(self.count(role, 324001), 0)
        self.assertEqual(self.base(role).get('gold', 0), gold)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props['base']['max_xiuwei'], score + 40)
        self.assertEqual(peer.props['skills'][413]['exp'], 100)
        self.assertEqual(peer.props['skills'][413]['_level'], 3)
        # Before this change some checkpoints stored all 480 exp at level 1.
        await self.edit(role, lambda s: s['skills'][413].update(_level=1, exp=480))
        self.assertEqual(await self.rpc(peer, 'skill_quick_enhance', [413], back=manager),
                         [b'quick_enhance_all', 0, {'skills': {413: 3}}])
        self.assertEqual(peer.props['skills'][413]['exp'], 100)
        self.assertEqual(peer.props['attr']['XIUWEI'], score + 40)
        self.assertEqual(self.base(role).get('gold', 0), gold)

    async def test_permanent_outfit_and_mount_notify_once_and_repair_silently(self):
        peer, role = await self.new_peer(0, level=129, school=4)
        notice = 'rpc_yayun_achieve_finish'
        IDX_MAP[calculate_rpc_index(notice)] = notice
        # yayun_achievement[532] pays 6 for the crown, 20 for both pieces.
        # stuff_items[206143] has button 1611 and grants ride 121 (1409).
        for number, score, aid in ((201444, 6, None), (202444, 20, 532), (206143, 100, 1409)):
            key = await self.grant(role, number)
            self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', key, back='rpc_stuff_operation_back'),
                             [1, 0, {'No': number}])
            self.assertEqual(peer.props['yayun_achieve']['charm_score'], score)
            if aid:
                self.assertEqual(await self.read_event(peer, notice), [aid, []])
                self.assertEqual(peer.props['yayun_achieve']['achievements'][str(aid)]['finish'], 1)
            self.assertEqual(self.count(role, number), 0)
        self.assertEqual(peer.props['mounts_data']['has_mounts'][121], -1)
        saved = deepcopy(peer.props['yayun_achieve'])
        await self.rpc(peer, 'rpc_get_attr', [b'XIUWEI'], back='rpc_get_attr_back')
        self.assertEqual(peer.take(notice), [])
        for stale in (False, True):
            if stale:
                await self.edit(role, lambda s: s['yayun_achieve'].update(achievements={}, charm_score=0))
            await self.restart()
            peer, role = await self.resume(0)
            self.assertEqual(peer.props['yayun_achieve'], saved)
            self.assertEqual(self.checkpoint(role)['yayun_achieve']['charm_score'], 100)
            await peer.call('rpc_yayun_show_refresh')
            await self.rpc(peer, 'rpc_get_attr', [b'XIUWEI'], back='rpc_get_attr_back')
            self.assertEqual(peer.take(notice), [])
            saved = deepcopy(peer.props['yayun_achieve'])

    def checkpoint(self, role):
        # Read the committed document without rerunning the login repair.
        props = role.actor.properties
        with Checkpoints(self.config.database) as db:
            return db.load(props.entity_id, props.guid, props.schema, props.version, {}).snapshot(View.STORE)

    async def test_bad_mount_selection_is_persisted_before_logout(self):
        _, role = await self.new_peer(0, level=129)
        props = role.actor.properties
        await self.restart()

        def old_save(state):
            state['mounts_data'].update(has_mounts={166: -1}, dress_mount=166, dress_mounts={1: 166})
            state['mount'].update(is_riding=True, used_mount='166', riding_mode=5)
            # Only the invalid selection should trigger a checkpoint rewrite.
            book.restore_yayun(state, self.tw)
            return b'legacy'

        with Checkpoints(self.config.database) as db:
            stored = db.load(props.entity_id, props.guid, props.schema, props.version, {})
            db.delivered(db.execute(props.entity_id, stored, 'legacy_mount', old_save))
        for attempt in range(2):
            if attempt:
                await self.restart()
            peer, role = await self.resume(0)
            for state in (peer.props, self.checkpoint(role)):
                mount, data = state['mount'], state['mounts_data']
                self.assertFalse(mount['is_riding'])
                self.assertFalse(mount['used_mount'])
                self.assertEqual(mount['riding_mode'], 0)
                self.assertEqual((data['dress_mount'], data['dress_mounts']), (-1, {}))
                self.assertEqual(data['has_mounts'], {166: -1})

    async def test_ziwei_live_and_login_bonuses_follow_realm_config(self):
        # TW 1_1_0 through 4_1_0 all reach level 5 after 96 paid steps.
        stone = self.tw.get('ziwei_upgrade_cost', 1)['level_up_item'][0]

        def stats(peer):
            return tuple(peer.props['attr'][key] for key in ('XIUWEI', 'M_ATK_MAX'))

        for index, draft in enumerate((True, False)):
            self.assertIs(self.server.config.draft_kill_rewards, draft)
            peer, role = await self.new_peer(index, level=129, school=4)
            await self.grant(role, stone, 285)
            await self.edit(role, lambda s: s['base'].update(gold=950500))
            before = stats(peer)
            event, = await self.rpc(peer, 'rpc_ziwei_doushu_upgrade', 96, back='ziwei_do_event')
            self.assertEqual((event['errcode'], event['data']['count']), (0, 96))
            trained = stats(peer)
            if draft:
                self.assertGreater(trained[0], before[0])
                self.assertGreater(trained[1], before[1])
                boosted = trained
            else:
                self.assertEqual(trained, before)
            # Invert the switch before login to rule out cached totals.
            self.config = replace(self.config, draft_kill_rewards=not draft)
            await self.restart()
            peer, _ = await self.resume(index)
            self.assertEqual(peer.props[zw.ROOT]['upgrade_daily_times'], 96)
            self.assertEqual(stats(peer), before if draft else boosted)
