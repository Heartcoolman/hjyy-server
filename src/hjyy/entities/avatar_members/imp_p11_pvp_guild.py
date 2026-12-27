"""TW 63.1.1.79 local PvP, guild warfare and treasure. server-only draft."""
from hjyy.services import p11_battlefield as pvp, p11_treasure_guild_war as svc
from .registry import Method


ROUTES = {
    svc.VAULT_DISPATCH: Method(svc.handle, (0,), 'catalog', ('play_id', 'mem', 'i', 'rewards')),
    svc.VAULT_RECEIVE: Method(svc.handle, (0,), 'catalog'),
    **{name: Method(svc.handle, (n,), 'catalog')
       for name, n in (svc.WAR_METHODS | svc.HUNT_METHODS).items()},
    **{name: Method(pvp.handle, (n,), 'catalog', pvp.KEYWORDS.get(name, ()),
                    alternatives=((3, ()),) if name == 'common_play_do_event' else ())
       for name, n in pvp.REQUESTS.items()},
}
