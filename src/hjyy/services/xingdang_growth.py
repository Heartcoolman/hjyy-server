"""TW 63.1.1.79 行当养成: new identity growth and the older 培元/职业 requests.

server-only draft: not run in the real TW client.

Client evidence
- common/consts/new_identity_consts.py: error codes, E_* events and
  IDENTITY_ATTR_LIST. identity_consts.py: the older codes, where ERR_OK is 1.
- common/property_define/avatar/identity.py: the level, skill, attribute and
  wallet properties; business_fee()/skill_fee() pick the wallet by
  new_identity_select[identity].business_fee_type / business_skill_fee_type.
- gui identity_advanced_main._check_duanwei_upable: the next level needs
  business_fee_value[fee type] >= new_identity_attr['{id}_{level+1}'].exp.
- gui identity_link_node.check_is_unlock: pre_skill_id names a
  new_identity_detail_skill row whose skill_id must have reached its skill_rank.
- gui identity_attr_main._try_take_on_life_equip: equips.level_require <=
  base.level and equips.business_level <= the identity level.
- new_identity_consts.get_identity_attr: attribute row + equipped LIFE_ATTR +
  attr_point row * new_attr_cultivate.
- identity_service.py:80-98 sends the older requests; identity_property_new
  passes an attribute name as level_type.
- new_identity_do_event reads data['error'/'event'/'data'];
  identity_do_event reads d['event'/'errcode'/'data'].

Inference
- identity_service:593, identity_grow_main:62, business_main:118 and
  haoxia_main_item:65 read four distinct levels. The first three reference
  next-level costs, haoxia_cultivate.exp_level_up is on the current row.
  rewards.gamescore triples use wealth_token_definition IDs. 50389–50393
  grant both 49 and 50, 110169 grants 62. Only declared wallets are credited.
- A level-up grants new_identity_attr_point[id].point free points.
- new_identity_init_skill.init_id_skill are skill ids held at rank 1 (they are
  the two skills with an unlock_initial row).
- upgrade_fee is taken from skill_fee_value[business_skill_fee_type].
- identity_craft_skill_data init=1 skills start at level 1, others at 0; the
  next level's row carries the cost and job level requirement. The job is the
  value get_identity() returns, identity.new_identity.

SERVER_DRAFT_POLICY
- A life item with no stored attributes gets the minimum of each *_min/*_max
  range of its equips row.

Gaps (recorded, nothing sent)
- identity_upgrade, identity_upgrade_multi_level, identity_upgrade_attr_to_max:
  the B2 adapter uses the loaded identity_attr_base. No legacy fallback.
- identity_reset_cultivate_level: refund and cooldown are unknown.
- identity_clear_identity: fee and cooldown are unknown.
- identity_life_produce: no product table. identity_use_skill: effects are not
  in the client. rpc_new_identity_steal_npc / rob_npc: rewards are unknown.
"""
from random import SystemRandom
import time

from hjyy.services import day_play, draft_rewards, kill_rewards
from hjyy.services.new_identity import LEVEL_FIELDS
from hjyy.sync import equipment
from hjyy.sync.daily import supports_bound_items
from hjyy.sync.live import FieldError

RANDOM = SystemRandom()
IDENTITY = 'identity'
EQUIPPED = 'identity_equips_data'

