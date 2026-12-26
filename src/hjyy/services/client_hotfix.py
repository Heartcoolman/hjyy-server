"""Switches the TW client through its own login hotfix channel (63.1.1.79).

Client evidence:
- net/states/hotfix.py enters after become_player and calls check_version(client,
  hotfix, hostnum); Account.rpc_hotfix(contents) goes to hotfix/hotfix.py:54
  process: each item {version, content[, client_version]} runs `exec content`
  only when int(version) exceeds the hotfix version already applied.
- config/client.py sets ENABLE_RANK_UWSGI_WHOLE and ENABLE_RANK_UWSGI, so
  rank_service.py:29 sends every synced-keys-only board (wei_total, wei_school1..10)
  to https://uwsgi-clx.gm99.com/ and imp_rank.py:17 resolves players there too.

Server policy, not archive rules: with both switches off the client uses the
rank_get_ranklist RPC that this server answers, and never calls that outside
host. The text below is fixed in this file; nothing else is ever pushed.
"""

RANK_HOTFIX = dict(version=1, content=(
    'from config import client as _hjyy_cfg\n'
    '_hjyy_cfg.ENABLE_RANK_UWSGI_WHOLE = False\n'
    '_hjyy_cfg.ENABLE_RANK_UWSGI = False\n'))


def entries(config):
    """Hotfix items for this server: only where the local rank routes exist."""
    return [dict(RANK_HOTFIX)] if config.catalog_items else []
