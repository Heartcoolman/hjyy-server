"""TW 63.1.1.79 神机万象 (铭兵 / 奉天玉). server-only draft.

Client contracts live beside their implementations below. Use the locked
tables directly, including string keys (kind_level, star_enhance, enhance_star).
Mutations run on the detached draft of World.change_locked. Refused rolls back
both inventory and SQLite. No client supplies a resulting item, price or skill.

SERVER_DRAFT_POLICY: the archive describes the material/卦象 effects, not the
server's combination formula. Add their table bonuses to rare outcome weights.
Growth uses three distinct weighted positions and quantized table intervals.
Bind outputs on bound inputs, preserve refund counts, use the first eligible
active skill on replacement. 'first_make' is interpreted as (star, quality,
skill); fusion chooses one parent equally and samples its combined affix pool
without replacement. Only documented orb grades and regular slots are writable.
"""
from collections import Counter
from datetime import datetime
from math import isclose
import random
import time
from uuid import uuid4

from hjyy.storage import trade as store
from hjyy.sync.p10_shenbing import (BAG, DIAMONDS, INSTANCE, REPUTATION, WORN, entries,
                                   project_item, restore_gem)
from . import consumables, day_play, mall, trade
from .p10_inventory import _owners
from .tables import positive
from .task_items import NORMAL_BAG

# hexm/common/consts/shenbing_consts.py and errcode.py. Other codes below
# are the numbered text_msg rows used in the respective client checks.
Refused = trade.Refused
BAD_INPUT = 105094
BAD_ID = 105096
SYS_D = 800004
NO_ARTIFACT = 150136
NO_DIAMOND = 150156
FULL = {BAG: 150145, DIAMONDS: 150154}
BAG_TYPES = {3167: BAG, 3168: DIAMONDS}
SHOP = 'shenbing_sale'
SHOP_ACHIEVEMENT = 1060103  # text_msg[150193] 铭铁作兵, achievement.shenbing_make_num
RANDOM = random.SystemRandom()
# SERVER_DRAFT_POLICY: all artifact actions and passive bonuses in this
# release cover non-rebirth Lv109–129 only. Never clamp an older save.
REVIEWED_LEVEL = 129
LACK_MATERIAL = 105002  # errcode.ERR_STUFF_LACK_MATERIAL


def require(test, error):
    if not test:
        raise Refused(error)


def _id(value, error=BAD_ID):
    if type(value) is bytes and value.isascii():
        value = value.decode('ascii')
    require(type(value) is str and INSTANCE.fullmatch(value), error)
    return value


def _row(tw, table, no, error):
    require(positive(no), error)
    row = tw.rows[table].get(no)
    require(row, error)
    return row


def _access_error(state, tw):
    # other_avatar/player_base.py:24,32,61 stores the actual level and
    # has_rebirth = bool(rebirth_level). No cap_level() projection here.
    base = state.get('base', {})
    level = base.get('level', 0)
    if base.get('rebirth_level', 0) or (positive(level) and level > REVIEWED_LEVEL):
        return BAD_INPUT
    # ArtifactForge.on_loaded:401, ArtifactTayin.on_loaded:63, opening[136].
    minimum = max(tw.get('gameplay_opening_rule', 136)['level'],
                  tw.get('shenbing_misc', 1)['open_level'],
                  tw.get('dragon_diamond_misc', 1)['open_level'])
    return 0 if positive(level) and level >= minimum else 150184


def _eligible(state, tw):
    return _access_error(state, tw) == 0


def _gate(state, tw):
    error = _access_error(state, tw)
    if error:
        raise Refused(error)
    # LongshouyuService.check_in_battle:310.
    arena = state.get('arena', {})
    require(not (state.get('combat', {}).get('in_battle') or
                 (arena.get('is_in_prepare') and
                  (arena.get('is_in_battle') or state.get('pvp_battle', {}).get('is_in_pvp_battle')))),
            150182)


def bag_for(tw, no):
    """stuff_consts.get_type_by_No:401 / get_bag_name_by_type:785."""
    return BAG_TYPES.get(tw.rows['stuff_item_no_to_type'].get(no, {}).get('stuff_type'))


def _artifacts(state):
    if state.get(WORN):
        yield state[WORN]['ID'], state[WORN]
    for key, item in entries(state[BAG]):
        if 'dragon_diamonds_info' in item:
            yield key, item


def _artifact(state, raw):
    key = _id(raw, NO_ARTIFACT)
    items = [item for iid, item in _artifacts(state) if iid == key]
    require(len(items) == 1, NO_ARTIFACT)
    require(len(tuple(_owners(state, key))) == 1, BAD_ID)
    return key, items[0]


def _gem(state, raw, *, loose=False):
    key = _id(raw, NO_DIAMOND)
    bag = state[DIAMONDS]
    locations = [bag, *(item['dragon_diamonds'] for _, item in _artifacts(state))]
    gems = [location[key] for location in locations if key in location]
    require(len(gems) == 1 and (not loose or key in bag), NO_DIAMOND)
    gem = gems[0]
    require(gem.get('refine_info') and gem.get('wrap_count', 1) == 1, NO_DIAMOND)
    require(len(tuple(_owners(state, key))) == 1, BAD_ID)
    # A legacy gem may just have been fetched from a bank page.
    return key, restore_gem(gem)


def _instance(state, root, item, key=None, error=None):
    """Insert one indivisible item; key is retained on equip and socket moves."""
    key = key or uuid4().hex[:24]
    bag = state[root]
    require(next(_owners(state, key), None) is None, BAD_ID)
    indices = [v['index'] for _, v in entries(bag)]
    # A smaller legacy capacity must not create a free slot just because an
    # existing item's index lies above it. Leave the old item untouched.
    require(len(indices) < bag['capacity'], error or FULL[root])
    used = set(indices)
    slot = next((i for i in range(1, bag['capacity'] + 1) if i not in used), None)
    require(slot is not None, error or FULL[root])
    bag[key] = dict(item, index=slot, wrap_count=1)
    return key


def grant(state, tw, no, count=1, *, bind=0):
    """Grant actual stackable materials only. Unique equipment needs its rolled data."""
    root = bag_for(tw, no) if positive(no) else None
    require(root and positive(count) and type(bind) is int and bind in (0, 1), BAD_INPUT)
    row = tw.get('stuff_items', no)
    require(not row.get('is_shenbing_equip') and not row.get('lsy_kind')
            and no != tw.get('shenbing_misc', 1)['shenbing_tayin_item'], BAD_INPUT)
    bag = state[root]
    size = row.get('wraplimit', 1)
    held = [item for _, item in entries(bag) if item['No'] == no]
    if row.get('carry_max_num'):
        require(sum(x['wrap_count'] for x in held) + count <= row['carry_max_num'], FULL[root])
    # StuffBase.can_wrap_with:29 compares both bind and ts_sale_lock.
    # SERVER_DRAFT_POLICY: keep stacks with other provenance separate too.
    compatible = [x for x in held if x.get('bind', 0) == bind and not any(
        x.get(k) for k in ('ts_sale_lock', 'use_cd_ts', 'original_id', 'original_name'))]
    free = max(0, bag['capacity'] - sum(1 for _ in entries(bag)))
    space = free * size + sum(size - x['wrap_count'] for x in compatible)
    require(count <= space, FULL[root])
    for item in sorted(compatible, key=lambda x: x['index']):
        add = min(count, size - item['wrap_count'])
        item['wrap_count'] += add
        count -= add
    while count:
        key = _instance(state, root, dict(No=no, bind=bind))
        bag[key]['wrap_count'] = min(size, count)
        count -= bag[key]['wrap_count']


