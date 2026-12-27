"""TW ordinary-bag boxes, gift packs and money bags. All edits use the character lock."""
from collections.abc import Mapping
from dataclasses import dataclass
import random
from random import randint
import time
from uuid import uuid4

from hjyy.sync.b1_bag_daily import LOCAL
from hjyy.sync.live import FieldError
from hjyy.sync.p10_inventory import STACK_TABS
from hjyy.sync.schema import View
from . import title as title_service
from .bag_disposal import grant_reward
from .chapter import instance_key
from .item_routing import destination
from .mail import MailError, normalize_reward
from .movement import movement_delivery
from .stacks import BAD_COUNT, BAD_ID, BAD_INPUT, BAD_ITEM, OK, USE
from .tables import TableError, positive
from .task_items import BAG, NORMAL_BAG

# common/errcode.py: ERR_BAG_TOO_FULL.
FULL = 30
# common/consts/money_consts.py: TYPE_SILVER, TYPE_GOLD.
_SILVER, _GOLD = 2, 3
_ORIGINAL_RANDINT = randint


def _randint(low, high):
    # Keep the module-local name patchable while also honoring random.randint patches.
    if randint is not _ORIGINAL_RANDINT:
        return randint(low, high)
    return random.randint(low, high)


def _normalize_item_no(tw, number):
    tables = ('stuff_items', 'equips', 'task_stuffs')
    if any(number in tw.rows.get(table, {}) for table in tables):
        return number
    if number > 10_000_000:
        base = number - 10_000_000
        if any(base in tw.rows.get(table, {}) for table in tables):
            return base
    return number


def _add_stuff(stuffs, number, count):
    if type(number) is not int or number < 0 or type(count) is not int or count < 0:
        raise MailError('invalid box entry')
    if number and count:
        # Retain the bound ID (misc.py:43). mail.grant_item splits it at delivery.
        stuffs[number] = stuffs.get(number, 0) + count


def _add_token(tokens, token, amount):
    if type(token) is not int or token < 0 or type(amount) is not int or amount < 0:
        raise MailError('invalid currency entry')
    if amount:
        tokens[token] = tokens.get(token, 0) + amount


# TW 63.1.1.79 rewards[94301] gives 516001, NOT the contents of that
# box. stuff_items[516001].item_box -> rewards[93001]: blackcoin=(41,41),
# gold=(301,301), gamescore=((1126,22,22),). fixed_rewards_display holds
# icon references, never item grants. money_consts.py and reward_pack.py
# represent currencies as token pairs and exp as its own scalar.
# SERVER_DRAFT_POLICY: extra_reward_list is the aggregate of the numbered
# columns. Roll each matching group once, with independent weighted pools.
# Unsupported conditional or side-effect columns stop ordinary box opening.
_BOX_KEYS = frozenset((
    'id', 'source_no', 'skip', 'is_random', 'fixed_stuff', 'random_stuff_list',
    'gold', 'silver', 'blackcoin', 'diamond', 'gamescore', 'exp', 'exp_mode', 'exp_id', 'sub_reward_list',
    'extra_reward_list', 'reward_level_limit', 'reward_display_type', 'performance_type',
    'fixed_rewards_display', 'random_rewards_display', 'paomadeng_stuff_no',
    'paomadeng_no', 'notice_id', 'if_festival_show',
    *(f'{key}_{i}' for i in range(1, 6) for key in ('extra_reward_list', 'reward_level_limit'))))
_CURRENCY = {'diamond': 0, 'blackcoin': 1, 'silver': _SILVER, 'gold': _GOLD}


def _roll_range(pair):
    low, high = pair
    if type(low) is not int or type(high) is not int or not 0 <= low <= high:
        raise ValueError('invalid reward range')
    return low if low == high else _randint(low, high)


def _pick(pool):
    if not pool or any(type(entry[-1]) is not int or entry[-1] < 0 for entry in pool):
        raise ValueError('invalid reward weight')
    total = sum(entry[-1] for entry in pool)
    if not total:
        raise ValueError('empty reward pool')
    pick = _randint(1, total) if len(pool) > 1 else 1
    for entry in pool:
        pick -= entry[-1]
        if pick <= 0:
            return entry
    raise ValueError('invalid roll')


@dataclass(slots=True)
class _BoxRoll:
    daily_exp: int = 0


