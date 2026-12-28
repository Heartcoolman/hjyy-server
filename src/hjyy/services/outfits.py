"""TW appearance eligibility, use and wear on detached character state. server-only draft."""
from collections.abc import Mapping, Set
from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

from hjyy.sync.schema import View
from . import p9_equip_deep
from .tables import positive
from .task_items import NORMAL_BAG, item_entries

# Hair, clothing and weapon appearances are linked by both item indices. The subtype
# describes the source item, not an instance ID, a view number, or a suit ID.
# cloth_classify[9,10,11,12,20]; attach_view:365–368 looks up accessory_id.
_ATTACHMENTS = (9, 10, 11, 12, 20)
# cloth_utility._ClothTypeData groups these under 悠游. EquipService:636
# still indexes each worn view by its own view_type, not the menu category.
_YOUYOU = (15, 17, 18, 19, 26)
_EFFECTS = {13: 11, 16: 16, **dict.fromkeys(_YOUYOU, 15)}
_SUBTYPES = {1: 1, 2: 2, 4: 3, 6: 1, 7: 2, **dict.fromkeys(_ATTACHMENTS, 5), **_EFFECTS}
ITEM_SUBTYPES = frozenset((*_SUBTYPES.values(), 21))

# TW 63.1.1.79 only, server-only draft. client_in_audit rechecks these
# *wearable* rows against resource.repository and ShaderCache/____.binx.
# attach_info.accesscory_model_id -> model[30614,30839..30842] and
# equip_views[10047].foot_duck_model{,_faster} -> model[7280..7285].
_MISSING_MODELS = frozenset({4249, 4443, 4444, 4445, 4446, 10047})
# A missing shader on even one body variant can affect another viewer.
# PBR_Billboard and PBR_Crystal overlap. 1952 also references PBR_SilkEffect.
_MISSING_BILLBOARD = frozenset({
    1960, 1969, 1991, 1992, 2008, 2014, 2089, 2090, 2091, 2092, 2112, 4462, 4575,
})
_MISSING_CRYSTAL = frozenset({
    1559, 1736, 1737, 1757, 1758, 1767, 1773, 1774, 1841, 1842, 1844, 1900, 1901,
    1904, 1908, 1909, 1910, 1911, 1915, 1916, 1917, 1925, 1926, 1927, 1928, 1949,
    1950, 1951, 1952, 1954, 1961, 1962, 1963, 1968, 1969, 1974, 1975, 1976, 1977,
    1978, 1979, 1989, 2000, 2007, 2008, 2089, 2090, 2091, 2092, 4115, 4186, 4189,
    4208, 4209, 4210, 4211, 4219, 4226, 4227, 4228, 4250, 4251, 4252, 4393, 4418,
    4427, 4428, 4459, 4460, 4463, 4477, 4478, 4479, 4480, 4482, 4488, 4489, 4530,
    4531, 4640, 4757, 4762, 4763,
})
# view_effect_handler:508 model_effect_id[_body] -> model_effect.
# equip_function_handler:605 canying_graph_id (10004/7/8) is independent.
_MISSING_MODEL_EFFECTS = frozenset({
    1643, 1744, 10019, 10023, 10024, 10025, 10026, 10028, 10029, 10030,
    10032, 10034, 10035, 10036, 10037, 10038, 10039, 10044, 10048,
})
# anim_cue_handler:836-856 effect_jy/yg (including collections) -> effects.
_MISSING_FOOT_EFFECTS = frozenset({10027, 10031, 10033, 10040, 10043, 10046, 10049})
# cloth_main_view:382-383,605-612 theme_iworld + .bin.
_MISSING_THEMES = frozenset({1742, 1777, 1896, 1919, 1920, 1964, 2011, 2012})
UNAVAILABLE_VIEWS = (_MISSING_MODELS | _MISSING_BILLBOARD | _MISSING_CRYSTAL
                     | _MISSING_MODEL_EFFECTS | _MISSING_FOOT_EFFECTS | _MISSING_THEMES)


def view_safe(tw, view_id):
    """Resource veto only. Ownership, body, source and expiry still apply."""
    return (positive(view_id) and view_id not in UNAVAILABLE_VIEWS
            and tw.rows['equip_views'].get(view_id, {}).get('view_no') == view_id)


def repair_unsafe_outfits(data, tw):
    """Detach only known hazardous selections before restore and the first snapshot."""
    from . import dyeing
    equip = data.get('equip_views', {})
    changed = dyeing.repair_selection(tw, data)
    # Checkpoints key both maps by view number. Only snapshot.outfit_fields
    # converts dress_views to the public slot -> view mapping.
    for field in ('dress_views', 'dress_pos'):
        slots = equip.get(field, {})
        for no in slots.keys() & UNAVAILABLE_VIEWS:
            if no in tw.rows['equip_views']:
                del slots[no]
                changed = True
    return changed


