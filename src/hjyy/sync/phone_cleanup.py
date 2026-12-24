"""Reviewed TW fields used by the phone's cleanup requests. See docs/phone_hit_cleanup.md."""
from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Flag, Rule


def _details(*fields):
    return Rule(dict, PRIVATE, keys=(str, bytes), item=Rule(dict, PRIVATE, children={
        name: Rule(int, PRIVATE) for name in fields
    }))


ROOTS = {
    'anqi_data': Rule(dict, PRIVATE | KEEP | Flag.SOUL_NEED, children={
        'life_equip_no': Rule(int, PUBLIC | KEEP),
        'life_equip_open_umbrella': Rule(int, PUBLIC | KEEP),
    }),
    'interactcom': Rule(dict, PRIVATE | KEEP | Flag.HOMEWORLD_NEED, children={
        'chair_info': Rule(dict, PUBLIC | Flag.SOUL_NEED, keys=(str, bytes), item=Rule(str, PUBLIC)),
    }),
    'damage_stat_data': Rule(dict, PRIVATE | Flag.SOUL_NEED, children={
        'initiate_skill_data': _details('skill_id', 'type', 'is_buff'),
        'bear_data': _details('No', 'type', 'fromer_type'),
        'xps': Rule(dict, PRIVATE, children={
            name: Rule(int, PRIVATE) for name in (
                'ts_start', 'sum_last_time', 'sum_damage', 'sum_heal', 'sum_taken_damage',
                'sum_taken_heal', 'ts_start_ac', 'sum_last_time_ac')
        }),
    }),
}
