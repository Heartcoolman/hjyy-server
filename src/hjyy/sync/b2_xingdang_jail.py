"""TW 63.1.1.79, server-only draft. See M3_WAVE_B2_SPEC §行当.

avatar/{jail,jieyu,online_work,offline_work,paoshang,jiebiao}.py and the
corresponding other_avatar declarations. The root is private even when an
inherited leaf permits a public projection. No sentence or donation history
is included in another player's snapshot. Receipt keys below are server only.
"""
from dataclasses import replace
from . import p7_xingdang
from .p10_scene import INTERACT_ENTITY
from .avatar import KEEP, PRIVATE, PUBLIC, SERVER
from .schema import Flag, Rule

LOCAL = 'b2_xingdang_jail'
BAG = 'offline_work_stuffs_data'
OWN = PRIVATE | KEEP
SAVE = SERVER | KEEP
SOUL = Flag.SOUL_NEED
INT = Rule(int, OWN)
HIDDEN = Rule(int, SAVE)
BOOL = Rule(bool, OWN)


# interactcom_entity/__init__.Properties and online_work_service:368-372.
BOWL_ENTITY = replace(INTERACT_ENTITY, children={
    **INTERACT_ENTITY.children, 'online_work_avatar_id': Rule(bytes, PUBLIC),
})


def _ints(names, item=INT):
    return dict.fromkeys(names.split(), item)


def _map(key, item=INT, flags=OWN):
    return Rule(dict, flags, keys=(key,), item=item)


def _record(flags=OWN, **fields):
    return Rule(dict, flags, children=fields)


# offline_work_day_choose:59-65, offline_work_hand_in_new_page:155,
# offline_work_service:66-77. B1 owns the reward maps on this same root.
WORK = {
    'work_mode_saving': _map(int, _record(
        work_status=INT, auto_continuous_day_count=INT, has_reward=BOOL,
        stuff_no_list=Rule(list, OWN, item=INT))),
    'shishe_num': _map(bytes),
    **_ints('offline_work_jail_time offline_work_jail_mail get_shishe_money'),
    **_ints('work_mode_no batch_work_begin_time login_logout_ts last_refresh_ts', HIDDEN),
    'work_history_queue': Rule(list, SAVE, item=_record(
        SAVE, **_ints('work_mode_no create_ts', HIDDEN))),
}
DAILY = _record(PUBLIC | KEEP, rob_times=INT, shishe_num_by_avatar=_map(bytes),
                last_kidnap_record=_record(ts=INT, result=INT))
ROOTS = {
    'jail': _record(OWN | SOUL, is_in_jail=Rule(bool, OWN | SOUL),
                    evil=Rule(int, PUBLIC | KEEP | SOUL),
                    **_ints('jail_times jail_start_time jail_exist_time last_cheat_fail_time '
                            'non_rescue_time no_rescue_time_extra'),
                    need_pull_jail=Rule(bool, SAVE),
                    pvp_kill_peroid=Rule(list, OWN, item=_record(ts=INT))),
    'jieyu': _record(in_jieyu=Rule(bool, PUBLIC | KEEP | SOUL),
                     is_guard=Rule(bool, PUBLIC | KEEP), jieyu_help=Rule(bool, OWN | SOUL),
                     jieyu_road_no=INT, jieyu_has_key=BOOL),
    'jiebiao': _record(next_menke_time=INT, menke_name=Rule(str, OWN)),
    'paoshang': _record(is_during=Rule(bool, PUBLIC | KEEP | SOUL),
                        exchange_count=INT, record_refresh_time=INT,
                        basic_goods_last_price=_map(int), basic_goods_inventory=_map(int)),
    'online_work': _record(is_in_begging=Rule(int, PUBLIC | KEEP),
                           no_guilt_jail_time_on_worker=INT, daily_accumulations=DAILY),
    BAG: p7_xingdang.ROOTS['identity_stuffs_data'],
    LOCAL: _record(SAVE,
                   **_ints('day safe_area work_days next_mode next_days '
                           'rescue_fee rescue_ts rescue_phase rescue_key asked_beg market_start '
                           'invite_until kidnap_type vote_until kidnap_count', HIDDEN),
                   **dict.fromkeys(('bowl', 'invitation', 'decision', 'invite_target',
                                    'rescue_pid', 'rescue_invitation', 'intercept'),
                                   Rule(bytes, SAVE)),
                   **dict.fromkeys(('bowl_item', 'market_task'), Rule(str, SAVE)),
                   market_bought=_map(str, HIDDEN, SAVE),
                   robbed=_map(bytes, HIDDEN, SAVE)),
}
PERMISSIONS_GROUPS = {
    'jail': ('other_avatar/jail.JailProp', 'avatar/jail.JailProp'),
    'jieyu': ('other_avatar/jieyu.JieYuProp', 'avatar/jieyu.JieYuProp'),
    'jiebiao': ('avatar/jiebiao.JieBiaoProp',),
    'paoshang': ('other_avatar/paoshang.PaoshangProp', 'avatar/paoshang.PaoshangProp'),
    'online_work': ('other_avatar/online_work.OnlineWorkProp', 'avatar/online_work.OnlineWorkProp'),
}


def extend(schema):
    roots = {**schema.children, **ROOTS}
    for root, extra in (('offline_work', WORK), ('base', {'baochao': INT}),
                        ('identity', {'identity': Rule(int, PUBLIC | KEEP | SOUL)})):
        if root in roots:
            roots[root] = replace(roots[root], children={**roots[root].children, **extra})
    # avatar/tasks.Task: task_valid_time, kill_battle_npc_list. The current
    # task is an owner CustomMapType (assassination_service:111-146,379-394).
    if 'tasks_data' in roots:
        jobs = roots['tasks_data']
        roots['tasks_data'] = replace(jobs, item=replace(jobs.item, children={
            **jobs.item.children, 'task_valid_time': INT, 'kill_battle_npc_list': _map(int)}))
    if 'assassination' in roots:
        hunt = roots['assassination']
        task = hunt.children['current_task']
        roots['assassination'] = replace(hunt, children={
            **hunt.children, 'in_pvp_battle': Rule(int, PUBLIC | KEEP | SOUL),
            # assassination_fight.AssassinationTimeUi:56-85,116-169.
            'target_data': _record(pid=Rule(bytes, OWN), kt=INT, time_kill=INT,
                                   center_pos=Rule(list, OWN, item=Rule(float, OWN))),
            'current_task': replace(task, children={
                **task.children, 'task_no': INT, 'target_id': Rule(bytes, OWN),
                'kt': INT, 'time_kill': INT})})
    return replace(schema, children=roots)


def restore(data):
    for key in ROOTS:
        data.setdefault(key, {})
    data['jail'].setdefault('is_in_jail', False)
    data['jail'].setdefault('evil', 0)
    data['jieyu'].setdefault('jieyu_road_no', -1)
    data.setdefault('identity', {}).setdefault('identity', 0)
    work = data.setdefault('offline_work', {})
    for name in ('work_mode_saving', 'reward_back', 'reward_to_be_received_map'):
        work.setdefault(name, {})
    data['online_work'].setdefault('daily_accumulations', {})
    return data
