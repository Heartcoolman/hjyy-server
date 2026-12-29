"""TW 63.1.1.79 secret-item use. Unlock is durable and private to its owner."""
import time
from uuid import uuid4

from hjyy.sync.schema import View
from .movement import movement_delivery
from .stacks import BAD_ID, BAD_ITEM, OK, USE
from .task_items import BAG, NORMAL_BAG

ROOT = 'tianjimilu'
UNLOCKED = 'news_unlocked'
FORBIDDEN = 6
ALREADY_UNLOCKED = FORBIDDEN


def unlock_item(state, tw, key, now):
    """Preflight and mutate one detached draft; never consumes on a rejected unlock."""
    bag = state.get(NORMAL_BAG, {})
    if (type(key) is not str or key == 'capacity' or type(bag) is not dict
            or key not in bag or key in state.get(BAG, {})):
        return BAD_ID, None, None
    entry = bag[key]
    if (type(entry) is not dict or type(entry.get('wrap_count')) is not int
            or entry['wrap_count'] < 1):
        return BAD_ID, None, None
    item_no = entry.get('No')
    if type(item_no) is not int:
        return BAD_ITEM, None, None
    row = tw.rows.get('tianjimilu_miwen_stuff', {}).get(item_no)
    if not row:
        return BAD_ITEM, None, None
    if row.get('no') != item_no:
        return BAD_ITEM, item_no, None
    secret_id = row.get('secret_id')
    if type(secret_id) is not int:
        return BAD_ITEM, item_no, None
    base = tw.rows.get('tianjimilu_miwen_base', {}).get(secret_id)
    category = base.get('type_1') if base else None
    if (not base or base.get('id') != secret_id or type(category) is not int
            or base.get('secret_item_id', item_no) != item_no
            or category not in (2, 3)):
        return BAD_ITEM, item_no, secret_id
    root = state.get(ROOT, {})
    unlocked = root.get(UNLOCKED, {}) if type(root) is dict else None
    unlocked_map = unlocked.get(category, {}) if type(unlocked) is dict else None
    if type(unlocked_map) is not dict:
        return BAD_ITEM, item_no, secret_id
    if secret_id in unlocked_map:
        # TianjimiluService:397 checks membership; an unlocked secret never
        # consumes a second copy of its item.
        return FORBIDDEN, item_no, secret_id
    if type(now) is not int or now <= 0:
        return BAD_ID, item_no, secret_id
    entry['wrap_count'] -= 1
    if not entry['wrap_count']:
        del bag[key]
    state.setdefault(ROOT, {}).setdefault(UNLOCKED, {}).setdefault(category, {})[secret_id] = now
    return OK, item_no, secret_id


async def use_locked(world, player, key):
    """Consume and unlock one miwen item; return False for other handlers."""
    props, session = player.actor.properties, player.session
    if type(key) is not str:
        return False
    item = props.snapshot_root(NORMAL_BAG, View.OWNER).get(key)
    if (not item or type(item) is not dict
            or item.get('No') not in world.tw.rows['tianjimilu_miwen_stuff']):
        return False
    draft = props.snapshot(View.STORE)
    err, item_no, secret_id = unlock_item(draft, world.tw, key, int(time.time()))
    if err == OK:
        def apply(state):
            state[ROOT] = draft[ROOT]
            if key in draft[NORMAL_BAG]:
                state[NORMAL_BAG][key]['wrap_count'] = draft[NORMAL_BAG][key]['wrap_count']
            else:
                del state[NORMAL_BAG][key]
            return b'use_miwen'

        receipt = await world.change_locked(player, uuid4().hex, apply)
    async with movement_delivery(session):
        if err == OK:
            await world.flush_owner(player)
        number = item_no if item_no is not None else item['No']
        await session.reply('rpc_stuff_operation_back', USE, err, {'No': number})
    if err == OK:
        await world.app.db.delivered(receipt)
    return True
