"""TW 63.1.1.79 local PvP, guild warfare and treasure. server-only draft."""
from hjyy.services import p11_battlefield as pvp, p11_treasure_guild_war as svc
from .registry import Method


ROUTES = {
    **{name: Method(svc.handle, (n,), 'catalog')
       for name, n in (svc.WAR_METHODS | svc.HUNT_METHODS).items()},
    **{name: Method(pvp.handle, (n,), 'catalog') for name, n in pvp.REQUESTS.items()},
}
