"""TW 63.1.1.79. All writes run on the private character transaction.
server-only draft. See docs/M3_WAVE_B2_SPEC.md for all 40 client calls.

jail_service:21-50,108-140 reads event/error_code, not the errcode/data
envelope of jieyu_service:74-96. Event ordinals and errors are from
common/consts/{jail,jieyu,identity,xingshang,yabiao,online_work}_consts.py,
common/errcode.py and text_msg[122206..122261]. No client-supplied verdict,
sentence, reward, remote property or position is authoritative.
"""
from collections import Counter
from datetime import timedelta
from math import ceil
from random import SystemRandom

from hjyy.protocol.prop_codec import decimal_int
from hjyy.sync.b2_xingdang_jail import BAG, LOCAL
from hjyy.sync.schema import View
from . import day_play, item_routing, trade, xingdang_growth, xingshang_yabiao
from .tables import positive

RNG = SystemRandom()
DAY = int(timedelta(days=1).total_seconds())
# offline_work_stories[1..5].reward_id_display is identical for all five
# locations. The display references rewards[43047], including the 384 tab.
# SERVER_DRAFT_POLICY: use only the displayed pack for one completed day.
# Never convert every missed activity into additional reward_back credit.
WORK_REWARD = 43047
# 301741 is the only stuff_items entry with click_button_config=240.
BOWL = 301741
WORK_MODES = {1: 1001, 2: 1002, 3: 1003, 4: 1004, 5: 1005}
# Life node names match identity_choose.job_id.
LIFE = ('assassin', 'police', 'business', 'craftsman', 'painter')
ATTR = ('atk', 'cri', 'cri_re', 'hit', 'hit_re', 'hp_max', 'm_def', 'p_def')
Refused = trade.Refused


def require(ok, code, **info):
    if not ok:
        raise Refused(code, info)


def day(tw, now):
    return day_play.game_day(tw, now).toordinal()


def crime_level(tw, evil):
    """avatar/jail.JailProp.get_crime_level:42-56, inclusive upper bounds."""
    row = tw.get('jail_data', 1)
    return 0 if evil <= 0 else 1 + sum(evil > row[k] for k in ('crime_1', 'crime_2', 'crime_3'))


def record_kill(state, tw, now, *, safe_area, victim):
    """Only called by an authoritative kill, never a client kill report.

    jail_data[1].description_show, in/out_kill_*, jail_red_kill_base[1],
    JailProp.jail_check_pvp_kill_peroid:85-103. wanted_config.clue_max
    describes a separate wanted puzzle, not a red-name conviction threshold.
    """
    require(victim in ('player', 'red_player', 'npc'), 1)
    j = state['jail']
    require(not j['is_in_jail'], 1)
    row = tw.get('jail_data', 1)
    j['evil'] = min(row['crime_max'], j['evil'] + row[('in_' if safe_area else 'out_') + 'kill_' + victim])
    if victim != 'npc':
        j.setdefault('pvp_kill_peroid', []).append({'ts': now})
        _trim_kills(j, tw, now)
    level = crime_level(tw, j['evil'])
    if safe_area and victim != 'npc' and level:
        state[LOCAL]['safe_area'] = 1
        j['need_pull_jail'] = True
    # jail_consts.police_crime_level=3. Other arrests require an explicit
    # guard capture record supplied by the server.
    if level >= 3:
        j['need_pull_jail'] = True
    return level


def _trim_kills(j, tw, now):
    duration = min(30, tw.get('jail_red_kill_base', 1)['count_day']) * DAY
    j['pvp_kill_peroid'] = [x for x in j.get('pvp_kill_peroid', ()) if now - x['ts'] < duration]


def _sentence(state, now, seconds, blocked):
    j = state['jail']
    require(not j['is_in_jail'] and seconds > 0, 1)
    j.update(is_in_jail=True, jail_times=j.get('jail_times', 0) + 1,
             jail_start_time=now, jail_exist_time=seconds, non_rescue_time=min(seconds, blocked),
             need_pull_jail=False, last_cheat_fail_time=0)
    state[LOCAL].pop('safe_area', None)
    _leave_beg(state)


def _remaining(j, now):
    return max(0, j['jail_start_time'] + j['jail_exist_time'] - now) if j['is_in_jail'] else 0


def _block_time(j, now):
    # JailProp.get_left_non_rescue_time:76-83.
    return min(_remaining(j, now), max(0, j.get('jail_start_time', 0) + j.get('non_rescue_time', 0) - now))


