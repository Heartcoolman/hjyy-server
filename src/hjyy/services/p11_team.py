"""Local teams, TW 63.1.1.79, server-only draft.

common/consts/team.py:246 defines team_event(action, errcode, data) and +2000.
service/team/team_handler:143,259,305,311,530,572 and team_invite_handler:222,234
specify application/merge payloads. team_confirm:145,1239,2737 consumes invite,
leader_in_safe_area. team_follow_handler:36,74,82,97,215,250,288,345 and
service/bot/fellow_states/state_follow:39,204 consume follow, pid/direct/pos.
imp_team:38 receives a boolean under the same name as the empty request.

All roster changes run synchronously on Teams' event loop. No two player locks
are acquired. Peers read their pending events and properties under their own lock.
"""
from collections import defaultdict, deque
from dataclasses import dataclass
import math
import time
from uuid import uuid4

from hjyy.sync.schema import View
from . import xiuwei_rank, p11_spar, p11_team_dummy, p11_team_stats, team_contract as tc
from .movement import MoveError, movement_delivery
from .team_actions import Requests, _id
from .team_contract import Denied, Event, integer, local, operation
from .teams import event, public

SERVER_DRAFT_POLICY = {
    'auto': 'Use ordered, unexpired applications. Recheck every roster and candidate before joining.',
    'follow': 'Client navigates to the leader. Catch-up teleports require an active same-world '
              'follow beyond team_data.teleport_distance. Cross-map recalls require fresh consent.',
    'merge': 'Both leaders must consent to the same two rosters. Reject private or offline members.',
}
CALLS = {
    'team_check_leader_in_safe_area': (0, 19), 'team_follow': (0, 19),
    'team_stop_follow': (0, 24), 'team_stop_all_follow_state': (0, 24),
    'team_set_to_leader': (0, 19), 'team_recall': (1, 1004),
    'team_recall_all': (0, 1004), 'team_deal_recall': (1, 1006),
    'team_apply_merge': (3, 45), 'team_deal_merge_apply': (2, 46),
    'team_invite_merge': (2, 1010), 'team_deal_invite_merge': (3, 1011),
    'team_set_target_and_level': (6, 13), 'team_set_advance_conf': (1, 13),
}


def pid_of(player):
    return player.actor.entity.wire_id


def owner(player, name):
    return player.actor.properties.snapshot_root(name, View.OWNER)


def _flag(value):
    return int(value) if type(value) is bool else operation(value)


def ordinary(world, player):
    scene = player.actor.body.spaceno
    instance = getattr(player, 'space_id', None)
    return (world.tw.rows['scene_info'].get(scene, {}).get('space_type') == 0
            and not world.visits.is_dungeon(scene)
            and (not instance or world.visits.instances.get(scene) == instance))


def _fit(team, profile):
    if not team.base['min_lv'] <= profile['level'] <= team.base['max_lv']:
        raise Denied(tc.LEVEL)
    schools = team.base.get('limit_school')
    if schools and profile['school'] not in schools:
        raise Denied(121085)
    limits = team.base.get('target_addition_info', {}).get('xiuwei_limit', {})
    if profile['XIUWEI'] < limits.get(profile['school'], 0):
        raise Denied(104331)


def _extra(tw, info):
    # target_level_select:433,761,994 sends {school_no: xiuwei}. team_handler:441
    # receives the map and selects the applicant's own school before comparing XIUWEI.
    if type(info) is not dict or set(info) - {'xiuwei_limit'}:
        raise Denied(tc.TARGET_ERROR)
    if not info:
        return {}
    limits = info['xiuwei_limit']
    schools = tw.rows['school_show']
    if type(limits) is int:
        limits = dict.fromkeys(schools, limits)
    if (type(limits) is not dict or len(limits) > len(schools)
            or any(type(key) is not int or key not in schools or type(value) is not int
                   or not 0 <= value <= 999999 for key, value in limits.items())):
        raise Denied(tc.TARGET_ERROR)
    return {'xiuwei_limit': limits.copy()}


