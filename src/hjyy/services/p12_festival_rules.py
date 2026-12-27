"""TW 63.1.1.79 festival transforms. Only detached inventory and ledger data.

Shared item routing, binding offsets, weighted RewardPack decoding and currency
types follow consumables, mail and mall. SERVER_DRAFT_POLICY: the GM calendar
replaces the expired sale dates for active shops only. Exchange grace is
limited to explicit exchange components, never a second purchase window.
"""
from dataclasses import dataclass
from random import Random, SystemRandom

from hjyy.sync.gifts import RED
from . import chapter, consumables, day_play, mail, mall, stacks
from .tables import positive
from .task_items import NORMAL_BAG, item_entries
from .tw_data import generation_index

# common/errcode, exchange_activity_consts:5–20. Exchange uses 1 for success,
# unlike imp_festival_shop and imp_festival_activity which compare to ERR_OK=0.
CLOSED, NOT_STARTED, ENDED = 107013, 121018, 121019
EXCHANGE_OK, EXCHANGE_MAX, LACK_STUFF, NO_BOX = 1, 121020, 121021, 122290
COMMIT_LIMIT, COMMIT_MISSING = 800177, 800176  # festival_compose:260–265
RNG = SystemRandom()
SHOP = 'rpc_festival_shop_buy'
SIGN = 'rpc_festival_activity_signin_get_reward'
ONLINE = 'rpc_new_year_reward_fetch_reward'
TASK = 'rpc_try_receive_festival_activity_task'
REDEEM = 'exchange_activity_exchange'
WINTER = 'activity_exchange_new'
CHOOSE = 'rpc_zongzi_choose_taste'
COMMIT = 'rpc_zongzi_exchange'
COMPOSE = 'rpc_activity_general_compose'
TOKEN = 'token_exchange_get_reward'
REBATE = 'new_year_rebate_fetch2'
DRAW = 'rpc_view_lottery'
SUBPOOL = 'rpc_view_lottery_subpool'
HIGH_REBATE = 'rpc_tk_rebate_get_reward'
# Service-local actions. Never add them to the client RPC directory.
BOX = 'use_box'
FINISH = 'finish_cycle'
ABANDON = 'abandon_cycle'
# Reuse TaskService:1063,1160–1161,1518. No new RPC or client coordinates.
OBJECTIVES = {k: chapter.rules.REQUESTS[k] for k in (
    'finish_npc_dialog', 'try_finish_task_event', 'finish_task_position')}
RING_ACTIONS = frozenset((FINISH, ABANDON, *OBJECTIVES))


class Refused(ValueError):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def require(condition, code=mall.INVALID, reason='invalid_argument'):
    if not condition:
        raise Refused(code, reason)


def _period(row, day):
    # common_shop_item and mall_consts.COUPON_LIMIT_PERIOD_MAP.
    unit = row.get('limit_period', 0)
    if unit == 10:
        return 0
    if unit == 0:
        return day.toordinal()
    if unit == 1:
        return day.toordinal() - day.weekday()
    if unit == 2:
        return day.replace(day=1).toordinal()
    raise Refused(mall.FORBIDDEN, 'unsupported_period')


def _digits(args):
    return all(positive(v) and v <= (1 << 31) - 1 for v in args)


def hongbao_send_error(tw, state, args, modes, now):
    """festival_bag_send_popup:241,378,399,592,706 and festival_bag_consts.

    Only item-backed sends use this RPC. In particular config 30 uses
    hongbao_request_bw_home_estate_send (homeland_world_service:1773).
    The local festival engine has no verified recipient or payout ledger.
    """
    if len(args) != 5:
        return mall.INVALID
    number, count, message, password, extra = args
    if (not _digits((number, count)) or type(extra) is not dict
            or extra.keys() - {'added_player_info'} or type(extra.get('added_player_info', {})) is not dict):
        return mall.INVALID
    row = tw.rows['festival_bag_config'].get(number)
    if not row or row['id'] != number or not row.get('item_id') or row.get('item_construct'):
        return 131029  # ERR_INVALID_HONGBAO_TYPE
    if count > row.get('max_one_time', 1):
        return 121036  # ERR_HONGBAO_BATCH_LIMIT
    if type(message) is not bytes or type(password) is not bytes:
        return mall.INVALID
    try:
        text = message.decode('utf-8')
    except UnicodeDecodeError:
        return 121038  # ERR_INVALID_MSG
    low, high = row.get('content_limit', (0, 20))
    if not low <= len(text) <= high or (message if row.get('speech_recognition') else b'') != password:
        return 121038
    red = state[RED]
    if day_play.game_day(tw, red['hongbao_refresh_time']) >= day_play.game_day(tw, now):
        if red['hongbao_current_send'].get(number, 0) + count > row['max_give']:
            return 121028  # ERR_SELF_SEND_MAX_LIMIT
    if row.get('is_guild_member') and not state.get('guild', {}).get('gid'):
        return 121025  # ERR_NOT_IN_GUILD
    if row['activity_id'] not in modes:
        return 121032  # ERR_NOT_DURING_ACTIVITY
    held = sum(s['wrap_count'] for _, s in item_entries(state[NORMAL_BAG]) if s['No'] == row['item_id'])
    if held < count:
        return 121035  # ERR_ITEM_NOT_ENOUGH
    return mall.FORBIDDEN  # No verified local delivery. Never consume the stack.


