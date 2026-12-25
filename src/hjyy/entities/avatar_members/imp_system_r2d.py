"""Offline logout, customer-service and telemetry notifications (TW 63.1.1.79). server-only draft.

Client evidence:
- hexm/client/net/net.py:326 Net.logout_by_client calls avatar.rpc_helper.clean()
  then avatar.server.logout_manually(). The call has no reply declaration and
  the client leaves the socket to the server. Closing the connection lets
  Session.run see EOF and Session.cleanup() run world.leave() (logout_change
  commits, task cancel, friends offline) and save_positions().
- hexm/client/service/gmsdk/gmsdk_service.py:215 _need_refresh_token sends
  rpc_get_kefu_sprite_token(tag). Its reply is rpc_kefu_sprite_event(Dict data)
  (imp_kefu_sprite.py:14). kefu_sprite_consts.EVENT_KEFU_SPRITE_TOKEN is 1;
  a zero errcode with empty token/body clears the token callback without the
  failure toast. clear_sprite_msg() sends rpc_kefu_sprite_read_msg() with no
  reply declaration.
- report_click(list) (yunying_service.py:499), rpc_anti_hangup_dprf_log(dict)
  (sdk_manager.py:985,1205) and rpc_report_us_recmend_log(dict)
  (friend_popup_recommend.py:134,148) are fire-and-forget telemetry. Only the
  top-level argument type is checked; nothing is logged, retained or relayed.
"""
from hjyy.services.movement import movement_delivery
from .registry import Method

KEFU_EVENT = 'rpc_kefu_sprite_event'
KEFU_TOKEN_EVENT = 1
_TAG_LIMIT = 64
_TELEMETRY = {'report_click': list, 'rpc_anti_hangup_dprf_log': dict,
              'rpc_report_us_recmend_log': dict}


def _player(session):
    world = session.app.world
    player = world.players.get(session.entity.guid) if world else None
    if player is None or player.session is not session:
        return None
    return player


async def logout_manually(session, name, args):
    if session.state != 'IN_GAME' or _player(session) is None:
        return
    session.log('protocol', event='manual_logout')
    # The handler runs in Session.run's task: returning to the read loop after
    # closing yields EOFError, then Session.cleanup() persists and leaves.
    await session.conn.close()


async def kefu(session, name, args):
    if name == 'rpc_get_kefu_sprite_token':
        tag, = args
        if type(tag) is not bytes or len(tag) > _TAG_LIMIT:
            return
        if session.state != 'IN_GAME' or _player(session) is None:
            return
        async with movement_delivery(session):
            await session.reply(KEFU_EVENT, dict(event=KEFU_TOKEN_EVENT, errcode=0,
                                                 data=dict(token='', body='')))
        return
    # rpc_kefu_sprite_read_msg: no reply declaration; the chat is empty offline.


async def telemetry(session, name, args):
    value, = args
    if type(value) is _TELEMETRY[name]:
        session.app.counters['offline_telemetry_dropped'] += 1


ROUTES = {
    'logout_manually': Method(logout_manually, (0,), 'catalog'),
    'rpc_get_kefu_sprite_token': Method(kefu, (1,), 'catalog'),
    'rpc_kefu_sprite_read_msg': Method(kefu, (0,), 'catalog'),
    'report_click': Method(telemetry, (1,), 'catalog'),
    'rpc_anti_hangup_dprf_log': Method(telemetry, (1,), 'catalog'),
    'rpc_report_us_recmend_log': Method(telemetry, (1,), 'catalog'),
}
