"""TW 63.1.1.79 local scene interactions. server-only draft.

The wire evidence and validation rules are alongside each handler. The actor
incarnation, not a supplied map, GUID or client transform, scopes every lookup.
SERVER_DRAFT_POLICY: serialize a local interaction, lock all participating
characters by GUID and persist their mirrors in one checkpoint transaction.
Consent is addressed to the current sessions only and expires on transition.
"""

import asyncio
import math
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from uuid import uuid4

from hjyy.storage.lunjian import save_opponent
from hjyy.sync.schema import View
from hjyy.sync.store import Conflict, _dump
from .airborne import Airborne
from .movement import movement_delivery


@dataclass(slots=True)
class Local:
    epoch: int
    scene: int
    offers: dict = field(default_factory=dict)
    shoot: tuple | None = None
    last_shot: tuple | None = None
    emotion: tuple | None = None
    aimed: tuple | None = None
    navigating: int = 0
    last_y: float | None = None
    dropped: float = 0.0
    drop_until: float = 0.0
    weather_slot: int = -1
    override: int | None = None
    fall_slots: tuple = ()
    stand_at: tuple | None = None
    unstuck_until: float = 0.0


@dataclass(slots=True)
class Realm:
    tw: object
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: dict = field(default_factory=dict)
    actors: dict = field(default_factory=dict)
    swimming: dict = field(default_factory=dict)
    weather: dict = field(default_factory=dict)
    weather_slot: int = -1
    opened: int = field(default_factory=lambda: int(time.time()))
    tickets: dict = field(default_factory=dict)


class Refused(Exception):
    def __init__(self, reason, *reply):
        super().__init__(reason)
        self.reason = reason
        self.reply = reply


def realm(world):
    data = getattr(world, '_p10_scene', None)
    if data is None:
        data = world._p10_scene = Realm(world.tw)
    elif data.tw is not world.tw:
        data.tw = world.tw
        data.actors.clear()
        data.tickets.clear()
        data.weather_slot = -1
    return data


def local(world, player):
    users = realm(world).users
    actor = player.actor
    item = users.get(actor.guid)
    if item is None or item.epoch != player.view.epoch or item.scene != actor.body.spaceno:
        users[actor.guid] = item = Local(player.view.epoch, actor.body.spaceno)
    return item


def root(player, key):
    props = player.actor.properties
    return props.snapshot_root(key, View.OWNER) if props.has_root(key) else {}


def eid(player):
    return player.actor.entity.wire_id


def active(world, player):
    return (world.players.get(player.actor.guid) is player and not player.pending
            and player.session.state == 'IN_GAME' and not getattr(player, 'pending_finish', None))


def close_to(pos, actual, radius):
    return (type(pos) in (tuple, list) and len(pos) == 3 and all(
        type(x) in (int, float) and -1e9 < x < 1e9 for x in pos)
        and math.dist(actual, pos) <= radius)


def nearby(world, player, target, radius=6.0):
    """Both AOI subscriptions must still refer to the same incarnation."""
    if (target is None or player is target or not active(world, target)
            or target.actor.body.spaceno != player.actor.body.spaceno
            or getattr(player, 'space_id', None) != getattr(target, 'space_id', None)):
        return False
    for sender, receiver in ((player, target), (target, player)):
        member = sender.view.members.get(receiver.actor.guid)
        if not member or member.actor is not receiver.actor:
            return False
    return math.dist(player.actor.body.position, target.actor.body.position) <= radius


def engaged(player):
    mount = root(player, 'mount')
    interaction = root(player, 'interactcom')
    return bool(mount.get('couple_riding_master') or mount.get('couple_riding_followers')
                or interaction.get('chair_info') or interaction.get('boat_info')
                or root(player, 'fall').get('help_target'))


def anchored(player):
    """Seat subscribers follow their server-held vehicle, not independent input."""
    info = root(player, 'interactcom')
    return bool(root(player, 'mount').get('couple_riding_master')
                or info.get('chair_info')
                or info.get('boat_info') and (len(info['boat_info']) > 3 or info.get('boat_pos_idx') != 0))


def mobile(player):
    return (not player.combat.forbid_move and not player.combat.in_battle
            and not player.combat.cast and not player.air.active
            and root(player, 'attr').get('HP', 0) > 0)


def idle(player):
    return (mobile(player) and not engaged(player)
            and not root(player, 'mount').get('is_riding')
            and not root(player, 'fall').get('is_disabled'))


def by_id(world, wire):
    if type(wire) is bytes and wire:
        return next((p for p in world.players.values() if eid(p) == wire and active(world, p)), None)