def _consume(state, tw, no, count, error, *, bind=None):
    """Bound stacks first; also accept historical materials from normal grants."""
    require(positive(count), error)
    require(no in tw.rows['stuff_items'], SYS_D)
    candidates = []
    for root in (bag_for(tw, no), NORMAL_BAG):
        if not root:
            continue
        bag = state.get(root, {})
        candidates.extend((bag, key, item) for key, item in entries(bag)
                          if item['No'] == no and (bind is None or item.get('bind', 0) == bind))
    require(all(positive(v.get('wrap_count')) for _, _, v in candidates), BAD_ID)
    require(sum(v['wrap_count'] for _, _, v in candidates) >= count, error)
    bound = 0
    for bag, key, item in sorted(candidates, key=lambda x: (-x[2].get('bind', 0), x[2]['index'])):
        # A partially migrated checkpoint may also expose this ID in storage.
        require(len(tuple(_owners(state, key))) == 1, BAD_ID)
        take = min(count, item['wrap_count'])
        if item.get('bind'):
            bound += take
        item['wrap_count'] -= take
        if not item['wrap_count']:
            del bag[key]
        count -= take
        if not count:
            break
    return bound


def _choice(rng, values, weights):
    require(len(values) == len(weights) and any(weights)
            and all(w >= 0 for w in weights), SYS_D)
    return rng.choices(values, weights=weights, k=1)[0]


def _weighted(rng, rows, field):
    keys = [k for k, row in rows.items() if row.get(field)]
    return _choice(rng, keys, [rows[k][field] for k in keys])


def _timestamp(parts):
    return int(datetime(*parts, tzinfo=day_play.TZ).timestamp())


def diamond_score(tw, item, *, enhanced=True):
    """stuffs.DragonDiamondStuff.get_dragon_diamond_score:1224, including duplicates."""
    star = tw.get('shenbing_stuff_cfg', item['No'])['level']
    result = tw.get('dragon_diamond_base_score', star)['level_base_score']
    same = Counter()
    for number in item['refine_info']:
        row = tw.get('dragon_diamond_refine', number)
        same[row['xilian_kind_num']] += 1
        result += tw.get('dragon_diamond_xilian_score', row['xilian_kind'])['level_xilian_score']
    for count in same.values():
        result += tw.get('dragon_diamond_refine_same_score', count)['same_xilian_score']
    if not enhanced:
        return result
    key = f"{item.get('enhance_level', 0)}_{star}"
    return result + tw.rows['dragon_diamond_enhance_score'].get(key, {}).get('level_qianghua_score', 0)


def _inlaid(artifact):
    for slot, hole in sorted(artifact.get('dragon_diamonds_info', {}).items()):
        if 1 <= slot <= 8 and hole.get('d_id'):
            key = hole['d_id']
            yield slot, key, artifact['dragon_diamonds'][key]


def score(state, tw):
    """LongshouyuService.get_artifact_score:237. Bag contents never contribute."""
    if not state.get(WORN) or not _eligible(state, tw):
        return 0
    return sum(diamond_score(tw, d) for _, _, d in _inlaid(state[WORN]))


def bonuses(state, tw):
    """stuffs.ShenbingStuff.update_attrs:2128 and DragonDiamondStuffs:1388.

    Return the original stat and positional score keys. The offline formula
    graph does not identify a corresponding source prefix; do not guess one.
    """
    result = Counter()
    if not _eligible(state, tw):
        return {}
    for _, _, gem in _inlaid(state.get(WORN, {})):
        cfg = tw.get('shenbing_stuff_cfg', gem['No'])
        key = f"{cfg['kind']}_{cfg['level']}"
        for table, n in [('dragon_diamond_base', 1),
                         ('dragon_diamond_enhance', gem.get('enhance_level', 0))]:
            row = tw.get(table, key)
            for k in row['valid_attrs']:
                result[k] += row[k] * n
        from .p12_growth_trade_gaps import orb_attribute
        for i, idx in enumerate(gem['refine_info']):
            row = tw.get('dragon_diamond_refine', idx)
            result[row['xilian_kind_num']] += orb_attribute(
                tw, state[WORN], cfg['kind'], i, row['xilian_num'])
        prop = tw.get('dragon_diamond_forge', cfg['kind'])['score_prop']
        result[prop] += diamond_score(tw, gem)
    # Stuffs.get_zl_passive_and_special_slot:2114. Report the single
    # activated tier, never accumulate lower tiers or inject a client buff.
    from .b1_equip_combat import orb_passive
    if tier := orb_passive(tw, state.get(WORN, {})):
        skill = tw.get('passive_skills', f"{tier['skill_no']}_1")
        for number in skill['buff_id']:
            buff = tw.get('buffs', f"{number}_{skill['buff_level']}")
            for key in ('HP_MAX', 'CRI_RE'):
                result[key] += buff.get(key, 0)
    for skill, level in state.get(DIAMONDS, {}).get('skill_collection', {}).items():
        if level > 1:
            spec = tw.get('dragon_diamond_skill_up', f'{skill}_{level}')
            for k in spec.get('valid_attrs', ()):
                result[k] += spec[k]
    return {key: value for key, value in result.items() if value}


def _refresh_skills(state, tw):
    """ArtifactDetail.refresh_skill:593, text_msg[150065,150252], skill handler:31."""
    for _, artifact in _artifacts(state):
        active, passive = [], {}
        for slot, _, gem in _inlaid(artifact):
            skill = gem.get('diamond_skill')
            if skill:
                if tw.get('dragon_diamond_skill_prop', skill).get('is_zhudong'):
                    active.append(skill)
                else:
                    # SERVER_DRAFT_POLICY: index first effective passive by slot.
                    passive.setdefault(skill, slot)
        if artifact.get('initiative_skill') not in active:
            artifact['initiative_skill'] = active[0] if active else 0
        if artifact is state[WORN]:
            state[BAG]['passive_skill_map'] = passive
    if not state[WORN]:
        state[BAG]['passive_skill_map'] = {}
    state[BAG]['initiative_skill'] = state[WORN].get('initiative_skill', 0)


def achievement_counts(state, tw):
    """achievement.shenbing_make_num and lsy_qianghua (kind 0 means any)."""
    if not _eligible(state, tw):
        return {'shenbing_make_num': 0, 'lsy_qianghua': {}}
    bag = state[DIAMONDS]
    levels = Counter()
    gems = [item for _, item in entries(bag) if item.get('refine_info')]
    gems.extend(gem for _, a in _artifacts(state) for _, _, gem in _inlaid(a))
    for gem in gems:
        kind = tw.get('shenbing_stuff_cfg', gem['No'])['kind']
        levels[kind] = max(levels[kind], gem.get('enhance_level', 0))
        levels[0] = max(levels[0], levels[kind])
    return {'shenbing_make_num': bag['cumulate_forge_times'], 'lsy_qianghua': dict(levels)}


def _achieve(state, tw, now):
    """Use P8-C's claimable entries, never award a second reward on re-crossing."""
    if 'achievement' not in state:
        return
    root = state['achievement']
    counts = achievement_counts(state, tw)
    for aid, row in tw.rows['achievement'].items():
        if 'shenbing_make_num' in row:
            done = counts['shenbing_make_num'] >= row['shenbing_make_num']
        elif 'lsy_qianghua' in row:
            kind, target = row['lsy_qianghua']
            done = counts['lsy_qianghua'].get(kind, 0) >= target
        else:
            continue
        if done:
            entry = root['achievements'].setdefault(str(aid), {})
            if not entry.get('finish'):
                entry.update(finish=1, time=now)
            if aid not in root['finish_achievements']:
                root['finish_achievements'].append(aid)


def lingqi_value(tw, costs):
    """ForgeStuff.get_lingli_num:132. The current forge packet has no 灵气 argument."""
    require(type(costs) is dict, 150143)
    total = 0
    for no, count in costs.items():
        row = _row(tw, 'shenbing_lingqi_stuff', no, 150143)
        require(positive(count), 150143)
        total += row['shenbing_lingqi_value'] * count
    require(total <= tw.get('shenbing_misc', 1)['shenbing_lingqi_max'], 150144)
    return total