@dataclass(frozen=True, slots=True)
class Request:
    name: str
    args: tuple
    mode: int
    ref: int
    once: str = ''


def resolve(catalog, window, name, args, now):
    """Select by the real selector, not by an arbitrary client-supplied mode."""
    phase = window.phase(now)
    require(phase in ('running', 'exchange_only'), CLOSED, 'inactive')
    r, selected = catalog.tw.rows, window.modes
    ref, key, candidates = 0, '', ()
    if catalog.plugin_rpcs.get(name) in selected:
        require(phase == 'running', ENDED, 'exchange_only')
        mode = catalog.plugin_rpcs[name]
        return Request(name, args, mode, mode)
    if name == SHOP:
        shop, ref, count = args[:3]
        require(_digits((shop, ref, count)))
        require(phase == 'running' or shop in window.exchange_shops, ENDED, 'not_exchange')
        candidates = [m for m in selected if shop in catalog.shop_modes.get(m, ())]
    elif name in (REDEEM, WINTER):
        ref, count = args
        require(_digits(args))
        # festival_exchange:96–98,185 sends activity_id. Winter:329 sends row id.
        if name == REDEEM:
            require(ref == r['exchange_activity'][1]['activity_id'], NO_BOX, 'bad_activity')
            ref = 1
        row = r['exchange_activity'].get(ref)
        require(row and (name == REDEEM or 'data_index' in row), NO_BOX, 'bad_exchange')
        candidates = (row['activity_id'],)
    elif name == TOKEN:
        ref, idx = args
        require(_digits(args))
        item = r['token_exchange_reward'].get(ref)
        require(item and item['data_index'] == idx)
        key = f'token.{idx}.{ref}'
        candidates = [m for m in selected if idx in catalog.tokens.get(m, ())]
    elif name == ABANDON:
        ref = args[0]
        require(positive(ref))
        candidates = [m for m in selected if ref in catalog.loops.get(m, ())]
    else:
        require(phase == 'running', ENDED, 'exchange_only')
        if name in (SIGN, ONLINE):
            require(_digits(args))
            ref = args[0]
            candidates = (ref,)
            if name == SIGN:
                require(catalog.modes.get(ref, {}).get('sign_no') in r['festival_activity_signin_reward'])
                key = f'sign.{ref}.{args[1]}'
            else:
                require(ref in r['festival_online_reward'])
                key = f'online.{ref}'
        elif name in (TASK, FINISH, *OBJECTIVES):
            ref = args[0]
            require(positive(ref))
            candidates = [m for m in selected if ref in catalog.loops.get(m, ())]
        elif name in (CHOOSE, COMMIT):
            require(_digits(args))
            candidates = [m for m in selected if m in catalog.commits and
                          (name == CHOOSE or args[0] == m)]
            if name == CHOOSE:
                require(args[0] in (1, 2))
            else:
                require(args[1] == 1)
        elif name == COMPOSE:
            table_id, materials, tag, step, ref = args
            require(_digits((table_id, ref)) and tag in ('-1', b'-1')
                    and type(step) is int and step == 0 and type(materials) is dict)
            rule = r['festival_common_compose_config'].get(ref)
            require(rule and rule['compose_id'] == table_id)
            candidates = (rule['festival_id'],)
        elif name == REBATE:
            ref = args[0]
            require(positive(ref))
            item = r['festival_rebate'].get(ref)
            require(item)
            candidates = [m for m in selected if item['data_index'] in catalog.rebates.get(m, ())]
            key = f'rebate.{ref}'
        elif name == HIGH_REBATE:
            ref = args[0]
            require(positive(ref))
            # festival_box_rebate_service:29,32–57 requires both token_reward_main
            # and token_reward_conf. Never substitute the preview or grant an ID.
            eligible = [i for i, v in r['festival_high_token_rebate'].items()
                        if v['fanli_id'] == ref and set(v['shop_id']) & window.shops.keys()]
            require(eligible and ref in r['festival_no_2_twid'])
            raise Refused(mall.FORBIDDEN, 'missing_token_reward_definition')
        elif name in (DRAW, SUBPOOL):
            require(_digits(args) and args[0] in (1, 10))
            candidates = [m for m in selected if catalog.lottery.get(m)]
        elif name == BOX:
            ref, _, count = args
            require(_digits((ref, count)))
            shop = catalog.box_shop(ref)
            candidates = [m for m in selected if catalog.boxes.get(m) == ref or shop is not None and any(
                window.shops.get(i) == shop for i in catalog.shop_modes.get(m, ()))]
    matches = [m for m in candidates if m in selected]
    require(matches, CLOSED, 'inactive_selector')
    # Two historical panels may both reference the identical sale index.
    require(len(matches) == 1 or name in (SHOP, BOX), mall.FORBIDDEN, 'ambiguous_selector')
    return Request(name, args, matches[0], ref or matches[0], key)


