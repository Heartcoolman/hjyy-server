"""Chat bindings. Unsupported history formats stay out of Android traffic."""
from hjyy.services import chat_gateway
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
    name: Method(chat, (count,), 'world' if name == 'chat_send_message' else 'simulator')
    for name, count in chat_gateway.CHAT_METHODS.items()
}
