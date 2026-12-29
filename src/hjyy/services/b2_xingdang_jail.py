"""TW 63.1.1.79. All writes run on the private character transaction.
server-only draft. See docs/M3_WAVE_B2_SPEC.md for all 40 client calls.

jail_service:21-50,108-140 reads event/error_code, not the errcode/data
envelope of jieyu_service:74-96. Event ordinals and errors are from
common/consts/{jail,jieyu,identity,xingshang,yabiao,online_work}_consts.py,
common/errcode.py and text_msg[122206..122261]. No client-supplied verdict,
sentence, reward, remote property or position is authoritative.
"""
import math
import time
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from math import ceil
from random import SystemRandom
from uuid import uuid4

from hjyy.protocol.entity_id import new_id
from hjyy.protocol.prop_codec import decimal_int
from hjyy.sync.b2_xingdang_jail import BAG, LOCAL, BOWL_ENTITY
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, FieldError
from hjyy.sync.schema import View
from hjyy.sync.store import _dump
from . import day_play, item_routing, trade, xingdang_growth, xingshang_yabiao
from .tables import positive
from .tw_data import generation_index

RNG = SystemRandom()
DAY = int(timedelta(days=1).total_seconds())
# identity_main_new:34–38 and identity_produce_new:230 select these modules
# in job_id order. The life node rows have no job_id or reverse table key.
LIFE = ('assassin', 'police', 'business', 'craftsman', 'painter')
ATTR = ('atk', 'cri', 'cri_re', 'hit', 'hit_re', 'hp_max', 'm_def', 'p_def')
Refused = trade.Refused


def require(ok, code, **info):
    if not ok:
        raise Refused(code, info)


@asynccontextmanager
async def locked(players):
    """Same ordering as imp_combat._participants. Never wait holding a later lock."""
    async with AsyncExitStack() as stack:
        for player in sorted({p.actor.guid: p for p in players}.values(), key=lambda p: p.actor.guid):
            await stack.enter_async_context(player.lock)
        yield


def connected(world, player):
    return (player is not None and world.players.get(player.actor.guid) is player
            and player.session.state == 'IN_GAME')


def live(world, player):
    return connected(world, player) and not player.pending


class Companions:
    """Additional characters in one SQLite checkpoint, like lunjian_battle._commit_pair."""

    def __init__(self, world, operation, changes):
        self.world, self.operation = world, operation
        self.drafts = [(player, player.actor.properties.fork(), fn) for player, fn in changes]
        self.receipts = []

    def save(self, db, entity, saved):
        from hjyy.storage.lunjian import save_opponent
        from hjyy.sync.live import validate_live
        for player, draft, fn in self.drafts:
            if not player.lock.locked() or draft.entity_id == entity:
                raise RuntimeError('unlocked or duplicate companion')

            # A newly created teammate may not have a checkpoint yet.
            if not draft.revision:
                db.execute('INSERT OR IGNORE INTO sync_state VALUES (?,?,?,?)',
                           (draft.entity_id, draft.version, 0, _dump(draft.snapshot(View.STORE))))

            def apply(state):
                fn(state)
                validate_live(state, draft.schema)
                self.world._validate_inventory(state, player.session)
                return b'xingdang'

            self.receipts.append(save_opponent(db, draft, self.operation, apply))

    def publish(self):
        for player, draft, _ in self.drafts:
            player.actor.properties.publish(draft)


async def group_change(world, changes):
    if len(changes) != len({p.actor.guid for p, _ in changes}):
        raise RuntimeError('duplicate participant')
    operation = 'xingdang:' + uuid4().hex
    (owner, edit), *others = changes
    group = Companions(world, operation, others)

    def apply(state):
        edit(state)
        return b'xingdang'

    async def commit():
        first = await world.change_locked(owner, operation, apply, extra_commit=group.save)
        group.publish()
        for receipt in (first, *group.receipts):
            await world.app.db.delivered(receipt)

    from .p10_scene import finish_locked
    await finish_locked(commit(), operation)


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


def _work_story(tw, mode):
    """The wire mode is offline_work_stories.id. Places use a different key
    (sence_id), with space_name as the prefix of the recruitment ui_title.
    """
    row = tw.rows['offline_work_stories'].get(mode) if positive(mode) else None
    require(row and row.get('id') == mode and sum(
        row.get('ui_title', '').startswith(place['space_name'])
        for no, place in tw.rows['offline_work_place_data'].items()
        if place.get('sence_id') == no and place.get('space_name')) == 1, 120080)
    return row


