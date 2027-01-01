"""TW 63.1.1.79 入梦试剑 and 及锋之试. server-only draft.

Evidence before implementation
* npc_func.open_dmj:887 and scene_info: 109+, 1..5 local team members (also
  supports five), not a raid. team_service:524..603 computes selectable floors.
  damijing_entrance:266..466, imp_team:63..72 and imp_space:229 use the
  selection notifications, votes[vote_id] and rpc_fuben_vote_result.
* damijing_single_entrance:193,297..338: no team, week_max_entry, selectable
  floors. trial_single_consts.single_trial_sys_id:121 maps tier*10000+floor to
  dmj_sysd_id; scene_info.level_min=109, monster_lvl/scene.level=160.
* trial/TrialProp:36, trial_single/TrialSingleProp:45..73 supply caps and max
  records. damijing[_single]_continue:79/160 zip mijing_easy_finish_time and
  easy_bonus. dmj[_single]_handler:44/33, *_count_down and *_finish read
  trial_state, trial_state_time, trial_finish_duration, pre_level and envs.
* imp_trial:13..18, imp_trial_single:26, trial_single_consts:59..121,
  damijing_single_main:880..998 and rank_damijing_service:82 define the event
  envelopes and the 1-based personal rank. damijing_finish:134 uses zero-based
  team and school ranks. day_play credits only a server-confirmed finish.
* dmj_single_handler:33–58 opens the no-reward result on a trial_state
  change to TRIAL_FAILED_WITHOUT_SUCCEED only when pre_level != 0.
  damijing_single_finish:52–84 reads the authoritative previous clear on
  rpc_trial_single_cur_level_back. Lines 180–200 hide Label_leave_time.
  _init_left_timer:365–370 sends rpc_dmj_single_failed C2S, never S2C.
* imp_single_dmj_skill:11, dmj_s_consts, damijing_single_skill:287..411,
  dmj_single_skills:43..60 and util.get_money_by_type:269: cost_1, accum_cost,
  reset_fee, base.festival_coins[1126] (money_consts.TYPE_LIMIT_FESTIVAL_COIN).
* damijing_single_main:769..859 reads exactly two pre_week_max_rank entries
  and decodes each nonempty entry as [tier, floor, rank]. Lines 880..998 also
  hide manual promotions to the final tier and demotions from it.
* trial_level, dmj_single_level, dmj_single_duanwei: direct reward ids. The
  week_reward values of dmj[_single]_week_reward are display email ids, not
  reward ids (npc_emails 1346,2729 vs 1345,2713). Never pay previews twice.
* TW HD/bin_table index + MTableReader/MHexData and pyc scan: trial_level[1]
  boss/minion/summon_rate=51001/52001/53001, dmj_single_level[1].gameplay_rate
  =(53568,). The solo tier and school also name modes. No indexed coefficient
  rows or client consumer resolves them to formula_monster MO_X4_* inputs.
* monster/skills.py:64..70 prefers monsters.skill_list to prototype.posi_skill.
  81073,81079,70375..70377 have ai_SM and direct hits in those lists. Keep
  monsters._attack's validated selection. The server FSM scripts are absent.
"""
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import math
import random
import sqlite3
import time

from hjyy.protocol.entity_id import new_id
from hjyy.storage import guild as store
from hjyy.sync.p11_dmj_pve import ROSTER, SKILLS, SOLO, TEAM
from hjyy.sync.schema import View
from . import battle_effects as buffs, battle_math, day_play, dungeon, level_cap, mail, welfare
from .consumables import roll_reward
from .monsters import MonsterPoint, Stationary, _attack, expire_corpses, instances_visible
from .movement import MoveError, movement_delivery
from .piaomiaolu import announce_mail, post_mail
from .tables import TableError

SERVER_DRAFT_POLICY = {
    'scope': 'Trial and guild encounters and outstanding votes remain in process. SQLite keeps '
             'Jinling rooms, clears, skill purchases, reward counts and weekly entitlements. '
             'Rankings are local.',
    'admission': 'Hold a charged entry until the party is transferred. Failed transitions return '
                 'members still in the previous private room to their original map. Close guild '
                 'trials and expire outstanding weekly votes at the Monday reset.',
    'restart': 'While a solo chain is unsettled keep its original entry charge in SQLite. '
               'If the room is lost, return that entry once in its original week. Retain '
               'committed best scores. Do not infer a reward choice or mail an extra prize.',
    'round': 'One entry per initial admission. A chain uses at most one reward count on exit. '
             'One draw per compatible affix pool. Standard monster combat, not full boss scripts.',
    'minions': 'A zero navipoint (schools 2 and 5) resolves to minion_born_center in the same '
               'wave. No unverified scatter through walls. A trial entry may contain 1..5 players '
               'as confirmed by npc_func.open_dmj:887. Only random_scenes placements are supported.',
    'rates': 'MO_X4 defaults as in battle_math. Unlocked rate mode ids are not multipliers. '
             'Affix buff fields run only where supported by battle_effects.',
    'week': 'Chains stop at Monday refresh. First login/action or active tick after game-week rollover mails the real best '
            'clear, never the carried selection floor. No speculative cross-server awards.',
    'rank': 'Initial tier by current XIUWEI (minimum band for zero), rank by local tier/school. '
            'Top-tier regional reservations and unverified demotion timers are not simulated.',
    'mail': 'Send known fixed/random items and explicit currencies by transactional mail. '
            'Event, follower, leader-only random character pools and missing curves excluded.',
}

START, PASS = 'trial_start', 'trial_succeed'
GIVEUP, MAX_PASS = 'trial_giveup', 'trial_succeed_with_max_level'
FAIL, PARTIAL = 'trial_failed_without_succeed', 'trial_failed_with_succeed'
GUILD, GUEST, JINLING = 'guild_fuben', 'guild_guest_fuben', 'jinling_pingdao'
TRIALS = (TEAM, SOLO)
WEEKLY_ROOMS = TRIALS + (GUILD,)
PARAMS = {TEAM: 'trial_param', SOLO: 'dmj_single_param'}
ERR_INVALID, ERR_TEAM, ERR_LEVEL = (dungeon.ERR_ENTER_SPACE_OF_INVALID_SPACENO,
                                    dungeon.ERR_ENTER_SPACE_OF_NOT_IN_TEAM,
                                    dungeon.ERR_ENTER_SPACE_OF_SELF_LEVEL_LIMIT)
ERR_SWITCH = dungeon.ERR_ENTER_SPACE_OF_SWITCH_IN_TWO_FUBEN


def week_start(tw, now):
    day = day_play.game_day(tw, now)
    monday = day - timedelta(days=day.weekday())
    h, m, s = tw.get('refresh_config', 1)['default_refresh_time']
    return int(datetime(monday.year, monday.month, monday.day, h, m, s, tzinfo=day_play.TZ).timestamp())


def floor_row(tw, mode, tier, level):
    if type(level) is not int or level <= 0:
        return None
    if mode == TEAM:
        return tw.rows['trial_level'].get(level)
    key = tw.rows['dmj_single_level_rule'].get(tier * 10000 + level)
    row = tw.rows['dmj_single_level'].get(key['dmj_sysd_id']) if key else None
    return row if row and tier in row['duanwei_lv'] and row['level'] == level else None


def floor_cap(tw, mode, tier, now):
    if mode == SOLO and tier < 12:
        return 100
    params = tw.get(PARAMS[mode], 1)
    result = params.get('team_baodi_level', 60)
    for level, stamp in zip(params['max_level'], params['max_level_time']):
        if now <= datetime(*stamp, tzinfo=day_play.TZ).timestamp():
            break
        result = level
    return result


def step_limit(row, duration):
    for seconds, bonus in zip(row['mijing_easy_finish_time'], row['easy_bonus']):
        if duration <= seconds:
            return bonus
    return 0


def solo_closed(tw, now):
    local = datetime.fromtimestamp(now, day_play.TZ)
    hour = local.hour + local.minute / 60 + local.second / 3600
    return any(local.isoweekday() == day and begin <= hour < end
               for day, begin, end in tw.get('dmj_single_param', 1)['close_time'])


def solo_limit(tw, root, now):
    tier, history = root['duanwei'], root['trial_max_level_data']
    top = max((k for k, levels in history.items() if levels), default=0)
    param = tw.get('dmj_single_param', 1)
    cap = floor_cap(tw, SOLO, tier, now)
    if (top >= tier + param['up_level_2'] or
            top > tier and max(history[top]) >= param['up_level_1']):
        return cap
    return min(cap, max(1, root['trial_week_max_level']))


def team_limit(roster, leader):
    weekly = roster['trial_week_max_level']
    leader_level = weekly[leader]
    if leader_level < 60:
        return max(1, min(60, max(weekly.values())))
    return min(leader_level, max(60, min(roster['trial_history_max_level'].values())))


def choose_tier(tw, power):
    for no, row in tw.rows['dmj_single_duanwei'].items():
        if 'ini_xiuwei' in row and row['ini_xiuwei'][0] <= max(1, power) <= row['ini_xiuwei'][1]:
            return no
    return 0


