"""TW 63.1.1.79 NPC gift, collection and threshold letters. server-only draft.

npc_favor_service:129/143/148/163 and imp_npc_favor:9/14 send (id|No,
stuff_id,count), return (e_c,{id|No,stuff_no,delta_v}). npc_send_float:147
uses an exact stack. npc_send_gift:321 filters npc_value/is_npc_gift.
avatar/npc_favor:24/40/47/161/180/209/224/230/309 defines the pattern
override, absolute item/day clamps and favor calculation. npc_favor_service:
438/446/450 keys first encounters by collection_npcs.pattern_id; the separate
npc_collection_service:28/32/48/77 reads type-indexed gallery entries.
avatar/npc_favor_mail:21/135 and npc_emails provide the letter keys and body.

SERVER_DRAFT_POLICY: apply configured item delta or npc_value times common
coefficient per item, truncate once then clamp. Reject identical consecutive
gifts in the same second (there is no client nonce). Mail on first crossing
of each range, up to send_email_limit per game day; no guessed online-time
unit. Existing transactional SYS_EMAIL inbox carries the actual NPC sender,
body and attachments. The separate npc_favor_mail_data root is persistent
but has no owner flag. Keep the private mailbox in storage only.
"""
from copy import deepcopy
import math

from hjyy.sync.live import INSTANCE_ID
from hjyy.sync.p9_jianghu import FAVOR, JOURNAL, LETTERS, WORLD
from . import day_play, equip_growth, mail
from .chapter_rules import NPC_RADIUS
from .p9_jianghu import GIFTS, QUERIES, Rejected, require
from .tables import positive, position
from .task_items import NORMAL_BAG, NormalItems

TABLES = ('npcs_template', 'npc_favor', 'npc_favor_setting', 'npc_emails')
# TW common/errcode.py: ERR_NPC_NO_FAVOR, ERR_NPC_FAVOR_{MAX,MIN,LIMIT_DAY,LIMIT_ITEM}
NO_FAVOR, MAX, MIN, DAY, ITEM = 33004, 219007, 219008, 219009, 219010


def local_npcs(tw, seen):
    """The No form is used by LocalNpcManager. Never accept a remote or conditional spawn."""
    return {row['npc_no'] for row in tw.rows.get(f'spaces.s{seen.scene}.npc', {}).values()
            if positive(row.get('npc_no')) and row.get('is_loaded') == 1
            and not any(k in row for k in ('task_no', 'task_conditions', 'show_condition', 'hide_condition'))
            and position(row.get('position')) and math.dist(seen.xyz, row['position']) <= NPC_RADIUS}


def _local(tw, seen, npc):
    return npc in local_npcs(tw, seen)


def collect(data, tw, seen, pattern):
    require(tw, ('collection_npcs',))
    if not positive(pattern) or pattern not in tw.rows['collection_npcs']:
        raise Rejected('invalid_collection_pattern')
    rule = tw.get('collection_npcs', pattern)
    if rule.get('pattern_id') != pattern:
        raise Rejected('invalid_collection_pattern')
    numbers = set(seen.nearby().values()) | local_npcs(tw, seen)
    if not any(tw.rows['npcs'].get(n, {}).get('pattern_id') == pattern for n in numbers):
        raise Rejected('pattern_not_present')
    data.setdefault(FAVOR, {}).setdefault('collection', {}).setdefault(pattern, seen.now)


def opened(data, tw, seen):
    require(tw, ('collection_npcs',))
    owner = data.setdefault(FAVOR, {})
    owner['collection_ui_ts'] = max(seen.now, owner.get('collection_ui_ts', 0))


def index_mail(data, tw, template, timestamp):
    """Trusted delivery only. A gallery row and a favor letter are distinct IDs."""
    for number, row in tw.rows.get('npc_mail_collection', {}).items():
        if row.get('npc_mail_no') == template and positive(row.get('belong_to')):
            gallery = data.setdefault(JOURNAL, {}).setdefault('mail_collection', {})
            gallery.setdefault(row['belong_to'], {}).setdefault(number, timestamp)


