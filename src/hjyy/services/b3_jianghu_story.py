"""TW 63.1.1.79 Jianghu, server-only draft. See M3_WAVE_B3_B4_SPEC.

All durable changes run on a detached character draft under the actor lock.
SERVER_DRAFT_POLICY: derive collectibles from owned tokens, authoritative
progress, letters and unlocked topics. Index tables alone never unlock them.
Transient play needs a matching server-side session, actor or pending action.
"""
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
import math
import sqlite3
import time
from uuid import uuid4

from hjyy.storage import emails
from hjyy.sync.b3_jianghu_story import LOCAL
from hjyy.sync.live import FieldError, INSTANCE_ID
from hjyy.sync.p9_jianghu import FAVOR, JOURNAL
from hjyy.sync.schema import View
from hjyy.sync.store import Conflict
from . import chapter, day_play, dyeing, item_routing, mail, p8_achieve_book
from . import p9_jianghu, p9_jianghu_favor, piaomiaolu, trade
from .outfits import OutfitError
from .tables import TableError, positive, position

# common/consts/npc_token_consts:5–20,30–47. npc_collection_service:35–97.
TOKENS = {'rpc_unlock_npc_token': 1, 'rpc_upgrade_npc_token': 2, 'rpc_upstar_npc_token': 3}
TYPES = {'plot': 'story', 'expression': 'expression', 'sound': 'voice', 'picture': 'picture',
         'chat': 'chat', 'social': 'zone', 'mail': 'mail'}
DB_TYPES = ('mail', 'picture', 'sound')
# npc_alarm_clock_service:371–376 → character_npc[pattern].npc_id, HD/bin_table/index14#60.
# This projection differs from npc_emails.sender_npc for pattern 1233.
CLOCK_NPCS = {38: 15002, 67: 28012, 271: 28013, 752: 13156, 1229: 60137, 1233: 90016, 1263: 61464}
ALARM = 'npc_alarm_clock'
ALARM_ADD = 'rpc_add_custom_alarm_clock'
ALARM_UPDATE = 'rpc_update_custom_alarm_clock'
ALARM_TAGS = 'rpc_set_npc_alarm_clock_activity_tags'
ALARM_NPCS = 'rpc_set_npc_alarm_clock_npcs'
CLOCKS = (ALARM_ADD, ALARM_UPDATE, ALARM_TAGS, ALARM_NPCS)
QUERY = 'rpc_chat_get_npc_history'
CHAT = 'rpc_chat_send_dialog_to_npc'
RECYCLE = 'npc_recycle_do_recycle'
READ = 'finish_task_reader'
MAIL_TASK = 'rpc_email_fetch_email_task'
REVIEW = 'rpc_fetch_retrospection_chapter'
TIANJI = 'adventure_request_add_tianji'
TRICK = 'adventure_trick_from_client'
VOTE = 'adventure_team_vote_choice'
REQUEST = 'adventure_exchange_request'
CONFIRM = 'adventure_exchange_confirm'
OPTIONS = 'adventure_team_get_avail_exchange'


class Rejected(trade.Refused):
    def __init__(self, reason, code=p9_jianghu.INVALID):
        super().__init__(code)
        self.reason = reason


def require(test, reason='invalid_jianghu_request', code=p9_jianghu.INVALID):
    if not test:
        raise Rejected(reason, code)


def _text(value):
    if type(value) is bytes:
        try:
            value = value.decode('utf-8')
        except UnicodeDecodeError:
            raise Rejected('invalid_text') from None
    require(type(value) is str)
    return value


def _event(method, event, code=0, **data):
    return method, dict(event=event, errcode=code, data=data)


def _pay(state, tw, costs):
    require(costs, 'missing_cost')
    for number, count in costs:
        require(positive(number) and positive(count)
                and item_routing.consume_material(state, tw, number, count), 'missing_material', 112563)


def _gallery(state):
    cached = deepcopy(state.get(LOCAL, {}).get('gallery', {}))
    for npc, letters in state.get(JOURNAL, {}).get('mail_collection', {}).items():
        cached.setdefault('mail', {}).setdefault(npc, {}).update(letters)
    return cached


def gallery_query(state, name, args, tw=None):
    gallery = _gallery(state)
    if tw is not None:
        # The visit endings and date-adventure IDs are distinct. Neither the
        # task_start nor a title unlock is enough to reveal a plot.
        final = state.get('adventure', {}).get('finally_finished', {})
        done = state.get(chapter.FINISHED, {})
        for no, row in tw.rows.get('npc_plot_collection', {}).items():
            npc = row['belong_to']
            if no not in tw.rows['npc_to_story_collection'].get(npc, {}).get('collection_ids', ()):
                continue
            if (final.get(row.get('date_adventure_no'))
                    or any(done.get(k) for k in row.get('plot_end_task', ()))):
                gallery.setdefault('plot', {}).setdefault(npc, {})[no] = 1
    if name == 'npc_find_all_collections':
        local, database = {}, {}
        for kind, entries in gallery.items():
            if kind in DB_TYPES:
                database[kind] = entries
            else:
                for npc, group in entries.items():
                    local.setdefault(npc, {})[kind] = group
        payload = dict(event=6, npc_no=0, data=dict(local=local, database=database))
    else:
        raw, kinds = args
        try:
            key = _text(raw)
            require(len(key) <= 10 and key.isascii() and key.isdigit() and int(key) > 0)
            require(type(kinds) in (list, tuple) and 1 <= len(kinds) <= len(TYPES))
            requested = [_text(v) for v in kinds]
            require(len(set(requested)) == len(requested) and set(requested) <= TYPES.keys())
        except Rejected:
            raise p9_jianghu.Rejected('unsupported_gallery_query') from None
        npc = int(key)
        payload = dict(event=4, npc_no=npc, data={
            kind: gallery.get(kind, {}).get(npc, {}) for kind in requested})
    return 'rpc_npc_collect_do_event', payload


def _unlock(plan, tw, npc, kind, number, now):
    index = tw.rows['npc_to_' + TYPES[kind] + '_collection'].get(npc, {})
    require(index.get('belong_to') == npc and number in index.get('collection_ids', ()),
            'gallery_index_mismatch')
    records = plan.data.setdefault(LOCAL, {}).setdefault('gallery', {}).setdefault(kind, {})
    owned = records.setdefault(npc, {})
    if number not in owned:
        owned[number] = now
        plan.messages.append(('rpc_npc_collect_do_event',
                              dict(event=5, npc_no=npc, data={kind: [number]})))


def _grant(plan, tw, reward, npc, now):
    roll = p8_achieve_book.roll_reward(tw, reward, plan.data['base']['level'])
    require(not (roll.gaps or roll.exp or roll.gold or roll.silver), 'unsupported_grant')
    for num, count in roll.items:
        number, bind = day_play.split_bound(num, tw)
        item_routing.grant_stacks(plan.data, tw, [(number, count)], bind=bind)
        for sid, row in tw.rows['npc_expression_collection'].items():
            if row['belong_to'] == npc and row.get('unlock_stuff') == number:
                _unlock(plan, tw, npc, 'expression', sid, now)


def _milestones(plan, tw, seen, npc, row, prefix, value):
    for kind in ('sound', 'social', 'picture', 'mail', 'reward'):
        for level, number in row.get(prefix + '_' + kind, ()):
            if level != value:
                continue
            if kind == 'reward':
                _grant(plan, tw, number, npc, seen.now)
            elif kind == 'mail':
                # Existing P9 inbox + gallery index, committed in the same SQLite transaction.
                p9_jianghu_favor._deliver(plan, tw, seen, npc, number, 'token_' + str(number))
            else:
                _unlock(plan, tw, npc, kind, number, seen.now)


