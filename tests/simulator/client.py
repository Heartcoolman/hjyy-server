"""M0 client state and observable message contracts, independent of the server."""

import asyncio
import base64
import json
import math
import os
from pathlib import Path
import time

from generated import common_pb2 as pb
from .protocol import (INDEX, NOTICE_METHODS, apply_area_updates, game_frame, read_area_fields,
                       read_prop, require, rpc_frame)
from .transport import Loopback


CHARACTER = json.loads((Path(__file__).parents[1] / 'fixtures/characters.json').read_text())


class SimulatedClient(Loopback):
    activation_timeout = 5.0
    teleport_timeout = 5.0

    def __init__(self, port, public_key, id_format='raw'):
        super().__init__(port, public_key)
        require(id_format in ('raw', 'base64'), 'unknown test ID format')
        self.id_format = id_format
        self.state = 'idle'
        self.avatars = []
        self.inspace = False
        self.entity = None
        self.stamp = 0
        self.calls = []
        self.notices = []
        self.filter_notices = True

    def _absorb_notice(self, msg):
        name = NOTICE_METHODS.get(msg.method.index)
        if name is None:
            return False
        require(msg.method.md5 == name, f'notice md5 mismatch {msg.method.md5!r}')
        require(msg.type == pb.AreaMessage.MT_GAME_CLIENT, 'notice direction')
        if self.entity is not None:
            require(msg.id == self.entity.id, 'wrong notice recipient')
            require(not msg.guid or msg.guid == self.entity.guid, 'wrong notice entity')
        args = read_prop(msg.param)
        require(isinstance(args, list), 'bad notice payload')
        if name.startswith(b'safe_area_rpc_'):
            require(len(args) == 1, 'bad zone notice arity')
            zone = args[0]
            if name == b'safe_area_rpc_enter_safe_area':
                require(type(zone) is int and zone > 0, 'bad safe area')
            elif name == b'safe_area_rpc_leave_safe_area':
                require(type(zone) is bytes and zone, 'bad area name')
            elif name == b'safe_area_rpc_enter_safe_area_peripheral':
                require(type(zone) is dict and set(zone) == {'related_safe_area', 'from_safe_area'}
                        and type(zone['related_safe_area']) is int and zone['related_safe_area'] >= 0
                        and zone['from_safe_area'] in (0, 1), 'bad area boundary')
            else:
                require(type(zone) is dict and set(zone) == {'enter_safe_area'}
                        and zone['enter_safe_area'] in (0, 1), 'bad area exit')
            self.notices.append((name.decode('ascii'), zone))
        elif name in (b'area_tip_enter_area', b'area_tip_leave_area'):
            require(len(args) == 1 and type(args[0]) is int and args[0] > 0, 'bad area notice')
            self.notices.append((name.decode('ascii'), args[0]))
        elif name == b'rpc_reward_recieve':
            require(len(args) == 1 and isinstance(args[0], dict), 'bad reward payload')
            reward = args[0].get('reward')
            require(isinstance(reward, dict), 'missing reward')
            require(set(reward) <= {'exp', 'tokens', 'stuffs', 'special_stuffs'},
                    'unknown reward field')
            for key in ('tokens', 'stuffs', 'special_stuffs'):
                pairs = reward.get(key)
                require(isinstance(pairs, list), f'missing {key}')
                for pair in pairs:
                    require(isinstance(pair, list) and len(pair) == 2, f'bad {key} pair')
            for token_no, count in reward['tokens']:
                require(type(token_no) is int and type(count) is int and count > 0,
                        'bad token pair')
            for item_no, count in reward['stuffs']:
                require(type(item_no) is int and type(count) is int and count > 0,
                        'bad stuff pair')
            for equip_id, info in reward['special_stuffs']:
                require(isinstance(equip_id, (bytes, str)) and len(equip_id) == 24,
                        'bad equip id')
                require(isinstance(info, dict) and type(info.get('No')) is int
                        and info['No'] > 0, 'bad special stuff')
                require(type(info.get('wc', 1)) is int and info.get('wc', 1) > 0,
                        'bad special count')
            if 'exp' in reward:
                require(type(reward['exp']) is int and reward['exp'] > 0, 'bad exp')
            self.notices.append(('rpc_reward_recieve', args[0]))
        elif name == b'rpc_stuff_got_new':
            require(len(args) == 2, 'bad got_new signature')
            err, data = args
            require(type(err) is int and err == 0, 'bad got_new err')
            require(isinstance(data, dict), 'bad got_new data')
            require(type(data.get('No')) is int and data['No'] > 0, 'bad got_new No')
            ids = data.get('id_list')
            require(isinstance(ids, list) and ids, 'bad got_new ids')
            for equip_id in ids:
                require(isinstance(equip_id, (bytes, str)), 'bad equip id type')
                raw = equip_id.encode() if isinstance(equip_id, str) else equip_id
                require(len(raw) == 24, 'bad equip id length')
                try:
                    text = raw.decode('ascii')
                except UnicodeDecodeError:
                    raise AssertionError('bad equip id') from None
                require(all(c in '0123456789abcdef' for c in text), 'bad equip id')
            self.notices.append(('rpc_stuff_got_new', args))
        return True

    def _ambient(self, msg):
        # Only complete, owner-only scene/stat deltas can arrive between two
        # replies. Never consume a peer update, a mixed packet or an RPC here.
        if self.state != 'game' or msg.guid != self.entity.guid or not msg.props:
            return False
        roots = {(item.path[0] if item.path else item.name).svalue for item in msg.props}
        if not roots <= {b'weather', b'safe_area', b'team_nostub_data', b'damage_stat_data'}:
            return False
        require(not msg.HasField('pos'), 'unexpected position in status packet')
        require(all(name.decode() in self.properties for name in roots), 'missing initial status')
        changed = apply_area_updates(self.properties, msg.props)
        if 'weather' in changed:
            number = changed['weather']['current_weather']
            require(type(number) is int and number >= 0, 'invalid weather')
        if 'safe_area' in changed:
            require(changed['safe_area']['in_safe_area'] in (0, 1), 'invalid safe area')
        self.notices.append(('status', changed))
        return True

    async def receive(self, allowed):
        if not self.filter_notices:
            return await Loopback.receive(self, allowed)
        packets = {**allowed, 10: pb.AoiProp, 11: pb.AreaMessage}
        while True:
            method, msg = await Loopback.receive(self, packets)
            if method == 11 and self._absorb_notice(msg):
                continue
            if method == 10 and self._ambient(msg):
                continue
            require(method in allowed, f'expected IGateClient{list(allowed)}, received [{method}]')
            return method, msg

    def _transition(self, before, after):
        require(self.state == before, f'{self.state} -> {after}, expected {before}')
        self.state = after

    def _text_id(self, wire_id):
        if self.id_format == 'raw':
            require(len(wire_id) == 12, 'expected 12-byte ID')
            return wire_id.hex()
        require(len(wire_id) == 16 and len(base64.b64decode(wire_id, validate=True)) == 12,
                'expected base64 ID')
        return wire_id.decode('ascii')

    async def _new_entity(self, name):
        msg = await self.expect(12, pb.AreaCreateEntityMsg)
        require(msg.name == name, f'wrong global entity {msg.name!r}')
        require(msg.type == pb.AreaCreateEntityMsg.CT_GLOBAL and msg.guid > 0, 'not global')
        self._text_id(msg.id)
        require(isinstance(read_prop(msg.param), dict), 'entity initialization requires dict')
        self.entity = msg

    async def _receive_rpc(self, name, count):
        msg = await self.expect(11, pb.AreaMessage)
        require(msg.type == pb.AreaMessage.MT_GAME_CLIENT, 'wrong direction')
        require(msg.id == self.entity.id, 'wrong RPC recipient')
        require(not msg.guid or msg.guid == self.entity.guid, 'wrong entity GUID')
        require(msg.method.index == INDEX[name] and msg.method.md5 == name.encode(),
                f'expected {name}, received {msg.method!s}')
        args = read_prop(msg.param)
        if args is None:
            args = []
        require(isinstance(args, list) and len(args) == count, f'bad signature {name}')
        self.calls.append(name)
        return args

    async def call(self, name, *args):
        await self.send(rpc_frame(self.entity, name, *args))

    async def connect(self):
        self._transition('idle', 'connecting')
        self.client_id = base64.b64encode(os.urandom(12))
        await self.handshake(self.client_id)
        await self._new_entity(b'Account')
        self.account_properties = read_area_fields(self.entity.props.props)
        require(self.account_properties.get('hostnum', 0) > 0, 'missing account server ID')
        aid, now, rev, tz = await self._receive_rpc('become_player', 4)
        require(self._text_id(self.entity.id) == aid.decode(), 'wrong account identity')
        require(isinstance(now, float) and now > 0 and isinstance(rev, int), 'time or revision')
        require(tz == [-28800], 'expected UTC+8 as seconds west of UTC')
        self._transition('connecting', 'hotfix')

    async def check_version(self):
        await self.call('check_version', '63.1.1.79', '0', 1001)
        [contents] = await self._receive_rpc('rpc_hotfix', 1)
        # The simulator only records hotfix items; it never executes them.
        require(isinstance(contents, list) and all(
            isinstance(item, dict) and type(item.get('version')) is int
            and isinstance(item.get('content'), (bytes, str)) for item in contents), 'bad hotfix list')
        self.hotfixes = contents
        self._transition('hotfix', 'login')

    async def authenticate(self, uid, *, rejected=False):
        identity = {'authjson': json.dumps({'uid': uid}), '37wanpc': {}}
        return await self.authenticate_identity(identity, rejected=rejected)

    async def authenticate_identity(self, identity, *, rejected=False):
        await self.call('sdk_login', identity, {}, self.account_properties['hostnum'])
        if rejected:
            return await self.login_error()
        await self._show_players()
        self._transition('login', 'select')
        return self.avatars

    async def login(self, uid='test_user_001'):
        await self.connect()
        await self.check_version()
        return await self.authenticate(uid)

    async def login_error(self):
        reason, code, data = await self._receive_rpc('login_fail', 3)
        require(isinstance(code, int) and isinstance(reason, bytes), 'bad login error')
        require(isinstance(json.loads(data), dict), 'expected JSON object in login_fail')
        return reason.decode()

    async def _show_players(self):
        data, = await self._receive_rpc('show_player', 1)
        require(isinstance(data['history'], dict) and isinstance(data['online_pids'], list),
                'invalid character list metadata')
        self.avatars = data['avatars']
        require(isinstance(self.avatars, list), 'missing avatars list')
        for row in self.avatars:
            for key in ('id', 'nickname', 'level', 'school', 'body_type', 'appearance',
                        'face_info_version', 'remove_ts', 'spaceno'):
                require(key in row, f'character missing {key}')
            row['id'] = row['id'].decode('ascii')
            row['nickname'] = row['nickname'].decode()

    async def create(self, nickname='少侠测试', *, rejected=False):
        self._transition('select', 'create')
        await self.call('create_player', {**CHARACTER, 'nickname': nickname})
        if rejected:
            result = await self.login_error()
        else:
            await self._show_players()
            rows = [r for r in self.avatars if r['nickname'] == nickname]
            require(len(rows) == 1, 'expected newly created character exactly once')
            result = rows[0]['id']
        self._transition('create', 'select')
        return result

    async def enter(self, pid, *, remix=False):
        self._transition('select', 'entering')
        await self.call('player_login', pid, *([1] if remix else []))
        old = await self.expect(4, pb.EntityInfo)
        require(old.id == self.entity.id, 'destroyed wrong account')
        await self._new_entity(b'PlayerAvatar')
        created = time.monotonic()
        require(self._text_id(self.entity.id) == pid, 'wrong selected character')
        self._transition('entering', 'wait_become_player')
        async with asyncio.timeout(self.activation_timeout):
            await self._receive_rpc('become_player', 0)
        activated = time.monotonic()
        self.activation_seconds = activated - created
        self._transition('wait_become_player', 'wait_teleport')
        async with asyncio.timeout(self.teleport_timeout):
            map_no, space_id, xyz, yaw = await self._receive_rpc('on_teleport_in', 4)
        self.teleport_seconds = time.monotonic() - activated
        self._transition('wait_teleport', 'loading')
        self._text_id(space_id)
        require(isinstance(map_no, int) and len(xyz) == 3, 'invalid space data')
        require(all(isinstance(v, float) and math.isfinite(v) for v in [*xyz, yaw]),
                'invalid transform')
        props = self.entity.props
        require(props.guid == self.entity.guid and props.pos.HasField('pos'), 'missing AOI position')
        initial = props.pos.pos
        require(all(math.isclose(v, w, abs_tol=1e-5, rel_tol=1e-6)
                    for v, w in zip((initial.x, initial.y, initial.z), xyz)),
                'spawn and AOI positions differ')
        self.properties = read_area_fields(props.props)
        require(self.properties['hostnum'] == self.account_properties['hostnum'], 'wrong server ID')
        health = self.properties['attr']
        dead = self.properties['base'].get('dead_client_info')
        require(0 <= health['HP'] <= health['HP_MAX'] and health['HP_MAX'] > 0
                and (health['HP'] == 0) == bool(dead), 'invalid spawn health')
        self.map_no, self.xyz, self.yaw = map_no, tuple(xyz), yaw
        self.space_id = space_id
        # Only the local simulator's world-loaded event, no real asset loading.
        self.inspace = True
        self._started_ms = time.time_ns() // 1_000_000
        self._elapsed = 0
        self._next_heartbeat = 1
        self._next_sync = 0
        self._transition('loading', 'game')

    async def account_heartbeat(self):
        await self.call('account_heart_bit')
        await self._receive_rpc('heart_bit_callback', 0)

    async def heartbeat(self, timestamp_ms=None):
        await self.call('avatar_heart_bit', timestamp_ms if timestamp_ms is not None
                        else time.time_ns() // 1_000_000)

    async def advance(self, seconds):
        """Drive the reference timer schedule with virtual seconds, without sleep."""
        require(self.inspace and seconds >= 0, 'invalid client timer advance')
        self._elapsed += seconds
        while min(self._next_heartbeat, self._next_sync) <= self._elapsed:
            if self._next_sync < self._next_heartbeat:
                await self.time_sync(self._started_ms / 1000 + self._next_sync)
                self._next_sync += 300
            else:
                await self.heartbeat(self._started_ms + self._next_heartbeat * 1000)
                self._next_heartbeat += 60

    async def time_sync(self, sent=None):
        if sent is None:
            sent = time.time()
        await self.call('time_sync', sent)
        # This event number is strictly an M0 simulator convention.
        event_id, data = await self._receive_rpc('client_sync', 2)
        require(event_id == 900001 and data['s'] == sent and data['tz'] == -28800,
                'invalid M0 time echo')
        require(data['t'] > 0, 'invalid server time')
        return data

    def check_transfer_pose(self, update, xyz, yaw):
        require(len(update.pos) == 1, 'expected one transfer pose')
        pose = update.pos[0]
        require((pose.guid, pose.eid) == (self.entity.guid, self.entity.id), 'wrong transfer owner')
        # Position and Direction use float32 even when the RPC carries doubles.
        require(pose.pos == pb.Position(x=xyz[0], y=xyz[1], z=xyz[2])
                and pose.dir == pb.Direction(yaw=yaw), 'transfer and AOI poses differ')

    async def transferred(self):
        dest, = await self._receive_rpc('on_teleport_out', 1)
        number, space_id, xyz, yaw = await self._receive_rpc('on_teleport_in', 4)
        self._text_id(space_id)
        require(number == dest and number != self.map_no and space_id != self.space_id,
                'invalid map lifecycle')
        require(type(xyz) is list and len(xyz) == 3 and all(
            type(n) is float and math.isfinite(n) for n in (*xyz, yaw)), 'bad arrival point')
        self.check_transfer_pose(await self.expect(8, pb.AoiInfo), xyz, yaw)
        require(self.history[-3:] == [11, 11, 8], 'interrupted transfer batch')
        self.map_no, self.space_id, self.xyz, self.yaw = number, space_id, tuple(xyz), yaw
        return dest

    async def correction(self):
        xyz, yaw = await self._receive_rpc('on_transform_updated', 2)
        require(type(xyz) is list and len(xyz) == 3 and all(
            type(n) is float and math.isfinite(n) for n in (*xyz, yaw)), 'invalid transform')
        self.xyz, self.yaw = tuple(xyz), yaw
        return self.xyz, self.yaw

    def movement(self, x, y, z, *, yaw=0.5, speed=1.0):
        self.stamp += 1
        msg = pb.ForwardPosInfo(entityid=self.entity.id, pos=pb.PositionInfo(
            guid=self.entity.guid, pos=pb.Position(x=x, y=y, z=z),
            dir=pb.Direction(yaw=yaw), speed=speed, stamp=self.stamp,
        ))
        return game_frame(7, msg)
