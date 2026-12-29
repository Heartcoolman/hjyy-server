"""TW 63.1.1.79 七星秘宝、帮派宣战、金陵夺宝 (server-only draft).

guild_declare_battle_launch.py:45,224,346/348 sends gid, [scene], ts and
use_stuff. Fees and the three-day escalation are in guild_declare_war[1],
avatar/guild.py:5421/5428 and guild_declare_war_cost_ratio. A declaration and
its exact charge share one SQLite transaction. guild_declare_service:503,510
consumes (e_c, info) and is_host/opponent_name; no invented client result RPC.
guild_force_handler:29/122, imp_guild_force_battle:19 and guild_battle_info
use stronghold_num keyed by guild id, independent of private member inventory.
guild_battle_stronghold_list:206 checks point_position minus hight and radius.
avatar/guild.send_guild_force_battle_rewards:4453,4551 awards the guild vault,
not each player's bag. imp_guild_baoku:32,54,79,111,129,202,225 and
guild_activity_handler:134/158 define its time buckets, assignment and claim.
The score sources are server events only. No C2S accepts damage, winners or fees.
"""
import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
import json
import math
from random import SystemRandom
import time
from uuid import uuid4
from weakref import WeakKeyDictionary

from hjyy.config import ROOT as PROJECT_ROOT
from hjyy.protocol.entity_id import new_id
from hjyy.storage import guild as store
from hjyy.sync.adventure import COLLECTED
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE_VERSION
from hjyy.sync.schema import View
from . import day_play, guild, p11_schedule
from .chapter import instance_key
from .equip_upgrade import pay
from .movement import movement_delivery
from .task_items import NORMAL_BAG
from .visibility import Actor, Stationary


WAR_METHODS = {
    'rpc_guild_declare_war_to_other_guild': 3, 'rpc_guild_declare_war_in_single_space': 4,
    'rpc_guild_enter_force_battle_space': 0, 'rpc_guild_force_battle_info': 0,
    'rpc_guild_force_battle_get_stronghold_info': 0, 'rpc_guild_force_battle_leave': 0,
    'guild_force_battle_build_flag': 0,
    'guild_battle_interrupt_build_flag': 0,
}
VAULT_DISPATCH = 'rpc_guild_dispatch_baoku_reward_to_mem'
VAULT_RECEIVE = 'rpc_guild_receive_baoku_reward'

# Moved into the shared migration runner by the merger. The FK prevents a
# dissolved guild from claiming a later guild's match, even with the same name.
SCHEMA = (PROJECT_ROOT / 'migrations' / '013_p11_treasure_guild_war.sql').read_text()

# errcode.py ERR_GUILD_DECLARE_WAR_* and ERR_GUILD_FORCE_BATTLE_*.
NO_AUTH, TARGET_MISSING, NO_TOKEN, LEVEL_GAP = 233175, 233176, 233177, 233178
WAR_LIMIT, DUPLICATE, TARGET_LIMIT, SHORT_FUNDS = 233179, 233180, 233182, 233191
SELF, CROSS, WRONG_SPACE, BAD_TIME = 233288, 233267, 233357, 233371
NO_GUILD, FORCE_TIME, NO_FLAG = 110200, 109280, 116742
Refuse = guild.GuildError


def _require(ok, error):
    if not ok:
        raise Refuse(error)


def _level(tw, level, play):
    return type(level) is int and tw.get('play_index', play)['require_level'] <= level <= 129


def activity_open(tw, play, now):
    """play_index[331] daily 09:00–24:00, [14] Thursday/Sunday, Taipei."""
    local = datetime.fromtimestamp(now, day_play.TZ)
    if play == 14:
        row = tw.get('guild_force_battle_base', 1)
        hm = local.strftime('%H-%M')
        return local.isoweekday() in row['open_day'] and row['start_time'] <= hm < row['end_time']
    return p11_schedule.active_window(tw, play, now) is not None


def _query(db, query, args=()):
    cursor = db.execute(query, args)
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def current_wars(db, gid, now, kind='war', *, future=False):
    return _query(db, '''SELECT * FROM guild_conflicts WHERE (host=? OR guest=?)
                    AND kind=? AND closed=0 AND ends>? AND (? OR starts<=?) ORDER BY starts''',
                  (gid, gid, kind, now, int(future), now))


def fee(tw, history, single, use_stuff, *, enemy=False):
    rules = tw.get('guild_declare_war', 1)
    ratios = tw.rows['guild_declare_war_cost_ratio']
    ratio = ratios[min(history + 1, max(ratios))]
    if use_stuff:
        if single:
            key = 'single_map_fee_item_normal' if enemy else 'single_map_fee_item'
        else:
            key = 'war_item_fee' if enemy else 'war_item_fee_normal'
        return 0, rules['war_item'], rules[key] * ratio['stuff_rate']
    if single:
        key = 'single_map_fee_enemy' if enemy else 'single_map_fee'
    else:
        key = 'war_fee' if enemy else 'war_fee_normal'
    return int(round(rules[key] * ratio['war_fee_rate'])), 0, 0


def quote(db, tw, pid, level, opponent, scene, start, use_stuff, now, *, opened=0):
    """SERVER_DRAFT_POLICY: dated 2023 windows are not a permanent shutdown.
    Use local opening time, the TW scheduling horizon and the requested start.
    Normal fees until a genuine persistent enemy relationship exists.
    """
    member = store.membership(db, pid)
    rules = tw.get('guild_declare_war', 1)
    _require(member, NO_GUILD)
    gid, title, _ = member
    _require(_level(tw, level, 331) and title in rules['declare_war_position'], NO_AUTH)
    _require(type(opponent) is bytes and len(opponent) == 12, TARGET_MISSING)
    _require(gid != opponent, SELF)
    host, guest = store.guild(db, gid), store.guild(db, opponent)
    _require(host and guest, TARGET_MISSING)
    _require(host['hostnum'] == guest['hostnum'], CROSS)
    _require(abs(host['level'] - guest['level']) <= rules['level_gap'], LEVEL_GAP)
    _require(scene is None or type(scene) is int and scene in rules['war_map'], WRONG_SPACE)
    _require(type(use_stuff) in (bool, int) and use_stuff in (0, 1), guild.PARA)
    _require(type(start) is int and (not start or now <= start <= now + rules['war_opp_time'] * 86400)
             and now >= opened, BAD_TIME)
    start = start or now
    _require(activity_open(tw, 331, start), BAD_TIME)
    end = start + rules['war_length']
    mine = current_wars(db, gid, now, future=True)
    theirs = current_wars(db, opponent, now, future=True)
    _require(not any(opponent in (w['host'], w['guest']) and w['ends'] > start and w['starts'] < end
                     for w in mine), DUPLICATE)
    _require(sum(w['host'] == gid for w in mine) < rules['declare_war_max'], WAR_LIMIT)
    _require(sum(w['guest'] == opponent for w in theirs) < rules['declared_war_max'], TARGET_LIMIT)
    age = rules['timer_rate'] * 86400
    history, = db.execute("""SELECT COUNT(*) FROM guild_conflicts WHERE kind='war'
                          AND host=? AND guest=? AND starts>?""", (gid, opponent, start - age)).fetchone()
    from .p12_pvp_guild_gaps import validate_declaration
    enemy = validate_declaration(db, tw, gid, opponent, start)
    cost, item, count = fee(tw, history, scene is not None, use_stuff, enemy=enemy)
    _require(not cost or store.assets(db, gid)[0] >= cost, SHORT_FUNDS)
    return (gid, opponent, scene or 0, start, end, cost, item, count)


def post_declaration(db, quoted):
    """Caller owns the membership lock and the database transaction."""
    gid, opponent, scene, start, end, cost, item, count = quoted
    if cost:
        charged = db.execute('UPDATE guild_assets SET found=found-? WHERE gid=? AND found>=?',
                             (cost, gid, cost))
        _require(charged.rowcount == 1, SHORT_FUNDS)
    return db.execute("""INSERT INTO guild_conflicts(kind,host,guest,scene,starts,ends,cost,item)
                      VALUES('war',?,?,?,?,?,?,?)""",
                      (gid, opponent, scene, start, end, cost or count, item)).lastrowid


def close_due(db, now, *, war_id=None):
    """Exactly one terminal result per conflict. NULL winner is a tied score."""
    return db.execute("""UPDATE guild_conflicts SET closed=1, settled_at=MIN(?,ends), winner=CASE
                      WHEN host_score>guest_score THEN host WHEN guest_score>host_score THEN guest END
                      WHERE closed=0 AND (ends<=? OR id=?)""", (now, now, war_id)).rowcount


def force_points(tw, battle, now):
    """SERVER_DRAFT_POLICY: count (hh, mm, ss) offsets from the combat start.

    All seven releases fit within last_time. Use the archived point id as
    the order tiebreaker when two releases have the same timestamp.
    """
    from .p12_pvp_guild_gaps import BATTLE2_SCENE
    group = 'guild_battle2' if battle.get('scene') == BATTLE2_SCENE else 'guild_force_battle'
    reference = battle['ends'] - tw.get(group + '_base', 1)['last_time'] * 60
    rows = tw.rows[group + '_stronghold_position']
    ordered = sorted(rows, key=lambda n: (rows[n]['release_time'], n))
    for no in ordered:
        h, m, s = rows[no]['release_time']
        if reference + h * 3600 + m * 60 + s <= now:
            yield no, rows[no]


def point_at(tw, battle, now, position):
    for no, row in force_points(tw, battle, now):
        x, y, z = row['point_position']
        if math.dist(position, (x, y - row['hight'], z)) <= row['radius']:
            return no


def _captures(db, ident):
    return db.execute("""SELECT p.point,e.gid,e.at FROM guild_force_points p
        JOIN guild_conflict_events e USING(war,event_id)
        WHERE p.war=? ORDER BY e.at,e.rowid""", (ident,))


def score(db, tw, war_id, gid, action, event_id, now, point=None):
    """Accept only authoritative, unique kills/assists/captures, never a client score."""
    rows = _query(db, 'SELECT * FROM guild_conflicts WHERE id=?', (war_id,))
    if not rows or type(event_id) is not str or not event_id:
        return False
    war = rows[0]
    if (war['closed'] or not war['starts'] <= now < war['ends']
            or gid not in (war['host'], war['guest'])):
        return False
    force = war['kind'] == 'force'
    rules = _force_rules(tw, war['scene']) if force else tw.get('guild_declare_war', 1)
    keys = {'kill': 'kill_score', 'damage': 'damage_assist_score', 'heal': 'heal_assist_score'}
    if force:
        if war['scene'] == BATTLE2_SPACE:
            keys.update(flag='occupy_team_score')
        else:
            keys.update(boss='kill_boss_score', flag='occupy_base')
    if action not in keys:
        return False
    previous = None
    if force and now < war['ends'] - rules['last_time'] * 60:
        return False
    if action == 'flag':
        if type(point) is not int or point not in dict(force_points(tw, war, now)):
            return False
        previous = _default_owner(tw, war, point)
        for number, owner, at in _captures(db, war_id):
            if (gid == owner or number == point) and now - at < rules.get('point_cd', 0):
                return False
            if number == point:
                previous = owner
        if previous == gid:
            return False
    if not db.execute('INSERT OR IGNORE INTO guild_conflict_events VALUES(?,?,?,?,?)',
                      (war_id, event_id, gid, now, action)).rowcount:
        return False
    side = 'host' if gid == war['host'] else 'guest'
    flags = int(action == 'flag')
    if flags:
        db.execute('INSERT INTO guild_force_points VALUES(?,?,?)', (war_id, event_id, point))
        if previous:
            other = 'guest' if side == 'host' else 'host'
            db.execute(f'UPDATE guild_conflicts SET {other}_flags={other}_flags-1 WHERE id=?', (war_id,))
    db.execute(f'UPDATE guild_conflicts SET {side}_score={side}_score+?, {side}_flags={side}_flags+? '
               'WHERE id=?', (rules[keys[action]], flags, war_id))
    if flags and war[side + '_flags'] + flags >= rules['win_point']:
        # GuildBattleInfo.handle_guild_battle_stronghold_change: a flag victory
        # takes precedence over a lead accumulated by fighting.
        db.execute('UPDATE guild_conflicts SET closed=1,winner=?,settled_at=? WHERE id=? AND closed=0',
                   (gid, now, war_id))
        settle_vault(db, tw, war_id)
    return True


