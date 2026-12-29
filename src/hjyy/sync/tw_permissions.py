"""Check the local allowlist against the TW property declarations at catalog startup."""
from functools import cache

from hjyy.services.tw_contracts import property_schema
from hjyy.services.chat_contract import FRIENDS, JINGMAI_PLANS
from hjyy.services.tables import TableError
from .schema import View
from . import p8_mingge, p8_xingzhen, p8_achieve_book, p8_social, p8_r3
from . import p9p11
from .avatar import catalog_extensions

_PREFIX = 'hexm/common/property_define/'
# Container flags on base/attr do not describe the child channels. See
# other_avatar.* and common_prop/attr_base, not just avatar/__init__.py.
_GROUPS = {
    'valentine': ('avatar/valentine.ValentineProp',),
    'emotion': ('avatar/emotion.EmotionProp',),
    'chat': ('avatar/chat.Chat',),
    'pvp_level': ('avatar/pvp_level.PVP_Level_Prop',),
    'appearance': ('avatar/appearance.AppearanceData',),
    'numerical_plan': ('avatar/numerical_plan.NumericalPlan',),
    'anqi_data': ('other_avatar/anqi.AnqiProp',),
    'interactcom': ('other_avatar/interactcom.Interactcom',),
    'damage_stat_data': ('avatar/damage_stat.DamageStat',),
    'chamber_data': ('avatar/chamber.ChamberProp',),
    'gameplay_opening': ('avatar/gameplay_opening.GameplayOpening',),
    'combat': ('other_avatar/combat.CombatProp', 'avatar/combat.CombatProp'),
    'buffs_data': ('common_prop/buff_base.Buffs',),
    'base': ('other_avatar/player_base.PlayerBase', 'avatar/player_base.PlayerBase'),
    'attr': ('common_prop/attr_base.Attr', 'common_prop/attr.Attr',
             'other_avatar/attr.PlayerAttr', 'avatar/attr.PlayerAttr'),
    'equip_views': ('other_avatar/equip_views.EquipViews', 'avatar/equip_views.EquipViews'),
    'mounts_data': ('other_avatar/equip_views.Mounts',),
    'mount': ('other_avatar/mount.MountProperty', 'avatar/mount.MountProperty'),
    'jump': ('other_avatar/jump.JumpAttr', 'avatar/jump.JumpAttr'),
    'move_data': ('other_avatar/move.MoveProp', 'avatar/move.MoveProp'),
    'player_setting_data': ('avatar/player_setting.PlayerSetting',),
    'misc': ('avatar/misc.Misc',),
    'team': ('other_avatar/team.TeamProp', 'avatar/team.TeamProp'),
    'zongmen': ('avatar/zongmen.ZongMenProperty',),
    'auction': ('avatar/auction.AuctionProp',),
    'peddler_data': ('avatar/sale.SaleProp', 'avatar/sale.PeddlerProp'),
    'market_data': ('avatar/sale.SaleProp', 'avatar/sale.MarketProp'),
    'benefit_data': ('avatar/benefit.BenefitProp',),
    'level_gift': ('avatar/level_gift.LevelGiftData',),
    'fund': ('avatar/fund.FundProp',),
    'beginner_treasury_reward': ('avatar/beginner_treasury_reward.BeginnerTreasuryReward',),
    'green_hand': ('avatar/green_hand_task_opt.GreenHandTaskOpt',),
    'login_reward': ('avatar/login_reward.LoginReward',),
    'zongmen_draw_card': ('avatar/zongmen_draw_card.ZongMenDrawCard',),
    'zongmen_cards': ('avatar/zongmen_card.ZongMenCards',),
    'zongmen_skills': ('avatar/zongmen_skill.ZongMenSkills',),
    'day_play': ('avatar/day_play.DayPlayProperty',),
    'signin': ('avatar/signin.Signin',),
    'school_play': ('avatar/school_play.SchoolPlayProp',),
    'online_gift_data': ('avatar/online_gift.OnlineGiftProp',),
    'replace_effect': ('other_avatar/replace_effect.ReplaceEffect', 'avatar/replace_effect.ReplaceEffect'),
    'mall_data': ('avatar/mall.MallProp',),
    'bind_diamond': ('avatar/common_shop_item.CommonShop', 'avatar/bind_diamond_shop.ShopBag'),
    'silver_bank_data': ('avatar/silver_bank.SilverBankProp',),
    'hongbao': ('avatar/hongbao.HongBaoProp',),
    'guild': ('other_avatar/guild.GuildProperty', 'avatar/guild.GuildProperty'),
    'piaomiaolu': ('avatar/piaomiaolu.PiaomiaoluProp',),
    'rank': ('avatar/rank.Rank',),
    'career': ('avatar/career.CareerProp',),
    'identity': ('other_avatar/identity.IdentityProp', 'avatar/identity.IdentityProp'),
    'fuyuan_data': ('avatar/fuyuan.FuyuanProp',),
    'lunjian': ('other_avatar/lunjian.LunjianProp', 'avatar/lunjian.LunjianProp'),
    'arena': ('avatar/arena.ArenaProp',),
    'title': ('other_avatar/title.TitleProp', 'avatar/title.TitleProp'),
}
for _module in (p8_mingge, p8_xingzhen, p8_achieve_book, p8_social, p8_r3, *p9p11.MODULES):
    _GROUPS.update(_module.PERMISSIONS_GROUPS)