def query(data, name, args):
    gallery = data.get(JOURNAL, {}).get('mail_collection', {})
    if name == QUERIES[0]:
        result = dict(local={}, database={'mail': gallery} if gallery else {})
        event, no = 6, 0
    else:
        raw, fields = args
        # npc_collection_service:28 sends str(npc_no) and [collection_type].
        if (type(raw) not in (str, bytes) or not 1 <= len(raw) <= 10 or not raw.isascii()
                or not raw.isdigit() or not positive(int(raw))
                or type(fields) not in (list, tuple) or len(fields) != 1
                or fields[0] not in ('mail', b'mail')):
            raise Rejected('unsupported_gallery_query')
        event, no = 4, int(raw)
        result = {'mail': gallery.get(no, {})}
    return 'rpc_npc_collect_do_event', dict(event=event, npc_no=no, data=result)


def _refresh(owner, tw, now):
    last = owner.get('ts_refresh_day', 0)
    if last and now < last:
        raise Rejected('gift_clock_regression')
    if not last or day_play.game_day(tw, now) != day_play.game_day(tw, last):
        for entry in owner.get('favors', {}).values():
            entry['abs_day'] = 0
            for stack in entry.get('like_items', {}).values():
                stack['abs_day'] = 0
            if 'common_item' in entry:
                entry['common_item']['abs_day'] = 0
        owner['ts_refresh_day'] = now


def _delta(rule, favor, item, count):
    no = item['no']
    if not (item.get('npc_value') or item.get('is_npc_gift')):
        raise Rejected('not_npc_gift')
    match = next((v for v in rule.get('give_like_value', ()) if v[0] == no), None)
    if match:
        # has_reached_item_limit:180 reads the LAST field. Template 38
        # has four fields and a zero last-field limit, unlike NPC 8001.
        rate, bound = match[1], match[-1]
        stack = favor.setdefault('like_items', {}).setdefault(no, {})
    else:
        if not rule.get('give_common_like_value') or not item.get('npc_value'):
            raise Rejected('unknown_gift_value', NO_FAVOR)
        rate, bound = rule['give_common_like_value']
        rate *= item['npc_value']
        stack = favor.setdefault('common_item', {})
    raw = int(count * rate)
    if not raw:
        raise Rejected('no_gift_effect')
    left = int(rule.get('like_value_max', abs(raw))) - favor.get('abs_day', 0)
    if left <= 0:
        raise Rejected('daily_favor_limit', DAY)
    available = int(bound) - stack.get('abs_day', 0)
    if available <= 0:
        raise Rejected('item_favor_limit', ITEM)
    amount = min(abs(raw), left, available)
    return stack, amount if raw > 0 else -amount


def _letters(plan, tw, seen, pattern, rule, setting, old, new):
    ranges, templates = rule.get('like_range', ()), rule.get('like_email', ())
    if len(ranges) != len(templates):
        raise Rejected('inconsistent_letter_ranges')
    sent = plan.data.get(LETTERS, {}).get('like_mail', {}).get(pattern, {})
    day = day_play.game_day(tw, seen.now)
    today = sum(day_play.game_day(tw, timestamp) == day for timestamp in sent.values())
    checkpoints = [(low, high, no) for (low, high), no in zip(ranges, templates)]
    # npc_extra_email[38] is independent of the normal favor rank. Its
    # three rows of NPC mail are actual item-bearing threshold rewards.
    if pattern in tw.rows.get('npc_extra_email', {}):
        extra = tw.get('npc_extra_email', pattern)
        checkpoints.extend((mark, mark, no) for mark, no in
                           zip(extra['need_like_value'], extra['npc_email_id'], strict=True))
    for low, high, no in checkpoints:
        if not positive(no) or no in sent or today >= setting['send_email_limit']:
            continue
        if not (old < low <= new and low > 0 or old > high >= new and high < 0):
            continue
        _deliver(plan, tw, seen, pattern, no, 'threshold')
        sent = plan.data.setdefault(LETTERS, {}).setdefault('like_mail', {}).setdefault(pattern, {})
        sent[no] = seen.now
        today += 1