def is_outfit_item(item):
    # stuff_items[209004] shares subtype 11 with themes, but is a conversion
    # material (button 114) without a view. It can be sold in stacks.
    return (item.get('type') == 2 and item.get('subtype') in ITEM_SUBTYPES
            and (item['subtype'] != 11 or item.get('meshes') is not None))


def item_view(row, school, body):
    # common/misc.get_view_no_by_stuff_no:4005–4021 stops at the FIRST match.
    for field, selector in (('shape_meshes_list', body), ('meshes_list', school)):
        match = next((no for key, no in row.get(field, ()) if key == selector), None)
        if match:
            return match
    return row.get('meshes')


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
    """Use one immutable TwData generation for all eligibility checks."""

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

    def _headwear(self, base, style, school, body):
        # cloth_utility_const.Cloth_Type_ss_ts=24. The 20 two-position
        # variants have no direct unlock_stuff_no or cloth_classify row.
        # Match equip_view_to_items both ways against the item's actual shape.
        row = self.tw.rows['equip_views'][style.view_no]
        attachment = self._row('attach_info', row.get('accessory_id'), 'unsupported_slot')
        self._row('attach_info', attachment.get('multi_state_id'), 'unsupported_slot')
        _require(style.allows(school, body), 'ineligible')
        sources = []
        for number in style.mapped_items:
            item = self._row('stuff_items', number, 'invalid_item')
            if (item.get('type') == 2 and item.get('subtype') == 21 and item.get('unlock_mode') == 2
                    and item.get('level_require', 1) <= base.get('level', 1)
                    and dict(item.get('shape_meshes_list', ())).get(body) == style.view_no
                    and not item.get('school_require') and not item.get('body_require')):
                sources.append(number)
        _require(sources and not style.preview_blocked, 'unverified_item')
        return tuple(sources)

    def _sources(self, base, style, owned=None):
        school, body = self._identity(base)
        if style.view_type == 24:
            return self._headwear(base, style, school, body)
        _require(style.view_type in _SUBTYPES, 'unsupported_slot')
        category = 15 if style.view_type in _YOUYOU else style.view_type
        self._row('cloth_classify', category, 'missing_category')
        _require(style.allows(school, body), 'ineligible')
        row = self.tw.rows['equip_views'][style.view_no]
        if style.view_type in _ATTACHMENTS:
            self._row('attach_info', row.get('accessory_id'), 'unsupported_slot')
        # 3061/3306 TW equip_views rows (incl. mall_items_view 110-113) omit meshes
        # and unlock_stuff_no while keeping equip_view_to_items + stuff_items.meshes.
        # 武宗侠影 (10004/10007/10008) disables preview, but has a real
        # canying_graph_id and an explicit item pair. Never admit festival-only rows.
        shadow = style.view_type == 19 and row.get('canying_graph_id') and not row.get('festival_only')
        _require((not style.preview_blocked or shadow) and ('meshes' not in row or style.meshes_valid),
                 'unverified_preview')
        level = base.get('level', 1)
        _require(positive(level), 'invalid_level')
        # cloth_upgrade[root].cloth_id must refer back to the precise upgraded
        # view. Its parent is a prerequisite, never a direct item grant.
        parent = row.get('update_id')
        if positive(parent) and isinstance(owned, Mapping) and owned.get(parent) == -1:
            upgrades = self.tw.rows.get('cloth_upgrade', {}).get(parent, {})
            root = self.info(parent)
            if (root.view_type == style.view_type and style.view_no in upgrades.get('cloth_id', ())
                    and row.get('if_upgrade') and not self.tw.get('equip_views', parent).get('update_id')):
                return self._sources(base, root)
        candidates = style.mapped_items if 'unlock_stuff_no' not in row else style.verified_items
        result = []
        for number in candidates:
            item = self._row('stuff_items', number, 'invalid_item')
            resolved = item_view(item, school, body)
            schools = _numbers(item, 'school_require')
            bodies = _numbers(item, 'body_require', _body)
            minimum = item.get('level_require', 1)
            if style.view_type in _EFFECTS:
                # The reverse index alone cannot grant a different variant.
                if (resolved != style.view_no or row.get('belong_viewtype', category) != category
                        or item.get('click_button_config') not in (1, 1611)):
                    continue
            if (positive(item.get('type')) and item['type'] == 2
                    and positive(item.get('subtype'))
                    and item['subtype'] == _SUBTYPES[style.view_type]
                    and ('unlock_stuff_no' in row or resolved == style.view_no)
                    and positive(minimum) and level >= minimum
                    and (not schools or school in schools) and (not bodies or body in bodies)):
                result.append(number)
        _require(result, 'unverified_item')
        return tuple(result)

    def eligible_items(self, base, view_no):
        """Candidate source items for a lab grant. This never establishes ownership."""
        style = self.info(view_no)
        _require(view_safe(self.tw, view_no), 'unsafe_resource')
        return self._sources(base, style)

    def owned_sources(self, base, view_no, owned):
        """Verify existing rights, including cloth_upgrade parents, without authorizing wear."""
        _require(view_no in owned, 'locked')
        return self._sources(base, self.info(view_no), owned)

    def _selected(self, base, owned, numbers):
        styles = []
        for number in numbers:
            style = self.info(number)
            _require(number in owned, 'locked')
            _require(view_safe(self.tw, number), 'unsafe_resource')
            self._sources(base, style, owned)
            styles.append(style)
        self._compatible(styles)
        return styles

    def _current(self, base, owned, worn):
        self._identity(base)
        _require(isinstance(owned, (Mapping, Set, tuple, list))
                 and all(map(positive, owned)), 'invalid_ownership')
        _require(isinstance(worn, Mapping) and len(worn) <= len(_SUBTYPES) + 1, 'invalid_worn')
        links = {no for no in worn if positive(no) and p9_equip_deep.is_mingzhui_view(self.tw, no)}
        _require(len(links) <= 1 and len(worn) - len(links) <= len(_SUBTYPES), 'invalid_worn')
        for no in links:
            index = self.tw.get('mingzhui_misc', 1)['mingzhui_view_type']
            _require(no not in owned and worn[no] == {'index': index}, 'invalid_worn')
        current = self._selected(base, owned, (no for no in worn if no not in links))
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
        The internal index records view_type. snapshot.outfit_fields handles the wire.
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
        updated = {style.view_no: {'index': style.view_type} for style in result}
        updated.update((no, dict(entry)) for no, entry in worn.items()
                       if p9_equip_deep.is_mingzhui_view(self.tw, no))
        return updated

    def validate_live(self, state):
        equip = state['equip_views']
        _require({'has_views', 'dress_pos', 'dress_views'} <= equip.keys(), 'invalid_wardrobe')
        owned = equip['has_views']
        for no, end in owned.items():
            _require(type(end) is int and (end == -1 or end > 1), 'invalid_deadline')
            # Old grants must remain valid even when unsafe to render.
            sources = self.owned_sources(state['base'], no, owned)
            if self.tw.get('equip_views', no)['view_type'] in _EFFECTS:
                # A timed-only effect (e.g. 10014) cannot turn permanent on restore.
                mode = 2 if end == -1 else 1
                _require(any(self.tw.rows['stuff_items'][item].get('unlock_mode') == mode
                             for item in sources), 'invalid_deadline')
        from . import b3_collect_look, dyeing
        dyeing.validate(self.tw, state)
        self.validate(state['base'], owned, self.slots(state))
        for no, item in equip['dress_views'].items():
            if p9_equip_deep.is_mingzhui_view(self.tw, no):
                _require(p9_equip_deep.mingzhui_view(state, self.tw) == no, 'invalid_projection')
            plan = equip.get('dyeing', {}).get(no)
            public = dyeing.projection(self.tw, state['base'], no, plan)
            public.update(b3_collect_look.public_view(equip, no))
            _require(item == dict(index=item['index'], **public), 'invalid_projection')
        for no, pos in equip['dress_pos'].items():
            _require(no in owned and self.info(no).view_type == 24
                     and type(pos) is int and pos in (0, 1), 'invalid_attachment')

    @staticmethod
    def slots(state):
        return {no: {'index': item['index']}
                for no, item in state['equip_views']['dress_views'].items()}

    def restore_live(self, state, now):
        from . import dyeing
        equip = state['equip_views']
        if not {'has_views', 'dress_views', 'dress_pos'}.intersection(equip):
            equip.update(has_views={}, dress_views={}, dress_pos={})
        if any(k in equip for k in ('dyeing', 'hair_dyeing', 'attach_offset')):
            dyeing.refresh(self.tw, state)
        self.validate_live(state)
        for no, end in tuple(equip['has_views'].items()):
            if end != -1 and end <= now:
                equip['has_views'].pop(no)
                equip['dress_views'].pop(no, None)
                equip['dress_pos'].pop(no, None)
                equip.get('dyeing', {}).pop(no, None)

    async def expire(self, world, player, now):
        """Called with the character lock. Persist the removal before broadcasting."""
        equip = player.actor.properties.snapshot_root('equip_views', View.OWNER)
        if not any(end != -1 and end <= now for end in equip['has_views'].values()):
            return

        def remove(state):
            self.restore_live(state, now)
            return b'expire'

        receipt = await world.change_locked(player, uuid4().hex, remove)
        await world.app.db.delivered(receipt)

    def preflight(self, state, source, now):
        """misc:3998, cloth_utility:2835 and equip_service:567,636,882.

        The mall and inventory must resolve exactly the same item, entitlement
        and public slot. Never equip or change an existing right during a quote.
        """
        row = self._row('stuff_items', source, 'unknown_item')
        school, body = self._identity(state['base'])
        # common/misc.py:get_view_no_by_stuff_no:3998, in this precedence.
        no = item_view(row, school, body)
        _require(no is not None, 'ineligible')
        # Some retired weapons (e.g. stuff_items[203087].meshes=364)
        # have no corresponding equip_views row. Never consume their stack.
        _require(no in self.tw.rows['equip_views'], 'missing_item_view')
        _require(source in self.eligible_items(state['base'], no), 'unverified_item')
        owned = state['equip_views']['has_views']
        # cloth_utility.get_stuff_unlock_time:2835 and cloth_util.get_left_time:393.
        # No shared pool, extension, freeze or replacement of an existing right.
        _require(no not in owned, 'already_unlocked')
        mode = row.get('unlock_mode')
        if mode == 2:
            end = -1
        else:
            style = self.tw.rows['equip_views'][no]
            days = row.get('add_time_num')
            # cloth_util:393 and cloth_utility:1727 only read the shared clock
            # for sentinel 1 plus is_independent. The monthly shop fashions
            # (105–149) use add_time_num, one verified view per stack unit.
            direct = (not style.get('is_show') and not any(
                k in style for k in ('show_time', 'vanish_time', 'channel', 'if_upgrade')))
            timed_weapon = (direct and style['view_type'] == 4 and row.get('meshes') == no
                            and 'view_suit_id' not in style)
            timed_fashion = direct and style['view_type'] in (6, 7, *_ATTACHMENTS)
            # cloth_utility.get_stuff_unlock_time:2835: mode 1 uses days.
            # E.g. 215038/9/40 all grant 10014, for 180/90/60 days respectively.
            timed_effect = style['view_type'] in _EFFECTS and row.get('meshes') == no
            _require(mode == 1 and positive(days)
                     and (style.get('is_independent') == 1 or timed_weapon or timed_fashion or timed_effect),
                     'unsupported_duration')
            end = now + days * 86400
        return no, end

    def check_purchase(self, state, source, count, now):
        from hjyy.sync.snapshot import outfit_fields
        from . import dyeing

        trial = dict(state, equip_views=deepcopy(state.get('equip_views', {})))
        self.restore_live(trial, now)
        no, end = self.preflight(trial, source, now)
        # No supported extension or duplicate activation. Check outstanding
        # stacks too, including another item that grants this same body variant.
        _require(count == 1, 'duplicate_view')
        sources = self.eligible_items(state['base'], no)
        school, body = self._identity(state['base'])
        for _, stack in item_entries(state[NORMAL_BAG]):
            if stack.get('No') in sources:
                other = self.tw.get('stuff_items', stack['No'])
                _require(item_view(other, school, body) != no, 'duplicate_view')
        equip = trial['equip_views']
        equip['has_views'][no] = end
        equip['dress_views'] = self.plan(trial['base'], equip['has_views'], self.slots(trial), [no])
        dyeing.refresh(self.tw, trial)
        self.validate_live(trial)
        public = outfit_fields({'equip_views': equip})['equip_views']
        slot = str(self.info(no).view_type)
        _require(public['dress_views'].get(slot) == no and public[str(no)]['No'] == no,
                 'invalid_projection')

    def unlock(self, state, key, now):
        """StuffService.use_stuff(ID) selects one stack unit, never a client No."""
        bag = state[NORMAL_BAG]
        _require(type(key) is str and key in bag and key != 'capacity', 'not_owned')
        item = bag[key]
        no, end = self.preflight(state, item['No'], now)
        if item['wrap_count'] == 1:
            del bag[key]
        else:
            item['wrap_count'] -= 1
        state['equip_views']['has_views'][no] = end
        return no
