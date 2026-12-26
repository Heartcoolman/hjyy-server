"""Opt-in local commands. Grants belong to one live connection, not its account."""
import asyncio
import re

from .chat import NORMAL_MESSAGE, _text, roster

_LABELS = {'tp': '已定位', 'reload': '模組已重載', 'weapon': '武器顯示已更新',
           'lv': '等級已更新', 'add': '物品已入包'}


def _allowed(command, args, registry):
    if command == 'reload':
        # Only the operator terminal may install a new module.
        return len(args) == 1 and args[0] in registry.current.modules
    if command == 'tp':
        return len(args) in (1, 3, 4)
    if command in ('lv', 'weapon', 'add'):
        return (len(args) == (2 if command == 'add' else 1)
                and all(re.fullmatch('[0-9]{1,9}', arg) for arg in args))
    return False


async def maybe_command(session, data):
    console = session.lab_console
    if console is None or not console.chat_controls or not isinstance(data, dict):
        return False
    channel = _text(data.get('c', data.get('channel')))
    if channel != 'space':
        return False
    text = _text(data.get('msg'))
    if not text or not text.startswith('@'):
        return False
    # Never forward an operator's malformed command to nearby players.
    if (len(text) > 99 or not text.isprintable() or 'to_pid' in data
            or 'channel' in data and _text(data['channel']) != channel
            or data.get('msg_type', NORMAL_MESSAGE) != NORMAL_MESSAGE):
        return True
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if (world is not console.world or not player or player.session is not session
            or player.pending or session.state != 'IN_GAME'):
        return True
    token, *args = text.split()
    command = token[1:]
    outcome = 'denied'
    detail = '本機指令不可用'
    if _allowed(command, args, session.app.avatar_members):
        try:
            result = await console.execute(text, guid=guid)
        except (ConnectionError, TimeoutError):
            raise
        except Exception as exc:
            # Invalid edits leave the previous generation active. Do not send
            # source text, argument values, exception details or paths over the wire.
            outcome = 'rejected'
            detail = '本機指令未執行'
            if command != 'reload':
                session.app.gaps.error(exc, session)
        else:
            outcome = 'ok'
            detail = _LABELS[command]
            if command == 'reload':
                detail += ' ' + str(result['generation'])
    session.log('protocol', event='lab_command', command=command if command in _LABELS else 'other',
                outcome=outcome)
    # No unverified event codes. Use the confirmed space-chat format for
    # feedback and address this connection alone, without keeping a history.
    sender = roster(world).get(session.char.id)
    if sender and sender.session_id == session.session_id:
        data = world.chat.notice(sender, detail, session.app.codec)
        async with asyncio.timeout(2):
            await session.reply('chat_rpc_receive_chat_message', data)
    return True