def _dialogs(plan, tw, npc, topic, first, now):
    # npc_chat_service:29–46,134–160. Traverse consecutive NPC lines only.
    state = plan.data
    chat = state.setdefault('chat', {}).setdefault('npc_chat_info', {}).setdefault(npc, {})
    texts = tw.rows['npc_chat_dialog']
    history = state.setdefault(LOCAL, {}).setdefault('history', {}).setdefault(npc, {})
    cursor = state[LOCAL].setdefault('dialog', {})
    current = first
    while current:
        item = texts.get(current)
        require(item and item.get('topic_no') == topic and item.get('spokesman', 0) in (0, npc),
                'invalid_dialog', 219083)
        require(current not in history, 'dialog_used', 219084)
        history[current] = now
        cursor[npc] = current
        event = 4 if item.get('spokesman') else 3
        plan.messages.append(_event('rpc_npc_chat_back', event, npc_no=npc, pattern_id=npc,
                                    dialog_idx=current))
        after = item.get('after_text', ())
        if not after:
            chat.setdefault('topic_finished', {})[topic] = now
            chat['cur_topic'] = 0
            cursor.pop(npc, None)
            break
        if len(after) != 1 or not texts.get(after[0], {}).get('spokesman'):
            break
        current = after[0]
    chat.update(dialog_ts=dict(history), loaded_state=1)


def _topic(plan, tw, npc, key, now, *, token):
    trigger = 'npc_chat_topic_token_trigger' if token else 'npc_chat_topic_level_trigger'
    idx = tw.rows[trigger].get(key, {}).get('topic_no')
    if not idx:
        return
    row = tw.get('npc_chat_topic', idx)
    require(row.get('pattern_id') == npc, 'invalid_topic_owner')
    state = plan.data
    chats = state.setdefault('chat', {}).setdefault('npc_chat_info', {})
    chat = chats.setdefault(npc, {})
    chat.setdefault('topic_avail', {}).setdefault(idx, now)
    for sid, entry in tw.rows['npc_chat_collection'].items():
        if entry.get('belong_to') == npc and entry.get('chat_no') == idx:
            _unlock(plan, tw, npc, 'chat', sid, now)
    if not chat.get('cur_topic') and row.get('topic_from') and row.get('first_no'):
        chat['cur_topic'] = idx
        _dialogs(plan, tw, npc, idx, row['first_no'], now)
    else:
        state['chat'].setdefault('npc_topic_pending', {})[idx] = now


def _send_chat(plan, tw, seen, npc, idx):
    require(positive(npc) and positive(idx))
    state = plan.data
    chat = state.get('chat', {}).get('npc_chat_info', {}).get(npc, {})
    item = tw.rows['npc_chat_dialog'].get(idx)
    require(item and not item.get('spokesman'), 'not_player_dialog', 219083)
    topic = item['topic_no']
    require(topic in chat.get('topic_avail', {}) and topic not in chat.get('topic_finished', {}),
            'topic_locked', 219085)
    if chat.get('cur_topic'):
        last = state.get(LOCAL, {}).get('dialog', {}).get(npc)
        require(chat['cur_topic'] == topic and idx in tw.rows['npc_chat_dialog'].get(
            last, {}).get('after_text', ()), 'unexpected_dialog', 219083)
    else:
        require(tw.get('npc_chat_topic', topic).get('first_no') == idx, 'not_initial_dialog', 219083)
        chat['cur_topic'] = topic
        state['chat'].get('npc_topic_pending', {}).pop(topic, None)
    _dialogs(plan, tw, npc, topic, idx, seen.now)
    # SERVER_DRAFT_POLICY: after finishing a topic, start the oldest
    # outstanding NPC-initiated topic. Keep player-initiated choices pending.
    pending = state['chat'].get('npc_topic_pending', {})
    while not chat['cur_topic']:
        next_id = next((i for i in sorted(pending, key=pending.get)
                        if i in chat['topic_avail'] and tw.get('npc_chat_topic', i).get('topic_from')), None)
        if not next_id:
            break
        del pending[next_id]
        chat['cur_topic'] = next_id
        _dialogs(plan, tw, npc, next_id, tw.get('npc_chat_topic', next_id)['first_no'], seen.now)


def _token(plan, tw, seen, name, no):
    # npc_lover_service:80–215. Token levels start at 1, stars at 0.
    require(positive(no) and no in tw.rows['npc_token'], 'unknown_token', 112561)
    row = tw.get('npc_token', no)
    npc = row['belong_to']
    require(no in tw.get('npc_token_map', npc)['token_nos'])
    state = plan.data
    tokens = state.setdefault('npc_token_bag', {})
    op = TOKENS[name]
    if op == 1:
        require(no not in tokens, 'already_unlocked', 112562)
        _pay(state, tw, row.get('unlock_stuff'))
        tokens[no] = dict(token_No=no, token_level=1, token_star=0)
        exp = row['unlock_exp']
    else:
        require(no in tokens, 'missing_token', 112564)
        item = tokens[no]
        level, star = item['token_level'], item['token_star']
        if op == 2:
            require(level < row['token_lv_by_star'][star], 'level_cap', 112565)
            mode = str(row['lv_up_mode'])
            upgrade = tw.get('npc_token_level_mode', level)
            _pay(state, tw, upgrade.get('lv_mode_' + mode))
            exp = upgrade['lv_exp_' + mode]
            item['token_level'] += 1
        else:
            minimum = row['star_up_need_lv']
            require(star < len(minimum), 'star_cap', 112567)
            require(level >= minimum[star], 'insufficient_level', 112566)
            mode = str(row['star_up_mode'])
            upgrade = tw.get('npc_token_star_mode', star + 1)
            _pay(state, tw, upgrade.get('star_mode_' + mode))
            exp = upgrade['star_exp_' + mode]
            item['token_star'] += 1
    item = tokens[no]
    require(exp[0] == npc and positive(exp[1]), 'invalid_qingyi')
    favor = state.setdefault(FAVOR, {}).setdefault('favors', {}).setdefault(npc, {})
    favor['qingyi'] = favor.get('qingyi', 0) + exp[1]
    favor.setdefault('qingyi_level', 1)
    plan.messages.append(_event('npc_token_do_event', op, token_no=no, **item))
    plan.messages.append(_event('rpc_qingyi_back', 5, pattern_id=npc, delta_value=exp[1]))
    if op > 1:
        field = 'token_level' if op == 2 else 'token_star'
        _milestones(plan, tw, seen, npc, row, field, item[field])
    level, star = item['token_level'], item['token_star']
    _topic(plan, tw, npc, f'{no}_{level}_{star}', seen.now, token=True)


def _level(plan, tw, seen, npc):
    # avatar/npc_favor:128–131, npc_lover_service:237–297. npc_token_map
    # matches the seven keys in npcs_template_lover, HD/bin_table/index30#188.
    require(positive(npc) and npc in tw.rows['npc_token_map'])
    state = plan.data
    entry = state.get(FAVOR, {}).get('favors', {}).get(npc, {})
    level = entry.get('qingyi_level', 1)
    require(level+1 in tw.rows['npc_qingyi_level'], 'qingyi_limit', 219087)
    rule = tw.get('npc_qingyi_level', level)
    value = entry.get('favor', 0) * tw.get('npc_qingyi_config', 1)['sense_transform_para']
    require(value + entry.get('qingyi', 0) >= rule['need_qingyi'], 'qingyi_low', 112557)
    tokens = [item for no, item in state.get('npc_token_bag', {}).items()
              if no in tw.get('npc_token_map', npc)['token_nos']]
    require(sum(t['token_level'] for t in tokens) >= rule.get('need_token_total_level', 0),
            'token_levels_low', 112558)
    for rarity, need, minimum in rule.get('need_special_token', ()):
        require(sum(t['token_level'] >= minimum and tw.get('npc_token', t['token_No'])['value'] >= rarity
                    for t in tokens) >= need, 'special_token_missing', 112559)
    entry['qingyi_level'] = level + 1
    _milestones(plan, tw, seen, npc, tw.get('npcs_template', npc), 'qingyi_level', level+1)
    _topic(plan, tw, npc, f'{npc}_{level+1}', seen.now, token=False)
    if level + 1 == tw.get('npc_alarm_clock', 1)['unlock_qingyi_level']:
        number = CLOCK_NPCS[npc]
        require(tw.get('npcs', number)['pattern_id'] == npc)
        unlocked = state.setdefault(ALARM, {}).setdefault('unlock_npcs', [])
        if number not in unlocked:
            unlocked.append(number)
            plan.messages.append(('rpc_npc_alarm_clock_callback', 4, 0, dict(npc_no=number)))
    plan.messages.append(_event('rpc_qingyi_back', 1, pattern_id=npc, qingyi_level=level+1))


