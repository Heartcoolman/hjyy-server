"""Inventory and cosmetic operations for the isolated Python simulator."""
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from hjyy.config import ROOT
from hjyy.sync.avatar import AVATAR, WARDROBE
from hjyy.sync.schema import View
from .tables import Tables, positive, unique

DEFAULT = ROOT / 'tests/fixtures/wardrobe.json'
SLOTS = {'outfit': 1, 'hair': 2, 'accessory': 3}
ARITY = {'grant': 2, 'consume': 2, 'unlock': 1, 'wear': 1, 'off': 1,
         'dye': 2, 'weapon': 1, 'reset': 0}

EQUIP = AVATAR.children['equip_views']
BAG = AVATAR.children['normal_stuffs_data']


class WardrobeError(ValueError):
    """Short domain reason. Never include an inventory or appearance payload."""


def _require(ok, reason):
    if not ok:
        raise WardrobeError(reason)


def _rows(rows, *fields):
    _require(type(rows) is list and rows, 'table_rows')
    seen = set()
    for row in rows:
        _require(type(row) is dict and row.keys() == {'id', *fields}, 'table_fields')
        key = row['id']
        _require(positive(key) and key not in seen, 'table_id')
        seen.add(key)
        yield key, row


@dataclass(frozen=True, slots=True)
class Style:
    slot: int
    ticket: int
    colors: frozenset[int]


