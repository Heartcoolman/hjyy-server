"""63.1.1.79, server-only draft.

wanfa_optimize_service.py:501-519 limits *other* avatars on low-memory
devices. This request is a transient server preference, never a client
property. friends.enemys (avatar/friends.py:15, friend_service.py:474-486)
is owner-only and restored by Chat.restore from the shared social store.
GuildObj uses RPC dictionaries, not Avatar.guild inventory properties.
"""
from dataclasses import replace

from .avatar import KEEP, PRIVATE
from .schema import Rule

# avatar/{battlefield:66-73,battlefield_new:60-67,battlefield_moba:41-44}.
# battlefield.report is persistent. The new and MOBA report maps and
# alternative_buff are transient. No additional top-level Avatar properties.
ROOTS = {}
FIELDS = ('battlefield', 'battlefield_new', 'battlefield_moba')


def extend(schema):
    children = dict(schema.children)
    for key in FIELDS:
        original = children[key]
        flags = PRIVATE | KEEP if key == 'battlefield' else PRIVATE
        fields = dict(original.children, hangup_time=Rule(int, PRIVATE | KEEP),
                      report=Rule(dict, flags, keys=(bytes,), item=Rule(int, flags)))
        if key == 'battlefield_moba':
            fields['is_supplement'] = Rule(int, PRIVATE | KEEP)
        else:
            fields['alternative_buff'] = Rule(int, PRIVATE)
        children[key] = replace(original, children=fields)
    return replace(schema, children=children)


def restore(data):
    for key in FIELDS:
        field = data.setdefault(key, {})
        field.setdefault('hangup_time', 0)
        if key == 'battlefield':
            field.setdefault('report', {})
        else:
            field['report'] = {}
        if key == 'battlefield_moba':
            field.setdefault('is_supplement', 0)
        else:
            field['alternative_buff'] = 0
    return data


def enemy_snapshot(db, pid, codec):
    # Independent chat store tools can run without the game's guild migrations.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='p12_friend_enemies'").fetchone():
        return {}
    enemies = {codec.wire(peer): host for peer, host in db.execute(
        """SELECT e.peer,e.hostnum FROM p12_friend_enemies e JOIN avatars a ON a.id=e.peer
           WHERE e.pid=? AND a.remove_ts=0 AND a.server_id=e.hostnum""", (pid,))}
    return {'enemys': enemies} if enemies else {}