def _alarm(plan, tw, name, args):
    # alarm_clock_setting:204/228/479, alarm_clock_create:29,143–158,
    # npc_alarm_clock.AlarmClockInfo:111–126, npc_alarm_clock_consts:5–8.
    rule = tw.get('npc_alarm_clock', 1)
    alarm = plan.data.setdefault(ALARM, {})
    info = alarm.setdefault('alarm_clock_info', {})
    if name in (ALARM_TAGS, ALARM_NPCS):
        selected = args[0]
        tags = name == ALARM_TAGS
        allowed = rule['gameplay_no'] if tags else alarm.get('unlock_npcs', ())
        require(type(selected) is list and len(selected) <= len(allowed)
                and all(positive(v) and v in allowed for v in selected)
                and len(set(selected)) == len(selected), 'invalid_alarm_selection')
        info['select_act_tags' if tags else 'npc_nos'] = selected.copy()
        return
    clocks = info.setdefault('custom_alarm_clocks', [])
    if name == ALARM_ADD:
        raw = args[0]
        idx = len(clocks)
        require(idx < rule['max_zdy'], 'alarm_limit')
        if idx and idx >= info.get('custom_count', 0):
            key = ('second_cost', 'third_cost', 'fourth_cost', 'fifth_cost')[idx - 1]
            trade.debit(plan.data, *rule[key])
        info['custom_count'] = max(idx + 1, info.get('custom_count', 0))
        clocks.append({})
        event = 1
    else:
        idx, raw = args
        require(type(idx) is int and 0 <= idx < len(clocks))
        event = 2
    require(type(raw) is dict)
    if not raw and event == 2:
        clocks.pop(idx)
        event = 3
    elif raw:
        data = {_text(k): v for k, v in raw.items()}
        require(set(data) <= {'idx', 'is_lock', 'is_repeat', 'auto_delete', 'time', 'dates', 'content'}
                and data.get('idx', idx) == idx)
        dates, stamp = data.get('dates'), data.get('time')
        repeat, delete = data.get('is_repeat'), data.get('auto_delete')
        content = _text(data.get('content'))
        require(all(type(v) is int and v in (0, 1) for v in (repeat, delete))
                and positive(stamp) and stamp < 2**31 and type(dates) is list
                and 1 <= len(dates) <= (7 if repeat else 1)
                and all(type(v) is int and (0 <= v < 7 if repeat else 0 < v < 2**31) for v in dates)
                and len(set(dates)) == len(dates) and len(content) <= 32 and content.isprintable(),
                'invalid_alarm_time')
        clocks[idx] = dict(is_repeat=repeat, auto_delete=delete, time=stamp,
                           dates=sorted(dates), content=content)
    plan.messages.append(('rpc_npc_alarm_clock_callback', event, 0, dict(idx=idx)))


def _clothes(state, tw, name, args):
    # cloth_util:152–182,221–261; equip_service:1500–1523.
    # NPC clothing uses the pattern in dress_views, the npc_no in npc_cloth,
    # and the decimal view string in has_views. Sewing sends just one view.
    if name == 'rpc_sew_npc_view':
        no, = args
        require(positive(no))
        possible = [r for r in tw.rows['npc_cloth'].values() if no in r['clothes']]
        require(len(possible) == 1)
        owner = possible[0]
        pattern = tw.get('npcs', owner['no'])['pattern_id']
    else:
        require(positive(args[0]))
        pattern = tw.rows['npcs'].get(args[0], {}).get('pattern_id') if args[0] in tw.rows[
            'npc_cloth'] else args[0]
        possible = [r for r in tw.rows['npc_cloth'].values()
                    if tw.get('npcs', r['no'])['pattern_id'] == pattern]
        require(len(possible) == 1)
        owner = possible[0]
    favor = state.get(FAVOR, {}).get('favors', {}).get(pattern, {}).get('favor', 0)
    require(favor >= owner['like_value_min'], 'insufficient_favor')
    bag = state.setdefault('npc_views', {})
    owned = bag.setdefault('has_views', {})
    if name == 'rpc_sew_npc_view':
        row = tw.get('npc_cloth_view', no)
        require(str(no) not in owned and owner['npc_body_type'] in row['body_require'])
        _pay(state, tw, [(row['tailor_stuff'], row['stuff_count'])])
        owned[str(no)] = dict(valid=1, dressed=-1)
        return
    require(favor >= owner['like_clothes_min'])
    if name in ('rpc_dress_npc_view', 'rpc_take_off_npc_view'):
        nos = args[1]
        require(type(nos) is list and 0 < len(nos) <= len(owner['clothes']))
        dress = bag.setdefault('dress_views', {}).setdefault(pattern, {})
        changed = set()
        for no in nos:
            require(positive(no) and no in owner['clothes'] and owned.get(str(no), {}).get('valid'))
            slot = tw.get('npc_cloth_view', no)['view_type']
            require(slot not in changed)
            changed.add(slot)
            if name == 'rpc_take_off_npc_view':
                require(dress.get(slot) == no)
                del dress[slot]
                owned[str(no)]['dressed'] = -1
            else:
                if slot in dress:
                    owned[str(dress[slot])]['dressed'] = -1
                dress[slot] = no
                owned[str(no)]['dressed'] = pattern
        return
    no, idx = args[1:3]
    require(positive(no) and no in owner['clothes'] and owned.get(str(no), {}).get('valid')
            and type(idx) is int and idx >= 0)
    row = tw.get('npc_cloth_view', no)
    source = row.get('color_no')
    require(source in tw.rows['cloth_color'], 'missing_palette')
    dye = bag.setdefault('dyeing', {}).setdefault(no, dict(used_dyeing_plan=0, dyeing_plans=[[]]))
    slots = dye['dyeing_plans']
    if name == 'rpc_npc_unlock_dyeing_plan':
        fee = tw.rows['cloth_color_plan_cost'].get(idx+1)
        require(idx == len(slots) and fee and fee['currency_no'] in (2, 3))
        trade.debit(state, fee['currency_no'], fee['price'])
        slots.append([])
        return
    require(idx < len(slots))
    if name == 'rpc_npc_equip_view_dyeing':
        params = list(dyeing._params(args[3]))
        require(params != slots[idx], 'unchanged_dye')
        body = owner['npc_body_type']
        color = dyeing.render(tw, dict(body_type=body, school=state['base']['school']), source, params)[2]
        _pay(state, tw, [dyeing.cost(tw.get('cloth_color', source), body, color)])
        slots[idx] = params
    dye['used_dyeing_plan'] = idx


