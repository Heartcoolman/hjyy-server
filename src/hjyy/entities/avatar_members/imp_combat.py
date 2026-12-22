"""Owner-only casts. imp_combat.py:21-29 -> SkillService:620,661,674."""
import time

from hjyy.services.tables import TableError
from .registry import Method


async def combat(session, name, args):
    world, guid = session.app.world, session.entity.guid
    player = world.players.get(guid)
    if player is None or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        now = time.time()
        state, data = player.combat, args[0]
        if name == 'combat_skill_start_cd':
            reason = state.start_cd(data, now)
        else:
            previous = state.effects.copy()
            try:
                reason = state.begin(world, player, data, now)
            except TableError:
                reason = 'unavailable_skill'
            if reason == 'cooldown':
                await session.reply('rpc_combat_skill_begin_report_in_cd', dict(skill_id=data[8], ts=now))
            elif reason:
                await session.reply('rpc_combat_skill_begin_error', {})
            else:
                if data[7]:
                    await session.reply('rpc_combat_skill_begin_succ', dict(skill_tid=state.last_tid))
                if previous != state.effects:
                    await state.send_effects(player)
                session.log('protocol', event='skill_begin', skill=data[8], effects=sorted(state.effects))
        if reason:
            session.app.gaps.record('combat', name, reason, session=session)


ROUTES = {
    'combat_skill_begin': Method(combat, (1,), 'catalog'),
    'combat_skill_start_cd': Method(combat, (0,), 'catalog', ('skill_id',)),
}