def _experience(tw, reward, level, roll):
    # reward_pack:1094–1099,1223–1230. exp_mode selects add_exp instead
    # of add_richang_exp. It is neither a multiplier nor a curve ID.
    mode = reward.get('exp_mode', 0)
    if type(mode) is not int or mode < 0:
        raise MailError('invalid experience mode')
    amount = _roll_range(reward['exp']) if 'exp' in reward else 0
    if level is not None and 'exp_id' in reward:
        # The client-side preview at :1183 uses the ID itself. The server
        # branch needs reward_exp[(id, level)]. No such curve in 63.1.1.79
        # MTableReader/HD manifest or module index. Never pay just the gold.
        curve = reward['exp_id']
        if not positive(curve) or not positive(level):
            raise MailError('invalid experience curve')
        value = tw.get('reward_exp', (curve, level)).get('value')
        if not positive(value):
            raise MailError('invalid experience amount')
        amount += value
    if not mode and roll is not None:
        roll.daily_exp += amount
    return amount


def _roll_once(tw, reward, stuffs, tokens, level, depth=0, *, roll=None):
    if depth > 4 or reward.get('choose_reward_id'):
        raise ValueError('nested or unselected reward')
    if level is not None and set(reward) - _BOX_KEYS:
        raise ValueError('unresolved reward columns')
    for number, low, high in reward.get('fixed_stuff', ()):
        _add_stuff(stuffs, number, _roll_range((low, high)))
    for pool in reward.get('random_stuff_list', ()):
        number, count, _ = _pick(pool)
        _add_stuff(stuffs, number, count)
    for field, token in _CURRENCY.items():
        if field in reward:
            _add_token(tokens, token, _roll_range(reward[field]))
    for token, low, high in reward.get('gamescore', ()):
        _add_token(tokens, token, _roll_range((low, high)))
    exp = _experience(tw, reward, level, roll)
    children = []
    if level is not None:
        extras = reward.get('extra_reward_list', ())
        limits = reward.get('reward_level_limit', ())
        if len(limits) != len(extras):
            raise ValueError('unpaired reward level ranges')
        for (low, high), group in zip(limits, extras):
            if low <= level <= high:
                children.extend(group)
    for pool in reward.get('sub_reward_list', ()):
        child, _ = _pick(pool)
        if child:
            children.append(child)
    for child in children:
        row = tw.get('rewards', child)
        if row.get('id') != child:
            raise ValueError('wrong child reward')
        exp += _roll_once(tw, row, stuffs, tokens, level, depth + 1, roll=roll)
    return exp


def _payload(stuffs, tokens, exp=0):
    payload = {}
    if stuffs:
        payload['stuffs'] = [[number, count] for number, count in sorted(stuffs.items())]
    if tokens:
        payload['tokens'] = [[token, amount] for token, amount in sorted(tokens.items())]
    if exp:
        payload['exp'] = exp
    return payload


def roll_reward(tw, reward, count, *, level=None, roll=None):
    """Roll a rewards row. Existing callers without level own conditional extras."""
    stuffs, tokens = {}, {}
    exp = sum(_roll_once(tw, reward, stuffs, tokens, level, roll=roll) for _ in range(count))
    return _payload(stuffs, tokens, exp)


def combine(packs):
    """One canonical RewardPack, retaining distinct bound and unbound numbers."""
    stuffs, tokens, exp = {}, {}, 0
    for pack in packs:
        if not pack:
            raise MailError('empty reward')
        for key, target in (('stuffs', stuffs), ('tokens', tokens)):
            for number, value in pack.get(key, ()):
                target[number] = target.get(number, 0) + value
        exp += pack.get('exp', 0)
    return _payload(stuffs, tokens, exp)


# Plain boxes can live on another tab (e.g. 301186 or 506536). Never
# use the tab name supplied by a client to select a stack.
BOX_BAGS = (NORMAL_BAG, *(root for root, _ in STACK_TABS.values()))


def _deduct(state, key, item_no, count, *, root=NORMAL_BAG):
    bag = state.get(root)
    stack = bag.get(key) if isinstance(bag, dict) else None
    if (not isinstance(stack, Mapping) or stack.get('No') != item_no
            or type(stack.get('wrap_count')) is not int or stack['wrap_count'] < count):
        raise FieldError((root,), 'invalid_stack')
    if stack['wrap_count'] == count:
        del bag[key]
    else:
        stack['wrap_count'] -= count


