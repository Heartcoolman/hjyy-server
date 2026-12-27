"""TW 63.1.1.79 行当养成 requests (Wave P7-B). server-only draft.

Rules, evidence and gaps: services/xingdang_growth.py. Arities are the client
call sites. new_identity_confirm_identity and identity_get_all_count stay in
imp_identity.py.
"""
from hjyy.services import xingdang_growth as growth
from .registry import Method

NEW_NEED = (('identity', 'business_fee_value'),)
EQUIP_NEED = NEW_NEED + (('identity_equips_data', None), ('equip_stuffs_data', None))
OLD_NEED = (('identity', 'craft_skill_level'),)
ATTR_NAME = growth.string(32)
EQUIP_ID = growth.string(64)
SKILL = growth.integer(1, 100_000)
COUNT = growth.integer(1, 1000)


async def _new(session, name, event, operate, *, need=NEW_NEED):
    def replies(code, payload, state):
        return [('new_identity_do_event', {'error': code, 'event': event, 'data': payload})]

    await growth.run(session, name, need=need, operate=operate, replies=replies, ok=growth.OK)


async def _old(session, name, event, operate):
    def replies(code, payload, state):
        return [('identity_do_event', {'event': event, 'errcode': code, 'data': payload})]

    await growth.run(session, name, need=OLD_NEED, operate=operate, replies=replies,
                     ok=growth.OLD_OK)