# new_identity_consts
OK = 0
ERR_IDENTITY_NO = 136171
ERR_NOT_ENOUGH_LEVEL = 136173
ERR_NOT_HAS_SKILL = 136175
ERR_MAX_SKILL_LEVEL = 136176
ERR_UPGRADE_SKILL = 136177
ERR_NOT_ENOUGH_NEW_IDENTITY_LEVEL = 136178
ERR_NOT_ENOUGH_TOKEN = 136179
ERR_NOT_ENOUGH_POINT = 136180
ERR_NOT_HAS_ATTR = 136181
ERR_NOT_NEW_IDENTITY = 136182
ERR_UPGRADE_NOT_ATTR = 136184
ERR_EQUIPS_NOT_ENOUGH_LEVEL = 136200
ERR_ATTR_POINT_INVALID = 136201
ERR_MAX_LEVEL = 136207
ERR_NOT_ENOUGH_BUNISS_TOKEN = 136208
E_UPGRADE_SKILL, E_ASSIGN_ATTR, E_TAKE_ON, E_UPGRADE_LEVEL, E_TAKE_OFF = 2, 3, 4, 5, 6
E_STEAL_NPC, E_ROB_NPC = 14, 15
ATTR_LIST = ('cutting_technique', 'duration', 'flavor')

# identity_consts
OLD_OK = 1
OLD_ERR_GOLD_LIMIT = 3
OLD_ERR_YUELI_LIMIT = 4
OLD_ERR_IDENTITY_NO = 7
OLD_ERR_CRAFT_LEVEL_LIMIT = 9
OLD_ERR_INVALID_SKILL = 10
OLD_ERR_SKILL_NOT_LEARN = 13
OLD_ERR_MAX_LEVEL = 46
E_IDENTITY_UPGRADE, E_LIFE_PRODUCE, E_CRAFT_SKILL_UPGRADE = 1, 3, 4
E_CRAFT_SKILL_USE, E_CLEAR_IDENTITY, E_CLEAR_CULTIVATE = 6, 7, 9

WALLET = {0: 'diamond', 1: 'black_coin', 2: 'silver', 3: 'gold'}  # money_consts TYPE_*


# Argument checks shared by the two P7-B member modules.
INT_MAX = 2**31 - 1


def integer(low=0, high=INT_MAX):
    return lambda value: type(value) is int and low <= value <= high


def string(limit=64, empty=False):
    return lambda value: type(value) is str and (empty or value != '') and len(value) <= limit


def flag(value):
    return type(value) in (bool, int) and value in (0, 1)


def mapping(limit=64):
    return lambda value: type(value) is dict and len(value) <= limit


def text(value, depth=0):
    """The RPC codec leaves string values as bytes. Raw entity ids that are not
    UTF-8 stay bytes.
    """
    if type(value) is bytes:
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError:
            return value
    if depth < 4 and type(value) is list:
        return [text(item, depth + 1) for item in value]
    if depth < 4 and type(value) is dict:
        return {key: text(item, depth + 1) for key, item in value.items()}
    return value


def parse(session, name, args, *checks):
    """The decoded argument list, or None after recording an invalid request."""
    values = [text(value) for value in args]
    if len(values) != len(checks) or not all(check(value) for check, value in zip(checks, values)):
        day_play.gap(session, name, 'invalid_argument')
        return None
    return values


def _integrated(schema, need):
    """A field written 'item.name' is looked up on the root's map items."""
    for root, field in need:
        rule = schema.children.get(root)
        if rule is not None and field is not None and field.startswith('item.'):
            rule, field = rule.item, field[5:]
        if rule is None or field is not None and field not in rule.children:
            return False
    return True


async def run(session, name, *, need, operate, replies, ok=0, full=day_play.BAG_FULL):
    """Run one request under the player lock.

    `need` lists (root, field) pairs the integrated schema must declare.
    `operate(data, tw, now, bound)` returns (client code, payload); state is
    committed only when the code equals `ok`. `replies(code, payload, state)`
    lists the RPCs. A full bag becomes the `full` code. Reward columns named
    in payload['unpaid'] are recorded as gaps and not passed on.
    """
    async with day_play.owner(session, need[0][0], name) as player:
        if player is None:
            return
        schema = player.actor.properties.schema
        if not _integrated(schema, need):
            day_play.gap(session, name, 'xingdang_roots_not_integrated')
            return
        tw, now = session.app.world.tw, int(time.time())
        bound = supports_bound_items(schema)
        out = {}
        roster = None
        if need[0][0] in ('yabiao', 'xingshang'):
            from . import xingshang_yabiao
            roster = xingshang_yabiao.party_snapshot(session.app.world, player)

        def apply(data):
            try:
                if roster is not None:
                    with xingshang_yabiao.party(roster):
                        out['result'] = operate(data, tw, now, bound)
                    xingshang_yabiao.project_goods(data, roster)
                else:
                    out['result'] = operate(data, tw, now, bound)
            except FieldError:
                out['result'] = full, {}
            return day_play.OK if out['result'][0] == ok else -1

        def build(_, state):
            code, payload = out['result']
            for column in payload.pop('unpaid', ()):
                day_play.gap(session, name, column)
            return replies(code, payload, state)

        await day_play.transact(session, player, name, lambda data: None, apply, build)


