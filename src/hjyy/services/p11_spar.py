"""Consensual field sparring and protection. TW 63.1.1.79 server-only draft.

arena_service:163,174,197,212 -> arena_handler:46,55,68,73,81. E_GET_QIECUO_INVITE
receives {tid_type, nickname} and the decision is a boolean. arena_result:43
reads win/lose lists of pid/nickname/school/body_type/wei/win_num. The team
transfer reply in team_confirm:1239 is for arena entry, not a solo decision.
common/property_define/other_avatar/qiecuo:25 uses leitai[scene].area_list.
pvp_state_service:39..101 and imp_pvp_state:27..60 describe the mode and
protection flags. imp_safe_area:25,43,62,72 dispatches region transitions.
"""
from dataclasses import dataclass
import math

from hjyy.sync.p11_team import PVP, SAFE
from hjyy.sync.schema import View

SERVER_DRAFT_POLICY = {
    'area': 'XZ polygons include edges. Only consensual duels inside a leitai may cross safe zones. '
            'A type 5 perimeter is a warning area. Unknown private areas cannot be duel venues.',
    'spar': 'Only two consenting nearby solo players may spar in public. No arena points or loot. '
            'Use an HP overlay, as in lunjian_battle. Void on loss of visibility, team or map change.',
    'time': 'Use arena.battle_time as the local cap. Per-inviter limits use qiecuo_config.cd/max_num.',
    'protection': 'Attack mode is a preference, never authority to hit a nonparticipant.',
}
CALLS = {**{'pvp_state_set_' + key: 1 for key in PVP if key not in ('state', 'attack_mode')},
         'pvp_state_set_pvp_mode': 1, 'qiecuo_invite': 1, 'qiecuo_reply': 1,
         'arena_battle_end': 0}


def _pid(player):
    return player.actor.entity.wire_id


def _root(player, name):
    return player.actor.properties.snapshot_root(name, View.OWNER)


def _inside(position, points):
    if len(points) < 3:
        return False
    x, _, z = position
    inside = False
    ax, _, az = points[-1]
    for bx, _, bz in points:
        if ((x - ax) * (bz - az) == (z - az) * (bx - ax)
                and min(ax, bx) <= x <= max(ax, bx) and min(az, bz) <= z <= max(az, bz)):
            return True
        if (az > z) != (bz > z) and x < (bx - ax) * (z - az) / (bz - az) + ax:
            inside = not inside
        ax, az = bx, bz
    return inside


@dataclass(frozen=True)
class Zone:
    scene: int
    safe: bool = False
    region: int = 0
    name: str = ''
    related: int = -1


def locate(tw, scene, position):
    info = tw.rows['scene_info'].get(scene)
    if not info or len(position) != 3 or not all(math.isfinite(v) for v in position):
        return None
    regions = tw.rows.get(f'spaces.s{scene}.region', {})
    if info.get('space_type') != 0 and not regions:
        return None
    near = Zone(scene)
    for key, row in regions.items():
        kind = row.get('region_type')
        if kind not in (2, 5) or not _inside(position, row.get('region_coordinate', ())):
            continue
        if kind == 2:
            return Zone(scene, True, key, row.get('safe_name', ''))
        related = row.get('related_safe_area')
        if not related:
            related = next((i for i, r in regions.items() if r.get('region_type') == 2
                            and r.get('related_safe_area') == key), None)
        if related and regions.get(related, {}).get('region_type') == 2:
            near = Zone(scene, related=related)
    for row in tw.rows['safe_area'].values():
        if row['space_no'] == scene and row.get('shape_type') == 1:
            x, _, z = row['center']
            if math.hypot(position[0] - x, position[2] - z) <= row['radius']:
                return Zone(scene, True)
    return near


@dataclass
class Battle:
    players: dict
    scene: int
    deadline: float
    hp: dict
    maximum: dict
    profiles: dict
    ring: bool

    def vitals(self, player):
        pid = _pid(player)
        return self.hp[pid], self.maximum[pid]

    def heal(self, world, player, amount):
        # The caller may have awaited an effect commit. Do not apply a
        # late heal to a new match, a departed player or a defeated side.
        if battle_for(world, player) is self and world.p11_team.spar.valid(self):
            hp, maximum = self.vitals(player)
            if hp > 0 and amount > 0:
                self.hp[_pid(player)] = min(maximum, hp + amount)


