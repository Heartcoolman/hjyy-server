"""TW 63.1.1.79 player calls from docs/M3_WAVE_B2_SPEC.md, server-only draft.

Calls in imp_{jail,jieyu,identity,xingshang,yabiao,jiebiao,offline_work,
online_work} are the client receivers. Retain the older P7 wire owners when
running the extended identity and non-escort market logic.
"""
import time
from contextlib import AsyncExitStack
from hashlib import sha256
from math import dist
from uuid import uuid4

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import decode, encode, encode_args
from hjyy.services import auction, b2_xingdang_jail as rules, day_play, p10_scene, trade, xingshang_yabiao
from hjyy.services.tables import TableError
from hjyy.storage import trade as ledger
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from .registry import Method

# common/consts/{jail,jieyu,identity,xingshang,yabiao}_consts
_JAIL = dict(jail_buy_out=0, jail_cheat_guard=1, jail_special_release=2,
             jail_release_from_prison=3, jail_release_from_offlinework=3, jail_release_prison=3)
_RESCUE = dict(jieyu_get_prison_data=1, jieyu_start_jieyu=2, jieyu_apply_help=3,
               jieyu_leave=6, jieyu_get_temp_state=5, jieyu_start_collect=5)
_IDENTITY = dict(identity_confirm_identity=2, identity_clear_identity=7, identity_reset_cultivate_level=9,
                 identity_upgrade=1, identity_upgrade_multi_level=1, identity_upgrade_attr_to_max=1)
_MARKET = dict(paoshang_baochao_exchange=4, paoshang_guild_money_exchange=5,
               paoshang_check_today=12, paoshang_drop_baochao=12,
               paoshang_qianliyan_by_goods_id=6, xingshang_get_npc_inventory=1,
               xingshang_buy_goods=2, xingshang_sell_goods=3)
_ESCORT = dict(jiebiao_try_jiebiao=9, jiebiao_tackle_request=3, jiebiao_enter_fuben_reply=14,
               jiebiao_choose_beg=18, yabiao_ask_beg=17, yabiao_break_beg=16,
               yabiao_rejoin_team_request=22, yabiao_tackle_request=3)
_WORK = dict(offline_work_refresh='rpc_offline_work_refresh',
             offline_work_shishe='rpc_offline_work_shishe',
             rpc_receive_offline_work='rpc_receive_offline_work_back',
             rpc_set_offline_work_config='rpc_offline_work_refresh',
             rpc_online_work_use_stuff='rpc_online_work_enter_beg',
             rpc_online_work_shishe='rpc_online_work_shishe_over',
             rpc_online_work_rob_choice='rpc_online_work_rob_over',
             rpc_online_work_kidnap='rpc_online_work_kidnap_start_wait',
             rpc_online_work_kidnap_choice='rpc_online_work_kidnap_over')
_OFFER = ('rpc_online_work_rob', 'rpc_online_work_kidnap')
_CHOICE = ('rpc_online_work_rob_choice', 'rpc_online_work_kidnap_choice')
_ALMS = ('rpc_online_work_shishe', 'offline_work_shishe')


def supports(session):
    player = session.app.world.players.get(session.entity.guid)
    return player is not None and player.actor.properties.has_root(rules.LOCAL)


def reply(name, code, result):
    if name.startswith('jail_'):
        if name not in _JAIL and not code:
            return None
        return 'rpc_jail_event', dict(event=_JAIL.get(name, 3), error_code=code, **result)
    for events, receiver in ((_RESCUE, 'rpc_jieyu_event'), (_IDENTITY, 'identity_do_event'),
                             (_MARKET, 'xingshang_do_event'), (_ESCORT, name.split('_')[0] + '_do_event')):
        if name in events:
            return receiver, dict(event=events[name], errcode=code, data=result)
    if name == 'rpc_get_finished_offline_work':
        return name + '_back', code, [] if code else result
    if name in _WORK:
        return _WORK[name], code, result
    if code:
        return 'rpc_notice_pop', code, []
    return None


def _active(player):
    return (player.session.state == 'IN_GAME' and not player.pending
            and player.actor.properties.has_root(rules.LOCAL))


