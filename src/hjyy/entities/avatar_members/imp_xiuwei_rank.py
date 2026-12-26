"""TW xiuwei rank requests (RankService, imp_rank.py). server-only draft.

rpc.tsv (P4-E), all C2S through G.net.call_server:
  rank_get_ranklist(rank_name, page)          rank_service.py:39, :80
  rank_get_my_data(rank_name, request_id)     rank_service.py:212
  rank_get_rank_index(rank_name, key)         rank_service.py:63
  rank_get_server_max_level()                 rank_service.py:71
Replies are the declared S2C methods of imp_rank.py: rank_rpc_get_ranklist(Dict),
rank_rpc_get_my_data(Dict, Str), rank_rpc_get_rank_idx(Str, Str, Int) and
rank_rpc_get_max_level(Dict). Reads only: no request changes character state.
"""
from hjyy.diagnostics.gaps import label
from hjyy.services import level_cap, xiuwei_rank as rank
from hjyy.services.movement import movement_delivery
from hjyy.storage import xiuwei_rank as store
from .registry import Method

_REQUESTS = {
    'rank_get_ranklist': ((str, int), rank.ranklist),
    'rank_get_my_data': ((str, bytes), rank.my_data),
    'rank_get_rank_index': ((str, bytes), rank.rank_index),
    'rank_get_server_max_level': ((), rank.max_level),
}


def _decode(kinds, args):
    """Board names are UTF-8 bytes. Ids stay bytes. Ints exclude bool."""
    if len(args) != len(kinds):
        return None
    values = []
    for kind, value in zip(kinds, args):
        if type(value) is not (int if kind is int else bytes):
            return None
        if kind is str:
            try:
                value = value.decode('utf-8')
            except UnicodeDecodeError:
                return None
        values.append(value)
    return values


async def request(session, name, args):
    app = session.app
    world = app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        kinds, build = _REQUESTS[name]
        values = _decode(kinds, args)
        if values is None:
            app.gaps.record('xiuwei_rank', name, 'invalid_request', session=session)
            return
        options = dict(level_cap=level_cap.realm_cap(world.tw, app.config))
        if name != 'rank_get_server_max_level':
            options.update(host=app.config.server_id, wire=app.codec.wire)
        if name == 'rank_get_rank_index':
            options['parse'] = app.codec.parse
        # One SQLite worker turn for committed characters and local team IDs.
        rows = await app.db.chat(store.committed, app.config.server_id,
                                 values[0] if values else None)
        if (world.players.get(guid) is not player or player.session is not session
                or session.state != 'IN_GAME' or player.pending):
            return
        try:
            reply = build(world.tw, rows, session.char.id, *values, **options)
        except rank.Rejected as exc:
            app.gaps.record('xiuwei_rank', name, exc.reason, session=session)
            if exc.reason in ('unknown_board', 'unavailable_board'):
                # Rejected names are never printed raw: label keeps table-like
                # identifiers and folds everything else to '?'. The client sends
                # one board family per UI tab; this shows which one is missing.
                session.log('protocol', event='xiuwei_rank_rejected', rpc_name=name,
                            reason=exc.reason, board=label(values[0]))
            # RankHandler._get_rank_list_back ignores r != 1 without paging or leaking data.
            # Every board declared by rank_name_to_config gets this bounded empty reply,
            # including boards this offline server does not rank.
            if (exc.reason not in ('locked', 'unavailable_board') or not values
                    or not rank.known_board(world.tw, values[0])):
                return
            board, selector = values
            async with movement_delivery(session):
                if name == 'rank_get_ranklist' and 0 < selector < 2**31:
                    await session.reply(rank.RANKLIST, dict(
                        r=0, rank_name=board, page=selector,
                        rank=[], my_rank=rank.NOT_LISTED, my_data={}))
                elif name == 'rank_get_my_data' and 0 < len(selector) <= 64:
                    # rank_service:204–220 stores even r=0 when my_rank=-1.
                    # Echo the id so the pending request is actually removed.
                    await session.reply(rank.MY_DATA, dict(my_rank=rank.NOT_LISTED, my_data={}), selector)
                elif name == 'rank_get_rank_index' and exc.reason == 'unavailable_board':
                    # rank_index already validated the wire key before resolving the board.
                    await session.reply(rank.RANK_IDX, board, selector, rank.NOT_LISTED)
            return
        async with movement_delivery(session):
            await session.reply(*reply)


ROUTES = {name: Method(request, (len(kinds),), 'catalog')
          for name, (kinds, _) in _REQUESTS.items()}
