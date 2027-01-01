"""M1 schemas shared by persistent commands, creation and scoped root updates."""
from dataclasses import replace
import re
from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.services import item_settings
from .avatar import AVATAR, LOGIN, KEEP, PRIVATE, PUBLIC, SERVER, WARDROBE
from . import adventure, b3_scene_interact, battle, equipment, growth, guides, mobility, recovery, teams
from . import personal_plans, phone_cleanup
from . import title as title_sync
from . import gifts, trade, welfare, zongmen_draw
from . import career, daily, guild, lunjian, piaomiaolu, xingdang, xiuwei_rank, zongmen
from . import p7_pve, p7_xingdang, p7_life_craft, p7_fenxi
from . import p8_mingge, p8_xingzhen, p8_achieve_book, p8_social, p8_r3
from . import p9p11
from .avatar import catalog_extensions
from .nested import child_writes
from .tw_permissions import JINGMAI_PLANS, empty_plans
from .schema import ItemBag, Flag, Rule, View
from .snapshot import creation_props, login_properties, outfit_fields, owner_fields

LIVE_VERSION = 3
INSTANCE_ID = re.compile(r'[0-9a-f]{24}')
CAPACITY = Rule(int, PRIVATE | KEEP)
# avatar/jingmai.py:41-117. JingMaiBag/JingMai/JMPoint/JMLine are OWN_CLIENT|PERSISTENT.
JINGMAI_POINT = Rule(dict, PRIVATE | KEEP, children={
    'ID': Rule(int, PRIVATE | KEEP),
    'is_unlocked': Rule(int, PRIVATE | KEEP),
    'stage': Rule(int, PRIVATE | KEEP),
    'is_active': Rule(int, PRIVATE | KEEP),
    'jm_attr': Rule(dict, PRIVATE | KEEP),
    'jm_total': Rule(dict, PRIVATE | KEEP),
})
JINGMAI_LINE = Rule(dict, PRIVATE | KEEP, children={
    'ID': Rule(int, PRIVATE | KEEP),
    'exp': Rule(int, PRIVATE | KEEP),
})
JINGMAI_PLAN = Rule(dict, PRIVATE | KEEP, children={
    'ID': Rule(int, PRIVATE | KEEP),
    'No': Rule(int, PRIVATE | KEEP),
    'points': Rule(dict, PRIVATE | KEEP, keys=(int,), item=JINGMAI_POINT),
    'lines': Rule(dict, PRIVATE | KEEP, keys=(int,), item=JINGMAI_LINE),
})
JINGMAI_DATA = Rule(dict, PRIVATE | KEEP, keys=(int,), children={
    'status': Rule(int, PRIVATE | KEEP),
    'jm_attr_cand': Rule(dict, PRIVATE | KEEP),
    'jm_group_lock_status': Rule(dict, PRIVATE | KEEP, keys=(int,),
                                 item=Rule(int, PRIVATE | KEEP)),
}, item=JINGMAI_PLAN)
LIVE = Rule(dict, PUBLIC | KEEP, children={
    **LOGIN.children,
    **equipment.roots(INSTANCE_ID),
    **recovery.ROOTS,
    'base': Rule(dict, PUBLIC | KEEP, children={
        **LOGIN.children['base'].children,
        'nickname': Rule(str, PUBLIC),
        'level': Rule(int, PUBLIC | KEEP),
        'exp': Rule(int, PRIVATE | KEEP),
        # TW avatar/player_base.py:32–36, integer defaults, _flag_own (10).
        'reversi_coins': Rule(int, PRIVATE | KEEP),  # avatar/player_base.py:158
        'today_max_base_exp': Rule(int, PRIVATE | KEEP),
        'today_max_server_exp': Rule(int, PRIVATE | KEEP),
        'yingfu_exp': Rule(int, PRIVATE | KEEP),
        'dead_client_info': battle.DEAD_INFO,
        '_combat_timers': Rule(bytes, SERVER | KEEP),
        'max_xiuwei': Rule(int, PRIVATE | KEEP),
        'old_school': Rule(int, PRIVATE | KEEP),
        'rebirth_level': Rule(int, PRIVATE | KEEP),
        # Optional. Only offline tests populate it. Don't invent a starting
        # balance or change the login snapshot of a pre-existing character.
        'gold': Rule(int, PRIVATE | KEEP),
        'silver': Rule(int, PRIVATE | KEEP),
        # PlayerBase OWN_CLIENT | PERSISTENT: free potential allocation and plans.
        'diamond': Rule(int, PRIVATE | KEEP),
        'free_diamond': Rule(int, PRIVATE | KEEP),
        # TW avatar/player_base.py:183,719. 赤金 is distinct from the auto-exchange flag.
        'com_token': Rule(int, PRIVATE | KEEP),
        'total_potential_point': Rule(int, PRIVATE | KEEP),
        'potential_point': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(int, PRIVATE | KEEP)),
        'potential_plan': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(
            dict, PRIVATE | KEEP, keys=(str,), item=Rule(int, PRIVATE | KEEP))),
        'open_potential_plan': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(bool, PRIVATE | KEEP)),
        'used_potential_plan': Rule(int, PRIVATE | KEEP),
        'last_potential_plan': Rule(int, PRIVATE | KEEP),
        'wash_time': Rule(int, PRIVATE | KEEP),
        'exp_potential': Rule(int, PRIVATE | KEEP),
        'school': Rule(int, PUBLIC),
        'body_type': Rule(int, PUBLIC),
    }),
    'combat': battle.COMBAT, 'buffs_data': battle.BUFFS,
    'attr': Rule(dict, PRIVATE | KEEP, children={
        **growth.ATTRS,
        'QINGGONG_VALUE': Rule(int, PRIVATE),
    }),
    'skills': growth.SKILLS,
    'title': title_sync.TITLE,
    # Only the local movement lab supplies these transient owner defaults.
    # Resource costs, offline recovery and persistent cooldowns are separate.
    'jump': Rule(dict, PRIVATE, children={
        'JP': Rule(int, PRIVATE), 'JP_resume_ts': Rule(int, PRIVATE),
        'JP_resume_speed': Rule(int, PRIVATE), 'JP_resume_accelerated_speed': Rule(int, PRIVATE),
        'is_promoter': Rule(int, PRIVATE), 'fyzb_cd_data': Rule(dict, PRIVATE),
    }),
    'equip_views': Rule(dict, PUBLIC | KEEP, children={
        'hide_weapon': Rule(bool, PUBLIC | KEEP),
        'dress_views': Rule(dict, PUBLIC | KEEP, keys=(int,), item=Rule(
            dict, PUBLIC | KEEP, children={
                **AVATAR.children['equip_views'].children['dress_views'].item.children,
                # Typed subsequences for the mixed mesh + float list. Never stored.
                'dyeing_param': Rule(dict, PUBLIC, children={
                    'meshes': Rule(list, PUBLIC, item=Rule(str, PUBLIC)),
                    'transform': Rule(list, PUBLIC, item=Rule(float, PUBLIC)),
                }),
            })),
        'dyeing': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(
            dict, PRIVATE | KEEP, children={
                'used_dyeing_plan': Rule(int, PRIVATE | KEEP),
                'dyeing_plans': Rule(list, PRIVATE | KEEP, item=Rule(
                    list, PRIVATE | KEEP, item=Rule(float, PRIVATE | KEEP))),
                **{k: Rule(list, PRIVATE | KEEP, item=Rule(int, PRIVATE | KEEP))
                   for k in ('adjust_end_time', 'dyeing_plan_cost')},
            })),
        # avatar/equip_views.py:132 owner deadlines, other_avatar/equip_views.py:39
        # public attachment overrides. Hair and clothing have no offset entries.
        'has_views': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(int, PRIVATE | KEEP)),
        'dress_pos': Rule(dict, PUBLIC | KEEP, keys=(int,), item=Rule(int, PUBLIC | KEEP)),
    }),
    'wardrobe': WARDROBE,
    'tasks_data': Rule(dict, PRIVATE | KEEP, keys=(str,), string_key=INSTANCE_ID,
                       children={'current_task_id': Rule(str, PRIVATE | KEEP)},
                       item=Rule(dict, PRIVATE | KEEP, children={
                           'ID': Rule(str, PRIVATE | KEEP),
                           'No': Rule(int, PRIVATE | KEEP),
                           'state': Rule(int, PRIVATE | KEEP),
                           # avatar/tasks.Task:56,59,78,98,121 (OWN_CLIENT | PERSISTENT).
                           **{key: Rule(bool, PRIVATE | KEEP) for key in (
                               'finish_enter_trap', 'finish_target_position', 'finish_animation',
                               'finish_open_letter', 'finish_dialog', 'finish_hand_in_npc',
                               'finish_hand_normal_stuffs', 'finish_monster_show',
                               'finish_debate', 'finish_follow_npc', 'finish_pintu')},
                           'finish_gameplay': Rule(int, PRIVATE | KEEP),
                           'finish_normal_question': Rule(int, PRIVATE | KEEP),
                           'after_task_nos': Rule(list, SERVER | KEEP, item=Rule(int, SERVER | KEEP)),
                           'finish_task_event': Rule(int, PRIVATE | KEEP),
                           # avatar/tasks.Task: need_stuffs_num / normal_stuffs_num are
                           # CustomMapType OWN_CLIENT|PERSISTENT (flag 10).
                           **{key: Rule(dict, PRIVATE | KEEP, keys=(int,),
                                        item=Rule(int, PRIVATE | KEEP)) for key in (
                               'kill_special_monsters_num', 'normal_monsters_num',
                               'normal_stuffs_num', 'normal_stuffs_num_need',
                               'need_stuffs_num', 'need_collection_stuff_num', 'task_play_finish_times')},
                       })),
    # TaskService.get_task_state/check_task_finished use numeric keys and a False default.
    'tasks_finish_map': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(bool, PRIVATE | KEEP)),
    # avatar/__init__.Properties:406 and avatar/npcshop.py:29,239.
    'npcshop_data': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(
        dict, PRIVATE | KEEP, children={'ID': Rule(int, PRIVATE | KEEP),
                                       'count': Rule(int, PRIVATE | KEEP),
                                       'ts_refresh': Rule(int, SERVER | KEEP)})),
    'world_chat_ready_ms': Rule(int, SERVER | KEEP),
    'normal_stuffs_data': Rule(
        dict, PRIVATE | KEEP, keys=(int, str, bytes), string_key=INSTANCE_ID,
        children={'capacity': CAPACITY}, item=AVATAR.children['normal_stuffs_data'].item),
    'task_stuffs_data': Rule(dict, PRIVATE | KEEP, keys=(str,), string_key=INSTANCE_ID,
                             children={'capacity': CAPACITY}, item=Rule(
        dict, PRIVATE | KEEP, children={
            name: Rule(int, PRIVATE | KEEP)
            for name in ('No', 'wrap_count', 'index', 'remain_use_times')
        })),
})
# common/property_define/avatar/instance.py, drop_ascription.py, votes.py, roll_votes.py.
# Transient vote roots are edited in memory under the character lock and never
# projected to STORE, while instance_data/drop_ascrip_data persist as flagged.
_SAVE_POINT = Rule(dict, PRIVATE | KEEP, children={
    'save_point_no': Rule(int, PRIVATE | KEEP),
    'pos': Rule(list, PRIVATE | KEEP, item=Rule(float, PRIVATE | KEEP)),
    'yaw': Rule(float, PRIVATE | KEEP),
})
INSTANCE_DATA = Rule(dict, PRIVATE | KEEP, children={
    'finished_inst_no': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(int, PRIVATE | KEEP)),
    'save_points': Rule(dict, PRIVATE | KEEP, keys=(int,), item=_SAVE_POINT),
    'deaths': Rule(int, Flag.PERSISTENT),
    'zhuli_transport_switch': Rule(bool, PRIVATE | KEEP),
    'kill_self_ts': Rule(int, PRIVATE | KEEP),
})
DUNGEON_ROOTS = {
    'instance_data': INSTANCE_DATA,
    # SERVER_ONLY: never sent to the owner (drop_ascription mask 4104).
    'drop_ascrip_data': Rule(dict, SERVER | KEEP, children={
        'refresh_ts': Rule(int, SERVER | KEEP),
        'num_map': Rule(dict, SERVER | KEEP, keys=(int,), item=Rule(int, SERVER | KEEP)),
    }),
    'votes': ItemBag(dict, PRIVATE, keys=(bytes,), item=Rule(dict, PRIVATE, children={
        'votes': Rule(dict, PRIVATE, keys=(bytes,), item=Rule(str, PRIVATE)),
        'extra': Rule(dict, PRIVATE, children={
            'spaceno': Rule(int, PRIVATE),
            'leader_id': Rule(bytes, PRIVATE),
        }),
        'ts': Rule(int, PRIVATE),
    })),
    'roll_votes': ItemBag(dict, PRIVATE, keys=(bytes,), item=Rule(dict, PRIVATE, children={
        'votes': ItemBag(dict, PRIVATE, keys=(bytes,), item=Rule(dict, PRIVATE, children={
            'roll_num': Rule(int, PRIVATE),
            'timestamp': Rule(float, PRIVATE),
            'vote_type': Rule(str, PRIVATE),
        })),
        'extra': Rule(dict, PRIVATE, children={
            'stuff_no': Rule(int, PRIVATE),
            'count': Rule(int, PRIVATE),
            'boss_no': Rule(int, PRIVATE),
            'spaceno': Rule(int, PRIVATE),
        }),
        'ts': Rule(int, PRIVATE),
        'vote_pids': Rule(list, PRIVATE, item=Rule(bytes, PRIVATE)),
        'vote_timeout': Rule(int, PRIVATE),
        'vote_weights': Rule(list, PRIVATE, item=Rule(int, PRIVATE)),
    })),
}


