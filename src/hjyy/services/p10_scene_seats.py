"""TW 63.1.1.79 ordinary chairs and boat rentals. server-only draft.

* interact_com_service:917,931 and team_confirm:1503 send eid, [x,y,z,slot],
  a flag and optional payment/stage/animation/skip. The by-number form sends
  no, pos. imp_interactcom:87,91 receives only e_c. check_common_sit_down:2041
  uses 111111 for a blocked seat and 209933 when it is taken.
* InteractComEntity.create_local_entity:65 and refresh_effect:2359 use
  components keys such as '54_1'. VIRTUAL_INTERACTCOM=True, interactcom:720
  and static_interactcom_entity:133 resolve no_need_create chairs using the
  INT placement key in spaces.sN.interactPointStuff, never the template ID.
* interact_com_service:1056,1093,1135-1350,1397 and boat_consts.py define
  interactcom_boat_do_event({event,errcode,data}), seats_info, pid,
  desired_seat, boat_id and fee_boat. boat_seats:149-171 and team_confirm:
  1579,2060 use index+eid for swaps. Slots enumerate paddlers then passengers.
* _interactcom_boat_get_entrance_fee takes the boatman's number at :1302.
  Its confirmation lambda:1321 -> npc_func.npc_ai_event:828 -> battle_npc_service:
  37 sends chat_send_ai_event(eid,13,main_player_id). npc_talk_event[13]
  is buy_ticket, action_name '-1'. The quote never debits the customer.
* Public ferry: interact_com_service:1423-1618, area_map:1736 read pairs
  [point_index,state], reserved seat IDs, a pay prompt, then try_attach.
  Payment is opt-in and always rechecks the live reservation.

SERVER_DRAFT_POLICY: distance checks, short-lived quotes and consent. Equal
tariffs of the same boat type share a timed local pass. A public ferry follows
the six row points at move_speed.boat_speed_normal with the table stop/pay
windows. No race, holiday, estate, fishing or minigame is enabled.
"""

import math
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC
from hjyy.sync.p10_scene import INTERACT_ENTITY
from hjyy.sync.schema import View
from .money_exchange import WALLETS
from .p10_scene import (Refused, active, by_id, cancel_action, close_to, commit,
                        deliver, eid, finish, idle, mobile, nearby, offer,
                        proposed, realm, root)
from .p10_scene_rides import follow
from .visibility import Actor, Stationary

_STAND = 'rpc_interactcom_stand_up'
_SIT_BACK = 'rpc_interactcom_sit_down_back'
_EMPTY = {'boat_info': {}, 'boat_pos_idx': -1}
_INVALID, _FULL, _DISTANT, _ON, _OFF, _BAD_SLOT = range(122028, 122034)
_STALE, _NO_DRIVER, _OCCUPIED = 122034, 122035, 122041
_POOR, _NEED_PAY, _DENIED = 122044, 122045, 122047
_NOT_OWNER, _BAD_TARGET = 123061, 123063
_STOPPED, _MOVING, _PAY = 1, 0, 2


def _packet(event, code=0, **data):
    return 'interactcom_boat_do_event', dict(event=event, errcode=code, data=data)


def _fail(event, code):
    raise Refused('boat_unavailable', *_packet(event, code))


def _ferry(world, scene):
    key = world.tw.rows['space_to_boat_index'].get(scene, {}).get('boat_id')
    return world.tw.rows['public_boat_data'].get(key)


def _journey(world, row, now):
    """Monotonic local route, beginning at the authored entrance (point6)."""
    speed = world.tw.get('move_speed', 1)['boat_speed_normal']
    stop, pay = row['stop_time'], row['pay_time']
    points = [row[f'point{i}'] for i in range(1, 7)]
    legs = [(points[i-1], points[i]) for i in range(len(points))]
    travel = [max(1, int(math.ceil(math.dist(a, b) / speed))) for a, b in legs]
    elapsed = max(0, now - realm(world).opened) % (sum(travel) + len(points) * (stop + pay))
    for i, ((start, end), duration) in enumerate(zip(legs, travel)):
        point = i or len(points)
        if elapsed < stop:
            return point, _STOPPED, start, now + stop - elapsed
        if elapsed < stop + pay:
            return point, _PAY, start, now + stop + pay - elapsed
        elapsed -= stop + pay
        if elapsed < duration:
            pos = tuple(a + (b - a) * elapsed / duration for a, b in zip(start, end))
            return i + 1, _MOVING, pos, now + duration - elapsed
        elapsed -= duration
    raise RuntimeError('Bad ferry timetable')