def _deliver(plan, tw, seen, pattern, no, business_key):
    row = tw.get('npc_emails', no)
    if (row.get('mail_type') != 1 or not row.get('title') or not row.get('content')
            or any(row.get(k) for k in ('reward_no_list', 'task_no', 'task_sequence_no',
                                        'delay_time', 'sender_player', 'force_open'))):
        raise Rejected('unsupported_favor_letter')
    sender = tw.get('npcs', row['sender_npc'])['npc_name']
    fields = mail.prepare_record(
        tw, seen.character, title=row['title'], content=row['content'], sender=sender,
        sender_npc=row['sender_npc'], template_no=no, reward={'stuffs': row.get('reward_list', ())},
        expire_days=row.get('remind_day', mail.EMAIL_DEFAULT_REMIND_DAY), source='npc_favor',
        idempotency_key=f'favor:{mail.owner_key(seen.character)}:{pattern}:{no}:{business_key}', now=seen.now)
    plan.letters.append(fields)
    index_mail(plan.data, tw, no, seen.now)
    archive = plan.data.setdefault(LETTERS, {}).setdefault('npc_mail_box', {}).setdefault(pattern, {})
    # FavorMailItem.has_mail/replace_mail:70/76 refresh the date of an existing template.
    for entry in archive.values():
        if entry['info'].get('npc_email_num') == no:
            entry['etime'] = seen.now
            break
    else:
        eid = fields['eid']
        archive[eid] = dict(eid=eid, sender=sender, title=row['title'], content=row['content'],
                            etime=seen.now, is_own_mail=0,
                            info=dict(sender_npc=row['sender_npc'], npc_email_num=no))


def gift(plan, tw, seen, name, target, stuff_id, count):
    require(tw, TABLES)
    data = plan.data
    if name == GIFTS[0]:
        wire, npc = target, seen.target(target)
    else:
        if not positive(target):
            raise Rejected('invalid_npc')
        npc = target
        wire = next((key for key, no in seen.nearby().items() if no == npc), None)
        if wire is None and not _local(tw, seen, npc):
            raise Rejected('unavailable_npc')
    record = tw.get('npcs', npc)
    pattern = record.get('pattern_id')
    if not positive(pattern) or pattern not in tw.rows['npcs_template']:
        raise Rejected('no_favor', NO_FAVOR)
    template = tw.get('npcs_template', pattern)
    rule = {**template, **{k: v for k, v in record.items() if k != 'like_value_max'}}
    if rule.get('judge_like_param') or rule.get('like_like_param', 1) <= 0:
        raise Rejected('requires_character_evaluation', NO_FAVOR)
    key = equip_growth._key_of(stuff_id)
    bag = data.get(NORMAL_BAG, {})
    if (not positive(count) or not key or not INSTANCE_ID.fullmatch(key)
            or key not in bag or count > bag[key]['wrap_count']):
        raise Rejected('invalid_gift_stack')
    stack = bag[key]
    number = stack['No']
    item = tw.get('stuff_items', number)
    if item.get('level_min', 1) > data['base']['level'] or item.get('rebirth_level'):
        raise Rejected('gift_level')
    fingerprint = dict(key=key, pattern=pattern, count=count, ts=seen.now)
    if data.get(JOURNAL, {}).get('last_gift') == fingerprint:
        raise Rejected('duplicate_gift')
    owner = data.setdefault(FAVOR, {})
    _refresh(owner, tw, seen.now)
    value = owner.setdefault('favors', {}).setdefault(pattern, {})
    account, delta = _delta(rule, value, item, count)
    setting = tw.get('npc_favor_setting', 1)
    old = value.get('favor', 0)
    scale = rule.get('like_like_param', 1)
    floor, ceiling = setting['ending_of_hate'], setting['ending_of_love']
    new = min(math.floor(ceiling / scale), max(math.ceil(floor / scale), old + delta))
    if new == old:
        raise Rejected('absolute_favor_limit', MAX if delta > 0 else MIN)
    if not any(entry['min'] <= int(new * scale) <= entry['max'] for entry in tw.rows['npc_favor'].values()):
        raise Rejected('unknown_favor_band')
    delta = new - old
    _letters(plan, tw, seen, pattern, rule, setting, int(old * scale), int(new * scale))
    value['favor'] = new
    for counter in (account, value):
        counter['abs_day'] = counter.get('abs_day', 0) + abs(delta)
    stack['wrap_count'] -= count
    if not stack['wrap_count']:
        del bag[key]
    NormalItems.load(tw).validate({'normal_stuffs_data': day_play._without_bind(bag)})
    data.setdefault(JOURNAL, {})['last_gift'] = fingerprint
    header = {'id': wire} if name == GIFTS[0] else {'No': npc}
    plan.messages.append((name, 0, {**header, 'stuff_no': number, 'delta_v': delta}))
    return wire, npc, number

