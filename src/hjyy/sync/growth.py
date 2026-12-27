"""63.1.1.79 avatar/attr, common_prop/attr_base and avatar/skill_item."""
from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Rule, View
from .mobility import SPEEDS

INTEGERS = ('HP_MAX', 'MP_MAX', 'GP_MAX', 'QINGGONG_VALUE', 'XIUWEI')
STATS = tuple("""
CON STR VQI END GUA P_ATK_MIN P_ATK_MAX M_ATK_MIN M_ATK_MAX P_DEF M_DEF
HIT HIT_RE CRI CRI_RE HIT_RE_RATE HIT_RATE_UP HIT_RE_RATE_UP CRI_RATE_UP CRI_RE_RATE_UP
RATE_UP_CRI RATE_RE_CRI DIR_HP_DMG DIR_HP_RED PCT_MAXHP PCT_CURHP PRO_ATK_F PRO_PEN_F
PVP_DMG_UP PVP_DMG_RE RATE_UP_FINAL RATE_RE_FINAL QP_RECOVERY_RATE
""".split()) + tuple(f'PRO_{key}_{k}' for key in ('ATK', 'DEF', 'PEN') for k in 'ABCDE')

# Both schemas persist the same fields. Only a catalog server exposes combat vitality.
ATTRS = {
    # common_prop/attr.py:159. This activation is saved, never an AOI field.
    'DMG_DC_FIRST': Rule(int, KEEP),
    **{name: Rule(int, PRIVATE | KEEP) for name in (*INTEGERS, 'HP', 'MP', 'GP', 'SCHOOL_RES')},
    **{name: Rule(float, PRIVATE | KEEP) for name in STATS},
}
_INTEGRAL_VITALS = ('HP', 'HP_MAX', 'QINGGONG_VALUE')
PUBLIC_VITALS = _INTEGRAL_VITALS + tuple(k for k, v in SPEEDS.items() if v.allows(View.OBSERVER))


class _PublicAttrs(Rule):
    __slots__ = ()

    def _visible(self, value, view):
        result = super()._visible(value, view)
        # Existing peer contract snapshots expose only the three integral vitals.
        if view is View.OBSERVER:
            result.pop('SCHOOL_RES', None)
        return result


PUBLIC_ATTRS = _PublicAttrs(dict, PUBLIC | KEEP, children={
    **ATTRS, **{name: Rule(int, PUBLIC | KEEP) for name in _INTEGRAL_VITALS},
    'SCHOOL_RES': Rule(int, PUBLIC | KEEP), **SPEEDS,
})
SKILLS = Rule(dict, PRIVATE | KEEP, children={
    'slot': Rule(list, PRIVATE | KEEP, item=Rule(int, PRIVATE | KEEP)),
}, keys=(int,), item=Rule(dict, PRIVATE | KEEP, children={
    'skill_id': Rule(int, PRIVATE | KEEP), 'cd': Rule(float, PRIVATE | KEEP),
    '_level': Rule(int, PRIVATE | KEEP), 'exp': Rule(int, PRIVATE | KEEP),
}))
