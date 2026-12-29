"""缥缈录 sweep, trap stepping and combat wear (server-only draft).

The sweep and wear cases run on the real World of test_p5_combat: production
schema, restore and character commit, with every reply encoded by the real Avatar
entity. Only the clock, the damage number and the wear roll are supplied.
"""
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hjyy.services import battle_hits, equip_repair, equipment, mail, piaomiaolu, world_traps
from hjyy.services.battle_math import Hit
from hjyy.services.task_items import NORMAL_BAG
from hjyy.services.tw_data import TwData
from hjyy.storage import emails
from tests.unit import test_p5_combat as combat

TW = TwData.load()
SWORD, ARMOR = 101101, 100155
SWEEP = 'piaomiaolu_sao_dang'
SWEPT = ('piaomiaolu_do_event', {'event': 8, 'errcode': 1, 'data': {}})
PROMPT, LEAVE = 'rpc_trigger_interactive_trap', 'rpc_leave_interactive_trap'
FAR = (0.0, 0.0, 0.0)


class Sweep(combat.Arena):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = time.time()
        self.world.piaomiaolu.clock = lambda: self.now

    async def player(self, name='掃', *, level=100, beaten=True):
        player = await self.login(name, level=level)
        player.session.reply.side_effect = player.session.entity.rpc      # must be encodable
        if beaten:
            await self.edit(player, lambda state: state['piaomiaolu'].update(
                boss_idx=5, max_ins_avail=405))
        return player

    async def sweep(self, player):
        start = player.session.reply.await_count
        await piaomiaolu.request(player.session, SWEEP, ())
        return [call.args for call in player.session.reply.await_args_list[start:]]

    async def rewarded_sweep(self, player, paid):
        before_base = self.state(player)['base']
        before_items = self.items(player)
        replies = await self.sweep(player)
        self.assertEqual([name for name, _ in replies],
                         ['rpc_reward_recieve', 'piaomiaolu_do_event'])
        reward = replies[0][1]['reward']
        self.assertEqual([*reward], ['tokens', 'stuffs', 'special_stuffs', *(
            ['exp'] if 'exp' in reward else [])])
        self.assertEqual(reward['tokens'],
                         [[2, paid['silver'][0]], [3, paid['gold'][0]]])
        after_items = self.items(player)
        expected_stuffs = [
            [number, after_items.get(number, 0) - before_items.get(number, 0)]
            for number in sorted(set(before_items) | set(after_items))
            if after_items.get(number, 0) > before_items.get(number, 0)]
        self.assertEqual(reward['stuffs'], expected_stuffs)
        self.assertEqual(reward['special_stuffs'], [])
        after_base = self.state(player)['base']
        exp_delta = after_base.get('exp', 0) - before_base.get('exp', 0)
        if exp_delta > 0:
            self.assertEqual(reward.get('exp'), exp_delta)
        else:
            self.assertNotIn('exp', reward)
        self.assertEqual(replies[1], SWEPT)
        return replies

    def refusal(self):
        args = self.app.gaps.record.call_args.args
        self.assertEqual(args[:2], ('piaomiaolu', SWEEP))
        return args[2]

    async def mails(self, player):
        return await self.app.db.chat(emails.list_emails, mail.owner_key(player.session.char.id),
                                      mail.SYS_EMAIL, int(time.time()))

    async def test_pays_the_table_award_five_times_a_week(self):
        player = await self.player()
        paid = TW.get('rewards', TW.get('piaomiaolu_config', 15)['saodang_reward'])
        for used in range(1, 6):
            before, held = self.state(player)['base'], self.items(player).get(310001, 0)
            await self.rewarded_sweep(player, paid)
            base = self.state(player)['base']
            for money in ('gold', 'silver'):
                self.assertEqual(base.get(money, 0) - before.get(money, 0), paid[money][0])
            self.assertEqual(self.items(player)[310001] - held, 3)
            root = self.state(player)['piaomiaolu']
            self.assertEqual(sorted(root['ins_finish_today']), list(range(1, used + 1)))
        self.assertTrue(root['all_boss_finished'])
        self.assertGreaterEqual(self.state(player)['day_play']['play_times'].get(15, 0), 1)

        before = self.state(player)
        self.assertEqual(await self.sweep(player), [])
        self.assertEqual(self.refusal(), f'sweep_refused_{piaomiaolu.ERR_SHAO_DANG_TIMES}')
        self.assertEqual(self.state(player), before)

        self.now += 7 * 86400
        await self.rewarded_sweep(player, paid)
        self.assertEqual(list(self.state(player)['piaomiaolu']['ins_finish_today']), [1])

    async def test_refusals_stay_silent_and_change_nothing(self):
        cases = (('低', dict(level=60), piaomiaolu.ERR_SHAO_DANG_LEVEL),
                 ('高', dict(level=109), piaomiaolu.ERR_SHAO_DANG_LEVEL),
                 ('生', dict(beaten=False), piaomiaolu.ERR_NOT_FINISH_ALL))
        for name, options, code in cases:
            player = await self.player(name, **options)
            before = self.state(player)
            self.assertEqual(await self.sweep(player), [], name)
            self.assertEqual(self.refusal(), f'sweep_refused_{code}', name)
            self.assertEqual(self.state(player), before, name)
        busy = await self.player('忙')
        await piaomiaolu.request(busy.session, 'piaomiaolu_add_ins', (100,))
        self.assertEqual(self.state(busy)['piaomiaolu']['task_ins'], 100)
        self.assertEqual(await self.sweep(busy), [])
        self.assertEqual(self.refusal(), f'sweep_refused_{piaomiaolu.ERR_INS_IS_DURING}')

    async def test_a_full_bag_mails_archived_rewards_but_never_defers_draft_exp(self):
        player = await self.player()

        def stuff(state):
            bag = state[NORMAL_BAG]
            for index in range(1, bag['capacity'] + 1):
                bag[f'{index:024x}'] = dict(No=201043, wrap_count=1, index=index)

        await self.edit(player, stuff)
        # Clear runtime reward/fast-use notices queued by the synthetic bag-fill setup.
        player.pending_fast_use.clear()
        player.pending_reward_toasts.clear()
        player.pending_got_new.clear()
        before = self.state(player)['base']
        sent = await self.sweep(player)
        self.assertEqual([args[0] for args in sent],
                         ['rpc_reward_recieve', 'rpc_email_receive_email', 'rpc_email_unread_num_changed',
                          'piaomiaolu_do_event'])
        self.assertEqual(sent[-1], SWEPT)
        row, = await self.mails(player)
        self.assertIn('310001', row['reward_json'])
        self.assertFalse(mail.normalize_stored_reward(row).get('exp'))
        after = self.state(player)
        self.assertGreater(after['base']['exp'], before['exp'])
        self.assertEqual(sent[0][1]['reward']['exp'], after['base']['exp'] - before['exp'])
        self.assertEqual(after['base'].get('gold', 0), before.get('gold', 0))
        self.assertEqual(list(after['piaomiaolu']['ins_finish_today']), [1])

    async def test_get_ins_backfills_the_sweep_button_flag(self):
        player = await self.player()
        self.assertFalse(self.state(player)['piaomiaolu'].get('all_boss_finished'))
        await piaomiaolu.request(player.session, 'piaomiaolu_get_ins', ())
        self.assertTrue(self.state(player)['piaomiaolu']['all_boss_finished'])


