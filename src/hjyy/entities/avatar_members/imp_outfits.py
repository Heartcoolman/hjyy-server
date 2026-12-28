"""TW 63.1.1.79. Only catalog characters have the verified clothing inventory.

Effects, permanent mounts, room queries and identity food are server-only draft.
"""
import time
from uuid import uuid4

from hjyy.services import consumables, dyeing, life_skills, miwen, mounts, p8_achieve_book, p8_mingge
from hjyy.services import replace_effects, title
from hjyy.services.chapter import instance_key
from hjyy.services.outfits import OutfitError, is_outfit_item, view_safe
from hjyy.services.stacks import BAD_ID, BAD_ITEM, USE
from hjyy.services.recovery import IDENTITY_BAG, use_locked
from hjyy.services.task_items import BAG, NORMAL_BAG
from hjyy.sync.schema import View
from .imp_growth import use_ultimate_locked
from .registry import Method

# common/consts/stuff_consts.py: ACTION_USE_STUFF=1 and error codes.
_USE_ERRORS = {
    'already_unlocked': 112077,  # E_ERROR_FASHION_HAS_UNLOCK
    'ineligible': 105079,        # E_ERROR_SCHOOL_LIMIT
    'not_owned': 105096,         # E_ERROR_ID
    'invalid_level': 109053,     # E_ERROR_CANNOT_USE_LEVEL_LIMIT
}


async def cloakroom_event(session, name, args):
    # cloakroom_main:22 clears _my_room_data before cloakroom_service:201.
    # imp_cloakroom:35 uses ERROR_CLOAKROOM_NOT_EXIST -> my_room_not_exist:337.
    # _reset_my_room:579 then shows the empty panel without indexing showrooms[0].
    # :265 is the equivalent request for the current room. No local room exists.
    msg, = args
    if (type(msg) is dict and msg.keys() == {'event', 'data'} and msg['data'] == {}
            and msg['event'] in (b'cloakroom_get_showrooms', b'sync_cloakroom_data')):
        await session.reply('rpc_cloakroom_event_back', dict(event=msg['event'], e_c=157271, data={}))
        return
    from hjyy.services.p13_frozen_fallback import CLOSED
    session.log('world', event='frozen_feature_rejected', category_name='天慕雅苑',
                rpc_name=name, reason='frozen')
    await session.reply('rpc_notice_pop', CLOSED, [])


def permanent_mount(tw, item):
    """Only accept a permanent 1611 template linked in both directions.

    stuff_func.activate_mount:1293 -> StuffService.use_stuff:1119 and
    mount_service:229,278 use the stack ID and has_mounts[no] = -1.
    Neither index97#120 nor the localized stuff_button_config has key 1611.
    The client button remains unverified. Do not alias 1611 to function 65.
    """
    no, number = item.get('horse_change'), item.get('no')
    if (item.get('type') != 2 or item.get('subtype') != 6 or item.get('click_button_config') != 1611
            or item.get('unlock_mode') != 2 or item.get('effect_time') or not no):
        return None
    ride = tw.rows['ride_data'].get(no, {})
    link = tw.rows['mount_stuffs'].get(no, {})
    if (ride.get('no') == link.get('mount_no') == no and ride.get('stuff_no') == number
            and number in link.get('stuff_nos', ())):
        return no
    return None


