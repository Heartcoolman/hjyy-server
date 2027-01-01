"""Local TW 63.1.1.79 battlefield and guild extensions. server-only draft.

guild_bank_for_task:169-172, guild_bank_save_confirm:61/147 and
guild_bank_handler:77-106 send [type], (instance,count), (slot,count,type),
(type) and (type,power,dkp). imp_guild_bank_client:21-49 expects
(Int,Str,Dict), imp_guild:28-39 looks up that exact callback on the service.
common/guild_components/imp_guild_bank:19-51,165-215,237-262 gives the
owner_No slot format, 5 per expansion, last-price clamp, dec_found,
__cc_par_bank__ and separate chronological set/get logs. guild_bank_handler:
164-191,279-283,308-323,377-379 and guild_bank_manager_view:100-103,138
bind guild_op_permission to real title, power and contribution selections.
guild_bank_item:63-75 only shows return for managers. The standalone fetch
button shows tip 162498. It is not a withdrawal to the person clicking.
guild_bank_consts:5-23 defines mail 4339 and errors; errcode:1017 is funds.

SERVER_DRAFT_POLICY: keep original items as private lots in FIFO order inside
each visible slot. Split stacks get separate instance IDs. A return creates
a non-expiring mail to the depositor atomically, including on departure.
Reusing the shared character checkpoint and an immediate guild transaction
prevents deposits, claims or membership changes racing the corresponding debit.
"""
from collections import defaultdict
import json
import math
import sqlite3
import time
from uuid import uuid4

from hjyy.config import ROOT as PROJECT
from hjyy.storage import chat as chat_store, guild as store
from hjyy.sync import p12_pvp_guild as sync
from hjyy.sync.live import FieldError
from hjyy.sync.p10_inventory import SOURCES
from hjyy.sync.schema import View
from hjyy.sync.store import _dump, _unpack
from . import (battle_effects, chat, chat_contract, chat_social, equipment, guild, mail,
               p10_inventory, p11_battlefield as pvp, p11_fair_lunjian as fair,
               p11_treasure_guild_war as wars)
from .chapter_rules import NPC_RADIUS
from .equip_upgrade import pay
from .movement import movement_delivery
from .task_items import NORMAL_BAG
from .item_routing import destination

# guild_bank_type_stuffs[1] includes 30 type-341 items (stuff_config[27]).
_IDENTITY = 'identity_stuffs_data'

SCHEMA = (PROJECT / 'migrations' / '017_p12_guild_bank.sql').read_text()
enemy_snapshot = sync.enemy_snapshot
BANK = {'rpc_get_guild_bank_stuffs_data': 1, 'rpc_guild_add_stuff_to_bank': 2,
        'rpc_guild_bank_expand_capacity': 1, 'rpc_guild_bank_give_back_stuff': 3,
        'rpc_guild_bank_set_authority': 3}
BAD_STUFF, FULL, MAX_CAP, MISSING, LOCKED = 162480, 162481, 162482, 162483, 162484
NO_SAVE, NO_SET, SHORT, BAG_SHORT, BAG_MISSING = 162485, 162486, 162487, 162488, 162489
SHORT_FUNDS, RETURN_MAIL = 109095, 4339
RETURN_SOURCE = 'p12_guild_bank'


def _check(condition, code=guild.PARA):
    if not condition:
        raise guild.GuildError(code)


def _positive(number):
    return type(number) is int and 0 < number < 2**63


def _flag(value):
    return type(value) in (int, bool) and value in (0, 1)


def _member(db, pid, expected=None):
    row = store.membership(db, pid)
    _check(row, wars.NO_GUILD)
    _check(expected is None or row == expected, guild.NEED_REFRESH)
    return row


def _debit(db, gid, amount, code):
    _check(_positive(amount))
    _check(db.execute('UPDATE guild_assets SET found=found-? WHERE gid=? AND found>=?',
                      (amount, gid, amount)).rowcount == 1, code)


def _bank_type(tw, kind):
    _check(_positive(kind) and kind in tw.rows['guild_bank_type_stuffs'], BAD_STUFF)
    return tw.get('guild_bank_type_stuffs', kind)


def _item_type(tw, no):
    entry = tw.rows['guild_bank_stuffs'].get(no)
    _check(entry and entry['stuff_no'] == no, BAD_STUFF)
    kind = entry['bank_type']
    _check(no in _bank_type(tw, kind)['item_number'], BAD_STUFF)
    return kind


def validate_bank_life_item(tw, bag, item, slots):
    """Inventory validator for admitted, unequipped life gear only.

    equips[No].is_life,durability and life_skills.equip_stuff use the same
    equip_stuffs_data schema. No combat roll or combat-slot requirement.
    """
    no = item.get('No')
    row = tw.rows['equips'].get(no)
    if not row or row.get('is_life') != 1 or no not in tw.rows.get('guild_bank_stuffs', {}):
        return False
    SOURCES[equipment.BAG].validate(item)
    index, maximum = item.get('index'), item.get('durability_max', row['durability'])
    if (type(index) is not int or index not in range(bag['capacity']) or index in slots
            or item.get('bind', 0) not in (0, 1)
            or not 0 <= item.get('durability', maximum) <= maximum <= row['durability']):
        raise FieldError((equipment.BAG,), 'invalid_life_equipment')
    slots.add(index)
    return True


def detach_deposit(state, tw, instance, amount, now):
    """stuff_service.py:661-675 rejects bound and sale-locked instances."""
    key = guild.text(instance)
    _check(key and p10_inventory.artifact.INSTANCE.fullmatch(key), BAG_MISSING)
    origins = list(p10_inventory._owners(state, key))
    _check(len(origins) == 1 and origins[0] in (NORMAL_BAG, _IDENTITY, equipment.BAG)
           and key not in state.get('life_equips_data', {}), BAG_MISSING)
    origin = origins[0]
    bag = state[origin]
    item = bag[key]
    no = item['No']
    kind = _item_type(tw, no)
    _check(not item.get('bind') and not item.get('lock') and item.get('ts_sale_lock', 0) <= now, LOCKED)
    if origin == equipment.BAG:
        _check(validate_bank_life_item(tw, bag, item, set()), BAD_STUFF)
    else:
        _check(no in tw.rows['stuff_items'] and origin in (NORMAL_BAG, destination(tw, no)), BAD_STUFF)
    available = item.get('wrap_count', 1)
    _check(_positive(amount) and amount <= available, BAG_SHORT)
    original = dict(item)
    if available == amount:
        del bag[key]
    else:
        item['wrap_count'] -= amount
        key = uuid4().hex[:24]
    original.pop('wrap_count', None)
    return kind, no, amount, _dump([key, origin, original])


def claim_bank_return(tw, state, row, reward):
    """Run on mail's detached precheck and on its claim draft, never on RPC data."""
    _check(row['source'] == RETURN_SOURCE and row['template_no'] == RETURN_MAIL)
    lots = json.loads(row['reward_json'])['lots']
    totals = defaultdict(int)
    for count, payload in lots:
        key, origin, raw = _unpack(payload)
        _check(_positive(count) and origin in (NORMAL_BAG, _IDENTITY, equipment.BAG)
               and p10_inventory.artifact.INSTANCE.fullmatch(key))
        _check(not list(p10_inventory._owners(state, key)) and key not in state.get('life_equips_data', {}))
        no = raw['No']
        _item_type(tw, no)
        if origin == equipment.BAG:
            _check(count == 1 and tw.get('equips', no).get('is_life'))
        else:
            # Legacy lots may have come from the normal bag. Re-evaluate the
            # template on return without losing the original stack or owner.
            target = destination(tw, no)
            _check(target in (NORMAL_BAG, _IDENTITY) and origin in (NORMAL_BAG, target))
            origin = target
            if origin == _IDENTITY:
                state.setdefault(origin, {}).setdefault('capacity', tw.get('stuff_config', 27)['initial_num'])
            raw['wrap_count'] = count
        p10_inventory._insert(tw, state[origin], key, origin, raw, storing=False)
        totals[no] += count
    _check(reward == {'stuffs': [[no, totals[no]] for no in sorted(totals)]})


def _bank_config(db, tw, gid, kind):
    _bank_type(tw, kind)
    row = db.execute('SELECT capacity,fetch_level,dkp FROM p12_guild_banks WHERE gid=? AND kind=?',
                     (gid, kind)).fetchone()
    return tuple(row) if row else (tw.get('guild_bank_conf', 1)['origh_number'], 0, 0)


def _slot(codec, owner, no):
    return codec.wire(owner) + b'_' + str(no).encode('ascii')


def bank_view(db, codec, tw, gid, kinds):
    bank = {}
    for kind in kinds:
        capacity, level, dkp = _bank_config(db, tw, gid, kind)
        bag = {_slot(codec, owner, item): {'No': item, 'o': codec.wire(owner), 'c': count}
               for owner, item, count in db.execute(
                   '''SELECT owner,item,SUM(quantity) FROM p12_bank_lots WHERE gid=? AND kind=?
                      GROUP BY owner,item''', (gid, kind))}
        bank[kind] = dict(capacity=capacity, fetch_level=level, dkp=dkp, bag=bag)
    return bank


def _bank_event(db, tw, gid, action, pid, no, number, now):
    nickname = store.profile(db, pid)
    _check(nickname, guild.MEM_NOT_IN_GUILD)
    db.execute('INSERT INTO p12_bank_events(gid,action,nickname,item,quantity,at) VALUES(?,?,?,?,?,?)',
               (gid, action, nickname['nickname'], no, number, now))
    limit = tw.get('guild_bank_conf', 1)['note_max_number']
    db.execute('''DELETE FROM p12_bank_events WHERE id IN (SELECT id FROM p12_bank_events
                  WHERE gid=? AND action=? ORDER BY id DESC LIMIT -1 OFFSET ?)''', (gid, action, limit))


def _return_item(db, codec, tw, gid, kind, slot, amount, now):
    if type(slot) is str:
        _check(slot.isascii(), MISSING)
        slot = slot.encode('ascii')
    _check(type(slot) is bytes and _positive(amount), MISSING)
    owner, sep, number = slot.rpartition(b'_')
    _check(sep and number.isdigit() and len(number) <= 10, MISSING)
    try:
        pid = codec.parse(owner)
    except ValueError:
        raise guild.GuildError(MISSING) from None
    no = int(number)
    _check(slot == _slot(codec, pid, no) and _item_type(tw, no) == kind, MISSING)
    rows = db.execute('''SELECT id,quantity,original FROM p12_bank_lots
                         WHERE gid=? AND kind=? AND owner=? AND item=? ORDER BY id''',
                      (gid, kind, pid, no)).fetchall()
    _check(rows, MISSING)
    _check(amount <= sum(r[1] for r in rows), SHORT)
    remaining, lots = amount, []
    for ident, count, original in rows:
        take = min(remaining, count)
        payload = json.loads(original)
        if count == take:
            db.execute('DELETE FROM p12_bank_lots WHERE id=?', (ident,))
        else:
            db.execute('UPDATE p12_bank_lots SET quantity=quantity-? WHERE id=?', (take, ident))
            payload[0] = uuid4().hex[:24]
        lots.append([take, payload])
        remaining -= take
        if not remaining:
            break
    fields = _return_template(tw, pid, now)
    fields['reward_json'] = json.dumps(dict(stuffs=[[no, amount]], lots=lots), separators=(',', ':'))
    mail.insert_prepared_in_transaction(db, fields)
    _bank_event(db, tw, gid, 'get', pid, no, amount, now)


def _return_template(tw, pid, now):
    letter = tw.get('npc_emails', RETURN_MAIL)
    return mail.prepare_record(tw, pid, etype=mail.GUILD_EMAIL, sender_npc=letter['sender_npc'],
                               title=letter['title'], content=letter['content'], template_no=RETURN_MAIL,
                               expire_days=-1, source=RETURN_SOURCE, now=now,
                               idempotency_key='p12-bank-return-' + uuid4().hex)