def current(data):
    return data.get(IDENTITY, {}).get('new_identity', 0)


def level_of(data, identity=None):
    identity = current(data) if identity is None else identity
    field = LEVEL_FIELDS.get(identity)
    return data.get(IDENTITY, {}).get(field, 1) if field else 0


def _wallet(data, kind):
    field = WALLET.get(kind)
    if field is None:
        raise day_play.Unsupported('wallet_unavailable')
    return field


def pay(data, kind, amount):
    """Take `amount` of a money_consts type. False when there is too little."""
    if not amount:
        return True
    field = _wallet(data, kind)
    have = data['base'].get(field, 0)
    if have < amount:
        return False
    data['base'][field] = have - amount
    return True


def earn(data, kind, amount):
    if amount:
        field = _wallet(data, kind)
        data['base'][field] = data['base'].get(field, 0) + amount


def pay_yueli(data, amount):
    """Missing legacy wallets must not make a paid operation free."""
    if not amount:
        return True
    if 'yueli' not in data['base']:
        raise day_play.Unsupported('yueli_wallet_unavailable')
    if data['base']['yueli'] < amount:
        return False
    data['base']['yueli'] -= amount
    return True


# identity_grow_main:62 and haoxia_main_item:65 use dedicated progress
# properties. Keep legacy receipts with only one representation usable.
_PROGRESS = {2: 'grave_level_progress', 4: 'haoxia_level_progress'}


def _scores(data, tw, row, rng, missing):
    identity = data.get(IDENTITY, {})
    config = tw.rows['new_identity_select'].get(current(data), {})
    for token, lo, hi in row.get('gamescore', ()):
        # TW money_consts.TOKEN_TAG_ATTR_NAME_DICT[TYPE_TOKEN_NEW_HANGDANG]
        # and wealth_token_definition[54] 精进积分. Separate from 49/50.
        if token == 54 and tw.get('wealth_token_definition', token)['token_id'] == token:
            base = data['base']
            base['new_hangdang_token'] = base.get('new_hangdang_token', 0) + rng.randint(lo, hi)
            continue
        if token == config.get('business_fee_type'):
            key = 'business_fee_value'
        elif token == config.get('business_skill_fee_type'):
            key = 'skill_fee_value'
        else:
            missing.add(f'unsupported_gamescore.{token}')
            continue
        wallet = identity.setdefault(key, {})
        progress = _PROGRESS.get(current(data)) if key == 'business_fee_value' else None
        wallet[token] = wallet.get(token, identity.get(progress, 0)) + rng.randint(lo, hi)
        if progress:
            identity[progress] = wallet[token]


