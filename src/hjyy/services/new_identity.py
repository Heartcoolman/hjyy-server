"""行当 choice and switching, TW 63.1.1.79. server-only draft.

Client evidence:
- ALL_NEW_IDENTITY = (1, 2, 3, 4): new_identity_select rows 神厨, 摸金校尉,
  大亨, 豪侠 with level 30, start_jingli 700, money_change_identity (2, 2000)
  and cost_change_identity (357038, 1). Opening row new_identity[152] level 30.
- identity_service.switch_identity picks switch_type: 0 when there is no current
  one or version_two_switch_times is 0; else 1 (银两) for a never-tried one and
  2 (转业文书) for one in history_new_identity. A non-zero
  new_identity_change_cd blocks the request locally (152205).
- new_identity_confirm_identity(identity, switch_type); imp_identity reads
  new_identity_do_event {error, event: 1, data} after the synced identity.
- identity_get_all_count(); identity_new_choose reads identity_do_event
  {event: 8, errcode: 1, data: {count_info: {identity: players}}}.

Inference (not in the archive): text_msg[152116] "每周只能切换一次" is applied to
paid switches as a cooldown ending at next Monday 05:00; start_jingli is set on
the first join only; every confirmed choice counts in version_two_switch_times;
each 行当 starts at level 1 (new_identity_attr["1_1"].exp is 0).
Gaps: 绝活 production and energy recovery.
"""
from datetime import datetime, time, timedelta

from .cycled_tasks import _consume
from .day_play import DAY_PLAY, TZ, credit, game_day

OPEN_RULE = 152
IDENTITIES = (1, 2, 3, 4)
E_CONFIRM, E_COUNT, COUNT_OK = 1, 8, 1
OK = 0
HAS_IDENTITY, NOT_ENOUGH_LEVEL = 136170, 136173
IN_CD, TYPE_INVALID, LACK_MONEY, LACK_STUFF = 152205, 152206, 152207, 152208
FREE, MONEY, DOCUMENT = 0, 1, 2
SILVER = 2
# identity.py property of each 行当's own level.
LEVEL_FIELDS = {1: 'new_identity_level', 2: 'grave_robber_level', 3: 'trader_level', 4: 'haoxia_level'}


def next_week(tw, now):
    """Timestamp of the next Monday 05:00, using the server game day."""
    day = game_day(tw, now)
    monday = day + timedelta(days=7 - day.weekday())
    return int(datetime.combine(monday, time(5), TZ).timestamp())


def expire(state, now):
    if state['new_identity_change_cd'] and now >= state['new_identity_change_cd']:
        state['new_identity_change_cd'] = 0


def ensure_level(state):
    field = LEVEL_FIELDS.get(state['new_identity'])
    if field and not state[field]:
        state[field] = 1


def switch_type(state, identity):
    if not state['new_identity'] or not state['version_two_switch_times']:
        return FREE
    return DOCUMENT if identity in state['history_new_identity'] else MONEY


def confirm(data, tw, identity, kind, now):
    """Errcode. On OK the choice and its cost are applied to `data`."""
    if identity not in IDENTITIES:
        return TYPE_INVALID
    row = tw.get('new_identity_select', identity)
    rule = tw.get('gameplay_opening_rule', OPEN_RULE)
    if rule['button_id'] != 'new_identity':
        return TYPE_INVALID
    if data['base']['level'] < max(row['level'], rule['level']):
        return NOT_ENOUGH_LEVEL
    state = data['identity']
    expire(state, now)
    if state['new_identity'] == identity:
        return HAS_IDENTITY
    if state['new_identity_change_cd']:
        return IN_CD
    if kind != switch_type(state, identity):
        return TYPE_INVALID
    if kind == MONEY:
        currency, amount = row['money_change_identity']
        if currency != SILVER:
            return TYPE_INVALID
        if data['base'].get('silver', 0) < amount:
            return LACK_MONEY
        data['base']['silver'] -= amount
    elif kind == DOCUMENT:
        number, count = row['cost_change_identity']
        if not _consume(data, number, count):
            return LACK_STUFF
    # play_index[48] 加入行当. SERVER_DRAFT_POLICY: pay only on a first
    # successful join. A paid switch, re-login or panel visit is not a join.
    first = not state['new_identity'] and not state['history_new_identity']
    state['new_identity'] = identity
    ensure_level(state)
    # chef_cook_process.get_activity_need indexes learned skills directly.
    for skill in tw.rows['new_identity_init_skill'].get(identity, {}).get('init_id_skill', ()):
        state.setdefault('new_skill_cultivate', {}).setdefault(skill, 1)
    if identity not in state['history_new_identity']:
        state['history_new_identity'].append(identity)
    state['version_two_switch_times'] += 1
    if kind != FREE:
        state['new_identity_change_cd'] = next_week(tw, now)
    if not state['jingli_last_check_ts']:
        state['new_identity_jingli'] = row['start_jingli']
        state['jingli_last_check_ts'] = int(now)
    if first and DAY_PLAY in data:
        credit(data, tw, 48, now)
    return OK
