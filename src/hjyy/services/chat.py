"""One local world's plain-text chat. All routing decisions run without awaits."""
from collections import deque
from dataclasses import dataclass, field
from itertools import count
import math
import time

from hjyy.storage import chat as store, friend_groups as group_store
from .tw_data import TwData
from .chat_contract import MEMBER_CHANNELS

NEARBY_RADIUS = 40
NORMAL_MESSAGE = 1071
RETRY_WINDOW = 128


class TariffRejected(ValueError):
    """Expected refusal inside the property transaction, before it commits."""


def wall_ms():
    return time.time_ns() // 1_000_000


def debit_world_chat(state, tariff):
    base = state['base']
    if base['level'] < tariff.minimum:
        raise TariffRejected('level_required')
    cost = tariff.price(base['level'])
    if base.get('gold', 0) < cost:
        raise TariffRejected('insufficient_gold')
    now = wall_ms()
    if now < state.get('world_chat_ready_ms', 0):
        raise TariffRejected('rate_limited')
    base['gold'] -= cost
    state['world_chat_ready_ms'] = now + 1000 * tariff.cooldown(base['level'])
    return b'world_chat'


@dataclass(frozen=True, slots=True)
class Profile:
    pid: bytes
    nickname: str
    level: int
    school: int
    body_type: int


@dataclass(frozen=True, slots=True)
class Peer:
    profile: Profile
    session_id: str = field(repr=False)
    guid: int
    epoch: int
    instance: bytes
    position: tuple | None

    @property
    def pid(self):
        return self.profile.pid


def _position(xyz):
    if (isinstance(xyz, (list, tuple)) and len(xyz) == 3
            and all(type(n) in (int, float) and -3.4e38 <= n <= 3.4e38 for n in xyz)):
        return tuple(xyz)
    return None


def roster(world, *, include_loading=False):
    """Snapshot only active players. Never use the client's sender or nearby set."""
    peers = {}
    for guid, player in world.players.items():
        session, actor = player.session, player.actor
        char, body = session.char, actor.body
        if ((player.pending and not include_loading) or session.state != 'IN_GAME'
                or char is None or session.entity is None
                or world.app.space.occupants.get(char.id) is not char
                or body.id != char.id or actor.guid != guid or session.entity.guid != guid
                or session.entity.wire_id != world.app.codec.wire(char.id)
                or actor.entity.wire_id != session.entity.wire_id):
            continue
        instance = getattr(player, 'space_id', None) or world.visits.instances.get(body.spaceno)
        if instance is None:
            continue
        profile = Profile(char.id, char.nickname, char.level, char.school, char.body_type)
        if char.id in peers:
            raise ValueError('duplicate_character')
        peers[char.id] = Peer(profile, session.session_id, guid, player.view.epoch,
                              instance, _position(body.position))
    return peers


@dataclass(frozen=True, slots=True)
class Message:
    number: int
    channel: str
    sender: Profile
    target: Profile | None
    text: str = field(repr=False)
    timestamp: int
    instance: bytes
    axis: tuple | None


@dataclass(frozen=True, slots=True)
class Result:
    status: str
    message: Message | None = None
    recipients: tuple[Peer, ...] = field(default=(), repr=False)


def _text(value):
    if type(value) is bytes:
        try:
            return value.decode('utf8')
        except UnicodeDecodeError:
            return None
    return value if type(value) is str else None


def _pid(value):
    return type(value) is bytes and len(value) == 12


def _sender(peers, session_id):
    matches = [p for p in peers.values() if p.session_id == session_id]
    if len(matches) != 1 or not session_id or peers.get(matches[0].pid) is not matches[0]:
        raise ValueError('not_online')
    return matches[0]


def _pair(a, b):
    if not _pid(b) or a == b:
        raise ValueError('invalid_target')
    return (a, b) if a < b else (b, a)


