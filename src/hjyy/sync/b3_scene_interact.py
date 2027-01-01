"""TW 63.1.1.79 scene properties. See M3_WAVE_B3_B4_SPEC. server-only draft.

common/property_define/avatar/{tame_horse,hook} and other_avatar/{mount,
equip_views,interactcom,attach_action,mount_interact}.py. Never expose a bag
ID, feed, deadline, hook timer, invitation or available spawn to a bystander.
The avatar.interactcom container remains owner-only even for public children.
"""
from dataclasses import replace

from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import ItemBag, Flag, Rule

_OWN = PRIVATE | KEEP
_MAP = PUBLIC | KEEP | Flag.SOUL_NEED | Flag.HOMEWORLD_NEED
_LIVE = PUBLIC | Flag.SOUL_NEED | Flag.HOMEWORLD_NEED
_SOUL = PUBLIC | Flag.SOUL_NEED
PERMISSIONS_GROUPS = {
    'hook': ('avatar/hook.HookAttr',),
    'attach_action': ('other_avatar/attach_action.AttachAction',),
}
ROOTS = {
    'tame_horse': ItemBag(dict, _OWN, keys=(str,), item=Rule(dict, _OWN, children={
        'No': Rule(int, _OWN), 'status': Rule(int, _OWN), 'deadline_ts': Rule(int, _OWN),
    })),
    'hook': Rule(dict, _OWN | Flag.SOUL_NEED, children={
        k: Rule(int, _OWN) for k in ('_level', 'point', 'start_ts', 'start_ts_in_battle')
    }),
    'attach_action': Rule(dict, PUBLIC, children={
        'follower_id': Rule(bytes, _LIVE), 'follower_body_type': Rule(int, PUBLIC),
        'action_id': Rule(int, _LIVE), 'node_name': Rule(str, PUBLIC),
    }),
    'mount_interact': Rule(dict, _LIVE, keys=(int,), item=Rule(dict, _SOUL, children={
        'mount_no': Rule(int, _SOUL), 'owner': Rule(bytes, _SOUL),
        'seat': Rule(list, _SOUL, item=Rule(bytes, _SOUL)), 'seat_no': Rule(int, _SOUL),
    })),
}
JUMP = {'fyzb_state': Rule(int, PUBLIC), 'fyzb_direction': Rule(float, PUBLIC)}
MOUNT = {
    'mount_pendant': Rule(dict, _MAP, keys=(int,), item=Rule(
        dict, _MAP, keys=(int,), item=Rule(int, _MAP))),
    'multi_mount_serial': Rule(int, _LIVE), 'multi_mount_id': Rule(bytes, _LIVE),
    'multi_mount_pos_idx': Rule(int, _LIVE),
}
INTERACT = {
    'is_real_catch_wild_anim': Rule(int, PRIVATE),
    'catch_process': Rule(int, _SOUL),
    'ride_ic_id': Rule(bytes, _SOUL), 'ride_ic_npc_id': Rule(int, _SOUL),
    'pick_up_no': Rule(str, _SOUL), 'pick_up_id': Rule(bytes, _SOUL),
    'stat': Rule(int, PUBLIC), 'interact_way_id': Rule(int, PUBLIC),
    'boat_crash_time': Rule(int, PUBLIC), 'boat_full_speed_end_time': Rule(int, PUBLIC),
}
MOUNTS = {'action_states': Rule(dict, _LIVE, keys=(int,), item=Rule(int, _LIVE))}


def extend(schema):
    children = dict(schema.children, **ROOTS)
    for key, extra in (('jump', JUMP), ('mount', MOUNT), ('mounts_data', MOUNTS), ('interactcom', INTERACT)):
        rule = children[key]
        children[key] = replace(rule, children={**rule.children, **extra})
    return replace(schema, children=children)


def restore(data):
    # A restored owner snapshot may already contain the derived container key.
    for key, job in data.setdefault('tame_horse', {}).items():
        if job.get('ID') == key:
            job.pop('ID')
    hook = data.setdefault('hook', {})
    for key in ROOTS['hook'].children:
        hook.setdefault(key, 0)
    # Create public action roots on the first actual action, so ordinary
    # avatars retain their pre-B3 observer snapshot and first-write semantics.
    data.pop('attach_action', None)
    data.pop('mount_interact', None)
    # SERVER_DRAFT_POLICY: seats and placed objects belong to the live map.
    # Relogging never reconnects a player to an old incarnation of an entity.
    for key, names in (('mount', MOUNT), ('mounts_data', MOUNTS), ('interactcom', INTERACT)):
        for name, rule in names.items():
            if not rule.flags & KEEP:
                data.get(key, {}).pop(name, None)
