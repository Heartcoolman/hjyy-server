"""B3 TW 63.1.1.79 avatar and account members. server-only draft.

C2S sites: docs/M3_WAVE_B3_B4_SPEC.md. Replies are the declared imp_face_info,
imp_tianjimilu, imp_collection_book, imp_rank and imp_mentor signatures. No
client-controlled callback or owner-supplied participant list is forwarded.
"""
from contextlib import AsyncExitStack
from hashlib import sha256
import time
from uuid import uuid4

from generated.common_pb2 import PropItem
from hjyy.protocol.prop_codec import decode, encode, encode_args
from hjyy.services import b3_collect_look as svc, level_cap, p9_zongpai, p10_scene, trade
from hjyy.services import xiuwei_rank as rank
from hjyy.services.chapter_rules import NPC_RADIUS
from hjyy.services.tables import TableError
from hjyy.storage import friends
from hjyy.sync.schema import View
from .registry import Method

_RANK = {'get_rank_part_list': 'rpc_get_rank_part_list_back',
         'rpc_get_rank_by_key': 'rpc_get_rank_by_key_back',
         'rpc_get_rank_last_data': 'rpc_get_rank_last_data_back'}
_MILU = {'tianjige_get_compare_info': 'compare', 'tianjige_get_ratio_info': 'ratio',
         'tianjige_scenery_collect': 'scenery', 'tianjimilu_get_collection_reward': 'reward',
         'tianjige_send_clue': 'seek_clue'}
_TAOLI = 'pull_contribute_taoli_ranklist'


def _reply(name, code, data, args):
    if name in svc.RENAME:
        # change_name:160-166 expects errcode, not a bare integer.
        return 'base_change_nickname_back', dict(errcode=code, data=data)
    if name in svc.BOOK:
        event = 'e_collection_book_view_item' if name == svc.BOOK[0] else 'e_collection_book_fetch_reward'
        return 'rpc_collection_book_back', dict(event=event, e_c=code, data=data)
    if name.startswith('rpc_makeup_'):
        return 'rpc_makeup_event_back', dict(event=name, err=code, data=data)
    if name.endswith('_default_face_expression'):
        return name + '_back', code, data
    if name == 'rpc_equip_view_collect_reward':
        return name + '_back', code, args[0] if type(args[0]) is int else 0
    if name == 'rpc_equip_view_switch_standing':
        return name + '_back', code
    if name in _MILU:
        return 'rpc_tianjimilu_info_back', _MILU[name], code, data
    if name.startswith(svc.MING):
        if name.endswith('clue_npc_dialog'):
            return svc.MING + 'clue_unlock_back', code, data
        if name.endswith('save_mingxinpian'):
            return name + '_back', code, data.get('postcard_id', '')
        return name + '_back', code
    if name == 'rpc_renwuzhi_fuben_start' and not code:
        return 'rpc_renwuzhi_start_makeup', data['choices']
    if name == _TAOLI:
        return 'rpc_pull_contribute_taoli_ranklist_back', code, data
    if name == 'rpc_get_rank_by_key':
        # rank_detail:308–311 and damijing_main:413–419 add one to the
        # zero-based index. Missing team IDs and unavailable boards use -1.
        key = args[0] if type(args[0]) in (bytes, str) and len(args[0]) <= 128 else ''
        return _RANK[name], data if not code else dict(rank_name=key, rank=-1)
    if name in _RANK:
        return _RANK[name], data if not code else dict(r=0, rank_list=[])
    if code:
        return 'rpc_notice_pop', code, []
    # No dedicated acknowledgement. The projected property change is sufficient.
    return None