def _spawn(world, kind, no, serial, position, yaw, schema, props):
    entity = world.app.entity(kind, new_id())
    return Actor(entity, Properties(entity.guid, schema, LIVE_VERSION, props),
                 Stationary(tuple(position), float(yaw)), placement=serial, template=no)


def _build(world, scene):
    tw = world.tw
    if tw.rows['scene_info'].get(scene, {}).get('space_type') != 0:
        return {}
    result, vendors = {}, set()
    for serial, row in tw.rows.get(f'spaces.s{scene}.interactPointStuff', {}).items():
        no = row.get('No')
        if (not no or not row.get('is_loaded', 1) or row.get('no_need_create')
                or not row.get('position')):
            continue
        key = f"{no}_{row.get('state')}"
        component = tw.rows['components'].get(key, {})
        kind = component.get('use')
        if kind == 2:
            # Ordinary sitting only. Reject swings and scripted stage props.
            if 'sitdrink' not in component.get('use_play_action', ()):
                continue
        elif kind == 4:
            boat = tw.rows['boats'].get(no)
            if not boat or boat.get('stuff_type') not in (0, 1) or not boat.get('pay_npc_id'):
                continue
            vendors.update(boat['pay_npc_id'])
        else:
            continue
        props = dict(No=key, com_serial_id=serial)
        actor = _spawn(world, 'InteractComEntity', no, serial, row['position'],
                       row.get('orientation', 0.0), INTERACT_ENTITY, props)
        result[actor.guid] = actor
    for serial, row in tw.rows.get(f'spaces.s{scene}.npc', {}).items():
        no = row.get('npc_no')
        # SERVER_DRAFT_POLICY: keep the six rebirth_type 3 boatmen available
        # at their authored anchors instead of rolling the spawn lottery.
        if no not in vendors or not (row.get('is_loaded') or row.get('rebirth_type') == 3):
            continue
        props = dict(No=no, serial_id=serial, base={'GraphParameters': {}})
        actor = _spawn(world, 'BattleNpc', no, serial, row['position'],
                       row.get('orientation', 0.0), NPC, props)
        result[actor.guid] = actor
    ferry = _ferry(world, scene)
    if ferry and tw.get('npcs', ferry['npc_id']).get('is_public_boat'):
        props = dict(No=ferry['npc_id'], serial_id=ferry['id'], base={'GraphParameters': {}})
        actor = _spawn(world, 'BattleNpc', ferry['npc_id'], ferry['id'], ferry['entrance'],
                       ferry['orientation'], NPC, props)
        result[actor.guid] = actor
    return result


def candidates(world, scene):
    state = realm(world)
    if scene not in state.actors:
        state.actors[scene] = _build(world, scene)
    result = state.actors[scene]
    if row := _ferry(world, scene):
        _, _, position, _ = _journey(world, row, int(time.time()))
        for actor in result.values():
            if actor.template == row['npc_id']:
                actor.body = Stationary(position, float(row['orientation']))
    return result


def _visible(world, player):
    actors = candidates(world, player.actor.body.spaceno)
    for guid, member in player.view.members.items():
        if actors.get(guid) is member.actor:
            yield member.actor


def _actor(world, player, wire, *, visible=True):
    if type(wire) is bytes and wire:
        actors = (_visible(world, player) if visible else
                  candidates(world, player.actor.body.spaceno).values())
        return next((a for a in actors if a.entity.wire_id == wire), None)


def _component(world, actor):
    if actor.entity.kind != 'InteractComEntity':
        return {}
    return world.tw.get('components', actor.properties.snapshot_root('No', View.OBSERVER))