def _recycle(state, tw, seen, no, raw):
    # npc_recycle_service:26–63,78–86. Reconcile the submitted instance IDs
    # before the central material debit. Unsupported compound payouts abort.
    require(positive(no) and type(raw) is dict and raw)
    row = tw.get('npc_recycle_data', no)
    base = state['base']
    require(base['level'] >= row.get('level_required', 0)
            and (not row.get('school_required') or base['school'] in row['school_required']))
    totals = Counter()
    keys = set()
    for key, entry in raw.items():
        key = _text(key)
        require(INSTANCE_ID.fullmatch(key) and key not in keys and type(entry) is dict)
        keys.add(key)
        fields = {_text(k): v for k, v in entry.items()}
        number, count = fields.get('No'), fields.get('count')
        require(positive(number) and number in row['recycle_stuffs_no'] and positive(count))
        item = state.get(item_routing.destination(tw, number), {}).get(key)
        require(item and item['No'] == number and count <= item['wrap_count'])
        totals[number] += count
    record = state.setdefault('npc_recycle', {}).setdefault(no, {})
    last = record.get('refresh_time', seen.now)
    require(last <= seen.now)
    def period(ts):
        day = day_play.game_day(tw, ts)
        return day if row.get('refresh_mode') == 1 else day_play.week_of(day)
    used = record.get('recycle_num', 0) if period(last) == period(seen.now) else 0
    require(used + totals.total() <= row['recycle_time_limit'], 'recycle_limit')
    require(not row.get('reward_id') and row.get('token_type'), 'unsupported_recycle_reward')
    for number, count in totals.items():
        i = row['recycle_stuffs_no'].index(number)
        token = row['token_type'][i]
        require(token in trade.MONEY_ATTR, 'unsupported_recycle_currency')
        trade.credit(state, token, row['token_num'][i] * count)
    _pay(state, tw, totals.items())
    record.update(refresh_time=seen.now, recycle_num=used + totals.total())


def _clear_notify(state, tw, name, key, which):
    require(positive(key))
    if name == 'biography_clear_notify':
        require(type(which) in (int, bool) and which in (0, 1) and key in tw.rows['collection_npcs'])
        field = 'biography_title_notify' if which else 'biography_notify'
        state.get('story_collect', {}).get(field, {}).pop(key, None)
    else:
        require(positive(which) and any(x.get('photo_no') == key
                                       for x in tw.rows['collection_npcs'].values()))
        album = state.get('npc_album', {})
        require(which in album.get('npc_photo_unlocked', {}).get(key, {}))
        alerts = album.get('npc_photo_notify', {})
        alerts.get(key, {}).pop(which, None)
        if not alerts.get(key):
            alerts.pop(key, None)


def _tianji(state, tw, no):
    # adventure_main:131–165 and tianjimilu_service:110–111 sum record_count.
    require(positive(no) and no in tw.rows['adventure_idx'])
    adventure = state.get('adventure', {})
    require(adventure.get('finally_finished', {}).get(no), 'unfinished_adventure', 3)
    claims = adventure.setdefault('tianji_add', {})
    require(no not in claims, 'already_claimed', 4)
    points = tw.get('adventure_idx', no).get('record_count')
    require(positive(points))
    state['base']['tianji_point'] = state['base'].get('tianji_point', 0) + points
    claims[no] = 1
    return _event('adventure_do_event', 4, 1, idx=no, point=points)


def _review(state, tw, no):
    # task_retrospection_util:46–64, imp_tasks:393–402. The original main
    # quest history is immutable while viewing a completed chapter.
    require(positive(no))
    row = tw.get('task_retrospection', no)
    require(row['chapter_no'] == no and row.get('task_start') and any(
        state.get(chapter.FINISHED, {}).get(n) for n in row.get('task_finish', ())), 'chapter_locked')
    base = state['base']
    require(base.get('retrospection_chapter_no', -1) != no, 'already_reviewing')
    if row.get('item_no_num'):
        _pay(state, tw, [row['item_no_num']])
    base['retrospection_chapter_no'] = no
    return 'rpc_fetch_retrospection_chapter_back', dict(e_c=0, chapter_no=no)


def story_view(state, tw):
    """Exclude only exact, independently verified email task instances."""
    issued = state.get(LOCAL, {}).get('mail_tasks', {})
    if not issued:
        return state
    tasks = state[chapter.TASKS]
    ids = set()
    for eid, template in issued.items():
        number = tw.rows['npc_emails'].get(template, {}).get('task_no')
        row = tw.rows['tasks'].get(number)
        if (not row or row.get('task_type') != 5 or row.get('open_level', 1) > 129
                or not INSTANCE_ID.fullmatch(eid) or tasks.get(eid) != dict(
                    ID=eid, No=number, state=chapter.DOING)):
            raise FieldError((chapter.TASKS,), 'invalid_email_task')
        ids.add(eid)
    return {**state, chapter.TASKS: {k: v for k, v in tasks.items()
                                   if k not in ids and not (k == chapter.CURRENT and v in ids)}}


def _email_task(state, tw, seen, etype, eid, message):
    # imp_email:71–78, email_service:628; templates from npc_emails.mail_type 4.
    # SERVER_DRAFT_POLICY: issue only detached, non-sequential level-eligible
    # tasks. Recheck the actual mailbox row at commit, never trust client IDs.
    require(message and message['eid'] == eid and message['etype'] == etype
            and message['character_id'] == mail.owner_key(seen.character)
            and not message['deleted'] and (message['expire_at'] <= 0 or message['expire_at'] > seen.now)
            and message['source'] in ('npc_task', 'npc_favor', 'npc_email'), 'email_unavailable',
            mail.ERR_EMAIL_EID_INVALID)
    template = message['template_no']
    definition = tw.get('npc_emails', template)
    number = definition.get('task_no')
    require(definition.get('mail_type') == 4 and positive(number) and not definition.get('task_sequence_no')
            and definition.get('sender_npc', message['sender_npc']) == message['sender_npc'])
    task = tw.get('tasks', number)
    require(task.get('task_type') == 5 and task.get('open_level', 1) <= state['base']['level']
            and not task.get('pre_task') and number not in state[chapter.FINISHED], 'email_task_locked')
    tasks = state[chapter.TASKS]
    issued = state.setdefault(LOCAL, {}).setdefault('mail_tasks', {})
    require(template not in issued.values() and not any(
        item['No'] == number for _, item in chapter.instances(tasks)), 'already_issued',
        mail.ERR_EMAIL_RECEIVE_AGAIN)
    tid = chapter._start(tasks, number)
    issued[tid] = template
    return tid, number


# adventure_consts:11–66,71–168 and adventure_tips:295–325. Each queued
# projection belongs to a specific connection and a specific team. A vote
# is not a signed quest completion, and has no reward side effects.
@dataclass
class Ballot:
    team: bytes
    leader: bytes
    members: tuple
    idx: int
    expire: int
    exchange: bool = False
    votes: dict = field(default_factory=dict)

    @property
    def key(self):
        return 'exchange_adventure' if self.exchange else f'adventure_team_{self.idx}'

    def snapshot(self):
        return dict(self.votes, member_ids=list(self.members), adventure_no=self.idx, expire_ts=self.expire)


def _partners(world, player):
    pid = player.actor.entity.wire_id
    team = world.teams.by_member.get(pid)
    require(team and len(team.profiles) == 2 and pid in team.profiles, 'wrong_team_size', 107148)
    others = [world.teams.active(i) for i in team.profiles]
    require(all(others) and all(world.teams.by_member.get(i) is team for i in team.profiles)
            and all(q.actor.body.spaceno == player.actor.body.spaceno
                    and getattr(q, 'space_id', None) == getattr(player, 'space_id', None)
                    and math.dist(player.actor.body.position, q.actor.body.position)
                    <= world.teams.rules['nearest_distance'] for q in others), 'partner_too_far', 107153)
    return team, others


