"""TW 63.1.1.79 帮派试炼、门客试炼、金陵平盗、江湖匪患和世界首领。server-only draft.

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
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
import json
import math
import random
from types import SimpleNamespace

from hjyy.config import ROOT as PROJECT_ROOT
from hjyy.protocol.entity_id import new_id
from hjyy.storage import guild as store
from hjyy.sync.engine import Properties
from hjyy.sync.live import FieldError, INSTANCE_ID, LIVE_VERSION, NPC
from . import chapter, combat, dungeon_flow
from .visibility import Actor
from . import bandit_boss as bandit, battle_math, day_play, dungeon, guild, level_cap, mail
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
    'jinling': 'Allow the task portal at its TW position. The play and scene caps differ '
               '(2 vs 3), use the lower and close at daily reset. Count occupants at '
               'boss death, excluding voluntary departures during the final dialogue. '
               'Preserve damage across aggro loss. Drop only orphaned entry tasks at login. '
               'No invented trap 101/102, loot or bonus.',
    'bandit': 'One local line, one junior per configured group, then the senior. '
              'Only server hits count. No simulated cross-server ownership or auction. '
              'The server-open date and rate_correct_mode rows are unavailable. Never use '
              'those record ids as numeric damage multipliers. Reward 7 has no reward_no.',
    'world': 'P7 normal world boss, reward and local purchase policy. Combat uses the P7 '
             'health pool; no third-party ranked matchmaking or historical events.',
}

SCHEMA = (PROJECT_ROOT / 'migrations' / '012_p11_guild_bandit_pve.sql').read_text()
GUILD_CALLS = {
    'rpc_guild_open_fuben': 1, 'rpc_start_guild_fuben': 2,
    'rpc_add_guild_fuben_join_no': 0, 'rpc_guild_guest_fuben_get_damage_info': 0,
}


def guest_point(tw):
    # HD/bin_table/index34#74. Never use the first arbitrary scene actor as the timed target.
    row = tw.get('guild_guest_fuben', 1)
    source = f"spaces.s{row['space_id']}.monster"
    (serial, point), = tw.rows[source].items()
    if (point['serial_id'] != serial or point['monster_no'] != row['boss_id']
            or point.get('is_loaded') != 1):
        raise TableError(source, serial, reason='guest_target_reference')
    return serial, point['position'], point['orientation']


def guest_template(tw, number):
    # HD/bin_table/index214#0. dps_reward contains mail IDs, not display_reward.
    template = tw.get('npc_emails', number)
    if template.get('id') != number or not template.get('reward_no_list'):
        raise TableError('npc_emails', number, reason='guest_mail_reference')
    for reward in template['reward_no_list']:
        tw.get('rewards', reward)
    return template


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


def _trial_candidates(world, scene):
    """Opening is guild-wide. The entry vote still checks the actual party and slots."""
    row = world.tw.rows['guild_fuben_data'].get(scene)
    if not row or row['level_limit'] > 129:
        return set()
    minimum = world.tw.get('scene_info', scene)['level_min']
    if level_cap.realm_cap(world.tw, world.app.config) < minimum:
        return set()
    return {pid for pid, p in guild.online(world).items()
            if not p.pending and p.travel and not p.combat.dead and not p.combat.in_battle
            and scene not in p.session.missing_maps and dmj.owner(p, 'base')['level'] >= minimum}


def _open(db, tw, cid, scene, week, candidates):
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
    # Recheck membership in the fee transaction. imp_guild:31,540 displays
    # text_msg[10408] (ERR_CREATE_SPACE_OF_TEAM_MEMBERS_LACK) on failure.
    minimum = tw.get('scene_info', scene)['team_min_num']
    if len(candidates.intersection(store.member_ids(db, gid))) < minimum:
        return 10408
    fee = row['open_fee']
    if not db.execute('UPDATE guild_assets SET found=found-? WHERE gid=? AND found>=?',
                      (fee, gid, fee)).rowcount:
        return 109283
    db.execute('INSERT INTO p11_pve_open VALUES(?,?,?)', (gid, week, scene))
    return 0


def _window(tw, no, now):
    from .p11_schedule import active_window
    window = active_window(tw, no, now)
    return tuple(map(int, window)) if window else None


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
                         attrs, innate, _attack(tw, proto, row), proto.get('death_remain_time', 8), None)
    actor = point.create(world.app)
    actor.body = TimedMonster(point, actor.body.position, actor.body.yaw, actor.body.attrs)
    return actor


def build(world, run, members, permit_info, option):
    run.guild, run.grade = permit_info
    tw = world.tw
    if run.mode == dmj.GUEST:
        guest = tw.get('guild_guest_fuben', 1)
        serial, xyz, yaw = guest_point(tw)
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
                template = guest_template(world.tw, ids[-1])
                dmj.letter(world, player, data, letters, key, template['title'], template['reward_no_list'],
                           template['id'], content=template['content'].format(int(score)),
                           sender_npc=template['sender_npc'])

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
            # Same lock order and caller check as guild.transact. Take the online
            # snapshot only after both waits: a member may have left meanwhile.
            async with player.lock:
                if not guild.present(world, player) or player.pending:
                    raise guild.GuildError(guild.NEED_REFRESH)
                now = manager.clock()
                code = await world.app.db.chat(store.atomic, _open, world.tw, player.session.char.id,
                                               scene, dmj.week_start(world.tw, now),
                                               _trial_candidates(world, scene))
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


JINLING_TASK, JINLING_PLAY, JINLING_SCENE = 9999, 28, 11000


def add_entrances(app, scenes, result):
    """play_index[28].npc_id is the permanent contact. TaskManager.get_inst_space_no:653
    instead resolves tasks[9999].task_entrance_npc_no -> npcs[409013].instance_id.
    A dynamic task NPC has a task pose, no invented scene serial.
    """
    tw = scenes.tw
    task = tw.get('tasks', JINLING_TASK)
    scene = task['task_npc_world']
    entry = task['task_entrance_npc_no']
    portal = tw.get('npcs', entry)
    if (task['parallel_universes'] != JINLING_SCENE or portal['instance_id'] != JINLING_SCENE
            or portal['button_1_function'] != 6 or portal['button_1_params'] != (JINLING_SCENE,)):
        raise TableError('tasks', JINLING_TASK, reason='jinling_portal')
    contact = tw.get('play_index', JINLING_PLAY)['npc_id']
    (point,) = (d for d in tw.rows[f'spaces.s{scene}.npc'].values()
                if d.get('npc_no') == contact and d.get('is_loaded') == 1)
    actors = result.setdefault(scene, {})
    for number, serial, xyz, yaw in (
            (contact, point['serial_id'], point['position'], point['orientation']),
            (entry, None, task['task_npc_pos'], task['task_npc_yaw'])):
        if any(a.template == number for a in actors.values()):
            continue
        entity = app.entity('Npc', new_id())
        data = {'No': number, 'base': {'GraphParameters': {}}}
        if serial is not None:
            data['serial_id'] = serial
        actors[entity.guid] = Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                                    Stationary(tuple(xyz), yaw), serial, number)


def story_view(data, tw):
    """Validate the dedicated repeatable entry before separating it from chapter history."""
    tasks = data.get(chapter.TASKS, {})
    owns = [(key, entry) for key, entry in chapter.instances(tasks) if entry.get('No') == JINLING_TASK]
    if not owns:
        return data
    tid, task = owns[0]
    if (len(owns) != 1 or not INSTANCE_ID.fullmatch(tid)
            or task != dict(ID=tid, No=JINLING_TASK, state=chapter.DOING)
            or data['base']['level'] < tw.get('scene_info', JINLING_SCENE)['level_min']):
        raise FieldError((chapter.TASKS, tid), 'invalid_jinling_task')
    return {**data, chapter.TASKS: {k: d for k, d in tasks.items()
                                    if k != tid and not (k == chapter.CURRENT and d == tid)}}


def jinling_members(manager, leader):
    """The roster and scene are checked twice, including just before admission."""
    from .visits import occupied
    tw, now = manager.world.tw, manager.clock()
    task, play = tw.get('tasks', JINLING_TASK), tw.get('play_index', JINLING_PLAY)
    scene, day = task['parallel_universes'], day_play.game_day(tw, now)
    info = tw.get('scene_info', scene)
    team = manager.world.teams.by_member.get(dmj._pid(leader))
    level = max(info['level_min'], play['open_level'], task['open_level'])
    if dmj.owner(leader, 'base')['level'] < level:
        return dmj.ERR_LEVEL, []
    if not team or team.leader != dmj._pid(leader) or len(team.slots) > 5:
        return dmj.ERR_TEAM, []
    members = [manager._player(pid) for pid in team.slots if pid]
    if not max(play['require_players'], info['team_min_num']) <= len(members) <= 5:
        return dmj.ERR_TEAM, []
    if day.isoweekday() not in (2, 5):  # play_index[28].gameplay_time
        return 10427, []
    portal = tw.get('npcs', task['task_entrance_npc_no'])
    # npc_normal_interaction_helper.reg_one_npc:56 defaults to MIN_NPC_DISTANCE=3.
    if (leader.actor.body.spaceno != task['task_npc_world']
            or math.dist(leader.actor.body.position, task['task_npc_pos']) >
            portal.get('resident_action_distance', 3)):
        return dmj.ERR_INVALID, []
    for member in members:
        if (not dmj.live(manager.world, member) or member.pending or member.combat.dead
                or not member.travel or member.combat.in_battle
                or manager.world.teams.by_member.get(dmj._pid(member)) is not team
                or tw.rows['scene_info'].get(member.actor.body.spaceno, {}).get('space_type') != 0):
            return dungeon.ERR_ENTER_SPACE_ONE_MEMBER_NOT_IN_WORLD, []
        if dmj.owner(member, 'base')['level'] < level:
            return dungeon.ERR_ENTER_SPACE_OF_MEMBER_LEVEL_LIMIT, []
        if scene in member.session.missing_maps:
            return 108700, []
        if (dmj._pid(member) in manager.by_pid or dmj._pid(member) in manager.pending
                or occupied(manager.world, member, manager)
                or manager.world.visits.is_dungeon(member.actor.body.spaceno)
                or any(item['No'] == JINLING_TASK for _, item in
                       chapter.instances(dmj.owner(member, chapter.TASKS)))):
            return dmj.ERR_SWITCH, []
        today = dmj.owner(member, day_play.DAY_PLAY)
        if day_play.game_day(tw, today['refresh_time']) >= day and (
                today['play_times'].get(JINLING_PLAY, 0) >= min(info['daily_times'], play['daily_max'])):
            return 10419, []
    return 0, members


async def enter_jinling(manager, player, control):
    if control:
        return await manager._error(player, JINLING_SCENE, dmj.ERR_INVALID)
    code, members = jinling_members(manager, player)
    if code:
        return await manager._error(player, JINLING_SCENE, code)
    team = manager.world.teams.by_member[dmj._pid(player)]
    await manager._ask(dmj.Vote(dmj.JINLING, JINLING_SCENE, 0, team.leader, team.tid, tuple(members), 0))


def _jinling_rows(tw, suffix):
    return tw.rows[f'spaces.s{JINLING_SCENE}.{suffix}']


@dataclass
class Jinling(dungeon_flow.EventEngine):
    """A scene-specific adapter. Event numbers here are serials, not event types.

    TW spaces.s11000.event: 1 -> 2 -> (7, 8) -> 6 -> 3 -> 100 -> 101.
    monster[999].trigger_hp_percent -> event 4 -> (5, 202). Five of nine
    hiding places must die before the boss can be targeted again. Events
    201/1001/1002 have no connected trigger in the locked rows.
    """
    task_id: str = field(default_factory=lambda: new_id().hex())
    alive: dict = field(default_factory=dict)
    first: dict = field(default_factory=dict)
    eligible: set = field(default_factory=set)
    caches: list = field(default_factory=list)
    quest: int = 0
    ready: bool = False
    dirty: bool = False
    hp_checkpoint: float | None = None
    shown: dict = field(default_factory=dict)
    io: asyncio.Lock = field(default_factory=asyncio.Lock)
    writer: asyncio.Lock = field(default_factory=asyncio.Lock)

    def _release(self, world, run, serial, health=None):
        point = _jinling_rows(world.tw, 'monster')[serial]
        if serial in self.alive or serial in self.killed:
            return
        mob = dungeon.dungeon_point(world.tw, run.scene, serial, point['monster_no'], run.level)
        mob = replace(mob, watch=bool(mob.attack))
        actor = mob.create(world.app)
        actor.body = TimedMonster(mob, actor.body.position, actor.body.yaw, actor.body.attrs)
        if health is not None:
            if not 0 < health <= actor.body.attrs['HP_MAX']:
                raise TableError('spaces.s11000.monster', serial, reason='checkpoint_health')
            actor.body.attrs['HP'] = health
            actor.body.publish(actor)
        self.alive[serial] = actor.body.attrs['HP']
        run.add(actor)

    def _bind(self, tw):
        """The boss kill leads to OVER. Its HP edge releases a random
        subset whose kill gate leads back to the same boss objective.
        Bind placement and event serials from the same graph on restart.
        """
        events, monsters = _jinling_rows(tw, 'event'), _jinling_rows(tw, 'monster')
        super().__init__(JINLING_SCENE, events, monsters)
        chains = []
        for gate, wait in events.items():
            if wait['No'] != dungeon_flow.WAIT_KILL or len(wait['monsters_id_detected']) != 1:
                continue
            serial, = wait['monsters_id_detected']
            for end in wait.get('next_event', ()):
                if events.get(end, {}).get('No') != dungeon_flow.OVER:
                    continue
                for release in monsters[serial].get('events_triggered_by_hp', ()):
                    hidden = events[release]
                    for nxt in hidden.get('next_event', ()):
                        check = events[nxt]
                        if (hidden['No'] == dungeon_flow.RELEASE and check['No'] == dungeon_flow.WAIT_KILL
                                and gate in check.get('next_event', ())
                                and check['monsters_id_detected'] == hidden['monster_id_released']
                                and check['number_killed'] == hidden.get('monster_random_release_count')):
                            chains.append((serial, release, nxt, gate, end))
        if len(chains) != 1:
            raise TableError('spaces.s11000.event', reason='invalid_pingdao_chain')
        self.boss, self.hide, self.reveal, self.defeat, self.finish = chains[0]
        return monsters[self.boss]['monster_no']

    def build(self, manager, run, members):
        tw = manager.world.tw
        average = sum(dmj.owner(p, 'base')['level'] for p in members) / len(members)
        run.level = dungeon.clamp_monster_level(average, run.row['monster_level_min_max'])
        run.bosses = (self._bind(tw),)
        for serial, row in self.monsters.items():
            if row.get('is_loaded') == 1:
                self._release(manager.world, run, serial)
        today = day_play.game_day(tw, run.started)
        midnight = datetime(today.year, today.month, today.day, tzinfo=day_play.TZ) + timedelta(days=1)
        h, m, s = tw.get('refresh_config', 1)['default_refresh_time']
        reset = int(midnight.replace(hour=h, minute=m, second=s).timestamp())
        run.deadline = min(run.deadline, reset)
        self.schedule_start(manager, run.started)
        self.run_due(manager, run, run.started)

    @property
    def wait(self):
        # The HP-triggered hiding phase temporarily supersedes the boss
        # objective on the panel. Both gates remain armed in the engine.
        return next(reversed(self.armed), 0)

    @property
    def events_due(self):
        return {serial: due for due, _, serial in self.scheduled}

    def _validate(self, manager, number, row, kind):
        return kind == 17 or super()._validate(manager, number, row, kind)  # prologue

    def _station(self, manager, run, serial):
        self._release(manager.world, run, serial)

    def _release_points(self, manager, row):
        points = super()._release_points(manager, row)
        if 'monster_random_release_count' in row:
            self.caches = manager.rng.sample(list(points), row['monster_random_release_count'])
            return self.caches
        return points

    def _after_event(self, manager, run, number, row, now):
        self.dirty = True
        if 'is_quest_updated' in row:
            self.quest = _jinling_rows(manager.world.tw, 'quest')[row['is_quest_updated']]['serial_id']
        if row['No'] == dungeon_flow.OVER:
            if (self.armed or self.blocked or self.defeat not in self.fired
                    or self.reveal not in self.fired or self.boss not in self.killed):
                raise ValueError('unearned Jinling completion')
            run.phase, run.cleared_at = dmj.PASS, int(now)
            run.duration = max(1, run.cleared_at - run.started)
            self.eligible.difference_update(run.settled, run.departed)
        if number == self.defeat:
            # Persist attendance before the dialogue delay, even across restart.
            self.eligible = {pid for pid in run.homes if pid not in run.settled
                             and (p := manager._player(pid)) and not p.pending
                             and manager.instance_for_player(p) is run}

    def hidden(self, actor):
        return (actor.placement == self.boss and self.hide in self.fired
                and (self.reveal not in self.fired or self.reveal in self.armed))

    def targetable(self, actor):
        return bool(self.ready and actor.placement in self.alive and not self.hidden(actor)
                    and actor.body.died is None and not actor.body.retired)

    def trigger_hp(self, tw, actor):
        row = _jinling_rows(tw, 'monster')[actor.placement]
        (limit, _), = self.health_edges(row, actor.body.attrs['HP_MAX'])
        return limit

    def death(self, manager, run, actor):
        serial = actor.placement
        if (serial not in self.alive or self.hidden(actor) or run.monsters.get(actor.guid) is not actor
                or actor.body.died is None or actor.body.attrs['HP'] != 0 or not self.ready
                or serial == self.boss and self.reveal not in self.fired):
            return
        self.alive.pop(serial)
        self.killed.add(serial)
        self.dirty = True
        if self.wait:
            self.run_due(manager, run, manager.clock(), deadline=run.deadline, replay=True)

    def advance(self, manager, run, now):
        if not self.ready:
            run.phase, self.dirty = dmj.FAIL, True
            return
        self.run_due(manager, run, now, deadline=run.deadline, replay=True)
        if run.phase == dmj.START and now >= run.deadline:
            run.phase, self.dirty = dmj.FAIL, True

    def targets(self, tw):
        progress = {}
        if not self.wait:
            return progress
        row = _jinling_rows(tw, 'event')[self.wait]
        points = self.caches if self.wait == self.reveal else row['monsters_id_detected']
        for serial in points:
            mob = _jinling_rows(tw, 'monster')[serial]['monster_no']
            current = progress.setdefault(mob, [0, 0])
            current[0] += int(serial in self.killed)
            current[1] += 1
        return progress

    def panel(self, world, run):
        """TW mini_task_panel/ui_handler/{title,desc}_handler/dungeon.py:14/12
        and dungeon_leave_back.py:1323 read avatar.space_data.fuben_info.
        Reuse DungeonFlow's wire projection only; never run a second scheduler.
        """
        view = SimpleNamespace(spaceno=run.scene, boss_numbers=run.bosses, avg_level=run.level,
                               entrance=run.row['entrance'], orientation=run.row['orientation'])
        projection = dungeon_flow.DungeonFlow.for_instance(world, view)
        projection.quest = self.quest
        projection.monster_target = self.targets(world.tw)
        return projection, view

    async def clear_panel_locked(self, world, run, player):
        if dmj._pid(player) not in self.shown:
            return
        projection, _ = self.panel(world, run)
        await dungeon_flow._send_ops(world, player, projection.clear_ops())
        self.shown.pop(dmj._pid(player), None)

    async def display(self, manager, run, player):
        """dungeon_flow set_space_data contracts. A reconnect receives the live quest once."""
        if (player.pending or manager.instance_for_player(player) is not run or run.phase == dmj.FAIL):
            return
        pid = dmj._pid(player)
        old = self.shown.get(pid)
        token = (player.actor.guid, player.view.epoch, self.quest, len(self.killed), len(self.fired))
        if old == token:
            return
        mask = old[4] if old and old[:2] == token[:2] else 0
        events = _jinling_rows(manager.world.tw, 'event')
        if not mask:
            projection, view = self.panel(manager.world, run)
            ops = projection.snapshot_ops(view, run.started)
        else:
            ops = [('space', 'quest_no', self.quest),
                   ('space', 'monster_target', self.targets(manager.world.tw))]
        for serial in self.fired_order[mask:]:
            if events[serial]['No'] in (dungeon_flow.DIALOG, dungeon_flow.OVER, 17):
                ops.append(('space', f'space_events_{serial}', serial))
        async with player.lock:
            if player.pending or manager.instance_for_player(player) is not run:
                return
            await dungeon_flow._send_ops(manager.world, player, ops)
            self.shown[pid] = token

    def pack(self, run):
        def encode(keys):
            return sorted(pid.hex() for pid in keys)

        return json.dumps(dict(
            scene=run.scene, level=run.level, sid=run.space_id.hex(), leader=run.leader.hex(),
            team=run.team_id.hex(), homes={k.hex(): v for k, v in run.homes.items()},
            started=run.started, deadline=run.deadline, phase=run.phase, cleared_at=run.cleared_at,
            departed=encode(run.departed), settled=encode(run.settled), eligible=encode(self.eligible),
            task_id=self.task_id, ready=self.ready, alive=self.alive, killed=sorted(self.killed),
            wait=self.wait, quest=self.quest, fired=[n for n in self.fired_order if n not in self.armed],
            armed=list(self.armed),
            due=self.events_due, first=self.first,
            caches=self.caches), separators=(',', ':'))

    @classmethod
    def unpack(cls, world, payload):
        data = json.loads(payload)
        if data['scene'] != JINLING_SCENE:
            raise ValueError('invalid Jinling scene')
        state = cls(task_id=data['task_id'], ready=data['ready'], quest=data['quest'],
                    caches=data['caches'], eligible=set(map(bytes.fromhex, data['eligible'])),
                    first={int(k): v for k, v in data['first'].items()})
        boss_no = state._bind(world.tw)
        state.killed.update(data['killed'])
        state.fired_order.extend(data['fired'])
        state.fired.update(data['fired'])
        # Earlier checkpoints stored only the current panel gate. Its
        # successor re-arms the boss wait when the hiding phase finishes.
        for serial in data.get('armed', [data['wait']] if data['wait'] else []):
            state.armed[serial] = state.events[serial]
            if serial not in state.fired:
                state.fired.add(serial)
                state.fired_order.append(serial)
        for key, due in data['due'].items():
            state._schedule(int(key), due)
        homes = {bytes.fromhex(k): (scene, tuple(pos), yaw)
                 for k, (scene, pos, yaw) in data['homes'].items()}
        rule = world.tw.get('scene_info', JINLING_SCENE)
        run = dmj.Run(dmj.JINLING, data['level'], 0, JINLING_SCENE, bytes.fromhex(data['sid']),
                      bytes.fromhex(data['team']), bytes.fromhex(data['leader']), homes,
                      data['started'], data['deadline'], (boss_no,), rule, phase=data['phase'],
                      cleared_at=data['cleared_at'], departed=set(map(bytes.fromhex, data['departed'])),
                      settled=set(map(bytes.fromhex, data['settled'])), jinling=state)
        for serial, hp in data['alive'].items():
            state._release(world, run, int(serial), hp)
        return run

    async def persist(self, world, run):
        """Honour newer mutations while the SQLite worker is saving a prior state."""
        async with self.io:
            async with self.writer:
                pass  # A periodic snapshot may still be in flight.
            await self.flush_locked(world, run)

    async def flush_locked(self, world, run):
        while self.dirty or self.hp_checkpoint is not None:
            self.dirty = False
            self.hp_checkpoint = None
            done = len(run.departed) == len(run.homes)
            record = None if done else self.pack(run)
            try:
                async with self.writer:
                    with combat.measure_phase('commit_ms'):
                        await world.app.db.chat(store.atomic, _save_jinling, run.space_id, record)
            except BaseException:
                self.dirty = True
                raise


def _save_jinling(db, sid, record):
    key = 'jlpd:' + sid.hex()
    if record is None:
        db.execute('DELETE FROM p11_pve_shared WHERE kind=?', (key,))
    else:
        db.execute('INSERT OR REPLACE INTO p11_pve_shared(kind,payload) VALUES(?,?)', (key, record))


async def restore_jinling(manager):
    if manager.jinling_loaded:
        return
    world = manager.world
    rows = await world.app.db.chat(lambda db: db.execute(
        "SELECT payload FROM p11_pve_shared WHERE kind LIKE 'jlpd:%'").fetchall())
    for (record,) in rows:
        run = Jinling.unpack(world, record)
        active = set(run.homes) - run.departed
        if run.space_id not in manager.runs and not any(pid in manager.by_pid for pid in active):
            manager.runs[run.space_id] = run
            manager.by_pid.update(dict.fromkeys(active, run))
    manager.jinling_loaded = True


async def reconcile_jinling(manager, player):
    """Only an owned checkpoint can keep a live entry across sessions."""
    run = manager.by_pid.get(dmj._pid(player))
    active = run.jinling.task_id if run and run.jinling else None
    tasks = dmj.owner(player, chapter.TASKS)
    if active and active not in tasks and run.phase == dmj.START:
        # Exit may have committed just before the departure checkpoint failed.
        run.settled.add(dmj._pid(player))
        await manager._leave(run, player)
    stale = [tid for tid, entry in chapter.instances(tasks)
             if tid != active and entry.get('No') == JINLING_TASK]
    if not stale:
        return

    def discard(data, letters):
        for tid in stale:
            entries = data[chapter.TASKS]
            if entries.get(tid, {}).get('No') == JINLING_TASK:
                del entries[tid]
                if entries.get(chapter.CURRENT) == tid:
                    del entries[chapter.CURRENT]

    async with player.lock:
        if dmj.live(manager.world, player):
            await dmj.commit(manager.world, player, f'jlpd-orphan:{stale[0]}', discard)
            if not player.pending:
                for tid in stale:
                    await dmj.send(player, 'task_event_from_server', tid, {'task_no': JINLING_TASK},
                                   chapter.DELETE, [])


def limit_health(world, player, actor, health):
    """battle_hits._strike before the award transaction. Never skip the HP trigger on a lethal hit."""
    if actor.body.point.scene != JINLING_SCENE:
        return health
    manager = getattr(world, 'p11_pve', None)
    run = manager.instance_for_player(player) if manager else None
    if (run and run.jinling and actor.placement == run.jinling.boss
            and run.monsters.get(actor.guid) is actor and run.jinling.hide not in run.jinling.fired
            and run.phase == dmj.START):
        return max(health, run.jinling.trigger_hp(world.tw, actor))
    return health


async def _jinling_hit(manager, run, player, actor, amount):
    state = run.jinling
    async with state.io:
        await _commit_jinling_hit(manager, run, player, actor, amount)


async def _commit_jinling_hit(manager, run, player, actor, amount):
    state, world, serial = run.jinling, manager.world, actor.placement
    if (run.phase != dmj.START or run.monsters.get(actor.guid) is not actor or not state.ready
            or serial not in state.alive or state.hidden(actor) or player.pending
            or manager.clock() >= run.deadline):
        return
    hp = actor.body.attrs['HP']
    previous = state.alive[serial]
    if not 0 < previous - hp <= amount:
        return
    is_boss = actor.template in run.bosses
    first_hit = is_boss and serial not in state.first
    threshold = _jinling_rows(world.tw, 'monster')[serial].get('events_triggered_by_hp') if is_boss else None
    phase_change = threshold and threshold[0] not in state.fired and hp <= state.trigger_hp(world.tw, actor)
    if hp and not first_hit and not phase_change:
        state.alive[serial] = hp
        if state.hp_checkpoint is None:
            state.hp_checkpoint = manager.clock() + getattr(world.app.config, 'save_interval', 0)
        return
    # First-hit team ownership, phase transitions and kills must survive restart.
    before = state.pack(run)
    was_dirty, pending = state.dirty, state.hp_checkpoint
    if first_hit:
        state.first[serial] = _lookup_first(world, player, run)
    if hp > 0:
        state.alive[serial] = hp
        if phase_change:
            now = manager.clock()
            state.trigger_health(state.monsters[serial], hp, actor.body.attrs['HP_MAX'], now)
            state.run_due(manager, run, now, deadline=run.deadline, replay=True)
            actor.body.target = b''
            actor.body.hate.clear()
            actor.body.publish(actor)
        state.dirty = True
    elif actor.body.died is not None:
        state.death(manager, run, actor)
    # On engines that set body.died after this hook, notify_monster_dead and
    # the next manager tick persist the death, never a speculative zero-HP kill.
    try:
        await state.flush_locked(world, run)
    except Exception:
        # Roll back phase, random releases and first-hit ownership together.
        # New actor identities invalidate any in-flight packets of the failed wave.
        saved = Jinling.unpack(world, before)
        saved.jinling.io, saved.jinling.writer = state.io, state.writer
        saved.jinling.dirty = was_dirty
        saved.jinling.hp_checkpoint = pending
        state.__dict__.update(vars(saved.jinling))
        run.monsters = saved.monsters
        actor.body.attrs['HP'] = previous
        actor.body.died = None
        actor.body.publish(actor)
        raise


async def step_jinling(manager, run, players, now):
    state = run.jinling
    record = None
    async with state.io:
        if run.phase == dmj.START:
            state.advance(manager, run, now)
            if (run.phase == dmj.START and players and len(players) == len(run.homes) - len(run.departed)
                    and all(p.combat.dead for p in players)):
                run.phase, state.dirty = dmj.FAIL, True
        if state.dirty:
            await state.flush_locked(manager.world, run)
        elif state.hp_checkpoint is not None and now >= state.hp_checkpoint:
            record = state.pack(run)
            state.hp_checkpoint = None
    if record is not None:
        # Serialize writes, not strikes. A hit while saving arms a new deadline.
        try:
            async with state.writer:
                await manager.world.app.db.chat(store.atomic, _save_jinling, run.space_id, record)
        except BaseException:
            state.hp_checkpoint = 0
            raise
    for player in players:
        await state.display(manager, run, player)
    if run.phase != dmj.START:
        for player in players:
            await manager._finish(run, player)
            await manager._leave(run, player)


async def settle_jinling(world, run, player):
    """One idempotent operation for task removal, completion and any verified pack.

    Task 9999 uses rewards[10012]. TW has no fixed_stuff, random_stuff_list,
    currency or extra_reward_list here. Do not issue a blank mail or turn
    play_index[28].gameplay_reward preview items into guaranteed drops.
    """
    state, pid = run.jinling, dmj._pid(player)
    task = world.tw.get('tasks', JINLING_TASK)
    tid = state.task_id
    period = 'jlpd:' + run.space_id.hex()
    success = (run.phase == dmj.PASS and pid in state.eligible and state.finish in state.fired
               and task['is_instance_over_as_complete'] and task['reward_players_inside_the_instance'])
    expected = dict(ID=tid, No=JINLING_TASK, state=chapter.DOING)
    if dmj.owner(player, chapter.TASKS).get(tid) != expected:
        return

    def settle(data, letters):
        tasks = data[chapter.TASKS]
        if tasks.get(tid) != expected:
            raise FieldError((chapter.TASKS, tid), 'stale_jinling_task')
        del tasks[tid]
        if tasks.get(chapter.CURRENT) == tid:
            del tasks[chapter.CURRENT]
        if success:
            day_play.credit(data, world.tw, JINLING_PLAY, run.cleared_at)
            number = task['reward_table_no']
            row = world.tw.get('rewards', number)
            if any(row.get(k) for k in ('fixed_stuff', 'random_stuff_list', 'extra_reward_list',
                                        'silver', 'gold', 'exp')):
                dmj.letter(world, player, data, letters, period, task['task_name'], (number,))

    def save(db, cid, saved):
        if success:
            db.execute('INSERT INTO p11_pve_completion(pid,period,play,stamp,credited) VALUES(?,?,?,?,1)',
                       (cid, period, JINLING_PLAY, run.cleared_at))

    await dmj.commit(world, player, period, settle, extra=save)
    if not player.pending and dmj.live(world, player):
        if success:
            await chapter._announce(player, world.tw, tid, JINLING_TASK, chapter.DELETE)
        else:
            await dmj.send(player, 'task_event_from_server', tid, {'task_no': JINLING_TASK}, chapter.DELETE, [])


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


def _lookup_first(world, player, run=None):
    pid = dmj._pid(player)
    if run is not None:
        # Private roster survives a process restart even if the lobby team does not.
        ids = set(run.homes) - run.departed
        leader = run.leader
    else:
        team = world.teams.by_member.get(pid)
        ids = {p for p in team.slots if p} if team else {pid}
        leader = team.leader if team else pid
    result = {}
    for p in world.players.values():
        member = dmj._pid(p)
        if (member not in ids or not dmj.live(world, p) or p.pending
                or p.actor.body.spaceno != player.actor.body.spaceno
                or getattr(p, 'space_id', None) != getattr(player, 'space_id', None)):
            continue
        base, attr = dmj.owner(p, 'base'), dmj.owner(p, 'attr')
        result[member.hex()] = dict(school=base['school'], level=base['level'], nickname=base['nickname'],
                                    is_leader=member == leader,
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
        self.writer = asyncio.Lock()
        self.loaded = False
        self.actors, self.first = {}, {}
        self._next_claim = 0
        self.hp_checkpoint = None

    async def _checkpoint_locked(self):
        # While this lock is held no other hit can advance the dealer totals.
        # Keep failed periodic or phase snapshots pending for the next refresh.
        self.hp_checkpoint = 0
        async with self.writer:
            await self.world.app.db.chat(store.atomic, _store_shared, self._snapshot(), [], [])
        self.hp_checkpoint = None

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
        snapshot = None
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
                await self._checkpoint_locked()
            elif self.hp_checkpoint is not None and self.clock() >= self.hp_checkpoint:
                snapshot = self._snapshot()
                self.hp_checkpoint = None
        if snapshot is not None:
            try:
                async with self.writer:
                    await self.world.app.db.chat(store.atomic, _store_shared, snapshot, [], [])
            except BaseException:
                self.hp_checkpoint = 0
                raise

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
            async with self.writer:
                pass  # Wait for a pending timer write before detaching the room.
            if self.hp_checkpoint is not None:
                await self._checkpoint_locked()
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
            cid = player.session.char.id
            if loss < prior:
                if key not in self.first:
                    self.first[key] = _lookup_first(world, player)
                if world_event:
                    w.record_hit(player, loss)
                else:
                    b.record_damage(actor.template, cid, dmj.owner(player, 'base')['nickname'],
                                    loss, boss._guild(player))
                if self.hp_checkpoint is None:
                    self.hp_checkpoint = self.clock() + getattr(world.app.config, 'save_interval', 0)
                return
            before = self._snapshot()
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
                async with self.writer:
                    with combat.measure_phase('commit_ms'):
                        await world.app.db.chat(store.atomic, _store_shared, self._snapshot(), letters, events)
                self.hp_checkpoint = None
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
            # A cancelled bid reloads this shared row. Include any unrelated
            # pending bandit health before opening the auction transaction.
            if self.hp_checkpoint is not None:
                await self._checkpoint_locked()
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
                async with self.writer:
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
        return bool(run and not run.opening and not player.pending and run.phase == dmj.START
                    and run.monsters.get(actor.guid) is actor and actor.body.died is None
                    and manager.clock() <= run.deadline
                    and (not run.jinling or manager.clock() < run.deadline and run.jinling.targetable(actor))
                    and (run.mode != dmj.GUEST or manager.clock() < run.deadline)
                    and (run.mode not in dmj.WEEKLY_ROOMS
                         or dmj.week_start(world.tw, manager.clock()) <= run.started))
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
    if run and run.jinling:
        return await _jinling_hit(manager, run, player, actor, amount)
    # battle_hits._strike sets body.died before this post-commit hook. The
    # pre-strike can_hit would therefore discard the final hit. Count the
    # unrecorded HP change on this exact target, bounded by the server strike.
    if (run and run.mode == dmj.GUEST and not run.opening and not player.pending
            and run.phase == dmj.START and manager.clock() < run.deadline
            and run.monsters.get(actor.guid) is actor and actor.template in run.bosses
            and not actor.body.retired):
        total = sum(x['hit'] for x in run.damage.values())
        hp, maximum = actor.body.attrs['HP'], actor.body.attrs['HP_MAX']
        loss = maximum - hp - total
        if 0 <= hp <= maximum and (actor.body.died is None or hp == 0) and 0 < loss <= amount:
            run.damage[dmj._pid(player)]['hit'] += loss


def record_support(world, player, *, heal=0, bear=0):
    manager = getattr(world, 'p11_pve', None)
    run = manager.instance_for_player(player) if manager else None
    if (run and run.mode == dmj.GUEST and not run.opening and not player.pending
            and run.phase == dmj.START and manager.clock() < run.deadline):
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
        run = instances.instance_for_player(player)
        if run and run.jinling:
            for actor in run.monsters.values():
                if (actor.entity.wire_id == eid and actor.placement in run.jinling.first
                        and can_hit(world, player, actor) and actor.guid in player.view.members
                        and player.view.members[actor.guid].actor is actor):
                    info = {bytes.fromhex(pid): dict(d, entity_id=bytes.fromhex(pid))
                            for pid, d in run.jinling.first[actor.placement].items()}
                    return await dmj.send(player, 'rpc_combat_get_boss_first_hit_info', eid, info)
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