def _reward_error(exc):
    if isinstance(exc, FieldError):
        return FULL if exc.reason in ('bag_full', 'over_limit') else BAD_ITEM
    return BAD_ITEM


def _box_row(tw, item_no):
    row = tw.rows['stuff_items'].get(item_no)
    if not isinstance(row, Mapping):
        return None, None
    box_id = row.get('item_box')
    if not box_id:
        return row, None
    reward = tw.rows['rewards'].get(box_id)
    if not isinstance(reward, Mapping) or reward.get('id') != box_id:
        return row, None
    return row, reward


def _use_operation(session):
    # SERVER_DRAFT_POLICY: reuse a transport-frame receipt on redelivery,
    # preserving the existing isolated-session fallback.
    frame = getattr(session, 'frame_number', 0)
    if frame > 0 and getattr(session, 'session_id', None):
        return f'p10items.single.{session.session_id}.{frame}'
    return uuid4().hex


async def _reply_error(session, err, item_no):
    async with movement_delivery(session):
        await session.reply('rpc_stuff_operation_back', USE, err,
                            {'No': item_no} if type(item_no) is int else {})
    return err


async def _reply_success(world, player, session, item_no, receipt):
    async with movement_delivery(session):
        await world.flush_owner(player)
        await session.reply('rpc_stuff_operation_back', USE, OK, {'No': item_no})
    await world.app.db.delivered(receipt)
    return OK


async def use_new_attr_locked(world, player, key, number):
    """Use the owner's 博山明玉. The mail-sent flag is not an activation."""
    rule = world.tw.rows.get('new_attr_unlock', {}).get(1)
    if not rule or rule['item'] != number:
        return False
    session, props = player.session, player.actor.properties
    item = world.tw.get('stuff_items', number)
    effect = world.tw.rows['buffs'].get(f"{item.get('buff_no')}_1")
    if props.snapshot_root('base', View.OWNER)['level'] < rule['level']:
        await _reply_error(session, 112006, number)
        return True
    if (not effect or effect.get('DMG_DC_FIRST') != 1
            or props.snapshot_root('attr', View.STORE).get('DMG_DC_FIRST')):
        await _reply_error(session, BAD_ITEM, number)
        return True

    def activate(draft):
        _deduct(draft, key, number, 1)
        draft['attr']['DMG_DC_FIRST'] = effect['DMG_DC_FIRST']
        return b'use_new_attr'

    receipt = await world.change_locked(player, uuid4().hex, activate)
    async with movement_delivery(session):
        await world.flush_owner(player)
        # CharacterPropertyBase._on_stuff_event:653 checks that the lock is
        # still visible before playing its animation. Refresh the cache next.
        await session.reply('rpc_stuff_operation_back', USE, OK, {'No': number})
        flags = dict.fromkeys(('DMG_DC_FIRST', 'IS_DMG_DC'), effect['DMG_DC_FIRST'])
        await session.reply('rpc_get_attr_back', flags)
        # A later equipment delta must not replay this activation from an
        # older query cache. Do not subscribe the viewer to new fields here.
        panel = player.view.attribute_panel
        if panel is not None:
            panel.attrs.update((k, flags[k]) for k in flags if k in panel.attrs)
    await world.app.db.delivered(receipt)
    return True


def _owner_item(props, key):
    if type(key) is bytes:
        key = instance_key(key)
    if type(key) is not str:
        return None, None
    try:
        bag = props.snapshot_root(NORMAL_BAG, View.OWNER)
    except KeyError:
        bag = None
    item = bag.get(key) if isinstance(bag, dict) else None
    if not isinstance(item, Mapping):
        return key, None
    return key, item


def box_item(props, key):
    key, item = _owner_item(props, key)
    if key is not None and item is None:
        for root in BOX_BAGS[1:]:
            if props.has_root(root):
                item = props.snapshot_root(root, View.STORE).get(key)
                if isinstance(item, Mapping):
                    return key, item
    return key, item


def _related_boxes(tw, row):
    box_ids = row.get('related_box_num')
    if (not isinstance(box_ids, (tuple, list)) or not box_ids
            or any(type(bid) is not int or bid <= 0 for bid in box_ids)):
        return None, None
    raw_weights = row.get('related_box_weight')
    if raw_weights is None:
        weights = (1,) * len(box_ids)
    elif (isinstance(raw_weights, (tuple, list)) and len(raw_weights) == len(box_ids)
          and all(type(w) is int and w >= 0 for w in raw_weights) and sum(raw_weights) > 0):
        weights = raw_weights
    else:
        return None, None
    rewards = []
    for bid in box_ids:
        reward = tw.rows['rewards'].get(bid)
        if not isinstance(reward, Mapping) or reward.get('id') != bid or reward.get('choose_reward_id'):
            return None, None
        rewards.append(reward)
    return rewards, weights


