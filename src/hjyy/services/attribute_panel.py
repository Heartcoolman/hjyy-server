"""Owner-only TW character sheet, using the same formula inputs as growth."""
from dataclasses import dataclass, field
from functools import cache
import time

from hjyy.sync import p10_shenbing
from hjyy.sync.b1_skills_wuxue import MEMORY
from hjyy.sync.equipment import WORN
from hjyy.sync.growth import INTEGERS, STATS
from hjyy.sync.p8_xingzhen import CARDS_ROOT, ZIWEI_ROOT
from hjyy.sync.schema import View
from . import equipment, growth, title
from .formula import evaluate, graphs
from .tw_contracts import property_schema

ATTR_REQUEST = 'rpc_get_attr'
CORE_REQUEST = 'character_get_core_data'
ATTR_REPLY = 'rpc_get_attr_back'
CORE_REPLY = 'rpc_character_event'

# attr_formula_consts.PRE_ATTR_KEY:172–174, CharacterPropertyBase:1080–1099,
# CharacterPropertyHigh:1548–1560, CharacterPropertyPlus:31–47,493–503.
_BASIC = frozenset("""
HP_MAX MP_MAX P_ATK_MIN P_ATK_MAX M_ATK_MIN M_ATK_MAX PRO_ATK_F P_DEF M_DEF HIT HIT_RE
CRI CRI_RE RATE_UP_CRI RATE_RE_CRI PRO_PEN_F PVP_DMG_UP PVP_DMG_RE DMG_DC DMG_WX
""".split())
_ELEMENTS = {f'PRO_{kind}_{key}' for kind in ('ATK', 'PEN', 'DEF', 'PEN_UP') for key in 'ABCDE'}
_DETAIL = {prefix + key for prefix in ('STEADY_', 'VARI_') for key in _BASIC | _ELEMENTS}
# common/consts/consts.py:16 SCHOOL_MAX_LEN. Schools 8–10 have declared
# defaults but no corresponding damage targets in this build's player graph.
_SCHOOLS = {f'SCHOOL_{n}_DMG_{kind}' for n in range(1, 11) for kind in ('UP', 'RE')}
_DIRECT = set('XIUWEI CON STR VQI END GUA CRI_RATE_UP DMG_DC_FIRST IS_DMG_DC IS_TP_HUANJING'.split())
# avatar/attr:65 declares this owner-only rate. JumpAttr:551–558 consumes
# it on positive recovery only. It is not a score or a stored movement speed.
_DIRECT.add('QP_RECOVERY_RATE')
_FIELDS = (_BASIC - {'DMG_DC', 'DMG_WX'}) | _ELEMENTS | _DETAIL | _SCHOOLS | _DIRECT
# StuffService:402 and CharacterPropertyBase:1183–1187 use dict.get.
# ZongMenLoading:32,99–100 asks for ['XIUWEI', 'base'] but reads its name
# from local properties. Never expand that token to the owner's base record.
_OPTIONAL = ({'base'} | {'BUFF_' + k for k in _SCHOOLS}
             | {'BUFF_SP_' + k for k in ('HP_MAX', 'P_ATK_MIN', 'P_ATK_MAX',
                                          'M_ATK_MIN', 'M_ATK_MAX')})


@cache
def _declared_defaults():
    modules = property_schema()['modules']
    return {p['name']: p['default']
            for path in ('common_prop/attr', 'avatar/attr')
            for cls in modules['hexm/common/property_define/' + path + '.py']['classes']
            for p in cls['properties']
            if p['name'] in _FIELDS and type(p['default']) in (int, float)}


def _values(props, tw, keys, *, config=None):
    """Prefer committed aggregates. Evaluate only allowlisted detail and core targets."""
    if not keys:
        return {}
    now = int(time.time())
    attr = props.snapshot_root('attr', View.OWNER)
    values = {k: attr[k] for k in keys if k in attr}
    # A query is read-only. If a title lapsed since the last commit, project
    # totals and details at the same instant. The next commit prunes the title.
    if props.has_root(title.ROOT) and title.has_expired(props.snapshot_root(title.ROOT, View.OWNER), now):
        values = {k: v for k, v in values.items() if k not in INTEGERS and k not in STATS}
    # CharacterPropertyBase._deal_dongcha_wuxie:604, StuffService:401.
    # No player formula targets. Keep the activation gate for draft sources too.
    flags = keys & {'DMG_DC_FIRST', 'IS_DMG_DC'}
    steady = keys & {'STEADY_DMG_DC', 'STEADY_DMG_WX'}
    if (steady or flags) and props.snapshot_root('attr', View.STORE).get('DMG_DC_FIRST') == 1:
        values.update(dict.fromkeys(flags, 1))
        if steady and props.has_root(WORN):
            bonuses = equipment.bonuses({WORN: props.snapshot_root(WORN, View.OWNER)}, tw)
            extra = growth.panel_bonuses(props.snapshot(View.STORE), tw, config=config)
            for key in steady:
                stat = key.removeprefix('STEADY_')
                values[key] = bonuses.get(stat, 0) + extra.get(stat, 0)
    missing = keys - values.keys()
    if missing:
        targets = missing & graphs()['player']['targets'].keys()
        if targets:
            # Owner projection hides b1_acupoints and translates secret-book
            # refine IDs to display strings. Use the original stored sources
            # internally and return only the requested formula results.
            inputs = growth.formula_inputs(props.snapshot(View.STORE), tw, now=now, config=config)
            for k, value in evaluate(tw, 'player', sorted(targets), inputs).items():
                values[k] = int(value) if k in INTEGERS else float(value) if k in STATS else value
        defaults = _declared_defaults()
        values.update({k: defaults[k] for k in missing - targets if k in defaults})
    return values


