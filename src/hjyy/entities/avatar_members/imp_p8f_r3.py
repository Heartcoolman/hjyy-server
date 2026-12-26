"""R3 new-attribute diamond unlock route. server-only draft.

TW 63.1.1.79 client contract:
- character_property_info.py:872 `_dmg_lock_click` reads
  `dragon_diamond_stuffs_data.is_send_email_new_prop`, takes
  `new_attr_unlock[1].item` (=3169117) and locally refuses a character below
  `new_attr_unlock[1].level` (=19); otherwise it calls
  `rpc_diamond_new_prop_unlock(3169117)` (arity 1, C2S).
- imp_shenbing.py:12 `shenbing_do_event(data)` passes
  `event == 'new_attr_send_mail'` to artifact_forge_service.new_attr_send_mail:
  106. A non-zero `errcode` shows the common error tip; `errcode == 0`
  dispatches E_DRAGON_DIAMOND_SEND_MAIL_BACK, which hides `_pnl_dmg_lock` and
  plays the unlock animation (character_property_info.py:914).
- new_attr_unlock[1] = {no: 1, item: 3169117, email: 128, level: 19};
  sys_emails[128] carries title/content, sender_npc 14688 and reward_list
  ((3169117, 1), (303279, 1), (303289, 1)).
- errcode.py: ERR_LACK_LEVEL=112006, ERR_STUFF_ID=105096, ERR_SYS_D=800004.

SERVER_DRAFT_POLICY: an already-unlocked character (flag == 1) gets the same
success event without a second mail or write; a condition failure writes
nothing and answers the client error code. Mail goes through the shared
mail.mail_service outside player.lock (send_mail may lock the player itself)
with an idempotency key per character and table row. Shared serialize_email
does not yet emit info.sysid required by the client's _dragon_diamond_unlock
mail lookup; that shared mail gap is reported to the Merger.
"""
from collections.abc import Mapping
from uuid import uuid4

from hjyy.services import mail
from hjyy.services.movement import movement_delivery
from hjyy.sync import p8_r3
from hjyy.sync.schema import View
from .registry import Method

NAME = 'rpc_diamond_new_prop_unlock'
ROOT = p8_r3.ROOT
EVENT_RPC = 'shenbing_do_event'
EVENT = 'new_attr_send_mail'
ERR_OK = 0
ERR_LACK_LEVEL = 112006
ERR_STUFF_ID = 105096
ERR_SYS = 800004


def _gap(session, reason):
    session.app.gaps.record('diamond_new_prop', NAME, reason, session=session)


def _unlock_row(tw, item):
    rows = tw.rows.get('new_attr_unlock', {})
    for row in rows.values():
        if isinstance(row, Mapping) and row.get('item') == item:
            return row
    return None


def _email_row(tw, row):
    number = row.get('email')
    if type(number) is not int or number <= 0:
        return None
    template = tw.rows.get('sys_emails', {}).get(number)
    if not isinstance(template, Mapping):
        return None
    if not all(type(template.get(name)) is str for name in ('title', 'content')):
        return None
    if type(template.get('sender_npc')) is not int:
        return None
    return template


async def unlock(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    unlock_row = email_row = None
    session_ready = False
    async with player.lock:
        if (session.state != 'IN_GAME' or world.players.get(guid) is not player
                or player.pending):
            return
        session_ready = True
        props = player.actor.properties
        item = args[0] if len(args) == 1 else None
        err = ERR_OK
        if len(args) != 1 or type(item) is not int:
            err = ERR_STUFF_ID
            _gap(session, 'invalid_request')
        elif ROOT not in props.schema.children:
            err = ERR_SYS
            _gap(session, 'schema_not_integrated')
        elif not props.has_root(ROOT):
            err = ERR_SYS
            _gap(session, 'missing_root')
        else:
            unlock_row = _unlock_row(world.tw, item)
            if unlock_row is None:
                err = ERR_STUFF_ID
                _gap(session, 'unknown_item')
            else:
                email_row = _email_row(world.tw, unlock_row)
                if email_row is None:
                    err = ERR_SYS
                    _gap(session, 'missing_email_template')
                else:
                    level = (props.snapshot_root('base', View.OWNER).get('level', 0)
                             if props.has_root('base') else 0)
                    if level < unlock_row.get('level', 0):
                        err = ERR_LACK_LEVEL
                        _gap(session, 'level')
        receipt = None
        already = False
        if err == ERR_OK:
            already = bool(props.snapshot_root(ROOT, View.OWNER).get(
                'is_send_email_new_prop', 0))
            if not already:
                def save(state):
                    state[ROOT]['is_send_email_new_prop'] = 1
                    return b'diamond_new_prop_unlock'

                receipt = await world.change_locked(player, uuid4().hex, save)
                async with movement_delivery(session):
                    await world.flush_owner(player)
                await world.app.db.delivered(receipt)
    if not session_ready:
        return
    if err == ERR_OK and receipt is not None:
        # send_mail can acquire player.lock for the online push: call it after release.
        try:
            template = email_row
            await mail.mail_service.send_mail(
                world.app, session.char.id, etype=mail.SYS_EMAIL,
                title=template['title'], content=template['content'],
                sender_npc=template['sender_npc'],
                template_no=int(unlock_row['email']),
                reward={'stuffs': list(template.get('reward_list') or ())},
                source='diamond_new_prop_unlock',
                idempotency_key='diamond_new_prop_unlock:{}:{}'.format(
                    int(unlock_row.get('no', unlock_row['item'])), session.char.id.hex()))
        except Exception as exc:
            session.app.gaps.error(exc, session)
            _gap(session, 'mail_failed')
            err = ERR_SYS
    async with movement_delivery(session):
        await session.reply(EVENT_RPC, {'event': EVENT, 'errcode': err})
    session.log('protocol', event='diamond_new_prop_unlock',
                item=item if type(item) is int else '?', err=err,
                changed=bool(receipt), already=already)


ROUTES = {
    NAME: Method(unlock, (1,), 'catalog'),
}
