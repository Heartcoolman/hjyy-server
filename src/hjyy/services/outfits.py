"""Read-only TW appearance lookup and per-character, local try-on proposals."""
from collections.abc import Mapping, Set
from dataclasses import dataclass

from .tables import positive

# These four categories have direct hair/clothing evidence. The item subtype
# describes the source item, not an instance ID, a view number, or a suit ID.
_SUBTYPES = {1: 1, 2: 2, 6: 1, 7: 2}


class OutfitError(ValueError):
    """A stable reason without character data, resources or request payloads."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _require(ok, reason):
    if not ok:
        raise OutfitError(reason)


def _body(n):
    return type(n) is int and 0 <= n <= 3


def _numbers(row, name, check=positive):
    if name not in row:
        return ()
    values = row[name]
    _require(type(values) is tuple and values and all(map(check, values))
             and len(set(values)) == len(values), 'invalid_table')
    return values


@dataclass(frozen=True, slots=True)
class OutfitInfo:
    view_no: int
    view_type: int
    view_suit_id: tuple[int, ...]
    school_require: tuple[int, ...]
    body_require: tuple[int, ...]
    exclusion_category_id: tuple[int, ...]
    unlock_stuff_no: tuple[int, ...]
    mapped_items: tuple[int, ...]
    verified_items: tuple[int, ...]
    meshes_valid: bool
    preview_blocked: bool

    def allows(self, school, body):
        return ((not self.school_require or school in self.school_require)
                and (not self.body_require or body in self.body_require))

    def conflicts(self, other):
        return (self.view_type == other.view_type
                or self.view_type in other.exclusion_category_id
                or other.view_type in self.exclusion_category_id)


class Outfits:
    """Use one immutable TwData generation. Never load an account or grant a style."""

    def __init__(self, tw):
        self.tw = tw

    def _row(self, table, number, reason):
        _require(positive(number), reason)
        row = self.tw.rows.get(table, {}).get(number)
        _require(isinstance(row, Mapping), reason)
        return row

    def info(self, view_no):
        """Return numeric evidence for a view, including unsupported categories."""
        row = self._row('equip_views', view_no, 'unknown_view')
        slot = row.get('view_type')
        _require(positive(row.get('view_no')) and row['view_no'] == view_no
                 and positive(slot), 'invalid_table')
        category = self.tw.rows.get('cloth_classify', {}).get(slot)
        if category is not None:
            _require(isinstance(category, Mapping) and positive(category.get('category_id'))
                     and category['category_id'] == slot, 'invalid_table')
        mapping = self.tw.rows.get('equip_view_to_items', {}).get(view_no)
        if mapping is not None:
            _require(isinstance(mapping, Mapping) and positive(mapping.get('no'))
                     and mapping['no'] == view_no, 'invalid_table')
        direct = _numbers(row, 'unlock_stuff_no')
        mapped = _numbers(mapping or {}, 'unlock_stuff_no')
        # Cross-gender variants can share a broad reverse index. Neither index
        # alone proves that an item is the source of this particular appearance.
        verified = []
        for number in direct:
            if number in mapped:
                item = self.tw.rows.get('stuff_items', {}).get(number)
                if (isinstance(item, Mapping) and positive(item.get('no'))
                        and item['no'] == number):
                    verified.append(number)
        meshes = row.get('meshes')
        valid = (type(meshes) is tuple and bool(meshes)
                 and all(type(ref) is str and ref.strip() for ref in meshes))
        return OutfitInfo(
            view_no, slot, _numbers(row, 'view_suit_id'), _numbers(row, 'school_require'),
            _numbers(row, 'body_require', _body), _numbers(category or {}, 'exclusion_category_id'),
            direct, mapped, tuple(verified), valid,
            bool(row.get('forbid_yulan') or row.get('festival_only')),
        )

    def _identity(self, base):
        _require(isinstance(base, Mapping), 'invalid_base')
        school, body = base.get('school'), base.get('body_type')
        row = self._row('school_show', school, 'invalid_school')
        # M1 §2.1 maps body types 0/2 to female and 1/3 to male. The school's
        # single "sex" value must not reject a body enabled by its bodytype list.
        _require(_body(body) and body in _numbers(row, 'bodytype', _body), 'invalid_body')
        return school, body

    def suit(self, suit_id, *, base=None):
        """List members in source order. Select eligible variants only when given a base."""
        row = self._row('equip_view_suits', suit_id, 'unknown_suit')
        _require(positive(row.get('view_suit_id')) and row['view_suit_id'] == suit_id,
                 'invalid_table')
        members = _numbers(row, 'item_ids')
        styles = [self.info(number) for number in members]
        _require(styles and all(suit_id in s.view_suit_id for s in styles), 'invalid_suit')
        if base is None:
            return members
        identity = self._identity(base)
        matched = [s for s in styles if s.allows(*identity)]
        _require({s.view_type for s in matched} == {s.view_type for s in styles}, 'ineligible')
        self._compatible(matched)
        return tuple(s.view_no for s in matched)

    @staticmethod
    def _compatible(styles):
        for i, style in enumerate(styles):
            _require(not any(style.conflicts(other) for other in styles[:i]), 'slot_conflict')

    def _sources(self, base, style):
        school, body = self._identity(base)
        _require(style.view_type in _SUBTYPES, 'unsupported_slot')
        self._row('cloth_classify', style.view_type, 'missing_category')
        _require(style.allows(school, body), 'ineligible')
        _require(not style.preview_blocked and style.meshes_valid, 'unverified_preview')
        level = base.get('level', 1)
        _require(positive(level), 'invalid_level')
        result = []
        for number in style.verified_items:
            item = self._row('stuff_items', number, 'invalid_item')
            schools = _numbers(item, 'school_require')
            bodies = _numbers(item, 'body_require', _body)
            minimum = item.get('level_require', 1)
            if (positive(item.get('type')) and item['type'] == 2
                    and positive(item.get('subtype'))
                    and item['subtype'] == _SUBTYPES[style.view_type]
                    and positive(minimum) and level >= minimum
                    and (not schools or school in schools) and (not bodies or body in bodies)):
                result.append(number)
        _require(result, 'unverified_item')
        return tuple(result)

    def eligible_items(self, base, view_no):
        """Candidate source items for a lab grant. This never establishes ownership."""
        return self._sources(base, self.info(view_no))

    def _selected(self, base, owned, numbers):
        styles = []
        for number in numbers:
            style = self.info(number)
            _require(number in owned, 'locked')
            self._sources(base, style)
            styles.append(style)
        self._compatible(styles)
        return styles

    def _current(self, base, owned, worn):
        self._identity(base)
        _require(isinstance(owned, (Mapping, Set, tuple, list))
                 and all(map(positive, owned)), 'invalid_ownership')
        _require(isinstance(worn, Mapping) and len(worn) <= len(_SUBTYPES), 'invalid_worn')
        current = self._selected(base, owned, worn)
        for style in current:
            entry = worn[style.view_no]
            _require(isinstance(entry, Mapping) and entry.keys() == {'index'}
                     and positive(entry['index']) and entry['index'] == style.view_type,
                     'invalid_worn')
        return current

    def validate(self, base, owned, worn):
        """Check an existing character's local trial state before publication."""
        self._current(base, owned, worn)

    def plan(self, base, owned, worn, nos, *, take_off=False):
        """Propose a complete dress_views replacement, without touching any input.

        owned is the server's per-character set of granted view numbers. Never
        use client arguments, item numbers or a whole table as authorization.
        The public map shape and index = view_type are a local trial convention.
        """
        _require(type(take_off) is bool and type(nos) in (tuple, list)
                 and 0 < len(nos) <= len(_SUBTYPES) and all(map(positive, nos))
                 and len(set(nos)) == len(nos), 'arguments')
        current = self._current(base, owned, worn)
        requested = self._selected(base, owned, nos)
        if take_off:
            _require(all(number in worn for number in nos), 'not_worn')
            result = [s for s in current if s.view_no not in nos]
        else:
            result = [s for s in current if not any(s.conflicts(n) for n in requested)]
            result.extend(requested)
        return {style.view_no: {'index': style.view_type} for style in result}
