"""TW avatar/__init__.Properties:406 marks both equipment collections owner-only."""
from .avatar import KEEP, PRIVATE, SERVER
from . import p9_equip_deep
from .schema import Rule

BAG, WORN = 'equip_stuffs_data', 'equips_data'
# common/consts/equip_attr_consts.BASE_ATTR_LIST, in generation order.
ATTRS = tuple("""
CON STR VQI END GUA HIT HIT_RE CRI PVP_DMG_UP PVP_DMG_RE PRO_ATK_A PRO_DEF_A PRO_ATK_B
PRO_DEF_B PRO_ATK_C PRO_DEF_C PRO_ATK_D PRO_DEF_D HP_MAX MP_MAX GP_MAX P_ATK_MIN P_ATK_MAX
M_ATK_MIN M_ATK_MAX P_DEF M_DEF RATE_UP_CRI RATE_RE_CRI PRO_PEN_A PRO_PEN_B PRO_PEN_C
PRO_PEN_D PRO_PEN_E PRO_PEN_F PRO_ATK_E PRO_DEF_E PRO_ATK_F CRI_RE SPD_SLOW SPD_FAST
PRO_ATK_A_DMG_UP PRO_ATK_B_DMG_UP PRO_ATK_C_DMG_UP PRO_ATK_D_DMG_UP PRO_ATK_E_DMG_UP
PRO_ATK_A_DMG_RE PRO_ATK_B_DMG_RE PRO_ATK_C_DMG_RE PRO_ATK_D_DMG_RE PRO_ATK_E_DMG_RE
HIT_RE_RATE HIT_RATE_UP HIT_RE_RATE_UP CRI_RATE_UP CRI_RE_RATE_UP P_DMG_RATE_UP M_DMG_RATE_UP
P_DMG_RATE_RE M_DMG_RATE_RE PVP_DMG_RATE_UP PVP_DMG_RATE_RE DMG_DC DMG_WX
""".split())
_FLAGS = PRIVATE | KEEP
_REFINE = Rule(dict, _FLAGS, keys=(int,), item=Rule(list, _FLAGS, item=Rule(int, _FLAGS)))
# avatar/equips.Equip:40, avatar/stuffs.EquipStuff:424, avatar/stuff_base:14.
_ITEM = Rule(dict, _FLAGS, children={
    **p9_equip_deep.EQUIP_ITEM_CHILDREN,
    **{key: Rule(int, _FLAGS) for key in ('No', 'index', 'bind', 'durability', 'durability_max',
                                         'base_attr_initialized', 'power', 'enhance_level', 'stage',
                                         'limit_refine_count', 'limit_refine_last_ts')},
    'refine_info': _REFINE, 'refine_info_new': _REFINE,
    'diamond_info': Rule(dict, _FLAGS, keys=(int,), item=Rule(int, _FLAGS)),
    # server-only draft. Equip.diamond_info exposes only hole -> template.
    # Remember which holes consumed bound stacks without changing that RPC.
    '_diamond_bind': Rule(dict, SERVER | KEEP, keys=(int,), item=Rule(int, SERVER | KEEP)),
    'BASE_ATTR': Rule(dict, _FLAGS, children={
        **{k: Rule(int, _FLAGS) for k in ATTRS},
        **{k + '_rat': Rule(float, _FLAGS) for k in ATTRS},
    }),
    'BASE_ATTR_RATE': Rule(dict, _FLAGS, keys=(str,), item=Rule(float, _FLAGS)),
    # avatar/equips.Equip: OWN_CLIENT|PERSISTENT roll, PERSISTENT-only rates.
    'REBUILD_BASE_ATTR': Rule(dict, _FLAGS, children={
        **{k: Rule(int, _FLAGS) for k in ATTRS},
        **{k + '_rat': Rule(float, _FLAGS) for k in ATTRS},
    }),
    'REBUILD_BASE_ATTR_RATE': Rule(dict, KEEP, keys=(str,), item=Rule(float, KEEP)),
})


def roots(instance):
    return {key: Rule(dict, _FLAGS, keys=(str,), string_key=instance, item=_ITEM,
                      children=({'capacity': Rule(int, _FLAGS)} if key == BAG
                                else p9_equip_deep.EQUIPS_DATA_CHILDREN))
            for key in (BAG, WORN)}


def project(result):
    # Bag.get_item_by_ID:73 and StuffService.get_player_equipped_stuffs:754.
    for name in (BAG, WORN):
        if name not in result:
            continue
        raw = result[name]
        items = {key: dict(entry, ID=key, wc=1) for key, entry in p9_equip_deep.iter_items(raw)}
        if name == BAG:
            items.update(capacity=raw['capacity'], count=len(items))
        else:
            # Only fields present in this recipient's projected view survive.
            for key in ('fumo_slots', *p9_equip_deep.META):
                if key in raw:
                    items[key] = raw[key]
            if counts := p9_equip_deep.project_teji(raw):
                items['equip_teji_num_map'] = counts
        result[name] = items
