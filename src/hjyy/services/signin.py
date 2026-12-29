"""TW 63.1.1.79 daily sign-in, retroactive sign-in and weekly rewards.

Android verified: daily sign-in (docs/wave_android.md).
Other paths remain server-only draft.

Client contract (direct evidence)
- client/service/signin/sign_service.py: :75 signin_signin(), :81
  signin_retroactive(), :409 signin_login_reward(day), :450 signin_week_reward().
  :142 signin_do_event reads event/errcode/data; events come from
  common/consts/signin_consts (1, 2, 6, 9).
- :87 can_signin reads signin_tag[str(day)]; :96 can_re_signin checks, in this
  order, a retroactive today, retroactive_count >= signin[1].retroactive_num,
  day_play liveness < signin[1].active, then the nearest unsigned day of this
  month, else an unsigned weekday of this week (Monday = 0).
- gui/controller/perk/gift_sign2: signin_tag 1 = signed, 2 = retroactive.
- signin[1].info: a day of the previous month only counts for the week streak.
- signin_reward is keyed month * 100 + day (366 rows); signin_week 3/5/7 days
  give rewards 61599..61601; signin_continue[day].bonus backs login rewards.

Inference
- signin_tag is per month and week_signin_tag/week_has_reward per week, both
  cleared by the server. Retroactive signing requires today to be signed, as the
  client only offers it then.

SERVER_DRAFT_POLICY (config/draft_rewards.json)
- The reset period of retroactive_count is not in the archive (signin[1] gives
  retroactive_num 30 only). retroactive_reset 'month' clears it on a new calendar
  month, 'never' keeps it.

Gaps
- login_day is counted by the original server; it is not incremented here.
- signin_reward[114, 229, ...] names 500047 "禁交易" but carries the base
  number. Preserve the stated restriction via bind_items[10500047] only.
"""
from hjyy.services import draft_policy
from hjyy.services.day_play import (
    BAG_FULL, BIND_OFFSET, OK, Unsupported, grant, game_day, liveness, roll, week_of,
)
from hjyy.sync.daily import SIGNIN
from hjyy.sync.live import FieldError

# common/consts/signin_consts
E_SIGNIN, E_ERTROACTIVE, E_LOGIN_REWARD, E_WEEK_REWARD = 1, 2, 6, 9
# common/errcode
HAS_SIGNIN, NO_ERTROACTIVE, MORE_THAN_ERTROACTIVE = 113048, 113049, 113050
LIVENESS_LIMIT, ERTROACTIVE_LIMIT = 113051, 113052
LOGIN_DAY_LIMIT, LOGIN_HAS_REWARD = 132001, 132002
WEEK_ALL_FINISH, WEEK_DAY_LIMIT = 132004, 132005
SIGNED, RETRO = 1, 2


def _stale(data, tw, today):
    # signin_tag is keyed only by day-of-month. A previous month's day
    # must never be looked up or inserted in the current month's map.
    state = data[SIGNIN]
    latest = max(state['refresh_time'], state['week_refresh_time'],
                 data.get('day_play', {}).get('refresh_time', 0))
    return latest and game_day(tw, latest) > today


def refresh(data, tw, now):
    """Clear the month and week marks once their period has passed."""
    state, today = data[SIGNIN], game_day(tw, now)
    seen = game_day(tw, state['refresh_time']) if state['refresh_time'] else None
    if seen == today or _stale(data, tw, today):
        return False
    if seen is not None and (seen.year, seen.month) != (today.year, today.month):
        state['signin_tag'] = {}
        if draft_policy.load()['signin']['retroactive_reset'] == 'month':
            state['retroactive_count'] = 0
    marked = state['week_refresh_time']
    if not marked or week_of(game_day(tw, marked)) != week_of(today):
        if marked:
            state['week_signin_tag'] = {}
            state['week_has_reward'] = 0
        state['week_refresh_time'] = int(now)
    state['refresh_time'] = int(now)
    return True


def max_week_days(tags):
    """property_define/avatar/signin.py max_week_days: longest consecutive run."""
    best = run = 0
    for weekday in range(7):
        run = run + 1 if tags.get(weekday) else 0
        best = max(best, run)
    return best


