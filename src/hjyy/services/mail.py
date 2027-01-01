"""Wave 2B mail service on the TW 63.1.1.79 RPC contract (server-only draft).

Client contract evidence (TW archive `63.1.1.79`):
- `hexm/common/consts/email_consts.py` (PULL_EMAIL_NUM_LIMIT=50, EMAIL_NUM_DELETE_OR_GET=50,
  MEMORY_CACHE_EMAIL_NUM_LIMIT=300, EMAIL_DEFAULT_EXPIRE_TS=2592000, etype 1/2/3/4/5).
- `hexm/common/errcode.py` (16001..16010).
- `hexm/client/net/entities/avatar_members/imp_email.py:14,22,28,41,47,54,64,80,89`
  and `hexm/client/service/emails/email_service.py` (C2S signatures and callbacks).
- `hexm/common/property_define/avatar/emails.py` (EmailItem.DEFAULTS, has_reward,
  has_receive_reward reading `info.get('is_re', True)`, EmailBagEx.set_unread_num and get_emails_by_etype
  support inbox types 1/2/3 only, so callbacks that
  touch the cache only receive e_c=0 for etype 1/2/3).
- `hexm/common/reward_pack/reward_pack.py` (`SIMPLE_KEYS`, `DICT_KEYS` containing
  `'stuffs'`/`'tokens'`, `_dict2bivector`/`_bivector2dict` pair-list encoding).
- `hexm/common/consts/money_consts.py` (0=TYPE_DIAMOND, 2=TYPE_SILVER, 3=TYPE_GOLD,
  101=TYPE_TOKEN_COMMON, 2000=TYPE_BIND_DIMOND). The operator mail whitelist remains
  restricted. Catalog rewards can also carry TYPE_BLACK_COIN=1 and festival
  currencies (money_consts.is_festival_coin:146, util.get_money_by_type:269).
- TW 63.1.1.79 common/misc.py:43, avatar/stuffs.py:542: a bound item number
  must survive the RewardPack, JSON and claim intact. Split only on grant.
"""
import asyncio
from collections.abc import Mapping
import copy
import json
import sqlite3
import time
from uuid import uuid4

from hjyy.storage import emails as store
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.schema import View
from hjyy.sync.p10_inventory import FORMATION
from . import diamonds as diamond_service, equipment, level_cap, money_exchange, tw_export
from .diamonds import DiamondItems
from .movement import movement_delivery
from .task_items import NormalItems, TaskItems
from .item_routing import GRANT_BAGS, destination

# email_consts.py
TRAN_EMAIL = 1
GUILD_EMAIL = 2
SYS_EMAIL = 3
SEND_EMAIL = 4
NPC_EMAIL = 5
INBOX_ETYPES = (TRAN_EMAIL, GUILD_EMAIL, SYS_EMAIL)
MAIL_ETYPES = (TRAN_EMAIL, GUILD_EMAIL, SYS_EMAIL, NPC_EMAIL)
PULL_EMAIL_NUM_LIMIT = 50
EMAIL_NUM_DELETE_OR_GET = 50
MEMORY_CACHE_EMAIL_NUM_LIMIT = 300
EMAIL_DEFAULT_EXPIRE_TS = 2592000
EMAIL_DEFAULT_REMIND_DAY = 30
ONE_DAY_SECOND = 86400

# errcode.py
ERR_OK = 0
ERR_EMAIL_PULL_FAILED = 16001
ERR_EMAIL_EID_INVALID = 16002
ERR_EMAIL_RECEIVE_AGAIN = 16003
ERR_EMAIL_NO_REWARD = 16004
ERR_EMAIL_SET_READ_FAILED = 16005
ERR_EMAIL_DELETE_FAILED = 16006
ERR_EMAIL_RECEIVE_REWARD_FAILED = 16007
ERR_EMAIL_NO_PULL = 16008
ERR_EMAIL_REWARD_NOT_RECEIVE = 16009
ERR_EMAIL_INDEX = 16010
# TW email_service.receive_email_reward_back:595 maps only this error
# to BAG_FULL_TIP_ID (112019), even for equipment. 16007 shows 116051.
ERR_BAG_NORMAL_FULL = 112051

DEFAULT_SENDER = '系统管理员'
DEFAULT_SENDER_NPC = 8007
# money_consts.py:211–247. Explicit attribute declarations take precedence
# over the client's generic festival predicate. Unsupported roots fail closed.
_DECLARED, FESTIVAL_TOKENS = tw_export.wallet_catalog()
BASE_WALLETS = {n: field for n, field in _DECLARED.items()
                if field in CATALOG.children['base'].children
                and CATALOG.children['base'].children[field].kind is int}
TOKEN_FIELDS = {k: money_exchange.WALLETS[k] for k in (0, 2, 3, 101, 2000)}
# Keep older operator requests readable. The persisted RewardPack uses numeric
# keys, and "festival_coins" alone cannot identify a particular token.
_TOKEN_NAMES = {v: k for k, v in TOKEN_FIELDS.items() if v != 'festival_coins'}
_TOKEN_NAMES['free_diamond'] = 2000
INT64_MAX = (1 << 63) - 1
# RewardPack:88 also declares e.g. richang_exp and special_stuffs. We have
# no grant path for those. A partial inbox preview is never a claim contract.
_REWARD_FIELDS = frozenset(('exp', 'tokens', 'stuffs'))
# RewardPack.DICT_KEYS:91, add_direct_character_exp:505, add_reward:1041.
_CHARACTER = 'dir_character_exps'
_TASK_FIELDS = _REWARD_FIELDS | {_CHARACTER}
# Rows written straight into character_emails (offline GM, external tools) never pass
# send_mail_detail, so each loaded inbox is re-read for new rows on this interval.
INBOX_WATCH_SECONDS = 5.0


class MailError(ValueError):
    """Invalid mail input or reward template; never writes anything."""


def _int_or(value, fallback):
    return value if type(value) is int else fallback


def _integer(value, label):
    if type(value) is bool or not isinstance(value, int):
        raise MailError(f'{label} must be an integer')
    return int(value)


