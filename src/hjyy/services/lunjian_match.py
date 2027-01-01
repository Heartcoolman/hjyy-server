"""Local two-player 论剑 queue. server-only draft.

Only real, online players on this server are paired: no bots, mirrors or
remote matching. Entries are claimed and removed with no await between the
check and the change, so a cancel either wins (no battle) or arrives after
the claim (ERR_NOT_IN_MAP while the arena opens).

Pairing (rules.GAPS['bucket_semantics']): the same lunjian_map tier and a
XIUWEI gap within lunjian[1].xiuwei_range. After xiuwei_wait_time_server
seconds alone the player is asked rpc_lunjian_ask_to_add_wei ("與更高修為段
玩家一同匹配"); after map_time_next_level seconds rpc_lunjian_ask_to_add_map
("與更高等級的玩家一同匹配"). Each confirmation only widens upward, and only
after the matching question was sent.
"""
from copy import deepcopy
from dataclasses import dataclass
from random import SystemRandom
import time
from uuid import uuid4

from hjyy.sync.lunjian import ROOT
from hjyy.sync.schema import View
from . import consumables, day_play, lunjian as rules, lunjian_battle as arena, mail
from .movement import movement_delivery
from .tables import TableError


# common/errcode.py. LunjianService.lunjian_do_event:107 falls back to
# EC.get_msg_from_code. Local mapping for rejections without lunjian_consts.
ERR_MATCH_ENROLL_LEVEL_LIMIT = 126104
ERR_AVATAR_STATE = 109302
MAX_TIER = 4  # lunjian_map[4].max_level = 129, play_index[24] opens at 19


def _tier(tw, level):
    if rules.open_level(tw) <= level <= tw.get('lunjian_map', MAX_TIER)['max_level']:
        return rules.level_map(tw, level)


@dataclass(eq=False)
class Entry:
    guid: int
    pid: bytes
    player: object
    tier: int
    xiuwei: int
    joined: float
    wider_wei: bool = False
    wider_map: bool = False
    asked_wei: bool = False
    asked_map: bool = False
    epoch: int | None = None


def _live(world, player):
    return (world.players.get(player.actor.guid) is player and player.session.state == 'IN_GAME')


def _in_team(world, player):
    return player.session.entity.wire_id in world.teams.by_member


async def _event(world, player, number, errcode=rules.ERR_OK, data=None, receipt=None):
    session = player.session
    async with movement_delivery(session):
        if receipt is not None:
            await world.flush_owner(player)
        await session.reply('lunjian_do_event', rules.event(number, errcode, data))
    if receipt is not None:
        await session.app.db.delivered(receipt)


async def _flags_locked(world, player, queued, now):
    def mutate(data):
        root = data[ROOT]
        root['is_in_map'] = 1 if queued else 0
        root['match_time'] = int(now) if queued else 0
        if not queued and root['is_in_lunjian']:
            arena.clear_arena(data)
        return b'lunjian_queue' if queued else b'lunjian_unqueue'
    return await world.change_locked(player, uuid4().hex, mutate)


# ------------------------------------------------------------------ requests


async def match_locked(world, player, now=None):
    now = time.time() if now is None else now
    tw = world.tw
    current = arena.state(world)
    guid = player.actor.guid
    base = player.actor.properties.snapshot_root('base', View.OWNER)
    tier = _tier(tw, base['level'])
    if not tier:
        if base['level'] < rules.open_level(tw):
            world.app.gaps.record('lunjian', 'lunjian_match', 'below_open_level',
                                  session=player.session)
        return await _event(world, player, rules.E_MATCH, ERR_MATCH_ENROLL_LEVEL_LIMIT)
    attr = player.actor.properties.snapshot_root('attr', View.OWNER)
    if player.combat.dead or attr['HP'] <= 0:
        return await _event(world, player, rules.E_MATCH, ERR_AVATAR_STATE)
    from .visits import occupied
    if guid in current.queue or arena.battle_for(world, player) is not None or occupied(world, player, current):
        await _event(world, player, rules.E_MATCH, rules.ERR_IN_MAP)
        return
    code = rules.match_error(tw, player.actor.body.spaceno, _in_team(world, player), now)
    if code != rules.ERR_OK:
        await _event(world, player, rules.E_MATCH, code)
        return
    receipt = await _flags_locked(world, player, True, now)
    if not _live(world, player):
        return
    current.queue[guid] = Entry(guid, player.session.entity.wire_id, player, tier,
                                attr['XIUWEI'], time.monotonic(), epoch=player.view.epoch)
    current.ensure_loop()
    await _event(world, player, rules.E_MATCH, receipt=receipt)


