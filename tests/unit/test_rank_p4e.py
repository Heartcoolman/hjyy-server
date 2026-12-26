"""P4-E xiuwei boards on locked TW 63.1.1.79 tables and a disposable local server.

Evidence is listed in hjyy.services.xiuwei_rank. server-only draft: no Android run.
"""
import asyncio
import json
from dataclasses import replace
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import IdCodec
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import xiuwei_rank as rank
from hjyy.services.tables import TableError
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.storage import xiuwei_rank as store
from hjyy.storage.database import Database
from hjyy.sync import xiuwei_rank as rank_sync
from hjyy.sync.live import LIVE
from hjyy.sync.schema import Rule, View
from hjyy.sync.store import _dump, _unpack
from hjyy.sync.tw_permissions import verify_permissions
from tests.e2e.world_case import WorldCase
from tests.simulator.client import CHARACTER
from tests.simulator.protocol import read_prop

# rpc.tsv rows for P4-E: direction, index, positional argument count.
C2S = {'rank_get_ranklist': (815211950, 2), 'rank_get_my_data': (1527201668, 2),
       'rank_get_rank_index': (209922876, 2), 'rank_get_server_max_level': (1952221564, 0)}
S2C = {'rank_rpc_get_ranklist': (1499561389, 1), 'rank_rpc_get_my_data': (874245590, 2),
       'rank_rpc_get_rank_idx': (527783556, 3), 'rank_rpc_get_max_level': (1934362708, 1)}
NAMES = ('wei_total', *(f'wei_school{n}' for n in range(1, 11)))
CODEC = IdCodec('base64')
HOST = 1001


def pid(n):
    return n.to_bytes(12, 'big')


def row(n, xiuwei, *, school=1, level=45, forbid=0, order=None):
    return dict(pid=pid(n), order=n if order is None else order, nickname=f'p{n}',
                school=school, level=level, xiuwei=xiuwei, forbid=forbid)


