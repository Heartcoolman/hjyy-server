"""Independent 论剑 arenas and adapters for the shared combat entry. server-only draft.

One battle owns one fresh space_id in a lunjian arena scene (1005 or 1066,
scene_info space_type 6). Side one spawns at the row's pos_1, side two at
pos_2, facing the scene_info entrance yaw. Only the two sides of the same
battle may damage each other, and only while both stand in that arena.

Battle HP is kept here, not in attr: validate_live accepts a dead_client_info
only with a monster killer, so a PvP death cannot be persisted. The shared
combat entry decides what the clients see (rules.GAPS['pvp_death_property']).

Both character locks are acquired in GUID order for settlement, as in
imp_combat. One transaction records both results, scores and rewards under the
same battle id, each side computed from the other's pre-match score.

A disconnect follows SERVER_DRAFT_POLICY lunjian.disconnect. 'void' records
nothing. 'forfeit' makes the absent side of a started duel lose; its document
is then the companion write and World.leave waits for the commit.
The view epoch changes on every transfer, including a new copy of the same map.
"""
import asyncio
from dataclasses import dataclass, field
import time
from weakref import WeakKeyDictionary

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import new_id
from hjyy.storage.lunjian import save_opponent
from hjyy.sync.live import validate_live
from hjyy.sync.lunjian import ARENA, ROOT
from hjyy.sync.nested import child_writes
from hjyy.sync.schema import View
from . import airwalls, draft_policy, lunjian as rules
from .movement import MoveError, movement_delivery
from .visibility import frame

ENTERING, PREPARING, FIGHTING, ENDED, SETTLED, ABANDONED, CLOSED = (
    'entering', 'preparing', 'fighting', 'ended', 'settled', 'abandoned', 'closed')
# arena_consts.py, ArenaService.arena_do_event:212 and arena_top.py:595–708.
BEGIN, REMOVE_BARRIER, PREPARE, BATTLE_END, GET_PREPARE, PLAYER_INFO, BATTLE_STATE = 1, 2, 3, 4, 5, 7, 11
# TW 63.1.1.79 server-only draft. LunjianResultUI.__init__:23 sets
# _time_leave_left=10. :271,288 tick once a second until close. Use the
# running timer for a displayed verdict, lunjian[1].back_time for abandon.
RESULT_SECONDS = 10
# Server scheduling only, not a game rule.
POLL_SECONDS = 0.2
_STATES = WeakKeyDictionary()


@dataclass(eq=False)
class Side:
    guid: int
    pid: bytes
    player: object
    point: tuple
    source_epoch: int
    source_wei: int
    tier: int = 0
    origin: tuple | None = None
    hp: int = 0
    hp_max: int = 0
    entered: bool = False
    prepared: bool = False
    profiles_sent: bool = False
    epoch: int | None = None
    returned: bool = False
    leave_requested: bool = False
    gone: bool = False  # forfeit policy only: disconnected, not required in the arena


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
    prepare_until: float = 0.0
    prepare_end_time: int = 0
    battle_time: int = 0
    return_at: float = 0.0
    reason: str = ''
    record: dict | None = None

    def other(self, guid):
        return next(side for key, side in self.sides.items() if key != guid)

    def vitals(self, player):
        side = self.sides[player.actor.guid]
        return side.hp, side.hp_max

    def heal(self, world, player, amount):
        if (amount > 0 and battle_for(world, player) is self
                and can_damage(world, player, self.other(player.actor.guid).player)):
            side = self.sides[player.actor.guid]
            side.hp = min(side.hp_max, side.hp + amount)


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
    if not _STATES:
        return None
    return _STATES.get(world) if hasattr(world, '__weakref__') else None


async def close(world):
    current = peek(world)
    if current and current.task:
        current.task.cancel()
        await asyncio.gather(current.task, return_exceptions=True)
    if current:
        for battle in current.battles.values():
            airwalls.ledger(world).clear((battle.arena, bytes.fromhex(battle.id)))
    _STATES.pop(world, None)


