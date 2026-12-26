"""帮派 membership, skill and task routes.

Android verified: force counts and guild list (docs/wave_android.md).
Other paths remain server-only draft.

Signatures follow guild_service.py:415, which forwards positional and keyword
arguments unchanged. Every *_back reply is (e_c, back_rpc, info) with back_rpc
equal to the reply name (imp_guild._guild_resend_to_service). Notifications are
server-to-client only and are not registered.
"""
from hjyy.entities.avatar_members.registry import Method
from hjyy.services import guild, guild_members, guild_skills, guild_tasks


def _positional(handler, count=0):
    return Method(handler, (count,), 'catalog')


def _keyword(handler, *names):
    return Method(handler, (0,), 'catalog', names)


ROUTES = {
    'rpc_guild_get_force_count': _positional(guild.force_count),
    'rpc_guild_get_guild_list': _positional(guild.guild_list, 2),
    'rpc_guild_create_guild': _keyword(guild.create, 'name', 'intro', 'force_id', 'gold_num'),
    'rpc_guild_quit': _positional(guild.quit_guild),
    'rpc_guild_disband_guild': _positional(guild.disband),
    'rpc_guild_join': _keyword(guild_members.join, 'guild_id_list'),
    'rpc_guild_reply_request': _keyword(guild_members.reply_request, 'pid', 'op'),
    'rpc_guild_invite_member': _keyword(guild_members.invite_member, 'pid'),
    'rpc_guild_response_invite_join': _positional(guild_members.response_invite_join, 2),
    'rpc_guild_kick': _keyword(guild_members.kick, 'kick_pid'),
    'rpc_guild_assign_title': _keyword(guild_members.assign_title,
                                       'assign_pid', 'assign_title'),
    'rpc_guild_learn_skill': _keyword(guild_skills.learn, 'skill_id'),
    'rpc_guild_init_all_skills': _positional(guild_skills.init_all_skills),
    'rpc_guild_take_task': _positional(guild_tasks.take),
}
