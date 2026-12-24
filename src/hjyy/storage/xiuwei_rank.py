"""Read committed characters of one server for the xiuwei boards. SQLite worker only.

Online and offline characters are read from the same place: World._commit_locked
writes sync_state and avatars.level in one transaction before it publishes, so the
latest checkpoint is the committed version for both. Nothing here writes.

Field sources (server-only draft):
  attr.XIUWEI, base.level, rank.forbid_rank  the sync_state STORE projection
  nickname, school                           avatars columns. The local LIVE schema
                                             keeps base.nickname/base.school out of
                                             STORE, so avatars is their saved copy.
                                             A committed base.school takes priority
                                             if a later schema stores it.
Exclude characters with no committed current score, even if a peak exists.
base.max_xiuwei (the historical peak) is never read.
"""
import json

from hjyy.sync.store import _unpack


def _field(document, root, key, default):
    section = document.get(root)
    if not isinstance(section, dict):
        return default
    value = section.get(key, default)
    return value if type(value) is int else default


def committed(db, server_id):
    """Return active characters of server_id in creation order, as plain dicts."""
    rows = db.execute('''
        SELECT a.rowid AS ord, a.id, a.nickname, a.school, a.level, s.document
        FROM avatars a JOIN sync_state s ON s.entity = a.id
        WHERE a.server_id = ? AND a.remove_ts = 0
        ORDER BY a.rowid''', (server_id,)).fetchall()
    result = []
    for ord_, pid, nickname, school, level, document in rows:
        saved = _unpack(json.loads(document)) if document is not None else {}
        score = _field(saved, 'attr', 'XIUWEI', None)
        if score is None or score < 0:
            continue
        result.append(dict(
            pid=pid, order=ord_, nickname=nickname,
            school=_field(saved, 'base', 'school', school),
            level=_field(saved, 'base', 'level', level),
            xiuwei=score,
            forbid=_field(saved, 'rank', 'forbid_rank', 0)))
    return result
