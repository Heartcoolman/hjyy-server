"""Login hotfix for the isolated TW 63.1.1.79 client. server-only draft.

net/states/hotfix.py -> Account.rpc_hotfix -> hotfix/hotfix.py:54,67,75:
only newer versions run, with the client's own setattr in the exec scope.
config/client.py's two rank switches select rank_service.py:29 and imp_rank.py:17
local RPC routes. Keep HTTP_REDIS enabled: MiscService:170 has no RPC branch.

MiscService:72/95/132 and :150/162 -> RedisHttpHelper:44,94,294 deliver
one PID-keyed dictionary. PlayerInfoCacheService:65–72,94 consumes the same
callback as NetRpcHelperProxy:19–40 -> imp_rpc_helper:72. Match the installed
imp_chat wire forms; chat_social._profiles always limits fields to the public
projection. Do not redirect :311 (UwsgiHttpHelper adds an e_c envelope).
IdManager:46 validates PIDs. hefu_map_consts:12,20 resolves merged hosts.

9C: delivery_stall_main:129,154 and delivery_shop_main:341,362 import the common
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

Other R6 paths stay unchanged: storage_service.py:28,37 (manual saves, find_one),
community_service.py:458 (filter_by_range), email_service.py:87,101 (favorites
bypass check_enable_uwsgi), misc_service.py:311 (get_players_info_by_pids).
No local data/callback contract for these, nor for the common helper used by
cloakroom_service.py:399. Recheck open/close, reward text, red dots, login and
relogin on the isolated client. This is not a replacement for network isolation.
"""

# Offline queries. The rank switches use the native RPC branch. Only registered
# player lookups with the matching keyword signature can replace HTTP.
_PROFILE_KEYS = {
    'query_player_info': ('pid', 'hostnum', 'callback_id'),
    'query_players_info': ('pids', 'hostnum', 'callback_id'),
    'query_players_fields_info': ('pids', 'hostnum', 'callback_id', 'fields'),
}

_SILENT_READS = (
    ('/cloakroom/', 'cloakroom_get_tasks'),
    ('/cloakroom/', 'get_cloakroom'),
    ('/cloakroom/', 'get_unread_count'),
    ('/community/', 'get_red_point'),
    ('/tui_song/', 'get_tui_song_data_by_cs0hostnum'),
)
_EMPTY_CACHE_READS = (('/food_stall/', 'get_stall_info'),)

_RANK_SWITCHES = """\
from config import client as _hjyy_cfg
_hjyy_cfg.ENABLE_RANK_UWSGI_WHOLE = False
_hjyy_cfg.ENABLE_RANK_UWSGI = False
"""

_CACHE_ADAPTER = """\
def _hjyy_stall_reads(post, reads):
    def local_post(self, path, data, callback):
        if (self.path, path) in reads:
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
        setattr(_hjyy_common, 'post_to_uwsgi', _hjyy_stall_reads(
            _hjyy_common.post_to_uwsgi, _hjyy_cached_reads))
        setattr(_hjyy_common, '_hjyy_stall_v3', True)
"""