def _appearance(tw, material, gua, fire, rng):
    # text_msg[150170], shenbing_outlook_config[1..6]. No parameter3 IDs
    # occur in this build (all parameter3 weights are 0); never invent an FX.
    additions = dict(zip(material['shenbing_add_kind'], material['shenbing_add_kind_num']))
    configs = tw.rows['shenbing_outlook_config']
    weights = []
    for key, cfg in configs.items():
        weight = cfg['shenbing_view_weight']
        if cfg['shenbing_pinzhi'] > gua['gx_obj']:
            weight += additions.get(key, 0) + gua['gx_number']
        weights.append(weight)
    chosen = configs[_choice(rng, list(configs), weights)]
    color = _choice(rng, chosen['shenbing_view_parameter1'], chosen['shenbing_view_parameter1_weight'])
    model = _choice(rng, chosen['shenbing_view_parameter2'], chosen['shenbing_view_parameter2_weight'])
    effect = 0
    if chosen.get('shenbing_view_parameter3'):
        weights = chosen['shenbing_view_parameter3_weight']
        boost = tw.get('shenbing_misc', 1)['shenbing_view_parameter3_weight_up']
        if rng.random() * chosen['shenbing_view_parameter3_weight_max'] < sum(weights) * (1 + boost * fire):
            effect = _choice(rng, chosen['shenbing_view_parameter3'], weights)
    return dict(No=chosen['shenbing_item'], shenbing_view_param1=list(color),
                shenbing_view_param2=model, shenbing_view_param3=effect)


def _growth(tw, no, rng):
    # ArtifactCultivate.refresh_ui:140 consumes exactly three different keys.
    grow = next((v for v in tw.rows['shenbing_grow_config'].values() if v['shenbing_item'] == no), None)
    require(grow, SYS_D)
    positions = list(tw.rows['shenbing_hole_config'])
    result = {}
    for _ in range(3):
        kind = _choice(rng, positions, [grow[f'shenbing_{k}'] for k in positions])
        positions.remove(kind)
        weights = grow[f'shenbing_{kind}_range_weight']
        low = _choice(rng, range(len(weights)), weights)
        bounds = grow[f'shenbing_{kind}_range']
        step = tw.get('shenbing_misc', 1)['shenbing_range_item_value']
        start = rng.randint(round(bounds[low] / step), round(bounds[low + 1] / step))
        result[kind] = dict(initial_weight=start * step, now_weight=0.0, spent=0, spent_bound=0)
    return result


def _hole(slot):
    # ShenbingStuff.open_slots:2068 sets hole_type=idx, d_id=''.
    return dict(hole_type=slot, d_id='')


def forge(state, tw, material_no, gua_no, fire, *, rng=RANDOM, lingqi=None):
    """ArtifactForge:354,536,559 -> state_artifact_forge:85 -> ensure_forge:50.

    SERVER_DRAFT_POLICY: optional server-side 灵气 inputs use only the four
    archived materials and their cap. Do not interpret fire=1 as a material.
    The UI does not expose a conversion from 灵气 to odds.
    """
    _gate(state, tw)
    material = _row(tw, 'shenbing_forge_stuffs', material_no, 150141)
    gua = _row(tw, 'shenbing_gua_weight', gua_no, 150142)
    require(type(fire) is int and fire in (0, 1), BAD_INPUT)
    costs = {} if lingqi is None else lingqi
    lingqi_value(tw, costs)
    bound = _consume(state, tw, material_no, 1, 150146)
    for no, count in costs.items():
        bound += _consume(state, tw, no, count, 150146)
    view = _appearance(tw, material, gua, fire, rng)
    require(tw.get('stuff_items', view['No']).get('is_shenbing_equip'), SYS_D)
    # ArtifactJicheng._refresh_content:76 labels #1 as the initial hole.
    item = dict(view, bind=int(bool(bound)), dragon_diamonds_info={1: _hole(1)},
                dragon_diamonds={}, initiative_skill=0, enhance_info=_growth(tw, view['No'], rng),
                prob_list={}, prob_list_new={}, baozhu_no={}, baozhu_no_new={}, baodi_times={})
    return {'ID': _instance(state, BAG, item)}