def _bank_action(db, tw, codec, pid, expected, name, args, lot, now):
    gid, title, _ = _member(db, pid, expected)
    if name == 'rpc_get_guild_bank_stuffs_data':
        kinds = args[0]
        _check(type(kinds) in (list, tuple) and 0 < len(kinds) <= len(tw.rows['guild_bank_type_stuffs']))
        for kind in kinds:
            _bank_type(tw, kind)
        return gid, kinds
    kind = lot[0] if lot else args[-1] if name == 'rpc_guild_bank_give_back_stuff' else args[0]
    capacity, _, _ = _bank_config(db, tw, gid, kind)
    db.execute('INSERT OR IGNORE INTO p12_guild_banks(gid,kind,capacity) VALUES(?,?,?)',
               (gid, kind, capacity))
    if name == 'rpc_guild_add_stuff_to_bank':
        _check(guild.permits(tw, title, 'cangku_can_save'), NO_SAVE)
        _, no, amount, original = lot
        slots = bank_view(db, codec, tw, gid, (kind,))[kind]['bag']
        _check(len(slots) < capacity or _slot(codec, pid, no) in slots, FULL)
        template = _return_template(tw, pid, now)
        template['log_limit'] = tw.get('guild_bank_conf', 1)['note_max_number']
        db.execute('''INSERT OR IGNORE INTO p12_bank_mail_template VALUES
                      (:template_no,:sender,:sender_npc,:title,:content,:etype,:log_limit)''', template)
        db.execute('''INSERT INTO p12_bank_lots(gid,kind,owner,item,quantity,original,template)
                      VALUES(?,?,?,?,?,?,?)''', (gid, kind, pid, no, amount, original, RETURN_MAIL))
        _bank_event(db, tw, gid, 'set', pid, no, amount, now)
    elif name == 'rpc_guild_bank_expand_capacity':
        _check(guild.permits(tw, title, 'cangku_expand'), NO_SET)
        conf = tw.get('guild_bank_conf', 1)
        _check(capacity < conf['number_max'], MAX_CAP)
        costs = conf['explore_cost']
        step = (capacity - conf['origh_number']) // 5
        _debit(db, gid, costs[min(step, len(costs) - 1)], SHORT_FUNDS)
        db.execute('UPDATE p12_guild_banks SET capacity=capacity+5 WHERE gid=? AND kind=?', (gid, kind))
    else:
        _check(guild.permits(tw, title, 'cangku_set'), NO_SET)
        if name == 'rpc_guild_bank_set_authority':
            _, power, dkp = args
            levels = {tw.get('guild_op_permission', t)['cangku_power'] for t in (6, guild.FORMAL)}
            _check(type(power) is int and power in levels and type(dkp) is int and 0 <= dkp <= 999999)
            db.execute('UPDATE p12_guild_banks SET fetch_level=?,dkp=? WHERE gid=? AND kind=?',
                       (power, dkp, gid, kind))
        else:
            _return_item(db, codec, tw, gid, kind, args[0], args[1], now)
    return gid, [kind]


async def bank(session, name, args):
    world, player = guild.actor(session)
    if player is None:
        return
    pid, db, tw = session.char.id, world.app.db, world.tw
    back = name + '_back'
    async with guild.guild_lock(world):
        async with player.lock:
            if not guild.present(world, player) or player.pending:
                return
            try:
                member = await db.chat(_member, pid)
                now = int(time.time())
                result = []

                def commit(conn, owner, _):
                    _check(owner == pid)
                    result.append(_bank_action(conn, tw, world.app.codec, pid, member, name, args, lot, now))

                lot = None
                if name == 'rpc_guild_add_stuff_to_bank':
                    def deduct(state):
                        nonlocal lot
                        lot = detach_deposit(state, tw, *args, now)
                        return b'p12-bank'
                    receipt = await world.change_locked(player, uuid4().hex, deduct, extra_commit=commit)
                    await db.delivered(receipt)
                else:
                    await db.chat(store.atomic, commit, pid, None)
                gid, kinds = result[0]
            except guild.GuildError as exc:
                await guild._send_locked(world, player, back, exc.code, {})
                return
            except sqlite3.Error:
                await guild._send_locked(world, player, back, fair.DB_ERROR, {})
                return
            # avatar/guild.py:2630-2647 merges these two maps independently.
            # Never reuse a manager's full GuildObj (including applications)
            # in another member's notification.
            obj = (await guild.viewer_data(world, pid))['__cc_guild__']
            accounts = {'base': obj['base']}
            if 'bank_event' in obj:
                accounts['bank_event'] = obj['bank_event']
            info = {'__cc_gid__': world.app.codec.wire(gid), '__cc_par_guild__': accounts,
                    '__cc_par_bank__': await db.chat(bank_view, world.app.codec, tw, gid, kinds)}
            await guild._send_locked(world, player, back, guild.OK, info)
        if name != 'rpc_get_guild_bank_stuffs_data':
            online = guild.online(world)
            for raw in await db.chat(store.member_ids, gid):
                peer = online.get(raw)
                if raw != pid and peer and not peer.pending:
                    await guild.send(world, peer, 'rpc_notify_guild_syn_data', 0, info)


# guild_declare_guild:226/242, guild_declare_relationship:362,
# guild_declare_service:67/293/329/334/344/358/409, guild_declare_battle_revival_choose:35.
# imp_guild_declare:14-75 consumes guild_list[gid].alliance_enemy. Lines
# 93-142 use GuildObj sync for skills/entry and a separate Str for invitations.
# avatar/guild:5344-5365/5388-5391/5408-5419/5483-5495,5598-5780,5835-5941
# supplies relation direction, cooldowns, charges and the accepted aid record.
# guild_declare_battle_float:145-156 sends the opponent, inviting ALL allies.
# guild_declare_service:95-179 splits the assisting party's key on '_'.
# errcode.py:3275-3366. SERVER_DRAFT_POLICY: compare delete and re-add days
# as elapsed Taipei days, serialize bilateral changes with the membership lock,
# and require an outstanding local invitation before an ally pays to enter.
WAR_PREFIX = 'rpc_guild_declare_war_'
ENTER = 'guild_declare_war_enter_alliance_battle'
DECLARE = {WAR_PREFIX + key: n for key, n in (
    ('apply_alliance', 1), ('reply_alliance_application', 2), ('cancel_alliance', 1),
    ('set_enemy', 1), ('cancel_enemy', 1), ('get_relationship_info', 0),
    ('invite_alliance_to_war', 1), ('choose_revive_place', 1), ('use_avoid_war_stuff', 0),
    ('use_guild_skill', 2))}
DECLARE[ENTER] = 2
DAY = 86400
# Same local initial crest as guild.guild_base and wars.guild_projection.
_MEDAL = dict(gid_medal_bg='2', gid_medal_color_level=1, gid_medal_text='幫')


def _installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='p12_guild_relations'").fetchone() is not None


def _active(db, gid, peer, kind):
    return db.execute('''SELECT since FROM p12_guild_relations
                         WHERE gid=? AND peer=? AND kind=? AND canceled=0''',
                      (gid, peer, kind)).fetchone()


def _links(db, gid, now, rule):
    rows = db.execute('''SELECT gid,peer,kind,by_pid,since,canceled FROM p12_guild_relations
                         WHERE gid=? OR peer=? ORDER BY since''', (gid, gid))
    for source, peer, kind, by, since, canceled in rows:
        if kind == 'request' and now >= since + rule['ally_confirm_time'] * DAY:
            continue
        if canceled and now >= canceled + rule['re_' + kind + '_cd'] * DAY:
            continue
        yield source, peer, kind, by, since, canceled


def relations(db, codec, tw, gid, now, *, public=False):
    data = dict(alliance_guild_info={}, enemy_guild_info={})
    if not public:
        data.update(application_data={}, be_enemyed_gid={}, canceled_alliance_info={}, canceled_enemy_info={})
    if not _installed(db):
        return data
    for source, peer, kind, by, since, canceled in _links(db, gid, now, tw.get('guild_declare_war', 1)):
        if kind == 'request':
            if peer == gid and not public:
                other = store.guild(db, source)
                data['application_data'][codec.wire(source)] = dict(
                    ts=since, leader_id=codec.wire(other['leader']), leader_hostnum=other['hostnum'],
                    guild_name=other['name'], apply_pid=codec.wire(by))
        elif source == gid:
            tag = 'alliance' if kind == 'ally' else 'enemy'
            if canceled:
                if not public:
                    data['canceled_' + tag + '_info'][codec.wire(peer)] = canceled
            else:
                data[tag + '_guild_info'][codec.wire(peer)] = dict(
                    _MEDAL, ts=since, guild_name=store.guild(db, peer)['name'])
        elif kind == 'rival' and not public and not canceled:
            data['be_enemyed_gid'][codec.wire(source)] = {}
    return data


def _help_rows(db, now, gid=None):
    return wars._query(db, '''SELECT w.*,h.ally,h.side FROM p12_alliance_help h
           JOIN guild_conflicts w ON h.war=w.id WHERE h.accepted>0 AND w.closed=0 AND w.ends>?
           AND (? IS NULL OR h.ally=? OR w.host=? OR w.guest=?)''', (now, gid, gid, gid, gid))


def _avoid_start(db, gid):
    row = db.execute('SELECT started FROM p12_guild_avoid WHERE gid=?', (gid,)).fetchone()
    return row[0] if row else 0


def _avoiding(db, gid, now, rules):
    start = _avoid_start(db, gid)
    return bool(start and start <= now < start + rules['avoid_war_length'])


def validate_declaration(db, tw, gid, opponent, start):
    """Also called in the P11 debit transaction. Return directional enemy status."""
    if not _installed(db):
        return False
    rules = tw.get('guild_declare_war', 1)
    _check(not _avoiding(db, gid, start, rules), 233285)
    _check(not _avoiding(db, opponent, start, rules), 233181)
    _check(not _active(db, gid, opponent, 'ally'), 233287)
    for row in _help_rows(db, start):
        if row['starts'] < start + rules['war_length']:
            _check(row['ally'] != gid, 233321)
            _check(row['ally'] != opponent, 233380)
    return bool(_active(db, gid, opponent, 'rival'))


def alliance_opposed(db, first, second, scene, now):
    """A verified server hit credits the supported side, never an allied target."""
    if not _installed(db):
        return None
    sides = {}
    for row in _help_rows(db, now):
        if row['starts'] > now or row['scene'] not in (0, scene):
            continue
        record, mapping = sides.setdefault(row['id'], (row, {side: side for side in (row['host'], row['guest'])}))
        mapping[row['ally']] = row['side']
    for record, mapping in sides.values():
        if first in mapping and second in mapping and mapping[first] != mapping[second]:
            return record, mapping[first], mapping[second]