class Tables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def listing(self, rows, me, name='wei_total', page=1, **kw):
        _, data = rank.ranklist(self.tw, rows, pid(me), name, page, host=HOST,
                                wire=CODEC.wire, **kw)
        return data

    def test_locked_rows_define_eleven_boards_and_level_45(self):
        boards = rank.boards(self.tw)
        self.assertEqual(tuple(boards), NAMES)
        self.assertEqual([b.school for b in boards.values()], [None, *range(1, 11)])
        self.assertEqual({b.limit for b in boards.values()}, {100})
        self.assertEqual(rank.open_level(self.tw), 45)
        self.assertEqual((rank.PAGE_SIZE, rank.FIRST_PAGE), (20, 1))
        group = self.tw.get('rank_data', 7)
        for offset, name in enumerate(NAMES[1:], 1):
            self.assertIn(self.tw.get('school_show', offset)['name'], group['sub_name'][offset])
        self.assertNotIn('xiuwei', self.tw.rows['rank_name_to_config'])

    def test_level_44_is_not_listed_and_cannot_ask(self):
        rows = [row(1, 900, level=44), row(2, 500)]
        data = self.listing(rows, 2)
        self.assertEqual([r['score'] for r in data['rank']], [500])
        for build, args in ((rank.ranklist, ('wei_total', 1)), (rank.my_data, ('wei_total', b'r1'))):
            with self.assertRaises(rank.Rejected) as caught:
                build(self.tw, rows, pid(1), *args, host=HOST, wire=CODEC.wire)
            self.assertEqual(caught.exception.reason, 'locked')
        with self.assertRaises(rank.Rejected):
            rank.max_level(self.tw, rows, pid(1))
        # A level seal below 45 locks the boards too.
        with self.assertRaises(rank.Rejected):
            self.listing(rows, 2, level_cap=44)

    def test_school_boards_forbid_and_descending_current_score(self):
        rows = [row(1, 300, school=1), row(2, 700, school=3), row(3, 500, school=1),
                row(4, 999, school=1, forbid=1), row(5, 100, school=10)]
        self.assertEqual([r['score'] for r in self.listing(rows, 1)['rank']], [700, 500, 300, 100])
        self.assertEqual([r['score'] for r in self.listing(rows, 1, 'wei_school1')['rank']], [500, 300])
        self.assertEqual([r['score'] for r in self.listing(rows, 1, 'wei_school3')['rank']], [700])
        self.assertEqual(self.listing(rows, 1, 'wei_school3')['my_rank'], -1)
        self.assertEqual(self.listing(rows, 4)['my_rank'], -1)
        self.assertEqual(self.listing(rows, 1, 'wei_school10')['rank'][0]['pid'], CODEC.wire(pid(5)))
        for name in ('xiuwei', 'wei_school0', 'wei_school11', 'lunjian', 'WEI_TOTAL'):
            with self.assertRaises(rank.Rejected) as caught:
                self.listing(rows, 1, name)
            self.assertEqual(caught.exception.reason, 'unknown_board')

    def test_pages_of_twenty_inside_the_hundred_row_cap(self):
        rows = [row(n, 10000 - n) for n in range(1, 131)]
        seen = []
        for page in range(1, 6):
            data = self.listing(rows, 1, page=page)
            self.assertEqual((data['r'], data['rank_name'], data['page']), (1, 'wei_total', page))
            self.assertEqual(len(data['rank']), 20)
            seen += [r['pid'] for r in data['rank']]
        self.assertEqual(seen, [CODEC.wire(pid(n)) for n in range(1, 101)])
        self.assertEqual(self.listing(rows, 1, page=6)['rank'], [])
        self.assertEqual(self.listing(rows, 1, page=2**31 - 1)['rank'], [])
        self.assertEqual(self.listing(rows, 100)['my_rank'], 99)
        self.assertEqual(self.listing(rows, 101)['my_rank'], -1)
        for page in (0, -1, 2**31):
            with self.assertRaises(rank.Rejected) as caught:
                self.listing(rows, 1, page=page)
            self.assertEqual(caught.exception.reason, 'invalid_page')

    def test_equal_scores_keep_creation_order_for_any_input_order(self):
        rows = [row(n, 500, order=10 - n) for n in range(1, 8)] + [row(9, 800, order=1)]
        expected = [CODEC.wire(pid(n)) for n in (9, 7, 6, 5, 4, 3, 2, 1)]
        for seed in range(5):
            shuffled = rows[:]
            random.Random(seed).shuffle(shuffled)
            self.assertEqual([r['pid'] for r in self.listing(shuffled, 1)['rank']], expected)

    def test_public_projection_has_no_private_fields(self):
        data = self.listing([row(1, 400), row(2, 300)], 2)
        self.assertEqual(set(data), {'r', 'rank_name', 'page', 'rank', 'my_rank', 'my_data'})
        first = data['rank'][0]
        self.assertEqual(first, {'pid': CODEC.wire(pid(1)), 'score': 400, 'ud': {'hostnum': HOST},
                                 'user': {'base': {'nickname': 'p1'}}})
        self.assertEqual(data['my_data'], rank.entry(row(2, 300), HOST, CODEC.wire))

    def test_my_data_index_and_max_level(self):
        rows = [row(1, 400, level=60), row(2, 300, school=2), row(3, 50, level=44)]
        name, data, request = rank.my_data(self.tw, rows, pid(2), 'wei_school2', b'req',
                                           host=HOST, wire=CODEC.wire)
        self.assertEqual((name, data['my_rank'], request), (rank.MY_DATA, 0, b'req'))
        with self.assertRaises(rank.Rejected):
            rank.my_data(self.tw, rows, pid(2), 'wei_total', b'', host=HOST, wire=CODEC.wire)
        common = dict(host=HOST, wire=CODEC.wire, parse=CODEC.parse)
        key = CODEC.wire(pid(2))
        self.assertEqual(rank.rank_index(self.tw, rows, pid(1), 'wei_total', key, **common),
                         (rank.RANK_IDX, 'wei_total', key, 1))
        self.assertEqual(rank.rank_index(self.tw, rows, pid(1), 'wei_total',
                                         CODEC.wire(pid(3)), **common)[3], -1)
        with self.assertRaises(rank.Rejected) as caught:
            rank.rank_index(self.tw, rows, pid(1), 'wei_total', b'bad', **common)
        self.assertEqual(caught.exception.reason, 'invalid_key')
        rows.append(row(9, 1, level=69, forbid=1))
        self.assertEqual(rank.max_level(self.tw, rows, pid(1)), (rank.MAX_LEVEL, dict(level=60)))
        self.assertEqual(rank.max_level(self.tw, rows, pid(1), level_cap=50)[1], dict(level=50))

    def test_changed_contract_rows_are_refused(self):
        class Rows(dict):
            pass
        rows = Rows(self.tw.rows)
        rows['rank_name_to_config'] = dict(rows['rank_name_to_config'])
        rows['rank_name_to_config']['wei_school4'] = {
            **rows['rank_name_to_config']['wei_school4'], 'hostnum_type': 1}
        with self.assertRaises(TableError):
            rank.boards(TwData(rows))


