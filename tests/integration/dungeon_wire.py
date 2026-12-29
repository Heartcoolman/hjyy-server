"""A wire-only dungeon client. No access to a manager, flow or actor object."""
import asyncio
from collections import Counter
from dataclasses import dataclass
import math
from time import monotonic, time

from generated import common_pb2 as pb
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services.tw_contracts import sync_event
from tests.simulator.protocol import apply_area_updates, game_frame, prop, read_area_fields, read_prop
from tests.integration.test_dungeon_coop import Peer


class GameTime:
    """Change only the game clock. Socket, event-loop and database timeouts stay real."""
    def __init__(self):
        self.epoch = time()
        self.start = monotonic()
        self.elapsed = 0.

    def time(self):
        return self.epoch + self.elapsed

    def time_ns(self):
        return int(self.time() * 1e9)

    def monotonic(self):
        return self.start + self.elapsed


@dataclass
class Seen:
    guid: int
    wire: bytes
    kind: str
    data: dict
    xyz: tuple
    yaw: float = 0.

    @property
    def number(self):
        return self.data['No']

    @property
    def serial(self):
        return self.data.get('serial_id', self.data.get('com_serial_id'))

    @property
    def hp(self):
        return self.data.get('attr', {}).get('HP', 0)


def xyz(pos):
    return (pos.x, pos.y, pos.z)


def text(value):
    return value.decode('utf8') if isinstance(value, bytes) else value


