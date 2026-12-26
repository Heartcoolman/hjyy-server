"""TW 63.1.1.79 level seal, server-only draft.

server_open_consts.get_server_level_config_key:16 selects a host row;
weather_service._refresh_server_level_ts:65 reads server_level_mode_no,
then server_level_unlock[mode].time_level_N (elapsed days, 05:00).
SERVER_DRAFT_POLICY: private realms use the ordinary host fallback, not
cross-server or ladder remapping. Realm seal and 129 ceiling both apply.
Do not change the client's complete player_exp_level lookup/diagnostics.
"""
from datetime import datetime
import time
from zoneinfo import ZoneInfo

from .tables import TableError, positive

HARD_CAP = 129


def server_days(tw, opened_at, now):
    """Zero-based local opening day. Opening time itself unlocks day zero."""
    if (type(opened_at) is not int or type(now) is not int
            or opened_at < 0 or now < opened_at):
        raise ValueError('Invalid realm opening time')
    zone = ZoneInfo('Asia/Taipei')
    start = datetime.fromtimestamp(opened_at, zone)
    current = datetime.fromtimestamp(now, zone)
    reset = tw.get('refresh_config', 1)['default_refresh_time']
    days = (current.date() - start.date()).days
    return max(0, days - int((current.hour, current.minute, current.second) < reset))


def server_level(tw, hostnum=1, *, open_days, mode=None, level_cap=None):
    """Resolve the current ceiling, without applying unverified EXP modifiers."""
    if not positive(hostnum) or type(open_days) is not int or open_days < 0:
        raise ValueError('Invalid realm or age')
    if mode is None:
        host = hostnum if hostnum in tw.rows['server_level_data'] else (
            2 if 10000 <= hostnum < 11000 else 1)
        mode = tw.get('server_level_data', host)['server_level_mode_no']
    if not positive(mode):
        raise ValueError('Invalid realm level mode')
    schedule = tw.get('server_level_unlock', mode)
    limit = cap_level(HARD_CAP, level_cap)
    for level in range(1, limit + 1):
        day = schedule.get(f'time_level_{level}')
        if type(day) is not int or day < 0 or (level == 1 and day):
            raise TableError('server_level_unlock', mode, reason='invalid_schedule')
        if day > open_days:
            return level - 1
    return limit


def cap_level(level: int, level_cap: int | None) -> int:
    """None lifts a temporary realm seal, never the release ceiling."""
    if level_cap is not None and not positive(level_cap):
        raise TableError('player_exp_level', reason='invalid_level')
    return min(level, level_cap if level_cap is not None else HARD_CAP, HARD_CAP)


def realm_cap(tw, config, now=None):
    """Return the effective player ceiling for this local realm and game day."""
    ceiling = cap_level(HARD_CAP, getattr(config, 'level_cap', None))
    opened = getattr(config, 'server_open_ts', None)
    if opened is None:
        return ceiling
    days = server_days(tw, opened, int(time.time() if now is None else now))
    return server_level(tw, getattr(config, 'server_id', 1), open_days=days,
                        mode=getattr(config, 'server_level_mode', None), level_cap=ceiling)


def effective_level(state, level_cap: int | None) -> int:
    """Character level seen by level-gated checks (capped only when sealed)."""
    return cap_level(state['base']['level'], level_cap)


def exp_ceiling(tw, level_cap: int) -> int:
    """Largest exp whose level_for_exp is still level_cap."""
    if not positive(level_cap):
        raise TableError('player_exp_level', reason='invalid_level')
    cap = min(level_cap, HARD_CAP, len(tw.rows['player_exp_level']))
    # Validate the adjacent rows instead of silently accepting a broken curve.
    tw.level_start(cap)
    return tw.get('player_exp_level', cap)['total_need_exp'] - 1


def grant_exp_capped(tw, base, amount, level_cap=None):
    """Grant positive EXP while keeping level_for_exp(base['exp']) == base['level'].

    Retain progress in the sealed level up to (but excluding) the next level.
    A historical save above a new seal is never rewritten or downgraded.
    """
    if not positive(amount):
        return base
    if base.get('rebirth_level', 0) > 0:
        # Rebirth characters sit on a separate exp curve; leave untouched under seal.
        return base
    current_exp = base['exp']
    if tw.level_for_exp(current_exp) != base['level']:
        raise TableError('player_exp_level', reason='inconsistent_experience')
    ceiling = exp_ceiling(tw, cap_level(HARD_CAP, level_cap))
    target = min(current_exp + amount, ceiling)
    if target <= current_exp:
        return base
    base.update(level=tw.level_for_exp(target), exp=target)
    return base
