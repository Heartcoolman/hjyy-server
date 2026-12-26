"""TW 63.1.1.79 sect extension. server-only draft. See M3_WAVE_B2_SPEC.md.

Read paths (hexm/common/zongmen_components):
imp_zongmen_book:37-135 learn_status, study time and luck, cg_task.
imp_zongmen_disciple:31-35,124-139,330-361,445-510 power, yanwu, books, mood.
imp_zongmen_team:53-66,131-153,206-234 minimum power, formation, capacity and HP.
imp_zongmen_random_event:75-109,134-151,177-221 event type limits, timers and costs.
imp_zongmen_npc_event:21-50 owner, event type, event id and timestamp.
Errors from errcode, zongmen_{book,team,disciple}_consts. Caller owns the
detached checkpoint. No request can set an expiry, item price or battle result.
"""
from collections import Counter
from datetime import datetime
import math
import random
from time import time as clock

from hjyy.protocol.entity_id import new_id
from hjyy.sync import b2_zongmen as fields
from hjyy.sync.live import FieldError
from hjyy.sync.zongmen import ROOT, disciple_levels
from hjyy.sync.zongmen_draw import CARDS
from . import item_routing, zongmen, zongmen_buildings as bd, zongmen_tasks
from .zongmen_buildings import Refused
from .zongmen_cultivate import LEADER, TRAIN_HALL

# SERVER_DRAFT_POLICY: purchases reset on the TW refresh day. Costs are committed
# at start and interruption cancels unearned progress. Solo resource arrival uses
# the table arrival award once. No fabricated scouting, battlefield or tower wins.
_RNG = random.SystemRandom()
STUDY, TRANSFER, TRAIN = 'study', 'cg', 'yanwu'
BUSY = 150333
INVALID = 209808
CLOSED = 209912
NOT_IDLE = 209824


def check(condition, code=INVALID, reason='invalid_request'):
    if not condition:
        raise Refused(code, reason)


def numbers(*values):
    check(all(type(v) is int for v in values))


def key(value):
    if isinstance(value, bytes):
        value = value.decode('ascii', 'replace')
    check(type(value) is str and value.isascii() and value)
    return value


def uid():
    return new_id().hex()


def _book_cap(tw, book):
    level = tw.rows['disciple_prop_misc'][1]['book_max']
    number = tw.rows['zongmen_gongfa_book_items'][book]['book_no']
    return tw.rows['disciple_book_exp'][number, level]['need_exp']


def _book_gain(tw, rec, book, amount):
    exp = rec.setdefault('book_exp_data', {})
    exp[book] = min(_book_cap(tw, book), exp.get(book, 0) + amount)
    slots = rec.setdefault('use_book', {})
    if book not in slots.values():
        for pos, level in enumerate(tw.rows['disciple_prop_misc'][1]['book_level']):
            if pos not in slots and rec['level'] >= level:
                slots[pos] = book
                break


def _train_gain(tw, rec, amount):
    levels = tw.rows['disciple_upgrade_exp']
    exp = amount + rec.get('exp', 0)
    while rec['level'] < max(levels):
        cost = levels[rec['level']]['character_exp']
        if exp < cost:
            break
        exp -= cost
        rec['level'] += 1
    rec['exp'] = exp if rec['level'] < max(levels) else 0


def team_buffs(tw, obj, members):
    """zongmen_team_buff_index.need_disciples and team_school_buff.relation_num."""
    team = {n for n in members if n}
    schools = Counter(obj['disciples'][n].get('school', tw.rows['disciple_attrs'][n]['school'])
                      for n in team)
    shared = []
    for school, count in schools.items():
        row = tw.rows['zongmen_team_school_buff'].get(school)
        if row:
            active = [v for floor, v in zip(row['relation_num'], row['passive_skill'], strict=True)
                      if count >= floor]
            if active:
                shared.append(active[-1])
    result = {}
    for n in sorted(team):
        row = tw.rows['zongmen_team_buff_index'].get(n, {})
        result[n] = sorted(set(shared) | {
            tw.rows['zongmen_team_buff'][idx]['buff']
            for idx, required in zip(row.get('buffs_id', ()), row.get('need_disciples', ()), strict=True)
            if team.issuperset(required)})
    return result


