"""Owner property root for 江湖缥缈录 (TW 63.1.1.79).

Android verified: list and first task pointer (docs/wave_android.md).
Other paths remain server-only draft.

``hexm/common/property_define/avatar/piaomiaolu.py`` PiaomiaoluProp: the root and
all eleven fields are OWN_CLIENT|PERSISTENT (mask 10) with these defaults. The
client reads only membership and length of the two ``ins_finish_*`` maps
(``piaomiaolu_main`` _init_ins_info / refresh_right_info), keyed by
``boss * 100 + stage``. Their value type is not fixed by the client, so this
server stores the finish time there and no field outside the client class.
"""
from .avatar import KEEP, PRIVATE
from .schema import Rule

_OWN = PRIVATE | KEEP
ROOT = 'piaomiaolu'
_FINISHED = Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN))
ROOTS = {
    ROOT: Rule(dict, _OWN, children={
        'ins_finish_before': _FINISHED,
        'ins_finish_today': _FINISHED,
        **{name: Rule(int, _OWN) for name in
           ('get_ins_time', 'fragment', 'boss_idx', 'chip', 'task_ins', 'max_ins_avail')},
        'task_ins_id': Rule(str, _OWN),
        'task_boss_id': Rule(str, _OWN),
        'all_boss_finished': Rule(bool, _OWN),
    }),
}


def defaults():
    return {'ins_finish_before': {}, 'ins_finish_today': {}, 'get_ins_time': 0,
            'fragment': 0, 'boss_idx': 1, 'chip': 0, 'task_ins': 0, 'task_ins_id': '',
            'task_boss_id': '', 'max_ins_avail': 100, 'all_boss_finished': False}


def initialize(data, tw):
    """Add missing client defaults in place. Never rewrites stored progress."""
    root = data.setdefault(ROOT, {})
    for name, value in defaults().items():
        root.setdefault(name, value)
