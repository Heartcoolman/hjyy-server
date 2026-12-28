"""TW 63.1.1.79 本机战队、观战、门派、社交。server-only draft.

See M3_WAVE_B2_SPEC. Client constants by domain in common/consts/{battle_team,
battle_watching_consts,huashan_chuangong_consts,meditate_consts,school_play_consts,
school_pvp_consts,pvp_level_const,chat_consts,mentor_consts,jieyi_consts,
message_board_consts}. All item operations target the live transaction draft.
SERVER_DRAFT_POLICY: no remote match, inferred wins, client-provided progress,
or debit when the relevant local authority is missing.
"""
from datetime import datetime, timedelta
from math import ceil, dist, hypot
from random import Random, SystemRandom
import sqlite3
import time

from hjyy.config import ROOT
from hjyy.storage import guild as storage
from hjyy.sync.b2_pvp_social import LOCAL
from hjyy.sync.live import FieldError
from hjyy.sync.schema import View
from . import (chat_social, cycled_tasks, day_play, item_routing,
               p11_battlefield as battle, p11_fair_lunjian as fair)
from .p11_fair_lunjian import Reject, require, text
from .tables import TableError

SCHEMA = (ROOT / 'migrations/023_b2_pvp_social.sql').read_text()
RNG = SystemRandom()
TEAMS = dict(battle_team_apply=7, battle_team_deal_apply=8, battle_team_fetch_apply=18,
             battle_team_change_name=22, get_battle_team_rank_by_type=27, search_battle_team=28,
             battle_team_get_all=29, get_battle_team_apply_count=30)
WATCH = dict(battle_watching_enter=1, battle_watching_leave=2)
HUA = {'rpc_huashan_chuangong_' + op: 'e_' + op for op in
       ('get_target_pos', 'start_dazuo', 'stop_dazuo', 'sync_dazuo')}
MEDITATE = dict(meditate_request_sit=2, meditate_request_stop=3,
                meditate_team_request=4, meditate_team_vote=5)
PVP = dict(pvp_level_refresh_reward_box=1, pvp_level_get_reward_box=2,
           pvp_level_refresh_task=3, pvp_level_get_task_reward=4, pvp_level_get_battle_reward=5,
           pvp_level_select_vip_battle_reward=9, pvp_level_get_all_battle_normal_reward=11,
           pvp_level_get_all_task_reward=14)
SCHOOL = dict(school_play_donate=0, school_play_get_building_data=1,
              school_play_get_player_rank=2, school_play_get_school_rank=3,
              school_play_refresh_donate=4, school_play_finish_small_game=5)
SCHOOL_PVP = dict(school_pvp_remove_match=1, school_pvp_match=2, school_pvp_get_battle_data=5)
COMMENTS = dict(jieyi_add_team_comment=11, jieyi_add_tree_comment=15,
                jieyi_get_tree_comment=16, jieyi_get_team_comment=17)
BOARD = dict(message_board_add_message=0, message_board_dianzan=1)
MENTOR = dict(master_change_nick=23, mentor_attention_someone=33)


def integer(value, lower=0):
    return type(value) is int and lower <= value < 2**63


def _field(data, key, default=None):
    if type(data) is dict:
        return data.get(key, data.get(key.encode(), default))
    return default


def _owner(player, key):
    return player.actor.properties.snapshot_root(key, View.OWNER)


def _local(player):
    return player.actor.properties.snapshot_root(LOCAL, View.STORE)


async def _commit(world, player, fn, extra=None):
    result = {}

    def mutate(state):
        result.update(fn(state) or {})
        return b'b2-pvp-social'

    await battle._write(world, player, mutate, extra=extra)
    return result


# fair_lunjian_{add_friend:63,134,219,249,282,search_page:295,322}.
# P11 owns the authoritative roster. The FK and insertion trigger remove stale
# applications even if a player joins through the older invitation handler.
def apply_team(db, pid, tid, now, capacity):
    require(not fair.team(db, pid), 108626)
    row = db.execute('SELECT leader FROM p11_teams WHERE tid=?', (tid,)).fetchone()
    require(row, 108624)
    require(db.execute('SELECT count(*) FROM p11_arena_members WHERE tid=?',
                       (tid,)).fetchone()[0] < capacity, 108627)
    require(db.execute('INSERT OR IGNORE INTO b2_applications VALUES(?,?,?)',
                       (tid, pid, now)).rowcount, 108644)


def _leader(db, pid):
    row = fair.team(db, pid)
    require(row, 108624)
    require(pid == row[2], 108629)
    return row[0]


def decide_team(db, pid, who, accept, profile, capacity):
    tid = _leader(db, pid)
    require(db.execute('DELETE FROM b2_applications WHERE tid=? AND pid=?',
                       (tid, who)).rowcount, 108628)
    if accept:
        fair.join(db, who, pid, tid, profile, capacity)
    return tid


def rename_team(db, pid, name):
    tid = _leader(db, pid)
    require(not db.execute('SELECT 1 FROM p11_teams WHERE name=?', (name,)).fetchone(), 108647)
    db.execute('UPDATE p11_teams SET name=? WHERE tid=?', (name, tid))


def _applications(db, pid, span, wire):
    tid = _leader(db, pid)
    count = db.execute('SELECT count(*) FROM b2_applications WHERE tid=?', (tid,)).fetchone()[0]
    if not span:
        return dict(count=count)
    start, end = span  # client pages in blocks of 100, end exclusive
    require(integer(start) and integer(end) and start < end <= start + 100)
    rows = db.execute('''SELECT r.pid,a.nickname,a.school,a.level,a.body_type,a.server_id
        FROM b2_applications r JOIN avatars a ON r.pid=a.id
        WHERE r.tid=? AND a.remove_ts=0 ORDER BY r.stamp,r.rowid LIMIT ? OFFSET ?''',
                      (tid, end - start, start))
    return {'__team_apply': dict(size=count, list=[
        dict(pid=wire(raw), nickname=name, school=school, level=level, body_type=body,
             hostnum=host) for raw, name, school, level, body, host in rows])}


