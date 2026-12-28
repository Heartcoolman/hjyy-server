"""TW 63.1.1.79 P7-C routes: life skills, 市井百业 (identity work) and 作坊打造. server-only draft.

Registers 22 C2S RPCs from the TW catalog. Never re-registers:
- life_attr_fetch_attrs (imp_local_queries.py READ stub);
- rpc_life_equip_unequip / rpc_life_equip_close_umbrella (imp_phone_cleanup.py).

Every handler fails closed until all six p7_life_craft roots are part of the
avatar schema (gap `life_craft_roots_not_integrated`), and runs through
day_play.transact: only a successful operation commits its trial state, so a
failed request leaves state untouched (except the prepare-time root defaults).

C2S -> S2C:
  interact_com_learn_skill(3) -> interact_com_learn_skill_back(e_c, data)
  rpc_interactcom_collect(2) -> rpc_interactcom_collect_back(e_c)
  rpc_interactcom_fish_pool_collect(2) -> rpc_start_show_collect_bar(no, id)
  rpc_interactcom_collect_accelerate(2) -> rpc_interactcom_collect_accelerate_back(e_c, data)
  rpc_ahead_finish_collect(1) -> rpc_interactcom_finish_collect_back(e_c)
  rpc_interactcom_occupy_use(1) -> rpc_interactcom_occupy_use_back(e_c)
  rpc_interactcom_release_use(1) (no reply)
  rpc_interactcom_get_build_interactcom_info(1) -> rpc_interactcom_get_build_interactcom_info_back(e_c, data)
  life_attr_hum_modify_water_level(1) (no reply)
  rpc_life_equips_equip_stuff(2) -> rpc_life_equips_equip_stuff_back(e_c)
  rpc_life_equips_open_suit_fangan(0) -> rpc_life_equips_open_suit_fangan_back(e_c)
  rpc_life_equip_active_suit_fangan(2) (no reply)
  rpc_life_equip_clear_destroy_record(0) (no reply)
  rpc_life_equip_equip(1) (no reply)
  rpc_life_equip_open_umbrella(0) (no reply)
  rpc_identity_work_talent_upgrade(1) -> identity_work_do_event(err, event, data)
  rpc_identity_work_talent_inlay(2) -> identity_work_do_event(err, event, data)
  rpc_identity_work_talent_inlay_off(1) -> identity_work_do_event(err, event, data)
  rpc_identity_work_talent_authenticate(1) -> identity_work_do_event(err, event, data)
  rpc_identity_work_talent_skill_activate(1) -> identity_work_do_event(err, event, data)
  rpc_identity_work_clean_read_point(1) -> identity_work_do_event(err, event, data)
  rpc_forge_equip(4) -> rpc_forge_equip_back(action, errcode, e_No, e_ID)

Argument counts are defended here as well as by the catalog: a call with the
wrong number of arguments answers the route's failure code instead of raising.
"""
import asyncio
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.schema import View
from hjyy.services import day_play, equip_forge, equipment, identity_work, life_skills
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync import p7_life_craft
from hjyy.sync.equipment import BAG as EQUIP_BAG
from .registry import Method

OK = day_play.OK
FISH_POOL = 'rpc_interactcom_fish_pool_collect'

# name -> (sync root checked by day_play.owner, sampled catalog arity)
ROUTE_INFO = {
    'interact_com_learn_skill': (p7_life_craft.INTERACTCOM_SKILL, 3),
    'rpc_interactcom_collect': (p7_life_craft.INTERACTCOM_SKILL, 2),
    FISH_POOL: (p7_life_craft.INTERACTCOM_SKILL, 2),
    'rpc_interactcom_collect_accelerate': (p7_life_craft.INTERACTCOM_SKILL, 2),
    'rpc_ahead_finish_collect': (p7_life_craft.INTERACTCOM_SKILL, 1),
    'rpc_interactcom_occupy_use': (p7_life_craft.INTERACTCOM_SKILL, 1),
    'rpc_interactcom_release_use': (p7_life_craft.INTERACTCOM_SKILL, 1),
    'rpc_interactcom_get_build_interactcom_info': (p7_life_craft.INTERACTCOM_SKILL, 1),
    'life_attr_hum_modify_water_level': (p7_life_craft.LIFE_ATTR, 1),
    'rpc_life_equips_equip_stuff': (p7_life_craft.LIFE_EQUIPS, 2),
    'rpc_life_equips_open_suit_fangan': (p7_life_craft.LIFE_EQUIPS, 0),
    'rpc_life_equip_active_suit_fangan': (p7_life_craft.LIFE_EQUIPS, 2),
    'rpc_life_equip_clear_destroy_record': (p7_life_craft.LIFE_EQUIPS, 0),
    'rpc_life_equip_equip': ('anqi_data', 1),
    'rpc_life_equip_open_umbrella': ('anqi_data', 0),
    'rpc_identity_work_talent_upgrade': (p7_life_craft.IDENTITY_WORK, 1),
    'rpc_identity_work_talent_inlay': (p7_life_craft.IDENTITY_WORK, 2),
    'rpc_identity_work_talent_inlay_off': (p7_life_craft.IDENTITY_WORK, 1),
    'rpc_identity_work_talent_authenticate': (p7_life_craft.IDENTITY_WORK, 1),
    'rpc_identity_work_talent_skill_activate': (p7_life_craft.IDENTITY_WORK, 1),
    'rpc_identity_work_clean_read_point': (p7_life_craft.IDENTITY_WORK, 1),
    'rpc_forge_equip': (EQUIP_BAG, 4),
}

