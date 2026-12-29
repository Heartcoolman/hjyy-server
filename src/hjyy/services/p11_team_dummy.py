"""TW 63.1.1.79 training targets. Server-only draft.

dummy_stat_handler:34,63..72 validates the owner's school and uses dummy_npcs.instance.
dummy_stat_service:73..119 starts an instant or timed trial after ordinary apply_enter_space.
imp_dummy_stat:12..27 and damage_test_result:182,225,229,282 read the final skill bag,
crit/block counts and [damage_rank, heal_rank] (-1 means 未上榜). damage_test_leave:65
sends apply_quit_space and only then stop_manual. Never accept a reported score as a hit.
"""
from copy import deepcopy
from dataclasses import dataclass, field, replace
import math

from hjyy.protocol.entity_id import new_id
from hjyy.sync.p11_team import training
from hjyy.sync.schema import View
from .monsters import MonsterPoint
from .p11_team_stats import skill_number

SERVER_DRAFT_POLICY = {
    'target': 'Keep the real point stationary and replace only a fully depleted, owned target.',
    'ranking': 'Compare completed timed scores by school, duration and mode on this local host only. '
               'Discard an interrupted attempt. No loot, XP, activity points, or external rankings.',
}
CALLS = {'rpc_dummy_stat_start': 2, 'rpc_dummy_stat_stop_manual': 0, 'rpc_dummy_stat_refresh_rank': 4}
# hexm/client/service/damage_stat/dummy_stat_service.py DUMMY_MODE (module constants).
MODES = {(0, 0), (30, 1), (30, 0), (60, 1), (60, 0)}


def entrances(tw):
    """Tuples for entrance_npcs.actors. NPC_no is placement, no is template."""
    for number, row in tw.rows.get('dummy_npcs', {}).items():
        if (number == row['no'] and row['instance'] in tw.get('dummy_stat_spaces', 1)['spaces']
                and tw.get('npcs', number).get('talk_switch') == 0):
            yield row['scene'], row['NPC_no'], number, ('npc_id', number, 'talk_switch'), 0


def _pid(player):
    return player.actor.entity.wire_id


def _school(player):
    return player.actor.properties.snapshot_root('base', View.OWNER)['school']


def _point(tw, scene):
    (row,) = (r for r in tw.rows['dummy_npcs'].values() if r['instance'] == scene)
    (serial,) = tw.rows[f'spaces.s{scene}.monster']
    point = MonsterPoint.load(tw, scene, serial)
    if point.number != row['monster'] or not point.watch or tw.get('scene_info', scene)['space_type'] != 20:
        raise ValueError('invalid dummy placement')
    return row, replace(point, attack=None, watch=False)


@dataclass
class Room:
    player: object
    scene: int
    space_id: bytes
    home: tuple
    deadline: float
    point: MonsterPoint
    monsters: dict = field(default_factory=dict)
    stat: dict | None = None
    dirty: bool = False

    def spawn(self, world):
        actor = self.point.create(world.app)
        self.monsters = {actor.guid: actor}


