"""Compose TW 63.1.1.79 additions without replacing a previously saved child.

See each module for the original Property declarations. Task flags are from
common/property_define/avatar/tasks.py (Task:78-121 and Tasks.yiwen_reward:194).
The debate trail is SERVER_DRAFT_POLICY and never leaves the checkpoint.
"""
from dataclasses import replace

from . import daily, p9_equip_deep, p9_guanshan, p9_jianghu, p9_zongpai
from . import p10_fuben_shop, p10_inventory, p10_scene, p10_shenbing
from . import p11_dmj_pve, p11_pvp_guild, p11_team
from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

MODULES = (p9_equip_deep, p9_guanshan, p9_zongpai, p9_jianghu, p10_shenbing,
           p10_inventory, p10_fuben_shop, p10_scene, p11_dmj_pve, p11_team, p11_pvp_guild)
ROOTS = {key: node for module in MODULES for key, node in module.ROOTS.items()}
_OWN = PRIVATE | KEEP
_HIDDEN = SERVER | KEEP
_OBJECTIVES = {
    **{field: Rule(bool, _OWN) for field in (
        'finish_task_access_interface', 'finish_answer_poetry', 'finish_task_token',
        'finish_interact_npc', 'finish_avatar_interactive', 'finish_task_fashion',
        'finish_player_type')},
    'finish_task_photo': Rule(int, _OWN),
    # avatar/tasks.Task and task_checker.check_need_find_stuff:279.
    'seller_stuff_num': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
}
_TASKS = {
    'yiwen_reward': Rule(dict, _OWN, keys=(int,), item=Rule(bool, _OWN)),
    'p9_debate_choices': Rule(dict, _HIDDEN, keys=(int,), item=Rule(int, _HIDDEN)),
}


def _with(rule, *groups):
    children = dict(rule.children)
    for group in groups:
        children.update(group)
    return replace(rule, children=children)


def extend(schema):
    old = schema.children
    team, tasks, skills = old['team'], old['tasks_data'], old['skills']
    fields = {
        'base': _with(old['base'], p9_zongpai.BASE_CHILDREN, p9_guanshan.BASE_CHILDREN,
                      p10_fuben_shop.BASE_FIELDS, {
                          'p9_story_schools': Rule(dict, _HIDDEN, keys=(int,), item=Rule(int, _HIDDEN)),
                          'p9_previous_awards': Rule(dict, _HIDDEN, keys=(int,), item=Rule(bool, _HIDDEN)),
                      }),
        'skills': replace(skills, item=_with(skills.item, p9_zongpai.SKILL_CHILDREN)),
        'gameplay_opening': _with(old['gameplay_opening'], p9_zongpai.GAMEPLAY_CHILDREN),
        'adventure': _with(old['adventure'], p9_jianghu.ADVENTURE_CHILDREN),
        'tasks_data': replace(_with(tasks, _TASKS), item=_with(tasks.item, _OBJECTIVES)),
        'activity_info': _with(old['activity_info'], p10_inventory.ACTIVITY_CHILDREN,
                               p10_shenbing.ACTIVITY_CHILDREN),
        'diamond_stuffs_data': daily.bound_bag(old['diamond_stuffs_data']),
        'task_stuffs_data': daily.bound_bag(old['task_stuffs_data']),
        'dragon_diamond_stuffs_data': p10_shenbing.extend_diamonds(old['dragon_diamond_stuffs_data']),
        'mount': _with(old['mount'], p10_scene.MOUNT_CHILDREN),
        'mounts_data': _with(old['mounts_data'], p10_scene.MOUNTS_DATA_CHILDREN),
        'interactcom': _with(old['interactcom'], p10_scene.INTERACTCOM_CHILDREN),
        'guild': _with(old['guild'], p11_dmj_pve.GUILD_CHILDREN),
        'arena': _with(old['arena'], p11_pvp_guild.ARENA_CHILDREN),
        'team': _with(team, {'task_data': _with(team.children['task_data'],
                                                  p11_dmj_pve.TEAM_TASK_CHILDREN, {
            # yabiao_service:125-142 and yabiao_manager:53-62.
            'yabiao_team_data_key': Rule(dict, PRIVATE, children={
                'dest_man_id': Rule(int, PRIVATE), 'dest_space': Rule(int, PRIVATE),
                'mache_id': Rule(bytes, PRIVATE), 'mache_space_no': Rule(int, PRIVATE),
                'mache_position': Rule(list, PRIVATE, item=Rule(float, PRIVATE))}),
        }, {
            # xingshang_service.get_goods_inventory:170 / get_goods_last_price:180
            name: Rule(dict, PRIVATE, keys=(int,), item=Rule(int, PRIVATE))
            for name in ('xingshang_count_data', 'xingshang_price_data')})}),
    }
    return p11_team.extend(_with(schema, ROOTS, fields))