def _chair(world, player, key):
    if type(key) is int:
        table = world.tw.rows.get(f'spaces.s{player.actor.body.spaceno}.interactPointStuff', {})
        point = table.get(key, {})
        if (not point.get('no_need_create') or not point.get('is_loaded', 1)
                or point.get('serial_id') != key):
            return None, {}
        row = world.tw.rows['components'].get(f"{point.get('No')}_{point.get('state')}", {})
        return point.get('position'), row
    actor = _actor(world, player, key)
    if not actor:
        from . import b3_scene_interact as props
        actor = props._visible(player, key)
        if not actor or not any(obj.actor is actor for obj in props.objects(
                world, player, player.actor.body.spaceno)):
            return None, {}
    return actor.body.position, _component(world, actor)


async def change_pose(world, player, key, info, target):
    # state_sit_down:700-710 sends the target state. Both static serials and
    # entity IDs resolve through the same seat definition used at sit-down.
    anchor, row = _chair(world, player, key)
    if not anchor or not mobile(player) or not close_to(
            player.actor.body.position, anchor, row.get('interact_distance', 0)):
        _sit_fail()
    no = row['stuff_id']
    current = info.get('stat') or row['state_id']
    if target == current:
        return
    rule = world.tw.rows['com_player_change'].get(f'{no}_{current}', {})
    if (rule.get('change_state_id') != target
            or f'{no}_{target}' not in world.tw.rows['com_player_state']):
        raise Refused('chair_state_not_available')
    receipts = await commit(world, [(player, dict(interactcom=dict(stat=target)))])
    await finish(world, receipts, player)


def _sit_fail(code=111111):
    raise Refused('seat_unavailable', _SIT_BACK, code)


async def _stand(world, player):
    if root(player, 'interactcom').get('chair_info'):
        patch = {'chair_info': {}}
        if 'stat' in root(player, 'interactcom'):
            patch['stat'] = 0
        receipts = await commit(world, [(player, dict(interactcom=patch))])
        await finish(world, receipts, player)
    await deliver(player, 'rpc_interactcom_stand_up_back', 0)


async def _sit(world, player, name, args):
    key, provided, *extra = args
    if name == 'rpc_interactcom_sit_down_by_no':
        if type(key) is not int:
            _sit_fail()
        slot = 0
    else:
        if type(key) is not bytes:
            _sit_fail()
        if (type(provided) is not list or len(provided) != 4 or type(provided[3]) is not int
                or type(extra[0]) is not int or extra[0] not in (0, 1)):
            _sit_fail()
        slot, provided = provided[3], provided[:3]
        if len(extra) > 1:
            _, pay, stage, anim, skip = extra
            if (pay is not False or stage not in (b'', '') or anim not in (b'', '')
                    or skip is not False and skip is not None):
                _sit_fail()
    anchor, definition = _chair(world, player, key)
    pos = player.actor.body.position
    if (definition.get('use') != 2 or not close_to(provided, pos, .75)
            or not ('sitdrink' in definition.get('use_play_action', ())
                    or definition.get('is_toy') and definition['id'] in world.tw.rows['com_player_change'])
            or not anchor or not close_to(pos, anchor, definition['interact_distance'])
            or not 0 <= slot < definition.get('max_sit_count', 1)):
        _sit_fail()
    wire = key
    value = '(' + ','.join(map(str, (*pos, slot))) + ')'
    for other in world.players.values():
        if (not active(world, other) or other.actor.body.spaceno != player.actor.body.spaceno
                or other.space_id != player.space_id):
            continue
        old = root(other, 'interactcom').get('chair_info', {}).get(wire)
        if old and old.endswith(f',{slot})'):
            if other is player:
                return await deliver(player, _SIT_BACK, 0)
            _sit_fail(209933)
    if not idle(player):
        _sit_fail()
    patch = {'chair_info': {wire: value}}
    if 'stat' in player.actor.properties.schema.children['interactcom'].children:
        patch['stat'] = definition['state_id']
    receipts = await commit(world, [(player, {'interactcom': patch})])
    cancel_action(world, player)
    await finish(world, receipts, player)
    await deliver(player, _SIT_BACK, 0)


def ticket_event(tw, number):
    if type(number) is not int:
        return False
    row = tw.rows['npc_talk_event'].get(number, {})
    return row.get('name') == 'buy_ticket' and row.get('action_name') == '-1'


def _rate(boat):
    return tuple(boat.get(k) for k in ('stuff_type', 'pay_effect_time', 'token_type', 'pay_price'))


