"""Committed 行当 choices of this server, for identity_get_all_count."""
import json

from .xiuwei_rank import _unpack


def counts(db, server_id):
    rows = db.execute('''
        SELECT s.document FROM avatars a JOIN sync_state s ON s.entity = a.id
        WHERE a.server_id = ? AND a.remove_ts = 0''', (server_id,)).fetchall()
    result = {}
    for (document,) in rows:
        saved = _unpack(json.loads(document)) if document is not None else {}
        section = saved.get('identity')
        value = section.get('new_identity') if isinstance(section, dict) else None
        if value:
            result[value] = result.get(value, 0) + 1
    return result
