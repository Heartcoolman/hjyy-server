"""Sect recruitment: flags, claims, pity and reward buttons. server-only draft.

Tables (tw-typed-p6-zongmen): zongmen_draw_card_stuff (level_weight, free_cost, free_time,
free_group, per_cost, saiji_belong), zongmen_draw_card_part (school_weight, card_swamp, max_card),
zongmen_draw_card_season (kachi_id, saiji, open_time, extract_item),
zongmen_draw_card['<kachi>_<level>'].id_list, zongmen_card (card_level, weight), disciples (school),
zongmen_card_misc[1] (normal_baodi_num, normal_if, baodi_weight, first_card),
zongmen_draw_card_time, zongmen_draw_card_accumulative_reward[saiji].reward_with_times,
zongmen_draw_limit_card_data (area, saiji, open_time, end_time, extract_item, extract_max_times,
limit_if, limit_baodi_num, baodi_value), _index[saiji] and zongmen_draw_limit_card.

Client evidence (hexm zongmen_draw_card_consts, faction_zhaomu_main and the zhaomu panels):
- Events and error codes below are zongmen_draw_card_consts values.
- set_flag_pos sends a free draw only in the current season and blocks a stuff whose saiji_belong is
  past; a free draw adds one flag and its timer is shared by free_group.
- The pool is every season row of the selected saiji, limited to opened rows in the current one.
- get_base_level gives the disciple level a flag carries.
- The pity button needs season_to_not_get_count >= normal_baodi_num; the limit reward needs
  not_get_count >= limit_baodi_num and pool draws stop at extract_max_times.
- rpc_zongmen_card_obtain_inform(no_dizilevel_count_isnew) lists what was received.

Inferences, not verified: card choice inside a level by zongmen_card.weight; the first draw takes
zongmen_card_misc.first_card of the rolled school; a normal_if rarity resets the pity count while it
is below normal_baodi_num; a pity card does not count toward the cumulative reward. The unit of
zongmen_card_misc.card_time is unverified, so flags can be claimed at once (flag_wait_seconds).
"""
from datetime import datetime
import math
import random

from hjyy.sync.zongmen import OBJ, ROOT, disciple_levels
from hjyy.sync.zongmen_draw import BAG, CARDS, DRAW
from . import zongmen_tasks as tasks
from .task_items import NORMAL_BAG, item_entries
from .zongmen import TW_ZONE
from .zongmen_buildings import Refused

EVENT_GET_CARD, EVENT_FLAG, EVENT_FLAG_ALL = 1, 2, 3
EVENT_FLAG_FOR_LIMIT, EVENT_FLAG_ALL_FOR_LIMIT, EVENT_GET_CARD_FOR_LIMIT = 5, 6, 7
EVENT_GET_REWARD, EVENT_GET_LIMIT_REWARD, EVENT_GET_BAODI = 8, 9, 10

ERR_OK = 0
ERR_NOT_PART = 260263
ERR_NOT_STUFF = 260264
ERR_NOT_ENOUGH_STUFF = 260265
ERR_NOT_LIMIT_OPEN = 260266
ERR_SEASON_TIME = 260271
ERR_FULL_FLAG = 260293
ERR_PARAMS = 260294
ERR_TIME_GET = 260296
ERR_NOT_HAS_ZONGMEN = 260311
ERR_STUFF_NOT_USE_FOR_THIS_KACHI = 150387
ERR_NOT_FREE = 150388
ERR_REWARD_HAS_GET = 150390
ERR_NOT_HAS_REWARD = 150391
ERR_NOT_ENOUGH_DRAW_COUNT = 150392
ERR_DRAW_COUNT_FULL = 150397
ERR_NOT_ENOUGH_COUNT = 150403
ERR_HAS_GET_REWARD = 150427
ERR_NOT_ENOUGH_COUNT_NORMAL = 150429
ERR_FREE_NOT_IN_NOW_SEASON = 150456
ERR_STUFF_NOT_IN_NOW_SEASON = 150457

