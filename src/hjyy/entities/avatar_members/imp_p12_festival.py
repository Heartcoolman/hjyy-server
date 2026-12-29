"""Reviewed festival callers in TW 63.1.1.79. Only actual C2S are registered."""
import json

from hjyy.services import p12_festival_rules as rules
from .registry import Method


async def request(session, name, args):
    return await session.app.world.festivals.request(session, name, args)


# festival_sale_service:296/298, festival_service:1120/1433,
# festival_activity_manager:530, festival_exchange:185, festival_winter_exchange:329,
# festival_choose_zongzi:120, festival_compose:267, festival_popo_service:19,
# festival_rebate_service:96, festival_taqing_new_task:374, festival_cloth_lottery_service:64/67,
# festival_box_rebate_service:29. Boxes use the existing rpc_use_stuff[_multi] handlers.
ROUTES = {name: Method(request, arity, 'catalog') for name, arity in {
    'rpc_guren_zhisi_worship': (1,),  # guren_zhisi_service:19
    rules.SHOP: (3, 4), rules.SIGN: (2,), rules.ONLINE: (1,), rules.TASK: (1,),
    rules.REDEEM: (2,), rules.WINTER: (2,), rules.CHOOSE: (1,), rules.COMMIT: (2,),
    rules.COMPOSE: (5,), rules.REBATE: (2,), rules.TOKEN: (2,),
    rules.DRAW: (1,), rules.SUBPOOL: (1,), rules.HIGH_REBATE: (3,),
}.items()}


async def acknowledge(session, name, args, code, result):
    """Never send the ledger, RNG internals, or a fabricated success event."""
    data = result['data'] if result else {}
    if name == rules.SHOP:
        # imp_festival_shop:11 and festival_sale_service:306–319.
        await session.reply(name, code, [[result['ref'], data['count']]] if result else [])
    elif name == rules.SIGN:
        await session.reply(name, code, {})  # imp_festival_activity:158–164
    elif name == rules.TASK:
        await session.reply('rpc_try_receive_festival_activity_task_back', code)
    elif name == rules.ONLINE:
        await session.reply('rpc_new_year_fetch_reward_back', code)
    elif name in (rules.REDEEM, rules.WINTER, rules.COMMIT, rules.CHOOSE):
        # exchange_activity_consts:5/8 EVENT_EXCHANGE_ACTIVITY=ERR_OK=1.
        # festival_service:598–609 restores E_FESTIVAL_EXCHANGE_BACK; the
        # choice UI opens the next view unconditionally, even on errors.
        if name == rules.CHOOSE and code:
            return await session.reply('rpc_notice_pop', code, [])
        await session.reply('rpc_exchange_activity_event',
                            dict(event=1, errcode=code or rules.EXCHANGE_OK, data={}))
    elif name == rules.COMPOSE:
        # imp_tongqu_popo:13–24. The transposed spelling is in the archive.
        await session.reply('rpc_activtiy_general_compose_back',
                            dict(event='e_festival_general_compose', e_c=code, data=data))
    elif name == rules.TOKEN:
        # imp_festival_taqing_new_consume_fanli:21–28,
        # FestivalTaQingNewTask._RefreshConsumeUICallback:92 reads idx.
        await session.reply('token_exchange_do_event',
                            dict(errcode=code, data={'idx': result['ref']} if result else {}))
    elif name == rules.REBATE:
        await session.reply('new_year_rebate_fetch_back', code, {})  # imp_festival_shop:21
    elif name == rules.BOX:
        await session.reply('rpc_stuff_operation_back', 1, code, {'No': args[0]})
    elif name in rules.OBJECTIVES and result:
        from hjyy.services import chapter
        tid, info = str(result['ref']), {'task_no': data['task']}
        await session.reply('task_event_from_server', tid, info, chapter.MODIFY, [data['field']])
        if name == 'try_finish_task_event':
            await session.reply('finish_task_event_back', True, chapter.OK, tid, info)
    elif name in (rules.FINISH, rules.ABANDON) and result:
        detail = {'task_no': data['task']}
        if name == rules.FINISH:
            await session.reply('finish_task_back', True, 0, detail, str(result['ref']))
            if data.get('completed'):
                await session.reply('rpc_finish_festival_activity_task_back', result['mode'])
        else:
            await session.reply('abandon_task_back', True, 0, detail, False)
    elif code and name not in rules.RING_ACTIONS:
        # Draw success is an actual rpc_reward_recieve sent by flush_owner.
        await session.reply('rpc_notice_pop', code, [])


async def confirm_snapshot(session, entity_id, revision):
    """A login snapshot supersedes property deltas, not an unseen random result."""
    # SERVER_DRAFT_POLICY: on a fresh connection the first matching retry
    # of a previously undelivered draw consumes its original result. A new
    # batch/role, different arguments or an already delivered action never match.
    db = session.app.db
    session._p12_retry = {}
    batches = {pub.batch for pub in session.app.world.festivals.publications.values()}
    for receipt in await db.pending(entity_id):
        if receipt.revision <= revision and receipt.operation.startswith(('p12.play.', 'p12.view.')):
            if receipt.operation.startswith('p12.play.'):
                result = json.loads(receipt.result)
                parts = receipt.operation.split('.', 4)
                if parts[2] in batches and result['name'] in (
                        rules.DRAW, rules.SUBPOOL, rules.BOX, rules.COMPOSE, rules.SHOP):
                    prefix = '.'.join(parts[:4]) + '.'
                    key = (entity_id, prefix, result['name'], result['fingerprint'])
                    session._p12_retry.setdefault(key, []).append(receipt)
                    continue
            await db.delivered(receipt)