def _investment(spec, row):
    """SERVER_DRAFT_POLICY: never infer paid or bound materials from a public weight."""
    spent, bound = spec.get('spent', 0), spec.get('spent_bound', 0)
    per_step = row['shenbing_range_item_num']
    require(0 <= bound <= spent and spent % per_step == 0
            and (not spent or 'spent_bound' in spec), SYS_D)
    step = row['shenbing_range_item_value']
    initial = spec.get('initial_weight')
    require(initial is not None, SYS_D)
    current = spec.get('now_weight') or initial
    require(isclose(current, initial + step * (spent // per_step)), SYS_D)
    return spent, bound


def _refund(state, tw, artifact):
    """text_msg[150106]: all materials are returned, preserving bound stacks."""
    info = artifact.get('enhance_info', {})
    row = tw.get('shenbing_misc', 1)
    require(info, 150137)
    costs = [_investment(spec, row) for spec in info.values()]
    spent, bound = map(sum, zip(*costs))
    if bound:
        grant(state, tw, row['shenbing_range_item'], bound, bind=1)
    if spent > bound:
        grant(state, tw, row['shenbing_range_item'], spent - bound)
    for spec in info.values():
        spec.update(now_weight=0.0, spent=0, spent_bound=0)


def _detach(state, artifact, slot):
    hole = artifact['dragon_diamonds_info'][slot]
    key = hole['d_id']
    require(key and key in artifact['dragon_diamonds'], NO_DIAMOND)
    gem = artifact['dragon_diamonds'].pop(key)
    hole['d_id'] = ''
    _instance(state, DIAMONDS, gem, key)


def _reset_slots(state, artifact, slots):
    """text_msg[150095,150107]: return only gems with no compatible position."""
    for slot, _, _ in list(_inlaid(artifact)):
        if slot not in slots:
            _detach(state, artifact, slot)
    old = artifact['dragon_diamonds_info']
    artifact['dragon_diamonds_info'] = {k: old.get(k, _hole(k)) for k in slots}


def _slot_check(tw, artifact, slot, level, now, *, opening):
    cfg = _row(tw, 'shenbing_hole_open_upgrade', slot, 150150)
    require(now >= _timestamp(cfg['kk_day']), 150177)
    require(level >= cfg['kk_level'], 150178)
    # ArtifactUnlockNew:67 checks the previous jade only when opening a
    # new slot. ArtifactJicheng:76,133 copies existing holes, even empty ones.
    if opening and cfg['kk_score']:
        key = artifact['dragon_diamonds_info'].get(slot - 1, {}).get('d_id')
        gem = artifact['dragon_diamonds'].get(key)
        require(gem and diamond_score(tw, gem) >= cfg['kk_score'], 150179)


def _diamond(tw, kind, level, refine, skill, bound):
    item = tw.get('dragon_diamond_base', f'{kind}_{level}')['longshouyu_item']
    cfg = tw.get('shenbing_stuff_cfg', item)
    require(cfg['level'] == level and cfg['kind'] == kind and
            item in tw.get('shenbing_idx_kind2no', kind)['nos'] and
            item in tw.get('shenbing_idx_level2no', level)['nos'], SYS_D)
    return dict(No=item, bind=int(bool(bound)), diamond_skill=skill, refine_info=refine,
                own_skills={}, enhance_level=0, enhance_progress=0)


def _drop(tw, kind, rng, *, first, event, guaranteed):
    """shenbing_consts.build_dragon_diamond:38; text_msg[150065,150221].

    Ordinary forging uses normal weights. Box weights belong to boxes.
    """
    misc = tw.get('dragon_diamond_misc', 1)
    forced_star, quality, skill = misc['first_make'] if first else (0, 0, 0)
    if guaranteed:
        quality = misc['limit_time_baodi'][1]
    star = forced_star or _weighted(rng, tw.rows['dragon_diamond_build_prop'],
                                    'limit_time_star_weight' if event else 'level_weight')
    pool = {k: row for k, row in tw.rows['dragon_diamond_refine'].items()
            if kind in row['kind'] and (not quality or row['xilian_kind'] == quality)}
    refine = _weighted(rng, pool, 'limit_time_xl_weight' if event else 'xilian_weight')
    if not first and rng.random() < misc['limit_time_get_skill_rate' if event else 'get_skill_rate']:
        skill = _weighted(rng, tw.rows['dragon_diamond_skill_prop'],
                          'limit_time_skill_weight' if event else 'skill_weight')
    return star, refine, skill


def _box_gem(tw, row, bind, rng):
    """shenbing_consts.build_dragon_diamond:38, lsy_detail.set_by_box:307.

    Locked boxes use lsy_openbox_* overrides, including repeated affixes and
    -1 to suppress a skill. SERVER_DRAFT_POLICY: choose uniformly among the
    listed positions and restrict freebox weights to the listed stars.
    """
    kind = rng.choice(row['lsy_openbox_kind'])
    stars = {s: cfg for s, cfg in tw.rows['dragon_diamond_build_prop'].items()
             if not row.get('lsy_openbox_star') or s in row['lsy_openbox_star']}
    star = _weighted(rng, stars, 'freebox_star_weight')
    skill = row.get('lsy_openbox_skill', 0)
    skills = tw.rows['dragon_diamond_skill_prop']
    if not skill and rng.random() < tw.get('dragon_diamond_misc', 1)['get_skill_rate']:
        skill = _weighted(rng, skills, 'freebox_skill_weight')
    require(skill in (-1, 0) or skill in skills, 150222)
    pool = {n: r for n, r in tw.rows['dragon_diamond_refine'].items() if kind in r['kind']}
    if row.get('lsy_openbox_xilian'):
        refine = list(row['lsy_openbox_xilian'])
    elif row.get('xilian_random'):
        # The 18 铭兵开孔箱 templates each specify one weighted affix.
        require(row['xilian_random_num'] == 1, 150222)
        numbers, weights = zip(*row['xilian_random'])
        refine = [_choice(rng, numbers, weights)]
    else:
        refine = [_weighted(rng, pool, 'freebox_xl_weight')]
    require(all(number in pool for number in refine), 150222)
    return _diamond(tw, kind, star, refine, max(0, skill), bind)


def _enhance_plan(tw, gem, count, level):
    """ArtifactForgeService:357–403; enhance_progress is cumulative, not remainder."""
    star = tw.get('shenbing_stuff_cfg', gem['No'])['level']
    maximum = tw.get('dragon_diamond_misc', 1)['qianghua_level_max']
    remain = gem['enhance_progress'] + count
    achieved = 0
    for n in range(1, maximum + 1):
        req = tw.get('dragon_diamond_enhance_cost', f'{star}_{n}')
        if level < req['character_level']:
            return achieved, remain, 150160
        if remain < req['qianghua_num']:
            return achieved, 0, 0
        remain -= req['qianghua_num']
        achieved = n
    return achieved, remain, 150159


def _skill_slot(tw, slot):
    require(type(slot) is int and 0 <= slot < tw.get('dragon_diamond_misc', 1)['lsy_skill_num'], 150238)


def _skill_at(gem, slot):
    return gem['own_skills'].get(slot, 0) if slot else gem['diamond_skill']


def _set_skill(gem, slot, skill):
    if not slot:
        gem['diamond_skill'] = skill
    elif skill:
        gem['own_skills'][slot] = skill
    else:
        gem['own_skills'].pop(slot, None)


def _keep_sale_lock(target, source, now):
    """SERVER_DRAFT_POLICY: a transformation cannot shorten the shop lock."""
    if source.get('ts_sale_lock', 0) > max(now, target.get('ts_sale_lock', 0)):
        target['ts_sale_lock'] = source['ts_sale_lock']


def _pay_yuanbao(state, currency, price):
    """artifact_daily_shop:98,128 and artifact_auction_buy_detial:38 share a wallet.

    client/util/util.py:269 -> player_base.PlayerBase.total_diamond:414.
    SERVER_DRAFT_POLICY: existing mall order spends bound funds first.
    """
    base = state['base']
    require(currency == trade.TYPE_DIAMOND and positive(price), SYS_D)
    require(mall._available(base, currency) >= price, 21)  # ERR_LACK_YUANBAO
    paid_bound = base.get('free_diamond', 0) > 0
    mall._charge(base, currency, price)
    return paid_bound


def _daily_jade(tw, choice, bound, rng):
    """LongshouyuNpcShopItem:114,134,145 and shenbing_consts:38.

    stuff_items[507618] promises a chosen position, one/two stars, purple
    affix and no skill. These are exactly the nonzero box_special_weight
    rows (90/10 for stars, quality 3 for affixes, no skill rows).
    """
    kind = choice['kind']
    require(choice['id'] == kind and choice['get_num'] == 1
            and kind in tw.rows['dragon_diamond_forge'], 150202)
    star = _weighted(rng, tw.rows['dragon_diamond_build_prop'], 'box_special_weight')
    pool = {k: row for k, row in tw.rows['dragon_diamond_refine'].items() if kind in row['kind']}
    refine = _weighted(rng, pool, 'box_special_weight')
    require(star in (1, 2) and pool[refine]['xilian_kind'] == 3, 150202)
    return _diamond(tw, kind, star, [refine], 0, bound)


def daily_gift(state, tw, *args, now, rng=RANDOM):
    """ArtifactForgeService:646,660,679,696,706. Free takes no arguments.

    errcode.py ERR_SHENBING_GIFT_* covers 150200 through 150206.
    LongshouyuNpcShop:77,98,124,128,141 indexes both rows directly despite
    skip=1. stuff_effect is the tooltip. The bound item in rewards[45028]
    comes from stuff_items[507617].related_box_num. SERVER_DRAFT_POLICY:
    follow the visible 507718 '领取后' and redeem once, without also granting
    the unopened box. Bind the selected jade if bound currency was spent.
    """
    level = state['base'].get('level')
    require(positive(level), 150201)
    require(level >= tw.get('longshouyu_npc_shop_misc', 1)['open_level'], 150204)
    _gate(state, tw)
    require(not args or (len(args) == 2 and positive(args[0]) and args[0] == 2), 150200)
    index = args[0] if args else 1
    row = _row(tw, 'longshouyu_npc_shop', index, 150203)
    require(row['id'] == index and row['price_kind'] == trade.TYPE_DIAMOND, 150202)
    item = _row(tw, 'stuff_items', row['stuff_no'], 150202)
    choice = _row(tw, 'longshouyu_npc_shop_item', args[1], 150199) if args else None
    gifts = state['activity_info'].setdefault('shenbing_gift', {})
    record = gifts.setdefault(index, {})
    last = record.get('ts_last_refresh', 0)
    require(0 <= last <= now, 150202)
    count = (record.get('fetch_count', 0)
             if last and day_play.game_day(tw, last) == day_play.game_day(tw, now) else 0)
    require(0 <= count < row['day_limit'], 150206 if choice else 150205)
    result = {}
    if choice:
        paid_bound = _pay_yuanbao(state, row['price_kind'], row['init_price'])
        gem = _daily_jade(tw, choice, paid_bound, rng)
        key = _instance(state, DIAMONDS, gem)
        # ArtifactForgeService:709 -> LongshouyuHechengResult:62 ->
        # ArtrifactShopService:1026 expects a single dict containing No.
        result['dragon_diamond'] = project_item(key, state[DIAMONDS][key], in_bag=True)
    else:
        require(row['init_price'] == 0 and item.get('related_box_num'), 150202)
        try:
            reward = consumables.box_reward(tw, item, 1, level)
        except ValueError:
            raise Refused(150202) from None
        require(reward.keys() == {'stuffs'} and reward['stuffs'], 150202)
        for raw, amount in reward['stuffs']:
            no, bound = day_play.split_bound(raw, tw)
            require(no == tw.get('dragon_diamond_misc', 1)['qianghua_item'], 150202)
            grant(state, tw, no, amount, bind=bound)
    record.update(ts_last_refresh=now, fetch_count=count + 1)
    return result


class Workshop:
    """All inputs after the route name are in archived client argument order."""

    def __init__(self, state, tw, now, rng):
        self.state, self.tw, self.now, self.rng = state, tw, now, rng
        self.bag = state[BAG]
        self.gems = state[DIAMONDS]
        self.level = state['base']['level']
        self.misc = tw.get('dragon_diamond_misc', 1)

    def build(self, no, gua, fire):
        return forge(self.state, self.tw, no, gua, fire, rng=self.rng)

    def enhance(self, raw, position, count):
        # ArtifactCultivate._onClick_cul:225 / get_max_num:244.
        _, artifact = _artifact(self.state, raw)
        require(positive(position) and position in artifact.get('enhance_info', {}), 150137)
        require(positive(count), BAD_INPUT)
        cfg = self.tw.get('shenbing_misc', 1)
        spec = artifact['enhance_info'][position]
        step = cfg['shenbing_range_item_value']
        spent, spent_bound = _investment(spec, cfg)
        per_step = cfg['shenbing_range_item_num']
        steps = spent // per_step
        room = round((cfg['shenbing_chengzhang_max'] - spec['initial_weight']) / step)
        require(room > steps, 150139)
        require(count <= room - steps, 150138)
        cost = count * per_step
        bound = _consume(self.state, self.tw, cfg['shenbing_range_item'], cost, 150140)
        spec.update(spent=spent + cost, spent_bound=spent_bound + bound,
                    now_weight=(round(spec['initial_weight'] / step) + steps + count) * step)

    def revert(self, raw):
        _, artifact = _artifact(self.state, raw)
        _refund(self.state, self.tw, artifact)

    def equip(self, raw):
        key, item = _artifact(self.state, raw)
        require(key in self.bag, 150133)
        old = self.state[WORN]
        del self.bag[key]
        self.state[WORN] = dict(item, ID=key, index=-1)
        if old:
            old_id = old.pop('ID')
            _instance(self.state, BAG, old, old_id, 150135)

    def take_off(self):
        artifact = self.state[WORN]
        require(artifact, 150134)
        self.state[WORN] = {}
        key = artifact.pop('ID')
        _instance(self.state, BAG, artifact, key, 150135)

    def open_slot(self, raw, slot):
        # goto_unlock:450 loads ARTIFACT_UNLOCK_CONFIRM_NEW:67,112.
        # ShenbingStuff.open_slots:2068 sets deterministic slots; no legacy die roll.
        _, artifact = _artifact(self.state, raw)
        holes = artifact['dragon_diamonds_info']
        require(positive(slot) and slot in self.tw.rows['shenbing_hole_open_upgrade'], 150150)
        require(slot not in holes, 150148)
        require(slot == 1 or slot - 1 in holes, 150147)
        _slot_check(self.tw, artifact, slot, self.level, self.now, opening=True)
        holes[slot] = _hole(slot)

    def inherit_slots(self, source, target):
        source_key, src = _artifact(self.state, source)
        _, dst = _artifact(self.state, target)
        require(src is not dst and source_key in self.bag, NO_ARTIFACT)
        slots = tuple(sorted(src['dragon_diamonds_info']))
        require(slots == tuple(range(1, len(slots) + 1)) and slots, 150147)
        for slot in slots:
            _slot_check(self.tw, src, slot, self.level, self.now, opening=False)
        _reset_slots(self.state, dst, slots)
        _reset_slots(self.state, src, (1,))

    def engrave(self, raw):
        # equip_func:554 and text_msg[150072,304098]: consume the artifact,
        # return installed gems. The new 铭兵图谱 stores the three view fields.
        key, item = _artifact(self.state, raw)
        require(key in self.bag, 150192)
        for slot, _, _ in list(_inlaid(item)):
            _detach(self.state, item, slot)
        del self.bag[key]
        no = self.tw.get('shenbing_misc', 1)['shenbing_tayin_item']
        view = {k: item[k] for k in ('shenbing_view_param1', 'shenbing_view_param2', 'shenbing_view_param3')}
        _instance(self.state, BAG, dict(view, No=no, bind=item['bind']))

    def apply_view(self, source, target):
        # ArtifactTayin.on_loaded:63 / _onClick_tayin:78 sends source ID first.
        key = _id(source)
        scroll = self.bag.get(key)
        no = self.tw.get('shenbing_misc', 1)['shenbing_tayin_item']
        require(scroll and scroll['No'] == no and scroll['wrap_count'] == 1, BAD_ID)
        require(len(tuple(_owners(self.state, key))) == 1, BAD_ID)
        _, item = _artifact(self.state, target)
        model = scroll.get('shenbing_view_param2')
        color = tuple(scroll.get('shenbing_view_param1', ()))
        require(any(model in cfg['shenbing_view_parameter2'] and color in cfg['shenbing_view_parameter1']
                    for cfg in self.tw.rows['shenbing_outlook_config'].values()), BAD_ID)
        for field in ('shenbing_view_param1', 'shenbing_view_param2', 'shenbing_view_param3'):
            item[field] = scroll[field]
        del self.bag[key]

    def take_on_gem(self, raw, slot, diamond):
        _, artifact = _artifact(self.state, raw)
        require(positive(slot) and slot in artifact['dragon_diamonds_info'], 150150)
        key, gem = _gem(self.state, diamond, loose=True)
        hole = artifact['dragon_diamonds_info'][slot]
        require(self.tw.get('shenbing_stuff_cfg', gem['No'])['kind'] == hole['hole_type'], 150151)
        del self.gems[key]
        if hole['d_id']:
            _detach(self.state, artifact, slot)
        gem.update(bind=1, index=-1)  # text_msg[150115]
        artifact['dragon_diamonds'][key] = gem
        hole['d_id'] = key

    def take_off_gem(self, raw, slot):
        _, artifact = _artifact(self.state, raw)
        require(positive(slot) and slot in artifact['dragon_diamonds_info'], 150150)
        _detach(self.state, artifact, slot)

    def switch(self, raw, diamond):
        _, artifact = _artifact(self.state, raw)
        key = _id(diamond, NO_DIAMOND)
        skill = artifact['dragon_diamonds'].get(key, {}).get('diamond_skill')
        require(skill and self.tw.get('dragon_diamond_skill_prop', skill).get('is_zhudong'), 150152)
        require(any(iid == key for _, iid, _ in _inlaid(artifact)), 150152)
        artifact['initiative_skill'] = skill

    def forge_gem(self, book, stone):
        # LongshouyuService._real_diamond_forge:98 takes template numbers.
        require(positive(book) and positive(stone), 150153)
        matches = [row for row in self.tw.rows['dragon_diamond_forge'].values()
                   if (row['book_id'], row['stone_id']) == (book, stone)]
        require(len(matches) == 1, 150153)
        cfg, bag = matches[0], self.gems
        event = self.tw.get('shenbing_prob_up', 1)
        active = _timestamp(event['up_start_time']) <= self.now <= _timestamp(event['up_end_time'])
        # lsy_duanzao:207,242 / text_msg[150221]: one free roll *after*
        # ten paid rolls, only within the event, excluded from achievements.
        free = active and bag['forge_up_times'] >= self.misc['limit_time_baodi'][0]
        first = bag['cumulate_forge_times'] == 0
        if free:
            bound = 1
            bag['forge_up_times'] = 0
        else:
            bound = _consume(self.state, self.tw, book, 1, 150162)
            bound += _consume(self.state, self.tw, stone, cfg['stone_num'], 150162)
            last = bag.get('_last_forge_ts')
            if last and day_play.game_day(self.tw, self.now) > day_play.game_day(self.tw, last):
                bag['forge_times_per_day'] = bag['forge_event_per_day'] = 0
            bag['_last_forge_ts'] = self.now
            bag['forge_times_per_day'] += 1
            bag['cumulate_forge_times'] += 1
            if active:
                bag['forge_up_times'] += 1
        star, refine, skill = _drop(self.tw, cfg['no'], self.rng, first=first,
                                    event=active, guaranteed=free)
        gem = _diamond(self.tw, cfg['no'], star, [refine], skill, bound)
        key = _instance(self.state, DIAMONDS, gem)
        # DragonDiamondStuffs.add_to_forge_history:1383; RecordItem.update:33.
        history = bag['_forge_records']
        history.append(dict(diamond_no=gem['No'], refine_no=refine, skill_no=skill))
        del history[:-self.misc['duanzao_history']]
        _achieve(self.state, self.tw, self.now)
        # No proc table in the locked set. Never synthesize a timed trigger.
        return {'ID': key, 'is_trigger_forge': False}

    def open_boxes(self, no, bind, count, multiple):
        # stuff_func:3107,3157 and lsy_draw_result:123 send 1..10 from a
        # specific bind class. Avatar flags are encoded as wire integers.
        row = _row(self.tw, 'stuff_items', no, 150222)
        require(row.get('lsy_openbox_kind') and row.get('click_button_config') == 1114, 150222)
        require(type(bind) is int and bind in (0, 1) and positive(count) and count <= 10
                and type(multiple) in (bool, int) and multiple == (count > 1), BAD_INPUT)
        _consume(self.state, self.tw, no, count, 150298, bind=bind)
        created = {}
        for _ in range(count):
            gem = _box_gem(self.tw, row, bind, self.rng)
            key = _instance(self.state, DIAMONDS, gem)
            created[key] = project_item(key, self.gems[key], in_bag=True)
        # ArtifactForgeService.free_box_shenbing_back:506 reads .values()
        # even when just one box was opened. No forge counters or history.
        return {'dragon_diamond': created, 'stuff_no': no}

    def enhance_gem(self, raw, material, count):
        # lsy_enhance:261; text_msg[150164] binds when bound materials are used.
        _, gem = _gem(self.state, raw)
        require(positive(material) and material == self.misc['qianghua_item'], 150157)
        require(positive(count), BAD_INPUT)
        require(gem['enhance_level'] < self.misc['qianghua_level_max'], 150158)
        level, overflow, code = _enhance_plan(self.tw, gem, count, self.level)
        require(not overflow, code)
        bound = _consume(self.state, self.tw, material, count, 150163)
        gem.update(enhance_level=level, enhance_progress=gem['enhance_progress'] + count)
        if bound:
            gem['bind'] = 1
        _achieve(self.state, self.tw, self.now)

    def inherit_enhance(self, source, target):
        # lsy_jicheng.select_gem:78 / lsy_enhance_jc:80,136 / text_msg[150096].
        _, src = _gem(self.state, source, loose=True)
        _, dst = _gem(self.state, target)
        require(src is not dst and src['enhance_progress'] > 0, NO_DIAMOND)
        require(self.tw.get('shenbing_stuff_cfg', src['No'])['kind'] ==
                self.tw.get('shenbing_stuff_cfg', dst['No'])['kind'], 150161)
        total = src['enhance_progress'] + dst['enhance_progress']
        level, overflow, _ = _enhance_plan(self.tw, dst, src['enhance_progress'], self.level)
        dst.update(enhance_level=level, enhance_progress=total - overflow,
                   bind=int(bool(src['bind'] or dst['bind'])))
        _keep_sale_lock(dst, src, self.now)
        src.update(enhance_level=0, enhance_progress=0)
        if overflow:
            grant(self.state, self.tw, self.misc['qianghua_item'], overflow, bind=dst['bind'])
        _achieve(self.state, self.tw, self.now)

    def refine(self, material, raw):
        # lsy_dianhua:110,147,197 + lsy_dianhua_select:383. Zero-based index.
        key, gem = _gem(self.state, raw)
        row = _row(self.tw, 'stuff_items', material, 150209)
        kind = self.tw.get('shenbing_stuff_cfg', gem['No'])['kind']
        require(row.get('dhs_kind') == kind and row.get('dhs_no'), 150209)
        require(len(gem['refine_info']) <= row['dhs_limit'], 150210)
        affix = self.tw.get('dragon_diamond_refine', row['dhs_no'])
        require(kind in affix['kind'], 150209)
        if _consume(self.state, self.tw, material, 1, 150208):
            gem['bind'] = 1
        idx = self.rng.randrange(len(gem['refine_info']))
        # LsyDianhua:147,197 -> AttrService.rpc_attr_diff:72 ->
        # AttrChangeHandler.on_attr_diff:38 -> DiffTipItem.set:52 consumes
        # {prop_name_en: signed_delta}. SERVER_DRAFT_POLICY: show only the
        # changed equipped affix, never a bag stat or an internal score key.
        changes = Counter()
        if any(iid == key for _, iid, _ in _inlaid(self.state[WORN])):
            old = self.tw.get('dragon_diamond_refine', gem['refine_info'][idx])
            changes[old['xilian_kind_num']] -= old['xilian_num']
            changes[affix['xilian_kind_num']] += affix['xilian_num']
        gem['refine_info'][idx] = affix['No']
        return {'refine_idx': idx, 'push_attrs': {k: v for k, v in changes.items() if v}}

    def combine(self, left, right):
        # lsy_hecheng:426,498,555 / text_msg[150070,150171–173,150190].
        a, src = _gem(self.state, left, loose=True)
        b, dst = _gem(self.state, right, loose=True)
        require(a != b, BAD_INPUT)
        rows = [self.tw.get('shenbing_stuff_cfg', gem['No']) for gem in (src, dst)]
        require(rows[0]['kind'] == rows[1]['kind'], 150161)
        skills = []
        for gem in (src, dst):
            require(not (gem['enhance_level'] or gem['enhance_progress']), 150155)
            require(not gem['own_skills'], 150240)
            skill = gem['diamond_skill']
            if skill:
                require(self.tw.get('dragon_diamond_skill_prop', skill)['skill_kind']
                        not in self.misc['no_hecheng_skill_kind'], 150244)
                skills.append(skill)
        star = self.rng.choice(rows)['level']
        limits = self.tw.get('dragon_diamond_same_limit', star)
        pool = src['refine_info'] + dst['refine_info']
        weights = self.tw.get('dragon_diamond_xilian_sym', len(pool))
        sizes = range(1, len(pool) + 1)
        n = min(limits['max_entries'], _choice(
            self.rng, sizes, [weights.get(f'xilian_{i}', 0) for i in sizes]))
        keep, counts = [], Counter()
        self.rng.shuffle(pool)
        for entry in pool:
            kind = self.tw.get('dragon_diamond_refine', entry)['xilian_kind_num']
            if counts[kind] < limits['max_same_entries']:
                keep.append(entry)
                counts[kind] += 1
            if len(keep) == n:
                break
        require(keep, SYS_D)
        skill = self.rng.choice(skills) if skills else 0
        item = _diamond(self.tw, rows[0]['kind'], star, keep, skill, src['bind'] or dst['bind'])
        _keep_sale_lock(item, src, self.now)
        _keep_sale_lock(item, dst, self.now)
        del self.gems[a], self.gems[b]
        key = _instance(self.state, DIAMONDS, item)
        refund = 0
        event = self.tw.get('shenbing_prob_up', 1)
        if (_timestamp(event['up_start_time']) <= self.now <= _timestamp(event['up_end_time'])
                and self.now < self.gems['forge_expire_ts']):
            lost = sum(row['level'] for row in rows) - star
            refund = self.tw.get('dragon_diamond_build_prop', lost)['special_event_return_num']
            grant(self.state, self.tw, event['special_event_item'], refund, bind=item['bind'])
        return dict(ID=key, revert_num=refund)

    def change_skill(self, raw, slot):
        # lsy_detail._set_skill:436 / switch_lsy_skill:588.
        _, gem = _gem(self.state, raw)
        _skill_slot(self.tw, slot)
        require(slot and _skill_at(gem, slot), 150237)
        skill = gem['diamond_skill']
        gem['diamond_skill'] = _skill_at(gem, slot)
        _set_skill(gem, slot, skill)

    def inherit_skill(self, source, target, source_slot=0, target_slot=0):
        # lsy_skill_jc:67 and lsy_skill_jc_new:177: index 0 active, 1/2 reserve.
        _, src = _gem(self.state, source, loose=True)
        _, dst = _gem(self.state, target)
        require(src is not dst, BAD_INPUT)
        _skill_slot(self.tw, source_slot)
        _skill_slot(self.tw, target_slot)
        skill = _skill_at(src, source_slot)
        require(skill, 150239)
        # lsy_skill_jc_new.on_loaded:132 exposes all three target slots
        # even for a target with no active skill. A reserve may stay unused.
        _set_skill(dst, target_slot, skill)
        _set_skill(src, source_slot, 0)
        _keep_sale_lock(dst, src, self.now)
        if src['bind'] or dst['own_skills']:
            dst['bind'] = 1

    def level_skill(self, skill, selected):
        # lsy_enhance_skill:239,277,382 uses the next skill_up row and IDs.
        _row(self.tw, 'dragon_diamond_skill_prop', skill, 150241)
        levels = self.gems['skill_collection']
        target = levels.get(skill, 1) + 1
        cfg = self.tw.rows['dragon_diamond_skill_up'].get(f'{skill}_{target}')
        require(cfg and type(selected) is list and len(selected) == cfg['item_num'], 150241)
        keys = set()
        for raw in selected:
            key, gem = _gem(self.state, raw, loose=True)
            require(key not in keys and gem['diamond_skill'] == skill, 150241)
            require(not gem['enhance_level'] and not gem['enhance_progress'], 150242)
            require(not gem['own_skills'], 150243)
            require(diamond_score(self.tw, gem) <= self.misc['skill_up_score_limit'], 150250)
            keys.add(key)
        for key in keys:
            del self.gems[key]
        levels[skill] = target

    def exchange_skill_levels(self, skill):
        """lsy_zmj_change:27,73,158 and text_msg[304084] exchange levels only.

        The uncollected level is 1. Neither an equipped nor a reserve skill
        changes ID. SERVER_DRAFT_POLICY: refuse equal levels before charging.
        """
        row = _row(self.tw, 'longshouyu_skill_change', skill, 150266)
        other = row['id_B']
        reverse = _row(self.tw, 'longshouyu_skill_change', other, SYS_D)
        require(row['id_A'] == skill and reverse['id_B'] == skill and other != skill, SYS_D)
        levels = self.gems['skill_collection']
        old, new = levels.get(skill, 1), levels.get(other, 1)
        require(old != new, 150266)
        transfers = ((other, old), (skill, new))
        for target, level in transfers:
            require(level == 1 or f'{target}_{level}' in self.tw.rows['dragon_diamond_skill_up'], 150241)
        material = self.tw.get('school_change_dragon_diamond_cost', 1)['skill_item']
        _consume(self.state, self.tw, material, 1, LACK_MATERIAL)
        for target, level in transfers:
            if level == 1:
                levels.pop(target, None)
            else:
                levels[target] = level

    def decompose_skill(self, raw, slot):
        """shenbing_information_float:436,482 and lsy_zmj_decompose:67,85.

        text_msg[304085]: remove the chosen skill, not the whole jade. The
        table's get_item pair is (count, item_no), in that order.
        """
        _, gem = _gem(self.state, raw)
        _skill_slot(self.tw, slot)
        skill = _skill_at(gem, slot)
        require(skill, 150237)
        row = _row(self.tw, 'longshouyu_skill_decompos', skill, 150266)
        require(row['id'] == skill, SYS_D)
        count, number = row['get_item']
        bound = _consume(self.state, self.tw, row['use_item'], 1, LACK_MATERIAL)
        # SERVER_DRAFT_POLICY: bound input cannot yield tradable tokens.
        grant(self.state, self.tw, number, count, bind=int(bool(bound or gem['bind'])))
        _set_skill(gem, slot, 0)

    def decompose(self, raw, count, idx):
        # stuff_func.longshouyu_dismantle:2956; text_msg[150073,150112].
        require(type(idx) is int and idx == 0 and positive(count), BAD_INPUT)
        key = _id(raw)
        # shenbing_consts.HAOPO_STONE_NO. No batch, slot or client-chosen output.
        if self.gems.get(key, {}).get('No') == 3168001:
            from .b1_equip_combat import dismantle_haopo
            return dismantle_haopo(self, key, count)
        require(count == 1, BAD_INPUT)
        return self.decompose_many([raw])

    def decompose_many(self, raw_ids, counts=None):
        require(type(raw_ids) is list and 0 < len(raw_ids) <= self.bag['capacity'] + self.gems['capacity'],
                BAD_INPUT)
        if counts is not None:
            require(type(counts) is list and len(counts) == len(raw_ids)
                    and all(positive(n) and n == 1 for n in counts), BAD_INPUT)
        keys = [_id(raw) for raw in raw_ids]
        require(len(keys) == len(set(keys)), BAD_INPUT)
        # dragon_diamond_decompose is keyed by gem star only. There is no
        # verified return for a weapon itself, even after removing its gems.
        # Check the whole batch before taking the first gem.
        for key in keys:
            if key not in self.gems:
                _artifact(self.state, key)
                require(key in self.bag, 150192)
                raise Refused(BAD_INPUT)
        rewards = Counter()
        first = None
        for key in keys:
            _, item = _gem(self.state, key, loose=True)
            star = self.tw.get('shenbing_stuff_cfg', item['No'])['level']
            n = self.tw.get('dragon_diamond_decompose', star)['level_num']
            require(positive(n), BAD_INPUT)
            rewards[self.misc['fenjie_item'], item['bind']] += n
            rewards[self.misc['qianghua_item'], item['bind']] += item['enhance_progress']
            first = first or item['No']
        for key in keys:
            del self.gems[key]
        returned = Counter()
        for (no, bind), n in rewards.items():
            if n:
                grant(self.state, self.tw, no, n, bind=bind)
                returned[no] += n
        return {'No': first, 'stuffs': dict(returned)}


def operate(state, tw, action, args, *, now=None, rng=RANDOM):
    """Apply one preselected server operation to a transaction draft."""
    _gate(state, tw)
    shop = Workshop(state, tw, int(time.time()) if now is None else now, rng)
    result = action(shop, *args)
    _refresh_skills(state, tw)
    return result or {}


def _treasure(tw, gem):
    """DragonDiamondStuff.is_treasure:1141 / ArtrifactShopService.can_sell:67."""
    misc = tw.get('dragon_diamond_misc', 1)
    count, level = misc['good_item_2']
    high = sum(tw.get('dragon_diamond_refine', k)['xilian_kind'] >= level for k in gem['refine_info'])
    skill = tw.rows['dragon_diamond_skill_prop'].get(gem['diamond_skill'], {})
    return (tw.get('shenbing_stuff_cfg', gem['No'])['level'] >= misc['good_item_1']
            or high >= count or len(gem['refine_info']) >= misc['good_item_3']
            or skill.get('skill_kind', -1) >= misc['good_item_4'])


def _shop_item(tw, no):
    """ArtifactAuctionBuyPage.get_tab_data:235 and select_tab_by_No:343."""
    item = _row(tw, 'shenbing_shop_items', no, 150126)
    type_id = item['type_id']
    kind = tw.get('shenbing_shop_kinds', type_id)
    parent = tw.get('shenbing_shop_parent_types', kind['parent_id'])
    require(type_id in parent['child_types'] and item['stuff_no'] == no
            and item['init_price_kind'] == trade.TYPE_DIAMOND
            and item['get_price_kind'] == trade.TYPE_BIND_DIAMOND, SYS_D)
    return item


def _shop_gate(state, tw, cfg, *, buying=False):
    _gate(state, tw)
    require(state['base']['level'] >= cfg['level_condition'], 150085)
    if buying:
        require(state[REPUTATION]['score'] >= cfg['honesty_limit'], 150087)


class Sale:
    """SQLite listing and character mutations share the checkpoint transaction.

    ArtifactBuyDetial.buy:38 uses TYPE_DIAMOND. text_msg[150193] and
    ArtifactAuctionSellPage:256 require tax, a 24h review and bound proceeds.
    SERVER_DRAFT_POLICY: local host only, floor tax like the existing trade module.
    The independent HTTP search service is never contacted or emulated.
    """

    def __init__(self, tw, now, *, listing=None):
        self.tw = tw
        self.now = now
        self.cfg = tw.get('shenbing_shop_config', 1)
        self.listing = listing

    def offer(self, state, seller, nickname, raw, count, price):
        _shop_gate(state, self.tw, self.cfg)
        require(positive(count) and count == 1, trade.ERR_COUNT)
        require(trade.is_int(price, 1, trade.MARKET_PRICE_MAX), 150128)
        require(price >= self.cfg['price_min'], 150130)
        key = _id(raw)
        gem = self.gem_for_sale(state, key)
        row = _shop_item(self.tw, gem['No'])
        require(not gem.get('bind') and gem.get('ts_sale_lock', 0) <= self.now
                and not self.tw.get('stuff_items', gem['No']).get('forbid_trade'), 150126)
        # sale.calc_tanwei_cost:27. The fee is paid in copper at listing time.
        fee = (price * self.cfg['tanwei_rate'] + 500) // 1000
        fee = min(self.cfg['tanweifei_upper'], max(self.cfg['tanweifei_lower'], fee))
        trade.debit(state, trade.TYPE_GOLD, fee, trade.ERR_TANWEI_COST)
        self.listing = dict(sale_id=uuid4().hex[:24], module=SHOP, seller=seller,
                            seller_name=nickname, stuff_no=gem['No'], kind=bag_for(self.tw, gem['No'])
                            or NORMAL_BAG, item=store.pack(gem), count=count, wc=count, price=price,
                            money=0, money_type=row['get_price_kind'], up_all=0, ts=self.now,
                            delay=0, heat=0, last_deal_ts=0)
        return {'ID': self.listing['sale_id'], 'No': gem['No'], 'wc': count, 'price': price}

    def gem_for_sale(self, state, key):
        if key in state[DIAMONDS]:
            _, gem = _gem(state, key, loose=True)
            require(_treasure(self.tw, gem), 150168)
            return state[DIAMONDS].pop(key)
        bag = state.get('elite_chef_stuffs_data', {})
        if key not in bag:
            bag = state[NORMAL_BAG]  # Historical 机巧灵羽.
        item = bag.get(key)
        # SaleServiceBase.can_sell:151 tests membership in the shop item table.
        # The four 机巧灵羽 rows have no is_allserver_trade flag.
        require(item and item['wrap_count'] == 1 and bag_for(self.tw, item['No']) is None
                and item['No'] in self.tw.rows['shenbing_shop_items'], 150126)
        require(len(tuple(_owners(state, key))) == 1, BAD_ID)
        return bag.pop(key)

    def post(self, db, owner, _saved):
        require(self.listing['seller'] == owner, 150127)
        require(len(store.seller_listings(db, SHOP, owner)) < self.cfg['sale_limit'], 150185)
        store.add_listing(db, self.listing)

    def buy(self, state, buyer, seller, count, price, no):
        _shop_gate(state, self.tw, self.cfg, buying=True)
        row = _shop_item(self.tw, no)
        sale = self.listing
        require(sale and sale['wc'] and sale['seller'] == seller and sale['stuff_no'] == no, 150127)
        require(seller != buyer, trade.ERR_SELF)
        require(positive(count) and count == sale['wc'] == sale['count'] == 1, trade.ERR_COUNT)
        require(trade.is_int(price, self.cfg['price_min'], trade.MARKET_PRICE_MAX)
                and price == sale['price'], 150128)
        age = self.now - sale['ts']
        require(age >= self.cfg['gongshi_time'] * 3600, 150196)
        require(age < self.cfg['shangjia_time'] * 3600, 150127)
        item = store.unpack(sale['item'])
        require(item['No'] == no and not item.get('bind') and sale['money_type'] == row['get_price_kind'],
                150125)
        if sale['kind'] == DIAMONDS:
            require(bag_for(self.tw, no) == DIAMONDS and _treasure(self.tw, item), 150168)
            achieved = state.get('achievement', {}).get('achievements', {})
            # ERR_SALE2_SHOP_LIMIT_NUM (150129) names 铭铁作兵 specifically.
            # AchievementService.get_finished_achievements:557 uses finish,
            # not the timestamp-ordered finish_achievements display list.
            require(achieved.get(str(SHOP_ACHIEVEMENT), {}).get('finish'), 150129)
        else:
            require(sale['kind'] == NORMAL_BAG and bag_for(self.tw, no) is None, 150126)
        # All shenbing_shop_items use earning kind 2000 (bound only), also
        # confirmed by ShenBingProp.get_earning_type:620 and text_msg[150193].
        _pay_yuanbao(state, row['init_price_kind'], price * count)
        if sale['kind'] == DIAMONDS:
            item['ts_sale_lock'] = self.now + self.cfg['lock_days'] * 86400
            _instance(state, DIAMONDS, item)
        else:
            # NormalItems has no sale lock. Keep the purchase bound instead of
            # permitting an immediate resale. SERVER_DRAFT_POLICY.
            trade.grant_items(state, self.tw, {no + day_play.BIND_OFFSET: count}, True)
        return {'sale_id': sale['sale_id']}

    def settle(self, db, buyer, _saved):
        sale = self.listing
        price = sale['price']
        income = price - price * self.cfg['rate'] // 1000
        # Check the whole escrow again. Two buyers can both have read wc=1.
        require(store.listing(db, SHOP, sale['sale_id']) == sale, 150127)
        require(store.take(db, SHOP, sale['sale_id'], buyer, 1, price, sale['ts'], income, self.now),
                150127)
        for side, owner, money, kind in [('buy', buyer, price, trade.TYPE_DIAMOND),
                                         ('sell', sale['seller'], income, sale['money_type'])]:
            record = dict(No=sale['stuff_no'], wc=1, price=price, money=money,
                          money_type=kind, ts=self.now)
            store.add_history(db, owner, SHOP, side, record, self.cfg['sale_limit'])

    def unsell(self, state, owner):
        # SaleServiceBase.unsell:177. The listing fee was already spent.
        _shop_gate(state, self.tw, self.cfg)
        sale = self.listing
        require(sale and sale['seller'] == owner and sale['wc'] == 1, 150127)
        item = store.unpack(sale['item'])
        require(item['No'] == sale['stuff_no'], 150125)
        if sale['kind'] == DIAMONDS:
            _instance(state, DIAMONDS, item)
        else:
            require(sale['kind'] == NORMAL_BAG, 150126)
            trade.grant_items(state, self.tw, {item['No']: 1}, True)
        return {}

    def withdraw(self, db, owner, _saved):
        sid = self.listing['sale_id']
        require(store.listing(db, SHOP, sid) == self.listing, 150127)
        require(store.withdraw(db, sid, owner, 1), 150127)
        store.prune(db, sid)

    def draw(self, state, owner):
        _shop_gate(state, self.tw, self.cfg)
        sale = self.listing
        require(sale and sale['seller'] == owner and sale['money'] > 0, 150127)
        require(sale['money_type'] == trade.TYPE_BIND_DIAMOND, SYS_D)
        require(self.now - sale['last_deal_ts'] >= self.cfg['price_get_time'] * 3600, 150132)
        trade.credit(state, sale['money_type'], sale['money'])
        return dict(money=sale['money'], tax_rate=self.cfg['rate'])

    def collect(self, db, owner, _saved):
        sale = self.listing
        require(store.claim_money(db, sale['sale_id'], owner, sale['money']), 150127)
        store.prune(db, sale['sale_id'])