async def new_identity_upgrade_level(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _new(session, name, growth.E_UPGRADE_LEVEL,
               lambda data, tw, now, bound: growth.upgrade_level(data, tw))


async def new_identity_upgrade_skill(session, name, args):
    values = growth.parse(session, name, args, SKILL)
    if values is None:
        return
    await _new(session, name, growth.E_UPGRADE_SKILL,
               lambda data, tw, now, bound: growth.upgrade_skill(data, tw, values[0]))


async def new_identity_assign_attr(session, name, args):
    values = growth.parse(session, name, args, growth.mapping(8))
    if values is None:
        return
    await _new(session, name, growth.E_ASSIGN_ATTR,
               lambda data, tw, now, bound: growth.assign_attr(data, tw, values[0]))


async def new_identity_take_on_equip(session, name, args):
    values = growth.parse(session, name, args, EQUIP_ID)
    if values is None:
        return
    await _new(session, name, growth.E_TAKE_ON,
               lambda data, tw, now, bound: growth.take_on_equip(data, tw, values[0]),
               need=EQUIP_NEED)


async def new_identity_take_off_equip(session, name, args):
    values = growth.parse(session, name, args, EQUIP_ID)
    if values is None:
        return
    await _new(session, name, growth.E_TAKE_OFF,
               lambda data, tw, now, bound: growth.take_off_equip(data, tw, values[0]),
               need=EQUIP_NEED)


async def identity_upgrade(session, name, args):
    from . import imp_b2_xingdang_jail
    if imp_b2_xingdang_jail.supports(session):
        return await imp_b2_xingdang_jail.handle(session, name, args)
    # level_type is an attribute name (identity_property_new).
    if growth.parse(session, name, args, ATTR_NAME, COUNT) is None:
        return
    await _old(session, name, growth.E_IDENTITY_UPGRADE,
               lambda data, tw, now, bound: growth.old_gate(data, 'identity_attr_base_not_loaded'))


async def identity_upgrade_multi_level(session, name, args):
    await identity_upgrade(session, name, args)


async def identity_upgrade_attr_to_max(session, name, args):
    from . import imp_b2_xingdang_jail
    if imp_b2_xingdang_jail.supports(session):
        return await imp_b2_xingdang_jail.handle(session, name, args)
    if growth.parse(session, name, args, ATTR_NAME) is None:
        return
    await _old(session, name, growth.E_IDENTITY_UPGRADE,
               lambda data, tw, now, bound: growth.old_gate(data, 'identity_attr_base_not_loaded'))


async def identity_upgrade_craft_skill(session, name, args):
    values = growth.parse(session, name, args, SKILL)
    if values is None:
        return
    await _old(session, name, growth.E_CRAFT_SKILL_UPGRADE,
               lambda data, tw, now, bound: growth.upgrade_craft_skill(data, tw, values[0]))


async def identity_reset_cultivate_level(session, name, args):
    from . import imp_b2_xingdang_jail
    if imp_b2_xingdang_jail.supports(session):
        return await imp_b2_xingdang_jail.handle(session, name, args)
    if growth.parse(session, name, args) is None:
        return
    await _old(session, name, growth.E_CLEAR_CULTIVATE,
               lambda data, tw, now, bound: growth.old_gate(data, 'cultivate_reset_rules_unknown'))


async def identity_clear_identity(session, name, args):
    from . import imp_b2_xingdang_jail
    if imp_b2_xingdang_jail.supports(session):
        return await imp_b2_xingdang_jail.handle(session, name, args)
    if growth.parse(session, name, args, growth.flag) is None:
        return
    await _old(session, name, growth.E_CLEAR_IDENTITY,
               lambda data, tw, now, bound: growth.old_gate(data, 'clear_identity_fee_unknown'))


async def identity_life_produce(session, name, args):
    if growth.parse(session, name, args) is None:
        return
    await _old(session, name, growth.E_LIFE_PRODUCE,
               lambda data, tw, now, bound: growth.old_gate(data, 'life_produce_output_unknown'))


async def identity_use_skill(session, name, args):
    # skill_data is whatever the skill needs; only the skill number is read.
    values = growth.parse(session, name, args, SKILL, lambda value: True)
    if values is None:
        return
    await _old(session, name, growth.E_CRAFT_SKILL_USE,
               lambda data, tw, now, bound: growth.use_skill(data, tw, values[0]))


async def rpc_new_identity_steal_npc(session, name, args):
    if growth.parse(session, name, args, lambda value: type(value) in (int, str, bytes)) is None:
        return
    await _new(session, name, growth.E_STEAL_NPC,
               lambda data, tw, now, bound: growth.npc_gate(data, 'npc_steal_rules_unknown'))


async def rpc_new_identity_rob_npc(session, name, args):
    if growth.parse(session, name, args, lambda value: type(value) in (int, str, bytes)) is None:
        return
    await _new(session, name, growth.E_ROB_NPC,
               lambda data, tw, now, bound: growth.npc_gate(data, 'npc_rob_rules_unknown'))


async def rpc_elite_chef_shop_get_item_by_pid(session, name, args):
    # elite_chef_shop_service:113-116 -> E_GET_ITEMS_BY_PID=7.
    # delivery_shop_page:974 iterates sid -> sale_info (No, price, sid).
    from hjyy.services import day_play, p10_scene, xingdang_specials as specials
    from hjyy.sync.schema import View

    if len(args) != 1 or type(args[0]) is not bytes or len(args[0]) not in (12, 16):
        day_play.gap(session, name, 'invalid_argument')
        return
    async with day_play.owner(session, specials.SHOP, name) as buyer:
        if buyer is None:
            return
        seller = p10_scene.by_id(session.app.world, args[0])
        listings = seller.actor.properties.snapshot_root(specials.SHOP, View.OWNER) if seller else {}
        sales = {sid: dict(sid=sid, No=item['No'], price=item['price'])
                 for sid, item in listings.items()
                 if item.get('sid') == sid and item.get('wrap_count') == 1
                 and 'price' in item and 'No' in item}
        await p10_scene.deliver(buyer, 'rpc_elite_chef_shop_do_event',
                                dict(event=7, e_c=specials.OK if seller else specials.ERR_NOT_ITEM,
                                     data=sales))


ROUTES = {
    'rpc_elite_chef_shop_get_item_by_pid': Method(rpc_elite_chef_shop_get_item_by_pid, (1,), 'catalog'),
    'new_identity_upgrade_level': Method(new_identity_upgrade_level, (0,), 'catalog'),
    'new_identity_upgrade_skill': Method(new_identity_upgrade_skill, (1,), 'catalog'),
    'new_identity_assign_attr': Method(new_identity_assign_attr, (1,), 'catalog'),
    'new_identity_take_on_equip': Method(new_identity_take_on_equip, (1,), 'catalog'),
    'new_identity_take_off_equip': Method(new_identity_take_off_equip, (1,), 'catalog'),
    'identity_upgrade': Method(identity_upgrade, (2,), 'catalog'),
    'identity_upgrade_multi_level': Method(identity_upgrade_multi_level, (2,), 'catalog'),
    'identity_upgrade_attr_to_max': Method(identity_upgrade_attr_to_max, (1,), 'catalog'),
    'identity_upgrade_craft_skill': Method(identity_upgrade_craft_skill, (1,), 'catalog'),
    'identity_reset_cultivate_level': Method(identity_reset_cultivate_level, (0,), 'catalog'),
    'identity_clear_identity': Method(identity_clear_identity, (1,), 'catalog'),
    'identity_life_produce': Method(identity_life_produce, (0,), 'catalog'),
    'identity_use_skill': Method(identity_use_skill, (2,), 'catalog'),
    'rpc_new_identity_steal_npc': Method(rpc_new_identity_steal_npc, (1,), 'catalog'),
    'rpc_new_identity_rob_npc': Method(rpc_new_identity_rob_npc, (1,), 'catalog'),
}
