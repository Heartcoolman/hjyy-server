"""TW 63.1.1.79 登剑阁 and 门派比武 reads. server-only draft.

fair_lunjian_service.py:186–196 calls match/remove/reward(type) and
collect_teji(no, player_pos). fair_lunjian_match_1v1.py:256 and
fair_lunjian_team.py:602 check linked play_index, team size/leader/roster
and school uniqueness. common/consts/battle_team.py uses strings '1v1'/'3v3'.
fair_lunjian_service.py:411 compares common.errcode.ERR_OK (0), whereas
battle_team_event uses battle_team.ERR_OK (1). The result comes through
arena_do_event, never through an incoming result or damage report.
"""
import math
from random import SystemRandom
import time
from uuid import uuid4

from hjyy.config import ROOT as PROJECT_ROOT
from hjyy.protocol.entity_id import new_id
from hjyy.storage import guild as store
from hjyy.sync.growth import INTEGERS, STATS
from hjyy.sync.schema import View
from . import airwalls, battle_effects, day_play, equipment, growth, lunjian, p11_treasure_guild_war as treasure
from .formula import evaluate
from .movement import movement_delivery

ROOT = 'fair_lunjian'
SINGLE, TEAM = '1v1', '3v3'
MODES = (SINGLE, TEAM)
# pvp_battle[22,23] are single-round 3v3/1v1 at 1005. Their spawn polygons
# enclose fair_lunjian_teji[1].pos_a/b, unlike the 1066 variants.
# SERVER_DRAFT_POLICY: the server-side mode -> arena selector is not archived.
PROFILES = {TEAM: 22, SINGLE: 23}
RANDOM = SystemRandom()

# common/errcode.py and common/consts/battle_team.py.
INVALID, LOW, CLOSED, DB_ERROR, FULL = 3, 112006, 109097, 2, 30
BUSY, NOT_WORLD, NO_CLUB, TEAM_SIZE, NOT_LEADER = 108331, 108332, 108333, 108334, 108335
NO_TEAM, WRONG_TEAM, TOO_FEW, NOT_QUEUED, TAKEN = 108336, 108337, 108338, 108339, 108340
TEAM_TYPE, NOT_FIGHTING, NO_SLOT, BAD_TEJI = 108608, 108612, 108613, 108614
FAR, SAME_SCHOOL, DUPLICATE, IN_TEAM = 108671, 108672, 108682, 108827

# battle_team_config[1] (HD/bin_table/index24#34). Single entrance/cost
# constants verified in FairLunJianCreateTeamNew._confirm_create:137 and
# FairLunjianService._handle_create_team:255; money_type=3 is base.gold.
TEAM_CONFIG = 'battle_team_config'
NAME_LIMIT, INVITE_TIMEOUT = 9, 20  # create_team_new:35, team_confirm:3156
TEAM_EVENTS = dict(battle_team_create=6, battle_team_invite=1001,
                   battle_team_deal_invite=1003, leave_battle_team=10,
                   battle_team_kick=11, change_battle_team_leader=5)
SCHEMA = (PROJECT_ROOT / 'migrations' / '010_p11_fair_lunjian.sql').read_text()


