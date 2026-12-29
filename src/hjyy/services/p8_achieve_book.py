"""P8-C achievement, book reading, yayun and R3 chat cosmetic rules. server-only draft.

Client contract (TW 63.1.1.79; disassembly kept in /tmp/p8c_tools/dis during research):
- chat_use_custom_show(key, no): chat_custom_service.try_equip_custom:283 sends
  CUSTOM_TYPE_TO_KEY_MAP[type] and the custom id; try_unequip_custom:296 sends the
  same key and 0. _get_custom_item_state:36 reads chat.custom_show_expire_ts[key][no]
  and unlocks when expire_ts > now or == -1; is_equipped compares chat.custom_show[key]
  (head_icon defaults to 163). chat_do_event: event 11 = E_CHANGE_CUSTOM_SHOW and
  event 54 = E_CHANGE_CUSTOM_SHOW_EXTRA ignore errcode but require it to exist.
  chat_consts: ERR_CANT_UNLOCK_INVALID_KEY 800268, ERR_CANT_UNLOCK_INVALID_STUFF
  800270, ERR_CANT_USE_CUSTOM_NOT_UNLOCK 800271.
- chat_use_custom_show_extra(key, payload): bag_new/custom.py:912 sends
  ('custom_player_bg', {'invisible_to_self': not visible}).
- achievement_get_reward(aid): achievement_service.try_receive_reward:460;
  achievement_do_event event 2 = E_GET_ACHIEVEMENT_REWARD; a nonzero errcode opens
  the common tip with errcode.get_msg_from_code(code). Duplicate claim is
  ERR_REWARD_HAS_GET 121774.
- show_achievement: theme_tag_switch._on_click_confirm:255 builds
  show_info[achievement_id] = (idx < MAX_NUM=3) and update_show_achievement:92 sends
  that dict; theme_tag_service.set_achievement_visible:123 sends (achievement_id,
  visible). achievement_do_event event 3 = E_SET_SHOWING_ACHIEVEMENT then reads
  d['aids'].keys(); theme_tag_switch.update_showing_achievement:263 reads
  achievement.showing_achievements and numbers slots idx 1..n.
- tianjige_get_friend_achievement(): 0 args; the reply tianjige_get_friend_achievement_back
  (e_c, data); achievement_do_event:517 dispatches E_GET_ACHIEVEMENT_DONGTAI with
  data and achievement_dongtai._get_dongtai_info:149 uses len(data) and iterates
  items. imp_tianjige:12 declares (Int, Dict), including an empty result.
- rpc_finish_read_book(content): book_content_panel.destroy_object sends the book
  content id after the last page; no S2C callback. stuff_items type 8 rows carry
  book_content/first_rewards/fetch_rewards; the books table is not in TwData.
- yayun: new_yayun_shop_service.show_banner:468 calls rpc_yayun_show_refresh with
  no args when yayun_achieve.show_ts is falsy; yunjin_main sends
  rpc_sort_yayun_group([str(badge_id)[:-2]]), the reply
  rpc_sort_yayun_group_back(err, data) only refreshes badges, and
  yayun_consts.get_new_achievements_group reads new_achievements[group]['index']
  when is_group_init is set. yayun_reback_tab sends
  {'event': '_yayun_reback_get_reward', 'theme_id': id}; imp_yayun.rpc_yayun_reback_event
  -> yayun_service.reback_reward_back reads data['err'] then dispatches data['event'].
  yayun_jfx_exchange._ensure_goto_buy:314 sends {item_id: buy_num} to
  yayun_bitch_buy_jinfangxiu. Only is_jfx_item entries accept that batch.
  yayun_service:268 and yayun_shop_item_detail:613 use rpc_shop_buy(12, id,
  count). new_yayun_shop_service:321,392 reads class_id, price and currency.
  avatar/yayun_shop:22–53 reads limit, count and limit_period. Shop 100
  shares class 1. Both paths consume exactly the quoted currency and share
  counters. YayunService.yayun_reback_theme_lock:487 checks
  earlier themes in sorted order. yayun_reback_theme_get:506 counts each
  complete stuff_ids group once. ShopCommonHandler.check_is_own_equipview:82
  checks EquipService.equip_to_view:1060 against permanent has_views (-1).
  yayun_reback_tab._onclick_get:279 and text_msg[122957..122962] distinguish
  prior locks, incomplete current collections and missing configuration.
"""
from bisect import bisect_right
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from hashlib import sha256
import json
import random
import time

from hjyy.config import ROOT
from hjyy.protocol.prop_codec import decimal_int
from hjyy.sync import mall as mall_sync, p8_social
from hjyy.sync.p8_achieve_book import CUSTOM_KEYS, ensure_yayun
from . import day_play, economy_core as economy, level_cap
from .tables import BUILD, TableError, _freeze, unique
from .tw_data import generation_index

RANDOM = random.SystemRandom()
OK = 0
ERR_OK = OK
ERR_UNKNOWN = 1
ERR_INVALID_PARA = 3
ERR_BAG_FULL = day_play.BAG_FULL

# --------------------------------------------------------------------- chat R3

CHAT_EVENT_CHANGE_SHOW = 11    # chat_consts.E_CHANGE_CUSTOM_SHOW
CHAT_EVENT_CHANGE_EXTRA = 54   # chat_consts.E_CHANGE_CUSTOM_SHOW_EXTRA
CHAT_ERR_INVALID_KEY = 800268  # ERR_CANT_UNLOCK_INVALID_KEY
CHAT_ERR_INVALID_STUFF = 800270  # ERR_CANT_UNLOCK_INVALID_STUFF
CHAT_ERR_NOT_UNLOCK = 800271   # ERR_CANT_USE_CUSTOM_NOT_UNLOCK
HEAD_ICON_KEY = 'head_icon'
HEAD_ICON_DEFAULT = 163  # chat_custom_service._get_custom_item_state default
EXTRA_KEYS = ('custom_player_bg',)


