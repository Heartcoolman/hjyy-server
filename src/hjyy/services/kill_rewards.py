"""TW 63.1.1.79 open-world monster kill rewards. server-only draft.

Archive evidence
- dungeon_editor_npc_fields[27] related_drop_num is the reward row number and
  [26] drop_ascription is 6 (the killer) or 3 (everyone currently fighting).
- hexm/common/reward_pack/reward_pack.py: [min, max] is uniform, fixed stuff is
  (item, min, max), each random pool yields one weighted entry (item 0 = none),
  extra_reward_list is gated by reward_level_limit.
- reward_no_group[reward].group_no -> reward_group_limit[group].limit. The
  client refusal rpc_drop_ascription_reward_limit shows ERR_DROP_ASCRIPTION_LIMIT
  (102046, 挑战获得奖励已达当日上限).

Inference
- The limit window is one game day (05:00 boundary).

SERVER_DRAFT_POLICY (config/draft_rewards.json, never an official formula)
- A resident open-world 小怪/精英怪 without related_drop_num pays the killer
  level * exp_per_level and level * gold_per_level, daily_limit kills a day.
- For drop_ascription 3, freeze each fighter's roll on the killing strike.
  Replaying an unpaid share at login is local recovery, not a new TW RPC.

Gaps
- reward_exp/reward_gold curves (exp_id, gold_id) are not in the archive.
- Other reward fields are not paid. TW text_msg[113001] and [109005] describe
  ordinary award overflow. Each fighter fills their own temporary bag before
  mailing the remainder. Carry limits and the unique secret keep their checks.
- The server has no natural or weather spawner: only archive placements that
  are spawned into world.monsters can pay. The 72002 reservation (s5 10035) has
  no refresh_time, so the console loader refuses it.
"""
import asyncio
from collections.abc import Callable, Coroutine
from copy import deepcopy
from dataclasses import asdict, dataclass, field
import json
import sqlite3
import time

from hjyy.sync import daily
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from . import day_play, draft_policy, level_cap, mail, p10_inventory
from .movement import movement_delivery
from .tables import TableError, positive

ROOT = 'drop_ascrip_data'
OWNER_KILLER, OWNER_ALL = 6, 3
# drop_ascrip_data.num_map keys. The dungeon rules key by monster number, so
# reward groups (from 1) and the draft counter (0) sit above any monster.
# The matching negative key holds the game day of the count.
COUNTERS = 1_000_000_000
DRAFT_COUNTER = COUNTERS
ORDINARY = ('小怪', '精英怪', '精英')
_CURVES = ('exp_id', 'gold_id', 'silver_id', 'yueli_id')
_PAID = frozenset(('exp', 'gold', 'silver', 'fixed_stuff', 'random_stuff_list',
                   'extra_reward_list', 'reward_level_limit', 'sub_reward_list'))
_META = frozenset(('id', 'skip', 'is_random', 'source_no'))
# Denormalized copies of the two level lists, and broadcast settings.
_COPIES = ('extra_reward_list_', 'reward_level_limit_', 'paomadeng_')


@dataclass(slots=True)
class Drop:
    exp: int = 0
    gold: int = 0
    silver: int = 0
    items: dict = field(default_factory=dict)


def roll(tw, reward_id, level, rng, drop, gaps, depth=0):
    """Add one rewards row to `drop`. Unpaid columns are named in `gaps`."""
    row = tw.get('rewards', reward_id)
    if depth > 3:
        raise TableError('rewards', reward_id, reason='unsupported_reward')
    for name in row:
        if name in _CURVES:
            gaps.add(f'reward_curve_missing.{name}')
        elif name not in _PAID and name not in _META and not name.startswith(_COPIES):
            gaps.add(f'unsupported_reward_field.{name}')

    def add(number, count):
        if number and count:
            drop.items[number] = drop.items.get(number, 0) + count

    for name in ('exp', 'gold', 'silver'):
        if name in row:
            setattr(drop, name, getattr(drop, name) + rng.randint(*row[name]))
    for number, low, high in row.get('fixed_stuff', ()):
        add(number, rng.randint(low, high))
    for pool in row.get('random_stuff_list', ()):
        number, count, _ = rng.choices(pool, weights=[entry[2] for entry in pool])[0]
        add(number, count)
    extras, limits = row.get('extra_reward_list', ()), row.get('reward_level_limit', ())
    if len(extras) != len(limits):
        raise TableError('rewards', reward_id, reason='unsupported_reward')
    for (low, high), numbers in zip(limits, extras):
        if low <= level <= high:
            for number in numbers:
                roll(tw, number, level, rng, drop, gaps, depth + 1)
    for group in row.get('sub_reward_list', ()):
        chosen = rng.choices(group, weights=[entry[1] for entry in group])[0][0]
        if chosen:
            roll(tw, chosen, level, rng, drop, gaps, depth + 1)