def _open_at(world):
    return getattr(world.app.config, 'server_open_ts', None) or 0


async def _reply(player, name, *args):
    async with movement_delivery(player.session):
        await player.session.reply(name, *args)


async def declare(world, player, name, args, now):
    """Charge the current guild or the sender's physical war token, never both."""
    target, *maps, when, use_stuff = args
    opponent = guild.parse_id(world, target)
    scene = maps[0] if maps else None
    async with guild.guild_lock(world), player.lock:
        if not guild.present(world, player) or player.pending:
            return
        db = world.app.db
        tw = world.tw
        try:
            _require(not maps or type(scene) is int, WRONG_SPACE)
            pid = player.session.char.id
            level, opened = player.actor.body.level, _open_at(world)

            def read(conn):
                return quote(conn, tw, pid, level, opponent, scene, when, use_stuff, now, opened=opened)

            proposal = await db.chat(read)
            gid, _, _, _, _, _, item, count = proposal
            if item:
                state = player.actor.properties.snapshot(View.STORE)
                _require(not pay(state, 0, {item: count}), NO_TOKEN)

            def debit(state):
                if item:
                    _require(not pay(state, 0, {item: count}), NO_TOKEN)
                return b'guild_conflict'

            def insert(conn, entity, saved):
                _require(read(conn) == proposal, guild.NEED_REFRESH)
                post_declaration(conn, proposal)

            receipt = await world.change_locked(player, uuid4().hex, debit, extra_commit=insert)
            await refresh_opponents(world, now)
            await db.delivered(receipt)
        except Refuse as exc:
            await _reply(player, 'rpc_guild_declare_war_to_other_guild_back', exc.code, {})
            return
        info = await guild.viewer_data(world, pid)
        async with movement_delivery(player.session):
            await world.flush_owner(player)
            await player.session.reply('rpc_guild_declare_war_to_other_guild_back', 0, info)
        recipients = await db.chat(lambda conn: [
            (m, own == gid, store.guild(conn, other)['name'])
            for own, other in ((gid, opponent), (opponent, gid))
            for m in store.member_ids(conn, own)])
    players = guild.online(world)
    for member, host, other_name in recipients:
        peer = players.get(member)
        if peer is not None:
            async with peer.lock:
                if guild.present(world, peer):
                    await _reply(peer, 'rpc_guild_declare_war_to_other_guild_notify',
                                 0, {'is_host': host, 'opponent_name': other_name})


# guild_consts.GUILD_FORCE_BATTLE_SPACE_NO, scene_info[10004].map_no=7.
FORCE_SPACE = 10004
BATTLE2_SPACE = 10005
FORCE_SPACES = (FORCE_SPACE, BATTLE2_SPACE)


def _force_table(scene):
    return 'guild_battle2' if scene == BATTLE2_SPACE else 'guild_force_battle'


def _force_rules(tw, scene):
    return tw.get(_force_table(scene) + '_base', 1)


def _force_open(tw, scene, now):
    if scene not in FORCE_SPACES or not tw.rows.get(_force_table(scene) + '_base'):
        return False
    row = _force_rules(tw, scene)
    local = datetime.fromtimestamp(now, day_play.TZ)
    return (local.isoweekday() in row['open_day']
            and row['start_time'] <= local.strftime('%H-%M') < row['end_time'])


def _battle2_loaded(tw):
    rows = tw.rows.get('spaces.s10005.monster')
    rules = _force_rules(tw, BATTLE2_SPACE)
    return bool(tw.rows.get('spaces.s10005.npc') and tw.rows.get('spaces.s10005.interactAreaStuff')
                and rows and all(n in rows for n in rules['guild_1_guider'] + rules['guild_2_guider']))


def scheduled_scene(tw, now):
    # guild_force_handler:29–43 sends the same no-argument call for both
    # panels. Local policy on overlapping Sundays: prefer the new event
    # while it is open and loaded. An existing match always takes priority.
    if _force_open(tw, BATTLE2_SPACE, now) and _battle2_loaded(tw):
        return BATTLE2_SPACE
    if _force_open(tw, FORCE_SPACE, now):
        return FORCE_SPACE


def _default_owner(tw, war, number):
    if war['scene'] == BATTLE2_SPACE:
        owner = tw.get('guild_battle2_stronghold_position', number).get('default_point')
        if owner in (1, 2):
            return war['host' if owner == 1 else 'guest']


@dataclass
class LocalHub:
    force_queue: dict = field(default_factory=dict)
    flags: dict = field(default_factory=dict)
    deposits: dict = field(default_factory=dict)
    building: dict = field(default_factory=dict)
    chests: dict = field(default_factory=dict)
    opening: dict = field(default_factory=dict)
    participants: dict = field(default_factory=dict)
    maps: dict = field(default_factory=dict)
    active: bool = True
    opponents: dict | None = None
    memberships: WeakKeyDictionary = field(default_factory=WeakKeyDictionary)
    next_tick: int = 0
    matching: tuple = ()
    treasure_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    hunts: dict = field(default_factory=dict)


def _hub(world):
    if not hasattr(world, '_p11_treasure_war'):
        world._p11_treasure_war = LocalHub()
    return world._p11_treasure_war


def _opponent_index(db, tw, now):
    """One immutable-by-publication snapshot per change, never per victim.

    imp_guild_declare:14–75 and guild_declare_service:95–179 distinguish
    membership of an alliance from accepting a particular war invitation.
    """
    from . import p12_pvp_guild_gaps as gaps
    wars = _query(db, '''SELECT id,host,guest,scene,starts,ends,kind FROM guild_conflicts
                         WHERE closed=0 AND ends>? ORDER BY starts''', (now,))
    helpers = {}
    if wars and gaps._installed(db):
        for row in gaps._help_rows(db, now):
            helpers.setdefault((row['id'], row['side']), []).append(row['ally'])
    index = {}
    for war in wars:
        ident, scene = war['id'], war['scene']
        start, end = war['starts'], war['ends']
        if war['kind'] == 'force':
            start = max(start, end - _force_rules(tw, scene)['last_time'] * 60)
        host, guest = war['host'], war['guest']
        for a in (host, *helpers.get((ident, host), ())):
            for b in (guest, *helpers.get((ident, guest), ())):
                # quote forbids overlapping wars for the same pair. Retain
                # the earliest window until _expire advances the schedule.
                index.setdefault((a, b, scene), (start, end, ident))
                index.setdefault((b, a, scene), (start, end, ident))
    return index


async def refresh_opponents(world, now):
    """Caller holds guild_lock. Fail closed if the post-commit read is interrupted."""
    hub = _hub(world)
    hub.active, hub.opponents = True, None
    hub.opponents = await world.app.db.chat(_opponent_index, world.tw, int(now))
    hub.active = bool(hub.opponents)


def force_match(db, tw, gid, opponent, now, scene=FORCE_SPACE):
    a, b = store.guild(db, gid), store.guild(db, opponent)
    _require(a and b and gid != opponent and a['hostnum'] == b['hostnum'], TARGET_MISSING)
    _require(a['gid_force'] in guild.force_ids(tw) and b['gid_force'] in guild.force_ids(tw)
             and a['gid_force'] != b['gid_force'], guild.FORCE_NOT_IN_TABLE)
    _require(not current_wars(db, gid, now, 'force') and not current_wars(db, opponent, now, 'force'), DUPLICATE)
    # SERVER_DRAFT_POLICY: pair locally during the corresponding event window.
    # The first 15 minutes are preparation. Queueing late never extends play.
    _require(_force_open(tw, scene, now), FORCE_TIME)
    rules = _force_rules(tw, scene)
    if scene == BATTLE2_SPACE:
        _require(_battle2_loaded(tw), FORCE_TIME)
    hour, minute = map(int, rules['end_time'].split('-'))
    end = int(datetime.fromtimestamp(now, day_play.TZ).replace(
        hour=hour, minute=minute, second=0, microsecond=0).timestamp())
    _require(not db.execute("""SELECT 1 FROM guild_conflicts WHERE kind='force' AND ends=?
                  AND (host IN (?,?) OR guest IN (?,?))""", (end, gid, opponent, gid, opponent)).fetchone(),
             DUPLICATE)
    key = db.execute("""INSERT INTO guild_conflicts(kind,host,guest,scene,starts,ends,cost,item,map_id)
                       VALUES('force',?,?,?,?,?,0,0,?)""",
                     (gid, opponent, scene, now, end, new_id())).lastrowid
    if scene == BATTLE2_SPACE:
        defaults = Counter(r.get('default_point') for r in tw.rows['guild_battle2_stronghold_position'].values())
        db.execute('UPDATE guild_conflicts SET host_flags=?,guest_flags=? WHERE id=?',
                   (defaults[1], defaults[2], key))
    return _query(db, 'SELECT * FROM guild_conflicts WHERE id=?', (key,))[0]


def force_data(codec, war):
    # guild_battle_info.py:458 indexes the event dictionary by guild id.
    return {'stronghold_num': {
        codec.wire(war[side]): {'score': war[side + '_score'],
                                 'stronghold_num': war[side + '_flags'],
                                 'stronghold_occupy_num': war[side + '_flags']}
        for side in ('host', 'guest')}}


def strongholds(db, codec, tw, battle, now=None):
    """guild_battle_stronghold_manager:77,99 and guild_service:813/823."""
    if not battle:
        return {}
    if now is None:
        now = battle['settled_at'] or battle['starts']
    points = {number: dict(No=number, order=order, ownership={})
              for order, (number, _) in enumerate(force_points(tw, battle, now), 1)}
    for number, point in points.items():
        if owner := _default_owner(tw, battle, number):
            point['owner'] = codec.wire(owner)
    for number, owner, stamp in _captures(db, battle['id']):
        if stamp > now or number not in points:
            continue
        point = points[number]
        point['owner'] = codec.wire(owner)
        point['ownership'][len(point['ownership']) + 1] = point['owner']
    # guild_battle_info_handler:111 also reads owner_gid on uncaptured points.
    for point in points.values():
        point['owner_gid'] = point.get('owner', b'')
    return points


def force_rewards(tw, score, win, joined, hidden):
    """avatar/guild.py:4453–4572. The score table is indexed from one."""
    if joined <= 0:
        return {}, None
    conf = tw.get('guild_force_battle_rewards', 1)
    ranks = tw.rows['guild_force_battle_treasure']
    tier = sum(row['score'] <= score for row in ranks.values())
    rewards = Counter()
    if tier:
        for key in conf['winner_treasure' if win else 'loser_treasure']:
            rewards[conf[f'treasure_{key}']] += ranks[tier][f'treasure_{key}_num']
    secret = tw.rows['guild_force_battle_secret_treasure']
    row = secret[min(joined, max(secret))]
    capped = min(hidden, tw.get('guild_force_battle_base', 1)['baozang_upper_limit'])
    rewards.update(dict(row.get(f'treasure_{capped}', ())))
    return dict(+rewards), row.get(f'treasure_{capped}_mail')