def _boatman(world, player, no):
    if type(no) is not int:
        _fail(14, _INVALID)
    actor = next((a for a in _visible(world, player)
                  if a.template == no and a.entity.kind == 'BattleNpc'), None)
    if not actor or not close_to(player.actor.body.position, actor.body.position, 6.0):
        _fail(14, _DISTANT)
    nearest = []
    for ship in candidates(world, player.actor.body.spaceno).values():
        boat = world.tw.rows['boats'].get(ship.template)
        if boat and no in boat.get('pay_npc_id', ()):
            dist = math.dist(ship.body.position, actor.body.position)
            if dist <= boat['pay_detect_range']:
                nearest.append((dist, boat['id']))
    if not nearest:
        _fail(14, 122043)
    return actor, world.tw.get('boats', min(nearest)[1])


async def _quote(world, player, data, no):
    npc, boat = _boatman(world, player, no)
    offer(world, player, 'fee', player, 30, npc.entity.wire_id, no, boat['id'], _rate(boat))
    await deliver(player, *_packet(14, fee_boat=boat['id']))


async def _buy(world, player, data, npc_id, number, target):
    if not ticket_event(world.tw, number):
        raise Refused('unhandled_npc_ai_event')
    owner, args = proposed(world, player, 'fee')
    if (owner is not player or target != eid(player) or npc_id != args[0]
            or not idle(player) or type(npc_id) is not bytes or type(target) is not bytes):
        _fail(11, _INVALID)
    npc, boat = _boatman(world, player, args[1])
    if (npc.entity.wire_id != npc_id or boat['id'] != args[2] or _rate(boat) != args[3]
            or number not in world.tw.get('npcs', npc.template).get('button_1_params', ())):
        _fail(11, _INVALID)
    now = int(time.time())
    paid = root(player, 'interactcom').get('boat_use_ts', {}).copy()
    token, price = boat['token_type'], boat['pay_price']
    key = WALLETS.get(token)
    if not key or price <= 0 or boat['pay_effect_time'] <= 0:
        _fail(11, _INVALID)
    if paid.get(boat['id'], 0) > now:
        _fail(11, _ON)
    current = root(player, 'base').get(key, 0)
    if current < price:
        _fail(11, _POOR)
    for no, other in world.tw.rows['boats'].items():
        if _rate(boat) == _rate(other):
            paid[no] = now + boat['pay_effect_time']
    writes = [(player, dict(base={key: current - price}, interactcom={'boat_use_ts': paid}))]
    receipts = await commit(world, writes)
    data.offers.pop('fee', None)
    await finish(world, receipts, player)
    await deliver(player, *_packet(11, cur_pay_token=token, cur_pay_price=price))


def _aboard(player):
    info = root(player, 'interactcom')
    return info.get('boat_info') or [], info.get('boat_pos_idx', -1)


def _passengers(world, boat_id):
    for player in world.players.values():
        if active(world, player):
            info, slot = _aboard(player)
            if info and info[1] == boat_id:
                yield player, slot


def _ship(world, player, wire, event):
    actor = _actor(world, player, wire)
    if not actor:
        _fail(event, _INVALID)
    ferry = _ferry(world, player.actor.body.spaceno)
    if ferry and ferry['npc_id'] == actor.template:
        config, distance = ferry, ferry['boat_distance']
    else:
        config = world.tw.rows['boats'].get(actor.template)
        if not config:
            _fail(event, _INVALID)
        distance = _component(world, actor)['interact_distance']
    if not close_to(player.actor.body.position, actor.body.position, distance):
        _fail(event, _DISTANT)
    return actor, config


def _seats(world, actor, cfg, *, holds=False):
    count = cfg.get('max_player') or (len(cfg['boating_offset']) + len(cfg['passenger_offset']))
    result = [b''] * count
    wire = actor.entity.wire_id
    for player, idx in _passengers(world, wire):
        if 0 <= idx < count:
            result[idx] = eid(player)
    if holds:
        pending, now = realm(world).tickets, int(time.time())
        for idx, taken in enumerate(result):
            record = pending.get((wire, idx))
            if not taken and record and record[1] > now:
                peer = world.players.get(record[0])
                if peer and active(world, peer):
                    result[idx] = eid(peer)
    return result


def _valid_slot(index, seats, event):
    if type(index) is not int or not 0 <= index < len(seats):
        _fail(event, _BAD_SLOT)