def _live(world, side):
    player = side.player
    return (world.players.get(side.guid) is player and player.session.state == 'IN_GAME')


def _in_arena(world, battle, side):
    return (_live(world, side) and side.entered and side.player.view.epoch == side.epoch
            and side.player.actor.body.spaceno == battle.arena
            and battle_for(world, side.player) is battle)


# hit_server.behit_packed:652 consumes hit amounts. Remaining HP is an
# attr_base property. Keep the overlay on each specific AOI subscription,
# separate from persistence and from the shared public event stream.
def terminal_hit(players, target):
    for viewer in players:
        sub = viewer.view if viewer is target else viewer.view.members.get(target.actor.guid)
        if sub and (viewer is target or getattr(sub, 'actor', None) is target.actor):
            viewer.view.duel_terminal = (target.actor, sub)


async def flush_vitals(world, viewer):
    from . import p11_spar
    view = viewer.view
    previous = getattr(view, 'duel_shown', {})
    final = getattr(view, 'duel_terminal', None)
    if final:
        view.duel_terminal = None
    active = {}
    duel = battle_for(world, viewer)
    if duel and duel.state == FIGHTING and can_damage(world, viewer, duel.other(viewer.actor.guid).player):
        active = {s.guid: (s.player.actor, s.hp, s.hp_max) for s in duel.sides.values()}
    elif (spar := p11_spar.battle_for(world, viewer)) and world.p11_team.spar.valid(spar):
        active = {p.actor.guid: (p.actor, spar.hp[pid], spar.maximum[pid])
                  for pid, p in spar.players.items()}
    if not (active or previous or final):
        return
    shown = {}
    keys = previous.keys() | active.keys()
    if final:
        keys.add(final[0].guid)
    for guid in keys:
        owner = guid == viewer.actor.guid
        subscription = view if owner else view.members.get(guid)
        actor = viewer.actor if owner else getattr(subscription, 'actor', None)
        if not actor:
            continue
        before = previous.get(guid)
        if before and before[0] is not subscription:
            before = None
        terminal = final and final[0] is actor and final[1] is subscription
        current = active.get(guid)
        if current and current[0] is not actor:
            current = None
        if not (before or current or terminal):
            continue
        public = actor.properties.snapshot_root('attr', View.OWNER if owner else View.OBSERVER)
        if not {'HP', 'HP_MAX'} <= public.keys():
            continue
        original = {k: public[k] for k in ('HP', 'HP_MAX')}
        values = dict(HP=current[1], HP_MAX=current[2]) if current else original
        stamp = (subscription, actor.properties.revision, values)
        if current:
            shown[guid] = stamp
        if before == stamp and not terminal:
            continue
        # A fatal cue and a surrender/settlement can precede the next tick.
        # Deliver zero before restoring, without entering persistent death.
        for attrs in ([dict(HP=0), values] if terminal else [values]):
            packet = pb.AoiProp(guid=guid)
            packet.props.extend(child_writes('attr', {}, attrs))
            await viewer.session.conn.send(*frame('update_aoi_props', packet))
    view.duel_shown = shown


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


def duel_for(world, player):
    """Both 1v1 modes own HP separately until their overlay is removed."""
    from . import p11_spar
    return battle_for(world, player) or p11_spar.battle_for(world, player)


def candidates_for(world, viewer):
    """Visibility for a viewer inside a 论剑 arena. None leaves other scenes alone.

    The main controller calls this from World.candidates before the shared
    same-scene rule, as it does for dungeon instances.
    """
    arenas = rules.arenas(world.tw)
    if viewer.actor.body.spaceno not in arenas:
        return None
    battle = battle_for(world, viewer)
    if battle is None:
        from . import p11_battlefield
        return p11_battlefield.watch_candidates(world, viewer)
    if (viewer.pending
            or not _in_arena(world, battle, battle.sides[viewer.actor.guid])):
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
    return all(_in_arena(world, battle, s) and not s.player.pending
               and s.pid not in world.teams.by_member and s.hp > 0 for s in (one, two))