async def account(session, name, args):
    """face_service:509–523,703–706. Separate from the avatar payment path."""
    db, host = session.app.db, session.app.config.server_id
    account_id = session.account_id
    if not account_id or session.state not in ('IN_GAME', 'CHARACTER_SELECT'):
        return
    if name == 'face_info_share':
        try:
            code = await db.chat(svc.share, host, account_id, args[0])
        except (svc.Refused, ValueError):
            code = ''
        return await session.reply('face_info_share_back', bool(code), code, 0)
    if name == 'face_info_fetch_data':
        try:
            # The opaque wid cannot identify a different server or an avatar.
            svc.require(type(args[1]) in (bytes, str, int))
            data = await db.chat(svc.fetch, host, args[0])
        except (svc.Refused, ValueError):
            data = {}
        return await session.reply('face_info_fetch_data_back', data)
    if name == 'account_reset_face_info' and session.state == 'CHARACTER_SELECT':
        # face_change_login:32-51 sends no selected character ID. SERVER_DRAFT_POLICY:
        # persist only the caller's private draft. Never replace a paid live face.
        try:
            data = args[0]
            svc.require(type(data) is dict and not data.get('face_makeup_list'))
            parts, _ = svc.face_parts(data.get('face_info'))
            preview = svc.face_preview(data, int(parts[4]))
            await db.chat(svc.reset_face_draft, account_id, host, preview)
        except (svc.Refused, ValueError):
            return


async def _ranking(session, player, name, args):
    world = session.app.world
    app = session.app
    if name == _TAOLI:
        master = app.codec.parse(args[0])
        subject = trade.online(app, master)
        svc.require(subject and p10_scene.active(world, subject))
        root = p10_scene.root(subject, 'mentor')
        students = root.get('my_students', {})
        svc.require(session.char.id == master or session.char.id in students)
        entries = sorted(((pid, points) for pid, points in root.get('taoli_week_add', {}).items()
                          if pid in students), key=lambda item: (-item[1], item[0]))
        return {'rank_list': [dict(pid=app.codec.wire(pid), num=value) for pid, value in entries]}
    key = svc.text(args[0], 128)
    svc.require(rank.known_board(world.tw, key)
                and session.char.level >= rank.open_level(world.tw))
    if name == 'rpc_get_rank_last_data':
        # SERVER_DRAFT_POLICY: no historical snapshot is inferred from the current scores.
        return dict(rank_name=key, r=0, rank_list=[])
    rows = await app.db.chat(rank.committed, app.config.server_id, key, world.tw)
    cap = level_cap.realm_cap(world.tw, app.config)
    listed = rank.standings(world.tw, rows, key, level_cap=cap)
    if name == 'get_rank_part_list':
        limit = args[1]
        svc.require(type(limit) is int and limit >= 0)
        return dict(rank_name=key, r=1, rank_list=[
            rank.entry(row, app.config.server_id, app.codec.wire) for row in listed[:limit or None]])
    target = app.codec.parse(args[1])
    for index, row in enumerate(listed):
        if row['pid'] == target:
            return dict(rank_name=key, rank_key=args[1], rank=index, rank_index=index,
                        data=rank.entry(row, app.config.server_id, app.codec.wire))
    return dict(rank_name=key, rank_key=args[1], rank=-1, rank_index=-1, data={})


def _compare(world, player):
    # SERVER_DRAFT_POLICY: local, online cohort only. Do not include IDs,
    # actual clue maps or any other person's image identifiers.
    own = p10_scene.root(player, 'tianjimilu')
    points = own.get('point', 0)
    sample = [p10_scene.root(p, 'tianjimilu').get('point', 0)
              for p in world.players.values() if p10_scene.active(world, p)]
    return dict(point=points, collected_num=own.get('collected_num', {}),
                ratio=sum(p < points for p in sample) / max(1, len(sample)))


