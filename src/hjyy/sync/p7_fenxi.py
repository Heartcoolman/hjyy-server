"""Owner property root for 万里长歌分线 (TW 63.1.1.79). server-only draft.

``hexm/common/property_define/avatar/fenxi_main_line.py`` declares every field
below as OWN_CLIENT|PERSISTENT (flag 10):
- FenXiProp: version, selected_npc, in_main_line, story_bag (NPCStoryLineBag).
- NPCStoryLine: npc_no, cur_task, state (default STATE_LOCK = 0).

The client reads only ``npc_no``, ``cur_task`` and ``state`` per role line
(service/fenxi_task/fenxi_task_service.py get_role_select_info and
npc_task_state_info). The chapter cursor and the finished lists are kept
beside them as SERVER_ONLY|PERSISTENT: they persist in the checkpoint but are
never projected to the client, whose NPCStoryLine class has no such fields.

The merged live schema must include ``ROOTS``; services/fenxi.py uses
``defaults()`` as the state.setdefault fallback.
"""
from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

ROOT = 'fenxi_main_line'
FENXI_VERSION = 1
NPC_NOT_SELECTED = 0

_OWN = PRIVATE | KEEP
_HIDDEN = SERVER | KEEP

_LINE = Rule(dict, _OWN, children={
    'npc_no': Rule(int, _OWN),
    'cur_task': Rule(int, _OWN),
    'state': Rule(int, _OWN),
    'cur_chapter': Rule(int, _HIDDEN),
    'finished_chapters': Rule(list, _HIDDEN, item=Rule(int, _HIDDEN)),
    'finished_tasks': Rule(list, _HIDDEN, item=Rule(int, _HIDDEN)),
})

ROOTS = {
    ROOT: Rule(dict, _OWN, children={
        'version': Rule(int, _OWN),
        'selected_npc': Rule(int, _OWN),
        'in_main_line': Rule(int, _OWN),
        'story_bag': Rule(dict, _OWN, keys=(int,), item=_LINE),
    }),
}


def defaults():
    return {'version': FENXI_VERSION, 'selected_npc': NPC_NOT_SELECTED,
            'in_main_line': 0, 'story_bag': {}}


def initialize(data, tw=None):
    """Add missing root fields in place. Never rewrites stored progress.

    With the TW tables available the six role lines are created as well, so a
    fresh character has role 1 (npc_unlock_task 0) already unlockable.
    """
    root = data.setdefault(ROOT, {})
    for name, value in defaults().items():
        root.setdefault(name, type(value)() if type(value) in (dict, list) else value)
    if tw is not None:
        from hjyy.services import fenxi
        fenxi.ensure(data, tw)