class Root(unittest.TestCase):
    def test_flags_follow_the_tw_rank_declaration(self):
        doc = property_schema()
        declared = doc['root_entities']['avatar']['properties']['rank']
        self.assertEqual(declared['flag_mask'], 10)
        self.assertNotIn('rank', doc['root_entities']['other_avatar']['properties'])
        cls, = doc['modules']['hexm/common/property_define/avatar/rank.py']['classes']
        masks = {p['name']: p['flag_mask'] for p in cls['properties']}
        for name, rule in rank_sync.RANK.children.items():
            self.assertTrue(masks[name] & 8 and rule.allows(View.STORE), name)
            self.assertFalse(rule.allows(View.OWNER), name)
        merged = Rule(LIVE.kind, LIVE.flags, children={**LIVE.children, **rank_sync.ROOTS})
        verify_permissions(merged)

    def test_initialize_only_fills_defaults_and_nothing_leaves_the_server(self):
        state = {'rank': {'forbid_rank': 1}}
        rank_sync.initialize(state, None)
        self.assertEqual(state['rank'], {'forbid_rank': 1, 'rank_name_times': {}, 'rank_name_score': {}})
        empty = rank_sync.initialize({}, None)
        self.assertEqual(empty['rank'], rank_sync.blank())
        schema = Rule(dict, LIVE.flags, children=rank_sync.ROOTS)
        self.assertEqual(schema.project(state, View.OBSERVER), {})
        self.assertEqual(schema.project(state, View.OWNER), {'rank': {}})
        self.assertEqual(schema.project(state, View.STORE), state)
        with self.assertRaises(ValueError):
            schema.validate({'rank': {'forbid_rank': 0, 'rank_name_times': {'wei_total': 1}}})


class Storage(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name) / 'rank.sqlite3')
        await self.db.open()
        await self.db.enable_properties()
        self.addAsyncCleanup(self.db.close)

    async def test_reads_committed_fields_of_this_server_only(self):
        def fill(db):
            with db:
                db.execute("INSERT INTO accounts VALUES (?,?,0,0,1)", (pid(99), 'u'))
                for n, server, school, level, removed in ((1, HOST, 1, 50, 0), (2, HOST, 3, 46, 0),
                                                          (3, 2002, 1, 60, 0), (4, HOST, 1, 70, 5),
                                                          (5, HOST, 2, 45, 0)):
                    db.execute('''INSERT INTO avatars(id,account_id,server_id,nickname,level,school,
                        body_type,appearance_json,creation_data,spaceno,pos_x,pos_y,pos_z,yaw,
                        created_at,remove_ts) VALUES (?,?,?,?,?,?,1,'{}',x'',74,0,0,0,0,0,?)''',
                        (pid(n), pid(99), server, f'p{n}', level, school, removed))
                documents = {
                    1: {'base': {'level': 50, 'max_xiuwei': 9000}, 'attr': {'XIUWEI': 4000},
                        'rank': {'forbid_rank': 1}},
                    2: {'base': {'level': 46, 'school': 4}, 'attr': {'XIUWEI': 3000}},
                    3: {'base': {'level': 60}, 'attr': {'XIUWEI': 8000}},
                }
                for n, doc in documents.items():
                    db.execute('INSERT INTO sync_state VALUES (?,2,1,?)', (pid(n), _dump(doc)))

        await self.db.chat(fill)
        rows = await self.db.chat(store.committed, HOST)
        self.assertEqual([(r['pid'], r['school'], r['level'], r['xiuwei'], r['forbid']) for r in rows],
                         [(pid(1), 1, 50, 4000, 1), (pid(2), 4, 46, 3000, 0)])
        self.assertEqual(rows[0]['nickname'], 'p1')

        def wrote(db):
            return db.total_changes
        before = await self.db.chat(wrote)
        await self.db.chat(store.committed, HOST)
        self.assertEqual(await self.db.chat(wrote), before)


def _rank_indices():
    return {calculate_rpc_index(n): n for n in (*C2S, *S2C)}


