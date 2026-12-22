"""Chat bindings. Private storage belongs to the TW catalog world."""
from hjyy.services import chat_gateway, friends
from hjyy.services.lab_chat import maybe_command
from .registry import Method


async def chat(session, name, args):
    if name == 'chat_send_message' and await maybe_command(session, args[0]):
        return
    if (name == 'chat_send_message' and isinstance(args[0], dict)
            and session.app.config.catalog_items and not session.is_simulator):
        data = args[0]
        allowed = ('msg_type', 'hostnum', 'body_type', 'school_id', 'chat_custom_show',
                   'number_id', 'by_player', 'back_stat', 'sent_by_player', 'system')
        session.log('protocol', event='chat_shape',
                    fields={k: type(data[k]).__name__ for k in allowed if k in data},
                    empty_custom=data.get('chat_custom_show') == {},
                    empty_number=data.get('number_id') == b'',
                    ordinary_user=data.get('by_player') == data.get('sent_by_player') == 1,
                    local_server=data.get('hostnum') == session.app.config.server_id)
    await chat_gateway.handle(session, name, args)


ROUTES = {
    name: Method(chat, (count,), 'world' if name == 'chat_send_message' else 'personal')
    for name, count in chat_gateway.CHAT_METHODS.items()
}

# MiscService:72/95/132 passes callback= to net_rpc_helper.py:19. The proxy
# replaces it with callback_id before imp_rpc_helper.py:30 sends the request.
ROUTES.update({
    'query_player_info': Method(chat, (0,), 'catalog', ('pid', 'hostnum', 'callback_id')),
    'query_players_info': Method(chat, (0,), 'catalog', ('pids', 'hostnum', 'callback_id')),
    'query_players_fields_info': Method(chat, (0,), 'catalog',
                                        ('pids', 'hostnum', 'callback_id', 'fields')),
    'friend_set_chat_history': Method(chat, (2,), 'catalog'),
    'rpc_get_recommend_friends': Method(friends.handle, (1,), 'catalog'),
    'friend_find_people': Method(friends.handle, (1,), 'catalog'),
    'friend_send_friend_request': Method(friends.handle, (2,), 'catalog'),
    'friend_add_friend': Method(friends.handle, (1,), 'catalog'),
    'friend_remove_friend_request': Method(friends.handle, (1,), 'catalog'),
    'friend_remove_friend': Method(friends.handle, (1,), 'catalog'),
    'friend_add_blacklist': Method(friends.handle, (2,), 'catalog'),
    'friend_remove_blacklist': Method(friends.handle, (1,), 'catalog'),
})