class Wear(combat.Arena):
    async def fighter(self, *numbers):
        player = await self.login('磨', level=20)
        await self.visit(player)

        def outfit(state):
            state[equipment.WORN].clear()
            for number in numbers:
                equipment.move(state, TW, equipment.grant(state, TW, number), remove=False)

        await self.edit(player, outfit)
        return player

    def durability(self, player):
        return {item['No']: item['durability']
                for item in self.state(player)[equipment.WORN].values()}

    def always_wears(self):
        return patch.object(equip_repair, 'random', SimpleNamespace(random=lambda: 0.0))

    async def struck(self, player, damage):
        mob = await self.spawn(combat.WOLF)
        with patch.object(battle_hits, 'calculate', return_value=Hit(damage, False, False, False)):
            async with player.lock:
                await battle_hits.monster_strike(self.world, player, mob, time.time())

    async def test_each_landed_hit_and_each_blow_taken_wear_worn_equipment(self):
        player = await self.fighter(SWORD, ARMOR)
        start = self.durability(player)
        step = TW.get('equip_repair', 1)['durability_decrease_num']
        with self.always_wears():
            await self.kill(player, await self.spawn(combat.WOLF), damage=1)    # not defeated
            self.assertEqual(self.durability(player), {n: v - step for n, v in start.items()})
            await self.kill(player, await self.spawn(combat.SOLDIER))           # defeated
            self.assertEqual(self.durability(player), {n: v - 2 * step for n, v in start.items()})
            await self.struck(player, 1)
            self.assertEqual(self.durability(player), {n: v - 3 * step for n, v in start.items()})
            await self.struck(player, 10 ** 9)                                  # killed
        self.assertTrue(player.combat.dead)
        self.assertEqual(self.durability(player), {n: v - 4 * step for n, v in start.items()})

    async def test_nothing_worn_adds_no_wear_call(self):
        player = await self.fighter()
        with patch.object(equip_repair, 'apply_combat_wear', Mock()) as wear:
            await self.kill(player, await self.spawn(combat.WOLF), damage=1)
            await self.struck(player, 1)
        wear.assert_not_called()