def _current(world, player, ballot):
    team, partners = _partners(world, player)
    require(ballot and ballot.team == team.tid and ballot.leader == team.leader
            and ballot.members == tuple(team.profiles) and ballot.expire > time.time()
            and all(q.b3_story.get('vote') is ballot for q in partners), 'stale_vote', 107154)
    return partners


def _queue(player, ballot, event, **data):
    message = _event('adventure_do_event', event, 1, idx=ballot.idx, adventure_no=ballot.idx,
                     expire_ts=ballot.expire, **data)
    player.b3_story.setdefault('messages', []).append((ballot, ballot.snapshot(), message))


def begin_vote(world, leader, idx, *, exchange=False):
    """Server trigger only, after the encounter or exchange gate has been checked."""
    team, partners = _partners(world, leader)
    require(team.leader == leader.actor.entity.wire_id, 'not_leader')
    row = world.tw.get('adventure', idx)
    require(not any(q.b3_story.get('vote') for q in partners), 'already_voting', 107150)
    if exchange:
        require(idx in exchange_options(world, leader), 'not_exchangeable', 107150)
    else:
        require(row.get('min_num') == len(partners) and row.get('team_requirement')
                and row.get('add_task_no'), 'not_team_adventure')
        task = world.tw.get('tasks', row['add_task_no'])
        require(task.get('team_adventure_id') == idx and all(
            q.actor.body.level >= task.get('open_level', 1)
            and idx not in _adventures(q).get('happened', {})
            and idx not in _adventures(q).get('finally_finished', {}) for q in partners),
            'team_ineligible', 5)
    ballot = Ballot(team.tid, team.leader, tuple(team.profiles), idx,
                    int(time.time()) + (30 if exchange else 300), exchange)
    for q in partners:
        q.b3_story['vote'] = ballot
        _queue(q, ballot, (11 if q is leader else 13) if exchange else 5)


def _adventures(player):
    props = player.actor.properties
    return props.snapshot_root('adventure', View.OWNER) if props.has_root('adventure') else {}


def exchange_options(world, leader):
    team, players = _partners(world, leader)
    require(leader.actor.entity.wire_id == team.leader, 'not_leader')
    partner = next(p for p in players if p is not leader)
    tw = world.tw

    def candidates(p):
        data = _adventures(p)
        done = data.get('finally_finished', {})
        props = p.actor.properties
        taken = props.snapshot_root(LOCAL, View.STORE).get('exchange', {}) if props.has_root(LOCAL) else {}
        active = {item['No'] for _, item in chapter.instances(
            props.snapshot_root(chapter.TASKS, View.OWNER))}
        for no in tw.get('adventure_trigger', 'all_exchange_group')['adventure_list']:
            row = tw.get('adventure', no)
            if not done.get(no) or not row.get('exchange_part'):
                continue
            pair = tw.get('adventure_trigger', 'group_list_' + str(row['group']))['adventure_list']
            if len(pair) != 2 or no not in pair:
                continue
            other = next(i for i in pair if i != no)
            if (other not in done and other not in taken
                    and data.get('waiting_adventure', {}).get(other, 0) <= time.time()
                    and not active.intersection(tw.get('adventure_tasks', other)['task_nos'])):
                yield no, other

    peers = dict(candidates(partner))
    return {own: other for own, other in candidates(leader) if peers.get(other) == own}


async def _grant_pair(world, partners, ballot):
    # adventure_service:133,138 -> imp_adventure:17. Event 7 may report
    # success only after both owner task bags and journals have committed.
    from . import p9_jianghu_adventure as adventure, p10_scene
    now, writes = int(time.time()), []
    row = world.tw.get('adventure', ballot.idx)
    for field, attr in (('shape_limit', 'body_type'), ('school_limit', 'school')):
        if field in row:
            require(sorted(row[field]) == sorted(getattr(q.actor.body, attr) for q in partners),
                    'team_ineligible', 5)
    for q in partners:
        props = q.actor.properties
        state = props.snapshot(View.STORE)
        state['base']['school'] = q.actor.body.school
        require(adventure._ready(world, q) and not q.combat.in_battle
                and adventure.team_start(state, world.tw, ballot.idx, now), 'team_ineligible', 5)
        tasks = state[chapter.TASKS]
        tid = tasks[chapter.CURRENT]
        # Patch only the new instance and cursor. Existing tasks may have
        # transient owner fields that are absent from the STORE snapshot.
        writes.append((q, {chapter.TASKS: {tid: tasks[tid], chapter.CURRENT: tid},
                           'adventure': state['adventure']}))
    try:
        return await p10_scene.commit(world, writes)
    except (Conflict, FieldError, p10_scene.Refused, sqlite3.Error) as exc:
        raise Rejected('team_task_commit_failed', 5) from exc


async def _choose(world, player, name, args):
    from contextlib import AsyncExitStack
    from . import p10_scene
    team, partners = _partners(world, player)
    async with AsyncExitStack() as stack:
        for p in sorted(partners, key=lambda x: x.actor.guid):
            await stack.enter_async_context(p.lock)
        require(all(world.teams.active(q.actor.entity.wire_id) is q for q in partners))
        pid = player.actor.entity.wire_id
        if name == OPTIONS:
            result = list(exchange_options(world, player))
            await trade.deliver(player.session, player, [], [
                _event('adventure_do_event', 15, 1, result=result)])
            return
        no = args[0]
        require(positive(no) and no in world.tw.rows['adventure'])
        if name == REQUEST:
            begin_vote(world, player, no, exchange=True)
        else:
            ballot = player.b3_story.get('vote')
            _current(world, player, ballot)
            require(ballot.idx == no and ballot.exchange == (name == CONFIRM), 'wrong_vote')
            if ballot.exchange:
                require(pid != team.leader, 'own_confirmation')
                leader = world.teams.active(team.leader)
                other = exchange_options(world, leader).get(no)
                require(other, 'exchange_expired', 107154)
                # SERVER_DRAFT_POLICY: exchange reading rights to opposite
                # story parts only. Never synthesize a chain of completed tasks.
                writes = []
                for q, granted in ((leader, other), (player, no)):
                    props = q.actor.properties
                    keys = props.snapshot_root(LOCAL, View.STORE).get('exchange', {}) if props.has_root(LOCAL) else {}
                    keys[granted] = int(time.time())
                    writes.append((q, {LOCAL: {'exchange': keys}}))
                receipts = await p10_scene.commit(world, writes)
                for q in partners:
                    _queue(q, ballot, 12 if q is player else 14, choice=1)
                await p10_scene.finish(world, receipts, *partners)
                finished = True
            else:
                opt = args[1]
                require(type(opt) is int and opt in (0, 1) and pid not in ballot.votes,
                        'invalid_vote')
                finished = len(ballot.votes) + 1 == len(ballot.members)
                receipts = ()
                if finished and opt and all(ballot.votes.values()):
                    # Keep the last vote retryable if the transaction fails.
                    receipts = await _grant_pair(world, partners, ballot)
                ballot.votes[pid] = opt
                for q in partners:
                    _queue(q, ballot, 7 if finished else 6, suc=all(ballot.votes.values()))
            if finished:
                for q in partners:
                    q.b3_story.pop('vote', None)
                if not ballot.exchange and receipts:
                    number = world.tw.get('adventure', no)['add_task_no']
                    for q, receipt in zip(partners, receipts, strict=True):
                        tasks = q.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)
                        await chapter.notify_locked(world, q, receipt, tasks[chapter.CURRENT],
                                                    number, chapter.INSERT)
        for q in partners:
            await tick_locked(world, q)