def _text(value, label, *, allow_bytes=True):
    if allow_bytes and type(value) is bytes:
        try:
            value = value.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise MailError(f'{label} must be utf-8 text') from exc
    if type(value) is not str:
        raise MailError(f'{label} must be text')
    return value


def owner_key(character_id):
    """Canonical character_id TEXT (hex of the 12-byte ObjectId) in character_emails."""
    if isinstance(character_id, bytes):
        if len(character_id) != 12:
            raise MailError('character_id must be a 12-byte id')
        return character_id.hex()
    text = _text(character_id, 'character_id', allow_bytes=False).strip()
    if len(text) == 24:
        try:
            return bytes.fromhex(text).hex()
        except ValueError as exc:
            raise MailError('character_id hex is invalid') from exc
    if len(text) == 16:
        import base64
        try:
            raw = base64.b64decode(text.encode('ascii'), validate=True)
        except Exception:
            raw = None
        if raw is not None and len(raw) == 12:
            return raw.hex()
    if text:
        return text
    raise MailError('character_id must not be empty')


def _merge_pairs(raw, label, *, allowed_keys=None):
    """Normalize dict / [(k, v), ...] into sorted positive {int: int}."""
    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        items = list(raw.items())
    elif isinstance(raw, (list, tuple)):
        items = []
        for entry in raw:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                raise MailError(f'{label} entries must be (key, value) pairs')
            items.append((entry[0], entry[1]))
    else:
        raise MailError(f'{label} must be a mapping or bivector list')
    merged = {}
    for key, value in items:
        if type(key) is str and label == 'tokens':
            if key not in _TOKEN_NAMES:
                raise MailError(f'unsupported token key {key!r}')
            key = _TOKEN_NAMES[key]
        key = _integer(key, f'{label} key')
        value = _integer(value, f'{label} count')
        if value <= 0:
            # RewardPack._dict2bivector skips falsy values; never emit v <= 0.
            continue
        # money_consts.TYPE_DIAMOND is 0; item template numbers are >= 1.
        min_key = 0 if label == 'tokens' else 1
        if key < min_key:
            raise MailError(f'{label} key must be >= {min_key}')
        if allowed_keys is not None and key not in allowed_keys:
            raise MailError(f'unsupported token type {key}')
        total = merged.get(key, 0) + value
        if total > INT64_MAX:
            raise MailError(f'{label} amount overflow')
        merged[key] = total
    return merged


def _bags(tw):
    from .tw_data import generation_index
    return generation_index(tw, 'mail.bags', None,
                   lambda: (NormalItems.load(tw), DiamondItems.load(tw), TaskItems.load(tw)))


def split_item(tw, number):
    from . import day_play
    try:
        return day_play.split_bound(number, tw)
    except day_play.Unsupported as exc:
        raise MailError('invalid binding') from exc


def item_kind(tw, number):
    """Resolve a real item template in the locked TW tables; raise MailError if unknown."""
    number = _integer(number, 'item number')
    if number <= 0:
        raise MailError('item number must be positive')
    number, _ = split_item(tw, number)
    normal, diamond, task = _bags(tw)
    rows = tw.rows
    if number in rows.get('stuff_items', {}):
        if diamond_service.is_diamond(tw, number):
            diamond._template(number)
            return 'diamond'
        normal._template(number)
        if rows['stuff_item_no_to_type'].get(number, {}).get('stuff_type') == 3147:
            from .p10_inventory import FormationItems
            FormationItems.load(tw)._template(number)
            return FORMATION
        from . import p10_shenbing as artifact
        root = artifact.bag_for(tw, number)
        if root:
            row = rows['stuff_items'][number]
            if (row.get('is_shenbing_equip') or row.get('lsy_kind')
                    or number == tw.get('shenbing_misc', 1)['shenbing_tayin_item']):
                raise MailError('missing rolled artifact data')
            return root
        root = destination(tw, number)
        return 'normal' if root == normal.bag else root
    if number in rows.get('task_stuffs', {}):
        task._template(number)
        return 'task'
    if number in rows.get('equips', {}):
        row = equipment._template(tw, number)
        equipment._attributes(row)
        return 'equip'
    raise MailError(f'unknown item template {number} in locked TW tables')


def normalize_reward(tw, reward, *, catalog_tokens=False):
    """Validate reward against locked tables; return canonical JSON-ready dict."""
    if reward is None:
        return {}
    if not isinstance(reward, Mapping) or reward.keys() - _REWARD_FIELDS:
        raise MailError('unsupported reward component')
    exp_raw = reward.get('exp', 0)
    exp = 0 if exp_raw is None else _integer(exp_raw, 'exp')
    # level_cap.grant_exp_capped accepts only positive signed 32-bit grants.
    if not 0 <= exp < 2**31:
        raise MailError('exp must be non-negative and within int32')
    tokens = _merge_pairs(reward.get('tokens'), 'tokens',
                          allowed_keys=None if catalog_tokens else TOKEN_FIELDS)
    if catalog_tokens:
        for token in tokens:
            _token_field(tw, token)
    stuffs = _merge_pairs(reward.get('stuffs'), 'stuffs')
    for no in stuffs:
        item_kind(tw, no)
    out = {}
    if exp > 0:
        out['exp'] = exp
    if tokens:
        out['tokens'] = [[k, tokens[k]] for k in sorted(tokens)]
    if stuffs:
        out['stuffs'] = [[k, stuffs[k]] for k in sorted(stuffs)]
    return out


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise MailError('duplicate reward field')
    return result


def normalize_stored_reward(row):
    """Validate the complete persisted attachment before attempting any grant."""
    if row['reward_json'] is None:
        return None
    reward = json.loads(row['reward_json'], object_pairs_hook=_unique_fields)
    if not isinstance(reward, dict):
        raise MailError('invalid stored reward')
    # Only this return path validates and restores the original item instances.
    if 'source' in row.keys() and row['source'] == 'p12_guild_bank':
        if reward.keys() != {'lots', 'stuffs'}:
            raise MailError('invalid guild return')
        del reward['lots']
    task = 'source' in row.keys() and row['source'] == 'task_finish'
    if reward.keys() - (_TASK_FIELDS if task else _REWARD_FIELDS):
        raise MailError('unsupported stored reward component')
    if 'exp' in reward and not 0 < _integer(reward['exp'], 'exp') < 2**31:
        raise MailError('invalid stored experience')
    for key in ('tokens', 'stuffs', _CHARACTER):
        if key not in reward:
            continue
        pairs = reward[key]
        if not isinstance(pairs, list) or not pairs or any(
                not isinstance(pair, list) or len(pair) != 2 or type(pair[0]) is not int
                or type(pair[1]) is not int or pair[1] <= 0 for pair in pairs):
            raise MailError('invalid stored reward pairs')
        reward[key] = [[k, v] for k, v in sorted(_merge_pairs(pairs, key).items())]
    return reward