def _release(state):
    state['jail'].update(is_in_jail=False, evil=0, jail_start_time=0, jail_exist_time=0,
                         non_rescue_time=0, last_cheat_fail_time=0, need_pull_jail=False)
    state['offline_work']['offline_work_jail_time'] = 0
    state['online_work']['no_guilt_jail_time_on_worker'] = 0


def prison(state, tw, now, action, *, roll=RNG.random):
    j = state['jail']
    cfg = tw.get('jail_data', 1)
    if action == 'jail_caught_into_prison':
        level = crime_level(tw, j['evil'])
        require(j.get('need_pull_jail') and level > 0, 1)
        # SERVER_DRAFT_POLICY: duration per evil point is in seconds, the
        # maximum and protected period in minutes. Capture precedes this RPC.
        duration = min(j['evil'] * cfg['crime_time'], cfg['time_max'] * 60)
        protected = cfg['non_rescue_time'][level - 1] * 60 if state[LOCAL].get('safe_area') else 0
        _sentence(state, now, duration, protected)
        return 0
    require(j['is_in_jail'], 1)
    remaining = _remaining(j, now)
    if action == 'jail_load_finish' and remaining:
        return 0
    blocked = _block_time(j, now)
    if blocked:
        raise Refused(cfg['non_rescue_text2' if action == 'jail_special_release' else 'non_rescue_text1'],
                      dict(nickname=state['base'].get('nickname', ''), left_time=ceil(blocked / 60)))
    if action == 'jail_release_from_offlinework':
        require(not j['evil'] and (state['offline_work'].get('offline_work_jail_time')
                                  or state['online_work'].get('no_guilt_jail_time_on_worker')), 1)
    if remaining:
        if action == 'jail_buy_out':
            # bail_from_prison.py:18,95 (TYPE_GOLD=3, rounded up per minute)
            trade.debit(state, trade.TYPE_GOLD, ceil(remaining / 60) * cfg['buy_out_money'], 30127)
        elif action == 'jail_special_release':
            require(item_routing.consume_material(state, tw, cfg['free_no'], 1), 30130)
        elif action == 'jail_cheat_guard':
            # jail_data names a persuasion roll, not a paid bribe.
            last = j.get('last_cheat_fail_time')
            require(not last or now >= last + cfg['cheat_fail_cd'] * 60, 108009)
            if roll() < cfg['cheat_rate']:
                j['jail_exist_time'] = max(0, j['jail_exist_time'] - cfg['cheat_suc_time'] * 60)
                if not _remaining(j, now):
                    _release(state)
                return 30128
            j['last_cheat_fail_time'] = now
            j['jail_exist_time'] = min(cfg['time_max'] * 60, j['jail_exist_time'] + cfg['cheat_fail_time'] * 60)
            return 30129
        else:
            raise Refused(1)
    _release(state)
    return 0


# offline_work_day_choose:58-93 sends 1 or 7, not a reward selector.
# text_msg[120105] uses a 05:00 rollover and requires a real logout.
def _slot(work, mode):
    return work['work_mode_saving'].setdefault(
        mode, dict(stuff_no_list=[], work_status=0, has_reward=False, auto_continuous_day_count=0))


def _work_status(state):
    work, book = state['offline_work'], state[LOCAL]
    for mode, slot in work['work_mode_saving'].items():
        slot['has_reward'] = mode in work['reward_to_be_received_map']
        slot['work_status'] = (3 if work.get('batch_work_begin_time') else 1) if (
            work.get('work_mode_no') == mode) else (4 if slot['has_reward'] else 0)
        slot['auto_continuous_day_count'] = 0
        if work.get('work_mode_no') == mode:
            slot['auto_continuous_day_count'] = book.get('work_days', 0)
        if book.get('next_mode') == mode:
            slot['auto_continuous_day_count'] = book['next_days']
            if slot['work_status'] != 3:
                slot['work_status'] = 2