class Chat:
    """Route by permanent character ID. TW private conversations use SQLite."""
    def __init__(self, *, limits=None, limit=None, hostnum=None, interval=0.0,
                 history_limit=50, clock=time.monotonic):
        public, personal = TwData.load().chat_limits() if limits is None else limits
        if (any(type(n) is not int or n < 1 for n in (public, personal))
                or limit is not None and (type(limit) is not int or not 1 <= limit <= min(public, personal))
                or type(history_limit) is not int or history_limit < 1
                or type(interval) not in (int, float) or not 0 <= interval < math.inf):
            raise ValueError('invalid_chat_config')
        self.limits = (public, personal) if limit is None else (limit, limit)
        self.hostnum = hostnum
        self.interval, self.history_limit = interval, history_limit
        self._clock = clock
        self._numbers = count(1)
        self._known = set()
        self.persistent = False
        self.space_cooldown = None
        self._muted = set()
        self._blocks = set()
        self._recent = {}
        self._last = {}
        self._messages = {}
        self._read = {}

    async def restore(self, db, pid, codec, *, online=(), clear=False):
        """avatar/{chat,friends}.py:84/12 mark these properties owner-only."""
        blocked, recent, unread, requests = await db.chat(store.snapshot, pid)
        groups, group_order_list = await db.chat(group_store.snapshot, pid)
        self._blocks = {pair for pair in self._blocks if pair[0] != pid}
        self._blocks.update((pid, other) for other in blocked)
        self.persistent = True
        result = dict(friends=dict(friend_requests=[[codec.wire(k), *r] for k, *r in requests],
                                 blacklist={codec.wire(k): self.hostnum for k in blocked},
                                 chat_history=[codec.wire(k) for k in recent],
                                 groups=[dict(group_id=group['group_id'], name=group['name'],
                                              members=[codec.wire(peer) for peer in group['members']])
                                         for group in groups],
                                 group_order_list=group_order_list),
                    chat=dict(personal_unread={codec.wire(k): n for k, n in unread.items()}))
        from hjyy.storage import p11_contacts
        extra = await db.chat(p11_contacts.snapshot, pid, codec, int(time.time()), online, clear)
        for key, fields in extra.items():
            result.setdefault(key, {}).update(fields)
        from hjyy.sync.p12_pvp_guild import enemy_snapshot
        result['friends'].update(await db.chat(enemy_snapshot, pid, codec))
        return result

    def remember(self, pid):
        """Call on character activation, or with a trusted local character list."""
        if not _pid(pid):
            raise ValueError('invalid_character')
        self._known.add(pid)

    def mute(self, pid, enabled=True):
        """Local server policy only. No chat string is interpreted as a command."""
        self.remember(pid)
        (self._muted.add if enabled else self._muted.discard)(pid)

    def block(self, peers, session_id, target, enabled=True):
        pid = _sender(peers, session_id).pid
        _pair(pid, target)
        if target not in self._known and target not in peers:
            raise ValueError('unknown_target')
        (self._blocks.add if enabled else self._blocks.discard)((pid, target))

    def blocked_pair(self, first, second):
        """The same owner-loaded blacklist governs direct invitations."""
        return (first, second) in self._blocks or (second, first) in self._blocks

    def _allowed(self, sender, recipient, channel, instance, axis):
        if (recipient.pid, sender) in self._blocks:
            return False
        if channel == 'personal':
            return (sender, recipient.pid) not in self._blocks
        if channel == 'space':
            point = _position(recipient.position)
            return (instance is not None and instance == recipient.instance
                    and point is not None and axis is not None
                    and math.dist(axis, point) <= NEARBY_RADIUS)
        return channel in ('world', 'guild') or channel in MEMBER_CHANNELS

    def submit(self, peers, session_id, data, codec, *, request_id=None, defer_world=False,
               offline=None, guild_members=None, members=None, cooldown=None):
        """Accept only routing fields and text. No client metadata is copied."""
        if not isinstance(data, dict):
            return Result('invalid_request')
        channel = _text(data.get('c', data.get('channel')))
        if 'channel' in data and _text(data['channel']) != channel:
            return Result('invalid_channel')
        if 'msg_type' in data and (type(data['msg_type']) is not int
                                   or data['msg_type'] != NORMAL_MESSAGE):
            return Result('unsupported_content')
        target = None
        if 'to_pid' in data:
            # friend_chat_handler.py:307 forwards the selected contact's server.
            # A foreign target must never resolve to a local character by accident.
            if (self.persistent and 'to_hostnum' in data
                    and (type(data['to_hostnum']) is not int or data['to_hostnum'] != self.hostnum)):
                return Result('invalid_target')
            try:
                target = codec.parse(data['to_pid'])
            except ValueError:
                return Result('invalid_target')
        return self.send(peers, session_id, channel, data.get('msg'),
                         target=target, request_id=request_id, defer_world=defer_world, offline=offline,
                         guild_members=guild_members, members=members, cooldown=cooldown)

    def send(self, peers, session_id, channel, text, *, target=None, request_id=None,
             defer_world=False, offline=None, guild_members=None, members=None, cooldown=None):
        try:
            sender = _sender(peers, session_id)
        except ValueError:
            return Result('not_online')
        pid = sender.pid
        self._known.update(peers)
        if channel == 'guild' or channel in MEMBER_CHANNELS:
            allowed = guild_members if channel == 'guild' else members
            if allowed is None:
                return Result('invalid_channel')
            if pid not in allowed:
                return Result('no_membership')
            peers = {key: peer for key, peer in peers.items() if key in allowed}
        elif channel not in ('world', 'space', 'personal'):
            return Result('invalid_channel')
        if pid in self._muted:
            return Result('muted')
        text = _text(text)
        if text is None or not text.strip() or not text.isprintable():
            return Result('invalid_text')
        if len(text) > (self.limits[1] if channel == 'personal' else self.limits[0]):
            return Result('too_long')
        # The client's display ID is local to its UI. Only the caller can supply
        # an operation key that it knows will survive retry or reconnect.
        if request_id is not None:
            if not ((type(request_id) is str and 0 < len(request_id) <= 64)
                    or (type(request_id) is int and 0 <= request_id < 2**63)):
                return Result('invalid_request')
            if request_id in self._recent.get(pid, ()):
                return Result('duplicate')
        axis = _position(sender.position) if channel == 'space' else None
        if channel == 'space' and (axis is None or sender.instance is None):
            return Result('missing_position')
        other = None
        if channel == 'personal':
            if not _pid(target) or target == pid:
                return Result('invalid_target')
            other = peers.get(target)
            if other is None:
                if not self.persistent or offline is None or offline.pid != target:
                    if self.persistent or target not in self._known:
                        return Result('unknown_target')
                    return Result('offline')
                recipients = (sender,)
            else:
                if other.pid != target or other.session_id == sender.session_id:
                    return Result('invalid_target')
                if not self._allowed(pid, other, channel, sender.instance, axis):
                    return Result('blocked')
                recipients = (sender, other)
        elif target is not None:
            return Result('invalid_target')
        else:
            recipients = tuple(p for key, p in peers.items() if p.pid == key
                               and self._allowed(pid, p, channel, sender.instance, axis))
        now = self._clock()
        delay = self.interval if cooldown is None else cooldown
        if self.persistent and channel == 'personal':
            delay = 0
        if channel == 'space' and self.space_cooldown:
            delay = self.space_cooldown(sender.profile.level)
        if now - self._last.get((pid, channel), -math.inf) < delay:
            return Result('rate_limited')
        message = Message(next(self._numbers), channel, sender.profile,
                          other.profile if other else offline, text, int(time.time()),
                          sender.instance, axis)
        if channel == 'personal' and self.persistent:
            # Do not expose an echo, unread marker or retry key before SQLite commits.
            return Result('ok', message, recipients)
        if channel != 'world' or not defer_world:
            self.accept(message, request_id)
        if other:
            key = _pair(pid, target)
            self._messages.setdefault(key, deque(maxlen=self.history_limit)).append(message)
        return Result('ok', message, recipients)

    def accept(self, message, request_id):
        """Mark a validated message once. Failed debits must not consume retries."""
        pid = message.sender.pid
        self._last[pid, message.channel] = self._clock()
        if request_id is not None:
            self._recent.setdefault(pid, deque(maxlen=RETRY_WINDOW)).append(request_id)

    def history(self, peers, session_id, target, *, page=0, page_size=20):
        """Newest page first, chronological order within a page."""
        pid = _sender(peers, session_id).pid
        return self._page(pid, target, page, page_size)

    def _page(self, pid, target, page, page_size):
        if type(page) is not int or page < 0 or type(page_size) is not int or page_size < 1:
            raise ValueError('invalid_page')
        messages = tuple(self._messages.get(_pair(pid, target), ()))
        end = max(0, len(messages) - page * page_size)
        return messages[max(0, end - page_size):end]

    def history_payload(self, peers, session_id, target, codec, *, page=0, page_size=20):
        """The local simulator's event data. Android history packing is unconfirmed."""
        pid = _sender(peers, session_id).pid
        rows = self._page(pid, target, page, page_size)
        items = [dict(self._fields(row, pid, codec), time=row.timestamp) for row in rows]
        return dict(to_pid=codec.wire(target), page=page, c=items)

    def unread(self, peers, session_id, target):
        return self.read(peers, session_id, target, 0)

    def read(self, peers, session_id, target, num=None):
        """Consume up to num retained incoming messages, never outgoing echoes."""
        pid = _sender(peers, session_id).pid
        if num is not None and (type(num) is not int or num < 0):
            raise ValueError('invalid_count')
        messages = self._messages.get(_pair(pid, target), ())
        mark = self._read.get((pid, target), 0)
        pending = [m.number for m in messages if m.sender.pid == target and m.number > mark]
        count = len(pending) if num is None else min(num, len(pending))
        if count:
            self._read[pid, target] = pending[count - 1]
        return len(pending) - count

    def payload(self, peers, result, recipient, codec):
        """Build one fresh dictionary after checking the intended live session again."""
        message = result.message
        if result.status != 'ok' or not message or recipient not in result.recipients:
            return None
        current = peers.get(recipient.pid)
        if (not current or current.pid != recipient.pid
                or current.session_id != recipient.session_id
                or current.guid != recipient.guid or current.epoch != recipient.epoch):
            return None
        if not self._allowed(message.sender.pid, current, message.channel,
                             message.instance, message.axis):
            return None
        return self._fields(message, current.pid, codec)

    def notice(self, sender, detail, codec):
        """Private feedback for the current operator. No chat state is changed."""
        message = Message(0, 'space', sender.profile, None, detail, int(time.time()),
                          sender.instance, sender.position)
        return self._fields(message, sender.pid, codec)

    def _fields(self, message, pid, codec):
        data = self._body(message.sender, message.channel, message.text, codec)
        if message.axis is not None:
            data['axis'] = list(message.axis)
        if message.target:
            unread = pid == message.target.pid and (
                message.number > self._read.get((pid, message.sender.pid), 0))
            data.update(to_pid=codec.wire(message.target.pid), to_name=message.target.nickname,
                        unread=int(unread), time=message.timestamp)
        return data

    def stored_fields(self, row, pid, codec):
        sender = Profile(row['sender'], row['nickname'], row['level'], row['school'], row['body_type'])
        return dict(self._body(sender, 'personal', row['body'], codec),
                    time=row['sent_ms'] // 1000, to_pid=codec.wire(row['target']),
                    to_name=row['to_name'], unread=row['unread'] if pid == row['target'] else 0)

    def _body(self, sender, channel, text, codec):
        sender_id = codec.wire(sender.pid)
        data = dict(c=channel, channel=channel, msg=text,
                    entity_id=sender_id, user_id=sender_id, nickname=sender.nickname,
                    school_id=sender.school, body_type=sender.body_type, level=sender.level,
                    sent_by_player=1, system=0, msg_type=NORMAL_MESSAGE)
        if self.hostnum is not None:
            data['hostnum'] = self.hostnum
        return data
