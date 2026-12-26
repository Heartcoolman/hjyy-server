"""Internal deltas, not wire operation numbers. Lists are replaced as one value."""
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum

from .schema import KEY_TYPES, View


type Path = tuple[str | int | bytes, ...]


class Op(Enum):
    SET = 'set'
    DELETE = 'delete'
    CLEAR = 'clear'


@dataclass(frozen=True, slots=True)
class Change:
    op: Op
    path: Path
    value: object = None


def changes(old: dict, new: dict, prefix: Path = ()):
    """Compute unique paths from the final state, regardless of intermediate writes."""
    for key in old:
        if key not in new:
            yield Change(Op.DELETE, prefix + (key,))
    for key, value in new.items():
        path = prefix + (key,)
        if key not in old or type(old[key]) is not type(value):
            yield Change(Op.SET, path, deepcopy(value))
        elif old[key] == value:
            continue
        elif isinstance(value, (dict, list)) and not value:
            yield Change(Op.CLEAR, path)
        elif isinstance(value, dict):
            yield from changes(old[key], value, path)
        else:
            yield Change(Op.SET, path, deepcopy(value))


def apply(state: dict, delta: tuple[Change, ...]) -> dict:
    """Replay a validated internal batch without changing the input on failure."""
    result = deepcopy(state)
    for change in delta:
        if not change.path or any(type(k) not in KEY_TYPES for k in change.path):
            raise ValueError('Invalid property path')
        target = result
        for key in change.path[:-1]:
            if not isinstance(target.get(key), dict):
                raise ValueError('Missing property parent')
            target = target[key]
        key = change.path[-1]
        if change.op is Op.SET:
            target[key] = deepcopy(change.value)
        elif key not in target:
            raise ValueError('Operation needs an existing field')
        elif change.op is Op.DELETE:
            del target[key]
        elif change.op is Op.CLEAR and isinstance(target[key], (list, dict)):
            target[key].clear()
        else:
            raise ValueError('Invalid operation')
    return result


@dataclass(frozen=True, slots=True)
class Audience:
    session: str
    space_epoch: int
    observer_guid: int
    target_guid: int
    generation: int

    def __post_init__(self):
        if not isinstance(self.session, str) or not self.session:
            raise ValueError('Missing session')
        for n in (self.observer_guid, self.target_guid, self.space_epoch, self.generation):
            if type(n) is not int or not 0 < n < (1 << 64):
                raise ValueError('Invalid audience identifier')

    @property
    def view(self):
        return View.OWNER if self.observer_guid == self.target_guid else View.OBSERVER


@dataclass(frozen=True, slots=True)
class Delivery:
    audience: Audience
    schema_version: int
    base_revision: int | None
    revision: int
    serial: int
    snapshot: dict | None
    delta: tuple[Change, ...] = ()

    def replay(self, audience, schema_version, revision, state):
        if audience != self.audience or schema_version != self.schema_version:
            raise ValueError('Different entity, session, instance or schema')
        if self.snapshot is not None:
            if self.base_revision is not None or self.delta:
                raise ValueError('Mixed snapshot and delta')
            if revision is not None and revision > self.revision:
                raise ValueError('Stale snapshot')
            return deepcopy(self.snapshot)
        if self.base_revision != revision or revision is None or revision >= self.revision:
            raise ValueError('Missing or stale baseline')
        return apply(state, self.delta)