@dataclass(frozen=True)
class Proposal:
    source: bytes
    dest: bytes
    leader: bytes
    receiver: bytes
    expires: float
    members: tuple
    invite: bool
    sent: int


class RankedDummies(p11_team_dummy.Dummies):
    """Only the server timer can seal a trial. Partial snapshots never rank."""
    def __init__(self, manager):
        super().__init__(manager)
        self.finishing = {}

    async def _finish(self, room, manual):
        if manual or not room.stat['time_limit']:
            return await super()._finish(room, manual)
        pid = pid_of(room.player)
        key = self._key(room.player, room.stat)
        school, pv, seconds = key
        if key not in self.best:
            app = self.world.app
            scores = await app.db.chat(xiuwei_rank.trial_scores, app.config.server_id,
                                       school, xiuwei_rank.DUMMY_MODES[seconds, pv])
            self.best.setdefault(key, {app.codec.wire(k): v for k, v in scores.items()})
        self.finishing[pid] = school, room.stat
        try:
            await super()._finish(room, manual)
        finally:
            self.finishing.pop(pid, None)


class Manager:
    def __init__(self, world, *, clock=time.time):
        self.world, self.book, self.clock = world, world.teams, clock
        self.follows, self.recalls, self.merges = {}, {}, {}
        self.replies = defaultdict(deque)
        self.spar = p11_spar.Sparring(self)
        self.dummy = RankedDummies(self)
        self.stats = p11_team_stats.Statistics(self)

    def send(self, pid, name, *args):
        if pid in self.book.connections:
            self.replies[pid].append((name, args))

    async def commit(self, player, mutate):
        def edit(data):
            mutate(data)
            return b'p11_team'

        trial = self.dummy.finishing.get(pid_of(player))

        def save(db, entity, saved):
            xiuwei_rank.save_trial(db, entity, *trial)

        receipt = await self.world.change_locked(player, uuid4().hex, edit,
                                                 extra_commit=save if trial else None)
        await self.world.app.db.delivered(receipt)
        await self.world.flush_owner(player)

    def project(self, pid, snapshot):
        """Called on a fresh Teams.send projection. Never edit group-owned nested objects."""
        tid, leader = snapshot['team_id'], snapshot['leader_id']
        for uid, profile in list(snapshot['players_base'].items()):
            if self.follows.get(uid) == (tid, leader):
                snapshot['players_base'][uid] = dict(profile, follow=1)
        if leader != pid:
            return
        apply = snapshot['apply_data']
        for proposal in self.merges.values():
            if (proposal.invite or proposal.dest != tid or proposal.receiver != pid
                    or not self._current(proposal)):
                continue
            src = self.book.groups[proposal.source]
            details = dict(leader_id=src.leader, tid=src.tid, members=[
                dict(pid=k, hostnum=src.profiles[k]['hostnum']) for k in src.slots if k])
            apply[src.leader] = dict(public(src.profiles[src.leader]), time=proposal.sent,
                                     team_info=details)
            apply['ids'].append(src.leader)

    def _current(self, proposal):
        a, b = self.book.groups.get(proposal.source), self.book.groups.get(proposal.dest)
        return bool(a and b and (a.leader, b.leader) == (proposal.leader, proposal.receiver)
                    and proposal.members == (tuple(a.slots), tuple(b.slots))
                    and proposal.expires > self.book.clock())

    def _expire(self, offline=None):
        for key, proposal in list(self.merges.items()):
            if (offline is not None and any(offline in slot for slot in proposal.members)
                    or not self._current(proposal)):
                del self.merges[key]
                if not proposal.invite:
                    self.book.send(proposal.receiver, event(Event.REMOVE_REQUESTS), refresh=True)
        for pid, (tid, leader, deadline) in list(self.recalls.items()):
            team = self.book.by_member.get(pid)
            if (not team or (team.tid, team.leader) != (tid, leader) or offline in (pid, leader)
                    or self.book.clock() >= deadline):
                del self.recalls[pid]
        for pid, pair in list(self.follows.items()):
            team = self.book.by_member.get(pid)
            if (not team or (team.tid, team.leader) != pair or offline in (pid, pair[1])
                    or pair[1] not in self.book.connections):
                self.stop(pid, forced=True)

    def offline(self, player):
        pid = pid_of(player)
        self._expire(pid)
        self.spar.offline(player)
        self.dummy.offline(player)
        self.stats.offline(pid)
        self.replies.pop(pid, None)

    def stop(self, pid, forced):
        pair = self.follows.pop(pid, None)
        if not pair:
            return
        self.book.send(pid, event(24), refresh=True)
        team = self.book.groups.get(pair[0])
        if team:
            nickname = team.profiles.get(pid, {}).get('nickname', '')
            self.book.broadcast(team, event(25, pid=pid, nickname=nickname, forced=forced), exclude=pid)

    def jump(self, player, number, data):
        """Server-validated jump only. Do not forward arbitrary inbound dictionaries."""
        leader = pid_of(player)
        team = self.book.by_member.get(leader)
        if team and team.leader == leader:
            for pid in team.profiles:
                if self.follows.get(pid) == (team.tid, leader):
                    self.send(pid, 'team_leader_jump', number, data)

    def schedule(self, pid):
        team = self.book.by_member.get(pid)
        if not team or team.leader != pid or not team.base.get('auto') or not team.applications:
            return
        self.book.expire(self.book.clock())
        request = Request(self, pid)
        try:
            request.ready(pid, public_only=True)
        except Denied:
            return
        for uid in list(team.applications):
            if b'' not in team.slots:
                break
            try:
                request.available(uid, team)
                request.ready(uid, public_only=True)
                _fit(team, self.book.profile(uid))
                if any(self.book.blocked(uid, member) for member in team.profiles):
                    continue
            except Denied:
                continue
            self.book.join(team, uid, Event.APPLIED)
            self.book.broadcast(team, event(15, pid=uid))

    def hit(self, player, actor, actual, skill_id=0, *, critical=False, blocked=False):
        self.stats.record(player, actor, actual, skill_id, 'damage', critical, blocked)
        self.dummy.record(player, actor, actual, skill_id, False, critical, blocked)

    def taken(self, player, actor, actual, skill_id=0):
        self.stats.record(player, actor, actual, skill_id, 'taken_damage')

    def heal(self, healer, ally, restored, skill_id=0):
        self.stats.record(healer, ally.actor, restored, skill_id, 'heal')
        self.stats.record(ally, healer.actor, restored, skill_id, 'taken_heal')
        self.dummy.record(healer, ally.actor, restored, skill_id, True)

    def clear_self(self, player):
        self.stats.clear(pid_of(player), notified=True)

    async def deliver(self, player):
        pid = pid_of(player)
        if self.book.active(pid) is not player:
            return
        async with movement_delivery(player.session):
            await self.book.deliver_locked(player)
            queue = self.replies.get(pid)
            while queue and self.book.active(pid) is player:
                name, args = queue.popleft()
                await player.session.reply(name, *args)

    async def tick_locked(self, player):
        pid = pid_of(player)
        if self.book.active(pid) is not player:
            return
        self._expire()
        self.schedule(pid)
        await self.spar.tick_locked(player)
        await self.stats.tick_locked(player)
        await self.dummy.tick_locked(player)
        if self.replies.get(pid):
            await self.deliver(player)

    def request_player(self, session, *, pending_dummy=False):
        """Only a room owner may queue a start or leave before landing."""
        pid = session.entity.wire_id
        player = self.book.active(pid)
        if player is not None:
            return player if player.session is session else None
        if pending_dummy and (connection := self.book.connections.get(pid)):
            player = connection.player
            if (player.session is session and session.state == 'IN_GAME' and player.pending
                    and session.char is not None
                    and pid_of(player) == pid and player.actor.body.id == session.char.id
                    and session.app.space.occupants.get(session.char.id) is session.char
                    and self.world.players.get(player.actor.guid) is player
                    and self.dummy.instance_for_player(player) is not None):
                return player

    async def request(self, session, name, args):
        pid = session.entity.wire_id
        start = name == 'rpc_dummy_stat_start'
        player = self.request_player(session, pending_dummy=start)
        if player is None:
            return
        async with player.lock:
            if self.request_player(session, pending_dummy=start) is not player:
                return
            if start and player.pending:
                self.dummy.defer_start(player, args)
                return
            self._expire()
            if name in CALLS:
                req = Request(self, pid)
                try:
                    getattr(req, name)(*args)
                    if req.destination is not None:
                        await req.travel(player)
                except Denied as exc:
                    self.book.send(pid, event(CALLS[name][1], exc.error, **req.details))
                except MoveError:
                    self.book.send(pid, event(CALLS[name][1], 1006))
            elif name in p11_spar.CALLS:
                await self.spar.request(player, name, args)
            elif name in p11_team_stats.CALLS:
                await self.stats.request(player, name, args)
            elif name in p11_team_dummy.CALLS:
                await self.dummy.request(player, name, args)
            await self.deliver(player)