def _work_level(tw):
    def build():
        buttons = tw.rows['goto_btn_config']
        levels = [v['open_level'] for v in tw.rows['play_index'].values()
                  if any(buttons.get(k, {}).get('page_name') == 'OFFLINE_WORK_PUBLISH'
                         for k in v.get('goto_button_no', ()))]
        require(len(levels) == 1, 120080)
        return levels[0]
    return generation_index(tw, 'work.open', None, build)


def _bowl_no(tw):
    # stuff_func:2268–2282. The begging action is button1_function 117.
    def build():
        buttons = tw.rows['stuff_button_config']
        matches = [n for n, row in tw.rows['stuff_items'].items()
                   if buttons.get(row.get('click_button_config'), {}).get('button1_function') == 117]
        require(len(matches) == 1, 122250)
        return matches[0]
    return generation_index(tw, 'work.bowl', None, build)


def __getattr__(name):
    # Older callers without a world use the same locked defaults.
    from .story_engine import locked_catalog
    if name == 'BOWL':
        return _bowl_no(locked_catalog())
    if name == 'WORK_REWARD':
        reward, = {r['reward_id_display'] for r in locked_catalog().rows['offline_work_stories'].values()}
        return reward
    raise AttributeError(name)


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
            # SERVER_DRAFT_POLICY: only the displayed pack, no reward-back credit.
            reward = _work_story(tw, mode).get('reward_id_display')
            require(positive(reward) and reward in tw.rows['rewards'], 120080)
            if mode not in owed:
                owed[mode] = reward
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
    # Ask post_restore to persist both sides of interrupted fee recovery
    # before exposing this login. Repeating it without intervening writes is safe.
    repair = bool(state[LOCAL].get('rescue_fee') or state.get('assassination', {}).get('published'))
    _trim_kills(j, tw, now)
    if j['is_in_jail'] and not _remaining(j, now):
        _release(state)
    from . import assassination
    assassination.recover(state, tw, now)
    _expire_market(state, tw, now)
    _leave_beg(state)
    _end_rescue(state)
    state[BAG].setdefault('capacity', tw.get('stuff_config', 18)['initial_num'])
    refresh(state, tw, now)
    return repair


def logout_change(player, ended):
    prop = player.actor.properties
    if not prop.has_root(LOCAL):
        return None
    work = prop.snapshot_root('offline_work', View.STORE)
    hunts = prop.snapshot_root('assassination', View.STORE) if prop.has_root('assassination') else {}
    if not (hunts.get('published') or hunts.get('in_pvp_battle') or work.get('work_mode_no')
            or prop.snapshot_root('online_work', View.STORE).get('is_in_begging')
            or prop.snapshot_root('jieyu', View.STORE).get('in_jieyu')):
        return None

    def save(state):
        if hunts:
            from . import assassination
            assassination.recover(state, player.session.app.world.tw, int(ended))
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
    require(state['base']['level'] >= _work_level(tw), 120080)
    refresh(state, tw, now)
    work, book = state['offline_work'], state[LOCAL]
    if action == 'offline_work_refresh':
        return {}
    if action == 'rpc_get_finished_offline_work':
        require(xingdang_growth.flag(args[0]), 120080)
        return [dict(x, event=[]) for x in work.get('work_history_queue', ())
                if not args[0] or day(tw, x['create_ts']) == day(tw, now) - 1]
    mode, value = args
    story = _work_story(tw, mode)
    slot = _slot(work, mode)
    if action == 'rpc_set_offline_work_config':
        # offline_work_hand_in_new_page:155-162,196-204 selects reusable
        # item numbers, never grants or charges for a client supplied list.
        require(type(value) is list and all(positive(n) for n in value), 120080)
        require(not value or story.get('if_stuff') == 1, 120080)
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