async def _attach(world, player, actor, slot, *, ticket=None):
    wire = actor.entity.wire_id
    if not idle(player):
        _fail(1, _ON)
    details = dict(number=actor.template, entity=wire)
    patch = {'interactcom': dict(boat_info=details, boat_pos_idx=slot)}
    if ticket:
        base = root(player, 'base')
        if base.get('gold', 0) < ticket['ticket_value']:
            _fail(1, 125548)
        patch['base'] = {'gold': base['gold'] - ticket['ticket_value']}
        details.update(route=ticket['id'], public=True)
    receipts = await commit(world, [(player, patch)])
    if ticket:
        realm(world).tickets.pop((wire, slot), None)
    cancel_action(world, player)
    await finish(world, receipts, player)
    await deliver(player, *_packet(1, is_public_boat=bool(ticket)))


async def _try(world, player, wire, slot):
    actor, cfg = _ship(world, player, wire, 1)
    seats = _seats(world, actor, cfg)
    _valid_slot(slot, seats, 1)
    if seats[slot]:
        _fail(1, _OCCUPIED)
    if not idle(player):
        _fail(1, _ON)
    if 'max_player' in cfg:
        record = realm(world).tickets.get((wire, slot))
        now = int(time.time())
        if (not record or record[0] != player.actor.guid or record[1] <= now or not record[2]
                or _journey(world, cfg, now)[1] != _PAY):
            _fail(1, 125557)
        return await _attach(world, player, actor, slot, ticket=cfg)
    if slot == 0:
        paid = root(player, 'interactcom').get('boat_use_ts', {})
        if paid.get(actor.template, 0) <= int(time.time()):
            _fail(1, _NEED_PAY)
        return await _attach(world, player, actor, slot)
    driver = by_id(world, seats[0])
    if not nearby(world, player, driver):
        _fail(1, _NO_DRIVER)
    offer(world, driver, 'passenger', player, 10, wire, slot)
    await deliver(driver, *_packet(12, pid=eid(player), desired_seat=slot, boat_id=wire,
                                   nickname=root(player, 'base')['nickname']))


async def _confirm(world, player, data, wire, passenger_id, slot, accept):
    peer, args = proposed(world, player, 'passenger', passenger_id)
    if (not nearby(world, player, peer) or type(accept) is not bool
            or type(slot) is not int or args != (wire, slot)):
        _fail(13, _DENIED)
    actor, cfg = _ship(world, player, wire, 13)
    seats = _seats(world, actor, cfg)
    _valid_slot(slot, seats, 13)
    if eid(player) != seats[0] or seats[slot]:
        _fail(13, _OCCUPIED)
    if accept:
        _ship(world, peer, wire, 13)
        await _attach(world, peer, actor, slot)
    data.offers.pop('passenger', None)
    await deliver(peer, *_packet(13, 0 if accept else _DENIED))


async def _invite(world, player, data, wire, reply=None):
    if reply is None:
        peer = by_id(world, wire)
        info, slot = _aboard(player)
        if not info or slot != 0 or len(info) > 3:
            _fail(20, _NOT_OWNER)
        if not nearby(world, player, peer) or not idle(peer):
            _fail(20, _BAD_TARGET)
        actor, cfg = _ship(world, player, info[1], 20)
        if b'' not in _seats(world, actor, cfg):
            _fail(20, _FULL)
        offer(world, peer, 'boat', player, 15, info[1])
        await deliver(peer, *_packet(21, pid=eid(player), nickname=root(player, 'base')['nickname']))
        await deliver(player, *_packet(20))
        return
    owner, args = proposed(world, player, 'boat', wire)
    if type(reply) is not bool or not nearby(world, player, owner):
        _fail(22, _BAD_TARGET)
    if reply:
        actor, cfg = _ship(world, player, args[0], 22)
        seats = _seats(world, actor, cfg)
        if seats[0] != eid(owner):
            _fail(22, _NO_DRIVER)
        if b'' not in seats:
            _fail(22, _FULL)
        await _attach(world, player, actor, seats.index(b''))
    data.offers.pop('boat', None)
    await deliver(player, *_packet(22))
    await deliver(owner, *_packet(23, 0 if reply else _DENIED))


