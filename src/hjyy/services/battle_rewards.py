"""One verified TW secret item from the naturally loaded Luori boss."""
import asyncio
from dataclasses import dataclass
from random import random

from hjyy.sync.schema import View
from .monsters import MonsterPoint
from .tables import TableError, positive
from .task_items import NORMAL_BAG, item_entries


SCENE, SERIAL, SECRET = 2096, 1, 42


@dataclass(frozen=True, slots=True)
class Secret:
    category: int
    item: int
    chance: float


def load(tw):
    # The three type-7 entries include two event-summoned bosses. Never turn
    # an explicit @monster or an arbitrary copy of the template into a drop.
    scene = tw.get('scene_info', SCENE)
    if (scene.get('space_no') != SCENE or scene.get('space_type') != 1
            or scene.get('is_team_needed') != 1 or scene.get('monster_level_adjust_mode') != 0
            or scene.get('need_team_type') != 0 or scene.get('team_min_num') != 1
            or scene.get('team_max_num') != 5
            or any(scene.get(k) for k in ('weekly_times', 'daily_times', 'level_min', 'team_same_guild',
                                           'need_team_type_list', 'monster_level_min_max',
                                           'random_monster_type'))):
        raise TableError('scene_info', SCENE, reason='unsupported_reward_scene')
    placement = tw.get('spaces.s2096.monster', SERIAL)
    cond = tw.get('tianjimilu_miwen_condition', SECRET)
    base = tw.get('tianjimilu_miwen_base', SECRET)
    item, chance = cond.get('secret_item_id'), cond.get('monster_percentage')
    if (placement.get('is_loaded') != 1 or cond.get('id') != SECRET or cond.get('type') != 7
            or cond.get('target') != 'target_monster_id'
            or cond.get('target_monster_id') != placement.get('monster_no')
            or type(chance) is not float or not 0 < chance <= 1 or not positive(item)
            or base.get('id') != SECRET or not positive(base.get('type_1'))
            or not positive(base.get('type_3')) or base.get('secret_item_id') != item):
        raise TableError('tianjimilu_miwen_condition', SECRET, reason='invalid_monster_secret')
    row = tw.get('tianjimilu_miwen_stuff', item)
    if (row != tw.get('stuff_items', item) or row.get('no') != item
            or row.get('secret_id') != SECRET or row.get('name') != base.get('name')
            or row.get('wraplimit') != 1 or row.get('cycle_max_num')):
        raise TableError('tianjimilu_miwen_stuff', item, reason='invalid_secret_item')
    return MonsterPoint.load(tw, SCENE, SERIAL), Secret(base['type_1'], item, chance)


@dataclass(slots=True)
class Encounter:
    owner: bytes
    team: bytes
    monster: bytes
    secret: Secret
    contested: bool = False
    won: bool | None = None


def _solo_team(world, owner):
    # Current offline scope: a five-slot team containing only its leader.
    # The original distribution rule for an assisted kill is not available.
    team = world.teams.by_member.get(owner)
    if (team and team.leader == owner and world.teams.groups.get(team.tid) is team
            and len(team.slots) == 5 and [p for p in team.slots if p] == [owner]
            and set(team.profiles) == {owner}):
        return team.tid


async def arrive(world, player):
    if player.actor.body.spaceno != SCENE:
        return
    instance = world.visits.instances.get(SCENE)
    if instance is None:
        return
    records = world.reward_encounters
    if instance in records:
        encounter = records[instance]
        if encounter and not encounter.contested and _solo_team(world, encounter.owner) != encounter.team:
            encounter.contested = True
        return
    owner = player.actor.entity.wire_id
    team = _solo_team(world, owner)
    if (not team or world.teams.active(owner) is not player or player.combat.dead
            or (SCENE, SERIAL) in world.monsters):
        return
    # Reserve the instance before yielding to the formula/table loader. Only
    # the original owner can qualify, even if another team arrives meanwhile.
    records[instance] = None
    tw = world.tw
    retry = True
    try:
        point, secret = await asyncio.to_thread(load, tw)
        if (world.tw is not tw or world.visits.instances.get(SCENE) != instance
                or player.actor.body.spaceno != SCENE or world.teams.active(owner) is not player
                or _solo_team(world, owner) != team or point.key in world.monsters):
            return
        mob = point.create(world.app)
        records[instance] = Encounter(owner, team, mob.entity.wire_id, secret)
        world.monsters[point.key] = mob
    except TableError as exc:
        # An unsupported table must not close the viewer or retry every tick.
        # Leave this instance disabled. A cancelled arrival may instead retry.
        retry = False
        world.app.gaps.error(exc, player.session)
    finally:
        if retry and records[instance] is None:
            del records[instance]


def participation(world, player, mob):
    """Remember contributors even if the aggro table is later cleared."""
    if player.actor.body.spaceno != SCENE:
        return
    encounter = world.reward_encounters.get(world.visits.instances.get(SCENE))
    if (not encounter or encounter.monster != mob.entity.wire_id
            or world.monsters.get((SCENE, SERIAL)) is not mob or mob.body.died is not None):
        return
    if (player.actor.entity.wire_id != encounter.owner
            or world.teams.active(encounter.owner) is not player
            or _solo_team(world, encounter.owner) != encounter.team):
        encounter.contested = True
    return encounter


def assisted(world, player, ally):
    if player is not ally and ally.actor.body.spaceno == SCENE and ally.combat.in_battle:
        encounter = world.reward_encounters.get(world.visits.instances.get(SCENE))
        if encounter and ally.actor.entity.wire_id == encounter.owner:
            encounter.contested = True


def outcome(encounter, bag, unlocked):
    # TianjimiluService:198,294,397–417. The physical item and reading the
    # entry are separate actions. Do not silently activate the secret.
    secret = encounter.secret
    if encounter.contested:
        return 'contested'
    if SECRET in unlocked.get(secret.category, {}):
        return 'unlocked'
    items = [row['No'] for _, row in item_entries(bag)]
    if secret.item in items:
        return 'held'
    if encounter.won is None:
        encounter.won = random() < secret.chance
    if not encounter.won:
        return 'miss'
    if len(items) >= bag['capacity']:
        return 'reward_capacity'
    return 'grant'


def evaluate(world, player, strikes):
    if player.actor.body.spaceno != SCENE:
        return None, None
    for strike in strikes:
        encounter = participation(world, player, strike.target)
        if not encounter or strike.health:
            continue
        state = player.actor.properties
        bag = state.snapshot_root(NORMAL_BAG, View.STORE)
        unlocked = (state.snapshot_root('tianjimilu', View.STORE).get('news_unlocked', {})
                    if state.has_root('tianjimilu') else {})
        result = outcome(encounter, bag, unlocked)
        return result, encounter.secret.item
    return None, None