def _store(player, root):
    return player.actor.properties.snapshot_root(root, View.STORE)


def _prisoners(app, now):
    # rescue_select.SetArgs:63 only reads this public card, never evil,
    # bag data, or original private roots.
    result = {}
    for player in tuple(app.world.players.values()):
        if not _active(player):
            continue
        j = _store(player, 'jail')
        if rules._remaining(j, now):
            base = player.actor.properties.snapshot_root('base', View.OWNER)
            card = {k: base[k] for k in ('nickname', 'school', 'body_type')}
            card.update(online=1, start_time=j['jail_start_time'], exist_time=j['jail_exist_time'])
            result[app.codec.wire(trade.owner_of(player))] = (card, rules._block_time(j, now))
    return result


def _near(sender, peer, tw):
    one, two = sender.actor.body, peer.actor.body
    return (one.spaceno == two.spaceno and sender.space_id == peer.space_id
            and dist(one.position, two.position) <= tw.get('online_begging_config', 1)['luzou_distance'])


def _peer(app, sender, name, args, now):
    if name not in (*_OFFER, *_CHOICE, 'rpc_online_work_shishe', 'jiebiao_try_jiebiao', 'jieyu_start_jieyu'):
        return None
    owner = trade.owner_of(sender)
    for player in tuple(app.world.players.values()):
        if not _active(player) or player is sender:
            continue
        if name in ('jiebiao_try_jiebiao', 'jieyu_start_jieyu'):
            if app.codec.wire(trade.owner_of(player)) == args[0]:
                return player
            continue
        if not _near(sender, player, app.world.tw):
            continue
        record = _store(player, rules.LOCAL)
        if name in _CHOICE:
            current = _store(sender, rules.LOCAL)
            if (record.get('invite_target') == owner and record.get('invite_until', 0) > now
                    and record.get('invitation') != current.get('decision')
                    and bool(record.get('kidnap_type')) == ('kidnap' in name)):
                return player
        elif record.get('bowl') and record['bowl'] == args[0]:
            return player
    return None


def _offline_actor(app, npc_id, player):
    # An arbitrary pid or a template ID is not an authorized offline NPC.
    # Do not use a wallet lookup or the static NPC list as proof of tenancy.
    actor = getattr(app.world, 'offline_workers', {}).get(npc_id) if type(npc_id) is bytes else None
    rules.require(actor and actor.spaceno == player.actor.body.spaceno
                  and actor.owner != trade.owner_of(player) and actor.expires > trade.clock(), 122209)
    return actor.owner


def _execute(state, tw, now, name, args, context):
    if name.startswith('jail_'):
        return rules.prison(state, tw, now, name), {}
    if name in _RESCUE:
        return 0, rules.rescue(state, tw, now, name, args, owner=context['wire'], prisoners=context['cards'])
    if name in _IDENTITY:
        return 1, rules.identity(state, tw, now, name, args)
    if name in _MARKET:
        return 1, rules.market(state, tw, now, name, args, context['scene'],
                               position=context['pos'], config=context['config'])
    if name in _ESCORT:
        return 1, rules.escort(state, tw, now, name, args, owner=context['wire'], target=context.get('target'))
    if name in _ALMS:
        context['parcel'] = rules._donate(state, tw, now, context['target'], *args[1:],
                                           online=name == 'rpc_online_work_shishe')
        return 0, {}
    if name == 'rpc_online_work_use_stuff':
        return 0, rules.enter_beg(state, tw, now, args[0], context['bowl'])
    if name == 'rpc_online_work_leave_beg':
        rules.require(state['online_work'].get('is_in_begging'), 122213)
        rules._leave_beg(state)
        return 0, {}
    if name in _OFFER:
        return 0, rules.offer(state, tw, now, name, args, context['target'], context['nonce'])
    if name in _CHOICE:
        return 0, rules.answer_offer(state, tw, now, name, args[0], context['source'])
    return 0, rules.work_request(state, tw, now, name, args)