def _apply(outfits, state, name, args, now):
    # common/consts/equip_consts.py: E_UNLOCK_EQUIP_VIEW, E_REFRESH_EQUIP_YIGUI,
    # PARAM_TYPE_DRESS_UP_EQUIP_VIEW, PARAM_TYPE_TAKE_OFF_EUIQP_VIEW, ERR_OK.
    # imp_equips.py:16 -> EquipService.equips_do_event:175 consumes one Dict.
    outfits.restore_live(state, now)
    if name == 'rpc_use_stuff':
        no = outfits.unlock(state, instance_key(args[0]), now)
        return dict(event=1, errcode=0, data=dict(first_active=True, No=no))
    equip = state['equip_views']
    if name == 'rpc_equip_view_no2pos':
        # MultiAttachStateView:98,118,136 selects 0/1 on an unlocked view.
        # EquipService:2382 sends the four values, equip_consts event 34
        # feeds cloth_content._on_multi_attach_state:917. No custom offsets.
        no, pos, offset, values = args
        if (not view_safe(outfits.tw, no) or no not in equip['has_views'] or outfits.info(no).view_type != 24
                or type(pos) is not int or pos not in (0, 1)
                or type(offset) is not int or offset != 0 or values != []):
            raise OutfitError('invalid_attachment')
        equip['dress_pos'][no] = pos
        return dict(event=34, errcode=0, data=dict(view_no=no, pos=pos, is_offset=False))
    # cloth_utility.equip:1567 / demount:1648 pass a list and source to
    # EquipService:878-886. Only CALL_FROM_NORMAL is handled here.
    if len(args) != 2:  # The single-argument variant belongs to MidAutumnVisitMain.
        raise OutfitError('unsupported_event')
    nos, source = args
    if type(nos) is not list or type(source) is not int or source != 0:
        raise OutfitError('unsupported_request')
    off = name == 'rpc_take_off_equip_view'
    equip['dress_views'] = outfits.plan(state['base'], equip['has_views'], outfits.slots(state),
                                        nos, take_off=off)
    dyeing.refresh(outfits.tw, state)
    return dict(event=2, errcode=0, data=dict(type=2 if off else 1, No=nos, from_type=source))


