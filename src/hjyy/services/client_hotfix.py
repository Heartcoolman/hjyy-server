"""Login hotfix for the isolated TW 63.1.1.79 client. server-only draft.

net/states/hotfix.py -> Account.rpc_hotfix -> hotfix/hotfix.py:54,67,75:
only newer versions run, with the client's own setattr in the exec scope.
config/client.py's two rank switches select rank_service.py:29 and imp_rank.py:17
local RPC routes. Version 4 retains both switches and all v2/v3 guards.

10B: skill_locking_target_info:266,282,430 hides the bar pending a read.
Its :225, chat HeadComponent:397 and guild_member_panel:563 open
CommonPopPlayerInfo or its Group subclass. CommonPopPlayerInfo:788,1106
waits for another read. ArenaService:165,180 then queries arena_qiecuo.
GuildApplicantPanel:291 and GuildApplicantHandler:321 use the player cache
(:65–72 selects one or many). The old handler omits system. Guild member
lists use the multi-host API with a single local host (:159–164).

9A: float_menu.py:139 and team_action_list use misc_service.py:72. Use its
:92 server branch for those two lookups only. A global HTTP_REDIS change
would lose callbacks at :162,170. IdManager.py:46 checks the PID and
hefu_map_consts.py:12 maps merged hosts. TeamService.on_server_event:58
dispatches action/errcode. float_menu.py:286,328 and team_main.py:1153
distinguish local kick/leave (11/10) from teammate notices (2011/2010).

9B: cloth_new/cloth_main.py:338,607 forces an equip_view_plan write at
initialization. uwsgi_http_helper.py:120,175 reports an offline error to
:615, which triggers a second lookup and error at :187,196. Skip only that
initial write without claiming a successful save.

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
bypass check_enable_uwsgi), redis_http_helper.py:94,121 (get_players_info).
No local data/callback contract for these, nor for the common helper used by
cloakroom_service.py:399. Recheck open/close, reward text, red dots, login and
relogin on the isolated client. This is not a replacement for network isolation.
"""

RANK_HOTFIX = dict(version=4, content="""\
from config import client as _hjyy_cfg
_hjyy_cfg.ENABLE_RANK_UWSGI_WHOLE = False
_hjyy_cfg.ENABLE_RANK_UWSGI = False

def _hjyy_offline_reads(post, add_reads, add_cloth):
    def local_post(self, path, data=None, callback=None, force=False, need_dump=True, gzip=False):
        if (add_cloth and self.path == '/storage/' and path == 'update_one' and force
                and isinstance(data, dict) and data.get('ns') == 'equip_view_plan'
                and getattr(callback, '__name__', '') == '_on_init_save_player_data_back'):
            return None
        if add_reads and not force and (self.path, path) in (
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
    _hjyy_add_reads = not getattr(_hjyy_http, '_hjyy_offline_v2', False)
    _hjyy_add_cloth = not getattr(_hjyy_http, '_hjyy_cloth_v3', False)
    if _hjyy_add_reads or _hjyy_add_cloth:
        setattr(_hjyy_http, 'post_to_uwsgi', _hjyy_offline_reads(
            _hjyy_http.post_to_uwsgi, _hjyy_add_reads, _hjyy_add_cloth))
    if _hjyy_add_reads:
        setattr(_hjyy_http, '_hjyy_offline_v2', True)
    if _hjyy_add_cloth:
        setattr(_hjyy_http, '_hjyy_cloth_v3', True)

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

def _hjyy_applicant(system, callback):
    if system in ('guild_applicant_panel', 'guild_pull_mem'):
        return True
    if system:
        return False
    args = getattr(callback, 'args', ())
    if not isinstance(args, tuple) or len(args) != 2:
        return False
    refresh = args[1]
    owner = getattr(refresh, '__self__', None)
    return (getattr(refresh, '__name__', '') == '_refresh_scroll_view'
            and type(owner).__name__ == 'GuildApplicantHandler')

def _hjyy_player_lookup(original, ids, merged, applicant, add_team):
    def query_player_info(self, pid, callback, hostnum=0, system='', fields=None):
        local = ((add_team and system in ('float_menu', 'team_action_list'))
                 or system in ('skill_locking_target_info', 'common_pop_player_info', 'arena_qiecuo')
                 or applicant(system, callback))
        if local and pid is not None and ids.is_valid_id(pid):
            host = merged.hefu_dest(0 if hostnum is None else hostnum)
            self.get_net_helper().call_server('query_player_info', pid=pid, callback=callback, hostnum=host)
            return None
        return original(self, pid, callback, hostnum, system, fields)
    return query_player_info

def _hjyy_guild_lookup(original, applicant):
    def query_players_info(self, pids, callback, hostnum=0, force_use_old=False, system='', fields=None):
        if applicant(system, callback):
            force_use_old = True
        return original(self, pids, callback, hostnum, force_use_old, system, fields)
    return query_players_info

def _hjyy_member_lookup(original):
    def query_players_info_hostnum_pid(self, hostnum2pids, fields=None, callback=None, use_td=False, system=''):
        if (system in ('guild_member_handler', 'guild_member_detail_handler')
                and not use_td and len(hostnum2pids) == 1):
            host, pids = next(iter(hostnum2pids.items()))
            return self.get_net_helper().call_server('query_players_info', pids=pids, callback=callback, hostnum=host)
        return original(self, hostnum2pids, fields, callback, use_td, system)
    return query_players_info_hostnum_pid

try:
    from hexm.client.service.misc import misc_service as _hjyy_misc
except ImportError:
    pass
else:
    _hjyy_service = _hjyy_misc.MiscService
    if not getattr(_hjyy_service, '_hjyy_player_lookup_v4', False):
        _hjyy_add_team = not getattr(_hjyy_service, '_hjyy_team_lookup_v3', False)
        setattr(_hjyy_service, 'query_player_info', _hjyy_player_lookup(
            _hjyy_service.query_player_info, _hjyy_misc.IdManager, _hjyy_misc.hefu_map_consts,
            _hjyy_applicant, _hjyy_add_team))
        if _hjyy_add_team:
            setattr(_hjyy_service, '_hjyy_team_lookup_v3', True)
        setattr(_hjyy_service, '_hjyy_player_lookup_v4', True)
    if (hasattr(_hjyy_service, 'query_players_info')
            and not getattr(_hjyy_service, '_hjyy_guild_lookup_v4', False)):
        setattr(_hjyy_service, 'query_players_info', _hjyy_guild_lookup(
            _hjyy_service.query_players_info, _hjyy_applicant))
        setattr(_hjyy_service, '_hjyy_guild_lookup_v4', True)
    if (hasattr(_hjyy_service, 'query_players_info_hostnum_pid')
            and not getattr(_hjyy_service, '_hjyy_member_lookup_v4', False)):
        setattr(_hjyy_service, 'query_players_info_hostnum_pid', _hjyy_member_lookup(
            _hjyy_service.query_players_info_hostnum_pid))
        setattr(_hjyy_service, '_hjyy_member_lookup_v4', True)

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
""")


def entries(config):
    """Hotfix items for this server: only where the local rank routes exist."""
    return [dict(RANK_HOTFIX)] if config.catalog_items else []
