"""TW 63.1.1.79 gifts. Contract and inference limits in docs/tw_gifts.md."""
from datetime import datetime, timedelta

from hjyy.sync.gifts import BANK, MALL, ONLINE, RED
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from . import day_play
from .tables import TableError

# common/errcode.py:21,27,31,54,1445–1446,1708–1709
INVALID, FORBIDDEN, SYS_D = 3, 6, 800004
NOT_FREE, COOLDOWN = 116052, 116049
NOT_READY, ALREADY = 20301, 20302


def login(data, now):
    """Existing characters keep their gifts and locks. Never accrue offline time."""
    now = int(now)
    data.setdefault(MALL, {}).setdefault('ts_gift_fetch', {})
    data.setdefault(BANK, dict(principal=0, interest=0, principal_jy=0,
                               interest_jy=0, open_jieyuan_fund=False))
    # avatar/hongbao.py:11. An undated legacy claim remains counted until
    # the next refresh, instead of being forgotten on the first refresh RPC.
    red = data.setdefault(RED, {})
    received = red.setdefault('hongbao_current_get', {})
    sent = red.setdefault('hongbao_current_send', {})
    if not red.get('hongbao_refresh_time'):
        red['hongbao_refresh_time'] = now if received or sent else 0

    # OnlineGiftProp:18–45. A present root can lack individual fields.
    # Anchor an undated claim to the last calculation, or today if unknown.
    state = data.setdefault(ONLINE, {})
    state.setdefault('online_time', 0)
    state.setdefault('fetched_gifts', {})
    if not state.get('ts_day_refresh'):
        last = state.get('ts_last_cal') or now
        state['ts_day_refresh'] = int((_midnight(min(last, now)) + timedelta(days=1)).timestamp())
    state['ts_last_cal'] = now
    advance(state, now)


def _midnight(now):
    return datetime.fromtimestamp(now, day_play.TZ).replace(hour=0, minute=0, second=0)


def advance(state, now):
    """OnlineGiftProp.check_refresh, extended to a server login spanning several days."""
    if now >= state['ts_day_refresh']:
        # OnlineGiftService subscribes to SignService's midnight E_DAY_CHANGE.
        start = _midnight(now)
        state['online_time'] = 0
        state['fetched_gifts'].clear()
        state['ts_last_cal'] = max(int(start.timestamp()), state['ts_last_cal'])
        state['ts_day_refresh'] = int((start + timedelta(days=1)).timestamp())
    elapsed = max(0, now - state['ts_last_cal'])
    state['online_time'] += elapsed
    state['ts_last_cal'] += elapsed


def logout_change(player, ended):
    props = player.actor.properties
    if not props.has_root(ONLINE) or props.snapshot_root(ONLINE, View.OWNER)['ts_last_cal'] >= int(ended):
        return None

    def save(data):
        advance(data[ONLINE], int(ended))
        return b'online_gift_logout'
    return save


def claim(data, tw, root, key, now, *, bound):
    """Only mutate a claim marker after the entire award fits in the bag."""
    state = data[root]
    table = 'mall_items_gift' if root == MALL else 'online_gifts'
    if table not in tw.rows:
        raise day_play.Unsupported('missing_' + table)
    row = tw.rows[table].get(key)
    if not row or row['id'] != key:
        return SYS_D if root == MALL else INVALID
    if root == MALL:
        if not row['can_be_free']:
            return NOT_FREE
        if now < state['ts_gift_fetch'].get(key, 0):
            return COOLDOWN
        items = {row['stuff_no']: 1}
    else:
        if key in state['fetched_gifts']:
            return ALREADY
        if state['online_time'] < row['online_time'] * 60:
            return NOT_READY
        items = {}
        for reward in row['online_award_id']:
            day_play.roll(tw, reward, data['base']['level'], into=items)
        if not items:
            raise TableError('online_gifts', key, reason='missing_reward')
    try:
        day_play.grant(data, tw, items, bound=bound)
    except FieldError:
        return day_play.BAG_FULL
    if root == MALL:
        state['ts_gift_fetch'][key] = now + row['free_cooldown']
    else:
        state['fetched_gifts'][key] = 1
    return day_play.OK
