"""TW 63.1.1.79 guild and faction extensions. server-only draft.

Direct callers: docs/M3_WAVE_B2_SPEC.md. GuildObj remains an RPC projection
(imp_guild:28-39,235,366,396,739), never a shared replica of an avatar.
SERVER_DRAFT_POLICY: local guild membership is authoritative. No cross-realm
scores, event winners, equipment values or missing activity assignments are
inferred from clicks. Advance the guild ledger in the character transaction
or in a single immediate transaction, always under the membership lock.
"""
from collections import Counter
from datetime import datetime, timedelta
import json
import sqlite3
import time
from uuid import uuid4

from hjyy.config import ROOT
from hjyy.storage import guild as store
from hjyy.sync import b2_guild_force as fields
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from hjyy.sync.store import _dump, _unpack
from . import (day_play, guild, guild_members, guild_rewards, guild_sit,
               item_routing, mail, money_exchange, p11_treasure_guild_war as wars,
               p12_pvp_guild_gaps as gaps)
from .movement import movement_delivery
from .tables import TableError, positive

SCHEMA = (ROOT / 'migrations' / '020_b2_guild_force.sql').read_text()
PREFIX = 'rpc_guild_'
# common/consts/{guild_consts,force_consts,shilizhan_consts}, common/errcode.
NO_FUNDS, NO_DKP, NO_STOCK = 109095, 110003, 109040
NOT_STARTED, NO_REGION = 116013, 116015
MONEY = {**guild_rewards.PLAYER_TOKENS, 2000: money_exchange.WALLETS[2000]}
EVENTS = {
    'shilizhan_vote': 1, 'shilizhan_get_advantage': 3, 'shilizhan_apply_enter': 4,
    'shilizhan_collect_flag': 5, 'shilizhan_pull_person_one_rank': 6,
    'shilizhan_pull_guild_one_rank': 7, 'shilizhan_pick_backup_task': 8,
    'shilizhan_get_battle_info': 9, 'shilizhan_get_backup_task_info': 10,
    'shilizhan_get_all_battle_info': 12, 'get_shilizhan_panacea_task_info': 13,
    'shilizhan_get_battle_result': 15, 'shilizhan_pick_panacea_task': 18,
    'shilizhan_pull_finish_info': 20,
}


def _check(ok, code=guild.PARA):
    if not ok:
        raise guild.GuildError(code)


def _text(raw, code=guild.PARA):
    value = guild.text(raw)
    _check(value and value.strip() and value.isprintable(), code)
    return value


def _flag(raw):
    _check(type(raw) in (int, bool) and raw in (0, 1))
    return bool(raw)


def _row(tw, table, no, error=guild.PARA):
    _check(positive(no) and no in tw.rows[table], error)
    return tw.get(table, no)


def _spend(state, token, amount):
    _check(positive(amount))
    if token in money_exchange.DEST_WALLETS:
        _check(money_exchange._available(state['base'], token) >= amount,
               money_exchange.LACK[token])
        money_exchange._charge(state['base'], token, amount)
        return
    _check(token in MONEY)
    key = MONEY[token]
    _check(state['base'].get(key, 0) >= amount, NO_DKP if token == 7 else 116377)
    state['base'][key] -= amount


def _funds(db, gid, cost):
    _check(positive(cost))
    _check(db.execute('UPDATE guild_assets SET found=found-? WHERE gid=? AND found>=?',
                      (cost, gid, cost)).rowcount, NO_FUNDS)


def _load(db, gid):
    row = db.execute('SELECT data FROM b2_guild_state WHERE gid=?', (gid,)).fetchone()
    return _unpack(json.loads(row[0])) if row else {}


def _save(db, gid, data):
    db.execute('INSERT INTO b2_guild_state VALUES (?,?) ON CONFLICT(gid) DO UPDATE SET data=excluded.data',
               (gid, _dump(data)))


def _permitted(tw, title, op, code=guild.PERMISSION_DENIED):
    _check(guild.permits(tw, title, op), code)


def _mall_periods(tw, now):
    """guild_mall_prop.refresh_rule_text: 37 daily at 18:00, 30 Sat at 20:40.

    guild_mall_info.timepoint and the end of force_const_config's battle
    give the corresponding local boundaries independently of the 05:00 day.
    """
    local = datetime.fromtimestamp(now, day_play.TZ)
    hour, = tw.get('guild_mall_info', 1)['timepoint']
    day = (local - timedelta(hours=hour)).date()
    cfg = tw.get('force_const_config', 1)
    weekday, h, m, s = cfg['battle_start_time']
    shifted = (local - timedelta(hours=h, minutes=m + cfg['battle_last_time'], seconds=s)).date()
    week = shifted - timedelta(days=(shifted.isoweekday() - weekday) % 7)
    return day.toordinal(), week.toordinal()


def refresh(state, tw, now):
    """Refresh personal counters on the same boundaries as the shared stock."""
    fields.restore(state)
    local, owner = state[fields.LOCAL], state['guild']
    last = local['refreshed']
    if last >= now:
        return
    old_day, old_week = _mall_periods(tw, last)
    day, week = _mall_periods(tw, now)
    daily = not last or day_play.game_day(tw, last) < day_play.game_day(tw, now)
    if old_day != day or old_week != week:
        owner['item_times'] = {
            k: v for k, v in owner['item_times'].items()
            if (old_week == week if tw.get('guild_mall_prop', k).get('max_buy_per_no_refresh')
                else old_day == day)}
        local['refreshed'] = now
    if not daily:
        return
    owner['donate_num'] = {k: v for k, v in owner['donate_num'].items()
                           if not tw.get('guild_donate_info', k).get('refresh_bool')}
    owner.update(xingshang_stuff_num=0, guild_sit_stuff_use=0)
    state['forces'].update(guild_email_send_num={}, force_task_num=0)
    local['refreshed'] = now


def _can_unlock(row, level, guests):
    # avatar/guild:3180. Ranked or season-only guests need explicit awards.
    return (row.get('guest_special_type') != 1 and row.get('hire_fee')
            and row.get('unlock_group_level', 0) <= level and not row.get('unlock_stage')
            and all(guests.get(no, {}).get('is_hire') for no in row.get('unlock_pre_guest', ())))


def _guests(tw, level, data):
    guests = data.setdefault('guests', {})
    for no, row in tw.rows['guild_force_follower_info'].items():
        if _can_unlock(row, level, guests):
            # avatar/guild:3074
            guests.setdefault(no, dict(level=1, visible=True, feast_num=0, last_feast_time=0,
                                       is_hire=False, exist_time=0, hire_time=0))
    return guests


def stock(tw, data, now):
    """avatar/guild:3355–3552. Shared restock and personal daily limits differ."""
    day, week = _mall_periods(tw, now)
    rows = tw.rows['guild_mall_prop']
    last = data.get('refill', 0)
    # A legacy ledger has only the last daily ordinal. Keep ambiguous
    # same-Saturday sales; discard any that predate this week's refill.
    previous = data.get('weekly_refill', last)
    sold = data.setdefault('sold', {})
    for no in tuple(sold):
        weekly = rows[no].get('prop_num_no_refresh')
        if (week > previous if weekly else day > last):
            del sold[no]
    data['refill'] = max(day, last)
    data['weekly_refill'] = max(week, data.get('weekly_refill', 0))
    totals = Counter({n: r['prop_num'] for n, r in rows.items() if r.get('prop_num')})
    for no, guest in data.get('guests', {}).items():
        options = tw.get('guild_force_follower_info', no).get('prop_id')
        if guest['is_hire'] and options:
            for prop, num in options[min(len(options), guest['level']) - 1]:
                totals[prop] += num
    return {n: max(0, count - data['sold'].get(n, 0)) for n, count in totals.items()}


def buy(state, tw, prop, count):
    """guild_shop_popup2:217,298. The wire id is a row, prop_id its item."""
    row = _row(tw, 'guild_mall_prop', prop)
    counts = state['guild']['item_times']
    _check(positive(count) and count + counts.get(prop, 0) <= row.get('max_buy_per', 0),
           guild.NUM_INVALID)
    for key in ('price1', 'price2'):
        if key in row:
            token, price = row[key]
            _spend(state, token, count * price)
    no, bind = day_play.split_bound(row['prop_id'], tw)
    item_routing.grant_stacks(state, tw, [(no, count)], bind=bind)
    counts[prop] = counts.get(prop, 0) + count