def enrich_guild(db, codec, tw, gid, result, now):
    """Only for members' GuildObj, never enrich the public directory with the bank."""
    if not _installed(db):
        return
    obj = result['__cc_guild__']
    obj['bank'] = bank_view(db, codec, tw, gid, tw.rows['guild_bank_type_stuffs'])
    obj['bank_event'] = {tag: [list(row) for row in db.execute(
        '''SELECT nickname,item,quantity,at FROM p12_bank_events
           WHERE gid=? AND action=? ORDER BY id DESC''', (gid, tag))] for tag in ('set', 'get')}
    obj['alliance_enemy'] = relations(db, codec, tw, gid, now)
    obj['guild_special_skill'] = dict(db.execute('SELECT skill,used FROM p12_war_skills WHERE gid=?', (gid,)))
    data = obj.setdefault('declare_war', {})
    data['avoid_war_start_ts'] = _avoid_start(db, gid)
    obj['declare_war_help_info'] = {}

    def detail(group):
        return dict(_MEDAL, gid=codec.wire(group), guild_name=store.guild(db, group)['name'])

    for row in _help_rows(db, now, gid):
        other = row['guest'] if row['side'] == row['host'] else row['host']
        if row['ally'] == gid:
            key = codec.wire(row['host']) + b'_' + codec.wire(row['guest'])
            obj['declare_war_help_info'][key] = dict(
                detail(gid), key=key, start_ts=row['starts'], space_no=row['scene'],
                alliance_info=detail(row['side']), opponent_info=detail(other))
            obj.setdefault('declare_war_ts_list', []).append([row['starts'], row['scene']])
        else:
            role = 'declare_war_info' if gid == row['host'] else 'be_declared_war_info'
            foe = other if row['side'] == gid else row['side']
            conflict = data.get(role, {}).get(codec.wire(foe))
            if conflict and conflict['ts'] == row['starts']:
                side = 'self_helped_guild' if gid == row['side'] else 'opponent_helped_guild'
                conflict.setdefault(side, {})[codec.wire(row['ally'])] = dict(_MEDAL)


def _relation_reply(db, tw, codec, gid, now):
    links = {gid}
    for source, peer, _, _, _, canceled in _links(db, gid, now, tw.get('guild_declare_war', 1)):
        if not canceled:
            links.update((source, peer))
    result = {}
    for group in links:
        record = store.guild(db, group)
        base = guild.guild_base(codec, record, store.members(db, group), set())
        wire = codec.wire(group)
        result[wire] = dict(gid=wire, base={k: base[k] for k in guild.LIST_FIELDS[4] if k in base},
                            alliance_enemy=relations(db, codec, tw, group, now, public=group != gid))
    return {'guild_list': result}


def _local_peer(db, gid, target):
    _check(gid != target, wars.SELF)
    peer = store.guild(db, target)
    _check(peer, wars.TARGET_MISSING)
    _check(peer['hostnum'] == store.guild(db, gid)['hostnum'], wars.CROSS)
    return peer


def _link_count(db, gid, kind, *, incoming=False):
    column = 'peer' if incoming else 'gid'
    return db.execute(f'SELECT COUNT(*) FROM p12_guild_relations WHERE {column}=? '
                      'AND kind=? AND canceled=0', (gid, kind)).fetchone()[0]


def _start_link(db, gid, target, kind, pid, now, rules):
    past = db.execute('SELECT canceled FROM p12_guild_relations WHERE gid=? AND peer=? AND kind=?',
                      (gid, target, kind)).fetchone()
    if past:
        _check(past[0], 233228 if kind == 'request' else guild.REQUEST_HANDLED)
        _check(now >= past[0] + rules['re_' + kind + '_cd'] * DAY, 233183 if kind == 'ally' else 233188)
    db.execute('INSERT OR REPLACE INTO p12_guild_relations VALUES(?,?,?,?,?,0)',
               (gid, target, kind, pid, now))


def change_relation(db, tw, pid, action, target, now, *, accept=None, expected=None):
    gid, title, _ = _member(db, pid, expected)
    _check(guild.permits(tw, title, 'add_ally_position'), wars.NO_AUTH)
    peer = _local_peer(db, gid, target)
    rules = tw.get('guild_declare_war', 1)
    db.execute("DELETE FROM p12_guild_relations WHERE kind='request' AND since<=?",
               (now - rules['ally_confirm_time'] * DAY,))
    if action in ('cancel_alliance', 'cancel_enemy'):
        kind = 'ally' if action == 'cancel_alliance' else 'rival'
        entry = _active(db, gid, target, kind)
        _check(entry, guild.REQUEST_HANDLED)
        _check(now >= entry[0] + rules[kind + '_delete_cd'] * DAY, 233289 if kind == 'ally' else 233290)
        if kind == 'ally':
            _check(not any({w['ally'], w['side']} == {gid, target} for w in _help_rows(db, now, gid)), 233295)
        for a, b in ((gid, target), (target, gid)) if kind == 'ally' else ((gid, target),):
            db.execute('UPDATE p12_guild_relations SET canceled=? WHERE gid=? AND peer=? AND kind=?',
                       (now, a, b, kind))
        return
    if action == 'reply_alliance_application':
        _check(_flag(accept))
        _check(db.execute("DELETE FROM p12_guild_relations WHERE kind='request' AND gid=? AND peer=?",
                          (target, gid)).rowcount == 1, 233229)
        if not accept:
            return
    _check(not _active(db, gid, target, 'ally'), 233287)
    if action == 'set_enemy':
        _check(min(peer['level'], store.guild(db, gid)['level']) >= rules['rival_guild_level'], 233291)
        _check(_link_count(db, gid, 'rival') < rules['rival_max'], 233189)
        _check(_link_count(db, target, 'rival', incoming=True) < rules['be_rival_max'], 233192)
        _start_link(db, gid, target, 'rival', pid, now, rules)
    else:
        _check(not _active(db, gid, target, 'rival') and not _active(db, target, gid, 'rival'), 233185)
        _check(not any(target in (w['host'], w['guest']) for w in
                       wars.current_wars(db, gid, now, future=True)), 233184)
        _check(_link_count(db, gid, 'ally') < rules['ally_max'], 233186)
        _check(_link_count(db, target, 'ally') < rules['ally_max'], 233187)
        if action == 'apply_alliance':
            _check(not _active(db, target, gid, 'request'), 233228)
            _check(_link_count(db, target, 'request', incoming=True) < rules['ally_apply_max'], 233227)
            canceled = db.execute("SELECT canceled FROM p12_guild_relations WHERE gid=? AND peer=? "
                                  "AND kind='ally'", (gid, target)).fetchone()
            _check(not canceled or now >= canceled[0] + rules['re_ally_cd'] * DAY, 233183)
            _start_link(db, gid, target, 'request', pid, now, rules)
            return
        _check(action == 'reply_alliance_application')
        _start_link(db, gid, target, 'ally', pid, now, rules)
        _start_link(db, target, gid, 'ally', pid, now, rules)
    db.execute("""DELETE FROM p12_guild_relations WHERE kind='request'
                  AND ((gid=? AND peer=?) OR (peer=? AND gid=?))""", (gid, target, gid, target))


def _war_between(db, gid, opponent, now):
    return next((r for r in wars.current_wars(db, gid, now)
                 if opponent in (r['host'], r['guest']) and opponent != gid), None)


def invite_allies(db, tw, codec, pid, opponent, now):
    gid, title, _ = _member(db, pid)
    _check(guild.permits(tw, title, 'add_ally_position'), wars.NO_AUTH)
    target = _local_peer(db, gid, opponent)
    current = _war_between(db, gid, opponent, now)
    _check(current, 233376)
    candidates = db.execute("""SELECT peer FROM p12_guild_relations WHERE gid=? AND kind='ally'
                               AND canceled=0""", (gid,)).fetchall()
    _check(candidates, 233373)
    notifications = {}
    for ally, in candidates:
        if _active(db, ally, opponent, 'ally'):
            continue
        old = db.execute('SELECT invited,accepted FROM p12_alliance_help WHERE war=? AND ally=?',
                         (current['id'], ally)).fetchone()
        if old and (old[1] or now < old[0] + tw.get('guild_declare_war', 1)['invite_cd']):
            continue
        db.execute('INSERT OR REPLACE INTO p12_alliance_help VALUES(?,?,?,?,0)',
                   (current['id'], ally, gid, now))
        for member in store.member_ids(db, ally):
            if guild.permits(tw, store.membership(db, member)[1], 'enter_ally_battle'):
                notifications[member] = dict(
                    alliance_gid=codec.wire(gid), opponent_gid=codec.wire(opponent),
                    alliance_name=store.guild(db, gid)['name'], opponent_name=target['name'],
                    space_no=current['scene'])
    _check(notifications, 233378)
    return notifications


def enter_alliance(db, tw, pid, ally, opponent, now):
    gid, title, _ = _member(db, pid)
    _check(guild.permits(tw, title, 'enter_ally_battle'), wars.NO_AUTH)
    _check(_active(db, gid, ally, 'ally'), 233293)
    _check(gid != opponent and not _active(db, gid, opponent, 'ally'), 233348)
    war = _war_between(db, ally, opponent, now)
    _check(war, 233292)
    rules = tw.get('guild_declare_war', 1)
    _check(not _avoiding(db, gid, now, rules), 233285)
    _check(not any(r['starts'] < war['ends'] for r in wars.current_wars(db, gid, now, future=True)), 233320)
    _check(not any(r['ally'] == gid and r['starts'] < war['ends'] for r in _help_rows(db, now, gid)), 233321)
    _check(db.execute('UPDATE p12_alliance_help SET accepted=? WHERE war=? AND ally=? '
                      'AND side=? AND accepted=0', (now, war['id'], gid, ally)).rowcount, 233292)
    _debit(db, gid, rules['single_map_fee_ally' if war['scene'] else 'ally_war_fee'], 233322)


def _avoid(db, tw, pid, member, now):
    gid, title, _ = _member(db, pid, member)
    rules = tw.get('guild_declare_war', 1)
    _check(guild.permits(tw, title, 'avoid_war_position'), wars.NO_AUTH)
    _check(not _avoiding(db, gid, now, rules), 233195)
    _check(not wars.current_wars(db, gid, now, future=True) and not _help_rows(db, now, gid), 233194)
    db.execute('INSERT OR REPLACE INTO p12_guild_avoid VALUES(?,?)', (gid, now))


def _war_in_scene(db, tw, pid, scene, now):
    gid, _, _ = _member(db, pid)
    _check(scene in tw.get('guild_declare_war', 1)['war_map'], wars.WRONG_SPACE)
    choices = wars.current_wars(db, gid, now) + [w for w in _help_rows(db, now, gid)
                                                if w['ally'] == gid and w['starts'] <= now]
    battle = next((w for w in choices if w['scene'] in (0, scene)), None)
    _check(battle, 233379)
    return battle


def revival_point(tw, scene, value):
    # dead_page_new:619-626; guild_declare_service:423-439. Only positions
    # with No=11 on this scene, snapping the wire float to the archived triple.
    _check(fair.location(value), wars.WRONG_SPACE)
    for row in tw.rows.get(f'spaces.s{scene}.navipoint', {}).values():
        if row.get('No') == 11 and all(math.isclose(x, y, rel_tol=1e-7, abs_tol=1e-6)
                                      for x, y in zip(value, row['position'])):
            return row['position']
    raise guild.GuildError(wars.WRONG_SPACE)


def _record_effects(data, tw, war, scene, members, numbers, now, *, level=False):
    """Store immutable beneficiaries and absolute expiry in the paid side state.

    guild_special_skill.guild_skill_buff uses buffs.rm_param. The level_buff
    from guild_battle2_base is scoped to this battle. No new client fields.
    """
    _check(members and now < war['ends'], wars.FORCE_TIME)
    grants = data.setdefault('effect_grants', {})
    for no in list(grants):
        if grants[no]['ends'] <= now or level and grants[no]['level']:
            del grants[no]
    effects = {}
    for no in numbers:
        battle_effects.apply(effects, tw, no, now, scene, battle=True,
                             duration=war['ends'] - now if level else None)
        _check(no in effects and effects[no].duration > 0, guild.NUM_INVALID)
        grants[no] = dict(start=now, scene=scene, level=level, members=sorted(members),
                          ends=min(war['ends'], now + effects[no].duration))