def _key_text(value):
    if type(value) is bytes:
        try:
            value = value.decode('ascii')
        except UnicodeDecodeError:
            return None
    return value if type(value) is str else None


def chat_key(value):
    text = _key_text(value)
    return text if text in CUSTOM_KEYS else None


def chat_event(event, code):
    return {'event': event, 'errcode': code, 'data': {}}


def chat_equip(state, raw_key, custom_no, now):
    """Apply chat_use_custom_show on a state mapping. Returns (errcode, gap)."""
    key = chat_key(raw_key)
    if key is None:
        return CHAT_ERR_INVALID_KEY, 'chat_invalid_key'
    if type(custom_no) is not int or custom_no < 0:
        return CHAT_ERR_INVALID_STUFF, 'chat_invalid_custom_no'
    chat = state.get('chat')
    if type(chat) is not dict:
        return ERR_UNKNOWN, 'missing_chat_root'
    shown = chat.setdefault('custom_show', {})
    if custom_no == 0:
        shown.pop(key, None)
        return OK, None
    expiry = chat.get('custom_show_expire_ts')
    expires = expiry.get(key) if isinstance(expiry, Mapping) else None
    expire_ts = expires.get(custom_no) if isinstance(expires, Mapping) else None
    unlocked = expire_ts == -1 or (type(expire_ts) is int and expire_ts > now)
    if not unlocked and not (key == HEAD_ICON_KEY and custom_no == HEAD_ICON_DEFAULT):
        return CHAT_ERR_NOT_UNLOCK, 'chat_not_unlocked'
    shown[key] = custom_no
    return OK, None


def repair_expired_chat_custom(data, tw, now):
    """chat_custom_service:36. Unequip expired selections, retaining unlock history."""
    chat = data.get('chat', {})
    shown = chat.get('custom_show', {})
    expiry = chat.get('custom_show_expire_ts', {})
    changed = False
    for key, no in tuple(shown.items()):
        if key not in CUSTOM_KEYS or (key == HEAD_ICON_KEY and no == HEAD_ICON_DEFAULT):
            continue
        end = expiry.get(key, {}).get(no)
        if type(end) is int and 0 <= end <= now:
            del shown[key]
            changed = True
    return changed


def chat_extra(state, raw_key, payload):
    """Apply chat_use_custom_show_extra. Only custom_player_bg.invisible_to_self exists."""
    key = chat_key(raw_key)
    if key is None:
        return CHAT_ERR_INVALID_KEY, 'chat_invalid_key'
    if key not in EXTRA_KEYS:
        return CHAT_ERR_INVALID_STUFF, 'chat_extra_unsupported_key'
    if not isinstance(payload, Mapping):
        return CHAT_ERR_INVALID_STUFF, 'chat_extra_invalid_payload'
    value = payload.get('invisible_to_self')
    if type(value) is bool:
        flag = value
    elif type(value) is int and value in (0, 1):
        flag = bool(value)
    else:
        return CHAT_ERR_INVALID_STUFF, 'chat_extra_invalid_payload'
    chat = state.get('chat')
    if type(chat) is not dict:
        return ERR_UNKNOWN, 'missing_chat_root'
    extra = chat.setdefault('custom_show_extra', {})
    bg = extra.setdefault('custom_player_bg', {})
    bg['invisible_to_self'] = flag
    return OK, None


# --------------------------------------------------------------------- rewards

_ITEM_COLUMNS = frozenset(('fixed_stuff', 'random_stuff_list', 'extra_reward_list',
                           'reward_level_limit', 'sub_reward_list'))
_META_COLUMNS = frozenset(('id', 'source_no', 'skip', 'is_random', 'performance_type'))
_MONEY_COLUMNS = frozenset(('gold', 'silver', 'exp'))
_TOKEN_COLUMNS = frozenset(('token_type', 'token_id', 'gamescore'))
_KNOWN_COLUMNS = _ITEM_COLUMNS | _META_COLUMNS | _MONEY_COLUMNS | _TOKEN_COLUMNS


@dataclass(frozen=True)
class Roll:
    items: tuple = ()   # ((number, count), ...) raw ids; bound offsets stay untouched
    gold: int = 0
    silver: int = 0
    exp: int = 0
    gaps: tuple = ()


def _amount(bounds, rng):
    if not isinstance(bounds, (tuple, list)) or len(bounds) != 2:
        raise day_play.Unsupported('reward_amount')
    low, high = bounds
    if type(low) is not int or type(high) is not int or low < 0 or high < low:
        raise day_play.Unsupported('reward_amount')
    return low if low == high else rng.randint(low, high)


def _merge(parts):
    items = {}
    gold = silver = exp = 0
    gaps = []
    for part in parts:
        for number, count in part.items:
            items[number] = items.get(number, 0) + count
        gold += part.gold
        silver += part.silver
        exp += part.exp
        for gap in part.gaps:
            if gap not in gaps:
                gaps.append(gap)
    return Roll(tuple(sorted(items.items())), gold, silver, exp, tuple(gaps))