def preference(plan, tw, seen, rng, wire, stuff_id, count):
    """npc_send_gift:550, npc_send_float:229, world_common_service:714.

    SERVER_DRAFT_POLICY: one eligible event per item, reject the entire
    batch if a limit, incompatible effect, or insufficient stack intervenes.
    A preference gift does not also earn ordinary favor.
    """
    from . import p9_jianghu_world as events
    npc = seen.target(wire)
    key = equip_growth._key_of(stuff_id)
    bag = plan.data.get(NORMAL_BAG, {})
    if (not key or not INSTANCE_ID.fullmatch(key) or not positive(count)
            or key not in bag or count > bag[key]['wrap_count']):
        raise Rejected('invalid_gift_stack')
    stack = bag[key]
    number = stack['No']
    if number not in tw.get('npcs', npc).get('preference_items', ()):
        raise Rejected('unsupported_preference_item')
    fingerprint = dict(key=key, pattern=-npc, count=count, ts=seen.now)
    if plan.data.get(JOURNAL, {}).get('last_gift') == fingerprint:
        raise Rejected('duplicate_gift')
    def balances():
        return (plan.data.get(WORLD, {}).get('attr', {}),
                plan.data.get(JOURNAL, {}).get('npc_attributes', {}))
    for _ in range(count):
        before, offset = deepcopy(balances()), len(plan.messages)
        if not events.trigger(plan, tw, seen, 'npc_gift', (wire, npc, number), rng):
            raise Rejected('no_gift_process')
        # Trigger 69 -> process 219 -> function 162 plays the actual
        # limit dialogue without a transfer. Do not consume this item.
        if before == balances():
            raise Rejected('no_gift_process', feedback=plan.messages[offset:])
    stack['wrap_count'] -= count
    if not stack['wrap_count']:
        del bag[key]
    plan.data.setdefault(JOURNAL, {})['last_gift'] = fingerprint

# email_send._send_email_final:774 and email_service:697/714/727. The
# compose RPC contains ONLY pattern_no. A later optional save request
# contains the locally held item (etype=5, eid=etime, info.sender_pattern).
# npc_collection_mail:91/163 deletes by pattern and eid. NPC letters
# delivered by the server never become removable player-authored letters.
# SERVER_DRAFT_POLICY: require prior collection and an actual reply band.
# The daily attempt is spent even on a failed probability roll. Five seconds
# of clock tolerance link the private note to the previous send notification.
SEND = 'npc_mail_send'
SAVE = 'rpc_add_npc_favor_mail'
DELETE = 'rpc_del_npc_favor_mail'