def reward_to_wire(reward):
    """RewardPack wire dict: scalars direct, tokens/stuffs as bivector tuples [(k, v), ...]."""
    if not reward:
        return None
    wire = {}
    exp = reward.get('exp', 0)
    if type(exp) is int and exp > 0:
        wire['exp'] = exp
    for field in ('tokens', 'stuffs', _CHARACTER):
        pairs = _merge_pairs(reward.get(field), field)
        if pairs:
            wire[field] = sorted(pairs.items())
    return wire or None


def reward_pack_data(reward):
    """Inverse of RewardPack.unserialize: {exp, tokens: {...}, stuffs: {...}} dicts."""
    if not reward:
        return {}
    out = {}
    if reward.get('exp', 0) > 0:
        out['exp'] = int(reward['exp'])
    for key in ('tokens', 'stuffs', _CHARACTER):
        pairs = reward.get(key) or []
        d = {int(k): int(v) for k, v in pairs if int(v) > 0}
        if d:
            out[key] = d
    return out


def serialize_email(row, character_id=None):
    """Build the exact `em` dict consumed by reward_pack.unserialize_email + EmailItem."""
    reward_json = row.get('reward_json') if isinstance(row, Mapping) else row['reward_json']
    reward = store.reward_of({'reward_json': reward_json}) if reward_json else None
    claimed = bool(row['is_claimed'])
    info = {'sender_npc': int(row['sender_npc'])}
    # TW character_property_info.py:882 and email_service.py:318 look up
    # sys_emails through info.sysid. Only this source is known to use that
    # table: dungeon template_no, for example, belongs to fuben_emails.
    source = row['source'] if 'source' in row.keys() else None
    content = str(row['content'])
    if (source == 'trade' and row['etype'] == TRAN_EMAIL and row['template_no'] in (1, 2)
            and content.startswith('{')):
        # TW email_trade_list._get_content:38 otherwise defaults to item
        # 301001 and zero. Legacy plain text stays readable as-is.
        try:
            sale = json.loads(content)
        except (ValueError, RecursionError):
            sale = {}
        keys = ('stuff_no', 'stuff_num', 'price', 'price_type')
        if (isinstance(sale.get('content'), str)
                and all(type(sale.get(k)) is int for k in keys)):
            content = sale['content']
            info.update(tran_num=row['template_no'], **{k: sale[k] for k in keys})
    if source == 'diamond_new_prop_unlock' and int(row['etype']) == SYS_EMAIL:
        info['sysid'] = int(row['template_no'])
    elif source in ('npc_favor', 'guild_force', 'p11_arena_season'):
        # email_service.get_email_dict:697 and npc_collection_mail.update:91.
        info['npc_email_num'] = int(row['template_no'])
    wire_reward = reward_to_wire(reward)
    if wire_reward:
        info['is_re'] = claimed
        info['reward'] = wire_reward
    owner = row['character_id'] if character_id is None else character_id
    if isinstance(owner, bytes):
        owner = owner.hex()
    return {
        'eid': str(row['eid']),
        'No': int(row['template_no']),
        'etype': int(row['etype']),
        'sender': str(row['sender']),
        'receiver': str(owner),
        'etime': int(row['created_at']),
        'expire_ts': int(row['expire_at']),
        'title': str(row['title']),
        'content': content,
        'is_read': bool(row['is_read']),
        'is_favorites': False,
        'info': info,
    }


async def _store_call(app, fn, *args, **kwargs):
    """Call a storage function on app.db.chat, or directly on a sqlite3-like handle."""
    db = getattr(app, 'db', app)
    if hasattr(db, 'chat'):
        return await db.chat(lambda conn, *a: fn(conn, *a, **kwargs), *args)
    return fn(db, *args, **kwargs)


def _tw_for(app):
    world = getattr(app, 'world', None)
    if world is not None and getattr(world, 'tw', None) is not None:
        return world.tw
    from .tw_data import TwData
    return TwData.load()


def _online_player(app, char_hex):
    world = getattr(app, 'world', None)
    if world is None:
        return None
    for player in list(world.players.values()):
        char = getattr(player.session, 'char', None)
        if char is not None and char.id is not None and char.id.hex() == char_hex:
            return player
    return None


async def _safe_reply(session, rpc, *args):
    try:
        async with movement_delivery(session):
            await session.reply(rpc, *args)
        return True
    except Exception:
        return False


async def _push_mail(app, player, char_hex, row, etype):
    """Caller holds player.lock. Announce one stored mail once per session.

    imp_email.py:22 appends the mail to the client cache; :41 sets the badge number.
    """
    session, pushed = player.session, player.announced_mail
    if row['eid'] in pushed:
        return True
    unread = await _store_call(app, store.count_unread, char_hex, etype, int(time.time()))
    if (_player_for(session)[1] is not player or session.char.id.hex() != char_hex):
        return False
    em = serialize_email(row, character_id=char_hex)
    if not await _safe_reply(session, 'rpc_email_receive_email', ERR_OK, em):
        return False
    pushed.add(row['eid'])
    if _player_for(session)[1] is not player:
        return False
    return await _safe_reply(session, 'rpc_email_unread_num_changed', ERR_OK, etype, unread)


def _login_snapshot(db, char_hex, now):
    # A single SQLite read snapshot keeps a concurrent insert on just one
    # side of the boundary between initial badges and new-mail notifications.
    store.deliver_due(db, char_hex, now, insert_prepared_in_transaction)
    rows = db.execute('''SELECT etype, MAX(rowid),
        SUM(deleted=0 AND is_read=0 AND (expire_at<=0 OR expire_at>?))
        FROM character_emails WHERE character_id=? GROUP BY etype''', (now, char_hex)).fetchall()
    return max((r[1] for r in rows), default=0), {r[0]: r[2] for r in rows}