SERVER_DRAFT_POLICY = {
    'flag_wait_seconds': 0,
    'card_selection': 'rarity_then_school_then_card_weight',
    'first_card': 'rolled_school',
    'pity_reset': 'rare_before_threshold',
    'pity_counts_as_draw': False,
}
BOARD, LIMIT_BOARD = 'season_to_part_id_to_card', 'season_to_part_id_to_card_for_limit'
_RNG = random.SystemRandom()


# Sect stuff (stuff_items type 3, subtype 171) ------------------------------------------------

def is_sect_item(tw, number):
    row = tw.rows['stuff_items'].get(number)
    return row is not None and row.get('type') == 3 and row.get('subtype') == 171


def relocate(state, tw, enabled):
    """Migrate sect items without merging distinct metadata or losing overflow items.

    stuff_config[32] gives the tab's 50 initial slots. Existing capacity is preserved;
    a full tab leaves the remainder in the ordinary bag, where consume still finds it.
    """
    if not enabled:
        return
    bag = state.get(NORMAL_BAG, {})
    moving = [(iid, item) for iid, item in item_entries(bag) if is_sect_item(tw, item['No'])]
    if not moving:
        return
    target = state.setdefault(BAG, {})
    capacity = target.setdefault('capacity', tw.rows['stuff_config'][32]['initial_num'])
    used = {item.get('index', 0) for _, item in item_entries(target)}
    identity = lambda item: {k: v for k, v in item.items()
                             if k not in ('index', 'wrap_count', 'ts_got')}
    for iid, item in moving:
        # Do not overwrite a legacy target instance with the same identifier.
        if iid in target:
            continue
        size, count = tw.rows['stuff_items'][item['No']].get('wraplimit', 1), item['wrap_count']
        for _, stack in item_entries(target):
            if identity(stack) == identity(item) and count and stack['wrap_count'] < size:
                extra = min(size - stack['wrap_count'], count)
                stack['wrap_count'] += extra
                count -= extra
        index = next((i for i in range(1, capacity + 1) if i not in used), None)
        if count and index is not None:
            used.add(index)
            target[iid] = {**item, 'wrap_count': count, 'index': index}
            count = 0
        if count:
            item['wrap_count'] = count
        else:
            del bag[iid]


def held(state, number):
    return sum(item['wrap_count'] for bag in (BAG, NORMAL_BAG)
               for _, item in item_entries(state.get(bag, {})) if item['No'] == number)


def consume(state, number, amount, code):
    """Take `amount` from the sect tab, then the ordinary bag, or refuse without touching either."""
    if held(state, number) < amount:
        raise Refused(code, 'not_enough_stuff')
    for bag in (BAG, NORMAL_BAG):
        entries = state.get(bag, {})
        for iid, item in sorted(item_entries(entries), key=lambda row: row[1].get('index', 0)):
            if not amount:
                return
            if item['No'] != number:
                continue
            used = min(item['wrap_count'], amount)
            amount -= used
            if used == item['wrap_count']:
                del entries[iid]
            else:
                item['wrap_count'] -= used


# Cards ---------------------------------------------------------------------------------------

def obtain(state, tw, card_no, level):
    """Add one card. A duplicate becomes a namesake; a missing disciple joins the sect."""
    cards = state.setdefault(CARDS, {})
    owned = cards.get(card_no)
    if owned:
        owned['namesake'] = owned.get('namesake', 0) + 1
    else:
        cards[card_no] = {'No': card_no, 'namesake': 0, 'level': 0, 'star_info': {'star': 0}}
    obj = state[OBJ]
    disciples = obj.setdefault('disciples', {})
    if card_no not in disciples:
        disciples[card_no] = {'level': level, 'exp': 0, 'star': 0, 'potential': {}, 'skills': {}}
    state[ROOT]['zongmen_disciple'] = disciple_levels(obj)
    return owned is None