def tier_error(tw, root, school, rank, total, up):
    """trial_single_consts.can_change_duanwei:81; rank 1 is the first place."""
    tier = root['duanwei']
    row = tw.rows['dmj_single_duanwei'].get(tier)
    if not row or type(up) is not bool:
        return 104364
    last = len(tw.rows['dmj_single_duanwei'])
    if not up:
        if tier == 1 or tier == last:
            return 104366
        return 104369 if rank < (1 - row.get('next_lv_down_per', 0)) * total else 0
    if tier >= last - 1:
        return 104367
    levels = root['trial_max_level_data'].get(tier, {})
    condition = row.get(f'next_lv_condition_{school}')
    if rank <= 0 or not levels or not condition:
        return 104368
    score = max(levels) * 10000 - levels[max(levels)]
    if score < condition[0] * 10000 - condition[1]:
        return 104368
    if (rank <= math.ceil(row.get('next_lv_up_per', 0) * total)
            or score >= (row.get('next_lv_all', 100) - 1) * 10000):
        return 0
    return 104368


def skill_effect(tw, scene, skills, school, main):
    """Pure cooldown delta and buffs on cast, restricted to the correct solo school."""
    if scene not in tw.rows['dmj_single_space'] or type(main) is not int:
        return 0.0, ()
    scene_type = tw.get('scene_info', scene)['space_type']
    delta, active = 0.0, ()
    for table in ('dmj_single_skillcd_to_skill', 'dmj_single_skillbuff_to_skill'):
        effect = tw.rows[table].get(main)
        if not effect or effect['scene_type'] != scene_type:
            continue
        no = effect['skill']
        level = skills.get(no, {}).get('level', 0)
        info = tw.get('dmj_single_ps_skill', no)
        train = tw.rows['dmj_single_ps_train'].get((no, level))
        if not train or school not in info['school']:
            continue
        if 'index' in effect:
            active = tuple((buff, level) for buff in train['cast_skill_gain_buff_id'][effect['index']])
        else:
            delta = train['reduce_skill_cd']
    return delta, active


def train_skill(data, tw, skill, *, reset=False):
    """Mutate only after checking the whole operation. Caller owns a character transaction."""
    base, skills = data['base'], data[SKILLS]
    if base['level'] < tw.get('play_index', 274)['open_level']:
        return 104344
    coins = base.get('festival_coins', {})
    if reset:
        count = skills['week_reset_times']
        cost = tw.rows['dmj_single_ps_reset_cost'].get(count + 1)
        if not cost:
            return 235006
        refund = {}
        for no, item in skills.items():
            if type(no) is not int:
                continue
            for kind, value in tw.get('dmj_single_ps_train', (no, item['level']))['accum_cost']:
                refund[kind] = refund.get(kind, 0) + value
        if not refund:
            return 235007
        if cost['reset_fee'] and not welfare._deduct_yuanbao(base, cost['reset_fee']):
            return 235008
        for kind, amount in refund.items():
            coins[kind] = coins.get(kind, 0) + amount
        base['festival_coins'] = coins
        data[SKILLS] = {'week_reset_times': count + 1}
        return 0
    row = tw.rows['dmj_single_ps_skill'].get(skill) if type(skill) is int else None
    if not row:
        return 104338
    if 0 not in row['school'] and base['school'] not in row['school']:
        return 104339
    level = skills.get(skill, {}).get('level', 0) + 1
    train = tw.rows['dmj_single_ps_train'].get((skill, level))
    if not train:
        return 104340
    need_tier, need_level = train.get('limit_level', (0, 0))
    root = data[SOLO]
    if root['duanwei'] < need_tier:
        return 104343
    if root['duanwei'] == need_tier and root['trial_week_max_level'] < need_level:
        return 104344
    costs = {}
    for key in ('cost_1', 'cost_2', 'cost_3'):
        if key in train:
            kind, amount = train[key]
            costs[kind] = costs.get(kind, 0) + amount
    if not costs or any(coins.get(kind, 0) < fee for kind, fee in costs.items()):
        return 104341
    for kind, amount in costs.items():
        coins[kind] -= amount
    skills[skill] = {'level': level}
    return 0


def owner(player, root):
    return player.actor.properties.snapshot_root(root, View.OWNER)


def live(world, player):
    return (player is not None and world.players.get(player.actor.guid) is player
            and player.session.state == 'IN_GAME')


async def send(player, name, *args):
    async with movement_delivery(player.session):
        await player.session.reply(name, *args)


async def _show_floor(player, level):
    """Owner-only presentation of the last attempted floor during the FAIL event."""
    from generated import common_pb2 as pb
    from hjyy.sync.nested import child_writes
    from .visibility import frame
    message = pb.AoiProp(guid=player.actor.guid)
    message.props.extend(child_writes(SOLO, {}, {'pre_level': level}))
    await player.session.conn.send(*frame('update_aoi_props', message))


async def commit(world, player, key, edit, *, extra=None, failed_floor=None):
    """Locked character transaction including rank/ledger/mail, also safe on re-delivery."""
    letters = []

    def mutate(state):
        edit(state, letters)
        return b'p11_pve'

    def save(db, cid, saved):
        if extra:
            extra(db, cid, saved)
        for fields in letters:
            post_mail(db, fields)

    receipt = await world.change_locked(player, 'p11:' + key, mutate, extra_commit=save)
    await world.app.db.delivered(receipt)
    if live(world, player) and not player.pending:
        async with movement_delivery(player.session):
            # SERVER_DRAFT_POLICY: bridge the handler's nonzero display gate
            # using the actual attempt, never a fabricated clear. Restore the
            # previous clear before the finish screen's level query. Neither
            # the stored character nor reward eligibility sees the overlay.
            if failed_floor is not None:
                await _show_floor(player, failed_floor)
            await world.flush_owner(player)
            if failed_floor is not None:
                await _show_floor(player, owner(player, SOLO)['pre_level'])
            if getattr(player, 'mail_login_task', None) is not None:
                for fields in letters:
                    await announce_mail(world, player.session, fields)


def _hold_key(cid, room):
    return f'entry:{cid.hex()}:{room.hex()}'


def _release_holds(db, keys):
    db.executemany('DELETE FROM p11_pve_shared WHERE kind=?', ((key,) for key in keys))


def _admit_solo(db, cid, room):
    # The original room id makes the eventual refund operation unique, even
    # after another interruption at exactly the same week/count.
    if db.execute('UPDATE p11_pve_shared SET kind=? WHERE kind=?',
                  (f'solo:{cid.hex()}:{room.hex()}', _hold_key(cid, room))).rowcount != 1:
        raise sqlite3.IntegrityError('missing solo entry')


def _close_solo(db, cid, saved):
    db.execute('DELETE FROM p11_pve_shared WHERE kind GLOB ?', (f'solo:{cid.hex()}:*',))


async def _refund_locked(world, player, *, lost_solo=False):
    """Undo failed transfers and, only at login without a live run, lost solo chains.

    A hold and its counter are one SQLite transaction. The manager serializes
    login, admission and settlement. Closing the party's holds together is the
    admission commit point. A disconnected member can recover without any
    in-memory Run, and a prior-week hold cannot reduce this week's usage.
    """
    cid = player.session.char.id
    holds = await world.app.db.chat(lambda db: db.execute(
        'SELECT kind,payload FROM p11_pve_shared WHERE kind GLOB ? OR kind GLOB ?',
        (f'entry:{cid.hex()}:*', f'solo:{cid.hex()}:*' if lost_solo else '')).fetchall())
    for key, raw in holds:
        mode, stamp, scene_or_count = json.loads(raw)

        def refund(data, letters):
            if mode == GUILD:
                guild = data['guild']
                selected = guild['guild_fuben_join_no']
                if guild['guild_fuben_refresh_time'] == stamp and scene_or_count in selected:
                    selected.remove(scene_or_count)
            elif mode in TRIALS:
                root = data[mode]
                if root['_week_start'] == stamp and root['join_week_cnt'] == scene_or_count > 0:
                    root['join_week_cnt'] -= 1
                    if mode == SOLO:
                        root['pre_level'] = 0

        def drop(db, entity, saved):
            _release_holds(db, (key,))

        await commit(world, player, f'refund:{key}', refund, extra=drop)


