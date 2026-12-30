"""TW 63.1.1.79 falling and assistance. server-only draft.

fallhurt_service:390,697 reports int height and water. interact_com_service:2426
has a special (1000,False,False,2) report. custom_setting_config:58 switches
forbid_disabled at fall_config.switch_level. fall_consts.py:3 defines *1* as
ERR_OK. imp_fall:11 dispatches event/errcode/data to fallhurt_service:476.
Its handlers :523–660 read damage, pid, choice, target_id, avail_positions,
remain_progress, help_speedup and helper_num. :264,298,309 compute rings and
recover_mates as slot -> helper eid or ''. :579 confirms BEFORE sitting.
fall_handler:65 checks refresh_config[1] per recipient. text_msg[222001]
confirms one copper and fall_config.beg_reward -> rewards[61097].gold=(1,1).

SERVER_DRAFT_POLICY: damage is bounded by server-observed descent and nonfatal.
Use the table's m,N,X curve, scene falldown_mode and multiplier for helpers.
No client-reported movement grants money, a buff or a completed rescue.
"""

import math
import time

from . import battle_effects, xianyu_roof
from .day_play import game_day
from .p10_scene import (Refused, by_id, commit, deliver, eid, finish, idle,
                        mobile, nearby, offer, proposed, root)

OK, DISABLED, NOT_DISABLED, INVALID = 1, 122001, 122012, 122013
FULL, HELPING, NOT_RECOVERING = 122014, 122015, 122009
NO_POSITION, BUSY, IN_WATER, LOW = 122017, 122019, 122025, 122026
POOR, ALREADY, TARGET_BUSY = 122021, 122008, 122020


def _packet(event, code=OK, **data):
    return 'fall_do_event', dict(event=event, errcode=code, data=data)


def _fail(event, code, reason):
    raise Refused(reason, *_packet(event, code))


def _config(world, player):
    mode = world.tw.get('scene_info', player.actor.body.spaceno).get('falldown_mode')
    return world.tw.rows['fall_config'].get(mode)


def _remaining(fall, now):
    elapsed = max(0, now - fall['fall_recover_ts']) if fall['is_during_recover'] else 0
    return max(0.0, fall['remain_progress'] - elapsed / (1 - fall.get('help_speedup', 0.0)))


def _progress(fall, now, config, seats):
    count = sum(bool(wire) for wire in seats.values())
    return dict(recover_mates=seats, helper_num=count, fall_recover_ts=now,
                remain_progress=_remaining(fall, now),
                help_speedup=min(.95, config['speedup'] * count))


def _notify(progress):
    return _packet(13, **{k: progress[k] for k in ('remain_progress', 'helper_num', 'help_speedup')})


async def _effect(world, player, config, on, patch):
    effects = dict(player.combat.effects)
    buff = config['disable_buff']
    if on:
        battle_effects.apply(effects, world.tw, buff, time.time(), player.actor.body.spaceno)
        if buff not in effects:
            _fail(5, INVALID, 'disabled_buff_unavailable')
    else:
        effects.pop(buff, None)
    patch['buffs_data'] = battle_effects.fields(effects)
    receipts = await commit(world, [(player, patch)])
    player.combat.effects = effects
    return receipts


def _observed(player, data, now):
    # FallHurtService._on_fallhurt:364 filters die/skill/navigating/follow.
    # Two seconds is the local report lifetime, never a rolling sum of
    # heights from unrelated transforms or periodic world ticks.
    travel = player.travel
    if travel is None:
        return data.dropped if now <= data.drop_until else 0.
    receipt = travel.landing
    if (receipt and receipt.epoch == player.view.epoch and receipt.scene == player.actor.body.spaceno
            and 0 <= now - receipt.at <= 2. and not player.pending and not player.combat.cast
            and not (player.air.active or player.air.playback or xianyu_roof.navigation(player))):
        return receipt.height
    return 0.


