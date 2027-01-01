"""One live team directory per World. No membership is stored on a character."""
from collections import deque
from dataclasses import dataclass, field
import time
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.sync.schema import View
from hjyy.sync.teams import empty
from .b4_scenes_team_login import Commands
from .movement import movement_delivery
from .team_contract import EVENT, OK, POSITIONS, Event


def event(number, error=OK, **data):
    return int(number), error, data


def public(info):
    """Only fields used by InviteList, TeamListItem and TeamDetailTips."""
    return {k: info[k] for k in ('pid', 'hostnum', 'server_hostnum', 'nickname', 'level',
                                 'school', 'body_type', 'online')}


@dataclass(slots=True)
class Group:
    tid: bytes
    leader: bytes
    slots: list[bytes]
    base: dict
    profiles: dict[bytes, dict] = field(default_factory=dict)
    applications: dict[bytes, tuple[float, dict]] = field(default_factory=dict)
    commands: Commands = field(default_factory=Commands)

    def snapshot(self, viewer):
        result = empty()
        result.update(team_id=self.tid, leader_id=self.leader, capacity=len(self.slots),
                      base=self.base, members=self.slots.copy(), players_base=self.profiles.copy())
        if viewer == self.leader:
            data = {pid: info for pid, (_, info) in self.applications.items()}
            result['apply_data'] = dict(data, ids=list(data))
        return result

    def listing(self):
        entries = [public(self.profiles[pid]) for pid in self.slots if pid]
        return dict(tid=self.tid, base=self.base, capacity=len(self.slots),
                    members=dict(leader=self.leader, capacity=len(self.slots),
                                 members=entries, size=len(entries)))


@dataclass(slots=True)
class Connection:
    player: object
    queue: deque = field(default_factory=deque)
    commands: deque = field(default_factory=deque)
    had_commands: bool = False
    watch_positions: bool = False
    positions: dict | None = None
    profile_key: tuple | None = None

    def enqueue(self, snapshot, events):
        # All ten arrivals can land on one tick. A full roster contains the
        # latest profile of each arrival. Commit it once, keeping every ordered
        # MEMBER notification. Never cross a command or supersede two updates
        # to the same member (the first could be a departure).
        if (self.queue and snapshot and len(events) == 1 and events[0][0] == Event.MEMBER):
            prior, notices = self.queue[-1]
            pid = events[0][2]['pid']
            if (prior and notices
                    and prior['team_id'] == snapshot['team_id']
                    and prior['leader_id'] == snapshot['leader_id']
                    and prior['members'] == snapshot['members']
                    and all(code == Event.MEMBER and data['pid'] != pid
                            for code, _, data in notices)):
                self.queue[-1] = snapshot, notices + events
                return
        self.queue.append((snapshot, events))


