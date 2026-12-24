"""Independent 论剑 arenas and adapters for the shared combat entry. server-only draft.

One battle owns one fresh space_id in a lunjian arena scene (1005 or 1066,
scene_info space_type 6). Side one spawns at the row's pos_1, side two at
pos_2, facing the scene_info entrance yaw. Only the two sides of the same
battle may damage each other, and only while both stand in that arena.

Battle HP is kept here, not in attr: validate_live accepts a dead_client_info
only with a monster killer, so a PvP death cannot be persisted. The shared
combat entry decides what the clients see (rules.GAPS['pvp_death_property']).

Lock discipline: never hold two player locks. Settlement uses one durable
operation key per battle and character, so a repeated settle returns the
stored receipt instead of counting the result twice.
"""
import asyncio
from dataclasses import dataclass, field
import time
from weakref import WeakKeyDictionary

from hjyy.protocol.entity_id import new_id
from hjyy.sync.lunjian import ROOT
from hjyy.sync.schema import View
from . import lunjian as rules
from .movement import MoveError, movement_delivery

ENTERING, FIGHTING, ENDED, SETTLED, ABANDONED, CLOSED = (
    'entering', 'fighting', 'ended', 'settled', 'abandoned', 'closed')
# Server scheduling only, not a game rule. Table timings are read from lunjian[1].
POLL_SECONDS = 0.2
_STATES = WeakKeyDictionary()


@dataclass(eq=False)
class Side:
    guid: int
    pid: bytes
    player: object
    point: tuple
    origin: tuple | None = None
    hp: int = 0
    hp_max: int = 0
    entered: bool = False
    settled: bool = False
    returned: bool = False


@dataclass(eq=False)
class Battle:
    id: str
    arena: int
    space_id: bytes
    yaw: float
    sides: dict
    created: float
    state: str = ENTERING
    winner: int | None = None
    started: float = 0.0
    return_at: float = 0.0
    reason: str = ''
    record: dict | None = None

    def other(self, guid):
        return next(side for key, side in self.sides.items() if key != guid)


@dataclass(eq=False)
class State:
    world: object
    queue: dict = field(default_factory=dict)
    battles: dict = field(default_factory=dict)
    by_guid: dict = field(default_factory=dict)
    records: dict = field(default_factory=dict)
    opened: int = 0
    task: asyncio.Task | None = None

    def ensure_loop(self):
        if (self.queue or self.battles) and (self.task is None or self.task.done()):
            self.task = asyncio.get_running_loop().create_task(self._loop(), name='lunjian')

    async def _loop(self):
        from . import lunjian_match
        while self.queue or self.battles:
            try:
                await lunjian_match.tick(self.world)
            except Exception as exc:
                self.world.app.gaps.error(exc)
            await asyncio.sleep(POLL_SECONDS)


def state(world):
    current = _STATES.get(world)
    if current is None:
        current = _STATES[world] = State(world)
    return current


def peek(world):
    return _STATES.get(world)


async def close(world):
    current = _STATES.pop(world, None)
    if current and current.task:
        current.task.cancel()
        await asyncio.gather(current.task, return_exceptions=True)


def _live(world, side):
    player = side.player
    return (world.players.get(side.guid) is player and player.session.state == 'IN_GAME')


def _in_arena(world, battle, side):
    return _live(world, side) and side.entered and side.player.actor.body.spaceno == battle.arena


# ------------------------------------------------------------------ adapters


def battle_for(world, player):
    """The open battle of this exact Player object, or None."""
    current = peek(world)
    if current is None:
        return None
    battle = current.by_guid.get(player.actor.guid)
    if battle is None or battle.sides[player.actor.guid].player is not player:
        return None
    return battle


def candidates_for(world, viewer):
    """Visibility for a viewer inside a 论剑 arena. None leaves other scenes alone.

    The main controller calls this from World.candidates before the shared
    same-scene rule, as it does for dungeon instances.
    """
    arenas = rules.arenas(world.tw)
    if viewer.actor.body.spaceno not in arenas:
        return None
    battle = battle_for(world, viewer)
    if battle is None or viewer.actor.body.spaceno != battle.arena:
        return {}
    opponent = battle.other(viewer.actor.guid)
    if not _in_arena(world, battle, opponent) or opponent.player.pending:
        return {}
    return {opponent.player.actor.guid: opponent.player.actor}