def refresh(state, tw, now):
    book, work = state[LOCAL], state['offline_work']
    today = day(tw, now)
    if book.get('day', 0) < today:
        book.update(day=today, kidnap_count=0, robbed={}, market_bought={})
        state['online_work']['daily_accumulations'] = {'rob_times': 0, 'shishe_num_by_avatar': {}}
        state['paoshang'].update(record_refresh_time=now, exchange_count=0)
        work['shishe_num'] = {}
    mode = work.get('work_mode_no', 0)
    if mode and work.get('batch_work_begin_time'):
        start = day(tw, work['batch_work_begin_time'])
        # SERVER_DRAFT_POLICY: one outstanding earned pack per location;
        # each reservation needs a recorded logout, never merely a relog.
        if start < today:
            owed = work['reward_to_be_received_map']
            require(WORK_REWARD in tw.rows['rewards'], 120080)
            if mode not in owed:
                owed[mode] = WORK_REWARD
                history = work.setdefault('work_history_queue', [])
                history.append(dict(work_mode_no=mode, create_ts=work['batch_work_begin_time']))
                # offline_work_consts.MAX_DAIRY_ITEM_COUNT
                del history[:-7]
            book['work_days'] = max(0, book.get('work_days', 1) - 1)
            if not book['work_days']:
                work['work_mode_no'] = 0
            if book.get('next_mode'):
                work['work_mode_no'] = book.pop('next_mode')
                book['work_days'] = book.pop('next_days')
            work['batch_work_begin_time'] = 0
    work['last_refresh_ts'] = now
    _work_status(state)


def login(state, tw, now):
    j = state['jail']
    _trim_kills(j, tw, now)
    if j['is_in_jail'] and not _remaining(j, now):
        _release(state)
    _leave_beg(state)
    _end_rescue(state)
    state[BAG].setdefault('capacity', tw.get('stuff_config', 18)['initial_num'])
    refresh(state, tw, now)


def logout_change(player, ended):
    prop = player.actor.properties
    if not prop.has_root(LOCAL):
        return None
    work = prop.snapshot_root('offline_work', View.STORE)
    if not (work.get('work_mode_no') or prop.snapshot_root('online_work', View.STORE).get('is_in_begging')
            or prop.snapshot_root('jieyu', View.STORE).get('in_jieyu')):
        return None

    def save(state):
        _leave_beg(state)
        _end_rescue(state)
        w = state['offline_work']
        if w.get('work_mode_no') and not w.get('batch_work_begin_time'):
            w['batch_work_begin_time'] = int(ended)
            w['login_logout_ts'] = int(ended)
            _work_status(state)
        return b'offline_work'
    return save


def work_request(state, tw, now, action, args):
    require(state['base']['level'] >= tw.get('play_index', 82)['open_level'], 120080)
    refresh(state, tw, now)
    work, book = state['offline_work'], state[LOCAL]
    if action == 'offline_work_refresh':
        return {}
    if action == 'rpc_get_finished_offline_work':
        require(xingdang_growth.flag(args[0]), 120080)
        return [dict(x, event=[]) for x in work.get('work_history_queue', ())
                if not args[0] or day(tw, x['create_ts']) == day(tw, now) - 1]
    mode, value = args
    require(positive(mode) and WORK_MODES.get(mode) in tw.rows['offline_work_place_data'], 120080)
    slot = _slot(work, mode)
    if action == 'rpc_set_offline_work_config':
        # offline_work_hand_in_new_page:155-162,196-204 selects reusable
        # item numbers, never grants or charges for a client supplied list.
        require(type(value) is list and all(positive(n) for n in value), 120080)
        require(not value or mode != 5, 120080)
        owned = Counter()
        for root in (BAG, 'normal_stuffs_data'):
            for item in state.get(root, {}).values():
                if type(item) is dict and item.get('No') in value:
                    owned[item['No']] += item['wrap_count']
        require(all(tw.rows['stuff_item_no_to_type'].get(n, {}).get('stuff_type') == 384
                    and owned[n] >= count for n, count in Counter(value).items()), 120080)
        slot['stuff_no_list'] = value.copy()
    else:
        require(type(value) is int and value in (1, 7) and not state['jail']['is_in_jail'], 120080)
        if work.get('batch_work_begin_time'):
            require(not book.get('next_mode'), 120082)
            book.update(next_mode=mode, next_days=value)
        else:
            require(work.get('work_mode_no') != mode or book.get('work_days') != value, 120082)
            work['work_mode_no'] = mode
            book['work_days'] = value
        _work_status(state)
    return dict(work_mode_no=mode)