ROUTE_NAMES = tuple(ROUTE_INFO)
C2S = {name: arity for name, (_, arity) in ROUTE_INFO.items()}

NO_REPLY = frozenset({
    'rpc_interactcom_release_use',
    'life_attr_hum_modify_water_level',
    'rpc_life_equip_active_suit_fangan',
    'rpc_life_equip_clear_destroy_record',
    'rpc_life_equip_equip',
    'rpc_life_equip_open_umbrella',
})

_EQUIP_BAG_ROUTES = frozenset({'rpc_forge_equip', 'rpc_life_equips_equip_stuff'})
_NORMAL_BAG_ROUTES = frozenset({
    'rpc_ahead_finish_collect',
    'rpc_identity_work_talent_upgrade',
    'rpc_identity_work_talent_skill_activate',
    'rpc_forge_equip',
})

_IDENTITY = {
    'rpc_identity_work_talent_upgrade': (identity_work.upgrade_talent, identity_work.ERR_NOT_STUFF),
    'rpc_identity_work_talent_inlay': (identity_work.inlay_stuff, identity_work.ERR_NOT_HAS_STUFF),
    'rpc_identity_work_talent_inlay_off': (identity_work.inlay_off, identity_work.ERR_NOT_STUFF),
    'rpc_identity_work_talent_authenticate': (identity_work.authenticate,
                                              identity_work.ERR_NOT_A_AUTHENTICATE_STUFF),
    'rpc_identity_work_talent_skill_activate': (identity_work.activate_talent_skill,
                                                identity_work.ERR_NOT_STUFF),
    'rpc_identity_work_clean_read_point': (identity_work.clean_read_point,
                                           identity_work.ERR_NOT_STUFF),
}


def _stuff_initial(tw, number, fallback):
    table = tw.rows.get('stuff_config')
    row = table.get(number) if hasattr(table, 'get') else None
    if hasattr(row, 'get') and type(row.get('initial_num')) is int and row['initial_num'] > 0:
        return row['initial_num']
    return fallback


async def abandon(session):
    """mining:437. Only interrupt our own live interaction."""
    name = 'rpc_abandon_collect'
    async with day_play.owner(session, p7_life_craft.INTERACTCOM_SKILL, name) as player:
        if player is None:
            return False
        props = player.actor.properties
        root = props.snapshot_root(p7_life_craft.INTERACTCOM_SKILL, View.STORE)
        if not root.get('collect_wire'):
            return False

        def cancel(state):
            life_skills.clear_collect(state[p7_life_craft.INTERACTCOM_SKILL])
            return OK

        await day_play.transact(session, player, name, lambda state: None, cancel,
                                lambda code, data: [])
        return True


async def _complete(session, wire, end_ms):
    # Ordinary MiningWork waits for the server's finish reply. An early finish
    # packet and the scheduled callback compete under the same player lock.
    await asyncio.sleep(max(0, end_ms / 1000 - time.time()))
    if session.state == 'IN_GAME' and getattr(session, 'entity', None) is not None:
        await operate(session, 'rpc_ahead_finish_collect', (wire,), expected=end_ms)


