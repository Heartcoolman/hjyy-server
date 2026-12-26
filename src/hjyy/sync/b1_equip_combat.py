"""TW 63.1.1.79, server-only draft. Only the owner gets equipment settings.

avatar/__init__:1485 and avatar/player_base:184 are scalar settings.
avatar/equips:67,70,132–136,1196–1203 declare the candidate maps, inscription,
stack counts and owner fields. No dynamic item key is a settings name.
"""
from dataclasses import replace

from .schema import Flag, Rule

OWN = Flag.OWN_CLIENT | Flag.PERSISTENT
_INT = Rule(int, OWN)
_STR = Rule(str, OWN)
META = {
    'refine_fate': _INT, 'fate_help_cnt': _INT, 'fate_help_other_cnt': _INT,
    'last_fate_ts': Rule(int, Flag.PERSISTENT), 'equip_other_help_rebuild': _STR,
}
ROOTS = {'select_target_config': _INT}
PERMISSIONS_GROUPS = {}
_KEZI = Rule(dict, OWN, children={'content': _STR, 'rule_id': _INT, 'color': _STR})


def extend(schema):
    from .equipment import BAG, WORN

    children = dict(schema.children, **ROOTS)
    base = children['base']
    children['base'] = replace(base, children={**base.children, 'auto_diamond_to_com_token': _INT})
    for name in (BAG, WORN):
        if name not in children:
            continue
        old = children[name]
        item = old.item
        plan = Rule(dict, OWN, keys=(int,), item=item.children['refine_info'])
        fields = dict(item.children, kezi=_KEZI, is_piled=_INT, pile_up_count=_INT,
                      refine_info_cand=plan, refine_info_new_cand=plan)
        children[name] = replace(old, item=replace(item, children=fields))
    return replace(schema, children=children)


def restore(data):
    data.setdefault('select_target_config', 0)
    if 'base' in data:
        data['base'].setdefault('auto_diamond_to_com_token', 1)
    return data
