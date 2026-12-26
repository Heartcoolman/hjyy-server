"""帮派打坐 routes. server-only draft.

imp_guild_practice declares rpc_guild_sit_get_pos_back(pos, e_c) and
rpc_guild_sit_on_back(pos, e_c); end_notify and receive_reward are
server-to-client only and are not registered. All three requests take no
arguments.
"""
from hjyy.entities.avatar_members.registry import Method
from hjyy.services import guild_sit

ROUTES = {
    'rpc_guild_sit_get_pos': Method(guild_sit.get_pos, (0,), 'catalog'),
    'rpc_guild_sit_on': Method(guild_sit.on, (0,), 'catalog'),
    'rpc_guild_sit_off': Method(guild_sit.off, (0,), 'catalog'),
}
