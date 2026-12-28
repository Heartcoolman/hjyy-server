"""TW 63.1.1.79, server-only draft. Only local tables and our own login patch."""
from collections import ChainMap
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from hjyy.config import ROOT
from hjyy.entities.avatar_members import imp_auction
from hjyy.entities.avatar_members.registry import Registry
from hjyy.gm import GmService
from hjyy.protocol.entity_id import new_id
from hjyy.services import b1_skills_wuxue as skills, client_hotfix, item_routing
from hjyy.services import life_skills as life, xingdang_growth as growth, xingdang_specials as chef
from hjyy.services import xiuwei_rank as rank
from hjyy.services.task_items import item_entries
from hjyy.services.tw_data import TwData
from hjyy.services.tw_table_loader import load_table
from hjyy.sync import p7_life_craft
from scripts.emulator_report import world_report
from tests.unit.test_p7b_xingdang_growth import NOW, RPCS, TW, character
from tests.unit.test_rank_p4e import CODEC, HOST, pid, row


def with_fish_points(tw):
    # Pending coordinated supplement registration. Never override a loaded table.
    name = 'spaces.s5.fishPoint'
    if name in tw.rows:
        return tw
    path = ROOT / 'runtime/HJYY-Dev/tw-typed-wave9c-fishpoint/tables' / (name + '.json')
    if sha256(path.read_bytes()).hexdigest() != 'c6634e10f0e95f5e80bbda07478dfc9ae16dd735ae74c28292b8319ae8106184':
        raise ValueError('Unexpected TW fishPoint export')
    return TwData(ChainMap({name: load_table(path)}, tw.rows))