async def _report(world, player, data, fall, cfg, args):
    height, water = args[:2]
    received = getattr(player.session, 'frame_received_at', None)
    observed = _observed(player, data, time.monotonic() if received is None else received)
    if (cfg is None or type(height) is not int or not 0 < height <= 10000
            or type(water) is not bool or player.combat.dead
            or world.tw.get('scene_info', data.scene).get('space_type') != 0
            or observed <= 0.
            or water != bool(root(player, 'jump').get('InWater'))):
        _fail(5, INVALID, 'unobserved_fall')
    if len(args) == 4:
        if height != 1000 or water or args[2] is not False or type(args[3]) is not int or args[3] != 2:
            _fail(5, INVALID, 'bad_jump_report')
        # This cue is not an authorization to synthesize 1,000m of descent.
        height = int(observed)
    if abs(height - observed) > 2:
        _fail(5, INVALID, 'fall_height_mismatch')
    if fall['is_disabled']:
        _fail(5, DISABLED, 'already_injured')
    attrs = root(player, 'attr')
    altitude = min(height, observed)
    portion = max(0.0, cfg['m_value'] * (altitude ** cfg['X_value']) + cfg['N_value'])
    if altitude <= cfg['safe_value'] or water:
        portion = 0.0
    damage = min(max(0, attrs['HP'] - 1), int(attrs['HP_MAX'] * portion))
    injured = altitude >= cfg['disable_value'] and not water and not fall['forbid_disabled']
    patch = {'attr': {'HP': attrs['HP'] - damage}}
    receipts = ()
    if injured:
        patch['fall'] = dict(is_disabled=True, is_during_recover=0,
                             remain_progress=float(cfg['clear_time']), fall_recover_ts=0)
        receipts = await _effect(world, player, cfg, True, patch)
    elif damage:
        receipts = await commit(world, [(player, patch)])
    if player.travel is not None:
        player.travel.landing = None
    data.dropped = data.drop_until = 0.0
    await finish(world, receipts, player)
    await deliver(player, *_packet(5, damage=damage))


def _slots(value, cfg):
    if (type(value) is not list or not 3 <= len(value) <= cfg['chuangong_max']
            or any(type(i) is not int or not 0 <= i < cfg['chuangong_max'] for i in value)
            or len(set(value)) != len(value)):
        _fail(8, NO_POSITION, 'invalid_recovery_positions')
    return {i: b'' for i in sorted(value)}


async def _begin(world, player, data, fall, cfg, value, now):
    if not fall['is_disabled'] or not cfg:
        _fail(8, NOT_DISABLED, 'not_disabled')
    if fall['is_during_recover'] and fall.get('recover_mates'):
        _fail(8, BUSY, 'already_recovering')
    if root(player, 'jump').get('InWater'):
        _fail(8, IN_WATER, 'underwater')
    if not mobile(player) or root(player, 'mount').get('is_riding'):
        _fail(8, INVALID, 'cannot_meditate')
    seats = _slots(value, cfg)
    update = dict(is_during_recover=1, **_progress(fall, now, cfg, seats))
    receipts = await commit(world, [(player, dict(fall=update))])
    data.stand_at = player.actor.body.position
    partner, _ = proposed(world, player, 'accepted_sit')
    data.offers.pop('accepted_sit', None)
    await finish(world, receipts, player)
    await deliver(player, *_packet(8))
    if nearby(world, player, partner, 12):
        await deliver(partner, *_packet(10, choice=1, target_id=eid(player),
                                        avail_positions=list(seats)))


