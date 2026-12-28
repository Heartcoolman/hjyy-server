"""Mount item ownership and active riding state. TW 63.1.1.79 server-only draft. See docs/tw_mobility.md."""
import time
from uuid import uuid4

from hjyy.sync.live import FieldError
from hjyy.sync import b3_scene_interact as scene_props
from hjyy.sync.p10_scene import MOUNT_CHILDREN, MOUNTS_DATA_CHILDREN
from hjyy.sync.schema import View
from . import growth, p8_achieve_book
from .formula import evaluate
from .movement import Motion, movement_delivery
from .task_items import NORMAL_BAG
from .stacks import BAD_ITEM, USE
from .tw_contracts import sync_event
from .tw_data import generation_index

LAND, WATER = 1, 2
DEFAULT_MODE = 1
ALREADY_PERMANENT = 108618  # stuff_consts.E_ERROR_MOUNT_HAS_UNLOCK
ERR_NO_MOUNT = 34001
ERR_STATE_FORBIDDEN = 34010
ERR_SPACE_FORBIDDEN = 34011

# 63.1.1.79 only. test_wave6a_mounts_safety re-derives this set from all
# ride_data -> model rows, resource.repository, graphs and ShaderCache/____.binx.
# Do not infer availability from show or putout_time. SaddleHorse:34-36,62,84,
# MountService:486-516 and Ride:334-351,395-404,456,642-661 load the actual
# equipped model even on login (ride_mainplayer:43-46, ride_otherplayer:28-33).
# In particular 31110 -> PBR_baxia_billboard_mat -> absent PBR_Billboard.
# Both dumps: ShaderMaterial ctor 0x239701c -> 0x22a6204 -> ldr [x0], x0=0.
_AUDITED_MODELS = frozenset({
    10000, 10006, 10007, 10008, 10009, 10010, 10011, 10012, 10013, 10014,
    10015, 10017, 10018, 10019, 10021, 10027, 10028, 10031, 10035, 10039,
    10049, 10052, 10053, 10054, 10055, 10058, 10059, 10060, 10061, 10062,
    10064, 10066, 10067, 10068, 10069, 10070, 10071, 10072, 10073, 10074,
    10075, 10076, 10077, 10079, 10081, 10082, 10083, 10085, 10086, 10087,
    10088, 10089, 10091, 10092, 10094, 10097, 10098, 10100, 10104, 10105,
    10107, 10108, 10111, 10113, 10116, 10117, 10120, 31002, 31003, 31004, 31006,
})
# SaddleHorse.reset_saddle_effect:151-173, Ride.get_mount_riding_graph:374-376.
# Missing E/common/zuoqi/yxm_01 and Char/graph/riding/zhounian.graph respectively.
UNAVAILABLE_SADDLES = frozenset({14, 17})
_UNAVAILABLE = '此版本的坐騎資源不完整，請改選其他坐騎。'


def _supports(row, slot):
    return slot in row.get('riding_type', (LAND,))


def _modes(row):
    # Ride:740-749,764-777 uses idle/run defaults for 5 and 7. The paired
    # 6/8 rows use together_* actions. MountService:254-275 only toggles 1/2
    # and resets orphaned 4 to 3. No TW row declares 3/4. Mode 9 (qian_*)
    # has no corresponding manual request. Never restore it as a solo ride.
    return tuple(m for m in row.get('riding_mode', (DEFAULT_MODE,)) if m in (1, 2, 5, 7))


def ride_available(tw, no):
    """Ordinary inventory mounts only. Keep legacy ownership separate from equip eligibility."""
    if type(no) is not int:
        return False
    row = tw.rows['ride_data'].get(no, {})
    model = row.get('model')
    # 79 shares model 10061 with 42 but has no mount_stuffs link of its own.
    if (row.get('no') != no or model not in _AUDITED_MODELS
            or tw.rows['mount_stuffs'].get(no, {}).get('mount_no') != no):
        return False
    info = tw.rows['model'].get(model, {})
    return (info.get('model_id') == model and bool(_modes(row))
            and all(info.get(k) for k in ('meshes', 'skeleton', 'base_graph', 'char_riding_graph')))