_PROFILE_ADAPTER = """\
def _hjyy_profiles(misc, routes):
    service = misc.MiscService
    if getattr(service, '_hjyy_profiles_v5', False):
        return

    def send(self, route, values, callback, hostnum, fields=None):
        if route not in routes or not callable(callback):
            return False
        if hostnum is not None and (type(hostnum) is not int or hostnum < 0):
            return False
        if route == 'query_player_info':
            if values is None or not misc.IdManager.is_valid_id(values):
                return False
            args = dict(pid=values)
        else:
            if not isinstance(values, (list, tuple, set, frozenset)) or not values:
                return False
            if not all(pid is not None and misc.IdManager.is_valid_id(pid) for pid in values):
                return False
            args = dict(pids=list(values))
            if route == 'query_players_fields_info':
                args['fields'] = fields
        host = misc.hefu_map_consts.hefu_dest(0 if hostnum is None else hostnum)
        self.get_net_helper().call_server(route, callback=callback, hostnum=host, **args)
        return True

    def query_player_info(self, pid, callback, hostnum=0, system='', fields=None):
        if not send(self, 'query_player_info', pid, callback, hostnum):
            return original['query_player_info'](self, pid, callback, hostnum, system, fields)

    def query_players_info(self, pids, callback, hostnum=0, force_use_old=False, system='', fields=None):
        if not send(self, 'query_players_info', pids, callback, hostnum):
            return original['query_players_info'](self, pids, callback, hostnum, force_use_old, system, fields)

    def query_players_fields_info(self, pids, fields, callback, hostnum=0, system=''):
        if not send(self, 'query_players_fields_info', pids, callback, hostnum, fields):
            return original['query_players_fields_info'](self, pids, fields, callback, hostnum, system)

    def http_query_players_info(self, pids, callback, fields=None, hostnum=0, use_td=False, system=''):
        route = 'query_players_fields_info' if fields else 'query_players_info'
        if use_td or hostnum is None or not send(self, route, pids, callback, hostnum, fields):
            return original['http_query_players_info'](self, pids, callback, fields, hostnum, use_td, system)

    def query_players_info_hostnum_pid(self, hostnum2pids, fields=None, callback=None, use_td=False, system=''):
        if not use_td and isinstance(hostnum2pids, dict) and len(hostnum2pids) == 1:
            host, pids = next(iter(hostnum2pids.items()))
            route = 'query_players_fields_info' if fields else 'query_players_info'
            if send(self, route, pids, callback, host, fields):
                return
        return original['query_players_info_hostnum_pid'](self, hostnum2pids, fields, callback, use_td, system)

    legacy = {
        'query_player_info': ('_hjyy_player_lookup_v4', '_hjyy_team_lookup_v3'),
        'query_players_info': ('_hjyy_guild_lookup_v4',),
        'query_players_info_hostnum_pid': ('_hjyy_member_lookup_v4',),
    }

    def native(name):
        method = getattr(service, name)
        # v3 and v4 captured the previous method as 'original'. Unwrap
        # only our marked adapters so the fallback cannot dispatch twice
        # or revive an RPC no longer installed on this server.
        for marker in legacy.get(name, ()):
            if not getattr(service, marker, False):
                continue
            fn = getattr(method, '__func__', method)
            code = getattr(fn, '__code__', None)
            cells = getattr(fn, '__closure__', None)
            if not cells or not code or code.co_name != name or 'original' not in code.co_freevars:
                break
            method = cells[code.co_freevars.index('original')].cell_contents
        return method

    original = {}
    for method in (query_player_info, query_players_info, query_players_fields_info,
                   query_players_info_hostnum_pid, http_query_players_info):
        name = method.__name__
        if not hasattr(service, name):
            continue
        # Only install the direct HTTP adapter with all three RPCs. Otherwise
        # an unavailable native query could fall through into a different RPC.
        if name == 'http_query_players_info' and len(routes) != 3:
            continue
        original[name] = native(name)
        setattr(service, name, method)
        for marker in legacy.get(name, ()):
            if not getattr(service, marker, False):
                setattr(service, marker, True)
    setattr(service, '_hjyy_profiles_v5', True)

try:
    from hexm.client.service.misc import misc_service as _hjyy_misc
except ImportError:
    pass
else:
    _hjyy_profiles(_hjyy_misc, _hjyy_routes)
"""


def _offline_queries(routes):
    return (
        f'_hjyy_routes = {tuple(routes)!r}\n'
        f'_hjyy_silent_reads = {_SILENT_READS!r}\n'
        f'_hjyy_cached_reads = {_EMPTY_CACHE_READS!r}\n'
        + _RANK_SWITCHES + _CACHE_ADAPTER + _PROFILE_ADAPTER
    )


# TW native UI compatibility. These guards never select a network route.
# 9B: cloth_new/cloth_main.py:338,607 forces an equip_view_plan write at
# initialization. uwsgi_http_helper.py:120,175 reports an offline error to
# :615, which triggers a second lookup and error at :187,196. Skip only that
# initial write without claiming a successful save.
_WARDROBE_INIT = """\
def _hjyy_initial_wardrobe_write(service, path, data, callback, force):
    return (force and (service, path) == ('/storage/', 'update_one')
            and isinstance(data, dict) and data.get('ns') == 'equip_view_plan'
            and getattr(callback, '__name__', '') == '_on_init_save_player_data_back')
"""