@dataclass(frozen=True, slots=True)
class Wardrobe:
    capacity: int
    items: Mapping[int, int]
    views: Mapping[int, Style]
    colors: Mapping[int, tuple[int, ...]]
    test_only = True

    @classmethod
    def load(cls, path=DEFAULT, *, tables=None):
        doc = json.loads(Path(path).read_text(encoding='utf8'), object_pairs_hook=unique)
        return cls.from_document(doc, tables=tables or Tables.load())

    @classmethod
    def from_document(cls, doc, *, tables):
        _require(type(doc) is dict and doc.keys() == {
            'version', 'test_only', 'bag', 'items', 'colors', 'views'
        } and type(doc['version']) is int and doc['version'] == 1
            and doc['test_only'] is True, 'table_version')
        bag = doc['bag']
        _require(type(bag) is dict and bag.keys() == {'kind', 'capacity'}
                 and type(bag['kind']) is int and bag['kind'] == 2
                 and positive(bag['capacity']) and bag['capacity'] <= 1000, 'bag_rule')
        # Honor the existing training item's limit without duplicating its definition.
        items = {k: row['max_stack'] for k, row in tables.rows['items'].items()
                 if row.get('test_only') is True}
        for key, row in _rows(doc['items'], 'max_stack'):
            _require(key not in tables.rows['items'] and positive(row['max_stack']), 'item')
            items[key] = row['max_stack']
        colors = {}
        for key, row in _rows(doc['colors'], 'rgb'):
            rgb = row['rgb']
            _require(type(rgb) is list and len(rgb) == 3
                     and all(type(v) is int and 0 <= v <= 255 for v in rgb), 'rgb')
            colors[key] = tuple(rgb)
        views = {}
        for key, row in _rows(doc['views'], 'slot', 'ticket', 'colors'):
            slot, ticket, palette = row['slot'], row['ticket'], row['colors']
            _require(type(slot) is str and slot in SLOTS, 'slot')
            _require(positive(ticket) and ticket in items, 'ticket')
            _require(type(palette) is list and all(positive(c) and c in colors for c in palette)
                     and len(set(palette)) == len(palette), 'palette')
            views[key] = Style(SLOTS[slot], ticket, frozenset(palette))
        return cls(bag['capacity'], MappingProxyType(items), MappingProxyType(views),
                   MappingProxyType(colors))

    def _check(self, bag, equip, private, *, restore=False):
        try:
            BAG.validate(bag)
            EQUIP.validate(equip)
            WARDROBE.validate(private)
        except ValueError:
            raise WardrobeError('state_schema') from None
        _require(private.keys() == WARDROBE.children.keys() and 'hide_weapon' in equip,
                 'missing_field')
        used = set()
        _require(private['next_id'] > 0, 'next_id')
        for instance, row in bag.items():
            if type(instance) is int:
                _require(0 < instance < private['next_id'], 'instance_id')
            else:
                _require(instance, 'instance_id')
            index = row.get('index', 0)
            _require(1 <= index <= self.capacity and index not in used, 'bag_index')
            used.add(index)
            limit = self.items.get(row.get('No'), 0)
            _require(0 < row.get('wrap_count', 0) <= limit, 'stack')
        unlocked = private['unlocked']
        for number, color in unlocked.items():
            _require(number in self.views and (color == 0 or color in self.views[number].colors),
                     'invalid_unlock')
        worn = set()
        for number, entry in equip.get('dress_views', {}).items():
            _require(number in unlocked, 'locked')
            slot = self.views[number].slot
            _require(entry.get('index') == slot and slot not in worn, 'worn_slot')
            worn.add(slot)
            expected = list(self.colors.get(unlocked[number], ()))
            if restore:
                entry.setdefault('dyeing_color', expected)
            _require(entry.get('dyeing_color') == expected, 'dye_mismatch')

    def validate(self, data):
        if 'wardrobe' in data:
            self._check(data.get('normal_stuffs_data'), data.get('equip_views'), data['wardrobe'])

    def restore(self, data):
        """Rebuild transient colors from a checked checkpoint before publishing it."""
        if 'wardrobe' in data:
            equip = deepcopy(data.get('equip_views'))
            self._check(data.get('normal_stuffs_data'), equip, data['wardrobe'], restore=True)
            data['equip_views'] = equip

    def public(self, data):
        self.validate(data)
        return {'equip_views': EQUIP.project(data.get('equip_views'), View.OBSERVER)}

    def preview(self, data, action, *args):
        projected = data.copy()
        self.apply(projected, action, *args)
        return self.public(projected)

    def apply(self, data, action, *args):
        """Commit just the three managed roots, only after the whole operation succeeds."""
        _require(type(action) is str and ARITY.get(action) == len(args)
                 and all(type(n) is int for n in args), 'arguments')
        bag = deepcopy(data.get('normal_stuffs_data'))
        equip = deepcopy(data.get('equip_views'))
        _require(type(bag) is dict and type(equip) is dict and 'hide_weapon' in equip,
                 'missing_field')
        if 'wardrobe' in data:
            private = deepcopy(data['wardrobe'])
        else:
            _require(not equip.get('dress_views'), 'unmanaged_outfit')
            next_id = max((k for k in bag if type(k) is int), default=0) + 1
            private = dict(next_id=next_id, original_hide_weapon=equip['hide_weapon'],
                           had_dress_views='dress_views' in equip, unlocked={})
        self._check(bag, equip, private)
        if action == 'grant':
            self._grant(bag, private, *args)
        elif action == 'consume':
            self._consume(bag, *args)
        elif action == 'weapon':
            _require(args[0] in (0, 1), 'visibility')
            equip['hide_weapon'] = bool(args[0])
        elif action == 'reset':
            equip['hide_weapon'] = private['original_hide_weapon']
            if 'dress_views' in equip:
                equip['dress_views'].clear()
        else:
            self._style(bag, equip, private['unlocked'], action, *args)
        if not private['had_dress_views'] and not equip.get('dress_views'):
            equip.pop('dress_views', None)
        self._check(bag, equip, private)
        data.update(normal_stuffs_data=bag, equip_views=equip, wardrobe=private)

    def _grant(self, bag, private, number, count):
        _require(number in self.items and positive(count), 'invalid_grant')
        limit = self.items[number]
        used = set()
        for row in sorted(bag.values(), key=lambda item: item['index']):
            used.add(row['index'])
            if row['No'] == number:
                added = min(count, limit - row['wrap_count'])
                row['wrap_count'] += added
                count -= added
                if not count:
                    return
        _require(count <= (self.capacity - len(used)) * limit, 'bag_full')
        for slot in range(1, self.capacity + 1):
            if slot not in used:
                added = min(count, limit)
                bag[private['next_id']] = dict(No=number, index=slot, wrap_count=added)
                private['next_id'] += 1
                count -= added
                if not count:
                    return

    @staticmethod
    def _consume(bag, instance, count):
        _require(instance in bag and positive(count) and count <= bag[instance]['wrap_count'],
                 'invalid_consume')
        bag[instance]['wrap_count'] -= count
        if not bag[instance]['wrap_count']:
            del bag[instance]

    def _style(self, bag, equip, unlocked, action, number, color=None):
        _require(number in self.views, 'unknown_view')
        style = self.views[number]
        if action == 'unlock':
            _require(number not in unlocked, 'already_unlocked')
            ticket = min((k for k, item in bag.items() if item['No'] == style.ticket),
                         key=lambda k: bag[k]['index'], default=None)
            _require(ticket is not None, 'missing_ticket')
            self._consume(bag, ticket, 1)
            unlocked[number] = 0
            return
        _require(number in unlocked, 'locked')
        dress = equip.setdefault('dress_views', {})
        if action == 'off':
            _require(number in dress, 'not_worn')
            del dress[number]
            return
        if action == 'dye':
            _require(color in style.colors, 'invalid_color')
            unlocked[number] = color
            if number not in dress:
                return
        else:
            for other, entry in tuple(dress.items()):
                if entry['index'] == style.slot:
                    del dress[other]
        rgb = self.colors.get(unlocked[number], ())
        dress[number] = dict(index=style.slot, dyeing_color=list(rgb))