def saddle_available(tw, no):
    return (type(no) is int and no not in UNAVAILABLE_SADDLES
            and tw.rows['saddle_items'].get(no, {}).get('no') == no)


def _has_passengers(mount):
    return bool(mount.get('couple_riding_follower') or mount.get('couple_riding_followers'))


def _valid(data, no, now):
    end = data['has_mounts'].get(no, 0)
    return end == -1 or end > now


def _slot(jump):
    return WATER if jump['InDeepWater'] else LAND


def _clear(mount, data):
    if 'action_states' in data:
        data['action_states'].clear()
    mount.update(is_riding=False, is_flying=False, used_mount='', riding_mode=0)


def _purge(mount, data, now):
    expired = [no for no in data['has_mounts'] if not _valid(data, no, now)]
    for no in expired:
        del data['has_mounts'][no]
        for slot in list(data['dress_mounts']):
            if data['dress_mounts'][slot] == no:
                del data['dress_mounts'][slot]
        if data['dress_mount'] == no:
            data['dress_mount'] = -1
            _clear(mount, data)
    saddles = data.get('has_saddles', {})
    stale = [no for no, end in saddles.items() if end != -1 and end <= now]
    for no in stale:
        del saddles[no]
    worn = data.get('dressed_mount_saddles', {})
    for ride, saddle in list(worn.items()):
        if saddle in stale or ride in expired:
            del worn[ride]
    return bool(expired or stale)


def _speeds(tw, mount, data, character=None):
    # formula_player config(move_speed, ..., spd_mode). The only available
    # speed profile is move_speed[1]. Server input comes only from server tables.
    base = generation_index(tw, 'ride_base', 1, lambda: evaluate(
        tw, 'player', ('BASE_SPD_SLOW', 'BASE_SPD_FAST', 'BASE_SPD_RIDE_FAST'), {'spd_mode': 1}))
    result = {key.removeprefix('BASE_'): float(v) for key, v in base.items()}
    if mount['is_riding']:
        model = tw.get('ride_data', data['dress_mount'])
        mode = tw.get('riding_mode_data', mount['riding_mode'])
        result['SPD_RIDE_FAST'] *= 1 + mode.get('speedup', model.get('speedup', 0))
        if character:
            result['SPD_RIDE_FAST'] *= growth.ride_talent_multiplier(character, tw)
    return result


def riding_speed(tw, mount, data, navigating=False, boost=False, *, character=None):
    """Return the public speed and the same speed in world units per second.

    Physics.reset_navi_speed:951, Ride:165-173,892, AnimStateBase._run_acc:590.
    SERVER_DRAFT_POLICY: for the boost window publish the peak attainable
    speed (acceleration * duration above cruising, capped by speed_node).
    No client-supplied speed, cooldown or accumulated multipliers are used.
    """
    row = tw.get('ride_data', data['dress_mount'])
    rate = _speeds(tw, {'is_riding': False}, {})['SPD_RIDE_FAST'] / tw.get('move_speed', 1)['riding_run']
    speed = _speeds(tw, mount, data, character)['SPD_RIDE_FAST'] / rate
    if navigating:
        speed *= row.get('navigate_speed_key', 1.) * row.get('navigate_speed_up', 1.)
    if boost and row.get('acc_cd'):
        speed += row['accelerate_add'] * row['max_acc_time']
        if row.get('speed_node'):
            speed = min(speed, row['speed_node'][-1])
    return speed * rate, speed