def base_level(tw, season):
    table, previous = tw.rows['zongmen_draw_card_time'], 0
    for key in sorted(table):
        if previous < season['open_time'] <= table[key]['saiji_time']:
            return table[key]['card_level']
        previous = table[key]['saiji_time']
    return max(row['card_level'] for row in table.values())


def _weighted(rng, pairs):
    return rng.choices([key for key, _ in pairs], weights=[weight for _, weight in pairs])[0]


def _school(tw, card_no):
    return tw.rows['disciples'][card_no]['school']


def _school_weights(part, schools):
    pairs = [(school, weight) for school, weight in part.get('school_weight', ())
             if school in schools]
    return pairs or [(school, 1) for school in sorted(schools)]


def _roll(tw, rng, part, by_level, level_weight):
    """(card_no, kachi_id): level, then school, then the card."""
    level = _weighted(rng, [(level, weight) for level, weight in level_weight if by_level.get(level)])
    cards = by_level[level]
    school = _weighted(rng, _school_weights(part, {_school(tw, card) for card in cards}))
    card = _weighted(rng, [(card, tw.rows['zongmen_card'][card]['weight'])
                           for card in cards if _school(tw, card) == school])
    return card, cards[card]


def _by_level(tw, table, sources):
    """{level: {card_no: kachi_id}} for [(key prefix, kachi_id)]."""
    out = {}
    for level in range(1, 6):
        for prefix, kachi in sources:
            for card in tw.rows[table].get(f'{prefix}_{level}', {}).get('id_list', ()):
                out.setdefault(level, {}).setdefault(card, kachi)
    return out


def season_pool(tw, part, saiji, season):
    """Season rows visible for this part in the selected season."""
    table = tw.rows['zongmen_draw_card_season']
    return [row for row in (table.get(index) for index in part.get('card_swamp', ()))
            if row and row['saiji'] == saiji
            and (saiji < season['saiji'] or row['open_time'] <= season['open_time'])]


# Request parts -------------------------------------------------------------------------------

def _sect(state):
    if not state.get(OBJ):
        raise Refused(ERR_NOT_HAS_ZONGMEN, 'no_zongmen')
    return state[OBJ]


def draw_data(state, season):
    """The draw record with client defaults; cumulative progress restarts with a new season."""
    data = state.setdefault(DRAW, {})
    data.setdefault('is_first_draw', 1)
    for key in (BOARD, LIMIT_BOARD, 'free_draw_ts', 'season_to_not_get_count',
                'accumulative_reward', 'limit_kachi_id_to_data', 'limit_reward_got'):
        data.setdefault(key, {})
    data.setdefault('accumulative_draw_count', 0)
    if data.setdefault('season_phase_num', 1) != season['saiji']:
        data.update(season_phase_num=season['saiji'], accumulative_draw_count=0,
                    accumulative_reward={})
    return data


def _select(value, season):
    if type(value) is not int or not 1 <= value <= season['saiji']:
        raise Refused(ERR_SEASON_TIME, 'season')
    return value


def _part(tw, part_id):
    part = tw.rows['zongmen_draw_card_part'].get(part_id)
    if part is None:
        raise Refused(ERR_NOT_PART, 'part')
    return part


def _stuff(tw, stuff_no):
    stuff = tw.rows['zongmen_draw_card_stuff'].get(stuff_no)
    if stuff is None:
        raise Refused(ERR_NOT_STUFF, 'stuff')
    return stuff


def _positions(values, part):
    if type(values) not in (list, tuple) or not values:
        raise Refused(ERR_PARAMS, 'positions')
    if len(values) > part['max_card']:
        raise Refused(ERR_FULL_FLAG, 'full')
    out = []
    for value in values:
        if (type(value) not in (list, tuple) or len(value) != 2
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in value)):
            raise Refused(ERR_PARAMS, 'position')
        position = [float(v) for v in value]
        if position in out:
            raise Refused(ERR_PARAMS, 'duplicate_position')
        out.append(position)
    return out


