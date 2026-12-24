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
from dataclasses import dataclass
import time
from uuid import uuid4

from hjyy.sync.lunjian import ROOT
from hjyy.sync.schema import View
from . import consumables, lunjian as rules, lunjian_battle as arena, mail
from .movement import MoveError, movement_delivery
from .tables import TableError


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
        return b'lunjian_queue' if queued else b'lunjian_unqueue'
    return await world.change_locked(player, uuid4().hex, mutate)


# ------------------------------------------------------------------ requests


async def match_locked(world, player, now=None):
    now = time.time() if now is None else now
    tw = world.tw
    current = arena.state(world)
    guid = player.actor.guid
    base = player.actor.properties.snapshot_root('base', View.OWNER)
    if base['level'] < rules.open_level(tw):
        world.app.gaps.record('lunjian', 'lunjian_match', 'below_open_level',
                              session=player.session)
        return
    if guid in current.queue or arena.battle_for(world, player) is not None:
        await _event(world, player, rules.E_MATCH, rules.ERR_IN_MAP)
        return
    code = rules.match_error(tw, player.actor.body.spaceno, _in_team(world, player), now)
    if code != rules.ERR_OK:
        await _event(world, player, rules.E_MATCH, code)
        return
    tier = rules.level_map(tw, base['level'])
    attr = player.actor.properties.snapshot_root('attr', View.OWNER)
    receipt = await _flags_locked(world, player, True, now)
    current.queue[guid] = Entry(guid, player.session.entity.wire_id, player, tier,
                                attr.get('XIUWEI', 0), time.monotonic())
    current.ensure_loop()
    await _event(world, player, rules.E_MATCH, receipt=receipt)


async def remove_locked(world, player, reason=None):
    current = arena.state(world)
    entry = current.queue.get(player.actor.guid)
    if entry is None or entry.player is not player:
        await _event(world, player, rules.E_REMOVE_MATCH, rules.ERR_NOT_IN_MAP)
        return
    del current.queue[player.actor.guid]
    receipt = await _flags_locked(world, player, False, 0)
    await _event(world, player, rules.E_REMOVE_MATCH,
                 data={'reason': reason} if reason else None, receipt=receipt)


def widen_locked(world, player, which):
    """Accept a widening only after the server asked this queue entry."""
    entry = arena.state(world).queue.get(player.actor.guid)
    if entry is None or entry.player is not player:
        return False
    if which == 'wei' and entry.asked_wei:
        entry.wider_wei = True
    elif which == 'map' and entry.asked_map:
        entry.wider_map = True
    else:
        return False
    arena.state(world).ensure_loop()
    return True


async def reward_locked(world, player):
    """lunjian[1].reward_no once per completed day_finish_num. Daily reset is a gap."""
    tw = world.tw
    draft = player.actor.properties.snapshot(View.STORE)
    code = rules.reward_error(tw, draft[ROOT])
    if code != rules.ERR_OK:
        await _event(world, player, rules.E_REWARD, code)
        return
    number = rules.config(tw)['reward_no']
    payload = consumables.roll_reward(tw, tw.get('rewards', number), 1)
    try:
        mail.apply_reward(world, draft, payload)
    except (ValueError, TableError):
        # FieldError and MailError are ValueErrors. No lunjian code for a full bag.
        world.app.gaps.record('lunjian', 'lunjian_reward', 'reward_refused', session=player.session)
        return

    def mutate(data):
        mail.apply_reward(world, data, payload)
        data[ROOT]['has_reward'] = 1
        return b'lunjian_reward'

    receipt = await world.change_locked(player, uuid4().hex, mutate)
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


def _ready(world, entry):
    player = entry.player
    return (_live(world, player) and not player.pending and not _in_team(world, player)
            and rules.is_main_world(world.tw, player.actor.body.spaceno)
            and arena.battle_for(world, player) is None)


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
                del current.queue[first.guid]
                del current.queue[second.guid]
                return arena.open_battle(world, first, second)
    return None


async def _cancel_team(world, entry):
    player = entry.player
    async with player.lock:
        current = arena.state(world)
        if (current.queue.get(entry.guid) is entry and _live(world, player)
                and _in_team(world, player)):
            await remove_locked(world, player, 'team')


async def _ask(world, entry, name):
    player = entry.player
    async with player.lock:
        if arena.state(world).queue.get(entry.guid) is not entry or not _live(world, player):
            return
        async with movement_delivery(player.session):
            await player.session.reply(name)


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
                if not _live(world, player) or player.pending:
                    arena.abandon(world, battle, 'unavailable')
                    break
                await arena.enter_locked(world, battle, side)
        except (MoveError, ValueError, ConnectionError, TimeoutError) as exc:
            world.app.gaps.error(exc, player.session)
            arena.abandon(world, battle, 'enter_failed')
            break
    if battle.state == arena.ABANDONED:
        for side in battle.sides.values():
            if not side.entered:
                side.returned = True
                await _release(world, battle, side)


async def tick(world, now=None):
    now = time.monotonic() if now is None else now
    current = arena.state(world)
    row = rules.config(world.tw)
    for entry in list(current.queue.values()):
        if _in_team(world, entry.player):
            await _cancel_team(world, entry)
    while (battle := claim(world)) is not None:
        await _enter(world, battle)
    for entry in list(current.queue.values()):
        waited = now - entry.joined
        if not entry.asked_wei and waited >= row['xiuwei_wait_time_server']:
            entry.asked_wei = True
            await _ask(world, entry, 'rpc_lunjian_ask_to_add_wei')
        if not entry.asked_map and waited >= row['map_time_next_level']:
            entry.asked_map = True
            await _ask(world, entry, 'rpc_lunjian_ask_to_add_map')
    await arena.tick_battles(world, now)