def _day_reward(data, tw, date, bound):
    row = tw.get('signin_reward', date.month * 100 + date.day)
    number = row['reward_no']
    if '禁交易' in row['reward_name']:
        key = number if number >= BIND_OFFSET else number + BIND_OFFSET
        binding = tw.rows['bind_items'].get(key)
        if not binding or binding['related_real_stuff_id'] != number % BIND_OFFSET:
            raise Unsupported('missing_signin_bind_item')
        number = key
    grant(data, tw, {number: row['reward_num']}, bound=bound)


def _rewards(data, tw, reward_ids, bound):
    items, level = {}, data['base']['level']
    for reward_id in reward_ids if type(reward_ids) is tuple else (reward_ids,):
        roll(tw, reward_id, level, into=items)
    grant(data, tw, items, bound=bound)


def signin(data, tw, now, *, bound):
    state, today = data[SIGNIN], game_day(tw, now)
    key = str(today.day)
    if _stale(data, tw, today) or state['signin_tag'].get(key):
        return HAS_SIGNIN
    try:
        _day_reward(data, tw, today, bound)
    except FieldError:
        return BAG_FULL
    state['signin_tag'][key] = SIGNED
    state['week_signin_tag'][today.weekday()] = True
    return OK


def retroactive(data, tw, now, *, bound):
    """Sign the nearest missed day of this month, else one missed weekday."""
    state, today = data[SIGNIN], game_day(tw, now)
    config = tw.get('signin', 1)
    last = state['last_retroactive_time']
    if _stale(data, tw, today) or last and game_day(tw, last) >= today:
        return ERTROACTIVE_LIMIT
    if state['retroactive_count'] >= config['retroactive_num']:
        return MORE_THAN_ERTROACTIVE
    if liveness(data) < config['active']:
        return LIVENESS_LIMIT
    if not state['signin_tag'].get(str(today.day)):
        return NO_ERTROACTIVE
    missed = next((day for day in range(today.day, 0, -1)
                   if not state['signin_tag'].get(str(day))), None)
    if missed is not None:
        date = today.replace(day=missed)
        try:
            _day_reward(data, tw, date, bound)
        except FieldError:
            return BAG_FULL
        state['signin_tag'][str(missed)] = RETRO
        if week_of(date) == week_of(today):
            state['week_signin_tag'][date.weekday()] = True
    else:
        weekday = next((index for index in range(today.weekday(), -1, -1)
                        if not state['week_signin_tag'].get(index)), None)
        if weekday is None:
            return HAS_SIGNIN
        state['week_signin_tag'][weekday] = True
    state['retroactive_count'] += 1
    state['last_retroactive_time'] = int(now)
    return OK


def week_reward(data, tw, *, bound, now=None):
    """The next unclaimed signin_week tier."""
    state = data[SIGNIN]
    if now is not None and _stale(data, tw, game_day(tw, now)):
        return WEEK_DAY_LIMIT
    tier = state['week_has_reward'] + 1
    row = tw.rows['signin_week'].get(tier)
    if row is None:
        return WEEK_ALL_FINISH
    if max_week_days(state['week_signin_tag']) < row['day_num']:
        return WEEK_DAY_LIMIT
    try:
        _rewards(data, tw, row['props_id'], bound)
    except FieldError:
        return BAG_FULL
    state['week_has_reward'] = tier
    return OK


def login_reward(data, tw, day, *, bound):
    state = data[SIGNIN]
    row = tw.rows['signin_continue'].get(day)
    if not row or not row.get('bonus') or state['login_day'] < day:
        return LOGIN_DAY_LIMIT
    if day in state['login_has_reward']:
        return LOGIN_HAS_REWARD
    try:
        _rewards(data, tw, row['bonus'], bound)
    except FieldError:
        return BAG_FULL
    state['login_has_reward'][day] = 1
    return OK


def event(number, code):
    """signin_do_event payload. The client reads event and errcode only."""
    return 'signin_do_event', dict(event=number, errcode=code, data={})
