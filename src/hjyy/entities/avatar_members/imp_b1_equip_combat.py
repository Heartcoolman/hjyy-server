"""B1 TW 63.1.1.79 request routing and ownership. server-only draft.

See M3_WAVE_B1_SPEC.md for the exact C2S sites. imp_equips:20 dispatches
rpc_<event>(err, data) to equip_studio_service:105–533. imp_equip_attr:
113,180,376,385, imp_diamond_fangan:11–22 and imp_rpc_helper:72 receive the
typed receipts below. No client field becomes a callback name.
"""
import asyncio
from contextlib import AsyncExitStack
import time
from uuid import uuid4

from hjyy.services import b1_equip_combat as svc
from hjyy.services import equip_upgrade as upgrade
from hjyy.services.chat_social import inspection_viewer, local_host
from hjyy.services.movement import movement_delivery
from hjyy.services.tables import TableError
from hjyy.storage.lunjian import save_opponent
from hjyy.sync.live import FieldError, validate_live
from hjyy.sync.schema import View
from .registry import Method

_EQUIP = {
    'equip_engrave': 2, 'equip_rebuild_by_equip_no': 8, 'equip_rebuild_help_auth': 2,
    'equip_refine_fate_help': 1, 'equip_refine_fate_help_other': 4,
    'equip_reset_rebuild_tag_by_client': 0, 'rpc_active_refine_plan': 2,
    'rpc_clear_equip': 1, 'rpc_deupstage_equip': 1, 'rpc_diamond_fangan_open_new': 1,
    'rpc_diamond_fangan_switch_number': 1, 'rpc_equip_add_refine_fate': 1,
    'rpc_equip_kezi': 4, 'rpc_equip_pile_up_multi': 1, 'rpc_equip_pile_up_one': 1,
    'rpc_equip_swap': 2, 'rpc_equip_unpile': 2, 'rpc_quick_sym_diamond_protected': 4,
    'rpc_set_auto_diamond_to_com_token': 1, 'rpc_sym_diamond_protected': 3,
    'rpc_take_off_all_equips_at_once': 0, 'rpc_unlock_refine_plan': 2,
    'rpc_select_target_config': 1,
}
_COMBAT = {
    'ai_callback': 1, 'ai_report_collision_change': 2, 'ai_report_is_qian_xing': 1,
    'ai_report_move': 1, 'buff_rpc_add_boss_buff': 4, 'buff_rpc_remove': 2,
    'remove_buff_immediate': 1, 'remove_other_buff_immediate': 2,
    'revive_inplace_and_leave': 0, 'rpc_add_hit_from': 2, 'rpc_client_ai_callback': 3,
    'rpc_get_nearest_navi_point_back': 2, 'rpc_get_next_navi_point_back': 2,
    'rpc_sync_pos_by_buff': 2, 'bot_fellow_client_callback': 1,
    'bot_leader_client_callback': 1, 'bot_leader_enter_real_kill_monsters': 0,
    'rpc_get_guild_boss_info': 0, 'rpc_kill_self': 0, 'rpc_set_fuben_weather': 2,
}
_STUDIO = {
    'equip_engrave': 'engrave', 'equip_rebuild_help_auth': 'rebuild_help_auth',
    'equip_rebuild_by_equip_no': 'rebuild_by_equip_no',
    'equip_refine_fate_help': 'refine_fate_help',
    'equip_refine_fate_help_other': 'refine_fate_help_other',
    'rpc_equip_add_refine_fate': 'add_refine_fate_back',
    'rpc_equip_kezi': 'equip_kezi_back', 'rpc_equip_pile_up_multi': 'equip_pile_up_multi_back',
    'rpc_equip_pile_up_one': 'equip_pile_up_one_back', 'rpc_equip_unpile': 'equip_unpile_back',
}
_SETTINGS = {'rpc_set_auto_diamond_to_com_token', 'rpc_select_target_config',
             'equip_reset_rebuild_tag_by_client'}
_JINWU = 'rpc_exchange_equip_jinwu'
_PROTECTED = ('rpc_quick_sym_diamond_protected', 'rpc_sym_diamond_protected')