class Contracts(unittest.TestCase):
    def test_new_calls_match_catalog_and_replies_are_client_only(self):
        routes = Registry(catalog=RPCS).current.by_name
        for name in ('auction_get_last_gold_box_info', 'rpc_elite_chef_shop_find_by_no',
                     'rpc_interactcom_fish_pool_collect'):
            evidence = RPCS.by_name[name]
            self.assertIn('C2S', evidence.directions)
            self.assertEqual(routes[name].signatures, set(evidence.sampled_arities))
        for back in ('auction_rpc_event', 'rpc_elite_chef_shop_do_event',
                     'rpc_start_show_collect_bar', 'rpc_hide_collect_bar'):
            self.assertEqual(RPCS.by_name[back].directions, ('S2C',))
            self.assertNotIn(back, routes)

    def test_all_subtags_successfully_empty_do_not_rank_by_xiuwei(self):
        options = dict(host=HOST, wire=CODEC.wire)
        rows = [row(1, 100), row(2, 200)]
        tags = [tag for group in (14, 23, 191, 231) for tag in TW.get('rank_data', group)['real_sub_tag']]
        self.assertEqual(len(tags), 14)
        for tag in tags:
            with self.subTest(tag=tag):
                self.assertEqual(rank.ranklist(TW, rows, pid(1), tag, 2, **options),
                                 (rank.RANKLIST, dict(r=1, rank_name=tag, rank=[], page=2,
                                                     my_rank=-1, my_data={})))
                self.assertEqual(rank.my_data(TW, rows, pid(1), tag, b'request', **options),
                                 (rank.MY_DATA, dict(my_rank=-1, my_data={}), b'request'))
                self.assertEqual(rank.rank_index(TW, rows, pid(1), tag, CODEC.wire(pid(2)),
                                                 parse=CODEC.parse, **options)[-1], -1)
        with self.assertRaisesRegex(rank.Rejected, 'invalid_page'):
            rank.ranklist(TW, rows, pid(1), 'rank_king', 0, **options)

    def test_identity_points_have_their_own_wallet(self):
        state = character(identity=1, new_hangdang_token=7)
        self.assertEqual(TW.get('wealth_token_definition', 54)['token_name'], '精进积分')
        _, unpaid = growth.reward(state, TW, 50390, bound=True, now=NOW)
        self.assertEqual(unpaid, [])
        self.assertEqual(state['base']['new_hangdang_token'], 10)
        self.assertEqual(state['identity']['business_fee_value'], {49: 20})
        self.assertEqual(state['identity']['skill_fee_value'], {50: 20})

    def test_only_sellable_public_quotes_and_price_ranges(self):
        no = 3158242
        goods = TW.get('chef_commerce_shop_goods', no)
        low, high = goods['price_lower_limit'], goods['price_upper_limit']
        sid, other, bound, stale = [new_id().hex() for _ in range(4)]
        offers = {key: dict(sid=key, No=no, price=price, wrap_count=1, bind=int(key == bound))
                  for key, price in ((sid, low), (other, high), (bound, low), (stale, high+1))}
        base = dict(nickname='神厨', school=1, body_type=1, silver=low)
        props = Mock()
        props.has_root.return_value = True
        props.snapshot_root.side_effect = lambda k, view: offers if k == chef.SHOP else base
        actor = SimpleNamespace(guid=1, properties=props, entity=SimpleNamespace(wire_id=new_id()))
        seller = SimpleNamespace(actor=actor, pending=False, session=SimpleNamespace(state='IN_GAME'))
        world = SimpleNamespace(players={1: seller}, tw=TW,
                                app=SimpleNamespace(config=SimpleNamespace(server_id=HOST)))
        self.assertEqual(chef.browse_shops(world, seller), (0, {}))
        _, shops = chef.browse_shops(world, None)
        shop = shops[actor.entity.wire_id]
        self.assertEqual(shop['no_to_price'], {no: [low, high]})
        self.assertNotIn('silver', shop['player_info']['base'])
        _, result = chef.browse_shops(world, None, no)
        self.assertEqual(list(result['items']), [sid, other])
        self.assertEqual(result['items'][sid], dict(No=no, price=low, price_type=goods['currency_no']))
        self.assertEqual(chef.browse_shops(world, None, 348003), (chef.ERR_NOT_PARAM, {}))
        seller.pending = True
        self.assertEqual(chef.browse_shops(world, None, no), (0, {'items': {}}))

    def test_v3_upgrades_v2_without_wrapping_other_stall_operations(self):
        config = ModuleType('config')
        config.client = ModuleType('config.client')
        common = ModuleType('hexm.common.util.uwsgi_helper')
        http = ModuleType('hexm.client.util.uwsgi_http_helper')
        class Old:
            _hjyy_offline_v2 = True
            post_to_uwsgi = Mock()
        class Helper:
            path = '/food_stall/'
            def post_to_uwsgi(self, path, data, callback):
                return 'forwarded'
        common.UwsgiHelper, http.UwsgiHttpHelper = Helper, Old
        old = Old.post_to_uwsgi
        content = client_hotfix.RANK_HOTFIX['content']
        with patch.dict(sys.modules, {'config': config, common.__name__: common, http.__name__: http}):
            exec(content, {})
            once = Helper.post_to_uwsgi
            exec(content, {})
        self.assertIs(once, Helper.post_to_uwsgi)
        self.assertIs(Old.post_to_uwsgi, old)
        helper, callback = Helper(), Mock()
        self.assertIsNone(helper.post_to_uwsgi('get_stall_info', {'fields': -1}, callback))
        self.assertEqual(helper.post_to_uwsgi('get_history_by_pid', {}, callback), 'forwarded')
        helper.path = '/community/'
        self.assertEqual(helper.post_to_uwsgi('get_stall_info', {}, callback), 'forwarded')
        callback.assert_called_once_with(0, {})

    def test_frozen_events_are_counted_without_affecting_visibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for file in ('errors.log', 'protocol.jsonl', 'unknown_rpc.jsonl', 'gaps.jsonl'):
                (directory / file).touch()
            (directory / 'sessions.jsonl').write_text(json.dumps(dict(session_id='a', state='IN_GAME', timestamp=NOW)))
            entity = dict(session_id='a', epoch=1, observer=1, target=2, kind='Npc')
            events = [dict(entity, event='create'), dict(session_id='a', event='frozen_feature_rejected'),
                      dict(session_id='b', event='frozen_feature_rejected'), dict(entity, event='remove')]
            (directory / 'world.jsonl').write_text('\n'.join(map(json.dumps, events)))
            result = world_report(directory)['world']
            self.assertEqual(result['events'], dict(create=1, frozen_feature_rejected=1, remove=1))
            self.assertFalse(result['sequence_issues'])
            self.assertEqual(len(result['npc_events']), 2)


