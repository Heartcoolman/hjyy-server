"""TW 63.1.1.79 titles: ownership, wearing, custom names, unlock items and attribute sums.

Client contract: client/service/tag/tag_service.py, client/gui/controller/tag/*,
common/consts/title_consts.py and common/errcode.py. Operations edit a detached
state and return (errcode, event data). The caller commits.
"""
from collections.abc import Mapping
from functools import cache
import time
from uuid import uuid4

from hjyy.sync.schema import View
from hjyy.sync.title import blank
from . import secret_book
from .formula import graphs
from .task_items import NORMAL_BAG

ROOT = 'title'
# title_consts.E_TITLE_*. REMOVE_TITLE(2) and REEQUIP_TITLE(11) have no verified trigger.
CREATE_CUSTOM, ADD_TITLE, EQUIP, UNEQUIP = 0, 1, 3, 4
ADD_BUFF, REMOVE_BUFF, ADD_CUSTOM_GRID, ADD_EQUIP_GRID, RENAME_CUSTOM, SET_PLAY = 5, 6, 7, 8, 9, 10
# common/errcode.py ERR_*.
OK = 0
NOT_GOT, NO_TITLE = 113010, 113016
CUSTOM_NUM_LIMIT, NAME_LENGTH, NAME_INVALID = 113013, 113014, 113015
EQUIP_NUM_LIMIT, NOT_EQUIPPED = 113017, 113018
CUSTOM_GRID_LIMIT, EQUIP_GRID_LIMIT, ALREADY_EQUIPPED = 113020, 113021, 113022
# tag_page_now MAX_EQUIP_NUM / MAX_CUSTOM_NUM, tag_page_item MAX_TAG_LEN.
MAX_SLOTS, MAX_NAME = 6, 8
# title_consts.TAG_MIN_SPEED / TAG_MAX_SPEED.
MIN_SPEED, MAX_SPEED = 4, 20
# stuff_consts title item subtypes: custom slot, display slot, unlock a title.
CUSTOM_SLOT_ITEM, EQUIP_SLOT_ITEM, TITLE_ITEM = 37, 38, 39
# bag_batch_type.py:112,1678–1739 TITLE_USE_BTN. float_ui_manager:989
# falls back to stuff_func.use_stuff -> StuffService:1125 for this function.
TITLE_USE_BTN = 55


@cache
def _leaves(prefix):
    """Input names the locked player graph actually reads."""
    return frozenset(node[1][len(prefix):] for node in graphs()['player']['nodes']
                     if node[0] == 'NameExpr' and node[1].startswith(prefix))


def _now(now):
    return int(time.time()) if now is None else now


def _expired(info, now):
    return 0 < info.get('remove_time', 0) <= now


def _held(root, tid, now):
    info = root.get('title', {}).get(tid)
    return info is not None and not _expired(info, now)


def has_expired(title_state, now):
    """An owner can open the sheet between expiry and the next transaction."""
    return any(_expired(info, now) for info in title_state.get('title', {}).values())


def prune_expired(title_state, tw, now=None):
    """Drop expired titles and take them off. Return the removed ids."""
    now = _now(now)
    owned = title_state.get('title', {})
    gone = [tid for tid, info in owned.items() if _expired(info, now)]
    for tid in gone:
        del owned[tid]
    if gone:
        title_state['equip_title'] = [e for e in title_state.get('equip_title', [])
                                      if e.get('type') != 'system' or e.get('tid') not in gone]
        if title_state.get('equip_buff_tid') in gone:
            title_state['equip_buff_tid'] = ''
    return gone


def initialize(state, tw, now=None):
    """Backfill saves written before this root existed, then drop expired titles."""
    root = state.setdefault(ROOT, {})
    for key, value in blank().items():
        root.setdefault(key, value)
    prune_expired(root, tw, now)


def duration(row):
    """Seconds one grant lasts, 0 if permanent, None if limited without a table value.

    OutlookItem._set_limit_text shows a countdown only when `time` is truthy
    and takes its length from `time_relative`.
    """
    if not row.get('time'):
        return 0
    seconds = row.get('time_relative')
    return seconds if type(seconds) is int and seconds > 0 else None


def grant_title(state, tw, tid, now=None):
    """Server-side unlock. Return None when state changed, else why it did not.

    A repeated limited grant refreshes to the later expiry. No stacking rule
    was found in the client or the tables.
    """
    now = _now(now)
    row = tw.rows.get('title', {}).get(tid)
    if row is None:
        return 'unknown_title'
    seconds = duration(row)
    if seconds is None:
        return 'unknown_duration'
    root = state[ROOT]
    prune_expired(root, tw, now)
    held = root['title'].get(tid)
    if not seconds:
        if held == {}:
            return 'already_owned'
        root['title'][tid] = {}
        return None
    end = now + seconds
    if held is not None and ('remove_time' not in held or held['remove_time'] >= end):
        return 'already_owned'
    root['title'][tid] = {'remove_time': end}
    return None