class Dummies:
    def __init__(self, manager):
        self.manager, self.world = manager, manager.world
        self.rooms, self.best, self.last = {}, {}, {}

    def supported(self, scene):
        table = self.world.tw.rows.get('dummy_stat_spaces', {})
        return type(scene) is int and scene in table.get(1, {}).get('spaces', ())

    def instance_for_player(self, player):
        room = self.rooms.get(_pid(player))
        raw = getattr(player, 'space_id', None)
        if (room and room.player is player and player.actor.body.spaceno == room.scene
                and raw and self.world.app.codec.wire(raw) == room.space_id):
            return room

    def candidates_for(self, player):
        room = self.instance_for_player(player)
        return room.monsters.copy() if room and self.manager.clock() < room.deadline else {}

    def private_monster_pool(self, room):
        return list(room.monsters.values()) if self.rooms.get(_pid(room.player)) is room else []

    def notify_monster_dead(self, room, actor):
        if (self.instance_for_player(room.player) is room and room.monsters.get(actor.guid) is actor
                and actor.body.attrs['HP'] == 0 and actor.body.died is not None
                and self.manager.clock() < room.deadline):
            actor.body.retired = True
            room.spawn(self.world)

    def offline(self, player):
        pid = _pid(player)
        if (room := self.rooms.get(pid)) and room.player is player:
            del self.rooms[pid]

    def _permitted(self, player, row):
        from .visits import occupied
        from .p11_team import ordinary
        body = player.actor.body
        tw = self.world.tw
        if (not ordinary(self.world, player) or occupied(self.world, player)
                or body.spaceno != row['scene']
                or row['school'] not in (0, _school(player)) or player.combat.dead
                or player.combat.in_battle or _pid(player) in self.manager.spar.battles
                or _pid(player) in self.manager.book.by_member or _pid(player) in self.rooms):
            return False
        npc = tw.get('npcs', row['no'])
        point = tw.get(f"spaces.s{row['scene']}.npc", row['NPC_no'])
        # npc_normal_interaction_helper.reg_one_npc:56, MIN_NPC_DISTANCE=3.
        # Use the actual NPC point. dummy_npcs[8168].pos is only the chat record pin.
        radius = npc.get('resident_action_distance', 3)
        return (point['npc_no'] == row['no'] and point['is_loaded'] == 1
                and math.dist(body.position, point['position']) <= radius)

    async def intercept(self, session, name, args):
        entering = name == 'apply_enter_space' and len(args) == 3 and self.supported(args[0])
        pid = session.entity.wire_id
        if not entering and (name not in ('apply_quit_space', 'apply_exit_space', 'apply_exit_from_team_dungeon')
                             or pid not in self.rooms):
            return False
        player = self.manager.request_player(session, pending_dummy=not entering)
        if player is None:
            return True
        async with player.lock:
            if self.manager.request_player(session, pending_dummy=not entering) is not player:
                return True
            if not entering:
                if room := self.instance_for_player(player):
                    await self._leave(room)
                return True
            scene, sid, control = args
            # Direct service callers use the same contract as imp_instance.
            # There is no dummy-specific ticket in cntl_info.
            from hjyy.entities.avatar_members.imp_instance import normalize_control
            tw = self.world.tw
            try:
                row, point = _point(tw, scene)
                permitted = (sid == b'' and normalize_control(control) is not None
                             and self._permitted(player, row))
            except (ValueError, KeyError):
                permitted = False
            if not permitted:
                await session.reply('rpc_enter_space_back', scene, 10402, {'names': []})
                return True
            body, info = player.actor.body, tw.get('scene_info', scene)
            room = Room(player, scene, self.world.app.codec.wire(new_id()),
                        (body.spaceno, tuple(body.position), body.yaw),
                        self.manager.clock() + info['duration'], point)
            room.spawn(self.world)
            self.rooms[pid] = room
            try:
                # WorldManager.__change_to_plane:754 retains orientation for
                # no_move_transfer. DummyStatService:40–50 builds four walls
                # around the current pose (±15) before the landing correction.
                # The generic scene entrance can be outside that enclosure.
                if info.get('no_move_transfer'):
                    xyz, yaw = room.home[1:]
                else:
                    xyz, yaw = tuple(info['entrance']), info['orientation']
                await self.world.visits.dungeon_transfer(player, scene, room.space_id, xyz, yaw,
                                                         'p11_dummy')
            except BaseException:
                self.rooms.pop(pid, None)
                raise
        return True

    async def _leave(self, room):
        player = room.player
        if self.instance_for_player(player) is not room:
            return
        if player.pending:
            player.arrival_actions.clear()
        room.stat = None
        await self.manager.commit(player, lambda data: data.update(dummy_stat_data=training()))
        scene, xyz, yaw = self.world.visits.return_point(player, room.home)
        await self.world.visits.story_transfer(player, scene, xyz, yaw, 'p11_dummy_leave')
        self.rooms.pop(_pid(player), None)

    def record(self, player, actor, amount, skill, heal, critical=False, blocked=False):
        room = self.instance_for_player(player)
        if (player.pending or not room or room.stat is None or type(amount) is not int or amount < 0
                or (not amount and not blocked) or (heal and actor is not player.actor)
                or (not heal and room.monsters.get(actor.guid) is not actor)):
            return
        stat, now = room.stat, int(self.manager.clock())
        if now >= room.deadline or (stat['time_limit'] and now >= stat['ts_end']):
            return
        number = skill_number(skill)
        item = stat['skill_data'].setdefault(number, dict(ID=number, count=0, sum_damage=0, sum_heal=0))
        item['count'] += 1
        key = 'heal' if heal else 'damage'
        item['sum_' + key] += amount
        stat['sum_' + key] += amount
        if stat['inst_skill_id'] != number or not stat['inst_ts_start']:
            stat.update(inst_ts_start=now, inst_skill_id=number, inst_damage=0, inst_heal=0)
        stat['inst_' + key] += amount
        stat['cnt_hit'] += int(not heal)
        stat['cnt_cri'] += int(critical and not heal)
        stat['cnt_block'] += int(blocked and not heal)
        room.dirty = True

    def _key(self, player, state):
        return _school(player), state['pv_type'], state['time_limit']

    def _ranks(self, player, stat):
        rows = self.best.get(self._key(player, stat), {})
        result = []
        for index, k in enumerate(('sum_damage', 'sum_heal')):
            value = stat[k]
            result.append(1 + sum(row[index] > value for row in rows.values())
                          if stat['time_limit'] and value > 0 else -1)
        return result

    async def _finish(self, room, manual):
        pid = _pid(room.player)
        stat = deepcopy(room.stat)
        if manual:
            stat['ts_end'] = max(stat['ts_start'], int(self.manager.clock()))
        # imp_dummy_stat:20 -> dummy_stat_service:127 dispatches before
        # storing the result. damage_test_show:66-76 divides by the OWNER
        # time_limit at end, using elapsed time during the unlimited run.
        # Preserve mode 0 in history/rank keys. Use one tick of the integral
        # seconds clock as the minimum display interval for a same-tick stop.
        display = stat
        if manual and not stat['time_limit']:
            display = dict(stat, time_limit=max(1, stat['ts_end'] - stat['ts_start']))
        await self.manager.commit(room.player, lambda data: data.update(dummy_stat_data=display))
        room.stat, room.dirty = None, False
        if manual:
            self.manager.send(pid, 'rpc_dummy_stat_stop_manual', 0)
        if not manual and stat['time_limit']:
            scores = self.best.setdefault(self._key(room.player, stat), {})
            before = scores.get(pid, (0, 0))
            scores[pid] = (max(before[0], stat['sum_damage']), max(before[1], stat['sum_heal']))
            self.last[pid] = self._key(room.player, stat), stat
        else:
            self.last.pop(pid, None)
        dm, heal = self._ranks(room.player, stat) if not manual else (-1, -1)
        self.manager.send(pid, 'rpc_dummy_stat_end', 0, dict(stat, rank_damage=dm, rank_heal=heal))

    @staticmethod
    def _can_start(room, args, now):
        return (room is not None and room.stat is None and not room.player.combat.dead
                and all(type(v) is int for v in args) and tuple(args) in MODES
                and now < room.deadline and now + args[0] <= room.deadline)

    def defer_start(self, player, args):
        # DummyStatService can request the timer before the first movement
        # on a no_move_transfer map. Never queue combat or a client score.
        room = self.instance_for_player(player)
        args = tuple(args)
        if not self._can_start(room, args, int(self.manager.clock())):
            return

        async def start():
            if (self.manager.book.active(_pid(player)) is player
                    and self.instance_for_player(player) is room):
                await self.request(player, 'rpc_dummy_stat_start', args)
                await self.manager.deliver(player)

        self.world.visits.defer_until_landed(player, 'rpc_dummy_stat_start', start)

    async def request(self, player, name, args):
        pid, now = _pid(player), int(self.manager.clock())
        room = self.instance_for_player(player)
        # imp_dummy_stat ignores err, so a negative start/end must not fake success.
        if name == 'rpc_dummy_stat_refresh_rank':
            last = self.last.get(pid)
            if last and all(type(v) is int for v in args):
                key, stat = last
                if (self._key(player, stat) == key and tuple(args) == (
                        stat['pv_type'], stat['time_limit'], stat['sum_damage'], stat['sum_heal'])):
                    return self.manager.send(pid, name, 0, self._ranks(player, stat))
        elif name == 'rpc_dummy_stat_start' and not player.pending and self._can_start(room, args, now):
            seconds, pv = args
            stat = dict(training(), pv_type=pv, time_limit=seconds,
                        ts_start=now, ts_end=now + seconds if seconds else 1)
            await self.manager.commit(player, lambda data: data.update(dummy_stat_data=deepcopy(stat)))
            # refresh_rank has no attempt id. Retire the previous
            # result as soon as the new start is committed.
            self.last.pop(pid, None)
            room.stat, room.dirty = stat, False
            return self.manager.send(pid, name, 0, seconds)
        elif (name == 'rpc_dummy_stat_stop_manual' and room and room.stat is not None
              and now < room.deadline and not player.combat.dead):
            await self._finish(room, manual=not room.stat['time_limit'] or now < room.stat['ts_end'])
            return
        player.session.log('protocol', event='dummy_request_denied', rpc_name=name)

    async def tick_locked(self, player):
        room = self.rooms.get(_pid(player))
        if not room:
            return
        if self.instance_for_player(player) is not room:
            self.offline(player)
            return
        now = self.manager.clock()
        if room.stat is not None and room.stat['time_limit'] and now >= room.stat['ts_end']:
            await self._finish(room, manual=False)
        if now >= room.deadline or player.combat.dead:
            await self.manager.deliver(player)
            await self._leave(room)
        elif room.dirty:
            from .combat import live_edit

            def update(data):
                data['dummy_stat_data'] = deepcopy(room.stat)

            if live_edit(self.world, player, ('dummy_stat_data',), update):
                await self.world.flush_owner(player)
            else:
                await self.manager.commit(player, update)
            room.dirty = False
