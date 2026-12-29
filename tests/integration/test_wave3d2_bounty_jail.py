"""TW 63.1.1.79, server-only draft. Disposable real TCP peers and SQLite."""
import time

from hjyy.services import assassination as hunt, b2_xingdang_jail as jobs
from hjyy.services import equipment, p11_spar, xingshang_yabiao as escort
from tests.integration import test_wave3b_pvp, test_wave3d1_roles
from tests.integration.lv129_support import Loopback


class Encounters(Loopback):
    swing = test_wave3b_pvp.Battles.swing
    team = test_wave3d1_roles.Roles.team

    async def bounty(self, peer, name, *args, ok=1):
        result, = await self.rpc(peer, 'assassination_' + name, *args, back='assassination_do_event')
        self.assertEqual(result['errcode'], ok, result)
        return result['data']

    async def test_white_only_real_battle_npc_then_relogin_and_hand_in_once(self):
        level = 1
        row = self.tw.get('assassination', level)
        client, role = await self.new_peer(0, level=row['level_req'])
        token = row['shengsi_type']
        await self.grant(role, token, 2)
        listing = await self.bounty(client, 'get_tasks_by_page', [level], 0, 1)
        card = listing['tasks'][0]['task']
        tid = card['ID']
        await self.bounty(client, 'pickup_task', level, tid, 0)
        await self.bounty(client, 'finish_task', level, tid, ok=hunt.ERR_STATE)
        self.assertEqual(self.item_count(role, token), 2)
        (scene, no), = self.tw.get('tasks', card['No'])['kill_battle_npc_list']
        await self.arrive(client, role, scene)
        actor, = hunt.candidates(self.world, role, scene).values()
        self.assertEqual((actor.entity.kind, actor.template), ('BattleNpc', no))
        await self.swing(client, role, actor)
        self.assertTrue(self.snapshot(role)['assassination']['pool'][tid.decode()]['secure'])
        await self.restart()
        client, role = await self.resume(0)
        await self.bounty(client, 'finish_task', level, tid)
        await self.bounty(client, 'finish_task', level, tid, ok=hunt.ERR_NO_TASK)
        self.assertEqual(self.item_count(role, token), 1)
        self.assertEqual(self.item_count(role, 506013), 2)
        self.assertFalse(self.snapshot(role)['assassination']['current_task'])

    async def arm(self, role):
        def wear(state):
            item = equipment.grant(state, self.tw, 1011249)
            equipment.move(state, self.tw, item, remove=False)
        await self.edit(role, wear)

    async def create_order(self):
        roles = [await self.new_peer(i, level=level) for i, level in enumerate((60, 129, 1))]
        scene = self.tw.get('guild_declare_war', 1)['war_map'][0]
        pos = next(r['position'] for r in self.tw.rows[f'spaces.s{scene}.navipoint'].values()
                   if r.get('position') and not p11_spar.locate(self.tw, scene, r['position']).safe)
        for peer, role in roles:
            await self.arrive(peer, role, scene, pos)
        (client, issuer), (other, hunter), (_, victim) = roles
        row = self.tw.get('assassination_pvp', 1)
        self.price = row['least_award']
        await self.edit(issuer, lambda d: d['base'].update(silver=self.price))
        await self.edit(hunter, lambda d: d['base'].update(silver=0))
        await self.grant(hunter, row['shengsi_type'])
        self.victim = victim.actor.entity.wire_id
        order = dict(task_lv=20, target_id=self.victim, award=self.price)
        await self.bounty(client, 'publish_task', order, ok=hunt.ERR_NOT_ENEMY)
        self.assertEqual(self.base(issuer)['silver'], self.price)
        await self.rpc(client, 'friend_add_enemy', self.victim, self.config.server_id, back='friend_do_event')
        data = await self.bounty(client, 'publish_task', order)
        self.assertEqual(self.base(issuer)['silver'], 0)
        await self.bounty(client, 'publish_task', order, ok=hunt.ERR_HAS_TASK)
        self.tid = data['task_id']
        listed = await self.bounty(other, 'get_tasks_by_page', [-1], 0, 1)
        self.assertEqual(listed['tasks'][0]['task']['ID'], self.tid)
        return roles

    async def test_red_escrow_real_cues_pay_hunter_once(self):
        (_, issuer), (client, hunter), (_, target) = await self.create_order()
        await self.bounty(client, 'pickup_task', 20, self.tid, 0)
        data = await self.bounty(client, 'get_target_state')
        self.assertEqual(data['space_no'], target.actor.body.spaceno)
        self.assertEqual(len(data['pos']), 3)
        await self.bounty(client, 'enter_pvp', issuer.actor.entity.wire_id, ok=hunt.ERR_TARGET_WRONG)
        await self.approach(client, hunter, target.actor)
        await self.bounty(client, 'enter_pvp', self.victim)
        track = self.snapshot(target)['assassination']['target_data']
        self.assertEqual(track['pid'], hunter.actor.entity.wire_id)
        self.assertEqual(track['time_kill'], hunt._seconds(self.tw.get('assassination_pvp', 1)['time_kill']))
        await client.call('assassination_target_out_pvp_circle')
        initial_hp = self.snapshot(target)['attr']['HP']
        await self.arm(hunter)
        for _ in range(initial_hp):
            await self.swing(client, hunter, target)
            if target.combat.dead:
                break
        self.assertTrue(target.combat.dead, (initial_hp, self.snapshot(target)['attr']['HP'], self.server.gaps.counts))
        self.assertEqual([self.base(p)['silver'] for p in (issuer, hunter)], [0, self.price])
        self.assertFalse(self.snapshot(issuer)['assassination']['published'])
        await self.restart()
        for index, balance in enumerate((0, self.price)):
            _, actor = await self.resume(index)
            self.assertEqual(self.base(actor)['silver'], balance)

    async def test_unclaimed_timeout_and_retry_restart(self):
        (client, issuer), (_, hunter), _ = await self.create_order()
        order = self.world.bounties[self.tid.decode()]
        for _ in range(2):
            await hunt.expire(self.world, order.deadline)
        await self.bounty(client, 'return_task', 20, self.tid, ok=hunt.ERR_NO_TASK)
        self.assertEqual([self.base(p)['silver'] for p in (issuer, hunter)], [self.price, 0])
        await self.restart()
        _, issuer = await self.resume(0)
        self.assertEqual(self.base(issuer)['silver'], self.price)

    async def test_bowl_visible_local_owner_and_atomic_donation(self):
        worker, owner = await self.new_peer(0)
        donor, sender = await self.new_peer(1)
        for client, role in ((worker, owner), (donor, sender)):
            await self.arrive(client, role, 7)
        cfg = self.tw.get('online_begging_config', 1)
        amount = cfg['shishe_coin']
        await self.edit(owner, lambda d: d['base'].update(gold=0))
        await self.edit(sender, lambda d: d['base'].update(gold=amount*2))
        key = await self.grant(owner, jobs.BOWL)
        await self.edit(owner, lambda d: d['normal_stuffs_data'][key].update(stuff_add_ts=int(time.time())))
        code, data = await self.rpc(worker, 'rpc_online_work_use_stuff', key, back='rpc_online_work_enter_beg')
        self.assertEqual(code, 0)
        bowl = data['interactive_com_bowl_id']
        actor, = jobs.bowl_candidates(self.world, sender, owner.actor.body.spaceno).values()
        await donor.wait_for(lambda: actor.guid in donor.scene_objects, desc='visible bowl')
        self.assertEqual(actor.entity.wire_id, bowl)
        self.assertEqual(donor.scene_objects[actor.guid][2]['online_work_avatar_id'], owner.actor.entity.wire_id)
        other_spot = self.tw.get('spaces.s5.npc', 245)['position']
        await self.arrive(donor, sender, 5, other_spot)
        code, _ = await self.rpc(donor, 'rpc_online_work_shishe', bowl, amount, '',
                                 back='rpc_online_work_shishe_over')
        self.assertEqual(code, 122209)
        self.assertEqual(self.base(sender)['gold'], amount*2)
        await self.arrive(donor, sender, owner.actor.body.spaceno, owner.actor.body.position)
        await donor.wait_for(lambda: actor.guid in donor.scene_objects, desc='bowl after moving back')
        for expected in (0, 122206):
            code, _ = await self.rpc(donor, 'rpc_online_work_shishe', bowl, amount, '',
                                     back='rpc_online_work_shishe_over')
            self.assertEqual(code, expected)
        await donor.wait_for(lambda: self.base(owner)['gold'] == amount, desc='parcel paid')
        self.assertEqual(self.base(sender)['gold'], amount)
        await worker.call('rpc_online_work_leave_beg')
        await donor.wait_for(lambda: actor.guid not in donor.scene_objects, desc='bowl retired')

    async def test_normal_trade_uses_issued_task_and_sales_for_settlement(self):
        await self.normal_trade()

    async def normal_trade(self):
        peer, role = await self.new_peer(0, level=60)
        await self.found_guild([role], funds=0)
        skill = self.tw.get('identity_craft_skill_data', 30101)
        result, = await self.rpc(peer, 'identity_confirm_identity', skill['job_id'], back='identity_do_event')
        self.assertEqual(result['errcode'], 1)
        cfg = self.tw.get('xingshang_config', 1)

        async def call(name, *args, ok=1):
            answer, = await self.rpc(peer, name, *args, back='xingshang_do_event')
            self.assertEqual(answer['errcode'], ok, (name, answer))
            return answer['data']

        await call('paoshang_guild_money_exchange')
        self.assertEqual(self.base(role)['baochao'], cfg['guild_money_exchange_quota'])
        tid = self.snapshot(role)[jobs.LOCAL]['market_task']
        self.assertEqual(self.snapshot(role)['tasks_data'][tid]['No'], cfg['link_paoshang_task'])
        await call('paoshang_guild_money_exchange', ok=34)
        await call('paoshang_baochao_exchange', ok=2)
        for start, end, goods in ((13, 12, range(409021, 409025)), (12, 3, range(409033, 409037)),
                                  (3, 9, range(409057, 409061))):
            for npc in (start, end):
                scene, pos = escort.stop(self.tw, npc)
                if role.actor.body.spaceno != scene:
                    await self.arrive(peer, role, scene, pos)
                else:
                    await self.move_to(role, pos)
                prices = await call('xingshang_get_npc_inventory', npc, 0)
                for no in goods:
                    count = escort.stack_limit(self.tw, no)
                    if npc == start:
                        price = prices['buy_price'][no]
                        await call('xingshang_buy_goods', npc, no, count, price, 0, 0)
                    else:
                        price = prices['sell_price'][no]
                        await call('xingshang_sell_goods', npc, {str(no): count}, price, 0, 0)
        self.assertEqual(self.base(role)['baochao'], cfg['money_most'])
        before = self.base(role)
        await call('paoshang_baochao_exchange')
        self.assertNotIn(tid, self.snapshot(role)['tasks_data'])
        self.assertEqual(self.base(role)['baochao'], 0)
        await call('paoshang_baochao_exchange', ok=28)
        self.assertEqual(self.item_count(role, 506013), 2)
        return role, before

    async def jail_setup(self):
        self.cfg = self.tw.get('jieyu_data', 1)
        self.roles = [await self.new_peer(i, level=129) for i in range(3)]
        self.peers, self.players = zip(*self.roles)
        self.leader, self.role = self.roles[0]
        await self.arm(self.role)
        await self.team(self.roles)
        await self.edit(self.role, lambda d: d['base'].update(gold=self.cfg['real_money']))
        self.captive, self.prisoner = await self.new_peer(3, level=60)
        uid = self.prisoner.actor.entity.wire_id
        # Drive the server's crime event entry, never set evil or sentence fields.
        async with self.prisoner.lock:
            for index in range(3):
                await jobs.crime_locked(self.world, self.prisoner, safe_area=False, victim='player',
                                        captured=False, operation=str(index))
        await self.captive.call('jail_caught_into_prison')
        await self.acknowledge_transfer([self.captive], [self.prisoner])
        self.assertEqual(self.prisoner.actor.body.spaceno, self.tw.get('jail_data', 1)['scene'])
        self.assertTrue(self.snapshot(self.prisoner)['jail']['is_in_jail'])
        result, = await self.rpc(self.leader, 'jieyu_start_jieyu', uid, back='rpc_jieyu_event')
        self.assertEqual(result['errcode'], 0, result)
        self.assertEqual(self.base(self.role)['gold'], 0)
        await self.acknowledge_transfer(self.peers, self.players)
        self.run_state, = self.world.rescue_runs.values()
        self.assertEqual(self.run_state.phase, 0)
        self.assertTrue(all(p.space_id == self.run_state.space for p in self.players))

    async def rescue_rpc(self, name, *args, ok=0):
        self.leader.take('rpc_jieyu_event')
        event, = await self.rpc(self.leader, 'jieyu_' + name, *args, back='rpc_jieyu_event')
        self.assertEqual(event['errcode'], ok, event)
        return event['data']

    async def test_rescue_timeout_and_restart_refund(self):
        await self.jail_setup()
        run = self.run_state
        await self.rescue_rpc('start_collect', self.cfg['key_random'][0], ok=18)
        for _ in range(2):
            await jobs.tick(self.world, run.start + self.cfg['pvp_battle_time'])
        self.assertFalse(self.world.rescue_runs)
        self.assertTrue(self.snapshot(self.prisoner)['jail']['is_in_jail'])
        self.assertEqual(self.base(self.role)['gold'], self.cfg['real_money'])
        await self.restart()
        _, role = await self.resume(0)
        self.assertEqual(self.base(role)['gold'], self.cfg['real_money'])
        self.assertFalse(self.snapshot(role)['jieyu']['in_jieyu'])

    async def test_rescue_waves_boss_key_and_both_exit_traps(self):
        await self.jail_setup()
        run = self.run_state
        phases = set()
        while run.waves:
            target = next(iter(run.waves[0].values()))
            before = target.body.attrs['HP']
            await self.swing(self.leader, self.role, target)
            self.assertLess(target.body.attrs['HP'], before)
            phases.add(run.phase)
        self.assertEqual(phases, {0, 1, 2})
        self.assertEqual((await self.rescue_rpc('get_temp_state'))['state'], 2)
        await self.approach(self.leader, self.role, run.key)
        key = run.key.entity.wire_id
        await self.rescue_rpc('start_collect', run.key.placement, ok=18)
        await self.rescue_rpc('start_collect', key)
        self.assertFalse(self.snapshot(self.role)['jieyu']['jieyu_has_key'])
        await jobs.tick(self.world, run.ready)
        self.assertEqual(run.phase, 3)
        self.assertEqual(self.snapshot(self.role)['jieyu']['jieyu_has_key'], True)
        self.assertEqual((await self.rescue_rpc('get_temp_state'))['key_player_id'], self.role.actor.entity.wire_id)
        for expected, point in enumerate(self.cfg['road_point_no'], 4):
            await self.move_to(self.role, self.tw.get('spaces.s4900.trap', point)['position'])
            await jobs.tick(self.world, run.ready)
            self.assertEqual(run.phase, expected)
        self.assertFalse(self.snapshot(self.prisoner)['jail']['is_in_jail'])
        await self.acknowledge_transfer([self.captive], [self.prisoner])
        self.assertEqual(self.prisoner.actor.body.spaceno, self.tw.get('jail_data', 1)['out_map'])
        self.assertEqual(self.base(self.role)['gold'], 0)
        await self.acknowledge_transfer(self.peers, self.players)
        self.assertFalse(any(self.snapshot(p)['jieyu']['in_jieyu'] for p in self.players))

    async def test_withdraw_or_lose_target_during_tracking_never_pays_twice(self):
        (client, issuer), (other, hunter), (victim, target) = await self.create_order()
        await self.bounty(other, 'pickup_task', 20, self.tid, 0)
        await self.bounty(other, 'finish_task', 20, self.tid, ok=hunt.ERR_STATE)
        await self.bounty(client, 'return_task', 20, self.tid)
        self.assertEqual(self.base(issuer)['silver'], self.price)
        self.assertFalse(self.snapshot(hunter)['assassination']['current_task'])
        data = await self.bounty(client, 'publish_task', dict(task_lv=20, target_id=self.victim, award=self.price))
        await self.bounty(other, 'pickup_task', 20, data['task_id'], 0)
        await victim.close()
        self.open_peers.remove(victim)
        await other.wait_for(lambda: target.actor.guid not in self.world.players)
        await jobs.tick(self.world, time.time())
        self.assertFalse(self.snapshot(issuer)['assassination']['published'])
        self.assertFalse(self.snapshot(hunter)['assassination']['current_task'])
        self.assertEqual([self.base(p)['silver'] for p in (issuer, hunter)], [self.price, 0])

    async def test_restart_with_claimed_escrow_releases_silver_and_token(self):
        (_, issuer), (other, hunter), _ = await self.create_order()
        await self.bounty(other, 'pickup_task', 20, self.tid, 0)
        self.assertEqual(self.base(issuer)['silver'], 0)
        for _ in range(2):
            await self.restart()
            _, issuer = await self.resume(0)
            _, hunter = await self.resume(1)
            self.assertEqual([self.base(p)['silver'] for p in (issuer, hunter)], [self.price, 0])
            self.assertFalse(self.snapshot(issuer)['assassination']['published'])
            self.assertFalse(self.snapshot(hunter)['assassination']['current_task'])
            self.assertEqual(self.item_count(hunter, self.tw.get('assassination_pvp', 1)['shengsi_type']), 1)

    async def test_interrupted_rescue_refunds_and_expired_sentence_releases(self):
        await self.jail_setup()
        await self.peers[1].close()
        self.open_peers.remove(self.peers[1])
        await self.leader.wait_for(lambda: self.players[1].actor.guid not in self.world.players)
        await jobs.tick(self.world, time.time())
        self.assertFalse(self.world.rescue_runs)
        self.assertEqual(self.base(self.role)['gold'], self.cfg['real_money'])
        j = self.snapshot(self.prisoner)['jail']
        async with self.prisoner.lock:
            await jobs.tick_locked(self.world, self.prisoner, j['jail_start_time'] + j['jail_exist_time'])
        await self.acknowledge_transfer([self.captive], [self.prisoner])
        self.assertFalse(self.snapshot(self.prisoner)['jail']['is_in_jail'])
        self.assertEqual(self.prisoner.actor.body.spaceno, self.tw.get('jail_data', 1)['out_map'])