def _consume(state, number, count, err=LACK_STUFF):
    """Only unreserved stacks, bound first. Preserve all other instance fields."""
    bag = state.get(NORMAL_BAG, {})
    available = sorted(((k, x) for k, x in item_entries(bag)
                        if x.get('No') == number and not x.get('lock') and not x.get('is_lock')),
                       key=lambda pair: (-pair[1].get('bind', 0), pair[1]['index']))
    require(positive(count) and sum(x['wrap_count'] for _, x in available) >= count,
            err, 'insufficient_materials')
    for key, stack in available:
        use = min(stack['wrap_count'], count)
        consumables._deduct(state, key, number, use)
        count -= use
        if not count:
            break


def balance(tw, base, currency):
    # money_consts:38,224 TYPE_TOKEN_HONGFu is a dedicated base field.
    if currency == 25:
        return base.get('token_hongfu', 0)
    if currency in mall.CURRENCIES:
        return mall._available(base, currency)
    require(currency in tw.rows['wealth_token_definition'], mall.FORBIDDEN, 'unknown_token')
    return base.get('festival_coins', {}).get(currency, 0)


def _spend(state, tw, currency, price):
    # festival_sale_service:686–691 chooses a currency, otherwise a stuff count.
    require(type(currency) is int and positive(price) and price < 2**63)
    if currency != 25 and currency not in mall.CURRENCIES and currency not in tw.rows['wealth_token_definition']:
        require(currency in tw.rows['stuff_items'], mall.FORBIDDEN, 'unknown_currency')
        _consume(state, currency, price)
    else:
        base = state['base']
        require(balance(tw, base, currency) >= price, mall.LACK.get(currency, mall.LACK_MONEY),
                'insufficient_currency')
        if currency in mall.CURRENCIES:
            mall._charge(base, currency, price)
        elif currency == 25:
            base['token_hongfu'] -= price
        else:
            base['festival_coins'][currency] -= price


def _reward(tw, number, level, count=1, *, task_time=None):
    # rewards.fixed_stuff, random_stuff_list, gamescore, sub_reward_list use
    # the same explicit decoder as normal bags. zxtx_* are presentation lists.
    if task_time is None:
        row = tw.get('rewards', number)
    else:
        from .p12_growth_trade_gaps import reward_row
        # SERVER_DRAFT_POLICY: as in cycled_tasks._school_reward, exp_id
        # alone cannot establish an experience amount. Preserve explicit
        # grants only, using the selected row, never its display preview.
        chosen = reward_row(tw, number, task_time)
        row = {k: v for k, v in chosen.items() if k not in (
            'exp_id', 'sid', 'reward_replace_weekday', 'reward_replace_time')}
    require(row.get('id') == number, mall.FORBIDDEN, 'invalid_reward')
    if 'zxtx_stuff_no' in row:
        row = {k: v for k, v in row.items() if k not in ('zxtx_stuff_no', 'zxtx_stuff_view_no')}
    try:
        pack = consumables.roll_reward(tw, row, count, level=level)
    except ValueError as exc:
        raise Refused(mall.FORBIDDEN, 'unsupported_reward_columns') from exc
    require(pack, mall.FORBIDDEN, 'empty_reward')
    return pack


def _materials(tw):
    # festival_common_compose_main:127–130,241,250–253,325 select one
    # item per tag. Match exact ingredient multisets to the existing table.
    result = {}
    for row in tw.rows['com_free_compose_data'].values():
        needs = row.get('key_stuff', ())
        costs = row.get('key_stuff_min', ())
        if needs and len(needs) == len(costs):
            key = tuple(sorted(zip(needs, costs)))
            result[key] = None if key in result else row
    return result


def _commit_recipe(rows, activity, choice, seed, day):
    # Avatar.festival_commit:30–58 and common_utility.get_random_weight:81–92.
    # Use an isolated MT generator so a recipe cannot reseed other draws.
    options = [entry for entry in activity['random_group']
               if rows['festival_commit_mode'][entry[0]].get('zongzi_type') == choice]
    require(options, mall.FORBIDDEN, 'choose_taste_first')
    value = seed + day.year * 10000 + day.month * 100 + day.day
    return Random(value).choices(options, weights=[o[1] for o in options])[0][0]


def _shop_options(data):
    # festival_box_sale_scene:681–690, festival_shop_sale:2074,2134. A
    # deduction request is never silently turned into a full-price purchase.
    require(type(data) is dict)
    opts = {}
    for raw, value in data.items():
        key = raw.decode('ascii') if type(raw) is bytes and raw.isascii() else raw
        require(key in ('immediate_use', 'token_deduction_on', 'common_deduction_on',
                        'is_use_discount', 'is_special_discount') and key not in opts
                and type(value) in (bool, int) and value in (0, 1))
        require(key == 'immediate_use' or not value, mall.FORBIDDEN, 'unsupported_discount')
        opts[key] = value
    return bool(opts.get('immediate_use'))

