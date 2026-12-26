"""TW 63.1.1.79 Guanshan properties. server-only draft.

hexm/common/property_define/avatar/{__init__:1665,second_school:12-14}
declares the private persistent SecondSchool map and its finished task list.
skill_fuzhiye_common:60,82 looks up the integer school ID, then 'level'.
avatar/player_base:85,88,185,187 gives the four PlayerBase visibility masks.
other_avatar/player_base:25 also projects school and body_type to peers.
SERVER_DRAFT_POLICY: remember the creation school privately for chapter
validation and any lost rounding precision for a reversible gear transfer.
These fields never appear in client snapshots.
"""

from .avatar import KEEP, PRIVATE, PUBLIC, SERVER
from .schema import Flag, Rule

ROOT = 'second_school_enhance'
FINISHED = 'finished_second_school_tasks'
_OWN = PRIVATE | KEEP
_HIDDEN = SERVER | KEEP
_EXTRA = Flag.SOUL_NEED | Flag.HOMEWORLD_NEED
ROLLS = 'equipment_rolls'

BASE_CHILDREN = {
    'school': Rule(int, PUBLIC | KEEP | _EXTRA),
    'body_type': Rule(int, PUBLIC | KEEP | _EXTRA),
    'old_school': Rule(int, _OWN | _EXTRA),
    'second_school': Rule(int, _OWN | Flag.SOUL_NEED),
    'second_school_type': Rule(int, _OWN | Flag.SOUL_NEED),
    'creation_school': Rule(int, _HIDDEN),
}

ROOTS = {
    ROOT: Rule(dict, _OWN, keys=(int,), item=Rule(dict, _OWN, children={
        'level': Rule(int, _OWN),
    }), children={
        FINISHED: Rule(list, _OWN, item=Rule(int, _OWN)),
        ROLLS: Rule(dict, _HIDDEN, keys=(str,), item=Rule(dict, _HIDDEN, children={
            'No': Rule(int, _HIDDEN),
            'BASE_ATTR_RATE': Rule(dict, _HIDDEN, keys=(str,), item=Rule(float, _HIDDEN)),
            'REBUILD_BASE_ATTR_RATE': Rule(dict, _HIDDEN, keys=(str,), item=Rule(float, _HIDDEN)),
        })),
    }),
}
PERMISSIONS_GROUPS = {ROOT: ('avatar/second_school.SecondSchool',)}


def restore(data):
    """Initialize an old checkpoint without granting a school, skill or task."""
    base = data['base']
    for key in ('old_school', 'second_school', 'second_school_type'):
        base.setdefault(key, 0)
    data.setdefault(ROOT, {}).setdefault(FINISHED, [])