def concede(world, player):
    # ArenaService.battle_end:155–157 has no arguments. Local policy:
    # only the two live paired players may concede an ongoing fight.
    battle = battle_for(world, player)
    if not battle or battle.state != FIGHTING:
        return False
    other = battle.other(player.actor.guid)
    if not can_damage(world, player, other.player):
        return False
    battle.state, battle.winner, battle.reason = ENDED, other.guid, 'concede'
    state(world).ensure_loop()
    return True


def apply_damage(world, attacker, target, amount, *, critical=False, blocked=False, now=None,
                 effects=None, pools=None, skill_id=0):
    """Server-computed damage from the shared combat entry. Never a client total.

    Returns None when refused, else dict(hp, hp_max, dead). The first death
    decides the verdict; settlement and return run from the arena loop.
    """
    if type(amount) is not int or amount <= 0 or not can_damage(world, attacker, target):
        return None
    battle = battle_for(world, attacker)
    side = battle.sides[target.actor.guid]
    from .battle_hits import Hit, duel_impact
    impact = duel_impact(world, battle, target, Hit(amount, critical, blocked, False),
                         now=now, effects=effects, pools=pools)
    side.hp = impact.hp
    dead = side.hp == 0
    if dead:
        terminal_hit((attacker, target), target)
        battle.state = ENDED
        battle.winner = attacker.actor.guid
        battle.reason = 'death'
        state(world).ensure_loop()
    return dict(hp=side.hp, hp_max=side.hp_max, dead=dead, hit=impact.hit)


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
    if battle is not None:
        disconnected(world, battle, battle.sides[guid])
    current.ensure_loop()


def disconnected(world, battle, side):
    """One duelist dropped. A server shutdown is never a forfeit."""
    if (battle.state in (FIGHTING, ENDED) and not any(s.gone for s in battle.sides.values())
            and draft_policy.load()['lunjian']['disconnect'] == 'forfeit'
            and not world.app._stopping.is_set()):
        side.gone = True
        if battle.state == FIGHTING:
            battle.state = ENDED
            battle.winner = battle.other(side.guid).guid
            battle.reason = 'forfeit'
    elif battle.state in (ENTERING, PREPARING, FIGHTING):
        abandon(world, battle, 'offline')


async def settle_disconnect(world, player):
    """World.leave waits here so a forfeit commits before the character can return."""
    battle = battle_for(world, player)
    if battle is not None and battle.state == ENDED and battle.sides[player.actor.guid].gone:
        await settle(world, battle)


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
    # Never publish the private match id as the global scene id.
    if arena not in world.visits.instances:
        world.visits.instances[arena] = new_id()
    points = rules.spawn_points(tw, arena)
    entry = world.scenes.entrance(arena)
    battle = Battle(id=raw.hex(), arena=arena, space_id=world.app.codec.wire(raw),
                    yaw=float(entry['yaw'] or 0.0), created=time.monotonic(),
                    sides={e.guid: Side(e.guid, e.pid, e.player, points[i], e.epoch, e.xiuwei, tier=e.tier)
                           for i, e in enumerate((first, second))})
    # ArenaTopUI:547 compares prepare_end_time with DateTimeManager.now.
    # Local policy uses arena[1].prepare_during. arena_related_space.py:84–85
    # uses lunjian.prepare_check_time only to check the preparation polygon.
    duration = tw.get('arena', 1)['prepare_during']
    battle.prepare_until = battle.created + duration
    battle.prepare_end_time = int(time.time() + duration)
    current.battles[battle.id] = battle
    airwalls.ledger(world).set_active((arena, raw), airwalls.initial(arena))
    for guid in battle.sides:
        current.by_guid[guid] = battle
    return battle


