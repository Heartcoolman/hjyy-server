"""TW BattleNpcService:25–35. Never trust a client-supplied number by itself."""
import math
import time

from hjyy.protocol.entity_id import validate_client_id
from hjyy.services import adventure, chapter, chapter_rules, coach, island_story as island, p9_jianghu_adventure
from hjyy.services import p9_jianghu_world as events
from hjyy.services.chapter_rules import NPC_RADIUS
from hjyy.services.tables import positive
from hjyy.sync.schema import View
from .registry import Method


def _local_notice(world, player, number, name):
    """LocalNpcManager:784 owns the client ID. This path may only log the notice."""
    body, props = player.actor.body, player.actor.properties
    steps = island.LOCAL_DIALOGS.get(number, ())
    if (not steps or body.spaceno != island.SCENE or body.school != island.SCHOOL
            or not world.app.config.auto_chapter or player.air.active or player.combat.dead):
        return False
    tasks = props.snapshot_root(chapter.TASKS, View.OWNER)
    done = props.snapshot_root(chapter.FINISHED, View.OWNER)
    active = next((t.get('No') for _, t in chapter.instances(tasks)
                   if t.get('state') == chapter.DOING and t.get('No') in steps), None)
    # The closing cue can follow finish_task, after the next step is already active.
    closing = next((n for n in steps if name == 'chat_with_npc_end' and done.get(n)
                    and (n == island.END or not done.get(n + 1))), None)
    current = active if active is not None else closing
    if current is None:
        return False
    row = island.stage(world.tw, current)
    return chapter_rules.in_range(world.tw, row, chapter_rules.DIALOG, body.spaceno, body.position)


def _coach_notice(world, player, row, name):
    """LocalNpcManager:525,583,784 creates coaches with client IDs.

    A matched pair is only a UI notification. It cannot select a combat
    target, complete a task, start a journey or set a server NPC dialogue.
    """
    view, body = player.view, player.actor.body
    npc_id = row['npc_id']
    if (view.dialog_npc is not None or player.air.active or player.combat.dead
            or npc_id == player.actor.entity.wire_id
            or any(member.actor.entity.wire_id == npc_id for member in view.members.values())):
        return False
    try:
        validate_client_id(npc_id)  # entity_manager.py:1086 uses G.id_manager.genid()
    except ValueError:
        return False
    for point in coach.coaches(world.tw, body.spaceno):
        if (point['Trans_NPC_no'] != row['npc_no']
                or math.dist(body.position, point['position']) > NPC_RADIUS):
            continue
        key = (body.spaceno, point['Trans_NPC_id'], npc_id)
        if name == 'chat_with_npc_begin':
            view.coach_dialog = key
        elif view.coach_dialog == key:
            view.coach_dialog = None
        else:
            return False
        return True
    return False


async def dialog(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if session.state != 'IN_GAME' or world.players.get(guid) is not player or player.pending:
            return
        row, = args
        view = player.view
        if name == 'chat_with_npc_begin':
            view.closed_button_dialog = None
        if (type(row) is not dict or set(row) != {'npc_id', 'npc_no'}
                or type(row['npc_id']) is not bytes or not row['npc_id'] or not positive(row['npc_no'])):
            session.app.gaps.record('npc_dialog', name, 'invalid_shape', session=session)
            return
        body = player.actor.body
        current = world.candidates(body.spaceno, simulator=session.is_simulator, viewer=player)
        actor = next((member.actor for member in view.members.values()
                      if member.actor.entity.kind in ('Npc', 'BattleNpc')
                      and member.actor.entity.wire_id == row['npc_id']), None)
        if actor is None and await p9_jianghu_adventure.local_chat_locked(world, player, name, row):
            return
        if actor is None and (_local_notice(world, player, row['npc_no'], name)
                              or _coach_notice(world, player, row, name)):
            session.log('protocol', event='local_npc_notice', action=name, template=row['npc_no'],
                        scene=body.spaceno)
            return
        if (actor is None or current.get(actor.guid) is not actor or row['npc_no'] != actor.template
                or actor.instance_wide and world.tw.get('npcs', actor.template).get('forbid_to_click')
                or math.dist(body.position, actor.body.position) > NPC_RADIUS):
            session.app.gaps.record('npc_dialog', name, 'unavailable_target', session=session)
            session.log('protocol', event='npc_dialog_rejected', action=name, scene=body.spaceno,
                        visible=actor is not None,
                        template=row['npc_no'] if row['npc_no'] in world.tw.rows['npcs'] else None)
            return
        if name == 'chat_with_npc_begin':
            if player.combat.dead or player.air.active or view.dialog_npc is actor:
                return
            view.dialog_npc = actor
            view.button_used = False
        elif view.dialog_npc is actor:
            view.dialog_npc = None
            # Phone P22291–22298 closes the chat before sending the choice.
            # Keep one reference for at most the table's button cooldown.
            if (not getattr(view, 'button_used', False) and not player.combat.dead
                    and not player.air.active and world.tw.rows.get(events.BASIC)
                    and events.dialog_buttons(world.tw, actor.template)):
                ttl = world.tw.get(events.BASIC, 1)['button_cd']
                view.closed_button_dialog = (actor, view.epoch, time.monotonic() + ttl)
            if actor is world.adventure_npc:
                await adventure.chat_ended_locked(world, player)
            else:
                await p9_jianghu_adventure.chat_locked(world, player, actor)
        else:
            return
        session.log('protocol', event='npc_dialog', action=name, template=actor.template, scene=body.spaceno)


ROUTES = {name: Method(dialog, (1,), 'catalog') for name in ('chat_with_npc_begin', 'chat_with_npc_end')}