def identity(state, tw, now, action, args):
    """identity_service:64-78,150-171,305-315. Never clear a P5 new identity."""
    field = state['identity']
    no = field.get('identity', 0)
    if action == 'identity_confirm_identity':
        value, = args
        require(not field.get('new_identity') and not no, 6)
        require(positive(value) and value in tw.rows['identity_choose']
                and value in tw.rows['identity_life_huoli_use'], 7)
        require(state['base']['level'] >= tw.get('play_index', 48)['open_level'], 2)
        field['identity'] = value
        field.setdefault('life_cultivate_level', 1)
        field.setdefault('craft_cultivate_level', 1)
        return {}
    if action == 'identity_clear_identity':
        require(no in tw.rows['identity_choose'] and not field.get('new_identity'), 7)
        require(xingdang_growth.flag(args[0]), 40)
        row = tw.get('identity_clear', 1)
        last = field.get('last_clear_time')
        require(not last or last + row['cd_day'] * DAY <= now, 19)
        blocked = row['forbid_gameplay_no']
        require(not (state['paoshang'].get('is_during') or xingshang_yabiao.running(state)
                     or any(type(task) is dict and tw.rows['tasks'].get(task.get('No'), {}).get(
                         'gameplay_ask_finish') in blocked for task in state.get('tasks_data', {}).values())), 41)
        require(xingdang_growth.pay(state, row['change_money_type'], row['change_money_count']), 20)
        field.update(identity=0, last_clear_time=now, craft_skill_level={}, skill_cd={})
        if args[0]:
            field.update(craft_cultivate_level=1, life_cultivate_level=1,
                         life_cultivate_last_node=0, life_cultivate_next_node=1)
        return {}
    # identity_property_new:32-80,146-153,398-417,531-538. Names on wire
    # are attr_<lowercase>, storage keys are uppercase without _SF.
    key = xingdang_growth.text(args[0])
    require(type(key) is str and key.startswith('attr_') and key[5:] in ATTR, 11)
    require(no or field.get('new_identity'), 7)
    prop = key[5:].upper()
    values = tw.rows['identity_' + key + '_sf']
    max_level = max(row['skill_lv'] for row in values.values()
                    if row['level_quest'] <= state['base']['level'])
    levels = field.setdefault('attr_cultivate_level', {})
    points = field.setdefault('attr_cultivate_exp', {})
    level, exp = levels.get(prop, 0), points.get(prop, 0)
    require(level < max_level, 46)
    cost = tw.get('identity_attr_base', 1)
    if action == 'identity_upgrade':
        require(positive(args[1]), 11)
        ticks = args[1]
        require(ticks * cost['exp'] <= values[level + 1]['exp'] - exp, 46)
    else:
        target = level + 1
        if action == 'identity_upgrade_multi_level':
            require(positive(args[1]), 11)
            target = min(max_level, level + args[1])
        ticks = ceil((sum(values[lv]['exp'] for lv in range(level + 1, target + 1)) - exp) / cost['exp'])
    require(ticks > 0 and state['base'].get('yueli', 0) >= ticks * cost['yueli_fee'], 4)
    trade.debit(state, trade.TYPE_GOLD, cost['fee'] * ticks, 3)
    state['base']['yueli'] -= ticks * cost['yueli_fee']
    exp += ticks * cost['exp']
    while level < max_level and exp >= values[level + 1]['exp']:
        level += 1
        exp -= int(values[level]['exp'])
    levels[prop], points[prop] = level, exp
    return dict(level_type=key)


def legacy_stats(state, tw):
    """Return the cumulative coefficients without double adding them to P5."""
    values = state['identity'].get('attr_cultivate_level', {})
    return {k + '_SF': tw.get('identity_attr_' + k.lower() + '_sf', n)['ACC']
            for k, n in values.items() if k.lower() in ATTR and n}


def profession_nodes(tw, job, level):
    require(positive(job) and job in tw.rows['identity_choose'] and positive(level), 7)
    table = tw.rows[LIFE[job - 1] + '_life_cultivate_level']
    return tuple(n for n, row in table.items() if row['level'] == level)


def collect_window(tw, task, tool, level, rng=RNG):
    """interact_com_service:383 and identity_new_collect:64. Server only.

    A UI click cannot mint a collection, change a timer or award a task.
    """
    cfg = tw.get('collect_accelerate_conf', 1)
    require(positive(task) and task in cfg['task_no'] and positive(tool) and positive(level), 10)
    gear = tw.rows['collection_tools'].get(f'{tool}_{level}')
    require(gear, 10)
    return dict(stuff_no=gear['stuff_no'], delay=rng.randint(*cfg['cd_speedup']),
                arrow=cfg['speed_arrow'], window=cfg['result_speedup'])