def settle_vault(db, tw, ident):
    """Persist guild loot in the same transaction as the win or timeout."""
    from . import mail, piaomiaolu
    records = _query(db, "SELECT * FROM guild_conflicts WHERE id=? AND kind='force' AND closed=1",
                     (ident,))
    if not records:
        return
    war = records[0]
    # imp_guild_baoku._get_baoku_play_time uses the scheduled opening, never
    # the client wall clock or the join time of the requesting member.
    from .p12_pvp_guild_gaps import BATTLE2_SCENE
    from .b2_guild_force import battle_vault
    second = war['scene'] == BATTLE2_SCENE
    project = battle_vault if second else force_rewards
    table = 'guild_battle2_base' if second else 'guild_force_battle_base'
    hh, mm = map(int, tw.get(table, 1)['start_time'].split('-'))
    slot = int(datetime.fromtimestamp(war['starts'], day_play.TZ).replace(
        hour=hh, minute=mm, second=0, microsecond=0).timestamp())
    for side in ('host', 'guest'):
        gid = war[side]
        joined, = db.execute('SELECT count(*) FROM guild_conflict_members WHERE war=? AND gid=?',
                             (ident, gid)).fetchone()
        hidden, = db.execute('SELECT count(*) FROM guild_force_chests WHERE war=? AND gid=?',
                             (ident, gid)).fetchone()
        rewards, notice = project(tw, war[side + '_score'], gid == war['winner'], joined, hidden)
        inserted = False
        for item, count in rewards.items():
            cursor = db.execute('INSERT OR IGNORE INTO guild_force_vault VALUES(?,?,?,?,?)',
                                (ident, gid, slot, item, count))
            inserted |= bool(cursor.rowcount)
        if inserted and notice:
            letter = tw.get('npc_emails', notice)
            sender = tw.get('npcs', letter['sender_npc'])['npc_name']
            leader = store.guild(db, gid)['leader']
            fields = mail.prepare_record(
                tw, leader, title=letter['title'], content=letter['content'], sender=sender,
                sender_npc=letter['sender_npc'], template_no=notice, source='guild_force',
                idempotency_key=f'force:{ident}:{gid.hex()}:{notice}', now=war['settled_at'])
            piaomiaolu.post_mail(db, fields)


def _vault_rows(db, gid):
    # guild_consts.BAOKU_RECORD_LIMIT. Keep receipts even after an older
    # war falls out of the five visible distribution windows.
    return [row[0] for row in db.execute("""SELECT DISTINCT war FROM guild_force_vault
            WHERE gid=? ORDER BY slot DESC,war DESC LIMIT 5""", (gid,))]


def vault_view(db, codec, tw, gid):
    result = []
    for ident in _vault_rows(db, gid):
        data = {'items': {}, 'in_mems': {}}
        for slot, item, number in db.execute("""SELECT slot,item,available FROM guild_force_vault
                    WHERE war=? AND gid=?""", (ident, gid)):
            data['time'] = slot
            data['items'][item] = dict(num=number, limit=tw.get('baoku_data', item)['per_max'])
        for pid, in db.execute("""SELECT c.pid FROM guild_conflict_members c
                JOIN guild_members m ON m.gid=c.gid AND m.pid=c.pid
                WHERE c.war=? AND c.gid=?""", (ident, gid)):
            data['in_mems'][codec.wire(pid)] = {'items': {}}
        for pid, item, count, received in db.execute("""SELECT pid,item,assigned,received
                    FROM guild_force_allocations WHERE war=? AND gid=?""", (ident, gid)):
            owner = data['in_mems'].get(codec.wire(pid))
            if owner is not None:
                owner['items'][item] = dict(num=count, received=received)
        result.append(data)
    return {14: result} if result else {}


def allocate(db, tw, actor, recipient, play, index, items, request=None):
    member = store.membership(db, actor)
    _require(member, NO_GUILD)
    gid, title = member[:2]
    _require(guild.permits(tw, title, 'distribution'), guild.PERMISSION_DENIED)
    _require((store.membership(db, recipient) or (None,))[0] == gid, guild.MEM_NOT_IN_GUILD)
    slots = _vault_rows(db, gid)
    _require(type(play) is int and play == 14 and type(index) is int and 0 <= index < len(slots)
             and type(items) is dict and 0 < len(items) <= len(tw.rows['baoku_data']), guild.PARA)
    _require(all(type(item) is int and type(n) is int and n > 0 for item, n in items.items()), guild.PARA)
    if request:
        payload = json.dumps([play, index, items], sort_keys=True)
        old = db.execute("""SELECT gid,recipient,payload FROM guild_force_distribution_ops
                         WHERE pid=? AND request=?""", (actor, request)).fetchone()
        if old:
            _require(tuple(old) == (gid, recipient, payload), guild.PARA)
            return gid
    ident = slots[index]
    _require(db.execute("""SELECT 1 FROM guild_conflict_members
             WHERE war=? AND gid=? AND pid=?""", (ident, gid, recipient)).fetchone(), guild.PARA)
    for item, count in items.items():
        cap = tw.rows['baoku_data'].get(item, {}).get('per_max', 0)
        _require(cap > 0, guild.PARA)
        stock = db.execute("""SELECT v.available,COALESCE(a.assigned,0)
               FROM guild_force_vault v LEFT JOIN guild_force_allocations a
               ON v.war=a.war AND v.gid=a.gid AND v.item=a.item AND a.pid=?
               WHERE v.war=? AND v.gid=? AND v.item=?""", (recipient, ident, gid, item)).fetchone()
        _require(stock and count <= stock[0] and count + stock[1] <= cap, guild.PARA)
    for item, count in items.items():
        db.execute('UPDATE guild_force_vault SET available=available-? WHERE war=? AND gid=? AND item=?',
                   (count, ident, gid, item))
        db.execute("""INSERT INTO guild_force_allocations(war,gid,item,pid,assigned)
                   VALUES(?,?,?,?,?) ON CONFLICT(war,gid,item,pid)
                   DO UPDATE SET assigned=assigned+excluded.assigned""", (ident, gid, item, recipient, count))
    if request:
        db.execute('INSERT INTO guild_force_distribution_ops VALUES(?,?,?,?,?)',
                   (actor, request, recipient, gid, payload))
    return gid


def pending_vault(db, pid):
    return tuple(db.execute("""SELECT a.war,a.gid,a.item,a.assigned,a.received
             FROM guild_force_allocations a JOIN guild_members m ON m.gid=a.gid AND m.pid=a.pid
             WHERE m.pid=? AND a.assigned>a.received ORDER BY a.war,a.item""", (pid,)))


def mark_vault(db, pid, rows):
    _require(rows and pending_vault(db, pid) == rows, guild.NEED_REFRESH)
    db.executemany("""UPDATE guild_force_allocations SET received=assigned
                  WHERE war=? AND gid=? AND item=? AND pid=?""",
                   [(war, gid, item, pid) for war, gid, item, _, _ in rows])


async def vault_request(world, player, name, args):
    """guild_activity_handler:134/158 and imp_guild:361/376/381."""
    session, db, tw = player.session, world.app.db, world.tw
    pid, target, back = session.char.id, None, name + '_back'
    async with guild.guild_lock(world):
        async with player.lock:
            if not guild.present(world, player) or player.pending:
                return
            try:
                if name == VAULT_DISPATCH:
                    play, wire, index, rewards = args
                    target = guild.parse_id(world, wire)
                    _require(target is not None, guild.PARA)
                    frame = getattr(session, 'frame_number', None)
                    key = f'{session.session_id}.{frame}' if frame else None
                    await db.chat(store.atomic, allocate, tw, pid, target, play, index, rewards, key)
                else:
                    rows = await db.chat(pending_vault, pid)
                    _require(rows, guild.PARA)
                    goods = Counter()
                    for _, _, number, assigned, received in rows:
                        goods[number] += assigned - received

                    def award(data):
                        day_play.grant(data, tw, goods, bound=True)
                        return b'guild_vault'

                    receipt = await world.change_locked(player, uuid4().hex, award,
                        extra_commit=lambda conn, owner, _: mark_vault(conn, owner, rows))
                    await db.delivered(receipt)
            except Refuse as exc:
                await guild._send_locked(world, player, back, exc.code, {})
                return
            except FieldError as exc:
                if exc.reason not in ('bag_full', 'over_limit'):
                    raise
                await guild._send_locked(world, player, back, 30, {})  # ERR_BAG_TOO_FULL
                return
            await guild._send_locked(world, player, back, guild.OK, await guild.viewer_data(world, pid))
        if target and target != pid:
            await guild.broadcast(world, [target], 'rpc_notify_being_guild_dispatch_baoku_reward_to_mem_back', {})


def guild_projection(db, codec, tw, gid, now):
    """avatar/guild.py:3684,4149,4160,5341,5428,5533,5565,5753.

    Keep the list used for price calculation separate from the active map
    and the result list. guild_declare_result.update_content:56 indexes the
    latter by wire guild id, and displays *kills* rather than combat points.
    """
    rules = tw.get('guild_declare_war', 1)
    history = [[at, codec.wire(other)] for at, other in db.execute(
        """SELECT starts,guest FROM guild_conflicts WHERE kind='war' AND host=?
        AND starts>? ORDER BY starts""", (gid, now - rules['timer_rate'] * 86400))]
    active = current_wars(db, gid, now, future=True)
    data = {}
    medal = dict(gid_medal_bg='2', gid_medal_color_level=1, gid_medal_text='幫')
    for entry in active:
        host = entry['host'] == gid
        opponent = entry['guest' if host else 'host']
        key = 'declare_war_info' if host else 'be_declared_war_info'
        data.setdefault(key, {}).setdefault(codec.wire(opponent), dict(
            medal, ts=entry['starts'], guild_name=store.guild(db, opponent)['name'],
            use_stuff=bool(entry['item']), space_no=entry['scene']))
    results = []
    for entry in _query(db, """SELECT * FROM guild_conflicts WHERE kind='war'
            AND (host=? OR guest=?) AND closed=1 ORDER BY starts DESC LIMIT ?""",
                        (gid, gid, rules['result_no'])):
        result = dict(start_ts=entry['starts'])
        for side, key in (('host', 'gid1'), ('guest', 'gid2')):
            team_id = entry[side]
            wire = codec.wire(team_id)
            kills, = db.execute("""SELECT COUNT(*) FROM guild_conflict_events
                    WHERE war=? AND gid=? AND action='kill'""", (entry['id'], team_id)).fetchone()
            result[key] = wire
            result[wire] = dict(medal, guild_name=store.guild(db, team_id)['name'], kill_num=kills)
        results.append(result)
    force = {'force_battle': {}, 'force_battle_2': {}}
    for war in current_wars(db, gid, now, 'force'):
        host = war['host'] == gid
        other = store.guild(db, war['guest' if host else 'host'])
        # gid_force selects forces_info (4,5,6,...), not guild_force_info
        # (1..3). Match old faction names only when present. get_force_num
        # defaults to zero for a guild without a legacy affiliation.
        faction = tw.get('forces_info', other['gid_force'])['name']
        legacy = next((n for n, row in tw.rows['guild_force_info'].items()
                       if row['force_name'] == faction), 0)
        info = dict(medal, gid=codec.wire(other['gid']), hostnum=other['hostnum'],
                    name=other['name'], seq=other['seq'], level=other['level'], force_num=legacy,
                    position_id=1 if host else 2, space_id=codec.wire(war['map_id']))
        score_data = {k: dict(v, players=[]) for k, v in force_data(codec, war)['stronghold_num'].items()}
        # avatar/guild:3684,3689,3697 reads force_battle_2['match'] separately.
        field = 'force_battle_2' if war['scene'] == BATTLE2_SPACE else 'force_battle'
        # avatar/guild:213–250,4316 uses all four stamps to enable the
        # corresponding entry button. Late joins never move the round.
        schedule = _force_rules(tw, war['scene'])
        can_join = war['ends'] - schedule['last_time'] * 60
        begin = can_join - schedule['prep_time'] * 60
        force[field] = dict(match=info, no_match=False, cur_info=dict(score_data, ts=war['starts']),
                            end_ts=war['ends'], can_join_ts=can_join, begin_ts=begin,
                            match_ts=begin - schedule['match_time'] * 60)
    return dict(baoku=vault_view(db, codec, tw, gid), declare_war=data, history_declare_war=history,
                declare_war_ts_list=[[w['starts'], w['scene']] for w in active],
                history_declare_war_result=results, **force)


