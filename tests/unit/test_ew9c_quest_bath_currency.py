"""TW 63.1.1.79, local server tests only. server-only draft."""
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from hjyy.protocol.entity_id import new_id
from hjyy.services import (asset_safety, b1_equip_combat as equip, bath, chapter, chapter_rules as rules,
                           guild_rewards, mail, p8_jieyi as jieyi, story_engine, task_materials,
                           visits, world_traps, xingshang_yabiao as transport)
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.storage import emails
from hjyy.sync import tw_permissions
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import Flag, View
from tests.unit import test_p8d_social as social
from tests.unit.test_generic_main_story import ancestor_done


class Contracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.rows = cls.tw.rows['tasks']

    def test_permanent_unlocks_have_reciprocal_equipment_goals(self):
        offers = {no: task_materials.permanent_offer(self.tw, row, item)
                  for no, row in self.rows.items() for item in row.get('seller_stuff_no', ())}
        self.assertEqual({n for n, v in offers.items() if v}, {14803, 14815, 14823, 14833, 14844, 18160})
        for no, offer in offers.items():
            if not offer:
                continue
            goods, face = offer
            item, = self.rows[no]['seller_stuff_no']
            for evidence in (dict(character={'faces': {face: {'ID': face}}}),
                             dict(npcshop_data={goods: {'count': 1}})):
                state = dict(base={'level': 10}, tasks_data={}, **evidence)
                tid = chapter._start(state[chapter.TASKS], no)
                self.assertEqual(task_materials.progress(state, self.tw, tid),
                                 {'seller_stuff_num': {item: 1}})

    def test_bath_declarations_and_grid(self):
        tw = self.tw
        self.assertEqual([len(tw.rows[k]) for k in ('bath_place', 'bath_perfume', 'bath_water_8')],
                         [2, 33, 2])
        for no, row in tw.rows['bath_place'].items():
            grid = tw.get('bath_water_8', no)
            self.assertEqual(len(grid['blocks']), grid['block_counts'])
            body = SimpleNamespace(body_type=row['allowed_body_type'][0], spaceno=row['map_id'],
                                   position=row['bath_pos'])
            self.assertEqual(bath.region(tw, no, body, False), bath.OK)
            body.spaceno = rules.SHIP
            self.assertEqual(bath.region(tw, no, body, True), bath.SPACE)
        prop = CATALOG.children['bath']
        data = dict.fromkeys(prop.children, 1)
        self.assertEqual(prop.project(data, View.OBSERVER), {'is_bathing': 1, 'current_perfume': 1})
        self.assertNotIn('prev_buff', prop.project(data, View.OWNER))
        self.assertEqual(set(data) - set(prop.project(data, View.STORE)), {'bath_begin_time', 'is_bathing'})

    def test_public_story_arrivals_do_not_open_private_rooms(self):
        for no in (2831, 2832, 2341, 2372, 2373, 2395, 2396, 19291):
            row = self.rows[no]
            school, = row['school_no']
            done = dict.fromkeys(ancestor_done(self.tw, school, no) - {no}, True)
            self.assertIsNone(story_engine.drama_destination(self.tw, row))
            self.assertIsNone(story_engine.drama_entry(self.tw, row, {}, resume=True))
            route = story_engine.drama_entry(self.tw, row, done, resume=True)
            self.assertEqual(route.scene, row.get('parallel_universes') or row['fetch_space_no'])
            self.assertEqual(self.tw.get('scene_info', route.scene)['space_type'], 0)
            self.assertNotIn(route.scene, story_engine.drama_rooms(self.tw))

    def test_play_counts_quiz_and_material_refusal(self):
        rows = [r for r in self.rows.values() if r.get('task_play_finish_times') == (8,)]
        self.assertEqual(len(rows), 7)
        self.assertIn(self.rows[15473], rows)
        for row in rows:
            item = {}
            play, = row['task_play_finish']
            for expected in range(1, 9):
                self.assertIn(rules.GAMEPLAY, rules.missing(self.tw, row, item))
                self.assertTrue(rules.advance_play(item, row, play))
                self.assertEqual(item[rules.GAMEPLAY], expected)
            self.assertNotIn(rules.GAMEPLAY, rules.missing(self.tw, row, item))
            self.assertFalse(rules.advance_play(item, row, play))
        quiz = self.rows[21447]
        for ratio in (0, 1/3, 2/3, .99, True, float('nan')):
            self.assertFalse(chapter.valid_answer_percent(ratio, quiz))
        self.assertTrue(chapter.valid_answer_percent(1., quiz))
        self.assertIn(rules.NORMAL_Q, rules.missing(self.tw, quiz, {rules.NORMAL_Q: 0}))
        with self.assertRaises(TableError) as caught:
            chapter._material_targets(self.tw, self.rows[29054], 120)
        self.assertEqual(caught.exception.key, 29054)

    def test_wallet_ownership_and_unregistered_tokens(self):
        _, tokens = guild_rewards.roll(self.tw, 91089, 129)
        state = {'base': {'level': 129}}
        mail.apply_reward(SimpleNamespace(tw=self.tw), state, {'tokens': tokens})
        base = state['base']
        self.assertEqual((base['guild_building_score'], base['guild_dkp']), (336, 630))
        self.assertNotIn('festival_coins', base)
        self.assertEqual([mail._token_field(self.tw, no) for no in (7, 12, 65)],
                         ['guild_dkp', 'yinbing', 'caipinjifen'])
        with self.assertRaises(mail.MailError):
            mail._token_field(self.tw, guild_rewards.PROSPERITY)

    def test_game_day_rollback_never_reopens_quotas(self):
        stamp = 1798171200
        state = {'base': {'level': 129}, equip.WORN: {}}
        stock = transport.state_of(state, self.tw, stamp)
        stock['bought']['merchant'] = 1
        escort = transport.escort_of(state, self.tw, stamp)
        limit = self.tw.get('xingshang_config', 1)['daily_max']
        escort.update(task_count=limit, reward_count=limit)
        worn = equip._fate_day(state, self.tw, stamp)
        cfg = self.tw.get('refine_hudong', 1)
        worn.update(fate_help_cnt=cfg['help_num'], fate_help_other_cnt=cfg['provide_help_num'])
        for now in (stamp - 7 * 86400, stamp - 86400, stamp):
            self.assertTrue(transport.state_of(state, self.tw, now)['bought'])
            self.assertEqual(transport.request(state, self.tw, now, False)[0], transport.ERR_QUOTA_EXCEED)
            self.assertEqual(escort['reward_count'], limit)
            self.assertEqual(equip._fate_day(state, self.tw, now)['fate_help_cnt'], cfg['help_num'])
            self.assertEqual(worn['fate_help_other_cnt'], cfg['provide_help_num'])
        tomorrow = stamp + 86400
        self.assertFalse(transport.state_of(state, self.tw, tomorrow)['bought'])
        self.assertEqual(transport.escort_of(state, self.tw, tomorrow)['task_count'], 0)
        self.assertEqual(equip._fate_day(state, self.tw, tomorrow)['fate_help_cnt'], 0)

    def test_item_id_is_derived_from_owner_key_only(self):
        for root, table, count, field, kind in (
                ('yayun_shop_data', 'yayun_shop_item', 448, 'count', int),
                ('chamber_data', 'chamber_items', 190, 'buy_count_day', str)):
            data = {kind(n): {field: 1} for n in self.tw.rows[table]}
            self.assertEqual(len(data), count)
            rule = CATALOG.children[root]
            self.assertEqual(rule.project(data, View.STORE), data)
            self.assertEqual(rule.project(data, View.OBSERVER), {})
            for key, value in rule.project(data, View.OWNER).items():
                self.assertEqual(value, {'ID': key, field: 1})
        for root, field in [('npc_recycle', 'recycle_num'), ('tame_horse', 'status')]:
            key = next(iter(self.tw.rows['npc_recycle_data'])) if root == 'npc_recycle' else new_id().hex()
            rule = CATALOG.children[root]
            self.assertEqual(rule.project({key: {field: 1}}, View.OWNER)[key]['ID'], key)
        book = CATALOG.children['collection_book']
        no, (_, _, members) = next(iter(asset_safety.lookup('books').items()))
        item = members[0]
        data = {no: {item: {'collected': 1}, 'book_no': no}}
        self.assertEqual(book.project(data, View.OWNER)[no][item]['ID'], item)
        self.assertEqual(book.project(data, View.STORE), data)

    def test_recursive_permissions_check_inherited_dynamic_fields(self):
        tw_permissions.verify_permissions(CATALOG)
        for root, key in [('xuanshang_fetch', 'process'), ('mentor_stuffs_data', 'ts_got')]:
            bag = CATALOG.children[root]
            entry = bag.item
            fields = dict(entry.children)
            self.assertFalse(fields[key].allows(View.OWNER))
            fields[key] = replace(fields[key], flags=Flag.OWN_CLIENT)
            unsafe = replace(bag, item=replace(entry, children=fields))
            with self.assertRaises(TableError):
                tw_permissions.verify_permissions(replace(CATALOG, children={root: unsafe}))

    def test_all_thirty_mail_templates_and_direct_character_rewards(self):
        rows = [r for r in self.rows.values() if r.get('finish_task_get_mail')]
        self.assertEqual(len(rows), 30)
        db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        emails.ensure_schema(db)
        owner, now = new_id(), 1798171200
        db.execute('BEGIN')
        for row in rows:
            post = mail.task_letter(self.tw, owner, new_id().hex(), row, now)
            post(db, owner, {})
        db.commit()
        due = now + max(self.tw.get('npc_emails', row['finish_task_get_mail']).get('delay_time', 0)
                        for row in rows)
        self.assertEqual(mail._login_snapshot(db, owner.hex(), due)[1], {mail.SYS_EMAIL: len(rows)})
        letters = emails.list_emails(db, owner.hex(), mail.SYS_EMAIL, due)
        letter = next(r for r in letters if r['template_no'] == 65)
        pack = mail.normalize_stored_reward(letter)
        self.assertEqual(mail.serialize_email(letter)['info']['reward']['dir_character_exps'], [(18, 1)])
        state = {'base': {'level': 40}}
        mail.apply_reward(SimpleNamespace(tw=self.tw), state, pack)
        self.assertEqual(state['character']['character_values'][18], 1)

    def test_mail_rollback_replay_and_delayed_delivery_on_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'letters.sqlite'
            owner = new_id()
            def open_db():
                conn = sqlite3.connect(path, isolation_level=None)
                conn.row_factory = sqlite3.Row
                emails.ensure_schema(conn)
                return conn
            db = open_db()
            now = 1798171200
            post = mail.task_letter(self.tw, owner, new_id().hex(), self.rows[29056], now)
            delayed = mail.task_letter(self.tw, owner, new_id().hex(), self.rows[2341], now)
            db.execute('BEGIN')
            post(db, owner, {})
            delayed(db, owner, {})
            db.rollback()
            self.assertFalse(db.execute('SELECT 1 FROM character_emails').fetchone())
            self.assertFalse(db.execute('SELECT 1 FROM scheduled_emails').fetchone())
            db.execute('BEGIN')
            for _ in range(2):
                post(db, owner, {})
                delayed(db, owner, {})
            db.commit()
            db.close()
            db = open_db()
            self.addCleanup(db.close)
            self.assertEqual(mail._login_snapshot(db, owner.hex(), now)[1], {mail.SYS_EMAIL: 1})
            self.assertEqual(mail._login_snapshot(db, owner.hex(), now + 10)[1], {mail.SYS_EMAIL: 2})
            messages = emails.list_emails(db, owner.hex(), mail.SYS_EMAIL, now + 10)
            self.assertEqual([m['template_no'] for m in messages], [300, 1571])
            self.assertEqual(mail.normalize_stored_reward(messages[-1]), {'stuffs': [[399384, 1]]})


