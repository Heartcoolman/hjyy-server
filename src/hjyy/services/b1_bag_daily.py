"""TW 63.1.1.79 bag, shop and daily activities. server-only draft.

Mutations run on the private World.change_locked draft. A matched sale,
gift, claim key or appearance is committed before replying. An unsupported
cost, delivery route, calendar or answer key fails the whole transaction.
"""
from collections import Counter
from datetime import date, datetime
import math
import unicodedata

from hjyy.storage import friends, trade as ledger
from hjyy.sync import b1_bag_daily as fields
from hjyy.sync.daily import SCHOOL_PLAY
from hjyy.sync.equipment import WORN
from hjyy.sync.gifts import ONLINE
from hjyy.sync.live import FieldError
from hjyy.sync.p10_inventory import FORMATION
from . import bag_disposal, consumables, day_play, gifts, item_routing, item_settings, life_skills, mail, mall
from . import asset_safety, p9_zongpai, p10_inventory, potential, secret_book, shop, trade
from .chat_contract import BODY_TYPE_GENDER
from .tables import TableError, positive
from .task_items import BAG as TASK_BAG, NORMAL_BAG, NormalItems, item_entries
from .tw_data import generation_index

Refused = trade.Refused
require = p10_inventory.require
LOCAL = fields.LOCAL
# money_consts:73,236 TOKEN_TAG_ATTR_NAME_DICT and avatar/player_base:206.
# The reward decoder and the owner's delta notification share this binding.
DISH_SCORE = ('caipinjifen', 65)


def _text(raw, *, limit=None):
    if type(raw) is bytes:
        try:
            raw = raw.decode('utf-8')
        except UnicodeError:
            raise Refused(shop.INVALID) from None
    require(type(raw) is str and (limit is None or len(raw) <= limit)
            and not any(unicodedata.category(c).startswith('C') for c in raw), shop.INVALID)
    return raw


def _row(tw, name, no):
    require(positive(no) and no in tw.rows[name], shop.BAD_ID)
    return tw.get(name, no)


def _owned(state, key, bag=NORMAL_BAG):
    instance = trade.text_id(key)
    stack = state.get(bag, {}).get(instance)
    require(instance and type(stack) is dict and positive(stack.get('No'))
            and not stack.get('locked') and not stack.get('is_lock'), trade.ERR_NO_STUFF)
    return instance, stack


def _take(state, no, amount, *, key=None, bag=NORMAL_BAG, tradable=False):
    """Consume by item number, or the exact selected instance. Preserve binding."""
    require(positive(no) and positive(amount), shop.BAD_COUNT)
    inventory = state.get(bag, {})
    held = [(iid, obj) for iid, obj in item_entries(inventory)
            if obj['No'] == no and (key is None or iid == key)
            and not obj.get('locked') and not obj.get('is_lock')
            and not (tradable and obj.get('bind'))]
    require(sum(obj['wrap_count'] for _, obj in held) >= amount, life_skills.LACK_STUFF)
    bound = False
    for iid, obj in held:
        count = min(obj['wrap_count'], amount)
        bound |= bool(obj.get('bind'))
        amount -= count
        obj['wrap_count'] -= count
        if not obj['wrap_count']:
            del inventory[iid]
        if not amount:
            break
    return bound


def _pay(state, tw, currency, cost):
    require(type(cost) is int and 0 < cost < 2**63, trade.ERR_PRICE)
    base = state['base']
    if currency in mall.CURRENCIES:
        require(mall._available(base, currency) >= cost, trade.LACK.get(currency, shop.LACK))
        mall._charge(base, currency, cost)
    else:
        require(currency >= 1000 and currency in tw.rows['wealth_token_definition'], shop.FORBIDDEN)
        wallet = base.get('festival_coins', {})
        require(wallet.get(currency, 0) >= cost, shop.LACK)
        wallet[currency] -= cost


def _credit(state, tw, token, value):
    # money_consts: TYPE_TOKEN_GUILD_DKP 7, TYPE_SCHOOL_PLAY_GONGXUN 20.
    if token == 7:
        dest, key = state['base'], 'guild_dkp'
    elif token == 20:
        require(SCHOOL_PLAY in state, shop.FORBIDDEN)
        dest, key = state[SCHOOL_PLAY], 'gongxun'
    else:
        key = mail._token_field(tw, token)
        dest = state['base']
        if key == 'festival_coins':
            dest, key = dest.setdefault(key, {}), token
    require(positive(value) and dest.get(key, 0) + value <= mail.INT64_MAX, shop.LIMIT)
    dest[key] = dest.get(key, 0) + value


def _reward(world, state, number, count=1):
    # reward_pack.py: fixed_stuff, random_stuff_list, gamescore and level gates.
    # The ordinary decoder raises on missing curves instead of paying a preview.
    tw = world.tw
    row = _row(tw, 'rewards', number)
    pack = consumables.roll_reward(tw, row, count, level=state['base']['level'])
    require(pack, shop.FORBIDDEN)
    with bag_disposal.recycling(state, tw) as trial:
        for token, amount in pack.pop('tokens', ()):
            _credit(trial, tw, token, amount)
        if pack:
            mail.apply_reward(world, trial, pack)


_totals = bag_disposal.stack_totals


def apply_recycle(state, tw, previous):
    """Compatibility entry for callers holding an ordinary-bag snapshot."""
    if previous is not None:
        bag_disposal.apply_recycle(state, tw, {NORMAL_BAG: previous})


def _grant_item(state, tw, number, count):
    with bag_disposal.recycling(state, tw) as trial:
        mail.grant_item(trial, tw, number, count)


def set_recycle(state, tw, kind, enabled):
    kind = _text(kind)
    require(type(enabled) in (int, bool) and enabled in (0, 1) and kind in tw.rows['recycle_stuff_items_type'], shop.INVALID)
    group = tw.get('recycle_stuff_items_type', kind)
    require(group['stuff_list'] and all(n in tw.rows['recycle_stuff_items']
                                        for n in group['stuff_list']), shop.FORBIDDEN)
    flags = state[LOCAL].setdefault('recycle', {})
    if enabled:
        flags[kind] = 1
    else:
        flags.pop(kind, None)
    return dict(stuff_type=kind)


def _platform(tw, ident, entity):
    # stuff_service:135,139,145. Local panels pass '-1' (furniture_build:1259).
    # A borrowed station needs its registered owner and price before use.
    platform = _row(tw, 'com_composing_table', ident)
    require(entity in ('-1', b'-1') and not platform.get('borrow_fee'), shop.FORBIDDEN)
    return platform


def _formula_costs(recipe):
    costs = Counter()
    # com_formula[10001,6002] use sparse material vectors. A zero
    # quantity occupies a column but consumes nothing from that tab.
    for no, count in zip(recipe['stuff_id_list'], recipe['stuff_num_list'], strict=True):
        if count == 0:
            continue
        require(positive(no) and positive(count), shop.FORBIDDEN)
        costs[no] += count
    require(costs and 0 <= recipe['rate'] <= 1, shop.FORBIDDEN)
    return costs


def _formula_materials(state, tw, recipe):
    return _materials(state, tw, _formula_costs(recipe))


def _materials(state, tw, costs):
    # A 341xxx number is not proof of the bag: 341146 maps to -1
    # (homeworld), while 341018 maps to 341 (identity).
    materials = []
    for no, count in costs.items():
        root = item_routing.destination(tw, no)
        require(root in item_routing.GRANT_BAGS, shop.FORBIDDEN)
        available = sum(item['wrap_count'] for _, item in item_entries(state.get(root, {}))
                        if isinstance(item, dict) and item.get('No') == no
                        and not item.get('locked') and not item.get('is_lock'))
        require(available >= count, life_skills.LACK_STUFF)
        materials.append((root, no, count))
    return materials


def _known_formula(state, tw, number):
    recipe = _row(tw, 'com_formula', number)
    require(number in tw.get('com_formula_auto_learn', 1)['formula_id_lst']
            or number in state.get('interactcom_skill', {}).get('compose_formula_id_lst', ()),
            shop.FORBIDDEN)
    require(state['base']['school'] not in recipe.get('forbidden_school', ()), shop.FORBIDDEN)
    return recipe