def daily_group(tw, reward_id):
    """(group number, daily limit) of one reward row, or None when unlimited."""
    for name in ('reward_no_group', 'reward_group_limit'):
        if name not in tw.rows:
            raise TableError(name, reason='missing_table')
    link = tw.rows['reward_no_group'].get(reward_id)
    if link is None:
        return None
    number = link['group_no']
    row = tw.get('reward_group_limit', number)
    if (set(row) - {'id', 'reward', 'limit', 'limit_info'} or reward_id not in row['reward']
            or not positive(row.get('limit'))):
        raise TableError('reward_group_limit', number, reason='unsupported_limit')
    return number, row['limit']


def _source(world, actor):
    """Reward row numbers, () for the draft rule, or None: this monster never pays."""
    body = getattr(actor, 'body', None)
    point = getattr(body, 'point', None)
    monsters = getattr(world, 'monsters', None)
    # Only the public incarnation: task copies and instance pools live elsewhere.
    if (not monsters or point is None or point.task_id
            or monsters.get(getattr(point, 'key', None)) is not actor
            or world.tw.rows.get('scene_info', {}).get(point.scene, {}).get('space_type') != 0):
        return None
    row = point.template
    if row.get('related_drop_num'):
        return tuple(row['related_drop_num'])
    if (not point.watch or not getattr(world.app.config, 'draft_kill_rewards', True)
            or not draft_policy.load()['monster_kill']['enabled']
            or row.get('base_type') not in ORDINARY or row.get('guishuquan') not in (None, '野怪')):
        return None
    return ()


def _used(data, counter, day):
    counts = data[ROOT]['num_map']
    previous = counts.get(-counter, 0)
    if day < previous:
        # A single durable high-water day cannot prove unused older quota.
        return float('inf')
    return counts.get(counter, 0) if previous == day else 0


@dataclass(slots=True)
class Award:
    monster: int                # monsters row number
    counter: int | None
    limit: int
    drop: Drop


class Plan:
    """What one character gets for the monsters of one strike."""

    def __init__(self, world, player, operation):
        self.tw = world.tw
        self.cap = level_cap.realm_cap(world.tw, world.app.config)
        self.bound = daily.supports_bound_items(player.actor.properties.schema)
        now = int(time.time())
        self.day = day_play.game_day(world.tw, now).toordinal()
        self.awards = []
        self.others = {}            # durable character ID -> incarnation ID -> rolled awards
        self.operation = operation
        self.overflow = None
        if self.bound and player.actor.properties.has_root(p10_inventory.TEMP):
            self.overflow = p10_inventory.Overflow(world, player.session.char.id, 'kill.' + operation, now)
        self.limited = False
        self.full = False

    def _grant(self, data, award):
        if award.counter is not None:
            counts = data[ROOT]['num_map']
            used = _used(data, award.counter, self.day)
            if used >= award.limit:
                raise FieldError((ROOT, 'num_map'), 'over_limit')
            counts[award.counter] = used + 1
            counts[-award.counter] = self.day
        drop, base = award.drop, data['base']
        if drop.exp:
            level_cap.grant_exp_capped(self.tw, base, drop.exp, self.cap)
        for currency, amount in (('gold', drop.gold), ('silver', drop.silver)):
            if amount:
                base[currency] = base.get(currency, 0) + amount
        if drop.items and self.overflow is not None:
            self.overflow.apply(data, {'stuffs': drop.items})
        elif drop.items:
            day_play.grant(data, self.tw, drop.items, bound=self.bound)

    def apply(self, data):
        """Inside the character transaction, after the same steps passed preview."""
        # A preview can produce attachments. Never commit a letter until the
        # real bag mutation sees the final contents of the character draft.
        if self.overflow is not None:
            self.overflow.records.clear()
        for award in self.awards:
            self._grant(data, award)

    def commit(self, db, entity, saved):
        if self.overflow is not None:
            self.overflow.commit(db, entity, saved)
        for recipient, kills in self.others.items():
            for kill_id, payload in kills.items():
                db.execute('''INSERT INTO kill_reward_pending(character_id,kill_id,game_day,awards)
                              SELECT ?,?,?,? WHERE NOT EXISTS (
                                  SELECT 1 FROM sync_results WHERE entity=? AND operation=?)
                              ON CONFLICT(character_id,kill_id) DO NOTHING''',
                           (recipient, kill_id, self.day, payload, recipient, 'kill_share:' + kill_id))