def correspond(plan, tw, seen, rng, pattern):
    require(tw, (*TABLES, 'collection_npcs'))
    owner = plan.data.get(FAVOR, {})
    if (not positive(pattern) or pattern not in owner.get('collection', {})
            or pattern not in tw.rows['collection_npcs']):
        raise Rejected('uncollected_correspondent')
    rule = tw.get('npcs_template', pattern)
    favor = owner.get('favors', {}).get(pattern, {}).get('favor', 0)
    if rule.get('judge_like_param'):
        raise Rejected('requires_character_evaluation')
    value = int(favor * rule.get('like_like_param', 1))
    index = next((i for i, (low, high) in enumerate(rule.get('like_range', ()))
                  if low <= value < high), None)
    fields = ('like_reply_rate', 'like_reply_daily_max', 'like_reply_email')
    if index is None or any(index >= len(rule.get(k, ())) for k in fields):
        raise Rejected('no_reply_band')
    rate, limit, pool = (rule[k][index] for k in fields)
    if not pool or not 0 <= rate <= 1 or not positive(limit):
        raise Rejected('no_reply_rule')
    letters = plan.data.setdefault(LETTERS, {})
    stamp = letters.get('ts_refresh', 0)
    today = day_play.game_day(tw, seen.now)
    if stamp > seen.now:
        raise Rejected('mail_clock_regression')
    if not stamp or day_play.game_day(tw, stamp) != today:
        letters['ts_refresh'] = seen.now
        letters['like_reply'] = {'counts': {}}
    counts = letters.setdefault('like_reply', {}).setdefault('counts', {})
    if counts.get(pattern, 0) >= limit:
        raise Rejected('daily_reply_limit')
    counts[pattern] = counts.get(pattern, 0) + 1
    plan.data.setdefault(JOURNAL, {}).setdefault('outgoing', {})[pattern] = seen.now
    if rng.random() < rate:
        no = rng.choice(pool)
        _deliver(plan, tw, seen, pattern, no, f'reply:{today}:{counts[pattern]}')


def _text(value):
    if type(value) is bytes:
        try:
            value = value.decode('utf-8')
        except UnicodeDecodeError:
            return ''
    return value if type(value) is str else ''


def save_outgoing(plan, tw, seen, item):
    if type(item) is not dict or item.get('etype') != mail.NPC_EMAIL or type(item.get('info')) is not dict:
        raise Rejected('invalid_outgoing_letter')
    pattern = item['info'].get('sender_pattern')
    eid = item.get('eid')
    text = _text(item.get('content'))
    if (set(item['info']) != {'sender_pattern'} or not positive(pattern)
            or pattern not in plan.data.get(FAVOR, {}).get('collection', {})
            or pattern not in tw.rows.get('collection_npcs', {}) or not positive(eid)
            or type(item.get('etime')) is not int or item['etime'] != eid or not 1 <= len(text) <= 50
            or not text.strip() or any(ord(ch) < 32 for ch in text)):
        raise Rejected('invalid_outgoing_letter')
    pending = plan.data.get(JOURNAL, {}).get('outgoing', {})
    archive = plan.data.setdefault(LETTERS, {}).setdefault('npc_mail_box', {}).setdefault(pattern, {})
    if (pattern not in pending or abs(eid - pending[pattern]) > 5
            or str(eid) in archive or seen.now < pending[pattern]):
        raise Rejected('missing_outgoing_notice')
    archive[str(eid)] = dict(eid=str(eid), etime=eid, title='', content=text,
                             is_own_mail=1, info=dict(sender_npc=pattern))
    del pending[pattern]
    plan.messages.append((SAVE + '_back', 0))


def delete_outgoing(plan, pattern, raw_id):
    if not positive(pattern):
        raise Rejected('invalid_correspondent')
    mail_id = str(raw_id) if positive(raw_id) else _text(raw_id)
    archive = plan.data.get(LETTERS, {}).get('npc_mail_box', {}).get(pattern, {})
    item = archive.get(mail_id)
    if not item or item.get('is_own_mail') != 1 or item['info']['sender_npc'] != pattern:
        raise Rejected('not_owned_correspondence')
    del archive[mail_id]
    plan.messages.append((DELETE + '_back', 0))