def equip_title(state, tw, idx, tid, now=None):
    """TagService.title_equip_title. idx is a 0-based position in equip_title."""
    now = _now(now)
    root = state[ROOT]
    prune_expired(root, tw, now)
    custom = root['custom_title'].get(tid)
    if custom is not None:
        entry = {'tid': tid, 'type': 'custom', 'name': custom['name']}
    elif tid in root['title']:
        entry = {'tid': tid, 'type': 'system'}
    else:
        return (NOT_GOT if tid in tw.rows.get('title', {}) else NO_TITLE), {}
    worn = root['equip_title']
    if any(e.get('tid') == tid for e in worn):
        return ALREADY_EQUIPPED, {}
    if not 0 <= idx < root['equip_title_grid_num']:
        return EQUIP_NUM_LIMIT, {}
    # CustomItem sends len(equip_title) to append; TagListFloat sends an occupied slot.
    if idx < len(worn):
        worn[idx] = entry
    else:
        worn.append(entry)
    return OK, {}


def unequip_title(state, tw, idx, now=None):
    root = state[ROOT]
    prune_expired(root, tw, now)
    if not 0 <= idx < len(root['equip_title']):
        return NOT_EQUIPPED, {}
    del root['equip_title'][idx]
    return OK, {}


def _buff_row(tw, tid):
    row = tw.rows.get('title', {}).get(tid)
    number = row.get('equip_buff') if row else None
    return tw.rows.get('buffs', {}).get(f'{number}_1') if number else None


def set_equip_buff(state, tw, tid, now=None):
    now = _now(now)
    root = state[ROOT]
    prune_expired(root, tw, now)
    if tid not in root['title']:
        return (NOT_GOT if tid in tw.rows.get('title', {}) else NO_TITLE), {}
    if _buff_row(tw, tid) is None:
        return NO_TITLE, {}
    root['equip_buff_tid'] = tid
    return OK, {}


def remove_equip_buff(state, tw, now=None):
    root = state[ROOT]
    prune_expired(root, tw, now)
    if not root['equip_buff_tid']:
        return NOT_EQUIPPED, {}
    root['equip_buff_tid'] = ''
    return OK, {}


def set_play_info(state, tw, auto, speed, now=None):
    """Return errcode None for values TagPlaySet cannot produce; no error code exists."""
    if auto not in (0, 1) or not MIN_SPEED <= speed <= MAX_SPEED:
        return None, {}
    state[ROOT].update(auto=auto, speed=speed)
    return OK, {}


def _name_error(root, name, tid=None):
    # TagInputConfirm caps at 8; misc.check_unicode_st_is_chinese rejects
    # everything outside U+4E00..U+9FA5, including spaces and punctuation.
    if not 0 < len(name) <= MAX_NAME:
        return NAME_LENGTH
    if not all('\u4e00' <= char <= '\u9fa5' for char in name):
        return NAME_INVALID
    if any(other != tid and item['name'] == name for other, item in root['custom_title'].items()):
        return NAME_INVALID
    return OK


def create_custom_title(state, tw, name, now=None):
    root = state[ROOT]
    custom = root['custom_title']
    if len(custom) >= root['custom_title_grid_num']:
        return CUSTOM_NUM_LIMIT, {}
    error = _name_error(root, name)
    if error:
        return error, {}
    index = max((item['idx'] for item in custom.values()), default=-1) + 1
    # The client treats this key as opaque. The prefix cannot collide with title ids.
    tid = f'custom_{index}'
    custom[tid] = {'idx': index, 'name': name}
    return OK, {'tid': tid}


def rename_custom_title(state, tw, tid, name, now=None):
    root = state[ROOT]
    if tid not in root['custom_title']:
        return NO_TITLE, {}
    error = _name_error(root, name, tid)
    if error:
        return error, {}
    root['custom_title'][tid]['name'] = name
    for entry in root['equip_title']:
        if entry.get('tid') == tid and entry.get('type') == 'custom':
            entry['name'] = name
    # TagPageCustom._handle_refresh_custom locates the row by data.tid.
    return OK, {'tid': tid}


def title_bonuses(state, tw, now=None):
    """Sum compose_attr over every owned, unexpired title (TITLE_* formula leaves)."""
    now = _now(now)
    wanted, table, totals = _leaves('TITLE_'), tw.rows.get('title', {}), {}
    for tid, info in (state.get(ROOT) or {}).get('title', {}).items():
        if _expired(info, now):
            continue
        for key, value in (table.get(tid) or {}).get('compose_attr') or ():
            if key in wanted:
                totals[key] = totals.get(key, 0) + value
    return totals