async def _sit(world, player, data, fall, name, value):
    if name == 'fall_request_other_sit':
        other = by_id(world, value)
        if not nearby(world, player, other, 12) or not idle(player):
            _fail(9, INVALID, 'invalid_sit_target')
        target = root(other, 'fall')
        if not target['is_disabled']:
            _fail(9, NOT_DISABLED, 'target_healthy')
        if target['is_during_recover']:
            _fail(9, TARGET_BUSY, 'already_sitting')
        # fall_consts.OFFER_SIT_REQUEST_DURATION
        offer(world, other, 'sit', player, 8)
        await deliver(other, *_packet(7, pid=eid(player)))
        await deliver(player, *_packet(9))
        return
    peer, _ = proposed(world, player, 'sit')
    if (not nearby(world, player, peer, 12) or not fall['is_disabled']
            or value is not False and value != eid(peer)):
        _fail(10, INVALID, 'stale_sit_invite')
    data.offers.pop('sit', None)
    if value is False:
        await deliver(peer, *_packet(10, choice=0, target_id=eid(player), avail_positions=[]))
    else:
        offer(world, player, 'accepted_sit', peer, 8)


def _in_ring(player, target, cfg, index):
    body = target.actor.body
    for circle, count in enumerate(cfg['chuangong_num']):
        if index < count:
            yaw = index * 6.28 / count + body.yaw + circle * .5
            length = (1 + circle) * cfg['distance']
            x, y, z = body.position
            here = player.actor.body.position
            return (math.hypot(here[0] - x - math.sin(yaw) * length,
                               here[2] - z - math.cos(yaw) * length) <= cfg['distance']
                    and abs(here[1] - y) < 2)
        index -= count
    return False


_CLEAR = {'help_target': b'', 'help_position': 0}


async def _help(world, player, fall, name, args, now):
    start = name == 'fall_offer_help'
    wire = args[0] if start else fall.get('help_target')
    peer = by_id(world, wire)
    if not start and not wire:
        return
    updates, patch = _CLEAR, {}
    affected = [player]
    if start:
        if fall.get('help_target'):
            _fail(4, HELPING, 'already_helping')
        if not nearby(world, player, peer, 8.0) or not idle(player):
            _fail(4, INVALID, 'invalid_assistance_target')
    if peer is not None and peer is not player:
        injured, cfg = root(peer, 'fall'), _config(world, peer)
        if start and (not injured['is_disabled'] or not injured['is_during_recover'] or not cfg):
            _fail(4, NOT_RECOVERING, 'not_meditating')
        seats = injured.get('recover_mates', {}).copy()
        if start:
            index = args[1]
            if type(index) is not int or index not in seats or not _in_ring(player, peer, cfg, index):
                _fail(4, NO_POSITION, 'invalid_help_position')
            if seats[index]:
                _fail(4, FULL, 'occupied_help_position')
            seats[index] = eid(player)
            updates = dict(help_target=eid(peer), help_position=index)
        else:
            seats = {i: b'' if who == eid(player) else who for i, who in seats.items()}
        if cfg and injured['is_during_recover']:
            patch = _progress(injured, now, cfg, seats)
            affected.append(peer)
    writes = [(player, dict(fall=updates))]
    if patch:
        writes.append((peer, dict(fall=patch)))
    receipts = await commit(world, writes)
    await finish(world, receipts, *affected)
    await deliver(player, *_packet(4 if start else 6))
    if patch:
        await deliver(peer, *_notify(patch))
        if start:
            await deliver(player, *_notify(patch))


async def _give(world, player, fall, wire, cfg, now):
    target = by_id(world, wire)
    if (not nearby(world, player, target) or not cfg or not idle(player)
            or not root(target, 'fall').get('is_disabled')):
        _fail(11, INVALID, 'invalid_recipient')
    given = fall.get('help_money_target', {}).copy()
    if game_day(world.tw, fall.get('help_money_ts', 0)) != game_day(world.tw, now):
        given.clear()
    if wire in given:
        _fail(11, ALREADY, 'already_donated')
    wallet = root(player, 'base').get('gold', 0)
    received = root(target, 'base').get('gold', 0)
    pair = world.tw.get('rewards', cfg['beg_reward']).get('gold')
    if pair != (1, 1) or wallet < pair[0] or received + pair[0] >= 1 << 63:
        _fail(11, POOR, 'invalid_donation_balance')
    given[wire] = 1
    receipts = await commit(world, [
        (player, dict(base=dict(gold=wallet - pair[0]),
                      fall=dict(help_money_target=given, help_money_ts=now))),
        (target, dict(base=dict(gold=received + pair[0]))),
    ])
    await finish(world, receipts, player, target)
    await deliver(player, *_packet(11, target_id=wire))
    await deliver(target, *_packet(12))