def roll_reward(tw, reward_id, level, rng=RANDOM, depth=0):
    """Resolve one rewards row: item columns plus gold/silver/exp; tokens become gaps.

    Mirrors day_play.roll for the item columns and refuses any unknown column so
    a reward cannot silently drop a component.
    """
    if depth > 3:
        raise day_play.Unsupported('reward_depth')
    row = tw.rows.get('rewards', {}).get(reward_id)
    if not isinstance(row, Mapping):
        raise TableError('rewards', reward_id)
    if set(row) - _KNOWN_COLUMNS:
        raise day_play.Unsupported('reward_column')
    items = {}

    def add(number, count):
        if type(number) is int and type(count) is int and number > 0 and count > 0:
            items[number] = items.get(number, 0) + count

    for entry in row.get('fixed_stuff', ()):
        number, *amounts = entry
        if len(amounts) == 1:
            add(number, amounts[0])
        elif len(amounts) == 2:
            add(number, rng.randint(*amounts))
        else:
            raise day_play.Unsupported('fixed_stuff')
    for pool in row.get('random_stuff_list', ()):
        number, count, _weight = rng.choices(pool, weights=[entry[2] for entry in pool])[0]
        add(number, count)
    extras = row.get('extra_reward_list', ())
    limits = row.get('reward_level_limit', ())
    if len(extras) != len(limits):
        raise day_play.Unsupported('reward_level_limit')
    parts = []
    for (low, high), ids in zip(limits, extras):
        if low <= level <= high:
            for extra in ids:
                parts.append(roll_reward(tw, extra, level, rng, depth + 1))
    for group in row.get('sub_reward_list', ()):
        chosen = rng.choices(group, weights=[entry[1] for entry in group])[0][0]
        if chosen:
            parts.append(roll_reward(tw, chosen, level, rng, depth + 1))
    gold = _amount(row['gold'], rng) if row.get('gold') else 0
    silver = _amount(row['silver'], rng) if row.get('silver') else 0
    exp = _amount(row['exp'], rng) if row.get('exp') else 0
    gaps = []
    if row.get('token_type') or row.get('token_id'):
        gaps.append('reward_token_unavailable')
    if row.get('gamescore'):
        gaps.append('reward_gamescore_unavailable')
    head = Roll(tuple(sorted(items.items())), gold, silver, exp, tuple(gaps))
    return _merge((head, *parts))


def _add_base(base, gold, silver):
    if gold:
        base['gold'] = base.get('gold', 0) + gold
    if silver:
        base['silver'] = base.get('silver', 0) + silver


# ---------------------------------------------------------------- achievement

# TW avatar/achievement.py:12 and achievement_service.py:207,232,386,557.
# The history is chronological. The dictionary uses decimal text keys, and
# "reward" changes only on a separate achievement_get_reward transaction.
# SERVER_DRAFT_POLICY: backfill a verifiable milestone on the first transaction
# that observes it. The old snapshot does not store its exact completion time.
_milestones = None


def _milestone_rows(table):
    global _milestones
    current = _milestones
    if current is not None and current[0] is table:
        return current[1]
    result = []
    for aid, row in sorted(table.items()):
        if row.get('old_task_spec_hide') or row.get('sequence') or row.get('senior'):
            continue
        key = row.get('type'), row.get('group')
        if key == (1, 1) and 0 < row.get('level', 0) <= level_cap.HARD_CAP:
            result.append((aid, 'level', row['level'], None))
        elif key == (1, 1) and row.get('cultivation', 0) > 0:
            result.append((aid, 'cultivation', row['cultivation'], None))
        elif key == (3, 2) and row.get('lunjian_join', 0) > 0:
            result.append((aid, 'lunjian', row['lunjian_join'], None))
        elif row.get('type') == 2 and row.get('task_id') and row.get('task_num') == 1:
            result.append((aid, 'task', row['task_id'], row.get('school')))
    current = table, tuple(result)
    _milestones = current
    return current[1]


def active_season(tw, now):
    """jieyi_achievement_season.time, half-open Taipei window. Never replay an expired season."""
    for season, row in tw.rows.get('jieyi_achievement_season', {}).items():
        start, end = row['time']
        if datetime(*start, tzinfo=day_play.TZ).timestamp() <= now < datetime(
                *end, tzinfo=day_play.TZ).timestamp():
            return season


def _credit_season(state, tw, aid, now):
    season = active_season(tw, now)
    if season is None:
        return
    mapped = tw.rows.get('jieyi_achievement', {}).get(aid)
    if mapped:
        if mapped['season'] != season:
            return
        kind, points = mapped['type'], mapped['integral']
    else:
        # SERVER_DRAFT_POLICY: personal progress. Use real achievement
        # points for unmapped milestones in the activity bucket (type 1).
        # TW 63.1.1.79 names this column reward_forever_point, not point.
        kind, points = 1, tw.get('achievement', aid).get('reward_forever_point')
    if type(points) is not int or points <= 0 or kind not in (1, 2):
        return
    scores = state['achievement'].setdefault('season_to_score', {}).setdefault(season, {})
    scores[kind] = scores.get(kind, 0) + points
    p8_social.project_season(state)


def finish_achievement(state, tw, aid, now):
    """Server observations only. Never accept a client completion flag."""
    root = state.get('achievement')
    if root is None or aid not in tw.rows.get('achievement', {}):
        return False
    entries = root.setdefault('achievements', {})
    entry = entries.get(str(aid), {})
    if entry.get('finish') or entry.get('reward'):
        return False
    entries[str(aid)] = dict(finish=1, reward=0, time=int(now))
    history = root.setdefault('finish_achievements', [])
    if aid not in history:
        history.append(aid)
        _credit_season(state, tw, aid, now)
    return True


def sync_achievements(state, tw, now=None):
    """Run after growth has applied XP, task results and max_xiuwei."""
    base = state.get('base', {})
    level = base.get('level', 0)
    if ('achievement' not in state or type(level) is not int
            or not 1 <= level <= level_cap.HARD_CAP or base.get('rebirth_level')):
        return ()
    totals = state.get('day_play', {}).get('total_play_times', {})
    values = {'level': level, 'cultivation': base.get('max_xiuwei', 0),
              'lunjian': totals.get(24, 0)}
    tasks = state.get('tasks_finish_map', {})
    now = time.time() if now is None else now
    completed = []
    for aid, field, target, school in _milestone_rows(tw.rows.get('achievement', {})):
        if field == 'task':
            if not tasks.get(target) or (school and base.get('school') != school):
                continue
        elif values[field] < target:
            continue
        if finish_achievement(state, tw, aid, now):
            completed.append(aid)
    return tuple(completed)

