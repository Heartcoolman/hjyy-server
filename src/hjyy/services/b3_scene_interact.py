"""63.1.1.79 local scene service. server-only draft, see M3_WAVE_B3_B4_SPEC.

SERVER_DRAFT_POLICY: share P10's scene lock, membership checks, checkpoints
and vehicle authority. Accepted movement remains the only source of position.
Temporary objects and offers expire with the scene epoch. Unverified calls
never generate resources, client-specified effects or travel destinations.
"""
from contextlib import AsyncExitStack
from copy import deepcopy
from dataclasses import dataclass
import math
import time
from uuid import uuid4

from hjyy.sync.live import FieldError, NPC
from hjyy.sync.p10_scene import INTERACT_ENTITY
from hjyy.sync.schema import View
from . import item_routing, mounts, p10_scene as scene, p10_scene_actions, p10_scene_seats as seats
from . import dungeon_interactions, p11_spar, qinggong, toy_collect, visits
from .movement import MoveError
from .p10_scene import Refused, close_to, deliver, eid, root
from .tables import TableError
from .task_items import NORMAL_BAG, item_entries
from .tw_data import generation_index
from .visibility import Stationary


def require(condition, reason='invalid_scene_state', *reply):
    if not condition:
        raise Refused(reason, *reply)


def _text(value):
    if type(value) is bytes:
        try:
            value = value.decode()
        except UnicodeError:
            return ''
    return value if type(value) is str else ''


def _flag(value):
    require(type(value) in (bool, int) and value in (0, 1), 'invalid_flag')
    return bool(value)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _valid_y(tw, number, height):
    bounds = tw.rows['space_overstep'].get(number, {})
    return (bounds.get('valid_Y_axis_bound', -math.inf) <= height
            <= bounds.get('valid_Y_highest_bound', math.inf))


def protected(tw, number, point):
    # safe_area_guard[id].guard_no lists guards. P11 checks the XZ radius
    # and region_type 2 polygons from the same currently loaded generation.
    zone = p11_spar.locate(tw, number, point)
    return zone is None or zone.safe


def _local(player):
    data = player.b3_scene_runtime
    scope = player.view.epoch, player.actor.body.spaceno, player.space_id
    if data.get('scope') != scope:
        data.clear()
        data['scope'] = scope
    return data


def _visible(player, wire):
    if type(wire) is bytes and wire:
        return next((m.actor for m in player.view.members.values()
                     if m.actor.entity.wire_id == wire), None)


async def _patch(world, player, **updates):
    receipts = await scene.commit(world, [(player, updates)])
    await scene.finish(world, receipts, player)


async def _transaction(world, player, mutate):
    # Preflight the same R4 inventory changes under the character lock. A full
    # destination cannot consume a feed, change a timer or generate a receipt.
    preview = player.actor.properties.snapshot(View.STORE)
    try:
        mutate(preview)
    except (FieldError, TableError):
        raise Refused('inventory_unavailable') from None
    receipt = await world.change_locked(player, 'b3scene.' + uuid4().hex, mutate)
    await scene.finish(world, [receipt], player)


def _stack(state, key):
    value = state[NORMAL_BAG].get(key)
    return value if type(value) is dict and value.get('wrap_count', 0) > 0 else {}


def _consume_one(state, tw, key, number):
    # R4 spends bound stacks in slot order. An ID-addressed request must not
    # silently consume a different player's stack or another stack of this No.
    bag = state[NORMAL_BAG]
    stacks = [(entry.get('bind', 0) * -1, entry['index'], k) for k, entry in item_entries(bag)
              if isinstance(entry, dict) and entry.get('No') == number]
    require(stacks and min(stacks)[2] == key and item_routing.destination(tw, number) == NORMAL_BAG
            and item_routing.consume_material(state, tw, number, 1), 'invalid_selected_stack')


# common/errcode:2877-82, mount_service:398-446. EQUIP events are consumed by
# imp_equips:16 -> equip_service:175,299-327, not the empty mounts_do_event.
def saddle(tw, mount, data, no, number, equip, now):
    def check(ok, code):
        require(ok, 'invalid_saddle', 'rpc_mount_equip_saddle_back', code, {})

    check(type(no) is int and no in data['has_mounts'], 111068)
    check(mounts._valid(data, no, now), 111069)
    row = tw.rows['ride_data'].get(no, {})
    check(type(number) is int and row.get('if_couple_saddle')
          and number in row.get('saddle_id', ()), 111067)
    if equip:
        check(number not in mounts.UNAVAILABLE_SADDLES and mounts.ride_available(tw, no), 111067)
    saddle_row = tw.rows['saddle_items'].get(number, {})
    check(number in data.get('has_saddles', {}) and saddle_row.get('stuff_no')
          in tw.rows['saddle_stuffs'].get(number, {}).get('stuff_nos', ()), 111070)
    end = data['has_saddles'][number]
    check(end == -1 or end > now, 111071)
    check(not mount.get('couple_riding_followers') and not mount.get('couple_riding_master'), 111076)
    worn = dict(data.get('dressed_mount_saddles', {}))
    if equip:
        worn = {k: v for k, v in worn.items() if v != number}
        worn[no] = number
    else:
        check(worn.pop(no, None) == number, 111070)
    return worn


def _pendant_slot(tw, no, part, accessory):
    # mount_service:24,626-707 uses saddle_no ^ SADDLE_NO_EOR for saddles.
    # ride_attach_view:56-67 resolves the part from attach_info, not equip_views.
    cfg = tw.rows['attach_info'].get(accessory, {})
    saddle_no = no ^ 16777215
    source = (tw.rows['ride_data'].get(no) or tw.rows['saddle_items'].get(saddle_no, {}))
    return (cfg.get('ride_accessory_part') == part and accessory in source.get('accessory_id', ())
            and cfg.get('seat_accessory_need', saddle_no) == saddle_no)


def pendant(tw, mount, data, args, now):
    no, op, part, *value = args
    require(type(no) is int and type(part) is int)
    active = mounts._valid(data, no, now)
    expires = data.get('has_saddles', {}).get(no ^ 16777215, 0)
    require(active or expires == -1 or expires > now, 'missing_pendant_owner')
    owned = dict(mount.get('mount_pendant', {}))
    pieces = dict(owned.get(no, {}))
    if _text(op) == 'remove' and not value:
        require(pieces.pop(part, None) is not None, 'missing_pendant')
    else:
        require(_text(op) == 'add' and len(value) == 1 and type(value[0]) is int
                and _pendant_slot(tw, no, part, value[0]), 'invalid_pendant')
        extra = tw.get('attach_info', value[0]).get('ride_accessory_need')
        require(not extra or mounts._valid(data, extra, now), 'locked_pendant')
        pieces[part] = value[0]
    if pieces:
        owned[no] = pieces
    else:
        owned.pop(no)
    return owned


def validate_mount(state, tw):
    """Called after the legacy ownership and riding-mode checks."""
    mount, data = state['mount'], state['mounts_data']
    row = tw.rows['ride_data'].get(data['dress_mount'], {})
    if mount['is_flying'] and (not mount['is_riding'] or not row.get('support_fly')):
        raise FieldError(('mount', 'is_flying'), 'invalid_flight')
    for no, slots in mount.get('mount_pendant', {}).items():
        if not all(_pendant_slot(tw, no, part, n) for part, n in slots.items()):
            raise FieldError(('mount', 'mount_pendant'), 'invalid_pendant')
    for no, stamp in data.get('action_states', {}).items():
        if not (stamp > 0 and (tw.rows['ride_data'].get(no, {}).get('dance_special')
                              or no == 88 and stamp in (1, 2, 3))):
            raise FieldError(('mounts_data', 'action_states'), 'invalid_action')
    serial = mount.get('multi_mount_serial', 0)
    seat = mount.get('multi_mount_pos_idx', -1)
    if (bool(serial) != bool(mount.get('multi_mount_id'))
            or (not serial and seat != -1)
            or (serial and not 0 <= seat < tw.rows['vehicle_data'].get(serial, {}).get('max_num', 0))):
        raise FieldError(('mount', 'multi_mount_serial'), 'invalid_vehicle')


def _event(event, **data):
    return 'equips_do_event', dict(event=event, errcode=0, data=data)


# equip_consts:52-60, ride_interact_service:57,323,553,642-688,969-1035.
# ride_interact_special_bear[1].no=88, pose=3 (HD/bin_table/index6#64).
_POSES = {'rpc_mount_start_dancing': 24, 'rpc_mount_end_dancing': 25,
          'rpc_mount_start_lie_down': 31, 'rpc_mount_end_lie_down': 32}


