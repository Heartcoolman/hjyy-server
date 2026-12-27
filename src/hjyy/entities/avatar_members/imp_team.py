"""Local team RPCs from TW TeamHandler, TeamInviteHandler and SimpleAreaMap."""
from hjyy.services.team_actions import handle
from hjyy.services.team_contract import CALLS
from .registry import Method

ROUTES = {name: Method(handle, arity if isinstance(arity, tuple) else (arity,), 'catalog')
          for name, (arity, _) in CALLS.items()}
