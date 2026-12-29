"""TW avatar/forces.py:23 and avatar/guild.py:6192,6236,6281,6288,6293.

These are private persistent fields (10). Never copy GuildObj, application
details, e-mail bodies or the guild bank into the player/observer projection.
SERVER_DRAFT_POLICY: retain a separate refresh stamp from P4 meditation.
"""
from dataclasses import replace

from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

_OWN = PRIVATE | KEEP
_INT = Rule(int, _OWN)
_MAP = Rule(dict, _OWN, keys=(int,), item=_INT)
LOCAL = 'b2_guild_force'
ROOTS = {
    'forces': Rule(dict, _OWN, children={
        'guild_email_send_num': _MAP, 'force_task_num': _INT,
        # other_avatar/forces:12 also declares this field. Keep the
        # forces root owner-only like avatar/__init__ and forces_service:526.
        'forces_score': _MAP, 'forces_friend_id_dict': _MAP,
        # forces_guest:146 reads [guest status, contribution] by force id.
        'forces_num': Rule(dict, _OWN, keys=(int,), item=Rule(list, _OWN, item=_INT)),
        'forces_event_diff_end': _MAP,
    }),
    LOCAL: Rule(dict, SERVER | KEEP, children={
        'refreshed': Rule(int, SERVER | KEEP),
        'read': Rule(dict, SERVER | KEEP, keys=(int,), item=Rule(int, SERVER | KEEP)),
    })
}
PERMISSIONS_GROUPS = {'forces': ('other_avatar/forces.ForcesProp', 'avatar/forces.ForcesProp')}
_FIELDS = {'donate_num': _MAP, 'item_times': _MAP, 'guild_receive_gather_info': _INT,
           'xingshang_stuff_num': _INT, 'guild_sit_stuff_use': _INT}


def extend(schema):
    root = schema.children['guild']
    extended = replace(root, children={**root.children, **_FIELDS})
    return replace(schema, children={**schema.children, 'guild': extended, **ROOTS})


def restore(data):
    # P4 creates guild before P11 restores its instance fields. A partial
    # legacy migration must not create a guild after that pass has run.
    if 'guild' in data:
        for key, rule in _FIELDS.items():
            data['guild'].setdefault(key, {} if rule is _MAP else int(key == 'guild_receive_gather_info'))
    force = data.setdefault('forces', {})
    for key in ROOTS['forces'].children:
        force.setdefault(key, 0 if key == 'force_task_num' else {})
    local = data.setdefault(LOCAL, {})
    local.setdefault('refreshed', 0)
    local.setdefault('read', {})
    return data