def _rolled(world, player, actor, reward_id, level):
    """One roll per character, reward and incarnation: a refused kill keeps it."""
    key = player.actor.guid, reward_id
    cache = actor.body.drops
    if key not in cache:
        drop, gaps = Drop(), set()
        roll(world.tw, reward_id, level, day_play.RANDOM, drop, gaps)
        for reason in sorted(gaps):
            world.app.gaps.record('kill_reward', f'rewards.{reward_id}', reason,
                                  session=player.session)
        cache[key] = drop
    return cache[key]


def _candidates(world, player, actor, numbers, level):
    if numbers:
        for reward_id in numbers:
            group = daily_group(world.tw, reward_id)
            yield Award(actor.template, COUNTERS + group[0] if group else None,
                        group[1] if group else 0,
                        _rolled(world, player, actor, reward_id, level))
        return
    rule = draft_policy.load()['monster_kill']
    mob_level = actor.body.attrs['level']
    yield Award(actor.template, DRAFT_COUNTER, rule['daily_limit'],
                Drop(exp=mob_level * rule['exp_per_level'],
                     gold=mob_level * rule['gold_per_level']))


def _plan(world, player, kills, operation):
    """Preview `kills` [(monster actor, reward numbers)] on a detached copy."""
    plan = Plan(world, player, operation)
    trial = player.actor.properties.snapshot(View.STORE)
    level = player.actor.body.level
    for actor, numbers in kills:
        try:
            for award in _candidates(world, player, actor, numbers, level):
                if award.counter is not None and _used(trial, award.counter, plan.day) >= award.limit:
                    plan.limited = True
                    continue
                attempt = deepcopy(trial)
                try:
                    plan._grant(attempt, award)
                except FieldError as exc:
                    if exc.reason not in ('bag_full', 'over_limit'):
                        raise
                    plan.full = True
                    return plan
                trial = attempt
                plan.awards.append(award)
        except (TableError, FieldError, day_play.Unsupported, mail.MailError) as exc:
            world.app.gaps.record('kill_reward', f'monsters.{actor.template}',
                                  getattr(exc, 'reason', None) or str(exc),
                                  session=player.session)
    return plan


def _participants(world, player, actor):
    """Others who added aggro and are still alive in the monster's scene."""
    body = actor.body
    return [other for guid, hate in body.hate.items() if hate > 0
            and (other := world.players.get(guid)) is not None and other is not player
            and other.actor.body.spaceno == body.point.scene and not other.combat.dead]


def prepare(world, player, defeated):
    """The killer's plan for the monsters this strike defeats, else None.

    Call before the monsters' aggro tables are cleared. `plan.full` means the
    strike must be refused.
    """
    kills, shared = [], []
    for actor in defeated:
        numbers = _source(world, actor)
        if numbers is None or not player.actor.properties.has_root(ROOT):
            continue
        if numbers:
            owner = actor.body.point.template.get('drop_ascription')
            if owner not in (OWNER_KILLER, OWNER_ALL):
                world.app.gaps.record('kill_reward', f'monsters.{actor.template}',
                                      'unsupported_drop_ascription', session=player.session)
                continue
            if owner == OWNER_ALL:
                shared.extend((other, actor, numbers) for other in _participants(world, player, actor))
        kills.append((actor, numbers))
    if not kills:
        return None
    operation = ':'.join(sorted(actor.entity.wire_id.hex() for actor, _ in kills))
    plan = _plan(world, player, kills, operation)
    if plan.full:
        return plan
    for other, actor, numbers in shared:
        try:
            awards = [asdict(award) for award in _candidates(
                world, other, actor, numbers, other.actor.body.level)]
        except TableError as exc:
            world.app.gaps.error(exc, other.session)
            continue
        kill_id = actor.entity.wire_id.hex()
        plan.others.setdefault(other.session.char.id, {})[kill_id] = json.dumps(awards)
    return plan


def _log(player, plan):
    for award in plan.awards:
        drop = award.drop
        player.session.log('protocol', event='kill_reward', monster=award.monster, exp=drop.exp,
                           gold=drop.gold, silver=drop.silver, items=dict(drop.items))


async def _announce(player, plan):
    messages = plan.overflow.messages() if plan.overflow else []
    if plan.limited:
        messages.append(('rpc_drop_ascription_reward_limit',))
    if messages and not player.pending:
        async with movement_delivery(player.session):
            for message in messages:
                await player.session.reply(*message)


