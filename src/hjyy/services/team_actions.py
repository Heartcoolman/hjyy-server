"""Validated requests from TeamHandler and TeamInviteHandler."""
import time

from hjyy.sync.schema import View
from . import team_contract as tc
from .movement import MoveError, movement_delivery
from .team_contract import Denied, Event, integer, local, operation
from .teams import event, public


def _id(value):
    if type(value) is not bytes or not value:
        raise Denied(tc.TARGET_ERROR)
    return value


def _capacity(value):
    if type(value) is not int or value not in tc.SIZES:
        raise Denied(tc.INVALID_CAPACITY)
    return value


def _has_team_task(world, player):
    tasks = player.actor.properties.snapshot_root('tasks_data', View.OWNER)
    return any(world.tw.get('tasks', row['No']).get('sync_task')
               for key, row in tasks.items() if key != 'current_task_id' and 'No' in row)


class Requests:
    def __init__(self, directory, pid):
        self.book = directory
        self.tw = directory.world.tw
        self.host = directory.world.app.config.server_id
        self.pid = pid
        self.now = directory.clock()
        self.removed = []  # members this request took out of a team

    def group(self, *, leader=False):
        team = self.book.by_member.get(self.pid)
        if not team:
            raise Denied(tc.NO_TEAM)
        if leader and team.leader != self.pid:
            raise Denied(tc.NOT_LEADER)
        return team

    def find(self, tid):
        team = self.book.groups.get(_id(tid))
        if not team or self.book.blocked(self.pid, team.leader):
            raise Denied(tc.NO_TEAM)
        return team

    def available(self, pid, team=None):
        if not (player := self.book.active(pid)):
            raise Denied(tc.OFFLINE)
        if pid in self.book.by_member:
            raise Denied(tc.ALREADY_JOINED if pid == self.pid else tc.HAS_TEAM)
        if player.combat.dead or player.actor.properties.snapshot_root('attr', View.OWNER)['HP'] <= 0:
            raise Denied(tc.DEAD)
        if team:
            self.room(team)
            if self.book.blocked(pid, team.leader):
                raise Denied(tc.FORBIDDEN)
            low, high = team.base['min_lv'], team.base['max_lv']
        else:
            low, high = self.book.rules['join_team_level']
        if not low <= player.actor.body.level <= high:
            raise Denied(tc.LEVEL)
        return player

    def room(self, team):
        target = self.tw.rows['team_task'].get(team.base['target'], {})
        if (b'' not in team.slots
                or len(team.profiles) >= target.get('team_max_num', len(team.slots))):
            raise Denied(tc.FULL)

    def team_create(self, capacity):
        if self.pid in self.book.by_member:
            raise Denied(tc.HAS_TEAM)
        player = self.available(self.pid)
        if _capacity(capacity) > 5 and _has_team_task(self.book.world, player):
            raise Denied(tc.HAS_TASK)
        self.book.create(self.pid, capacity)

    def team_find_recommend_players(self, target, low, high):
        team = self.group(leader=True)
        if (integer(target) != team.base['target'] or type(low) is not int or type(high) is not int
                or not team.base['min_lv'] <= low <= high <= team.base['max_lv']):
            raise Denied(tc.TARGET_ERROR)
        players = []
        for pid in self.book.connections:
            try:
                player = self.available(pid, team)
            except Denied:
                continue
            if low <= player.actor.body.level <= high:
                players.append(public(self.book.profile(pid)))
        self.book.send(self.pid, event(Event.RECOMMEND, players=players))

    def team_invite(self, pid, host):
        team = self.group()
        if type(host) is not int or host != self.host:
            raise Denied(tc.TARGET_ERROR)
        if _id(pid) == self.pid:
            raise Denied(tc.SELF_ERROR)
        self.available(pid, team)
        if self.book.blocked(self.pid, pid):
            raise Denied(tc.FORBIDDEN)
        pending = self.book.invitations
        if (self.pid, pid) in pending:
            raise Denied(tc.DUPLICATE)
        # TeamInviteHandler.__init__:13 uses a three-item receiver list.
        if sum(recipient == pid for _, recipient in pending) >= 3:
            raise Denied(tc.RECEIVER_FULL)
        pending[self.pid, pid] = team.tid, self.now + self.book.rules['invite_time']
        invite = dict(public(team.profiles[self.pid]), target=team.base['target'], time=int(time.time()))
        self.book.send(self.pid, event(Event.INVITE, to_pid=pid))
        self.book.send(pid, event(Event.INVITE.notify, invite=invite, hostnum=self.host))

    def team_deal_invite(self, inviter, opt, cross):
        local(cross, self.host)
        op = operation(opt)
        key = (_id(inviter), self.pid)
        invite = self.book.invitations.get(key)
        team = self.book.by_member.get(inviter)
        if not invite or not team or invite[0] != team.tid:
            raise Denied(tc.NO_INVITE)
        if invite[1] <= self.now:
            del self.book.invitations[key]
            raise Denied(tc.EXPIRED)
        if op == tc.ACCEPT:
            if not self.book.active(inviter) or self.book.blocked(self.pid, inviter):
                raise Denied(tc.FORBIDDEN)
            self.available(self.pid, team)
        del self.book.invitations[key]
        # The responder is still outside the roster when the leader sees this event.
        name = self.book.profile(self.pid)['nickname']
        self.book.send(self.pid, event(Event.DEAL_INVITE, pid=inviter, opt=str(op)))
        self.book.send(inviter, event(Event.DEAL_INVITE.notify, pid=self.pid,
                                      opt=str(op), nickname=name))
        if op == tc.ACCEPT:
            self.book.join(team, self.pid, Event.ACCEPT)

    def team_find_teams(self, target):
        target = integer(target)
        if target and target not in self.tw.rows['team_task']:
            raise Denied(tc.NO_TARGET)
        found = []
        for team in self.book.groups.values():
            if (target and target != team.base['target']
                    or self.book.blocked(self.pid, team.leader)):
                continue
            try:
                self.room(team)
            except Denied:
                continue
            found.append(team.listing())
            if len(found) == self.book.rules['find_teams_limit']:
                break
        self.book.send(self.pid, event(Event.LIST, team_list=found))

    def team_find_team_data(self, tid):
        self.book.send(self.pid, event(Event.FIND, **self.find(tid).listing()))

    def rpc_fetch_team_detail(self, tid, cross):
        local(cross, self.host)
        self.book.send(self.pid, event(Event.DETAIL, **self.find(tid).listing()))

    def team_apply(self, tid, target, cross):
        local(cross, self.host)
        team = self.find(tid)
        if integer(target) not in (0, team.base['target']):
            raise Denied(tc.TARGET_ERROR)
        # TeamHandler:259,305,311. SERVER_DRAFT_POLICY: the directory
        # outlives a dropped leader. Only the returning leader can approve
        # an unexpired request. No implicit join or offline auto-accept.
        self.available(self.pid, team)
        if self.pid in team.applications:
            raise Denied(tc.APPLIED)
        info = dict(public(self.book.profile(self.pid)), time=int(time.time()))
        team.applications[self.pid] = self.now + self.book.rules['apply_time'], info
        self.book.send(self.pid, event(Event.APPLY, tid=tid))
        self.book.send(team.leader, event(Event.APPLY.notify, pid=self.pid), refresh=True)

    def team_apply_teams(self, tids, crosses, target):
        if (type(tids) is not list or not 0 < len(tids) <= self.book.rules['find_teams_limit']
                or type(crosses) is not list or len(crosses) not in (0, len(tids))
                or not all(type(tid) is bytes for tid in tids) or len(set(tids)) != len(tids)):
            raise Denied(tc.TARGET_ERROR)
        for extra in crosses:
            local(extra, self.host)
        for tid in tids:
            try:
                self.team_apply(tid, target, {})
            except Denied as exc:
                self.book.send(self.pid, event(Event.APPLY, exc.error, tid=tid))

    def team_deal_apply(self, pid, opt):
        team = self.group(leader=True)
        op = operation(opt)
        request = team.applications.get(_id(pid))
        if not request or request[0] <= self.now:
            raise Denied(tc.APPLY_OUT)
        if op == tc.ACCEPT:
            self.available(pid, team)
        del team.applications[pid]
        self.book.send(self.pid, event(Event.DEAL_APPLY, pid=pid, opt=str(op)), refresh=op == tc.REJECT)
        if op == tc.ACCEPT:
            self.book.join(team, pid, Event.APPLIED)

    def team_clear_applys(self):
        team = self.group(leader=True)
        team.applications.clear()
        self.book.send(self.pid, event(Event.CLEAR), refresh=True)

    def team_change_leader(self, pid):
        team = self.group(leader=True)
        if _id(pid) not in team.profiles:
            raise Denied(tc.NOT_MEMBER)
        if pid == self.pid:
            raise Denied(tc.SELF_ERROR)
        if not self.book.active(pid):
            raise Denied(tc.OFFLINE)
        team.commands.marks.clear()
        team.leader = pid
        self.book.broadcast(team, event(Event.LEADER, pid=pid))

    def team_leave(self):
        team = self.group()
        if self.book.active(self.pid).combat.in_battle:
            raise Denied(tc.LEAVE_IN_BATTLE)
        self.book.leave(team, self.pid, Event.LEAVE)
        self.removed.append(self.pid)

    def team_kick(self, pid):
        team = self.group(leader=True)
        if _id(pid) not in team.profiles:
            raise Denied(tc.NOT_MEMBER)
        if pid == self.pid:
            raise Denied(tc.SELF_ERROR)
        self.book.leave(team, pid, Event.KICK)
        self.removed.append(pid)

    def team_change_capacity(self, capacity):
        team = self.group(leader=True)
        if _capacity(capacity) == len(team.slots):
            raise Denied(tc.INVALID_CAPACITY)
        if len(team.profiles) > capacity:
            raise Denied(tc.TOO_MANY)
        if capacity > 5 and _has_team_task(self.book.world, self.book.active(self.pid)):
            raise Denied(tc.HAS_TASK)
        ordered = [pid for pid in team.slots if pid]
        team.slots = ordered + [b''] * (capacity - len(ordered))
        # LeaderState._try_change_target:447 clears an incompatible goal.
        target = self.tw.rows['team_task'].get(team.base['target'])
        if target and 5 * (1 + target.get('need_team_type', 0)) != capacity:
            low, high = self.book.rules['join_team_level']
            team.base = dict(target=0, min_lv=low, max_lv=high, auto=0)
        self.book.broadcast(team, event(Event.CAPACITY, capacity=capacity))

    def team_change_member_pos(self, first, second):
        team = self.group(leader=True)
        slots = team.slots
        if (first == second or any(type(n) is not int or not 0 <= n < len(slots)
                                   for n in (first, second))):
            raise Denied(tc.INVALID_POS)
        slots[first], slots[second] = slots[second], slots[first]
        self.book.broadcast(team, event(Event.SWAP))

    def team_set_member_pos(self, slots):
        team = self.group(leader=True)
        if (type(slots) is not list or len(slots) != len(team.slots)
                or not all(type(pid) is bytes for pid in slots) or sorted(slots) != sorted(team.slots)):
            raise Denied(tc.INVALID_PIDS)
        team.slots = slots.copy()
        self.book.broadcast(team, event(Event.REORDER))

    def team_set_base_conf(self, target, auto):
        team = self.group(leader=True)
        target = integer(target)
        low, high = tc.target_limits(self.tw, target, len(team.slots))
        if target and len(team.profiles) > self.tw.get('team_task', target).get('team_max_num', len(team.slots)):
            raise Denied(tc.FULL)
        if not all(low <= info['level'] <= high for info in team.profiles.values()):
            raise Denied(tc.LEVEL)
        team.base = dict(target=target, min_lv=low, max_lv=high, auto=operation(auto))
        self.book.broadcast(team, event(Event.TARGET))

    def team_set_auto_match(self, auto):
        team = self.group(leader=True)
        team.base = dict(team.base, auto=operation(auto))
        self.book.broadcast(team, event(Event.AUTO))

    def team_pull_member_position(self):
        link = self.book.connections[self.pid]
        link.watch_positions = True
        link.positions = None