def add_projection(view, catalog, window, ledger, now):
    """Generate the same client state on purchase, day change and fresh login."""
    r = catalog.tw.rows
    day = day_play.game_day(catalog.tw, now)
    today = day.toordinal()
    visible = window.public(catalog, now)
    view['activity_open_info'][window.festival_id] = visible
    shop = view['festival_shop_data']
    sale_ids = {ref for ref, _, _ in ledger.items('buy')} | set(window.dynamic_limits)
    for sid in sale_ids:
        row = catalog.sales[sid]
        if row['data_index'] not in window.shops.values():
            continue
        shop[sid] = dict(ID=sid, count=ledger.get('buy', sid, _period(row, day)),
                         accum_used_cnt=ledger.get('accum', sid),
                         accum_refresh_ts=ledger.get('bought_ts', sid),
                         dynamic_limit=window.dynamic_limits.get(sid, 0))
    view['festival_rebate_data']['today_total'] += ledger.get('spent', 0, today)
    for mode in window.modes:
        if window.phase(now) == 'running':
            for seq in catalog.loops.get(mode, ()):
                number = ledger.get('ring', seq, today)
                if number:
                    tid = str(seq)
                    view['p12_festival_rings'][tid] = number
                    view['doing'] = chapter.DOING
                    view.setdefault('rings', {})[tid] = _cycle_entry(
                        seq, number, ledger.get('finish', mode, today),
                        ledger.get('ring_ts', seq, today), today)
                    view.setdefault('progress', {})[tid] = {
                        field: (1 if field == chapter.rules.EVENT else True)
                        for field in OBJECTIVES.values()
                        if ledger.get(field, seq, today) == number}
        if mode in catalog.commits:
            view['festival_commit'].update(seed_orig=ledger.get('seed', mode),
                choose_type=ledger.get('taste', mode), commit_ts=ledger.get('commit_ts', mode),
                commit_count=ledger.get('commit', mode, today))
        if mode in catalog.exchanges and 1 in catalog.exchanges[mode]:
            view['exchange_activity'].update(last_exchange_time=ledger.get('exchange_ts', 1),
                                             exchange_times=ledger.get('exchange', 1, today))
        if 'signin' in catalog.mode_info[mode].components:
            view['festival_signin'][mode] = dict(
                signin_day=sum(1 for n, _, _ in ledger.items('login') if n == mode),
                reward=sorted(n for n, _, _ in ledger.items(f'sign.{mode}')))
        if ledger.get('online', mode):
            view['new_year']['login_reward'][mode] = True
            view['new_year']['login_reward_cnt'][mode] = ledger.get('online', mode)
        for kind in ('accept', 'finish'):
            times = ledger.get(kind, mode, today)
            if times:
                view['festival_activity'][f'everyday_{kind}_times'][mode] = times
        for i in catalog.lottery.get(mode, ()):
            pool = r['cloth_lottery_config'][i]['fenqu_reward']
            view[f'part_lot_{pool}'] = dict(count=1 + ledger.get('draw', i))
        for idx in catalog.tokens.get(mode, ()):
            view['token_exchange'][idx] = dict(data_index=idx, reward_get_dict={
                n: True for n, _, _ in ledger.items('token') if r['token_exchange_reward'][n]['data_index'] == idx})
    for rid, _, _ in ledger.items('rebate'):
        view['new_year']['new_year_rebate'][rid] = True
        if choice := ledger.get('choice', rid):
            view['new_year']['choose_rebate'][rid] = [choice]
    for idx in window.shops.values():
        if idx in r['festival_multi_box']:
            view['fuyue_box_fashion'] = dict(data_index=idx, unlock_fashion={
                n: True for n in r['festival_multi_box'][idx]['stuff_id'] if ledger.get('cloth', n)})


def _cycle_entry(sequence, number, done, now, today):
    return dict(No=sequence, ID=str(sequence), round=1, total_cnt=done, random_list=[],
                random_result=-1, ring_task_no=number, last_play_timestamp=now, game_day=today)