async def operate(session, name, args, *, expected=None):
    if expected is None and name in ('rpc_interactcom_collect', 'rpc_ahead_finish_collect'):
        from hjyy.services import dungeon_interactions, p11_battlefield as pvp, p11_treasure_guild_war as wars
        if await dungeon_interactions.request(session, name, args):
            return
        if await pvp.intercept(session, name, args) or (
                name == 'rpc_interactcom_collect' and await wars.collect_force(session, name, args)):
            return
    root = ROUTE_INFO[name][0]
    async with day_play.owner(session, root, name) as player:
        if player is None:
            return
        if expected is not None:
            saved = player.actor.properties.snapshot_root(root, View.STORE)
            if (saved.get('collect', {}).get('end_ms') != expected
                    or saved.get('collect_wire') != args[0]):
                return
            if saved['collect'].get('water_id'):
                # A fish must be reeled in. The server timer only expires the
                # matching cast, never grants a catch or closes a later cast.
                def expire(state):
                    life_skills.clear_collect(state[root])
                    return OK

                # A later scene may already have another progress bar.
                cast = saved['collect']
                expired = []
                if cast['epoch'] == player.view.epoch and cast['scene'] == player.actor.body.spaceno:
                    expired = [('rpc_interactcom_finish_collect_back', life_skills.FISH_TIMEOUT),
                               ('rpc_hide_collect_bar',)]
                await day_play.transact(session, player, name, lambda state: None, expire,
                                        lambda code, data: expired)
                return
        schema = player.actor.properties.schema
        if any(entry not in schema.children for entry in p7_life_craft.ROOTS):
            day_play.gap(session, name, 'life_craft_roots_not_integrated')
            return
        tw = session.app.world.tw
        box = {}
        if name in ('rpc_interactcom_collect', FISH_POOL, 'rpc_ahead_finish_collect'):
            harvest = life_skills.harvest_view(player, tw)
        if name == FISH_POOL and len(args) == 2 and type(args[0]) is int:
            # mining:261 sends (region_id, str(tool_id)). imp_collect:12 sets
            # collect_id and delivers check_back, so MiningCheck:326 can move
            # to work without an entity. interact_com_service:1047 echoes id.
            box['wire'] = session.app.codec.wire(new_id())

        def before(state):
            p7_life_craft.initialize(state, tw)
            if name in _EQUIP_BAG_ROUTES:
                equipment.initialize(state, tw)
                bag = state.get(EQUIP_BAG)
                if type(bag) is not dict:
                    bag = state[EQUIP_BAG] = {}
                if 'capacity' not in bag:
                    bag['capacity'] = _stuff_initial(tw, 1, 30)
            if name in _NORMAL_BAG_ROUTES:
                bag = state.get(NORMAL_BAG)
                if type(bag) is not dict:
                    bag = state[NORMAL_BAG] = {}
                if 'capacity' not in bag:
                    bag['capacity'] = _stuff_initial(tw, 2, 40)

        def run(trial):
            args_list = list(args) if isinstance(args, (list, tuple)) else []
            count = len(args_list)
            if name == 'interact_com_learn_skill':
                if count != 3:
                    box['data'] = {'data': [0, 0]}
                    return life_skills.LEARN_SKILL_FAIL
                code, box['data'] = life_skills.learn_skill(trial, tw, *args_list)
                return code
            if name in ('rpc_interactcom_collect', FISH_POOL):
                if count != 2:
                    return life_skills.COLLECT_DATA_INVALID
                prior = trial[root].get('collect', {}).get('end_ms')
                if name == FISH_POOL:
                    if 'wire' not in box:
                        return life_skills.COLLECT_DATA_INVALID
                    code = life_skills.start_collect(trial, tw, box['wire'], args_list[1],
                                                     view=harvest, water_id=args_list[0])
                else:
                    code = life_skills.start_collect(trial, tw, *args_list, view=harvest)
                if code == OK and (name == FISH_POOL or trial[root]['collect']['end_ms'] != prior):
                    box['timer'] = trial[root]['collect']['end_ms']
                return code
            if name == 'rpc_interactcom_collect_accelerate':
                if count != 2:
                    box['data'] = {'collect_id': 0, 'accelerate_level': 0}
                    return life_skills.ACCELERATE_WRONG_TARGET
                code, box['data'] = life_skills.accelerate_collect(trial, tw, *args_list)
                return code
            if name == 'rpc_ahead_finish_collect':
                if count != 1:
                    return life_skills.COLLECT_DATA_INVALID
                box['fishing'] = trial[root].get('collect', {}).get('water_id')
                code, box['data'] = life_skills.finish_collect(trial, tw, *args_list, view=harvest)
                return code
            if name == 'rpc_interactcom_occupy_use':
                if count != 1:
                    return life_skills.COLLECT_DATA_INVALID
                return life_skills.occupy_use(trial, tw, *args_list)
            if name == 'rpc_interactcom_release_use':
                if count != 1:
                    return life_skills.COLLECT_DATA_INVALID
                return life_skills.release_use(trial, tw, *args_list)
            if name == 'rpc_interactcom_get_build_interactcom_info':
                if count != 1:
                    box['data'] = {'data': {}}
                    return life_skills.INTER_COM_CAN_NOT_USE
                code, box['data'] = life_skills.build_interactcom_info(trial, tw, *args_list)
                return code
            if name == 'life_attr_hum_modify_water_level':
                if count != 1:
                    return life_skills.INTER_COM_CAN_NOT_USE
                return life_skills.modify_water_level(trial, tw, *args_list)
            if name == 'rpc_life_equips_equip_stuff':
                if count != 2:
                    return life_skills.NO_EQUIP
                return life_skills.equip_stuff(trial, tw, *args_list)
            if name == 'rpc_life_equips_open_suit_fangan':
                return life_skills.open_suit_fangan(trial, tw)
            if name == 'rpc_life_equip_active_suit_fangan':
                if count != 2:
                    return life_skills.FANGAN_NO_EXISTS
                return life_skills.active_suit_fangan(trial, tw, *args_list)
            if name == 'rpc_life_equip_clear_destroy_record':
                return life_skills.clear_destroy_record(trial, tw)
            if name == 'rpc_life_equip_equip':
                if count != 1:
                    return life_skills.INTER_COM_CAN_NOT_USE
                return life_skills.equip_life_weapon(trial, tw, *args_list)
            if name == 'rpc_life_equip_open_umbrella':
                return life_skills.open_umbrella(trial, tw)
            if name in _IDENTITY:
                function, bad_arity = _IDENTITY[name]
                if count != ROUTE_INFO[name][1]:
                    box['event'], box['data'] = 0, {}
                    return bad_arity
                err, event, data = function(trial, tw, *args_list)
                box['event'], box['data'] = event, data
                return err
            if name == 'rpc_forge_equip':
                if count != 4:
                    e_no = args_list[0] if count and type(args_list[0]) is int else 0
                    box.update(action=equip_forge.FAILD, errcode=equip_forge.NO_EQUIP,
                               e_no=e_no, e_id='')
                    return equip_forge.NO_EQUIP
                action, errcode, e_no, e_id = equip_forge.forge(trial, tw, *args_list)
                box.update(action=action, errcode=errcode, e_no=e_no, e_id=e_id)
                return OK if errcode == equip_forge.SUCCEED else errcode
            raise KeyError(name)

        def replies(code, state):
            if name == 'interact_com_learn_skill':
                return [('interact_com_learn_skill_back', code,
                         box.get('data') or {'data': [0, 0]})]
            if name == FISH_POOL and code == OK:
                water = tw.get('spaces.s5.fishPoint', args[0])
                return [('rpc_start_show_collect_bar', str(water['fish_interact_no']), box['wire'])]
            if name in ('rpc_interactcom_collect', FISH_POOL):
                return [('rpc_interactcom_collect_back', code)]
            if name == 'rpc_interactcom_collect_accelerate':
                return [('rpc_interactcom_collect_accelerate_back', code,
                         box.get('data') or {'collect_id': 0, 'accelerate_level': 0})]
            if name == 'rpc_ahead_finish_collect':
                if box.get('fishing') and code == OK:
                    # imp_interactcom:41 closes the fishing animation, then
                    # imp_collect:24 dispatches mining_over (mining:430).
                    return [('rpc_interactcom_finish_collect_back', code), ('rpc_hide_collect_bar',)]
                return [('rpc_interactcom_finish_collect_back', code)]
            if name == 'rpc_interactcom_occupy_use':
                return [('rpc_interactcom_occupy_use_back', code)]
            if name == 'rpc_interactcom_get_build_interactcom_info':
                return [('rpc_interactcom_get_build_interactcom_info_back', code,
                         box.get('data') or {'data': {}})]
            if name == 'rpc_life_equips_equip_stuff':
                return [('rpc_life_equips_equip_stuff_back', code)]
            if name == 'rpc_life_equips_open_suit_fangan':
                return [('rpc_life_equips_open_suit_fangan_back', code)]
            if name in _IDENTITY:
                if code == OK:
                    return [('identity_work_do_event', code, box.get('event', 0),
                             box.get('data', {}))]
                return [('identity_work_do_event', code, 0, {})]
            if name == 'rpc_forge_equip':
                return [('rpc_forge_equip_back', box['action'], box['errcode'],
                         box['e_no'], box['e_id'])]
            return []

        code = await day_play.transact(session, player, name, before, run, replies)
        if code == OK and box.get('timer'):
            asyncio.create_task(_complete(session, box.get('wire', args[0]), box['timer']))


ROUTES = {name: Method(operate, (arity,), 'catalog') for name, (_, arity) in ROUTE_INFO.items()}
