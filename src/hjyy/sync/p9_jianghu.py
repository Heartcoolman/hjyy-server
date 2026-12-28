"""TW 63.1.1.79 NPC, world attributes and adventure properties, server-only draft.

hexm/common/property_define/avatar/npc_favor.py:86,110,245 stores entry and
daily absolute counters under the NPC pattern. npc_favor_mail.py:135 is a
persistent-only root. world_function_attr.py:13 stores named values and their
timestamps. adventure.py:17 distinguishes accepted and finally_finished.
SERVER_DRAFT_POLICY: only the owner receives our world attributes. The local
cooldown, position-edge and branch journals never project onto a client.
"""
from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

FAVOR = 'npc_favor_data'
LETTERS = 'npc_favor_mail_data'
WORLD = 'world_function'
JOURNAL = 'p9_jianghu_state'
_OWN = PRIVATE | KEEP
_HIDDEN = SERVER | KEEP


def _map(kind=int, *, key=int, flags=_OWN):
    return Rule(dict, flags, keys=(key,), item=Rule(kind, flags))


def _nested(flags):
    return Rule(dict, flags, keys=(int,), item=_map(flags=flags))


_LIMIT = Rule(dict, _OWN, children={'abs_day': Rule(int, _OWN)})
_LETTER = Rule(dict, KEEP, children={
    'eid': Rule(str, KEEP), 'sender': Rule(str, KEEP), 'etime': Rule(int, KEEP),
    'title': Rule(str, KEEP), 'content': Rule(str, KEEP), 'is_own_mail': Rule(int, KEEP),
    'info': Rule(dict, KEEP, children={'sender_npc': Rule(int, KEEP), 'npc_email_num': Rule(int, KEEP)}),
})
_FAVOR = Rule(dict, _OWN, children={
    **{name: Rule(int, _OWN) for name in ('favor', 'favor_record', 'abs_day')},
    'like_items': Rule(dict, _OWN, keys=(int,), item=_LIMIT),
    'common_item': _LIMIT,
})
ROOTS = {
    FAVOR: Rule(dict, _OWN, children={
        'favors': Rule(dict, _OWN, keys=(int,), item=_FAVOR),
        'ts_refresh_day': Rule(int, _OWN),
        'collection': _map(),
        'adventure_branch_tasks': Rule(dict, _OWN, keys=(int,), item=Rule(list, _OWN, item=Rule(int, _OWN))),
        'collection_ui_ts': Rule(int, _OWN),
    }),
    LETTERS: Rule(dict, KEEP, children={
        'like_mail': _nested(_HIDDEN),
        'like_reward': _nested(KEEP),
        'like_reply': Rule(dict, _HIDDEN, children={'counts': _map(flags=_HIDDEN)}),
        'npc_mail_box': Rule(dict, KEEP, keys=(int,), item=Rule(dict, KEEP, keys=(str,), item=_LETTER)),
        'ts_refresh': Rule(int, _HIDDEN),
    }),
    WORLD: Rule(dict, _OWN, children={
        'attr': _map(float, key=str),
        'reset_ts': _map(key=str),
    }),
    JOURNAL: Rule(dict, _HIDDEN, children={
        'trigger_until': _map(float, flags=_HIDDEN),
        'process_until': _map(float, flags=_HIDDEN),
        'npc_attributes': Rule(dict, _HIDDEN, keys=(int,), item=_map(float, key=str, flags=_HIDDEN)),
        'npc_times': Rule(dict, _HIDDEN, keys=(int,), item=_map(key=str, flags=_HIDDEN)),
        'mail_collection': _nested(_HIDDEN),
        'world_mail': _map(flags=_HIDDEN),
        'world_reward_day': _map(flags=_HIDDEN),
        'world_reward_count': _map(flags=_HIDDEN),
        'outgoing': _map(flags=_HIDDEN),
        'last_gift': Rule(dict, _HIDDEN, children={
            'key': Rule(str, _HIDDEN),
            'pattern': Rule(int, _HIDDEN),
            'count': Rule(int, _HIDDEN),
            'ts': Rule(int, _HIDDEN),
        }),
        'choice': _map(flags=_HIDDEN),
        'trap': Rule(int, _HIDDEN),
        'scene': Rule(int, _HIDDEN),
        'regions': _map(flags=_HIDDEN),
        'local_npcs': Rule(dict, _HIDDEN, keys=(int,), item=Rule(dict, _HIDDEN, children={
            k: Rule(int, _HIDDEN) for k in ('scene', 'function', 'expires', 'button_effect')
        })),
    }),
}
ADVENTURE_CHILDREN = {name: _map() for name in ('finally_finished', 'group_happened', 'last_trig_time')}
PERMISSIONS_GROUPS = {
    FAVOR: ('avatar/npc_favor.NpcFavorProp',),
    LETTERS: ('avatar/npc_favor_mail.NpcFavorMailProp',),
    WORLD: ('avatar/world_function_attr.WorldFunctionAttr',),
    'adventure': ('avatar/adventure.AdventureProp',),
}


def restore(data):
    """No eager writes. Legacy checkpoints need neither an empty prompt nor an inbox."""
    return data
