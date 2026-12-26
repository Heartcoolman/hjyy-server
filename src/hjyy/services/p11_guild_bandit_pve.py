"""TW 63.1.1.79 帮派试炼、门客试炼、江湖匪患和世界首领。server-only draft.

* guild_service.open_fuben:583..586, rpc_guild_fuben_join:805 and imp_guild:540,
  618 read __para__.fuben_no and __cc_guild__.guild_fuben.fuben_info. errcode
  109281..109285. instance_service:203..259 sends (space_no,'u'|'a'|'r') and
  rpc_add_guild_fuben_join_no(). GuildFubenTimes:6106 uses {scene:{boss:n,
  'fuben_times':n}}. Fights use scene monster_no and fuben_rewards.boss_no;
  guild_fuben_data.all_boss_id is not a monster template list.
* npc_func.enter_guild_menke_fuben:2139, guild_trial_handler:108..207 and
  guild_practice_handler:78 require play_index[589] time, guild score and same
  guild. imp_guild_xiulian.add_one_mem_guest_fuben_score:33 keeps only a better
  hit/heal/bear total. imp_guild_trial:20..24 and guild_trial_fuben_top:120,166
  read these counters. UI guild rows come from mem[pid].guest_fuben.
* npc_func.teleport_to:66, imp_space.apply_enter_space:321 and
  imp_space.default_error_handler:24 carry the failure and extra.names.
  tasks[9999].parallel_universes = npcs[409013].instance_id = 11000.
  The task is completed only by an instance result. Never mark it on entry.
* bandit_boss_service:24..97, imp_bandit_boss:9 and imp_combat:33. The four
  requests include aggro_get_boss_first_hit_info(entity_id). The event is S2C.
  common_belong_team:88..154 reads values with is_leader, entity_id, nickname,
  school, level, HP and HP_MAX. play_index[62] ≠ play_index[28].
* world_boss_service and imp_world_boss use the P7 envelope. Keep the fight,
  dealers, auction ids and qualifications in SQLite. Reliable awards share
  the kill transaction. Never recreate an auction lot after a committed bid.
"""
import asyncio
from dataclasses import asdict, replace
from datetime import datetime, timedelta
import json
import random

from hjyy.protocol.entity_id import new_id
from hjyy.storage import guild as store
from . import bandit_boss as bandit, battle_math, day_play, dungeon, guild, mail
from . import p11_dmj as dmj, world_boss as boss
from .consumables import roll_reward
from .monsters import Monster, MonsterPoint, Stationary, _attack
from .piaomiaolu import post_mail
from .tables import TableError

