"""TW com.hjyy.clx 63.1.1.79 铭兵 / 奉天玉 (神兵、祭甲 / 龙栖石). server-only draft.

avatar/__init__.py:499,502,506,1412 declares four owner/persistent roots.
stuffs.py:1118,1339,1402,1406,1412,1980,2184 defines the nested bags,
diamond references, holes and selected skills. The P8-F bag remains the sole
definition of dragon_diamond_stuffs_data. lsy_duazao_record.py:33,110 reads
maps, not integers, from forge_history. credit_page.py:133 reads reputation.score.
container/item.py:29,38,60 reads No, ID and wc, outside the Property declarations.
ArtifactCultivate.refresh_ui:140 reads enhance_info[k].initial_weight/now_weight.
SERVER_DRAFT_POLICY: counters for refunds and the day boundary stay server-only.
The worn item has Item getters plus the UI-only enhance_info extension, so its
non-Property fields are checked here rather than in the direct-member allowlist.
"""
import re

from . import p8_r3
from .avatar import KEEP, PRIVATE, PUBLIC, SERVER
from .schema import Rule, View

BAG = 'shenbing_stuffs_data'
WORN = 'shenbing_data'
DIAMONDS = p8_r3.ROOT
REPUTATION = 'reputation'
OWNER = PRIVATE | KEEP
HIDDEN = SERVER | KEEP
INSTANCE = re.compile('[0-9a-f]{24}')
_INT = Rule(int, OWNER)
_STR = Rule(str, OWNER)
_INTS = Rule(dict, OWNER, keys=(int,), item=_INT)
_HOLE = Rule(dict, OWNER, children={'d_id': _STR, 'hole_type': _INT})
_GROWTH = Rule(dict, OWNER, children={
    'initial_weight': Rule(float, OWNER), 'now_weight': Rule(float, OWNER),
    'spent': Rule(int, HIDDEN), 'spent_bound': Rule(int, HIDDEN),
})

# The checkpoint loader walks a list by its item type before restore() runs.
# Preserve P8-F's original int list verbatim, even in checkpoints containing
# [7]. Keep new records separately, projecting *only* typed records to RecordItem.
DRAGON_DIAMOND_CHILDREN = {
    '_forge_records': Rule(list, HIDDEN, item=Rule(dict, HIDDEN, children={
        'diamond_no': Rule(int, HIDDEN), 'refine_no': Rule(int, HIDDEN),
        'skill_no': Rule(int, HIDDEN)})),
    '_last_forge_ts': Rule(int, HIDDEN),
}

# avatar/__init__.py:1176 and activity_info.ActivatiyInfo:36 (dynamic Base).
# ArtifactForgeService.judge_can_buy:660 / get_has_bought:679 read integer
# gift indices from activity_info.shenbing_gift with an empty default. Create
# the child only on first receipt, preserving all unrelated activity keys.
ACTIVITY_CHILDREN = {
    'shenbing_gift': Rule(dict, OWNER, keys=(int,), item=Rule(dict, OWNER, children={
        'ts_last_refresh': _INT, 'fetch_count': _INT})),
}


class _GemBag(Rule):
    def _visible(self, value, view):
        result = super()._visible(value, view)
        if view is View.OWNER:
            result['forge_history'] = [dict(row) for row in value.get('_forge_records', ())]
        return result


def extend_diamonds(rule):
    """Compose the P8-F root in place of a second declaration of that root."""
    return _GemBag(rule.kind, rule.flags, keys=rule.keys, string_key=rule.string_key,
                   children={**rule.children, **DRAGON_DIAMOND_CHILDREN}, item=rule.item)


DIAMOND_ITEM = p8_r3.DRAGON_DIAMOND_STUFFS.item
_BASE = {key: field for key, field in DIAMOND_ITEM.children.items()
         if key not in ('diamond_skill', 'refine_info', 'own_skills',
                        'enhance_level', 'enhance_progress')}