class Teams:
    """Mutate all participants synchronously on the world loop, before any await.

    Each connection drains its own ordered projections and events under just
    its own player lock. A slow peer cannot hold a second character's lock.
    """

    def __init__(self, world):
        self.world = world
        self.connections: dict[bytes, Connection] = {}
        self.groups: dict[bytes, Group] = {}
        self.by_member: dict[bytes, Group] = {}
        self.invitations: dict[tuple[bytes, bytes], tuple[bytes, float]] = {}
        self.clock = time.monotonic

    @property
    def rules(self):
        return self.world.tw.get('team_data', 1)

    def active(self, pid):
        connection = self.connections.get(pid)
        if not connection:
            return None
        p = connection.player
        s = p.session
        if (s.state == 'IN_GAME' and not p.pending and self.world.players.get(p.actor.guid) is p
                and s.app.space.occupants.get(s.char.id) is s.char and p.actor.body.id == s.char.id
                and s.entity.wire_id == p.actor.entity.wire_id == pid):
            return p

    def blocked(self, first, second):
        codec = self.world.app.codec
        return self.world.chat.blocked_pair(codec.parse(first), codec.parse(second))

    def profile(self, pid):
        p = self.connections[pid].player
        state, scene = p.actor.properties, p.actor.body.spaceno
        base = state.snapshot_root('base', View.OWNER)
        server = base['server_hostnum']
        info = {k: base[k] for k in ('nickname', 'level', 'school', 'body_type', 'old_school') if k in base}
        return dict(info, pid=pid, hostnum=server, server_hostnum=server, online=1, space_no=scene,
                    space_id=self.world.app.codec.wire(getattr(p, 'space_id', None) or self.world.visits.instances[scene]),
                    XIUWEI=state.snapshot_root('attr', View.OWNER)['XIUWEI'])

    def send(self, pid, *events, refresh=False):
        if (connection := self.connections.get(pid)) is None:
            return
        team = self.by_member.get(pid)
        snapshot = (team.snapshot(pid) if team else empty()) if refresh else None
        if snapshot is not None and hasattr(self.world, 'p11_team'):
            self.world.p11_team.project(pid, snapshot)
        connection.enqueue(snapshot, events)

    def broadcast(self, team, *events, exclude=None):
        for pid in team.profiles:
            if pid != exclude:
                self.send(pid, *events, refresh=True)

    def online(self, player):
        pid = player.session.entity.wire_id
        self.expire(self.clock())
        self.connections[pid] = Connection(player)
        if team := self.by_member.get(pid):
            team.profiles[pid] = self.profile(pid)
            pending = (event(Event.APPLY.notify, pid=uid) for uid in team.applications
                       if pid == team.leader)
            self.send(pid, event(Event.LOGIN, tid=team.tid), *pending, refresh=True)
            self.broadcast(team, event(Event.LOGIN.notify, pid=pid), exclude=pid)

    def offline(self, player):
        pid = player.session.entity.wire_id
        current = self.connections.get(pid)
        if not current or current.player is not player:
            return
        if hasattr(self.world, 'p11_team'):
            self.world.p11_team.offline(player)
        del self.connections[pid]
        self.clear_requests(pid)
        if team := self.by_member.get(pid):
            team.profiles[pid] = dict(team.profiles[pid], online=0)
            self.broadcast(team, event(Event.LOGOUT, pid=pid))

    def clear_requests(self, pid):
        for key in list(self.invitations):
            if pid in key:
                del self.invitations[key]
        for team in self.groups.values():
            if team.applications.pop(pid, None):
                self.send(team.leader, event(Event.REMOVE_REQUESTS), refresh=True)

    def expire(self, now):
        for key, (_, deadline) in list(self.invitations.items()):
            if deadline <= now:
                del self.invitations[key]
        for team in self.groups.values():
            expired = [pid for pid, (when, _) in team.applications.items() if when <= now]
            if expired:
                for pid in expired:
                    del team.applications[pid]
                self.send(team.leader, event(Event.REMOVE_REQUESTS), refresh=True)

    def create(self, pid, capacity):
        self.clear_requests(pid)
        low, high = self.rules['join_team_level']
        tid = self.world.app.codec.wire(new_id())
        team = Group(tid, pid, [pid] + [b''] * (capacity - 1),
                     dict(target=0, min_lv=low, max_lv=high, auto=0))
        self.by_member[pid] = self.groups[tid] = team
        team.profiles[pid] = self.profile(pid)
        self.send(pid, event(Event.CREATE, tid=tid), refresh=True)

    def join(self, team, pid, reason):
        team.applications.pop(pid, None)
        self.clear_requests(pid)
        team.slots[team.slots.index(b'')] = pid
        self.by_member[pid] = team
        team.profiles[pid] = self.profile(pid)
        self.send(pid, event(reason, tid=team.tid), refresh=True)
        self.broadcast(team, event(reason.notify, pid=pid, nickname=team.profiles[pid]['nickname']),
                       exclude=pid)

    def leave(self, team, pid, reason):
        info = team.profiles.pop(pid)
        team.commands.marks.pop(pid, None)
        team.slots[team.slots.index(pid)] = b''
        del self.by_member[pid]
        self.clear_requests(pid)
        if connection := self.connections.get(pid):
            connection.commands.clear()
            connection.watch_positions = False
            connection.positions = None
        data = dict(tid=team.tid, pid=pid)
        if reason == Event.KICK:
            data['leader_nickname'] = team.profiles[team.leader]['nickname']
        self.send(pid, event(reason, **data), refresh=True)
        if not team.profiles:
            del self.groups[team.tid]
            return
        updates = [event(reason.notify, pid=pid, nickname=info['nickname'])]
        if team.leader == pid:
            team.commands = Commands()
            remaining = [member for member in team.slots if member]
            team.leader = next((member for member in remaining if team.profiles[member]['online']),
                               remaining[0])
            updates.append(event(Event.LEADER, pid=team.leader))
        self.broadcast(team, *updates)

    def _positions(self, pid):
        result = {}
        team = self.by_member.get(pid)
        viewer = self.active(pid)
        if team and viewer:
            scene = viewer.actor.body.spaceno
            for member in team.profiles:
                p = self.active(member)
                if p and p.actor.body.spaceno == scene:
                    result[member] = list(p.actor.body.position)
        return result

    async def deliver_locked(self, player):
        from . import combat
        pid = player.session.entity.wire_id
        link = self.connections.get(pid)
        if not link or link.player is not player:
            return
        while link.queue and self.active(pid) is player:
            snapshot, events = link.queue.popleft()
            if snapshot is not None:
                current = player.actor.properties.snapshot_root('team', View.OWNER)
                # The directory owns roster fields only. Merge independently
                # confirmed activity state at delivery time, not enqueue time.
                for key, value in current.get('task_data', {}).items():
                    if key in ('xingshang_count_data', 'xingshang_price_data') or (
                            key == 'trial_select_level' and current['team_id'] == snapshot['team_id']):
                        snapshot['task_data'][key] = value
            if snapshot is not None and current != snapshot:
                def apply(state):
                    state['team'] = snapshot
                    return b'team'

                roster = any(current.get(key) != snapshot.get(key)
                             for key in ('team_id', 'leader_id', 'members'))
                if roster or not combat.live_edit(self.world, player, ('team',), apply):
                    if combat.observing():
                        # Keep membership changes and their notices ordered for
                        # the normal directory tick, outside the combat RPC.
                        link.queue.appendleft((snapshot, events))
                        return
                    receipt = await self.world.change_locked(player, uuid4().hex, apply)
                    await self.world.app.db.delivered(receipt)
                if self.active(pid) is not player:
                    return
                await self.world.flush_owner(player)
            for number, error, data in events:
                await player.session.reply(EVENT, number, error, data)
                player.session.log('protocol', event='team_event', code=number, result=error)
        if link.watch_positions and self.active(pid) is player:
            positions = self._positions(pid)
            if positions != link.positions:
                await player.session.reply(POSITIONS, positions)
                link.positions = positions
            if pid not in self.by_member:
                link.watch_positions = False

    async def tick_locked(self, player):
        pid = player.session.entity.wire_id
        link = self.connections.get(pid)
        if not link or link.player is not player:
            return
        if hasattr(self.world, 'p11_team'):
            await self.world.p11_team.tick_locked(player)
        if team := self.by_member.get(pid):
            if team.leader == pid and (team.applications or self.invitations):
                self.expire(self.clock())
            key = (player.actor.properties.revision, player.view.epoch)
            if link.profile_key != key:
                link.profile_key = key
                info = self.profile(pid)
                if info != team.profiles[pid]:
                    team.profiles[pid] = info
                    self.broadcast(team, event(Event.MEMBER, pid=pid))
        if link.queue or link.watch_positions:
            async with movement_delivery(player.session):
                await self.deliver_locked(player)
