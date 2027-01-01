"""Login hotfix for the isolated TW 63.1.1.79 client. server-only draft.

net/states/hotfix.py -> Account.rpc_hotfix -> hotfix/hotfix.py:54,67,75:
only newer versions run, with the client's own setattr in the exec scope.
config/client.py's two rank switches select rank_service.py:29 and imp_rank.py:17
local RPC routes. Keep HTTP_REDIS enabled: MiscService:170 has no RPC branch.

MiscService:72/95/132 and :150/162 -> RedisHttpHelper:44,94,294 deliver
one PID-keyed dictionary. PlayerInfoCacheService:65–72,94 consumes the same
callback as NetRpcHelperProxy:19–40 -> imp_rpc_helper:72. Match the installed
imp_chat wire forms; chat_social._profiles always limits fields to the public
projection. MiscService:311 uses another envelope (e_c), so a profile
dictionary cannot be substituted. IdManager:46 validates PIDs and
hefu_map_consts:12,20 resolves merged hosts.

delivery_stall_main:129,154 and delivery_shop_main:341,362 use the same
ERR_OK, {} cache hit. The shop RPC already carries public base and prices.
For unknown UwsgiHelper calls, follow uwsgi_http_helper.py:69,188 (stop
before RequestData.callback). Even an empty reply can change reward labels
(cloakroom_main.py:226–235) or trigger retries (jianghu_push_service:104).
Keep a bounded count by adapter, never a URL, payload or player identifier.
"""
from hjyy.storage.friends import PROFILE_LIMIT

# These are wire signatures, not a second route registry. The current avatar
# snapshot must supply a compatible handler before a login can advertise it.
PROFILE_KEYS = {
    'query_player_info': ('pid', 'hostnum', 'callback_id'),
    'query_players_info': ('pids', 'hostnum', 'callback_id'),
    'query_players_fields_info': ('pids', 'hostnum', 'callback_id', 'fields'),
}

# MiscService:92,109,147. A paired route selects its second
# handler when fields are requested. No handler means stop before networking.
_BATCH = ('query_players_info', 'query_players_fields_info')
# source -> (positional names, local handlers, callback shape, on rejection)
OFFLINE_QUERIES = {
    'query_player_info': ('pid callback hostnum system fields', ('query_player_info',), 'profiles', 'empty'),
    'query_players_info': ('pids callback hostnum force_use_old system fields',
                           ('query_players_info',), 'profiles', 'empty'),
    'query_players_fields_info': ('pids fields callback hostnum system',
                                  ('query_players_fields_info',), 'profiles', 'empty'),
    'http_query_players_info': ('pids callback fields hostnum use_td system', _BATCH, 'profiles', 'empty'),
    'query_players_info_hostnum_pid': ('hostnum2pids fields callback use_td system',
                                       _BATCH, 'profiles', 'empty'),
    'get_players_info_by_pids': ('', (), 'e_c', 'stop'),
}
# Both HTTP helper classes are terminal by default. This is the only verified
# local cache convention, specific to the common helper, not its HTTP subclass.
_HTTP_QUERIES = {
    'UwsgiHelper': ('path data callback', (('/food_stall/', 'get_stall_info'),), 'cache', 'stop'),
    'UwsgiHttpHelper': ('path data callback force need_dump gzip', (), 'unknown', 'stop'),
}

_RANK_SWITCHES = """\
from config import client as _hjyy_cfg
_hjyy_cfg.ENABLE_RANK_UWSGI_WHOLE = False
_hjyy_cfg.ENABLE_RANK_UWSGI = False
if not hasattr(_hjyy_cfg, '_hjyy_offline_gaps'):
    _hjyy_cfg._hjyy_offline_gaps = {}
"""

