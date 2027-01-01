"""TW 63.1.1.79. BathSpotService:83–138,220–319, common/consts/bath_consts.

Server-only draft. The client supplies a spot, never a position or elapsed
time. A session is local to the avatar's live view. A task completes after
TASK_DURATION, ordinary bathing runs to bath_place.total_time. Random buff
selection has no reviewed server rule and is not inferred from the pools.
"""
from dataclasses import dataclass, replace
import math
import time
from uuid import uuid4

from hjyy.sync.schema import View
from . import chapter, chapter_rules as rules, item_routing
from .movement import movement_delivery
from .p10_scene import active, root
from .task_items import item_entries
from .tables import positive
from .tw_data import generation_index
from .tw_contracts import sync_event

# bath_consts.py:14–17,20–40. Event and error namespaces are independent.
TASK_DURATION, COKE, PERFUME = 5, 2, 3
# BathSpotService:133–136 uses INTERRUPT for the unconditional exit,
# including a task timer. Event 5 is ADD_BUFF, conditional on should_warn.
ENTER, USE, INTERRUPT, EQUIP, ADD_BUFF, COOL = range(1, 7)
OK, IN_CD, SPACE, REGION, BAD_PERFUME = range(5)
ALREADY, PERFUME_CD, NOT_BATHING, LACK, NO_CD, BAD_COKE, COKE_CD = range(7, 14)
EVENT = 'E_BATH_TASK_FINISH'


@dataclass(frozen=True, slots=True)
class Session:
    spot: int
    epoch: int
    deadline: float
    targets: tuple
    observer_active: bool = False


