import time

from generated import common_pb2 as pb
from hjyy.entities import player_avatar
from hjyy.protocol.area_props import assignments
from hjyy.protocol.entity_id import new_id
from hjyy.services.character import build_character, listing, normalize_nickname
from hjyy.services import client_hotfix, level_cap
from hjyy.services.local_auth import local_uid
from hjyy.storage.database import DuplicateName


async def activate(session):
    app = session.app
    temporary_id = new_id()
    entity = app.entity('Account', temporary_id)
    session.entity = entity
    # Creation UI asks for the current server before there is a PlayerAvatar.
    props = pb.AoiProp(guid=entity.guid, props=assignments({'hostnum': app.config.server_id}))
    await session.conn.send_batch([
        entity.create(props),
        entity.rpc('become_player', app.codec.text(temporary_id), time.time(),
                   app.config.revision, [-28800]),
    ])
    session.transition('WAIT_VERSION')


async def show_players(session):
    app = session.app
    chars = await app.db.characters(session.account_id, app.config.server_id)
    rows = [listing(c, app.codec, app.space.occupants) for c in chars]
    online = [row['id'] for row in rows if row['online']]
    await session.reply('show_player', {'avatars': rows, 'history': {}, 'online_pids': online})


async def handle(session, name, args):
    app = session.app
    config = app.config
    if name == 'account_heart_bit':
        session.heartbeat('account')
        await session.reply('heart_bit_callback')
    elif name == 'check_version':
        if not all(isinstance(v, bytes) for v in args[:2]) or type(args[2]) is not int:
            raise ValueError('Invalid version request')
        session.version = tuple(args)
        await session.reply('rpc_hotfix', client_hotfix.entries(config, app.avatar_members.current.by_name))
        session.transition('WAIT_LOGIN')
    elif name == 'sdk_login':
        uid = local_uid(*args, config)
        session.account_id = await app.db.login(uid) if uid else None
        if session.account_id is None:
            return await session.reply('login_fail', 'local_auth_failed', 1, '{}')
        # local_uid has already validated both supported development profiles.
        # Only the Python simulator uses the single-uid form without a channel.
        session.is_simulator = not args[0].get('37wanpc')
        session.transition('CHARACTER_SELECT')
        await show_players(session)
    elif name == 'face_info_fetch_avatar_data':
        # Preview must not update last_login_at or reveal another account's face.
        result = {}
        if isinstance(args[0], bytes):
            for char in await app.db.characters(session.account_id, config.server_id):
                if not char.remove_ts and app.codec.text(char.id).encode('ascii') == args[0]:
                    data = char.appearance.get('face_info')
                    if isinstance(data, bytes) and data:
                        result = {'_id': args[0], 'face_data': data}
                    break
        await session.reply('face_info_fetch_avatar_data_back', result)
    elif name == 'get_chat_face_and_nickname':
        draft = await app.db.face_draft(session.account_id, config.server_id)
        await session.reply('get_chat_face_and_nickname_back', draft)
    elif name == 'insert_chat_face_info':
        try:
            nickname = normalize_nickname(args[1])
            await app.db.save_face_draft(session.account_id, config.server_id, args[0], nickname)
        except ValueError:
            return await session.reply('insert_chat_face_info_back', 1, '')
        await session.reply('insert_chat_face_info_back', 0, nickname)
    elif name in ('remove_chat_face_info', 'remove_chat_nickname'):
        await app.db.clear_draft_part(session.account_id, config.server_id,
                                      face=name == 'remove_chat_face_info')
        await session.reply(name + '_back', True)
    elif name == 'create_player':
        try:
            options = {'models': app.world.tables.schools} if app.world else {}
            char, creation = build_character(args[0], config, **options)
            if config.jinling_trial:
                if config.skip_intro_rewards:
                    from hjyy.services.jinling_trial import starting_level
                    char.level = starting_level(app.world.tw, char.school, level_cap.realm_cap(app.world.tw, config))
                else:
                    from hjyy.services.jinling_trial import LEVEL
                    char.level = LEVEL
            await app.db.create(session.account_id, config.server_id, char, creation)
        except DuplicateName:
            return await session.reply('login_fail', 're_nickname', 2, '{}')
        except ValueError:
            return await session.reply('login_fail', 're_char', 3, '{}')
        await show_players(session)
    elif name == 'player_login':
        try:
            pid = app.codec.parse(args[0])
        except ValueError:
            return await session.reply('login_fail', 'invalid_role', 4, '{}')
        char = await app.db.select(session.account_id, config.server_id, pid)
        if char is None or char.spaceno != app.space.number:
            return await session.reply('login_fail', 'invalid_role', 4, '{}')
        # No await before enter registers the occupant. A second session cannot steal it.
        if pid in app.space.occupants:
            return await session.reply('login_fail', 'already_online', 5, '{}')
        await player_avatar.enter(session, char)
    else:
        raise ValueError('Missing account handler')