def default_instance_data():
    return {'finished_inst_no': {}, 'save_points': {}, 'deaths': 0,
            'zhuli_transport_switch': True, 'kill_self_ts': 0}


# avatar/tasks.Task.cycle_number is persistent and visible only to the owner.
# CycledTask uses the decimal loop id, other task instances use the 24-digit key.
P4_MODULES = (career, daily, guild, lunjian, piaomiaolu, xingdang, xiuwei_rank, zongmen)
P6_MODULES = (trade, welfare, zongmen_draw)
P6_ROOTS = {key: rule for module in P6_MODULES for key, rule in module.ROOTS.items()}
P6_ROOTS.update(trade.OPTIONAL_ROOTS)
P4_ROOTS = {key: rule for module in P4_MODULES for key, rule in module.ROOTS.items()}
P7_ROOTS = {}
for _module in (p7_pve, p7_xingdang, p7_life_craft, p7_fenxi):
    P7_ROOTS.update(_module.ROOTS)
P8_MODULES = (p8_mingge, p8_xingzhen, p8_achieve_book, p8_social, p8_r3)
P8_ROOTS = {key: rule for module in P8_MODULES for key, rule in module.ROOTS.items()}
_IDENTITY_ROOT = xingdang.ROOTS['identity']
_IDENTITY_ROOT = replace(_IDENTITY_ROOT, children={
    **_IDENTITY_ROOT.children, **p7_xingdang.IDENTITY_FIELDS,
})
_BASE_ROOT = replace(LIVE.children['base'], children={
    **LIVE.children['base'].children, **p7_xingdang.BASE_FIELDS,
})
_NORMAL_ITEM = replace(LIVE.children['normal_stuffs_data'].item, children={
    **LIVE.children['normal_stuffs_data'].item.children, **p7_xingdang.ITEM_FIELDS,
})
_TASKS = LIVE.children['tasks_data']
_TASK_ITEM = replace(_TASKS.item, children={
    **_TASKS.item.children, **zongmen.TASK_FIELDS, **guild.TASK_FIELDS,
    'cycle_number': Rule(int, PRIVATE | KEEP),
})
# TW avatar/__init__.py:480-481,659,1009,1176,1311. These collections are
# private to the owner. Book reward claims are distinct from acquired books.
_UNLOCKS = Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(int, PRIVATE | KEEP))
# avatar/__init__.py:1358 and avatar/valentine.py:17–24 (mask 10).
# valentine_service.py:66–68 reads pre_task_finished on world load.
_VALENTINE = dict(joined=False, send_ts=0, connect_ts=0, connected_ts=0,
                  send_count=0, receive_count=0, pre_task_finished=False, send_stuff_id='')