async def team_request(session, name, args):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if not player or player.session is not session or session.state != 'IN_GAME':
        return
    try:
        await _choose(world, player, name, args)
    except (Rejected, TableError) as exc:
        code = getattr(exc, 'code', p9_jianghu.INVALID)
        event = {VOTE: 6, OPTIONS: 15, REQUEST: 11, CONFIRM: 12}[name]
        no = args[0] if args and positive(args[0]) else 0
        await session.reply(*_event('adventure_do_event', event, code, idx=no, suc=False))


async def tick_locked(world, player):
    """Project only to active participants. No peer locks are acquired here."""
    runtime = player.b3_story
    ballot = runtime.get('vote')
    if ballot:
        try:
            _current(world, player, ballot)
        except Rejected:
            runtime.pop('vote', None)
            runtime.pop('messages', None)
            ballot = None
    pending = runtime.pop('messages', [])
    if not pending and not ballot and 'vote_projection' not in runtime:
        return
    props = player.actor.properties
    pid = player.actor.entity.wire_id
    team = world.teams.by_member.get(pid)
    if not props.has_root('team') or world.teams.active(pid) is not player:
        return
    for record, value, message in pending or [(ballot, ballot.snapshot() if ballot else None, None)]:
        if record and (not team or team.tid != record.team or team.leader != record.leader
                       or tuple(team.profiles) != record.members):
            continue
        key = record.key if record else runtime.get('vote_projection')
        current = props.snapshot_root('team', View.OWNER).get('task_data', {})
        receipts = []
        stale = runtime.get('vote_projection')
        if key and (current.get(key) != value or stale and stale != key):
            def update(state):
                data = state['team']['task_data']
                if stale and stale != key:
                    data.pop(stale, None)
                if value is None:
                    data.pop(key, None)
                else:
                    data[key] = value
                return b'adventure_vote'
            receipts.append(await world.change_locked(player, uuid4().hex, update))
        if record:
            runtime['vote_projection'] = key
        else:
            runtime.pop('vote_projection', None)
        if message or receipts:
            await trade.deliver(player.session, player, receipts, [message] if message else [])


# Interaction state is discarded on a view change, including a same-map visit.
def _local(player):
    key = player.view.epoch, player.actor.body.spaceno, getattr(player, 'space_id', None)
    if player.b3_story.get('epoch') != key:
        player.b3_story.update(epoch=key, local={})
    return player.b3_story['local']


def sneak_status(tw, player):
    """sneak_service:85–104,138–169,192–195. Never trust the reported flag."""
    props = player.actor.properties
    if not props.has_root(chapter.TASKS):
        return 0
    tasks = props.snapshot_root(chapter.TASKS, View.OWNER)
    for _, task in chapter.instances(tasks):
        if type(task) is not dict or task.get('state') != chapter.DOING:
            continue
        row = tw.rows['tasks'].get(task['No'], {})
        key = row.get('sneak_id')
        if not key or row.get('parallel_universes') != player.actor.body.spaceno:
            continue
        enemies = tw.rows['sneak_config'].get(key, {}).get('sneak_moster_id')
        if not enemies or any(tw.rows['sneak_enemies'].get(n, {}).get('sneak_id') != key
                              for n in enemies):
            continue
        if (not player.air.active and not player.combat.dead and
                not (props.has_root('mount') and props.snapshot_root('mount', View.OWNER).get('is_riding'))):
            return int(_local(player).get('sneak') == key)
    return 0


def _witness(world, player):
    # Only P9's server-visible, current-generation Npc and BattleNpc actors.
    return p9_jianghu._context(world, player, 'rpc_bigjianghu_chat_with_npc', ())


def _visible(player, wire, kinds, radius):
    require(type(wire) is bytes and wire, 'missing_actor')
    actor = next((m.actor for m in player.view.members.values()
                  if m.actor.entity.wire_id == wire), None)
    require(actor and actor.entity.kind in kinds and positive(actor.template)
            and math.dist(actor.body.position, player.actor.body.position) <= radius, 'not_in_range')
    return actor


def _clue(state, tw, seen, name, args, offered):
    # xiayi_service:42–71, imp_xiayi:10–21,39–41.
    key = _text(args[-1])
    clues = state.setdefault('xiayi', {})
    if name == 'rpc_xiayi_delete_clue':
        require(key in clues, 'unknown_clue')
        del clues[key]
    else:
        no = args[0]
        rule = tw.get('xiayi_config', 1)
        require(positive(no) and key not in clues and len(clues) < rule['bag_news_max'])
        require(offered and offered[0] == no and offered[1] > seen.now, 'unissued_clue')
        require(not any(c['No'] == no for c in clues.values()), 'duplicate_clue')
        low, high = tw.get('xiayi_clue', no)['player_level']
        require(low <= state['base']['level'] <= high, 'clue_level')
        clues[key] = dict(ID=key, No=no, is_finish=0, npc_id=offered[2])


def _patrol(tw, seen, local, name, args):
    wire = args[0]
    no = seen.target(wire)
    npc = tw.get('npcs', no)
    require(npc.get('patrol_type') and npc.get('route_id'), 'not_patrolling')
    if name == 'npc_pause_patrol':
        require(local.get('paused') in (None, wire), 'different_patrol')
        local['paused'] = wire
    else:
        require(local.get('paused') == wire, 'not_paused')
        del local['paused']
    return 'rpc_' + name, dict(npc_id=wire)


def _collision(world, player, seen, local, name, args):
    # world_common_trigger_class:141–149 and play_activity_handler:68.
    # A client collision never moves or damages its target. SERVER_DRAFT_POLICY:
    # require the observed position at the current NPC, suppress repeated contacts.
    wire = args[-1]
    no = seen.target(wire)
    npc = world.tw.get('npcs', no)
    rescue = world.tw.rows['xiayi_rescue'].get(seen.scene)
    is_rescue = rescue and rescue['save_npc_no'] == no
    require(npc.get('collision') or is_rescue, 'not_collidable')
    if name == 'rpc_npc_collide_by_no':
        claimed, xyz, yaw, _ = args
        require(positive(claimed) and claimed == no and type(xyz) in (tuple, list)
                and position(tuple(xyz)) and math.dist(seen.actors[wire][1], xyz) <= chapter.rules.NPC_RADIUS
                and type(yaw) in (int, float) and math.isfinite(yaw), 'bad_collision')
    if is_rescue:
        # xiayi_rescue[11985..11998] only identifies save_npc_no. These
        # actors are absent from xiayi_clue.kill_npc_finish_no. In s11985
        # event 18 releases the captive, 19 starts the escort, 29 requires
        # kills and 30 ends the instance. Contact is not a victory signal.
        # xiayi_value.award_no=17106 needs reward_exp[14120, level].
        raise Rejected('xiayi_rescue_requires_instance_completion')
    duration = world.tw.get('npc_collision_config', 1)['duration']
    require(seen.now >= local.get('contacts', {}).get(wire, 0), 'contact_cooldown')
    local['contacts'] = {k: t for k, t in local.get('contacts', {}).items() if t > seen.now}
    local['contacts'][wire] = seen.now + duration
    hits = local.setdefault('hits', {})
    hits[no] = hits.get(no, 0) + 1
    # SERVER_DRAFT_POLICY: only a real visible placement named by the
    # clue's create_npc can issue a selection ID. No spawn from the wire.
    if no in world.tw.rows['xiayi_npc']:
        rule = world.tw.get('xiayi_config', 1)
        issued = local['issued'] = {k: v for k, v in local.get('issued', {}).items()
                                    if v[1] > seen.now}
        for number, row in world.tw.rows['xiayi_clue'].items():
            scene, serial = row['create_npc']
            if scene != seen.scene or no not in row['kill_npc_finish_no']:
                continue
            source = world.tw.rows.get(f'spaces.s{scene}.npc', {}).get(serial)
            actor = _visible(player, wire, ('Npc', 'BattleNpc'), rule['news_npc_range'])
            if (source and source.get('npc_no') == no and actor.placement == serial
                    and len(issued) < rule['push_news_once']
                    and all(v[0] != number for v in issued.values())):
                key = uuid4().hex
                issued[key] = number, seen.now + rule['news_life_time'], no
                return 'rpc_xiayi_gen_clue', number, key, seen.now
    for idx, row in world.tw.rows['adventure'].items():
        if not any(target == no and count == hits[no] for target, count in row.get(
                'npc_collision_continue', ())):
            continue
        first = world.tw.rows['tasks'].get(row.get('add_task_no'), {})
        if player.actor.body.level >= first.get('open_level', 1):
            local.setdefault('collisions', set()).add(idx)