def motion_limit(player, now, xyz):
    from . import p10_scene as scene
    from .movement import MoveError

    props = player.actor.properties
    if not props.has_root('mount'):
        return None
    mount = props.snapshot_root('mount', View.OWNER)
    if not mount.get('is_riding'):
        return None
    world = player.session.app.world
    data = props.snapshot_root('mounts_data', View.OWNER)
    no = data['dress_mount']
    area = player.actor.body.spaceno
    info = world.tw.get('scene_info', area)
    if (not _valid(data, no, time.time()) or mount['used_mount'] != str(no)
            or info.get('fb_riding')):
        raise MoveError('invalid_mount')
    local = getattr(player, 'b3_scene_runtime', {})
    height = xyz[1]
    scoped = local.get('scope') == (player.view.epoch, area, player.space_id)
    if mount['is_flying']:
        # ride_fly_height_detect:64,82 checks terrain height. Without a mesh
        # use the accepted takeoff elevation, and retain the map ceiling.
        row = world.tw.get('ride_data', no)
        bounds = world.tw.rows['space_overstep'].get(area, {})
        if (not scoped or local.get('flight_mount') != no or info.get('fb_ride_flying')
                or not row.get('support_fly') or not scene.mobile(player)
                or height > local['takeoff_y'] + row['flying_height']
                or height > bounds.get('valid_Y_highest_bound', float('inf'))
                or height < bounds.get('valid_Y_axis_bound', -float('inf'))):
            raise MoveError('flight_limit')
    else:
        # A ground mount can climb a slope. Vertical lift beyond ordinary
        # arrival tolerance requires a server-approved flying mount.
        from .movement import ARRIVAL_RADIUS, slope_step
        old = player.actor.body.position
        if height > old[1] + ARRIVAL_RADIUS and not slope_step(old, xyz, player.travel.limits.burst):
            raise MoveError('ground_mount_lift')
    mobile = scene.mobile(player)
    nav = mobile and scene.local(world, player).navigating == no
    boost = mobile and scoped and local.get('boost_mount') == no and now < local['boost_until']
    return riding_speed(world.tw, mount, data, nav, boost, character=scene.root(player, 'character'))[1]


def validate(state, tw):
    mount, data = state['mount'], state['mounts_data']
    table = tw.rows['ride_data']
    if (set(data) - MOUNTS_DATA_CHILDREN.keys() - scene_props.MOUNTS.keys() != {'has_mounts', 'dress_mount', 'dress_mounts'}
            or any(no not in table or (end != -1 and end <= 0)
                   for no, end in data['has_mounts'].items())):
        raise FieldError(('mounts_data', 'has_mounts'), 'invalid_mount')
    for pos, no in data['dress_mounts'].items():
        if (no not in data['has_mounts'] or not ride_available(tw, no)
                or not _supports(table[no], pos)):
            raise FieldError(('mounts_data', 'dress_mounts'), 'invalid_slot')
    owned = data.get('has_saddles', {})
    worn = data.get('dressed_mount_saddles', {})
    if (any(key not in tw.rows['saddle_items'] or end != -1 and end <= 0
            for key, end in owned.items()) or len(set(worn.values())) != len(worn)
            or any(ride not in data['has_mounts'] or key not in owned
                   or not saddle_available(tw, key) or not ride_available(tw, ride)
                   or key not in table[ride].get('saddle_id', ()) for ride, key in worn.items())):
        raise FieldError(('mounts_data', 'has_saddles'), 'invalid_saddle')
    no = data['dress_mount']
    if no != -1 and no not in data['dress_mounts'].values():
        raise FieldError(('mounts_data', 'dress_mount'), 'not_equipped')
    if (set(mount) - MOUNT_CHILDREN.keys() - scene_props.MOUNT.keys()
            != {'is_riding', 'is_flying', 'used_mount', 'riding_mode'}
            or mount['is_riding'] and (
                no == -1 or mount['used_mount'] != str(no)
                or mount['riding_mode'] not in _modes(table[no]))
            or not mount['is_riding'] and (mount['used_mount'] or mount['riding_mode'])):
        raise FieldError(('mount',), 'invalid_ride')
    from . import b3_scene_interact
    b3_scene_interact.validate_mount(state, tw)