def _rows_after(db, char_hex, mark):
    store.deliver_due(db, char_hex, int(time.time()), insert_prepared_in_transaction)
    rows = db.execute('''SELECT rowid AS seq, * FROM character_emails
        WHERE character_id=? AND rowid>? ORDER BY rowid LIMIT ?''',
        (char_hex, mark, PULL_EMAIL_NUM_LIMIT)).fetchall()
    return [dict(row) for row in rows]


async def _watch_inbox(world, player, char_hex, mark):
    app, session = world.app, player.session
    while True:
        await asyncio.sleep(INBOX_WATCH_SECONDS)
        try:
            async with player.lock:
                if (world.players.get(player.actor.guid) is not player
                        or player.session is not session):
                    return
                # Loading screens come back to IN_GAME. Keep the mark and retry.
                if session.state != 'IN_GAME':
                    continue
                for row in await _store_call(app, _rows_after, char_hex, mark):
                    # Advance first: one unreadable external row must not block later mail.
                    mark = row['seq']
                    now = int(time.time())
                    if (row['deleted'] or row['etype'] not in INBOX_ETYPES
                            or 0 < row['expire_at'] <= now):
                        continue
                    if not await _push_mail(app, player, char_hex, row, row['etype']):
                        return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            app.counters['mail_watch_failed'] += 1
            session.log('errors', event='mail_watch_failed', reason=type(exc).__name__)


def _resolve_expire_ts(expire_days, created):
    if expire_days is None:
        return created + EMAIL_DEFAULT_EXPIRE_TS
    days = _integer(expire_days, 'expire_days')
    if days == -1:
        return -1
    if days <= 0:
        raise MailError('expire_days must be positive or -1 (never expires)')
    if days * ONE_DAY_SECOND > INT64_MAX // 2:
        raise MailError('expire_days too large')
    return created + days * ONE_DAY_SECOND


async def send_mail(app, character_id, *, etype=SYS_EMAIL, title, content,
                    sender=DEFAULT_SENDER, sender_npc=DEFAULT_SENDER_NPC, template_no=0,
                    reward=None, expire_days=EMAIL_DEFAULT_REMIND_DAY, source='system',
                    idempotency_key=None, now=None):
    """Validate, persist and (if online) push one mail. Returns the eid string."""
    detail = await send_mail_detail(
        app, character_id, etype=etype, title=title, content=content, sender=sender,
        sender_npc=sender_npc, template_no=template_no, reward=reward,
        expire_days=expire_days, source=source, idempotency_key=idempotency_key, now=now)
    return detail['eid']


def prepare_record(tw, character_id, *, etype=SYS_EMAIL, title, content,
                   sender=DEFAULT_SENDER, sender_npc=DEFAULT_SENDER_NPC,
                   template_no=0, reward=None, expire_days=EMAIL_DEFAULT_REMIND_DAY,
                   source='system', idempotency_key=None, now=None, catalog_tokens=False):
    etype = _integer(etype, 'etype')
    if etype not in MAIL_ETYPES:
        raise MailError('etype must be 1, 2, 3 or 5')
    title = _text(title, 'title')
    content = _text(content, 'content')
    sender = _text(sender, 'sender')
    sender_npc = _integer(sender_npc, 'sender_npc')
    template_no = _integer(template_no, 'template_no')
    if sender_npc < 0 or template_no < 0:
        raise MailError('sender_npc and template_no must be non-negative')
    if len(title) > 1024 or len(content) > 65536:
        raise MailError('title or content too long')
    if idempotency_key is not None:
        idempotency_key = _text(idempotency_key, 'idempotency_key')
        if not idempotency_key:
            raise MailError('idempotency_key must not be empty')

    canonical = normalize_reward(tw, reward, catalog_tokens=catalog_tokens)
    reward_json = json.dumps(canonical, ensure_ascii=False, separators=(',', ':')) if canonical else None
    char_hex = owner_key(character_id)
    created = int(time.time()) if now is None else _integer(now, 'now')
    expire_ts = _resolve_expire_ts(expire_days, created)
    return dict(
        eid=uuid4().hex, character_id=char_hex, etype=etype, template_no=template_no,
        sender=sender, sender_npc=sender_npc, title=title, content=content,
        reward_json=reward_json, created_at=created, expire_at=expire_ts,
        source=_text(source, 'source'), idempotency_key=idempotency_key)


async def send_mail_detail(app, character_id, *, etype=SYS_EMAIL, title, content,
                           sender=DEFAULT_SENDER, sender_npc=DEFAULT_SENDER_NPC,
                           template_no=0, reward=None, expire_days=EMAIL_DEFAULT_REMIND_DAY,
                           source='system', idempotency_key=None, now=None):
    tw = _tw_for(app)
    fields = prepare_record(
        tw, character_id, etype=etype, title=title, content=content, sender=sender,
        sender_npc=sender_npc, template_no=template_no, reward=reward,
        expire_days=expire_days, source=source, idempotency_key=idempotency_key, now=now)
    char_hex = fields['character_id']
    etype = fields['etype']
    row, created_flag = await _store_call(app, store.insert_email, **fields)

    if created_flag and row['deleted'] == 0:
        player = _online_player(app, char_hex)
        # While loading, leave new mail in storage for the first inbox count.
        if player is not None and player.mail_login_task is not None and etype in INBOX_ETYPES:
            session = player.session
            async with player.lock:
                if (getattr(app.world, 'players', {}).get(player.actor.guid) is player
                        and session.state == 'IN_GAME'):
                    await _push_mail(app, player, char_hex, row, etype)
    return {
        'eid': row['eid'], 'created': created_flag, 'character_id': char_hex,
        'etype': int(row['etype']), 'expire_at': int(row['expire_at']),
        'em': serialize_email(row, character_id=char_hex),
    }