def reserve(tw, data, now, prop, count):
    _check(positive(prop) and positive(count) and stock(tw, data, now).get(prop, 0) >= count,
           NO_STOCK)
    data['sold'][prop] = data['sold'].get(prop, 0) + count


def donate(state, tw, no):
    # guild_donate_banggong:151 and avatar/guild:6439
    row = _row(tw, 'guild_donate_info', no)
    counts = state['guild']['donate_num']
    _check(counts.get(no, 0) < row['donate_limit'], guild.NUM_INVALID)
    _spend(state, *row['cost_type'])
    tokens = dict(row['donate_rewards'])
    _check(set(tokens) == {7, 9})
    state['base']['guild_dkp'] = state['base'].get('guild_dkp', 0) + tokens[7]
    counts[no] = counts.get(no, 0) + 1
    return tokens[7], tokens[9], row['donate_active']


def _period(level, now):
    # guild_level.fenhong_day, fenhong_time_node; Taipei calendar.
    local = datetime.fromtimestamp(now, day_play.TZ)
    day, = level['fenhong_day']
    (h, m, s), = level['fenhong_time_node']
    due = local.replace(hour=h, minute=m, second=s, microsecond=0)
    due += timedelta(days=(day - local.isoweekday()) % 7)
    return int((due if due > local else due + timedelta(weeks=1)).timestamp())


def record_donation(db, tw, gid, pid, level, data, now, reward):
    value, found, active = reward
    store.add_assets(db, gid, found, 0, 0, level['fortune_storage_max'])
    data['active'] = min(level['huoyuedu_max'], data.get('active', 0) + active)
    db.execute('INSERT INTO b2_guild_earnings VALUES(?,?,?,?) ON CONFLICT(gid,period,pid) '
               'DO UPDATE SET contribution=contribution+excluded.contribution',
               (gid, _period(level, now), pid, value))


