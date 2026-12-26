"""帮派频道 audience filter. server-only draft.

Evidence (63.1.1.79): common/consts/chat_consts.py GUILD_CHANNEL = 5 and
channel_str_list, whose fifth entry is 'guild' (next to 'world' and 'space').

Membership is read from the database for every message, so leaving or being
kicked isolates a character immediately, before any property refresh. Main
control adds the 'guild' channel to services/chat.py: call ``audience`` before
routing, refuse the message when the sender is not in it, and pass only those
peers on. No guild chat history is stored.
"""
from hjyy.storage import guild as store

CHANNEL = 'guild'
CHANNEL_ID = 5


def same_guild(db, sender, recipients, expected=None):
    """Raw character ids among ``recipients`` in the sender's guild, sender
    included. Empty when the sender has no guild. Run through ``db.chat``."""
    member = store.membership(db, sender)
    if member is None or (expected is not None and member[0] != expected):
        return frozenset()
    members = set(store.member_ids(db, member[0]))
    return frozenset(pid for pid in recipients if pid in members)


async def audience(world, sender, peers, expected=None):
    """Filter the {raw id: peer} map used by Chat.submit."""
    allowed = await world.app.db.chat(same_guild, sender, tuple(peers), expected)
    return {pid: peer for pid, peer in peers.items() if pid in allowed}