def battle_for(world, player):
    manager = getattr(world, 'p11_team', None)
    if manager is None or player is None:
        return None
    pid = _pid(player)
    battle = manager.spar.battles.get(pid)
    if battle and battle.players[pid] is player:
        return battle


def can_damage(world, attacker, target):
    battle = battle_for(world, attacker)
    return bool(battle and attacker is not target and battle_for(world, target) is battle
                and world.p11_team.spar.valid(battle))


def apply_damage(world, attacker, target, amount, *, skill_id=0, critical=False, blocked=False,
                 now=None, effects=None, pools=None):
    """Invoked after normal skill, cooldown, target and hit-point validation, without awaiting."""
    if type(amount) is not int or amount <= 0 or not can_damage(world, attacker, target):
        return None
    manager = world.p11_team
    battle, pid = battle_for(world, attacker), _pid(target)
    from .battle_hits import Hit, duel_impact
    impact = duel_impact(world, battle, target, Hit(amount, critical, blocked, False),
                         now=now, effects=effects, pools=pools)
    battle.hp[pid] = impact.hp
    if impact.changed:
        manager.hit(attacker, target.actor, impact.changed, skill_id, critical=critical, blocked=blocked)
        manager.taken(target, attacker.actor, impact.changed, skill_id)
    if not battle.hp[pid]:
        from .lunjian_battle import terminal_hit
        terminal_hit((attacker, target), target)
        manager.spar.finish(battle, winner=_pid(attacker))
    return dict(hp=battle.hp[pid], hp_max=battle.maximum[pid], dead=not battle.hp[pid], hit=impact.hit)