def task_letter(tw, owner, tid, row, now):
    """tasks.finish_task_get_mail -> npc_emails, using the existing system inbox.

    As for favor mail, the NPC supplies the sender and original text. Delayed
    letters must not be selectable, claimable or counted until their due time.
    """
    no = row['finish_task_get_mail']
    template = tw.get('npc_emails', no)
    sender = template['sender_npc']
    delay = template.get('delay_time', 0)
    if type(delay) is not int or delay < 0:
        raise MailError('unsupported task mail delay')
    fields = prepare_record(
        tw, owner, template_no=no, sender_npc=sender, sender=tw.get('npcs', sender)['npc_name'],
        title=template['title'], content=template['content'],
        reward={'stuffs': template.get('reward_list', ())}, now=now + delay,
        expire_days=template.get('remind_day', EMAIL_DEFAULT_REMIND_DAY), source='task_finish',
        idempotency_key=f'task:{owner_key(owner)}:{tid}:{no}')

    if template.get('reward_no_list'):
        attrs = []
        for key in template['reward_no_list']:
            pack = tw.get('rewards', key)
            if (pack.get('is_random') or pack.get('reward_level_limit') or pack.get('extra_reward_list')
                    or pack.keys() - {'id', 'skip', 'is_random', 'reward_level_limit',
                                      'extra_reward_list', 'zhijie_zengjia_guding_xingge'}):
                raise MailError('unsupported task mail reward table')
            attrs.extend(pack.get('zhijie_zengjia_guding_xingge', ()))
        values = _merge_pairs(attrs, _CHARACTER)
        if not values or any(n not in tw.rows['character_attr'] for n in values):
            raise MailError('unsupported character reward')
        reward = json.loads(fields['reward_json'] or '{}')
        reward[_CHARACTER] = sorted(values.items())
        fields['reward_json'] = json.dumps(reward, separators=(',', ':'))

    def post(db, entity, saved):
        if not db.in_transaction or owner_key(entity) != fields['character_id']:
            raise MailError('invalid task mail owner or transaction')
        if not delay:
            return insert_prepared_in_transaction(db, fields)
        key = fields['idempotency_key']
        if db.execute('SELECT 1 FROM character_emails WHERE idempotency_key=?', (key,)).fetchone():
            return
        db.execute("""INSERT INTO scheduled_emails VALUES (?,?,?,?)
                      ON CONFLICT(idempotency_key) DO NOTHING""",
                   (key, fields['character_id'], fields['created_at'], json.dumps(fields)))

    return post


def insert_prepared_in_transaction(db, fields):
    """Store one replacement or overflow mail with the character checkpoint.

    SERVER_DRAFT_POLICY: replays reuse a matching owner, source and attachment.
    A reused operation key with different assets aborts the character transaction.
    Do not call storage.emails.insert_email here: it commits its own transaction.
    """
    key = fields.get('idempotency_key')
    if (not db.in_transaction or not key or
            not fields.get('reward_json') and fields.get('source') != 'task_finish'):
        raise MailError('missing transaction, key or attachment')
    previous = db.execute(
        'SELECT eid,character_id,etype,source,reward_json FROM character_emails '
        'WHERE idempotency_key=?', (key,)).fetchone()
    if previous:
        if tuple(previous)[1:] != tuple(fields[k] for k in (
                'character_id', 'etype', 'source', 'reward_json')):
            raise MailError('conflicting mail replay')
        return previous[0]
    db.execute("""INSERT INTO character_emails
        (eid,character_id,etype,template_no,sender,sender_npc,title,content,
         reward_json,created_at,expire_at,source,idempotency_key)
        VALUES (:eid,:character_id,:etype,:template_no,:sender,:sender_npc,:title,
                :content,:reward_json,:created_at,:expire_at,:source,:idempotency_key)""", fields)
    return fields['eid']


def _token_field(tw, token):
    if type(token) is int:
        if token in BASE_WALLETS:
            return BASE_WALLETS[token]
        if (token in FESTIVAL_TOKENS and
                tw.rows['wealth_token_definition'].get(token, {}).get('token_id') == token):
            return 'festival_coins'
    raise MailError(f'unsupported token type {token}')


def wallet(base, tw, token, *, credit=False):
    field = _token_field(tw, token)
    if field == 'festival_coins':
        return (base.setdefault(field, {}) if credit else base.get(field, {})), token
    return base, field


def grant_item(state, tw, number, count):
    """One canonical RewardPack entry on a detached state, including its binding."""
    from . import p10_shenbing as artifact
    kind = item_kind(tw, number)
    no, bind = split_item(tw, number)
    normal, _, _ = _bags(tw)
    if kind in artifact.BAG_TYPES.values():
        if kind not in state:
            raise MailError('artifact bag missing')
        try:
            artifact.grant(state, tw, no, count, bind=bind)
        except artifact.Refused as exc:
            if exc.code in artifact.FULL.values():
                raise FieldError((kind,), 'bag_full') from None
            raise MailError('invalid artifact grant') from exc
    elif kind == FORMATION:
        from .p10_inventory import FormationItems
        if kind not in state:
            raise MailError('formation bag missing')
        FormationItems.load(tw).grant(state, no, count, bind=bind)
    elif kind == 'equip':
        for _ in range(count):
            key = equipment.grant(state, tw, no)
            if bind:
                state[equipment.BAG][key]['bind'] = 1
    else:
        normal.grant(state, no, count, bind=bind)


def apply_reward(world, state, reward):
    """Grant every token, experience and item together, or leave state untouched."""
    if not isinstance(reward, Mapping) or reward.keys() - _TASK_FIELDS:
        raise MailError('unsupported reward component')
    tw = world.tw
    cap = level_cap.realm_cap(tw, getattr(getattr(world, 'app', None), 'config', None))
    tmp = copy.deepcopy(state)
    base = tmp['base']
    exp = _integer(reward.get('exp', 0), 'exp')
    if not 0 <= exp < 2**31:
        raise MailError('invalid experience')
    if exp:
        level_cap.grant_exp_capped(tw, base, exp, cap)
    for token, amount in _merge_pairs(reward.get('tokens'), 'tokens').items():
        dest, key = wallet(base, tw, token, credit=True)
        total = dest.get(key, 0) + amount
        if total > INT64_MAX:
            raise MailError('currency overflow')
        dest[key] = total
    equipment.initialize(tmp, tw)
    for number, count in _merge_pairs(reward.get('stuffs'), 'stuffs').items():
        grant_item(tmp, tw, number, count)

    if _CHARACTER in reward:
        from . import p8_mingge
        values = p8_mingge._ensure_root(tmp)['character_values']
        for number, amount in _merge_pairs(reward[_CHARACTER], _CHARACTER).items():
            limits = tw.get('character_attr', number)
            value = values.get(number, 0) + amount
            values[number] = max(limits['down_limit'], min(value, limits.get('up_limit', value)))
        state['character'] = tmp['character']
    state['base'].clear()
    state['base'].update(base)
    for root in (*GRANT_BAGS, equipment.BAG, equipment.WORN):
        if root in tmp:
            state[root] = tmp[root]
    return state