def _prices(tw, npc):
    prefix = f'{npc}_'
    return {int(k.split('_')[1]): row for k, row in tw.rows['paoshang_price_base'].items()
            if k.startswith(prefix)}


def _trader(state, tw):
    require(state.get('guild', {}).get('gid'), 7)
    require(state['identity'].get('identity') == tw.get('identity_craft_skill_data', 30101)['job_id'], 23)


def _task(state, cfg):
    for tid, task in state.get('tasks_data', {}).items():
        if type(task) is dict and task.get('No') == cfg['link_paoshang_task']:
            return tid
    return None


def market(state, tw, now, action, args, scene):
    """xingshang_service:317-370,410-430. No special escort capital here.

    SERVER_DRAFT_POLICY: require an existing guild task, restrict trades to
    the local vendor scene, use the table midpoint and a per-day stack limit.
    """
    p, b, wallet = state['paoshang'], state[LOCAL], state['base']
    cfg = tw.get('xingshang_config', 1)
    stock = p.setdefault('basic_goods_inventory', {})
    prices = p.setdefault('basic_goods_last_price', {})
    if action == 'paoshang_check_today':
        refresh(state, tw, now)
        return {}
    if action == 'paoshang_qianliyan_by_goods_id':
        no, special = args
        require(positive(no) and xingdang_growth.flag(special), 10)
        skill = state['identity'].get('craft_skill_level', {}).get(301)
        require(skill, 38)
        row = tw.rows['identity_craft_skill_data'].get(30100 + skill)
        require(row, 39)
        table = 'xingshang_price_base' if special else 'paoshang_price_base'
        rows = [(int(k.split('_')[0]), r) for k, r in tw.rows[table].items() if k.endswith('_' + str(no))]
        require(rows, 37)
        count = row['most_view_goods_count']
        buy = sorted((r['buy_exp'], npc) for npc, r in rows if r.get('buy_exp'))[:count]
        sell = sorted(((r['sale_exp'], npc) for npc, r in rows if r.get('sale_exp')), reverse=True)[:count]
        return dict(goods_id=no, ret_data=dict(buy_price={n: v for v, n in buy},
                                              sell_price={n: v for v, n in sell}))
    if action == 'paoshang_drop_baochao':
        require(p.get('is_during') and not stock, 35)
        wallet['baochao'] = 0
        p['is_during'] = False
        return {}
    _trader(state, tw)
    if action == 'paoshang_guild_money_exchange':
        # business_join:110-147. This TW build has no play_index[32] to
        # authorize the capital. An exchange must never mint guild funds.
        require(not state.get('team', {}).get('team_id'), 36)
        require(not p.get('is_during') and not wallet.get('baochao') and not stock, 34)
        limit = cfg['baochao_max_count'] + state['identity'].get('wanfa_time_remain', 0)
        require(p.get('exchange_count', 0) < limit, 6)
        require(cfg['link_gameplay_no'] in tw.rows['play_index'], 27)
        raise Refused(22)
    if action == 'xingshang_get_npc_inventory':
        npc, special = args
        require(xingdang_growth.flag(special) and not special and positive(npc), 10)
        rows = _prices(tw, npc)
        require(rows, 8)
        buy = {n: r['buy_exp'] for n, r in rows.items() if r.get('buy_exp')}
        return dict(buy_price=buy, sell_price={n: r['sale_exp'] for n, r in rows.items()},
                    goods_count={n: _available(tw, b, npc, n) for n in buy})
    task = _task(state, cfg)
    require(task and p.get('is_during') and b.get('market_task') == task, 28)
    require(now < b['market_start'] + tw.get('tasks', cfg['link_paoshang_task'])['invalid_time_period'], 26)
    if action == 'paoshang_baochao_exchange':
        require(not stock and wallet.get('baochao', 0) >= cfg['money_most'], 2)
        # Rewards[14120] has buff/experience curves. Do not silently settle
        # only its fixed items. Use the existing typed reward resolver.
        from . import kill_rewards
        drop, missing = kill_rewards.Drop(), set()
        kill_rewards.roll(tw, cfg['baochao_rewards'], state['base']['level'], RNG, drop, missing)
        require(not missing and not drop.exp, 27)
        for template, count in drop.items.items():
            no, bind = day_play.split_bound(template, tw)
            item_routing.grant_stacks(state, tw, [(no, count)], bind=bind)
        trade.credit(state, trade.TYPE_GOLD, drop.gold)
        trade.credit(state, trade.TYPE_SILVER, drop.silver)
        wallet['baochao'] = 0
        p['is_during'] = False
        return {}
    npc = args[0]
    require(positive(npc) and tw.rows['xingshang_npc_space'].get(npc, {}).get('space_no') == scene, 8)
    require(all(xingdang_growth.flag(x) and not x for x in args[-2:]), 10)
    if action == 'xingshang_buy_goods':
        _, no, count, price, _, _ = args
        require(positive(no) and positive(count) and positive(price), 10)
        require(_prices(tw, npc).get(no, {}).get('buy_exp') == price, 5)
        left = _available(tw, b, npc, no)
        require(count <= left, 4)
        next_stock = {**stock, no: stock.get(no, 0) + count}
        require(xingshang_yabiao.used_slots(tw, next_stock) <= cfg['package_putong'], 3)
        require(wallet['baochao'] >= count * price, 2)
        wallet['baochao'] -= count * price
        p['basic_goods_inventory'] = next_stock
        prices[no] = price
        key = f'{npc}_{no}'
        b.setdefault('market_bought', {})[key] = b['market_bought'].get(key, 0) + count
        return dict(goods_id=no, remain_count=left-count, get_count=count)
    _, sale, price, _, _ = args
    require(type(sale) is dict and len(sale) == 1 and positive(price), 10)
    no, count = next(iter(sale.items()))
    if type(no) is str:
        no = decimal_int(no)
    require(positive(no) and positive(count), 10)
    require(_prices(tw, npc).get(no, {}).get('sale_exp') == price, 5)
    require(stock.get(no, 0) >= count, 11)
    require(wallet['baochao'] < cfg['money_most'], 9)
    wallet['baochao'] = min(cfg['money_most'], wallet['baochao'] + count * price)
    stock[no] -= count
    if not stock[no]:
        del stock[no]
        prices.pop(no, None)
    return dict(goods_id=no, get_count=count)