def box_reward(tw, row, count, level, *, roll=None):
    """Use either the direct item_box or its related_box_num alternative once."""
    if not positive(count) or not positive(level):
        raise MailError('invalid box quantity or level')
    if row.get('item_box'):
        _, reward = _box_row(tw, row['no'])
        if not reward:
            raise MailError('unknown box')
        result = roll_reward(tw, reward, count, level=level, roll=roll)
    else:
        rewards, weights = _related_boxes(tw, row)
        if rewards is None:
            raise MailError('unknown related box')
        pool = tuple(zip(rewards, weights))
        stuffs, tokens, exp = {}, {}, 0
        for _ in range(count):
            reward, _ = _pick(pool)
            exp += _roll_once(tw, reward, stuffs, tokens, level, roll=roll)
        result = _payload(stuffs, tokens, exp)
    if not result:
        raise MailError('empty box')
    return normalize_reward(tw, result, catalog_tokens=True)


def _clear_boxes(tw):
    """Only direct one_time_bonus -> fixed_stuff -> item_box links."""
    from .dungeon import formal_scenes
    from .tw_data import generation_index

    def build():
        boxes = {}
        for scene in formal_scenes(tw):
            rid = tw.rows.get('fuben_rewards', {}).get(scene, {}).get('one_time_bonus')
            parent = tw.rows['rewards'].get(rid)
            if not parent or parent.get('id') != rid:
                continue
            for no, low, high in parent.get('fixed_stuff', ()):
                row = tw.rows['stuff_items'].get(no)
                if low == high == 1 and row and row.get('no') == no and row.get('item_box'):
                    boxes[no] = row['item_box']
        return boxes

    return generation_index(tw, 'consumables.first_clear', None, build)


@dataclass(frozen=True, slots=True)
class BoxAward:
    reward: dict
    character: dict
    daily_exp: int = 0

    def apply(self, world, state):
        from hjyy.sync import p8_mingge
        values = dict(state.get('character', {}).get('character_values', {}))
        for no, amount in self.character.items():
            # avatar/character.CharacterProp uses character_attr IDs. Direct
            # awards never spend or increase the player's allocated points.
            row = world.tw.get('character_attr', no)
            former = values.get(no, 0)
            if (row.get('id') != no or row.get('type') != 1 or type(former) is not int
                    or not row['down_limit'] <= former <= row['up_limit']):
                raise MailError('invalid box character attribute')
            values[no] = min(row['up_limit'], former + amount)
        reward = self.reward
        if self.daily_exp:
            # PlayerBase:28–35, schedule2_main:48–50,588–596. The existing
            # catalog has no today_richang_exp wire field. Track box XP in
            # the private daily ledger only. No catch-up bonus is inferred.
            base = state['base']
            earned = state.get(LOCAL, {}).get('events', {}).get('today_richang_exp', 0)
            limit = world.tw.get('player_max_exp', base['level'])['routine_exp_max_init']
            limit += base.get('today_max_server_exp', 0)
            daily = min(self.daily_exp, max(0, limit - earned))
            total = self.reward['exp'] - self.daily_exp + daily
            if not total and not self.reward.keys() - {'exp'}:
                raise MailError('daily box experience exhausted')
            reward = dict(self.reward, exp=total)
            previous = base['exp']
        grant_reward(world, state, reward)
        if self.daily_exp and LOCAL in state:
            # Realm and 129 seals still apply through mail.apply_reward.
            credited = min(daily, max(0, state['base']['exp'] - previous - (total - daily)))
            if credited:
                state[LOCAL].setdefault('events', {})['today_richang_exp'] = earned + credited
        if self.character:
            p8_mingge.restore(state)
            state['character']['character_values'] = values


