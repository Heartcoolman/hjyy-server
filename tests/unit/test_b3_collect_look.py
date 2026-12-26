"""B3 TW 63.1.1.79. Detached schema and private SQLite only."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.config import ROOT
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_b3_collect_look as imp
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.services import b3_collect_look as svc, character, day_play, item_routing
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.storage.database import Database
from hjyy.sync import b3_collect_look as fields, tw_permissions
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View

SCHEMA = fields.extend(CATALOG)
# player_face_data[1] and player_hair_data[1] are body 1, school 1.
RAW = b'\xff\x02' + b'\0'.join([b'', b'', b'1', b'1', b'1', b'0', b'\1' * 3])
FACE = dict(face_info_version=2, face_info=RAW)
NOW = int(datetime(2023, 3, 20, tzinfo=day_play.TZ).timestamp())


def fresh():
    state = dict(base=dict(school=1, body_type=1, nickname='江湖客', level=69),
                 equip_views=dict(has_views={}, dress_pos={}, dress_views={}, hide_weapon=False))
    fields.restore(state)
    return state


class CollectionLook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        self.state = fresh()

    def give(self, *stacks):
        item_routing.grant_stacks(self.state, self.tw, stacks, bind=1)

    def call(self, name, *args, body=None, **extra):
        wire, _ = decode_args(encode_args(list(args)))
        self.assertIn(len(wire), imp.ROUTES[name].arity)
        trial = deepcopy(self.state)
        result = svc.apply(trial, self.tw, name, wire, NOW, body=body, **extra)
        SCHEMA.validate(trial)
        self.state = trial
        return result

    def test_routes_real_calls_receivers_and_permissions(self):
        catalog = RpcCatalog.load(EXPORT)
        self.assertEqual(len(imp.ROUTES), 50)
        for name, method in imp.ROUTES.items():
            source = catalog.get(name)
            self.assertIn('C2S', source.directions)
            self.assertEqual(method.signatures, set(source.sampled_arities))
            self.assertEqual(method.requires, 'catalog')
            reply = imp._reply(name, svc.INVALID, {}, [0] * method.arity[0])
            self.assertIn('S2C', catalog.get(reply[0]).directions)
        with patch.dict(tw_permissions._GROUPS, fields.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(SCHEMA)

    def test_fragment_progress_and_replay(self):
        cfg = self.tw.get('collect_items', 1)
        item, = cfg['progress_prop']
        self.give((item, cfg['progress_max']))
        action = 'collection_progress_unlock_collection_item'
        self.call(action, 1)
        self.assertEqual(self.state['collection_progress']['unlocked_items'][1]['unlocked_times'], 1)
        with self.assertRaises(svc.Refused):
            self.call(action, 1)
        self.assertNotIn('collection_progress', SCHEMA.project(self.state, View.OBSERVER))

    def test_comment_share_disguise_only_with_owned_card_in_instance(self):
        self.call('rpc_renwuzhi_card_interact_operation', {'type': 2})
        self.assertEqual(self.state[svc.LOCAL]['interactions'], {2: 1})
        with self.assertRaises(svc.Refused):
            self.call('rpc_renwuzhi_card_interact_operation', {'type': 1, 'No': 10014})
        start = 'rpc_renwuzhi_fuben_start'
        with self.assertRaises(svc.Refused):
            self.call(start)
        body = SimpleNamespace(spaceno=self.tw.get('renwuzhi_consts', 1)['space_list'][0])
        with self.assertRaises(svc.Refused):
            self.call(start, body=body)
        self.state['renwuzhi_cards'] = {'AAAAAAAAAAAAAAAA': {'No': 10014}}
        self.assertEqual(self.call(start, body=body)['choices'], [1])
        self.call('rpc_renwuzhi_start_makeup', 0, True, body=body)
        with self.assertRaises(svc.Refused):
            self.call('rpc_renwuzhi_start_makeup', 1, False, body=body)
        self.assertEqual(self.state[svc.LOCAL]['disguise_buff'], self.tw.get('renwuzhi_fuben_data', 1)['buff_id'])
        self.assertNotIn(svc.LOCAL, SCHEMA.project(self.state, View.OWNER))

    def test_discovery_needs_correct_map_clues_and_single_reward(self):
        cfg = self.tw.get('tianjige_ming_sheng_data', 1)
        body = SimpleNamespace(spaceno=cfg['target_space'], position=cfg['target_position'])
        args = ('tianjige_ming_sheng_collect', {'id': 1, 'url': '竹林雾隐'})
        with self.assertRaises(svc.Refused):
            self.call(*args, body=body)
        self.state['tianjimilu'] = dict(ming_sheng_clues=dict.fromkeys(cfg['clue_id'], NOW))
        self.call(*args, body=body)
        self.call('tianjige_ming_sheng_get_reward', 1)
        number = self.tw.get('rewards', cfg['reward'])['fixed_stuff'][0][0]
        self.assertTrue(any(v.get('No') == number for v in self.state[
            item_routing.destination(self.tw, number)].values() if type(v) is dict))
        self.call(*args, body=body)
        with self.assertRaises(svc.Refused):
            self.call('tianjige_ming_sheng_get_reward', 1)

    def test_scenery_photo_cannot_inflate_count_or_spoof_weather(self):
        cfg = self.tw.get('tianjige_scenery', 1)
        body = SimpleNamespace(spaceno=cfg['target_space'], position=cfg['target_position'])
        args = ('tianjige_scenery_collect', 1, cfg['name'], 1, 0)
        with self.assertRaises(svc.Refused):
            self.call(*args, body=SimpleNamespace(spaceno=5, position=body.position))
        self.call(*args, body=body)
        self.call(*args, body=body)
        info = self.state['tianjimilu']
        self.assertEqual(info['collected_num'][6], cfg['record_count'])
        self.assertEqual(set(info['clues']), set(cfg['collect_award_clue']))

    def test_ming_sheng_dialog_gift_postcard(self):
        npc = self.tw.get('tianjige_ming_sheng_clue_data', 1)['NPC_id']
        action = ('tianjige_ming_sheng_clue_npc_dialog', dict(npc_no=npc))
        with self.assertRaises(svc.Refused):
            self.call(*action)
        self.call(*action, npcs={new_id(): npc})
        source, dest, ledger = self.state['tianjimilu'], {}, {}
        svc.clue_gift(self.tw, source, dest, ledger, svc.CLUES[0], 1, NOW)
        self.assertEqual(dest['ming_sheng_clues'][1], NOW)
        with self.assertRaises(svc.Refused):
            svc.clue_gift(self.tw, source, dest, ledger, svc.CLUES[0], 1, NOW)
        card = self.call('tianjige_ming_sheng_save_mingxinpian', dict(url='竹林雾隐', ts=0))
        self.call('tianjige_ming_sheng_delete_mingxinpian', card['postcard_id'])

    def test_real_collection_reward_credits_token_and_stacks_once(self):
        self.state['tianjimilu'] = {'collected_num': {1: 10}}
        self.call('tianjimilu_get_collection_reward', 1, 10)
        self.assertEqual(self.state['tianjimilu']['point'], 10)
        with self.assertRaises(svc.Refused):
            self.call('tianjimilu_get_collection_reward', 1, 10)

    def test_book_view_and_claim_require_archive_window_and_authorized_count(self):
        self.state['collection_book'] = {1: {'book_no': 1, 'collection_count': 6,
                                             **{k: {'collected': 1} for k in range(3127016, 3127022)}}}
        self.call(svc.BOOK[0], 1, 3127016)
        self.call(svc.BOOK[1], 1, 0)
        self.assertEqual(self.state['collection_book'][1]['fetched_index'], [0])
        with self.assertRaises(svc.Refused):
            self.call(svc.BOOK[1], 1, 0)
        with self.assertRaises(svc.Refused):
            self.call(svc.BOOK[1], 1, 1)

    def test_rename_block_missing_card_and_cooldown(self):
        call = 'base_change_nickname'
        with self.assertRaises(svc.Refused):
            self.call(call, '江湖新客')
        self.give((self.tw.get('nickname_change_config', 1)['card_id'], 2))
        with self.assertRaises(svc.Refused) as ctx:
            self.call(call, self.tw.get('name_block', 1)['name'])
        self.assertEqual(ctx.exception.code, 102007)
        self.call(call, '江湖新客')
        with self.assertRaises(svc.Refused):
            self.call('change_nickname', '江湖过客')
        self.assertEqual(SCHEMA.project(self.state, View.OBSERVER)['base']['nickname'], '江湖新客')

    def test_paid_plan_and_packed_face_owner_only(self):
        self.state['base']['diamond'] = 50
        self.call('rpc_makeup_buy_plan', 1)
        self.assertEqual(self.state['base']['diamond'], 0)
        self.call('rpc_makeup_save_face_info', FACE, 3)
        self.call('rpc_makeup_auto_unlock')
        self.assertEqual(self.state['appearance']['makeup_plan'][3]['face_info'], RAW)
        with self.assertRaises(svc.Refused):
            self.call('rpc_makeup_save_face_info', dict(FACE, hair=13), 1)
        peer = SCHEMA.project(self.state, View.OBSERVER)
        self.assertNotIn('face_info', peer['base'])
        self.assertNotIn('appearance', peer)

    def test_makeup_mesh_cost_missing_and_second_save(self):
        # male_makeup_data3[206].unlock_id=190 -> makeup_unlock_data.stuff_id.
        raw = b'\xff\x03' + b'\0'.join([b'', b'19:206' + b'\1' * 5, b'1', b'1', b'1', b'0',
                                         b'\1' * 3])
        args = ('rpc_makeup_save_face_info', dict(FACE, face_info=raw), 1)
        with self.assertRaises(svc.Refused):
            self.call(*args)
        cfg = self.tw.get('makeup_unlock_data', 190)
        self.give((cfg['stuff_id'], cfg['stuff_number']))
        self.assertEqual(self.call(*args)['unlock_ids'], [190])
        self.assertEqual(self.call(*args)['unlock_ids'], [])
        self.assertIn(190, self.state['appearance']['makeup'])

    def test_standing_and_suit_projection(self):
        self.state['equip_views']['has_views'].update(
            dict.fromkeys(self.tw.get('equip_view_suits', 5)['item_ids'], -1))
        self.call('rpc_dress_view_suit', 5)
        self.call('rpc_equip_view_switch_standing', 1)
        visible = SCHEMA.project(self.state, View.OBSERVER)['equip_views']
        self.assertEqual(visible['standing_version'], 1)
        self.assertNotIn('has_views', visible)

    def test_hair_unlock_use_and_public_projection(self):
        equip = self.state['equip_views']
        equip['has_views'][1550] = -1
        equip['dress_views'][1550] = dict(index=6)
        self.give((397818, 10))
        self.call('rpc_hair_dyeing_unlock', 1550, 1, False)
        self.call('rpc_hair_dyeing_use', 1550, 1)
        with self.assertRaises(svc.Refused):
            self.call('rpc_hair_dyeing_unlock', 1550, 1, True)
        visible = SCHEMA.project(self.state, View.OBSERVER)['equip_views']
        self.assertNotIn('hair_dyeing', visible)
        self.assertEqual(visible['dress_views'][1550]['hair_cur_plan'], 1)
        self.call('rpc_hair_dyeing_use', 1550, 0)
        self.assertNotIn('hair_cur_plan', self.state['equip_views']['dress_views'][1550])

    def test_upgrade_pattern_and_hair_second_material_refusal(self):
        self.state['equip_views']['has_views'].update({830: -1, 1520: -1, 1558: -1})
        self.give((201339, 1), (201641, 1), (3169951, 5))
        self.call('rpc_view_level_up', 830)
        self.call('rpc_upgrade_dress_view', 1522)
        self.assertTrue({1271, 1522} <= self.state['equip_views']['has_views'].keys())
        old = deepcopy(self.state)
        with self.assertRaises(svc.Refused):
            self.call('rpc_hair_dyeing_unlock', 1558, 10, True)
        self.assertEqual(self.state, old)

    def test_default_expression_and_personal_channel_are_private(self):
        self.call('rpc_set_default_face_expression', new_id().hex())
        self.call('rpc_set_use_default_face_expression', 0)
        self.call('rpc_delete_default_face_expression')
        key = new_id().hex()
        self.call('rpc_set_hide_sys_msg_personal_channel', key, 1, True)
        self.assertEqual(self.state['chat']['hide_sf_msg'][key], [1])
        self.assertNotIn('face_expression', SCHEMA.project(self.state, View.OBSERVER))


class Identity(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / 'private.sqlite')
        await self.db.open()
        self.addAsyncCleanup(self.db.close)
        sql = (ROOT / 'migrations/025_b3_collect_look.sql').read_text()
        await self.db.chat(lambda db: db.executescript(sql))
        await self.db.enable_properties()
        self.account = await self.db.login('独立角色')
        birth = self.tw.get('avatar_birth', 1)
        config = SimpleNamespace(spaceno=birth['instance'], spawn=birth['char_pos'], yaw=birth['char_yaw'])
        self.host = 1
        for nickname in ('江湖新客', '江湖客'):
            self.char, payload = character.build_character(
                dict(school=1, body_type=1, nickname=nickname), config)
            await self.db.create(self.account, self.host, self.char, payload)

    async def test_unique_name_failure_rolls_back_checkpoint_and_card(self):
        state = fresh()
        card = self.tw.get('nickname_change_config', 1)['card_id']
        item_routing.grant_stacks(state, self.tw, [(card, 1)], bind=1)
        props = await self.db.load_properties(self.char.id, 1, SCHEMA, LIVE_VERSION, state)
        before = props.snapshot(View.STORE)

        def rename(draft):
            svc.rename(draft, self.tw, '江湖新客', NOW)
            return b''

        with self.assertRaises(svc.Refused):
            await self.db.commit_properties(props, 'rename', rename, extra_commit=(
                lambda db, key, saved: svc.commit_name(db, key, '江湖新客')))
        self.assertEqual(props.revision, 0)
        self.assertEqual(props.snapshot(View.STORE), before)
        self.assertEqual((await self.db.select(self.account, self.host, self.char.id)).nickname, '江湖客')

    async def test_account_reset_does_not_replace_nickname(self):
        await self.db.save_face_draft(self.account, self.host, {}, '江湖客')
        session = SimpleNamespace(app=SimpleNamespace(db=self.db, config=SimpleNamespace(
            server_id=self.host)), account_id=self.account, state='CHARACTER_SELECT')
        await imp.account(session, 'account_reset_face_info', [FACE])
        stored = await self.db.face_draft(self.account, self.host)
        self.assertEqual(stored['nickname'], '江湖客')
        self.assertEqual(stored['face_data']['face_info'], RAW)

    async def test_shares_require_exact_code_and_server(self):
        code = await self.db.chat(svc.share, self.host, self.account, RAW)
        self.assertEqual(await self.db.chat(svc.fetch, self.host, code), {'No_1': RAW})
        self.assertEqual(await self.db.chat(svc.fetch, self.host + 1, code), {})
        self.assertEqual(await self.db.chat(svc.share, self.host, self.account, RAW), code)
