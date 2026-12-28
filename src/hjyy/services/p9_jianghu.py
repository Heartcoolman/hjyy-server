"""TW 63.1.1.79 local Jianghu transactions. server-only draft.

Client evidence in p9_jianghu_favor, p9_jianghu_world and p9_jianghu_adventure.
The client sends target IDs, not positions, ownership, deltas or quest grants.
SERVER_DRAFT_POLICY: require a visible current actor and a server position;
no client may substitute an NPC template for another player's world entity.
Rule providers use TwData only. A missing table is a refusal, never a default
row or a reason to consult the archive at runtime.
"""
from copy import deepcopy
from dataclasses import dataclass, field
from enum import StrEnum
import math
from random import SystemRandom
import time
from uuid import uuid4

from hjyy.sync.live import FieldError
from hjyy.sync.p9_jianghu import ROOTS
from hjyy.sync.schema import View
from . import chapter, mail, piaomiaolu
from .chapter_rules import NPC_RADIUS
from .movement import movement_delivery
from .tables import TableError, positive, position
from .task_items import NORMAL_BAG

INVALID = 3  # common/errcode.py ERR_INVALID_PARA
GIFTS = ('rpc_npc_give_stuff', 'rpc_npc_give_stuff_to_No')
PREFERENCE = 'rpc_npc_give_prefer_stuff'
QUERIES = ('npc_find_all_collections', 'npc_collections_find')


class TriggerFailure(StrEnum):
    """Local diagnosis only. imp_world_common:23 has no such response field."""
    NO_MATCH = 'no_match'
    CONDITION = 'condition_unmet'
    EXPIRED = 'expired'
    RANGE = 'out_of_range'
    NO_EFFECT = 'no_effect'
    UNSUPPORTED = 'unsupported_effect'


class Rejected(ValueError):
    def __init__(self, reason, code=INVALID, *, feedback=(), outcome=None):
        super().__init__(reason)
        self.reason, self.code = reason, code
        self.feedback = tuple(feedback)
        self.outcome = outcome


def require(tw, names):
    for name in names:
        if not tw.rows.get(name):
            raise Rejected('unlocked_table_' + name)


@dataclass(frozen=True)
class Observed:
    scene: int
    xyz: tuple
    now: int
    character: bytes
    actors: dict = field(default_factory=dict)
    dialog_id: bytes | None = None
    expression: int | None = None
    buffs: frozenset = frozenset()

    def target(self, wire, radius=NPC_RADIUS):
        if type(wire) is not bytes or not wire or wire not in self.actors:
            raise Rejected('unavailable_npc')
        no, point = self.actors[wire]
        if not position(point) or not position(self.xyz) or math.dist(self.xyz, point) > radius:
            raise Rejected('distant_npc', outcome=TriggerFailure.RANGE)
        return no

    def nearby(self, radius=NPC_RADIUS):
        return {wire: no for wire, (no, point) in self.actors.items()
                if position(point) and position(self.xyz) and math.dist(self.xyz, point) <= radius}


@dataclass
class Plan:
    data: dict
    messages: list = field(default_factory=list)
    letters: list = field(default_factory=list)
    drops: dict = field(default_factory=dict)
    buffs: list = field(default_factory=list)
    outcome: TriggerFailure = TriggerFailure.NO_MATCH


def transition(data, tw, seen, name, args, *, rng=None):
    """Return only a fully evaluated plan. No caller state is mutated."""
    from . import p9_jianghu_favor as favor, p9_jianghu_world as events
    result = Plan(deepcopy(data))
    if name in QUERIES:
        result.messages.append(favor.query(data, name, args))
        return result
    level = data['base']['level']
    if (not positive(level) or level > 129 or data['base'].get('rebirth_level')
            or not position(seen.xyz) or not positive(seen.scene)
            or data.get('attr', {}).get('HP', 1) <= 0):
        raise Rejected('jianghu_ineligible')
    rng = rng or SystemRandom()
    if name in GIFTS:
        wire, no, item = favor.gift(result, tw, seen, name, *args)
        # Gift and optional common-world effects share one draft and one commit.
        if all(k in tw.rows for k in events.TABLES):
            events.trigger(result, tw, seen, 'npc_gift', (wire, no, item), rng)
    elif name == PREFERENCE:
        favor.preference(result, tw, seen, rng, *args)
    elif name == favor.SEND:
        favor.correspond(result, tw, seen, rng, *args)
    elif name == favor.SAVE:
        favor.save_outgoing(result, tw, seen, *args)
    elif name == favor.DELETE:
        favor.delete_outgoing(result, *args)
    elif name == 'rpc_npc_collect':
        favor.collect(result.data, tw, seen, *args)
    elif name == 'rpc_npc_open_collect_ui':
        favor.opened(result.data, tw, seen)
    elif name.startswith('rpc_bigjianghu_'):
        events.request(result, tw, seen, name, args, rng)
    else:
        raise Rejected('unknown_jianghu_request')
    return result