def inventory_boxes(tw, selections, level, player):
    """Pre-roll once before debit, shared by single-stack and batch C2S."""
    from . import battle_effects
    boxes = _clear_boxes(tw)
    packs, attrs = [], {}
    roll = _BoxRoll()
    for row, count in selections:
        no = row.get('no')
        if no not in boxes:
            packs.append(box_reward(tw, row, count, level, roll=roll))
            continue
        item, reward = _box_row(tw, no)
        if item is not row or not reward or reward['id'] != boxes[no]:
            raise MailError('invalid first clear box binding')
        base = dict(reward)
        # reward_pack.py:433–438,1148–1153 uses max for the apprenticeship
        # modifier, not an increment to mentor points. None of the 58 rows
        # reachable from these boxes grant experience or mentorship points.
        flag = base.pop('mentorship_exp', None)
        if type(flag) is not int or flag != 1 or 'exp' in base:
            raise MailError('unsupported mentorship condition')
        # GuiRewardHandler._check_stuff_for_score:958–978 maps the awarded
        # item to an iOS rating prompt. It is never an item grant.
        stars = base.pop('IOS_star_no', ())
        rated = base.pop('IOS_star_stuff_no', ())
        if len(stars) != len(rated) or any(type(v) is not int or v <= 0 for v in (*stars, *rated)):
            raise MailError('invalid rating configuration')
        # RewardPack.add_reward:1123–1128 adds each matching sub-reward
        # once per draw. Only live server effects can authorize a bonus.
        conditional = base.pop('buff_reward', ())
        extra = []
        if conditional:
            if player is None:
                raise MailError('missing buff owner')
            active = battle_effects.active(player.combat.effects, time.time(), player.actor.body.spaceno,
                                           battle=player.combat.in_battle, death=player.combat.dead)
            for buff, child in conditional:
                bonus = tw.get('rewards', child)
                if (not tw.rows['buffs'].get(f'{buff}_1') or bonus.get('id') != child
                        or set(bonus) - _BOX_KEYS):
                    raise MailError('invalid first clear bonus')
                if buff in active:
                    extra.append(child)
        # RewardPack.add_reward:1030–1042 and parse_random_stuff:1595–1620.
        # Both columns award the base character attribute. No unverified
        # identity multiplier is inferred. ID zero denotes an empty draw.
        fixed = base.pop('zhijie_zengjia_guding_xingge', ())
        pools = base.pop('random_char_list', ())
        stuffs, tokens = {}, {}
        for _ in range(count):
            if _roll_once(tw, base, stuffs, tokens, level):
                raise MailError('unexpected first clear experience')
            for child in extra:
                if _roll_once(tw, tw.get('rewards', child), stuffs, tokens, level, 1):
                    raise MailError('unexpected conditional experience')
            for attr, amount in (*fixed, *(_pick(pool)[:2] for pool in pools)):
                if type(attr) is not int or attr < 0 or type(amount) is not int or amount <= 0:
                    raise MailError('invalid character award')
                if attr:
                    attrs[attr] = attrs.get(attr, 0) + amount
        packs.append(_payload(stuffs, tokens))
    return BoxAward(combine(packs), attrs, roll.daily_exp)


async def use_box_locked(world, player, key, count=1):
    """Open an ordinary box/money bag (item_box or related_box_num). Return False if neither."""
    props, session = player.actor.properties, player.session
    key, item = box_item(props, key)
    if not isinstance(item, Mapping):
        return False
    item_no = item.get('No')
    festivals = getattr(world, 'festivals', None)
    if festivals and await festivals.use_box_locked(player, key, item_no, count):
        return True
    row, reward = _box_row(world.tw, item_no)
    if row is None or (not row.get('item_box') and not row.get('related_box_num')):
        return False
    draft = props.snapshot(View.STORE)
    root = destination(world.tw, item_no)
    bag = draft.get(root)
    entry = bag.get(key) if isinstance(bag, dict) and type(key) is str else None
    if (not isinstance(entry, Mapping) or key == 'capacity' or key in draft.get(BAG, {})
            or entry.get('No') != item_no):
        await _reply_error(session, BAD_ID, item_no)
        return True
    if type(count) is not int or count <= 0 or count > entry.get('wrap_count', 0):
        await _reply_error(session, BAD_COUNT, item_no)
        return True
    if count > row.get('maxopen_limit', count):
        await _reply_error(session, BAD_COUNT, item_no)
        return True
    if not _level_ok(draft, row):
        await _reply_error(session, 112006, item_no)  # ERR_LACK_LEVEL
        return True
    try:
        award = inventory_boxes(world.tw, [(row, count)], draft['base']['level'], player)
    except (TypeError, ValueError):
        await _reply_error(session, BAD_ITEM, item_no)
        return True
    try:
        _deduct(draft, key, item_no, count, root=root)
        award.apply(world, draft)
    except (FieldError, MailError, TableError) as exc:
        await _reply_error(session, _reward_error(exc), item_no)
        return True

    def apply(state):
        _deduct(state, key, item_no, count, root=root)
        award.apply(world, state)
        return b'use_box'

    receipt = await world.change_locked(player, _use_operation(session), apply)
    await _reply_success(world, player, session, item_no, receipt)
    return True


