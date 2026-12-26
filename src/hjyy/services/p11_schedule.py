"""Permanent TW activities only, 63.1.1.79. server-only draft.

day_play_service.py:408–457,479,564,613,657,691–737 checks school, open
task, weekday after subtracting refresh_config[1], time_limit and up to three
daily intervals, team size, liveness and play_special_open_rule. Identity -1
means no profession yet and 99 means any profession. Open windows wrap past
midnight in Taipei. Specific rooms may impose tighter hours and party limits.

SERVER_DRAFT_POLICY: include the first second of an announced window, exclude
the last. The server can start the first match on the hour even though the UI
tests strict inequality on both ends. A server verdict may arrive after the
window, so only admission checks wall time. No client-set event or timer can
grant completion, issue rewards or open a stopped game.
"""
from datetime import datetime, time, timedelta

from . import day_play


# Whitelist implemented permanent entry points only. This lookup is not the
# festival calendar, and by itself cannot enable a room or its rewards.
PERMANENT = frozenset((
    2, 3, 7, 8, 14, 15, 16, 17, 18, 19, 22, 24, 25, 28, 33, 37, 48, 50,
    52, 62, 65, 68, 106, 124, 129, 178, 272, 274, 314, 331, 334, 455,
    544, 550, 588, 589,
))


def windows(tw, number, day):
    """Return absolute local clock intervals for a game day, in time order."""
    if number not in PERMANENT:
        return ()
    info = tw.get('play_index', number)
    date = datetime.combine(day, time.min, tzinfo=day_play.TZ)
    pivot = tw.get('refresh_config', 1)['default_refresh_time']
    first = date.replace(hour=pivot[0], minute=pivot[1], second=pivot[2])
    last = first + timedelta(days=1)
    days = info.get('require_open_date', ())
    if not info.get('time_limit') or not days:
        return ((first.timestamp(), last.timestamp()),)
    if day.isoweekday() not in days:
        return ()
    offset = days.index(day.isoweekday())
    periods = []
    for tag in ('', '2', '3'):
        starts = info.get('require_open_time' + tag, ())
        if len(starts) <= offset:
            continue
        hour, minute = starts[offset]
        begin = date + timedelta(hours=hour, minutes=minute)
        if begin < first:
            begin += timedelta(days=1)
        end = begin + timedelta(hours=info['require_duration' + tag])
        periods.append((begin.timestamp(), min(end, last).timestamp()))
    if not periods and 'require_open_time' not in info:
        return ((first.timestamp(), last.timestamp()),)
    return tuple(sorted(periods))


def active_window(tw, number, now):
    today = day_play.game_day(tw, now)
    return next((w for w in windows(tw, number, today) if w[0] <= now < w[1]), None)


def next_open(tw, number, now):
    day = day_play.game_day(tw, now)
    for offset in range(8):
        for begin, end in windows(tw, number, day + timedelta(days=offset)):
            if end > now:
                return max(now, begin)
    return None


def admission(tw, data, number, now, *, party_size=0, guild_scenes=()):
    """Server-side diagnostics. Do not send these local labels as wire codes."""
    if number not in PERMANENT:
        return 'unsupported'
    row = tw.get('play_index', number)
    base = data['base']
    level = base['level']
    if (type(level) is not int or level < max(row.get('open_level', 1), row.get('require_level', 1))
            or level > min(129, row.get('max_in_level', 129))):
        return 'level'
    if row.get('school') and base.get('school') not in row['school']:
        return 'school'
    if row.get('open_task') and not data.get('tasks_finish_map', {}).get(row['open_task']):
        return 'task'
    if not active_window(tw, number, now):
        return 'closed'
    if row.get('require_team') and party_size < max(1, row.get('require_players', 1)):
        return 'party'
    special = row.get('open_condition_special_no')
    rule = tw.get('play_special_open_rule', special) if special else {}
    guild = data.get('guild', {})
    titles = rule.get('guild_member', ())
    if titles and (not guild.get('gid') or (999 not in titles and guild.get('gid_title') not in titles)):
        return 'guild'
    if rule.get('guild_fuben_open') and not any(
            scene in (2044, 2071, 2083) and tw.get('scene_info', scene)['level_min'] <= level
            for scene in guild_scenes):
        return 'guild_instance'
    roles = rule.get('hangdang_type', ())
    identity = data.get('identity', {}).get('new_identity', 0)
    if roles and not any((target == -1 and not identity) or (target == 99 and identity)
                         or (target > 0 and target == identity) for target in roles):
        return 'identity'
    required = max(row.get('huoyue_point', 0), rule.get('huoyue_point', 0))
    if required:
        day = data[day_play.DAY_PLAY]
        if (day_play.game_day(tw, day['refresh_time']) != day_play.game_day(tw, now)
                or day_play.liveness(data) < required):
            return 'liveness'
    return None