class Transaction:
    """This object's only mutations are to the checkpoint draft and detached counters."""
    def __init__(self, world, catalog, window, ledger, request, now, state, rng=RNG):
        self.world, self.catalog, self.window = world, catalog, window
        self.tw, self.rows = catalog.tw, catalog.tw.rows
        self.ledger, self.request = ledger, request
        self.now, self.state, self.rng = now, state, rng
        self.day = day_play.game_day(self.tw, now)
        self.today = self.day.toordinal()
        self.mode, self.ref = request.mode, request.ref
        self.base = state['base']
        self.level = self.base['level']
        self.packs = []
        self.detail = {}

    def execute(self):
        row = self.catalog.modes[self.mode]
        goto = self.rows['goto_btn_config'].get(row.get('goto_id'), {})
        require(self.level >= goto.get('min_level', 0), mall.LACK_LEVEL, 'level')
        name = self.request.name
        actions = {
            SHOP: self.buy, SIGN: self.sign, ONLINE: self.online, TASK: self.accept,
            REDEEM: self.exchange, WINTER: self.exchange, COMMIT: self.commit_items,
            CHOOSE: self.choose, COMPOSE: self.compose, REBATE: self.rebate,
            TOKEN: self.token, DRAW: self.draw, SUBPOOL: self.draw, BOX: self.box,
            FINISH: self.finish, ABANDON: self.abandon,
            **dict.fromkeys(OBJECTIVES, self.objective),
        }
        actions[name](*self.request.args)
        return self.result()

    def result(self):
        pack = consumables.combine(self.packs) if self.packs else {}
        if pack:
            mail.apply_reward(self.world, self.state, pack)
        return dict(name=self.request.name, mode=self.mode, ref=self.ref,
                    reward=pack, data=self.detail)

    def award(self, reward_id, count=1):
        self.packs.append(_reward(self.tw, reward_id, self.level, count))

    def stuff(self, no, amount):
        require(positive(no) and positive(amount))
        self.packs.append({'stuffs': [[no, amount]]})

    def buy(self, shop, sid, count, *optional):
        """festival_sale_service:56,76,89,105,130–145,296–298,315,337–362."""
        idx = self.window.shops.get(shop)
        row = self.catalog.sales.get(sid)
        require(row and row['data_index'] == idx and sid in self.catalog.sale_index[idx]['stuffs'],
                mall.MALL_NO, 'wrong_shop')
        require(not self.catalog.blocked_box(row['stuff_no']), mall.FORBIDDEN, 'unverified_box_progress')
        immediate = _shop_options(optional[0]) if optional else False
        require(self.level >= row.get('level_limit', 0), mall.LACK_LEVEL, 'level')
        require(not row.get('school_limit') or self.base['school'] in row['school_limit'],
                mall.FORBIDDEN, 'school')
        require(not row.get('require_change_school') or self.base.get(
            'school_change_info', {}).get('last_school'), mall.FORBIDDEN, 'school_change')
        require(not any(row.get(k) for k in ('require_zongpai', 'change_to_goto_button',
                'platform_specific', 'unlock_progress', 'special_stuff', 'deduction_type',
                'speicial_price_time')), mall.FORBIDDEN, 'special_shop_rule')
        require(positive(row['price']) and positive(row['stuff_no']), mall.FORBIDDEN, 'missing_price')
        # The GM window is the scoped, shifted onsell/offsell window. The two
        # absolute source times are never rewritten. An inverted row is invalid.
        if row.get('onsell_time') and row.get('offsell_time'):
            require(row['onsell_time'] < row['offsell_time'], CLOSED, 'invalid_sale_window')
        period = _period(row, self.day)
        cap = self.window.dynamic_limits.get(sid, row.get('limit'))
        if cap is not None:
            require(self.ledger.get('buy', sid, period) + count <= cap, mall.BUY_LIMIT, 'personal_limit')
        shared = self.window.server_limits.get(sid)
        if shared is not None:
            require(self.ledger.get('sold', sid, shared=True) + count <= shared,
                    mall.BUY_LIMIT, 'realm_limit')
        total = row['price'] * count
        _spend(self.state, self.tw, row['currency_no'], total)
        if row['currency_no'] == 0:
            self.ledger.add('spent', 0, total, self.today)
        if immediate:
            if row.get('auto_use'):
                units, rid = row['auto_use']
                # Client-immediate packs carry explicit multiplicity and reward.
                self.award(rid, units * count)
                self._record_drops(idx, row['stuff_no'], self.packs[-1])
            else:
                self._open_boxes(idx, row['stuff_no'], count)
        else:
            self.stuff(row['stuff_no'], count)
        if row.get('reward_id'):
            self.award(row['reward_id'], count)
        self.ledger.add('buy', sid, count, period)
        self.ledger.add('accum', sid, count)
        self.ledger.put('bought_ts', sid, self.now)
        self.ledger.add('sold', sid, count, shared=True)
        self.detail.update(count=count, currency=row['currency_no'], cost=total, immediate=immediate)

    def sign(self, mode, day):
        sign = self.catalog.modes[mode]['sign_no']
        rewards = dict(self.tw.get('festival_activity_signin_reward', sign)['reward'])
        days = sum(1 for n, _, _ in self.ledger.items('login') if n == mode)
        require(day in rewards and day <= days, CLOSED, 'not_signed_in')
        require(not self.ledger.get(f'sign.{mode}', day), mall.BUY_LIMIT, 'already_claimed')
        self.award(rewards[day])
        self.ledger.put(f'sign.{mode}', day, 1)
        self.detail['day'] = day

    def online(self, mode):
        cfg = self.tw.get('festival_online_reward', mode)
        require(cfg['event_id'] == mode and not self.ledger.get('online', mode),
                mall.BUY_LIMIT, 'already_claimed')
        self.award(cfg['award_stuff'])
        self.ledger.add('online', mode, 1)

    def exchange(self, selector, count):
        row = self.tw.get('exchange_activity', self.ref)
        period = _period(row, self.day)
        cap = row.get('max_num', row.get('limit'))
        require(positive(cap) and self.ledger.get('exchange', self.ref, period) + count <= cap,
                EXCHANGE_MAX, 'exchange_limit')
        for number in row['need_item_list']:
            _consume(self.state, number, count)
        self.stuff(row['reward_item_id'], count)
        self.ledger.add('exchange', self.ref, count, period)
        self.ledger.put('exchange_ts', self.ref, self.now)
        self.detail['count'] = count

    def choose(self, choice):
        # exchange_activity_consts:28–30 and festival_choose_zongzi:120.
        prev = self.ledger.get('taste', self.mode)
        require(not prev or prev == choice, mall.FORBIDDEN, 'taste_locked')
        if not prev:
            self.ledger.put('taste', self.mode, choice)
            # SERVER_DRAFT_POLICY: a private, stable seed per character/batch.
            self.ledger.put('seed', self.mode, self.rng.getrandbits(31))

    def commit_items(self, mode, count):
        setup = self.tw.get('festival_commit', self.catalog.commits[mode])
        recipe = _commit_recipe(self.rows, setup, self.ledger.get('taste', mode),
                                self.ledger.get('seed', mode), self.day)
        entry = self.tw.get('festival_commit_mode', recipe)
        require(entry.get('switch') and self.ledger.get('commit', mode, self.today)
                + count <= entry['limit_num'], COMMIT_LIMIT, 'daily_commit_limit')
        for number, amount in entry['need_item_list']:
            _consume(self.state, number, amount * count, COMMIT_MISSING)
        self.stuff(*entry['reward_item_id'])
        self.ledger.add('commit', mode, count, self.today)
        self.ledger.put('commit_ts', mode, self.now)
        self.detail['recipe'] = recipe

    def compose(self, table, materials, tag, step, idx):
        cfg = self.tw.get('festival_common_compose_config', idx)
        require(len(materials) == cfg['tag'] and _digits(materials)
                and all(type(v) is int and v == 1 for v in materials.values()))
        require(self.ledger.get('compose', idx, self.today) < cfg['compose_limit'],
                mall.BUY_LIMIT, 'compose_limit')
        for tag_id in range(1, cfg['tag'] + 1):
            options = self.tw.get('festival_compose_stuff', f'{idx}_{tag_id}')
            require(options['compose_id'] == idx and len(materials.keys() & set(options['item'])) == 1)
        recipes = generation_index(self.tw, 'p12.compose', None, lambda: _materials(self.tw))
        recipe = recipes.get(tuple(sorted(materials.items())))
        require(recipe and recipe['all_stuff_total_min'] == len(materials)
                and len(recipe['final_suc_stuff']) == 1, mall.FORBIDDEN, 'missing_recipe')
        for number, amount in materials.items():
            _consume(self.state, number, amount)
        # SERVER_DRAFT_POLICY: a failed craft has no cost and no consolation
        # grant. Raising here rolls back the detached materials and quota.
        require(self.rng.random() < recipe['rate'], mall.FORBIDDEN, 'compose_failed')
        self.award(recipe['final_suc_stuff'][0])
        self.ledger.add('compose', idx, 1, self.today)
        self.detail.update(obtained_no=list(recipe['final_suc_stuff']), compose_index=idx)

    def token(self, idx, shop):
        # festival_activity_shop_service:351–363 compares cumulative points.
        # No debit is specified for this threshold claim.
        rule = self.tw.get('token_exchange_setting', shop)
        row = self.tw.get('token_exchange_reward', idx)
        require(balance(self.tw, self.base, rule['currency']) >= row['total_token'],
                mall.LACK_MONEY, 'token_progress')
        require(not self.ledger.get('token', idx), mall.BUY_LIMIT, 'already_claimed')
        for no, count in row['stuff_no_list']:
            self.stuff(no, count)
        self.ledger.put('token', idx, 1)

    def rebate(self, ref, select):
        # festival_rebate_service:32–47,68–76,96 reads actual point balances.
        row = self.tw.get('festival_rebate', ref)
        idx = row['data_index']
        require(ref in self.tw.get('festival_rebate_data_index', idx)['rebates'])
        currency = self.tw.get('festival_rebate_intro', idx)['token_id']
        require(balance(self.tw, self.base, currency) >= row['total_token'],
                mall.LACK_MONEY, 'rebate_progress')
        require(not self.ledger.get('rebate', ref), mall.BUY_LIMIT, 'already_claimed')
        for no, count in row.get('stuff_no_list', ()):
            self.stuff(no, count)
        if options := row.get('choose_stuff_no_list'):
            # Only an explicitly identified item in this tier is selectable.
            require(positive(select) and select in dict(options), mall.INVALID, 'rebate_selection')
            self.stuff(select, dict(options)[select])
            self.ledger.put('choice', ref, select)
        require(self.packs, mall.FORBIDDEN, 'empty_rebate')
        self.ledger.put('rebate', ref, 1)

    def draw(self, count):
        # festival_cloth_lottery_service:59–67,139–159. Select the historical
        # config via the exact mode dates. The current index is only meaningful
        # for its own dates. A display list or pity text is NOT a weighted pool.
        indexes = self.catalog.lottery[self.mode]
        current = self.tw.get('cloth_lottery_open_index', 1)['data_index']
        if self.request.name == SUBPOOL:
            require(len(indexes) == 2, mall.FORBIDDEN, 'no_subpool')
            idx = indexes[1]
        else:
            idx = current if current in indexes else indexes[0]
        config = self.tw.get('cloth_lottery_config', idx)
        pool = config['suiji_reward']
        require(self.tw.get('rewards', pool).get('random_stuff_list'), mall.FORBIDDEN, 'no_weights')
        require(all(i in self.rows['cloth_lottery_rewards'] for i in config['reward_list']),
                mall.FORBIDDEN, 'unresolved_cloth_reward')
        currency, total = config['one_cost' if count == 1 else 'ten_cost']
        _spend(self.state, self.tw, currency, total)
        self.award(pool, count)
        if config.get('appendix_jifen'):
            self.packs.append({'tokens': [[n, value * count] for n, value in config['appendix_jifen']]})
        self.ledger.add('draw', idx, count)
        if currency == 0:
            self.ledger.add('spent', 0, total, self.today)
        self.detail.update(pool=idx, count=count, currency=currency, cost=total)

    def _record_drops(self, shop, no, pack):
        # festival_high_token_rebate[190].info expressly counts dropped
        # 三彩砚, never a bag snapshot or an externally acquired stack.
        # Record the actual roll privately, without inventing token_reward_*
        # thresholds, mail, or a client balance.
        cfg = self.rows['festival_high_token_rebate'].get(shop)
        if cfg and self.catalog.box_shop(no) == shop:
            token = cfg['coin_stuff']
            quantity = dict(pack.get('stuffs', ())).get(token, 0)
            if quantity:
                self.detail['rebate_drops'] = self.ledger.add('rebate_drop', token, quantity)

    def _open_boxes(self, shop, no, count):
        # festival_box_data.award_stuff_id -> stuff_items.related_box_num.
        # festival_multi_box[271].stuff_weight is a (weight,total) pair per
        # box. The total agrees with the corresponding rewards pool exactly.
        item = self.tw.get('stuff_items', no)
        require(consumables._level_ok(self.state, item), mall.LACK_LEVEL, 'box_level')
        require(not self.catalog.blocked_box(no), mall.FORBIDDEN, 'unverified_box_progress')
        multi = self.rows['festival_multi_box'].get(shop)
        if not multi or no not in multi['box_stuff']:
            if shop is not None and self.catalog.box_shops.get(no) == shop:
                self.award(item['item_box'], count)
                self._record_drops(shop, no, self.packs[-1])
                return
            try:
                self.packs.append(consumables.box_reward(self.tw, item, count, self.level))
            except ValueError as exc:
                raise Refused(mall.FORBIDDEN, 'unknown_box_contents') from exc
            return
        rid = item['item_box']
        weight, total = multi['stuff_weight'][no]
        pool, = self.tw.get('rewards', rid)['random_stuff_list']
        require(sum(entry[2] for entry in pool) == total and 0 < weight <= total,
                mall.FORBIDDEN, 'missing_multi_weights')
        # SERVER_DRAFT_POLICY: apply only the literal clothing ratio, once
        # per opening, independent of the explicit normal reward. Do not
        # interpolate display percentages or infer a hidden pity schedule.
        self.award(rid, count)
        for _ in range(count):
            if self.rng.randrange(total) >= weight:
                continue
            clothing = multi['first_stuff']
            if self.ledger.get('cloth', clothing):
                clothing = self.rng.choices(multi['other_stuff'], multi['other_stuff_random'])[0]
            self.stuff(clothing, 1)
            self.ledger.add('cloth', clothing, 1)

    def box(self, no, key, count):
        # Only the inventory dispatcher constructs a tuple of validated
        # sources. Ordinary box calls still carry one instance ID.
        sources = key if type(key) is tuple else ((key, count),)
        require(0 < len(sources) <= 5 and all(type(k) is str and positive(n) for k, n in sources)
                and len({k for k, _ in sources}) == len(sources)
                and sum(n for _, n in sources) == count, stacks.BAD_COUNT, 'box_sources')
        for source, quantity in sources:
            stack = self.state.get(NORMAL_BAG, {}).get(source)
            require(stack and stack['No'] == no and not stack.get('lock')
                    and stack['wrap_count'] >= quantity, stacks.BAD_COUNT, 'box_not_owned')
        item = self.tw.get('stuff_items', no)
        require(count <= item.get('maxopen_limit', count), stacks.BAD_COUNT, 'box_count')
        shop = self.catalog.box_shop(no)
        for source, quantity in sources:
            consumables._deduct(self.state, source, no, quantity)
        self._open_boxes(shop, no, count)
        self.ledger.add('box', no, count)
        self.detail['count'] = count

    def accept(self, sequence):
        # festival_service:1120–1133 calls cycled_task_consts.get_id. Use the
        # existing bridge and do not consume or overwrite guild/school rings.
        loop = self.tw.get('loop_task', sequence)
        require(any(lo <= self.level <= hi for lo, hi in loop.get('open_lv', ((1, 129),))),
                mall.LACK_LEVEL, 'loop_level')
        limit = self.catalog.modes[self.mode].get('meiri_cishu') or loop.get('cycle_max_num')
        require(positive(limit), mall.FORBIDDEN, 'missing_loop_limit')
        cycles = self.state['cycled_tasks_data']
        tid = str(sequence)
        require(tid not in self.state[chapter.TASKS] and not cycles.get(tid, {}).get('ring_task_no'),
                mall.FORBIDDEN, 'active_loop')
        require(self.ledger.get('accept', self.mode, self.today) < limit,
                mall.BUY_LIMIT, 'loop_limit')
        candidates = []
        for number, weight in self.catalog.task_choices(sequence):
            row = self.tw.get('tasks', number)
            if (row.get('task_type') == 3 and self.level >= row.get('open_level', 0)
                    and (not row.get('school_no') or self.base['school'] in row['school_no'])):
                candidates.append((number, weight))
        require(candidates, mall.FORBIDDEN, 'no_available_task')
        values, weights = zip(*candidates)
        number = self.rng.choices(values, weights=weights)[0]
        done = self.ledger.get('finish', self.mode, self.today)
        cycles[tid] = _cycle_entry(sequence, number, done, self.now, self.today)
        chapter.start_cycle(self.state, tid, number)
        self.ledger.add('accept', self.mode, 1, self.today)
        self.ledger.put('ring', sequence, number, self.today)
        self.ledger.put('ring_ts', sequence, self.now, self.today)
        self.detail['task'] = number

    def _cycle(self, sequence):
        tid = str(sequence)
        entry = self.state['cycled_tasks_data'].get(tid)
        current = self.state[chapter.TASKS].get(tid)
        require(entry and current and current['state'] == chapter.DOING and entry['game_day'] == self.today
                and entry['ring_task_no'] == current['No']
                == self.ledger.get('ring', sequence, self.today), mall.FORBIDDEN, 'stale_ring')
        return tid, entry, current

    def objective(self, sequence, body):
        """Server-verified goal, scoped to this step, not to a reusable ring ID."""
        _, entry, item = self._cycle(sequence)
        field = OBJECTIVES[self.request.name]
        row = self.tw.get('tasks', item['No'])
        scene, xyz = body.spaceno, body.position
        require(field in chapter.rules.requirements(self.tw, row) and self.state['attr']['HP'] > 0
                and self.level >= row.get('open_level', 1)
                and (not row.get('school_no') or body.school in row['school_no']),
                chapter.STATE_ERROR, 'wrong_objective')
        if field == chapter.rules.DIALOG:
            # A generic main-story monologue can omit an NPC. A festival
            # dialogue may only be confirmed at its actual NPC placement.
            require(row.get('finish_npc_no') and row.get('task_npc_world') == scene
                    and chapter.story_engine.npc_points(self.tw, scene, row['finish_npc_no']),
                    chapter.STATE_ERROR, 'missing_dialog_npc')
        if field == chapter.rules.EVENT:
            no = row['event_npc_no']
            npc = self.rows['npcs'].get(no)
            # task_checker:231 tests event_npc_no even for 6056 which has
            # no need_event_no. Never interpret a mismatched pair as a hit.
            # SERVER_DRAFT_POLICY: use_time is a minimum elapsed since
            # entering this step. No client-supplied timestamp is trusted.
            require(row.get('event_npc_type') == 1 and row.get('need_event_no', no) == no
                    and npc and npc['npc_id'] == no and not npc.get('get_item_no')
                    and self.now >= entry['last_play_timestamp'] + npc.get('use_time', 0),
                    chapter.STATE_ERROR, 'unconfirmed_event')
        require(chapter.story_engine.in_range_generic(self.tw, row, field, scene, xyz),
                chapter.STATE_ERROR, 'wrong_position')
        item[field] = 1 if field == chapter.rules.EVENT else True
        self.ledger.put(field, sequence, item['No'], self.today)
        self.detail.update(task=item['No'], field=field)

    def _clear_goals(self, sequence):
        for field in OBJECTIVES.values():
            if self.ledger.get(field, sequence, self.today):
                self.ledger.put(field, sequence, 0, self.today)

    def abandon(self, sequence):
        tid, _, current = self._cycle(sequence)
        require(self.tw.get('loop_task', sequence).get('give_up'), mall.FORBIDDEN, 'cannot_abandon')
        chapter._remove_cycle(self.state, tid)
        self._clear_goals(sequence)
        self.state['cycled_tasks_data'].pop(tid)
        self.ledger.put('ring', sequence, 0, self.today)
        self.detail['task'] = current['No']

    def finish(self, sequence, body):
        tid, entry, item = self._cycle(sequence)
        row = self.tw.get('tasks', item['No'])
        # Existing chapter.cycle_ready checks the authoritative NPC range,
        # event region, counters and unsupported objectives. A missing school
        # list permits the character's current school for shared festival tasks.
        checked = dict(row)
        checked.setdefault('school_no', (self.base['school'],))
        checked.setdefault('open_level', 1)
        reward = checked.pop('reward_table_no', None)
        required = set(chapter.rules.requirements(self.tw, row)).intersection(OBJECTIVES.values())
        require(all(item.get(k) and self.ledger.get(k, sequence, self.today) == item['No'] for k in required)
                and self.state['attr']['HP'] > 0
                and chapter.cycle_ready(self.tw, item, checked, body, confirmed=required),
                chapter.STATE_ERROR, 'task_unfinished')
        following = row.get('post_task', ())
        require(not following or (len(following) == 1 and chapter._cycle_follow(self.tw, row, following[0])),
                mall.FORBIDDEN, 'unknown_task_branch')
        if reward:
            self.packs.append(_reward(self.tw, reward, self.level, task_time=self.now))
        self._clear_goals(sequence)
        chapter._remove_cycle(self.state, tid)
        self.detail['task'] = item['No']
        if following:
            entry['ring_task_no'] = following[0]
            entry['last_play_timestamp'] = self.now
            chapter.start_cycle(self.state, tid, following[0])
            self.ledger.put('ring', sequence, following[0], self.today)
            self.ledger.put('ring_ts', sequence, self.now, self.today)
        else:
            self.state['cycled_tasks_data'].pop(tid)
            self.ledger.put('ring', sequence, 0, self.today)
            self.ledger.add('finish', self.mode, 1, self.today)
            self.detail['completed'] = True