def formula(state, tw, platform, number, entity, now, *, rng=None):
    """com_formula and com_composing_table, not a caller-supplied output."""
    place = _platform(tw, platform, entity)
    recipe = _known_formula(state, tw, number)
    if (recipe.get('type') in (2, 3, 4) and place.get('plat_type') == recipe.get('type')
            and platform in tw.rows.get('life_skills_create_to_use', {})
            and any(recipe.get(k) for k in ('description_power_consume', 'description_durability_consume'))):
        return life_skills.craft_formula(state, tw, platform, number, entity, now, rng=rng)
    skills = state.get('interactcom_skill', {})
    level, kind = recipe['level'], recipe['type']
    require(place.get('sample_type') and place.get('sample_level')
            and any(kind == k and level <= grade for k, grade in
                    zip(place['sample_type'], place['sample_level'], strict=True)), shop.FORBIDDEN)
    if level and not recipe.get('learn_self'):
        learned = skills.get('compose_skill', {}).get(kind)
        require(learned and learned[0] >= level, life_skills.NOT_COLLECTED_SKILL)
    # No free substitute for the workshop's power or durability charge.
    require(not any(recipe.get(k) for k in ('description_power_consume', 'description_durability_consume',
                                              'time_all', 'final_with', 'life_equip_fee')), shop.FORBIDDEN)
    require(not recipe.get('borrow_fee'), shop.FORBIDDEN)
    require(state[LOCAL].get('last_compose', 0) <= now, gifts.COOLDOWN)
    bound = False
    for root, n, count in _formula_materials(state, tw, recipe):
        bound |= _take(state, n, count, bag=root)
    success = (rng or day_play.RANDOM).random() < recipe['rate']
    item = recipe['stuff_no'] if success else recipe.get('fail_stuff_no')
    if item:
        qty = recipe['stuff_count'] if success else 1
        item_routing.grant_stacks(state, tw, [(item, qty)], bind=int(bound), recycle=True)
    elif not success:
        require(not recipe.get('final_fail_stuff'), shop.FORBIDDEN)
    # SERVER_DRAFT_POLICY: reserve the station time until the next call.
    state[LOCAL]['last_compose'] = now + math.ceil(recipe.get('continue_time', 0))
    return dict(No=item or 0, formula_id=number)


def free_formula(state, tw, platform, materials, entity, duration):
    place = _platform(tw, platform, entity)
    require(type(duration) in (int, float) and math.isfinite(duration) and duration >= 0
            and not place.get('free_durability_consume'), shop.INVALID)
    supplied = life_skills._normalize_materials(materials)
    require(supplied, shop.INVALID)
    # com_free_compose_data.type refers to com_free_compose_type. Match the
    # station and one unambiguous ingredient set before making any random roll.
    matches = []
    for no, row in tw.rows['com_free_compose_data'].items():
        if row.get('type') not in place.get('free_id', ()):
            continue
        costs = Counter()
        for n, amount in zip(row['key_stuff'], row['key_stuff_min'], strict=True):
            costs[n] += amount
        if (costs.keys() >= supplied.keys() and all(supplied.get(n, 0) >= c for n, c in costs.items())
                and sum(supplied.values()) >= row.get('all_stuff_total_min', 0)):
            matches.append(no)
    require(len(matches) == 1, life_skills.CANNOT_FIND_SYNTHETIC)
    with bag_disposal.recycling(state, tw) as trial:
        code, items = life_skills.free_compose(trial, tw, matches[0], supplied)
        require(not code, code)
    return dict(formula_id=matches[0], stuffs=items)


def one_key(state, tw, raw_id, now):
    """stuff_service:141–145,239–240. Check the item, never craft on action 15.

    The player chooses the workbench on the second call. Recheck its grade,
    skill, tools, costs and cooldown then, just like rpc_formula_synthetic.
    """
    _, stack = _owned(state, raw_id)
    no = stack['No']
    number = _row(tw, 'stuff_items', no).get('recipe_id')
    require(positive(stack.get('wrap_count')) and positive(number)
            and tw.rows['recipe_to_stuff_no'].get(number, {}).get('stuff_no') == no
            and tw.rows['formula_id_vs_item_mapping'].get(number, {}).get('item_no') == no,
            life_skills.CANNOT_FIND_SYNTHETIC)
    recipe = _known_formula(state, tw, number)
    require(state[LOCAL].get('last_compose', 0) <= now, gifts.COOLDOWN)
    _formula_materials(state, tw, recipe)
    # interact_compose_manager:274–282 requires a truthy interact_id.
    # Use the same local, unborrowed station sentinel as _platform.
    return dict(formula_id=number, interact_id='-1')


def _fragment_recipe(tw, row):
    # stuff_service.can_compound:1316–1327 sends the output. Only the
    # reviewed equipment material, paired meridian seals and dungeon scrolls
    # have a fragment path here. Costumes and separate crafting systems do not.
    costs = row.get('synthesis')
    if row.get('type') != 3 or not costs or row.get('compose'):
        return False
    for no, _ in costs:
        piece = tw.rows['stuff_items'].get(no, {})
        button = tw.rows['stuff_button_config'].get(piece.get('click_button_config'), {})
        if piece.get('compose') != row['no'] or button.get('button1_function') != 52:
            return False
    subtype = row.get('subtype')
    return (subtype == 56 or subtype == 103 and len(costs) == 2
            or subtype == 67 and any(source in asset_safety.load()['lookups']['dungeon_sources']
                                     for source in row.get('new_access_mode_list', ())))


def compound(state, tw, number, count, now):
    # stuff_service:1306 sends item number/count. Refuse to treat a mere
    # stuff_items.compose pointer (often a reversible costume pair) as a price.
    require(positive(count), shop.BAD_COUNT)
    row = _row(tw, 'stuff_items', number)
    if _fragment_recipe(tw, row):
        costs = Counter()
        for piece, units in row['synthesis']:
            require(positive(units), life_skills.CANNOT_FIND_SYNTHETIC)
            costs[piece] += units * count
        require(costs, life_skills.CANNOT_FIND_SYNTHETIC)
        # Verify both halves of 太渊心印 in the jingmai tab before debit.
        materials = _materials(state, tw, costs)
        bound = False
        for root, piece, amount in materials:
            bound |= _take(state, piece, amount, bag=root)
        item_routing.grant_stacks(state, tw, [(number, count)], bind=int(bound), recycle=True)
        return dict(No=number)
    require(count == 1, shop.BAD_COUNT)
    recipes = [(k, r) for k, r in tw.rows['com_formula'].items() if r.get('stuff_no') == number]
    require(len(recipes) == 1, life_skills.CANNOT_FIND_SYNTHETIC)
    key, recipe = recipes[0]
    candidates = [i for i, p in tw.rows['com_composing_table'].items()
                  if recipe['type'] in p.get('sample_type', ()) and not p.get('borrow_fee')]
    require(len(candidates) == 1, shop.FORBIDDEN)
    return formula(state, tw, candidates[0], key, '-1', now)


def _slot(state, number, limit):
    # numerical_plan_switch[1] HD/bin_table/index14#70. PlanSet:1325
    # requests the first missing slot. Plan 1 is unlocked by default.
    require(type(number) is int and 1 <= number <= limit, 181217)
    plans = state.setdefault('numerical_plan', {})
    plans.setdefault(1, {})
    return plans


def plan(state, tw, name, args, now):
    number = args[0]
    rules = tw.get('numerical_plan_switch', 1)
    limit = rules['plan_maxnum']
    plans = _slot(state, number, limit)
    if name == 'numerical_plan_unlock_one':
        require(number == next((n for n in range(2, limit + 1) if n not in plans), None), 181217)
        _pay(state, tw, *rules['new_fee'])
        plans[number] = {}
    else:
        require(number in plans, 181217)
        config = plans[number]
        if name == 'rpc_numerical_plan_set_name':
            label = _text(args[1]).strip()
            require(1 <= len(label) <= rules['planname_max'], 181215)
            config['name'] = label
        else:
            # Same admissible references as imp_personal_plans._numerical_error.
            require(not state.get('combat', {}).get('in_battle'), 181228)
            require(not any(config.get(k) for k in ('zhenfa_no', 'renwuzhi_no',
                                                      'diamond_fangan_no', 'dragon_diamond_plan')), 181228)
            if 'equip_plan' in config:
                from hjyy.sync.p9_equip_deep import iter_items
                worn = dict(iter_items(state.get(WORN, {})))
                require(config['equip_plan'].keys() == worn.keys(), 181224)
                for iid, ref in config['equip_plan'].items():
                    require(not ref['refine_plan'], 181223)
                    require(worn[iid].get('passive_skill', -1) == ref['teji_no'], 181227)
            if 'potential_no' in config:
                require(potential.use_plan(state, tw, config['potential_no']) == potential.ERR_OK, 181219)
            if 'secret_plan_no' in config:
                plans_book = state.get(secret_book.BOOK_ROOT, {}).get('secret_book_plan', {})
                target, active = config['secret_plan_no'], plans_book.get('current_plan', 1)
                if target != active:
                    require(target == 1 or target in plans_book, 181221)
                    require(secret_book.plan_switch(state, tw, target, now) == secret_book.E_SECRET_BOOK_OK, 181221)
            plans['current_plan_no'] = number
    return {}