def _pending(db, entity):
    return db.execute('''SELECT kill_id,game_day,awards FROM kill_reward_pending
                         WHERE character_id=? ORDER BY rowid''', (entity,)).fetchall()


async def _claim_locked(world, player, kill_id, day, payload):
    if kill_id.startswith('dungeon:'):
        return await world.dungeons.claim_personal_locked(player, kill_id, payload)
    plan = Plan(world, player, kill_id)
    plan.day = day
    for row in json.loads(payload):
        drop = row.pop('drop')
        drop['items'] = {int(k): v for k, v in drop['items'].items()}
        plan.awards.append(Award(**row, drop=Drop(**drop)))

    def change(state):
        # Recheck the fighter's own limits under their lock. Other strikes
        # may have committed since the roll was captured.
        paid = []
        for award in plan.awards:
            if award.counter is not None and _used(state, award.counter, day) >= award.limit:
                plan.limited = True
                continue
            plan._grant(state, award)
            paid.append(award)
        plan.awards = paid
        return b'kill_share'

    def consume(db, entity, saved):
        plan.commit(db, entity, saved)
        if db.execute('DELETE FROM kill_reward_pending WHERE character_id=? AND kill_id=?',
                      (entity, kill_id)).rowcount != 1:
            raise RuntimeError('Missing pending kill reward')

    receipt = await world.change_locked(player, 'kill_share:' + kill_id, change, extra_commit=consume)
    _log(player, plan)
    if not player.pending and not player.pending_finish:
        async with movement_delivery(player.session):
            await world.flush_owner(player)
        await world.app.db.delivered(receipt)
        await _announce(player, plan)


async def recover_locked(world, player, *, login_revision=None):
    """Both the live worker and login drain the same durable queue."""
    entity = player.session.char.id
    if login_revision is not None:
        # A prior credit may have reached disk but lost its socket before
        # delivery. The completed login snapshot already includes it.
        for receipt in await world.app.db.pending(entity):
            if (receipt.operation.startswith('kill_share:') and receipt.result == b'kill_share'
                    and receipt.revision <= login_revision):
                await world.app.db.delivered(receipt)
    for row in await world.app.db.chat(_pending, entity):
        if world.players.get(player.actor.guid) is not player or player.session.state != 'IN_GAME':
            return
        try:
            await _claim_locked(world, player, *row)
        except (FieldError, mail.MailError, TableError, day_play.Unsupported) as exc:
            # A refused inventory edit rolls back the deletion as well.
            world.app.gaps.error(exc, player.session)


@dataclass(slots=True)
class Checkpoint:
    """One frozen kill, ordered after this character's previous kill."""
    owner: object
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    pushed: bool = False
    task: asyncio.Task | None = None
    retry: Callable[[], Coroutine] | None = None

    def resume(self):
        # Concurrent logins share a single retry of the frozen transaction.
        self.ready.set()
        if self.task.done() and (self.task.cancelled() or self.task.exception() is not None):
            self.task = asyncio.create_task(self.retry(), name='kill-checkpoint-recovery')
        return self.task


async def await_login_ready(world, char_id):
    """Never load behind a failed write. A fresh login can repair its barrier."""
    if ticket := getattr(world, 'kill_writes', {}).get(char_id):
        await asyncio.shield(ticket.resume())