def _reset_cultivation(state, tw, now):
    """IdentityService.reset_peiyuan_level:337–348, text_msg[152643,152644].

    Refund completed levels and the unspent fraction of the next level once
    per game week. ACC is the stat, never the paid experience.
    """
    field = state['identity']
    last = field.get('last_clear_cultivate_time', 0)
    # identity_new_peiyuan:141–146 checks ERR_CLEAR_IN_CD (19), not a text ID.
    require(not last or day_play.week_of(day_play.game_day(tw, last))
            < day_play.week_of(day_play.game_day(tw, now)), 19)
    levels = field.get('attr_cultivate_level', {})
    points = field.get('attr_cultivate_exp', {})
    total = 0
    for key in levels.keys() | points.keys():
        require(key.lower() in ATTR and key == key.upper(), 11)
        rows = tw.rows['identity_attr_' + key.lower() + '_sf']
        level, partial = levels.get(key, 0), points.get(key, 0)
        require(0 <= level <= len(rows) and (partial == 0 or
                level < len(rows) and 0 < partial < rows[level + 1]['exp']), 11)
        total += sum(int(rows[i]['exp']) for i in range(1, level + 1)) + partial
    if not total:
        return {}
    cost = tw.get('identity_attr_base', 1)
    ticks, remainder = divmod(total, cost['exp'])
    require(not remainder, 11)
    yueli = state['base'].get('yueli', 0) + ticks * cost['yueli_fee']
    require(yueli < 1 << 63, 11)
    trade.credit(state, trade.TYPE_GOLD, ticks * cost['fee'])
    state['base']['yueli'] = yueli
    field.update(attr_cultivate_level={}, attr_cultivate_exp={}, last_clear_cultivate_time=now)
    return {}


def identity(state, tw, now, action, args):
    """identity_service:64-78,150-171,305-315. Never clear a P5 new identity."""
    field = state['identity']
    no = field.get('identity', 0)
    if action == 'identity_reset_cultivate_level':
        return _reset_cultivation(state, tw, now)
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


def cultivation_inputs(state, tw):
    """identity_property_new:32–49, identity_consts:56–65, formula_player
    1101/2073. One school attack leaf feeds both its minimum and maximum.
    """
    values = legacy_stats(state, tw)
    attack = values.pop('ATK_SF', 0)
    if attack:
        base = state['base']
        physical = tw.get('school_atk_type', 1)['school_list']
        magical = tw.get('school_atk_type', 2)['school_list']
        school = base['school']
        outer = school in physical or school not in magical and base.get('old_school') in physical
        yield 'SF_P_ATK' if outer else 'SF_M_ATK', attack
    for key, value in values.items():
        yield 'SF_' + key.removesuffix('_SF'), value


def profession_nodes(tw, job, level):
    require(positive(job) and job <= len(LIFE) and positive(level)
            and tw.rows['identity_choose'].get(job, {}).get('job_id') == job, 7)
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


def _price_skill(tw):
    # Only the price lookup skill defines most_view_goods_count at each level.
    rows = [v for v in tw.rows['identity_craft_skill_data'].values() if v.get('most_view_goods_count')]
    require(len({(v['skill_no'], v['job_id']) for v in rows}) == 1, 39)
    return rows


def _trader(state, tw):
    require(state.get('guild', {}).get('gid'), 7)
    require(state['identity'].get('identity') == _price_skill(tw)[0]['job_id'], 23)


def _task(state, cfg):
    for tid, task in state.get('tasks_data', {}).items():
        if type(task) is dict and task.get('No') == cfg['link_paoshang_task']:
            return tid
    return None


def story_view(state, tw):
    """Exclude ONLY validated activity instances from chapter._story_view."""
    tasks = state.get('tasks_data', {})
    book = state.get(LOCAL, {})
    owned = {}
    if book.get('market_task'):
        cfg = tw.get('xingshang_config', 1)
        if not state['paoshang'].get('is_during'):
            raise FieldError(('paoshang',), 'inactive_trip')
        owned[book['market_task']] = cfg['link_paoshang_task'], book['market_start']
    for record in state.get('assassination', {}).get('pool', {}).values():
        if record.get('ID') and record.get('No') in tw.rows['assassination_baibang_base']:
            owned[record['ID']] = record['No'], record['ts']
    if not owned:
        return state
    from . import chapter
    for tid, (number, start) in owned.items():
        row = tasks.get(tid, {})
        if (row.get('ID') != tid or row.get('No') != number or row.get('state') != chapter.DOING
                or row.get('task_valid_time') != start + tw.get('tasks', number)['invalid_time_period']):
            raise FieldError(('tasks_data',), 'activity_task_mismatch')
    return {**state, 'tasks_data': {k: v for k, v in tasks.items() if k not in owned
                                    and not (k == chapter.CURRENT and v in owned)}}


def add_job(state, tw, no, now):
    from . import chapter
    tid = new_id().hex()
    state.setdefault('tasks_data', {})[tid] = dict(
        ID=tid, No=no, state=chapter.DOING, task_valid_time=now + tw.get('tasks', no)['invalid_time_period'])
    return tid


def remove_job(state, tid):
    if not tid:
        return
    jobs = state.get('tasks_data', {})
    jobs.pop(tid, None)
    if jobs.get('current_task_id') == tid:
        jobs.pop('current_task_id')


