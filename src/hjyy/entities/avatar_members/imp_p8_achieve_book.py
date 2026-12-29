"""P8-C achievement, book reading, yayun and R3 chat cosmetic RPCs. server-only draft.

server-only draft: not run in the real TW client yet. Client contract, table
evidence and known gaps live in services/p8_achieve_book.py and
sync/p8_achieve_book.py.
"""
from collections.abc import Mapping
from contextlib import asynccontextmanager
import time
from uuid import uuid4

from hjyy.services import day_play, level_cap, p8_achieve_book as rules
from hjyy.services.movement import movement_delivery
from hjyy.services.tables import TableError
from hjyy.sync.daily import supports_bound_items
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from .registry import Method


def _gap(session, name, reason):
    app = getattr(session, 'app', None)
    gaps = getattr(app, 'gaps', None)
    if gaps is not None:
        gaps.record('p8c', name, reason, session=session)


@asynccontextmanager
async def _owned_player(session):
    """Yield the locked in-game player or None; unlike day_play.owner no root gate."""
    app = getattr(session, 'app', None)
    world = getattr(app, 'world', None)
    entity = getattr(session, 'entity', None)
    guid = getattr(entity, 'guid', None)
    players = getattr(world, 'players', None)
    player = players.get(guid) if isinstance(players, Mapping) else None
    if player is None or player.session is not session:
        yield None
        return
    async with player.lock:
        if (world.players.get(guid) is not player or player.session is not session
                or session.entity is not entity or player.actor.guid != guid
                or session.state != 'IN_GAME' or player.pending):
            yield None
        else:
            yield player


def _bound(props):
    schema = getattr(props, 'schema', None)
    return supports_bound_items(schema) if schema is not None else False


def _cap(session):
    return level_cap.realm_cap(session.app.world.tw, getattr(session.app, 'config', None))


async def _send(session, *reply):
    async with movement_delivery(session):
        await session.reply(*reply)


async def _commit(session, player, mutate, replies):
    world = session.app.world
    receipt = await world.change_locked(player, uuid4().hex, mutate)
    async with movement_delivery(session):
        await world.flush_owner(player)
        for reply in replies:
            await session.reply(*reply)
    await world.app.db.delivered(receipt)
    return receipt


async def _refresh_yayun(session, player, state, *, show_time=None):
    """Repair old entitlements even when a subsequent claim or purchase fails."""
    # A partial projection without wardrobe ownership cannot disprove an old score.
    previous = state.get('yayun_achieve', {}).copy()
    replies = []
    if 'has_views' in state.get('equip_views', {}):
        replies = rules.recalculate_yayun(state, session.app.world.tw)
    if show_time is not None:
        _, reason = rules.show_refresh(state, show_time)
        if reason:
            _gap(session, 'rpc_yayun_show_refresh', reason)
            return
    if state.get('yayun_achieve') == previous:
        return

    def apply(live):
        live['yayun_achieve'] = state['yayun_achieve']
        return b'p8c_yayun_refresh'

    await _commit(session, player, apply, replies)


# ------------------------------------------------------------------- chat R3

async def chat_use_custom_show(session, name, args):
    """R3: equip/unequip a chat custom item; reply chat_do_event event 11."""
    if len(args) != 2:
        _gap(session, name, 'invalid_argument')
        await _send(session, 'chat_do_event',
                    rules.chat_event(rules.CHAT_EVENT_CHANGE_SHOW, rules.CHAT_ERR_INVALID_STUFF))
        return
    key, custom_no = args
    async with _owned_player(session) as player:
        if player is None:
            return
        props = player.actor.properties
        now = int(time.time())
        state = props.snapshot(View.STORE)
        code, reason = rules.chat_equip(state, key, custom_no, now)
        if reason:
            _gap(session, name, reason)
        if code != rules.ERR_OK:
            await _send(session, 'chat_do_event',
                        rules.chat_event(rules.CHAT_EVENT_CHANGE_SHOW, code))
            return

        def apply(live):
            rules.chat_equip(live, key, custom_no, now)
            return b'p8c_chat_use_custom_show'

        await _commit(session, player, apply, (
            ('chat_do_event',
             rules.chat_event(rules.CHAT_EVENT_CHANGE_SHOW, rules.ERR_OK)),))