def _context(world, player, name, args):
    session, body = player.session, player.actor.body
    now = time.time()
    expression = None
    if name == 'rpc_bigjianghu_play_expression':
        from . import p10_scene, p10_scene_actions
        action = p10_scene.local(world, player).emotion
        if action and time.monotonic() < action[2] and p10_scene_actions._allowed(world, player, action[0]):
            expression = action[0]
    actors, dialog = {}, None
    speaker = getattr(player.view, 'dialog_npc', None)
    if name == 'rpc_bigjianghu_button_click':
        view = player.view
        closed = getattr(view, 'closed_button_dialog', None)
        view.closed_button_dialog = None
        if speaker is not None and getattr(view, 'button_used', False):
            speaker = None
        elif speaker is None and closed and closed[1] == view.epoch and time.monotonic() < closed[2]:
            speaker = closed[0]
        view.button_used = True
    if name in GIFTS or name in (PREFERENCE, 'rpc_npc_collect', 'rpc_bigjianghu_enter_range',
                                 'rpc_bigjianghu_chat_with_npc', 'rpc_bigjianghu_enter_region_in_space',
                                 'rpc_bigjianghu_leave_region_in_space', 'rpc_bigjianghu_enter_space',
                                 'rpc_bigjianghu_play_expression', 'rpc_bigjianghu_button_click'):
        current = world.candidates(body.spaceno, simulator=session.is_simulator, viewer=player)
        for member in player.view.members.values():
            actor = member.actor
            if (actor.entity.kind not in ('Npc', 'BattleNpc') or current.get(actor.guid) is not actor
                    or not positive(actor.template) or not position(actor.body.position)):
                continue
            wire = actor.entity.wire_id
            actors[wire] = actor.template, actor.body.position
            if actor is speaker:
                dialog = wire
        if name == 'rpc_bigjianghu_enter_range':
            from .p9_jianghu_world import local_range
            wire, radius = args
            if (type(wire) is bytes and wire and wire not in actors and wire != session.entity.wire_id
                    and not any(m.actor.entity.wire_id == wire for m in player.view.members.values())):
                row = local_range(world.tw, body.spaceno, body.position, radius)
                if row:
                    actors[wire] = row['npc_no'], row['position']
    from .battle_effects import active
    buffs = active(getattr(player.combat, 'effects', {}), now, body.spaceno,
                   battle=getattr(player.combat, 'in_battle', False))
    return Observed(body.spaceno, body.position, int(now), session.char.id, actors, dialog,
                    expression, frozenset(buffs))