def enqueue(world, player, operation, change, extra_commit):
    """Called under the actor lock. Only the independent snapshot goes to SQLite."""
    props = player.actor.properties
    entity = props.entity_id
    previous = world.kill_writes.get(entity)
    if previous:
        if previous.task.done():
            previous.task.result()  # A failed write must not be bypassed.
        # A prior tick could have been interrupted before its flush.
        previous.ready.set()
    draft, result = props.stage_checkpoint(change)
    ticket = Checkpoint(player)
    revision = draft.revision + 1
    confirmed = False

    async def write(attempts=1):
        nonlocal confirmed, previous
        if previous:
            await (previous.resume() if attempts == 1 else previous.task)
            previous = None
        await ticket.ready.wait()
        started = time.perf_counter()
        # Retry the frozen document and its prepared attachments, never the
        # reward roll, task increment or live edit. The operation is unique.
        for attempt in range(attempts):
            try:
                receipt = await world.app.db.commit_properties(
                    draft, operation, lambda _: result, extra_commit=extra_commit)
                break
            except (OSError, sqlite3.OperationalError):
                if attempt + 1 == attempts:
                    raise
                await asyncio.sleep(.05 * (attempt + 1))
        if receipt.revision != revision or receipt.result != result:
            raise ValueError('Unexpected kill receipt')
        if not confirmed:
            if draft.revision == revision - 1:
                # SQLite committed before the worker lost its reply. execute()
                # returned the original receipt without publishing a new draft.
                def verify(db):
                    row = db.execute('SELECT revision FROM sync_state WHERE entity=?',
                                     (entity,)).fetchone()
                    return row and row[0] == revision

                if not await world.app.db.chat(verify):
                    raise ValueError('Stale kill receipt')
                with draft.edit(persist=lambda *_: None, record_result=True):
                    pass
            props.confirm_checkpoint(draft)
            confirmed = True
        if ticket.pushed:
            await world.app.db.delivered(receipt)
        player.session.log('protocol', event='kill_checkpoint', revision=receipt.revision,
                           persist_ms=round((time.perf_counter() - started) * 1000, 3))
        ticket.retry = None
        if world.kill_writes.get(entity) is ticket:
            del world.kill_writes[entity]

    def completed(task):
        if not task.cancelled() and (error := task.exception()) is not None:
            # Fail closed. Leave the failed barrier in place so neither a
            # later transaction nor logout can overwrite an unconfirmed kill.
            world.app.gaps.error(error, player.session)
            player.session.conn.abort()

    ticket.retry = write
    ticket.task = asyncio.create_task(write(3), name=f'kill-checkpoint-{player.actor.guid}')
    ticket.task.add_done_callback(completed)
    world.kill_writes[entity] = ticket
    return ticket


async def flush_checkpoints(world, player=None, *, peers=False):
    """Wait only at a durable boundary. Joint writes can include locked peers."""
    if player is None:
        writes = tuple(world.kill_writes.values())
    else:
        own = world.kill_writes.get(player.actor.properties.entity_id)
        writes = (own,) if own else ()
        if peers:
            writes += tuple(t for t in world.kill_writes.values() if t is not own
                            and t.owner.lock.locked() and t.owner.actor.properties.pending_mirror)
    for ticket in writes:
        # Also covers disconnect before finish() and nested durable edits.
        ticket.ready.set()
    results = await asyncio.gather(*(asyncio.shield(t.task) for t in writes), return_exceptions=True)
    errors = [exc for exc in results if isinstance(exc, BaseException)]
    if errors and player is not None:
        # World.leave has already unpublished the owner. Its final save must
        # not replace the frozen document, but other logout hooks can finish.
        if (not peers and player.session.state == 'CLOSED'
                and world.players.get(player.actor.guid) is not player):
            player.session.checkpoint_invalid = True
            return errors
        # Durable edits must still fail closed after every peer has finished.
        if len(errors) == 1:
            raise errors[0]
        raise BaseExceptionGroup('Unconfirmed kill checkpoints', errors)
    return errors


async def _share(world, player, checkpoint=None):
    try:
        if checkpoint is not None:
            await asyncio.shield(checkpoint.task)
        async with player.lock:
            await recover_locked(world, player)
    except Exception as exc:
        world.app.gaps.error(exc, player.session)


async def deliver(world, player, plan):
    """Notify the killer now. The other fighters claim only committed shares."""
    if plan is None:
        return
    _log(player, plan)
    checkpoint = world.kill_writes.get(player.session.char.id) if plan.others else None
    for other in world.players.values() if plan.others else ():
        if other.session.char.id not in plan.others:
            continue
        task = asyncio.create_task(_share(world, other, checkpoint), name=f'kill-share-{other.actor.guid}')
        world.reward_tasks.add(task)
        task.add_done_callback(world.reward_tasks.discard)
    await _announce(player, plan)


async def drain(world):
    """Retry frozen failed writes before closing SQLite, reporting only unresolved errors."""
    stopping = getattr(getattr(world, 'app', None), '_stopping', None)
    shutdown = stopping is not None and stopping.is_set()
    failed = {key for key, ticket in world.kill_writes.items()
              if ticket.task.done() and (ticket.task.cancelled() or ticket.task.exception() is not None)}
    errors = await flush_checkpoints(world)
    # A normal mid-game flush exposes fresh failures to the caller. Shutdown
    # must also repair writes which failed while the initial flush was running.
    for _ in range(2):
        if not errors:
            break
        retries = [ticket for key, ticket in world.kill_writes.items()
                   if (shutdown or key in failed) and getattr(ticket, 'retry', None) is not None]
        if not retries:
            break
        for ticket in retries:
            ticket.resume()
        errors = await flush_checkpoints(world)
    while world.reward_tasks:
        results = await asyncio.gather(*list(world.reward_tasks), return_exceptions=True)
        errors.extend(exc for exc in results if isinstance(exc, BaseException))
    return errors
