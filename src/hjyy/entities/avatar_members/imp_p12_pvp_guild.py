"""TW 63.1.1.79. Source lines and event contracts in p12_pvp_guild_gaps."""
from hjyy.services import p12_pvp_guild_gaps as svc
from .registry import Method


ROUTES = {
    **{key: Method(svc.battle, (arity,), 'catalog') for key, arity in svc.BATTLE.items()},
    **{key: Method(svc.bank, (arity,), 'catalog') for key, arity in svc.BANK.items()},
    **{key: Method(svc.declaration, (arity,), 'catalog') for key, arity in svc.DECLARE.items()},
    **{key: Method(svc.force, (arity,), 'catalog') for key, arity in svc.FORCE.items()},
    'friend_add_enemy': Method(svc.add_enemy, (2,), 'catalog'),
    'rpc_guild_sit_set_aoi_num': Method(svc.sit_limit, (1,), 'catalog'),
}