async def _mount(world, player, name, args):
    tw, now = world.tw, int(time.time())
    mount, data = mounts._snapshot(player)
    current = data['dress_mount']
    if name in _POSES:
        event = _POSES[name]
        no, *other = args
        require(type(no) is int)
        row = tw.rows['ride_data'].get(no, {})
        require((event in (24, 25) and row.get('dance_special'))
                or (event in (31, 32) and no == 88), 'invalid_mount_action')
        states = dict(data.get('action_states', {}))
        follow = other[0] if other else b''
        if event in (24, 31):
            require(not states and scene.mobile(player) and not scene.engaged(player)
                    and not mount['is_flying'], 'mount_busy')
            if follow:
                peer = scene.by_id(world, follow)
                require(scene.nearby(world, player, peer)
                        and no in root(peer, 'mounts_data').get('action_states', {}),
                        'invalid_mount_leader')
                states[no] = (1 if event == 31 else root(peer, 'mounts_data')['action_states'][no])
            else:
                require(no == current and mounts._valid(data, no, now), 'mount_not_equipped')
                states[no] = now
        else:
            require(no in states, 'not_performing')
            del states[no]
        await _patch(world, player, mounts_data={'action_states': states})
        _local(player)['follow'] = follow or b''
        await deliver(player, *_event(event, mount_no=no, follow_pid=follow or b''))
    elif name == 'rpc_mount_pendant_change':
        slots = pendant(tw, mount, data, args, now)
        await _patch(world, player, mount={'mount_pendant': slots})
    elif name in ('rpc_mount_equip_saddle', 'rpc_mount_unequip_saddle'):
        worn = saddle(tw, mount, data, *args, name == 'rpc_mount_equip_saddle', now)
        await _patch(world, player, mounts_data={'dressed_mount_saddles': worn})
        await deliver(player, 'rpc_mount_equip_saddle_back', 0,
                      dict(mount_no=args[0], saddle_no=args[1]))
    elif name == 'mount_speed_up':
        row = tw.rows['ride_data'].get(current, {})
        local = _local(player)
        start = time.monotonic()
        require(mount['is_riding'] and mounts._valid(data, current, now) and row.get('acc_cd')
                and scene.mobile(player) and start >= local.get('next_accel', 0),
                'acceleration_unavailable', 'rpc_mount_speed_up', mounts.ERR_STATE_FORBIDDEN, {})
        navigating = scene.local(world, player).navigating == current
        character = root(player, 'character')
        speed, _ = mounts.riding_speed(tw, mount, data, navigating, boost=True, character=character)
        await _patch(world, player, attr={'SPD_RIDE_FAST': speed})
        local.update(next_accel=start + row['acc_cd'], boost_mount=current,
                     speed_state=(current, True, character.get('talent')),
                     boost_until=start + row['max_acc_time'])
        await deliver(player, 'rpc_mount_speed_up', 0, {})
    else:
        # ride_fly_service:27-100. No talent is inferred from if_up_flying.
        fly = name == 'rpc_ride_fly_up'
        info = tw.get('scene_info', player.actor.body.spaceno)
        require(mount['is_riding'] and mount['is_flying'] != fly, 'not_riding')
        if fly:
            require(scene.mobile(player) and not scene.engaged(player)
                    and mounts._valid(data, current, now)
                    and tw.get('ride_data', current).get('support_fly')
                    and not info.get('fb_ride_flying') and not info.get('fb_riding')
                    and (not root(player, 'jump')['InWater']
                         or data['dress_mounts'].get(mounts.LAND) == current),
                    'flight_forbidden', 'rpc_notice_pop', 111285, [])
        await _patch(world, player, mount={'is_flying': fly})
        local = _local(player)
        if fly:
            local.update(flight_mount=current, takeoff_y=player.actor.body.position[1])
            # Airborne.check runs before Travel.check. Clear only the short
            # stale-height guard of a completed jump on an authorized takeoff.
            if player.travel:
                player.air._guard_until = 0.
        else:
            local.pop('flight_mount', None)


def swim_speed(tw, player, jump, speed):
    """SERVER_DRAFT_POLICY: rate only for settled deep-water movement.

    swim_config[1] walking/idle and swim_cost[school].water_crash_cost.
    No extrapolation of a school row when it is absent. The existing server
    JP clock clamps both endpoints and handles disconnects and map changes.
    """
    if not jump.get('InDeepWater') or root(player, 'mount').get('is_riding'):
        return speed
    cfg = tw.get('swim_config', 1)
    actual = player.actor.motion(time.monotonic())[-1]
    if actual is not None and actual > tw.get('move_speed', 1)['swim']:
        cost = tw.rows['swim_cost'].get(player.actor.body.school, {}).get('water_crash_cost')
        if cost:
            return -float(cost)
    return -float(cfg['swim_idle_cost'] if actual == 0 else cfg['swim_cost'])


def _animal(tw, number):
    # wild_animal_map is keyed by the collected stack template. Its npc_no
    # is a com_wild_animal key, NOT the battle_npc_no visible in the world.
    link = tw.rows['wild_animal_map'].get(number, {})
    row = tw.rows['com_wild_animal'].get(link.get('npc_no'), {})
    if (row and row.get('collect_stuff') == link.get('collect_stuff') == number
            and row.get('teach_mode') == 2 and row.get('battle_npc_no') in tw.rows['npcs']
            and tw.rows['stuff_items'].get(row.get('teacher_suc_stuff'), {}).get('horse_change')):
        return row


def train(state, tw, key, now):
    """avatar/tame_horse:15-33 and interact_ride_training:243-256,301-310."""
    number = _stack(state, key).get('No')
    horse = _animal(tw, number)
    queue = state.setdefault('tame_horse', {})
    require(horse and key not in queue, 'unknown_horse')
    # SERVER_DRAFT_POLICY: keep the raw stack until completion, since the UI
    # checks its existence. Feed is charged once. Use an isolated trial so a
    # shortage on the second ingredient cannot spend the first.
    trial = {bag: deepcopy(state[bag]) for bag in item_routing.GRANT_BAGS if bag in state}
    for material in horse['teacher_stuff']:
        require(item_routing.consume_material(trial, tw, material, 1), 'missing_horse_feed')
    state.update(trial)
    queue[key] = dict(No=horse['no'], status=1, deadline_ts=now + horse['teacher_time'])
    return b'trained'


def settle(state, tw, key, now):
    job = state['tame_horse'].get(key)
    require(job and job['status'] == 1 and job['deadline_ts'] <= now, 'horse_not_ready')
    number = _stack(state, key).get('No')
    horse = _animal(tw, number)
    require(horse and horse['no'] == job['No'], 'horse_no_longer_owned')
    # SERVER_DRAFT_POLICY: deliver the configured trained item directly instead
    # of guessing a mail body. Leave a full-bag job pending for another attempt.
    trial = {NORMAL_BAG: deepcopy(state[NORMAL_BAG])}
    _consume_one(trial, tw, key, number)
    item_routing.grant_stacks(trial, tw, [(horse['teacher_suc_stuff'], 1)], bind=1)
    state.update(trial)
    del state['tame_horse'][key]
    return b'horse_delivered'


def _grounds(tw):
    """wild_anim_fresh_config.location contains (space_no,x,y,z) candidates.

    SERVER_DRAFT_POLICY: no synchronized special_time_game clock. Allocate the
    minimum herd for each distinct animal in table order, once across the realm.
    Repeated time slots share locations. No overlapping or protected spawns.
    """
    def build():
        result, occupied, scheduled = {}, set(), set()
        for rule in tw.rows['wild_anim_fresh_config'].values():
            for no, minimum, maximum in zip(rule['horse'], rule['horse_min_num'],
                                            rule['horse_max_num'], strict=True):
                row = tw.get('com_wild_animal', no)
                if no in scheduled or not (0 < minimum <= maximum and rule['horse_time'] > 0
                                            and _animal(tw, row.get('collect_stuff')) == row):
                    continue
                scheduled.add(no)
                for serial, point in enumerate(rule['location'], 1):
                    area, *position = point
                    if (point in occupied or tw.rows['scene_info'].get(area, {}).get('space_type') != 0
                            or not _valid_y(tw, area, position[1]) or protected(tw, area, position)):
                        continue
                    result.setdefault(area, {})[serial] = row, tuple(position), rule['horse_time']
                    occupied.add(point)
                    minimum -= 1
                    if not minimum:
                        break
        return result
    return generation_index(tw, 'wild_animal_grounds', None, build)


def _pasture(world, area):
    if getattr(world, '_b3_wild', None) is None or world._b3_wild[0] is not world.tw:
        world._b3_wild = world.tw, {}, {}
    _, scenes, cooldowns = world._b3_wild
    animals = scenes.setdefault(area, {})
    for serial, (row, pos, _) in _grounds(world.tw).get(area, {}).items():
        if serial not in animals and cooldowns.get((area, serial), 0) <= time.monotonic():
            no = row['battle_npc_no']
            props = dict(No=no, serial_id=serial, base={'GraphParameters': {}})
            yaw = world.tw.get('scene_info', area).get('orientation', 0.)
            animals[serial] = seats._spawn(world, 'BattleNpc', no, serial, pos, yaw, NPC, props)
    return animals