def reply(name, code, data):
    result = upgrade.FAILED if code else upgrade.SUCCEED
    if name in _STUDIO:
        return 'rpc_equip_studio', _STUDIO[name], code, data
    if name in ('rpc_active_refine_plan', 'rpc_unlock_refine_plan'):
        return name.removesuffix('_plan') + '_back', result, code
    if name == 'rpc_equip_swap':
        return 'rpc_swap_equip_back', code or result
    if name == 'rpc_deupstage_equip':
        return 'rpc_deupstage_equip_back', result, code, data
    if name in ('rpc_diamond_fangan_switch_number', 'rpc_clear_equip'):
        return name + '_back', code, data
    if name == 'rpc_diamond_fangan_open_new':
        return name + '_back', code
    if name in _PROTECTED:
        return name.removesuffix('_protected') + '_back', result, code or upgrade.SUCCEED, data
    if code:
        return 'rpc_notice_pop', code, []


async def _deliver(world, player, receipt, packet):
    async with movement_delivery(player.session):
        if receipt:
            await world.flush_owner(player)
        if packet:
            await player.session.reply(*packet)
    if receipt:
        await world.app.db.delivered(receipt)


def _error(exc):
    if isinstance(exc, svc.Refused):
        return exc.code or svc.INVALID
    if isinstance(exc, FieldError) and exc.reason in ('bag_full', 'over_limit'):
        return svc.growth.BAG_TOO_FULL
    return svc.INVALID


async def armory_locked(world, player, name, args):
    """P9 remains the only owner. The caller already holds the player's lock."""
    from .imp_p9_zongpai import ARMORY

    receipt, code = None, 0
    try:
        svc.require(not player.combat.in_battle, svc.z.IN_BATTLE)

        def mutate(state):
            svc.armory(state, world.tw, name, args)
            return name.encode('ascii')

        receipt = await world.change_locked(player, uuid4().hex, mutate)
    except (svc.Refused, FieldError, TableError) as exc:
        code = _error(exc)
    await _deliver(world, player, receipt, ('rpc_bqk_back', ARMORY[name][0], code, {}))


def _peer(world, pid):
    return world.teams.active(pid) if type(pid) is bytes and len(pid) in (12, 16) else None


async def _query(world, player, args):
    pid, callback, host = args
    if type(callback) is not int or not 0 <= callback < 2**63:
        return
    data = {}
    peer = _peer(world, pid)
    if (peer and local_host(world.app, host)
            and inspection_viewer(world, player.session.entity.wire_id, pid)):
        data = svc.public_equips(peer.actor.properties.snapshot_root(svc.WORN, View.OWNER))
    await player.session.reply('rpc_helper_from_server', callback, data)


async def _gear(world, player, name, args):
    now = int(time.time())
    receipt, code, result = None, 0, {}
    if name == _JINWU and (type(args[1]) is not int or not 0 < args[1] < 2 ** 63):
        return
    try:
        if name not in _SETTINGS:
            svc.require(not player.combat.in_battle and not player.combat.dead, svc.refine.IN_BATTLE)
        if name == 'equip_rebuild_help_auth':
            before = player.actor.properties.snapshot(View.OWNER)
            ticket = svc.rebuild_offer(before, world.tw, args, now, uuid4().hex)
            player.combat.b1_rebuild = ticket
            result = ticket[1]
        else:
            def mutate(state):
                nonlocal code
                try:
                    if name in _PROTECTED:
                        # equip_attr_service:467–470,484–486 sends the same
                        # three/four fields, with protection selected by name.
                        code, data = svc.gems.combine(state, world.tw, *args, quick=name == _PROTECTED[0],
                                                      protected=True, now=now)
                        svc.require(code in (0, svc.gems.RAND_FAIL), code)
                        result.update(data)
                    else:
                        result.update(svc.gear(state, world.tw, name, args, now))
                except (FieldError, TableError) as exc:
                    raise svc.Refused(_error(exc), 'invalid_equipment') from exc
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, mutate)
            if name == 'equip_refine_fate_help':
                cfg = world.tw.get('refine_hudong', 1)
                player.combat.b1_help = now + cfg['help_time'], set()
    except (svc.Refused, FieldError, TableError) as exc:
        code, result = _error(exc), {}
    if name == _JINWU:
        # equip_onekey_transform:358–379 reads err only on failure.
        packet = 'rpc_helper_from_server', args[1], (dict(r=False, err=code) if code else result)
    else:
        packet = reply(name, code, result)
    await _deliver(world, player, receipt, packet)