async def remove_locked(world, player, reason=None):
    current = arena.state(world)
    entry = current.queue.get(player.actor.guid)
    if entry is None or entry.player is not player:
        await _event(world, player, rules.E_REMOVE_MATCH, rules.ERR_NOT_IN_MAP)
        return
    del current.queue[player.actor.guid]
    try:
        receipt = await _flags_locked(world, player, False, 0)
    except (ValueError, OSError):
        if _live(world, player):
            current.queue[player.actor.guid] = entry
        raise
    await _event(world, player, rules.E_REMOVE_MATCH,
                 data={'reason': reason} if reason else None, receipt=receipt)


def widen_locked(world, player, which):
    """Accept a widening only after the server asked this queue entry."""
    entry = arena.state(world).queue.get(player.actor.guid)
    if entry is None or entry.player is not player:
        return False
    if which == 'wei' and entry.asked_wei and not entry.wider_wei:
        entry.wider_wei = True
    elif which == 'map' and entry.asked_map and not entry.wider_map:
        entry.wider_map = True
    else:
        return False
    arena.state(world).ensure_loop()
    return True


def _reward(tw, number, rng=None):
    """Keep bind_items ids until grant. rewards[2014] has one child, 55198.
    The first-tier rows 46017-46029 have only fixed_stuff and gold.

    The common consumables helper normalizes bound numbers to tradable
    templates, so handle those pools separately. Only the unconditional
    single child and ordinary item/token columns are supported here.
    """
    rng = rng or SystemRandom()
    row = tw.get('rewards', number)
    pools = list(row.get('random_stuff_list', ()))
    for group in row.get('sub_reward_list', ()):
        if len(group) != 1 or group[0][1] != 1:
            raise TableError('rewards', number, reason='unsupported_subreward')
        child = tw.get('rewards', group[0][0])
        pools.extend(child['random_stuff_list'])
    regular, bound = [], {}
    for pool in pools:
        if any(n in tw.rows['bind_items'] for n, _, _ in pool):
            n, count, _ = rng.choices(pool, weights=[w for _, _, w in pool])[0]
            if n:
                tw.get('bind_items', n)
                bound[n] = bound.get(n, 0) + count
        else:
            regular.append(pool)
    simple = dict(row, random_stuff_list=regular, sub_reward_list=())
    return consumables.roll_reward(tw, simple, 1), bound


def _grant(world, data, payload, bound):
    mail.apply_reward(world, data, payload)
    if bound:
        if 'day_play' not in data:
            raise ValueError('Missing bound item support')
        day_play.grant(data, world.tw, bound, bound=True)


def match_reward(tw, number, level):
    """rewards 46371/46372: extra_reward_list rows gated by reward_level_limit.

    Returns ({item number: count}, child ids whose experience curve is not archived).
    """
    row = tw.get('rewards', number)
    items, missing = {}, []
    for (low, high), children in zip(row['reward_level_limit'], row['extra_reward_list'],
                                     strict=True):
        if low <= level <= high:
            for child in children:
                if 'exp_id' in tw.get('rewards', child):
                    missing.append(child)
                else:
                    day_play.roll(tw, child, level, into=items)
    return items, missing