async def _gift(session, name, args):
    app, world = session.app, session.app.world
    value = args[0]
    try:
        svc.require(type(value) is dict and value.get('hostnum', app.config.server_id) == app.config.server_id)
        peer = app.codec.parse(value.get('pid'))
        player = world.players.get(session.entity.guid)
        target = trade.online(app, peer)
        svc.require(player and player.session is session and target and player is not target)
        async with AsyncExitStack() as locked:
            for member in sorted((player, target), key=lambda p: p.actor.guid):
                await locked.enter_async_context(member.lock)
            svc.require(p10_scene.active(world, player) and p10_scene.active(world, target))
            if name == 'tianjige_send_clue':
                svc.require(await app.db.chat(friends.are_friends, session.char.id, peer))
            source = p10_scene.root(player, 'tianjimilu')
            dest = p10_scene.root(target, 'tianjimilu')
            ledger = player.actor.properties.snapshot_root(svc.LOCAL, View.STORE)
            svc.clue_gift(world.tw, source, dest, ledger, name, value.get('clue_id'), int(time.time()))
            receipts = await p10_scene.commit(world, [
                (player, {'tianjimilu': source, svc.LOCAL: ledger}),
                (target, {'tianjimilu': dest}),
            ])
            await p10_scene.finish(world, receipts, player, target)
            await p10_scene.deliver(player, *_reply(name, 0, {}, args))
    except (svc.Refused, p10_scene.Refused, TableError, ValueError, TypeError):
        if session.state == 'IN_GAME':
            await session.reply(*_reply(name, svc.INVALID, {}, args))


def _nearby(player):
    # Same server-published visible incarnation, no names or guessed NPC ids.
    actor = player.view.dialog_npc
    body = player.actor.body
    if actor is None or actor.entity.kind not in ('Npc', 'BattleNpc'):
        return {}
    current = player.session.app.world.candidates(
        body.spaceno, simulator=player.session.is_simulator, viewer=player)
    if current.get(actor.guid) is not actor or not p10_scene.close_to(
            actor.body.position, body.position, NPC_RADIUS):
        return {}
    return {actor.entity.wire_id: actor.template}


async def _commit(session, player, name, args):
    world = session.app.world
    stamp = int(time.time())
    nearby = _nearby(player) if name in ('tianjige_on_npc_chat', svc.MING + 'clue_npc_dialog') else {}
    if name == 'rpc_set_hide_sys_msg_personal_channel':
        target = session.app.codec.parse(args[0])
        svc.require(target != session.char.id and await session.app.db.chat(
            friends.profiles, session.app.config.server_id, [target]))
        args = [session.app.codec.text(target), *args[1:]]
    result = {}
    frame = getattr(session, 'frame_number', 0)
    sid = getattr(session, 'session_id', None)
    op = 'b3look.' + (f'{sid}.{frame}' if sid and frame else uuid4().hex)
    signature = sha256(encode_args([name, *args]).SerializeToString()).digest()

    def mutate(state):
        result.update(svc.apply(state, world.tw, name, args, stamp, body=player.actor.body, npcs=nearby))
        packet = {k: v for k, v in result.items() if k != 'preview'}
        return signature + encode(packet).SerializeToString()

    def persist(db, entity, saved):
        if name in svc.RENAME:
            svc.commit_name(db, entity, result['nickname'])
        if 'preview' in result:
            p9_zongpai.commit_appearance(db, entity, saved, result['preview'])

    extra = persist if name in (*svc.RENAME, 'rpc_makeup_save_face_info') else None
    receipt = await world.change_locked(player, op, mutate, extra_commit=extra)
    svc.require(receipt.result.startswith(signature))
    if name in svc.RENAME and result:
        session.char.nickname = result['nickname']
        player.actor.body.nickname = result['nickname']
    if 'preview' in result:
        p9_zongpai.update_appearance(session, result['preview'])
    return receipt, decode(PropItem.FromString(receipt.result[len(signature):]))


