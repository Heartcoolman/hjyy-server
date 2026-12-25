"""TW 63.1.1.79 forces panel queries (89 级 势力). server-only draft.

No regional war, cross-server battle or vote feed runs in this local realm.
Under SERVER_DRAFT_POLICY these read-only RPCs validate the locked
`tw-typed-p4-forces` tables (`forces_info` 20 rows, `force_const_config` row
1) and return the empty local initial structures the client already accepts.

Client contract (direct evidence):
- `imp_forces.py:18` get_force_data(Dict) -> ForcesService:481
  rpc_get_forces_data -> forces_battle_manager.set_forces_data:37 reads
  `force_region_data`; forces_base.py:121 refresh_ui reads `fid`,
  `force_region_data`, `force_task`; forces_guild.py:269 reads
  `force_guild_dict`; forces_guest.py:146 reads `force_friend_dict`.
  forces_service.py:474 sends `get_force_data(int)` for a non-zero force id.
- `imp_forces.py:28` get_all_force_region(Dict) -> ForcesService:496
  rpc_get_all_forces_region dispatches E_FORCES_REGION_GOT; consumers
  (forces_service.py:851, forces_map.py:620) index it as
  `all_region_data[space_no][region_no]` with `region_occupy_force_id`
  defaulting to 1, so `{}` is a complete empty map.
- `imp_forces.py:67` shilizhan_rpc_event(Int, Dict) -> ForcesService:711
  rpc_shilizhan_event with errcode 0 and event 2 (shilizhan_consts
  EVENT_GET_VOTE_DATA) calls set_vote_data(data):41, which reads `vote_score`,
  `vote_info` and `period_advantage_num` (forces_battle_manager.py:153/160,
  forces_service.py:909).

Gaps kept for the Merger: no live shilizhan battle/vote state, no persistent
forces root, and TwData lacks `init_force_region` (client-local map data).
"""
from collections.abc import Mapping

EVENT_GET_VOTE_DATA = 2  # common/consts/shilizhan_consts.py


def _table(tw, name):
    rows = getattr(tw, 'rows', None)
    table = rows.get(name) if isinstance(rows, Mapping) else None
    return table if isinstance(table, Mapping) else None


def missing(tw):
    """Return the first missing locked force table reason, or None."""
    info = _table(tw, 'forces_info')
    if not info:
        return 'missing_table forces_info'
    config = _table(tw, 'force_const_config')
    if not config or not isinstance(config.get(1), Mapping):
        return 'missing_table force_const_config'
    return None


def all_force_region(tw):
    """Empty space/region occupation map; the client defaults owners to force 1."""
    return {}


def force_data(tw, force_id):
    """Force panel base data for a real forces_info id, or {} when unknown."""
    info = _table(tw, 'forces_info')
    if info is None or type(force_id) is not int:
        return {}
    row = info.get(force_id)
    if not isinstance(row, Mapping) or row.get('id') != force_id:
        return {}
    return {
        'fid': force_id,
        'force_region_data': {},
        'force_task': {},
        'force_guild_dict': {},
        'force_friend_dict': {},
    }


def vote_data(tw):
    """Empty shilizhan vote snapshot accepted by ForcesBattleManager."""
    return {'vote_score': {}, 'vote_info': {}, 'period_advantage_num': {}}


def vote_reply(tw):
    """shilizhan_rpc_event payload for EVENT_GET_VOTE_DATA."""
    return {'event': EVENT_GET_VOTE_DATA, 'data': vote_data(tw)}