def region(tw, spot, body, in_water):
    place = tw.rows['bath_place'].get(spot) if positive(spot) else None
    if not place or place['map_id'] != body.spaceno:
        return SPACE
    if (body.body_type not in place['allowed_body_type']
            or math.dist(body.position, place['bath_pos']) > place['bath_radius']):
        return REGION
    # _get_adjusted_pos:241–244 uses integer centimetres and cell centres.
    grid = tw.rows.get(f'bath_water_{body.spaceno}', {}).get(spot)
    if not grid:
        return REGION
    size = grid['block_size']
    cell = tuple(int(n * 100) // size * size + size // 2 for n in body.position[::2])
    cells = generation_index(tw, 'bath_water', (body.spaceno, spot), lambda: frozenset(grid['blocks']))
    return OK if in_water or cell in cells else REGION


def _check(world, player, spot):
    if (player.air.active or player.combat.dead or player.story_movie or player.pending
            or root(player, 'attr')['HP'] <= 0):
        return REGION
    return region(world.tw, spot, player.actor.body, root(player, 'jump').get('InWater'))


async def _reply(player, event, error=OK):
    async with movement_delivery(player.session):
        await player.session.reply('bath_do_event', {'event': event, 'errcode': error})


async def _save(world, player, change):
    receipt = await world.change_locked(player, 'bath.' + uuid4().hex, change)
    player.perfume_expiry = root(player, 'bath').get('perfume_expire_ts', 0)
    await world.flush_owner(player)
    await world.app.db.delivered(receipt)
    return receipt


def _perfume(data, tw, item, now, event):
    row = tw.rows['bath_perfume'].get(item) if positive(item) else None
    kind = COKE if event == COOL else PERFUME
    if not row or row['item_type'] != kind:
        return BAD_COKE if kind == COKE else BAD_PERFUME
    prop = data.get('bath', {})
    if kind == COKE:
        if prop.get('next_bath_time', 0) <= now:
            return NO_CD
        if prop.get('coke_expire_ts', 0) > now:
            return COKE_CD
    elif prop.get('perfume_expire_ts', 0) > now:
        return PERFUME_CD
    if event == EQUIP:
        bag = data.get(item_routing.destination(tw, item), {})
        if not any(obj['No'] == item and obj['wrap_count'] for _, obj in item_entries(bag)):
            return LACK
        prop['equipped_perfume'] = item
    elif not item_routing.consume_material(data, tw, item, 1):
        return LACK
    elif kind == COKE:
        prop.update(next_bath_time=max(now, prop['next_bath_time'] - row['debuff_time']),
                    coke_expire_ts=now + row['perfume_duration'])
    else:
        prop.update(current_perfume=item, perfume_expire_ts=now + row['perfume_duration'])
    data['bath'] = prop
    return OK


async def _enter(world, player, spot, now):
    if player.bath_session:
        return await _reply(player, ENTER, ALREADY)
    if error := _check(world, player, spot):
        return await _reply(player, ENTER, error)
    if root(player, 'bath').get('next_bath_time', 0) > now:
        return await _reply(player, ENTER, IN_CD)
    tw = world.tw
    targets = tuple((tid, row['no']) for tid, row in chapter.gameplay_targets(
        tw, root(player, chapter.TASKS), EVENT, player.actor.body.spaceno))
    duration = TASK_DURATION if targets else tw.get('bath_place', spot)['total_time']

    def begin(data):
        prop = data.setdefault('bath', {})
        prop.update(is_bathing=1, bath_begin_time=now)
        if prop.get('perfume_expire_ts', 0) <= now:
            prop.update(current_perfume=0, perfume_expire_ts=0)
            if item := prop.get('equipped_perfume'):
                _perfume(data, tw, item, now, USE)
        return b'begin'

    await _save(world, player, begin)
    player.bath_exit_echo = False
    player.bath_session = Session(spot, player.view.epoch, time.monotonic() + duration, targets)
    await _reply(player, ENTER)


async def _leave(world, player, *, complete=False, requested=False):
    bath = player.bath_session
    if not bath:
        # StateBath.leave:111–112 invokes the service callback even when
        # BathSpotService._exit_bath_state:163–165 initiated the exit.
        if player.bath_exit_echo:
            player.bath_exit_echo = False
            return
        return await _reply(player, INTERRUPT, NOT_BATHING)
    marked = []

    def finish(data):
        prop = data['bath']
        prop.update(is_bathing=0, bath_begin_time=0)
        if complete:
            for tid, row in chapter.gameplay_targets(
                    world.tw, data[chapter.TASKS], EVENT, player.actor.body.spaceno):
                if (tid, row['no']) in bath.targets and rules.advance_play(
                        data[chapter.TASKS][tid], row, rules.PLAY_EVENTS[EVENT]):
                    marked.append((tid, row['no']))
            if not bath.targets:
                # bath_consts.DEFICIT_BUFF_ITEM is the bath_perfume debuff row.
                deficit, = (r for r in world.tw.rows['bath_perfume'].values()
                            if r.get('debuff') and r.get('item_type') == 1)
                prop['next_bath_time'] = int(time.time()) + deficit['debuff_time']
        return b'end'

    receipt = await world.change_locked(player, 'bath.' + uuid4().hex, finish)
    player.bath_session = None
    player.bath_exit_echo = not requested
    if bath.observer_active and bath.epoch == player.view.epoch:
        player.actor.sync(sync_event('BathEnd'), {}, owner=False)
    await world.flush_owner(player)
    await _reply(player, INTERRUPT)
    for tid, number in marked:
        await chapter.notify_locked(world, player, receipt, tid, number, chapter.MODIFY,
                                    keys=(rules.GAMEPLAY,))
    if not marked:
        await world.app.db.delivered(receipt)


async def tick_locked(world, player):
    if player.perfume_expiry and player.perfume_expiry <= int(time.time()):
        def expire(data):
            data['bath'].update(current_perfume=0, perfume_expire_ts=0)
            return b'expire'
        await _save(world, player, expire)
    bath = player.bath_session
    if not bath:
        return
    if bath.epoch != player.view.epoch or _check(world, player, bath.spot):
        await _leave(world, player)
    elif time.monotonic() >= bath.deadline:
        await _leave(world, player, complete=True)


async def observer_sync(session, event, data):
    """state_bath:56–59,88–91,111. Only the animation is client-selected."""
    if event not in (sync_event('Bath'), sync_event('BathEnd')):
        return False
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session:
        return True
    async with player.lock:
        if not active(world, player):
            return True
        bath = player.bath_session
        if event == sync_event('BathEnd'):
            if data == {} and (bath or player.bath_exit_echo):
                # The authoritative exit also broadcasts an end for interrupted clients.
                if bath and bath.observer_active and bath.epoch == player.view.epoch:
                    player.actor.sync(event, {}, owner=False)
                    player.bath_session = replace(bath, observer_active=False)
                return True
        elif (bath and bath.epoch == player.view.epoch and type(data) is dict
              and set(data) == {'anim', '_pos_', '_yaw_'}
              and type(data['_yaw_']) in (int, float) and math.isfinite(data['_yaw_'])
              and type(data['_pos_']) in (list, tuple) and len(data['_pos_']) == 3
              and all(type(x) in (int, float) and math.isfinite(x) for x in data['_pos_'])):
            rows = world.tw.rows['bath_perfume']
            current = rows.get(root(player, 'bath').get('current_perfume'), {})
            allowed = (current.get('bath_anim') or rows[0]['bath_anim'],
                       *(current.get('ex_anim') or rows[0]['ex_anim']))
            anim = data['anim']
            if type(anim) is bytes:
                anim = anim.decode('ascii', errors='replace')
            if anim in allowed and not _check(world, player, bath.spot):
                body = player.actor.body
                player.bath_session = replace(bath, observer_active=True)
                player.actor.sync(event, dict(anim=anim, _pos_=list(body.position),
                                              _yaw_=body.yaw), owner=False)
                return True
        session.log('protocol', event='observer_sync_rejected', reason='bath_payload', sync=event)
        return True


async def request(session, name, args):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if not active(world, player):
            return
        now = int(time.time())
        if name == 'bath_enter':
            return await _enter(world, player, args[0], now)
        if name == 'bath_interrupt':
            return await _leave(world, player, requested=True)
        event = {'bath_equip_perfume': EQUIP, 'bath_perfume_request': USE,
                 'bath_request_use_coke': COOL}[name]
        if event == USE:
            if error := _check(world, player, args[1]):
                return await _reply(player, event, error)
            if not player.bath_session or player.bath_session.spot != args[1]:
                return await _reply(player, event, NOT_BATHING)

        trial = player.actor.properties.snapshot(View.STORE)
        if error := _perfume(trial, world.tw, args[0], now, event):
            return await _reply(player, event, error)

        def use(data):
            return bytes([_perfume(data, world.tw, args[0], now, event)])

        receipt = await _save(world, player, use)
        await _reply(player, event, receipt.result[0])