async def use_choose_locked(world, player, key, count, choose):
    """Open a choose-reward box on a detached draft, then commit the chosen grants."""
    props, session = player.actor.properties, player.session
    key, item = box_item(props, key)
    if not isinstance(item, Mapping):
        return await _reply_error(session, BAD_ID, None)
    item_no = item.get('No')
    draft = props.snapshot(View.STORE)
    root = destination(world.tw, item_no)
    bag = draft.get(root)
    entry = bag.get(key) if isinstance(bag, dict) and type(key) is str else None
    if (not isinstance(entry, Mapping) or key == 'capacity' or key in draft.get(BAG, {})
            or entry.get('No') != item_no):
        return await _reply_error(session, BAD_ID, item_no)
    if type(count) is not int or count <= 0 or count > entry.get('wrap_count', 0):
        return await _reply_error(session, BAD_COUNT, item_no)
    row, reward = _box_row(world.tw, item_no)
    if row and count > row.get('maxopen_limit', count):
        return await _reply_error(session, BAD_COUNT, item_no)
    if row and not _level_ok(draft, row):
        return await _reply_error(session, 112006, item_no)
    choose_ids = reward.get('choose_reward_id') if isinstance(reward, Mapping) else None
    if (not isinstance(choose_ids, (tuple, list)) or not choose_ids
            or any(type(cid) is not int or cid <= 0 for cid in choose_ids)):
        return await _reply_error(session, BAD_ITEM, item_no)
    children = []
    for cid in choose_ids:
        child = world.tw.rows['rewards'].get(cid)
        if not isinstance(child, Mapping) or child.get('id') != cid:
            return await _reply_error(session, BAD_ITEM, item_no)
        children.append(child)
    if type(choose) is not dict:
        return await _reply_error(session, BAD_INPUT, item_no)
    total = 0
    picks = []
    for index, pick in choose.items():
        if type(index) is not int or not 0 <= index < len(children):
            return await _reply_error(session, BAD_INPUT, item_no)
        if type(pick) is not int or pick <= 0:
            return await _reply_error(session, BAD_INPUT, item_no)
        picks.append((children[index], pick))
        total += pick
    if total != count:
        return await _reply_error(session, BAD_INPUT, item_no)
    try:
        roll = _BoxRoll()
        payload = combine(roll_reward(world.tw, child, pick, level=draft['base']['level'], roll=roll)
                          for child, pick in picks)
        award = BoxAward(normalize_reward(world.tw, payload, catalog_tokens=True), {}, roll.daily_exp)
    except (TypeError, ValueError):
        return await _reply_error(session, BAD_ITEM, item_no)
    try:
        _deduct(draft, key, item_no, count, root=root)
        award.apply(world, draft)
    except (FieldError, MailError, TableError) as exc:
        return await _reply_error(session, _reward_error(exc), item_no)

    def apply(state):
        _deduct(state, key, item_no, count, root=root)
        award.apply(world, state)
        return b'use_choose_reward'

    receipt = await world.change_locked(player, _use_operation(session), apply)
    return await _reply_success(world, player, session, item_no, receipt)


use_choose_reward_locked = use_choose_locked

# R2-C ordinary items that previously fell through to outfits.unlock.
# stuff_items rows: 3390764 (type 3 subtype 39 tittle_id 32061),
# 371097 (type 3 subtype 71 action_no 748), 3105167 (type 3 subtype 105),
# 830400 (type 8 subtype 2 book_content 830400 first_rewards 58002).
ORDINARY_TYPE = 3
TITLE_SUBTYPE = 39
EMOTION_SUBTYPE = 71
CHAT_CUSTOM_SUBTYPE = 105
BOOK_TYPE, BOOK_SUBTYPE = 8, 2
# common/consts/emotion_consts.py: ERR_OK(1), E_UNLOCK_EMOTION(2).
EMOTION_OK, EMOTION_UNLOCK_EVENT = 1, 2
# common/consts/chat_consts.py: E_REQUEST_UNLOCK_CUSTOM_SHOW(10).
CHAT_OK, CHAT_UNLOCK_EVENT = 0, 10