async def request_locked(world, player, name, args):
    session = player.session
    if name not in QUERIES and (player.combat.dead or player.air.active):
        raise Rejected('jianghu_unavailable')
    props = player.actor.properties
    data = props.snapshot(View.STORE)
    if name in QUERIES:
        from .b3_jianghu_story import gallery_query
        async with movement_delivery(session):
            await session.reply(*gallery_query(data, name, args, world.tw))
        return
    data['base']['school'] = props.snapshot_root('base', View.OWNER)['school']
    for key in ('attr', 'mount', 'weather'):
        if props.has_root(key):
            data[key] = props.snapshot_root(key, View.OWNER)
    seen = _context(world, player, name, args)
    try:
        plan = transition(data, world.tw, seen, name, args)
    except Rejected as exc:
        # A passive scene/range notification can be valid before a quest
        # prerequisite is met or after an activity ends. Never commit it.
        if exc.reason in ('no_eligible_world_process', 'distant_npc'):
            from .p9_jianghu_world import CLIENT
            config = world.tw.rows.get(CLIENT, {})
            details = None
            if name == 'rpc_bigjianghu_enter_space' and seen.scene in config.get('scene_in', ()):
                details = {}
            elif name == 'rpc_bigjianghu_enter_range' and args[0] in seen.actors:
                npc, point = seen.actors[args[0]]
                if args[1] in config.get('npc_range', {}).get(str(npc), ()):
                    details = dict(template=npc, radius=args[1], distance=round(math.dist(seen.xyz, point), 3))
            if details is not None:
                session.log('protocol', event='world_trigger_skipped', rpc_name=name,
                            scene=seen.scene, reason=exc.reason, outcome=exc.outcome, **details)
                if exc.reason == 'no_eligible_world_process':
                    return
        elif exc.outcome:
            session.log('protocol', event='world_trigger_skipped', rpc_name=name,
                        scene=seen.scene, reason=exc.reason, outcome=exc.outcome)
        raise
    changes = {key: plan.data[key] for key in (*ROOTS, NORMAL_BAG, 'achievement')
               if key in plan.data and plan.data[key] != data.get(key)}
    added = [(tid, task) for tid, task in chapter.instances(plan.data.get(chapter.TASKS, {}))
             if tid not in data.get(chapter.TASKS, {})]

    operation = uuid4().hex
    overflow = None
    if plan.drops:
        from .p10_inventory import Overflow
        overflow = Overflow(world, seen.character, operation, seen.now)

    def save(state):
        if name == 'rpc_bigjianghu_button_click':
            # Only the confirmed token_deduct delta belongs to this draft.
            # Do not overwrite a live wallet with a snapshot of base.
            cost = data['base'].get('gold', 0) - plan.data['base'].get('gold', 0)
            if cost:
                if cost < 0 or state['base'].get('gold', 0) < cost:
                    raise Rejected('world_button_gold')
                state['base']['gold'] -= cost
        state.update(changes)
        if overflow:
            overflow.apply(state, {'stuffs': plan.drops})
        for tid, task in added:
            state[chapter.TASKS][tid] = task
            if plan.data[chapter.TASKS].get(chapter.CURRENT) == tid:
                state[chapter.TASKS][chapter.CURRENT] = tid
        return name.encode('ascii')

    def post(db, entity, saved):
        if overflow:
            overflow.commit(db, entity, saved)
        for fields in plan.letters:
            piaomiaolu.post_mail(db, fields)

    receipt = None
    if changes or added or overflow or plan.buffs:
        extra = post if plan.letters or overflow else None
        if plan.buffs:
            from . import battle_effects
            effects = player.combat.effects.copy()
            for no in plan.buffs:
                battle_effects.apply(effects, world.tw, no, time.time(), seen.scene,
                                     battle=player.combat.in_battle)
                if no not in effects:
                    raise Rejected('world_buff_unavailable')
            receipt = await player.combat.commit(world, player, effects=effects, edit=save,
                                                 operation=operation, extra_commit=extra)
        else:
            receipt = await world.change_locked(player, operation, save, extra_commit=extra)
        if overflow:
            plan.messages.extend(overflow.messages())
    for tid, task in added:
        await chapter.notify_locked(world, player, receipt, tid, task['No'], chapter.INSERT)
    async with movement_delivery(session):
        if receipt and not added:
            await world.flush_owner(player)
        for fields in plan.letters:
            await piaomiaolu.announce_mail(world, session, fields)
        for message in plan.messages:
            await session.reply(*message)
    if receipt and not added:
        await world.app.db.delivered(receipt)


async def failure(session, name, exc):
    reason = getattr(exc, 'reason', 'invalid_jianghu_record')
    if isinstance(exc, TableError):
        reason = f'{exc.table}_{reason}'
    session.app.gaps.record('jianghu', name, reason, session=session)
    if name == 'rpc_bigjianghu_button_click':
        if reason == 'world_button_gold':
            text = '銅錢不足，未扣款。'
        elif reason == 'hidden_world_button':
            text = '此選項已使用。'
        elif getattr(exc, 'outcome', None) == TriggerFailure.RANGE:
            text = '請靠近對方再交談。'
        elif getattr(exc, 'outcome', None) == TriggerFailure.CONDITION:
            text = '尚未滿足條件或選項冷卻中。'
        elif getattr(exc, 'outcome', None) == TriggerFailure.EXPIRED:
            text = '此活動已結束。'
        elif getattr(exc, 'outcome', None) or isinstance(exc, (TableError, FieldError)):
            text = '本機尚未支援此選項的效果，未扣款。'
        else:
            text = '此選項不可用，請重新與附近的人物對話。'
        await session.reply('rpc_notice_pop', 152216, [text])
    if name in GIFTS:
        await session.reply(name, getattr(exc, 'code', INVALID), {})
    if name in ('rpc_add_npc_favor_mail', 'rpc_del_npc_favor_mail'):
        await session.reply(name + '_back', getattr(exc, 'code', INVALID))
    if name == PREFERENCE:
        for message in getattr(exc, 'feedback', ()):
            await session.reply(*message)


REFUSALS = (Rejected, FieldError, TableError, mail.MailError)