def reward(data, tw, reward_id, *, bound, rng=RANDOM, now=None, config=None):
    """Pay what one rewards row can pay: items, 铜钱 and 银两.

    Pay identity wallets and applicable divination bonus rows. Keep unknown
    reward curves and scores in the list of unpaid columns.
    """
    drop, missing = kill_rewards.Drop(), set()
    kill_rewards.roll(tw, reward_id, data['base']['level'], rng, drop, missing)
    from . import fuyuan
    row = tw.get('rewards', reward_id)
    _scores(data, tw, row, rng, missing)
    if row.get('gamescore'):
        missing.discard('unsupported_reward_field.gamescore')
    if row.get('buff_reward'):
        missing.discard('unsupported_reward_field.buff_reward')
    stamp = time.time() if now is None else now
    for extra in fuyuan.bonus_rewards(data, tw, reward_id, stamp):
        bonus = tw.get('rewards', extra)
        kill_rewards.roll(tw, extra, data['base']['level'], rng, drop, missing)
        if 'yueli' in bonus:
            base = data['base']
            base['yueli'] = base.get('yueli', 0) + rng.randint(*bonus['yueli'])
            missing.discard('unsupported_reward_field.yueli')
    if drop.items:
        day_play.grant(data, tw, drop.items, bound=bound)
    earn(data, 3, drop.gold)
    earn(data, 2, drop.silver)
    if drop.exp:
        missing.add('reward_exp_not_applied')
    if reward_id == 14120 and row.get('source_no') == 65:
        # Resolve before XP can change the character level. Leave the exact
        # kill_rewards.roll diagnostics intact in pure mode.
        base = data['base']
        for field in ('silver_id', 'yueli_id'):
            value = draft_rewards.amount(config, field, row.get(field), base['level'])
            if value is not None:
                wallet = field.removesuffix('_id')
                base[wallet] = base.get(wallet, 0) + value
                missing.discard('reward_curve_missing.' + field)
        if draft_rewards.grant_routine(data, tw, config, row) is not None:
            missing.discard('reward_curve_missing.exp_id')
    return drop.items, sorted(missing)


def skill_rank(data, tw, identity, skill_id):
    held = data.get(IDENTITY, {}).get('new_skill_cultivate', {})
    initial = tw.rows['new_identity_init_skill'].get(identity, {}).get('init_id_skill', ())
    return held.get(skill_id, 1 if skill_id in initial else 0)


def upgrade_level(data, tw):
    identity = current(data)
    if not identity:
        return ERR_NOT_NEW_IDENTITY, {}
    level = level_of(data, identity)
    if identity not in LEVEL_FIELDS or level < 1:
        return ERR_IDENTITY_NO, {}
    table, column = {1: ('new_identity_attr', 'exp'), 2: ('grave_rob_auto_grow', 'exp_levelup'),
                     3: ('trader_upgrade', 'exp_level'), 4: ('haoxia_cultivate', 'exp_level_up')}[identity]
    rows = tw.rows.get(table, {})

    def key(n):
        return f'{identity}_{n}' if identity == 1 else n

    if key(level) not in rows:
        raise day_play.Unsupported('identity_level_table_missing')
    if key(level + 1) not in rows:
        return ERR_MAX_LEVEL, {}
    row = rows[key(level if identity == 4 else level + 1)]
    if type(row.get(column)) is not int or row[column] <= 0:
        raise day_play.Unsupported('identity_level_cost_missing')
    state = data[IDENTITY]
    fee_type = tw.rows['new_identity_select'][identity]['business_fee_type']
    wallet = state.get('business_fee_value', {})
    cost = row[column]
    progress = _PROGRESS.get(identity)
    available = wallet.get(fee_type, state.get(progress, 0))
    if available < cost:
        return ERR_NOT_ENOUGH_BUNISS_TOKEN, {}
    point = tw.rows['new_identity_attr_point'].get(identity, {}).get('point', 0)
    state['business_fee_value'] = {**wallet, fee_type: available - cost}
    state[LEVEL_FIELDS[identity]] = level + 1
    if progress:
        state[progress] = available - cost
    state['rest_attr_point'] = state.get('rest_attr_point', 0) + point
    return OK, {'level': level + 1}