ACHIEVEMENT_EVENT_REWARD = 2   # achievement_consts.E_GET_ACHIEVEMENT_REWARD
ACHIEVEMENT_EVENT_SHOWING = 3  # achievement_consts.E_SET_SHOWING_ACHIEVEMENT
ERR_REWARD_HAS_GET = 121774    # common/errcode.py ERR_REWARD_HAS_GET
MAX_SHOWING = 3                # theme_tag_switch.MAX_NUM


@dataclass(frozen=True)
class AchClaim:
    errcode: int
    gaps: tuple = ()
    items: tuple = ()
    gold: int = 0
    silver: int = 0
    exp: int = 0
    point: int = 0


def achievement_event(event, code, data=None):
    return {'event': event, 'errcode': code, 'data': {} if data is None else data}


def plan_achievement_claim(state, tw, aid, level, rng=RANDOM):
    """Check and roll achievement_get_reward; never mutates state."""
    if type(aid) is not int or aid <= 0:
        return AchClaim(ERR_INVALID_PARA, ('invalid_achievement_id',))
    root = state.get('achievement')
    if not isinstance(root, Mapping):
        return AchClaim(ERR_UNKNOWN, ('missing_achievement_root',))
    entries = root.get('achievements')
    entry = entries.get(str(aid)) if isinstance(entries, Mapping) else None
    if not isinstance(entry, Mapping) or not entry.get('finish'):
        return AchClaim(ERR_INVALID_PARA, ('achievement_not_finished',))
    if entry.get('reward'):
        return AchClaim(ERR_REWARD_HAS_GET, ('achievement_reward_already',))
    row = tw.rows.get('achievement', {}).get(aid)
    if not isinstance(row, Mapping):
        return AchClaim(ERR_INVALID_PARA, ('unknown_achievement',))
    reward_id = row.get('reward_id')
    if type(reward_id) is not int or reward_id <= 0:
        return AchClaim(ERR_UNKNOWN, ('achievement_reward_missing',))
    try:
        roll = roll_reward(tw, reward_id, level, rng)
    except day_play.Unsupported as exc:
        return AchClaim(ERR_UNKNOWN, (f'achievement_reward_{exc}',))
    except (TableError, KeyError):
        return AchClaim(ERR_UNKNOWN, ('achievement_reward_table_missing',))
    if roll.gaps and not (roll.items or roll.gold or roll.silver or roll.exp):
        return AchClaim(ERR_UNKNOWN, tuple(roll.gaps))
    point = row.get('reward_forever_point')
    point = point if type(point) is int and point > 0 else 0
    return AchClaim(OK, tuple(roll.gaps), roll.items, roll.gold, roll.silver,
                    roll.exp, point)


def apply_achievement_claim(state, tw, aid, claim, *, bound, cap):
    """Grant the rolled reward on a live draft and mark the reward flag."""
    if claim.items:
        day_play.grant(state, tw, dict(claim.items), bound=bound)
    base = state['base']
    _add_base(base, claim.gold, claim.silver)
    if claim.exp:
        level_cap.grant_exp_capped(tw, base, claim.exp, cap)
    root = state['achievement']
    entries = root.setdefault('achievements', {})
    entry = entries.setdefault(str(aid), {})
    entry['reward'] = 1
    if claim.point:
        root['achieve_point'] = root.get('achieve_point', 0) + claim.point


@dataclass(frozen=True)
class ShowPlan:
    errcode: int
    gaps: tuple = ()
    showing: tuple = ()


# theme_tag_service.py:93,124 and yayun_jfx_exchange.py:319. Map
# keys can arrive as decoded text, while positional strings remain bytes.
def _int_key(value):
    return value if type(value) is int else decimal_int(_key_text(value))


def _aid_value(value):
    number = _int_key(value)
    return number if number is not None and number > 0 else None


def _visible_flag(value):
    if type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    return None


def show_plan(state, tw, args):
    """Validate show_achievement args (1-arg {aid: visible} or (aid, visible))."""
    if not isinstance(args, (tuple, list)) or len(args) not in (1, 2):
        return ShowPlan(ERR_INVALID_PARA, ('invalid_show_args',))
    updates = {}
    if len(args) == 1:
        payload = args[0]
        if not isinstance(payload, Mapping) or len(payload) > 64:
            return ShowPlan(ERR_INVALID_PARA, ('invalid_show_payload',))
        for raw_aid, raw_visible in payload.items():
            aid = _aid_value(raw_aid)
            flag = _visible_flag(raw_visible)
            if aid is None or flag is None:
                return ShowPlan(ERR_INVALID_PARA, ('invalid_show_payload',))
            updates[aid] = flag
    else:
        aid = _aid_value(args[0])
        flag = _visible_flag(args[1])
        if aid is None or flag is None:
            return ShowPlan(ERR_INVALID_PARA, ('invalid_show_payload',))
        updates[aid] = flag
    root = state.get('achievement')
    if not isinstance(root, Mapping):
        return ShowPlan(ERR_UNKNOWN, ('missing_achievement_root',))
    entries = root.get('achievements') or {}
    table = tw.rows.get('achievement', {})
    for aid in updates:
        entry = entries.get(str(aid)) if isinstance(entries, Mapping) else None
        if (aid not in table or not isinstance(entry, Mapping)
                or not entry.get('finish')):
            return ShowPlan(ERR_INVALID_PARA, ('achievement_not_finished',))
    current = [aid for aid in (root.get('showing_achievements') or []) if type(aid) is int]
    for aid, flag in updates.items():
        if flag:
            if aid not in current:
                current.append(aid)
        elif aid in current:
            current.remove(aid)
    if len(current) > MAX_SHOWING:
        return ShowPlan(ERR_INVALID_PARA, ('too_many_showing',))
    return ShowPlan(OK, (), tuple(current))