R2_ROOTS = {
    'valentine': Rule(dict, PRIVATE | KEEP, children={
        key: Rule(type(value), PRIVATE | KEEP) for key, value in _VALENTINE.items()}),
    'emotion': Rule(dict, PRIVATE | KEEP, children={'unlock_emotions': _UNLOCKS}),
    'chat': Rule(dict, PRIVATE | KEEP, children={
        'custom_show_expire_ts': Rule(dict, PRIVATE | KEEP, children={'touxiang': _UNLOCKS}),
    }),
    'book_stuffs_got': _UNLOCKS,
    'book_reward_got': _UNLOCKS,
    # ChargeService.get_small_gift_buy_num reads small_gift[10086].free_gift_ts.
    'activity_info': Rule(dict, PRIVATE | KEEP, children={
        'small_gift': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(dict, PRIVATE | KEEP,
                           children={'free_gift_ts': Rule(int, PRIVATE | KEEP)})),
    }),
    'pvp_level': Rule(dict, PRIVATE | KEEP, children={
        'battle_pass_zixuan_reward': Rule(list, PRIVATE | KEEP, item=Rule(int, PRIVATE | KEEP)),
    }),
}


def restore_r2(data):
    for key in R2_ROOTS:
        data.setdefault(key, {})
    for key, value in _VALENTINE.items():
        data['valentine'].setdefault(key, value)
    data['emotion'].setdefault('unlock_emotions', {})
    data['chat'].setdefault('custom_show_expire_ts', {})
    data['activity_info'].setdefault('small_gift', {})
    data['pvp_level'].setdefault('battle_pass_zixuan_reward', [])