def _fire(world, player, local, name, args):
    # qiyu_miehuo_service:42–88,109–137. A game cannot be started from a
    # client score. Current TW tasks contains no mission_id 45042–45045.
    now = time.monotonic()
    scene = player.actor.body.spaceno
    rule = world.tw.get('qiyu_miehuo_config', scene)
    tasks = player.actor.properties.snapshot_root(chapter.TASKS, View.OWNER)
    require(any(t['No'] == rule['mission_id'] and t['state'] == chapter.DOING
                for _, t in chapter.instances(tasks)), 'no_fire_mission')
    if name == 'rpc_qiyu_miehuo_game_start':
        require(local.get('fire', {}).get('deadline', 0) <= now)
        local['fire'] = dict(deadline=now + rule['qt_pf_t'], targets=set())
        return 'qiyu_miehuo_do_event', 'e_game_start', 0, {}
    game = local.get('fire')
    require(game, 'no_fire_game')
    if name == 'rpc_qiyu_miehuo_collide_interactcom':
        wire = args[0]
        require(game['deadline'] > now and type(wire) is bytes and wire not in game['targets'])
        actor = _visible(player, wire, ('InteractCom', 'InteractComEntity'), chapter.rules.NPC_RADIUS)
        require(actor.template in rule['lyq_id'])
        game['targets'].add(wire)
        return 'qiyu_miehuo_do_event', 'e_collide_interactcom', 0, dict(
            com_id=wire, score=len(game['targets']) * rule['lyq_pts'])
    require(type(args[0]) in (int, bool) and args[0] in (0, 1))
    score = len(game['targets']) * rule['lyq_pts'] if game['deadline'] > now and args[0] else 0
    del local['fire']
    return 'qiyu_miehuo_do_event', 'e_game_end', 0 if score else 234161, dict(score=score)


def _world_event(world, player, seen, local, name, args):
    if name in ('npc_pause_patrol', 'npc_restart_patrol'):
        return _patrol(world.tw, seen, local, name, args)
    if name in ('rpc_bigjianghu_collision_happen', 'rpc_npc_collide_by_no'):
        return _collision(world, player, seen, local, name, args)
    if name == 'rpc_bigjianghu_curr_state_name_sync':
        value = _text(args[0])
        allowed = world.tw.get('world_common_new_status_state', 'status_state')
        require(not value or value in allowed, 'unknown_trigger_state')
        local['world_state'] = value
    elif name == 'rpc_bigjianghu_play_skill':
        cast = player.combat.cast
        require(positive(args[0]) and cast and cast.main == args[0]
                and cast.epoch == player.view.epoch, 'no_matching_cast')
        local['skill'] = cast.main
    elif name == 'rpc_bigjianghu_play_animation':
        animation = tuple(_text(x) for x in args)
        require(animation == local.get('expected_animation'), 'unrequested_animation')
        del local['expected_animation']
    elif name == 'try_get_npc_mapping':
        require(positive(args[0]) and args[0] in seen.nearby().values(), 'not_in_range')
        # npc_func:740–744 is a reward lookup. No mapping table is locked,
        # so a visible NPC alone cannot trigger a payout.
        raise Rejected('missing_npc_reward_mapping')
    elif name.startswith('rpc_qiyu_miehuo_'):
        return _fire(world, player, local, name, args)
    elif name == 'rpc_stop_prologue':
        require(args[0] and args[0] == local.get('prologue'), 'unexpected_prologue')
        del local['prologue']
    elif name == 'rpc_storyline_event':
        data = args[0]
        require(type(data) is dict and data and data == local.get('storyline'),
                'unarmed_storyline_event')
        del local['storyline']
    elif name == 'zhuxian_jieyu_start_collect':
        config = world.tw.get('zhuxian_jieyu', 1)
        require(seen.scene in (config['rescue_instance'], config['stop_instance']))
        row = world.tw.get('collection_stuffs', config['collect_no'])
        actor = _visible(player, args[0], ('CollectedEntity',), row['mining_distance'])
        require(actor.template == row['No'])
        local['jieyu'] = args[0], seen.xyz, time.monotonic() + row['duration']
    else:
        raise Rejected('unknown_world_request')


def _story(plan, tw, seen, local, name, args, message):
    state = plan.data
    if name == MAIL_TASK:
        etype, eid = args[0], _text(args[1])
        tid, no = _email_task(state, tw, seen, etype, eid, message)
        plan.messages.extend((('task_event_from_server', tid, dict(task_no=no), chapter.INSERT, []),
                              ('rpc_email_fetch_email_task_back', 0, etype, eid)))
    elif name == READ:
        # task_service:1769–1776. task_reader_panel:302–316 uses an issued
        # readers_no list. The unrelated task_readers library is not a task ID.
        tid = _text(args[0])
        task = state[chapter.TASKS].get(tid)
        require(INSTANCE_ID.fullmatch(tid) and task and task['state'] == chapter.DOING
                and local.get('reader') == (tid, task['No']), 'no_active_reader')
        reads = state.setdefault(LOCAL, {}).setdefault('reader', {})
        require(task['No'] not in reads, 'already_read')
        reads[task['No']] = seen.now
    elif name == TRICK:
        no = args[0]
        require(positive(no) and no in tw.rows['adventure'], 'invalid_click', 110453)
        row = tw.get('adventure', no)
        require(row.get('client_click') and row.get('force_trigger') and row.get('percentage') == 1
                and not any(state.get('adventure', {}).get('happened', {}).get(k)
                            for k in row.get('exclusive_adventure', ())), 'click_not_allowed', 110453)
        task = tw.get('tasks', row['add_task_no'])
        require(task.get('chapter_no') and task.get('parallel_universes') == seen.scene
                and task['no'] not in state[chapter.FINISHED]
                and any(tw.get('tasks', n).get('chapter_no') == task['chapter_no']
                        for n in state[chapter.FINISHED] if n in tw.rows['tasks']),
                'chapter_not_unlocked', 110453)
        clicks = state.setdefault(LOCAL, {}).setdefault('click', {})
        require(no not in clicks, 'duplicate_click', 110453)
        clicks[no] = seen.now
        plan.messages.append(_event('adventure_do_event', 1, 1, idx=no, expire_ts=seen.now + 300))
    elif name == REVIEW:
        plan.messages.append(_review(state, tw, args[0]))
    elif name == TIANJI:
        plan.messages.append(_tianji(state, tw, args[0]))
    else:
        raise Rejected('unsupported_story_request')