def reward(tw, data, numbers):
    """Resolve level supplements and mail-compatible packs. Explicit score tokens go to base."""
    items, tokens = {}, {}
    exp = 0

    def add(number, depth=0):
        nonlocal exp
        if depth > 4:
            raise TableError('rewards', number, reason='recursive_reward')
        row = tw.get('rewards', number)
        pack = roll_reward(tw, row, 1)
        exp += pack.get('exp', 0)
        for kind, count in pack.get('stuffs', ()):
            items[kind] = items.get(kind, 0) + count
        # roll_reward also rolls gamescore. Split its real result once,
        # including scores in nested rewards, before serializing the mail.
        for kind, amount in pack.get('tokens', ()):
            # money_consts.MONEY2ATTR_NAME precedes is_festival_coin. Retain
            # the existing mail split but use the very same resolver as claim.
            try:
                wallet, field = mail.wallet(data['base'], tw, kind,
                                            credit=kind not in mail.TOKEN_FIELDS)
            except mail.MailError as exc:
                raise TableError('rewards', number, reason='unsupported_score') from exc
            if kind in mail.TOKEN_FIELDS or field == 'black_coin':
                tokens[kind] = tokens.get(kind, 0) + amount
            else:
                wallet[field] = wallet.get(field, 0) + amount
        for (low, high), extra in zip(row.get('reward_level_limit', ()), row.get('extra_reward_list', ())):
            if low <= data['base']['level'] <= high:
                for child in extra:
                    add(child, depth + 1)
    for number in numbers:
        add(number)
    return {'stuffs': items, 'tokens': tokens, 'exp': exp}


def letter(world, player, state, letters, key, title, numbers, template=0, *,
           content=None, sender_npc=mail.DEFAULT_SENDER_NPC):
    pack = reward(world.tw, state, numbers)
    if not any(pack.values()):
        raise TableError('rewards', reason='empty_pve_pack')
    cid = player.session.char.id
    letters.append(mail.prepare_record(
        world.tw, cid, title=title, content=content or title, sender_npc=sender_npc,
        template_no=template, reward=pack,
        source='p11_pve', catalog_tokens=True, idempotency_key=f'p11:{cid.hex()}:{key}'))


def _weekly(world, player, data, letters, stamp, previous_rank):
    tw = world.tw
    for mode in TRIALS:
        root = data[mode]
        old = root['_week_start']
        if old >= stamp:
            continue
        root['_week_start'] = stamp
        if not old:
            continue
        earned, tier = root['_earned_level'], root['_earned_tier']
        params = tw.get(PARAMS[mode], 1)
        if earned:
            row = floor_row(tw, mode, tier, earned)
            if mode == TEAM:
                display = next(d for d in tw.rows['dmj_week_reward'].values()
                               if d['cengshu_min'] <= earned <= d['cengshu_max'])
                ids = [row['week_reward']]
                title = '入夢試劍週獎勵'
            else:
                display = tw.get('dmj_single_week_reward', tier)
                ids = [*row['single_week_reward'], tw.get('dmj_single_duanwei', tier)['week_duanwei_reward']]
                title = '及鋒之試週獎勵'
            if not display['week_reward']:
                raise TableError('dmj_week_reward', reason='missing_week_display')
            letter(world, player, data, letters, f'week:{old}:{mode}', title, ids, params['week_reward_mail'])
        current = root['trial_week_max_level']
        if mode == SOLO:
            root['last_week_max_level'] = earned
            # damijing_single_main._fill_change_info_data always indexes both slots.
            latest = [tier, earned, max(0, previous_rank)] if earned else []
            previous = root['pre_week_max_rank'][-1:] or [[]]
            root['pre_week_max_rank'] = [previous[0], latest]
            root['pre_week_max_levels'] = [earned, *root['pre_week_max_levels'][:1]]
            root['pre_level'] = 0
            data[SKILLS]['week_reset_times'] = 0
        if current:
            level = floor_row(tw, mode, root.get('duanwei', 0), current)
            current -= level['week_decrease'] if level else current
        root.update(_earned_level=0, _earned_tier=0, trial_week_max_level=max(0, current),
                    join_week_cnt=0, reward_week_cnt=0)
    guild = data.get('guild')
    if guild is not None and guild.get('guild_fuben_refresh_time', 0) < stamp:
        guild.update(guild_fuben_refresh_time=stamp, guild_fuben_join_no=[], guild_fuben_times={})


def _pid(player):
    return player.session.entity.wire_id


def _spawn(world, scene, serial, number, xyz, yaw, level, effects, now):
    tw = world.tw
    template = dict(tw.get('monsters', number), level=level)
    proto = tw.get('proto_monsters', template['prototype_id'])
    innate = tuple(tw.get('buffs', f'{n}_1') for n in template.get('birth_buff', ()))
    point = MonsterPoint(scene, serial, number, Stationary(tuple(xyz), float(yaw)), template,
                         battle_math.monster_attrs(tw, template), innate, _attack(tw, proto, template),
                         proto.get('death_remain_time', 8), None, watch=True)
    mob = point.create(world.app)
    for buff in effects:
        buffs.apply(mob.body.effects, tw, buff, now, scene, innate=innate)
    if mob.body.effects:
        attrs = mob.body.attrs
        hp_rate = buffs.modifier(mob.body.effects, 'HP_MAX_RATE')
        if hp_rate:
            attrs['HP'] = attrs['HP_MAX'] = int(attrs['HP_MAX'] * (1 + hp_rate))
        mob.body.publish(mob)
    return mob


@dataclass
class Run:
    mode: str
    level: int
    tier: int
    scene: int
    space_id: bytes
    team_id: bytes
    leader: bytes
    homes: dict
    started: int
    deadline: int
    bosses: tuple
    row: object
    envs: tuple = ()
    phase: str = START
    previous: int = 0
    duration: int = 0
    cleared_at: int = 0
    monsters: dict = field(default_factory=dict)
    defeated: set = field(default_factory=set)
    minions: list = field(default_factory=list)
    settled: set = field(default_factory=set)
    recorded: set = field(default_factory=set)
    effects: dict = field(default_factory=dict)
    damage: dict = field(default_factory=dict)
    selected: set = field(default_factory=set)
    guild: bytes = b''
    grade: int = 0
    departed: set = field(default_factory=set)
    jinling: object | None = None
    opening: bool = False
    prior_room: tuple | None = None
    death_return_at: float | None = None

    def add(self, actor):
        self.monsters[actor.guid] = actor

    def affix_effects(self, tw, role):
        effects = []
        for no in self.envs:
            env = tw.get('trial_env', no)
            roles, values = env.get('monster_type', ()), env.get('monster_buff', ())
            if role in roles and values:
                effects.append(values[roles.index(role)] if len(values) > 1 else values[0])
        return tuple(effects)

    def release(self, world, serial, number, yaw, role, now):
        xyz = world.tw.get(f'spaces.s{self.scene}.navipoint', serial)['position']
        self.add(_spawn(world, self.scene, serial, number, xyz, yaw, self.row['monster_lvl'],
                        self.affix_effects(world.tw, role), now))


@dataclass
class Vote:
    mode: str
    scene: int
    level: int
    leader: bytes
    team_id: bytes
    members: tuple
    deadline: float
    vote_id: bytes = b''
    votes: dict = field(default_factory=dict)
    option: str = ''


def _decorate(run, world, rng, school):
    """Apply compatible affixes, spawn the boss and arm the configured add waves."""
    tw, scene, row = world.tw, run.scene, run.row
    key = 'trial_space' if run.mode == TEAM else 'dmj_single_space'
    space = tw.get(key, scene)
    boss, = run.bosses
    groups, envs = set(), []
    for pool in row.get('random_cizhui', ()):
        choices = [no for no in pool if boss not in tw.get('trial_env', no).get('huchi_boss', ())
                   and tw.get('trial_env', no).get('huchi_group') not in groups]
        if choices:
            no = rng.choice(choices)
            envs.append(no)
            groups.add(tw.get('trial_env', no).get('huchi_group'))
    run.envs = tuple(envs)
    yaw = space['boss_born_yaw']
    run.release(world, space['boss_born'], boss, yaw, 0, run.started)
    for no in envs:
        env = tw.get('trial_env', no)
        for number, serial in zip(env.get('create_monster_no', ()), env.get('create_monster_navipoint', ())):
            run.release(world, serial, number, yaw, 2, run.started)
    if run.mode == SOLO:
        rule = tw.get('dmj_single_school_wanfa', school)
        positions = [pos or center for pos, center in zip(rule['navipoint_id'], rule['minion_born_center'])]
        yaws = [yaw] * len(positions)
        choices = rule['random_minion']
    else:
        rule = space
        positions, yaws = space['minion_position'], space['minion_yaw']
        choices = [no for no in tw.get('trial_param', 1)['minion_id']
                   if no not in row.get('minion_forbid_ids', ()) and no in tw.rows['trial_monster_model']]
    for delay, pos, angle in zip(rule['minion_born_lag'], positions, yaws):
        if choices and delay < row['mijing_finish_time']:
            run.minions.append((run.started + delay, pos, rng.choice(choices), angle))


async def _apply_effects(world, run, player, now):
    tw = world.tw
    effects = player.combat.effects.copy()
    granted = {}
    for no in run.envs:
        buff = tw.get('trial_env', no).get('player_buff')
        if buff:
            granted[buff] = 1
    if run.mode == SOLO:
        granted.update(dict.fromkeys(tw.get('scene_info', run.scene).get('entre_add_buff', ()), 1))
        for no, item in owner(player, SKILLS).items():
            if type(no) is int:
                skill = tw.get('dmj_single_ps_skill', no)
                if skill.get('buff_id') and 0 in skill['school']:
                    granted[skill['buff_id']] = item['level']
    added = run.effects.setdefault(_pid(player), set())
    for no, level in granted.items():
        if no not in effects:
            buffs.apply(effects, tw, no, now, run.scene, level=level)
            if no in effects:
                added.add(no)
    receipt = await player.combat.commit(world, player, effects=effects, battle=False, target=b'')
    if receipt:
        await world.app.db.delivered(receipt)