# TeamService.on_server_event:58 dispatches action/errcode. float_menu.py:286,328
# and team_main.py:1153 distinguish self kick/leave from teammate notices.
_TEAM_MENU = """\
def _hjyy_close_menu(original):
    def do_event(self, event, data):
        if isinstance(data, dict) and data.get('errcode') == 1 and data.get('action') in ('kick', 'leave'):
            return self.close()
        return original(self, event, data)
    return do_event

try:
    from hexm.client.gui.controller.team.float_menu import FloatMenu as _hjyy_menu
except ImportError:
    pass
else:
    if not getattr(_hjyy_menu, '_hjyy_close_menu_v3', False):
        setattr(_hjyy_menu, 'do_event', _hjyy_close_menu(_hjyy_menu.do_event))
        setattr(_hjyy_menu, '_hjyy_close_menu_v3', True)
"""

# GuiderDialog:112,115,174 runs exec_func before registering the move listener.
# PersonaPeizhi:661–678 can emit E_GUIDER_MOVE_NODE synchronously for an empty
# list. Defer execution one timer turn while the same dialog step is live.
_GUIDER_LISTENER = """\
def _hjyy_after_listen(original):
    def run(self):
        conf = self._task_conf
        if (self._finish_event != 'E_MOVE_NODE'
                or not conf.get('exec_func')
                or not self._timer_root):
            return original(self)

        def ready(*unused):
            if (not self._is_end and self._task_conf is conf
                    and getattr(self, '_gui_dispatcher', None) is not None):
                original(self)

        self.add_timer(ready, interval=0, repeat_times=0, delay=0)
    return run

try:
    from hexm.client.gui.controller.guider.guider_dialog import GuiderDialog as _hjyy_dialog
except ImportError:
    pass
else:
    if not getattr(_hjyy_dialog, '_hjyy_move_listener_v5', False):
        setattr(_hjyy_dialog, '_check_exec_func',
                _hjyy_after_listen(_hjyy_dialog._check_exec_func))
        setattr(_hjyy_dialog, '_hjyy_move_listener_v5', True)
"""

_NATIVE_UI = (_WARDROBE_INIT, _TEAM_MENU, _GUIDER_LISTENER)

# Both layers use UwsgiHttpHelper. Install one adapter, retaining independent
# v2 read and v3 write markers when either half was already installed.
_HTTP_INSTALL = """\
def _hjyy_http_adapter(post, reads, guard):
    def local_post(self, path, data=None, callback=None, force=False, need_dump=True, gzip=False):
        if guard and guard(self.path, path, data, callback, force):
            return None
        if not force and (self.path, path) in reads:
            return None
        return post(self, path, data, callback, force, need_dump, gzip)
    return local_post

try:
    from hexm.client.util.uwsgi_http_helper import UwsgiHttpHelper as _hjyy_http
except ImportError:
    pass
else:
    _hjyy_add_reads = not getattr(_hjyy_http, '_hjyy_offline_v2', False)
    _hjyy_add_cloth = not getattr(_hjyy_http, '_hjyy_cloth_v3', False)
    if _hjyy_add_reads or _hjyy_add_cloth:
        setattr(_hjyy_http, 'post_to_uwsgi', _hjyy_http_adapter(
            _hjyy_http.post_to_uwsgi, _hjyy_silent_reads if _hjyy_add_reads else (),
            _hjyy_initial_wardrobe_write if _hjyy_add_cloth else None))
    if _hjyy_add_reads:
        setattr(_hjyy_http, '_hjyy_offline_v2', True)
    if _hjyy_add_cloth:
        setattr(_hjyy_http, '_hjyy_cloth_v3', True)
"""


def _item(routes):
    content = ''.join((_offline_queries(routes), *_NATIVE_UI, _HTTP_INSTALL))
    return dict(version=5, content=content)


RANK_HOTFIX = _item(_PROFILE_KEYS)


def entries(config, routes=None):
    """Advertise only installed catalog queries with the TW callback contract."""
    if not config.catalog_items:
        return []
    if routes is None:
        from hjyy.entities.avatar_members.imp_chat import ROUTES as routes
    return [_item(name for name, keys in _PROFILE_KEYS.items()
                  if name in routes and routes[name].requires == 'catalog'
                  and (0, keys) in routes[name].wire_signatures)]