def _active_grants(db, pid, scene, space, binding, now):
    if not _installed(db):
        return []
    rows = db.execute('''SELECT s.war,s.gid,w.kind,w.map_id,s.data FROM p12_force_state s
        JOIN guild_conflicts w ON w.id=s.war JOIN guild_members m ON m.gid=s.gid
        WHERE m.pid=? AND w.closed=0 AND w.starts<=? AND w.ends>? AND w.scene IN (0,?)''',
                      (pid, now, now, scene))
    found = []
    for war, gid, kind, instance, raw in rows:
        if kind == 'force' and (instance != space or binding != (gid, war)):
            continue
        grants = _unpack(json.loads(raw)).get('effect_grants', {})
        for no, grant in grants.items():
            if (grant['scene'] == scene and pid in grant['members']
                    and grant['start'] <= now < grant['ends']):
                found.append((grant['start'], no, grant['ends']))
    return sorted(found)


async def recover_effects_locked(world, player, now):
    """Replay a committed grant on entry, never re-charge or extend it."""
    if player.pending or player.combat.dead:
        return
    pid, scene = player.session.char.id, player.actor.body.spaceno
    binding = wars._hub(world).participants.get(pid)
    grants = await world.app.db.chat(_active_grants, pid, scene, player.space_id, binding, now)
    effects = player.combat.effects.copy()
    for start, no, end in grants:
        if no not in effects or effects[no].start < start:
            battle_effects.apply(effects, world.tw, no, start, scene, battle=True, duration=end - start)
    if effects != player.combat.effects:
        await player.combat.commit(world, player, effects=effects, realtime=True, now=now)
        await world.flush_owner(player)
    player.guild_effect_epoch = player.view.epoch


def _skill(db, tw, codec, pid, scene, guest, skill, now, eligible):
    """guild_declare_service:295-329; avatar/guild:2884-2885,2970-2971.

    The request does not grant a hire or a skill. Only an existing GuildObj
    with a verified guest/skill relationship can authorize the operation.
    guild_special_skill[skill] is separate from guild_declare_war[1].
    SERVER_DRAFT_POLICY: charge the primary guild-funds line only. Do not
    substitute another currency or the unrelated generic cost array when
    a hire, level, price or entitlement is absent.
    """
    gid, title, _ = _member(db, pid)
    _check(guild.permits(tw, title, 'guild_skill'), wars.NO_AUTH)
    _check(_positive(guest) and _positive(skill) and skill in tw.rows['guild_special_skill'], 110096)
    battle = _war_in_scene(db, tw, pid, scene, now)
    info = guild.syn_data(db, codec, tw, pid, set(), now)['__cc_guild__']
    hired = info.get('force_info', {}).get('guest', {}).get(guest, {})
    _check(hired.get('visible') and hired.get('is_hire'), 109096)
    # b2_guild_force._guests stores only mutable hire state. Skill ownership
    # is declared on the corresponding guild_force_follower_info row.
    follower = tw.rows['guild_force_follower_info'].get(guest, {})
    _check(follower.get('guest_special_type') == 3 and skill in follower.get('guild_skill', ()), 110096)
    level = hired.get('level')
    row = tw.get('guild_special_skill', skill)
    costs = row.get('guild_skill_cost', ())
    _check(_positive(level) and level <= len(costs), 110096)
    _check(all(f'{no}_1' in tw.rows['buffs'] for no in row['guild_skill_buff']), 110096)
    previous = info['guild_special_skill'].get(skill)
    _check(not previous or now >= previous + row['guild_skill_cd'], 233261)
    _debit(db, gid, costs[level - 1], wars.SHORT_FUNDS)
    db.execute('INSERT OR REPLACE INTO p12_war_skills VALUES(?,?,?,?,?,?)',
               (gid, skill, guest, level, now, battle['id']))
    recipients = eligible.intersection(store.member_ids(db, gid))
    _check(pid in recipients, guild.NEED_REFRESH)
    data = _force_data(db, battle, gid)
    _record_effects(data, tw, battle, scene, recipients, row['guild_skill_buff'], now)
    db.execute('INSERT OR REPLACE INTO p12_force_state VALUES(?,?,?)', (battle['id'], gid, _dump(data)))
    return recipients


async def _notify_guilds(world, groups, skip=()):
    """Caller holds only the guild lock. Obtain a distinct member view per receiver."""
    for gid in groups:
        ids = await world.app.db.chat(store.member_ids, gid)
        await guild.broadcast(world, [pid for pid in ids if pid not in skip],
                              'rpc_notify_guild_syn_data', {})


async def _declaration_reply(world, player, action, code, info):
    if action == 'invite_alliance_to_war':
        await guild._send_locked(world, player, WAR_PREFIX + action + '_back', code, info)
    elif action in ('choose_revive_place', 'use_avoid_war_stuff'):
        if code:
            await pvp._push(world, player, pvp.client_tip(code))
        elif action == 'use_avoid_war_stuff':
            await guild._send_locked(world, player, 'rpc_notify_guild_syn_data', 0, info)
    else:
        await pvp._push(world, player, (WAR_PREFIX + action + '_back', code, info))


async def declaration(session, name, args):
    world, player = guild.actor(session)
    if player is None:
        return
    db, tw, codec, pid = world.app.db, world.tw, world.app.codec, session.char.id
    action = 'enter_alliance_battle' if name == ENTER else name.removeprefix(WAR_PREFIX)
    async with guild.guild_lock(world):
        notify, recipients, buffs = set(), {}, ()
        async with player.lock:
            if not guild.present(world, player) or player.pending:
                return
            now, scene = int(time.time()), player.actor.body.spaceno
            try:
                member = await db.chat(_member, pid)
                gid = member[0]
                _check(wars._level(tw, player.actor.body.level, 331), wars.NO_AUTH)
                if action == 'choose_revive_place':
                    from . import revive
                    await db.chat(_war_in_scene, tw, pid, scene, now)
                    _check(player.combat.dead and player.actor.properties.snapshot_root('attr', View.OWNER)['HP'] == 0,
                           wars.WRONG_SPACE)
                    pos = revival_point(tw, scene, args[0])
                    reason = await revive.revive(world, player, 'revive_nearest_place', now, guild_point=pos)
                    _check(not reason, wars.WRONG_SPACE)
                    return
                if action == 'use_avoid_war_stuff':
                    no = tw.get('guild_declare_war', 1)['avoid_war_item']

                    def debit(data):
                        _check(not pay(data, 0, {no: 1}), 233193)
                        return b'p12-avoid'

                    def commit(conn, entity, _):
                        _check(entity == pid)
                        _avoid(conn, tw, pid, member, now)

                    receipt = await world.change_locked(player, uuid4().hex, debit, extra_commit=commit)
                    await db.delivered(receipt)
                    notify.add(gid)
                    info = await guild.viewer_data(world, pid)
                elif action == 'use_guild_skill':
                    _check(not player.combat.dead, 233262)
                    online = guild.online(world)
                    eligible = {who for who, peer in online.items()
                                if not peer.pending and not peer.combat.dead
                                and peer.actor.body.spaceno == scene
                                and getattr(peer, 'space_id', None) == getattr(player, 'space_id', None)}
                    buffs = await db.chat(store.atomic, _skill, tw, codec, pid, scene, *args, now, eligible)
                    for who in buffs:
                        online[who].guild_effect_epoch = None
                    info = await guild.viewer_data(world, pid)
                elif action == 'enter_alliance_battle':
                    ally, foe = (guild.parse_id(world, value) for value in args)
                    _check(ally and foe)
                    await db.chat(store.atomic, enter_alliance, tw, pid, ally, foe, now)
                    await wars.refresh_opponents(world, now)
                    notify.update((ally, foe, gid))
                    info = await guild.viewer_data(world, pid)
                elif action == 'invite_alliance_to_war':
                    opponent = guild.parse_id(world, args[0])
                    _check(opponent, wars.TARGET_MISSING)
                    recipients = await db.chat(store.atomic, invite_allies, tw, codec, pid, opponent, now)
                    info = {}
                else:
                    if action != 'get_relationship_info':
                        target = guild.parse_id(world, args[0])
                        _check(target, wars.TARGET_MISSING)

                        def change(conn):
                            change_relation(conn, tw, pid, action, target, now, expected=member,
                                            accept=args[1] if len(args) > 1 else None)

                        await db.chat(store.atomic, change)
                        if action in ('reply_alliance_application', 'cancel_alliance'):
                            await wars.refresh_opponents(world, now)
                        notify.update((target, gid))
                    info = await db.chat(_relation_reply, tw, codec, gid, now)
            except guild.GuildError as exc:
                await _declaration_reply(world, player, action, exc.code, {})
                return
            await _declaration_reply(world, player, action, 0, info)
        await _notify_guilds(world, notify, (pid,))
        peers = guild.online(world)
        for member_id, invitation in recipients.items():
            if member_id in peers:
                await guild.send(world, peers[member_id], 'rpc_notify_guild_declare_war_alliance_invite_war',
                                 0, invitation)
        if buffs:
            for member_id in buffs:
                peer = peers.get(member_id)
                if not peer:
                    continue
                async with peer.lock:
                    if (not guild.present(world, peer) or peer.pending or peer.combat.dead
                            or peer.actor.body.spaceno != scene or peer.space_id != player.space_id):
                        continue
                    await recover_effects_locked(world, peer, now)
                    await pvp._push(world, peer, (WAR_PREFIX + 'guild_skill_notify', 0,
                                                  await guild.viewer_data(world, member_id)))


# friend_service:104-114,207,474-486,946-949,1192. friend_consts:6,8,36:
# E_ADD_ENEMY=1, status 1 is success. Unlike friends, enemies are one-way.
# The UI appends data unconditionally. Do not send a fabricated profile on
# failed requests or append a second entry for a repeated packet.
def record_enemy(db, tw, host, pid, target):
    _check(target and pid != target, chat_contract.SEND_ERRORS['invalid_target'])
    people = chat_store.profiles(db, host, (pid, target))
    _check(len(people) == 2, chat_contract.SEND_ERRORS['unknown_target'])
    if db.execute('SELECT 1 FROM p12_friend_enemies WHERE pid=? AND peer=?', (pid, target)).fetchone():
        return None
    count = db.execute('''SELECT count(*) FROM p12_friend_enemies e JOIN avatars a ON e.peer=a.id
                          WHERE e.pid=? AND a.remove_ts=0 AND e.hostnum=a.server_id''', (pid,)).fetchone()[0]
    _check(count < tw.get('friends', 1)['enemy_limit'], 2)
    db.execute('INSERT INTO p12_friend_enemies VALUES(?,?,?)', (pid, target, host))
    return people[target]


async def add_enemy(session, name, args):
    world, player = guild.actor(session)
    if player is None:
        return
    app, pid = session.app, session.char.id
    async with world.friends_lock, player.lock:
        if not guild.present(world, player) or player.pending:
            return
        try:
            target, host = guild.parse_id(world, args[0]), args[1]
            _check(type(host) is int and host == app.config.server_id, chat_contract.CROSS_SERVER)
            profile = await app.db.chat(store.atomic, record_enemy, world.tw, host, pid, target)
        except guild.GuildError as exc:
            if exc.code == 2:
                # FriendService.is_enemy_full reads the authoritative map directly.
                await chat_social.refresh(session)
            else:
                await pvp._push(world, player, pvp.client_tip(exc.code))
            return
        await chat_social.refresh(session)
        if profile:
            data = chat_social.info(target, profile, chat.roster(world), app.codec)
            await session.reply('friend_do_event', dict(event=1, errcode=chat_contract.FRIEND_OK, data=data))