def encounter(tw, stages):
    """Resolve map/tower entries only. An encounter definition cannot prove a kill."""
    battles = []
    for stage in stages:
        row = tw.rows['zongmen_fuben_config'].get(stage)
        check(row and row['scene'] in tw.rows['disciple_battle_config'], 209790)
        opponents = list(zip(row['monsters'], row['monsters_pos'], strict=True))
        battles.append((row['scene'], row['time_limit'], opponents))
    return battles


class Sect:
    def __init__(self, state, tw, now, rng=_RNG):
        self.state, self.tw, self.now, self.rng = state, tw, now, rng
        self.obj = bd.sect(state)
        self.rows = tw.rows
        self.disciples = self.obj['disciples']
        self.day = zongmen._season_day(tw, now).toordinal()

    def disciple(self, number, *, idle=False):
        numbers(number)
        check(number in self.disciples and number in self.rows['disciple_attrs'], 150322, 'disciple')
        if idle:
            check(number not in fields.occupied(self.obj), BUSY, 'occupied')
        return self.disciples[number]

    def pay(self, pairs, count=1, code=bd.ERR_ZONGMEN_WORK_LACK_RESOURCE):
        costs = Counter()
        for no, amount in pairs:
            costs[no] += amount * count
        stock = self.obj['stock']
        check(all(0 <= cost <= stock.get(n, 0) for n, cost in costs.items()), code, 'resource')
        for n, cost in costs.items():
            stock[n] -= cost

    def power(self, members, cost):
        current = {}
        for n in members:
            if n:
                record = self.disciples[n]
                current[n] = fields.power(self.tw, n, record, self.now)
                check(current[n] >= cost, 209827, 'power')
        check(any(self.disciples[n].get('hp', self.rows['disciple_attrs'][n]['HP_MAX']) > 0
                  for n in current), 209828, 'hp')
        for n, value in current.items():
            self.disciples[n].update(power=value - cost, power_ts=self.now)

    def gate(self, row):
        check(all(bd.level(self.obj, b) >= lv for b, lv in row['build_level']), 150282, 'hall')

    def buy(self, shop, goods, count):
        # zongmen_gongfa_book_shop:371-410 sends goods_no, not prop_equip_no.
        numbers(shop, goods, count)
        check(shop == bd.misc(self.tw)['shop_id'] and shop in self.rows['zongmen_npc_shop_conf']
              and goods in self.rows['zongmen_npc_shop_items_by_type'][shop]['items_no'])
        row = next((r for r in self.rows['zongmen_npc_shop_items_stuff_id'].values()
                    if r['npcshop_np'] == shop and r['goods_no'] == goods), None)
        check(row and count > 0, 150277)
        self.gate(row)
        root = self.state[ROOT]
        if self.obj.get('shop_day') != self.day:
            root['shop_buy_cnt'] = {}
            self.obj['shop_day'] = self.day
        bought = root['shop_buy_cnt']
        check(bought.get(goods, 0) + count <= row['limit_max'], 209839, 'limit')
        self.pay(zip(row['currency_type'], row['price'], strict=True), count)
        item_routing.grant_stacks(self.state, self.tw, [(row['prop_equip_no'], count)], bind=1)
        bought[goods] = bought.get(goods, 0) + count

    def book(self, no):
        numbers(no)
        row = self.rows['zongmen_gongfa_book_items'].get(no)
        check(row, 150277)
        self.gate(row)
        return row

    def study(self, number, book, pos):
        # building_secretbook:871-874 subtracts one from the unlocked slot.
        numbers(pos)
        row = self.book(book)
        rec = self.disciple(number, idle=True)
        positions = self.obj.setdefault(STUDY, {})
        allowed = [r['book_people'] for r in self.rows['zongmen_book_people_config'].values()
                   if bd.level(self.obj, r['build']) >= r['level']]
        check(0 <= pos < max(allowed, default=0), 150283)
        check(pos not in positions, 150284)
        readers = {n for n, d in self.disciples.items() if d.get('book_exp_data', {}).get(book)}
        readers.update(t['disciple_no'] for t in positions.values() if t['book_no'] == book)
        check(number in readers or len(readers) < row['max_people'], 150280)
        remaining = _book_cap(self.tw, book) - rec.get('book_exp_data', {}).get(book, 0)
        check(remaining > 0, 150287)
        if not item_routing.consume_material(self.state, self.tw, book, 1):
            # Legacy gamescore tokens are stored by P4 under the corresponding book id.
            stock = self.obj['stock']
            check(stock.get(book, 0) > 0, 150281, 'book')
            item_routing.grant_stacks(self.state, self.tw, [(book, 1)], bind=1)
            stock[book] -= 1
            check(item_routing.consume_material(self.state, self.tw, book, 1), 150281)
        exp = min(remaining, row['book_exp'])
        unit, duration = row['book_time']
        shown = math.ceil(duration * exp / unit)
        chance, low, high = self.rows['disciple_prop_misc'][1]['book_lukcy']
        lucky = self.rng.random() < chance
        actual = math.ceil(shown * self.rng.uniform(low, high)) if lucky else shown
        positions[pos] = dict(task_id=uid(), disciple_no=number, book_no=book,
                              start_ts=self.now, study_exp=exp, study_show_time=shown,
                              study_time=actual, is_lg=int(lucky))

    def equip_book(self, number, book, pos):
        numbers(book, pos)
        rec = self.disciple(number, idle=True)
        levels = self.rows['disciple_prop_misc'][1]['book_level']
        check(0 <= pos < len(levels), 150294)
        check(rec['level'] >= levels[pos], 150304)
        used = rec.setdefault('use_book', {})
        if not book:
            check(pos in used, 150294)
            del used[pos]
            return
        check(rec.get('book_exp_data', {}).get(book, 0) > 0, 150293)
        check(book not in used.values(), 150295)
        used[pos] = book

    def transfer(self, source, target, book):
        row = self.book(book)
        check(not self.obj.get(TRANSFER), 150290)
        check(source != target, 150341)
        giver = self.disciple(source, idle=True)
        receiver = self.disciple(target, idle=True)
        check(giver.get('book_exp_data', {}).get(book, 0) > 0, 150289)
        check(receiver.get('book_exp_data', {}).get(book, 0) < _book_cap(self.tw, book), 150287)
        self.pay(row['trans_item'], code=150291)
        self.obj[TRANSFER] = dict(task_id=uid(), start_ts=self.now, cg_time=row['trans_tme'],
                                  from_disciple_no=source, to_disciple_no=target, book_no=book)

    def train(self, number, count, pos):
        # zongmen_start_yanwu_float:116-133,162-215. Training slots are one-based.
        numbers(count, pos)
        rec = self.disciple(number, idle=True)
        check(rec['level'] < max(self.rows['disciple_upgrade_exp']), 150335)
        conf = bd.misc(self.tw)
        hall = bd.config(self.tw, TRAIN_HALL, bd.level(self.obj, TRAIN_HALL))
        check(hall and 1 <= pos <= hall.get('yanwu_hole', 0), 209845)
        check(any(r['yanwu_hole'] == pos and hall['level'] >= r['level']
                  for r in self.rows['zongmen_yanwu_unlock_config'].values()), 209845)
        check(1 <= count <= conf['yanwu_max'], 121761)
        jobs = self.obj.setdefault(TRAIN, {})
        check(pos not in jobs, 209843)
        cost = conf['yanwu_cost_power'] * count
        check(fields.power(self.tw, number, rec, self.now) >= cost, 150336)
        self.pay(hall['yanwu_cost_score'], count, 150334)
        self.power([number], cost)
        jobs[pos] = dict(task_id=uid(), disciple_no=number, start_ts=self.now,
                         study_time=conf['yanwu_time'], cnt=count, cur_level=rec['level'],
                         study_exp=hall['exp'] * count)

    def interrupt(self, kind, task_id, pos=None):
        jobs = self.obj.get(kind, {})
        if kind == TRANSFER:
            check(jobs and jobs['task_id'] == key(task_id), 150292)
            del self.obj[kind]
        else:
            numbers(pos)
            check(pos in jobs and jobs[pos]['task_id'] == key(task_id),
                  150332 if kind == TRAIN else 150288)
            del jobs[pos]

    def passive(self, unlock, number, node, high, choice):
        # zongmen_jingmai_skill_info:123-154,194-233 uses the pool id and passive choice.
        numbers(node, high, choice)
        rec = self.disciple(number, idle=True)
        check(not high and 0 < node <= rec.get('star', 0)
              and node == self.rows['disciple_jingmai_node_num'].get(number, {}).get('node'), 150663)
        row = self.rows['disciple_xingji_attrs'].get(f'{number}_{node}_0', {})
        pool = self.rows['disciple_xingji_passive_pool_to_id'].get(row.get('passive_skill'))
        check(pool and choice in pool['id_list'], 150661)
        skill = self.rows['disciple_xingji_passive_skills'][choice]
        check(f"{skill['passive_no']}_1" in self.rows['zongmen_passive_skills'], 150661)
        card = self.state.get(CARDS, {}).get(number)
        check(card, 150322)
        info = card.setdefault('star_info', {})
        if unlock:
            check(choice not in info, 150662)
            for no, amount in skill['need_item']:
                check(item_routing.consume_material(self.state, self.tw, no, amount), 150669)
            info[choice] = 0
        else:
            check(choice in info, 150664)
            for no in info:
                if type(no) is int:
                    info[no] = int(no == choice)
            rec['passive_id'] = choice

    def school(self, number, school):
        # zongmen_peiyang_info:197-198 sends only the sect leader, never an avatar class.
        numbers(number, school)
        check(number == LEADER and school in dict(self.rows['disciple_prop_misc'][1]['school_name']))
        check(number not in fields.occupied(self.obj), 150690)
        rec = self.disciple(number)
        check(school != rec.get('school', self.rows['disciple_attrs'][number]['school']))
        rec['school'] = school

    def team(self, number, permission='change_team', *, create=False):
        numbers(number)
        conf = self.rows['zongmen_team_common'][1]
        group = self.rows['zongmen_team_group'][1]
        count = sum((bd.config(self.tw, n, bd.level(self.obj, n)) or {}).get('group_max', 0)
                    for n in group['build_nos'])
        check(1 <= number <= min(count, conf['team_max']), 209825, 'team')
        teams = self.obj.setdefault('teams', {})
        if number not in teams and create:
            teams[number] = dict(eid=uid(), state=0, mem=[0] * conf['disciple_per_team'])
        team = teams.get(number)
        check(team and self.rows['disciple_team_state'][team['state']].get(permission),
              NOT_IDLE, 'team_state')
        return team

    def quick(self, number, updates):
        # jiban_member:349-369 maps zero-based position to an owned disciple.
        check(type(updates) is dict and updates)
        team = self.team(number, create=True)
        members = team['mem'][:]
        busy = fields.occupied(self.obj)
        attrs = self.rows['disciple_attrs']
        for pos, n in updates.items():
            numbers(pos, n)
            check(0 <= pos < len(members))
            if n:
                self.disciple(n)
                state, current_team = busy.get(n, (0, 0))
                check((not state or current_team == number)
                      and self.rows['disciple_state'][state].get('can_team'), 209825)
            members[pos] = n
        ids = [n for n in members if n]
        check(len(ids) == len(set(ids)) and members != team['mem'], 209825)
        budget = sum((bd.config(self.tw, b, bd.level(self.obj, b)) or {}).get('cost', 0)
                     for b in self.rows['zongmen_team_group'][1]['cost_build'])
        check(sum(attrs[n]['COST'] for n in ids) <= budget, 209825, 'team_cost')
        team.update(mem=members, buffs=team_buffs(self.tw, self.obj, members))
        team.pop('formations', None)
        team.pop('fmn_use', None)

    def update(self, number, pos, n, add):
        numbers(pos, n, add)
        team = self.team(number, create=True)
        check(0 <= pos < len(team['mem']) and n > 0 and add in (0, 1))
        check(not team['mem'][pos] if add else team['mem'][pos] == n, 209825)
        self.quick(number, {pos: n if add else 0})

    def swap(self, number, a, b):
        numbers(a, b)
        members = self.team(number)['mem']
        check(a != b and 0 <= a < len(members) and 0 <= b < len(members))
        self.quick(number, {a: members[b], b: members[a]})

    def formation(self, number, index, data):
        # zongmen_buzhen:52-53,157-173,186-192 uses a 3 by 6 grid.
        numbers(index)
        team = self.team(number)
        check(1 <= index <= self.rows['zongmen_team_formation'][1]['formation_num'])
        check(type(data) is dict and data and all(type(i) is int for i in data)
              and data.keys() == {i for i, n in enumerate(team['mem']) if n})
        positions = {}
        for slot, loc in data.items():
            check(type(loc) in (list, tuple) and len(loc) == 2)
            numbers(*loc)
            check(0 <= loc[0] < 3 and 0 <= loc[1] < 6 and list(loc) not in positions.values())
            positions[slot] = list(loc)
        team.setdefault('formations', {})[index] = positions
        team['fmn_use'] = index

    def heal(self, number, data):
        team = self.team(number, 'add_blood')
        check(type(data) is dict and data)
        conf = self.rows['zongmen_team_common'][1]
        changed = {}
        for n, amount in data.items():
            numbers(n, amount)
            check(n in team['mem'] and amount >= 0)
            if n and amount:
                cap = self.rows['disciple_attrs'][n]['HP_MAX']
                value = self.disciples[n].get('hp', cap) + amount
                check(value <= cap)
                changed[n] = value
        check(changed)
        cost = math.ceil(sum(data.values()) * conf['blood_resource_para'])
        self.pay([(conf['blood_link_resource_type'], cost)])
        for n, value in changed.items():
            self.disciples[n]['hp'] = value

    def match(self, numbers_, cmd, data):
        # zongmen_pvp_main:361,445. No cross-server queue on the isolated host.
        numbers(cmd)
        check(cmd in (4, 5) and type(data) is dict)
        ids = numbers_ if isinstance(numbers_, list) else [numbers_]
        check(ids)
        for n in ids:
            self.team(n)
        raise Refused(209831 if cmd == 5 else 112070, 'no_local_match')

    def _expires(self, row):
        # zongmen_team_consts.check_event_time_limit:284-298.
        level = bd.level(self.obj, row['task_build'])
        if not row['task_build_level'][0] <= level <= row['task_build_level'][1]:
            return 0
        local = datetime.fromtimestamp(self.now, zongmen.TW_ZONE)
        days = row.get('refresh_day', ())
        if local.isoweekday() not in days:
            return 0
        i = days.index(local.isoweekday())
        zero = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        for start, duration in zip(row['refresh_start_time'][i], row['refresh_stay_time'][i],
                                   strict=True):
            end = int(zero + (start + duration) * 3600)
            if zero + start * 3600 < self.now < end:
                return end
        return 0

    def refresh(self, remove, force):
        check(type(remove) is list and type(force) in (bool, int) and force in (0, 1))
        events = self.obj.setdefault('events', {})
        limits = self.rows['zongmen_random_events_limit']
        cd = self.obj.setdefault('event_cd', {})
        drop = [key(eid) for eid in remove]
        check(len(set(drop)) == len(drop) and all(e in events and events[e]['state'] in (2, 3)
                                                  for e in drop), CLOSED)
        for eid in drop:
            del events[eid]
        # Monster limit is zero in 63.1.1.79. Do not make local monsters to fill it.
        for kind, rule in limits.items():
            room = rule['max'] - sum(v['e_type'] == kind for v in events.values())
            if room <= 0 or self.now < cd.get(kind, 0) + rule['cd']:
                continue
            eligible = [(r, end) for r in self.rows['zongmen_random_events'].values()
                        if r['event_type'] == kind and (end := self._expires(r))]
            if not eligible:
                continue
            for row, end in self.rng.choices(eligible, weights=[r['right'] for r, _ in eligible],
                                             k=room):
                choices = row['link_resource_type']
                weights = [self.rows['zongmen_map_resource'][n]['right'] for n in choices]
                no = self.rng.choices(choices, weights=weights)[0]
                check(self.rows['zongmen_random_events_index'][f'{kind}_{no}']['id'] == row['id'])
                events[uid()] = dict(e_type=kind, no=no, event_no=row['id'], state=0,
                                     ts=self.now, expire=end)
            cd[kind] = self.now

    def ignore(self, eid):
        event = self.obj.get('events', {}).get(key(eid))
        check(event and event['state'] == 0, CLOSED)
        event['state'] = 2

    def event_cmd(self, number, cmd, data):
        # faction_event_main:263-280,316. The wire payload supplies only eid.
        numbers(number, cmd)
        check(type(data) is dict and data.keys() == {'eid'})
        event = self.obj.get('events', {}).get(key(data['eid']))
        check(event and event['expire'] > self.now, CLOSED)
        kind = event['e_type']
        check(cmd in ((8, 9) if kind == 1 else (6, 7)), CLOSED)
        if cmd in (7, 9):
            check(event.get('team_no') == number and event['state'] == 5, CLOSED)
            self.obj['teams'][number]['state'] = 0
            event['state'] = 3
            return
        check(event['state'] == 0, CLOSED)
        team = self.team(number, 'event')
        check(team['state'] == 0 and any(team['mem']), NOT_IDLE)
        if kind == 2:
            encounter(self.tw, self.rows['zongmen_map_monster'][event['no']]['link_guanka'])
            # No client signal proves which validated encounter won.
            raise Refused(CLOSED, 'monster_limit')
        meta = self.rows['zongmen_map_resource'][event['no']]
        limit = self.rows['zongmen_random_events_common'][1]['max_caiji']
        if self.obj.get('event_day') != self.day:
            self.obj.update(event_day=self.day, r_num=0)
        check(self.obj['r_num'] < limit, CLOSED, 'daily_limit')
        self.power(team['mem'], meta['tili_fee'])
        self.obj['r_num'] += 1
        event.update(team_no=number, state=5, ts=self.now,
                     march_time=self.rng.randint(*meta['arrival_time']))
        team['state'] = 4

    def npc(self, remove, number, event_type, eid):
        if remove:
            s = key(number)
            check(s.isdecimal() and len(s) <= 19)
            number = int(s)
        numbers(number, event_type)
        self.disciple(number)
        events = self.obj.get('npc_events', {})
        eid = key(eid)
        event = events.get(eid)
        check(event and event['disciple_no'] == number and event['event_type'] == event_type
              and event_type in self.rows['zongmen_npc_event_config'], CLOSED)
        if remove:
            del events[eid]
        else:
            check(event['state'] == 0, CLOSED)
            event['state'] = 2

    def reward(self, number):
        parsed = zongmen_tasks.parse_reward(self.tw, number)
        check(parsed is not None, CLOSED, 'unverified_reward')
        resources, stacks = parsed
        items = list(stacks)
        for n, quantity in resources:
            if n in self.rows['zongmen_gongfa_book_items']:
                items.append((n, quantity))
            else:
                bd.add_resource(self.tw, self.obj, n, quantity)
        if items:
            item_routing.grant_stacks(self.state, self.tw, items, bind=1)

    def tower(self, team, tower, stage=None):
        numbers(tower)
        if stage is not None:
            numbers(stage)
        teams = team if type(team) is list else [team]
        check(teams and all(any(self.team(n, 'shilian')['mem']) for n in teams), NOT_IDLE)
        info = self.obj.get('towers', {}).get(tower, {})
        upto = info.get('passed', 0)
        if stage is not None:
            check(0 < stage <= upto, 209887)
        else:
            stage = upto + 1
        row = self.rows.get(f'zongmen_tollgate_tower_{tower}', {}).get(stage)
        check(row, 209790)
        check(len(teams) == len(set(teams)) == row['fight_together_teams'], 209886)
        encounter(self.tw, row['monster_no'])
        raise Refused(209793, 'no_authoritative_tower_battle')

    def sweep(self, tower):
        numbers(tower)
        info = self.obj.get('towers', {}).get(tower, {})
        stage = info.get('passed', 0)
        row = self.rows.get(f'zongmen_tollgate_tower_{tower}', {}).get(stage)
        check(row and stage, 209794)
        check(info.get('sweep_day') != self.day, 209795)
        for reward in row['saodang_reward']:
            self.reward(reward)
        info['sweep_day'] = self.day

    def finish(self):
        self.state[ROOT]['finish_attr_transform'] = True

    def stronghold(self, *args):
        # shangzong_map_handler:28,43 requires a shared shangzong map service.
        raise Refused(CLOSED, 'no_shangzong_map')

    def settle(self):
        done = []
        for group in (STUDY, TRAIN):
            jobs = self.obj.get(group, {})
            for pos, task in list(jobs.items()):
                if task['start_ts'] + task['study_time'] > self.now:
                    continue
                rec = self.disciples[task['disciple_no']]
                if group == STUDY:
                    _book_gain(self.tw, rec, task['book_no'], task['study_exp'])
                else:
                    _train_gain(self.tw, rec, task['study_exp'])
                    self.state[ROOT]['zongmen_disciple'] = disciple_levels(self.obj)
                del jobs[pos]
                done.append(group)
        cg = self.obj.get(TRANSFER)
        if cg and cg['start_ts'] + cg['cg_time'] <= self.now:
            book = cg['book_no']
            source = self.disciples[cg['from_disciple_no']]
            target = self.disciples[cg['to_disciple_no']]
            amount = source['book_exp_data'].pop(book)
            source['use_book'] = {p: n for p, n in source.get('use_book', {}).items() if n != book}
            _book_gain(self.tw, target, book, int(amount * self.rows['disciple_prop_misc'][1]['trans_rate']))
            del self.obj[TRANSFER]
            done.append(TRANSFER)
        for eid, event in list(self.obj.get('events', {}).items()):
            if event['state'] == 5:
                due = event['ts'] + event['march_time']
                if due <= self.now and due <= event['expire']:
                    self.reward(self.rows['zongmen_map_resource'][event['no']]['arrive_reward'])
                    self.obj['teams'][event['team_no']]['state'] = 0
                    event['state'] = 3
                    done.append('arrival')
            if self.now >= event['expire']:
                if event['state'] == 5:
                    self.obj['teams'][event['team_no']]['state'] = 0
                del self.obj['events'][eid]
                done.append('expire')
        return {'done': done}