def apply_show(state, showing):
    state['achievement']['showing_achievements'] = list(showing)


# ---------------------------------------------------------------------- book

BOOK_TYPE = 8  # stuff_items type for books (subtypes 1/2/3)


@dataclass(frozen=True)
class BookRead:
    ok: bool = False
    gaps: tuple = ()
    content: int = 0
    items: tuple = ()
    gold: int = 0
    silver: int = 0
    exp: int = 0
    marked: bool = False


def _book_rows(tw, content):
    rows = tw.rows.get('stuff_items', {})
    owned = []
    reward_row = None
    for number, row in rows.items():
        if row.get('type') != BOOK_TYPE or row.get('book_content') != content:
            continue
        owned.append(number)
        if reward_row is None or (row.get('first_rewards') is not None
                                  and reward_row.get('first_rewards') is None):
            reward_row = row
    return owned, reward_row


def plan_finish_read(state, tw, content, level, rng=RANDOM):
    """Check rpc_finish_read_book and roll the book row first_rewards."""
    if type(content) is not int or content <= 0:
        return BookRead(False, ('invalid_argument',))
    owned_numbers, row = _book_rows(tw, content)
    if row is None:
        return BookRead(False, ('unknown_book_content',))
    got = state.get('book_stuffs_got')
    if not isinstance(got, Mapping) or not any(got.get(number) for number in owned_numbers):
        return BookRead(False, ('book_not_owned',))
    read = state.get('book_read_got')
    if isinstance(read, Mapping) and read.get(content):
        return BookRead(False, ('book_already_read',))
    reward_id = row.get('first_rewards')
    if type(reward_id) is not int or reward_id <= 0:
        return BookRead(True, (), content)
    try:
        roll = roll_reward(tw, reward_id, level, rng)
    except day_play.Unsupported as exc:
        return BookRead(False, (f'book_reward_{exc}',), content)
    except (TableError, KeyError):
        return BookRead(False, ('book_reward_table_missing',), content)
    gaps = list(roll.gaps)
    if not (roll.items or roll.gold or roll.silver or roll.exp):
        gaps.append('book_first_reward_unavailable')
        return BookRead(True, tuple(gaps), content)
    return BookRead(True, tuple(gaps), content, roll.items, roll.gold, roll.silver,
                    roll.exp, True)


def apply_finish_read(state, tw, book, *, bound, cap):
    if book.items:
        day_play.grant(state, tw, dict(book.items), bound=bound)
    base = state['base']
    _add_base(base, book.gold, book.silver)
    if book.exp:
        level_cap.grant_exp_capped(tw, base, book.exp, cap)
    state.setdefault('book_read_got', {})[book.content] = 1
    if book.marked:
        state.setdefault('book_reward_got', {})[book.content] = 1


# --------------------------------------------------------------------- yayun

# common/errcode.ERR_YAYUN_SHOP_*.
SHOP_COUNT, SHOP_OFFSELL, SHOP_MISSING, SHOP_LEVEL = 121441, 121442, 121443, 121444
SHOP = 'yayun_shop_data'


def refresh_yayun_shop(state, tw, now):
    """Keep permanent rows. Adopt old undated counters until the next reset."""
    bag = state.get(SHOP)
    if not bag:
        return
    keys = {period: mall_sync.BIND_STAMPS[period] for period in (economy.WEEK, economy.MONTH)}
    economy.refresh_limits(tw, now, bag, keys, [(bag, tw.rows['yayun_shop_item'])], sparse=True)


def _shop_row(tw, number):
    row = tw.rows['yayun_shop_item'].get(number)
    if (not row or row['id'] != number or row != tw.rows['yayun_shop_data'].get(number)
            or row['price'] <= 0 or row.get('limit_period') not in (None, 1, 2, 10)):
        return None
    real, _ = day_play.split_bound(row['stuff_no'], tw)
    reverse = tw.rows['yayun_shop_no_to_ids'].get(real, {})
    if number not in reverse.get('id_list', ()) or real not in tw.rows['stuff_items']:
        return None
    return row


def _shop_check(state, tw, row, count, now):
    if not row:
        return SHOP_MISSING
    if row.get('onsell_time') and now < _parse_ts(row['onsell_time']):
        return SHOP_OFFSELL
    shop = tw.rows['yayun_shop_class'].get(row['shop_id'])
    if not shop or shop['shop_id'] != row['shop_id']:
        return SHOP_MISSING
    score = state['yayun_achieve'].get('charm_score', 0)
    if yayun_level(tw, score) < shop['class_id']:
        return SHOP_LEVEL
    entry = state.get(SHOP, {}).get(row['id'], {})
    if 'limit' in row and entry.get('count', 0) + count > row['limit']:
        return SHOP_COUNT
    from . import mall
    real, _ = day_play.split_bound(row['stuff_no'], tw)
    return mall.check_purchase(state, tw, real, count, now)


def _record_sale(state, tw, row, count, now):
    bag = state.setdefault(SHOP, {})
    entry = bag.setdefault(row['id'], {'count': 0})
    entry['count'] += count
    period = row.get('limit_period')
    if period in (1, 2):
        key = mall_sync.BIND_STAMPS[period]
        bag[key] = max(bag.get(key, 0), economy.next_reset(tw, now, period))