def initialize(state, tw, scene, now):
    """Repair before either creation snapshot. Return whether the checkpoint needs rewriting."""
    mount = state.setdefault('mount', {})
    data = state.setdefault('mounts_data', {})
    repaired = False
    # A legacy root may contain only saddles or only a slot. Never infer
    # ownership from a selection, and never replace a surviving inventory.
    for target, defaults in ((mount, dict(is_riding=False, used_mount='', riding_mode=0)),
                             (data, dict(has_mounts={}, dress_mount=-1, dress_mounts={}))):
        for field, default in defaults.items():
            if field not in target:
                target[field] = default
                repaired = True
    mount['is_flying'] = False
    repaired |= _purge(mount, data, now)
    slots = data['dress_mounts']
    for pos, no in list(slots.items()):
        if (no not in data['has_mounts'] or not ride_available(tw, no)
                or not _supports(tw.get('ride_data', no), pos)):
            del slots[pos]
            repaired = True
    worn = data.get('dressed_mount_saddles', {})
    # MountService and ride_data.saddle_id allow one saddle per ride and
    # one ride per saddle. Prefer the current mount among valid duplicates.
    seen = set()
    for no in sorted(worn, key=lambda n: (n != data['dress_mount'], n)):
        saddle = worn[no]
        if (saddle in seen or saddle not in data.get('has_saddles', {})
                or no not in data['has_mounts'] or not saddle_available(tw, saddle)
                or not ride_available(tw, no) or saddle not in tw.get('ride_data', no).get('saddle_id', ())):
            del worn[no]
            repaired = True
        else:
            seen.add(saddle)
    no = data['dress_mount']
    if no != -1 and no not in slots.values():
        data['dress_mount'] = no = -1
        repaired = True
    # Deep water and shared seats are session-only. Do not synthesize a
    # passenger, promote another owned mount, or replay event 41 on login.
    if mount['is_riding']:
        if (slots.get(LAND) != no or tw.get('scene_info', scene).get('fb_riding')
                or mount['used_mount'] != str(no)
                or mount['riding_mode'] not in _modes(tw.get('ride_data', no))):
            _clear(mount, data)
            repaired = True
    elif mount['used_mount'] or mount['riding_mode']:
        _clear(mount, data)
        repaired = True
    validate(state, tw)
    state['attr'].update(_speeds(tw, mount, data, state.get('character')))
    return repaired


def logout_change(player, tw):
    """Visits keep the saved home scene. Do not leave an active ride there if forbidden."""
    home = player.session.char.spaceno
    if (player.actor.body.spaceno == home or not tw.get('scene_info', home).get('fb_riding')
            or not player.actor.properties.snapshot_root('mount', View.OWNER)['is_riding']):
        return None

    def save(state):
        _clear(state['mount'], state['mounts_data'])
        state['attr'].update(_speeds(tw, state['mount'], state['mounts_data'], state.get('character')))
        return b'mount_logout'

    return save


def _snapshot(player):
    props = player.actor.properties
    return props.snapshot_root('mount', View.OWNER), props.snapshot_root('mounts_data', View.OWNER)


def _refresh_mount(tw, draft, *, keep_speed=False):
    mount, data = draft['mount'], draft['mounts_data']
    speeds = _speeds(tw, mount, data, draft.get('character'))
    if keep_speed and mount['is_riding']:
        speeds['SPD_RIDE_FAST'] = draft['attr']['SPD_RIDE_FAST']
    draft['attr'].update(speeds)
    return p8_achieve_book.recalculate_yayun(draft, tw)


def apply_dismount(tw, draft):
    """MountService.down:110 and SyncRide:47, also used by paid takeoff."""
    _clear(draft['mount'], draft['mounts_data'])
    return _refresh_mount(tw, draft)


def publish_event(world, player, event, *, flying=False):
    # Mode changes and dismounts revoke temporary movement permissions. Keep
    # the cooldown, so riding again cannot reset acc_cd.
    from . import p10_scene as scene
    scene.local(world, player).navigating = 0
    local = getattr(player, 'b3_scene_runtime', {})
    local.pop('boost_mount', None)
    if not flying:
        local.pop('flight_mount', None)
    player.actor.sync(sync_event(event[0]), event[1])


