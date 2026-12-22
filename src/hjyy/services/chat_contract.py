"""TW 63.1.1.79. Rebuild data/tw_social.json with inspect_tw_archive.py --social."""
from hashlib import sha256
import json
from types import MappingProxyType

from hjyy.config import ROOT

_raw = (ROOT / 'data/tw_social.json').read_bytes()
if sha256(_raw).hexdigest() != 'cdbf6f9253b133cbaac5e3e6c414e91dc253cf30a14d9506b50a613bf9902b5b':
    raise ValueError('Changed TW social evidence')
_source = json.loads(_raw)
FRIENDS = MappingProxyType(_source['friends_1'])
# FriendService.call_server_with_hostnum:207 forwards just (pid, hostnum).
# The direct-call catalog doesn't see the name passed through the local wrapper.
INDIRECT = frozenset(_source['c2s'])
# gui/consts/const.py CHAT_HISTORY_PAGE_LEN, common/consts/{chat,friend}_const[s].py
PAGE_SIZE = 20
GET_HISTORY, CHANGE_UNREAD = 1, 2
ADD_BLACKLIST, REMOVE_BLACKLIST, SET_HISTORY = 10, 11, 27
FRIEND_OK, BLACKLIST_FULL, NOT_BLOCKED, ALREADY_BLOCKED = 1, 9, 10, 11