def _add_flags(state, board, saiji, part_id, rolls, positions, *, level, stuff_no, now):
    flags = board.setdefault(saiji, {}).setdefault(part_id, {})
    # recruit_count persists across claims and seasons and advances once
    # per flag on both boards. Never reuse the last collected flag ID.
    start = max(state[OBJ].get('recruit_count', state[DRAW]['accumulative_draw_count']),
                max(flags, default=0))
    ids = []
    for flag_id, (position, (card, kachi)) in enumerate(zip(positions, rolls, strict=True), start + 1):
        flags[flag_id] = {'position': position, 'card_id': card, 'level': level, 'kachi_id': kachi,
                          'finish_ts': now + SERVER_DRAFT_POLICY['flag_wait_seconds'],
                          'stuff_no': stuff_no}
        ids.append(flag_id)
    return ids


def _room(board, saiji, part_id, part, positions):
    flags = board.get(saiji, {}).get(part_id, {})
    if len(flags) + len(positions) > part['max_card']:
        raise Refused(ERR_FULL_FLAG, 'full')
    if any(flag['position'] in positions for flag in flags.values()):
        raise Refused(ERR_PARAMS, 'duplicate_position')


def _placed(state, tw, flag_ids):
    """A paid/free roll advances 9309 once, including duplicates. Collecting it cannot."""
    state[OBJ].setdefault('recruit_count', state[DRAW]['accumulative_draw_count'])
    state[DRAW]['accumulative_draw_count'] += len(flag_ids)
    state[OBJ]['recruit_count'] += len(flag_ids)
    return {'flag_ids': flag_ids, 'modified': tasks.mark(state, tw)}


# Normal pool ---------------------------------------------------------------------------------

def place(state, tw, stuff_no, part_id, positions, is_free, select, *, season, now, rng=None):
    _sect(state)
    rng = rng or _RNG
    if type(is_free) not in (bool, int) or is_free not in (0, 1):
        raise Refused(ERR_PARAMS, 'is_free')
    select = _select(select, season)
    stuff, part = _stuff(tw, stuff_no), _part(tw, part_id)
    positions = _positions(positions, part)
    belong = stuff['saiji_belong']
    if belong != -1 and belong <= select and belong != season['saiji']:
        raise Refused(ERR_STUFF_NOT_IN_NOW_SEASON, 'stuff_season')
    rows = season_pool(tw, part, select, season)
    if not rows:
        raise Refused(ERR_NOT_PART, 'empty_pool')
    if not any(stuff_no in row['extract_item'] for row in rows):
        raise Refused(ERR_STUFF_NOT_USE_FOR_THIS_KACHI, 'stuff_pool')
    data = draw_data(state, season)
    free_key = stuff.get('free_group') or stuff_no
    if is_free:
        if select != season['saiji']:
            raise Refused(ERR_FREE_NOT_IN_NOW_SEASON, 'free_season')
        wait = stuff.get('free_time', 72)
        if stuff.get('free_cost', 0) <= 0 or wait <= 0:
            raise Refused(ERR_NOT_FREE, 'no_free_draw')
        if now - data['free_draw_ts'].get(free_key, 0) < wait * 3600:
            raise Refused(ERR_NOT_FREE, 'free_cooldown')
    _room(data[BOARD], select, part_id, part, positions)
    paid = len(positions) - bool(is_free)
    consume(state, stuff_no, paid * stuff['per_cost'], ERR_NOT_ENOUGH_STUFF)
    if is_free:
        data['free_draw_ts'][free_key] = now

    by_level = _by_level(tw, 'zongmen_draw_card',
                         [(row['kachi_id'], row['kachi_id']) for row in rows])
    misc = tw.rows['zongmen_card_misc'][1]
    pity = data['season_to_not_get_count']
    rolls = []
    for _ in positions:
        card = None
        if data['is_first_draw']:
            pool = {c: k for cards in by_level.values() for c, k in cards.items()}
            first = {school: c for school, c in misc['first_card'] if c in pool}
            if first:
                card = first[_weighted(rng, _school_weights(part, set(first)))]
                kachi = pool[card]
            data['is_first_draw'] = 0
        if card is None:
            card, kachi = _roll(tw, rng, part, by_level, stuff['level_weight'])
        count = pity.get(select, 0)
        rare = tw.rows['zongmen_card'][card]['card_level'] in misc['normal_if']
        pity[select] = 0 if rare and count < misc['normal_baodi_num'] else count + 1
        rolls.append((card, kachi))
    flags = _add_flags(state, data[BOARD], select, part_id, rolls, positions,
                       level=base_level(tw, season), stuff_no=stuff_no, now=now)
    return _placed(state, tw, flags)


