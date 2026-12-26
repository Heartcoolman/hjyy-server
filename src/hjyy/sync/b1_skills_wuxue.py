"""63.1.1.79, common/property_define/avatar. Owner-only, server-only draft.

__init__:871,1630 & memory_wuxue:18–21, anqi:24–27,99, skill_item:145–150,
player_base:137–138 and secretbook_decompose_float:44–51 (per-stack bind).
AcupointService:18 reads acupoint_data but the Avatar root is absent in
tw_property_schema_full. Keep the AcupointItem:22–23 fields server-side.
"""
from dataclasses import replace

from .avatar import KEEP, PRIVATE, SERVER
from .daily import bound_bag
from .schema import Flag, Rule, View

MEMORY = 'memory_wuxue'
ACU = 'b1_acupoints'
POINTS = {24: 'secret_book_point_zhen', 26: 'secret_book_point_fan'}
OWN = PRIVATE | KEEP
LOCAL = SERVER | KEEP
_INT = Rule(int, OWN)
_LEVELS = Rule(dict, OWN, keys=(int,), item=_INT)
ROOTS = {
    MEMORY: Rule(dict, OWN | Flag.SOUL_NEED, children={
        'stage': _INT, 'teach_stage': _INT, 'slots': _LEVELS,
        'wuxue_level': Rule(dict, OWN, keys=(int,), item=_LEVELS),
    }),
    ACU: Rule(dict, LOCAL, keys=(int,), item=Rule(dict, LOCAL, children={
        'is_unlocked': Rule(int, LOCAL), 'level': Rule(int, LOCAL),
    })),
}
PERMISSIONS_GROUPS = {
    MEMORY: ('avatar/memory_wuxue.MemoryWuxue',),
    'anqi_data': ('other_avatar/anqi.AnqiProp', 'avatar/anqi.AnqiProp'),
}


# TW attr_name_consts[item_prop_n].prop_name_en for all 3 secret_book_refine
# modes. The existing checkpoint format is pairs of integers. The owner's
# client expects name/value pairs (secret_book_refine:133–140,266–269).
REFINE_NAMES = {1: 'CON', 2: 'STR', 3: 'VQI'}


class _RefineAttrs(Rule):
    __slots__ = ()

    def validate(self, value, depth=0):
        super().validate(value, depth)
        if len(value) % 2 or any(k not in REFINE_NAMES for k in value[::2]):
            raise ValueError('Invalid secret book attributes')

    def _visible(self, value, view):
        if view is View.OWNER:
            return [REFINE_NAMES[n] if i % 2 == 0 else n for i, n in enumerate(value)]
        return super()._visible(value, view)


def extend(schema):
    children = dict(schema.children, **ROOTS)
    base = children['base']
    children['base'] = replace(base, children={**base.children, **dict.fromkeys(POINTS.values(), _INT)})
    anqi = children['anqi_data']
    slot = Rule(dict, OWN, children={'No': _INT, 'ID': Rule(str, OWN), '_start_ts': _INT})
    children['anqi_data'] = replace(anqi, children={**anqi.children, 'slot_1': slot})
    skills = children['skills']
    fields = {f'intensify_{key}_{i}': _INT for key in ('level', 'exp') for i in range(3)}
    children['skills'] = replace(skills, item=replace(
        skills.item, children={**skills.item.children, **fields}))
    books = children['secret_book']
    attrs = _RefineAttrs(list, OWN, item=_INT)
    children['secret_book'] = replace(books, item=replace(books.item, children={
        **books.item.children, 'refine_attr': attrs, 'temp_refine_attr': attrs}))
    children['secret_book_stuffs_data'] = bound_bag(children['secret_book_stuffs_data'])
    return replace(schema, children=children)


def restore(data):
    memory = data.setdefault(MEMORY, {})
    memory.setdefault('stage', 1)
    memory.setdefault('teach_stage', 0)
    memory.setdefault('slots', {})
    memory.setdefault('wuxue_level', {})
    data.setdefault(ACU, {})
    if 'base' in data:
        for name in POINTS.values():
            data['base'].setdefault(name, 0)
    return data