def _related(world, player, args):
    # Only server-side relationships and the two direct entity arguments can
    # add a participant. A packet cannot nominate a whole list of players.
    links = {v for v in args[:2] if type(v) is bytes and v}
    mount, fall = root(player, 'mount'), root(player, 'fall')
    links.update(mount.get('couple_riding_followers', {}))
    links.update(fall.get('recover_mates', {}).values())
    links.update((mount.get('couple_riding_master'), fall.get('help_target')))
    boat = root(player, 'interactcom').get('boat_info')
    for offer in local(world, player).offers.values():
        links.add(offer[0])
    people = {player.actor.guid: player}
    for other in world.players.values():
        if other is player or not active(world, other):
            continue
        if (eid(other) in links or
                boat and root(other, 'interactcom').get('boat_info') == boat):
            people[other.actor.guid] = other
    return people


def offer(world, player, kind, sender, duration, *values):
    local(world, player).offers[kind] = (eid(sender), sender.actor.guid, sender.view.epoch,
                                         time.monotonic() + duration, values)


_UNSPECIFIED = object()


def proposed(world, player, kind, wire=_UNSPECIFIED):
    item = local(world, player).offers.get(kind)
    if wire is not _UNSPECIFIED and (type(wire) is not bytes or not item or item[0] != wire):
        return None, ()
    if not item or item[3] < time.monotonic():
        return None, ()
    sender = by_id(world, item[0])
    if sender and sender.actor.guid == item[1] and sender.view.epoch == item[2]:
        return sender, item[4]
    return None, ()


def _apply(state, patch):
    for key, fields in patch.items():
        if key == 'buffs_data':
            state[key] = fields
        else:
            state.setdefault(key, {}).update(fields)
    return b'scene'


async def finish_locked(coro, name):
    """Keep the caller's locks until SQLite and all live publications finish."""
    pending = asyncio.create_task(coro, name=name)
    cancelled = False
    while not pending.done():
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            cancelled = True
    result = pending.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


def _invalidate(player):
    # Closing the session disables further RPCs while the normal disconnect
    # path retires its subscriptions. Never write old logout data on top.
    player.session.checkpoint_invalid = True
    player.session.state = 'CLOSED'
    player.session.conn.abort()


async def commit(world, writes):
    """Validate detached mirrors. An exception before commit publishes none."""
    if not writes:
        return ()
    (first, updates), *others = writes
    if len({p.actor.guid for p, _ in writes}) != len(writes):
        raise RuntimeError('Duplicated scene participant')
    if not all(active(world, p) and p.lock.locked() for p, _ in writes):
        raise Refused('expired_participant')
    operation = 'scene:' + uuid4().hex
    if not others:
        return (await world.change_locked(first, operation, lambda doc: _apply(doc, updates)),)
    mirrors = [(p, p.actor.properties.fork(), patch) for p, patch in others]
    receipts = []
    checking = first

    def save(db, entity, saved):
        nonlocal checking
        # save_opponent performs version/revision comparison in the same DB
        # transaction. No inventory or level changes are made on peer mirrors.
        for player, draft, patch in mirrors:
            checking = player
            if not draft.revision:
                # An online recipient may never have made a first change.
                # Seed revision zero in this transaction only, never overwrite
                # an existing checkpoint. save_opponent still checks CAS.
                db.execute('INSERT OR IGNORE INTO sync_state VALUES (?,?,?,?)',
                           (draft.entity_id, draft.version, 0, _dump(draft.snapshot(View.STORE))))
            receipts.append(save_opponent(db, draft, operation,
                                          lambda doc, patch=patch: _apply(doc, patch)))

    def publish():
        failures = []
        for player, draft, _ in mirrors:
            try:
                player.actor.properties.publish(draft)
            except (Exception, asyncio.CancelledError) as exc:
                _invalidate(player)
                failures.append(exc)
        if failures:
            raise failures[0]

    async def write():
        state = first.actor.properties
        previous = state.revision
        try:
            primary = await world.change_locked(first, operation, lambda doc: _apply(doc, updates),
                                                extra_commit=save)
        except Conflict:
            # The failed CAS rolls back every write. Only the stale participant
            # needs a new login snapshot before another attempt.
            _invalidate(checking)
            raise
        except (Exception, asyncio.CancelledError):
            # The DB call can itself raise after commit. A prepared opponent
            # receipt alone does not prove commit: the transaction may roll back.
            if state.revision == previous + 1:
                publish()
            elif receipts and hasattr(world.app.db, 'chat'):
                try:
                    committed = await world.app.db.chat(lambda db: db.execute(
                        'SELECT 1 FROM sync_results WHERE entity=? AND operation=?',
                        (state.entity_id, operation)).fetchone())
                except (Exception, asyncio.CancelledError):
                    for player, _ in writes:
                        _invalidate(player)
                    raise
                if committed:
                    _invalidate(first)
                    publish()
            raise
        publish()
        return (primary, *receipts)

    return await finish_locked(write(), 'scene-commit')