def on_monster_hit(world, player, actor, effects, now):
    """Use this strike's staged effect map, so losing the combat commit cannot leak an affix."""
    manager = getattr(world, 'p11_pve', None)
    run = manager.instance_for_player(player) if manager else None
    if (not run or run.mode not in TRIALS or run.phase != START
            or run.monsters.get(actor.guid) is not actor or manager.clock() > run.deadline):
        return
    role = 0 if actor.template in run.bosses else 1
    for no in run.envs:
        env = world.tw.get('trial_env', no)
        if role in env.get('monster_type', ()):
            for buff, chance in env.get('monster_attack_debuff', ()):
                if manager.rng.random() < chance:
                    buffs.apply(effects, world.tw, buff, now, run.scene, battle=True, source_guid=actor.guid)


async def _remove_effects(world, run, player):
    if run.mode not in TRIALS:
        return
    effects = player.combat.effects.copy()
    for no in run.effects.get(_pid(player), ()):
        effect = effects.get(no)
        if effect and effect.scene == run.scene:
            effects.pop(no)
    receipt = await player.combat.commit(world, player, effects=effects, battle=False, target=b'')
    if receipt:
        await world.app.db.delivered(receipt)
    run.effects.pop(_pid(player), None)


def _write_score(db, cid, saved, run, week, school):
    mode = run.mode
    entry = (week, mode, school, run.tier, cid, run.team_id, run.level * 10000 - run.duration,
             run.cleared_at)
    db.execute('''INSERT INTO p11_pve_rank(week,mode,school,tier,pid,team,score,ts)
                  VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(week,mode,school,tier,pid) DO UPDATE SET
                  score=excluded.score,ts=excluded.ts,team=excluded.team
                  WHERE excluded.score>p11_pve_rank.score''', entry)


def _rank(db, week, mode, school, tier, cid):
    if mode == TEAM and not school:
        scores = db.execute('''SELECT team,MAX(score),MIN(ts) FROM p11_pve_rank
            WHERE week=? AND mode=? GROUP BY team ORDER BY MAX(score) DESC,MIN(ts),team''',
                            (week, mode)).fetchall()
        row = db.execute('SELECT team FROM p11_pve_rank WHERE week=? AND mode=? AND pid=? '
                         'ORDER BY score DESC,ts LIMIT 1', (week, mode, cid)).fetchone()
        key = row[0] if row else None
    else:
        scores = db.execute('''SELECT pid FROM p11_pve_rank WHERE week=? AND mode=? AND school=?
            AND tier=? ORDER BY score DESC,ts,pid''', (week, mode, school, tier)).fetchall()
        key = cid
    return next((i for i, row in enumerate(scores, start=int(mode == SOLO)) if row[0] == key), -1), len(scores)


def _record(world, player, run, state, letters):
    root = state[run.mode]
    floor, tier = run.level, run.tier
    root.update(trial_state=run.phase, trial_state_time=run.cleared_at,
                trial_finish_duration=run.duration, trial_next_increase_level=step_limit(run.row, run.duration))
    # fuben_shop_manager._check_trail_single_this_week_condition:272.
    # A weekly reset carries reduced progress; only a real solo clear can
    # qualify it again. Do not turn team clears or a login into solo progress.
    if run.mode == SOLO and 'fuben_shop' in state:
        shop = state['fuben_shop']
        highest = root['trial_week_max_level']
        if floor > highest or (floor == highest and shop['jf_level_up_time'] < week_start(world.tw, run.cleared_at)):
            shop['jf_level_up_time'] = run.cleared_at
    root['trial_week_max_level'] = max(root['trial_week_max_level'], floor)
    if (tier, floor) > (root['_earned_tier'], root['_earned_level']):
        root['_earned_tier'], root['_earned_level'] = tier, floor
    # One server completion for a chain even if the last step fails after midnight.
    if not run.previous:
        day_play.credit(state, world.tw, world.tw.get(PARAMS[run.mode], 1)['gameplay_id'], run.cleared_at)
    if run.mode == SOLO:
        record = root['trial_max_level_data'].setdefault(tier, {})
        if floor >= max(record, default=0) and run.duration < record.get(floor, math.inf):
            root['last_pass_max_level_ts'] = run.cleared_at
        record[floor] = min(record.get(floor, run.duration), run.duration)
        first = root['first_pass_reward_max_level']
        first[tier] = max(first.get(tier, 0), floor)
    else:
        best = root['trial_max_level_data']
        if not best or best[0] < floor or (best[0] == floor and run.duration < best[-1]):
            root['trial_max_level_data'] = [floor, run.duration]
            root['last_pass_max_level_ts'] = run.cleared_at
        if floor > root['first_pass_reward_max_level']:
            ids = [row['reward_first_time'] for no, row in world.tw.rows['trial_level'].items()
                   if root['first_pass_reward_max_level'] < no <= floor and 'reward_first_time' in row]
            if ids:
                letter(world, player, state, letters, f'first:{floor}', '入夢試劍首通獎勵', ids)
            root['first_pass_reward_max_level'] = floor


def _settle_chain(world, run, player, state, letters, take, now):
    root = state[run.mode]
    params = world.tw.get(PARAMS[run.mode], 1)
    passed = run.level if run.cleared_at else run.previous
    if run.mode == SOLO:
        root['is_resume_reward'] = take
    if passed:
        row = floor_row(world.tw, run.mode, run.tier, passed)
        limit = params['reward_time']
        if run.mode == SOLO:
            limit = min(limit, world.tw.get('dmj_singel_param', 1)['reward_time'])
        if take and root['reward_week_cnt'] < limit:
            if run.mode == TEAM:
                numbers = [row['daily_basic_reward']]
                title = '入夢試劍挑戰獎勵'
            else:
                numbers = [*row['single_daily_basic_reward'],
                           world.tw.get('dmj_single_duanwei', run.tier)['daily_duanwei_reward']]
                title = '及鋒之試挑戰獎勵'
            letter(world, player, state, letters, run.space_id.hex(), title, numbers)
            root['reward_week_cnt'] += 1
    root['envs'] = []
    if run.mode == SOLO:
        state[TEAM]['envs'] = []
    else:
        state['team']['task_data'].pop('trial_select_level', None)
    root.update(trial_state=run.phase, trial_state_time=int(now))