class ReadOnly(unittest.IsolatedAsyncioTestCase):
    async def test_no_previous_gold_box_uses_event_ten(self):
        import asyncio
        session = SimpleNamespace(state='IN_GAME', entity=SimpleNamespace(guid=1), reply=AsyncMock())
        player = SimpleNamespace(session=session, pending=False, lock=asyncio.Lock())
        session.app = SimpleNamespace(world=SimpleNamespace(players={1: player}))
        await imp_auction.auction_get_last_gold_box_info(session, 'auction_get_last_gold_box_info', ())
        session.reply.assert_awaited_once_with('auction_rpc_event', 0, dict(event=10, data=dict(info={})))

    async def test_gm_preserves_omitted_speed_and_rounds_real_values(self):
        props = Mock(entity_id=new_id(), revision=1)
        props.snapshot.return_value = {}
        point = with_fish_points(TW).get('spaces.s5.fishPoint', 46)
        actor = SimpleNamespace(properties=props, body=SimpleNamespace(spaceno=5),
                                pose=(*point['fish_interact_position'], 0))
        player = SimpleNamespace(actor=actor, session=SimpleNamespace(char=None), pending=False,
                                 view=SimpleNamespace(members={}))
        world = SimpleNamespace(players={1: player}, scene={'id': 5}, chat=None)
        service = SimpleNamespace(app=SimpleNamespace(world=world, config=SimpleNamespace(catalog_items=True)),
                                  _require_live=AsyncMock(), get_catalog=AsyncMock(return_value=Mock()),
                                  _available_scenes=Mock(), console=Mock())
        for speed, expected in ((None, None), (0, 0), (2.12345, 2.123)):
            actor.motion = lambda now: (*actor.pose, speed)
            entry, = (await GmService.players(service))['players']
            self.assertEqual(entry['speed'], expected)


class Jiangnan(unittest.TestCase):
    def setUp(self):
        self.tw = with_fish_points(TW)
        self.assertEqual(len(self.tw.rows['spaces.s5.fishPoint']), 80)
        self.water = self.tw.get('spaces.s5.fishPoint', 46)
        self.view = life.HarvestView(5, 1, {}, self.water['fish_interact_position'])
        self.state = character(gold=self.tw.get('com_collect_skill', '4_1')['learn_fee'])
        p7_life_craft.initialize(self.state, self.tw)
        self.rod = 348003
        item_routing.grant_stacks(self.state, self.tw, [(self.rod, 1)], bind=0)
        self.key, = (k for k, item in item_entries(self.state['identity_stuffs_data']) if item['No'] == self.rod)
        self.wire = new_id()

    def equip(self):
        self.assertEqual(life.learn_skill(self.state, self.tw, 0, 4, 1)[0], 0)
        skills.equip_anqi(self.state, self.tw, (1, self.rod, self.key), NOW)
        self.assertEqual(life.equip_life_weapon(self.state, self.tw, self.rod), 0)

    def cast(self, view=None):
        return life.start_collect(self.state, self.tw, self.wire, self.key, view=view or self.view,
                                  now=NOW, water_id=self.water['id'])

    def test_skill_tool_and_water_checks(self):
        with self.assertRaises(skills.Refused):
            skills.equip_anqi(self.state, self.tw, (1, self.rod, self.key), NOW)
        self.equip()
        before = deepcopy(self.state)
        self.assertEqual(self.cast(replace(self.view, scene=7)), life.COLLECT_DATA_INVALID)
        self.assertEqual(self.cast(replace(self.view, position=self.tw.get(
            'spaces.s5.fishPoint', 80)['fish_interact_position'])), life.COLLECT_DATA_INVALID)
        self.assertEqual(self.state, before)
        self.state['identity_stuffs_data'][self.key]['tools_durability'] = 0
        self.assertEqual(self.cast(), life.COLLECT_TOOL_DUR)
        with self.assertRaises(skills.Refused):
            skills.equip_anqi(self.state, self.tw, (1, self.rod, self.key), NOW)

    def test_reel_windows_are_not_automatic_catches(self):
        self.equip()
        self.assertEqual(self.cast(), life.OK)
        before = deepcopy(self.state)
        def reel(seconds, wire=self.wire, view=self.view):
            return life.finish_collect(self.state, self.tw, wire, view=view, now=NOW + seconds)
        self.assertEqual(reel(4)[0], life.COLLECT_DATA_INVALID)
        self.assertEqual(reel(6, new_id())[0], life.COLLECT_DATA_INVALID)
        self.assertEqual(reel(6, view=replace(self.view, epoch=2))[0], life.COLLECT_DATA_INVALID)
        self.assertEqual(reel(15)[0], life.FISH_TIMEOUT)
        self.assertEqual(self.state, before)
        comp = self.tw.get('components', '16000_1')
        for seconds, group in zip((5, 7, 13), comp['pool_time_fish_group'], strict=True):
            self.state = deepcopy(before)
            code, result = reel(seconds)
            self.assertEqual(code, 0)
            no, quantity = next(iter(result['items'].items()))
            self.assertIn((no, quantity), [r[:2] for r in group])
            self.assertEqual(reel(seconds)[0], life.COLLECT_DATA_INVALID)