@dataclass(frozen=True, slots=True)
class PlaytestPlan:
    """Pure result of using one playtest item: replies and unresolved reward conditions."""
    kind: str
    errcode: int
    replies: tuple = ()
    gaps: tuple = ()
    reason: str | None = None


def _refused(kind, reason, errcode=BAD_ITEM):
    return PlaytestPlan(kind, errcode, gaps=(reason,), reason=reason)


def playtest_kind(row):
    """Return 'title'/'emotion'/'chat_custom'/'book' for a locked row, else None."""
    if not isinstance(row, Mapping):
        return None
    kind, subtype = row.get('type'), row.get('subtype')
    if kind == ORDINARY_TYPE and subtype == TITLE_SUBTYPE:
        return 'title'
    if kind == ORDINARY_TYPE and subtype == EMOTION_SUBTYPE:
        return 'emotion'
    if kind == ORDINARY_TYPE and subtype == CHAT_CUSTOM_SUBTYPE and row.get('no') == 3105167:
        return 'chat_custom'
    if kind == BOOK_TYPE and subtype == BOOK_SUBTYPE and row.get('no') == 830400:
        return 'book'
    return None


def _level_ok(state, row):
    base = state.get('base')
    level = base.get('level', 1) if isinstance(base, Mapping) else 1
    required = row.get('level_require') or 0
    return type(level) is int and type(required) is int and level >= required


def plan_title_item(state, tw, row, now=None):
    """Unlock the title referenced by a subtype 39 item on a detached state.

    title._apply_item/use_item_locked: event ADD_TITLE(1), data {'tid': str};
    item 3390764 names table row 32061 (no time column, so permanent).
    Refused titles stay in the bag and only get rpc_stuff_operation_back.
    """
    if not _level_ok(state, row):
        return _refused('title', 'level_too_low')
    number = row.get('tittle_id')
    if type(number) is not int:
        return _refused('title', 'missing_tittle_id')
    tid = str(number)
    root = state.get(title_service.ROOT)
    if not isinstance(root, dict):
        return _refused('title', 'missing_title_root')
    now = int(time.time()) if now is None else now
    if not isinstance(root.get('title'), dict):
        title_service.initialize(state, tw, now)
    reason = title_service.grant_title(state, tw, tid, now)
    if reason:
        return _refused('title', reason)
    return PlaytestPlan(
        kind='title', errcode=OK,
        replies=(('title_do_event',
                  dict(event=title_service.ADD_TITLE, errcode=title_service.OK,
                       data={'tid': tid})),),
    )


def plan_emotion_item(state, tw, row):
    """ActionPanel checks action_no membership in emotion.unlock_emotions.

    stuff_items[371012].action_no=48 and action_infos[48].unlock_stuff
    point to each other, just as 371097 and 748 do. Require both directions.
    """
    if not _level_ok(state, row):
        return _refused('emotion', 'level_too_low')
    action_no = row.get('action_no')
    if type(action_no) is not int or action_no <= 0:
        return _refused('emotion', 'missing_action_no')
    action = tw.rows.get('action_infos', {}).get(action_no)
    if (not action or action.get('no') != action_no or action.get('unlock_stuff') != row.get('no')
            or not 1 <= state.get('base', {}).get('level', 0) <= 129):
        return _refused('emotion', 'unverified_action_item')
    unlocked = state.setdefault('emotion', {}).setdefault('unlock_emotions', {})
    if action_no in unlocked:
        return _refused('emotion', 'already_owned')
    unlocked[action_no] = 1
    return PlaytestPlan(
        kind='emotion', errcode=OK,
        replies=(('emotion_do_event',
                  {'errcode': EMOTION_OK, 'event': EMOTION_UNLOCK_EVENT,
                   'data': {'emotion_id': action_no}}),),
    )


