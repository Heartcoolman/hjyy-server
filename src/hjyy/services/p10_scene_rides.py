"""TW 63.1.1.79 shared mount. server-only draft.

couple_ride_service:33,212,363,366,440,448,455,468 sends the master's eid,
reply 0/1 and follower -> seat. other_avatar/equip_views:96,111,150 reads
ride_data.if_couple/max_passenger or an unexpired equipped two-person saddle.
imp_couple_ride:12–90 reads e_c, reply, mount_no. common/errcode.py defines
the 111006/111009–14 family and ERR_OK=0. sync/common/sync_couple_ride:17,32,47
and couple_ride_main_player:35 read master_id, action='cancel', is_master.
SERVER_DRAFT_POLICY: invitations are local, short-lived and generation-bound.
The server anchors passengers to their driver's accepted movement only.
"""

import time

from . import mounts
from .p10_scene import (Refused, by_id, cancel_action, commit, deliver, eid, finish,
                        engaged, mobile, nearby, offer, proposed, root)
from .tw_contracts import sync_event

NO_AVATAR, NOT_RIDING, FULL = 111006, 111009, 111010
UNSUPPORTED, HAS_MASTER, INVALID, CHANGED = 111011, 111012, 111013, 111014
_INVITE = 'rpc_couple_ride_invite_back'
_ACCEPT = 'rpc_couple_ride_reply_back'
_MOVE = 'rpc_couple_ride_change_pos_back'
_KICK = 'rpc_couple_ride_kick_back'
_CLEAR = dict(couple_riding_master=b'', couple_riding_master_body=0,
              couple_riding_mount=0, couple_riding_seat_pos=0)


def _fail(method, code):
    raise Refused('invalid_shared_ride', method, {'e_c': code})


def _mount(world, player):
    mount, inventory = mounts._snapshot(player)
    number = inventory['dress_mount']
    now = int(time.time())
    if (not mount['is_riding'] or not mounts._valid(inventory, number, now)
            or mount['used_mount'] != str(number)):
        return None, 0
    row = world.tw.get('ride_data', number)
    if row.get('if_couple'):
        return row, row.get('max_passenger', 1)
    saddle = inventory.get('dressed_mount_saddles', {}).get(number)
    expires = inventory.get('has_saddles', {}).get(saddle)
    if (saddle and row.get('if_couple_saddle') and saddle in row.get('saddle_id', ())
            and expires is not None and (expires == -1 or expires > now)
            and world.tw.rows['saddle_items'].get(saddle, {}).get('if_couple_riding')):
        return row, 1
    return row, 0


def _followers(player):
    return root(player, 'mount').get('couple_riding_followers', {})


def _leader(world, followers):
    first = min(followers, key=followers.get) if followers else b''
    rider = by_id(world, first)
    return dict(couple_riding_followers=followers, couple_riding_follower_count=len(followers),
                couple_riding_follower=first, couple_riding_follower_body=(
                    root(rider, 'base')['body_type'] if rider else 0))


def _linked(player, leader):
    return root(player, 'mount').get('couple_riding_master') == eid(leader)


def _eligible(world, leader, follower, response):
    if not nearby(world, leader, follower):
        _fail(response, NO_AVATAR)
    if not mobile(leader) or root(leader, 'fall').get('is_disabled'):
        _fail(response, INVALID)
    if root(follower, 'mount').get('couple_riding_master'):
        _fail(response, HAS_MASTER)
    # do_accept_invitation dismounts an invited rider before submitting its
    # response. Check that the dismount really happened before joining.
    if (not mobile(follower) or engaged(follower) or root(follower, 'fall').get('is_disabled')
            or response == _ACCEPT and root(follower, 'mount').get('is_riding')
            or root(leader, 'mount').get('couple_riding_master')
            or world.tw.get('scene_info', leader.actor.body.spaceno).get('fb_riding')):
        _fail(response, INVALID)
    row, seats = _mount(world, leader)
    if not row:
        _fail(response, NOT_RIDING)
    if not seats:
        _fail(response, UNSUPPORTED)
    passengers = _followers(leader)
    empty = next((n for n in range(seats) if n not in passengers.values()), None)
    if empty is None:
        _fail(response, FULL)
    return row, passengers, empty


async def _invite(world, player, wire):
    partner = by_id(world, wire)
    row, _, _ = _eligible(world, player, partner, _INVITE)
    previous, args = proposed(world, partner, 'ride')
    if previous is not player or args != (row['no'],):
        offer(world, partner, 'ride', player, 15, row['no'])
        await deliver(partner, 'rpc_couple_ride_got_invitation', eid(player))
    await deliver(player, _INVITE, {'e_c': 0})