def _claim_flags(state, tw, flags, ids, now):
    if (type(ids) not in (list, tuple) or not ids or len(ids) > len(flags)
            or any(type(i) is not int for i in ids)
            or len(set(ids)) != len(ids) or any(i not in flags for i in ids)):
        raise Refused(ERR_PARAMS, 'flag_ids')
    if any(flags[i]['finish_ts'] > now for i in ids):
        raise Refused(ERR_TIME_GET, 'not_finished')
    cards, informs = {}, []
    for flag_id in ids:
        flag = flags.pop(flag_id)
        new = obtain(state, tw, flag['card_id'], flag['level'])
        cards[flag_id] = {'card_id': flag['card_id'], 'is_zhuan_hua': not new, 'draw_ts': now}
        informs.append([flag['card_id'], flag['level'], 1, int(new)])
    return {'flag_id_to_data': cards, 'informs': informs, 'modified': tasks.mark(state, tw)}


def claim(state, tw, part_id, ids, select, *, season, now):
    _sect(state)
    select = _select(select, season)
    _part(tw, part_id)
    flags = draw_data(state, season)[BOARD].get(select, {}).get(part_id, {})
    return _claim_flags(state, tw, flags, ids, now)


def pity(state, tw, select, part_id, *, season, now, rng=None):
    _sect(state)
    rng = rng or _RNG
    select = _select(select, season)
    part = _part(tw, part_id)
    rows = season_pool(tw, part, select, season)
    if not rows:
        raise Refused(ERR_NOT_PART, 'empty_pool')
    data = draw_data(state, season)
    misc = tw.rows['zongmen_card_misc'][1]
    if data['season_to_not_get_count'].get(select, 0) < misc['normal_baodi_num']:
        raise Refused(ERR_NOT_ENOUGH_COUNT_NORMAL, 'pity_count')
    by_level = _by_level(tw, 'zongmen_draw_card',
                         [(row['kachi_id'], row['kachi_id']) for row in rows])
    card, _ = _roll(tw, rng, part, by_level, misc['baodi_weight'])
    data['season_to_not_get_count'][select] = 0
    level = base_level(tw, season)
    new = obtain(state, tw, card, level)
    return {'card_id': card, 'is_zhuan_hua': not new, 'informs': [[card, level, 1, int(new)]],
            'modified': tasks.mark(state, tw)}


def accumulative_reward(state, tw, limit, *, season, normal_items):
    _sect(state)
    data = draw_data(state, season)
    row = tw.rows['zongmen_draw_card_accumulative_reward'].get(season['saiji'])
    reward = dict(row['reward_with_times']).get(limit) if row and type(limit) is int else None
    if reward is None:
        raise Refused(ERR_NOT_HAS_REWARD, 'no_reward')
    if data['accumulative_draw_count'] < limit:
        raise Refused(ERR_NOT_ENOUGH_DRAW_COUNT, 'draw_count')
    if data['accumulative_reward'].get(limit):
        raise Refused(ERR_REWARD_HAS_GET, 'claimed')
    tasks.grant(state, tw, reward, normal_items)
    data['accumulative_reward'][limit] = 1
    return {}