def equip_buff_bonuses(state, tw, now=None):
    """Numeric fields of the chosen title's passive buff (BUFF_* formula leaves).

    DMG_DC and DMG_WX on some of these buffs have no BUFF_ leaf in the player
    graph and are not applied.
    """
    root = state.get(ROOT) or {}
    tid = root.get('equip_buff_tid')
    if not tid or not _held(root, tid, _now(now)):
        return {}
    wanted, totals = _leaves('BUFF_'), {}
    for key, value in (_buff_row(tw, tid) or {}).items():
        if key == 'PRO_ATK_MAIN':
            base = state['base']
            key = secret_book._pro_atk_type(tw, base['school'], base.get('old_school', 0))
        if key in wanted and type(value) in (int, float):
            totals[key] = totals.get(key, 0) + value
    return totals


def is_title_item(row):
    from .stacks import ORDINARY
    return (isinstance(row, Mapping) and row.get('type') == ORDINARY
            and row.get('subtype') in (CUSTOM_SLOT_ITEM, EQUIP_SLOT_ITEM, TITLE_ITEM))


def _apply_item(state, tw, row, now):
    """Apply one unlock item to a detached state: (errcode, event, data, gap reason)."""
    from .stacks import BAD_ITEM
    if not isinstance(state.get(ROOT), dict):
        return BAD_ITEM, None, None, 'missing_title_root'
    if state['base']['level'] < (row.get('level_require') or 0):
        return BAD_ITEM, None, None, 'level_too_low'
    if row['subtype'] == TITLE_ITEM:
        # The planning column really is spelled `tittle_id`.
        number = row.get('tittle_id')
        if type(number) is not int:
            return BAD_ITEM, None, None, 'missing_tittle_id'
        # stuff_func:2418,2428–2449,3499–3502 uses separate party actions.
        button = tw.rows['stuff_button_config'].get(row.get('click_button_config'), {})
        if button.get('button1_function') != TITLE_USE_BTN:
            return BAD_ITEM, None, None, 'unsupported_title_action'
        tid = str(number)
        if 'title' not in state[ROOT]:
            initialize(state, tw, now)
        reason = grant_title(state, tw, tid, now)
        if reason:
            return BAD_ITEM, None, None, reason
        return OK, ADD_TITLE, {'tid': tid}, None
    field, full, event = (
        ('custom_title_grid_num', CUSTOM_GRID_LIMIT, ADD_CUSTOM_GRID)
        if row['subtype'] == CUSTOM_SLOT_ITEM else
        ('equip_title_grid_num', EQUIP_GRID_LIMIT, ADD_EQUIP_GRID))
    if state[ROOT][field] >= MAX_SLOTS:
        return full, None, None, None
    state[ROOT][field] += 1
    return OK, event, {}, None


async def use_item_locked(world, player, key):
    """rpc_use_stuff for ordinary title items. Return False for every other item."""
    from .movement import movement_delivery
    from .stacks import BAD_ID, USE
    from .task_items import BAG

    props, session = player.actor.properties, player.session
    item = props.snapshot_root(NORMAL_BAG, View.OWNER).get(key)
    if not isinstance(item, Mapping):
        return False
    number = item.get('No')
    row = world.tw.rows['stuff_items'].get(number)
    if not is_title_item(row):
        return False
    draft = props.snapshot(View.STORE)
    stack = draft[NORMAL_BAG].get(key)
    if (not isinstance(stack, Mapping) or key in draft.get(BAG, {}) or stack.get('No') != number
            or type(stack.get('wrap_count')) is not int or stack['wrap_count'] < 1):
        async with movement_delivery(session):
            await session.reply('rpc_stuff_operation_back', USE, BAD_ID, {'No': number})
        return True
    error, event, data, gap = _apply_item(draft, world.tw, row, _now(None))
    if error:
        # Refused items stay in the bag.
        if gap:
            session.app.gaps.record('title', 'rpc_use_stuff', gap, session=session)
        async with movement_delivery(session):
            await session.reply('rpc_stuff_operation_back', USE, error, {'No': number})
        return True

    def apply(state):
        state[ROOT] = draft[ROOT]
        stack = state[NORMAL_BAG][key]
        if stack['wrap_count'] > 1:
            stack['wrap_count'] -= 1
        else:
            del state[NORMAL_BAG][key]
        return b'use_title'

    receipt = await world.change_locked(player, uuid4().hex, apply)
    async with movement_delivery(session):
        await world.flush_owner(player)
        await session.reply('title_do_event', dict(event=event, errcode=OK, data=data))
        await session.reply('rpc_stuff_operation_back', USE, OK, {'No': number})
    await world.app.db.delivered(receipt)
    return True
