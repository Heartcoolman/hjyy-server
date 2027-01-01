"""Use one monotonic clock for loopback frame receipt and gameplay sampling."""
from contextlib import contextmanager, ExitStack
from unittest.mock import patch

from hjyy.entities import player_avatar
from hjyy.gateway import session
from hjyy.services import actions


@contextmanager
def movement_clock(clock, *modules):
    with ExitStack() as stack:
        for module in (session, player_avatar, actions, *modules):
            stack.enter_context(patch.object(module, 'time', clock))
        yield