for _module in catalog_extensions():
    _GROUPS.update(getattr(_module, 'PERMISSIONS_GROUPS', {}))
_LOCAL = {'wardrobe', 'world_chat_ready_ms', 'trial_charge_ts'}


@cache
def _members(group):
    result = {}
    for ref in _GROUPS[group]:
        module, name = ref.rsplit('.', 1)
        classes = property_schema()['modules'][_PREFIX + module + '.py']['classes']
        cls = next(c for c in classes if c['name'] == name)
        result.update({prop['name']: prop for prop in cls['properties']})
    return result


def _check(prop, rule, root, field=None, *, derived=False):
    mask = prop.get('flag_mask') if prop else None
    flags = property_schema()['property_flag_bits']
    if mask is None:
        raise TableError(root, field=field, reason='unknown_declaration')
    if rule.allows(View.OBSERVER) and not mask & flags['ALL_CLIENTS']:
        raise TableError(root, field=field, reason='private_field')
    if rule.allows(View.OWNER) and not mask & (flags['OWN_CLIENT'] | flags['ALL_CLIENTS']):
        # The owner panel also reads server-computed, persistent scores and
        # combat stats, only through explicit entries in the local schema.
        if not derived or not mask & flags['PERSISTENT'] or mask & flags['SERVER_ONLY']:
            raise TableError(root, field=field, reason='server_field')
    if rule.allows(View.STORE) and not mask & flags['PERSISTENT']:
        raise TableError(root, field=field, reason='transient_field')


def verify_permissions(schema):
    doc = property_schema()
    owner = doc['root_entities']['avatar']['properties']
    peer = doc['root_entities']['other_avatar']['properties']
    for key, rule in schema.children.items():
        if key in _LOCAL:
            if rule.allows(View.OBSERVER) or key in ('world_chat_ready_ms', 'trial_charge_ts') and rule.allows(View.OWNER):
                raise TableError(key, reason='local_field')
            continue
        if not rule.allows(View.OWNER):
            continue
        if key == 'hostnum':
            props = doc['modules']['engine/client/ClientEntity.py']['classes']
            _check(next(p for c in props if c['name'] == 'AvatarEntity'
                        for p in c['properties'] if p['name'] == key), rule, key)
            continue
        if key not in owner or rule.allows(View.OBSERVER) and key not in peer:
            raise TableError(key, reason='unknown_entity_root')
        # GameplayOpening is owner-only. Its has_open child carries PERSISTENT.
        if key == 'replace_effect':
            # The container has ALL_CLIENTS (4), its persisted members have
            # their own flags. Check both public declarations and each item.
            from dataclasses import replace
            from .schema import Flag
            visible = replace(rule, flags=rule.flags & ~Flag.PERSISTENT, children={})
            _check(owner[key], visible, key)
            _check(peer[key], visible, key)
            classes = doc['modules'][_PREFIX + 'avatar/replace_effect.py']['classes']
            for bag, cls in (('bag', 'ReplaceEffectItem'), ('freeze_bag', 'ReplaceEffectFreezeItem')):
                fields = next(c for c in classes if c['name'] == cls)['properties']
                members = {p['name']: p for p in fields}
                for name, item in rule.children[bag].item.children.items():
                    _check(members.get(name), item, key, name)
        elif key not in ('base', 'attr', 'jump', 'combat', 'buffs_data',
                       'gameplay_opening', 'team', 'title', 'fall'):
            _check(owner[key], rule, key)
        if key in _GROUPS:
            fields = _members(key)
            for field, child in rule.children.items():
                if key == 'base' and field == 'GraphParameters' and child.kind is dict:
                    # Engine-initialized empty animation map. No persistent entries.
                    if child.children or child.item or child.allows(View.STORE):
                        raise TableError(key, field=field, reason='animation_map')
                    continue
                if child.allows(View.OWNER):
                    _check(fields.get(field), child, key, field,
                           derived=key == 'attr' or (key, field) == ('base', 'max_xiuwei'))


def verify_catalog(schema, tw):
    verify_permissions(schema)
    friends = tw.get('friends', 1)
    if (any(friends.get(k) != v for k, v in FRIENDS.items())
            or friends.get('stranger_send_message_lv_limit_error_code') != 116059):
        raise TableError('friends', 1, reason='social_contract')
    tw.space_cooldown(1)
    # Query the actual plan IDs rather than inferring them from the number
    # of rows. Both the graph and the individual meridians must agree.
    plans = {row['jingmai_plan_id'] for row in tw.rows['jingmai_graph'].values()}
    if plans != tw.rows['jingmai_data'].keys() or plans != set(JINGMAI_PLANS):
        raise TableError('jingmai_graph', reason='plan_mismatch')
    props = property_schema()['root_entities']['avatar']['properties']
    if set(props['jingmai_data']['flags']) != {'OWN_CLIENT', 'PERSISTENT'}:
        raise TableError('jingmai_data', reason='plan_permissions')


def empty_plans():
    # Both Avatar and PlayerAvatar are instantiated from the avatar declarations.
    # The viewer receives an empty local template, never someone's personal state.
    return {n: dict(ID=n, No=n, points={}, lines={}) for n in JINGMAI_PLANS}