async def _publish(world, player, mount, data, event=None, *, key=None):
    yayun_replies = []

    def save(draft):
        draft['mount'], draft['mounts_data'] = mount, data
        yayun_replies[:] = _refresh_mount(world.tw, draft, keep_speed=event is None)
        if key is not None:
            item = draft[NORMAL_BAG][key]
            item['wrap_count'] -= 1
            if not item['wrap_count']:
                del draft[NORMAL_BAG][key]
        return b'mount'

    receipt = await world.change_locked(player, uuid4().hex, save)
    if event is not None:
        publish_event(world, player, event, flying=mount['is_flying'])
    await world.flush_owner(player)
    for reply in yayun_replies:
        await player.session.reply(*reply)
    await world.app.db.delivered(receipt)


def saddle_deadline(tw, item, now):
    # TW 63.1.1.79 HD/bin_table source audit (saddle -> source table keys).
    # 1,2 mall_items_horse 16,17; 5 npcshop_items 993; 6 rewards 70069;
    # 7,8,10 yayun_shop_data 24,104,235; 9,12 rewards 65437,231536;
    # 11 qizhen_shop_stuff_data 206; 13,14 festival_sale 4750,5027;
    # 17 badge_collect_config 1. These are source references, never grants
    # or reasons to reopen old events. yayun_achievement.preview_item is not
    # a reward. Only consume actual instances issued by a supported service.
    # mount_service:374-395 has_saddles stores -1 or a Unix timestamp.
    # stuff_items[209001,209012] describe effect_time in DAYS, unlike mounts.
    # 209017 uses unlock_mode=2. Cross-check all three tables before spending.
    no = item.get('saddle')
    row = tw.rows['saddle_items'].get(no, {})
    sources = tw.rows['saddle_stuffs'].get(no, {})
    if (item.get('type') != 2 or item.get('subtype') != 9 or not item.get('if_couple_saddle')
            or row.get('no') != no or sources.get('saddle_no') != no
            or row.get('stuff_no') not in sources.get('stuff_nos', ())
            or item.get('no') not in sources.get('stuff_nos', ())):
        return None
    days = item.get('effect_time')
    if days == -1 or item.get('unlock_mode') == 2:
        return -1
    if type(days) is int and days > 0:
        return now + days * 86400


async def _unlock_saddle(world, player, key, item):
    mount, data = _snapshot(player)
    now = int(time.time())
    no = item['saddle']
    end = saddle_deadline(world.tw, item, now)
    owned = data.setdefault('has_saddles', {})
    code = BAD_ITEM
    if end is not None and saddle_available(world.tw, no):
        if owned.get(no) == -1 or owned.get(no, 0) > now:
            code = 6
        else:
            owned[no] = end
            await _publish(world, player, mount, data, key=key)
            code = 0
    await player.session.reply('rpc_stuff_operation_back', USE, code, {'No': item['no']})
    return True


async def unlock_mount_locked(world, player, key):
    """Return False only for a different kind of ordinary item."""
    tw = world.tw
    stack = player.actor.properties.snapshot_root(NORMAL_BAG, View.OWNER).get(key)
    if not stack:
        return False
    number = stack['No']
    item = tw.get('stuff_items', number)
    if item.get('saddle'):
        return await _unlock_saddle(world, player, key, item)
    no = item.get('horse_change')
    if not no:
        return False
    button = tw.rows['stuff_button_config'].get(item.get('click_button_config'), {})
    link = tw.rows['mount_stuffs'].get(no, {})
    now, hours = int(time.time()), item.get('effect_time', 0)
    mount, data = _snapshot(player)
    if (number == 206116 or button.get('button1_function') != 65
            or link.get('mount_no') != no or number not in link.get('stuff_nos', ())
            or not ride_available(tw, no)
            or type(hours) is not int or hours < 0):
        reason, code = 'unsupported_mount_item', BAD_ITEM
    elif _valid(data, no, now) and (data['has_mounts'][no] == -1 or hours):
        # text_msg[108618] refers specifically to permanent mounts.
        # No verified renewal. stuff_consts:287 E_ERROR_SYS_FORBIDDEN.
        reason = 'already_owned'
        code = ALREADY_PERMANENT if data['has_mounts'][no] == -1 else 6
    else:
        data['has_mounts'][no] = now + hours * 3600 if hours else -1
        await _publish(world, player, mount, data, key=key)
        await player.session.reply('rpc_stuff_operation_back', USE, 0, {'No': number})
        return True
    async with movement_delivery(player.session):
        await player.session.reply('rpc_stuff_operation_back', USE, code, {'No': number})
        if code == 6:
            await player.session.reply('rpc_notice_pop', 152216,
                                       ['此坐騎仍在使用期限內，暫不支援續期，道具未消耗。'])
    world.app.gaps.record('mount', 'rpc_use_stuff', reason, session=player.session)
    return True