async def chat_use_custom_show_extra(session, name, args):
    """R3: store chat.custom_show_extra; reply chat_do_event event 54."""
    if len(args) != 2:
        _gap(session, name, 'invalid_argument')
        await _send(session, 'chat_do_event',
                    rules.chat_event(rules.CHAT_EVENT_CHANGE_EXTRA, rules.CHAT_ERR_INVALID_STUFF))
        return
    key, payload = args
    async with _owned_player(session) as player:
        if player is None:
            return
        props = player.actor.properties
        state = props.snapshot(View.STORE)
        code, reason = rules.chat_extra(state, key, payload)
        if reason:
            _gap(session, name, reason)
        if code != rules.ERR_OK:
            await _send(session, 'chat_do_event',
                        rules.chat_event(rules.CHAT_EVENT_CHANGE_EXTRA, code))
            return

        def apply(live):
            rules.chat_extra(live, key, payload)
            return b'p8c_chat_use_custom_show_extra'

        await _commit(session, player, apply, (
            ('chat_do_event',
             rules.chat_event(rules.CHAT_EVENT_CHANGE_EXTRA, rules.ERR_OK)),))


# --------------------------------------------------------------- achievement

async def achievement_get_reward(session, name, args):
    """Claim one finished achievement reward; reply achievement_do_event event 2."""
    if len(args) != 1 or type(args[0]) is not int:
        _gap(session, name, 'invalid_argument')
        await _send(session, 'achievement_do_event',
                    rules.achievement_event(rules.ACHIEVEMENT_EVENT_REWARD,
                                            rules.ERR_INVALID_PARA))
        return
    aid = args[0]
    async with _owned_player(session) as player:
        if player is None:
            return
        world = session.app.world
        tw = world.tw
        props = player.actor.properties
        state = props.snapshot(View.STORE)
        await _refresh_yayun(session, player, state)
        level = state.get('base', {}).get('level', 1)
        claim = rules.plan_achievement_claim(state, tw, aid, level)
        for reason in claim.gaps:
            _gap(session, name, reason)
        if claim.errcode != rules.ERR_OK:
            await _send(session, 'achievement_do_event',
                        rules.achievement_event(rules.ACHIEVEMENT_EVENT_REWARD,
                                                claim.errcode))
            return
        bound, cap = _bound(props), _cap(session)
        try:
            rules.apply_achievement_claim(state, tw, aid, claim, bound=bound, cap=cap)
        except FieldError as exc:
            code = (day_play.BAG_FULL if exc.reason in ('bag_full', 'over_limit')
                    else rules.ERR_UNKNOWN)
            if code != day_play.BAG_FULL:
                _gap(session, name, f'achievement_grant_{exc.reason}')
            await _send(session, 'achievement_do_event',
                        rules.achievement_event(rules.ACHIEVEMENT_EVENT_REWARD, code))
            return
        except day_play.Unsupported as exc:
            _gap(session, name, f'achievement_grant_{exc}')
            await _send(session, 'achievement_do_event',
                        rules.achievement_event(rules.ACHIEVEMENT_EVENT_REWARD,
                                                rules.ERR_UNKNOWN))
            return
        except TableError:
            _gap(session, name, 'achievement_grant_table_missing')
            await _send(session, 'achievement_do_event',
                        rules.achievement_event(rules.ACHIEVEMENT_EVENT_REWARD,
                                                rules.ERR_UNKNOWN))
            return

        def apply(live):
            rules.apply_achievement_claim(live, tw, aid, claim, bound=bound, cap=cap)
            return b'p8c_achievement_get_reward'

        try:
            await _commit(session, player, apply, (
                ('achievement_do_event',
                 rules.achievement_event(rules.ACHIEVEMENT_EVENT_REWARD, rules.ERR_OK)),))
        except FieldError as exc:
            code = (day_play.BAG_FULL if exc.reason in ('bag_full', 'over_limit')
                    else rules.ERR_UNKNOWN)
            if code != day_play.BAG_FULL:
                _gap(session, name, f'achievement_commit_{exc.reason}')
            await _send(session, 'achievement_do_event',
                        rules.achievement_event(rules.ACHIEVEMENT_EVENT_REWARD, code))
        except (day_play.Unsupported, TableError):
            _gap(session, name, 'achievement_commit_failed')
            await _send(session, 'achievement_do_event',
                        rules.achievement_event(rules.ACHIEVEMENT_EVENT_REWARD,
                                                rules.ERR_UNKNOWN))


async def show_achievement(session, name, args):
    """Set the showing achievements; reply achievement_do_event event 3 with aids."""
    if len(args) not in (1, 2):
        _gap(session, name, 'invalid_argument')
        await _send(session, 'achievement_do_event',
                    rules.achievement_event(rules.ACHIEVEMENT_EVENT_SHOWING,
                                            rules.ERR_INVALID_PARA))
        return
    async with _owned_player(session) as player:
        if player is None:
            return
        tw = session.app.world.tw
        props = player.actor.properties
        state = props.snapshot(View.STORE)
        await _refresh_yayun(session, player, state)
        plan = rules.show_plan(state, tw, args)
        for reason in plan.gaps:
            _gap(session, name, reason)
        if plan.errcode != rules.ERR_OK:
            await _send(session, 'achievement_do_event',
                        rules.achievement_event(rules.ACHIEVEMENT_EVENT_SHOWING,
                                                plan.errcode))
            return

        def apply(live):
            rules.apply_show(live, plan.showing)
            return b'p8c_show_achievement'

        aids = {aid: index for index, aid in enumerate(plan.showing)}
        await _commit(session, player, apply, (
            ('achievement_do_event',
             rules.achievement_event(rules.ACHIEVEMENT_EVENT_SHOWING, rules.ERR_OK,
                                     {'aids': aids})),))


