"""TW 63.1.1.79 server-only draft. TCP loopback and disposable SQLite only."""
import time

from hjyy.services import (b3_collect_look as look, chamber, dyeing, outfits,
                           p9_guanshan as gs, recovery, replace_effects as effects, stacks)
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from hjyy.sync.store import Checkpoints
from tests.integration.lv129_support import Loopback
from tests.unit.test_p9c_guanshan import transfer_args


class Recovery(Loopback):
    async def legacy_login(self, role, change):
        props = role.actor.properties
        args = props.entity_id, props.guid, props.schema, props.version, {}
        await self.restart()
        with Checkpoints(self.config.database) as db:
            db.delivered(db.execute(props.entity_id, db.load(*args), 'legacy', change))
        peer, role = await self.resume(0)
        with Checkpoints(self.config.database) as db:
            saved = db.load(*args).snapshot(View.STORE)
        return peer, role, saved

    async def test_body_two_white_dye_and_46_unwearable_items_never_charge(self):
        peer, role = await self.new_peer(0, school=6, level=129)
        self.assertEqual(self.base(role)['body_type'], 2)
        hair = outfits.UNAVAILABLE_VIEWS.intersection((*look._DYES_7, *look._DYES_10))
        cloth = set()
        for no in outfits.UNAVAILABLE_VIEWS:
            try:
                dyeing._source(self.tw, no)
            except outfits.OutfitError:
                continue
            cloth.add(no)
        self.assertEqual(len(hair | cloth), 46)

        def setup(state):
            state['base']['gold'] = self.tw.get('cloth_color_plan_cost', 2)['price']
            state['equip_views']['has_views'] = dict.fromkeys(hair | cloth | {1657}, -1)
            self.world.normal_items.grant(state, 366003, 160)
            self.world.normal_items.grant(state, 397818, 10)

        await self.edit(role, setup)
        back = 'equips_do_event'
        await self.rpc(peer, 'rpc_dress_equip_view', [1657], 0, back=back)
        before = self.snapshot(role)
        await peer.call('rpc_equip_view_dyeing', 1657, 0, [.5, 0., 1.])
        for no in cloth:
            await peer.call('rpc_unlock_dyeing_plan', no, 1)
        for no in hair:
            self.assertEqual(await self.rpc(peer, 'rpc_hair_dyeing_unlock', no, 1, True,
                                            back='rpc_notice_pop'), [look.INVALID, []])
        self.assertFalse(peer.take(back))
        for name, count in (('rpc_equip_view_dyeing', 1), ('rpc_unlock_dyeing_plan', len(cloth))):
            self.assertEqual(self.server.gaps.counts['outfit', name, 'unsafe_resource'], count)
        after = self.snapshot(role)
        for root in (NORMAL_BAG, 'equip_views'):
            self.assertEqual(after[root], before[root])
        self.assertEqual(after['base']['gold'], before['base']['gold'])
        event, = await self.rpc(peer, 'rpc_equip_view_dyeing', 1657, 0, [.5, 0., 0.], back=back)
        self.assertEqual(event['event'], 9)
        self.assertEqual(self.item_count(role, 366003), 0)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(peer.props['equip_views']['1657']['dyeing_color'], [0, 0, 0])
        self.assertEqual(self.item_count(role, 397818), 10)
        self.assertEqual(self.base(role)['gold'], before['base']['gold'])

    async def test_dormant_white_cannot_replace_the_safe_plan_after_login(self):
        _, role = await self.new_peer(0, school=6, level=129)

        def legacy(state):
            state['equip_views'].update(has_views={1657: -1}, dress_views={1657: dict(index=7)},
                                        dyeing={1657: dict(used_dyeing_plan=1,
                                                          dyeing_plans=[[.5, 0., 0.], [.5, 0., 1.]],
                                                          dyeing_plan_cost=[160, 160], adjust_end_time=[0, 0])})
            state['mounts_data'] = dict(dress_mounts={1: 1}, dress_mount=1)
            return b'dormant'

        peer, role, saved = await self.legacy_login(role, legacy)
        self.assertFalse(saved['mounts_data']['has_mounts'])
        self.assertFalse(saved['mounts_data']['dress_mounts'])
        plan = saved['equip_views']['dyeing'][1657]
        self.assertEqual(plan['used_dyeing_plan'], 0)
        self.assertEqual(plan['dyeing_plans'][1], [.5, 0., 1.])
        name = 'rpc_use_dyeing_plan'
        await peer.call(name, 1657, 1)
        await peer.wait_for(lambda: self.server.gaps.counts['outfit', name, 'unsafe_resource'] == 1)
        self.assertEqual(self.snapshot(role)['equip_views'], saved['equip_views'])
        self.assertEqual(peer.props['equip_views']['1657']['dyeing_color'], [0, 0, 0])

    async def test_body_change_replaces_unsafe_white_before_projection_and_relogin(self):
        peer, role = await self.new_peer(0, school=3, level=129)
        self.assertEqual(self.base(role)['body_type'], 0)

        def setup(state):
            state['equip_views']['has_views'][1657] = -1
            state['base']['gold'] = self.tw.get('cloth_color_plan_cost', 2)['price']
            self.world.normal_items.grant(state, 366003, 320)
            self.world.normal_items.grant(state, 376001, 1)

        await self.edit(role, setup)
        await self.rpc(peer, 'rpc_dress_equip_view', [1657], 0, back='equips_do_event')
        await self.rpc(peer, 'rpc_unlock_dyeing_plan', 1657, 1, back='equips_do_event')
        colors = [[.5, 0., 0.], [.5, 0., 1.]]
        for i, params in enumerate(colors):
            await self.rpc(peer, 'rpc_equip_view_dyeing', 1657, i, params, back='equips_do_event')
        props = role.actor.properties
        self.assertEqual(props.snapshot_root('equip_views', View.OBSERVER)['dress_views'][1657]['dyeing_color'], [255]*3)
        name = 'rpc_change_body_type_by_stuff'
        self.assertEqual(await self.rpc(peer, name, *transfer_args(3, 2)[1:], 376001, back=name + '_back'), [0, {}])
        equip = self.snapshot(role)['equip_views']
        self.assertEqual(equip['dyeing'][1657]['used_dyeing_plan'], 0)
        self.assertEqual(equip['dyeing'][1657]['dyeing_plans'], colors)
        self.assertEqual(props.snapshot_root('equip_views', View.OBSERVER)['dress_views'][1657]['dyeing_color'], [0]*3)
        self.assertEqual(self.item_count(role, 376001), 0)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(role.session.char.body_type, 2)
        self.assertEqual(peer.props['equip_views']['1657']['dyeing_color'], [0]*3)

    async def test_chamber_rollback_alone_is_checkpointed_without_refunding_quota(self):
        _, role = await self.new_peer(0, school=3)
        now = int(time.time())

        def legacy(state):
            state[chamber.BOOK] = {'ts_refresh': now + 86400, '315000': dict(No=315000, buy_count_day=1)}
            return b'clock'

        _, _, saved = await self.legacy_login(role, legacy)
        book = saved[chamber.BOOK]
        self.assertTrue(now <= book['ts_refresh'] <= int(time.time()))
        self.assertEqual(book['315000']['buy_count_day'], 1)

    async def test_old_checkpoint_repairs_before_first_snapshot_and_survives_second_login(self):
        _, role = await self.new_peer(0, school=6, level=129)
        now = int(time.time())

        def legacy(state):
            state['equip_views'].update(has_views={1657: -1, 1559: -1},
                                        dress_views={1657: dict(index=7, dyeing_color=[255]*3)},
                                        dyeing={1657: dict(used_dyeing_plan=0,
                                                          dyeing_plans=[[.5, 0., 1.]],
                                                          dyeing_plan_cost=[160], adjust_end_time=[0])})
            state['mounts_data'] = dict(has_mounts={1: -1, 2: -1, 39: -1},
                                        has_saddles={1: -1, 2: -1},
                                        dressed_mount_saddles={1: 1, 2: 1, 39: 2})
            state[effects.ROOT] = dict(equip_no=14, bag={1: dict(ID=1, ts=now),
                                                         14: dict(ID=14, expire_ts=0),
                                                         18: dict(ID=18, expire_ts=0)})
            state[chamber.BOOK] = {'ts_refresh': now + 86400, '315000': dict(No=315000, buy_count_day=1)}
            return b'legacy'

        peer, role, saved = await self.legacy_login(role, legacy)
        self.assertEqual(saved['equip_views']['has_views'], {1657: -1, 1559: -1})
        self.assertEqual(saved['equip_views']['dress_views'][1657], {'index': 7})
        self.assertEqual(saved['equip_views']['dyeing'][1657]['dyeing_plans'], [[]])
        self.assertEqual(saved['mounts_data']['dressed_mount_saddles'], {1: 1})
        self.assertEqual(saved['mounts_data']['dress_mounts'], {})
        self.assertEqual(saved[effects.ROOT]['bag'][1], dict(ID=1, ts=now))
        self.assertEqual(saved[effects.ROOT]['equip_no'], 0)
        self.assertLessEqual(saved[chamber.BOOK]['ts_refresh'], int(time.time()))
        self.assertEqual(saved[chamber.BOOK]['315000']['buy_count_day'], 1)
        self.assertNotIn('dyeing_color', peer.props['equip_views']['1657'])
        for no in (1, 14, 18):
            self.assertEqual(await self.rpc(peer, 'rpc_replace_ef_equip', no, back='rpc_replace_ef_equip'),
                             [effects.NOT_UNLOCKED, {}])
        await self.restart()
        peer, role = await self.resume(0)
        for root in ('equip_views', 'mounts_data', effects.ROOT, chamber.BOOK):
            self.assertEqual(self.snapshot(role)[root], saved[root])

    async def test_guanshan_round_trip_with_1623_permanent_views_and_effect(self):
        peer, role = await self.new_peer(0, school=8, level=129)
        cfg = self.tw.get('second_school_base_config', 10)
        base = self.base(role)
        catalog = outfits.Outfits(self.tw)
        # Only permanent sources for this school/body. No existing player archive.
        owned = {}
        for no in sorted(self.tw.rows['equip_views']):
            try:
                sources = catalog.owned_sources(base, no, {no: -1})
            except outfits.OutfitError:
                continue
            if any(self.tw.get('stuff_items', k).get('unlock_mode') == 2 for k in sources):
                owned[no] = -1
            if len(owned) == 1623:
                break
        self.assertEqual(len(owned), 1623)
        self.assertIn(1559, owned)

        def ready(state):
            state['equip_views']['has_views'] = owned.copy()
            state['base'].update(second_school=10, second_school_type=1, diamond=100000)
            state[gs.ROOT][10] = dict(level=next(r['cultivate_level'] for r in
                self.tw.rows['second_school_enhance'].values()
                if r['cultivate_no'] == cfg['cultivate_no'] and r.get('is_max')))
            state[gs.ROOT][gs.FINISHED].append(cfg['long_finish_task'])
            self.world.normal_items.grant(state, cfg['long_need_item'], 1)
            state[effects.ROOT].update(equip_no=1, bag={1: dict(ID=1, expire_ts=0)})

        await self.edit(role, ready)
        back = 'rpc_change_body_type_by_stuff_back'
        body = base['body_type']
        self.assertEqual((await self.rpc(peer, gs.CHANGE, *transfer_args(10, body), back=back))[0], 0)
        await self.restart()
        peer, role = await self.resume(0)
        state = self.snapshot(role)
        self.assertEqual(role.session.char.school, 10)
        self.assertEqual(len(state['equip_views']['has_views']), len(owned))
        self.assertNotEqual(owned, state['equip_views']['has_views'])
        self.assertEqual(state['equip_views']['has_views'][1559], -1)
        self.assertEqual(state[effects.ROOT]['equip_no'], 0)
        self.assertEqual(state[effects.ROOT]['bag'][1]['expire_ts'], 0)
        await peer.call('rpc_dress_equip_view', [1559], 0)
        for sale in (13, 14, 15):
            self.assertEqual(await self.rpc(peer, 'mall_buy', 4, sale, 1, back='rpc_mall'),
                             [b'buy', effects.SCHOOL, {}])
        self.assertEqual(state['base']['diamond'], self.base(role)['diamond'])
        self.assertNotIn(1559, self.snapshot(role)['equip_views']['dress_views'])

        def ready_to_return(state):
            state['base']['school_change_info']['last_change_school_time'] -= cfg['change_cd']
            state[gs.ROOT][gs.FINISHED].append(cfg['quit_finish_task'])

        await self.edit(role, ready_to_return)
        self.assertEqual((await self.rpc(peer, gs.CHANGE, *transfer_args(8, body), back=back))[0], 0)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(role.session.char.school, 8)
        self.assertEqual(self.snapshot(role)['equip_views']['has_views'], owned)
        self.assertEqual(await self.rpc(peer, 'rpc_replace_ef_equip', 1, back='rpc_replace_ef_equip'), [0, {}])

    async def test_watermelon_from_both_vendors_and_missing_toy_graphs(self):
        peer, role = await self.new_peer(0, level=129)
        await self.arrive(peer, role, 5, self.tw.get('spaces.s5.interactPointStuff', 1)['position'])
        cost = sum(self.tw.get('npcshop_items', n)['price'] for n in (135, 198))
        await self.edit(role, lambda s: s['base'].update(gold=cost))
        for no in (135, 198):
            self.assertEqual(await self.rpc(peer, 'npcshop_buy', no, 1, back='rpc_npcshop'),
                             [b'buy', 0, {'errcode': 0}])
        root = recovery.IDENTITY_BAG
        key, = (k for k, v in item_entries(self.snapshot(role)[root]) if v['No'] == 341026)
        self.assertEqual(self.snapshot(role)[root][key]['wrap_count'], 2)
        self.assertNotIn(key, self.snapshot(role)[NORMAL_BAG])
        use = 'rpc_stuff_operation_back'
        vine = await self.grant(role, 341905)
        self.assertNotEqual((await self.rpc(peer, 'rpc_use_stuff', vine, back=use))[1], 0)
        self.assertIn(vine, self.snapshot(role)[root])
        self.assertNotIn(130015, role.combat.effects)
        toys = [await self.grant(role, n) for n in (369497, 369831, 369834)]
        point = list(role.actor.body.position)
        before = self.snapshot(role)[NORMAL_BAG]
        for toy in toys:
            await peer.call('rpc_interactcom_use_stuff', toy, point)
        self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', key, back=use),
                         [stacks.USE, 0, {'No': 341026}])
        self.assertEqual(role.combat.effects[130015].duration, 60.)
        self.assertEqual(role.combat.effects[130015].row['TEMPERATURE'], -10.)
        self.assertEqual(self.snapshot(role)[root][key]['wrap_count'], 1)
        self.assertEqual(self.snapshot(role)[NORMAL_BAG], before)
        self.assertFalse(role.b3_scene_runtime.get('objects'))
        self.assertFalse(role.b3_scene_runtime.get('object_cd'))
        collected, = await self.rpc(peer, 'tianji_collect_toy', 369497, back='tianji_toy_do_event')
        self.assertEqual(collected['errcode'], 1)
        toy_key, = (k for k, v in item_entries(self.snapshot(role)['toy_stuffs_data']) if v['No'] == 369497)
        await peer.call('rpc_use_toy_stuff', toy_key)
        await peer.call('rpc_interactcom_use_toy_stuff', toy_key, point)
        self.assertNotEqual((await self.rpc(peer, 'rpc_use_stuff', vine, back=use))[1], 0)
        self.assertFalse(role.b3_scene_runtime.get('objects'))
        self.assertFalse(role.b3_scene_runtime.get('object_cd'))
        await self.restart()
        peer, role = await self.resume(0)
        self.assertIn(toy_key, self.snapshot(role)['toy_stuffs_data'])
        self.assertEqual(self.snapshot(role)[NORMAL_BAG], {k: v for k, v in before.items() if k != toys[0]})
        self.assertEqual(self.snapshot(role)[root][key]['wrap_count'], 1)
        self.assertEqual(await self.rpc(peer, 'rpc_use_stuff', key, back=use),
                         [stacks.USE, 0, {'No': 341026}])
        self.assertNotIn(key, self.snapshot(role)[root])
        self.assertEqual((await self.rpc(peer, 'rpc_use_stuff', key, back=use))[1], stacks.BAD_ID)
