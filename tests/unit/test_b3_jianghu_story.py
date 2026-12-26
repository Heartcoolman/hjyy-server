"""TW 63.1.1.79. Real catalog, typed checkpoints and disposable SQLite only."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hjyy.entities.avatar_members import imp_b3_jianghu_story as api
from hjyy.protocol.entity_id import new_id
from hjyy.services import b3_jianghu_story as story, chapter, item_routing, mail
from hjyy.services import p9_jianghu as old
from hjyy.sync import b3_jianghu_story as sync, live, tw_permissions
from hjyy.sync.schema import View
from hjyy.services.task_items import item_entries
from tests.unit.test_p9a_jianghu import (TW, NOW, WIRE, ENTITY, RPCS, Realm,
                                        accepted, count, player, step, witness)


def unlock_state():
    state = player()
    item_routing.grant_stacks(state, TW, TW.get('npc_token', 15)['unlock_stuff'], bind=1)
    return state


def apply(state, name, *args, **options):
    return story.apply(state, TW, witness(), name, args, **options)


def finished(no):
    data = accepted(no)
    for _ in TW.get('adventure_tasks', no)['task_nos']:
        step(data, TW)
    return data


class Contracts(unittest.TestCase):
    def test_routes_and_permissions(self):
        self.assertEqual(len(api.ROUTES), 46)
        for name, route in api.ROUTES.items():
            self.assertEqual(set(RPCS.get(name).sampled_arities), route.signatures, name)
            self.assertEqual(route.requires, 'catalog')
        self.assertEqual(api.ROUTES['rpc_stop_prologue'].keywords, ('prologue_id',))
        with patch.dict(tw_permissions._GROUPS, sync.PERMISSIONS_GROUPS):
            tw_permissions.verify_permissions(sync.extend(live.CATALOG))

    def test_all_49_token_templates_unlock_only_their_own_npc(self):
        schema = sync.extend(live.CATALOG)
        self.assertEqual(len(TW.rows['npc_token']), 49)
        for no, row in TW.rows['npc_token'].items():
            with self.subTest(no=no):
                state = player()
                item_routing.grant_stacks(state, TW, row['unlock_stuff'], bind=1)
                apply(state, 'rpc_unlock_npc_token', no)
                npc, amount = row['unlock_exp']
                self.assertEqual(state[story.FAVOR]['favors'], {npc: dict(qingyi=amount, qingyi_level=1)})
                schema.validate(state)

    def test_all_token_tiers_and_galleries(self):
        data = unlock_state()
        for table, key in [('npc_token_star_mode', 'star_mode_15'), ('npc_token_level_mode', 'lv_mode_15')]:
            costs = [cost for row in TW.rows[table].values() for cost in row[key]]
            item_routing.grant_stacks(data, TW, costs, bind=1)
        apply(data, 'rpc_unlock_npc_token', 15)
        for star, end in enumerate(TW.get('npc_token', 15)['token_lv_by_star']):
            if star:
                apply(data, 'rpc_upstar_npc_token', 15)
            while data['npc_token_bag'][15]['token_level'] < end:
                apply(data, 'rpc_upgrade_npc_token', 15)
            with self.assertRaises(story.Rejected):
                apply(data, 'rpc_upgrade_npc_token', 15)
        with self.assertRaises(story.Rejected):
            apply(data, 'rpc_upstar_npc_token', 15)
        self.assertEqual(data['npc_token_bag'][15], dict(token_No=15, token_level=60, token_star=5))
        full = story.gallery_query(data, 'npc_find_all_collections', (), TW)[1]['data']
        self.assertEqual(set(full['database']['mail'][67]), {4, 5, 6, 81})
        self.assertEqual(set(full['database']['sound'][67]), {7, 8, 9})
        self.assertEqual(set(full['local'][67]['social']), {70, 71, 72})
        self.assertEqual(set(full['local'][67]['chat']), {1, 2, 3})
        self.assertIn(4, full['local'][67]['expression'])
        sync.extend(live.CATALOG).validate(data)

    def test_level_picture_and_plot_require_real_progress(self):
        data = player()
        data['npc_token_bag'] = {
            k: dict(token_No=k, token_star=5, token_level=60) for k in TW.get(
                'npc_token_map', 67)['token_nos']}
        data['npc_favor_data'] = dict(favors={67: dict(
            qingyi=TW.get('npc_qingyi_level', 6)['need_qingyi'], qingyi_level=6)})
        apply(data, 'qingyi_level_up', 67)
        self.assertIn(28012, data['npc_alarm_clock']['unlock_npcs'])
        data['adventure'] = dict(finally_finished={463: 1})
        result = story.gallery_query(data, 'npc_collections_find', (b'67', [b'picture', b'plot']), TW)
        self.assertEqual(result[1]['data'], {'picture': {1: NOW}, 'plot': {2: 1}})
        with self.assertRaises(old.Rejected):
            story.gallery_query(data, 'npc_collections_find', ('67', ['invalid']), TW)

    def test_red_dots_are_scoped_to_the_requested_album(self):
        data = player()
        album = TW.get('collection_npcs', 67)['photo_no']
        data['npc_album'] = dict(npc_photo_unlocked={album: {1: 1}}, npc_photo_notify={album: {1: 1}})
        data['story_collect'] = dict(biography_notify={67: 1}, biography_title_notify={67: 1})
        apply(data, 'npc_photo_clear_notify', album, 1)
        self.assertEqual(data['npc_album'], dict(npc_photo_unlocked={album: {1: 1}}, npc_photo_notify={}))
        apply(data, 'biography_clear_notify', 67, 1)
        self.assertEqual(data['story_collect'], dict(biography_notify={67: 1}, biography_title_notify={}))
        with self.assertRaises(story.Rejected):
            apply(data, 'npc_photo_clear_notify', album, 2)

    def test_recycle_requires_actual_instance_and_daily_or_weekly_cap(self):
        data = player()
        row = TW.get('npc_recycle_data', 3)
        data['base']['school'] = row['school_required'][0]
        number = row['recycle_stuffs_no'][0]
        limit = row['recycle_time_limit']
        item_routing.grant_stacks(data, TW, [(number, limit+1)], bind=1)
        key = next(k for k, v in data['normal_stuffs_data'].items() if isinstance(v, dict))
        with self.assertRaises(story.Rejected):
            apply(data, story.RECYCLE, 3, {key: dict(No=row['recycle_stuffs_no'][1], count=1)})
        apply(data, story.RECYCLE, 3, {key: dict(No=number, count=limit)})
        self.assertEqual(data['base']['gold'], limit * row['token_num'][0])
        self.assertEqual(count(data, number), 1)
        with self.assertRaises(story.Rejected):
            apply(data, story.RECYCLE, 3, {key: dict(No=number, count=1)})

    def test_npc_sewing_and_dressing_requires_favor_materials_and_ownership(self):
        data = player()
        row = TW.get('npc_cloth_view', 1)
        data['npc_favor_data'] = dict(favors={38: dict(favor=TW.get('npc_cloth', 315031)['like_value_min'])})
        with self.assertRaises(story.Rejected):
            apply(data, 'rpc_sew_npc_view', 1)
        item_routing.grant_stacks(data, TW, [(row['tailor_stuff'], row['stuff_count'])], bind=1)
        apply(data, 'rpc_sew_npc_view', 1)
        apply(data, 'rpc_dress_npc_view', 38, [1])
        self.assertEqual(data['npc_views']['dress_views'][38], {7: 1})
        self.assertEqual(count(data, row['tailor_stuff']), 0)
        cost = TW.get('cloth_color_plan_cost', 2)['price']
        data['base']['gold'] = cost
        apply(data, 'rpc_npc_unlock_dyeing_plan', 38, 1, 1)
        self.assertEqual(data['base']['gold'], 0)
        apply(data, 'rpc_npc_use_dyeing_plan', 38, 1, 1)
        apply(data, 'rpc_take_off_npc_view', 38, [1])
        self.assertFalse(data['npc_views']['dress_views'][38])
        sync.extend(live.CATALOG).validate(data)

    def test_replay_does_not_rewrite_main_quest(self):
        data = player()
        row = TW.get('task_retrospection', 1)
        item_routing.grant_stacks(data, TW, [row['item_no_num']], bind=1)
        with self.assertRaises(story.Rejected):
            apply(data, story.REVIEW, 1)
        data[chapter.FINISHED] = {row['task_finish'][0]: True}
        apply(data, story.REVIEW, 1)
        self.assertEqual(data['base']['retrospection_chapter_no'], 1)
        self.assertEqual(data[chapter.FINISHED], {15250: True})
        self.assertEqual(count(data, row['item_no_num'][0]), 0)
        with self.assertRaises(story.Rejected):
            apply(data, story.REVIEW, 1)

    def test_mail_task_requires_owned_unexpired_mail_and_consistent_checkpoint(self):
        data = player()
        template = TW.get('npc_emails', 280)
        email = dict(etype=mail.NPC_EMAIL, character_id=mail.owner_key(ENTITY), template_no=280,
                     eid=new_id().hex(), source='npc_task', deleted=0, expire_at=NOW,
                     sender_npc=template['sender_npc'])
        args = (story.MAIL_TASK, mail.NPC_EMAIL, email['eid'])
        with self.assertRaises(story.Rejected):
            apply(data, *args, message=email)
        email['expire_at'] += 1
        apply(data, *args, message=email)
        tid = data[chapter.TASKS][chapter.CURRENT]
        self.assertEqual(data[chapter.TASKS][tid]['No'], template['task_no'])
        self.assertEqual(story.story_view(data, TW)[chapter.TASKS], {})
        with self.assertRaises(story.Rejected):
            apply(data, *args, message=email)
        data[chapter.TASKS][tid]['No'] = 15229
        with self.assertRaises(live.FieldError):
            story.story_view(data, TW)

    def test_contacts_require_the_actual_visible_actor_and_do_not_repeat(self):
        xyz = TW.get('spaces.s5.npc', 616)['position']
        context = old.Observed(5, xyz, NOW, ENTITY, {WIRE: (19006, xyz)})
        local = {}
        self.assertEqual(story._patrol(TW, context, local, 'npc_pause_patrol', [WIRE])[0],
                         'rpc_npc_pause_patrol')
        story._patrol(TW, context, local, 'npc_restart_patrol', [WIRE])
        with self.assertRaises(story.Rejected):
            story._patrol(TW, context, local, 'npc_restart_patrol', [WIRE])
        actor = SimpleNamespace(actor=SimpleNamespace(body=SimpleNamespace(level=88)))
        args = (SimpleNamespace(tw=TW), actor, context, local, 'rpc_bigjianghu_collision_happen', [WIRE])
        story._collision(*args)
        self.assertIn(170, local['collisions'])
        with self.assertRaises(story.Rejected):
            story._collision(*args)

    def test_team_vote_bound_to_exact_membership_and_exchange_to_completed_halves(self):
        first, second = new_id(), new_id()
        team = SimpleNamespace(tid=new_id(), leader=first, profiles={first: {}, second: {}})
        members = {}
        teams = SimpleNamespace(by_member={first: team, second: team}, active=members.get,
                                rules=TW.get('team_data', 1))
        world = SimpleNamespace(teams=teams, tw=TW)
        for pid, no in ((first, 375), (second, 376)):
            state = finished(no)
            props = SimpleNamespace(has_root=lambda k, s=state: k in s,
                                    snapshot_root=lambda k, v, s=state: deepcopy(s[k]))
            body = SimpleNamespace(spaceno=5, level=55, position=witness().xyz)
            members[pid] = SimpleNamespace(b3_story={}, actor=SimpleNamespace(
                body=body, properties=props, entity=SimpleNamespace(wire_id=pid)))
        self.assertEqual(story.exchange_options(world, members[first]), {375: 376})
        story.begin_vote(world, members[first], 377)
        ballot = members[second].b3_story['vote']
        self.assertEqual(ballot.snapshot()['member_ids'], [first, second])
        self.assertIs(story._current(world, members[second], ballot)[0], members[first])
        team.leader = second
        with self.assertRaises(story.Rejected):
            story._current(world, members[second], ballot)


class Game(Realm):
    def open(self):
        super().open()
        self.player.view.epoch = 1
        self.player.b3_story = {}


class Checkpoints(unittest.IsolatedAsyncioTestCase):
    def game(self, state):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        game = Game(Path(tmp.name) / 'story.db', state=state, schema=sync.extend(live.CATALOG))
        self.addCleanup(lambda: game.db.__exit__())
        return game

    async def test_chat_qingyi_private_unlocks_and_repeat_after_reopen(self):
        game = self.game(unlock_state())
        responses = await game.call('rpc_unlock_npc_token', 15)
        self.assertEqual(responses[0][1][0]['errcode'], 0)
        self.assertEqual(responses[-1][1][0]['data']['dialog_idx'], 1754)
        before = game.state()
        invalid = await game.call(story.CHAT, 67, 1756)
        self.assertEqual(invalid[0][1][0]['errcode'], 219083)
        self.assertEqual(game.state(), before)
        sent = await game.call(story.CHAT, 67, 1755)
        self.assertEqual([s[1][0]['data']['dialog_idx'] for s in sent], [1755, 1756, 1759])
        await game.call('qingyi_level_up', 67)
        saved = game.state()
        bag = saved['npc_token_stuffs_data']
        self.assertEqual(sum(v['wrap_count'] for _, v in item_entries(bag) if v['No'] == 3140506), 1)
        self.assertEqual(saved[story.FAVOR]['favors'][67]['qingyi_level'], 2)
        self.assertNotIn('npc_token_bag', game.state(View.OBSERVER))
        self.assertNotIn(sync.LOCAL, game.state(View.OWNER))
        self.assertNotIn('dialog_ts', saved['chat']['npc_chat_info'][67])
        game.relog()
        self.assertEqual(saved, game.state())
        repeat = await game.call('rpc_unlock_npc_token', 15)
        self.assertEqual(repeat[0][1][0]['errcode'], 112562)
        await game.call('qingyi_level_up', 67)
        self.assertEqual(saved, game.state())
        history = await game.call(story.QUERY, 67)
        self.assertEqual(set(history[0][1][0]['data']['dialog_ts']), {1754, 1755, 1756, 1759})

    async def test_invalid_clock_edit_rolls_back_payment_and_reopening_slot_is_free(self):
        data = player()
        cost = TW.get('npc_alarm_clock', 1)['second_cost'][1]
        data['base']['gold'] = cost
        game = self.game(data)
        await game.call(story.ALARM_ADD, {})
        before = game.state()
        await game.call(story.ALARM_ADD, {'is_repeat': 1})
        self.assertEqual(game.state(), before)
        await game.call(story.ALARM_ADD, {})
        self.assertEqual(game.state()['base']['gold'], 0)
        clock = dict(is_repeat=1, auto_delete=0, time=NOW, dates=[0, 1], content='练剑')
        await game.call(story.ALARM_UPDATE, 1, clock)
        game.relog()
        self.assertEqual(game.state()[story.ALARM]['alarm_clock_info']['custom_alarm_clocks'][1], clock)
        await game.call(story.ALARM_UPDATE, 1, {})
        await game.call(story.ALARM_ADD, {})
        self.assertEqual(len(game.state()[story.ALARM]['alarm_clock_info']['custom_alarm_clocks']), 2)

    async def test_untrusted_inputs_cannot_pay_grant_or_advance(self):
        game = self.game(unlock_state())
        before = game.state()
        self.assertEqual(story.sneak_status(TW, game.player), 0)
        self.assertFalse(any(row.get('sneak_id') for row in TW.rows['tasks'].values()))
        for name, args in [('rpc_unlock_npc_token', ({},)), (story.TIANJI, (375,)),
                           (story.ALARM_NPCS, ([28012],)), (story.TRICK, (455,)),
                           ('rpc_xiayi_select_clue', (2, new_id().hex())),
                           ('rpc_qiyu_miehuo_game_start', ()), (story.REVIEW, (1,)),
                           ('rpc_chat_send_dialog_to_npc', (67, 1755)),
                           (story.READ, (new_id().hex(),)), ('rpc_storyline_event', ({},)),
                           ('rpc_dress_npc_view', (38, [1])), (story.RECYCLE, (3, {}))]:
            with self.subTest(name=name):
                await game.call(name, *args)
                self.assertEqual(game.state(), before)

    async def test_inventory_failure_rolls_back_qingyi_and_gallery(self):
        data = unlock_state()
        apply(data, 'rpc_unlock_npc_token', 15)
        game = self.game(data)
        before = game.state()
        with patch.object(item_routing, 'grant_stacks', side_effect=live.FieldError(
                ('normal_stuffs_data',), 'bag_full')):
            result = await game.call('qingyi_level_up', 67)
        self.assertNotEqual(result[0][1][0]['errcode'], 0)
        self.assertEqual(game.state(), before)
        await game.call('qingyi_level_up', 67)
        bag = game.state()['npc_token_stuffs_data']
        self.assertEqual(sum(v['wrap_count'] for _, v in item_entries(bag) if v['No'] == 3140506), 1)

    async def test_tianji_exactly_once_after_real_final_task(self):
        state = finished(375)
        game = self.game(state)
        result = await game.call(story.TIANJI, 375)
        self.assertEqual(result[0][1][0]['event'], 4)
        self.assertEqual(result[0][1][0]['errcode'], 1)
        game.relog()
        duplicate = await game.call(story.TIANJI, 375)
        self.assertEqual(duplicate[0][1][0]['errcode'], 4)
        self.assertEqual(game.state()['base']['tianji_point'], TW.get('adventure_idx', 375)['record_count'])
