"""63.1.1.79. See M3_WAVE_B1_SPEC and the bytecode locations below."""
from hashlib import sha256
import time
from uuid import uuid4

from generated import common_pb2 as pb
from hjyy.protocol.prop_codec import decode, encode, encode_args
from hjyy.services import b1_skills_wuxue as svc, day_play, secret_book, trade
from hjyy.services.tables import TableError
from hjyy.sync.live import FieldError
from .registry import Method

_CHARGE = ('xuli_skill_first_use', 'xuli_skill_interrupt')
# imp_skill_panel:14 -> skill_service:134 -> skill_upgrade_handler:80,94,159.
# Unlike the payment events the last method has the rpc_skill_ prefix.
_SKILLS = {'rpc_skill_intensify': 'skill_intensify',
           'rpc_skill_intensify_by_gold': 'intensify_by_gold',
           'rpc_skill_intensify_by_stuff': 'intensify_by_stuff'}


def _reply(name, code, data):
    if name in _SKILLS:
        return 'rpc_skill_manager', _SKILLS[name], code, data
    if name in ('acupoint_unlock', 'acupoint_upgrade'):
        # imp_acupoint:10 & acupoint_service:61–75 call rpc_%s.
        return 'rpc_acupoint', name.removeprefix('acupoint_'), code, data
    if name == 'rpc_anqi_equip':
        return 'anqi_equip', code, data  # imp_anqi:10–18
    if name == svc.TEACH:
        return 'rpc_slot_skill_get_rewards', code, data  # imp_lost_skill:23–29
    if name == svc.BOX:
        return 'rpc_secret_book_bao_xia', 102, code, data  # imp_secret_book:23
    if name in svc.BOOK_ACTIONS:
        action = svc.BOOK_ACTIONS[name]
        return 'rpc_secret_book_operation_back', action, secret_book.callback_code(action, code), data
    return 'memory_do_event', dict(event=svc.MEMORY_EVENTS[name], errcode=code, data=data)


def _operation(session):
    # SERVER_DRAFT_POLICY: only an exact retry of one transport frame may
    # reuse its persisted result. Consecutive long-press frames are distinct.
    frame = getattr(session, 'frame_number', 0)
    if frame and getattr(session, 'session_id', None):
        return f'b1skill.{session.session_id}.{frame}'
    return 'b1skill.' + uuid4().hex


async def handle(session, name, args):
    async with trade.actor(session) as player:
        if player is None:
            return
        world, now = session.app.world, time.time()
        tw = world.tw
        try:
            if name in _CHARGE:
                svc.xuli(player, tw, name, args[0], now)
                return
            lesson = None
            if name in (svc.TEACH, svc.FAIL):
                lesson = svc.lesson_ready(player, name, args)
                if name == svc.FAIL:
                    return

            fingerprint = sha256(encode_args([name, *args]).SerializeToString()).digest()

            def change(state):
                try:
                    result = svc.apply(state, tw, name, args, int(now), lesson=lesson)
                except FieldError:
                    raise svc.Refused(day_play.BAG_FULL) from None
                except (TableError, day_play.Unsupported):
                    raise svc.Refused(svc.quotes.INVALID) from None
                return fingerprint + encode(result).SerializeToString()

            receipt = await world.change_locked(player, _operation(session), change)
            svc.require(receipt.result.startswith(fingerprint), svc.quotes.INVALID)
            data = decode(pb.PropItem.FromString(receipt.result[len(fingerprint):]))
            if lesson is not None and data.get('level') == lesson:
                player.b1_skill_runtime.pop('lesson', None)
        except svc.Refused as exc:
            if name in _CHARGE or name == svc.FAIL:
                # Neither notification has a declared acknowledgement.
                return
            await trade.deliver(session, player, [], [_reply(name, exc.code, {})])
        else:
            await trade.deliver(session, player, [receipt], [_reply(name, 0, data)])


async def confirm_snapshot(session, entity_id, revision):
    for receipt in await session.app.db.pending(entity_id):
        if receipt.operation.startswith('b1skill.') and receipt.revision <= revision:
            await session.app.db.delivered(receipt)


ROUTES = {
    name: Method(handle, (count,), 'catalog') for name, count in {
        'rpc_skill_intensify': 2, 'rpc_skill_intensify_by_gold': 3,
        'rpc_skill_intensify_by_stuff': 3, 'rpc_anqi_equip': 3,
        'acupoint_unlock': 1, 'acupoint_upgrade': 1, **dict.fromkeys(_CHARGE, 1),
        'rpc_memory_wuxue_inlay': 1, 'rpc_memory_wuxue_upgrade': 1,
        'rpc_memory_wuxue_shengduan': 2, svc.TEACH: 0, svc.FAIL: 2, svc.BOX: 5,
        **{name: 2 if action in (9, 10, 11) else 1 for name, action in svc.BOOK_ACTIONS.items()},
    }.items()
}