class Instances:
    """Own private rooms and vote identities. Do not acquire two avatar locks at once."""

    def __init__(self, world, *, auto=True, clock=time.time, rng=None):
        self.world, self.clock, self.auto = world, clock, auto
        self.rng = rng or random.SystemRandom()
        self.runs, self.by_pid, self.pending = {}, {}, {}
        self._lock = asyncio.Lock()
        self._loop_task = None
        self._last_week = 0
        self.public = None
        self.jinling_loaded = False
        self._restore_lock = asyncio.Lock()

    def supported(self, scene):
        if type(scene) is not int:
            return False
        rows = self.world.tw.rows
        return (scene == 11000 or scene in rows['trial_space'] or scene in rows['dmj_single_space']
                or scene == rows['guild_guest_fuben'][1]['space_id']
                or rows['guild_fuben_data'].get(scene, {}).get('level_limit', math.inf) <= 129)

    def _player(self, pid):
        return next((p for p in self.world.players.values() if _pid(p) == pid and live(self.world, p)), None)

    def instance_for_player(self, player):
        if not live(self.world, player):
            return None
        run = self.by_pid.get(_pid(player))
        if run is None or run.scene != player.actor.body.spaceno:
            return None
        raw = getattr(player, 'space_id', None)
        return run if raw and self.world.app.codec.wire(raw) == run.space_id else None

    def candidates_for(self, player):
        run = self.instance_for_player(player)
        if not run:
            return {}
        others = {p.actor.guid: p.actor for p in self.world.players.values()
                  if p is not player and not p.pending and self.instance_for_player(p) is run}
        mobs = instances_visible(self.private_monster_pool(run), player, run.space_id)
        others.update((actor.guid, actor) for actor in mobs)
        return others

    def private_monster_pool(self, run):
        # No new combat while a failed solo room displays its result.
        if run.mode == SOLO and (run.settled or run.phase in (FAIL, PARTIAL)):
            return []
        return [mob for mob in run.monsters.values() if not mob.body.retired
                and (not run.jinling or not run.jinling.hidden(mob))]

    def notify_monster_dead(self, run, actor):
        """Only a real, owned, fully depleted boss advances the clock."""
        if run.opening:
            return
        if run.jinling:
            if self.runs.get(run.space_id) is run and run.phase == START and self.clock() < run.deadline:
                run.jinling.death(self, run, actor)
            return
        if (self.runs.get(run.space_id) is not run or run.phase != START
                or week_start(self.world.tw, self.clock()) > run.started
                or run.monsters.get(actor.guid) is not actor or actor.body.died is None
                or actor.body.attrs['HP'] != 0 or actor.template not in run.bosses
                or actor.template in run.defeated or self.clock() > run.deadline):
            return
        run.defeated.add(actor.template)
        if run.mode == GUILD and run.defeated != set(run.bosses):
            from .p11_guild_bandit_pve import next_boss
            next_boss(self.world, run)
        if run.defeated == set(run.bosses) and run.mode != GUEST:
            run.cleared_at = int(self.clock())
            run.duration = max(1, run.cleared_at - run.started)
            run.phase = PASS
            if run.mode in TRIALS:
                if run.level >= floor_cap(self.world.tw, run.mode, run.tier, run.cleared_at):
                    run.phase = MAX_PASS
                param = self.world.tw.get(PARAMS[run.mode], 1)
                run.deadline = run.cleared_at + param['leader_decide_time_next']

    def on_player_offline(self, player):
        # The slot remains reserved for the same pid. The clock continues while offline.
        vote = self.pending.get(_pid(player))
        if vote and any(member is player for member in vote.members):
            vote.deadline = 0
        run = self.by_pid.get(_pid(player))
        if run:
            run.effects.pop(_pid(player), None)
            if run.mode == SOLO:
                # A new connection has a different actor guid. Letting the
                # ordinary leash expire the old guid would heal a stationary
                # boss to full and strip its affixes on the first rejoin tick.
                for mob in run.monsters.values():
                    body = mob.body
                    body.hate.pop(player.actor.guid, None)
                    if body.target == _pid(player):
                        body.target, body.target_name = b'', ''
                        body.publish(mob)
            if run.jinling:
                run.jinling.shown.pop(_pid(player), None)

    async def start(self):
        if not self.jinling_loaded:
            from .p11_guild_bandit_pve import restore_jinling
            async with self._restore_lock:
                await restore_jinling(self)
        if self.public is None:
            from .p11_guild_bandit_pve import PublicBosses
            self.public = PublicBosses(self.world, self.clock)
        await self.public.refresh()
        if self.auto and self._loop_task is None:
            self._loop_task = asyncio.create_task(self._loop(), name='p11-private-pve')

    async def _loop(self):
        while True:
            try:
                await self.tick()
            except Exception as exc:
                self.world.app.gaps.error(exc, None)
            await asyncio.sleep(dungeon.LOOP_INTERVAL)

    async def shutdown(self):
        if self._loop_task:
            self._loop_task.cancel()
            await asyncio.gather(self._loop_task, return_exceptions=True)
            self._loop_task = None
        if self.public:
            await self.public.close()
        for run in list(self.runs.values()):
            if run.jinling:
                await run.jinling.persist(self.world, run)

    async def _cycle(self, player):
        if not live(self.world, player) or not player.actor.properties.has_root(TEAM):
            return
        now = self.clock()
        stamp = week_start(self.world.tw, now)
        old = player.actor.properties.snapshot_root(TEAM, View.STORE).get('_week_start', 0)
        if stamp <= old:
            return
        async with player.lock:
            if live(self.world, player):
                solo = player.actor.properties.snapshot_root(SOLO, View.STORE)
                rank = 0
                if solo.get('_earned_level'):
                    school = owner(player, 'base')['school']
                    rank, _ = await self.world.app.db.chat(
                        _rank, solo['_week_start'], SOLO, school, solo['_earned_tier'], player.session.char.id)
                await commit(self.world, player, f'week:{stamp}',
                             lambda state, letters: _weekly(self.world, player, state, letters, stamp, rank))

    async def on_relogin(self, player):
        if not player.actor.properties.has_root(TEAM):
            return
        from .p11_guild_bandit_pve import reconcile_jinling
        await self.start()
        async with self._lock:
            async with player.lock:
                if not live(self.world, player):
                    return
                await _refund_locked(self.world, player, lost_solo=_pid(player) not in self.by_pid)
            await reconcile_jinling(self, player)
            vote = self.pending.get(_pid(player))
            if vote and not any(member is player for member in vote.members):
                await self._cancel(vote, dungeon.ERR_ENTER_SPACE_OF_VOTE_TIMEOUT)
            run = self.by_pid.get(_pid(player))
            if run:
                await self._step(run, self.clock())
            if self.by_pid.get(_pid(player)) is run and run and _pid(player) not in run.settled:
                if run.phase in (START, PASS, MAX_PASS, GIVEUP) and not player.pending:
                    await self._enter(run, player, rejoin=True)
            await self._cycle(player)
        await self.public.claim(player)

    async def tick(self):
        now = self.clock()
        if self.public:
            await self.public.refresh()
        async with self._lock:
            for vote in list(self.pending.values()):
                if now >= vote.deadline:
                    await self._cancel(vote, dungeon.ERR_ENTER_SPACE_OF_VOTE_TIMEOUT)
            for run in list(self.runs.values()):
                if run.mode in TRIALS or run.mode == GUILD:
                    expire_corpses(run.monsters.values(), now)
                await self._step(run, now)
            stamp = week_start(self.world.tw, now)
            if stamp > self._last_week:
                for p in list(self.world.players.values()):
                    await self._cycle(p)
                self._last_week = stamp
        if self.public:
            await self.public.dispatch_awards()

    def _members(self, leader, mode, scene, *, continuation=None):
        from .visits import occupied
        world = self.world
        if mode == JINLING:
            from .p11_guild_bandit_pve import jinling_members
            return jinling_members(self, leader)
        team = world.teams.by_member.get(_pid(leader))
        rule = world.tw.get('scene_info', scene)
        if mode == SOLO:
            if team is not None or solo_closed(world.tw, self.clock()):
                return ERR_TEAM, []
            members = [leader]
        else:
            if team is None or team.leader != _pid(leader):
                return ERR_TEAM, []
            members = [self._player(pid) for pid in team.slots if pid]
            maximum = (world.tw.get('guild_fuben_data', scene)['member_limit']
                       if mode == GUILD else rule['team_max_num'])
            if (not rule['team_min_num'] <= len(members) <= maximum
                    or (mode == TEAM and len(team.slots) > maximum)
                    or rule.get('need_team_type') == 1 and len(team.slots) <= 5):
                return ERR_TEAM, []
        for member in members:
            if (not live(world, member) or member.pending or not member.travel or member.combat.dead
                    or scene in member.session.missing_maps):
                return dungeon.ERR_ENTER_SPACE_ONE_MEMBER_NOT_IN_WORLD, []
            if occupied(world, member, self) or self.by_pid.get(_pid(member)) is not continuation:
                return ERR_SWITCH, []
            if continuation:
                if self.instance_for_player(member) is not continuation:
                    return ERR_SWITCH, []
            elif world.visits.is_dungeon(member.actor.body.spaceno) or member.combat.in_battle:
                return ERR_SWITCH, []
            if owner(member, 'base')['level'] < rule['level_min']:
                return ERR_LEVEL, []
            cap = level_cap.realm_cap(world.tw, world.app.config)
            if cap and cap < rule['level_min']:
                return ERR_LEVEL, []
            if mode in TRIALS and not continuation:
                root = owner(member, mode)
                params = world.tw.get(PARAMS[mode], 1)
                old = member.actor.properties.snapshot_root(mode, View.STORE).get('_week_start', 0)
                if (old >= week_start(world.tw, self.clock()) and
                        root['join_week_cnt'] >= params['week_max_entry'] + root.get('vip_add_entry_times', 0)):
                    return ERR_INVALID, []
        return 0, members

    async def _error(self, player, scene, error):
        if live(self.world, player):
            # imp_space.default_error_handler:24 always indexes extra['names']
            # when the localized message contains format placeholders.
            await send(player, 'rpc_enter_space_back', scene, error, {'names': []})

    def _roster(self, members):
        data = {key: {} for key in ('join_week_cnt', 'trial_week_max_level', 'trial_history_max_level')}
        for member in members:
            root = owner(member, TEAM)
            for key in ('join_week_cnt', 'trial_week_max_level'):
                data[key][_pid(member)] = root[key]
            data['trial_history_max_level'][_pid(member)] = (root['trial_max_level_data'] or [0])[0]
        return data

    async def _choose(self, player):
        world, now = self.world, self.clock()
        scene = min(world.tw.rows['trial_space'])
        code, members = self._members(player, TEAM, scene)
        if code:
            return await self._error(player, scene, code)
        if any(_pid(p) in self.pending for p in members):
            return
        for p in members:
            await self._cycle(p)
        team = world.teams.by_member[_pid(player)]
        vote = Vote(TEAM, scene, 0, _pid(player), team.tid, tuple(members),
                    min(now + world.tw.get('trial_param', 1)['leader_decide_time_in'],
                        week_start(world.tw, now) + 7 * 86400))
        roster = self._roster(members)
        for p in members:
            self.pending[_pid(p)] = vote
        for p in members:
            async with p.lock:
                if live(world, p):
                    await commit(world, p, f'choose:{new_id().hex()}',
                                 lambda state, letters: state[ROSTER].update(roster))
                    await send(p, 'team_start_choose_level_by_leader_notify')

    async def _ask(self, vote):
        if len(vote.members) == 1 and vote.mode != TEAM:
            return await self._admit(vote)
        vote.vote_id = new_id()
        now = int(self.clock())
        tw = self.world.tw
        timeout = (tw.get('trial_param', 1)['team_confirm_time'] if vote.mode == TEAM else
                   tw.get('fuben_confirm_data', 1)['queren_zhuangtai_chixu_shijian'])
        vote.deadline = now + timeout
        if vote.mode in (TEAM, GUILD):
            vote.deadline = min(vote.deadline, week_start(tw, now) + 7 * 86400)
        if vote.mode != TEAM:
            vote.votes[vote.leader] = dungeon.VOTE_AGREE
        for p in vote.members:
            self.pending[_pid(p)] = vote
        for p in vote.members:
            async with p.lock:
                if not live(self.world, p):
                    continue

                def write(state, letters):
                    state['votes'][vote.vote_id] = {
                        'votes': dict(vote.votes), 'ts': now,
                        'extra': {'spaceno': vote.scene, 'leader_id': vote.leader},
                    }
                await commit(self.world, p, f'vote:{vote.vote_id.hex()}', write)
                if vote.mode == TEAM:
                    await send(p, 'team_select_level_notify', vote.level)
                await send(p, 'rpc_start_fuben_vote', vote.vote_id)

    async def _cancel(self, vote, error=0, nickname=None):
        if self.pending.get(vote.leader) is not vote:
            return
        for member in vote.members:
            self.pending.pop(_pid(member), None)
        for p in vote.members:
            if not live(self.world, p):
                continue
            async with p.lock:
                if vote.vote_id:
                    await commit(self.world, p, f'vote-end:{vote.vote_id.hex()}',
                                 lambda state, letters: state['votes'].pop(vote.vote_id, None))
                    await send(p, 'rpc_end_fuben_vote', vote.vote_id)
                if nickname is not None:
                    await send(p, 'team_giveup_choose_level_notify', nickname)
                if error:
                    await self._error(p, vote.scene, error)

    async def _vote(self, player, vote, vote_id, choice):
        pid = _pid(player)
        if (not vote.vote_id or vote_id != vote.vote_id or pid in vote.votes
                or not any(player is p for p in vote.members)):
            return
        if self.clock() >= vote.deadline:
            return await self._cancel(vote, dungeon.ERR_ENTER_SPACE_OF_VOTE_TIMEOUT)
        if choice in (b'r', 'r'):
            return await self._cancel(vote, dungeon.ERR_ENTER_SPACE_OF_VOTE_FAIL)
        if choice not in (b'a', 'a'):
            return
        vote.votes[pid] = dungeon.VOTE_AGREE
        for p in vote.members:
            if not live(self.world, p):
                continue
            async with p.lock:
                def update(state, letters):
                    state['votes'][vote.vote_id]['votes'][pid] = dungeon.VOTE_AGREE
                await commit(self.world, p, f'vote:{vote_id.hex()}:{pid.hex()}', update)
                await send(p, 'rpc_notify_fuben_vote', vote_id, pid)
        if len(vote.votes) == len(vote.members):
            await self._cancel(vote)
            await self._admit(vote)

    async def _admit(self, vote):
        from . import p11_guild_bandit_pve as guild_pve
        leader = self._player(vote.leader)
        if leader is None:
            return
        if vote.vote_id and self.clock() >= vote.deadline:
            return await self._error(leader, vote.scene, dungeon.ERR_ENTER_SPACE_OF_VOTE_TIMEOUT)
        err, members = self._members(leader, vote.mode, vote.scene)
        team = self.world.teams.by_member.get(vote.leader)
        if (err or team is None or team.tid != vote.team_id or len(members) != len(vote.members)
                or any(not any(m is old for old in vote.members) for m in members)):
            return await self._error(leader, vote.scene, err or ERR_TEAM)
        if vote.mode == TEAM:
            if vote.level > team_limit(self._roster(members), vote.leader):
                return await self._error(leader, vote.scene, ERR_LEVEL)
            return await self._open(leader, vote.mode, vote.scene, vote.level, members)
        if vote.mode == JINLING:
            return await self._open(leader, JINLING, vote.scene, 0, members)
        permit = await guild_pve.permit(self.world, members, vote.scene, self.clock())
        if permit is None:
            return await self._error(leader, vote.scene, ERR_TEAM)
        await self._open(leader, vote.mode, vote.scene, 0, members, permit=permit, option=vote.option)

    async def guild_entry(self, player, scene, option):
        from . import p11_guild_bandit_pve as guild_pve
        if scene not in guild_pve.guild_scenes(self.world.tw):
            return await self._error(player, scene, ERR_INVALID)
        mode = GUILD if scene in self.world.tw.rows['guild_fuben_data'] else GUEST
        code, members = self._members(player, mode, scene)
        if code or any(_pid(p) in self.pending for p in members):
            return await self._error(player, scene, code or ERR_SWITCH)
        if await guild_pve.permit(self.world, members, scene, self.clock()) is None:
            return await self._error(player, scene, ERR_TEAM)
        for p in members:
            await self._cycle(p)
        team = self.world.teams.by_member[_pid(player)]
        await self._ask(Vote(mode, scene, 0, _pid(player), team.tid, tuple(members), 0, option=option))


    async def _select(self, player, mode, level):
        tw, now, pid = self.world.tw, self.clock(), _pid(player)
        run = self.by_pid.get(pid)
        root = owner(player, mode)
        tier = root.get('duanwei', 0)
        row = floor_row(tw, mode, tier, level)
        if not row or level > floor_cap(tw, mode, tier, now):
            return await self._error(player, 0, ERR_LEVEL)
        scene = self.rng.choice(row['random_scenes'])
        if run:
            if (run.mode != mode or run.phase != PASS or run.leader != pid or now >= run.deadline
                    or not run.level < level <= run.level + step_limit(run.row, run.duration)):
                return await self._error(player, scene, ERR_SWITCH)
            await self._step(run, now)
            if run.recorded != set(run.homes):
                return await self._error(player, scene, ERR_SWITCH)
        code, members = self._members(player, mode, scene, continuation=run)
        if code:
            return await self._error(player, scene, code)
        if run:
            if set(run.homes) != {_pid(p) for p in members}:
                return await self._error(player, scene, ERR_TEAM)
            return await self._open(player, mode, scene, level, members, previous=run)
        if mode == SOLO:
            if pid in self.pending or level > solo_limit(tw, root, now):
                return await self._error(player, scene, ERR_LEVEL)
            return await self._open(player, mode, scene, level, members)
        vote = self.pending.get(pid)
        if (not vote or vote.mode != TEAM or vote.vote_id or vote.leader != pid
                or vote.team_id != self.world.teams.by_member[pid].tid or len(members) != len(vote.members)
                or any(not any(m is old for old in vote.members) for m in members)
                or now >= vote.deadline or level > team_limit(self._roster(members), pid)):
            return await self._error(player, scene, ERR_LEVEL)
        vote.scene, vote.level = scene, level
        await self._ask(vote)

    async def _open(self, leader, mode, scene, level, members, *, previous=None, permit=None, option=''):
        from . import p11_guild_bandit_pve as guild_pve
        world, now = self.world, int(self.clock())
        team = world.teams.by_member.get(_pid(leader))
        tier = owner(leader, SOLO)['duanwei'] if mode == SOLO else 0
        homes = previous.homes.copy() if previous else {
            _pid(p): (p.actor.body.spaceno, tuple(p.actor.body.position), p.actor.body.yaw) for p in members}
        info = world.tw.get('scene_info', scene)
        row = floor_row(world.tw, mode, tier, level) if mode in TRIALS else info
        duration = row['mijing_finish_time'] if mode in TRIALS else info['duration']
        run = Run(mode, level, tier, scene, world.app.codec.wire(new_id()),
                  team.tid if team else b'', _pid(leader), homes, now, now + duration,
                  (), row, previous=previous.level if previous else 0, opening=True,
                  prior_room=(previous.scene, previous.space_id) if previous else None)
        if mode in TRIALS:
            run.bosses = (self.rng.choice(row['random_bosses']),)
            _decorate(run, world, self.rng, owner(leader, 'base')['school'])
        elif mode == JINLING:
            run.jinling = guild_pve.Jinling()
            run.jinling.build(self, run, members)
            await run.jinling.persist(world, run)
            code, current = guild_pve.jinling_members(self, leader)
            if (code or world.teams.by_member.get(run.leader) is not team
                    or tuple(map(id, current)) != tuple(map(id, members))):
                run.departed.update(run.homes)
                run.jinling.dirty = True
                await run.jinling.persist(world, run)
                return await self._error(leader, scene, code or ERR_TEAM)
        else:
            guild_pve.build(world, run, members, permit, option)
        if previous:
            for member in members:
                async with member.lock:
                    await _remove_effects(world, previous, member)
            self.runs.pop(previous.space_id, None)
        self.runs[run.space_id] = run
        for member in members:
            self.by_pid[_pid(member)] = run
        try:
            for member in members:
                await self._enter(run, member)
            if run.jinling:
                run.jinling.ready = run.jinling.dirty = True
                await run.jinling.persist(world, run)
            if mode in WEEKLY_ROOMS:
                if week_start(world.tw, self.clock()) > run.started:
                    raise MoveError('expired_week')
                if mode == SOLO and not previous:
                    await world.app.db.chat(store.atomic, _admit_solo, leader.session.char.id, run.space_id)
                elif not previous:
                    keys = [_hold_key(p.session.char.id, run.space_id) for p in members]
                    await world.app.db.chat(store.atomic, _release_holds, keys)
            run.opening = False
        except (ConnectionError, MoveError, ValueError, OSError, sqlite3.Error, asyncio.CancelledError) as exc:
            # An aborted next floor pays the preceding clear. An aborted initial
            # entry releases holds now for online members or on their next login.
            run.opening = False
            run.phase = PARTIAL if previous else FAIL
            run.deadline = now
            if run.jinling:
                run.jinling.dirty = True
            await self._step(run, now)
            if not isinstance(exc, (MoveError, ConnectionError, OSError)):
                raise
            await self._error(leader, scene, ERR_SWITCH)
            return None
        return run

    async def _enter(self, run, player, *, rejoin=False):
        world = self.world
        info = world.tw.get('scene_info', run.scene)
        async with player.lock:
            if not live(world, player) or player.pending:
                raise MoveError('expired_player')

            charge = None

            def edit(state, letters):
                nonlocal charge
                if run.mode in TRIALS:
                    root = state[run.mode]
                    if not run.previous and not rejoin:
                        root['join_week_cnt'] += 1
                        charge = (run.mode, root['_week_start'], root['join_week_cnt'])
                    root.update(trial_state=run.phase, trial_state_time=run.cleared_at or run.started,
                                trial_finish_duration=run.duration, envs=list(run.envs))
                    if run.mode == SOLO:
                        root['pre_level'] = run.previous
                        state[TEAM]['envs'] = list(run.envs)
                    else:
                        state['team']['task_data']['trial_select_level'] = {'trial_level': run.level}
                if run.jinling:
                    from .p11_guild_bandit_pve import JINLING_TASK
                    from . import chapter
                    tid = run.jinling.task_id
                    entry = dict(ID=tid, No=JINLING_TASK, state=chapter.DOING)
                    if rejoin and state[chapter.TASKS].get(tid) != entry:
                        raise MoveError('stale_jinling_task')
                    state[chapter.TASKS][tid] = entry
                if run.mode == GUILD and not rejoin and _pid(player) in run.selected:
                    selected = state['guild']['guild_fuben_join_no']
                    if run.scene not in selected:
                        selected.append(run.scene)
                        charge = (GUILD, state['guild']['guild_fuben_refresh_time'], run.scene)

            def hold(db, cid, saved):
                if charge:
                    db.execute('INSERT INTO p11_pve_shared(kind,payload) VALUES(?,?)',
                               (_hold_key(cid, run.space_id), json.dumps(charge)))

            stamp = new_id().hex() if rejoin else run.space_id.hex()
            await commit(world, player, f'enter:{stamp}', edit, extra=hold)
            if run.jinling:
                from .p11_guild_bandit_pve import JINLING_TASK
                from . import chapter
                await chapter._announce(player, world.tw, run.jinling.task_id, JINLING_TASK,
                                        chapter.INSERT, replay=rejoin)
            await world.visits.dungeon_transfer(player, run.scene, run.space_id,
                                                tuple(info['entrance']), float(info['orientation']), 'p11_enter')
            if run.mode in TRIALS and run.phase == START:
                await _apply_effects(world, run, player, self.clock())

    async def _record_clear(self, run, player):
        if _pid(player) in run.recorded or not run.cleared_at:
            return
        async with player.lock:
            if not live(self.world, player):
                return
            school = owner(player, 'base')['school']
            week = week_start(self.world.tw, run.started)

            def write(db, cid, saved):
                _write_score(db, cid, saved, run, week, school)

            await commit(self.world, player, f'pass:{run.space_id.hex()}',
                         lambda state, letters: _record(self.world, player, run, state, letters), extra=write)
            run.recorded.add(_pid(player))

    async def _finish(self, run, player, *, take=None):
        from . import p11_guild_bandit_pve as guild_pve
        pid, now = _pid(player), int(self.clock())
        if pid in run.settled or self.by_pid.get(pid) is not run:
            return
        if run.mode in TRIALS and run.cleared_at:
            await self._record_clear(run, player)
        async with player.lock:
            if not live(self.world, player):
                return
            if run.phase == FAIL and run.mode in WEEKLY_ROOMS:
                await _refund_locked(self.world, player)
            if run.mode in TRIALS:
                if take is None:
                    take = owner(player, run.mode)['is_resume_reward']
                death = (run.mode == SOLO and run.phase in (FAIL, PARTIAL) and player.combat.dead
                         and self.instance_for_player(player) is run and not player.pending)
                if death:
                    # Finish Revive and retire the failed room's AOI before
                    # the result opens. A death panel must not replace it.
                    from . import revive
                    await revive.revive(self.world, player, 'revive_nearest_place', time.time())
                    if player.combat.dead:
                        return
                    run.minions.clear()
                await commit(self.world, player, f'end:{run.space_id.hex()}',
                             lambda state, letters: _settle_chain(
                                 self.world, run, player, state, letters, take, run.cleared_at or now),
                             extra=_close_solo if run.mode == SOLO else None,
                             failed_floor=run.level if death and run.phase == FAIL else None)
                if death:
                    seconds = self.world.tw.get('dmj_single_param', 1)['gameover_countdown']
                    run.death_return_at = self.clock() + seconds
                    # The no-reward panel doesn't call _init_left_timer.
                    # text_msg[152216] displays the actual return interval.
                    await send(player, 'rpc_notice_pop', 152216,
                               [f'及鋒之試挑戰失敗，{seconds} 秒後自動離開。'])
            elif run.jinling:
                await guild_pve.settle_jinling(self.world, run, player)
            elif run.phase == PASS:
                await guild_pve.settle(self.world, run, player, now)
            run.settled.add(pid)

    async def _leave(self, run, player):
        pid = _pid(player)
        if self.by_pid.get(pid) is not run or pid not in run.settled:
            return
        async with player.lock:
            location = getattr(player, 'space_id', None)
            stranded = (run.phase == PARTIAL and run.prior_room and location
                        and run.prior_room == (player.actor.body.spaceno, self.world.app.codec.wire(location)))
            if self.instance_for_player(player) is run or stranded:
                if player.pending:
                    return
                # Wave 9 P15610–26: changing maps while dead raced the death UI.
                # Flush the normal Revive event in the source room first.
                if run.mode == SOLO and player.combat.dead:
                    from . import revive
                    await revive.revive(self.world, player, 'revive_nearest_place', time.time())
                    if player.combat.dead:
                        return
                if run.death_return_at is not None and self.clock() < run.death_return_at:
                    return
                await _remove_effects(self.world, run, player)
                if run.jinling:
                    await run.jinling.clear_panel_locked(self.world, run, player)
                scene, xyz, yaw = self.world.visits.return_point(player, run.homes[pid])
                await self.world.visits.story_transfer(player, scene, xyz, yaw, 'p11_leave')
            self.by_pid.pop(pid, None)
            run.departed.add(pid)
        if run.jinling:
            run.jinling.dirty = True
            await run.jinling.persist(self.world, run)
        if len(run.departed) == len(run.homes):
            self.runs.pop(run.space_id, None)

    async def _step(self, run, now):
        if self.runs.get(run.space_id) is not run:
            return
        players = [p for pid in run.homes if self.by_pid.get(pid) is run
                   and (p := self._player(pid)) is not None]
        if run.jinling:
            from .p11_guild_bandit_pve import step_jinling
            return await step_jinling(self, run, players, now)
        if run.mode in TRIALS:
            for p in players:
                await self._record_clear(run, p)
        if run.mode in WEEKLY_ROOMS and week_start(self.world.tw, now) > run.started:
            run.deadline = min(now, run.deadline)
        if run.phase == START:
            if run.mode == GUEST and now >= run.deadline:
                run.phase, run.cleared_at = PASS, run.deadline
                run.deadline += self.world.tw.get('guild_guest_fuben', 1)['jiesuan_time']
            elif (now >= run.deadline or (players and len(players) == len(run.homes)
                                         and all(p.combat.dead for p in players))):
                run.phase = PARTIAL if run.previous else FAIL
            else:
                while run.minions and run.minions[0][0] <= now:
                    _, serial, number, yaw = run.minions.pop(0)
                    run.release(self.world, serial, number, yaw, 1, now)
                return
        if run.mode in TRIALS:
            if run.phase == PASS and now < run.deadline:
                return
            if run.phase == PASS:
                run.phase = GIVEUP
            if run.mode == SOLO and run.phase in (GIVEUP, MAX_PASS) and now < run.deadline:
                return
        for p in players:
            await self._finish(run, p)
            if run.mode != GUEST or now >= run.deadline or run.phase == FAIL:
                await self._leave(run, p)

    async def _stop(self, run, player, *, explicit=False, take=None):
        pid = _pid(player)
        if run.mode == TEAM and not explicit and pid != run.leader:
            return
        if run.mode in TRIALS:
            if run.phase == PASS:
                await self._step(run, self.clock())
                if self.by_pid.get(pid) is not run:
                    return
                run.phase = GIVEUP
                if run.mode == SOLO and not explicit:
                    run.deadline = int(self.clock()) + self.world.tw.get('dmj_single_param', 1)['last_decide']
                    async with player.lock:
                        await commit(self.world, player, f'giveup:{run.space_id.hex()}',
                                     lambda state, letters: state[SOLO].update(trial_state=GIVEUP))
                    return
            elif run.phase == START:
                run.phase = PARTIAL if run.previous else FAIL
            if run.mode == SOLO:
                await self._finish(run, player, take=take)
                return await self._leave(run, player)
            run.deadline = int(self.clock())
            return await self._step(run, self.clock())
        if run.phase == PASS or run.jinling:
            await self._finish(run, player)
        run.settled.add(pid)
        await self._leave(run, player)

    async def intercept(self, session, name, args):
        """Shared imp_instance dispatch. False means another manager owns the request."""
        world = self.world
        player = world.players.get(session.entity.guid)
        if not live(world, player) or player.session is not session:
            return False
        pid = _pid(player)
        vote, run = self.pending.get(pid), self.by_pid.get(pid)
        if name == 'rpc_fuben_vote_result':
            if not vote or not vote.vote_id or args[0] != vote.vote_id:
                return False
            async with self._lock:
                if not player.pending and self.pending.get(pid) is vote:
                    await self._vote(player, vote, *args)
            return True
        if name == 'apply_enter_space':
            scene, sid, control = args
            if type(scene) is not int or not (self.supported(scene) or scene == 2105):
                return False
            if player.pending:
                return True
            if sid or not isinstance(control, dict):
                await self._error(player, scene, 800078 if sid else ERR_INVALID)
                return True
            async with self._lock:
                if scene == world.tw.get('guild_guest_fuben', 1)['space_id']:
                    await self.guild_entry(player, scene, '')
                elif scene == 11000:
                    from .p11_guild_bandit_pve import enter_jinling, restore_jinling
                    async with self._restore_lock:
                        await restore_jinling(self)
                    await enter_jinling(self, player, control)
                else:
                    # The specialised start RPC is mandatory: no skipping team votes or payment.
                    await self._error(player, scene, ERR_INVALID)
            return True
        if not run:
            return False
        if name in ('apply_exit_space', 'apply_exit_from_team_dungeon', 'apply_quit_space'):
            async with self._lock:
                if not player.pending and self.instance_for_player(player) is run:
                    await self._stop(run, player, explicit=True)
            return True
        if name == 'apply_back_to_fuben_space' and args[0] == run.space_id:
            async with self._lock:
                if (not player.pending and self.by_pid.get(pid) is run
                        and not world.visits.is_dungeon(player.actor.body.spaceno)
                        and self.clock() < run.deadline and pid not in run.settled):
                    await self._enter(run, player, rejoin=True)
            return True
        return False

    async def _personal(self, player, name, args):
        world, now = self.world, int(self.clock())
        pid = _pid(player)
        root, base = owner(player, SOLO), owner(player, 'base')
        school, tier, cid = base['school'], root['duanwei'], player.session.char.id
        week = week_start(world.tw, now)
        if name == 'rpc_get_cur_dmj_rank_index':
            key, member = args
            if isinstance(key, bytes):
                key = key.decode('utf8', 'replace')
            keys = world.tw.get('rank_data', 60)['real_sub_tag']
            if member != pid or key not in (keys[0], keys[school]):
                return
            rank, _ = await world.app.db.chat(_rank, week, TEAM, 0 if key == keys[0] else school, 0, cid)
            return await send(player, 'rpc_get_trial_rank_avatar_data_back', {'rank': rank, 'rank_name': key})
        if name in ('rpc_dmj_skill_reset', 'rpc_dmj_skill_level_up'):
            reset = name == 'rpc_dmj_skill_reset'
            if player.combat.in_battle:
                code = 104342
            elif pid in self.by_pid or world.visits.is_dungeon(player.actor.body.spaceno):
                code = 235005
            else:
                result = []
                async with player.lock:
                    def train(state, letters):
                        result.append(train_skill(state, world.tw, None if reset else args[0], reset=reset))
                    await commit(world, player, f'train:{new_id().hex()}', train)
                code = result[0]
            return await send(player, 'single_dmj_do_event',
                              {'event': 2 if reset else 1, 'errcode': code, 'data': {}})
        rank, total = await world.app.db.chat(_rank, week, SOLO, school, tier, cid)
        code, data = 0, {}
        if name == 'trial_single_query_me_rank':
            event = 3
            data = {'rank': rank, 'total_num': total, 'total_rank': total}
        else:
            event = 4 if name == 'trial_single_decide_duanwei' else 5
            if base['level'] < world.tw.get('play_index', 274)['open_level']:
                code = 104364
            elif pid in self.by_pid or world.visits.is_dungeon(player.actor.body.spaceno):
                code = 10
            elif event == 4:
                tier = tier or choose_tier(world.tw, owner(player, 'attr')['XIUWEI'])
                if not tier:
                    code = 104364
            else:
                up, = args
                code = tier_error(world.tw, root, school, rank, total, up)
                if not code:
                    tier += 1 if up else -1
                    data['is_up'] = up
            if not code and tier != root['duanwei']:
                async with player.lock:
                    def change(state, letters):
                        r = state[SOLO]
                        r.update(duanwei=tier, trial_week_max_level=0)
                        if event == 5:
                            r['duanwei_up_ts' if up else 'duanwei_down_ts'] = now
                            if 'fuben_shop' in state:
                                state['fuben_shop']['jf_level_up_time'] = now
                    await commit(world, player, f'tier:{new_id().hex()}', change)
        await send(player, 'rpc_trial_single_back', {'event': event, 'errcode': code, 'data': data})

    async def request(self, session, name, args):
        from . import p11_guild_bandit_pve as guild_pve
        async with self._lock:
            player = self.world.players.get(session.entity.guid)
            if (not live(self.world, player) or player.session is not session
                    or player.pending or not player.actor.properties.has_root(TEAM)):
                return
            pid = _pid(player)
            run = self.by_pid.get(pid)
            if run:
                await self._step(run, self.clock())
            if player.pending:
                return
            await self._cycle(player)
            run = self.by_pid.get(pid)
            if name == 'rpc_start_choose_level_by_leader':
                return await self._choose(player)
            if name == 'rpc_giveup_choose_level':
                # damijing_entrance._give_up:266 rejects an existing vote with
                # rpc_fuben_vote_result(vote_id, VOTE_REJECT), never this ticketless RPC.
                vote = self.pending.get(pid)
                if vote and vote.mode == TEAM and not vote.vote_id:
                    await self._cancel(vote, nickname=owner(player, 'base')['nickname'])
            elif name in ('rpc_trial_select_level', 'rpc_trial_single_enter_space'):
                mode = TEAM if name == 'rpc_trial_select_level' else SOLO
                return await self._select(player, mode, args[0])
            elif name == 'rpc_dmj_single_level':
                if run and run.mode == SOLO and self.instance_for_player(player) is run:
                    await send(player, 'rpc_trial_single_cur_level_back', {'level': run.level})
            elif name in ('rpc_trial_giveup', 'rpc_trial_single_giveup', 'rpc_dmj_single_update_state'):
                mode = TEAM if name == 'rpc_trial_giveup' else SOLO
                if run and run.mode == mode and self.instance_for_player(player) is run:
                    await self._stop(run, player, explicit=name == 'rpc_dmj_single_update_state')
            elif name == 'rpc_dmj_single_failed':
                if run and run.mode == SOLO and (player.combat.dead or self.clock() >= run.deadline):
                    await self._step(run, self.clock())
            elif name == 'rpc_dmj_single_set_resume_reward_num':
                if (run and run.mode == SOLO and run.phase in (GIVEUP, MAX_PASS)
                        and type(args[0]) is bool and self.instance_for_player(player) is run):
                    await self._stop(run, player, explicit=True, take=args[0])
            elif name == 'rpc_dmj_set_resume_reward_num':
                if pid in self.pending and self.pending[pid].mode == TEAM and type(args[0]) is bool:
                    async with player.lock:
                        await commit(self.world, player, f'opt:{new_id().hex()}',
                                     lambda state, letters: state[TEAM].update(is_resume_reward=args[0]))
            elif name in guild_pve.GUILD_CALLS:
                await guild_pve.guild_request(self, player, name, args)
            else:
                await self._personal(player, name, args)