async def _exchange(world, player, data, destination, wire, accept=None):
    info, origin = _aboard(player)
    if not info or len(info) > 3:
        _fail(3, _OFF)
    actor, cfg = _ship(world, player, info[1], 3)
    seats = _seats(world, actor, cfg)
    _valid_slot(destination, seats, 3)
    if (type(wire) is not bytes or seats[destination] != wire
            or seats[origin] != eid(player) or destination == origin):
        _fail(3, _STALE)
    if accept is None and wire:
        other = by_id(world, wire)
        if not nearby(world, player, other):
            _fail(3, _BAD_TARGET)
        offer(world, other, 'swap', player, 10, info[1], origin, destination)
        return await deliver(other, *_packet(4, from_id=eid(player), from_pos=origin))
    writes = [(player, dict(interactcom=dict(boat_pos_idx=destination)))]
    if accept is not None:
        sender, args = proposed(world, player, 'swap', wire)
        if (type(accept) is not bool or not nearby(world, player, sender)
                or args != (info[1], destination, origin)):
            _fail(3, _STALE)
        if not accept:
            data.offers.pop('swap', None)
            return await deliver(sender, *_packet(10, 122049))
        writes.append((sender, dict(interactcom=dict(boat_pos_idx=origin))))
    elif origin == 0:
        _fail(3, _NO_DRIVER)
    for person, update in writes:
        if update['interactcom']['boat_pos_idx'] == 0:
            paid = root(person, 'interactcom').get('boat_use_ts', {})
            if paid.get(actor.template, 0) <= int(time.time()):
                _fail(3, _NEED_PAY)
    receipts = await commit(world, writes)
    data.offers.pop('swap', None)
    await finish(world, receipts, *(p for p, _ in writes))
    for person, _ in writes:
        await deliver(person, *_packet(3))


async def _leave(world, player, args, *, kick=False):
    info, slot = _aboard(player)
    if not info:
        _fail(2, _OFF)
    if kick and (slot != 0 or len(info) > 3):
        _fail(19, _NOT_OWNER)
    if args:
        water, pos = args
        if (type(water) is not bool or type(pos) is not list or len(pos) != 4
                or not all(type(x) in (int, float) and -1e9 < x < 1e9 for x in pos)):
            _fail(2, _BAD_SLOT)
    # The client's probe can miss the ground and send zeroes. Never move a
    # player to the reported coordinates, even if the boat entity disappeared.
    users = [player]
    if slot == 0 and len(info) <= 3:
        users = [p for p, _ in _passengers(world, info[1]) if not kick or p is not player]
    receipts = await commit(world, [(p, dict(interactcom=_EMPTY)) for p in users])
    await finish(world, receipts, *users)
    for p in users:
        await deliver(p, *_packet(2, pid=eid(p)))
    if kick:
        await deliver(player, *_packet(19))


def _clear_hold(world, player):
    holds = realm(world).tickets
    for key, reservation in list(holds.items()):
        if reservation[0] == player.actor.guid:
            del holds[key]


async def _public(world, player, name, args):
    row = _ferry(world, player.actor.body.spaceno)
    if not row:
        _fail(29, _INVALID)
    now = int(time.time())
    point, state, _, until = _journey(world, row, now)
    if name == 'rpc_interactcom_all_stop_id':
        return await deliver(player, *_packet(31, id_list=[[point, state]]))
    if name == 'rpc_interactcom_boat_release_seat':
        _clear_hold(world, player)
        return await deliver(player, *_packet(25))
    wire = args[0]
    ship, cfg = _ship(world, player, wire, 29)
    if cfg is not row:
        _fail(29, _INVALID)
    if name == 'rpc_interactcom_get_boat_state':
        return await deliver(player, *_packet(29, state=state))
    seats = _seats(world, ship, cfg, holds=True)
    if name == 'rpc_interactcom_occupy_seats_info':
        return await deliver(player, *_packet(28, boat_id=wire, occupy_seats_info=seats))
    slot = args[1]
    _valid_slot(slot, seats, 24)
    if state != _STOPPED or not idle(player):
        _fail(24, 125547)
    if seats[slot] and seats[slot] != eid(player):
        _fail(24, 125559)
    _clear_hold(world, player)
    realm(world).tickets[wire, slot] = (player.actor.guid, until + row['pay_time'], False)
    await deliver(player, *_packet(24, time=until))