async def apply_outfit(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    if name == 'rpc_use_stuff':
        from hjyy.services import p11_treasure_guild_war as wars
        if await wars.use_compass(world, player, args[0]):
            return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME':
            return
        if player.pending:
            if name == 'rpc_use_stuff':
                await session.reply('rpc_stuff_operation_back', USE, BAD_ITEM, {})
            return
        state = player.actor.properties.snapshot(View.OWNER)
        if name == 'rpc_use_stuff':
            key = instance_key(args[0])
            # npcshop_items[135,198] grant 341026 to the identity tab.
            # Resolve the exact instance before falling through to box retries.
            if key in state.get(IDENTITY_BAG, {}):
                if (key not in state[NORMAL_BAG] and key not in state[BAG]
                        and await use_locked(world, player, key, 1)):
                    return
                await session.reply('rpc_stuff_operation_back', USE, BAD_ID, {})
                return
            if (key not in state[NORMAL_BAG] and getattr(world, 'festivals', None)
                    and await world.festivals.retry_empty_box_locked(player, key, 1)):
                return
            if (key not in state[NORMAL_BAG] and key not in state[BAG]
                    and any(key in state.get(root, {}) for root in consumables.BOX_BAGS[1:])):
                if not await consumables.use_box_locked(world, player, key):
                    await session.reply('rpc_stuff_operation_back', USE, BAD_ITEM, {})
                return
            if key not in state[NORMAL_BAG] or key in state[BAG]:
                # Keep unsupported task-item requests in the existing redacted diagnostics.
                session.unknown('entity', session.app.rpc_catalog.get(name).index, None, name, args)
                await session.reply('rpc_stuff_operation_back', USE, BAD_ID, {})
                return
            number = state[NORMAL_BAG][key]['No']
            # TW stuff_func.use_stuff → StuffService:1125; subtype 45 grants
            # stuff_items.face_id. CharacterService:183 reads the ID directly.
            # Only the five audited guide faces are supported (server-only draft).
            stuff = world.tw.get('stuff_items', number)
            if (stuff.get('type') == 3 and stuff.get('subtype') == 45
                    and stuff.get('face_id') and any(
                        target.get('type') == 1 and target.get('face_character') == stuff['face_id']
                        for target in world.tw.rows['character_yushe_data'].values())):
                face = stuff['face_id']
                if (state[NORMAL_BAG][key]['wrap_count'] != 1 or face in state['character']['faces']
                        or face not in world.tw.rows['character_face']):
                    await session.reply('rpc_stuff_operation_back', USE, BAD_ITEM, {'No': number})
                    return

                def learn_face(draft):
                    del draft[NORMAL_BAG][key]
                    draft['character']['faces'][face] = dict(ID=face, passive_skill_id='')
                    return b'character.face'

                receipt = await world.change_locked(player, uuid4().hex, learn_face)
                await world.flush_owner(player)
                await session.reply('rpc_character_event', dict(
                    event=p8_mingge.EVENT_OBTAIN_FACE, error_code=0, data=face))
                await session.reply('rpc_stuff_operation_back', USE, 0, {'No': number})
                await session.app.db.delivered(receipt)
                return
            if number in world.tw.rows['juexue_enhance_items']:
                await use_ultimate_locked(world, player, state, key)
                return
            if await consumables.use_new_attr_locked(world, player, key, number):
                return
            mount_no = permanent_mount(world.tw, stuff)
            if mount_no is not None:
                # Same locked commit and stack consumption as unlock_mount_locked.
                # No automatic equip, mode change or ride event.
                data = state['mounts_data']
                code = mounts.ALREADY_PERMANENT
                if not mounts.ride_available(world.tw, mount_no):
                    code = BAD_ITEM
                elif data['has_mounts'].get(mount_no) != -1:
                    data['has_mounts'][mount_no] = -1
                    await mounts._publish(world, player, state['mount'], data, key=key)
                    code = 0
                await session.reply('rpc_stuff_operation_back', USE, code, {'No': number})
                return
            if await mounts.unlock_mount_locked(world, player, key):
                return
            if await use_locked(world, player, key, 1):
                return
            if await miwen.use_locked(world, player, key):
                return
            if await consumables.use_playtest_item_locked(world, player, key):
                return
            if await replace_effects.use_item_locked(world, player, key):
                return
            if await title.use_item_locked(world, player, key):
                return
            if await consumables.use_box_locked(world, player, key, 1):
                return
            row = world.tw.get('stuff_items', number)
            if row.get('recipe_id'):
                draft = player.actor.properties.snapshot(View.STORE)
                code = life_skills.learn_formula(draft, world.tw, key)
                if code != life_skills.OK:
                    await session.reply('rpc_stuff_operation_back', USE, code, {'No': number})
                    return

                def save_formula(target):
                    target['interactcom_skill'] = draft['interactcom_skill']
                    if key in draft[NORMAL_BAG]:
                        target[NORMAL_BAG][key]['wrap_count'] = draft[NORMAL_BAG][key]['wrap_count']
                    else:
                        del target[NORMAL_BAG][key]
                    return b'formula'

                receipt = await world.change_locked(player, uuid4().hex, save_formula)
                await world.flush_owner(player)
                await session.reply('rpc_stuff_operation_back', USE, 0, {'No': number})
                await session.app.db.delivered(receipt)
                return
            if not is_outfit_item(row):
                session.app.gaps.record('stuff', name, 'unsupported_item', session=session)
                session.log('protocol', event='unsupported_item', rpc_name=name, No=number)
                await session.reply('rpc_stuff_operation_back', USE, BAD_ITEM, {'No': number})
                return
        try:
            event = _apply(world.outfits, state, name, args, int(time.time()))
        except OutfitError as exc:
            session.app.gaps.record('outfit', name, exc.reason, session=session)
            if name == 'rpc_use_stuff':
                item_no = state[NORMAL_BAG].get(key, {}).get('No')
                err = _USE_ERRORS.get(exc.reason, BAD_ITEM)
                extra = {'No': item_no} if type(item_no) is int else {}
                await session.reply('rpc_stuff_operation_back', USE, err, extra)
            return

        yayun_replies = []

        def save(draft):
            draft['equip_views'] = state['equip_views']
            yayun_replies[:] = p8_achieve_book.recalculate_yayun(draft, world.tw)
            if name == 'rpc_use_stuff':
                # Keep private stack metadata absent from the owner projection.
                if key in state[NORMAL_BAG]:
                    draft[NORMAL_BAG][key]['wrap_count'] = state[NORMAL_BAG][key]['wrap_count']
                else:
                    del draft[NORMAL_BAG][key]
            return b'outfit'

        receipt = await world.change_locked(player, uuid4().hex, save)
        # The unlock callback opens the wardrobe immediately and reads has_views.
        await world.flush_owner(player)
        await session.reply('equips_do_event', event)
        if name == 'rpc_use_stuff':
            # imp_stuffs:16 -> stuff_service:221–222,251–271 uses the template
            # number of the consumed stack, not the newly unlocked view.
            await session.reply('rpc_stuff_operation_back', USE, 0, {'No': number})
        for reply in yayun_replies:
            await session.reply(*reply)
        await session.app.db.delivered(receipt)


ROUTES = {
    'rpc_equip_view_no2pos': Method(apply_outfit, (4,), 'catalog'),
    'rpc_use_stuff': Method(apply_outfit, (1,), 'catalog'),
    'rpc_dress_equip_view': Method(apply_outfit, (1, 2), 'catalog'),
    'rpc_take_off_equip_view': Method(apply_outfit, (1, 2), 'catalog'),
}
