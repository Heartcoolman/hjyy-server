"""SyncMainPlayer.start_local_move:42 and stop_local_move:51."""
from hjyy.services import story_navigation as navigation
from .registry import Method


ROUTES = {
    navigation.START: Method(navigation.local_move, (0,), 'catalog', ('space_id',)),
    navigation.STOP: Method(navigation.local_move, (0,), 'catalog', ('pos', 'b')),
}