class Reject(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(condition, code=INVALID):
    if not condition:
        raise Reject(code)


def text(value):
    if type(value) is bytes and len(value) <= 128:
        try:
            return value.decode()
        except UnicodeDecodeError:
            return ''
    return value if type(value) is str and len(value) <= 128 else ''


def mode(value):
    key = text(value)
    require(key in MODES)
    return key


def suffix(key):
    return '_single' if key == SINGLE else ''


def play(tw, key):
    return tw.get(ROOT, 1)['open_level_link_gameplay' + suffix(key)]


def ignore_schedule(config):
    return getattr(config, 'mode', None) == 'debug' and getattr(config, 'ignore_pvp_schedule', False)


def check_entry(tw, key, bases, now, *, config=None):
    number = play(tw, key)
    row = tw.get('play_index', number)
    require(all(max(row['open_level'], row['require_level']) <= b['level'] <= 129
                for b in bases), LOW)
    require(ignore_schedule(config) or treasure.activity_open(tw, number, now), CLOSED)
    require(len(bases) == tw.get('pvp_battle', PROFILES[key])['battle_num'], TEAM_SIZE)
    require(len({b['school'] for b in bases}) == len(bases), SAME_SCHOOL)
    for base in bases:
        template_key(tw, base)
    require(len({lunjian.level_map(tw, b['level']) for b in bases}) == 1, TEAM_TYPE)


def template_key(tw, base):
    """TW mixed keys: 1..9 or (关山, pre-conversion school), never the integer 10."""
    school = base['school']
    key = (school, base.get('old_school', 0)) if school in tw.rows[
        'second_school_base_config'] else school
    require(key in tw.rows['fair_lunjian_equip'] and key in tw.rows['fair_lunjian_diamond'],
            TEAM_TYPE)
    return key


def gemstone_index(tw):
    # pvp_battle.gem_ids includes expiring stones and lacks defence gems.
    # The fair table holds gem_prop, not inventory item numbers.
    return {(row['gem_prop'], row['gem_level']): no
            for no, row in tw.rows['stuff_items'].items()
            if row.get('gem_prop') and row.get('gem_level') and not row.get('is_temporary')
            and not row.get('stone_add_buff') and not row.get('gem_level_skip')}


def loadout(tw, base, gems=None):
    """Ephemeral replacement for all twelve worn items, including all 72 slots.

    TW fair_lunjian_equip.cloth1..12 and fair_lunjian_diamond.partN_gem
    are identified by school. Equipment._entry checks Equip.init_base_attr:190.
    SERVER_DRAFT_POLICY: no archived instance roll. Give both sides the upper
    endpoint of each native range, no enhance/refine, normal gem_level_max
    from the garment. Fair socket arrays take precedence over everyday
    diamond_mode restrictions. None of these items has an inventory identity.
    """
    key = template_key(tw, base)
    config = tw.get('fair_lunjian_equip', key)
    stones = tw.get('fair_lunjian_diamond', key)
    gems = gemstone_index(tw) if gems is None else gems
    worn = {}
    for slot in range(1, 13):
        row = tw.get('equips', config[f'cloth{slot}'])
        require(row['subtype'] == slot, DB_ERROR)
        item = equipment._entry(row, {k: row.get(k + '_MAX') for k in equipment.ATTRS})
        props = stones[f'part{slot}_gem']
        require(len(props) == 6, DB_ERROR)
        item['diamond_info'] = {i: gems[prop, row['gem_level_max']]
                                for i, prop in enumerate(props, 1)}
        worn[slot] = item
    return worn


def book_bonuses(tw, properties, base, now):
    """SecretBookService:82–104,161 and avatar/secret_book:304,358.

    Snapshot only the selected owned ID -> slot mapping. The local policy
    takes the equipment delta of valid_attrs at the owned level. Neither
    unrelated collection (_GET), refinement nor normal plan slots enter
    the shared template. No fair-specific level override is archived.
    """
    from . import secret_book
    fair = properties.snapshot_root(ROOT, View.OWNER)
    mapping = fair.get('battle_secret_books')
    if not fair.get('has_set_secret_book') or not mapping:
        return {}
    books = properties.snapshot_root('secret_book', View.OWNER)
    chosen = {}
    for key, slot in mapping.items():
        book = books.get(key)
        if not book or book.get('ID') != key:
            return {}
        expiry = book.get('expire_ts', -1)
        if expiry != -1 and expiry <= now:
            continue
        chosen[key] = dict(book, equiped=slot)
    if not chosen:
        return {}
    trial = {'base': base, 'secret_book': chosen}
    if secret_book.plan_save(trial, tw, 1, {k: mapping[k] for k in chosen}):
        return {}
    wearing = secret_book.bonuses(trial, tw)
    for book in secret_book._book_items(chosen).values():
        book['equiped'] = 0
    owned = secret_book.bonuses(trial, tw)
    return {k: v - owned.get(k, 0) for k, v in wearing.items()
            if k in secret_book.BOOK_FIELDS and v != owned.get(k, 0)}


def normalized(tw, base, level, *, worn=None, books=None):
    """Re-evaluate growth using only the shared level, school and room gear.

    A bare school preview may lack old_school. It cannot enter the fair queue
    until template_key can resolve the real conversion. Pass {} for a mode
    without the fair gear replacement (e.g. 生死剑冢).
    """
    if worn is None and (base['school'] not in tw.rows['second_school_base_config']
                         or base.get('old_school')):
        worn = loadout(tw, base)
    school = base['school']
    info = dict(school=school, level=level, old_school=base.get('old_school', 0))
    school_level, rebirth = growth.school_keys(tw, info)
    inputs = dict(school=school, school_level=school_level, school_rebirth=rebirth,
                  level=level, ID1=1, F_NAILI_QG_Value=0, _HP_INPUT=1)
    if worn:
        bonuses = equipment.bonuses({equipment.WORN: worn}, tw)
        inputs.update({'EQUIP_' + key: value for key, value in bonuses.items()})
    if books:
        inputs.update({'BOOK_' + key: value for key, value in books.items()})
    computed = evaluate(tw, 'player', (*INTEGERS, *STATS), inputs)
    # Match growth.recalculate's wire types. HP_MAX is an integer for avatars.
    values = {key: int(computed[key]) for key in INTEGERS}
    values.update({key: float(computed[key]) for key in STATS})
    values.update(level=level, old_school=info['old_school'], m_school=school)
    for resource in ('HP', 'MP', 'GP'):
        values[resource] = int(values[resource + '_MAX'])
    return values


def normalized_skill(tw, cast):
    # SERVER_DRAFT_POLICY: same native first skill level for both sides.
    # If no matching skill_dmg row exists never fall back to a real gear bonus.
    main = cast.row.get('main_skill', cast.row['id'])
    return tw.rows['skill_dmg'].get(f'{main}_1')


# Locked equip_skill[17,18,43,68,69,74–77].with_skill_no_1 matches
# fair_lunjian_teji_effect.no and buffs["<no>_1"]. Values live in buffs.
# Trigger ratios and durations are literal skill_description_1 fields.
PASSIVES = frozenset((11271, 11281, 11331, 11341, 11351, 11361))
# equip_skill[2,6,9,10,15].skill_description_1 and their with_skill_no_1.
TRIGGERS = frozenset((10081, 10121, 10151, 10161, 10211))
ON_DAMAGE = {10241: .30, 11021: .15}  # 外/内破甲
ON_HEAL = {10231: .50}                # 醍醐灌顶


def teji_pool(tw, rng=RANDOM):
    """fair_lunjian_buff_manager._update_teji:41 indexes position starting at 0."""
    row = tw.get('fair_lunjian_teji', 1)
    # SERVER_DRAFT_POLICY: mirror the same draw and only offer implemented
    # level-one skills. Higher levels and unverified trigger types stay out.
    supported = PASSIVES | ON_DAMAGE.keys() | ON_HEAL.keys() | TRIGGERS
    skills = {no for config in tw.rows['equip_skill'].values()
              for no in config.get('with_skill_no_1', ())
              if no in supported and no in tw.rows['fair_lunjian_teji_effect']
              and f'{no}_1' in tw.rows['buffs']}
    slots = range(min(len(row['pos_a']), len(row['pos_b'])))
    return dict(zip(sorted(skills), rng.sample(slots, min(len(skills), len(slots)))))


def open_barriers(world, room):
    barriers = list(world.tw.get('pvp_battle', PROFILES[room.key])['barrier'])
    airwalls.ledger(world).remove((room.scene, room.raw), barriers)
    return barriers


def activate(tw, room, member):
    for no in member.selected & PASSIVES:
        battle_effects.apply(member.effects, tw, no, room.starts, room.scene, battle=True)


def proc(tw, room, source, target, healed, now, rng=RANDOM):
    # buffs.apply refreshes (does not stack) these three timed effects.
    for no, chance in (ON_HEAL if healed else ON_DAMAGE).items():
        if no in source.selected and rng.random() < chance:
            battle_effects.apply(target.effects, tw, no, now, room.scene, duration=8, battle=True)


def strike_bonus(source, target, hit):
    """Use only the confirmed critical outcome and health before damage."""
    amount = hit.amount
    if 10121 in source.selected and target.hp > target.maximum * .8:
        amount = int(amount * 1.2)
    if hit.critical and 10081 in source.selected:
        amount += int(target.maximum * .02)
    return amount


def recover_damage(room, source, target, inflicted, now, rng=RANDOM):
    # Calculate drain from damage actually dealt (never overkill). A victim
    # cannot transfer HP to another dead participant or revive a teammate.
    if (10151 in source.selected and now >= source.cooldowns.get(10151, 0)
            and rng.random() < .50):
        source.hp = min(source.maximum, source.hp + int(inflicted * .60))
        source.cooldowns[10151] = now + 10
    if not target.hp:
        if 10161 in source.selected:
            source.hp = min(source.maximum, source.hp + int(source.maximum * .10))
        if 10211 in target.selected:
            for ally in room.side(target.camp):
                if ally is not target and ally.hp and not ally.left:
                    ally.hp = min(ally.maximum, ally.hp + int(ally.maximum * .15))


def location(value):
    return (type(value) in (tuple, list) and len(value) == 3 and
            all(type(v) in (int, float) and math.isfinite(v) for v in value))


def collect(tw, member, number, reported, now, starts):
    require(type(number) is int and location(reported))
    require(now < starts, NOT_FIGHTING)
    require(number not in member.selected, DUPLICATE)
    require(number in member.available, BAD_TEJI)
    row = tw.get('fair_lunjian_teji', 1)
    pos = row['pos_a' if member.camp == 1 else 'pos_b'][member.available[number]]
    # A reported matching position is not evidence that the avatar is there.
    require(math.dist(pos, member.player.actor.body.position) <= row['radius'], FAR)
    require(math.dist(pos, reported) <= row['radius'], FAR)
    # SERVER_DRAFT_POLICY: use equip_teji_config[1].equip_skills_num as
    # an upper bound until the temporary per-slot rules are established.
    require(len(member.selected) < tw.get('equip_teji_config', 1)['equip_skills_num'], NO_SLOT)
    member.selected.add(number)
    del member.available[number]
    return dict(teji_no=number, effect_no=tw.get('fair_lunjian_teji_effect', number)['get_effect'])


def score(tw, before, allied, enemy, outcome):
    """avatar/fair_lunjian.py:91–110 uses K both ways (ordinary duels use K_lose)."""
    if not outcome:
        return before
    expected = 1.0 / (1 + 10 ** ((enemy - allied) / 400.0))
    band = lunjian.k_row(tw, before)
    require(band, DB_ERROR)
    k = band[1]
    return max(0, min(3000, int(before + k * (int(outcome > 0) - expected))))


def _advance(tw, row, outcome):
    # client/util/util.parse_win_tag:1376 reads stage*30 + level*10 + circle.
    # fair_lunjian_left_widget: MAX_LEVEL=2, MAX_CIRCLE=10, LEVEL_STAGE=5.
    # SERVER_DRAFT_POLICY: one circle per decisive game, protected at lock_rank.
    # Hero leaderboard promotion is not inferred from the number of games.
    scale = 10 * len(tw.rows['fair_lunjian_sub_stage'])
    previous = row.get('win_tag', scale)
    boundary = tw.get(ROOT, 1)['lock_rank'] * scale
    floor = boundary if previous >= boundary else scale
    tag = max(floor, min(max(tw.rows['fair_lunjian_stage']) * scale, previous + outcome))
    row.update(last_win_tag=previous, win_tag=tag, map_level=tag // scale,
               max_map_level=max(row.get('max_map_level', 1), tag // scale),
               combo_win=(row.get('combo_win', 0) + 1 if outcome > 0 else 0),
               games=row.get('games', 0) + 1, wins=row.get('wins', 0) + int(outcome > 0))
    return tag // scale


def refresh(data, tw, now):
    root = data[ROOT]
    for end in ('', '_1'):
        then = root['last_finish_time' + end]
        lunjian.refresh_day(root, tw, now, end)
        if root['last_finish_time' + end] > then:
            data['p11_pvp']['bonus_' + (SINGLE if end else TEAM)] = {}
    # avatar/arena.py:55, top_limit_wanfa[3]. Same shared week as ordinary 论剑.
    arena = data['arena']
    if now >= arena['arena_score_refresh_time']:
        arena['arena_score_refresh_time'] = lunjian.next_week(now)
        for name in ('week_arena_score', 'fair_lunjian_week_arena_score',
                     'buy_week_arena_score', 'lunjian_week_arena_score'):
            arena[name] = 0


def outcome(tw, data, key, report):
    """Read only a durable server verdict; a client cannot supply any of these values."""
    now, result = report['finished'], report['result']
    conf, root = tw.get(ROOT, 1), data[ROOT]
    refresh(data, tw, now)
    row = data['p11_pvp'][key]
    season = tw.get('lunjian_season', 1)
    # FairLunjianService.get_next_season_time:517, use the TW game
    # day's month so 00:00–04:59 on the first still belongs to the old one.
    local = day_play.game_day(tw, now)
    row['season'] = max(row.get('season', 0), (local.year * 12 + local.month - 1) // season['duration'])
    before = row.get('score', tw.get('lunjian', 1)['init_score'])
    new = score(tw, before, report['allied'], report['enemy'], result)
    row.update(score=new, delta_score=new-before)
    root['score'] = new
    stage = _advance(tw, row, result)
    end = '_1' if key == SINGLE else ''
    last = root['last_finish_time' + end]
    if last and local < day_play.game_day(tw, last):
        return 0, ()
    total = 'day_finish_num' + end
    root[total] += 1
    root['last_finish_time' + end] = max(last, int(now))
    if root[total] == conf['daily_total_reward_times' + suffix(key)]:
        # Freeze the daily roll in the same transaction as the fifth result.
        # A full bag, roster change, or reconnect must not reroll this pack.
        payload = treasure._roll(tw, conf['daily_total_reward' + suffix(key)])
        data['p11_pvp']['bonus_' + key] = {
            'gold': payload['gold'], **{str(n): qty for n, qty in payload['stuffs']}}
    if root[total] > conf['daily_reward_times' + suffix(key)]:
        return 0, ()
    field = ('_fail' if result < 0 else '_equal' if not result else '') + suffix(key)
    limit = tw.get('top_limit_wanfa', 3)
    arena = data['arena']
    amount = conf['daily_reward_hero_score' + field][stage - 1]
    amount = min(amount, max(0, limit['max'] - arena['fair_lunjian_week_arena_score']))
    arena['fair_lunjian_week_arena_score'] += amount
    arena['arena_score'] += amount
    return amount, (conf['daily_reward' + field][stage - 1],)


def claim(world, data, key, now):
    """The 5-match bonus is separate from the weekly arena currency ceiling."""
    tw, root = world.tw, data[ROOT]
    refresh(data, tw, now)
    cfg = tw.get(ROOT, 1)
    end = '_1' if key == SINGLE else ''
    require(lunjian.refresh_day(root, tw, now, end), TOO_FEW)
    require(root['day_finish_num' + end] >= cfg['daily_total_reward_times' + suffix(key)], TOO_FEW)
    require(not root['has_reward' + end], TAKEN)
    reward = cfg['daily_total_reward' + suffix(key)]
    # rewards[46044,46045] contain gold and normal stacks; level addons
    # start at 130. Mark only after every grant succeeds.
    require(data['base']['level'] <= 129, LOW)
    bonus = data['p11_pvp']['bonus_' + key]
    require('gold' in bonus, DB_ERROR)
    require(data['base'].get('gold', 0) + bonus['gold'] < 2**63, FULL)
    payload = dict(gold=bonus['gold'], stuffs=[(int(n), q) for n, q in bonus.items() if n != 'gold'])
    try:
        treasure._grant(data, tw, payload)
    except ValueError as exc:
        raise Reject(FULL) from exc
    bonus.clear()
    root['has_reward' + end] = 1
    return reward


def select_schools(tw, data, now):
    """SchoolPlayService.get_pvp_schools:185 reads school_pvp.select_schools.

    play_index[42] says two schools each day, confirmed by school_pvp[1].
    SERVER_DRAFT_POLICY: stable rotating pairs in school_show key order,
    shared across all local players on the same TW game day. No NPC scores.
    """
    count = tw.get('school_pvp', 1)['school_num']
    root = data['school_pvp']
    day = day_play.game_day(tw, now)
    schools = sorted(tw.rows['school_show'])
    chosen = root['select_schools']
    if root['day_time'] and day_play.game_day(tw, root['day_time']) > day:
        return list(chosen)
    if (not root['day_time'] or day_play.game_day(tw, root['day_time']) != day
            or len(chosen) != count or len(set(chosen)) != count or not set(chosen) <= set(schools)):
        require(0 < count <= len(schools), 800004)
        first = day.toordinal() * count % len(schools)
        chosen = [schools[(first + offset) % len(schools)] for offset in range(count)]
        root.update(day_time=int(now), select_schools=chosen)
    return list(chosen)


def team(db, pid):
    return db.execute('SELECT t.tid,t.name,t.leader FROM p11_teams t JOIN p11_arena_members m '
                      'ON m.tid=t.tid WHERE m.pid=?', (pid,)).fetchone()


def roster(db, pid):
    result = team(db, pid)
    if not result:
        return None
    tid, name, leader = result
    members = list(db.execute('SELECT pid,nickname,school,level,body_type,hostnum FROM '
                              'p11_arena_members WHERE tid=? ORDER BY rowid', (tid,)))
    return tid, name, leader, members


def _add(db, tid, pid, base, capacity):
    require(not team(db, pid), 108626)
    require(db.execute('SELECT count(*) FROM p11_arena_members WHERE tid=?', (tid,)).fetchone()[0]
            < capacity, 108627)
    db.execute('INSERT INTO p11_arena_members VALUES (?,?,?,?,?,?,?)',
               (pid, tid, base['nickname'], base['school'], base['level'], base['body_type'],
                base['server_hostnum']))


def check_name(db, pid, name):
    require(not team(db, pid), 108626)
    require(not db.execute('SELECT 1 FROM p11_teams WHERE name=?', (name,)).fetchone(), 108647)


def create(db, tid, pid, name, now, base, capacity):
    check_name(db, pid, name)
    db.execute('INSERT INTO p11_teams VALUES(?,?,?,?)', (tid, name, pid, now))
    _add(db, tid, pid, base, capacity)


def join(db, pid, leader, tid, base, capacity):
    row = team(db, leader)
    require(row and row[0] == tid and row[2] == leader, 108643)
    _add(db, tid, pid, base, capacity)


def remove_or_transfer(db, pid, action, target):
    row = roster(db, pid)
    require(row, 108624)
    tid, _, leader, members = row
    if action == 'leave_battle_team':
        require(pid != leader or len(members) == 1, 108635)
        target = pid
    else:
        require(leader == pid, 108629)
        require(target != pid and target in {m[0] for m in members}, 108632)
    if action == 'change_battle_team_leader':
        db.execute('UPDATE p11_teams SET leader=? WHERE tid=?', (target, tid))
    else:
        db.execute('DELETE FROM p11_arena_members WHERE pid=? AND tid=?', (target, tid))
        if len(members) == 1:
            db.execute('DELETE FROM p11_teams WHERE tid=?', (tid,))
    return [m[0] for m in members]


def team_key(tid):
    """Two unsigned 48-bit halves for the private int64 score ledger."""
    require(type(tid) is bytes and len(tid) == 12, DB_ERROR)
    return dict(team_hi=int.from_bytes(tid[:6], 'big'), team_lo=int.from_bytes(tid[6:], 'big'))


def current_stats(ledger, key, tid):
    stats = ledger[key]
    if key == TEAM and not team_key(tid).items() <= stats.items():
        return {}
    return stats


def projection(world, data, pid, record):
    """Use raw IDs in storage and only active wire IDs in the client roster."""
    wire = world.app.codec.wire
    base, ledger = data['base'], data['p11_pvp']
    root = data['battle_team']
    capacity = world.tw.get(TEAM_CONFIG, 1)['team_3v3_num']
    for key in MODES:
        if key == TEAM:
            if not record:
                root['battle_team_3v3'] = dict(team_id=b'', leader_id=b'', capacity=capacity,
                                               members=[], players_base={}, base={}, combo_win=0)
                continue
            tid, name, leader, members = record
        else:
            tid = leader = pid
            name = base['nickname']
            members = [(pid, name, base['school'], base['level'], base['body_type'],
                        base['server_hostnum'])]
        stats = current_stats(ledger, key, tid)
        ranking = dict(battle_team_score=stats.get('score', world.tw.get('lunjian', 1)['init_score']),
                       win_tag=stats.get('win_tag', 30), last_win_tag=stats.get('last_win_tag', 30),
                       map_level=stats.get('map_level', 1), delta_score=stats.get('delta_score', 0),
                       max_map_level=stats.get('max_map_level', 1), battle_team_name=name,
                       combo_win=stats.get('combo_win', 0), team_id=wire(tid))
        profiles = {}
        for raw, nickname, school, level, body, server in members:
            ident = wire(raw)
            profiles[ident] = dict(pid=ident, nickname=nickname, school=school, level=level,
                                   body_type=body, hostnum=server, server_hostnum=server,
                                   # The owner receives this snapshot before connection registration.
                                   online=int(raw == pid or ident in world.teams.connections), locked=False)
        root['battle_team_' + key] = dict(team_id=wire(tid), leader_id=wire(leader),
                                          capacity=capacity if key == TEAM else 1,
                                          members=list(profiles), players_base=profiles,
                                          base=ranking, combo_win=ranking['combo_win'])


async def update_team_locked(world, player, *, now=None, on_login=False):
    pid = player.session.char.id
    record = await world.app.db.chat(roster, pid)
    now = time.time() if now is None else now
    if on_login:
        # prepare() already refreshed the period and roster. Reconcile changes
        # during login without creating a new durable revision for a read.
        state = player.actor.properties
        preview = dict(base=state.snapshot_root('base', View.OWNER),
                       p11_pvp=state.snapshot_root('p11_pvp', View.STORE), battle_team={})
        projection(world, preview, pid, record)
        root = state.snapshot_root(ROOT, View.OWNER)
        arena = state.snapshot_root('arena', View.OWNER)
        due = any(root['last_finish_time' + suffix]
                  and day_play.game_day(world.tw, root['last_finish_time' + suffix])
                  < day_play.game_day(world.tw, now) for suffix in ('', '_1'))
        if (not due and now < arena['arena_score_refresh_time']
                and state.snapshot_root('battle_team', View.OWNER) == preview['battle_team']):
            return record

    def mutate(data):
        refresh(data, world.tw, now)
        projection(world, data, pid, record)
        return b'p11-team'

    receipt = await world.change_locked(player, uuid4().hex, mutate)
    await world.app.db.delivered(receipt)
    return record


def _valid_peer(world, player):
    require(player is not None and world.players.get(player.actor.guid) is player
            and player.session.state == 'IN_GAME' and not player.pending, NOT_WORLD)
    data = player.actor.properties.snapshot_root('base', View.OWNER)
    require(data['level'] >= world.tw.get(TEAM_CONFIG, 1)['team_3v3_join_level'], LOW)
    return data


def _ident(world, key):
    require(type(key) is bytes)
    try:
        return world.app.codec.parse(key)
    except ValueError as exc:
        raise Reject(INVALID) from exc


async def team_request(world, player, action, args, now, hub):
    """Serialize roster edits against the same hub that claims arena entries.

    Player locks are never nested. Membership is authoritative in SQLite.
    Invite expiry uses the server's clock. A stale invite to a disbanded or
    transferred team cannot recreate it or bypass the five-member limit.
    """
    from .p11_battlefield import busy
    db = world.app.db
    pid, wire = player.session.char.id, world.app.codec.wire
    require(not busy(world, player), BUSY)
    conf = world.tw.get(TEAM_CONFIG, 1)
    capacity = conf['team_3v3_num']
    changed = [pid]
    info = dict(battle_team_type=TEAM, pid=wire(pid))
    notice = None
    async with player.lock:
        base = _valid_peer(world, player)
        if action == 'battle_team_create':
            require(base['level'] >= conf['team_3v3_create_level'], LOW)
            require(conf['money_type'] == 3, DB_ERROR)
            price = conf['money_num']
            value, = args
            require(type(value) is dict and text(value.get('type', value.get(b'type'))) == TEAM)
            name = text(value.get('name', value.get(b'name'))).strip()
            require(0 < len(name) <= NAME_LIMIT and name.isprintable(), 108636)
            require(base.get('gold', 0) >= price, 108637)
            await db.chat(check_name, pid, name)
            tid = new_id()

            def debit(data):
                require(data['base'].get('gold', 0) >= price, 108637)
                data['base']['gold'] -= price
                return b'p11-team-create'

            def insert(conn, entity, saved):
                require(entity == pid, DB_ERROR)
                create(conn, tid, entity, name, int(now), base, capacity)

            receipt = await world.change_locked(player, 'p11:team:' + tid.hex(), debit,
                                                extra_commit=insert)
            await db.delivered(receipt)
            info['team_id'] = wire(tid)
        elif action == 'battle_team_invite':
            target = _ident(world, args[0])
            require(target != pid)
            row = await db.chat(roster, pid)
            require(row and row[2] == pid, 108629)
            require(len(row[3]) < capacity, 108627)
            peer = world.teams.active(wire(target))
            other = _valid_peer(world, peer)
            require(not busy(world, peer), BUSY)
            require(not await db.chat(team, target), 108626)
            hub.invites[target, pid] = (row[0], now + INVITE_TIMEOUT)
            # team_confirm._on_battle_team_invite_notify:3156.
            invite = dict(pid=wire(pid), nickname=base['nickname'], team_id=wire(row[0]),
                          battle_team_name=row[1], battle_team_type=TEAM)
            notice = peer, 5001, dict(invite=invite)
            info.update(pid=wire(target), nickname=other['nickname'])
            changed = []
        elif action == 'battle_team_deal_invite':
            leader = _ident(world, args[0])
            option = text(args[1])
            require(option in ('0', '1'))
            invite = hub.invites.pop((pid, leader), None)
            require(invite, 108643)
            require(now < invite[1], 108642)
            peer = world.teams.active(wire(leader))
            _valid_peer(world, peer)
            info.update(opt=option, nickname=base['nickname'], team_id=wire(invite[0]))
            if option == '0':
                require(not busy(world, peer), BUSY)
                await db.chat(store.atomic, join, pid, leader, invite[0], base, capacity)
                changed = [m[0] for m in (await db.chat(roster, pid))[3]]
            else:
                changed = []
            notice = peer, 5003, info
        else:
            target = _ident(world, args[0]) if args else pid
            peer = world.teams.active(wire(target))
            require(peer is None or not busy(world, peer), BUSY)
            changed = await db.chat(store.atomic, remove_or_transfer, pid, action, target)
            info['pid'] = wire(target)

    for raw in changed:
        peer = world.teams.active(wire(raw))
        if peer is None:
            continue
        async with peer.lock:
            if world.teams.active(wire(raw)) is peer:
                await update_team_locked(world, peer, now=now)
                async with movement_delivery(peer.session):
                    await world.flush_owner(peer)
    if notice:
        peer, event, payload = notice
        async with movement_delivery(peer.session):
            await peer.session.reply('battle_team_event', event, 1, payload)
    return info