def objects(world, viewer, area):
    """Only live, explicitly shared toys cross an owner boundary.

    Visibility probes must never create or invalidate another player's state.
    Changing scenes, leaving, expiry and picking up all revoke visibility.
    """
    now = time.monotonic()
    for owner in world.players.values():
        local = getattr(owner, 'b3_scene_runtime', None)
        if (not local or not local.get('objects') or owner.actor.body.spaceno != area
                or not scene.active(world, owner)
                or owner.space_id != viewer.space_id
                or local.get('scope') != (owner.view.epoch, area, owner.space_id)):
            continue
        for obj in local.get('objects', {}).values():
            if (not obj.held and now < obj.expires and (owner is viewer or obj.shared)):
                yield obj


def candidates(world, viewer, scene_id):
    if scene_id != viewer.actor.body.spaceno:
        return {}
    result = {}
    if 'wild_anim_fresh_config' in world.tw.rows and scene_id in _grounds(world.tw):
        result.update((a.guid, a) for a in _pasture(world, scene_id).values())
    result.update((obj.actor.guid, obj.actor) for obj in objects(world, viewer, scene_id))
    return result


def map_points(world, player, area, keys):
    """area_map:530-559 and world_map:523-583 share one component directory.

    Count a placed actor once, at its current pose. Local no_need_create
    anchors have no server entity. Explicit is_loaded=0 stays disabled.
    """
    if world.tw.rows['scene_info'].get(area, {}).get('space_type') != 0:
        return
    blocked = world.tw.rows['interact_buff_visible_map']
    live = {actor.placement: actor for actor in seats.candidates(world, area).values()
            if actor.entity.kind == 'InteractComEntity'}
    for serial, point in world.tw.rows.get(f'spaces.s{area}.interactPointStuff', {}).items():
        no = point.get('No')
        key = f"{no}_{point.get('state')}"
        if (key in blocked or key not in world.tw.rows['components'] or not point.get('position')
                or not point.get('is_loaded', 1) or not (key in keys or no in keys)):
            continue
        actor = live.get(serial)
        yield key, no, actor.body.position if actor else point['position']
    if area == player.actor.body.spaceno:
        for obj in objects(world, player, area):
            if obj.key not in blocked and (obj.key in keys or obj.actor.template in keys):
                yield obj.key, obj.actor.template, obj.actor.body.position


def _query_horses(world, player, name, value):
    # world_map:473-493 and area_map:421-439 read nested data.data.
    data = {}
    all_areas = name == 'interactcom_ride_get_all'
    if all_areas:
        _flag(value)
    else:
        require(type(value) is int and value in world.tw.rows['scene_info'])
    grounds = _grounds(world.tw)
    for area in grounds if all_areas else (value,):
        space = getattr(world.visits, 'instances', {}).get(area)
        if not space or area not in grounds:
            continue
        for serial, actor in _pasture(world, area).items():
            horse = grounds[area][serial][0]['no']
            if all_areas:
                counts = data.setdefault(area, {})
                counts[horse] = counts.get(horse, 0) + 1
            else:
                data.setdefault(str(horse), []).append([space, list(actor.body.position)])
    return 'rpc_' + name + '_back', 0, dict(data=data)


def _horse(world, player, wire):
    area = player.actor.body.spaceno
    actor = _visible(player, wire)
    if (not actor or not scene.idle(player) or area not in _grounds(world.tw)
            or _pasture(world, area).get(actor.placement) is not actor):
        return None
    row, _, respawn = _grounds(world.tw)[area][actor.placement]
    if (close_to(actor.body.position, player.actor.body.position, row['interact_distance'])
            and not protected(world.tw, area, player.actor.body.position)):
        return actor, row, respawn


_CLEAR_HORSE = dict(is_real_catch_wild_anim=0, catch_process=-1, ride_ic_id=b'', ride_ic_npc_id=0)


async def _capture(world, player, name, args):
    local = _local(player)
    now = time.monotonic()
    if name.startswith('interactcom_ride_get_'):
        return await deliver(player, *_query_horses(world, player, name, *args))
    if name == 'tame_horse_tame':
        key = _text(args[0])
        try:
            stamp = int(time.time())
            await _transaction(world, player, lambda s: train(s, world.tw, key, stamp))
        except Refused as exc:
            code = 108725 if exc.reason == 'missing_horse_feed' else 108724
            return await deliver(player, 'rpc_tame_horse_tame_back', code, '')
        return await deliver(player, 'rpc_tame_horse_tame_back', 0, key)
    if name == 'rpc_interactcom_get_down':
        pos, yaw, kind, create = args
        require(type(kind) is int and _number(yaw) and 'catch' in local
                and close_to(pos, player.actor.body.position, local['catch']['distance']), 'invalid_wild_dismount',
                'rpc_interactcom_get_down_back', 108161)
        _flag(create)  # never create a second NPC on a client hint
        local.pop('catch')
        await _patch(world, player, interactcom=_CLEAR_HORSE)
        return await deliver(player, 'rpc_interactcom_get_down_back', 0)
    if name in ('rpc_interactcom_ride_on', 'rpc_interactcom_try_catch'):
        wire = args[0]
        animal = _horse(world, player, wire)
        catch = name.endswith('try_catch')
        error = (('rpc_interactcom_try_catch_back', 108888, b'', '') if catch
                 else ('rpc_interactcom_ride_on_back', 108161, {}))
        require(animal and 'catch' not in local, 'not_a_visible_wild_horse', *error)
        _, row, _ = animal
        for other in world.players.values():
            current = _local(other).get('catch')
            require(not current or current['wire'] != wire or current['deadline'] < now,
                    'horse_reserved', *error)
        jump = root(player, 'jump')
        jp = qinggong.current_jp(jump, root(player, 'attr')['QINGGONG_VALUE'], time.time())
        # state_training2:45-54,80-91 uses JP as a time budget, with one
        # timer between successive answers. Never accept a client-supplied score.
        budget = jp * row['qili_rate']
        require(budget >= (row['take_times_right'] - 1) * row['question_refresh_times'],
                'no_stamina', *error)
        await _patch(world, player, interactcom=dict(is_real_catch_wild_anim=1, catch_process=0,
                     ride_ic_id=wire, ride_ic_npc_id=row['no']))
        local['catch'] = dict(wire=wire, count=0, next=now, deadline=now + budget,
                              distance=row['interact_distance'])
        if catch:
            return await deliver(player, 'rpc_interactcom_try_catch_back', 0, wire,
                                 root(player, 'base')['nickname'])
        return await deliver(player, 'rpc_interactcom_ride_on_back', 0, {'data': {'horse_id': wire}})
    current = local.get('catch')
    animal = current and _horse(world, player, current['wire'])
    require(animal and now <= current['deadline'], 'no_live_capture',
            'rpc_interactcom_tame_back', 108723)
    actor, row, respawn = animal
    if name == 'rpc_interactcom_try_tame':
        # interact_ride2:126-129 sends randint(1, 2), not a score. SERVER_DRAFT_POLICY:
        # require paced selections in range, no client-controlled outcome.
        require(type(args[0]) is int and args[0] in (1, 2) and now >= current['next']
                and current['count'] < row['take_times_right'], 'invalid_tame_choice',
                'rpc_interactcom_try_tame_back', 108722, current['count'])
        current['count'] += 1
        current['next'] = now + row['question_refresh_times']
        await deliver(player, 'rpc_interactcom_try_tame_back', 0, current['count'])
        if current['count'] < row['take_times_right']:
            return await _patch(world, player, interactcom={'catch_process': current['count']})
    require(current['count'] == row['take_times_right'], 'premature_catch',
            'rpc_interactcom_tame_back', 108723)

    def reward(state):
        item_routing.grant_stacks(state, world.tw, [(row['collect_stuff'], 1)], bind=1)
        state.setdefault('interactcom', {}).update(_CLEAR_HORSE)
        return b'captured'

    await _transaction(world, player, reward)
    del local['catch']
    _, actors, deadlines = world._b3_wild
    area = player.actor.body.spaceno
    actors[area].pop(actor.placement, None)
    deadlines[area, actor.placement] = now + respawn
    await deliver(player, 'rpc_interactcom_tame_back', 0)