def _available(tw, book, npc, no):
    return max(0, xingshang_yabiao.stack_limit(tw, no) - book.get('market_bought', {}).get(f'{npc}_{no}', 0))


def _leave_beg(state):
    state['online_work']['is_in_begging'] = 0
    for key in ('bowl', 'bowl_item', 'decision'):
        state[LOCAL].pop(key, None)


def _bowl(state, tw, key, now):
    item = state.get(item_routing.destination(tw, BOWL), {}).get(trade.text_id(key), {})
    row = tw.get('stuff_items', BOWL)
    require(item.get('No') == BOWL and item.get('wrap_count') and not item.get('locked')
            and state['base']['level'] >= row['level_require'], 122250)
    start = item.get('stuff_add_ts', item.get('ts_got', 0))
    require(start and start <= now < start + DAY * row['temporary_time'] and row['time_unit'] == 2, 122225)


def enter_beg(state, tw, now, key, bowl):
    """stuff_func:2268-2282. 皆来食 describes repeat use, not consumption."""
    require(not state['online_work'].get('is_in_begging'), 122251)
    require(not state.get('combat', {}).get('in_battle') and not state['jail']['is_in_jail']
            and state['attr']['HP'] > 0 and not state['jieyu'].get('in_jieyu'), 122250)
    _bowl(state, tw, key, now)
    state[LOCAL].update(bowl=bowl, bowl_item=trade.text_id(key))
    state['online_work']['is_in_begging'] = 1
    return dict(interactive_com_bowl_id=bowl)


def _donate(state, tw, now, peer, amount, msg, *, online):
    """online_work_service:316-328 and offline_work_service:114-115.

    SERVER_DRAFT_POLICY: credit a durable money parcel to a verified nearby
    beneficiary. Ignore message content rather than persisting private text.
    """
    table = 'online_begging_config' if online else 'offline_work_shishe'
    cfg = tw.get(table, 1)
    require(positive(amount) and amount <= cfg['shishe_limit'] and type(msg) in (bytes, str), 122208)
    refresh(state, tw, now)
    counts = (state['online_work']['daily_accumulations']['shishe_num_by_avatar']
              if online else state['offline_work']['shishe_num'])
    require(counts.get(peer, 0) < cfg['shishe_num'], 122206)
    trade.debit(state, trade.TYPE_GOLD, amount, 122207)
    if online:
        reward = tw.get('rewards', cfg['shishe_reward'])
        require(not reward['is_random'] and all(lo == hi for _, lo, hi in reward['fixed_stuff']), 122211)
        item_routing.grant_stacks(state, tw, [(n, lo) for n, lo, _ in reward['fixed_stuff']], bind=0)
    counts[peer] = counts.get(peer, 0) + 1
    return dict(money={trade.TYPE_GOLD: amount})


