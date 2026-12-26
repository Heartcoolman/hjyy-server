"""TW committed level, wealth and duel lists. Local server-only draft."""
from dataclasses import replace
import sqlite3
import unittest

from hjyy.services import p11_fair_lunjian as fair, xiuwei_rank as rank
from hjyy.services.tw_data import TwData
from hjyy.storage import xiuwei_rank as store
from hjyy.sync.store import _dump
from hjyy.sync.welfare import BANK
from tests.e2e.world_case import WorldCase
from tests.unit import test_rank_p4e as base

pid, row, codec = base.pid, base.row, base.CODEC


class Local(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def board(self, records, name, me=1, page=1, cap=129):
        return rank.ranklist(self.tw, records, pid(me), name, page,
                             host=base.HOST, wire=codec.wire, level_cap=cap)[1]

    def test_level_not_total_exp_and_rank_privacy(self):
        records = [dict(row(i, 0, level=n), exp=999-i, secret=i)
                   for i, n in enumerate((45, 129, 44, 111, 130), 1)]
        records[3]['forbid'] = 1
        panel = self.board(records, 'exp')
        self.assertEqual([v['score'] for v in panel['rank']], [129, 45])
        self.assertEqual(panel['rank'][0]['ud'], dict(hostnum=base.HOST, rebirth_level=0))
        self.assertEqual(panel['my_rank'], 1)
        self.assertEqual(panel['my_data']['user']['base'], dict(nickname='p1', level=45))
        self.assertNotIn('secret', str(panel))
        with self.assertRaisesRegex(rank.Rejected, 'locked'):
            self.board(records, 'exp', me=3)

    def test_pe_limit_and_separate_bank_balances(self):
        records = []
        for i in range(1, 58):
            extra = store._extra(dict(base=dict(silver=i, black_coin=i*2, gold=100-i),
                                      achievement=dict(achieve_point=i*3),
                                      **{BANK: dict(principal=30, interest=100, principal_jy=15)}))
            records.append(dict(row(i, 1), **extra))
        for name, value in (('silver', 87), ('black_coin', 114), ('gold', 99),
                            ('achievement_point', 171)):
            panel = self.board(records, name)
            self.assertEqual(panel['rank'][0]['score'], value)
            self.assertEqual(len(self.board(records, name, page=3)['rank']),
                             17 if name == 'achievement_point' else 10)
        self.assertEqual(self.board(records, 'silver')['my_rank'], -1)
        self.assertEqual(self.board(records, 'silver')['my_data']['score'], 31)
        self.assertEqual(self.board(records, 'gold')['my_rank'], 0)

    def test_ordinary_duel_uses_played_scores_and_all_bands(self):
        records = [dict(row(i, 10, school=10, level=n), **store._extra(
            dict(lunjian=dict(score=i, last_finish_time=0 if i == 9 else 123))))
            for i, n in enumerate((45, 69, 70, 89, 90, 109, 110, 129, 100), 1)]
        for band in range(1, 5):
            panel = self.board(records, f'lunjian{band}')
            self.assertEqual([v['score'] for v in panel['rank']], [[2*band], [2*band-1]])
        self.assertEqual(len(self.board(records, 'lunjian_school_10')['rank']), 8)
        self.assertFalse(self.board(records, 'lunjian_school_9')['rank'])
        for invalid in ('lunjian5', 'lunjian_school_0', 'rank_gold', 'arena', 'exp\x00'):
            expected = 'unavailable_board' if rank.known_board(self.tw, invalid) else 'unknown_board'
            with self.assertRaisesRegex(rank.Rejected, expected):
                self.board(records, invalid)

    def test_fair_score_and_stage_are_mode_specific(self):
        records = [dict(row(1, 1), **store._extra({'p11_pvp': {
            '1v1': dict(score=1092, games=4, map_level=2),
            '3v3': dict(score=1350, games=18, map_level=3)}})),
                   row(2, 100), dict(row(3, 200), fair_lunjian1v1=800, stage_1v1=99)]
        panel = self.board(records, 'fair_lunjian1v1')
        self.assertEqual([v['score'] for v in panel['rank']], [[1092]])
        self.assertEqual(panel['my_data']['ud'], dict(hostnum=base.HOST, nickname='p1', map_level=2))
        self.assertEqual(self.board(records, 'fair_lunjian3v3')['rank'], [])

    def test_fair_team_ranks_once_and_cannot_move_to_a_new_team(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript(fair.SCHEMA + """
          CREATE TABLE avatars(id BLOB,nickname TEXT,school INT,level INT,server_id INT,remove_ts INT);
          CREATE TABLE sync_state(entity BLOB,document TEXT);
        """)
        name = 'fair_lunjian3v3'
        config = dict(nickname='队员', level=91, school=3, body_type=0, server_hostnum=base.HOST)
        tid = bytes.fromhex('af0134678345ef8922287104')
        capacity = self.tw.get(fair.TEAM_CONFIG, 1)['team_3v3_num']
        fair.create(db, tid, pid(1), '秋水', 1, config, capacity)
        for i in (1, 2, 3):
            if i > 1:
                fair.join(db, pid(i), pid(1), tid, config, capacity)
            db.execute("INSERT INTO avatars VALUES (?,'队员',3,91,?,0)", (pid(i), base.HOST))
            stats = dict(games=10, map_level=2, score=1300+i,
                         team_hi=int.from_bytes(tid[:6], 'big'), team_lo=int.from_bytes(tid[6:], 'big'))
            db.execute('INSERT INTO sync_state VALUES(?,?)', (
                pid(i), _dump({'attr': {'XIUWEI': 89}, 'p11_pvp': {'3v3': stats}})))
        records = store.committed(db, base.HOST, name)
        panel = self.board(records, name, me=3)
        self.assertEqual(len(panel['rank']), 1)
        self.assertEqual(panel['my_rank'], 0)
        self.assertEqual(panel['my_data']['pid'], codec.wire(tid))
        self.assertEqual(panel['my_data']['score'], [1301])
        self.assertEqual(panel['my_data']['ud']['nickname'], '秋水')
        opts = dict(host=base.HOST, wire=codec.wire)
        self.assertEqual(rank.rank_index(self.tw, records, pid(2), name, codec.wire(tid),
                                         parse=codec.parse, **opts)[-1], 0)
        self.assertEqual(rank.my_data(self.tw, records, pid(2), name, b'r', **opts)[1]['my_data'],
                         panel['my_data'])
        db.execute('DELETE FROM p11_arena_members')
        fair.create(db, pid(18), pid(1), '秋雪', 2, config, capacity)
        self.assertFalse(self.board(store.committed(db, base.HOST, name), name)['rank'])


class Wire(WorldCase):
    share = False
    reply, board = base.Server.reply, base.Server.board

    async def test_wealth_level_and_unplayed_through_registry(self):
        self.config = replace(self.config, catalog_items=True)
        await self.start()
        async with self.client() as client:
            player = await self.enter(client)
            await self.admin.execute('@lv 50', guid=player.actor.guid)
            async with player.lock:
                def settle(data):
                    data['base'].update(gold=321, silver=26, black_coin=79)
                    data[BANK].update(principal=50, interest=90)
                    return b''
                await self.world.change_locked(player, 'local-ranks', settle)
            for name, score in (('exp', 50), ('gold', 321), ('black_coin', 79), ('silver', 76)):
                data = await self.board(client, name)
                self.assertEqual((data['my_rank'], data['rank'][0]['score']), (0, score))
                self.assertNotIn('principal', str(data))
            for name in ('lunjian1', 'fair_lunjian1v1', 'fair_lunjian3v3'):
                data = await self.board(client, name)
                self.assertEqual((data['rank'], data['my_rank']), ([], -1))
