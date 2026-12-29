"""TW sync_consts.py events on an actor's current scene incarnation."""
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
from functools import cache
from itertools import count

from .tw_contracts import sync_events

# A viewer owns a cursor per actor. The sequence orders hits and deaths across
# multiple actors in one frame. It never goes on the wire.
_order = count(1)


@cache
def _flags():
    return {row['id']: frozenset(row['flags'].split('|')) for row in sync_events().values()}


@dataclass(frozen=True, slots=True)
class Event:
    serial: int
    number: int
    data: object
    owner: bool
    observers: bool

    def frame(self, viewer, source):
        # SyncBase.__do_sync:259 passes data[0] to the worker. The optional
        # second element is arbitration, even when the payload itself is a list.
        data = [self.data]
        if source.kind == 'Avatar':
            # avatar_members/imp_sync.py:12 looks up the source by its wire ID.
            return viewer.rpc('sync_by_id', source.wire_id, self.number, data)
        # monster.py:61 and battle_npc.py:79 receive their own rpc_sync.
        return source.rpc('rpc_sync', self.number, data)


class SyncStream:
    """Retain a bounded replay window only for already subscribed viewers."""
    __slots__ = ('events', 'cursor', '_lost_owner', '_lost_observer')

    def __init__(self):
        self.events = deque(maxlen=64)
        self.cursor = self._lost_owner = self._lost_observer = 0

    @property
    def discarded(self):
        return max(self._lost_owner, self._lost_observer)

    def emit(self, kind, number, data, owner, observers):
        if type(number) is not int or number not in _flags():
            raise ValueError('Unknown TW sync event')
        flags = _flags()[number]
        if kind == 'Avatar':
            owner = owner and bool(flags & {'FLAG_ALL', 'FLAG_PLAYER_MAIN'})
            observers = observers and bool(flags & {'FLAG_ALL', 'FLAG_PLAYER_OTHER'})
        elif kind in ('Monster', 'BattleNpc'):
            owner = False
            target = 'FLAG_MONSTER' if kind == 'Monster' else 'FLAG_BATTLE_NPC'
            observers = observers and bool(flags & {'FLAG_ALL', target})
        else:
            raise ValueError('Unsupported TW sync entity')
        if not (owner or observers):
            raise ValueError('Incompatible TW sync recipient')
        event = Event(next(_order), number, deepcopy(data), owner, observers)
        if len(self.events) == self.events.maxlen:
            oldest = self.events[0]
            if oldest.owner:
                self._lost_owner = oldest.serial
            if oldest.observers:
                self._lost_observer = oldest.serial
        self.events.append(event)
        self.cursor = event.serial

    def since(self, cursor, *, own):
        if cursor < (self._lost_owner if own else self._lost_observer):
            # A lost combat/death event cannot be reconstructed from a later
            # position. Disconnect just this viewer and let it rejoin cleanly.
            raise ConnectionError('TW sync delivery fell behind')
        return (event for event in self.events
                if event.serial > cursor and (event.owner if own else event.observers))
