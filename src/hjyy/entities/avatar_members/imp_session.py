"""Heartbeat and time are available even with gameplay disabled."""
import math
import time

from .registry import Method

# A local simulator convention only. The TW event ID is unverified.
LOCAL_TIME_EVENT = 900001


async def heartbeat(session, name, args):
    stamp, = args
    if type(stamp) is not int or stamp < 0:
        raise ValueError('Bad heartbeat')
    session.heartbeat('avatar')


async def sync_time(session, name, args):
    stamp, = args
    if not isinstance(stamp, (float, int)) or not math.isfinite(stamp):
        raise ValueError('Bad time sync')
    session.app.counters['time_syncs'] += 1
    if session.is_simulator:
        await session.reply('client_sync', LOCAL_TIME_EVENT,
                            {'s': stamp, 't': time.time(), 'tz': -28800})


ROUTES = {
    'avatar_heart_bit': Method(heartbeat, (1,), 'base'),
    'time_sync': Method(sync_time, (1,), 'base'),
}