async def _assist(world, player, owner, name, args):
    """Both GUID locks held in ascending order. A paid helper action and
    the target's luck share the same SQLite transaction and revision checks.
    Requests are session-scoped. One-use authorization never survives logout.
    """
    now = int(time.time())
    pid = player.session.entity.wire_id
    owner_id = args[0]
    svc.require(owner and owner is not player and _peer(world, owner_id) is owner)
    svc.require(not world.teams.blocked(pid, owner_id))
    svc.require(not any(p.combat.dead or p.combat.in_battle for p in (owner, player)),
                svc.refine.IN_BATTLE)
    helper_name = player.actor.properties.snapshot_root('base', View.OWNER)['nickname']
    result = {}
    if name == 'equip_rebuild_by_equip_no':
        svc.require(type(args[1]) is int and args[1] == world.app.config.server_id)
        offer = getattr(owner.combat, 'b1_rebuild', None)

        def roll(state):
            svc.rebuild_other(state, world.tw, args, now, offer, helper_name)
            return name.encode('ascii')

        receipt = await world.change_locked(owner, uuid4().hex, roll)
        owner.combat.b1_rebuild = None
        await _deliver(world, owner, receipt, ('rpc_equip_studio', 'rebuild', 0, {}))
    else:
        ticket = getattr(owner.combat, 'b1_help', None)
        cfg = world.tw.get('refine_hudong', 1)
        svc.require(ticket and now < ticket[0] and pid not in ticket[1]
                    and len(ticket[1]) < cfg['help_people'])
        _, mode, _, stuff = args
        if mode != 3:
            stuff = 0  # never reflect the client's free-form object to another player
        op = uuid4().hex
        target = owner.actor.properties
        detached = target.fork()
        results = []

        def debit(state):
            recipient = {svc.WORN: detached.snapshot_root(svc.WORN, View.OWNER),
                         'base': detached.snapshot_root('base', View.OWNER)}
            delta = svc.help_fate(state, recipient, world.tw, mode, stuff, now)
            result.update(mode=mode, nickname=helper_name, stuff_no=stuff,
                          helper_count=len(ticket[1]) + 1, fate=delta)
            return name.encode('ascii')

        def grant(state):
            worn = state[svc.WORN]
            worn['refine_fate'] = worn.get('refine_fate', 0) + result['fate']
            validate_live(state, detached.schema)
            world._validate_inventory(state, owner.session)
            return name.encode('ascii')

        def save(db, entity, saved):
            results.append(save_opponent(db, detached, op, grant))

        async def commit():
            pay = await world.change_locked(player, op, debit, extra_commit=save)
            target.publish(detached)
            ticket[1].add(pid)
            return pay

        task = asyncio.create_task(commit())
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        receipt = task.result()
        if cancelled:
            raise asyncio.CancelledError
        await _deliver(world, owner, results[0], ('rpc_equip_studio', 'equip_help_modify_fate_back', 0, result))
        await _deliver(world, player, receipt, reply(name, 0, result))
        return
    await _deliver(world, player, None, reply(name, 0, result))


async def request(session, name, args):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if not player or player.session is not session or session.state != 'IN_GAME' or player.pending:
        return
    assist = name in ('equip_rebuild_by_equip_no', 'equip_refine_fate_help_other')
    owner = _peer(world, args[0]) if assist else None
    players = [player] if owner is None or owner is player else [owner, player]
    async with AsyncExitStack() as stack:
        for peer in sorted(players, key=lambda p: p.actor.guid):
            await stack.enter_async_context(peer.lock)
        if (world.players.get(player.actor.guid) is not player or player.session is not session
                or session.state != 'IN_GAME' or player.pending):
            return
        if name == 'query_player_equips':
            return await _query(world, player, args)
        if assist:
            try:
                return await _assist(world, player, owner, name, args)
            except (svc.Refused, FieldError, TableError) as exc:
                return await _deliver(world, player, None, reply(name, _error(exc), {}))
        if name in _EQUIP or name == _JINWU:
            return await _gear(world, player, name, args)
        if not await svc.combat_locked(world, player, name, args, time.time()):
            session.log('protocol', event='b1_combat_rejected', rpc_name=name)


ROUTES = {
    **{n: Method(request, (arity,), 'catalog') for n, arity in {**_EQUIP, **_COMBAT}.items()},
    'buff_rpc_add': Method(request, (1, 3), 'catalog'),
    'combat_report_skill_cue': Method(request, (0,), 'catalog', (
        'eid', 'skill_seq', 'cue_seq', 'skill_id', 'cue_type', 'cue_data', 'pos', 'yaw')),
    # misc_service:129 supplies callback. net_rpc_helper:19–33 and
    # imp_rpc_helper:30–38 replace it with callback_id on the actual wire.
    'query_player_equips': Method(request, (0,), 'catalog', ('pid', 'callback_id', 'hostnum'),
                                  alternatives=((0, ('pid', 'callback', 'hostnum')),)),
    _JINWU: Method(request, (1,), 'catalog', ('callback_id',), alternatives=((1, ('callback',)),)),
}
