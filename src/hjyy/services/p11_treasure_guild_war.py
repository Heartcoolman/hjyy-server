"""TW 63.1.1.79 七星秘宝、帮派宣战、金陵夺宝 (server-only draft).

guild_declare_battle_launch.py:45,224,346/348 sends gid, [scene], ts and
use_stuff. Fees and the three-day escalation are in guild_declare_war[1],
avatar/guild.py:5421/5428 and guild_declare_war_cost_ratio. A declaration and
its exact charge share one SQLite transaction. guild_declare_service:503,510
consumes (e_c, info) and is_host/opponent_name; no invented client result RPC.
guild_force_handler:29/122, imp_guild_force_battle:19 and guild_battle_info
use stronghold_num keyed by guild id, independent of private member inventory.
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

from hjyy.protocol.entity_id import new_id
from hjyy.storage import guild as store
from hjyy.sync.adventure import COLLECTED
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, LIVE_VERSION
from hjyy.sync.schema import View
from . import day_play, guild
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
}

# Moved into the shared migration runner by the merger. The FK prevents a
# dissolved guild from claiming a later guild's match, even with the same name.
SCHEMA = """
CREATE TABLE IF NOT EXISTS guild_conflicts (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('war','force')),
    host BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    guest BLOB NOT NULL REFERENCES guilds(gid) ON DELETE CASCADE,
    scene INTEGER NOT NULL, starts INTEGER NOT NULL, ends INTEGER NOT NULL,
    cost INTEGER NOT NULL, item INTEGER NOT NULL,
    host_score INTEGER NOT NULL DEFAULT 0, guest_score INTEGER NOT NULL DEFAULT 0,
    host_flags INTEGER NOT NULL DEFAULT 0, guest_flags INTEGER NOT NULL DEFAULT 0,
    closed INTEGER NOT NULL DEFAULT 0, winner BLOB, map_id BLOB, settled_at INTEGER,
    CHECK(host != guest AND starts < ends AND cost >= 0 AND item >= 0)
);
CREATE INDEX IF NOT EXISTS idx_guild_conflicts_open ON guild_conflicts(closed,kind,ends);
CREATE TABLE IF NOT EXISTS guild_conflict_events (
    war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    event_id TEXT NOT NULL, gid BLOB NOT NULL, at INTEGER NOT NULL, action TEXT NOT NULL,
    PRIMARY KEY(war,event_id)
);
CREATE TABLE IF NOT EXISTS guild_conflict_members (
    war INTEGER NOT NULL REFERENCES guild_conflicts(id) ON DELETE CASCADE,
    pid BLOB NOT NULL, gid BLOB NOT NULL, credited INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(war,pid)
);
CREATE INDEX IF NOT EXISTS idx_guild_conflict_members_pending ON guild_conflict_members(pid,credited);
CREATE TABLE IF NOT EXISTS p11_hunt_claims (
    pid BLOB NOT NULL, hunt TEXT NOT NULL, created INTEGER NOT NULL, pack TEXT NOT NULL,
    leader INTEGER NOT NULL, cave INTEGER NOT NULL, claimed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(pid, hunt)
);
"""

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
    row = tw.get('play_index', play)
    for weekday, (hour, minute) in zip(row['require_open_date'], row['require_open_time']):
        if weekday == local.isoweekday():
            start = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
            return 0 <= (local - start).total_seconds() < row['require_duration'] * 3600
    return False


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
    cost, item, count = fee(tw, history, scene is not None, use_stuff)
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


def score(db, tw, war_id, gid, action, event_id, now):
    """Accept only authoritative, unique kills/assists/captures, never a client score."""
    rows = _query(db, 'SELECT * FROM guild_conflicts WHERE id=?', (war_id,))
    if not rows or type(event_id) is not str or not event_id:
        return False
    war = rows[0]
    if (war['closed'] or not war['starts'] <= now < war['ends']
            or gid not in (war['host'], war['guest'])):
        return False
    force = war['kind'] == 'force'
    rules = tw.get('guild_force_battle_base' if force else 'guild_declare_war', 1)
    keys = {'kill': 'kill_score', 'damage': 'damage_assist_score', 'heal': 'heal_assist_score'}
    if force:
        keys.update(boss='kill_boss_score', flag='occupy_base')
    if action not in keys:
        return False
    if action == 'flag' and db.execute("""SELECT 1 FROM guild_conflict_events WHERE war=?
            AND gid=? AND action='flag' AND at>?""", (war_id, gid, now - rules['point_cd'])).fetchone():
        return False
    if not db.execute('INSERT OR IGNORE INTO guild_conflict_events VALUES(?,?,?,?,?)',
                      (war_id, event_id, gid, now, action)).rowcount:
        return False
    side = 'host' if gid == war['host'] else 'guest'
    flags = int(action == 'flag')
    db.execute(f'UPDATE guild_conflicts SET {side}_score={side}_score+?, {side}_flags={side}_flags+? '
               'WHERE id=?', (rules[keys[action]], flags, war_id))
    if flags and war[side + '_flags'] + flags >= rules['win_point']:
        # GuildBattleInfo.handle_guild_battle_stronghold_change: a flag victory
        # takes precedence over a lead accumulated by fighting.
        db.execute('UPDATE guild_conflicts SET closed=1,winner=?,settled_at=? WHERE id=? AND closed=0',
                   (gid, now, war_id))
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
            await db.delivered(receipt)
        except Refuse as exc:
            await _reply(player, 'rpc_guild_declare_war_to_other_guild_back', exc.code, {})
            return
        _hub(world).active = True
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


@dataclass
class LocalHub:
    force_queue: dict = field(default_factory=dict)
    participants: dict = field(default_factory=dict)
    maps: dict = field(default_factory=dict)
    active: bool = True
    next_tick: int = 0
    treasure_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    hunts: dict = field(default_factory=dict)


def _hub(world):
    if not hasattr(world, '_p11_treasure_war'):
        world._p11_treasure_war = LocalHub()
    return world._p11_treasure_war


def force_match(db, tw, gid, opponent, now):
    a, b = store.guild(db, gid), store.guild(db, opponent)
    _require(a and b and gid != opponent and a['hostnum'] == b['hostnum'], TARGET_MISSING)
    _require(a['gid_force'] in guild.force_ids(tw) and b['gid_force'] in guild.force_ids(tw)
             and a['gid_force'] != b['gid_force'], guild.FORCE_NOT_IN_TABLE)
    _require(not current_wars(db, gid, now, 'force') and not current_wars(db, opponent, now, 'force'), DUPLICATE)
    # SERVER_DRAFT_POLICY: a local pair starts when both guilds sign up, using
    # last_time in minutes. No remote competition schedule or league simulation.
    end = now + tw.get('guild_force_battle_base', 1)['last_time'] * 60
    key = db.execute("""INSERT INTO guild_conflicts(kind,host,guest,scene,starts,ends,cost,item,map_id)
                       VALUES('force',?,?,?,?,?,0,0,?)""",
                     (gid, opponent, FORCE_SPACE, now, end, new_id())).lastrowid
    return _query(db, 'SELECT * FROM guild_conflicts WHERE id=?', (key,))[0]


def force_data(codec, war):
    # guild_battle_info.py:458 indexes the event dictionary by guild id.
    return {'stronghold_num': {
        codec.wire(war[side]): {'score': war[side + '_score'],
                                 'stronghold_num': war[side + '_flags'],
                                 'stronghold_occupy_num': war[side + '_flags']}
        for side in ('host', 'guest')}}


def strongholds(db, codec, tw, battle):
    """guild_battle_stronghold_manager:77 and guild_service:813/823.

    SERVER_DRAFT_POLICY: show the sequence of captured flags. The seven
    point IDs were verified in guild_force_battle_stronghold_position but
    its geography is not locked. The local encounter uses the two bases.
    """
    if not battle:
        return {}
    count = tw.get('guild_force_battle_base', 1)['baozang_upper_limit']
    flags = db.execute("""SELECT gid FROM guild_conflict_events
        WHERE war=? AND action='flag' ORDER BY at,rowid""", (battle['id'],))
    points = {}
    for event, (owner,) in enumerate(flags):
        number = event % count + 1
        point = points.setdefault(number, dict(No=number, order=number, ownership={}))
        point['owner'] = codec.wire(owner)
        point['ownership'][event // count + 1] = point['owner']
    return points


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
    force = {}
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
        force = dict(match=info, no_match=False, cur_info=dict(score_data, ts=war['starts']))
    return dict(declare_war=data, history_declare_war=history,
                declare_war_ts_list=[[w['starts'], w['scene']] for w in active],
                history_declare_war_result=results, force_battle=force)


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


def _join(db, tw, pid, queued, now):
    member = store.membership(db, pid)
    _require(member and member[1] != guild.APPRET, NO_GUILD)
    gid = member[0]
    own = store.guild(db, gid)
    _require(own and own['gid_force'] in guild.force_ids(tw), guild.FORCE_NOT_IN_TABLE)
    wars = current_wars(db, gid, now, 'force')
    if wars:
        return gid, wars[0]
    for opponent, entrants in queued:
        if opponent == gid:
            continue
        guest = store.guild(db, opponent)
        if (not guest or guest['gid_force'] not in guild.force_ids(tw)
                or guest['gid_force'] == own['gid_force'] or guest['hostnum'] != own['hostnum']
                or current_wars(db, opponent, now, 'force')
                or not any((store.membership(db, m) or (None,))[0] == opponent for m in entrants)):
            continue
        return gid, force_match(db, tw, opponent, gid, now)
    return gid, None


async def _show_force(world, war, *, enter=False):
    """Caller holds guild_lock. Each player is visited under a separate lock."""
    hub = _hub(world)
    rules = world.tw.get('guild_force_battle_base', 1)
    data = force_data(world.app.codec, war)
    space = hub.maps.setdefault(war['id'], war['map_id'])
    players = guild.online(world)
    for pid, (gid, ident) in tuple(hub.participants.items()):
        if ident != war['id'] or pid not in players:
            continue
        peer = players[pid]
        async with peer.lock:
            if not guild.present(world, peer):
                continue
            if (enter and peer.travel and not peer.pending and not peer.combat.dead
                    and not peer.combat.in_battle and FORCE_SPACE not in peer.session.missing_maps
                    and peer.actor.body.spaceno != FORCE_SPACE
                    and not world.visits.is_dungeon(peer.actor.body.spaceno)):
                side = 'default_1' if war['host'] == gid else 'default_2'
                await world.visits.story_transfer(peer, FORCE_SPACE, rules[side], rules[side + '_face'],
                                                  'force_battle', space_id=world.app.codec.wire(space))
            if peer.actor.body.spaceno == FORCE_SPACE and peer.space_id == space:
                if enter:
                    await world.app.db.chat(store.atomic, _participate, war['id'], pid, gid)
                if war['closed']:
                    await recover_force_locked(world, peer)
            await _reply(peer, 'rpc_guild_force_battle_service', data)
            if (war['closed'] and peer.actor.body.spaceno == FORCE_SPACE
                    and peer.space_id == space):
                await world.visits.change(peer, world.visits.home, reason='force_end')
    if war['closed']:
        hub.participants = {k: v for k, v in hub.participants.items() if v[1] != war['id']}
        hub.maps.pop(war['id'], None)


async def _join_force(world, player, now):
    hub, db = _hub(world), world.app.db
    rules = world.tw.get('guild_force_battle_base', 1)
    pid = player.session.char.id
    _require(now >= _open_at(world) and _level(world.tw, player.actor.body.level, 14)
             and activity_open(world.tw, 14, now)
             and player.travel and not player.combat.dead and not player.combat.in_battle
             and FORCE_SPACE not in player.session.missing_maps, FORCE_TIME)
    online = guild.online(world)
    queued = [(gid, set(entries) & online.keys()) for gid, entries in hub.force_queue.items()]
    gid, war = await db.chat(store.atomic, _join, world.tw, pid, queued, now)
    if not war:
        pending = hub.force_queue.setdefault(gid, set())
        _require(pid in pending or len(pending) < rules['battle_max_people'], FORCE_TIME)
        pending.add(pid)
        return None
    for side in ('host', 'guest'):
        group = war[side]
        candidates = hub.force_queue.pop(group, set())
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
    hub.active = True
    return war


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
            if name == 'rpc_guild_force_battle_leave':
                for pending in hub.force_queue.values():
                    pending.discard(pid)
                hub.participants.pop(pid, None)
                if player.actor.body.spaceno == FORCE_SPACE:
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
                                 and player.actor.body.spaceno == FORCE_SPACE
                                 and player.space_id == hub.maps.get(war['id']) and not player.combat.dead,
                                 NO_FLAG)
                        # SERVER_DRAFT_POLICY: use the real opposing base as the local
                        # capture point. No unlocked stronghold coordinate is invented.
                        conf = world.tw.get('guild_force_battle_base', 1)
                        target = conf['default_2' if war['host'] == gid else 'default_1']
                        _require(math.dist(player.actor.body.position, target) <= conf['height_limit'], NO_FLAG)
                        ok = await db.chat(store.atomic, score, world.tw, war['id'], gid, 'flag',
                                           uuid4().hex, now)
                        _require(ok, NO_FLAG)
                        war = (await db.chat(_query, 'SELECT * FROM guild_conflicts WHERE id=?',
                                             (war['id'],)))[0]
            except Refuse as exc:
                error = exc.code
            if entering:
                back = 'rpc_guild_enter_force_battle_space_back'
                info = {} if error else await guild.viewer_data(world, pid)
                await _reply(player, back, error, back, info)
            elif flag:
                await _reply(player, 'guild_force_battle_build_flag_back', {'errcode': error})
            elif name == 'rpc_guild_force_battle_get_stronghold_info':
                current = await db.chat(strongholds, world.app.codec, world.tw, war)
                await _reply(player, 'rpc_guild_battle_total_stronghold_data', current)
            else:
                await _reply(player, 'rpc_guild_force_battle_service',
                             force_data(world.app.codec, war) if war else {})
        if (flag or entering) and not error and war:
            await _show_force(world, war, enter=entering)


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
            result[uuid4().hex[:24]] = dict(No=no, npc_type=kind, text_no=-1, state=0)
    return result


def restore_treasure(data):
    data.setdefault(HUNT, {}).setdefault('mine_count_day', 0)
    for key in ('mine_count_leader', 'ts_last_mine'):
        data[HUNT].setdefault(key, 0)
    data[HUNT]['is_active'] = False
    data.setdefault(LEDGER, {})
    data[CAVE] = {'npcs': deepcopy(data[LEDGER])}


def cave_action(state, tw, name, key, *, extra=False, rng=RANDOM, rolled=None):
    """treasure_cave.py:218/258/272 and treasure_consts.CAVE_STATE_*."""
    npc = state.get(LEDGER, {}).get(key)
    _require(npc and _level(tw, state['base']['level'], 8), CAVE_ID)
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
            return True
        try:
            hunt = create_hunt(world, player, key, int(time.time()))
            code = 0
            data = {'campus_id': raw_id, 'pos': list(hunt.point.body.position)}
        except Refuse as e:
            code, data = e.code, {}
        await _reply(player, 'treasure_event', 'use_campus', code, data)
    return True


async def cave_request(world, player, name, args):
    async with player.lock:
        if not guild.present(world, player) or player.pending:
            return
        if name == 'rpc_treasure_cave_leave':
            if player.actor.body.spaceno == CAVE_SPACE:
                await world.visits.change(player, world.visits.home, reason='leave_cave')
            return
        key = instance_key(args[0])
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
    elif name in WAR_METHODS:
        await force_request(world, player, name, int(now))
    elif name.startswith('rpc_treasure_cave_'):
        await cave_request(world, player, name, args)
    elif name in HUNT_METHODS:
        await hunt_request(world, player, name, args, now)


def _expire(db, now):
    due = _query(db, "SELECT * FROM guild_conflicts WHERE closed=0 AND ends<=?", (now,))
    close_due(db, now)
    return ([dict(row, closed=1) for row in due],
            bool(db.execute('SELECT 1 FROM guild_conflicts WHERE closed=0 LIMIT 1').fetchone()))


async def tick(world, now):
    """One scheduler per world. Never called under any individual player lock."""
    hub = _hub(world)
    if hub.active and now >= hub.next_tick:
        hub.next_tick = int(now) + 1
        async with guild.guild_lock(world):
            finished, hub.active = await world.app.db.chat(store.atomic, _expire, int(now))
            for war in finished:
                if war['kind'] == 'force':
                    await _show_force(world, war)
                else:
                    for gid in (war['host'], war['guest']):
                        recipients = await world.app.db.chat(store.member_ids, gid)
                        await guild.broadcast(world, recipients, 'rpc_notify_guild_syn_data', {})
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


def _opposed(db, tw, attacker, victim, scene, now):
    a, b = store.membership(db, attacker), store.membership(db, victim)
    if not a or not b or a[0] == b[0]:
        return None
    kind = 'force' if scene == FORCE_SPACE else 'war'
    if kind == 'war' and scene not in tw.get('guild_declare_war', 1)['war_map']:
        return None
    for war in current_wars(db, a[0], now, kind):
        if b[0] in (war['host'], war['guest']) and war['scene'] in (0, scene):
            return war, a[0], b[0]
    return None


async def opposed(world, attacker, victim, *, death_event=None, now=None):
    """For the PvP resolver. Handle each confirmed life/death sequence once."""
    now = int(time.time() if now is None else now)
    scene = attacker.actor.body.spaceno
    if (scene != victim.actor.body.spaceno or attacker.space_id != victim.space_id
            or not _level(world.tw, attacker.actor.body.level, 331)
            or not _level(world.tw, victim.actor.body.level, 331)):
        return False
    ids = attacker.session.char.id, victim.session.char.id
    found = await world.app.db.chat(_opposed, world.tw, *ids, scene, now)
    if not found:
        return False
    war, first, second = found
    if scene == FORCE_SPACE:
        hub = _hub(world)
        if (hub.maps.get(war['id']) != attacker.space_id
                or hub.participants.get(ids[0]) != (first, war['id'])
                or hub.participants.get(ids[1]) != (second, war['id'])):
            return False
    if death_event is not None:
        return await world.app.db.chat(store.atomic, score, world.tw, war['id'], first,
                                       'kill', death_event, now)
    return True
