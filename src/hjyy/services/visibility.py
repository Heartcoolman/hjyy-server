"""One nearby set per viewer. All joins, sends and exits stay on the event loop."""
import asyncio
from dataclasses import dataclass, field
import math
import time

from generated import common_pb2 as pb
from hjyy.diagnostics import replay
from hjyy.entities.base import Entity
from hjyy.protocol.methods import GATE_CLIENT
from hjyy.sync.delta import Audience
from hjyy.sync.engine import Properties
from hjyy.sync.live import peer_creation, replacements
from hjyy.sync.nested import child_writes
from hjyy.sync.snapshot import creation_props
from .actions import Activity, LOCAL_ACTION_EVENT
from .chapter_rules import NPC_RADIUS
from .sync_events import SyncStream
from .tw_contracts import sync_event

STOP_AFTER = 0.6  # Local grace period for a missing stop event, in seconds.
FINAL_DISTANCE = 2.0
FINAL_TURN = 0.35
LANDING_DISTANCE = 0.15  # Small horizontal corrections on uneven ground.


@dataclass(slots=True)
class Actor:
    entity: Entity
    properties: Properties
    body: object  # Character or Stationary
    placement: int | None = None
    template: int | None = None
    speed: float | None = 0.0
    speed_until: float = 0.0
    stop_pose: tuple | None = None
    stop_distance: float = FINAL_DISTANCE
    activity: Activity = field(default_factory=Activity)

    stream: SyncStream = field(default_factory=SyncStream)
    # Private encounter objects already passed the copy, room and roster
    # filters. Keep their lifecycle independent of the public map radius.
    instance_wide: bool = False

    def sync(self, event, data, *, owner=True, observers=True):
        """Queue an archive-declared event after this tick's visible properties."""
        self.stream.emit(self.entity.kind, event, data, owner, observers)

    @property
    def guid(self):
        return self.entity.guid

    @property
    def pose(self):
        return (*self.body.position, self.body.yaw)

    def set_speed(self, speed, now):
        self.speed, self.speed_until = speed, now + STOP_AFTER
        self.stop_pose = None

    def stop_run(self, now, *, landing=False):
        self.set_speed(0.0, now)
        self.stop_pose = self.pose
        self.stop_distance = LANDING_DISTANCE if landing else FINAL_DISTANCE

    def moved_without_speed(self, now):
        # Android's stop request can precede its last two position samples.
        # Send their new coordinates without restarting the animation clock.
        # Compare with the original stop, not the previous sample: a series of
        # small moves must not extend the time or distance limit.
        if self.stop_pose is not None and now < self.speed_until:
            turn = math.remainder(self.body.yaw - self.stop_pose[3], math.tau)
            if (distance(self.stop_pose, self.body.position) <= self.stop_distance
                    and abs(turn) <= FINAL_TURN):
                return
        self.set_speed(None, now)

    def motion(self, now):
        # Never extrapolate an unconfirmed position. A lost final frame results
        # in one zero-speed update, then no traffic until the next change.
        return (*self.pose, self.speed if now < self.speed_until else 0.0)

    def transform(self, motion=None):
        x, y, z, yaw = self.pose if motion is None else motion[:4]
        result = pb.PositionInfo(guid=self.guid, eid=self.entity.wire_id,
                                 pos=pb.Position(x=x, y=y, z=z), dir=pb.Direction(yaw=yaw))
        if motion is not None and motion[4] is not None and self.entity.kind == 'Avatar':
            result.speed = motion[4]
        return result


@dataclass(frozen=True, slots=True)
class Stationary:
    position: tuple[float, float, float]
    yaw: float


@dataclass(slots=True)
class Member:
    actor: Actor
    audience: Audience
    motion: tuple
    action_cursor: int | None = None
    sync_cursor: int = field(init=False)

    def __post_init__(self):
        self.sync_cursor = self.actor.stream.cursor


def distance(origin, target):
    return math.hypot(origin[0]-target[0], origin[2]-target[2])


def logged_motion(motion):
    return [None if v is None else round(v, 4) for v in motion]


def frame(method, message):
    return GATE_CLIENT[method], message.SerializeToString()