async def handle(session, name, args):
    if session.state == 'CHARACTER_SELECT' and name in svc.FACE_ACCOUNT:
        return await account(session, name, args)
    if name in svc.CLUES:
        return await _gift(session, name, args)
    async with trade.actor(session) as player:
        if player is None:
            return
        receipts = []
        try:
            if name in svc.FACE_ACCOUNT:
                return await account(session, name, args)
            if name == 'face_info_load_statue':
                # Only a visible statue with its own public projection may
                # answer. Never look up an avatar or a private creation draft.
                raw = args[0]
                svc.require(type(raw) is bytes)
                statue = next((m.actor for m in player.view.members.values()
                               if m.actor.entity.kind == 'Statue' and m.actor.entity.wire_id == raw), None)
                data = statue.properties.snapshot(View.OBSERVER) if statue else {}
                return await session.reply('face_info_load_statue_back', raw, data.get('face_data', {}))
            if name in ('rpc_renwuzhi_fuben_start', 'rpc_renwuzhi_start_makeup'):
                world, now = session.app.world, int(time.time())
                if name == 'rpc_renwuzhi_fuben_start':
                    receipt, result = await svc.start_training(world, player, now)
                else:
                    receipt, result = await svc.makeup_training(world, player, args, now)
                receipts.append(receipt)
            elif name in _RANK or name == _TAOLI:
                result = await _ranking(session, player, name, args)
            elif name in ('tianjige_get_compare_info', 'tianjige_get_ratio_info'):
                result = _compare(session.app.world, player)
            else:
                receipt, result = await _commit(session, player, name, args)
                receipts.append(receipt)
            reply = _reply(name, 0, result, args)
        except svc.Refused as exc:
            reply = _reply(name, exc.code, {}, args)
        except (ValueError, TableError, TypeError, rank.Rejected):
            reply = _reply(name, svc.INVALID, {}, args)
        await trade.deliver(session, player, receipts, [reply] if reply else [])


async def confirm_snapshot(session, entity_id, revision):
    for receipt in await session.app.db.pending(entity_id):
        if receipt.operation.startswith('b3look.') and receipt.revision <= revision:
            await session.app.db.delivered(receipt)


ROUTES = {name: Method(handle, (count,), 'catalog') for name, count in {
    'account_reset_face_info': 1,
    'base_change_nickname': 1,
    'change_nickname': 1,
    'collection_progress_unlock_collection_item': 1,
    'face_info_fetch_data': 2,
    'face_info_load_statue': 1,
    'face_info_share': 1,
    'get_rank_part_list': 2,
    'pull_contribute_taoli_ranklist': 1,
    'rpc_collection_book_try_fetch_rewards': 2,
    'rpc_collection_book_try_view_item': 2,
    'rpc_delete_default_face_expression': 0,
    'rpc_dress_equip_view_equip': 2,
    'rpc_dress_set_plan_id': 1,
    'rpc_dress_view_suit': 1,
    'rpc_equip_view_attach_offset': 2,
    'rpc_equip_view_collect_reward': 1,
    'rpc_equip_view_switch_standing': 1,
    'rpc_equips_view_set_view_anim': 2,
    'rpc_get_rank_by_key': 2,
    'rpc_get_rank_last_data': 1,
    'rpc_hair_cut_view': 2,
    'rpc_hair_dyeing_unlock': 3,
    'rpc_hair_dyeing_use': 2,
    'rpc_makeup_auto_unlock': 0,
    'rpc_makeup_buy_plan': 1,
    'rpc_makeup_save_face_info': 2,
    'rpc_renwuzhi_card_interact_operation': 1,
    'rpc_renwuzhi_fuben_start': 0,
    'rpc_renwuzhi_start_makeup': 2,
    'rpc_set_default_face_expression': 1,
    'rpc_set_hide_sys_msg_personal_channel': 3,
    'rpc_set_use_default_face_expression': 1,
    'rpc_show_dress_view': 1,
    'rpc_take_off_equip_view_equip': 1,
    'rpc_upgrade_dress_view': 1,
    'rpc_view_level_up': 1,
    'rpc_view_unlock_suit_pattern': 1,
    'tianjige_get_compare_info': 0,
    'tianjige_get_ratio_info': 0,
    'tianjige_ming_sheng_clue_give': 1,
    'tianjige_ming_sheng_clue_npc_dialog': 1,
    'tianjige_ming_sheng_collect': 1,
    'tianjige_ming_sheng_delete_mingxinpian': 1,
    'tianjige_ming_sheng_get_reward': 1,
    'tianjige_ming_sheng_save_mingxinpian': 1,
    'tianjige_on_npc_chat': 1,
    'tianjige_scenery_collect': 4,
    'tianjige_send_clue': 1,
    'tianjimilu_get_collection_reward': 2,
}.items()}
