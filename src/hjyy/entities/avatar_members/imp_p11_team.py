"""TW 63.1.1.79 server-only draft. Existing imp_team owns applications and auto.
imp_phone_cleanup owns damage_stat_clear_self. No generic match_match route here.
"""
from hjyy.services import p11_spar, p11_team, p11_team_dummy, p11_team_stats
from .registry import Method


async def request(session, name, args):
    manager = getattr(session.app.world, 'p11_team', None)
    if manager is not None and session.state == 'IN_GAME':
        await manager.request(session, name, args)


ROUTES = {name: Method(request, (arity,), 'catalog')
          for name, arity in {**{k: n for k, (n, _) in p11_team.CALLS.items()},
                              **p11_spar.CALLS, **p11_team_stats.CALLS, **p11_team_dummy.CALLS}.items()}