# TW 63.1.1.79 CharacterPropertyLife.seek_node:1842, on_life_attr_back:1887
# writes _<key>_t. LifeAttrData:19–40 reads attr.TEMP/HUM and attr_formula,
# not the internal lock, water level and suffer flags. server-only draft.
_LIFE_FIELDS = dict(power='TILI', endur='NAILI', fate='XINGYUN', night='YEXING',
                    equip_hit='ANQI_HIT', equip_hit_def='ANQI_DEF', temp='TEMP', hum='HUM')


def life_values(props, tw):
    attr = props.snapshot_root('attr', View.OWNER)
    # formula_player.BASE_ANQI_HIT = config(anqis, hit_rate, anqi_no).
    # AnqiProp.slot_1.No identifies the equipped item. An empty slot adds
    # no base hit and must not try to read a nonexistent anqis[0].
    anqi = props.snapshot_root('anqi_data', View.OWNER) if props.has_root('anqi_data') else {}
    no = anqi.get('slot_1', {}).get('No')
    inputs = dict(ID1=1, BASE_TEMPERATURE=tw.get('life_attr_temp_config', 1)['original_tem'])
    if no in tw.rows['anqis']:
        inputs['anqi_no'] = no
    else:
        inputs['BASE_ANQI_HIT'] = 0
    # Use existing totals when available, including HUM in the NAILI
    # calculation. Unimplemented sources stay absent from the formula.
    inputs.update({k: attr[k] for k in _LIFE_FIELDS.values() if k in attr})
    missing = set(_LIFE_FIELDS.values()) - inputs.keys()
    inputs.update(evaluate(tw, 'player', missing, inputs))
    return {key: inputs[target] for key, target in _LIFE_FIELDS.items()}


def _reply(name, data):
    if name == ATTR_REQUEST:
        return ATTR_REPLY, data
    # character_const.py:25,30 and CharacterService.rpc_character_event:161–201.
    return CORE_REPLY, dict(event=17, error_code=0, data=data)


@dataclass(slots=True)
class AttributePanel:
    """A single owner's requested fields, discarded with the live connection."""
    attrs: dict = field(default_factory=dict)
    core: dict = field(default_factory=dict)
    config: object = field(default=None, kw_only=True, repr=False)

    def query(self, props, tw, name, raw):
        if name == ATTR_REQUEST:
            allowed, previous = _FIELDS | _OPTIONAL, self.attrs
            limit = len(allowed)
        elif name == CORE_REQUEST:
            # CharacterPropertyBase._get_character_prop_attrs:781–787.
            rows = tw.rows['character_core_attr'].values()
            allowed = {r['prop_name_value'] for r in rows if r.get('prop_name_value')}
            limit = len(rows)  # CHARACTER_ATK_ADD occurs twice in this table.
            previous = self.core
        else:
            return None
        if (type(raw) is not list or not 0 < len(raw) <= limit
                or any(type(key) is not bytes or not key.isascii() for key in raw)):
            return None
        keys = {key.decode('ascii') for key in raw}
        if not keys <= allowed:
            return None
        # HP_MAX also includes a max(1, ...) term outside its two components.
        # CharacterPropertyBase.get_attr_from_data:1108–1113 prefers this total.
        if {'STEADY_HP_MAX', 'VARI_HP_MAX'} <= keys:
            keys.add('HP_MAX')
        values = _values(props, tw, keys - _OPTIONAL, config=self.config)
        previous.update(values)
        return _reply(name, values)

    def updates(self, props, tw, delivery):
        """Append callbacks after this owner's AOI changes, never on the peer path."""
        if delivery.audience.view is not View.OWNER:
            return
        if not any(c.path[0] == 'attr' and (len(c.path) == 1 or c.path[1] in _FIELDS)
                   or c.path[0] in (WORN, 'secret_book', 'jingmai_data', 'title', 'character', 'zongpai',
                                    'identity', 'guild')
                   or c.path[0] in (CARDS_ROOT, ZIWEI_ROOT, MEMORY, 'bqk_data',
                                    p10_shenbing.WORN, p10_shenbing.DIAMONDS)
                   or c.path == ('base', 'level')
                   for c in delivery.delta):
            return
        values = _values(props, tw, self.attrs.keys() | self.core.keys(), config=self.config)
        old = self.attrs.get('XIUWEI')
        for request, previous in ((ATTR_REQUEST, self.attrs), (CORE_REQUEST, self.core)):
            current = {key: values[key] for key in previous}
            if current != previous:
                yield _reply(request, current)
                previous.update(current)
        # XiuweiIncreaseTip.on_loaded:46–48 and _calc_param:68–71. A zero
        # difference divides by zero and the animation only counts upwards.
        if old is not None and values['XIUWEI'] > old:
            yield 'rpc_xiuwei_increase', dict(old_xiuwei=old, new_xiuwei=values['XIUWEI'])
