"""TW 63.1.1.79 scene state. server-only draft.

common/property_define/{avatar,other_avatar}/{fall,interactcom,mount}.py,
other_avatar/equip_views.py:63 and avatar/weather.py:11 define these channels.
client/entity_new/component/interactcom/interactcom.py:292,304 parses chair_info
as eid -> '(x,y,z,slot)'. interact_boat.py:117,142 reads boat_info[0:2] and
checks the fourth slot only on a public boat. service/couple_ride:212 maps
passenger ID to zero-based seat. No invite, seat or ride link survives logout.
"""

from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Flag, Rule

_RIDE = PUBLIC | Flag.SOUL_NEED | Flag.HOMEWORLD_NEED
_PUBLIC = PUBLIC | KEEP
_OWN = PRIVATE | KEEP
_SOUL = PUBLIC | Flag.SOUL_NEED


class _BoatInfo(Rule):
    """Keep the types of positional data explicit in a validated named map."""
    __slots__ = ()

    def _visible(self, value, view):
        if not value:
            return []
        info = [value['number'], value['entity']]
        if value.get('public'):
            info.extend([value['route'], True])
        return info

    def validate(self, value, depth=0):
        super().validate(value, depth)
        if value and (not value.get('number') or not value.get('entity')
                      or bool(value.get('public')) != bool(value.get('route'))):
            raise ValueError('Incomplete boat attachment')


# common/property_define/interactcom_entity/__init__.py:55. InteractComEntity
# create_local_entity:65 and refresh_effect:2359 use the composite "no_state".
INTERACT_ENTITY = Rule(dict, PUBLIC, children={
    'No': Rule(str, PUBLIC),
    'com_serial_id': Rule(int, PUBLIC),
})

MOUNT_CHILDREN = {
    **{k: Rule(bytes, _RIDE) for k in ('couple_riding_master', 'couple_riding_follower')},
    **{k: Rule(int, _RIDE) for k in ('couple_riding_master_body', 'couple_riding_mount',
                                    'couple_riding_follower_body', 'couple_riding_follower_count',
                                    'couple_riding_seat_pos')},
    'couple_riding_followers': Rule(dict, _RIDE, keys=(bytes,), item=Rule(int, _RIDE)),
}
MOUNTS_DATA_CHILDREN = {
    k: Rule(dict, _PUBLIC, keys=(int,), item=Rule(int, _PUBLIC))
    for k in ('has_saddles', 'dressed_mount_saddles')
}
INTERACTCOM_CHILDREN = {
    # other_avatar/interactcom.py:33 CustomMapType, ALL_CLIENTS | SOUL_NEED.
    # interactcom.py:298,311 iterates eid keys unchanged. Local seats use
    # integer serials, remote entities use wire IDs, legacy keys can be text.
    'chair_info': Rule(dict, _SOUL, keys=(str, bytes, int), item=Rule(str, PUBLIC)),
    'boat_use_ts': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
    'boat_pos_idx': Rule(int, _SOUL),
    'boat_info': _BoatInfo(dict, _SOUL, children={
        'number': Rule(int, PUBLIC), 'entity': Rule(bytes, PUBLIC),
        'public': Rule(bool, PUBLIC), 'route': Rule(int, PUBLIC),
    }),
}

ROOTS = {
    'weather': Rule(dict, PRIVATE, children={
        'current_weather': Rule(int, PRIVATE | Flag.SOUL_NEED),
        'fuben_shichen': Rule(int, PRIVATE | Flag.SOUL_NEED),
    }),
    'fall': Rule(dict, _PUBLIC, children={
        'forbid_disabled': Rule(bool, _OWN),
        'is_disabled': Rule(bool, _PUBLIC | Flag.SOUL_NEED | Flag.HOMEWORLD_NEED),
        'is_during_recover': Rule(int, _PUBLIC),
        'remain_progress': Rule(float, _PUBLIC),
        'fall_recover_ts': Rule(int, _PUBLIC),
        'help_position': Rule(int, PRIVATE),
        'help_target': Rule(bytes, PUBLIC),
        'helper_num': Rule(int, PUBLIC),
        'help_speedup': Rule(float, PUBLIC),
        'recover_mates': Rule(dict, PUBLIC, keys=(int,), item=Rule(bytes, PUBLIC)),
        'help_money_ts': Rule(int, _OWN),
        'help_money_target': Rule(dict, _OWN, keys=(bytes,), item=Rule(int, _OWN)),
    }),
}
PERMISSIONS_GROUPS = {
    'fall': ('other_avatar/fall.FallProp', 'avatar/fall.FallProp'),
    'weather': ('avatar/weather.WeatherProp',),
    'interactcom': ('other_avatar/interactcom.Interactcom', 'avatar/interactcom.Interactcom'),
}


def restore(data):
    """Default only fields in use. Never synthesize ownership or paid access."""
    fall = data.setdefault('fall', {})
    for key, default in (('forbid_disabled', True), ('is_disabled', False),
                         ('is_during_recover', 0), ('remain_progress', 0.0),
                         ('fall_recover_ts', 0)):
        fall.setdefault(key, default)
    if not fall['is_disabled']:
        fall.update(is_during_recover=0, remain_progress=0.0, fall_recover_ts=0)
    # Relogging does not resume a helper's expired client navigation.
    fall.update(help_position=0, help_target=b'', helper_num=0, help_speedup=0.0, recover_mates={})
    data.setdefault('weather', {}).setdefault('current_weather', 0)
    data['weather']['fuben_shichen'] = 0
    data.setdefault('interactcom', {}).update(chair_info={}, boat_info={}, boat_pos_idx=-1)
    mount = data.get('mount', {})
    for key in MOUNT_CHILDREN:
        mount.pop(key, None)