def changed_fields(message):
    """List declared property names without instance IDs or inventory contents."""
    for prop in message.props:
        # Do not log character, task or item instance identifiers in paths.
        path = []
        for part in (*prop.path, prop.name):
            name = part.svalue
            if (not name.isascii() or not name
                    or path == ['guides'] and name not in (b'capacity', b'count')
                    or path in (['team', 'players_base'], ['team', 'apply_data']) and name != b'ids'
                    or len(name) == 24 and all(c in b'0123456789abcdef' for c in name)):
                path.append('item')
            else:
                path.append(name.decode('ascii'))
        if len(path) == 2 and path[0] == 'equip_views' and path[1].isdecimal():
            yield 'equip_views.EquipView'
        elif path == ['equip_views'] and prop.dict.item:
            for child in prop.dict.item:
                field = child.name.svalue.decode('ascii')
                yield 'equip_views.' + ('EquipView' if field.isdecimal() else field)
        elif path[0] in ('jump', 'mount', 'mounts_data', 'attr', 'combat', 'buffs_data', 'team', 'replace_effect'):
            if len(path) > 1:
                yield '.'.join(path[:2])
            else:
                for child in prop.dict.item:
                    yield path[0] + '.' + child.name.svalue.decode('ascii')
        else:
            yield '.'.join(path)


