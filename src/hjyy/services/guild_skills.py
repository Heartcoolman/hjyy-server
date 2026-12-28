"""Old and new guild skills (帮派修炼). server-only draft.

Evidence (63.1.1.79):
* guild_skill_data: 20 rows. 1..13 are old skills (attribute_num,
  upgrade_percent, optional level_init). 14..20 carry isnew_skill=1 and index
  the guild_new_skill_* tables with skill_bg_spend, skill_tb_spend,
  skill_grjs_spend and upgrade_fix_value; their columns are level_N.
* common/property_define/avatar/guild.py get_skill_data: level_init rows (plus
  hired guests) capped by guild_player_level[level].level_max.
* guild_skill_learning2.py:155,355,412 and guild_skill_data[14..20].unlock_build_id_level
  ((1,8,2),) require guild_estate_unlock[8] (level 2 演武堂, prerequisite 7).
  A guild rank or a personal skill level is not a home building.
  An old skill is unlocked only when get_skill_data lists it; with the building
  its limit is the player cap, without it the listed value.
* Old cost: guild_skill_cost[level + 1] banggong / tongqian / gerenjianshe,
  paid from player_base guild_dkp / gold / guild_building_score.
* calculate_total_dkp_consumed()[0] <= 0 hides the reset button.
* guild_skill_learning2:533,556 rpc_guild_init_all_skills: guild_skill_config[1]
  price_type 3, price 1000000, cd 7 days. HD/bin_table/index110#0 text_msg
  209088 (cooldown), 209089 (reset all, cost and cooldown only), 209095 (nothing learned).
* guild_property_handler: learn_skill_back only refreshes the panel from
  avatar.guild; rpc_notify_guild_learn_skill_back is a no-op there and its
  recipient is unproven, so it is not sent.

Gaps kept: construction is not implemented. Only guilds with an actual saved
hall can learn the new skills. Hired guests are not modelled. Skills and their GANG_* bonus
are kept after leaving a guild (inference). The reset refund is not shown
anywhere in the client, so a reset that passes every other check is refused
instead of destroying learned levels.
"""
import time

from hjyy.services import guild as core
from hjyy.storage import guild as store
from hjyy.sync import guild as sync
from hjyy.sync.schema import View

LACK_GOLD = 22
LACK_DKP = 110003
SKILL_LIMIT = 110065
SKILL_LOCKED = 110096
LACK_BUILDING_SCORE = 143065
RESET_COOLDOWN = 209088
NOTHING_LEARNED = 209095

# Currency field -> refusal, in the order they are checked.
COSTS = (('guild_dkp', LACK_DKP), ('gold', LACK_GOLD),
         ('guild_building_score', LACK_BUILDING_SCORE))


def prop_name(tw, skill_id):
    number = tw.get('guild_skill_data', skill_id)['attribute_num']
    return tw.get('attr_name_consts', number)['prop_name_en']


def player_cap(tw, player_level):
    return tw.rows['guild_player_level'].get(player_level, {}).get('level_max', 0)


def hall_unlocked(tw, skill_id, buildings):
    """GuildSkillLearningPopup:162–165 and guild_consts:538–539.

    buildings is GuildObj.guild_home_world_get_building_info(), never a
    client value. CREATE and RECYCLE count, construction does not.
    """
    row = tw.get('guild_skill_data', skill_id)
    if not buildings or not row.get('isnew_skill'):
        return False
    for _, no, level in row['unlock_build_id_level']:
        building = tw.get('guild_estate_unlock', no)
        if (not building.get('unlock_skill') or building['build_level'] < level
                or not any(info.get('state') in (2, 3) and info.get('level', 1) >= level
                           for info in buildings.get(no, {}).get('buildings', {}).values())):
            return False
    return True


def level_limit(tw, skill_id, player_level, building_unlocked=False):
    """(unlocked, limit) as _refresh_skill_data computes them."""
    row = tw.get('guild_skill_data', skill_id)
    cap = player_cap(tw, player_level)
    if row.get('isnew_skill'):
        return building_unlocked, cap if building_unlocked else 0
    listed = min(row.get('level_init') or 0, cap)
    return listed > 0, cap if building_unlocked else listed


def next_cost(tw, skill_id, level):
    """Cost of reaching ``level``. None when the tables have no such level."""
    row = tw.get('guild_skill_data', skill_id)
    if not row.get('isnew_skill'):
        cost = tw.rows['guild_skill_cost'].get(level)
        if cost is None:
            return None
        return {'guild_dkp': cost['banggong'], 'gold': cost['tongqian'],
                'guild_building_score': cost['gerenjianshe']}
    result = {}
    for field, table, index in (
            ('guild_dkp', 'guild_new_skill_dkp_cost', 'skill_bg_spend'),
            ('gold', 'guild_new_skill_gold_cost', 'skill_tb_spend'),
            ('guild_building_score', 'guild_new_skill_building_score_cost',
             'skill_grjs_spend')):
        value = tw.get(table, row[index]).get(f'level_{level}')
        if value is None:
            return None
        result[field] = value
    return result


def consumed(tw, levels):
    """calculate_total_dkp_consumed, as a map of base fields."""
    total = dict.fromkeys((field for field, _ in COSTS), 0)
    for skill_id, level in levels.items():
        for step in range(1, level + 1):
            for field, amount in (next_cost(tw, skill_id, step) or {}).items():
                total[field] += amount
    return total


def attr_add(tw, levels):
    """guild_attr_add: old skills are fractions, new skills absolute sums."""
    result = {}
    for skill_id, level in levels.items():
        if level <= 0:
            continue
        row = tw.get('guild_skill_data', skill_id)
        if row.get('isnew_skill'):
            upgrade = tw.get('guild_new_skill_attr_upgrade', row['upgrade_fix_value'])
            value = sum(upgrade[f'level_{step}'] for step in range(1, level + 1))
        else:
            value = level * row['upgrade_percent'] / 100
        result[prop_name(tw, skill_id)] = value
    return result