class Server(WorldCase):
    share = False
    users = 3

    def setUp(self):
        super().setUp()
        self.config = replace(self.config, catalog_items=True)

    async def reply(self, client, name):
        wanted, count = S2C[name]
        async with asyncio.timeout(5):
            while True:
                kind, msg = await client.receive({9: pb.AoiGuid, 10: pb.AoiProp, 11: pb.AreaMessage,
                                                  12: pb.AreaCreateEntityMsg})
                if kind != 11 or msg.method.index not in _rank_indices():
                    continue
                self.assertEqual(msg.method.index, wanted)
                args = read_prop(msg.param)
                self.assertEqual(len(args), count)
                return args

    async def board(self, client, name, page=1):
        await client.call(C2S['rank_get_ranklist'][0], name.encode(), page)
        data, = await self.reply(client, 'rank_rpc_get_ranklist')
        self.assertEqual((data['r'], data['rank_name'], data['page']), (1, name.encode(), page))
        return data

    async def rejected(self, reason, name='rank_get_ranklist'):
        key = ('xiuwei_rank', name, reason)
        async with asyncio.timeout(3):
            while not self.server.gaps.counts[key]:
                await asyncio.sleep(.005)
        return self.server.gaps.counts[key]

    async def test_catalog_entries_match_rpc_tsv(self):
        await self.start()
        catalog = self.server.rpc_catalog
        for table, direction in ((C2S, 'C2S'), (S2C, 'S2C')):
            for name, (index, count) in table.items():
                self.assertEqual(calculate_rpc_index(name), index)
                evidence = catalog.get(index)
                self.assertEqual(evidence.name, name)
                self.assertIn(direction, evidence.directions)
        routes = self.server.avatar_members.current.by_name
        for name, (_, count) in C2S.items():
            self.assertEqual(routes[name].arity, (count,))
            self.assertEqual(routes[name].requires, 'catalog')
            self.assertIs(routes[name], self.server.avatar_members.current.modules[
                'imp_xiuwei_rank'][name])
        self.assertFalse(set(S2C) & set(routes))

    async def test_boards_offline_drop_school_change_and_relogin(self):
        await self.start()
        world = self.world
        async with self.client() as a:
            me = await self.enter(a)
            guid = me.actor.guid
            await self.admin.execute('@lv 44', guid=guid)
            await a.call(C2S['rank_get_ranklist'][0], b'wei_total', 1)
            locked, = await self.reply(a, 'rank_rpc_get_ranklist')
            self.assertEqual(locked, dict(r=0, rank_name=b'wei_total', page=1,
                                          rank=[], my_rank=-1, my_data={}))
            await self.rejected('locked')
            await self.admin.execute('@lv 50', guid=guid)
            async with self.client() as b:
                with patch.dict(CHARACTER, school=3, body_type=0):
                    other = await self.enter(b, 2)
                await self.admin.execute('@lv 46', guid=other.actor.guid)
                other_xiuwei = other.actor.properties.snapshot(View.STORE)['attr']['XIUWEI']
                other_pid = CODEC.wire(other.session.char.id)
                other_guid = other.actor.guid
            await self.wait_left(other_guid)

            # Offline B and online A come from the same committed checkpoint.
            props = me.actor.properties
            mine = props.snapshot(View.STORE)
            my_pid = CODEC.wire(me.session.char.id)
            data = await self.board(a, 'wei_total')
            scores = {r['pid']: r['score'] for r in data['rank']}
            self.assertEqual(scores, {my_pid: mine['attr']['XIUWEI'], other_pid: other_xiuwei})
            ordered = sorted(scores, key=lambda k: -scores[k])
            self.assertEqual([r['pid'] for r in data['rank']], ordered)
            self.assertEqual(data['my_rank'], ordered.index(my_pid))
            for entry in data['rank']:
                self.assertEqual(set(entry), {'pid', 'score', 'ud', 'user'})
                self.assertEqual(entry['ud'], {'hostnum': self.config.server_id})
                self.assertEqual(set(entry['user']), {'base'})
                self.assertEqual(set(entry['user']['base']), {'nickname'})
            self.assertEqual([r['pid'] for r in (await self.board(a, 'wei_school1'))['rank']], [my_pid])
            school3 = await self.board(a, 'wei_school3')
            self.assertEqual(([r['pid'] for r in school3['rank']], school3['my_rank']), ([other_pid], -1))
            self.assertEqual((await self.board(a, 'wei_total', 2))['rank'], [])

            await a.call(C2S['rank_get_my_data'][0], b'wei_school3', b'request-1')
            reply, request = await self.reply(a, 'rank_rpc_get_my_data')
            self.assertEqual((reply['my_rank'], request), (-1, b'request-1'))
            self.assertEqual(reply['my_data']['pid'], my_pid)
            await a.call(C2S['rank_get_rank_index'][0], b'wei_total', other_pid)
            self.assertEqual(await self.reply(a, 'rank_rpc_get_rank_idx'),
                             [b'wei_total', other_pid, ordered.index(other_pid)])
            await a.call(C2S['rank_get_server_max_level'][0])
            self.assertEqual(await self.reply(a, 'rank_rpc_get_max_level'), [dict(level=50)])

            # Malformed requests get no reply. The next valid request answers first.
            revision = props.revision
            for args in ((b'wei_total', 0), (b'wei_total', 2**31), (b'wei_total', b'1'),
                         (b'xiuwei', 1), (b'wei_school11', 1), (b'\xff', 1)):
                await a.call(C2S['rank_get_ranklist'][0], *args)
            await a.call(C2S['rank_get_rank_index'][0], b'wei_total', b'not-an-id')
            await a.call(C2S['rank_get_my_data'][0], b'wei_total', b'')
            await a.call(C2S['rank_get_server_max_level'][0])
            self.assertEqual(await self.reply(a, 'rank_rpc_get_max_level'), [dict(level=50)])
            for reason in ('invalid_page', 'invalid_request', 'unknown_board'):
                await self.rejected(reason)
            await self.rejected('invalid_key', 'rank_get_rank_index')
            await self.rejected('invalid_request_id', 'rank_get_my_data')
            self.assertEqual(props.revision, revision)

            # A failed commit leaves the board on the last committed version.
            def boom(state):
                state['base']['level'] = 1
                raise ValueError('rolled back')
            async with me.lock:
                with self.assertRaises(ValueError):
                    await world.change_locked(me, 'rank-rollback', boom)
            self.assertEqual(await self.board(a, 'wei_total'), data)

            # The board follows the current XIUWEI down, never the peak max_xiuwei.
            await self.admin.execute('@lv 45', guid=guid)
            lowered = props.snapshot(View.STORE)
            self.assertLess(lowered['attr']['XIUWEI'], mine['attr']['XIUWEI'])
            self.assertEqual(lowered['base']['max_xiuwei'], mine['base']['max_xiuwei'])
            data = await self.board(a, 'wei_school1')
            self.assertEqual(data['rank'][0]['score'], lowered['attr']['XIUWEI'])
            self.assertLess(data['rank'][0]['score'], lowered['base']['max_xiuwei'])

            # Relogin reads the same checkpoint the offline board used.
            async with self.client() as b:
                again = await self.enter(b, 2)
                self.assertEqual(again.actor.properties.snapshot(View.STORE)['attr']['XIUWEI'],
                                 other_xiuwei)
                data = await self.board(b, 'wei_school3')
                self.assertEqual((data['rank'][0]['score'], data['my_rank']), (other_xiuwei, 0))
                # A call outside the rpc.tsv arity is a protocol error for the registry.
                await b.call(C2S['rank_get_ranklist'][0], b'wei_total')
                await self.expect_closed(b)
            await self.wait_left(other_guid)

            # P9 persists base.school in the checkpoint. The offline fixture
            # must advance both copies for the school board to change.
            def move(db, entity):
                with db:
                    doc, = db.execute('SELECT document FROM sync_state WHERE entity=?', (entity,)).fetchone()
                    saved = _unpack(json.loads(doc))
                    self.assertEqual(saved['base']['school'], 3)
                    saved['base']['school'] = 1
                    db.execute('UPDATE sync_state SET document=? WHERE entity=?', (_dump(saved), entity))
                    db.execute('UPDATE avatars SET school=1 WHERE id=?', (entity,))
            await self.server.db.chat(move, CODEC.parse(other_pid))
            school1 = await self.board(a, 'wei_school1')
            self.assertEqual({r['pid'] for r in school1['rank']}, {my_pid, other_pid})
            self.assertEqual((await self.board(a, 'wei_school3'))['rank'], [])

if __name__ == '__main__':
    unittest.main()
