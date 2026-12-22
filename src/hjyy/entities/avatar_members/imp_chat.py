"""Chat bindings. Unsupported history formats stay out of Android traffic."""
from hjyy.services import chat_gateway
from hjyy.services.lab_chat import maybe_command
from .registry import Method


async def chat(session, name, args):
    if name == 'chat_send_message' and await maybe_command(session, args[0]):
        return
    await chat_gateway.handle(session, name, args)


ROUTES = {
    name: Method(chat, (count,), 'world' if name == 'chat_send_message' else 'simulator')
    for name, count in chat_gateway.CHAT_METHODS.items()
}