def change_body(state, tw, args):
    """school_body_change/body_change:79. Preserve school and packed-face consistency.

    change_body_type_data links unlock_stuff to school and trans_school_shape.
    spec_tag distinguishes a gender change from a same-gender body change.
    """
    body, face_data, hair, face, cloth, no = args
    base = state['base']
    school, old = base['school'], base['body_type']
    row = _row(tw, 'stuff_items', no)
    require(type(body) is int and body in tw.get('school_show', school)['bodytype']
            and body != old and row.get('click_button_config') == 101
            and school in row.get('school_require', (school,))
            and base['level'] >= row.get('level_require', 1)
            and not state.get('team', {}).get('team_id')
            and not state.get('combat', {}).get('in_battle'), shop.FORBIDDEN)
    different = BODY_TYPE_GENDER[old] != BODY_TYPE_GENDER[body]
    require(any(r['school'] == school and r['unlock_stuff'] == no
                and old in r['trans_school_shape'] and body in r['trans_school_shape']
                and bool(r.get('spec_tag')) == different
                for r in tw.rows['change_body_type_data'].values()), shop.FORBIDDEN)
    preview = p9_zongpai.school_appearance((school, body, face_data, hair, face, cloth))
    _take(state, no, 1)
    base['body_type'] = body
    p9_zongpai.apply_appearance(state, preview)
    return preview


def item_change(state, tw, name, args, *, now=None):
    if name == 'rpc_gadget_trans_from_stuff':
        # stuff_func:2253, imp_homeworld_gadget:19–25. An invalid source
        # uses errcode.ERR_GADGET_CANNOT_FROM_STUFF (= ERR_INVALID_PARA).
        # Valid furniture still hits text_msg[168038] while housing is closed.
        key = trade.text_id(args[0])
        stack = state.get('homeworld_stuffs_data', {}).get(key) or state.get(NORMAL_BAG, {}).get(key)
        require(key and isinstance(stack, dict) and not stack.get('locked') and not stack.get('is_lock')
                and positive(args[1]) and args[1] <= stack.get('wrap_count', 0)
                and any(v['no'] == stack.get('No') for v in tw.rows['gadget_no2stuff'].values()),
                shop.INVALID)
        from .p13_frozen_fallback import CLOSED
        raise Refused(CLOSED)
    if name == 'rpc_transfer_paimai_stuff':
        # stuff_func.zhenfa_trans_to_bind:903–921. This is a binding action,
        # never an auction or a request to mint a second copy.
        key, stack = _owned(state, args[0], FORMATION)
        no, count = stack['No'], args[1]
        require(no in tw.rows['stuff_item_no_to_type'] and not stack.get('bind'), shop.FORBIDDEN)
        _take(state, no, count, key=key, bag=FORMATION, tradable=True)
        p10_inventory.FormationItems.load(tw).grant(state, no, count, bind=1)
        return dict(No=no)
    key, stack = _owned(state, args[0])
    no = stack['No']
    row = tw.get('stuff_items', no)
    if name == 'rpc_upgrade_stuff':
        # stuff_func:1836–1856 reads catalyst_no[0]. The fallback icon
        # is not sufficient to establish a cost.
        target = row.get('upgraded_stuff_no')
        require(target in tw.rows['stuff_items'] and len(row.get('catalyst_no', ())) == 1, shop.FORBIDDEN)
        consume, count = row['catalyst_no'][0]
        from . import outfits
        if outfits.is_outfit_item(tw.get('stuff_items', target)):
            # 201213/202213 and their permanent upgrades share a view.
            # Remove only the exchanged unit in the quote so other stacks
            # and existing rights still participate in duplicate checks.
            trial = state.copy()
            trial[NORMAL_BAG] = state[NORMAL_BAG].copy()
            trial[NORMAL_BAG][key] = stack.copy()
            _take(trial, no, 1, key=key)
            try:
                outfits.Outfits(tw).check_purchase(trial, target, 1, trade.clock() if now is None else now)
            except outfits.OutfitError:
                raise Refused(shop.FORBIDDEN) from None
        bound = _take(state, no, 1, key=key)
        bound |= _take(state, consume, count)
        item_routing.grant_stacks(state, tw, [(target, 1)], bind=int(bound), recycle=True)
        return dict(No=target)
    if name == 'rpc_swap_stuff':
        # stuff_func.swap_stuff:2177–88. No generic cross-school exchange
        # from the display-only effect_change_stuff list.
        target = args[1]
        cfg = tw.rows.get('fashion_stuff_change_data', {}).get(no, {})
        require(positive(target) and target == cfg.get('school_%d' % state['base']['school']),
                shop.FORBIDDEN)
        bound = _take(state, no, 1, key=key)
        item_routing.grant_stacks(state, tw, [(target, 1)], bind=int(bound), recycle=True)
        return dict(No=target)
    if name == 'rpc_use_stuff_specific':
        # rebate_shop_service:58 sends item_id/count. Only a configured,
        # one-to-one view_exchange_data choice can be spent here.
        option = args[1]
        require(type(option) is dict and set(option) == {'item_id', 'count'}
                and positive(option['count']), shop.INVALID)
        recipe = _row(tw, 'view_exchange_data', option['item_id'])
        require(recipe['parts_id'] == no and len(recipe['cloth_id']) == 1
                and option['count'] <= recipe['exchange_time'], shop.FORBIDDEN)
        used = state[LOCAL].setdefault('visited', {})
        tag = 'view.' + str(option['item_id'])
        require(used.get(tag, 0) + option['count'] <= recipe['exchange_time'], shop.LIMIT)
        bound = _take(state, no, recipe['parts_num'] * option['count'], key=key)
        target, = recipe['cloth_id']
        item_routing.grant_stacks(state, tw, [(target, option['count'])], bind=int(bound), recycle=True)
        used[tag] = used.get(tag, 0) + option['count']
        return dict(No=no)
    # stuff_service:1820 and custom_badge_modify:115,123. No badge text can
    # be used to create a title. Only keyed item notes are retained locally.
    label = _text(args[1], limit=128)
    badge = name == 'rpc_change_badge_text'
    require(row.get('if_engrave') and (not badge or '徽章' in row.get('name', '')), shop.FORBIDDEN)
    notes = state[LOCAL].setdefault('badges' if badge else 'engraving', {})
    if label:
        notes[key] = label
    else:
        notes.pop(key, None)
    return dict(No=no)


def quick_launch(state, tw, no):
    # bag_handler:35,115 and the ordinary quick-drug priority fields.
    _row(tw, 'stuff_items', no)
    require(any(item['No'] == no for _, item in item_entries(state.get(NORMAL_BAG, {}))),
            trade.ERR_NO_STUFF)
    settings = state.setdefault(item_settings.DATA, {})
    for call in ('rpc_set_drug_blood', 'rpc_set_drug_magic'):
        if not item_settings._eligible(tw, item_settings.CALLS[call], no, state['base']['level']):
            continue
        keys = item_settings.FIELDS[call]
        current = [settings.get(k, -1) for k in keys[2:]]
        slots = [no] + [v for v in current if v not in (no, -1)]
        settings.update(item_settings.updated(tw, call, (settings.get(keys[0], False),
            settings.get(keys[1], 0.5), slots[:len(current)]), state['base']['level'],
            {no}, settings))
        return {}
    raise Refused(shop.FORBIDDEN)


def _offer(tw, raw):
    if type(raw) in (str, bytes):
        text = _text(raw, limit=10)
        require(text.isascii() and text.isdecimal() and str(int(text)) == text, shop.BAD_ID)
        raw = int(text)
    return _row(tw, 'tlshop_items', raw)


def _limited_offer(state, tw, cfg, sid, row, count, now):
    """Quote without charging or opening boxes. Validate every possible payout."""
    if (not row or row['id'] != sid or row.get('weight', 0) <= 0
            or state['base']['level'] < max(cfg['unlock_level'], row.get('recommend_level', 0))
            or not positive(row['real_price']) or not positive(row['purchase_limit'])):
        return None
    token, qty = row['purchase_gift']
    if qty and token != cfg['huachuan_fanli_currency_id']:
        return None
    real, _ = day_play.split_bound(row['stuff_no'], tw)
    if mall.check_purchase(state, tw, real, count, now):
        return None
    return dict(No=row['stuff_no'], price=row['real_price'], original_price=row['original_price'],
                currency_type=row['currency_type'], count_limit=row['purchase_limit'])