_PUBLIC = {'rpc_interactcom_all_stop_id', 'rpc_interactcom_get_boat_state',
           'rpc_interactcom_occupy_seats_info', 'rpc_interactcom_boat_release_seat',
           'rpc_interactcom_boat_occupy_seat'}


async def handle(world, player, data, name, args):
    if name == _STAND:
        await _stand(world, player)
    elif name.startswith('rpc_interactcom_sit_down'):
        await _sit(world, player, name, args)
    elif name == '_interactcom_boat_get_entrance_fee':
        await _quote(world, player, data, *args)
    elif name == 'chat_send_ai_event':
        await _buy(world, player, data, *args)
    elif name in _PUBLIC:
        await _public(world, player, name, args)
    elif name == 'rpc_interactcom_boat_seats_info':
        actor, cfg = _ship(world, player, args[0], 9)
        await deliver(player, *_packet(9, boat_id=args[0], seats_info=_seats(world, actor, cfg)))
    elif name == 'rpc_interactcom_boat_try_attach':
        await _try(world, player, *args)
    elif name == 'rpc_interactcom_boat_confirm_attach':
        await _confirm(world, player, data, *args)
    elif name in ('interactcom_boat_invite', 'interactcom_boat_reply_invitation'):
        if len(args) == 2 and type(args[1]) is not bool:
            _fail(22, _BAD_TARGET)
        await _invite(world, player, data, *args)
    elif name in ('rpc_interactcom_boat_exchange_pos', 'rpc_interactcom_boat_exchange_pos_accept'):
        if len(args) == 3 and type(args[2]) is not bool:
            _fail(3, _STALE)
        await _exchange(world, player, data, *args)
    elif name in ('rpc_interactcom_boat_detach_client', 'rpc_interactcom_boat_kick_all'):
        await _leave(world, player, args, kick=name.endswith('kick_all'))
    else:
        raise Refused('unknown_interaction')


async def _reservation_tick(world, player, data):
    now, held = int(time.time()), realm(world).tickets
    for key, (guid, until, notified) in list(held.items()):
        if guid != player.actor.guid:
            continue
        wire, slot = key
        row = _ferry(world, data.scene)
        ship = _actor(world, player, wire)
        if (not row or not ship or until <= now or not idle(player)
                or not close_to(player.actor.body.position, ship.body.position, row['boat_distance'])):
            held.pop(key, None)
            continue
        if not notified and _journey(world, row, now)[1] == _PAY:
            held[key] = (guid, until, True)
            await deliver(player, *_packet(26, boat_id=wire, seat_id=slot))


async def tick(world, player, data):
    if realm(world).tickets:
        await _reservation_tick(world, player, data)
    interaction = root(player, 'interactcom')
    chair = interaction.get('chair_info')
    if chair:
        anchor, row = _chair(world, player, next(iter(chair)))
        if (not anchor or not mobile(player) or root(player, 'mount').get('is_riding')
                or not close_to(player.actor.body.position, anchor, row.get('interact_distance', 0))):
            await _stand(world, player)
        return
    info, slot = _aboard(player)
    if not info:
        return
    wire = info[1]
    actor = _actor(world, player, wire, visible=False)
    body = player.actor.body
    if actor and mobile(player) and not root(player, 'mount').get('is_riding'):
        if len(info) > 3:
            ferry = _ferry(world, data.scene)
            if ferry and close_to(body.position, actor.body.position, ferry['boat_distance']):
                body.position, body.yaw = actor.body.position, actor.body.yaw
                if player.travel:
                    player.travel.relocate(time.monotonic())
                return
        elif slot == 0:
            valid = interaction.get('boat_use_ts', {}).get(actor.template, 0)
            if valid > time.time() and close_to(body.position, actor.body.position, 12.0):
                actor.body = Stationary(tuple(body.position), float(body.yaw))
                return
        else:
            driver = next((p for p, i in _passengers(world, wire) if i == 0), None)
            if nearby(world, player, driver, 12):
                follow(player, driver)
                return
    receipts = await commit(world, [(player, dict(interactcom=_EMPTY))])
    await finish(world, receipts, player)
    await deliver(player, *_packet(2, pid=eid(player)))
