"""P4-B daily roots (cycled tasks, liveness, sign-in). server-only draft.

Evidence: TW 63.1.1.79 avatar property schema (roots and field flags) and
common/property_define/avatar/{cycled_tasks,day_play,signin}.py. Flag 10 is
OWN_CLIENT|PERSISTENT, flag 8 is PERSISTENT only. Only fields that this branch
writes are declared, so an undeclared key is rejected rather than published.

Integration (main controller): merge ROOTS into sync/live.CATALOG, call
initialize() on login, and add 'bind' to the normal bag ITEM rule (see
with_bound_items). Until then every handler fails closed.
"""
from dataclasses import replace

from .avatar import KEEP, PRIVATE, SERVER
from .schema import Rule

CYCLED = 'cycled_tasks_data'
DAY_PLAY = 'day_play'
SIGNIN = 'signin'
SCHOOL_PLAY = 'school_play'
NORMAL_BAG = 'normal_stuffs_data'
SYNC = PRIVATE | KEEP  # flag 10
HIDDEN = SERVER | KEEP  # server bookkeeping, never projected


def _ints(flags):
    return Rule(dict, flags, keys=(int,), item=Rule(int, flags))


def _fields(flags, *names, kind=int):
    return {name: Rule(kind, flags) for name in names}


# cycled_tasks.py:16 CycledTask. get_item_by_ID(str(no)) is the client lookup.
CYCLED_ITEM = Rule(dict, SYNC, children={
    **_fields(SYNC, 'No', 'round', 'total_cnt', 'random_result'),
    'ID': Rule(str, SYNC),
    'random_list': Rule(list, SYNC, item=Rule(int, SYNC)),
    'last_play_timestamp': Rule(int, KEEP),  # flag 8
    # Local only: ring task chosen for the running ring, and its game day.
    'ring_task_no': Rule(int, HIDDEN),
    'game_day': Rule(int, HIDDEN),
    # Guild chain step to resume after an abandon, so a paid step is not paid again.
    'chain_task': Rule(int, HIDDEN),
})

ROOTS = {
    CYCLED: Rule(dict, SYNC, keys=(str,), item=CYCLED_ITEM),
    DAY_PLAY: Rule(dict, SYNC, children={
        'play_times': _ints(SYNC),
        'play_times_weekly': _ints(SYNC),
        'play_liveness': _ints(SYNC),
        'play_switch': _ints(SYNC),
        'rewards': _ints(SYNC),
        'refresh_time': Rule(int, SYNC),
        'history_liveness': _ints(SYNC),
        'total_play_times': _ints(KEEP),
        'reward_details': Rule(dict, KEEP, keys=(int,), item=Rule(dict, KEEP, children={
            'stuffs': _ints(KEEP),
            'tokens': _ints(KEEP),
        })),
        # Local only: unclaimed rewards at a day change. The title and body of
        # the server mail that carries them are not in the archive.
        'expired_rewards': _ints(HIDDEN),
    }),
    SIGNIN: Rule(dict, SYNC, children={
        **_fields(SYNC, 'refresh_time', 'retroactive_count', 'last_retroactive_time',
                  'login_day', 'week_has_reward', 'week_refresh_time'),
        'signin_tag': Rule(dict, SYNC, keys=(str,), item=Rule(int, SYNC)),
        'week_signin_tag': Rule(dict, SYNC, keys=(int,), item=Rule(bool, SYNC)),
        'login_has_reward': _ints(SYNC),
    }),
    # avatar/school_play.py SchoolPlayProp. Flag 10, except the reset stamp (8).
    SCHOOL_PLAY: Rule(dict, SYNC, children={
        'gongxun': Rule(int, SYNC),
        **{name: _ints(SYNC) for name in (
            'feats', 'week_feats', 'day_feats', 'day_feats_by_reason',
            'build_exp', 'week_build_exp', 'day_build_exp', 'day_build_exp_by_reason')},
        'day_play_refresh_time': Rule(int, KEEP),
    }),
}

_EMPTY = {
    DAY_PLAY: dict(play_times={}, play_times_weekly={}, play_liveness={}, play_switch={},
                   rewards={}, refresh_time=0, history_liveness={}, total_play_times={},
                   reward_details={}, expired_rewards={}),
    SIGNIN: dict(refresh_time=0, retroactive_count=0, last_retroactive_time=0, login_day=0,
                 week_has_reward=0, week_refresh_time=0, signin_tag={}, week_signin_tag={},
                 login_has_reward={}),
    SCHOOL_PLAY: dict(gongxun=0, feats={}, week_feats={}, day_feats={}, day_feats_by_reason={},
                      build_exp={}, week_build_exp={}, day_build_exp={},
                      day_build_exp_by_reason={}, day_play_refresh_time=0),
}


def initialize(data, tw, now=None):
    """Add missing roots and fields to a stored character without replacing values.

    Without `now` the cycled task candidates are created by the first credit or
    request. With `now` the character's school loop is prepared for display.
    """
    for root, defaults in _EMPTY.items():
        current = data.setdefault(root, {})
        for key, value in defaults.items():
            if key not in current:
                current[key] = type(value)() if type(value) is dict else value
    data.setdefault(CYCLED, {})
    if now is not None:
        from hjyy.services import cycled_tasks, day_play, signin
        day_play.refresh(data, tw, now)
        signin.refresh(data, tw, now)
        cycled_tasks.refresh_school_play(data, tw, now)
        cycled_tasks.refresh_day(data, tw, now)


def bound_bag(rule):
    """The normal bag rule with the client's per-stack bind flag added."""
    item = replace(rule.item, children={**rule.item.children, 'bind': Rule(int, SYNC)})
    return replace(rule, item=item)


def with_bound_items(catalog):
    """Compose ROOTS and the bind flag onto a catalog rule. Does not mutate it."""
    return replace(catalog, children={
        **catalog.children, **ROOTS, NORMAL_BAG: bound_bag(catalog.children[NORMAL_BAG])})


def supports_bound_items(schema):
    bag = schema.children.get(NORMAL_BAG)
    return bag is not None and bag.item is not None and 'bind' in bag.item.children