def _close_market(state):
    book = state[LOCAL]
    remove_job(state, book.pop('market_task', None))
    book.pop('market_start', None)
    state['base']['baochao'] = 0
    state['paoshang'].update(is_during=False, basic_goods_inventory={}, basic_goods_last_price={})


def _expire_market(state, tw, now):
    book = state[LOCAL]
    if book.get('market_task'):
        no = tw.get('xingshang_config', 1)['link_paoshang_task']
        if now >= book['market_start'] + tw.get('tasks', no)['invalid_time_period']:
            _close_market(state)


def market(state, tw, now, action, args, scene, *, position=None, config=None):
    """xingshang_service:317-370,410-430. No special escort capital here.

    business_join:110-147 and xingshang_service:64-73,271-304. No special
    open rule for play_index[32] in this build (DKP fallback 0). Only issue
    non-spendable trip capital. Never add or subtract unverified guild assets.
    """
    p, b, wallet = state['paoshang'], state[LOCAL], state['base']
    cfg = tw.get('xingshang_config', 1)
    stock = p.setdefault('basic_goods_inventory', {})
    prices = p.setdefault('basic_goods_last_price', {})
    if action == 'paoshang_check_today':
        refresh(state, tw, now)
        _expire_market(state, tw, now)
        return {}
    if action == 'paoshang_qianliyan_by_goods_id':
        no, special = args
        require(positive(no) and xingdang_growth.flag(special), 10)
        levels = _price_skill(tw)
        skill = state['identity'].get('craft_skill_level', {}).get(levels[0]['skill_no'])
        require(skill, 38)
        matches = [v for v in levels if v['skill_level'] == skill]
        require(len(matches) == 1, 39)
        row = matches[0]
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
        _close_market(state)
        return {}
    _trader(state, tw)
    if action == 'paoshang_guild_money_exchange':
        refresh(state, tw, now)
        _expire_market(state, tw, now)
        require(not state.get('team', {}).get('team_id'), 36)
        require(not p.get('is_during') and not wallet.get('baochao') and not p.get('basic_goods_inventory')
                and not _task(state, cfg) and not xingshang_yabiao.running(state), 34)
        limit = cfg['baochao_max_count'] + state['identity'].get('wanfa_time_remain', 0)
        require(p.get('exchange_count', 0) < limit, 6)
        no = cfg['link_paoshang_task']
        row = tw.get('tasks', no)
        require(row['gameplay_ask_finish'] == cfg['link_gameplay_no'] and row['invalid_time_period'] > 0
                and wallet['level'] >= row['open_level'] and tw.rows.get('paoshang_price_base')
                and tw.get('rewards', cfg['baochao_rewards']).get('fixed_stuff'), 27)
        require(not any(isinstance(item, dict) and item.get('No') == cfg['baochao_stuff_no']
                        for item in state.get('normal_stuffs_data', {}).values()), 34)
        b.update(market_task=add_job(state, tw, no, now), market_start=now)
        p.update(is_during=True, exchange_count=p.get('exchange_count', 0) + 1)
        wallet['baochao'] = cfg['guild_money_exchange_quota']
        return {}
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
        # Only a completed ordinary trip (task 12001) opts into draft curves.
        _, unpaid = xingdang_growth.reward(state, tw, cfg['baochao_rewards'], bound=True, now=now,
                                           config=config)
        _close_market(state)
        return dict(unpaid=unpaid)
    npc = args[0]
    require(positive(npc) and tw.rows['xingshang_npc_space'].get(npc, {}).get('space_no') == scene, 8)
    if position is not None:
        from .chapter_rules import NPC_RADIUS
        try:
            _, point = xingshang_yabiao.stop(tw, npc)
        except day_play.Unsupported as exc:
            raise Refused(8) from exc
        require(math.dist(position, point) <= NPC_RADIUS, 8)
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
    # Sell the remaining stacks even after a previous sale reached the cap.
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
    number = _bowl_no(tw)
    item = state.get(item_routing.destination(tw, number), {}).get(trade.text_id(key), {})
    row = tw.get('stuff_items', number)
    require(item.get('No') == number and item.get('wrap_count') and not item.get('locked')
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


def bowl_candidates(world, viewer, scene):
    """online_work_service:79,368 and online_begging_config[1]. No offline proxies."""
    if not viewer or viewer.actor.body.spaceno != scene:
        return {}
    from .visibility import Actor, Stationary
    cfg = world.tw.get('online_begging_config', 1)
    comp = world.tw.get('components', cfg['interactcom_id'])
    live = {}
    cache = getattr(world, '_begging_bowls', {})
    result = {}
    for player in tuple(world.players.values()):
        props = player.actor.properties
        if (player.session.state != 'IN_GAME' or player.pending or not props.has_root(LOCAL)
                or not props.snapshot_root('online_work', View.STORE).get('is_in_begging')):
            continue
        book = props.snapshot_root(LOCAL, View.STORE)
        wire = book.get('bowl')
        if not wire:
            continue
        try:
            _bowl({k: props.snapshot_root(k, View.STORE) for k in ('base', 'normal_stuffs_data')},
                  world.tw, book.get('bowl_item'), trade.clock())
        except Refused:
            continue
        body = player.actor.body
        owner = player.actor.entity.wire_id
        actor = cache.get(wire)
        if actor is None:
            entity = world.app.entity('InteractComEntity', world.app.codec.parse(wire))
            x, y, z = body.position
            dx, dy, dz = cfg['interactcom_id_offset']
            c, s = math.cos(body.yaw), math.sin(body.yaw)
            pos = (x + dx*c + dz*s, y + dy, z + dz*c - dx*s)
            data = dict(No=comp['id'], com_serial_id=0, online_work_avatar_id=owner)
            actor = Actor(entity, Properties(entity.guid, BOWL_ENTITY, LIVE_VERSION, data),
                          Stationary(pos, body.yaw), template=comp['stuff_id'])
        live[wire] = actor
        if math.dist(body.position, actor.body.position) > cfg['luzou_distance']:
            continue
        if body.spaceno == scene and player.space_id == viewer.space_id:
            result[actor.guid] = actor
    world._begging_bowls = live
    return result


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
            _work_story(tw, row['suc_mail_work'])
    return result


def _end_rescue(state, *, won=False):
    # Only the initiating character holds a fee. A disconnect, failed entry
    # or crash followed by login releases it in the same checkpoint.
    fee = state[LOCAL].pop('rescue_fee', 0)
    if fee and not won:
        trade.credit(state, trade.TYPE_GOLD, fee)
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
        # jieyu_consts.E_START_JIEYU_FUBEN_FAILED, jieyu_service:156 HINT_MSG.
        # A single-character transaction can never create the team's private scene.
        raise Refused(29)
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
        # An old checkpoint or a client-supplied trap number is not a live key.
        raise Refused(18)
    return dict(state=book['rescue_phase'], start_time=book['rescue_ts'],
                rescue_pid=book.get('rescue_pid', b''), key_player_id=owner if info['jieyu_has_key'] else b'')


def install(world):
    """Call only with the chapter, scene, battle and tick hooks installed."""
    world.bounties = {}
    world.rescue_runs = {}


async def crime_locked(world, player, *, safe_area, victim, captured, operation):
    """Authoritative world kill/guard event; no client-supplied verdict or victim."""
    now = trade.clock()

    def change(data):
        level = record_kill(data, world.tw, now, safe_area=safe_area, victim=victim)
        if captured and level:
            data['jail']['need_pull_jail'] = True
            prison(data, world.tw, now, 'jail_caught_into_prison')
        return b'crime'

    receipt = await world.change_locked(player, 'crime:' + operation, change)
    if captured:
        await prison_transfer_locked(world, player)
    return receipt


@dataclass
class Rescue:
    space: bytes
    members: tuple
    prisoner: object
    sentence: int
    origin: dict
    start: int
    waves: list
    key: object
    phase: int = 0
    announced: int = 0
    carrier: object = None
    collecting: object = None
    ready: float = 0
    changed: int = 0

    def actors(self):
        return (*self.members, self.prisoner)

    def status(self):
        result = dict(state=self.phase, start_time=self.changed or self.start,
                      rescue_pid=self.prisoner.actor.entity.wire_id,
                      key_player_id=self.carrier.actor.entity.wire_id if self.carrier else b'')
        if self.phase == 3:
            result['real_key'] = list(self.key.body.position)
        return result


async def prison_transfer_locked(world, player):
    """jail_data[1].scene/location, out_map/out_location. Only a sentence enters 18."""
    if not live(world, player):
        return
    cfg = world.tw.get('jail_data', 1)
    jailed = player.actor.properties.snapshot_root('jail', View.STORE)['is_in_jail']
    if jailed == (player.actor.body.spaceno == cfg['scene']):
        return
    scene, pos = (cfg['scene'], cfg['location']) if jailed else (cfg['out_map'], cfg['out_location'])
    yaw = world.tw.get('scene_info', scene)['orientation']
    await world.visits.story_transfer(player, scene, pos, yaw, 'jail')


def _party(world, leader):
    pid = leader.actor.entity.wire_id
    team = world.teams.by_member.get(pid)
    require(team, 1)
    require(team.leader == pid, 2)
    others = tuple(world.teams.active(p) for p in team.slots if p and p != pid)
    require(all(others), 21)
    cfg = world.tw.get('jieyu_data', 1)
    require(1 + len(others) >= world.tw.get('scene_info', cfg['scene'])['team_min_num'], 3)
    return (leader, *others)


def _prepare(world, party, prisoner, now):
    """WAIT_KILL events list required enemies. Trap numbers are not entity ids."""
    from .dungeon_flow import RELEASE, WAIT_KILL
    from .monsters import MonsterPoint
    from .visibility import Actor, Stationary
    from hjyy.sync.adventure import COLLECTED
    tw = world.tw
    cfg = tw.get('jieyu_data', 1)
    scene = cfg['scene']
    prefix = f'spaces.s{scene}.'
    traps = tw.rows.get(prefix + 'trap', {})
    events = tw.rows.get(prefix + 'event', {})
    waits = sorted(k for k, row in events.items() if row.get('No') == WAIT_KILL)
    releases = {}
    for row in events.values():
        if row.get('No') == RELEASE:
            for gate in row.get('next_event', ()):
                releases.setdefault(gate, set()).update(row.get('monster_id_released', ()))
    require(all(k in traps for k in (*cfg['key_random'], *cfg['road_point_no']))
            and tw.rows.get(prefix + 'monster') and waits and releases.keys() == set(waits), 29)
    space, waves = new_id(), []
    for n in waits:
        require(releases[n] and releases[n] == set(events[n].get('monsters_id_detected', ())), 29)
        wave = {}
        for serial in events[n]['monsters_id_detected']:
            actor = MonsterPoint.load(tw, scene, serial).create(world.app)
            actor.body.private_space = space
            wave[actor.guid] = actor
        require(len(wave) == events[n]['number_killed'], 29)
        waves.append(wave)
    require(len(waves[-1]) == 1 and next(iter(waves[-1].values())).template == cfg['boss_id'], 29)
    serial = RNG.choice(cfg['key_random'])
    pos = traps[serial]['position']
    no = cfg['collect_no']
    require(tw.get('collection_stuffs', no)['duration'] > 0, 29)
    entity = world.app.entity('CollectedEntity', new_id())
    key = Actor(entity, Properties(entity.guid, COLLECTED, LIVE_VERSION, dict(No=no, collector_num=0)),
                Stationary(pos, 0.), serial, no)
    j = prisoner.actor.properties.snapshot_root('jail', View.STORE)
    require(_remaining(j, now), 4)
    require(not _block_time(j, now), 116743, left_time=ceil(_block_time(j, now) / 60),
            nickname=prisoner.actor.properties.snapshot_root('base', View.OWNER)['nickname'])
    origins = {p.actor.guid: (p.actor.body.spaceno, p.actor.body.position, p.actor.body.yaw) for p in party}
    return Rescue(space, party, prisoner, j['jail_start_time'], origins, now, waves, key)


def _run(world, player):
    return next((r for r in world.rescue_runs.values() if any(p is player for p in r.members)), None)


async def start_rescue(world, leader, uid):
    from .visits import occupied
    require(type(uid) is bytes and uid != leader.actor.entity.wire_id, 19)
    prisoner = next((p for p in world.players.values() if p.actor.entity.wire_id == uid), None)
    require(prisoner, 4)
    party = _party(world, leader)
    require(all(p is not prisoner for p in party), 19)
    async with locked((*party, prisoner)):
        require(all(live(world, p) for p in (*party, prisoner)) and _party(world, leader) == party, 21)
        require(not any(r.prisoner is prisoner for r in world.rescue_runs.values()), 27)
        cfg = world.tw.get('jieyu_data', 1)
        scene = world.tw.get('scene_info', cfg['scene'])
        for p in party:
            require(not _run(world, p) and not occupied(world, p) and not p.combat.dead and not p.combat.in_battle
                    and not p.actor.properties.snapshot_root('jail', View.STORE)['is_in_jail']
                    and not p.actor.properties.snapshot_root('online_work', View.STORE)['is_in_begging']
                    and p.actor.body.spaceno == leader.actor.body.spaceno and p.space_id == leader.space_id, 18)
        team = leader.actor.properties.snapshot_root('team', View.OWNER)
        require(not team.get('cross_team_tag') and not team.get('cs_team_tag'), 18)
        now = trade.clock()
        run = _prepare(world, party, prisoner, now)

        def enter(data, payer):
            require(not data['jieyu']['in_jieyu'], 10)
            if payer:
                trade.debit(data, trade.TYPE_GOLD, cfg['real_money'], 22)
                data[LOCAL]['rescue_fee'] = cfg['real_money']
            data['jieyu'].update(in_jieyu=True, is_guard=False, jieyu_has_key=False)
            data[LOCAL].update(rescue_pid=uid, rescue_ts=now, rescue_phase=0)

        await group_change(world, [(p, lambda d, payer=p is leader: enter(d, payer)) for p in party])
        world.rescue_runs[run.space] = run
        try:
            for p in party:
                await world.visits.dungeon_transfer(p, cfg['scene'], world.app.codec.wire(run.space),
                                                    scene['entrance'], scene['orientation'], 'jieyu')
        except BaseException:
            await _finish_locked(world, run, 29)
            raise
        return run.status()


def rescue_candidates(world, viewer, scene):
    if not viewer or scene != world.tw.get('jieyu_data', 1)['scene']:
        return {}
    run = getattr(world, 'rescue_runs', {}).get(viewer.space_id)
    if not run or not any(p is viewer for p in run.members):
        return {}
    result = {p.actor.guid: p.actor for p in run.members if live(world, p) and p.space_id == run.space}
    if run.waves:
        result.update(run.waves[0])
    if run.phase == 2:
        result[run.key.guid] = run.key
    return result


def limit_health(world, player, actor, hp):
    """Preserve jieyu_consts.STATE_BOSS_LOW_HP even for a large first strike."""
    run = getattr(world, 'rescue_runs', {}).get(getattr(player, 'space_id', None))
    if run and run.phase == 0 and len(run.waves) == 1 and run.waves[0].get(actor.guid) is actor:
        return max(hp, ceil(actor.body.attrs['HP_MAX'] * world.tw.get('jieyu_data', 1)['pvp_start_blood_rate']))
    return hp


def record_hit(world, player, actor):
    """After battle_hits._strike published HP/death. Never accept a client kill count."""
    run = getattr(world, 'rescue_runs', {}).get(getattr(player, 'space_id', None))
    if (not run or not run.waves or run.waves[0].get(actor.guid) is not actor
            or not any(p is player for p in run.members)):
        return
    cfg = world.tw.get('jieyu_data', 1)
    hp = actor.body.attrs['HP']
    if actor.template == cfg['boss_id'] and hp <= ceil(actor.body.attrs['HP_MAX'] * cfg['pvp_start_blood_rate']):
        run.phase = 1
    if hp or actor.body.died is None:
        return
    del run.waves[0][actor.guid]
    if not run.waves[0]:
        run.waves.pop(0)
        if not run.waves:
            run.phase, run.changed = 2, trade.clock()


async def _finish_locked(world, run, code):
    """Fee and jailbreak share the final revision; every other exit refunds."""
    won = code == 15
    changes = [(p, lambda state: _end_rescue(state, won=won)) for p in run.members
               if world.players.get(p.actor.guid) is p and p.session.state == 'IN_GAME']
    if won:
        changes.append((run.prisoner, _release))
    if changes:
        await group_change(world, changes)
    run.phase = 5
    world.rescue_runs.pop(run.space, None)
    if won:
        await prison_transfer_locked(world, run.prisoner)
    for p in run.members:
        if live(world, p) and p.space_id == run.space:
            number, pos, yaw = run.origin[p.actor.guid]
            try:
                await p.session.reply('rpc_jieyu_event', dict(event=6, errcode=code, data=run.status()))
                await world.visits.story_transfer(p, number, pos, yaw, 'jieyu_leave')
            except ConnectionError:
                continue


def _inside(actor, point):
    x, y, z = actor.body.position
    a, b, c = point['position']
    return math.hypot(x-a, z-c) <= point['radius'] and abs(y-b) <= point['height']


async def progress_rescue(world, run, now, *, player=None, action=None, args=()):
    """jieyu_service:179-232,288-298,327-342. Only a live key holder can pass both traps."""
    async with locked(run.actors()):
        require(world.rescue_runs.get(run.space) is run, 12)
        cfg = world.tw.get('jieyu_data', 1)
        j = run.prisoner.actor.properties.snapshot_root('jail', View.STORE)
        code = None
        if action == 'jieyu_leave':
            code = 12
        elif now >= run.start + cfg['pvp_battle_time']:
            code = 13
        elif not _remaining(j, now) or j['jail_start_time'] != run.sentence:
            code = 16
        elif any(world.players.get(p.actor.guid) is not p or p.session.state != 'IN_GAME' for p in run.actors()):
            code = 17
        elif any(p.combat.dead or p.space_id != run.space for p in run.members):
            code = 24
        else:
            try:
                if _party(world, run.members[0]) != run.members and not any(p.pending for p in run.members):
                    code = 18
            except Refused:
                if not any(p.pending for p in run.members):
                    code = 18
        if code:
            await _finish_locked(world, run, code)
            return run.status()
        if any(p.pending for p in run.members):
            return run.status()
        key = run.key
        collection = world.tw.get('collection_stuffs', key.template)
        def nearby(p):
            member = p.view.members.get(key.guid)
            return (member and member.actor is key and not p.combat.dead
                    and math.dist(p.actor.body.position, key.body.position) <= collection['mining_distance'])
        if run.collecting:
            if not nearby(run.collecting):
                run.collecting = None
            elif now >= run.ready:
                carrier = run.collecting
                def hold(data):
                    data['jieyu']['jieyu_has_key'] = True
                await group_change(world, [(carrier, hold)])
                run.carrier, run.phase, run.collecting = carrier, 3, None
        if action == 'jieyu_start_collect':
            require(run.phase == 2 and not run.collecting and args[0] == key.entity.wire_id
                    and nearby(player), 18)
            run.collecting, run.ready = player, now + collection['duration']
        if run.phase in (3, 4):
            trap = world.tw.get(f"spaces.s{cfg['scene']}.trap", cfg['road_point_no'][run.phase - 3])
            if _inside(run.carrier.actor, trap):
                if run.phase == 3:
                    run.phase = 4
                else:
                    await _finish_locked(world, run, 15)
        if action is None and run.phase != 5 and run.announced != run.phase:
            run.announced = run.phase
            for member in run.members:
                if live(world, member):
                    await member.session.reply('rpc_jieyu_event', dict(event=5, errcode=0, data=run.status()))
        return run.status()


async def tick_locked(world, player, now):
    """Refresh expired solo activities on an online character, under their lock."""
    if not live(world, player) or not player.actor.properties.has_root(LOCAL):
        return
    props = player.actor.properties
    book = props.snapshot_root(LOCAL, View.STORE)
    jail = props.snapshot_root('jail', View.STORE)
    from . import assassination
    hunt = props.snapshot_root('assassination', View.STORE)
    expired_hunt = assassination.white_expired(hunt, world.tw, now)
    market = world.tw.get('xingshang_config', 1)['link_paoshang_task']
    expired = (book.get('market_task') and
               now >= book['market_start'] + world.tw.get('tasks', market)['invalid_time_period'])
    stale_bowl = False
    if book.get('bowl'):
        try:
            _bowl({k: props.snapshot_root(k, View.STORE) for k in ('base', 'normal_stuffs_data')},
                  world.tw, book.get('bowl_item'), now)
            actor = getattr(world, '_begging_bowls', {}).get(book['bowl'])
            stale_bowl = bool(actor and math.dist(player.actor.body.position, actor.body.position) >
                              world.tw.get('online_begging_config', 1)['luzou_distance'])
        except Refused:
            stale_bowl = True
    if expired or expired_hunt or stale_bowl or (jail['is_in_jail'] and not _remaining(jail, now)):
        def clear(state):
            if expired_hunt:
                task = hunt['current_task']
                assassination.give_up(state, world.tw, task['task_lv'], task['task_id'], int(now))
            if stale_bowl:
                _leave_beg(state)
            if expired:
                _close_market(state)
            if state['jail']['is_in_jail'] and not _remaining(state['jail'], now):
                _release(state)
        await group_change(world, [(player, clear)])
    if player.actor.body.spaceno == world.tw.get('jieyu_data', 1)['scene'] and not _run(world, player):
        # A failed multi-peer transfer can have an outstanding map acknowledgement.
        scene, pos, yaw = world.visits.return_point(player)
        await world.visits.story_transfer(player, scene, pos, yaw, 'jieyu_abort')
    else:
        await prison_transfer_locked(world, player)


async def tick(world, now):
    """World periodic hook, outside player locks. No client poll needed for refunds."""
    from . import assassination, p10_scene
    await assassination.expire(world, now)
    for run in tuple(world.rescue_runs.values()):
        try:
            await p10_scene.finish_locked(progress_rescue(world, run, now), 'jieyu-progress')
        except Refused as exc:
            if exc.code != 12:
                raise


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