def _context(app, player, peer, name, args, now):
    ctx = dict(wire=app.codec.wire(trade.owner_of(player)), scene=player.actor.body.spaceno,
               pos=player.actor.body.position, config=app.config)
    if name == 'paoshang_guild_money_exchange':
        rules.require(hasattr(app.world, 'rescue_runs'), 27)
    if name in _RESCUE:
        ctx['cards'] = _prisoners(app, now) if name in ('jieyu_get_prison_data', 'jieyu_start_jieyu') else {}
    elif name == 'jiebiao_try_jiebiao':
        rules.require(peer and _near(player, peer, app.world.tw)
                      and xingshang_yabiao.running({'yabiao': _store(peer, 'yabiao')}), 12)
        ctx['target'] = trade.owner_of(peer)
    elif name == 'rpc_online_work_use_stuff':
        # The live combat controller owns this transient flag, it may not be checkpointed.
        combat = getattr(player, 'combat', None)
        rules.require(not getattr(combat, 'in_battle', False), 122250)
        ctx['bowl'] = app.codec.wire(new_id())
    elif name == 'offline_work_shishe':
        ctx['target'] = _offline_actor(app, args[0], player)
    elif name in (*_OFFER, 'rpc_online_work_shishe'):
        rules.require(peer, 122209)
        ctx['target'] = trade.owner_of(peer)
        fields = _store(peer, rules.LOCAL)
        rules._bowl({'normal_stuffs_data': _store(peer, 'normal_stuffs_data'),
                     'base': _store(peer, 'base')}, app.world.tw, fields.get('bowl_item'), now)
        if name == 'rpc_online_work_shishe' and hasattr(app.world, 'rescue_runs'):
            actors = rules.bowl_candidates(app.world, player, ctx['scene'])
            bowl = next((a for a in actors.values() if a.entity.wire_id == args[0]), None)
            comp = app.world.tw.get('components', app.world.tw.get('online_begging_config', 1)['interactcom_id'])
            rules.require(bowl and bowl.guid in player.view.members and
                          dist(ctx['pos'], bowl.body.position) <= comp['interact_distance'], 122209)
        if name in _OFFER:
            for candidate in tuple(app.world.players.values()):
                if _active(candidate):
                    record = _store(candidate, rules.LOCAL)
                    rules.require(not (record.get('invite_target') == ctx['target']
                                       and record.get('invite_until', 0) > now), 122232)
            ctx['nonce'] = new_id()
            ctx['nickname'] = player.actor.properties.snapshot_root('base', View.OWNER)['nickname']
    elif name in _CHOICE:
        rules.require(peer, 122213)
        ctx['source'] = _store(peer, rules.LOCAL)
    return ctx


async def _commit(session, player, name, args, now, ctx):
    world = session.app.world
    frame = getattr(session, 'frame_number', 0)
    sid = getattr(session, 'session_id', '')
    key = 'b2work.' + (f'{sid}.{frame}' if frame and sid else uuid4().hex)
    marker = sha256(encode_args([name, *args]).SerializeToString()).digest()

    def change(state):
        try:
            code, value = _execute(state, world.tw, now, name, args, ctx)
        except FieldError as exc:
            raise rules.Refused(30) from exc
        return marker + encode([code, value]).SerializeToString()

    def pay(db, entity, saved):
        rules.require(entity != ctx['target'] and db.execute(
            'SELECT 1 FROM avatars WHERE id=? AND remove_ts=0 AND server_id=?',
            (ctx['target'], session.app.config.server_id)).fetchone(), 122209)
        ledger.queue_parcel(db, key, ctx['target'], ctx['parcel'])

    receipt = await world.change_locked(player, key, change, extra_commit=pay if name in _ALMS else None)
    rules.require(receipt.result.startswith(marker), 120080)
    code, data = decode(pb.PropItem.FromString(receipt.result[len(marker):]))
    if name == 'paoshang_baochao_exchange':
        for gap in data.pop('unpaid', ()):
            day_play.gap(session, name, gap.decode('ascii') if isinstance(gap, bytes) else gap)
    return receipt, code, data


