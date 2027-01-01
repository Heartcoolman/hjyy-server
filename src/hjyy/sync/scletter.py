"""avatar/__init__:1195, school_change_letter:26–74 and like_post:25–62.

property_flags_to adds persistence to the inherited OWN_CLIENT fields.
The active task instance key is a private replay guard, never a client field.
"""
from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

ROOT = 'scletter_data'
_OWN = PRIVATE | KEEP
_INT = Rule(int, _OWN)
_PID = Rule(bytes, _OWN)
_REPLY = Rule(dict, _OWN, children={
    'to_id': _PID, 'pid': _PID, 'pnickname': Rule(str, _OWN), 'action': _INT,
})
_POST = Rule(dict, _OWN, children={
    'ID': _PID, 'No': _INT, 'ts': _INT, 'ts_expire': _INT, 'reply_max': _INT,
    'replies': Rule(dict, _OWN, keys=(bytes,), item=_REPLY),
})
RULE = Rule(dict, _OWN, children={
    'posts': Rule(dict, _OWN, keys=(bytes,), item=_POST),
    'tid': Rule(str, SERVER | KEEP),
})