_PROFILE_ADAPTER = """\
def _hjyy_profiles(misc, queries, routes, limit, gaps):
    service = misc.MiscService
    if getattr(service, '_hjyy_profiles_v7', None) == routes:
        return

    def adapter(source, spec):
        params, handlers, shape, failure = spec
        names = params.split()

        def local(self, *args, **kwargs):
            values = dict(zip(names, args))
            duplicate = any(k in values or k not in names for k in kwargs)
            values.update(kwargs)
            callback = values.get('callback')
            pending = [callback]

            def complete(data):
                # Consume before invoking user code. A failed send may already
                # have registered this callback with NetRpcHelperProxy.
                if pending:
                    return pending.pop()(data)

            def reject():
                gaps[source] = gaps.get(source, 0) + 1
                if shape == 'profiles' and failure == 'empty' and callable(callback):
                    complete({})

            if (not handlers or duplicate or len(args) > len(names)
                    or not callable(callback) or values.get('use_td')):
                return reject()
            fields = values.get('fields')
            route = handlers[-1] if fields else handlers[0]
            if route not in routes or (fields is not None and not isinstance(fields, (list, tuple))):
                return reject()
            host = values.get('hostnum', 0)
            if names[0] == 'hostnum2pids':
                groups = values.get('hostnum2pids')
                if not isinstance(groups, dict) or len(groups) != 1:
                    return reject()
                host, pids = next(iter(groups.items()))
            else:
                pids = [values.get('pid')] if names[0] == 'pid' else values.get('pids')
            if host is None and 'use_td' not in names:
                host = 0
            if (type(host) is not int or host < 0
                    or not isinstance(pids, (list, tuple, set, frozenset))
                    or not 0 < len(pids) <= limit):
                return reject()
            try:
                valid = all(pid is not None and misc.IdManager.is_valid_id(pid) for pid in pids)
                if valid:
                    host = misc.hefu_map_consts.hefu_dest(host)
            except (TypeError, ValueError, LookupError, AttributeError, OverflowError, RuntimeError):
                valid = False
            if not valid:
                return reject()
            key = routes[route][0]
            request = {key: pids[0] if key == 'pid' else list(pids)}
            if 'fields' in routes[route]:
                if fields is None:
                    return reject()
                request['fields'] = fields
            try:
                self.get_net_helper().call_server(route, callback=complete, hostnum=host, **request)
            except Exception:
                if not pending:
                    raise  # A synchronous callback ran and may itself have failed.
                return reject()
        return local

    # Replace earlier adapters outright. No captured original can re-enter HTTP.
    for source, spec in queries.items():
        if hasattr(service, source):
            setattr(service, source, adapter(source, spec))
    for marker in ('_hjyy_player_lookup_v4', '_hjyy_team_lookup_v3', '_hjyy_guild_lookup_v4',
                   '_hjyy_member_lookup_v4', '_hjyy_profiles_v5'):
        setattr(service, marker, True)
    setattr(service, '_hjyy_profiles_v7', routes)

try:
    from hexm.client.service.misc import misc_service as _hjyy_misc
except ImportError:
    pass
else:
    _hjyy_profiles(_hjyy_misc, _hjyy_queries, _hjyy_routes, _hjyy_limit, _hjyy_cfg._hjyy_offline_gaps)
"""


def _offline_queries(routes):
    return (
        f'_hjyy_routes = {dict(routes)!r}\n'
        f'_hjyy_limit = {PROFILE_LIMIT}\n'
        f'_hjyy_queries = {OFFLINE_QUERIES!r}\n'
        f'_hjyy_http_queries = {_HTTP_QUERIES!r}\n'
        + _RANK_SWITCHES + _PROFILE_ADAPTER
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

# Separate markers matter when UwsgiHttpHelper inherits UwsgiHelper.
_HTTP_INSTALL = """\
def _hjyy_install_http(cls, source, spec, gaps, guard=None):
    marker = '_hjyy_offline_v7_' + source
    if getattr(cls, marker, False):
        return
    params, reads, shape, failure = spec

    def local_post(self, *args, **kwargs):
        names = params.split()
        values = dict(zip(names, args))
        valid = len(args) <= len(names) and not any(k in values or k not in names for k in kwargs)
        values.update(kwargs)
        service, path = getattr(self, 'path', None), values.get('path')
        data, callback = values.get('data'), values.get('callback')
        if guard and guard(service, path, data, callback, values.get('force')):
            return
        if (valid and shape == 'cache' and (service, path) in reads
                and isinstance(data, dict) and callable(callback)):
            callback(0, {})
        elif failure == 'stop':
            gaps[source] = gaps.get(source, 0) + 1

    setattr(cls, 'post_to_uwsgi', local_post)
    setattr(cls, marker, True)

try:
    from hexm.common.util.uwsgi_helper import UwsgiHelper as _hjyy_common
except ImportError:
    pass
else:
    _hjyy_install_http(_hjyy_common, 'UwsgiHelper', _hjyy_http_queries['UwsgiHelper'],
                       _hjyy_cfg._hjyy_offline_gaps)

try:
    from hexm.client.util.uwsgi_http_helper import UwsgiHttpHelper as _hjyy_http
except ImportError:
    pass
else:
    _hjyy_install_http(_hjyy_http, 'UwsgiHttpHelper', _hjyy_http_queries['UwsgiHttpHelper'],
                       _hjyy_cfg._hjyy_offline_gaps, _hjyy_initial_wardrobe_write)
    if not getattr(_hjyy_http, '_hjyy_offline_v2', False):
        setattr(_hjyy_http, '_hjyy_offline_v2', True)
    if not getattr(_hjyy_http, '_hjyy_cloth_v3', False):
        setattr(_hjyy_http, '_hjyy_cloth_v3', True)
"""


def _item(routes):
    content = ''.join((_offline_queries(routes), *_NATIVE_UI, _HTTP_INSTALL))
    return dict(version=7, content=content)


RANK_HOTFIX = _item(PROFILE_KEYS)


def entries(config, routes=None):
    """Advertise only installed catalog queries with the TW callback contract."""
    if not config.catalog_items:
        return []
    if routes is None:
        from hjyy.entities.avatar_members.imp_chat import ROUTES as routes
    installed = {name: keys for name, keys in PROFILE_KEYS.items()
                 if name in routes and routes[name].requires == 'catalog'
                 and (0, keys) in routes[name].wire_signatures}
    return [_item(installed)]