def _restore_wallets(base):
    """server-only draft. Old checkpoints used free_diamond for token 2000.

    misc.py:332 and mall_page_new.py:1259 read festival_coins[2000]. Move the
    old credit and clear its source in the same revision-checked store repair.
    Wave 5B1 introduced com_token in this repair. Its presence (even zero)
    marks a converted checkpoint, without adding a client property.
    """
    if 'com_token' in base:
        return False
    legacy = base.get('free_diamond', 0)
    coins = base.get('festival_coins', {})
    bound = coins.get(2000, 0)
    if (type(legacy) is not int or type(bound) is not int or min(legacy, bound) < 0
            or legacy + bound >= 1 << 63):
        raise FieldError(('base', 'festival_coins', 2000), 'range')
    base['com_token'] = 0
    if legacy:
        base.setdefault('festival_coins', {})[2000] = bound + legacy
        base['free_diamond'] = 0
    return True


def restore_p8(data, tw=None):
    """Restore TW defaults after checkpoint loading, preserving earlier unlocks."""
    repair = not _VALENTINE.keys() <= data.get('valentine', {}).keys()
    restore_r2(data)
    for module in P8_MODULES:
        module.restore(data)
    if 'base' in data:
        repair |= _restore_wallets(data['base'])
    if tw is not None:
        repair |= p8_xingzhen.restore_draw_pools(data, tw.rows[p8_xingzhen.DRAW_ROOT])
    return repair


def restore_p9p11(data):
    """Upgrade a private checkpoint after P8, including the shared bag and team."""
    for module in (*p9p11.MODULES, *CATALOG_EXTENSIONS):
        module.restore(data)


# Extend nested R2 fields rather than replacing the existing avatar unlock map.
_CHAT_EXPIRY = R2_ROOTS['chat'].children['custom_show_expire_ts']
_P8_CHAT = replace(R2_ROOTS['chat'], children={
    **R2_ROOTS['chat'].children, **p8_achieve_book.CHAT_CHILDREN,
    'custom_show_expire_ts': replace(_CHAT_EXPIRY, children={
        **p8_achieve_book.CHAT_CHILDREN['custom_show_expire_ts'].children,
        **_CHAT_EXPIRY.children,
    }),
})