class Visibility:
    def __init__(self, session, epoch, owner, subscription):
        self.session, self.epoch = session, epoch
        self.owner = Member(owner, subscription, owner.motion(time.monotonic()), owner.activity.seq)
        self.attribute_panel = None
        self.members = {}
        self.reverse_aggro = {}
        # Story monsters never enter the global candidate set. Keeping them
        # on this subscription also covers immediate inventory/quest flushes.
        self.dialog_npc = None
        self.jianghu_dialog = None
        self.coach_dialog = None
        self.collection = None
        self.private_monsters = {}
        self.expired_monsters = set()
        self.story_revision = -1
        self.scene_loaded = False
        self.initial = True
        self._failed_write = False

    def _leave_story(self):
        self.dialog_npc = None
        self.jianghu_dialog = None
        self.coach_dialog = None
        self.collection = None
        self.private_monsters.clear()
        self.expired_monsters.clear()
        self.story_revision = -1
        self.scene_loaded = False

    def release(self):
        for member in (self.owner, *self.members.values()):
            member.actor.properties.leave(member.audience)
        self.members.clear()
        self._leave_story()

    async def depart(self, epoch):
        """Drop all map-local subscriptions, keeping the global owner cursor."""
        if self._failed_write:
            raise ConnectionError('Previous visibility batch failed')
        if self.reverse_aggro:
            await self.session.conn.send(*self._aggro_frame({}))
            self.reverse_aggro.clear()
        if self.collection and self.collection.deadline is not None:
            await self.session.reply('rpc_hide_collect_bar')
        if self.members:
            packet = pb.AoiGuid(guid=self.owner.actor.guid, remove=sorted(self.members))
            retired = [m.actor.entity.destroy() for m in self.members.values() if m.actor.instance_wide]
            if retired:
                await self.session.conn.send_batch([*retired, frame('update_aoi_guid', packet)])
            else:
                await self.session.conn.send(*frame('update_aoi_guid', packet))
            for member in self.members.values():
                member.actor.properties.leave(member.audience)
                self._log('remove', member.actor, cause='map_exit')
                self.session.app.counters['world_remove'] += 1
            self.members.clear()
        self._leave_story()
        self.initial, self.epoch = True, epoch

    def _log(self, event, actor, **details):
        self.session.log('world', event=event, epoch=self.epoch, observer=self.owner.actor.guid,
                         target=actor.guid, kind=actor.entity.kind, placement=actor.placement,
                         template=actor.template, **details)

    def _aggro_frame(self, current):
        # avatar/__init__.py:569 OWN_CLIENT. World.__on_hater_event:695
        # refreshes the billboard by data['key'], including on removal.
        packet = pb.AoiProp(guid=self.owner.actor.guid)
        packet.props.extend(child_writes('reverse_aggro_table', self.reverse_aggro, current))
        return frame('update_aoi_props', packet)

    async def flush(self, candidates, scene):
        # A background publication may have lost this socket while an RPC
        # was queued for the same character lock. Its batch is still pending.
        # Only a new login can establish another delivery baseline.
        if self._failed_write:
            raise ConnectionError('Previous visibility batch failed')
        joining = {}
        try:
            await self._flush(candidates, scene, joining)
        except (Exception, asyncio.CancelledError):
            # A codec/size failure can leave a pending property delivery just
            # like a partial write. Never reuse this view's baselines.
            self._failed_write = True
            for member in joining.values():
                member.actor.properties.leave(member.audience)
            raise

    async def _flush(self, candidates, scene, joining):
        session = self.session
        me = self.owner.actor
        now = time.monotonic()
        def separation(actor):
            return distance(me.body.position, actor.body.position)

        current = {}
        final_revives = set()
        if self.private_monsters or self.collection:
            candidates = dict(candidates)
            if self.collection:
                actor = self.collection.actor
                candidates[actor.guid] = actor
            for mob in self.private_monsters.values():
                if mob.body.point.scene != me.body.spaceno:
                    continue
                candidates[mob.guid] = mob
                ally = mob.body.story_ally
                if ally is not None and mob.body.died is None:
                    candidates[ally.guid] = ally
        for guid, actor in candidates.items():
            if guid == me.guid:
                continue
            if not guid or guid != actor.guid:
                raise ValueError('Invalid visibility target')
            if guid in self.members and actor is not self.members[guid].actor:
                # A round trip can finish before the next tick. Retire the old
                # incarnation now, then send a fresh creation on a later tick.
                continue
            radius = scene['leave'] if guid in self.members else scene['enter']
            # A private watcher must be visible before it can notice its owner.
            # The local scene's entry radius can be smaller than TW sight_range.
            if actor.entity.kind == 'Monster' and actor.body.point.task_id and actor.body.point.watch:
                radius = max(radius, actor.body.point.template['sight_range'])
            if actor.instance_wide or separation(actor) <= radius:
                current[guid] = actor
            elif guid in self.members and actor.entity.kind == 'Avatar':
                # A nearby revive can move an already subscribed player out of
                # range immediately. Deliver its public vitals and final Revive
                # on this incarnation; let the next flush retire the member.
                cursor = self.members[guid].sync_cursor
                if actor.stream.cursor != cursor and any(
                        event.number == sync_event('Revive') for event in actor.stream.since(cursor, own=False)):
                    current[guid] = actor
                    final_revives.add(guid)

        npc = self.dialog_npc
        close_dialog = npc and (current.get(npc.guid) is not npc
                                or math.dist(me.body.position, npc.body.position) > NPC_RADIUS)
        exits = sorted(self.members.keys() - current.keys())
        joins = sorted(current.keys() - self.members.keys())
        existing = sorted(self.members.keys() & current.keys())
        frames, sent, moved, events = [], [], [], []
        if exits or joins:
            packet = pb.AoiGuid(guid=me.guid)
            (packet.init if self.initial else packet.enter).extend(joins)
            for guid in exits:
                mode = 'leave' if candidates.get(guid) is self.members[guid].actor else 'remove'
                getattr(packet, mode).append(guid)
                member = self.members[guid]
                if mode == 'remove' and (member.actor.instance_wide or member.actor.entity.kind == 'Monster'):
                    # SelectTargetService._on_entity_destroyed clears a matching
                    # entity id. A guid-only AOI exit leaves the target selected.
                    frames.append(member.actor.entity.destroy())
                events.append((mode, member.actor, {'distance': round(separation(member.actor), 3)}))
            frames.append(frame('update_aoi_guid', packet))
        for guid in joins:
            target = current[guid]
            state = target.properties
            motion = target.motion(now)
            who = state.join(session.session_id, self.epoch, me.guid)
            joining[guid] = Member(target, who, motion)
            delivery = state.prepare(who)
            if target.entity.kind == 'Avatar':
                props = peer_creation(state, delivery, target.transform(motion))
            else:
                props = creation_props(state, delivery, position=target.transform(motion))
            frames.append(target.entity.create(props, local=True))
            sent.append((state, delivery))
            details = dict(revision=delivery.revision, distance=round(separation(target), 3))
            if target.entity.kind == 'Avatar':
                # Public maps such as activity_open_info are keyed by numeric table IDs.
                details['fields'] = sorted(f'{k}.{child}' for k, fields in delivery.snapshot.items()
                                           for child in fields)
                if 'attr' in delivery.snapshot:
                    details['catalog_vitals'] = True
                    if session.app.config.auto_chapter:
                        details['empty_plans'] = replay.check_avatar(frames[-1][1], delivery.snapshot)
                else:
                    details['alive_marker'] = True
                details['motion'] = logged_motion(motion)
            events.append(('create', target, details))

        positions = pb.AoiInfo()
        for guid in existing:
            member = self.members[guid]
            motion = member.actor.motion(now)
            if member.motion != motion and guid not in final_revives:
                positions.pos.add().CopyFrom(member.actor.transform(motion))
                moved.append((member, motion))
                events.append(('position', member.actor, dict(motion=logged_motion(motion))))
        if moved:
            frames.append(frame('update_aoi_info', positions))

        for member in (self.owner, *(self.members[k] for k in existing)):
            state = member.actor.properties
            delivery = state.prepare(member.audience)
            if delivery is None:
                continue
            message = replacements(state, delivery)
            details = dict(revision=delivery.revision, fields=list(changed_fields(message)))
            prior = []
            if member is self.owner and session.app.config.catalog_items:
                from .chapter import completed_updates, material_updates
                for terminal, args in completed_updates(state, delivery, message):
                    change = frame('update_aoi_props', terminal)
                    prior.append(change[1])
                    frames.extend((change, session.entity.rpc('task_event_from_server', *args)))
                    details.setdefault('completed_tasks', []).append(args[1]['task_no'])
            update = frame('update_aoi_props', message)
            if session.app.config.auto_chapter:
                details['replay'] = replay.check(state, delivery, update[1], prior=prior)
            frames.append(update)
            if member is self.owner and session.app.config.catalog_items:
                for args in material_updates(state, delivery):
                    frames.append(session.entity.rpc('task_event_from_server', *args))
            sent.append((state, delivery))
            events.append(('update', member.actor, details))
            if member is self.owner and self.attribute_panel is not None:
                for name, data in self.attribute_panel.updates(state, session.app.world.tw, delivery):
                    frames.append(session.entity.rpc(name, data))
                    events.append(('attribute_panel', me, dict(rpc_name=name)))

        # BillboardMonster._is_a_hater:277 checks membership, not the score.
        # Derive this transient set for the owner after creating visible mobs.
        aggro = {mob.entity.wire_id: True for mob in current.values()
                 if mob.entity.kind == 'Monster' and mob.body.died is None
                 and (me.guid in mob.body.hate or mob.body.target == me.entity.wire_id)}
        if aggro != self.reverse_aggro:
            frames.append(self._aggro_frame(aggro))
            events.append(('reverse_aggro', me, dict(count=len(aggro))))

        # The receiving avatar owns sync_by_id. A newly created observer
        # already has the current snapshot and must not replay prior events.
        queued, cursors = [], []
        for member in (self.owner, *(self.members[k] for k in existing)):
            stream = member.actor.stream
            if stream.cursor == member.sync_cursor:
                continue
            for event in stream.since(member.sync_cursor, own=member is self.owner):
                queued.append((event, member.actor))
            # Capture the exact upper bound before yielding to the writer.
            cursors.append((member, stream.cursor))
        for event, actor in sorted(queued, key=lambda row: row[0].serial):
            frames.append(event.frame(session.entity, actor.entity))
            events.append(('sync', actor, dict(sync_event=event.number)))

        advances = []
        if (getattr(session, 'is_simulator', False) and session.app.config.travel_checks
                and not session.app.config.catalog_items):
            for member in (self.owner, *(self.members[k] for k in existing), *joining.values()):
                actor = member.actor
                if actor.entity.kind != 'Avatar':
                    continue
                for cue in actor.activity.since(member.action_cursor):
                    frames.append(actor.entity.rpc('client_sync', LOCAL_ACTION_EVENT, cue))
                    events.append(('action', actor, cue))
                if actor.activity.seq != member.action_cursor:
                    advances.append((member, actor.activity.seq))
        if frames:
            await session.conn.send_batch(frames)
        # Publish without yielding. Filtered-only batches need no wire write.
        for state, delivery in sent:
            state.check_pending(delivery)
        for state, delivery in sent:
            state.sent(delivery)
        for guid in exits:
            member = self.members.pop(guid)
            member.actor.properties.leave(member.audience)
        if exits or joins:
            self.initial = False
            self.members.update(joining)
            joining.clear()
        self.reverse_aggro = aggro
        for member, cursor in cursors:
            member.sync_cursor = cursor
        for member, motion in moved:
            member.motion = motion
        for member, cursor in advances:
            member.action_cursor = cursor
        if close_dialog and self.dialog_npc is npc:
            self.dialog_npc = None
            session.log('protocol', event='npc_dialog_closed', template=npc.template)
        for event, target, details in events:
            self._log(event, target, **details)
            key = 'world_positions' if event == 'position' else 'world_' + event
            session.app.counters[key] += 1
