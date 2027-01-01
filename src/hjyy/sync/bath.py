"""TW 63.1.1.79 avatar/bath.py:16–23 inherits other_avatar/bath.py:15–18."""
from dataclasses import replace

from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Rule

PERMISSIONS_GROUPS = {'bath': ('avatar/bath.BathProp',)}
ROOTS = {
    'bath': Rule(dict, PUBLIC | KEEP, children={
        'is_bathing': Rule(int, PUBLIC),
        'current_perfume': Rule(int, PUBLIC | KEEP),
        'bath_begin_time': Rule(int, PRIVATE),
        'prev_buff': Rule(int, KEEP),
        **{key: Rule(int, PRIVATE | KEEP) for key in (
            'next_bath_time', 'perfume_expire_ts', 'equipped_perfume', 'coke_expire_ts')},
    })
}


def extend(schema):
    return replace(schema, children={**schema.children, **ROOTS})


def restore(data):
    # Transient state belongs to this incarnation only.
    if 'bath' in data:
        data['bath'].update(is_bathing=0, bath_begin_time=0)