def _off_cooldown(state, row, now):
    last = state[LOCAL].get('shop_last', {}).get(row['id'])
    return last is None or now - last >= row.get('purchase_cd', 0)


def _prune_limited(state, tw, now):
    # TimeLimitShopService:60–76 iterates the entire map. Removing a sort key
    # alone leaves an unsafe legacy offer visible after login. Never reset sales.
    limited = state[fields.LIMITED]
    cfg = tw.get('tlshop_settings', 1)
    for key in list(limited):
        if not key.isdecimal():
            continue
        sid = int(key)
        row = tw.rows['tlshop_items'].get(sid)
        quote = _limited_offer(state, tw, cfg, sid, row, 1, now)
        if (key not in limited['item_sort_list'] or not quote
                or (not limited[key].get('count') and not _off_cooldown(state, row, now))
                or any(limited[key].get(k) != v for k, v in quote.items())):
            del limited[key]
    limited['item_sort_list'] = list(dict.fromkeys(
        k for k in limited['item_sort_list'] if k.isdecimal() and k in limited))


def _refresh_limited(state, tw, now):
    """activity_time_limit_shop_handler:44 only shows a live window.
    TimeLimitShopService:21 reports an impression *after* the offers exist.
    SERVER_DRAFT_POLICY: no campaign selection algorithm is archived. Keep
    deterministic positive-weight recommendations and the original deadline.
    """
    cfg = tw.get('tlshop_settings', 1)
    limited = state[fields.LIMITED]
    if now < limited['ts_start']:
        return
    if now < limited['ts_end']:
        _prune_limited(state, tw, now)
        if len(limited['item_sort_list']) >= cfg['recommend_sum']:
            return
    if state['base']['level'] < cfg['unlock_level']:
        return
    book = state[LOCAL]
    if now >= limited['ts_end']:
        # No client campaign sampler is shipped. Back off failed selection
        # attempts using tlshop_settings.recommend_frequency.
        if 'last_recommend' in book and now - book['last_recommend'] < cfg['recommend_frequency']:
            return
        book['last_recommend'] = now
        limited = dict(ts_start=now, ts_end=now + cfg['last_time'],
                       item_sort_list=[], reward_stages=limited['reward_stages'])
    for sid, row in sorted(tw.rows['tlshop_items'].items()):
        # A removed offer may already have sold in this window even when
        # its row has no purchase_cd. Never create another copy at count 0.
        if (str(sid) in limited or book.get('shop_last', {}).get(sid, -1) >= limited['ts_start']
                or not _off_cooldown(state, row, now)):
            continue
        quote = _limited_offer(state, tw, cfg, sid, row, 1, now)
        if quote:
            limited[str(sid)] = dict(quote, count=0)
            limited['item_sort_list'].append(str(sid))
            if len(limited['item_sort_list']) == cfg['recommend_sum']:
                break
    if not limited['item_sort_list']:
        limited.update(ts_start=-1, ts_end=-1)
    state[fields.LIMITED] = limited


def open_shop(state, tw, raw, now):
    require(state['base']['level'] >= tw.get('tlshop_settings', 1)['unlock_level'], shop.LEVEL)
    _offer(tw, raw)
    _refresh_limited(state, tw, now)
    return {}


def buy_limited(state, tw, raw, count, now):
    cfg = tw.get('tlshop_settings', 1)
    limited = state[fields.LIMITED]
    require(limited['ts_start'] <= now < limited['ts_end'], shop.CLOSED)
    row = _offer(tw, raw)
    sid = row['id']
    offer = limited.get(str(sid))
    require(offer and str(sid) in limited['item_sort_list'], shop.FORBIDDEN)
    require(positive(count) and offer['count'] + count <= row['purchase_limit'], shop.LIMIT)
    quote = _limited_offer(state, tw, cfg, sid, row, count, now)
    require(quote and all(offer.get(k) == v for k, v in quote.items()), shop.FORBIDDEN)
    require(_off_cooldown(state, row, now), gifts.COOLDOWN)
    _pay(state, tw, row['currency_type'], row['real_price'] * count)
    _grant_item(state, tw, row['stuff_no'], count)
    token, qty = row['purchase_gift']
    if qty:
        _credit(state, tw, token, qty * count)
    offer['count'] += count
    state[LOCAL].setdefault('shop_last', {})[sid] = now
    return dict(sid=str(sid), count=count)


def claim_stage(world, state, stage):
    row = _row(world.tw, 'tlshop_reward_stage', stage)
    cfg = world.tw.get('tlshop_settings', 1)
    progress = state['base'].get('festival_coins', {}).get(cfg['huachuan_fanli_currency_id'], 0)
    claimed = state[fields.LIMITED]['reward_stages']
    require(stage not in claimed, gifts.ALREADY)
    require(progress >= row['stage_progress'], gifts.NOT_READY)
    _reward(world, state, row['reward'])
    claimed.append(stage)
    return {}


def cheap_gift(state, tw):
    # daily_buy_service.tehui_buy:22 and shopping_cart_cheap_gift[1].
    # SERVER_DRAFT_POLICY: daily 05:00 cap; no additional timeline in index.
    row = tw.get('shopping_cart_cheap_gift', 1)
    book = state[LOCAL]
    require(book.get('cheap', 0) < row['limit_num'], p10_inventory.CART_USED)
    _pay(state, tw, *row['price'])
    _grant_item(state, tw, *row['thbox_stuffs'])
    book['cheap'] = book.get('cheap', 0) + 1
    return {}


def stall_quote(tw, number, price=None, count=1, *, scene=None):
    row = _row(tw, 'stall_items', number)
    cfg = tw.get('stall_type_info', row['type'])
    require(scene is None or scene in cfg['scene'], cfg['ERROR_STALL_SPACE_ERROR'])
    chosen = row['price'] if price is None else price
    require(positive(chosen) and row['price_lower_limit'] <= chosen <= row['price_upper_limit'],
            trade.ERR_PRICE)
    require(positive(count) and count <= row.get('buy_once_limit', 1), shop.BAD_COUNT)
    return dict(price=chosen, currency_type=row['currency_no'], item_no=number)


def recommend(tw, args, host):
    # sale_service_base:72, common_shop_service:172. SERVER_DRAFT_POLICY:
    # quote a local listed price only, never query another shard.
    mode, number, server = args
    require(type(server) is int and host == server and positive(number), shop.INVALID)
    require(type(mode) in (int, str, bytes), shop.INVALID)
    if number in tw.rows['stall_items']:
        return stall_quote(tw, number)
    prices = set()
    for group, key in ((trade.PEDDLER, 'price'), (trade.MARKET, 'init_price')):
        row = tw.rows[group.items].get(number)
        if not row or row.get('serve_level', 1) > 129 or not positive(row.get(key)):
            continue
        matches = tw.rows[group.name + '_search_items'].get(row.get('name'))
        if matches and number not in matches['stuff_no']:
            continue
        prices.add(row[key])
    require(len(prices) == 1, trade.ERR_SEARCH_NO)
    return dict(price=prices.pop(), item_no=number, mall_type=mode)


def _day_week(tw, now):
    today = day_play.game_day(tw, now)
    return today.toordinal(), today.toordinal() - today.weekday()