def landing(tw, origin, pos, number):
    """imp_tele:69-79 accepts a teleport ID, never client xyz or a space ID.

    Both existing point links lead to a different space. SERVER_DRAFT_POLICY:
    only realign a player already inside the same registered arrival pad. Do
    not reinterpret a connected_spaces route as an authorization to travel.
    """
    points = tw.rows['scene_teleport_list'].get(origin, {}).get('teleport_no_list', ())
    require(type(number) is int and number in points and origin in tw.rows['connected_spaces'],
            'unregistered_teleport')
    dest = tw.get('teleport_info', number)
    xyz = dest['teleport_position']
    require(dest['space_no'] == origin and dest['teleport_no'] == number
            and tw.get('scene_info_all', origin)['space_type'] == 0
            and _valid_y(tw, origin, xyz[1])
            and abs(xyz[1] - pos[1]) <= dest['teleport_height']
            and math.hypot(xyz[0] - pos[0], xyz[2] - pos[2]) <= dest['teleport_radius']
            and p11_spar.locate(tw, origin, pos) == p11_spar.locate(tw, origin, xyz),
            'unsafe_teleport')
    return tuple(xyz), float(dest['orientation'])


async def _travel(world, player, name, args):
    body = player.actor.body
    no = body.spaceno
    local = _local(player)
    tw = world.tw
    if name.startswith('navigate_get_pos'):
        wire, callback = args
        require(type(callback) is int and callback > 0, 'invalid_callback')
        actor = _visible(player, wire)
        result = {}
        if actor and (target := scene.by_id(world, wire)) and actor is target.actor and (
                target.space_id == player.space_id and target.actor.body.spaceno == no):
            result['pos'] = list(target.actor.body.position)
            if name.endswith('speed'):
                result['speed'] = float(target.actor.motion(time.monotonic())[-1] or 0)
        # state_follow:319-330 and assassination_bee:180-185 use absence of pos as failure.
        return await deliver(player, 'rpc_helper_from_server', callback, result)
    if name == 'navigate_reset_pos_cd':
        # util:1951. Only forget a navigation target, never a relocation lockout.
        scene.local(world, player).navigating = 0
        return
    if name.startswith('rpc_apply_enter_'):
        # imp_space:207-227. This local world has no alternate line. A private
        # instance ID or a reachable entry in connected_spaces is not a ticket.
        dest, key = (no, args[0]) if len(args) == 1 else args
        require(type(dest) is int and type(key) is bytes and key
                and dest == no and key == world.visits.instances.get(no)
                and tw.get('scene_info', no).get('space_type') == 0
                and no in tw.rows['connected_spaces'], 'invalid_line',
                'rpc_enter_space_back', mounts.ERR_SPACE_FORBIDDEN, no, {})
        return await deliver(player, 'on_syn_space_sep_info', {key: {}})
    require(scene.idle(player) and player.travel and not player.story_movie
            and not root(player, 'interactcom').get('pick_up_id')
            and not root(player, 'mount').get('multi_mount_id') and 'catch' not in local,
            'cannot_teleport')
    if name == 'teleport_in_same_space':
        point, yaw = landing(tw, no, body.position, args[0])
        require(not visits.occupied(world, player), 'busy')
        now = time.monotonic()
        require(now >= local.get('next_teleport', 0), 'teleport_in_progress')
        await world.transform_locked(player, point, yaw, source='teleport_in_same_space')
        local['next_teleport'] = now + tw.get('same_space_trans_config', 1)['same_space_transport_to_time']
        return
    if name == 'subspace_back_parent_space':
        # npc_func.py:980–982 sends no destination. Only the room owner can
        # use the NPC placed by their own child scene's WAIT_KILL successor.
        inst = world.dungeons.instance_for_player(player)
        flow = inst and inst.flow
        require(flow and flow.room_scene(eid(player)) == no and not inst.wipe_in_progress
                and eid(player) in world.dungeons._sync_roster(inst), 'not_in_subspace')
        room = flow.room_for(eid(player))
        require(any(dungeon_interactions.at_npc(world, player, row, 201)
                    for row in flow.room_exits.get(room, ())),
                'unfinished_or_distant_subspace')
        npc = flow.room_chooser()
        require(npc and npc.get('position') and flow.scene not in player.session.missing_maps,
                'missing_parent_anchor')
        # SERVER_DRAFT_POLICY: the client supplies no return coordinates.
        # Restore the authored selector anchor in this exact parent difficulty,
        # not scene_info[child].main_scene (common to multiple difficulties).
        await world.visits.dungeon_transfer(player, flow.scene, inst.space_id, npc['position'],
                                           float(npc['orientation']), 'subspace_back_parent_space')
        dungeon_interactions.leave(flow, eid(player))
        flow.room_returned.add(room)
        await flow.send_snapshot_locked(world, inst, player)
        return
    # world_area_manager:77,93 and imp_moving_airwall:151. Ground and target
    # hints must never move a character within valid bounds, or another actor.
    bounds = tw.rows['space_overstep'].get(no, {})
    y = body.position[1]
    require(bounds.get('area_restrict_flag') and not _valid_y(tw, no, y), 'player_in_bounds')
    if name == 'overstep_check_y':
        require(y < bounds.get('valid_Y_axis_bound', -math.inf))
    elif name == 'overstep_check_y_highest':
        require(y > bounds.get('valid_Y_highest_bound', math.inf)
                and close_to(args[0], body.position, math.inf))
    else:
        require(args[0] == {'target_id': eid(player)}, 'foreign_target')
    await p10_scene_actions._unstuck(world, player, scene.local(world, player), time.monotonic())


def charge_hook(hook, tw, battle, now):
    # property_define/avatar/hook.py:25-79. Separate battle and outdoor
    # counters share the high and low bytes of point, respectively.
    cfg = tw.get('hook_enhance', hook['_level'])
    prefix = 'battle' if battle else 'outbattle'
    stamp = 'start_ts_in_battle' if battle else 'start_ts'
    shift = 8 if battle else 0
    cd, limit = cfg[prefix + '_cd'], cfg[prefix + '_num']
    elapsed = max(0, int((now - hook[stamp]) / cd))
    points = ((hook['point'] >> shift) & 255) + elapsed
    require(points > 0, 'hook_recharging', 'hook_do_event', 1, 104748, {})
    hook[stamp] = now if points >= limit else hook[stamp] + int(elapsed * cd)
    hook['point'] = (hook['point'] & ~(255 << shift)) | ((min(limit, points) - 1) << shift)
    return cfg[prefix + '_cost']


async def _air(world, player, name, args):
    # hook_consts:4-12, jump_consts:303-316, hook_service:159-201.
    tw, now = world.tw, int(time.time())
    no = player.actor.body.spaceno
    local = _local(player)
    cfg = tw.get('hook_param', 1)
    hook = root(player, 'hook')
    if name == 'rpc_hook_enhance':
        # skill_move_upgrade_hook:136-151 uses next row's level_stuff as No.
        row = tw.rows['hook_enhance'].get(hook['_level'] + 1)
        require(row and row['id'] <= cfg['max_level'] and scene.idle(player), 'invalid_hook_level',
                'hook_do_event', 2, 104749, {})

        def enhance(state):
            require(item_routing.consume_material(state, tw, row['level_stuff'], row['stuff_no']),
                    'insufficient_hook_materials', 'hook_do_event', 2, 104749, {})
            state['hook']['_level'] = row['id']
            return b'hook_upgrade'

        await _transaction(world, player, enhance)
        return await deliver(player, 'hook_do_event', 2, 0, {})
    if name == 'rpc_glide_state_change':
        # state_gliding:234,284 reports a serial, not coordinates or flight credit.
        serial = args[0]
        require(type(serial) is int and serial >= 0 and player.air.active
                and player.air.jump_state == qinggong.GLIDE, 'not_gliding')
        require(serial > local.get('glide_serial', -1), 'stale_glide')
        local['glide_serial'] = serial
        return
    jump = root(player, 'jump')
    if name == 'rpc_fyzb_set_direction':
        direction = args[0]
        require(_number(direction) and jump.get('fyzb_state') and 0 <= direction < 20,
                'invalid_wall_direction')
        return await _patch(world, player, jump={'fyzb_direction': float(direction)})
    if name == 'rpc_hook_begin_fly':
        deadline = local.pop('throw_until', 0)
        require(deadline >= time.monotonic() and not mounts.blocked(player), 'unpaid_throw')
        local['hook_air'] = deadline
        return
    battle = player.combat.in_battle
    cap = root(player, 'attr')['QINGGONG_VALUE']
    if name == 'rpc_hook_begin_throw':
        require(tw.get('scene_info', no).get('space_type') in cfg['allow_use']
                and no not in cfg['forbid_space_no'] and not mounts.blocked(player)
                and not scene.engaged(player) and not root(player, 'mount').get('is_riding'),
                'hook_forbidden', 'hook_do_event', 1, 104746, {})
        cost = charge_hook(hook, tw, battle, now)
    else:
        code = args[0]
        require(type(code) is int and code in (0, 1, 2, 17, 18, 20, 33, 34, 36, 40, 41))
        if not code:
            local.pop('hook_air', None)
            return await _patch(world, player, jump={'fyzb_state': 0, 'fyzb_direction': 0.0})
        cfg = tw.get('fyzb_param', 1)
        require(no not in cfg['forbid_space_no'] and not mounts.blocked(player)
                and tw.get('scene_info', no)['space_type'] in cfg['allow_use']
                and (local.get('hook_air', 0) >= time.monotonic()
                     if code in (17, 18, 20) else player.air.active),
                'unauthorized_wall_state', 'rpc_client_fyzb_fall')
        jump['fyzb_state'] = code
        cost = cfg['cost_fight' if battle else 'cost']
    stamp = time.time()
    remain = qinggong.current_jp(jump, cap, stamp) - cost
    require(remain >= 0, 'insufficient_stamina', 'hook_do_event', 1, 104747, {})
    jump.update(JP=float(remain), JP_resume_ts=stamp)
    await _patch(world, player, jump=jump, hook=hook)
    if name == 'rpc_hook_begin_throw':
        local['throw_until'] = time.monotonic() + cfg['show_tick'] + qinggong.FLIGHT_TIMEOUT
        await deliver(player, 'hook_do_event', 1, 0, {})


