"""TW 63.1.1.79, detached data and private checkpoints. server-only draft."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.app import Server
from hjyy.protocol.entity_id import new_id
from hjyy.services import (b2_zongmen as sect, b3_collect_look as look, bath, chapter,
                           chapter_rules as rules, economy_core as clock, p8_jieyi as jieyi,
                           p11_dmj, runtime, scletter, task_receiver, xingdang_specials as specials,
                           zongmen_draw)
from hjyy.services.tables import TableError
from hjyy.services.tw_contracts import sync_event
from hjyy.services.tw_data import TwData
from hjyy.sync import live, p10_inventory, tw_permissions
from hjyy.sync.schema import Flag, View
from hjyy.sync.store import Checkpoints, _dump
from hjyy.sync.zongmen import ROOT
from tests.unit import (test_b2_zongmen as sect_cases, test_p7b_xingdang_growth as career,
                        test_p8d_social as social)

DAY = 86400
MONDAY = int(datetime(2026, 12, 28, 5, tzinfo=clock.TZ).timestamp())


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def test_daily_loot_count_persisted_across_rollback_and_return(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(tmp) / 'daily.sqlite'
        pid = new_id()
        cfg = self.tw.get('antique_dunhuang_config', 1)
        pools = self.tw.get('rewards', cfg['gudong_cailiao_reward'])['random_stuff_list']
        candidates = {no for pool in pools for no, _, _ in pool}
        for i, (stamp, paid) in enumerate(((MONDAY, 1), (MONDAY - 7 * DAY, 1),
                                           (MONDAY - 1, 1), (MONDAY, 1), (MONDAY + DAY, 2))):
            with Checkpoints(path) as db:
                state = db.load(pid, i + 1, career.SCHEMA, live.LIVE_VERSION, career.character(identity=2))

                def claim(doc):
                    code, _ = specials.daily_material(doc, self.tw, stamp, bound=True)
                    return str(code).encode()

                receipt = db.execute(pid, state, f'claim-{i}', claim)
                self.assertEqual(int(receipt.result), specials.OK if i in (0, 4)
                                 else specials.ERR_ANTIQUE_HAVE_GET_DAILY_MATERIAL)
                data = state.snapshot(View.STORE)
                self.assertEqual(sum(career.count(data, n) for n in candidates), paid * len(pools))

    def test_drink_and_gift_day_and_week_watermarks(self):
        data, ledger = {}, {}
        state = specials.haoxia_of(data, self.tw, MONDAY)
        state.update(task_num_today=1, pvp_cnt_today=1, haoxia_value_week=1)
        state.pop('week')  # Pre-EW10 checkpoint, first login during a rollback.
        name = look.CLUES[0]
        clue = next(n for n, row in self.tw.rows['tianjige_ming_sheng_clue_data'].items()
                    if row.get('help'))
        source = {'ming_sheng_clues': {clue: MONDAY}}
        limit = self.tw.get('tianjige_ming_sheng_config', 1)['daygift_limit']
        for _ in range(limit):
            look.clue_gift(self.tw, source, {}, ledger, name, clue, MONDAY)
        for stamp in (MONDAY - 7 * DAY, MONDAY - 1, MONDAY, MONDAY + DAY - 1):
            data, ledger = deepcopy(data), deepcopy(ledger)
            state = specials.haoxia_of(data, self.tw, stamp)
            self.assertEqual([state[k] for k in ('task_num_today', 'pvp_cnt_today', 'haoxia_value_week')],
                             [1, 1, 1])
            with self.assertRaises(look.Refused):
                look.clue_gift(self.tw, source, {}, ledger, name, clue, stamp)
        look.clue_gift(self.tw, source, {}, ledger, name, clue, MONDAY + DAY)
        self.assertEqual(ledger['gift_count'], 1)
        state = specials.haoxia_of(data, self.tw, MONDAY + DAY)
        self.assertEqual((state['task_num_today'], state['pvp_cnt_today'], state['haoxia_value_week']),
                         (0, 0, 1))
        self.assertEqual(specials.haoxia_of(data, self.tw, MONDAY + 7 * DAY)['haoxia_value_week'], 0)

    def test_sect_purchase_gather_sweep_reject_rollback_and_reopen(self):
        f = sect_cases.SectTests()
        f.setUp()
        no = f.goods['goods_no']
        f.sect.buy(f.shop, no, 1)
        self.assertEqual(zongmen_draw.held(f.state, f.book), 1)
        f.state[ROOT]['shop_buy_cnt'][no] = f.goods['limit_max']
        f.obj['towers'] = {1: {'passed': 1}}
        f.sect.sweep(1)
        f.sect.quick(1, {0: 1001})
        f.sect.refresh([], 0)
        eid = next(iter(f.obj['events']))
        limit = f.tw.get('zongmen_random_events_common', 1)['max_caiji']
        f.obj.update(event_day=f.sect.day, r_num=limit)
        for stamp in (f.now - 7 * DAY, f.now - DAY, f.now):
            cur = sect.Sect(f.state, f.tw, stamp)
            for fn, args in ((cur.buy, (f.shop, no, 1)), (cur.sweep, (1,)),
                             (cur.event_cmd, (1, 8, {'eid': eid}))):
                with self.assertRaises(sect.Refused):
                    fn(*args)
            self.assertEqual(f.obj['r_num'], limit)
            self.assertEqual(zongmen_draw.held(f.state, f.book), 1)
        new = sect.Sect(f.state, f.tw, f.now + DAY)
        new.buy(f.shop, no, 1)
        new.sweep(1)
        self.assertEqual(zongmen_draw.held(f.state, f.book), 2)
        self.assertEqual(f.obj['towers'][1]['sweep_day'], new.day)
        new.settle()
        new.refresh([], 0)
        eid = next(k for k, v in f.obj['events'].items() if v['state'] == 0 and v['expire'] > new.now)
        new.event_cmd(1, 8, {'eid': eid})
        self.assertEqual(f.obj['r_num'], 1)

    def test_all_seven_school_goals_and_legacy_scalar_cannot_authorize(self):
        schools = set()
        for row in self.tw.rows['tasks'].values():
            if row.get('task_play_finish') != (scletter.GAME,):
                continue
            school, = row['school_no']
            schools.add(school)
            data = {'base': {'school': school}, chapter.TASKS: {}}
            tid = chapter._start(data[chapter.TASKS], row['no'])
            item = data[chapter.TASKS][tid]
            item[rules.GAMEPLAY] = 8
            task_receiver.refresh(data, self.tw)
            self.assertIn(rules.GAMEPLAY, rules.missing(self.tw, row, item))
            self.assertEqual(scletter._task(self.tw, data[chapter.TASKS], school)[0], tid)
            self.assertEqual(rules.play_quota(row), self.tw.get('scletter_setting', 1)['agree_limit'])
        self.assertEqual(len(schools), 7)

    def test_bath_legacy_credit_uses_game_key_and_private_map(self):
        data = {'base': {'school': 3}, chapter.TASKS: {}}
        tid = chapter._start(data[chapter.TASKS], 2832)
        item = data[chapter.TASKS][tid]
        item[rules.GAMEPLAY] = 1
        task_receiver.refresh(data, self.tw)
        for view in (View.OWNER, View.STORE):
            self.assertEqual(live.CATALOG.project(data, view)[chapter.TASKS][tid][rules.PLAY_TIMES],
                             {25: 1})
        self.assertNotIn(chapter.TASKS, live.CATALOG.project(data, View.OBSERVER))
        item[rules.PLAY_TIMES] = {2832: 1}
        with self.assertRaises(live.FieldError):
            rules.validate(self.tw, item, self.tw.get('tasks', 2832))

    def test_wallet_named_scores_do_not_become_festival_tokens(self):
        state = {'base': {'level': 129}}
        pack = p11_dmj.reward(self.tw, state, [91089, 70377])
        base = state['base']
        self.assertEqual((base['guild_building_score'], base['guild_dkp'], base['reversi_coins']),
                         (336, 630, 10))
        self.assertEqual(pack['tokens'], {3: 45000})
        self.assertNotIn('festival_coins', base)
        self.assertNotIn('reversi_coins', live.CATALOG.project(state, View.OBSERVER)['base'])

    def test_v2_migration_removes_only_retired_mentor_stamp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        db = self.enterContext(Checkpoints(Path(folder) / 'old.sqlite'))
        pid, key = new_id(), new_id().hex()
        data = {'mentor_stuffs_data': {key: dict(No=313001, index=1, wrap_count=1, ts_got=MONDAY)}}
        db.db.execute('INSERT INTO sync_state VALUES (?,?,?,?)', (pid, 2, 1, _dump(data)))
        db.db.commit()
        for _ in range(2):
            state = db.load(pid, 1, live.CATALOG, live.LIVE_VERSION, {}, migrations=live.MIGRATIONS)
            self.assertEqual(state.revision, 2)
            self.assertEqual(state.snapshot(View.STORE)['mentor_stuffs_data'][key],
                             dict(No=313001, index=1, wrap_count=1))

    def test_recursive_dynamic_item_permissions_and_owner_ids(self):
        for root, _ in p10_inventory.STACK_TABS.values():
            bag = live.CATALOG.children[root]
            fields = {**bag.item.children, 'ts_got': replace(bag.item.children['ts_got'],
                                                              flags=Flag.OWN_CLIENT)}
            unsafe = replace(bag, item=replace(bag.item, children=fields))
            with self.subTest(root=root), self.assertRaises(TableError):
                tw_permissions.verify_permissions(replace(live.CATALOG, children={root: unsafe}))
        key, signer = new_id(), new_id()
        raw = {'elite_chef_shop': {key.hex(): {}}, 'votes': {key: {}},
               'roll_votes': {key: {'votes': {signer: {}}}},
               'bqk_data': {1: {1: {1: {'point_data': {1: {'unlocked': 1}}}}}}}
        owner = live.CATALOG.project(raw, View.OWNER)
        for name in ('votes', 'roll_votes'):
            self.assertEqual(owner[name][key]['ID'], key)
        self.assertEqual(owner['roll_votes'][key]['votes'][signer]['ID'], signer)
        self.assertEqual(owner['elite_chef_shop'][key.hex()]['ID'], key.hex())
        ring = owner['bqk_data'][1][1][1]
        self.assertEqual((ring['ID'], ring['point_data'][1]['ID']), (1, 1))
        self.assertEqual(live.CATALOG.project(raw, View.OBSERVER), {})
        self.assertEqual(live.CATALOG.project(raw, View.STORE),
                         {k: raw[k] for k in ('elite_chef_shop', 'bqk_data')})


class AsyncContracts(unittest.IsolatedAsyncioTestCase):
    async def test_task_group_error_and_independent_shutdown(self):
        async def failing():
            raise RuntimeError('periodic')

        task = asyncio.create_task(failing())
        await asyncio.sleep(0)
        app = NS(_errors=[])
        app._stop_step = Server._stop_step.__get__(app)
        festival = AsyncMock(side_effect=ValueError('festival'))
        shutdown = AsyncMock()
        world = NS(app=app, _war_task=task, festivals=NS(close=festival), p11_pve=NS(shutdown=shutdown))
        with patch.object(runtime.pvp, 'close', AsyncMock(side_effect=OSError('pvp'))):
            await runtime.World.stop_activities(world)
        self.assertIsNone(world._war_task)
        shutdown.assert_awaited_once()
        self.assertEqual(list(map(str, app._errors)), ['periodic', 'pvp', 'festival'])

    async def test_movie_expiry_rechecks_commit_scene_and_epoch(self):
        done = {}
        props = NS(snapshot_root=lambda name, _: done if name == chapter.FINISHED else {})
        actor = NS(guid=1, body=NS(spaceno=rules.SHIP), properties=props)
        player = NS(actor=actor, pending=False, story_movie=None, view=NS(epoch=2),
                    session=NS(state='IN_GAME'))
        leave = AsyncMock()
        world = NS(visits=NS(leave_ship=leave), players={1: player}, app=NS(config=NS(auto_chapter=True)))
        movie = chapter.StoryMovie(rules.END, new_id().hex(), 2)
        await chapter.movie_expired_locked(world, player, movie)
        self.assertFalse(done)
        done[rules.END] = True
        await chapter.movie_expired_locked(world, player, replace(movie, epoch=1))
        leave.assert_not_awaited()
        await chapter.movie_expired_locked(world, player, movie)
        leave.assert_awaited_once_with(player)

    async def test_bath_observer_echo_and_server_position(self):
        tw = TwData.load()
        place = tw.get('bath_place', 1)
        body = NS(spaceno=place['map_id'], position=place['bath_pos'], yaw=0.)
        actor = NS(guid=1, sync=Mock(), body=body)
        world = NS(tw=tw)
        session = NS(app=NS(world=world), entity=NS(guid=1), state='IN_GAME', log=Mock())
        player = NS(lock=asyncio.Lock(), session=session, actor=actor, pending=False, view=NS(epoch=1),
                    bath_session=bath.Session(1, 1, 1., ()), bath_exit_echo=False)
        world.players = {1: player}
        start, end = sync_event('Bath'), sync_event('BathEnd')
        anim = tw.get('bath_perfume', 0)['bath_anim']
        payload = dict(anim=anim.encode(), _pos_=list(place['bath_pos']), _yaw_=0.)
        with patch.object(bath, 'root', return_value={}), patch.object(bath, '_check', return_value=0):
            self.assertFalse(await bath.observer_sync(session, sync_event('Gesture'), {}))
            self.assertTrue(await bath.observer_sync(session, start, dict(payload, anim=b'')))
            actor.sync.assert_not_called()
            self.assertTrue(await bath.observer_sync(session, start, payload))
            actor.sync.assert_called_once_with(start, dict(payload, anim=anim), owner=False)
            self.assertTrue(await bath.observer_sync(session, end, {}))
            actor.sync.assert_called_with(end, {}, owner=False)
        player.bath_session = None
        player.bath_exit_echo = True
        with patch.object(bath, '_reply', AsyncMock()) as reply:
            await bath._leave(world, player)
            reply.assert_not_awaited()
            await bath._leave(world, player)
            reply.assert_awaited_once_with(player, bath.INTERRUPT, bath.NOT_BATHING)


class Team(social.SocialCase):
    create = social.JieyiFlow.create
    add_member = social.JieyiFlow.add_member

    async def test_offline_kick_and_directory_rebuild(self):
        leader, member = await self.player(level=62), await self.player(level=34)
        jid = await self.create(leader)
        await self.add_member(leader, [leader], member)
        saved = {'jieyi_data': self.root(member)}
        self.world.players.pop(member.actor.guid)
        result = self.jie(await self.call(leader, 'jieyi_kick_player', self.wire(member)))
        self.assertEqual(result['errcode'], 0)
        leader, member = await self.cold_start(leader, member)
        view = await jieyi.membership_view(self.world, member.session.char.id)
        self.assertTrue(jieyi.restore_membership(saved, view))
        self.assertEqual(saved['jieyi_data']['jid'], '')
        self.assertFalse(jieyi.restore_membership(saved, view))
        self.assertEqual(self.jie(await self.call(member, 'pull_jieyi_data', jid))['data'],
                         {'jid': jid.encode()})
        own = self.jie(await self.call(leader, 'pull_jieyi_data', jid))['data']
        self.assertNotIn('refresh_time', own)
        self.assertIn('leader', own)