def _participate(db, ident, pid, gid):
    db.execute("""INSERT OR IGNORE INTO guild_conflict_members(war,pid,gid)
               SELECT id,?,? FROM guild_conflicts WHERE id=? AND kind='force'
               AND closed=0 AND (host=? OR guest=?)""", (pid, gid, ident, gid, gid))


def _force_due(db, pid):
    return list(db.execute("""SELECT war, settled_at FROM guild_conflict_members m
                JOIN guild_conflicts c ON m.war=c.id WHERE m.pid=? AND m.credited=0
                AND c.closed=1 AND c.kind='force' ORDER BY ends,war""", (pid,)))


def _credit_war(db, pid, ident):
    _require(db.execute("""UPDATE guild_conflict_members SET credited=1
             WHERE pid=? AND war=? AND credited=0""", (pid, ident)).rowcount == 1, DUPLICATE)


async def recover_force_locked(world, player):
    """SERVER_DRAFT_POLICY: only entering the map qualifies for play 14 on settlement.

    Store the credit receipt alongside the character, including after reconnect.
    """
    pid = player.session.char.id
    for ident, completed in await world.app.db.chat(_force_due, pid):

        def grant(data):
            day_play.credit(data, world.tw, 14, completed)
            return b'guild_force'

        receipt = await world.change_locked(player, f'p11:force:{ident}:{pid.hex()}', grant,
                                            extra_commit=lambda conn, entity, _: _credit_war(conn, entity, ident))
        await world.app.db.delivered(receipt)


def _join(db, tw, pid, queued, now, scene=FORCE_SPACE):
    member = store.membership(db, pid)
    _require(member and member[1] != guild.APPRET, NO_GUILD)
    gid = member[0]
    own = store.guild(db, gid)
    _require(own and own['gid_force'] in guild.force_ids(tw), guild.FORCE_NOT_IN_TABLE)
    wars = current_wars(db, gid, now, 'force')
    if wars:
        return gid, wars[0]
    _require(scene, FORCE_TIME)
    for opponent, entrants in queued:
        if opponent == gid:
            continue
        guest = store.guild(db, opponent)
        if (not guest or guest['gid_force'] not in guild.force_ids(tw)
                or guest['gid_force'] == own['gid_force'] or guest['hostnum'] != own['hostnum']
                or current_wars(db, opponent, now, 'force')
                or not any((store.membership(db, m) or (None,))[0] == opponent for m in entrants)):
            continue
        return gid, force_match(db, tw, opponent, gid, now, scene)
    return gid, None


def _schedule_pairs(db, tw, online, scene, now):
    """Local pairing of eligible guilds. Joining still needs the enter RPC."""
    groups = {}
    for pid in online:
        member = store.membership(db, pid)
        if member and member[1] != guild.APPRET:
            groups.setdefault(member[0], set()).add(pid)
    waiting, matched = [], set()
    for gid, members in groups.items():
        if current_wars(db, gid, now, 'force'):
            continue
        try:
            _, war = _join(db, tw, next(iter(members)), waiting, now, scene)
        except Refuse:
            continue
        if war:
            matched.update(groups[war['host']] | groups[war['guest']])
            waiting = [pair for pair in waiting if pair[0] != war['host']]
        else:
            waiting.append((gid, members))
    return matched


async def _schedule_force(world, now):
    # Both guild_force_handler entry buttons require a published match before
    # they send the shared RPC. Publish to online guilds without teleporting
    # or crediting anyone. Reconsider the pool on a roster or window change.
    hub = _hub(world)
    scene = scheduled_scene(world.tw, now)
    if not scene or now < _open_at(world):
        hub.matching = ()
        return
    players = guild.online(world)
    online = {pid: p for pid, p in players.items() if not p.pending and p.travel
              and scene not in p.session.missing_maps and _level(world.tw, p.actor.body.level, 14)}
    pool = tuple((pid, p.actor.properties.snapshot_root('guild', View.OWNER).get('gid'))
                 for pid, p in online.items())
    stamp = (scene, datetime.fromtimestamp(now, day_play.TZ).date(), pool)
    if hub.matching == stamp or len(online) < 2:
        hub.matching = stamp
        return
    db = world.app.db
    matched = await db.chat(store.atomic, _schedule_pairs, world.tw, tuple(online), scene, now)
    hub.matching = stamp
    if matched:
        await refresh_opponents(world, now)
    for pid in matched:
        info = await db.chat(guild.syn_data, world.app.codec, world.tw, pid, set(players), now)
        await guild.send(world, online[pid], 'rpc_notify_guild_syn_data', guild.OK, info)


async def _show_force(world, war, *, enter=False, now=None):
    """Caller holds guild_lock. Each player is visited under a separate lock."""
    hub = _hub(world)
    scene = war['scene']
    rules = _force_rules(world.tw, scene)
    data = force_data(world.app.codec, war)
    points = await world.app.db.chat(strongholds, world.app.codec, world.tw, war,
                                    int(time.time() if now is None else now))
    # imp_guild_force_battle:19 iterates keys. guild_battle_info_handler:9,43
    # maps secret_treasure to the UI event. The similarly named Python helper
    # at line 29 has no CLIENT_STUB decorator and is never sent as an RPC.
    data['secret_treasure'] = await world.app.db.chat(secret_counts, world.app.codec, war)
    space = hub.maps.setdefault(war['id'], war['map_id'])
    if scene == BATTLE2_SPACE and not war['closed']:
        _battle2_objects(world, war, int(time.time() if now is None else now))
        for number, flag in hub.flags.get(war['id'], {}).items():
            if number in points:
                points[number]['id'] = flag.entity.wire_id
    players = guild.online(world)
    for pid, (gid, ident) in tuple(hub.participants.items()):
        if ident != war['id'] or pid not in players:
            continue
        peer = players[pid]
        async with peer.lock:
            if not guild.present(world, peer):
                continue
            from .visits import occupied
            if (enter and peer.travel and not peer.pending and not peer.combat.dead
                    and not occupied(world, peer)
                    and not peer.combat.in_battle and scene not in peer.session.missing_maps
                    and peer.actor.body.spaceno not in FORCE_SPACES
                    and not world.visits.is_dungeon(peer.actor.body.spaceno)):
                side = 'default_1' if war['host'] == gid else 'default_2'
                await world.visits.story_transfer(peer, scene, rules[side], rules[side + '_face'],
                                                  'force_battle', space_id=world.app.codec.wire(space))
            if peer.actor.body.spaceno == war['scene'] and peer.space_id == space:
                if enter:
                    await world.app.db.chat(store.atomic, _participate, war['id'], pid, gid)
                if war['closed']:
                    await recover_force_locked(world, peer)
            from .p12_pvp_guild_gaps import force_projection
            extra = await world.app.db.chat(force_projection, world.app.codec, world.tw, war, gid)
            await _reply(peer, 'rpc_guild_force_battle_service', data | extra)
            await _reply(peer, 'rpc_guild_battle_total_stronghold_data', points)
            if (war['closed'] and peer.actor.body.spaceno == war['scene']
                    and peer.space_id == space):
                await world.visits.change(peer, world.visits.home, reason='force_end')
    if war['closed']:
        for pid, (_, ident) in tuple(hub.participants.items()):
            if ident == war['id']:
                hub.opening.pop(pid, None)
                hub.building.pop(pid, None)
        hub.participants = {k: v for k, v in hub.participants.items() if v[1] != war['id']}
        hub.maps.pop(war['id'], None)
        hub.chests.pop(war['id'], None)
        hub.flags.pop(war['id'], None)
        hub.deposits.pop(war['id'], None)


async def _join_force(world, player, now):
    from .visits import occupied
    hub, db = _hub(world), world.app.db
    scene = scheduled_scene(world.tw, now)
    pid = player.session.char.id
    _require(now >= _open_at(world) and _level(world.tw, player.actor.body.level, 14)
             and scene and player.travel and not player.combat.dead and not player.combat.in_battle
             and not occupied(world, player)
             and scene not in player.session.missing_maps, FORCE_TIME)
    online = guild.online(world)
    day = datetime.fromtimestamp(now, day_play.TZ).date()
    for key in tuple(hub.force_queue):
        if key[0] != day or not _force_open(world.tw, key[1], now):
            del hub.force_queue[key]
    queued = [(gid, set(entries) & online.keys()) for (_, mode, gid), entries in hub.force_queue.items()
              if mode == scene]
    gid, war = await db.chat(store.atomic, _join, world.tw, pid, queued, now, scene)
    if war:
        scene = war['scene']
        _require(scene not in player.session.missing_maps, FORCE_TIME)
    rules = _force_rules(world.tw, scene)
    if not war:
        pending = hub.force_queue.setdefault((day, scene, gid), set())
        _require(pid in pending or len(pending) < rules['battle_max_people'], FORCE_TIME)
        pending.add(pid)
        return None
    for side in ('host', 'guest'):
        group = war[side]
        candidates = hub.force_queue.pop((day, scene, group), set())
        if group == gid:
            candidates.add(pid)
        for member in candidates:
            p = online.get(member)
            if not p or not _level(world.tw, p.actor.body.level, 14):
                continue
            if (await db.chat(store.membership, member) or (None,))[0] != group:
                continue
            count = sum(v == (group, war['id']) for v in hub.participants.values())
            if count < rules['battle_max_people'] or member in hub.participants:
                hub.participants[member] = group, war['id']
    _require(hub.participants.get(pid) == (gid, war['id']), FORCE_TIME)
    await refresh_opponents(world, now)
    return war


def secret_counts(db, codec, war):
    # guild_battle_info.update_secret_treasure:505 expects {guild_id: count}.
    counts = {codec.wire(war[side]): 0 for side in ('host', 'guest')}
    for gid, count in db.execute('SELECT gid,count(*) FROM guild_force_chests WHERE war=? GROUP BY gid',
                                 (war['id'],)):
        counts[codec.wire(gid)] = count
    return counts


def chest_windows(tw, now):
    """s10004.interactAreaStuff has one guaranteed 78_1 in each of seven waves.

    SERVER_DRAFT_POLICY: for the offline instance use each wave's earliest
    legal second, rotating through authored centers. Only treasure chests
    with a positive baozang_point are modeled, not decorative rolls.
    """
    local = datetime.fromtimestamp(now, day_play.TZ)
    for area, row in tw.rows['spaces.s10004.interactAreaStuff'].items():
        for start, _ in row.get('appear_time', ()):
            if start[0] != local.isoweekday():
                continue
            stamp = local.replace(hour=start[1], minute=start[2], second=start[3], microsecond=0)
            for number, state, copies, duration in row.get('certain_inter_stuff_list', ()):
                key = f'{number}_{state}'
                rule = tw.rows['guild_force_battle_interact'].get(key, {})
                if copies != 1 or rule.get('baozang_point') != 1:
                    continue
                if stamp.timestamp() <= now < stamp.timestamp() + duration:
                    centers = row['center_coordinate_list']
                    yield area, key, centers[(area - 1) % len(centers)]


def _opened(db, ident):
    return {n for n, in db.execute('SELECT area FROM guild_force_chests WHERE war=?', (ident,))}


def _open_chest(db, tw, ident, gid, pid, area, now, key=None):
    if key:
        if tw.get('guild_battle2_interact', key).get('baozang_point') != 1:
            return False
    elif area not in {n for n, _, _ in chest_windows(tw, now)}:
        return False
    return bool(db.execute("""INSERT OR IGNORE INTO guild_force_chests(war,area,gid,pid,opened)
            SELECT m.war,?,m.gid,m.pid,? FROM guild_conflict_members m
            JOIN guild_conflicts c ON c.id=m.war JOIN guild_members g ON g.pid=m.pid AND g.gid=m.gid
            WHERE m.war=? AND m.pid=? AND m.gid=? AND c.kind='force'
            AND c.closed=0 AND c.starts<=? AND c.ends>?""",
            (area, now, ident, pid, gid, now, now)).rowcount)


