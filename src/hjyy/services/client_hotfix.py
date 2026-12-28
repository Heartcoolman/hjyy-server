"""Login hotfix for the isolated TW 63.1.1.79 client. server-only draft.

net/states/hotfix.py -> Account.rpc_hotfix -> hotfix/hotfix.py:54,67,75:
only newer versions run, with the client's own setattr in the exec scope.
config/client.py's two rank switches select rank_service.py:29 and imp_rank.py:17
local RPC routes. Version 3 retains both switches and the v2 read filters.

delivery_stall_main:129,154 and delivery_shop_main:341,362 import the common
UwsgiHelper directly (tavern_consts.FOOD_STALL). On a cache hit both call
their own callback with ERR_OK and {}. Use that path locally: the shop RPC
already carries the seller's public base and prices. No ratings are generated.

common/util/uwsgi_helper.py:54 sets path = '/' + service. In the client subclass
util/uwsgi_http_helper.py:69,188 an unavailable, non-forced request returns
before queueing or calling RequestData.callback (:37–42). Reuse that branch for
these offline reads only. No invented result, completion, or reward:
- cloak_badge_service.py:39,208,216 and cloak_message_service.py:201. In
  cloakroom_main.py:226–235 len(result) crashes on None and even [] changes
  the reward label. The separate room RPC stays closed (imp_local_queries).
- community_service.py:77,598 and task_editor_community_service.py:881–884.
- jianghu_push_service.py:104–117,141–150 retries an empty response up to
  three times. Its by-id lookup (:152) is a separate operation.

Other R6 paths stay unchanged: storage_service.py:28,37 (update_one, find_one),
community_service.py:458 (filter_by_range), email_service.py:87,101 (favorites
bypass check_enable_uwsgi), redis_http_helper.py:94,121 (get_players_info).
No local data/callback contract for these, nor for the common helper used by
cloakroom_service.py:399. Recheck open/close, reward text, red dots, login and
relogin on the isolated client. This is not a replacement for network isolation.
"""

RANK_HOTFIX = dict(version=3, content="""\
from config import client as _hjyy_cfg
_hjyy_cfg.ENABLE_RANK_UWSGI_WHOLE = False
_hjyy_cfg.ENABLE_RANK_UWSGI = False

def _hjyy_offline_reads(post):
    def local_post(self, path, data=None, callback=None, force=False, need_dump=True, gzip=False):
        if not force and (self.path, path) in (
            ('/cloakroom/', 'cloakroom_get_tasks'),
            ('/cloakroom/', 'get_cloakroom'),
            ('/cloakroom/', 'get_unread_count'),
            ('/community/', 'get_red_point'),
            ('/tui_song/', 'get_tui_song_data_by_cs0hostnum'),
        ):
            return None
        return post(self, path, data, callback, force, need_dump, gzip)
    return local_post

try:
    from hexm.client.util.uwsgi_http_helper import UwsgiHttpHelper as _hjyy_http
except ImportError:
    pass
else:
    if not getattr(_hjyy_http, '_hjyy_offline_v2', False):
        setattr(_hjyy_http, 'post_to_uwsgi', _hjyy_offline_reads(_hjyy_http.post_to_uwsgi))
        setattr(_hjyy_http, '_hjyy_offline_v2', True)

def _hjyy_stall_reads(post):
    def local_post(self, path, data, callback):
        if self.path == '/food_stall/' and path == 'get_stall_info':
            if callback is not None:
                callback(0, {})
            return None
        return post(self, path, data, callback)
    return local_post

try:
    from hexm.common.util.uwsgi_helper import UwsgiHelper as _hjyy_common
except ImportError:
    pass
else:
    if not getattr(_hjyy_common, '_hjyy_stall_v3', False):
        setattr(_hjyy_common, 'post_to_uwsgi', _hjyy_stall_reads(_hjyy_common.post_to_uwsgi))
        setattr(_hjyy_common, '_hjyy_stall_v3', True)
""")


def entries(config):
    """Hotfix items for this server: only where the local rank routes exist."""
    return [dict(RANK_HOTFIX)] if config.catalog_items else []