class Phone(Peer):
    """Observe the character and AOI entirely from Protobuf messages."""
    def __init__(self, client):
        client.filter_notices = False
        self.changed = asyncio.Event()
        self.entries = {}
        self.created = []
        self.gone = set()
        self.kills = set()
        self.initial_hp = {}
        self.deaths = 0
        self.space = {}
        self.stages = []
        self.objectives = {'monster_target': [], 'trap_target': []}
        self.events = []
        self.prompts = {}
        self.receipts = Counter()
        self.actions = []
        self.movies = []
        self.battles = set()
        self.order = None
        self.sequence = self.echo = 0
        self.frame = 0
        self.hostile_casts = []
        self.now = monotonic
        self.hits = Counter()
        self.last_hit = {}
        super().__init__(client, client.properties)

    def _handle(self, method, msg):
        self.changed.set()
        if method == 14:
            key = text(read_prop(msg.key))
            if not msg.HasField('value'):
                self.space.pop(key, None)
                return
            value = read_prop(msg.value)
            self.space[key] = value
            if key == 'quest_no':
                self.stages.append(value)
            elif key in self.objectives:
                self.objectives[key].append((self.raw.map_no, value))
            elif key.startswith('space_events_'):
                self.events.append(int(key.rsplit('_', 1)[1]))
                if isinstance(value, dict):
                    self.movies.append((value['No'], value['id']))
            elif key.startswith('boss_in_battle_'):
                self.battles.add(int(key.split('_')[3]))
            return
        if method == 12:
            fields = read_area_fields(msg.props.props)
            entry = Seen(msg.guid, msg.id, msg.name.decode(), fields, xyz(msg.props.pos.pos),
                         msg.props.pos.dir.yaw)
            if msg.guid in self.entries:
                raise AssertionError(f'duplicate create {msg.guid}')
            self.entries[msg.guid] = entry
            if entry.kind == 'Monster':
                self.initial_hp.setdefault(entry.wire, (entry.hp, entry.data['attr']['HP_MAX']))
            self.created.append((self.raw.map_no, entry.kind, entry.serial, fields.get('No'), msg.id))
            return
        if method == 10:
            if msg.guid == self.raw.entity.guid:
                # Clone only affected roots. A peer still validates each nested operation.
                roots = {(item.path[0] if item.path else item.name).svalue.decode() for item in msg.props}
                subset = {k: self.props[k] for k in roots if k in self.props}
                apply_area_updates(subset, msg.props)
                self.props.update(subset)
            elif msg.guid in self.entries:
                entry = self.entries[msg.guid]
                old = entry.hp
                apply_area_updates(entry.data, msg.props)
                if old and not entry.hp and entry.kind == 'Monster':
                    self.kills.add(entry.wire)
                if entry.kind == 'Monster' and old > entry.hp:
                    self.hits[entry.wire] += 1
                    self.last_hit[entry.wire] = old - entry.hp
            return
        if method == 8:
            for pos in msg.pos:
                if pos.guid in self.entries and pos.HasField('pos'):
                    self.entries[pos.guid].xyz = xyz(pos.pos)
                if pos.guid in self.entries and pos.HasField('dir'):
                    self.entries[pos.guid].yaw = pos.dir.yaw
            return
        if method == 9:
            for guid in (*msg.leave, *msg.remove):
                entry = self.entries.pop(guid, None)
                if entry:
                    self.gone.add(entry.wire)
            return
        if method == 4:
            self.gone.add(msg.id)
            return
        if method not in (11, 13):
            return
        name = msg.method.md5.decode()
        args = read_prop(msg.param) or []
        self.receipts[name] += 1
        if name == 'client_sync' and args[0] == 900001:
            self.echo = args[1]['s']
            return
        if name == 'on_teleport_in':
            self.raw.map_no, self.raw.space_id = args[:2]
            self.raw.xyz, self.raw.yaw = tuple(args[2]), args[3]
            self.teleports.append((self.raw.map_no, self.raw.space_id))
            self.prompts.clear()
            self.order = None
        elif name == 'on_transform_updated':
            self.raw.xyz, self.raw.yaw = tuple(args[0]), args[1]
            self.transforms.append((self.raw.xyz, self.raw.yaw))
        elif name == 'rpc_trigger_interactive_trap':
            self.prompts[int(args[1])] = args[0]
        elif name == 'rpc_leave_interactive_trap':
            if self.prompts.get(int(args[1])) == args[0]:
                self.prompts.pop(int(args[1]))
        elif name == 'bot_leader_operation':
            state, op, data = args
            self.order = None if text(op) == 'stop_kill_monsters' else (text(op), data)
            self.actions.append(text(op))
        elif name == 'bot_leader_enter' and text(args[0]) == 'stop':
            self.order = None
        elif name == 'sync_by_id' and args[0] == self.raw.entity.id and args[1] == sync_event('Die'):
            self.deaths += 1
        elif name == 'rpc_sync':
            if args and args[0] == sync_event('ServerSkill'):
                self.hostile_casts.append((self.now(), msg.id, args[1][0]))
        # Keep acknowledgements consumed by the driver, not thousands of motion cues.
        if name in ('rpc_enter_space_back', 'rpc_stuff_operation_back', 'rpc_equip_studio', 'rpc_bank',
                    'rpc_email_pull_emails_back', 'rpc_email_receive_email_reward_back',
                    'rpc_instance_get_email_reward', 'rpc_interactcom_change_state_back',
                    'rpc_interactcom_collect_back', 'rpc_interactcom_finish_collect_back',
                    'rpc_space_wanfa_yesu_get_house_status_back', 'rpc_space_wanfa_yesu_enter_house_back',
                    'rpc_combat_skill_begin_succ', 'rpc_combat_skill_begin_error',
                    'rpc_combat_skill_begin_report_in_cd'):
            self.inbox.append((name, args))

    async def wait_for(self, predicate, timeout=8., desc='response'):
        deadline = monotonic() + timeout
        while not predicate():
            if self._read_error:
                raise AssertionError(f'wire reader stopped before {desc}') from self._read_error
            self.changed.clear()
            if monotonic() >= deadline:
                raise AssertionError(f'no {desc}: {self.raw.map_no}, {self.stages[-3:]}, '
                                     f'{self.actions[-4:]}, {self.inbox[-3:]}')
            try:
                await asyncio.wait_for(self.changed.wait(), min(.15, deadline - monotonic()))
            except TimeoutError:
                pass

    async def keyword(self, name, **kwargs):
        ent = self.raw.entity
        msg = pb.AreaMessage(type=pb.AreaMessage.MT_CLIENT_GAME, id=ent.id, guid=ent.guid,
                             method=pb.Md5OrIndex(index=calculate_rpc_index(name)), param=prop(kwargs))
        await self.raw.send(game_frame(9, msg))

    async def barrier(self):
        # This simulator echo is only a TCP ordering fence, never a game operation.
        self.sequence += 1
        await self.call('time_sync', self.sequence)
        await self.wait_for(lambda: self.echo >= self.sequence, desc='frame fence')

    async def pose(self, pos, yaw=None, *, moving=True):
        current = self.raw.xyz
        if yaw is None:
            yaw = math.atan2(pos[0] - current[0], pos[2] - current[2])
        self.raw.xyz, self.raw.yaw = tuple(pos), float(yaw)
        self.frame += 1
        info = pb.PositionInfo(pos=pb.Position(x=pos[0], y=pos[1], z=pos[2]),
                               dir=pb.Direction(yaw=yaw), stamp=self.frame)
        if not moving:
            info.speed = 0.
        packet = pb.ForwardPosInfo(entityid=self.raw.entity.id, pos=info)
        await self.raw.send(game_frame(7, packet))

    def living(self, ids):
        return [e for e in self.entries.values() if e.kind == 'Monster' and e.hp > 0 and e.wire in ids]