def _all_or_nothing(data, grant):
    trial = deepcopy(data)
    try:
        grant(trial)
    except (ValueError, TableError):
        return False
    data.update(trial)
    return True


def grant_duel_rewards(world, data, won):
    """Inside the settlement transaction: the win/lose reward, then first-tier rewards.

    Each reward is all or nothing. A full bag skips that reward only, so filling
    the bag cannot void a verdict. Returns (first-tier rewards ids, gap reasons).
    """
    tw = world.tw
    first, gaps = [], []
    column = 'daily_suc_reward_no' if won else 'daily_lose_reward_no'
    for number in rules.config(tw)[column]:
        items, missing = match_reward(tw, number, data['base']['level'])
        if missing:
            gaps.append('reward_exp_unverified')
        if not _all_or_nothing(data, lambda trial: day_play.grant(trial, tw, items, bound=True)):
            gaps.append('match_reward_refused')
    for tier, number in rules.pending_first_rewards(tw, data[ROOT]):
        def grant(trial):
            _grant(world, trial, *_reward(tw, number))
            trial[ROOT]['score_level_reward'][tier] = 1
        if _all_or_nothing(data, grant):
            first.append(number)
        else:
            gaps.append('first_reward_refused')
    return first, gaps


async def reward_locked(world, player):
    """lunjian[1].reward_no once per game day after reward_num finished duels."""
    tw = world.tw
    now = time.time()
    draft = player.actor.properties.snapshot(View.STORE)
    level = draft['base']['level']
    if not _tier(tw, level):
        return
    current = rules.refresh_day(draft[ROOT], tw, now)
    code = rules.reward_error(tw, draft[ROOT]) if current else rules.ERR_FINISH_NUM_LIMIT
    if code != rules.ERR_OK:
        await _event(world, player, rules.E_REWARD, code)
        return
    number = rules.config(tw)['reward_no']
    try:
        payload, bound = _reward(tw, number)
        _grant(world, draft, payload, bound)
    except (ValueError, TableError):
        # FieldError and MailError are ValueErrors. No lunjian code for a full bag.
        world.app.gaps.record('lunjian', 'lunjian_reward', 'reward_refused', session=player.session)
        return

    def mutate(data):
        if not rules.refresh_day(data[ROOT], tw, now) or rules.reward_error(tw, data[ROOT]) != rules.ERR_OK:
            raise ValueError('Stale duel reward')
        _grant(world, data, payload, bound)
        data[ROOT]['has_reward'] = 1
        return b'lunjian_reward'

    operation = rules.reward_operation(tw, player.session.char.id, ROOT, now)
    receipt = await world.change_locked(player, operation, mutate)
    player.session.log('protocol', event='lunjian_reward', reward_no=number)
    await _event(world, player, rules.E_REWARD, data={'reward_no': number}, receipt=receipt)


# ------------------------------------------------------------------ pairing


def _compatible(tw, a, b):
    if a.tier != b.tier:
        low, high = (a, b) if a.tier < b.tier else (b, a)
        if not (low.wider_map and high.tier == low.tier + 1):
            return False
    if abs(a.xiuwei - b.xiuwei) > rules.config(tw)['xiuwei_range']:
        low = a if a.xiuwei < b.xiuwei else b
        if not low.wider_wei:
            return False
    return True


def _eligible(world, player, epoch, tier):
    from .visits import occupied
    if (not _live(world, player) or player.pending or player.combat.dead
            or occupied(world, player, arena.peek(world))
            or player.view.epoch != epoch or _in_team(world, player)
            or not rules.is_main_world(world.tw, player.actor.body.spaceno)
            or not rules.in_challenge_time(world.tw, time.time())):
        return False
    props = player.actor.properties
    level = props.snapshot_root('base', View.OWNER)['level']
    return (tier and _tier(world.tw, level) == tier
            and props.snapshot_root('attr', View.OWNER)['HP'] > 0)