class Traps(unittest.IsolatedAsyncioTestCase):
    async def test_visit_executes_first_real_teleport_and_stops(self):
        tw = TwData.load()
        row = tw.get('spaces.s9012.trap', 1)
        self.assertEqual(row['type'], world_traps.TELEPORT_TO_POINT)
        body = SimpleNamespace(position=row['position'], spaceno=9012, yaw=0.)
        player = SimpleNamespace(actor=SimpleNamespace(body=body), session=SimpleNamespace(state='IN_GAME'),
                                 view=SimpleNamespace(epoch=1), combat=SimpleNamespace(dead=False),
                                 pending=False, air=SimpleNamespace(active=False))
        app = SimpleNamespace(config=SimpleNamespace(catalog_items=True, auto_chapter=False),
                              space=SimpleNamespace(number=rules.SHIP, id=new_id()))
        world = SimpleNamespace(app=app, tw=tw, dungeons=None, transform_locked=AsyncMock())
        with patch.object(chapter, 'check_trap_locked', AsyncMock()), patch.object(
                visits.p9_jianghu_adventure, 'movement_locked', AsyncMock()) as later:
            await visits.Visits(world).position_triggers_locked(player, 0., arriving=False)
            world.transform_locked.assert_awaited_once_with(
                player, row['chuansong_zuobiao'], body.yaw, source='world_trap')
            later.assert_not_awaited()