CATALOG = replace(LIVE, children={
    **R2_ROOTS,
    **LIVE.children,
    **P4_ROOTS,
    **P6_ROOTS,
    **P7_ROOTS,
    **P8_ROOTS,
    'chat': _P8_CHAT,
    'activity_info': replace(R2_ROOTS['activity_info'], children={
        **R2_ROOTS['activity_info'].children, **p8_achieve_book.ACTIVITY_CHILDREN}),
    'identity': _IDENTITY_ROOT,
    **gifts.ROOTS,
    'trial_charge_ts': Rule(int, SERVER | KEEP),
    'base': replace(_BASE_ROOT, children={
        **_BASE_ROOT.children, **guild.BASE_FIELDS, **welfare.BASE_FIELDS,
        **p8_xingzhen.BASE_FIELDS}),
    'tasks_data': replace(_TASKS, item=_TASK_ITEM,
                          string_key=re.compile(r'(?:[0-9a-f]{24}|[1-9][0-9]{0,2})')),
    'normal_stuffs_data': daily.bound_bag(replace(
        LIVE.children['normal_stuffs_data'], item=_NORMAL_ITEM)),
    **DUNGEON_ROOTS,
    **mobility.ROOTS,
    **phone_cleanup.ROOTS,
    **personal_plans.ROOTS,
    # avatar/__init__.py:469 and avatar/stuffs.py:766, DiamondStuffs(NormalStuffs).
    'diamond_stuffs_data': daily.bound_bag(replace(LIVE.children['normal_stuffs_data'], keys=(str,))),
    # avatar/stuffs.py:720 ToyStuffs(NormalStuffs) and avatar/story_collect.py.
    'toy_stuffs_data': daily.bound_bag(replace(LIVE.children['normal_stuffs_data'], keys=(str,))),
    # avatar/secret_book.py (SecretBooks) and avatar/stuffs.py SecretBookStuffs.
    'secret_book': Rule(dict, PRIVATE | KEEP, keys=(str,), string_key=INSTANCE_ID,
                        children={
                            'secret_book_plan': Rule(dict, PRIVATE | KEEP, keys=(int,), children={
                                'current_plan': Rule(int, PRIVATE | KEEP),
                                'last_switch_ts': Rule(int, SERVER | KEEP),
                            }, item=Rule(dict, PRIVATE | KEEP, keys=(str,), string_key=INSTANCE_ID,
                                         item=Rule(int, PRIVATE | KEEP))),
                            'dunwu_total_times': Rule(int, PRIVATE | KEEP),
                        },
                        item=Rule(dict, PRIVATE | KEEP, children={
                            'ID': Rule(str, PRIVATE | KEEP),
                            'No': Rule(int, PRIVATE | KEEP),
                            'equiped': Rule(int, PRIVATE | KEEP),
                            'level': Rule(int, PRIVATE | KEEP),
                            'enhance_level': Rule(int, PRIVATE | KEEP),
                            'expire_ts': Rule(int, PRIVATE | KEEP),
                            'dunwu_level': Rule(int, PRIVATE | KEEP),
                            'refine_attr': Rule(list, PRIVATE | KEEP,
                                                item=Rule(int, PRIVATE | KEEP)),
                            'temp_refine_attr': Rule(list, PRIVATE | KEEP,
                                                     item=Rule(int, PRIVATE | KEEP)),
                        })),
    'secret_book_stuffs_data': daily.bound_bag(replace(LIVE.children['normal_stuffs_data'], keys=(str,))),
    # avatar/__init__.py:503 and avatar/jingmai.py. The initial empty plans
    # must remain exactly empty_plans() (no status or lock-status default).
    'jingmai_data': JINGMAI_DATA,
    'jingmai_stuffs_data': daily.bound_bag(replace(LIVE.children['normal_stuffs_data'], keys=(str,))),
    'story_collect': Rule(dict, PRIVATE | KEEP, children={
        'toy_collected': Rule(dict, PRIVATE | KEEP, keys=(int,),
                              item=Rule(int, PRIVATE | KEEP)),
        'toy_collect_notify': Rule(dict, PRIVATE | KEEP, keys=(int,),
                                   item=Rule(int, PRIVATE | KEEP)),
    }),
    # avatar/chamber.py:19–24,80–104. get_by_no indexes decimal strings.
    'chamber_data': ItemBag(dict, PRIVATE | KEEP, keys=(str,), string_key=re.compile(r'[1-9][0-9]*'),
                         children={'ts_refresh': Rule(int, PRIVATE | KEEP)},
                         item=Rule(dict, PRIVATE | KEEP, children={
                             k: Rule(int, PRIVATE | KEEP) for k in ('No', 'buy_count_day')
                         })),
    'gameplay_opening': Rule(dict, PRIVATE | KEEP, children={
        'has_open': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(bool, PRIVATE | KEEP)),
        # Local delivery marker only. Never add synthetic keys to TW has_open.
        'purify_hint_sent': Rule(bool, SERVER | KEEP),
    }),
    # avatar/__init__.py:1581 and avatar/tianjimilu.py (OWN_CLIENT | PERSISTENT).
    'tianjimilu': Rule(dict, PRIVATE | KEEP, children={
        'news_unlocked': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(
            dict, PRIVATE | KEEP, keys=(int,), item=Rule(int, PRIVATE | KEEP))),
    }),
    item_settings.DATA: Rule(dict, PRIVATE | KEEP, children={
        **{key: Rule(kind, PRIVATE | KEEP) for group in item_settings.FIELDS.values()
           for key, kind in zip(group, item_settings.TYPES, strict=True)},
        'saved_run_mode': Rule(int, PRIVATE | KEEP | Flag.SOUL_NEED),
    }),
    'attr': growth.PUBLIC_ATTRS,
    # avatar/misc.py:25 init_clear_up_bag is OWN_CLIENT (flag_mask 2), online-only.
    'misc': Rule(dict, PRIVATE, children={
        'init_clear_up_bag': Rule(bool, PRIVATE),
    }),
    'guides': guides.GUIDES,
    'adventure': adventure.ADVENTURE,
    'team': teams.TEAM,
})
CATALOG = p9p11.extend(CATALOG)
CATALOG_EXTENSIONS = catalog_extensions()
EXTENSION_ROOTS = frozenset(key for module in CATALOG_EXTENSIONS for key in module.ROOTS)
for _module in CATALOG_EXTENSIONS:
    CATALOG = _module.extend(CATALOG)
