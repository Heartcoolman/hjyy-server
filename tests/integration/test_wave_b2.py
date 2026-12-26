"""TW 63.1.1.79 server-only draft. Real TCP/Protobuf peers, temporary SQLite, port 0."""
import asyncio
from datetime import datetime, timedelta
import time
from unittest.mock import patch

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import b2_zongmen as sect, item_routing, zongmen, zongmen_buildings
from hjyy.services.task_items import NORMAL_BAG, item_entries
from hjyy.sync.zongmen import OBJ
from hjyy.sync.zongmen_draw import BAG
from tests.integration import test_dungeon_coop as coop
from tests.integration.lv129_support import Loopback


class WaveB2(Loopback):
    def count(self, role, root, number):
        return sum(v['wrap_count'] for _, v in item_entries(self.snapshot(role)[root])
                   if v['No'] == number)

    async def test_sect_shop_study_event_and_resume(self):
        peer, role = await self.new_peer(0, level=80)
        other, _ = await self.new_peer(1, level=80)

        async def submit(action, *args):
            name = 'rpc_zongmen_' + action
            code, _, info = await self.rpc(peer, name, *args, back=name + '_back')
            self.assertEqual(code, 0, action)
            return info['__cc_zongmen__']

        await submit('create_zongmen', '暮雨')
        row = self.tw.get('zongmen_npc_shop_items_stuff_id', 3171001)
        book = row['prop_equip_no']

        def prepare(data):
            obj = data[OBJ]
            obj['disciples'][1001] = {'level': self.tw.get('disciple_prop_misc', 1)['book_level'][0]}
            for hall, level in row['build_level']:
                obj['buildings'][hall] = {'level': level}
            obj['stock'].update(zongmen_buildings.stock_limits(self.tw, obj))

        await self.edit(role, prepare)
        buy = (row['npcshop_np'], row['goods_no'], 2)
        raw = await submit('npcshop_buy', *buy)
        self.assertEqual(raw['buildings_info']['cangku']['stock'][book], 2)
        self.assertEqual(self.count(role, BAG, book), 2)
        self.assertEqual(self.count(role, NORMAL_BAG, book), 0)
        before = self.snapshot(role)
        code, *_ = await self.rpc(peer, 'rpc_zongmen_npcshop_buy', *buy[:2], row['limit_max'],
                                  back='rpc_zongmen_npcshop_buy_back')
        self.assertEqual(code, 209839)
        self.assertEqual(before, self.snapshot(role))
        raw = await submit('disciple_study_book', 1001, book, 0)
        task = raw['book']['study_task'][0]
        self.assertEqual(self.count(role, BAG, book), 1)
        self.assertEqual(raw['disciples_info']['disciple_1001']['state'], 7)
        self.assertNotIn(OBJ, other.props)
        await self.restart()
        peer, role = await self.resume(0)
        self.assertEqual(self.count(role, BAG, book), 1)
        self.assertEqual(self.snapshot(role)[OBJ]['study'][0]['task_id'].encode(), task['task_id'])
        # Move only the isolated sect clock to tomorrow's first table-defined resource window.
        start = self.tw.get('zongmen_random_events', 1)['refresh_start_time'][0][0]
        tomorrow = datetime.now(zongmen.TW_ZONE) + timedelta(days=1)
        noon = tomorrow.replace(hour=int(start), minute=1, second=0, microsecond=0)
        with patch.object(sect, 'clock', return_value=int(noon.timestamp())):
            raw = await submit('refresh_random_event', [], 0)
            books = raw['disciples_info']['disciple_1001']['book_data']
            self.assertEqual(books['book_exp_data'][book], task['study_exp'])
            events = raw['random_event']['events']
            self.assertEqual(len(events), self.tw.get('zongmen_random_events_limit', 1)['max'])
            eid = next(iter(events))
            await submit('ignore_random_event', eid)
            code, *_ = await self.rpc(peer, 'rpc_zongmen_ignore_random_event', eid,
                                      back='rpc_zongmen_ignore_random_event_back')
            self.assertEqual(code, sect.CLOSED)
            raw = await submit('pull_stub_data', 'panel')
            self.assertEqual(raw['buildings_info']['cangku']['stock'][book], 1)
            self.assertEqual(raw['random_event']['events'][eid]['state'], 2)