class Sparring:
    def __init__(self, manager):
        self.manager, self.book, self.world = manager, manager.book, manager.world
        self.zones, self.battles, self.offers = {}, {}, {}
        self.leaves = {}

    def area(self, player):
        body = player.actor.body
        return locate(self.world.tw, body.spaceno, body.position)

    def protected(self, player):
        area = self.area(player)
        if area is None or area.safe:
            return True
        pid = _pid(player)
        old = self.zones.get(pid)
        if old and old.safe:
            return True
        state = _root(player, 'safe_area')
        stamp, reason = self.leaves.get(pid, (state['leave_time'], state.get('leave_type', 0)))
        config = self.world.tw.get('safe_area_config', 1)
        duration = config['protect_time_scene' if reason else 'protect_time']
        return bool(stamp and self.manager.clock() < stamp + duration)

    def _transition(self, player):
        pid = _pid(player)
        old = self.zones.get(pid)
        area = self.area(player) or Zone(player.actor.body.spaceno)
        if old == area:
            return None
        send = self.manager.send
        if old and old.related >= 0 and old.related != area.related:
            send(pid, 'safe_area_rpc_leave_safe_area_peripheral', {'enter_safe_area': area.safe})
        if old and old.safe and not area.safe:
            self.leaves[pid] = int(self.manager.clock()), int(area.scene != old.scene)
            if old.name:
                send(pid, 'safe_area_rpc_leave_safe_area', old.name)
        if area.safe and area.region and (not old or not old.safe or area.region != old.region):
            send(pid, 'safe_area_rpc_enter_safe_area', area.region)
        if area.related >= 0 and (not old or area.related != old.related):
            send(pid, 'safe_area_rpc_enter_safe_area_peripheral',
                 dict(related_safe_area=area.related, from_safe_area=bool(old and old.safe)))
        self.zones[pid] = area
        current = _root(player, 'safe_area')
        leave, reason = self.leaves.get(pid, (current['leave_time'], current['leave_type']))
        updated = dict(SAFE, in_safe_area=area.safe, in_safe_area_peripheral=area.related >= 0,
                       peripheral_related_safe_area=area.related, leave_time=leave, leave_type=reason)
        return updated if updated != current else None

    def _event(self, pid, number, error=1, **data):
        self.manager.send(pid, 'arena_do_event', dict(event=number, errcode=error, data=data))

    def _ring(self, player):
        body = player.actor.body
        points = self.world.tw.rows['leitai'].get(body.spaceno, {}).get('area_list', ())
        return _inside(body.position, points)

    def _check(self, first, second, *, start=False):
        from .p11_team import ordinary
        a, b = _pid(first), _pid(second)
        if a == b or self.book.active(a) is not first or self.book.active(b) is not second:
            return 9
        if self.book.blocked(a, b):
            return 18
        if a in self.book.by_member or b in self.book.by_member:
            if self.book.by_member.get(a) is self.book.by_member.get(b):
                return 10
            return 14 if a in self.book.by_member else 15
        from .visits import occupied
        if start and (a in self.battles or b in self.battles):
            return 7 if a in self.battles else 8
        if start and any(occupied(self.world, p) for p in (first, second)):
            return 9
        if any(not ordinary(self.world, p) or p.combat.dead or _root(p, 'attr')['HP'] <= 0
               or (start and p.combat.in_battle) for p in (first, second)):
            return 9
        ring = self._ring(first)
        if (first.actor.body.spaceno != second.actor.body.spaceno
                or getattr(first.view.members.get(second.actor.guid), 'actor', None) is not second.actor
                or getattr(second.view.members.get(first.actor.guid), 'actor', None) is not first.actor
                or ring != self._ring(second)):
            return 11
        # ArenaService:539 and ArenaProp:28 use leitai[scene].area_list.
        # The entire Jinling ring is inside spaces.s7.region[18]. Keep the
        # normal safe-area state intact, including for everyone watching.
        if not ring and (self.protected(first) or self.protected(second)):
            return 11
        gid = _root(first, 'guild').get('gid')
        if (gid and gid == _root(second, 'guild').get('gid')
                and any(_root(p, 'pvp_state').get('guild_protection') for p in (first, second))):
            return 10
        return 1

    def valid(self, battle):
        if self.manager.clock() >= battle.deadline:
            return False
        first, second = battle.players.values()
        return (first.actor.body.spaceno == battle.scene and self._ring(first) == battle.ring
                and self._check(first, second) == 1)

    def finish(self, battle, *, winner=None):
        if not all(self.battles.get(uid) is battle for uid in battle.players):
            return
        for uid in battle.players:
            del self.battles[uid]
        if winner is None:
            for uid in battle.players:
                self._event(uid, 29, 6)
            return
        result = {'win': [], 'lose': []}
        for uid, info in battle.profiles.items():
            result['win' if uid == winner else 'lose'].append(dict(
                pid=uid, nickname=info['nickname'], school=info['school'], body_type=info['body_type'],
                wei=info['XIUWEI'], win_num=int(uid == winner)))
        for uid in battle.players:
            self._event(uid, 29, **result)

    def _expire(self, offline=None):
        for target, (source, until) in list(self.offers.items()):
            if self.manager.clock() >= until or offline in (source, target):
                del self.offers[target]
                self._event(source, 28, 3)
                self._event(target, 28, 3)

    def offline(self, player):
        pid = _pid(player)
        self._expire(pid)
        if battle := self.battles.get(pid):
            self.finish(battle)
        self.zones.pop(pid, None)
        self.leaves.pop(pid, None)

    async def _invite(self, player, uid):
        pid, now = _pid(player), int(self.manager.clock())
        target = type(uid) is bytes and self.book.active(uid)
        if not target:
            return self._event(pid, 26, 9)
        result = self._check(player, target, start=True)
        if result != 1:
            return self._event(pid, 26, result)
        config = self.world.tw.get('qiecuo_config', 1)
        cd = {k: expiry for k, expiry in _root(player, 'qiecuo')['cd_dict'].items() if expiry > now}
        if uid in cd or uid in self.offers or pid in self.offers:
            return self._event(pid, 26, 19)
        if len(cd) >= config['max_num'] or any(o[0] in (pid, uid) for o in self.offers.values()):
            return self._event(pid, 26, 20)
        cd[uid] = now + config['cd']
        self.offers[uid] = pid, now + self.world.tw.get('arena', 1)['qiecuo_enter_time']
        try:
            await self.manager.commit(player, lambda state: state['qiecuo'].update(cd_dict=cd))
        except BaseException:
            self.offers.pop(uid, None)
            raise
        if self.offers.get(uid, (None,))[0] == pid:
            self._event(pid, 26, nickname=self.book.profile(uid)['nickname'])
            self._event(uid, 27, tid_type='person', nickname=self.book.profile(pid)['nickname'])

    def _reply(self, player, decision):
        pid = _pid(player)
        if type(decision) not in (bool, int) or decision not in (0, 1):
            return self._event(pid, 28, 13)
        offer = self.offers.pop(pid, None)
        if not offer or not (source := self.book.active(offer[0])):
            return self._event(pid, 28, 3)
        result = self._check(source, player, start=True) if decision else 1
        for uid in (pid, _pid(source)):
            self._event(uid, 28, result, accept=bool(decision))
        if result != 1 or not decision:
            return
        pair = {_pid(source): source, pid: player}
        attrs = {k: _root(p, 'attr') for k, p in pair.items()}
        battle = Battle(pair, player.actor.body.spaceno,
                        self.manager.clock() + self.world.tw.get('arena', 1)['battle_time'],
                        {k: a['HP'] for k, a in attrs.items()}, {k: a['HP_MAX'] for k, a in attrs.items()},
                        {k: self.book.profile(k) for k in pair}, self._ring(player))
        self.battles.update(dict.fromkeys(pair, battle))

    async def _settings(self, player, name, value):
        pid = _pid(player)
        option = name.removeprefix('pvp_state_set_')
        field = 'attack_mode' if option == 'pvp_mode' else option
        if type(value) not in (bool, int) or value not in (0, 1):
            player.session.log('protocol', event='p11_invalid_protection', rpc_name=name)
            return
        choice = int(value) if field == 'attack_mode' else bool(value)
        if _root(player, 'pvp_state')[field] != choice:
            await self.manager.commit(player, lambda data: data['pvp_state'].update({field: choice}))
        reply = 'pvp_state_rpc_change_' + option
        if option == 'pvp_mode':
            self.manager.send(pid, reply, {'errcode': 0})
        elif option in ('team_protection', 'guild_protection'):
            self.manager.send(pid, reply)
        else:
            self.manager.send(pid, 'pvp_state_rpc_change_state')
            return
        for member in player.view.members.values():
            if member.actor.entity.kind == 'Avatar':
                self.manager.send(member.actor.entity.wire_id, reply + '_notify', {'pid': pid})

    async def request(self, player, name, args):
        self._expire()
        if name.startswith('pvp_state_set_'):
            await self._settings(player, name, args[0])
        elif name == 'qiecuo_invite':
            await self._invite(player, args[0])
        elif name == 'qiecuo_reply':
            self._reply(player, args[0])
        elif battle := battle_for(self.world, player):
            # arena_battle_end has no reported winner. Only a valid paired
            # participant can concede, departure still voids the spar.
            other = next(uid for uid in battle.players if uid != _pid(player))
            self.finish(battle, winner=other if self.valid(battle) else None)
        else:
            from . import lunjian_battle
            if not lunjian_battle.concede(self.world, player):
                self._event(_pid(player), 29, 6)
        await self.tick_locked(player)

    async def tick_locked(self, player):
        self._expire()
        zone = self._transition(player)
        battle = battle_for(self.world, player)
        if battle and not self.valid(battle):
            self.finish(battle)
            battle = None
        current = _root(player, 'qiecuo')
        active = bool(battle)
        if zone is None and current['is_in_qiecuo'] == active:
            return
        pid = _pid(player)

        def update(data):
            if zone is not None:
                data['safe_area'] = zone
            # PlayerFactionHandler:260–268,769–776 requires both flags.
            # Membership in qiecuo.battle_ids means FRIEND (own side).
            # Never change another arena's state on an ordinary zone tick.
            if current['is_in_qiecuo'] != active:
                data['qiecuo'].update(is_in_qiecuo=active, battle_ids={pid: 1} if active else {})
                if 'is_in_battle' in data.get('arena', {}):
                    data['arena']['is_in_battle'] = active

        try:
            await self.manager.commit(player, update)
        except BaseException:
            # A failed safe-area projection must not poison the next retry.
            if zone is not None:
                self.zones.pop(_pid(player), None)
            raise
