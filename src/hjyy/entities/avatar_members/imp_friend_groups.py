"""TW FriendService custom-group bindings."""
from hjyy.services import friend_groups
from .registry import Method

ROUTES = {
    name: Method(friend_groups.handle, (arity,), 'catalog')
    for name, arity in (
        ('friend_add_group', 1),
        ('friend_remove_group', 1),
        ('friend_enter_group', 2),
        ('friend_exit_group', 2),
        ('friend_change_group_name', 2),
        ('friend_change_groups_pos', 1),
        ('friend_edit_group', 3),
    )
}
