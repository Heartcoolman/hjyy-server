"""TW boss-field creation, movement and retirement through actual AOI encoding."""
from collections import Counter
from unittest.mock import AsyncMock

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.services import boss_ai, dungeon_fields
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.visibility import Visibility
from hjyy.services.visits import Visits
from tests.unit import test_p12_combat_dungeon as combat


setUpModule = combat.setUpModule


def creations(frames):
    return [msg for method, raw in frames if method == GATE_CLIENT['area_create_entity']
            and (msg := pb.AreaCreateEntityMsg.FromString(raw)).name == b'MagicFieldEntity']


def fields(msg):
    return {p.name.svalue: p for p in msg.props.props}


class DungeonFields(combat.Case):
    async def encounter(self, scene=2126, serial=5):
        self.players = await self.roster(capacity=self.world.tw.get('instance_guide', scene)['member_limit'])
        self.inst = self.instance(self.players, scene)
        self.mob = self.inst.flow._station(self.world, self.inst, serial)
        self.state = boss_ai._state(self.mob.body)
        self.world.app.counters = Counter()
        self.world.app.config.auto_chapter = False
        self.world.scenes = SceneCatalog(self.world.tw)
        self.world.visits.world = self.world
        for player in self.players:
            session = player.session
            session.session_id = str(player.actor.guid)
            session.conn.send_batch = AsyncMock()
            actor = player.actor
            actor.body.position = self.mob.body.position
            audience = actor.properties.join(session.session_id, player.view.epoch, actor.guid)
            actor.properties.sent(actor.properties.prepare(audience))
            player.view = Visibility(session, player.view.epoch, actor, audience)
            self.addCleanup(player.view.release)
            await self.flush(player)

    async def flush(self, player):
        send = player.session.conn.send_batch
        send.reset_mock()
        scene = Visits.scene(self.world.visits, player.actor.body.spaceno)
        # The isolated P12 fixture uses its own Avatar schema. Deliver the real
        # instance pool, excluding peers whose independent schema is not live.
        candidates = self.rooms.candidates_for(player) or {}
        await player.view.flush({k: v for k, v in candidates.items() if v.entity.kind != 'Avatar'}, scene)
        return send.await_args.args[0] if send.await_count else []

    def add(self, number, *, delay=0.):
        row = self.world.tw.get('magic_fields', f'{number}_1')
        boss_ai._add_field(self.world.tw, self.state, row['use_skill_num'], row,
                           self.world.now + delay, self.mob)
        return self.state.active_fields[-1]

    async def test_one_shot_survives_impact_late_observer_gets_remaining_time(self):
        await self.encounter()
        player, peer = self.players
        zone = self.add(10197)
        boss_ai._advance_fields(self.world, self.inst, self.mob, self.world.now)
        self.assertEqual(zone.index, len(zone.timers))
        first, = creations(await self.flush(player))
        self.assertEqual(fields(first)[b'lifetime'].value.dvalue, zone.lifetime)
        self.world.now += zone.lifetime / 2
        second, = creations(await self.flush(peer))
        self.assertEqual((second.id, second.guid), (first.id, first.guid))
        for msg in (first, second):
            values = fields(msg)
            self.assertEqual(values[b'create_time'].value.dvalue, zone.start)
            self.assertEqual(values[b'owner_id'].value.svalue, self.mob.entity.wire_id)
            self.assertEqual(values[b'creator_id'].value.svalue, self.mob.entity.wire_id)
            self.assertEqual(values[b'owner_tag'].value.ivalue, 4)
            owner = {v.name.svalue: v.value for v in values[b'owner_data'].dict.item}
            self.assertEqual((owner[b'id'].svalue, owner[b'tag_value'].ivalue), (self.mob.entity.wire_id, 4))
            self.assertEqual([values[k].value.ivalue for k in (b'No', b'level', b'skill_id', b'seq_id')],
                             [zone.row['no'], zone.row['level'], zone.skill_id, zone.seq_id])
            self.assertNotIn(b'skill_seq_id', values)
            arbiter = {v.name.svalue: v for v in values[b'arbiter'].dict.item}
            self.assertFalse(arbiter[b'arbiters'].dict.item)
        self.assertEqual(fields(second)[b'lifetime'].value.dvalue, zone.lifetime / 2)
        self.assertFalse(await self.flush(player))
        for viewer in self.players:
            hit = [first.id, zone.row['no'], list(zone.center), zone.yaw, [[combat.pid(viewer)]], {}]
            self.assertFalse(await self.rpc(viewer, 'mf_hit', b'hit_0', hit))
            self.assertFalse(await self.rpc(viewer, 'mf_finish', [first.id, b'finish_0', list(zone.center)]))
        self.assertEqual(len(self.state.pending_hits), 1)
        self.world.now = zone.start + zone.lifetime
        for viewer in self.players:
            frames = await self.flush(viewer)
            self.assertIn(first.id, [pb.EntityInfo.FromString(raw).id for method, raw in frames
                                     if method == GATE_CLIENT['destroy_entity']])
            self.assertNotIn(first.guid, viewer.view.members)
        self.assertFalse(self.inst.objects.fields)

    async def test_per_target_children_wait_for_landing_then_move_without_recreation(self):
        await self.encounter()
        player, peer = self.players
        skill = self.world.tw.get('skill', '190503_1')
        boss_ai._spawn_fields(self.world.tw, self.state, skill, self.mob, self.world.now,
                             player, self.players, trigger=10190)
        self.assertFalse(creations(await self.flush(player)))
        boss_ai._advance_fields(self.world, self.inst, self.mob, self.world.now)
        first = creations(await self.flush(player))
        second = creations(await self.flush(peer))
        self.assertEqual([(m.id, m.guid) for m in first], [(m.id, m.guid) for m in second])
        self.assertEqual([fields(m)[b'seq_id'].value.ivalue for m in first], [1, 2])
        targets = {fields(m)[b'target_id'].value.svalue: m for m in first}
        self.assertEqual(set(targets), {combat.pid(p) for p in self.players})
        player.actor.body.position = self.inst.entrance
        boss_ai._advance_fields(self.world, self.inst, self.mob, self.world.now)
        for viewer in self.players:
            frames = await self.flush(viewer)
            self.assertFalse(creations(frames))
            moved, = [p for method, raw in frames if method == GATE_CLIENT['update_aoi_info']
                      for p in pb.AoiInfo.FromString(raw).pos]
            self.assertEqual(moved.guid, targets[combat.pid(player)].guid)
            self.assertAlmostEqual(moved.pos.x, self.inst.entrance[0], places=3)

    async def check_offset(self, number):
        player = self.players[0]
        row = self.world.tw.get('magic_fields', f'{number}_1')
        zone = self.add(number, delay=row['interval'])
        self.assertFalse(creations(await self.flush(player)))
        self.world.now = zone.start
        msg, = creations(await self.flush(player))
        pos = msg.props.pos.pos
        offset = row['magic_offset']
        for i, value in enumerate((pos.x, pos.y, pos.z)):
            corrected = value + offset[i] if row['center'] == 6 else value
            self.assertAlmostEqual(corrected, zone.center[i], places=3)
        self.mob.body.returning = True
        await self.flush(player)
        self.assertNotIn(msg.guid, player.view.members)
        self.assertFalse(self.inst.objects.fields)

    async def test_rotated_owner_offset_and_delayed_creation(self):
        await self.encounter(2040, 80)
        await self.check_offset(10019)

    async def test_ground_anchor_client_adds_unrotated_offset(self):
        await self.encounter(2090, 2)
        await self.check_offset(10474)

    async def test_projectile_origin_target_and_animation_sequence(self):
        # movement.py:80–90,455–480 looks up the target and reads seq_id to
        # choose the animation, while physics starts at the offset caster pose.
        await self.encounter(2090, 2)
        caster, player = self.mob, self.players[0]
        player.actor.body.position = self.inst.entrance
        row = self.world.tw.get('magic_fields', '10473_1')
        origin = boss_ai._offset_center(row, caster.body.position, caster.body.yaw)
        boss_ai._add_field(self.world.tw, self.state, row['use_skill_num'], row,
                           self.world.now, caster, target=combat.pid(player), center=origin)
        for viewer in self.players:
            msg, = creations(await self.flush(viewer))
            values = fields(msg)
            self.assertEqual(values[b'target_id'].value.svalue, combat.pid(player))
            self.assertEqual(values[b'seq_id'].value.ivalue, 1)
            pos = msg.props.pos.pos
            for a, b in zip((pos.x, pos.y, pos.z), origin, strict=True):
                self.assertAlmostEqual(a, b, places=3)

    async def test_copy_room_and_reset_scoping(self):
        await self.encounter()
        player, peer = self.players
        self.add(10196)
        initial, = creations(await self.flush(player))
        original = peer.space_id
        peer.space_id = new_id()
        self.assertFalse(tuple(dungeon_fields.candidates(self.world, self.inst, peer)))
        peer.space_id = original
        peer.pending = True
        self.assertFalse(tuple(dungeon_fields.candidates(self.world, self.inst, peer)))
        peer.pending = False
        self.inst.flow.room_owners[self.mob.guid] = combat.pid(player)
        self.assertFalse(tuple(dungeon_fields.candidates(self.world, self.inst, peer)))
        self.assertFalse(await self.flush(player))
        boss_ai.reset(self.mob.body)
        await self.flush(player)
        self.assertNotIn(initial.guid, player.view.members)
        self.add(10196)
        other, = creations(await self.flush(player))
        self.assertNotEqual(other.id, initial.id)
        self.mob.body.died = self.world.now
        await self.flush(player)
        self.assertNotIn(other.guid, player.view.members)
