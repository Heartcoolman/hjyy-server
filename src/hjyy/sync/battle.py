"""Client-visible combat branches, declared by common_prop/buff_base and buff_item2."""
from .avatar import KEEP, PRIVATE, PUBLIC, SERVER
from .schema import Rule

DEAD_INFO = Rule(dict, PRIVATE | KEEP, children={
    'is_monster': Rule(int, PRIVATE | KEEP),
    'killer': Rule(int, PRIVATE | KEEP),
    'killer_name': Rule(str, PRIVATE),  # ephemeral, projected as killer
    # dead_page_new._init_ui:278 and state_die:30 consume a display name.
    # Player kills have no monsters_show key to reconstruct after relog.
    'player_name': Rule(str, SERVER | KEEP),
    'hostnum': Rule(int, PRIVATE | KEEP),
    'killer_id': Rule(bytes, PRIVATE | KEEP),
})

# BuffBase fields carry OWN_CLIENT even under public Buffs.oc_buffs.
# Export public state counters independently of personal effect metadata.
PUBLIC_COUNTERS = ('control', 'pt_attack', 'pt_skill', 'pt_hit', 'pt_normal_hit', 'pt_special_hit')
BUFFS = Rule(dict, PUBLIC, children={
    **{k: Rule(int, PUBLIC) for k in PUBLIC_COUNTERS},
    'oc_buffs': Rule(dict, PRIVATE, keys=(str,), item=Rule(dict, PRIVATE, children={
        k: Rule(int, PRIVATE) for k in ('No', 'level', 'duration', 'start_ts', 'charge_level')
    })),
})

COMBAT = Rule(dict, PUBLIC, children={
    'in_battle': Rule(bool, PUBLIC), 'in_manual_battle': Rule(bool, PUBLIC),
    'target_id': Rule(bytes, PUBLIC),
})
