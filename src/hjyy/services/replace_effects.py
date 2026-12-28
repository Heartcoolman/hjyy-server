"""TW 63.1.1.79 skill, cliff and meditation effects. server-only draft.

stuff_items.effect_change contains (effect, school) pairs. The wardrobe in
clothes3/texiao_content_handler:393,484,675,879–943 selects by school and
sends the effect ID, not the source item. replace_effects.sid is school_ID.
avatar/replace_effect:16–41,83–89 uses inclusive expiry and extends from
max(now, last_ts). effect_time is hours (204012 also has add_time_num=30).
replace_effect/replace_effect:45–60 reads equip_no, fly_no and decimal keys
in effects with category_sub=11. Only the equipped slots are public.
"""
import time
from uuid import uuid4

from hjyy.sync.replace_effects import ROOT
from hjyy.sync.schema import View
from . import p8_achieve_book
from .movement import movement_delivery
from .stacks import BAD_ITEM, USE
from .tables import positive
from .task_items import NORMAL_BAG, item_entries

# common/errcode and common/consts/stuff_consts.
NOT_UNLOCKED, PERMANENT, SCHOOL, LEVEL = 35001, 126015, 105079, 109053
SLOTS = {3: 'equip_no', 12: 'fly_no', 11: 'effects'}

# TW 63.1.1.79 only. client_in_audit joins replace_effects.name to
# effects.effect_path and resource.repository (228 distinct absent paths).
# This is a school × effect veto, not a ban on the underlying stuff_items.
# In particular 10_1/4/7 lack GY/.../skill_d_02 for 1001013/1001014.
MISSING_PATHS = {
    1: {18, 20, 21, 23, 29},
    2: {17, 18, 20, 21, 23, 29},
    3: {16},
    5: {17, 18, 20, 21, 23, 29},
    6: {18, 20, 21, 23, 29},
    7: {5, 6, 8, 9, 12, 15, 18, 20, 21, 23, 29},
    8: {4, 9, 11, 12, 15, 16, 17, 23},
    10: {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 15, 16, 17, 18, 20, 21, 23, 29},
}
# replace_model_effects[7152_*,7153_*].change_model_id=6185 exists only
# in magic_model, not model. Keep this independent of the particle paths.
MISSING_MODELS = {10: {2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 16, 17, 18, 21, 29}}


def _slot(tw, school, no, bag=()):
    if not positive(no) or school not in tw.rows['replace_effects_school_skill']:
        return None
    row = tw.rows['replace_effects'].get(f'{school}_{no}', {})
    if row.get('school') == school and row.get('id') == no and row.get('display'):
        blocked = MISSING_PATHS.get(school, set()) | MISSING_MODELS.get(school, set())
        # ReplaceEffectService:79–103,161–186 picks from available category 3
        # entries in the owner's bag. The server cannot filter a client-side draw.
        if no in blocked or row.get('random_effect_if') and not blocked.isdisjoint(bag):
            return None
        return SLOTS.get(row.get('category_sub'))


def _entitled(bag, no):
    # avatar/replace_effect:16–29 defaults a missing expiry to 1, not 0
    # (permanent). Preserve incomplete rows for recovery, never renew or wear.
    return no in bag and bag[no].get('ID') == no and 'expire_ts' in bag[no]


def initialize(data, tw, now):
    """Login migration and expiry. Keep an expired timed item out of every slot."""
    changed = ROOT not in data
    root = data.setdefault(ROOT, {})
    for name, default in (('equip_no', 0), ('fly_no', 0), ('effects', {}), ('bag', {}), ('freeze_bag', {})):
        if name not in root:
            root[name] = default
            changed = True
    school = data['base'].get('school')
    bag = root['bag']
    for no, item in tuple(bag.items()):
        if 'expire_ts' in item and 0 < item['expire_ts'] < now:
            del bag[no]
            changed = True

    def valid(no, slot):
        return (_entitled(bag, no) and no not in root['freeze_bag']
                and _slot(tw, school, no, bag) == slot)

    for slot in ('equip_no', 'fly_no'):
        if root[slot] and not valid(root[slot], slot):
            root[slot] = 0
            changed = True
    for key, category in tuple(root['effects'].items()):
        if category != 11 or not key.isdecimal() or not valid(int(key), 'effects'):
            del root['effects'][key]
            changed = True
    return changed