ACTIONS = {name: getattr(Requests, name) for name in tc.CALLS}


async def _leave_dungeon(world, pid):
    """A player outside the team cannot stay in its instance: there is no way back out."""
    link = world.teams.connections.get(pid)
    if world.dungeons is None or link is None:  # offline: scenes are not persisted
        return
    try:
        await world.dungeons.exit_player(link.player.session, reason='dungeon_team_exit')
    except (ConnectionError, OSError, TimeoutError, MoveError, ValueError):
        # The kicked member's broken link must not fail the leader's request.
        link.player.session.log('protocol', event='dungeon_team_exit_failed')


async def handle(session, name, args):
    world, pid = session.app.world, session.entity.wire_id
    directory = world.teams
    player = directory.active(pid)
    if not player or player.session is not session:
        return
    request = None
    try:
        async with player.lock:
            if directory.active(pid) is not player:
                return
            request = Requests(directory, pid)
            if name != 'team_deal_invite':
                directory.expire(request.now)
            try:
                # homeland_lm_set:186,188 adds 'homeland_xiayuan'. Reject
                # before the ordinary two-argument check or invitation.
                if name == 'team_invite' and len(args) == 3:
                    raise Denied(tc.FORBIDDEN)
                # imp_gm.gm_to_all_client:424 sends $to_team(tid, '0')
                # without TeamHandler.apply's cross-server context.
                if name == 'team_apply' and len(args) == 2:
                    raise Denied(tc.FORBIDDEN)
                if name in ('team_invite', 'team_deal_invite'):
                    from .p12_combat_dungeon_gaps import check_invite
                    await check_invite(world, player, name, args)
                ACTIONS[name](request, *args)
            except Denied as exc:
                directory.send(pid, event(tc.CALLS[name][1], exc.error))
            async with movement_delivery(session):
                await directory.deliver_locked(player)
    finally:
        # The actor's lock is released: never hold two player locks at once.
        # The roster already changed, so run even if delivery to the actor failed.
        for removed in request.removed if request else ():
            await _leave_dungeon(world, removed)
