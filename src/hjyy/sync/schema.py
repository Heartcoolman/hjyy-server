"""Typed field rules. Unlisted fields never acquire visibility from a parent."""
from dataclasses import dataclass, field
from enum import Enum, IntFlag
import math
import re
from types import MappingProxyType
from typing import Mapping


class View(Enum):
    OWNER = 'owner'
    OBSERVER = 'observer'
    STORE = 'store'


class Flag(IntFlag):
    MANUAL = 0
    SERVER_ONLY = 1
    OWN_CLIENT = 2
    ALL_CLIENTS = 4
    PERSISTENT = 8
    SOUL_NEED = 4096
    HOMEWORLD_NEED = 16384


NETWORK = Flag.SERVER_ONLY | Flag.OWN_CLIENT | Flag.ALL_CLIENTS
SUPPORTED = NETWORK | Flag.PERSISTENT | Flag.SOUL_NEED | Flag.HOMEWORLD_NEED
KEY_TYPES = (int, str, bytes)
SCALARS = (*KEY_TYPES, float, bool)
MAX_DEPTH = 32


def check_scalar(value):
    if type(value) not in SCALARS:
        raise ValueError('Expected an offline scalar')
    if type(value) is int and not -(1 << 63) <= value < 1 << 63:
        raise ValueError('Outside int64 range')
    if type(value) is float and not math.isfinite(value):
        raise ValueError('Non-finite value')
    if type(value) is str:
        value.encode('utf8')


@dataclass(frozen=True, slots=True)
class Rule:
    kind: type
    flags: Flag = Flag.SERVER_ONLY
    children: Mapping[str, 'Rule'] = field(default_factory=dict)
    item: 'Rule | None' = None
    keys: tuple[type, ...] = ()
    nullable: bool = False
    string_key: re.Pattern | None = None

    def __post_init__(self):
        if self.kind not in (*SCALARS, dict, list) or not isinstance(self.flags, Flag):
            raise ValueError('Unsupported type or flags')
        if int(self.flags) & ~int(SUPPORTED) or (self.flags & NETWORK).bit_count() > 1:
            raise ValueError('Unresolved or conflicting visibility flags')
        if self.kind is dict:
            if (self.item is None) != (not self.keys) or any(t not in KEY_TYPES for t in self.keys):
                raise ValueError('A dynamic map needs an item and declared key types')
            # Mixed containers, e.g. StuffsBagBase, must reserve a disjoint
            # namespace for instance IDs. Never treat a misspelled field as an ID.
            if self.string_key is not None:
                if (str not in self.keys or not isinstance(self.string_key, re.Pattern)
                        or type(self.string_key.pattern) is not str
                        or any(self.string_key.fullmatch(k) for k in self.children)):
                    raise ValueError('Ambiguous named field or invalid string key pattern')
            elif str in self.keys and self.children:
                raise ValueError('Separate string-key maps from named fields')
        elif (self.string_key is not None or self.children or self.keys
              or (self.kind is list) != (self.item is not None)):
            raise ValueError('Invalid container declaration')
        if self.item is not None and not isinstance(self.item, Rule):
            raise ValueError('Invalid item schema')
        for name, child in self.children.items():
            if not isinstance(name, str) or not isinstance(child, Rule):
                raise ValueError('Expected named field rules')
        if self.kind is list and self.allows(View.STORE) and not self.item.allows(View.STORE):
            raise ValueError('A stored list needs persistent items')
        for node in (*self.children.values(), self.item):
            if node is not None and node.allows(View.STORE) and not self.allows(View.STORE):
                raise ValueError('Persistent descendant has a non-persistent parent')
        object.__setattr__(self, 'children', MappingProxyType(dict(self.children)))
        object.__setattr__(self, 'keys', tuple(self.keys))

    def allows(self, view):
        if view is View.STORE:
            return bool(self.flags & Flag.PERSISTENT)
        if view is View.OWNER:
            return bool(self.flags & (Flag.OWN_CLIENT | Flag.ALL_CLIENTS))
        if view is View.OBSERVER:
            return bool(self.flags & Flag.ALL_CLIENTS)
        raise ValueError('Unknown recipient')

    def child(self, key):
        if type(key) not in KEY_TYPES:
            raise ValueError('Unsupported dictionary key')
        check_scalar(key)
        if key in self.children:
            return self.children[key]
        if type(key) in self.keys:
            if type(key) is str and self.string_key is not None and not self.string_key.fullmatch(key):
                raise ValueError('Unexpected instance ID')
            return self.item
        raise ValueError(f'Undeclared property or key type: {key!r}')

    def validate(self, value, depth=0):
        if depth > MAX_DEPTH:
            raise ValueError('Property nesting limit')
        if self.nullable and value is None:
            return
        if type(value) is not self.kind:
            raise ValueError(f'Expected {self.kind.__name__}, got {type(value).__name__}')
        if self.kind is dict:
            for key, child in value.items():
                self.child(key).validate(child, depth + 1)
        elif self.kind is list:
            for child in value:
                self.item.validate(child, depth + 1)
        else:
            check_scalar(value)

    def _visible(self, value, view):
        if value is None or self.kind in SCALARS:
            return value
        if self.kind is list:
            if not self.item.allows(view):
                return []
            return [self.item._visible(v, view) for v in value]
        result = {}
        for key, child in value.items():
            rule = self.child(key)
            if rule.allows(view) and (rule.kind is not list or rule.item.allows(view)):
                result[key] = rule._visible(child, view)
        return result

    def project(self, state, view):
        self.validate(state)
        if self.kind is not dict or self.nullable:
            raise ValueError('Expected a non-null document root')
        return self._visible(state, view) if self.allows(view) else {}


class ItemBag(Rule):
    """common/container/item.py:38–40. Project the key without migrating saved items."""

    def _visible(self, value, view):
        result = super()._visible(value, view)
        if view is View.OWNER:
            for key, entry in result.items():
                if key not in self.children:
                    entry['ID'] = key
        return result