def check_item(data, tw, item, *, buying=False, count=1):
    """Resolve a template and refuse an unconsumable duplicate before charging."""
    school = data['base'].get('school')
    if data['base'].get('level', 1) < item.get('level_require', 1):
        return LEVEL, None
    matches = [n for n, s in item['effect_change'] if s == school]
    root = data.get(ROOT, {})
    bag = root.get('bag', {})
    if len(matches) != 1 or not _slot(tw, school, matches[0], bag):
        return SCHOOL, None
    no = matches[0]
    if no in root.get('freeze_bag', {}) or no in bag and not _entitled(bag, no):
        return NOT_UNLOCKED, None
    if no in bag and bag[no]['expire_ts'] <= 0:
        return PERMANENT, None
    if buying:
        if count != 1 and not item['effect_time']:
            return PERMANENT, None
        for _, stack in item_entries(data.get(NORMAL_BAG, {})):
            other = tw.rows['stuff_items'].get(stack['No'], {})
            if (no, school) in other.get('effect_change', ()) and not other['effect_time']:
                return PERMANENT, None
    return 0, no


def activate(data, tw, key, now):
    stack = data[NORMAL_BAG].get(key)
    item = tw.rows['stuff_items'].get(stack['No']) if stack else None
    if not item or not item.get('effect_change') or stack.get('lock') or stack.get('is_lock'):
        return BAD_ITEM, []
    code, no = check_item(data, tw, item)
    if code:
        return code, []
    initialize(data, tw, now)
    bag = data[ROOT]['bag']
    old = bag.get(no, {}).get('expire_ts', 1)
    duration = item['effect_time'] * 3600
    end = max(now, old) + duration if duration > 0 else 0
    bag[no] = dict(ID=no, expire_ts=end, ts=now)
    if stack['wrap_count'] == 1:
        del data[NORMAL_BAG][key]
    else:
        stack['wrap_count'] -= 1
    return 0, [] if end else p8_achieve_book.recalculate_yayun(data, tw)


def equip(data, tw, no, remove, now):
    initialize(data, tw, now)
    root = data[ROOT]
    slot = _slot(tw, data['base'].get('school'), no, root['bag'])
    if not slot or not _entitled(root['bag'], no) or no in root['freeze_bag']:
        return NOT_UNLOCKED
    if slot == 'effects':
        if remove:
            root[slot].pop(str(no), None)
        else:
            root[slot] = {str(no): 11}
    elif not remove or root[slot] == no:
        root[slot] = 0 if remove else no
    return 0


async def use_item_locked(world, player, key):
    """imp_outfits.rpc_use_stuff hands off one ID under the character lock."""
    props, session = player.actor.properties, player.session
    stack = props.snapshot_root(NORMAL_BAG, View.OWNER).get(key)
    if not stack or not world.tw.get('stuff_items', stack['No']).get('effect_change'):
        return False
    draft = props.snapshot(View.STORE)
    code, notices = activate(draft, world.tw, key, int(time.time()))
    if not code:
        def apply(state):
            state[ROOT] = draft[ROOT]
            if 'yayun_achieve' in draft:
                state['yayun_achieve'] = draft['yayun_achieve']
            if key in draft[NORMAL_BAG]:
                state[NORMAL_BAG][key]['wrap_count'] = draft[NORMAL_BAG][key]['wrap_count']
            else:
                del state[NORMAL_BAG][key]
            return b'replace_effect_use'

        receipt = await world.change_locked(player, uuid4().hex, apply)
    async with movement_delivery(session):
        if not code:
            await world.flush_owner(player)
        await session.reply('rpc_stuff_operation_back', USE, code, {'No': stack['No']})
        for notice in notices:
            await session.reply(*notice)
    if not code:
        await world.app.db.delivered(receipt)
    return True


async def expire_locked(world, player, now):
    props = player.actor.properties
    if not props.has_root(ROOT) or not any(
            0 < item.get('expire_ts', 0) < now for item in props.snapshot_root(ROOT, View.OWNER)['bag'].values()):
        return

    def apply(state):
        initialize(state, world.tw, now)
        return b'replace_effect_expire'

    receipt = await world.change_locked(player, uuid4().hex, apply)
    await world.app.db.delivered(receipt)