def _receipt_key(eid):
    return 'email.claim.' + eid


async def claim_reward(world, player, etype, eid, *, _already_locked=False):
    """Claim one mail atomically under player.lock. Returns (err_code, receipt, unread)."""
    session = player.session
    app = session.app
    char_id = session.char.id
    char_hex = char_id.hex()
    now = int(time.time())
    etype_v = etype if type(etype) is int else -1
    if type(eid) is bytes:
        try:
            eid = eid.decode('ascii')
        except UnicodeDecodeError:
            eid = ''
    if type(eid) is not str or not eid or etype_v not in INBOX_ETYPES:
        return ERR_EMAIL_EID_INVALID, None, None

    lock_ctx = _NullLock() if _already_locked else player.lock
    async with lock_ctx:
        if (app.world.players.get(player.actor.guid) is not player
                or session.state != 'IN_GAME'):
            return ERR_EMAIL_EID_INVALID, None, None
        await _store_call(app, store.cleanup_expired, char_hex, now)
        row = await _store_call(app, store.get_email, char_hex, eid)
        unread = await _store_call(app, store.count_unread, char_hex, etype_v, now)
        if (row is None or row['deleted'] or row['character_id'] != char_hex
                or row['etype'] != etype_v or (0 < row['expire_at'] <= now)):
            return ERR_EMAIL_EID_INVALID, None, unread
        if row['is_claimed']:
            return ERR_EMAIL_RECEIVE_AGAIN, None, unread
        try:
            reward = normalize_stored_reward(row)
        except (ValueError, TypeError, RecursionError):
            return ERR_EMAIL_RECEIVE_REWARD_FAILED, None, unread
        if not reward:
            return ERR_EMAIL_NO_REWARD, None, unread

        # Returned guild assets preserve their original binding, durability
        # and instance IDs. Never reconstruct them as newly rolled goods.
        def grant(state, pack):
            if row['source'] == 'p12_guild_bank':
                from . import p10_inventory
                from .p12_pvp_guild_gaps import claim_bank_return
                try:
                    claim_bank_return(world.tw, state, row, pack)
                except p10_inventory.Refused as exc:
                    if exc.code == p10_inventory.BAG_FULL:
                        raise FieldError(('reward',), 'bag_full') from exc
                    raise
            else:
                before = state['base'].get('exp')
                apply_reward(world, state, pack)
                # A seal or rebirth can make a pure EXP attachment worthless.
                # Abort before the SQLite claim marker is written.
                if pack.keys() == {'exp'} and state['base']['exp'] == before:
                    raise MailError('experience capped')

        # 1) Full precheck on a detached draft: zero partial grants on any failure.
        draft = player.actor.properties.snapshot(View.STORE)
        try:
            grant(draft, reward)
        except FieldError as exc:
            code = ERR_BAG_NORMAL_FULL if exc.reason == 'bag_full' else ERR_EMAIL_RECEIVE_REWARD_FAILED
            return code, None, unread
        except Exception:
            return ERR_EMAIL_RECEIVE_REWARD_FAILED, None, unread

        def apply(state):
            grant(state, reward)
            return b'email.claim'

        claimed = False

        def extra_commit(db, _entity, _projection):
            nonlocal claimed
            # An offline correction may have replaced the pack since preflight.
            # Recheck it on the same connection as the character checkpoint.
            current = db.execute('''SELECT source, template_no, reward_json FROM character_emails
                                    WHERE character_id=? AND eid=?''', (char_hex, eid)).fetchone()
            if not current or tuple(current) != (row['source'], row['template_no'], row['reward_json']):
                raise MailError('attachment changed during claim')
            store.claim_in_transaction(db, char_hex, eid, etype_v, int(time.time()))
            claimed = True

        # 2) Atomic commit of character properties + is_claimed=1 in one SQLite transaction.
        try:
            receipt = await world.change_locked(
                player, _receipt_key(eid), apply, extra_commit=extra_commit)
        except sqlite3.Error:
            row_now = await _store_call(app, store.get_email, char_hex, eid)
            if row_now is not None and row_now['is_claimed']:
                unread = await _store_call(app, store.count_unread, char_hex, etype_v, now)
                return ERR_OK, None, unread
            unread = await _store_call(app, store.count_unread, char_hex, etype_v, now)
            return ERR_EMAIL_RECEIVE_REWARD_FAILED, None, unread
        except Exception:
            # Non-storage errors (e.g. session expired during commit) are not asset failures.
            row_now = await _store_call(app, store.get_email, char_hex, eid)
            unread_now = await _store_call(app, store.count_unread, char_hex, etype_v, now)
            if row_now is not None and row_now['is_claimed']:
                return ERR_OK, None, unread_now
            if app.world.players.get(player.actor.guid) is not player or session.state != 'IN_GAME':
                return ERR_EMAIL_EID_INVALID, None, None
            return ERR_EMAIL_RECEIVE_REWARD_FAILED, None, unread_now

        # A stale business key alone cannot prove this attachment was delivered.
        if not claimed:
            return ERR_EMAIL_RECEIVE_AGAIN, None, unread
        unread = await _store_call(app, store.count_unread, char_hex, etype_v, now)
        return ERR_OK, receipt, unread


class _NullLock:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _clean_eids(eids):
    if not isinstance(eids, (list, tuple)) or len(eids) > EMAIL_NUM_DELETE_OR_GET:
        return None
    out = {}
    for e in eids:
        if type(e) is bytes:
            try:
                e = e.decode('utf-8')
            except UnicodeDecodeError:
                return None
        if type(e) is not str or not e:
            return None
        out[e] = None
    return list(out)


