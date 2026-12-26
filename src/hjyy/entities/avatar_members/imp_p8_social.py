"""P8-D social routes: mentor (师徒) and jieyi (结义), TW 63.1.1.79.

Both services own their C2S lists in ARITY and dispatch by name:
- p8_mentor: 23 required mentor routes plus 6 companion routes taken from the
  same TW client call sites (mentor_service.py / imp_mentor*.py).
- p8_jieyi: 22 jieyi routes plus the 9 jieyi_recruit_new_* routes.
All names are C2S calls sampled in data/rpc_names.json; Method signatures use
the sampled positional arity and requires='catalog' like the other P8 modules.

mentor_pull_recruitment is already declared by imp_local_queries (the offline
realm answers it with an empty recruitment list), and Registry rejects a
second declaration as an ambiguous avatar method. p8_mentor keeps the full
handler for direct dispatch, but this module leaves that one route to
imp_local_queries so the registry stays conflict-free.
"""
from hjyy.services import p8_jieyi, p8_mentor
from .registry import Method

# Owned by imp_local_queries; re-declaring it makes Registry ambiguous.
_EXISTING = frozenset({'mentor_pull_recruitment'})


async def _mentor(session, name, args):
    await p8_mentor.handle(session, name, args)


async def _jieyi(session, name, args):
    await p8_jieyi.handle(session, name, args)


ROUTES = {
    **{name: Method(_mentor, (arity,), 'catalog')
       for name, arity in p8_mentor.ARITY.items() if name not in _EXISTING},
    **{name: Method(_jieyi, (arity,), 'catalog')
       for name, arity in p8_jieyi.ARITY.items()},
}