def can_damage(world, attacker, target):
    """True only for the two sides of one fighting battle inside their arena."""
    if attacker is target:
        return False
    battle = battle_for(world, attacker)
    if battle is None or battle.state != FIGHTING or battle_for(world, target) is not battle:
        return False
    one, two = battle.sides[attacker.actor.guid], battle.sides[target.actor.guid]
    return all(_in_arena(world, battle, s) and not s.player.pending for s in (one, two))


def apply_damage(world, attacker, target, amount):
    """Server-computed damage from the shared combat entry. Never a client total.

    Returns None when refused, else dict(hp, hp_max, dead). The first death
    decides the verdict; settlement and return run from the arena loop.
    """
    if type(amount) is not int or amount <= 0 or not can_damage(world, attacker, target):
        return None
    battle = battle_for(world, attacker)
    side = battle.sides[target.actor.guid]
    side.hp = max(0, side.hp - amount)
    dead = side.hp == 0
    if dead:
        battle.state = ENDED
        battle.winner = attacker.actor.guid
        battle.reason = 'death'
        state(world).ensure_loop()
    return dict(hp=side.hp, hp_max=side.hp_max, dead=dead)


def on_player_offline(world, player):
    """World.leave hook. Drop a queued entry; an unfinished battle ends without a verdict."""
    current = peek(world)
    if current is None:
        return
    guid = player.actor.guid
    entry = current.queue.get(guid)
    if entry is not None and entry.player is player:
        del current.queue[guid]
    battle = battle_for(world, player)
    if battle is not None and battle.state in (ENTERING, FIGHTING):
        abandon(world, battle, 'offline')
    current.ensure_loop()


# ------------------------------------------------------------------ lifecycle


def abandon(world, battle, reason):
    battle.state = ABANDONED
    battle.reason = reason
    battle.return_at = time.monotonic() + rules.config(world.tw)['back_time']
    world.app.gaps.record('lunjian', 'battle', f'abandoned_{reason}')


def open_battle(world, first, second):
    """Register a battle for two queue entries. No await: the pair is claimed atomically."""
    current = state(world)
    tw = world.tw
    arenas = rules.arenas(tw)
    arena = arenas[current.opened % len(arenas)]
    current.opened += 1
    raw = new_id()
    # teams.profile reads visits.instances[scene] for any member's scene.
    world.visits.instances.setdefault(arena, raw)
    points = rules.spawn_points(tw, arena)
    entry = world.scenes.entrance(arena)
    battle = Battle(id=raw.hex(), arena=arena, space_id=world.app.codec.wire(raw),
                    yaw=float(entry['yaw'] or 0.0), created=time.monotonic(),
                    sides={e.guid: Side(e.guid, e.pid, e.player, points[i])
                           for i, e in enumerate((first, second))})
    current.battles[battle.id] = battle
    for guid in battle.sides:
        current.by_guid[guid] = battle
    return battle


async def _deliver(world, player, receipt, *rpc):
    session = player.session
    async with movement_delivery(session):
        await world.flush_owner(player)
        if rpc:
            await session.reply(*rpc)
    await session.app.db.delivered(receipt)


async def enter_locked(world, battle, side):
    """Caller holds side.player.lock. Clear the queue flags, then move into the arena."""
    player = side.player
    body = player.actor.body
    side.origin = (body.spaceno, tuple(map(float, body.position)), float(body.yaw))
    attr = player.actor.properties.snapshot_root('attr', View.OWNER)
    side.hp, side.hp_max = attr['HP'], attr['HP_MAX']

    def mutate(data):
        root = data[ROOT]
        root['is_in_map'] = 0
        root['match_time'] = 0
        return b'lunjian_enter'

    receipt = await world.change_locked(player, f'lunjian:enter:{battle.id}', mutate)
    await _deliver(world, player, receipt, 'lunjian_do_event', rules.event(rules.E_ENTER_BATTLE))
    await world.visits.story_transfer(player, battle.arena, side.point, battle.yaw,
                                      'lunjian_enter', space_id=battle.space_id)
    side.entered = True


