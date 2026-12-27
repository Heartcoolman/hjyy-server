"""每日一卦 (福缘占卜), TW 63.1.1.79. server-only draft.

Client evidence:
- divine_select.py:52 shows fuyuan_divine_price[type].moneys[divine_count] (the
  last entry beyond the end); _on_btn_click refuses today_divine >= 0 (115009)
  and a teller already in fuyuan_data.npcs (115007).
- divine_service sends fuyuan_divine(npc_no, type 0..3); divine_write_panel reads
  ldata[0] of rpc_fuyuan_divine(err, ldata) as a fuyuan_divine_settings key.
- divine_result sends fuyuan_divine_accept() on 认卦; giving up sends nothing, so
  the fee and the teller are recorded when drawing.
- fuyuan_draw_param[1] lists the ten tellers with their scenes and positions.
- text_msg[118121]: one draw per teller per day, none after accepting, paid in 铜钱.
- play_index[65]: level 30, daily_max 1; rows reward_id -> rewards[55217].

Inference (not in the archive): the draw is a weighted pick among rows matching
the level and weekday (Monday 1), weight plus the choose_weight increments of the
chosen type; reward and liveness are granted on accept; the day turns at the
refresh_config default (05:00). char_weight remains unknown.
- fuyuan_divine_settings.buff_id -> buffs["No_1"]. All 101 referenced buffs
  use rm_cond=3 without a duration. text_msg[118121] describes today's sign.
  SERVER_DRAFT_POLICY: use the daily boundary as expiry, derived from the
  persisted today_divine and ts_refresh, never from a new login timestamp.
  Only rewards.buff_reward pairs authorize rewards, never parsed flavor text.
"""
from datetime import datetime, time, timedelta
import math

from . import day_play
from .consumables import roll_reward
from .day_play import RANDOM, game_day
from .mail import apply_reward

PLAY_NO = 65
NEAR = 10.0
OK = 0
LACK_GOLD, BAG_FULL = 22, 119
NONE, NO_TELLER, TELLER_USED, NO_LAST, ACCEPTED, LEVEL = (
    115005, 115006, 115007, 115008, 115009, 115034)


def level_required(tw):
    row = tw.get('play_index', PLAY_NO)
    return max(row['open_level'], row['require_level'])


def teller(tw, npc_no):
    """(scene, position) of a listed teller, or None."""
    row = tw.get('fuyuan_draw_param', 1)
    for number, scene, position in zip(row['npc_id'], row['npc_scene'], row['position'], strict=True):
        if number == npc_no:
            return scene, position
    return None


def near(tw, npc_no, scene, xyz):
    found = teller(tw, npc_no)
    return bool(found) and found[0] == scene and math.dist(found[1], xyz) <= NEAR


def price(tw, kind, count):
    moneys = tw.get('fuyuan_divine_price', kind)['moneys']
    return moneys[count] if 0 <= count < len(moneys) else moneys[-1]


def candidates(tw, level, weekday, kind):
    result = []
    for number, row in sorted(tw.rows['fuyuan_divine_settings'].items()):
        low, high = row['level']
        if (not low <= level <= high or weekday not in row.get('day', (weekday,))
                or row.get('sexual', 0)):
            continue
        weight = row['weight'] + sum(delta for k, delta in row.get('choose_weight', ()) if k == kind)
        if weight > 0:
            result.append((number, weight))
    return result


def refresh(data, tw, now):
    state = data['fuyuan_data']
    today = game_day(tw, now).toordinal()
    if state['ts_refresh'] < today:
        state.update(npcs={}, divine_count=0, last_divine=-1, today_divine=-1, ts_refresh=today)
    return state


def active_buffs(data, tw, now):
    """Read-only. A stale receipt is inert even before the next daily refresh."""
    state = data.get('fuyuan_data', {})
    if state.get('ts_refresh') != game_day(tw, now).toordinal():
        return ()
    row = tw.rows['fuyuan_divine_settings'].get(state.get('today_divine'))
    if not row:
        return ()
    return tuple(n for n in row.get('buff_id', ())
                 if tw.rows['buffs'].get(f'{n}_1', {}).get('No') == n)


def summary(data, tw, now):
    ids = active_buffs(data, tw, now)
    if not ids:
        return {}
    sign = data['fuyuan_data']['today_divine']
    row = tw.get('fuyuan_divine_settings', sign)
    boundary = time(*tw.get('refresh_config', 1)['default_refresh_time'])
    end = datetime.combine(game_day(tw, now) + timedelta(days=1), boundary, day_play.TZ)
    return dict(sign=sign, effect=row['effect_des'], expires_at=int(end.timestamp()),
                buffs=tuple((n, tw.get('buffs', f'{n}_1')['name']) for n in ids))


def bonus_rewards(data, tw, reward_no, now):
    active = active_buffs(data, tw, now)
    return tuple(extra for buff, extra in tw.get('rewards', reward_no).get('buff_reward', ())
                 if buff in active)


def draw(data, tw, npc_no, kind, now, rng=RANDOM):
    """(errcode, drawn number). The caller has checked the teller is at hand."""
    state = refresh(data, tw, now)
    level = data['base']['level']
    if level < level_required(tw):
        return LEVEL, None
    if type(kind) is not int or kind not in tw.rows['fuyuan_divine_price']:
        return NONE, None
    if teller(tw, npc_no) is None:
        return NO_TELLER, None
    if state['today_divine'] >= 0:
        return ACCEPTED, None
    if npc_no in state['npcs']:
        return TELLER_USED, None
    rows = candidates(tw, level, game_day(tw, now).isoweekday(), kind)
    if not rows:
        return NONE, None
    fee = price(tw, kind, state['divine_count'])
    if data['base'].get('gold', 0) < fee:
        return LACK_GOLD, None
    numbers, weights = zip(*rows)
    number = rng.choices(numbers, weights=weights)[0]
    data['base']['gold'] -= fee
    state['npcs'][npc_no] = 1
    state['divine_count'] += 1
    state['last_divine'] = number
    return OK, number


def accept(data, world, now):
    """(errcode, accepted number). Grants rewards[reward_id] and liveness once."""
    tw = world.tw
    state = refresh(data, tw, now)
    if data['base']['level'] < level_required(tw):
        return LEVEL, None
    if state['today_divine'] >= 0:
        return ACCEPTED, None
    number = state['last_divine']
    if number < 0:
        return NO_LAST, None
    reward_no, = tw.get('fuyuan_divine_settings', number)['reward_id']
    row = tw.get('rewards', reward_no)
    reward = roll_reward(tw, row, 1)
    if 'exp' in row:
        low, high = row['exp']
        reward['exp'] = low if low == high else RANDOM.randint(low, high)
    try:
        apply_reward(world, data, reward)
    except ValueError:
        return BAG_FULL, None
    state['today_divine'] = number
    day_play.credit(data, tw, PLAY_NO, now)
    return OK, number