class AtomicTeam(social.SocialCase):
    create = social.JieyiFlow.create
    add_member = social.JieyiFlow.add_member

    async def test_sql_failure_after_last_mirror_reverts_every_member_and_fee(self):
        fee = self.tw.get('jieyi_config', 1)['change_name_fee']
        owner = await self.player(level=62, silver=fee)
        mate = await self.player(level=34)
        jid = await self.create(owner)
        await self.add_member(owner, [owner], mate)
        before = [self.root(p) for p in (owner, mate)]
        original = jieyi.save_opponent

        def fail(*args):
            original(*args)
            raise RuntimeError('interrupted mirror')

        with patch.object(jieyi, 'save_opponent', fail), self.assertRaisesRegex(RuntimeError, 'interrupted'):
            await self.call(owner, 'jieyi_modify_team_name', '江湖义气')
        self.assertEqual(self.base(owner)['silver'], fee)
        self.assertEqual([self.root(p) for p in (owner, mate)], before)
        self.assertEqual(jieyi._state(self.world).teams[jid]['team_name'], before[0]['team_name'])
        owner, mate = await self.cold_start(owner, mate)
        self.assertEqual(self.base(owner)['silver'], fee)
        self.assertEqual([self.root(p) for p in (owner, mate)], before)
        reply = self.jie(await self.call(owner, 'jieyi_modify_team_name', '江湖义气'))
        self.assertEqual(reply['errcode'], 0)
        self.assertEqual(self.base(owner)['silver'], 0)
        self.assertEqual(self.root(owner)['team_name'], self.root(mate)['team_name'])