async def _stop(world, player, data, fall, now, *, complete=False):
    progress = 0.0 if complete else _remaining(fall, now)
    patch = dict(fall=dict(is_disabled=not complete, remain_progress=progress,
                           is_during_recover=0, helper_num=0, help_speedup=0.0,
                           recover_mates={}, fall_recover_ts=0))
    if complete:
        cfg = world.tw.get('fall_config', 1)
        receipts = await _effect(world, player, cfg, False, patch)
    else:
        receipts = await commit(world, [(player, patch)])
    data.stand_at = None
    await finish(world, receipts, player)
    if complete:
        await deliver(player, *_packet(2))


async def handle(world, player, data, name, args):
    fall = root(player, 'fall')
    cfg = _config(world, player)
    now = int(time.time())
    if name == 'fall_set_forbid_disabled':
        choice, = args
        if type(choice) is not bool or root(player, 'base')['level'] < world.tw.get('fall_config', 1)['switch_level']:
            _fail(14, LOW, 'fall_switch_locked')
        if choice != fall['forbid_disabled']:
            receipts = await commit(world, [(player, dict(fall={'forbid_disabled': choice}))])
            await finish(world, receipts, player)
        await deliver(player, *_packet(14))
    elif name == 'fall_report_distance':
        await _report(world, player, data, fall, cfg, args)
    elif name == 'fall_begin_recover':
        await _begin(world, player, data, fall, cfg, args[0], now)
    elif name == 'fall_interrupt_recover':
        if fall['is_during_recover']:
            await _stop(world, player, data, fall, now, complete=not _remaining(fall, now))
    elif name in ('fall_offer_help', 'fall_interrupt_help'):
        await _help(world, player, fall, name, args, now)
    elif name == 'fall_offer_money':
        await _give(world, player, fall, args[0], cfg, now)
    else:
        await _sit(world, player, data, fall, name, args[0])


async def tick(world, player, data):
    fall, now = root(player, 'fall'), int(time.time())
    if fall.get('help_target'):
        target = by_id(world, fall['help_target'])
        if (not nearby(world, player, target, 8) or not mobile(player)
                or root(target, 'fall').get('recover_mates', {}).get(fall['help_position']) != eid(player)):
            receipts = await commit(world, [(player, dict(fall=_CLEAR))])
            await finish(world, receipts, player)
            await deliver(player, *_packet(6))
        return
    if not fall.get('is_disabled'):
        return
    cfg = _config(world, player) or world.tw.get('fall_config', 1)
    if player.combat.dead or not _remaining(fall, now):
        await _stop(world, player, data, fall, now, complete=True)
        return
    if cfg['disable_buff'] not in player.combat.effects:
        receipts = await _effect(world, player, cfg, True, {})
        await finish(world, receipts, player)
    if not fall['is_during_recover']:
        return
    if (not mobile(player) or root(player, 'jump').get('InWater')
            or data.stand_at and math.dist(data.stand_at, player.actor.body.position) > .5):
        await _stop(world, player, data, fall, now)
        return
    seats = fall.get('recover_mates', {}).copy()
    for i, wire in seats.items():
        if wire:
            helper = by_id(world, wire)
            if (not nearby(world, player, helper, 8) or not mobile(helper)
                    or root(helper, 'fall').get('help_target') != eid(player)
                    or not _in_ring(helper, player, cfg, i)):
                seats[i] = b''
    if seats != fall.get('recover_mates'):
        update = _progress(fall, now, cfg, seats)
        receipts = await commit(world, [(player, dict(fall=update))])
        await finish(world, receipts, player)
        await deliver(player, *_notify(update))