def upgrade_skill(data, tw, skill_id):
    identity = current(data)
    if not identity:
        return ERR_NOT_NEW_IDENTITY, {}
    if skill_id not in tw.rows['new_identity_to_skill'].get(identity, {}).get('skill_id_list', ()):
        return ERR_NOT_HAS_SKILL, {}
    rank = skill_rank(data, tw, identity, skill_id)
    row = tw.rows['new_identity_skill'].get(f'{identity}_{skill_id}_{rank + 1}')
    if row is None:
        return ERR_MAX_SKILL_LEVEL, {}
    if level_of(data, identity) < row.get('business_level', 0):
        return ERR_NOT_ENOUGH_NEW_IDENTITY_LEVEL, {}
    if row.get('pre_skill_id'):
        need = tw.get('new_identity_detail_skill', row['pre_skill_id'])
        if skill_rank(data, tw, identity, need['skill_id']) < need['skill_rank']:
            return ERR_UPGRADE_SKILL, {}
    state = data[IDENTITY]
    cost = row.get('upgrade_fee', 0)
    if cost:
        fee_type = tw.rows['new_identity_select'][identity].get('business_skill_fee_type')
        if fee_type is None:
            raise day_play.Unsupported('identity_skill_fee_type_missing')
        wallet = state.get('skill_fee_value', {})
        if wallet.get(fee_type, 0) < cost:
            return ERR_NOT_ENOUGH_TOKEN, {}
        state['skill_fee_value'] = {**wallet, fee_type: wallet[fee_type] - cost}
    state['new_skill_cultivate'] = {**state.get('new_skill_cultivate', {}), skill_id: rank + 1}
    return OK, {'skill_id': skill_id, 'skill_rank': rank + 1}


def assign_attr(data, tw, points):
    identity = current(data)
    if not identity:
        return ERR_NOT_NEW_IDENTITY, {}
    if identity not in tw.rows['new_identity_attr_point']:
        return ERR_UPGRADE_NOT_ATTR, {}
    if type(points) is not dict or not points:
        return ERR_ATTR_POINT_INVALID, {}
    if any(name not in ATTR_LIST for name in points):
        return ERR_NOT_HAS_ATTR, {}
    if any(type(value) is not int or value < 0 for value in points.values()):
        return ERR_ATTR_POINT_INVALID, {}
    total = sum(points.values())
    if not total:
        return ERR_ATTR_POINT_INVALID, {}
    state = data[IDENTITY]
    rest = state.get('rest_attr_point', 0)
    if total > rest:
        return ERR_NOT_ENOUGH_POINT, {}
    held = dict(state.get('new_attr_cultivate', {}))
    for name, value in points.items():
        if value:
            held[name] = held.get(name, 0) + value
    state['new_attr_cultivate'] = held
    state['rest_attr_point'] = rest - total
    return OK, {}


def life_attributes(row):
    """SERVER_DRAFT_POLICY: the lower bound of every attribute range."""
    return {name[:-4]: float(value) for name, value in row.items()
            if name.endswith('_min') and name[:-4] + '_max' in row}


def _life_row(tw, item):
    row = tw.rows['equips'].get(item['No'])
    if not row or not row.get('is_life'):
        raise day_play.Unsupported('not_a_life_equip')
    return row


def take_on_equip(data, tw, equip_id):
    identity = current(data)
    if not identity:
        return ERR_NOT_NEW_IDENTITY, {}
    bag = data.get(equipment.BAG, {})
    if equip_id == 'capacity' or equip_id not in bag:
        raise day_play.Unsupported('equip_not_in_bag')
    item = bag[equip_id]
    row = _life_row(tw, item)
    if row.get('business', identity) != identity:
        return ERR_IDENTITY_NO, {}
    if data['base']['level'] < row.get('level_require', 0):
        return ERR_NOT_ENOUGH_LEVEL, {}
    if level_of(data, identity) < row.get('business_level', 0):
        return ERR_EQUIPS_NOT_ENOUGH_LEVEL, {}
    worn = data.setdefault(EQUIPPED, {})
    moved = {**bag.pop(equip_id), 'ID': equip_id}
    moved.setdefault('LIFE_ATTR', life_attributes(row))
    for key, old in list(worn.items()):
        if _life_row(tw, old)['type'] == row['type']:
            back = {k: v for k, v in worn.pop(key).items() if k not in ('ID', 'LIFE_ATTR')}
            if 'index' in moved:
                back['index'] = moved['index']
            bag[key] = back
    worn[equip_id] = moved
    return OK, {'equip_id': equip_id}