def buy_yayun(state, tw, item_id, count, now, *, bound):
    """Shop 12. Consume material stacks first so their freed slots are usable."""
    from hjyy.sync.live import FieldError
    from . import mall, p12_festival_rules as festival
    if type(item_id) is not int or type(count) is not int or not 0 < count <= 999:
        return ERR_INVALID_PARA, {}
    row = _shop_row(tw, item_id)
    draft = deepcopy(state)
    if 'has_views' in draft.get('equip_views', {}):
        recalculate_yayun(draft, tw)
    ensure_yayun(draft)
    refresh_yayun_shop(draft, tw, now)
    code = _shop_check(draft, tw, row, count, now)
    if code:
        return code, {}
    try:
        # yayun_shop_currency_table lists UI filters. Rows also quote silver,
        # copper, Hongfu and the material 397276 outside those filters.
        festival._spend(draft, tw, row['currency_no'], row['price'] * count)
        day_play.grant(draft, tw, {row['stuff_no']: count}, bound=bound)
    except festival.Refused as exc:
        return exc.code, {}
    except FieldError as exc:
        return (mall.BAG_FULL if exc.reason in ('bag_full', 'over_limit') else SHOP_MISSING), {}
    except (day_play.Unsupported, TableError):
        return SHOP_MISSING, {}
    _record_sale(draft, tw, row, count, now)
    state.update(draft)
    return 0, dict(No=item_id, count=count)


def yayun_level(tw, charm_score):
    """yayun_consts level: bisect yayun_class_range[1].ranges from start_class."""
    try:
        row = tw.rows.get('yayun_class_range', {}).get(1)
        ranges = tuple(row['ranges'])
        start = row.get('start_class', 1)
    except (AttributeError, KeyError, TypeError):
        return 1
    if type(charm_score) is not int:
        charm_score = 0
    return max(bisect_right(ranges, charm_score) - 1, 0) + start


def _yayun_rank_tags(tw):
    # yayun_rank:640-643 reads part_score[rank_name]. yayun_service:817-819
    # resolves phb -> real_tag. Rank tabs and collection groups differ in order.
    groups = {row['group_name']: key for key, row in
              tw.rows['yayun_collect_book_class'].items()}
    tags = {}
    for row in tw.rows['yayun_rank_sub_info'].values():
        group = groups.get(row['sub_class'])
        if group is not None:
            tags.setdefault(group, []).append(tw.get('rank_data', row['phb'])['real_tag'])
    return tags


def _yayun_sources(state):
    # yayun_service:27-37,378-405, text_msg[121440,222715]. Deadlines
    # belong to the entitlement, not the worn slot or the preview item.
    def permanent(container, field):
        return {no for no, end in container.get(field, {}).items() if end == -1}

    views = permanent(state.get('equip_views', {}), 'has_views')
    mounts = state.get('mounts_data', {})
    return {
        'unlock_cloth': views, 'unlock_fashion': views,
        'unlock_aroundeffect': views, 'unlock_footstep_effect': views,
        'unlock_horse': permanent(mounts, 'has_mounts'),
        'unlock_horse_saddle': permanent(mounts, 'has_saddles'),
        # avatar/replace_effect:18-25. Skill effects use a separate bag.
        'unlock_effect': {no for no, item in state.get('replace_effect', {}).get('bag', {}).items()
                          if item.get('expire_ts', 1) <= 0},
        # face_service:1000-1040, stuff_items.action_no and avatar/emotion:18.
        'unlock_make_up': set(state.get('appearance', {}).get('makeup', {})),
        'unlock_motion': set(state.get('emotion', {}).get('unlock_emotions', {})),
    }


def _yayun_item(row, owned, requirements):
    # yayun_service:243-249 counts AND groups with OR alternatives. A second
    # school/body variant must never pay the same part twice.
    progress = {}
    matched = points = 0
    parts = row.get('partcharm_num') if row.get('is_partcharm') else None
    for index, alternatives in enumerate(requirements):
        hits = owned.intersection(alternatives) if owned else ()
        if hits:
            progress.update((str(no), 1) for no in hits)
            matched += 1
            if parts:
                points += parts[index]
    if not matched:
        return {}, 0
    complete = matched >= row.get('need_acc_count', len(requirements))
    progress['finish'] = int(complete)
    # yayun_collect_book_detail:361-364,446-465 and text_msg[121440]:
    # charm_num already includes the completion bonus. 1886 pays by count.
    if complete:
        points = row['charm_num']
    elif row.get('series2_charm_num'):
        points = sum(value for n, value in row['series2_charm_num'] if n <= matched)
    return progress, points