# WanfaOptimizeService.ios_players_switch:501-519. Scope this to the current
# hall subscription, never reduce another player's view or affect seat/reward counts.
async def sit_limit(session, name, args):
    world, player = guild.actor(session)
    if player is None:
        return
    async with guild.guild_lock(world), player.lock:
        if not guild.present(world, player) or player.pending:
            return
        limit = args[0]
        if (type(limit) is not int or not 0 <= limit <= 30
                or player.actor.body.spaceno != world.tw.get('guild_sit_config', 588)['map_id']
                or not await world.app.db.chat(store.membership, session.char.id)):
            await pvp._push(world, player, pvp.client_tip(guild.PARA))
            return
        player.view.guild_sit_limit = limit
        await world.flush_owner(player)


def limit_sit_visibility(viewer, actors):
    limit = getattr(viewer.view, 'guild_sit_limit', None)
    if limit is None:
        return actors
    origin = viewer.actor.body.position
    others = [actor for actor in actors.values() if actor is not viewer.actor]
    others.sort(key=lambda a: (math.dist(origin, a.body.position), a.guid))
    return {a.guid: a for a in others[:limit]}


# guild_battle_service:319-355/412/442-482/502-517. guild_battle_command:
# 189-203,217-256 consumes team/no_team and posts team_leader/no_team.
# guild_consts:175/176/267/291-293. imp_guild_force_battle:19/39/196/204.
# guild_battle_info_handler:10-24/110-140 requires commander=[pid], level
# keyed by gid, 'ts' for command expiry. guild_battle_shop:113-118/328-349/
# 470-480/567/617-625/656-661 and money_consts:96-100 supply level, prices
# and resource types. guild_force_battle_effect[1] is selected by faction
# (npc/handlers/stronghold_handler:8-20,59-76). Effects are played by the
# client from owner_gid, never serialized as invented stronghold fields.
# SERVER_DRAFT_POLICY: use the current guild leader as initial commander.
# Re-check room membership and map identity on every operation. A pre-existing
# server offer/material/guest is required. The restricted shop and follower
# tables cannot be substituted with guild treasury, regular items or free buys.
FORCE_PREFIX = 'guild_force_battle_'
FORCE_GUEST = 'rpc_guild_force_battle_use_force_guest_skill'
FORCE = {FORCE_PREFIX + k: n for k, n in (
    ('buy_material', 2), ('change_commander', 1), ('get_team_info', 0), ('give_command', 1),
    ('interact_npc', 2), ('up_level', 0), ('use_material', 2))}
FORCE[FORCE_GUEST] = 1
BATTLE2_SCENE = 10005
NO_COMMAND, NO_RESOURCE, NO_MATERIAL = 116736, 116657, 116658
TEAM_EVENT = 'guild_battle_get_team_info'


def stronghold_effect(tw, owner, mine):
    key = 'mid' if not owner else 'blue' if owner == mine else 'red'
    row = tw.get('guild_force_battle_effect', 1)
    return row[key + '_group'], row.get(key + '_guodu', ())


def battle2_reward_plan(tw, battle, gid):
    """avatar/guild:171-172,4502-4548. Resolve only the *guild* chest
    templates of a closed 破阵 result. The 10004 夺宝 vault has independent
    rewards. No score-to-quantity guesses and no personal grants.
    """
    _check(battle['kind'] == 'force' and battle['scene'] == BATTLE2_SCENE
           and battle['closed'] and gid in (battle['host'], battle['guest']), wars.FORCE_TIME)
    row = tw.get('guild_battle2_rewards', 1)
    tiers = row['winner_treasure' if battle['winner'] == gid else 'loser_treasure']
    return tuple(row[f'treasure_{tier}'] for tier in tiers)


def _force_data(db, war, gid):
    row = db.execute('SELECT data FROM p12_force_state WHERE war=? AND gid=?', (war['id'], gid)).fetchone()
    if row:
        data = _unpack(json.loads(row[0]))
        if (store.membership(db, data['commander']) or (None,))[0] != gid:
            data['commander'] = store.guild(db, gid)['leader']
        return data
    return dict(commander=store.guild(db, gid)['leader'], resource={}, level=1, material={},
                cook_skill=[], shop={}, builds={}, interactions={})


def force_projection(db, codec, tw, war, gid):
    if not _installed(db) or gid not in (war['host'], war['guest']):
        return {}
    if war['closed']:
        if war['scene'] == BATTLE2_SCENE:
            battle2_reward_plan(tw, war, gid)
        return {'commander': []}
    data = _force_data(db, war, gid)
    wire = codec.wire(gid)
    return {'commander': [codec.wire(data['commander'])], 'level': {wire: data['level']},
            'resource': data['resource'], 'material': data['material'], 'cook_skill': {wire: data['cook_skill']}}


def _force_roster(world, membership, war, valid_ids):
    hub = wars._hub(world)
    players = {}
    for raw, peer in guild.online(world).items():
        if (raw in valid_ids and not peer.pending and peer.actor.body.spaceno == war['scene']
                and peer.space_id == war['map_id'] == hub.maps.get(war['id'])
                and hub.participants.get(raw) == (membership[0], war['id'])):
            players[peer.session.entity.wire_id] = peer
    return players


def _force_teams(world, roster):
    teams, solo, leaders = {}, [], {}
    for wire, peer in roster.items():
        group = world.teams.by_member.get(wire)
        if group is None or group.leader not in roster:
            solo.append(wire)
        elif group.leader == wire:
            members = {pid for pid in group.slots if pid in roster}
            total = sum(roster[k].actor.properties.snapshot_root('attr', View.OWNER).get('XIUWEI', 0)
                        for k in members)
            teams[group.tid] = dict(leader=wire, num=len(members), xiuwei=total)
            leaders[wire] = members
    return dict(team=teams, no_team=solo), leaders


def _force_command(tw, codec, war, gid, roster, teams, leaders, points, values, data, now):
    _check(type(values) is dict)
    raw = {guild.text(k): v for k, v in values.items()}
    _check(len(raw) == len(values) and raw.keys() <= {'pos', '2d_pos', 'command', 'sh_no', 'team_leader', 'no_team'})
    _check(now >= data.get('command_at', 0) + 2, 116975)
    pos, number = raw.get('pos'), raw.get('sh_no', -1)
    _check(fair.location(pos) and type(number) is int)
    targets = set()
    for field, eligible in (('team_leader', leaders), ('no_team', teams['no_team'])):
        requested = raw.get(field, [])
        _check(type(requested) in (list, tuple) and len(requested) <= len(roster))
        for wire in requested:
            _check(type(wire) is bytes and wire in eligible, guild.MEM_NOT_IN_GUILD)
            targets.update(leaders.get(wire, {wire}))
    _check(targets, 116973)
    if number == -1:
        command = 3
    else:
        _check(number in points, 116710)
        point = tw.get(wars._force_table(war['scene']) + '_stronghold_position', number)
        x, y, z = point['point_position']
        _check(math.dist(pos, (x, y - point['hight'], z)) <= point['radius'], 116710)
        owner = points[number].get('owner')
        group, _ = stronghold_effect(tw, owner, codec.wire(gid))
        _check(group, 116710)
        command = 2 if owner == codec.wire(gid) else 1
    _check(type(raw.get('command')) is int and raw['command'] == command)
    meta = tw.get('map', tw.get('scene_info', war['scene'])['map_no'])
    ox, _, oz = map(float, meta['offset'].split(';'))
    width, height = map(float, meta['real_lw'].split(';'))
    _check(0 <= pos[0] - ox <= width and 0 <= pos[2] - oz <= height, 116710)
    # Never forward a sender-chosen timestamp, screen position or arbitrary payload.
    output = {'pos': list(pos), 'sh_no': number, 'command': command, 'ts': now,
              '2d_pos': [int(pos[0] - ox), int(pos[2] - oz)]}
    duration = tw.get('guild_battle2_base', 1)['instructions_duration']
    data['command_at'] = now
    data['orders'] = {wire: order for wire, order in data.get('orders', {}).items()
                      if order['ts'] + duration > now}
    data['orders'].update({wire: output for wire in targets})
    return targets, output


def _force_buy(tw, data, action, args, now):
    """Use a server-authorized side offer. Neither count nor item ID is a price."""
    level = data['level']
    if action == 'up_level':
        buffs = tw.get('guild_battle2_base', 1)['level_buff']
        _check(1 <= level < len(buffs), guild.NUM_INVALID)
        matches = [row for row in data['shop'].values()
                   if row['button_type'] == 1 and level in row['level']]
        _check(len(matches) == 1, NO_RESOURCE)
        offer, count = matches[0], 1
    else:
        item, count = args
        _check(_positive(item) and _positive(count))
        offer = data['shop'].get(item)
        _check(offer and offer['button_type'] == 2 and level in offer['level'], NO_MATERIAL)
    _charge_offer(data, offer, count, now)
    if action == 'up_level':
        data['level'] += 1
    else:
        data['material'][item] = data['material'].get(item, 0) + count


def _charge_offer(data, offer, count, now):
    _check(now >= data.get('bought_at', 0) + 1, 1060063)
    amounts = defaultdict(int)
    for token, unit in offer['cost']:
        _check(token in range(1088, 1093) and _positive(unit), NO_RESOURCE)
        amounts[token] += unit * count
    _check(amounts and all(data['resource'].get(k, 0) >= cost for k, cost in amounts.items()), NO_RESOURCE)
    for token, amount in amounts.items():
        data['resource'][token] -= amount
    data['bought_at'] = now


def _use_material(tw, codec, war, gid, data, points, position, args, now):
    item, count_or_point = args
    _check(_positive(item) and _positive(count_or_point))
    offer = data['shop'].get(item)
    _check(offer and data['level'] in offer['level'], NO_MATERIAL)
    if offer['button_type'] == 3:  # guild_battle_shop:398/430 chooses a named point
        number, count = count_or_point, 1
    else:
        number, count = wars.point_at(tw, war, now, position), count_or_point
    _check(number in points, 116710)
    _check(points[number].get('owner') == codec.wire(gid), 116711)
    # guild_battle_service:319,332 and guild_battle_shop:328,394,428.
    # Button 3 directly builds at sh_no. It never purchases an inventory
    # stack. Button 2 remains reserved for actual buy_material offers.
    if offer['button_type'] == 3:
        row = tw.get('guild_battle2_shop', item)
        _check(war['scene'] == BATTLE2_SCENE and row['button_type'] == 3
               and data['builds'].get(number, {}).get(item, 0) < row['count_max'], 116974)
        _charge_offer(data, offer, count, now)
    else:
        _check(offer['button_type'] == 2 and data['material'].get(item, 0) >= count, NO_MATERIAL)
        data['material'][item] -= count
    built = data['builds'].setdefault(number, {})
    built[item] = built.get(item, 0) + count


def collect_resource(db, tw, war, gid, pid, area, key, now, cycle):
    """guild_battle2_interact.profit: (side token, amount, probability).
    Shared harvest is unique per area and refresh, including across restarts.
    Do not grant optional personal drops, buffs or kitchen bonuses here.
    """
    current = _force_current(db, pid, now, (gid, war['id']))[1]
    _check(current['scene'] == BATTLE2_SCENE, wars.FORCE_TIME)
    conf = tw.get('guild_battle2_interact', key)
    data = _force_data(db, current, gid)
    if not db.execute('INSERT OR IGNORE INTO guild_conflict_events VALUES(?,?,?,?,?)',
                      (war['id'], f'resource:{area}:{cycle}', gid, now, 'collect')).rowcount:
        return False
    for token, amount, chance in conf['profit']:
        _check(token.is_integer() and amount.is_integer() and 0 <= chance <= 1, NO_RESOURCE)
        if chance > wars.RANDOM.random():
            code = int(token)
            data['resource'][code] = data['resource'].get(code, 0) + int(amount)
    db.execute('INSERT OR REPLACE INTO p12_force_state VALUES(?,?,?)', (war['id'], gid, _dump(data)))
    return True