NPC = Rule(dict, PUBLIC, children={
    # TW property_define/battle_npc/chat.py:12, ALL_CLIENTS CustomMapType.
    'chat': Rule(dict, PUBLIC, children={
        'avail_chat_options': Rule(dict, PUBLIC, item=Rule(int, PUBLIC), keys=(int,)),
    }),
    'No': Rule(int, PUBLIC), 'serial_id': Rule(int, PUBLIC),
    'base': Rule(dict, PUBLIC, children={'GraphParameters': Rule(dict, PUBLIC)}),
})


class FieldError(ValueError):
    """A schema mismatch with a path only. Never include user or item values."""
    def __init__(self, path, reason):
        self.path, self.reason = tuple(path), reason
        super().__init__(f'{reason} at {path}')


def _validate(rule, value, path=()):
    if type(value) is not rule.kind:
        raise FieldError(path, 'type')
    if type(value) is dict:
        for k, v in value.items():
            try:
                child = rule.child(k)
            except ValueError:
                raise FieldError((*path, k), 'undeclared') from None
            _validate(child, v, (*path, k))
    elif type(value) is list:
        for i, v in enumerate(value):
            _validate(rule.item, v, (*path, i))
    else:
        try:
            rule.validate(value)
        except ValueError:
            raise FieldError(path, 'range') from None


def _validate_potential(base):
    def fail(field, reason='range'):
        raise FieldError(('base', field), reason)

    used = base.get('used_potential_plan', 0)
    if used not in (0, 1, 2):
        fail('used_potential_plan')
    if base.get('last_potential_plan', -1) not in (-1, 0, 1, 2):
        fail('last_potential_plan')
    if base.get('wash_time', 0) < 0:
        fail('wash_time')
    if base.get('exp_potential', 0) < 0:
        fail('exp_potential')
    total = base.get('total_potential_point', 0)
    if total < 0:
        fail('total_potential_point')
    opened_map = base.get('open_potential_plan', {})
    if any(key not in (1, 2) for key in opened_map):
        fail('open_potential_plan')
    opened = {0} | {key for key, value in opened_map.items() if value is True}
    if used != 0 and opened_map.get(used) is not True:
        fail('used_potential_plan', 'closed_plan')
    plans, points = base.get('potential_plan', {}), base.get('potential_point', {})
    if set(plans) != opened or set(points) != opened:
        fail('potential_plan', 'plan_keys')
    for idx in opened:
        plan = plans[idx]
        if any(key not in ('CON', 'STR', 'VQI', 'END', 'GUA') for key in plan):
            fail('potential_plan', 'attr_key')
        if any(type(value) is not int or value < 0 for value in plan.values()):
            fail('potential_plan', 'attr_value')
        rest = points[idx]
        if type(rest) is not int or rest < 0:
            fail('potential_point')
        if sum(plan.values()) + rest != total:
            fail('potential_point', 'invariant')


def _validate_jingmai(jingmai):
    for plan_id, plan in jingmai.items():
        if type(plan_id) is not int:
            continue
        if plan_id not in JINGMAI_PLANS:
            raise FieldError(('jingmai_data', plan_id), 'plan')
        if ('ID' in plan and plan['ID'] != plan_id) or ('No' in plan and plan['No'] != plan_id):
            raise FieldError(('jingmai_data', plan_id), 'plan_id')
        for xuewei_id, point in plan.get('points', {}).items():
            if 'ID' in point and point['ID'] != xuewei_id:
                raise FieldError(('jingmai_data', plan_id, 'points', xuewei_id), 'point_id')
        for edge_id, line in plan.get('lines', {}).items():
            if 'ID' in line and line['ID'] != edge_id:
                raise FieldError(('jingmai_data', plan_id, 'lines', edge_id), 'line_id')
            if line.get('exp', 0) < 0:
                raise FieldError(('jingmai_data', plan_id, 'lines', edge_id), 'range')