async def _deliver(world, player, receipt, *replies):
    session = player.session
    async with movement_delivery(session):
        await world.flush_owner(player)
        for reply in replies:
            await session.reply(*reply)
    await session.app.db.delivered(receipt)


async def enter_locked(world, battle, side):
    """Caller holds side.player.lock. Clear the queue flags, then move into the arena."""
    player = side.player
    body = player.actor.body
    side.origin = (body.spaceno, tuple(map(float, body.position)), float(body.yaw))
    attr = player.actor.properties.snapshot_root('attr', View.OWNER)
    side.hp, side.hp_max = attr['HP'], attr['HP_MAX']
    # ArenaTopUI.init:255, _refresh_prepare_time:547 and ArenaService:600,693.
    # arena_type must survive through arena_handler.py:161's result selection.
    hosts = {s.pid: s.player.actor.properties.snapshot_root('base', View.OWNER)['server_hostnum']
             for s in battle.sides.values()}

    def mutate(data):
        root = data[ROOT]
        root['is_in_map'] = 0
        root['match_time'] = 0
        # player_faction_handler.py:221 returns neutral during preparation,
        # enemy after is_in_prepare clears. Both flags must precede the UI.
        root['is_in_lunjian'] = True
        data[ARENA].update(arena_type=ROOT, is_in_prepare=True, is_in_battle=False,
                           prepare_end_time=battle.prepare_end_time,
                           pos_idx=list(battle.sides).index(side.guid) + 1,
                           battle_ids=dict.fromkeys(hosts, 'person'), battle_hostnums=hosts,
                           team_pids=[side.pid])
        return b'lunjian_enter'

    receipt = await world.change_locked(player, f'lunjian:enter:{battle.id}', mutate)
    await _deliver(world, player, receipt,
                   ('lunjian_do_event', rules.event(rules.E_ENTER_BATTLE)))
    if battle.state != ENTERING or not _live(world, side) or side.pid in world.teams.by_member:
        raise MoveError('expired_duel')
    await world.visits.story_transfer(player, battle.arena, side.point, battle.yaw,
                                      'lunjian_enter', space_id=battle.space_id)
    side.epoch = player.view.epoch
    side.entered = True


def _arena_event(event, **data):
    return 'arena_do_event', rules.event(event, data=data)


def _barriers(tw, scene):
    # ArenaService.get_arena_battle_data:594 selects by battle_space_no.
    # worldm.py:1768,2582 keys its airwall map by serial_id (despite the
    # variable name airwall_name). lunjian.airwall_id is the outer boundary.
    row, = (v for v in tw.rows['arena_battle'].values() if v['battle_space_no'] == scene)
    return [tw.get(f'spaces.s{scene}.dynamic_airwall', i)['serial_id'] for i in row['barrier']]


async def _begin_locked(world, battle, now):
    """Both player locks are held in GUID order for this single transition."""
    sides = battle.sides.values()
    if battle.state not in (ENTERING, PREPARING) or not all(
            _in_arena(world, battle, s) and not s.player.pending
            and s.pid not in world.teams.by_member for s in sides):
        return
    battle.state = PREPARING
    if now < battle.prepare_until and not all(s.prepared for s in sides):
        return

    def begin(data):
        data[ARENA].update(is_in_prepare=False, is_in_battle=True, prepare_end_time=0)
        return b'lunjian_begin'

    # ArenaTopUI.battle_begin_handler:635 adds arena[1].battle_time itself.
    battle.battle_time = int(time.time())
    barriers = _barriers(world.tw, battle.arena)
    remove = _arena_event(REMOVE_BARRIER, barrier=barriers)
    start = _arena_event(BEGIN, pids=[s.pid for s in sides], battle_time=battle.battle_time)
    try:
        for s in sides:
            receipt = await world.change_locked(s.player, f'lunjian:begin:{battle.id}', begin)
            await _deliver(world, s.player, receipt, remove, start)
    except Exception:
        abandon(world, battle, 'begin_failed')
        raise
    if battle.state == PREPARING:
        battle.state, battle.started = FIGHTING, now
        airwalls.ledger(world).remove((battle.arena, bytes.fromhex(battle.id)), barriers)