def _force_guest(tw, war, title, follower, data, now):
    # delivery_guild_battle_consts:7-16; delivery_guild_battle_service:47-80,
    # 91-101. avatar/guild:2970-2971 and imp_guild_force_battle_guest:105-120
    # require a visible hire. Buff caps do not identify a guest's skill.
    _check(guild.permits(tw, title, 'skill_cook'), 148023)
    _check(war['scene'] == BATTLE2_SCENE, 148032)
    _check(type(follower) is int and follower == 34, 148031)
    guest = data.get('guest', {}).get(follower)
    _check(guest and guest.get('visible') and guest.get('is_hire'), 148026)
    step = data['pozhen_step']
    maximum = tw.get('guild_force_battle_guest_buff', step)['buff_max_level']
    level = min(guest['level'], maximum)
    skill = guest.get('skills', {}).get(level)
    _check(skill and skill.get('skill') and skill.get('button') in skill['skill'], 148026)
    _check(now < war['starts'] + skill['time'] * 60, 148027)
    _check(not set(skill['skill']).intersection(data['cook_skill']), 148025)
    data['cook_skill'].extend(skill['skill'])


def npc_gift(tw, npc, item):
    """npc_func:1987-1988,2313 dispatches function 921 with param[0].
    npcs[22473..22480] gives the item to the player (button text 多谢).
    The three stuff_items are temporary, mutually exclusive skill items.
    """
    _check(_positive(npc) and _positive(item), NO_MATERIAL)
    source = tw.rows['npcs'].get(npc, {})
    _check(source.get('button_1_function') == 921 and source.get('button_1_params') == (item,),
           NO_MATERIAL)
    row = tw.get('stuff_items', item)
    _check(row.get('change_space_des') and row.get('unstorge') and row.get('apply_skill_deduct')
           and row.get('mutex_group_max_num') == 1 and row.get('add_buff'), NO_MATERIAL)
    return row


async def _npc_gift(world, player, war, binding, args, now):
    """SERVER_DRAFT_POLICY: one delivery per NPC instance and participant.
    Apply the verified temporary buffs for the shorter of their own duration
    and the battle window. Never persist a scene-only skill in the main bag.
    """
    from . import combat
    eid, item = args
    _check(type(eid) is bytes and _positive(item), guild.PARA)
    actor = next((m.actor for m in player.view.members.values()
                  if m.actor.entity.wire_id == eid and m.actor.entity.kind == 'Npc'), None)
    _check(actor and war['scene'] == BATTLE2_SCENE and world.candidates(
           war['scene'], viewer=player).get(actor.guid) is actor
           and math.dist(player.actor.body.position, actor.body.position) <= NPC_RADIUS, 116710)
    row = npc_gift(world.tw, actor.template, item)
    effects = player.combat.effects.copy()
    duration = min(war['ends'] - now,
                   *(world.tw.get('buffs', f'{no}_1').get('rm_param', math.inf) for no in row['add_buff']))
    for no in row['add_buff']:
        battle_effects.apply(effects, world.tw, no, now, war['scene'], duration=duration, battle=True)
        _check(no in effects, NO_MATERIAL)

    def commit(conn, pid, saved):
        member, current, _ = _force_current(conn, pid, now, binding)
        data = _force_data(conn, current, member[0])
        granted = data['interactions'].setdefault(pid, {})
        _check(eid not in granted and all(value['expires'] <= now or value['group'] != row['mutex_group']
                                         for value in granted.values()), row['mutex_item_tips'])
        granted[eid] = dict(item=item, group=row['mutex_group'], expires=now + duration)
        conn.execute('INSERT OR REPLACE INTO p12_force_state VALUES(?,?,?)',
                     (current['id'], member[0], _dump(data)))

    receipt = await player.combat.commit(world, player, effects=effects, extra_commit=commit)
    await combat.finish(world, player, receipt)
    await pvp._push(world, player, ('guild_force_battle_refresh_interact',))


def _force_current(db, pid, now, binding):
    member = _member(db, pid)
    _check(binding and member[0] == binding[0] and member[1] != guild.APPRET, wars.FORCE_TIME)
    war = next((w for w in wars.current_wars(db, member[0], now, 'force') if w['id'] == binding[1]), None)
    _check(war, wars.FORCE_TIME)
    ids = {p for p, in db.execute('''SELECT m.pid FROM guild_conflict_members c
                JOIN guild_members m ON m.pid=c.pid AND m.gid=c.gid
                WHERE c.war=? AND m.gid=?''', (war['id'], member[0]))}
    _check(pid in ids, wars.FORCE_TIME)
    return member, war, ids


def _force_write(db, tw, codec, pid, binding, roster, teams, leaders, action, args,
                 position, now):
    member, war, valid = _force_current(db, pid, now, binding)
    gid, title, _ = member
    _check(roster <= {codec.wire(k) for k in valid}, guild.NEED_REFRESH)
    data = _force_data(db, war, gid)
    if war['scene'] == BATTLE2_SCENE:
        from .b2_guild_force import battle_shop
        data['shop'] = battle_shop(tw)
    for_wire, command = set(), None
    if action != FORCE_GUEST:
        _check(pid == data['commander'], NO_COMMAND)
    if action == 'change_commander':
        wire = args[0]
        _check(type(wire) is bytes and wire in roster, guild.MEM_NOT_IN_GUILD)
        _check(wire != codec.wire(pid), 116713)
        data['commander'] = codec.parse(wire)
    elif action in ('give_command', 'use_material'):
        points = wars.strongholds(db, codec, tw, war, now)
        if action == 'give_command':
            for_wire, command = _force_command(
                tw, codec, war, gid, roster, teams, leaders, points, args[0], data, now)
        else:
            _use_material(tw, codec, war, gid, data, points, position, args, now)
    elif action in ('up_level', 'buy_material'):
        _force_buy(tw, data, action, args, now)
        if action == 'up_level':
            no = tw.get('guild_battle2_base', 1)['level_buff'][data['level'] - 1]
            _record_effects(data, tw, war, war['scene'], {codec.parse(key) for key in roster},
                            (no,), now, level=True)
    elif action == FORCE_GUEST:
        _force_guest(tw, war, title, args[0], data, now)
    else:
        _check(action == 'get_team_info')
        return set(), None, {}
    db.execute('INSERT OR REPLACE INTO p12_force_state VALUES(?,?,?)', (war['id'], gid, _dump(data)))
    return for_wire, command, force_projection(db, codec, tw, war, gid)


async def _force_error(world, player, action, code):
    if action == 'change_commander':
        message = ('guild_force_battle_change_commander_notify', {'errcode': code})
    elif action == 'get_team_info':
        message = ('rpc_guild_battle_do_event', dict(errcode=code, event=TEAM_EVENT,
                                                     data={'team': {}, 'no_team': []}))
    elif action == FORCE_GUEST:
        # imp_delivery_guild_battle:15-20 reads e_c, not errcode.
        message = ('rpc_delivery_guild_battle_do_event', {'e_c': code, 'data': {}})
    else:
        message = pvp.client_tip(code)
    await pvp._push(world, player, message)


async def force(session, name, args):
    world, player = guild.actor(session)
    if player is None:
        return
    action = name.removeprefix(FORCE_PREFIX)
    db, tw, codec, pid = world.app.db, world.tw, world.app.codec, session.char.id
    async with guild.guild_lock(world):
        async with player.lock:
            if not guild.present(world, player) or player.pending:
                return
            now = int(time.time())
            hub = wars._hub(world)
            binding = hub.participants.get(pid)
            try:
                _check(not player.combat.dead, wars.FORCE_TIME)
                member, war, valid = await db.chat(_force_current, pid, now, binding)
                roster = _force_roster(world, member, war, valid)
                _check(session.entity.wire_id in roster, wars.FORCE_TIME)
                teams, leaders = _force_teams(world, roster)
                if action == 'interact_npc':
                    await _npc_gift(world, player, war, binding, args, now)
                    return
                targets, command, updates = await db.chat(
                    store.atomic, _force_write, tw, codec, pid, binding, set(roster), teams, leaders,
                    action, args, tuple(player.actor.body.position), now)
                if action == 'up_level':
                    for peer in roster.values():
                        peer.guild_effect_epoch = None
            except guild.GuildError as exc:
                await _force_error(world, player, action, exc.code)
                return
            if action == 'get_team_info':
                await pvp._push(world, player, ('rpc_guild_battle_do_event',
                                                dict(errcode=0, event=TEAM_EVENT, data=teams)))
                return
            if action in ('change_commander', FORCE_GUEST):
                await _force_error(world, player, action, 0)
        for wire, peer in roster.items():
            async with peer.lock:
                if (not guild.present(world, peer) or peer.pending or peer.space_id != war['map_id']
                        or hub.participants.get(peer.session.char.id) != binding):
                    continue
                if command:
                    if wire in targets:
                        await pvp._push(world, peer, ('rpc_guild_battle_receive_command_notice', command))
                else:
                    if action == 'up_level':
                        await recover_effects_locked(world, peer, now)
                    await pvp._push(world, peer, ('rpc_guild_force_battle_service', updates))


# BattleFieldService:605-609/818-846, BattleFieldNewService:613-617/832-859
# (both send battlefield_add_level_map), BattleMobaService:45-113/574-660/
# 948-965 and FairLunjianService:233-244. Errcode 129303 opens the short
# confirmation with tid/group_id, event 34 supplies both sides, 39 refreshes
# the old participants. battlefield{,_moba}_consts:26 report event is 19.
# SERVER_DRAFT_POLICY: never infer penalties from an unverified hangup or
# report. The room clock bounds idle seconds. Match at the original level
# first. Only a consenting lower-level party may join the higher bracket.
# An offline MOBA slot can be offered to a waiting solo after start_kick_time;
# replace the slot only on fresh server-side checks and explicit acceptance.
BATTLE = {key + '_' + action: n for key in sync.FIELDS
          for action, n in (('add_hangup_time', 2 if key == 'battlefield_moba' else 1),
                            ('report', 1))}
BATTLE.update({key + '_' + action: 0 for key in sync.FIELDS[:2]
               for action in ('add_heal', 'remove_heal')})
BATTLE.update(battlefield_add_level_map=0, battlefield_moba_add_level_map=0,
              battlefield_moba_end_hangup=0, rpc_battlefield_moba_select_supplement=3,
              battlefield_new_exchange_buff=2, chiji_add_fake_dead_buff=1,
              rpc_chiji_gauanzhan_equips=1, rpc_chiji_guanzhan_avatar=1,
              rpc_chiji_single_horse_mount_down=0, fair_lunjian_all_map_bucket=0)
EXPANSION = {'battlefield_add_level_map': ('battlefield', 'battlefield_new'),
             'battlefield_moba_add_level_map': ('battlefield_moba',),
             'fair_lunjian_all_map_bucket': ('1v1', '3v3')}
SUPPLEMENT = 'rpc_battlefield_moba_select_supplement'
ASK_MAP = {'battlefield': 'rpc_battlefield_ask_to_add_map',
           'battlefield_new': 'rpc_battlefield_ask_to_add_map',
           'battlefield_moba': 'rpc_battlefield_moba_ask_to_add_map',
           '1v1': 'rpc_fair_lunjian_ask_to_add_map', '3v3': 'rpc_fair_lunjian_ask_to_add_map'}