async def _instance(session, player, name, args):
    world = session.app.world
    try:
        if name == 'jieyu_start_jieyu':
            data = await rules.start_rescue(world, player, args[0])
        else:
            run = rules._run(world, player)
            rules.require(run, 12)
            data = await rules.progress_rescue(world, run, time.time(), player=player,
                                               action=name, args=args)
            if run.phase == 5 and name == 'jieyu_leave':
                return
        code = 0
    except rules.Refused as exc:
        code, data = exc.code, exc.data
    except (ValueError, KeyError, TableError, day_play.Unsupported):
        code, data = 29, {}
    async with player.lock:
        await trade.deliver(session, player, [], [reply(name, code, data)])


async def handle(session, name, args):
    app = session.app
    player = app.world.players.get(session.entity.guid)
    if not player or player.session is not session:
        return
    if (hasattr(app.world, 'rescue_runs') and name in ('jieyu_start_jieyu', 'jieyu_get_temp_state',
                                                      'jieyu_start_collect', 'jieyu_leave')):
        return await p10_scene.finish_locked(_instance(session, player, name, args), 'jieyu-request')
    peer = _peer(app, player, name, args, trade.clock())
    recipient = notification = None
    # Every two-party operation uses the same acquisition order. Settlement
    # and the recipient parcel share the sender's checkpoint transaction.
    async with AsyncExitStack() as locks:
        actors = sorted([player, peer] if peer else [player], key=lambda p: p.actor.guid)
        for actor in actors:
            await locks.enter_async_context(actor.lock)
        if not _active(player) or app.world.players.get(player.actor.guid) is not player:
            return
        now = trade.clock()
        receipts = []
        try:
            if peer and _peer(app, player, name, args, now) is not peer:
                raise rules.Refused(122213)
            ctx = _context(app, player, peer, name, args, now)
            receipt, code, data = await _commit(session, player, name, args, now, ctx)
            receipts.append(receipt)
            if name.startswith('jail_') and hasattr(app.world, 'rescue_runs'):
                await rules.prison_transfer_locked(app.world, player)
            if name in _ALMS:
                recipient = ctx['target']
            elif name in _OFFER:
                method = 'rpc_online_work_be_robbed' if 'rob' in name else 'rpc_online_work_be_kidnapped'
                notification = (method, 0, dict(data, opposite_avatar_id=ctx['wire'],
                                                 opposite_avatar_nickname=ctx['nickname']))
            elif name in _CHOICE:
                notification = (_WORK[name], code, dict(data, is_be_kidnapped=False))
        except rules.Refused as exc:
            code, data = exc.code, exc.data
        except (TypeError, ValueError, TableError, OverflowError, KeyError):
            code, data = 120080, {}
        answer = reply(name, code, data)
        await trade.deliver(session, player, receipts, [answer] if answer else [])
        if notification and peer:
            await trade.deliver(peer.session, peer, [], [notification])
    if recipient:
        await auction.collect(app, recipient)


ROUTES = {name: Method(handle, (arity,), 'catalog') for arity, names in (
    (0, '''jail_buy_out jail_caught_into_prison jail_cheat_guard jail_load_finish
           jail_release_from_offlinework jail_release_from_prison jail_release_prison
           jail_special_release jieyu_get_temp_state jieyu_leave offline_work_refresh
           paoshang_baochao_exchange paoshang_check_today paoshang_drop_baochao
           paoshang_guild_money_exchange rpc_online_work_leave_beg yabiao_ask_beg yabiao_break_beg'''),
    (1, '''identity_confirm_identity jiebiao_choose_beg jiebiao_enter_fuben_reply
           jiebiao_tackle_request jiebiao_try_jiebiao jieyu_get_prison_data jieyu_start_collect
           jieyu_start_jieyu rpc_get_finished_offline_work rpc_online_work_kidnap_choice
           rpc_online_work_rob_choice rpc_online_work_use_stuff yabiao_rejoin_team_request
           yabiao_tackle_request'''),
    (2, '''paoshang_qianliyan_by_goods_id rpc_online_work_kidnap rpc_online_work_rob
           rpc_receive_offline_work rpc_set_offline_work_config'''),
    (3, 'jieyu_apply_help offline_work_shishe rpc_online_work_shishe'),
) for name in names.split()}