def plan_chat_custom_item(state, row):
    """ChatCustomService._get_custom_item_state reads [HEAD_BG_KEY][custom_no]."""
    if not _level_ok(state, row):
        return _refused('chat_custom', 'level_too_low')
    # chat_custom_stuffs[3105167] -> chat_custom_touxiang[137], xianshi=-1.
    number = row.get('no')
    if number != 3105167:
        return _refused('chat_custom', 'unknown_frame')
    expiry = state.setdefault('chat', {}).setdefault('custom_show_expire_ts', {})
    frames = expiry.setdefault('touxiang', {})
    if frames.get(137) == -1:
        return _refused('chat_custom', 'already_owned')
    frames[137] = pre_time = -1
    return PlaytestPlan(
        kind='chat_custom', errcode=OK,
        replies=(('chat_do_event',
                  {'event': CHAT_UNLOCK_EVENT, 'errcode': CHAT_OK,
                   'data': {'stuff_no': number, 'pre_time': pre_time}}),),
    )


def plan_book_item(state, row):
    """BookService checks book_stuffs_got.get(No) before opening the book."""
    if not _level_ok(state, row):
        return _refused('book', 'level_too_low')
    content = row.get('book_content')
    if type(content) is not int or content <= 0:
        return _refused('book', 'missing_book_content')
    owned = state.setdefault('book_stuffs_got', {})
    if owned.get(row['no']):
        return _refused('book', 'already_owned')
    owned[row['no']] = 1
    # rewards[58002] references reward_money[58004, level]. Never mark an
    # unissued reward as claimed when the amount cannot be resolved.
    gaps = ('book_first_reward_unavailable',) if row.get('first_rewards') else ()
    return PlaytestPlan(
        kind='book', errcode=OK,
        replies=(('rpc_use_book_back', content),),
        gaps=gaps,
    )


def plan_playtest_item(state, tw, row, now=None):
    """Pure planner for the 4 R2-C item kinds. None when the row is not one."""
    kind = playtest_kind(row)
    if kind == 'title':
        return plan_title_item(state, tw, row, now)
    if kind == 'emotion':
        return plan_emotion_item(state, tw, row)
    if kind == 'chat_custom':
        return plan_chat_custom_item(state, row)
    if kind == 'book':
        return plan_book_item(state, row)
    return None


def _record_playtest_gap(session, kind, reason):
    app = getattr(session, 'app', None)
    gaps = getattr(app, 'gaps', None)
    if gaps is None:
        return
    category = 'title' if kind == 'title' else 'playtest_r2c'
    gaps.record(category, 'rpc_use_stuff', reason, session=session)


async def use_playtest_item_locked(world, player, key):
    """rpc_use_stuff for the four R2-C items. Return False for other rows."""
    props, session = player.actor.properties, player.session
    key, item = _owner_item(props, key)
    if not isinstance(item, Mapping):
        return False
    number = item.get('No')
    table = world.tw.rows.get('stuff_items', {})
    row = table.get(number) if isinstance(table, Mapping) else None
    kind = playtest_kind(row)
    if kind is None:
        return False
    draft = props.snapshot(View.STORE)
    bag = draft.get(NORMAL_BAG)
    entry = bag.get(key) if isinstance(bag, dict) and type(key) is str else None
    if (not isinstance(entry, Mapping) or key == 'capacity' or key in draft.get(BAG, {})
            or entry.get('No') != number
            or type(entry.get('wrap_count')) is not int or entry['wrap_count'] < 1):
        _record_playtest_gap(session, kind, 'invalid_stack')
        await _reply_error(session, BAD_ID, number)
        return True
    plan = plan_playtest_item(draft, world.tw, row, int(time.time()))
    if plan is None:
        return False
    if plan.errcode != OK:
        for reason in plan.gaps:
            _record_playtest_gap(session, plan.kind, reason)
        await _reply_error(session, plan.errcode, number)
        return True

    def apply(state):
        root = {'title': title_service.ROOT, 'emotion': 'emotion',
                'chat_custom': 'chat', 'book': 'book_stuffs_got'}[plan.kind]
        state[root] = draft[root]
        _deduct(state, key, number, 1)
        return f'use_playtest_{plan.kind}'.encode('ascii')

    receipt = await world.change_locked(player, uuid4().hex, apply)
    async with movement_delivery(session):
        await world.flush_owner(player)
        for name, payload in plan.replies:
            await session.reply(name, payload)
        await session.reply('rpc_stuff_operation_back', USE, OK, {'No': number})
    await world.app.db.delivered(receipt)
    for reason in plan.gaps:
        _record_playtest_gap(session, plan.kind, reason)
    return True