def apply(state, tw, seen, name, args, *, local=None, message=None):
    """Apply to the detached store transaction. No state survives a refusal."""
    plan = p9_jianghu.Plan(state)
    local = local or {}
    level = state['base']['level']
    require(1 <= level <= 129 and not state['base'].get('rebirth_level'), 'level_cap')
    if name in TOKENS:
        _token(plan, tw, seen, name, args[0])
    elif name == 'qingyi_level_up':
        _level(plan, tw, seen, args[0])
    elif name == CHAT:
        _send_chat(plan, tw, seen, *args)
    elif name in CLOCKS:
        _alarm(plan, tw, name, args)
    elif name in ('biography_clear_notify', 'npc_photo_clear_notify'):
        _clear_notify(state, tw, name, *args)
    elif name == RECYCLE:
        _recycle(state, tw, seen, *args)
        plan.messages.append(_event('rpc_npc_recycle_event', 1))
    elif name in ('rpc_xiayi_delete_clue', 'rpc_xiayi_select_clue'):
        key = _text(args[-1])
        _clue(state, tw, seen, name, args, local.get('issued', {}).get(key))
        plan.messages.append((name + '_back', 0))
    elif name in (MAIL_TASK, READ, TRICK, REVIEW, TIANJI):
        _story(plan, tw, seen, local, name, args, message)
    elif 'npc_view' in name or name.startswith(('rpc_npc_equip_view', 'rpc_npc_use_dyeing',
                                                 'rpc_npc_unlock_dyeing')):
        _clothes(state, tw, name, args)
    else:
        raise Rejected('unsupported_jianghu')
    return plan


def _failure(name, args, code):
    if name in TOKENS:
        return _event('npc_token_do_event', TOKENS[name], code)
    if name == 'qingyi_level_up':
        return _event('rpc_qingyi_back', 1, code)
    if name in (CHAT, QUERY):
        return _event('rpc_npc_chat_back', 2 if name == QUERY else 3, code)
    if name in (ALARM_ADD, ALARM_UPDATE):
        return 'rpc_npc_alarm_clock_callback', 1 if name == ALARM_ADD else 2, code, {}
    if name == RECYCLE:
        return _event('rpc_npc_recycle_event', 1, code)
    if name.startswith('rpc_xiayi_'):
        return name + '_back', code
    if name == MAIL_TASK:
        etype = args[0] if type(args[0]) is int else 0
        eid = args[1] if type(args[1]) in (bytes, str) and len(args[1]) == 32 else ''
        return 'rpc_email_fetch_email_task_back', code, etype, eid
    if name == REVIEW:
        return 'rpc_fetch_retrospection_chapter_back', dict(
            e_c=code, chapter_no=args[0] if positive(args[0]) else 0)
    if name in (TRICK, TIANJI):
        return _event('adventure_do_event', 16 if name == TRICK else 4, code,
                      idx=args[0] if positive(args[0]) else 0)
    if name.startswith('rpc_qiyu_miehuo_'):
        return 'qiyu_miehuo_do_event', 'e_' + name.removeprefix('rpc_qiyu_miehuo_'), code, {}
    return None


async def _save(world, player, seen, name, args, local):
    from hashlib import sha256
    from hjyy.protocol.prop_codec import encode_args

    session = player.session
    message = None
    if name == MAIL_TASK:
        eid = _text(args[1])
        require(type(args[0]) is int and args[0] in mail.MAIL_ETYPES and len(eid) == 32
                and eid.isascii() and eid.isalnum(), 'invalid_email', mail.ERR_EMAIL_EID_INVALID)
        message = await mail._store_call(session.app, emails.get_email, mail.owner_key(seen.character), eid)
        require(message is not None, 'missing_email', mail.ERR_EMAIL_EID_INVALID)
    notices, letters = [], []
    fingerprint = sha256(encode_args([name, *args]).SerializeToString()).digest()
    frame = getattr(session, 'frame_number', 0)
    identity = getattr(session, 'session_id', None)
    op = 'b3story.' + (f'{identity}.{frame}' if identity and frame else uuid4().hex)

    def change(state):
        try:
            plan = apply(state, world.tw, seen, name, args, local=local, message=message)
        except FieldError as exc:
            raise Rejected('inventory_unavailable', trade.ERR_BAG_TOO_FULL) from exc
        except (TableError, day_play.Unsupported, p9_jianghu.Rejected, mail.MailError, OutfitError) as exc:
            raise Rejected(getattr(exc, 'reason', 'unsupported_rule')) from exc
        notices.extend(plan.messages)
        letters.extend(plan.letters)
        return fingerprint

    def extra(db, entity, saved):
        if message:
            row = db.execute('SELECT etype,template_no,source FROM character_emails '
                             'WHERE character_id=? AND eid=? AND deleted=0 AND '
                             '(expire_at<=0 OR expire_at>?)',
                             (mail.owner_key(entity), message['eid'], int(time.time()))).fetchone()
            require(row and tuple(row) == (message['etype'], message['template_no'], message['source']),
                    'stale_mail', mail.ERR_EMAIL_EID_INVALID)
        for fields in letters:
            piaomiaolu.post_mail(db, fields)

    receipt = await world.change_locked(player, op, change, extra_commit=extra)
    require(receipt.result == fingerprint, 'frame_reused')
    if name == READ:
        local.pop('reader', None)
    if name == 'rpc_xiayi_select_clue':
        local.get('issued', {}).pop(_text(args[1]), None)
    await trade.deliver(session, player, [receipt], notices)
    for fields in letters:
        await piaomiaolu.announce_mail(world, session, fields)


async def request(session, name, args):
    if name in (VOTE, OPTIONS, REQUEST, CONFIRM):
        return await team_request(session, name, args)
    world = session.app.world
    async with trade.actor(session) as player:
        if player is None:
            return
        try:
            local = _local(player)
            body, props = player.actor.body, player.actor.properties
            seen = p9_jianghu.Observed(body.spaceno, body.position, int(time.time()), session.char.id)
            if name == QUERY:
                npc = args[0]
                require(positive(npc) and npc in world.tw.rows['npc_token_map'], 'unknown_npc', 219082)
                history = props.snapshot_root(LOCAL, View.STORE).get('history', {}) if props.has_root(LOCAL) else {}
                reply = _event('rpc_npc_chat_back', 2, npc_no=npc, dialog_ts=history.get(npc, {}))
                return await trade.deliver(session, player, [], [reply])
            require(not player.combat.dead, 'unavailable')
            if name == 'rpc_finish_template_photo_task':
                from . import tasks
                entries = props.snapshot_root(chapter.TASKS, View.OWNER)
                tid = entries.get(chapter.CURRENT)
                reason = await tasks.submit_objective_locked(
                    world, player, 'finish_task_task_photo', tid, entries.get(tid))
                require(not reason, reason)
                return
            if name == 'zhuxian_jieyu_leave':
                config = world.tw.get('zhuxian_jieyu', 1)
                inst = world.dungeons.instance_for_player(player) if world.dungeons else None
                require(inst and inst.spaceno == seen.scene and seen.scene in (
                    config['rescue_instance'], config['stop_instance']), 'not_jieyu')
                await world.dungeons._leave_instance_locked(player, inst, reason='zhuxian_jieyu_leave')
                world.dungeons._schedule_maintenance(inst)
                return
            if (name.startswith(('rpc_bigjianghu_', 'rpc_qiyu_miehuo_')) or name in (
                    'npc_pause_patrol', 'npc_restart_patrol', 'rpc_npc_collide_by_no', 'try_get_npc_mapping',
                    'rpc_stop_prologue', 'rpc_storyline_event', 'zhuxian_jieyu_start_collect')):
                seen = _witness(world, player)
                reply = _world_event(world, player, seen, local, name, args)
                if reply:
                    await trade.deliver(session, player, [], [reply])
                return
            return await _save(world, player, seen, name, args, local)
        except (trade.Refused, p9_jianghu.Rejected, TableError) as exc:
            session.app.gaps.record('jianghu', name, getattr(exc, 'reason', 'refused'), session=session)
            reply = _failure(name, args, getattr(exc, 'code', p9_jianghu.INVALID))
            if reply:
                await trade.deliver(session, player, [], [reply])
