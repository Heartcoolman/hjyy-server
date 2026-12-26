"""TW 63.1.1.79 personal and group contact events. server-only draft."""
from hjyy.services import p11_contacts as contacts
from .registry import Method


# chat_group_service.create_group:252 and :267 send different arities.
# The anonymous variant is out of scope and explicitly rejected.
ROUTES = {k: Method(contacts.handle, shape, 'catalog') for k, shape in (
    ('group_chat_create_group', (4, 5)), ('group_chat_invite_someone', (3,)),
    ('group_chat_confirm_invite', (2,)), ('group_chat_get_group_info', (1,)),
    ('group_chat_get_latest_history', (1,)), ('group_chat_set_member_extra', (2,)),
    ('group_chat_set_name', (2,)), ('group_chat_sync_last_read_seq', (1,)),
    ('group_chat_transfer_group', (2,)), ('group_chat_kick_someone', (2,)),
    ('group_chat_leave_group', (1,)), ('chat_group_dismiss', (1,)),
    ('rpc_special_follow_set_do_not_disturb', (1,)),
    ('rpc_special_follow_follow_someone', (4,)),
    ('rpc_special_follow_cancel_follow', (2,)),
    ('rpc_special_follow_set_public_status', (4,)),
    ('rpc_special_follow_set_remark', (2,)),
    ('rpc_special_follow_forbid_follow_me', (2,)),
    ('rpc_special_follow_cancel_forbid_follow_me', (2,)),
    ('rpc_friend_set_top_id', (2,)), ('rpc_friend_remove_top_id', (1,)),
    ('rpc_chat_voice_switch', (1,)), ('rpc_jieyuan_enter_dead', (0,)))}
