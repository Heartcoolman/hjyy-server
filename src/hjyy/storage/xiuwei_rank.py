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
from hjyy.sync.welfare import BANK


def _field(document, root, key, default):
    section = document.get(root)
    if not isinstance(section, dict):
        return default
    value = section.get(key, default)
    return value if type(value) is int else default


def _extra(saved):
    # Read the same STORE checkpoint for all displays. silver_bank_data.interest
    # is not spendable principal. A blank lunjian root is not a played season.
    amounts = {key: max(0, _field(saved, 'base', key, 0))
               for key in ('gold', 'silver', 'black_coin')}
    amounts['silver'] += max(0, _field(saved, BANK, 'principal', 0))
    amounts['achievement_point'] = _field(saved, 'achievement', 'achieve_point', 0)
    # career_consts.get_rank_score:94 ignores old_rank_score and includes
    # zero-valued dimensions in the average. The board caps the final score.
    career = saved.get('career')
    scores = career.get('score_data') if isinstance(career, dict) else None
    if isinstance(scores, dict):
        values = [item['score'] for key, item in scores.items()
                  if type(key) is int and isinstance(item, dict) and type(item.get('score')) is int]
        if values and min(values) >= 0:
            amounts['shengya'] = sum(values) // len(values)
    if _field(saved, 'lunjian', 'last_finish_time', 0) > 0:
        amounts['lunjian'] = _field(saved, 'lunjian', 'score', None)
    pvp = saved.get('p11_pvp', {})
    if isinstance(pvp, dict):
        for mode in ('1v1', '3v3'):
            if _field(pvp, mode, 'games', 0) <= 0:
                continue
            amounts['fair_lunjian' + mode] = _field(pvp, mode, 'score', None)
            amounts['stage_' + mode] = _field(pvp, mode, 'map_level', None)
        hi, lo = (_field(pvp, '3v3', part, -1) for part in ('team_hi', 'team_lo'))
        if 0 <= hi < 2**48 and 0 <= lo < 2**48:
            amounts['played_team'] = hi.to_bytes(6, 'big') + lo.to_bytes(6, 'big')
    return amounts


def committed(db, server_id, name=None):
    """Return active characters of server_id in creation order, as plain dicts."""
    rows = db.execute('''
        SELECT a.rowid AS ord, a.id, a.nickname, a.school, a.level, s.document
        FROM avatars a JOIN sync_state s ON s.entity = a.id
        WHERE a.server_id = ? AND a.remove_ts = 0
        ORDER BY a.rowid''', (server_id,)).fetchall()
    teams = {}
    if name == 'fair_lunjian3v3' and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='p11_teams'").fetchone():
        teams = {pid: (tid, label, leader) for pid, tid, label, leader in db.execute(
            'SELECT m.pid,t.tid,t.name,t.leader FROM p11_arena_members m '
            'JOIN p11_teams t ON t.tid=m.tid WHERE m.hostnum=?', (server_id,))}
    result = []
    for ord_, pid, nickname, school, level, document in rows:
        saved = _unpack(json.loads(document)) if document is not None else {}
        score = _field(saved, 'attr', 'XIUWEI', None)
        if score is None or score < 0:
            continue
        extra = _extra(saved) if name and not name.startswith('wei_') else {}
        if pid in teams:
            extra['team'] = teams[pid]
        result.append(dict(
            pid=pid, order=ord_, nickname=nickname,
            school=_field(saved, 'base', 'school', school),
            level=_field(saved, 'base', 'level', level),
            xiuwei=score,
            forbid=_field(saved, 'rank', 'forbid_rank', 0), **extra))
    return result
