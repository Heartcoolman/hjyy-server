"""TW 63.1.1.79 宗派 / 转门派 / 兵器库, server-only draft.

Client call sites: school_change_service.py:147,154, face_service.py:903,908,
body_change.py:85, skill_lingwu_float.py:119,121, skill_detail.py:724,
skill_zongpai_xiulian.py:472, skill_zongpai_preview.py:185 and
homeland_armory_service.py:248,252,256,260,266. imp_zongpai_skill.py:17,24,37
dispatches (Int, List), {event,e_c}, {event,e_c}. imp_homeland_armory.py:15
requires (Str, Int, Dict), using bqk_consts.py EVENT_BQK_* values.
imp_misc.py:25 calls body_change.py:94 with (Int, Dict).
SERVER_DRAFT_POLICY: no consumer reads decipher's ldata. Return an empty
list. Task requests have no dedicated callback. Use the normal chapter event
on success and the matching feature's error-tip callback on failure.
"""
import time
from uuid import uuid4

from hjyy.services import chapter, p9_zongpai as z
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View
from .registry import Method

FETCH = 'fetch_change_school_task'
JOIN = 'try_to_get_zongpai_task'
CHANGE = 'rpc_change_school_by_stuff'
UPGRADE = 'rpc_zongpai_upgrade_step'
SWITCH = 'zongpai_xiulian_switch'
DECIPHER = 'rpc_zongpai_skill_decipher'
SHENRU = 'rpc_zongpai_skill_shenru'
SELECT = 'rpc_zongpai_skill_shenru_select'
ARMORY = {
    'rpc_bqk_canwu': ('EVENT_BQK_CANWU', 1),
    'rpc_bqk_unlock_jianpu': ('EVENT_BQK_JIANPU_UNLOCKED', 3),
    'rpc_bqk_wujian': ('EVENT_BQK_WUJIAN', 3),
    'rpc_bqk_unlock_point': ('EVENT_BQK_POINT_UNLOCKED', 4),
    'rpc_bqk_open_pinjian': ('EVENT_BQK_OPEN_PINJIAN', 3),
}


async def _reply(session, name, code):
    if name in ARMORY:
        await session.reply('rpc_bqk_back', ARMORY[name][0], code, {})
    elif name in (FETCH, CHANGE):
        await z.school_reply(session, code)
    elif name == DECIPHER:
        await session.reply(DECIPHER, code, [])
    elif name in (SHENRU, SELECT):
        event = 'e_zongpai_skill_shenru' if name == SHENRU else 'e_zongpai_skill_shenru_select'
        await session.reply('zongpai_shenru_rpc_back', {'event': event, 'e_c': code})
    else:
        event = 'zongpai_join' if name == JOIN else name
        await session.reply('rpc_zongpai_client_back', {'event': event, 'e_c': code})


async def _change_locked(player, world, name, args):
    """The draft, debit, avatar selection row and task marker share a commit."""
    session = player.session
    now = int(time.time())
    result = {}
    extra = None
    scene = player.actor.body.spaceno
    if name == CHANGE:
        from hjyy.services import p9_guanshan
        if p9_guanshan.in_form(player.combat, time.time()):
            raise z.Refused(z.SCHOOL_FORBIDDEN, 'active_skill_form')

        def extra(db, entity, saved):
            p9_guanshan.commit_school(db, entity, saved)
            z.commit_appearance(db, entity, saved, result['appearance'])

    def apply(state):
        if name == CHANGE:
            tid, number, preview = z.change_school(
                state, world.tw, args, now, scene, switch_school=p9_guanshan.switch_school)
            result.update(removed=(tid, number), appearance=preview)
        elif name in (JOIN, FETCH):
            result['offer'] = z.offer(state, world.tw, z.ZONG if name == JOIN else z.CHANGE, now)
        elif name == DECIPHER:
            z.decipher(state, world.tw, *args)
        elif name == SWITCH:
            z.switch(state, world.tw, *args, now)
        elif name == UPGRADE:
            z.upgrade_step(state, world.tw, *args)
        elif name == SHENRU:
            z.shenru(state, world.tw, *args)
        elif name == SELECT:
            z.shenru(state, world.tw, args[0], select=args[1])
        else:
            raise z.Refused(z.INVALID, 'unknown_method')
        return name.encode('ascii')

    receipt = await world.change_locked(player, 'p9b.' + name + '.' + uuid4().hex,
                                        apply, extra_commit=extra)
    if result.get('offer'):
        await chapter.notify_locked(world, player, receipt, *result['offer'], chapter.INSERT)
        return
    if name == CHANGE:
        z.update_appearance(session, result['appearance'])
        await chapter.notify_locked(world, player, receipt, *result['removed'], chapter.DELETE)
        async with movement_delivery(session):
            await z.school_reply(session, z.OK)
        return
    async with movement_delivery(session):
        await world.flush_owner(player)
        await _reply(session, name, z.OK)
    await world.app.db.delivered(receipt)


async def request(session, name, args):
    world, entity = session.app.world, session.entity
    player = world.players.get(entity.guid)
    if player is None or player.session is not session or player.pending or session.state != 'IN_GAME':
        return
    props = player.actor.properties
    if name == CHANGE and type(args[0]) is int:
        # Both schools share the same C2S. 关山 owns its own lock and reply.
        second = world.tw.rows['second_school_base_config']
        if args[0] in second or props.snapshot_root('base', View.OWNER)['school'] in second:
            from hjyy.services import p9_guanshan
            return await p9_guanshan.change_school(session, args)
    async with player.lock:
        if (world.players.get(entity.guid) is not player or player.session is not session
                or session.entity is not entity or player.pending or session.state != 'IN_GAME'):
            return
        if name in ARMORY:
            data = {k: props.snapshot_root(k, View.OWNER) for k in ('base', 'bqk_data', 'homeworld')
                    if props.has_root(k)}
            code = z.armory_request(data, world.tw, name, args)
        elif player.combat.in_battle:
            code = z.SCHOOL_FORBIDDEN if name in (FETCH, CHANGE) else z.IN_BATTLE
        elif name == CHANGE and type(args[0]) is not int:
            code = z.INVALID
        else:
            try:
                await _change_locked(player, world, name, args)
            except z.Refused as exc:
                code = exc.code
            else:
                return
        async with movement_delivery(session):
            await _reply(session, name, code)


ROUTES = {
    name: Method(request, (count,), requires='catalog')
    for name, count in {
        JOIN: 0, FETCH: 0, CHANGE: 6, SWITCH: 1,
        DECIPHER: 1, UPGRADE: 2, SHENRU: 1, SELECT: 2,
        **{name: spec[1] for name, spec in ARMORY.items()},
    }.items()
}