class Request(Requests):
    def __init__(self, manager, pid):
        super().__init__(manager.book, pid)
        self.manager, self.world = manager, manager.world
        self.details, self.destination, self.recalled = {}, None, False

    def ready(self, pid, *, public_only=False):
        if not (player := self.book.active(pid)):
            raise Denied(tc.OFFLINE)
        if player.combat.dead or owner(player, 'attr')['HP'] <= 0:
            raise Denied(tc.DEAD)
        if self.manager.spar.battles.get(pid):
            raise Denied(18)
        if player.combat.in_battle:
            raise Denied(15)
        if public_only and not ordinary(self.world, player):
            raise Denied(1006)
        return player

    def team_set_target_and_level(self, target, auto, low, high, schools, extra):
        team = self.group(leader=True)
        target = integer(target)
        minimum, maximum = tc.target_limits(self.tw, target, len(team.slots))
        if (type(low) is not int or type(high) is not int or not minimum <= low <= high <= maximum
                or type(schools) is not list or len(schools) > len(self.tw.rows['school_show'])
                or not all(type(s) is int and s in self.tw.rows['school_show'] for s in schools)
                or len(set(schools)) != len(schools)):
            raise Denied(tc.TARGET_ERROR)
        if target and len(team.profiles) > self.tw.get('team_task', target).get('team_max_num', len(team.slots)):
            raise Denied(tc.FULL)
        if any(not low <= p['level'] <= high for p in team.profiles.values()):
            raise Denied(tc.LEVEL)
        team.base = dict(target=target, auto=_flag(auto), min_lv=low, max_lv=high,
                         limit_school=schools.copy(), target_addition_info=_extra(self.tw, extra))
        self.book.broadcast(team, event(Event.TARGET))

    def team_set_advance_conf(self, extra):
        team = self.group(leader=True)
        team.base = dict(team.base, target_addition_info=_extra(self.tw, extra))
        self.book.broadcast(team, event(Event.TARGET))

    def team_check_leader_in_safe_area(self):
        team = self.group()
        if not (leader := self.book.active(team.leader)):
            raise Denied(tc.OFFLINE)
        area = self.manager.spar.area(leader)
        if area is None:
            raise Denied(1006)
        self.manager.send(self.pid, 'team_check_leader_in_safe_area', area.safe)

    def _follow(self, *, recall=False):
        team = self.group()
        if self.pid == team.leader:
            raise Denied(tc.SELF_ERROR)
        leader, player = self.ready(team.leader), self.ready(self.pid)
        if self.book.blocked(team.leader, self.pid):
            raise Denied(tc.FORBIDDEN)
        first, second = self.book.profile(team.leader), self.book.profile(self.pid)
        same = first['space_id'] == second['space_id'] and first['space_no'] == second['space_no']
        if not same and not (recall and ordinary(self.world, leader) and ordinary(self.world, player)):
            raise Denied(1006)
        if not same and player.actor.body.level < self.tw.get('scene_info', first['space_no']).get('level_min', 0):
            raise Denied(tc.LEVEL)
        return team, leader, player

    def _start(self, team, leader, player):
        self.manager.follows[self.pid] = team.tid, team.leader
        direct = leader.actor.guid in player.view.members
        self.book.send(self.pid, event(19, pid=team.leader, nickname=team.profiles[team.leader]['nickname'],
                                      pos=list(leader.actor.body.position), direct=direct), refresh=True)
        self.book.broadcast(team, event(23, pid=self.pid), exclude=self.pid)

    def team_follow(self):
        if self.pid in self.manager.follows:
            raise Denied(1005)
        self._start(*self._follow())

    def team_stop_follow(self):
        self.group()
        if self.pid not in self.manager.follows:
            raise Denied(tc.TARGET_ERROR)
        self.manager.stop(self.pid, forced=False)

    def team_stop_all_follow_state(self):
        team = self.group(leader=True)
        for pid in team.profiles:
            self.manager.stop(pid, forced=True)
        self.book.send(self.pid, event(31), refresh=True)

    def team_set_to_leader(self):
        team, leader, player = self._follow()
        if (self.manager.follows.get(self.pid) != (team.tid, team.leader)
                or not ordinary(self.world, player) or not ordinary(self.world, leader)
                or math.dist(leader.actor.body.position, player.actor.body.position)
                < self.book.rules['teleport_distance']):
            raise Denied(1006)
        self.destination = leader

    def _recall(self, team, pid):
        if pid == self.pid:
            raise Denied(tc.SELF_ERROR)
        if pid not in team.profiles:
            raise Denied(tc.NOT_MEMBER)
        self.details = dict(nickname=team.profiles[pid]['nickname'])
        leader = self.ready(self.pid, public_only=True)
        self.ready(pid, public_only=True)
        if self.book.blocked(self.pid, pid):
            raise Denied(tc.FORBIDDEN)
        if pid in self.manager.recalls:
            raise Denied(108313)
        if pid in self.manager.follows:
            raise Denied(1005)
        area = self.manager.spar.area(leader)
        if area is None:
            raise Denied(1006)
        self.manager.recalls[pid] = (team.tid, self.pid, self.now + self.book.rules['recall_time'])
        self.book.send(pid, event(3004, pid=self.pid, nickname=team.profiles[self.pid]['nickname'],
                                  leader_in_safe_area=area.safe))
        self.book.send(self.pid, event(1004, pid=pid, **self.details))

    def team_recall(self, pid):
        self._recall(self.group(leader=True), _id(pid))

    def team_recall_all(self):
        team = self.group(leader=True)
        if len(team.profiles) == 1:
            raise Denied(tc.NOT_MEMBER)
        for pid in team.profiles:
            if pid != self.pid:
                try:
                    self._recall(team, pid)
                except Denied as exc:
                    self.book.send(self.pid, event(1004, exc.error, pid=pid, **self.details))

    def team_deal_recall(self, accept):
        accept = bool(_flag(accept))
        team = self.group()
        offer = self.manager.recalls.get(self.pid)
        if not offer or offer[:2] != (team.tid, team.leader):
            raise Denied(tc.NO_INVITE)
        if accept:
            _, self.destination, _ = self._follow(recall=True)
            if not ordinary(self.world, self.destination) or not ordinary(self.world, self.book.active(self.pid)):
                raise Denied(1006)
        del self.manager.recalls[self.pid]
        if accept:
            self.recalled = True
        else:
            self._confirm_recall(team, False)

    def _confirm_recall(self, team, accept):
        self.book.send(team.leader, event(3006, nickname=team.profiles[self.pid]['nickname'], accept=accept))
        self.book.send(self.pid, event(1006, accept=accept))

    async def travel(self, player):
        leader, team = self.destination, self.group()
        body = leader.actor.body
        if (body.spaceno != player.actor.body.spaceno
                or math.dist(body.position, player.actor.body.position) >= self.book.rules['teleport_distance']):
            await self.world.visits.story_transfer(player, body.spaceno, tuple(body.position),
                                                   body.yaw, 'team_recall')
        if (self.book.by_member.get(self.pid) is team and team.leader == pid_of(leader)
                and self.book.active(team.leader) is leader):
            if self.recalled:
                self._confirm_recall(team, True)
            self._start(team, leader, player)

    def _validate(self, src, dest):
        if src is dest:
            raise Denied(162071)
        maximum = self.tw.rows['team_task'].get(dest.base['target'], {}).get('team_max_num', len(dest.slots))
        if len(src.profiles) + len(dest.profiles) > min(len(dest.slots), maximum):
            raise Denied(162070)
        for pid in (*src.profiles, *dest.profiles):
            self.ready(pid, public_only=True)
            if pid in src.profiles:
                _fit(dest, self.book.profile(pid))
                if any(self.book.blocked(pid, peer) for peer in dest.profiles):
                    raise Denied(tc.FORBIDDEN)

    def _offer(self, src, dest, invite):
        self._validate(src, dest)
        key = (src.tid, dest.tid, invite)
        if key in self.manager.merges:
            raise Denied(tc.DUPLICATE)
        ttl = self.book.rules['invite_time' if invite else 'apply_time']
        self.manager.merges[key] = Proposal(src.tid, dest.tid, src.leader, dest.leader,
                                            self.now + ttl, (tuple(src.slots), tuple(dest.slots)),
                                            invite, int(self.manager.clock()))
        if invite:
            info = dict(public(dest.profiles[dest.leader]), tid=dest.tid, target=dest.base['target'],
                        time=int(self.manager.clock()))
            self.book.send(dest.leader, event(1010, to_pid=src.leader))
            self.book.send(src.leader, event(3010, invite=info, hostnum=self.host))
        else:
            self.book.send(src.leader, event(45, team_id=dest.tid))
            self.book.send(dest.leader, event(2045, pid=src.leader), refresh=True)

    def team_apply_merge(self, tid, target, cross):
        local(cross, self.host)
        dest = self.find(tid)
        if integer(target) not in (0, dest.base['target']):
            raise Denied(tc.TARGET_ERROR)
        self._offer(self.group(leader=True), dest, False)

    def team_invite_merge(self, pid, host):
        if type(host) is not int or host != self.host:
            raise Denied(tc.TARGET_ERROR)
        src = self.book.by_member.get(_id(pid))
        if not src or src.leader != pid:
            raise Denied(162071)
        self._offer(src, self.group(leader=True), True)

    def team_deal_merge_apply(self, tid, opt):
        self._answer(self.find(tid), self.group(leader=True), opt, False)

    def team_deal_invite_merge(self, pid, opt, cross):
        local(cross, self.host)
        dest = self.book.by_member.get(_id(pid))
        if not dest or dest.leader != pid:
            raise Denied(tc.NO_INVITE)
        self._answer(self.group(leader=True), dest, opt, True)

    def _answer(self, src, dest, opt, invite):
        op = operation(opt)
        key = (src.tid, dest.tid, invite)
        proposal = self.manager.merges.get(key)
        if not proposal or not self.manager._current(proposal):
            raise Denied(tc.NO_INVITE)
        if op == tc.ACCEPT:
            self._validate(src, dest)
        del self.manager.merges[key]
        if invite:
            self.book.send(src.leader, event(1011, pid=dest.leader, opt=str(op)))
            self.book.send(dest.leader, event(3011, pid=src.leader, opt=str(op),
                                              nickname=src.profiles[src.leader]['nickname']))
        else:
            self.book.send(dest.leader, event(46, tid=src.tid, opt=str(op)), refresh=True)
        if op != tc.ACCEPT:
            return
        # Preflight the entire move. Do not expose a half-merged party to a member's queue.
        moved = [k for k in src.slots if k]
        for pid in moved:
            self.book.clear_requests(pid)
            self.manager.follows.pop(pid, None)
            self.manager.recalls.pop(pid, None)
            self.book.by_member[pid] = dest
            dest.slots[dest.slots.index(b'')] = pid
            dest.profiles[pid] = self.book.profile(pid)
        del self.book.groups[src.tid]
        self.manager._expire()
        number = 48 if invite else 47
        for pid in dest.profiles:
            if pid in moved:
                self.book.send(pid, event(number, tid=dest.tid), refresh=True)
            else:
                self.book.send(pid, *(event(number + 2000, pid=uid, nickname=dest.profiles[uid]['nickname'])
                                      for uid in moved), refresh=True)
