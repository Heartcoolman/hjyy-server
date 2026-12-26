"""Save owner plans without applying them. See docs/phone_personal_plans.md."""
from uuid import uuid4

from hjyy.services import potential, secret_book
from hjyy.services.movement import movement_delivery
from hjyy.sync.equipment import WORN
from hjyy.sync.p9_equip_deep import iter_items
from hjyy.sync.schema import View
from .registry import Method

_FACE = 'rpc_makeup_save_face_plan'
_NUM = 'numerical_plan_set_attr'
_FREE_MAKEUP = 2  # hotface_coefficient[1].free_makeup
_MAX_PLAN = 3  # numerical_plan_switch[1].plan_maxnum
_REQUIRED = {'potential_no', 'secret_plan_no', 'equip_plan', 'dragon_diamond_plan'}
_UNAVAILABLE = {'zhenfa_no': 181218, 'renwuzhi_no': 181220, 'diamond_fangan_no': 181222}


def _owner(props, root):
    return props.snapshot_root(root, View.OWNER) if props.has_root(root) else {}


def _face_error(base, plans, slot, data):
    if (type(slot) is not int or not 1 <= slot <= _FREE_MAKEUP
            or type(data) is not dict or data.keys() != {'face_info_version', 'face_info', 'face', 'hair'}
            or type(data['face_info']) is not bytes
            or any(type(data[k]) is not int for k in ('face_info_version', 'face', 'hair'))):
        return 136028
    face = data['face_info']
    if (data['face_info_version'] != 2 or base.get('face_info_version') != 2
            or len(face) < 2 or face[0] != 255 or face[1] == 1):
        return 136033
    if face != base.get('face_info') or slot in plans and data != plans[slot]:
        return 136032
    # face_util._load_face_data_v2:312–313. Read only the two identity fields.
    parts = face[2:].split(b'\x00', 6)
    if len(parts) != 7:
        return 136028
    try:
        if (int(parts[2]), int(parts[3])) != (data['face'], data['hair']):
            return 136032
    except ValueError:
        return 136028
    return 0


def _equipment_error(worn, plan):
    worn = dict(iter_items(worn))
    if type(plan) is not dict or plan.keys() != worn.keys():
        return 181224
    for key, attrs in plan.items():
        if type(attrs) is not dict or attrs.keys() != {'refine_plan', 'teji_no'}:
            return 181224
        if type(attrs['refine_plan']) is not int or attrs['refine_plan'] != 0:
            return 181223
        if type(attrs['teji_no']) is not int or attrs['teji_no'] != worn[key].get('passive_skill', -1):
            return 181227
    return 0


def _numerical_error(props, plans, slot, data):
    if (type(slot) is not int or not 1 <= slot <= _MAX_PLAN or slot != 1 and slot not in plans):
        return 181217
    if type(data) is not dict or data.keys() - _REQUIRED - _UNAVAILABLE.keys():
        return 181228
    if not _REQUIRED <= data.keys():
        # PlanSet only sends an individual map when updating an existing plan.
        if slot not in plans or data.keys() not in ({'equip_plan'}, {'dragon_diamond_plan'}):
            return 181228
    for field, code in _UNAVAILABLE.items():
        if field in data and (type(data[field]) is not int or data[field] != 0):
            return code
    if 'potential_no' in data and not potential._plan_opened(_owner(props, 'base'), data['potential_no']):
        return 181219
    if 'secret_plan_no' in data:
        secret = _owner(props, secret_book.BOOK_ROOT).get('secret_book_plan', {})
        idx = data['secret_plan_no']
        if type(idx) is not int or idx not in (1, secret.get('current_plan', 1)) and idx not in secret:
            return 181221
    if 'dragon_diamond_plan' in data and data['dragon_diamond_plan'] != {}:
        return 181225
    if 'equip_plan' in data:
        return _equipment_error(_owner(props, WORN), data['equip_plan'])
    return 0


async def save(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        props = player.actor.properties
        if name == _FACE:
            data, slot = args
            plans = _owner(props, 'appearance').get('makeup_plan', {})
            err = _face_error(_owner(props, 'base'), plans, slot, data)
        else:
            slot, data = args
            plans = _owner(props, 'numerical_plan')
            err = _numerical_error(props, plans, slot, data)

        def store(state):
            if name == _FACE:
                state.setdefault('appearance', {}).setdefault('makeup_plan', {})[slot] = data
            else:
                state.setdefault('numerical_plan', {}).setdefault(slot, {}).update(data)
            return name.encode('ascii')

        receipt = None
        if not err and any(plans.get(slot, {}).get(k) != v for k, v in data.items()):
            receipt = await world.change_locked(player, uuid4().hex, store)
        async with movement_delivery(session):
            if receipt:
                await world.flush_owner(player)
            if name == _FACE:
                # A successful change event re-queries storage and resubmits
                # missing slots even with with_refresh=False. Never loop on
                # the same automatic initialization request.
                if receipt or err:
                    await session.reply('rpc_makeup_event_back', dict(event=name, err=err, data={}))
            else:
                await session.reply('rpc_numerical_plan_back', 'e_numerical_set_plan', err, {})
        if receipt:
            await world.app.db.delivered(receipt)
        session.log('protocol', event='personal_plan', rpc_name=name, err=err, changed=bool(receipt))


ROUTES = {name: Method(save, (2,), 'catalog') for name in (_FACE, _NUM)}