async def _update_chests(world, war, now):
    hub = _hub(world)
    ident = war['id']
    active = {area: (key, pos) for area, key, pos in chest_windows(world.tw, now)}
    entries = hub.chests.setdefault(ident, {})
    for area in entries.keys() - active.keys():
        del entries[area]
    if not active.keys() - entries.keys():
        return
    opened = await world.app.db.chat(_opened, ident)
    for area in active.keys() - entries.keys() - opened:
        from .p10_scene_seats import _spawn, INTERACT_ENTITY
        key, pos = active[area]
        rows = world.tw.get('components', key)
        entries[area] = _spawn(world, 'InteractComEntity', rows['stuff_id'], area, pos, 0.,
                               INTERACT_ENTITY, dict(No=key, com_serial_id=area))


def battle2_candidates(world, viewer):
    if not viewer or viewer.pending or viewer.actor.body.spaceno != BATTLE2_SPACE:
        return {}
    hub = _hub(world)
    side = hub.participants.get(viewer.session.char.id)
    if not side or not viewer.space_id or viewer.space_id != hub.maps.get(side[1]):
        return {}
    actors = force_candidates(world, viewer)
    actors.update((p.actor.guid, p.actor) for raw, p in guild.online(world).items()
                  if p is not viewer and not p.pending and p.space_id == viewer.space_id
                  and p.actor.body.spaceno == BATTLE2_SPACE
                  and hub.participants.get(raw, (None, None))[1] == side[1])
    actors.update((a.guid, a) for a in hub.flags.get(side[1], {}).values())
    return actors


