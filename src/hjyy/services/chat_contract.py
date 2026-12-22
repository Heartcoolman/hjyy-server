"""TW 63.1.1.79. Rebuild data/tw_social.json with inspect_tw_archive.py --social."""
from hashlib import sha256
import json
from types import MappingProxyType

from hjyy.config import ROOT

_raw = (ROOT / 'data/tw_social.json').read_bytes()
if sha256(_raw).hexdigest() != '3f333694e4a188099464d4bdd5eff2e4485ec6ab1abadf66b4418de2b325b926':
    raise ValueError('Changed TW social evidence')
_source = json.loads(_raw)
FRIENDS = MappingProxyType(_source['friends_1'])
JINGMAI_PLANS = tuple(_source['jingmai']['plans'])
# FriendService.call_server_with_hostnum:207 forwards just (pid, hostnum).
# The direct-call catalog doesn't see the name passed through the local wrapper.
INDIRECT = frozenset(_source['c2s'])
# gui/consts/const.py CHAT_HISTORY_PAGE_LEN, common/consts/{chat,friend}_const[s].py
PAGE_SIZE = 20
GET_HISTORY, CHANGE_UNREAD, SEND_MESSAGE = 1, 2, 3
# text_msg (HD/bin_table/index110#0). Rejections use real localized tips.
SEND_ERRORS = MappingProxyType(dict(blocked=112072, unknown_target=308023,
                                   invalid_target=308023, rate_limited=116056))
ADD_BLACKLIST, REMOVE_BLACKLIST, SET_HISTORY = 10, 11, 27
FRIEND_OK, BLACKLIST_FULL, NOT_BLOCKED, ALREADY_BLOCKED = 1, 9, 10, 11
# common/consts/friend_consts.py and friend_recommend_consts.py
REQUEST, ADD, ADDED, REMOVE, REMOVED, LOGIN, LOGOUT = 3, 4, 5, 6, 7, 8, 9
INIT, RECOMMEND, DISMISS, REQUESTED, FIND = 12, 17, 26, 28, 32
FRIEND_FULL, ALREADY_FRIEND, OTHER_FULL, NOT_FRIEND = 3, 5, 6, 7
WRONG_PARAMS, OTHER_BLOCKED, SELF = 16, 17, 19
TOO_FREQUENT, SAME_TARGET, CROSS_SERVER, LOW_LEVEL = 116054, 116055, 108856, 152891
MAX_RECOMMEND, QUERY_LOGIN_SPAN = 20, 604800
BODY_TYPE_GENDER = (0, 1, 0, 1)  # common/misc.py:3082, consts.BODY_TYPE_GENDER