def _echo_eids(eids):
    """Text-only echo list for non-zero callbacks (client ignores it on e_c != 0)."""
    if not isinstance(eids, (list, tuple)) or len(eids) > EMAIL_NUM_DELETE_OR_GET:
        return []
    out = []
    for e in eids:
        if type(e) is bytes:
            try:
                e = e.decode('utf-8')
            except UnicodeDecodeError:
                continue
        if type(e) is str and e:
            out.append(e)
    return out


async def mark_read(world, player, etype, eids):
    app = world.app
    char_hex = player.session.char.id.hex()
    now = int(time.time())
    etype_v = etype if type(etype) is int else -1
    if etype_v not in INBOX_ETYPES:
        return ERR_EMAIL_SET_READ_FAILED, [], None
    ids = _clean_eids(eids)
    if ids is None or len(ids) > EMAIL_NUM_DELETE_OR_GET:
        return ERR_EMAIL_SET_READ_FAILED, [], None
    await _store_call(app, store.cleanup_expired, char_hex, now)
    ok = await _store_call(app, store.mark_read, char_hex, etype_v, ids, now)
    rows = await _store_call(app, store.find_by_eids, char_hex, etype_v, ids)
    live_ids = [e for e in ids if e in rows]
    unread = await _store_call(app, store.count_unread, char_hex, etype_v, now)
    return (ERR_OK if ok else ERR_EMAIL_EID_INVALID), live_ids, unread


async def delete_mails(world, player, etype, eids):
    app = world.app
    char_hex = player.session.char.id.hex()
    now = int(time.time())
    etype_v = etype if type(etype) is int else -1
    if etype_v not in INBOX_ETYPES:
        return ERR_EMAIL_DELETE_FAILED, [], None
    ids = _clean_eids(eids)
    if not ids or len(ids) > EMAIL_NUM_DELETE_OR_GET:
        return ERR_EMAIL_DELETE_FAILED, [], None
    await _store_call(app, store.cleanup_expired, char_hex, now)
    code, deleted, unread = await _store_call(
        app, store.delete_emails, char_hex, etype_val_int(etype_v), ids, now)
    return code, deleted, unread


def etype_val_int(value):
    return value if type(value) is int else -1


async def on_login(world, player):
    """After character login: clean expired mail and push non-zero unread badges."""
    app = world.app
    session = player.session
    char = session.char
    if char is None or char.id is None:
        return
    char_hex = char.id.hex()
    try:
        now = int(time.time())
        await _store_call(app, store.cleanup_expired, char_hex, now)
        async with player.lock:
            if (world.players.get(player.actor.guid) is not player
                    or session.state != 'IN_GAME'):
                return
            mark, counts = await _store_call(app, _login_snapshot, char_hex, now)
            if _player_for(session)[1] is not player:
                return
            for et in INBOX_ETYPES:
                count = counts.get(et, 0)
                if count > 0:
                    if not await _safe_reply(session, 'rpc_email_unread_num_changed', ERR_OK, et, count):
                        return
            if player.mail_watch_task is None and _player_for(session)[1] is player:
                player.mail_watch_task = asyncio.create_task(
                    _watch_inbox(world, player, char_hex, mark), name=f'world-mail-watch-{player.actor.guid}')
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        app.counters['mail_login_failed'] += 1
        session.log('errors', event='mail_login_failed', reason=type(exc).__name__)


def _player_for(session):
    world = session.app.world
    if world is None or session.state != 'IN_GAME' or session.char is None:
        return None, None
    guid = session.entity.guid if session.entity is not None else None
    if guid is None:
        return world, None
    player = world.players.get(guid)
    if player is None or player.session is not session or player.actor.guid != guid:
        return world, None
    return world, player


async def handle_pull(session, name, args):
    world, player = _player_for(session)
    if player is None:
        return
    etype, start, num = args
    etype_v = _int_or(etype, -1)
    start_v = _int_or(start, -1)
    num_v = num if type(num) is int else 0
    if etype_v not in INBOX_ETYPES:
        async with movement_delivery(session):
            await session.reply('rpc_email_pull_emails_back', ERR_EMAIL_PULL_FAILED, [], etype_v, start_v)
        return
    if start_v < 0:
        async with movement_delivery(session):
            await session.reply('rpc_email_pull_emails_back', ERR_EMAIL_INDEX, [], etype_v, start_v)
        return
    limit = max(0, min(num_v, PULL_EMAIL_NUM_LIMIT))
    char_hex = session.char.id.hex()
    app = session.app
    now = int(time.time())
    try:
        async with player.lock:
            if world.players.get(player.actor.guid) is not player or session.state != 'IN_GAME':
                return
            await _store_call(app, store.cleanup_expired, char_hex, now)
            await _store_call(app, store.deliver_due, char_hex, now, insert_prepared_in_transaction)
            rows = (await _store_call(app, store.list_emails, char_hex, etype_v, now,
                                      offset=start_v, limit=limit)) if limit else []
            emails = [serialize_email(r, character_id=char_hex) for r in rows]
            # A manual inbox pull can overtake the watcher after a direct insert.
            player.announced_mail.update(r['eid'] for r in rows)
    except sqlite3.Error:
        async with movement_delivery(session):
            await session.reply('rpc_email_pull_emails_back', ERR_EMAIL_PULL_FAILED, [], etype_v, start_v)
        return
    async with movement_delivery(session):
        await session.reply('rpc_email_pull_emails_back', ERR_OK, emails, etype_v, start_v)


async def handle_read(session, name, args):
    world, player = _player_for(session)
    if player is None:
        return
    etype, eids = args
    etype_v = _int_or(etype, -1)
    echo = _echo_eids(eids)
    try:
        async with player.lock:
            if world.players.get(player.actor.guid) is not player or session.state != 'IN_GAME':
                return
            code, changed, unread = await mark_read(world, player, etype_v, eids)
    except sqlite3.Error:
        async with movement_delivery(session):
            await session.reply('rpc_email_set_emails_read_back', ERR_EMAIL_SET_READ_FAILED, etype_v, echo)
        return
    async with movement_delivery(session):
        await session.reply('rpc_email_set_emails_read_back', code, etype_v,
                            changed if code == ERR_OK else echo)
        if code == ERR_OK and unread is not None and etype_v in INBOX_ETYPES:
            await session.reply('rpc_email_unread_num_changed', ERR_OK, etype_v, unread)