def match_rule(tw, key):
    """match_manager:357. Bind the authorized play, not every indexed mode.

    124 has IDs 10 and 15. battle_grounds_config[1].match_id selects 10.
    272's common solo mode 27 drives its scene events separately from
    BattleMobaService.do_match and the dedicated battlefield_map team limit.
    """
    fair.require(key in (pvp.CHIJI, pvp.MOBA), fair.CLOSED)
    play = pvp.PLAY[key]
    choices = tw.get('match_param_multi', play)
    fair.require(choices['gameplay_id'] == play and tw.get('play_index', play)['require_level'] <= 129,
                 fair.CLOSED)
    if key == pvp.CHIJI:
        number = tw.get(pvp.GROUND, 1)['match_id']
    else:
        first = tw.get('zhulu_time', 1)['first_event']
        number = next((n for n in choices['match_id']
                       if tw.get('match_param', n).get('trigger_gameplay_event') == first), None)
    fair.require(number in choices['match_id'], fair.CLOSED)
    row = tw.get('match_param', number)
    fair.require(row['gameplay_id'] == play and row['id'] == number, fair.CLOSED)
    return row


def _leader(entry):
    return next((p for p in entry.peers if not entry.group or p.session.entity.wire_id == entry.group.leader), None)


def _expand(world, player, hub, name, now):
    entry = hub.queue.get(player.session.char.id)
    fair.require(entry and entry.key in EXPANSION[name] and pvp._queued(world, entry, now), fair.NOT_QUEUED)
    fair.require(player is _leader(entry), fair.NOT_LEADER)
    fair.require(getattr(entry, 'asked_to_expand', False), fair.NOT_QUEUED)
    entry.expand_levels = True


def _vacancy(world, hub, entry, now):
    if entry.key != pvp.MOBA or len(entry.peers) != 1 or entry.group:
        return None
    cfg = world.tw.get('zhulu_reborn_param', 1)
    for room in hub.rooms.values():
        if (room.key != pvp.MOBA or room.phase != pvp.FIGHT or room.band != entry.band
                or now + cfg['time_buru'] >= room.deadline):
            continue
        for m in room.members.values():
            if m.player is None and not m.left and not getattr(m, 'replaced', False):
                if not hasattr(m, 'away_since'):
                    m.away_since = now
                if now >= m.away_since + cfg['start_kick_time']:
                    return room, m
    return None


async def expand_queue(world, hub, now):
    """Called under P11's hub lock, after ordinary matching."""
    queued = tuple(dict.fromkeys(hub.queue.values()))
    expanded = defaultdict(list)
    promised = set()
    for entry in queued:
        if entry.key not in ASK_MAP or not pvp._queued(world, entry, now):
            continue
        leader = _leader(entry)
        if getattr(entry, 'expand_levels', False):
            expanded[entry.key].append(entry)
        elif not getattr(entry, 'asked_to_expand', False):
            wait = (world.tw.get(fair.ROOT, 1)['match_expand_time_1'] if entry.key in fair.MODES else
                    world.tw.get('battlefield_map', pvp.MAP[entry.key])['pool_1_wait_time'])
            if now >= entry.queued + wait:
                entry.asked_to_expand = True
                async with leader.lock:
                    await pvp._push(world, leader, (ASK_MAP[entry.key],))
        if entry.key != pvp.MOBA:
            continue
        previous = getattr(entry, 'offer', None)
        if previous and previous[2] > now:
            promised.add(previous[1])
            continue
        vacant = _vacancy(world, hub, entry, now)
        if vacant and vacant[1] not in promised and (not previous or previous[1] is not vacant[1]):
            room, missing = vacant
            promised.add(missing)
            entry.offer = room, missing, now + world.tw.get('zhulu_reborn_param', 1)['time_buru']
            async with leader.lock:
                await pvp._push(world, leader, pvp._event(
                    pvp.MOBA, 1, dict(tid=world.app.codec.wire(room.raw), group_id=missing.camp), 129303))
    for key, willing in expanded.items():
        for band in sorted({e.band for e in queued if e.key == key}):
            higher = [e for e in queued if e.key == key and e.band == band
                      and hub.queue.get(e.peers[0].session.char.id) is e]
            lower = [e for e in willing if e.band < band and hub.queue.get(e.peers[0].session.char.id) is e]
            if not higher or not lower:
                continue
            eligible = sorted(higher + lower, key=lambda item: item.queued)
            chosen = pvp._select(world.tw, eligible, now)
            if (chosen and any(e in higher for _, e in chosen) and any(e in lower for _, e in chosen)
                    and all(pvp._queued(world, e, now) for _, e in chosen)):
                await pvp._open(world, chosen, now)


async def _supplement(world, hub, player, args, now):
    accept, tid, side = args
    raw = player.session.char.id
    entry = hub.queue.get(raw)
    fair.require(entry and entry.key == pvp.MOBA and entry.peers == (player,)
                 and pvp._queued(world, entry, now), fair.NOT_QUEUED)
    offer = getattr(entry, 'offer', None)
    fair.require(offer and _flag(accept) and type(side) is int and type(tid) is bytes, fair.INVALID)
    room, missing, expires = offer
    fair.require(expires > now and room.phase == pvp.FIGHT and now < room.deadline
                 and hub.rooms.get(room.raw) is room and missing.camp == side
                 and tid == world.app.codec.wire(room.raw) and room.members.get(missing.raw) is missing
                 and missing.player is None and hub.by_pid.get(missing.raw) is room, fair.NOT_FIGHTING)
    entry.offer = room, missing, now
    if not accept:
        return
    fresh = pvp._assemble(world, pvp.MOBA, [(side, entry)], now).members[raw]
    fresh.supplement = True
    buff = world.tw.get('zhulu_reborn_param', 1)[f'buff_for{3000 + side}']
    battle_effects.apply(fresh.effects, world.tw, buff, now, room.scene, battle=True)
    original = room.members
    # recover_locked runs under the character lock. Publish both ID indices
    # together before yielding so a reconnect cannot index a removed member.
    fair.require(missing.raw not in guild.online(world), fair.NOT_FIGHTING)
    room.members = {raw if m is missing else k: fresh if m is missing else m for k, m in original.items()}
    hub.by_pid.pop(missing.raw)
    hub.by_pid[raw] = room
    try:
        await pvp._transfer_locked(world, room, fresh)
    except BaseException:
        room.members = original
        hub.by_pid.pop(raw, None)
        hub.by_pid[missing.raw] = room
        raise
    pvp._drop(hub, entry)
    room.touch(39)
    sides = {k.removeprefix('battle_'): v for k, v in pvp._sides(room, fresh).items()}
    await pvp._push(world, player, pvp._event(pvp.MOBA, 34, dict(sides, idx=side)))


def _report(world, room, member, target):
    # errcode.py:2190-2192 limits reports to another member of the same camp.
    raw = guild.parse_id(world, target)
    peer = room.members.get(raw)
    fair.require(peer and peer is not member and peer.camp == member.camp and not peer.left, 108896)
    reports = getattr(member, 'reports', {})
    fair.require(peer.wire not in reports, 108895)
    member.reports = {**reports, peer.wire: 1}
    return pvp._event(room.key, 19, {'pid': peer.wire}, 108894)


def _hangup(tw, room, member, args, now):
    seconds, *flags = args
    fair.require(type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0)
    elapsed = now - room.starts
    if room.key == pvp.MOBA:
        fair.require(_flag(flags[0]))
        elapsed -= tw.get('zhulu_reborn_param', 1)['guaji_delay']
    old = getattr(member, 'hangup_seconds', 0)
    # Only elapsed seconds since the last accepted sample can be counted.
    elapsed = min(elapsed, now - getattr(member, 'idle_sample', room.starts))
    delta = min(int(seconds), max(0, int(elapsed)))
    if delta:
        member.hangup_seconds = old + delta
        member.idle_sample = now
    if flags and flags[0]:
        member.hung_up = False
    elif flags and delta and not getattr(member, 'hung_up', False):
        member.hung_up = True
        return pvp._event(pvp.MOBA, 33, {})


def _in_heal(tw, room, member):
    # battle_field_handler:205-226 explicitly tests horizontal distance.
    cfg = tw.get(room.key + '_space', 1)
    serial = cfg['life_buff_pos'][member.camp - 1]
    x, _, z = tw.get(f'spaces.s{room.scene}.navipoint', serial)['position']
    pos = member.player.actor.body.position
    return math.hypot(pos[0] - x, pos[2] - z) <= cfg['life_buff_radius']


def _heal(tw, room, member, enter, now):
    no = tw.get(room.key + '_space', 1)['life_buff_no']
    if not enter:
        member.effects.pop(no, None)
        return
    fair.require(_in_heal(tw, room, member), 108040)
    if no not in member.effects:
        battle_effects.apply(member.effects, tw, no, now, room.scene, battle=True)
        member.heal_ticks = {'HP': now, 'MP': now}