async def _boat(world, player, name, args):
    # interact_com_boat:168 and interact_com_service:1119,1366. Reuse P10
    # rentals/reservations, seats, proximity, paid pass and movement limits.
    info, slot = seats._aboard(player)
    if name == 'rpc_player_board_boat':
        for actor in seats._visible(world, player):
            if actor.template in world.tw.rows['boats']:
                cfg = seats._component(world, actor)
                if close_to(actor.body.position, player.actor.body.position,
                            cfg.get('interact_distance', 0)):
                    return await seats._try(world, player, actor.entity.wire_id, 0)
        seats._fail(1, 122028)
    require(info and slot == 0 and len(info) == 2 and scene.mobile(player), 'not_driver')
    wire = info[1]
    actor, cfg = seats._ship(world, player, wire, 1)
    require(root(player, 'interactcom').get('boat_use_ts', {}).get(actor.template, 0) > time.time(),
            'boat_pass_expired')
    if name == 'boat_pos_shift':
        key, point, yaw = args
        speed = cfg.get('punt_speed') or cfg.get('initial_speed') or (
            world.tw.get('move_speed', 1)['boat_speed_normal'])
        require(key == wire and _number(yaw)
                and close_to(point, player.actor.body.position, speed),
                'foreign_or_unaccepted_boat_position')
        actor.body = Stationary(tuple(player.actor.body.position), float(player.actor.body.yaw))
        return
    # Do not infer race eligibility from a matching boat_road serial.
    accelerate = name.endswith('accelerate')
    if accelerate:
        duration, interval = cfg.get('paddle_accelerate_time'), cfg.get('acc_bar_period')
    else:
        duration, interval = cfg.get('accelerate_speed_time', (None, None))
    require(duration and interval, 'boat_action_unavailable')
    now = int(time.time())
    local = _local(player)
    require(local.get('boat_cd', 0) <= now, 'boat_in_cd')
    changes = ({'boat_full_speed_end_time': now + int(duration)}
               if accelerate else {'boat_crash_time': now})
    await _patch(world, player, interactcom=changes)
    local['boat_cd'] = now + interval


@dataclass
class Object:
    actor: object
    key: str
    expires: float
    paid: int | None = None
    shared: bool = False
    held: bool = False
    label: str = ''
    changes: int = 0


def _object(world, player, wire):
    objects = _local(player).get('objects', {})
    obj = objects.get(wire) if type(wire) is bytes else None
    require(obj and obj.expires > time.monotonic(), 'unowned_object')
    row = world.tw.get('components', obj.key)
    require(obj.held or (obj.actor is _visible(player, wire)
            and close_to(player.actor.body.position, obj.actor.body.position,
                         row.get('interact_distance', 0))), 'object_out_of_reach')
    return obj, row


def _placement_row(tw, key):
    # TW 63.1.1.79 components[21218_1,21516_1] -> model.take_graph.
    # resources.list lacks Char/graph/toy_shoujuan_{f,m,g,b}.graph and
    # Char/graph/interact/xiqiuxing.graph even though the base meshes exist.
    row = tw.rows['components'].get(key, {})
    require(row.get('model') not in (121657, 121824), 'missing_toy_graph')
    return row


def _place(world, player, key, point, yaw, now, paid=None):
    body = player.actor.body
    row = _placement_row(world.tw, key)
    require(scene.idle(player) and world.tw.get('scene_info', body.spaceno)['space_type'] == 0
            and not protected(world.tw, body.spaceno, body.position)
            and close_to(point, body.position, row.get('interact_distance', 0))
            and _number(yaw) and abs(yaw) <= math.tau
            and _valid_y(world.tw, body.spaceno, point[1])
            and not protected(world.tw, body.spaceno, point)
            and row.get('life_time', 0) > 0 and not row.get('fb_close')
            and not row.get('check_access_right') and not row.get('guild_belong'),
            'invalid_object_placement')
    if player.travel:
        player.travel.limits.destination(point, yaw)
    # No map placement serial is claimed for a temporary prop.
    actor = seats._spawn(world, 'InteractComEntity', row['stuff_id'], 0, point, yaw,
                         INTERACT_ENTITY, dict(No=key, com_serial_id=0))
    return Object(actor, key, now + row['life_time'], paid)


async def _create(world, player, name, args):
    # stuff_func:1163-1184 distinguishes toyID + point from ID + point.
    # stuff_service:1160 sends rpc_use_toy_stuff first, without a point.
    # anim_cue_handler:2412-2422 sends owner ID + component + optional point.
    body = player.actor.body
    local = _local(player)
    now = time.monotonic()
    active = local.setdefault('objects', {})
    if name != 'rpc_interactcom_creat_by_cue':
        key = _text(args[0])
        collected = name != 'rpc_interactcom_use_stuff'
        if collected:
            stack = toy_collect.placement(world.tw, root(player, toy_collect.TOYS),
                                          root(player, toy_collect.STORY), key)
        else:
            stack = root(player, NORMAL_BAG).get(key)
        require(type(stack) is dict and stack.get('No'), 'unknown_stack')
        no = stack['No']
        item = world.tw.get('stuff_items', no)
        source = world.tw.rows['stuff_button_config'].get(item.get('click_button_config'), {})
        pair = item.get('interact_stuff_no', ())
        require(source.get('button1_function') == 59 and len(pair) == 2 and item.get('type') == 9
                and not item.get('home_component_id') and not item.get('random_interact_stuff_no'),
                'unsupported_placement')
        component = '%s_%s' % pair
        if name == 'rpc_use_toy_stuff':
            # The subsequent point-bearing call rechecks the instance and CD.
            _placement_row(world.tw, component)
            return
        require(not active, 'already_placed')
        # SERVER_DRAFT_POLICY: do not charge reusable timed toys. Each consumed
        # stack can fund at most one matching put_back_stuff_id. A temporary
        # actor can never be recycled into another, more valuable template.
        reusable = bool(item.get('if_deduct') and item.get('CD'))
        tag = item.get('CD_share') or no
        timers = local.setdefault('object_cd', {})
        require(now >= timers.get(tag, 0), 'object_in_cd')
        obj = _place(world, player, component, args[1], body.yaw, now, None if reusable else no)
        # components.is_toy marks world toys. Private cues, paid props and
        # components without that flag never enter another player's candidates.
        obj.shared = bool(reusable and world.tw.get('components', component).get('is_toy'))
        if not reusable:
            def pay(state):
                _consume_one(state, world.tw, key, no)
                return b'object_placed'
            await _transaction(world, player, pay)
        timers[tag] = now + item.get('CD', 0)
    else:
        require(not active, 'already_placed')
        owner, component, *target = args
        action = scene.local(world, player).emotion
        require(owner == eid(player) and action and action[2] > now and type(component) is int,
                'unverified_cue')
        sources = world.tw.get('action_infos', action[0]).get('create_interact_stuff', ())
        require(component in sources and local.get('used_cue') != action, 'unauthorized_cue')
        obj = _place(world, player, f'{component}_1', target[0] if target else body.position,
                     body.yaw, now)
        local['used_cue'] = action
    active[obj.actor.entity.wire_id] = obj
    await world.flush_owner(player)


def _transitions(tw, key):
    record = tw.rows['com_change'].get(key, {})
    targets = record.get('change_state_id', ())
    for way, target in zip(record.get('change_way_1', ()), targets):
        for code in way if type(way) is tuple else (way,):
            if type(code) is int and code in tw.rows['com_initiative']:
                yield code, target