def settle_bonus(db, tw, gid, level, data, now):
    """text_msg[162011], guild_bonus_rate:73, avatar/guild:6013.

    SERVER_DRAFT_POLICY: settle on first guild transaction after the boundary.
    Only recorded positive earnings qualify. Weight eligible titles by
    guild_op_permission.dividend_weigh; never distribute rounding leftovers.
    """
    due = [p for p, in db.execute('SELECT DISTINCT period FROM b2_guild_earnings '
                                 'WHERE gid=? AND period<=? ORDER BY period', (gid, now))]
    for period in due:
        earners = list(db.execute(
            'SELECT e.pid,m.title FROM b2_guild_earnings e JOIN guild_members m USING(gid,pid) '
            'WHERE e.gid=? AND e.period=? AND m.joined_at<=?', (gid, period, period)))
        db.execute('DELETE FROM b2_guild_earnings WHERE gid=? AND period=?', (gid, period))
        found = store.assets(db, gid)[0]
        if found < level['fenhong_min'] or not earners:
            continue
        rate = data.get('bonus_rate', level['fenhong_percent'] * 100)
        budget = int(found * min(rate, level['fenhong_percent_max'] * 100) / 100)
        weights = {pid: tw.get('guild_op_permission', title).get('dividend_weigh', 0)
                   for pid, title in earners}
        total = sum(weights.values())
        if not total:
            continue
        cap, = level['fenhong_max_value']
        for pid, weight in weights.items():
            amount = min(cap, budget * weight // total)
            if amount:
                _funds(db, gid, amount)
                db.execute('INSERT INTO b2_guild_payouts(gid,period,pid,amount) VALUES(?,?,?,?)',
                           (gid, period, pid, amount))


def _mail_cost(tw, title, sent):
    # guild_mail_handler:24-105. The send check and price display disagree
    # exactly at bracket transitions. Refuse ambiguous charges.
    free = tw.get('guild_op_permission', title).get('guild_mail_free_time')
    _check(free is not None, 116380)
    if sent < free:
        return None
    paid = sent - free + 1
    prices = tw.get('guild_base', 1)['guild_mail_cost']
    before = max(line for line in prices if line[0] < paid)
    shown = max(line for line in prices if line[0] <= paid)
    _check(before[1:] == shown[1:])
    return shown[1:]


def mail_debit(state, tw, title, subject, body):
    conf = tw.get('guild_base', 1)
    _check(len(subject) <= conf['guild_mail_title_length'], 116381)
    _check(len(body) <= conf['guild_mail_txt_length'], 116382)
    sent = state['forces']['guild_email_send_num']
    charge = _mail_cost(tw, title, sent.get(title, 0))
    if charge:
        _spend(state, *charge)
    sent[title] = sent.get(title, 0) + 1


def deliver(db, tw, gid, pid, data, now, subject, body):
    # avatar/guild:5172-5184; guild mail is text-only and transactional.
    config = tw.get('guild_base', 1)
    info = data.setdefault('email', {})
    previous = info.get('last_send_time', 0)
    _check(not previous or now - previous >= config['guild_mail_cd'], 116384)
    if day_play.game_day(tw, previous) != day_play.game_day(tw, now):
        info['today_send_num'] = 0
    _check(info.get('today_send_num', 0) < config['guild_mail_day_limit'], 116383)
    info.update(last_send_time=now, today_send_num=info.get('today_send_num', 0) + 1)
    profile = store.profile(db, pid)
    _check(profile, guild.NEED_REFRESH)
    for target in store.member_ids(db, gid):
        record = mail.prepare_record(tw, target, etype=mail.GUILD_EMAIL, title=subject,
                                     content=body, sender=profile['nickname'], sender_npc=0,
                                     source='guild', now=now)
        db.execute('INSERT INTO character_emails(eid,character_id,etype,sender,title,content,'
                   'created_at,expire_at,source) VALUES(:eid,:character_id,:etype,:sender,'
                   ':title,:content,:created_at,:expire_at,:source)', record)


def enrich_guild(db, codec, tw, gid, result, now):
    """Only called on the per-member GuildObj created by guild.syn_data."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='b2_guild_state'").fetchone():
        return
    data = _load(db, gid)
    obj = result['__cc_guild__']
    guests = _guests(tw, obj['base']['level'], data)
    obj['base'].update(hire_guest_num=sum(g['is_hire'] for g in guests.values()),
                       activeness=data.get('active', 0))
    for key in ('gid_medal_text', 'gid_medal_bg', 'auto_combine_flag'):
        if key in data:
            obj['base'][key] = data[key]
    for key in ('auto_accept_flag', 'joining_requirements', 'guild_boss', 'email',
                'guild_adjusted_activity_time'):
        if key in data:
            obj[key] = data[key]
    if 'bonus_rate' in data:
        obj['misc']['bonus_rate'] = data['bonus_rate']
    obj.setdefault('force_info', {}).update(guest=guests, force_exp=data.get('force_exp', 0),
                                            force_change_time=data.get('changes', []))
    obj.update(mall_level=1, mall_items=stock(tw, data, now))
    obj['bonus'] = {codec.wire(pid): amount for pid, amount in db.execute(
        'SELECT pid,SUM(amount) FROM b2_guild_payouts WHERE gid=? AND claimed=0 GROUP BY pid',
        (gid,))}
    for pid, amount in db.execute('SELECT pid,SUM(contribution) FROM b2_guild_earnings '
                                  'WHERE gid=? GROUP BY pid', (gid,)):
        if codec.wire(pid) in obj['mem']:
            obj['mem'][codec.wire(pid)]['dkp_week'] = amount


def feed(state, tw, stacks):
    """guild_upgrade_follower_items:148 sends instance -> {No,count}."""
    _check(type(stacks) is dict and stacks, 109118)
    selected = Counter()
    for key, item in stacks.items():
        _check(type(key) is str and type(item) is dict and set(item) == {'No', 'count'}, 109118)
        no, count = item['No'], item['count']
        _row(tw, 'guild_force_follower_stuff_exp', no, 109118)
        entry = state.get(item_routing.destination(tw, no), {}).get(key)
        _check(entry and entry.get('No') == no and positive(count)
               and entry['wrap_count'] >= count, 109118)
        selected[no] += count
    total = 0
    for no, count in selected.items():
        _check(item_routing.consume_material(state, tw, no, count), 109118)
        total += tw.get('guild_force_follower_stuff_exp', no)['menke_exp'] * count
    return total


def follower(db, tw, record, data, op, no, title, now):
    """avatar/guild:962–1024,3034–3180; text_msg[162239] for season limits."""
    gid, level = record['gid'], record['level']
    _permitted(tw, title, 'hire_guest' if op in ('hire_guest', 'fire_guest') else 'guest_upgrade')
    row = _row(tw, 'guild_force_follower_info', no, 109116)
    guests = _guests(tw, level, data)
    _check(no in guests and _can_unlock(row, level, guests), 109116)
    guest = guests[no]
    tier = guest['level']
    config = tw.get('guild_level', level)
    if row.get('pozhen_menke_exp'):
        _check(not wars.current_wars(db, gid, now, kind='force'), 162180)
    if op == 'hire_guest':
        _check(not guest['is_hire'], 109400)
        _check(sum(g['is_hire'] for g in guests.values()) < config['menke_max'], 109096)
        _check(row.get('hire_cost', 9) == 9, 233244)
        _funds(db, gid, row['hire_fee'])
        guest.update(is_hire=True, hire_time=now)
        return
    _check(guest['is_hire'], 109039)
    if op == 'fire_guest':
        _check(not row.get('cannot_fire') and now >= guest['hire_time'] + row.get('fire_cd', 0) * 3600, 233226)
        _check(not any(g['is_hire'] and no in tw.get('guild_force_follower_info', k)
                       .get('unlock_pre_guest', ()) for k, g in guests.items()), 233226)
        del guests[no]
        _guests(tw, level, data)
        if guest.get('degrade_time') and no in guests:
            guests[no]['degrade_time'] = guest['degrade_time']
        return
    _check(row.get('uplevel_cost_type', 9) == 9, 233244)
    costs = row.get('uplevel_cost', ())
    if op == 'upgrade_guest':
        _check(tier <= len(costs) and (not guest.get('degrade_time') or now - guest['degrade_time']
               >= tw.get('guild_base', 1)['lock_menke_time'] * 86400), 209086)
        if 'pozhen_menke_exp' in row:
            _check(tier < data.get('season_cap', 0), 209086)
            needed = row['pozhen_menke_exp'][tier - 1]
            _check(guest.get('exp', 0) >= needed, 162179)
            guest['exp'] -= needed
        _funds(db, gid, costs[tier - 1])
        guest.update(level=tier + 1, upgrade_time=now)
    else:
        base = tw.get('guild_base', 1)
        _check(op == 'degrade_guest' and 1 < tier <= 1 + len(costs)
               and 'pozhen_menke_exp' not in row, 209085)
        # guild_follower_detail:473,524,539 lock the opposite action.
        _check(not guest.get('upgrade_time') or now - guest['upgrade_time']
               >= base['menke_jiangji_cd'] * 86400, 209085)
        refund = int(costs[tier - 2] * base['down_menke_percent'])
        store.add_assets(db, gid, refund, 0, 0, config['fortune_storage_max'])
        guest.update(level=tier - 1, degrade_time=now)


def _upgrade(db, tw, record, data):
    # avatar/guild:1726 checks visible guest levels. guild_level is indexed by current level.
    gid, level = record['gid'], record['level']
    row = tw.get('guild_level', level)
    _check('upgrade_cost' in row and level + 1 in tw.rows['guild_level'])
    _check(store.assets(db, gid)[0] >= row['fortune_must'], NO_FUNDS)
    _check(data.get('active', 0) >= row['huoyuedu_must'], 109109)
    if row.get('menke_must'):
        minimum, count = row['menke_must']
        _check(sum(g['level'] >= minimum and g['visible']
                   for g in _guests(tw, level, data).values()) >= count, 109096)
    _funds(db, gid, row['upgrade_cost'])
    db.execute('UPDATE guilds SET level=level+1 WHERE gid=?', (gid,))
    maximum = tw.get('guild_level', level + 1)['fenhong_percent_max']
    if 'bonus_rate' in data:
        data['bonus_rate'] = min(data['bonus_rate'], round(maximum * 100))


def _requirements(tw, value, now, last):
    # guild_apply_limit:475, guild_service:1141-1170
    config = tw.get('guild_base', 1)
    _check(not last or now >= last + config['inter_cond_cd'] * 60, 109692)
    _check(type(value) is dict and set(value) == {
        'level_range', 'required_school', 'required_identity', 'required_xiuwei'})
    levels = value['level_range']
    _check(type(levels) is list and len(levels) == 2 and all(map(positive, levels))
           and levels[0] <= levels[1] <= 160)
    for key, table in (('required_school', 'school_show'), ('required_identity', 'identity_choose')):
        values = value[key]
        _check(type(values) is list and values and all(type(v) is int and v in tw.rows[table]
                                                       for v in values)
               and len(set(values)) == len(values))
    score = value['required_xiuwei']
    _check(type(score) is int and 0 <= score <= config['set_xiuwei_max'])
    return dict(value, last_update_ts=now)


def _change_cost(tw, db, record, data, target, now):
    """common/misc:2696,2723; avatar/guild:2835,2848."""
    config = tw.get('force_const_config', 1)
    counts = guild.counts_for(db, tw, record['hostnum'])
    _check(positive(target) and target in counts, guild.FORCE_NOT_IN_TABLE)
    _check(target != record['gid_force'], 109324)
    _check(not guild.force_full(target, counts, config), guild.FORCE_NUM_LIMIT)
    ranks = guild.force_rank(target, counts)
    changes = [t for t in data.get('changes', ())
               if (day_play.game_day(tw, now) - day_play.game_day(tw, t)).days < 7]
    _check(not changes or now >= changes[-1] + config['change_force_cd'] * 3600, 116029)
    rates = config['change_force_']
    multiplier = rates[min(len(rates), len(changes)) - 1] if rates and changes else 1

    def price(key, base):
        matches = [rate for rank, rate in config[key] if rank in ranks]
        return int(int(base * (matches[0] if len(matches) == 1 else 1)) * multiplier)

    token, cost = config['force_change_player_cost']
    return (token, price('force_change_player_coefficient', cost),
            price('force_change_coefficient', config['force_change_cost']), changes)


def _battle_period(tw, now):
    # misc.get_shilizhan_backup_part:3050 uses the Taipei battle week.
    config = tw.get('force_const_config', 1)
    day, h, m, s = config['battle_start_time']
    local = datetime.fromtimestamp(now, day_play.TZ)
    elapsed = (local - local.replace(hour=h, minute=m, second=s, microsecond=0)).total_seconds()
    length = config['battle_last_time'] * 60
    if day == local.isoweekday() and 0 <= elapsed < length:
        return int(elapsed / length * config['battle_period']) + 1


def _settings(db, tw, record, data, title, op, args, now):
    gid, level = record['gid'], record['level']
    if op == 'change_guild_intro':
        _permitted(tw, title, 'change_intro')
        value = _text(args[0], guild.INVALID_INTRO)
        _check(len(value) <= tw.get('guild_base', 1)['zongzhi_length'], guild.INVALID_INTRO)
        db.execute('UPDATE guilds SET intro=? WHERE gid=?', (value, gid))
    elif op == 'change_guild_name':
        _permitted(tw, title, 'change_name', 116210)
        value = _text(args[0], guild.INVALID_NAME)
        _check(guild.valid_name(value), guild.INVALID_NAME)
        _check(not store.name_taken(db, record['hostnum'], value), guild.NAME_TAKEN)
        _check(not data.get('renamed') or now - data['renamed'] >=
               tw.get('guild_base', 1)['change_name_cd'] * 86400, 116211)
        db.execute('UPDATE guilds SET name=? WHERE gid=?', (value, gid))
        data['renamed'] = now
    elif op == 'change_medal_text':
        _permitted(tw, title, 'change_logo')
        text, bg = map(_text, args[:2])
        _check(len(text) == 1 and any(r['path'] == bg and r.get('unlock_measure') == 1 and
                   r.get('unlock_guild_level', level + 1) <= level
                   for r in tw.rows['guild_badge_property'].values()))
        _check(not _flag(args[2]))  # no free change credit on a newly created guild
        data.update(gid_medal_text=text, gid_medal_bg=bg)
    elif op == 'change_bonus_rate':
        _permitted(tw, title, 'fenhong_modify', 162006)
        maximum = int(100 * tw.get('guild_level', level)['fenhong_percent_max'])
        _check(type(args[0]) is int and 0 <= args[0] <= maximum, 162008)
        data['bonus_rate'] = args[0]
    elif op == 'change_boss_time':
        # guild_boss_change_time:151; avatar/guild:5259-5272
        _permitted(tw, title, 'boss_time_change')
        h, m = args
        _check(type(h) is int and h in range(24) and type(m) is int and m in (0, 30))
        boss = data.setdefault('guild_boss', {})
        previous = tw.get('guild_boss_config', 1)['begin_time']
        if day_play.game_day(tw, boss.get('change_ts', 0)) != day_play.game_day(tw, now):
            boss.update(last_refresh_hour=boss.get('refresh_hour', previous[0]),
                        last_refresh_min=boss.get('refresh_min', previous[1]))
        boss.update(refresh_hour=h, refresh_min=m, change_ts=now)
    elif op == 'set_adjust_start_time':
        # festival_guild_riddles/edit:38-52; avatar/guild:5278-5288.
        _permitted(tw, title, 'adjust_activity_time')
        hour, key = args
        _check(guild.text(key) == 'guild_riddles' and type(hour) is int and hour in range(24))
        day = day_play.game_day(tw, now).toordinal()
        adjusted = data.setdefault('guild_adjusted_activity_time', {})
        _check(day > data.get('adjusted_day', 0))
        adjusted.update(today=adjusted.get('next_day', {}), next_day={'guild_riddles': hour},
                        modify_times={'guild_riddles': 1})
        data['adjusted_day'] = day
    elif op == 'set_auto_combine_flag':
        _permitted(tw, title, 'hebang')
        data['auto_combine_flag'] = _flag(args[0])
    elif op == 'set_applicant_auto_accept':
        _permitted(tw, title, 'auto_request')
        data['auto_accept_flag'] = _flag(args[0])
    elif op == 'set_joining_requirements':
        _permitted(tw, title, 'accept_con_right')
        previous = data.get('joining_requirements', {}).get('last_update_ts')
        data['joining_requirements'] = _requirements(tw, args[0], now, previous)
    elif op == 'upgrade':
        _permitted(tw, title, 'upgrade')
        _upgrade(db, tw, record, data)
    else:
        raise guild.GuildError(guild.PARA)


def _qualifies(db, gid, pid, tw):
    info = _load(db, gid).get('joining_requirements', {})
    profile = store.profile(db, pid)
    if not profile or not info:
        return bool(profile)
    low, high = info['level_range']
    if not low <= profile['level'] <= high or profile['school'] not in info['required_school']:
        return False
    # A missing saved trade or rating must not bypass a restrictive application.
    if not info['required_xiuwei'] and set(info['required_identity']) == set(tw.rows['identity_choose']):
        return True
    row = db.execute('SELECT document FROM sync_state WHERE entity=?', (pid,)).fetchone()
    if not row:
        return False
    saved = _unpack(json.loads(row[0]))
    return (saved.get('attr', {}).get('XIUWEI', 0) >= info['required_xiuwei']
            and (set(info['required_identity']) == set(tw.rows['identity_choose']) or
                 saved.get('identity', {}).get('new_identity') in info['required_identity']))


def _applicants(db, tw, codec, pid, op, value, now):
    gid, _ = guild_members._officer(db, tw, pid, 'deal_request')
    _check(type(value) is list and 0 < len(value) <= guild.MAX_REQUESTS)
    result = {}
    others = []
    for wire in value:
        _check(type(wire) is bytes and wire not in result)
        target = codec.parse(wire)
        _check(store.applied(db, gid, target), guild.REQUEST_HANDLED)
        if op == 'reply_request_all_yes':
            _check(_qualifies(db, gid, target, tw), guild.JOINER_LEVEL_LOW)
            guild_members._admit(db, tw, gid, target, now)
        else:
            store.remove_application(db, gid, target)
        result[wire] = guild.OK
        others.append(target)
    return dict(e_c_dict=result), others


def _random_join(db, tw, pid, now):
    _check(not store.membership(db, pid), guild.ALREADY_IN_GUILD)
    person = store.profile(db, pid)
    _check(person and person['level'] >= guild_members._join_level(tw), guild.JOINER_LEVEL_LOW)
    options = [r for r in store.guilds(db, person['hostnum'])
               if _load(db, r['gid']).get('auto_accept_flag')
               and _qualifies(db, r['gid'], pid, tw)
               and not guild.full_code(db, tw, r, guild_members._title_for(tw, person['level']))]
    _check(options, guild.NO_SUCH_GUILD)
    gid = day_play.RANDOM.choice(options)['gid']
    guild_members._admit(db, tw, gid, pid, now)
    return {}, store.member_ids(db, gid)


def _change_title(db, tw, codec, pid, op, args):
    gid, own, _ = guild_members._member(db, pid)
    _check(type(args[0]) is bytes)
    target = codec.parse(args[0])
    _check(target != pid, guild.TITLE_SELF)
    member = store.membership(db, target)
    _check(member and member[0] == gid, guild.MEM_NOT_IN_GUILD)
    title = member[1]
    _check(guild.priority(tw, title) > guild.priority(tw, own), guild.PERMISSION_DENIED)
    if op == 'demise':
        _check(own == guild.LEADER and store.guild(db, gid)['leader'] == pid, guild.NOT_LEADER)
        _check(title != guild.APPRET, guild.TITLE_APPRET)
        store.set_title(db, pid, guild.FORMAL)
        store.set_title(db, target, guild.LEADER)
        db.execute('UPDATE guilds SET leader=? WHERE gid=?', (target, gid))
    else:
        if op == 'demotion_title':
            _permitted(tw, own, 'assign_title')
            _check(title not in (guild.APPRET, guild.FORMAL), guild.TITLE_SAME)
        else:
            _permitted(tw, own, 'change_mem_type')
            _check(title == guild.APPRET, 110043)
            profile = store.profile(db, target)
            _check(positive(args[1]) and profile and profile['level'] == args[1] and
                   guild_members._title_for(tw, args[1]) == guild.FORMAL, 110044)
            _check(not guild.full_code(db, tw, store.guild(db, gid), guild.FORMAL),
                   guild.FORMAL_FULL)
        store.set_title(db, target, guild.FORMAL)
    return {}, store.member_ids(db, gid)


def _update(db, tw, codec, pid, op, args, now):
    """Guild-only operations. The calling store.atomic rolls a batch back as a unit."""
    if op == 'random_join_all':
        return _random_join(db, tw, pid, now)
    if op in ('reply_request_all_yes', 'reply_request_all_no'):
        return _applicants(db, tw, codec, pid, op, args[0], now)
    if op in ('demise', 'be_full_mem', 'demotion_title'):
        return _change_title(db, tw, codec, pid, op, args)
    gid, title, _ = guild_members._member(db, pid)
    record, data = store.guild(db, gid), _load(db, gid)
    settle_bonus(db, tw, gid, tw.get('guild_level', record['level']), data, now)
    if op in ('hire_guest', 'fire_guest', 'upgrade_guest', 'degrade_guest'):
        follower(db, tw, record, data, op, args[0], title, now)
    else:
        _settings(db, tw, record, data, title, op, args, now)
    _save(db, gid, data)
    return {}, []


def battle_shop(tw):
    """guild_battle_service:319 and guild_battle_shop:351.

    These are side-resource quotes, not player inventory. Button 3 is an
    instruction to build at a point and does not mint an item stack.
    """
    return {no: dict(button_type=r['button_type'], level=list(r['level']),
                     cost=[list(cost) for cost in r['cost']])
            for no, r in tw.rows['guild_battle2_shop'].items()}


def battle_objects(tw, scene, elapsed, side, cook_level=0, *, floor=None):
    """Read a local battle clock, never scores provided by a client.

    guild_battle2_dungeon has distinct formal/practice scenes. Do not mix
    trial bosses into 金陵破阵. No chance roll is implied by a spawn candidate.
    """
    dungeon = tw.get('guild_battle2_dungeon', 1)
    if scene in (dungeon['formal_scene'], dungeon['practice_scene']):
        result = dict(boss=dungeon['boss_id'], refresh=dungeon['boss_refresh'],
                      practice=scene == dungeon['practice_scene'])
        if floor is not None:
            # guild_battle_dungeon:469 is a display percentage, never a loot roll.
            result['ride_percent'] = _row(tw, 'guild_battle2_ride_rate', floor)['p_zuoqi'] / 10
        return result
    _check(scene == gaps.BATTLE2_SCENE and side in ('l', 'r') and elapsed >= 0, wars.FORCE_TIME)

    def reached(parts):
        h, m, s = parts
        return h * 3600 + m * 60 + s <= elapsed

    bosses = {no: row for no, row in tw.rows['guild_battle2_boss'].items()
              if reached(row['boss_time']) and elapsed < sum(
                  n * unit for n, unit in zip(row['boss_time'], (3600, 60, 1))) + row['boss_life']}
    points = {no: row for no, row in tw.rows['guild_battle2_stronghold_position'].items()
              if reached(row['release_time'])}
    unlocked = tw.rows['guild_battle2_cook_guest_skill'].get(cook_level, {}).get('skill', ())
    cooks = {r['npc_no']: (r['npc_position_' + side], r['npc_direction_' + side])
             for k, r in tw.rows['guild_battle2_cook_npc'].items() if k in unlocked}
    return dict(bosses=bosses, points=points, cooks=cooks, offers=battle_shop(tw),
                interactions=tw.rows['guild_battle2_interact'])


def battle_vault(tw, score, win, joined, hidden):
    """avatar/guild:4502–4548,4573. Only the server-proven guild results."""
    if joined <= 0:
        return {}, None
    rewards = Counter()
    tier = sum(row['score'] <= score for row in tw.rows['guild_battle2_treasure'].values())
    if tier:
        amounts = tw.get('guild_battle2_treasure', tier)
        table = tw.get('guild_battle2_rewards', 1)
        for key in table['winner_treasure' if win else 'loser_treasure']:
            rewards[table[f'treasure_{key}']] += amounts[f'treasure_{key}_num']
    secret = tw.rows['guild_battle2_secret_treasure']
    extras = secret[min(joined, max(secret))]
    capped = min(hidden, tw.get('guild_battle2_base', 1)['baozang_upper_limit'])
    rewards.update(dict(extras.get(f'treasure_{capped}', ())))
    return dict(+rewards), extras.get(f'treasure_{capped}_mail')


def weekly_reward(tw, winner, gid):
    """guild_week_report_pozhen:147: only single-battle win/loss rows.

    The third row requires a season rank. A tie does not prove a loss.
    """
    _check(winner)
    row = tw.get('guild_week_report_reward', 1)['text'][0 if winner == gid else 1]
    return row[2]


def _pending(db, tw, pid):
    amounts = list(db.execute('SELECT gid,period,amount FROM b2_guild_payouts '
                              'WHERE pid=? AND claimed=0 ORDER BY period', (pid,)))
    prizes = [(war, weekly_reward(tw, winner, gid)) for war, winner, gid in db.execute(
        """SELECT c.id,c.winner,m.gid FROM guild_conflicts c JOIN guild_conflict_members m
           ON m.war=c.id LEFT JOIN b2_battle_reward b ON b.war=c.id AND b.pid=m.pid
           WHERE c.kind='force' AND c.scene=? AND c.closed=1 AND c.winner IN (c.host,c.guest)
           AND m.gid IN (c.host,c.guest) AND m.pid=? AND b.pid IS NULL ORDER BY c.id""",
        (gaps.BATTLE2_SCENE, pid))]
    return [tuple(r) for r in amounts], prizes


def _roll(state, tw, reward):
    items, tokens = guild_rewards.roll(tw, reward, state['base']['level'])
    for number, count in items.items():
        no, bind = day_play.split_bound(number, tw)
        item_routing.grant_stacks(state, tw, [(no, count)], bind=bind)
    for token, amount in tokens.items():
        _check(token in MONEY)
        if token == 2000:
            base = state['base']
            money_exchange.set_balance(base, token, money_exchange.balance(base, token) + amount)
            continue
        key = MONEY[token]
        state['base'][key] = state['base'].get(key, 0) + amount


async def recover_locked(world, player):
    """SERVER_DRAFT_POLICY: deliver held funds and personal match boxes on login.

    No guild lock is needed while holding player.lock. Recheck the exact
    payout keys and settled local roster in the avatar's SQLite transaction.
    """
    pid, db, tw = player.session.char.id, world.app.db, world.tw
    amounts, prizes = await db.chat(_pending, tw, pid)
    if not amounts and not prizes:
        return

    def apply(state):
        state['base']['gold'] += sum(amount for _, _, amount in amounts)
        for _, reward in prizes:
            _roll(state, tw, reward)
        return b'b2-guild-reward'

    def commit(conn, owner, saved):
        _check(owner == pid and _pending(conn, tw, pid) == (amounts, prizes), guild.NEED_REFRESH)
        conn.executemany('UPDATE b2_guild_payouts SET claimed=1 WHERE gid=? AND period=? AND pid=?',
                         [(gid, stamp, pid) for gid, stamp, _ in amounts])
        conn.executemany('INSERT INTO b2_battle_reward VALUES(?,?,?)',
                         [(war, pid, reward) for war, reward in prizes])

    try:
        receipt = await world.change_locked(player, uuid4().hex, apply, extra_commit=commit)
        await db.delivered(receipt)
    except (guild.GuildError, FieldError, TableError, day_play.Unsupported):
        guild.gap(player.session, 'guild_week_report', 'pending_reward')


def force_tasks(tw, force_id, completed=None):
    """forces_base:34,63,121 reads progress by force_richang_task.id.

    SERVER_DRAFT_POLICY: offer only this force's indexed tasks. A personal
    completion contributes one unit. No claim on inter-server event rewards.
    """
    return {no: (completed or {}).get(row['task'], 0)
            for no, row in tw.rows['force_richang_task'].items()
            if force_id in row['forces']}


def is_force_cycle(tw, tid):
    return any(str(row['task']) == tid for row in tw.rows['force_richang_task'].values())


def _cycle(tw, index):
    """All 24 force cycles use one sequence containing a single task."""
    row = tw.get('loop_task', index)
    (((sequence,),),) = row['index']
    source = tw.get('loop_task_sequence', sequence)
    _check(source['sequence_no'] == row['task_sequence_no'])
    task, = source['random_task_base']
    return tw.get('tasks', task), sequence


def begin_cycle(state, tw, force_id, event, now):
    from . import chapter, task_materials
    row = _row(tw, 'force_richang_task', event, 116039)
    _check(positive(force_id) and force_id in row['forces'], 116039)
    level = state['base']['level']
    _check(tw.get('gameplay_opening_rule', 34)['level'] <= level <= 129, 112006)
    _check(state['forces']['force_task_num'] < tw.get('force_const_config', 1)
           ['everyday_task_player_limit'], 116042)
    cycle = row['task']
    task, sequence = _cycle(tw, cycle)
    _check(task['task_type'] == 3 and level >= task['open_level'], 116039)
    tid, day = str(cycle), day_play.game_day(tw, now).toordinal()
    cycles = state['cycled_tasks_data']
    _check(not any(c.get('ring_task_no') and is_force_cycle(tw, key)
                   for key, c in cycles.items()), 116040)
    current = cycles.get(tid, {})
    count = current.get('total_cnt', 0) if current.get('game_day') == day else 0
    _check(count < min(row['exp'], tw.get('loop_task', cycle)['cycle_max_num']), 116041)
    cycles[tid] = dict(ID=tid, No=cycle, round=count + 1, total_cnt=count, game_day=day,
                       last_play_timestamp=now, random_result=sequence,
                       random_list=[sequence], ring_task_no=task['no'])
    chapter.start_cycle(state, tid, task['no'])
    if 'normal_stuffs_by_level' in task:
        # No normal_stuffs_prop weights in these rows. SERVER_DRAFT_POLICY:
        # use the same first-package convention as task_materials._list.
        slot, = [i for i, (lo, hi) in enumerate(task['normal_stuffs_by_level']) if lo <= level <= hi]
        needed = dict(zip(task['normal_stuffs_no'][slot][0],
                          task['normal_stuffs_num'][slot][0], strict=True))
        item = state['tasks_data'][tid]
        item.update(task_materials._held(state, tw, {'normal_stuffs_num': needed}))


def finish_cycle(state, tw, tid, body, now):
    from . import chapter, guild_tasks
    entry = state['cycled_tasks_data'][tid]
    item = state['tasks_data'][tid]
    task, sequence = _cycle(tw, int(tid))
    _check(item['No'] == entry['ring_task_no'] == task['no'] and entry['random_result'] == sequence)
    _check(entry['game_day'] == day_play.game_day(tw, now).toordinal())
    _check(guild_tasks.ring_ready(tw, item, task, body))
    scores = state['forces']['forces_score']
    config = tw.get('force_const_config', 1)
    _check(state['forces']['force_task_num'] < config['everyday_task_player_limit'], 116042)
    reward = tw.get('rewards', task['reward_table_no'])
    deltas = {}
    for force, amount in reward['forces_value']:
        initial = tw.get('forces_player_init', force)['new_value']
        scores[force] = scores.get(force, initial) + amount
        deltas[force] = amount
    state['forces']['force_task_num'] += 1
    entry.update(ring_task_no=0, total_cnt=entry['total_cnt'] + 1)
    chapter._remove_cycle(state, tid)
    return deltas


async def cycle_action(world, player, name, tid, item, stuffs):
    """chapter._cycle_request already holds the player lock. No guild-lock inversion."""
    from . import chapter, guild_tasks
    tw, session, number = world.tw, player.session, item['No']
    if name == guild_tasks.HAND_CALL:
        return await guild_tasks.objective(world, player, name, tid, item, stuffs)
    if name not in ('finish_task', 'abandon_task'):
        return 'wrong_force_objective'
    changes = {}

    def apply(state):
        if name == 'abandon_task':
            _check(tw.get('loop_task', int(tid)).get('give_up'))
            state['cycled_tasks_data'][tid]['ring_task_no'] = 0
            chapter._remove_cycle(state, tid)
        else:
            changes.update(finish_cycle(state, tw, tid, player.actor.body, int(time.time())))
        return b'b2-force-cycle'

    try:
        receipt = await world.change_locked(player, uuid4().hex, apply)
    except guild.GuildError:
        return await chapter._failure(session, name, tid, number, chapter.STATE_ERROR)
    async with movement_delivery(session):
        await world.flush_owner(player)
        if name == 'abandon_task':
            await session.reply('abandon_task_back', True, 0, {'task_no': number}, False)
        else:
            await session.reply('finish_task_back', True, 0, {'task_no': number}, tid)
            for force_id, amount in changes.items():
                await session.reply('rpc_force_score_changed', force_id, amount)
            await session.reply('cycled_task_round_finish', tid, number)
    await world.app.db.delivered(receipt)


def relations(tw, force_id):
    """Lower-triangle forces_relation, consumed by forces_relation:251."""
    _row(tw, 'forces_relation', force_id, guild.FORCE_NOT_IN_TABLE)
    return {other: tw.get('forces_relation', max(force_id, other))[f'value_{min(force_id, other)}']
            for other in tw.rows['forces_relation'] if other != force_id}


def _public_members(db, tw, codec, host, pids):
    # forces_guest:228. Profiles must be local. Never read a target's checkpoint.
    _check(type(pids) is list and len(pids) <= sum(row['guests_num']
           for row in tw.rows['forces_friend'].values()))
    profiles = {}
    for wire in pids:
        _check(type(wire) is bytes)
        target = codec.parse(wire)
        row = db.execute('SELECT nickname,level,school,body_type FROM avatars '
                         'WHERE id=? AND server_id=? AND remove_ts=0', (target, host)).fetchone()
        if row:
            profiles[codec.wire(target)] = dict(zip(('nickname', 'level', 'school', 'body_type'), row))
    return {'data': profiles}


def _window(tw, now):
    # avatar/guild:1199. Weekend queries return next Monday.
    row = tw.get('citan_base_data', 1)
    today = datetime.fromtimestamp(now, day_play.TZ)
    if today.weekday() >= 5:
        today += timedelta(days=7 - today.weekday())

    def at(value):
        hour, minute = divmod(value, 100)
        return int(today.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp())

    return dict(start_time=at(row['start_time']), finish_time=at(row['finish_time']))


def _force_event(tw, name, args, now):
    """forces_service:711,909; forces_battle_manager:54-72,264,289.

    A shared battle result, ballot, or flag is never synthesized locally.
    """
    if name == 'get_shilizhan_panacea_task_info':
        return {k: {'num': 0} for k in tw.rows['force_panacea_task']}
    if name in ('shilizhan_get_all_battle_info', 'shilizhan_get_backup_task_info'):
        return {}
    if name == 'shilizhan_pick_panacea_task':
        medicine = _row(tw, 'force_panacea_task', args[0])
        _check('task' in medicine, 116025)
        _cycle(tw, medicine['task'])
    if name == 'shilizhan_pick_backup_task':
        part = _battle_period(tw, now)
        _check(part, NOT_STARTED)
        _cycle(tw, tw.get('force_backup_task', part)['task'])
    if name in ('shilizhan_apply_enter', 'shilizhan_vote'):
        _check(positive(args[0]) and positive(args[1]))
    if name in ('shilizhan_pull_person_one_rank', 'shilizhan_pull_guild_one_rank'):
        _row(tw, 'forces_info', args[0])
        _check(type(args[1]) is int and args[1] >= 0)
    raise guild.GuildError(NO_REGION if _battle_period(tw, now) else NOT_STARTED)


def _event_endings(db, tw, host):
    """ForcesTaskTip:196 stores one branch per event per avatar.

    forces_mainpage:140–180 and forces_task_tip:60–93 expect server totals,
    indexed by event and one-based branch. Read committed choices for this
    host, including offline participants. Never transmit personal maps.
    """
    rows = db.execute("""
        SELECT json_extract(field.value, '$[1]')
        FROM avatars a JOIN sync_state s ON s.entity=a.id
        JOIN json_each(s.document, '$.map') field
        WHERE a.server_id=? AND a.remove_ts=0 AND json_extract(field.value, '$[0]')='forces'
        """, (host,))
    totals = {}
    events = tw.rows['forces_all_events']
    for (encoded,) in rows:
        choices = _unpack(json.loads(encoded)).get('forces_event_diff_end', {})
        for event, branch in choices.items():
            if positive(branch) and branch <= events.get(event, {}).get('branch_num', 0):
                totals.setdefault(event, Counter())[branch] += 1
    return {event: dict(counts) for event, counts in totals.items()}


def _reply(name, code, data):
    # imp_forces:14-120, imp_guild:396/767, guild_battle_service:86,
    # guild_battle_shop:606/643, imp_guild_practice:62.
    if name in EVENTS:
        return 'shilizhan_rpc_event', code, dict(event=EVENTS[name], data=data)
    if name == 'rpc_guild_get_force_battle2_player_list':
        return ('rpc_guild_battle_do_event',
                dict(event='guild_battle_get_player_list', errcode=code,
                     data={'players': data.get('players', [])}))
    if name == 'force_set_manifesto':
        return 'rpc_force_set_manifesto_back', code, data.get('force_manifesto', '')
    if name == 'request_fetch_force_task':
        return 'rpc_request_fetch_force_task_back', not code, code
    if name == 'rpc_force_faction_set_faction':
        return name + '_back', not code, code
    if name == 'guild_send_email':
        return 'rpc_guild_send_email_back', {'errcode': code}
    if name == 'forces_get_forces_all_score':
        return 'rpc_get_forces_all_score', data
    if name in ('get_all_cur_event', 'get_force_member_info', 'get_forces_event_diff_end'):
        return name, data
    if name == 'rpc_guild_get_force_battle_history_seasons':
        return name + '_back', data
    if name.startswith('rpc_guild_sit_') and not name.endswith('cancel'):
        return name + '_back', code
    if name.startswith(PREFIX) and name not in (
            'rpc_guild_modify_receive_gather_info', 'rpc_guild_declare_gather_member',
            'rpc_guild_sit_cancel', 'rpc_guild_sit_help_dunwu_cancel'):
        return name + '_back', code, name + '_back', data
    if code:
        return 'rpc_notice_pop', code, []


def _validate_member(db, pid, expected):
    member = guild_members._member(db, pid)
    _check(member == expected, guild.NEED_REFRESH)
    return member


def _change_quote(db, tw, member, target, now):
    _permitted(tw, member[1], 'change_force')
    _check(not _battle_period(tw, now), 116032)
    return _change_cost(tw, db, store.guild(db, member[0]), _load(db, member[0]), target, now)


def _personal(state, tw, op, args, member, now, quote):
    """Run on the full, detached checkpoint. On exception neither side commits."""
    refresh(state, tw, now)
    if op == 'buy_stuff':
        buy(state, tw, *args)
    elif op == 'daily_donate':
        return donate(state, tw, args[0])
    elif op == 'hand_force_exp_stuff':
        return feed(state, tw, args[0])
    elif op == 'guild_send_email':
        mail_debit(state, tw, member[1], *args)
    elif op == 'change_guild_name':
        _permitted(tw, member[1], 'change_name', 116210)
        no = tw.get('guild_base', 1)['change_name_item']
        _check(item_routing.consume_material(state, tw, no, 1), 116213)
    elif op == 'change_medal_text':
        _permitted(tw, member[1], 'change_logo')
        # guild_badge_design_popup:234, NEED_MONEY_TYPE = TYPE_DIAMOND
        _spend(state, 0, tw.get('guild_base', 1)['logo_change'])
    elif op == 'change_force':
        _check(positive(args[1]) and args[1] == quote[1], 116028)
        _spend(state, *quote[:2])
    elif op == 'sit_use_dunwu_stuff':
        config = tw.get('guild_sit_config', guild_sit.SIT_INDEX)
        used = state['guild']['guild_sit_stuff_use']
        _check(used < config['day_use_times'], 162441)
        _check(item_routing.consume_material(state, tw, config['wakeup_stuff'], 1), 162432)
        _roll(state, tw, config['wakeup_reward'])
        state['guild']['guild_sit_stuff_use'] += 1
    elif op == 'modify_receive_gather_info':
        state['guild']['guild_receive_gather_info'] = int(_flag(args[0]))
    elif op == 'rpc_enable_guild_invite':
        state['guild']['enable_invite'] = _flag(args[0])
    elif op == 'request_fetch_force_task':
        begin_cycle(state, tw, *args, now)
    elif op == 'rpc_set_force_event_read':
        no, = args
        _row(tw, 'forces_all_events', no)
        _check(no in state['forces']['forces_event_diff_end'], 116039)
        state[fields.LOCAL]['read'][no] = now
    else:
        raise guild.GuildError(guild.PARA)


def _commit(db, tw, pid, member, op, args, now, effect, quote):
    """Re-read guild, title and membership timestamp inside the character transaction."""
    gid, title, _ = _validate_member(db, pid, member)
    record, data = store.guild(db, gid), _load(db, gid)
    level = tw.get('guild_level', record['level'])
    settle_bonus(db, tw, gid, level, data, now)
    if op == 'buy_stuff':
        reserve(tw, data, now, *args)
    elif op == 'daily_donate':
        record_donation(db, tw, gid, pid, level, data, now, effect)
    elif op == 'hand_force_exp_stuff':
        data['force_exp'] = data.get('force_exp', 0) + effect
    elif op == 'guild_send_email':
        deliver(db, tw, gid, pid, data, now, *args)
    elif op == 'change_force':
        _check(quote == _change_quote(db, tw, member, args[0], now), 116028)
        _funds(db, gid, quote[2])
        data['changes'] = [*quote[3], now]
        db.execute('UPDATE guilds SET gid_force=? WHERE gid=?', (args[0], gid))
    elif op in ('change_guild_name', 'change_medal_text'):
        _settings(db, tw, record, data, title, op, args, now)
    _save(db, gid, data)


_GUILD_PERSONAL = {'buy_stuff', 'daily_donate', 'hand_force_exp_stuff', 'guild_send_email',
                   'change_guild_name', 'change_medal_text', 'change_force',
                   'sit_use_dunwu_stuff', 'modify_receive_gather_info'}
_PERSONAL = _GUILD_PERSONAL | {'request_fetch_force_task', 'rpc_enable_guild_invite',
                               'rpc_set_force_event_read'}
_UPDATES = {'hire_guest', 'fire_guest', 'upgrade_guest', 'degrade_guest', 'change_guild_intro',
            'change_bonus_rate', 'change_boss_time', 'set_auto_combine_flag', 'set_adjust_start_time',
            'set_applicant_auto_accept', 'set_joining_requirements', 'upgrade', 'demise',
            'be_full_mem', 'demotion_title', 'reply_request_all_yes', 'reply_request_all_no',
            'random_join_all'}


async def _change(world, player, op, args, now):
    pid, db, tw = player.session.char.id, world.app.db, world.tw
    member = quote = None
    if op in _GUILD_PERSONAL:
        member = await db.chat(guild_members._member, pid)
    if op == 'change_force':
        quote = await db.chat(_change_quote, tw, member, args[0], now)
    elif op == 'guild_send_email':
        args = tuple(_text(v, 116379) for v in args)
    elif op == 'sit_use_dunwu_stuff':
        seat = guild_sit.sit_of(player)
        config = tw.get('guild_sit_config', guild_sit.SIT_INDEX)
        _check(guild_sit.window(tw, now) and player.actor.body.spaceno == config['map_id']
               and len(seat) == 2 and seat[1] and not guild_sit.dead(player), 162432)
    result = None

    def apply(state):
        nonlocal result
        result = _personal(state, tw, op, args, member, now, quote)
        return b'b2-guild'

    def commit(conn, owner, saved):
        _check(pid == owner)
        _commit(conn, tw, pid, member, op, args, now, result, quote)

    receipt = await world.change_locked(player, uuid4().hex, apply,
                                        extra_commit=commit if member else None)
    await db.delivered(receipt)
    return {}, []


async def _battle(world, player, op, now):
    """GuildBattleInfo._check_self_out:532,549. Only a bound participant
    outside BOTH preparation areas can be returned to their own spawn.
    """
    pid, db, tw = player.session.char.id, world.app.db, world.tw
    hub = wars._hub(world)
    member, war, ids = await db.chat(gaps._force_current, pid, now, hub.participants.get(pid))
    scene = war['scene']
    _check(player.actor.body.spaceno == scene and player.space_id == war['map_id']
           == hub.maps.get(war['id']), wars.FORCE_TIME)
    if op == 'get_force_battle2_player_list':
        _check(scene == gaps.BATTLE2_SCENE, wars.FORCE_TIME)
        side = await db.chat(gaps._force_data, war, member[0])
        _check(side['commander'] == pid, gaps.NO_COMMAND)
        return {'players': sorted(gaps._force_roster(world, member, war, ids))}
    table = 'guild_battle2_base' if scene == gaps.BATTLE2_SCENE else 'guild_force_battle_base'
    row = tw.get(table, 1)
    _check(scene in (gaps.BATTLE2_SCENE, wars.FORCE_SPACE) and player.travel
           and not player.combat.dead and not player.combat.in_battle and
           now < war['ends'] - row['last_time'] * 60, wars.FORCE_TIME)
    x, _, z = player.actor.body.position
    if all(abs(x - row[key][0]) + abs(z - row[key][2]) >= 50 for key in ('default_1', 'default_2')):
        spawn = 'default_1' if member[0] == war['host'] else 'default_2'
        await world.visits.story_transfer(player, scene, row[spawn], row[spawn + '_face'],
                                          'force_battle', space_id=world.app.codec.wire(war['map_id']))
    return {}


async def _inspect(world, player, name, op, args, now):
    tw, db, pid = world.tw, world.app.db, player.session.char.id
    if name == 'forces_get_forces_all_score':
        return relations(tw, args[0])
    if name == 'get_force_member_info':
        return await db.chat(_public_members, tw, world.app.codec, world.app.config.server_id, args[0])
    if name == 'get_forces_event_diff_end':
        # forces_service:507–512 -> imp_forces:38, same-name Dict reply.
        return await db.chat(_event_endings, tw, world.app.config.server_id)
    if name == 'get_all_cur_event':
        # forces_service:503 caches live event instances. Static templates are not live instances.
        return {}
    if name in EVENTS:
        return _force_event(tw, name, args, now)
    if name == 'rpc_force_faction_set_faction':
        # npc_forces_pvp_consts:11, NPC function 978. Reject unscheduled
        # instances before examining the untrusted position or faction choice.
        local = datetime.fromtimestamp(now, day_play.TZ)
        eligible = [r for r in tw.rows['force_faction_config'].values()
                    if local.isoweekday() in r['open_date'] and
                    r['map_id'] == player.actor.body.spaceno]
        _check(eligible, NOT_STARTED)
        raise guild.GuildError(NO_REGION)
    if name in ('shilizhan_leave', 'shilizhan_force_mode'):
        raise guild.GuildError(NOT_STARTED)
    if name == 'force_set_manifesto':
        declaration = _text(args[0], 116294)
        _check(len(declaration) <= tw.get('force_const_config', 1)['declaration_length_limit'],
               116293)
        # text_msg[116292] reserves this for the actual force leader, not any guild leader.
        raise guild.GuildError(116292)
    if op in ('navigate_guild_force_battle_to_pos', 'get_force_battle2_player_list'):
        return await _battle(world, player, op, now)
    if op == 'get_force_battle_history_seasons':
        # guild_battle_score_new:205 skips absent host numbers, max([]) is invalid.
        return {}
    if op == 'get_force_battle_season_history':
        _check(type(args[0]) is int and args[0] == world.app.config.server_id, wars.CROSS)
        _check(type(args[1]) is int)
        return {'season_info': {}}
    gid, title, joined = await db.chat(guild_members._member, pid)
    if op == 'get_citan_time':
        return _window(tw, now)
    if op == 'vote_change_force':
        # A change request outside the battle never creates an officer vote.
        raise guild.GuildError(116030)
    if op in ('choose_force_task', 'commit_force'):
        _permitted(tw, title, 'choose_right')
        if op == 'choose_force_task':
            _check(positive(args[0]) and positive(args[1]) and type(args[2]) is int)
            _check(any(r['region_tag'] == args[1] for r in tw.rows['init_force_region'].values()),
                   NO_REGION)
        # init_force_region indexes region tags, not live space occupation.
        raise guild.GuildError(116018)
    if op == 'declare_gather_member':
        _permitted(tw, title, 'summon_position', wars.NO_AUTH)
        _check(await db.chat(wars.current_wars, gid, now), 233265)
        raise guild.GuildError(233196)
    if op == 'rpc_declare_war_reply_gather':
        raise guild.GuildError(233355)
    if op == 'hand_xingshang_stuff':
        _check(now - joined >= 86400, 109488)
        # 323010 has a variable face value. Never read that value from the request.
        row = tw.get('guild_xingshang_stuff', 1)
        _check(type(args[0]) is dict and args[0] and all(
            type(v) is dict and v.get('No') == row['good_no'] and positive(v.get('count'))
            for v in args[0].values()), 109203)
        # yabiao_service:343,364. A face value or identity skill bonus is
        # not a writable field of these deposited items.
        count = sum(v['count'] for v in args[0].values())
        latest = max((r for r in tw.rows['guild_xingshang_refresh'].values()
                      if r['refresh_time'] <= datetime.fromtimestamp(now, day_play.TZ).timetuple()[3:6]),
                     key=lambda r: r['refresh_time'], default=None)
        _check(not latest or count <= latest['hand_in_count'], 109163)
        raise guild.GuildError(109203)
    if 'feast' in op:
        if op.startswith('commit_'):
            guest = _row(tw, 'guild_force_follower_info', args[0], 109039)
            _check(('pozhen_menke_exp' in guest) == ('force_battle' in op), 109039)
            data = await db.chat(_load, gid)
            _check(data.get('guests', {}).get(args[0], {}).get('is_hire'), 109039)
        # Need the server-selected dishes; text_msg 162315 does not identify any recipe.
        raise guild.GuildError(109027)
    if op.startswith('sit_help_dunwu_'):
        raise guild.GuildError(162427)
    if op == 'task_hand_stuff_from_bank':
        from . import guild_tasks
        return await guild_tasks.hand_from_bank(world, player, gid, args[0], now)
    if op in ('auction_bid', 'rpc_confirm_guild_raward_choice'):
        # Neither the auction catalog nor a vote id constitutes a live lot or a reward.
        raise guild.GuildError(guild.NEED_REFRESH)
    raise guild.GuildError(guild.PARA)


async def _locked(world, player, name, op, args, now):
    pid, db = player.session.char.id, world.app.db
    if op in _PERSONAL:
        return await _change(world, player, op, args, now)
    if op in _UPDATES:
        return await db.chat(store.atomic, _update, world.tw, world.app.codec, pid, op, args, now)
    return await _inspect(world, player, name, op, args, now), []


async def _send_all(world, player, args):
    # Route through normal guild chat, including mute, payment and membership rechecks.
    from . import chat_gateway
    session = player.session
    try:
        await world.app.db.chat(guild_members._officer, world.tw, session.char.id, 'summon_position')
        message = _text(args[0], 116379)
    except guild.GuildError as exc:
        return await guild.refuse(world, player, 'rpc_guild_send_all_message_back', exc.code)
    await chat_gateway.handle(session, 'chat_send_message', ({'c': 'guild', 'msg': message},))


async def handle(session, name, args):
    world, player = guild.actor(session)
    if not player:
        return
    op = name.removeprefix(PREFIX)
    if op == 'sit_cancel':
        return await guild_sit.off(session, name, args)
    if op == 'send_all_message':
        async with guild.guild_lock(world):
            if guild.actor(session)[1] is player:
                return await _send_all(world, player, args)
        return
    async with guild.guild_lock(world):
        others = []
        async with player.lock:
            if guild.actor(session)[1] is not player:
                return
            now = int(time.time())
            try:
                _check(1 <= player.actor.body.level <= 129, 112006)
                info, others = await _locked(world, player, name, op, args, now)
                code = guild.OK
            except guild.GuildError as error:
                code, info = error.code, {}
            except FieldError as error:
                code = day_play.BAG_FULL if error.reason in ('bag_full', 'over_limit') else guild.PARA
                info = {}
            except (TableError, day_play.Unsupported, ValueError, sqlite3.Error):
                code, info = guild.PARA, {}
            if not code and name.startswith(PREFIX) and (op in _UPDATES or op in _GUILD_PERSONAL):
                if op in ('demise', 'be_full_mem', 'demotion_title', 'reply_request_all_no',
                          'reply_request_all_yes', 'random_join_all', 'change_guild_name',
                          'change_force'):
                    await guild.sync_locked(world, player)
                info.update(await guild.viewer_data(world, session.char.id))
                if op == 'set_joining_requirements':
                    info['__cc_par_guild__'] = {
                        'joining_requirements': info['__cc_guild__']['joining_requirements']}
            packet = _reply(name, code, info)
            if guild.present(world, player):
                async with movement_delivery(session):
                    await world.flush_owner(player)
                    if packet:
                        await session.reply(*packet)
        if not code:
            if op in ('change_guild_name', 'change_force', 'reply_request_all_yes', 'random_join_all'):
                membership = await world.app.db.chat(store.membership, session.char.id)
                if membership:
                    others = await world.app.db.chat(store.member_ids, membership[0])
            peers = guild.online(world)
            for pid in others:
                if pid != session.char.id and pid in peers:
                    await guild.refresh(world, peers[pid])
