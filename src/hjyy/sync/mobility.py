"""TW JumpAttr, MountProperty and Mounts. See docs/tw_mobility.md."""
from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Flag, Rule

SPEEDS = {name: Rule(float, PUBLIC | KEEP) for name in ('SPD_SLOW', 'SPD_FAST', 'SPD_RIDE_FAST')}
SPEEDS['FLY_SPD'] = Rule(float, PRIVATE)
_MOUNT_MAP = PUBLIC | KEEP | Flag.SOUL_NEED | Flag.HOMEWORLD_NEED
ROOTS = {
    # avatar/__init__.py:778 limits the MoveProp container to its owner.
    'move_data': Rule(dict, PRIVATE | KEEP | Flag.SOUL_NEED | Flag.HOMEWORLD_NEED, children={
        'run_mode': Rule(int, PUBLIC | KEEP | Flag.SOUL_NEED),
        # other_avatar/move.py:16. The owner-only container still gates visibility.
        'speed': Rule(float, PUBLIC),
    }),
    'jump': Rule(dict, PUBLIC | KEEP, children={
        **{name: Rule(float, PRIVATE | KEEP) for name in
           ('JP', 'JP_resume_ts', 'JP_resume_speed', 'JP_resume_accelerated_speed')},
        'is_promoter': Rule(int, PRIVATE | KEEP),
        'fyzb_cd_data': Rule(dict, PRIVATE | KEEP),
        'InWater': Rule(int, PUBLIC),
        'InDeepWater': Rule(int, PUBLIC | Flag.SOUL_NEED),
    }),
    'mount': Rule(dict, PUBLIC | KEEP, children={
        'is_riding': Rule(bool, _MOUNT_MAP),
        'is_flying': Rule(bool, PUBLIC | Flag.SOUL_NEED),
        'used_mount': Rule(str, PUBLIC | KEEP),
        'riding_mode': Rule(int, PUBLIC | KEEP | Flag.HOMEWORLD_NEED),
    }),
    'mounts_data': Rule(dict, PUBLIC | KEEP, children={
        'dress_mount': Rule(int, _MOUNT_MAP),
        **{name: Rule(dict, _MOUNT_MAP, keys=(int,), item=Rule(int, _MOUNT_MAP))
           for name in ('has_mounts', 'dress_mounts')},
    }),
}