async def prepare_request(world, player, name):
    battle = battle_for(world, player)
    if battle is None:
        return
    first, second = sorted(battle.sides.values(), key=lambda s: s.guid)
    async with first.player.lock, second.player.lock:
        side = battle.sides[player.actor.guid]
        if (battle.state not in (ENTERING, PREPARING, FIGHTING)
                or not _in_arena(world, battle, side)):
            return
        # arena_consts PREPARE_NOT_IN / NOT_PREPARE / PREPARE. The first
        # client can query while its opponent is still loading.
        if name == 'arena_get_prepare':
            flags = {s.pid: 2 if s.prepared else int(_in_arena(world, battle, s) and not s.player.pending)
                     for s in battle.sides.values()}
            await player.session.reply(*_arena_event(GET_PREPARE, prepare_list=flags))
            # ArenaTopUI.get_player_handler:607 reads id and public base.
            # The HTTP profile cache is unavailable offline. Send the pair
            # once only: ArenaTopUI.set_data:372 requests prepare again.
            if not side.profiles_sent and battle.state != FIGHTING:
                side.profiles_sent = True
                for peer in battle.sides.values():
                    public = peer.player.actor.properties.snapshot_root('base', View.OBSERVER)
                    base = {k: public[k] for k in ('nickname', 'school', 'body_type')}
                    await player.session.reply(*_arena_event(PLAYER_INFO, id=peer.pid, base=base))
        elif name == 'arena_get_battle_prepare_state' or battle.state == FIGHTING:
            state_name = 'battle' if battle.state == FIGHTING else 'prepare'
            await player.session.reply(*_arena_event(BATTLE_STATE, state=state_name,
                                                     battle_time=battle.battle_time))
        elif name == 'arena_prepare' and not side.prepared:
            side.prepared = True
            for peer in battle.sides.values():
                if _in_arena(world, battle, peer):
                    await peer.player.session.reply(*_arena_event(PREPARE, pid=side.pid))
        await _begin_locked(world, battle, time.monotonic())


def clear_arena(data):
    data[ROOT]['is_in_lunjian'] = False
    data[ARENA].update(arena_type='', is_in_prepare=False, is_in_battle=False,
                       pos_idx=0, prepare_end_time=0, battle_ids={}, battle_hostnums={}, team_pids=[])
    return b'lunjian_clear'


async def _clear_locked(world, battle, side):
    player = side.player
    if _live(world, side) and player.actor.properties.snapshot_root(ROOT, View.OWNER)['is_in_lunjian']:
        receipt = await world.change_locked(player, f'lunjian:clear:{battle.id}', clear_arena)
        await _deliver(world, player, receipt)


def _outcome(world, data, won, opponent, now):
    """One side's whole result on its detached document. `opponent` is pre-match."""
    from . import lunjian_match
    tw = world.tw
    root, arena = data[ROOT], data[ARENA]
    arena['is_in_battle'] = False
    current = rules.refresh_day(root, tw, now)
    rules.settle_root(root, won, now, current=current)
    report = dict(won=won, begin_score=root['score'], begin_arena_score=arena['arena_score'])
    rules.settle_score(root, tw, opponent['score'], won)
    rules.settle_season(arena, root)
    rules.record_school(root, opponent['school'], won)
    if not current:
        # A delayed verdict can change standing, never today's participation or prizes.
        report.update(end_score=root['score'], end_arena_score=arena['arena_score'],
                      first_rewards=[], gaps=[])
        return report
    rules.add_arena_score(arena, tw, rules.config(tw)['win_arena_score' if won
                                                      else 'fail_arena_score'], now)
    report.update(end_score=root['score'], end_arena_score=arena['arena_score'])
    from . import b2_pvp_social
    b2_pvp_social.progress(data, world.tw, 'lunjian', now)
    if 'day_play' in data:
        # play_index[24] is credited only after a server verdict.
        from .day_play import credit
        credit(data, tw, rules.PLAY_INDEX, now)
    report['first_rewards'], report['gaps'] = lunjian_match.grant_duel_rewards(world, data, won)
    return report