async def _change_object(world, player, name, args):
    local = _local(player)
    wire = args[0]
    obj, row = _object(world, player, wire)
    require(not obj.held, 'already_held')
    if name in ('destroy_interactcom_entity', 'direct_destroy_interactcom_entity'):
        del local['objects'][wire]
        return await world.flush_owner(player)
    if name == 'rpc_interactcom_pick_up':
        require(row.get('take_away') and not root(player, 'interactcom').get('pick_up_id')
                and scene.idle(player), 'cannot_pick_up', 'rpc_interactcom_pick_up_back', 108148)
        await _patch(world, player, interactcom=dict(pick_up_id=wire, pick_up_no=obj.key))
        obj.held = True
        return await deliver(player, 'rpc_interactcom_pick_up_back', 0)
    if name in ('sync_other_entity_position', 'rpc_interactom_set_position'):
        # imp_ai:110-115. Client transforms never affect monsters or peers.
        _, point, yaw = args
        require(row.get('if_move') and close_to(point, player.actor.body.position,
                row.get('interact_distance', 0)) and _number(yaw), 'unowned_transform')
        obj.actor.body = Stationary(tuple(player.actor.body.position), player.actor.body.yaw)
        return
    if name == 'rpc_ic_abandon_change_ent':
        require(local.get('way', (None,))[0] == wire, 'stale_action')
        local.pop('way')
        return await _patch(world, player, interactcom={'interact_way_id': 0})
    if name == 'rpc_interactcom_hit':
        # HP/point changes are meaningful only on explicit passive objects.
        cfg = world.tw.rows['com_passive'].get(row['stuff_id'])
        require(cfg and row.get('durability', 0) > obj.changes, 'object_cannot_be_hit',
                'rpc_interactcom_hit_back', 108150, wire)
        obj.changes += 1
        if obj.changes == row['durability']:
            del local['objects'][wire]
        return await deliver(player, 'rpc_interactcom_hit_back', 0, wire)
    if name == 'rpc_interactcom_change_state':
        _, target, extra = args
        require(type(extra) is dict and type(target) is int and not extra.get('stuff_no')
                and not extra.get('stuff_id'), 'uncosted_state_change')
        way = extra.get('way_id')
    else:
        way = args[1]
        target = None
    require(type(way) is int and way in dict(_transitions(world.tw, obj.key)),
            'invalid_interaction_method')
    method = world.tw.get('com_initiative', way)
    require(not any(method.get(key) for key in ('power_consume', 'real_stuff_id', 'interact_condition',
            'stuff_num', 'add_buff_list', 'finish_create_npc_no')), 'requires_external_authority')
    if name == 'rpc_interactcom_change_state':
        require((way, target) in set(_transitions(world.tw, obj.key)), 'invalid_transition')
        key = f"{row['stuff_id']}_{target}"
        updated = _place(world, player, key, obj.actor.body.position, obj.actor.body.yaw,
                         time.monotonic(), obj.paid)
        updated.shared = obj.shared and bool(world.tw.get('components', key).get('is_toy'))
        updated.expires = min(updated.expires, obj.expires)
        del local['objects'][wire]
        local['objects'][updated.actor.entity.wire_id] = updated
        return await deliver(player, 'rpc_interactcom_change_state_back', 0)
    if name == 'rpc_interactcom_rename':
        title = _text(args[2])
        require(title.isprintable() and 0 < len(title) <= row.get('max_str', 0)
                and not any(v.get('name') == title for v in world.tw.rows['name_block'].values()),
                'invalid_object_name')
        obj.label = title
        return await deliver(player, 'rpc_interactcom_rename_back', 0, dict(eid=wire, name=title))
    if name == 'rpc_interactcom_tayin':
        require(row.get('mapping_idx'), 'no_imprint')
        return await deliver(player, 'rpc_interactcom_tayin_back', 0,
                             dict(eid=wire, way_id=way, mapping_idx=row['mapping_idx']))
    require(name == 'rpc_interact_bridge', 'unhandled_interaction')
    local['way'] = (wire, way)
    await _patch(world, player, interactcom={'interact_way_id': way})


async def _held(world, player, name, args):
    local = _local(player)
    wire = root(player, 'interactcom').get('pick_up_id')
    obj, row = _object(world, player, wire)
    require(obj.held, 'not_carrying')
    clear = dict(pick_up_no='', pick_up_id=b'')
    if name == 'rpc_interactcom_pick_up_to_stuff':
        require(obj.paid and row.get('put_back_stuff_id') == obj.paid, 'no_matching_refund',
                'rpc_interactcom_pick_up_to_stuff', 108154)

        def refund(state):
            item_routing.grant_stacks(state, world.tw, [(obj.paid, 1)], bind=1)
            state.setdefault('interactcom', {}).update(clear)
            return b'returned'

        await _transaction(world, player, refund)
        del local['objects'][wire]
        return await deliver(player, 'rpc_interactcom_pick_up_to_stuff', 0)
    if name == 'rpc_ic_abandon_change_pick_up':
        await _patch(world, player, interactcom=clear)
        del local['objects'][wire]
        return
    pos, yaw, *target, force, drop = args
    require(not _flag(force) and not _flag(drop), 'forced_drop')
    if target:
        container = _visible(player, target[0])
        require(container and container.entity.kind == 'InteractComEntity', 'unknown_container')
        index = seats._component(world, container)
        require(isinstance(index.get('contain'), tuple) and row['stuff_id'] in index['contain']
                and close_to(container.body.position, pos, index.get('interact_distance', 0)),
                'unmatched_container')
    replacement = _place(world, player, obj.key, pos, yaw, time.monotonic(), obj.paid)
    replacement.shared = obj.shared
    replacement.expires = min(replacement.expires, obj.expires)
    await _patch(world, player, interactcom=clear)
    del local['objects'][wire]
    if not target:
        local['objects'][replacement.actor.entity.wire_id] = replacement
    await deliver(player, name + '_back', 0)


async def _props(world, player, name, args):
    if name in ('rpc_interactcom_use_stuff', 'rpc_interactcom_creat_by_cue',
                'rpc_interactcom_use_toy_stuff', 'rpc_use_toy_stuff'):
        return await _create(world, player, name, args)
    if name in ('rpc_ic_abandon_change_pick_up', 'rpc_interactcom_pick_up_to_stuff',
                'rpc_interactcom_put_down', 'rpc_interactcom_put_in'):
        return await _held(world, player, name, args)
    if name == 'sync_other_entity_position':
        packet = args[0]
        require(type(packet) is dict and set(packet) == {'entity_id', 'pos', 'yaw'})
        args = packet['entity_id'], packet['pos'], packet['yaw']
    if name == 'rpc_interactcom_get_spaceno_multi':
        # world_map:460,523-583 expects component -> scene -> count.
        # area_map_lifeskill_search.LifeSkillSearch:61,74,77.
        require(type(args[0]) is list and 0 < len(args[0]) <= 3)
        keys = {_text(k) for k in args[0]}
        require(len(keys) == len(args[0]) and all(k in world.tw.rows['components'] for k in keys))
        counts = {}
        for no in world.visits.instances:
            for key, _, _ in map_points(world, player, no, keys):
                record = counts.setdefault(key, {})
                record[no] = record.get(no, 0) + 1
        return await deliver(player, name + '_back', 0, {'data': counts})
    if name == 'rpc_change_interactcom_stat':
        info = root(player, 'interactcom')
        require(type(args[0]) is int and info.get('chair_info'), 'no_seat')
        wire = next(iter(info['chair_info']))
        return await seats.change_pose(world, player, wire, info, args[0])
    if name == 'rpc_interactcom_add_interact_finish_buff':
        # A notification cannot grant a buff. Only acknowledge an effect that
        # was already applied by the authoritative interaction path.
        local = _local(player)
        wire, way = local.get('way', (None, None))
        require(type(args[0]) is int and way == args[0], 'unverified_way')
        _object(world, player, wire)
        effect = world.tw.get('com_initiative', way).get('interact_end_buff')
        require(type(effect) is int and effect in player.combat.effects, 'unconfirmed_effect')
        local.pop('way')
        return await _patch(world, player, interactcom={'interact_way_id': 0})
    return await _change_object(world, player, name, args)


# NPC action service:38-55,176-202, attach_action_player:210.
# HD/bin_table/index186#118 npc_action_infos: near_distance=3, duration_limit
# and animation nodes below. imp_action_state:15 -> team_confirm:3355
# expects an action_infos key, errcode=0 and data.{id,nickname}. Its on_ok
# and on_cancel call couple_action_service:331,344 with (id, action_id).
# SERVER_DRAFT_POLICY: bridge the two namespaces only by matching archived
# action_ui_icon/icon_name (4,5,6,8) or the unique drink start_node (7).
# Never send npc_action_infos keys to the couple invitation UI.
_INVITES = {4: 40, 5: 228, 6: 229, 7: 71, 8: 230}
_NODES = {
    4: (60, ('start_hold', 'hold_idle', 'hold_walk', 'hold_end')),
    5: (60, ('start_hold_hand', 'hold_hand_idle', 'noop')),
    6: (60, ('start_follow', 'follow_idle', 'follow_run', 'noop')),
    7: (6, ('drink', 'noop')),
    8: (60, ('start_hug', 'hug_idle', 'noop')),
}
_END_ACTION = dict(follower_id=b'', follower_body_type=0, action_id=0, node_name='')