class Traps(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sent = []

        async def reply(name, *args):
            self.sent.append(name)

        self.row = TW.get('spaces.s2040.trap', 5)          # TRIGGER, is_loaded 0
        self.body = SimpleNamespace(spaceno=2040, position=self.row['position'])
        self.player = SimpleNamespace(
            session=SimpleNamespace(state='IN_GAME', reply=reply), pending=False,
            view=SimpleNamespace(epoch=1), combat=SimpleNamespace(dead=False),
            actor=SimpleNamespace(body=self.body))
        self.world = SimpleNamespace(tw=TW, dungeons=None)

    async def step(self, armed=(5,)):
        start = len(self.sent)
        targets = await world_traps.step_traps_locked(self.world, self.player, armed=armed)
        return targets, self.sent[start:]

    async def test_prompts_on_entry_and_withdraws_on_exit(self):
        self.assertEqual(await self.step(armed=()), ((), []))        # not loaded by default
        self.assertEqual(await self.step(), ((), [PROMPT]))
        self.assertEqual(await self.step(), ((), []))                # still inside
        self.body.position = FAR
        self.assertEqual(await self.step(), ((), [LEAVE]))
        self.assertEqual(await self.step(), ((), []))
        self.body.position = self.row['position']
        self.assertEqual(await self.step(), ((), [PROMPT]))

    async def test_a_new_view_forgets_the_old_prompts(self):
        await self.step()
        self.player.view.epoch = 2
        self.assertEqual(await self.step(), ((), [PROMPT]))
        self.assertEqual(len(world_traps.memory_for(self.player.session).prompts), 1)

    async def test_teleport_is_returned_once_per_entry(self):
        row = TW.get('spaces.s2050.trap', 6)
        self.body.spaceno, self.body.position = 2050, row['position']
        target = (2050, tuple(float(v) for v in row['chuansong_zuobiao']))
        self.assertEqual(await self.step(armed=()), ((target,), []))
        self.assertEqual(await self.step(armed=()), ((), []))
        self.body.position = FAR
        await self.step(armed=())
        self.body.position = row['position']
        self.assertEqual((await self.step(armed=()))[0], (target,))

    async def test_dead_or_transferring_players_do_not_step(self):
        for owner, name in ((self.player.combat, 'dead'), (self.player, 'pending')):
            setattr(owner, name, True)
            self.assertEqual(await self.step(), ((), []))
            setattr(owner, name, False)
        self.assertEqual(await self.step(), ((), [PROMPT]))


if __name__ == '__main__':
    unittest.main()