def validate_live(data, schema=LIVE):
    _validate(schema, data)
    for field in schema.children:
        if field not in data and field not in (
                'npcshop_data', 'chamber_data', 'jump', 'wardrobe', 'task_stuffs_data', 'world_chat_ready_ms',
                'trial_charge_ts',
                'combat', 'buffs_data', 'skills', 'guides', 'adventure', 'gameplay_opening', 'team', 'title',
                'diamond_stuffs_data', 'toy_stuffs_data', 'story_collect', 'tianjimilu',
                'secret_book', 'secret_book_stuffs_data', 'move_data', 'misc',
                'jingmai_data', 'jingmai_stuffs_data',
                equipment.BAG, equipment.WORN, *phone_cleanup.ROOTS, *gifts.ROOTS, *personal_plans.ROOTS,
                recovery.DATA, recovery.TIMERS, item_settings.DATA, *DUNGEON_ROOTS, *P4_ROOTS, *P6_ROOTS,
                *P7_ROOTS, *R2_ROOTS, *P8_ROOTS, *p9p11.ROOTS, *EXTENSION_ROOTS):
            raise FieldError((field,), 'missing_root')
    for group, key in (('move_data', 'run_mode'), (item_settings.DATA, 'saved_run_mode')):
        if data.get(group, {}).get(key, 0) not in (0, 1):
            raise FieldError((group, key), 'range')
    equip = data['equip_views']
    if 'has_views' in equip or 'dress_pos' in equip:
        if 'wardrobe' in data or not {'dress_views', 'dress_pos', 'has_views'} <= equip.keys():
            raise FieldError(('equip_views',), 'invalid_wardrobe')
    elif 'dress_views' in equip and 'wardrobe' not in data:
        raise FieldError(('equip_views', 'dress_views'), 'missing_wardrobe')
    for root, keys in (('base', ('level', 'nickname', 'school', 'body_type')),
                       ('attr', ('HP', 'HP_MAX')), ('equip_views', ('hide_weapon',))):
        for key in keys:
            if key not in data[root]:
                raise FieldError((root, key), 'missing')
    attr = data['attr']
    death = data['base'].get('dead_client_info', {})
    if (not 0 <= attr['HP'] <= attr['HP_MAX'] < 2**31 or attr['HP_MAX'] <= 0
            or bool(death) != (attr['HP'] == 0)
            or death and (len(death.get('killer_id', b'')) not in (12, 16)
                          or not ((death.get('is_monster') == 1 and death.get('killer', 0) > 0
                                   and 'player_name' not in death)
                                  or (death.get('is_monster') == 0 and death.get('player_name')
                                      and 'killer' not in death and 'hostnum' in death)))):
        raise FieldError(('attr', 'HP'), 'range')
    if 'skills' in data:
        attr = data['attr']
        for key in ('MP', 'GP'):
            if not 0 <= attr.get(key, -1) <= attr.get(key + '_MAX', -1) < 2**31:
                raise FieldError(('attr', key), 'range')
        if not 0 <= attr.get('XIUWEI', -1) <= data['base'].get('max_xiuwei', -1):
            raise FieldError(('base', 'max_xiuwei'), 'range')
    if schema is CATALOG or 'jump' in data or 'skills' not in data and 'QINGGONG_VALUE' in data['attr']:
        cap = data['attr'].get('QINGGONG_VALUE', 0)
        jump = data.get('jump', {})
        # The two B3 wall-run fields appear only during the action. _validate
        # above rejects undeclared keys and enforces types on present fields.
        required = schema.children['jump'].children.keys() - b3_scene_interact.JUMP.keys()
        if (not required <= jump.keys()
                or not 0 < cap < 2**31 or not 0 <= jump['JP'] <= cap):
            raise FieldError(('jump', 'JP'), 'invalid_stamina')
    if not 1 <= data['base']['level'] <= 255:
        raise FieldError(('base', 'level'), 'range')
    for currency in ('gold', 'silver', 'diamond', 'free_diamond', 'com_token', 'black_coin', 'exp'):
        if data['base'].get(currency, 0) < 0:
            raise FieldError(('base', currency), 'range')
    if data['base'].get('festival_coins', {}).get(2000, 0) < 0:
        raise FieldError(('base', 'festival_coins', 2000), 'range')
    potential_fields = (
        'total_potential_point', 'potential_point',
        'potential_plan', 'open_potential_plan', 'used_potential_plan',
        'last_potential_plan', 'wash_time', 'exp_potential',
    )
    if (schema is CATALOG and 'skills' in data
            or any(field in data['base'] for field in potential_fields)):
        _validate_potential(data['base'])
    if 'jingmai_data' in data:
        _validate_jingmai(data['jingmai_data'])
    for root in ('normal_stuffs_data', 'task_stuffs_data', 'diamond_stuffs_data', 'toy_stuffs_data',
                 'secret_book_stuffs_data', 'jingmai_stuffs_data', zongmen_draw.BAG,
                 'offline_work_stuffs_data'):
        bag = data.get(root, {})
        for key, entry in bag.items():
            if key == 'capacity':
                continue
            if (min(entry.get('No', 0), entry.get('wrap_count', 0)) < 1
                    or 'capacity' in bag and not 1 <= entry.get('index', 0) <= bag['capacity']):
                raise FieldError((root, key), 'invalid_stack')
    # Reject key collisions and unencodable values before a transaction commits.
    assignments(owner_fields(schema.project(data, View.OWNER)))