def _team_list(db, page, search, wire, capacity):
    require(integer(page, 1) and page <= (2**63 - 1) // 15)
    rows = db.execute('''SELECT t.rowid,t.tid,t.name,t.leader,count(*) FROM p11_teams t
        JOIN p11_arena_members m ON m.tid=t.tid
        WHERE ?='' OR t.name=? OR CAST(t.rowid AS TEXT)=?
        GROUP BY t.tid ORDER BY t.rowid LIMIT 15 OFFSET ?''',
                      (search, search, search, (page - 1) * 15))
    result = {} if search else {'page': page}
    for seq, tid, name, leader, size in rows:
        result[wire(tid)] = dict(tid=wire(tid), members=dict(leader=wire(leader), size=size,
                                                           capacity=capacity),
                                 base=dict(seq_num=seq, battle_team_name=name))
    return result


async def _team(world, player, name, args, now):
    # Same hub lock order as p11_battlefield.handle. Only lock one avatar at
    # a time and re-read the committed roster before projecting to each owner.
    pid, app = player.session.char.id, world.app
    db, wire = app.db, app.codec.wire
    cfg = world.tw.get('battle_team_config', 1)
    capacity = cfg['team_3v3_num']
    op = TEAMS[name]
    updated = []
    accepted = None
    async with player.lock:
        require(battle._live(world, player) and not player.pending, fair.NOT_WORLD)
        fair._valid_peer(world, player)
        require(not battle.busy(world, player), 108641)
        if op == 7:
            tid = fair._ident(world, args[0])
            await db.chat(storage.atomic, apply_team, pid, tid, now, capacity)
            return dict(tid=wire(tid), battle_team_type=fair.TEAM)
        if op in (18, 30):
            return await db.chat(_applications, pid, args, wire)
        if op in (28, 29):
            search = text(args[0]).strip() if op == 28 else ''
            require(op != 28 or search, 108624)
            return await db.chat(_team_list, args[0] if op == 29 else 1, search, wire, capacity)
        if op == 27:
            key = fair.mode(args[0])
            root = _owner(player, 'battle_team')['battle_team_' + key]
            require(root.get('team_id'), 108624)
            return dict(battle_team_type=key, **root['base'])
        if op == 8:
            who, action = fair._ident(world, args[0]), text(args[1])
            require(action in ('0', '1') and who != pid, 108632)
            profile = None
            if action == '0':
                peer = world.teams.active(wire(who))
                require(peer is not None, 108631)
                profile = fair._valid_peer(world, peer)
                require(not battle.busy(world, peer), 108641)
                accepted = who
            tid = await db.chat(storage.atomic, decide_team, pid, who, action == '0',
                                profile, capacity)
            result = dict(id=wire(who), team_id=wire(tid), battle_team_type=fair.TEAM)
        else:
            require(fair.mode(args[0]) == fair.TEAM, 108630)
            label = text(args[1]).strip()
            require(0 < len(label) <= fair.NAME_LIMIT and label.isprintable(), 108636)
            require(cfg['change_name_money_type'] == 3, 108638)
            price = cfg['change_name_money_num']

            def debit(state):
                require(state['base'].get('gold', 0) >= price, 108640)
                state['base']['gold'] -= price

            def save(conn, entity, saved):
                require(entity == pid)
                rename_team(conn, pid, label)

            await _commit(world, player, debit, save)
            result = dict(battle_team_type=fair.TEAM, battle_team_name=label)
        if accepted or op == 22:
            updated = [m[0] for m in (await db.chat(fair.roster, pid))[3]]
    for raw in updated:
        peer = world.teams.active(wire(raw))
        if peer:
            async with peer.lock:
                if world.teams.active(wire(raw)) is peer:
                    await fair.update_team_locked(world, peer, now=now)
                    frames = [('battle_team_event', 9, 1, result)] if raw == accepted else []
                    await battle._push(world, peer, *frames)
    return result


# watch_service:113,125,161,187; battle_watching_consts. Only P11 local
# rooms with a published arena profile are inspectable. Never forward the
# supplied position, rosters, mailbox, or arbitrary match payload.
def watch_projection(world, player, room):
    require(room and room.phase in (battle.PREPARE, battle.FIGHT)
            and room.key in fair.MODES and any(
                r['battle_space_no'] == room.scene for r in world.tw.rows['arena_battle'].values()),
            108312)
    watch = battle.spectator(world, player)
    require(player.session.char.id not in room.members and (
        watch and watch.room is room or not battle.busy(world, player)), 108004)
    public = {}
    for member in room.members.values():
        require(battle._present(world, room, member) and not battle._hidden(member), 108312)
        source = member.player.actor.properties.snapshot_root('base', View.OBSERVER)
        public[member.wire] = {key: source[key] for key in (
            'nickname', 'level', 'school', 'body_type') if key in source}
    require(public, 108312)
    return public


def _watch_reset(state):
    state['battle_watching'] = {}
    state['base']['in_battle_watching'] = 0


async def _end_watch(world, player):
    watch = battle.spectator(world, player)
    if not watch:
        return
    if (watch.epoch is not None and player.view.epoch == watch.epoch
            and player.space_id == watch.room.raw and not player.pending):
        scene, xyz, yaw = world.visits.return_point(player, watch.origin)
        await world.visits.story_transfer(player, scene, xyz, yaw, 'p11-watch-return')
    battle.state(world).watchers.pop(player.session.char.id, None)


async def _watch(world, player, name, args):
    wire = world.app.codec.wire
    if name.endswith(('leave', 'leave_guanzhan_space', 'leave_not_back')):
        if _owner(player, 'battle_watching'):
            await _commit(world, player, _watch_reset)
            await _end_watch(world, player)
        return {'self': True}
    from .visits import occupied
    hub = battle.state(world)
    require(not occupied(world, player) and not player.combat.dead and not player.combat.in_battle
            and not world.visits.is_dungeon(player.actor.body.spaceno), 108004)
    if name == 'battle_watching_enter':
        scene, space_id, _, tid, identities, first, second, hosts = args
        require(integer(scene) and type(space_id) is bytes, 108312)
        room = hub.rooms.get(fair._ident(world, space_id))
        require(room and room.scene == scene, 108312)
        public = watch_projection(world, player, room)
        require(type(first) in (tuple, list) and type(second) in (tuple, list), 108312)
        peers = [*first, *second]
        require(all(type(k) is bytes for k in peers) and set(peers) == set(public)
                and len(peers) == len(public), 108312)
        require(type(hosts) in (tuple, list, dict) and all(
            type(h) is int and h == world.app.config.server_id
            for h in (hosts.values() if type(hosts) is dict else hosts)), 108312)
        require(not tid or (type(tid) is bytes and any(
            m.tid and wire(m.tid) == tid for m in room.members.values())), 108312)
        require(not identities or (type(identities) in (list, tuple, dict) and all(
            k == space_id for k in (identities.values() if type(identities) is dict
                                    else identities))), 108312)
    else:
        space_id = args[1] if name.endswith('one_battle') else _field(args[0], 'battle_id')
        require(type(space_id) is bytes and not _field(args[0], 'mailbox'), 108312)
        room = hub.rooms.get(fair._ident(world, space_id))
        public = watch_projection(world, player, room)
        tid = b''

    def save(state):
        state['battle_watching'] = dict(arena_watch_space_id=space_id, watch_tid=tid or b'',
            watch_battle_ids=dict.fromkeys(public, space_id),
            watch_hostnums=dict.fromkeys(public, world.app.config.server_id))
        state['base']['in_battle_watching'] = 1
        return dict(players=public)

    require(room.scene not in player.session.missing_maps, 108312)
    body = player.actor.body
    origin = (body.spaceno, tuple(body.position), float(body.yaw))
    result = await _commit(world, player, save)
    require(battle._live(world, player), 108312)
    hub.watchers[player.session.char.id] = battle.Spectator(player, room, origin, player.view.epoch)
    return result


def muted(player, stamp):
    chat = _owner(player, 'chat')
    return chat.get('is_chat_forbiden') == 1 and (
        chat.get('forbid_end_time') == -1 or chat.get('forbid_end_time', 0) > stamp)


# chat_forbid_manager:22,56,113–142, chat_consts._chat_bail_money_count:617,
# text_msg[118193,118207..118211,210313,210318]; charge tier defaults to zero.
# SERVER_DRAFT_POLICY: use paid yuanbao only. A fresh violation inside the
# probation window forfeits the deposit. Refund directly to the same wallet.
def settle_bail(state, now):
    chat = state.get('chat', {})
    due = chat.get('chat_bail_repay_time', 0)
    if due:
        repeat = chat.get('last_forbid_begin_time', 0) > state[LOCAL].get('bail_begin', 0)
        if repeat or now >= due:
            if not repeat or chat['last_forbid_begin_time'] >= due:
                state['base']['diamond'] += chat['chat_bail_silver']
            chat.update(chat_bail_silver=0, chat_bail_repay_time=0)
    if chat.get('is_chat_forbiden') and 0 < chat.get('forbid_end_time', 0) <= now:
        chat['is_chat_forbiden'] = 0


def bail(state, tw, now):
    settle_bail(state, now)
    chat = state['chat']
    require(not chat.get('chat_bail_repay_time'), 118209)
    require(chat.get('is_chat_forbiden') == 1, 118207)
    start, end = chat.get('last_forbid_begin_time', 0), chat.get('forbid_end_time', 0)
    require(end != -1, 118208)
    require(0 < start <= now < end, 118207)
    vip = state.get('charge_data', {}).get('charge_level', 0)
    ratio = tw.get('chat_forbid_dec_info', vip)['permit_bail_money_time_radio']
    require(now >= start + (end - start) * ratio, 118210)
    cfg = tw.get('chat_forbid_basic', 1)
    last = chat.get('chat_forbid_bail_ts', 0)
    require(not last or now >= last + cfg['CD_shutup'] * 86400, 210313)
    tiers = sorted(tw.rows['chat_forbid_money'].values(), key=lambda r: r['talk_forbid_mail'])
    pos = max(1, min(len(tiers), ceil(chat.get('forbid_count', 0))))
    price = tiers[pos - 1]['bail_money']
    require(state['base'].get('diamond', 0) >= price, 118211)
    state['base']['diamond'] -= price
    state[LOCAL]['bail_begin'] = start
    chat.update(is_chat_forbiden=0, forbid_end_time=now, chat_bail_silver=price,
                chat_bail_repay_time=now + cfg['bail_period'] * 86400, chat_forbid_bail_ts=now)


def clear_contact(db, pid, who, op):
    if op == 'friend_remove_enemy':
        require(db.execute('DELETE FROM p12_friend_enemies WHERE pid=? AND peer=?',
                           (pid, who)).rowcount, 8)
        return
    if op == 'chat_del_lastest_chat_person':
        db.execute('UPDATE chat_contacts SET recent=0 WHERE owner=? AND peer=?', (pid, who))
        return
    if who.startswith(b'group_chat_'):
        require(db.execute('''UPDATE p11_chat_members SET
            since_seq=(SELECT seq FROM p11_groups WHERE gid=?),
            read_seq=(SELECT seq FROM p11_groups WHERE gid=?)
            WHERE gid=? AND member=?''', (who, who, who, pid)).rowcount, 116398)
        return
    require(who != pid and db.execute('SELECT 1 FROM avatars WHERE id=? AND remove_ts=0',
                                      (who,)).fetchone(), 3)
    db.execute('''INSERT INTO b2_chat_clear(owner,peer,through)
        SELECT ?,?,coalesce(max(seq),0) FROM chat_messages WHERE
        (sender=? AND target=?) OR (sender=? AND target=?)
        ON CONFLICT(owner,peer) DO UPDATE SET through=max(through,excluded.through)''',
               (pid, who, pid, who, who, pid))
    db.execute('UPDATE chat_messages SET unread=0 WHERE target=? AND sender=?', (pid, who))


# 63.1.1.79 huashan_chuangong_service:77,103–145 and huashan_chuangong_consts.
# SERVER_DRAFT_POLICY: local practice seats only. There is no archived live
# organizer/schedule for activity_info.chuangong_is_open. No 89161 score minting.
def _clear_seat(local):
    for k in ('start', 'pulse', 'seat', 'expiry'):
        local.pop(k, None)


def seating(state, tw, name, now, scene, space, position, occupied):
    local = state[LOCAL]
    if name.endswith('stop_dazuo'):
        _clear_seat(local)
        return {}
    row = tw.get('huashan_chuangong_config', 1)
    require(scene == row['space_no'] and dist(position, row['npc_pos']) <= row['R'], fair.FAR)
    if name.endswith('get_target_pos'):
        require(not local.get('start'), fair.BUSY)
        seat = next((i for i in range(len(row['pos'])) if i not in occupied), None)
        require(seat is not None, fair.FULL)
        local.update(seat=seat, expiry=now + 30)
        return dict(space_id=space, pos=list(row['pos'][seat]))
    require('seat' in local and local['seat'] not in occupied and now < local['expiry'], fair.CLOSED)
    # SERVER_DRAFT_POLICY: navigation must finish at this slot, not a neighbour.
    seat = row['pos'][local['seat']]
    spacing = min(dist(seat, q) for q in row['pos'] if q != seat)
    require(dist(position, seat) < spacing / 2, fair.FAR)
    if name.endswith('start_dazuo'):
        require(not local.get('start'), fair.BUSY)
        local['start'] = now
    else:
        require(local.get('start'), fair.CLOSED)
    local.update(pulse=now, expiry=now + 30)
    return {}


def today_resorts(tw, now):
    # MeditateProp.get_today_resorts:29 uses random2.sample. Python 2 samples
    # this 73-row population by rejecting repeated int(random()*n) indices.
    day = day_play.game_day(tw, now)
    rng = Random(day.year * 1000 + day.month * 100 + day.day)
    choices = sorted(tw.rows['meditate_resorts'])
    count = tw.get('meditate_config', 1)['scenery_num']
    picks = {}
    while len(picks) < min(len(choices), count):
        picks[choices[int(rng.random() * len(choices))]] = 0
    return picks


def near_spot(tw, spot, scene, pos):
    row = tw.rows['meditate_resorts'].get(spot)
    return bool(row and scene == row['map_id'] and dist(row['center_pos'], pos) <= row['radius'])


def sit(state, tw, spot, scene, pos, now):
    m = state['meditate']
    require(integer(spot, 1) and spot in m['cur_resorts'], 1)
    require(near_spot(tw, spot, scene, pos), 3)
    require(not state[LOCAL].get('spot') and not state[LOCAL].get('start'), 4)
    require(m['resorts_duration'].get(spot, 0) < tw.get('meditate_config', 1)['dazuo_time'], 2)
    state[LOCAL].update(spot=spot, since=now)


def advance_sit(state, tw, now, stop, *, rng=RNG):
    local, m = state[LOCAL], state['meditate']
    spot = local.get('spot')
    require(spot, 1)
    row = tw.get('meditate_config', 1)
    old = m['resorts_duration'].get(spot, 0)
    elapsed = max(0, now - local['since'])
    new = min(row['dazuo_time'], old + elapsed)
    m['resorts_duration'][spot] = new
    local['since'] = now
    result = {}
    # SERVER_DRAFT_POLICY: draw descriptive events only, never let a client
    # choose a buff, convert event weight to a chance or award level-130 loot.
    if (new // row['exp_interval'] > old // row['exp_interval']
            and m['cur_resorts'][spot] < row['single_event_max']):
        pool = [v for v in tw.rows['meditate_events'].values()
                if v.get('event_weight', 0) > 0 and v.get('event_text')]
        if pool:
            event = rng.choices(pool, weights=[v['event_weight'] for v in pool])[0]
            result.update(msg=event['event_text'].replace('{0}', state['base']['nickname']))
            m['cur_resorts'][spot] += 1
            local['last_event'] = event['id']
    if stop or new >= row['dazuo_time']:
        local.pop('spot')
        local.pop('since')
    return result


# aojian_task:124,1214; aojian_service:139-190,285,542; pvp_level_const.
# SERVER_DRAFT_POLICY: only tasks countable from committed local outcomes
# are assigned. Keep box progress and the historical pass separate. Never
# manufacture a historical season, pass level, VIP entitlement or score.
def _tasks(tw, level, now):
    pool = tw.get('pvp_level_season', 1)
    if not pool['level'] <= level <= 129:
        return {}
    return {n: row for n, row in tw.rows['pvp_task'].items()
            if row['finish_require'] in (15, 24, 25, 26, 33, 34, 35) and level >= row['level']
            and ('date' not in row or day_play.game_day(tw, now).isoweekday() in row['date'])}


def _task(step=0, refresh=0):
    return dict(step=step, finish=0, reward=0, refresh=refresh)


def _draw_box(pvp, tw, rng, excluded=None):
    pool = [(n, weight) for n, weight in tw.get('pvp_level_season', 1)['normal_baoxiang']
            if n in tw.rows['pvp_box'] and weight > 0 and n != excluded]
    require(pool, 1)
    n = rng.choices([k for k, _ in pool], weights=[w for _, w in pool])[0]
    pvp['pvp_box'] = dict(box_id=n, score=0)


def progress(data, tw, key, now, duration=None):
    """Inside the existing result transaction, never from a client result notice."""
    if LOCAL not in data or 'pvp_task' not in tw.rows:
        return
    pvp = data['pvp_level']
    if now < pvp.get('pvp_last_refresh', 0):
        return
    eligible = _tasks(tw, data['base']['level'], now)
    conditions = {'lunjian': {15}, fair.SINGLE: {24}, fair.TEAM: {33}}.get(key, set())
    if key in fair.MODES and duration is not None and duration != 60:
        conditions.add((25 if key == fair.SINGLE else 34) + int(duration > 60))
    for no, task in pvp.get('pvp_tasks', {}).items():
        row = eligible.get(no)
        if row and not task['finish'] and row['finish_require'] in conditions:
            task['step'] = min(row['jindu'], task['step'] + 1)
            task['finish'] = int(task['step'] == row['jindu'])


def _stacks(state, tw, reward, rng):
    pack = day_play.roll(tw, reward, state['base']['level'], rng)
    require(pack, 166078)
    for no, amount in pack.items():
        template, bind = day_play.split_bound(no, tw)
        item_routing.grant_stacks(state, tw, [(template, amount)], bind=bind)


def _pass_reward(state, tw, op, args, rng):
    p = state['pvp_level']
    season = p.get('battle_pass_season')
    require(season in (2, 4, 6, 8, 10, 12), 166078)
    table = tw.rows[f'pvp_season_reward{season}']
    taken = p.setdefault('battle_pass_reward', {})
    level = p.get('battle_pass_level', 0)
    paid = p.get('battle_pass_vip')
    if op == 9:
        stage, number, special = args
        require(integer(stage, 1) and stage <= level and stage in table and integer(number)
                and type(special) in (bool, int) and special in (0, 1), 127275)
        require(paid, 127276)
        selected = p.setdefault('battle_pass_selected_reward', {})
        require(stage * 10 + 1 not in taken and stage not in selected, 127277)
        choices = table[stage].get('vip_reward_new', ())
        choice = next((reward for reward in choices if any(v[0] == number
                      for v in tw.get('rewards', reward).get('fixed_stuff', ()))), None)
        require(choice and not special, 166078)
        selected[stage] = choice
        return dict(level=stage, stuff_no=number)
    if op == 11:
        stages = args[0] if args else [i for i in table if i <= level and i * 10 not in taken]
        mode = 0
    else:
        stage, mode = args
        stages = [stage]
    require(type(mode) is int and mode in (0, 1), 166078)
    require(not mode or paid, 127276)
    require(type(stages) in (list, tuple) and 0 < len(stages) <= len(table), 127277)
    for n in stages:
        require(integer(n, 1) and n in table and n <= level
                and p.get('battle_pass_score', 0) >= table[n]['lower'], 127275)
        token = n * 10 + mode
        require(token not in taken, 127277)
        row = table[n]
        reward = row['reward'] if not mode else p.get(
            'battle_pass_selected_reward', {}).get(n, row.get('vip_reward'))
        require(reward, 166078)
        _stacks(state, tw, reward, rng)
        taken[token] = 1
    return dict(level=stages[-1], mode=mode)


def pvp_request(state, tw, op, args, now, *, rng=RNG):
    cfg = tw.get('pvp_level_season', 1)
    require(cfg['level'] <= state['base']['level'] <= 129, 127275)
    if op in (5, 9, 11):
        return _pass_reward(state, tw, op, args, rng)
    mode = args[-1]
    require(type(mode) is int and mode in (1, 3), 166078)
    pvp, local = state['pvp_level'], state[LOCAL]
    claims = local.setdefault('claims', {})
    if mode == 3:  # PVE progress and box entitlement already belong to B1
        require(op == 2, 166078)
        rank, score = pvp.get('pve_level', 1), pvp.get('pve_score', 0)
        taken = pvp.setdefault('pve_box', {})
        eligible = [n for n, row in tw.rows['pve_box'].items()
                    if n not in taken and row['rank'] == rank and row['score'] <= score]
        require(len(eligible) == 1, 6)
        key, = eligible
        _stacks(state, tw, tw.get('pve_box', key)['reward'], rng)
        taken[key] = 1
        return dict(mode=mode, box_id=key)
    tasks = pvp.setdefault('pvp_tasks', {})
    box = pvp.get('pvp_box', {})
    if op in (1, 2):
        key = box.get('box_id')
        require(key in tw.rows['pvp_box'], 1)
        if op == 1:
            require('refresh_box' not in claims and not box['score'] and 'box' not in claims, 1)
            _draw_box(pvp, tw, rng, key)
            claims['refresh_box'] = 1
            return dict(mode=mode, box_id=pvp['pvp_box']['box_id'])
        row = tw.get('pvp_box', key)
        require('box' not in claims, 6)
        require(box['score'] >= row['score'], 4)
        _stacks(state, tw, row['reward'], rng)
        claims['box'] = key
        return dict(mode=mode, box_id=key)
    if op == 3:
        n = args[0]
        require(integer(n, 1) and n in tasks, 3)
        require(not tasks[n]['refresh'] and not tasks[n]['finish']
                and local.get('task_refresh', 0) < cfg['refresh_task_no'], 5)
        eligible = _tasks(tw, state['base']['level'], now)
        choices = [(k, w) for k, w in tw.get('pvp_task', n)['refresh_task']
                   if k not in tasks and k in eligible and w]
        require(choices, 5)
        other = rng.choices([k for k, w in choices], weights=[w for k, w in choices])[0]
        del tasks[n]
        tasks[other] = _task(refresh=1)
        local['task_refresh'] = local.get('task_refresh', 0) + 1
        return dict(mode=mode, task_id=other)
    chosen = [args[0]] if op == 4 else [n for n, task in tasks.items() if task['finish'] == 1]
    require(chosen and box, 4)
    for n in chosen:
        require(integer(n, 1) and n in tasks, 3)
        row = tw.get('pvp_task', n)
        task = tasks[n]
        require(task['finish'] != 2, 7)
        require(task['finish'] == 1 and task['step'] >= row['jindu'], 4)
        task.update(finish=2, reward=row['task_reward'])
        box['score'] += row['score']
        pvp['pvp_score'] = pvp.get('pvp_score', 0) + row['score']
    return dict(mode=mode, task_id=chosen[-1])


# school_play.SchoolPlayProp:142-252, master_donate_js:222,277,338,379.
# SERVER_DRAFT_POLICY: local school construction starts at the first exported
# level, not an invented remote ranking. Aggregate only committed donations.
def _school_draw(state, tw, building, level, rng):
    data, base = state['school_play'], state['base']
    row = tw.get('school_donate', f'{level}_{building}')
    band = next((i for i, (lo, hi) in enumerate(row['level_division'])
                 if lo <= base['level'] <= hi), None)
    require(band is not None, 6)
    picks = []
    for i in range(1, 7):  # school_play_consts.refresh_stuff_num
        weights = row[f'itemlist_{i}_stuff_weight'][band]
        picks.append([band, rng.choices(range(len(weights)), weights=weights)[0]])
    data.setdefault('donate_need_map', {})[building] = picks
    data.setdefault('donate_hand_map', {})[building] = [False] * len(picks)
    data.setdefault('donate_level', {})[building] = level


def school_buildings(db, tw, school):
    totals = dict(db.execute('''SELECT building,sum(exp) FROM b2_school_points
        WHERE school=? GROUP BY building''', (school,)))
    result = {}
    for row in tw.rows['school_building'].values():
        if row['school'] != school:
            continue
        kind = row['type']
        exp, lv = totals.get(kind, 0), 0
        while row.get(f'exp_{lv+1}', 0) and exp >= row[f'exp_{lv+1}']:
            lv += 1
            exp -= row[f'exp_{lv}']
        result[str(kind)] = dict(level=lv, exp=exp)
    return result


def _school_rank(db, week, schools, wire):
    if schools is None:
        rows = db.execute('''SELECT school,sum(score) FROM b2_school_points
            WHERE week=? GROUP BY school ORDER BY sum(score) DESC,school''', (week,))
        return {i: dict(rank=i, school=k, score=s) for i, (k, s) in enumerate(rows, 1)}
    return {str(s): {wire(pid): dict(rank=i, score=score) for i, (pid, score) in enumerate(
        db.execute('''SELECT pid,sum(score) FROM b2_school_points WHERE week=? AND school=?
            GROUP BY pid ORDER BY sum(score) DESC,pid''', (week, s)), 1)} for s in schools}


def donation(state, tw, building, index, now, *, rng=RNG):
    data, base = state['school_play'], state['base']
    require(integer(building, 1) and building in data.get('donate_level', {})
            and integer(index) and index < 6, 6)
    require(not data['donate_hand_map'][building][index], 2)
    lv = data['donate_level'][building]
    row = tw.get('school_donate', f'{lv}_{building}')
    band, pos = data['donate_need_map'][building][index]
    low, high = row['level_division'][band]
    require(low <= base['level'] <= min(129, high), 6)
    no = row[f'itemlist_{index + 1}_stuff_no'][band][pos]
    amount = row[f'itemlist_{index + 1}_stuff_num'][band][pos]
    award = tw.get('rewards', row[f'award_{index + 1}'][band])
    require(award['gongxun_type'] == building and award['gongxun_source'] == 2, 6)
    cycled_tasks.refresh_school_play(state, tw, now)
    limits = tw.get('school_play_data', base['level'])
    scores, exp = award['school_gongxun'], award['school_building_exp']
    require(sum(data['day_feats'].values()) + scores <= limits['gongxun_daily_bound']
            and sum(data['day_build_exp'].values()) + exp <= limits['building_daily_bound'], 9)
    require(item_routing.consume_material(state, tw, no, amount), 1)
    # As in cycled_tasks._school_reward, only confirmed physical stacks,
    # reputation and construction are settled. No inferred currency curves.
    for number, lo, hi in award.get('fixed_stuff', ()):
        template, bind = day_play.split_bound(number, tw)
        item_routing.grant_stacks(state, tw, [(template, rng.randint(lo, hi))], bind=bind)
    for key, value in (('feats', scores), ('build_exp', exp)):
        for prefix in ('', 'day_', 'week_'):
            base_map = data[prefix + key]
            base_map[building] = base_map.get(building, 0) + value
        by_reason = data['day_' + key + '_by_reason']
        by_reason[2] = by_reason.get(2, 0) + value
    data['gongxun'] += scores
    data['donate_hand_map'][building][index] = True
    return dict(score=scores, exp=exp)


def _week(tw, now):
    today = day_play.game_day(tw, now)
    return today.toordinal() - today.weekday()


async def _school(world, player, event, args, now):
    tw, db = world.tw, world.app.db
    base = _owner(player, 'base')
    school = base['school']
    week = _week(tw, now)
    if event in (2, 3):
        scope = None if event == 3 else args[0]
        require(event == 3 or type(scope) in (list, tuple)
                and len(scope) <= len(tw.rows['school_show'])
                and all(integer(s, 1) and s in tw.rows['school_show'] for s in scope), 6)
        return await db.chat(_school_rank, week, scope, world.app.codec.wire)
    buildings = await db.chat(school_buildings, tw, school)
    if event == 1:
        def prepare(data):
            for b, row in buildings.items():
                if int(b) not in data['school_play'].get('donate_level', {}):
                    _school_draw(data, tw, int(b), row['level'], RNG)
            return buildings
        if _owner(player, 'school_play').get('donate_level'):
            return buildings
        return await _commit(world, player, prepare)
    require(event != 5, 5)  # code_time requires an existing server mini-game
    building = args[0]
    require(integer(building, 1) and str(building) in buildings, 6)
    if event == 4:
        def renew(data):
            no, amount = tw.get('school_play_stuff', school)['contribution_item']
            require(item_routing.consume_material(data, tw, no, amount), 1)
            _school_draw(data, tw, building, buildings[str(building)]['level'], RNG)
        return await _commit(world, player, renew)
    result = {}

    def apply(data):
        result.update(donation(data, tw, building, args[1], now))
        return result

    def commit(conn, entity, saved):
        conn.execute('''INSERT INTO b2_school_points VALUES(?,?,?,?,?,?)
            ON CONFLICT(week,school,building,pid) DO UPDATE SET
            score=score+excluded.score, exp=exp+excluded.exp''',
            (week, school, building, entity, result['score'], result['exp']))

    return await _commit(world, player, apply, commit)


# chat_group_service:121,222,265,535. Namespaced gids keep pre-B2 groups
# unchanged. SERVER_DRAFT_POLICY: unrelated, random identities per group.
# Never recycle ordinary group snapshots, nickname, appearance, pid or extra.
_ANON = b'group_chat_anon_'


def _anonymous(db, pid, host, wire, cfg, now, name, args, channel_gap):
    from hjyy.protocol.entity_id import new_id
    from . import chat, chat_contract, p11_contacts
    db.execute('DELETE FROM b2_anonymous_groups WHERE created<=?', (now - 86400,))
    new = name == 'group_chat_create_group'
    gid = (_ANON + new_id().hex().encode() if new else
           _field(args[0], 'group_id') if name == 'chat_send_message' else args[0])
    require(type(gid) is bytes and gid.startswith(_ANON), 116410)
    if new:
        label = text(args[0]).strip()
        require(0 < len(label) <= 6 and label.isprintable(), 116403)
        require(db.execute('SELECT count(*) FROM b2_anonymous_groups WHERE owner=?',
                           (pid,)).fetchone()[0] < cfg['pinye_create_limit'], 1060181)
        require(db.execute('INSERT OR IGNORE INTO b2_anonymous_groups VALUES(?,?,?,?,?)',
                           (gid, pid, label, now, host)).rowcount, 116403)
    record = db.execute('SELECT owner,name,created FROM b2_anonymous_groups WHERE gid=? AND host=?',
                        (gid, host)).fetchone()
    require(record, 116410)
    owner, label, created = record
    if new or name == 'chat_group_enter_anonymouse':
        role, extra = args[2:4] if new else args[1:]
        require(type(role) is int and role in (0, 1) and type(extra) is dict, 1060182)
        require(not db.execute('SELECT 1 FROM b2_anonymous_members WHERE gid=? AND pid=?',
                               (gid, pid)).fetchone(), 1060216)
        require(db.execute('SELECT count(*) FROM b2_anonymous_members WHERE pid=?',
                           (pid,)).fetchone()[0] < cfg['pinye_enter_limit'], 1060216)
        require(db.execute('SELECT count(*) FROM b2_anonymous_members WHERE gid=?',
                           (gid,)).fetchone()[0] < cfg['group_chat_member_limit'], 1060216)
        db.execute('''INSERT INTO b2_anonymous_members(gid,pid,alias,role,stamp,cleared)
            SELECT ?,?,?,?,?,coalesce(max(seq),0) FROM b2_anonymous_messages WHERE gid=?''',
                   (gid, pid, new_id(), role, now, gid))
    members = {p: (a, r, s, c) for p, a, r, s, c in db.execute(
        'SELECT pid,alias,role,stamp,cleared FROM b2_anonymous_members WHERE gid=?', (gid,))}
    require(pid in members, 116398)
    alias, role, stamp, cleared = members[pid]
    data = dict(group_id=gid)
    event = 14 if name == 'chat_group_enter_anonymouse' else p11_contacts.GROUP_EVENTS.get(name)
    recipients = [pid]

    def message(sender, body, timestamp, seq):
        return dict(c='group', channel='group', msg=body, group_id=gid, seq=seq, time=timestamp,
                    msg_type=chat.NORMAL_MESSAGE, user_id=wire(sender), entity_id=wire(sender),
                    sent_by_player=1, system=0, hostnum=host)

    if event in (13, 14, 36):
        data['result'] = dict(owner_id=wire(members[owner][0]), name=label, tag=1,
            hostnum=host, create_ts=created, members={wire(a): dict(role=r, enter_ts=s, extra={})
                for a, r, s, _ in members.values()})
    elif event in (15, 29):
        require(event != 29 or pid == owner, 1060183)
        if pid == owner:
            db.execute('DELETE FROM b2_anonymous_groups WHERE gid=?', (gid,))
            recipients, event = list(members), 29
        else:
            db.execute('DELETE FROM b2_anonymous_members WHERE gid=? AND pid=?', (gid, pid))
    elif name == 'chat_del_history':
        db.execute('''UPDATE b2_anonymous_members SET cleared=(
            SELECT coalesce(max(seq),0) FROM b2_anonymous_messages WHERE gid=?)
            WHERE gid=? AND pid=?''', (gid, gid, pid))
        return [], None
    elif name == 'chat_send_message':
        body = text(_field(args[0], 'msg')).strip()
        require(body and body.isprintable() and _field(
            args[0], 'msg_type', chat.NORMAL_MESSAGE) == chat.NORMAL_MESSAGE, 116403)
        last = db.execute('SELECT max(stamp) FROM b2_anonymous_messages WHERE gid=? AND alias=?',
                          (gid, alias)).fetchone()[0]
        require(last is None or now >= last + channel_gap, 116056)
        seq = db.execute('INSERT INTO b2_anonymous_messages(gid,alias,body,stamp) VALUES(?,?,?,?)',
                         (gid, alias, body, now)).lastrowid
        return list(members), ('chat_rpc_receive_chat_message', message(alias, body, now, seq))
    elif event == 35 or name == 'chat_get_personal_chat_history':
        page = args[1] if len(args) > 1 else 0
        size = chat_contract.PAGE_SIZE
        require(integer(page) and page < 2**63 // size)
        rows = db.execute('''SELECT alias,body,stamp,seq FROM b2_anonymous_messages
            WHERE gid=? AND seq>? ORDER BY seq DESC LIMIT ? OFFSET ?''',
                          (gid, cleared, size, page * size))
        history = [message(*row) for row in rows][::-1]
        if event == 35:
            data.update(chat_history=history)
        else:
            return [pid], ('chat_do_event', dict(event=1, errcode=0,
                            data=dict(to_pid=gid, page=page, c=history)))
    else:
        raise Reject(1060183)
    return recipients, ('group_chat_do_event', dict(event=event, errcode=0, data=data))


async def anonymous(session, name, args):
    """P11 pre-dispatch. Skip every normal group and unrelated chat request."""
    from . import p11_contacts
    if name == 'group_chat_create_group':
        if len(args) < 4 or type(args[1]) is not int or args[1] != 1:
            return False
    elif name != 'chat_group_enter_anonymouse':
        if not args:
            return False
        gid = _field(args[0], 'group_id') if name == 'chat_send_message' else args[0]
        if type(gid) is not bytes or not gid.startswith(_ANON):
            return False
    world = session.app.world
    player = world.players.get(session.entity.guid) if session.entity else None
    if not battle._live(world, player) or player.session is not session or player.pending:
        return True
    now, pid = int(time.time()), session.char.id
    async with world.friends_lock:
        async with player.lock:
            if not battle._live(world, player):
                return True
            try:
                if name in ('chat_send_message', 'group_chat_create_group'):
                    require(not muted(player, now) and pid not in world.chat._muted, 112074)
                if name == 'chat_send_message':
                    require(len(text(_field(args[0], 'msg'))) <= world.chat.limits[0], 116402)
                recipients, packet = await world.app.db.chat(
                    storage.atomic, _anonymous, pid, world.app.config.server_id,
                    world.app.codec.wire, world.tw.get('friends', 1), now, name, args,
                    world.tw.get('chat_channel_params', 22)['channel_interval'])
            except (Reject, sqlite3.Error) as exc:
                code = getattr(exc, 'code', fair.DB_ERROR)
                event = p11_contacts.GROUP_EVENTS.get(name, 14)
                recipients, packet = [pid], ('group_chat_do_event',
                    dict(event=event, errcode=code, data={}))
        for raw in recipients:
            peer = world.teams.active(world.app.codec.wire(raw))
            if peer:
                async with peer.lock:
                    await battle._push(world, peer, packet)
    return True


# common/misc:2324,2351,2436. Recalculation is a projection, not another
# permanent award. player_faction_handler:520 checks a buff, not friendship XP.
def friendship_buff(tw, state_types):
    return any(tw.rows['buff_friend'].get(n, {}).get('all_friendside') for n in state_types)


def jieyi_score(tw, points, days, reward_id):
    rows = list(tw.rows['jieyi_recalculate'].values())
    score = min(points, rows[0]['qingyi_low'])
    for row in rows:
        score += max(0, min(points, row['qingyi_high']) - row['qingyi_low']) * row['rate']
    interval = next((row for row in tw.rows['jieyi_server_days_mode'].values()
                     if row['time'][0] <= days < row['time'][1]), None)
    require(interval and integer(reward_id, 1) and reward_id <= len(interval['reward']))
    mode = tw.get('jieyi_fuben_score_mode', interval['reward'][reward_id - 1])
    multiplier = max((v for k, v in zip(mode['qingyi'], mode['reward']) if points >= k), default=0)
    return score, multiplier


def _comments(db, area, pid, stamp, op, value, wire, cooldown):
    # Only one active message per person and board. Replacement removes likes;
    # no user-supplied identity or nested chat content reaches other clients.
    if op in (11, 15, 0):
        old = db.execute('SELECT stamp FROM b2_comments WHERE area=? AND author=?',
                         (area, pid)).fetchone()
        require(not old or stamp >= old[0] + cooldown, 36 if op == 15 else 27 if op else 116056)
        db.execute('DELETE FROM b2_comments WHERE area=? AND author=?', (area, pid))
        db.execute('INSERT INTO b2_comments VALUES(?,?,?,?)', (area, pid, value, stamp))
        return dict(msg=value, pid=wire(pid))
    if op == 1:
        require(value != pid and db.execute(
            'SELECT 1 FROM b2_comments WHERE area=? AND author=?', (area, value)).fetchone(), 2)
        db.execute('INSERT OR IGNORE INTO b2_likes VALUES(?,?,?)', (area, value, pid))
        return dict(pid=wire(value))
    from .chat_contract import PAGE_SIZE
    require(integer(value) and value < 2**63 // PAGE_SIZE)
    rows = db.execute('''SELECT author,body,stamp FROM b2_comments WHERE area=?
        ORDER BY stamp DESC,author LIMIT ? OFFSET ?''', (area, PAGE_SIZE, value * PAGE_SIZE))
    return dict(page_id=value, comments=[dict(pid=wire(p), msg=msg, time=ts) for p, msg, ts in rows])


async def _comment(world, player, name, args, now):
    pid = player.session.char.id
    require(not muted(player, now), 112074)
    if name in COMMENTS:
        root = _owner(player, 'jieyi_data')
        jid = root.get('jid')
        op = COMMENTS[name]
        require(jid and not root.get('forbidden_jieyi_tree_comment')
                and root.get('forbidden_comment_time', 0) <= now, 45)
        tree = op in (15, 16)
        require(not tree or text(args[0]) == jid, 38)
        area = ('tree:' if tree else 'team:') + jid
        cooldown = world.tw.get('jieyi_config', 1)['message_cd']
        value = args[-1] if op in (16, 17) else text(_field(args[-1], 'msg')).strip()
    else:
        area, op = text(args[0]), BOARD[name]
        # message_board_consts and message_board_service:44. Home and
        # seasonal boards are outside the scope of this local instance.
        prefix = next((k for k in ('meditate_resort_', 'fenzhi_task') if area.startswith(k)), None)
        require(prefix and area[len(prefix):].isdecimal(), 3)
        key = int(area[len(prefix):])
        require(key in world.tw.rows['meditate_resorts' if prefix == 'meditate_resort_' else 'tasks']
                and area == prefix + str(key), 3)
        cooldown = world.tw.get('friends', 1)['record_cd']
        value = text(args[1]).strip() if op == 0 else fair._ident(world, args[1])
    if op in (0, 11, 15):
        require(value and len(value) <= world.chat.limits[0] and value.isprintable(), 1)
    outcome = await world.app.db.chat(storage.atomic, _comments, area, pid, now, op, value,
                                      world.app.codec.wire, cooldown)
    if name in BOARD:
        outcome['message_key'] = area
    return outcome


def _mentor(state, tw, name, args, now):
    # mentor_service:283,306,521; mentor_answer_paper_popup:305; mentor_task_handler:45.
    m, local = state['mentor'], state[LOCAL]
    if name == 'mentor_check_refresh_ts':
        if day_play.game_day(tw, m.get('refresh_ts', 0)) < day_play.game_day(tw, now):
            m.update(refresh_ts=now, today_add_point=0, today_add_taolizhi=0)
        return {}
    if name == 'chuangong_prepare_ready':
        # P8 is the sole owner of the validated mentor pair, timer and reward.
        require(m.get('chuangonging') and m.get('chuangong_other_id'), 107023)
        return {}
    if name == 'master_change_nick':
        who, title = args[0], text(args[1]).strip()
        require(type(who) is bytes and who in m['my_students'], 107021)
        require(title and title.isprintable() and len(title) <= 40, 120017)
        local.setdefault('mentors', {})[who] = title
        return dict(pid=who, title_name=title)
    if name == 'mentor_attention_someone':
        who, enabled = args
        require(type(who) is bytes and type(enabled) in (bool, int) and enabled in (0, 1), 118143)
        if who in m['my_students']:
            group, limit = m['attention_students'], 'master_follow_max'
        else:
            require(who in m['brothers'], 118143)
            group, limit = m['attention_brothers'], 'apprentice_follow_max'
        if enabled:
            require(who not in group, 118144)
            require(len(group) < tw.get('mentor_basic', 1)[limit], 118148)
            group[who] = now
        else:
            group.pop(who, None)
        return dict(pid=who)
    # Incoming paper is an acknowledgement, never trusted as a grading key.
    paper = args[0]
    task = _field(paper, 'id')
    require(integer(task, 1) and task in tw.rows['mentor_liuyi_answer'], fair.INVALID)
    pupil = _field(paper, 'student_pid')
    if name == 'master_confirm_save_answer':
        require(type(pupil) is bytes and pupil in m['my_students'], 107021)
    else:
        require(m.get('my_master'), 107034)
    require(tw.get('mentor_liuyi_answer', task)['task_no'] in m.get('init_tasks', ()), fair.CLOSED)
    local.setdefault('answers', {}).setdefault(f'{name}:{task}', now)


def _school_match(state, tw, op, now):
    m = state['school_pvp']
    cfg = tw.get('school_pvp', 1)
    schools = fair.select_schools(tw, state, now)
    if op == 1:
        m.update(map_time=0, is_in_map=0)
    if op == 2:
        require(state['base']['school'] in schools and state['base']['level'] >= cfg['level'],
                fair.LOW)
        require(m.get('battle_num', 0) < cfg['battle_num'], 108203)
        hour = datetime.fromtimestamp(now, day_play.TZ)
        slots = [h * 60 + minute for h, minute in cfg['battle_time']]
        require(any(start <= hour.hour * 60 + hour.minute < end
                    for start, end in zip(slots[::2], slots[1::2])), fair.CLOSED)
        require(not m.get('is_in_map'), fair.BUSY)
        # school_play_service:227. Do not burn the ticket without a match.
        from copy import deepcopy
        trial = deepcopy(state)
        for number, amount in cfg['cost_stuff']:
            require(item_routing.consume_material(trial, tw, number, amount), 108204)
        m.update(map_time=now, is_in_map=1)
    if m.get('is_in_map') and now >= m['map_time'] + cfg['match_timeout']:
        m.update(map_time=0, is_in_map=0)
    return dict(win=m.get('win_num', 0), lose=m.get('fail_num', 0), select_schools=schools)


def _team_meditate(world, player, name, value):
    # view_spot_service:107,163,211. A vote is tied to the live team, its
    # complete roster and one specific resort, and never installs a party buff.
    pid = player.session.entity.wire_id
    group = world.teams.by_member.get(pid)
    require(group and len(group.profiles) > 1, 4)
    votes = world.__dict__.setdefault('_b2_votes', {})
    people = frozenset(group.profiles)
    if name == 'meditate_team_request':
        require(pid == group.leader, 5)
        require(integer(value, 1) and value in _owner(player, 'meditate')['cur_resorts'], 1)
        vote = group, people, value, {pid}
    else:
        vote = votes.get(group.tid)
        require(vote and vote[0] is group and vote[1] == people and pid not in vote[3], 4)
        require(type(value) in (bool, int) and value in (0, 1), 4)
        if not value:
            votes.pop(group.tid)
            return {}
        vote[3].add(pid)
    for who in people:
        peer = world.teams.active(who)
        require(peer and not peer.pending and peer.space_id == player.space_id and near_spot(
            world.tw, vote[2], peer.actor.body.spaceno, peer.actor.body.position), 6)
    if vote[3] == people:
        votes.pop(group.tid, None)
        # Each member must still send a validated sit request after navigation.
        for who in people:
            if who != pid:
                world.__dict__.setdefault('_b2_sit', {})[who] = group, vote[2]
    else:
        votes[group.tid] = vote
    return dict(resort_idx=vote[2])


# misc_handler:68–102 performs physics rays, not a y-coordinate comparison.
# SERVER_DRAFT_POLICY: without verified hits there is no stuck-player warp.
def underground(tw, scene, pos, ray_hits, current_hit):
    rule = tw.rows['battle_grounds_underground'].get(scene)
    if not rule:
        return False
    safe = tw.get('battle_grounds_underground_typical', scene)
    if any(hypot(pos[0] - point[0], pos[2] - point[2]) <= safe['c_radius']
           for point in safe['pos_list']):
        return False
    return current_hit and sum(bool(hit) for hit in ray_hits) >= rule['judge_line']


def hangup(tw, key, duration, idle):
    # state_check.on_leave_check_state:91. Accumulated seconds are bounded
    # by the P12 sampler. No client report can impose a penalty on another.
    if key not in battle.FIELDS or duration <= 0:
        return False
    row = tw.get('battlefield_hangup', 2 if key == battle.MOBA else 1)
    return idle > row['a_times_start'] and min(idle, duration) >= duration * row['threshold_percent']


def refresh(data, tw, stamp, *, login=False):
    from hjyy.sync.b2_pvp_social import restore
    restore(data)
    now = int(stamp)
    local = data[LOCAL]
    if login:
        _clear_seat(local)
        local.pop('spot', None)
        local.pop('since', None)
        if data['battle_watching'] or data['base'].get('in_battle_watching'):
            _watch_reset(data)
        if data.get('school_pvp', {}).get('is_in_map'):
            data['school_pvp'].update(is_in_map=0, map_time=0)
    settle_bail(data, now)
    day = day_play.game_day(tw, now)
    if day.toordinal() <= local.get('day', 0):
        return
    local.update(day=day.toordinal(), task_refresh=0, report_count=0)
    local.pop('spot', None)
    local.pop('since', None)
    data['meditate'] = dict(record_ts=now, cur_resorts=today_resorts(tw, now), resorts_duration={})
    if 'school_play' in data:
        # Donate_Index=3, avatar/school_play:_check_can_refresh.
        rule = tw.get('school_play_time', 3)
        if day.isoweekday() in rule['open_day']:
            data['school_play'].update(donate_hand_map={}, donate_need_map={}, donate_level={})
    pvp = data['pvp_level']
    available = _tasks(tw, data['base']['level'], now)
    if available or pvp.get('pvp_tasks'):
        pvp.update(pvp_tasks={n: _task() for n in available}, pvp_last_refresh=now)
    if _week(tw, now) > local.get('week', 0):
        local.update(week=_week(tw, now), claims={})
        if available:
            _draw_box(pvp, tw, RNG)


def leave(world, player):
    if battle.spectator(world, player):
        battle.state(world).watchers.pop(player.session.char.id, None)
    pid = player.session.entity.wire_id
    getattr(world, '_b2_sit', {}).pop(pid, None)
    votes = getattr(world, '_b2_votes', {})
    for tid in [k for k, vote in votes.items() if pid in vote[1]]:
        votes.pop(tid, None)


async def tick_locked(world, player, stamp):
    if not player.actor.properties.has_root(LOCAL):
        return
    now = int(stamp)
    tw, body = world.tw, player.actor.body
    local = _local(player)
    due = local.get('expiry', 0)
    m = _owner(player, 'school_pvp')
    close_match = m.get('is_in_map') and now >= m['map_time'] + tw.get('school_pvp', 1)['match_timeout']
    chat = _owner(player, 'chat')
    settle = (0 < chat.get('chat_bail_repay_time', 0) <= now
              or chat.get('is_chat_forbiden') and 0 < chat.get('forbid_end_time', 0) <= now)
    watch = _owner(player, 'battle_watching').get('arena_watch_space_id')
    close = False
    if watch:
        room = battle.state(world).rooms.get(fair._ident(world, watch))
        try:
            watch_projection(world, player, room)
            current = battle.spectator(world, player)
            close = not current or (current.epoch is not None and not battle.watching_here(world, player)
                                    or current.epoch is None and current.source_epoch != player.view.epoch)
        except Reject:
            close = True
    spot = local.get('spot')
    stop = spot and not near_spot(tw, spot, body.spaceno, body.position)
    sitting = spot and (stop or now - local['since'] >= tw.get('meditate_config', 1)['exp_interval'])
    expired = due and (now >= due or body.spaceno != tw.get('huashan_chuangong_config', 1)['space_no'])
    if expired or sitting or close or settle or close_match:
        def advance(state):
            if expired:
                _clear_seat(state[LOCAL])
            if close:
                _watch_reset(state)
            if close_match:
                state['school_pvp'].update(is_in_map=0, map_time=0)
            if settle:
                settle_bail(state, now)
            if sitting:
                return advance_sit(state, tw, now, stop)
        result = await _commit(world, player, advance)
        if close:
            await _end_watch(world, player)
            await player.session.reply('battle_watching_do_event',
                                       dict(event=2, errcode=1, data={'self': False}))
        if result:
            await player.session.reply('meditate_do_event', dict(event=6, errcode=0, data=result))
    pid = player.session.entity.wire_id
    ready = getattr(world, '_b2_sit', {}).pop(pid, None)
    if ready and world.teams.by_member.get(pid) is ready[0]:
        await player.session.reply('meditate_do_event', dict(event=5, errcode=0,
                                   data=dict(resort_idx=ready[1])))


async def _contacts(world, player, name, target, now):
    session, pid = player.session, player.session.char.id
    require(type(target) is bytes)
    if name == 'chat_del_history' and target.startswith(b'group_chat_'):
        who = target
    elif name == 'chat_del_history' and target == b'sp_ride':
        who = None
    else:
        who = fair._ident(world, target)
    if name == 'chat_del_history':
        # chat_service:1734 reads chat.del_chat_record[pid]. SQL holds the
        # exact sequence cutoff to avoid accidentally filtering both owners.
        def apply(data):
            data['chat'].setdefault('del_chat_record', {})[target] = now

        def save(conn, owner, saved):
            if who is not None:
                clear_contact(conn, owner, who, name)

        await _commit(world, player, apply, save)
    else:
        await world.app.db.chat(storage.atomic, clear_contact, pid, who, name)
    await chat_social.refresh(session, include_contacts=True)
    return dict(pid=target)


def _response(name, args, result, error=None):
    ok = error is None
    code = 0 if ok else error
    if name in TEAMS:
        return 'battle_team_event', TEAMS[name], 1 if ok else code, result
    if name in WATCH:
        return 'battle_watching_do_event', dict(event=WATCH[name], errcode=1 if ok else code,
                                               data=result)
    if name in HUA:
        if ok and name.endswith('sync_dazuo'):
            return None  # server heartbeat, no E_SYNC_DAZUO receiver exists
        event = 'e_stop_dazuo' if name.endswith('sync_dazuo') else HUA[name]
        return 'huashan_chuangong_do_event', dict(event=event, e_c=code, data=result)
    if name in PVP:
        return 'do_pvp_level_event', PVP[name], code, result
    if name in SCHOOL:
        return 'rpc_school_play_event', dict(event=SCHOOL[name], error_code=code, data=result)
    if name in SCHOOL_PVP:
        return 'school_pvp_do_event', dict(event=SCHOOL_PVP[name], errcode=code, data=result)
    if name in MEDITATE:
        return 'meditate_do_event', dict(event=MEDITATE[name], errcode=code, data=result)
    if name in COMMENTS:
        return 'rpc_jieyi_event', dict(event=COMMENTS[name], errcode=code, data=result, is_self=True)
    if name in BOARD:
        return 'rpc_message_board_event', dict(event=BOARD[name], errcode=code, data=result)
    if name in MENTOR:
        event = 32 if name == 'mentor_attention_someone' and not args[1] else MENTOR[name]
        return 'mentor_do_event', dict(event=event, errcode=code, data=result)
    if name == 'chat_forbid_bail':
        return 'chat_do_event', dict(event=6, errcode=code, data=result)
    if name == 'friend_remove_enemy':
        return 'friend_do_event', dict(event=2, errcode=1 if ok else code, data=result)
    if name == 'rpc_pvp_guanzhan_one_battle':
        return name + '_back', code
    if name == 'rpc_pvp_guanzhan_leave_not_back':
        return name, code
    if not ok:
        return 'rpc_notice_pop', code, []
    return None


async def _request(world, player, name, args, now):
    tw, body = world.tw, player.actor.body
    if name in WATCH or name.startswith('rpc_pvp_guanzhan_'):
        return await _watch(world, player, name, args)
    if name in SCHOOL:
        return await _school(world, player, SCHOOL[name], args, now)
    if name in SCHOOL_PVP:
        return await _commit(world, player, lambda d: _school_match(d, tw, SCHOOL_PVP[name], now))
    if name in PVP:
        return await _commit(world, player, lambda d: pvp_request(d, tw, PVP[name], args, now))
    if name in HUA:
        occupied = set()
        for other in world.players.values():
            if other is not player and other.space_id == player.space_id and (
                    other.actor.properties.has_root(LOCAL)):
                active = _local(other)
                if now < active.get('expiry', 0):
                    occupied.add(active['seat'])
        current = world.app.codec.wire(player.space_id) if player.space_id else b''
        return await _commit(world, player, lambda d: seating(
            d, tw, name, now, body.spaceno, current, body.position, occupied))
    if name in MEDITATE:
        if name.startswith('meditate_team_'):
            return _team_meditate(world, player, name, args[0])
        if name == 'meditate_request_sit':
            return await _commit(world, player, lambda d: sit(
                d, tw, args[0], body.spaceno, body.position, now))
        return await _commit(world, player, lambda d: advance_sit(d, tw, now, True))
    if name in COMMENTS or name in BOARD:
        return await _comment(world, player, name, args, now)
    if name == 'chat_forbid_bail':
        return await _commit(world, player, lambda d: bail(d, tw, now))
    if name in ('chat_del_history', 'chat_del_lastest_chat_person', 'friend_remove_enemy'):
        return await _contacts(world, player, name, args[0], now)
    if name == 'chat_report_invalid':
        # chat_service._create_fake_msg:1263 is an invalid-send diagnostic.
        # Do not log the draft, mute another player, or trust its error code.
        require(type(args[0]) is dict and text(_field(args[0], 'msg'))
                and _field(args[0], 'user_id') == player.session.entity.wire_id)
        return await _commit(world, player, lambda d: d[LOCAL].update(
            report_count=d[LOCAL].get('report_count', 0) + 1))
    if name == 'chat_send_message_to_self':
        # ride_interact_service:1228. Never reflect user-supplied admin fields.
        require(text(args[0]) == 'sp_ride' and type(args[2]) is dict)
        msg = text(args[1])
        require(msg and msg.isprintable() and len(msg) <= world.chat.limits[0])
        await player.session.reply('chat_rpc_receive_chat_message',
            dict(c='personal', msg=msg, user_id=b'sp_ride', entity_id=b'sp_ride',
                 to_pid=player.session.entity.wire_id, time=now, msg_type=1194))
        return {}
    if name == 'chat_send_monster_ai_event':
        # battle_npc_service:47. No chat event grants a kill or drives an
        # arbitrary monster's AI without an outstanding server conversation.
        require(integer(args[0], 1) and args[0] in tw.rows['monsters']
                and integer(args[1]) and type(args[2]) is dict)
        raise Reject(fair.CLOSED)
    if name.startswith(('master_', 'student_', 'mentor_', 'chuangong_')):
        return await _commit(world, player, lambda d: _mentor(d, tw, name, args, now))
    if name == 'qiecuo_invite_enter_space_reply':
        spar = world.p11_team.spar
        require(type(args[1]) is dict and player.session.entity.wire_id in spar.offers,
                fair.NOT_FIGHTING)
        spar._expire()
        spar._reply(player, args[0])
        return {}
    if name.startswith('wanfa_event_'):
        room = battle.battle_for(world, player)
        require(room is not None, fair.NOT_FIGHTING)
        member = room.members[player.session.char.id]
        require(battle._present(world, room, member), fair.NOT_FIGHTING)
        if name == 'wanfa_event_ready_confirm':
            require(room.phase == battle.PREPARE, fair.NOT_FIGHTING)
            member.ready = True
        else:
            require(room.phase == battle.DONE and room.results, fair.NOT_FIGHTING)
            if name == 'wanfa_event_confirm_in_jiesuan_ui':
                await battle._return_locked(world, room, member)
            else:
                member.jiesuan_cancelled = True
        return {}
    raise Reject(fair.INVALID)


async def handle(session, name, args):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if not battle._live(world, player) or player.session is not session or player.pending:
        return
    if name == 'chaqi_invite':
        # player_popup[21] -> chaqi_service:100,129–143. This activity
        # has no local instance. chaqi_consts:9,22,44 supplies only the
        # generic failure here, so explain it via text_msg[152216] = {0}.
        await session.reply('chaqi_do_event', dict(event=1, errcode=5, data={}))
        return await session.reply('rpc_notice_pop', 152216, ['本機尚未開放插旗切磋，可前往金陵擂台比武。'])
    if name in ('chat_group_enter_anonymouse', 'chat_del_history') and await anonymous(
            session, name, args):
        return
    lock = world.friends_lock if name.startswith(('chat_', 'friend_')) else battle.state(world).lock
    async with lock:
        result, code = {}, None
        try:
            now = int(time.time())
            if name in TEAMS:
                result = await _team(world, player, name, args, now)
            else:
                async with player.lock:
                    require(battle._live(world, player) and not player.pending, fair.NOT_WORLD)
                    result = await _request(world, player, name, args, now)
        except Reject as exc:
            code = exc.code
        except FieldError:
            code = fair.FULL
        except (sqlite3.Error, TableError, day_play.Unsupported):
            code = fair.DB_ERROR
        async with player.lock:
            if battle._live(world, player):
                response = _response(name, args, result, code)
                await battle._push(world, player, *((response,) if response else ()))