async def _answer(world, player, data, wire, decision):
    leader, args = proposed(world, player, 'ride', wire)
    if (not leader or type(wire) is not bytes or type(decision) is not int
            or decision not in (0, 1) or not nearby(world, player, leader)):
        _fail(_ACCEPT, NO_AVATAR)
    if decision:
        row, passengers, seat = _eligible(world, leader, player, _ACCEPT)
        if args != (row['no'],):
            _fail(_ACCEPT, CHANGED)
        passengers[eid(player)] = seat
        patch = dict(couple_riding_master=wire,
                     couple_riding_master_body=root(leader, 'base')['body_type'],
                     couple_riding_mount=row['model'], couple_riding_seat_pos=seat)
        receipts = await commit(world, [(player, dict(mount=patch)),
                                         (leader, dict(mount=_leader(world, passengers)))])
        cancel_action(world, player)
        player.actor.sync(sync_event('CoupleRide'), dict(master_id=wire))
        leader.actor.sync(sync_event('CoupleRidePos'), dict(is_master=True))
        await finish(world, receipts, player, leader)
    data.offers.pop('ride', None)
    await deliver(leader, 'rpc_couple_ride_invite_reply', dict(reply=decision))
    await deliver(player, _ACCEPT, dict(e_c=0))


async def _move(world, player, wire, seat):
    follower = by_id(world, wire)
    row, capacity = _mount(world, player)
    riders = _followers(player)
    if (not row or not nearby(world, player, follower, 12) or wire not in riders
            or not _linked(follower, player) or type(seat) is not int or not 0 <= seat < capacity):
        _fail(_MOVE, INVALID)
    if riders[wire] != seat:
        if seat in riders.values():
            _fail(_MOVE, FULL)
        riders[wire] = seat
        receipts = await commit(world, [
            (player, dict(mount=_leader(world, riders))),
            (follower, dict(mount=dict(couple_riding_seat_pos=seat))),
        ])
        for p in (player, follower):
            p.actor.sync(sync_event('CoupleRidePos'), {'is_master': p is player})
        await finish(world, receipts, player, follower)
    await deliver(player, _MOVE, {'e_c': 0})


async def _depart(world, player, name, args):
    kick = name == 'rpc_couple_ride_kick_follower'
    master_id = root(player, 'mount').get('couple_riding_master')
    leader = by_id(world, master_id) if master_id else player
    if master_id and kick:
        _fail(_KICK, INVALID)
    if name == 'rpc_couple_ride_leave_riding' and not master_id:
        return
    riders = _followers(leader) if leader else {}
    if kick and (type(args[0]) is not bytes or args[0] not in riders):
        _fail(_KICK, NO_AVATAR)
    targets = [eid(player)] if master_id else [args[0]] if kick else list(riders)
    writes, leaving = [], []
    for wire in targets:
        follower = by_id(world, wire)
        if follower and (not leader or _linked(follower, leader)):
            leaving.append(follower)
            writes.append((follower, dict(mount=_CLEAR)))
        riders.pop(wire, None)
    if leader and targets:
        writes.append((leader, dict(mount=_leader(world, riders))))
    if not writes:
        return
    receipts = await commit(world, writes)
    for p in leaving:
        p.actor.sync(sync_event('CoupleRideDown'),
                     dict(action='cancel') if name == 'rpc_cancel_couple_ride' else {})
    if leader:
        leader.actor.sync(sync_event('CoupleRidePos'), {'is_master': True})
    await finish(world, receipts, *(p for p, _ in writes))
    if kick:
        await deliver(player, _KICK, {'e_c': 0})
        for p in leaving:
            await deliver(p, 'rpc_couple_ride_kicked_notify',
                          dict(mount_no=root(player, 'mounts_data')['dress_mount']))


async def handle(world, player, data, name, args):
    if name == 'rpc_couple_ride_invite_other':
        await _invite(world, player, *args)
    elif name == 'rpc_couple_ride_reply_invitation':
        await _answer(world, player, data, *args)
    elif name == 'rpc_couple_ride_change_pos':
        await _move(world, player, *args)
    else:
        await _depart(world, player, name, args)


async def follow(world, player, driver, *, source):
    from hjyy.entities.player_avatar import apply_local_pose_locked
    body = player.actor.body
    if body.position != driver.position or body.yaw != driver.yaw:
        await apply_local_pose_locked(world, player, driver.position, driver.yaw,
                                      time.monotonic(), source=source, await_confirmation=False)


async def tick(world, player, data):
    mount = root(player, 'mount')
    master_id = mount.get('couple_riding_master')
    followers = mount.get('couple_riding_followers', {})
    if master_id:
        leader = by_id(world, master_id)
        if (not mount.get('is_riding') and nearby(world, player, leader, 12)
                and mobile(player) and mobile(leader)
                and _followers(leader).get(eid(player)) == mount['couple_riding_seat_pos']):
            row, seats = _mount(world, leader)
            if (row and mount['couple_riding_mount'] == row['model']
                    and mount['couple_riding_seat_pos'] < seats):
                await follow(world, player, leader.actor.body, source='couple_ride')
                return
        receipts = await commit(world, [(player, dict(mount=_CLEAR))])
        player.actor.sync(sync_event('CoupleRideDown'), {})
        await finish(world, receipts, player)
    elif followers:
        _, capacity = _mount(world, player)
        current = {pid: seat for pid, seat in followers.items()
                   if seat < capacity and mobile(player)
                   and nearby(world, player, peer := by_id(world, pid), 12)
                   and _linked(peer, player)}
        if current != followers:
            receipts = await commit(world, [(player, dict(mount=_leader(world, current)))])
            player.actor.sync(sync_event('CoupleRidePos'), {'is_master': True})
            await finish(world, receipts, player)