SERVER_DRAFT_POLICY = {
    'guild': 'Sequential fuben_rewards bosses at the actual placements, not a full scripted '
             'instance. One selected dungeon pays individual and first-clear rows per week. '
             'No speculative team rolls, exp or gold curves.',
    'health': 'Ordinary combat uses Monster.advance. Timed bosses keep damage after losing aggro '
              'so the same HP pool backs the published bar, ranking, and persisted world fight.',
    'guest': 'Best personal result pays the highest reached reward at the close of the '
             'scheduled event on next login or activity tick. No cross-guild auction.',
    'bandit': 'One local line, one junior per configured group, then the senior. '
              'Only server hits count. No simulated cross-server ownership or auction. '
              'The server-open date and rate_correct_mode rows are unavailable. Never use '
              'those record ids as numeric damage multipliers. Reward 7 has no reward_no.',
    'world': 'P7 normal world boss, reward and local purchase policy. Combat uses the P7 '
             'health pool; no third-party ranked matchmaking or historical events.',
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS p11_pve_rank (
    week INTEGER,mode TEXT,school INTEGER,tier INTEGER,pid BLOB,team BLOB,score INTEGER,ts INTEGER,
    PRIMARY KEY(week,mode,school,tier,pid)
);
CREATE TABLE IF NOT EXISTS p11_pve_open (
    gid BLOB REFERENCES guilds(gid) ON DELETE CASCADE, week INTEGER, scene INTEGER,
    PRIMARY KEY(gid,week,scene)
);
CREATE TABLE IF NOT EXISTS p11_pve_guest (
    gid BLOB,week INTEGER,pid BLOB,hit INTEGER,heal INTEGER,bear INTEGER,score REAL,
    grade INTEGER,closes INTEGER,paid INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(gid,week,pid)
);
CREATE UNIQUE INDEX IF NOT EXISTS p11_pve_one_guest_award ON p11_pve_guest(week,pid);
CREATE TABLE IF NOT EXISTS p11_pve_shared (
    kind TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS p11_pve_completion (
    pid BLOB,period TEXT,play INTEGER,stamp INTEGER,credited INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(pid,period,play)
);
"""
GUILD_CALLS = {
    'rpc_guild_open_fuben': 1, 'rpc_start_guild_fuben': 2,
    'rpc_add_guild_fuben_join_no': 0, 'rpc_guild_guest_fuben_get_damage_info': 0,
}
# TW 63.1.1.79 HD/bin_table/index34#74 spaces.s1070.monster[1], the only spawn.
# The template is resolved through the locked guild_guest_fuben[1].boss_id.
GUEST_SPAWN = (1, (241.992, -39.486000061035156, 189.273), -3.130000114440918)
# HD/bin_table/index214#0 npc_emails[4270..4285].reward_no_list[0] is 230116..230131.
# Mail ids must also be referenced by the locked guild_guest_fuben_reward.dps_reward.
GUEST_REWARDS = dict(zip(range(4270, 4286), range(230116, 230132)))


def guild_scenes(tw):
    return ({no for no, row in tw.rows['guild_fuben_data'].items() if row['level_limit'] <= 129}
            | {tw.get('guild_guest_fuben', 1)['space_id']})


def enrich_guild(db, codec, gid, data, now):
    """Merge into guild.syn_data after it assembled the authoritative membership."""
    obj = data.get('__cc_guild__')
    if not obj:
        return data
    # guild_fuben_time[1].fresh_day=(1,), fresh_time=((5,0,0),).
    local = datetime.fromtimestamp(now, day_play.TZ) - timedelta(hours=5)
    week = int((local - timedelta(days=local.weekday())).replace(
        hour=5, minute=0, second=0, microsecond=0).timestamp())
    opened = db.execute('SELECT scene FROM p11_pve_open WHERE gid=? AND week=?', (gid, week))
    obj['guild_fuben'] = {'fuben_info': {r[0]: {} for r in opened}}
    for pid, hit, heal, bear in db.execute(
            'SELECT pid,hit,heal,bear FROM p11_pve_guest WHERE gid=? AND week=?', (gid, week)):
        member = obj['mem'].get(codec.wire(pid))
        if member is not None:
            member['guest_fuben'] = dict(hit=hit, heal=heal, bear=bear)
    return data


def _open(db, tw, cid, scene, week):
    row = tw.rows['guild_fuben_data'].get(scene)
    if not row or row['level_limit'] > 129:
        return 109281
    member = store.membership(db, cid)
    if not member:
        return guild.MEM_NOT_IN_GUILD
    gid = member[0]
    record = store.guild(db, gid)
    if record['leader'] != cid:
        return guild.NOT_LEADER
    if record['level'] < row['open_guild_level']:
        return 109282
    if db.execute('SELECT 1 FROM p11_pve_open WHERE gid=? AND week=? AND scene=?',
                  (gid, week, scene)).fetchone():
        return 109284
    fee = row['open_fee']
    if not db.execute('UPDATE guild_assets SET found=found-? WHERE gid=? AND found>=?',
                      (fee, gid, fee)).rowcount:
        return 109283
    db.execute('INSERT INTO p11_pve_open VALUES(?,?,?)', (gid, week, scene))
    return 0


def _window(tw, no, now):
    row = tw.get('play_index', no)
    local = datetime.fromtimestamp(now, day_play.TZ)
    for weekday, (hour, minute) in zip(row['require_open_date'], row['require_open_time']):
        day = local - timedelta(days=(local.isoweekday() - weekday) % 7)
        start = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if start > local:
            start -= timedelta(days=7)
        end = start + timedelta(hours=row['require_duration'])
        if start <= local < end:
            return int(start.timestamp()), int(end.timestamp())
    return None


async def permit(world, members, scene, now):
    tw = world.tw
    week = dmj.week_start(tw, now)
    ids = [p.session.char.id for p in members]
    if scene not in guild_scenes(tw):
        return None

    def check(db):
        groups = [store.membership(db, cid) for cid in ids]
        if not all(groups) or len({g[0] for g in groups}) != 1:
            return None
        gid = groups[0][0]
        if scene in tw.rows['guild_fuben_data']:
            if not db.execute('SELECT 1 FROM p11_pve_open WHERE gid=? AND week=? AND scene=?',
                              (gid, week, scene)).fetchone():
                return None
            return gid, 0
        if not _window(tw, tw.get('guild_guest_fuben', 1)['activity_id'], now):
            return None
        score = store.assets(db, gid)[2]
        grade = max((no for no, row in tw.rows['guild_guest_fuben_reward'].items()
                     if score >= row['xiulian_value']), default=0)
        return (gid, grade) if grade else None
    return await world.app.db.chat(check)


class TimedMonster(Monster):
    __slots__ = ()

    def advance(self, world, viewer, actor, now):
        before = self.attrs['HP']
        attacks = super().advance(world, viewer, actor, now)
        if self.attrs['HP'] > before:
            self.attrs['HP'] = before
            self.publish(actor)
        return attacks


def _mob(world, scene, serial, number, xyz, yaw, *, hp=None):
    """Use the same TW formulas as battle_math for high-HP bosses as well."""
    tw = world.tw
    row = tw.get('monsters', number)
    proto = tw.get('proto_monsters', row['prototype_id'])
    innate = tuple(tw.get('buffs', f'{n}_1') for n in row.get('birth_buff', ()))
    # 81091 HP_MAX before instance correction exceeds battle_math's 32-bit health
    # guard. Keep the full integer for the timed damage target, not a fake HP cap.
    leaves = {v[1]: 1 for v in battle_math.graphs()['monster']['nodes']
              if v[0] == 'NameExpr' and v[1].startswith('MO_X4_')}
    leaves.update(sys_d_name='monsters', monster_id=number, monster_level=row['level'])
    attrs = battle_math.evaluate(tw, 'monster', battle_math._MONSTER_ATTRS, leaves)
    maximum = int(attrs['HP_MAX']) if hp is None else hp
    if not 0 < maximum < 2**63:
        raise TableError('monsters', number, 'HP_MAX', 'invalid_health')
    attrs.update(level=row['level'], HP=maximum, HP_MAX=maximum)
    point = MonsterPoint(scene, serial, number, Stationary(tuple(xyz), float(yaw)), row,
                         attrs, innate, _attack(tw, proto), proto.get('death_remain_time', 8), None)
    actor = point.create(world.app)
    actor.body = TimedMonster(point, actor.body.position, actor.body.yaw, actor.body.attrs)
    return actor


def build(world, run, members, permit_info, option):
    run.guild, run.grade = permit_info
    tw = world.tw
    if run.mode == dmj.GUEST:
        guest = tw.get('guild_guest_fuben', 1)
        serial, xyz, yaw = GUEST_SPAWN
        run.bosses = (guest['boss_id'],)
        run.add(_mob(world, run.scene, serial, guest['boss_id'], xyz, yaw))
        run.damage = {dmj._pid(p): dict(hit=0, heal=0, bear=0) for p in members}
        run.deadline = min(run.deadline, _window(tw, guest['activity_id'], run.started)[1])
        return
    row = tw.get('fuben_rewards', run.scene)
    run.bosses = row['boss_no']
    avg = sum(dmj.owner(p, 'base')['level'] for p in members) / len(members)
    run.level = dungeon.clamp_monster_level(avg, run.row['monster_level_min_max'])
    for p in members:
        current = dmj.owner(p, 'guild')
        if (run.scene in current['guild_fuben_join_no'] or
                (dmj._pid(p) == run.leader and option == 'a'
                 and len(current['guild_fuben_join_no']) < tw.get('guild_fuben_time', 1)['max_awards_times'])):
            run.selected.add(dmj._pid(p))
    next_boss(world, run)


def next_boss(world, run):
    no = next((n for n in run.bosses if n not in run.defeated), None)
    if no is None or any(m.template == no for m in run.monsters.values()):
        return
    rows = world.tw.rows[f'spaces.s{run.scene}.monster']
    serial = next(k for k, v in rows.items() if v['monster_no'] == no)
    run.add(dungeon.dungeon_point(world.tw, run.scene, serial, no, run.level).create(world.app))


def guest_score(tw, counters):
    d = tw.get('guild_guest_fuben', 1)
    return sum(counters[key] * d[field] for key, field in (
        ('hit', 'damage_ratio'), ('heal', 'heal_ratio'), ('bear', 'tank_ratio')))


def _member_valid(db, cid, gid):
    member = store.membership(db, cid)
    return bool(member and member[0] == gid)


async def settle(world, run, player, now):
    """Called once per character, only after all bosses die or the timed target ends."""
    tw, pid = world.tw, dmj._pid(player)
    stamp = dmj.week_start(tw, run.started)
    if not await world.app.db.chat(_member_valid, player.session.char.id, run.guild):
        return
    if run.mode == dmj.GUILD:
        if run.defeated != set(run.bosses):
            return

        def clear(data, letters):
            guild_root = data['guild']
            if pid in run.selected and run.scene not in guild_root['guild_fuben_times']:
                selected = guild_root['guild_fuben_join_no']
                if run.scene in selected and len(selected) <= tw.get('guild_fuben_time', 1)['max_awards_times']:
                    row = tw.get('fuben_rewards', run.scene)
                    ids = (*row['boss_bonus_individual'], row['one_time_bonus'])
                    dmj.letter(world, player, data, letters, f'guild:{stamp}:{run.scene}',
                               tw.get('guild_fuben_data', run.scene)['instance_name'], ids)
                    guild_root['guild_fuben_times'][run.scene] = dict(
                        dict.fromkeys(run.bosses, 1), fuben_times=1)
            day_play.credit(data, tw, 52, run.cleared_at)
        await dmj.commit(world, player, f'guild:{run.space_id.hex()}', clear)
        return
    counters = run.damage[pid].copy()
    score = guest_score(tw, counters)
    if score > 0:
        activity = tw.get('guild_guest_fuben', 1)['activity_id']
        closes = _window(tw, activity, run.started)[1]

        def credit(data, letters):
            day_play.credit(data, tw, activity, run.cleared_at)

        def save(db, cid, saved):
            db.execute('''INSERT INTO p11_pve_guest(gid,week,pid,hit,heal,bear,score,grade,closes)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(week,pid) DO UPDATE SET
                gid=excluded.gid,hit=excluded.hit,heal=excluded.heal,bear=excluded.bear,score=excluded.score,
                grade=excluded.grade WHERE excluded.score>p11_pve_guest.score AND paid=0''',
                       (run.guild, stamp, cid, counters['hit'], counters['heal'], counters['bear'],
                        score, run.grade, closes))
        await dmj.commit(world, player, f'guest:{run.space_id.hex()}', credit, extra=save)
    await dmj.send(player, 'rpc_guild_guest_fuben_end')


async def _guest_prize(world, player, now):
    cid = player.session.char.id
    rows = await world.app.db.chat(lambda db: db.execute(
        'SELECT gid,week,score,grade FROM p11_pve_guest WHERE pid=? AND paid=0 AND closes<=?',
        (cid, now)).fetchall())
    for gid, stamp, score, grade in rows:
        row = world.tw.get('guild_guest_fuben_reward', grade)
        ids = [email for threshold, email in zip(row['dps_demand'], row['dps_reward']) if score >= threshold]
        key = f'guest-award:{stamp}'

        def give(data, letters):
            if ids:
                dmj.letter(world, player, data, letters, key, '幫派門客試煉獎勵',
                           [GUEST_REWARDS[ids[-1]]], ids[-1])

        def save(db, entity, saved):
            db.execute('UPDATE p11_pve_guest SET paid=1 WHERE gid=? AND week=? AND pid=?',
                       (gid, stamp, entity))
        await dmj.commit(world, player, key, give, extra=save)


async def guild_request(manager, player, name, args):
    world, now = manager.world, manager.clock()
    if name == 'rpc_guild_open_fuben':
        scene, = args
        if type(scene) is not int:
            return
        async with guild.guild_lock(world):
            code = await guild.transact(world, player, _open, world.tw, player.session.char.id, scene,
                                        dmj.week_start(world.tw, now))
            data = await guild.viewer_data(world, player.session.char.id)
            gid = data.get('__cc_gid__')
            if gid:
                await world.app.db.chat(enrich_guild, world.app.codec, world.app.codec.parse(gid), data, now)
            data['__para__'] = {'fuben_no': scene}
            await guild.send(world, player, 'rpc_guild_open_fuben_back', code, data)
    elif name == 'rpc_start_guild_fuben':
        scene, option = args
        if isinstance(option, bytes):
            option = option.decode('ascii', 'replace')
        if type(scene) is int and scene in world.tw.rows['guild_fuben_data'] and option in ('a', 'r', 'u'):
            await manager.guild_entry(player, scene, option)
    else:
        run = manager.instance_for_player(player)
        if not run:
            return
        pid = dmj._pid(player)
        if (name == 'rpc_guild_guest_fuben_get_damage_info' and run.mode == dmj.GUEST
                and run.phase in (dmj.START, dmj.PASS)):
            await dmj.send(player, 'rpc_guild_guest_fuben_get_damage_info_back', run.damage[pid].copy())
        if name == 'rpc_add_guild_fuben_join_no' and run.mode == dmj.GUILD and run.phase == dmj.START:
            selected = dmj.owner(player, 'guild')['guild_fuben_join_no']
            if pid in run.selected or len(selected) >= world.tw.get('guild_fuben_time', 1)['max_awards_times']:
                return
            async with player.lock:
                def select(data, letters):
                    data['guild']['guild_fuben_join_no'].append(run.scene)
                await dmj.commit(world, player, f'select:{run.space_id.hex()}', select)
                run.selected.add(pid)
                await dmj.send(player, 'rpc_guild_fuben_join', 0, 'rpc_guild_fuben_join',
                               {'__para__': {'fuben_no': run.scene}})


async def refuse_jinling(world, player, now):
    """The real 11000 parallel universe cannot use the unrelated 62 bandit boss spawns."""
    tw = world.tw
    task, play = tw.get('tasks', 9999), tw.get('play_index', 28)
    scene = task['parallel_universes']
    info = tw.get('scene_info', scene)
    team = world.teams.by_member.get(dmj._pid(player))
    day = day_play.game_day(tw, now)
    level = max(info['level_min'], play['open_level'], task['open_level'])
    members = [world.p11_pve._player(pid) for pid in team.slots if pid] if team else []
    names = []
    # common/errcode.py ERR_ENTER_SPACE_OF_SPACE_CREATED_FAIL. Task 9999 must
    # remain untouched without a real scene result or a verified reward payload.
    code, reason = 10402, 'spaces.s11000.event/monster/quest/dialog/navipoint/region/trap/overmap_point not locked'
    if dmj.owner(player, 'base')['level'] < level:
        code, reason = dmj.ERR_LEVEL, 'level'
    elif (not team or team.leader != dmj._pid(player) or len(team.slots) > 5
          or not max(play['require_players'], info['team_min_num']) <= len(members) <= 5):
        code, reason = dmj.ERR_TEAM, 'team'
    elif not all(m and not m.pending and not m.combat.dead and m.travel for m in members):
        code, reason = dungeon.ERR_ENTER_SPACE_ONE_MEMBER_NOT_IN_WORLD, 'offline'
    elif day.isoweekday() not in (2, 5):  # play_index[28].gameplay_time
        code, reason = 10427, 'closed'
    else:
        for member in members:
            base = dmj.owner(member, 'base')
            if base['level'] < level:
                code, reason = dungeon.ERR_ENTER_SPACE_OF_MEMBER_LEVEL_LIMIT, 'level'
            elif scene in member.session.missing_maps:
                code, reason = 108700, 'missing_map'
            elif world.visits.is_dungeon(member.actor.body.spaceno):
                code, reason = dmj.ERR_SWITCH, 'other_instance'
            else:
                today = dmj.owner(member, day_play.DAY_PLAY)
                if (day_play.game_day(tw, today['refresh_time']) != day
                        or today['play_times'].get(28, 0) < play['daily_max']):
                    continue
                code, reason = 10419, 'daily_max'
            names.append(base['nickname'])
            break
    world.app.gaps.record('p11_pve', 'jinling_11000', reason, session=player.session)
    await dmj.send(player, 'rpc_enter_space_back', scene, code, {'names': names})


class ScheduledBandits(bandit.BanditBoss):
    """The P7 reward/ranking implementation with a table-timed local round."""

    def _spawn_rule(self, row, senior):
        # bandit_boss_service.open_ui_info:79 uses server_day with the offset
        # refresh_config.default_refresh_time. The power table holds ids only.
        source = 'bandit_boss_senior' if senior else 'bandit_boss_junior'
        no = row['monster_no']
        power = self.tw.get('bandit_boss_power', row['rate_mode'])
        if (row != self.tw.get(source, no)
                or len(power['server_day']) != len(power['rate_correct_mode_no'])):
            raise TableError(source, no, reason='spawn_mismatch')
        return no

    def _start(self, stage, table, lifetime, now):
        if stage != bandit.SENIOR_ALREADY or table != 'bandit_boss_senior':
            raise TableError(table, reason='unexpected_stage')
        for row in self.tw.rows['bandit_boss_rsenior'].values():
            self._spawn_rule(row, True)
        super()._start(stage, table, lifetime, now)

    def refresh(self):
        now = self.clock()
        window = _window(self.tw, 62, now)
        if not window:
            self.stage, self.bosses = bandit.JUNIOR_READY, {}
            return self.stage
        start, end = window
        key = str(start)
        if self.round_id != key:
            self.round_id, self.bosses = key, {}
            self.stage = bandit.JUNIOR_ALREADY
            cfg = self._config()
            self.ends_at = start + cfg['max_life_time']
            rng = random.Random(start)
            for scene, *choices in rng.sample(list(cfg['boss_group']), cfg['random_num']):
                row = self.tw.get('bandit_boss_rjunior', rng.choice(choices))
                no = self._spawn_rule(row, False)
                if row['shuaxin_scene'] != scene:
                    raise TableError('bandit_boss_rjunior', no, reason='spawn_mismatch')
                self.bosses[no] = bandit._spawn(self.tw, no, row, False,
                                              rng.randrange(len(row['shuaxin_changjing_pos'])))
        if now >= min(self.ends_at, end):
            self.stage, self.bosses = bandit.JUNIOR_READY, {}
        return self.stage


def _pack_dealers(dealers):
    return [[pid.hex(), d.nickname, d.damage, [d.guild[0].hex(), d.guild[1]] if d.guild else None]
            for pid, d in dealers.items()]


def _read_dealers(rows, factory):
    return {bytes.fromhex(pid): factory(nickname=nickname, damage=amount,
                                        guild=(bytes.fromhex(g[0]), g[1]) if g else None)
            for pid, nickname, amount, g in rows}


def _store_shared(db, snapshot, letters, events):
    db.execute("INSERT OR REPLACE INTO p11_pve_shared(kind,payload) VALUES('boss',?)", (snapshot,))
    for fields in letters:
        if not db.execute('SELECT 1 FROM character_emails WHERE idempotency_key=?',
                          (fields['idempotency_key'],)).fetchone():
            post_mail(db, fields)
    db.executemany('INSERT OR IGNORE INTO p11_pve_completion(pid,period,play,stamp) VALUES(?,?,?,?)', events)


def _load_shared(db):
    row = db.execute("SELECT payload FROM p11_pve_shared WHERE kind='boss'").fetchone()
    return json.loads(row[0]) if row else {}


def _lookup_first(world, player):
    pid = dmj._pid(player)
    team = world.teams.by_member.get(pid)
    ids = {p for p in team.slots if p} if team else {pid}
    result = {}
    for p in world.players.values():
        member = dmj._pid(p)
        if member not in ids or not dmj.live(world, p):
            continue
        base, attr = dmj.owner(p, 'base'), dmj.owner(p, 'attr')
        result[member.hex()] = dict(school=base['school'], level=base['level'], nickname=base['nickname'],
                                    is_leader=not team or member == team.leader,
                                    HP=attr['HP'], HP_MAX=attr['HP_MAX'])
    return result


class ScheduledWorldBoss(boss.WorldBoss):
    def _roll(self):
        now = super()._roll()
        if self.lots and now >= self.auction_ends:
            self.auction_ends = 0
            self.lots.clear()
        return now


class PublicBosses:
    """Serialise world mutations; never take a character lock while holding this lock."""

    def __init__(self, world, clock):
        self.world, self.clock = world, clock
        self.manager = ScheduledWorldBoss(world.tw, clock=clock)
        self.bandits = ScheduledBandits(world.tw, clock=clock)
        self.lock = asyncio.Lock()
        self.loaded = False
        self.actors, self.first = {}, {}
        self._next_claim = 0

    def _snapshot(self):
        b, w = self.bandits, self.manager
        return json.dumps({
            'day': w.day.isoformat(), 'boss_id': w.boss_id.hex(), 'hp': w.hp,
            'killed': w.killed_at, 'auction_ends': w.auction_ends,
            'dealers': _pack_dealers(w.dealers), 'lots': [asdict(lot) for lot in w.lots.values()],
            'round': b.round_id, 'stage': b.stage, 'ends': b.ends_at, 'first': self.first,
            'bosses': [[x.no, x.senior, x.space_no, x.pos, x.hp_max, x.hp, _pack_dealers(x.dealers)]
                       for x in b.bosses.values()],
        }, separators=(',', ':'))

    def _restore(self, record):
        b, w = self.bandits, self.manager
        w._roll()
        if record.get('day') == w.day.isoformat():
            w.boss_id = bytes.fromhex(record['boss_id'])
            w.hp, w.killed_at = record['hp'], record['killed']
            w.dealers = _read_dealers(record['dealers'], boss.Dealer)
            w.auction_ends = record['auction_ends']
            w.lots = {item['eid']: boss.Lot(**item) for item in record['lots']}
        self.first = record.get('first', {})
        if 'round' in record:
            b.round_id, b.stage, b.ends_at = record['round'], record['stage'], record['ends']
            b.bosses = {no: bandit.Boss(no, senior, scene, tuple(xyz), maximum, hp,
                                        _read_dealers(dealers, bandit.Dealer))
                        for no, senior, scene, xyz, maximum, hp, dealers in record['bosses']}

    def _detach(self, key):
        actor = self.actors.pop(key)
        actor.body.retired = True
        slot = (actor.body.point.scene, key)
        if self.world.monsters.get(slot) is actor:
            del self.world.monsters[slot]

    def _sync_actors(self):
        world, b, w = self.world, self.bandits, self.manager
        desired = {}
        if w.state() == boss.DURING and w.hp:
            row = world.tw.get(f'spaces.s{w.space_no}.reservation', w.boss_pos)
            desired[f'world:{w.day}'] = (w.space_no, w.boss_pos, w.boss_no, row['position'],
                                         row['orientation'][0], w.hp_max, w.hp)
        for no, slot in b.bosses.items():
            if not slot.hp:
                continue
            source = 'bandit_boss_senior' if slot.senior else 'bandit_boss_junior'
            scene = slot.space_no
            serial = next(n for n in world.tw.get(source, no)['shuaxin_changjing_pos']
                          if world.tw.get(f'spaces.s{scene}.trap', n)['position'] == slot.pos)
            desired[f'bandit:{b.round_id}:{no}'] = (scene, serial, no, slot.pos,
                world.tw.get('scene_info', scene)['orientation'], slot.hp_max, slot.hp)
        for key in set(self.actors) - desired.keys():
            self._detach(key)
        self.first = {k: v for k, v in self.first.items() if k in desired}
        for key, (scene, serial, no, xyz, yaw, maximum, hp) in desired.items():
            if key in self.actors:
                continue
            mob = _mob(world, scene, serial, no, xyz, yaw, hp=maximum)
            if key.startswith('world:'):
                mob.entity = replace(mob.entity, wire_id=world.app.codec.wire(w.boss_id))
            mob.body.attrs['HP'] = hp
            mob.body.publish(mob)
            self.actors[key] = world.monsters[scene, key] = mob

    async def refresh(self):
        async with self.lock:
            first_load = not self.loaded
            if first_load:
                record = await self.world.app.db.chat(_load_shared)
                self._restore(record)
                self.loaded = True
                self.world.world_boss = self.manager
                self.world.bandit_boss = self.bandits
            b, w = self.bandits, self.manager
            before = w.day, b.round_id, b.stage
            w._roll()
            b.refresh()
            self._sync_actors()
            if first_load or before != (w.day, b.round_id, b.stage):
                await self.world.app.db.chat(store.atomic, _store_shared, self._snapshot(), [], [])

    async def claim(self, player):
        """Login and periodic delivery. Never run this from the locked strike handler."""
        if not dmj.live(self.world, player) or player.pending:
            return
        world, cid = self.world, player.session.char.id
        async with player.lock:
            if not dmj.live(world, player):
                return
            events = await world.app.db.chat(lambda db: db.execute(
                'SELECT period,play,stamp FROM p11_pve_completion WHERE pid=? AND credited=0',
                (cid,)).fetchall())
            for period, play, stamp in events:
                def edit(state, letters):
                    day_play.credit(state, world.tw, play, stamp)

                def save(db, entity, saved):
                    db.execute('UPDATE p11_pve_completion SET credited=1 WHERE pid=? AND period=? AND play=?',
                               (entity, period, play))
                await dmj.commit(world, player, f'public:{play}:{period}', edit, extra=save)
                if play == boss.PLAY_INDEX:
                    await self.manager._sync_root(world, player, self.manager.state())
                    if period == str(self.manager.day):
                        await dmj.send(player, 'worldboss_boss_killed')
                if getattr(player, 'mail_login_task', None) is not None:
                    pattern = (f'worldboss:{period}:{cid.hex()}' if play == boss.PLAY_INDEX
                               else f'bandit:{period}:%:{cid.hex()}')
                    fields = await world.app.db.chat(lambda db: db.execute(
                        'SELECT * FROM character_emails WHERE idempotency_key LIKE ? AND deleted=0',
                        (pattern,)).fetchall())
                    for row in fields:
                        async with dmj.movement_delivery(player.session):
                            await dmj.announce_mail(world, player.session, row)
            await _guest_prize(world, player, self.clock())

    async def dispatch_awards(self):
        now = self.clock()
        if now < self._next_claim:
            return
        self._next_claim = now + self.world.tw.get('guild_guest_fuben', 1)['jiesuan_time']
        ids = await self.world.app.db.chat(lambda db: {r[0] for r in db.execute(
            'SELECT pid FROM p11_pve_completion WHERE credited=0 UNION '
            'SELECT pid FROM p11_pve_guest WHERE paid=0 AND closes<=?', (now,))})
        for p in list(self.world.players.values()):
            if p.session.char.id in ids:
                await self.claim(p)

    async def close(self):
        async with self.lock:
            for key in list(self.actors):
                self._detach(key)

    def key(self, actor):
        return next((key for key, target in self.actors.items() if target is actor), None)

    async def hit(self, player, actor, amount):
        async with self.lock:
            key = self.key(actor)
            if not key or not can_hit(self.world, player, actor):
                return
            world, b, w = self.world, self.bandits, self.manager
            world_event = key.startswith('world:')
            prior = w.hp if world_event else b.bosses[actor.template].hp
            loss = prior - actor.body.attrs['HP']
            if not 0 < loss <= amount:
                return
            before = self._snapshot()
            cid = player.session.char.id
            if key not in self.first:
                self.first[key] = _lookup_first(world, player)
            letters, events = [], []
            now = int(self.clock())
            try:
                if world_event:
                    if w.record_hit(player, loss):
                        items = world.tw.get('play_index', boss.PLAY_INDEX)['gameplay_reward']
                        for pid in w.dealers:
                            letters.append(mail.prepare_record(
                                world.tw, pid, title='世界首領獎勵', content='參與擊退世界首領的獎勵。',
                                reward={'stuffs': [[no, 1] for no in items]}, source='world_boss',
                                idempotency_key=f'worldboss:{w.day}:{pid.hex()}'))
                            events.append((pid, str(w.day), boss.PLAY_INDEX, now))
                else:
                    kill = b.record_damage(actor.template, cid, dmj.owner(player, 'base')['nickname'],
                                           loss, boss._guild(player))
                    if kill:
                        for pid, number in kill.awards:
                            rid, = world.tw.get('bandit_boss_reward', number)['reward_no']
                            letters.append(mail.prepare_record(
                                world.tw, pid, title=bandit.MAIL_TITLE, content='擊敗匪患首領的獎勵。',
                                reward=roll_reward(world.tw, world.tw.get('rewards', rid), 1),
                                source='bandit_boss',
                                idempotency_key=f'bandit:{kill.key}:{number}:{pid.hex()}'))
                            events.append((pid, kill.key, 62, now))
                await world.app.db.chat(store.atomic, _store_shared, self._snapshot(), letters, events)
            except Exception:
                self._restore(json.loads(before))
                actor.body.attrs['HP'] = prior
                actor.body.died = None
                actor.body.publish(actor)
                raise
            self._sync_actors()
            if events:
                self._next_claim = 0

    async def bid(self, player, eid, price, count, money_type):
        """Reserve and debit within one transaction, including the sold lot and item mail."""
        from . import trade
        async with self.lock:
            w, world = self.manager, self.world
            session, cid = player.session, player.session.char.id
            if isinstance(eid, bytes):
                eid = eid.decode('ascii', 'replace')
            lot = w.lots.get(eid) if type(eid) is str else None
            code = w.bid_error(cid, lot, price, count, money_type)
            if code or type(price) is not int or type(money_type) is not int:
                return await boss._bid_reply(session, code or boss.PRICE_CHANGED)
            key = f'world_boss:bid:{eid}:{lot.left - count}'
            fields = mail.prepare_record(world.tw, cid, title='首領拍賣', content='競拍成功，物品請查收。',
                                         reward={'stuffs': [[lot.item, count]]}, source='world_boss',
                                         idempotency_key=key)
            lot.left -= count
            snapshot = self._snapshot()

            def debit(data, letters):
                trade.debit(data, lot.money_type, lot.price * count)
                letters.append(fields)

            def save(db, entity, saved):
                _store_shared(db, snapshot, [], [])
            try:
                await dmj.commit(world, player, key, debit, extra=save)
            except trade.Refused:
                lot.left += count
                return await boss._bid_reply(session, boss.MONEY_NOT_ENOUGH)
            except BaseException:
                # Cancellation can arrive after SQLite committed.
                self._restore(await world.app.db.chat(_load_shared))
                raise
            await boss._bid_reply(session, boss.ERR_OK, {'auction': lot.entry()})


def can_hit(world, player, actor):
    manager = getattr(world, 'p11_pve', None)
    if not manager:
        return True
    if (manager.supported(player.actor.body.spaceno)
            or manager.supported(getattr(getattr(actor.body, 'point', None), 'scene', None))):
        run = manager.instance_for_player(player)
        return bool(run and not player.pending and run.phase == dmj.START
                    and run.monsters.get(actor.guid) is actor and actor.body.died is None
                    and manager.clock() <= run.deadline
                    and (run.mode not in dmj.TRIALS or dmj.week_start(world.tw, manager.clock()) <= run.started))
    public = manager.public
    key = public.key(actor) if public else None
    if not key:
        return not isinstance(actor.body, TimedMonster)
    if not dmj.live(world, player) or player.pending or player.actor.body.spaceno != actor.body.point.scene:
        return False
    play = boss.PLAY_INDEX if key.startswith('world:') else 62
    if dmj.owner(player, 'base')['level'] < world.tw.get('play_index', play)['open_level']:
        return False
    if play == 62:
        return public.clock() < public.bandits.ends_at and _window(world.tw, play, public.clock()) is not None
    return public.manager.state() == boss.DURING


async def record_hit(world, player, actor, amount):
    manager = getattr(world, 'p11_pve', None)
    if not manager or type(amount) is not int or amount <= 0:
        return
    if manager.public and manager.public.key(actor):
        return await manager.public.hit(player, actor, amount)
    run = manager.instance_for_player(player)
    if run and run.mode == dmj.GUEST and can_hit(world, player, actor):
        total = sum(x['hit'] for x in run.damage.values())
        loss = actor.body.attrs['HP_MAX'] - actor.body.attrs['HP'] - total
        if 0 < loss <= amount:
            run.damage[dmj._pid(player)]['hit'] += loss


def record_support(world, player, *, heal=0, bear=0):
    manager = getattr(world, 'p11_pve', None)
    run = manager.instance_for_player(player) if manager else None
    if run and run.mode == dmj.GUEST and run.phase == dmj.START and manager.clock() < run.deadline:
        for kind, value in (('heal', heal), ('bear', bear)):
            if type(value) is int and value > 0:
                run.damage[dmj._pid(player)][kind] += value


async def request(world, player, name, args):
    """imp_world_pve calls this with the character locked. Preserve standalone P7 managers."""
    instances = getattr(world, 'p11_pve', None)
    if not instances:
        target = bandit if name.startswith('bandit_') else boss
        return await target.request(world, player, name, args)
    await instances.start()
    public = instances.public
    if name == 'aggro_get_boss_first_hit_info':
        eid, = args
        if type(eid) is not bytes:
            return
        for key, actor in public.actors.items():
            if (actor.entity.wire_id == eid and actor.body.point.scene == player.actor.body.spaceno
                    and actor.guid in player.view.members and player.view.members[actor.guid].actor is actor):
                info = {bytes.fromhex(pid): dict(d, entity_id=bytes.fromhex(pid))
                        for pid, d in public.first.get(key, {}).items()}
                return await dmj.send(player, 'rpc_combat_get_boss_first_hit_info', eid, info)
        return
    if name.startswith('bandit_boss_'):
        if name == 'bandit_boss_get_damage_info':
            target, = args
            if isinstance(target, bytes):
                target = next((a.template for a in public.actors.values()
                               if a.entity.wire_id == target), None)
            if type(target) is not int or target not in public.bandits.bosses:
                return await dmj.send(player, 'bandit_boss_do_event', bandit.E_DAMAGE, 104471, {'data': []})
            args = (target,)
        return await bandit.request(world, player, name, args)
    if name == 'world_boss_auction_bid':
        return await public.bid(player, *args)
    await boss.request(world, player, name, args)
