"""TW 63.1.1.79 sign-in RPCs.

Android verified: signin_signin (docs/wave_android.md).
Other paths remain server-only draft.

Evidence: rpc.tsv C2S signin_signin(), signin_retroactive(), signin_week_reward(),
signin_login_reward(day); sign_service.py:142 reads signin_do_event(data) with
event, errcode and data for events 1, 2, 6 and 9.
"""
import time

from hjyy.entities.avatar_members.registry import Method
from hjyy.services import day_play, signin
from hjyy.sync.daily import SIGNIN, supports_bound_items
from hjyy.sync.schema import View


async def _call(session, name, event, operate):
    async with day_play.owner(session, SIGNIN, name) as player:
        if player is None:
            return
        tw, now = session.app.world.tw, time.time()
        bound = supports_bound_items(player.actor.properties.schema)
        # play_index[193] is the sign-in entry, open at level 1.
        entry = tw.get('play_index', 193)
        if player.actor.properties.snapshot_root('base', View.OWNER)['level'] < max(
                entry['open_level'], entry['require_level']):
            day_play.gap(session, name, 'signin_level')
            return

        def prepare(data):
            day_play.refresh(data, tw, now)
            signin.refresh(data, tw, now)

        await day_play.transact(session, player, name, prepare,
                                lambda data: operate(data, tw, now, bound),
                                lambda code, data: [signin.event(event, code)])


async def sign(session, name, args):
    await _call(session, name, signin.E_SIGNIN,
                lambda data, tw, now, bound: signin.signin(data, tw, now, bound=bound))


async def retroactive(session, name, args):
    await _call(session, name, signin.E_ERTROACTIVE,
                lambda data, tw, now, bound: signin.retroactive(data, tw, now, bound=bound))


async def week_reward(session, name, args):
    await _call(session, name, signin.E_WEEK_REWARD,
                lambda data, tw, now, bound: signin.week_reward(data, tw, bound=bound, now=now))


async def login_reward(session, name, args):
    if len(args) != 1 or type(args[0]) is not int:
        day_play.gap(session, name, 'invalid_argument')
        return
    await _call(session, name, signin.E_LOGIN_REWARD,
                lambda data, tw, now, bound: signin.login_reward(data, tw, args[0], bound=bound))


ROUTES = {
    'signin_signin': Method(sign, (0,), 'catalog'),
    'signin_retroactive': Method(retroactive, (0,), 'catalog'),
    'signin_week_reward': Method(week_reward, (0,), 'catalog'),
    'signin_login_reward': Method(login_reward, (1,), 'catalog'),
}