def _battle2_objects(world, war, now):
    """s10005.npc has no positions. Use guild_battle2_stronghold_position.
    SERVER_DRAFT_POLICY: one draw at each area's centre per authored cooldown.
    No guessed scatter, off-map machines or personal rewards.
    """
    from .p10_scene_seats import _spawn, INTERACT_ENTITY, NPC
    from .b2_guild_force import battle_objects
    hub, tw, ident = _hub(world), world.tw, war['id']
    elapsed = now - (war['ends'] - _force_rules(tw, war['scene'])['last_time'] * 60)
    if elapsed < 0 or not _battle2_loaded(tw):
        return
    flags = hub.flags.setdefault(ident, {})
    plan = battle_objects(tw, war['scene'], elapsed, 'l')
    for number, row in plan['points'].items():
        if number not in flags:
            no = row['npc_id']
            serial = next((k for k, n in tw.rows['spaces.s10005.npc'].items() if n['npc_no'] == no), None)
            if serial is None:
                continue
            x, y, z = row['point_position']
            flags[number] = _spawn(world, 'BattleNpc', no, number, (x, y-row['hight'], z),
                                   0., NPC, dict(No=no, serial_id=serial))
    actors = hub.chests.setdefault(ident, {})
    deposits = hub.deposits.setdefault(ident, {})
    for area, row in tw.rows['spaces.s10005.interactAreaStuff'].items():
        if row['inter_region_max'] <= 0:
            continue
        cooldowns = set(row['inter_stuff_cd'])
        if len(cooldowns) != 1 or min(cooldowns) <= 0:
            continue
        cycle = int(elapsed // min(cooldowns))
        if deposits.get(area, (None,))[0] == cycle:
            continue
        actors.pop(area, None)
        index = RANDOM.choices(range(len(row['inter_stuff_list'])), weights=row['inter_stuff_rate'])[0]
        no = row['inter_stuff_list'][index]
        key = f"{no}_{row['inter_stuff_state_list'][index]}"
        deposits[area] = (cycle, key)
        if key not in plan['interactions'] or key not in tw.rows['components']:
            continue
        actors[area] = _spawn(world, 'InteractComEntity', no, area, row['center_coordinate'], 0.,
                              INTERACT_ENTITY, dict(No=key, com_serial_id=area))


def force_candidates(world, viewer):
    if viewer.actor.body.spaceno not in FORCE_SPACES:
        return {}
    hub = _hub(world)
    side = hub.participants.get(viewer.session.char.id)
    if not side or viewer.space_id != hub.maps.get(side[1]):
        return {}
    return {a.guid: a for a in hub.chests.get(side[1], {}).values()}


def _near_chest(world, peer, chest):
    if not chest or chest.guid not in peer.view.members:
        return False
    row = world.tw.get('components', f'{chest.template}_1')
    return math.dist(peer.actor.body.position, chest.body.position) <= row['interact_real_distance']


async def collect_force(session, name, args):
    """mining.interact_com_check:246–252 sends server entity id and str(tool).
    Collection 100052 has one miner, no tool gate and a one-second duration.
    Shared controller calls this before acquiring the player lock.
    """
    world, peer = guild.actor(session)
    if peer is None or peer.actor.body.spaceno not in FORCE_SPACES:
        return False
    pid, hub = session.char.id, _hub(world)
    async with guild.guild_lock(world), peer.lock:
        if name == 'rpc_abandon_collect':
            return hub.opening.pop(pid, None) is not None
        if name != 'rpc_interactcom_collect':
            return False
        error = 109306  # ERR_COLLECT_DATA_INVALID
        if guild.present(world, peer) and not peer.pending and not peer.combat.dead:
            wire, tool = args
            actor = next((a for a in force_candidates(world, peer).values()
                          if a.entity.wire_id == wire), None)
            if (_near_chest(world, peer, actor) and type(tool) in (str, bytes)
                    and pid not in hub.building):
                ident = hub.participants[pid][1]
                area = actor.placement
                if pid in hub.opening or any(entry[:2] == (ident, area) for entry in hub.opening.values()):
                    error = 109304  # ERR_AVATAR_IN_COLLECTING
                else:
                    config = world.tw.get('components', f'{actor.template}_1')
                    task = world.tw.get('collection_stuffs', config['collect_stuff_no'])
                    hub.opening[pid] = (ident, area, time.time() + task['duration'], actor)
                    error = 0
        await _reply(peer, 'rpc_interactcom_collect_back', error)
    return True


async def _force_tick(world, now):
    """All callbacks run under the guild lock. Never hold two character locks."""
    hub, db = _hub(world), world.app.db
    if not hub.maps:
        return
    players = guild.online(world)
    for ident in tuple(hub.maps):
        records = await db.chat(_query, "SELECT * FROM guild_conflicts WHERE id=?", (ident,))
        if not records:
            hub.maps.pop(ident, None)
            hub.chests.pop(ident, None)
            continue
        war = records[0]
        if war['closed']:
            continue
        if war['scene'] == BATTLE2_SPACE:
            old = len(hub.flags.get(ident, {}))
            _battle2_objects(world, war, now)
            changed = old != len(hub.flags.get(ident, {}))
        else:
            await _update_chests(world, war, now)
            changed = False
        for pending in (hub.building, hub.opening):
            flag = pending is hub.building
            for pid, (battle, number, due, *target) in tuple(pending.items()):
                if battle != ident:
                    continue
                peer = players.get(pid)
                if peer is None:
                    del pending[pid]
                    continue
                async with peer.lock:
                    side = hub.participants.get(pid)
                    valid = (guild.present(world, peer) and not peer.pending and not peer.combat.dead
                             and side and side[1] == ident and peer.actor.body.spaceno == war['scene']
                             and peer.space_id == war['map_id'])
                    if valid and flag:
                        valid = point_at(world.tw, war, now, peer.actor.body.position) == number
                    elif valid:
                        chest = hub.chests[ident].get(number)
                        valid = target and target[0] is chest and _near_chest(world, peer, chest)
                    if valid and now < due:
                        continue
                    del pending[pid]
                    ok = False
                    if valid and (await db.chat(store.membership, pid) or (None,))[0] == side[0]:
                        if flag:
                            ok = await db.chat(store.atomic, score, world.tw, ident, side[0], 'flag',
                                               uuid4().hex, int(now), number)
                            if ok:
                                await refresh_opponents(world, now)
                        else:
                            if war['scene'] == BATTLE2_SPACE:
                                from .p12_pvp_guild_gaps import collect_resource
                                cycle, key = hub.deposits[ident][number]
                                if world.tw.get('guild_battle2_interact', key).get('profit'):
                                    ok = await db.chat(store.atomic, collect_resource, world.tw, war,
                                                       side[0], pid, number, key, int(now), cycle)
                                else:
                                    ok = await db.chat(store.atomic, _open_chest, world.tw, ident,
                                                       side[0], pid, number, int(now), key)
                            else:
                                ok = await db.chat(store.atomic, _open_chest, world.tw, ident, side[0],
                                                   pid, number, int(now))
                            if ok:
                                hub.chests[ident].pop(number, None)
                    changed |= bool(ok)
                    if not guild.present(world, peer):
                        continue
                    if flag and not ok:
                        await _reply(peer, 'guild_battle_interrupt_build_flag', 'idle')
                    if not flag:
                        await _reply(peer, 'rpc_interactcom_finish_collect_back', 0 if ok else 109306)
        if changed:
            latest = await db.chat(_query, 'SELECT * FROM guild_conflicts WHERE id=?', (ident,))
            if latest:
                await _show_force(world, latest[0], now=now)


async def force_request(world, player, name, now):
    hub, db = _hub(world), world.app.db
    pid = player.session.char.id
    entering = name == 'rpc_guild_enter_force_battle_space'
    flag = name == 'guild_force_battle_build_flag'
    war = None
    async with guild.guild_lock(world):
        async with player.lock:
            if not guild.present(world, player) or player.pending:
                return
            if name == 'guild_battle_interrupt_build_flag':
                if hub.building.pop(pid, None) is not None:
                    await _reply(player, name, 'idle')
                return
            if name == 'rpc_guild_force_battle_leave':
                hub.opening.pop(pid, None)
                hub.building.pop(pid, None)
                for pending in hub.force_queue.values():
                    pending.discard(pid)
                hub.participants.pop(pid, None)
                if player.actor.body.spaceno in FORCE_SPACES:
                    await world.visits.change(player, world.visits.home, reason='force_leave')
                return
            error = 0
            try:
                if entering:
                    war = await _join_force(world, player, now)
                else:
                    member = await db.chat(store.membership, pid)
                    _require(member, NO_GUILD)
                    gid = member[0]
                    wars = await db.chat(current_wars, gid, now, 'force')
                    war = next(iter(wars), None)
                    if flag:
                        _require(war and hub.participants.get(pid) == (gid, war['id'])
                                 and player.actor.body.spaceno == war['scene']
                                 and player.space_id == hub.maps.get(war['id']) and not player.combat.dead,
                                 NO_FLAG)
                        point = point_at(world.tw, war, now, player.actor.body.position)
                        _require(point and pid not in hub.building and pid not in hub.opening, NO_FLAG)
                        current = await db.chat(strongholds, world.app.codec, world.tw, war, now)
                        _require(current[point].get('owner') != world.app.codec.wire(gid), NO_FLAG)
                        # SERVER_DRAFT_POLICY: unlock_time is an interruptible
                        # hold, in seconds. Recheck position and roster on every tick.
                        hold = _force_rules(world.tw, war['scene'])['unlock_time']
                        hub.building[pid] = (war['id'], point, now + hold)
            except Refuse as exc:
                error = exc.code
            if entering:
                scene = war['scene'] if war else scheduled_scene(world.tw, now)
                back = ('rpc_guild_enter_force_battle2_space_back' if scene == BATTLE2_SPACE
                        else 'rpc_guild_enter_force_battle_space_back')
                info = {} if error else await db.chat(
                    guild.syn_data, world.app.codec, world.tw, pid, set(guild.online(world)), now)
                await _reply(player, back, error, back, info)
            elif flag:
                await _reply(player, 'guild_force_battle_build_flag_back', {'errcode': error})
            elif name == 'rpc_guild_force_battle_get_stronghold_info':
                current = await db.chat(strongholds, world.app.codec, world.tw, war, now)
                if war and war['scene'] == BATTLE2_SPACE:
                    for number, flag in hub.flags.get(war['id'], {}).items():
                        if number in current:
                            current[number]['id'] = flag.entity.wire_id
                await _reply(player, 'rpc_guild_battle_total_stronghold_data', current)
            else:
                data = force_data(world.app.codec, war) if war else {}
                if war:
                    data['secret_treasure'] = await db.chat(secret_counts, world.app.codec, war)
                await _reply(player, 'rpc_guild_force_battle_service', data)
        if entering and not error and war:
            await _show_force(world, war, enter=entering, now=now)


# treasure_hunt.py:81/122/145/254/440/473/621, treasure_hunt_comm.py:20..36,
# avatar/treasure_hunt.py:57 and avatar/treasure_cave.py:17/41.
HUNT_METHODS = {
    'treasure_location_check': 1, 'treasure_mining_prepare_check': 1, 'treasure_mining_start': 1,
    'treasure_mining_continue': 0, 'treasure_vote_vote': 1, 'treasure_exit_space': 0,
    'treasure_stop_navigation': 0, 'rpc_treasure_cave_sacrifice': 2,
    'rpc_treasure_cave_frisk': 1, 'rpc_treasure_cave_use_stuff': 2, 'rpc_treasure_cave_leave': 0,
}
NOT_TIME, NOT_SPACE, FAR, MEMBER_FAR, DISAGREE, COMPASS, SHOVEL = 10000, 10001, 217022, 10003, 10004, 10005, 10006
SIZE, NOT_TEAM, NOT_FOUND, BUSY, TIMEOUT, NOT_OPEN, LIMIT, MINE_FAIL = 10007, 10009, 10011, 10013, 10016, 10017, 109195, 10020
CAVE_COST, CAVE_OFFER, CAVE_DUP, CAVE_ID, CAVE_NO_MAP = 217016, 217017, 10062, 217018, 109522
RANDOM = SystemRandom()
HUNT, CAVE, LEDGER = 'treasure_data', 'treasure_cave_data', 'p11_hunt'
CAVE_SPACE = 1035
VOTE_BEGIN, VOTE_UPDATE, VOTE_END = 'team_vote_begin', 'team_vote_notify', 'team_vote_end'


@dataclass
class Hunt:
    tid: bytes
    leader: bytes
    party: tuple
    scene: int
    point: Actor
    expires: float
    compass: str
    rare: bool
    phase: str = 'navigate'
    votes: dict = field(default_factory=dict)
    deadline: float = 0
    started: tuple = ()

    @property
    def ident(self):
        return self.point.entity.wire_id

    def net_info(self, world):
        # hexm/common/net_info/treasure_net_info.py, positional order matters.
        return [self.ident, list(self.point.body.position), 'top' if self.rare else 'mid',
                self.phase in ('dig', 'done'), world.app.codec.wire(world.visits.instances[self.scene]),
                int(self.expires)]

    def vote(self, pid, value, now):
        _require(self.phase == 'vote' and pid in self.votes, NOT_OPEN)
        _require(now < self.deadline, TIMEOUT)
        _require(type(value) in (int, bool) and value in (0, 1), NOT_OPEN)
        _require(self.votes[pid] == 'n', BUSY)
        self.votes[pid] = 'a' if value else 'r'
        if not value:
            self.phase = 'found'
            return VOTE_END, False
        if all(x == 'a' for x in self.votes.values()):
            self.phase = 'approved'
            return VOTE_END, True
        return VOTE_UPDATE, False


def _party(world, player, *, lead=False):
    pid = player.session.entity.wire_id
    team = world.teams.by_member.get(pid)
    _require(team and (not lead or team.leader == pid), NOT_TEAM)
    members = tuple(m for m in team.slots if m)
    conf = world.tw.get('treasure_hunting', 0)
    # treasure_hunting_text[6,12]: 3..5 in a squad, not a raid.
    _require(conf['member_limint'] <= len(members) <= len(team.slots) == 5, SIZE)
    peers = [world.teams.active(m) for m in members]
    _require(all(p is not None and not p.pending and not p.combat.dead
                 and _level(world.tw, p.actor.body.level, 8) for p in peers), NOT_TEAM)
    return team, members, peers


def _hunt_window(tw, now):
    conf = tw.get('treasure_hunting', 0)
    lt = datetime.fromtimestamp(now, day_play.TZ)
    if lt.isoweekday() in conf['weekday']:
        for h, m, s in conf['daytime']:
            start = lt.replace(hour=h, minute=m, second=s, microsecond=0).timestamp()
            end = start + conf['duration'] * 60
            if start <= now < end:
                return end
    return 0


def _hunt_counter(tw, data, leader, now, *, claim=False):
    conf = tw.get('treasure_hunting', 0)
    last = data.get('ts_last_mine', 0)
    if last and day_play.game_day(tw, last) != day_play.game_day(tw, now):
        _require(now >= last, LIMIT)
        data.update(mine_count_day=0, mine_count_leader=0)
    _require(data.get('mine_count_day', 0) < conf['max_rewards_per_day'], LIMIT)
    if leader:
        _require(data.get('mine_count_leader', 0) < conf['leader_count'], LIMIT)
    if claim:
        data.update(mine_count_day=data.get('mine_count_day', 0) + 1,
                    mine_count_leader=data.get('mine_count_leader', 0) + int(leader),
                    ts_last_mine=int(now))


def _location(world, player, conf, rng):
    # SERVER_DRAFT_POLICY: archived Jiangnan navigation points for outdoor
    # hunts; the 七星 map only exports its transportation NPC and entrance.
    scene = player.actor.body.spaceno
    if scene == conf['jiangnan_space_no']:
        points = world.tw.rows[f'spaces.s{scene}.navipoint']
        return rng.choice([p['position'] for p in points.values() if p.get('position')])
    _require(scene == conf['gameplay_space_no'], NOT_SPACE)
    return world.tw.get(f'spaces.s{scene}.transportation_npc', 1)['position']


def create_hunt(world, player, item_key, now, rng=RANDOM):
    team, members, peers = _party(world, player, lead=True)
    conf = world.tw.get('treasure_hunting', 0)
    end = _hunt_window(world.tw, now)
    _require(end > now, NOT_TIME)
    bag = player.actor.properties.snapshot_root(NORMAL_BAG, View.STORE)
    _require(item_key and bag.get(item_key, {}).get('No') == conf['campus_id'], COMPASS)
    _require(team.tid not in _hub(world).hunts, BUSY)
    for p in peers:
        counter = p.actor.properties.snapshot_root(HUNT, View.STORE)
        _hunt_counter(world.tw, counter, p is player, now)
    pos = _location(world, player, conf, rng)
    rare = rng.random() < conf['top_treasure_prob']
    no = conf['top_stuff_id' if rare else 'stuff_id']
    entity = world.app.entity('CollectedEntity', new_id())
    # collect_consts.COLLECT_TAG_TREASURE. Visibility is filtered by team and instance.
    props = Properties(entity.guid, COLLECTED, LIVE_VERSION, dict(No=no, collect_tag=2, collector_num=0))
    actor = Actor(entity, props, Stationary(tuple(pos), player.actor.body.yaw), template=no)
    hunt = Hunt(team.tid, team.leader, members, player.actor.body.spaceno, actor, end, item_key, rare)
    _hub(world).hunts[team.tid] = hunt
    return hunt


def visible_treasure(world, player):
    hub = getattr(world, '_p11_treasure_war', None)
    if hub is None or not hub.hunts:
        return None
    pid = player.session.entity.wire_id
    team = world.teams.by_member.get(pid)
    hunt = hub.hunts.get(team.tid) if team else None
    if (hunt and hunt.phase not in ('navigate', 'done') and pid in hunt.party
            and hunt.scene == player.actor.body.spaceno and player.space_id == world.visits.instances.get(hunt.scene)):
        return hunt.point


def check_group(world, hunt, now, *, near=True):
    lead = world.teams.active(hunt.leader)
    _require(lead is not None and now < hunt.expires, NOT_TIME)
    team, members, peers = _party(world, lead, lead=True)
    _require(team.tid == hunt.tid and set(members) == set(hunt.party), NOT_TEAM)
    conf = world.tw.get('treasure_hunting', 0)
    for p in peers:
        is_lead = p is lead
        _require(_level(world.tw, p.actor.body.level, 8), NOT_TEAM)
        if not near and not is_lead:
            continue
        _require(hunt.scene == p.actor.body.spaceno and p.space_id == lead.space_id, NOT_SPACE)
        distance = math.dist(hunt.point.body.position, p.actor.body.position)
        radius = (world.tw.get('collection_stuffs', hunt.point.template)['mining_distance']
                  if is_lead and near else conf['observable_distance'] if is_lead
                  else conf['team_member_distance'])
        _require(distance <= radius, FAR if is_lead else MEMBER_FAR)
    return peers


async def _notify_hunt(world, hunt, event, data, err=0, *, only=None):
    for pid in hunt.party:
        if only is not None and pid != only:
            continue
        peer = world.teams.active(pid)
        if peer is not None:
            async with peer.lock:
                if guild.present(world, peer):
                    async with movement_delivery(peer.session):
                        await world.flush_owner(peer)
                        await peer.session.reply('treasure_event', event, err, data)


def _shovel(tw, data):
    conf = tw.get('treasure_hunting', 0)
    _require(not pay(data, 0, {conf['luoyangchan_id']: conf['luoyangchan_cost']}), SHOVEL)


def _start_vote(world, hunt, now):
    peers = check_group(world, hunt, now)
    _require(hunt.phase == 'found', BUSY)
    for p in peers:
        lead = p.session.entity.wire_id == hunt.leader
        _hunt_counter(world.tw, p.actor.properties.snapshot_root(HUNT, View.STORE), lead, now)
        if lead:
            _shovel(world.tw, p.actor.properties.snapshot(View.STORE))
    hunt.phase = 'vote'
    hunt.votes = {m: 'a' if m == hunt.leader else 'n' for m in hunt.party}
    hunt.deadline = now + world.tw.get('treasure_hunting', 0)['mining_max_ack_time']


def _begin_mining(world, hunt, now):
    check_group(world, hunt, now)
    _require(hunt.phase == 'approved', NOT_OPEN)
    leader = world.teams.active(hunt.leader)
    _shovel(world.tw, leader.actor.properties.snapshot(View.STORE))
    hunt.phase = 'dig'
    hunt.started = tuple(leader.actor.body.position)
    hunt.deadline = now + world.tw.get('collection_stuffs', hunt.point.template)['duration']


def _roll(tw, rid, rng=RANDOM):
    """Physical stacks/currencies for the verified hunt and cave reward packs.

    SERVER_DRAFT_POLICY: use locked base pools and sub-rewards. No synthetic
    exp_id curve, temporary event bonus, personality or conditional buff rolls.
    """
    result, goods = {}, Counter()
    row = tw.get('rewards', rid)
    for no, *amount in row.get('fixed_stuff', ()):
        goods[no] += amount[0] if len(amount) == 1 else rng.randint(*amount)
    for pool in row.get('random_stuff_list', ()):
        no, qty, _ = rng.choices(pool, weights=[r[2] for r in pool])[0]
        if no and qty:
            goods[no] += qty
    for pool in row.get('sub_reward_list', ()):
        no = rng.choices(pool, weights=[r[1] for r in pool])[0][0]
        if no:
            sub = _roll(tw, no, rng)
            goods.update(dict(sub['stuffs']))
            for money in ('gold', 'silver'):
                if money in sub:
                    result[money] = result.get(money, 0) + sub[money]
    for money in ('gold', 'silver'):
        if money in row:
            result[money] = result.get(money, 0) + rng.randint(*row[money])
    result['stuffs'] = [[no, qty] for no, qty in sorted(goods.items()) if qty]
    return result


def _grant(state, tw, reward):
    if reward['stuffs']:
        day_play.grant(state, tw, dict(reward['stuffs']), bound=True)
    for key in ('gold', 'silver'):
        if reward.get(key):
            state['base'][key] = state['base'].get(key, 0) + reward[key]


# avatar/treasure_cave:31,45 stores ID as the map key and calls int(ID).
# IdManager:46 checks a 16-byte base64-compatible string. Use its decimal
# subset locally. The wire key is opaque and scoped to this owner's cave.
def _cave_id(existing):
    while True:
        key = str(RANDOM.randrange(10**15, 10**16))
        if key not in existing:
            return key


def _valid_cave_id(key):
    return type(key) is str and len(key) == 16 and key.isascii() and key.isdecimal()


def cave_npcs(tw, rng=RANDOM):
    """TreasureCaveProp.create stores ID, No, npc_type, text_no and state.

    Verified TW treasure_cave_npcs[1..14] index to locked npcs[26001..26014].
    SERVER_DRAFT_POLICY: the two normal corpse populations only. The Qingming
    offerings in activity 151 are outside this local activity.
    """
    conf = tw.get('treasure_cave', CAVE_SPACE)
    result = {}
    for kind, pool in ((1, (26001, 26002)), (2, tuple(range(26003, 26015)))):
        for _ in range(rng.randint(*conf[f'npc{kind}_num'])):
            no = rng.choice(pool)
            tw.get('npcs', no)
            key = _cave_id(result)
            result[key] = dict(ID=key, No=no, npc_type=kind, text_no=-1, state=0)
    return result


def restore_treasure(data):
    data.setdefault(HUNT, {}).setdefault('mine_count_day', 0)
    for key in ('mine_count_leader', 'ts_last_mine'):
        data[HUNT].setdefault(key, 0)
    data[HUNT]['is_active'] = False
    ledger = data.setdefault(LEDGER, {})
    # Old drafts had a 24-hex key and no ID. Re-key without rerolling or
    # resetting a sacrifice / claim, including on a second login.
    for key, npc in list(ledger.items()):
        if not _valid_cave_id(key):
            del ledger[key]
            key = _cave_id(ledger)
            ledger[key] = npc
        npc['ID'] = key
    data[CAVE] = {'npcs': deepcopy(data[LEDGER])}


def cave_action(state, tw, name, key, *, extra=False, rng=RANDOM, rolled=None):
    """treasure_cave.py:218/258/272 and treasure_consts.CAVE_STATE_*."""
    _require(_valid_cave_id(key), CAVE_ID)
    npc = state.get(LEDGER, {}).get(key)
    _require(npc and npc.get('ID') == key and _level(tw, state['base']['level'], 8), CAVE_ID)
    conf = tw.get('treasure_cave', CAVE_SPACE)
    result = {}
    if name == 'rpc_treasure_cave_sacrifice':
        _require(type(extra) in (bool, int) and not extra, NOT_TIME)
        _require(npc['state'] == 0, CAVE_DUP)
        _require(not pay(state, 0, {conf['cl_id']: conf['cl_num']}), CAVE_COST)
        npc['state'] = 1
    elif name == 'rpc_treasure_cave_frisk':
        _require(npc['state'] != 2, CAVE_ID)
        _require(npc['state'] == 1, CAVE_OFFER)
        _require(npc['npc_type'] in (1, 2), CAVE_ID)
        result = rolled if rolled is not None else _roll(tw, conf[f"npc{npc['npc_type']}_reward"], rng)
        _grant(state, tw, result)
        npc['state'] = 2
    else:
        raise Refuse(NOT_TIME)
    state[CAVE] = {'npcs': deepcopy(state[LEDGER])}
    return result


def _reserve(db, rows):
    # Hold at most one undelivered result per player. A disconnected member
    # cannot lose the paid roll, and reconnect cannot change the rolled pack.
    for pid, *_ in rows:
        _require(not db.execute('SELECT 1 FROM p11_hunt_claims WHERE pid=? AND claimed=0',
                                (pid,)).fetchone(), BUSY)
    db.executemany('INSERT INTO p11_hunt_claims(pid,hunt,created,pack,leader,cave) VALUES(?,?,?,?,?,?)', rows)


def _pending(db, pid):
    return db.execute('SELECT hunt,created,pack,leader,cave FROM p11_hunt_claims WHERE pid=? AND claimed=0',
                      (pid,)).fetchone()


def _mark(db, pid, hunt):
    changed = db.execute('UPDATE p11_hunt_claims SET claimed=1 WHERE pid=? AND hunt=? AND claimed=0',
                         (pid, hunt))
    _require(changed.rowcount == 1, BUSY)


async def recover_locked(world, player, *, enter=False):
    """Run after owner creation or on a retry, under the individual player's lock."""
    db = world.app.db
    pid = player.session.char.id
    pending = await db.chat(_pending, pid)
    if not pending:
        return False
    ident, created, payload, leader, cave = pending
    reward = json.loads(payload)
    occupants = cave_npcs(world.tw) if cave else {}

    def apply(state):
        _hunt_counter(world.tw, state[HUNT], leader, created, claim=True)
        _grant(state, world.tw, reward)
        if day_play.DAY_PLAY in state:
            day_play.credit(state, world.tw, 8, created)
        # SERVER_DRAFT_POLICY: a top chest permits a visit to the separately
        # archived treasure cave. Keep unfinished rooms across reconnections.
        if cave and not any(n['state'] != 2 for n in state.get(LEDGER, {}).values()):
            state[LEDGER] = deepcopy(occupants)
            state[CAVE] = {'npcs': deepcopy(state[LEDGER])}
        return b'treasure_mined'

    try:
        apply(player.actor.properties.snapshot(View.STORE))
    except (FieldError, Refuse, day_play.Unsupported):
        return False
    receipt = await world.change_locked(player, 'p11:mine:' + ident + ':' + pid.hex(), apply,
                                        extra_commit=lambda conn, entity, _: _mark(conn, entity, ident))
    await db.delivered(receipt)
    if player.session.state == 'IN_GAME':
        async with movement_delivery(player.session):
            await world.flush_owner(player)
            await player.session.reply('treasure_event', 'mining_over_reward', 0, {'reward': reward})
        if cave and enter:
            await enter_cave_locked(world, player)
    return True


async def enter_cave_locked(world, player):
    if (not player.travel or player.pending or player.combat.dead or player.combat.in_battle
            or CAVE_SPACE in player.session.missing_maps or not player.actor.properties.has_root(LEDGER)):
        return False
    if not any(n['state'] != 2 for n in player.actor.properties.snapshot_root(LEDGER, View.STORE).values()):
        return False
    scene = world.tw.get('scene_info', CAVE_SPACE)
    await world.visits.story_transfer(player, CAVE_SPACE, scene['entrance'], scene.get('orientation', 0.),
                                      'treasure_cave', space_id=player.session.entity.wire_id)
    return True


async def _finish_hunt(world, hunt, now):
    _require(hunt.phase == 'dig' and now >= hunt.deadline, NOT_OPEN)
    peers = check_group(world, hunt, now)
    conf = world.tw.get('treasure_hunting', 0)
    leader = world.teams.active(hunt.leader)
    rid = conf['reward_top_treasure' if hunt.rare else 'reward_treasure_chest']
    rows = []
    for peer in peers:
        _hunt_counter(world.tw, peer.actor.properties.snapshot_root(HUNT, View.STORE), peer is leader, now)
        reward = _roll(world.tw, rid)
        if peer is leader:
            bonus = _roll(world.tw, conf['leader_treasure_chest'])
            stacks = Counter(dict(reward['stuffs']))
            stacks.update(dict(bonus['stuffs']))
            reward['stuffs'] = [[k, v] for k, v in sorted(stacks.items())]
            for key in ('gold', 'silver'):
                if key in bonus:
                    reward[key] = reward.get(key, 0) + bonus[key]
        rows.append((peer.session.char.id, hunt.ident.hex(), int(now), json.dumps(reward),
                     int(peer is leader), int(hunt.rare)))

    # SERVER_DRAFT_POLICY: one shovel paid by the initiator. No unverified
    # compass destruction rate. The server clock, never the C2S, finishes work.
    def debit(state):
        _require(state[NORMAL_BAG].get(hunt.compass, {}).get('No') == conf['campus_id'], COMPASS)
        _shovel(world.tw, state)
        return b'mine_cost'

    async with leader.lock:
        _require(guild.present(world, leader) and not leader.combat.in_battle
                 and tuple(leader.actor.body.position) == hunt.started, MINE_FAIL)
        check_group(world, hunt, now)
        debit(leader.actor.properties.snapshot(View.STORE))
        for pid, *_ in rows:
            _require(not await world.app.db.chat(_pending, pid), BUSY)
        receipt = await world.change_locked(leader, 'p11:dig:' + hunt.ident.hex(), debit,
                                            extra_commit=lambda conn, *_: _reserve(conn, rows))
        hunt.phase = 'done'
        _hub(world).hunts.pop(hunt.tid, None)
        await world.app.db.delivered(receipt)
    await _notify_hunt(world, hunt, 'mining_over', {})
    for peer in peers:
        async with peer.lock:
            if guild.present(world, peer):
                await recover_locked(world, peer, enter=True)


async def use_compass(world, player, raw_id):
    """Called before the generic rpc_use_stuff lock. Return False for other items."""
    key = instance_key(raw_id)
    conf = world.tw.get('treasure_hunting', 0)
    bag = player.actor.properties.snapshot_root(NORMAL_BAG, View.STORE)
    if not key or bag.get(key, {}).get('No') != conf['campus_id']:
        return False
    async with _hub(world).treasure_lock, player.lock:
        if not guild.present(world, player) or player.pending:
            # Let the outer handler distinguish a pending transfer from logout.
            return False
        try:
            hunt = create_hunt(world, player, key, int(time.time()))
            code = 0
            data = {'campus_id': raw_id, 'pos': list(hunt.point.body.position)}
        except Refuse as e:
            code, data = e.code, {}
        await _reply(player, 'treasure_event', 'use_campus', code, data)
        # Also release the bag action (imp_stuffs:16, stuff_service:221–222).
        await _reply(player, 'rpc_stuff_operation_back', 1, code, {'No': conf['campus_id']})
    return True


async def cave_request(world, player, name, args):
    async with player.lock:
        if not guild.present(world, player) or player.pending:
            return
        if name == 'rpc_treasure_cave_leave':
            if player.actor.body.spaceno == CAVE_SPACE:
                await world.visits.change(player, world.visits.home, reason='leave_cave')
            return
        raw = args[0]
        key = raw.decode('ascii') if type(raw) is bytes and len(raw) == 16 and raw.isdigit() else None
        err = 0
        try:
            _require(player.actor.body.spaceno == CAVE_SPACE and player.space_id == player.session.char.id
                     and not player.combat.dead, CAVE_NO_MAP)
            _require(key, CAVE_ID)
            extra = args[1] if len(args) > 1 else False
            reward = cave_action(player.actor.properties.snapshot(View.STORE), world.tw, name, key, extra=extra)

            def edit(state):
                cave_action(state, world.tw, name, key, extra=extra, rolled=reward)
                return b'cave'

            receipt = await world.change_locked(player, uuid4().hex, edit)
            await world.app.db.delivered(receipt)
        except Refuse as exc:
            err = exc.code
        except (FieldError, day_play.Unsupported):
            err = MINE_FAIL
        # imp_treasure_hunt:21,25,33 forwards *ldata into the one-id callbacks.
        async with movement_delivery(player.session):
            await world.flush_owner(player)
            await player.session.reply(name, err, [key or ''])


async def abandon_collection(world, player):
    hub = _hub(world)
    pid = player.session.entity.wire_id
    team = world.teams.by_member.get(pid)
    async with hub.treasure_lock:
        hunt = hub.hunts.get(team.tid) if team else None
        if not hunt or pid != hunt.leader or hunt.phase not in ('dig', 'approved', 'vote'):
            return False
        hunt.phase = 'found'
        await _notify_hunt(world, hunt, 'mining_over', {}, MINE_FAIL)
        return True


async def hunt_request(world, player, name, args, now):
    hub = _hub(world)
    pid = player.session.entity.wire_id
    event = 'location_check_back' if name == 'treasure_location_check' else 'mining_start'
    async with hub.treasure_lock:
        if not guild.present(world, player) or player.pending:
            return
        hunt = None
        try:
            if name == 'treasure_exit_space':
                if player.actor.body.spaceno == world.tw.get('treasure_hunting', 0)['gameplay_space_no']:
                    async with player.lock:
                        if guild.present(world, player):
                            await world.visits.change(player, world.visits.home, reason='treasure_exit')
                return
            if name == 'treasure_mining_continue':
                async with player.lock:
                    if await recover_locked(world, player):
                        return
            team, _, _ = _party(world, player, lead=name != 'treasure_vote_vote')
            hunt = hub.hunts.get(team.tid)
            if name == 'treasure_stop_navigation':
                if hunt and hunt.phase == 'navigate' and hunt.leader == pid:
                    del hub.hunts[hunt.tid]
                return
            _require(hunt and hunt.leader == team.leader, NOT_FOUND)
            if name == 'treasure_location_check':
                key = instance_key(args[0])
                bag = player.actor.properties.snapshot_root(NORMAL_BAG, View.STORE)
                _require(key == hunt.compass and bag.get(key, {}).get('No')
                         == world.tw.get('treasure_hunting', 0)['campus_id'], COMPASS)
                check_group(world, hunt, now, near=False)
                _require(hunt.phase in ('navigate', 'found'), BUSY)
                new = hunt.phase == 'navigate'
                hunt.phase = 'found'
                await _notify_hunt(world, hunt, 'sync_data', {'_team_t': [hunt.net_info(world)]})
                await _notify_hunt(world, hunt, event, {'new': new, 'id': hunt.ident}, only=pid)
            elif name == 'treasure_vote_vote':
                event = 'treasure_vote_state_change'
                check_group(world, hunt, now)
                cmd, success = hunt.vote(pid, args[0], now)
                if success:
                    conf = world.tw.get('treasure_hunting', 0)
                    hunt.deadline = now + world.tw.get('collection_stuffs', conf['wajue_id'])['duration']
                await _notify_hunt(world, hunt, event, {'cmd': cmd, 'votes': dict(hunt.votes), 'success': success})
            else:
                if name != 'treasure_mining_continue':
                    _require(type(args[0]) is bytes and args[0] == hunt.ident, NOT_FOUND)
                if hunt.phase == 'approved':
                    _require(now >= hunt.deadline, NOT_OPEN)
                    _begin_mining(world, hunt, now)
                    await _notify_hunt(world, hunt, event, {'is_open': True, 'id': hunt.ident}, only=pid)
                else:
                    _require(name != 'treasure_mining_continue', NOT_OPEN)
                    _start_vote(world, hunt, now)
                    await _notify_hunt(world, hunt, event, {'is_open': False, 'id': hunt.ident}, only=pid)
                    await _notify_hunt(world, hunt, 'treasure_vote_state_change',
                                       {'cmd': VOTE_BEGIN, 'votes': dict(hunt.votes), 'success': False})
        except Refuse as exc:
            data = {'pos': list(hunt.point.body.position)} if hunt and exc.code == FAR else {}
            async with player.lock:
                if guild.present(world, player):
                    await _reply(player, 'treasure_event', event, exc.code, data)


async def handle(session, name, args):
    world, player = guild.actor(session)
    if player is None:
        return
    now = time.time()
    if name in ('rpc_guild_declare_war_to_other_guild', 'rpc_guild_declare_war_in_single_space'):
        await declare(world, player, name, args, int(now))
    elif name in (VAULT_DISPATCH, VAULT_RECEIVE):
        await vault_request(world, player, name, args)
    elif name in WAR_METHODS:
        await force_request(world, player, name, int(now))
    elif name.startswith('rpc_treasure_cave_'):
        await cave_request(world, player, name, args)
    elif name in HUNT_METHODS:
        await hunt_request(world, player, name, args, now)


def _expire(db, now, tw=None):
    due = _query(db, "SELECT * FROM guild_conflicts WHERE closed=0 AND ends<=?", (now,))
    close_due(db, now)
    done = []
    for row in due:
        if row['kind'] == 'force' and tw is not None:
            settle_vault(db, tw, row['id'])
        done.extend(_query(db, 'SELECT * FROM guild_conflicts WHERE id=?', (row['id'],)))
    return (done,
            bool(db.execute('SELECT 1 FROM guild_conflicts WHERE closed=0 LIMIT 1').fetchone()))


async def tick(world, now):
    """One scheduler per world. Never called under any individual player lock."""
    hub = _hub(world)
    if now >= hub.next_tick:
        hub.next_tick = int(now) + 1
        async with guild.guild_lock(world):
            finished = []
            if hub.active:
                finished, hub.active = await world.app.db.chat(store.atomic, _expire, int(now), world.tw)
                if not hub.active:
                    hub.opponents = {}
                elif hub.opponents is None or finished:
                    await refresh_opponents(world, now)
            if len(world.players) >= 2:
                await _schedule_force(world, int(now))
            for war in finished:
                if war['kind'] == 'force':
                    await _show_force(world, war, now=now)
                else:
                    for gid in (war['host'], war['guest']):
                        recipients = await world.app.db.chat(store.member_ids, gid)
                        await guild.broadcast(world, recipients, 'rpc_notify_guild_syn_data', {})
            if hub.maps:
                await _force_tick(world, now)
    if not hub.hunts:
        return
    async with hub.treasure_lock:
        for hunt in list(hub.hunts.values()):
            try:
                if now >= hunt.expires:
                    del hub.hunts[hunt.tid]
                    await _notify_hunt(world, hunt, 'activity_time_end', {})
                    continue
                lead = world.teams.active(hunt.leader)
                team = world.teams.by_member.get(hunt.leader)
                if not lead or not team or team.tid != hunt.tid or team.leader != hunt.leader:
                    del hub.hunts[hunt.tid]
                    await _notify_hunt(world, hunt, 'mining_over', {}, NOT_TEAM)
                    continue
                if hunt.phase == 'vote' and now >= hunt.deadline:
                    hunt.phase = 'found'
                    await _notify_hunt(world, hunt, 'treasure_vote_state_change',
                                       {'cmd': VOTE_END, 'votes': dict(hunt.votes), 'success': False})
                elif hunt.phase == 'dig':
                    _require(not lead.combat.dead and not lead.combat.in_battle
                             and tuple(lead.actor.body.position) == hunt.started, MINE_FAIL)
                    if now >= hunt.deadline:
                        await _finish_hunt(world, hunt, now)
            except Refuse as exc:
                hunt.phase = 'found'
                await _notify_hunt(world, hunt, 'mining_over', {}, exc.code)


def _live_guild(world, hub, player):
    """guild.sync_locked publishes a durable revision for every guild change.

    Avoid copying the full member roster once per target and combat cue.
    The weak key also separates sessions with the same stored revision.
    """
    props = player.actor.properties
    cached = hub.memberships.get(props)
    if cached is None or cached[0] != props.revision:
        wire = props.snapshot_root('guild', View.OWNER).get('gid')
        cached = hub.memberships[props] = props.revision, guild.parse_id(world, wire)
    return cached[1]


def war_pair(world, attacker, victim, *, now=None):
    """Check current sessions, live membership and the published war window.

    SERVER_DRAFT_POLICY: Honor field safe areas and their exit protection.
    Restrict force battles to the assigned guilds in one private map.
    """
    hub = getattr(world, '_p11_treasure_war', None)
    if (not hub or not hub.opponents or victim is None or victim is attacker
            or victim.pending or victim.combat.dead or attacker.pending or attacker.combat.dead
            or not guild.present(world, attacker) or not guild.present(world, victim)
            or attacker.space_id != victim.space_id):
        return False
    scene = attacker.actor.body.spaceno
    if scene != victim.actor.body.spaceno:
        return False
    ids = attacker.session.char.id, victim.session.char.id
    if any(p.session.entity.wire_id in world.p11_team.spar.battles for p in (attacker, victim)):
        return False
    force = scene in FORCE_SPACES
    if not force and scene not in world.tw.get('guild_declare_war', 1)['war_map']:
        return False
    groups = []
    for peer in (attacker, victim):
        if (not _level(world.tw, peer.actor.body.level, 331) or not force and world.p11_team.spar.protected(peer)
                or not peer.actor.properties.has_root('guild')):
            return False
        groups.append(_live_guild(world, hub, peer))
    first, second = groups
    now = int(time.time() if now is None else now)
    if force:
        entry = hub.opponents.get((first, second, scene))
        return bool(entry and entry[0] <= now < entry[1] and hub.maps.get(entry[2]) == attacker.space_id
                    and hub.participants.get(ids[0]) == (first, entry[2])
                    and hub.participants.get(ids[1]) == (second, entry[2]))
    return any(entry and entry[0] <= now < entry[1] for entry in (
        hub.opponents.get((first, second, scene)), hub.opponents.get((first, second, 0))))


class WarEnded(Exception):
    """A membership change or the end of a war cancelled the in-flight hit."""


def hit_guard(world, attacker, victim, event_id, fatal):
    """Commit a confirmed lethal hit and its single score on the same DB connection."""
    tw, scene = world.tw, attacker.actor.body.spaceno
    a, b = attacker.session.char.id, victim.session.char.id
    hub = _hub(world)
    parties = hub.participants.get(a), hub.participants.get(b)

    def verify(db, entity, saved):
        now = int(time.time())
        found = _opposed(db, tw, a, b, scene, now)
        if not found or entity != b:
            raise WarEnded
        war, first, second = found
        if scene in FORCE_SPACES and parties != ((first, war['id']), (second, war['id'])):
            raise WarEnded
        if fatal and (saved['attr']['HP'] != 0 or not score(db, tw, war['id'], first, 'kill', event_id, now)):
            raise WarEnded

    return verify


def _opposed(db, tw, attacker, victim, scene, now):
    a, b = store.membership(db, attacker), store.membership(db, victim)
    if not a or not b or a[0] == b[0]:
        return None
    kind = 'force' if scene in FORCE_SPACES else 'war'
    if kind == 'war' and scene not in tw.get('guild_declare_war', 1)['war_map']:
        return None
    for war in current_wars(db, a[0], now, kind):
        if kind == 'force' and now < war['ends'] - _force_rules(tw, war['scene'])['last_time'] * 60:
            continue
        if b[0] in (war['host'], war['guest']) and war['scene'] in (0, scene):
            return war, a[0], b[0]
    if kind == 'war':
        from .p12_pvp_guild_gaps import alliance_opposed
        return alliance_opposed(db, a[0], b[0], scene, now)
    return None


async def opposed(world, attacker, victim, *, death_event=None, now=None):
    """For the PvP resolver. Handle each confirmed life/death sequence once."""
    now = int(time.time() if now is None else now)
    if not war_pair(world, attacker, victim, now=now):
        return False
    if death_event is None:
        return True
    scene = attacker.actor.body.spaceno
    ids = attacker.session.char.id, victim.session.char.id
    hub = _hub(world)
    parties = tuple(hub.participants.get(pid) for pid in ids)
    tw = world.tw

    def credit(db):
        found = _opposed(db, tw, *ids, scene, now)
        if not found:
            return False
        war, first, second = found
        if scene in FORCE_SPACES and parties != ((first, war['id']), (second, war['id'])):
            return False
        return score(db, tw, war['id'], first, 'kill', death_event, now)

    return await world.app.db.chat(store.atomic, credit)