async def finish(world, receipts, *people):
    for p in people:
        if active(world, p):
            async with movement_delivery(p.session):
                await world.flush_owner(p)
    for receipt in receipts:
        await world.app.db.delivered(receipt)


async def deliver(player, *reply):
    if reply and player.session.state == 'IN_GAME':
        async with movement_delivery(player.session):
            await player.session.reply(*reply)


def observe(world, player, now):
    """Only stand-alone scene callers supply their own checked pose pair.

    A world with Airborne but travel checks disabled cannot certify any
    fall. Never fall back to comparing unchecked live coordinates.
    """
    if player.travel is not None or isinstance(player.air, Airborne):
        return
    data = local(world, player)
    height = player.actor.body.position[1]
    if data.last_y is not None and height != data.last_y:
        data.dropped = max(0., data.last_y - height)
        data.drop_until = now + 2. if data.dropped else 0.
    data.last_y = height


def leave(world, player):
    data = getattr(world, '_p10_scene', None)
    if not data:
        return
    data.users.pop(player.actor.guid, None)
    for key, item in list(data.tickets.items()):
        if item[0] == player.actor.guid:
            del data.tickets[key]
    for key, item in list(data.swimming.items()):
        if item[0] == player.actor.guid:
            del data.swimming[key]
    for other in data.users.values():
        for kind, item in list(other.offers.items()):
            if item[1] == player.actor.guid:
                del other.offers[kind]


def candidates(world, scene_id):
    from . import p10_scene_seats
    return p10_scene_seats.candidates(world, scene_id)


def cancel_action(world, player):
    from . import p10_scene_actions
    p10_scene_actions.end_emotion(player, local(world, player))


async def tick_locked(world, player, now):
    from . import p10_scene_actions, p10_scene_fall, p10_scene_rides, p10_scene_seats
    if not active(world, player) or not player.actor.properties.has_root('fall'):
        return
    data = local(world, player)
    for kind, entry in list(data.offers.items()):
        if entry[3] < now:
            del data.offers[kind]
    await p10_scene_actions.tick(world, player, data, now)
    await p10_scene_fall.tick(world, player, data)
    await p10_scene_rides.tick(world, player, data)
    await p10_scene_seats.tick(world, player, data)


# PropValue.ivalue carries both integer arguments and TW's bool arguments.
# Normalize only positions verified as booleans. Arbitrary truthy values must
# never authorize a payment, invitation, or rescue.
_FLAGS = {
    'rpc_check_change_move_speed': (0,),
    'fall_set_forbid_disabled': (0,),
    'fall_report_distance': (1, 2),
    'fall_confirm_sit_request': (0,),
    'rpc_interactcom_sit_down': (3, 6),
    'rpc_interactcom_boat_confirm_attach': (3,),
    'interactcom_boat_reply_invitation': (1,),
    'rpc_interactcom_boat_exchange_pos_accept': (2,),
    'rpc_interactcom_boat_detach_client': (0,),
}


def _normalize(name, args):
    indices = _FLAGS.get(name)
    if not indices:
        return args
    return tuple(bool(v) if i in indices and type(v) is int and v in (0, 1) else v
                 for i, v in enumerate(args))


async def request(session, name, args):
    from . import p10_scene_actions, p10_scene_fall, p10_scene_rides, p10_scene_seats
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session or not active(world, player):
        return
    if name.startswith('fall_'):
        service = p10_scene_fall
    elif 'couple_ride' in name:
        service = p10_scene_rides
    elif 'interactcom' in name or name == 'chat_send_ai_event':
        service = p10_scene_seats
    else:
        service = p10_scene_actions
    # Acquire by GUID, matching the existing lunjian settlement order.
    async with realm(world).lock, AsyncExitStack() as stack:
        party = _related(world, player, args) if service is not p10_scene_actions else {
            player.actor.guid: player}
        for guid in sorted(party):
            await stack.enter_async_context(party[guid].lock)
        if not active(world, player):
            return
        try:
            await service.handle(world, player, local(world, player), name, _normalize(name, args))
        except Refused as error:
            session.log('protocol', event='scene_request_refused', rpc_name=name, reason=error.reason)
            await deliver(player, *error.reply)