async def dismount_locked(world, player):
    """Also called before combat, death and entering a forbidden scene."""
    if not player.actor.properties.has_root('mount'):
        return False
    mount, data = _snapshot(player)
    if not mount['is_riding']:
        return False
    _clear(mount, data)
    await _publish(world, player, mount, data, ('RideDown', {}))
    return True


async def expire_locked(world, player, now):
    mount, data = _snapshot(player)
    riding = mount['is_riding']
    if _purge(mount, data, now):
        event = ('RideDown', {}) if riding and not mount['is_riding'] else None
        await _publish(world, player, mount, data, event)


async def check_ground_locked(world, player, deep=False):
    mount, data = _snapshot(player)
    if mount['is_riding'] and data['dress_mounts'].get(WATER if deep else LAND) != data['dress_mount']:
        await dismount_locked(world, player)


def blocked(player):
    return (player.actor.properties.snapshot_root('attr', View.OWNER)['HP'] <= 0
            or getattr(player.combat, 'dead', False) or getattr(player.combat, 'forbid_move', False))


def solo_rider(mount):
    # mount_consts.DRAG_RIDE_MODE:30, riding_mode_data.run=tow_walk_horse.
    # Leading a horse on foot is not a mounted takeoff.
    return (mount['is_riding'] and mount['riding_mode'] != 2
            and not mount['is_flying'] and not _has_passengers(mount)
            and not mount.get('couple_riding_master') and not mount.get('multi_mount_id'))


async def _ride_failure(world, player, code, reason, message):
    # common/sync_ride.py:23 only logs e_c before on_complete. The visible
    # notice uses imp_notice.py:15 and text_msg[152216].content = '{0}'.
    session = player.session
    session.app.gaps.record('mount', 'rpc_mount_ride', reason, session=session)
    session.log('protocol', event='mount_ride_rejected', reason=reason, code=code,
                scene=player.actor.body.spaceno, on_land=player.air.on_land)
    player.actor.sync(sync_event('Ride'), {'e_c': code}, observers=False)
    async with movement_delivery(session):
        await world.flush_owner(player)
        await session.reply('rpc_notice_pop', 152216, [message])