def pursue_limit(tw, now):
    """yueli_pursue_common[1]: read the dated ceiling, never mint missing points."""
    cfg = tw.get('yueli_pursue_common', 1)
    elapsed = (day_play.game_day(tw, now) - date(*cfg['first_time'])).days
    return cfg['initial_max'] + max(0, elapsed // 7) * cfg['add_per_week']


def refresh(data, tw, now, *, login=False):
    """One local 05:00 day and Monday week. Called before gifts.login.

    SERVER_DRAFT_POLICY: a missing last-online timestamp gives no absence.
    Re-login on the same game day never advances return tasks or refreshes
    limits. An offline-work claim requires the work system's recorded debt.
    """
    fields.restore(data)
    book, old = data[LOCAL], data[fields.RETURN]
    day, week = _day_week(tw, now)
    if day < book.get('day', 0):
        return
    if week > book.get('week', 0):
        if book.get('week'):
            data.get('money_limit_data', {}).get('bag', {}).pop(1027, None)
            data[fields.REN] = dict(quests={}, right_count=0, has_fetch_stuff=0)
            data[fields.DI] = dict(quests={}, npc_quest_count={}, process=0, process_allow_navi=0,
                                   start_ts=0, cost_ts=0, process_start_ts=0, last_score=0)
            data[fields.TIAN] = dict(auth_ts=0, score=0, collect_cnt=0)
            for key in ('ren_answers', 'di_answers', 'chests', 'dishi_pause', 'pve_claims'):
                book.pop(key, None)
            pve = data.get('pvp_level', {})
            if any(k in pve for k in ('pve_score', 'pve_tasks', 'pve_box')):
                pve.update(pve_score=0, pve_tasks={}, pve_box={}, pve_last_refresh=now)
        book.update(week=week, pursue_limit=pursue_limit(tw, now))
    if day > book.get('day', 0):
        book.get('events', {}).pop('today_richang_exp', None)
        if book.get('day'):
            cfg = tw.get('tlshop_settings', 1)
            if cfg['huachuan_fanli_reset_cycle'] == 1:
                data[fields.LIMITED]['reward_stages'].clear()
                data['base'].get('festival_coins', {}).pop(cfg['huachuan_fanli_currency_id'], None)
        book.update(day=day, cheap=0)
    ren = data[fields.REN]
    if (not ren['quests'] and not ren['right_count'] and not ren['has_fetch_stuff']
            and not book.get('ren_answers') and _exam_available(data, tw, now, 29)):
        cfg = tw.get('keju_config', 0)
        _issue_questions(tw, book, ren, 'ren_answers', cfg['first_question_bank'],
                         cfg['first_question_number'])
    limited = data[fields.LIMITED]
    if login:
        _refresh_limited(data, tw, now)
    elif limited['ts_end'] > 0 and limited['ts_end'] <= now:
        data[fields.LIMITED] = dict(ts_start=-1, ts_end=-1,
                                    reward_stages=limited['reward_stages'], item_sort_list=[])
    if not login or day <= book.get('last_login', 0):
        return
    end = data.get(ONLINE, {}).get('ts_last_cal', 0)
    absent = max(0, day - day_play.game_day(tw, end).toordinal()) if 0 < end < now else 0
    book['last_login'] = day
    afk = tw.get('afk_config', 1)
    level = data['base']['level']
    # avatar/afk_player:36,51,61. The old return entrance is disabled when
    # logon_reward_open is zero. Keep its recorded progress for old saves.
    if absent >= afk['tag_days'] and level >= afk['min_level']:
        if absent >= afk['reset_days']:
            old.update(points=0, rewards={}, day_reward={}, total_days=0)
        old.update(afk_days=min(afk['max_day'], absent), afk_time=now, is_afk=True)
    if old['is_afk'] and old['total_days'] < afk['max_day']:
        old['total_days'] += 1
        old['each_day_time'] = now
        old['points'] += afk['daily_login_token_reward']
    cfg = tw.get('resident_afk_conf', 1)
    period = next((days for _, low, high, days in cfg['tag_id'] if low <= absent <= high), None)
    if period and level >= cfg['min_level'] and day >= book.get('resident_until', 0):
        book.update(resident_start=day, resident_until=day + period, resident_days=0,
                    resident_tasks={}, resident_tokens={})
        data['base'].get('festival_coins', {}).pop(cfg['token'], None)
    if day < book.get('resident_until', 0):
        book['resident_days'] += 1


def afk_reward(world, state, name, value):
    tw = world.tw
    old, book = state[fields.RETURN], state[LOCAL]
    require(positive(value), shop.BAD_ID)
    if name == 'afk_receive_day_reward':
        # avatar/afk_player:94 and afk_consts. The switch is checked even if
        # the client still knows the legacy request.
        require(old['is_afk'] and tw.get('afk_config', 1)['logon_reward_open'], 110221)
        require(value <= old['total_days'], 118153)
        require(value not in old['day_reward'], 118152)
        _reward(world, state, _row(tw, 'afk_day_reward', value)['logon_reward'])
        old['day_reward'][value] = 1
    elif name == 'afk_receive_reward':
        require(old['is_afk'], 110221)
        stages = {n for row in tw.rows['afk_day_to_point'].values()
                  if row['day_num'] <= old['afk_days'] for n in row['stage_id']}
        cfg = _row(tw, 'afk_points', value)
        require(value in stages and cfg['token_num'] <= old['points'], 110223)
        require(value not in old['rewards'], 110222)
        _reward(world, state, cfg['reward_id'])
        old['rewards'][value] = 1
    else:
        require(book.get('resident_start', 0) <= book['day'] < book.get('resident_until', 0),
                gifts.NOT_READY)
        cfg = tw.get('resident_afk_conf', 1)
        if name == 'afk_task_finish_rec_tasks_reward':
            row = _row(tw, 'resident_task_sysd', value)
            require(value not in book['resident_tasks'], gifts.ALREADY)
            condition = tw.get('resident_finish_condition', row['task_finish_condition'])
            # Only conditions already provable from the server checkpoint.
            require(state['base']['level'] >= row.get('lv', 0)
                    and (condition.get('days', 0) and condition['days'] <= book['resident_days']
                         or condition.get('in_guild') and state.get('guild', {}).get('guild_id')),
                    gifts.NOT_READY)
            _reward(world, state, row['task_reward'])
            book['resident_tasks'][value] = book['day']
        else:
            price = dict(cfg['rwd_token'])
            points = state['base'].get('festival_coins', {}).get(cfg['token'], 0)
            require(value in price and value <= min(points, cfg['token_max']), gifts.NOT_READY)
            require(value not in book['resident_tokens'], gifts.ALREADY)
            _reward(world, state, price[value])
            book['resident_tokens'][value] = book['day']
    return {}


def recover(world, state, args):
    """offline_work_reward_shop:57 and offline_work_reward_item:222/250.

    The work engine records owed counts. Time offline alone is not proof of
    work. Ordinary and premium recovery consume the SAME count.
    """
    tw = world.tw
    no = args[0]
    row = _row(tw, 'offline_work_reward_back_mode', no)
    work = state[fields.WORK]
    if len(args) == 1:
        owed = work['reward_to_be_received_map']
        require(no in owed and positive(owed[no]), gifts.NOT_READY)
        _reward(world, state, owed.pop(no))
        if no in work.get('work_mode_saving', {}):
            work['work_mode_saving'][no]['has_reward'] = False
    else:
        _, count, mode = args
        require(type(mode) is int and mode in (1, 2) and positive(count), shop.BAD_COUNT)
        suffix = 'nor' if mode == 1 else 'per'
        owed = work['reward_back']
        require(count <= min(owed.get(no, 0), row['max_reward_num']), gifts.NOT_READY)
        require(all(key + suffix in row for key in ('cost_toke_type_', 'cost_toke_num_', 'reward_num_')),
                shop.FORBIDDEN)
        _pay(state, tw, row['cost_toke_type_' + suffix], row['cost_toke_num_' + suffix] * count)
        _reward(world, state, row['reward_num_' + suffix], count)
        owed[no] -= count
    return dict(work_mode_no=no)


def weekly(world, state, idx):
    # npc_shop_new1:1135–1165 displays actual weekly earned money, not
    # spendable wallet balance. Never accept a reward number from the client.
    cfg = world.tw.get('money_recycle_conf2', 1027)
    require(positive(idx) and idx == cfg['no'], shop.BAD_ID)
    amount, reward, _ = cfg['icon_limit']
    earned = state.get('money_limit_data', {}).get('bag', {}).get(cfg['currency_type'], 0)
    book = state[LOCAL]
    require(earned >= amount, gifts.NOT_READY)
    require(book.get('week_claim') != book['week'], gifts.ALREADY)
    _reward(world, state, reward)
    book['week_claim'] = book['week']
    return {}


def recycle_box(state, tw, no, count, now):
    # stuff_func:3030 sends the box number. money_recycle_conf2 records
    # matching item_name/price arrays and the final recovery timestamp.
    cfg = tw.get('money_recycle_conf2', 1027)
    require(now < datetime(*cfg['recover_time'], tzinfo=day_play.TZ).timestamp(), shop.CLOSED)
    prices = dict(zip(cfg['item_name'], cfg['price'], strict=True))
    require(positive(count) and positive(no) and no in prices, shop.BAD_COUNT)
    _pay(state, tw, cfg['currency_type'], prices[no] * count)
    _grant_item(state, tw, no, count)
    return dict(No=no)


def coupon(world, state, stage, now):
    # welfare_newperson_fund_util:58,146; oldperson_help_config
    # HD/bin_table/index182#48 activity_require and stuff_percent[1..6].
    # Only server-booked coupon counts may vest, never grant on item possession.
    limits = (100, 250, 400, 550, 700)
    require(positive(stage) and stage <= len(limits), shop.BAD_ID)
    cfg = world.tw.get('welfare_newperson_help_config', 1)
    window = cfg['activity_valid_time']
    start, end = (datetime(*v, tzinfo=day_play.TZ).timestamp() for v in window)
    # welfare_newperson_fund_util:17–28,123–131 uses an open interval,
    # and days from server opening to creation (05:00), not days since login.
    require(start < now < end, shop.CLOSED)
    opened = getattr(getattr(getattr(world, 'app', None), 'config', None), 'server_open_ts', None)
    created = state['base'].get('create_time')
    require(positive(opened) and positive(created) and opened <= created <= now
            and (day_play.game_day(world.tw, created) - day_play.game_day(world.tw, opened)).days
            >= cfg['behind_days'], shop.CLOSED)
    book = state[LOCAL]
    require(stage == book.get('coupon', 0) + 1, gifts.ALREADY)
    require(state.get('misc', {}).get('coupon_liveness', 0) >= limits[stage - 1], gifts.NOT_READY)
    grants = {}
    for idx, count in book.get('coupons', {}).items():
        # Rows 1-3 vest in fifths; rows 4/5/6 vest at stages 1/3/5.
        qty = ((count * stage // 5 - count * (stage - 1) // 5) if idx in (1, 2, 3)
               else count if {4: 1, 5: 3, 6: 5}.get(idx) == stage else 0)
        if qty:
            grants[world.tw.get('coupon_id2stuff', idx)['stuff_related']] = qty
    require(grants, gifts.NOT_READY)
    bag_disposal.grant_reward(world, state, {'stuffs': grants})
    book['coupon'] = stage
    return {}


def pve_progress(world, state, task, progress, *, take_box=None):
    """Server-only completion hook. No inbound wanfa event can award a box.

    aojian_service:211–228 reads ONE box_id/score and tasks[k].finish.
    The current projection stores integer progress and claims only. Neither
    pve_task.refresh_task weights nor a shared threshold identify a player's
    assigned task or box. Both must come from trusted server activity code.
    """
    tw = world.tw
    row = _row(tw, 'pve_task', task)
    pve = state.get('pvp_level', {})
    require(state['base']['school'] in row['menpai'] and state['base']['level'] >= row['level']
            and positive(progress) and task in pve.get('pve_tasks', {}), shop.FORBIDDEN)
    current, score = pve['pve_tasks'][task], pve.get('pve_score', 0)
    require(type(current) is int and 0 <= current <= row['jindu']
            and type(score) is int and score >= 0, shop.FORBIDDEN)
    updated = min(row['jindu'], current + progress)
    if current < updated == row['jindu']:
        score += row['score']
    if take_box is not None:
        box = _row(tw, 'pve_box', take_box)
        require(box['rank'] == pve.get('pve_level', 1) and score >= box['score'], gifts.NOT_READY)
        require(not pve.get('pve_box'), gifts.ALREADY)
        week = state[LOCAL]['week']
        _reward(world, state, box['reward'])
        pve['pve_box'] = {take_box: week}
    pve['pve_tasks'][task] = updated
    pve['pve_score'] = score


def _exam_available(state, tw, now, play):
    # play_index[29,30,31]: 天选初试、复试、终试. Never accept client time.
    cfg = tw.get('play_index', play)
    local = datetime.fromtimestamp(now, day_play.TZ)
    return (state['base']['level'] >= cfg['require_level']
            and local.isoweekday() in cfg['require_open_date'] and any(
                0 <= now - local.replace(hour=h, minute=m, second=0, microsecond=0).timestamp()
                < cfg['require_duration'] * 3600 for h, m in cfg['require_open_time']))


def _issue_questions(tw, book, target, key, banks, count):
    # common/util/answers:23–36,72–98 samples normal questions without
    # replacement. The client shuffles labels but submits the original
    # one-based index (chushi_panel:64,272–277; dishi_panel_new:138–140).
    def pool():
        prefixes = tuple(f'{n}_' for n in banks)
        return tuple(qid for qid, row in tw.rows['quest_data'].items()
                     if qid.startswith(prefixes) and row.get('question_bank_no') == qid
                     and not row.get('timu_leixing') and row.get('question')
                     and row.get('right_answer') and row.get('wrong_answer_1'))

    candidates = generation_index(tw, 'keju.questions', tuple(banks), pool)
    if target['quests']:
        candidates = [qid for qid in candidates if qid not in target['quests']]
    if not positive(count) or count > len(candidates):
        return
    questions = day_play.RANDOM.sample(candidates, count)
    target['quests'].update(dict.fromkeys(questions, 0))
    book.setdefault(key, {}).update(dict.fromkeys(questions, 1))


def exam(state, tw, name, args, now, scene):
    """keju_renshi_handler:46/82 and keju_dishi_handler:49/103/194/465–477.

    Only compare an already-issued question to a server key. Rewards 2016/2017
    need unavailable gold_id/exp_id curves. No simulated points, buffs, final
    exam admission or leaderboard position follow from the answer callback.
    """
    cfg = tw.get('keju_config', 0)
    book = state[LOCAL]
    ren, di, tian = state[fields.REN], state[fields.DI], state[fields.TIAN]
    if name == 'keju_tianshi_fetch_reward_info':
        return dict(reward_info=dict(score=tian['score'], collect_cnt=tian['collect_cnt']), rank_info={})
    if name == 'keju_tianshi_collect':
        require(_exam_available(state, tw, now, 31), shop.CLOSED)
        eid = _text(args[0])
        require(scene in tw.get('play_index', 31)['instance_no'] and tian['auth_ts']
                and tian['collect_cnt'] < cfg['meiren_zuiduo_baoxiang']
                and book.get('chests', {}).get(eid) in cfg['third_pass_chest_no'], shop.FORBIDDEN)
        del book['chests'][eid]
        tian['collect_cnt'] += 1
        return {}
    first = '_renshi_' in name
    require(_exam_available(state, tw, now, 29 if first else 30), shop.CLOSED)
    if name == 'rpc_keju_renshi_fetch_stuff':
        # chushi_panel:343–350 only fetches after the last question.
        require(len(ren['quests']) == cfg['first_question_number'] and all(ren['quests'].values())
                and not book.get('ren_answers') and ren['right_count'] >= cfg['first_pass_conditon']
                and not ren['has_fetch_stuff'],
                gifts.NOT_READY)
        _grant_item(state, tw, cfg['first_pass_quest_item'], 1)
        ren['has_fetch_stuff'] = 1
        return {}
    if not first:
        require(scene == cfg['second_judger_scene'], shop.FORBIDDEN)
        if name == 'rpc_keju_dishi_try_to_start':
            require(not di['start_ts'] and ren['has_fetch_stuff']
                    and any(r['No'] == cfg['second_check_item']
                            for _, r in item_entries(state.get(TASK_BAG, {}))), gifts.NOT_READY)
            if not di['quests'] and not book.get('di_answers'):
                _issue_questions(tw, book, di, 'di_answers', cfg['second_question_bank'],
                                 sum(cfg['npc_dati_shuliang']))
            require(book.get('di_answers') and di['quests'], shop.FORBIDDEN)
            # keju_dishi_handler:182,324–325 and dishi_panel_new:70 use
            # process directly as a zero-based index into the two tuples.
            di.update(start_ts=now, process=0, process_start_ts=now, process_allow_navi=0,
                      cost_ts=0, last_score=0, npc_quest_count={})
            return {}
        require(di['start_ts'] and 0 <= di['process'] < len(cfg['second_judgers_no']), gifts.NOT_READY)
        if name != 'rpc_keju_dishi_abandon':
            require(0 <= now - di['start_ts'] and now - di['start_ts'] + di['cost_ts']
                    < cfg['fushi_chaoshi_shijian'], shop.CLOSED)
        if name == 'rpc_keju_dishi_start_reconfirm':
            require(book.get('dishi_pause'), gifts.NOT_READY)
            book.pop('dishi_pause')
            di['process_start_ts'] = now
            return {}
        if name == 'rpc_keju_dishi_abandon':
            di.update(start_ts=0, process=0, process_allow_navi=0, quests={})
            book.pop('di_answers', None)
            book.pop('dishi_pause', None)
            return {}
        require(not book.get('dishi_pause'), shop.FORBIDDEN)
        if name == 'rpc_keju_dishi_temporary_exit':
            book['dishi_pause'] = now
            return {}
        if name == 'rpc_keju_dishi_allow_navi':
            gate = cfg['fushi_zidongxunlu_fashi']
            require(now >= di['process_start_ts'] + gate, gifts.NOT_READY)
            di['process_allow_navi'] = 1
            return {}
        if name == 'rpc_keju_dishi_play_stuff_skill':
            require(positive(args[0]) and args[0] in cfg['keju_daoju_ku'], shop.BAD_ID)
            # No trusted target/action binding. Never consume or grant a buff.
            require(book.get('events', {}).get('keju.item') == args[0], shop.FORBIDDEN)
            _take(state, args[0], 1)
            del book['events']['keju.item']
            return {}
    target = ren if first else di
    answers = book.get('ren_answers' if first else 'di_answers', {})
    qid, answer = _text(args[0]), args[1]
    require(positive(answer) and target['quests'].get(qid) == 0 and qid in answers, shop.BAD_ID)
    row = tw.get('quest_data', qid)
    require(answer <= 1 + sum(bool(row.get(f'wrong_answer_{i}')) for i in (1, 2, 3)), shop.BAD_ID)
    correct = answer == answers.pop(qid)
    target['quests'][qid] = answer
    if first:
        ren['right_count'] += int(correct)
    else:
        di['last_score'] += cfg['right_score'] * int(correct)
        if not correct:
            di['cost_ts'] += cfg['second_wrong_penalty']
            # dishi_panel_new:139–141 advances the counter only for a
            # correct choice. Replace a missed question without reusing IDs.
            _issue_questions(tw, book, di, 'di_answers', cfg['second_question_bank'], 1)
        idx = di['process']
        counts = di['npc_quest_count']
        counts[idx] = counts.get(idx, 0) + int(correct)
        if counts[idx] >= cfg['npc_dati_shuliang'][idx]:
            di.update(process=idx + 1, process_start_ts=now, process_allow_navi=0)
    return dict(quest_id=qid, is_right=correct)


def _gift_target(codec, args, kind):
    if kind == 'request_send_stuff_item_message':
        require(type(args[1]) is dict, shop.INVALID)
        raw = args[1].get('to_pid')
    elif kind == 'rpc_present_stuff2':
        raw = args[2]
    else:
        raw = args[0]
    return codec.parse(raw)


def _active(row, now):
    if 'end_time' in row:
        end = datetime(*row['end_time'], tzinfo=day_play.TZ)
        require(now < end.timestamp(), trade.ERR_EXPIRED)
    require(not row.get('is_temporary'), shop.FORBIDDEN)


def _message_item(tw, no, *, send):
    # send_and_get_service:19–33 and the paired row_idx/list_group_idx indexes.
    row = _row(tw, 'mapping_from_item_to_sending_info' if send
               else 'mapping_from_item_to_requirment_info', no)
    cfg = tw.get('stuff_item_send_config' if send else 'stuff_item_request_config', row['row_idx'])
    key = 'donate' if send else 'request'
    idx = row['list_group_idx']
    require(no in cfg[key + '_item_list'][idx] and not cfg.get('gameplay_id')
            and not row['gameplay_id'], shop.FORBIDDEN)
    return min(row['max'], cfg[key + '_item_limit'][idx]), cfg


class Transfer:
    """Local friend-only delivery. All cross-character checks repeat in SQL.

    SERVER_DRAFT_POLICY: one instance/recipient per correspondence. No transfer
    of bound, expired, equipment or mutable items. A full destination bag leaves
    the parcel in escrow. Friendship flowers record the gift, not another copy
    of the same consumable, and do not simulate marriage bonuses.
    """
    def __init__(self, app, owner, name, args, op, now):
        self.tw, self.host, self.owner = app.world.tw, app.config.server_id, owner
        self.peer = _gift_target(app.codec, args, name)
        require(self.peer != owner, trade.ERR_SELF)
        self.name, self.args, self.op, self.now = name, args, op, now
        self.day = _day_week(self.tw, now)[0]
        self.max_sent = self.max_received = self.max_pair = None
        self.delay = self.anonymous = 0
        self.favor = 0
        self.bound = False
        self.parcel = None

    def change(self, state):
        tw, args, name = self.tw, self.args, self.name
        key = None
        if name == 'request_send_stuff_item_message':
            self.kind, self.no, self.count = 'beg', args[0], 1
            limit, cfg = _message_item(tw, self.no, send=False)
            channel = args[1].get('channel')
            choices = cfg['request_channel_list']
            require(positive(channel) and channel in choices, shop.INVALID)
            self.delay = cfg['request_channel_cd'][choices.index(channel)]
            self.max_sent = limit
            _active(tw.get('stuff_items', self.no), self.now)
            # Do not forward a client-supplied arbitrary chat payload.
            return dict(stuff_no=self.no, message_dict={'to_pid': args[1]['to_pid']})
        if name == 'rpc_send_gift_send_gift':
            self.kind = 'gift'
            _, host, self.no, self.count, anonymous = args
            require(positive(self.no) and self.no in tw.get('gift_stuffs', 'friend')['item_nos']
                    and type(anonymous) in (bool, int) and anonymous in (0, 1), shop.INVALID)
            self.anonymous = int(anonymous)
        elif name == 'rpc_present_send_present':
            self.kind = 'present'
            # email_send:774–804 builds {instance_id: count}. Friend way=2.
            _, selected, title, content, way, info = args
            require(type(selected) is dict and len(selected) == 1 and type(way) is int and way == 2
                    and type(info) is dict, shop.FORBIDDEN)
            _text(title, limit=128)
            _text(content, limit=1024)
            (iid, self.count), = selected.items()
            key, item = _owned(state, iid)
            self.no, host = item['No'], self.host
        else:
            self.kind = 'donate'
            if name == 'rpc_present_stuff2':
                iid, self.count, _, host, email, chat = args
                key, item = _owned(state, iid)
                self.no = item['No']
                # An external email/chat challenge isn't a local authorization.
                require(not email and not chat, shop.FORBIDDEN)
            else:
                _, host, self.no, self.count, message, detail = args
                require(type(detail) is dict and not detail, shop.FORBIDDEN)
                _text(message, limit=256)
            self.max_sent, _ = _message_item(tw, self.no, send=True)
            self.max_received, _ = _message_item(tw, self.no, send=False)
        require(type(host) is int and host == self.host and positive(self.count), shop.INVALID)
        row = _row(tw, 'stuff_items', self.no)
        _active(row, self.now)
        require(self.count <= row.get('wraplimit', 1), shop.BAD_COUNT)
        if self.kind == 'present':
            require(2 in row.get('as_a_gift', ()) and any(
                self.no in items for items in tw.get('email_send_stuffs', 2)['stuff_groups'].values()),
                shop.FORBIDDEN)
            rule = tw.get('present_type_config', 2)
            self.max_sent, self.max_received = rule['total_gift_max'], rule['receive_max']
            self.max_pair = tw.get('present_config', 2)['separate_gift_max']
            self.minimum = tw.get('present_config', 2)['min_favor']
            for token, qty in rule['cost_num']:
                _pay(state, tw, token, qty)
            if row.get('pack_fee'):
                token, qty = row['pack_fee']
                _pay(state, tw, token, qty * self.count)
            self.bound = bool(row.get('bind_on_gift'))
        _take(state, self.no, self.count, key=key, tradable=True)
        if self.kind == 'gift':
            # stuff_items[360005,360006,360998] describe a bilateral increase;
            # send_gift_service:40 looks up friend_value and the item count.
            require(positive(row.get('friend_value')), shop.FORBIDDEN)
            self.favor = row['friend_value'] * self.count
            return dict(gift_no=self.no, gift_num=self.count, friend_value=self.favor)
        number = self.no + day_play.BIND_OFFSET if self.bound else self.no
        # Check the template here. trade.claim routes delivery to the recipient’s bag.
        NormalItems.load(tw).limits(self.no)
        self.parcel = dict(items={number: self.count})
        return dict(stuff_no=self.no, stuff_count=self.count)

    def commit(self, db, entity, _saved):
        require(entity == self.owner and db.in_transaction, shop.INVALID)
        active = db.execute('SELECT 1 FROM avatars WHERE id=? AND server_id=? AND remove_ts=0',
                            (self.peer, self.host)).fetchone()
        require(active and friends.are_friends(db, entity, self.peer), shop.FORBIDDEN)
        blocked = db.execute('SELECT 1 FROM chat_contacts WHERE blocked=1 AND '
                             '((owner=? AND peer=?) OR (owner=? AND peer=?))',
                             (entity, self.peer, self.peer, entity)).fetchone()
        require(not blocked, shop.FORBIDDEN)
        pair = sorted((entity, self.peer))
        if self.kind == 'gift':
            changed = db.execute(
                'INSERT INTO b1_friend_favor(first_id,second_id,points) VALUES (?,?,?) '
                'ON CONFLICT(first_id,second_id) DO UPDATE SET points=points+excluded.points '
                'WHERE points<=?', (*pair, self.favor, mail.INT64_MAX - self.favor))
            require(changed.rowcount == 1, shop.LIMIT)
        elif self.kind == 'present':
            # friend_service:1450,1475-89 and send_present_float:100-114:
            # min_favor is a LEVEL. The point ranges belong to another wave.
            # SERVER_DRAFT_POLICY: require a verified server record. Never
            # substitute raw points or an incoming way/receiver_info field.
            level = db.execute('SELECT verified_level FROM b1_friend_favor '
                               'WHERE first_id=? AND second_id=?', pair).fetchone()
            require(level and level[0] >= self.minimum, shop.FORBIDDEN)
        scope = (self.day, self.kind)
        def used(where, *params):
            item = '' if self.kind == 'present' else ' AND item=?'
            values = () if self.kind == 'present' else (self.no,)
            return db.execute('SELECT COALESCE(sum(amount),0) FROM b1_gifts '
                              'WHERE day=? AND kind=? AND ' + where + item,
                              (*scope, *params, *values)).fetchone()[0]
        if self.max_sent is not None:
            require(used('sender=?', entity) + self.count <= self.max_sent, shop.LIMIT)
        if self.max_received is not None:
            require(used('recipient=?', self.peer) + self.count <= self.max_received, shop.LIMIT)
        if self.max_pair is not None:
            require(used('sender=? AND recipient=?', entity, self.peer) + self.count <= self.max_pair,
                    shop.LIMIT)
        if self.kind == 'beg':
            last = db.execute("SELECT max(stamp) FROM b1_gifts WHERE kind='beg' AND sender=? AND item=?",
                              (entity, self.no)).fetchone()[0]
            require(last is None or self.now >= last + self.delay, gifts.COOLDOWN)
        elif self.kind == 'donate':
            # Mark a corresponding pending request once, if it exists.
            db.execute("UPDATE b1_gifts SET fulfilled=1 WHERE op=(SELECT op FROM b1_gifts "
                       "WHERE kind='beg' AND sender=? AND recipient=? AND day=? AND item=? "
                       "AND fulfilled=0 ORDER BY stamp LIMIT 1)", (self.peer, entity, self.day, self.no))
        inserted = db.execute('INSERT OR IGNORE INTO b1_gifts '
            '(op,sender,recipient,kind,item,amount,stamp,day,anonymous) VALUES(?,?,?,?,?,?,?,?,?)',
            (self.op, entity, self.peer, self.kind, self.no, self.count, self.now, self.day, self.anonymous))
        require(inserted.rowcount == 1, gifts.ALREADY)
        if self.parcel:
            ledger.queue_parcel(db, self.op, self.peer, self.parcel)


def favor_projection(db, owner, codec):
    rows = db.execute('SELECT first_id, second_id, points FROM b1_friend_favor '
                      'WHERE (first_id=? OR second_id=?) AND points>0', (owner, owner))
    return {codec.wire(b if a == owner else a): points for a, b, points in rows}


def gift_history(db, owner, codec, host, sent):
    # send_gift_consts MAX_SEND_GIFT_RECORD_LEN=50. send_gift_record fields.
    side = 'sender' if sent else 'recipient'
    records = db.execute('SELECT sender,recipient,item,amount,stamp,anonymous FROM b1_gifts '
                         "WHERE kind!='beg' AND " + side + '=? ORDER BY stamp DESC,rowid DESC LIMIT 50',
                         (owner,))
    return [dict(from_pid=codec.wire(sender) if sent or not anonymous else b'',
                 from_hostnum=host, to_pid=codec.wire(recipient), to_hostnum=host,
                 gift_no=no, gift_num=amount, record_time=stamp)
            for sender, recipient, no, amount, stamp, anonymous in records]


def shop_action(state, tw, name, args, now):
    from . import p10_fuben_shop
    # basic_shop_consts:13 = collection shop,16 = dungeon shop,
    # 20 = DIY dungeon. Do not let custom dungeons bill an ordinary NPC.
    kind = args[0]
    require(type(kind) is int, shop.INVALID)
    if kind == p10_fuben_shop.SHOP:
        p10_fuben_shop.refresh(state, tw, now)
        if name == 'rpc_shop_try_refresh':
            # common_shop_service:22 only checks periods. Paid replacement
            # belongs to rpc_fuben_shop_try_refresh in imp_p10_fuben_shop.
            return {}
        require(type(args[1]) is list and len(args[1]) == 2, shop.INVALID)
        code = p10_fuben_shop.buy(state, tw, *args[1], now)
        require(not code, code)
        return {}
    require(kind == 13 and name == 'rpc_shop_buy_ex', shop.FORBIDDEN)
    require(type(args[1]) is list and len(args[1]) == 2, shop.INVALID)
    number, count = args[1]
    row = _row(tw, 'collection_shop_items', number)
    require(positive(count) and count <= row['limit'], shop.BAD_COUNT)
    # No confirmed period-10 reset. SERVER_DRAFT_POLICY: lifetime lower bound.
    sales = state[LOCAL].setdefault('visited', {})
    key = 'collection.' + str(number)
    require(sales.get(key, 0) + count <= row['limit'], shop.LIMIT)
    _take(state, row['currency_no'], row['price'] * count)
    _grant_item(state, tw, row['stuff_no'], row['stuff_num'] * count)
    sales[key] = sales.get(key, 0) + count
    return {}


def wanfa(world, player, mid, event, payload):
    """jqg_fn:111,140 and jqg_zwg:64,86 request read-only UI refreshes.

    imp_wanfa:17 resolves data.mid, then forwards event/data only. No
    inbound message can modify the encounter, credit damage or pay a box.
    """
    from .p12_combat_dungeon_gaps import _instance
    event = _text(event, limit=32)
    require(type(mid) in (bytes, str) and mid and type(payload) is dict, shop.INVALID)
    require(getattr(world, 'dungeons', None) and getattr(world, 'teams', None), shop.FORBIDDEN)
    inst = _instance(world, player)
    require(inst is not None, shop.FORBIDDEN)
    if event == 'reset_player_pos':
        # imp_moving_airwall:43,141–151,178–179 sends the owner id and
        # this avatar's id. wanfa_tieguchen_boss_qiangzhen[56010] belongs
        # to 铁孤城. Never use a public spawn or a client-supplied point.
        pid = player.actor.entity.wire_id
        require(payload == {'target_id': pid}, shop.INVALID)
        require(inst.spaceno == player.actor.body.spaceno == 2104 and not inst.destroyed
                and pid in inst.members_in_space and not inst.wipe_in_progress
                and not player.combat.dead and not player.pending, shop.FORBIDDEN)
        no = world.tw.get('instance_guide', inst.spaceno)['kill_boss_id']
        boss = inst.boss_actors.get(no)
        require(no == 56010 and boss and boss.template == no and boss.entity.wire_id == mid
                and inst.monsters.get(boss.guid) is boss and not boss.body.retired
                and boss.body.died is None and boss.body.hate and inst.boss_in_combat,
                shop.FORBIDDEN)
        # SERVER_DRAFT_POLICY: reuse the third encounter's authored
        # teleport (event 48), without respawning, advancing or rewarding.
        point = world.tw.get('spaces.s2104.event', 48)
        return dict(reset=(point['tele_des'], point['tele_face']))
    require(not payload and event in ('hp_cd', 'mf_bb_num'), shop.INVALID)
    if event == 'hp_cd':
        row = world.tw.get('wanfa_jqg_funv', 2806001)
        no, source, target = row['boss1_no'], 'cd', 'cd'
    else:
        row = world.tw.get('wanfa_jqg_zwg', 2807301)
        no, source, target = row['boss_no'], 'fields', 'nums'
    current = getattr(inst, 'b1_encounters', {}).get(no)
    require(current and current.get('mid') == mid and source in current, shop.FORBIDDEN)
    return dict(wanfa_no=str(row['id']), event=event, data={'mid': mid, target: current[source]})