def _ready(world, entry):
    player = entry.player
    if not _eligible(world, player, entry.epoch, entry.tier) or arena.battle_for(world, player) is not None:
        return False
    entry.xiuwei = player.actor.properties.snapshot_root('attr', View.OWNER)['XIUWEI']
    return True


def claim(world):
    """Pop one compatible pair in join order, or None. Synchronous on purpose."""
    current = arena.state(world)
    waiting = sorted(current.queue.values(), key=lambda e: e.joined)
    for i, first in enumerate(waiting):
        if not _ready(world, first):
            continue
        for second in waiting[i + 1:]:
            if (second.guid != first.guid and _ready(world, second)
                    and _compatible(world.tw, first, second)):
                battle = arena.open_battle(world, first, second)
                del current.queue[first.guid]
                del current.queue[second.guid]
                return battle
    return None


async def _cancel_invalid(world, entry):
    player = entry.player
    async with player.lock:
        current = arena.state(world)
        if current.queue.get(entry.guid) is not entry:
            return
        if not _live(world, player):
            del current.queue[entry.guid]
        elif not _ready(world, entry):
            await remove_locked(world, player, 'team' if _in_team(world, player) else None)


async def _ask(world, entry, name, flag):
    player = entry.player
    async with player.lock:
        if arena.state(world).queue.get(entry.guid) is not entry or not _live(world, player):
            return
        if getattr(entry, flag):
            return
        async with movement_delivery(player.session):
            await player.session.reply(name)
            setattr(entry, flag, True)


async def _release(world, battle, side):
    """A side that never entered an abandoned battle leaves the queue state."""
    player = side.player
    async with player.lock:
        if not _live(world, player):
            return
        receipt = await _flags_locked(world, player, False, 0)
        await _event(world, player, rules.E_REMOVE_MATCH, receipt=receipt)


async def _enter(world, battle):
    for side in battle.sides.values():
        player = side.player
        try:
            async with player.lock:
                if battle.state != arena.ENTERING:
                    break
                if (not _eligible(world, player, side.source_epoch, side.tier)
                        or arena.battle_for(world, player) is not battle
                        or player.actor.properties.snapshot_root('attr', View.OWNER)['XIUWEI']
                        != side.source_wei):
                    arena.abandon(world, battle, 'unavailable')
                    break
                await arena.enter_locked(world, battle, side)
        except Exception as exc:
            world.app.gaps.error(exc, player.session)
            arena.abandon(world, battle, 'enter_failed')
            break
    if battle.state == arena.ABANDONED:
        for side in battle.sides.values():
            if not side.entered:
                side.returned = True
                try:
                    await _release(world, battle, side)
                except (ValueError, OSError) as exc:
                    world.app.gaps.error(exc, side.player.session)


async def tick(world, now=None):
    now = time.monotonic() if now is None else now
    current = arena.state(world)
    row = rules.config(world.tw)
    for entry in list(current.queue.values()):
        # SERVER_DRAFT_POLICY: interpret no_map_time as the maximum wait.
        if now - entry.joined >= row['no_map_time'] and _live(world, entry.player):
            async with entry.player.lock:
                if current.queue.get(entry.guid) is entry and _live(world, entry.player):
                    await remove_locked(world, entry.player)
        elif not _ready(world, entry):
            await _cancel_invalid(world, entry)
    while (battle := claim(world)) is not None:
        await _enter(world, battle)
    for entry in list(current.queue.values()):
        waited = now - entry.joined
        if not entry.asked_wei and waited >= row['xiuwei_wait_time_server']:
            await _ask(world, entry, 'rpc_lunjian_ask_to_add_wei', 'asked_wei')
        if entry.tier < MAX_TIER and not entry.asked_map and waited >= row['map_time_next_level']:
            await _ask(world, entry, 'rpc_lunjian_ask_to_add_map', 'asked_map')
    await arena.tick_battles(world, now)
