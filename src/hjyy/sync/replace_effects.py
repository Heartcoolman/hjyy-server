"""TW 63.1.1.79 skill effects. server-only draft.

avatar/__init__:892 and other_avatar/__init__:239 expose a public container.
Only other_avatar/replace_effect:26–28 is public. avatar/replace_effect:16–78
keeps both inventories private and the creation timestamp server-only.
"""
import re

from .avatar import KEEP, PRIVATE, PUBLIC, SERVER
from .schema import Rule

ROOT = 'replace_effect'
_OWNER = PRIVATE | KEEP
_PUBLIC = PUBLIC | KEEP
_NUMBER = Rule(int, _OWNER)
_ITEM = {'ID': _NUMBER, 'expire_ts': _NUMBER}
RULE = Rule(dict, _PUBLIC, children={
    'equip_no': Rule(int, _PUBLIC),
    'fly_no': Rule(int, _PUBLIC),
    'effects': Rule(dict, _PUBLIC, keys=(str,), string_key=re.compile('[0-9]+'), item=Rule(int, _PUBLIC)),
    'bag': Rule(dict, _OWNER, keys=(int,), item=Rule(dict, _OWNER, children={
        **_ITEM, 'ts': Rule(int, SERVER | KEEP)})),
    'freeze_bag': Rule(dict, _OWNER, keys=(int,), item=Rule(dict, _OWNER, children={
        **_ITEM, 'freeze_ts': _NUMBER})),
})