def offer(state, tw, now, action, args, target, nonce):
    cfg = tw.get('online_begging_config', 1)
    refresh(state, tw, now)
    daily, book = state['online_work']['daily_accumulations'], state[LOCAL]
    require(not state['online_work'].get('is_in_begging') and not state['jail']['is_in_jail'], 122250)
    require(book.get('invite_until', 0) <= now, 122231)
    if action == 'rpc_online_work_kidnap':
        typ = args[1]
        require(positive(typ) and typ in tw.rows['online_begging_kidnap_event'], 122213)
        require(typ != 3, 122220)  # frozen estate
        last = daily.get('last_kidnap_record', {})
        retry = cfg['luzou_suc_cd'] if last.get('result') else cfg['luzou_fail_cd']
        require(not last or now >= last['ts'] + retry, 122229)
        # Reserve the full success interval until the answer is known.
        daily['last_kidnap_record'] = dict(ts=now, result=1)
        book['invite_until'] = now + cfg['luzou_time']
    else:
        pos = args[1]
        require(type(pos) is list and len(pos) == 3
                and all(type(v) in (float, int) for v in pos), 122213)
        # A submitted position is never used for range tests or teleport.
        require(daily['rob_times'] < cfg['baohujin_num'], 122227)
        require(target not in book['robbed'], 122228)
        daily['rob_times'] += 1
        book['robbed'][target] = now
        typ = 0
        book['invite_until'] = now + cfg['baohujin_time']
    book.update(kidnap_type=typ, invite_target=target, invitation=nonce)
    return dict(kidnap_type=typ) if typ else {}


def answer_offer(state, tw, now, action, choice, source):
    cfg = tw.get('online_begging_config', 1)
    book = state[LOCAL]
    require(type(choice) is int and choice in (1, 2), 122213)
    require(source.get('invite_until', 0) > now and book.get('decision') != source['invitation'], 122213)
    _bowl(state, tw, book.get('bowl_item'), now)
    typ = source['kidnap_type']
    require(bool(typ) == (action == 'rpc_online_work_kidnap_choice'), 122213)
    book['decision'] = source['invitation']
    if not typ:
        # No locally verified combat result or paid protection contract.
        # Never transfer an invented percentage of the player's wallet.
        return {}
    result = dict(kidnap_type=typ, choice=choice, is_be_kidnapped=True)
    if choice == 1:
        refresh(state, tw, now)
        require(book.get('kidnap_count', 0) < cfg['be_luzou_num'], 122229)
        book['kidnap_count'] += 1
        row = tw.get('online_begging_kidnap_event', typ)
        _leave_beg(state)
        if typ == 2:
            require(not state['jail']['evil'], 122250)
            _sentence(state, now, row['jail_time'], 0)
            state['online_work']['no_guilt_jail_time_on_worker'] = row['jail_time']
        else:
            # A work location is not proof that a job was completed.
            require(row['suc_mail_work'] in WORK_MODES, 120080)
    return result


def _end_rescue(state):
    state['jieyu'].update(in_jieyu=False, is_guard=False, jieyu_has_key=False,
                          jieyu_help=False, jieyu_road_no=-1)
    for key in ('rescue_pid', 'rescue_ts', 'rescue_phase', 'rescue_key'):
        state[LOCAL].pop(key, None)