# Limited pools -------------------------------------------------------------------------------

def limit_row(tw, pool_no, season, now):
    """The limited pool row when it is listed for the season and inside its window."""
    row = tw.rows['zongmen_draw_limit_card_data'].get(pool_no)
    listed = tw.rows['zongmen_draw_limit_card_index'].get(season['saiji'], {}).get('id_list', ())
    if row is None or pool_no not in listed or season['saiji'] not in row['saiji']:
        raise Refused(ERR_NOT_LIMIT_OPEN, 'limit_pool')
    start, end = (datetime(*row[key], tzinfo=TW_ZONE).timestamp()
                  for key in ('open_time', 'end_time'))
    if not start <= now <= end:
        raise Refused(ERR_NOT_LIMIT_OPEN, 'limit_window')
    return row


def place_limit(state, tw, pool_no, positions, stuff_no, *, season, now, rng=None):
    _sect(state)
    rng = rng or _RNG
    row = limit_row(tw, pool_no, season, now)
    stuff = _stuff(tw, stuff_no)
    if stuff_no not in row['extract_item']:
        raise Refused(ERR_STUFF_NOT_USE_FOR_THIS_KACHI, 'stuff_pool')
    area, part = row['area'], _part(tw, row['area'])
    positions = _positions(positions, part)
    data = draw_data(state, season)
    record = data['limit_kachi_id_to_data'].get(pool_no, {'not_get_count': 0, 'draw_count': 0})
    if record['draw_count'] + len(positions) > row['extract_max_times']:
        raise Refused(ERR_DRAW_COUNT_FULL, 'pool_exhausted')
    _room(data[LIMIT_BOARD], season['saiji'], area, part, positions)
    consume(state, stuff_no, len(positions) * stuff['per_cost'], ERR_NOT_ENOUGH_STUFF)

    by_level = _by_level(tw, 'zongmen_draw_limit_card', [(pool_no, pool_no)])
    rolls = []
    for _ in positions:
        card, kachi = _roll(tw, rng, part, by_level, stuff['level_weight'])
        rare = tw.rows['zongmen_card'][card]['card_level'] in row['limit_if']
        missed = record['not_get_count']
        record['not_get_count'] = 0 if rare and missed < row['limit_baodi_num'] else missed + 1
        rolls.append((card, kachi))
    record['draw_count'] += len(positions)
    data['limit_kachi_id_to_data'][pool_no] = record
    flags = _add_flags(state, data[LIMIT_BOARD], season['saiji'], area, rolls, positions,
                       level=base_level(tw, season), stuff_no=stuff_no, now=now)
    return _placed(state, tw, flags)


def claim_limit(state, tw, area, ids, *, season, now):
    """The request names no season, so the board holding these flags is used."""
    _sect(state)
    _part(tw, area)
    boards = [parts.get(area, {}) for parts in draw_data(state, season)[LIMIT_BOARD].values()]
    flags = next((board for board in boards
                  if type(ids) in (list, tuple) and ids and len(ids) <= len(board)
                  and all(type(i) is int and i in board for i in ids)), {})
    return _claim_flags(state, tw, flags, ids, now)


def limit_reward(state, tw, pool_no, *, season, now, normal_items):
    _sect(state)
    row = limit_row(tw, pool_no, season, now)
    data = draw_data(state, season)
    if data['limit_reward_got'].get(pool_no):
        raise Refused(ERR_HAS_GET_REWARD, 'claimed')
    record = data['limit_kachi_id_to_data'].get(pool_no, {})
    if record.get('not_get_count', 0) < row['limit_baodi_num']:
        raise Refused(ERR_NOT_ENOUGH_COUNT, 'miss_count')
    for reward in row['baodi_value']:
        tasks.grant(state, tw, reward, normal_items)
    record['not_get_count'] = 0
    data['limit_reward_got'][pool_no] = 1
    return {}