def _standing(side):
    """What the opponent's formula and school counter need, read before any write."""
    props = side.player.actor.properties
    return dict(score=props.snapshot_root(ROOT, View.OWNER)['score'],
                school=props.snapshot_root('base', View.OWNER)['school'])


async def _commit_pair(world, battle, first, second, now):
    """`first` must be online. `second` is written inside the same transaction."""
    operation = f'lunjian:settle:{battle.id}'
    peer = second.player.actor.properties
    draft = peer.fork()
    receipts, reports = {}, {}
    standing = {side.guid: _standing(side) for side in (first, second)}

    def record(data, side, other):
        won = side.guid == battle.winner
        reports[side.guid] = _outcome(world, data, won, standing[other.guid], now)
        return b'lunjian:win' if won else b'lunjian:lose'

    def mutate(data):
        return record(data, first, second)

    def opponent(data):
        outcome = record(data, second, first)
        validate_live(data, draft.schema)
        world._validate_inventory(data, second.player.session)
        return outcome

    def save(db, entity, saved):
        receipts[second.guid] = save_opponent(db, draft, operation, opponent)

    receipts[first.guid] = await world.change_locked(first.player, operation, mutate,
                                                      extra_commit=save)
    if second.guid in receipts:
        peer.publish(draft)
    return receipts, reports


async def settle(world, battle):
    """Publish the pair only after the joint transaction succeeds."""
    if battle.state != ENDED or battle.record is not None:
        return battle.record
    first, second = sorted(battle.sides.values(), key=lambda side: side.guid)
    async with first.player.lock, second.player.lock:
        if battle.state != ENDED or battle.record is not None:
            return battle.record
        present = [side for side in (first, second) if not side.gone]
        if any(not _in_arena(world, battle, s) or s.player.pending for s in present):
            abandon(world, battle, 'unavailable')
            return
        now = time.time()
        # The online side owns the transaction; an absent one is the companion.
        writers = sorted((first, second), key=lambda side: side.gone)
        # Finish both publications even when shutdown races the SQLite worker.
        pending = asyncio.create_task(_commit_pair(world, battle, *writers, now))
        cancelled = False
        try:
            while not pending.done():
                try:
                    await asyncio.shield(pending)
                except asyncio.CancelledError:
                    cancelled = True
            receipts, reports = pending.result()
        except Exception as exc:
            # A bad completion or stale checkpoint must not strand either
            # duelist in ENDED or repeatedly attempt a failed transaction.
            world.app.gaps.error(exc, writers[0].player.session)
            for side in (first, second):
                try:
                    await _clear_locked(world, battle, side)
                except (OSError, ValueError) as error:
                    world.app.gaps.error(error, side.player.session)
            abandon(world, battle, 'settle_failed')
            if cancelled:
                raise asyncio.CancelledError
            return
        winner = battle.sides[battle.winner]
        loser = battle.other(battle.winner)
        battle.record = dict(id=battle.id, arena=battle.arena, winner=winner.pid, loser=loser.pid,
                             finished=int(now), reason=battle.reason, score_delta={}, sides={})
        for side in (first, second):
            player = side.player
            base = player.actor.properties.snapshot_root('base', View.OWNER)
            report = dict(reports[side.guid])
            for reason in report.pop('gaps'):
                world.app.gaps.record('lunjian', 'settle', reason, session=player.session)
            report.pop('first_rewards')
            battle.record['sides'][side.pid] = dict(
                report, pid=side.pid, school=base['school'], body_type=base['body_type'],
                nickname=base['nickname'], wei=side.source_wei)
            battle.record['score_delta'][side.pid] = report['end_score'] - report['begin_score']
            player.session.log('protocol', event='lunjian_settle', battle=battle.id,
                               won=side is winner)
        state(world).records[battle.id] = battle.record
    # Writes to one connection must never block another character lock. Keep the
    # battle ENDED until both sides have received their rewards, so tests and
    # callers waiting for SETTLED observe every settlement frame.
    try:
        if cancelled:
            raise asyncio.CancelledError
        for side in (first, second):
            if side.guid not in receipts:
                continue
            async with side.player.lock:
                if _live(world, side):
                    events = [('lunjian_do_event',
                               rules.event(rules.E_GET_FIRST_SCORE_LEVEL_REWARD,
                                           data={'reward_no': number}))
                              for number in reports[side.guid]['first_rewards']]
                    # arena_handler.py:161 → lunjian_result.py:102 reads win/lose
                    # dictionaries directly for ordinary (non-fair) 1v1.
                    results = battle.record['sides']
                    params = rules.result_params(results[winner.pid], results[loser.pid])
                    events.append(_arena_event(BATTLE_END, **params))
                    try:
                        await _deliver(world, side.player, receipts[side.guid], *events)
                    except (OSError, ValueError) as exc:
                        world.app.gaps.error(exc, side.player.session)
    finally:
        battle.return_at = time.monotonic() + RESULT_SECONDS
        battle.state = SETTLED
    return battle.record