def rescue(state, tw, now, action, args, *, owner, prisoners):
    """rescue_select:36-89,331,440 and jieyu_service:74,118,179,319.

    SERVER_DRAFT_POLICY: use local rosters only and never let a collect
    message kill the boss, unlock a prison or manufacture a victory.
    """
    row = tw.get('jieyu_data', 1)
    info, book = state['jieyu'], state[LOCAL]
    if action == 'jieyu_get_prison_data':
        require(xingdang_growth.flag(args[0]), 4)
        if args[0]:
            trade.debit(state, trade.TYPE_GOLD, row['open_money'], 23)
        return dict(prison_data={pid: record for pid, (record, _) in prisoners.items()})
    if action == 'jieyu_start_jieyu':
        target, = args
        require(type(target) is bytes and target != owner, 19)
        require(target in prisoners, 4)
        record, blocked = prisoners[target]
        require(not blocked, 116743, nickname=record['nickname'], left_time=ceil(blocked / 60))
        team = state['team']
        require(team.get('team_id'), 1)
        require(not team.get('cross_team_tag') and not team.get('cs_team_tag'), 18)
        require(team.get('leader_id') == owner, 2)
        minimum = tw.get('scene_info', row['scene'])['team_min_num']
        require(len(set(filter(None, team.get('members', ())))) >= minimum, 3)
        require(not info.get('in_jieyu') and not state['jail']['is_in_jail'], 10)
        trade.debit(state, trade.TYPE_GOLD, row['real_money'], 22)
        info.update(in_jieyu=True, is_guard=False)
        book.update(rescue_pid=target, rescue_ts=now, rescue_phase=0)
        return {}
    if action == 'jieyu_apply_help':
        scene, space, attacker = args
        require(type(scene) is int and scene == row['scene'] and type(space) is bytes and space
                and xingdang_growth.flag(attacker), 18)
        # Require the actual invitation issued by the local instance.
        require(book.get('rescue_invitation') == space, 18)
        book.pop('rescue_invitation')
        info.update(in_jieyu=True, is_guard=not attacker, jieyu_help=True)
        book.update(rescue_ts=now, rescue_phase=0)
        return {}
    require(info.get('in_jieyu'), 12)
    if action == 'jieyu_leave':
        _end_rescue(state)
        return {}
    if now >= book['rescue_ts'] + row['pvp_battle_time']:
        _end_rescue(state)
        return dict(state=5)
    if action == 'jieyu_start_collect':
        key, = args
        require(not info['is_guard'] and book['rescue_phase'] == 2 and positive(key)
                and key in row['key_random'] and key == book.get('rescue_key'), 18)
        info['jieyu_has_key'] = True
        book['rescue_phase'] = 3
    return dict(state=book['rescue_phase'], start_time=book['rescue_ts'],
                rescue_pid=book.get('rescue_pid', b''), key_player_id=owner if info['jieyu_has_key'] else b'')


def escort(state, tw, now, action, args, *, owner, target=None):
    """yabiao_service:538,578-598 and yabiao_consts. Local invites only."""
    b, run, team = state[LOCAL], state['yabiao'], state['team']
    if action == 'jiebiao_try_jiebiao':
        require(target and target != owner, 12)
        require(team.get('team_id') and not team.get('cross_team_tag'), 2)
        require(team.get('leader_id') == owner, 3)
        require(not xingshang_yabiao.running(state) and not b.get('intercept'), 11)
        b['intercept'] = target
        b['vote_until'] = now + 10  # yabiao_consts.ENTER_JIEBIAO_WAIT_TIME
        return {}
    if action == 'yabiao_rejoin_team_request':
        require(xingdang_growth.flag(args[0]) and team.get('team_id'), 2)
        require(now < run.get('rejoin_wait_ts', 0) + 10, 21)
        run['rejoin_wait_ts'] = 0
        return {}
    if action in ('yabiao_tackle_request', 'jiebiao_tackle_request', 'jiebiao_enter_fuben_reply'):
        require(xingdang_growth.flag(args[0]) and b.get('vote_until', 0) > now, 14)
        require(bool(b.get('intercept')) == action.startswith('jiebiao'), 14)
        b.pop('vote_until')
        run['jiebiao_battle_ready'] = bool(args[0])
        if not args[0]:
            b.pop('intercept', None)
        elif action == 'jiebiao_tackle_request':
            b['vote_until'] = now + 10
        return {}
    require(run.get('jiebiao_battle_ready'), 15)
    if action == 'yabiao_ask_beg':
        require(xingshang_yabiao.running(state) and not b.get('asked_beg'), 19)
        b['asked_beg'] = now
    elif action == 'yabiao_break_beg':
        require(b.get('asked_beg'), 19)
        b.pop('asked_beg')
    else:
        require(b.get('intercept') and xingdang_growth.flag(args[0]) and b.get('asked_beg'), 19)
        b.pop('asked_beg')
        if args[0]:
            run['jiebiao_battle_ready'] = False
            b.pop('intercept')
    return {}