def recalculate_yayun(state, tw):
    """Rebuild private progress on a detached draft. Send replies only after commit."""
    ya = ensure_yayun(state)
    sources = _yayun_sources(state)
    previous = ya['achievements']
    entries, scores, replies = {}, {}, []
    for aid, row in tw.rows['yayun_achievement'].items():
        key = str(aid)
        old = previous.get(key, {})
        if 'color_count' in row:
            # yayun_service:230-241 uses cumulative spend, never inventory.
            no, threshold = row['color_count']
            used = ya['d_dyeing_used'].get(no, 0)
            if not used:
                continue
            count = min(used // threshold, row.get('times', 1))
            item = {'count': used, 'finish': int(count > 0)}
            points = count * row['charm_num']
        else:
            field = next((name for name in sources if name in row), None)
            if field is None:
                # No scene/showroom or pet entitlement in this schema.
                # Retain existing evidence without inferring it from view IDs.
                if not old:
                    continue
                item = old
                points = row['charm_num'] if old.get('finish') else 0
            else:
                item, points = _yayun_item(row, sources[field], row[field])
                if not item:
                    continue
        entries[key] = item
        group = row['group_id']
        scores[group] = scores.get(group, 0) + points
        if item.get('finish') and not old.get('finish') and not row.get('hide'):
            # imp_yayun:13-17 uses only aid. ldata is logged, then ignored.
            replies.append(('rpc_yayun_achieve_finish', aid, []))

    tags = generation_index(tw, 'yayun', 'rank_tags', lambda: _yayun_rank_tags(tw))
    total = sum(scores.values())
    ya.update(achievements=entries, charm_score=total, charm_level=yayun_level(tw, total),
              part_score={tag: points for group, points in scores.items()
                          for tag in tags.get(group, ())})
    return replies


def restore_yayun(state, tw):
    """Login repair. Publish the rebuilt book in the snapshot without replaying toasts."""
    before = state.get('yayun_achieve', {}).copy()
    recalculate_yayun(state, tw)
    return before != state['yayun_achieve']


def show_refresh(state, now):
    """Set yayun_achieve.show_ts once. Returns (changed, gap)."""
    ya = state.get('yayun_achieve')
    if not isinstance(ya, Mapping):
        return False, 'missing_yayun_root'
    if ya.get('show_ts'):
        return False, None
    ya['show_ts'] = now
    return True, None


def sort_groups(state, order):
    """Save the yunjin badge group order into yayun_achieve.new_achievements."""
    if not isinstance(order, (tuple, list)) or not order or len(order) > 128:
        return ERR_INVALID_PARA, 'invalid_group_order'
    groups = []
    for raw in order:
        text = _key_text(raw)
        if text is None or not text.isdigit() or len(text) > 12 or text in groups:
            return ERR_INVALID_PARA, 'invalid_group_order'
        groups.append(text)
    ya = state.get('yayun_achieve')
    if not isinstance(ya, Mapping):
        return ERR_UNKNOWN, 'missing_yayun_root'
    old = ya.get('new_achievements')
    replacement = {}
    if isinstance(old, Mapping) and 'is_init' in old:
        replacement['is_init'] = old['is_init']
    replacement['is_group_init'] = 1
    for index, group in enumerate(groups):
        replacement[group] = {'index': index}
    ya['new_achievements'] = replacement
    return OK, None


@dataclass(frozen=True)
class JfxBuy:
    ok: bool = False
    gaps: tuple = ()
    cost: int = 0
    purchases: tuple = ()  # ((item_id, number, stuff_no), ...)


def plan_jfx_buy(state, tw, payload, now):
    """The shortcut accepts only the five rows flagged as JFX by the archive."""
    if not isinstance(payload, Mapping) or not payload or len(payload) > 8:
        return JfxBuy(False, ('invalid_argument',))
    if not isinstance(state.get('yayun_achieve'), Mapping):
        return JfxBuy(False, ('missing_yayun_root',))
    refresh_yayun_shop(state, tw, now)
    purchases = []
    cost = 0
    seen = set()
    for key, count in payload.items():
        number = _int_key(key)
        if number is None or number in seen or type(count) is not int or not 0 < count <= 999:
            return JfxBuy(False, ('invalid_argument',))
        seen.add(number)
        row = _shop_row(tw, number)
        if not row or not row.get('is_jfx_item') or row['currency_no'] != 2000:
            return JfxBuy(False, ('unknown_jfx_item',))
        code = _shop_check(state, tw, row, count, now)
        if code:
            return JfxBuy(False, ('jfx_limit_reached' if code == SHOP_COUNT else 'jfx_shop_locked',))
        cost += row['price'] * count
        purchases.append((number, count, row['stuff_no']))
    if state['base'].get('festival_coins', {}).get(2000, 0) < cost:
        return JfxBuy(False, ('jfx_not_enough_currency',))
    return JfxBuy(True, (), cost, tuple(purchases))


def apply_jfx_buy(state, tw, plan, *, bound, now):
    wallet = state['base'].get('festival_coins', {})
    if not plan.ok or wallet.get(2000, 0) < plan.cost:
        raise day_play.Unsupported('jfx_not_enough_currency')
    refresh_yayun_shop(state, tw, now)
    grants = {}
    for number, count, stuff_no in plan.purchases:
        grants[stuff_no] = grants.get(stuff_no, 0) + count
    day_play.grant(state, tw, grants, bound=bound)
    wallet[2000] -= plan.cost
    for number, count, _ in plan.purchases:
        _record_sale(state, tw, tw.get('yayun_shop_item', number), count, now)


REBACK_EVENT = '_yayun_reback_get_reward'
REBACK_ERR_OK = 0
REBACK_TIME_BEFORE = 122959
REBACK_TIME_AFTER = 122960
REBACK_TABLE_ERR = 122961
REBACK_UNLOCK_ERR = 122957
REBACK_REWARD_ERR = 122958
REBACK_REWARDED_ERR = 122962
REBACK_PATH = ROOT / 'data/tw_yayun_reback.json'
REBACK_SHA256 = '6826fb440b3f9259972788d7aa3f73af5aa60252521448e3625721ca5c988af2'


@cache
def _reback_tables():
    """Pinned full extract from scripts/prepare_tw_yayun_reback.py."""
    if REBACK_PATH.resolve() != REBACK_PATH:
        raise TableError('yayun_reback', reason='redirected_file')
    raw = REBACK_PATH.read_bytes()
    if sha256(raw).hexdigest() != REBACK_SHA256:
        raise TableError('yayun_reback', reason='file_checksum')
    doc = json.loads(raw, object_pairs_hook=unique)
    if doc['build'] != BUILD:
        raise TableError('yayun_reback', reason='build')
    tables = doc['tables']
    themes = tables['yayun_reback_theme_collect']['rows']
    groups = tables['yayun_reback_view_collect']['rows']
    return _freeze({r['theme_id']: r for r in themes}), _freeze({r['view_id']: r for r in groups})


def _collected(state, tw, groups, row):
    from .outfits import item_view

    base = state['base']
    owned = state.get('equip_views', {}).get('has_views', {})
    count = 0
    for group_id in set(row['view']):
        group = groups[group_id]
        if not group['stuff_ids']:
            raise TableError('yayun_reback_view_collect', group_id, reason='empty_group')
        complete = True
        for number in group['stuff_ids']:
            item = tw.get('stuff_items', number)
            view = item_view(item, base.get('school'), base.get('body_type'))
            if not view or view not in tw.rows['equip_views']:
                raise TableError('yayun_reback_view_collect', group_id, reason='missing_view')
            if owned.get(view) != -1:
                complete = False
        if complete:
            count += 1
    return count


@dataclass(frozen=True)
class Reback:
    code: int
    theme: int = 0
    data_index: int = 0
    items: tuple = ()
    gaps: tuple = ()


def _parse_ts(parts):
    if (not isinstance(parts, (tuple, list)) or len(parts) != 6
            or any(type(part) is not int for part in parts)):
        return None
    try:
        return int(datetime(*parts, tzinfo=day_play.TZ).timestamp())
    except ValueError:
        return None


def plan_reback(state, tw, payload, now):
    """Validate rpc_yayun_reback_event against yayun_reback_open_index row 1."""
    if (not isinstance(payload, Mapping)
            or _key_text(payload.get('event')) != REBACK_EVENT):
        return Reback(REBACK_TABLE_ERR, gaps=('reback_invalid_payload',))
    theme = payload.get('theme_id')
    if type(theme) is not int:
        return Reback(REBACK_TABLE_ERR, gaps=('reback_invalid_theme',))
    rows = getattr(tw, 'rows', {})
    open_row = rows.get('yayun_reback_open_index', {}).get(1)
    if not isinstance(open_row, Mapping):
        return Reback(REBACK_TABLE_ERR, theme, gaps=('reback_table_missing',))
    data_index = open_row.get('data_index')
    themes_row = rows.get('yayun_reback_index_themes', {}).get(data_index)
    window = open_row.get('time')
    if (type(data_index) is not int or not isinstance(themes_row, Mapping)
            or not isinstance(window, (tuple, list)) or len(window) != 2):
        return Reback(REBACK_TABLE_ERR, theme, gaps=('reback_table_missing',))
    start, end = _parse_ts(window[0]), _parse_ts(window[1])
    if start is None or end is None:
        return Reback(REBACK_TABLE_ERR, theme, data_index, gaps=('reback_table_missing',))
    if now < start:
        return Reback(REBACK_TIME_BEFORE, theme, data_index, gaps=('reback_before_window',))
    if now >= end:
        return Reback(REBACK_TIME_AFTER, theme, data_index, gaps=('reback_after_window',))
    theme_list = themes_row.get('theme_list') or ()
    if theme not in theme_list:
        return Reback(REBACK_TABLE_ERR, theme, data_index, gaps=('reback_unknown_theme',))
    activity = state.get('activity_info')
    info = activity.get('yayun_reback_info') if isinstance(activity, Mapping) else None
    if isinstance(info, Mapping):
        saved_index = info.get('data_index')
        if type(saved_index) is int and saved_index != data_index:
            return Reback(REBACK_TABLE_ERR, theme, data_index,
                          gaps=('reback_data_index_mismatch',))
        claimed = info.get('reward_theme') or ()
        if theme in claimed:
            return Reback(REBACK_REWARDED_ERR, theme, data_index,
                          gaps=('reback_already_claimed',))
    try:
        themes, groups = _reback_tables()
        for current in sorted(theme_list):
            row = themes[current]
            if row['data_index'] != data_index:
                return Reback(REBACK_TABLE_ERR, theme, data_index, gaps=('reback_data_index_mismatch',))
            if not row['reward_stuff'] or not 0 < row['collect_num'] <= len(set(row['view'])):
                return Reback(REBACK_TABLE_ERR, theme, data_index, gaps=('reback_table_missing',))
            if _collected(state, tw, groups, row) < row['collect_num']:
                if current != theme:
                    return Reback(REBACK_UNLOCK_ERR, theme, data_index, gaps=('reback_previous_locked',))
                return Reback(REBACK_REWARD_ERR, theme, data_index, gaps=('reback_incomplete',))
            if current == theme:
                return Reback(REBACK_ERR_OK, theme, data_index, row['reward_stuff'])
    except (OSError, ValueError, KeyError, TypeError):
        return Reback(REBACK_TABLE_ERR, theme, data_index, gaps=('reback_table_missing',))
    return Reback(REBACK_TABLE_ERR, theme, data_index, gaps=('reback_unknown_theme',))


def apply_reback(state, tw, plan, *, bound):
    if plan.code != REBACK_ERR_OK or not plan.items:
        raise day_play.Unsupported('reback_not_eligible')
    day_play.grant(state, tw, dict(plan.items), bound=bound)
    activity = state.setdefault('activity_info', {})
    info = activity.get('yayun_reback_info')
    if not isinstance(info, dict):
        info = {}
        activity['yayun_reback_info'] = info
    info['data_index'] = plan.data_index
    themes = [theme for theme in (info.get('reward_theme') or []) if type(theme) is int]
    if plan.theme not in themes:
        themes.append(plan.theme)
    info['reward_theme'] = themes


def reback_data(code, theme):
    """yayun_service.reback_reward_back payload: reads data['err'] then data['event']."""
    return {'err': code, 'event': REBACK_EVENT, 'theme_id': theme}