async def tianjige_get_friend_achievement(session, name, args):
    """0-arg dongtai query. No friend graph is available; reply with the empty Dict declared by imp_tianjige:12."""
    if len(args) != 0:
        _gap(session, name, 'invalid_argument')
    _gap(session, name, 'friend_achievement_dongtai_unavailable')
    await _send(session, 'tianjige_get_friend_achievement_back', rules.ERR_OK, {})


# ---------------------------------------------------------------------- book

async def rpc_finish_read_book(session, name, args):
    """Finish reading one owned book: grant its first_rewards once, no reply."""
    if len(args) != 1 or type(args[0]) is not int:
        _gap(session, name, 'invalid_argument')
        return
    content = args[0]
    async with _owned_player(session) as player:
        if player is None:
            return
        world = session.app.world
        tw = world.tw
        props = player.actor.properties
        state = props.snapshot(View.STORE)
        level = state.get('base', {}).get('level', 1)
        book = rules.plan_finish_read(state, tw, content, level)
        for reason in book.gaps:
            _gap(session, name, reason)
        if not book.ok:
            return
        bound, cap = _bound(props), _cap(session)
        try:
            rules.apply_finish_read(state, tw, book, bound=bound, cap=cap)
        except FieldError as exc:
            _gap(session, name, 'book_read_bag_full' if exc.reason in ('bag_full', 'over_limit')
                 else f'book_read_grant_{exc.reason}')
            return
        except day_play.Unsupported as exc:
            _gap(session, name, f'book_read_grant_{exc}')
            return
        except TableError:
            _gap(session, name, 'book_read_grant_table_missing')
            return

        def apply(live):
            rules.apply_finish_read(live, tw, book, bound=bound, cap=cap)
            return b'p8c_rpc_finish_read_book'

        try:
            await _commit(session, player, apply, ())
        except FieldError as exc:
            _gap(session, name, 'book_read_commit_bag_full' if exc.reason in ('bag_full', 'over_limit')
                 else f'book_read_commit_{exc.reason}')
        except (day_play.Unsupported, TableError):
            _gap(session, name, 'book_read_commit_failed')


# --------------------------------------------------------------------- yayun

async def rpc_yayun_show_refresh(session, name, args):
    """Rebuild the book on every query, including saves with a banner timestamp."""
    if len(args) != 0:
        _gap(session, name, 'invalid_argument')
        return
    async with _owned_player(session) as player:
        if player is None:
            return
        state = player.actor.properties.snapshot(View.STORE)
        await _refresh_yayun(session, player, state, show_time=int(time.time()))


async def rpc_sort_yayun_group(session, name, args):
    """Save the yunjin badge group order; reply rpc_sort_yayun_group_back(0, {})."""
    if len(args) != 1:
        _gap(session, name, 'invalid_argument')
        await _send(session, 'rpc_sort_yayun_group_back', rules.ERR_INVALID_PARA, {})
        return
    async with _owned_player(session) as player:
        if player is None:
            return
        props = player.actor.properties
        state = props.snapshot(View.STORE)
        await _refresh_yayun(session, player, state)
        code, reason = rules.sort_groups(state, args[0])
        if reason:
            _gap(session, name, reason)
        if code != rules.ERR_OK:
            await _send(session, 'rpc_sort_yayun_group_back', code, {})
            return

        def apply(live):
            rules.sort_groups(live, args[0])
            return b'p8c_rpc_sort_yayun_group'

        await _commit(session, player, apply, (
            ('rpc_sort_yayun_group_back', rules.ERR_OK, {}),))