async def _action(world, player, name, args):
    action = root(player, 'attach_action')
    local = _local(player)
    if name in ('rpc_attach_action_start', 'action_state_invite_player_to_action',
                'action_state_reply_agree', 'action_state_reply_disagree'):
        wire, requested = args
        require(type(requested) is int, 'invalid_action')
        peer = scene.by_id(world, wire)
        replying = name.startswith('action_state_reply_')
        if name == 'rpc_attach_action_start':
            number = requested
        else:
            number = next((n for n, action_id in _INVITES.items() if action_id == requested), None)
        require(number in _NODES and peer, 'unavailable_action_partner')
        action_id = _INVITES[number]
        row = world.tw.get('action_infos', action_id)
        if replying:
            sender, values = scene.proposed(world, player, 'attach', wire)
            require(sender is peer and values == (number,), 'unsolicited_action')
            if name == 'action_state_reply_disagree':
                scene.local(world, player).offers.pop('attach')
                return
        elif name == 'action_state_invite_player_to_action' and row.get('unlock_stuff'):
            emotion = root(player, 'emotion')
            require(action_id in emotion.get('unlock_emotions', {})
                    or action_id in emotion.get('temp_emotions', ()), 'locked_action')
        require(row.get('if_couple') and row.get('couple_accept')
                and scene.nearby(world, player, peer, row['near_distance'])
                and all(scene.idle(p) and not root(p, 'jump').get('InDeepWater')
                        and not root(p, 'interactcom').get('pick_up_id')
                        and not root(p, 'attach_action').get('action_id') for p in (player, peer)),
                'unavailable_action_partner')
        duration, nodes = _NODES[number]
        if not replying:
            previous, _ = scene.proposed(world, peer, 'attach')
            require(not previous, 'pending_invitation')
            await deliver(peer, 'rpc_show_action_state_request', action_id, dict(
                errcode=0, data=dict(id=eid(player), nickname=root(player, 'base')['nickname'])))
            scene.offer(world, peer, 'attach', player, 10, number)
            return

        def fields(target):
            return dict(attach_action=dict(follower_id=eid(target), action_id=number,
                        follower_body_type=target.actor.body.body_type, node_name=nodes[0]))

        receipts = await scene.commit(world, [(peer, fields(player)), (player, fields(peer))])
        for member in (peer, player):
            scene.local(world, member).offers.pop('attach', None)
            _local(member)['attach_until'] = time.monotonic() + duration
        return await scene.finish(world, receipts, player, peer)
    if name == 'attach_action_set_node':
        number, node = action.get('action_id'), _text(args[0])
        require(number in _NODES and node in _NODES[number][1]
                and scene.nearby(world, player, scene.by_id(world, action['follower_id']), 3),
                'unknown_action_node')
        return await _patch(world, player, attach_action={'node_name': node})
    if name == 'action_state_end_action':
        scene.cancel_action(world, player)
    if action.get('action_id'):
        peer = scene.by_id(world, action['follower_id'])
        writes = [(player, {'attach_action': _END_ACTION})]
        if peer and root(peer, 'attach_action').get('follower_id') == eid(player):
            writes.append((peer, {'attach_action': _END_ACTION}))
        receipts = await scene.commit(world, writes)
        local.pop('attach_until', None)
        await scene.finish(world, receipts, *(p for p, _ in writes))
    if name == 'action_state_end_action':
        await deliver(player, 'rpc_action_state_end_action')


async def _buff(world, player, args):
    # BuffHandler._check_add_interact:1274–1287 registers only other players
    # within Interact_radius. BuffInteraction:59–85 waits Interact_duration,
    # then sends (eid, buff_no). 310000 explicitly requires an ally's help
    # during combat. Effect 2 instead requires an independent skill.
    wire, number = args
    target = scene.by_id(world, wire)
    require(target and type(number) is int, 'missing_buff_target')
    fx = target.combat.effects.get(number)
    cfg = fx and world.tw.rows['buff_interact'].get(fx.row.get('Interact_id'))
    now = time.time()
    require(cfg and cfg.get('Interact_effect') == 1 and fx.scene == target.actor.body.spaceno
            and not target.combat.dead and now >= fx.start + cfg.get('Interact_duration', 0.)
            and (not fx.duration or now < fx.start + fx.duration)
            and scene.nearby(world, player, target, cfg['Interact_radius']), 'invalid_buff_interaction')
    if player.combat.in_battle:
        manager = getattr(world, 'dungeons', None)
        inst = manager and manager.instance_for_player(player)
        require(inst is not None and manager.instance_for_player(target) is inst
                and not player.combat.forbid_move and not player.combat.cast
                and not any(e.row.get('fb_skill') for e in player.combat.effects.values())
                and not player.air.active and not scene.engaged(player)
                and not root(player, 'mount').get('is_riding')
                and not root(player, 'fall').get('is_disabled')
                and root(player, 'attr').get('HP', 0) > 0, 'invalid_buff_interaction')
    else:
        require(scene.idle(player), 'invalid_buff_interaction')
    effects = dict(target.combat.effects)
    del effects[number]
    receipt = await target.combat.commit(world, target, effects=effects)
    if receipt:
        await scene.finish(world, [receipt], target)


_CLEAR_VEHICLE = dict(multi_mount_serial=0, multi_mount_id=b'', multi_mount_pos_idx=-1)


async def _vehicle(world, player, name, args):
    # mount_service:519-565 and multi_mount_consts:16-30. Multi-mount success
    # is explicitly 1. Only exposed NPC vehicles accept their authored slots.
    mount = root(player, 'mount')
    if name == 'multi_mount_detach_request':
        wire = mount.get('multi_mount_id')
        require(wire, 'not_in_vehicle', 'multi_mount_do_event', dict(event=3, errcode=127193, data={}))
        serial, event, patch = mount['multi_mount_serial'], 3, _CLEAR_VEHICLE
    else:
        wire, positions = args
        actor = _visible(player, wire)
        row = actor and world.tw.rows['vehicle_data'].get(actor.template)
        require(row and actor.entity.kind == 'BattleNpc' and actor.template == row.get('corres_npc_id')
                and scene.idle(player) and not mount.get('multi_mount_id')
                and close_to(actor.body.position, player.actor.body.position, 3),
                'invalid_vehicle', 'multi_mount_do_event', dict(event=1, errcode=127195, data={}))
        available = (*row.get('button1_para', ()), *row.get('button2_para', ()))
        require(type(positions) is list and 0 < len(positions) <= row['max_num'] and all(
            type(i) is int and i in available and 0 <= i < row['max_num'] for i in positions)
            and len(set(positions)) == len(positions),
            'invalid_seat', 'multi_mount_do_event', dict(event=1, errcode=127199, data={}))
        taken = {m['multi_mount_pos_idx'] for p in world.players.values()
                 if (m := root(p, 'mount')).get('multi_mount_id') == wire}
        pos = next((i for i in positions if i not in taken), None)
        require(pos is not None, 'seat_taken', 'multi_mount_do_event',
                dict(event=1, errcode=127197, data={}))
        serial, event = actor.template, 2
        patch = dict(multi_mount_serial=serial, multi_mount_id=wire, multi_mount_pos_idx=pos)
    await _patch(world, player, mount=patch)
    await deliver(player, 'multi_mount_do_event',
                  dict(event=event, errcode=1, data=dict(mount_id=wire, serial=serial)))


