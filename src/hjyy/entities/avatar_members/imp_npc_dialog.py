"""TW BattleNpcService:25–35. Never trust a client-supplied number by itself."""
import math

from hjyy.services import adventure
from hjyy.services.chapter_rules import NPC_RADIUS
from hjyy.services.tables import positive
from .registry import Method


async def dialog(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if session.state != 'IN_GAME' or world.players.get(guid) is not player or player.pending:
            return
        row, = args
        if (type(row) is not dict or set(row) != {'npc_id', 'npc_no'}
                or type(row['npc_id']) is not bytes or not row['npc_id'] or not positive(row['npc_no'])):
            session.app.gaps.record('npc_dialog', name, 'invalid_shape', session=session)
            return
        view, body = player.view, player.actor.body
        current = world.candidates(body.spaceno, simulator=session.is_simulator)
        actor = next((member.actor for member in view.members.values()
                      if member.actor.entity.kind in ('Npc', 'BattleNpc')
                      and member.actor.entity.wire_id == row['npc_id']), None)
        if (actor is None or current.get(actor.guid) is not actor or row['npc_no'] != actor.template
                or math.dist(body.position, actor.body.position) > NPC_RADIUS):
            session.app.gaps.record('npc_dialog', name, 'unavailable_target', session=session)
            return
        if name == 'chat_with_npc_begin':
            if player.combat.dead or player.air.active or view.dialog_npc is actor:
                return
            view.dialog_npc = actor
        elif view.dialog_npc is actor:
            view.dialog_npc = None
            if actor is world.adventure_npc:
                await adventure.chat_ended_locked(world, player)
        else:
            return
        session.log('protocol', event='npc_dialog', action=name, template=actor.template, scene=body.spaceno)


ROUTES = {name: Method(dialog, (1,), 'catalog') for name in ('chat_with_npc_begin', 'chat_with_npc_end')}