async def request(session, name, args):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if (session.state != 'IN_GAME' or player.pending
                or world.players.get(session.entity.guid) is not player):
            return
        now = int(time.time())
        await expire_locked(world, player, now)
        mount, data = _snapshot(player)
        event = None
        tw = world.tw
        if name == 'rpc_mount_down':
            if args[0] is not None and type(args[0]) not in (int, str, bytes):
                return session.app.gaps.record('mount', name, 'bad_event', session=session)
            await dismount_locked(world, player)
            return
        if name == 'rpc_dress_mount_by_No':
            no, pos = args
            if _has_passengers(mount):  # MountService.dress_mount:207-209
                session.app.gaps.record('mount', name, 'has_passengers', session=session)
                await session.reply('rpc_notice_pop', 152216, ['請先結束共騎再更換坐騎。'])
                return
            if type(no) is int and _valid(data, no, now) and not ride_available(tw, no):
                session.app.gaps.record('mount', name, 'unavailable_mount', session=session)
                await session.reply('rpc_notice_pop', 152216, [_UNAVAILABLE])
                return
            if (type(no) is not int or type(pos) is not int or not _valid(data, no, now)
                    or not _supports(tw.get('ride_data', no), pos)):
                session.app.gaps.record('mount', name, 'bad_selection', session=session)
                if (type(no) is int and type(pos) is int and pos in (LAND, WATER)
                        and _valid(data, no, now)
                        and not tw.get('scene_info', player.actor.body.spaceno).get('fb_riding')):
                    await session.reply('rpc_notice_pop', 152216,
                                        ['請選擇相符的陸地或水上欄位。'])
                return
            if data['dress_mounts'].get(pos) == no and data['dress_mount'] == no:
                return
            if mount['is_riding']:
                _clear(mount, data)
                event = ('RideDown', {})
            data['dress_mount'] = data['dress_mounts'][pos] = no
        elif name == 'rpc_mount_ride':
            if tw.get('scene_info', player.actor.body.spaceno).get('fb_riding'):
                return await _ride_failure(world, player, ERR_SPACE_FORBIDDEN, 'scene_forbidden',
                                           '此場景無法騎乘。')
            if mount['is_riding']:
                return await _ride_failure(world, player, ERR_STATE_FORBIDDEN, 'already_riding',
                                           '目前已在騎乘中。')
            if mount.get('couple_riding_master') or mount.get('multi_mount_id'):
                return await _ride_failure(world, player, ERR_STATE_FORBIDDEN, 'passenger',
                                           '請先離開目前的坐騎或載具。')
            if blocked(player) or getattr(player.combat, 'in_battle', False):
                return await _ride_failure(world, player, ERR_STATE_FORBIDDEN, 'combat_or_control',
                                           '目前狀態無法騎乘，請在脫離戰鬥並恢復行動後再試。')
            jump = player.actor.properties.snapshot_root('jump', View.OWNER)
            if (player.air.mode(player, time.monotonic()) is not Motion.GROUND
                    or not player.air.on_land and not jump['InDeepWater']):
                return await _ride_failure(world, player, ERR_STATE_FORBIDDEN, 'airborne',
                                           '請在落地後再上馬。')
            # RideMainPlayer:95–107,153: navigation can request a ride with an
            # empty land slot. MountService:205,241 keeps selection explicit.
            slot = _slot(jump)
            no = data['dress_mounts'].get(slot)
            if not _valid(data, no, now):
                compatible = [number for number in data['has_mounts']
                              if _supports(tw.get('ride_data', number), slot)]
                terrain = '水上' if slot == WATER else '陸地'
                if any(ride_available(tw, number) for number in compatible):
                    return await _ride_failure(world, player, ERR_NO_MOUNT, 'slot_empty',
                                               f'請先裝備{terrain}坐騎。')
                if compatible:
                    return await _ride_failure(world, player, ERR_NO_MOUNT, 'unavailable_mount', _UNAVAILABLE)
                return await _ride_failure(world, player, ERR_NO_MOUNT, 'no_compatible_mount',
                                           f'尚未擁有可用的{terrain}坐騎，請先啟用並裝備。')
            if not ride_available(tw, no) or not _supports(tw.get('ride_data', no), slot):
                return await _ride_failure(world, player, ERR_NO_MOUNT, 'unavailable_mount', _UNAVAILABLE)
            ride = tw.get('ride_data', no)
            data['dress_mount'] = no
            mount.update(is_riding=True, used_mount=str(no), riding_mode=_modes(ride)[0])
            # SyncRide:26-40, StateRideOn:61 and RideOtherPlayer:61 use the
            # integer model_id. Mode comes from mount, not the Ride payload.
            event = ('Ride', {'model_id': ride['model'], 'e_c': 0})
        elif name == 'rpc_change_riding_mode':
            mode, = args
            if (not mount['is_riding'] or blocked(player) or type(mode) is not int
                    or _has_passengers(mount)
                    or mode not in (1, 2)
                    or mode not in _modes(tw.get('ride_data', data['dress_mount']))):
                return session.app.gaps.record('mount', name, 'bad_mode', session=session)
            if mount['riding_mode'] == mode:
                return
            mount['riding_mode'] = mode
            event = ('RideModeChange', {'new_mode': mode})
        else:
            return
        await _publish(world, player, mount, data, event)
