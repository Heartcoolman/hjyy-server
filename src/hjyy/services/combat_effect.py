"""Non-skill combat popups from TW SyncCombatEffect."""
from .tw_contracts import sync_event


def combat_effect(actor, kind, amount, *, source=None):
    # sync_combat_effect.py: non-skill HP/MP changes use the direct 3-tuple.
    if amount > 0:
        code = {'hp': 1041, 'mp': 1042, 'item_hp': 3041}[kind]
        actor.sync(sync_event('CombatEffect'), [code, amount, (source or actor).entity.wire_id],
                   observers=kind != 'mp')