def migrate_v1(saved):
    # The initial format allowed both roots to be absent. Never replace a
    # partially populated or malformed bag with an empty one.
    if type(saved) is not dict:
        raise FieldError((), 'invalid_checkpoint')
    saved.setdefault('tasks_data', {})
    saved.setdefault('tasks_finish_map', {})


def migrate_v2(saved):
    # avatar/stuffs.py:185 ts_got is SERVER_ONLY. Before Store.load checks
    # the persistent projection, remove just this retired checkpoint field.
    if type(saved) is not dict:
        raise FieldError((), 'invalid_checkpoint')
    bag = saved.get('mentor_stuffs_data')
    if type(bag) is dict:
        for key, entry in bag.items():
            if key != 'capacity' and type(entry) is dict:
                entry.pop('ts_got', None)


MIGRATIONS = {1: migrate_v1, 2: migrate_v2}


def defaults(char, guid, server_id, *, stamina=None):
    data = login_properties(char, guid, server_id).snapshot(View.OWNER)
    data.update(equip_views={'hide_weapon': False}, normal_stuffs_data={})
    if stamina is not None:
        data['attr']['QINGGONG_VALUE'] = stamina
        data['jump'] = dict(JP=stamina, JP_resume_ts=0, JP_resume_speed=0,
                            JP_resume_accelerated_speed=0, is_promoter=0, fyzb_cd_data={})
    return data


def peer_creation(state, batch, position):
    """Catalog peers need combat vitality. M1's static 1/1 only marks a living peer."""
    if ((state.schema is not LIVE and state.schema is not CATALOG)
            or batch.audience.view is not View.OBSERVER):
        raise ValueError('Expected a nearby Avatar')
    props = creation_props(state, batch, position=position)
    if state.has_root(equipment.BAG):
        props.props.extend(assignments({'jingmai_data': empty_plans()}))
    if state.schema is CATALOG:
        if batch.snapshot.get('attr', {}).keys() != set(growth.PUBLIC_VITALS):
            raise FieldError(('attr',), 'incorrect_public_vitals')
        return props
    if 'attr' in batch.snapshot:
        raise FieldError(('attr',), 'unexpected_public_health')
    props.props.extend(assignments({'attr': {'HP': 1, 'HP_MAX': 1}}))
    return props


def _outfit_updates(before, after):
    # view.on_data_event_EquipView:1222 and EquipFunctionHandler:75 react
    # to item insert/delete, not a replacement of the whole container.
    old, new = (outfit_fields({'equip_views': e})['equip_views'] for e in (before, after))
    # AttachView._on_change_view:281 only listens for insert/delete.
    # Reinsert a moved item after publishing the new dress_pos map.
    moved = {k for k in old.keys() & new.keys() if k.isdecimal()
             and (old['dress_pos'].get(k) != new['dress_pos'].get(k) or old[k] != new[k])}
    changed = {k: v for k, v in new.items() if old.get(k) != v or k in moved}
    # TW libGame.so 0x147f190 and 0x147f664: oper 4 deletes the map
    # key and dispatches on_setattr(key, old, None). 2 leaves stale models.
    for key in sorted((old.keys() - new.keys()) | moved):
        if not key.isdecimal():
            raise FieldError(('equip_views',), 'deleted_wardrobe_field')
        item = pb.PropItem(oper=4)
        item.name.svalue = key.encode('ascii')
        item.path.add(svalue=b'equip_views')
        yield item
    for item in assignments(changed):
        item.path.add(svalue=b'equip_views')
        yield item


def replacements(state, batch):
    """Compare projected containers. Runtime storage keys and wire keys can differ."""
    state.check_pending(batch)
    if batch.snapshot is not None or batch.revision != state.delivery_revision or not batch.delta:
        raise ValueError('Expected a current, nonempty incremental batch')
    role = batch.audience.view
    project = owner_fields if role is View.OWNER else outfit_fields
    message = pb.AoiProp(guid=state.guid)
    for key in dict.fromkeys(c.path[0] for c in batch.delta):
        if not state.has_root(key):
            raise FieldError((key,), 'deleted_root')
        old = state.previous_root(batch, key)
        # Login already sent the opaque creation preview. Never replace it
        # with an owner plan when adding the first persistent child.
        if key == 'appearance' and old is None:
            old = {}
        current = state.snapshot_root(key, role)
        if key == 'equip_views' and 'dress_pos' in current and old is not None:
            message.props.extend(_outfit_updates(old, current))
            continue
        after = project({key: current})[key]
        # Explicit simulator fixtures retain their historical full snapshots.
        group = (key == 'wardrobe' or key == 'normal_stuffs_data' and 'capacity' not in current
                 or key == 'equip_views' and 'dress_pos' not in current
                 and ('dress_views' in current or old and 'dress_views' in old))
        if type(after) is dict and type(old) is dict and not group:
            before = project({key: old})[key]
            message.props.extend(child_writes(key, before, after))
        else:
            message.props.extend(assignments({key: after}))
    return message