async def _guest(world, player, name, args):
    # mount_consts:64-68, ride_interact_service:481-520,1147-1175.
    # SERVER_DRAFT_POLICY: in-process offers are generation-bound. Disallow
    # sworn-family seats if the relationship cannot be verified locally.
    no, *values = args
    require(type(no) is int and type(values[-1]) is dict, 'invalid_invitation')
    if name == 'mount_interact_remove':
        require(not values[-1] and no in root(player, 'mount_interact'), 'not_a_guest')
        # This is a dynamic map. Replace the entire root to remove a key.
        def leave(state):
            state['mount_interact'].pop(no, None)
            return b'leave_mount'
        receipt = await world.change_locked(player, 'mount_depart.' + uuid4().hex, leave)
        await scene.finish(world, [receipt], player)
        return await deliver(player, *_event('interact_remove', mount_no=no))
    wire, fields = values
    peer = scene.by_id(world, wire)
    require(scene.nearby(world, player, peer) and not fields.keys() - {'is_agree'}, 'unknown_peer')
    owner, guest = ((peer, player) if name in ('mount_interact_add', 'mount_interact_try_add')
                    else (player, peer))
    cfg = world.tw.rows['ride_add_interact_conf'].get(no, {})
    inventory = root(owner, 'mounts_data')
    require(cfg.get('num') and not cfg.get('need_jieyi') and scene.idle(guest)
            and not root(guest, 'mount_interact') and scene.mobile(owner)
            and root(owner, 'mount').get('is_riding') and inventory.get('dress_mount') == no
            and mounts._valid(inventory, no, time.time()), 'invalid_mount_owner')
    request = name in ('mount_interact_try_add', 'mount_interact_try_add_reply')
    kind = 'interact_try_add' if request else 'interact_invite'
    details = dict(mount_no=no, owner=eid(owner), apply_pid=eid(guest))
    if name in ('mount_interact_owner_invite', 'mount_interact_try_add'):
        require(not fields, 'invalid_offer')
        scene.offer(world, peer, kind, player, 15, no)
        return await deliver(peer, *_event(kind, **details))
    sender, offered = scene.proposed(world, player, kind, wire)
    require(sender is peer and offered == (no,), 'unsolicited_mount')
    scene.local(world, player).offers.pop(kind, None)
    if request and not _flag(fields.get('is_agree')):
        return await deliver(peer, *_event('interact_try_add_reply', is_agree=0, **details))
    taken = {link['seat_no'] for p in world.players.values()
             if (link := root(p, 'mount_interact').get(no)) and link['owner'] == eid(owner)}
    available = next((i for i in range(cfg['num']) if i not in taken), None)
    require(available is not None, 'full_mount')
    link = dict(mount_no=no, owner=eid(owner), seat=[eid(guest)], seat_no=available)
    await _patch(world, guest, mount_interact={no: link})
    await deliver(guest, *_event('interact_add', **details))
    await deliver(owner, *_event('interact_add', **details))


async def _jobs(world, player, local):
    # Only reconsider a blocked claim after an inventory/state revision.
    jobs = root(player, 'tame_horse')
    if not jobs:
        local.pop('blocked_jobs', None)
        return
    blocked = local.setdefault('blocked_jobs', {})
    stamp = int(time.time())
    for key, job in jobs.items():
        if job['deadline_ts'] > stamp or blocked.get(key) == player.actor.properties.revision:
            continue
        try:
            await _transaction(world, player, lambda s: settle(s, world.tw, key, stamp))
        except Refused as exc:
            if exc.reason == 'horse_no_longer_owned':
                def remove(state):
                    state['tame_horse'].pop(key, None)
                    return b'expired_training'
                await _transaction(world, player, remove)
            else:
                blocked[key] = player.actor.properties.revision
        return


async def tick_locked(world, player, now):
    if not scene.active(world, player) or not player.actor.properties.has_root('tame_horse'):
        return
    local = _local(player)
    await _jobs(world, player, local)
    changes = {}
    for wire, obj in list(local.get('objects', {}).items()):
        if obj.expires <= now:
            del local['objects'][wire]
    interact = root(player, 'interactcom')
    if (interact.get('pick_up_id') and interact['pick_up_id'] not in local.get('objects', {})
            and not dungeon_interactions.holding(world, player, interact['pick_up_id'])):
        changes['interactcom'] = dict(pick_up_no='', pick_up_id=b'')
    catch = local.get('catch')
    if ((catch and (now > catch['deadline'] or not _horse(world, player, catch['wire'])))
            or (not catch and interact.get('ride_ic_id'))):
        local.pop('catch', None)
        changes.setdefault('interactcom', {}).update(_CLEAR_HORSE)
    current = root(player, 'attach_action')
    if current.get('action_id') and (
            now >= local.get('attach_until', 0) or not scene.idle(player) or not scene.nearby(
                world, player, scene.by_id(world, current['follower_id']), 3)):
        changes['attach_action'] = _END_ACTION
    mount, data = mounts._snapshot(player)
    if mount.get('multi_mount_id'):
        actor = _visible(player, mount['multi_mount_id'])
        if not actor or not close_to(actor.body.position, player.actor.body.position, 3):
            changes.setdefault('mount', {}).update(_CLEAR_VEHICLE)
    if mount.get('is_flying') and (not scene.mobile(player)
            or local.get('flight_mount') != data['dress_mount']
            or world.tw.get('scene_info', player.actor.body.spaceno).get('fb_ride_flying')):
        changes.setdefault('mount', {})['is_flying'] = False
    if mount['is_riding'] and mounts._valid(data, data['dress_mount'], time.time()):
        no = data['dress_mount']
        if local.get('boost_mount') and (now >= local['boost_until'] or not scene.mobile(player)):
            local.pop('boost_mount')
        # Equipping or removing a talent while riding also changes the public speed.
        boost = local.get('boost_mount') == no
        character = root(player, 'character')
        speed_state = no, boost, character.get('talent')
        if local.get('speed_state') != speed_state:
            navigating = scene.local(world, player).navigating == no
            speed, _ = mounts.riding_speed(world.tw, mount, data, navigating, boost, character=character)
            if root(player, 'attr').get('SPD_RIDE_FAST') != speed:
                changes['attr'] = {'SPD_RIDE_FAST': speed}
            local['speed_state'] = speed_state
    if states := data.get('action_states'):
        follower = scene.by_id(world, local.get('follow'))
        if follower:
            valid = scene.nearby(world, player, follower) and (
                states.keys() <= root(follower, 'mounts_data').get('action_states', {}).keys())
        else:
            valid = not local.get('follow') and data['dress_mount'] in states
        if not valid or not scene.mobile(player):
            changes['mounts_data'] = {'action_states': {}}
            local.pop('follow', None)
    for no, link in root(player, 'mount_interact').items():
        owner = scene.by_id(world, link['owner'])
        if not (scene.nearby(world, player, owner) and root(owner, 'mount').get('is_riding')
                and root(owner, 'mounts_data').get('dress_mount') == no):
            await _guest(world, player, 'mount_interact_remove', (no, {}))
    if changes:
        await _patch(world, player, **changes)


async def _dispatch(world, player, name, args):
    if name == 'rpc_set_space_data_zhuli_transport_switch':
        enabled = _flag(args[0])
        # avatar/instance.InstanceData:68, imp_instance:254.
        await _patch(world, player, instance_data={'zhuli_transport_switch': enabled})
        await deliver(player, name + '_back', 0, enabled)
    elif name in _POSES or name.startswith(('rpc_mount_', 'rpc_ride_fly_')) or name == 'mount_speed_up':
        await _mount(world, player, name, args)
    elif name.startswith('mount_interact_'):
        await _guest(world, player, name, args)
    elif name.startswith('multi_mount_'):
        await _vehicle(world, player, name, args)
    elif name.startswith(('interactcom_ride_', 'rpc_interactcom_try_')) or name in (
            'rpc_interactcom_get_down', 'rpc_interactcom_ride_on',
            'interactcom_tame_success_and_notify', 'tame_horse_tame'):
        await _capture(world, player, name, args)
    elif 'boat' in name:
        await _boat(world, player, name, args)
    elif name.startswith(('rpc_hook_', 'rpc_fyzb_', 'rpc_glide_')):
        await _air(world, player, name, args)
    elif name.startswith(('navigate_', 'overstep_', 'rpc_apply_enter_')) or name in (
            'reset_player_pos', 'subspace_back_parent_space', 'teleport_in_same_space'):
        await _travel(world, player, name, args)
    elif name in ('action_state_end_action', 'attach_action_set_node',
                  'action_state_invite_player_to_action', 'action_state_reply_agree',
                  'action_state_reply_disagree',
                  'rpc_attach_action_end', 'rpc_attach_action_start'):
        await _action(world, player, name, args)
    elif name == 'buff_interact_with':
        await _buff(world, player, args)
    else:
        await _props(world, player, name, args)


async def request(session, name, args):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if not player or player.session is not session or not scene.active(world, player):
        return
    if name == 'wanfa_event_exit_space':
        # Existing managers own their return point, scene teardown and locks.
        from hjyy.entities.avatar_members import imp_instance
        return await imp_instance.handle(session, 'apply_exit_space', ())
    if await dungeon_interactions.request(session, name, args):
        return
    async with scene.realm(world).lock, AsyncExitStack() as locks:
        links = list(args[:2])
        if name in ('rpc_attach_action_end', 'action_state_end_action'):
            links = [root(player, 'attach_action').get('follower_id')]
        participants = scene._related(world, player, links)
        for guid in sorted(participants):
            await locks.enter_async_context(participants[guid].lock)
        if not scene.active(world, player):
            return
        try:
            await _dispatch(world, player, name, args)
        except Refused as exc:
            session.log('protocol', event='scene_request_refused', rpc_name=name, reason=exc.reason)
            await deliver(player, *exc.reply)
        except (MoveError, TableError):
            session.log('protocol', event='scene_request_refused', rpc_name=name, reason='invalid_data')