async def handle_delete(session, name, args):
    world, player = _player_for(session)
    if player is None:
        return
    etype, eids = args
    etype_v = _int_or(etype, -1)
    echo = _echo_eids(eids)
    try:
        async with player.lock:
            if world.players.get(player.actor.guid) is not player or session.state != 'IN_GAME':
                return
            code, deleted, unread = await delete_mails(world, player, etype_v, eids)
    except sqlite3.Error:
        async with movement_delivery(session):
            await session.reply('rpc_email_delete_emails_back', ERR_EMAIL_DELETE_FAILED, etype_v, echo)
        return
    async with movement_delivery(session):
        await session.reply('rpc_email_delete_emails_back', code, etype_v,
                            deleted if code == ERR_OK else echo)
        if code in (ERR_OK, ERR_EMAIL_REWARD_NOT_RECEIVE) and unread is not None and etype_v in INBOX_ETYPES:
            await session.reply('rpc_email_unread_num_changed', ERR_OK, etype_v, unread)


async def _deliver_receipts(app, receipts):
    for receipt in receipts:
        if receipt is not None:
            try:
                await app.db.delivered(receipt)
            except Exception:
                pass


async def handle_claim_one(session, name, args):
    world, player = _player_for(session)
    if player is None:
        return
    etype, eid = args
    etype_v = _int_or(etype, -1)
    eid_v = eid.decode('utf-8', 'ignore') if type(eid) is bytes else (eid if type(eid) is str else '')
    try:
        async with player.lock:
            if world.players.get(player.actor.guid) is not player or session.state != 'IN_GAME':
                return
            code, receipt, unread = await claim_reward(world, player, etype_v, eid, _already_locked=True)
            async with movement_delivery(session):
                if code == ERR_OK and receipt is not None:
                    await world.flush_owner(player)
                await session.reply('rpc_email_receive_email_reward_back', code, etype_v, eid_v)
                if code == ERR_OK and etype_v in INBOX_ETYPES and eid_v:
                    await session.reply('rpc_email_set_emails_read_back', ERR_OK, etype_v, [eid_v])
                    if unread is not None:
                        await session.reply('rpc_email_unread_num_changed', ERR_OK, etype_v, unread)
    except sqlite3.Error:
        async with movement_delivery(session):
            await session.reply('rpc_email_receive_email_reward_back',
                                ERR_EMAIL_RECEIVE_REWARD_FAILED, etype_v, eid_v)
        return
    await _deliver_receipts(session.app, [receipt])


async def handle_claim_multi(session, name, args):
    world, player = _player_for(session)
    if player is None:
        return
    etype, eids = args
    etype_v = _int_or(etype, -1)
    clean_eids = _clean_eids(eids)
    if (clean_eids is None or not clean_eids or len(clean_eids) > EMAIL_NUM_DELETE_OR_GET
            or etype_v not in INBOX_ETYPES):
        code = ERR_EMAIL_NO_REWARD if (etype_v in INBOX_ETYPES and clean_eids == []) else ERR_EMAIL_EID_INVALID
        async with movement_delivery(session):
            await session.reply('rpc_email_receive_email_reward_back', code, etype_v, '')
        return

    receipts = []
    # EmailService:559,595 and imp_email:64 receive a result per eid. On
    # resubmission an already committed prefix must not block the first retry.
    results = []
    failed = None
    unread = None
    async with player.lock:
        for eid in clean_eids:
            if world.players.get(player.actor.guid) is not player or session.state != 'IN_GAME':
                return
            try:
                code, receipt, unread = await claim_reward(
                    world, player, etype_v, eid, _already_locked=True)
            except sqlite3.Error:
                failed = (ERR_EMAIL_RECEIVE_REWARD_FAILED, eid)
                break
            if code == ERR_EMAIL_RECEIVE_AGAIN:
                results.append((code, eid))
                continue
            if code != ERR_OK:
                failed = (code, eid)
                break
            results.append((code, eid))
            receipts.append(receipt)

        async with movement_delivery(session):
            if receipts:
                await world.flush_owner(player)
            for code, eid in results:
                await session.reply('rpc_email_receive_email_reward_back', code, etype_v, eid)
                if code == ERR_OK:
                    await session.reply('rpc_email_set_emails_read_back', ERR_OK, etype_v, [eid])
            if failed is not None:
                await session.reply('rpc_email_receive_email_reward_back', failed[0], etype_v, failed[1])
            if unread is not None:
                await session.reply('rpc_email_unread_num_changed', ERR_OK, etype_v, unread)
    await _deliver_receipts(session.app, receipts)


async def handle_notify_receive(session, name, args):
    """Client receipt confirmation (only sent under uWSGI). No response required."""
    if args and not isinstance(args[0], (list, tuple)):
        raise ValueError('Expected eids list')
    return


async def handle_send_box_pull(session, name, args):
    start, num = args
    start_v = start if type(start) is int else -1
    code = ERR_OK if start_v >= 0 else ERR_EMAIL_INDEX
    async with movement_delivery(session):
        await session.reply('rpc_email_send_box_pull_emails_back', code, [], max(0, start_v))


async def handle_send_box_delete(session, name, args):
    eids, = args
    clean = _echo_eids(eids)
    async with movement_delivery(session):
        await session.reply('rpc_email_send_box_delete_emails_back', ERR_OK, clean)


class _MailService:
    """Facade so Wave 3 / GM callers can use `mail_service.send_mail(...)`."""

    send_mail = staticmethod(send_mail)
    send_mail_detail = staticmethod(send_mail_detail)
    claim_reward = staticmethod(claim_reward)
    on_login = staticmethod(on_login)
    serialize_email = staticmethod(serialize_email)
    normalize_reward = staticmethod(normalize_reward)
    reward_to_wire = staticmethod(reward_to_wire)
    apply_reward = staticmethod(apply_reward)


mail_service = _MailService()