def request_leave(world, player):
    """A result click can arrive while the other peer is receiving its verdict."""
    battle = battle_for(world, player)
    if not battle or battle.record is None or battle.state not in (ENDED, SETTLED):
        return
    side = battle.sides[player.actor.guid]
    if not side.returned and not player.pending and _in_arena(world, battle, side):
        side.leave_requested = True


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
        await _clear_locked(world, battle, side)
        side.returned = True
        if not _in_arena(world, battle, side):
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
    airwalls.ledger(world).clear((battle.arena, bytes.fromhex(battle.id)))
    for guid in battle.sides:
        if current.by_guid.get(guid) is battle:
            del current.by_guid[guid]


async def tick_battles(world, now):
    current = state(world)
    for battle in list(current.battles.values()):
        sides = list(battle.sides.values())
        if battle.state in (ENTERING, PREPARING, FIGHTING):
            gone = [s for s in sides if not _live(world, s)]
            if len(gone) == 1:
                disconnected(world, battle, gone[0])
            elif gone:
                abandon(world, battle, 'offline')
            elif any(s.pid in world.teams.by_member for s in sides):
                abandon(world, battle, 'team')
            elif now - battle.created >= world.tw.get('scene_info', battle.arena)['duration']:
                # scene_info duration bounds this instance, not a forfeit rule.
                abandon(world, battle, 'scene_expired')
        if battle.state in (ENTERING, PREPARING):
            if all(_in_arena(world, battle, s) and not s.player.pending for s in sides):
                if battle.state == ENTERING or now >= battle.prepare_until or all(s.prepared for s in sides):
                    first, second = sorted(sides, key=lambda s: s.guid)
                    async with first.player.lock, second.player.lock:
                        await _begin_locked(world, battle, now)
            elif any(s.entered and not _in_arena(world, battle, s) for s in sides):
                abandon(world, battle, 'left')
        elif battle.state == FIGHTING:
            if any(not _in_arena(world, battle, s) for s in sides):
                abandon(world, battle, 'left')
        if battle.state == ENDED:
            await settle(world, battle)
        if battle.state in (SETTLED, ABANDONED):
            for side in sides:
                if not side.returned and (side.leave_requested or now >= battle.return_at):
                    await return_side(world, battle, side)
                    if current.by_guid.get(side.guid) is battle:
                        del current.by_guid[side.guid]
            if all(side.returned for side in sides):
                close_battle(world, battle)
