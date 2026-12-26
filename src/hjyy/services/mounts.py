"""Mount item ownership and active riding state. See docs/tw_mobility.md."""
import time
from uuid import uuid4

from hjyy.sync.live import FieldError
from hjyy.sync import b3_scene_interact as scene_props
from hjyy.sync.p10_scene import MOUNT_CHILDREN, MOUNTS_DATA_CHILDREN
from hjyy.sync.schema import View
from .formula import evaluate
from .movement import movement_delivery
from .task_items import NORMAL_BAG
from .stacks import BAD_ITEM, USE
from .tw_contracts import sync_event

LAND, WATER = 1, 2
DEFAULT_MODE = 1
ALREADY_PERMANENT = 108618  # stuff_consts.E_ERROR_MOUNT_HAS_UNLOCK
ERR_NO_MOUNT = 34001
ERR_STATE_FORBIDDEN = 34010
ERR_SPACE_FORBIDDEN = 34011


def _supports(row, slot):
    return slot in row.get('riding_type', (LAND,))


def _modes(row):
    return row.get('riding_mode', (DEFAULT_MODE,))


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
    return bool(expired)


def _speeds(tw, mount, data):
    # formula_player config(move_speed, ..., spd_mode). The only available
    # speed profile is move_speed[1]. Server input comes only from server tables.
    base = evaluate(tw, 'player', ('BASE_SPD_SLOW', 'BASE_SPD_FAST', 'BASE_SPD_RIDE_FAST'),
                    {'spd_mode': 1})
    result = {key.removeprefix('BASE_'): float(v) for key, v in base.items()}
    if mount['is_riding']:
        model = tw.get('ride_data', data['dress_mount'])
        mode = tw.get('riding_mode_data', mount['riding_mode'])
        result['SPD_RIDE_FAST'] *= 1 + mode.get('speedup', model.get('speedup', 0))
    return result


def validate(state, tw):
    mount, data = state['mount'], state['mounts_data']
    table = tw.rows['ride_data']
    if (set(data) - MOUNTS_DATA_CHILDREN.keys() - scene_props.MOUNTS.keys() != {'has_mounts', 'dress_mount', 'dress_mounts'}
            or any(no not in table or (end != -1 and end <= 0)
                   for no, end in data['has_mounts'].items())):
        raise FieldError(('mounts_data', 'has_mounts'), 'invalid_mount')
    for pos, no in data['dress_mounts'].items():
        if no not in data['has_mounts'] or not _supports(table[no], pos):
            raise FieldError(('mounts_data', 'dress_mounts'), 'invalid_slot')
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
    mount = state.setdefault('mount', dict(is_riding=False, used_mount='', riding_mode=0))
    mount['is_flying'] = False
    data = state.setdefault('mounts_data', dict(has_mounts={}, dress_mount=-1, dress_mounts={}))
    validate(state, tw)
    _purge(mount, data, now)
    if (tw.get('scene_info', scene).get('fb_riding')
            or data['dress_mounts'].get(LAND) != data['dress_mount']):
        _clear(mount, data)
    state['attr'].update(_speeds(tw, mount, data))


def logout_change(player, tw):
    """Visits keep the saved home scene. Do not leave an active ride there if forbidden."""
    home = player.session.char.spaceno
    if (player.actor.body.spaceno == home or not tw.get('scene_info', home).get('fb_riding')
            or not player.actor.properties.snapshot_root('mount', View.OWNER)['is_riding']):
        return None

    def save(state):
        _clear(state['mount'], state['mounts_data'])
        state['attr'].update(_speeds(tw, state['mount'], state['mounts_data']))
        return b'mount_logout'

    return save


def _snapshot(player):
    props = player.actor.properties
    return props.snapshot_root('mount', View.OWNER), props.snapshot_root('mounts_data', View.OWNER)


async def _publish(world, player, mount, data, event=None, *, key=None):
    speeds = _speeds(world.tw, mount, data)

    def save(draft):
        draft['mount'], draft['mounts_data'] = mount, data
        draft['attr'].update(speeds)
        if key is not None:
            item = draft[NORMAL_BAG][key]
            item['wrap_count'] -= 1
            if not item['wrap_count']:
                del draft[NORMAL_BAG][key]
        return b'mount'

    receipt = await world.change_locked(player, uuid4().hex, save)
    if event is not None:
        player.actor.sync(sync_event(event[0]), event[1])
    await world.flush_owner(player)
    await world.app.db.delivered(receipt)


async def unlock_mount_locked(world, player, key):
    """Return False only for a different kind of ordinary item."""
    tw = world.tw
    stack = player.actor.properties.snapshot_root(NORMAL_BAG, View.OWNER).get(key)
    if not stack:
        return False
    number = stack['No']
    item = tw.get('stuff_items', number)
    no = item.get('horse_change')
    if not no:
        return False
    button = tw.rows['stuff_button_config'].get(item.get('click_button_config'), {})
    link = tw.rows['mount_stuffs'].get(no, {})
    now, hours = int(time.time()), item.get('effect_time', 0)
    mount, data = _snapshot(player)
    if (number == 206116 or button.get('button1_function') != 65
            or link.get('mount_no') != no or number not in link.get('stuff_nos', ())
            or tw.rows['ride_data'].get(no, {}).get('no') != no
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
            if (type(no) is not int or type(pos) is not int or not _valid(data, no, now)
                    or not _supports(tw.get('ride_data', no), pos)):
                return session.app.gaps.record('mount', name, 'bad_selection', session=session)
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
            if blocked(player) or getattr(player.combat, 'in_battle', False):
                return await _ride_failure(world, player, ERR_STATE_FORBIDDEN, 'combat_or_control',
                                           '目前狀態無法騎乘，請在脫離戰鬥並恢復行動後再試。')
            jump = player.actor.properties.snapshot_root('jump', View.OWNER)
            if player.air.active or not player.air.on_land and not jump['InDeepWater']:
                return await _ride_failure(world, player, ERR_STATE_FORBIDDEN, 'airborne',
                                           '請在落地後再上馬。')
            # RideMainPlayer:95–107,153: navigation can request a ride with an
            # empty land slot. MountService:205,241 keeps selection explicit.
            slot = _slot(jump)
            no = data['dress_mounts'].get(slot)
            if not _valid(data, no, now):
                compatible = any(_supports(tw.get('ride_data', number), slot)
                                 for number in data['has_mounts'])
                terrain = '水上' if slot == WATER else '陸地'
                if compatible:
                    return await _ride_failure(world, player, ERR_NO_MOUNT, 'slot_empty',
                                               f'請先裝備{terrain}坐騎。')
                return await _ride_failure(world, player, ERR_NO_MOUNT, 'no_compatible_mount',
                                           f'尚未擁有可用的{terrain}坐騎，請先啟用並裝備。')
            ride = tw.get('ride_data', no)
            data['dress_mount'] = no
            mount.update(is_riding=True, used_mount=str(no), riding_mode=_modes(ride)[0])
            event = ('Ride', {'model_id': ride['model'], 'e_c': 0})
        elif name == 'rpc_change_riding_mode':
            mode, = args
            if (not mount['is_riding'] or blocked(player) or type(mode) is not int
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