def take_off_equip(data, tw, equip_id):
    if not current(data):
        return ERR_NOT_NEW_IDENTITY, {}
    worn = data.get(EQUIPPED, {})
    if equip_id not in worn:
        raise day_play.Unsupported('equip_not_worn')
    bag = data.setdefault(equipment.BAG, {})
    capacity = bag.setdefault('capacity', tw.rows['stuff_config'][1]['initial_num'])
    used = {item.get('index') for key, item in bag.items() if key != 'capacity'}
    index = next((i for i in range(1, capacity + 1) if i not in used), None)
    if index is None:
        return day_play.BAG_FULL, {}
    item = {k: v for k, v in worn.pop(equip_id).items() if k not in ('ID', 'LIFE_ATTR')}
    bag[equip_id] = {**item, 'index': index}
    return OK, {'equip_id': equip_id}


def upgrade_craft_skill(data, tw, skill_no):
    rows = tw.rows['identity_craft_skill_data']
    first = rows.get(skill_no * 100 + 1)
    if first is None:
        return OLD_ERR_INVALID_SKILL, {}
    if current(data) != first['job_id']:
        return OLD_ERR_IDENTITY_NO, {}
    state = data[IDENTITY]
    held = state.get('craft_skill_level', {})
    level = held.get(skill_no, 1 if first.get('init') else 0)
    row = rows.get(skill_no * 100 + level + 1)
    if row is None:
        return OLD_ERR_MAX_LEVEL, {}
    if state.get('craft_cultivate_level', 1) < row.get('job_level_req', 0):
        return OLD_ERR_CRAFT_LEVEL_LIMIT, {}
    # identity_choose is the retired job list. A matching numeric ID in
    # new_identity_select is not evidence the player owns the old profession.
    if skill_no != 304:  # SKILL_DABAOFU is consumed by xingshang_service.get_bag_info.
        raise day_play.Unsupported('identity_skill_effect_unknown')
    if data['base'].get('yueli', 0) < row.get('yueli_quest', 0):
        return OLD_ERR_YUELI_LIMIT, {}
    if not pay(data, 3, row.get('gold_quest', 0)):
        return OLD_ERR_GOLD_LIMIT, {}
    if not pay_yueli(data, row.get('yueli_quest', 0)):
        return OLD_ERR_YUELI_LIMIT, {}
    state['craft_skill_level'] = {**held, skill_no: level + 1}
    return OLD_OK, {'skill_no': skill_no, 'level': level + 1}


def use_skill(data, tw, skill_no):
    """Only the ownership checks are known; the effect itself is a gap."""
    rows = tw.rows['identity_craft_skill_data']
    first = rows.get(skill_no * 100 + 1)
    if first is None:
        return OLD_ERR_INVALID_SKILL, {}
    if current(data) != first['job_id']:
        return OLD_ERR_IDENTITY_NO, {}
    held = data[IDENTITY].get('craft_skill_level', {})
    if not held.get(skill_no, 1 if first.get('init') else 0):
        return OLD_ERR_SKILL_NOT_LEARN, {}
    raise day_play.Unsupported('identity_skill_effect_unknown')


def old_gate(data, reason):
    """Shared start of the older requests whose rules are not in the client."""
    if not current(data):
        return OLD_ERR_IDENTITY_NO, {}
    raise day_play.Unsupported(reason)


def npc_gate(data, reason):
    if not current(data):
        return ERR_NOT_NEW_IDENTITY, {}
    raise day_play.Unsupported(reason)