async def settle(world, battle):
    """Write each side's result once. Repeated calls change nothing."""
    if battle.state != ENDED:
        return battle.record
    now = time.time()
    loser = battle.other(battle.winner).guid
    if battle.record is None:
        battle.record = dict(id=battle.id, arena=battle.arena,
                             winner=battle.sides[battle.winner].pid, loser=battle.sides[loser].pid,
                             finished=int(now), reason=battle.reason,
                             score_delta='pending_verification', sides={})
        state(world).records[battle.id] = battle.record
    for side in battle.sides.values():
        if side.settled:
            continue
        if not _live(world, side):
            world.app.gaps.record('lunjian', 'settle', 'offline_side')
            side.settled = True
            continue
        async with side.player.lock:
            if not _live(world, side) or side.settled:
                continue
            try:
                await _settle_locked(world, battle, side, side.guid == battle.winner, now)
            except (ValueError, ConnectionError, TimeoutError) as exc:
                # Nothing was committed for this side. Do not retry every tick.
                world.app.gaps.error(exc, side.player.session)
                battle.record['sides'][side.pid] = None
                side.settled = True
    battle.state = SETTLED
    battle.return_at = time.monotonic() + rules.config(world.tw)['back_time']
    return battle.record


async def _settle_locked(world, battle, side, won, now):
    player = side.player

    def mutate(data):
        rules.settle_root(data[ROOT], won, now)
        return b'lunjian_settle'

    receipt = await world.change_locked(player, f'lunjian:settle:{battle.id}', mutate)
    base = player.actor.properties.snapshot_root('base', View.OWNER)
    root = player.actor.properties.snapshot_root(ROOT, View.OWNER)
    battle.record['sides'][side.pid] = dict(
        pid=side.pid, school=base['school'], body_type=base['body_type'],
        nickname=base['nickname'], score=root['score'], won=won)
    side.settled = True
    player.session.log('protocol', event='lunjian_settle', battle=battle.id, won=won)
    await _deliver(world, player, receipt)


async def return_side(world, battle, side):
    """Send one side back to where it stood before the arena."""
    if side.returned or not _live(world, side):
        side.returned = True
        return
    player = side.player
    async with player.lock:
        if side.returned or not _live(world, side):
            side.returned = True
            return
        side.returned = True
        if not side.entered or player.actor.body.spaceno != battle.arena:
            return
        scene, xyz, yaw = world.visits.return_point(player, side.origin)
        try:
            await world.visits.story_transfer(player, scene, xyz, yaw, 'lunjian_return')
        except MoveError:
            world.app.gaps.record('lunjian', 'return', 'transfer_refused', session=player.session)


def close_battle(world, battle):
    current = state(world)
    battle.state = CLOSED
    current.battles.pop(battle.id, None)
    for guid in battle.sides:
        if current.by_guid.get(guid) is battle:
            del current.by_guid[guid]


async def tick_battles(world, now):
    current = state(world)
    for battle in list(current.battles.values()):
        sides = list(battle.sides.values())
        if battle.state == ENTERING:
            if all(_in_arena(world, battle, s) and not s.player.pending for s in sides):
                battle.state = FIGHTING
                battle.started = now
            elif any(s.entered and _live(world, s) and not s.player.pending
                     and s.player.actor.body.spaceno != battle.arena for s in sides):
                abandon(world, battle, 'left')
        elif battle.state == FIGHTING:
            if any(not _in_arena(world, battle, s) for s in sides):
                abandon(world, battle, 'left')
        if battle.state == ENDED:
            await settle(world, battle)
        if battle.state in (SETTLED, ABANDONED) and now >= battle.return_at:
            for side in sides:
                await return_side(world, battle, side)
            close_battle(world, battle)
