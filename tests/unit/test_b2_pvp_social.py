"""TW 63.1.1.79 server-only draft. Private SQLite, typed rows and owner snapshots."""
from copy import deepcopy
from datetime import datetime
from random import Random
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.config import ROOT
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.imp_b2_pvp_social import ROUTES
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b2_pvp_social as b, day_play, item_routing
from hjyy.services.task_items import NormalItems, item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT, B2_PVP_SOCIAL, supplement_lock
from hjyy.storage.guild import atomic
from hjyy.sync import b2_pvp_social as props, daily, live, tw_permissions
from hjyy.sync.schema import View

NOW = int(datetime(2026, 12, 24, 6, tzinfo=day_play.TZ).timestamp())


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.schema = props.extend(live.CATALOG)

    def setUp(self):
        self.data = dict(base=dict(school=1, level=89, nickname='华山', body_type=0),
                         chat={}, pvp_level={})
        NormalItems.load(self.tw).initialize(self.data)
        daily.initialize(self.data, self.tw)
        b.refresh(self.data, self.tw, NOW, login=True)

    def test_reviewed_wire_forms_and_owner_projection(self):
        cat = RpcCatalog.load(EXPORT)
        self.assertEqual(len(ROUTES), 65)
        for name, method in ROUTES.items():
            row = cat.get(calculate_rpc_index(name))
            self.assertEqual(method.signatures, set(row.sampled_arities), name)
            self.assertEqual(method.requires, 'catalog')
        self.assertEqual(len(supplement_lock()[B2_PVP_SOCIAL.name]), 34)
        with patch.dict(tw_permissions._GROUPS, props.PERMISSIONS_GROUPS):
            tw_permissions._members.cache_clear()
            tw_permissions.verify_permissions(self.schema)
        self.data['chat'].update(forbid_count=1, chat_bail_silver=50)
        self.schema.validate(self.data)
        public = self.schema.project(self.data, View.OBSERVER)
        self.assertFalse(set(public) & {'school_play', 'chat', 'battle_watching',
                                        'meditate', 'pvp_level', b.LOCAL})
        self.assertNotIn(b.LOCAL, self.schema.project(self.data, View.OWNER))

    def test_bail_duplicate_cooldown_and_deposit_maturity(self):
        d = self.data
        config = self.tw.get('chat_forbid_basic', 1)
        amount = self.tw.get('chat_forbid_money', 1)['bail_money']
        d['base']['diamond'] = amount - 1
        d['chat'].update(is_chat_forbiden=1, forbid_count=1, last_forbid_begin_time=NOW - 900,
                         forbid_end_time=NOW + 100)
        self.reject(118210, b.bail, d, self.tw, NOW - 200)
        self.reject(118211, b.bail, d, self.tw, NOW)
        d['base']['diamond'] = amount
        b.bail(d, self.tw, NOW)
        self.assertEqual(d['base']['diamond'], 0)
        self.assertEqual(d['chat']['is_chat_forbiden'], 0)
        self.reject(118209, b.bail, d, self.tw, NOW)
        self.schema.validate(d)
        later = NOW + config['bail_period'] * 86400
        for _ in range(2):
            b.settle_bail(d, later)
        self.assertEqual(d['base']['diamond'], amount)
        d['chat'].update(is_chat_forbiden=1, last_forbid_begin_time=later - 900,
                         forbid_end_time=later + 100)
        self.reject(210313, b.bail, d, self.tw, later)
        d['chat']['forbid_end_time'] = -1
        self.reject(118208, b.bail, d, self.tw, later)

    def test_reoffending_during_bail_forfeits_deposit(self):
        d = self.data
        d['base']['diamond'] = self.tw.get('chat_forbid_money', 1)['bail_money']
        d['chat'].update(is_chat_forbiden=1, last_forbid_begin_time=NOW - 900,
                         forbid_end_time=NOW + 100)
        b.bail(d, self.tw, NOW)
        d['chat'].update(last_forbid_begin_time=NOW + 1, forbid_end_time=NOW + 900,
                         is_chat_forbiden=1)
        b.settle_bail(d, NOW + 2)
        self.assertEqual(d['chat']['chat_bail_silver'], 0)
        self.assertEqual(d['base']['diamond'], 0)

    def reject(self, error, fn, *args):
        with self.assertRaises(b.Reject) as ex:
            fn(*args)
        self.assertEqual(ex.exception.code, error)

    def test_huashan_distance_reservation_and_heartbeat(self):
        d = self.data
        row = self.tw.get('huashan_chuangong_config', 1)
        def action(suffix, pos, now=NOW):
            return b.seating(d, self.tw, 'rpc_huashan_chuangong_' + suffix, now,
                             row['space_no'], b'', pos, {0})
        target = action('get_target_pos', row['npc_pos'])
        self.assertEqual(target['pos'], list(row['pos'][1]))
        self.reject(b.fair.FAR, action, 'start_dazuo', row['pos'][0])
        action('start_dazuo', target['pos'])
        action('sync_dazuo', target['pos'], NOW + 29)
        self.reject(b.fair.CLOSED, action, 'sync_dazuo', target['pos'], NOW + 59)
        action('stop_dazuo', target['pos'])
        self.assertNotIn('seat', d[b.LOCAL])

    def test_daily_resorts_and_duration_are_server_owned(self):
        d, tw = self.data, self.tw
        spot = next(iter(d['meditate']['cur_resorts']))
        resort = tw.get('meditate_resorts', spot)
        cfg = tw.get('meditate_config', 1)
        self.assertEqual(len(d['meditate']['cur_resorts']), cfg['scenery_num'])
        self.assertEqual(d['meditate']['cur_resorts'], b.today_resorts(tw, NOW))
        b.sit(d, tw, spot, resort['map_id'], resort['center_pos'], NOW)
        for i in range(1, cfg['dazuo_time'] // cfg['exp_interval'] + 1):
            b.advance_sit(d, tw, NOW + i * cfg['exp_interval'], False)
        self.assertEqual(d['meditate']['cur_resorts'][spot], cfg['single_event_max'])
        self.reject(2, b.sit, d, tw, spot, resort['map_id'], resort['center_pos'], NOW + 180)
        self.schema.validate(d)

    def test_school_donation_table_indexes_and_no_duplicate(self):
        d, tw = self.data, self.tw
        b._school_draw(d, tw, 1, 0, Random(0))
        band, pos = d['school_play']['donate_need_map'][1][0]
        row = tw.get('school_donate', '0_1')
        no = row['itemlist_1_stuff_no'][band][pos]
        count = row['itemlist_1_stuff_num'][band][pos]
        self.reject(1, b.donation, d, tw, 1, 0, NOW)
        item_routing.grant_stacks(d, tw, [(no, count)], bind=1)
        reward = b.donation(d, tw, 1, 0, NOW)
        self.assertEqual(reward['score'], tw.get('rewards', row['award_1'][band])['school_gongxun'])
        self.schema.validate(d)
        before = deepcopy(d)
        self.reject(2, b.donation, d, tw, 1, 0, NOW)
        self.assertEqual(d, before)
        b.refresh(d, tw, NOW + 86400)
        self.assertFalse(d['school_play']['donate_hand_map'])

    def test_match_progress_box_and_item_routing(self):
        d, tw = self.data, self.tw
        for _ in range(tw.get('pvp_task', 1)['jindu']):
            b.progress(d, tw, 'lunjian', NOW)
        b.pvp_request(d, tw, 4, [1, 1], NOW)
        self.reject(7, b.pvp_request, d, tw, 4, [1, 1], NOW)
        self.assertEqual(d['pvp_level']['pvp_box']['score'], tw.get('pvp_task', 1)['score'])
        box = tw.get('pvp_box', 1001)
        d['pvp_level']['pvp_box'] = dict(box_id=box['id'], score=box['score'])
        b.pvp_request(d, tw, 2, [1], NOW)
        self.reject(6, b.pvp_request, d, tw, 2, [1], NOW)
        self.schema.validate(d)
        for no, _, _ in tw.get('rewards', box['reward'])['fixed_stuff']:
            self.assertTrue(any(s['No'] == no for _, s in item_entries(
                d[item_routing.destination(tw, no)])))

    def test_legacy_pass_rejects_unprovided_season_and_unearned_vip(self):
        d, tw = self.data, self.tw
        self.reject(166078, b.pvp_request, d, tw, 5, [1, 0], NOW)
        for season in (2, 4, 6, 8, 10, 12):
            trial = deepcopy(d)
            trial['pvp_level'].update(battle_pass_season=season, battle_pass_level=1)
            self.reject(127276, b.pvp_request, trial, tw, 5, [1, 1], NOW)
            b.pvp_request(trial, tw, 5, [1, 0], NOW)
            self.reject(127277, b.pvp_request, trial, tw, 5, [1, 0], NOW)

    def test_spectator_projection_uses_public_base_only(self):
        room = SimpleNamespace(scene=self.tw.get('arena_battle', 1)['battle_space_no'],
                               phase=b.battle.FIGHT, key=b.fair.SINGLE, members={})
        watcher = SimpleNamespace(session=SimpleNamespace(char=SimpleNamespace(id=new_id())))
        world = SimpleNamespace(tw=self.tw)
        seen = []
        def view(name, audience):
            seen.append(audience)
            return dict(level=89, diamond=900, gold=900, nickname='华山')
        peer = SimpleNamespace(actor=SimpleNamespace(properties=SimpleNamespace(snapshot_root=view)))
        ident = new_id()
        room.members[ident] = SimpleNamespace(player=peer, wire=ident, effects={})
        with patch.object(b.battle, '_present', return_value=True):
            self.assertEqual(b.watch_projection(world, watcher, room),
                             {ident: dict(level=89, nickname='华山')})
            self.assertEqual(seen, [View.OBSERVER])
            watcher.session.char.id = ident
            self.reject(108004, b.watch_projection, world, watcher, room)

    def test_no_ground_ray_no_teleport_and_bounded_idle(self):
        tw = self.tw
        scene = next(iter(tw.rows['battle_grounds_underground']))
        pos = tw.get('battle_grounds_underground_typical', scene)['pos_list'][0]
        count = tw.get('battle_grounds_underground', scene)['judge_line']
        self.assertFalse(b.underground(tw, scene, pos, [True] * count, True))
        self.assertFalse(b.underground(tw, scene, pos, [], False))
        self.assertTrue(b.hangup(tw, b.battle.MOBA, 100, 61))
        self.assertFalse(b.hangup(tw, b.battle.MOBA, 100, 59))
        self.assertTrue(b.friendship_buff(tw, [next(iter(tw.rows['buff_friend']))]))
        self.assertEqual(b.jieyi_score(tw, 0, 0, 1)[0], 0)


class Records(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        db = self.db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(db.close)
        db.execute('PRAGMA foreign_keys=ON')
        for file in ('001_initial', '003_private_chat', '004_friends',
                     '009_p11_contacts', '010_p11_fair_lunjian'):
            db.executescript((ROOT / 'migrations' / (file + '.sql')).read_text())
        db.executescript(b.SCHEMA)
        self.owner, self.peer, self.other = new_id(), new_id(), new_id()
        for key, name in zip((self.owner, self.peer, self.other), ('华山', '云梦', '少林')):
            db.execute('INSERT INTO accounts(id,local_uid,created_at,last_login_at) VALUES(?,?,?,?)',
                       (key, name, NOW, NOW))
            pos = self.tw.get('huashan_chuangong_config', 1)
            db.execute("""INSERT INTO avatars(id,account_id,server_id,nickname,level,school,body_type,
                appearance_json,creation_data,spaceno,pos_x,pos_y,pos_z,yaw,created_at)
                VALUES(?,?,1,?,89,1,0,'{}',X'',?,?,?,?,0,?)""",
                       (key, key, name, pos['space_no'], *pos['npc_pos'], NOW))
        self.profile = dict(nickname='华山', school=1, level=89, body_type=0, server_hostnum=1)
        self.capacity = self.tw.get('battle_team_config', 1)['team_3v3_num']

    def test_team_lookup_leader_only_and_no_double_admission(self):
        db, user, peer, cap = self.db, self.owner, self.peer, self.capacity
        tid, other_tid = new_id(), new_id()
        b.fair.create(db, tid, user, '华山', NOW, self.profile, cap)
        b.fair.create(db, other_tid, self.other, '云梦', NOW, self.profile, cap)
        atomic(db, b.apply_team, peer, tid, NOW, cap)
        atomic(db, b.apply_team, peer, other_tid, NOW, cap)
        self.assertEqual(b._applications(db, user, (), IdCodec().wire)['count'], 1)
        with self.assertRaises(b.Reject):
            atomic(db, b.decide_team, peer, peer, True, self.profile, cap)
        with self.assertRaises(b.Reject):
            atomic(db, b.decide_team, user, peer, True, self.profile, 1)
        self.assertEqual(b._applications(db, user, (), IdCodec().wire)['count'], 1)
        atomic(db, b.decide_team, user, peer, True, self.profile, cap)
        self.assertEqual(b._applications(db, self.other, (), IdCodec().wire)['count'], 0)
        with self.assertRaises(b.Reject):
            atomic(db, b.rename_team, peer, '少林')
        atomic(db, b.rename_team, user, '少林')
        self.assertEqual(b._team_list(db, 1, '少林', IdCodec().wire, cap)[tid]['members']['size'], 2)

    def test_private_deletion_leaves_peer_history_and_later_messages(self):
        owner, peer, db = self.owner, self.peer, self.db
        db.execute('''INSERT INTO chat_messages(sender,target,sent_ms,nickname,level,school,
            body_type,to_name,body) VALUES(?,?,?,'云梦',89,3,0,'华山','问好')''', (peer, owner, NOW))
        atomic(db, b.clear_contact, owner, peer, 'chat_del_history')
        self.assertEqual(db.execute('SELECT owner,peer,through FROM b2_chat_clear').fetchone(),
                         (owner, peer, 1))
        self.assertEqual(db.execute('SELECT count(*),sum(unread) FROM chat_messages').fetchone(),
                         (1, 0))

    def test_anonymous_messages_do_not_contain_real_ids_or_roles(self):
        def action(pid, name, args, now=NOW):
            return atomic(self.db, b._anonymous, pid, 1, IdCodec().wire,
                          self.tw.get('friends', 1), now, name, args,
                          self.tw.get('chat_channel_params', 22)['channel_interval'])
        _, packet = action(self.owner, 'group_chat_create_group', ('匿名', 1, 1, {}))
        gid = packet[1]['data']['group_id']
        _, joined = action(self.peer, 'chat_group_enter_anonymouse', (gid, 1, {}))
        self.assertNotIn(self.owner, joined[1]['data']['result']['members'])
        recipients, msg = action(self.owner, 'chat_send_message', ({'group_id': gid, 'msg': '好'},))
        self.assertEqual(set(recipients), {self.owner, self.peer})
        self.assertNotIn(msg[1]['entity_id'], recipients)
        self.assertNotIn('nickname', msg[1])
        with self.assertRaises(b.Reject):
            action(self.other, 'group_chat_get_latest_history', (gid,))
        with self.assertRaises(b.Reject):
            action(self.peer, 'group_chat_get_latest_history', (gid,), NOW + 86400)