def derive(state, tw):
    """Recompute the derived map from the saved levels."""
    root = state[sync.ROOT]
    root['guild_attr_add'] = attr_add(tw, root['guild_skill_level'])


def gang_leaves(data, tw):
    """The 13 GANG_* formula inputs, as fractions of the school base value.

    Main control merges this into growth.formula_inputs. It is computed from
    guild_skill_level, so guild_attr_add must not be added a second time.
    """
    levels = (data.get(sync.ROOT) or {}).get('guild_skill_level') or {}
    return {'GANG_' + prop_name(tw, skill_id):
            levels.get(skill_id, 0) * row['upgrade_percent'] / 100
            for skill_id, row in sorted(tw.rows['guild_skill_data'].items())
            if not row.get('isnew_skill')}


def fixed_bonuses(data, tw):
    """GuildProperty.get_guild_new_skill_up_info:6647–6658, guild_skill_data
    14/15 increase *both* attacks. 16–20 each increase one element.
    """
    levels = data.get(sync.ROOT, {}).get('guild_skill_level', {})
    learned = {no: level for no, level in levels.items()
               if tw.rows['guild_skill_data'].get(no, {}).get('isnew_skill')}
    values = attr_add(tw, learned)
    for suffix in ('MIN', 'MAX'):
        if bonus := values.pop(f'ATK_{suffix}_P_M', 0):
            values[f'P_ATK_{suffix}'] = values[f'M_ATK_{suffix}'] = bonus
    return values


def root_of(player):
    document = player.actor.properties
    if not document.has_root(sync.ROOT):
        return sync.blank()
    return document.snapshot_root(sync.ROOT, View.STORE)


def upgrade_code(tw, root, base, skill_id, *, buildings=None):
    """(code, cost) for one more level of skill_id."""
    level = root['guild_skill_level'].get(skill_id, 0)
    unlocked, limit = level_limit(tw, skill_id, base['level'], hall_unlocked(tw, skill_id, buildings))
    if not unlocked:
        return SKILL_LOCKED, None
    cost = next_cost(tw, skill_id, level + 1) if level < limit else None
    if cost is None:
        return SKILL_LIMIT, None
    for field, code in COSTS:
        if base.get(field, 0) < cost[field]:
            return code, None
    return core.OK, cost


def reset_code(tw, root, gold, now):
    config = tw.get('guild_skill_config', 1)
    if root['guild_skill_init_skills_time'] + config['cd'] * 86400 > now:
        return RESET_COOLDOWN
    if consumed(tw, root['guild_skill_level'])['guild_dkp'] <= 0:
        return NOTHING_LEARNED
    if gold < config['price']:
        return LACK_GOLD
    return core.OK


async def _member(world, player, session, name):
    """Common checks, under the guild lock. Returns a refusal code."""
    if not core.ready(player):
        core.gap(session, name, 'schema_not_integrated')
        return core.PARA
    if await world.app.db.chat(store.membership, session.char.id) is None:
        return core.NO_GUILD_DATA
    return core.OK


async def learn(session, name, args):
    """rpc_guild_learn_skill(skill_id=)."""
    world, player = core.actor(session)
    if player is None:
        return
    method, skill_id = name + '_back', args[0]
    async with core.guild_lock(world):
        if core.actor(session)[1] is not player:
            return
        if not core.ready(player):
            core.gap(session, name, 'schema_not_integrated')
            code = core.PARA
        else:
            member, buildings = await world.app.db.chat(core.skill_context, world.tw, session.char.id)
            code = core.OK if member else core.NO_GUILD_DATA
        if code == core.OK and (type(skill_id) is not int
                                or skill_id not in world.tw.rows['guild_skill_data']):
            code = core.PARA
        if code == core.OK:
            async with player.lock:
                if core.actor(session)[1] is not player:
                    return
                code, cost = upgrade_code(world.tw, root_of(player),
                                          core.base_of(player), skill_id, buildings=buildings)
                if code == core.OK:
                    def upgrade(state):
                        levels = state[sync.ROOT]['guild_skill_level']
                        levels[skill_id] = levels.get(skill_id, 0) + 1
                        derive(state, world.tw)
                        for field, amount in cost.items():
                            if amount:
                                state['base'][field] -= amount

                    def require_membership(db, entity, saved):
                        current, halls = core.skill_context(db, world.tw, entity)
                        if current != member or world.app.codec.wire(member[0]) != saved['guild']['gid']:
                            raise core.GuildError(core.NO_GUILD_DATA)
                        if (world.tw.get('guild_skill_data', skill_id).get('isnew_skill')
                                and not hall_unlocked(world.tw, skill_id, halls)):
                            raise core.GuildError(SKILL_LOCKED)

                    try:
                        await core.sync_locked(world, player, mutate=upgrade,
                                               extra_commit=require_membership)
                    except core.GuildError as error:
                        code = error.code
        await core.send(world, player, method, code, {})


async def init_all_skills(session, name, args):
    """rpc_guild_init_all_skills(). Validates, then refuses: see module gaps."""
    world, player = core.actor(session)
    if player is None:
        return
    method = name + '_back'
    async with core.guild_lock(world):
        if core.actor(session)[1] is not player:
            return
        code = await _member(world, player, session, name)
        if code == core.OK:
            code = reset_code(world.tw, root_of(player),
                              core.base_of(player).get('gold', 0), int(time.time()))
            if code == core.OK:
                core.gap(session, name, 'reset_refund_rule_unproven')
                code = core.PARA
        await core.refuse(world, player, method, code)