_ARTIFACT = {
    **_BASE,
    'shenbing_view_param1': Rule(list, OWNER, item=_INT),
    'shenbing_view_param2': _INT,
    'shenbing_view_param3': _INT,
    'dragon_diamonds_info': Rule(dict, OWNER, keys=(int,), item=_HOLE),
    'dragon_diamonds': Rule(dict, OWNER, keys=(str,), string_key=INSTANCE, item=DIAMOND_ITEM),
    'initiative_skill': _INT,
    'enhance_info': Rule(dict, OWNER, keys=(int,), item=_GROWTH),
    'prob_list': Rule(dict, OWNER, keys=(int,), item=_INTS),
    'prob_list_new': Rule(dict, OWNER, keys=(int,), item=_INTS),
    'baozhu_no': _INTS, 'baozhu_no_new': _INTS, 'baodi_times': _INTS,
}
ARTIFACT_ITEM = Rule(dict, OWNER, children=_ARTIFACT)
ROOTS = {
    BAG: Rule(dict, OWNER, keys=(str,), string_key=INSTANCE, item=ARTIFACT_ITEM,
              children={'capacity': _INT, 'passive_skill_map': _INTS, 'initiative_skill': _INT}),
    WORN: Rule(dict, OWNER, children={**_ARTIFACT, 'ID': _STR}),
    REPUTATION: Rule(dict, OWNER, children={
        'score': Rule(int, PUBLIC | KEEP), 'operating_score': _INT,
        'last_refresh_ts': Rule(int, KEEP), 'last_reward_ts': Rule(int, KEEP)}),
}
PERMISSIONS_GROUPS = {
    BAG: ('avatar/stuffs.ShenbingStuffs', 'avatar/stuffs.StuffsBagBase'),
    REPUTATION: ('other_avatar/reputation.ReputationData', 'avatar/reputation.ReputationData'),
}


def restore_gem(item):
    """stuffs.DragonDiamondStuff:1118 and stuff_base.StuffBase:14.

    P8-F checkpoints can omit Property defaults. Never roll a missing affix
    or turn a material in the same bag into a socketable item.
    """
    if item.get('refine_info'):
        item.setdefault('bind', 0)
        item.setdefault('diamond_skill', 0)
        item.setdefault('enhance_level', 0)
        item.setdefault('enhance_progress', 0)
        item.setdefault('own_skills', {})
    return item


def restore(data):
    """Fill missing fields only. P8-F used 0 for an uninitialized bag."""
    p8_r3.restore(data)
    for root in (BAG, DIAMONDS):
        bag = data.setdefault(root, {})
        if bag.get('capacity', 0) == 0:
            # stuff_consts.BAG_CONF_SHENBING/DRAGON_DIAMOND -> stuff_config[29/30].
            bag['capacity'] = 50
    data[DIAMONDS].setdefault('_forge_records', [])
    data[BAG].setdefault('passive_skill_map', {})
    data[BAG].setdefault('initiative_skill', 0)
    data.setdefault(WORN, {})
    for _, item in entries(data[DIAMONDS]):
        restore_gem(item)
    for artifact in (data[WORN], *(item for _, item in entries(data[BAG]))):
        for gem in artifact.get('dragon_diamonds', {}).values():
            restore_gem(gem)
    rep = data.setdefault(REPUTATION, {})
    rep.setdefault('score', 0)
    rep.setdefault('operating_score', 0)
    return data


def entries(bag):
    """Only object IDs are bag entries. All account counters are named keys."""
    return ((k, v) for k, v in bag.items()
            if type(k) is str and INSTANCE.fullmatch(k))


def project_item(key, item, *, in_bag):
    result = dict(item, ID=key)
    result['wc'] = result.pop('wrap_count', 1)
    if in_bag:
        result['index'] = max(0, result.get('index', 1) - 1)
    else:
        result['index'] = -1  # avatar/stuff_base.py:14 default when not in a bag.
    if 'dragon_diamonds' in item:
        result['dragon_diamonds'] = {
            iid: project_item(iid, gem, in_bag=False)
            for iid, gem in item['dragon_diamonds'].items()}
    return result


def project(result):
    """Owner snapshot and child_writes share this projection; never edit the source."""
    for root in (BAG, DIAMONDS):
        if root in result:
            bag = result[root]
            items = {key: project_item(key, v, in_bag=True) for key, v in entries(bag)}
            result[root] = {**bag, **items, 'count': len(items)}
    if result.get(WORN):
        result[WORN] = project_item(result[WORN]['ID'], result[WORN], in_bag=False)
    return result