async def yayun_bitch_buy_jinfangxiu(session, name, args):
    """Buy JFX items with festival_coins[2000]. No S2C callback."""
    if len(args) != 1:
        _gap(session, name, 'invalid_argument')
        return
    async with _owned_player(session) as player:
        if player is None:
            return
        world = session.app.world
        tw = world.tw
        props = player.actor.properties
        state = props.snapshot(View.STORE)
        await _refresh_yayun(session, player, state)
        now = int(time.time())
        plan = rules.plan_jfx_buy(state, tw, args[0], now)
        for reason in plan.gaps:
            _gap(session, name, reason)
        if not plan.ok:
            return
        bound = _bound(props)
        try:
            rules.apply_jfx_buy(state, tw, plan, bound=bound, now=now)
        except FieldError as exc:
            _gap(session, name, 'jfx_bag_full' if exc.reason in ('bag_full', 'over_limit')
                 else f'jfx_grant_{exc.reason}')
            return
        except (day_play.Unsupported, TableError) as exc:
            _gap(session, name, f'jfx_grant_{exc}')
            return

        def apply(live):
            rules.apply_jfx_buy(live, tw, plan, bound=bound, now=now)
            return b'p8c_yayun_bitch_buy_jinfangxiu'

        try:
            await _commit(session, player, apply, ())
        except FieldError as exc:
            _gap(session, name, 'jfx_commit_bag_full' if exc.reason in ('bag_full', 'over_limit')
                 else f'jfx_commit_{exc.reason}')
        except (day_play.Unsupported, TableError):
            _gap(session, name, 'jfx_commit_failed')


async def rpc_yayun_reback_event(session, name, args):
    """Claim one yayun reback theme reward; reply rpc_yayun_reback_event(code, data)."""
    payload = args[0] if len(args) == 1 else None
    if len(args) != 1 or not isinstance(payload, Mapping):
        _gap(session, name, 'invalid_argument')
        await _send(session, 'rpc_yayun_reback_event', rules.REBACK_TABLE_ERR,
                    rules.reback_data(rules.REBACK_TABLE_ERR, 0))
        return
    async with _owned_player(session) as player:
        if player is None:
            return
        world = session.app.world
        tw = world.tw
        props = player.actor.properties
        state = props.snapshot(View.STORE)
        now = int(time.time())
        # School and body are transient and absent from the store projection.
        base = props.snapshot_root('base', View.OWNER)
        state['base'].update({k: base[k] for k in ('school', 'body_type') if k in base})
        plan = rules.plan_reback(state, tw, payload, now)
        for reason in plan.gaps:
            _gap(session, name, reason)
        if plan.code != rules.REBACK_ERR_OK:
            await _send(session, 'rpc_yayun_reback_event', plan.code,
                        rules.reback_data(plan.code, plan.theme))
            return
        await _refresh_yayun(session, player, state)
        bound = _bound(props)
        try:
            rules.apply_reback(state, tw, plan, bound=bound)
        except FieldError as exc:
            _gap(session, name, f'reback_{exc.reason}')
            await _send(session, 'rpc_yayun_reback_event', rules.REBACK_REWARD_ERR,
                        rules.reback_data(rules.REBACK_REWARD_ERR, plan.theme))
            return
        except (day_play.Unsupported, TableError) as exc:
            _gap(session, name, f'reback_grant_{exc}')
            await _send(session, 'rpc_yayun_reback_event', rules.REBACK_REWARD_ERR,
                        rules.reback_data(rules.REBACK_REWARD_ERR, plan.theme))
            return

        def apply(live):
            rules.apply_reback(live, tw, plan, bound=bound)
            return b'p8c_rpc_yayun_reback_event'

        try:
            await _commit(session, player, apply, (
                ('rpc_yayun_reback_event', rules.REBACK_ERR_OK,
                 rules.reback_data(rules.REBACK_ERR_OK, plan.theme)),))
        except FieldError as exc:
            _gap(session, name, f'reback_commit_{exc.reason}')
            await _send(session, 'rpc_yayun_reback_event', rules.REBACK_REWARD_ERR,
                        rules.reback_data(rules.REBACK_REWARD_ERR, plan.theme))
        except (day_play.Unsupported, TableError):
            _gap(session, name, 'reback_commit_failed')
            await _send(session, 'rpc_yayun_reback_event', rules.REBACK_REWARD_ERR,
                        rules.reback_data(rules.REBACK_REWARD_ERR, plan.theme))


ROUTES = {
    'achievement_get_reward': Method(achievement_get_reward, (1,), 'catalog'),
    'show_achievement': Method(show_achievement, (1, 2), 'catalog'),
    'tianjige_get_friend_achievement': Method(tianjige_get_friend_achievement, (0,), 'catalog'),
    'rpc_finish_read_book': Method(rpc_finish_read_book, (1,), 'catalog'),
    'rpc_yayun_reback_event': Method(rpc_yayun_reback_event, (1,), 'catalog'),
    'rpc_yayun_show_refresh': Method(rpc_yayun_show_refresh, (0,), 'catalog'),
    'rpc_sort_yayun_group': Method(rpc_sort_yayun_group, (1,), 'catalog'),
    'yayun_bitch_buy_jinfangxiu': Method(yayun_bitch_buy_jinfangxiu, (1,), 'catalog'),
    'chat_use_custom_show': Method(chat_use_custom_show, (2,), 'catalog'),
    'chat_use_custom_show_extra': Method(chat_use_custom_show_extra, (2,), 'catalog'),
}