def _heal_tick(world, room, member, now):
    tw = world.tw
    no = tw.get(room.key + '_space', 1)['life_buff_no']
    if no not in member.effects:
        return
    if not pvp._can_act(world, room, member, now) or not _in_heal(tw, room, member):
        _heal(tw, room, member, False, now)
        room.touch()
        return
    # buffs[9000_1].timer_add_{HP,MP}_RATE is (interval, fraction).
    for resource in ('HP', 'MP'):
        interval, rate = member.effects[no].row['timer_add_' + resource + '_RATE']
        periods = int((now - member.heal_ticks[resource]) // interval)
        if periods <= 0:
            continue
        member.heal_ticks[resource] += periods * interval
        maximum = member.maximum if resource == 'HP' else member.attrs['MP_MAX']
        before = member.hp if resource == 'HP' else member.attrs['MP']
        after = min(maximum, before + int(maximum * rate) * periods)
        if after == before:
            continue
        if resource == 'HP':
            member.hp = after
        else:
            member.attrs = dict(member.attrs, MP=after)
        room.touch()


def _field_buffs(tw, room, member):
    config = tw.get(room.key + '_buffs', 1)
    pool = set(config.get('buff_a_no', ())) | set(config.get('buff_b_no', ()))
    return {no: fx for no, fx in member.effects.items() if no in pool}


def collect_field_buff(tw, room, member, no, now):
    # battle_field_buff.py:319-326/352-372: three active slots, then one
    # exchange candidate. Do not promote arbitrary buff IDs from the RPC.
    if room.key == pvp.NEW:
        active = _field_buffs(tw, room, member)
        if no not in active and len(active) >= 3:
            member.alternative = no, now + tw.get('battlefield_new_buffs', 1)['buff_time']
            return
    battle_effects.apply(member.effects, tw, no, now, room.scene, battle=True)


def _exchange(tw, room, member, old, new, now):
    candidate = getattr(member, 'alternative', None)
    active = _field_buffs(tw, room, member)
    fair.require(_positive(old) and _positive(new) and candidate and candidate[0] == new
                 and candidate[1] > now and old in active and new not in active, 108039)
    fair.require(active[old].start + active[old].duration > now, 108039)
    trial = member.effects.copy()
    del trial[old]
    battle_effects.apply(trial, tw, new, now, room.scene, battle=True)
    fair.require(new in trial, 108039)
    member.effects = trial
    member.hp = min(member.hp, member.maximum)
    member.alternative = None


def project_battle(tw, room, member, patch):
    if room.key not in sync.FIELDS:
        return
    field = patch[room.key]
    field['hangup_time'] = getattr(member, 'hangup_seconds', 0)
    field['report'] = dict(getattr(member, 'reports', {}))
    if room.key == pvp.MOBA:
        field['is_supplement'] = int(getattr(member, 'supplement', False))
    else:
        field['in_heal'] = tw.get(room.key + '_space', 1)['life_buff_no'] in member.effects
        if room.key == pvp.NEW:
            field['effective_buffs'] = {no: int(fx.start + fx.duration)
                                        for no, fx in _field_buffs(tw, room, member).items()}
            field['alternative_buff'] = (getattr(member, 'alternative', None) or (0,))[0]


def open_zhulu(world, room):
    """match_param[27] -> wanfa_events[272_101/102/103/108].

    The common score graph 272_1..5 reaches two calculation IDs. They are
    not player rewards. The local P11 timer and result accounting stay
    separate. The loaded interaction is replaced by P11's first tactic wave.
    """
    from hjyy.protocol.entity_id import new_id
    from hjyy.sync import p11_pvp_guild as fields
    from hjyy.sync.engine import Properties
    from hjyy.sync.live import LIVE_VERSION
    from .visibility import Actor, Stationary
    tw = world.tw
    match = match_rule(tw, room.key)
    play, start = match['gameplay_id'], match['trigger_gameplay_event']

    def event(index):
        row = tw.get('wanfa_events', f'{play}_{index}')
        fair.require(row['gameplay_id'] == play, fair.DB_ERROR)
        return row

    entry, = event(start)['post_event']
    scene = event(entry)
    fair.require(scene['e2_fuben_id'] == room.scene and scene['e2_fuben_navi'] ==
                 tw.get('zhulu_time', 1)['chuansong_start'], fair.DB_ERROR)
    opening = [event(n) for n in scene['post_event']]
    sides = next(row for row in opening if row['type'] == 55)
    for camp, buff in zip(sides['e55_new_team'], sides['e55_new_team_buff']):
        fair.require(buff == tw.get('zhulu_reborn_param', 1)[f'buff_for{camp}'], fair.DB_ERROR)
    point = next(row for row in opening if row['type'] == 25)
    fair.require(point['e25_entity'] == tw.get('common_plays', 25)['id'], fair.DB_ERROR)
    serial = point['e25_position']
    location = tw.get(f'spaces.s{room.scene}.interactPointStuff', serial)
    part = f"{location['No']}_{location['state']}"
    fair.require(part == tw.get('zhulu_warcraft', 1)['initial_bingfa'], fair.DB_ERROR)
    if location['is_loaded']:
        entity = world.app.entity('InteractComEntity', new_id())
        props = Properties(entity.guid, fields.WARCRAFT, LIVE_VERSION, dict(
            No=part, Origin_No=location['No'], com_serial_id=serial))
        room.points[serial] = Actor(entity, props, Stationary(location['position'], location['orientation']),
                                    serial, location['No'])
        room.buffs[serial] = part
    common, pending = {}, [1]
    while pending:
        key = pending.pop()
        if key not in common:
            item = tw.get('wanfa_common_events', f'{play}_{key}')
            fair.require(item['gameplay_id'] == play, fair.DB_ERROR)
            common[key] = item
            pending.extend(item.get('post_event', ()))
    room.zhulu_calculations = tuple(sorted(row['calculate_no'] for row in common.values()
                                           if row['type'] == 68))
    fair.require(len(room.zhulu_calculations) == match['group_number'], fair.DB_ERROR)
    room.zhulu_traps = tuple(row for row in tw.rows[f'spaces.s{room.scene}.trap'].values()
                             if row.get('always_live') and row.get('type') == 6)


def _in_trap(member, row):
    x, y, z = member.player.actor.body.position
    tx, ty, tz = row['position']
    return (row['jiaohu_buff_must'] in member.effects and abs(y - ty) <= row['height']
            and math.hypot(x - tx, z - tz) <= row['radius'])


def advance_room(world, room, now):
    """P11 room event loop owns the lock. No client position or clock here."""
    if room.phase != pvp.FIGHT or now >= room.deadline:
        return
    for member in room.members.values():
        if room.key in (pvp.OLD, pvp.NEW):
            _heal_tick(world, room, member, now)
            if getattr(member, 'alternative', None) and (not member.hp or member.alternative[1] <= now):
                member.alternative = None
                room.touch()
        elif room.key == pvp.MOBA:
            if member.player is None:
                if not hasattr(member, 'away_since'):
                    member.away_since = now
            elif hasattr(member, 'away_since'):
                del member.away_since


def _pretending(world, room, member, now):
    # battle_ground_fake_die_helper:27-40 checks player.entity_server.emotion.fake_dead.
    # Only P10's accepted, current-epoch 装死 action (13/126), never chiji.fake_dead
    # (actual downed state), is a valid source of this interaction.
    if not pvp._can_act(world, room, member, now):
        return False
    from . import p10_scene
    data = p10_scene.local(world, member.player)
    return bool(data.emotion and data.emotion[0] in world.tw.get(pvp.GROUND, 1)['zhuangsi']
                and data.emotion[2] > time.monotonic())


async def _show_emotion(world, room, viewer, now):
    # other_avatar/emotion.py:20 is public. Never project emotion.unlock_emotions.
    from generated import common_pb2 as pb
    from hjyy.protocol.area_props import assignments
    from .visibility import frame
    player = viewer.player
    shown = getattr(viewer, 'seen_emotions', {})
    current = {}
    for other in room.members.values():
        if other is viewer or not pvp._present(world, room, other):
            continue
        actor = other.player.actor
        subscription = player.view.members.get(actor.guid)
        if getattr(subscription, 'actor', None) is not actor:
            continue
        active = _pretending(world, room, other, now)
        if active:
            current[actor.guid] = subscription
        before = shown.get(actor.guid) is subscription
        if before != active:
            packet = pb.AoiProp(guid=actor.guid)
            # The observer snapshot omits the private emotion root. Initialize
            # its public projection before any child updates can target it.
            packet.props.extend(assignments({'emotion': {'fake_dead': active}}))
            async with movement_delivery(player.session):
                await player.session.conn.send(*frame('update_aoi_props', packet))
    viewer.seen_emotions = current


async def move_in_room(world, room, now):
    """SERVER_DRAFT_POLICY: use only always_live type-6 teleports with the
    matching camp buff. Respect server movement limits and room membership.
    Follow a living teammate only while spectating after server-confirmed death.
    """
    if room.phase != pvp.FIGHT or room.key not in (pvp.CHIJI, pvp.MOBA) or now >= room.deadline:
        return
    for member in room.members.values():
        if not pvp._present(world, room, member):
            continue
        player = member.player
        async with player.lock:
            if member.player is not player or not pvp._present(world, room, member):
                continue
            if room.key == pvp.CHIJI:
                await _show_emotion(world, room, member, now)
                other = room.members.get(getattr(member, 'watching', None))
                if other and not member.hp and other.hp and pvp._present(world, room, other):
                    await _watch_pose(world, member, other)
            elif pvp._can_act(world, room, member, now):
                for row in getattr(room, 'zhulu_traps', ()):
                    if _in_trap(member, row):
                        await world.transform_locked(player, row['chuansong_zuobiao'],
                                                     row['chuansong_chaoxiang'], source='zhulu')
                        battle_effects.apply(member.effects, world.tw, row['trigger_buff'], now,
                                             room.scene, battle=True)
                        member.last_position = tuple(player.actor.body.position)
                        room.touch()
                        break


def _fake_dead(world, room, member, raw, now):
    # battle_grounds_fake_die_handler:17-21 targets the active player ID.
    # SERVER_DRAFT_POLICY: stun only the collector, once per verified action.
    # Use the configured buff's displayed milliseconds when no TTL is supplied.
    from . import p10_scene, p10_scene_actions
    other = room.members.get(raw)
    fair.require(pvp._can_act(world, room, member, now) and other and other is not member
                 and _pretending(world, room, other, now), 127151)
    fair.require(not other.player.lock.locked(), fair.BUSY)
    actor = other.player.actor
    subscription = member.player.view.members.get(actor.guid)
    fair.require(getattr(subscription, 'actor', None) is actor and
                 math.dist(actor.body.position, member.player.actor.body.position) <= 2.5, fair.FAR)
    no = world.tw.get(pvp.GROUND, 1)['fake_dead_buff']
    row = world.tw.get('buffs', f'{no}_1')
    duration = row.get('rm_param') or row['UI_font_display'] / 1000
    battle_effects.apply(member.effects, world.tw, no, now, room.scene, duration=duration, battle=True)
    p10_scene_actions.end_emotion(other.player, p10_scene.local(world, other.player))
    room.touch()


async def _watch_pose(world, member, other):
    from hjyy.entities.player_avatar import apply_local_pose_locked
    target = other.player.actor.body
    body = member.player.actor.body
    if body.position != target.position or body.yaw != target.yaw:
        await apply_local_pose_locked(world, member.player, target.position, target.yaw,
                                      time.monotonic(), source='spectator')
    member.last_position = tuple(member.player.actor.body.position)


async def _watch(world, room, member, raw, equipment_query):
    # misc_service:118-121 spells gauanzhan. imp_pvp_guanzhan:21 and
    # peer_new_main:183-184 consume only a flat map, PeerEuipinfo:764-778
    # indexes No on each entry. battle_grounds_service:1027-1057/1092-1097.
    # SERVER_DRAFT_POLICY: no local external competition judges. Spectators
    # are eliminated squad members. Expose match gear only, never the bag.
    other = room.members.get(raw)
    fair.require(not member.hp and member.died and other and other.camp == member.camp
                 and other.hp and pvp._present(world, room, other), 127151)
    if equipment_query:
        fair.require(getattr(member, 'watching', None) == raw, 127151)
        return 'rpc_chiji_get_avatar_equips_back', {
            item['ID']: pvp._bag_item(item, i) for i, item in enumerate(other.worn.values(), 1)}
    await _watch_pose(world, member, other)
    member.watching = raw
    return 'on_transform_updated', list(member.last_position), member.player.actor.body.yaw


async def _battle_action(world, room, member, name, args, now):
    key = room.key
    fair.require(room.phase == pvp.FIGHT and room.starts <= now < room.deadline
                 and pvp._present(world, room, member), 108037)
    if name.startswith(('rpc_chiji_', 'chiji_')):
        fair.require(key == pvp.CHIJI, 127151)
        if name == 'rpc_chiji_single_horse_mount_down':
            # makeup_service:197-202, clear_buff_panel:137/162. A dismount
            # never authorizes a ride, accepts a mount ID or grants an item.
            from . import mounts
            fair.require(pvp._can_act(world, room, member, now), 127185)
            await mounts.dismount_locked(world, member.player)
        elif name == 'chiji_add_fake_dead_buff':
            _fake_dead(world, room, member, guild.parse_id(world, args[0]), now)
        else:
            return await _watch(world, room, member, guild.parse_id(world, args[0]),
                                name == 'rpc_chiji_gauanzhan_equips')
        return
    fair.require(key in sync.FIELDS and key == pvp._key(name), 108037)
    if name.endswith('_report'):
        return _report(world, room, member, args[0])
    if name.endswith('_add_hangup_time'):
        return _hangup(world.tw, room, member, args, now)
    if name == 'battlefield_moba_end_hangup':
        member.hung_up = False
        member.idle_sample = now
        return
    fair.require(pvp._can_act(world, room, member, now), 108037)
    if name == 'battlefield_new_exchange_buff':
        _exchange(world.tw, room, member, *args, now)
    else:
        _heal(world.tw, room, member, name.endswith('_add_heal'), now)


async def battle(session, name, args):
    world, player = guild.actor(session)
    if player is None:
        return
    hub = pvp.state(world)
    async with hub.lock, player.lock:
        if not guild.present(world, player) or player.pending:
            return
        now = time.time()
        try:
            if name in EXPANSION:
                _expand(world, player, hub, name, now)
                return
            if name == SUPPLEMENT:
                await _supplement(world, hub, player, args, now)
                return
            room = pvp.battle_for(world, player)
            fair.require(room, 108037)
            member = room.members[session.char.id]
            reply = await _battle_action(world, room, member, name, args, now)
            room.touch()
            await pvp._sync_locked(world, room, member)
            await pvp._push(world, player, *((reply,) if reply else ()))
        except fair.Reject as exc:
            if name == 'rpc_chiji_gauanzhan_equips':
                await pvp._push(world, player, ('rpc_chiji_get_avatar_equips_back', {}))
            await pvp._push(world, player, pvp.client_tip(exc.code))