def due(obj, now):
    return (any(t['start_ts'] + t['study_time'] <= now
                for group in (STUDY, TRAIN) for t in obj.get(group, {}).values())
            or bool(obj.get(TRANSFER) and obj[TRANSFER]['start_ts'] + obj[TRANSFER]['cg_time'] <= now)
            or any(e['expire'] <= now or (e['state'] == 5 and e['ts'] + e['march_time'] <= now)
                   for e in obj.get('events', {}).values()))


# Each entry binds the verified wire form to one transaction on the owner.
ACTIONS = {
    'npcshop_buy': (3, Sect.buy),
    'disciple_study_book': (3, Sect.study),
    'disciple_set_book': (3, Sect.equip_book),
    'disciple_cg': (3, Sect.transfer),
    'disciple_yanwu': (3, Sect.train),
    'disciple_interrupt_study_book': (2, Sect.interrupt, STUDY),
    'disciple_interrupt_cg': (1, Sect.interrupt, TRANSFER),
    'disciple_interrupt_yanwu': (2, Sect.interrupt, TRAIN),
    'disciple_change_school': (2, Sect.school),
    'disciple_equip_option_passive_skill': (4, Sect.passive, False),
    'disciple_unlock_option_passive_skill': (4, Sect.passive, True),
    'finish_attr_transform': (0, Sect.finish),
    'update_team': (4, Sect.update),
    'quick_update_team': (2, Sect.quick),
    'team_change_pos': (3, Sect.swap),
    'team_add_hp': (2, Sect.heal),
    'team_cmd': (3, Sect.match),
    'set_formation': (3, Sect.formation),
    'refresh_random_event': (2, Sect.refresh),
    'ignore_random_event': (1, Sect.ignore),
    'random_event_cmd': (3, Sect.event_cmd),
    'npc_event_ignore': (3, Sect.npc, False),
    'npc_event_remove': (3, Sect.npc, True),
    'start_tollgate': (2, Sect.tower),
    'tollgate_repeat': (3, Sect.tower),
    'saodang': (1, Sect.sweep),
    'mark_stronghold': (2, Sect.stronghold),
    'stronghold_cmd': (1, Sect.stronghold),
}


def apply(state, tw, name, args, now):
    sect = Sect(state, tw, now)
    arity, operation, *prefix = ACTIONS[name]
    check(len(args) == arity)
    try:
        operation(sect, *prefix, *args)
    except FieldError as exc:
        raise Refused(INVALID, exc.reason) from None
    return {}


async def settle_locked(world, player, obj, now):
    if not due(obj, now):
        return
    receipt, result = await zongmen.commit(world, player, lambda s: Sect(s, world.tw, now).settle())
    await zongmen.publish(world, player, receipt, result)
    body = zongmen.player_info(world, player)
    callbacks = {STUDY: 'rpc_notify_zongmen_disciple_study_book_finished',
                 TRANSFER: 'rpc_notify_zongmen_disciple_cg_finished',
                 TRAIN: 'rpc_zongmen_disciple_yanwu_back',
                 'arrival': 'rpc_notify_zongmen_random_event_cmd_back'}
    for group in dict.fromkeys(result['done']):
        if group in callbacks:
            await player.session.reply(callbacks[group], 0, '', body)
