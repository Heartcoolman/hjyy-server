"""TW pre-cast selection and timed MagicField reports on isolated characters."""
from types import SimpleNamespace

from hjyy.services import battle_effects, battle_fields, battle_hits, dungeon_cues
from hjyy.services.tables import TableError
from tests.unit import test_p12_combat_dungeon as fixture
from tests.unit import test_school_skills_p1a as school


setUpModule = fixture.setUpModule


class ChannelFields(fixture.Case):
    async def encounter(self, profession=3):
        self.caster, self.ally, self.nearby = players = await self.roster(3, capacity=10, school=profession)
        inst = self.instance(players, 2126)
        self.mob = self.boss(inst, -1)
        self.tw = self.world.tw
        self.start = self.world.now
        for player in players:
            player.actor.body.position = self.mob.body.position
            for actor in (self.mob, *(other.actor for other in players if other is not player)):
                player.view.members[actor.guid] = SimpleNamespace(actor=actor)
        self.state = self.caster.combat

    async def start_skill(self, number, actor, tid=1):
        target = actor.entity.wire_id if actor else b''
        async with self.caster.lock:
            return await self.state.begin(self.world, self.caster, school._cast_args(number, tid, target),
                                          self.world.now)

    def packet(self, number, index):
        cast = self.state.cast
        return [b'', number, 1, b'', b'', b'', b'', b'', cast.target, b'',
                b'create_%d' % index, cast.yaw, list(self.caster.actor.body.position), cast.row['id'], b'']

    def create(self, data, offset):
        self.world.now = self.start + offset
        return battle_fields.create(self.world, self.caster, data, self.world.now)

    async def test_replaced_attack_reports_the_opening_skill_once_for_all_three_hits(self):
        await self.encounter()
        player = self.caster
        # The normal support cast turns on 3003, changing the next attack.
        self.assertIsNone(await self.start_skill(324, player.actor))
        self.world.now += 1.3
        self.assertIsNone(self.state.end(player, [324, 0, 2], self.world.now))
        self.assertIsNone(self.state.start_cd([324], self.world.now))
        main, opener, _, second, _, third = self.tw.get('buffs', '3003_1')['skill_replace']
        self.assertEqual(await self.start_skill(third, self.mob, 3), 'unavailable_skill')
        model = self.tw.get('school_show', 3)['model_id_2'][0]
        for tid, number in enumerate((opener, second, third), 3):
            self.assertIsNone(await self.start_skill(number, self.mob, tid))
            cast = self.state.cast
            self.assertEqual((cast.main, cast.row['id']), (main, number))
            self.assertEqual(self.state.pending_cd, main)
            self.assertNotIn(main, self.state.deadlines)
            clip = dungeon_cues.timeline(cast.row['skill_id'], model)
            self.world.now += clip['min_duration']
        end = self.world.now
        self.assertEqual(self.state.start_cd([second], end), 'unmatched_cooldown')
        self.assertEqual(self.state.end(player, [second, 0, 6], end), 'unmatched_skill_end')
        self.assertIsNone(self.state.end(player, [opener, 0, 6], end))
        self.assertIsNone(self.state.start_cd([opener], end))
        self.assertIsNone(self.state.start_cd([opener], end + .1))
        self.assertEqual(self.state.deadlines[main], end + self.tw.get('skill', f'{main}_1')['cd'])
        self.assertNotIn(opener, self.state.deadlines)
        self.assertEqual(await self.start_skill(opener, self.mob, 6), 'cooldown')

    async def test_self_heal_is_one_paid_cast_with_ten_authoritative_buff_hits(self):
        await self.encounter()
        player = self.caster
        await self.edit(player, lambda state: state['attr'].update(HP=1))
        mp = fixture.root(player, 'attr')['MP']
        self.assertEqual(await self.start_skill(310, player.actor), 'cast_target_not_visible')
        self.assertEqual(await self.start_skill(326, None), 'unavailable_skill')
        self.assertEqual(await self.start_skill(326, self.mob), 'cast_target_party')
        self.assertIsNone(await self.start_skill(326, player.actor))
        self.assertEqual(self.state.cast.main, 310)
        self.assertEqual(mp - fixture.root(player, 'attr')['MP'], self.tw.get('skill_dmg', '310_1')['MP'])
        model = self.tw.get('school_show', 3)['model_id_2'][0]
        clip = dungeon_cues.timeline(326, model)
        (at, kind, key), = clip['events']
        self.assertEqual((kind, key), (dungeon_cues.HIT, '32601'))
        eid = fixture.pid(player)
        data = [326, int(key), list(player.actor.body.position), player.actor.body.yaw, [[eid]], eid]
        async with player.lock:
            impact = self.start + at
            self.assertIsNone(await battle_hits.report(self.world, player, (2, data, {}), impact))
            self.assertEqual(await battle_hits.report(self.world, player, (2, data, {}), impact),
                             'invalid_hit_point')
            self.assertIn(540212, self.state.effects)
            effect = self.state.effects[3019]
            end = self.start + clip['end']
            self.assertIsNone(self.state.end(player, [326, 0, 2], end))
            self.assertIsNone(self.state.start_cd([326], end))
            self.assertEqual(self.state.deadlines[310], end + self.tw.get('skill', '310_1')['cd'])
            for idx, elapsed in enumerate(effect.row['hit_start_times'], 1):
                await battle_hits.tick_buff_hits(self.world, player, impact + elapsed)
                self.assertEqual(self.state.buff_hit_progress[3019, impact], idx)
        self.assertGreater(fixture.root(player, 'attr')['HP'], 1)
        self.world.now = end + effect.row['hit_start_times'][-1]
        self.assertEqual(await self.start_skill(326, player.actor, tid=3), 'cooldown')

    async def play_channel(self, number, actor):
        self.assertIsNone(await self.start_skill(number, actor))
        row = self.tw.get('skill', f'{number}_1')
        for index, (at, no) in enumerate(zip(row['magic_start_times'], row['magic_ids'], strict=True), 1):
            data = self.packet(no, index)
            self.assertIsNone(self.create(data, at))
            self.assertEqual(self.create(data, at), 'duplicate_magic_field')
            field, = self.state.fields
            self.assertEqual(field.target_id, actor.entity.wire_id)
            now = field.start + field.timers[-1] + .001
            async with self.caster.lock:
                await battle_fields.tick(self.world, self.caster, now)
            await battle_fields.dispatch_pending(self.world, self.caster, now)
            self.assertFalse(self.state.fields)
        self.assertEqual(self.state.cast.next_field, 9)
        self.assertEqual(self.create(self.packet(no, 10), at), 'duplicate_magic_field')
        end = self.start + row['skill_time']
        self.assertIsNone(self.state.start_cd([number], end))
        self.assertIsNone(self.state.end(self.caster, [number, 0, 2], end))
        self.assertEqual(self.state.deadlines[327], end + row['cd'])

    async def test_friend_channel_never_heals_self_or_adjacent_teammate(self):
        await self.encounter()
        for player in (self.caster, self.ally, self.nearby):
            await self.edit(player, lambda state: state['attr'].update(HP=1))
        self.assertEqual(await self.start_skill(327, self.caster.actor), 'cast_target_party')
        self.assertEqual(await self.start_skill(327, self.mob), 'cast_target_party')
        await self.play_channel(327, self.ally.actor)
        self.assertGreater(fixture.root(self.ally, 'attr')['HP'], 1)
        self.assertEqual(fixture.root(self.caster, 'attr')['HP'], 1)
        self.assertEqual(fixture.root(self.nearby, 'attr')['HP'], 1)

    async def test_enemy_channel_shares_owner_cooldown_and_rejects_friendly_target(self):
        await self.encounter()
        self.assertEqual(await self.start_skill(328, self.ally.actor), 'cast_target_party')
        await self.play_channel(328, self.mob)
        self.assertEqual(await self.start_skill(327, self.ally.actor, tid=3), 'cooldown')

    async def test_channel_rejects_early_replayed_wrong_target_and_cancelled_reports(self):
        await self.encounter()
        self.assertIsNone(await self.start_skill(328, self.mob))
        cast = self.state.cast
        at, second = cast.row['magic_start_times'][:2]
        packet = self.packet(328001, 1)
        self.assertEqual(self.create(packet, 0), 'mistimed_magic_field')
        for key, value in ((1, 327001), (1, 904001), (2, 2), (8, fixture.pid(self.ally)),
                           (8, b''), (10, b'create_2'), (10, b'create_01'), (13, 327)):
            other = packet.copy()
            other[key] = value
            self.assertIsNotNone(self.create(other, at))
        self.assertEqual((cast.next_field, len(self.state.fields)), (0, 0))
        self.assertIsNone(self.create(packet, at))
        self.assertEqual(self.create(packet, second), 'duplicate_magic_field')
        self.assertEqual(self.create(self.packet(328001, 2), at), 'mistimed_magic_field')
        battle_effects.apply(self.state.effects, self.tw, 1000001, self.world.now,
                             self.caster.actor.body.spaceno, battle=True)
        self.assertEqual(self.create(self.packet(328001, 2), second), 'inactive_magic_cast')
        next_packet = self.packet(328001, 2)
        self.state.stop(self.caster, self.world.now)
        self.assertEqual(self.create(next_packet, second), 'inactive_magic_cast')
        self.assertEqual(cast.next_field, 1)

    async def test_other_school_interleaves_animation_and_timer_reports(self):
        await self.encounter(9)
        self.assertEqual(await self.start_skill(904, self.mob), 'cast_target_party')
        self.assertIsNone(await self.start_skill(913, self.mob))
        skill = self.tw.get('skill', '913_1')
        model = self.tw.get('school_show', 9)['model_id_2'][0]
        cue, = [(at, int(data)) for at, kind, data in dungeon_cues.timeline(913, model)['events']
                if kind == dungeon_cues.MAGIC]
        schedule = sorted([cue, *zip(skill['magic_start_times'], skill['magic_ids'])])
        self.assertEqual([v for _, v in schedule[:3]], [904001, 913001, 904001])
        for index, (at, no) in enumerate(schedule, 1):
            self.assertIsNone(self.create(self.packet(no, index), at))
        self.assertEqual(self.state.cast.next_field, len(schedule))

    async def test_class_level_slot_resource_and_control_are_checked_before_selection(self):
        tw = self.world.tw
        world = school._World(tw)
        pos = tw.get('scene_info', 5)['entrance']
        for i, (profession, level, reason) in enumerate(((1, 129, 'unsupported_default'),
                (3, 25, 'locked_skill'), (3, 129, 'unlearned_skill'),
                (3, 129, 'insufficient_mp'), (3, 129, 'disabled_cast')), 1):
            with self.subTest(reason=reason):
                actor, = world.add(school._character(tw, school=profession, level=level, pos=pos, guid=i))
                if reason == 'unlearned_skill':
                    del actor.state['skills'][310]
                if reason == 'insufficient_mp':
                    actor.state['attr']['MP'] = 0
                if reason == 'disabled_cast':
                    battle_effects.apply(actor.combat.effects, tw, 1000001, self.world.now, 5, battle=True)
                args = school._cast_args(326, target=actor.actor.entity.wire_id)
                try:
                    result = await actor.combat.begin(world, actor, args, self.world.now)
                except TableError as exc:
                    result = exc.reason
                self.assertEqual(result, reason)
                self.assertIsNone(actor.combat.cast)
